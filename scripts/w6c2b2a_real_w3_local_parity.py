#!/usr/bin/env python3
"""W6c2b2a｜真實 W3 18 模型本機 Linux x86_64 Python 3.12 ABI Parity 探測與安全包裝工具。

安全與誠實邊界：
1. **唯讀偵測、絕不提權或修改 OS**：僅偵測本機是否已存在可用的 `docker`、`podman`、`wsl`（已安裝發行版）
   或原生 Linux Python 3.12；絕不執行 `wsl --install`、安裝系統元件或請求系統管理員權限。
2. **零敏感路徑與零模型外洩**：公開摘要報告僅保留安全數值指標、SHA256、版本與 `passed`/`failed`/`blocked` 狀態，
   強制過濾並阻擋任何本機絕對路徑（Windows `C:\\Users\\...`、POSIX `/home/...`、`/Users/...`）、連線密碼或環境變數值。
3. **強制外部鎖定與誠實門檻**：非合成封包強制核對負責人核准之 source／selected Manifest SHA256、模型版本、
   42 維 `w3.features.v1`、臺中六站（`28,29,30,31,32,88`）× `1/3/6h` ＝ 18 組、`abs_tol`/`rel_tol <= 1e-4`
   與 Linux 端零 NVIDIA CUDA（`xgboost-cpu`）。Linux 不可用時誠實回傳 `blocked`（退出碼 2），絕不冒充通過。
"""
from __future__ import annotations

import argparse
import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
for _p in (str(REPO_ROOT), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scripts.w6c2_model_linux_parity import (  # noqa: E402
    DEFAULT_ABS_TOL_UG_M3,
    DEFAULT_REL_TOL,
    OFFICIAL_TAICHUNG_STATIONS,
    run_export_and_baseline,
    run_verify_parity,
)

UTC = timezone.utc
WRAPPER_SCHEMA_VERSION = "w6c2b2a.real_w3_local_parity.v1"
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
SENSITIVE_LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("windows_user_path", re.compile(r"[A-Za-z]:\\Users\\[^\s\"']+", re.IGNORECASE)),
    ("windows_drive_path", re.compile(r"[A-Za-z]:\\(?:Windows|Program Files|Temp|tmp)\\[^\s\"']+", re.IGNORECASE)),
    ("posix_home_path", re.compile(r"(?:/home/|/Users/)[^\s\"']+")),
    ("db_password_url", re.compile(r"postgres(?:ql)?://[^:\s]+:[^@\s]+@", re.IGNORECASE)),
    ("secret_assignment", re.compile(r"(?:MOENV_API_KEY|AIRGUARD_LLM_API_KEY|AIRGUARD_DATABASE_URL)\s*=\s*\S+")),
)


def _decode_command_output(raw: bytes) -> str:
    if not raw:
        return ""
    if b"\x00" in raw:
        try:
            return raw.decode("utf-16-le", errors="replace").strip()
        except Exception:
            pass
    return raw.decode("utf-8", errors="replace").strip()


def probe_local_linux_runtime(
    *,
    which_fn: Callable[[str], str | None] | None = None,
    run_fn: Callable[..., Any] | None = None,
    system_name: str | None = None,
    python_version_tuple: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """唯讀偵測本機可用之 Linux Python 3.12 執行後端（絕不安裝、絕不提權、絕不輸出本機絕對路徑）。"""
    which = which_fn or shutil.which
    runner = run_fn or subprocess.run
    sys_name = system_name or platform.system()
    py_ver = python_version_tuple or (sys.version_info.major, sys.version_info.minor)

    backends: list[str] = []
    checks: dict[str, dict[str, Any]] = {}

    # 1) 原生 Linux Python 3.12
    native_ok = sys_name == "Linux" and py_ver == (3, 12)
    checks["native_linux_py312"] = {
        "available": native_ok,
        "reason": "ok" if native_ok else f"host_is_{sys_name.lower()}_py{py_ver[0]}.{py_ver[1]}",
    }
    if native_ok:
        backends.append("native_linux_py312")

    # 2) Docker（唯讀 docker version）
    if which("docker"):
        try:
            r = runner(["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"], capture_output=True, timeout=8, check=False)
            out = _decode_command_output(r.stdout if isinstance(r.stdout, bytes) else str(r.stdout or "").encode("utf-8"))
            docker_ok = r.returncode == 0 and "linux" in out.lower()
            checks["docker"] = {
                "installed": True,
                "available": docker_ok,
                "server_platform": out[:40] if docker_ok else None,
                "reason": "ok" if docker_ok else "docker_daemon_not_ready_or_non_linux",
            }
            if docker_ok:
                backends.append("docker")
        except Exception:
            checks["docker"] = {"installed": True, "available": False, "reason": "docker_probe_failed"}
    else:
        checks["docker"] = {"installed": False, "available": False, "reason": "binary_not_found"}

    # 3) Podman（唯讀 podman version）
    if which("podman"):
        try:
            r = runner(["podman", "version", "--format", "{{.Version}}"], capture_output=True, timeout=8, check=False)
            podman_ok = r.returncode == 0
            checks["podman"] = {
                "installed": True,
                "available": podman_ok,
                "reason": "ok" if podman_ok else "podman_not_ready",
            }
            if podman_ok:
                backends.append("podman")
        except Exception:
            checks["podman"] = {"installed": True, "available": False, "reason": "podman_probe_failed"}
    else:
        checks["podman"] = {"installed": False, "available": False, "reason": "binary_not_found"}

    # 4) WSL2（僅於 Windows 執行唯讀 wsl --list --verbose；絕不執行 wsl --install）
    if sys_name == "Windows" and which("wsl"):
        try:
            r = runner(["wsl", "--list", "--verbose"], capture_output=True, timeout=8, check=False)
            out = _decode_command_output(r.stdout if isinstance(r.stdout, bytes) else str(r.stdout or "").encode("utf-8"))
            # 解析非表頭、非空之已安裝發行版名稱（只保留安全發行版數量，不回傳敏感內容）
            lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
            distros = [ln for ln in lines[1:] if not ln.lower().startswith("windows")] if len(lines) >= 2 else []
            wsl_ok = r.returncode == 0 and len(distros) > 0
            checks["wsl2"] = {
                "stub_present": True,
                "available": wsl_ok,
                "distro_count": len(distros) if wsl_ok else 0,
                "reason": "ok" if wsl_ok else "no_wsl_distro_installed",
            }
            if wsl_ok:
                backends.append("wsl2")
        except Exception:
            checks["wsl2"] = {"stub_present": True, "available": False, "reason": "wsl_probe_failed"}
    else:
        checks["wsl2"] = {
            "stub_present": False,
            "available": False,
            "reason": "not_applicable_on_non_windows" if sys_name != "Windows" else "binary_not_found",
        }

    return {
        "host_system": sys_name,
        "host_python": f"{py_ver[0]}.{py_ver[1]}",
        "linux_runtime_available": len(backends) > 0,
        "available_backends": backends,
        "checks": checks,
        "os_modified": False,
    }


def assert_no_sensitive_paths_or_secrets(text: str) -> list[str]:
    """掃描公開輸出字串，確認不含任何 Windows／POSIX 使用者絕對路徑、資料庫密碼或金鑰指派。"""
    findings: list[str] = []
    for label, pattern in SENSITIVE_LEAK_PATTERNS:
        if pattern.search(text):
            findings.append(label)
    return findings


def sanitize_parity_report(
    raw_verify_report: Mapping[str, Any],
    *,
    linux_probe: Mapping[str, Any],
    source_manifest_sha256: str | None = None,
    expected_selected_manifest_sha256: str | None = None,
    expected_model_version: str | None = None,
    nvidia_cuda_mib: float | None = None,
) -> dict[str, Any]:
    """將底層 verify_parity 輸出過濾為零絕對路徑、零私有資料樣本之可安全公開摘要報告。"""
    is_synth = bool(raw_verify_report.get("is_synthetic_bundle", False))
    raw_status = str(raw_verify_report.get("status") or "failed")
    diagnostics: list[str] = []

    # 檢核 Linux 環境零 NVIDIA CUDA（必須使用 CPU-only xgboost-cpu）
    if nvidia_cuda_mib is not None and nvidia_cuda_mib > 0.0:
        diagnostics.append(f"linux_cuda_wheel_detected:{nvidia_cuda_mib:.2f}_mib")

    # 檢核模型版本外部鎖定
    actual_mv = str(raw_verify_report.get("model_version") or "").strip()
    if expected_model_version and actual_mv != expected_model_version:
        diagnostics.append(f"model_version_mismatch:expected={expected_model_version},actual={actual_mv}")

    # 檢核 selected manifest SHA256 外部鎖定
    actual_sel_sha = str(raw_verify_report.get("selected_manifest_sha256") or "").strip().lower()
    if expected_selected_manifest_sha256 and actual_sel_sha != expected_selected_manifest_sha256.strip().lower():
        diagnostics.append("selected_manifest_sha256_mismatch")

    # 非合成封包強制核對臺中六站 18/18
    raw_pairs = raw_verify_report.get("comparisons") or []
    seen_stations: set[str] = set()
    per_pair_summary: list[dict[str, Any]] = []
    max_abs = 0.0
    max_rel = 0.0
    for item in raw_pairs:
        if not isinstance(item, Mapping):
            continue
        sid = str(item.get("station_id") or "")
        seen_stations.add(sid)
        ad = float(item.get("abs_diff_ug_m3") or 0.0)
        rd = float(item.get("rel_diff") or 0.0)
        max_abs = max(max_abs, ad)
        max_rel = max(max_rel, rd)
        per_pair_summary.append(
            {
                "station_id": sid,
                "horizon_h": int(item.get("horizon_h") or 0),
                "model_name": str(item.get("model_name") or "unknown"),
                "abs_diff_ug_m3": round(ad, 8),
                "rel_diff": round(rd, 8),
                "within_tolerance": bool(item.get("within_tolerance", False)),
            }
        )

    if not is_synth:
        if seen_stations != set(OFFICIAL_TAICHUNG_STATIONS) or len(per_pair_summary) != 18:
            diagnostics.append(f"incomplete_taichung6_coverage:stations={sorted(seen_stations)},pairs={len(per_pair_summary)}")

    # 清理底層 diagnostics，移除任何潛在路徑字元
    for d in raw_verify_report.get("diagnostics") or []:
        clean_d = str(d)
        if assert_no_sensitive_paths_or_secrets(clean_d):
            diagnostics.append("redacted_path_diagnostic")
        else:
            diagnostics.append(clean_d)

    if raw_status == "blocked" and not diagnostics:
        final_status = "blocked"
    elif raw_status == "passed" and not diagnostics and not is_synth and bool(raw_verify_report.get("linux_py312_verified")):
        final_status = "passed"
    elif raw_status == "passed" and not diagnostics and is_synth:
        final_status = "passed"
    elif raw_status == "blocked":
        final_status = "blocked"
    else:
        final_status = "failed"

    # 嚴格誠實規則：合成封包永不可將 real_w3_linux_py312_abi_parity 標記為 passed
    if is_synth:
        real_gate = "not_applicable_synthetic_fixture"
    elif final_status == "passed" and bool(raw_verify_report.get("linux_py312_verified")):
        real_gate = "passed"
    elif final_status == "blocked":
        real_gate = "blocked"
    else:
        real_gate = "failed"

    runtime_info = raw_verify_report.get("runtime") if isinstance(raw_verify_report.get("runtime"), Mapping) else {}
    perf_info = raw_verify_report.get("performance") if isinstance(raw_verify_report.get("performance"), Mapping) else {}

    report: dict[str, Any] = {
        "schema_version": WRAPPER_SCHEMA_VERSION,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "status": final_status,
        "real_w3_linux_py312_abi_parity": real_gate,
        "is_synthetic_bundle": is_synth,
        "linux_py312_verified": bool(raw_verify_report.get("linux_py312_verified")) and (not is_synth) and final_status == "passed",
        "linux_runtime_probe": dict(linux_probe),
        "model_version": actual_mv or None,
        "source_manifest_sha256": source_manifest_sha256,
        "selected_manifest_sha256": actual_sel_sha or None,
        "split_manifest_sha256": raw_verify_report.get("split_manifest_sha256"),
        "feature_schema_version": raw_verify_report.get("feature_schema_version"),
        "verified_station_ids": sorted(seen_stations),
        "verified_pairs_count": len(per_pair_summary),
        "tolerances": {"abs_tol_ug_m3": DEFAULT_ABS_TOL_UG_M3, "rel_tol": DEFAULT_REL_TOL},
        "max_abs_diff_ug_m3": round(max_abs, 8),
        "max_rel_diff": round(max_rel, 8),
        "linux_runtime_versions": {
            "system": runtime_info.get("system"),
            "machine": runtime_info.get("machine"),
            "python": runtime_info.get("python"),
            "packages": runtime_info.get("packages"),
            "nvidia_cuda_mib": nvidia_cuda_mib,
        },
        "performance": {
            "cold_load_ms": perf_info.get("cold_load_ms"),
            "per_station_infer_ms_avg": perf_info.get("per_station_infer_ms_avg"),
            "peak_rss_mib": perf_info.get("peak_rss_mib"),
        },
        "per_pair_summary": per_pair_summary,
        "diagnostics": diagnostics,
        "sanitization_verified": True,
    }

    # 最終防線：序列化後掃描是否誤洩任何絕對路徑或密鑰
    serialized = json.dumps(report, ensure_ascii=False)
    leaks = assert_no_sensitive_paths_or_secrets(serialized)
    if leaks:
        raise ValueError(f"sanitized_report_leak_detected:{','.join(leaks)}")
    return report


def build_blocked_report(
    *,
    linux_probe: Mapping[str, Any],
    reason: str,
    source_manifest_sha256: str | None = None,
    expected_selected_manifest_sha256: str | None = None,
    expected_model_version: str | None = None,
) -> dict[str, Any]:
    """當本機無可用 Linux Python 3.12 環境或缺少必要外部鎖定時，產出誠實且可執行後續指引的 blocked 報告。"""
    return {
        "schema_version": WRAPPER_SCHEMA_VERSION,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "status": "blocked",
        "gate_reason": reason,
        "real_w3_linux_py312_abi_parity": "blocked",
        "is_synthetic_bundle": False,
        "linux_py312_verified": False,
        "linux_runtime_probe": dict(linux_probe),
        "model_version": expected_model_version,
        "source_manifest_sha256": source_manifest_sha256,
        "selected_manifest_sha256": expected_selected_manifest_sha256,
        "owner_manual_unblock_options": [
            "方案 A（本機 WSL2）：由負責人以管理員權限執行 `wsl --install -d Ubuntu-24.04`，重開機後於專案目錄執行 `scripts/w6c2b2a_real_w3_local_parity.ps1`。",
            "方案 B（本機 Docker Desktop）：由負責人安裝並啟動 Docker Desktop（Linux containers），再於專案目錄執行 `scripts/w6c2b2a_real_w3_local_parity.ps1`。",
            "注意：本工具絕不自動安裝 OS 元件、絕不提權、亦絕不上傳任何本機 `.joblib` 模型檔至 GitHub 或雲端。",
        ],
        "sanitization_verified": True,
    }


def run_local_parity_workflow(
    *,
    source_bundle_dir: Path | None,
    expected_source_manifest_sha256: str | None,
    expected_selected_manifest_sha256: str | None,
    expected_model_version: str | None,
    probe_only: bool = False,
    allow_synthetic_fixture: bool = False,
    probe_fn: Callable[[], dict[str, Any]] | None = None,
) -> tuple[int, dict[str, Any]]:
    linux_probe = (probe_fn or probe_local_linux_runtime)()

    # 檢查外部鎖定參數（非合成封包必鎖定）
    if not allow_synthetic_fixture:
        if not expected_source_manifest_sha256 or not SHA256_HEX_RE.fullmatch(expected_source_manifest_sha256.strip().lower()):
            return 2, build_blocked_report(
                linux_probe=linux_probe,
                reason="expected_source_manifest_sha256_required",
                source_manifest_sha256=None,
                expected_selected_manifest_sha256=expected_selected_manifest_sha256,
                expected_model_version=expected_model_version,
            )
        if not expected_model_version or not expected_model_version.strip():
            return 2, build_blocked_report(
                linux_probe=linux_probe,
                reason="expected_model_version_required",
                source_manifest_sha256=expected_source_manifest_sha256.strip().lower(),
                expected_selected_manifest_sha256=expected_selected_manifest_sha256,
                expected_model_version=None,
            )

    if probe_only:
        if not linux_probe["linux_runtime_available"]:
            return 2, build_blocked_report(
                linux_probe=linux_probe,
                reason="linux_py312_runtime_unavailable",
                source_manifest_sha256=expected_source_manifest_sha256,
                expected_selected_manifest_sha256=expected_selected_manifest_sha256,
                expected_model_version=expected_model_version,
            )
        return 0, {
            "schema_version": WRAPPER_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "status": "probe_ready",
            "real_w3_linux_py312_abi_parity": "not_run",
            "linux_runtime_probe": linux_probe,
            "sanitization_verified": True,
        }

    if not linux_probe["linux_runtime_available"]:
        return 2, build_blocked_report(
            linux_probe=linux_probe,
            reason="linux_py312_runtime_unavailable",
            source_manifest_sha256=expected_source_manifest_sha256,
            expected_selected_manifest_sha256=expected_selected_manifest_sha256,
            expected_model_version=expected_model_version,
        )

    if source_bundle_dir is None or not (source_bundle_dir / "bundle_manifest.json").is_file():
        return 2, build_blocked_report(
            linux_probe=linux_probe,
            reason="model_artifact_missing",
            source_manifest_sha256=expected_source_manifest_sha256,
            expected_selected_manifest_sha256=expected_selected_manifest_sha256,
            expected_model_version=expected_model_version,
        )

    # 若本機已是原生 Linux Python 3.12，直接於隔離暫存目錄執行 export-and-baseline 與 verify-parity
    if "native_linux_py312" in linux_probe["available_backends"]:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            sel_dir = tmp_p / "selected_18"
            base_json = tmp_p / "baseline.json"
            base_report = run_export_and_baseline(
                source_bundle_dir=source_bundle_dir,
                output_selected_dir=sel_dir,
                expected_source_manifest_sha256=expected_source_manifest_sha256,
                expected_model_version=expected_model_version,
                allow_synthetic=allow_synthetic_fixture,
            )
            if base_report.get("status") != "passed":
                return 1, {
                    "schema_version": WRAPPER_SCHEMA_VERSION,
                    "generated_at_utc": datetime.now(UTC).isoformat(),
                    "status": "failed",
                    "real_w3_linux_py312_abi_parity": "failed" if not allow_synthetic_fixture else "not_applicable_synthetic_fixture",
                    "linux_runtime_probe": linux_probe,
                    "diagnostics": [str(x) for x in (base_report.get("diagnostics") or ["export_and_baseline_failed"]) if not assert_no_sensitive_paths_or_secrets(str(x))],
                    "sanitization_verified": True,
                }
            base_json.write_text(json.dumps(base_report, ensure_ascii=False), encoding="utf-8")
            sel_sha = expected_selected_manifest_sha256 or str(base_report.get("selected_manifest_sha256") or "")
            ver = run_verify_parity(
                selected_bundle_dir=sel_dir,
                baseline_json=base_json,
                expected_manifest_sha256=sel_sha,
                require_linux_py312=True,
                allow_synthetic=allow_synthetic_fixture,
            )
            sanitized = sanitize_parity_report(
                ver,
                linux_probe=linux_probe,
                source_manifest_sha256=expected_source_manifest_sha256,
                expected_selected_manifest_sha256=sel_sha,
                expected_model_version=expected_model_version,
            )
            code = 0 if sanitized["status"] == "passed" else (2 if sanitized["status"] == "blocked" else 1)
            return code, sanitized

    # Docker / Podman / WSL2 存在但本機是 Windows 時，提示改用對應 .ps1 容器包裝腳本執行唯讀掛載驗證
    return 2, build_blocked_report(
        linux_probe=linux_probe,
        reason="use_container_or_wsl_wrapper_scripts/w6c2b2a_real_w3_local_parity.ps1",
        source_manifest_sha256=expected_source_manifest_sha256,
        expected_selected_manifest_sha256=expected_selected_manifest_sha256,
        expected_model_version=expected_model_version,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AirGuard W6c2b2a｜真實 W3 18 模型本機 Linux Python 3.12 Parity 探測與安全包裝")
    parser.add_argument("--probe-only", action="store_true", help="僅執行唯讀本機 Linux 環境偵測（不載入模型）")
    parser.add_argument("--source-bundle-dir", default="models/w3_taichung6", help="本機 Git-ignored W3 原始封包目錄")
    parser.add_argument("--expected-source-manifest-sha256", default=None)
    parser.add_argument("--expected-selected-manifest-sha256", default=None)
    parser.add_argument("--expected-model-version", default=None)
    parser.add_argument("--allow-synthetic-fixture", action="store_true", help="僅供離線單元測試使用")
    parser.add_argument("--json-out", default=None, help="選填：輸出已脫敏之安全摘要 JSON")
    args = parser.parse_args(argv)

    code, report = run_local_parity_workflow(
        source_bundle_dir=Path(args.source_bundle_dir) if args.source_bundle_dir else None,
        expected_source_manifest_sha256=args.expected_source_manifest_sha256,
        expected_selected_manifest_sha256=args.expected_selected_manifest_sha256,
        expected_model_version=args.expected_model_version,
        probe_only=bool(args.probe_only),
        allow_synthetic_fixture=bool(args.allow_synthetic_fixture),
    )
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text + "\n", encoding="utf-8")
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
