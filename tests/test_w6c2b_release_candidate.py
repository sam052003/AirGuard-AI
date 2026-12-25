"""W6c2b1｜離線 Release Candidate 驗收測試（Postgres 安全／降級、AQX_P_432 收集器、容量探針與完整負向矩陣）。"""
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
from unittest import mock

from fastapi.testclient import TestClient

from airguard.agent.adapters import LiveW1W3ToolProvider
from airguard.api.app import create_app
from airguard.api.service import AirGuardAPIService
from airguard.baselines import load_hourly_pm25_source
from airguard.hourly_collector import (
    TAICHUNG_6_STATION_IDS,
    backfill_aqx_p13_payload_once,
    collect_aqx_p432_live_once,
    collect_aqx_p432_payload_once,
)
from airguard.hourly_store import (
    HourlyStoreUnavailableError,
    SQLiteHourlyObservationStore,
    redact_database_url,
)
from airguard.ml import evaluate_station_ml, export_selected_model_bundle, save_model_bundle
from airguard.moenv import UTC
from airguard.postgres_store import (
    PostgresHourlyObservationStore,
    create_hourly_store_from_env,
    validate_and_harden_postgres_dsn,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _make_p432_records(
    publish_taipei_str: str,
    *,
    pm25_by_station: dict[str, str] | None = None,
    extra_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    names = {"28": "豐原", "29": "沙鹿", "30": "大里", "31": "忠明", "32": "西屯", "88": "臺灣大道"}
    vals = pm25_by_station or {"28": "18", "29": "21", "30": "24", "31": "19", "32": "26", "88": "22"}
    recs: list[dict[str, Any]] = []
    for sid in TAICHUNG_6_STATION_IDS:
        recs.append(
            {
                "siteid": sid,
                "sitename": names[sid],
                "county": "臺中市",
                "aqi": "142",  # 刻意設為明顯異於 PM2.5 的值，驗證絕不會拿 AQI 替代 PM2.5
                "pm2.5": vals[sid],
                "pm2.5_avg": "68",  # 刻意設為明顯異於當小時 PM2.5 的移動平均值
                "publishtime": publish_taipei_str,
            }
        )
    if extra_records:
        recs.extend(extra_records)
    return {"records": recs}


def _build_temp_synthetic_model_bundle(tmp_root: Path, *, station_id: str = "32") -> tuple[Path, str, str]:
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
        split_manifest_sha256="synthetic-w6c2b-test-split",
        qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
    )
    # 將 999 複製為目標 station_id（仍標記 data_origin=synthetic）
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


class TestW6c2bPostgresStoreSecurityAndFailClosed(unittest.TestCase):
    def test_dsn_hardening_tls_and_secret_redaction(self) -> None:
        secret_pw = "UltraSecretPgPass_98765"
        remote_dsn = f"postgresql://airguard_user:{secret_pw}@db.example.neon.tech:5432/airguard"
        hardened = validate_and_harden_postgres_dsn(remote_dsn)
        self.assertIn("sslmode=require", hardened)
        self.assertIn("connect_timeout=5", hardened)

        redacted = redact_database_url(hardened)
        self.assertNotIn(secret_pw, redacted)
        self.assertNotIn("airguard_user", redacted)
        self.assertIn("db.example.neon.tech:5432/airguard", redacted)

        # 非本機不可停用 TLS
        insecure_remote = f"postgresql://airguard_user:{secret_pw}@db.example.neon.tech:5432/airguard?sslmode=disable"
        with self.assertRaises(HourlyStoreUnavailableError) as cm:
            validate_and_harden_postgres_dsn(insecure_remote, allow_insecure_local=True)
        self.assertEqual(cm.exception.reason, "hourly_store_insecure_tls_rejected")
        self.assertNotIn(secret_pw, str(cm.exception))

        # 本機預設仍要求 TLS；明確開啟 allow_insecure_local=True 才允許本機測試停用
        local_disabled = f"postgresql://airguard:{secret_pw}@127.0.0.1:5432/airguard_test?sslmode=disable"
        with self.assertRaises(HourlyStoreUnavailableError):
            validate_and_harden_postgres_dsn(local_disabled, allow_insecure_local=False)
        ok_local = validate_and_harden_postgres_dsn(local_disabled, allow_insecure_local=True)
        self.assertIn("sslmode=disable", ok_local)

        # 非法協定／缺主機／空字串皆 fail-closed 且不洩露密碼
        for bad in ("", f"mysql://u:{secret_pw}@host/db", "postgresql:///nodb", f"postgresql://u:{secret_pw}@host"):
            with self.assertRaises(HourlyStoreUnavailableError) as cm2:
                validate_and_harden_postgres_dsn(bad)
            self.assertEqual(cm2.exception.reason, "hourly_store_invalid_dsn")
            self.assertNotIn(secret_pw, str(cm2.exception))

    def test_retry_exhaustion_and_missing_driver_fail_closed_without_secret_leak(self) -> None:
        secret_pw = "RetrySecretPw_4455"
        dsn = f"postgresql://u:{secret_pw}@127.0.0.1:5432/airguard_test?sslmode=disable"
        attempts = {"n": 0}

        def _failing_connect(*_args: Any, **_kwargs: Any) -> Any:
            attempts["n"] += 1
            raise OSError(f"connection refused for {dsn}")

        store = PostgresHourlyObservationStore(
            dsn,
            allow_insecure_local=True,
            max_retries=2,
            retry_backoff_sec=0.0,
            lazy_init=True,
            connect_fn=_failing_connect,
        )
        self.assertNotIn(secret_pw, repr(store))
        with self.assertRaises(HourlyStoreUnavailableError) as cm:
            store.ensure_schema()
        self.assertEqual(attempts["n"], 3)  # 初始 1 次 + 2 次重試
        self.assertEqual(cm.exception.reason, "hourly_store_connection_failed")
        self.assertNotIn(secret_pw, str(cm.exception))

        # 模擬缺少 psycopg 套件時安全報錯
        store_no_driver = PostgresHourlyObservationStore(dsn, allow_insecure_local=True, lazy_init=True)
        with mock.patch.dict(sys.modules, {"psycopg": None, "psycopg.rows": None}):
            with self.assertRaises(HourlyStoreUnavailableError) as cm_drv:
                store_no_driver.ensure_schema()
            self.assertEqual(cm_drv.exception.reason, "hourly_store_driver_missing")
            self.assertNotIn(secret_pw, str(cm_drv.exception))

    def test_neon_pooler_avoids_startup_statement_timeout_and_uses_tx_local_set_config(self) -> None:
        """回歸測試：Neon PgBouncer (-pooler) 拒絕 startup options=-c statement_timeout；必須改於交易內 set_config(..., true) 並設定 prepare_threshold=None。"""
        pooled_dsn = (
            "postgresql://airguard_api_reader:PoolSecret_987654@"
            "ep-icy-credit-blhqoaeb-pooler.c-17.us-east-1.aws.neon.tech/neondb?sslmode=require"
        )
        direct_dsn = (
            "postgresql://airguard_collector:DirectSecret_987654@"
            "ep-icy-credit-blhqoaeb.c-17.us-east-1.aws.neon.tech/neondb?sslmode=require"
        )

        class _PgBouncerStrictCursor:
            def __init__(self, log: list[tuple[str, Any]]) -> None:
                self._log = log

            def __enter__(self) -> _PgBouncerStrictCursor:
                return self

            def __exit__(self, *_a: Any) -> None:
                return None

            def execute(self, sql_text: str, params: Any = None) -> None:
                self._log.append((sql_text, params))

            def fetchall(self) -> list[dict[str, Any]]:
                return []

        class _PgBouncerStrictTx:
            def __init__(self, log: list[str]) -> None:
                self._log = log

            def __enter__(self) -> _PgBouncerStrictTx:
                self._log.append("BEGIN")
                return self

            def __exit__(self, *_a: Any) -> None:
                self._log.append("END")

        class _PgBouncerStrictConn:
            def __init__(self, sql_log: list[tuple[str, Any]], tx_log: list[str]) -> None:
                self._sql_log = sql_log
                self._tx_log = tx_log
                self.closed = False

            def transaction(self) -> _PgBouncerStrictTx:
                return _PgBouncerStrictTx(self._tx_log)

            def cursor(self) -> _PgBouncerStrictCursor:
                return _PgBouncerStrictCursor(self._sql_log)

            def close(self) -> None:
                self.closed = True

        # 1) Neon Pooler：嚴禁帶入 startup `options`，必設 `prepare_threshold=None`，並於交易內執行 set_config('statement_timeout', '4200ms', true)
        pooler_kwargs_seen: list[dict[str, Any]] = []
        pooler_sql: list[tuple[str, Any]] = []
        pooler_tx: list[str] = []

        def _pgbouncer_connect(dsn_arg: str, **kwargs: Any) -> Any:
            if "options" in kwargs and "statement_timeout" in str(kwargs.get("options")):
                raise OSError("FATAL: unsupported startup parameter: statement_timeout")
            pooler_kwargs_seen.append(dict(kwargs))
            return _PgBouncerStrictConn(pooler_sql, pooler_tx)

        store_pooler = PostgresHourlyObservationStore(
            pooled_dsn,
            statement_timeout_ms=4200,
            lazy_init=True,
            auto_migrate=False,
            connect_fn=_pgbouncer_connect,
        )
        now = datetime(2026, 12, 25, 17, 0, 0, tzinfo=UTC)
        rows = store_pooler.query_observations(
            "32",
            start_at_utc=now - timedelta(hours=24),
            end_at_utc=now,
            as_of_utc=now,
        )
        self.assertEqual(rows, [])
        self.assertEqual(len(pooler_kwargs_seen), 1)
        self.assertNotIn("options", pooler_kwargs_seen[0])
        self.assertIsNone(pooler_kwargs_seen[0].get("prepare_threshold"))
        self.assertIn("prepare_threshold", pooler_kwargs_seen[0])
        self.assertEqual(pooler_tx, ["BEGIN", "END"])
        self.assertGreaterEqual(len(pooler_sql), 2)
        self.assertIn("set_config('statement_timeout', %s, true)", pooler_sql[0][0])
        self.assertEqual(pooler_sql[0][1], ("4200ms",))

        # 2) Neon Direct：同樣不帶 startup options，不強制覆寫 prepare_threshold
        direct_kwargs_seen: list[dict[str, Any]] = []
        direct_sql: list[tuple[str, Any]] = []
        direct_tx: list[str] = []

        def _direct_connect(dsn_arg: str, **kwargs: Any) -> Any:
            direct_kwargs_seen.append(dict(kwargs))
            return _PgBouncerStrictConn(direct_sql, direct_tx)

        store_direct = PostgresHourlyObservationStore(
            direct_dsn,
            statement_timeout_ms=5000,
            lazy_init=True,
            auto_migrate=False,
            connect_fn=_direct_connect,
        )
        store_direct.query_observations(
            "32",
            start_at_utc=now - timedelta(hours=24),
            end_at_utc=now,
            as_of_utc=now,
        )
        self.assertEqual(len(direct_kwargs_seen), 1)
        self.assertNotIn("options", direct_kwargs_seen[0])
        self.assertNotIn("prepare_threshold", direct_kwargs_seen[0])
        self.assertEqual(direct_sql[0][1], ("5000ms",))

    def test_env_factory_unset_and_bad_dsn_fastapi_503_zero_secret_leak(self) -> None:
        # 1) 未設定環境變數時不影響 Lite / Synthetic Demo
        store_none, meta_none = create_hourly_store_from_env(env={})
        self.assertIsNone(store_none)
        self.assertFalse(meta_none["configured"])
        self.assertEqual(meta_none["backend"], "none")

        # 2) 設定無效 DSN（含密碼）：App 正常啟動、synthetic_demo 不受影響、live 端點回 503 且絕不洩露密碼
        secret_pw = "EnvSecretPassword_XYZ999"
        bad_dsn = f"postgresql://svc_user:{secret_pw}@db.invalid.example:5432/airguard?sslmode=disable"
        with mock.patch.dict(os.environ, {"AIRGUARD_DATABASE_URL": bad_dsn}, clear=False):
            svc = AirGuardAPIService(default_mode="synthetic_demo")
            client = TestClient(create_app(service=svc))

            r_health = client.get("/api/v1/health?mode=synthetic_demo")
            self.assertEqual(r_health.status_code, 200)
            self.assertNotIn(secret_pw, r_health.text)
            self.assertEqual(r_health.json()["readiness"]["hourly_store_backend"], "postgres")
            self.assertEqual(r_health.json()["readiness"]["hourly_store_status"], "invalid_config")

            # Live history (hours & explicit range) 與 forecast 皆須安全降級 HTTP 503，無密碼洩漏
            r_hist = client.get("/api/v1/history?station_id=32&hours=24&mode=live")
            self.assertEqual(r_hist.status_code, 503)
            self.assertEqual(r_hist.json()["status"], "unavailable")
            self.assertEqual(r_hist.json()["reason"], "hourly_store_insecure_tls_rejected")
            self.assertEqual(r_hist.json()["sources"], [])
            self.assertNotIn(secret_pw, r_hist.text)

            now_dt = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
            start_iso = (now_dt - timedelta(hours=6)).isoformat().replace("+00:00", "Z")
            end_iso = now_dt.isoformat().replace("+00:00", "Z")
            r_range = client.get(
                f"/api/v1/history?station_id=32&start_at={start_iso}&end_at={end_iso}&mode=live"
            )
            self.assertEqual(r_range.status_code, 503)
            self.assertEqual(r_range.json()["reason"], "hourly_store_insecure_tls_rejected")
            self.assertNotIn(secret_pw, r_range.text)

            r_fc = client.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
            self.assertEqual(r_fc.status_code, 503)
            self.assertEqual(r_fc.json()["status"], "unavailable")
            self.assertNotIn(secret_pw, r_fc.text)

    def test_malformed_postgres_dsn_fail_closed_never_crashes_fastapi_or_leaks_secret(self) -> None:
        """BLOCKER 1 回歸：非法埠號、超出範圍埠號、未閉合 IPv6 括號、缺主機或控制字元 DSN 絕不阻斷 FastAPI 啟動或洩露密碼。"""
        secret_pw = "CrashSecretPw_778899"
        malformed_dsns = [
            f"postgresql://svc:{secret_pw}@127.0.0.1:notaport/airguard",
            f"postgresql://svc:{secret_pw}@127.0.0.1:70000/airguard",
            f"postgresql://svc:{secret_pw}@127.0.0.1:0/airguard",
            f"postgresql://svc:{secret_pw}@[::1/airguard",
            f"postgresql://svc:{secret_pw}@/airguard",
            f"postgresql://svc:{secret_pw}@127.0.0.1:5432/airguard\nmalicious",
            f"mysql://svc:{secret_pw}@127.0.0.1:3306/airguard",
        ]
        for bad_dsn in malformed_dsns:
            with self.subTest(bad_dsn=bad_dsn[:28]):
                redacted = redact_database_url(bad_dsn)
                self.assertNotIn(secret_pw, redacted)
                with self.assertRaises(HourlyStoreUnavailableError) as cm:
                    validate_and_harden_postgres_dsn(bad_dsn)
                self.assertEqual(cm.exception.reason, "hourly_store_invalid_dsn")
                self.assertNotIn(secret_pw, str(cm.exception))

                with mock.patch.dict(os.environ, {"AIRGUARD_DATABASE_URL": bad_dsn}, clear=False):
                    svc = AirGuardAPIService(default_mode="synthetic_demo")
                    client = TestClient(create_app(service=svc))

                    # Synthetic Demo 與 Health 必須不受影響回 200 且零密碼洩漏
                    r_health = client.get("/api/v1/health?mode=synthetic_demo")
                    self.assertEqual(r_health.status_code, 200)
                    self.assertEqual(r_health.json()["status"], "ok")
                    self.assertEqual(r_health.json()["readiness"]["hourly_store_status"], "invalid_config")
                    self.assertNotIn(secret_pw, r_health.text)

                    r_st = client.get("/api/v1/stations?county=臺中市&mode=synthetic_demo")
                    self.assertEqual(r_st.status_code, 200)
                    self.assertEqual(len(r_st.json()["stations"]), 6)
                    self.assertNotIn(secret_pw, r_st.text)

                    # Live 歷史與預測必須 fail-closed 回 HTTP 503 且零密碼洩漏
                    r_hist = client.get("/api/v1/history?station_id=32&hours=24&mode=live")
                    self.assertEqual(r_hist.status_code, 503)
                    self.assertEqual(r_hist.json()["status"], "unavailable")
                    self.assertEqual(r_hist.json()["reason"], "hourly_store_invalid_dsn")
                    self.assertEqual(r_hist.json()["sources"], [])
                    self.assertNotIn(secret_pw, r_hist.text)

                    r_fc = client.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                    self.assertEqual(r_fc.status_code, 503)
                    self.assertEqual(r_fc.json()["status"], "unavailable")
                    self.assertNotIn(secret_pw, r_fc.text)


class TestW6c2bHourlyCollectorAndNoScheduler(unittest.TestCase):
    def test_collect_p432_all_6_stations_hourly_pm25_only_and_missing_not_filled_by_aqi(self) -> None:
        # 2026-12-01 22:00 Asia/Taipei == 2026-12-01T14:00:00+00:00
        retrieved_dt = datetime(2026, 12, 1, 14, 15, 0, tzinfo=UTC)
        payload = _make_p432_records(
            "2026/12/01 22:00:00",
            pm25_by_station={"28": "18", "29": "21", "30": "-", "31": "-5", "32": "26.5", "88": "22"},
            extra_records=[
                # 非臺中六站應忽略
                {"siteid": "1", "sitename": "基隆", "county": "基隆市", "aqi": "50", "pm2.5": "12", "publishtime": "2026/12/01 22:00:00"},
                {"siteid": "99", "sitename": "他站", "county": "高雄市", "aqi": "90", "pm2.5": "35", "publishtime": "2026/12/01 22:00:00"},
            ],
        )
        with SQLiteHourlyObservationStore(":memory:") as store:
            res = collect_aqx_p432_payload_once(payload, store, retrieved_at_utc=retrieved_dt)
            self.assertFalse(res["scheduler_enabled"])
            self.assertFalse(res["is_live_api"])
            self.assertEqual(res["ignored_other_stations"], 2)
            self.assertEqual(res["accepted_for_upsert"], 6)
            self.assertEqual(res["upsert"]["inserted"], 6)

            # 站 32 必須取當小時 PM2.5=26.5（絕非 AQI=142 或 PM2.5_AVG=68）
            rows_32 = store.query_observations(
                "32",
                start_at_utc=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 1, 23, 0, tzinfo=UTC),
            )
            self.assertEqual(len(rows_32), 1)
            self.assertEqual(rows_32[0]["source_id"], "AQX_P_432")
            self.assertEqual(rows_32[0]["value_ug_m3"], 26.5)
            self.assertEqual(rows_32[0]["averaging_window"], "hourly")
            self.assertEqual(rows_32[0]["quality_flag"], "ok")

            # 站 30 PM2.5="-" -> missing & None（絕不取 AQI=142 / PM2.5_AVG=68 / 0）
            rows_30 = store.query_observations(
                "30",
                start_at_utc=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 1, 23, 0, tzinfo=UTC),
            )
            self.assertEqual(rows_30[0]["quality_flag"], "missing")
            self.assertIsNone(rows_30[0]["value_ug_m3"])

            # 站 31 PM2.5="-5" -> invalid & None
            rows_31 = store.query_observations(
                "31",
                start_at_utc=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 1, 23, 0, tzinfo=UTC),
            )
            self.assertEqual(rows_31[0]["quality_flag"], "invalid")
            self.assertIsNone(rows_31[0]["value_ug_m3"])

    def test_collector_rejects_future_stale_wrong_unit_and_non_hourly(self) -> None:
        retrieved_dt = datetime(2026, 12, 1, 14, 15, 0, tzinfo=UTC)
        payload = {
            "records": [
                # 未來時間（23:00 Taipei == 15:00 UTC > 14:15 UTC）
                {"siteid": "28", "sitename": "豐原", "aqi": "40", "pm2.5": "15", "publishtime": "2026/12/01 23:00:00"},
                # 過期快照（19:00 Taipei == 11:00 UTC，延遲 3.25h > 2.0h）
                {"siteid": "29", "sitename": "沙鹿", "aqi": "40", "pm2.5": "15", "publishtime": "2026/12/01 19:00:00"},
                # 錯誤單位（ppm）
                {"siteid": "30", "sitename": "大里", "aqi": "40", "pm2.5": "15", "itemunit": "ppm", "publishtime": "2026/12/01 22:00:00"},
                # 非整點（21:30 Taipei == 13:30 UTC，未逾時但非整點時槽）
                {"siteid": "31", "sitename": "忠明", "aqi": "40", "pm2.5": "15", "publishtime": "2026/12/01 21:30:00"},
                # 缺少 publishtime
                {"siteid": "32", "sitename": "西屯", "aqi": "40", "pm2.5": "15", "publishtime": ""},
                # 合法（22:00 Taipei == 14:00 UTC）
                {"siteid": "88", "sitename": "臺灣大道", "aqi": "40", "pm2.5": "17", "publishtime": "2026/12/01 22:00:00"},
            ]
        }
        with SQLiteHourlyObservationStore(":memory:") as store:
            res = collect_aqx_p432_payload_once(payload, store, retrieved_at_utc=retrieved_dt)
            self.assertEqual(res["accepted_for_upsert"], 1)
            self.assertEqual(res["rejected_pre_store_count"], 5)
            reasons = {r["station_id"]: r["reason"] for r in res["rejected_pre_store"]}
            self.assertEqual(reasons["28"], "future_published_timestamp_rejected")
            self.assertEqual(reasons["29"], "stale_p432_snapshot_rejected")
            self.assertEqual(reasons["30"], "invalid_unit:ppm")
            self.assertIn("hourly_conversion_rejected", reasons["31"])
            self.assertEqual(reasons["32"], "missing_published_at_utc")

    def test_collector_idempotency_conflict_p13_backfill_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "collector.sqlite3"
            with SQLiteHourlyObservationStore(db_path) as store:
                # 模擬連續 8 小時收集 AQX_P_432（07:00Z..14:00Z）
                for h_offset in range(8):
                    obs_utc = datetime(2026, 12, 1, 7 + h_offset, 0, tzinfo=UTC)
                    taipei_str = (obs_utc + timedelta(hours=8)).strftime("%Y/%m/%d %H:%M:%S")
                    ret_utc = obs_utc + timedelta(minutes=10)
                    p432 = _make_p432_records(taipei_str, pm25_by_station={s: str(20.0 + h_offset) for s in TAICHUNG_6_STATION_IDS})
                    r = collect_aqx_p432_payload_once(p432, store, retrieved_at_utc=ret_utc)
                    self.assertEqual(r["upsert"]["inserted"], 6)

                # 重複寫入最後一小時相同內容 -> 冪等去重
                last_obs = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)
                last_taipei = (last_obs + timedelta(hours=8)).strftime("%Y/%m/%d %H:%M:%S")
                last_p432 = _make_p432_records(last_taipei, pm25_by_station={s: "27.0" for s in TAICHUNG_6_STATION_IDS})
                dup_r = collect_aqx_p432_payload_once(last_p432, store, retrieved_at_utc=last_obs + timedelta(minutes=20))
                self.assertEqual(dup_r["upsert"]["inserted"], 0)
                self.assertEqual(dup_r["upsert"]["deduplicated"], 6)
                self.assertTrue(dup_r["all_stations_ml_eligible"])

                # 站 32 同槽異值重送（27.0 -> 49.0）-> 稽核保留且融合降級 invalid
                conflict_p432 = _make_p432_records(
                    last_taipei,
                    pm25_by_station={s: ("49.0" if s == "32" else "27.0") for s in TAICHUNG_6_STATION_IDS},
                )
                conf_r = collect_aqx_p432_payload_once(conflict_p432, store, retrieved_at_utc=last_obs + timedelta(minutes=30))
                self.assertEqual(conf_r["upsert"]["conflicting_redeliveries"], 1)
                fused_32 = store.get_fused_history(
                    "32",
                    origin_at_utc=last_obs,
                    as_of_utc=last_obs + timedelta(minutes=35),
                    hours=24,
                )
                last_slot = [o for o in fused_32["observations"] if o["observed_at_utc"] == last_obs.isoformat()][0]
                self.assertEqual(last_slot["quality_flag"], "invalid")
                self.assertIsNone(last_slot["value_ug_m3"])

                # AQX_P_13 日更回補（含 2026-11-30 24 小時，不含未來資料）
                p13_payload = {
                    "records": [
                        {
                            "SiteId": "32",
                            "SiteName": "西屯",
                            "ItemEngName": "PM2.5",
                            "ItemUnit": "μg/m3",
                            "MonitorDate": "2026-11-30",
                            **{f"MonitorValue{h:02d}": str(15 + (h % 5)) for h in range(24)},
                        }
                    ]
                }
                bf_r = backfill_aqx_p13_payload_once(
                    p13_payload,
                    store,
                    retrieved_at_utc=datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
                )
                self.assertEqual(bf_r["source_id"], "AQX_P_13")
                self.assertEqual(bf_r["upsert"]["inserted"], 24)

            # CLI 離線端到端測試
            fixture_json = Path(tmp) / "p432.json"
            fixture_json.write_text(json.dumps(last_p432, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "w6c2b_hourly_collector.py"),
                    "--mode",
                    "collect-once",
                    "--sqlite-path",
                    str(db_path),
                    "--input-json",
                    str(fixture_json),
                    "--retrieved-at-utc",
                    "2026-12-01T14:25:00+00:00",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            cli_out = json.loads(proc.stdout)
            self.assertFalse(cli_out["scheduler_enabled"])
            self.assertEqual(cli_out["upsert"]["deduplicated"], 6)

    def test_live_collector_uses_post_response_timestamp_for_strict_as_of_causality(self) -> None:
        """BLOCKER 3 回歸：collect_aqx_p432_live_once 必須使用回應完成後時間，防止慢請求造成 as_of 提前洩漏或誤判未來發布。"""
        # 情境 A：14:59:59Z 發起請求，官方於 15:00:00Z 發布並於 15:00:10Z 回傳完成
        clock_state = {"now": datetime(2026, 12, 1, 14, 59, 59, tzinfo=UTC)}

        class _DelayedMOENVClient:
            def __init__(self, payload: dict[str, Any], complete_at: datetime) -> None:
                self._payload = payload
                self._complete_at = complete_at

            def fetch(self, dataset: str, *, limit: int = 1000, timeout: float = 10.0) -> dict[str, Any]:
                self.last_dataset = dataset
                # 模擬網路延遲至回應完成時刻
                clock_state["now"] = self._complete_at
                return self._payload

        payload_1500 = _make_p432_records(
            "2026/12/01 23:00:00",  # 15:00:00+00:00
            pm25_by_station={s: "28.0" for s in TAICHUNG_6_STATION_IDS},
        )
        client_a = _DelayedMOENVClient(payload_1500, datetime(2026, 12, 1, 15, 0, 10, tzinfo=UTC))
        with SQLiteHourlyObservationStore(":memory:") as store:
            res_a = collect_aqx_p432_live_once(
                store,
                client=client_a,  # type: ignore[arg-type]
                now_fn=lambda: clock_state["now"],
            )
            self.assertTrue(res_a["is_live_api"])
            self.assertEqual(res_a["retrieved_at_utc"], "2026-12-01T15:00:10+00:00")
            self.assertEqual(res_a["rejected_pre_store_count"], 0)
            self.assertEqual(res_a["upsert"]["inserted"], 6)

            # 在請求開始（14:59:59Z）與回應完成（15:00:10Z）之間的 15:00:05Z，as_of 查詢絕不可提前看到該筆資料
            early_rows = store.query_observations(
                "32",
                start_at_utc=datetime(2026, 12, 1, 14, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
                as_of_utc=datetime(2026, 12, 1, 15, 0, 5, tzinfo=UTC),
            )
            self.assertEqual(early_rows, [])

            # 回應實際完成後（15:00:10Z）才可由 as_of 查詢讀出，且 available_at_utc == 15:00:10Z
            visible_rows = store.query_observations(
                "32",
                start_at_utc=datetime(2026, 12, 1, 14, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
                as_of_utc=datetime(2026, 12, 1, 15, 0, 10, tzinfo=UTC),
            )
            self.assertEqual(len(visible_rows), 1)
            self.assertEqual(visible_rows[0]["retrieved_at_utc"], "2026-12-01T15:00:10+00:00")
            self.assertEqual(visible_rows[0]["available_at_utc"], "2026-12-01T15:00:10+00:00")
            self.assertEqual(visible_rows[0]["value_ug_m3"], 28.0)

        # 情境 B：發布於 14:00:00Z 之舊整點於 14:59:59Z 發起、15:00:10Z 才收到 -> 15:00:00Z 查詢不可提前看見
        clock_state["now"] = datetime(2026, 12, 1, 14, 59, 59, tzinfo=UTC)
        payload_1400 = _make_p432_records(
            "2026/12/01 22:00:00",  # 14:00:00+00:00
            pm25_by_station={s: "19.5" for s in TAICHUNG_6_STATION_IDS},
        )
        client_b = _DelayedMOENVClient(payload_1400, datetime(2026, 12, 1, 15, 0, 10, tzinfo=UTC))
        with SQLiteHourlyObservationStore(":memory:") as store_b:
            res_b = collect_aqx_p432_live_once(
                store_b,
                client=client_b,  # type: ignore[arg-type]
                now_fn=lambda: clock_state["now"],
            )
            self.assertEqual(res_b["upsert"]["inserted"], 6)
            before_done = store_b.query_observations(
                "32",
                start_at_utc=datetime(2026, 12, 1, 13, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
                as_of_utc=datetime(2026, 12, 1, 15, 0, 0, tzinfo=UTC),
            )
            self.assertEqual(before_done, [])
            at_done = store_b.query_observations(
                "32",
                start_at_utc=datetime(2026, 12, 1, 13, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
                as_of_utc=datetime(2026, 12, 1, 15, 0, 10, tzinfo=UTC),
            )
            self.assertEqual(len(at_done), 1)
            self.assertEqual(at_done[0]["available_at_utc"], "2026-12-01T15:00:10+00:00")

    def test_bounded_retention_prunes_old_obs_and_audit_while_protecting_168h_window(self) -> None:
        with SQLiteHourlyObservationStore(":memory:") as store:
            # 寫入超過 168h（200h 前）與 168h 內（2h 前）之觀測
            now_dt = datetime(2026, 12, 1, 14, 10, tzinfo=UTC)
            old_obs = datetime(2026, 11, 22, 0, 0, tzinfo=UTC)
            store.upsert_observations(
                [
                    {
                        "source_id": "AQX_P_432",
                        "station_id": "32",
                        "pollutant": "PM2.5",
                        "value_ug_m3": 14.0,
                        "unit": "μg/m³",
                        "quality_flag": "ok",
                        "observed_at_utc": old_obs.isoformat(),
                        "published_at_utc": old_obs.isoformat(),
                        "retrieved_at_utc": (old_obs + timedelta(minutes=5)).isoformat(),
                        "available_at_utc": (old_obs + timedelta(minutes=5)).isoformat(),
                        "averaging_window": "hourly",
                    }
                ]
            )
            # 模擬 45 天前的舊稽核紀錄
            store._conn.execute(
                "UPDATE hourly_ingest_audit SET recorded_at_utc = ?",
                ((now_dt - timedelta(days=45)).isoformat(),),
            )
            store._conn.commit()

            recent_payload = _make_p432_records("2026/12/01 22:00:00")
            # 禁止低於 168h 或低於 7 天之不安全留存參數
            with self.assertRaises(ValueError):
                collect_aqx_p432_payload_once(recent_payload, store, retrieved_at_utc=now_dt, prune_retention_hours=24)
            with self.assertRaises(ValueError):
                collect_aqx_p432_payload_once(recent_payload, store, retrieved_at_utc=now_dt, prune_audit_retention_days=3)

            res = collect_aqx_p432_payload_once(
                recent_payload,
                store,
                retrieved_at_utc=now_dt,
                prune_retention_hours=168,
                prune_audit_retention_days=30,
            )
            self.assertEqual(res["pruned_rows"], 1)
            self.assertEqual(res["pruned_audit_rows"], 1)
            # 確保 168h 內的新觀測與新稽核完整保留
            kept = store.query_observations(
                "32",
                start_at_utc=datetime(2026, 11, 20, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 2, 0, 0, tzinfo=UTC),
            )
            self.assertEqual(len(kept), 1)
            self.assertEqual(kept[0]["observed_at_utc"], "2026-12-01T14:00:00+00:00")
            self.assertEqual(len(store.get_audit_log(limit=50)), 6)

    def test_no_active_cron_or_github_schedule_committed(self) -> None:
        vercel_cfg = json.loads((REPO_ROOT / "vercel.json").read_text(encoding="utf-8"))
        self.assertNotIn("crons", vercel_cfg)
        self.assertNotIn("schedules", vercel_cfg)

        for wf in (REPO_ROOT / ".github" / "workflows").glob("*.yml"):
            text = wf.read_text(encoding="utf-8")
            if wf.name == "w6-realml-g3-hourly-collector-cron.yml":
                cron_lines = [
                    line.strip()
                    for line in text.splitlines()
                    if line.strip().startswith("- cron:")
                ]
                self.assertEqual(
                    cron_lines,
                    ['- cron: "27 * * * *"'],
                    msg="G3 逐時收集工作流僅允許單一每小時 :27 UTC 離峰排程（不得加倍 Cron）",
                )
                continue
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                self.assertNotRegex(
                    stripped,
                    r"^schedule\s*:",
                    msg=f"除經授權之 G3 逐時收集工作流外禁止提交自動排程 schedule，但 {wf.name} 偵測到：{stripped}",
                )


class TestW6c2bPreviewBundleCheckAndNegativeMatrix(unittest.TestCase):
    def test_preview_bundle_check_honesty_lite_boot_and_fail_closed_limit(self) -> None:
        from scripts.w6c2b_preview_ml_bundle_check import run_preview_bundle_check

        # 以高上限檢驗結構、誠實旗標與 Lite 啟動隔離（相容於含 nvidia-nccl-cu12 之 [ml] 開發環境）
        res = run_preview_bundle_check(
            run_synthetic_benchmark=False,
            check_lite_boot=True,
            max_standard_limit_mb=2000.0,
        )
        self.assertEqual(res["status"], "passed", msg=res.get("diagnostics"))
        self.assertFalse(res["honesty_flags"]["is_vercel_deployed_bundle_measurement"])
        self.assertEqual(res["honesty_flags"]["vercel_real_ml_function_size_status"], "not_run")
        self.assertFalse(res["honesty_flags"]["vercel_large_functions_5gb_beta_assumed"])
        self.assertFalse(res["honesty_flags"]["production_settings_modified"])
        self.assertTrue(res["lite_boot_isolation_check"]["passed"])

        # 若目前環境裝有 Linux GPU CUDA 依賴（[ml]），預設 500 MB 上限必須 fail-closed 攔截
        if res["venv_dependencies_measured"]["nvidia_cuda_mib"] > 0.0:
            default_res = run_preview_bundle_check(run_synthetic_benchmark=False, check_lite_boot=False)
            self.assertEqual(default_res["status"], "failed")
            self.assertFalse(default_res["vercel_500mb_capacity_projection"]["passes_500mb_projection"])

        # 超過容量上限必須 fail-closed
        over = run_preview_bundle_check(
            run_synthetic_benchmark=False,
            check_lite_boot=False,
            max_standard_limit_mb=1.0,
        )
        self.assertEqual(over["status"], "failed")
        self.assertFalse(over["vercel_500mb_capacity_projection"]["passes_500mb_projection"])

    def test_w6c2b_comprehensive_negative_matrix(self) -> None:
        """驗證 Issue #34 Task E 全部負向情境：缺歷史、單筆P432、過期P13、跨站隔離、過期牆鐘、未鎖定模型、來源衝突。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sel_dir, sel_sha, sel_mv = _build_temp_synthetic_model_bundle(tmp_path, station_id="32")
            now_dt = datetime(2026, 12, 1, 16, 30, 0, tzinfo=UTC)

            def _make_client(
                store: SQLiteHourlyObservationStore,
                *,
                bundle_dir: Path | None = sel_dir,
                manifest_sha: str | None = sel_sha,
                allow_synth: bool = True,
                now_val: datetime = now_dt,
            ) -> TestClient:
                provider = LiveW1W3ToolProvider(
                    model_bundle_dir=bundle_dir,
                    expected_manifest_sha256=manifest_sha,
                    expected_model_version=sel_mv if manifest_sha else None,
                    allow_synthetic_model_bundle=allow_synth,
                    hourly_store=store,
                )
                svc = AirGuardAPIService(
                    default_mode="live",
                    live_provider=provider,
                    hourly_store=store,
                    now_fn=lambda: now_val,
                )
                return TestClient(create_app(service=svc))

            # 情境 1：空資料庫（只有官方 AQI、無逐時 PM2.5）-> /forecast 503 & /activity/estimate 503
            with SQLiteHourlyObservationStore(":memory:") as store_empty:
                c1 = _make_client(store_empty)
                r1_fc = c1.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r1_fc.status_code, 503)
                r1_act = c1.post(
                    "/api/v1/activity/estimate",
                    json={"station_id": "32", "duration_hours": 1.0, "candidate_horizons": [1, 3], "population_group": "general", "mode": "live"},
                )
                self.assertEqual(r1_act.status_code, 503)

            # 情境 2：單筆近期 AQX_P_432（1 < 6）-> 絕不外推為 24h，/forecast 503
            with SQLiteHourlyObservationStore(":memory:") as store_one:
                store_one.upsert_observations(
                    [
                        {
                            "source_id": "AQX_P_432",
                            "station_id": "32",
                            "pollutant": "PM2.5",
                            "value_ug_m3": 24.0,
                            "unit": "μg/m³",
                            "quality_flag": "ok",
                            "observed_at_utc": "2026-12-01T16:00:00+00:00",
                            "published_at_utc": "2026-12-01T16:00:00+00:00",
                            "retrieved_at_utc": "2026-12-01T16:05:00+00:00",
                            "available_at_utc": "2026-12-01T16:05:00+00:00",
                            "averaging_window": "hourly",
                        }
                    ]
                )
                c2 = _make_client(store_one)
                r2 = c2.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r2.status_code, 503)
                self.assertEqual(r2.json()["reason"], "insufficient_recent_history")

            # 情境 3：只有滯後 17h 的 AQX_P_13 日更歷史 -> /forecast 503 stale_observations
            with SQLiteHourlyObservationStore(":memory:") as store_p13_stale:
                stale_recs = []
                for h in range(24):
                    obs = datetime(2026, 11, 30, 0, 0, tzinfo=UTC) + timedelta(hours=h)
                    stale_recs.append(
                        {
                            "source_id": "AQX_P_13",
                            "station_id": "32",
                            "pollutant": "PM2.5",
                            "value_ug_m3": 20.0 + (h % 4),
                            "unit": "μg/m³",
                            "quality_flag": "ok",
                            "observed_at_utc": obs.isoformat(),
                            "published_at_utc": None,
                            "retrieved_at_utc": "2026-12-01T08:00:00+00:00",
                            "available_at_utc": "2026-12-01T08:00:00+00:00",
                            "averaging_window": "hourly",
                        }
                    )
                store_p13_stale.upsert_observations(stale_recs)
                c3 = _make_client(store_p13_stale)
                r3 = c3.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r3.status_code, 503)
                self.assertEqual(r3.json()["reason"], "stale_observations")

            # 情境 4：跨站隔離（僅站 28 有新鮮 24h 資料，查站 32 必須 503）
            with SQLiteHourlyObservationStore(":memory:") as store_other_st:
                recs_28 = []
                for h in range(24):
                    obs = datetime(2026, 11, 30, 17, 0, tzinfo=UTC) + timedelta(hours=h)
                    recs_28.append(
                        {
                            "source_id": "AQX_P_432",
                            "station_id": "28",
                            "pollutant": "PM2.5",
                            "value_ug_m3": 22.0,
                            "unit": "μg/m³",
                            "quality_flag": "ok",
                            "observed_at_utc": obs.isoformat(),
                            "published_at_utc": obs.isoformat(),
                            "retrieved_at_utc": (obs + timedelta(minutes=5)).isoformat(),
                            "available_at_utc": (obs + timedelta(minutes=5)).isoformat(),
                            "averaging_window": "hourly",
                        }
                    )
                store_other_st.upsert_observations(recs_28)
                c4 = _make_client(store_other_st)
                r4 = c4.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r4.status_code, 503)

            # 情境 5：新鮮 24h 資料但模型 Manifest SHA 錯誤／拒絕合成模型 -> 503 model_bundle_untrusted
            with SQLiteHourlyObservationStore(":memory:") as store_fresh:
                recs_32 = []
                for h in range(24):
                    obs = datetime(2026, 11, 30, 17, 0, tzinfo=UTC) + timedelta(hours=h)
                    recs_32.append(
                        {
                            "source_id": "AQX_P_432",
                            "station_id": "32",
                            "pollutant": "PM2.5",
                            "value_ug_m3": 22.0 + (h % 3),
                            "unit": "μg/m³",
                            "quality_flag": "ok",
                            "observed_at_utc": obs.isoformat(),
                            "published_at_utc": obs.isoformat(),
                            "retrieved_at_utc": (obs + timedelta(minutes=5)).isoformat(),
                            "available_at_utc": (obs + timedelta(minutes=5)).isoformat(),
                            "averaging_window": "hourly",
                        }
                    )
                store_fresh.upsert_observations(recs_32)

                # 正向控制組：信任模型 + 新鮮 24h 資料 -> 200 OK
                c_ok = _make_client(store_fresh)
                r_ok = c_ok.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r_ok.status_code, 200, msg=r_ok.text)
                self.assertEqual(len(r_ok.json()["forecasts"]), 3)

                # 錯誤 SHA -> 503
                c_bad_sha = _make_client(store_fresh, manifest_sha="0" * 64)
                r_bad_sha = c_bad_sha.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r_bad_sha.status_code, 503)
                self.assertEqual(r_bad_sha.json()["reason"], "model_bundle_untrusted")

                # 未授權合成模型進入 Live -> 503
                c_no_synth = _make_client(store_fresh, allow_synth=False)
                r_no_synth = c_no_synth.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r_no_synth.status_code, 503)
                self.assertEqual(r_no_synth.json()["reason"], "model_bundle_untrusted")

                # 情境 6：模型可信但牆鐘已推進至 18:30Z（最新觀測 16:00Z -> lag 2.5h > 2.0h）-> 503 stale_observations
                c_stale_wall = _make_client(store_fresh, now_val=datetime(2026, 12, 1, 18, 30, 0, tzinfo=UTC))
                r_stale_wall = c_stale_wall.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r_stale_wall.status_code, 503)
                self.assertEqual(r_stale_wall.json()["reason"], "stale_observations")

                # 情境 7：P432 與 P13 在最近 3 小時全部數值衝突（被 flag_invalid）-> 最近有效觀測變成 13:00Z（> 2h）-> 503
                conflict_p13 = []
                for h_ts in ("2026-12-01T14:00:00+00:00", "2026-12-01T15:00:00+00:00", "2026-12-01T16:00:00+00:00"):
                    conflict_p13.append(
                        {
                            "source_id": "AQX_P_13",
                            "station_id": "32",
                            "pollutant": "PM2.5",
                            "value_ug_m3": 99.0,  # 明顯衝突
                            "unit": "μg/m³",
                            "quality_flag": "ok",
                            "observed_at_utc": h_ts,
                            "published_at_utc": None,
                            "retrieved_at_utc": "2026-12-01T16:10:00+00:00",
                            "available_at_utc": "2026-12-01T16:10:00+00:00",
                            "averaging_window": "hourly",
                        }
                    )
                store_fresh.upsert_observations(conflict_p13)
                c_conf = _make_client(store_fresh)
                r_conf = c_conf.post("/api/v1/forecast", json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"})
                self.assertEqual(r_conf.status_code, 503)
                self.assertEqual(r_conf.json()["reason"], "stale_observations")


if __name__ == "__main__":
    unittest.main()
