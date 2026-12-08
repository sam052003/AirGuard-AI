"""W6｜Vercel Python Runtime FastAPI 部署入口（供獨立後端專案 `air-guard-ai-api` 使用）。

保留既有 W5 全部 7 個 `/api/v1/*` 端點與 W1–W4 安全邊界；
若 Vercel 建置環境未以 editable 模式安裝 `src/`，自動將倉庫 `src/` 加入 `sys.path`。
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if _SRC_DIR.is_dir():
    _src_str = str(_SRC_DIR)
    if _src_str not in sys.path:
        sys.path.insert(0, _src_str)

from airguard.api.app import app  # noqa: E402

__all__ = ["app"]
