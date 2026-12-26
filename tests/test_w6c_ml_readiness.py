"""W6c1｜W3 模型封包前置驗收、Live PM2.5 因果融合、離線端到端推論與 W6c Smoke 分流回歸測試（零外網、零真實金鑰）。"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping
from unittest.mock import patch

from fastapi.testclient import TestClient

from airguard.agent import LiveW1W3ToolProvider
from airguard.api import AirGuardAPIService, create_app
from airguard.baselines import load_hourly_pm25_source
from airguard.live_history import (
    HOURLY_FUSION_CONTRACT_VERSION,
    aqi_record_to_hourly_pm25_observation,
    evaluate_freshness_gate_on_oof_samples,
    fuse_hourly_pm25_observations,
)
from airguard.ml import (
    ModelCompatibilityError,
    PM25ForecastService,
    evaluate_station_ml,
    export_selected_model_bundle,
    save_model_bundle,
)
from airguard.moenv import TW, UTC, parse_aqi

REPO_ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_ML_FIXTURE = REPO_ROOT / "data" / "fixtures" / "aqx_p_13_ml_synthetic.json"
PREFLIGHT_SCRIPT_PATH = REPO_ROOT / "scripts" / "w6c_model_preflight.py"
W6B_SMOKE_SCRIPT_PATH = REPO_ROOT / "scripts" / "w6b_live_moenv_smoke.py"
W6C_SMOKE_SCRIPT_PATH = REPO_ROOT / "scripts" / "w6c_live_ml_smoke.py"
W6C_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "w6c-live-ml-smoke.yml"

FIXED_NOW_UTC = datetime(2026, 12, 21, 8, 25, 10, tzinfo=UTC)  # 16:25:10 TST -> origin = 08:00Z (16:00 TST)
FIXED_ORIGIN_UTC = datetime(2026, 12, 21, 8, 0, 0, tzinfo=UTC)
SYNTH_STATION_ID = "999"  # data/fixtures/aqx_p_13_ml_synthetic.json 專用合成測站 ID，絕不與正式臺中六站混淆


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeFusedLiveProvider(LiveW1W3ToolProvider):
    """離線模擬可注入因果逐時觀測（如日更 AQX_P_13 或已融合 AQX_P_13+AQX_P_432）與可信任測試模型封包之 Live Provider。"""

    def __init__(
        self,
        *,
        observations: list[dict[str, Any]],
        forecast_service: PM25ForecastService | None,
        aqi_record: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(client=None, forecast_service=forecast_service)
        self._obs = [dict(r) for r in observations]
        self._aqi_rec = aqi_record or {
            "source_id": "AQX_P_432",
            "station_id": SYNTH_STATION_ID,
            "station_name": "示例測站（合成資料）",
            "county": "臺中市",
            "official_aqi": 56,
            "aqi_status": "ok",
            "observed_pm25_ug_m3": 18.5,
            "pm25_status": "ok",
            "pm25_moving_avg_ug_m3": 17.2,
            "pm25_moving_avg_status": "ok",
            "published_at_utc": FIXED_ORIGIN_UTC.isoformat(),
            "retrieved_at_utc": FIXED_NOW_UTC.isoformat(),
        }

    def fetch_stations(self, *, county: str | None = None, limit: int = 100, timeout_sec: float | None = None) -> dict[str, Any]:
        return {
            "status": "ok",
            "reason": None,
            "stations": [
                {
                    "station_id": SYNTH_STATION_ID,
                    "station_name": "示例測站（合成資料）",
                    "county": "臺中市",
                    "township": "西屯區",
                    "site_type": "一般站",
                    "longitude_twd97": 120.616917,
                    "latitude_twd97": 24.162197,
                    "coordinate_status": "ok",
                }
            ],
            "source_id": "AQX_P_07",
            "source_url": "https://data.moenv.gov.tw/dataset/detail/AQX_P_07",
            "retrieved_at_utc": FIXED_NOW_UTC.isoformat(),
        }

    def fetch_official_aqi(self, *, station_id: str, timeout_sec: float | None = None) -> dict[str, Any]:
        return {
            "status": "ok",
            "reason": None,
            "record": dict(self._aqi_rec),
            "source_id": "AQX_P_432",
            "source_url": "https://data.moenv.gov.tw/dataset/detail/AQX_P_432",
            "retrieved_at_utc": FIXED_NOW_UTC.isoformat(),
        }

    def fetch_pm25_history(
        self,
        *,
        station_id: str,
        hours: int = 24,
        as_of_utc: datetime | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        rows = [dict(r) for r in self._obs if str(r.get("station_id")) == str(station_id)]
        if hours > 0 and len(rows) > hours:
            rows = rows[-hours:]
        ok_n = sum(1 for r in rows if r.get("quality_flag") == "ok" and r.get("value_ug_m3") is not None)
        miss_n = sum(1 for r in rows if r.get("quality_flag") == "missing")
        inv_n = sum(1 for r in rows if r.get("quality_flag") == "invalid")
        slots = len(rows)
        return {
            "status": "ok" if rows else "unavailable",
            "reason": None if rows else "pm25_history_unavailable",
            "observations": rows,
            "quality": {
                "slots": slots,
                "ok": ok_n,
                "missing": miss_n,
                "invalid": inv_n,
                "valid_ratio": round(ok_n / slots, 4) if slots > 0 else None,
            },
            "source_id": "AQX_P_13",
            "source_url": "https://data.moenv.gov.tw/dataset/detail/AQX_P_13",
            "retrieved_at_utc": FIXED_NOW_UTC.isoformat(),
        }


def _make_hourly_series(
    *,
    station_id: str = "32",
    end_utc: datetime,
    hours: int = 48,
    source_id: str = "AQX_P_13",
    retrieved_at_utc: datetime | None = None,
    base_val: float = 16.0,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    start = end_utc - timedelta(hours=hours - 1)
    for i in range(hours):
        dt = start + timedelta(hours=i)
        if retrieved_at_utc is not None:
            ret_dt = max(retrieved_at_utc, dt)
        elif source_id == "AQX_P_432":
            # 模擬每小時持久化快照：於觀測整點後 10 分鐘擷取入庫
            ret_dt = dt + timedelta(minutes=10)
        else:
            # 模擬 AQX_P_13 每日批次於查詢前 1 小時取得
            ret_dt = max(FIXED_NOW_UTC - timedelta(hours=1), dt)
        pub_dt = dt if source_id == "AQX_P_432" else None
        avail_dt = max(pub_dt, ret_dt) if pub_dt is not None else ret_dt
        rows.append(
            {
                "source_id": source_id,
                "station_id": station_id,
                "station_name": "西屯",
                "pollutant": "PM2.5",
                "value_ug_m3": round(base_val + (i % 6) * 0.8, 2),
                "unit": "μg/m³",
                "quality_flag": "ok",
                "observed_at_utc": dt.isoformat(),
                "published_at_utc": pub_dt.isoformat() if pub_dt is not None else None,
                "retrieved_at_utc": ret_dt.isoformat(),
                "available_at_utc": avail_dt.isoformat(),
                "averaging_window": "hourly",
            }
        )
    return rows


class W6cModelReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.preflight = _load_script_module("w6c_preflight_test", PREFLIGHT_SCRIPT_PATH)
        cls.w6b_smoke = _load_script_module("w6b_smoke_w6c_test", W6B_SMOKE_SCRIPT_PATH)
        cls.w6c_smoke = _load_script_module("w6c_smoke_test", W6C_SMOKE_SCRIPT_PATH)

        # 建立純合成測試模型封包（明確標記為 synthetic_fixture，絕不冒充正式臺中六站模型）
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.synth_bundle_dir = Path(cls._tmpdir.name) / "synthetic_test_bundle"
        rows, provenance, dup_log = load_hourly_pm25_source(
            SYNTHETIC_ML_FIXTURE,
            on_duplicate="dedup_identical",
            source_kind="synthetic",
        )
        evaluation, fitted = evaluate_station_ml(
            rows,
            rolling_folds=2,
            duplicate_log=dup_log,
            random_seed=42,
            n_jobs=1,
            fast_grid=True,
            fit_final_models=True,
        )
        cls.bundle_meta = save_model_bundle(
            cls.synth_bundle_dir,
            evaluation=evaluation,
            fitted_models=fitted,
            provenances=[provenance],
            split_manifest_sha256="synthetic-test-split-sha-not-production",
            qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
        )
        cls.synth_forecast_service = PM25ForecastService.load(cls.synth_bundle_dir)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def _build_requester_for_app(self, app, mod):
        client = TestClient(app)

        def requester(method: str, url: str, payload: Mapping[str, Any] | None, _timeout: float):
            path_and_query = "/" + url.split("://", 1)[1].split("/", 1)[1]
            r = client.get(path_and_query) if method == "GET" else client.post(path_and_query, json=dict(payload or {}))
            return mod.HttpResponseData(
                status_code=r.status_code,
                headers={k.lower(): v for k, v in r.headers.items()},
                body_text=r.text,
                elapsed_ms=5.0,
            )

        return requester

    # ------------------------------------------------------------------
    # 1. Model Preflight Tests (missing / synthetic guard / tamper / load / no abs path)
    # ------------------------------------------------------------------
    def test_preflight_missing_bundle_reports_blocked_model_artifact_missing_without_abs_paths(self):
        with tempfile.TemporaryDirectory() as empty_dir:
            missing_path = Path(empty_dir) / "does_not_exist"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = self.preflight.main(["--bundle-dir", str(missing_path), "--format", "json"])
            self.assertEqual(rc, 2)
            out_txt = buf.getvalue()
            rep = json.loads(out_txt)
            self.assertEqual(rep["status"], "blocked")
            self.assertEqual(rep["reason"], "model_artifact_missing")
            self.assertFalse(rep["model_artifact_present"])
            # 嚴禁洩漏機器絕對路徑
            self.assertNotIn(str(missing_path.resolve()), out_txt)
            self.assertNotIn("Users\\", out_txt)
            self.assertNotIn("/Users/", out_txt)

    def test_preflight_blocks_synthetic_bundle_by_default_and_detects_sha_tamper_missing_file_schema_and_test_flag(self):
        # 預設（無 --allow-synthetic）必須拒絕合成模型封包通過正式預檢
        rep_reject = self.preflight.run_w6c_model_preflight(
            bundle_dir=self.synth_bundle_dir,
            expected_stations=(SYNTH_STATION_ID,),
            allow_synthetic=False,
        )
        self.assertEqual(rep_reject["status"], "failed")
        self.assertTrue(rep_reject["is_synthetic_bundle"])

        # 顯式 --allow-synthetic --verify-load 供離線契約驗證可通過，且清楚標記 is_synthetic_bundle=True
        rep_ok = self.preflight.run_w6c_model_preflight(
            bundle_dir=self.synth_bundle_dir,
            expected_stations=(SYNTH_STATION_ID,),
            allow_synthetic=True,
            verify_load=True,
        )
        self.assertEqual(rep_ok["status"], "ready", msg=json.dumps(rep_ok, ensure_ascii=False))
        self.assertTrue(rep_ok["is_synthetic_bundle"])
        self.assertTrue(rep_ok["load_verified"])
        self.assertEqual(rep_ok["size_summary"]["selected_best_models_count"], 3)
        md = self.preflight.render_markdown_report(rep_ok)
        self.assertNotIn(str(self.synth_bundle_dir.resolve()), md)

        # 竄改 .joblib -> SHA256 驗證失敗（exit 1）且拒絕反序列化
        with tempfile.TemporaryDirectory() as tmp:
            copy_dir = Path(tmp) / "tampered"
            copy_dir.mkdir()
            for f in self.synth_bundle_dir.iterdir():
                (copy_dir / f.name).write_bytes(f.read_bytes())

            # (a) SHA256 mismatch
            target_joblib = copy_dir / f"station_{SYNTH_STATION_ID}_1h_ridge.joblib"
            target_joblib.write_bytes(target_joblib.read_bytes() + b"CORRUPTED")
            rep_sha = self.preflight.run_w6c_model_preflight(
                bundle_dir=copy_dir,
                expected_stations=(SYNTH_STATION_ID,),
                allow_synthetic=True,
                verify_load=True,
            )
            self.assertEqual(rep_sha["status"], "failed")
            self.assertFalse(rep_sha["load_verified"])

            # (b) 缺檔
            target_joblib.unlink()
            rep_miss = self.preflight.run_w6c_model_preflight(
                bundle_dir=copy_dir,
                expected_stations=(SYNTH_STATION_ID,),
                allow_synthetic=True,
            )
            self.assertEqual(rep_miss["status"], "failed")

            # (c) 錯誤 feature 順序與 test_excluded=False
            man_path = copy_dir / "bundle_manifest.json"
            man = json.loads(man_path.read_text(encoding="utf-8"))
            man["feature_schema"]["feature_names"] = list(reversed(man["feature_schema"]["feature_names"]))
            man["stations"][SYNTH_STATION_ID]["horizons"]["1h"]["models"]["ridge"]["test_excluded"] = False
            man_path.write_text(json.dumps(man), encoding="utf-8")
            rep_bad_schema = self.preflight.run_w6c_model_preflight(
                bundle_dir=copy_dir,
                expected_stations=(SYNTH_STATION_ID,),
                allow_synthetic=True,
            )
            self.assertEqual(rep_bad_schema["status"], "failed")
            joined = "\n".join(rep_bad_schema["diagnostics"])
            self.assertIn("特徵數量或 42 維欄位順序", joined)
            self.assertIn("test_excluded=False", joined)

    # ------------------------------------------------------------------
    # 2. Live Hourly PM2.5 Causal Fusion Contract & Safety Tests
    # ------------------------------------------------------------------
    def test_live_hourly_fusion_bridges_daily_p13_and_persisted_p432_with_conflict_and_leakage_guards(self):
        # 1) AQX_P_432 轉換：僅取當小時 observed_pm25_ug_m3，絕不使用 pm25_moving_avg_ug_m3 或 official_aqi
        parsed_aqi = parse_aqi(
            {
                "records": [
                    {
                        "siteid": "32",
                        "sitename": "西屯",
                        "county": "臺中市",
                        "aqi": "88",
                        "pm2.5": "21.4",
                        "pm2.5_avg": "29.9",
                        "publishtime": "2026/12/21 16:00:00",
                    }
                ]
            },
            fetched_at=FIXED_NOW_UTC,
        )[0]
        hourly_slot = aqi_record_to_hourly_pm25_observation(parsed_aqi)
        self.assertEqual(hourly_slot["value_ug_m3"], 21.4)
        self.assertEqual(hourly_slot["averaging_window"], "hourly")
        self.assertEqual(hourly_slot["source_id"], "AQX_P_432")
        self.assertEqual(hourly_slot["observed_at_utc"], FIXED_ORIGIN_UTC.isoformat())

        # 2) 合法融合：日更 AQX_P_13（至前日 15:00Z = 23:00 TST）＋ 持久化 AQX_P_432 逐時快照（16:00Z..08:00Z）
        p13_end = FIXED_ORIGIN_UTC - timedelta(hours=17)
        p13_rows = _make_hourly_series(end_utc=p13_end, hours=24, source_id="AQX_P_13", base_val=15.0)
        p432_rows = _make_hourly_series(end_utc=FIXED_ORIGIN_UTC, hours=17, source_id="AQX_P_432", base_val=17.0)
        # 加入未來觀測與事後才發布之觀測（available_at_utc > as_of_utc）皆必須被物理忽略
        future_obs = dict(p432_rows[-1], observed_at_utc=(FIXED_ORIGIN_UTC + timedelta(hours=1)).isoformat())
        future_avail = dict(
            p432_rows[-1],
            observed_at_utc=(FIXED_ORIGIN_UTC - timedelta(hours=18)).isoformat(),
            available_at_utc=(FIXED_NOW_UTC + timedelta(hours=2)).isoformat(),
        )
        fused = fuse_hourly_pm25_observations(
            station_id="32",
            origin_at_utc=FIXED_ORIGIN_UTC,
            as_of_utc=FIXED_NOW_UTC,
            records=p13_rows + p432_rows + [future_obs, future_avail],
        )
        self.assertEqual(fused["contract_version"], HOURLY_FUSION_CONTRACT_VERSION)
        self.assertEqual(fused["status"], "ok")
        self.assertEqual(fused["audit"]["future_observations_ignored"], 1)
        self.assertEqual(fused["audit"]["future_available_ignored"], 1)
        self.assertEqual(fused["audit"]["observation_age_hours_from_origin"], 0.0)
        self.assertEqual(fused["source_breakdown"]["AQX_P_13"], 24)
        self.assertEqual(fused["source_breakdown"]["AQX_P_432"], 17)

        # 3) 同時刻跨來源數值衝突 -> 預設 flag_invalid（value=None，留存 conflict_log，絕不靜默覆蓋）
        overlap_ts = (FIXED_ORIGIN_UTC - timedelta(hours=20)).isoformat()
        rec_p13_ok = {
            "source_id": "AQX_P_13",
            "station_id": "32",
            "pollutant": "PM2.5",
            "value_ug_m3": 14.0,
            "unit": "μg/m³",
            "quality_flag": "ok",
            "observed_at_utc": overlap_ts,
            "retrieved_at_utc": (FIXED_NOW_UTC - timedelta(hours=1)).isoformat(),
            "available_at_utc": (FIXED_NOW_UTC - timedelta(hours=1)).isoformat(),
            "averaging_window": "hourly",
        }
        rec_p432_conflict = dict(rec_p13_ok, source_id="AQX_P_432", value_ug_m3=28.5)
        fused_conflict = fuse_hourly_pm25_observations(
            station_id="32",
            origin_at_utc=FIXED_ORIGIN_UTC,
            as_of_utc=FIXED_NOW_UTC,
            records=[rec_p13_ok, rec_p432_conflict],
        )
        self.assertEqual(fused_conflict["status"], "ok")
        self.assertEqual(len(fused_conflict["conflict_log"]), 1)
        self.assertEqual(fused_conflict["observations"][0]["quality_flag"], "invalid")
        self.assertIsNone(fused_conflict["observations"][0]["value_ug_m3"])

        # 4) 高權威 AQX_P_13 判定 invalid 不可被低權威 AQX_P_432 推翻
        rec_p13_inv = dict(rec_p13_ok, quality_flag="invalid", value_ug_m3=None)
        fused_qc = fuse_hourly_pm25_observations(
            station_id="32",
            origin_at_utc=FIXED_ORIGIN_UTC,
            as_of_utc=FIXED_NOW_UTC,
            records=[rec_p432_conflict, rec_p13_inv],
        )
        self.assertEqual(fused_qc["observations"][0]["quality_flag"], "invalid")
        self.assertIsNone(fused_qc["observations"][0]["value_ug_m3"])
        self.assertEqual(fused_qc["conflict_log"][0]["resolution"], "qc_override_to_invalid")

        # 5) 負向契約拒絕矩陣：移動平均冒充 hourly、AQI 混入、模型輸出回饋、未知來源、缺來源時間戳、缺值補 0
        bad_records = [
            ("moving_avg_window", dict(rec_p13_ok, averaging_window="moving_avg_24h")),
            ("aqi_pollutant", dict(rec_p13_ok, pollutant="AQI")),
            ("model_source_feedback", dict(rec_p13_ok, source_id="model_pm25")),
            ("missing_provenance_ts", {k: v for k, v in rec_p13_ok.items() if k not in {"retrieved_at_utc", "available_at_utc"}}),
            ("zero_filled_missing", dict(rec_p13_ok, quality_flag="missing", value_ug_m3=0.0)),
        ]
        for label, bad_rec in bad_records:
            with self.subTest(bad_case=label):
                res_bad = fuse_hourly_pm25_observations(
                    station_id="32",
                    origin_at_utc=FIXED_ORIGIN_UTC,
                    as_of_utc=FIXED_NOW_UTC,
                    records=[bad_rec],
                )
                self.assertEqual(res_bad["status"], "unavailable", msg=label)
                self.assertEqual(res_bad["observations"], [], msg=label)

    # ------------------------------------------------------------------
    # 3. Offline End-to-End W3 Model -> Forecast -> Activity -> Agent Tests
    # ------------------------------------------------------------------
    def test_loaded_model_with_daily_p13_only_or_single_p432_still_returns_http_503(self):
        # (a) 僅日更 AQX_P_13（最新落後 17h）：即使模型封包已載入，仍必回 503 stale_observations
        stale_p13 = _make_hourly_series(
            station_id=SYNTH_STATION_ID,
            end_utc=FIXED_ORIGIN_UTC - timedelta(hours=17),
            hours=24,
            source_id="AQX_P_13",
        )
        provider_stale = _FakeFusedLiveProvider(
            observations=stale_p13,
            forecast_service=self.synth_forecast_service,
        )
        with patch.dict("os.environ", {"MOENV_API_KEY": "OFFLINE_TEST_KEY", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=provider_stale,
                model_bundle_dir=self.synth_bundle_dir,
                allow_synthetic_model_bundle=True,
                env_file=Path("nonexistent.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            client = TestClient(create_app(service=svc, rate_limit_per_min=100))

            r_fc = client.post("/api/v1/forecast", json={"station_id": SYNTH_STATION_ID, "horizons": [1, 3, 6], "mode": "live"})
            self.assertEqual(r_fc.status_code, 503)
            b_fc = r_fc.json()
            self.assertEqual(b_fc["status"], "unavailable")
            self.assertEqual(b_fc["reason"], "stale_observations")
            self.assertFalse(b_fc["is_synthetic"])
            self.assertEqual(b_fc["forecasts"], [])

            # 活動估算也必回 503 且 coverage_ratio=0，絕不拿當下 AQI/PM2.5 冒充未來
            r_act = client.post(
                "/api/v1/activity/estimate",
                json={
                    "station_id": SYNTH_STATION_ID,
                    "activity_type": "jogging",
                    "population_group": "general",
                    "candidate_horizons": [1, 3],
                    "duration_hours": 1.0,
                    "mode": "live",
                },
            )
            self.assertEqual(r_act.status_code, 503)
            self.assertEqual(r_act.json()["exposure_estimate"]["coverage_ratio"], 0.0)
            self.assertIsNone(r_act.json()["exposure_estimate"]["exposure_index_ug_h_m3"])

        # (b) 僅有 1 筆當小時 AQX_P_432（不足 6 筆）：回 503 insufficient_recent_history（絕不偽造 24h）
        single_slot = _make_hourly_series(
            station_id=SYNTH_STATION_ID,
            end_utc=FIXED_ORIGIN_UTC,
            hours=1,
            source_id="AQX_P_432",
        )
        provider_sparse = _FakeFusedLiveProvider(
            observations=single_slot,
            forecast_service=self.synth_forecast_service,
        )
        with patch.dict("os.environ", {"MOENV_API_KEY": "OFFLINE_TEST_KEY", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc_sp = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=provider_sparse,
                model_bundle_dir=self.synth_bundle_dir,
                allow_synthetic_model_bundle=True,
                env_file=Path("nonexistent.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            client_sp = TestClient(create_app(service=svc_sp, rate_limit_per_min=100))
            r_sp = client_sp.post("/api/v1/forecast", json={"station_id": SYNTH_STATION_ID, "horizons": [1, 3, 6], "mode": "live"})
            self.assertEqual(r_sp.status_code, 503)
            self.assertEqual(r_sp.json()["reason"], "insufficient_recent_history")

    def test_offline_end_to_end_live_forecast_activity_and_agent_with_trusted_model_and_fused_history(self):
        p13_rows = _make_hourly_series(
            station_id=SYNTH_STATION_ID,
            end_utc=FIXED_ORIGIN_UTC - timedelta(hours=17),
            hours=24,
            source_id="AQX_P_13",
            base_val=16.0,
        )
        p432_rows = _make_hourly_series(
            station_id=SYNTH_STATION_ID,
            end_utc=FIXED_ORIGIN_UTC,
            hours=17,
            source_id="AQX_P_432",
            base_val=18.0,
        )
        fused = fuse_hourly_pm25_observations(
            station_id=SYNTH_STATION_ID,
            origin_at_utc=FIXED_ORIGIN_UTC,
            as_of_utc=FIXED_NOW_UTC,
            records=p13_rows + p432_rows,
        )
        self.assertEqual(fused["status"], "ok")

        provider = _FakeFusedLiveProvider(
            observations=fused["observations"],
            forecast_service=self.synth_forecast_service,
        )
        with patch.dict("os.environ", {"MOENV_API_KEY": "OFFLINE_TEST_KEY", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=provider,
                model_bundle_dir=self.synth_bundle_dir,
                allow_synthetic_model_bundle=True,
                env_file=Path("nonexistent.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            api = create_app(service=svc, rate_limit_per_min=100)
            client = TestClient(api)

            # 1) POST /api/v1/forecast (1/3/6h)
            r_fc = client.post("/api/v1/forecast", json={"station_id": SYNTH_STATION_ID, "horizons": [1, 3, 6], "mode": "live"})
            self.assertEqual(r_fc.status_code, 200, msg=r_fc.text)
            b_fc = r_fc.json()
            self.assertEqual(b_fc["status"], "ok")
            self.assertEqual(b_fc["data_mode"], "live")
            self.assertFalse(b_fc["is_synthetic"])
            self.assertEqual(b_fc["origin_at_utc"], FIXED_ORIGIN_UTC.isoformat())
            self.assertEqual(len(b_fc["forecasts"]), 3)
            for fc in b_fc["forecasts"]:
                self.assertFalse(fc["is_official_aqi"])
                self.assertEqual(fc["model_version"], self.bundle_meta["model_version"])
                self.assertEqual(fc["feature_schema_version"], "w3.features.v1")
                expected_target = (FIXED_ORIGIN_UTC + timedelta(hours=int(fc["horizon_hours"]))).isoformat()
                self.assertEqual(fc["target_at"], expected_target)

            # 2) POST /api/v1/activity/estimate (1h -> 100% coverage; 2h -> 50% coverage, 絕不內插 +2h)
            r_a1 = client.post(
                "/api/v1/activity/estimate",
                json={
                    "station_id": SYNTH_STATION_ID,
                    "activity_type": "jogging",
                    "population_group": "general",
                    "candidate_horizons": [1, 3],
                    "duration_hours": 1.0,
                    "mode": "live",
                },
            )
            self.assertEqual(r_a1.status_code, 200, msg=r_a1.text)
            b_a1 = r_a1.json()
            self.assertEqual(b_a1["exposure_estimate"]["coverage_ratio"], 1.0)
            self.assertEqual(b_a1["exposure_estimate"]["verified_future_coverage_ratio"], 1.0)
            self.assertIsNotNone(b_a1["exposure_estimate"]["exposure_index_ug_h_m3"])
            self.assertIn(self.bundle_meta["model_version"], b_a1["exposure_estimate"]["segments"][0]["concentration_source"])

            r_a2 = client.post(
                "/api/v1/activity/estimate",
                json={
                    "station_id": SYNTH_STATION_ID,
                    "activity_type": "jogging",
                    "population_group": "general",
                    "candidate_horizons": [1, 3],
                    "duration_hours": 2.0,
                    "mode": "live",
                },
            )
            self.assertEqual(r_a2.status_code, 200, msg=r_a2.text)
            b_a2 = r_a2.json()
            self.assertEqual(b_a2["status"], "partial")
            self.assertEqual(b_a2["exposure_estimate"]["coverage_ratio"], 0.5)
            self.assertIsNone(b_a2["exposure_estimate"]["segments"][1]["concentration_ug_m3"])

            # 3) POST /api/v1/agent/query (Rule-only, 正確引用官方 AQI 與模型預測且通過 verify_output)
            r_ag = client.post(
                "/api/v1/agent/query",
                json={
                    "query_text": "請問未來 1 小時和 3 小時哪個時段比較適合一般民眾慢跑 1 小時？",
                    "station_id": SYNTH_STATION_ID,
                    "city": "臺中市",
                    "population_group": "general",
                    "activity_type": "jogging",
                    "timezone": "Asia/Taipei",
                    "mode": "live",
                },
            )
            self.assertEqual(r_ag.status_code, 200, msg=r_ag.text)
            self.assertEqual(r_ag.headers.get("x-airguard-data-mode"), "live")
            b_ag = r_ag.json()
            self.assertEqual(b_ag["planner_mode"], "rule_only")
            self.assertTrue(b_ag["verification"]["passed"])
            self.assertEqual(b_ag["official_aqi"]["official_aqi"], 56)
            self.assertGreaterEqual(len(b_ag["forecasts"]), 2)
            self.assertEqual(b_ag["forecasts"][0]["model_version"], self.bundle_meta["model_version"])

            # 4) W6c Live Smoke 離線驗證（必須鎖定核准模型版本，並僅於測試顯式允許合成版號）
            w6c_rep = self.w6c_smoke.run_w6c_live_ml_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                station_id=SYNTH_STATION_ID,
                expected_model_version=self.bundle_meta["model_version"],
                allow_synthetic_model_version=True,
                requester=self._build_requester_for_app(api, self.w6c_smoke),
                now_utc=FIXED_NOW_UTC,
            )
            self.assertEqual(w6c_rep["overall_outcome"], "passed", msg=json.dumps(w6c_rep, ensure_ascii=False))
            self.assertTrue(w6c_rep["ml_live_verified"])

            # 5) W6b `moenv_only` profile 於模型啟用後仍可單獨重驗純 AQX_P_07/432/13 上游，不受 model_bundle_ready=True 誤殺
            p13_only_provider = _FakeFusedLiveProvider(
                observations=p13_rows,
                forecast_service=self.synth_forecast_service,
            )
            svc_moenv = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=p13_only_provider,
                model_bundle_dir=self.synth_bundle_dir,
                allow_synthetic_model_bundle=True,
                env_file=Path("nonexistent.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            api_moenv = create_app(service=svc_moenv, rate_limit_per_min=100)
            w6b_moenv = self.w6b_smoke.run_w6b_live_moenv_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                profile="moenv_only",
                station_id=SYNTH_STATION_ID,
                requester=self._build_requester_for_app(api_moenv, self.w6b_smoke),
                now_utc=FIXED_NOW_UTC,
            )
            self.assertEqual(w6b_moenv["profile"], "moenv_only")
            self.assertEqual(w6b_moenv["summary"]["total"], 4)
            self.assertEqual(w6b_moenv["overall_outcome"], "passed", msg=json.dumps(w6b_moenv, ensure_ascii=False))

    def test_tampered_model_bundle_on_service_startup_degrades_safely_never_fakes_forecast(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_dir = Path(tmp) / "bad_bundle"
            bad_dir.mkdir()
            for f in self.synth_bundle_dir.iterdir():
                (bad_dir / f.name).write_bytes(f.read_bytes())
            (bad_dir / f"station_{SYNTH_STATION_ID}_1h_ridge.joblib").write_bytes(b"TAMPERED_BYTES")

            with patch.dict("os.environ", {"MOENV_API_KEY": "OFFLINE_TEST_KEY", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
                svc = AirGuardAPIService(
                    default_mode="synthetic_demo",
                    model_bundle_dir=bad_dir,
                    env_file=Path("nonexistent.env"),
                    now_fn=lambda: FIXED_NOW_UTC,
                )
                # 避免 fallback 掃描到開發機本機真實 models/w3_taichung6/
                svc._model_bundle_dir = bad_dir
                svc._bundle_checked = False
                svc._forecast_service = None
                api = create_app(service=svc, rate_limit_per_min=100)
                client = TestClient(api)

                r_h = client.get("/api/v1/health?mode=live")
                self.assertEqual(r_h.status_code, 200)
                self.assertFalse(r_h.json()["readiness"]["model_bundle_ready"])

                # W6c smoke 在未就緒時必回 blocked (exit 2) 且 ml_live_verified=False
                w6c_blk = self.w6c_smoke.run_w6c_live_ml_smoke(
                    base_url="https://air-guard-ai-mu.vercel.app",
                    expected_model_version="w3-v1-f25afb32-ffca6a0b",
                    requester=self._build_requester_for_app(api, self.w6c_smoke),
                    now_utc=FIXED_NOW_UTC,
                )
                self.assertEqual(w6c_blk["overall_outcome"], "blocked")
                self.assertFalse(w6c_blk["ml_live_verified"])

    def test_w6c_smoke_workflow_is_manual_zero_secrets_and_prioritizes_failed_over_blocked(self):
        wf_text = W6C_WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", wf_text)
        self.assertNotIn("pull_request:", wf_text)
        self.assertNotIn("push:", wf_text)
        self.assertNotIn("schedule:", wf_text)
        self.assertNotIn("secrets.", wf_text)
        self.assertIn("scripts/w6c_live_ml_smoke.py", wf_text)

        # 混合 failed + blocked 情境：必須優先回傳 failed（exit 1）
        def mixed_req(method: str, url: str, payload: Mapping[str, Any] | None, _timeout: float):
            if "/api/v1/health" in url:
                return self.w6c_smoke.HttpResponseData(
                    200,
                    {"cache-control": "no-store", "x-airguard-data-mode": "live"},
                    json.dumps(
                        {
                            "status": "ok",
                            "data_mode": "live",
                            "is_synthetic": False,
                            "readiness": {"moenv_ready": True, "model_bundle_ready": True, "planner_mode": "rule_only"},
                            "trace_id": "h-ok",
                        }
                    ),
                    3.0,
                )
            if "/api/v1/forecast" in url:
                # 違反契約：is_synthetic=True 混入 Live
                return self.w6c_smoke.HttpResponseData(
                    200,
                    {"cache-control": "no-store", "x-airguard-data-mode": "live"},
                    json.dumps({"status": "ok", "data_mode": "live", "is_synthetic": True, "forecasts": [], "trace_id": "fc-bad"}),
                    3.0,
                )
            # 其餘回 403 blocked
            return self.w6c_smoke.HttpResponseData(403, {}, "Forbidden", 2.0)

        with patch.object(self.w6c_smoke, "default_http_requester", side_effect=mixed_req):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = self.w6c_smoke.main(
                    [
                        "--base-url",
                        "https://air-guard-ai-mu.vercel.app",
                        "--expected-model-version",
                        "w3-v1-f25afb32-ffca6a0b",
                        "--format",
                        "json",
                    ]
                )
        self.assertEqual(rc, 1)
        rep = json.loads(buf.getvalue())
        self.assertEqual(rep["overall_outcome"], "failed")
        self.assertFalse(rep["ml_live_verified"])
        self.assertGreaterEqual(rep["summary"]["failed"], 1)
        self.assertGreaterEqual(rep["summary"]["blocked"], 1)

    def test_oof_freshness_gate_evaluator_separates_lag0_delayed_and_rejected(self):
        samples = [
            {"y_true": 20.0, "y_pred": 21.0, "observation_age_hours": 0, "valid_history_24h": 24, "has_lag_0h": True},
            {"y_true": 18.0, "y_pred": 20.0, "observation_age_hours": 1, "valid_history_24h": 20, "has_lag_0h": False},
            {"y_true": 25.0, "y_pred": 31.0, "observation_age_hours": 5, "valid_history_24h": 15, "has_lag_0h": False},  # stale
            {"y_true": 22.0, "y_pred": 28.0, "observation_age_hours": 0, "valid_history_24h": 3, "has_lag_0h": True},  # sparse
        ]
        res = evaluate_freshness_gate_on_oof_samples(samples, max_observation_age_hours=2, min_valid_history_24h=6)
        self.assertEqual(res["baseline_w3_val_min1"]["n"], 4)
        self.assertEqual(res["online_strict_gate"]["n"], 2)
        self.assertEqual(res["online_strict_gate"]["coverage_ratio"], 0.5)
        self.assertEqual(res["online_lag0_present"]["n"], 1)
        self.assertEqual(res["online_delayed_missing_lag0"]["n"], 1)
        self.assertEqual(res["rejected_by_online_gate_count"], 2)
        self.assertFalse(res["production_expected_error_verified"])

    def test_w6c_smoke_classifies_loaded_model_with_stale_daily_p13_as_degraded_exit_3(self):
        stale_p13 = _make_hourly_series(
            station_id=SYNTH_STATION_ID,
            end_utc=FIXED_ORIGIN_UTC - timedelta(hours=17),
            hours=24,
            source_id="AQX_P_13",
        )
        provider_stale = _FakeFusedLiveProvider(
            observations=stale_p13,
            forecast_service=self.synth_forecast_service,
        )
        with patch.dict("os.environ", {"MOENV_API_KEY": "OFFLINE_TEST_KEY", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=provider_stale,
                model_bundle_dir=self.synth_bundle_dir,
                allow_synthetic_model_bundle=True,
                env_file=Path("nonexistent.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            api = create_app(service=svc, rate_limit_per_min=100)
            with patch.object(
                self.w6c_smoke,
                "default_http_requester",
                side_effect=self._build_requester_for_app(api, self.w6c_smoke),
            ):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = self.w6c_smoke.main(
                        [
                            "--base-url",
                            "https://air-guard-ai-mu.vercel.app",
                            "--station-id",
                            SYNTH_STATION_ID,
                            "--expected-model-version",
                            "w3-v1-f25afb32-ffca6a0b",
                            "--format",
                            "json",
                        ]
                    )
        self.assertEqual(rc, 3)
        rep = json.loads(buf.getvalue())
        self.assertEqual(rep["overall_outcome"], "degraded")
        self.assertTrue(rep["model_bundle_ready"])
        self.assertFalse(rep["ml_live_verified"])
        fc_case = next(c for c in rep["cases"] if c["case_id"] == "W6C_LIVE_FORECAST_1_3_6H")
        self.assertEqual(fc_case["outcome"], "degraded")
        self.assertEqual(fc_case["actual_http"], 503)

    # ------------------------------------------------------------------
    # 4. Round 1 Review Regression Tests (BLOCKER 2, BLOCKER 3, HIGH 4, HIGH 5)
    # ------------------------------------------------------------------
    def test_live_hourly_fusion_full_3x3_quality_cross_product_both_orders_no_assert(self):
        """BLOCKER 2 回歸：涵蓋 ok/missing/invalid 全部 3×3 組合、正反輸入順序與同優先序衝突，絕不拋出 AssertionError。"""
        ts = (FIXED_ORIGIN_UTC - timedelta(hours=3)).isoformat()
        ret = (FIXED_NOW_UTC - timedelta(hours=1)).isoformat()

        def _rec(src: str, flag: str, val: float | None):
            return {
                "source_id": src,
                "station_id": "32",
                "pollutant": "PM2.5",
                "value_ug_m3": val,
                "unit": "μg/m³",
                "quality_flag": flag,
                "observed_at_utc": ts,
                "retrieved_at_utc": ret,
                "available_at_utc": ret,
                "averaging_window": "hourly",
            }

        # 跨優先序（AQX_P_13 高權威 vs AQX_P_432 低權威）全部 9 組 × 2 種輸入順序 = 18 組
        cross_cases = [
            (("ok", 20.0), ("ok", 20.0), "ok", 20.0, "AQX_P_13"),
            (("ok", 20.0), ("ok", 35.0), "invalid", None, "AQX_P_13"),  # 顯著衝突 -> flag_invalid
            (("ok", 20.0), ("missing", None), "ok", 20.0, "AQX_P_13"),
            (("ok", 20.0), ("invalid", None), "ok", 20.0, "AQX_P_13"),  # BLOCKER 2 關鍵情境：低權威 invalid 不得崩潰或覆蓋高權威 ok
            (("missing", None), ("ok", 18.0), "ok", 18.0, "AQX_P_432"),
            (("missing", None), ("missing", None), "missing", None, "AQX_P_13"),
            (("missing", None), ("invalid", None), "invalid", None, "AQX_P_432"),
            (("invalid", None), ("ok", 18.0), "invalid", None, "AQX_P_13"),  # 高權威 QC invalid 必勝
            (("invalid", None), ("missing", None), "invalid", None, "AQX_P_13"),
            (("invalid", None), ("invalid", None), "invalid", None, "AQX_P_13"),
        ]
        for (f1, v1), (f2, v2), exp_flag, exp_val, exp_src in cross_cases:
            r_high = _rec("AQX_P_13", f1, v1)
            r_low = _rec("AQX_P_432", f2, v2)
            for order_name, pair in (("high_first", [r_high, r_low]), ("low_first", [r_low, r_high])):
                with self.subTest(case=f"{f1}_vs_{f2}_{order_name}"):
                    out = fuse_hourly_pm25_observations(
                        station_id="32",
                        origin_at_utc=FIXED_ORIGIN_UTC,
                        as_of_utc=FIXED_NOW_UTC,
                        records=pair,
                    )
                    self.assertEqual(out["status"], "ok")
                    self.assertEqual(len(out["observations"]), 1)
                    obs = out["observations"][0]
                    self.assertEqual(obs["quality_flag"], exp_flag)
                    self.assertEqual(obs["value_ug_m3"], exp_val)
                    self.assertEqual(obs["source_id"], exp_src)

        # 同優先序（同來源 AQX_P_432）：ok vs invalid 兩順序皆必 fail-closed 為 invalid/null
        for order_name, pair in (
            ("same_ok_then_invalid", [_rec("AQX_P_432", "ok", 19.0), _rec("AQX_P_432", "invalid", None)]),
            ("same_invalid_then_ok", [_rec("AQX_P_432", "invalid", None), _rec("AQX_P_432", "ok", 19.0)]),
        ):
            with self.subTest(case=order_name):
                out = fuse_hourly_pm25_observations(
                    station_id="32",
                    origin_at_utc=FIXED_ORIGIN_UTC,
                    as_of_utc=FIXED_NOW_UTC,
                    records=pair,
                )
                self.assertEqual(out["status"], "ok")
                self.assertEqual(out["observations"][0]["quality_flag"], "invalid")
                self.assertIsNone(out["observations"][0]["value_ug_m3"])

    def test_live_hourly_fusion_rejects_contradictory_availability_and_as_of_lookahead(self):
        """BLOCKER 3 回歸：available_at_utc 早於 published_at/retrieved_at/observed_at 或未來可得時間必須 fail-closed。"""
        as_of = datetime(2026, 12, 21, 15, 30, 0, tzinfo=UTC)
        origin = datetime(2026, 12, 21, 15, 0, 0, tzinfo=UTC)
        obs_ts = datetime(2026, 12, 21, 14, 0, 0, tzinfo=UTC)

        # 情境 A（Review 原例）：published=16:00Z, retrieved=16:05Z，但呼叫端偽報 available=15:00Z <= as_of=15:30Z -> 必須 fail-closed 拒絕
        contradictory_cases = [
            (
                "available_before_published_and_retrieved",
                {
                    "source_id": "AQX_P_432",
                    "station_id": "32",
                    "pollutant": "PM2.5",
                    "value_ug_m3": 22.0,
                    "unit": "μg/m³",
                    "quality_flag": "ok",
                    "observed_at_utc": obs_ts.isoformat(),
                    "published_at_utc": datetime(2026, 12, 21, 16, 0, 0, tzinfo=UTC).isoformat(),
                    "retrieved_at_utc": datetime(2026, 12, 21, 16, 5, 0, tzinfo=UTC).isoformat(),
                    "available_at_utc": datetime(2026, 12, 21, 15, 0, 0, tzinfo=UTC).isoformat(),
                    "averaging_window": "hourly",
                },
                "contradictory_availability_timestamp",
            ),
            (
                "available_before_retrieved_only",
                {
                    "source_id": "AQX_P_13",
                    "station_id": "32",
                    "pollutant": "PM2.5",
                    "value_ug_m3": 22.0,
                    "unit": "μg/m³",
                    "quality_flag": "ok",
                    "observed_at_utc": obs_ts.isoformat(),
                    "retrieved_at_utc": datetime(2026, 12, 21, 16, 0, 0, tzinfo=UTC).isoformat(),
                    "available_at_utc": datetime(2026, 12, 21, 15, 0, 0, tzinfo=UTC).isoformat(),
                    "averaging_window": "hourly",
                },
                "contradictory_availability_timestamp",
            ),
            (
                "published_before_observed",
                {
                    "source_id": "AQX_P_432",
                    "station_id": "32",
                    "pollutant": "PM2.5",
                    "value_ug_m3": 22.0,
                    "unit": "μg/m³",
                    "quality_flag": "ok",
                    "observed_at_utc": obs_ts.isoformat(),
                    "published_at_utc": datetime(2026, 12, 21, 13, 0, 0, tzinfo=UTC).isoformat(),
                    "retrieved_at_utc": datetime(2026, 12, 21, 14, 5, 0, tzinfo=UTC).isoformat(),
                    "averaging_window": "hourly",
                },
                "contradictory_provenance_timestamp",
            ),
        ]
        for label, bad_rec, exp_reason in contradictory_cases:
            with self.subTest(case=label):
                res = fuse_hourly_pm25_observations(
                    station_id="32",
                    origin_at_utc=origin,
                    as_of_utc=as_of,
                    records=[bad_rec],
                )
                self.assertEqual(res["status"], "unavailable", msg=label)
                self.assertEqual(res["reason"], exp_reason, msg=label)
                self.assertEqual(res["observations"], [], msg=label)

        # 情境 B：未給 available_at_utc，但 retrieved_at_utc > as_of_utc -> 物理排除不滲入 as-of
        future_ret_rec = {
            "source_id": "AQX_P_13",
            "station_id": "32",
            "pollutant": "PM2.5",
            "value_ug_m3": 19.0,
            "unit": "μg/m³",
            "quality_flag": "ok",
            "observed_at_utc": obs_ts.isoformat(),
            "retrieved_at_utc": datetime(2026, 12, 21, 16, 0, 0, tzinfo=UTC).isoformat(),
            "averaging_window": "hourly",
        }
        res_f = fuse_hourly_pm25_observations(
            station_id="32",
            origin_at_utc=origin,
            as_of_utc=as_of,
            records=[future_ret_rec],
        )
        self.assertEqual(res_f["status"], "unavailable")
        self.assertEqual(res_f["audit"]["future_available_ignored"], 1)
        self.assertEqual(res_f["observations"], [])

    def test_selected_only_18_model_export_loader_and_preflight_without_unselected_files(self):
        """HIGH 4 回歸：驗證精選 18 模型匯出、selected_only 載入器（缺非選定檔可正常載入，缺／竄改選定檔必失敗）與 manifest SHA 鎖定。"""
        # 以既定合成測試封包衍生 6 站 × 3 時距 = 18 組精選模型（共 54 檔 -> 僅保留 18 檔）進行離線契約驗證
        with tempfile.TemporaryDirectory() as tmp:
            full_6st_dir = Path(tmp) / "full_54"
            full_6st_dir.mkdir()
            orig_manifest = json.loads((self.synth_bundle_dir / "bundle_manifest.json").read_text(encoding="utf-8"))
            six_sids = ("901", "902", "903", "904", "905", "906")
            base_st = orig_manifest["stations"][SYNTH_STATION_ID]
            new_stations: dict[str, Any] = {}
            for sid in six_sids:
                st_copy = json.loads(json.dumps(base_st))
                st_copy["station_id"] = sid
                st_copy["station_name"] = f"合成測試站{sid}"
                for h_key, h_meta in st_copy["horizons"].items():
                    for m_name, m_meta in h_meta["models"].items():
                        src_file = self.synth_bundle_dir / m_meta["file"]
                        new_fname = f"station_{sid}_{h_key}_{m_name}.joblib"
                        (full_6st_dir / new_fname).write_bytes(src_file.read_bytes())
                        m_meta["file"] = new_fname
                new_stations[sid] = st_copy
            full_manifest = dict(orig_manifest)
            full_manifest["stations"] = new_stations
            (full_6st_dir / "bundle_manifest.json").write_text(
                json.dumps(full_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            # 1) 匯出僅含 18 檔最佳模型之最小封包
            sel_18_dir = Path(tmp) / "selected_18"
            exported = export_selected_model_bundle(full_6st_dir, sel_18_dir)
            self.assertEqual(exported["selected_model_count"], 18)
            joblib_files = sorted(p.name for p in sel_18_dir.glob("*.joblib"))
            self.assertEqual(len(joblib_files), 18)

            # 2) 標準 PM25ForecastService.load() 驗證鎖定 manifest SHA 並成功載入全部 18 個最佳模型
            svc_18 = PM25ForecastService.load(
                sel_18_dir,
                expected_manifest_sha256=exported["bundle_manifest_sha256"],
            )
            self.assertEqual(len(svc_18._pipelines), 18)
            self.assertTrue(svc_18.selected_only_loaded)
            obs_901 = _make_hourly_series(station_id="901", end_utc=FIXED_ORIGIN_UTC, hours=24, source_id="AQX_P_432")
            pred = svc_18.predict("901", FIXED_ORIGIN_UTC, obs_901, horizons=(1, 3, 6))
            self.assertEqual(pred["status"], "ok")
            self.assertEqual(len(pred["forecasts"]), 3)

            # 3) 錯誤鎖定 manifest SHA 必遭拒絕
            with self.assertRaises(ModelCompatibilityError):
                PM25ForecastService.load(sel_18_dir, expected_manifest_sha256="0" * 64)

            # 4) Preflight 對 18 檔精簡封包（含 --verify-load）通過
            pre_18 = self.preflight.run_w6c_model_preflight(
                bundle_dir=sel_18_dir,
                expected_stations=six_sids,
                expected_manifest_sha256=exported["bundle_manifest_sha256"],
                expected_model_version=exported["model_version"],
                allow_synthetic=True,
                verify_load=True,
            )
            self.assertEqual(pre_18["status"], "ready", msg=json.dumps(pre_18, ensure_ascii=False))
            self.assertEqual(pre_18["bundle_scope"], "selected_best_only")
            self.assertTrue(pre_18["manifest_pinned_by_owner"])
            self.assertTrue(pre_18["load_verified"])

            # 5) 完整 54 檔 manifest 刪除 36 個非選定檔，仍可透過 selected_only=True 載入與預檢
            for sid in six_sids:
                for h_key, h_meta in new_stations[sid]["horizons"].items():
                    best = h_meta["selected_best_ml_model"]
                    for m_name, m_meta in h_meta["models"].items():
                        if m_name != best:
                            (full_6st_dir / m_meta["file"]).unlink()
            self.assertEqual(len(list(full_6st_dir.glob("*.joblib"))), 18)
            svc_sel_flag = PM25ForecastService.load(full_6st_dir, selected_only=True)
            self.assertEqual(len(svc_sel_flag._pipelines), 18)

            # 6) 任一選定最佳檔缺失或竄改皆必 fail-closed
            tampered_sel = next(sel_18_dir.glob("*.joblib"))
            tampered_sel.write_bytes(tampered_sel.read_bytes() + b"BAD")
            with self.assertRaises(ModelCompatibilityError):
                PM25ForecastService.load(sel_18_dir)

    def test_w6c_smoke_requires_pinned_model_version_and_preflight_requires_owner_pin(self):
        """HIGH 5 回歸：W6c Smoke 未鎖定核准版本必回 blocked；不符版本／錯誤站點／缺來源／缺 live header 必回 failed；Preflight 區分三層信任。"""
        # 1) W6c Smoke 未提供 expected_model_version -> blocked (exit 2), ml_live_verified=False（絕不可 passed）
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_unpinned = self.w6c_smoke.main(["--base-url", "https://air-guard-ai-mu.vercel.app", "--format", "json"])
        self.assertEqual(rc_unpinned, 2)
        rep_unpinned = json.loads(buf.getvalue())
        self.assertEqual(rep_unpinned["overall_outcome"], "blocked")
        self.assertFalse(rep_unpinned["ml_live_verified"])

        # 2) W6c Smoke 遇到與鎖定版本不符之模型版本（即使不含 synthetic 字串）-> failed (exit 1)
        p13_rows = _make_hourly_series(
            station_id=SYNTH_STATION_ID,
            end_utc=FIXED_ORIGIN_UTC - timedelta(hours=17),
            hours=24,
            source_id="AQX_P_13",
            base_val=16.0,
        )
        p432_rows = _make_hourly_series(
            station_id=SYNTH_STATION_ID,
            end_utc=FIXED_ORIGIN_UTC,
            hours=17,
            source_id="AQX_P_432",
            base_val=18.0,
        )
        fused = fuse_hourly_pm25_observations(
            station_id=SYNTH_STATION_ID,
            origin_at_utc=FIXED_ORIGIN_UTC,
            as_of_utc=FIXED_NOW_UTC,
            records=p13_rows + p432_rows,
        )
        provider = _FakeFusedLiveProvider(observations=fused["observations"], forecast_service=self.synth_forecast_service)
        with patch.dict("os.environ", {"MOENV_API_KEY": "OFFLINE_TEST_KEY", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=provider,
                model_bundle_dir=self.synth_bundle_dir,
                allow_synthetic_model_bundle=True,
                env_file=Path("nonexistent.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            api = create_app(service=svc, rate_limit_per_min=100)
            rep_mismatch = self.w6c_smoke.run_w6c_live_ml_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                station_id=SYNTH_STATION_ID,
                expected_model_version="w3-v1-different-approved-ver",
                allow_synthetic_model_version=True,
                requester=self._build_requester_for_app(api, self.w6c_smoke),
                now_utc=FIXED_NOW_UTC,
            )
        self.assertEqual(rep_mismatch["overall_outcome"], "failed")
        self.assertFalse(rep_mismatch["ml_live_verified"])

        # 2b) Agent 缺少 X-AirGuard-Data-Mode: live、錯測站或缺少官方來源時必回 failed（不可把缺漏 is_synthetic 誤當 False）
        base_req = self._build_requester_for_app(api, self.w6c_smoke)
        for bad_label, mutator in (
            ("agent_missing_live_header", lambda r: r.headers.pop("x-airguard-data-mode", None)),
            (
                "agent_wrong_station_and_missing_sources",
                lambda r: setattr(
                    r,
                    "body_text",
                    json.dumps(
                        {
                            **json.loads(r.body_text),
                            "sources": [],
                            "official_aqi": {**json.loads(r.body_text)["official_aqi"], "station_id": "30"},
                        },
                        ensure_ascii=False,
                    ),
                ),
            ),
        ):
            with self.subTest(agent_neg=bad_label):
                def _bad_agent_req(method: str, url: str, payload: Mapping[str, Any] | None, timeout: float):
                    resp = base_req(method, url, payload, timeout)
                    if "/api/v1/agent/query" in url:
                        mutator(resp)
                    return resp

                rep_ag_bad = self.w6c_smoke.run_w6c_live_ml_smoke(
                    base_url="https://air-guard-ai-mu.vercel.app",
                    station_id=SYNTH_STATION_ID,
                    expected_model_version=self.bundle_meta["model_version"],
                    allow_synthetic_model_version=True,
                    requester=_bad_agent_req,
                    now_utc=FIXED_NOW_UTC,
                )
                self.assertEqual(rep_ag_bad["overall_outcome"], "failed", msg=bad_label)
                self.assertFalse(rep_ag_bad["ml_live_verified"], msg=bad_label)

        # 3) Preflight 對非合成封包若未外部鎖定 manifest SHA + model_version -> blocked (manifest_not_pinned_by_owner)
        with tempfile.TemporaryDirectory() as tmp:
            fake_prod = Path(tmp) / "unpinned_prod"
            fake_prod.mkdir()
            for f in self.synth_bundle_dir.iterdir():
                (fake_prod / f.name).write_bytes(f.read_bytes())
            man_p = fake_prod / "bundle_manifest.json"
            man = json.loads(man_p.read_text(encoding="utf-8"))
            man["data_origin"] = "local_snapshot_integrity_verified"
            man["model_version"] = "w3-v1-aabbccdd-11223344"
            man["snapshot_integrity_verified"] = True
            man["official_origin_independently_verified"] = False
            man["split_manifest_sha256"] = "a" * 64
            man["source_sha256s"] = ["b" * 64]
            man_p.write_text(json.dumps(man), encoding="utf-8")

            rep_blk = self.preflight.run_w6c_model_preflight(
                bundle_dir=fake_prod,
                expected_stations=(SYNTH_STATION_ID,),
                allow_unpinned=False,
            )
            self.assertEqual(rep_blk["status"], "blocked")
            self.assertEqual(rep_blk["reason"], "manifest_not_pinned_by_owner")
            self.assertFalse(rep_blk["manifest_pinned_by_owner"])
            self.assertFalse(rep_blk["official_origin_independently_verified"])

            # 帶入非法非 64 位 hex source_sha256s 或 snapshot_integrity_verified=False -> failed
            man["source_sha256s"] = ["not-a-valid-sha256"]
            man["snapshot_integrity_verified"] = False
            man_p.write_text(json.dumps(man), encoding="utf-8")
            rep_bad = self.preflight.run_w6c_model_preflight(
                bundle_dir=fake_prod,
                expected_stations=(SYNTH_STATION_ID,),
                allow_unpinned=True,
            )
            self.assertEqual(rep_bad["status"], "failed")
            self.assertFalse(rep_bad["file_integrity_verified"])

    # ------------------------------------------------------------------
    # 5. Round 2 Review Regression Tests (P1 #1 Station Series SHA256 + P1 #2 Validation MAE)
    # ------------------------------------------------------------------
    def _build_fresh_live_app_for_smoke(self):
        p13_rows = _make_hourly_series(
            station_id=SYNTH_STATION_ID,
            end_utc=FIXED_ORIGIN_UTC - timedelta(hours=17),
            hours=24,
            source_id="AQX_P_13",
            base_val=16.0,
        )
        p432_rows = _make_hourly_series(
            station_id=SYNTH_STATION_ID,
            end_utc=FIXED_ORIGIN_UTC,
            hours=17,
            source_id="AQX_P_432",
            base_val=18.0,
        )
        fused = fuse_hourly_pm25_observations(
            station_id=SYNTH_STATION_ID,
            origin_at_utc=FIXED_ORIGIN_UTC,
            as_of_utc=FIXED_NOW_UTC,
            records=p13_rows + p432_rows,
        )
        provider = _FakeFusedLiveProvider(
            observations=fused["observations"],
            forecast_service=self.synth_forecast_service,
        )
        svc = AirGuardAPIService(
            default_mode="synthetic_demo",
            live_provider=provider,
            model_bundle_dir=self.synth_bundle_dir,
            allow_synthetic_model_bundle=True,
            env_file=Path("nonexistent.env"),
            now_fn=lambda: FIXED_NOW_UTC,
        )
        return create_app(service=svc, rate_limit_per_min=100)

    def test_w6c_smoke_station_series_sha256_positive_and_negative(self):
        """Round 2 P1 #1：expected_station_series_sha256 核對單站 canonical_series_sha256（非全域 Frozen Split SHA），涵蓋正例、錯 SHA、非 64-hex 與 Agent 不一致。"""
        manifest = json.loads((self.synth_bundle_dir / "bundle_manifest.json").read_text(encoding="utf-8"))
        correct_station_sha = str(manifest["stations"][SYNTH_STATION_ID]["canonical_series_sha256"]).lower()
        wrong_split_sha = "ffca6a0b446d7ea68298eef9f64c5fca0546f568ab92e47b5fdb368bb96c6b92"
        self.assertNotEqual(correct_station_sha, wrong_split_sha)

        # Preflight 亦須揭露 station_canonical_series_sha256 供負責人直接對照
        pre = self.preflight.run_w6c_model_preflight(
            bundle_dir=self.synth_bundle_dir,
            expected_stations=(SYNTH_STATION_ID,),
            allow_synthetic=True,
        )
        self.assertEqual(pre["station_canonical_series_sha256"][SYNTH_STATION_ID], correct_station_sha)

        with patch.dict("os.environ", {"MOENV_API_KEY": "OFFLINE_TEST_KEY", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            api = self._build_fresh_live_app_for_smoke()
            base_req = self._build_requester_for_app(api, self.w6c_smoke)

            # 1) 正例：傳入正確單站 canonical_series_sha256 -> 7/7 passed & ml_live_verified=True
            rep_ok = self.w6c_smoke.run_w6c_live_ml_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                station_id=SYNTH_STATION_ID,
                expected_model_version=self.bundle_meta["model_version"],
                expected_station_series_sha256=correct_station_sha,
                allow_synthetic_model_version=True,
                requester=base_req,
                now_utc=FIXED_NOW_UTC,
            )
            self.assertEqual(rep_ok["overall_outcome"], "passed", msg=json.dumps(rep_ok, ensure_ascii=False))
            self.assertTrue(rep_ok["ml_live_verified"])
            self.assertEqual(rep_ok["expected_station_series_sha256"], correct_station_sha)
            self.assertEqual(rep_ok["observed_station_series_sha256"], correct_station_sha)
            self.assertEqual(set(rep_ok["validation_mae_reference_by_horizon"].keys()), {"1h", "3h", "6h"})
            md_ok = self.w6c_smoke.render_markdown_report(rep_ok)
            self.assertIn("canonical_series_sha256", md_ok)
            self.assertIn("非預測信賴區間", md_ok)

            # 2) 負例：誤填全域 Frozen Split Manifest SHA256 或不同單站 SHA -> failed & ml_live_verified=False
            rep_wrong_sha = self.w6c_smoke.run_w6c_live_ml_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                station_id=SYNTH_STATION_ID,
                expected_model_version=self.bundle_meta["model_version"],
                expected_station_series_sha256=wrong_split_sha,
                allow_synthetic_model_version=True,
                requester=base_req,
                now_utc=FIXED_NOW_UTC,
            )
            self.assertEqual(rep_wrong_sha["overall_outcome"], "failed")
            self.assertFalse(rep_wrong_sha["ml_live_verified"])
            fc_case = next(c for c in rep_wrong_sha["cases"] if c["case_id"] == "W6C_LIVE_FORECAST_1_3_6H")
            self.assertEqual(fc_case["outcome"], "failed")

            # 3) 負例：傳入非法非 64 位十六進位字串 -> ValueError / CLI exit 1
            with self.assertRaises(ValueError):
                self.w6c_smoke.run_w6c_live_ml_smoke(
                    base_url="https://air-guard-ai-mu.vercel.app",
                    station_id=SYNTH_STATION_ID,
                    expected_model_version=self.bundle_meta["model_version"],
                    expected_station_series_sha256="not-a-sha256",
                    allow_synthetic_model_version=True,
                    requester=base_req,
                    now_utc=FIXED_NOW_UTC,
                )

            # 4) 負例：/forecast 吻合但 /agent/query 回傳不同 dataset_version -> failed & ml_live_verified=False
            def _agent_wrong_dv_req(method: str, url: str, payload: Mapping[str, Any] | None, timeout: float):
                resp = base_req(method, url, payload, timeout)
                if "/api/v1/agent/query" in url:
                    body = json.loads(resp.body_text)
                    if body.get("forecasts"):
                        body["forecasts"][0]["dataset_version"] = "0" * 64
                    resp.body_text = json.dumps(body, ensure_ascii=False)
                return resp

            rep_ag_dv = self.w6c_smoke.run_w6c_live_ml_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                station_id=SYNTH_STATION_ID,
                expected_model_version=self.bundle_meta["model_version"],
                expected_station_series_sha256=correct_station_sha,
                allow_synthetic_model_version=True,
                requester=_agent_wrong_dv_req,
                now_utc=FIXED_NOW_UTC,
            )
            self.assertEqual(rep_ag_dv["overall_outcome"], "failed")
            self.assertFalse(rep_ag_dv["ml_live_verified"])

    def test_w6c_smoke_rejects_missing_or_invalid_validation_mae(self):
        """Round 2 P1 #2：1/3/6h 成功預測若缺少 error_reference 或 mae_ug_m3 為 null/NaN/字串/負數/布林或宣稱信賴區間，必回 failed 且 ml_live_verified=False。"""
        with patch.dict("os.environ", {"MOENV_API_KEY": "OFFLINE_TEST_KEY", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            api = self._build_fresh_live_app_for_smoke()
            base_req = self._build_requester_for_app(api, self.w6c_smoke)

            mutations: list[tuple[str, str, Any]] = [
                ("forecast_missing_error_reference", "/api/v1/forecast", lambda b: b["forecasts"][1].pop("error_reference", None)),
                ("forecast_null_error_reference", "/api/v1/forecast", lambda b: b["forecasts"][0].__setitem__("error_reference", None)),
                ("forecast_null_mae", "/api/v1/forecast", lambda b: b["forecasts"][2]["error_reference"].__setitem__("mae_ug_m3", None)),
                ("forecast_nan_mae", "/api/v1/forecast", lambda b: b["forecasts"][0]["error_reference"].__setitem__("mae_ug_m3", float("nan"))),
                ("forecast_string_mae", "/api/v1/forecast", lambda b: b["forecasts"][0]["error_reference"].__setitem__("mae_ug_m3", "2.91")),
                ("forecast_bool_mae", "/api/v1/forecast", lambda b: b["forecasts"][0]["error_reference"].__setitem__("mae_ug_m3", True)),
                ("forecast_negative_mae", "/api/v1/forecast", lambda b: b["forecasts"][0]["error_reference"].__setitem__("mae_ug_m3", -0.1)),
                (
                    "forecast_mae_claimed_as_confidence_interval",
                    "/api/v1/forecast",
                    lambda b: b["forecasts"][0]["error_reference"].__setitem__("is_confidence_interval", True),
                ),
                ("agent_missing_error_reference", "/api/v1/agent/query", lambda b: b["forecasts"][0].__setitem__("error_reference", None)),
            ]

            for label, target_path, mutate_fn in mutations:
                with self.subTest(mae_neg=label):
                    def _mut_req(method: str, url: str, payload: Mapping[str, Any] | None, timeout: float):
                        resp = base_req(method, url, payload, timeout)
                        if target_path in url and resp.status_code == 200:
                            body = json.loads(resp.body_text)
                            if body.get("forecasts"):
                                mutate_fn(body)
                            resp.body_text = json.dumps(body, ensure_ascii=False, allow_nan=True)
                        return resp

                    rep = self.w6c_smoke.run_w6c_live_ml_smoke(
                        base_url="https://air-guard-ai-mu.vercel.app",
                        station_id=SYNTH_STATION_ID,
                        expected_model_version=self.bundle_meta["model_version"],
                        allow_synthetic_model_version=True,
                        requester=_mut_req,
                        now_utc=FIXED_NOW_UTC,
                    )
                    self.assertEqual(rep["overall_outcome"], "failed", msg=label)
                    self.assertFalse(rep["ml_live_verified"], msg=label)

    def test_w6c_smoke_agent_conservative_mae_tie_passes_while_real_degradations_stay_degraded(self):
        """PR #65 Round 1 P1 回歸：保守平手僅於完整結構化證據（新鮮 AQI、官方指引 ok、100% 未來暴露估算 ok、無 lag_0h 缺漏、tool_trace 精確為 difference_within_model_uncertainty 且其餘工具全 ok、considered_windows 數值確實 |ΔPM2.5|<=max(MAE)）同時成立時才通過；所有缺失欄位與偽保守平手皆必拒判 passed。"""
        with patch.dict("os.environ", {"MOENV_API_KEY": "OFFLINE_TEST_KEY", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            api = self._build_fresh_live_app_for_smoke()
            base_req = self._build_requester_for_app(api, self.w6c_smoke)

            def _make_agent_mut_req(mut_fn):
                def _req(method: str, url: str, payload: Mapping[str, Any] | None, timeout: float):
                    resp = base_req(method, url, payload, timeout)
                    if "/api/v1/agent/query" in url and resp.status_code == 200:
                        body = json.loads(resp.body_text)
                        mut_fn(body)
                        resp.body_text = json.dumps(body, ensure_ascii=False)
                    return resp
                return _req

            # 構造完全符合結構化契約之 MAE 誤差內保守平手回應（兩預測差 0.5 <= max(MAE)，tool_trace 僅 compare_windows 為 difference_within_model_uncertainty）
            def _mut_valid_tie(b: dict[str, Any]) -> None:
                b["status"] = "partial"
                interp = b.setdefault("interpreted_request", {})
                interp["ranking_reliable"] = False
                interp["preferred_horizon_hours"] = None
                interp["forecast_freshness_status"] = "current"
                interp["freshness_warnings"] = []
                # 調整 1h/3h 預測值與 considered_windows 使兩者數值一致且確實落於 MAE 門檻內
                fcs = b.get("forecasts") or []
                fc_by_h = {int(f["horizon_hours"]): f for f in fcs if isinstance(f, dict)}
                base_pm = float(fc_by_h[1]["pm25_ug_m3"])
                mae_1 = float(fc_by_h[1]["error_reference"]["mae_ug_m3"])
                mae_3 = float(fc_by_h[3]["error_reference"]["mae_ug_m3"])
                tie_pm_3 = round(base_pm + min(0.5, max(mae_1, mae_3) * 0.25), 4)
                fc_by_h[3]["pm25_ug_m3"] = tie_pm_3
                fc_by_h[1]["observation_age_hours"] = 0
                fc_by_h[3]["observation_age_hours"] = 0
                for w in b.get("considered_windows") or []:
                    if w.get("horizon_hours") == 1:
                        w["predicted_pm25_ug_m3"] = round(base_pm, 4)
                        w["mae_ug_m3"] = round(mae_1, 4)
                    elif w.get("horizon_hours") == 3:
                        w["predicted_pm25_ug_m3"] = tie_pm_3
                        w["mae_ug_m3"] = round(mae_3, 4)
                for tr in b.get("tool_trace") or []:
                    if tr.get("tool_name") == "compare_windows":
                        tr["status"] = "partial"
                        tr["error_code"] = "difference_within_model_uncertainty"
                    else:
                        tr["status"] = "ok"
                        tr["error_code"] = None
                b["limitations"] = [
                    "候選時段預測濃度差落在保守 MAE 誤差門檻內，依保守啟發式準則不強制排序。"
                ]

            # 1) 正例：完整結構化證據成立 -> 7/7 passed & ml_live_verified=True
            rep_tie = self.w6c_smoke.run_w6c_live_ml_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                station_id=SYNTH_STATION_ID,
                expected_model_version=self.bundle_meta["model_version"],
                allow_synthetic_model_version=True,
                requester=_make_agent_mut_req(_mut_valid_tie),
                now_utc=FIXED_NOW_UTC,
            )
            self.assertEqual(rep_tie["overall_outcome"], "passed", msg=json.dumps(rep_tie, ensure_ascii=False))
            self.assertTrue(rep_tie["ml_live_verified"])
            ag_case = next(c for c in rep_tie["cases"] if c["case_id"] == "W6C_LIVE_AGENT_QUERY")
            self.assertEqual(ag_case["outcome"], "passed")
            self.assertTrue(ag_case["excerpt"]["conservative_tie_within_mae"])
            self.assertEqual(ag_case["excerpt"]["official_guidance_status"], "ok")
            self.assertEqual(ag_case["excerpt"]["exposure_coverage_ratio"], 1.0)
            self.assertEqual(ag_case["excerpt"]["compare_windows_reason"], "difference_within_model_uncertainty")

            # 2) 負例：所有缺失欄位、真實降級與偽保守平手，皆必判 degraded 且 ml_live_verified=False
            def _set_compare_err(b: dict[str, Any], status: str, err: str | None) -> None:
                for tr in b.get("tool_trace") or []:
                    if tr.get("tool_name") == "compare_windows":
                        tr["status"] = status
                        tr["error_code"] = err

            def _set_tool_err(b: dict[str, Any], name: str, status: str, err: str | None) -> None:
                for tr in b.get("tool_trace") or []:
                    if tr.get("tool_name") == name:
                        tr["status"] = status
                        tr["error_code"] = err

            def _make_exceed_mae(b: dict[str, Any]) -> None:
                _mut_valid_tie(b)
                fcs = {int(f["horizon_hours"]): f for f in b["forecasts"]}
                max_mae = max(
                    float(fcs[1]["error_reference"]["mae_ug_m3"]),
                    float(fcs[3]["error_reference"]["mae_ug_m3"]),
                )
                big_pm3 = round(float(fcs[1]["pm25_ug_m3"]) + max_mae + 5.0, 4)
                fcs[3]["pm25_ug_m3"] = big_pm3
                for w in b["considered_windows"]:
                    if w["horizon_hours"] == 3:
                        w["predicted_pm25_ug_m3"] = big_pm3

            def _make_duplicate_window_spoof(b: dict[str, Any]) -> None:
                _mut_valid_tie(b)
                w1 = next(w for w in b["considered_windows"] if w["horizon_hours"] == 1)
                b["considered_windows"] = [dict(w1), dict(w1)]

            degrade_mutations: list[tuple[str, Any]] = [
                # 缺失／無效 official_guidance
                ("missing_official_guidance_none", lambda b: (_mut_valid_tie(b), b.__setitem__("official_guidance", None))),
                ("official_guidance_status_partial", lambda b: (_mut_valid_tie(b), b["official_guidance"].__setitem__("status", "partial"))),
                ("official_guidance_empty_text", lambda b: (_mut_valid_tie(b), b["official_guidance"].__setitem__("guidance_text", ""))),
                ("official_guidance_wrong_group", lambda b: (_mut_valid_tie(b), b["official_guidance"].__setitem__("population_group", "sensitive"))),
                # 缺失／無效 exposure_estimate
                ("missing_exposure_estimate_none", lambda b: (_mut_valid_tie(b), b.__setitem__("exposure_estimate", None))),
                ("exposure_partial_coverage_0.5", lambda b: (_mut_valid_tie(b), b["exposure_estimate"].update({"status": "partial", "coverage_ratio": 0.5, "verified_future_coverage_ratio": 0.5}))),
                ("exposure_status_ok_but_coverage_0.5", lambda b: (_mut_valid_tie(b), b["exposure_estimate"].update({"status": "ok", "coverage_ratio": 0.5, "verified_future_coverage_ratio": 0.5}))),
                ("exposure_null_value", lambda b: (_mut_valid_tie(b), b["exposure_estimate"].__setitem__("exposure_index_ug_h_m3", None))),
                ("exposure_negative_value", lambda b: (_mut_valid_tie(b), b["exposure_estimate"].__setitem__("exposure_index_ug_h_m3", -2.5))),
                ("exposure_bool_value", lambda b: (_mut_valid_tie(b), b["exposure_estimate"].__setitem__("exposure_index_ug_h_m3", True))),
                ("exposure_unpinned_source", lambda b: (_mut_valid_tie(b), b["exposure_estimate"].update({"concentration_sources": ["official_observed_pm25"], "segments": []}))),
                # 過期／快取 AQI
                ("stale_aqi", lambda b: (_mut_valid_tie(b), b["official_aqi"].__setitem__("freshness_status", "stale"))),
                ("cached_aqi", lambda b: (_mut_valid_tie(b), b["official_aqi"].__setitem__("is_cached", True))),
                ("missing_aqi_published_at", lambda b: (_mut_valid_tie(b), b["official_aqi"].__setitem__("published_at_utc", None))),
                # 缺少 lag_0h（所有真實 Agent 訊號）
                ("forecast_freshness_delayed_missing_lag_0h", lambda b: (_mut_valid_tie(b), b["interpreted_request"].__setitem__("forecast_freshness_status", "delayed_missing_lag_0h"))),
                ("forecast_freshness_status_none", lambda b: (_mut_valid_tie(b), b["interpreted_request"].__setitem__("forecast_freshness_status", None))),
                ("forecast_item_obs_age_1h", lambda b: (_mut_valid_tie(b), b["forecasts"][0].__setitem__("observation_age_hours", 1))),
                ("forecast_item_freshness_warning", lambda b: (_mut_valid_tie(b), b["forecasts"][0].__setitem__("freshness_warning", "missing lag_0h"))),
                ("interpreted_freshness_warnings_non_empty", lambda b: (_mut_valid_tie(b), b["interpreted_request"].__setitem__("freshness_warnings", ["lag_0h delayed"]))),
                # 預測缺失
                ("missing_second_forecast", lambda b: (_mut_valid_tie(b), b.__setitem__("forecasts", b["forecasts"][:1]))),
                # Timeout / 工具降級
                ("tool_trace_timeout", lambda b: (_mut_valid_tie(b), _set_tool_err(b, "get_pm25_history", "error", "tool_timeout"))),
                ("tool_trace_guidance_partial", lambda b: (_mut_valid_tie(b), _set_tool_err(b, "get_official_guidance", "partial", "unknown_publication_time"))),
                ("planner_request_timeout_limitation", lambda b: (_mut_valid_tie(b), b["limitations"].append("整體請求已達時間上限（request_timeout）"))),
                # 偽保守平手（ranking_reliable=False 但非真實 MAE 誤差內平手）
                ("fake_tie_compare_reason_incomplete_coverage", lambda b: (_mut_valid_tie(b), _set_compare_err(b, "partial", "incomplete_forecast_coverage"))),
                ("fake_tie_compare_reason_duration_gt_1h", lambda b: (_mut_valid_tie(b), _set_compare_err(b, "partial", "insufficient_intermediate_horizon_coverage"))),
                ("fake_tie_missing_compare_windows_in_trace", lambda b: (_mut_valid_tie(b), b.__setitem__("tool_trace", [t for t in b["tool_trace"] if t.get("tool_name") != "compare_windows"]))),
                ("fake_tie_empty_considered_windows", lambda b: (_mut_valid_tie(b), b.__setitem__("considered_windows", []))),
                ("fake_tie_diff_exceeds_mae", _make_exceed_mae),
                ("fake_tie_considered_windows_mismatch_forecast", lambda b: (_mut_valid_tie(b), b["considered_windows"][0].__setitem__("predicted_pm25_ug_m3", 99.9))),
                ("fake_tie_duplicate_horizon_window", _make_duplicate_window_spoof),
            ]
            for label, mut_fn in degrade_mutations:
                with self.subTest(agent_degrade=label):
                    rep_deg = self.w6c_smoke.run_w6c_live_ml_smoke(
                        base_url="https://air-guard-ai-mu.vercel.app",
                        station_id=SYNTH_STATION_ID,
                        expected_model_version=self.bundle_meta["model_version"],
                        allow_synthetic_model_version=True,
                        requester=_make_agent_mut_req(mut_fn),
                        now_utc=FIXED_NOW_UTC,
                    )
                    self.assertEqual(rep_deg["overall_outcome"], "degraded", msg=label)
                    self.assertFalse(rep_deg["ml_live_verified"], msg=label)
                    ag_c = next(c for c in rep_deg["cases"] if c["case_id"] == "W6C_LIVE_AGENT_QUERY")
                    self.assertEqual(ag_c["outcome"], "degraded", msg=label)
                    self.assertFalse(ag_c["excerpt"]["conservative_tie_within_mae"], msg=label)

            # 3) 負例：status="ok" 但缺少 official_guidance 或 exposure_estimate -> 必判 failed 且 ml_live_verified=False
            for ok_label, ok_mut in (
                ("ok_missing_official_guidance", lambda b: (b.__setitem__("status", "ok"), b.__setitem__("official_guidance", None))),
                ("ok_missing_exposure_estimate", lambda b: (b.__setitem__("status", "ok"), b.__setitem__("exposure_estimate", None))),
            ):
                with self.subTest(agent_ok_neg=ok_label):
                    rep_fail = self.w6c_smoke.run_w6c_live_ml_smoke(
                        base_url="https://air-guard-ai-mu.vercel.app",
                        station_id=SYNTH_STATION_ID,
                        expected_model_version=self.bundle_meta["model_version"],
                        allow_synthetic_model_version=True,
                        requester=_make_agent_mut_req(ok_mut),
                        now_utc=FIXED_NOW_UTC,
                    )
                    self.assertEqual(rep_fail["overall_outcome"], "failed", msg=ok_label)
                    self.assertFalse(rep_fail["ml_live_verified"], msg=ok_label)


if __name__ == "__main__":
    unittest.main()
