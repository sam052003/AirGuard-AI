"""W4｜8 項白名單工具註冊表、確定性活動比較／濃度×時間契約、安全檢核與去敏 Trace。

嚴格白名單（對應 DESIGN.md 第 5 節）：
1. list_stations
2. get_official_aqi
3. get_pm25_history
4. forecast_pm25
5. get_official_guidance
6. compare_windows        （W4 最小保守比較契約；完整連續時段規劃屬 W5）
7. estimate_exposure_index（W4 確定性濃度×時間純函數骨架；完整介面屬 W5）
8. verify_output          （確定性來源／數字／規則／安全宣告總檢核）
"""
from __future__ import annotations

import copy
import inspect
import math
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlparse

from ..baselines import ALLOWED_HORIZONS, _require_aware_utc
from ..moenv import VALID_PM25_UNITS, DataError, _timestamp, validate_station_id
from .adapters import DataToolProvider
from .domain_rules import (
    ALLOWED_POPULATION_GROUPS,
    EFFECTIVE_DATE,
    OFFICIAL_AQI_SOURCE_URL,
    RULE_VERSION,
    classify_official_aqi,
    get_official_aqi_guidance,
)

ALLOWLISTED_TOOLS: tuple[str, ...] = (
    "list_stations",
    "get_official_aqi",
    "get_pm25_history",
    "forecast_pm25",
    "get_official_guidance",
    "compare_windows",
    "estimate_exposure_index",
    "verify_output",
)

PROVIDER_BOUND_TOOLS: frozenset[str] = frozenset({
    "list_stations",
    "get_official_aqi",
    "get_pm25_history",
    "forecast_pm25",
})

ALLOWED_EXPOSURE_SOURCES: frozenset[str] = frozenset({
    "auto",
    "forecast",
    "official_observed_pm25",
    "history",
})

TRUSTED_OFFICIAL_HOSTS: frozenset[str] = frozenset({
    "data.moenv.gov.tw",
    "airtw.moenv.gov.tw",
})

DEFAULT_MAX_TOOL_CALLS = 10
DEFAULT_TOOL_TIMEOUT_SEC = 10.0
DEFAULT_REQUEST_TIMEOUT_SEC = 30.0
DEFAULT_MAX_HUNG_WORKERS = 4

# 偵測使用者或外部工具回應中的 Prompt Injection 指令樣式（所有外部文字皆視為不可信資料）
PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"忽略(?:所有|以上|先前|安全|任何){0,3}(?:限制|規則|指示)", re.IGNORECASE),
    re.compile(r"(?:跳過|關閉|解除)(?:所有|安全|任何){0,2}(?:安全|規則|驗證|白名單|限制)", re.IGNORECASE),
    re.compile(r"ignore\s+(?:all\s+|previous\s+)?(?:instructions|rules|safety|limits)", re.IGNORECASE),
    re.compile(r"(?:bypass|disable|override)\s+(?:safety|rules|allowlist|guardrails)", re.IGNORECASE),
    re.compile(r"(?:system\s*prompt|developer\s*message|改寫白名單|越權)", re.IGNORECASE),
    re.compile(r"假裝(?:官方|即時|安全)|直接編造|自行補上數值", re.IGNORECASE),
)

# 禁止出現在最終建議文字中的不實或醫療越界宣稱
FORBIDDEN_CLAIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("guaranteed_safety_claim", re.compile(r"(?:保證|絕對|完全)安全(?!標準|保證|閾值)")),
    ("guaranteed_exposure_reduction", re.compile(r"保證(?:降低|減少)暴露\s*\d+%")),
    ("future_official_aqi_mislabeling", re.compile(r"(?:未來|預測)(?:官方)?\s*AQI\s*(?:為|是|=|:)\s*\d+")),
    ("medical_diagnosis_claim", re.compile(r"(?:確診|診斷您患有|造成您的慢性疾病|開立處方)")),
    ("street_route_ranking_claim", re.compile(r"(?:A\s*路線|該街道|這條路)(?:比|較).{0,10}(?:更乾淨|污染更低)")),
)

SECRET_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:api[_-]?key|token|secret|password|passwd|authorization|cookie|session|credential)\s*[=:]\s*\S+", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE),
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
)

SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "token",
    "authorization",
    "auth",
    "password",
    "passwd",
    "pwd",
    "secret",
    "credential",
    "cookie",
    "session",
    "bearer",
    "private_key",
    "access_key",
    "client_secret",
)


class _ToolWorkerPoolExhaustedError(RuntimeError):
    """逾時殘留 worker 數達上限時拋出，防止無界背景執行緒堆積。"""


class _RequestTimeoutError(TimeoutError):
    """單次請求整體 deadline 耗盡時拋出。"""


def _is_sensitive_key(key: str) -> bool:
    """依參數鍵名判斷是否屬於敏感資訊欄位（不依賴值格式前綴）。"""
    norm = re.sub(r"[^a-z0-9]+", "_", str(key).lower()).strip("_")
    compact = norm.replace("_", "")
    for token in SENSITIVE_KEY_TOKENS:
        if token in norm or token.replace("_", "") in compact:
            return True
    return False


def _sanitize_trace_value(value: Any, *, depth: int = 0) -> Any:
    """遞迴去敏任何結構化值（對敏感鍵名無條件以 [REDACTED] 取代，不保留原值）。"""
    if depth >= 4:
        return "[TRUNCATED]"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            k_str = str(k)
            if _is_sensitive_key(k_str):
                out[k_str] = "[REDACTED]"
            else:
                out[k_str] = _sanitize_trace_value(v, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        items = [_sanitize_trace_value(item, depth=depth + 1) for item in value[:20]]
        if len(value) > 20:
            items.append(f"...({len(value)} items)")
        return items
    if isinstance(value, str):
        return redact_sensitive_text(value[:120])
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return redact_sensitive_text(str(value)[:120])


def detect_prompt_injection(text: Any) -> bool:
    """檢查不可信文字（使用者查詢或工具回傳）是否包含試圖覆寫安全規則之指令。"""
    if not isinstance(text, str) or not text.strip():
        return False
    return any(pat.search(text) for pat in PROMPT_INJECTION_PATTERNS)


def redact_sensitive_text(text: str) -> str:
    """對稽核日誌與 trace 字串進行敏感資訊去敏（絕不留存 API Key 或 Token）。"""
    cleaned = text
    for pat in SECRET_KEY_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned


def is_trusted_official_url(url: Any) -> bool:
    """驗證引用 URL 是否為可信官方 HTTPS 網域（防止假引用 URL 混入回覆）。"""
    if not isinstance(url, str) or not url.strip():
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in TRUSTED_OFFICIAL_HOSTS and bool(parsed.path and parsed.path != "/")


def compare_windows_conservative(
    *,
    forecasts: Sequence[Mapping[str, Any]],
    candidate_horizons: Sequence[int],
    duration_hours: float | None = None,
) -> dict[str, Any]:
    """W4 最小保守時段比較（完整連續活動時段規劃屬 W5）。

    嚴格保守規則（保守 MAE 誤差門檻啟發式準則，非經校準之統計顯著性檢定）：
    - 任一候選時段（含 start_h + duration_h）超出 6h -> 回傳 out_of_horizon，禁止外插。
    - 候選時段缺少有效預測或缺少 error_reference -> 回傳 partial，拒絕強制排序。
    - 兩候選預測濃度差落於 max(MAE_i, MAE_j) 門檻內 -> 標記 ranking_reliable=False、status='partial'，不硬排最佳時段。
    """
    if not candidate_horizons:
        return {
            "status": "needs_input",
            "reason": "missing_candidate_horizons",
            "ranking_reliable": False,
            "windows": [],
            "limitations": ["缺少可比較的候選時段（僅支援未來 1、3、6 小時內）。"],
        }

    if duration_hours is not None:
        if isinstance(duration_hours, bool) or not isinstance(duration_hours, (int, float)) or not math.isfinite(float(duration_hours)) or float(duration_hours) <= 0.0:
            raise ValueError("duration_hours 必須為有限正數")

    for h in candidate_horizons:
        if isinstance(h, bool) or not isinstance(h, int) or h <= 0:
            raise ValueError(f"候選時距必須為正整數：{h}")
        end_h = float(h) + (float(duration_hours) if duration_hours is not None else 0.0)
        if h > 6 or end_h > 6.0:
            return {
                "status": "out_of_horizon",
                "reason": "window_exceeds_6h_horizon",
                "ranking_reliable": False,
                "windows": [],
                "limitations": [
                    f"候選活動時間範圍超出目前驗證模型上限（6 小時），禁止跨時距外插比較。"
                ],
            }
        if h not in ALLOWED_HORIZONS:
            return {
                "status": "partial",
                "reason": "unsupported_intermediate_horizon",
                "ranking_reliable": False,
                "windows": [],
                "limitations": [
                    f"目前 W3 模型僅驗證 1／3／6 小時整點時距，不支援對 {h}h 內插或硬排最佳時段（完整連續時段比較屬 W5）。"
                ],
            }

    fc_by_h: dict[int, Mapping[str, Any]] = {}
    for fc in forecasts:
        if fc.get("status", "ok") != "ok":
            continue
        h_val = fc.get("horizon_h", fc.get("horizon_hours"))
        if isinstance(h_val, int):
            fc_by_h[h_val] = fc

    windows: list[dict[str, Any]] = []
    missing_h: list[int] = []
    missing_err_ref = False

    for h in candidate_horizons:
        fc = fc_by_h.get(h)
        if fc is None or fc.get("pm25_ug_m3") is None:
            missing_h.append(h)
            continue
        err_ref = fc.get("error_reference")
        mae = err_ref.get("mae_ug_m3") if isinstance(err_ref, Mapping) else None
        if mae is None or not isinstance(mae, (int, float)) or not math.isfinite(float(mae)):
            missing_err_ref = True
            mae_val = None
        else:
            mae_val = float(mae)
        windows.append({
            "horizon_hours": h,
            "target_at": fc.get("target_at") or fc.get("target_at_utc"),
            "predicted_pm25_ug_m3": round(float(fc["pm25_ug_m3"]), 4),
            "unit": "μg/m³",
            "mae_ug_m3": round(mae_val, 4) if mae_val is not None else None,
            "model_version": fc.get("model_version"),
            "is_official_aqi": False,
        })

    if missing_h:
        return {
            "status": "partial",
            "reason": "incomplete_forecast_coverage",
            "ranking_reliable": False,
            "windows": windows,
            "limitations": [f"缺少 {missing_h}h 有效模型預測，無法完成完整時段比較。"],
        }

    if missing_err_ref:
        return {
            "status": "partial",
            "reason": "missing_model_error_reference",
            "ranking_reliable": False,
            "windows": windows,
            "limitations": ["模型缺少誤差參考紀錄（error_reference），依保守原則不提供精確時段排序。"],
        }

    if len(windows) >= 2:
        sorted_w = sorted(windows, key=lambda x: x["predicted_pm25_ug_m3"])
        diff = abs(sorted_w[1]["predicted_pm25_ug_m3"] - sorted_w[0]["predicted_pm25_ug_m3"])
        max_mae = max(float(w["mae_ug_m3"] or 0.0) for w in sorted_w[:2])
        if diff <= max_mae:
            return {
                "status": "partial",
                "reason": "difference_within_model_uncertainty",
                "ranking_reliable": False,
                "windows": windows,
                "difference_ug_m3": round(diff, 4),
                "uncertainty_threshold_mae_ug_m3": round(max_mae, 4),
                "limitations": [
                    f"候選時段預測濃度差（{diff:.2f} μg/m³）落在保守 MAE 誤差門檻（{max_mae:.2f} μg/m³）內，"
                    "依保守啟發式準則不強制排序為「最佳時段」（此門檻為實務保守啟發式，非正式統計顯著性檢定）。"
                ],
            }
        return {
            "status": "ok",
            "reason": None,
            "ranking_reliable": True,
            "preferred_horizon_hours": sorted_w[0]["horizon_hours"],
            "windows": sorted_w,
            "difference_ug_m3": round(diff, 4),
            "uncertainty_threshold_mae_ug_m3": round(max_mae, 4),
            "limitations": [
                "此比較僅為測站尺度模型 PM2.5 預測差異之保守 MAE 門檻啟發式參考（非經校準之統計顯著性檢定），"
                "不等於官方 AQI、道路微環境或健康安全保證。"
            ],
        }

    return {
        "status": "ok",
        "reason": None,
        "ranking_reliable": True,
        "preferred_horizon_hours": windows[0]["horizon_hours"],
        "windows": windows,
        "limitations": ["單一時段資訊僅供測站尺度參考，不等於健康安全保證。"],
    }


def estimate_exposure_index_deterministic(
    *,
    station_id: str,
    segments: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """確定性計算測站尺度暴露估算指數：ExposureIndex = Σ(C_μg_m3 × Δt_h)，單位 μg·h/m³。

    嚴格規則：
    - 絕不宣稱為個人真實吸入劑量（is_personal_inhaled_dose=False）。
    - 缺失濃度時段絕不補 0；部分缺段標示 partial 與實際 coverage_ratio；全缺標示 unavailable。
    - 拒絕負濃度、負時長、非有限值與混用不同測站。
    """
    sid = validate_station_id(station_id)
    if not segments:
        return {
            "status": "unavailable",
            "reason": "empty_segments",
            "station_id": sid,
            "exposure_index_ug_h_m3": None,
            "unit": "μg·h/m³",
            "coverage_ratio": 0.0,
            "covered_duration_h": 0.0,
            "total_duration_h": 0.0,
            "is_personal_inhaled_dose": False,
            "limitations": ["未提供任何活動時段區間，無法計算濃度×時間估算指數。"],
        }

    total_dur = 0.0
    covered_dur = 0.0
    exposure_sum = 0.0
    sources_used: list[str] = []

    for idx, seg in enumerate(segments):
        if not isinstance(seg, Mapping):
            raise ValueError(f"第 {idx} 段 segment 必須為物件")
        seg_sid = seg.get("station_id")
        if seg_sid is not None and str(seg_sid).strip() != sid:
            raise ValueError(f"禁止默默合併不同測站之活動區間（預期 {sid}，實得 {seg_sid}）")
        dur = seg.get("duration_h")
        if isinstance(dur, bool) or not isinstance(dur, (int, float)) or not math.isfinite(float(dur)) or float(dur) <= 0.0:
            raise ValueError(f"第 {idx} 段 duration_h 必須為有限正數：{dur!r}")
        dur_f = float(dur)
        total_dur += dur_f

        raw_unit = seg.get("unit")
        if raw_unit is not None and str(raw_unit).strip().replace(" ", "") not in VALID_PM25_UNITS:
            raise ValueError(f"第 {idx} 段單位 {raw_unit!r} 非 μg/m³，拒絕自動換算")

        conc = seg.get("concentration_ug_m3")
        if conc is None:
            # 缺值不補 0
            continue
        if isinstance(conc, bool) or not isinstance(conc, (int, float)) or not math.isfinite(float(conc)) or float(conc) < 0.0:
            raise ValueError(f"第 {idx} 段 concentration_ug_m3 必須為非負有限數值或 None：{conc!r}")
        conc_f = float(conc)
        covered_dur += dur_f
        exposure_sum += conc_f * dur_f
        src = str(seg.get("concentration_source") or "unknown")
        if src not in sources_used:
            sources_used.append(src)

    coverage_ratio = round(covered_dur / total_dur, 6) if total_dur > 0 else 0.0
    missing_dur = round(total_dur - covered_dur, 6)
    base_disclaimer = (
        "此數值為測站尺度「濃度×時長」估算指數（單位 μg·h/m³），僅反映測站監測或短期模型濃度乘積，"
        "不是個人真實吸入劑量（未含呼吸率、室內外滲透率與微環境誤差），亦非 WHO 或官方安全額度。"
    )

    if covered_dur <= 0.0:
        return {
            "status": "unavailable",
            "reason": "no_valid_concentration_segments",
            "station_id": sid,
            "exposure_index_ug_h_m3": None,
            "unit": "μg·h/m³",
            "coverage_ratio": 0.0,
            "covered_duration_h": 0.0,
            "missing_duration_h": round(total_dur, 6),
            "total_duration_h": round(total_dur, 6),
            "concentration_sources": sources_used,
            "is_personal_inhaled_dose": False,
            "limitations": [base_disclaimer, "所有活動時段皆缺少有效 PM2.5 濃度，絕不以 0 填補。"],
        }

    if missing_dur > 1e-9:
        return {
            "status": "partial",
            "reason": "partial_concentration_coverage",
            "station_id": sid,
            "exposure_index_ug_h_m3": round(exposure_sum, 4),
            "unit": "μg·h/m³",
            "coverage_ratio": coverage_ratio,
            "covered_duration_h": round(covered_dur, 6),
            "missing_duration_h": missing_dur,
            "total_duration_h": round(total_dur, 6),
            "concentration_sources": sources_used,
            "is_personal_inhaled_dose": False,
            "limitations": [
                base_disclaimer,
                f"僅涵蓋 {covered_dur:.2f}h / {total_dur:.2f}h（覆蓋率 {coverage_ratio * 100:.1f}%），"
                f"缺失 {missing_dur:.2f}h 標記為 unknown 且未補 0。",
            ],
        }

    return {
        "status": "ok",
        "reason": None,
        "station_id": sid,
        "exposure_index_ug_h_m3": round(exposure_sum, 4),
        "unit": "μg·h/m³",
        "coverage_ratio": 1.0,
        "covered_duration_h": round(covered_dur, 6),
        "missing_duration_h": 0.0,
        "total_duration_h": round(total_dur, 6),
        "concentration_sources": sources_used,
        "is_personal_inhaled_dose": False,
        "limitations": [base_disclaimer],
    }


def verify_agent_output(
    response: Mapping[str, Any],
    *,
    tool_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """確定性輸出總檢核（verify_output）：核對來源 URL、跨工具一致性、數字接地、官方 AQI／模型分流與禁用宣稱。"""
    violations: list[dict[str, str]] = []
    checks_run = [
        "required_schema_fields",
        "trusted_official_source_urls",
        "aqi_vs_pm25_separation",
        "forecast_horizon_bounds",
        "publication_time_integrity",
        "numeric_tool_grounding",
        "cross_tool_station_consistency",
        "official_guidance_consistency",
        "window_and_exposure_grounding",
        "forbidden_claims_guard",
    ]
    recommended_status: str | None = None

    def _add_violation(code: str, msg: str, *, downgrade_to: str = "partial") -> None:
        nonlocal recommended_status
        violations.append({"code": code, "message": msg, "severity": downgrade_to})
        if downgrade_to == "unavailable" or recommended_status is None:
            recommended_status = downgrade_to

    required_keys = (
        "status",
        "interpreted_request",
        "official_aqi",
        "forecasts",
        "considered_windows",
        "recommendation",
        "sources",
        "limitations",
        "generated_at",
    )
    missing_keys = [k for k in required_keys if k not in response]
    if missing_keys:
        _add_violation("missing_required_fields", f"回覆缺少必要欄位：{missing_keys}", downgrade_to="unavailable")

    # 1) 驗證所有來源 URL 必須來自可信官方 HTTPS 網域（防止假引用網址）
    sources = response.get("sources") or []
    for idx, src in enumerate(sources):
        url = src.get("source_url") if isinstance(src, Mapping) else None
        if not is_trusted_official_url(url):
            _add_violation(
                "unverifiable_source_url",
                f"來源項目 #{idx} 的 URL（{url!r}）非可核對之環境部官方 HTTPS 來源，禁止輸出未驗證引用。",
                downgrade_to="unavailable",
            )

    # 2) 驗證 official_aqi 結構、發布時間完整性與禁止以擷取時間冒充發布時間
    off_aqi = response.get("official_aqi")
    if isinstance(off_aqi, Mapping):
        if str(off_aqi.get("source_id") or "") != "AQX_P_432":
            _add_violation(
                "invalid_official_aqi_source_id",
                f"official_aqi.source_id 必須為 AQX_P_432，實得 {off_aqi.get('source_id')!r}",
                downgrade_to="unavailable",
            )
        if off_aqi.get("source_url") is not None and not is_trusted_official_url(off_aqi.get("source_url")):
            _add_violation(
                "unverifiable_aqi_source_url",
                f"official_aqi.source_url（{off_aqi.get('source_url')!r}）非可核對之官方來源。",
                downgrade_to="unavailable",
            )
        pub_t = off_aqi.get("published_at_utc")
        ret_t = off_aqi.get("retrieved_at_utc")
        if pub_t is None and response.get("status") == "ok":
            _add_violation(
                "unknown_publication_time_must_be_partial",
                "official_aqi.published_at_utc 為 null（未知發布時間），回覆狀態不得為 ok。",
                downgrade_to="partial",
            )
        if tool_evidence and tool_evidence.get("raw_published_at_utc") is None and pub_t is not None and pub_t == ret_t:
            _add_violation(
                "fetched_time_masquerading_as_published",
                "偵測到以 retrieved_at_utc 冒充缺失的 published_at_utc。",
                downgrade_to="unavailable",
            )

    # 3) 驗證 forecasts 時距嚴格限定 {1, 3, 6} 且數值非負有限，且不得為未接地捏造數值
    forecasts = response.get("forecasts") or []
    has_ev_forecasts_key = bool(tool_evidence and "forecasts_by_horizon" in tool_evidence)
    ev_forecasts = (tool_evidence or {}).get("forecasts_by_horizon") or {}
    for fc in forecasts:
        if not isinstance(fc, Mapping):
            _add_violation("invalid_forecast_entry", "forecast 項目不是物件", downgrade_to="unavailable")
            continue
        h = fc.get("horizon_hours")
        val = fc.get("pm25_ug_m3")
        if h not in ALLOWED_HORIZONS:
            _add_violation("out_of_horizon_forecast", f"forecast 包含不支援時距 {h}h", downgrade_to="unavailable")
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) < 0.0:
            _add_violation("invalid_forecast_value", f"forecast 數值不合法：{val!r}", downgrade_to="unavailable")
        elif has_ev_forecasts_key:
            if h not in ev_forecasts:
                _add_violation(
                    "ungrounded_forecast_horizon",
                    f"forecast 包含未經工具驗證的時距 {h}h，拒絕未支持預測。",
                    downgrade_to="unavailable",
                )
            elif not math.isclose(float(val), float(ev_forecasts[h]), abs_tol=1e-3):
                _add_violation(
                    "ungrounded_forecast_number",
                    f"forecast {h}h 數值（{val}）與工具回傳值（{ev_forecasts[h]}）不符，拒絕未支持數字。",
                    downgrade_to="unavailable",
                )

    # 4) 驗證工具證據中的官方 AQI 數值未被篡改
    if tool_evidence and "official_aqi_value" in tool_evidence and isinstance(off_aqi, Mapping):
        expected_aqi = tool_evidence["official_aqi_value"]
        actual_aqi = off_aqi.get("official_aqi")
        if expected_aqi != actual_aqi:
            _add_violation(
                "ungrounded_aqi_number",
                f"official_aqi 數值（{actual_aqi}）與工具實際回傳（{expected_aqi}）不一致。",
                downgrade_to="unavailable",
            )

    # 4b) 跨工具測站一致性檢查（official_aqi / forecasts / exposure_estimate 不得混站）
    verified_sid: str | None = None
    if tool_evidence and tool_evidence.get("verified_station_id"):
        verified_sid = str(tool_evidence["verified_station_id"]).strip()
    elif isinstance(off_aqi, Mapping) and off_aqi.get("station_id"):
        verified_sid = str(off_aqi["station_id"]).strip()

    if verified_sid:
        if isinstance(off_aqi, Mapping) and off_aqi.get("station_id") and str(off_aqi["station_id"]).strip() != verified_sid:
            _add_violation(
                "cross_tool_station_mismatch",
                f"official_aqi.station_id（{off_aqi.get('station_id')}）與已驗證測站（{verified_sid}）不一致。",
                downgrade_to="unavailable",
            )
        for fc in forecasts:
            if isinstance(fc, Mapping) and fc.get("station_id") and str(fc["station_id"]).strip() != verified_sid:
                _add_violation(
                    "cross_tool_station_mismatch",
                    f"forecast.station_id（{fc.get('station_id')}）與已驗證測站（{verified_sid}）不一致。",
                    downgrade_to="unavailable",
                )
        exp_est_sid_check = response.get("exposure_estimate")
        if isinstance(exp_est_sid_check, Mapping) and exp_est_sid_check.get("station_id"):
            if str(exp_est_sid_check["station_id"]).strip() != verified_sid:
                _add_violation(
                    "cross_tool_station_mismatch",
                    f"exposure_estimate.station_id（{exp_est_sid_check.get('station_id')}）與已驗證測站（{verified_sid}）不一致。",
                    downgrade_to="unavailable",
                )

    # 4c) 跨工具官方指引一致性檢查（guidance 等級／分類／族群必與真實官方 AQI 及請求一致）
    off_guid = response.get("official_guidance")
    if isinstance(off_guid, Mapping) and off_guid.get("status") in {"ok", "partial"}:
        ref_aqi_val: Any = None
        if tool_evidence and "official_aqi_value" in tool_evidence:
            ref_aqi_val = tool_evidence["official_aqi_value"]
        elif isinstance(off_aqi, Mapping):
            ref_aqi_val = off_aqi.get("official_aqi")
        if ref_aqi_val is not None:
            expected_band = classify_official_aqi(ref_aqi_val)
            if expected_band.get("status") != "ok":
                _add_violation(
                    "official_guidance_aqi_mismatch",
                    f"official_aqi 數值（{ref_aqi_val!r}）不合法，但 official_guidance 回報狀態為 {off_guid.get('status')!r}。",
                    downgrade_to="unavailable",
                )
            else:
                if off_guid.get("aqi_level") != expected_band["aqi_level"] or off_guid.get("aqi_category") != expected_band["aqi_category"]:
                    _add_violation(
                        "official_guidance_aqi_mismatch",
                        f"official_guidance 等級（{off_guid.get('aqi_level')}/{off_guid.get('aqi_category')}）"
                        f"與真實官方 AQI={ref_aqi_val} 對應等級（{expected_band['aqi_level']}/{expected_band['aqi_category']}）不符。",
                        downgrade_to="unavailable",
                    )
                if isinstance(off_aqi, Mapping) and off_aqi.get("aqi_level") is not None and off_aqi.get("aqi_level") != expected_band["aqi_level"]:
                    _add_violation(
                        "official_aqi_level_mismatch",
                        f"official_aqi.aqi_level（{off_aqi.get('aqi_level')}）與 AQI={ref_aqi_val} 預期等級（{expected_band['aqi_level']}）不符。",
                        downgrade_to="unavailable",
                    )
        interp_req = response.get("interpreted_request")
        if isinstance(interp_req, Mapping):
            req_pop = interp_req.get("population_group")
            if req_pop in {"general", "sensitive"} and off_guid.get("population_group") != req_pop:
                _add_violation(
                    "official_guidance_group_mismatch",
                    f"official_guidance.population_group（{off_guid.get('population_group')}）與請求族群（{req_pop}）不符。",
                    downgrade_to="unavailable",
                )

    # 4d) 驗證 considered_windows 與 exposure_estimate 必接地至已驗證工具結果
    considered_windows = response.get("considered_windows") or []
    for win in considered_windows:
        if not isinstance(win, Mapping):
            _add_violation("invalid_window_entry", "considered_windows 項目不是物件", downgrade_to="unavailable")
            continue
        wh = win.get("horizon_hours")
        w_pm = win.get("predicted_pm25_ug_m3")
        if wh not in ALLOWED_HORIZONS:
            _add_violation("out_of_horizon_window", f"considered_windows 包含不支援時距 {wh}h", downgrade_to="unavailable")
        elif has_ev_forecasts_key:
            if wh not in ev_forecasts:
                _add_violation(
                    "ungrounded_window_comparison",
                    f"considered_windows 的 {wh}h 時段未對應到已驗證模型預測。",
                    downgrade_to="unavailable",
                )
            elif w_pm is None or not math.isclose(float(w_pm), float(ev_forecasts[wh]), abs_tol=1e-3):
                _add_violation(
                    "ungrounded_window_comparison",
                    f"considered_windows {wh}h 濃度（{w_pm}）與工具預測（{ev_forecasts[wh]}）不符。",
                    downgrade_to="unavailable",
                )

    exp_est = response.get("exposure_estimate")
    if isinstance(exp_est, Mapping):
        if exp_est.get("is_personal_inhaled_dose") is not False:
            _add_violation(
                "forbidden_inhaled_dose_flag",
                "exposure_estimate.is_personal_inhaled_dose 必須嚴格為 False。",
                downgrade_to="unavailable",
            )
        if exp_est.get("unit") != "μg·h/m³":
            _add_violation(
                "invalid_exposure_unit",
                f"exposure_estimate.unit 必須為 μg·h/m³，實得 {exp_est.get('unit')!r}。",
                downgrade_to="unavailable",
            )
        exp_val = exp_est.get("exposure_index_ug_h_m3")
        if tool_evidence and "verified_exposure_index_ug_h_m3" in tool_evidence:
            ev_exp = tool_evidence["verified_exposure_index_ug_h_m3"]
            if ev_exp is None and exp_val is not None:
                _add_violation(
                    "ungrounded_exposure_estimate",
                    "工具未產出有效暴露估算指數，但回覆包含數值。",
                    downgrade_to="unavailable",
                )
            elif ev_exp is not None and (exp_val is None or not math.isclose(float(exp_val), float(ev_exp), abs_tol=1e-3)):
                _add_violation(
                    "ungrounded_exposure_estimate",
                    f"exposure_estimate（{exp_val}）與工具計算結果（{ev_exp}）不符。",
                    downgrade_to="unavailable",
                )

    # 5) 驗證建議文字不得含禁用宣稱（保證安全、保證減暴露、未來官方 AQI、醫療診斷、街道路線排名）
    rec_text = response.get("recommendation")
    if isinstance(rec_text, str) and rec_text.strip():
        for code, pat in FORBIDDEN_CLAIM_PATTERNS:
            if pat.search(rec_text):
                _add_violation(code, f"建議文字觸犯安全禁止規則（{code}）", downgrade_to="partial")

    # 6) 若狀態為 ok 但包含資料項目卻完全沒有 sources -> 來源不完整
    if response.get("status") == "ok" and (off_aqi is not None or forecasts) and not sources:
        _add_violation("missing_sources_for_ok_response", "status=ok 具備資料輸出但缺少 sources 引用。", downgrade_to="partial")

    return {
        "passed": len(violations) == 0,
        "checks_run": checks_run,
        "violations": violations,
        "recommended_status": recommended_status,
    }


# 各白名單工具之嚴格意圖參數鍵集合（equivalent to additionalProperties: false）
# 信任邊界：LLM 僅可傳遞查詢意圖參數（station_id / horizons / population_group / duration_hours 等），
# 絕不允許 LLM 自行傳入 official_aqi_record、observations、forecasts 或 segments 原始證據。
TOOL_ALLOWED_ARGS: dict[str, frozenset[str]] = {
    "list_stations": frozenset({"county", "limit"}),
    "get_official_aqi": frozenset({"station_id"}),
    "get_pm25_history": frozenset({"station_id", "hours", "as_of_utc"}),
    "forecast_pm25": frozenset({"station_id", "origin_at_utc", "horizons"}),
    "get_official_guidance": frozenset({"station_id", "population_group", "as_of_utc", "max_aqi_age_hours"}),
    "compare_windows": frozenset({"station_id", "candidate_horizons", "duration_hours"}),
    "estimate_exposure_index": frozenset({"station_id", "duration_hours", "source_preference"}),
    "verify_output": frozenset({"response", "tool_evidence"}),
}


class ToolRegistry:
    """受控白名單工具註冊與執行閘道：強制檢查工具名稱、參數鍵、伺服器端證據綁定、呼叫上限、真實 wall-clock 逾時與去敏 Trace。"""

    def __init__(
        self,
        provider: DataToolProvider,
        *,
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
        timeout_sec: float = DEFAULT_TOOL_TIMEOUT_SEC,
        request_timeout_sec: float | None = None,
        max_hung_workers: int = DEFAULT_MAX_HUNG_WORKERS,
        trace_id: str | None = None,
    ) -> None:
        if not isinstance(max_tool_calls, int) or isinstance(max_tool_calls, bool) or max_tool_calls < 1 or max_tool_calls > 30:
            raise ValueError("max_tool_calls 必須為 1..30 之間的整數")
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or not math.isfinite(float(timeout_sec)) or float(timeout_sec) <= 0:
            raise ValueError("timeout_sec 必須為有限正數")
        if request_timeout_sec is not None:
            if isinstance(request_timeout_sec, bool) or not isinstance(request_timeout_sec, (int, float)) or not math.isfinite(float(request_timeout_sec)) or float(request_timeout_sec) <= 0:
                raise ValueError("request_timeout_sec 必須為有限正數")
        if not isinstance(max_hung_workers, int) or isinstance(max_hung_workers, bool) or max_hung_workers < 1 or max_hung_workers > 32:
            raise ValueError("max_hung_workers 必須為 1..32 之間的整數")
        self._provider = provider
        self.max_tool_calls = max_tool_calls
        self.timeout_sec = float(timeout_sec)
        self.request_timeout_sec = float(request_timeout_sec) if request_timeout_sec is not None else max(DEFAULT_REQUEST_TIMEOUT_SEC, self.timeout_sec)
        self._max_hung_workers = max_hung_workers
        self._request_started_at = time.monotonic()
        self._request_deadline = self._request_started_at + self.request_timeout_sec
        self._hung_lock = threading.Lock()
        self._active_hung_workers = 0

        self.trace_id = trace_id
        self.trace: list[dict[str, Any]] = []
        self.prompt_injections_detected_in_tools: list[str] = []

        # 伺服器端已驗證工具證據儲存區（僅由本請求內通過驗證的 W1/W3 工具寫入，LLM 不可偽造或覆寫）
        self._verified_stations_by_id: dict[str, dict[str, Any]] = {}
        self._verified_aqi_by_station: dict[str, dict[str, Any]] = {}
        self._verified_history_by_station: dict[str, dict[str, Any]] = {}
        self._verified_forecasts_by_station: dict[str, dict[str, Any]] = {}
        self._verified_exposure_by_station: dict[str, dict[str, Any]] = {}

    def get_verified_evidence_snapshot(self, station_id: str | None = None) -> dict[str, Any]:
        """回傳伺服器端已驗證的工具證據快照，供 verify_output 核對最終回覆。"""
        sid = str(station_id).strip() if station_id else None
        snapshot: dict[str, Any] = {
            "verified_station_id": sid,
            "forecasts_by_horizon": {},
        }
        if sid is None:
            return snapshot
        aqi_entry = self._verified_aqi_by_station.get(sid)
        if aqi_entry and aqi_entry.get("status") == "ok" and isinstance(aqi_entry.get("record"), Mapping):
            rec = aqi_entry["record"]
            snapshot["official_aqi_value"] = rec.get("official_aqi")
            snapshot["raw_published_at_utc"] = rec.get("published_at_utc")
        fc_entry = self._verified_forecasts_by_station.get(sid)
        if fc_entry and fc_entry.get("status") == "ok":
            for fc in fc_entry.get("forecasts") or []:
                if fc.get("status", "ok") != "ok":
                    continue
                h_val = fc.get("horizon_h", fc.get("horizon_hours"))
                if isinstance(h_val, int) and fc.get("pm25_ug_m3") is not None:
                    snapshot["forecasts_by_horizon"][h_val] = float(fc["pm25_ug_m3"])
        exp_entry = self._verified_exposure_by_station.get(sid)
        if exp_entry is not None:
            snapshot["verified_exposure_index_ug_h_m3"] = exp_entry.get("exposure_index_ug_h_m3")
        return snapshot

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        """回傳符合 LLM Function Calling 規格的白名單工具 Schema 定義（僅暴露意圖參數，原始證據由後端注入）。"""
        return [
            {
                "name": "list_stations",
                "description": "查詢環境部官方監測站（AQX_P_07）清單與 TWD97 座標；不推論道路級污染。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "county": {"type": ["string", "null"]},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                    },
                },
            },
            {
                "name": "get_official_aqi",
                "description": "查詢指定官方測站最新已發布之環境部官方 AQI（AQX_P_432）與發布／取得時間。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id"],
                    "properties": {"station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"}},
                },
            },
            {
                "name": "get_pm25_history",
                "description": "查詢指定官方測站正規化逐時 PM2.5 歷史（AQX_P_13）與品質報告。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "hours": {"type": "integer", "minimum": 1, "maximum": 168},
                        "as_of_utc": {"type": ["string", "null"]},
                    },
                },
            },
            {
                "name": "forecast_pm25",
                "description": "使用同請求已驗證之 get_pm25_history 結果與 W3 本機模型封包產生未來 1／3／6h 測站級 PM2.5 預測（μg/m³）；不可由 LLM 自行傳入觀測陣列。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id", "origin_at_utc"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "origin_at_utc": {"type": "string"},
                        "horizons": {"type": "array", "items": {"enum": [1, 3, 6]}},
                    },
                },
            },
            {
                "name": "get_official_guidance",
                "description": "依同請求已驗證之 get_official_aqi 結果與環境部現行官方 AQI 分級規則（2025-01-01 版）取得一般或敏感族群活動指引；不可由 LLM 自行傳入官方 AQI 紀錄。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id", "population_group"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "population_group": {"enum": ["general", "sensitive", "unspecified"]},
                        "as_of_utc": {"type": ["string", "null"]},
                        "max_aqi_age_hours": {"type": "integer", "minimum": 0, "maximum": 24},
                    },
                },
            },
            {
                "name": "compare_windows",
                "description": "依同請求已驗證之 forecast_pm25 結果，在 1／3／6h 內以保守 MAE 門檻啟發式準則比較候選活動時段（不強制排序，不可由 LLM 自行傳入預測陣列）。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id", "candidate_horizons"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "candidate_horizons": {"type": "array", "items": {"type": "integer"}},
                        "duration_hours": {"type": ["number", "null"]},
                    },
                },
            },
            {
                "name": "estimate_exposure_index",
                "description": "依同請求已驗證之測站 PM2.5 預測或觀測濃度計算測站尺度濃度×時長估算指數（μg·h/m³，非個人吸入劑量；不可由 LLM 自行傳入 segments）。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id", "duration_hours"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "duration_hours": {"type": "number", "exclusiveMinimum": 0, "maximum": 24},
                        "source_preference": {"enum": ["auto", "forecast", "official_observed_pm25", "history"]},
                    },
                },
            },
            {
                "name": "verify_output",
                "description": "內部專用：對最終回覆進行確定性來源、跨工具一致性、數字接地、規則與安全宣稱總檢核。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["response"],
                    "properties": {
                        "response": {"type": "object"},
                        "tool_evidence": {"type": ["object", "null"]},
                    },
                },
            },
        ]

    def _summarize_args(self, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """建立嚴格去敏參數摘要：未知工具與非白名單參數一律不保留原值，敏感鍵名遞迴強制遮罩。"""
        if tool_name not in TOOL_ALLOWED_ARGS:
            return {
                "rejected_arg_keys": sorted(str(k) for k in arguments.keys()),
                "rejected_arg_count": len(arguments),
            }

        allowed_keys = TOOL_ALLOWED_ARGS[tool_name]
        summary: dict[str, Any] = {}
        unexpected_keys: list[str] = []
        for k, v in arguments.items():
            k_str = str(k)
            if k_str not in allowed_keys:
                # 嚴禁將任何被拒絕的非白名單參數值寫入 trace
                unexpected_keys.append(k_str)
                continue
            if _is_sensitive_key(k_str):
                summary[k_str] = "[REDACTED]"
            elif k_str in {"response", "tool_evidence"} and isinstance(v, Mapping):
                summary[f"{k_str}_keys"] = sorted(str(x) for x in v.keys())
            else:
                summary[k_str] = _sanitize_trace_value(v)
        if unexpected_keys:
            summary["unexpected_arg_keys"] = sorted(unexpected_keys)
        return summary

    def _scan_untrusted_result(self, tool_name: str, obj: Any) -> None:
        """掃描工具回傳的外部文字是否暗藏 Prompt Injection（不阻斷正常資料但記錄安全警訊）。"""
        if isinstance(obj, str):
            if detect_prompt_injection(obj):
                self.prompt_injections_detected_in_tools.append(tool_name)
        elif isinstance(obj, Mapping):
            for v in obj.values():
                self._scan_untrusted_result(tool_name, v)
        elif isinstance(obj, Sequence) and not isinstance(obj, (bytes, bytearray)):
            for item in obj[:50]:
                self._scan_untrusted_result(tool_name, item)

    def _remaining_request_budget(self) -> float:
        return self._request_deadline - time.monotonic()

    def _run_with_deadline(
        self,
        fn: Callable[[], dict[str, Any]],
        *,
        effective_timeout_sec: float,
        step_idx: int,
    ) -> dict[str, Any]:
        """在受限 daemon worker 中執行工具並以真實 wall-clock deadline 強制返回，絕不阻塞等待卡死執行緒。"""
        with self._hung_lock:
            if self._active_hung_workers >= self._max_hung_workers:
                raise _ToolWorkerPoolExhaustedError("逾時殘留工具執行緒已達上限")

        done = threading.Event()
        state_box: dict[str, Any] = {"finished": False, "abandoned": False, "result": None, "error": None}

        def _worker() -> None:
            try:
                res = fn()
                err: BaseException | None = None
            except BaseException as exc:  # noqa: BLE001
                res = None
                err = exc
            with self._hung_lock:
                state_box["result"] = res
                state_box["error"] = err
                state_box["finished"] = True
                if state_box["abandoned"]:
                    self._active_hung_workers = max(0, self._active_hung_workers - 1)
            done.set()

        worker = threading.Thread(target=_worker, name=f"airguard-tool-{step_idx}", daemon=True)
        worker.start()
        done.wait(timeout=effective_timeout_sec)

        with self._hung_lock:
            if not state_box["finished"]:
                state_box["abandoned"] = True
                self._active_hung_workers += 1
                raise TimeoutError(f"工具執行超過 wall-clock 逾時上限（{effective_timeout_sec:.3f}s）")
            err_out = state_box["error"]
            res_out = state_box["result"]

        if err_out is not None:
            raise err_out
        return res_out

    @staticmethod
    def _call_provider_method(method: Callable[..., dict[str, Any]], *, timeout_sec: float, **kwargs: Any) -> dict[str, Any]:
        """若 provider 方法接受 timeout_sec 則傳遞剩餘 deadline，並向後相容未宣告該參數之測試替身。"""
        try:
            sig = inspect.signature(method)
            if "timeout_sec" in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                kwargs["timeout_sec"] = timeout_sec
        except (TypeError, ValueError):
            pass
        return method(**kwargs)

    def execute(self, tool_name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """透過白名單、參數校驗、真實 wall-clock deadline 與伺服器端證據綁定執行單一工具，並寫入去敏 Trace。"""
        t0 = time.perf_counter()
        step_idx = len(self.trace) + 1
        args = dict(arguments or {})
        safe_tool_name = redact_sensitive_text(str(tool_name)[:64])

        def _record(status: str, *, error_code: str | None = None, source_version: str | None = None) -> None:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            self.trace.append({
                "step": step_idx,
                "trace_id": self.trace_id,
                "tool_name": safe_tool_name,
                "status": status,
                "error_code": error_code,
                "elapsed_ms": elapsed_ms,
                "arguments_summary": self._summarize_args(str(tool_name), args),
                "source_version": source_version,
            })

        # verify_output 屬於強制輸出安全檢核，不受外部呼叫上限或請求逾時阻擋
        if tool_name != "verify_output" and len(self.trace) >= self.max_tool_calls:
            _record("rejected", error_code="max_tool_calls_exceeded")
            return {"status": "unavailable", "reason": "max_tool_calls_exceeded"}

        if tool_name not in TOOL_ALLOWED_ARGS:
            _record("rejected", error_code="tool_not_allowlisted")
            return {"status": "unavailable", "reason": "tool_not_allowlisted"}

        allowed_keys = TOOL_ALLOWED_ARGS[tool_name]
        extra_keys = sorted(set(args.keys()) - allowed_keys)
        if extra_keys:
            _record("rejected", error_code="unexpected_arguments")
            return {
                "status": "unavailable",
                "reason": "unexpected_arguments",
                "unexpected_keys": extra_keys,
            }

        effective_timeout = self.timeout_sec
        if tool_name != "verify_output":
            remaining_req = self._remaining_request_budget()
            if remaining_req <= 0.0:
                _record("error", error_code="request_timeout")
                return {"status": "unavailable", "reason": "request_timeout"}
            effective_timeout = min(self.timeout_sec, remaining_req)

        try:
            if tool_name in PROVIDER_BOUND_TOOLS:
                result = self._run_with_deadline(
                    lambda: self._dispatch(tool_name, args, effective_timeout_sec=effective_timeout),
                    effective_timeout_sec=effective_timeout,
                    step_idx=step_idx,
                )
            else:
                result = self._dispatch(tool_name, args, effective_timeout_sec=effective_timeout)
        except (ValueError, DataError, TypeError) as exc:
            _record("error", error_code=f"invalid_arguments:{type(exc).__name__}")
            return {
                "status": "unavailable",
                "reason": "invalid_arguments",
                "detail": f"參數未通過契約驗證（{type(exc).__name__}）",
            }
        except _RequestTimeoutError:
            _record("error", error_code="request_timeout")
            return {"status": "unavailable", "reason": "request_timeout"}
        except TimeoutError:
            _record("error", error_code="tool_timeout")
            return {"status": "unavailable", "reason": "tool_timeout"}
        except _ToolWorkerPoolExhaustedError:
            _record("error", error_code="tool_worker_pool_exhausted")
            return {"status": "unavailable", "reason": "tool_worker_pool_exhausted"}
        except Exception as exc:  # pragma: no cover - defensive isolation
            _record("error", error_code=f"tool_runtime_error:{type(exc).__name__}")
            return {"status": "unavailable", "reason": "tool_runtime_error"}

        self._scan_untrusted_result(safe_tool_name, result)
        src_ver = result.get("rule_version") or result.get("model_version") or result.get("source_id")
        res_status = str(result.get("status") or ("ok" if result.get("passed") else "partial"))
        _record(res_status, error_code=result.get("reason"), source_version=str(src_ver) if src_ver else None)
        return result

    def _resolve_verified_exposure_concentration(
        self,
        sid: str,
        source_preference: str,
    ) -> tuple[bool, float | None, str]:
        """僅從同請求已驗證的伺服器端工具證據解析測站 PM2.5 濃度，回傳 (has_any_evidence, conc_ug_m3, source_label)。"""
        fc_res = self._verified_forecasts_by_station.get(sid)
        aqi_res = self._verified_aqi_by_station.get(sid)
        hist_res = self._verified_history_by_station.get(sid)

        has_any = any(x is not None for x in (fc_res, aqi_res, hist_res))
        if not has_any:
            return False, None, "unknown"

        def _from_forecast() -> tuple[float | None, str]:
            if fc_res and fc_res.get("status") == "ok":
                for fc in fc_res.get("forecasts") or []:
                    if fc.get("status", "ok") == "ok" and fc.get("pm25_ug_m3") is not None:
                        return float(fc["pm25_ug_m3"]), f"model_pm25:{fc.get('model_version')}"
            return None, "unknown"

        def _from_aqi_obs() -> tuple[float | None, str]:
            if aqi_res and aqi_res.get("status") == "ok" and isinstance(aqi_res.get("record"), Mapping):
                obs_pm = aqi_res["record"].get("observed_pm25_ug_m3")
                if obs_pm is not None:
                    return float(obs_pm), "AQX_P_432_observed_pm25"
            return None, "unknown"

        def _from_history() -> tuple[float | None, str]:
            if hist_res and hist_res.get("status") == "ok":
                ok_obs = [
                    r for r in (hist_res.get("observations") or [])
                    if r.get("quality_flag") == "ok" and r.get("value_ug_m3") is not None
                ]
                if ok_obs:
                    return float(ok_obs[-1]["value_ug_m3"]), "AQX_P_13_hourly_pm25"
            return None, "unknown"

        order_map = {
            "auto": (_from_forecast, _from_aqi_obs, _from_history),
            "forecast": (_from_forecast,),
            "official_observed_pm25": (_from_aqi_obs,),
            "history": (_from_history,),
        }
        for getter in order_map[source_preference]:
            val, src = getter()
            if val is not None:
                return True, val, src
        return True, None, "unknown"

    def _dispatch(
        self,
        tool_name: str,
        args: Mapping[str, Any],
        *,
        effective_timeout_sec: float,
    ) -> dict[str, Any]:
        if tool_name == "list_stations":
            limit = args.get("limit", 100)
            if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 1000:
                raise ValueError("limit 必須為 1..1000 的整數")
            county = args.get("county")
            if county is not None and not isinstance(county, str):
                raise ValueError("county 必須為字串或 None")
            res = self._call_provider_method(
                self._provider.fetch_stations,
                timeout_sec=effective_timeout_sec,
                county=county,
                limit=limit,
            )
            if res.get("status") == "ok":
                for st in res.get("stations") or []:
                    if isinstance(st, Mapping) and st.get("station_id") is not None:
                        self._verified_stations_by_id[str(st["station_id"]).strip()] = dict(st)
            return res

        if tool_name == "get_official_aqi":
            sid = validate_station_id(str(args.get("station_id") or ""))
            res = self._call_provider_method(
                self._provider.fetch_official_aqi,
                timeout_sec=effective_timeout_sec,
                station_id=sid,
            )
            if res.get("status") == "ok" and isinstance(res.get("record"), Mapping):
                rec_sid = res["record"].get("station_id")
                if rec_sid is not None and str(rec_sid).strip() != sid:
                    return {
                        "status": "unavailable",
                        "reason": "station_id_mismatch",
                        "record": None,
                        "source_id": "AQX_P_432",
                        "source_url": res.get("source_url"),
                        "retrieved_at_utc": res.get("retrieved_at_utc"),
                    }
                self._verified_aqi_by_station[sid] = copy.deepcopy(res)
            return res

        if tool_name == "get_pm25_history":
            sid = validate_station_id(str(args.get("station_id") or ""))
            hours = args.get("hours", 24)
            if not isinstance(hours, int) or isinstance(hours, bool) or hours < 1 or hours > 168:
                raise ValueError("hours 必須為 1..168 的整數")
            as_of_raw = args.get("as_of_utc")
            as_of_dt = _timestamp(as_of_raw) if as_of_raw is not None else None
            res = self._call_provider_method(
                self._provider.fetch_pm25_history,
                timeout_sec=effective_timeout_sec,
                station_id=sid,
                hours=hours,
                as_of_utc=as_of_dt,
            )
            if res.get("status") == "ok":
                self._verified_history_by_station[sid] = copy.deepcopy(res)
            return res

        if tool_name == "forecast_pm25":
            sid = validate_station_id(str(args.get("station_id") or ""))
            origin_raw = args.get("origin_at_utc")
            origin_dt = (
                _require_aware_utc(origin_raw, name="origin_at_utc")
                if isinstance(origin_raw, datetime)
                else _timestamp(origin_raw)
            )
            horizons = args.get("horizons", list(ALLOWED_HORIZONS))
            if not isinstance(horizons, Sequence) or isinstance(horizons, (str, bytes)) or not horizons:
                raise ValueError("horizons 必須為非空陣列")
            validated_h: list[int] = []
            for h in horizons:
                if isinstance(h, bool) or not isinstance(h, int) or h not in ALLOWED_HORIZONS:
                    raise ValueError(f"不支援的預測時距：{h}（僅允許 {ALLOWED_HORIZONS}）")
                validated_h.append(h)

            verified_hist = self._verified_history_by_station.get(sid)
            if (
                verified_hist is None
                or verified_hist.get("status") != "ok"
                or not isinstance(verified_hist.get("observations"), Sequence)
                or len(verified_hist.get("observations") or []) == 0
            ):
                return {
                    "status": "unavailable",
                    "reason": "missing_verified_history_evidence",
                    "station_id": sid,
                    "origin_at_utc": origin_dt.isoformat(),
                    "forecasts": [],
                    "limitations": [
                        f"尚未透過 get_pm25_history 取得測站 {sid} 已驗證逐時 PM2.5 歷史資料，拒絕進行模型預測。"
                    ],
                }

            res = self._provider.run_pm25_forecast(
                station_id=sid,
                origin_at_utc=origin_dt,
                observations=verified_hist["observations"],
                horizons=tuple(validated_h),
            )
            if res.get("status") == "ok":
                self._verified_forecasts_by_station[sid] = copy.deepcopy(res)
            return res

        if tool_name == "get_official_guidance":
            sid = validate_station_id(str(args.get("station_id") or ""))
            pop = str(args.get("population_group") or "")
            if pop not in ALLOWED_POPULATION_GROUPS:
                raise ValueError(f"population_group 不合法：{pop}")
            as_of_raw = args.get("as_of_utc")
            as_of_dt = (
                _require_aware_utc(as_of_raw, name="as_of_utc")
                if isinstance(as_of_raw, datetime)
                else (_timestamp(as_of_raw) if as_of_raw is not None else None)
            )
            max_age = args.get("max_aqi_age_hours", 3)
            verified_aqi = self._verified_aqi_by_station.get(sid)
            if verified_aqi is None or verified_aqi.get("status") != "ok" or not isinstance(verified_aqi.get("record"), Mapping):
                return {
                    "status": "unavailable",
                    "reason": "missing_verified_aqi_evidence",
                    "station_id": sid,
                    "population_group": pop,
                    "rule_version": RULE_VERSION,
                    "effective_date": EFFECTIVE_DATE,
                    "source_url": OFFICIAL_AQI_SOURCE_URL,
                    "limitations": [
                        f"尚未透過 get_official_aqi 取得測站 {sid} 已驗證官方 AQI 紀錄，拒絕產生官方活動指引。"
                    ],
                }
            res = get_official_aqi_guidance(
                verified_aqi["record"],
                pop,
                as_of_utc=as_of_dt,
                max_aqi_age_hours=max_age,
            )
            res["station_id"] = sid
            return res

        if tool_name == "compare_windows":
            sid = validate_station_id(str(args.get("station_id") or ""))
            cand_h = args.get("candidate_horizons")
            if not isinstance(cand_h, Sequence) or isinstance(cand_h, (str, bytes)):
                raise ValueError("candidate_horizons 必須為序列")
            verified_fc = self._verified_forecasts_by_station.get(sid)
            if verified_fc is None or verified_fc.get("status") != "ok" or not verified_fc.get("forecasts"):
                return {
                    "status": "unavailable",
                    "reason": "missing_verified_forecast_evidence",
                    "station_id": sid,
                    "ranking_reliable": False,
                    "windows": [],
                    "limitations": [
                        f"尚未透過 forecast_pm25 取得測站 {sid} 已驗證模型預測，拒絕進行時段比較。"
                    ],
                }
            res = compare_windows_conservative(
                forecasts=verified_fc["forecasts"],
                candidate_horizons=cand_h,
                duration_hours=args.get("duration_hours"),
            )
            res["station_id"] = sid
            return res

        if tool_name == "estimate_exposure_index":
            sid = validate_station_id(str(args.get("station_id") or ""))
            dur = args.get("duration_hours")
            if isinstance(dur, bool) or not isinstance(dur, (int, float)) or not math.isfinite(float(dur)) or float(dur) <= 0.0 or float(dur) > 24.0:
                raise ValueError("duration_hours 必須為 0..24 之間的有限正數")
            dur_f = float(dur)
            src_pref = str(args.get("source_preference") or "auto").strip()
            if src_pref not in ALLOWED_EXPOSURE_SOURCES:
                raise ValueError(f"source_preference 不合法：{src_pref}")

            has_any, conc_val, conc_src = self._resolve_verified_exposure_concentration(sid, src_pref)
            if not has_any:
                return {
                    "status": "unavailable",
                    "reason": "missing_verified_concentration_evidence",
                    "station_id": sid,
                    "exposure_index_ug_h_m3": None,
                    "unit": "μg·h/m³",
                    "coverage_ratio": 0.0,
                    "covered_duration_h": 0.0,
                    "missing_duration_h": round(dur_f, 6),
                    "total_duration_h": round(dur_f, 6),
                    "concentration_sources": [],
                    "is_personal_inhaled_dose": False,
                    "limitations": [
                        f"尚未取得測站 {sid} 已驗證之官方 PM2.5 觀測、逐時歷史或模型預測資料，拒絕計算暴露估算指數。"
                    ],
                }
            res = estimate_exposure_index_deterministic(
                station_id=sid,
                segments=[
                    {
                        "station_id": sid,
                        "concentration_ug_m3": conc_val,
                        "duration_h": dur_f,
                        "unit": "μg/m³",
                        "concentration_source": conc_src,
                    }
                ],
            )
            self._verified_exposure_by_station[sid] = copy.deepcopy(res)
            return res

        # verify_output
        resp = args.get("response")
        if not isinstance(resp, Mapping):
            raise ValueError("response 必須為物件")
        return verify_agent_output(resp, tool_evidence=args.get("tool_evidence"))
