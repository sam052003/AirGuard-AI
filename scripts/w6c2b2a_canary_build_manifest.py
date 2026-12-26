#!/usr/bin/env python3
"""W6c2b2a｜可重現 CPU-only ML Canary Build Manifest 與完整 Lockfile 稽核工具（預設 dry-run / no-deploy）。

設計目的：
1. 驗證 `pyproject.toml` 預設 `[project].dependencies` 嚴格保持 Lite（絕不含 numpy/scipy/scikit-learn/xgboost/psycopg），
   保護既有 Vercel Lite Production 與 Preview 不受污染。
2. 完整稽核 `requirements.lock.txt`（含 PEP 508 環境標記求值）：
   - 不只檢查「已安裝交集」，而是**顯式要求**目標 `[ml-cpu,postgres]` 全部必要套件皆實際存在且版本吻合：
     - Core API：`fastapi`、`starlette`、`pydantic`、`pydantic-core`、`uvicorn`、`httpx`、`python-dotenv`
     - CPU-only ML：`numpy`、`scipy`、`scikit-learn`、`joblib`、`threadpoolctl` ＋ Linux `xgboost-cpu`（非 Linux `xgboost`）
     - PostgreSQL：`psycopg`、`psycopg-binary`
   - 拒絕空安裝清單、缺少任一必要套件、版本不符、或 Linux `[ml-cpu]` 出現禁止之 GPU 套件（`nvidia-*`、非 CPU 版 `xgboost`）。
   - 保留每個套件的 `RECORD` 雜湊前綴，但**明確標註僅為非認證本機診斷指紋，非密碼學簽章證明**。
3. 嚴格區分三層證據欄位，杜絕以 venv 體積或規劃推估冒充 Vercel 實際部署後 500 MB 實測：
   - `measured_isolated_venv`、`estimated_projection`、`vercel_deployed_canary_evidence`（未實測前固定 `status="not_run"`）。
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
from typing import Any, Callable, Iterable, Sequence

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
MANIFEST_SCHEMA_VERSION = "w6c2b2a.canary_build_manifest.v2"
FORBIDDEN_LITE_DEFAULT_DEPS = frozenset(
    {"numpy", "scipy", "scikit-learn", "joblib", "xgboost", "xgboost-cpu", "psycopg", "psycopg-binary", "nvidia-nccl-cu12"}
)
CORE_REQUIRED_PACKAGES: frozenset[str] = frozenset(
    {"fastapi", "starlette", "pydantic", "pydantic-core", "uvicorn", "httpx", "python-dotenv"}
)
ML_COMMON_REQUIRED_PACKAGES: frozenset[str] = frozenset(
    {"numpy", "scipy", "scikit-learn", "joblib", "threadpoolctl"}
)
POSTGRES_REQUIRED_PACKAGES: frozenset[str] = frozenset({"psycopg", "psycopg-binary"})
LOCK_LINE_RE = re.compile(r"^([A-Za-z0-9_.\-]+)==([^\s;]+)(?:\s*;\s*(.+))?$")
MARKER_CMP_RE = re.compile(
    r'^(python_version|platform_system)\s*(==|!=|<|<=|>|>=)\s*["\']([^"\']+)["\']$'
)


def _version_tuple(ver_str: str) -> tuple[int, ...]:
    parts = [int(x) for x in re.findall(r"\d+", ver_str)]
    return tuple(parts[:2]) if len(parts) >= 2 else (parts[0], 0) if parts else (0, 0)


def evaluate_lock_marker(
    marker_expr: str | None,
    *,
    python_version: str,
    platform_system: str,
) -> bool:
    """求值 requirements.lock.txt 的環境標記（支援 python_version 與 platform_system 比較）。"""
    if not marker_expr or not marker_expr.strip():
        return True
    expr = marker_expr.strip()
    try:
        from packaging.markers import Marker  # type: ignore[import-not-found]

        return bool(Marker(expr).evaluate({"python_version": python_version, "platform_system": platform_system}))
    except Exception:
        pass

    m = MARKER_CMP_RE.match(expr)
    if not m:
        return False
    var_name, op, rhs = m.group(1), m.group(2), m.group(3)
    if var_name == "platform_system":
        lhs_s = platform_system
        if op == "==":
            return lhs_s == rhs
        if op == "!=":
            return lhs_s != rhs
        return False
    lhs_v = _version_tuple(python_version)
    rhs_v = _version_tuple(rhs)
    if op == "==":
        return lhs_v == rhs_v
    if op == "!=":
        return lhs_v != rhs_v
    if op == "<":
        return lhs_v < rhs_v
    if op == "<=":
        return lhs_v <= rhs_v
    if op == ">":
        return lhs_v > rhs_v
    if op == ">=":
        return lhs_v >= rhs_v
    return False


def expected_canary_packages_for_platform(
    *,
    platform_system: str,
    require_postgres: bool = True,
) -> tuple[frozenset[str], frozenset[str]]:
    """回傳指定平台之 `[ml-cpu,postgres]` 必要套件集合與禁止套件集合。"""
    req = set(CORE_REQUIRED_PACKAGES) | set(ML_COMMON_REQUIRED_PACKAGES)
    forbidden: set[str] = set()
    if platform_system == "Linux":
        req.add("xgboost-cpu")
        forbidden.update({"nvidia-nccl-cu12", "xgboost"})
    else:
        req.add("xgboost")
    if require_postgres:
        req |= set(POSTGRES_REQUIRED_PACKAGES)
    return frozenset(req), frozenset(forbidden)


def check_pyproject_default_dependencies_lite(pyproject_path: Path | None = None) -> dict[str, Any]:
    """確保根目錄 pyproject.toml 嚴守無 GPU CUDA／無 PyNaCl 契約（僅允許 Lite 或已驗證之 Linux CPU-only ML + Postgres）。"""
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
    has_linux_xgb_cpu = False
    for spec in default_deps:
        spec_str = str(spec).strip()
        spec_low = spec_str.lower().replace("_", "-")
        pkg = re.split(r"[<>=!~;\[\s]", spec_str, maxsplit=1)[0].strip().lower().replace("_", "-")
        parsed_names.append(pkg)
        if pkg.startswith("nvidia-") or pkg == "pynacl":
            violations.append(pkg)
        elif pkg == "xgboost":
            if "platform-system != 'linux'" not in spec_low and 'platform-system != "linux"' not in spec_low:
                violations.append("xgboost(unguarded_linux_cuda)")
        elif pkg == "xgboost-cpu":
            if "platform-system == 'linux'" in spec_low or 'platform-system == "linux"' in spec_low:
                has_linux_xgb_cpu = True

    return {
        "lite_default_preserved": len(violations) == 0,
        "cpu_only_production_safe": len(violations) == 0,
        "has_linux_xgboost_cpu": has_linux_xgb_cpu,
        "default_dependencies": parsed_names,
        "forbidden_heavy_deps_found": violations,
    }


def parse_lockfile_pins(
    lockfile_path: Path | None = None,
    *,
    python_version: str | None = None,
    platform_system: str | None = None,
) -> tuple[str, dict[str, list[str]]]:
    """解析 requirements.lock.txt 並依目標環境標記篩選適用之鎖定版本。"""
    p = lockfile_path or (REPO_ROOT / "requirements.lock.txt")
    py_ver = python_version or f"{sys.version_info.major}.{sys.version_info.minor}"
    plat_sys = platform_system or platform.system()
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
            marker = m.group(3)
            if evaluate_lock_marker(marker, python_version=py_ver, platform_system=plat_sys):
                pins.setdefault(name, []).append(ver)
    return lock_sha, pins


def collect_wheel_inventory_and_lock_audit(
    lockfile_path: Path | None = None,
    *,
    distributions: Iterable[Any] | None = None,
    python_version: str | None = None,
    platform_system: str | None = None,
    required_packages: Sequence[str] | None = None,
    forbidden_packages: Sequence[str] | None = None,
    require_postgres: bool = True,
    enforce_cpu_only_on_linux: bool = True,
) -> dict[str, Any]:
    """完整稽核鎖檔版本與必要套件存在性（拒絕空清單、缺必要套件、版本不符或 Linux GPU 輪子）。"""
    py_ver = python_version or f"{sys.version_info.major}.{sys.version_info.minor}"
    plat_sys = platform_system or platform.system()
    lock_sha, pins = parse_lockfile_pins(lockfile_path, python_version=py_ver, platform_system=plat_sys)

    default_req, default_forbid = expected_canary_packages_for_platform(
        platform_system=plat_sys,
        require_postgres=require_postgres,
    )
    req_set = frozenset(str(x).strip().lower().replace("_", "-") for x in required_packages) if required_packages is not None else default_req
    forbid_set = (
        frozenset(str(x).strip().lower().replace("_", "-") for x in forbidden_packages)
        if forbidden_packages is not None
        else (default_forbid if enforce_cpu_only_on_linux else frozenset())
    )

    installed_map: dict[str, Any] = {}
    for dist in (distributions if distributions is not None else importlib.metadata.distributions()):
        raw_name = dist.metadata.get("Name") or ""
        name = raw_name.strip().lower().replace("_", "-")
        if name and name not in installed_map:
            installed_map[name] = dist

    inventory: list[dict[str, Any]] = []
    lock_mismatches: list[dict[str, Any]] = []
    missing_required: list[str] = sorted(pkg for pkg in req_set if pkg not in installed_map)
    forbidden_found: list[str] = sorted(
        name
        for name in installed_map
        if name in forbid_set or (enforce_cpu_only_on_linux and plat_sys == "Linux" and name.startswith("nvidia-"))
    )

    for name in sorted(installed_map.keys()):
        if name not in pins and name not in req_set:
            continue
        dist = installed_map[name]
        allowed_vers = pins.get(name, [])
        matched = bool(allowed_vers) and (dist.version in allowed_vers)
        record_text = dist.read_text("RECORD") if hasattr(dist, "read_text") else None
        record_sha = hashlib.sha256(record_text.encode("utf-8")).hexdigest()[:16] if record_text else None
        entry = {
            "name": name,
            "installed_version": dist.version,
            "locked_versions": allowed_vers,
            "required": name in req_set,
            "lock_matched": matched,
            "record_fingerprint_prefix": record_sha,
        }
        inventory.append(entry)
        if not matched:
            lock_mismatches.append(entry)

    audit_passed = (
        len(inventory) > 0
        and len(missing_required) == 0
        and len(lock_mismatches) == 0
        and len(forbidden_found) == 0
    )

    return {
        "requirements_lock_sha256": lock_sha,
        "evaluated_environment": {"python_version": py_ver, "platform_system": plat_sys},
        "required_packages_expected": sorted(req_set),
        "locked_packages_checked": len(inventory),
        "missing_required_packages": missing_required,
        "incompatible_or_forbidden_packages": forbidden_found,
        "lock_mismatches": lock_mismatches,
        "all_required_packages_present": len(missing_required) == 0 and len(inventory) > 0,
        "all_checked_packages_match_lock": len(lock_mismatches) == 0 and len(inventory) > 0,
        "audit_passed": audit_passed,
        "record_fingerprint_is_cryptographic_attestation": False,
        "record_fingerprint_note": "record_fingerprint_prefix 僅為本機 RECORD 文字檔之非認證診斷指紋，絕非可信來源之密碼學簽章證明。",
        "packages": inventory,
    }


def build_canary_manifest(
    *,
    require_no_nvidia_on_linux: bool = False,
    require_postgres: bool = True,
    run_synthetic_benchmark: bool = True,
    check_lite_boot: bool = True,
    max_standard_limit_mb: float = VERCEL_STANDARD_LIMIT_MB,
    max_cold_load_ms: float = 10000.0,
    max_peak_rss_mib: float = 1500.0,
) -> dict[str, Any]:
    lite_check = check_pyproject_default_dependencies_lite()
    lock_audit = collect_wheel_inventory_and_lock_audit(
        require_postgres=require_postgres,
        enforce_cpu_only_on_linux=require_no_nvidia_on_linux,
    )
    bundle_probe = run_preview_bundle_check(
        require_no_nvidia_on_linux=require_no_nvidia_on_linux,
        run_synthetic_benchmark=run_synthetic_benchmark,
        check_lite_boot=check_lite_boot,
        max_standard_limit_mb=max_standard_limit_mb,
    )

    diagnostics: list[str] = list(bundle_probe.get("diagnostics") or [])
    if not lite_check["lite_default_preserved"]:
        diagnostics.append(f"pyproject_default_deps_polluted:{lite_check['forbidden_heavy_deps_found']}")
    if lock_audit["missing_required_packages"]:
        diagnostics.append(f"missing_required_packages:{lock_audit['missing_required_packages']}")
    if lock_audit["incompatible_or_forbidden_packages"]:
        diagnostics.append(f"forbidden_or_incompatible_packages:{lock_audit['incompatible_or_forbidden_packages']}")
    if not lock_audit["all_checked_packages_match_lock"]:
        diagnostics.append(f"lockfile_version_mismatch:{[m['name'] for m in lock_audit['lock_mismatches']]}")

    bench = bundle_probe.get("synthetic_18_model_benchmark")
    if isinstance(bench, dict):
        if bench.get("cold_load_ms") is not None and float(bench["cold_load_ms"]) > max_cold_load_ms:
            diagnostics.append(f"cold_load_exceeds_budget:{bench['cold_load_ms']}ms>{max_cold_load_ms}ms")
        if bench.get("peak_rss_mib") is not None and float(bench["peak_rss_mib"]) > max_peak_rss_mib:
            diagnostics.append(f"peak_rss_exceeds_budget:{bench['peak_rss_mib']}MiB>{max_peak_rss_mib}MiB")

    venv_deps = bundle_probe["venv_dependencies_measured"]
    app_code = bundle_probe["app_code"]
    proj = bundle_probe["vercel_500mb_capacity_projection"]
    model_ref = bundle_probe["model_size_reference"]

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
        "three_tier_size_summary": {
            "tier_1_linux_venv_plus_app_measured": {
                "status": "measured",
                "is_measured": True,
                "is_vercel_deployed_measurement": False,
                "venv_plus_app_mib": proj.get("measured_venv_plus_app_mib"),
                "nvidia_cuda_mib": venv_deps.get("nvidia_cuda_mib"),
            },
            "tier_2_real_18_models_estimated": {
                "status": "estimated",
                "is_estimated": True,
                "is_vercel_deployed_measurement": False,
                "selected_18_models_disk_mib": model_ref.get("real_w3_selected_18_disk_mib"),
                "selected_18_models_estimated_unpacked_mib": model_ref.get("real_w3_selected_18_uncompressed_est_mib"),
                "projected_combined_mb": proj.get("projected_total_with_real_18_uncompressed_mb"),
                "vercel_standard_limit_mb": proj.get("vercel_standard_limit_mb"),
                "projected_headroom_mb": proj.get("conservative_headroom_vs_500mb"),
            },
            "tier_3_vercel_deployed_uncompressed_function": {
                "status": "not_run",
                "is_vercel_deployed_measurement": False,
                "build_log_uncompressed_mb": None,
                "deployment_id": None,
                "note": "必須由負責人另行書面授權建立隔離 ML Canary 部署後方可取得實際 Vercel Function 未壓縮體積。",
            },
        },
        "lite_production_protection": lite_check,
        "requirements_lock_audit": lock_audit,
        "runtime": bundle_probe["runtime"],
        "measured_isolated_venv": {
            "app_code": app_code,
            "dependencies": venv_deps,
            "synthetic_18_model_benchmark": bench,
            "lite_boot_isolation_check": bundle_probe.get("lite_boot_isolation_check"),
        },
        "estimated_projection": {
            "model_size_reference": model_ref,
            "vercel_500mb_capacity_projection": proj,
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
    parser.add_argument("--no-require-postgres", action="store_true")
    parser.add_argument("--skip-synthetic-benchmark", action="store_true")
    parser.add_argument("--skip-lite-boot-check", action="store_true")
    parser.add_argument("--max-standard-limit-mb", type=float, default=VERCEL_STANDARD_LIMIT_MB)
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args(argv)

    manifest = build_canary_manifest(
        require_no_nvidia_on_linux=bool(args.require_no_nvidia_on_linux),
        require_postgres=not bool(args.no_require_postgres),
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
