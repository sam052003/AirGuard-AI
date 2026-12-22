"""W6-RealML-G3（Issue #50）｜Neon Free PostgreSQL、每小時 AQX_P_432 Collector 與 42 維因果特徵就緒測試。

誠實聲明：
- 本檔案全數為離線確定性契約與整合測試（使用 SQLite／模擬連線與合成模型），
  **絕不**建立真實 Neon 雲端資料庫、**絕不**啟用每小時排程，亦**絕不**代表 G3 雲端環境或 G4 Live ML 已完成驗收。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from airguard.agent.adapters import LiveW1W3ToolProvider  # noqa: E402
from airguard.api.app import create_app  # noqa: E402
from airguard.api.service import AirGuardAPIService  # noqa: E402
from airguard.baselines import load_hourly_pm25_source  # noqa: E402
from airguard.hourly_collector import (  # noqa: E402
    TAICHUNG_6_STATION_IDS,
    assess_six_station_42_feature_readiness,
    assess_station_42_feature_readiness,
    backfill_aqx_p13_payload_once,
    collect_aqx_p432_payload_once,
)
from airguard.hourly_store import SQLiteHourlyObservationStore  # noqa: E402
from airguard.ml import evaluate_station_ml, export_selected_model_bundle, save_model_bundle  # noqa: E402
from airguard.moenv import UTC  # noqa: E402
from airguard.postgres_store import classify_postgres_endpoint  # noqa: E402


def _p432_snapshot(obs_utc: datetime, base_val: float = 20.0) -> dict[str, Any]:
    taipei_str = (obs_utc + timedelta(hours=8)).strftime("%Y/%m/%d %H:%M:%S")
    names = {"28": "豐原", "29": "沙鹿", "30": "大里", "31": "忠明", "32": "西屯", "88": "臺灣大道"}
    return {
        "records": [
            {
                "siteid": sid,
                "sitename": names[sid],
                "county": "臺中市",
                "aqi": "135",  # 刻意不同於 PM2.5，確保絕不以 AQI 冒充
                "pm2.5": f"{base_val + idx * 0.5:.1f}",
                "pm2.5_avg": "75.0",  # 刻意不同於當小時 PM2.5
                "publishtime": taipei_str,
            }
            for idx, sid in enumerate(TAICHUNG_6_STATION_IDS)
        ]
    }


def _build_temp_synthetic_bundle(tmp_root: Path, *, station_id: str = "32") -> tuple[Path, str, str]:
    fixture = REPO_ROOT / "data" / "fixtures" / "aqx_p_13_ml_synthetic.json"
    records, prov, dup_log = load_hourly_pm25_source(
        fixture, on_duplicate="dedup_identical", source_kind="synthetic"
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
    raw_dir = tmp_root / "raw_bundle"
    save_model_bundle(
        raw_dir,
        evaluation=eval_res,
        fitted_models=fitted,
        provenances=[prov],
        split_manifest_sha256="synthetic-g3-test-split",
        qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
    )
    manifest = json.loads((raw_dir / "bundle_manifest.json").read_text(encoding="utf-8"))
    st_meta = json.loads(json.dumps(manifest["stations"]["999"]))
    st_meta["station_id"] = station_id
    for h_key, h_meta in st_meta["horizons"].items():
        for m_name, m_meta in h_meta["models"].items():
            old_f = raw_dir / m_meta["file"]
            new_name = f"station_{station_id}_{h_key}_{m_name}.joblib"
            (raw_dir / new_name).write_bytes(old_f.read_bytes())
            m_meta["file"] = new_name
    manifest["stations"] = {station_id: st_meta}
    (raw_dir / "bundle_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    sel_dir = tmp_root / "selected_bundle"
    exp = export_selected_model_bundle(raw_dir, sel_dir)
    return sel_dir, exp["bundle_manifest_sha256"], str(manifest["model_version"])


class TestW6RealMLG3EndpointAndFeatureReadiness(unittest.TestCase):
    def test_classify_postgres_endpoint_neon_direct_vs_pooler_zero_secret_leak(self) -> None:
        secret = "NeonTopSecretPw_887766"
        direct = classify_postgres_endpoint(
            f"postgresql://airguard_collector:{secret}@ep-cool-pine-123456.us-east-1.aws.neon.tech/airguard?sslmode=require"
        )
        self.assertTrue(direct["valid"])
        self.assertTrue(direct["is_neon_host"])
        self.assertFalse(direct["is_neon_pooler"])
        self.assertEqual(direct["connection_mode"], "neon_direct_tls")
        self.assertTrue(direct["tls_required"])
        self.assertNotIn(secret, json.dumps(direct))

        pooled = classify_postgres_endpoint(
            f"postgresql://airguard_api_reader:{secret}@ep-cool-pine-123456-pooler.us-east-1.aws.neon.tech/airguard?sslmode=require"
        )
        self.assertTrue(pooled["valid"])
        self.assertTrue(pooled["is_neon_host"])
        self.assertTrue(pooled["is_neon_pooler"])
        self.assertEqual(pooled["connection_mode"], "neon_pooled_tls")
        self.assertNotIn(secret, json.dumps(pooled))

        local = classify_postgres_endpoint(f"postgresql://u:{secret}@127.0.0.1:5432/airguard?sslmode=disable")
        self.assertTrue(local["is_local"])
        self.assertEqual(local["connection_mode"], "local")
        self.assertFalse(local["tls_required"])

        bad = classify_postgres_endpoint(f"postgresql://u:{secret}@127.0.0.1:badport/airguard")
        self.assertFalse(bad["valid"])
        self.assertNotIn(secret, json.dumps(bad))

    def test_six_station_42_feature_readiness_lifecycle_warmup_partial_full_and_stale(self) -> None:
        origin = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
        as_of = origin + timedelta(minutes=20)

        with SQLiteHourlyObservationStore(":memory:") as store:
            # 1) 空庫（即使 DB 連通正常）-> 必須 failed，絕不可冒充 Live ML Ready
            v_empty = assess_six_station_42_feature_readiness(store, as_of_utc=as_of)
            self.assertEqual(v_empty["overall_status"], "failed")
            self.assertFalse(v_empty["all_stations_42_features_ready"])
            self.assertFalse(v_empty["ml_live_verified"])
            self.assertTrue(v_empty["db_connectivity_only_does_not_imply_live_ml_ready"])
            self.assertEqual(v_empty["failing_stations"], list(TAICHUNG_6_STATION_IDS))

            # 2) 初期 3 小時（< 6 筆，最新 <= 2h）-> 必為 blocked_warmup
            for h_back in (2, 1, 0):
                obs = origin - timedelta(hours=h_back)
                collect_aqx_p432_payload_once(
                    _p432_snapshot(obs, base_val=18.0 + h_back),
                    store,
                    retrieved_at_utc=obs + timedelta(minutes=10),
                )
            v_warm = assess_six_station_42_feature_readiness(store, as_of_utc=as_of)
            self.assertEqual(v_warm["overall_status"], "blocked_warmup")
            self.assertFalse(v_warm["all_stations_42_features_ready"])
            self.assertEqual(v_warm["warmup_stations"], list(TAICHUNG_6_STATION_IDS))
            self.assertFalse(v_warm["forward_fill_used"])
            self.assertFalse(v_warm["missing_filled_with_zero"])
            self.assertEqual(v_warm["w3_test_split"], "sealed_not_evaluated")

            # 3) 補滿最近 8 小時 AQX_P_432 -> 42 維可組裝，但誠實標記 ready_with_missing_long_lags（缺 lag_48h, lag_168h）
            for h_back in (7, 6, 5, 4, 3):
                obs = origin - timedelta(hours=h_back)
                collect_aqx_p432_payload_once(
                    _p432_snapshot(obs, base_val=20.0 + h_back),
                    store,
                    retrieved_at_utc=obs + timedelta(minutes=10),
                )
            v_short = assess_six_station_42_feature_readiness(store, as_of_utc=as_of)
            self.assertEqual(v_short["overall_status"], "ready_with_missing_long_lags")
            self.assertTrue(v_short["all_stations_42_features_ready"])
            self.assertFalse(v_short["all_stations_full_169h_lags_ready"])
            st32_short = v_short["per_station"]["32"]
            self.assertEqual(st32_short["feature_count"], 42)
            self.assertEqual(st32_short["feature_schema_version"], "w3.features.v1")
            self.assertEqual(st32_short["long_lags_missing"], [48, 168])
            self.assertEqual(st32_short["lags_present"], [0, 1, 3, 6])
            self.assertEqual(st32_short["sources_used"], ["AQX_P_432"])
            self.assertFalse(st32_short["forward_fill_used"])
            self.assertFalse(st32_short["missing_filled_with_zero"])

            # 4) 補入過去 168h（含 lag_12h/24h/48h/168h）歷史觀測 -> 進入 ready_full_lags
            extra_rows = []
            for sid in TAICHUNG_6_STATION_IDS:
                for h_back in (12, 24, 48, 168):
                    obs = origin - timedelta(hours=h_back)
                    extra_rows.append(
                        {
                            "source_id": "AQX_P_13",
                            "station_id": sid,
                            "pollutant": "PM2.5",
                            "value_ug_m3": 22.0,
                            "unit": "μg/m³",
                            "quality_flag": "ok",
                            "observed_at_utc": obs.isoformat(),
                            "published_at_utc": obs.isoformat(),
                            "retrieved_at_utc": (obs + timedelta(hours=1)).isoformat(),
                            "available_at_utc": (obs + timedelta(hours=1)).isoformat(),
                            "averaging_window": "hourly",
                        }
                    )
            store.upsert_observations(extra_rows)
            v_full = assess_six_station_42_feature_readiness(store, as_of_utc=as_of)
            self.assertEqual(v_full["overall_status"], "ready_full_lags")
            self.assertTrue(v_full["all_stations_42_features_ready"])
            self.assertTrue(v_full["all_stations_full_169h_lags_ready"])
            st32_full = v_full["per_station"]["32"]
            self.assertEqual(st32_full["lags_present"], [0, 1, 3, 6, 12, 24, 48, 168])
            self.assertEqual(st32_full["lags_missing"], [])
            self.assertEqual(st32_full["feature_coverage_ratio"], 1.0)
            self.assertIn("AQX_P_432", st32_full["sources_used"])
            self.assertIn("AQX_P_13", st32_full["sources_used"])

            # 5) 牆鐘時間推進至 16:59Z（最新觀測 14:00Z 延遲 2.98h > 2.0h）-> 必須 failed（不可放行過期資料）
            v_stale = assess_six_station_42_feature_readiness(
                store, as_of_utc=datetime(2026, 12, 10, 16, 59, tzinfo=UTC)
            )
            self.assertEqual(v_stale["overall_status"], "failed")
            self.assertFalse(v_stale["all_stations_42_features_ready"])
            self.assertEqual(v_stale["per_station"]["32"]["reason"], "stale_observations")

            # 6) 未來可得（available_at_utc > as_of_utc）觀測絕不可被提前讀取
            future_avail_slot = origin + timedelta(hours=1)
            store.upsert_observations(
                [
                    {
                        "source_id": "AQX_P_432",
                        "station_id": "32",
                        "pollutant": "PM2.5",
                        "value_ug_m3": 99.0,
                        "unit": "μg/m³",
                        "quality_flag": "ok",
                        "observed_at_utc": future_avail_slot.isoformat(),
                        "published_at_utc": future_avail_slot.isoformat(),
                        "retrieved_at_utc": (future_avail_slot + timedelta(minutes=5)).isoformat(),
                        "available_at_utc": (future_avail_slot + timedelta(minutes=5)).isoformat(),
                        "averaging_window": "hourly",
                    }
                ]
            )
            st32_asof = assess_station_42_feature_readiness(store, "32", as_of_utc=as_of)
            self.assertEqual(st32_asof["latest_valid_observed_at_utc"], origin.isoformat())

    def test_forecast_service_uses_169_slot_lookback_and_discloses_missing_long_lags(self) -> None:
        """驗證 POST /api/v1/forecast 由 HourlyObservationStore 完整取滿 169 槽（含 lag_48h/lag_168h），缺長時距時明示限制。"""
        origin = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
        now_dt = origin + timedelta(minutes=15)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            sel_dir, sel_sha, mv = _build_temp_synthetic_bundle(tmp_p, station_id="32")

            with SQLiteHourlyObservationStore(":memory:") as store:
                # 情境 A：僅 8 小時新鮮資料 -> 可預測但 limitations 必須誠實揭露缺少 lag_48h 與 lag_168h
                for h_back in range(8):
                    obs = origin - timedelta(hours=h_back)
                    collect_aqx_p432_payload_once(
                        _p432_snapshot(obs, base_val=20.0 + h_back * 0.3),
                        store,
                        retrieved_at_utc=obs + timedelta(minutes=5),
                    )
                provider = LiveW1W3ToolProvider(
                    model_bundle_dir=sel_dir,
                    expected_manifest_sha256=sel_sha,
                    expected_model_version=mv,
                    allow_synthetic_model_bundle=True,
                    hourly_store=store,
                )
                svc = AirGuardAPIService(
                    default_mode="live",
                    live_provider=provider,
                    model_bundle_dir=sel_dir,
                    expected_manifest_sha256=sel_sha,
                    expected_model_version=mv,
                    allow_synthetic_model_bundle=True,
                    hourly_store=store,
                    now_fn=lambda: now_dt,
                )
                client = TestClient(create_app(service=svc))
                r_short = client.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r_short.status_code, 200, msg=r_short.text)
                b_short = r_short.json()
                self.assertEqual(len(b_short["forecasts"]), 3)
                joined_lim = " ".join(b_short["limitations"])
                self.assertIn("lag_48h", joined_lim)
                self.assertIn("lag_168h", joined_lim)

                # 情境 B：補齊 lag_48h 與 lag_168h -> LiveW1W3ToolProvider 須取滿 169 槽，不再報缺長時距
                store.upsert_observations(
                    [
                        {
                            "source_id": "AQX_P_13",
                            "station_id": "32",
                            "pollutant": "PM2.5",
                            "value_ug_m3": 24.0,
                            "unit": "μg/m³",
                            "quality_flag": "ok",
                            "observed_at_utc": (origin - timedelta(hours=h_back)).isoformat(),
                            "published_at_utc": (origin - timedelta(hours=h_back)).isoformat(),
                            "retrieved_at_utc": (origin - timedelta(hours=h_back - 1)).isoformat(),
                            "available_at_utc": (origin - timedelta(hours=h_back - 1)).isoformat(),
                            "averaging_window": "hourly",
                        }
                        for h_back in (12, 24, 48, 168)
                    ]
                )
                hist_169 = provider.fetch_pm25_history(station_id="32", hours=168, as_of_utc=now_dt)
                obs_times = {r["observed_at_utc"] for r in hist_169["observations"]}
                self.assertIn((origin - timedelta(hours=168)).isoformat(), obs_times)
                self.assertIn((origin - timedelta(hours=48)).isoformat(), obs_times)
                self.assertIn(origin.isoformat(), obs_times)

                r_full = client.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r_full.status_code, 200, msg=r_full.text)
                b_full = r_full.json()
                self.assertNotIn("lag_168h", " ".join(b_full["limitations"]))
                self.assertNotIn("lag_48h", " ".join(b_full["limitations"]))

    def test_cli_verify_42_features_exit_codes_warmup_ready_and_stale(self) -> None:
        origin = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
        as_of_iso = (origin + timedelta(minutes=20)).isoformat()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "g3_cli.sqlite3"
            with SQLiteHourlyObservationStore(db_path) as store:
                for h_back in (1, 0):
                    obs = origin - timedelta(hours=h_back)
                    collect_aqx_p432_payload_once(
                        _p432_snapshot(obs), store, retrieved_at_utc=obs + timedelta(minutes=10)
                    )

            # Warmup -> exit 2（未帶 --allow-warmup-exit-zero），帶 flag 回 0 但仍明示 blocked_warmup
            p_w2 = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "w6c2b_hourly_collector.py"),
                    "--mode",
                    "verify-42-features",
                    "--sqlite-path",
                    str(db_path),
                    "--as-of-utc",
                    as_of_iso,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_w2.returncode, 2, msg=p_w2.stderr)
            self.assertEqual(json.loads(p_w2.stdout)["overall_status"], "blocked_warmup")

            p_w0 = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "w6c2b_hourly_collector.py"),
                    "--mode",
                    "verify-42-features",
                    "--sqlite-path",
                    str(db_path),
                    "--as-of-utc",
                    as_of_iso,
                    "--allow-warmup-exit-zero",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_w0.returncode, 0, msg=p_w0.stderr)
            self.assertFalse(json.loads(p_w0.stdout)["all_stations_42_features_ready"])

            # 補滿 6 小時 -> exit 0
            with SQLiteHourlyObservationStore(db_path) as store:
                for h_back in (5, 4, 3, 2):
                    obs = origin - timedelta(hours=h_back)
                    collect_aqx_p432_payload_once(
                        _p432_snapshot(obs), store, retrieved_at_utc=obs + timedelta(minutes=10)
                    )
            p_ok = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "w6c2b_hourly_collector.py"),
                    "--mode",
                    "verify-42-features",
                    "--sqlite-path",
                    str(db_path),
                    "--as-of-utc",
                    as_of_iso,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr)
            out_ok = json.loads(p_ok.stdout)
            self.assertEqual(out_ok["overall_status"], "ready_with_missing_long_lags")
            self.assertTrue(out_ok["all_stations_42_features_ready"])

            # 過期時間 -> 即使帶 --allow-warmup-exit-zero 仍必回 exit 1
            p_stale = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "w6c2b_hourly_collector.py"),
                    "--mode",
                    "verify-42-features",
                    "--sqlite-path",
                    str(db_path),
                    "--as-of-utc",
                    "2026-12-10T17:00:00+00:00",
                    "--allow-warmup-exit-zero",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_stale.returncode, 1, msg=p_stale.stderr)
            self.assertEqual(json.loads(p_stale.stdout)["overall_status"], "failed")

    def test_g3_runbook_disabled_template_and_zero_active_schedules_in_workflows(self) -> None:
        runbook = REPO_ROOT / "docs" / "w6-realml-g3-postgres-collector-runbook.md"
        self.assertTrue(runbook.is_file())
        rb_text = runbook.read_text(encoding="utf-8")
        for tok in (
            "Neon Free",
            "100 CU-hours",
            "airguard_migrator",
            "airguard_collector",
            "airguard_api_reader",
            "Direct TLS",
            "Pooled TLS",
            "w3.features.v1",
            "blocked_warmup",
            "verify-42-features",
            "cloud_postgres=not_configured",
            "hourly_collector_schedule=disabled",
            "ml_live_verified=not_run",
            "w3_test_split=sealed_not_evaluated",
        ):
            self.assertIn(tok, rb_text)
        # 嚴禁任何真實 Neon 連線密碼或真實 DSN 出現在公開文件
        self.assertNotIn("npg_", rb_text)

        # 停用範本必須包含 verify-42-features 且 schedule 維持註解停用
        tmpl = (REPO_ROOT / "docs" / "templates" / "w6c2b2-hourly-collector.workflow.yml.example").read_text(
            encoding="utf-8"
        )
        self.assertIn("--mode verify-42-features", tmpl)
        for line in tmpl.splitlines():
            s = line.strip()
            if not s.startswith("#"):
                self.assertNotRegex(s, r"^schedule\s*:")

        # 正式 .github/workflows/ 下不可有任何未授權啟用中的 schedule:
        wf_dir = REPO_ROOT / ".github" / "workflows"
        for wf_file in wf_dir.glob("*.yml"):
            for line in wf_file.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if not s.startswith("#"):
                    self.assertNotRegex(s, r"^schedule\s*:", msg=f"Active schedule found in {wf_file.name}")


if __name__ == "__main__":
    unittest.main()
