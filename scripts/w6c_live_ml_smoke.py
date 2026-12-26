#!/usr/bin/env python3
"""W6c｜AirGuard AI Production Live W3 ML 模型專用同源雲端驗收腳本（零金鑰輸入、唯讀低流量、僅使用 Python 標準庫）。

用途（供 W6c2 正式啟用可信任 W3 模型封包與新鮮逐時觀測管線後手動執行，與 W6b `w6b_no_model` 嚴格分流）：
1. GET  /api/v1/health?mode=live（驗證 moenv_ready=true、model_bundle_ready=true、planner_mode=rule_only；若尚未就緒回 blocked，絕不偽報 passed）
2. POST /api/v1/forecast（mode=live，1/3/6h：驗證非合成 model_version、單站 canonical_series_sha256（dataset_version）、UTC 整點對齊 origin、target=origin+h、is_official_aqi=false、合法有限非負離線 Validation MAE（error_reference.mae_ug_m3，非信賴區間）；若因上游資料過期／不足回 503 則誠實分類為 degraded）
3. POST /api/v1/activity/estimate（mode=live，1h 候選時段：有預測時驗證 100% 覆蓋；資料不足 503 時驗證 coverage_ratio=0 且 exposure=null）
4. POST /api/v1/activity/estimate（mode=live，2h 候選時段：有預測時驗證 50% 覆蓋且 +2h 絕不內插補 0；資料不足 503 時安全降級）
5. POST /api/v1/agent/query（mode=live：驗證 Rule-only、verification.passed=true、官方 AQI 與模型預測分離、具 tool_trace 與來源）
6. POST /api/v1/forecast（mode=live，負向契約：[2, 7] 超時距／非支援時點必回 HTTP 422 out_of_horizon）
7. POST /api/v1/activity/estimate（mode=live，負向契約：source_preference=official_observed_pm25 必回 HTTP 422 拒絕冒充未來）

安全邊界：
- 零金鑰輸入、不讀取 `.env`、預設僅允許受控正式前端網域 `air-guard-ai-mu.vercel.app`。
- 結果優先序：`failed`（exit 1）＞ `blocked`（exit 2）＞ `degraded`（exit 3）＞ `passed`（exit 0）。
- `ml_live_verified` 僅在 `model_bundle_ready=true`、非合成正式模型完成 1/3/6h 預測與活動／Agent 驗證且零 `failed`/`blocked`/`degraded` 時為 `true`。
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

DEFAULT_BASE_URL = "https://air-guard-ai-mu.vercel.app"
CONTROLLED_ALLOWED_HOSTS = frozenset({"air-guard-ai-mu.vercel.app"})
DEFAULT_STATION_ID = "32"
DEFAULT_TIMEOUT_SEC = 25.0
MAX_TIMEOUT_SEC = 60.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

UTC = timezone.utc
TST = timezone(timedelta(hours=8))

SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
TRUSTED_HOURLY_PM25_SOURCE_IDS = frozenset({"AQX_P_13", "AQX_P_488", "AQX_P_432"})
OFFICIAL_MOENV_DATASET_PREFIX = "https://data.moenv.gov.tw/dataset/detail/"
VALIDATION_MAE_DISCLAIMER = (
    "error_reference.mae_ug_m3 為離線 Validation MAE 參考值，非校準預測信賴區間，亦非線上實測誤差保證。"
)

DISALLOWED_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"})
SECRET_LEAK_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"MOENV_API_KEY\s*=\s*\S+", re.IGNORECASE),
    re.compile(r"AIRGUARD_LLM_API_KEY\s*=\s*\S+", re.IGNORECASE),
    re.compile(r"[?&]api_key=[^&\s\"']+", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{16,}", re.IGNORECASE),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
)
SSO_HTML_MARKERS = (
    "vercel authentication",
    "sso",
    "deployment protection",
    "authenticate to continue",
    "/_vercel/sso-api",
)
DEGRADED_FORECAST_REASONS = frozenset(
    {
        "stale_observations",
        "insufficient_recent_history",
        "no_recent_valid_observations",
        "pm25_history_unavailable",
        "historical_range_not_supported",
    }
)


@dataclass
class HttpResponseData:
    status_code: int
    headers: dict[str, str]
    body_text: str
    elapsed_ms: float
    error: str | None = None


@dataclass
class W6cCaseResult:
    case_id: str
    method: str
    path: str
    actual_http: int | None
    outcome: str  # "passed" | "degraded" | "failed" | "blocked" | "not_run"
    elapsed_ms: float
    data_mode: str | None
    is_synthetic: bool | None
    model_version: str | None
    trace_id: str | None
    excerpt: dict[str, Any]
    diagnostics: list[str]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def validate_base_url(raw_url: str, *, allow_custom_host: bool = False) -> str:
    text = (raw_url or "").strip()
    if not text:
        raise ValueError("base_url 不可為空")
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"base_url 必須使用 https://（收到 {parsed.scheme!r}）")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("base_url 不可包含帳密、查詢字串或片段識別符")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("base_url 缺少合法主機名稱")
    if (
        host in DISALLOWED_HOSTNAMES
        or host.endswith(".local")
        or host.endswith(".localhost")
        or host.endswith(".internal")
    ):
        raise ValueError(f"禁止指向本機或內部網域：{host}")
    try:
        ip_obj = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip_obj = None
    if ip_obj is not None and (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    ):
        raise ValueError(f"禁止指向非公開 IP：{host}")
    if not allow_custom_host and host not in CONTROLLED_ALLOWED_HOSTS:
        raise ValueError(
            f"主機 {host!r} 不在 W6c 受控正式前端白名單 {sorted(CONTROLLED_ALLOWED_HOSTS)} 內；"
            "若為合法公開測試網域請明確傳入 --allow-custom-host"
        )
    return f"https://{parsed.netloc}{parsed.path.rstrip('/')}"


def validate_station_id(raw_station_id: str) -> str:
    sid = str(raw_station_id or "").strip()
    if not re.fullmatch(r"[0-9]{1,6}", sid):
        raise ValueError(f"station_id 格式無效：{raw_station_id!r}")
    return sid


def validate_timeout(timeout_sec: float) -> float:
    if (
        isinstance(timeout_sec, bool)
        or not isinstance(timeout_sec, (int, float))
        or not math.isfinite(float(timeout_sec))
        or float(timeout_sec) <= 0.0
        or float(timeout_sec) > MAX_TIMEOUT_SEC
    ):
        raise ValueError(f"timeout 必須介於 (0, {MAX_TIMEOUT_SEC}] 秒")
    return float(timeout_sec)


def validate_optional_sha256_hex(raw: str | None, *, name: str) -> str | None:
    text = (raw or "").strip().lower()
    if not text:
        return None
    if not SHA256_HEX_RE.fullmatch(text):
        raise ValueError(f"{name} 必須為 64 位十六進位 SHA256（實測：{raw!r}）")
    return text


def _validate_validation_error_reference(
    err_ref: Any,
    *,
    label: str,
    diagnostics: list[str],
) -> float | None:
    """嚴格驗證離線 Validation MAE 參考結構（絕不將缺失／null／NaN／字串／負數誤判通過，且明確區分非信賴區間）。"""
    if not isinstance(err_ref, Mapping):
        diagnostics.append(
            f"{label} 缺少合法 error_reference 物件（必須提供離線 Validation MAE 參考值，且不得冒充為預測信賴區間）"
        )
        return None
    if err_ref.get("is_confidence_interval") is True:
        diagnostics.append(f"{label} error_reference 不可將離線 Validation MAE 標示為校準預測信賴區間")
        return None
    raw_mae = err_ref.get("mae_ug_m3")
    if (
        isinstance(raw_mae, bool)
        or not isinstance(raw_mae, (int, float))
        or not math.isfinite(float(raw_mae))
        or float(raw_mae) < 0.0
    ):
        diagnostics.append(
            f"{label} error_reference.mae_ug_m3 非合法有限非負數值：{raw_mae!r}（必須為離線 Validation MAE，不可缺失、null、NaN 或非數值）"
        )
        return None
    if "rmse_ug_m3" in err_ref and err_ref["rmse_ug_m3"] is not None:
        raw_rmse = err_ref["rmse_ug_m3"]
        if (
            isinstance(raw_rmse, bool)
            or not isinstance(raw_rmse, (int, float))
            or not math.isfinite(float(raw_rmse))
            or float(raw_rmse) < 0.0
        ):
            diagnostics.append(f"{label} error_reference.rmse_ug_m3 非合法有限非負數值：{raw_rmse!r}")
            return None
    if "skill_mae_vs_persistence" in err_ref and err_ref["skill_mae_vs_persistence"] is not None:
        raw_skill = err_ref["skill_mae_vs_persistence"]
        if (
            isinstance(raw_skill, bool)
            or not isinstance(raw_skill, (int, float))
            or not math.isfinite(float(raw_skill))
        ):
            diagnostics.append(
                f"{label} error_reference.skill_mae_vs_persistence 非合法有限數值：{raw_skill!r}"
            )
            return None
    return round(float(raw_mae), 6)


_CONSERVATIVE_TIE_FORBIDDEN_ERROR_CODES: tuple[str, ...] = (
    "request_timeout",
    "tool_timeout",
    "planner_worker_pool_exhausted",
    "tool_worker_pool_exhausted",
    "delayed_missing_lag_0h",
    "stale_observations",
    "missing_future_forecast",
    "incomplete_forecast_coverage",
    "missing_model_error_reference",
    "insufficient_intermediate_horizon_coverage",
    "unsupported_intermediate_horizon",
    "single_horizon_no_comparison",
    "population_group_override_rejected",
    "tool_not_allowlisted",
    "unexpected_arguments",
    "max_tool_calls_exceeded",
)

_REQUIRED_AGENT_OK_TOOLS: frozenset[str] = frozenset({
    "get_official_aqi",
    "get_official_guidance",
    "get_pm25_history",
    "forecast_pm25",
    "estimate_exposure_index",
    "verify_output",
})

_EXPECTED_AGENT_SMOKE_HORIZONS: frozenset[int] = frozenset({1, 3})


def _is_finite_non_negative_number(val: Any) -> bool:
    return (
        not isinstance(val, bool)
        and isinstance(val, (int, float))
        and math.isfinite(float(val))
        and float(val) >= 0.0
    )


def _validate_agent_positive_evidence(
    body: Mapping[str, Any],
    *,
    station_id: str,
    pinned_model_version: str,
) -> list[str]:
    """核對 Live Agent 正例（ok 或 MAE 保守平手 partial）必備之結構化證據：新鮮官方 AQI、官方活動指引、完整 100% 未來暴露估算與無 lag_0h 缺漏預測。"""
    reasons: list[str] = []
    ver = body.get("verification") if isinstance(body.get("verification"), Mapping) else {}
    if ver.get("passed") is not True:
        reasons.append("verification_not_passed")
    if ver.get("violations"):
        reasons.append("verification_has_violations")
    if ver.get("downgraded_from") is not None:
        reasons.append(f"verification_downgraded_from:{ver.get('downgraded_from')}")
    if body.get("clarification_prompts"):
        reasons.append("unexpected_clarification_prompts")
    rec_text = body.get("recommendation")
    if not isinstance(rec_text, str) or not rec_text.strip():
        reasons.append("missing_recommendation")

    # 1) 官方 AQI 必須存在、新鮮、非快取且具合法發布時間與數值
    ag_aqi = body.get("official_aqi") if isinstance(body.get("official_aqi"), Mapping) else None
    if ag_aqi is None:
        reasons.append("missing_official_aqi")
    else:
        if ag_aqi.get("freshness_status") != "current":
            reasons.append(f"official_aqi_not_current:{ag_aqi.get('freshness_status')!r}")
        if ag_aqi.get("is_cached") is not False:
            reasons.append(f"official_aqi_cached:{ag_aqi.get('is_cached')!r}")
        if _parse_iso_utc(ag_aqi.get("published_at_utc")) is None:
            reasons.append("official_aqi_missing_published_at_utc")
        if not _is_finite_non_negative_number(ag_aqi.get("official_aqi")):
            reasons.append(f"official_aqi_invalid_value:{ag_aqi.get('official_aqi')!r}")

    # 2) 官方活動指引必須存在且有效（不可接受 official_guidance=None）
    ag_guid = body.get("official_guidance") if isinstance(body.get("official_guidance"), Mapping) else None
    if ag_guid is None:
        reasons.append("missing_official_guidance")
    else:
        if ag_guid.get("status") != "ok":
            reasons.append(f"official_guidance_status_not_ok:{ag_guid.get('status')!r}")
        if ag_guid.get("population_group") != "general":
            reasons.append(f"official_guidance_population_group_mismatch:{ag_guid.get('population_group')!r}")
        if not isinstance(ag_guid.get("guidance_text"), str) or not ag_guid["guidance_text"].strip():
            reasons.append("official_guidance_missing_text")
        if not isinstance(ag_guid.get("rule_version"), str) or not ag_guid["rule_version"].strip():
            reasons.append("official_guidance_missing_rule_version")

    # 3) 未來暴露估算必須存在、status=ok、100% 覆蓋、有限非負數值且綁定核准模型（不可接受 exposure_estimate=None）
    ag_exp = body.get("exposure_estimate") if isinstance(body.get("exposure_estimate"), Mapping) else None
    if ag_exp is None:
        reasons.append("missing_exposure_estimate")
    else:
        if ag_exp.get("status") != "ok":
            reasons.append(f"exposure_estimate_status_not_ok:{ag_exp.get('status')!r}")
        if str(ag_exp.get("station_id") or "").strip() != station_id:
            reasons.append(f"exposure_estimate_station_mismatch:{ag_exp.get('station_id')!r}")
        if ag_exp.get("is_personal_inhaled_dose") is not False:
            reasons.append("exposure_estimate_must_mark_non_personal_inhaled_dose")
        if ag_exp.get("unit") != "μg·h/m³":
            reasons.append(f"exposure_estimate_invalid_unit:{ag_exp.get('unit')!r}")
        raw_cov = ag_exp.get("coverage_ratio")
        if isinstance(raw_cov, bool) or not isinstance(raw_cov, (int, float)) or not math.isfinite(float(raw_cov)) or float(raw_cov) != 1.0:
            reasons.append(f"exposure_estimate_coverage_not_1.0:{raw_cov!r}")
        if "verified_future_coverage_ratio" in ag_exp:
            raw_vfc = ag_exp.get("verified_future_coverage_ratio")
            if isinstance(raw_vfc, bool) or not isinstance(raw_vfc, (int, float)) or not math.isfinite(float(raw_vfc)) or float(raw_vfc) != 1.0:
                reasons.append(f"exposure_estimate_verified_future_coverage_not_1.0:{raw_vfc!r}")
        if not _is_finite_non_negative_number(ag_exp.get("exposure_index_ug_h_m3")):
            reasons.append(f"exposure_estimate_invalid_value:{ag_exp.get('exposure_index_ug_h_m3')!r}")
        expected_src_tag = f"model_pm25:{pinned_model_version}"
        conc_sources = ag_exp.get("concentration_sources") if isinstance(ag_exp.get("concentration_sources"), list) else []
        exp_segs = ag_exp.get("segments") if isinstance(ag_exp.get("segments"), list) else []
        src_bound = any(expected_src_tag in str(s) for s in conc_sources) or any(
            isinstance(seg, Mapping) and expected_src_tag in str(seg.get("concentration_source") or "")
            for seg in exp_segs
        )
        if not src_bound:
            reasons.append("exposure_estimate_not_bound_to_pinned_model")

    # 4) 模型預測必須涵蓋 {1, 3}h 且無 lag_0h 缺失或新鮮度警示
    ag_forecasts = body.get("forecasts") if isinstance(body.get("forecasts"), list) else []
    fc_horizons = {
        int(fc["horizon_hours"])
        for fc in ag_forecasts
        if isinstance(fc, Mapping) and isinstance(fc.get("horizon_hours"), int) and not isinstance(fc.get("horizon_hours"), bool)
    }
    if not _EXPECTED_AGENT_SMOKE_HORIZONS.issubset(fc_horizons):
        reasons.append(f"missing_candidate_forecast_horizons:{sorted(fc_horizons)}")

    ag_interp = body.get("interpreted_request") if isinstance(body.get("interpreted_request"), Mapping) else {}
    if ag_interp.get("delayed_missing_lag_0h") is True:
        reasons.append("delayed_missing_lag_0h_flag_true")
    fc_fresh_status = ag_interp.get("forecast_freshness_status")
    if fc_fresh_status != "current":
        reasons.append(f"forecast_freshness_status_not_current:{fc_fresh_status!r}")
    ag_fresh_warns = ag_interp.get("freshness_warnings")
    if isinstance(ag_fresh_warns, list) and len(ag_fresh_warns) > 0:
        reasons.append("forecast_freshness_warnings_non_empty")
    elif ag_fresh_warns not in (None, []):
        reasons.append("forecast_freshness_warnings_invalid")

    for afc in ag_forecasts:
        if not isinstance(afc, Mapping):
            continue
        if afc.get("freshness_warning") not in (None, ""):
            reasons.append(f"forecast_item_has_freshness_warning:{afc.get('horizon_hours')}h")
        obs_age = afc.get("observation_age_hours")
        if obs_age is not None:
            if isinstance(obs_age, bool) or not isinstance(obs_age, (int, float)) or not math.isfinite(float(obs_age)) or float(obs_age) != 0.0:
                reasons.append(f"forecast_item_missing_lag_0h_age:{obs_age!r}")

    return reasons


def _evaluate_agent_conservative_tie(
    *,
    status_code: int,
    body: Mapping[str, Any],
    station_id: str,
    pinned_model_version: str,
) -> tuple[bool, list[str], str | None]:
    """嚴格判定 Agent status='partial' 是否完全且僅由 MAE 誤差內保守平手造成（沿用結構化 tool_trace、considered_windows 與數值覆核，不依賴脆弱中文比對）。"""
    reasons: list[str] = []
    if status_code != 200 or body.get("status") != "partial":
        return False, ["not_http_200_partial"], None

    reasons.extend(
        _validate_agent_positive_evidence(
            body,
            station_id=station_id,
            pinned_model_version=pinned_model_version,
        )
    )

    ag_interp = body.get("interpreted_request") if isinstance(body.get("interpreted_request"), Mapping) else {}
    if ag_interp.get("ranking_reliable") is not False:
        reasons.append(f"ranking_reliable_not_false:{ag_interp.get('ranking_reliable')!r}")
    if ag_interp.get("preferred_horizon_hours") is not None:
        reasons.append(f"preferred_horizon_must_be_null:{ag_interp.get('preferred_horizon_hours')!r}")

    # 5) 結構化 tool_trace 稽核：compare_windows 必須精確為 status=partial + error_code=difference_within_model_uncertainty，
    #    且所有必備工具與其餘每一筆工具呼叫皆須為 status=ok、無任何 error_code／timeout／rejected。
    raw_trace = body.get("tool_trace") if isinstance(body.get("tool_trace"), list) else []
    compare_reason: str | None = None
    compare_tie_count = 0
    ok_tools_seen: set[str] = set()
    for idx, entry in enumerate(raw_trace):
        if not isinstance(entry, Mapping):
            reasons.append(f"tool_trace_non_object_at_{idx}")
            continue
        tname = str(entry.get("tool_name") or "").strip()
        tstatus = str(entry.get("status") or "").strip()
        terr = entry.get("error_code")
        terr_str = str(terr).strip() if terr is not None else ""
        if tname == "compare_windows":
            compare_reason = terr_str or None
            if tstatus == "partial" and terr_str == "difference_within_model_uncertainty":
                compare_tie_count += 1
            else:
                reasons.append(f"compare_windows_trace_not_mae_tie:{tstatus!r}/{terr_str!r}")
        else:
            if tstatus != "ok" or terr_str:
                reasons.append(f"non_ok_tool_trace:{tname}:{tstatus!r}/{terr_str!r}")
            else:
                ok_tools_seen.add(tname)

    if compare_tie_count != 1:
        reasons.append(f"missing_structured_compare_windows_mae_tie_trace:count={compare_tie_count}")
    missing_req_tools = sorted(_REQUIRED_AGENT_OK_TOOLS - ok_tools_seen)
    if missing_req_tools:
        reasons.append(f"missing_required_ok_tools_in_trace:{missing_req_tools}")

    # 6) considered_windows 獨立數值證明：候選 {1, 3}h 皆有完整模型預測與 MAE、與 forecasts 一致，且 |ΔPM2.5| <= max(MAE)
    ag_forecasts = body.get("forecasts") if isinstance(body.get("forecasts"), list) else []
    fc_by_h: dict[int, Mapping[str, Any]] = {}
    for fc in ag_forecasts:
        if isinstance(fc, Mapping) and isinstance(fc.get("horizon_hours"), int) and not isinstance(fc.get("horizon_hours"), bool):
            fc_by_h[int(fc["horizon_hours"])] = fc

    ag_windows = body.get("considered_windows") if isinstance(body.get("considered_windows"), list) else []
    valid_windows: list[tuple[int, float, float]] = []
    seen_win_h: set[int] = set()
    for w in ag_windows:
        if not isinstance(w, Mapping):
            reasons.append("considered_windows_non_object")
            continue
        wh = w.get("horizon_hours")
        if isinstance(wh, bool) or not isinstance(wh, int) or wh not in _EXPECTED_AGENT_SMOKE_HORIZONS:
            reasons.append(f"considered_windows_unexpected_horizon:{wh!r}")
            continue
        if wh in seen_win_h:
            reasons.append(f"considered_windows_duplicate_horizon:{wh}h")
            continue
        if w.get("is_official_aqi") is not False:
            reasons.append(f"considered_windows_is_official_aqi_not_false:{wh}h")
            continue
        if str(w.get("model_version") or "").strip() != pinned_model_version:
            reasons.append(f"considered_windows_model_version_mismatch:{wh}h")
            continue
        w_pm = w.get("predicted_pm25_ug_m3")
        w_mae = w.get("mae_ug_m3")
        if not _is_finite_non_negative_number(w_pm) or not _is_finite_non_negative_number(w_mae):
            reasons.append(f"considered_windows_invalid_pm25_or_mae:{wh}h")
            continue
        w_pm_f = float(w_pm)
        w_mae_f = float(w_mae)
        matched_fc = fc_by_h.get(wh)
        if matched_fc is not None:
            fc_pm = matched_fc.get("pm25_ug_m3")
            fc_err = matched_fc.get("error_reference") if isinstance(matched_fc.get("error_reference"), Mapping) else {}
            fc_mae = fc_err.get("mae_ug_m3")
            if _is_finite_non_negative_number(fc_pm) and abs(w_pm_f - float(fc_pm)) > 1e-3:
                reasons.append(f"considered_windows_pm25_mismatch_forecast:{wh}h")
            if _is_finite_non_negative_number(fc_mae) and abs(w_mae_f - float(fc_mae)) > 1e-3:
                reasons.append(f"considered_windows_mae_mismatch_forecast:{wh}h")
        seen_win_h.add(wh)
        valid_windows.append((wh, w_pm_f, w_mae_f))

    if not _EXPECTED_AGENT_SMOKE_HORIZONS.issubset(seen_win_h) or len(valid_windows) < 2:
        reasons.append(f"considered_windows_incomplete:{sorted(seen_win_h)}")
    else:
        sorted_w = sorted(valid_windows, key=lambda x: x[1])
        diff = abs(sorted_w[1][1] - sorted_w[0][1])
        max_mae = max(sorted_w[0][2], sorted_w[1][2])
        if diff > max_mae + 1e-6:
            reasons.append(
                f"considered_windows_diff_exceeds_mae:diff={diff:.4f}>max_mae={max_mae:.4f}"
            )

    # 7) 縱深防禦（僅比對精確 ASCII 機器錯誤碼，不依賴脆弱中文敘述）：攔截 planner-level request_timeout 等非工具層降級
    ag_lims = body.get("limitations") if isinstance(body.get("limitations"), list) else []
    for lim in ag_lims:
        lim_s = str(lim)
        for code in _CONSERVATIVE_TIE_FORBIDDEN_ERROR_CODES:
            if code in lim_s:
                reasons.append(f"forbidden_degradation_code_in_limitations:{code}")

    return len(reasons) == 0, reasons, compare_reason


def _contains_secret_leak(text: str) -> bool:
    return any(pat.search(text) for pat in SECRET_LEAK_PATTERNS)


def sanitize_redirect_location(location: str | None) -> str:
    if not location or not isinstance(location, str):
        return "redirect_suppressed"
    raw = location.strip()
    if not raw or any(ch in raw for ch in ("\r", "\n")):
        return "redirect_suppressed"
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return "redirect_suppressed"
    clean_path = parsed.path.split(";", 1)[0]
    if _contains_secret_leak(clean_path):
        return "redirect_suppressed"
    scheme = (parsed.scheme or "").lower()
    if scheme in {"http", "https"}:
        host = (parsed.hostname or "").strip().lower()
        if not host:
            return "redirect_suppressed"
        try:
            port = parsed.port
        except ValueError:
            return "redirect_suppressed"
        host_port = f"{host}:{port}" if port is not None else host
        sanitized = f"{scheme}://{host_port}{clean_path}"
    elif not scheme and not parsed.netloc and clean_path.startswith("/"):
        sanitized = clean_path
    else:
        return "redirect_suppressed"
    if _contains_secret_leak(sanitized):
        return "redirect_suppressed"
    return sanitized[:120]


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(UTC)


def default_http_requester(
    method: str,
    url: str,
    payload: Mapping[str, Any] | None,
    timeout_sec: float,
    extra_headers: Mapping[str, str] | None = None,
) -> HttpResponseData:
    headers = {
        "Accept": "application/json",
        "User-Agent": "AirGuard-AI-W6c-Live-ML-Smoke/1.0",
    }
    if extra_headers:
        for k, v in extra_headers.items():
            if k and v:
                headers[str(k)] = str(v)
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url=url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirectHandler())
    t0 = time.perf_counter()
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
            elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            if len(raw_bytes) > MAX_RESPONSE_BYTES:
                return HttpResponseData(int(resp.status), resp_headers, "", elapsed, error="response_exceeded_max_bytes")
            return HttpResponseData(int(resp.status), resp_headers, raw_bytes.decode("utf-8", errors="replace"), elapsed)
    except urllib.error.HTTPError as exc:
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        try:
            text = exc.read(MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
        except Exception:
            text = ""
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        code = int(exc.code)
        try:
            exc.close()
        except Exception:
            pass
        return HttpResponseData(code, resp_headers, text, elapsed)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        return HttpResponseData(0, {}, "", elapsed, error=f"network_error:{type(exc).__name__}")


def _detect_deployment_block(resp: HttpResponseData) -> str | None:
    if resp.status_code in {401, 403}:
        return f"HTTP {resp.status_code}（疑似 Vercel Deployment Protection / SSO 權限阻擋）"
    if resp.status_code in {301, 302, 303, 307, 308}:
        safe_loc = sanitize_redirect_location(resp.headers.get("location"))
        return f"HTTP {resp.status_code} 非預期重導向（redirect_target={safe_loc}，已剝除 query/fragment/帳密）"
    ctype = resp.headers.get("content-type", "").lower()
    lower_body = resp.body_text[:2000].lower()
    if "text/html" in ctype and any(marker in lower_body for marker in SSO_HTML_MARKERS):
        return "收到 HTML 驗證頁面（疑似 Vercel Deployment Protection / SSO 阻擋）"
    return None


def _check_live_envelope(
    resp: HttpResponseData,
    body: Mapping[str, Any],
    diagnostics: list[str],
) -> tuple[str | None, bool | None, str | None]:
    cache_control = resp.headers.get("cache-control")
    if not cache_control or "no-store" not in cache_control.lower():
        diagnostics.append(f"缺少 Cache-Control: no-store（實測：{cache_control!r}）")
    trace_id = body.get("trace_id") or resp.headers.get("x-airguard-trace-id")
    if not isinstance(trace_id, str) or not trace_id.strip():
        diagnostics.append("缺少非空 trace_id")
        trace_id = None
    body_mode = body.get("data_mode")
    header_mode = resp.headers.get("x-airguard-data-mode")
    eff_mode = str(body_mode) if body_mode is not None else (str(header_mode) if header_mode else None)
    if eff_mode != "live":
        diagnostics.append(f"Live 端點 data_mode 必須為 'live'（實測：{eff_mode!r}）")
    if header_mode is not None and str(header_mode) != "live":
        diagnostics.append(f"Header X-AirGuard-Data-Mode 必須為 'live'（實測：{header_mode!r}）")
    is_syn = body.get("is_synthetic")
    if is_syn is not False:
        diagnostics.append(f"Live 模式 is_synthetic 必須為 false（實測：{is_syn!r}）")
    header_blob = "\n".join(f"{k}: {v}" for k, v in resp.headers.items())
    if _contains_secret_leak(resp.body_text) or _contains_secret_leak(header_blob):
        diagnostics.append("回應主體或標頭偵測到疑似金鑰或授權 URL 洩漏！")
    return eff_mode, is_syn if isinstance(is_syn, bool) else None, trace_id


def _skipped_case(case_id: str, method: str, path: str, reason: str) -> W6cCaseResult:
    return W6cCaseResult(case_id, method, path, None, "not_run", 0.0, None, None, None, None, {}, [reason])


def _fetch_and_parse(
    *,
    case_id: str,
    method: str,
    path: str,
    payload: Mapping[str, Any] | None,
    base_url: str,
    timeout_sec: float,
    requester: Callable[[str, str, Mapping[str, Any] | None, float], HttpResponseData],
) -> tuple[HttpResponseData, Mapping[str, Any] | None, W6cCaseResult | None]:
    resp = requester(method, f"{base_url}{path}", payload, timeout_sec)
    if resp.error:
        return resp, None, W6cCaseResult(case_id, method, path, resp.status_code or None, "failed", resp.elapsed_ms, None, None, None, None, {}, [resp.error])
    blocked_reason = _detect_deployment_block(resp)
    if blocked_reason is not None:
        safe_redirect = sanitize_redirect_location(resp.headers.get("location")) if resp.headers.get("location") else None
        return resp, None, W6cCaseResult(
            case_id,
            method,
            path,
            resp.status_code,
            "blocked",
            resp.elapsed_ms,
            resp.headers.get("x-airguard-data-mode"),
            None,
            None,
            resp.headers.get("x-airguard-trace-id"),
            {"redirect_target": safe_redirect} if safe_redirect else {},
            [blocked_reason],
        )
    try:
        parsed = json.loads(resp.body_text)
    except json.JSONDecodeError as exc:
        return resp, None, W6cCaseResult(case_id, method, path, resp.status_code, "failed", resp.elapsed_ms, None, None, None, None, {}, [f"回應非合法 JSON：{exc.msg}"])
    if not isinstance(parsed, Mapping):
        return resp, None, W6cCaseResult(case_id, method, path, resp.status_code, "failed", resp.elapsed_ms, None, None, None, None, {}, ["JSON 根節點非物件"])
    return resp, parsed, None


def run_w6c_live_ml_smoke(
    *,
    base_url: str = DEFAULT_BASE_URL,
    allow_custom_host: bool = False,
    station_id: str = DEFAULT_STATION_ID,
    expected_model_version: str | None = None,
    expected_station_series_sha256: str | None = None,
    allow_synthetic_model_version: bool = False,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    requester: Callable[[str, str, Mapping[str, Any] | None, float], HttpResponseData] | None = None,
    commit_sha: str | None = None,
    deployment_id: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """執行 W6c Production Live W3 ML 同源驗收（強制要求負責人鎖定 expected_model_version，並可鎖定目標測站 canonical_series_sha256）。"""
    normalized_url = validate_base_url(base_url, allow_custom_host=allow_custom_host)
    sid = validate_station_id(station_id)
    eff_timeout = validate_timeout(timeout_sec)
    executed_dt = (now_utc or datetime.now(UTC)).astimezone(UTC)
    active_requester = requester if requester is not None else default_http_requester
    pinned_model_version = (expected_model_version or "").strip() or None
    pinned_station_series_sha256 = validate_optional_sha256_hex(
        expected_station_series_sha256, name="expected_station_series_sha256"
    )

    remaining_specs = [
        ("W6C_LIVE_FORECAST_1_3_6H", "POST", "/api/v1/forecast"),
        ("W6C_LIVE_ACTIVITY_1H", "POST", "/api/v1/activity/estimate"),
        ("W6C_LIVE_ACTIVITY_2H_NO_INTERP", "POST", "/api/v1/activity/estimate"),
        ("W6C_LIVE_AGENT_QUERY", "POST", "/api/v1/agent/query"),
        ("W6C_NEG_UNSUPPORTED_HORIZON", "POST", "/api/v1/forecast"),
        ("W6C_NEG_NO_FAKE_FUTURE_SOURCE", "POST", "/api/v1/activity/estimate"),
    ]

    cases: list[W6cCaseResult] = []
    moenv_ready_flag = False
    model_bundle_ready_flag = False
    observed_model_version: str | None = None
    observed_station_series_sha256: str | None = None
    validation_mae_reference_by_horizon: dict[str, float] = {}
    live_forecast_passed = False
    live_activity_passed = False
    live_agent_passed = False

    # 0. 前置門檻：未鎖定負責人核准之 expected_model_version 時不得宣稱正式模型驗收通過（回傳 blocked / exit 2）
    if pinned_model_version is None:
        cases.append(
            W6cCaseResult(
                case_id="W6C_MODEL_IDENTITY_PIN",
                method="LOCAL",
                path="--expected-model-version",
                actual_http=None,
                outcome="blocked",
                elapsed_ms=0.0,
                data_mode="live",
                is_synthetic=False,
                model_version=None,
                trace_id=None,
                excerpt={"expected_model_version": None},
                diagnostics=[
                    "expected_model_version_not_pinned：必須明確傳入負責人核准之 --expected-model-version（及選填目標測站 --expected-station-series-sha256），不可僅憑版本不含 synthetic 即判定 ml_live_verified=true。"
                ],
            )
        )
        for cid, mth, pth in [("W6C_LIVE_HEALTH", "GET", "/api/v1/health?mode=live")] + remaining_specs:
            cases.append(_skipped_case(cid, mth, pth, "skipped_expected_model_version_not_pinned"))
        return {
            "schema_version": "w6c.live_ml_smoke.v1",
            "executed_at_utc": executed_dt.isoformat(),
            "executed_at_tst": executed_dt.astimezone(TST).isoformat(),
            "base_url": normalized_url,
            "station_id": sid,
            "expected_model_version": None,
            "expected_station_series_sha256": pinned_station_series_sha256,
            "observed_station_series_sha256": None,
            "validation_mae_reference_by_horizon": {},
            "validation_mae_note": VALIDATION_MAE_DISCLAIMER,
            "commit_sha": commit_sha or None,
            "deployment_id": deployment_id or None,
            "moenv_ready": False,
            "model_bundle_ready": False,
            "observed_model_version": None,
            "ml_live_verified": False,
            "overall_outcome": "blocked",
            "summary": {
                "total": len(cases),
                "passed": 0,
                "degraded": 0,
                "failed": 0,
                "blocked": 1,
                "not_run": len(cases) - 1,
            },
            "cases": [asdict(c) for c in cases],
        }

    if not allow_synthetic_model_version and "synthetic" in pinned_model_version.lower():
        raise ValueError("正式 W6c 驗收不可鎖定包含 'synthetic' 之測試模型版本")

    # 1. GET /api/v1/health?mode=live
    r_h, b_h, e_h = _fetch_and_parse(
        case_id="W6C_LIVE_HEALTH",
        method="GET",
        path="/api/v1/health?mode=live",
        payload=None,
        base_url=normalized_url,
        timeout_sec=eff_timeout,
        requester=active_requester,
    )
    if e_h is not None:
        cases.append(e_h)
        for cid, mth, pth in remaining_specs:
            cases.append(_skipped_case(cid, mth, pth, "前導 W6C_LIVE_HEALTH 受阻或失敗"))
    else:
        assert b_h is not None
        d_h: list[str] = []
        mode, is_syn, trace_id = _check_live_envelope(r_h, b_h, d_h)
        if r_h.status_code != 200:
            d_h.append(f"HTTP 預期 200，實測 {r_h.status_code}")
        readiness = b_h.get("readiness") if isinstance(b_h.get("readiness"), Mapping) else {}
        moenv_ready = readiness.get("moenv_ready") is True
        model_ready = readiness.get("model_bundle_ready") is True
        planner_mode = readiness.get("planner_mode")
        if planner_mode != "rule_only":
            d_h.append(f"W6c 未啟用外部 LLM，planner_mode 預期 rule_only，實測 {planner_mode!r}")

        if d_h:
            h_outcome = "failed"
        elif not moenv_ready:
            h_outcome = "blocked"
            d_h.append("moenv_api_key_not_configured：後端未設定 MOENV_API_KEY")
        elif not model_ready:
            h_outcome = "blocked"
            d_h.append("model_bundle_not_ready：後端尚未部署可信任 W3 模型封包（W6c2 前屬預期阻擋，絕不偽報 passed）")
        else:
            moenv_ready_flag = True
            model_bundle_ready_flag = True
            h_outcome = "passed"

        cases.append(
            W6cCaseResult(
                case_id="W6C_LIVE_HEALTH",
                method="GET",
                path="/api/v1/health?mode=live",
                actual_http=r_h.status_code,
                outcome=h_outcome,
                elapsed_ms=r_h.elapsed_ms,
                data_mode=mode,
                is_synthetic=is_syn,
                model_version=None,
                trace_id=trace_id,
                excerpt={
                    "status": b_h.get("status"),
                    "moenv_ready": moenv_ready,
                    "model_bundle_ready": model_ready,
                    "planner_mode": planner_mode,
                },
                diagnostics=d_h,
            )
        )

        if h_outcome != "passed":
            skip_msg = "skipped_precondition_not_ready（後端尚未掛載可信任 W3 模型封包或 MOENV 金鑰）"
            for cid, mth, pth in remaining_specs:
                cases.append(_skipped_case(cid, mth, pth, skip_msg))
        else:
            # 2. POST /api/v1/forecast (1/3/6h live)
            r_fc, b_fc, e_fc = _fetch_and_parse(
                case_id="W6C_LIVE_FORECAST_1_3_6H",
                method="POST",
                path="/api/v1/forecast",
                payload={"station_id": sid, "horizons": [1, 3, 6], "mode": "live"},
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
            )
            if e_fc is not None:
                cases.append(e_fc)
            else:
                assert b_fc is not None
                d_fc: list[str] = []
                mode, is_syn, trace_id = _check_live_envelope(r_fc, b_fc, d_fc)
                fc_status = b_fc.get("status")
                fc_reason = str(b_fc.get("reason") or "")
                forecasts = b_fc.get("forecasts") if isinstance(b_fc.get("forecasts"), list) else []
                if str(b_fc.get("station_id") or "").strip() != sid:
                    d_fc.append(f"forecast 頂層 station_id 預期 {sid!r}，實測 {b_fc.get('station_id')!r}")
                fc_sources = b_fc.get("sources") if isinstance(b_fc.get("sources"), list) else []
                fc_src_ids: set[str] = set()
                for s_item in fc_sources:
                    if not isinstance(s_item, Mapping) or not s_item.get("source_id"):
                        d_fc.append("forecast sources 包含非物件或缺少 source_id 之項目")
                        continue
                    s_id = str(s_item["source_id"]).strip()
                    fc_src_ids.add(s_id)
                    if s_id not in TRUSTED_HOURLY_PM25_SOURCE_IDS:
                        d_fc.append(f"forecast sources 含非受信任逐時來源：{s_id!r}")
                    s_url = str(s_item.get("source_url") or "").strip()
                    if s_url != f"{OFFICIAL_MOENV_DATASET_PREFIX}{s_id}":
                        d_fc.append(f"forecast source {s_id} 之 source_url 與官方來源不符：{s_url!r}")
                    if _parse_iso_utc(s_item.get("retrieved_at_utc")) is None:
                        d_fc.append(f"forecast source {s_id} 缺少含時區 retrieved_at_utc")
                if r_fc.status_code == 200 and not (fc_src_ids & TRUSTED_HOURLY_PM25_SOURCE_IDS):
                    d_fc.append(
                        f"forecast sources 缺少有效官方逐時來源（需至少含 AQX_P_13 / AQX_P_488 / AQX_P_432 之一，實測：{sorted(fc_src_ids)}）"
                    )
                origin_dt = _parse_iso_utc(b_fc.get("origin_at_utc"))
                if origin_dt is None or origin_dt.minute != 0 or origin_dt.second != 0:
                    d_fc.append(f"origin_at_utc 非合法整點 UTC：{b_fc.get('origin_at_utc')!r}")

                if r_fc.status_code == 200 and fc_status in {"ok", "partial"}:
                    seen_h: set[int] = set()
                    for item in forecasts:
                        if not isinstance(item, Mapping):
                            d_fc.append("forecasts 包含非物件項目")
                            continue
                        if str(item.get("station_id") or "").strip() != sid:
                            d_fc.append(f"forecast 項目 station_id 預期 {sid!r}，實測 {item.get('station_id')!r}")
                        hh = item.get("horizon_hours")
                        if hh not in {1, 3, 6}:
                            d_fc.append(f"非允許預測時距：{hh!r}")
                        else:
                            seen_h.add(int(hh))
                        if item.get("is_official_aqi") is not False:
                            d_fc.append("模型預測 is_official_aqi 必須為 false")
                        if item.get("unit") != "μg/m³":
                            d_fc.append(f"unit 預期 μg/m³，實測 {item.get('unit')!r}")
                        if item.get("feature_schema_version") != "w3.features.v1":
                            d_fc.append(f"feature_schema_version 預期 w3.features.v1，實測 {item.get('feature_schema_version')!r}")
                        mv = str(item.get("model_version") or "").strip()
                        if not mv or mv == "unknown":
                            d_fc.append("forecast 缺少有效 model_version")
                        else:
                            observed_model_version = mv
                            if not allow_synthetic_model_version and "synthetic" in mv.lower():
                                d_fc.append(f"拒絕合成模型版本冒充正式 W3 模型：{mv!r}")
                            if mv != pinned_model_version:
                                d_fc.append(f"model_version 與負責人核准鎖定值不符（預期 {pinned_model_version!r}，實測 {mv!r}）")
                        dv = str(item.get("dataset_version") or "").strip().lower()
                        if not SHA256_HEX_RE.fullmatch(dv):
                            d_fc.append(
                                f"horizon={hh}h 之 dataset_version（測站 canonical_series_sha256）缺失或非合法 64 位 SHA256：{item.get('dataset_version')!r}"
                            )
                        else:
                            if observed_station_series_sha256 is None:
                                observed_station_series_sha256 = dv
                            elif observed_station_series_sha256 != dv:
                                d_fc.append(
                                    f"同站各時距 dataset_version 不一致（{observed_station_series_sha256!r} vs {dv!r}）"
                                )
                            if pinned_station_series_sha256 and dv != pinned_station_series_sha256:
                                d_fc.append(
                                    f"dataset_version（測站 canonical_series_sha256）與核准鎖定值不符（預期 {pinned_station_series_sha256!r}，實測 {dv!r}；請勿誤填全域 Frozen Split Manifest SHA256）"
                                )
                        mae_val = _validate_validation_error_reference(
                            item.get("error_reference"),
                            label=f"forecast({hh}h)",
                            diagnostics=d_fc,
                        )
                        if mae_val is not None and isinstance(hh, int):
                            validation_mae_reference_by_horizon[f"{hh}h"] = mae_val
                        t_dt = _parse_iso_utc(item.get("target_at"))
                        if origin_dt is not None and isinstance(hh, int):
                            if t_dt is None or t_dt != origin_dt + timedelta(hours=hh):
                                d_fc.append(f"horizon={hh}h 之 target_at ({item.get('target_at')!r}) 不等於 origin + {hh}h")
                        val = item.get("pm25_ug_m3")
                        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) < 0.0:
                            d_fc.append(f"pm25_ug_m3 非合法非負數值：{val!r}")
                    if seen_h != {1, 3, 6}:
                        d_fc.append(f"1/3/6h 預測不齊全（實測：{sorted(seen_h)}）")

                    fc_outcome = "failed" if d_fc else ("passed" if fc_status == "ok" else "degraded")
                    if fc_outcome == "passed":
                        live_forecast_passed = True
                    elif fc_outcome == "degraded":
                        d_fc.append("預測回傳 partial（例如缺 lag_0h 延遲警示），標記 degraded")
                elif r_fc.status_code == 503 and fc_status == "unavailable" and fc_reason in DEGRADED_FORECAST_REASONS:
                    if forecasts != []:
                        d_fc.append("503 unavailable 時 forecasts 必須為空陣列")
                    fc_outcome = "failed" if d_fc else "degraded"
                    if fc_outcome == "degraded":
                        d_fc.append(
                            f"W3 模型已載入但即時觀測新鮮度／歷史不足（reason={fc_reason!r}, age_h={b_fc.get('observation_age_hours')}），誠實降級為 degraded"
                        )
                else:
                    d_fc.append(f"非預期 forecast 回應：HTTP {r_fc.status_code} / status={fc_status!r} / reason={fc_reason!r}")
                    fc_outcome = "failed"

                cases.append(
                    W6cCaseResult(
                        case_id="W6C_LIVE_FORECAST_1_3_6H",
                        method="POST",
                        path="/api/v1/forecast",
                        actual_http=r_fc.status_code,
                        outcome=fc_outcome,
                        elapsed_ms=r_fc.elapsed_ms,
                        data_mode=mode,
                        is_synthetic=is_syn,
                        model_version=observed_model_version,
                        trace_id=trace_id,
                        excerpt={
                            "status": fc_status,
                            "reason": fc_reason or None,
                            "forecasts_count": len(forecasts),
                            "origin_at_utc": b_fc.get("origin_at_utc"),
                            "observation_age_hours": b_fc.get("observation_age_hours"),
                            "model_version": observed_model_version,
                            "station_series_sha256": observed_station_series_sha256,
                            "validation_mae_ug_m3": dict(validation_mae_reference_by_horizon),
                        },
                        diagnostics=d_fc,
                    )
                )

            # 3. POST /api/v1/activity/estimate (1h)
            r_a1, b_a1, e_a1 = _fetch_and_parse(
                case_id="W6C_LIVE_ACTIVITY_1H",
                method="POST",
                path="/api/v1/activity/estimate",
                payload={
                    "station_id": sid,
                    "activity_type": "jogging",
                    "population_group": "general",
                    "candidate_horizons": [1, 3],
                    "duration_hours": 1.0,
                    "mode": "live",
                },
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
            )
            act1_passed = False
            if e_a1 is not None:
                cases.append(e_a1)
            else:
                assert b_a1 is not None
                d_a1: list[str] = []
                mode, is_syn, trace_id = _check_live_envelope(r_a1, b_a1, d_a1)
                exp1 = b_a1.get("exposure_estimate") if isinstance(b_a1.get("exposure_estimate"), Mapping) else {}
                a1_status = b_a1.get("status")
                if str(b_a1.get("station_id") or "").strip() != sid:
                    d_a1.append(f"activity(1h) station_id 預期 {sid!r}，實測 {b_a1.get('station_id')!r}")
                if r_a1.status_code == 200 and a1_status in {"ok", "partial"}:
                    if exp1.get("coverage_ratio") != 1.0 or exp1.get("verified_future_coverage_ratio") != 1.0:
                        d_a1.append(f"1h 活動預期 verified_future_coverage_ratio=1.0，實測 {exp1.get('verified_future_coverage_ratio')!r}")
                    if exp1.get("exposure_index_ug_h_m3") is None:
                        d_a1.append("1h 有驗證預測時 exposure_index_ug_h_m3 不可為 null")
                    segs1 = exp1.get("segments") if isinstance(exp1.get("segments"), list) else []
                    if not segs1 or f"model_pm25:{pinned_model_version}" not in str(segs1[0].get("concentration_source") or ""):
                        d_a1.append(f"1h 活動濃度來源未綁定核准模型版本 {pinned_model_version!r}")
                    a1_outcome = "failed" if d_a1 else "passed"
                    act1_passed = a1_outcome == "passed"
                elif r_a1.status_code == 503 and a1_status == "unavailable":
                    if exp1.get("coverage_ratio") != 0.0 or exp1.get("exposure_index_ug_h_m3") is not None:
                        d_a1.append("503 降級時 coverage_ratio 必為 0.0 且 exposure_index 必為 null")
                    a1_outcome = "failed" if d_a1 else "degraded"
                    if a1_outcome == "degraded":
                        d_a1.append(f"上游新鮮資料不足導致活動估算安全降級 503（reason={b_a1.get('reason')!r}）")
                else:
                    d_a1.append(f"非預期 1h activity 回應：HTTP {r_a1.status_code} / status={a1_status!r}")
                    a1_outcome = "failed"
                cases.append(
                    W6cCaseResult(
                        case_id="W6C_LIVE_ACTIVITY_1H",
                        method="POST",
                        path="/api/v1/activity/estimate",
                        actual_http=r_a1.status_code,
                        outcome=a1_outcome,
                        elapsed_ms=r_a1.elapsed_ms,
                        data_mode=mode,
                        is_synthetic=is_syn,
                        model_version=observed_model_version,
                        trace_id=trace_id,
                        excerpt={
                            "status": a1_status,
                            "coverage_ratio": exp1.get("coverage_ratio"),
                            "exposure_index_ug_h_m3": exp1.get("exposure_index_ug_h_m3"),
                        },
                        diagnostics=d_a1,
                    )
                )

            # 4. POST /api/v1/activity/estimate (2h -> 50% coverage, 絕不內插 +2h)
            r_a2, b_a2, e_a2 = _fetch_and_parse(
                case_id="W6C_LIVE_ACTIVITY_2H_NO_INTERP",
                method="POST",
                path="/api/v1/activity/estimate",
                payload={
                    "station_id": sid,
                    "activity_type": "jogging",
                    "population_group": "general",
                    "candidate_horizons": [1, 3],
                    "duration_hours": 2.0,
                    "mode": "live",
                },
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
            )
            act2_passed = False
            if e_a2 is not None:
                cases.append(e_a2)
            else:
                assert b_a2 is not None
                d_a2: list[str] = []
                mode, is_syn, trace_id = _check_live_envelope(r_a2, b_a2, d_a2)
                exp2 = b_a2.get("exposure_estimate") if isinstance(b_a2.get("exposure_estimate"), Mapping) else {}
                a2_status = b_a2.get("status")
                if str(b_a2.get("station_id") or "").strip() != sid:
                    d_a2.append(f"activity(2h) station_id 預期 {sid!r}，實測 {b_a2.get('station_id')!r}")
                if r_a2.status_code == 200 and a2_status == "partial":
                    if exp2.get("coverage_ratio") != 0.5 or exp2.get("verified_future_coverage_ratio") != 0.5:
                        d_a2.append(f"2h 活動不得內插 +2h，coverage_ratio 必須為 0.5（實測 {exp2.get('coverage_ratio')!r}）")
                    segs2 = exp2.get("segments") if isinstance(exp2.get("segments"), list) else []
                    if len(segs2) < 2 or segs2[1].get("concentration_ug_m3") is not None:
                        d_a2.append("2h 活動第 2 段未覆蓋時槽必須為 null（禁止內插）")
                    if not segs2 or f"model_pm25:{pinned_model_version}" not in str(segs2[0].get("concentration_source") or ""):
                        d_a2.append(f"2h 活動濃度來源未綁定核准模型版本 {pinned_model_version!r}")
                    a2_outcome = "failed" if d_a2 else "passed"
                    act2_passed = a2_outcome == "passed"
                elif r_a2.status_code == 503 and a2_status == "unavailable":
                    if exp2.get("coverage_ratio") != 0.0 or exp2.get("exposure_index_ug_h_m3") is not None:
                        d_a2.append("503 降級時 coverage_ratio 必為 0.0 且 exposure_index 必為 null")
                    a2_outcome = "failed" if d_a2 else "degraded"
                    if a2_outcome == "degraded":
                        d_a2.append(f"上游新鮮資料不足導致 2h 活動估算安全降級 503（reason={b_a2.get('reason')!r}）")
                else:
                    d_a2.append(f"非預期 2h activity 回應：HTTP {r_a2.status_code} / status={a2_status!r}")
                    a2_outcome = "failed"
                cases.append(
                    W6cCaseResult(
                        case_id="W6C_LIVE_ACTIVITY_2H_NO_INTERP",
                        method="POST",
                        path="/api/v1/activity/estimate",
                        actual_http=r_a2.status_code,
                        outcome=a2_outcome,
                        elapsed_ms=r_a2.elapsed_ms,
                        data_mode=mode,
                        is_synthetic=is_syn,
                        model_version=observed_model_version,
                        trace_id=trace_id,
                        excerpt={
                            "status": a2_status,
                            "coverage_ratio": exp2.get("coverage_ratio"),
                            "exposure_index_ug_h_m3": exp2.get("exposure_index_ug_h_m3"),
                        },
                        diagnostics=d_a2,
                    )
                )
            live_activity_passed = act1_passed and act2_passed

            # 5. POST /api/v1/agent/query (mode=live)
            r_ag, b_ag, e_ag = _fetch_and_parse(
                case_id="W6C_LIVE_AGENT_QUERY",
                method="POST",
                path="/api/v1/agent/query",
                payload={
                    "query_text": "請問未來 1 小時和 3 小時哪個時段比較適合一般民眾慢跑 1 小時？請一併提供活動暴露估算。",
                    "station_id": sid,
                    "city": "臺中市",
                    "population_group": "general",
                    "activity_type": "jogging",
                    "timezone": "Asia/Taipei",
                    "mode": "live",
                },
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
            )
            if e_ag is not None:
                cases.append(e_ag)
            else:
                assert b_ag is not None
                d_ag: list[str] = []
                cache_control = r_ag.headers.get("cache-control")
                if not cache_control or "no-store" not in cache_control.lower():
                    d_ag.append(f"缺少 Cache-Control: no-store（實測：{cache_control!r}）")
                trace_id = b_ag.get("trace_id") or r_ag.headers.get("x-airguard-trace-id")
                if not isinstance(trace_id, str) or not trace_id.strip():
                    d_ag.append("缺少非空 trace_id")
                    trace_id = None
                header_mode = r_ag.headers.get("x-airguard-data-mode")
                if header_mode != "live":
                    d_ag.append(f"Agent 回應 Header X-AirGuard-Data-Mode 必須明確為 'live'（實測：{header_mode!r}）")
                mode = header_mode
                # report.schema.json 主體不含 is_synthetic 欄位：不可將缺漏欄位冒認為 False；
                # 若主體明確帶出 is_synthetic，必須為 False；同時核對 limitations 不含合成示範宣告
                raw_ag_syn = b_ag.get("is_synthetic")
                if "is_synthetic" in b_ag:
                    if raw_ag_syn is not False:
                        d_ag.append(f"Agent 回應 is_synthetic 不可為 {raw_ag_syn!r}")
                    is_syn: bool | None = raw_ag_syn if isinstance(raw_ag_syn, bool) else None
                else:
                    is_syn = None
                ag_lims = b_ag.get("limitations") if isinstance(b_ag.get("limitations"), list) else []
                if any("synthetic_demo" in str(x).lower() or "合成示範" in str(x) for x in ag_lims):
                    d_ag.append("Live 模式 Agent 回應 limitations 偵測到合成示範宣告（禁止混用 Synthetic）")
                if _contains_secret_leak(r_ag.body_text) or _contains_secret_leak(
                    "\n".join(f"{k}: {v}" for k, v in r_ag.headers.items())
                ):
                    d_ag.append("Agent 回應偵測到疑似金鑰洩漏！")

                ver = b_ag.get("verification") if isinstance(b_ag.get("verification"), Mapping) else {}
                ag_status = b_ag.get("status")
                if b_ag.get("planner_mode") != "rule_only":
                    d_ag.append(f"planner_mode 預期 rule_only，實測 {b_ag.get('planner_mode')!r}")
                if ver.get("passed") is not True:
                    d_ag.append(f"Agent verification.passed 必須為 true（實測 {ver.get('passed')!r}）")
                if not isinstance(b_ag.get("tool_trace"), list) or len(b_ag.get("tool_trace") or []) == 0:
                    d_ag.append("缺少非空 tool_trace")

                # 核對 Agent 之官方來源、測站與模型版本一致性（無論 ok 或 partial，皆不可容許錯測站、錯版本或缺少來源）
                ag_forecasts = b_ag.get("forecasts") if isinstance(b_ag.get("forecasts"), list) else []
                ag_sources = b_ag.get("sources") if isinstance(b_ag.get("sources"), list) else []
                ag_src_ids = {str(s.get("source_id")) for s in ag_sources if isinstance(s, Mapping) and s.get("source_id")}
                ag_aqi = b_ag.get("official_aqi") if isinstance(b_ag.get("official_aqi"), Mapping) else None

                if ag_aqi is not None:
                    if str(ag_aqi.get("station_id") or "").strip() != sid:
                        d_ag.append(f"Agent official_aqi.station_id 預期 {sid!r}，實測 {ag_aqi.get('station_id')!r}")
                    if ag_aqi.get("source_id") != "AQX_P_432":
                        d_ag.append(f"Agent official_aqi.source_id 預期 AQX_P_432，實測 {ag_aqi.get('source_id')!r}")

                for afc in ag_forecasts:
                    if not isinstance(afc, Mapping):
                        d_ag.append("Agent forecasts 包含非物件項目")
                        continue
                    if str(afc.get("station_id") or "").strip() != sid:
                        d_ag.append(f"Agent forecast station_id 預期 {sid!r}，實測 {afc.get('station_id')!r}")
                    if str(afc.get("model_version") or "").strip() != pinned_model_version:
                        d_ag.append(
                            f"Agent forecast model_version 與鎖定值不符（預期 {pinned_model_version!r}，實測 {afc.get('model_version')!r}）"
                        )
                    if pinned_station_series_sha256:
                        ag_dv = str(afc.get("dataset_version") or "").strip().lower()
                        if ag_dv != pinned_station_series_sha256:
                            d_ag.append(
                                f"Agent forecast dataset_version（測站 canonical_series_sha256）與鎖定值不符（預期 {pinned_station_series_sha256!r}，實測 {ag_dv!r}）"
                            )
                    if afc.get("horizon_hours") not in {1, 3, 6}:
                        d_ag.append(f"Agent forecast 含非允許時距：{afc.get('horizon_hours')!r}")
                    _validate_validation_error_reference(
                        afc.get("error_reference"),
                        label=f"agent_forecast({afc.get('horizon_hours')}h)",
                        diagnostics=d_ag,
                    )

                if r_ag.status_code == 200 and ag_status in {"ok", "partial"}:
                    if "AQX_P_432" not in ag_src_ids:
                        d_ag.append(f"Agent sources 缺少 AQX_P_432（實測：{sorted(ag_src_ids)}）")
                    if not (ag_src_ids & TRUSTED_HOURLY_PM25_SOURCE_IDS):
                        d_ag.append(
                            f"Agent sources 缺少受信任逐時 PM2.5 官方來源（實測：{sorted(ag_src_ids)}）"
                        )
                    for s_item in ag_sources:
                        if not isinstance(s_item, Mapping) or not s_item.get("source_id"):
                            continue
                        s_id = str(s_item["source_id"]).strip()
                        if s_id in TRUSTED_HOURLY_PM25_SOURCE_IDS:
                            if _parse_iso_utc(s_item.get("retrieved_at_utc")) is None:
                                d_ag.append(f"Agent source {s_id} 缺少含時區 retrieved_at_utc")
                if r_ag.status_code == 200 and ag_status == "ok":
                    pos_issues = _validate_agent_positive_evidence(
                        b_ag,
                        station_id=sid,
                        pinned_model_version=pinned_model_version,
                    )
                    for issue in pos_issues:
                        d_ag.append(f"Agent 正例缺少必要結構化證據（{issue}）")

                # 依 PR #56 保守安全契約：僅當全部結構化證據同時成立（新鮮 AQI、官方指引 ok、100% 未來暴露估算 ok、
                # 無 lag_0h 缺漏、tool_trace 僅 compare_windows 具 difference_within_model_uncertainty 且其餘工具全 ok、
                # 且 considered_windows 數值確實滿足 |ΔPM2.5| <= max(MAE)）時，status='partial' 才視為保守平手通過。
                ag_exp = b_ag.get("exposure_estimate") if isinstance(b_ag.get("exposure_estimate"), Mapping) else None
                ag_guid = b_ag.get("official_guidance") if isinstance(b_ag.get("official_guidance"), Mapping) else None
                ag_interp = b_ag.get("interpreted_request") if isinstance(b_ag.get("interpreted_request"), Mapping) else {}
                ag_ranking_reliable = ag_interp.get("ranking_reliable")
                is_valid_conservative_tie = False
                tie_reject_reasons: list[str] = []
                compare_windows_reason: str | None = None
                if r_ag.status_code == 200 and ag_status == "partial":
                    is_valid_conservative_tie, tie_reject_reasons, compare_windows_reason = (
                        _evaluate_agent_conservative_tie(
                            status_code=r_ag.status_code,
                            body=b_ag,
                            station_id=sid,
                            pinned_model_version=pinned_model_version,
                        )
                    )

                if d_ag:
                    ag_outcome = "failed"
                elif r_ag.status_code == 200 and (
                    (ag_status == "ok" and len(ag_forecasts) >= 2) or is_valid_conservative_tie
                ):
                    ag_outcome = "passed"
                    live_agent_passed = True
                elif r_ag.status_code in {200, 503} and ag_status in {"partial", "unavailable"}:
                    ag_outcome = "degraded"
                    if tie_reject_reasons:
                        d_ag.append(
                            f"Agent 安全降級且不符合 MAE 保守平手結構契約（status={ag_status!r}; reasons={', '.join(tie_reject_reasons)}）"
                        )
                    else:
                        d_ag.append(f"Agent 因上游新鮮度或資料缺漏安全降級（status={ag_status!r}）")
                else:
                    ag_outcome = "failed"
                    d_ag.append(f"非預期 Agent 回應：HTTP {r_ag.status_code} / status={ag_status!r}")
                cases.append(
                    W6cCaseResult(
                        case_id="W6C_LIVE_AGENT_QUERY",
                        method="POST",
                        path="/api/v1/agent/query",
                        actual_http=r_ag.status_code,
                        outcome=ag_outcome,
                        elapsed_ms=r_ag.elapsed_ms,
                        data_mode=mode,
                        is_synthetic=is_syn,
                        model_version=observed_model_version,
                        trace_id=trace_id,
                        excerpt={
                            "status": ag_status,
                            "planner_mode": b_ag.get("planner_mode"),
                            "verification_passed": ver.get("passed"),
                            "forecasts_count": len(b_ag.get("forecasts") or []),
                            "tools_called": len(b_ag.get("tool_trace") or []),
                            "official_guidance_status": ag_guid.get("status") if ag_guid else None,
                            "exposure_coverage_ratio": ag_exp.get("coverage_ratio") if ag_exp else None,
                            "exposure_index_ug_h_m3": ag_exp.get("exposure_index_ug_h_m3") if ag_exp else None,
                            "ranking_reliable": ag_ranking_reliable,
                            "compare_windows_reason": compare_windows_reason,
                            "conservative_tie_within_mae": bool(is_valid_conservative_tie),
                        },
                        diagnostics=d_ag,
                    )
                )

            # 6. Negative: POST /api/v1/forecast [2, 7] -> 422 out_of_horizon
            r_n1, b_n1, e_n1 = _fetch_and_parse(
                case_id="W6C_NEG_UNSUPPORTED_HORIZON",
                method="POST",
                path="/api/v1/forecast",
                payload={"station_id": sid, "horizons": [2, 7], "mode": "live"},
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
            )
            if e_n1 is not None:
                cases.append(e_n1)
            else:
                assert b_n1 is not None
                d_n1: list[str] = []
                mode, is_syn, trace_id = _check_live_envelope(r_n1, b_n1, d_n1)
                if r_n1.status_code != 422 or b_n1.get("status") != "out_of_horizon":
                    d_n1.append(f"不支援時距 [2,7] 預期 HTTP 422 out_of_horizon，實測 {r_n1.status_code}/{b_n1.get('status')!r}")
                cases.append(
                    W6cCaseResult(
                        case_id="W6C_NEG_UNSUPPORTED_HORIZON",
                        method="POST",
                        path="/api/v1/forecast",
                        actual_http=r_n1.status_code,
                        outcome="passed" if not d_n1 else "failed",
                        elapsed_ms=r_n1.elapsed_ms,
                        data_mode=mode,
                        is_synthetic=is_syn,
                        model_version=None,
                        trace_id=trace_id,
                        excerpt={"status": b_n1.get("status"), "reason": b_n1.get("reason")},
                        diagnostics=d_n1,
                    )
                )

            # 7. Negative: POST /api/v1/activity/estimate source_preference=official_observed_pm25 -> 422
            r_n2, b_n2, e_n2 = _fetch_and_parse(
                case_id="W6C_NEG_NO_FAKE_FUTURE_SOURCE",
                method="POST",
                path="/api/v1/activity/estimate",
                payload={
                    "station_id": sid,
                    "activity_type": "jogging",
                    "population_group": "general",
                    "candidate_horizons": [1],
                    "duration_hours": 1.0,
                    "source_preference": "official_observed_pm25",
                    "mode": "live",
                },
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
            )
            if e_n2 is not None:
                cases.append(e_n2)
            else:
                assert b_n2 is not None
                d_n2: list[str] = []
                mode, is_syn, trace_id = _check_live_envelope(r_n2, b_n2, d_n2)
                if r_n2.status_code != 422 or b_n2.get("reason") != "future_window_requires_verified_forecast":
                    d_n2.append(
                        f"禁止以當下觀測冒充未來，預期 HTTP 422 future_window_requires_verified_forecast，實測 {r_n2.status_code}/{b_n2.get('reason')!r}"
                    )
                cases.append(
                    W6cCaseResult(
                        case_id="W6C_NEG_NO_FAKE_FUTURE_SOURCE",
                        method="POST",
                        path="/api/v1/activity/estimate",
                        actual_http=r_n2.status_code,
                        outcome="passed" if not d_n2 else "failed",
                        elapsed_ms=r_n2.elapsed_ms,
                        data_mode=mode,
                        is_synthetic=is_syn,
                        model_version=None,
                        trace_id=trace_id,
                        excerpt={"status": b_n2.get("status"), "reason": b_n2.get("reason")},
                        diagnostics=d_n2,
                    )
                )

    passed_n = sum(1 for c in cases if c.outcome == "passed")
    degraded_n = sum(1 for c in cases if c.outcome == "degraded")
    failed_n = sum(1 for c in cases if c.outcome == "failed")
    blocked_n = sum(1 for c in cases if c.outcome == "blocked")
    not_run_n = sum(1 for c in cases if c.outcome == "not_run")

    # 嚴格安全優先序：failed > blocked > degraded > passed > not_run
    if failed_n > 0:
        overall = "failed"
    elif blocked_n > 0:
        overall = "blocked"
    elif degraded_n > 0:
        overall = "degraded"
    elif passed_n == len(cases):
        overall = "passed"
    else:
        overall = "not_run"

    ml_live_verified = (
        pinned_model_version is not None
        and observed_model_version == pinned_model_version
        and observed_station_series_sha256 is not None
        and (
            pinned_station_series_sha256 is None
            or observed_station_series_sha256 == pinned_station_series_sha256
        )
        and set(validation_mae_reference_by_horizon.keys()) == {"1h", "3h", "6h"}
        and moenv_ready_flag
        and model_bundle_ready_flag
        and live_forecast_passed
        and live_activity_passed
        and live_agent_passed
        and failed_n == 0
        and blocked_n == 0
        and degraded_n == 0
    )

    return {
        "schema_version": "w6c.live_ml_smoke.v1",
        "executed_at_utc": executed_dt.isoformat(),
        "executed_at_tst": executed_dt.astimezone(TST).isoformat(),
        "base_url": normalized_url,
        "station_id": sid,
        "expected_model_version": pinned_model_version,
        "expected_station_series_sha256": pinned_station_series_sha256,
        "observed_station_series_sha256": observed_station_series_sha256,
        "validation_mae_reference_by_horizon": validation_mae_reference_by_horizon,
        "validation_mae_note": VALIDATION_MAE_DISCLAIMER,
        "commit_sha": commit_sha or None,
        "deployment_id": deployment_id or None,
        "moenv_ready": moenv_ready_flag,
        "model_bundle_ready": model_bundle_ready_flag,
        "observed_model_version": observed_model_version,
        "ml_live_verified": ml_live_verified,
        "overall_outcome": overall,
        "summary": {
            "total": len(cases),
            "passed": passed_n,
            "degraded": degraded_n,
            "failed": failed_n,
            "blocked": blocked_n,
            "not_run": not_run_n,
        },
        "cases": [asdict(c) for c in cases],
    }


def render_markdown_report(report: Mapping[str, Any]) -> str:
    s = report["summary"]
    mae_map = report.get("validation_mae_reference_by_horizon") or {}
    mae_str = (
        ", ".join(f"{k}: {v} μg/m³" for k, v in sorted(mae_map.items()))
        if isinstance(mae_map, Mapping) and mae_map
        else "unavailable"
    )
    lines = [
        "# W6c Production Live W3 ML Smoke Report",
        "",
        f"- **Executed (UTC)**: `{report['executed_at_utc']}`",
        f"- **Executed (Asia/Taipei)**: `{report['executed_at_tst']}`",
        f"- **Base URL**: `{report['base_url']}`",
        f"- **Target Station ID**: `{report['station_id']}`",
        f"- **Model Bundle Ready**: `{report['model_bundle_ready']}`",
        f"- **Expected Model Version**: `{report.get('expected_model_version') or 'not_pinned'}`",
        f"- **Observed Model Version**: `{report.get('observed_model_version') or 'unavailable'}`",
        f"- **Expected Station Series SHA256 (`canonical_series_sha256`)**: `{report.get('expected_station_series_sha256') or 'not_pinned'}`",
        f"- **Observed Station Series SHA256 (`forecast.dataset_version`)**: `{report.get('observed_station_series_sha256') or 'unavailable'}`",
        f"- **Offline Validation MAE Reference**（非預測信賴區間／非線上誤差保證）: `{mae_str}`",
        f"- **ML Live Verified**: **`{report['ml_live_verified']}`**",
        f"- **Overall Outcome**: **`{report['overall_outcome']}`**（{s['passed']} passed, {s['degraded']} degraded, {s['failed']} failed, {s['blocked']} blocked, {s['not_run']} not_run / {s['total']} total）",
    ]
    if s.get("failed", 0) > 0 and s.get("blocked", 0) > 0:
        lines.append("- **Priority Notice**: 同時出現 `failed` 與 `blocked`，依安全優先原則以 **`failed`（exit 1）** 呈現。")
    lines.extend(
        [
            "",
            "| Case ID | Method & Path | HTTP | Outcome | Model Version | `is_synthetic` | Trace ID | Excerpt / Diagnostics |",
            "|---|---|---:|---|---|---|---|---|",
        ]
    )
    for c in report["cases"]:
        http_s = str(c["actual_http"]) if c["actual_http"] is not None else "-"
        detail = "; ".join(c["diagnostics"]) if c["diagnostics"] else json.dumps(c["excerpt"], ensure_ascii=False)
        detail = detail.replace("|", "\\|")
        lines.append(
            f"| `{c['case_id']}` | `{c['method']} {c['path']}` | `{http_s}` | **`{c['outcome']}`** | "
            f"`{c['model_version'] or '-'}` | `{c['is_synthetic']}` | `{c['trace_id'] or '-'}` | `{detail}` |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AirGuard AI W6c Production Live W3 ML 同源驗收腳本（零金鑰）")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--allow-custom-host", action="store_true")
    parser.add_argument("--station-id", default=DEFAULT_STATION_ID)
    parser.add_argument("--expected-model-version", default=None, help="必填（未填回 blocked）：負責人核准之正式模型版本（例：w3-v1-f25afb32-ffca6a0b）")
    parser.add_argument(
        "--expected-station-series-sha256",
        default=None,
        help="選填：核准之目標測站 canonical_series_sha256（64 位十六進位，比對 forecast.dataset_version；非全域 Frozen Split Manifest SHA256）",
    )
    parser.add_argument(
        "--canary-token-env",
        default=None,
        help="選填：隔離 Canary 驗證時由此環境變數讀取 X-AirGuard-Canary-Token（禁止傳明文至 CLI 參數，亦絕不輸出至報告）",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SEC)
    parser.add_argument("--commit-sha", default=None)
    parser.add_argument("--deployment-id", default=None)
    parser.add_argument("--json-out", default=None)
    parser.add_argument("--md-out", default=None)
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args(argv)

    requester_fn = default_http_requester
    if args.canary_token_env:
        tok_val = str(os.environ.get(args.canary_token_env) or "").strip()
        if not tok_val:
            print(f"ERROR: 環境變數 {args.canary_token_env} 未設定或為空", file=sys.stderr)
            return 2
        _canary_hdrs = {"X-AirGuard-Canary-Token": tok_val}
        requester_fn = lambda m, u, p, t: default_http_requester(m, u, p, t, extra_headers=_canary_hdrs)  # noqa: E731

    try:
        report = run_w6c_live_ml_smoke(
            base_url=args.base_url,
            allow_custom_host=args.allow_custom_host,
            station_id=args.station_id,
            expected_model_version=args.expected_model_version,
            expected_station_series_sha256=args.expected_station_series_sha256,
            timeout_sec=args.timeout,
            commit_sha=args.commit_sha,
            deployment_id=args.deployment_id,
            requester=requester_fn,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json_out:
        p = Path(args.json_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_text = render_markdown_report(report)
    if args.md_out:
        p = Path(args.md_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md_text, encoding="utf-8")

    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(md_text)

    outcome = report["overall_outcome"]
    if outcome == "passed":
        return 0
    if outcome == "degraded":
        return 3
    if outcome == "blocked":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
