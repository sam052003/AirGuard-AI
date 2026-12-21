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
from airguard.ml import PM25ForecastService, evaluate_station_ml, save_model_bundle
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
    retrieved_at_utc: datetime = FIXED_NOW_UTC,
    base_val: float = 16.0,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    start = end_utc - timedelta(hours=hours - 1)
    for i in range(hours):
        dt = start + timedelta(hours=i)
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
                "published_at_utc": dt.isoformat() if source_id == "AQX_P_432" else None,
                "retrieved_at_utc": retrieved_at_utc.isoformat(),
                "available_at_utc": (dt + timedelta(minutes=10)).isoformat(),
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
            "retrieved_at_utc": FIXED_NOW_UTC.isoformat(),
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

            # 4) W6c Live Smoke 離線驗證（允許合成測試版號做契約測試）
            w6c_rep = self.w6c_smoke.run_w6c_live_ml_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                station_id=SYNTH_STATION_ID,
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
                rc = self.w6c_smoke.main(["--base-url", "https://air-guard-ai-mu.vercel.app", "--format", "json"])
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


if __name__ == "__main__":
    unittest.main()
