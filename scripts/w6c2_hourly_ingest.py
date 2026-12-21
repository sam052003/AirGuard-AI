#!/usr/bin/env python3
"""W6c2a｜離線單次逐時 PM2.5 寫入與 SLI 檢查 CLI（無排程、無外網、僅操作指定 SQLite 檔）。

用途：
- 供本機／CI 以離線 JSON Fixture 驗證 `SQLiteHourlyObservationStore` 之冪等寫入、來源驗證、
  `as_of` 因果融合與新鮮度 SLI（`freshness_lag_hours`、`completeness_ratio`、`eligible_for_w3_ml`）。
- 嚴格不建立任何雲端資料庫、Cron 排程或背景常駐收集程序。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from airguard.hourly_store import (  # noqa: E402
    DEFAULT_RETENTION_HOURS,
    HOURLY_STORE_SCHEMA_VERSION,
    SQLiteHourlyObservationStore,
)
from airguard.live_history import _parse_explicit_utc  # noqa: E402
from airguard.moenv import UTC  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AirGuard W6c2a｜離線單次逐時 PM2.5 寫入與 SLI 工具")
    parser.add_argument("--db-path", required=True, help="本機 SQLite 檔案路徑（不可作為 Vercel Production 持久庫）")
    parser.add_argument("--input-json", required=True, help="包含逐時觀測陣列或 {records: [...]} 之離線 JSON 檔")
    parser.add_argument("--station-id", default=None, help="選填：寫入後計算該測站之新鮮度 SLI")
    parser.add_argument("--as-of-utc", default=None, help="選填：SLI 基準時間（含時區 ISO-8601）")
    parser.add_argument("--prune-retention-hours", type=int, default=None, help="選填：清理超過 N 小時之舊觀測（建議 >=168）")
    parser.add_argument("--ingest-version", default=HOURLY_STORE_SCHEMA_VERSION)
    args = parser.parse_args(argv)

    try:
        payload = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
        records = payload["records"] if isinstance(payload, dict) and "records" in payload else payload
        if not isinstance(records, list):
            raise ValueError("輸入 JSON 必須為陣列或含 records 陣列之物件")

        with SQLiteHourlyObservationStore(args.db_path) as store:
            upsert_res = store.upsert_observations(records, ingest_version=args.ingest_version)
            pruned = 0
            as_of_dt = (
                _parse_explicit_utc(args.as_of_utc, field_name="as_of_utc")
                if args.as_of_utc
                else datetime.now(UTC)
            )
            if args.prune_retention_hours is not None:
                if args.prune_retention_hours < DEFAULT_RETENTION_HOURS:
                    raise ValueError(f"retention 不可低於 {DEFAULT_RETENTION_HOURS} 小時")
                pruned = store.prune_older_than(as_of_dt - timedelta(hours=args.prune_retention_hours))
            sli = (
                store.compute_freshness_sli(args.station_id, as_of_utc=as_of_dt)
                if args.station_id
                else None
            )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "upsert": upsert_res,
                "pruned_rows": pruned,
                "freshness_sli": sli,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
