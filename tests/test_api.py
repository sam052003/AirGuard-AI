"""W5｜FastAPI HTTP 端點、安全邊界、失效降級與契約一致性測試（全離線合成，不需 API Key）。"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from airguard.agent import SyntheticToolProvider
from airguard.api import AirGuardAPIService, create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
REPORT_SCHEMA = json.loads((REPO_ROOT / "docs" / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
W5_SCHEMA = json.loads((REPO_ROOT / "docs" / "schemas" / "w5-api.schema.json").read_text(encoding="utf-8"))


class FastAPIW5Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = AirGuardAPIService(default_mode="synthetic_demo", env_file=Path("nonexistent_test.env"))
        self.app = create_app(service=self.service, rate_limit_per_min=100)
        self.client = TestClient(self.app)

    def test_health_readiness_and_no_secret_or_path_leakage(self):
        with patch.dict(
            "os.environ",
            {"MOENV_API_KEY": "TOP_SECRET_MOENV_KEY_999", "AIRGUARD_LLM_API_KEY": "sk-supersecretllm12345"},
            clear=False,
        ):
            resp = self.client.get("/api/v1/health?mode=synthetic_demo")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("cache-control"), "no-store")
        self.assertTrue(resp.headers.get("x-airguard-trace-id"))
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["data_mode"], "synthetic_demo")
        self.assertTrue(body["is_synthetic"])
        self.assertEqual(body["readiness"]["planner_mode"], "rule_only")
        self.assertEqual(body["readiness"]["supported_horizons"], [1, 3, 6])
        raw_text = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("TOP_SECRET_MOENV_KEY_999", raw_text)
        self.assertNotIn("sk-supersecretllm12345", raw_text)
        self.assertNotIn("models\\", raw_text)
        self.assertNotIn("models/", raw_text)

    def test_stations_taichung_six_and_missing_coords_no_fabricated_pin(self):
        resp = self.client.get("/api/v1/stations?county=臺中市&mode=synthetic_demo")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["is_synthetic"])
        ids = [s["station_id"] for s in body["stations"]]
        self.assertEqual(ids, ["28", "29", "30", "31", "32", "88"])
        for st in body["stations"]:
            self.assertEqual(st["coordinate_system"], "TWD97")
            self.assertIsNotNone(st["map_coordinates"])
            self.assertEqual(st["map_coordinates"]["datum"], "WGS84_FROM_TWD97_GEOGRAPHIC")

        # 缺座標情境：測站 88 仍在清單可選，但 map_coordinates 必為 null（絕不捏造圖釘）
        resp_mc = self.client.get("/api/v1/stations?county=臺中市&mode=synthetic_demo&scenario=missing_coords")
        self.assertEqual(resp_mc.status_code, 200)
        st88 = next(s for s in resp_mc.json()["stations"] if s["station_id"] == "88")
        self.assertEqual(st88["coordinate_status"], "missing")
        self.assertIsNone(st88["map_coordinates"])

    def test_aqi_separation_guidance_and_stale_cached_unavailable_degradation(self):
        # 正常情境：測站 30（大里，合成 AQI=118 對敏感族群不健康）區分 general / sensitive 指引
        r_gen = self.client.get("/api/v1/aqi?station_id=30&population_group=general&mode=synthetic_demo")
        r_sen = self.client.get("/api/v1/aqi?station_id=30&population_group=sensitive&mode=synthetic_demo")
        self.assertEqual(r_gen.status_code, 200)
        self.assertEqual(r_sen.status_code, 200)
        b_gen, b_sen = r_gen.json(), r_sen.json()
        self.assertEqual(b_gen["official_aqi"]["official_aqi"], 118)
        self.assertEqual(b_gen["official_aqi"]["observed_pm25_ug_m3"], 41.0)
        self.assertEqual(b_gen["official_aqi"]["pm25_moving_avg_ug_m3"], 39.2)
        self.assertNotEqual(b_gen["official_guidance"]["guidance_text"], b_sen["official_guidance"]["guidance_text"])
        self.assertFalse(b_sen["official_guidance"]["is_medical_diagnosis"])

        # 未指定族群 -> 422 needs_input
        r_unspec = self.client.get("/api/v1/aqi?station_id=32&population_group=unspecified&mode=synthetic_demo")
        self.assertEqual(r_unspec.status_code, 422)
        self.assertEqual(r_unspec.json()["status"], "needs_input")

        # 過期 AQI、舊快取 AQI、API 故障 -> 一律 503 unavailable
        for sc, expected_freshness in (("stale_aqi", "stale"), ("cached_aqi", "cached_historical")):
            r_bad = self.client.get(f"/api/v1/aqi?station_id=32&population_group=general&mode=synthetic_demo&scenario={sc}")
            self.assertEqual(r_bad.status_code, 503)
            b_bad = r_bad.json()
            self.assertEqual(b_bad["status"], "unavailable")
            self.assertEqual(b_bad["official_aqi"]["freshness_status"], expected_freshness)

        r_down = self.client.get("/api/v1/aqi?station_id=32&mode=synthetic_demo&scenario=api_unavailable")
        self.assertEqual(r_down.status_code, 503)
        self.assertEqual(r_down.json()["status"], "unavailable")

    def test_history_gap_no_zero_fill_and_time_range_validation(self):
        # 西屯站 32 刻意保留 1 筆缺值 -> partial 且缺值維持 null（不補 0）
        r_hist = self.client.get("/api/v1/history?station_id=32&hours=24&mode=synthetic_demo")
        self.assertEqual(r_hist.status_code, 200)
        body = r_hist.json()
        self.assertEqual(body["status"], "partial")
        self.assertEqual(body["unit"], "μg/m³")
        self.assertEqual(body["averaging_window"], "hourly")
        self.assertEqual(body["quality"]["missing"], 1)
        self.assertTrue(any(row["value_ug_m3"] is None and row["quality_flag"] == "missing" for row in body["observations"]))

        # 全缺情境 -> 503 unavailable
        r_miss = self.client.get("/api/v1/history?station_id=32&hours=24&mode=synthetic_demo&scenario=missing_data")
        self.assertEqual(r_miss.status_code, 503)
        self.assertEqual(r_miss.json()["status"], "unavailable")

        # 無效時間窗（end < start 或無時區）-> 422 needs_input
        r_bad_time = self.client.get(
            "/api/v1/history?station_id=32&start_at=2026-12-01T06:00:00Z&end_at=2026-12-01T01:00:00Z&mode=synthetic_demo"
        )
        self.assertEqual(r_bad_time.status_code, 422)
        self.assertEqual(r_bad_time.json()["status"], "needs_input")

    def test_forecast_discrete_horizons_only_blocks_client_observations_and_missing_model(self):
        # 正常 1/3/6h 預測
        r_ok = self.client.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "synthetic_demo"})
        self.assertEqual(r_ok.status_code, 200)
        body = r_ok.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual([f["horizon_hours"] for f in body["forecasts"]], [1, 3, 6])
        self.assertTrue(all(f["is_official_aqi"] is False for f in body["forecasts"]))

        # 禁止內插 2/4/5h 或外插 7h -> 422 out_of_horizon
        for bad_h in ([2], [1, 4], [7]):
            r_ooh = self.client.post("/api/v1/forecast", json={"station_id": "32", "horizons": bad_h, "mode": "synthetic_demo"})
            self.assertEqual(r_ooh.status_code, 422)
            self.assertEqual(r_ooh.json()["status"], "out_of_horizon")

        # 嚴禁客戶端自行傳入 observations 偽造證據 -> 422 needs_input (extra='forbid')
        r_spoof = self.client.post(
            "/api/v1/forecast",
            json={"station_id": "32", "horizons": [1], "observations": [{"value_ug_m3": 999.0}], "mode": "synthetic_demo"},
        )
        self.assertEqual(r_spoof.status_code, 422)
        self.assertEqual(r_spoof.json()["status"], "needs_input")

        # 缺模型封包情境 -> 503 unavailable
        r_nomodel = self.client.post(
            "/api/v1/forecast",
            json={"station_id": "32", "horizons": [1, 3, 6], "mode": "synthetic_demo", "scenario": "missing_model"},
        )
        self.assertEqual(r_nomodel.status_code, 503)
        self.assertEqual(r_nomodel.json()["status"], "unavailable")

    def test_activity_estimate_discrete_coverage_close_windows_and_spoof_rejection(self):
        # 1) 1h 活動（可被離散 1/3/6h 單點完全覆蓋）且測站 32 差距大於 MAE -> ok + coverage_ratio=1.0
        r_1h = self.client.post(
            "/api/v1/activity/estimate",
            json={
                "station_id": "32",
                "activity_type": "jogging",
                "population_group": "general",
                "candidate_horizons": [1, 3],
                "duration_hours": 1.0,
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_1h.status_code, 200)
        b_1h = r_1h.json()
        self.assertEqual(b_1h["status"], "ok")
        self.assertTrue(b_1h["window_comparison"]["ranking_reliable"])
        self.assertEqual(b_1h["window_comparison"]["preferred_horizon_hours"], 1)
        self.assertEqual(b_1h["exposure_estimate"]["coverage_ratio"], 1.0)
        self.assertEqual(b_1h["exposure_estimate"]["unit"], "μg·h/m³")
        self.assertFalse(b_1h["exposure_estimate"]["is_personal_inhaled_dose"])

        # 2) 2h 活動：W3 僅支援離散 1/3/6h，缺少第 2 小時預測 -> 必回 partial、coverage_ratio=0.5、不插值不強制排序
        r_2h = self.client.post(
            "/api/v1/activity/estimate",
            json={
                "station_id": "32",
                "activity_type": "cycling",
                "population_group": "general",
                "candidate_horizons": [1, 3],
                "duration_hours": 2.0,
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_2h.status_code, 200)
        b_2h = r_2h.json()
        self.assertEqual(b_2h["status"], "partial")
        self.assertFalse(b_2h["window_comparison"]["ranking_reliable"])
        self.assertEqual(b_2h["window_comparison"]["reason"], "insufficient_intermediate_horizon_coverage")
        self.assertEqual(b_2h["exposure_estimate"]["status"], "partial")
        self.assertEqual(b_2h["exposure_estimate"]["coverage_ratio"], 0.5)
        self.assertEqual(b_2h["exposure_estimate"]["missing_duration_h"], 1.0)

        # 3) 候選差異落於 MAE 內（close_windows）-> ranking_reliable=False，不強制選最佳時段
        r_close = self.client.post(
            "/api/v1/activity/estimate",
            json={
                "station_id": "32",
                "population_group": "general",
                "candidate_horizons": [1, 3],
                "duration_hours": 1.0,
                "mode": "synthetic_demo",
                "scenario": "close_windows",
            },
        )
        self.assertEqual(r_close.status_code, 200)
        self.assertEqual(r_close.json()["status"], "partial")
        self.assertFalse(r_close.json()["window_comparison"]["ranking_reliable"])

        # 4) 拒絕客戶端自填濃度／segments、負時長、超出 6h、未指定族群
        r_spoof = self.client.post(
            "/api/v1/activity/estimate",
            json={
                "station_id": "32",
                "population_group": "general",
                "candidate_horizons": [1],
                "duration_hours": 1.0,
                "segments": [{"concentration_ug_m3": 1.0, "duration_h": 1.0}],
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_spoof.status_code, 422)

        r_neg = self.client.post(
            "/api/v1/activity/estimate",
            json={"station_id": "32", "population_group": "general", "candidate_horizons": [1], "duration_hours": -1.0, "mode": "synthetic_demo"},
        )
        self.assertEqual(r_neg.status_code, 422)

        r_ooh = self.client.post(
            "/api/v1/activity/estimate",
            json={"station_id": "32", "population_group": "general", "candidate_horizons": [6], "duration_hours": 1.0, "mode": "synthetic_demo"},
        )
        self.assertEqual(r_ooh.status_code, 422)
        self.assertEqual(r_ooh.json()["status"], "out_of_horizon")

        r_unspec = self.client.post(
            "/api/v1/activity/estimate",
            json={"station_id": "32", "population_group": "unspecified", "candidate_horizons": [1], "duration_hours": 1.0, "mode": "synthetic_demo"},
        )
        self.assertEqual(r_unspec.status_code, 422)
        self.assertEqual(r_unspec.json()["status"], "needs_input")

    def test_agent_query_report_schema_compliance_out_of_horizon_and_live_server_time_policy(self):
        # 1) 正常查詢：完全符合 docs/schemas/report.schema.json（無額外未定義欄位）且明確標記 rule_only
        r_ok = self.client.post(
            "/api/v1/agent/query",
            json={
                "query_text": "查詢西屯站未來 1h 與 3h 預測與戶外慢跑建議",
                "station_id": "32",
                "city": "臺中市",
                "activity_type": "jogging",
                "population_group": "general",
                "timezone": "Asia/Taipei",
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.headers.get("x-airguard-data-mode"), "synthetic_demo")
        body = r_ok.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["planner_mode"], "rule_only")
        self.assertTrue(body["verification"]["passed"])
        # 確認回覆鍵集合嚴格受限於 report.schema.json（additionalProperties: false）
        allowed_report_keys = set(REPORT_SCHEMA["properties"].keys())
        required_report_keys = set(REPORT_SCHEMA["required"])
        self.assertTrue(required_report_keys <= set(body.keys()))
        self.assertTrue(set(body.keys()) <= allowed_report_keys)

        # 2) 超 6h 查詢 -> 422 out_of_horizon
        r_ooh = self.client.post(
            "/api/v1/agent/query",
            json={
                "query_text": "請問明天早上 8 點適合去西屯慢跑嗎？",
                "station_id": "32",
                "city": "臺中市",
                "population_group": "general",
                "timezone": "Asia/Taipei",
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_ooh.status_code, 422)
        self.assertEqual(r_ooh.json()["status"], "out_of_horizon")

        # 3) Live 模式 Server Time Policy：拒絕客戶端提供過舊的 as_of 冒充即時查詢
        live_service = AirGuardAPIService(
            default_mode="live",
            live_provider=SyntheticToolProvider(),
            env_file=Path("nonexistent_test.env"),
        )
        live_client = TestClient(create_app(service=live_service))
        r_old_asof = live_client.post(
            "/api/v1/agent/query",
            json={
                "query_text": "查詢測站 32 目前官方 AQI",
                "station_id": "32",
                "population_group": "general",
                "timezone": "Asia/Taipei",
                "as_of": "2020-01-01T00:00:00Z",
                "mode": "live",
            },
        )
        self.assertEqual(r_old_asof.status_code, 422)
        self.assertEqual(r_old_asof.json()["status"], "needs_input")

    def test_cors_payload_limit_rate_limit_and_openapi_contract_consistency(self):
        # 1) CORS 白名單：允許 http://localhost:3000，不允許惡意網域
        r_cors_ok = self.client.options(
            "/api/v1/health",
            headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"},
        )
        self.assertEqual(r_cors_ok.headers.get("access-control-allow-origin"), "http://localhost:3000")

        r_cors_bad = self.client.options(
            "/api/v1/health",
            headers={"Origin": "https://evil.invalid", "Access-Control-Request-Method": "GET"},
        )
        self.assertIsNone(r_cors_bad.headers.get("access-control-allow-origin"))

        # 2) Payload 大小上限 -> 413
        small_app = create_app(service=self.service, max_body_bytes=128, rate_limit_per_min=5)
        small_client = TestClient(small_app)
        r_big = small_client.post(
            "/api/v1/agent/query",
            json={"query_text": "x" * 400, "population_group": "general", "timezone": "Asia/Taipei"},
        )
        self.assertEqual(r_big.status_code, 413)

        # 3) Rate Limit -> 429
        rl_app = create_app(service=self.service, rate_limit_per_min=2)
        rl_client = TestClient(rl_app)
        payload = {"station_id": "32", "horizons": [1], "mode": "synthetic_demo"}
        self.assertEqual(rl_client.post("/api/v1/forecast", json=payload).status_code, 200)
        self.assertEqual(rl_client.post("/api/v1/forecast", json=payload).status_code, 200)
        r_429 = rl_client.post("/api/v1/forecast", json=payload)
        self.assertEqual(r_429.status_code, 429)
        self.assertEqual(r_429.json()["reason"], "rate_limit_exceeded")

        # 4) OpenAPI 契約與 w5-api.schema.json 版本一致且含全部 7 端點
        openapi = self.app.openapi()
        self.assertEqual(openapi["info"]["version"], W5_SCHEMA["properties"]["api_contract_version"]["const"])
        for path in (
            "/api/v1/health",
            "/api/v1/stations",
            "/api/v1/aqi",
            "/api/v1/history",
            "/api/v1/forecast",
            "/api/v1/activity/estimate",
            "/api/v1/agent/query",
        ):
            self.assertIn(path, openapi["paths"])


if __name__ == "__main__":
    unittest.main()
