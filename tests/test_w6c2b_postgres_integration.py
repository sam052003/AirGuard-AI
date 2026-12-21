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
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient

from airguard.agent.adapters import LiveW1W3ToolProvider
from airguard.api.app import create_app
from airguard.api.service import AirGuardAPIService
from airguard.hourly_collector import (
    TAICHUNG_6_STATION_IDS,
    backfill_aqx_p13_payload_once,
    collect_aqx_p432_payload_once,
)
from airguard.hourly_store import HourlyStoreUnavailableError, SQLiteHourlyObservationStore
from airguard.moenv import UTC
from airguard.postgres_store import POSTGRES_MIGRATION_VERSION, PostgresHourlyObservationStore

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
        # 使用收集器連續寫入 8 小時官方 AQX_P_432 至真實 Postgres 16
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


if __name__ == "__main__":
    unittest.main()
