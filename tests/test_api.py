"""W5｜FastAPI HTTP 端點、安全邊界、失效降級與契約一致性測試（全離線合成，不需 API Key）。"""
from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from airguard.agent import BoundedTimeoutExecutor, LiveW1W3ToolProvider, SyntheticToolProvider, ToolRegistry
from airguard.api import AirGuardAPIService, create_app
from airguard.ml import main as ml_cli_main
from airguard.moenv import UTC, DataError, FetchError, parse_hourly_pm25

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = REPO_ROOT / "data" / "fixtures"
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

        # 5) Streaming body cap（無 Content-Length 時逐塊計數並於超過上限時回傳 413）
        def _chunked_big():
            yield b'{"query_text":"'
            yield b"a" * 300
            yield b'"}'

        r_stream_big = small_client.post(
            "/api/v1/agent/query",
            content=_chunked_big(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(r_stream_big.status_code, 413)

    def test_blocker1_future_activity_never_substitutes_current_or_history_observations(self):
        # 1) ChatGPT Review 原始重現案例：missing_model + 未來 +1h + 1h -> 絕不可用當下 AQX_P_432 或歷史 AQX_P_13 冒充 100% 覆蓋
        r_mm_1h = self.client.post(
            "/api/v1/activity/estimate",
            json={
                "station_id": "32",
                "population_group": "general",
                "candidate_horizons": [1],
                "duration_hours": 1.0,
                "mode": "synthetic_demo",
                "scenario": "missing_model",
            },
        )
        self.assertEqual(r_mm_1h.status_code, 503)
        b_mm_1h = r_mm_1h.json()
        self.assertEqual(b_mm_1h["status"], "unavailable")
        self.assertIsNone(b_mm_1h["window_comparison"])
        exp1 = b_mm_1h["exposure_estimate"]
        self.assertEqual(exp1["status"], "unavailable")
        self.assertIsNone(exp1["exposure_index_ug_h_m3"])
        self.assertEqual(exp1["coverage_ratio"], 0.0)
        self.assertEqual(exp1["verified_future_coverage_ratio"], 0.0)
        self.assertEqual(exp1["covered_duration_h"], 0.0)
        self.assertIsNone(exp1["segments"][0]["concentration_ug_m3"])
        self.assertNotIn("AQX_P_432", exp1["segments"][0]["concentration_source"])
        self.assertNotIn("AQX_P_13", exp1["segments"][0]["concentration_source"])

        # 2) missing_model + 未來 +1h + 2h -> 0% 覆蓋、兩段皆為 null
        r_mm_2h = self.client.post(
            "/api/v1/activity/estimate",
            json={
                "station_id": "32",
                "population_group": "general",
                "candidate_horizons": [1],
                "duration_hours": 2.0,
                "mode": "synthetic_demo",
                "scenario": "missing_model",
            },
        )
        self.assertEqual(r_mm_2h.status_code, 503)
        exp2 = r_mm_2h.json()["exposure_estimate"]
        self.assertIsNone(exp2["exposure_index_ug_h_m3"])
        self.assertEqual(exp2["coverage_ratio"], 0.0)
        self.assertEqual(exp2["missing_duration_h"], 2.0)

        # 3) 明確傳入 source_preference="official_observed_pm25" 或 "history" 用於未來時段 -> 422 拒絕偷換
        for bad_pref in ("official_observed_pm25", "history"):
            r_pref = self.client.post(
                "/api/v1/activity/estimate",
                json={
                    "station_id": "32",
                    "population_group": "general",
                    "candidate_horizons": [1],
                    "duration_hours": 1.0,
                    "source_preference": bad_pref,
                    "mode": "synthetic_demo",
                },
            )
            self.assertEqual(r_pref.status_code, 422)
            bp = r_pref.json()
            self.assertEqual(bp["status"], "needs_input")
            self.assertEqual(bp["reason"], "future_window_requires_verified_forecast")
            self.assertIsNone(bp["exposure_estimate"])

        # 4) Live provider 僅有歷史與過期/快取 AQI、缺少未來預測 -> 503 unavailable、coverage_ratio=0
        now_dt = datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC)
        hist_only_provider = SyntheticToolProvider(
            aqi_by_station={
                "32": {
                    "source_id": "AQX_P_432",
                    "station_id": "32",
                    "station_name": "西屯",
                    "official_aqi": 72,
                    "observed_pm25_ug_m3": 24.0,
                    "published_at_utc": (now_dt - timedelta(hours=5)).isoformat(),
                    "retrieved_at_utc": now_dt.isoformat(),
                    "is_cached": True,
                }
            },
            history_by_station={
                "32": {
                    "status": "ok",
                    "observations": [
                        {
                            "station_id": "32",
                            "observed_at_utc": (now_dt - timedelta(hours=i)).isoformat(),
                            "value_ug_m3": 20.0 + i,
                            "unit": "μg/m³",
                            "quality_flag": "ok",
                        }
                        for i in range(24, -1, -1)
                    ],
                }
            },
            forecast_by_station={},
        )
        live_no_fc_svc = AirGuardAPIService(
            default_mode="live",
            live_provider=hist_only_provider,
            now_fn=lambda: now_dt,
            env_file=Path("nonexistent_test.env"),
        )
        live_client = TestClient(create_app(service=live_no_fc_svc))
        r_live = live_client.post(
            "/api/v1/activity/estimate",
            json={"station_id": "32", "population_group": "general", "candidate_horizons": [1, 3], "duration_hours": 1.0, "mode": "live"},
        )
        self.assertEqual(r_live.status_code, 503)
        bl = r_live.json()
        self.assertEqual(bl["status"], "unavailable")
        self.assertEqual(bl["exposure_estimate"]["coverage_ratio"], 0.0)
        self.assertIsNone(bl["exposure_estimate"]["exposure_index_ug_h_m3"])

        # 5) stale_aqi 情境下若有合法 W3 預測：官方指引降級，但未來暴露僅用模型預測（不混用過期 AQI PM2.5）
        r_stale_with_fc = self.client.post(
            "/api/v1/activity/estimate",
            json={"station_id": "32", "population_group": "general", "candidate_horizons": [1, 3], "duration_hours": 1.0, "mode": "synthetic_demo", "scenario": "stale_aqi"},
        )
        self.assertEqual(r_stale_with_fc.status_code, 200)
        bs = r_stale_with_fc.json()
        self.assertEqual(bs["status"], "partial")
        self.assertEqual(bs["official_guidance"]["status"], "unavailable")
        self.assertTrue(bs["exposure_estimate"]["segments"][0]["concentration_source"].startswith("model_pm25:"))

    def test_major3_live_forecast_utc_hourly_slot_alignment_and_anti_masking_staleness(self):
        # 建立真實 W3 合成模型封包（測站 999），驗證 live 模式非整點伺服器時間（如 14:35:12 UTC）能正確對齊整點時槽並防止掩蓋過期
        payload = json.loads((FIXTURES_DIR / "aqx_p_13_ml_synthetic.json").read_text(encoding="utf-8"))
        # 取得合成 fixture 最後一筆合法觀測時間（2026-10-10T03:00:00+00:00 -> 將其平移對齊至 2026-12-01T14:00:00+00:00 進行整合測試）
        # 更直接：直接以 fixture 原日期最後整點 2026-10-10T03:00:00Z + 35m12s -> server_now = 2026-10-10T03:35:12.654321Z！
        with tempfile.TemporaryDirectory() as tmpdir:
            bundle_dir = Path(tmpdir) / "bundle_999"
            with redirect_stdout(io.StringIO()):
                rc = ml_cli_main([
                    "--input", str(FIXTURES_DIR / "aqx_p_13_ml_synthetic.json"),
                    "--rolling-folds", "2",
                    "--fast-grid",
                    "--source-kind", "synthetic",
                    "--save-models-dir", str(bundle_dir),
                ])
            self.assertEqual(rc, 0)

            class _FakeHourlyMOENVClient:
                def fetch(self, dataset, **kwargs):
                    if dataset == "AQX_P_07":
                        return {"records": [{"siteid": "999", "sitename": "西屯測試站", "county": "臺中市", "twd97lon": "120.6169", "twd97lat": "24.1622"}]}
                    if dataset == "AQX_P_432":
                        # 2026-10-10 11:00 TST == 2026-10-10 03:00 UTC（與 server_now 03:35:12 UTC 相差 35 分鐘 -> current）
                        return {"records": [{"siteid": "999", "sitename": "西屯測試站", "county": "臺中市", "aqi": "56", "pm2.5": "16.5", "publishtime": "2026/10/10 11:00:00"}]}
                    raise AssertionError(f"Unexpected dataset {dataset}")

                def fetch_pages(self, dataset, **kwargs):
                    return {"records": payload["records"], "provenance": {"retrieved_at_utc": "2026-10-10T03:35:12+00:00"}}

            live_provider = LiveW1W3ToolProvider(
                client=_FakeHourlyMOENVClient(),  # type: ignore[arg-type]
                model_bundle_dir=bundle_dir,
                allow_synthetic_model_bundle=True,
            )

            # 1) 非整點伺服器時間 03:35:12.654321 UTC，而觀測為 03:00 / 02:00 / ... 整點 -> 必須成功對齊 03:00 UTC 並產出 1/3/6h 預測
            server_now_fresh = datetime(2026, 10, 10, 3, 35, 12, 654321, tzinfo=UTC)
            svc_fresh = AirGuardAPIService(
                default_mode="live",
                live_provider=live_provider,
                now_fn=lambda: server_now_fresh,
                env_file=Path("nonexistent_test.env"),
            )
            client_fresh = TestClient(create_app(service=svc_fresh))
            r_fc = client_fresh.post(
                "/api/v1/forecast",
                json={"station_id": "999", "horizons": [1, 3, 6], "mode": "live"},
            )
            self.assertEqual(r_fc.status_code, 200)
            bf = r_fc.json()
            self.assertEqual(bf["status"], "ok")
            self.assertEqual(bf["server_time_utc"], server_now_fresh.isoformat())
            self.assertEqual(bf["origin_at_utc"], "2026-10-10T03:00:00+00:00")
            self.assertEqual(bf["latest_valid_observed_at_utc"], "2026-10-10T03:00:00+00:00")
            self.assertGreater(bf["slot_alignment_lag_minutes"], 35.0)
            self.assertEqual([f["horizon_hours"] for f in bf["forecasts"]], [1, 3, 6])
            self.assertEqual([f["target_at"] for f in bf["forecasts"]], [
                "2026-10-10T04:00:00+00:00",
                "2026-10-10T06:00:00+00:00",
                "2026-10-10T09:00:00+00:00",
            ])

            # 2) Agent 端點同步支援非整點 server_now + 整點 forecast_origin，並通過 verify_output
            r_ag = client_fresh.post(
                "/api/v1/agent/query",
                json={
                    "query_text": "查詢測站 999 未來 1h 與 3h 預測",
                    "station_id": "999",
                    "city": "臺中市",
                    "population_group": "general",
                    "timezone": "Asia/Taipei",
                    "mode": "live",
                },
            )
            self.assertEqual(r_ag.status_code, 200)
            bag = r_ag.json()
            self.assertEqual(bag["status"], "ok")
            self.assertTrue(bag["verification"]["passed"])
            self.assertEqual(bag["forecasts"][0]["origin_at"], "2026-10-10T03:00:00+00:00")

            # 3) 防掩蓋過期測試：取得 fixture 最後一筆合法觀測時刻 last_valid_dt；
            #    設 server_now = last_valid_dt + 2h35m12s（整點對齊後距 last_valid_dt 僅 2h，
            #    但距真實伺服器時間已達 2.587h > 2.0h）-> 必須安全拒絕（503 stale_observations）！
            parsed_rows = parse_hourly_pm25(payload)
            last_valid_iso = max(
                r["observed_at_utc"]
                for r in parsed_rows
                if r.get("quality_flag") == "ok" and r.get("value_ug_m3") is not None
            )
            last_valid_dt = datetime.fromisoformat(last_valid_iso)
            server_now_border_stale = last_valid_dt + timedelta(hours=2, minutes=35, seconds=12)
            svc_border = AirGuardAPIService(
                default_mode="live",
                live_provider=live_provider,
                now_fn=lambda: server_now_border_stale,
                env_file=Path("nonexistent_test.env"),
            )
            client_border = TestClient(create_app(service=svc_border))
            r_border = client_border.post(
                "/api/v1/forecast",
                json={"station_id": "999", "horizons": [1, 3, 6], "mode": "live"},
            )
            self.assertEqual(r_border.status_code, 503)
            self.assertEqual(r_border.json()["status"], "unavailable")
            self.assertEqual(r_border.json()["reason"], "stale_observations")

            # 4) 保留 W4 防止 LLM 改寫預測起點的安全限制
            reg = ToolRegistry(
                live_provider,
                request_as_of_utc=server_now_fresh,
                request_forecast_origin_utc=datetime(2026, 10, 10, 3, 0, 0, tzinfo=UTC),
            )
            reg.execute("get_pm25_history", {"station_id": "999", "hours": 48})
            bad_override = reg.execute(
                "forecast_pm25",
                {"station_id": "999", "origin_at_utc": "2026-10-10T02:00:00+00:00", "horizons": [1]},
            )
            self.assertEqual(bad_override["status"], "unavailable")
            self.assertEqual(bad_override["reason"], "forecast_origin_override_rejected")

    def test_major4_history_real_range_bounds_and_historical_range_not_supported(self):
        # 1) 合成 24h 視窗內的合法近期區間 -> 200 並回傳 requested_range 與 accessible_range
        r_recent = self.client.get(
            "/api/v1/history",
            params={
                "station_id": "32",
                "start_at": "2026-11-30T12:00:00Z",
                "end_at": "2026-12-01T06:00:00Z",
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_recent.status_code, 200)
        br = r_recent.json()
        self.assertEqual(br["quality"]["slots"], 19)
        self.assertEqual(br["requested_range"]["start_at_utc"], "2026-11-30T12:00:00+00:00")
        self.assertIsNotNone(br["accessible_range"])

        # 2) 一週前的合法日期範圍超出合成 24h 視窗 -> 必須回 503 historical_range_not_supported（不得誤報 0 筆）
        r_week_ago = self.client.get(
            "/api/v1/history",
            params={
                "station_id": "32",
                "start_at": "2026-11-23T06:00:00Z",
                "end_at": "2026-11-24T06:00:00Z",
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_week_ago.status_code, 503)
        bw = r_week_ago.json()
        self.assertEqual(bw["status"], "unavailable")
        self.assertEqual(bw["reason"], "historical_range_not_supported")
        self.assertIsNotNone(bw["accessible_range"])

        # 3) 單側僅提供 start_at（超過 168h 前）-> 422 history_window_exceeds_168h
        r_start_too_old = self.client.get(
            "/api/v1/history",
            params={"station_id": "32", "start_at": "2026-11-20T00:00:00Z", "mode": "synthetic_demo"},
        )
        self.assertEqual(r_start_too_old.status_code, 422)
        self.assertEqual(r_start_too_old.json()["reason"], "history_window_exceeds_168h")

        # 4) 單側僅提供 start_at（12h 內）-> 成功回傳 [start_at, as_of_utc]
        r_only_start = self.client.get(
            "/api/v1/history",
            params={"station_id": "32", "start_at": "2026-11-30T18:00:00Z", "mode": "synthetic_demo"},
        )
        self.assertEqual(r_only_start.status_code, 200)
        self.assertEqual(r_only_start.json()["quality"]["slots"], 13)

        # 5) 單側僅提供 end_at + hours=6 -> 成功回傳 [end_at - 6h, end_at]
        r_only_end = self.client.get(
            "/api/v1/history",
            params={"station_id": "32", "end_at": "2026-12-01T00:00:00Z", "hours": 6, "mode": "synthetic_demo"},
        )
        self.assertEqual(r_only_end.status_code, 200)
        self.assertEqual(r_only_end.json()["quality"]["slots"], 7)

        # 6) end_at 落在未來 -> 422 out_of_horizon
        r_future = self.client.get(
            "/api/v1/history",
            params={"station_id": "32", "end_at": "2026-12-02T00:00:00Z", "mode": "synthetic_demo"},
        )
        self.assertEqual(r_future.status_code, 422)
        self.assertEqual(r_future.json()["status"], "out_of_horizon")
        self.assertEqual(r_future.json()["reason"], "future_history_timestamp_rejected")

        # 7) 雙側區間超過 168h -> 422 history_window_exceeds_168h
        r_gt_168 = self.client.get(
            "/api/v1/history",
            params={
                "station_id": "32",
                "start_at": "2026-11-20T00:00:00Z",
                "end_at": "2026-11-30T00:00:00Z",
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_gt_168.status_code, 422)
        self.assertEqual(r_gt_168.json()["reason"], "history_window_exceeds_168h")

        # 8) 具備 10 天資料的 provider 真正可查一週前的 24h 區間（不被 hours=24 截斷）
        anchor = datetime(2026, 12, 1, 6, 0, 0, tzinfo=UTC)
        ten_day_obs = [
            {
                "station_id": "32",
                "observed_at_utc": (anchor - timedelta(hours=h)).isoformat(),
                "value_ug_m3": 15.0 + (h % 10),
                "unit": "μg/m³",
                "quality_flag": "ok",
            }
            for h in range(240, -1, -1)
        ]
        wide_provider = SyntheticToolProvider(
            history_by_station={"32": {"status": "ok", "observations": ten_day_obs}}
        )
        wide_svc = AirGuardAPIService(
            default_mode="live",
            live_provider=wide_provider,
            now_fn=lambda: anchor,
            env_file=Path("nonexistent_test.env"),
        )
        wide_client = TestClient(create_app(service=wide_svc))
        r_hist_ok = wide_client.get(
            "/api/v1/history",
            params={
                "station_id": "32",
                "start_at": "2026-11-23T06:00:00Z",
                "end_at": "2026-11-24T06:00:00Z",
                "mode": "live",
            },
        )
        self.assertEqual(r_hist_ok.status_code, 200)
        b_ok = r_hist_ok.json()
        self.assertEqual(b_ok["status"], "ok")
        self.assertEqual(b_ok["quality"]["slots"], 25)
        self.assertEqual(b_ok["observations"][0]["observed_at_utc"], "2026-11-23T06:00:00+00:00")
        self.assertEqual(b_ok["observations"][-1]["observed_at_utc"], "2026-11-24T06:00:00+00:00")

        # 9) requested end 超出資料來源最新時刻（部分時間覆蓋）-> 200 partial + partial_temporal_coverage
        r_tail = wide_client.get(
            "/api/v1/history",
            params={
                "station_id": "32",
                "start_at": "2026-11-30T12:00:00Z",
                "end_at": "2026-12-01T06:00:00Z",
                "mode": "live",
            },
        )
        self.assertEqual(r_tail.status_code, 200)
        # 驗證當資料最新只到 12-01T03:00Z 但查詢到 12-01T06:00Z 時回報 partial_temporal_coverage
        lagged_obs = [o for o in ten_day_obs if o["observed_at_utc"] <= "2026-12-01T03:00:00+00:00"]
        lagged_svc = AirGuardAPIService(
            default_mode="live",
            live_provider=SyntheticToolProvider(history_by_station={"32": {"status": "ok", "observations": lagged_obs}}),
            now_fn=lambda: anchor,
            env_file=Path("nonexistent_test.env"),
        )
        lagged_client = TestClient(create_app(service=lagged_svc))
        r_partial_tail = lagged_client.get(
            "/api/v1/history",
            params={
                "station_id": "32",
                "start_at": "2026-12-01T00:00:00Z",
                "end_at": "2026-12-01T06:00:00Z",
                "mode": "live",
            },
        )
        self.assertEqual(r_partial_tail.status_code, 200)
        bp = r_partial_tail.json()
        self.assertEqual(bp["status"], "partial")
        self.assertEqual(bp["reason"], "partial_temporal_coverage")
        self.assertEqual(bp["accessible_range"]["max_observed_at_utc"], "2026-12-01T03:00:00+00:00")

    def test_r2_major_history_range_timeout_pool_exhaustion_upstream_503_and_true_bug_500(self):
        anchor = datetime(2026, 12, 1, 6, 0, 0, tzinfo=UTC)
        hist_required = set(W5_SCHEMA["$defs"]["HistoryResponse"]["required"])
        valid_params = {
            "station_id": "32",
            "start_at": "2026-11-30T12:00:00Z",
            "end_at": "2026-12-01T06:00:00Z",
            "mode": "live",
        }

        # 1) Deterministic instant TimeoutError（零 sleep 10s 等待）-> HTTP 503 + history_range_timeout + 完整契約欄位
        class _InstantTimeoutExecutor:
            def run_with_deadline(self, fn, *, timeout_sec: float, label: str = "task"):
                raise TimeoutError("simulated upstream timeout /secret/path MOENV_API_KEY=SECRET_TIMEOUT_1")

        timeout_svc = AirGuardAPIService(
            default_mode="live",
            live_provider=SyntheticToolProvider(),
            tool_executor=_InstantTimeoutExecutor(),  # type: ignore[arg-type]
            now_fn=lambda: anchor,
            history_range_timeout_sec=0.5,
            env_file=Path("nonexistent_test.env"),
        )
        timeout_client = TestClient(create_app(service=timeout_svc))
        r_to = timeout_client.get("/api/v1/history", params=valid_params)
        self.assertEqual(r_to.status_code, 503)
        b_to = r_to.json()
        self.assertTrue(hist_required <= set(b_to.keys()))
        self.assertEqual(b_to["status"], "unavailable")
        self.assertEqual(b_to["reason"], "history_range_timeout")
        self.assertEqual(b_to["observations"], [])
        self.assertEqual(b_to["requested_range"]["start_at_utc"], "2026-11-30T12:00:00+00:00")
        self.assertEqual(b_to["requested_range"]["end_at_utc"], "2026-12-01T06:00:00+00:00")
        self.assertEqual(b_to["quality"]["slots"], 0)
        self.assertTrue(b_to["trace_id"])
        raw_to = json.dumps(b_to, ensure_ascii=False)
        self.assertNotIn("SECRET_TIMEOUT_1", raw_to)
        self.assertNotIn("/secret/path", raw_to)

        # 2) 飽和共享 BoundedTimeoutExecutor(max_concurrent_workers=1) -> 逾時 503、滿載 503、釋放後仍可正常服務 200
        started_evt = threading.Event()
        release_evt = threading.Event()
        block_first = {"flag": True}

        class _ControllableHistoryProvider(SyntheticToolProvider):
            def fetch_pm25_history_range(self, *, station_id, start_at_utc, end_at_utc, timeout_sec=None):
                if block_first["flag"]:
                    block_first["flag"] = False
                    started_evt.set()
                    release_evt.wait(timeout=2.0)
                return super().fetch_pm25_history_range(
                    station_id=station_id,
                    start_at_utc=start_at_utc,
                    end_at_utc=end_at_utc,
                    timeout_sec=timeout_sec,
                )

        healthy_obs = [
            {
                "station_id": "32",
                "observed_at_utc": (anchor - timedelta(hours=h)).isoformat(),
                "value_ug_m3": 18.0 + (h % 5),
                "unit": "μg/m³",
                "quality_flag": "ok",
            }
            for h in range(24, -1, -1)
        ]
        shared_exec = BoundedTimeoutExecutor(max_concurrent_workers=1, name_prefix="test-hist-pool")
        pool_provider = _ControllableHistoryProvider(
            history_by_station={"32": {"status": "ok", "observations": healthy_obs}}
        )
        pool_svc = AirGuardAPIService(
            default_mode="live",
            live_provider=pool_provider,
            tool_executor=shared_exec,
            now_fn=lambda: anchor,
            history_range_timeout_sec=0.05,
            env_file=Path("nonexistent_test.env"),
        )
        pool_client = TestClient(create_app(service=pool_svc))

        try:
            # 第一次請求觸發 0.05s 逾時，佔住唯一 worker
            r_first = pool_client.get("/api/v1/history", params=valid_params)
            self.assertEqual(r_first.status_code, 503)
            self.assertEqual(r_first.json()["reason"], "history_range_timeout")
            self.assertTrue(started_evt.wait(timeout=1.0))

            # 第二次請求在唯一 worker 仍被佔用時抵達 -> 立即回 HTTP 503 history_worker_pool_exhausted（絕非 500）
            r_exhausted = pool_client.get("/api/v1/history", params=valid_params)
            self.assertEqual(r_exhausted.status_code, 503)
            b_ex = r_exhausted.json()
            self.assertTrue(hist_required <= set(b_ex.keys()))
            self.assertEqual(b_ex["status"], "unavailable")
            self.assertEqual(b_ex["reason"], "history_worker_pool_exhausted")
            self.assertEqual(b_ex["observations"], [])
            self.assertEqual(b_ex["requested_range"]["start_at_utc"], "2026-11-30T12:00:00+00:00")
        finally:
            release_evt.set()

        # 等待被阻塞的 worker 結束釋放配額後，同一 FastAPI 服務仍可正常處理後續請求（HTTP 200）
        deadline = datetime.now(UTC) + timedelta(seconds=2)
        while shared_exec.active_workers > 0 and datetime.now(UTC) < deadline:
            threading.Event().wait(0.01)
        self.assertEqual(shared_exec.active_workers, 0)

        r_recovered = pool_client.get("/api/v1/history", params=valid_params)
        self.assertEqual(r_recovered.status_code, 200)
        self.assertEqual(r_recovered.json()["status"], "ok")
        self.assertEqual(r_recovered.json()["quality"]["slots"], 19)

        # 3) 可預期上游資料來源失效（FetchError / DataError）-> HTTP 503 且不洩漏金鑰或路徑
        for err_cls in (FetchError, DataError):
            class _UpstreamFailProvider(SyntheticToolProvider):
                def fetch_pm25_history_range(self, **kwargs):
                    raise err_cls("upstream failed MOENV_API_KEY=SECRET_UPSTREAM_9 C:\\private\\key.pem")

            up_svc = AirGuardAPIService(
                default_mode="live",
                live_provider=_UpstreamFailProvider(),
                now_fn=lambda: anchor,
                env_file=Path("nonexistent_test.env"),
            )
            up_client = TestClient(create_app(service=up_svc))
            r_up = up_client.get("/api/v1/history", params=valid_params)
            self.assertEqual(r_up.status_code, 503)
            b_up = r_up.json()
            self.assertTrue(hist_required <= set(b_up.keys()))
            self.assertEqual(b_up["status"], "unavailable")
            self.assertEqual(b_up["reason"], "history_upstream_unavailable")
            self.assertEqual(b_up["observations"], [])
            raw_up = json.dumps(b_up, ensure_ascii=False)
            self.assertNotIn("SECRET_UPSTREAM_9", raw_up)
            self.assertNotIn("key.pem", raw_up)

        # 4) 真正未預期之程式缺陷（RuntimeError）必須保留 HTTP 500（絕不可吞掉所有 Exception 偽裝成 503），且 500 仍去敏
        class _UnexpectedBugProvider(SyntheticToolProvider):
            def fetch_pm25_history_range(self, **kwargs):
                raise RuntimeError("real programming bug MOENV_API_KEY=SECRET_BUG_500 /internal/bug.py")

        bug_svc = AirGuardAPIService(
            default_mode="live",
            live_provider=_UnexpectedBugProvider(),
            now_fn=lambda: anchor,
            env_file=Path("nonexistent_test.env"),
        )
        bug_client = TestClient(create_app(service=bug_svc), raise_server_exceptions=False)
        r_bug = bug_client.get("/api/v1/history", params=valid_params)
        self.assertEqual(r_bug.status_code, 500)
        b_bug = r_bug.json()
        self.assertEqual(b_bug["reason"], "internal_server_error")
        self.assertTrue(b_bug["trace_id"])
        raw_bug = json.dumps(b_bug, ensure_ascii=False)
        self.assertNotIn("SECRET_BUG_500", raw_bug)
        self.assertNotIn("/internal/bug.py", raw_bug)
        self.assertNotIn("Traceback", raw_bug)

    def test_pr56_r1_activity_estimate_mixed_station_fail_closed_and_duration_precision(self):
        """PR #56 R1 P1/P2：W5 /api/v1/activity/estimate 驗證混合測站預測 fail-closed 與極短／邊界時長精度契約。"""
        anchor = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
        # 1) P1：Live Provider 回傳混合測站（本站 32 + 異站 28）預測 -> W5 API 必須 fail-closed 不可輸出未來暴露數值
        mixed_provider = SyntheticToolProvider(
            stations=[{"station_id": "32", "station_name": "西屯", "county": "臺中市"}],
            aqi_by_station={
                "32": {
                    "station_id": "32",
                    "station_name": "西屯",
                    "official_aqi": 52,
                    "observed_pm25_ug_m3": 16.0,
                    "published_at_utc": "2026-12-01T05:00:00+00:00",
                    "retrieved_at_utc": "2026-12-01T06:00:00+00:00",
                }
            },
            history_by_station={
                "32": {
                    "status": "ok",
                    "station_id": "32",
                    "retrieved_at_utc": "2026-12-01T06:00:00+00:00",
                    "observations": [
                        {"station_id": "32", "observed_at_utc": f"2026-12-01T{h:02d}:00:00+00:00", "value_ug_m3": 15.0, "quality_flag": "ok"}
                        for h in range(0, 6)
                    ],
                }
            },
            forecast_by_station={
                "32": {
                    "status": "ok",
                    "station_id": "32",
                    "forecasts": [
                        {
                            "station_id": "32",
                            "horizon_hours": 1,
                            "status": "ok",
                            "pm25_ug_m3": 16.0,
                            "model_version": "w3-synth-v1",
                            "origin_at": "2026-12-01T06:00:00+00:00",
                            "target_at": "2026-12-01T07:00:00+00:00",
                            "error_reference": {"mae_ug_m3": 2.0},
                        },
                        {
                            "station_id": "28",
                            "horizon_hours": 3,
                            "status": "ok",
                            "pm25_ug_m3": 44.0,
                            "model_version": "w3-synth-v1",
                            "origin_at": "2026-12-01T06:00:00+00:00",
                            "target_at": "2026-12-01T09:00:00+00:00",
                            "error_reference": {"mae_ug_m3": 3.0},
                        },
                    ],
                }
            },
            retrieved_at_utc="2026-12-01T06:00:00+00:00",
        )
        mixed_svc = AirGuardAPIService(
            default_mode="live",
            live_provider=mixed_provider,
            now_fn=lambda: anchor,
            env_file=Path("nonexistent_test.env"),
        )
        mixed_client = TestClient(create_app(service=mixed_svc))
        r_mixed = mixed_client.post(
            "/api/v1/activity/estimate",
            json={
                "station_id": "32",
                "population_group": "general",
                "candidate_horizons": [1, 3],
                "duration_hours": 1.0,
                "mode": "live",
            },
        )
        self.assertEqual(r_mixed.status_code, 503)
        b_mixed = r_mixed.json()
        self.assertEqual(b_mixed["status"], "unavailable")
        self.assertEqual(b_mixed["exposure_estimate"]["status"], "unavailable")
        self.assertIsNone(b_mixed["exposure_estimate"]["exposure_index_ug_h_m3"])
        self.assertEqual(b_mixed["exposure_estimate"]["coverage_ratio"], 0.0)

        # 2) P2：極短正數 1e-5 必回 HTTP 422（不進計算變 0 長度）；最小邊界 0.0001 與 1.00004 必正常回應且 segments／coverage 一致
        r_tiny = self.client.post(
            "/api/v1/activity/estimate",
            json={
                "station_id": "32",
                "population_group": "general",
                "candidate_horizons": [1, 3],
                "duration_hours": 1e-5,
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_tiny.status_code, 422)

        r_min = self.client.post(
            "/api/v1/activity/estimate",
            json={
                "station_id": "32",
                "population_group": "general",
                "candidate_horizons": [1, 3],
                "duration_hours": 0.0001,
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_min.status_code, 200)
        b_min = r_min.json()
        self.assertEqual(b_min["exposure_estimate"]["status"], "ok")
        self.assertEqual(b_min["exposure_estimate"]["coverage_ratio"], 1.0)
        self.assertAlmostEqual(b_min["exposure_estimate"]["total_duration_h"], 0.0001, places=6)

        r_edge = self.client.post(
            "/api/v1/activity/estimate",
            json={
                "station_id": "32",
                "population_group": "general",
                "candidate_horizons": [1, 3],
                "duration_hours": 1.00004,
                "mode": "synthetic_demo",
            },
        )
        self.assertEqual(r_edge.status_code, 200)
        b_edge = r_edge.json()
        self.assertEqual(b_edge["status"], "partial")
        self.assertEqual(b_edge["exposure_estimate"]["status"], "partial")
        self.assertLess(b_edge["exposure_estimate"]["coverage_ratio"], 1.0)
        self.assertGreater(b_edge["exposure_estimate"]["missing_duration_h"], 0.0)
        segs = b_edge["exposure_estimate"]["segments"]
        self.assertEqual(len(segs), 2)
        self.assertGreater(segs[1]["duration_h"], 0.0)
        self.assertAlmostEqual(sum(s["duration_h"] for s in segs), 1.00004, places=9)


if __name__ == "__main__":
    unittest.main()
