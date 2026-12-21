"""W6c2b1｜單次執行官方 `AQX_P_432` 逐時 PM2.5 收集與 `AQX_P_13` 歷史回補核心模組。

安全與資料契約邊界：
- 嚴格重用 W1 `MOENVClient`、`parse_aqi()`、`parse_hourly_pm25()` 與 W6c1 `aqi_record_to_hourly_pm25_observation()`，
  絕不自寫第二套不一致 parser。
- 僅擷取官方臺中六站（`28, 29, 30, 31, 32, 88`）之當小時 `observed_pm25_ug_m3`（`averaging_window="hourly"`）；
  **嚴禁將 `official_aqi` 或 `pm25_moving_avg_ug_m3`（移動平均）替代逐時 PM2.5 觀測**。
- 嚴格排除未來發布時間（`published_at_utc > retrieved_at_utc`）、過期 `AQX_P_432` 快照（預設超過 2.0h）、
  非整點發布時間、非法單位（如 `ppm`/`ppb`）、以及矛盾因果時間戳；同槽異值重送則透過 `HourlyObservationStore`
  保留於稽核表並在融合推論時依 `flag_invalid` 降級為 `invalid`（`value_ug_m3=None`，絕不補 0）。
- **無自動排程**：本模組僅提供單次執行函式（`collect_aqx_p432_payload_once`、`collect_aqx_p432_live_once`、
  `backfill_aqx_p13_payload_once`），絕不啟動背景常駐程式或未經負責人核准之 Cron。
"""
from __future__ import annotations

import math
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .hourly_store import (
    DEFAULT_AUDIT_RETENTION_DAYS,
    DEFAULT_RETENTION_HOURS,
    HOURLY_STORE_SCHEMA_VERSION,
    HourlyObservationStore,
    MAX_OBSERVATION_AGE_HOURS,
    MIN_AUDIT_RETENTION_DAYS,
    MIN_VALID_HISTORY_24H,
)
from .live_history import _parse_explicit_utc, aqi_record_to_hourly_pm25_observation
from .moenv import (
    MAX_VALID_PM25_UG_M3,
    MOENVClient,
    UTC,
    VALID_PM25_UNITS,
    DataError,
    FetchError,
    parse_aqi,
    parse_hourly_pm25,
    validate_max_valid_pm25,
    validate_station_id,
)

TAICHUNG_6_STATION_IDS: tuple[str, ...] = ("28", "29", "30", "31", "32", "88")
COLLECTOR_SCHEMA_VERSION = "w6c2b.hourly_collector.v1"
DEFAULT_P432_INGEST_VERSION = "w6c2b.collector.p432.v1"
DEFAULT_P13_INGEST_VERSION = "w6c2b.collector.p13.v1"
DEFAULT_MAX_P432_SNAPSHOT_AGE_HOURS = float(MAX_OBSERVATION_AGE_HOURS)


def _normalize_target_stations(station_ids: Sequence[str] | None) -> tuple[str, ...]:
    if not station_ids:
        return TAICHUNG_6_STATION_IDS
    out: list[str] = []
    seen: set[str] = set()
    for raw in station_ids:
        sid = validate_station_id(str(raw))
        if sid not in seen:
            seen.add(sid)
            out.append(sid)
    if not out:
        raise ValueError("target station_ids 不可為空")
    return tuple(out)


def _validate_optional_raw_unit(raw_item: Mapping[str, Any]) -> str | None:
    """若原始 AQX_P_432 紀錄額外附帶單位欄位，必須符合 μg/m³ 白名單（防止錯誤單位混入）。"""
    lowered = {str(k).strip().lower(): v for k, v in raw_item.items()}
    for key in ("pm2.5_unit", "pm25_unit", "itemunit", "unit"):
        raw_u = lowered.get(key)
        if raw_u is not None and str(raw_u).strip():
            norm_u = str(raw_u).strip().replace(" ", "")
            if norm_u not in VALID_PM25_UNITS:
                return f"invalid_unit:{norm_u}"
    raw_win = lowered.get("averaging_window")
    if raw_win is not None and str(raw_win).strip().lower() != "hourly":
        return f"invalid_averaging_window:{raw_win}"
    return None


def _extract_raw_records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, Mapping) and isinstance(payload.get("records"), list):
        items = payload["records"]
    else:
        raise DataError("輸入 payload 必須為紀錄陣列或包含 records 陣列之物件")
    if not all(isinstance(x, Mapping) for x in items):
        raise DataError("records 中包含非物件項目")
    return [dict(x) for x in items]


def collect_aqx_p432_payload_once(
    payload: Any,
    store: HourlyObservationStore,
    *,
    retrieved_at_utc: datetime | str | None = None,
    station_ids: Sequence[str] | None = None,
    max_snapshot_age_hours: float | None = DEFAULT_MAX_P432_SNAPSHOT_AGE_HOURS,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    ingest_version: str = DEFAULT_P432_INGEST_VERSION,
    prune_retention_hours: int | None = None,
    prune_audit_retention_days: int | None = None,
    is_live_api: bool = False,
) -> dict[str, Any]:
    """單次解析並將官方 `AQX_P_432` 快照寫入 `HourlyObservationStore`（離線 Fixture 與 Live 共用）。"""
    targets = _normalize_target_stations(station_ids)
    target_set = set(targets)
    max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)
    if prune_retention_hours is not None and (
        isinstance(prune_retention_hours, bool) or int(prune_retention_hours) < DEFAULT_RETENTION_HOURS
    ):
        raise ValueError(f"prune_retention_hours 不可低於 {DEFAULT_RETENTION_HOURS} 小時")
    if prune_audit_retention_days is not None and (
        isinstance(prune_audit_retention_days, bool) or int(prune_audit_retention_days) < MIN_AUDIT_RETENTION_DAYS
    ):
        raise ValueError(f"prune_audit_retention_days 不可低於 {MIN_AUDIT_RETENTION_DAYS} 天")
    if max_snapshot_age_hours is not None:
        if (
            isinstance(max_snapshot_age_hours, bool)
            or not isinstance(max_snapshot_age_hours, (int, float))
            or not math.isfinite(float(max_snapshot_age_hours))
            or float(max_snapshot_age_hours) < 0.0
        ):
            raise ValueError("max_snapshot_age_hours 必須為非負有限數值或 None")
        max_age_h: float | None = float(max_snapshot_age_hours)
    else:
        max_age_h = None

    ret_dt = (
        _parse_explicit_utc(retrieved_at_utc, field_name="retrieved_at_utc")
        if retrieved_at_utc is not None
        else datetime.now(UTC)
    )

    raw_items = _extract_raw_records(payload)
    ignored_other_stations = 0
    rejected_pre_store: list[dict[str, Any]] = []
    valid_records_to_upsert: list[dict[str, Any]] = []

    for idx, raw_item in enumerate(raw_items):
        lowered = {str(k).strip().lower(): v for k, v in raw_item.items()}
        raw_sid = str(lowered.get("siteid") or "").strip()
        if not raw_sid:
            rejected_pre_store.append({"index": idx, "station_id": None, "reason": "missing_site_id"})
            continue
        if raw_sid not in target_set:
            ignored_other_stations += 1
            continue

        unit_err = _validate_optional_raw_unit(raw_item)
        if unit_err is not None:
            rejected_pre_store.append({"index": idx, "station_id": raw_sid, "reason": unit_err})
            continue

        try:
            parsed_list = parse_aqi(
                [raw_item],
                fetched_at=ret_dt,
                station_id=raw_sid,
                max_valid_pm25_ug_m3=max_pm25,
            )
        except (DataError, ValueError) as exc:
            rejected_pre_store.append({"index": idx, "station_id": raw_sid, "reason": f"parse_aqi_failed:{type(exc).__name__}"})
            continue
        if not parsed_list:
            rejected_pre_store.append({"index": idx, "station_id": raw_sid, "reason": "station_filtered_out"})
            continue

        parsed_rec = parsed_list[0]
        if not parsed_rec.get("published_at_utc"):
            rejected_pre_store.append({"index": idx, "station_id": raw_sid, "reason": "missing_published_at_utc"})
            continue

        try:
            pub_dt = _parse_explicit_utc(parsed_rec["published_at_utc"], field_name="published_at_utc")
        except ValueError:
            rejected_pre_store.append({"index": idx, "station_id": raw_sid, "reason": "invalid_published_at_utc"})
            continue

        # 嚴格阻擋未來發布時間（不可寫入尚未發生的未來時槽）
        if pub_dt > ret_dt:
            rejected_pre_store.append(
                {
                    "index": idx,
                    "station_id": raw_sid,
                    "observed_at_utc": pub_dt.isoformat(),
                    "reason": "future_published_timestamp_rejected",
                }
            )
            continue

        # 嚴格阻擋過期 AQX_P_432 快照（超過新鮮度門檻不誤寫為即時最新觀測）
        age_hours = (ret_dt - pub_dt).total_seconds() / 3600.0
        if max_age_h is not None and age_hours > max_age_h + 1e-6:
            rejected_pre_store.append(
                {
                    "index": idx,
                    "station_id": raw_sid,
                    "observed_at_utc": pub_dt.isoformat(),
                    "snapshot_age_hours": round(age_hours, 3),
                    "reason": "stale_p432_snapshot_rejected",
                }
            )
            continue

        # 嚴格轉換為單一逐時 PM2.5 槽位（絕不使用 official_aqi 或 pm25_moving_avg_ug_m3）
        try:
            hourly_obs = aqi_record_to_hourly_pm25_observation(
                parsed_rec,
                retrieved_at_utc=ret_dt,
                max_valid_pm25_ug_m3=max_pm25,
            )
        except ValueError as exc:
            rejected_pre_store.append({"index": idx, "station_id": raw_sid, "reason": f"hourly_conversion_rejected:{exc}"})
            continue

        valid_records_to_upsert.append(hourly_obs)

    upsert_res = store.upsert_observations(
        valid_records_to_upsert,
        ingest_version=ingest_version,
        max_valid_pm25_ug_m3=max_pm25,
    )

    pruned_rows = (
        store.prune_older_than(ret_dt - timedelta(hours=int(prune_retention_hours)))
        if prune_retention_hours is not None
        else 0
    )
    pruned_audit_rows = (
        store.prune_audit_older_than(ret_dt - timedelta(days=int(prune_audit_retention_days)))
        if prune_audit_retention_days is not None
        else 0
    )

    per_station_sli = {
        sid: store.compute_freshness_sli(sid, as_of_utc=ret_dt)
        for sid in targets
    }
    eligible_count = sum(1 for s in per_station_sli.values() if s.get("eligible_for_w3_ml"))

    return {
        "schema_version": COLLECTOR_SCHEMA_VERSION,
        "source_id": "AQX_P_432",
        "mode": "live_api" if is_live_api else "offline_fixture",
        "is_live_api": bool(is_live_api),
        "scheduler_enabled": False,
        "retrieved_at_utc": ret_dt.isoformat(),
        "target_stations": list(targets),
        "max_snapshot_age_hours": max_age_h,
        "raw_records_received": len(raw_items),
        "ignored_other_stations": ignored_other_stations,
        "accepted_for_upsert": len(valid_records_to_upsert),
        "rejected_pre_store_count": len(rejected_pre_store),
        "rejected_pre_store": rejected_pre_store,
        "upsert": upsert_res,
        "pruned_rows": pruned_rows,
        "pruned_audit_rows": pruned_audit_rows,
        "per_station_freshness_sli": per_station_sli,
        "stations_ml_eligible_count": eligible_count,
        "all_stations_ml_eligible": eligible_count == len(targets),
    }


def collect_aqx_p432_live_once(
    store: HourlyObservationStore,
    *,
    client: MOENVClient | None = None,
    env_file: Path | str | None = None,
    station_ids: Sequence[str] | None = None,
    max_snapshot_age_hours: float | None = DEFAULT_MAX_P432_SNAPSHOT_AGE_HOURS,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    ingest_version: str = DEFAULT_P432_INGEST_VERSION,
    prune_retention_hours: int | None = None,
    prune_audit_retention_days: int | None = None,
    timeout_sec: float = 10.0,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """手動單次呼叫環境部正式 `AQX_P_432` 並寫入 `HourlyObservationStore`（絕不於 CI 自動執行）。

    嚴格因果時間戳：
    - 必須先完成 `moenv.fetch()` 取得完整回應，再以回應完成後之伺服器 UTC 時間作為 `retrieved_at_utc`，
      絕不在發送 HTTP 請求前預先採樣，確保 `as_of` 回放不可提前讀取當時尚未取得的資料，且避免請求期間
      整點發布之紀錄遭誤判為未來資料。
    """
    moenv = client or MOENVClient(timeout=timeout_sec, env_file=env_file)
    clock = now_fn or (lambda: datetime.now(UTC))
    payload = moenv.fetch("AQX_P_432", limit=1000, timeout=timeout_sec)
    completed_dt = _parse_explicit_utc(clock(), field_name="retrieved_at_utc")
    client_completed = getattr(moenv, "last_response_completed_at_utc", None)
    if client_completed is not None:
        client_dt = _parse_explicit_utc(client_completed, field_name="last_response_completed_at_utc")
        retrieved_dt = max(completed_dt, client_dt)
    else:
        retrieved_dt = completed_dt
    return collect_aqx_p432_payload_once(
        payload,
        store,
        retrieved_at_utc=retrieved_dt,
        station_ids=station_ids,
        max_snapshot_age_hours=max_snapshot_age_hours,
        max_valid_pm25_ug_m3=max_valid_pm25_ug_m3,
        ingest_version=ingest_version,
        prune_retention_hours=prune_retention_hours,
        prune_audit_retention_days=prune_audit_retention_days,
        is_live_api=True,
    )


def backfill_aqx_p13_payload_once(
    payload: Any,
    store: HourlyObservationStore,
    *,
    retrieved_at_utc: datetime | str | None = None,
    station_ids: Sequence[str] | None = None,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    ingest_version: str = DEFAULT_P13_INGEST_VERSION,
    prune_retention_hours: int | None = None,
    prune_audit_retention_days: int | None = None,
    is_live_api: bool = False,
) -> dict[str, Any]:
    """單次解析官方 `AQX_P_13` 日更逐時 PM2.5 並以高權威來源回補寫入 `HourlyObservationStore`。"""
    targets = _normalize_target_stations(station_ids)
    target_set = set(targets)
    max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)
    if prune_retention_hours is not None and (
        isinstance(prune_retention_hours, bool) or int(prune_retention_hours) < DEFAULT_RETENTION_HOURS
    ):
        raise ValueError(f"prune_retention_hours 不可低於 {DEFAULT_RETENTION_HOURS} 小時")
    if prune_audit_retention_days is not None and (
        isinstance(prune_audit_retention_days, bool) or int(prune_audit_retention_days) < MIN_AUDIT_RETENTION_DAYS
    ):
        raise ValueError(f"prune_audit_retention_days 不可低於 {MIN_AUDIT_RETENTION_DAYS} 天")
    ret_dt = (
        _parse_explicit_utc(retrieved_at_utc, field_name="retrieved_at_utc")
        if retrieved_at_utc is not None
        else datetime.now(UTC)
    )

    dup_log: list[dict[str, Any]] = []
    parsed_rows = parse_hourly_pm25(
        payload,
        on_duplicate="flag_conflict",
        duplicate_log=dup_log,
        max_valid_pm25_ug_m3=max_pm25,
    )

    ignored_other_stations = 0
    rejected_pre_store: list[dict[str, Any]] = []
    to_upsert: list[dict[str, Any]] = []

    for idx, row in enumerate(parsed_rows):
        sid = str(row.get("station_id") or "").strip()
        if sid not in target_set:
            ignored_other_stations += 1
            continue
        obs_dt = _parse_explicit_utc(row["observed_at_utc"], field_name="observed_at_utc")
        if obs_dt > ret_dt:
            rejected_pre_store.append(
                {
                    "index": idx,
                    "station_id": sid,
                    "observed_at_utc": obs_dt.isoformat(),
                    "reason": "future_observed_timestamp_rejected",
                }
            )
            continue
        enriched = dict(row)
        enriched["retrieved_at_utc"] = ret_dt.isoformat()
        enriched["available_at_utc"] = ret_dt.isoformat()
        to_upsert.append(enriched)

    upsert_res = store.upsert_observations(
        to_upsert,
        ingest_version=ingest_version,
        max_valid_pm25_ug_m3=max_pm25,
    )

    pruned_rows = (
        store.prune_older_than(ret_dt - timedelta(hours=int(prune_retention_hours)))
        if prune_retention_hours is not None
        else 0
    )
    pruned_audit_rows = (
        store.prune_audit_older_than(ret_dt - timedelta(days=int(prune_audit_retention_days)))
        if prune_audit_retention_days is not None
        else 0
    )

    per_station_sli = {
        sid: store.compute_freshness_sli(sid, as_of_utc=ret_dt)
        for sid in targets
    }
    eligible_count = sum(1 for s in per_station_sli.values() if s.get("eligible_for_w3_ml"))

    return {
        "schema_version": COLLECTOR_SCHEMA_VERSION,
        "source_id": "AQX_P_13",
        "mode": "live_api" if is_live_api else "offline_fixture",
        "is_live_api": bool(is_live_api),
        "scheduler_enabled": False,
        "retrieved_at_utc": ret_dt.isoformat(),
        "target_stations": list(targets),
        "parsed_hourly_slots": len(parsed_rows),
        "ignored_other_stations": ignored_other_stations,
        "accepted_for_upsert": len(to_upsert),
        "rejected_pre_store_count": len(rejected_pre_store),
        "rejected_pre_store": rejected_pre_store,
        "intra_batch_duplicate_events": len(dup_log),
        "upsert": upsert_res,
        "pruned_rows": pruned_rows,
        "pruned_audit_rows": pruned_audit_rows,
        "per_station_freshness_sli": per_station_sli,
        "stations_ml_eligible_count": eligible_count,
        "all_stations_ml_eligible": eligible_count == len(targets),
    }


def make_store_from_cli_args(
    *,
    sqlite_path: str | None = None,
    postgres_dsn: str | None = None,
    allow_insecure_local_postgres: bool = False,
    auto_migrate: bool | None = None,
) -> HourlyObservationStore:
    """依 CLI 參數建立離線 SQLite 或 PostgreSQL 儲存實例（兩者互斥）。"""
    from .hourly_store import SQLiteHourlyObservationStore
    from .postgres_store import PostgresHourlyObservationStore

    if bool(sqlite_path) == bool(postgres_dsn):
        raise ValueError("必須且僅能擇一指定 --sqlite-path 或 --postgres-dsn")
    if sqlite_path:
        return SQLiteHourlyObservationStore(sqlite_path)
    assert postgres_dsn is not None
    if auto_migrate is None:
        raw_am = str(os.environ.get("AIRGUARD_POSTGRES_AUTO_MIGRATE") or "").strip().lower()
        eff_auto_migrate = raw_am not in {"0", "false", "no"}
    else:
        eff_auto_migrate = bool(auto_migrate)
    return PostgresHourlyObservationStore(
        postgres_dsn,
        allow_insecure_local=allow_insecure_local_postgres,
        lazy_init=False,
        auto_migrate=eff_auto_migrate,
    )


def evaluate_collector_readiness(
    report: Mapping[str, Any],
    *,
    expected_stations: Sequence[str] = TAICHUNG_6_STATION_IDS,
    max_freshness_lag_hours: float = float(MAX_OBSERVATION_AGE_HOURS),
    min_valid_count: int = MIN_VALID_HISTORY_24H,
) -> dict[str, Any]:
    """嚴格分開檢核六站收集結果（`ingestion_status`）與 W3 ML 歷史就緒度（`ml_readiness_status` / `ml_history_ready`）。

    規則：
    - 嚴格核對目標測站集合恰好涵蓋全部指定測站（預設臺中六站 `28,29,30,31,32,88`）。
    - 絕不因 `accepted_for_upsert > 0` 就判定六站可用；缺任一站或任一站過期（`freshness_lag_hours > 2.0h`）必回報失敗／降級。
    - 明確區分：
      - `ingestion_status`：`passed`（6/6 接受且零預檢拒收）、`degraded`（部分接受）、`failed`（0 筆或結構錯誤）。
      - `ml_readiness_status`：
        - `passed`：僅當全部 6 站皆滿足 `eligible_for_w3_ml=True`、`wall_clock_fresh=True`、`origin_slot_fresh=True`、
          `valid_count >= 6` 且有限 `0 <= freshness_lag_hours <= 2.0h`（`ml_history_ready=True`）。
        - `blocked_warmup`：6/6 均具最新 `<= 2.0h` 有效觀測，但尚在初期累積 24h 歷史（至少一站 `valid_count < 6`）；
          此狀態下 `ml_history_ready=False`，絕不可冒充 ML 已就緒。
        - `failed`：缺站、任一站無最新有效觀測、任一站過期（`> 2.0h`）或未達新鮮度契約。
    """
    targets = _normalize_target_stations(expected_stations)
    sli_map = report.get("per_station_freshness_sli")
    if not isinstance(sli_map, Mapping):
        sli_map = {}

    accepted = int(report.get("accepted_for_upsert") or 0)
    rejected = int(report.get("rejected_pre_store_count") or 0)
    if accepted == len(targets) and rejected == 0:
        ingestion_status = "passed"
    elif accepted > 0:
        ingestion_status = "degraded"
    else:
        ingestion_status = "failed"

    per_station_verdicts: dict[str, dict[str, Any]] = {}
    ready_stations: list[str] = []
    warmup_stations: list[str] = []
    failing_stations: list[str] = []

    for sid in targets:
        sli = sli_map.get(sid)
        if not isinstance(sli, Mapping):
            failing_stations.append(sid)
            per_station_verdicts[sid] = {
                "status": "failed",
                "reason": "station_missing_from_sli",
                "eligible_for_w3_ml": False,
            }
            continue

        valid_cnt = sli.get("valid_count")
        lag_h = sli.get("freshness_lag_hours")
        origin_age = sli.get("origin_observation_age_hours")
        wall_fresh = bool(sli.get("wall_clock_fresh"))
        origin_fresh = bool(sli.get("origin_slot_fresh"))
        eligible = bool(sli.get("eligible_for_w3_ml"))

        lag_valid = (
            lag_h is not None
            and not isinstance(lag_h, bool)
            and isinstance(lag_h, (int, float))
            and math.isfinite(float(lag_h))
            and 0.0 <= float(lag_h) <= float(max_freshness_lag_hours) + 1e-6
        )
        origin_valid = (
            origin_age is not None
            and not isinstance(origin_age, bool)
            and isinstance(origin_age, int)
            and 0 <= origin_age <= MAX_OBSERVATION_AGE_HOURS
        )
        count_ok = (
            valid_cnt is not None
            and not isinstance(valid_cnt, bool)
            and isinstance(valid_cnt, int)
            and valid_cnt >= min_valid_count
        )

        if eligible and wall_fresh and origin_fresh and lag_valid and origin_valid and count_ok:
            ready_stations.append(sid)
            per_station_verdicts[sid] = {
                "status": "passed",
                "reason": "ml_history_ready",
                "valid_count": valid_cnt,
                "freshness_lag_hours": float(lag_h),
                "origin_observation_age_hours": origin_age,
                "eligible_for_w3_ml": True,
            }
        elif wall_fresh and origin_fresh and lag_valid and origin_valid and isinstance(valid_cnt, int) and valid_cnt > 0 and not count_ok:
            warmup_stations.append(sid)
            per_station_verdicts[sid] = {
                "status": "blocked_warmup",
                "reason": f"insufficient_24h_history:{valid_cnt}<{min_valid_count}",
                "valid_count": valid_cnt,
                "freshness_lag_hours": float(lag_h),
                "origin_observation_age_hours": origin_age,
                "eligible_for_w3_ml": False,
            }
        else:
            failing_stations.append(sid)
            if lag_h is None or not lag_valid:
                reason = "stale_or_missing_latest_observation"
            elif not wall_fresh or not origin_fresh or not origin_valid:
                reason = "freshness_policy_not_met"
            elif not count_ok:
                reason = "insufficient_24h_history"
            else:
                reason = "not_eligible_for_w3_ml"
            per_station_verdicts[sid] = {
                "status": "failed",
                "reason": reason,
                "valid_count": valid_cnt,
                "freshness_lag_hours": lag_h,
                "origin_observation_age_hours": origin_age,
                "eligible_for_w3_ml": False,
            }

    if len(ready_stations) == len(targets) and not failing_stations and not warmup_stations:
        ml_readiness_status = "passed"
        ml_history_ready = True
    elif not failing_stations and len(warmup_stations) > 0:
        ml_readiness_status = "blocked_warmup"
        ml_history_ready = False
    else:
        ml_readiness_status = "failed"
        ml_history_ready = False

    return {
        "schema_version": "w6c2b2a.collector_readiness.v1",
        "expected_stations": list(targets),
        "ingestion_status": ingestion_status,
        "ingestion_success": ingestion_status == "passed",
        "ml_readiness_status": ml_readiness_status,
        "ml_history_ready": ml_history_ready,
        "ready_station_count": len(ready_stations),
        "warmup_station_count": len(warmup_stations),
        "failing_station_count": len(failing_stations),
        "ready_stations": ready_stations,
        "warmup_stations": warmup_stations,
        "failing_stations": failing_stations,
        "per_station_verdicts": per_station_verdicts,
    }


__all__ = [
    "COLLECTOR_SCHEMA_VERSION",
    "DEFAULT_MAX_P432_SNAPSHOT_AGE_HOURS",
    "DEFAULT_P13_INGEST_VERSION",
    "DEFAULT_P432_INGEST_VERSION",
    "TAICHUNG_6_STATION_IDS",
    "backfill_aqx_p13_payload_once",
    "collect_aqx_p432_live_once",
    "collect_aqx_p432_payload_once",
    "evaluate_collector_readiness",
    "make_store_from_cli_args",
]
