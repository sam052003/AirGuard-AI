"""W2｜PM2.5 1／3／6h Baseline（Persistence、Seasonal Naive）、時間切分與前向回測。

嚴格遵守：
- 預測標的為官方 AQX_P_13 測站逐時 PM2.5（μg/m³），不混用官方 AQI 或移動平均 PM2.5_AVG。
- 明確分離「檔案完整性驗證（snapshot_integrity_verified）」與「官方來源證據（official_origin_evidence）」：
  本機快照 SHA256 一致僅代表與既有 manifest 內容一致，不代表已獨立加密驗證為官方 API 回應（official_origin_independently_verified 恆為 false）。
- 所有預測僅使用觀測時間 <= origin_at (t) 的歷史資料，嚴禁未來資訊洩漏。
- Seasonal Naive 依真實 UTC timestamp 查詢 t + h - 24h，絕不使用壓縮列索引偏移。
- 開發與 CI 預設僅評分 train 與 validation（Frozen Test 預設密封）；
  啟用 --evaluate-test 時**強制**提供既有 --split-manifest 並禁止同時覆蓋鎖（--save-split-manifest），
  完整核對全部輸入來源 SHA256、每站正規化序列 SHA256、站點集合、QC 參數與 UTC 切分邊界。
- 缺值、無效值或未觀測時槽絕不補 0 或內插；Skill 分母為 0 或無共同樣本時回傳 null + reason。
- 歷史資料無真實發布延遲時間戳，所有回測一律標記 backtest_mode="reconstructed_from_observed_at"。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from .moenv import (
    ALLOWED_DUPLICATE_POLICIES,
    LICENSE_NOTES,
    MAX_VALID_PM25_UG_M3,
    TW,
    UTC,
    VALID_PM25_UNITS,
    DataError,
    _timestamp,
    has_synthetic_payload_content,
    is_synthetic_payload,
    load_raw_snapshot,
    parse_hourly_pm25,
    quality_summary,
    station_month_quality_report,
    validate_max_valid_pm25,
    validate_station_id,
)

ALLOWED_HORIZONS: tuple[int, ...] = (1, 3, 6)
SEASONAL_PERIOD_HOURS = 24
BASELINE_MODELS: tuple[str, ...] = ("persistence", "seasonal_naive_24h")
ALLOWED_SOURCE_KINDS: tuple[str, ...] = ("auto", "local_snapshot", "local_unverified", "synthetic")
ELEVATED_PM25_THRESHOLD_UG_M3 = 35.5
W2_SCHEMA_VERSION = "w2.v2"
SPLIT_MANIFEST_VERSION = "w2.split.v2"


class DataLeakageError(ValueError):
    """偵測到使用預測起點之後（未來）資料或非時間先後切分之洩漏錯誤。"""


def _require_aware_utc(dt: datetime, *, name: str) -> datetime:
    """要求輸入 datetime 必須具明確時區（tzinfo 與 utcoffset 均非 None），避免跨機器推定本機時區。"""
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise DataError(f"{name} 必須包含明確時區資訊（不可為 naive datetime）")
    return dt.astimezone(UTC)


def assert_no_future_leakage(source_at: datetime, origin_at: datetime) -> None:
    """確保模型參考時間 source_at 不晚於預測起點 origin_at。"""
    src_utc = _require_aware_utc(source_at, name="source_at")
    ori_utc = _require_aware_utc(origin_at, name="origin_at")
    if src_utc > ori_utc:
        raise DataLeakageError(
            f"偵測到未來資料洩漏：source_at ({src_utc.isoformat()}) > origin_at ({ori_utc.isoformat()})"
        )


def _record_value_status(record: Mapping[str, Any] | None, *, prefix: str) -> tuple[float | None, str | None]:
    if record is None:
        return None, f"unobserved_{prefix}"
    flag = record.get("quality_flag")
    value = record.get("value_ug_m3")
    if flag == "ok" and value is not None:
        val = float(value)
        if math.isfinite(val) and val >= 0.0:
            return val, None
        return None, f"invalid_{prefix}"
    if flag == "missing":
        return None, f"missing_{prefix}"
    return None, f"invalid_{prefix}"


def predict_persistence(
    series: Mapping[datetime, Mapping[str, Any]],
    origin_at: datetime,
    horizon_h: int,
) -> tuple[float | None, str | None]:
    """Persistence Baseline：ŷ(t+h) = y(t)，依真實 UTC timestamp 查詢 origin_at。"""
    if horizon_h not in ALLOWED_HORIZONS:
        raise ValueError(f"不支援的預測時距：{horizon_h}（僅允許 {ALLOWED_HORIZONS}）")
    origin_utc = _require_aware_utc(origin_at, name="origin_at")
    source_at = origin_utc
    assert_no_future_leakage(source_at, origin_utc)
    return _record_value_status(series.get(source_at), prefix="origin")


def predict_seasonal_naive(
    series: Mapping[datetime, Mapping[str, Any]],
    origin_at: datetime,
    horizon_h: int,
    *,
    seasonal_period_hours: int = SEASONAL_PERIOD_HOURS,
) -> tuple[float | None, str | None]:
    """Seasonal Naive Baseline：ŷ(t+h) = y(t+h-24h)，依真實 UTC timestamp 查詢且嚴格驗證 source_at <= origin_at。"""
    if horizon_h not in ALLOWED_HORIZONS:
        raise ValueError(f"不支援的預測時距：{horizon_h}（僅允許 {ALLOWED_HORIZONS}）")
    if seasonal_period_hours <= 0:
        raise ValueError("seasonal_period_hours 必須大於零")
    origin_utc = _require_aware_utc(origin_at, name="origin_at")
    target_utc = origin_utc + timedelta(hours=horizon_h)
    source_at = target_utc - timedelta(hours=seasonal_period_hours)
    assert_no_future_leakage(source_at, origin_utc)
    return _record_value_status(series.get(source_at), prefix="seasonal_lag")


def compute_regression_metrics(
    observed: Sequence[float],
    predicted: Sequence[float],
) -> dict[str, float | None]:
    """計算 MAE、RMSE 與 bias（單位 μg/m³）；無有效樣本時回傳 None，嚴格防止 NaN/Inf/溢位。"""
    if len(observed) != len(predicted):
        raise ValueError("observed 與 predicted 長度必須相同")
    n = len(observed)
    if n == 0:
        return {"mae_ug_m3": None, "rmse_ug_m3": None, "bias_ug_m3": None}
    abs_err_sum = 0.0
    sq_err_sum = 0.0
    err_sum = 0.0
    for y_true, y_hat in zip(observed, predicted):
        if not (math.isfinite(y_true) and math.isfinite(y_hat)):
            raise DataError("指標計算輸入包含非有限數值（NaN 或 Infinity）")
        err = y_hat - y_true
        abs_err_sum += abs(err)
        sq_err_sum += err * err
        err_sum += err
    mae = abs_err_sum / n
    rmse = math.sqrt(sq_err_sum / n)
    bias = err_sum / n
    if not (math.isfinite(mae) and math.isfinite(rmse) and math.isfinite(bias)):
        raise DataError("指標計算發生數值溢位或非有限結果")
    return {
        "mae_ug_m3": round(mae, 6),
        "rmse_ug_m3": round(rmse, 6),
        "bias_ug_m3": round(bias, 6),
    }


def compute_skill_score(
    mae_model: float | None,
    mae_persistence: float | None,
    *,
    n_matched: int,
) -> tuple[float | None, str]:
    """計算 Skill_MAE = 1 - MAE_model / MAE_persistence；分母為 0 或無共同有效樣本時回傳 (None, reason)。"""
    if n_matched <= 0 or mae_model is None or mae_persistence is None:
        return None, "no_matched_pairs"
    if not (math.isfinite(mae_model) and math.isfinite(mae_persistence)):
        return None, "non_finite_error"
    if mae_persistence == 0.0:
        return None, "zero_persistence_mae"
    skill = 1.0 - (mae_model / mae_persistence)
    if not math.isfinite(skill):
        return None, "non_finite_skill"
    return round(skill, 6), "ok"


def _apply_source_kind_policy(
    provenance: dict[str, Any],
    *,
    source_kind: str,
    is_integrity_verified_snapshot: bool,
    detected_synthetic: bool,
) -> dict[str, Any]:
    """明確分離檔案完整性（snapshot_integrity_verified）與官方來源證據（official_origin_evidence）。

    本機離線快照與檔案之 official_origin_independently_verified 恆為 False（因無官方數位簽章）。
    """
    if source_kind not in ALLOWED_SOURCE_KINDS:
        raise ValueError(f"不支援的 source_kind：{source_kind}（允許 {ALLOWED_SOURCE_KINDS}）")
    updated = dict(provenance)
    updated["dataset_schema"] = "AQX_P_13"
    updated["is_raw_snapshot"] = bool(is_integrity_verified_snapshot)
    updated["detected_synthetic"] = bool(detected_synthetic)
    updated["snapshot_integrity_verified"] = bool(is_integrity_verified_snapshot)
    updated["official_origin_independently_verified"] = False

    if source_kind == "local_snapshot":
        if not is_integrity_verified_snapshot or detected_synthetic:
            raise DataError(
                "無法將非原始快照或合成資料標記為 local_snapshot；僅接受具 manifest.json 與原始分頁 SHA256 驗證之非合成快照"
            )
        updated["data_origin"] = "local_snapshot_integrity_verified"
        updated.setdefault("official_origin_evidence", "unverified_local_manifest_claim")
        return updated

    if source_kind == "synthetic":
        if is_integrity_verified_snapshot and not detected_synthetic:
            raise DataError(
                "拒絕將非合成原始快照強制標記為 synthetic（禁止透過 --source-kind synthetic 繞過來源核對與 Frozen Split Manifest 驗證）"
            )
        updated["data_origin"] = "synthetic"
        updated["source_id"] = "synthetic_aqx_p_13"
        updated["source_url"] = None
        updated["license_notes"] = None
        updated["official_origin_evidence"] = "synthetic_test_data"
        updated["authenticity_note"] = (
            "Synthetic fixture/snapshot for offline testing only; NOT official MOENV observations."
        )
        return updated

    if source_kind == "auto" and detected_synthetic:
        updated["data_origin"] = "synthetic"
        updated["source_id"] = "synthetic_aqx_p_13"
        updated["source_url"] = None
        updated["license_notes"] = None
        updated["official_origin_evidence"] = "synthetic_test_data"
        updated["authenticity_note"] = (
            "Synthetic fixture/snapshot for offline testing only; NOT official MOENV observations."
        )
        return updated

    if source_kind == "local_unverified" or not is_integrity_verified_snapshot:
        updated["data_origin"] = "local_unverified"
        updated["source_id"] = "local_unverified_aqx_p_13"
        updated["source_url"] = None
        updated["official_origin_evidence"] = "none_unverified_local_file"
        updated["authenticity_note"] = (
            "Local JSON/JSONL without raw snapshot manifest; neither snapshot integrity nor official origin is verified."
        )
        return updated

    # source_kind == "auto" and is_integrity_verified_snapshot and not detected_synthetic
    updated["data_origin"] = "local_snapshot_integrity_verified"
    updated.setdefault("official_origin_evidence", "unverified_local_manifest_claim")
    return updated


def _load_normalized_jsonl(
    jsonl_path: Path,
    *,
    station_id: str | None = None,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    source_kind: str = "auto",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)
    raw_bytes = jsonl_path.read_bytes()
    target_station = validate_station_id(station_id) if station_id else None
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for line_no, raw_line in enumerate(raw_bytes.decode("utf-8-sig").splitlines(), start=1):
        text = raw_line.strip()
        if not text:
            continue
        rec = json.loads(text)
        if not isinstance(rec, dict):
            raise DataError(f"JSONL 第 {line_no} 行不是物件")
        if str(rec.get("source_id") or "").upper() != "AQX_P_13":
            raise DataError(f"JSONL 第 {line_no} 行 source_id 不是 AQX_P_13，拒絕混入非逐時 PM2.5 資料")
        if str(rec.get("pollutant") or "").upper() != "PM2.5":
            raise DataError(f"JSONL 第 {line_no} 行 pollutant 不是 PM2.5")
        if str(rec.get("averaging_window") or "").lower() != "hourly":
            raise DataError(f"JSONL 第 {line_no} 行 averaging_window 不是 hourly，不可混用移動平均窗")
        raw_unit = rec.get("unit") if rec.get("unit") is not None else rec.get("itemunit")
        if raw_unit is not None and str(raw_unit).strip().replace(" ", "") not in VALID_PM25_UNITS:
            raise DataError(f"JSONL 第 {line_no} 行 unit={raw_unit!r} 不是可辨識的 μg/m³，拒絕自動換算")
        sid = str(rec.get("station_id") or "").strip()
        if not sid:
            raise DataError(f"JSONL 第 {line_no} 行缺少 station_id")
        if target_station and sid != target_station:
            continue
        obs_dt = _timestamp(rec.get("observed_at_utc"))
        obs_iso = obs_dt.isoformat()
        key = (sid, obs_iso)
        if key in seen:
            raise DataError(f"JSONL 出現重複測站時槽（station_id={sid}, observed_at_utc={obs_iso}）")
        seen.add(key)

        flag = str(rec.get("quality_flag") or "").strip().lower()
        val = rec.get("value_ug_m3")
        if flag == "ok" and val is not None:
            fval = float(val)
            if not math.isfinite(fval) or fval < 0.0 or (max_pm25 is not None and fval > max_pm25):
                fval = None
                flag = "invalid"
        else:
            fval = None
            if flag not in {"missing", "invalid"}:
                flag = "invalid"

        rows.append({
            "source_id": "AQX_P_13",
            "station_id": sid,
            "station_name": rec.get("station_name"),
            "pollutant": "PM2.5",
            "value_ug_m3": fval,
            "unit": "μg/m³",
            "quality_flag": flag,
            "observed_at_utc": obs_iso,
            "published_at_utc": None,
            "averaging_window": "hourly",
        })
    rows.sort(key=lambda r: (r["station_id"], r["observed_at_utc"]))
    detected_synthetic = is_synthetic_payload(path=jsonl_path, payload=rows)
    payload_synthetic = has_synthetic_payload_content(rows)
    unique_stations = sorted({r["station_id"] for r in rows})
    base_prov = {
        "query_params_without_api_key": {"input": str(jsonl_path), "input_format": "normalized_jsonl"},
        "retrieved_at_utc": datetime.now(UTC).isoformat(),
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "record_count": len(rows),
        "station_id": target_station or (unique_stations[0] if len(unique_stations) == 1 else None),
        "station_ids_present": unique_stations,
        "payload_synthetic_marker": payload_synthetic,
        "license_notes": LICENSE_NOTES,
        "schema_version": W2_SCHEMA_VERSION,
    }
    provenance = _apply_source_kind_policy(
        base_prov,
        source_kind=source_kind,
        is_integrity_verified_snapshot=False,
        detected_synthetic=detected_synthetic,
    )
    return rows, provenance


def load_hourly_pm25_source(
    input_path: Path,
    *,
    station_id: str | None = None,
    on_duplicate: str = "error",
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    source_kind: str = "auto",
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """從 W1 原始快照目錄／manifest.json、AQX_P_13 JSON 或正規化 JSONL 載入逐時 PM2.5 資料並分離完整性與來源證據。"""
    if on_duplicate not in ALLOWED_DUPLICATE_POLICIES:
        raise ValueError(f"不支援的重複資料處理策略：{on_duplicate}")
    if source_kind not in ALLOWED_SOURCE_KINDS:
        raise ValueError(f"不支援的 source_kind：{source_kind}")
    max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)
    validated_station = validate_station_id(station_id) if station_id else None
    duplicate_log: list[dict[str, Any]] = []

    if input_path.is_dir() or input_path.name == "manifest.json":
        snapshot = load_raw_snapshot(input_path, expected_dataset="AQX_P_13")
        rows = parse_hourly_pm25(
            snapshot["records"],
            on_duplicate=on_duplicate,
            duplicate_log=duplicate_log,
            station_id=validated_station,
            max_valid_pm25_ug_m3=max_pm25,
        )
        detected_synthetic = snapshot["provenance"].get("data_origin") == "synthetic"
        prov_with_stations = dict(snapshot["provenance"])
        prov_with_stations["station_ids_present"] = sorted({r["station_id"] for r in rows})
        provenance = _apply_source_kind_policy(
            prov_with_stations,
            source_kind=source_kind,
            is_integrity_verified_snapshot=True,
            detected_synthetic=detected_synthetic,
        )
        return rows, provenance, duplicate_log

    if input_path.suffix.lower() == ".jsonl":
        rows, provenance = _load_normalized_jsonl(
            input_path,
            station_id=validated_station,
            max_valid_pm25_ug_m3=max_pm25,
            source_kind=source_kind,
        )
        return rows, provenance, duplicate_log

    raw_bytes = input_path.read_bytes()
    payload = json.loads(raw_bytes.decode("utf-8-sig"))
    if isinstance(payload, dict) and isinstance(payload.get("pages"), list) and "records" not in payload:
        snapshot = load_raw_snapshot(input_path, expected_dataset="AQX_P_13")
        rows = parse_hourly_pm25(
            snapshot["records"],
            on_duplicate=on_duplicate,
            duplicate_log=duplicate_log,
            station_id=validated_station,
            max_valid_pm25_ug_m3=max_pm25,
        )
        detected_synthetic = snapshot["provenance"].get("data_origin") == "synthetic"
        prov_with_stations = dict(snapshot["provenance"])
        prov_with_stations["station_ids_present"] = sorted({r["station_id"] for r in rows})
        provenance = _apply_source_kind_policy(
            prov_with_stations,
            source_kind=source_kind,
            is_integrity_verified_snapshot=True,
            detected_synthetic=detected_synthetic,
        )
        return rows, provenance, duplicate_log

    rows = parse_hourly_pm25(
        payload,
        on_duplicate=on_duplicate,
        duplicate_log=duplicate_log,
        station_id=validated_station,
        max_valid_pm25_ug_m3=max_pm25,
    )
    detected_synthetic = is_synthetic_payload(path=input_path, payload=payload)
    payload_synthetic = has_synthetic_payload_content(payload)
    unique_stations = sorted({r["station_id"] for r in rows})
    base_prov = {
        "query_params_without_api_key": {"input": str(input_path), "input_format": "aqx_p_13_json"},
        "retrieved_at_utc": datetime.now(UTC).isoformat(),
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "record_count": len(rows),
        "station_id": validated_station or (unique_stations[0] if len(unique_stations) == 1 else None),
        "station_ids_present": unique_stations,
        "payload_synthetic_marker": payload_synthetic,
        "license_notes": LICENSE_NOTES,
        "schema_version": W2_SCHEMA_VERSION,
    }
    provenance = _apply_source_kind_policy(
        base_prov,
        source_kind=source_kind,
        is_integrity_verified_snapshot=False,
        detected_synthetic=detected_synthetic,
    )
    return rows, provenance, duplicate_log


def summarize_data_origin(provenances: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """彙整所有輸入來源的 data_origin、檔案完整性（snapshot_integrity_verified）與官方來源證據等級。"""
    if not provenances:
        return {
            "data_origin": "local_unverified",
            "snapshot_integrity_verified": False,
            "official_origin_independently_verified": False,
            "official_origin_evidence": "none_unverified_local_file",
        }
    origins = {str(p.get("data_origin") or "local_unverified") for p in provenances}
    if len(origins) == 1:
        origin_summary = next(iter(origins))
    else:
        origin_summary = "mixed_sources"

    evidences = {str(p.get("official_origin_evidence") or "none_unverified_local_file") for p in provenances}
    evidence_summary = next(iter(evidences)) if len(evidences) == 1 else "mixed_evidence"

    return {
        "data_origin": origin_summary,
        "snapshot_integrity_verified": all(bool(p.get("snapshot_integrity_verified")) for p in provenances),
        "official_origin_independently_verified": all(
            bool(p.get("official_origin_independently_verified")) for p in provenances
        ),
        "official_origin_evidence": evidence_summary,
    }


def compute_canonical_series_sha256(station_rows: Sequence[Mapping[str, Any]]) -> str:
    """計算單一測站正規化逐時序列的決定性 SHA256，確保任一輸入檔任一時槽變動均能被偵測。"""
    ordered = sorted(
        station_rows,
        key=lambda r: _timestamp(r["observed_at_utc"]).isoformat(),
    )
    canonical = [
        [
            _timestamp(r["observed_at_utc"]).isoformat(),
            r.get("value_ug_m3"),
            r.get("quality_flag"),
        ]
        for r in ordered
    ]
    encoded = json.dumps(canonical, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_chronological_splits(
    first_utc: datetime,
    last_utc: datetime,
    *,
    train_ratio: float = 0.70,
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
) -> dict[str, dict[str, Any]]:
    """依目標觀測時間連續切分約 70% train / 15% validation / 15% test，確保無重疊且時間嚴格遞增。"""
    start = _require_aware_utc(first_utc, name="first_utc")
    end = _require_aware_utc(last_utc, name="last_utc")
    if end < start:
        raise DataLeakageError("結束時間早於開始時間，無法建立時間切分")
    if not (math.isfinite(train_ratio) and math.isfinite(val_ratio) and math.isfinite(test_ratio)):
        raise ValueError("切分比例必須為有限正數")
    if train_ratio <= 0 or val_ratio <= 0 or test_ratio <= 0:
        raise ValueError("train_ratio、val_ratio、test_ratio 皆須大於零")
    if not math.isclose(train_ratio + val_ratio + test_ratio, 1.0, abs_tol=1e-6):
        raise ValueError("train_ratio + val_ratio + test_ratio 必須等於 1.0")

    total_hours = int((end - start).total_seconds() // 3600) + 1
    if total_hours < 3:
        raise DataError(f"時間序列總長度僅 {total_hours} 小時，不足以切分 train/validation/test")

    n_train = max(1, int(total_hours * train_ratio))
    n_val = max(1, int(total_hours * val_ratio))
    n_test = total_hours - n_train - n_val
    if n_test < 1:
        raise DataError("時間序列過短，無法產生非空 test 切分")

    train_start = start
    train_end = start + timedelta(hours=n_train - 1)
    val_start = train_end + timedelta(hours=1)
    val_end = val_start + timedelta(hours=n_val - 1)
    test_start = val_end + timedelta(hours=1)
    test_end = end

    if not (train_start <= train_end < val_start <= val_end < test_start <= test_end):
        raise DataLeakageError("時間切分邊界違反嚴格遞增與無重疊原則")

    def _entry(name: str, s_dt: datetime, e_dt: datetime, n_hrs: int, role: str) -> dict[str, Any]:
        return {
            "split": name,
            "evaluation_role": role,
            "timeline_hours": n_hrs,
            "timeline_ratio": round(n_hrs / total_hours, 6),
            "start_utc": s_dt.isoformat(),
            "end_utc": e_dt.isoformat(),
            "start_local": s_dt.astimezone(TW).isoformat(),
            "end_local": e_dt.astimezone(TW).isoformat(),
            "_start_dt": s_dt,
            "_end_dt": e_dt,
        }

    return {
        "train": _entry("train", train_start, train_end, n_train, "historical_reference_fit_window"),
        "validation": _entry("validation", val_start, val_end, n_val, "rolling_origin_development_validation"),
        "test": _entry("test", test_start, test_end, n_test, "frozen_holdout_manifest_gated"),
    }


def _evaluate_window_for_horizon(
    series: Mapping[datetime, Mapping[str, Any]],
    start_dt: datetime,
    end_dt: datetime,
    horizon_h: int,
    *,
    top_failure_limit: int = 5,
) -> dict[str, Any]:
    """評估單一時間區間 [start_dt, end_dt] 與單一時距 h 的 Persistence 與 Seasonal Naive。

    嚴格防洩漏：僅建立 timestamp <= end_dt 的視圖 allowed_series，且每次預測強制檢查 source_at <= origin_at < target_at。
    """
    allowed_series = {dt: rec for dt, rec in series.items() if dt <= end_dt}

    step = timedelta(hours=1)
    horizon_delta = timedelta(hours=horizon_h)
    timeline_hours = int((end_dt - start_dt).total_seconds() // 3600) + 1

    target_unavailable_reasons: Counter[str] = Counter()
    model_obs: dict[str, list[float]] = {m: [] for m in BASELINE_MODELS}
    model_pred: dict[str, list[float]] = {m: [] for m in BASELINE_MODELS}
    model_skip_reasons: dict[str, Counter[str]] = {m: Counter() for m in BASELINE_MODELS}
    model_errors: dict[str, list[dict[str, Any]]] = {m: [] for m in BASELINE_MODELS}

    matched_obs: list[float] = []
    matched_pers: list[float] = []
    matched_seas: list[float] = []
    regime_pairs: dict[str, dict[str, list[float]]] = {
        "normal_lt_35_5": {"obs": [], "persistence": [], "seasonal_naive_24h": []},
        "elevated_ge_35_5": {"obs": [], "persistence": [], "seasonal_naive_24h": []},
    }

    n_eligible = 0
    cursor = start_dt
    while cursor <= end_dt:
        target_dt = cursor
        origin_dt = target_dt - horizon_delta
        y_true, target_err = _record_value_status(allowed_series.get(target_dt), prefix="target")
        if target_err is not None or y_true is None:
            target_unavailable_reasons[target_err or "invalid_target"] += 1
            cursor += step
            continue

        n_eligible += 1
        pers_val, pers_err = predict_persistence(allowed_series, origin_dt, horizon_h)
        seas_val, seas_err = predict_seasonal_naive(allowed_series, origin_dt, horizon_h)

        for model_name, pred_val, pred_err in (
            ("persistence", pers_val, pers_err),
            ("seasonal_naive_24h", seas_val, seas_err),
        ):
            if pred_err is not None or pred_val is None:
                model_skip_reasons[model_name][pred_err or "missing_input"] += 1
            else:
                model_obs[model_name].append(y_true)
                model_pred[model_name].append(pred_val)
                abs_err = abs(pred_val - y_true)
                model_errors[model_name].append({
                    "origin_at_utc": origin_dt.isoformat(),
                    "target_at_utc": target_dt.isoformat(),
                    "target_at_local": target_dt.astimezone(TW).isoformat(),
                    "observed_pm25_ug_m3": round(y_true, 4),
                    "predicted_pm25_ug_m3": round(pred_val, 4),
                    "abs_error_ug_m3": round(abs_err, 4),
                })

        if pers_val is not None and seas_val is not None:
            matched_obs.append(y_true)
            matched_pers.append(pers_val)
            matched_seas.append(seas_val)
            bucket = (
                "elevated_ge_35_5"
                if y_true >= ELEVATED_PM25_THRESHOLD_UG_M3
                else "normal_lt_35_5"
            )
            regime_pairs[bucket]["obs"].append(y_true)
            regime_pairs[bucket]["persistence"].append(pers_val)
            regime_pairs[bucket]["seasonal_naive_24h"].append(seas_val)

        cursor += step

    per_model_results: dict[str, Any] = {}
    for model_name in BASELINE_MODELS:
        n_pred = len(model_obs[model_name])
        n_miss = n_eligible - n_pred
        metrics = compute_regression_metrics(model_obs[model_name], model_pred[model_name])
        per_model_results[model_name] = {
            "n_eligible": n_eligible,
            "n_predicted": n_pred,
            "n_missing": n_miss,
            "coverage_over_eligible": round(n_pred / n_eligible, 6) if n_eligible else None,
            **metrics,
            "skip_reasons": dict(sorted(model_skip_reasons[model_name].items())),
        }

    n_matched = len(matched_obs)
    pers_matched_metrics = compute_regression_metrics(matched_obs, matched_pers)
    seas_matched_metrics = compute_regression_metrics(matched_obs, matched_seas)
    pers_skill, pers_skill_reason = compute_skill_score(
        pers_matched_metrics["mae_ug_m3"],
        pers_matched_metrics["mae_ug_m3"],
        n_matched=n_matched,
    )
    seas_skill, seas_skill_reason = compute_skill_score(
        seas_matched_metrics["mae_ug_m3"],
        pers_matched_metrics["mae_ug_m3"],
        n_matched=n_matched,
    )

    regime_summary: dict[str, Any] = {}
    for bucket_name, bucket_data in regime_pairs.items():
        bn = len(bucket_data["obs"])
        bp = compute_regression_metrics(bucket_data["obs"], bucket_data["persistence"])
        bs = compute_regression_metrics(bucket_data["obs"], bucket_data["seasonal_naive_24h"])
        bs_skill, bs_reason = compute_skill_score(
            bs["mae_ug_m3"], bp["mae_ug_m3"], n_matched=bn
        )
        regime_summary[bucket_name] = {
            "n_matched": bn,
            "persistence": bp,
            "seasonal_naive_24h": {
                **bs,
                "skill_mae": bs_skill,
                "skill_reason": bs_reason,
            },
        }

    top_failures = {
        model_name: sorted(
            model_errors[model_name],
            key=lambda e: (-e["abs_error_ug_m3"], e["target_at_utc"]),
        )[:top_failure_limit]
        for model_name in BASELINE_MODELS
    }

    return {
        "horizon_h": horizon_h,
        "timeline_hours": timeline_hours,
        "n_eligible": n_eligible,
        "n_target_unavailable": timeline_hours - n_eligible,
        "target_unavailable_reasons": dict(sorted(target_unavailable_reasons.items())),
        "models": per_model_results,
        "matched_comparison": {
            "n_eligible": n_eligible,
            "n_matched": n_matched,
            "n_unmatched_within_eligible": n_eligible - n_matched,
            "persistence": {
                **pers_matched_metrics,
                "skill_mae": pers_skill,
                "skill_reason": pers_skill_reason,
            },
            "seasonal_naive_24h": {
                **seas_matched_metrics,
                "skill_mae": seas_skill,
                "skill_reason": seas_skill_reason,
            },
        },
        "regime_breakdown_matched": regime_summary,
        "top_failure_cases": top_failures,
    }


def _evaluate_rolling_origin_validation(
    series: Mapping[datetime, Mapping[str, Any]],
    val_start: datetime,
    val_end: datetime,
    horizons: Sequence[int],
    *,
    rolling_folds: int = 5,
) -> list[dict[str, Any]]:
    """將 validation 區間依時間先後切分為 rolling-origin 前向評估折數（絕不接觸 test 資料）。"""
    if rolling_folds < 1:
        raise ValueError("rolling_folds 必須至少為 1")
    total_val_hours = int((val_end - val_start).total_seconds() // 3600) + 1
    actual_folds = min(rolling_folds, total_val_hours)
    base_size = total_val_hours // actual_folds
    remainder = total_val_hours % actual_folds

    folds: list[dict[str, Any]] = []
    offset = 0
    for fold_idx in range(actual_folds):
        fold_len = base_size + (1 if fold_idx < remainder else 0)
        f_start = val_start + timedelta(hours=offset)
        f_end = f_start + timedelta(hours=fold_len - 1)
        offset += fold_len

        per_h: dict[str, Any] = {}
        for h in horizons:
            res = _evaluate_window_for_horizon(series, f_start, f_end, h, top_failure_limit=0)
            per_h[f"{h}h"] = {
                "n_eligible": res["n_eligible"],
                "n_matched": res["matched_comparison"]["n_matched"],
                "persistence": res["matched_comparison"]["persistence"],
                "seasonal_naive_24h": res["matched_comparison"]["seasonal_naive_24h"],
            }
        folds.append({
            "fold_index": fold_idx + 1,
            "timeline_hours": fold_len,
            "start_utc": f_start.isoformat(),
            "end_utc": f_end.isoformat(),
            "start_local": f_start.astimezone(TW).isoformat(),
            "end_local": f_end.astimezone(TW).isoformat(),
            "horizons": per_h,
        })
    return folds


def evaluate_station_baselines(
    rows: list[dict[str, Any]],
    *,
    horizons: Sequence[int] = ALLOWED_HORIZONS,
    train_ratio: float = 0.70,
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
    rolling_folds: int = 5,
    duplicate_log: list[dict[str, Any]] | None = None,
    max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    evaluate_test: bool = False,
) -> dict[str, Any]:
    """對輸入的逐時 PM2.5 紀錄分站執行 70/15/15 時間切分與 validation rolling-origin；預設密封 test，須明示 evaluate_test=True 才評分。"""
    for h in horizons:
        if h not in ALLOWED_HORIZONS:
            raise ValueError(f"不支援的預測時距：{h}（僅允許 {ALLOWED_HORIZONS}）")
    max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)
    if not rows:
        raise DataError("沒有任何逐時 PM2.5 資料可供評估")

    by_station: dict[str, dict[datetime, dict[str, Any]]] = defaultdict(dict)
    by_station_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    station_names: dict[str, str | None] = {}

    for rec in rows:
        sid = str(rec["station_id"]).strip()
        dt_utc = _timestamp(rec["observed_at_utc"])
        if dt_utc in by_station[sid]:
            raise DataError(f"測站 {sid} 在 {dt_utc.isoformat()} 出現重複時槽")
        by_station[sid][dt_utc] = rec
        by_station_rows[sid].append(rec)
        station_names.setdefault(sid, rec.get("station_name"))

    evaluated_splits: tuple[str, ...] = ("train", "validation", "test") if evaluate_test else ("train", "validation")

    station_reports: list[dict[str, Any]] = []
    for sid in sorted(by_station.keys(), key=lambda x: (0, int(x)) if x.isdigit() else (1, x)):
        series = by_station[sid]
        dts = sorted(series.keys())
        first_utc, last_utc = dts[0], dts[-1]
        splits_internal = compute_chronological_splits(
            first_utc,
            last_utc,
            train_ratio=train_ratio,
            val_ratio=val_ratio,
            test_ratio=test_ratio,
        )

        splits_public: dict[str, Any] = {}
        split_metrics: dict[str, Any] = {}
        for split_name in ("train", "validation", "test"):
            sp = splits_internal[split_name]
            splits_public[split_name] = {k: v for k, v in sp.items() if not k.startswith("_")}
            if split_name in evaluated_splits:
                split_metrics[split_name] = {
                    f"{h}h": _evaluate_window_for_horizon(series, sp["_start_dt"], sp["_end_dt"], h)
                    for h in horizons
                }
            else:
                split_metrics[split_name] = {
                    "status": "sealed_not_evaluated",
                    "reason": "Frozen test split is sealed by default during development; pass --evaluate-test together with an existing --split-manifest to unseal.",
                }

        val_rolling = _evaluate_rolling_origin_validation(
            series,
            splits_internal["validation"]["_start_dt"],
            splits_internal["validation"]["_end_dt"],
            horizons,
            rolling_folds=rolling_folds,
        )

        st_dup_log = [d for d in (duplicate_log or []) if str(d.get("station_id")) == sid]
        st_quality = quality_summary(by_station_rows[sid])
        st_month_report = station_month_quality_report(
            by_station_rows[sid],
            duplicate_log=st_dup_log,
            max_valid_pm25_ug_m3=max_pm25,
        )
        canonical_sha = compute_canonical_series_sha256(by_station_rows[sid])

        station_reports.append({
            "station_id": sid,
            "station_name": station_names.get(sid),
            "backtest_mode": "reconstructed_from_observed_at",
            "test_split_unsealed": bool(evaluate_test),
            "canonical_series_sha256": canonical_sha,
            "data_window": {
                "first_observed_at_utc": first_utc.isoformat(),
                "last_observed_at_utc": last_utc.isoformat(),
                "first_observed_at_local": first_utc.astimezone(TW).isoformat(),
                "last_observed_at_local": last_utc.astimezone(TW).isoformat(),
                "total_timeline_hours": int((last_utc - first_utc).total_seconds() // 3600) + 1,
            },
            "quality_summary": st_quality,
            "station_month_summary": st_month_report["stations"][0],
            "splits": splits_public,
            "metrics_by_split": split_metrics,
            "validation_rolling_origin": val_rolling,
        })

    return {
        "schema_version": W2_SCHEMA_VERSION,
        "backtest_mode": "reconstructed_from_observed_at",
        "evaluation_phase": "final_holdout_test_unsealed" if evaluate_test else "development_validation_only",
        "test_split_unsealed": bool(evaluate_test),
        "split_config": {
            "split_by": "target_observed_at_utc",
            "train_ratio": train_ratio,
            "val_ratio": val_ratio,
            "test_ratio": test_ratio,
            "rolling_origin_folds": rolling_folds,
            "test_evaluation_policy": (
                "manifest_verified_holdout_unsealed"
                if evaluate_test
                else "sealed_validation_only_default"
            ),
        },
        "horizons": list(horizons),
        "models": list(BASELINE_MODELS),
        "elevated_pm25_threshold_ug_m3": ELEVATED_PM25_THRESHOLD_UG_M3,
        "qc_thresholds": {
            "min_valid_pm25_ug_m3": 0.0,
            "max_valid_pm25_ug_m3": max_pm25,
            "threshold_type": "configurable_qc_heuristic",
        },
        "stations": station_reports,
    }


def build_split_manifest(
    evaluation: Mapping[str, Any],
    provenances: Sequence[Mapping[str, Any]],
    *,
    on_duplicate: str,
    max_valid_pm25_ug_m3: float | None,
) -> dict[str, Any]:
    """建立可重用且不含敏感資訊／原始資料之 Frozen Split Manifest（v2）。

    完整鎖定：
    - 全部輸入來源之有序 SHA256 清單（all_source_sha256s，不覆蓋同測站先前輸入）
    - 精確站點集合（station_ids）
    - 每站所有貢獻來源之有序 SHA256 清單（source_sha256s）與正規化序列 SHA256（canonical_series_sha256）
    - 檔案完整性與官方來源證據等級、QC 參數與各站 UTC 切分邊界
    """
    max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)

    # 收集每站對應之所有來源 SHA256（絕不覆蓋同站較早來源）
    sources_by_station: dict[str, list[dict[str, Any]]] = defaultdict(list)
    all_source_sha256s: list[str] = []
    for p in provenances:
        sha = str(p.get("sha256") or "")
        all_source_sha256s.append(sha)
        st_ids = p.get("station_ids_present")
        if isinstance(st_ids, Sequence) and not isinstance(st_ids, (str, bytes)) and st_ids:
            target_sids = [str(x) for x in st_ids]
        elif p.get("station_id") is not None:
            target_sids = [str(p["station_id"])]
        else:
            target_sids = [str(st["station_id"]) for st in evaluation.get("stations", [])]
        for sid in target_sids:
            sources_by_station[sid].append({
                "sha256": sha,
                "data_origin": p.get("data_origin"),
                "snapshot_integrity_verified": bool(p.get("snapshot_integrity_verified", False)),
                "official_origin_independently_verified": bool(
                    p.get("official_origin_independently_verified", False)
                ),
                "official_origin_evidence": p.get("official_origin_evidence"),
            })

    origin_summary = summarize_data_origin(provenances)
    stations_lock: dict[str, Any] = {}
    station_ids_sorted: list[str] = []
    for st in evaluation.get("stations", []):
        sid = str(st["station_id"])
        station_ids_sorted.append(sid)
        st_sources = sorted(
            sources_by_station.get(sid, []),
            key=lambda x: str(x["sha256"]),
        )
        st_shas = [str(x["sha256"]) for x in st_sources]
        stations_lock[sid] = {
            "station_id": sid,
            "station_name": st.get("station_name"),
            "source_sha256s": st_shas,
            "canonical_series_sha256": st.get("canonical_series_sha256"),
            "first_observed_at_utc": st["data_window"]["first_observed_at_utc"],
            "last_observed_at_utc": st["data_window"]["last_observed_at_utc"],
            "total_timeline_hours": st["data_window"]["total_timeline_hours"],
            "splits": {
                sp_name: {
                    "start_utc": st["splits"][sp_name]["start_utc"],
                    "end_utc": st["splits"][sp_name]["end_utc"],
                    "timeline_hours": st["splits"][sp_name]["timeline_hours"],
                }
                for sp_name in ("train", "validation", "test")
            },
        }

    return {
        "manifest_version": SPLIT_MANIFEST_VERSION,
        "backtest_mode": "reconstructed_from_observed_at",
        "data_origin": origin_summary["data_origin"],
        "snapshot_integrity_verified": origin_summary["snapshot_integrity_verified"],
        "official_origin_independently_verified": origin_summary["official_origin_independently_verified"],
        "official_origin_evidence": origin_summary["official_origin_evidence"],
        "all_source_sha256s": sorted(all_source_sha256s),
        "station_ids": sorted(station_ids_sorted, key=lambda x: (0, int(x)) if x.isdigit() else (1, x)),
        "split_config": {
            "split_by": evaluation["split_config"]["split_by"],
            "train_ratio": evaluation["split_config"]["train_ratio"],
            "val_ratio": evaluation["split_config"]["val_ratio"],
            "test_ratio": evaluation["split_config"]["test_ratio"],
            "rolling_origin_folds": evaluation["split_config"]["rolling_origin_folds"],
        },
        "qc_options": {
            "on_duplicate": on_duplicate,
            "max_valid_pm25_ug_m3": max_pm25,
        },
        "stations": stations_lock,
    }


def verify_split_manifest(
    manifest: Mapping[str, Any],
    evaluation: Mapping[str, Any],
    provenances: Sequence[Mapping[str, Any]],
    *,
    on_duplicate: str,
    max_valid_pm25_ug_m3: float | None,
) -> dict[str, Any]:
    """嚴格驗證全部輸入來源 SHA256、站點集合、每站序列 SHA256、QC 參數與 UTC 切分邊界。"""
    if manifest.get("manifest_version") != SPLIT_MANIFEST_VERSION:
        raise DataError(
            f"Frozen split manifest 版本不符（預期 {SPLIT_MANIFEST_VERSION}，實得 {manifest.get('manifest_version')}）"
        )
    current = build_split_manifest(
        evaluation,
        provenances,
        on_duplicate=on_duplicate,
        max_valid_pm25_ug_m3=max_valid_pm25_ug_m3,
    )
    if manifest.get("split_config") != current["split_config"]:
        raise DataError(
            f"Frozen split manifest 驗證失敗：切分設定不符（鎖定={manifest.get('split_config')}，當前={current['split_config']}）"
        )
    if manifest.get("qc_options") != current["qc_options"]:
        raise DataError(
            f"Frozen split manifest 驗證失敗：QC 參數不符（鎖定={manifest.get('qc_options')}，當前={current['qc_options']}）"
        )
    locked_stations = manifest.get("stations")
    if not isinstance(locked_stations, Mapping):
        raise DataError("Frozen split manifest 缺少 stations 定義")

    locked_station_set = set(locked_stations.keys())
    current_station_set = set(current["stations"].keys())
    if locked_station_set != current_station_set:
        raise DataError(
            f"Frozen split manifest 驗證失敗：站點集合不符（鎖定={sorted(locked_station_set)}，當前={sorted(current_station_set)}）"
        )

    if manifest.get("all_source_sha256s") != current["all_source_sha256s"]:
        raise DataError(
            "Frozen split manifest 驗證失敗：輸入來源 SHA256 集合不符"
            f"（鎖定={manifest.get('all_source_sha256s')}，當前={current['all_source_sha256s']}）"
        )

    for sid, cur_st in current["stations"].items():
        exp_st = locked_stations[sid]
        if exp_st.get("source_sha256s") != cur_st.get("source_sha256s"):
            raise DataError(
                f"Frozen split manifest 驗證失敗：測站 {sid} 來源 SHA256 清單不符"
                f"（鎖定={exp_st.get('source_sha256s')}，當前={cur_st.get('source_sha256s')}）"
            )
        if exp_st.get("canonical_series_sha256") != cur_st.get("canonical_series_sha256"):
            raise DataError(
                f"Frozen split manifest 驗證失敗：測站 {sid} 正規化序列 SHA256 不符"
                f"（鎖定={exp_st.get('canonical_series_sha256')}，當前={cur_st.get('canonical_series_sha256')}）"
            )
        if exp_st.get("splits") != cur_st.get("splits"):
            raise DataError(
                f"Frozen split manifest 驗證失敗：測站 {sid} 時間切分邊界不符"
            )
    return {
        "verified": True,
        "manifest_version": SPLIT_MANIFEST_VERSION,
        "stations_verified": current["station_ids"],
        "sources_verified_count": len(current["all_source_sha256s"]),
    }


def flatten_metrics_to_csv_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """將 W2 評估報告攤平為 CSV 列（僅輸出已評分之 split，跳過未解封之 sealed test）。"""
    csv_rows: list[dict[str, Any]] = []
    for st in report.get("stations", []):
        sid = st["station_id"]
        sname = st.get("station_name") or ""
        for split_name in ("train", "validation", "test"):
            sp_data = st["metrics_by_split"].get(split_name)
            if not isinstance(sp_data, Mapping) or sp_data.get("status") == "sealed_not_evaluated":
                continue
            for h_key, h_data in sp_data.items():
                h_val = h_data["horizon_h"]
                for model_name in BASELINE_MODELS:
                    m = h_data["models"][model_name]
                    csv_rows.append({
                        "station_id": sid,
                        "station_name": sname,
                        "split": split_name,
                        "horizon_h": h_val,
                        "evaluation_scope": "all_available_for_model",
                        "model": model_name,
                        "n_eligible": m["n_eligible"],
                        "n_predicted": m["n_predicted"],
                        "n_missing": m["n_missing"],
                        "mae_ug_m3": m["mae_ug_m3"],
                        "rmse_ug_m3": m["rmse_ug_m3"],
                        "bias_ug_m3": m["bias_ug_m3"],
                        "skill_mae": None,
                        "skill_reason": "not_matched_scope",
                    })
                mc = h_data["matched_comparison"]
                for model_name in BASELINE_MODELS:
                    m = mc[model_name]
                    csv_rows.append({
                        "station_id": sid,
                        "station_name": sname,
                        "split": split_name,
                        "horizon_h": h_val,
                        "evaluation_scope": "matched_pairs",
                        "model": model_name,
                        "n_eligible": mc["n_eligible"],
                        "n_predicted": mc["n_matched"],
                        "n_missing": mc["n_unmatched_within_eligible"],
                        "mae_ug_m3": m["mae_ug_m3"],
                        "rmse_ug_m3": m["rmse_ug_m3"],
                        "bias_ug_m3": m["bias_ug_m3"],
                        "skill_mae": m["skill_mae"],
                        "skill_reason": m["skill_reason"],
                    })
    return csv_rows


def _git_head_sha() -> str | None:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard W2｜PM2.5 1/3/6h Persistence 與 Seasonal Naive 時序回測工具"
    )
    parser.add_argument(
        "--input",
        type=Path,
        nargs="+",
        required=True,
        help="輸入一或多個 W1 AQX_P_13 原始快照目錄／manifest.json、JSON 或正規化 JSONL",
    )
    parser.add_argument("--station-id", type=str, help="篩選特定官方測站數字代碼（如 32）")
    parser.add_argument(
        "--source-kind",
        choices=list(ALLOWED_SOURCE_KINDS),
        default="auto",
        help="來源分類政策（預設 auto：自動區分 local_snapshot_integrity_verified / local_unverified / synthetic）",
    )
    parser.add_argument(
        "--on-duplicate",
        choices=sorted(ALLOWED_DUPLICATE_POLICIES),
        default="error",
        help="AQX_P_13 同站同時刻重複紀錄處理策略（預設 error）",
    )
    parser.add_argument(
        "--max-pm25",
        type=float,
        default=MAX_VALID_PM25_UG_M3,
        help=f"PM2.5 可調整 QC 啟發式上限門檻（μg/m³，預設 {MAX_VALID_PM25_UG_M3}；必須為有限正數）",
    )
    parser.add_argument(
        "--disable-max-pm25",
        action="store_true",
        help="停用 PM2.5 上限 QC 啟發式裁切",
    )
    parser.add_argument("--train-ratio", type=float, default=0.70, help="訓練集時間比例（預設 0.70）")
    parser.add_argument("--val-ratio", type=float, default=0.15, help="驗證集時間比例（預設 0.15）")
    parser.add_argument("--test-ratio", type=float, default=0.15, help="測試集時間比例（預設 0.15）")
    parser.add_argument("--rolling-folds", type=int, default=5, help="Validation rolling-origin 折數（預設 5）")
    parser.add_argument(
        "--evaluate-test",
        action="store_true",
        help="明確解封並評分凍結測試集（必須同時提供既有 --split-manifest，且不可同時使用 --save-split-manifest）",
    )
    parser.add_argument(
        "--split-manifest",
        type=Path,
        help="指定既有的 Frozen Split Manifest JSON，強制核對全部來源 SHA256、站點集合、QC 門檻與 UTC 切分邊界",
    )
    parser.add_argument(
        "--save-split-manifest",
        type=Path,
        help="將本次凍結之 Split Manifest 寫出至指定 JSON 路徑（僅限開發模式，不可與 --evaluate-test 併用）",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="輸出 w2_baseline_report.json 與 w2_baseline_metrics.csv 的目錄（建議位於 experiments/outputs/）",
    )
    args = parser.parse_args(argv)

    try:
        # 強制 Frozen Test 保護：無既有 --split-manifest 或試圖同時重建鎖時，立即拒絕解封 Test
        if args.evaluate_test:
            if not args.split_manifest:
                raise ValueError(
                    "啟用 --evaluate-test 時必須同時提供既有的 --split-manifest 進行鎖定驗證，禁止無鎖解封測試集"
                )
            if args.save_split_manifest:
                raise ValueError(
                    "啟用 --evaluate-test 時不可同時使用 --save-split-manifest 重新建立或覆蓋切分鎖"
                )

        effective_max_pm25 = validate_max_valid_pm25(None if args.disable_max_pm25 else args.max_pm25)
        all_rows: list[dict[str, Any]] = []
        provenances: list[dict[str, Any]] = []
        all_dup_logs: list[dict[str, Any]] = []

        for path in args.input:
            rows, prov, dup_log = load_hourly_pm25_source(
                path,
                station_id=args.station_id,
                on_duplicate=args.on_duplicate,
                max_valid_pm25_ug_m3=effective_max_pm25,
                source_kind=args.source_kind,
            )
            all_rows.extend(rows)
            provenances.append(prov)
            all_dup_logs.extend(dup_log)

        # 先以密封模式建立切分與正規化序列 SHA，完成 --split-manifest 驗證後才允許解封評分 Test
        precheck_evaluation = evaluate_station_baselines(
            all_rows,
            train_ratio=args.train_ratio,
            val_ratio=args.val_ratio,
            test_ratio=args.test_ratio,
            rolling_folds=args.rolling_folds,
            duplicate_log=all_dup_logs,
            max_valid_pm25_ug_m3=effective_max_pm25,
            evaluate_test=False,
        )

        split_manifest_verification: dict[str, Any] | None = None
        if args.split_manifest:
            if not args.split_manifest.is_file():
                raise DataError(f"找不到指定的 Frozen Split Manifest：{args.split_manifest}")
            locked_manifest = json.loads(args.split_manifest.read_text(encoding="utf-8-sig"))
            split_manifest_verification = verify_split_manifest(
                locked_manifest,
                precheck_evaluation,
                provenances,
                on_duplicate=args.on_duplicate,
                max_valid_pm25_ug_m3=effective_max_pm25,
            )
            split_manifest_verification["manifest_path"] = str(args.split_manifest)

        if args.evaluate_test:
            evaluation = evaluate_station_baselines(
                all_rows,
                train_ratio=args.train_ratio,
                val_ratio=args.val_ratio,
                test_ratio=args.test_ratio,
                rolling_folds=args.rolling_folds,
                duplicate_log=all_dup_logs,
                max_valid_pm25_ug_m3=effective_max_pm25,
                evaluate_test=True,
            )
        else:
            evaluation = precheck_evaluation

        origin_summary = summarize_data_origin(provenances)

        full_report: dict[str, Any] = {
            "data_origin": origin_summary["data_origin"],
            "snapshot_integrity_verified": origin_summary["snapshot_integrity_verified"],
            "official_origin_independently_verified": origin_summary["official_origin_independently_verified"],
            "official_origin_evidence": origin_summary["official_origin_evidence"],
            "experiment_metadata": {
                "stage": "W2_PM25_BASELINES",
                "schema_version": W2_SCHEMA_VERSION,
                "generated_at_utc": datetime.now(UTC).isoformat(),
                "git_head_sha": _git_head_sha(),
                "python_version": sys.version.split()[0],
                "backtest_mode": "reconstructed_from_observed_at",
                "evaluation_phase": evaluation["evaluation_phase"],
                "test_split_unsealed": evaluation["test_split_unsealed"],
                "parsing_options": {
                    "on_duplicate": args.on_duplicate,
                    "max_valid_pm25_ug_m3": effective_max_pm25,
                    "station_id": validate_station_id(args.station_id) if args.station_id else None,
                    "source_kind": args.source_kind,
                },
                "split_manifest_verification": split_manifest_verification,
                "inputs": [str(p) for p in args.input],
            },
            "data_provenance": provenances,
            **evaluation,
        }

        artifacts: dict[str, str] = {}
        if args.save_split_manifest:
            split_manifest_obj = build_split_manifest(
                evaluation,
                provenances,
                on_duplicate=args.on_duplicate,
                max_valid_pm25_ug_m3=effective_max_pm25,
            )
            args.save_split_manifest.parent.mkdir(parents=True, exist_ok=True)
            args.save_split_manifest.write_text(
                json.dumps(split_manifest_obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
            artifacts["split_manifest"] = str(args.save_split_manifest)

        if args.output_dir:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            json_path = args.output_dir / "w2_baseline_report.json"
            csv_path = args.output_dir / "w2_baseline_metrics.csv"
            artifacts["report_json"] = str(json_path)
            artifacts["metrics_csv"] = str(csv_path)
            full_report["artifacts"] = artifacts
            json_path.write_text(
                json.dumps(full_report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
            csv_rows = flatten_metrics_to_csv_rows(full_report)
            fieldnames = [
                "station_id", "station_name", "split", "horizon_h", "evaluation_scope",
                "model", "n_eligible", "n_predicted", "n_missing",
                "mae_ug_m3", "rmse_ug_m3", "bias_ug_m3", "skill_mae", "skill_reason",
            ]
            with csv_path.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(csv_rows)
        elif artifacts:
            full_report["artifacts"] = artifacts

        summary_stations = []
        for st in full_report["stations"]:
            test_block = st["metrics_by_split"]["test"]
            if isinstance(test_block, Mapping) and test_block.get("status") == "sealed_not_evaluated":
                test_summary: Any = test_block
            else:
                test_summary = {
                    h_key: {
                        "n_matched": test_block[h_key]["matched_comparison"]["n_matched"],
                        "persistence_mae": test_block[h_key]["matched_comparison"]["persistence"]["mae_ug_m3"],
                        "seasonal_mae": test_block[h_key]["matched_comparison"]["seasonal_naive_24h"]["mae_ug_m3"],
                        "seasonal_skill_mae": test_block[h_key]["matched_comparison"]["seasonal_naive_24h"]["skill_mae"],
                    }
                    for h_key in ("1h", "3h", "6h")
                }
            summary_stations.append({
                "station_id": st["station_id"],
                "station_name": st["station_name"],
                "window": st["data_window"],
                "validation_matched": {
                    h_key: {
                        "n_matched": st["metrics_by_split"]["validation"][h_key]["matched_comparison"]["n_matched"],
                        "persistence_mae": st["metrics_by_split"]["validation"][h_key]["matched_comparison"]["persistence"]["mae_ug_m3"],
                        "seasonal_mae": st["metrics_by_split"]["validation"][h_key]["matched_comparison"]["seasonal_naive_24h"]["mae_ug_m3"],
                        "seasonal_skill_mae": st["metrics_by_split"]["validation"][h_key]["matched_comparison"]["seasonal_naive_24h"]["skill_mae"],
                    }
                    for h_key in ("1h", "3h", "6h")
                },
                "test_matched": test_summary,
            })

        summary = {
            "stage": "W2_PM25_BASELINES",
            "data_origin": full_report["data_origin"],
            "snapshot_integrity_verified": full_report["snapshot_integrity_verified"],
            "official_origin_independently_verified": full_report["official_origin_independently_verified"],
            "official_origin_evidence": full_report["official_origin_evidence"],
            "evaluation_phase": full_report["evaluation_phase"],
            "test_split_unsealed": full_report["test_split_unsealed"],
            "backtest_mode": full_report["backtest_mode"],
            "stations_evaluated": summary_stations,
            "artifacts": full_report.get("artifacts"),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, DataError, DataLeakageError, json.JSONDecodeError) as exc:
        print(f"W2 Baseline 評估失敗：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
