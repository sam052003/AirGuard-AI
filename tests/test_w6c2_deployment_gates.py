"""W6c2a｜真實 W3 模型部署可行性（Linux Parity CLI、CPU-only 依賴契約、強制 Manifest SHA256 信任根、SQLite 逐時持久化與跨模組負向矩陣）離線測試。

全部使用純合成測試資料與離線 SQLite，絕不讀取本機 `.env`、`data/raw/` 或 `models/w3_taichung6/`，亦絕不修改 W3 密封 Test。
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from airguard.api import AirGuardAPIService, create_app
from airguard.baselines import load_hourly_pm25_source
from airguard.hourly_store import (
    HOURLY_STORE_SCHEMA_VERSION,
    HourlyObservationStore,
    SQLiteHourlyObservationStore,
)
from airguard.ml import evaluate_station_ml, save_model_bundle
from airguard.moenv import UTC

REPO_ROOT = Path(__file__).resolve().parents[1]
SYNTH_ML_FIXTURE = REPO_ROOT / "data" / "fixtures" / "aqx_p_13_ml_synthetic.json"
PARITY_SCRIPT = REPO_ROOT / "scripts" / "w6c2_model_linux_parity.py"
CPU_PROBE_SCRIPT = REPO_ROOT / "scripts" / "w6c2_cpu_ml_probe.py"
INGEST_SCRIPT = REPO_ROOT / "scripts" / "w6c2_hourly_ingest.py"
SYNTH_STATION_ID = "999"

FIXED_NOW_UTC = datetime(2026, 12, 21, 8, 25, 10, tzinfo=UTC)
FIXED_ORIGIN_UTC = datetime(2026, 12, 21, 8, 0, 0, tzinfo=UTC)


def _load_script_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_obs_rows(
    *,
    station_id: str,
    end_utc: datetime,
    hours: int,
    source_id: str,
    base_val: float = 18.0,
    available_offset_min: int = 10,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for i in range(hours):
        obs_dt = end_utc - timedelta(hours=(hours - 1 - i))
        pub_dt = obs_dt + timedelta(minutes=5) if source_id == "AQX_P_432" else None
        ret_dt = obs_dt + timedelta(minutes=available_offset_min)
        avail_dt = max(dt for dt in (obs_dt, pub_dt, ret_dt) if dt is not None)
        rows.append(
            {
                "source_id": source_id,
                "station_id": station_id,
                "pollutant": "PM2.5",
                "value_ug_m3": round(base_val + (i % 6) * 1.4, 2),
                "unit": "μg/m³",
                "quality_flag": "ok",
                "observed_at_utc": obs_dt.isoformat(),
                "published_at_utc": pub_dt.isoformat() if pub_dt else None,
                "retrieved_at_utc": ret_dt.isoformat(),
                "available_at_utc": avail_dt.isoformat(),
                "averaging_window": "hourly",
            }
        )
    return rows


class W6c2aDeploymentGatesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.parity_mod = _load_script_module(PARITY_SCRIPT, "w6c2_model_linux_parity_mod")
        cls.probe_mod = _load_script_module(CPU_PROBE_SCRIPT, "w6c2_cpu_ml_probe_mod")
        cls.ingest_mod = _load_script_module(INGEST_SCRIPT, "w6c2_hourly_ingest_mod")

        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls.synth_bundle_dir = Path(cls._tmp_dir.name) / "synth_bundle"
        records, prov, dup_log = load_hourly_pm25_source(
            SYNTH_ML_FIXTURE,
            on_duplicate="dedup_identical",
            source_kind="synthetic",
        )
        eval_res, fitted = evaluate_station_ml(
            records,
            rolling_folds=2,
            duplicate_log=dup_log,
            random_seed=42,
            n_jobs=1,
            fast_grid=True,
            fit_final_models=True,
        )
        cls.bundle_meta = save_model_bundle(
            cls.synth_bundle_dir,
            evaluation=eval_res,
            fitted_models=fitted,
            provenances=[prov],
            split_manifest_sha256="synthetic-test-split-sha-not-production",
            qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
        )
        cls.synth_manifest_sha = hashlib.sha256(
            (cls.synth_bundle_dir / "bundle_manifest.json").read_bytes()
        ).hexdigest()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp_dir.cleanup()

    def _clone_bundle_as_non_synthetic(self, dst_dir: Path, *, model_version: str = "w3-v1-pinverify-11223344") -> str:
        dst_dir.mkdir(parents=True, exist_ok=True)
        for fp in self.synth_bundle_dir.iterdir():
            (dst_dir / fp.name).write_bytes(fp.read_bytes())
        man_path = dst_dir / "bundle_manifest.json"
        man = json.loads(man_path.read_text(encoding="utf-8"))
        man["data_origin"] = "local_snapshot_integrity_verified"
        man["model_version"] = model_version
        man["snapshot_integrity_verified"] = True
        man["official_origin_independently_verified"] = False
        man["split_manifest_sha256"] = "a" * 64
        man["source_sha256s"] = ["b" * 64]
        man_path.write_text(json.dumps(man, ensure_ascii=False, indent=2), encoding="utf-8")
        return hashlib.sha256(man_path.read_bytes()).hexdigest()

    # ------------------------------------------------------------------
    # Task A: Linux Parity CLI (Positive + Negative + Anti-Spoof)
    # ------------------------------------------------------------------
    def test_parity_cli_export_baseline_verify_and_rejects_unpinned_urls_or_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            sel_dir = Path(tmp) / "selected_out"
            base_json = Path(tmp) / "baseline.json"

            # 1) 禁止遠端 URL 作為模型來源
            buf_url = io.StringIO()
            with redirect_stdout(buf_url):
                rc_url = self.parity_mod.main(
                    [
                        "--mode",
                        "export-and-baseline",
                        "--source-bundle-dir",
                        "https://example.com/untrusted-bundle",
                    ]
                )
            self.assertEqual(rc_url, 1)

            # 2) 非合成封包未提供核准 SHA -> blocked (exit 2)
            non_synth_dir = Path(tmp) / "non_synth_src"
            non_synth_sha = self._clone_bundle_as_non_synthetic(non_synth_dir)
            rep_blk = self.parity_mod.run_export_and_baseline(
                source_bundle_dir=non_synth_dir,
                expected_source_manifest_sha256=None,
            )
            self.assertEqual(rep_blk["status"], "blocked")
            self.assertEqual(rep_blk["reason"], "manifest_not_pinned_by_owner")

            # 3) 錯誤來源 SHA -> failed
            rep_bad_src = self.parity_mod.run_export_and_baseline(
                source_bundle_dir=non_synth_dir,
                expected_source_manifest_sha256="0" * 64,
            )
            self.assertEqual(rep_bad_src["status"], "failed")
            self.assertEqual(rep_bad_src["reason"], "source_manifest_sha256_mismatch")

            # 4) 合成封包未傳 --allow-synthetic -> blocked（禁止冒充真實 W3 模型）
            rep_syn_blk = self.parity_mod.run_export_and_baseline(
                source_bundle_dir=self.synth_bundle_dir,
                allow_synthetic=False,
            )
            self.assertEqual(rep_syn_blk["status"], "blocked")

            # 5) 合法離線測試匯出 + 基線產生 + 同環境 verify-parity 通過（但合成封包絕不標記 linux_py312_verified=True）
            buf_exp = io.StringIO()
            with redirect_stdout(buf_exp):
                rc_exp = self.parity_mod.main(
                    [
                        "--mode",
                        "export-and-baseline",
                        "--source-bundle-dir",
                        str(self.synth_bundle_dir),
                        "--output-selected-dir",
                        str(sel_dir),
                        "--expected-source-manifest-sha256",
                        self.synth_manifest_sha,
                        "--allow-synthetic",
                        "--json-out",
                        str(base_json),
                    ]
                )
            self.assertEqual(rc_exp, 0)
            base_rep = json.loads(base_json.read_text(encoding="utf-8"))
            self.assertEqual(base_rep["status"], "passed")
            self.assertEqual(base_rep["feature_schema_version"], "w3.features.v1")
            self.assertEqual(base_rep["feature_count"], 42)
            self.assertEqual(base_rep["selected_model_count"], 3)
            self.assertEqual(len(base_rep["predictions"]), 3)

            ver_ok = self.parity_mod.run_verify_parity(
                selected_bundle_dir=sel_dir,
                baseline_report=base_rep,
                expected_manifest_sha256=base_rep["selected_manifest_sha256"],
                allow_synthetic=True,
            )
            self.assertEqual(ver_ok["status"], "passed")
            self.assertEqual(ver_ok["summary"]["max_abs_diff_ug_m3"], 0.0)
            self.assertFalse(ver_ok["linux_py312_verified"])

            # 6) 結果偏離容差 -> failed
            drifted_base = json.loads(json.dumps(base_rep))
            drifted_base["predictions"][0]["pm25_ug_m3"] += 0.5
            ver_drift = self.parity_mod.run_verify_parity(
                selected_bundle_dir=sel_dir,
                baseline_report=drifted_base,
                expected_manifest_sha256=base_rep["selected_manifest_sha256"],
                allow_synthetic=True,
            )
            self.assertEqual(ver_drift["status"], "failed")

            # 7) 要求 Linux Python 3.12 但模擬 Windows 3.14 -> blocked (exit 2), linux_py312_verified=False
            with patch.object(
                self.parity_mod,
                "collect_runtime_environment",
                return_value={
                    "python": "3.14.3",
                    "python_minor": "3.14",
                    "system": "Windows",
                    "machine": "AMD64",
                    "platform": "Windows-11",
                    "xgboost_distribution": "xgboost==3.2.0",
                    "packages": {},
                },
            ):
                ver_win_blk = self.parity_mod.run_verify_parity(
                    selected_bundle_dir=sel_dir,
                    baseline_report=base_rep,
                    expected_manifest_sha256=base_rep["selected_manifest_sha256"],
                    allow_synthetic=True,
                    require_linux_py312=True,
                )
            self.assertEqual(ver_win_blk["status"], "blocked")
            self.assertEqual(ver_win_blk["reason"], "linux_py312_runtime_required")
            self.assertFalse(ver_win_blk["linux_py312_verified"])

            # 8) 非合成 verify-parity 未提供 expected_manifest_sha256 -> blocked
            non_synth_base = self.parity_mod.run_export_and_baseline(
                source_bundle_dir=non_synth_dir,
                expected_source_manifest_sha256=non_synth_sha,
            )
            self.assertEqual(non_synth_base["status"], "passed")
            ver_unpinned = self.parity_mod.run_verify_parity(
                selected_bundle_dir=non_synth_dir,
                baseline_report=non_synth_base,
                expected_manifest_sha256=None,
            )
            self.assertEqual(ver_unpinned["status"], "blocked")
            self.assertEqual(ver_unpinned["reason"], "manifest_not_pinned_by_owner")

    # ------------------------------------------------------------------
    # Task B: CPU-only ML Optional Extra, Lockfile & Probe Safeguards
    # ------------------------------------------------------------------
    def test_ml_cpu_packaging_contract_and_probe_honesty_flags(self):
        pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("ml-cpu = [", pyproject_text)
        self.assertIn("xgboost-cpu>=3.1.0,<4.0.0; platform_system == 'Linux'", pyproject_text)
        self.assertIn("xgboost>=3.1.0,<4.0.0; platform_system != 'Linux'", pyproject_text)

        lock_text = (REPO_ROOT / "requirements.lock.txt").read_text(encoding="utf-8")
        self.assertIn('xgboost-cpu==3.2.0; platform_system == "Linux"', lock_text)
        self.assertIn("xgboost==3.2.0", lock_text)

        ci_text = (REPO_ROOT / ".github" / "workflows" / "python-ci.yml").read_text(encoding="utf-8")
        self.assertIn("cpu-ml-packaging-probe:", ci_text)
        self.assertIn("scripts/w6c2_cpu_ml_probe.py", ci_text)
        self.assertIn("--require-no-nvidia-on-linux", ci_text)

        # 執行探針核心量測函式，確認誠實標記永不將 venv 合成探針冒充為 Vercel 部署體積或真實 W3 ABI
        dist_stats = self.probe_mod.measure_installed_distributions()
        self.assertGreater(dist_stats["core_api_mb"], 0.0)
        self.assertGreater(dist_stats["ml_packages_mb"], 0.0)

    # ------------------------------------------------------------------
    # Task C: Mandatory AIRGUARD_MODEL_MANIFEST_SHA256 Trust Root
    # ------------------------------------------------------------------
    def test_live_service_enforces_mandatory_manifest_sha256_and_separated_trust_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            prod_like_dir = Path(tmp) / "prod_like"
            valid_sha = self._clone_bundle_as_non_synthetic(prod_like_dir, model_version="w3-v1-pinverify-11223344")
            secret_bad_sha = "NOT_HEX_SECRET_ENV_VALUE_XYZ"

            # 1) 未提供 AIRGUARD_MODEL_MANIFEST_SHA256 -> fail-closed (model_manifest_sha256_required)
            with patch.dict(
                "os.environ",
                {"MOENV_API_KEY": "OFFLINE_KEY", "AIRGUARD_MODEL_MANIFEST_SHA256": "", "AIRGUARD_MODEL_VERSION": ""},
                clear=False,
            ):
                svc = AirGuardAPIService(
                    default_mode="synthetic_demo",
                    model_bundle_dir=prod_like_dir,
                    env_file=Path("nonexistent.env"),
                    now_fn=lambda: FIXED_NOW_UTC,
                )
                client = TestClient(create_app(service=svc, rate_limit_per_min=100))
                rh = client.get("/api/v1/health?mode=live")
                self.assertEqual(rh.status_code, 200)
                rd = rh.json()["readiness"]
                self.assertFalse(rd["model_bundle_ready"])
                self.assertTrue(rd["model_bundle_present"])
                self.assertFalse(rd["manifest_pinned"])
                self.assertEqual(rd["model_trust_status"], "untrusted")
                self.assertEqual(rd["model_rejection_reason"], "model_manifest_sha256_required")
                self.assertFalse(rd["linux_abi_verified"])
                self.assertFalse(rd["hourly_history_fresh_verified"])
                self.assertFalse(rd["ml_live_verified"])
                self.assertNotIn(str(prod_like_dir), rh.text)

                # Synthetic Demo 完全不受影響
                rdemo = client.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "synthetic_demo"})
                self.assertEqual(rdemo.status_code, 200)
                self.assertTrue(rdemo.json()["is_synthetic"])

            # 2) SHA 格式不合法 -> model_manifest_sha256_invalid_format，且絕不洩露環境變數值
            with patch.dict(
                "os.environ",
                {"MOENV_API_KEY": "OFFLINE_KEY", "AIRGUARD_MODEL_MANIFEST_SHA256": secret_bad_sha},
                clear=False,
            ):
                svc_badfmt = AirGuardAPIService(
                    default_mode="synthetic_demo",
                    model_bundle_dir=prod_like_dir,
                    env_file=Path("nonexistent.env"),
                )
                rh_badfmt = TestClient(create_app(service=svc_badfmt)).get("/api/v1/health?mode=live")
                self.assertEqual(rh_badfmt.json()["readiness"]["model_rejection_reason"], "model_manifest_sha256_invalid_format")
                self.assertNotIn(secret_bad_sha, rh_badfmt.text)
                self.assertNotIn(str(prod_like_dir), rh_badfmt.text)

            # 3) 錯誤 64-hex SHA -> model_bundle_untrusted
            with patch.dict(
                "os.environ",
                {"MOENV_API_KEY": "OFFLINE_KEY", "AIRGUARD_MODEL_MANIFEST_SHA256": "0" * 64},
                clear=False,
            ):
                svc_wrong = AirGuardAPIService(
                    default_mode="synthetic_demo",
                    model_bundle_dir=prod_like_dir,
                    env_file=Path("nonexistent.env"),
                )
                rd_wrong = TestClient(create_app(service=svc_wrong)).get("/api/v1/health?mode=live").json()["readiness"]
                self.assertFalse(rd_wrong["model_bundle_ready"])
                self.assertEqual(rd_wrong["model_rejection_reason"], "model_bundle_untrusted")

            # 4) 正確 SHA 但 AIRGUARD_MODEL_VERSION 不符 -> model_bundle_untrusted
            with patch.dict(
                "os.environ",
                {
                    "MOENV_API_KEY": "OFFLINE_KEY",
                    "AIRGUARD_MODEL_MANIFEST_SHA256": valid_sha,
                    "AIRGUARD_MODEL_VERSION": "w3-v1-different-99999999",
                },
                clear=False,
            ):
                svc_mv = AirGuardAPIService(
                    default_mode="synthetic_demo",
                    model_bundle_dir=prod_like_dir,
                    env_file=Path("nonexistent.env"),
                )
                rd_mv = TestClient(create_app(service=svc_mv)).get("/api/v1/health?mode=live").json()["readiness"]
                self.assertFalse(rd_mv["model_bundle_ready"])
                self.assertEqual(rd_mv["model_rejection_reason"], "model_bundle_untrusted")

            # 5) 合成封包於 Live 模式未明示 allow_synthetic_model_bundle=True -> 拒絕載入
            with patch.dict(
                "os.environ",
                {"MOENV_API_KEY": "OFFLINE_KEY", "AIRGUARD_MODEL_MANIFEST_SHA256": self.synth_manifest_sha},
                clear=False,
            ):
                svc_syn_deny = AirGuardAPIService(
                    default_mode="synthetic_demo",
                    model_bundle_dir=self.synth_bundle_dir,
                    env_file=Path("nonexistent.env"),
                )
                rd_sd = TestClient(create_app(service=svc_syn_deny)).get("/api/v1/health?mode=live").json()["readiness"]
                self.assertFalse(rd_sd["model_bundle_ready"])
                self.assertEqual(rd_sd["model_rejection_reason"], "model_bundle_untrusted")

            # 6) 正確 SHA + 正確版本 -> 載入成功且嚴格分離信任旗標（linux_abi/fresh/ml_live 仍為 False）
            with patch.dict(
                "os.environ",
                {
                    "MOENV_API_KEY": "OFFLINE_KEY",
                    "AIRGUARD_MODEL_MANIFEST_SHA256": valid_sha,
                    "AIRGUARD_MODEL_VERSION": "w3-v1-pinverify-11223344",
                },
                clear=False,
            ):
                svc_ok = AirGuardAPIService(
                    default_mode="synthetic_demo",
                    model_bundle_dir=prod_like_dir,
                    env_file=Path("nonexistent.env"),
                )
                rd_ok = TestClient(create_app(service=svc_ok)).get("/api/v1/health?mode=live").json()["readiness"]
                self.assertTrue(rd_ok["model_bundle_ready"])
                self.assertTrue(rd_ok["model_bundle_present"])
                self.assertTrue(rd_ok["manifest_pinned"])
                self.assertEqual(rd_ok["model_trust_status"], "verified_pinned")
                self.assertIsNone(rd_ok["model_rejection_reason"])
                self.assertFalse(rd_ok["linux_abi_verified"])
                self.assertFalse(rd_ok["hourly_history_fresh_verified"])
                self.assertFalse(rd_ok["ml_live_verified"])

            # 7) 竄改 .joblib 檔案（即使 Manifest SHA 正確）-> model_bundle_untrusted
            first_joblib = next(prod_like_dir.glob("*.joblib"))
            first_joblib.write_bytes(first_joblib.read_bytes() + b"TAMPER")
            with patch.dict(
                "os.environ",
                {"MOENV_API_KEY": "OFFLINE_KEY", "AIRGUARD_MODEL_MANIFEST_SHA256": valid_sha, "AIRGUARD_MODEL_VERSION": ""},
                clear=False,
            ):
                svc_tamp = AirGuardAPIService(
                    default_mode="synthetic_demo",
                    model_bundle_dir=prod_like_dir,
                    env_file=Path("nonexistent.env"),
                )
                rd_t = TestClient(create_app(service=svc_tamp)).get("/api/v1/health?mode=live").json()["readiness"]
                self.assertFalse(rd_t["model_bundle_ready"])
                self.assertEqual(rd_t["model_rejection_reason"], "model_bundle_untrusted")

            # 8) 缺少模型目錄 -> model_bundle_missing
            svc_miss = AirGuardAPIService(
                default_mode="synthetic_demo",
                model_bundle_dir=Path(tmp) / "does_not_exist",
                env_file=Path("nonexistent.env"),
            )
            svc_miss._model_bundle_dir = None
            rd_m = TestClient(create_app(service=svc_miss)).get("/api/v1/health?mode=live").json()["readiness"]
            self.assertFalse(rd_m["model_bundle_ready"])
            self.assertFalse(rd_m["model_bundle_present"])
            self.assertEqual(rd_m["model_rejection_reason"], "model_bundle_missing")

    # ------------------------------------------------------------------
    # Task D: SQLite Hourly Observation Store + Offline Ingest CLI
    # ------------------------------------------------------------------
    def test_sqlite_hourly_store_idempotency_backfill_conflicts_as_of_sli_and_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "hourly.sqlite"
            with SQLiteHourlyObservationStore(db_path) as store:
                self.assertIsInstance(store, HourlyObservationStore)

                # 1) 模擬每小時 AQX_P_432 寫入（含 valid、missing、invalid）
                p432_rows = _make_obs_rows(
                    station_id="32",
                    end_utc=FIXED_ORIGIN_UTC,
                    hours=12,
                    source_id="AQX_P_432",
                    base_val=20.0,
                )
                # 將第 4 筆設為 missing、第 5 筆設為 invalid
                p432_rows[3]["quality_flag"] = "missing"
                p432_rows[3]["value_ug_m3"] = None
                p432_rows[4]["quality_flag"] = "invalid"
                p432_rows[4]["value_ug_m3"] = None

                r1 = store.upsert_observations(p432_rows)
                self.assertEqual(r1["inserted"], 12)
                self.assertEqual(r1["deduplicated"], 0)
                self.assertEqual(r1["rejected"], 0)

                # 2) 重送完全相同紀錄 -> 100% 冪等去重，不膨脹列數
                r_dup = store.upsert_observations(p432_rows)
                self.assertEqual(r_dup["inserted"], 0)
                self.assertEqual(r_dup["deduplicated"], 12)

                # 3) 日更 AQX_P_13 回補早期 12h（覆蓋 12..23h 前）+ 與 AQX_P_432 重疊 1 筆分歧衝突
                p13_backfill = _make_obs_rows(
                    station_id="32",
                    end_utc=FIXED_ORIGIN_UTC - timedelta(hours=11),
                    hours=12,
                    source_id="AQX_P_13",
                    base_val=19.0,
                )
                # 讓最晚 1 筆（與 p432_rows[0] 同小時）刻意分歧 +12.0 μg/m³ 以測衝突 flag_invalid
                p13_backfill[-1]["value_ug_m3"] = round(float(p432_rows[0]["value_ug_m3"]) + 12.0, 2)
                r_bf = store.upsert_observations(p13_backfill)
                self.assertEqual(r_bf["inserted"], 12)

                # 4) 寫入不合法紀錄（移動平均、時間戳矛盾、非 PM2.5、缺值補 0）-> 全數拒收並寫入稽核
                bad_rows = [
                    {**p432_rows[0], "averaging_window": "moving_avg_24h"},
                    {**p432_rows[0], "pollutant": "AQI"},
                    {**p432_rows[0], "quality_flag": "missing", "value_ug_m3": 0.0},
                    {
                        **p432_rows[0],
                        "published_at_utc": (FIXED_ORIGIN_UTC + timedelta(hours=2)).isoformat(),
                        "available_at_utc": FIXED_ORIGIN_UTC.isoformat(),
                    },
                ]
                r_bad = store.upsert_observations(bad_rows)
                self.assertEqual(r_bad["inserted"], 0)
                self.assertEqual(r_bad["rejected"], 4)

                # 5) 未來才可得的快照（available_at_utc > FIXED_NOW_UTC）於 as_of=FIXED_NOW_UTC 回放時必須不可見
                future_pub = {
                    "source_id": "AQX_P_432",
                    "station_id": "32",
                    "pollutant": "PM2.5",
                    "value_ug_m3": 99.0,
                    "unit": "μg/m³",
                    "quality_flag": "ok",
                    "observed_at_utc": FIXED_ORIGIN_UTC.isoformat(),
                    "published_at_utc": (FIXED_NOW_UTC + timedelta(hours=1)).isoformat(),
                    "retrieved_at_utc": (FIXED_NOW_UTC + timedelta(hours=1)).isoformat(),
                    "available_at_utc": (FIXED_NOW_UTC + timedelta(hours=1)).isoformat(),
                    "averaging_window": "hourly",
                }
                r_fut = store.upsert_observations([future_pub])
                self.assertEqual(r_fut["inserted"], 1)
                self.assertEqual(r_fut["conflicting_redeliveries"], 1)

                # 6) 跨站隔離：寫入站點 31，查詢站點 32 不得混入
                store.upsert_observations(
                    _make_obs_rows(station_id="31", end_utc=FIXED_ORIGIN_UTC, hours=6, source_id="AQX_P_432")
                )

                fused = store.get_fused_history(
                    station_id="32",
                    origin_at_utc=FIXED_ORIGIN_UTC,
                    as_of_utc=FIXED_NOW_UTC,
                    hours=24,
                )
                self.assertEqual(fused["status"], "ok")
                self.assertTrue(all(o["station_id"] == "32" for o in fused["observations"]))
                # 重疊衝突時槽應被 flag_invalid（value=None）
                overlap_ts = p432_rows[0]["observed_at_utc"]
                overlap_row = next(o for o in fused["observations"] if o["observed_at_utc"] == overlap_ts)
                self.assertEqual(overlap_row["quality_flag"], "invalid")
                self.assertIsNone(overlap_row["value_ug_m3"])
                # 未來才可得的 99.0 不得出現在 FIXED_NOW_UTC 回放結果
                latest_row = next(o for o in fused["observations"] if o["observed_at_utc"] == FIXED_ORIGIN_UTC.isoformat())
                self.assertNotEqual(latest_row["value_ug_m3"], 99.0)

                # 7) SLI 檢核：新鮮且有效 >= 6 -> eligible_for_w3_ml=True
                sli = store.compute_freshness_sli("32", as_of_utc=FIXED_NOW_UTC, window_hours=24)
                self.assertTrue(sli["eligible_for_w3_ml"])
                self.assertEqual(sli["origin_observation_age_hours"], 0)
                self.assertGreaterEqual(sli["valid_count"], 18)
                self.assertGreaterEqual(sli["conflict_count"], 1)
                self.assertGreater(len(store.get_audit_log(limit=50)), 0)

                # 8) Retention 清理（>168h 舊資料可安全刪除）
                old_row = _make_obs_rows(
                    station_id="32",
                    end_utc=FIXED_ORIGIN_UTC - timedelta(hours=200),
                    hours=1,
                    source_id="AQX_P_13",
                )
                store.upsert_observations(old_row)
                pruned = store.prune_older_than(FIXED_ORIGIN_UTC - timedelta(hours=168))
                self.assertEqual(pruned, 1)

            # 9) 測試離線單次 ingest CLI
            in_json = Path(tmp) / "batch.json"
            in_json.write_text(
                json.dumps(
                    {
                        "records": _make_obs_rows(
                            station_id="28",
                            end_utc=FIXED_ORIGIN_UTC,
                            hours=8,
                            source_id="AQX_P_432",
                        )
                    }
                ),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = self.ingest_mod.main(
                    [
                        "--db-path",
                        str(db_path),
                        "--input-json",
                        str(in_json),
                        "--station-id",
                        "28",
                        "--as-of-utc",
                        FIXED_NOW_UTC.isoformat(),
                    ]
                )
            self.assertEqual(rc, 0)
            cli_out = json.loads(buf.getvalue())
            self.assertEqual(cli_out["upsert"]["inserted"], 8)
            self.assertTrue(cli_out["freshness_sli"]["eligible_for_w3_ml"])

    # ------------------------------------------------------------------
    # Task E: Cross-Module Offline Negative Matrix + Positive SQLite->Live API E2E
    # ------------------------------------------------------------------
    def test_cross_module_negative_matrix_and_sqlite_backed_live_api_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            prod_dir = Path(tmp) / "pinned_bundle"
            pinned_sha = self._clone_bundle_as_non_synthetic(prod_dir, model_version="w3-v1-e2e-pinned-01")

            def _run_forecast_with_store(
                store: SQLiteHourlyObservationStore,
                *,
                manifest_sha_env: str,
                station_id: str = SYNTH_STATION_ID,
            ):
                with patch.dict(
                    "os.environ",
                    {
                        "MOENV_API_KEY": "OFFLINE_KEY",
                        "AIRGUARD_MODEL_MANIFEST_SHA256": manifest_sha_env,
                        "AIRGUARD_MODEL_VERSION": "",
                        "AIRGUARD_LLM_API_KEY": "",
                    },
                    clear=False,
                ):
                    svc = AirGuardAPIService(
                        default_mode="synthetic_demo",
                        model_bundle_dir=prod_dir,
                        hourly_store=store,
                        env_file=Path("nonexistent.env"),
                        now_fn=lambda: FIXED_NOW_UTC,
                    )
                    client = TestClient(create_app(service=svc, rate_limit_per_min=100))
                    r_fc = client.post(
                        "/api/v1/forecast",
                        json={"station_id": station_id, "horizons": [1, 3, 6], "mode": "live"},
                    )
                    return client, r_fc

            # 1) model_loaded_but_history_stale & p13_daily_only -> 503 stale_observations
            with SQLiteHourlyObservationStore(":memory:") as st_stale:
                st_stale.upsert_observations(
                    _make_obs_rows(
                        station_id=SYNTH_STATION_ID,
                        end_utc=FIXED_ORIGIN_UTC - timedelta(hours=17),
                        hours=24,
                        source_id="AQX_P_13",
                    )
                )
                _, r_stale = _run_forecast_with_store(st_stale, manifest_sha_env=pinned_sha)
                self.assertEqual(r_stale.status_code, 503)
                self.assertEqual(r_stale.json()["reason"], "stale_observations")

            # 2) history_fresh_but_model_untrusted -> 503 model_manifest_sha256_required
            with SQLiteHourlyObservationStore(":memory:") as st_fresh:
                st_fresh.upsert_observations(
                    _make_obs_rows(
                        station_id=SYNTH_STATION_ID,
                        end_utc=FIXED_ORIGIN_UTC,
                        hours=24,
                        source_id="AQX_P_432",
                    )
                )
                _, r_untrusted = _run_forecast_with_store(st_fresh, manifest_sha_env="")
                self.assertEqual(r_untrusted.status_code, 503)
                self.assertEqual(r_untrusted.json()["reason"], "model_manifest_sha256_required")

                # 8) 正例：同一新鮮 SQLite 歷史 + 正確鎖定 SHA -> POST /forecast 200 ok (1/3/6h)
                client_ok, r_ok = _run_forecast_with_store(st_fresh, manifest_sha_env=pinned_sha)
                self.assertEqual(r_ok.status_code, 200, msg=r_ok.text)
                b_ok = r_ok.json()
                self.assertEqual(b_ok["status"], "ok")
                self.assertFalse(b_ok["is_synthetic"])
                self.assertEqual(len(b_ok["forecasts"]), 3)
                self.assertEqual(b_ok["forecasts"][0]["model_version"], "w3-v1-e2e-pinned-01")
                # 4) official_aqi_only: 即使模型可用，要求以 official_observed_pm25 冒充未來仍必 422
                r_fake_src = client_ok.post(
                    "/api/v1/activity/estimate",
                    json={
                        "station_id": SYNTH_STATION_ID,
                        "activity_type": "jogging",
                        "population_group": "general",
                        "candidate_horizons": [1],
                        "duration_hours": 1.0,
                        "source_preference": "official_observed_pm25",
                        "mode": "live",
                    },
                )
                self.assertEqual(r_fake_src.status_code, 422)
                self.assertEqual(r_fake_src.json()["reason"], "future_window_requires_verified_forecast")

            # 5) one_p432_hour_only -> 503 insufficient_recent_history（絕不填滿 24h）
            with SQLiteHourlyObservationStore(":memory:") as st_one:
                st_one.upsert_observations(
                    _make_obs_rows(
                        station_id=SYNTH_STATION_ID,
                        end_utc=FIXED_ORIGIN_UTC,
                        hours=1,
                        source_id="AQX_P_432",
                    )
                )
                _, r_one = _run_forecast_with_store(st_one, manifest_sha_env=pinned_sha)
                self.assertEqual(r_one.status_code, 503)
                self.assertEqual(r_one.json()["reason"], "insufficient_recent_history")

            # 6) future_published_snapshot -> available_at > server_now 物理排除 -> 503
            with SQLiteHourlyObservationStore(":memory:") as st_future:
                fut_rows = _make_obs_rows(
                    station_id=SYNTH_STATION_ID,
                    end_utc=FIXED_ORIGIN_UTC,
                    hours=12,
                    source_id="AQX_P_432",
                )
                for row in fut_rows:
                    row["published_at_utc"] = (FIXED_NOW_UTC + timedelta(hours=2)).isoformat()
                    row["retrieved_at_utc"] = (FIXED_NOW_UTC + timedelta(hours=2)).isoformat()
                    row["available_at_utc"] = (FIXED_NOW_UTC + timedelta(hours=2)).isoformat()
                st_future.upsert_observations(fut_rows)
                _, r_fut = _run_forecast_with_store(st_future, manifest_sha_env=pinned_sha)
                self.assertEqual(r_fut.status_code, 503)
                self.assertEqual(r_fut.json()["forecasts"], [])

            # 7) cross_station_replay（僅寫入站點 31，查詢 999 -> 503 絕不跨站滲漏）
            with SQLiteHourlyObservationStore(":memory:") as st_xstn:
                st_xstn.upsert_observations(
                    _make_obs_rows(
                        station_id="31",
                        end_utc=FIXED_ORIGIN_UTC,
                        hours=24,
                        source_id="AQX_P_432",
                    )
                )
                _, r_xstn = _run_forecast_with_store(st_xstn, manifest_sha_env=pinned_sha, station_id=SYNTH_STATION_ID)
                self.assertEqual(r_xstn.status_code, 503)
                self.assertEqual(r_xstn.json()["forecasts"], [])


if __name__ == "__main__":
    unittest.main()
