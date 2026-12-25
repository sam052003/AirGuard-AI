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

from .features import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    PM25_LAGS_HOURS,
    ROLLING_WINDOWS_HOURS,
    extract_origin_features,
)
from .hourly_store import (
    DEFAULT_AUDIT_RETENTION_DAYS,
    DEFAULT_RETENTION_HOURS,
    FRESHNESS_POLICY_ID,
    HOURLY_STORE_SCHEMA_VERSION,
    HourlyObservationStore,
    MAX_OBSERVATION_AGE_HOURS,
    MIN_AUDIT_RETENTION_DAYS,
    MIN_VALID_HISTORY_24H,
    W3_FULL_LAG_LOOKBACK_SLOTS,
)
from .live_history import (
    _parse_explicit_utc,
    aqi_record_to_hourly_pm25_observation,
    build_sources_from_hourly_observations,
    historical_aqi_record_to_hourly_pm25_observation,
)
from .moenv import (
    MAX_VALID_PM25_UG_M3,
    MOENVClient,
    UTC,
    VALID_PM25_UNITS,
    DataError,
    FetchError,
    parse_aqi,
    parse_historical_aqi,
    parse_hourly_pm25,
    validate_max_valid_pm25,
    validate_station_id,
)

TAICHUNG_6_STATION_IDS: tuple[str, ...] = ("28", "29", "30", "31", "32", "88")
COLLECTOR_SCHEMA_VERSION = "w6c2b.hourly_collector.v1"
FEATURE_READINESS_SCHEMA_VERSION = "w6.realml_g3_feature_readiness.v1"
SHORT_LAG_HOURS: tuple[int, ...] = (0, 1, 3, 6, 12, 24)
LONG_LAG_HOURS: tuple[int, ...] = (48, 168)
DEFAULT_P432_INGEST_VERSION = "w6c2b.collector.p432.v1"
DEFAULT_P13_INGEST_VERSION = "w6c2b.collector.p13.v1"
DEFAULT_P488_INGEST_VERSION = "w6c2b.collector.p488.v1"
DEFAULT_P488_LIMIT_PER_STATION = 168
MAX_P488_LIMIT_PER_STATION = 200
DEFAULT_MAX_P432_SNAPSHOT_AGE_HOURS = float(MAX_OBSERVATION_AGE_HOURS)


def compute_observation_prune_cutoff_utc(
    retrieved_at_utc: datetime | str,
    retention_hours: int = DEFAULT_RETENTION_HOURS,
) -> datetime:
    """以 UTC 整點下界計算逐時觀測留存清理界線：`floor_utc_hour(retrieved_at_utc) - retention_hours`。

    不變條件：
    - `w3.features.v1` 於整點預測起點 `origin = floor_utc_hour(retrieved_at_utc)` 需讀取 `[origin-168h, origin]` 共 169 槽（含 `lag_168h`）。
    - 在非整點（例如 `12:20 UTC` 或 `12:59 UTC`）執行收集／回補搭配 `retention_hours=168` 時，
      對齊整點可確保 `origin - 168h` 絕不被提前刪除，同時嚴格清理 `origin - 169h` 及更舊觀測以防止無界成長。
    - 30 天稽核日誌留存（`prune_audit_older_than`）仍維持獨立日數計算。
    """
    if isinstance(retention_hours, bool) or not isinstance(retention_hours, int) or retention_hours < DEFAULT_RETENTION_HOURS:
        raise ValueError(f"prune_retention_hours 不可低於 {DEFAULT_RETENTION_HOURS} 小時")
    ret_dt = _parse_explicit_utc(retrieved_at_utc, field_name="retrieved_at_utc")
    origin_floor = ret_dt.replace(minute=0, second=0, microsecond=0)
    return origin_floor - timedelta(hours=int(retention_hours))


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

    obs_prune_cutoff = (
        compute_observation_prune_cutoff_utc(ret_dt, int(prune_retention_hours))
        if prune_retention_hours is not None
        else None
    )
    pruned_rows = store.prune_older_than(obs_prune_cutoff) if obs_prune_cutoff is not None else 0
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
        "observation_prune_cutoff_utc": obs_prune_cutoff.isoformat() if obs_prune_cutoff is not None else None,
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

    obs_prune_cutoff = (
        compute_observation_prune_cutoff_utc(ret_dt, int(prune_retention_hours))
        if prune_retention_hours is not None
        else None
    )
    pruned_rows = store.prune_older_than(obs_prune_cutoff) if obs_prune_cutoff is not None else 0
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
        "observation_prune_cutoff_utc": obs_prune_cutoff.isoformat() if obs_prune_cutoff is not None else None,
        "pruned_rows": pruned_rows,
        "pruned_audit_rows": pruned_audit_rows,
        "per_station_freshness_sli": per_station_sli,
        "stations_ml_eligible_count": eligible_count,
        "all_stations_ml_eligible": eligible_count == len(targets),
    }


def backfill_aqx_p488_payload_once(
    payload: Any,
    store: HourlyObservationStore,
    *,
    retrieved_at_utc: datetime | str | None = None,
    station_ids: Sequence[str] | None = None,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    ingest_version: str = DEFAULT_P488_INGEST_VERSION,
    prune_retention_hours: int | None = None,
    prune_audit_retention_days: int | None = None,
    is_live_api: bool = False,
) -> dict[str, Any]:
    """單次解析官方 `AQX_P_488` 歷史逐時資料並回補真實當小時 `observed_pm25_ug_m3`（嚴禁使用移動平均或 AQI，絕不前向填補或補 0）。"""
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
    obs_prune_cutoff = (
        compute_observation_prune_cutoff_utc(ret_dt, int(prune_retention_hours))
        if prune_retention_hours is not None
        else None
    )

    parsed_rows = parse_historical_aqi(
        payload,
        fetched_at=ret_dt,
        max_valid_pm25_ug_m3=max_pm25,
    )

    ignored_other_stations = 0
    skipped_older_than_retention = 0
    rejected_pre_store: list[dict[str, Any]] = []
    to_upsert: list[dict[str, Any]] = []

    for idx, row in enumerate(parsed_rows):
        sid = str(row.get("station_id") or "").strip()
        if sid not in target_set:
            ignored_other_stations += 1
            continue
        try:
            obs_dt = _parse_explicit_utc(row.get("observed_at_utc"), field_name="observed_at_utc")
        except ValueError:
            rejected_pre_store.append({"index": idx, "station_id": sid, "reason": "invalid_observed_timestamp"})
            continue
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
        if obs_prune_cutoff is not None and obs_dt < obs_prune_cutoff:
            skipped_older_than_retention += 1
            continue
        try:
            hourly_obs = historical_aqi_record_to_hourly_pm25_observation(
                row,
                retrieved_at_utc=ret_dt,
                max_valid_pm25_ug_m3=max_pm25,
            )
        except ValueError as exc:
            rejected_pre_store.append({"index": idx, "station_id": sid, "reason": f"hourly_conversion_rejected:{exc}"})
            continue
        to_upsert.append(hourly_obs)

    upsert_res = store.upsert_observations(
        to_upsert,
        ingest_version=ingest_version,
        max_valid_pm25_ug_m3=max_pm25,
    )

    pruned_rows = store.prune_older_than(obs_prune_cutoff) if obs_prune_cutoff is not None else 0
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
        "source_id": "AQX_P_488",
        "mode": "live_api" if is_live_api else "offline_fixture",
        "is_live_api": bool(is_live_api),
        "scheduler_enabled": False,
        "retrieved_at_utc": ret_dt.isoformat(),
        "target_stations": list(targets),
        "parsed_records": len(parsed_rows),
        "ignored_other_stations": ignored_other_stations,
        "skipped_older_than_retention": skipped_older_than_retention,
        "accepted_for_upsert": len(to_upsert),
        "rejected_pre_store_count": len(rejected_pre_store),
        "rejected_pre_store": rejected_pre_store,
        "upsert": upsert_res,
        "observation_prune_cutoff_utc": obs_prune_cutoff.isoformat() if obs_prune_cutoff is not None else None,
        "pruned_rows": pruned_rows,
        "pruned_audit_rows": pruned_audit_rows,
        "per_station_freshness_sli": per_station_sli,
        "stations_ml_eligible_count": eligible_count,
        "all_stations_ml_eligible": eligible_count == len(targets),
    }


def backfill_aqx_p488_live_once(
    store: HourlyObservationStore,
    *,
    client: MOENVClient | None = None,
    env_file: Path | str | None = None,
    station_ids: Sequence[str] | None = None,
    limit_per_station: int = DEFAULT_P488_LIMIT_PER_STATION,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    ingest_version: str = DEFAULT_P488_INGEST_VERSION,
    prune_retention_hours: int | None = None,
    prune_audit_retention_days: int | None = None,
    timeout_sec: float = 15.0,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """手動單次呼叫環境部正式 `AQX_P_488`（依目標測站過濾）補齊官方歷史逐時 PM2.5，嚴守回應完成後時間戳因果性。"""
    if isinstance(limit_per_station, bool) or not isinstance(limit_per_station, int) or not (1 <= limit_per_station <= MAX_P488_LIMIT_PER_STATION):
        raise ValueError(f"limit_per_station 必須介於 1 與 {MAX_P488_LIMIT_PER_STATION} 之間")
    targets = _normalize_target_stations(station_ids)
    moenv = client or MOENVClient(timeout=timeout_sec, env_file=env_file)
    clock = now_fn or (lambda: datetime.now(UTC))

    combined_records: list[dict[str, Any]] = []
    for sid in targets:
        payload = moenv.fetch(
            "AQX_P_488",
            limit=limit_per_station,
            filters=f"siteid,EQ,{sid}",
            timeout=timeout_sec,
        )
        raw_items = payload.get("records") if isinstance(payload, Mapping) else payload
        if isinstance(raw_items, list):
            for rec in raw_items:
                if isinstance(rec, Mapping):
                    combined_records.append(dict(rec))

    completed_dt = _parse_explicit_utc(clock(), field_name="retrieved_at_utc")
    client_completed = getattr(moenv, "last_response_completed_at_utc", None)
    if client_completed is not None:
        client_dt = _parse_explicit_utc(client_completed, field_name="last_response_completed_at_utc")
        retrieved_dt = max(completed_dt, client_dt)
    else:
        retrieved_dt = completed_dt

    return backfill_aqx_p488_payload_once(
        {"records": combined_records},
        store,
        retrieved_at_utc=retrieved_dt,
        station_ids=targets,
        max_valid_pm25_ug_m3=max_valid_pm25_ug_m3,
        ingest_version=ingest_version,
        prune_retention_hours=prune_retention_hours,
        prune_audit_retention_days=prune_audit_retention_days,
        is_live_api=True,
    )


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
    upsert_meta = report.get("upsert") if isinstance(report.get("upsert"), Mapping) else {}
    store_rejected = int(upsert_meta.get("rejected") or 0)
    store_conflicts = int(upsert_meta.get("conflicting_redeliveries") or 0)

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

    if (
        accepted >= len(targets)
        and rejected == 0
        and store_rejected == 0
        and store_conflicts == 0
        and not failing_stations
    ):
        ingestion_status = "passed"
    elif accepted > 0:
        ingestion_status = "degraded"
    else:
        ingestion_status = "failed"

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


def assess_station_42_feature_readiness(
    store: HourlyObservationStore,
    station_id: str,
    *,
    as_of_utc: datetime | str,
    max_observation_age_hours: float = float(MAX_OBSERVATION_AGE_HOURS),
    min_valid_history_24h: int = MIN_VALID_HISTORY_24H,
) -> dict[str, Any]:
    """真實從 `HourlyObservationStore` 組裝 W3 42 維嚴格因果特徵（`w3.features.v1`）並輸出可觀察覆蓋率／新鮮度／降級契約。

    重要誠實邊界：
    - 僅憑 PostgreSQL 連線成功絕不等於 Live ML Ready；本函式實際讀取 `[origin-168h, origin]`（169 槽）融合序列，
      呼叫正式 `extract_origin_features()` 組裝 42 維向量並檢核：
      1. 無任何未來洩漏（`observed_at_utc <= origin_at_utc` 且 `available_at_utc <= as_of_utc`）。
      2. 缺值／長時距（如 `lag_48h`／`lag_168h`）一律維持 `NaN` 並標記 `lag_*_is_missing=1.0`，絕不 forward-fill 或補 0。
      3. 嚴格區分 `failed`、`blocked_warmup`、`ready_with_missing_long_lags` 與 `ready_full_lags`。
      4. 全程不觸碰密封 W3 Test，且不載入重型 ML 套件，可直接於 Lite＋Postgres 收集器環境執行。
    """
    sid = validate_station_id(station_id)
    as_of_dt = _parse_explicit_utc(as_of_utc, field_name="as_of_utc")
    origin_dt = as_of_dt.replace(minute=0, second=0, microsecond=0)
    if (
        isinstance(max_observation_age_hours, bool)
        or not isinstance(max_observation_age_hours, (int, float))
        or not math.isfinite(float(max_observation_age_hours))
        or float(max_observation_age_hours) < 0.0
    ):
        raise ValueError("max_observation_age_hours 必須為非負有限數值")
    if (
        isinstance(min_valid_history_24h, bool)
        or not isinstance(min_valid_history_24h, int)
        or not (1 <= min_valid_history_24h <= 24)
    ):
        raise ValueError("min_valid_history_24h 必須為 1..24 的整數")

    fused = store.get_fused_history(
        sid,
        origin_at_utc=origin_dt,
        as_of_utc=as_of_dt,
        hours=W3_FULL_LAG_LOOKBACK_SLOTS,
    )
    obs_rows = list(fused.get("observations") or [])
    sources_list, source_breakdown = build_sources_from_hourly_observations(
        obs_rows, default_retrieved_at_utc=as_of_dt.isoformat()
    )

    causal_series: dict[datetime, dict[str, Any]] = {}
    contract_errors: list[str] = []
    for row in obs_rows:
        try:
            obs_dt = _parse_explicit_utc(row.get("observed_at_utc"), field_name="observed_at_utc")
        except ValueError:
            contract_errors.append("invalid_observed_timestamp")
            continue
        if obs_dt > origin_dt:
            contract_errors.append("future_observation_detected")
            continue
        if obs_dt in causal_series:
            contract_errors.append("duplicate_slot_after_fusion")
            continue
        unit = str(row.get("unit") or "").strip().replace(" ", "")
        if unit not in VALID_PM25_UNITS:
            contract_errors.append(f"invalid_unit:{unit or 'empty'}")
            continue
        if str(row.get("averaging_window") or "").strip().lower() != "hourly":
            contract_errors.append("invalid_averaging_window")
            continue
        causal_series[obs_dt] = dict(row)

    feat_vec, avail = extract_origin_features(
        causal_series,
        origin_dt,
        min_valid_history_24h=min_valid_history_24h,
    )

    # 驗證 42 維契約、缺值不補 0／不前向填補、以及週期時間特徵有限
    if len(feat_vec) != len(FEATURE_NAMES) or len(feat_vec) != 42:
        contract_errors.append(f"unexpected_feature_dim:{len(feat_vec)}")

    lags_present = [int(h) for h in (avail.get("lags_present") or [])]
    lags_present_set = set(lags_present)
    lags_missing = [h for h in PM25_LAGS_HOURS if h not in lags_present_set]
    short_lags_present = [h for h in SHORT_LAG_HOURS if h in lags_present_set]
    long_lags_present = [h for h in LONG_LAG_HOURS if h in lags_present_set]
    long_lags_missing = [h for h in LONG_LAG_HOURS if h not in lags_present_set]

    n_lags = len(PM25_LAGS_HOURS)
    missing_values_kept_nan = True
    for i, lag_h in enumerate(PM25_LAGS_HOURS):
        if lag_h not in lags_present_set:
            if not math.isnan(feat_vec[i]) or feat_vec[n_lags + i] != 1.0:
                missing_values_kept_nan = False
                contract_errors.append(f"missing_lag_not_nan:{lag_h}")
        else:
            if not math.isfinite(feat_vec[i]) or feat_vec[n_lags + i] != 0.0:
                contract_errors.append(f"present_lag_invalid:{lag_h}")

    rolling_valid_counts: dict[str, int] = {}
    roll_base = 2 * n_lags
    for idx_w, w in enumerate(ROLLING_WINDOWS_HOURS):
        cnt_val = feat_vec[roll_base + idx_w * 5 + 4]
        rolling_valid_counts[f"{w}h"] = int(cnt_val) if math.isfinite(cnt_val) else 0

    time_feats = feat_vec[-6:]
    cyclical_time_valid = len(time_feats) == 6 and all(math.isfinite(v) for v in time_feats)
    if not cyclical_time_valid:
        contract_errors.append("invalid_cyclical_time_features")

    non_nan_count = sum(1 for v in feat_vec if not math.isnan(v))
    nan_count = len(feat_vec) - non_nan_count
    feature_coverage_ratio = round(non_nan_count / len(feat_vec), 4) if feat_vec else 0.0

    latest_valid_iso = avail.get("latest_valid_observed_at_utc")
    origin_age_h = avail.get("observation_age_hours")
    wall_lag_h: float | None = None
    if isinstance(latest_valid_iso, str) and latest_valid_iso.strip():
        latest_dt = _parse_explicit_utc(latest_valid_iso, field_name="latest_valid_observed_at_utc")
        wall_lag_h = round((as_of_dt - latest_dt).total_seconds() / 3600.0, 3)

    wall_clock_fresh = (
        wall_lag_h is not None
        and 0.0 <= wall_lag_h <= float(max_observation_age_hours) + 1e-6
    )
    origin_slot_fresh = (
        origin_age_h is not None
        and isinstance(origin_age_h, int)
        and 0 <= origin_age_h <= int(math.floor(max_observation_age_hours + 1e-6))
    )
    valid_24h = int(avail.get("valid_history_24h") or 0)
    has_lag_0h = bool(avail.get("has_lag_0h"))

    if contract_errors:
        status = "failed"
        reason = f"feature_contract_error:{contract_errors[0]}"
        ml_feature_ready = False
    elif latest_valid_iso is None or valid_24h == 0:
        status = "failed"
        reason = "no_recent_valid_observations"
        ml_feature_ready = False
    elif not wall_clock_fresh or not origin_slot_fresh:
        status = "failed"
        reason = "stale_observations"
        ml_feature_ready = False
    elif valid_24h < min_valid_history_24h:
        status = "blocked_warmup"
        reason = f"insufficient_24h_history:{valid_24h}<{min_valid_history_24h}"
        ml_feature_ready = False
    elif long_lags_missing:
        status = "ready_with_missing_long_lags"
        reason = "ready_6_to_168h_missing_long_lags:" + ",".join(str(h) for h in long_lags_missing)
        ml_feature_ready = True
    else:
        status = "ready_full_lags"
        reason = "ready_full_169h_causal_lags"
        ml_feature_ready = True

    return {
        "schema_version": FEATURE_READINESS_SCHEMA_VERSION,
        "station_id": sid,
        "as_of_utc": as_of_dt.isoformat(),
        "origin_at_utc": origin_dt.isoformat(),
        "lookback_slots_requested": W3_FULL_LAG_LOOKBACK_SLOTS,
        "fused_slots_returned": len(obs_rows),
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_count": len(feat_vec),
        "feature_readiness_status": status,
        "reason": reason,
        "ml_feature_ready": ml_feature_ready,
        "full_169h_lags_ready": status == "ready_full_lags",
        "freshness_policy": FRESHNESS_POLICY_ID,
        "latest_valid_observed_at_utc": latest_valid_iso,
        "freshness_lag_hours": wall_lag_h,
        "origin_observation_age_hours": origin_age_h,
        "wall_clock_fresh": wall_clock_fresh,
        "origin_slot_fresh": origin_slot_fresh,
        "has_lag_0h": has_lag_0h,
        "valid_history_24h": valid_24h,
        "min_valid_history_24h": min_valid_history_24h,
        "non_nan_feature_count": non_nan_count,
        "nan_feature_count": nan_count,
        "feature_coverage_ratio": feature_coverage_ratio,
        "lags_present": lags_present,
        "lags_missing": lags_missing,
        "short_lags_present": short_lags_present,
        "long_lags_present": long_lags_present,
        "long_lags_missing": long_lags_missing,
        "rolling_valid_counts": rolling_valid_counts,
        "cyclical_time_features_valid": cyclical_time_valid,
        "sources_used": [s["source_id"] for s in sources_list],
        "source_breakdown": source_breakdown,
        "conflict_count": len(fused.get("conflict_log") or []),
        "contract_errors": contract_errors,
        "forward_fill_used": False,
        "missing_filled_with_zero": not missing_values_kept_nan,
        "w3_test_split": "sealed_not_evaluated",
        "db_connectivity_only_does_not_imply_live_ml_ready": True,
    }


def assess_six_station_42_feature_readiness(
    store: HourlyObservationStore,
    *,
    as_of_utc: datetime | str,
    station_ids: Sequence[str] = TAICHUNG_6_STATION_IDS,
    max_observation_age_hours: float = float(MAX_OBSERVATION_AGE_HOURS),
    min_valid_history_24h: int = MIN_VALID_HISTORY_24H,
) -> dict[str, Any]:
    """對臺中六站（28, 29, 30, 31, 32, 88）統一執行 42 維因果特徵組裝與新鮮度就緒驗證。"""
    targets = _normalize_target_stations(station_ids)
    as_of_dt = _parse_explicit_utc(as_of_utc, field_name="as_of_utc")
    origin_dt = as_of_dt.replace(minute=0, second=0, microsecond=0)

    per_station: dict[str, dict[str, Any]] = {}
    full_ready: list[str] = []
    degraded_long_lag_ready: list[str] = []
    warmup: list[str] = []
    failing: list[str] = []

    for sid in targets:
        st = assess_station_42_feature_readiness(
            store,
            sid,
            as_of_utc=as_of_dt,
            max_observation_age_hours=max_observation_age_hours,
            min_valid_history_24h=min_valid_history_24h,
        )
        per_station[sid] = st
        st_code = st["feature_readiness_status"]
        if st_code == "ready_full_lags":
            full_ready.append(sid)
        elif st_code == "ready_with_missing_long_lags":
            degraded_long_lag_ready.append(sid)
        elif st_code == "blocked_warmup":
            warmup.append(sid)
        else:
            failing.append(sid)

    ready_all = len(full_ready) + len(degraded_long_lag_ready) == len(targets) and not failing and not warmup
    if ready_all and not degraded_long_lag_ready:
        overall_status = "ready_full_lags"
    elif ready_all:
        overall_status = "ready_with_missing_long_lags"
    elif not failing and len(warmup) > 0:
        overall_status = "blocked_warmup"
    else:
        overall_status = "failed"

    return {
        "schema_version": FEATURE_READINESS_SCHEMA_VERSION,
        "as_of_utc": as_of_dt.isoformat(),
        "origin_at_utc": origin_dt.isoformat(),
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_count": len(FEATURE_NAMES),
        "expected_stations": list(targets),
        "overall_status": overall_status,
        "all_stations_42_features_ready": ready_all,
        "all_stations_full_169h_lags_ready": overall_status == "ready_full_lags",
        "full_lags_ready_stations": full_ready,
        "missing_long_lags_ready_stations": degraded_long_lag_ready,
        "warmup_stations": warmup,
        "failing_stations": failing,
        "forward_fill_used": False,
        "missing_filled_with_zero": False,
        "w3_test_split": "sealed_not_evaluated",
        "ml_live_verified": False,
        "db_connectivity_only_does_not_imply_live_ml_ready": True,
        "per_station": per_station,
    }


__all__ = [
    "COLLECTOR_SCHEMA_VERSION",
    "DEFAULT_MAX_P432_SNAPSHOT_AGE_HOURS",
    "DEFAULT_P13_INGEST_VERSION",
    "DEFAULT_P432_INGEST_VERSION",
    "FEATURE_READINESS_SCHEMA_VERSION",
    "LONG_LAG_HOURS",
    "SHORT_LAG_HOURS",
    "TAICHUNG_6_STATION_IDS",
    "assess_six_station_42_feature_readiness",
    "assess_station_42_feature_readiness",
    "backfill_aqx_p13_payload_once",
    "collect_aqx_p432_live_once",
    "collect_aqx_p432_payload_once",
    "compute_observation_prune_cutoff_utc",
    "evaluate_collector_readiness",
    "make_store_from_cli_args",
]
