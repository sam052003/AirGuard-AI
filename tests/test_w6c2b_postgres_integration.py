"""W6c2b1｜真實 PostgreSQL 16 整合測試（於 GitHub Actions 暫時性 Postgres 容器執行；未設定 URL 時安全略過）。

驗證項目：
- 冪等 Schema 遷移（`hourly_store_schema_migrations`）與可重複初始化。
- 多執行緒並行冪等 upsert（`ThreadPoolExecutor` + `ON CONFLICT DO NOTHING`）、稽核表與異值衝突保留。
- 跨測站隔離（`28` vs `32`）、24/48/168h 區間查詢、168h 留存清理、`as_of_utc` 防未來回放。
- **SQLite vs PostgreSQL 契約完全一致**（相同輸入產生相同融合觀測、品質統計、衝突紀錄與新鮮度 SLI）。
- `collect_aqx_p432_payload_once` ＋ `backfill_aqx_p13_payload_once` ＋ `AirGuardAPIService` 端到端整合。
- 壞連線／錯埠 fail-closed HTTP 503（零憑證洩漏）。
"""
from __future__ import annotations

import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from fastapi.testclient import TestClient

from airguard.agent.adapters import LiveW1W3ToolProvider
from airguard.api.app import create_app
from airguard.api.service import AirGuardAPIService
from airguard.hourly_collector import (
    TAICHUNG_6_STATION_IDS,
    assess_six_station_42_feature_readiness,
    backfill_aqx_p13_payload_once,
    collect_aqx_p432_payload_once,
    evaluate_collector_readiness,
)
from airguard.hourly_store import HourlyStoreUnavailableError, SQLiteHourlyObservationStore
from airguard.moenv import UTC
from airguard.postgres_store import (
    POSTGRES_MIGRATION_VERSION,
    PostgresHourlyObservationStore,
    _slot_advisory_lock_key,
)

TEST_PG_URL = os.environ.get("AIRGUARD_TEST_POSTGRES_URL", "").strip()


@unittest.skipUnless(TEST_PG_URL, "AIRGUARD_TEST_POSTGRES_URL 未設定（僅於本機／CI 暫時性 PostgreSQL 容器執行）")
class TestW6c2bPostgresRealIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.store = PostgresHourlyObservationStore(
            TEST_PG_URL,
            allow_insecure_local=True,
            lazy_init=False,
        )
        # 每次測試前清空暫時性測試資料表，確保案例獨立
        self._truncate_tables()

    def tearDown(self) -> None:
        self.store.close()

    def _truncate_tables(self) -> None:
        def _clean(conn: Any) -> None:
            with conn.cursor() as cur:
                cur.execute("TRUNCATE TABLE hourly_pm25_observations, hourly_ingest_audit RESTART IDENTITY")

        self.store._run_with_connection(_clean, transactional=True)

    def test_idempotent_migrations_and_concurrent_multi_source_upsert(self) -> None:
        versions_1 = self.store.ensure_schema()
        versions_2 = self.store.ensure_schema()
        self.assertIn(POSTGRES_MIGRATION_VERSION, versions_1)
        self.assertEqual(versions_1, versions_2)

        base_dt = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
        batch = []
        for h in range(12):
            obs = base_dt + timedelta(hours=h)
            batch.append(
                {
                    "source_id": "AQX_P_432",
                    "station_id": "32",
                    "pollutant": "PM2.5",
                    "value_ug_m3": 20.0 + h,
                    "unit": "μg/m³",
                    "quality_flag": "ok",
                    "observed_at_utc": obs.isoformat(),
                    "published_at_utc": obs.isoformat(),
                    "retrieved_at_utc": (obs + timedelta(minutes=5)).isoformat(),
                    "available_at_utc": (obs + timedelta(minutes=5)).isoformat(),
                    "averaging_window": "hourly",
                }
            )

        # 6 個執行緒同時對同一批次執行 upsert，總計必須精確插入 12 筆、其餘 60 筆冪等去重
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(self.store.upsert_observations, batch) for _ in range(6)]
            results = [f.result() for f in futs]

        total_inserted = sum(r["inserted"] for r in results)
        total_dedup = sum(r["deduplicated"] for r in results)
        self.assertEqual(total_inserted, 12)
        self.assertEqual(total_dedup, 60)

        rows = self.store.query_observations(
            "32",
            start_at_utc=base_dt,
            end_at_utc=base_dt + timedelta(hours=11),
        )
        self.assertEqual(len(rows), 12)
        audit = self.store.get_audit_log(limit=100)
        self.assertEqual(len(audit), 72)

    def test_concurrent_different_payload_same_slot_conflict_audit_deterministic(self) -> None:
        """BLOCKER 2 回歸：兩筆並行交易對同一 (station, source, hour) 寫入不同 SHA256 時，必確定性記錄衝突稽核且融合降級 invalid。"""
        base_dt = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)

        # Part A：10 輪 Barrier 同步雙執行緒並行寫入不同 PM2.5 數值
        for round_idx in range(10):
            obs = base_dt + timedelta(hours=round_idx)
            rec_a = {
                "source_id": "AQX_P_432",
                "station_id": "32",
                "pollutant": "PM2.5",
                "value_ug_m3": 22.0 + round_idx,
                "unit": "μg/m³",
                "quality_flag": "ok",
                "observed_at_utc": obs.isoformat(),
                "published_at_utc": obs.isoformat(),
                "retrieved_at_utc": (obs + timedelta(minutes=5)).isoformat(),
                "available_at_utc": (obs + timedelta(minutes=5)).isoformat(),
                "averaging_window": "hourly",
            }
            rec_b = dict(rec_a)
            rec_b["value_ug_m3"] = 66.0 + round_idx  # 同站同來源同時槽之不同值（不同 SHA256）

            barrier = threading.Barrier(2)

            def _writer(rec: dict[str, Any]) -> dict[str, Any]:
                barrier.wait(timeout=5.0)
                return self.store.upsert_observations([rec])

            with ThreadPoolExecutor(max_workers=2) as pool:
                fa = pool.submit(_writer, rec_a)
                fb = pool.submit(_writer, rec_b)
                ra, rb = fa.result(), fb.result()

            self.assertEqual(ra["inserted"] + rb["inserted"], 2)
            # 核心不變條件：無論哪筆先提交，第二筆必然偵測並記錄 conflicting_redelivery_preserved（絕不可兩筆都為 0）
            self.assertEqual(ra["conflicting_redeliveries"] + rb["conflicting_redeliveries"], 1)

            raw_rows = self.store.query_observations("32", start_at_utc=obs, end_at_utc=obs)
            self.assertEqual(len(raw_rows), 2)

            fused = self.store.get_fused_history(
                "32",
                origin_at_utc=obs,
                as_of_utc=obs + timedelta(minutes=10),
                hours=1,
            )
            self.assertEqual(len(fused["observations"]), 1)
            self.assertEqual(fused["observations"][0]["quality_flag"], "invalid")
            self.assertIsNone(fused["observations"][0]["value_ug_m3"])

        # 核對稽核表中 10 輪皆有精確 10 筆 inserted + 10 筆 conflicting_redelivery_preserved
        all_audit = self.store.get_audit_log(limit=100)
        actions = [a["action"] for a in all_audit]
        self.assertEqual(actions.count("inserted"), 10)
        self.assertEqual(actions.count("conflicting_redelivery_preserved"), 10)

        # Part B：受控雙連線交錯排程（Conn 1 持交易級鎖並尚未 COMMIT，Conn 2 必等待至 Conn 1 COMMIT 後才記錄衝突）
        interleave_obs = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
        lock_key = _slot_advisory_lock_key("32", "AQX_P_432", interleave_obs.isoformat())
        rec_c1 = {
            "source_id": "AQX_P_432",
            "station_id": "32",
            "pollutant": "PM2.5",
            "value_ug_m3": 18.0,
            "unit": "μg/m³",
            "quality_flag": "ok",
            "observed_at_utc": interleave_obs.isoformat(),
            "published_at_utc": interleave_obs.isoformat(),
            "retrieved_at_utc": (interleave_obs + timedelta(minutes=5)).isoformat(),
            "available_at_utc": (interleave_obs + timedelta(minutes=5)).isoformat(),
            "averaging_window": "hourly",
        }
        rec_c2 = dict(rec_c1)
        rec_c2["value_ug_m3"] = 77.5

        conn1 = self.store._open_connection()
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                with conn1.transaction():
                    with conn1.cursor() as cur:
                        cur.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key,))
                        cur.execute(
                            """
                            INSERT INTO hourly_pm25_observations
                                (station_id, source_id, observed_at_utc, published_at_utc, retrieved_at_utc, available_at_utc,
                                 quality_flag, value_ug_m3, unit, averaging_window, payload_sha256, ingest_version, ingested_at_utc)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                "32",
                                "AQX_P_432",
                                interleave_obs.isoformat(),
                                interleave_obs.isoformat(),
                                (interleave_obs + timedelta(minutes=5)).isoformat(),
                                (interleave_obs + timedelta(minutes=5)).isoformat(),
                                "ok",
                                18.0,
                                "μg/m³",
                                "hourly",
                                "manual_tx1_sha256_placeholder",
                                "test.interleave",
                                (interleave_obs + timedelta(minutes=5)).isoformat(),
                            ),
                        )
                    fut2 = pool.submit(self.store.upsert_observations, [rec_c2])
                    # Conn 1 尚未提交，Conn 2 必須被 pg_advisory_xact_lock 阻塞（不可讀到 count=1 就提前提交）
                    time.sleep(0.15)
                    self.assertFalse(fut2.done())
                # 離開 with conn1.transaction() 後 Conn 1 已 COMMIT，Conn 2 必然放行並偵測衝突
                res2 = fut2.result(timeout=5.0)
                self.assertEqual(res2["inserted"], 1)
                self.assertEqual(res2["conflicting_redeliveries"], 1)
        finally:
            conn1.close()

        # Part C：反向多時槽批次並行寫入（[h1, h2] vs [h2, h1]）驗證排序上鎖零死鎖
        h1 = datetime(2026, 12, 4, 1, 0, tzinfo=UTC)
        h2 = datetime(2026, 12, 4, 2, 0, tzinfo=UTC)
        def _mk(ts: datetime, val: float) -> dict[str, Any]:
            return {
                "source_id": "AQX_P_432",
                "station_id": "32",
                "pollutant": "PM2.5",
                "value_ug_m3": val,
                "unit": "μg/m³",
                "quality_flag": "ok",
                "observed_at_utc": ts.isoformat(),
                "published_at_utc": ts.isoformat(),
                "retrieved_at_utc": (ts + timedelta(minutes=5)).isoformat(),
                "available_at_utc": (ts + timedelta(minutes=5)).isoformat(),
                "averaging_window": "hourly",
            }
        b_multi = threading.Barrier(2)
        def _multi_writer(batch: list[dict[str, Any]]) -> dict[str, Any]:
            b_multi.wait(timeout=5.0)
            return self.store.upsert_observations(batch)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_multi_writer, [_mk(h1, 10.0), _mk(h2, 20.0)])
            f2 = pool.submit(_multi_writer, [_mk(h2, 50.0), _mk(h1, 40.0)])
            m1, m2 = f1.result(timeout=5.0), f2.result(timeout=5.0)
        self.assertEqual(m1["conflicting_redeliveries"] + m2["conflicting_redeliveries"], 2)

        # 驗證 audit 留存清理與 auto_migrate=False（唯讀／非 DDL 角色模式）正常查詢
        pruned_audit = self.store.prune_audit_older_than(datetime(2099, 1, 1, 0, 0, tzinfo=UTC))
        self.assertGreater(pruned_audit, 0)
        ro_store = PostgresHourlyObservationStore(
            TEST_PG_URL,
            allow_insecure_local=True,
            lazy_init=True,
            auto_migrate=False,
        )
        try:
            ro_rows = ro_store.query_observations("32", start_at_utc=h1, end_at_utc=h2)
            self.assertEqual(len(ro_rows), 4)
        finally:
            ro_store.close()

    def test_sqlite_vs_postgres_exact_contract_parity_and_as_of_replay(self) -> None:
        base_dt = datetime(2026, 11, 24, 0, 0, tzinfo=UTC)
        records: list[dict[str, Any]] = []
        # 建立跨越 180 小時（7.5 天）之多站、多來源、含缺值／無效／衝突／未來可得資料集
        for h in range(180):
            obs = base_dt + timedelta(hours=h)
            # 站 32：前 168h 由 AQX_P_13，後 24h 由 AQX_P_432 重疊
            if h < 168:
                avail_p13 = obs + timedelta(hours=12)
                qflag = "missing" if h == 150 else "ok"
                val = None if qflag == "missing" else round(18.0 + (h % 7) * 1.5, 2)
                records.append(
                    {
                        "source_id": "AQX_P_13",
                        "station_id": "32",
                        "pollutant": "PM2.5",
                        "value_ug_m3": val,
                        "unit": "μg/m³",
                        "quality_flag": qflag,
                        "observed_at_utc": obs.isoformat(),
                        "published_at_utc": None,
                        "retrieved_at_utc": avail_p13.isoformat(),
                        "available_at_utc": avail_p13.isoformat(),
                        "averaging_window": "hourly",
                    }
                )
            if h >= 156:
                avail_p432 = obs + timedelta(minutes=8)
                # 在 h=162 刻意製造 AQX_P_432 與 AQX_P_13 衝突
                val_432 = 88.5 if h == 162 else round(18.0 + (h % 7) * 1.5, 2)
                records.append(
                    {
                        "source_id": "AQX_P_432",
                        "station_id": "32",
                        "pollutant": "PM2.5",
                        "value_ug_m3": val_432,
                        "unit": "μg/m³",
                        "quality_flag": "ok",
                        "observed_at_utc": obs.isoformat(),
                        "published_at_utc": obs.isoformat(),
                        "retrieved_at_utc": avail_p432.isoformat(),
                        "available_at_utc": avail_p432.isoformat(),
                        "averaging_window": "hourly",
                    }
                )
            # 站 28（驗證跨站嚴格隔離）
            if h >= 170:
                records.append(
                    {
                        "source_id": "AQX_P_432",
                        "station_id": "28",
                        "pollutant": "PM2.5",
                        "value_ug_m3": 45.0,
                        "unit": "μg/m³",
                        "quality_flag": "ok",
                        "observed_at_utc": obs.isoformat(),
                        "published_at_utc": obs.isoformat(),
                        "retrieved_at_utc": (obs + timedelta(minutes=5)).isoformat(),
                        "available_at_utc": (obs + timedelta(minutes=5)).isoformat(),
                        "averaging_window": "hourly",
                    }
                )

        # 刻意加上一筆在 as_of 之後才可取得的事後發布紀錄（測試防未來回放）
        as_of_dt = base_dt + timedelta(hours=179, minutes=20)
        origin_dt = as_of_dt.replace(minute=0, second=0, microsecond=0)
        future_avail_rec = {
            "source_id": "AQX_P_13",
            "station_id": "32",
            "pollutant": "PM2.5",
            "value_ug_m3": 99.9,
            "unit": "μg/m³",
            "quality_flag": "ok",
            "observed_at_utc": origin_dt.isoformat(),
            "published_at_utc": None,
            "retrieved_at_utc": (as_of_dt + timedelta(hours=4)).isoformat(),
            "available_at_utc": (as_of_dt + timedelta(hours=4)).isoformat(),
            "averaging_window": "hourly",
        }
        records.append(future_avail_rec)

        with SQLiteHourlyObservationStore(":memory:") as sqlite_store:
            res_sq = sqlite_store.upsert_observations(records)
            res_pg = self.store.upsert_observations(records)
            self.assertEqual(res_sq["inserted"], res_pg["inserted"])
            self.assertEqual(res_sq["rejected"], res_pg["rejected"])

            # 24 / 48 / 168h 融合查詢與 SLI 必須完全一致
            for win_h in (24, 48, 168):
                fused_sq = sqlite_store.get_fused_history("32", origin_at_utc=origin_dt, as_of_utc=as_of_dt, hours=win_h)
                fused_pg = self.store.get_fused_history("32", origin_at_utc=origin_dt, as_of_utc=as_of_dt, hours=win_h)
                self.assertEqual(fused_sq["observations"], fused_pg["observations"])
                self.assertEqual(fused_sq["quality"], fused_pg["quality"])
                self.assertEqual(fused_sq["source_breakdown"], fused_pg["source_breakdown"])
                self.assertEqual(fused_sq["conflict_log"], fused_pg["conflict_log"])

            sli_sq = sqlite_store.compute_freshness_sli("32", as_of_utc=as_of_dt, window_hours=24)
            sli_pg = self.store.compute_freshness_sli("32", as_of_utc=as_of_dt, window_hours=24)
            self.assertEqual(sli_sq, sli_pg)
            self.assertTrue(sli_pg["eligible_for_w3_ml"])

            # 驗證 future_avail_rec（99.9）絕對不可在 as_of_dt 被讀出
            last_row = [r for r in fused_pg["observations"] if r["observed_at_utc"] == origin_dt.isoformat()][0]
            self.assertNotEqual(last_row["value_ug_m3"], 99.9)
            self.assertEqual(last_row["source_id"], "AQX_P_432")

            # 168h 留存清理一致性
            cutoff = origin_dt - timedelta(hours=168)
            pruned_sq = sqlite_store.prune_older_than(cutoff)
            pruned_pg = self.store.prune_older_than(cutoff)
            self.assertEqual(pruned_sq, pruned_pg)
            self.assertGreater(pruned_pg, 0)

    def test_collector_and_fastapi_live_end_to_end_with_real_postgres(self) -> None:
        # 使用收集器連續寫入 8 小時官方 AQX_P_432 至真實 Postgres 16，並驗證 Ingest → SLI → Six-Station Readiness 門檻
        last_collect_report: dict[str, Any] = {}
        for h_off in range(8):
            obs_utc = datetime(2026, 12, 1, 7 + h_off, 0, tzinfo=UTC)
            taipei_str = (obs_utc + timedelta(hours=8)).strftime("%Y/%m/%d %H:%M:%S")
            payload = {
                "records": [
                    {
                        "siteid": sid,
                        "sitename": f"站{sid}",
                        "county": "臺中市",
                        "aqi": "110",
                        "pm2.5": str(21.0 + h_off),
                        "pm2.5_avg": "45",
                        "publishtime": taipei_str,
                    }
                    for sid in TAICHUNG_6_STATION_IDS
                ]
            }
            c_res = collect_aqx_p432_payload_once(payload, self.store, retrieved_at_utc=obs_utc + timedelta(minutes=10))
            self.assertEqual(c_res["upsert"]["inserted"], 6)
            last_collect_report = c_res
            if h_off == 0:
                # 初期第 1 小時：6/6 寫入成功且新鮮，但有效筆數 < 6 -> 必須誠實標記 blocked_warmup（不可冒充 ML 就緒）
                r_warm = evaluate_collector_readiness(c_res)
                self.assertEqual(r_warm["ingestion_status"], "passed")
                self.assertEqual(r_warm["ml_readiness_status"], "blocked_warmup")
                self.assertFalse(r_warm["ml_history_ready"])

        # 累計達 8 小時（>= 6 筆且牆鐘延遲 <= 2h）：6/6 全部達標
        r_ready = evaluate_collector_readiness(last_collect_report)
        self.assertEqual(r_ready["ingestion_status"], "passed")
        self.assertEqual(r_ready["ml_readiness_status"], "passed")
        self.assertTrue(r_ready["ml_history_ready"])
        self.assertEqual(r_ready["ready_station_count"], 6)

        # 透過 FastAPI /api/v1/history（live + real Postgres store）讀回純 AQX_P_432 來源
        now_dt = datetime(2026, 12, 1, 14, 25, 0, tzinfo=UTC)
        provider = LiveW1W3ToolProvider(hourly_store=self.store)
        svc = AirGuardAPIService(default_mode="live", live_provider=provider, hourly_store=self.store, now_fn=lambda: now_dt)
        client = TestClient(create_app(service=svc))

        r_hist = client.get("/api/v1/history?station_id=32&hours=24&mode=live")
        self.assertEqual(r_hist.status_code, 200, msg=r_hist.text)
        body = r_hist.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(len(body["observations"]), 8)
        self.assertEqual([s["source_id"] for s in body["sources"]], ["AQX_P_432"])

        # 範圍查詢同樣支援真實 Postgres store
        r_rng = client.get(
            "/api/v1/history?station_id=32&start_at=2026-12-01T10:00:00Z&end_at=2026-12-01T14:00:00Z&mode=live"
        )
        self.assertEqual(r_rng.status_code, 200, msg=r_rng.text)
        self.assertEqual(len(r_rng.json()["observations"]), 5)

        # 無法連線的 Postgres 埠 -> 確認 API 回傳 HTTP 503 且絕不洩漏密碼
        bad_pw = "DeadPortSecretPw_9911"
        dead_store = PostgresHourlyObservationStore(
            f"postgresql://airguard:{bad_pw}@127.0.0.1:59999/airguard_test?sslmode=disable",
            allow_insecure_local=True,
            connect_timeout_sec=1,
            max_retries=0,
            lazy_init=True,
        )
        dead_client = TestClient(
            create_app(
                service=AirGuardAPIService(
                    default_mode="live",
                    live_provider=LiveW1W3ToolProvider(hourly_store=dead_store),
                    hourly_store=dead_store,
                    now_fn=lambda: now_dt,
                )
            )
        )
        r_dead = dead_client.get("/api/v1/history?station_id=32&hours=24&mode=live")
        self.assertEqual(r_dead.status_code, 503)
        self.assertEqual(r_dead.json()["reason"], "hourly_store_connection_failed")
        self.assertNotIn(bad_pw, r_dead.text)

    def test_least_privilege_three_role_separation_on_real_postgres(self) -> None:
        """W6c2b2a Task C：於真實 PostgreSQL 16 驗證三組最小權限角色（Migrator / Collector / API Read-Only）權限邊界。"""
        parsed = urlsplit(TEST_PG_URL)
        host_port = f"{parsed.hostname}:{parsed.port or 5432}"
        coll_pw = "CollectorRolePw_CI_123"
        ro_pw = "ReaderRolePw_CI_456"

        def _setup_roles(conn: Any) -> None:
            with conn.cursor() as cur:
                # 冪等建立測試用最小權限角色
                cur.execute(
                    """
                    DO $$
                    BEGIN
                        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'airguard_collector_ci') THEN
                            CREATE ROLE airguard_collector_ci LOGIN PASSWORD 'CollectorRolePw_CI_123';
                        END IF;
                        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'airguard_reader_ci') THEN
                            CREATE ROLE airguard_reader_ci LOGIN PASSWORD 'ReaderRolePw_CI_456';
                        END IF;
                    END
                    $$;
                    """
                )
                cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
                cur.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM airguard_collector_ci, airguard_reader_ci")
                cur.execute("GRANT USAGE ON SCHEMA public TO airguard_collector_ci, airguard_reader_ci")
                # Collector 角色：可 SELECT/INSERT/DELETE 觀測與稽核表，無 CREATE/DROP DDL 權限
                cur.execute("GRANT SELECT, INSERT, DELETE ON TABLE hourly_pm25_observations TO airguard_collector_ci")
                cur.execute("GRANT SELECT, INSERT, DELETE ON TABLE hourly_ingest_audit TO airguard_collector_ci")
                cur.execute("GRANT SELECT ON TABLE hourly_store_schema_migrations TO airguard_collector_ci")
                cur.execute("GRANT USAGE, SELECT ON SEQUENCE hourly_pm25_observations_arrival_seq_seq TO airguard_collector_ci")
                cur.execute("GRANT USAGE, SELECT ON SEQUENCE hourly_ingest_audit_audit_id_seq TO airguard_collector_ci")
                # API Reader 角色：僅可 SELECT 觀測與遷移表，不可 INSERT/DELETE 或存取稽核表／DDL
                cur.execute("GRANT SELECT ON TABLE hourly_pm25_observations TO airguard_reader_ci")
                cur.execute("GRANT SELECT ON TABLE hourly_store_schema_migrations TO airguard_reader_ci")

        self.store._run_with_connection(_setup_roles, transactional=True)

        coll_dsn = urlunsplit(("postgresql", f"airguard_collector_ci:{coll_pw}@{host_port}", parsed.path, parsed.query, ""))
        ro_dsn = urlunsplit(("postgresql", f"airguard_reader_ci:{ro_pw}@{host_port}", parsed.path, parsed.query, ""))

        coll_store = PostgresHourlyObservationStore(coll_dsn, allow_insecure_local=True, lazy_init=True, auto_migrate=False)
        ro_store = PostgresHourlyObservationStore(ro_dsn, allow_insecure_local=True, lazy_init=True, auto_migrate=False)
        try:
            obs_dt = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
            rec = {
                "source_id": "AQX_P_432",
                "station_id": "32",
                "pollutant": "PM2.5",
                "value_ug_m3": 23.5,
                "unit": "μg/m³",
                "quality_flag": "ok",
                "observed_at_utc": obs_dt.isoformat(),
                "published_at_utc": obs_dt.isoformat(),
                "retrieved_at_utc": (obs_dt + timedelta(minutes=5)).isoformat(),
                "available_at_utc": (obs_dt + timedelta(minutes=5)).isoformat(),
                "averaging_window": "hourly",
            }
            # 1) Collector 角色（auto_migrate=False）：可正常寫入、使用 pg_advisory_xact_lock 與清理，但無法執行 DDL
            up = coll_store.upsert_observations([rec])
            self.assertEqual(up["inserted"], 1)
            self.assertEqual(coll_store.prune_older_than(datetime(2020, 1, 1, tzinfo=UTC)), 0)
            self.assertEqual(coll_store.prune_audit_older_than(datetime(2020, 1, 1, tzinfo=UTC)), 0)

            # Collector 嘗試執行未授權建表 DDL 必須遭 PostgreSQL 拒絕
            def _try_ddl(conn: Any) -> None:
                with conn.cursor() as cur:
                    cur.execute("CREATE TABLE unauthorized_ddl_test (id INT)")

            with self.assertRaises(HourlyStoreUnavailableError) as cm_ddl:
                coll_store._run_with_connection(_try_ddl, transactional=True)
            self.assertNotIn(coll_pw, str(cm_ddl.exception))

            # 2) API Read-Only 角色（auto_migrate=False）：可正常查詢觀測與計算 SLI，但 INSERT／DELETE／讀稽核表皆遭拒且不洩露密碼
            rows = ro_store.query_observations("32", start_at_utc=obs_dt, end_at_utc=obs_dt)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["value_ug_m3"], 23.5)
            sli = ro_store.compute_freshness_sli("32", as_of_utc=obs_dt + timedelta(minutes=10))
            self.assertEqual(sli["valid_count"], 1)

            with self.assertRaises(HourlyStoreUnavailableError) as cm_ins:
                ro_store.upsert_observations([rec])
            self.assertNotIn(ro_pw, str(cm_ins.exception))

            with self.assertRaises(HourlyStoreUnavailableError) as cm_del:
                ro_store.prune_older_than(datetime(2020, 1, 1, tzinfo=UTC))
            self.assertNotIn(ro_pw, str(cm_del.exception))

            with self.assertRaises(HourlyStoreUnavailableError) as cm_aud:
                ro_store.get_audit_log(limit=10)
            self.assertNotIn(ro_pw, str(cm_aud.exception))
        finally:
            coll_store.close()
            ro_store.close()

    def test_g3_six_station_42_feature_readiness_idempotency_and_retention_on_real_postgres(self) -> None:
        """W6-RealML-G3：於真實 PostgreSQL 16 驗證六站 warmup → 6h+ → 169h 42 維因果特徵就緒、冪等重收與 168h/30d 清理。"""
        origin = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
        as_of = origin + timedelta(minutes=20)

        def _snap(obs_utc: datetime, val: float) -> dict[str, Any]:
            taipei = (obs_utc + timedelta(hours=8)).strftime("%Y/%m/%d %H:%M:%S")
            return {
                "records": [
                    {
                        "siteid": sid,
                        "sitename": f"站{sid}",
                        "county": "臺中市",
                        "aqi": "120",
                        "pm2.5": f"{val:.1f}",
                        "pm2.5_avg": "65.0",
                        "publishtime": taipei,
                    }
                    for sid in TAICHUNG_6_STATION_IDS
                ]
            }

        # 1) 初期 3 小時（< 6 筆）-> blocked_warmup
        for h_back in (2, 1, 0):
            obs = origin - timedelta(hours=h_back)
            r = collect_aqx_p432_payload_once(_snap(obs, 19.0 + h_back), self.store, retrieved_at_utc=obs + timedelta(minutes=10))
            self.assertEqual(r["upsert"]["inserted"], 6)
        v_warm = assess_six_station_42_feature_readiness(self.store, as_of_utc=as_of)
        self.assertEqual(v_warm["overall_status"], "blocked_warmup")
        self.assertFalse(v_warm["all_stations_42_features_ready"])

        # 2) 重複收集同一時槽 -> 完全冪等去重（inserted=0, deduplicated=6）
        dup = collect_aqx_p432_payload_once(_snap(origin, 19.0), self.store, retrieved_at_utc=origin + timedelta(minutes=15))
        self.assertEqual(dup["upsert"]["inserted"], 0)
        self.assertEqual(dup["upsert"]["deduplicated"], 6)

        # 3) 補滿 8 小時 -> ready_with_missing_long_lags（缺 lag_48h/lag_168h，不補 0 不前向填補）
        for h_back in (7, 6, 5, 4, 3):
            obs = origin - timedelta(hours=h_back)
            collect_aqx_p432_payload_once(_snap(obs, 20.0 + h_back), self.store, retrieved_at_utc=obs + timedelta(minutes=10))
        v_short = assess_six_station_42_feature_readiness(self.store, as_of_utc=as_of)
        self.assertEqual(v_short["overall_status"], "ready_with_missing_long_lags")
        self.assertTrue(v_short["all_stations_42_features_ready"])
        self.assertEqual(v_short["per_station"]["32"]["long_lags_missing"], [48, 168])

        # 4) 補齊 lag_12h/24h/48h/168h + 過舊 lag_169h/200h 資料 -> 驗證 12:20/12:59 非整點收集與回補之 168h 整點對齊清理
        backfill_rows = []
        for sid in TAICHUNG_6_STATION_IDS:
            for h_back in (12, 24, 48, 168, 169, 200):
                obs = origin - timedelta(hours=h_back)
                backfill_rows.append(
                    {
                        "source_id": "AQX_P_13",
                        "station_id": sid,
                        "pollutant": "PM2.5",
                        "value_ug_m3": 23.0,
                        "unit": "μg/m³",
                        "quality_flag": "ok",
                        "observed_at_utc": obs.isoformat(),
                        "published_at_utc": obs.isoformat(),
                        "retrieved_at_utc": (obs + timedelta(hours=1)).isoformat(),
                        "available_at_utc": (obs + timedelta(hours=1)).isoformat(),
                        "averaging_window": "hourly",
                    }
                )
        self.store.upsert_observations(backfill_rows)

        # 5) 於非整點 14:20 UTC 透過 collect_aqx_p432_payload_once 執行 168h 清理 + 30d 稽核清理：
        #    必須刪除 lag_169h 與 lag_200h（6×2=12 列），並完整保留 lag_168h 使 6/6 站維持 ready_full_lags
        res_off20 = collect_aqx_p432_payload_once(
            _snap(origin, 19.0),
            self.store,
            retrieved_at_utc=origin + timedelta(minutes=20),
            prune_retention_hours=168,
            prune_audit_retention_days=30,
        )
        self.assertEqual(res_off20["observation_prune_cutoff_utc"], (origin - timedelta(hours=168)).isoformat())
        self.assertEqual(res_off20["pruned_rows"], 12)
        self.assertEqual(res_off20["pruned_audit_rows"], 0)

        v_full_20 = assess_six_station_42_feature_readiness(self.store, as_of_utc=origin + timedelta(minutes=20))
        self.assertEqual(v_full_20["overall_status"], "ready_full_lags")
        self.assertTrue(v_full_20["all_stations_full_169h_lags_ready"])
        self.assertEqual(v_full_20["per_station"]["32"]["feature_coverage_ratio"], 1.0)
        self.assertFalse(v_full_20["forward_fill_used"])
        self.assertFalse(v_full_20["missing_filled_with_zero"])

        # 6) 再補入 lag_169h 並於非整點 14:59 UTC 透過 backfill_aqx_p13_payload_once 執行 168h 清理：
        #    驗證兩來源契約一致（僅刪 lag_169h，lag_168h 存活，且 14:59 寫入紀錄在 14:20 回放不可見）
        self.store.upsert_observations(
            [
                {
                    "source_id": "AQX_P_13",
                    "station_id": sid,
                    "pollutant": "PM2.5",
                    "value_ug_m3": 18.5,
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
        ret_59 = origin + timedelta(minutes=59)
        p13_bf = {
            "records": [
                {
                    "SiteId": "32",
                    "SiteName": "西屯",
                    "ItemEngName": "PM2.5",
                    "ItemUnit": "μg/m3",
                    "MonitorDate": "2026-12-09",
                    "MonitorValue00": "26.0",
                }
            ]
        }
        res_off59 = backfill_aqx_p13_payload_once(
            p13_bf,
            self.store,
            retrieved_at_utc=ret_59,
            prune_retention_hours=168,
            prune_audit_retention_days=30,
        )
        self.assertEqual(res_off59["observation_prune_cutoff_utc"], (origin - timedelta(hours=168)).isoformat())
        self.assertEqual(res_off59["pruned_rows"], 6)
        v_full_59 = assess_six_station_42_feature_readiness(self.store, as_of_utc=ret_59)
        self.assertEqual(v_full_59["overall_status"], "ready_full_lags")
        self.assertTrue(v_full_59["all_stations_full_169h_lags_ready"])

        # 驗證 as_of_utc 因果界線：14:59 寫入紀錄在 14:20 回放中不可見
        asof_rows = self.store.query_observations(
            "32",
            start_at_utc=datetime(2026, 12, 8, 0, 0, tzinfo=UTC),
            end_at_utc=origin,
            as_of_utc=origin + timedelta(minutes=20),
        )
        self.assertTrue(all(r["available_at_utc"] <= (origin + timedelta(minutes=20)).isoformat() for r in asof_rows))


if __name__ == "__main__":
    unittest.main()
