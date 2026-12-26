"""W6-RealML-G3（Issue #50）｜Neon Free PostgreSQL、每小時 AQX_P_432 Collector 與 42 維因果特徵就緒測試。

誠實聲明：
- 本檔案全數為離線確定性契約與整合測試（使用 SQLite／模擬連線與合成模型），
  **絕不**建立真實 Neon 雲端資料庫、**絕不**啟用每小時排程，亦**絕不**代表 G3 雲端環境或 G4 Live ML 已完成驗收。
"""
from __future__ import annotations

import json
import os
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
    compute_observation_prune_cutoff_utc,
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

    def test_g3_runbook_disabled_template_and_bounded_hourly_schedule_policy(self) -> None:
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
            "51778009920",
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

        # 正式 .github/workflows/ 下，除經授權之 w6-realml-g3-hourly-collector-cron.yml（固定 :27 UTC）外，不可有任何 schedule:
        wf_dir = REPO_ROOT / ".github" / "workflows"
        for wf_file in wf_dir.glob("*.yml"):
            if wf_file.name == "w6-realml-g3-hourly-collector-cron.yml":
                continue
            for line in wf_file.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if not s.startswith("#"):
                    self.assertNotRegex(s, r"^schedule\s*:", msg=f"Unexpected active schedule in {wf_file.name}")

    def test_off_hour_1220_and_1259_retention_preserves_lag_168h_and_prunes_lag_169h_for_p432_and_p13(self) -> None:
        """PR #51 Round 1 P1 回歸：12:20 UTC 與 12:59 UTC 非整點執行 168h 清理必保留 lag_168h、刪除 lag_169h，維持 ready_full_lags 與 as_of 因果邊界。"""
        origin = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        ret_1220 = datetime(2026, 12, 10, 12, 20, tzinfo=UTC)
        ret_1259 = datetime(2026, 12, 10, 12, 59, 59, tzinfo=UTC)
        expected_cutoff = origin - timedelta(hours=168)  # 2026-12-03T12:00:00+00:00

        self.assertEqual(compute_observation_prune_cutoff_utc(ret_1220, 168), expected_cutoff)
        self.assertEqual(compute_observation_prune_cutoff_utc(ret_1259, 168), expected_cutoff)

        with SQLiteHourlyObservationStore(":memory:") as store:
            # 佈置 6 站最近 7h（不含 origin 本身，留待 12:20 收集）＋ lag_12/24/48/168h ＋ 應被清理之 lag_169h/lag_170h
            seed_rows: list[dict[str, Any]] = []
            for sid in TAICHUNG_6_STATION_IDS:
                for h_back in (1, 2, 3, 4, 5, 6, 7, 12, 24, 48, 168, 169, 170):
                    obs = origin - timedelta(hours=h_back)
                    seed_rows.append(
                        {
                            "source_id": "AQX_P_13",
                            "station_id": sid,
                            "pollutant": "PM2.5",
                            "value_ug_m3": 21.5,
                            "unit": "μg/m³",
                            "quality_flag": "ok",
                            "observed_at_utc": obs.isoformat(),
                            "published_at_utc": obs.isoformat(),
                            "retrieved_at_utc": (obs + timedelta(hours=1)).isoformat(),
                            "available_at_utc": (obs + timedelta(hours=1)).isoformat(),
                            "averaging_window": "hourly",
                        }
                    )
            store.upsert_observations(seed_rows)

            # 1) 於 12:20 UTC 執行 AQX_P_432 收集 + 168h 觀測清理 + 30d 稽核清理
            res_1220 = collect_aqx_p432_payload_once(
                _p432_snapshot(origin, base_val=23.0),
                store,
                retrieved_at_utc=ret_1220,
                prune_retention_hours=168,
                prune_audit_retention_days=30,
            )
            self.assertEqual(res_1220["observation_prune_cutoff_utc"], expected_cutoff.isoformat())
            self.assertEqual(res_1220["pruned_rows"], 12)  # 6 站 × (lag_169h + lag_170h) = 12 列遭精確清理
            self.assertEqual(res_1220["pruned_audit_rows"], 0)

            # 驗證 lag_168h 存活、lag_169h 已清除，且六站穩定維持 ready_full_lags
            for sid in TAICHUNG_6_STATION_IDS:
                stored = store.query_observations(
                    sid,
                    start_at_utc=origin - timedelta(hours=200),
                    end_at_utc=origin,
                )
                stored_ts = {r["observed_at_utc"] for r in stored}
                self.assertIn((origin - timedelta(hours=168)).isoformat(), stored_ts)
                self.assertNotIn((origin - timedelta(hours=169)).isoformat(), stored_ts)
                self.assertNotIn((origin - timedelta(hours=170)).isoformat(), stored_ts)

            v_1220 = assess_six_station_42_feature_readiness(store, as_of_utc=ret_1220)
            self.assertEqual(v_1220["overall_status"], "ready_full_lags")
            self.assertTrue(v_1220["all_stations_full_169h_lags_ready"])
            self.assertEqual(v_1220["per_station"]["32"]["lags_present"], [0, 1, 3, 6, 12, 24, 48, 168])
            self.assertFalse(v_1220["forward_fill_used"])
            self.assertFalse(v_1220["missing_filled_with_zero"])

            # 2) 再插入 6 站 lag_169h 舊資料與一筆晚於 12:20（12:25 才可得）之資料，驗證 12:59 UTC P13 回補清理與 as_of 因果邊界
            late_avail_obs = origin - timedelta(hours=24)
            store.upsert_observations(
                [
                    {
                        "source_id": "AQX_P_13",
                        "station_id": sid,
                        "pollutant": "PM2.5",
                        "value_ug_m3": 19.0,
                        "unit": "μg/m³",
                        "quality_flag": "ok",
                        "observed_at_utc": (origin - timedelta(hours=169)).isoformat(),
                        "published_at_utc": (origin - timedelta(hours=169)).isoformat(),
                        "retrieved_at_utc": (origin - timedelta(hours=168)).isoformat(),
                        "available_at_utc": (origin - timedelta(hours=168)).isoformat(),
                        "averaging_window": "hourly",
                    }
                    for sid in TAICHUNG_6_STATION_IDS
                ]
            )
            p13_payload = {
                "records": [
                    {
                        "SiteId": "32",
                        "SiteName": "西屯",
                        "ItemEngName": "PM2.5",
                        "ItemUnit": "μg/m3",
                        "MonitorDate": "2026-12-09",
                        "MonitorValue00": "25.0",
                    }
                ]
            }
            res_1259 = backfill_aqx_p13_payload_once(
                p13_payload,
                store,
                retrieved_at_utc=ret_1259,
                prune_retention_hours=168,
                prune_audit_retention_days=30,
            )
            self.assertEqual(res_1259["observation_prune_cutoff_utc"], expected_cutoff.isoformat())
            self.assertEqual(res_1259["pruned_rows"], 6)  # 僅刪除新補入之 6 站 lag_169h，lag_168h 全數留存

            v_1259 = assess_six_station_42_feature_readiness(store, as_of_utc=ret_1259)
            self.assertEqual(v_1259["overall_status"], "ready_full_lags")
            self.assertTrue(v_1259["all_stations_full_169h_lags_ready"])

            # 因果邊界回放：12:59 回補寫入的資料 available_at_utc=12:59:59Z，回放於 12:20Z 不可見
            rows_at_1220 = store.query_observations(
                "32",
                start_at_utc=datetime(2026, 12, 8, 0, 0, tzinfo=UTC),
                end_at_utc=late_avail_obs,
                as_of_utc=ret_1220,
            )
            self.assertTrue(all(r["available_at_utc"] <= ret_1220.isoformat() for r in rows_at_1220))

            # 3) 真正缺測（單站缺少 lag_168h）-> 必降為 ready_with_missing_long_lags，不補 0 不 forward-fill
            store._conn.execute(
                "DELETE FROM hourly_pm25_observations WHERE station_id = ? AND observed_at_utc = ?",
                ("30", (origin - timedelta(hours=168)).isoformat()),
            )
            store._conn.commit()
            v_gap = assess_six_station_42_feature_readiness(store, as_of_utc=ret_1259)
            self.assertEqual(v_gap["overall_status"], "ready_with_missing_long_lags")
            self.assertFalse(v_gap["all_stations_full_169h_lags_ready"])
            self.assertEqual(v_gap["per_station"]["30"]["long_lags_missing"], [168])
            self.assertFalse(v_gap["per_station"]["30"]["forward_fill_used"])
            self.assertFalse(v_gap["per_station"]["30"]["missing_filled_with_zero"])

    def test_cli_verify_42_features_sanitizes_db_error_output_never_leaks_dsn_or_host(self) -> None:
        """PR #51 Round 1 P2 回歸：verify-42-features 發生資料庫錯誤時 stderr 僅含錯誤類別與安全代碼，絕不洩露密碼／主機／DSN。"""
        secret_pw = "NeonCliSecretPw_334455"
        secret_host = "ep-private-secret-9988.us-east-1.aws.neon.tech"
        bad_dsn = f"postgresql://airguard_collector:{secret_pw}@{secret_host}:5432/airguard?sslmode=disable"
        env = dict(os.environ)
        env["TEST_G3_BAD_PG_DSN"] = bad_dsn
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "w6c2b_hourly_collector.py"),
                "--mode",
                "verify-42-features",
                "--postgres-dsn-env",
                "TEST_G3_BAD_PG_DSN",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 1)
        combined = proc.stdout + "\n" + proc.stderr
        self.assertIn("ERROR: HourlyStoreUnavailableError:hourly_store_insecure_tls_rejected", proc.stderr)
        self.assertNotIn(secret_pw, combined)
        self.assertNotIn(secret_host, combined)
        self.assertNotIn("airguard_collector", combined)

        # 白名單收斂：未列於固定白名單的任意自訂 reason 字串必正規化為 hourly_store_unavailable
        from airguard.hourly_store import HourlyStoreUnavailableError
        from scripts.w6c2b_hourly_collector import _format_safe_cli_error

        leaky_exc = HourlyStoreUnavailableError("raw_untrusted_host_or_pw_fragment")
        safe_line = _format_safe_cli_error(leaky_exc)
        self.assertEqual(safe_line, "ERROR: HourlyStoreUnavailableError:hourly_store_unavailable")
        self.assertNotIn("raw_untrusted", safe_line)

    def test_hourly_g3_collector_workflow_security_and_exact_27_utc_cron_contract(self) -> None:
        """G3 Phase 2：正式 `.github/workflows/w6-realml-g3-hourly-collector-cron.yml` 僅允許精確單一離峰 `27 * * * *` 排程＋手動觸發、零輸入注入與強制 Direct TLS。"""
        wf_path = REPO_ROOT / ".github" / "workflows" / "w6-realml-g3-hourly-collector-cron.yml"
        self.assertTrue(wf_path.is_file(), "缺少 G3 逐時收集工作流")
        self.assertFalse((REPO_ROOT / ".github" / "workflows" / "w6-realml-g3-hourly-collector.yml").exists(), "舊檔應已更名以避免雙排程")
        wf_text = wf_path.read_text(encoding="utf-8")

        # 1) 觸發器嚴格限制：僅允許 workflow_dispatch 與單一每小時 :27 UTC 離峰 schedule（禁止加倍 Cron 與 push/pull_request/workflow_run）
        self.assertIn("workflow_dispatch:", wf_text)
        self.assertIn("schedule:", wf_text)
        cron_lines = [
            line.strip()
            for line in wf_text.splitlines()
            if line.strip().startswith("- cron:")
        ]
        self.assertEqual(cron_lines, ['- cron: "27 * * * *"'])
        for line in wf_text.splitlines():
            s = line.strip()
            if not s.startswith("#"):
                for forbidden_trig in ("push:", "pull_request:", "pull_request_target:", "workflow_run:"):
                    self.assertFalse(
                        s.startswith(forbidden_trig),
                        msg=f"G3 收集工作流禁止出現觸發器 {forbidden_trig}: {s}",
                    )

        # 2) 最小權限、安全 checkout、禁自動遷移、有界留存與 42 維驗證
        for required_tok in (
            "permissions:\n  contents: read",
            "persist-credentials: false",
            'AIRGUARD_POSTGRES_AUTO_MIGRATE: "false"',
            "--mode collect-once",
            "--live",
            "--stations 28,29,30,31,32,88",
            "--max-snapshot-age-hours 2.0",
            "--prune-retention-hours 168",
            "--prune-audit-retention-days 30",
            "--mode verify-readiness",
            "--mode verify-42-features",
            "if: (success() || failure()) && steps.collect.outcome == 'success'",
            "is_neon_pooler",
            "if-no-files-found: ignore",
            "secrets.MOENV_API_KEY",
            "secrets.AIRGUARD_COLLECTOR_DATABASE_URL",
        ):
            self.assertIn(required_tok, wf_text)

        # 3) 避免 shell 直接插值 inputs（必須透過 env 變數傳遞），且嚴禁任何真實金鑰或 Neon 密碼
        self.assertNotIn('"${{ inputs.', wf_text)
        self.assertNotIn("npg_", wf_text)
        self.assertNotIn("postgresql://", wf_text)

    def test_evaluate_collector_readiness_handles_moenv_12_record_multi_hour_window_and_rejects_partial(self) -> None:
        """G3 實測回歸（Run 51814708443）：MOENV AQX_P_432 回傳 2 小時 12 筆（6 新插入 + 6 冪等去重、零衝突且 6/6 站皆新鮮）應判 ingestion_status=passed；若缺站或有衝突仍必降級為 degraded。"""
        from airguard.hourly_collector import evaluate_collector_readiness

        sli_all_fresh = {
            sid: {
                "valid_count": 3,
                "freshness_lag_hours": 0.496,
                "origin_observation_age_hours": 0,
                "wall_clock_fresh": True,
                "origin_slot_fresh": True,
                "eligible_for_w3_ml": False,
            }
            for sid in ("28", "29", "30", "31", "32", "88")
        }
        report_12_ok = {
            "accepted_for_upsert": 12,
            "rejected_pre_store_count": 0,
            "upsert": {"total_input": 12, "inserted": 6, "deduplicated": 6, "conflicting_redeliveries": 0, "rejected": 0},
            "per_station_freshness_sli": sli_all_fresh,
        }
        verdict_ok = evaluate_collector_readiness(report_12_ok)
        self.assertEqual(verdict_ok["ingestion_status"], "passed")
        self.assertTrue(verdict_ok["ingestion_success"])
        self.assertEqual(verdict_ok["ml_readiness_status"], "blocked_warmup")
        self.assertFalse(verdict_ok["ml_history_ready"])

        # 負向 1：即使有 12 筆，若缺少任一測站仍必判 degraded（絕不放鬆六站檢查）
        sli_missing_88 = {k: v for k, v in sli_all_fresh.items() if k != "88"}
        verdict_missing = evaluate_collector_readiness({**report_12_ok, "per_station_freshness_sli": sli_missing_88})
        self.assertEqual(verdict_missing["ingestion_status"], "degraded")
        self.assertFalse(verdict_missing["ingestion_success"])

        # 負向 2：若有異值衝突仍必判 degraded
        verdict_conflict = evaluate_collector_readiness(
            {
                **report_12_ok,
                "upsert": {"total_input": 12, "inserted": 5, "deduplicated": 6, "conflicting_redeliveries": 1, "rejected": 0},
            }
        )
        self.assertEqual(verdict_conflict["ingestion_status"], "degraded")
        self.assertFalse(verdict_conflict["ingestion_success"])

    def test_official_p488_backfill_contract_fusion_retention_and_cli_live_mock(self) -> None:
        """G3 官方 AQX_P_488 逐時回補：僅取當小時 pm2.5、嚴禁移動平均/AQI/未來時間、守 168h 留存、與 AQX_P_432 融合達六站 42-feature ready。"""
        from airguard.hourly_collector import (
            TAICHUNG_6_STATION_IDS,
            assess_six_station_42_feature_readiness,
            backfill_aqx_p488_live_once,
            backfill_aqx_p488_payload_once,
            collect_aqx_p432_payload_once,
        )
        from airguard.live_history import historical_aqi_record_to_hourly_pm25_observation
        from scripts import w6c2b_hourly_collector as collector_cli

        ret_dt = datetime(2026, 12, 25, 17, 45, 0, tzinfo=UTC)

        # 1) 單元契約：絕不混用 pm25_moving_avg_ug_m3 / official_aqi；缺值保 None；拒錯 source / 非整點 / 未來時間
        missing_pm25_rec = {
            "source_id": "AQX_P_488",
            "station_id": "32",
            "station_name": "西屯",
            "official_aqi": 72,
            "observed_pm25_ug_m3": None,
            "pm25_status": "missing",
            "pm25_moving_avg_ug_m3": 24.5,
            "pm25_moving_avg_status": "ok",
            "observed_at_utc": "2026-12-25T15:00:00+00:00",
            "retrieved_at_utc": ret_dt.isoformat(),
        }
        obs_miss = historical_aqi_record_to_hourly_pm25_observation(missing_pm25_rec, retrieved_at_utc=ret_dt)
        self.assertEqual(obs_miss["source_id"], "AQX_P_488")
        self.assertIsNone(obs_miss["value_ug_m3"])
        self.assertEqual(obs_miss["quality_flag"], "missing")
        self.assertIsNone(obs_miss["published_at_utc"])
        self.assertEqual(obs_miss["available_at_utc"], ret_dt.isoformat())

        with self.assertRaises(ValueError):
            historical_aqi_record_to_hourly_pm25_observation({**missing_pm25_rec, "source_id": "AQX_P_432"}, retrieved_at_utc=ret_dt)
        with self.assertRaises(ValueError):
            historical_aqi_record_to_hourly_pm25_observation({**missing_pm25_rec, "observed_at_utc": "2026-12-25T15:30:00+00:00"}, retrieved_at_utc=ret_dt)
        with self.assertRaises(ValueError):
            historical_aqi_record_to_hourly_pm25_observation({**missing_pm25_rec, "observed_at_utc": "2026-12-25T18:00:00+00:00"}, retrieved_at_utc=ret_dt)

        # 2) 六站官方 AQX_P_488（涵蓋 lag_168h..lag_1h，含未來無效紀錄、超 168h 舊紀錄、非目標測站與單槽缺值）
        #    搭配最新 AQX_P_432（lag_0h）融合 -> 六站達 ready_with_missing_long_lags / ready_full_lags 且零 forward-fill / 零補 0
        def _fmt_tst(utc_dt: datetime) -> str:
            return (utc_dt + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")

        origin_dt = datetime(2026, 12, 25, 17, 0, 0, tzinfo=UTC)
        p488_by_station: dict[str, list[dict[str, Any]]] = {}
        for s_idx, sid in enumerate(TAICHUNG_6_STATION_IDS):
            recs: list[dict[str, Any]] = []
            # 納入 lag_1..lag_10（連續 10h）+ lag_48 + lag_168 + lag_169（應被 retention 跳過）+ lag_-1（未來，應拒收）
            for lag_h in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 48, 168, 169):
                t_utc = origin_dt - timedelta(hours=lag_h)
                pm25_str = "-" if (sid == "32" and lag_h == 5) else str(round(12.0 + s_idx + 0.2 * (lag_h % 12), 1))
                recs.append(
                    {
                        "siteid": sid,
                        "sitename": f"站{sid}",
                        "county": "臺中市",
                        "aqi": "45",
                        "pm2.5": pm25_str,
                        "pm2.5_avg": "99.9",  # 故意設不同移動平均，驗證絕不被誤用
                        "datacreationdate": _fmt_tst(t_utc),
                    }
                )
            # 未來時間戳 + 非臺中測站
            recs.append(
                {
                    "siteid": sid,
                    "sitename": f"站{sid}",
                    "county": "臺中市",
                    "aqi": "50",
                    "pm2.5": "33",
                    "pm2.5_avg": "30",
                    "datacreationdate": _fmt_tst(origin_dt + timedelta(hours=1)),
                }
            )
            recs.append(
                {
                    "siteid": "999",
                    "sitename": "他縣市",
                    "county": "臺北市",
                    "aqi": "40",
                    "pm2.5": "15",
                    "pm2.5_avg": "15",
                    "datacreationdate": _fmt_tst(origin_dt - timedelta(hours=1)),
                }
            )
            p488_by_station[sid] = recs

        class _StubP488Client:
            def __init__(self) -> None:
                self.calls: list[tuple[str, int, str | None]] = []
                self.last_response_completed_at_utc = ret_dt

            def fetch(self, dataset: str, *, limit: int = 1000, offset: int = 0, filters: str | None = None, timeout: float | None = None) -> dict[str, Any]:
                self.calls.append((dataset, limit, filters))
                sid = str(filters or "").split(",")[-1]
                return {"records": list(p488_by_station[sid])}

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "g3_p488_fusion.sqlite3"
            store = SQLiteHourlyObservationStore(db_path)
            stub_client = _StubP488Client()

            rep_p488 = backfill_aqx_p488_live_once(
                store,
                client=stub_client,
                prune_retention_hours=168,
                prune_audit_retention_days=30,
                now_fn=lambda: ret_dt,
            )
            self.assertEqual(rep_p488["source_id"], "AQX_P_488")
            self.assertTrue(rep_p488["is_live_api"])
            self.assertEqual(len(stub_client.calls), 6)
            self.assertEqual(rep_p488["ignored_other_stations"], 6)
            self.assertEqual(rep_p488["skipped_older_than_retention"], 6)
            self.assertEqual(rep_p488["rejected_pre_store_count"], 6)
            self.assertEqual(rep_p488["accepted_for_upsert"], 6 * 12)  # 12 slots in [origin-168h, origin-1h]
            self.assertEqual(rep_p488["upsert"]["inserted"], 6 * 12)
            self.assertEqual(rep_p488["upsert"]["conflicting_redeliveries"], 0)
            self.assertEqual(rep_p488["observation_prune_cutoff_utc"], "2026-12-18T17:00:00+00:00")

            # 二次冪等回補：零新增、全去重
            rep_p488_dup = backfill_aqx_p488_live_once(
                store,
                client=stub_client,
                prune_retention_hours=168,
                prune_audit_retention_days=30,
                now_fn=lambda: ret_dt,
            )
            self.assertEqual(rep_p488_dup["upsert"]["inserted"], 0)
            self.assertEqual(rep_p488_dup["upsert"]["deduplicated"], 6 * 12)

            # 疊加官方最新 AQX_P_432（lag_0h）
            p432_payload = {
                "records": [
                    {
                        "siteid": sid,
                        "sitename": f"站{sid}",
                        "county": "臺中市",
                        "aqi": "42",
                        "pm2.5": str(14.0 + i),
                        "pm2.5_avg": "88.8",
                        "publishtime": _fmt_tst(origin_dt),
                    }
                    for i, sid in enumerate(TAICHUNG_6_STATION_IDS)
                ]
            }
            rep_p432 = collect_aqx_p432_payload_once(
                p432_payload,
                store,
                retrieved_at_utc=ret_dt,
                prune_retention_hours=168,
                prune_audit_retention_days=30,
            )
            self.assertTrue(rep_p432["all_stations_ml_eligible"])

            # 驗證六站 42 維特徵就緒：全數 ready_full_lags，站 32 lag_5 缺值維持 NaN（絕不被 pm2.5_avg=99.9 污染）
            f42 = assess_six_station_42_feature_readiness(store, as_of_utc=ret_dt)
            self.assertTrue(f42["all_stations_42_features_ready"])
            self.assertTrue(f42["all_stations_full_169h_lags_ready"])
            self.assertEqual(f42["overall_status"], "ready_full_lags")
            self.assertFalse(f42["forward_fill_used"])
            self.assertFalse(f42["missing_filled_with_zero"])
            for sid in TAICHUNG_6_STATION_IDS:
                st = f42["per_station"][sid]
                self.assertEqual(st["feature_readiness_status"], "ready_full_lags")
                self.assertIn("AQX_P_488", st["sources_used"])
                self.assertIn("AQX_P_432", st["sources_used"])
            fused_32 = store.get_fused_history("32", origin_at_utc=origin_dt, as_of_utc=ret_dt, hours=24)
            lag5_row = [r for r in fused_32["observations"] if r["observed_at_utc"] == (origin_dt - timedelta(hours=5)).isoformat()][0]
            self.assertEqual(lag5_row["quality_flag"], "missing")
            self.assertIsNone(lag5_row["value_ug_m3"])
            self.assertTrue(all(r["value_ug_m3"] != 99.9 for r in fused_32["observations"]))

            # CLI 離線 --mode backfill-p488 驗證
            fixture_path = Path(td) / "p488_fixture.json"
            fixture_path.write_text(json.dumps({"records": p488_by_station["32"]}, ensure_ascii=False), encoding="utf-8")
            out_json = Path(td) / "p488_out.json"
            rc = collector_cli.main(
                [
                    "--mode",
                    "backfill-p488",
                    "--input-json",
                    str(fixture_path),
                    "--sqlite-path",
                    str(db_path),
                    "--retrieved-at-utc",
                    ret_dt.isoformat(),
                    "--prune-retention-hours",
                    "168",
                    "--json-out",
                    str(out_json),
                ]
            )
            self.assertEqual(rc, 0)
            cli_rep = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(cli_rep["source_id"], "AQX_P_488")
            self.assertEqual(cli_rep["upsert"]["inserted"], 0)
            store.close()

        # Workflow 安全契約：backfill_p488_live 預設 false、僅限 workflow_dispatch、不改變單一 cron
        wf_text = (REPO_ROOT / ".github" / "workflows" / "w6-realml-g3-hourly-collector-cron.yml").read_text(encoding="utf-8")
        self.assertIn("backfill_p488_live:", wf_text)
        self.assertIn("if: github.event_name == 'workflow_dispatch' && inputs.backfill_p488_live == true", wf_text)
        self.assertIn("--mode backfill-p488", wf_text)
        self.assertNotIn('"${{ inputs.', wf_text)

    def test_g3_workflow_trigger_source_audit_and_cloudflare_cron_template_contract(self) -> None:
        """PR #66 R1 P1 契約：驗證非可信 trigger_source 標註、單一 :27 UTC 原生排程、錯峰 :35 UTC Cloudflare 範本、無 deterministic SLA 誇大與四向交叉驗收文件。"""
        wf_path = REPO_ROOT / ".github" / "workflows" / "w6-realml-g3-hourly-collector-cron.yml"
        wf_text = wf_path.read_text(encoding="utf-8")
        cron_lines = [ln.strip() for ln in wf_text.splitlines() if ln.strip().startswith("- cron:")]
        self.assertEqual(cron_lines, ['- cron: "27 * * * *"'])
        self.assertIn("group: airguard-w6-realml-g3-hourly-collector", wf_text)
        self.assertIn("trigger_source:", wf_text)
        self.assertIn("非可信", wf_text)
        self.assertIn('- "manual"', wf_text)
        self.assertIn('- "external_cron"', wf_text)
        self.assertIn("GITHUB_SCHEDULE_CRON: ${{ github.event.schedule }}", wf_text)
        self.assertIn("TRIGGER_SOURCE_INPUT: ${{ inputs.trigger_source }}", wf_text)
        self.assertIn("GITHUB_RUN_ID_VAL: ${{ github.run_id }}", wf_text)
        self.assertIn("GITHUB_ACTOR_VAL: ${{ github.actor }}", wf_text)
        self.assertIn("trigger_source_verified", wf_text)
        self.assertIn("untrusted_self_asserted_input_requires_external_log_and_neon_cross_check", wf_text)
        self.assertNotIn('"${{ inputs.', wf_text)
        self.assertFalse((REPO_ROOT / ".github" / "workflows" / "w6-realml-g3-hourly-collector.yml").exists())

        tpl_path = REPO_ROOT / "docs" / "templates" / "w6-realml-g3-cloudflare-cron-worker.js.example"
        self.assertTrue(tpl_path.is_file())
        tpl_text = tpl_path.read_text(encoding="utf-8")
        self.assertIn('const APPROVED_OWNER = "sam052003";', tpl_text)
        self.assertIn('const APPROVED_REPO = "AirGuard-AI";', tpl_text)
        self.assertIn('const APPROVED_WORKFLOW_FILE = "w6-realml-g3-hourly-collector-cron.yml";', tpl_text)
        self.assertIn('const APPROVED_REF = "main";', tpl_text)
        self.assertIn('const RECOMMENDED_CRON = "35 * * * *";', tpl_text)
        self.assertIn('crons = ["35 * * * *"]', tpl_text)
        self.assertNotIn('crons = ["27 * * * *"]', tpl_text)
        self.assertIn('trigger_source: "external_cron"', tpl_text)
        self.assertIn("非可信", tpl_text)
        self.assertIn("不提供絕對即時執行保證", tpl_text)
        self.assertIn("GITHUB_WORKFLOW_DISPATCH_TOKEN", tpl_text)
        self.assertIn("FAIL_CLOSED: missing_GITHUB_WORKFLOW_DISPATCH_TOKEN", tpl_text)
        self.assertIn("resp.status !== 204", tpl_text)
        self.assertNotIn("github_pat_", tpl_text)
        self.assertNotIn("ghp_", tpl_text)

        # 驗證 G3 Runbook 與 G4 Release Plan 皆納入四向交叉核對、:35 UTC 錯峰、非可信欄位與不誇大 deterministic SLA
        for doc_rel in (
            "docs/w6-realml-g3-postgres-collector-runbook.md",
            "docs/w6-realml-g4-release-plan.md",
        ):
            doc_text = (REPO_ROOT / doc_rel).read_text(encoding="utf-8")
            self.assertIn("非可信", doc_text, msg=doc_rel)
            self.assertIn(":35 UTC", doc_text, msg=doc_rel)
            self.assertIn("Scheduled Event", doc_text, msg=doc_rel)
            self.assertIn("連續至少 3", doc_text, msg=doc_rel)
            self.assertIn("deterministic SLA", doc_text, msg=doc_rel)
            self.assertNotIn("外部確定性排程器", doc_text, msg=doc_rel)

    def test_deployable_cloudflare_worker_package_and_4way_schedule_crosscheck(self) -> None:
        """G3 Cloudflare Workers Free 可部署套件安全契約與四向交叉驗收工具（正／負例）。"""
        from scripts.w6_realml_g3_schedule_crosscheck import evaluate_external_schedule_crosscheck

        cf_dir = REPO_ROOT / "infra" / "cloudflare-g3-cron"
        wrangler_text = (cf_dir / "wrangler.toml").read_text(encoding="utf-8")
        worker_text = (cf_dir / "src" / "worker.js").read_text(encoding="utf-8")
        readme_text = (cf_dir / "README.md").read_text(encoding="utf-8")

        # 1) wrangler.toml 安全與錯峰 :35 UTC 契約
        self.assertIn('name = "airguard-g3-hourly-cron-trigger"', wrangler_text)
        self.assertIn('main = "src/worker.js"', wrangler_text)
        self.assertIn("workers_dev = false", wrangler_text)
        self.assertIn("preview_urls = false", wrangler_text)
        self.assertIn("enabled = true", wrangler_text)
        self.assertIn('crons = ["35 * * * *"]', wrangler_text)
        self.assertNotIn('27 * * * *', wrangler_text.split("[triggers]")[1])
        self.assertNotIn("account_id", wrangler_text)
        self.assertNotIn("github_pat_", wrangler_text)

        # 2) worker.js 與 README 契約
        self.assertIn('export const APPROVED_OWNER = "sam052003";', worker_text)
        self.assertIn('export const APPROVED_REPO = "AirGuard-AI";', worker_text)
        self.assertIn('export const APPROVED_WORKFLOW_FILE = "w6-realml-g3-hourly-collector-cron.yml";', worker_text)
        self.assertIn('export const RECOMMENDED_CRON = "35 * * * *";', worker_text)
        self.assertIn("status: 405", worker_text)
        self.assertIn("trigger_source_verified: false", worker_text)
        self.assertNotIn("github_pat_", worker_text)
        self.assertIn("wrangler versions upload", readme_text)
        self.assertIn("wrangler versions secret put GITHUB_WORKFLOW_DISPATCH_TOKEN", readme_text)
        self.assertIn("wrangler versions view", readme_text)
        self.assertIn("wrangler versions deploy", readme_text)
        self.assertIn("wrangler triggers deploy --dry-run --show-diff", readme_text)
        self.assertIn("wrangler secret list", readme_text)
        self.assertIn("立即部署", readme_text)
        self.assertIn("15 分鐘", readme_text)
        self.assertIn("連續至少 3 小時", readme_text)
        self.assertIn("Actions", readme_text)
        self.assertIn("非完全 deterministic SLA", readme_text)
        self.assertIn("35 * * * *", readme_text)
        self.assertNotIn("github_pat_", readme_text)

        # 3) 四向交叉驗收工具正例與負例
        def _neon_ok(hour_utc: str, *, lag_h: float = 0.6, conflicts: int = 0, dedup: int = 0) -> dict[str, Any]:
            return {
                "ingestion_status": "passed",
                "ml_history_ready": True,
                "all_stations_42_features_ready": True,
                "forward_fill_used": False,
                "missing_filled_with_zero": False,
                "inserted": 6,
                "deduplicated": dedup,
                "conflicting_redeliveries": conflicts,
                "per_station": {
                    sid: {
                        "latest_valid_observed_at_utc": hour_utc,
                        "freshness_lag_hours": lag_h,
                        "feature_readiness_status": "ready_full_lags",
                    }
                    for sid in TAICHUNG_6_STATION_IDS
                },
            }

        cf_3h = [
            {"scheduled_time_utc": "2026-12-26T08:35:00Z", "cron": "35 * * * *", "http_status": 204},
            {"scheduled_time_utc": "2026-12-26T09:35:00Z", "cron": "35 * * * *", "http_status": 204},
            {"scheduled_time_utc": "2026-12-26T10:35:00Z", "cron": "35 * * * *", "http_status": 204},
        ]
        gh_3h = [
            {"run_id": "101", "event": "workflow_dispatch", "created_at": "2026-12-26T08:35:04Z", "actor": "sam052003", "conclusion": "success", "trigger_source_claimed": "external_cron"},
            {"run_id": "102", "event": "workflow_dispatch", "created_at": "2026-12-26T09:35:03Z", "actor": "sam052003", "conclusion": "success", "trigger_source_claimed": "external_cron"},
            {"run_id": "103", "event": "workflow_dispatch", "created_at": "2026-12-26T10:35:05Z", "actor": "sam052003", "conclusion": "success", "trigger_source_claimed": "external_cron"},
        ]
        neon_3h = {
            "101": _neon_ok("2026-12-26T08:00:00+00:00", lag_h=0.59, dedup=0),
            "102": _neon_ok("2026-12-26T09:00:00+00:00", lag_h=0.60, dedup=6),
            "103": _neon_ok("2026-12-26T10:00:00+00:00", lag_h=0.61, dedup=0),
        }

        rep_ok = evaluate_external_schedule_crosscheck(
            cloudflare_events=cf_3h,
            github_runs=gh_3h,
            neon_verdicts_by_run_id=neon_3h,
        )
        self.assertEqual(rep_ok["overall_status"], "passed")
        self.assertTrue(rep_ok["external_schedule_verified"])
        self.assertTrue(rep_ok["trigger_source_input_is_untrusted"])
        self.assertTrue(rep_ok["cloudflare_best_effort_no_deterministic_sla"])
        self.assertEqual(rep_ok["max_consecutive_verified_hours"], 3)

        # 負例 A：僅有 GitHub trigger_source=external_cron、缺少 Cloudflare Scheduled Event 紀錄 -> 必須 failed
        rep_no_cf = evaluate_external_schedule_crosscheck(
            cloudflare_events=[],
            github_runs=gh_3h,
            neon_verdicts_by_run_id=neon_3h,
        )
        self.assertEqual(rep_no_cf["overall_status"], "failed")
        self.assertFalse(rep_no_cf["external_schedule_verified"])

        # 負例 B：僅連續 2 小時（不足 3 小時）-> 必須 failed
        rep_2h = evaluate_external_schedule_crosscheck(
            cloudflare_events=cf_3h[:2],
            github_runs=gh_3h[:2],
            neon_verdicts_by_run_id=neon_3h,
        )
        self.assertEqual(rep_2h["overall_status"], "failed")
        self.assertEqual(rep_2h["max_consecutive_verified_hours"], 2)

        # 負例 C：中間斷層 1 小時（08:35, 09:35, 11:35）-> 連續數僅 2 -> 必須 failed
        cf_gap = [
            cf_3h[0],
            cf_3h[1],
            {"scheduled_time_utc": "2026-12-26T11:35:00Z", "cron": "35 * * * *", "http_status": 204},
        ]
        gh_gap = [
            gh_3h[0],
            gh_3h[1],
            {"run_id": "104", "event": "workflow_dispatch", "created_at": "2026-12-26T11:35:04Z", "actor": "sam052003", "conclusion": "success"},
        ]
        neon_gap = {**neon_3h, "104": _neon_ok("2026-12-26T11:00:00+00:00")}
        rep_gap = evaluate_external_schedule_crosscheck(
            cloudflare_events=cf_gap,
            github_runs=gh_gap,
            neon_verdicts_by_run_id=neon_gap,
        )
        self.assertEqual(rep_gap["overall_status"], "failed")
        self.assertEqual(rep_gap["max_consecutive_verified_hours"], 2)

        # 負例 D：其中 1 小時 Neon 新鮮度 > 2.0h 或有資料衝突 -> 必須 failed
        for bad_label, bad_neon in (
            ("stale_neon", {**neon_3h, "102": _neon_ok("2026-12-26T09:00:00+00:00", lag_h=2.5)}),
            ("conflict_neon", {**neon_3h, "102": _neon_ok("2026-12-26T09:00:00+00:00", conflicts=1)}),
        ):
            with self.subTest(bad_neon=bad_label):
                rep_bad = evaluate_external_schedule_crosscheck(
                    cloudflare_events=cf_3h,
                    github_runs=gh_3h,
                    neon_verdicts_by_run_id=bad_neon,
                )
                self.assertEqual(rep_bad["overall_status"], "failed", msg=bad_label)

        # 負例 E：Cloudflare 與 GitHub 觸發時間超出容許偏差（偽造對應）-> 必須 failed
        gh_skewed = [
            gh_3h[0],
            {**gh_3h[1], "created_at": "2026-12-26T09:50:00Z"},
            gh_3h[2],
        ]
        rep_skew = evaluate_external_schedule_crosscheck(
            cloudflare_events=cf_3h,
            github_runs=gh_skewed,
            neon_verdicts_by_run_id=neon_3h,
        )
        self.assertEqual(rep_skew["overall_status"], "failed")

        # 負例 F：Cloudflare HTTP 非 204 或錯 cron -> 必須 failed
        cf_bad_http = [cf_3h[0], {**cf_3h[1], "http_status": 403}, cf_3h[2]]
        rep_403 = evaluate_external_schedule_crosscheck(
            cloudflare_events=cf_bad_http,
            github_runs=gh_3h,
            neon_verdicts_by_run_id=neon_3h,
        )
        self.assertEqual(rep_403["overall_status"], "failed")


if __name__ == "__main__":
    unittest.main()
