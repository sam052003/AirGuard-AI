#!/usr/bin/env python3
"""W6b｜AirGuard AI Production Live MOENV 同源雲端驗收腳本（零金鑰輸入、唯讀低流量、僅使用 Python 標準庫）。

用途：
- 針對既有正式前端同源網址（預設 https://air-guard-ai-mu.vercel.app）執行 Live MOENV 契約驗證：
  1. GET  /api/v1/health?mode=live（驗證 moenv_ready；未設 Key 時回 blocked 並停止後續上游請求，絕不偽報 passed）
  2. GET  /api/v1/stations?county=臺中市&mode=live（AQX_P_07，不硬編碼固定站數，記錄座標完整度）
  3. GET  /api/v1/aqi?station_id=32&population_group=general&mode=live（AQX_P_432，分離 AQI／當小時 PM2.5／移動平均 PM2.5 與新鮮度；stale／partial／503 分類為 degraded）
  4. GET  /api/v1/history?station_id=32&hours=24&mode=live（AQX_P_13，每日批次更新不強制最新為當小時，計算實測延遲小時數、缺值維持 null 不補 0）
  5. POST /api/v1/forecast（mode=live，W6b 未部署 W3 模型封包時必須安全降級 503 unavailable 且絕不混入 Synthetic 預測）
  6. POST /api/v1/activity/estimate（mode=live，無驗證預測時必須安全降級 503 unavailable、coverage_ratio=0、exposure_index=null）

安全邊界：
- 不讀取 `.env`、不接受或傳送任何 MOENV／LLM API Key。
- 預設僅允許受控正式前端公開 HTTPS 網域（可透過 `--allow-custom-host` 顯式允許其他公開 HTTPS 網域，仍嚴格禁止 HTTP／localhost／私網 IP／帳密／query／fragment）。
- 所有 HTTP Redirect Location 皆經嚴格脫敏（剝除帳密、query、token 與 fragment），且回應與標頭全面掃描疑似金鑰／上游授權參數洩漏。
- 嚴格區分 `passed`（exit 0）、`degraded`（exit 3）、`blocked`（exit 2）、`failed`（exit 1）與 `not_run`；明確區分「Key 已設定（moenv_key_configured）」與「上游官方資料已實際驗證（live_upstream_data_verified）」。
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import math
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
REQUIRED_OFFICIAL_SOURCES = ("AQX_P_07", "AQX_P_432", "AQX_P_13")
ALLOWED_W6B_PROFILES = ("w6b_no_model", "moenv_only")
DEFAULT_W6B_PROFILE = "w6b_no_model"
DEFAULT_STATION_ID = "32"
DEFAULT_TIMEOUT_SEC = 20.0
MAX_TIMEOUT_SEC = 60.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB 安全上限

UTC = timezone.utc
TST = timezone(timedelta(hours=8))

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


@dataclass
class HttpResponseData:
    status_code: int
    headers: dict[str, str]
    body_text: str
    elapsed_ms: float
    error: str | None = None


@dataclass
class LiveCaseResult:
    case_id: str
    method: str
    path: str
    actual_http: int | None
    outcome: str  # "passed" | "degraded" | "failed" | "blocked" | "not_run"
    elapsed_ms: float
    data_mode: str | None
    is_synthetic: bool | None
    source_id: str | None
    freshness_or_lag: str | None
    trace_id: str | None
    cache_control: str | None
    excerpt: dict[str, Any]
    diagnostics: list[str]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁止自動跟隨 301/302/307/308，避免靜默轉送至 SSO 登入頁或外部站點。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def validate_base_url(raw_url: str, *, allow_custom_host: bool = False) -> str:
    """嚴格驗證受控公開 HTTPS Base URL：禁止 HTTP、localhost、私網 IP、帳密、query 或 fragment。"""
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
    if ip_obj is not None:
        if (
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
            f"主機 {host!r} 不在 W6b 受控正式前端白名單 {sorted(CONTROLLED_ALLOWED_HOSTS)} 內；"
            "若為合法公開測試網域請明確傳入 --allow-custom-host"
        )
    path = parsed.path.rstrip("/")
    return f"https://{parsed.netloc}{path}"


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


def _contains_secret_leak(text: str) -> bool:
    return any(pat.search(text) for pat in SECRET_LEAK_PATTERNS)


def sanitize_redirect_location(location: str | None) -> str:
    """嚴格脫敏 HTTP Redirect Location：完全剝除帳密、query、token 與 fragment。"""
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


def default_http_requester(
    method: str,
    url: str,
    payload: Mapping[str, Any] | None,
    timeout_sec: float,
) -> HttpResponseData:
    headers = {
        "Accept": "application/json",
        "User-Agent": "AirGuard-AI-W6b-Live-Smoke/1.0",
    }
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
                return HttpResponseData(
                    status_code=int(resp.status),
                    headers=resp_headers,
                    body_text="",
                    elapsed_ms=elapsed,
                    error="response_exceeded_max_bytes",
                )
            return HttpResponseData(
                status_code=int(resp.status),
                headers=resp_headers,
                body_text=raw_bytes.decode("utf-8", errors="replace"),
                elapsed_ms=elapsed,
            )
    except urllib.error.HTTPError as exc:
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        try:
            raw_bytes = exc.read(MAX_RESPONSE_BYTES)
            text = raw_bytes.decode("utf-8", errors="replace")
        except Exception:
            text = ""
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        code = int(exc.code)
        try:
            exc.close()
        except Exception:
            pass
        return HttpResponseData(
            status_code=code,
            headers=resp_headers,
            body_text=text,
            elapsed_ms=elapsed,
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        return HttpResponseData(
            status_code=0,
            headers={},
            body_text="",
            elapsed_ms=elapsed,
            error=f"network_error:{type(exc).__name__}",
        )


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


def _check_live_envelope(
    resp: HttpResponseData,
    body: Mapping[str, Any],
    diagnostics: list[str],
) -> tuple[str | None, bool | None, str | None, str | None]:
    cache_control = resp.headers.get("cache-control")
    if not cache_control or "no-store" not in cache_control.lower():
        diagnostics.append(f"缺少 Cache-Control: no-store（實測：{cache_control!r}）")

    trace_id = body.get("trace_id") or resp.headers.get("x-airguard-trace-id")
    if not isinstance(trace_id, str) or not trace_id.strip():
        diagnostics.append("缺少非空 trace_id")
        trace_id = None

    body_mode = body.get("data_mode")
    header_mode = resp.headers.get("x-airguard-data-mode")
    effective_mode = str(body_mode) if body_mode is not None else (str(header_mode) if header_mode else None)
    if effective_mode != "live":
        diagnostics.append(f"Live 端點 data_mode 必須為 'live'（實測：{effective_mode!r}）")
    if header_mode is not None and str(header_mode) != "live":
        diagnostics.append(f"Header X-AirGuard-Data-Mode 必須為 'live'（實測：{header_mode!r}）")

    is_synthetic = body.get("is_synthetic")
    if is_synthetic is not False:
        diagnostics.append(f"Live 模式 is_synthetic 必須為 false（實測：{is_synthetic!r}，禁止以合成資料冒充 Live）")

    header_blob = "\n".join(f"{k}: {v}" for k, v in resp.headers.items())
    if _contains_secret_leak(resp.body_text) or _contains_secret_leak(header_blob):
        diagnostics.append("回應主體或標頭偵測到疑似金鑰或授權 URL 洩漏！")

    return effective_mode, is_synthetic if isinstance(is_synthetic, bool) else None, trace_id, cache_control


def _skipped_case(case_id: str, method: str, path: str, reason: str) -> LiveCaseResult:
    return LiveCaseResult(
        case_id=case_id,
        method=method,
        path=path,
        actual_http=None,
        outcome="not_run",
        elapsed_ms=0.0,
        data_mode=None,
        is_synthetic=None,
        source_id=None,
        freshness_or_lag=None,
        trace_id=None,
        cache_control=None,
        excerpt={},
        diagnostics=[reason],
    )


def _fetch_and_parse(
    *,
    case_id: str,
    method: str,
    path: str,
    payload: Mapping[str, Any] | None,
    base_url: str,
    timeout_sec: float,
    requester: Callable[[str, str, Mapping[str, Any] | None, float], HttpResponseData],
) -> tuple[HttpResponseData, Mapping[str, Any] | None, LiveCaseResult | None]:
    resp = requester(method, f"{base_url}{path}", payload, timeout_sec)
    if resp.error:
        return resp, None, LiveCaseResult(
            case_id=case_id,
            method=method,
            path=path,
            actual_http=resp.status_code or None,
            outcome="failed",
            elapsed_ms=resp.elapsed_ms,
            data_mode=None,
            is_synthetic=None,
            source_id=None,
            freshness_or_lag=None,
            trace_id=None,
            cache_control=resp.headers.get("cache-control"),
            excerpt={},
            diagnostics=[resp.error],
        )

    blocked_reason = _detect_deployment_block(resp)
    if blocked_reason is not None:
        safe_redirect = (
            sanitize_redirect_location(resp.headers.get("location"))
            if resp.headers.get("location")
            else None
        )
        return resp, None, LiveCaseResult(
            case_id=case_id,
            method=method,
            path=path,
            actual_http=resp.status_code,
            outcome="blocked",
            elapsed_ms=resp.elapsed_ms,
            data_mode=resp.headers.get("x-airguard-data-mode"),
            is_synthetic=None,
            source_id=None,
            freshness_or_lag=None,
            trace_id=resp.headers.get("x-airguard-trace-id"),
            cache_control=resp.headers.get("cache-control"),
            excerpt={"redirect_target": safe_redirect} if safe_redirect else {},
            diagnostics=[blocked_reason],
        )

    try:
        parsed = json.loads(resp.body_text)
    except json.JSONDecodeError as exc:
        return resp, None, LiveCaseResult(
            case_id=case_id,
            method=method,
            path=path,
            actual_http=resp.status_code,
            outcome="failed",
            elapsed_ms=resp.elapsed_ms,
            data_mode=resp.headers.get("x-airguard-data-mode"),
            is_synthetic=None,
            source_id=None,
            freshness_or_lag=None,
            trace_id=resp.headers.get("x-airguard-trace-id"),
            cache_control=resp.headers.get("cache-control"),
            excerpt={},
            diagnostics=[f"回應非合法 JSON：{exc.msg}"],
        )

    if not isinstance(parsed, Mapping):
        return resp, None, LiveCaseResult(
            case_id=case_id,
            method=method,
            path=path,
            actual_http=resp.status_code,
            outcome="failed",
            elapsed_ms=resp.elapsed_ms,
            data_mode=resp.headers.get("x-airguard-data-mode"),
            is_synthetic=None,
            source_id=None,
            freshness_or_lag=None,
            trace_id=resp.headers.get("x-airguard-trace-id"),
            cache_control=resp.headers.get("cache-control"),
            excerpt={},
            diagnostics=["JSON 根節點非物件"],
        )

    return resp, parsed, None


def run_w6b_live_moenv_smoke(
    *,
    base_url: str = DEFAULT_BASE_URL,
    allow_custom_host: bool = False,
    profile: str = DEFAULT_W6B_PROFILE,
    station_id: str = DEFAULT_STATION_ID,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    requester: Callable[[str, str, Mapping[str, Any] | None, float], HttpResponseData] | None = None,
    commit_sha: str | None = None,
    deployment_id: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """執行 W6b Production Live MOENV 同源驗收（支援 w6b_no_model 歷史 6 案例與 moenv_only 4 案例分流）。"""
    if profile not in ALLOWED_W6B_PROFILES:
        raise ValueError(f"不支援的 profile：{profile!r}（僅允許 {ALLOWED_W6B_PROFILES}）")
    include_no_model_guards = profile == "w6b_no_model"
    normalized_url = validate_base_url(base_url, allow_custom_host=allow_custom_host)
    sid = validate_station_id(station_id)
    eff_timeout = validate_timeout(timeout_sec)
    executed_dt = (now_utc or datetime.now(UTC)).astimezone(UTC)
    active_requester = requester if requester is not None else default_http_requester

    stations_qs = urllib.parse.urlencode({"county": "臺中市", "mode": "live"})
    remaining_specs = [
        ("LIVE_STATIONS_TAICHUNG", "GET", f"/api/v1/stations?{stations_qs}"),
        ("LIVE_AQI_STATION", "GET", f"/api/v1/aqi?station_id={sid}&population_group=general&mode=live"),
        ("LIVE_HISTORY_STATION", "GET", f"/api/v1/history?station_id={sid}&hours=24&mode=live"),
    ]
    if include_no_model_guards:
        remaining_specs.extend(
            [
                ("LIVE_FORECAST_GUARD", "POST", "/api/v1/forecast"),
                ("LIVE_ACTIVITY_NO_FAKE_FUTURE_GUARD", "POST", "/api/v1/activity/estimate"),
            ]
        )

    cases: list[LiveCaseResult] = []
    moenv_key_configured = False
    official_sources_verified: dict[str, dict[str, Any]] = {
        "AQX_P_07": {
            "dataset_name": "官方測站基本資料",
            "case_id": "LIVE_STATIONS_TAICHUNG",
            "verified": False,
            "outcome": "not_run",
            "reason": "not_run",
        },
        "AQX_P_432": {
            "dataset_name": "官方即時空氣品質指標 AQI",
            "case_id": "LIVE_AQI_STATION",
            "verified": False,
            "outcome": "not_run",
            "reason": "not_run",
        },
        "AQX_P_13": {
            "dataset_name": "官方逐時 PM2.5 歷史資料（日更）",
            "case_id": "LIVE_HISTORY_STATION",
            "verified": False,
            "outcome": "not_run",
            "reason": "not_run",
        },
    }

    # 1. GET /api/v1/health?mode=live
    health_path = "/api/v1/health?mode=live"
    resp, body, early = _fetch_and_parse(
        case_id="LIVE_HEALTH",
        method="GET",
        path=health_path,
        payload=None,
        base_url=normalized_url,
        timeout_sec=eff_timeout,
        requester=active_requester,
    )
    if early is not None:
        cases.append(early)
        skip_reason = "前導 LIVE_HEALTH 受阻或失敗，未發起後續 Live 上游請求。"
        for cid, mth, pth in remaining_specs:
            cases.append(_skipped_case(cid, mth, pth, skip_reason))
    else:
        assert body is not None
        diag: list[str] = []
        mode, is_syn, trace_id, cache_ctrl = _check_live_envelope(resp, body, diag)
        if resp.status_code != 200:
            diag.append(f"HTTP 預期 200，實測 {resp.status_code}")
        readiness = body.get("readiness") if isinstance(body.get("readiness"), Mapping) else {}
        moenv_ready = readiness.get("moenv_ready")
        model_ready = readiness.get("model_bundle_ready")
        planner_mode = readiness.get("planner_mode")

        if planner_mode != "rule_only":
            diag.append(f"W6b 未啟用外部 LLM，planner_mode 預期 rule_only，實測 {planner_mode!r}")
        if include_no_model_guards and model_ready is not False:
            diag.append(f"W6b(w6b_no_model) 未部署真實 W3 模型封包，model_bundle_ready 預期 false，實測 {model_ready!r}")

        excerpt = {
            "status": body.get("status"),
            "moenv_ready": moenv_ready,
            "model_bundle_ready": model_ready,
            "planner_mode": planner_mode,
            "note": "moenv_ready=true 僅代表後端已設定 MOENV_API_KEY，不等同官方上游 API 已驗證成功",
        }

        if diag:
            outcome = "failed"
        elif moenv_ready is not True:
            outcome = "blocked"
            diag.append("moenv_api_key_not_configured：後端尚未設定 MOENV_API_KEY（不得將無金鑰視為 Live pass）")
        else:
            moenv_key_configured = True
            outcome = "passed"

        cases.append(
            LiveCaseResult(
                case_id="LIVE_HEALTH",
                method="GET",
                path=health_path,
                actual_http=resp.status_code,
                outcome=outcome,
                elapsed_ms=resp.elapsed_ms,
                data_mode=mode,
                is_synthetic=is_syn,
                source_id="airguard_health",
                freshness_or_lag="key_present_only" if moenv_key_configured else "key_missing",
                trace_id=trace_id,
                cache_control=cache_ctrl,
                excerpt=excerpt,
                diagnostics=diag,
            )
        )

        if outcome != "passed":
            skip_reason = (
                "skipped_moenv_api_key_not_configured（後端尚未設定 MOENV_API_KEY）"
                if outcome == "blocked"
                else "前導 LIVE_HEALTH 失敗，略過後續請求"
            )
            for cid, mth, pth in remaining_specs:
                cases.append(_skipped_case(cid, mth, pth, skip_reason))
        else:
            # 2. GET /api/v1/stations?county=臺中市&mode=live (AQX_P_07)
            st_path = remaining_specs[0][2]
            r_st, b_st, e_st = _fetch_and_parse(
                case_id="LIVE_STATIONS_TAICHUNG",
                method="GET",
                path=st_path,
                payload=None,
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
            )
            if e_st is not None:
                cases.append(e_st)
                official_sources_verified["AQX_P_07"].update(
                    {
                        "verified": False,
                        "outcome": e_st.outcome,
                        "reason": e_st.diagnostics[0] if e_st.diagnostics else e_st.outcome,
                    }
                )
            else:
                assert b_st is not None
                d_st: list[str] = []
                mode, is_syn, trace_id, cache_ctrl = _check_live_envelope(r_st, b_st, d_st)
                sources = b_st.get("sources") if isinstance(b_st.get("sources"), list) else []
                src_ids = [str(s.get("source_id")) for s in sources if isinstance(s, Mapping) and s.get("source_id")]
                has_p07_source = "AQX_P_07" in src_ids
                if not has_p07_source:
                    d_st.append(f"sources 缺少 AQX_P_07（實測：{src_ids}）")
                stations = b_st.get("stations") if isinstance(b_st.get("stations"), list) else []
                with_coords = 0
                missing_coords = 0
                station_ids: list[str] = []
                for s in stations:
                    if not isinstance(s, Mapping):
                        d_st.append("stations 包含非物件項目")
                        continue
                    s_id = str(s.get("station_id") or "").strip()
                    s_name = str(s.get("station_name") or "").strip()
                    if not s_id or not s_name:
                        d_st.append("測站紀錄缺少 station_id 或 station_name")
                    else:
                        station_ids.append(s_id)
                    if s.get("coordinate_status") == "ok" and s.get("map_coordinates") is not None:
                        with_coords += 1
                    else:
                        missing_coords += 1
                        if s.get("coordinate_status") != "ok" and s.get("map_coordinates") is not None:
                            d_st.append(f"測站 {s_id} 缺座標卻捏造 map_coordinates")

                st_status = b_st.get("status")
                if d_st:
                    st_outcome = "failed"
                    official_sources_verified["AQX_P_07"].update(
                        {"verified": False, "outcome": "failed", "reason": "contract_violation"}
                    )
                elif r_st.status_code == 200 and st_status == "ok" and len(stations) >= 1:
                    st_outcome = "passed"
                    official_sources_verified["AQX_P_07"].update(
                        {"verified": True, "outcome": "passed", "reason": "verified_live_stations"}
                    )
                elif r_st.status_code == 503 and st_status == "unavailable":
                    st_outcome = "degraded"
                    d_st.append("上游 AQX_P_07 暫時不可用（HTTP 503 安全降級，非合成冒充）")
                    official_sources_verified["AQX_P_07"].update(
                        {"verified": False, "outcome": "degraded", "reason": "upstream_503_unavailable"}
                    )
                else:
                    st_outcome = "failed"
                    d_st.append(f"非預期測站回應：HTTP {r_st.status_code} / status={st_status!r} / count={len(stations)}")
                    official_sources_verified["AQX_P_07"].update(
                        {"verified": False, "outcome": "failed", "reason": "unexpected_stations_response"}
                    )

                verified_st_source = "AQX_P_07" if has_p07_source else (src_ids[0] if src_ids else None)
                cases.append(
                    LiveCaseResult(
                        case_id="LIVE_STATIONS_TAICHUNG",
                        method="GET",
                        path=st_path,
                        actual_http=r_st.status_code,
                        outcome=st_outcome,
                        elapsed_ms=r_st.elapsed_ms,
                        data_mode=mode,
                        is_synthetic=is_syn,
                        source_id=verified_st_source,
                        freshness_or_lag=f"stations={len(stations)}, coords_ok={with_coords}, missing_coords={missing_coords}",
                        trace_id=trace_id,
                        cache_control=cache_ctrl,
                        excerpt={
                            "status": st_status,
                            "station_count": len(stations),
                            "station_ids": station_ids,
                            "coords_ok": with_coords,
                            "coords_missing": missing_coords,
                        },
                        diagnostics=d_st,
                    )
                )

            # 3. GET /api/v1/aqi?station_id=<sid>&population_group=general&mode=live (AQX_P_432)
            aqi_path = remaining_specs[1][2]
            r_aqi, b_aqi, e_aqi = _fetch_and_parse(
                case_id="LIVE_AQI_STATION",
                method="GET",
                path=aqi_path,
                payload=None,
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
            )
            if e_aqi is not None:
                cases.append(e_aqi)
                official_sources_verified["AQX_P_432"].update(
                    {
                        "verified": False,
                        "outcome": e_aqi.outcome,
                        "reason": e_aqi.diagnostics[0] if e_aqi.diagnostics else e_aqi.outcome,
                    }
                )
            else:
                assert b_aqi is not None
                d_aqi: list[str] = []
                mode, is_syn, trace_id, cache_ctrl = _check_live_envelope(r_aqi, b_aqi, d_aqi)
                sources = b_aqi.get("sources") if isinstance(b_aqi.get("sources"), list) else []
                src_ids = [str(s.get("source_id")) for s in sources if isinstance(s, Mapping) and s.get("source_id")]
                has_p432_source = "AQX_P_432" in src_ids
                if not has_p432_source:
                    d_aqi.append(f"sources 缺少 AQX_P_432（實測：{src_ids}）")
                aqi_obj = b_aqi.get("official_aqi") if isinstance(b_aqi.get("official_aqi"), Mapping) else None
                guid_obj = b_aqi.get("official_guidance") if isinstance(b_aqi.get("official_guidance"), Mapping) else None
                aqi_status = b_aqi.get("status")
                freshness = aqi_obj.get("freshness_status") if aqi_obj else None

                if aqi_obj is not None:
                    if aqi_obj.get("source_id") != "AQX_P_432":
                        d_aqi.append(f"official_aqi.source_id 預期 AQX_P_432，實測 {aqi_obj.get('source_id')!r}")
                    if str(aqi_obj.get("station_id") or "").strip() != sid:
                        d_aqi.append(f"official_aqi.station_id 預期 {sid!r}，實測 {aqi_obj.get('station_id')!r}")
                    if _parse_iso_utc(aqi_obj.get("retrieved_at_utc")) is None:
                        d_aqi.append("official_aqi 缺少有效含時區 retrieved_at_utc")
                if guid_obj is not None:
                    if guid_obj.get("rule_version") != "moenv-aqi-rules-2025.1":
                        d_aqi.append(f"rule_version 預期 moenv-aqi-rules-2025.1，實測 {guid_obj.get('rule_version')!r}")
                    if guid_obj.get("is_medical_diagnosis") is not False:
                        d_aqi.append("is_medical_diagnosis 必須為 false")

                if r_aqi.status_code == 200 and aqi_status == "ok":
                    if aqi_obj is None:
                        d_aqi.append("status=ok 但缺少 official_aqi 物件")
                    elif _parse_iso_utc(aqi_obj.get("published_at_utc")) is None:
                        d_aqi.append("status=ok 但缺少有效含時區 published_at_utc")

                if d_aqi:
                    aqi_outcome = "failed"
                    official_sources_verified["AQX_P_432"].update(
                        {"verified": False, "outcome": "failed", "reason": "contract_violation"}
                    )
                elif r_aqi.status_code == 200 and aqi_status == "ok" and freshness in {"current", "fresh"}:
                    aqi_outcome = "passed"
                    official_sources_verified["AQX_P_432"].update(
                        {"verified": True, "outcome": "passed", "reason": "verified_live_aqi_fresh"}
                    )
                elif (r_aqi.status_code == 200 and aqi_status == "partial") or (
                    r_aqi.status_code == 503 and aqi_status == "unavailable"
                ):
                    aqi_outcome = "degraded"
                    d_aqi.append(
                        f"官方 AQX_P_432 資料過期、缺值或上游暫時不可用（HTTP {r_aqi.status_code}, status={aqi_status!r}, freshness={freshness!r}；誠實標記 degraded 而非 pass）"
                    )
                    official_sources_verified["AQX_P_432"].update(
                        {
                            "verified": False,
                            "outcome": "degraded",
                            "reason": "upstream_503_unavailable" if r_aqi.status_code == 503 else f"stale_or_partial_{freshness or 'unknown'}",
                        }
                    )
                else:
                    aqi_outcome = "failed"
                    d_aqi.append(f"非預期 AQI 回應：HTTP {r_aqi.status_code} / status={aqi_status!r}")
                    official_sources_verified["AQX_P_432"].update(
                        {"verified": False, "outcome": "failed", "reason": "unexpected_aqi_response"}
                    )

                verified_aqi_source = "AQX_P_432" if has_p432_source else (src_ids[0] if src_ids else None)
                cases.append(
                    LiveCaseResult(
                        case_id="LIVE_AQI_STATION",
                        method="GET",
                        path=aqi_path,
                        actual_http=r_aqi.status_code,
                        outcome=aqi_outcome,
                        elapsed_ms=r_aqi.elapsed_ms,
                        data_mode=mode,
                        is_synthetic=is_syn,
                        source_id=verified_aqi_source,
                        freshness_or_lag=str(freshness or "unavailable"),
                        trace_id=trace_id,
                        cache_control=cache_ctrl,
                        excerpt={
                            "status": aqi_status,
                            "official_aqi": aqi_obj.get("official_aqi") if aqi_obj else None,
                            "observed_pm25_ug_m3": aqi_obj.get("observed_pm25_ug_m3") if aqi_obj else None,
                            "pm25_moving_avg_ug_m3": aqi_obj.get("pm25_moving_avg_ug_m3") if aqi_obj else None,
                            "published_at_utc": aqi_obj.get("published_at_utc") if aqi_obj else None,
                            "freshness_status": freshness,
                        },
                        diagnostics=d_aqi,
                    )
                )

            # 4. GET /api/v1/history?station_id=<sid>&hours=24&mode=live (AQX_P_13 日更新)
            hist_path = remaining_specs[2][2]
            r_hist, b_hist, e_hist = _fetch_and_parse(
                case_id="LIVE_HISTORY_STATION",
                method="GET",
                path=hist_path,
                payload=None,
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
            )
            if e_hist is not None:
                cases.append(e_hist)
                official_sources_verified["AQX_P_13"].update(
                    {
                        "verified": False,
                        "outcome": e_hist.outcome,
                        "reason": e_hist.diagnostics[0] if e_hist.diagnostics else e_hist.outcome,
                    }
                )
            else:
                assert b_hist is not None
                d_hist: list[str] = []
                mode, is_syn, trace_id, cache_ctrl = _check_live_envelope(r_hist, b_hist, d_hist)

                # 4a. 來源 provenance 與測站契約檢查
                hist_sources = b_hist.get("sources") if isinstance(b_hist.get("sources"), list) else []
                hist_src_ids = [
                    str(s.get("source_id"))
                    for s in hist_sources
                    if isinstance(s, Mapping) and s.get("source_id")
                ]
                p13_entries = [
                    s for s in hist_sources if isinstance(s, Mapping) and str(s.get("source_id")) == "AQX_P_13"
                ]
                has_p13_source = len(p13_entries) >= 1
                if not has_p13_source:
                    d_hist.append(f"sources 缺少 AQX_P_13（實測：{hist_src_ids}）")
                elif all(_parse_iso_utc(s.get("retrieved_at_utc")) is None for s in p13_entries):
                    d_hist.append("sources 中 AQX_P_13 缺少有效含時區 retrieved_at_utc")

                resp_station_id = str(b_hist.get("station_id") or "").strip()
                if resp_station_id != sid:
                    d_hist.append(f"history 回應 station_id 預期 {sid!r}，實測 {b_hist.get('station_id')!r}")

                if b_hist.get("averaging_window") != "hourly":
                    d_hist.append(f"averaging_window 預期 hourly，實測 {b_hist.get('averaging_window')!r}")
                if b_hist.get("unit") != "μg/m³":
                    d_hist.append(f"unit 預期 μg/m³，實測 {b_hist.get('unit')!r}")

                # 4b. observations 逐筆時間戳、測站、數值與品質旗標驗證
                raw_obs = b_hist.get("observations")
                if not isinstance(raw_obs, list):
                    d_hist.append("observations 必須為陣列")
                    obs: list[Any] = []
                else:
                    obs = raw_obs

                actual_ok = 0
                actual_missing = 0
                actual_invalid = 0
                earliest_dt: datetime | None = None
                latest_dt: datetime | None = None
                latest_ok_dt: datetime | None = None

                obs_rows_valid = isinstance(raw_obs, list)
                for idx, row in enumerate(obs):
                    if not isinstance(row, Mapping):
                        d_hist.append(f"observations[{idx}] 非物件")
                        obs_rows_valid = False
                        continue
                    if "station_id" in row and str(row.get("station_id") or "").strip() != sid:
                        d_hist.append(
                            f"observations[{idx}].station_id 預期 {sid!r}，實測 {row.get('station_id')!r}"
                        )
                        obs_rows_valid = False
                        break
                    if "source_id" in row and str(row.get("source_id") or "").strip() != "AQX_P_13":
                        d_hist.append(
                            f"observations[{idx}].source_id 預期 'AQX_P_13'，實測 {row.get('source_id')!r}"
                        )
                        obs_rows_valid = False
                        break
                    dt = _parse_iso_utc(row.get("observed_at_utc"))
                    if dt is None:
                        d_hist.append(f"observations[{idx}] 缺少有效含時區 observed_at_utc")
                        obs_rows_valid = False
                        break
                    if earliest_dt is None or dt < earliest_dt:
                        earliest_dt = dt
                    if latest_dt is None or dt > latest_dt:
                        latest_dt = dt

                    qflag = row.get("quality_flag")
                    val = row.get("value_ug_m3")
                    if qflag == "ok":
                        if (
                            isinstance(val, bool)
                            or not isinstance(val, (int, float))
                            or not math.isfinite(float(val))
                            or float(val) < 0.0
                        ):
                            d_hist.append(
                                f"observations[{idx}] quality_flag=ok 但 value_ug_m3 非合法非負數值（{val!r}）"
                            )
                            obs_rows_valid = False
                            break
                        actual_ok += 1
                        if latest_ok_dt is None or dt > latest_ok_dt:
                            latest_ok_dt = dt
                    elif qflag == "missing":
                        if val is not None:
                            d_hist.append("缺值觀測紀錄未維持 value_ug_m3=null（不得補 0）")
                            obs_rows_valid = False
                            break
                        actual_missing += 1
                    elif qflag == "invalid":
                        if val is not None:
                            d_hist.append(f"observations[{idx}] quality_flag=invalid 時 value_ug_m3 必須為 null（實測 {val!r}）")
                            obs_rows_valid = False
                            break
                        actual_invalid += 1
                    else:
                        d_hist.append(f"observations[{idx}] 含不合法 quality_flag：{qflag!r}")
                        obs_rows_valid = False
                        break

                # 4c. quality 統計一致性檢查
                raw_qual = b_hist.get("quality")
                if not isinstance(raw_qual, Mapping):
                    d_hist.append("history 回應缺少 quality 統計物件")
                    qual: Mapping[str, Any] = {}
                else:
                    qual = raw_qual
                    q_slots = qual.get("slots")
                    q_ok = qual.get("ok")
                    q_missing = qual.get("missing")
                    q_invalid = qual.get("invalid")
                    quality_types_ok = True
                    for field_name, field_val in (
                        ("slots", q_slots),
                        ("ok", q_ok),
                        ("missing", q_missing),
                        ("invalid", q_invalid),
                    ):
                        if isinstance(field_val, bool) or not isinstance(field_val, int) or field_val < 0:
                            d_hist.append(f"quality.{field_name} 必須為非負整數（實測 {field_val!r}）")
                            quality_types_ok = False
                    if quality_types_ok and obs_rows_valid:
                        if q_slots != len(obs):
                            d_hist.append(f"quality.slots={q_slots} 與 observations 筆數 {len(obs)} 不一致")
                        if q_ok != actual_ok:
                            d_hist.append(f"quality.ok={q_ok} 與實測有效觀測數 {actual_ok} 不一致")
                        if q_missing != actual_missing:
                            d_hist.append(f"quality.missing={q_missing} 與實測缺值數 {actual_missing} 不一致")
                        if q_invalid != actual_invalid:
                            d_hist.append(f"quality.invalid={q_invalid} 與實測無效數 {actual_invalid} 不一致")
                        if "valid_ratio" in qual:
                            vr = qual.get("valid_ratio")
                            if len(obs) == 0:
                                if vr is not None:
                                    d_hist.append(f"observations 為空時 quality.valid_ratio 必須為 null（實測 {vr!r}）")
                            else:
                                expected_ratio = actual_ok / len(obs)
                                if (
                                    isinstance(vr, bool)
                                    or not isinstance(vr, (int, float))
                                    or not math.isfinite(float(vr))
                                    or abs(float(vr) - expected_ratio) > 1e-3
                                ):
                                    d_hist.append(
                                        f"quality.valid_ratio={vr!r} 與實測比例 {round(expected_ratio, 4)} 不一致"
                                    )

                # 4d. accessible_range 一致性檢查（允許上游涵蓋範圍寬於單次 24h 回傳，但必須包覆全部回傳觀測）
                acc_range = b_hist.get("accessible_range")
                if r_hist.status_code == 200 and len(obs) > 0:
                    if not isinstance(acc_range, Mapping):
                        d_hist.append("HTTP 200 有觀測紀錄時缺少 accessible_range 物件")
                    else:
                        acc_min = _parse_iso_utc(acc_range.get("min_observed_at_utc"))
                        acc_max = _parse_iso_utc(acc_range.get("max_observed_at_utc"))
                        if acc_min is None or acc_max is None:
                            d_hist.append("accessible_range 缺少有效含時區 min_observed_at_utc 或 max_observed_at_utc")
                        elif acc_min > acc_max:
                            d_hist.append("accessible_range.min_observed_at_utc 不可晚於 max_observed_at_utc")
                        elif earliest_dt is not None and latest_dt is not None:
                            if acc_min > earliest_dt or acc_max < latest_dt:
                                d_hist.append(
                                    f"accessible_range ({acc_min.isoformat()} ~ {acc_max.isoformat()}) "
                                    f"未包覆回傳觀測時間 ({earliest_dt.isoformat()} ~ {latest_dt.isoformat()})"
                                )
                elif acc_range is not None:
                    if not isinstance(acc_range, Mapping):
                        d_hist.append("accessible_range 必須為物件或 null")
                    else:
                        acc_min = _parse_iso_utc(acc_range.get("min_observed_at_utc"))
                        acc_max = _parse_iso_utc(acc_range.get("max_observed_at_utc"))
                        if acc_min is None or acc_max is None or acc_min > acc_max:
                            d_hist.append("accessible_range 時間界線格式無效或 min > max")

                lag_hours = (
                    round((executed_dt - latest_dt).total_seconds() / 3600.0, 2)
                    if latest_dt is not None
                    else None
                )
                hist_status = b_hist.get("status")

                if d_hist:
                    hist_outcome = "failed"
                    official_sources_verified["AQX_P_13"].update(
                        {"verified": False, "outcome": "failed", "reason": "contract_violation"}
                    )
                elif r_hist.status_code == 200 and hist_status == "ok":
                    if actual_ok >= 1 and actual_missing == 0 and actual_invalid == 0 and latest_ok_dt is not None:
                        hist_outcome = "passed"
                        official_sources_verified["AQX_P_13"].update(
                            {"verified": True, "outcome": "passed", "reason": "verified_live_history_ok"}
                        )
                    else:
                        hist_outcome = "failed"
                        d_hist.append(
                            f"status=ok 但未包含有效逐時觀測或夾帶缺值／無效值（ok={actual_ok}, missing={actual_missing}, invalid={actual_invalid}）"
                        )
                        official_sources_verified["AQX_P_13"].update(
                            {"verified": False, "outcome": "failed", "reason": "status_ok_without_valid_observations"}
                        )
                elif r_hist.status_code == 200 and hist_status == "partial":
                    if actual_ok >= 1 and latest_ok_dt is not None:
                        hist_outcome = "degraded"
                        d_hist.append(
                            f"AQX_P_13 逐時歷史含 {actual_missing} 筆官方缺值與 {actual_invalid} 筆無效值"
                            f"（保留 null 不補 0；最新觀測延遲 {lag_hours}h，屬每日批次更新特性）"
                        )
                        official_sources_verified["AQX_P_13"].update(
                            {
                                "verified": True,
                                "outcome": "degraded",
                                "reason": "verified_live_history_partial_with_official_gaps",
                            }
                        )
                    else:
                        hist_outcome = "failed"
                        d_hist.append("status=partial 但未包含任何具合法時間戳之有效觀測值")
                        official_sources_verified["AQX_P_13"].update(
                            {"verified": False, "outcome": "failed", "reason": "status_partial_without_valid_observations"}
                        )
                elif r_hist.status_code == 503 and hist_status == "unavailable":
                    hist_outcome = "degraded"
                    d_hist.append(f"AQX_P_13 上游暫時不可用或範圍不支援（HTTP 503, reason={b_hist.get('reason')!r}）")
                    official_sources_verified["AQX_P_13"].update(
                        {"verified": False, "outcome": "degraded", "reason": "upstream_503_unavailable"}
                    )
                else:
                    hist_outcome = "failed"
                    d_hist.append(f"非預期歷史回應：HTTP {r_hist.status_code} / status={hist_status!r}")
                    official_sources_verified["AQX_P_13"].update(
                        {"verified": False, "outcome": "failed", "reason": "unexpected_history_response"}
                    )

                verified_hist_source = "AQX_P_13" if has_p13_source else (hist_src_ids[0] if hist_src_ids else None)
                cases.append(
                    LiveCaseResult(
                        case_id="LIVE_HISTORY_STATION",
                        method="GET",
                        path=hist_path,
                        actual_http=r_hist.status_code,
                        outcome=hist_outcome,
                        elapsed_ms=r_hist.elapsed_ms,
                        data_mode=mode,
                        is_synthetic=is_syn,
                        source_id=verified_hist_source,
                        freshness_or_lag=f"daily_batch_lag_h={lag_hours}" if lag_hours is not None else "no_observations",
                        trace_id=trace_id,
                        cache_control=cache_ctrl,
                        excerpt={
                            "status": hist_status,
                            "reason": b_hist.get("reason"),
                            "station_id": resp_station_id or None,
                            "slots": qual.get("slots"),
                            "ok": actual_ok,
                            "missing": actual_missing,
                            "invalid": actual_invalid,
                            "latest_observed_at_utc": latest_dt.isoformat() if latest_dt else None,
                            "lag_hours_from_run": lag_hours,
                            "accessible_range": acc_range,
                        },
                        diagnostics=d_hist,
                    )
                )

            if include_no_model_guards:
                # 5. POST /api/v1/forecast (mode=live → W6b 無模型封包必回 503，絕不混用合成預測)
                fc_path = remaining_specs[3][2]
                r_fc, b_fc, e_fc = _fetch_and_parse(
                    case_id="LIVE_FORECAST_GUARD",
                    method="POST",
                    path=fc_path,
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
                    mode, is_syn, trace_id, cache_ctrl = _check_live_envelope(r_fc, b_fc, d_fc)
                    if r_fc.status_code != 503:
                        d_fc.append(f"W6b 無模型封包時 /forecast(live) 必回 503，實測 {r_fc.status_code}")
                    if b_fc.get("status") != "unavailable":
                        d_fc.append(f"status 預期 unavailable，實測 {b_fc.get('status')!r}")
                    if b_fc.get("forecasts") != []:
                        d_fc.append("無驗證模型時 forecasts 必須為空陣列（絕不混用合成預測）")
                    cases.append(
                        LiveCaseResult(
                            case_id="LIVE_FORECAST_GUARD",
                            method="POST",
                            path=fc_path,
                            actual_http=r_fc.status_code,
                            outcome="passed" if not d_fc else "failed",
                            elapsed_ms=r_fc.elapsed_ms,
                            data_mode=mode,
                            is_synthetic=is_syn,
                            source_id="w3_forecast_guard",
                            freshness_or_lag="no_live_model_bundle_safe_503",
                            trace_id=trace_id,
                            cache_control=cache_ctrl,
                            excerpt={
                                "status": b_fc.get("status"),
                                "reason": b_fc.get("reason"),
                                "forecasts_count": len(b_fc.get("forecasts") or []),
                            },
                            diagnostics=d_fc,
                        )
                    )

                # 6. POST /api/v1/activity/estimate (mode=live → 必回 503、0% 覆蓋、絕不拿當下 AQI/歷史代未來)
                act_path = remaining_specs[4][2]
                r_act, b_act, e_act = _fetch_and_parse(
                    case_id="LIVE_ACTIVITY_NO_FAKE_FUTURE_GUARD",
                    method="POST",
                    path=act_path,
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
                if e_act is not None:
                    cases.append(e_act)
                else:
                    assert b_act is not None
                    d_act: list[str] = []
                    mode, is_syn, trace_id, cache_ctrl = _check_live_envelope(r_act, b_act, d_act)
                    if r_act.status_code != 503:
                        d_act.append(f"W6b 無模型封包時 /activity/estimate(live) 必回 503，實測 {r_act.status_code}")
                    if b_act.get("status") != "unavailable":
                        d_act.append(f"status 預期 unavailable，實測 {b_act.get('status')!r}")
                    exp = b_act.get("exposure_estimate") if isinstance(b_act.get("exposure_estimate"), Mapping) else {}
                    if exp.get("coverage_ratio") != 0.0:
                        d_act.append(f"coverage_ratio 必須為 0.0（實測 {exp.get('coverage_ratio')!r}）")
                    if exp.get("verified_future_coverage_ratio") not in {0.0, None}:
                        d_act.append(f"verified_future_coverage_ratio 必須為 0.0（實測 {exp.get('verified_future_coverage_ratio')!r}）")
                    if exp.get("exposure_index_ug_h_m3") is not None:
                        d_act.append("無驗證未來預測時 exposure_index_ug_h_m3 必須為 null（禁止以當下或歷史數值冒充未來）")
                    cases.append(
                        LiveCaseResult(
                            case_id="LIVE_ACTIVITY_NO_FAKE_FUTURE_GUARD",
                            method="POST",
                            path=act_path,
                            actual_http=r_act.status_code,
                            outcome="passed" if not d_act else "failed",
                            elapsed_ms=r_act.elapsed_ms,
                            data_mode=mode,
                            is_synthetic=is_syn,
                            source_id="activity_no_fake_future_guard",
                            freshness_or_lag="future_coverage_0pct_safe_503",
                            trace_id=trace_id,
                            cache_control=cache_ctrl,
                            excerpt={
                                "status": b_act.get("status"),
                                "reason": b_act.get("reason"),
                                "coverage_ratio": exp.get("coverage_ratio"),
                                "verified_future_coverage_ratio": exp.get("verified_future_coverage_ratio"),
                                "exposure_index_ug_h_m3": exp.get("exposure_index_ug_h_m3"),
                            },
                            diagnostics=d_act,
                        )
                    )

    passed_n = sum(1 for c in cases if c.outcome == "passed")
    degraded_n = sum(1 for c in cases if c.outcome == "degraded")
    failed_n = sum(1 for c in cases if c.outcome == "failed")
    blocked_n = sum(1 for c in cases if c.outcome == "blocked")
    not_run_n = sum(1 for c in cases if c.outcome == "not_run")

    # 安全性與契約錯誤（failed）優先於阻擋（blocked），避免同時出現時遮蔽嚴重失敗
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

    all_official_sources_verified = all(
        bool(official_sources_verified[ds]["verified"]) for ds in REQUIRED_OFFICIAL_SOURCES
    )
    live_upstream_data_verified = (
        moenv_key_configured
        and all_official_sources_verified
        and failed_n == 0
        and blocked_n == 0
    )

    return {
        "schema_version": "w6b.live_moenv_smoke.v1",
        "profile": profile,
        "executed_at_utc": executed_dt.isoformat(),
        "executed_at_tst": executed_dt.astimezone(TST).isoformat(),
        "base_url": normalized_url,
        "station_id": sid,
        "commit_sha": commit_sha or None,
        "deployment_id": deployment_id or None,
        "data_mode_tested": (
            "live (MOENV AQX_P_07/432/13 + no-model W3 forecast/activity guard)"
            if include_no_model_guards
            else "live (MOENV AQX_P_07/432/13 only; W3 ML verified via w6c_live_ml_smoke)"
        ),
        "moenv_key_configured": moenv_key_configured,
        "official_sources_verified": official_sources_verified,
        "live_upstream_data_verified": live_upstream_data_verified,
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
    sources_map = report.get("official_sources_verified") or {}
    lines = [
        "# W6b Production Live MOENV Smoke Report",
        "",
        f"- **Executed (UTC)**: `{report['executed_at_utc']}`",
        f"- **Executed (Asia/Taipei)**: `{report['executed_at_tst']}`",
        f"- **Base URL**: `{report['base_url']}`",
        f"- **Target Station ID**: `{report['station_id']}`",
        f"- **Commit SHA**: `{report.get('commit_sha') or 'unspecified'}`",
        f"- **Deployment ID**: `{report.get('deployment_id') or 'unspecified'}`",
        f"- **MOENV Key Configured (`moenv_ready`)**: `{report['moenv_key_configured']}`（僅表示後端已設定金鑰，不等同官方資料已驗證成功）",
        f"- **Live Upstream Data Verified (All 3 Official Sources)**: `{report['live_upstream_data_verified']}`（僅在 `AQX_P_07`、`AQX_P_432`、`AQX_P_13` 三者皆具實質驗證證據且零 `failed`/`blocked` 時為 `true`）",
        f"- **Overall Outcome**: **`{report['overall_outcome']}`**（{s['passed']} passed, {s['degraded']} degraded, {s['failed']} failed, {s['blocked']} blocked, {s['not_run']} not_run / {s['total']} total）",
    ]
    if s.get("failed", 0) > 0 and s.get("blocked", 0) > 0:
        lines.append(
            "- **Priority Notice**: 本次同時出現 `failed` 與 `blocked`，依安全優先原則以 **`failed`（exit 1）** 呈現，避免契約或安全錯誤遭阻擋狀態遮蔽。"
        )
    if report["overall_outcome"] == "degraded":
        lines.append(
            "- **Degraded Notice**: 整體結果為 **`degraded`（exit 3）**，不可描述為所有 Live 驗收項目全數通過；請逐項核對各官方資料集狀態與缺值／過期細節。"
        )

    lines.extend(
        [
            "",
            "## Official Sources Verification (`AQX_P_07` / `AQX_P_432` / `AQX_P_13`)",
            "",
            "| Official Source | Dataset | Case ID | Verified | Outcome | Reason |",
            "|---|---|---|---|---|---|",
        ]
    )
    for ds in REQUIRED_OFFICIAL_SOURCES:
        entry = sources_map.get(ds) if isinstance(sources_map, Mapping) else None
        if isinstance(entry, Mapping):
            lines.append(
                f"| `{ds}` | {entry.get('dataset_name', '-')} | `{entry.get('case_id', '-')}` | "
                f"`{entry.get('verified', False)}` | **`{entry.get('outcome', 'not_run')}`** | `{entry.get('reason', '-')}` |"
            )

    lines.extend(
        [
            "",
            "## Endpoint Case Results",
            "",
            "| Case ID | Method & Path | HTTP | Outcome | Source | Freshness / Lag | `is_synthetic` | Trace ID | Excerpt / Diagnostics |",
            "|---|---|---:|---|---|---|---|---|---|",
        ]
    )
    for c in report["cases"]:
        http_s = str(c["actual_http"]) if c["actual_http"] is not None else "-"
        detail = "; ".join(c["diagnostics"]) if c["diagnostics"] else json.dumps(c["excerpt"], ensure_ascii=False)
        detail = detail.replace("|", "\\|")
        lines.append(
            f"| `{c['case_id']}` | `{c['method']} {c['path']}` | `{http_s}` | **`{c['outcome']}`** | "
            f"`{c['source_id'] or '-'}` | `{c['freshness_or_lag'] or '-'}` | `{c['is_synthetic']}` | "
            f"`{c['trace_id'] or '-'}` | `{detail}` |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard AI W6b Production Live MOENV 同源驗收腳本（零金鑰輸入）"
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"受控正式前端 HTTPS 網址（預設 {DEFAULT_BASE_URL}）")
    parser.add_argument(
        "--profile",
        choices=ALLOWED_W6B_PROFILES,
        default=DEFAULT_W6B_PROFILE,
        help="驗收模式：w6b_no_model（預設 6 案例，含無模型 503 守衛）或 moenv_only（4 案例，供 W6c2 上線 W3 模型後重驗 MOENV 上游）",
    )
    parser.add_argument("--allow-custom-host", action="store_true", help="允許非預設白名單之公開 HTTPS 網域（仍嚴禁 HTTP／私網／本機）")
    parser.add_argument("--station-id", default=DEFAULT_STATION_ID, help="受測官方測站 ID（預設 32 西屯）")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SEC, help="單次 HTTP 請求逾時秒數（預設 20.0）")
    parser.add_argument("--commit-sha", default=None, help="選填：已確認之部署 Commit SHA")
    parser.add_argument("--deployment-id", default=None, help="選填：已確認之 Vercel Deployment ID")
    parser.add_argument("--json-out", default=None, help="選填：輸出 JSON 報告路徑")
    parser.add_argument("--md-out", default=None, help="選填：輸出 Markdown 摘要路徑")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="標準輸出格式")
    args = parser.parse_args(argv)

    try:
        report = run_w6b_live_moenv_smoke(
            base_url=args.base_url,
            allow_custom_host=args.allow_custom_host,
            profile=args.profile,
            station_id=args.station_id,
            timeout_sec=args.timeout,
            commit_sha=args.commit_sha,
            deployment_id=args.deployment_id,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md_text = render_markdown_report(report)
    if args.md_out:
        md_path = Path(args.md_out)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(md_text, encoding="utf-8")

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
