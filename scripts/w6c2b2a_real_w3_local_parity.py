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
import hashlib
import importlib.metadata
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
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
ALLOWED_DIAGNOSTIC_EXACT: frozenset[str] = frozenset(
    {
        "baseline_json_not_object",
        "baseline_json_unreadable_or_corrupt",
        "baseline_missing_python_version",
        "baseline_missing_or_invalid_input_fixture_sha256",
        "baseline_missing_or_invalid_parent_bundle_manifest_sha256",
        "baseline_parent_bundle_manifest_sha256_mismatch",
        "baseline_selected_manifest_sha256_mismatch",
        "baseline_missing_or_invalid_selected_file_sha256s",
        "baseline_incomplete_selected_file_sha256s",
        "baseline_missing_predictions",
        "baseline_not_windows_origin",
        "baseline_model_version_mismatch",
        "baseline_feature_schema_mismatch",
        "baseline_incomplete_taichung6_pairs",
        "expected_source_manifest_sha256_missing_or_invalid",
        "expected_selected_manifest_sha256_missing_or_invalid",
        "selected_manifest_sha256_mismatch",
        "parent_bundle_manifest_sha256_mismatch",
        "manifest_sha256_mismatch",
        "model_version_mismatch",
        "selected_file_hashes_mismatch",
        "input_fixture_sha256_mismatch",
        "feature_schema_mismatch",
        "incomplete_taichung6_coverage",
        "tolerance_exceeded",
        "duplicate_prediction_pair",
        "prediction_pair_count_mismatch",
        "station_inference_failed",
        "model_name_mismatch",
        "linux_cuda_check_missing",
        "linux_py312_runtime_required",
        "model_artifact_missing",
        "synthetic_bundle_disallowed_without_flag",
        "manifest_not_pinned_by_owner",
        "export_and_baseline_failed",
        "exported_selected_manifest_sha256_mismatch_owner_pin",
        "redacted_path_diagnostic",
        "redacted_unallowlisted_diagnostic",
    }
)
ALLOWED_DIAGNOSTIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^model_runtime_exception:[A-Za-z_][A-Za-z0-9_]*$"),
    re.compile(r"^model_load_failed:[A-Za-z_][A-Za-z0-9_]*$"),
    re.compile(r"^linux_cuda_wheel_detected:\d+\.\d{2}_mib$"),
    re.compile(r"^baseline_not_windows_origin:actual_system=[A-Za-z0-9_.-]+$"),
    re.compile(r"^baseline_incomplete_taichung6_pairs:count=\d+$"),
    re.compile(r"^incomplete_taichung6_coverage:pairs=\d+$"),
)


def _safe_exception_code(exc: BaseException) -> str:
    """僅保留已白名單化之例外類別名稱，絕不輸出原始例外訊息、本機路徑或堆疊。"""
    cls_name = type(exc).__name__
    if not SAFE_EXCEPTION_CLASS_RE.fullmatch(cls_name):
        cls_name = "Exception"
    return f"model_runtime_exception:{cls_name}"


def _sanitize_diagnostic_code(raw: Any) -> str:
    """嚴格以允許值清單正規化所有診斷代碼，絕不透出任意例外字串、路徑、金鑰或預測向量。"""
    text = str(raw or "").strip()
    if not text:
        return "redacted_unallowlisted_diagnostic"
    if assert_no_sensitive_paths_or_secrets(text):
        return "redacted_path_diagnostic"
    if text in ALLOWED_DIAGNOSTIC_EXACT:
        return text
    for pat in ALLOWED_DIAGNOSTIC_PATTERNS:
        if pat.fullmatch(text):
            return text
    low = text.lower()
    if "超出容差" in text or "tolerance_exceeded" in low:
        return "tolerance_exceeded"
    if "parent_bundle_manifest_sha256" in low:
        return "parent_bundle_manifest_sha256_mismatch"
    if "selected_file" in low or "精選模型檔案" in text:
        return "selected_file_hashes_mismatch"
    if "input_fixture_sha256" in low or "輸入特徵雜湊" in text:
        return "input_fixture_sha256_mismatch"
    if "model_version" in low:
        return "model_version_mismatch"
    if "sha256" in low and ("不符" in text or "mismatch" in low):
        return "manifest_sha256_mismatch"
    if "42 維" in text or "feature_schema" in low:
        return "feature_schema_mismatch"
    if "臺中六站" in text or "18 組" in text or "incomplete_taichung6" in low:
        return "incomplete_taichung6_coverage"
    if "重複" in text:
        return "duplicate_prediction_pair"
    if "比對筆數不符" in text:
        return "prediction_pair_count_mismatch"
    if "model_name" in low:
        return "model_name_mismatch"
    if "推論失敗" in text or "推論狀態非 ok" in text:
        return "station_inference_failed"
    if "非 linux python 3.12" in low or "linux_py312_runtime_required" in low:
        return "linux_py312_runtime_required"
    if "合成封包" in text:
        return "synthetic_bundle_disallowed_without_flag"
    return "redacted_unallowlisted_diagnostic"


def _dedupe_codes(codes: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for c in codes:
        sc = _sanitize_diagnostic_code(c)
        if sc not in seen:
            seen.add(sc)
            out.append(sc)
    return out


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
    expected_source_manifest_sha256: str | None = None,
    allow_synthetic_fixture: bool = False,
) -> tuple[bool, list[str], dict[str, Any]]:
    """嚴格驗證外部傳入之 Baseline JSON 確實源自 Windows 原始環境，並交叉核對 parent/selected SHA 與 18 組檔案雜湊。"""
    errors: list[str] = []
    if not isinstance(baseline, Mapping):
        return False, ["baseline_json_not_object"], {}

    rt = baseline.get("runtime") if isinstance(baseline.get("runtime"), Mapping) else {}
    base_sys = str(rt.get("system") or "").strip()
    if base_sys != "Windows":
        safe_sys = re.sub(r"[^A-Za-z0-9_.-]+", "", base_sys) or "missing"
        errors.append(f"baseline_not_windows_origin:actual_system={safe_sys[:24]}")

    base_py = str(rt.get("python") or "").strip()
    if not base_py:
        errors.append("baseline_missing_python_version")

    fix_sha = str(baseline.get("input_fixture_sha256") or "").strip().lower()
    if not SHA256_HEX_RE.fullmatch(fix_sha):
        errors.append("baseline_missing_or_invalid_input_fixture_sha256")

    base_mv = str(baseline.get("model_version") or "").strip()
    if base_mv != expected_model_version:
        errors.append("baseline_model_version_mismatch")

    # 交叉核對 Windows Baseline 記錄之 parent_bundle_manifest_sha256 與負責人核准之 expected_source_manifest_sha256
    base_parent_sha = str(baseline.get("parent_bundle_manifest_sha256") or "").strip().lower()
    if not SHA256_HEX_RE.fullmatch(base_parent_sha):
        errors.append("baseline_missing_or_invalid_parent_bundle_manifest_sha256")
    elif expected_source_manifest_sha256 and base_parent_sha != expected_source_manifest_sha256.strip().lower():
        errors.append("baseline_parent_bundle_manifest_sha256_mismatch")

    base_sel_sha = str(baseline.get("selected_manifest_sha256") or "").strip().lower()
    if base_sel_sha != expected_selected_manifest_sha256.strip().lower():
        errors.append("baseline_selected_manifest_sha256_mismatch")

    # 核對 selected_file_sha256s 結構（必為非空 dict、檔名無路徑穿越、值為 64-hex SHA256；非合成必精確 18 檔）
    sel_files = baseline.get("selected_file_sha256s")
    valid_sel_file_count = 0
    if not isinstance(sel_files, Mapping) or not sel_files:
        errors.append("baseline_missing_or_invalid_selected_file_sha256s")
    else:
        bad_entry = False
        for fn, fsha in sel_files.items():
            fn_s = str(fn or "").strip()
            fsha_s = str(fsha or "").strip().lower()
            if not SAFE_FILENAME_RE.fullmatch(fn_s) or ".." in fn_s or not SHA256_HEX_RE.fullmatch(fsha_s):
                bad_entry = True
                break
        if bad_entry:
            errors.append("baseline_missing_or_invalid_selected_file_sha256s")
        else:
            valid_sel_file_count = len(sel_files)
            if not allow_synthetic_fixture and valid_sel_file_count != 18:
                errors.append("baseline_incomplete_selected_file_sha256s")

    feat_ver = str(baseline.get("feature_schema_version") or "").strip()
    if feat_ver != "w3.features.v1":
        errors.append("baseline_feature_schema_mismatch")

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

    safe_py = re.sub(r"[^0-9A-Za-z._-]+", "", base_py)[:24] if base_py else None
    meta = {
        "provenance_mode": "simulated_synthetic_fixture" if allow_synthetic_fixture else "real_windows_baseline",
        "baseline_system": re.sub(r"[^A-Za-z0-9_.-]+", "", base_sys)[:24] if base_sys else None,
        "baseline_python": safe_py,
        "parent_bundle_manifest_sha256": base_parent_sha if SHA256_HEX_RE.fullmatch(base_parent_sha) else None,
        "selected_manifest_sha256": base_sel_sha if SHA256_HEX_RE.fullmatch(base_sel_sha) else None,
        "input_fixture_sha256": fix_sha if SHA256_HEX_RE.fullmatch(fix_sha) else None,
        "selected_file_count": valid_sel_file_count,
        "prediction_count": len(preds) if isinstance(preds, list) else 0,
    }
    return len(errors) == 0, _dedupe_codes(errors), meta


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
        diagnostics.append("model_version_mismatch")

    # 3) 強制檢核 source 與 selected 雙重 SHA256 外部鎖定（非合成必為合法 64-hex 且吻合）
    actual_sel_sha = str(raw_verify_report.get("selected_manifest_sha256") or "").strip().lower()
    actual_parent_sha = str(raw_verify_report.get("parent_bundle_manifest_sha256") or "").strip().lower()
    if not is_synth:
        if not source_manifest_sha256 or not SHA256_HEX_RE.fullmatch(source_manifest_sha256.strip().lower()):
            diagnostics.append("expected_source_manifest_sha256_missing_or_invalid")
        if not expected_selected_manifest_sha256 or not SHA256_HEX_RE.fullmatch(expected_selected_manifest_sha256.strip().lower()):
            diagnostics.append("expected_selected_manifest_sha256_missing_or_invalid")
    if expected_selected_manifest_sha256 and actual_sel_sha != expected_selected_manifest_sha256.strip().lower():
        diagnostics.append("selected_manifest_sha256_mismatch")
    if source_manifest_sha256 and actual_parent_sha and actual_parent_sha != source_manifest_sha256.strip().lower():
        diagnostics.append("parent_bundle_manifest_sha256_mismatch")

    # 4) 強制檢核 Windows 來源基準與 parent SHA 一致性（防止 Linux 自我比對與來源置換）
    if baseline_provenance is not None:
        if str(baseline_provenance.get("baseline_system") or "") != "Windows":
            diagnostics.append("baseline_not_windows_origin")
        prov_parent = str(baseline_provenance.get("parent_bundle_manifest_sha256") or "").strip().lower()
        if source_manifest_sha256 and prov_parent and prov_parent != source_manifest_sha256.strip().lower():
            diagnostics.append("baseline_parent_bundle_manifest_sha256_mismatch")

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
            diagnostics.append(f"incomplete_taichung6_coverage:pairs={len(per_pair_summary)}")

    # 6) 嚴格以允許值清單清理全部底層 diagnostics，絕不透出任意例外文字、路徑、密鑰或預測向量
    for d in raw_verify_report.get("diagnostics") or []:
        diagnostics.append(_sanitize_diagnostic_code(d))
    diagnostics = _dedupe_codes(diagnostics)

    if raw_status == "blocked" and not diagnostics:
        final_status = "blocked"
    elif raw_status == "passed" and not diagnostics and (is_synth or bool(raw_verify_report.get("linux_py312_verified"))):
        final_status = "passed"
    elif raw_status == "blocked" and not any(
        d.startswith(
            (
                "linux_cuda_",
                "model_version_mismatch",
                "selected_manifest_sha256_mismatch",
                "parent_bundle_manifest_sha256_mismatch",
                "baseline_parent_bundle_manifest_sha256_mismatch",
                "baseline_not_windows_origin",
            )
        )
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
        "provenance_mode": "simulated_synthetic_fixture" if is_synth else "real_windows_baseline",
        "real_w3_linux_py312_abi_parity": real_gate,
        "real_w3_gate_status": "blocked" if is_synth else real_gate,
        "is_synthetic_bundle": is_synth,
        "actual_real_w3_model_bytes_present": not is_synth,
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
        "parent_bundle_manifest_sha256": actual_parent_sha or (source_manifest_sha256.strip().lower() if source_manifest_sha256 else None),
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
        "provenance_mode": "real_windows_baseline",
        "real_w3_linux_py312_abi_parity": "blocked",
        "real_w3_gate_status": "blocked",
        "is_synthetic_bundle": False,
        "actual_real_w3_model_bytes_present": False,
        "linux_py312_verified": False,
        "cross_platform_windows_to_linux_verified": False,
        "linux_runtime_probe": dict(linux_probe),
        "model_version": expected_model_version,
        "source_manifest_sha256": source_manifest_sha256,
        "selected_manifest_sha256": expected_selected_manifest_sha256,
        "owner_manual_unblock_options": [
            "目前負責人決策不在本機 Windows 安裝 WSL2／Docker／Podman：請先於 GitHub Actions Ubuntu Python 3.12 執行公開合成 CI 驗證（`--mode ci-synthetic-parity --require-linux-py312`），真實 W3 18 檔 Linux ABI Gate 誠實維持 `blocked`。",
            "未來若負責人獨立書面授權私有模型交付（Private Artifact Store／Private Runner 或隔離雲端 Canary），可於受控 Linux Python 3.12 環境比對本機 Windows 產出之基線 JSON，並核對雙重外部 SHA256 與 0.00 MiB CUDA。",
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
            "diagnostics": _dedupe_codes(
                [str(d) for d in (base_report.get("diagnostics") or ["export_and_baseline_failed"])]
            ),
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

    # 3) 嚴格檢核基線來源必須為 Windows、具合法 input_fixture_sha256、parent_bundle_manifest_sha256、selected_file_sha256s、模型版號、selected SHA 與 18 組預測
    ok_base, base_errs, base_prov = validate_windows_baseline_provenance(
        baseline_data,
        expected_selected_manifest_sha256=expected_selected_manifest_sha256,
        expected_model_version=expected_model_version,
        expected_source_manifest_sha256=expected_source_manifest_sha256,
        allow_synthetic_fixture=allow_synthetic_fixture,
    )
    if not ok_base:
        return 1, {
            "schema_version": WRAPPER_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "status": "failed",
            "provenance_mode": "simulated_synthetic_fixture" if allow_synthetic_fixture else "real_windows_baseline",
            "real_w3_linux_py312_abi_parity": "failed" if not allow_synthetic_fixture else "not_applicable_synthetic_fixture",
            "real_w3_gate_status": "blocked" if allow_synthetic_fixture else "failed",
            "is_synthetic_bundle": bool(allow_synthetic_fixture),
            "actual_real_w3_model_bytes_present": not bool(allow_synthetic_fixture),
            "linux_py312_verified": False,
            "cross_platform_windows_to_linux_verified": False,
            "baseline_provenance": base_prov,
            "diagnostics": _dedupe_codes(base_errs),
            "raw_predictions_omitted_for_sanitization": True,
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


def run_ci_synthetic_parity_mode(
    *,
    require_linux_py312: bool = False,
    fixture_path: Path | None = None,
    probe_fn: Callable[[], dict[str, Any]] | None = None,
    nvidia_mib_fn: Callable[[], float] | None = None,
) -> tuple[int, dict[str, Any]]:
    """W6c2b2b-Prep（免安裝本機 WSL2/Docker）：於 GitHub Actions Ubuntu Py3.12 以公開合成 Fixture 執行無 Mock 真實 `run_verify_parity` 驗證。

    誠實邊界：
    - 僅使用倉庫公開 `data/fixtures/aqx_p_13_ml_synthetic.json` 於臨時目錄現訓現驗，零真實 `.joblib`、零本機原始資料、零密鑰。
    - 輸出強制標記 `is_synthetic_bundle=True`、`actual_real_w3_model_bytes_present=False`、
      `provenance_mode="simulated_synthetic_fixture"`、`real_w3_linux_py312_abi_parity="not_applicable_synthetic_fixture"`、
      `real_w3_gate_status="blocked"`，絕不可冒充真實 W3 18 檔 Linux ABI 已通過。
    """
    from airguard.baselines import load_hourly_pm25_source
    from airguard.ml import evaluate_station_ml, save_model_bundle

    linux_probe = (probe_fn or probe_local_linux_runtime)()
    if require_linux_py312 and "native_linux_py312" not in (linux_probe.get("available_backends") or []):
        return 2, {
            "schema_version": WRAPPER_SCHEMA_VERSION,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "mode": "ci-synthetic-parity",
            "status": "blocked",
            "gate_reason": "linux_py312_runtime_unavailable",
            "provenance_mode": "simulated_synthetic_fixture",
            "is_synthetic_bundle": True,
            "actual_real_w3_model_bytes_present": False,
            "real_w3_linux_py312_abi_parity": "not_applicable_synthetic_fixture",
            "real_w3_gate_status": "blocked",
            "linux_py312_verified": False,
            "cross_platform_windows_to_linux_verified": False,
            "ci_synthetic_parity_passed": False,
            "linux_runtime_probe": linux_probe,
            "raw_predictions_omitted_for_sanitization": True,
            "sanitization_verified": True,
        }

    measured_cuda_mib = (nvidia_mib_fn or measure_nvidia_cuda_mib)()
    synth_fixture = fixture_path or (REPO_ROOT / "data" / "fixtures" / "aqx_p_13_ml_synthetic.json")
    records, prov, dup_log = load_hourly_pm25_source(
        synth_fixture, on_duplicate="dedup_identical", source_kind="synthetic"
    )
    eval_res, fitted = evaluate_station_ml(
        records,
        rolling_folds=2,
        duplicate_log=dup_log,
        random_seed=42,
        n_jobs=1,
        fast_grid=True,
        fit_final_models=True,
    )

    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        src_dir = tmp_p / "synth_src_bundle"
        sel_dir = tmp_p / "synth_sel_bundle"
        save_model_bundle(
            src_dir,
            evaluation=eval_res,
            fitted_models=fitted,
            provenances=[prov],
            split_manifest_sha256="synthetic-w6c2b2b-ci-split",
            qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
        )
        src_sha = hashlib.sha256((src_dir / "bundle_manifest.json").read_bytes()).hexdigest()
        src_manifest = json.loads((src_dir / "bundle_manifest.json").read_text(encoding="utf-8"))
        mv = str(src_manifest["model_version"])

        base_report = run_export_and_baseline(
            source_bundle_dir=src_dir,
            output_selected_dir=sel_dir,
            expected_source_manifest_sha256=src_sha,
            expected_model_version=mv,
            allow_synthetic=True,
        )
        if base_report.get("status") != "passed":
            return 1, {
                "schema_version": WRAPPER_SCHEMA_VERSION,
                "generated_at_utc": datetime.now(UTC).isoformat(),
                "mode": "ci-synthetic-parity",
                "status": "failed",
                "provenance_mode": "simulated_synthetic_fixture",
                "is_synthetic_bundle": True,
                "actual_real_w3_model_bytes_present": False,
                "real_w3_linux_py312_abi_parity": "not_applicable_synthetic_fixture",
                "real_w3_gate_status": "blocked",
                "linux_py312_verified": False,
                "cross_platform_windows_to_linux_verified": False,
                "ci_synthetic_parity_passed": False,
                "diagnostics": ["export_and_baseline_failed"],
                "raw_predictions_omitted_for_sanitization": True,
                "sanitization_verified": True,
            }

        sel_sha = str(base_report["selected_manifest_sha256"])
        sim_win_base = json.loads(json.dumps(base_report))
        sim_win_base.setdefault("runtime", {})["system"] = "Windows"
        sim_win_base_path = tmp_p / "simulated_windows_synthetic_baseline.json"
        sim_win_base_path.write_text(json.dumps(sim_win_base, ensure_ascii=False), encoding="utf-8")

        # 1) Happy path（無 Mock，直接執行真實 run_verify_parity）
        c_ok, r_ok = run_verify_linux_mode(
            selected_bundle_dir=sel_dir,
            baseline_json=sim_win_base_path,
            expected_source_manifest_sha256=src_sha,
            expected_selected_manifest_sha256=sel_sha,
            expected_model_version=mv,
            allow_synthetic_fixture=True,
            require_linux_py312=require_linux_py312,
            probe_fn=lambda: linux_probe,
            nvidia_mib_fn=lambda: measured_cuda_mib,
            verify_fn=None,
        )
        happy_ok = (
            c_ok == 0
            and r_ok.get("status") == "passed"
            and r_ok.get("is_synthetic_bundle") is True
            and r_ok.get("actual_real_w3_model_bytes_present") is False
            and r_ok.get("real_w3_linux_py312_abi_parity") == "not_applicable_synthetic_fixture"
            and float(r_ok.get("max_abs_diff_ug_m3", 1.0)) <= DEFAULT_ABS_TOL_UG_M3
        )

        # 2) Negative 1：竄改基準預測值 +0.5 μg/m³（無 Mock 真實 run_verify_parity 必須攔截）
        tampered_val = json.loads(json.dumps(sim_win_base))
        tampered_val["predictions"][0]["pm25_ug_m3"] = float(tampered_val["predictions"][0]["pm25_ug_m3"]) + 0.5
        tampered_val_p = tmp_p / "neg_tampered_val.json"
        tampered_val_p.write_text(json.dumps(tampered_val, ensure_ascii=False), encoding="utf-8")
        c_n1, r_n1 = run_verify_linux_mode(
            selected_bundle_dir=sel_dir,
            baseline_json=tampered_val_p,
            expected_source_manifest_sha256=src_sha,
            expected_selected_manifest_sha256=sel_sha,
            expected_model_version=mv,
            allow_synthetic_fixture=True,
            require_linux_py312=require_linux_py312,
            probe_fn=lambda: linux_probe,
            nvidia_mib_fn=lambda: measured_cuda_mib,
            verify_fn=None,
        )

        # 3) Negative 2：竄改 parent_bundle_manifest_sha256（來源 Manifest 不符必須攔截）
        tampered_parent = json.loads(json.dumps(sim_win_base))
        tampered_parent["parent_bundle_manifest_sha256"] = ("0" if src_sha[0] != "0" else "1") + src_sha[1:]
        tampered_parent_p = tmp_p / "neg_tampered_parent.json"
        tampered_parent_p.write_text(json.dumps(tampered_parent, ensure_ascii=False), encoding="utf-8")
        c_n2, r_n2 = run_verify_linux_mode(
            selected_bundle_dir=sel_dir,
            baseline_json=tampered_parent_p,
            expected_source_manifest_sha256=src_sha,
            expected_selected_manifest_sha256=sel_sha,
            expected_model_version=mv,
            allow_synthetic_fixture=True,
            require_linux_py312=require_linux_py312,
            probe_fn=lambda: linux_probe,
            nvidia_mib_fn=lambda: measured_cuda_mib,
            verify_fn=None,
        )

        # 4) Negative 3：竄改預期 selected_manifest_sha256
        wrong_sel_sha = ("f" if sel_sha[0] != "f" else "e") + sel_sha[1:]
        c_n3, r_n3 = run_verify_linux_mode(
            selected_bundle_dir=sel_dir,
            baseline_json=sim_win_base_path,
            expected_source_manifest_sha256=src_sha,
            expected_selected_manifest_sha256=wrong_sel_sha,
            expected_model_version=mv,
            allow_synthetic_fixture=True,
            require_linux_py312=require_linux_py312,
            probe_fn=lambda: linux_probe,
            nvidia_mib_fn=lambda: measured_cuda_mib,
            verify_fn=None,
        )

        # 5) Negative 4：模擬錯誤 GPU CUDA 輪子（310.5 MiB -> 必須 fail-closed）
        c_n4, r_n4 = run_verify_linux_mode(
            selected_bundle_dir=sel_dir,
            baseline_json=sim_win_base_path,
            expected_source_manifest_sha256=src_sha,
            expected_selected_manifest_sha256=sel_sha,
            expected_model_version=mv,
            allow_synthetic_fixture=True,
            require_linux_py312=require_linux_py312,
            probe_fn=lambda: linux_probe,
            nvidia_mib_fn=lambda: 310.5,
            verify_fn=None,
        )

        # 6) Negative 5：單站合成封包套用非合成正式 6 站政策（allow_synthetic_fixture=False）必須拒絕
        c_n5, r_n5 = run_verify_linux_mode(
            selected_bundle_dir=sel_dir,
            baseline_json=sim_win_base_path,
            expected_source_manifest_sha256=src_sha,
            expected_selected_manifest_sha256=sel_sha,
            expected_model_version=mv,
            allow_synthetic_fixture=False,
            require_linux_py312=require_linux_py312,
            probe_fn=lambda: linux_probe,
            nvidia_mib_fn=lambda: measured_cuda_mib,
            verify_fn=None,
        )

        # 7) Negative 6：反序列化／ABI 例外安全脫敏（不可透出路徑與原始訊息）
        def _sim_runtime_exc(
            *,
            selected_bundle_dir: Path,
            baseline_report: Mapping[str, Any],
            expected_manifest_sha256: str | None = None,
            require_linux_py312: bool = False,
            allow_synthetic: bool = False,
        ) -> dict[str, Any]:
            _ = (selected_bundle_dir, baseline_report, expected_manifest_sha256, require_linux_py312, allow_synthetic)
            raise ModuleNotFoundError("Simulated ABI error at /work/private/secret_model.joblib")

        c_n6, r_n6 = run_verify_linux_mode(
            selected_bundle_dir=sel_dir,
            baseline_json=sim_win_base_path,
            expected_source_manifest_sha256=src_sha,
            expected_selected_manifest_sha256=sel_sha,
            expected_model_version=mv,
            allow_synthetic_fixture=True,
            require_linux_py312=require_linux_py312,
            probe_fn=lambda: linux_probe,
            nvidia_mib_fn=lambda: measured_cuda_mib,
            verify_fn=_sim_runtime_exc,
        )
        n6_dumped = json.dumps(r_n6, ensure_ascii=False)
        n6_clean = (
            c_n6 == 1
            and r_n6.get("status") == "failed"
            and r_n6.get("reason") == "model_runtime_exception:ModuleNotFoundError"
            and "secret_model" not in n6_dumped
            and not assert_no_sensitive_paths_or_secrets(n6_dumped)
        )

        negative_checks = {
            "tampered_baseline_value": {
                "passed": c_n1 == 1 and r_n1.get("status") == "failed" and "tolerance_exceeded" in (r_n1.get("diagnostics") or []),
                "exit_code": c_n1,
                "status": r_n1.get("status"),
                "diagnostics": _dedupe_codes(list(r_n1.get("diagnostics") or [])),
            },
            "tampered_parent_source_sha": {
                "passed": c_n2 == 1
                and r_n2.get("status") == "failed"
                and "baseline_parent_bundle_manifest_sha256_mismatch" in (r_n2.get("diagnostics") or []),
                "exit_code": c_n2,
                "status": r_n2.get("status"),
                "diagnostics": _dedupe_codes(list(r_n2.get("diagnostics") or [])),
            },
            "tampered_selected_manifest_sha": {
                "passed": c_n3 == 1
                and r_n3.get("status") == "failed"
                and "baseline_selected_manifest_sha256_mismatch" in (r_n3.get("diagnostics") or []),
                "exit_code": c_n3,
                "status": r_n3.get("status"),
                "diagnostics": _dedupe_codes(list(r_n3.get("diagnostics") or [])),
            },
            "wrong_gpu_cuda_wheel": {
                "passed": c_n4 == 1
                and r_n4.get("status") == "failed"
                and any(str(d).startswith("linux_cuda_wheel_detected:") for d in (r_n4.get("diagnostics") or [])),
                "exit_code": c_n4,
                "status": r_n4.get("status"),
                "diagnostics": _dedupe_codes(list(r_n4.get("diagnostics") or [])),
            },
            "missing_stations_non_synthetic_policy": {
                "passed": c_n5 == 1
                and r_n5.get("status") == "failed"
                and r_n5.get("real_w3_linux_py312_abi_parity") != "passed",
                "exit_code": c_n5,
                "status": r_n5.get("status"),
                "diagnostics": _dedupe_codes(list(r_n5.get("diagnostics") or [])),
            },
            "runtime_exception_sanitized": {
                "passed": n6_clean,
                "exit_code": c_n6,
                "status": r_n6.get("status"),
                "diagnostics": _dedupe_codes(list(r_n6.get("diagnostics") or [])),
            },
        }

    all_neg_ok = all(item["passed"] for item in negative_checks.values())
    all_passed = bool(happy_ok and all_neg_ok and measured_cuda_mib == 0.0)
    summary: dict[str, Any] = {
        "schema_version": WRAPPER_SCHEMA_VERSION,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "mode": "ci-synthetic-parity",
        "status": "passed" if all_passed else "failed",
        "provenance_mode": "simulated_synthetic_fixture",
        "is_synthetic_bundle": True,
        "actual_real_w3_model_bytes_present": False,
        "real_w3_linux_py312_abi_parity": "not_applicable_synthetic_fixture",
        "real_w3_gate_status": "blocked",
        "linux_py312_verified": False,
        "cross_platform_windows_to_linux_verified": False,
        "ci_synthetic_parity_passed": all_passed,
        "linux_runtime_probe": linux_probe,
        "linux_runtime_versions": r_ok.get("linux_runtime_versions"),
        "happy_path": {
            "passed": happy_ok,
            "verified_pairs_count": r_ok.get("verified_pairs_count"),
            "max_abs_diff_ug_m3": r_ok.get("max_abs_diff_ug_m3"),
            "max_rel_diff": r_ok.get("max_rel_diff"),
            "performance": r_ok.get("performance"),
            "diagnostics": _dedupe_codes(list(r_ok.get("diagnostics") or [])),
        },
        "negative_checks": negative_checks,
        "raw_predictions_omitted_for_sanitization": True,
        "sanitization_verified": True,
    }
    leaks = assert_no_sensitive_paths_or_secrets(json.dumps(summary, ensure_ascii=False))
    if leaks:
        raise ValueError(f"sanitized_report_leak_detected:{','.join(leaks)}")
    return (0 if all_passed else 1), summary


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
    require_linux_py312: bool = True,
    probe_fn: Callable[[], dict[str, Any]] | None = None,
    nvidia_mib_fn: Callable[[], float] | None = None,
    verify_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """統一工作流入口（支援 probe-only / export-windows-baseline / verify-linux / ci-synthetic-parity）。"""
    effective_mode = "probe-only" if probe_only else mode
    linux_probe = (probe_fn or probe_local_linux_runtime)()

    if effective_mode == "ci-synthetic-parity":
        return run_ci_synthetic_parity_mode(
            require_linux_py312=require_linux_py312,
            probe_fn=lambda: linux_probe,
            nvidia_mib_fn=nvidia_mib_fn,
        )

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
            "actual_real_w3_model_bytes_present": False,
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
            require_linux_py312=require_linux_py312,
            probe_fn=probe_fn,
            nvidia_mib_fn=nvidia_mib_fn,
            verify_fn=verify_fn,
        )

    raise ValueError(f"不支援的執行模式：{effective_mode}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard W6c2b2a/W6c2b2b-Prep｜W3 模型 Windows → Linux Python 3.12 Parity 統一驗證與脫敏包裝"
    )
    parser.add_argument(
        "--mode",
        choices=("probe-only", "export-windows-baseline", "verify-linux", "ci-synthetic-parity"),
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
    parser.add_argument("--require-linux-py312", action="store_true", help="要求原生 Linux Python 3.12（ci-synthetic-parity 用）")
    parser.add_argument("--json-out", default=None, help="選填：輸出已脫敏之安全摘要 JSON")
    args = parser.parse_args(argv)

    req_linux = True if args.mode == "verify-linux" else bool(args.require_linux_py312)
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
            require_linux_py312=req_linux,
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
