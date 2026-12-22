#!/usr/bin/env python3
"""W6c2b2a｜真實 W3 18 模型本機 Windows → Linux x86_64 Python 3.12 ABI Parity 統一驗證與脫敏工具。

安全與誠實邊界：
1. **嚴格分離 Windows 基準產出與 Linux 驗證（杜絕 Linux 自我比對）**：
   - `--mode probe-only`：僅唯讀偵測本機可用之 `docker`、`podman`、`wsl`（UTF-16LE）或原生 Linux Python 3.12，
     絕不執行 `wsl --install`、安裝系統元件或提權。
   - `--mode export-windows-baseline`：僅於 Windows 原始環境執行，強制驗證負責人核准之 source 與 selected
     雙重 64 位 SHA256 及模型版號，將完整本機基線寫入 Git-ignored 檔案，stdout 僅輸出脫敏摘要。
   - `--mode verify-linux`：由 Docker／WSL2／原生 Linux Python 3.12 執行，**強制要求外部傳入 Windows 來源之
     `--baseline-json`**（驗證 `runtime.system == "Windows"`、`input_fixture_sha256`、18 組預測、模型版號與
     selected SHA256），絕不在 Linux 自行產出基線並自我比對；同時強制實測目前環境零 `nvidia-*` CUDA 輪子。
2. **雙重外部 SHA256 鎖定**：非合成封包強制要求 `--expected-source-manifest-sha256` 與
   `--expected-selected-manifest-sha256`（皆為 64 位十六進位）及 `--expected-model-version`，
   絕不使用工具剛算出的雜湊取代負責人核准值。
3. **統一脫敏報告**：所有執行路徑（Windows `.ps1`、Docker `.sh`、WSL2 `.sh`、原生 Linux）皆經由
   `sanitize_parity_report()` 與 `assert_no_sensitive_paths_or_secrets()` 輸出，絕不含本機絕對路徑、
   未脫敏逐筆預測值、模型檔二進位或憑證。
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import platform
import re
import shutil
import subprocess
import sys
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
WRAPPER_SCHEMA_VERSION = "w6c2b2a.real_w3_local_parity.v2"
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
SENSITIVE_LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("windows_abs_path", re.compile(r"[A-Za-z]:\\[^\s\"']+")),
    ("windows_unc_path", re.compile(r"\\\\[A-Za-z0-9._-]+\\[^\s\"']+")),
    (
        "posix_abs_path",
        re.compile(r"(?<![A-Za-z0-9:/])/(?:home|Users|work|tmp|var|etc|opt|mnt|root|srv|private)/[^\s\"']+"),
    ),
    ("db_password_url", re.compile(r"postgres(?:ql)?://[^:\s]+:[^@\s]+@", re.IGNORECASE)),
    ("secret_assignment", re.compile(r"(?:MOENV_API_KEY|AIRGUARD_LLM_API_KEY|AIRGUARD_DATABASE_URL)\s*=\s*\S+")),
)
SAFE_EXCEPTION_CLASS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_exception_code(exc: BaseException) -> str:
    """僅保留已白名單化之例外類別名稱，絕不輸出原始例外訊息、本機路徑或堆疊。"""
    cls_name = type(exc).__name__
    if not SAFE_EXCEPTION_CLASS_RE.fullmatch(cls_name):
        cls_name = "Exception"
    return f"model_runtime_exception:{cls_name}"


def _decode_command_output(raw: bytes) -> str:
    if not raw:
        return ""
    if b"\x00" in raw:
        try:
            return raw.decode("utf-16-le", errors="replace").strip()
        except Exception:
            pass
    return raw.decode("utf-8", errors="replace").strip()


def measure_nvidia_cuda_mib(
    *,
    distributions_fn: Callable[[], Any] | None = None,
) -> float:
    """實際量測目前 Python 環境中所有 `nvidia-*` 套件磁碟體積（MiB），用於驗證 Linux CPU-only 隔離。"""
    dists = distributions_fn() if distributions_fn is not None else importlib.metadata.distributions()
    total_bytes = 0
    seen: set[str] = set()
    for dist in dists:
        raw_name = dist.metadata.get("Name") or ""
        name = raw_name.strip().lower().replace("_", "-")
        if not name.startswith("nvidia-") or name in seen:
            continue
        seen.add(name)
        pkg_bytes = 0
        for rel in dist.files or []:
            try:
                fp = dist.locate_file(rel)
                if fp.exists() and fp.is_file():
                    pkg_bytes += fp.stat().st_size
            except OSError:
                continue
        # 即使 metadata 無檔案清單，只要偵測到 nvidia-* 套件仍記為至少 0.01 MiB 以觸發 fail-closed
        total_bytes += max(pkg_bytes, 10_486)
    return round(total_bytes / (1024.0 * 1024.0), 2)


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

    # 2) Docker（唯讀 docker version；必須 daemon 就緒且為 Linux server）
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


def validate_windows_baseline_provenance(
    baseline: Any,
    *,
    expected_selected_manifest_sha256: str,
    expected_model_version: str,
    allow_synthetic_fixture: bool = False,
) -> tuple[bool, list[str], dict[str, Any]]:
    """嚴格驗證外部傳入之 Baseline JSON 確實源自 Windows 原始環境且與外部鎖定值一致（杜絕 Linux 自我比對）。"""
    errors: list[str] = []
    if not isinstance(baseline, Mapping):
        return False, ["baseline_json_not_object"], {}

    rt = baseline.get("runtime") if isinstance(baseline.get("runtime"), Mapping) else {}
    base_sys = str(rt.get("system") or "").strip()
    if base_sys != "Windows":
        errors.append(f"baseline_not_windows_origin:actual_system={base_sys or 'missing'}")

    base_py = str(rt.get("python") or "").strip()
    if not base_py:
        errors.append("baseline_missing_python_version")

    fix_sha = str(baseline.get("input_fixture_sha256") or "").strip().lower()
    if not SHA256_HEX_RE.fullmatch(fix_sha):
        errors.append("baseline_missing_or_invalid_input_fixture_sha256")

    base_mv = str(baseline.get("model_version") or "").strip()
    if base_mv != expected_model_version:
        errors.append(f"baseline_model_version_mismatch:expected={expected_model_version},actual={base_mv}")

    base_sel_sha = str(baseline.get("selected_manifest_sha256") or "").strip().lower()
    if base_sel_sha != expected_selected_manifest_sha256.strip().lower():
        errors.append("baseline_selected_manifest_sha256_mismatch")

    feat_ver = str(baseline.get("feature_schema_version") or "").strip()
    if feat_ver != "w3.features.v1":
        errors.append(f"baseline_feature_schema_mismatch:{feat_ver or 'missing'}")

    preds = baseline.get("predictions")
    if not isinstance(preds, list) or not preds:
        errors.append("baseline_missing_predictions")
    elif not allow_synthetic_fixture:
        seen_pairs = {
            (str(p.get("station_id") or ""), int(p.get("horizon_h") or 0))
            for p in preds
            if isinstance(p, Mapping)
        }
        expected_pairs = {(sid, h) for sid in OFFICIAL_TAICHUNG_STATIONS for h in (1, 3, 6)}
        if seen_pairs != expected_pairs or len(preds) != 18:
            errors.append(f"baseline_incomplete_taichung6_pairs:count={len(preds)}")

    meta = {
        "baseline_system": base_sys or None,
        "baseline_python": base_py or None,
        "input_fixture_sha256": fix_sha if SHA256_HEX_RE.fullmatch(fix_sha) else None,
        "prediction_count": len(preds) if isinstance(preds, list) else 0,
    }
    return len(errors) == 0, errors, meta


def sanitize_parity_report(
    raw_verify_report: Mapping[str, Any],
    *,
    linux_probe: Mapping[str, Any],
    source_manifest_sha256: str | None = None,
    expected_selected_manifest_sha256: str | None = None,
    expected_model_version: str | None = None,
    nvidia_cuda_mib: float | None = None,
    baseline_provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """將底層 verify_parity 輸出過濾為零絕對路徑、零未脫敏逐筆預測值之可安全公開摘要報告。"""
    is_synth = bool(raw_verify_report.get("is_synthetic_bundle", False))
    raw_status = str(raw_verify_report.get("status") or "failed")
    diagnostics: list[str] = []

    # 1) 強制檢核 Linux CPU-only（必須實測 nvidia_cuda_mib == 0.0，絕不跳過）
    if nvidia_cuda_mib is None:
        diagnostics.append("linux_cuda_check_missing")
    elif nvidia_cuda_mib > 0.0:
        diagnostics.append(f"linux_cuda_wheel_detected:{nvidia_cuda_mib:.2f}_mib")

    # 2) 強制檢核模型版本外部鎖定
    actual_mv = str(raw_verify_report.get("model_version") or "").strip()
    if expected_model_version and actual_mv != expected_model_version:
        diagnostics.append(f"model_version_mismatch:expected={expected_model_version},actual={actual_mv}")

    # 3) 強制檢核 source 與 selected 雙重 SHA256 外部鎖定（非合成必為合法 64-hex 且吻合）
    actual_sel_sha = str(raw_verify_report.get("selected_manifest_sha256") or "").strip().lower()
    if not is_synth:
        if not source_manifest_sha256 or not SHA256_HEX_RE.fullmatch(source_manifest_sha256.strip().lower()):
            diagnostics.append("expected_source_manifest_sha256_missing_or_invalid")
        if not expected_selected_manifest_sha256 or not SHA256_HEX_RE.fullmatch(expected_selected_manifest_sha256.strip().lower()):
            diagnostics.append("expected_selected_manifest_sha256_missing_or_invalid")
    if expected_selected_manifest_sha256 and actual_sel_sha != expected_selected_manifest_sha256.strip().lower():
        diagnostics.append("selected_manifest_sha256_mismatch")

    # 4) 強制檢核 Windows 來源基準（防止 Linux 自我比對）
    if baseline_provenance is not None:
        if str(baseline_provenance.get("baseline_system") or "") != "Windows":
            diagnostics.append("baseline_not_windows_origin")

    # 5) 僅保留安全誤差指標，刻意剔除未脫敏之 baseline_pm25_ug_m3 / actual_pm25_ug_m3 原始預測值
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

    # 6) 嚴格清理底層 diagnostics，移除任何可能含絕對路徑或敏感字元之錯誤訊息
    for d in raw_verify_report.get("diagnostics") or []:
        clean_d = str(d)
        if assert_no_sensitive_paths_or_secrets(clean_d):
            diagnostics.append("redacted_path_diagnostic")
        else:
            diagnostics.append(clean_d)

    if raw_status == "blocked" and not diagnostics:
        final_status = "blocked"
    elif raw_status == "passed" and not diagnostics and (is_synth or bool(raw_verify_report.get("linux_py312_verified"))):
        final_status = "passed"
    elif raw_status == "blocked" and not any(
        d.startswith(("linux_cuda_", "model_version_mismatch", "selected_manifest_sha256_mismatch", "baseline_not_windows_origin"))
        for d in diagnostics
    ):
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
        "cross_platform_windows_to_linux_verified": (
            final_status == "passed"
            and (not is_synth)
            and bool(raw_verify_report.get("linux_py312_verified"))
            and (baseline_provenance is not None and baseline_provenance.get("baseline_system") == "Windows")
        ),
        "linux_runtime_probe": dict(linux_probe),
        "baseline_provenance": dict(baseline_provenance) if baseline_provenance is not None else None,
        "model_version": actual_mv or None,
        "source_manifest_sha256": source_manifest_sha256.strip().lower() if source_manifest_sha256 else None,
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
        "raw_predictions_omitted_for_sanitization": True,
        "diagnostics": diagnostics,
        "sanitization_verified": True,
    }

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
    """當本機無可用 Linux Python 3.12 環境、缺 Windows 基線或缺少雙重外部 SHA 鎖定時，回傳誠實 blocked 報告。"""
    return {
        "schema_version": WRAPPER_SCHEMA_VERSION,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "status": "blocked",
        "gate_reason": reason,
        "real_w3_linux_py312_abi_parity": "blocked",
        "is_synthetic_bundle": False,
        "linux_py312_verified": False,
        "cross_platform_windows_to_linux_verified": False,
        "linux_runtime_probe": dict(linux_probe),
        "model_version": expected_model_version,
        "source_manifest_sha256": source_manifest_sha256,
        "selected_manifest_sha256": expected_selected_manifest_sha256,
        "owner_manual_unblock_options": [
            "方案 A（本機 Docker Desktop）：由負責人啟動 Docker Desktop（Linux containers），執行 `scripts/w6c2b2a_real_w3_local_parity.ps1`（自動先於 Windows 匯出基線再以唯讀掛載於 Linux Python 3.12 比對）。",
            "方案 B（本機 WSL2 手動兩步驟）：先於 Windows 執行 `scripts/w6c2b2a_real_w3_local_parity.ps1` 匯出 Windows 基線，再於 WSL2 Ubuntu 執行 `bash scripts/w6c2b2a_real_w3_local_parity.sh` 完成比對。",
            "注意：絕不可於 Linux 自行產出基線後自我比對；本工具絕不自動安裝 OS 元件、絕不提權、絕不上傳任何 `.joblib` 模型檔。",
        ],
        "sanitization_verified": True,
    }


def _validate_dual_external_pins(
    *,
    expected_source_manifest_sha256: str | None,
    expected_selected_manifest_sha256: str | None,
    expected_model_version: str | None,
) -> tuple[bool, str | None]:
    if not expected_source_manifest_sha256 or not SHA256_HEX_RE.fullmatch(expected_source_manifest_sha256.strip().lower()):
        return False, "expected_source_manifest_sha256_required"
    if not expected_selected_manifest_sha256 or not SHA256_HEX_RE.fullmatch(expected_selected_manifest_sha256.strip().lower()):
        return False, "expected_selected_manifest_sha256_required"
    if not expected_model_version or not expected_model_version.strip():
        return False, "expected_model_version_required"
    return True, None


def run_export_windows_baseline_mode(
    *,
    source_bundle_dir: Path,
    output_selected_dir: Path,
    baseline_json_out: Path,
    expected_source_manifest_sha256: str | None,
    expected_selected_manifest_sha256: str | None,
    expected_model_version: str | None,
    allow_synthetic_fixture: bool = False,
    system_name: str | None = None,
    export_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """階段 1（僅限 Windows 原始環境）：匯出精選 18 模型並核對雙重外部 SHA256，將完整基線僅留存本機。"""
    linux_probe = probe_local_linux_runtime(system_name=system_name)
    host_sys = system_name or platform.system()
    if host_sys != "Windows":
        return 2, build_blocked_report(
            linux_probe=linux_probe,
            reason=f"export_windows_baseline_requires_windows_host:actual={host_sys}",
            source_manifest_sha256=expected_source_manifest_sha256,
            expected_selected_manifest_sha256=expected_selected_manifest_sha256,
            expected_model_version=expected_model_version,
        )

    if not allow_synthetic_fixture:
        ok_pins, pin_err = _validate_dual_external_pins(
            expected_source_manifest_sha256=expected_source_manifest_sha256,
            expected_selected_manifest_sha256=expected_selected_manifest_sha256,
            expected_model_version=expected_model_version,
        )
        if not ok_pins:
            return 2, build_blocked_report(
                linux_probe=linux_probe,
                reason=pin_err or "external_pins_required",
                source_manifest_sha256=expected_source_manifest_sha256,
                expected_selected_manifest_sha256=expected_selected_manifest_sha256,
                expected_model_version=expected_model_version,
            )

    if not (source_bundle_dir / "bundle_manifest.json").is_file():
        return 2, build_blocked_report(
            linux_probe=linux_probe,
            reason="model_artifact_missing",
            source_manifest_sha256=expected_source_manifest_sha256,
            expected_selected_manifest_sha256=expected_selected_manifest_sha256,
            expected_model_version=expected_model_version,
        )

    exporter = export_fn or run_export_and_baseline
    try:
        base_report = exporter(
            source_bundle_dir=source_bundle_dir,
            output_selected_dir=output_selected_dir,
            expected_source_manifest_sha256=expected_source_manifest_sha256,
            expected_model_version=expected_model_version,
            allow_synthetic=allow_synthetic_fixture,
        )
    except Exception as exc:
        return 1, {
            "schema_version": WRAPPER_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "mode": "export-windows-baseline",
            "status": "failed",
            "reason": _safe_exception_code(exc),
            "real_w3_linux_py312_abi_parity": "blocked",
            "linux_py312_verified": False,
            "cross_platform_windows_to_linux_verified": False,
            "diagnostics": [_safe_exception_code(exc)],
            "sanitization_verified": True,
        }
    if base_report.get("status") != "passed":
        return 1, {
            "schema_version": WRAPPER_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "mode": "export-windows-baseline",
            "status": "failed",
            "real_w3_linux_py312_abi_parity": "blocked",
            "diagnostics": [
                "redacted_path_diagnostic" if assert_no_sensitive_paths_or_secrets(str(d)) else str(d)
                for d in (base_report.get("diagnostics") or ["export_and_baseline_failed"])
            ],
            "sanitization_verified": True,
        }

    # 強制比對匯出後的 selected Manifest SHA256 與負責人核准值，絕不信任未核准的自算值
    actual_sel_sha = str(base_report.get("selected_manifest_sha256") or "").strip().lower()
    if expected_selected_manifest_sha256 and actual_sel_sha != expected_selected_manifest_sha256.strip().lower():
        return 1, {
            "schema_version": WRAPPER_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "mode": "export-windows-baseline",
            "status": "failed",
            "real_w3_linux_py312_abi_parity": "failed",
            "diagnostics": ["exported_selected_manifest_sha256_mismatch_owner_pin"],
            "sanitization_verified": True,
        }

    baseline_json_out.parent.mkdir(parents=True, exist_ok=True)
    baseline_json_out.write_text(json.dumps(base_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # stdout 僅輸出脫敏摘要（不含本機絕對路徑、不含未脫敏逐筆預測值）
    return 0, {
        "schema_version": WRAPPER_SCHEMA_VERSION,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "mode": "export-windows-baseline",
        "status": "exported_windows_baseline_only",
        "real_w3_linux_py312_abi_parity": "blocked",
        "model_version": base_report.get("model_version"),
        "source_manifest_sha256": expected_source_manifest_sha256.strip().lower() if expected_source_manifest_sha256 else None,
        "selected_manifest_sha256": actual_sel_sha,
        "input_fixture_sha256": base_report.get("input_fixture_sha256"),
        "exported_pair_count": len(base_report.get("predictions") or []),
        "raw_predictions_omitted_for_sanitization": True,
        "sanitization_verified": True,
    }


def run_verify_linux_mode(
    *,
    selected_bundle_dir: Path,
    baseline_json: Path | None,
    expected_source_manifest_sha256: str | None,
    expected_selected_manifest_sha256: str | None,
    expected_model_version: str | None,
    allow_synthetic_fixture: bool = False,
    require_linux_py312: bool = True,
    probe_fn: Callable[[], dict[str, Any]] | None = None,
    nvidia_mib_fn: Callable[[], float] | None = None,
    verify_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """階段 2（Linux Python 3.12 唯讀驗證）：強制比對獨立 Windows 基線，絕不自我產出基線比對自己。"""
    linux_probe = (probe_fn or probe_local_linux_runtime)()

    # 1) 強制要求雙重外部 SHA256 與模型版本鎖定
    ok_pins, pin_err = _validate_dual_external_pins(
        expected_source_manifest_sha256=expected_source_manifest_sha256,
        expected_selected_manifest_sha256=expected_selected_manifest_sha256,
        expected_model_version=expected_model_version,
    )
    if not ok_pins:
        return 2, build_blocked_report(
            linux_probe=linux_probe,
            reason=pin_err or "external_pins_required",
            source_manifest_sha256=expected_source_manifest_sha256,
            expected_selected_manifest_sha256=expected_selected_manifest_sha256,
            expected_model_version=expected_model_version,
        )
    assert expected_source_manifest_sha256 is not None
    assert expected_selected_manifest_sha256 is not None
    assert expected_model_version is not None

    # 2) 強制要求外部 Windows 基線檔存在（缺基線一律 blocked，絕不可在 Linux 重算自己比自己）
    if baseline_json is None or not baseline_json.is_file():
        return 2, build_blocked_report(
            linux_probe=linux_probe,
            reason="windows_baseline_json_required",
            source_manifest_sha256=expected_source_manifest_sha256.strip().lower(),
            expected_selected_manifest_sha256=expected_selected_manifest_sha256.strip().lower(),
            expected_model_version=expected_model_version.strip(),
        )

    try:
        baseline_data = json.loads(baseline_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return 1, {
            "schema_version": WRAPPER_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "status": "failed",
            "real_w3_linux_py312_abi_parity": "failed",
            "diagnostics": ["baseline_json_unreadable_or_corrupt"],
            "sanitization_verified": True,
        }

    # 3) 嚴格檢核基線來源必須為 Windows、具合法 input_fixture_sha256、模型版號、selected SHA 與 18 組預測
    ok_base, base_errs, base_prov = validate_windows_baseline_provenance(
        baseline_data,
        expected_selected_manifest_sha256=expected_selected_manifest_sha256,
        expected_model_version=expected_model_version,
        allow_synthetic_fixture=allow_synthetic_fixture,
    )
    if not ok_base:
        return 1, {
            "schema_version": WRAPPER_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "status": "failed",
            "real_w3_linux_py312_abi_parity": "failed" if not allow_synthetic_fixture else "not_applicable_synthetic_fixture",
            "linux_py312_verified": False,
            "cross_platform_windows_to_linux_verified": False,
            "baseline_provenance": base_prov,
            "diagnostics": base_errs,
            "sanitization_verified": True,
        }

    # 4) 檢查目標 Linux 環境與精選封包存在性
    if require_linux_py312 and "native_linux_py312" not in (linux_probe.get("available_backends") or []):
        return 2, build_blocked_report(
            linux_probe=linux_probe,
            reason="linux_py312_runtime_unavailable",
            source_manifest_sha256=expected_source_manifest_sha256.strip().lower(),
            expected_selected_manifest_sha256=expected_selected_manifest_sha256.strip().lower(),
            expected_model_version=expected_model_version.strip(),
        )

    if not (selected_bundle_dir / "bundle_manifest.json").is_file():
        return 2, build_blocked_report(
            linux_probe=linux_probe,
            reason="selected_model_artifact_missing",
            source_manifest_sha256=expected_source_manifest_sha256.strip().lower(),
            expected_selected_manifest_sha256=expected_selected_manifest_sha256.strip().lower(),
            expected_model_version=expected_model_version.strip(),
        )

    # 5) 實測目前 Linux 環境零 NVIDIA CUDA 並執行真實比對 → 統一通過 sanitize_parity_report()
    # 嚴格使用 run_verify_parity 的正式簽章參數 baseline_report=baseline_data，並捕捉所有模型反序列化／ABI 例外
    cuda_mib = (nvidia_mib_fn or measure_nvidia_cuda_mib)()
    runner = verify_fn or run_verify_parity
    try:
        ver = runner(
            selected_bundle_dir=selected_bundle_dir,
            baseline_report=baseline_data,
            expected_manifest_sha256=expected_selected_manifest_sha256.strip().lower(),
            require_linux_py312=require_linux_py312,
            allow_synthetic=allow_synthetic_fixture,
        )
    except Exception as exc:
        err_code = _safe_exception_code(exc)
        return 1, {
            "schema_version": WRAPPER_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "mode": "verify-linux",
            "status": "failed",
            "reason": err_code,
            "real_w3_linux_py312_abi_parity": "failed" if not allow_synthetic_fixture else "not_applicable_synthetic_fixture",
            "is_synthetic_bundle": bool(allow_synthetic_fixture),
            "linux_py312_verified": False,
            "cross_platform_windows_to_linux_verified": False,
            "linux_runtime_probe": dict(linux_probe),
            "baseline_provenance": base_prov,
            "model_version": expected_model_version.strip(),
            "source_manifest_sha256": expected_source_manifest_sha256.strip().lower(),
            "selected_manifest_sha256": expected_selected_manifest_sha256.strip().lower(),
            "diagnostics": [err_code],
            "raw_predictions_omitted_for_sanitization": True,
            "sanitization_verified": True,
        }
    sanitized = sanitize_parity_report(
        ver,
        linux_probe=linux_probe,
        source_manifest_sha256=expected_source_manifest_sha256.strip().lower(),
        expected_selected_manifest_sha256=expected_selected_manifest_sha256.strip().lower(),
        expected_model_version=expected_model_version.strip(),
        nvidia_cuda_mib=cuda_mib,
        baseline_provenance=base_prov,
    )
    code = 0 if sanitized["status"] == "passed" else (2 if sanitized["status"] == "blocked" else 1)
    return code, sanitized


def run_local_parity_workflow(
    *,
    mode: str = "probe-only",
    source_bundle_dir: Path | None = None,
    selected_bundle_dir: Path | None = None,
    baseline_json: Path | None = None,
    expected_source_manifest_sha256: str | None = None,
    expected_selected_manifest_sha256: str | None = None,
    expected_model_version: str | None = None,
    probe_only: bool = False,
    allow_synthetic_fixture: bool = False,
    probe_fn: Callable[[], dict[str, Any]] | None = None,
    nvidia_mib_fn: Callable[[], float] | None = None,
    verify_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """統一工作流入口（支援 probe-only / export-windows-baseline / verify-linux）。"""
    effective_mode = "probe-only" if probe_only else mode
    linux_probe = (probe_fn or probe_local_linux_runtime)()

    if effective_mode == "probe-only":
        if not allow_synthetic_fixture:
            ok_pins, pin_err = _validate_dual_external_pins(
                expected_source_manifest_sha256=expected_source_manifest_sha256,
                expected_selected_manifest_sha256=expected_selected_manifest_sha256,
                expected_model_version=expected_model_version,
            )
            if not ok_pins:
                return 2, build_blocked_report(
                    linux_probe=linux_probe,
                    reason=pin_err or "external_pins_required",
                    source_manifest_sha256=expected_source_manifest_sha256,
                    expected_selected_manifest_sha256=expected_selected_manifest_sha256,
                    expected_model_version=expected_model_version,
                )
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
            "mode": "probe-only",
            "status": "probe_ready",
            "real_w3_linux_py312_abi_parity": "not_run",
            "linux_runtime_probe": linux_probe,
            "sanitization_verified": True,
        }

    if effective_mode == "export-windows-baseline":
        return run_export_windows_baseline_mode(
            source_bundle_dir=source_bundle_dir or Path("models/w3_taichung6"),
            output_selected_dir=selected_bundle_dir or Path("models/w3_taichung6_selected18"),
            baseline_json_out=baseline_json or Path("experiments/outputs/w6c2b2a_win_baseline_local_only.json"),
            expected_source_manifest_sha256=expected_source_manifest_sha256,
            expected_selected_manifest_sha256=expected_selected_manifest_sha256,
            expected_model_version=expected_model_version,
            allow_synthetic_fixture=allow_synthetic_fixture,
        )

    if effective_mode == "verify-linux":
        return run_verify_linux_mode(
            selected_bundle_dir=selected_bundle_dir or Path("models/w3_taichung6_selected18"),
            baseline_json=baseline_json,
            expected_source_manifest_sha256=expected_source_manifest_sha256,
            expected_selected_manifest_sha256=expected_selected_manifest_sha256,
            expected_model_version=expected_model_version,
            allow_synthetic_fixture=allow_synthetic_fixture,
            require_linux_py312=True,
            probe_fn=probe_fn,
            nvidia_mib_fn=nvidia_mib_fn,
            verify_fn=verify_fn,
        )

    raise ValueError(f"不支援的執行模式：{effective_mode}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard W6c2b2a｜真實 W3 18 模型 Windows → Linux Python 3.12 Parity 統一驗證與脫敏包裝"
    )
    parser.add_argument(
        "--mode",
        choices=("probe-only", "export-windows-baseline", "verify-linux"),
        default="probe-only",
    )
    parser.add_argument("--probe-only", action="store_true", help="等同 --mode probe-only（唯讀本機偵測）")
    parser.add_argument("--source-bundle-dir", default="models/w3_taichung6")
    parser.add_argument("--selected-bundle-dir", default="models/w3_taichung6_selected18")
    parser.add_argument("--baseline-json", default=None, help="Windows 原始環境產出之基線 JSON（verify-linux 必填）")
    parser.add_argument("--expected-source-manifest-sha256", default=None)
    parser.add_argument("--expected-selected-manifest-sha256", default=None)
    parser.add_argument("--expected-model-version", default=None)
    parser.add_argument("--allow-synthetic-fixture", action="store_true", help="僅供離線單元測試使用")
    parser.add_argument("--json-out", default=None, help="選填：輸出已脫敏之安全摘要 JSON")
    args = parser.parse_args(argv)

    try:
        code, report = run_local_parity_workflow(
            mode=args.mode,
            source_bundle_dir=Path(args.source_bundle_dir) if args.source_bundle_dir else None,
            selected_bundle_dir=Path(args.selected_bundle_dir) if args.selected_bundle_dir else None,
            baseline_json=Path(args.baseline_json) if args.baseline_json else None,
            expected_source_manifest_sha256=args.expected_source_manifest_sha256,
            expected_selected_manifest_sha256=args.expected_selected_manifest_sha256,
            expected_model_version=args.expected_model_version,
            probe_only=bool(args.probe_only),
            allow_synthetic_fixture=bool(args.allow_synthetic_fixture),
        )
    except Exception as exc:
        err_code = _safe_exception_code(exc)
        code = 1
        report = {
            "schema_version": WRAPPER_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "mode": args.mode,
            "status": "failed",
            "reason": err_code,
            "real_w3_linux_py312_abi_parity": "failed" if not args.allow_synthetic_fixture else "not_applicable_synthetic_fixture",
            "linux_py312_verified": False,
            "cross_platform_windows_to_linux_verified": False,
            "diagnostics": [err_code],
            "sanitization_verified": True,
        }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text + "\n", encoding="utf-8")
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
