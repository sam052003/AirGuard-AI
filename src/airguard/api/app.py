"""W5｜AirGuard AI FastAPI HTTP 應用工廠（CORS 白名單、請求大小上限、Rate Limit、no-store、安全錯誤處理）。"""
from __future__ import annotations

import os
import threading
import time
import uuid
from collections import deque
from typing import Any, Sequence

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from ..agent.tools import redact_sensitive_text
from .schemas import ActivityEstimateRequest, AgentQueryRequest, DataMode, DemoScenario, ForecastRequest
from .service import API_CONTRACT_VERSION, AirGuardAPIService

DEFAULT_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)
DEFAULT_MAX_BODY_BYTES = 64 * 1024  # 64 KiB
DEFAULT_RATE_LIMIT_PER_MINUTE = 60
RATE_LIMITED_PATHS = frozenset({"/api/v1/agent/query", "/api/v1/forecast", "/api/v1/activity/estimate"})
LIVE_GET_RATE_LIMITED_PATHS = frozenset({"/api/v1/stations", "/api/v1/aqi", "/api/v1/history"})


class _SlidingWindowRateLimiter:
    """執行緒安全的單行程滑動視窗速率限制器（防濫用昂貴推論與 Agent 端點）。"""

    def __init__(self, *, max_requests: int, window_sec: float = 60.0) -> None:
        self._max_requests = max(1, int(max_requests))
        self._window_sec = float(window_sec)
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - self._window_sec
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self._max_requests:
                retry_after = max(1, int(self._window_sec - (now - q[0])) + 1)
                return False, retry_after
            q.append(now)
            return True, 0


def _parse_cors_origins(explicit: Sequence[str] | None) -> list[str]:
    if explicit is not None:
        return [o.strip() for o in explicit if o.strip() and o.strip() != "*"]
    raw = os.environ.get("AIRGUARD_CORS_ORIGINS", "").strip()
    if raw:
        origins = [o.strip() for o in raw.split(",") if o.strip() and o.strip() != "*"]
        if origins:
            return origins
    return list(DEFAULT_CORS_ORIGINS)


def _json_response(
    status_code: int,
    payload: dict[str, Any],
    *,
    data_mode: str | None = None,
) -> JSONResponse:
    headers = {
        "Cache-Control": "no-store",
        "X-AirGuard-API-Version": API_CONTRACT_VERSION,
    }
    if payload.get("trace_id"):
        headers["X-AirGuard-Trace-Id"] = str(payload["trace_id"])
    effective_mode = data_mode or payload.get("data_mode")
    if effective_mode:
        headers["X-AirGuard-Data-Mode"] = str(effective_mode)
    return JSONResponse(status_code=status_code, content=payload, headers=headers)


def create_app(
    *,
    service: AirGuardAPIService | None = None,
    cors_origins: Sequence[str] | None = None,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    rate_limit_per_min: int = DEFAULT_RATE_LIMIT_PER_MINUTE,
) -> FastAPI:
    """建立配置安全中介層與 7 項 `/api/v1/*` 端點之 FastAPI 應用實例。"""
    svc = service or AirGuardAPIService()
    limiter = _SlidingWindowRateLimiter(max_requests=rate_limit_per_min, window_sec=60.0)

    api = FastAPI(
        title="AirGuard AI API",
        version=API_CONTRACT_VERSION,
        description="AirGuard AI W5 FastAPI 後端（重用 W1 環境部解析、W3 1/3/6h PM2.5 推論與 W4 受控 Domain Agent）。",
    )

    api.add_middleware(
        CORSMiddleware,
        allow_origins=_parse_cors_origins(cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Accept", "X-AirGuard-Trace-Id"],
    )

    @api.middleware("http")
    async def security_guard_middleware(request: Request, call_next: Any) -> Any:
        # 1) 請求主體大小限制（防大型惡意 payload）
        content_len = request.headers.get("content-length")
        if content_len is not None:
            try:
                if int(content_len) > max_body_bytes:
                    tid = f"err-{uuid.uuid4().hex[:12]}"
                    return _json_response(
                        413,
                        {
                            "status": "needs_input",
                            "reason": "payload_too_large",
                            "limitations": [f"請求主體超過大小上限（{max_body_bytes} bytes）。"],
                            "trace_id": tid,
                        },
                    )
            except ValueError:
                pass
        if request.method in {"POST", "PUT", "PATCH"}:
            # 串流逐塊計數至 max_body_bytes+1 即中止，避免無 Content-Length 時將大型 payload 無界緩衝進記憶體
            received_chunks: list[bytes] = []
            total_bytes = 0
            async for chunk in request.stream():
                total_bytes += len(chunk)
                if total_bytes > max_body_bytes:
                    tid = f"err-{uuid.uuid4().hex[:12]}"
                    return _json_response(
                        413,
                        {
                            "status": "needs_input",
                            "reason": "payload_too_large",
                            "limitations": [f"請求主體超過大小上限（{max_body_bytes} bytes）。"],
                            "trace_id": tid,
                        },
                    )
                received_chunks.append(chunk)
            # 僅針對已確認 <= max_body_bytes 的安全小主體回填供 FastAPI 路由解析
            request._body = b"".join(received_chunks)

        # 2) 昂貴 POST 端點與 Live MOENV 上游 GET 端點滑動視窗 Rate Limiting（防濫用與上游 API 配額耗盡）
        is_rate_limited_post = request.url.path in RATE_LIMITED_PATHS and request.method == "POST"
        is_rate_limited_live_get = (
            request.url.path in LIVE_GET_RATE_LIMITED_PATHS
            and request.method == "GET"
            and (request.query_params.get("mode") or "").strip().lower() == "live"
        )
        if is_rate_limited_post or is_rate_limited_live_get:
            client_host = request.client.host if request.client else "unknown"
            allowed, retry_after = limiter.allow(f"{client_host}:{request.url.path}")
            if not allowed:
                tid = f"rl-{uuid.uuid4().hex[:12]}"
                resp = _json_response(
                    429,
                    {
                        "status": "unavailable",
                        "reason": "rate_limit_exceeded",
                        "limitations": ["請求頻率超過上限，請稍後再試。"],
                        "trace_id": tid,
                    },
                )
                resp.headers["Retry-After"] = str(retry_after)
                return resp

        response = await call_next(request)
        if request.url.path.startswith("/api/v1"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @api.exception_handler(RequestValidationError)
    async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        tid = f"val-{uuid.uuid4().hex[:12]}"
        safe_fields: list[str] = []
        for err in exc.errors()[:10]:
            loc = ".".join(str(x) for x in err.get("loc", []))
            err_type = str(err.get("type") or "invalid")
            safe_fields.append(redact_sensitive_text(f"{loc}: {err_type}"))
        return _json_response(
            422,
            {
                "status": "needs_input",
                "reason": "request_validation_failed",
                "validation_errors": safe_fields,
                "limitations": ["請求欄位未通過 API 契約驗證（含禁止傳入未白名單之原始觀測／濃度欄位）。"],
                "trace_id": tid,
            },
        )

    @api.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, _exc: Exception) -> JSONResponse:
        tid = f"srv-{uuid.uuid4().hex[:12]}"
        return _json_response(
            500,
            {
                "status": "unavailable",
                "reason": "internal_server_error",
                "limitations": ["伺服器發生未預期錯誤，請攜帶 trace_id 供管理員追蹤（絕不洩露內部金鑰或堆疊）。"],
                "trace_id": tid,
            },
        )

    @api.get("/api/v1/health")
    def health_endpoint(mode: DataMode | None = Query(default=None)) -> JSONResponse:
        code, body = svc.get_health(mode=mode)
        return _json_response(code, body)

    @api.get("/api/v1/stations")
    def stations_endpoint(
        county: str | None = Query(default=None, max_length=64),
        limit: int = Query(default=100, ge=1, le=1000),
        mode: DataMode | None = Query(default=None),
        scenario: DemoScenario | None = Query(default=None),
    ) -> JSONResponse:
        code, body = svc.get_stations(county=county, limit=limit, mode=mode, scenario=scenario)
        return _json_response(code, body)

    @api.get("/api/v1/aqi")
    def aqi_endpoint(
        station_id: str = Query(..., pattern=r"^[0-9]{1,6}$"),
        population_group: str = Query(default="general", pattern=r"^(general|sensitive|unspecified)$"),
        mode: DataMode | None = Query(default=None),
        scenario: DemoScenario | None = Query(default=None),
    ) -> JSONResponse:
        code, body = svc.get_aqi(
            station_id=station_id,
            population_group=population_group,
            mode=mode,
            scenario=scenario,
        )
        return _json_response(code, body)

    @api.get("/api/v1/history")
    def history_endpoint(
        station_id: str = Query(..., pattern=r"^[0-9]{1,6}$"),
        hours: int = Query(default=24, ge=1, le=168),
        start_at: str | None = Query(default=None),
        end_at: str | None = Query(default=None),
        mode: DataMode | None = Query(default=None),
        scenario: DemoScenario | None = Query(default=None),
    ) -> JSONResponse:
        code, body = svc.get_history(
            station_id=station_id,
            hours=hours,
            start_at=start_at,
            end_at=end_at,
            mode=mode,
            scenario=scenario,
        )
        return _json_response(code, body)

    @api.post("/api/v1/forecast")
    def forecast_endpoint(req: ForecastRequest) -> JSONResponse:
        code, body = svc.run_forecast(req)
        return _json_response(code, body)

    @api.post("/api/v1/activity/estimate")
    def activity_estimate_endpoint(req: ActivityEstimateRequest) -> JSONResponse:
        code, body = svc.estimate_activity(req)
        return _json_response(code, body)

    @api.post("/api/v1/agent/query")
    def agent_query_endpoint(req: AgentQueryRequest) -> JSONResponse:
        code, body, resolved_mode = svc.run_agent_query(req)
        return _json_response(code, body, data_mode=resolved_mode)

    return api


app = create_app()
