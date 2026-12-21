#!/usr/bin/env python3
"""W6c2b2a｜可重現 CPU-only ML Canary Build Manifest 與 Dry-Run 檢查工具（預設 dry-run / no-deploy）。

設計目的：
1. 驗證 `pyproject.toml` 預設 `[project].dependencies` 嚴格保持 Lite（絕不含 numpy/scipy/scikit-learn/xgboost/psycopg），
   保護既有 Vercel Lite Production 與 Preview 不受污染。
2. 校驗 `requirements.lock.txt` SHA256 並比對目前環境安裝套件之版本與鎖定檔完全一致，輸出每個套件之 `RECORD` 雜湊指紋。
3. 嚴格區分三層證據欄位，杜絕以 venv 體積或規劃推估冒充 Vercel 實際部署後 500 MB 實測：
   - `measured_isolated_venv`（隔離虛擬環境實測：`core_api`/`ml_cpu`/`postgres`/`nvidia_cuda`）
   - `estimated_projection`（加上已知真實 W3 18 檔體積之保守加總）
   - `vercel_deployed_canary_evidence`（須由負責人授權隔離部署後實填，未部署前固定為 `status="not_run"`、全部欄位 `null`）
4. **預設且僅支援 dry-run / no-deploy**：絕不呼叫任何 Vercel API、不建立新 Project、不修改環境變數、不上傳 `.joblib`。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
for _p in (str(REPO_ROOT), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scripts.w6c2b_preview_ml_bundle_check import (  # noqa: E402
    VERCEL_STANDARD_LIMIT_MB,
    run_preview_bundle_check,
)

UTC = timezone.utc
MANIFEST_SCHEMA_VERSION = "w6c2b2a.canary_build_manifest.v1"
FORBIDDEN_LITE_DEFAULT_DEPS = frozenset(
    {"numpy", "scipy", "scikit-learn", "joblib", "xgboost", "xgboost-cpu", "psycopg", "psycopg-binary", "nvidia-nccl-cu12"}
)
LOCK_LINE_RE = re.compile(r"^([A-Za-z0-9_.\-]+)==([^\s;]+)(?:\s*;\s*(.+))?$")


def check_pyproject_default_dependencies_lite(pyproject_path: Path | None = None) -> dict[str, Any]:
    """確保 pyproject.toml 預設 [project].dependencies 維持 Lite，避免合併後自動破壞既有 Vercel Lite Production。"""
    p = pyproject_path or (REPO_ROOT / "pyproject.toml")
    text = p.read_text(encoding="utf-8")
    try:
        import tomllib  # Python 3.11+

        parsed = tomllib.loads(text)
        default_deps = list(parsed.get("project", {}).get("dependencies") or [])
    except Exception:
        default_deps = []
        in_deps = False
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("dependencies") and "[" in s:
                in_deps = True
                continue
            if in_deps:
                if "]" in s:
                    break
                m = re.search(r'"([^"]+)"', s)
                if m:
                    default_deps.append(m.group(1))

    violations: list[str] = []
    parsed_names: list[str] = []
    for spec in default_deps:
        pkg = re.split(r"[<>=!~;\[\s]", str(spec), maxsplit=1)[0].strip().lower().replace("_", "-")
        parsed_names.append(pkg)
        if pkg in FORBIDDEN_LITE_DEFAULT_DEPS or pkg.startswith("nvidia-"):
            violations.append(pkg)

    return {
        "lite_default_preserved": len(violations) == 0,
        "default_dependencies": parsed_names,
        "forbidden_heavy_deps_found": violations,
    }


def parse_lockfile_pins(lockfile_path: Path | None = None) -> tuple[str, dict[str, list[str]]]:
    p = lockfile_path or (REPO_ROOT / "requirements.lock.txt")
    raw_bytes = p.read_bytes()
    lock_sha = hashlib.sha256(raw_bytes).hexdigest()
    pins: dict[str, list[str]] = {}
    for line in raw_bytes.decode("utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = LOCK_LINE_RE.match(s)
        if m:
            name = m.group(1).strip().lower().replace("_", "-")
            ver = m.group(2).strip()
            pins.setdefault(name, []).append(ver)
    return lock_sha, pins


def collect_wheel_inventory_and_lock_audit(lockfile_path: Path | None = None) -> dict[str, Any]:
    lock_sha, pins = parse_lockfile_pins(lockfile_path)
    inventory: list[dict[str, Any]] = []
    lock_mismatches: list[dict[str, Any]] = []
    seen: set[str] = set()

    for dist in importlib.metadata.distributions():
        raw_name = dist.metadata.get("Name") or "unknown"
        name = raw_name.strip().lower().replace("_", "-")
        if name in seen or name not in pins:
            continue
        seen.add(name)
        allowed_vers = pins[name]
        matched = dist.version in allowed_vers
        record_text = dist.read_text("RECORD") or ""
        record_sha = hashlib.sha256(record_text.encode("utf-8")).hexdigest()[:16] if record_text else None
        entry = {
            "name": name,
            "installed_version": dist.version,
            "locked_versions": allowed_vers,
            "lock_matched": matched,
            "record_sha256_prefix": record_sha,
        }
        inventory.append(entry)
        if not matched:
            lock_mismatches.append(entry)

    inventory.sort(key=lambda x: x["name"])
    return {
        "requirements_lock_sha256": lock_sha,
        "locked_packages_checked": len(inventory),
        "lock_mismatches": lock_mismatches,
        "all_checked_packages_match_lock": len(lock_mismatches) == 0,
        "packages": inventory,
    }


def build_canary_manifest(
    *,
    require_no_nvidia_on_linux: bool = False,
    run_synthetic_benchmark: bool = True,
    check_lite_boot: bool = True,
    max_standard_limit_mb: float = VERCEL_STANDARD_LIMIT_MB,
    max_cold_load_ms: float = 10000.0,
    max_peak_rss_mib: float = 1500.0,
) -> dict[str, Any]:
    lite_check = check_pyproject_default_dependencies_lite()
    lock_audit = collect_wheel_inventory_and_lock_audit()
    bundle_probe = run_preview_bundle_check(
        require_no_nvidia_on_linux=require_no_nvidia_on_linux,
        run_synthetic_benchmark=run_synthetic_benchmark,
        check_lite_boot=check_lite_boot,
        max_standard_limit_mb=max_standard_limit_mb,
    )

    diagnostics: list[str] = list(bundle_probe.get("diagnostics") or [])
    if not lite_check["lite_default_preserved"]:
        diagnostics.append(f"pyproject_default_deps_polluted:{lite_check['forbidden_heavy_deps_found']}")
    if not lock_audit["all_checked_packages_match_lock"]:
        diagnostics.append(f"lockfile_version_mismatch:{[m['name'] for m in lock_audit['lock_mismatches']]}")

    bench = bundle_probe.get("synthetic_18_model_benchmark")
    if isinstance(bench, dict):
        if bench.get("cold_load_ms") is not None and float(bench["cold_load_ms"]) > max_cold_load_ms:
            diagnostics.append(f"cold_load_exceeds_budget:{bench['cold_load_ms']}ms>{max_cold_load_ms}ms")
        if bench.get("peak_rss_mib") is not None and float(bench["peak_rss_mib"]) > max_peak_rss_mib:
            diagnostics.append(f"peak_rss_exceeds_budget:{bench['peak_rss_mib']}MiB>{max_peak_rss_mib}MiB")

    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "mode": "dry_run_no_deploy",
        "status": "passed" if not diagnostics else "failed",
        "authorization_guards": {
            "dry_run_only": True,
            "vercel_api_called": False,
            "production_settings_modified": False,
            "private_models_uploaded": False,
            "requires_owner_written_approval_for_canary_deploy": True,
        },
        "lite_production_protection": lite_check,
        "requirements_lock_audit": lock_audit,
        "runtime": bundle_probe["runtime"],
        "measured_isolated_venv": {
            "app_code": bundle_probe["app_code"],
            "dependencies": bundle_probe["venv_dependencies_measured"],
            "synthetic_18_model_benchmark": bench,
            "lite_boot_isolation_check": bundle_probe.get("lite_boot_isolation_check"),
        },
        "estimated_projection": {
            "model_size_reference": bundle_probe["model_size_reference"],
            "vercel_500mb_capacity_projection": bundle_probe["vercel_500mb_capacity_projection"],
            "warning": "隔離 venv 體積與模型加總僅為預檢估算，絕不可冒充 Vercel 實際部署後之 Serverless Function 未壓縮體積。",
        },
        "vercel_deployed_canary_evidence": {
            "status": "not_run",
            "is_vercel_deployed_bundle_measurement": False,
            "vercel_large_functions_5gb_beta_assumed": False,
            "canary_project_name": None,
            "deployment_id": None,
            "build_log_uncompressed_mb": None,
            "measured_cold_start_ms": None,
            "measured_peak_rss_mib": None,
            "measured_timeout_margin_sec": None,
            "owner_approval_issue_ref": None,
        },
        "diagnostics": diagnostics,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AirGuard W6c2b2a｜CPU-only ML Canary Build Manifest（預設 dry-run / no-deploy）")
    parser.add_argument("--require-no-nvidia-on-linux", action="store_true")
    parser.add_argument("--skip-synthetic-benchmark", action="store_true")
    parser.add_argument("--skip-lite-boot-check", action="store_true")
    parser.add_argument("--max-standard-limit-mb", type=float, default=VERCEL_STANDARD_LIMIT_MB)
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args(argv)

    manifest = build_canary_manifest(
        require_no_nvidia_on_linux=bool(args.require_no_nvidia_on_linux),
        run_synthetic_benchmark=not bool(args.skip_synthetic_benchmark),
        check_lite_boot=not bool(args.skip_lite_boot_check),
        max_standard_limit_mb=float(args.max_standard_limit_mb),
    )
    text = json.dumps(manifest, ensure_ascii=False, indent=2)
    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if manifest["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
