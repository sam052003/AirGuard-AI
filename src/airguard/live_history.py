"""W6c1｜Live 逐時 PM2.5 因果歷史融合契約與新鮮度門檻影響分析（零外網、零付費依賴）。

設計目標：
1. 解決官方 `AQX_P_13` 每日批次更新（實測滯後約 17 小時）無法單獨滿足 W3 線上新鮮度門檻
   （`max_observation_age_hours=2`、`min_valid_history_24h=6`）之結構性限制。
2. 定義嚴格可驗證之因果融合契約（`w6c.hourly_fusion.v1`），整合：
   - `AQX_P_13`：官方日更逐時 PM2.5（最高權威，優先序 1）
   - `AQX_P_488`：官方歷史逐時對照之當小時 `observed_pm25_ug_m3`（優先序 2）
   - `AQX_P_432`：經持久化之官方每小時快照中當小時 `observed_pm25_ug_m3`（優先序 3；絕不混用 `pm25_moving_avg_ug_m3` 或 `official_aqi`）
3. 嚴格防線：
   - 拒絕任何模型輸出、合成資料、移動平均窗（`moving_avg_24h`）、非 PM2.5 污染物或未知來源混入。
   - 嚴格區分 `observed_at_utc` 與 `available_at_utc`（`published_at_utc`／`retrieved_at_utc`），物理排除 `observed_at_utc > origin_at_utc` 與 `available_at_utc > as_of_utc`，杜絕時間洩漏。
   - 同測站同時刻衝突依預設 `flag_invalid` 標記為 `invalid` 且 `value_ug_m3=None`（並留存 `conflict_log`）；`AQX_P_13` 之官方 QC `invalid` 判決不可被低權威即時快照推翻。
   - 缺值與無效值一律維持 `None`，絕不補 0；單筆 `AQX_P_432` 觀測絕不回填偽造成 24 小時序列。
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any, Mapping, Sequence

from .moenv import (
    MAX_VALID_PM25_UG_M3,
    UTC,
    VALID_PM25_UNITS,
    quality_summary,
    validate_max_valid_pm25,
    validate_station_id,
)

HOURLY_FUSION_CONTRACT_VERSION = "w6c.hourly_fusion.v1"

# 權威優先序（數值越小越權威）：AQX_P_13（官方日更 QC 歸檔）> AQX_P_488（官方歷史逐時）> AQX_P_432（官方即時逐時快照）
TRUSTED_HOURLY_SOURCE_PRIORITY: dict[str, int] = {
    "AQX_P_13": 1,
    "AQX_P_488": 2,
    "AQX_P_432": 3,
}
ALLOWED_PM25_POLLUTANTS = frozenset({"PM2.5", "PM₂.₅"})
ALLOWED_QUALITY_FLAGS = frozenset({"ok", "missing", "invalid"})
ALLOWED_CONFLICT_POLICIES = frozenset({"flag_invalid", "prefer_authoritative"})


def _parse_explicit_utc(raw: Any, *, field_name: str) -> datetime:
    if isinstance(raw, datetime):
        if raw.tzinfo is None or raw.utcoffset() is None:
            raise ValueError(f"{field_name} 必須包含明確時區")
        return raw.astimezone(UTC)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{field_name} 不可為空")
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field_name} 時間戳格式無效：{raw!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} 必須包含明確時區（拒絕無時區時間戳）")
    return dt.astimezone(UTC)


def aqi_record_to_hourly_pm25_observation(
    record: Mapping[str, Any],
    *,
    retrieved_at_utc: str | datetime | None = None,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
) -> dict[str, Any]:
    """將已解析之官方 AQX_P_432 紀錄轉換為單一逐時 PM2.5 觀測槽位（僅取當小時 observed_pm25_ug_m3）。

    嚴格禁止：
    - 不使用 `pm25_moving_avg_ug_m3`（移動平均）或 `official_aqi`。
    - 缺值或無效值維持 `value_ug_m3=None`，絕不補 0。
    - 必須具備含明確時區之 `published_at_utc` 與 `retrieved_at_utc`。
    """
    if not isinstance(record, Mapping):
        raise ValueError("AQX_P_432 紀錄必須為物件")
    src = str(record.get("source_id") or "").strip()
    if src != "AQX_P_432":
        raise ValueError(f"僅接受 source_id='AQX_P_432' 之官方即時紀錄（實測：{src!r}）")

    sid = validate_station_id(str(record.get("station_id") or ""))
    pub_dt = _parse_explicit_utc(record.get("published_at_utc"), field_name="published_at_utc")
    if pub_dt.minute != 0 or pub_dt.second != 0 or pub_dt.microsecond != 0:
        raise ValueError("AQX_P_432 published_at_utc 非 UTC 整點時槽，拒絕猜測對齊")

    raw_ret = retrieved_at_utc if retrieved_at_utc is not None else record.get("retrieved_at_utc")
    ret_dt = _parse_explicit_utc(raw_ret, field_name="retrieved_at_utc")
    available_dt = max(pub_dt, ret_dt)

    max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)
    raw_val = record.get("observed_pm25_ug_m3")
    raw_status = str(record.get("pm25_status") or "").strip().lower()

    if raw_status == "invalid":
        value: float | None = None
        qflag = "invalid"
    elif raw_val is None or raw_status == "missing":
        value = None
        qflag = "missing"
    elif isinstance(raw_val, bool):
        value = None
        qflag = "invalid"
    else:
        try:
            fval = float(raw_val)
        except (TypeError, ValueError):
            value = None
            qflag = "invalid"
        else:
            if not math.isfinite(fval) or fval < 0.0 or (max_pm25 is not None and fval > max_pm25):
                value = None
                qflag = "invalid"
            else:
                value = fval
                qflag = "ok"

    return {
        "source_id": "AQX_P_432",
        "station_id": sid,
        "station_name": record.get("station_name"),
        "pollutant": "PM2.5",
        "value_ug_m3": value,
        "unit": "μg/m³",
        "quality_flag": qflag,
        "observed_at_utc": pub_dt.isoformat(),
        "published_at_utc": pub_dt.isoformat(),
        "retrieved_at_utc": ret_dt.isoformat(),
        "available_at_utc": available_dt.isoformat(),
        "averaging_window": "hourly",
        "fusion_version": HOURLY_FUSION_CONTRACT_VERSION,
    }


def fuse_hourly_pm25_observations(
    *,
    station_id: str,
    origin_at_utc: datetime,
    as_of_utc: datetime,
    records: Sequence[Any],
    on_conflict: str = "flag_invalid",
    conflict_tolerance_ug_m3: float = 0.1,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    require_provenance_timestamp: bool = True,
) -> dict[str, Any]:
    """依 w6c.hourly_fusion.v1 契約安全融合多官方來源之逐時 PM2.5 觀測序列。

    規則：
    - 嚴格檢查 `source_id ∈ {AQX_P_13, AQX_P_488, AQX_P_432}`、`pollutant == PM2.5`、`unit ∈ μg/m³`、`averaging_window == hourly`。
    - 物理排除 `observed_at_utc > origin_at_utc` 與 `available_at_utc > as_of_utc`（防止未來資訊與事後發布洩漏）。
    - 同站同時刻重疊：
      1. 數值一致（差值 `<= conflict_tolerance_ug_m3`）：保留較高權威來源並記錄於 `dedup_log`。
      2. 較高權威來源為 `invalid`（如 `AQX_P_13` 官方 QC 判定無效）：維持 `invalid`、`value_ug_m3=None`，絕不讓低權威即時快照推翻 QC。
      3. 一方為 `ok`、另一方為 `missing`：保留有效 `ok` 觀測並記錄於 `dedup_log`。
      4. 兩方皆為 `ok` 但數值分歧超過 `conflict_tolerance_ug_m3`：
         - 預設 `flag_invalid`：標記該時槽為 `invalid`、`value_ug_m3=None` 並寫入 `conflict_log`。
         - `prefer_authoritative`：不同優先序時取高權威來源並寫入 `conflict_log`；同優先序衝突仍標記 `invalid`。
    """
    sid = validate_station_id(station_id)
    origin_dt = _parse_explicit_utc(origin_at_utc, field_name="origin_at_utc")
    as_of_dt = _parse_explicit_utc(as_of_utc, field_name="as_of_utc")
    if on_conflict not in ALLOWED_CONFLICT_POLICIES:
        raise ValueError(f"不支援的衝突處理策略：{on_conflict!r}")
    if (
        isinstance(conflict_tolerance_ug_m3, bool)
        or not isinstance(conflict_tolerance_ug_m3, (int, float))
        or not math.isfinite(float(conflict_tolerance_ug_m3))
        or float(conflict_tolerance_ug_m3) < 0.0
    ):
        raise ValueError("conflict_tolerance_ug_m3 必須為非負有限數值")
    tol = float(conflict_tolerance_ug_m3)
    max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)

    rejection_errors: list[str] = []
    first_error_code: str | None = None
    dedup_log: list[dict[str, Any]] = []
    conflict_log: list[dict[str, Any]] = []
    slots: dict[datetime, dict[str, Any]] = {}

    audit: dict[str, Any] = {
        "contract_version": HOURLY_FUSION_CONTRACT_VERSION,
        "total_records_received": len(records),
        "other_station_records_ignored": 0,
        "future_observations_ignored": 0,
        "future_available_ignored": 0,
        "rejected_records": 0,
        "dedup_events": 0,
        "conflict_events": 0,
    }

    def _reject(code: str, msg: str) -> None:
        nonlocal first_error_code
        if first_error_code is None:
            first_error_code = code
        audit["rejected_records"] += 1
        rejection_errors.append(msg)

    for idx, raw in enumerate(records):
        if not isinstance(raw, Mapping):
            _reject("invalid_observation_record", f"第 {idx} 筆紀錄不是物件")
            continue

        rec_sid = str(raw.get("station_id") or "").strip()
        if rec_sid != sid:
            audit["other_station_records_ignored"] += 1
            continue

        src_id = str(raw.get("source_id") or "").strip()
        if src_id not in TRUSTED_HOURLY_SOURCE_PRIORITY:
            _reject(
                "untrusted_or_unknown_source",
                f"第 {idx} 筆紀錄 source_id={src_id!r} 非核准逐時官方來源（僅允許 {sorted(TRUSTED_HOURLY_SOURCE_PRIORITY)}）",
            )
            continue

        pollutant = str(raw.get("pollutant") or "").strip().upper().replace(" ", "")
        if pollutant not in ALLOWED_PM25_POLLUTANTS:
            _reject(
                "invalid_pollutant_schema",
                f"第 {idx} 筆紀錄 pollutant={raw.get('pollutant')!r} 非 PM2.5，拒絕混用 AQI 或其他污染物",
            )
            continue

        avg_win = str(raw.get("averaging_window") or "").strip().lower()
        if avg_win != "hourly":
            _reject(
                "invalid_averaging_window",
                f"第 {idx} 筆紀錄 averaging_window={raw.get('averaging_window')!r} 非 hourly，拒絕混用移動平均窗",
            )
            continue

        raw_unit = raw.get("unit") if raw.get("unit") is not None else raw.get("itemunit")
        if str(raw_unit or "").strip().replace(" ", "") not in VALID_PM25_UNITS:
            _reject("invalid_unit", f"第 {idx} 筆紀錄 unit={raw_unit!r} 非合法 μg/m³")
            continue

        try:
            obs_dt = _parse_explicit_utc(raw.get("observed_at_utc"), field_name="observed_at_utc")
        except ValueError as exc:
            _reject("invalid_observed_timestamp", f"第 {idx} 筆紀錄：{exc}")
            continue

        if obs_dt > origin_dt:
            audit["future_observations_ignored"] += 1
            continue

        # 驗證來源可得時間（available_at_utc / published_at_utc / retrieved_at_utc）
        pub_dt: datetime | None = None
        if raw.get("published_at_utc") is not None:
            try:
                pub_dt = _parse_explicit_utc(raw.get("published_at_utc"), field_name="published_at_utc")
            except ValueError as exc:
                _reject("invalid_provenance_timestamp", f"第 {idx} 筆紀錄：{exc}")
                continue

        ret_dt: datetime | None = None
        if raw.get("retrieved_at_utc") is not None:
            try:
                ret_dt = _parse_explicit_utc(raw.get("retrieved_at_utc"), field_name="retrieved_at_utc")
            except ValueError as exc:
                _reject("invalid_provenance_timestamp", f"第 {idx} 筆紀錄：{exc}")
                continue

        avail_dt: datetime | None = None
        if raw.get("available_at_utc") is not None:
            try:
                avail_dt = _parse_explicit_utc(raw.get("available_at_utc"), field_name="available_at_utc")
            except ValueError as exc:
                _reject("invalid_provenance_timestamp", f"第 {idx} 筆紀錄：{exc}")
                continue
        elif pub_dt is not None and ret_dt is not None:
            avail_dt = max(pub_dt, ret_dt)
        elif ret_dt is not None:
            avail_dt = ret_dt
        elif pub_dt is not None:
            avail_dt = pub_dt

        if require_provenance_timestamp and (avail_dt is None or ret_dt is None):
            _reject(
                "missing_provenance_timestamp",
                f"第 {idx} 筆紀錄（source_id={src_id}）缺少明確含時區之 retrieved_at_utc 或 available_at_utc 證據",
            )
            continue

        if avail_dt is not None and avail_dt > as_of_dt:
            audit["future_available_ignored"] += 1
            continue

        qflag = str(raw.get("quality_flag") or "").strip().lower()
        if qflag not in ALLOWED_QUALITY_FLAGS:
            _reject("invalid_quality_flag", f"第 {idx} 筆紀錄 quality_flag={raw.get('quality_flag')!r} 不合法")
            continue

        raw_val = raw.get("value_ug_m3")
        if qflag == "ok":
            if isinstance(raw_val, bool) or raw_val is None:
                _reject("invalid_observation_value", f"第 {idx} 筆紀錄 quality_flag=ok 但數值無效（{raw_val!r}）")
                continue
            try:
                fval = float(raw_val)
            except (TypeError, ValueError):
                _reject("invalid_observation_value", f"第 {idx} 筆紀錄數值無法解析（{raw_val!r}）")
                continue
            if not math.isfinite(fval) or fval < 0.0 or (max_pm25 is not None and fval > max_pm25):
                _reject("invalid_observation_value", f"第 {idx} 筆紀錄數值超出合理範圍（{raw_val!r}）")
                continue
            norm_val: float | None = fval
        else:
            if raw_val is not None:
                _reject(
                    "non_null_missing_or_invalid_value",
                    f"第 {idx} 筆紀錄 quality_flag={qflag!r} 但 value_ug_m3={raw_val!r} 非 null（禁止補 0）",
                )
                continue
            norm_val = None

        candidate = {
            "source_id": src_id,
            "station_id": sid,
            "station_name": raw.get("station_name"),
            "pollutant": "PM2.5",
            "value_ug_m3": norm_val,
            "unit": "μg/m³",
            "quality_flag": qflag,
            "observed_at_utc": obs_dt.isoformat(),
            "published_at_utc": pub_dt.isoformat() if pub_dt is not None else None,
            "retrieved_at_utc": ret_dt.isoformat() if ret_dt is not None else None,
            "available_at_utc": avail_dt.isoformat() if avail_dt is not None else None,
            "averaging_window": "hourly",
            "fusion_version": HOURLY_FUSION_CONTRACT_VERSION,
        }

        if obs_dt not in slots:
            slots[obs_dt] = candidate
            continue

        existing = slots[obs_dt]
        ex_pri = TRUSTED_HOURLY_SOURCE_PRIORITY[existing["source_id"]]
        ca_pri = TRUSTED_HOURLY_SOURCE_PRIORITY[candidate["source_id"]]

        # 若已存在衝突標記，維持 invalid
        if existing["quality_flag"] == "invalid" and existing.get("_conflict_flagged"):
            continue

        ex_flag = existing["quality_flag"]
        ca_flag = candidate["quality_flag"]

        # 規則 1：高權威來源判定 invalid（如官方 QC 剔除），不可被低權威快照推翻
        if (ex_flag == "invalid" and ex_pri <= ca_pri) or (ca_flag == "invalid" and ca_pri <= ex_pri):
            winner = existing if (ex_flag == "invalid" and ex_pri <= ca_pri) else candidate
            loser = candidate if winner is existing else existing
            if loser["quality_flag"] == "ok":
                conflict_log.append(
                    {
                        "station_id": sid,
                        "observed_at_utc": obs_dt.isoformat(),
                        "resolution": "qc_override_to_invalid",
                        "authoritative_source": winner["source_id"],
                        "discarded_source": loser["source_id"],
                        "discarded_value_ug_m3": loser["value_ug_m3"],
                    }
                )
            else:
                dedup_log.append(
                    {
                        "station_id": sid,
                        "observed_at_utc": obs_dt.isoformat(),
                        "resolution": "identical_invalid_kept_authoritative",
                        "kept_source": winner["source_id"],
                        "dropped_source": loser["source_id"],
                    }
                )
            slots[obs_dt] = winner
            continue

        # 規則 2：同為 missing
        if ex_flag == "missing" and ca_flag == "missing":
            winner = existing if ex_pri <= ca_pri else candidate
            loser = candidate if winner is existing else existing
            dedup_log.append(
                {
                    "station_id": sid,
                    "observed_at_utc": obs_dt.isoformat(),
                    "resolution": "identical_missing_kept_authoritative",
                    "kept_source": winner["source_id"],
                    "dropped_source": loser["source_id"],
                }
            )
            slots[obs_dt] = winner
            continue

        # 規則 3：一方 ok、另一方 missing -> 保留有效 ok
        if (ex_flag == "ok" and ca_flag == "missing") or (ca_flag == "ok" and ex_flag == "missing"):
            winner = existing if ex_flag == "ok" else candidate
            loser = candidate if winner is existing else existing
            dedup_log.append(
                {
                    "station_id": sid,
                    "observed_at_utc": obs_dt.isoformat(),
                    "resolution": "missing_filled_by_other_official_source",
                    "kept_source": winner["source_id"],
                    "dropped_source": loser["source_id"],
                    "value_ug_m3": winner["value_ug_m3"],
                }
            )
            slots[obs_dt] = winner
            continue

        # 規則 4：兩方皆為 ok -> 檢查數值差異
        assert existing["value_ug_m3"] is not None and candidate["value_ug_m3"] is not None
        diff = abs(float(existing["value_ug_m3"]) - float(candidate["value_ug_m3"]))
        if diff <= tol:
            winner = existing if ex_pri <= ca_pri else candidate
            loser = candidate if winner is existing else existing
            dedup_log.append(
                {
                    "station_id": sid,
                    "observed_at_utc": obs_dt.isoformat(),
                    "resolution": "consistent_ok_kept_authoritative",
                    "kept_source": winner["source_id"],
                    "dropped_source": loser["source_id"],
                    "abs_diff_ug_m3": round(diff, 4),
                }
            )
            slots[obs_dt] = winner
            continue

        # 數值顯著衝突（diff > tolerance）
        if on_conflict == "prefer_authoritative" and ex_pri != ca_pri:
            winner = existing if ex_pri < ca_pri else candidate
            loser = candidate if winner is existing else existing
            conflict_log.append(
                {
                    "station_id": sid,
                    "observed_at_utc": obs_dt.isoformat(),
                    "resolution": "conflict_preferred_authoritative",
                    "kept_source": winner["source_id"],
                    "kept_value_ug_m3": winner["value_ug_m3"],
                    "dropped_source": loser["source_id"],
                    "dropped_value_ug_m3": loser["value_ug_m3"],
                    "abs_diff_ug_m3": round(diff, 4),
                }
            )
            slots[obs_dt] = winner
        else:
            conflict_log.append(
                {
                    "station_id": sid,
                    "observed_at_utc": obs_dt.isoformat(),
                    "resolution": "conflict_flagged_invalid",
                    "source_a": existing["source_id"],
                    "value_a_ug_m3": existing["value_ug_m3"],
                    "source_b": candidate["source_id"],
                    "value_b_ug_m3": candidate["value_ug_m3"],
                    "abs_diff_ug_m3": round(diff, 4),
                }
            )
            flagged = dict(existing if ex_pri <= ca_pri else candidate)
            flagged["value_ug_m3"] = None
            flagged["quality_flag"] = "invalid"
            flagged["_conflict_flagged"] = True
            slots[obs_dt] = flagged

    # 移除內部暫存旗標並依時間排序
    ordered_obs: list[dict[str, Any]] = []
    source_breakdown: dict[str, int] = {}
    latest_valid_dt: datetime | None = None
    for dt in sorted(slots.keys()):
        row = {k: v for k, v in slots[dt].items() if not k.startswith("_")}
        ordered_obs.append(row)
        s_key = row["source_id"]
        source_breakdown[s_key] = source_breakdown.get(s_key, 0) + 1
        if row["quality_flag"] == "ok" and row["value_ug_m3"] is not None:
            if latest_valid_dt is None or dt > latest_valid_dt:
                latest_valid_dt = dt

    obs_age_h = (
        round((origin_dt - latest_valid_dt).total_seconds() / 3600.0, 2)
        if latest_valid_dt is not None
        else None
    )
    audit["dedup_events"] = len(dedup_log)
    audit["conflict_events"] = len(conflict_log)
    audit["fused_slots"] = len(ordered_obs)
    audit["latest_valid_observed_at_utc"] = latest_valid_dt.isoformat() if latest_valid_dt else None
    audit["observation_age_hours_from_origin"] = obs_age_h

    if first_error_code is not None:
        return {
            "contract_version": HOURLY_FUSION_CONTRACT_VERSION,
            "status": "unavailable",
            "reason": first_error_code,
            "station_id": sid,
            "origin_at_utc": origin_dt.isoformat(),
            "as_of_utc": as_of_dt.isoformat(),
            "observations": [],
            "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
            "source_breakdown": {},
            "dedup_log": dedup_log,
            "conflict_log": conflict_log,
            "rejection_errors": rejection_errors,
            "audit": audit,
        }

    qual = quality_summary(ordered_obs)
    accessible_range = (
        {
            "min_observed_at_utc": ordered_obs[0]["observed_at_utc"],
            "max_observed_at_utc": ordered_obs[-1]["observed_at_utc"],
        }
        if ordered_obs
        else None
    )
    return {
        "contract_version": HOURLY_FUSION_CONTRACT_VERSION,
        "status": "ok" if ordered_obs else "unavailable",
        "reason": None if ordered_obs else "no_causal_observations_available",
        "station_id": sid,
        "origin_at_utc": origin_dt.isoformat(),
        "as_of_utc": as_of_dt.isoformat(),
        "accessible_range": accessible_range,
        "observations": ordered_obs,
        "quality": qual,
        "source_breakdown": source_breakdown,
        "dedup_log": dedup_log,
        "conflict_log": conflict_log,
        "rejection_errors": [],
        "audit": audit,
    }


def evaluate_freshness_gate_on_oof_samples(
    oof_samples: Sequence[Mapping[str, Any]],
    *,
    max_observation_age_hours: int = 2,
    min_valid_history_24h: int = 6,
) -> dict[str, Any]:
    """對 5 折外樣本（OOF）Validation 預測紀錄計算線上新鮮度門檻條件下之 MAE 與資料覆蓋率影響。

    每筆 sample 須包含：`y_true`, `y_pred`, `observation_age_hours`, `valid_history_24h`, `has_lag_0h`。
    """
    total = len(oof_samples)

    def _subset_metrics(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        n = len(items)
        if n == 0:
            return {"n": 0, "coverage_ratio": 0.0, "mae_ug_m3": None, "rmse_ug_m3": None}
        abs_errs = [abs(float(x["y_pred"]) - float(x["y_true"])) for x in items]
        sq_errs = [(float(x["y_pred"]) - float(x["y_true"])) ** 2 for x in items]
        return {
            "n": n,
            "coverage_ratio": round(n / total, 4) if total > 0 else 0.0,
            "mae_ug_m3": round(sum(abs_errs) / n, 4),
            "rmse_ug_m3": round(math.sqrt(sum(sq_errs) / n), 4),
        }

    baseline_items = [
        s for s in oof_samples
        if s.get("y_pred") is not None and int(s.get("valid_history_24h") or 0) >= 1
    ]
    online_items = [
        s for s in oof_samples
        if s.get("y_pred") is not None
        and s.get("observation_age_hours") is not None
        and int(s["observation_age_hours"]) <= max_observation_age_hours
        and int(s.get("valid_history_24h") or 0) >= min_valid_history_24h
    ]
    lag0_present_items = [s for s in online_items if bool(s.get("has_lag_0h"))]
    lag0_missing_delayed_items = [
        s for s in online_items
        if (not bool(s.get("has_lag_0h")))
        and s.get("observation_age_hours") is not None
        and 1 <= int(s["observation_age_hours"]) <= max_observation_age_hours
    ]
    rejected_stale_or_sparse = len(baseline_items) - len(online_items)

    return {
        "n_eligible_targets": total,
        "online_policy": {
            "max_observation_age_hours": max_observation_age_hours,
            "min_valid_history_24h": min_valid_history_24h,
        },
        "baseline_w3_val_min1": _subset_metrics(baseline_items),
        "online_strict_gate": _subset_metrics(online_items),
        "online_lag0_present": _subset_metrics(lag0_present_items),
        "online_delayed_missing_lag0": _subset_metrics(lag0_missing_delayed_items),
        "rejected_by_online_gate_count": rejected_stale_or_sparse,
        "availability_evidence": "reconstructed_from_observed_at_not_true_publication_delay",
        "production_expected_error_verified": False,
    }
