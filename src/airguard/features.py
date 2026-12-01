"""W3｜無未來洩漏之 PM2.5 時序特徵工程（Strictly Causal Features at Origin t）。

嚴格遵守：
- 所有 lag 與 rolling 特徵皆依真實 UTC timestamp 查表，嚴禁使用刪除缺值後的壓縮列索引。
- 所有特徵查詢強制驗證 lookup_utc <= origin_at_utc（嚴禁讀取 t 之後的任何觀測）。
- 原始 PM2.5 缺值／無效值一律保留為 NaN 並附加明確缺值旗標與有效歷史筆數，絕不填補為 0 μg/m³。
- 週期性時間特徵僅由 origin_at_utc（轉換至 Asia/Taipei）決定性計算，不含未來資訊。
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Mapping, Sequence

from .baselines import (
    ALLOWED_HORIZONS,
    DataLeakageError,
    _record_value_status,
    _require_aware_utc,
    assert_no_future_leakage,
    predict_persistence,
    predict_seasonal_naive,
)
from .moenv import TW, DataError, _timestamp

FEATURE_SCHEMA_VERSION = "w3.features.v1"
PM25_LAGS_HOURS: tuple[int, ...] = (0, 1, 3, 6, 12, 24, 48, 168)
ROLLING_WINDOWS_HOURS: tuple[int, ...] = (3, 6, 12, 24)
DEFAULT_MIN_VALID_HISTORY_24H = 1


def _build_feature_names() -> tuple[str, ...]:
    names: list[str] = []
    for lag_h in PM25_LAGS_HOURS:
        names.append(f"lag_{lag_h}h")
    for lag_h in PM25_LAGS_HOURS:
        names.append(f"lag_{lag_h}h_is_missing")
    for w in ROLLING_WINDOWS_HOURS:
        names.extend([
            f"roll_{w}h_mean",
            f"roll_{w}h_std",
            f"roll_{w}h_min",
            f"roll_{w}h_max",
            f"roll_{w}h_valid_count",
        ])
    names.extend([
        "hour_sin",
        "hour_cos",
        "dow_sin",
        "dow_cos",
        "month_sin",
        "month_cos",
    ])
    return tuple(names)


FEATURE_NAMES: tuple[str, ...] = _build_feature_names()


def get_feature_schema() -> dict[str, Any]:
    """回傳 W3 特徵規格與因果防洩漏規則中繼資料。"""
    return {
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_count": len(FEATURE_NAMES),
        "feature_names": list(FEATURE_NAMES),
        "lag_hours": list(PM25_LAGS_HOURS),
        "rolling_windows_hours": list(ROLLING_WINDOWS_HOURS),
        "cyclical_time_timezone": "Asia/Taipei",
        "timestamp_alignment": "exact_utc_timestamp_lookup",
        "missing_value_policy": (
            "Missing/invalid/unobserved PM2.5 lags and rolling stats remain NaN with explicit "
            "lag_*_is_missing flags and roll_*_valid_count counts; never replaced with 0 ug/m3. "
            "Imputation is fit strictly on training folds only."
        ),
        "min_valid_history_24h": DEFAULT_MIN_VALID_HISTORY_24H,
        "causality_invariant": "all_feature_lookups_strictly_lte_origin_at_utc",
    }


def index_station_series(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[datetime, dict[str, Any]]], dict[str, str | None], dict[str, list[dict[str, Any]]]]:
    """將逐時 PM2.5 紀錄依 station_id 與 aware UTC timestamp 建立索引，拒絕重複時槽。"""
    if not rows:
        raise DataError("沒有任何逐時 PM2.5 資料可供特徵工程使用")
    by_station: dict[str, dict[datetime, dict[str, Any]]] = defaultdict(dict)
    by_station_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    station_names: dict[str, str | None] = {}

    for rec in rows:
        sid = str(rec.get("station_id") or "").strip()
        if not sid:
            raise DataError("逐時 PM2.5 紀錄缺少 station_id")
        dt_utc = _timestamp(rec.get("observed_at_utc"))
        if dt_utc in by_station[sid]:
            raise DataError(f"測站 {sid} 在 {dt_utc.isoformat()} 出現重複時槽")
        rec_dict = dict(rec)
        by_station[sid][dt_utc] = rec_dict
        by_station_rows[sid].append(rec_dict)
        station_names.setdefault(sid, rec_dict.get("station_name"))

    return dict(by_station), station_names, dict(by_station_rows)


def extract_origin_features(
    series: Mapping[datetime, Mapping[str, Any]],
    origin_at_utc: datetime,
    *,
    min_valid_history_24h: int = DEFAULT_MIN_VALID_HISTORY_24H,
) -> tuple[list[float], dict[str, Any]]:
    """於預測起點 origin_at_utc (t) 擷取嚴格因果特徵向量（僅允許讀取 <= t 的 UTC 時槽）。

    回傳 (feature_vector, availability_metadata)。
    """
    if (
        not isinstance(min_valid_history_24h, int)
        or isinstance(min_valid_history_24h, bool)
        or min_valid_history_24h < 1
        or min_valid_history_24h > 24
    ):
        raise ValueError("min_valid_history_24h 必須為介於 1 與 24 之間的整數")
    origin_utc = _require_aware_utc(origin_at_utc, name="origin_at_utc")

    lag_values: list[float] = []
    lag_missing_flags: list[float] = []
    lags_present: list[int] = []

    for lag_h in PM25_LAGS_HOURS:
        lookup_dt = origin_utc - timedelta(hours=lag_h)
        assert_no_future_leakage(lookup_dt, origin_utc)
        val, err = _record_value_status(series.get(lookup_dt), prefix=f"lag_{lag_h}h")
        if err is None and val is not None:
            lag_values.append(float(val))
            lag_missing_flags.append(0.0)
            lags_present.append(lag_h)
        else:
            lag_values.append(math.nan)
            lag_missing_flags.append(1.0)

    # 先收集過去 24 小時（含 t，共 24 個真實 UTC 時槽）以計算所有因果 trailing rolling 統計與最新有效觀測時間
    max_window = max(ROLLING_WINDOWS_HOURS)
    recent_vals_by_offset: list[float | None] = []
    latest_valid_offset_h: int | None = None
    latest_valid_dt: datetime | None = None
    for offset_h in range(max_window):
        lookup_dt = origin_utc - timedelta(hours=offset_h)
        assert_no_future_leakage(lookup_dt, origin_utc)
        val, err = _record_value_status(series.get(lookup_dt), prefix="rolling")
        if err is None and val is not None:
            recent_vals_by_offset.append(float(val))
            if latest_valid_offset_h is None:
                latest_valid_offset_h = offset_h
                latest_valid_dt = lookup_dt
        else:
            recent_vals_by_offset.append(None)

    rolling_features: list[float] = []
    valid_history_24h = 0
    for w in ROLLING_WINDOWS_HOURS:
        vals = [v for v in recent_vals_by_offset[:w] if v is not None]
        cnt = len(vals)
        if w == 24:
            valid_history_24h = cnt
        if cnt >= 1:
            mean_v = sum(vals) / cnt
            min_v = min(vals)
            max_v = max(vals)
        else:
            mean_v = math.nan
            min_v = math.nan
            max_v = math.nan
        if cnt >= 2:
            var_v = sum((x - mean_v) ** 2 for x in vals) / cnt
            std_v = math.sqrt(var_v)
        else:
            std_v = math.nan
        rolling_features.extend([mean_v, std_v, min_v, max_v, float(cnt)])

    origin_local = origin_utc.astimezone(TW)
    hour_angle = 2.0 * math.pi * origin_local.hour / 24.0
    dow_angle = 2.0 * math.pi * origin_local.weekday() / 7.0
    month_angle = 2.0 * math.pi * (origin_local.month - 1) / 12.0
    time_features = [
        math.sin(hour_angle),
        math.cos(hour_angle),
        math.sin(dow_angle),
        math.cos(dow_angle),
        math.sin(month_angle),
        math.cos(month_angle),
    ]

    vector = lag_values + lag_missing_flags + rolling_features + time_features
    if len(vector) != len(FEATURE_NAMES):
        raise RuntimeError(f"特徵維度不一致：實得 {len(vector)}，預期 {len(FEATURE_NAMES)}")

    eligible_for_ml = valid_history_24h >= min_valid_history_24h
    availability = {
        "origin_at_utc": origin_utc.isoformat(),
        "origin_at_local": origin_local.isoformat(),
        "latest_valid_observed_at_utc": latest_valid_dt.isoformat() if latest_valid_dt is not None else None,
        "latest_valid_observed_at_local": (
            latest_valid_dt.astimezone(TW).isoformat() if latest_valid_dt is not None else None
        ),
        "observation_age_hours": latest_valid_offset_h,
        "valid_history_24h": valid_history_24h,
        "min_valid_history_24h": min_valid_history_24h,
        "has_lag_0h": lag_missing_flags[0] == 0.0,
        "missing_lag_count": int(sum(lag_missing_flags)),
        "lags_present": lags_present,
        "eligible_for_ml": eligible_for_ml,
        "skip_reason": None if eligible_for_ml else "insufficient_recent_history",
    }
    return vector, availability


def build_supervised_samples(
    series: Mapping[datetime, Mapping[str, Any]],
    start_target_utc: datetime,
    end_target_utc: datetime,
    horizon_h: int,
    *,
    station_id: str,
    min_valid_history_24h: int = DEFAULT_MIN_VALID_HISTORY_24H,
    max_series_utc: datetime | None = None,
) -> dict[str, Any]:
    """為目標時間區間 [start_target_utc, end_target_utc] 建立嚴格因果監督式樣本。

    關鍵防洩漏保證：
    - 若提供 max_series_utc，會先物理裁切序列為 dt <= max_series_utc（例如訓練期不接觸驗證／測試資料）。
    - 對每個 target_dt，origin_dt = target_dt - horizon_h；特徵僅從 <= origin_dt 的序列抽取。
    - 目標值缺失／無效／未觀測時不納入評估，並於 target_unavailable_reasons 記錄原因。
    """
    if horizon_h not in ALLOWED_HORIZONS:
        raise ValueError(f"不支援的預測時距：{horizon_h}（僅允許 {ALLOWED_HORIZONS}）")
    start_dt = _require_aware_utc(start_target_utc, name="start_target_utc")
    end_dt = _require_aware_utc(end_target_utc, name="end_target_utc")
    if end_dt < start_dt:
        raise DataLeakageError("end_target_utc 不可早於 start_target_utc")

    if max_series_utc is not None:
        cutoff = _require_aware_utc(max_series_utc, name="max_series_utc")
        if end_dt > cutoff:
            raise DataLeakageError(
                f"目標時間上限 ({end_dt.isoformat()}) 超出允許資料截斷上限 ({cutoff.isoformat()})"
            )
        scoped_series = {dt: rec for dt, rec in series.items() if dt <= cutoff}
    else:
        scoped_series = {dt: rec for dt, rec in series.items() if dt <= end_dt}

    step = timedelta(hours=1)
    horizon_delta = timedelta(hours=horizon_h)
    timeline_hours = int((end_dt - start_dt).total_seconds() // 3600) + 1

    target_unavailable_reasons: Counter[str] = Counter()
    samples: list[dict[str, Any]] = []

    cursor = start_dt
    while cursor <= end_dt:
        target_dt = cursor
        origin_dt = target_dt - horizon_delta
        if origin_dt >= target_dt:
            raise DataLeakageError("origin_at_utc 必須嚴格早於 target_at_utc")

        y_true, target_err = _record_value_status(scoped_series.get(target_dt), prefix="target")
        if target_err is not None or y_true is None:
            target_unavailable_reasons[target_err or "invalid_target"] += 1
            cursor += step
            continue

        # 特徵與基準模型皆只允許讀取 <= origin_dt 的觀測
        feat_vec, feat_avail = extract_origin_features(
            scoped_series,
            origin_dt,
            min_valid_history_24h=min_valid_history_24h,
        )
        pers_val, pers_err = predict_persistence(scoped_series, origin_dt, horizon_h)
        seas_val, seas_err = predict_seasonal_naive(scoped_series, origin_dt, horizon_h)

        samples.append({
            "station_id": station_id,
            "origin_at_utc": origin_dt.isoformat(),
            "target_at_utc": target_dt.isoformat(),
            "target_at_local": target_dt.astimezone(TW).isoformat(),
            "horizon_h": horizon_h,
            "y_true": float(y_true),
            "features": feat_vec,
            "feature_availability": feat_avail,
            "persistence_pred": pers_val,
            "persistence_err": pers_err,
            "seasonal_pred": seas_val,
            "seasonal_err": seas_err,
        })
        cursor += step

    return {
        "station_id": station_id,
        "horizon_h": horizon_h,
        "start_target_utc": start_dt.isoformat(),
        "end_target_utc": end_dt.isoformat(),
        "timeline_hours": timeline_hours,
        "n_eligible": len(samples),
        "n_target_unavailable": timeline_hours - len(samples),
        "target_unavailable_reasons": dict(sorted(target_unavailable_reasons.items())),
        "samples": samples,
    }
