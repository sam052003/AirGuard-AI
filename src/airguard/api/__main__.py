"""W5 FastAPI 本機啟動入口：`py -m airguard.api --host 127.0.0.1 --port 8000`."""
from __future__ import annotations

import argparse
import os

import uvicorn


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AirGuard AI W5｜FastAPI 後端服務")
    parser.add_argument("--host", default="127.0.0.1", help="監聽主機（預設 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000, help="監聽連接埠（預設 8000）")
    parser.add_argument(
        "--mode",
        choices=["live", "synthetic_demo"],
        default=None,
        help="強制指定預設資料模式（live 或 synthetic_demo）",
    )
    args = parser.parse_args(argv)
    if args.mode:
        os.environ["AIRGUARD_DATA_MODE"] = args.mode
    uvicorn.run("airguard.api.app:app", host=args.host, port=args.port, reload=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
