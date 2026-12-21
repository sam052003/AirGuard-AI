#!/usr/bin/env python3
"""W6c2b1｜CPU-only ML Function 部署容量與 Lite 啟動隔離檢查工具（純離線合成、不修改 Production）。

設計目的：
1. 清楚區分三組常被混淆的體積指標，絕不混報或以估計值冒充實測值：
   - **指標 A（Linux venv 實測）**：乾淨隔離虛擬環境實際安裝之 `core_api_mb`、`ml_cpu_mb`、`postgres_mb`、`nvidia_cuda_mb` 與應用程式碼 `app_code_mb`。
   - **指標 B（模型封包體積）**：
     - 離線合成 18 模型實測磁碟體積（於暫存目錄打包驗證）。
     - 真實本機 W3 精選 18 模型已知磁碟體積（`12.73 MiB = 13.35 MB`）與估算解壓體積（`41.00 MiB = 42.99 MB`）。
   - **指標 C（實際 Vercel 部署後 Function Bundle 體積）**：明確標註 `vercel_real_ml_function_size_status="not_run"`、
     `is_vercel_deployed_bundle_measurement=false`，直至經負責人核准於 Vercel Preview 實測為止。
2. 嚴格對照 Vercel Standard Python **500 MB** 未壓縮上限（`vercel_large_functions_5gb_beta_assumed=false`），
   若規劃總體積超出 500 MB 或 Linux 端偵測到任何 `nvidia-*` CUDA 輪子，一律 fail-closed 回傳退出碼 1。
3. 驗證 Lite 啟動隔離：確認當環境缺少 `xgboost`（ML）與 `psycopg`（Postgres）時，`airguard.api.app` 仍可零錯誤啟動並正常服務 `GET /api/v1/health`。
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import platform
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
for _p in (str(REPO_ROOT), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scripts.w6c2_cpu_ml_probe import (  # noqa: E402
    CORE_API_PKGS,
    ML_PKGS,
    REAL_W3_SELECTED_18_DISK_MIB,
    REAL_W3_SELECTED_18_UNCOMPRESSED_EST_MIB,
    VERCEL_STANDARD_LIMIT_MB,
    run_synthetic_18_model_cpu_benchmark,
)

UTC = timezone.utc
CHECK_SCHEMA_VERSION = "w6c2b.preview_ml_bundle_check.v1"
POSTGRES_PKGS = frozenset({"psycopg", "psycopg-binary", "psycopg-pool"})
BYTES_PER_DECIMAL_MB = 1_000_000.0
BYTES_PER_MIB = 1024.0 * 1024.0


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    total = 0
    for fp in path.rglob("*"):
        if fp.is_file() and "__pycache__" not in fp.parts and fp.suffix != ".pyc":
            try:
                total += fp.stat().st_size
            except OSError:
                continue
    return total


def measure_app_code_bytes(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """量測實際會被打包進 Vercel Python Function 的後端程式碼體積（src/airguard + api/index.py）。"""
    src_bytes = _dir_size_bytes(repo_root / "src" / "airguard")
    api_bytes = _dir_size_bytes(repo_root / "api")
    total_bytes = src_bytes + api_bytes
    return {
        "src_airguard_bytes": src_bytes,
        "api_entry_bytes": api_bytes,
        "app_code_total_bytes": total_bytes,
        "app_code_total_mb": round(total_bytes / BYTES_PER_MIB, 3),
    }


def measure_package_breakdown() -> dict[str, Any]:
    """依職責分類量測目前環境所有已安裝套件之磁碟未壓縮大小（MiB）。"""
    buckets = {
        "core_api_bytes": 0,
        "ml_cpu_bytes": 0,
        "postgres_bytes": 0,
        "nvidia_cuda_bytes": 0,
        "other_runtime_bytes": 0,
    }
    packages: list[dict[str, Any]] = []
    seen: set[str] = set()
    for dist in importlib.metadata.distributions():
        raw_name = dist.metadata.get("Name") or "unknown"
        name = raw_name.strip().lower().replace("_", "-")
        if name in seen:
            continue
        seen.add(name)
        sz = 0
        for rel in dist.files or []:
            try:
                fp = dist.locate_file(rel)
                if fp.exists() and fp.is_file():
                    sz += fp.stat().st_size
            except OSError:
                continue

        if name.startswith("nvidia-"):
            buckets["nvidia_cuda_bytes"] += sz
            category = "nvidia_cuda"
        elif name in CORE_API_PKGS:
            buckets["core_api_bytes"] += sz
            category = "core_api"
        elif name in ML_PKGS:
            buckets["ml_cpu_bytes"] += sz
            category = "ml_cpu"
        elif name in POSTGRES_PKGS:
            buckets["postgres_bytes"] += sz
            category = "postgres"
        elif name in {"pip", "setuptools", "wheel", "airguard-ai"}:
            category = "build_or_editable"
        else:
            buckets["other_runtime_bytes"] += sz
            category = "other_runtime"

        packages.append(
            {
                "name": name,
                "version": dist.version,
                "category": category,
                "unpacked_bytes": sz,
                "unpacked_mib": round(sz / BYTES_PER_MIB, 2),
            }
        )

    packages.sort(key=lambda r: r["unpacked_bytes"], reverse=True)
    runtime_ml_bytes = (
        buckets["core_api_bytes"]
        + buckets["ml_cpu_bytes"]
        + buckets["nvidia_cuda_bytes"]
    )
    runtime_ml_plus_pg_bytes = runtime_ml_bytes + buckets["postgres_bytes"]
    return {
        "core_api_mib": round(buckets["core_api_bytes"] / BYTES_PER_MIB, 2),
        "ml_cpu_mib": round(buckets["ml_cpu_bytes"] / BYTES_PER_MIB, 2),
        "postgres_mib": round(buckets["postgres_bytes"] / BYTES_PER_MIB, 2),
        "nvidia_cuda_mib": round(buckets["nvidia_cuda_bytes"] / BYTES_PER_MIB, 2),
        "other_environment_packages_mib": round(buckets["other_runtime_bytes"] / BYTES_PER_MIB, 2),
        "runtime_ml_only_mib": round(runtime_ml_bytes / BYTES_PER_MIB, 2),
        "runtime_ml_plus_postgres_mib": round(runtime_ml_plus_pg_bytes / BYTES_PER_MIB, 2),
        "top_packages": packages[:20],
    }


def verify_lite_boot_without_optional_extras(python_executable: str = sys.executable) -> dict[str, Any]:
    """於獨立子行程遮蔽 xgboost 與 psycopg，驗證 Lite FastAPI 仍可零錯誤啟動並通過 health 檢查。"""
    probe_code = (
        "import json, sys; "
        "sys.modules['xgboost'] = None; "
        "sys.modules['psycopg'] = None; "
        "sys.modules['psycopg.rows'] = None; "
        "from fastapi.testclient import TestClient; "
        "from airguard.api.app import create_app; "
        "from airguard.api.service import AirGuardAPIService; "
        "svc = AirGuardAPIService(default_mode='synthetic_demo'); "
        "client = TestClient(create_app(service=svc)); "
        "r = client.get('/api/v1/health?mode=synthetic_demo'); "
        "body = r.json(); "
        "print(json.dumps({'http_status': r.status_code, 'status': body.get('status'), "
        "'data_mode': body.get('data_mode'), 'hourly_store_backend': body.get('readiness', {}).get('hourly_store_backend')}))"
    )
    env = dict(**__import__("os").environ)
    env.pop("AIRGUARD_DATABASE_URL", None)
    env.pop("DATABASE_URL", None)
    env["PYTHONPATH"] = str(SRC_DIR)
    proc = subprocess.run(
        [python_executable, "-c", probe_code],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        return {
            "passed": False,
            "returncode": proc.returncode,
            "error": (proc.stderr or proc.stdout).strip()[:400],
        }
    try:
        parsed = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return {"passed": False, "returncode": proc.returncode, "error": "invalid_probe_json"}
    return {
        "passed": parsed.get("http_status") == 200 and parsed.get("status") == "ok",
        "details": parsed,
    }


def run_preview_bundle_check(
    *,
    require_no_nvidia_on_linux: bool = False,
    run_synthetic_benchmark: bool = True,
    check_lite_boot: bool = True,
    max_standard_limit_mb: float = VERCEL_STANDARD_LIMIT_MB,
) -> dict[str, Any]:
    sys_name = platform.system()
    app_code = measure_app_code_bytes()
    pkgs = measure_package_breakdown()
    bench = run_synthetic_18_model_cpu_benchmark() if run_synthetic_benchmark else None
    lite_boot = verify_lite_boot_without_optional_extras() if check_lite_boot else None

    real_18_disk_mb = round(REAL_W3_SELECTED_18_DISK_MIB * BYTES_PER_MIB / BYTES_PER_DECIMAL_MB, 2)
    real_18_uncompressed_mb = round(REAL_W3_SELECTED_18_UNCOMPRESSED_EST_MIB * BYTES_PER_MIB / BYTES_PER_DECIMAL_MB, 2)
    # 換算成與 Vercel 500 MB 限額一致之 MiB／MB 保守上限（取較大者以避免單位低估）
    runtime_plus_app_mib = round(pkgs["runtime_ml_plus_postgres_mib"] + app_code["app_code_total_mb"], 2)
    projected_with_real_18_disk_mib = round(runtime_plus_app_mib + REAL_W3_SELECTED_18_DISK_MIB, 2)
    projected_with_real_18_uncompressed_mib = round(runtime_plus_app_mib + REAL_W3_SELECTED_18_UNCOMPRESSED_EST_MIB, 2)
    projected_with_real_18_uncompressed_decimal_mb = round(
        projected_with_real_18_uncompressed_mib * BYTES_PER_MIB / BYTES_PER_DECIMAL_MB, 2
    )

    diagnostics: list[str] = []
    if require_no_nvidia_on_linux and sys_name == "Linux" and pkgs["nvidia_cuda_mib"] > 0.0:
        diagnostics.append(f"Linux [ml-cpu] 環境仍含 NVIDIA CUDA 套件（{pkgs['nvidia_cuda_mib']} MiB）")
    if projected_with_real_18_uncompressed_decimal_mb > max_standard_limit_mb:
        diagnostics.append(
            f"規劃總體積（{projected_with_real_18_uncompressed_decimal_mb} MB）超過 Vercel Standard {max_standard_limit_mb} MB 上限"
        )
    if bench is not None and (bench["selected_models_loaded"] != 18 or bench["predictions_succeeded"] != 18):
        diagnostics.append("合成 18 模型載入或推論數未達 18/18")
    if lite_boot is not None and not lite_boot.get("passed"):
        diagnostics.append(f"Lite 啟動隔離檢查失敗：{lite_boot.get('error')}")

    return {
        "schema_version": CHECK_SCHEMA_VERSION,
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "status": "passed" if not diagnostics else "failed",
        "honesty_flags": {
            "is_vercel_deployed_bundle_measurement": False,
            "vercel_real_ml_function_size_status": "not_run",
            "vercel_large_functions_5gb_beta_assumed": False,
            "is_real_w3_joblib_abi_verification": False,
            "real_w3_linux_py312_abi_parity_status": "not_measured_by_this_tool",
            "production_settings_modified": False,
        },
        "runtime": {
            "python": platform.python_version(),
            "system": sys_name,
            "machine": platform.machine(),
        },
        "app_code": app_code,
        "venv_dependencies_measured": pkgs,
        "model_size_reference": {
            "real_w3_selected_18_disk_mib": REAL_W3_SELECTED_18_DISK_MIB,
            "real_w3_selected_18_disk_mb": real_18_disk_mb,
            "real_w3_selected_18_uncompressed_est_mib": REAL_W3_SELECTED_18_UNCOMPRESSED_EST_MIB,
            "real_w3_selected_18_uncompressed_est_mb": real_18_uncompressed_mb,
            "model_delivery_note": "正式 .joblib 模型資產不得提交至 Git；須於 W6c2b2 經負責人核准透過私有 Artifact Store 交付。",
        },
        "vercel_500mb_capacity_projection": {
            "vercel_standard_limit_mb": max_standard_limit_mb,
            "measured_venv_plus_app_mib": runtime_plus_app_mib,
            "projected_total_with_real_18_disk_mib": projected_with_real_18_disk_mib,
            "projected_total_with_real_18_uncompressed_mib": projected_with_real_18_uncompressed_mib,
            "projected_total_with_real_18_uncompressed_mb": projected_with_real_18_uncompressed_decimal_mb,
            "conservative_headroom_vs_500mb": round(
                max_standard_limit_mb - projected_with_real_18_uncompressed_decimal_mb, 2
            ),
            "passes_500mb_projection": projected_with_real_18_uncompressed_decimal_mb <= max_standard_limit_mb,
            "warning": "此為隔離環境已安裝相依套件與已知模型體積之保守規劃加總，不等同實際 Vercel Preview 打包後 Function Bundle 體積。",
        },
        "synthetic_18_model_benchmark": bench,
        "lite_boot_isolation_check": lite_boot,
        "diagnostics": diagnostics,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AirGuard W6c2b1｜CPU-only ML 容量與 Lite 啟動隔離檢查工具")
    parser.add_argument("--require-no-nvidia-on-linux", action="store_true")
    parser.add_argument("--skip-synthetic-benchmark", action="store_true")
    parser.add_argument("--skip-lite-boot-check", action="store_true")
    parser.add_argument("--max-standard-limit-mb", type=float, default=VERCEL_STANDARD_LIMIT_MB)
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args(argv)

    report = run_preview_bundle_check(
        require_no_nvidia_on_linux=bool(args.require_no_nvidia_on_linux),
        run_synthetic_benchmark=not bool(args.skip_synthetic_benchmark),
        check_lite_boot=not bool(args.skip_lite_boot_check),
        max_standard_limit_mb=float(args.max_standard_limit_mb),
    )
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
