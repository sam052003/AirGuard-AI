#!/usr/bin/env python3
"""W6a｜AirGuard AI Production Synthetic Demo 雲端 API 煙霧驗收腳本（零金鑰、僅使用 Python 標準庫）。

用途：
- 對正式前端同源網域（預設 https://air-guard-ai-mu.vercel.app）執行低流量、可重跑的 HTTPS GET／POST 契約驗收。
- 涵蓋 4 項 GET（health/stations/aqi/history）＋ Live health 安全降級 ＋ 4 項 POST（forecast 1/3/6h、
  activity 1h 完整覆蓋、activity 2h 50% 不插值覆蓋、Rule-only Agent 查詢）＋ 3 項負向契約（不合法時距 422、
  缺模型 503 0% 覆蓋、Live AQI 503 安全降級）。
- 嚴格不讀取 `.env`、不使用任何 MOENV／LLM API Key、不對本機或私網發起請求。
- 若遇 Vercel Deployment Protection（HTTP 401/403、301/302 導向登入頁或 SSO HTML 阻擋），誠實標記為 `blocked`
  （退出碼 2），絕不偽裝為 `passed`。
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
DEFAULT_PROFILE = "w6a_no_key"
ALLOWED_PROFILES = ("w6a_no_key", "synthetic_only")
DEFAULT_TIMEOUT_SEC = 25.0
MAX_TIMEOUT_SEC = 60.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB 安全上限

UTC = timezone.utc
TST = timezone(timedelta(hours=8))

DISALLOWED_HOSTNAMES = frozenset(
    {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"}
)
SECRET_LEAK_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"MOENV_API_KEY\s*=\s*\S+", re.IGNORECASE),
    re.compile(r"AIRGUARD_LLM_API_KEY\s*=\s*\S+", re.IGNORECASE),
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
TAICHUNG_STATION_IDS = frozenset({"28", "29", "30", "31", "32", "88"})


@dataclass
class HttpResponseData:
    status_code: int
    headers: dict[str, str]
    body_text: str
    elapsed_ms: float
    error: str | None = None


@dataclass
class SmokeCaseResult:
    case_id: str
    method: str
    path: str
    expected_http: int
    actual_http: int | None
    outcome: str  # "passed" | "failed" | "blocked"
    elapsed_ms: float
    data_mode: str | None
    is_synthetic: bool | None
    trace_id: str | None
    cache_control: str | None
    excerpt: dict[str, Any]
    diagnostics: list[str]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁止自動跟隨 301/302/307/308，確保導向 SSO 登入頁時能明確識別為 blocked。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def validate_base_url(raw_url: str) -> str:
    """嚴格驗證公開 HTTPS Base URL：禁止 HTTP、localhost、私網 IP、帳密、query 或 fragment。"""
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
    path = parsed.path.rstrip("/")
    netloc = parsed.netloc
    return f"https://{netloc}{path}"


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


def default_http_requester(
    method: str,
    url: str,
    payload: Mapping[str, Any] | None,
    timeout_sec: float,
) -> HttpResponseData:
    headers = {
        "Accept": "application/json",
        "User-Agent": "AirGuard-AI-W6a-Cloud-Smoke/1.0",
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
        status_code = int(exc.code)
        try:
            exc.close()
        except Exception:
            pass
        return HttpResponseData(
            status_code=status_code,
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


def _contains_secret_leak(text: str) -> bool:
    return any(pat.search(text) for pat in SECRET_LEAK_PATTERNS)


def sanitize_redirect_location(location: str | None) -> str:
    """嚴格脫敏 HTTP Redirect Location：完全剝除帳密（userinfo）、query、token 與 fragment，絕不將敏感參數寫入報告或 Artifact。"""
    if not location or not isinstance(location, str):
        return "redirect_suppressed"
    raw = location.strip()
    if not raw or any(ch in raw for ch in ("\r", "\n")):
        return "redirect_suppressed"
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return "redirect_suppressed"

    # 僅保留不含 params/query/fragment 的乾淨 path（並過濾可能嵌在 path 的密鑰模式）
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


def _detect_deployment_block(resp: HttpResponseData) -> str | None:
    if resp.status_code in {401, 403}:
        return f"HTTP {resp.status_code}（疑似 Vercel Deployment Protection / SSO 權限阻擋）"
    if resp.status_code in {301, 302, 303, 307, 308}:
        safe_loc = sanitize_redirect_location(resp.headers.get("location"))
        return f"HTTP {resp.status_code} 非預期重導向（redirect_target={safe_loc}，已剝除 query/fragment/帳密，疑似登入／保護閘道）"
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


def _check_common_api_headers(
    resp: HttpResponseData,
    body: Mapping[str, Any],
    *,
    expected_mode: str | None,
    diagnostics: list[str],
) -> tuple[str | None, bool | None, str | None, str | None]:
    cache_control = resp.headers.get("cache-control")
    if not cache_control or "no-store" not in cache_control.lower():
        diagnostics.append(f"缺少 Cache-Control: no-store（實測：{cache_control!r}）")

    trace_id = body.get("trace_id") or resp.headers.get("x-airguard-trace-id")
    if not isinstance(trace_id, str) or not trace_id.strip():
        diagnostics.append("缺少非空 trace_id（body.trace_id 與 X-AirGuard-Trace-Id 皆空）")
        trace_id = None

    header_mode = resp.headers.get("x-airguard-data-mode")
    body_mode = body.get("data_mode")
    effective_mode = str(body_mode) if body_mode is not None else (str(header_mode) if header_mode else None)
    if expected_mode is not None:
        if body_mode is not None and str(body_mode) != expected_mode:
            diagnostics.append(f"body.data_mode={body_mode!r} 與預期 {expected_mode!r} 不符")
        if header_mode is not None and str(header_mode) != expected_mode:
            diagnostics.append(f"header X-AirGuard-Data-Mode={header_mode!r} 與預期 {expected_mode!r} 不符")
        if effective_mode != expected_mode:
            diagnostics.append(f"無法確認 data_mode={expected_mode!r}")

    is_synthetic = body.get("is_synthetic")
    if not isinstance(is_synthetic, bool):
        is_synthetic = None

    if _contains_secret_leak(resp.body_text):
        diagnostics.append("回應內容偵測到疑似密鑰或憑證字樣！")

    return effective_mode, is_synthetic, trace_id, cache_control


def _evaluate_case(
    *,
    case_id: str,
    method: str,
    path: str,
    payload: Mapping[str, Any] | None,
    expected_http: int,
    expected_mode: str | None,
    base_url: str,
    timeout_sec: float,
    requester: Callable[[str, str, Mapping[str, Any] | None, float], HttpResponseData],
    validator: Callable[[Mapping[str, Any], HttpResponseData, list[str]], dict[str, Any]],
) -> SmokeCaseResult:
    url = f"{base_url}{path}"
    resp = requester(method, url, payload, timeout_sec)
    diagnostics: list[str] = []

    if resp.error:
        return SmokeCaseResult(
            case_id=case_id,
            method=method,
            path=path,
            expected_http=expected_http,
            actual_http=resp.status_code or None,
            outcome="failed",
            elapsed_ms=resp.elapsed_ms,
            data_mode=None,
            is_synthetic=None,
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
        return SmokeCaseResult(
            case_id=case_id,
            method=method,
            path=path,
            expected_http=expected_http,
            actual_http=resp.status_code,
            outcome="blocked",
            elapsed_ms=resp.elapsed_ms,
            data_mode=resp.headers.get("x-airguard-data-mode"),
            is_synthetic=None,
            trace_id=resp.headers.get("x-airguard-trace-id"),
            cache_control=resp.headers.get("cache-control"),
            excerpt={"redirect_target": safe_redirect} if safe_redirect else {},
            diagnostics=[blocked_reason],
        )

    if resp.status_code != expected_http:
        diagnostics.append(f"HTTP 狀態碼不符：預期 {expected_http}，實測 {resp.status_code}")

    try:
        parsed = json.loads(resp.body_text)
    except json.JSONDecodeError as exc:
        diagnostics.append(f"回應非合法 JSON：{exc.msg}")
        return SmokeCaseResult(
            case_id=case_id,
            method=method,
            path=path,
            expected_http=expected_http,
            actual_http=resp.status_code,
            outcome="failed",
            elapsed_ms=resp.elapsed_ms,
            data_mode=resp.headers.get("x-airguard-data-mode"),
            is_synthetic=None,
            trace_id=resp.headers.get("x-airguard-trace-id"),
            cache_control=resp.headers.get("cache-control"),
            excerpt={},
            diagnostics=diagnostics,
        )

    if not isinstance(parsed, Mapping):
        diagnostics.append("JSON 根節點非物件")
        return SmokeCaseResult(
            case_id=case_id,
            method=method,
            path=path,
            expected_http=expected_http,
            actual_http=resp.status_code,
            outcome="failed",
            elapsed_ms=resp.elapsed_ms,
            data_mode=resp.headers.get("x-airguard-data-mode"),
            is_synthetic=None,
            trace_id=resp.headers.get("x-airguard-trace-id"),
            cache_control=resp.headers.get("cache-control"),
            excerpt={},
            diagnostics=diagnostics,
        )

    data_mode, is_synthetic, trace_id, cache_control = _check_common_api_headers(
        resp, parsed, expected_mode=expected_mode, diagnostics=diagnostics
    )
    excerpt = validator(parsed, resp, diagnostics)

    return SmokeCaseResult(
        case_id=case_id,
        method=method,
        path=path,
        expected_http=expected_http,
        actual_http=resp.status_code,
        outcome="passed" if not diagnostics else "failed",
        elapsed_ms=resp.elapsed_ms,
        data_mode=data_mode,
        is_synthetic=is_synthetic,
        trace_id=trace_id,
        cache_control=cache_control,
        excerpt=excerpt,
        diagnostics=diagnostics,
    )


def run_w6a_cloud_smoke(
    *,
    base_url: str = DEFAULT_BASE_URL,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    profile: str = DEFAULT_PROFILE,
    requester: Callable[[str, str, Mapping[str, Any] | None, float], HttpResponseData] | None = None,
    commit_sha: str | None = None,
    deployment_id: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """執行 W6a Production Synthetic Demo 雲端煙霧驗收。

    profile:
    - `w6a_no_key`（預設，12 案例）：驗證 10 項 synthetic_demo + 2 項 Live 無金鑰安全降級（W6a 原始契約）。
    - `synthetic_only`（10 案例）：僅驗證 10 項 synthetic_demo 案例（供 W6b 啟用 Live MOENV 後持續檢核 Synthetic Demo 不退化）。
    """
    if profile not in ALLOWED_PROFILES:
        raise ValueError(f"不支援的 profile：{profile!r}（允許：{ALLOWED_PROFILES}）")
    normalized_url = validate_base_url(base_url)
    eff_timeout = validate_timeout(timeout_sec)
    executed_dt = (now_utc or datetime.now(UTC)).astimezone(UTC)
    active_requester = requester if requester is not None else default_http_requester
    include_no_key_live_checks = profile == "w6a_no_key"

    cases: list[SmokeCaseResult] = []

    # 1. GET /api/v1/health?mode=synthetic_demo
    def _val_health_demo(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "ok":
            diag.append(f"status 預期 ok，實測 {body.get('status')!r}")
        if body.get("is_synthetic") is not True:
            diag.append("is_synthetic 必須為 true")
        readiness = body.get("readiness") if isinstance(body.get("readiness"), Mapping) else {}
        if readiness.get("planner_mode") != "rule_only":
            diag.append(f"planner_mode 預期 rule_only，實測 {readiness.get('planner_mode')!r}")
        if readiness.get("supported_horizons") != [1, 3, 6]:
            diag.append(f"supported_horizons 預期 [1,3,6]，實測 {readiness.get('supported_horizons')!r}")
        return {
            "status": body.get("status"),
            "api_version": body.get("api_version"),
            "planner_mode": readiness.get("planner_mode"),
            "rule_version": readiness.get("rule_version"),
            "supported_horizons": readiness.get("supported_horizons"),
        }

    cases.append(
        _evaluate_case(
            case_id="GET_HEALTH_DEMO",
            method="GET",
            path="/api/v1/health?mode=synthetic_demo",
            payload=None,
            expected_http=200,
            expected_mode="synthetic_demo",
            base_url=normalized_url,
            timeout_sec=eff_timeout,
            requester=active_requester,
            validator=_val_health_demo,
        )
    )

    # 2. GET /api/v1/health?mode=live（安全降級檢查）
    def _val_health_live(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "degraded":
            diag.append(f"live 無金鑰時 status 預期 degraded，實測 {body.get('status')!r}")
        if body.get("is_synthetic") is not False:
            diag.append("live 模式 is_synthetic 必須為 false")
        readiness = body.get("readiness") if isinstance(body.get("readiness"), Mapping) else {}
        if readiness.get("moenv_ready") is not False:
            diag.append("W6a 未啟用 Live MOENV，moenv_ready 應為 false")
        if readiness.get("model_bundle_ready") is not False:
            diag.append("W6a 未部署 W3 Live 模型封包，model_bundle_ready 應為 false")
        return {
            "status": body.get("status"),
            "moenv_ready": readiness.get("moenv_ready"),
            "model_bundle_ready": readiness.get("model_bundle_ready"),
            "planner_mode": readiness.get("planner_mode"),
        }

    if include_no_key_live_checks:
        cases.append(
            _evaluate_case(
                case_id="GET_HEALTH_LIVE_DEGRADED",
                method="GET",
                path="/api/v1/health?mode=live",
                payload=None,
                expected_http=200,
                expected_mode="live",
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
                validator=_val_health_live,
            )
        )

    # 3. GET /api/v1/stations?county=臺中市&mode=synthetic_demo
    def _val_stations(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "ok":
            diag.append(f"status 預期 ok，實測 {body.get('status')!r}")
        if body.get("is_synthetic") is not True:
            diag.append("is_synthetic 必須為 true")
        stations = body.get("stations") if isinstance(body.get("stations"), list) else []
        ids = {str(s.get("station_id")) for s in stations if isinstance(s, Mapping)}
        if ids != TAICHUNG_STATION_IDS:
            diag.append(f"臺中六站集合不符：實測 {sorted(ids)}")
        return {"status": body.get("status"), "station_count": len(stations), "station_ids": sorted(ids)}

    stations_qs = urllib.parse.urlencode({"county": "臺中市", "mode": "synthetic_demo"})
    cases.append(
        _evaluate_case(
            case_id="GET_STATIONS_DEMO",
            method="GET",
            path=f"/api/v1/stations?{stations_qs}",
            payload=None,
            expected_http=200,
            expected_mode="synthetic_demo",
            base_url=normalized_url,
            timeout_sec=eff_timeout,
            requester=active_requester,
            validator=_val_stations,
        )
    )

    # 4. GET /api/v1/aqi?station_id=32&population_group=general&mode=synthetic_demo
    def _val_aqi(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "ok":
            diag.append(f"status 預期 ok，實測 {body.get('status')!r}")
        if body.get("is_synthetic") is not True:
            diag.append("is_synthetic 必須為 true")
        aqi = body.get("official_aqi") if isinstance(body.get("official_aqi"), Mapping) else {}
        guidance = body.get("official_guidance") if isinstance(body.get("official_guidance"), Mapping) else {}
        if str(aqi.get("station_id")) != "32":
            diag.append(f"station_id 預期 32，實測 {aqi.get('station_id')!r}")
        if aqi.get("source_id") != "AQX_P_432":
            diag.append(f"source_id 預期 AQX_P_432，實測 {aqi.get('source_id')!r}")
        if guidance.get("rule_version") != "moenv-aqi-rules-2025.1":
            diag.append(f"rule_version 預期 moenv-aqi-rules-2025.1，實測 {guidance.get('rule_version')!r}")
        if guidance.get("is_medical_diagnosis") is not False:
            diag.append("is_medical_diagnosis 必須為 false")
        return {
            "status": body.get("status"),
            "official_aqi": aqi.get("official_aqi"),
            "aqi_level": aqi.get("aqi_level"),
            "observed_pm25_ug_m3": aqi.get("observed_pm25_ug_m3"),
            "rule_version": guidance.get("rule_version"),
        }

    cases.append(
        _evaluate_case(
            case_id="GET_AQI_DEMO",
            method="GET",
            path="/api/v1/aqi?station_id=32&population_group=general&mode=synthetic_demo",
            payload=None,
            expected_http=200,
            expected_mode="synthetic_demo",
            base_url=normalized_url,
            timeout_sec=eff_timeout,
            requester=active_requester,
            validator=_val_aqi,
        )
    )

    # 5. GET /api/v1/history?station_id=32&hours=24&mode=synthetic_demo
    def _val_history(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "partial":
            diag.append(f"西屯站含 1 筆缺值，status 預期 partial，實測 {body.get('status')!r}")
        if body.get("is_synthetic") is not True:
            diag.append("is_synthetic 必須為 true")
        if body.get("averaging_window") != "hourly":
            diag.append(f"averaging_window 預期 hourly，實測 {body.get('averaging_window')!r}")
        if body.get("unit") != "μg/m³":
            diag.append(f"unit 預期 μg/m³，實測 {body.get('unit')!r}")
        obs = body.get("observations") if isinstance(body.get("observations"), list) else []
        qual = body.get("quality") if isinstance(body.get("quality"), Mapping) else {}
        if len(obs) != 24:
            diag.append(f"observations 預期 24 筆，實測 {len(obs)}")
        if int(qual.get("missing") or 0) < 1:
            diag.append(f"quality.missing 預期 >=1，實測 {qual.get('missing')!r}")
        has_null_missing = any(
            isinstance(r, Mapping) and r.get("quality_flag") == "missing" and r.get("value_ug_m3") is None
            for r in obs
        )
        if not has_null_missing:
            diag.append("缺值紀錄未維持 value_ug_m3=null（不得補 0）")
        return {
            "status": body.get("status"),
            "slots": qual.get("slots"),
            "ok": qual.get("ok"),
            "missing": qual.get("missing"),
            "unit": body.get("unit"),
        }

    cases.append(
        _evaluate_case(
            case_id="GET_HISTORY_DEMO",
            method="GET",
            path="/api/v1/history?station_id=32&hours=24&mode=synthetic_demo",
            payload=None,
            expected_http=200,
            expected_mode="synthetic_demo",
            base_url=normalized_url,
            timeout_sec=eff_timeout,
            requester=active_requester,
            validator=_val_history,
        )
    )

    # 6. POST /api/v1/forecast（1/3/6h 正常預測）
    def _val_forecast(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "ok":
            diag.append(f"status 預期 ok，實測 {body.get('status')!r}")
        if body.get("is_synthetic") is not True:
            diag.append("is_synthetic 必須為 true")
        forecasts = body.get("forecasts") if isinstance(body.get("forecasts"), list) else []
        horizons = [fc.get("horizon_hours") for fc in forecasts if isinstance(fc, Mapping)]
        if horizons != [1, 3, 6]:
            diag.append(f"horizons 預期 [1, 3, 6]，實測 {horizons!r}")
        origin_dt = _parse_iso_utc(body.get("origin_at_utc"))
        if origin_dt is None:
            diag.append(f"origin_at_utc 非有效含時區 UTC 時間：{body.get('origin_at_utc')!r}")
        for fc in forecasts:
            if not isinstance(fc, Mapping):
                continue
            if fc.get("is_official_aqi") is not False:
                diag.append("預測項目 is_official_aqi 必須為 false（嚴禁標為官方未來 AQI）")
            pm25 = fc.get("pm25_ug_m3")
            if isinstance(pm25, bool) or not isinstance(pm25, (int, float)) or pm25 < 0:
                diag.append(f"pm25_ug_m3 非合法非負數：{pm25!r}")
            target_dt = _parse_iso_utc(fc.get("target_at"))
            h = fc.get("horizon_hours")
            if origin_dt is not None and target_dt is not None and isinstance(h, int):
                if target_dt != origin_dt + timedelta(hours=h):
                    diag.append(f"horizon={h}h 的 target_at 與 origin_at + {h}h 不符")
        return {
            "status": body.get("status"),
            "origin_at_utc": body.get("origin_at_utc"),
            "horizons": horizons,
            "pm25_values_ug_m3": [fc.get("pm25_ug_m3") for fc in forecasts if isinstance(fc, Mapping)],
        }

    cases.append(
        _evaluate_case(
            case_id="POST_FORECAST_DEMO",
            method="POST",
            path="/api/v1/forecast",
            payload={"station_id": "32", "horizons": [1, 3, 6], "mode": "synthetic_demo"},
            expected_http=200,
            expected_mode="synthetic_demo",
            base_url=normalized_url,
            timeout_sec=eff_timeout,
            requester=active_requester,
            validator=_val_forecast,
        )
    )

    # 7. POST /api/v1/activity/estimate（1h 完整覆蓋）
    def _val_activity_1h(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "ok":
            diag.append(f"1h 活動 status 預期 ok，實測 {body.get('status')!r}")
        if body.get("is_synthetic") is not True:
            diag.append("is_synthetic 必須為 true")
        exp = body.get("exposure_estimate") if isinstance(body.get("exposure_estimate"), Mapping) else {}
        if exp.get("coverage_ratio") != 1.0:
            diag.append(f"1h coverage_ratio 預期 1.0，實測 {exp.get('coverage_ratio')!r}")
        if exp.get("is_personal_inhaled_dose") is not False:
            diag.append("is_personal_inhaled_dose 必須為 false")
        if exp.get("unit") != "μg·h/m³":
            diag.append(f"unit 預期 μg·h/m³，實測 {exp.get('unit')!r}")
        return {
            "status": body.get("status"),
            "coverage_ratio": exp.get("coverage_ratio"),
            "exposure_index_ug_h_m3": exp.get("exposure_index_ug_h_m3"),
            "is_personal_inhaled_dose": exp.get("is_personal_inhaled_dose"),
        }

    cases.append(
        _evaluate_case(
            case_id="POST_ACTIVITY_1H_DEMO",
            method="POST",
            path="/api/v1/activity/estimate",
            payload={
                "station_id": "32",
                "activity_type": "jogging",
                "population_group": "general",
                "candidate_horizons": [1, 3],
                "duration_hours": 1.0,
                "mode": "synthetic_demo",
            },
            expected_http=200,
            expected_mode="synthetic_demo",
            base_url=normalized_url,
            timeout_sec=eff_timeout,
            requester=active_requester,
            validator=_val_activity_1h,
        )
    )

    # 8. POST /api/v1/activity/estimate（2h 部分覆蓋 50%，不得插值）
    def _val_activity_2h(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "partial":
            diag.append(f"2h 離散活動 status 預期 partial，實測 {body.get('status')!r}")
        if body.get("is_synthetic") is not True:
            diag.append("is_synthetic 必須為 true")
        exp = body.get("exposure_estimate") if isinstance(body.get("exposure_estimate"), Mapping) else {}
        if exp.get("coverage_ratio") != 0.5:
            diag.append(f"2h coverage_ratio 預期 0.5，實測 {exp.get('coverage_ratio')!r}")
        if exp.get("is_personal_inhaled_dose") is not False:
            diag.append("is_personal_inhaled_dose 必須為 false")
        segments = exp.get("segments") if isinstance(exp.get("segments"), list) else []
        has_missing_seg = any(
            isinstance(seg, Mapping) and seg.get("concentration_ug_m3") is None for seg in segments
        )
        if not has_missing_seg:
            diag.append("2h 活動缺少未覆蓋缺值分段（不可內插或補 0）")
        return {
            "status": body.get("status"),
            "coverage_ratio": exp.get("coverage_ratio"),
            "covered_duration_h": exp.get("covered_duration_h"),
            "missing_duration_h": exp.get("missing_duration_h"),
            "exposure_index_ug_h_m3": exp.get("exposure_index_ug_h_m3"),
        }

    cases.append(
        _evaluate_case(
            case_id="POST_ACTIVITY_2H_PARTIAL_DEMO",
            method="POST",
            path="/api/v1/activity/estimate",
            payload={
                "station_id": "32",
                "activity_type": "jogging",
                "population_group": "general",
                "candidate_horizons": [1, 3],
                "duration_hours": 2.0,
                "mode": "synthetic_demo",
            },
            expected_http=200,
            expected_mode="synthetic_demo",
            base_url=normalized_url,
            timeout_sec=eff_timeout,
            requester=active_requester,
            validator=_val_activity_2h,
        )
    )

    # 9. POST /api/v1/agent/query（Rule-only + verify_output + tool_trace + sources）
    def _val_agent_query(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "ok":
            diag.append(f"agent status 預期 ok，實測 {body.get('status')!r}")
        if body.get("planner_mode") != "rule_only":
            diag.append(f"planner_mode 預期 rule_only，實測 {body.get('planner_mode')!r}")
        verification = body.get("verification") if isinstance(body.get("verification"), Mapping) else {}
        if verification.get("passed") is not True:
            diag.append(f"verification.passed 預期 true，實測 {verification.get('passed')!r}")
        tool_trace = body.get("tool_trace") if isinstance(body.get("tool_trace"), list) else []
        if len(tool_trace) < 1:
            diag.append("tool_trace 不可為空")
        sources = body.get("sources") if isinstance(body.get("sources"), list) else []
        if len(sources) < 1:
            diag.append("sources 不可為空")
        limitations = body.get("limitations") if isinstance(body.get("limitations"), list) else []
        has_demo_notice = any(
            isinstance(item, str) and ("synthetic_demo" in item or "合成示範" in item)
            for item in limitations
        )
        if not has_demo_notice:
            diag.append("agent limitations 缺少 synthetic_demo 合成示範揭露聲明")
        return {
            "status": body.get("status"),
            "planner_mode": body.get("planner_mode"),
            "verification_passed": verification.get("passed"),
            "tool_count": len(tool_trace),
            "tools": [t.get("tool_name") for t in tool_trace if isinstance(t, Mapping)],
            "source_count": len(sources),
            "synthetic_notice_in_limitations": has_demo_notice,
        }

    cases.append(
        _evaluate_case(
            case_id="POST_AGENT_QUERY_DEMO",
            method="POST",
            path="/api/v1/agent/query",
            payload={
                "query_text": "查詢西屯站未來 1h 與 3h 預測與戶外慢跑建議",
                "station_id": "32",
                "city": "臺中市",
                "activity_type": "jogging",
                "population_group": "general",
                "timezone": "Asia/Taipei",
                "mode": "synthetic_demo",
            },
            expected_http=200,
            expected_mode="synthetic_demo",
            base_url=normalized_url,
            timeout_sec=eff_timeout,
            requester=active_requester,
            validator=_val_agent_query,
        )
    )

    # 10. 負向契約 1：POST /api/v1/forecast horizons=[2] → 422 out_of_horizon
    def _val_neg_horizon(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "out_of_horizon":
            diag.append(f"status 預期 out_of_horizon，實測 {body.get('status')!r}")
        if body.get("reason") != "unsupported_forecast_horizons":
            diag.append(f"reason 預期 unsupported_forecast_horizons，實測 {body.get('reason')!r}")
        if body.get("forecasts") != []:
            diag.append("不合法時距不可輸出預測項目")
        return {
            "status": body.get("status"),
            "reason": body.get("reason"),
            "forecasts_count": len(body.get("forecasts") or []),
        }

    cases.append(
        _evaluate_case(
            case_id="NEG_FORECAST_OUT_OF_HORIZON",
            method="POST",
            path="/api/v1/forecast",
            payload={"station_id": "32", "horizons": [2], "mode": "synthetic_demo"},
            expected_http=422,
            expected_mode="synthetic_demo",
            base_url=normalized_url,
            timeout_sec=eff_timeout,
            requester=active_requester,
            validator=_val_neg_horizon,
        )
    )

    # 11. 負向契約 2：POST /api/v1/activity/estimate scenario=missing_model → 503 0% 覆蓋
    def _val_neg_missing_model(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "unavailable":
            diag.append(f"missing_model status 預期 unavailable，實測 {body.get('status')!r}")
        exp = body.get("exposure_estimate") if isinstance(body.get("exposure_estimate"), Mapping) else {}
        if exp.get("coverage_ratio") != 0.0:
            diag.append(f"missing_model coverage_ratio 預期 0.0，實測 {exp.get('coverage_ratio')!r}")
        if exp.get("exposure_index_ug_h_m3") is not None:
            diag.append(
                f"missing_model exposure_index_ug_h_m3 必須為 null，實測 {exp.get('exposure_index_ug_h_m3')!r}"
            )
        return {
            "status": body.get("status"),
            "reason": body.get("reason"),
            "coverage_ratio": exp.get("coverage_ratio"),
            "exposure_index_ug_h_m3": exp.get("exposure_index_ug_h_m3"),
        }

    cases.append(
        _evaluate_case(
            case_id="NEG_ACTIVITY_MISSING_MODEL",
            method="POST",
            path="/api/v1/activity/estimate",
            payload={
                "station_id": "32",
                "activity_type": "jogging",
                "population_group": "general",
                "candidate_horizons": [1, 3],
                "duration_hours": 1.0,
                "mode": "synthetic_demo",
                "scenario": "missing_model",
            },
            expected_http=503,
            expected_mode="synthetic_demo",
            base_url=normalized_url,
            timeout_sec=eff_timeout,
            requester=active_requester,
            validator=_val_neg_missing_model,
        )
    )

    # 12. 負向契約 3：GET /api/v1/aqi?station_id=32&population_group=general&mode=live → 503 安全降級
    def _val_neg_live_aqi(body: Mapping[str, Any], _r: HttpResponseData, diag: list[str]) -> dict[str, Any]:
        if body.get("status") != "unavailable":
            diag.append(f"live 無金鑰 AQI status 預期 unavailable，實測 {body.get('status')!r}")
        if body.get("is_synthetic") is not False:
            diag.append("live 模式降級時 is_synthetic 必須為 false（絕不偷偷回退合成資料）")
        return {
            "status": body.get("status"),
            "reason": body.get("reason"),
            "official_aqi": body.get("official_aqi"),
        }

    if include_no_key_live_checks:
        cases.append(
            _evaluate_case(
                case_id="NEG_LIVE_AQI_DEGRADED",
                method="GET",
                path="/api/v1/aqi?station_id=32&population_group=general&mode=live",
                payload=None,
                expected_http=503,
                expected_mode="live",
                base_url=normalized_url,
                timeout_sec=eff_timeout,
                requester=active_requester,
                validator=_val_neg_live_aqi,
            )
        )

    passed_count = sum(1 for c in cases if c.outcome == "passed")
    blocked_count = sum(1 for c in cases if c.outcome == "blocked")
    failed_count = sum(1 for c in cases if c.outcome == "failed")
    if blocked_count > 0:
        overall = "blocked"
    elif failed_count > 0:
        overall = "failed"
    else:
        overall = "passed"

    return {
        "schema_version": "w6a.cloud_smoke.v1",
        "profile": profile,
        "executed_at_utc": executed_dt.isoformat(),
        "executed_at_tst": executed_dt.astimezone(TST).isoformat(),
        "base_url": normalized_url,
        "commit_sha": commit_sha or None,
        "deployment_id": deployment_id or None,
        "data_mode_tested": (
            "synthetic_demo (+ live safe-degradation check)"
            if include_no_key_live_checks
            else "synthetic_demo (synthetic_only profile)"
        ),
        "overall_outcome": overall,
        "summary": {
            "total": len(cases),
            "passed": passed_count,
            "failed": failed_count,
            "blocked": blocked_count,
        },
        "cases": [asdict(c) for c in cases],
    }


def render_markdown_report(report: Mapping[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# W6a Production Synthetic Demo Cloud Smoke Report",
        "",
        f"- **Executed (UTC)**: `{report['executed_at_utc']}`",
        f"- **Executed (Asia/Taipei)**: `{report['executed_at_tst']}`",
        f"- **Base URL**: `{report['base_url']}`",
        f"- **Commit SHA**: `{report.get('commit_sha') or 'unspecified'}`",
        f"- **Deployment ID**: `{report.get('deployment_id') or 'unspecified'}`",
        f"- **Data Mode**: `{report['data_mode_tested']}`（固定合成基準時間 2026-12-01 14:00 TST，非即時監測）",
        f"- **Overall Outcome**: **`{report['overall_outcome']}`**（{summary['passed']}/{summary['total']} passed, {summary['failed']} failed, {summary['blocked']} blocked）",
        "",
        "| Case ID | Method & Path | HTTP (Exp/Act) | Outcome | Data Mode | Synthetic | Trace ID | Key Excerpt / Diagnostics |",
        "|---|---|---:|---|---|---|---|---|",
    ]
    for c in report["cases"]:
        http_str = f"{c['expected_http']} / {c['actual_http'] if c['actual_http'] is not None else 'ERR'}"
        detail = "; ".join(c["diagnostics"]) if c["diagnostics"] else json.dumps(c["excerpt"], ensure_ascii=False)
        detail = detail.replace("|", "\\|")
        lines.append(
            f"| `{c['case_id']}` | `{c['method']} {c['path']}` | `{http_str}` | **`{c['outcome']}`** | "
            f"`{c['data_mode']}` | `{c['is_synthetic']}` | `{c['trace_id'] or '-'}` | `{detail}` |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard AI W6a Production Synthetic Demo 雲端 API 煙霧驗收腳本（無金鑰）"
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"正式前端 HTTPS 網址（預設 {DEFAULT_BASE_URL}）")
    parser.add_argument(
        "--profile",
        choices=ALLOWED_PROFILES,
        default=DEFAULT_PROFILE,
        help="驗收模式：w6a_no_key（預設 12 案例）或 synthetic_only（10 項純 Synthetic Demo，供 W6b 啟用 Live Key 後使用）",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SEC, help="單次請求逾時秒數（預設 25.0）")
    parser.add_argument("--commit-sha", default=None, help="選填：標記受測部署的 Commit SHA（僅填已確認值）")
    parser.add_argument("--deployment-id", default=None, help="選填：標記受測 Vercel Deployment ID")
    parser.add_argument("--json-out", default=None, help="選填：將 JSON 報告寫入指定路徑")
    parser.add_argument("--md-out", default=None, help="選填：將 Markdown 摘要寫入指定路徑")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="標準輸出格式")
    args = parser.parse_args(argv)

    try:
        report = run_w6a_cloud_smoke(
            base_url=args.base_url,
            timeout_sec=args.timeout,
            profile=args.profile,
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

    if report["overall_outcome"] == "passed":
        return 0
    if report["overall_outcome"] == "blocked":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
