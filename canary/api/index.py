"""W6-RealML-G2｜隔離 Vercel ML Canary 獨立 FastAPI 入口（絕不取代既有 Lite Production `api/index.py`）。

安全與隔離設計：
1. 僅用於獨立 Vercel Canary 專案（例如 `airguard-w3-ml-canary`），不修改既有前後端 Production。
2. 強制存取保護：除 Vercel Deployment Protection 外，本入口強制驗證 `X-AirGuard-Canary-Token`
   （須於環境變數 `AIRGUARD_CANARY_PROBE_TOKEN` 設定 >= 24 字元密鑰，未設回 503、錯密鑰回 401），
   防止匿名公開網際網路呼叫真實模型；所有回應一律附 `Cache-Control: no-store` 與 `X-Robots-Tag: noindex, nofollow`。
3. 透過 `CanaryModelRuntime` 強制先驗雙重 Manifest SHA256、18 檔 SHA256、42 維特徵、CPU-only（0 MiB CUDA）
   後再載入模型；失敗時一律 Fail-Closed 回 503，絕不以 Synthetic Demo 冒充 Live。
4. 提供 `GET /api/v1/canary/health` 與 `POST /api/v1/canary/probe`（以非生產因果輸入實測 18 模型推論與效能，
   絕不輸出原始預測向量、Token 或本機路徑），同時保留標準 `/api/v1/*` 端點供負向降級驗證。
"""
from __future__ import annotations

import hmac
import os
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

_DEPLOY_ROOT = Path(__file__).resolve().parents[1]
# 優先匯入獨立隔離部署目錄內隨附封裝之 ./src/airguard（零依賴外部上層工作區）；
# 僅本機於公開倉庫內直接測試 canary/api/index.py 時才回退至 ../src/airguard。
for _candidate_src in (_DEPLOY_ROOT / "src", _DEPLOY_ROOT.parent / "src"):
    if (_candidate_src / "airguard").is_dir():
        _src_str = str(_candidate_src)
        if _src_str not in sys.path:
            sys.path.insert(0, _src_str)
        break

from airguard.agent import LiveW1W3ToolProvider  # noqa: E402
from airguard.api import AirGuardAPIService, create_app  # noqa: E402
from airguard.canary_model_delivery import CanaryModelRuntime  # noqa: E402
from airguard.postgres_store import create_hourly_store_from_env  # noqa: E402

MIN_CANARY_TOKEN_LEN = 24
DEFAULT_CANARY_RATE_LIMIT_PER_MIN = 60
MIN_CANARY_RATE_LIMIT_PER_MIN = 10
MAX_CANARY_RATE_LIMIT_PER_MIN = 180


def _resolve_canary_rate_limit(explicit: int | None) -> int:
    if explicit is not None:
        return max(MIN_CANARY_RATE_LIMIT_PER_MIN, min(MAX_CANARY_RATE_LIMIT_PER_MIN, int(explicit)))
    raw = (os.environ.get("AIRGUARD_CANARY_RATE_LIMIT_PER_MIN") or "").strip()
    if raw:
        try:
            parsed = int(raw)
            return max(MIN_CANARY_RATE_LIMIT_PER_MIN, min(MAX_CANARY_RATE_LIMIT_PER_MIN, parsed))
        except ValueError:
            pass
    return DEFAULT_CANARY_RATE_LIMIT_PER_MIN


def create_canary_app(
    *,
    canary_runtime: CanaryModelRuntime | None = None,
    probe_token: str | None = None,
    service: AirGuardAPIService | None = None,
    hourly_store: Any = None,
    rate_limit_per_min: int | None = None,
) -> FastAPI:
    """建立隔離 ML Canary FastAPI 應用（強制存取權杖、noindex、選配唯讀 Neon Pooled TLS Reader、不以 Synthetic 冒充 Live）。"""
    runtime = canary_runtime or CanaryModelRuntime()
    if hourly_store is not None:
        resolved_store = hourly_store
        store_meta: dict[str, Any] = {
            "configured": True,
            "backend": type(hourly_store).__name__,
            "status": "injected",
        }
    else:
        resolved_store, store_meta = create_hourly_store_from_env(default_auto_migrate=False)

    class _CanaryLiveProvider(LiveW1W3ToolProvider):
        """重用既有 W1 MOENV、G3 唯讀逐時庫與 W3 推論契約，但模型來源嚴格鎖定為 CanaryModelRuntime 單一信任根。"""

        requires_moenv_api_key = True

        def __init__(self) -> None:
            super().__init__(
                forecast_service=None,
                model_bundle_dir=None,
                model_unavailable_reason="canary_model_not_ready",
                hourly_store=resolved_store,
            )

        def _get_forecast_service(self) -> Any | None:
            svc_obj, st = runtime.ensure_loaded()
            if svc_obj is None:
                self._model_unavailable_reason = str(st.get("rejection_reason") or "model_bundle_untrusted")
                return None
            self._model_unavailable_reason = None
            return svc_obj

    if service is None:
        api_service = AirGuardAPIService(
            default_mode="live",
            live_provider=_CanaryLiveProvider(),
            model_bundle_dir=None,
            private_model_runtime=runtime,
            hourly_store=resolved_store,
        )
    else:
        api_service = service

    canary_app = create_app(
        service=api_service,
        rate_limit_per_min=_resolve_canary_rate_limit(rate_limit_per_min),
    )
    canary_app.title = "AirGuard AI W6-RealML-G2/G4 Isolated ML Canary"

    @canary_app.middleware("http")
    async def _canary_access_and_noindex_guard(request: Request, call_next: Any):
        expected_tok = (
            probe_token if probe_token is not None else os.environ.get("AIRGUARD_CANARY_PROBE_TOKEN", "")
        ).strip()
        if len(expected_tok) < MIN_CANARY_TOKEN_LEN:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "unavailable",
                    "reason": "canary_access_token_not_configured",
                    "canary_isolated": True,
                },
                headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"},
            )
        provided_tok = (request.headers.get("x-airguard-canary-token") or "").strip()
        if not provided_tok or not hmac.compare_digest(provided_tok, expected_tok):
            return JSONResponse(
                status_code=401,
                content={
                    "status": "unauthorized",
                    "reason": "canary_access_token_invalid",
                    "canary_isolated": True,
                },
                headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"},
            )
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        resp.headers["X-AirGuard-Canary"] = "g4-isolated"
        return resp

    @canary_app.get("/api/v1/canary/health")
    def canary_health() -> JSONResponse:
        st = runtime.get_sanitized_state()
        ready = bool(st.get("model_bundle_ready") and st.get("verified_18_models_loaded"))
        _, live_health = api_service.get_health(mode="live")
        live_readiness = live_health.get("readiness") if isinstance(live_health, dict) else {}
        body = {
            "status": "ok" if ready else "unavailable",
            "canary_isolated": True,
            "production_untouched": True,
            "model_bundle_ready": bool(st.get("model_bundle_ready")),
            "verified_18_models_loaded": bool(st.get("verified_18_models_loaded")),
            "is_synthetic_model": bool(st.get("is_synthetic_model", False)),
            "delivery_source": st.get("delivery_source"),
            "blob_token_mode": st.get("blob_token_mode"),
            "cache_hit": bool(st.get("cache_hit", False)),
            "model_version": st.get("model_version"),
            "selected_manifest_sha256": st.get("selected_manifest_sha256"),
            "parent_bundle_manifest_sha256": st.get("parent_bundle_manifest_sha256"),
            "split_manifest_sha256": st.get("split_manifest_sha256"),
            "feature_schema_version": st.get("feature_schema_version"),
            "feature_count": st.get("feature_count"),
            "verified_station_ids": st.get("verified_station_ids"),
            "cold_download_ms": st.get("cold_download_ms"),
            "cold_load_ms": st.get("cold_load_ms"),
            "peak_rss_mib": st.get("peak_rss_mib"),
            "nvidia_cuda_mib": st.get("nvidia_cuda_mib"),
            "hourly_store_configured": bool(live_readiness.get("hourly_store_configured", store_meta.get("configured", False))),
            "hourly_store_status": str(live_readiness.get("hourly_store_status") or store_meta.get("status") or "not_configured"),
            "hourly_history_fresh_verified": bool(live_readiness.get("hourly_history_fresh_verified", False)),
            "ml_runtime_ready": bool(live_readiness.get("ml_runtime_ready", False)),
            "ml_live_verified": bool(live_readiness.get("ml_live_verified", False)),
            "ml_live_verification_reason": str(live_readiness.get("ml_live_verification_reason") or "not_attested"),
            "w3_test_split": "sealed_not_evaluated",
            "rejection_reason": st.get("rejection_reason"),
            "diagnostics": st.get("diagnostics") or [],
            "raw_predictions_omitted_for_sanitization": True,
        }
        return JSONResponse(status_code=(200 if ready else 503), content=body)

    @canary_app.post("/api/v1/canary/probe")
    def canary_probe() -> JSONResponse:
        http_code, payload = runtime.run_non_production_18_model_probe()
        return JSONResponse(status_code=http_code, content=payload)

    return canary_app


app = create_canary_app()

__all__ = ["app", "create_canary_app"]
