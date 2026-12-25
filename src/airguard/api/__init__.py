"""AirGuard AI W5｜FastAPI HTTP 後端套件（重用 W1–W4 核心邏輯與安全邊界）。"""
from .app import app, create_app
from .service import (
    AirGuardAPIService,
    build_signed_live_smoke_attestation,
    verify_live_ml_smoke_attestation,
)

__all__ = [
    "AirGuardAPIService",
    "app",
    "build_signed_live_smoke_attestation",
    "create_app",
    "verify_live_ml_smoke_attestation",
]
