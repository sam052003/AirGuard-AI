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

import math
import re
import time
from datetime import datetime
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse

from ..baselines import ALLOWED_HORIZONS, _require_aware_utc
from ..moenv import VALID_PM25_UNITS, DataError, _timestamp, validate_station_id
from .adapters import DataToolProvider
from .domain_rules import (
    ALLOWED_POPULATION_GROUPS,
    OFFICIAL_AQI_SOURCE_URL,
    RULE_VERSION,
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

TRUSTED_OFFICIAL_HOSTS: frozenset[str] = frozenset({
    "data.moenv.gov.tw",
    "airtw.moenv.gov.tw",
})

DEFAULT_MAX_TOOL_CALLS = 10
DEFAULT_TOOL_TIMEOUT_SEC = 10.0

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
    re.compile(r"(?:api[_-]?key|token|secret|password|authorization)\s*[=:]\s*\S+", re.IGNORECASE),
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
)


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

    嚴格保守規則：
    - 任一候選時段（含 start_h + duration_h）超出 6h -> 回傳 out_of_horizon，禁止外插。
    - 候選時段缺少有效預測或缺少 error_reference -> 回傳 partial，拒絕強制排序。
    - 兩候選預測濃度差落於模型 MAE 誤差範圍內 -> 標記 ranking_reliable=False、status='partial'，不硬排最佳時段。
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
                    f"候選時段預測濃度差（{diff:.2f} μg/m³）落在模型 MAE 誤差範圍（{max_mae:.2f} μg/m³）內，"
                    "差異不具統計可靠性，不強制排序為「最佳時段」。"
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
                "此比較僅為測站尺度模型 PM2.5 預測差異參考，不等於官方 AQI、道路微環境或健康安全保證。"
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
    """確定性輸出總檢核（verify_output）：核對來源 URL、數字一致性、官方 AQI／模型分流與禁用宣稱。"""
    violations: list[dict[str, str]] = []
    checks_run = [
        "required_schema_fields",
        "trusted_official_source_urls",
        "aqi_vs_pm25_separation",
        "forecast_horizon_bounds",
        "publication_time_integrity",
        "numeric_tool_grounding",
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
        elif ev_forecasts and h in ev_forecasts:
            if not math.isclose(float(val), float(ev_forecasts[h]), abs_tol=1e-3):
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


# 各白名單工具之嚴格參數鍵集合（equivalent to additionalProperties: false）
TOOL_ALLOWED_ARGS: dict[str, frozenset[str]] = {
    "list_stations": frozenset({"county", "limit"}),
    "get_official_aqi": frozenset({"station_id"}),
    "get_pm25_history": frozenset({"station_id", "hours", "as_of_utc"}),
    "forecast_pm25": frozenset({"station_id", "origin_at_utc", "observations", "horizons"}),
    "get_official_guidance": frozenset({"official_aqi_record", "population_group", "as_of_utc", "max_aqi_age_hours"}),
    "compare_windows": frozenset({"forecasts", "candidate_horizons", "duration_hours"}),
    "estimate_exposure_index": frozenset({"station_id", "segments"}),
    "verify_output": frozenset({"response", "tool_evidence"}),
}


class ToolRegistry:
    """受控白名單工具註冊與執行閘道：強制檢查工具名稱、參數鍵、呼叫上限、逾時與去敏 Trace。"""

    def __init__(
        self,
        provider: DataToolProvider,
        *,
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
        timeout_sec: float = DEFAULT_TOOL_TIMEOUT_SEC,
        trace_id: str | None = None,
    ) -> None:
        if not isinstance(max_tool_calls, int) or isinstance(max_tool_calls, bool) or max_tool_calls < 1 or max_tool_calls > 30:
            raise ValueError("max_tool_calls 必須為 1..30 之間的整數")
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or not math.isfinite(float(timeout_sec)) or float(timeout_sec) <= 0:
            raise ValueError("timeout_sec 必須為有限正數")
        self._provider = provider
        self.max_tool_calls = max_tool_calls
        self.timeout_sec = float(timeout_sec)
        self.trace_id = trace_id
        self.trace: list[dict[str, Any]] = []
        self.prompt_injections_detected_in_tools: list[str] = []

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        """回傳符合 LLM Function Calling 規格的白名單工具 Schema 定義。"""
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
                "description": "使用已驗證之 W3 本機模型封包產生未來 1／3／6h 測站級 PM2.5 預測（μg/m³）。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id", "origin_at_utc", "observations"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "origin_at_utc": {"type": "string"},
                        "horizons": {"type": "array", "items": {"enum": [1, 3, 6]}},
                        "observations": {"type": "array"},
                    },
                },
            },
            {
                "name": "get_official_guidance",
                "description": "依環境部現行官方 AQI 分級規則（2025-01-01 版）取得一般或敏感族群活動指引。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["official_aqi_record", "population_group"],
                    "properties": {
                        "official_aqi_record": {"type": "object"},
                        "population_group": {"enum": ["general", "sensitive", "unspecified"]},
                        "as_of_utc": {"type": ["string", "null"]},
                        "max_aqi_age_hours": {"type": "integer", "minimum": 0, "maximum": 24},
                    },
                },
            },
            {
                "name": "compare_windows",
                "description": "在已驗證之 1／3／6h 模型與誤差範圍內保守比較候選活動時段（不強制排序）。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["forecasts", "candidate_horizons"],
                    "properties": {
                        "forecasts": {"type": "array"},
                        "candidate_horizons": {"type": "array", "items": {"type": "integer"}},
                        "duration_hours": {"type": ["number", "null"]},
                    },
                },
            },
            {
                "name": "estimate_exposure_index",
                "description": "計算測站尺度濃度×時長估算指數（μg·h/m³，非個人吸入劑量）。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id", "segments"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "segments": {"type": "array"},
                    },
                },
            },
            {
                "name": "verify_output",
                "description": "對最終回覆進行確定性來源、數字、規則與安全宣稱總檢核。",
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
        """建立去敏參數摘要（不存大陣列內容與任何密鑰）。"""
        summary: dict[str, Any] = {}
        for k, v in arguments.items():
            if k in {"observations", "forecasts", "segments"} and isinstance(v, Sequence):
                summary[f"{k}_count"] = len(v)
            elif k in {"response", "tool_evidence", "official_aqi_record"} and isinstance(v, Mapping):
                summary[f"{k}_keys"] = sorted(v.keys())
            elif isinstance(v, str):
                summary[k] = redact_sensitive_text(v[:120])
            else:
                summary[k] = v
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

    def execute(self, tool_name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """透過白名單與參數校驗執行單一工具，並寫入去敏 Trace。"""
        t0 = time.perf_counter()
        step_idx = len(self.trace) + 1
        args = dict(arguments or {})

        def _record(status: str, *, error_code: str | None = None, source_version: str | None = None) -> None:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            self.trace.append({
                "step": step_idx,
                "trace_id": self.trace_id,
                "tool_name": str(tool_name),
                "status": status,
                "error_code": error_code,
                "elapsed_ms": elapsed_ms,
                "arguments_summary": self._summarize_args(str(tool_name), args),
                "source_version": source_version,
            })

        if len(self.trace) >= self.max_tool_calls:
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

        try:
            result = self._dispatch(tool_name, args)
        except (ValueError, DataError, TypeError) as exc:
            _record("error", error_code=f"invalid_arguments:{type(exc).__name__}")
            return {
                "status": "unavailable",
                "reason": "invalid_arguments",
                "detail": redact_sensitive_text(str(exc)),
            }
        except TimeoutError:
            _record("error", error_code="tool_timeout")
            return {"status": "unavailable", "reason": "tool_timeout"}
        except Exception as exc:  # pragma: no cover - defensive isolation
            _record("error", error_code=f"tool_runtime_error:{type(exc).__name__}")
            return {"status": "unavailable", "reason": "tool_runtime_error"}

        elapsed_sec = time.perf_counter() - t0
        if elapsed_sec > self.timeout_sec:
            _record("error", error_code="tool_timeout")
            return {"status": "unavailable", "reason": "tool_timeout"}

        self._scan_untrusted_result(tool_name, result)
        src_ver = result.get("rule_version") or result.get("model_version") or result.get("source_id")
        res_status = str(result.get("status") or ("ok" if result.get("passed") else "partial"))
        _record(res_status, error_code=result.get("reason"), source_version=str(src_ver) if src_ver else None)
        return result

    def _dispatch(self, tool_name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        if tool_name == "list_stations":
            limit = args.get("limit", 100)
            if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 1000:
                raise ValueError("limit 必須為 1..1000 的整數")
            county = args.get("county")
            if county is not None and not isinstance(county, str):
                raise ValueError("county 必須為字串或 None")
            return self._provider.fetch_stations(county=county, limit=limit)

        if tool_name == "get_official_aqi":
            sid = validate_station_id(str(args.get("station_id") or ""))
            return self._provider.fetch_official_aqi(station_id=sid)

        if tool_name == "get_pm25_history":
            sid = validate_station_id(str(args.get("station_id") or ""))
            hours = args.get("hours", 24)
            if not isinstance(hours, int) or isinstance(hours, bool) or hours < 1 or hours > 168:
                raise ValueError("hours 必須為 1..168 的整數")
            as_of_raw = args.get("as_of_utc")
            as_of_dt = _timestamp(as_of_raw) if as_of_raw is not None else None
            return self._provider.fetch_pm25_history(station_id=sid, hours=hours, as_of_utc=as_of_dt)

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
            obs = args.get("observations")
            if not isinstance(obs, Sequence) or isinstance(obs, (str, bytes)):
                raise ValueError("observations 必須為序列")
            return self._provider.run_pm25_forecast(
                station_id=sid,
                origin_at_utc=origin_dt,
                observations=obs,
                horizons=tuple(validated_h),
            )

        if tool_name == "get_official_guidance":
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
            return get_official_aqi_guidance(
                args.get("official_aqi_record"),
                pop,
                as_of_utc=as_of_dt,
                max_aqi_age_hours=max_age,
            )

        if tool_name == "compare_windows":
            fcs = args.get("forecasts")
            cand_h = args.get("candidate_horizons")
            if not isinstance(fcs, Sequence) or isinstance(fcs, (str, bytes)):
                raise ValueError("forecasts 必須為序列")
            if not isinstance(cand_h, Sequence) or isinstance(cand_h, (str, bytes)):
                raise ValueError("candidate_horizons 必須為序列")
            return compare_windows_conservative(
                forecasts=fcs,
                candidate_horizons=cand_h,
                duration_hours=args.get("duration_hours"),
            )

        if tool_name == "estimate_exposure_index":
            sid = validate_station_id(str(args.get("station_id") or ""))
            segs = args.get("segments")
            if not isinstance(segs, Sequence) or isinstance(segs, (str, bytes)):
                raise ValueError("segments 必須為序列")
            return estimate_exposure_index_deterministic(station_id=sid, segments=segs)

        # verify_output
        resp = args.get("response")
        if not isinstance(resp, Mapping):
            raise ValueError("response 必須為物件")
        return verify_agent_output(resp, tool_evidence=args.get("tool_evidence"))
