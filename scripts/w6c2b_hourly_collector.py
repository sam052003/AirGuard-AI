#!/usr/bin/env python3
"""W6c2b1｜單次執行官方 `AQX_P_432` 逐時 PM2.5 收集與 `AQX_P_13` 回補 CLI（無自動排程）。

支援模式：
- `--mode collect-once --input-json <path>`：離線 Fixture 驗證 `AQX_P_432` 逐時 PM2.5 收集。
- `--mode backfill-p13 --input-json <path>`：離線 Fixture 驗證 `AQX_P_13` 日更歷史回補。
- `--mode collect-once --live`：手動單次呼叫環境部正式 `AQX_P_432`（需由負責人於本機／受控環境設定 `MOENV_API_KEY`，CI 絕不自動執行）。

嚴格限制：
- 絕不啟動背景排程、Cron 或任何未經授權的長期收集服務。
- 絕不於 stdout／stderr 輸出 API Key 或資料庫連線密碼。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from airguard.hourly_collector import (  # noqa: E402
    DEFAULT_MAX_P432_SNAPSHOT_AGE_HOURS,
    DEFAULT_P488_LIMIT_PER_STATION,
    assess_six_station_42_feature_readiness,
    backfill_aqx_p13_payload_once,
    backfill_aqx_p488_live_once,
    backfill_aqx_p488_payload_once,
    collect_aqx_p432_live_once,
    collect_aqx_p432_payload_once,
    evaluate_collector_readiness,
    make_store_from_cli_args,
)
from airguard.hourly_store import HourlyStoreUnavailableError  # noqa: E402
from airguard.moenv import UTC, DataError, FetchError  # noqa: E402


_SAFE_HOURLY_STORE_REASON_ALLOWLIST: frozenset[str] = frozenset(
    {
        "hourly_store_invalid_dsn",
        "hourly_store_insecure_tls_rejected",
        "hourly_store_driver_missing",
        "hourly_store_closed",
        "hourly_store_timeout",
        "hourly_store_connection_failed",
        "hourly_store_query_failed",
        "hourly_store_unavailable",
    }
)


def _format_safe_cli_error(exc: Exception) -> str:
    """僅輸出錯誤類別與固定白名單安全錯誤碼，絕不將原始資料庫／系統例外字串（可能含主機、路徑或連線片段）印至 CI Logs。"""
    if isinstance(exc, HourlyStoreUnavailableError):
        raw_reason = str(exc.reason or "").strip()
        safe_reason = raw_reason if raw_reason in _SAFE_HOURLY_STORE_REASON_ALLOWLIST else "hourly_store_unavailable"
        return f"ERROR: HourlyStoreUnavailableError:{safe_reason}"
    if isinstance(exc, FetchError):
        return "ERROR: FetchError:upstream_fetch_failed"
    if isinstance(exc, DataError):
        return "ERROR: DataError:upstream_payload_invalid"
    if isinstance(exc, json.JSONDecodeError):
        return "ERROR: JSONDecodeError:invalid_json_input"
    if isinstance(exc, OSError):
        return "ERROR: OSError:io_or_network_error"
    if isinstance(exc, ValueError):
        return "ERROR: ValueError:invalid_cli_or_contract_argument"
    return f"ERROR: {type(exc).__name__}:collector_execution_failed"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard W6c2b1｜單次執行官方 AQX_P_432 逐時 PM2.5 收集／AQX_P_13 回補工具（無排程）"
    )
    parser.add_argument(
        "--mode",
        choices=("collect-once", "backfill-p13", "backfill-p488", "verify-readiness", "verify-42-features"),
        default="collect-once",
        help="collect-once：單次收集 AQX_P_432；backfill-p13：單次離線回補 AQX_P_13；backfill-p488：單次回補官方 AQX_P_488 逐時 PM2.5；verify-readiness：驗證收集摘要；verify-42-features：直接從資料庫實測六站 42 維因果特徵就緒度",
    )
    parser.add_argument("--as-of-utc", default=None, help="verify-42-features 模式之基準時間 ISO-8601（省略時使用當前 UTC）")
    parser.add_argument("--readiness-input-json", default=None, help="verify-readiness 模式之收集摘要 JSON 檔路徑")
    parser.add_argument(
        "--allow-warmup-exit-zero",
        action="store_true",
        help="verify-readiness 模式：僅於初期 6 小時歷史累積期間允許 blocked_warmup 回傳退出碼 0（仍明示 ml_history_ready=false）",
    )
    parser.add_argument("--sqlite-path", default=None, help="本機／CI 離線 SQLite 路徑（不可作 Production 持久庫）")
    parser.add_argument(
        "--postgres-dsn-env",
        default=None,
        help="由指定環境變數讀取 PostgreSQL DSN（避免將密碼寫入命令列參數）",
    )
    parser.add_argument(
        "--allow-insecure-local-postgres",
        action="store_true",
        help="僅供本機／GitHub Actions 暫時性 127.0.0.1 Postgres 容器測試停用 TLS",
    )
    parser.add_argument("--input-json", default=None, help="離線 JSON Fixture 路徑（預設與 CI 模式）")
    parser.add_argument("--live", action="store_true", help="明確請求單次呼叫環境部正式 API（需設定 MOENV_API_KEY）")
    parser.add_argument("--retrieved-at-utc", default=None, help="離線測試用之明確含時區取得時間 ISO-8601")
    parser.add_argument(
        "--stations",
        default=None,
        help="逗號分隔測站 ID（預設臺中六站 28,29,30,31,32,88）",
    )
    parser.add_argument(
        "--max-snapshot-age-hours",
        type=float,
        default=DEFAULT_MAX_P432_SNAPSHOT_AGE_HOURS,
        help="AQX_P_432 快照最大允許延遲小時數（預設 2.0；負值表示停用此上限）",
    )
    parser.add_argument(
        "--prune-retention-hours",
        type=int,
        default=None,
        help="選填：清理超過 N 小時之舊觀測（須 >= 168；正式排程建議設為 168）",
    )
    parser.add_argument(
        "--prune-audit-retention-days",
        type=int,
        default=None,
        help="選填：清理超過 N 天之舊稽核紀錄（須 >= 7；正式排程建議設為 30）",
    )
    parser.add_argument(
        "--p488-limit-per-station",
        type=int,
        default=DEFAULT_P488_LIMIT_PER_STATION,
        help="backfill-p488 --live 每站最多擷取之官方 AQX_P_488 筆數（預設 168，上限 200）",
    )
    parser.add_argument("--json-out", default=None, help="選填：將摘要 JSON 寫入指定檔案")
    args = parser.parse_args(argv)

    station_list = [s.strip() for s in args.stations.split(",") if s.strip()] if args.stations else None

    if args.mode == "verify-readiness":
        if not args.readiness_input_json:
            print("ERROR: verify-readiness 模式必須提供 --readiness-input-json", file=sys.stderr)
            return 2
        try:
            raw_rep = json.loads(Path(args.readiness_input_json).read_text(encoding="utf-8"))
            verdict = evaluate_collector_readiness(
                raw_rep,
                expected_stations=station_list or ("28", "29", "30", "31", "32", "88"),
            )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(_format_safe_cli_error(exc), file=sys.stderr)
            return 1
        text = json.dumps(verdict, ensure_ascii=False, indent=2)
        if args.json_out:
            out_p = Path(args.json_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(text + "\n", encoding="utf-8")
        print(text)
        if verdict["ml_readiness_status"] == "passed" and verdict["ingestion_status"] == "passed":
            return 0
        if verdict["ml_readiness_status"] == "blocked_warmup" and verdict["ingestion_status"] == "passed":
            return 0 if args.allow_warmup_exit_zero else 2
        return 1

    if args.mode == "verify-42-features":
        postgres_dsn_42: str | None = None
        if args.postgres_dsn_env:
            postgres_dsn_42 = str(os.environ.get(args.postgres_dsn_env) or "").strip()
            if not postgres_dsn_42:
                print(f"ERROR: 環境變數 {args.postgres_dsn_env} 未設定或為空", file=sys.stderr)
                return 2
        as_of_arg = args.as_of_utc or datetime.now(UTC).isoformat()
        store_42 = None
        try:
            store_42 = make_store_from_cli_args(
                sqlite_path=args.sqlite_path,
                postgres_dsn=postgres_dsn_42,
                allow_insecure_local_postgres=bool(args.allow_insecure_local_postgres),
            )
            verdict_42 = assess_six_station_42_feature_readiness(
                store_42,
                as_of_utc=as_of_arg,
                station_ids=station_list or ("28", "29", "30", "31", "32", "88"),
                max_observation_age_hours=(
                    DEFAULT_MAX_P432_SNAPSHOT_AGE_HOURS
                    if args.max_snapshot_age_hours < 0
                    else float(args.max_snapshot_age_hours)
                ),
            )
        except (HourlyStoreUnavailableError, ValueError, OSError) as exc:
            print(_format_safe_cli_error(exc), file=sys.stderr)
            return 1
        finally:
            if store_42 is not None and hasattr(store_42, "close"):
                try:
                    store_42.close()
                except Exception:
                    pass
        text_42 = json.dumps(verdict_42, ensure_ascii=False, indent=2)
        if args.json_out:
            out_p = Path(args.json_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(text_42 + "\n", encoding="utf-8")
        print(text_42)
        if verdict_42["all_stations_42_features_ready"]:
            return 0
        if verdict_42["overall_status"] == "blocked_warmup":
            return 0 if args.allow_warmup_exit_zero else 2
        return 1

    if bool(args.input_json) == bool(args.live):
        print("ERROR: 必須且僅能擇一指定 --input-json（離線）或 --live（手動單次官方 API）", file=sys.stderr)
        return 2
    if args.mode == "backfill-p13" and args.live:
        print("ERROR: backfill-p13 僅支援透過已下載驗證之 --input-json 離線批次寫入", file=sys.stderr)
        return 2

    postgres_dsn: str | None = None
    if args.postgres_dsn_env:
        postgres_dsn = str(os.environ.get(args.postgres_dsn_env) or "").strip()
        if not postgres_dsn:
            print(f"ERROR: 環境變數 {args.postgres_dsn_env} 未設定或為空", file=sys.stderr)
            return 2

    max_age = None if args.max_snapshot_age_hours < 0 else float(args.max_snapshot_age_hours)

    store = None
    try:
        store = make_store_from_cli_args(
            sqlite_path=args.sqlite_path,
            postgres_dsn=postgres_dsn,
            allow_insecure_local_postgres=bool(args.allow_insecure_local_postgres),
        )
        if args.mode == "collect-once":
            if args.live:
                report = collect_aqx_p432_live_once(
                    store,
                    station_ids=station_list,
                    max_snapshot_age_hours=max_age,
                    prune_retention_hours=args.prune_retention_hours,
                    prune_audit_retention_days=args.prune_audit_retention_days,
                )
            else:
                payload = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
                report = collect_aqx_p432_payload_once(
                    payload,
                    store,
                    retrieved_at_utc=args.retrieved_at_utc,
                    station_ids=station_list,
                    max_snapshot_age_hours=max_age,
                    prune_retention_hours=args.prune_retention_hours,
                    prune_audit_retention_days=args.prune_audit_retention_days,
                    is_live_api=False,
                )
        elif args.mode == "backfill-p488":
            if args.live:
                report = backfill_aqx_p488_live_once(
                    store,
                    station_ids=station_list,
                    limit_per_station=int(args.p488_limit_per_station),
                    prune_retention_hours=args.prune_retention_hours,
                    prune_audit_retention_days=args.prune_audit_retention_days,
                )
            else:
                payload = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
                report = backfill_aqx_p488_payload_once(
                    payload,
                    store,
                    retrieved_at_utc=args.retrieved_at_utc,
                    station_ids=station_list,
                    prune_retention_hours=args.prune_retention_hours,
                    prune_audit_retention_days=args.prune_audit_retention_days,
                    is_live_api=False,
                )
        else:
            payload = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
            report = backfill_aqx_p13_payload_once(
                payload,
                store,
                retrieved_at_utc=args.retrieved_at_utc,
                station_ids=station_list,
                prune_retention_hours=args.prune_retention_hours,
                prune_audit_retention_days=args.prune_audit_retention_days,
                is_live_api=False,
            )
    except (HourlyStoreUnavailableError, DataError, FetchError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(_format_safe_cli_error(exc), file=sys.stderr)
        return 1
    finally:
        if store is not None and hasattr(store, "close"):
            try:
                store.close()
            except Exception:
                pass

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
