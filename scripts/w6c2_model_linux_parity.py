#!/usr/bin/env python3
"""W6c2a｜真實 W3 精選 18 模型匯出、跨平台（Windows vs Linux Python 3.12）數值一致性驗證工具（零密鑰、不含任何模型檔）。

用途：
1. `--mode export-and-baseline`：
   - 從既有 W3 封包以 `export_selected_model_bundle()` 匯出僅含精選 18 組最佳模型之最小封包（`bundle_scope="selected_best_only"`），
     嚴格驗證來源 Manifest SHA256、`test_excluded=true` 與 42 維特徵順序。
   - 以完全確定性、嚴格因果之 48 小時固定觀測輸入（附 `input_fixture_sha256`）載入並執行全站 × 1/3/6h 推論，
     記錄模型版本、每檔 SHA256、執行環境套件版本、冷啟動載入時間、推論延遲、峰值記憶體與逐站逐時距預測基線 JSON。
2. `--mode verify-parity`：
   - 於目標環境（例如 Linux x86_64 Python 3.12 容器）在強制核對 `--expected-manifest-sha256`（絕不任意反序列化未鎖定檔案或 URL）後，
     重跑同一固定因果輸入，逐站逐時距計算絕對／相對誤差並與容差（預設 `abs_tol=1e-4`, `rel_tol=1e-4`）比對。
   - 若指定 `--require-linux-py312` 但非 Linux Python 3.12 環境，回傳 `status="blocked"`（exit code 2），絕不以 Windows 或合成資料冒充 Linux ABI 通過。

安全邊界：
- 嚴禁傳入遠端 URL（`http://`/`https://`）作為模型來源。
- 非合成封包未提供負責人核准之 SHA256 時預設拒絕（`blocked`, exit 2），不可依未鎖定 Manifest 自述可信。
- 退出碼：`0` passed、`1` failed、`2` blocked。
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib.metadata
import json
import math
import platform
import re
import sys
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from airguard.features import FEATURE_NAMES, FEATURE_SCHEMA_VERSION  # noqa: E402
from airguard.ml import (  # noqa: E402
    ALLOWED_HORIZONS,
    ModelCompatibilityError,
    PM25ForecastService,
    export_selected_model_bundle,
)

UTC = timezone.utc
PARITY_SCHEMA_VERSION = "w6c2.model_parity.v1"
FIXED_PARITY_ORIGIN_UTC = datetime(2026, 12, 1, 6, 0, 0, tzinfo=UTC)
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_ABS_TOL_UG_M3 = 1e-4
DEFAULT_REL_TOL = 1e-4
OFFICIAL_TAICHUNG_STATIONS: tuple[str, ...] = ("28", "29", "30", "31", "32", "88")
EXPECTED_OFFICIAL_PAIRS: frozenset[tuple[str, int]] = frozenset(
    (sid, h) for sid in OFFICIAL_TAICHUNG_STATIONS for h in ALLOWED_HORIZONS
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_local_dir_arg(raw: str, *, field_name: str) -> Path:
    text = (raw or "").strip()
    if not text:
        raise ValueError(f"{field_name} 不可為空")
    lower = text.lower()
    if lower.startswith(("http://", "https://", "s3://", "gs://", "ftp://")):
        raise ValueError(f"{field_name} 禁止傳入遠端 URL，僅允許已檢核之本機受控目錄")
    return Path(text)


def _validate_sha256_hex(raw: str | None, *, field_name: str) -> str | None:
    text = (raw or "").strip().lower()
    if not text:
        return None
    if not SHA256_HEX_RE.fullmatch(text):
        raise ValueError(f"{field_name} 必須為 64 位十六進位 SHA256")
    return text


def _detect_xgboost_distribution() -> str:
    for dist_name in ("xgboost-cpu", "xgboost"):
        try:
            ver = importlib.metadata.version(dist_name)
            return f"{dist_name}=={ver}"
        except importlib.metadata.PackageNotFoundError:
            continue
    return "not_installed"


def _get_peak_rss_mib() -> float | None:
    try:
        import resource  # type: ignore[import-not-found]

        usage = resource.getrusage(resource.RUSAGE_SELF)
        # Linux ru_maxrss is KiB; macOS is bytes
        if sys.platform == "darwin":
            return round(float(usage.ru_maxrss) / (1024.0 * 1024.0), 2)
        return round(float(usage.ru_maxrss) / 1024.0, 2)
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            handle_fn = ctypes.windll.kernel32.GetCurrentProcess  # type: ignore[attr-defined]
            handle_fn.restype = ctypes.c_void_p
            handle = handle_fn()
            k32_mem = ctypes.windll.kernel32.K32GetProcessMemoryInfo  # type: ignore[attr-defined]
            k32_mem.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
            k32_mem.restype = ctypes.c_int
            ok = k32_mem(handle, ctypes.byref(counters), counters.cb)
            if ok:
                return round(float(counters.PeakWorkingSetSize) / (1024.0 * 1024.0), 2)
        except Exception:
            return None
    return None


def collect_runtime_environment() -> dict[str, Any]:
    versions: dict[str, str] = {}
    for pkg in ("numpy", "scipy", "scikit-learn", "joblib", "xgboost"):
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            if pkg == "xgboost":
                try:
                    versions[pkg] = importlib.metadata.version("xgboost-cpu")
                except importlib.metadata.PackageNotFoundError:
                    versions[pkg] = "not_installed"
            else:
                versions[pkg] = "not_installed"
    return {
        "python": platform.python_version(),
        "python_minor": f"{sys.version_info.major}.{sys.version_info.minor}",
        "system": platform.system(),
        "machine": platform.machine(),
        "platform": platform.platform(),
        "xgboost_distribution": _detect_xgboost_distribution(),
        "packages": versions,
    }


def build_deterministic_causal_fixture(
    station_ids: Sequence[str],
    *,
    origin_at_utc: datetime = FIXED_PARITY_ORIGIN_UTC,
    hours: int = 48,
) -> tuple[dict[str, list[dict[str, Any]]], str]:
    """建構完全確定性、嚴格因果（observed_at <= origin_at_utc）之固定 48h 測試觀測輸入與 SHA256。"""
    fixture: dict[str, list[dict[str, Any]]] = {}
    for sid in sorted(str(s) for s in station_ids):
        seed_offset = sum(ord(ch) for ch in sid) % 11
        rows: list[dict[str, Any]] = []
        for idx in range(hours):
            ts = origin_at_utc - timedelta(hours=(hours - 1 - idx))
            # 嚴格因果、包含 1 筆缺值（非 lag_0h）與平滑日夜週期，驗證補值與 42 維特徵一致
            if idx == hours - 10:
                val: float | None = None
                qflag = "missing"
            else:
                diurnal = 6.5 * math.sin(2.0 * math.pi * (ts.hour + seed_offset) / 24.0)
                trend = 0.15 * idx
                val = round(max(4.0, 18.0 + seed_offset * 0.9 + diurnal + trend), 4)
                qflag = "ok"
            rows.append(
                {
                    "source_id": "AQX_P_13",
                    "station_id": sid,
                    "pollutant": "PM2.5",
                    "value_ug_m3": val,
                    "unit": "μg/m³",
                    "quality_flag": qflag,
                    "observed_at_utc": ts.isoformat(),
                    "averaging_window": "hourly",
                }
            )
        fixture[sid] = rows
    canonical_bytes = json.dumps(fixture, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return fixture, hashlib.sha256(canonical_bytes).hexdigest()


def _is_manifest_synthetic(manifest: Mapping[str, Any]) -> bool:
    origin = str(manifest.get("data_origin") or "").strip().lower()
    mv = str(manifest.get("model_version") or "").strip().lower()
    return origin in {"synthetic", "synthetic_fixture"} or "syntheti" in mv


def _validate_bundle_coverage_and_schema(
    manifest: Mapping[str, Any],
    *,
    selected_file_hashes: Mapping[str, str],
    is_synth: bool,
) -> list[str]:
    """嚴格檢核 42 維特徵規格、以及非合成正式 W3 之臺中六站 × 1/3/6h（18 組）完整覆蓋契約。"""
    errs: list[str] = []
    fs = manifest.get("feature_schema") if isinstance(manifest.get("feature_schema"), Mapping) else {}
    fs_ver = fs.get("feature_schema_version") or fs.get("schema_version") or fs.get("version")
    fs_names = fs.get("feature_names")
    if fs_ver != FEATURE_SCHEMA_VERSION:
        errs.append(f"feature_schema_version 不符（預期 {FEATURE_SCHEMA_VERSION!r}，實測 {fs_ver!r}）")
    if not isinstance(fs_names, list) or len(fs_names) != len(FEATURE_NAMES) or tuple(fs_names) != FEATURE_NAMES:
        errs.append(f"42 維特徵名稱或順序與 {FEATURE_SCHEMA_VERSION} 不符")

    stations = manifest.get("stations") if isinstance(manifest.get("stations"), Mapping) else {}
    station_ids = sorted(str(s) for s in stations.keys())
    if not station_ids:
        errs.append("bundle_manifest.json 未宣告任何測站")
        return errs

    if not is_synth:
        expected_set = set(OFFICIAL_TAICHUNG_STATIONS)
        actual_set = set(station_ids)
        if actual_set != expected_set:
            missing_s = sorted(expected_set - actual_set)
            extra_s = sorted(actual_set - expected_set)
            errs.append(
                f"正式非合成 W3 封包必須精確涵蓋臺中六站 {list(OFFICIAL_TAICHUNG_STATIONS)}"
                f"（缺少：{missing_s}，多餘：{extra_s}）"
            )

    expected_stations_check = list(OFFICIAL_TAICHUNG_STATIONS) if not is_synth else station_ids
    seen_files: set[str] = set()
    pair_count = 0
    for sid in expected_stations_check:
        st_meta = stations.get(sid)
        if not isinstance(st_meta, Mapping):
            continue
        horizons_meta = st_meta.get("horizons") if isinstance(st_meta.get("horizons"), Mapping) else {}
        for h in ALLOWED_HORIZONS:
            h_key = f"{h}h"
            h_meta = horizons_meta.get(h_key)
            if not isinstance(h_meta, Mapping):
                errs.append(f"測站 {sid} 缺少 {h_key} 時距模型定義")
                continue
            best = str(h_meta.get("selected_best_ml_model") or "").strip()
            m_meta = (h_meta.get("models") or {}).get(best) if isinstance(h_meta.get("models"), Mapping) else None
            if not best or not isinstance(m_meta, Mapping):
                errs.append(f"測站 {sid} {h_key} 缺少最佳模型 {best!r} 元資料")
                continue
            fname = str(m_meta.get("file") or "").strip()
            if not fname or fname not in selected_file_hashes:
                errs.append(f"測站 {sid} {h_key} 最佳模型檔案缺失：{fname!r}")
                continue
            if fname in seen_files:
                errs.append(f"偵測到重複共用模型檔案：{fname!r}")
                continue
            seen_files.add(fname)
            pair_count += 1

    if not is_synth:
        if pair_count != len(EXPECTED_OFFICIAL_PAIRS) or len(selected_file_hashes) != len(EXPECTED_OFFICIAL_PAIRS):
            errs.append(
                f"正式非合成 W3 封包必須精確具備 18 組（6 站 × 3 時距）唯一最佳模型檔案"
                f"（實測 pair_count={pair_count}, files={len(selected_file_hashes)}）"
            )
    return errs


def _collect_selected_file_hashes(bundle_dir: Path, manifest: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    stations = manifest.get("stations") or {}
    for sid in sorted(stations.keys()):
        st_meta = stations[sid]
        for h_key in sorted((st_meta.get("horizons") or {}).keys()):
            h_meta = st_meta["horizons"][h_key]
            best = str(h_meta.get("selected_best_ml_model") or "")
            m_meta = (h_meta.get("models") or {}).get(best) or {}
            fname = str(m_meta.get("file") or "")
            if fname:
                fpath = bundle_dir / fname
                if fpath.is_file():
                    out[fname] = _sha256_file(fpath)
    return out


def run_export_and_baseline(
    *,
    source_bundle_dir: Path,
    output_selected_dir: Path | None = None,
    expected_source_manifest_sha256: str | None = None,
    expected_model_version: str | None = None,
    allow_synthetic: bool = False,
    origin_at_utc: datetime = FIXED_PARITY_ORIGIN_UTC,
) -> dict[str, Any]:
    """匯出精選最佳模型並於目前執行環境產生確定性推論基線（記錄 SHA、延遲、記憶體與 18 組預測）。"""
    executed_at_utc = datetime.now(UTC).isoformat()
    runtime = collect_runtime_environment()
    manifest_path = source_bundle_dir / "bundle_manifest.json"
    if not manifest_path.is_file():
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "export_and_baseline",
            "executed_at_utc": executed_at_utc,
            "status": "blocked",
            "reason": "model_artifact_missing",
            "runtime": runtime,
            "diagnostics": ["來源目錄缺少 bundle_manifest.json，無法匯出或建立基線。"],
        }

    src_manifest_sha = _sha256_file(manifest_path)
    src_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    is_synth = _is_manifest_synthetic(src_manifest)
    if is_synth and not allow_synthetic:
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "export_and_baseline",
            "executed_at_utc": executed_at_utc,
            "status": "blocked",
            "reason": "synthetic_bundle_disallowed_without_flag",
            "is_synthetic_bundle": True,
            "runtime": runtime,
            "diagnostics": ["預設拒絕以合成測試封包冒充真實 W3 模型；僅離線測試可傳入 --allow-synthetic。"],
        }

    pinned_src_sha = _validate_sha256_hex(
        expected_source_manifest_sha256, field_name="expected_source_manifest_sha256"
    )
    if not is_synth and pinned_src_sha is None:
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "export_and_baseline",
            "executed_at_utc": executed_at_utc,
            "status": "blocked",
            "reason": "manifest_not_pinned_by_owner",
            "is_synthetic_bundle": False,
            "runtime": runtime,
            "diagnostics": ["非合成封包必須明確傳入負責人核准之 --expected-source-manifest-sha256。"],
        }
    if pinned_src_sha is not None and src_manifest_sha != pinned_src_sha:
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "export_and_baseline",
            "executed_at_utc": executed_at_utc,
            "status": "failed",
            "reason": "source_manifest_sha256_mismatch",
            "is_synthetic_bundle": is_synth,
            "runtime": runtime,
            "diagnostics": [f"來源 bundle_manifest.json SHA256 不符（預期 {pinned_src_sha}，實測 {src_manifest_sha}）。"],
        }
    if expected_model_version and str(src_manifest.get("model_version") or "") != expected_model_version:
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "export_and_baseline",
            "executed_at_utc": executed_at_utc,
            "status": "failed",
            "reason": "model_version_mismatch",
            "is_synthetic_bundle": is_synth,
            "runtime": runtime,
            "diagnostics": [
                f"model_version 不符（預期 {expected_model_version!r}，實測 {src_manifest.get('model_version')!r}）。"
            ],
        }

    if output_selected_dir is not None:
        export_info = export_selected_model_bundle(
            source_bundle_dir,
            output_selected_dir,
            expected_source_manifest_sha256=pinned_src_sha,
        )
        target_dir = output_selected_dir
        target_manifest_sha = str(export_info["bundle_manifest_sha256"])
        parent_manifest_sha = str(export_info["parent_bundle_manifest_sha256"])
    else:
        target_dir = source_bundle_dir
        target_manifest_sha = src_manifest_sha
        parent_manifest_sha = str(src_manifest.get("parent_bundle_manifest_sha256") or src_manifest_sha)

    target_manifest = json.loads((target_dir / "bundle_manifest.json").read_text(encoding="utf-8"))
    selected_file_hashes = _collect_selected_file_hashes(target_dir, target_manifest)
    cov_errs = _validate_bundle_coverage_and_schema(
        target_manifest,
        selected_file_hashes=selected_file_hashes,
        is_synth=is_synth,
    )
    if cov_errs:
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "export_and_baseline",
            "executed_at_utc": executed_at_utc,
            "status": "failed",
            "reason": "incomplete_or_invalid_bundle_coverage",
            "is_synthetic_bundle": is_synth,
            "runtime": runtime,
            "diagnostics": cov_errs,
        }

    station_ids = sorted(str(s) for s in (target_manifest.get("stations") or {}).keys())
    fixture, input_fixture_sha = build_deterministic_causal_fixture(station_ids, origin_at_utc=origin_at_utc)

    tracemalloc.start()
    t0 = time.perf_counter()
    svc = PM25ForecastService.load(
        target_dir,
        selected_only=True,
        expected_manifest_sha256=target_manifest_sha,
    )
    load_elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    predictions: list[dict[str, Any]] = []
    seen_pred_pairs: set[tuple[str, int]] = set()
    infer_latencies_ms: list[float] = []
    pred_errors: list[str] = []
    for sid in station_ids:
        t_inf0 = time.perf_counter()
        res = svc.predict(sid, origin_at_utc, fixture[sid], horizons=ALLOWED_HORIZONS)
        t_inf_ms = round((time.perf_counter() - t_inf0) * 1000.0, 3)
        infer_latencies_ms.append(t_inf_ms)
        if res.get("status") != "ok":
            pred_errors.append(f"測站 {sid} 推論失敗：{res.get('reason')}")
            continue
        station_horizons: list[int] = []
        for fc in res.get("forecasts") or []:
            if fc.get("status") != "ok" or fc.get("pm25_ug_m3") is None:
                pred_errors.append(f"測站 {sid} horizon={fc.get('horizon_h')} 預測狀態非 ok（{fc.get('status')}/{fc.get('reason')}）")
                continue
            pair = (str(fc["station_id"]), int(fc["horizon_h"]))
            if pair in seen_pred_pairs:
                pred_errors.append(f"偵測到重複預測組合：{pair}")
                continue
            seen_pred_pairs.add(pair)
            station_horizons.append(int(fc["horizon_h"]))
            predictions.append(
                {
                    "station_id": pair[0],
                    "horizon_h": pair[1],
                    "model_name": str(fc["model_name"]),
                    "model_version": str(fc["model_version"]),
                    "dataset_version": str(fc.get("dataset_version") or ""),
                    "pm25_ug_m3": float(fc["pm25_ug_m3"]),
                    "validation_mae_ug_m3": (fc.get("error_reference") or {}).get("mae_ug_m3"),
                }
            )
        if set(station_horizons) != set(ALLOWED_HORIZONS) or len(station_horizons) != len(ALLOWED_HORIZONS):
            pred_errors.append(f"測站 {sid} 未完整輸出 1/3/6h 預測（實測：{station_horizons}）")
    _, peak_py_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    if not is_synth and seen_pred_pairs != EXPECTED_OFFICIAL_PAIRS:
        pred_errors.append(
            f"正式非合成 W3 基線必須精確涵蓋 18 組（6 站 × 3 時距）預測（實測 {len(seen_pred_pairs)} 組）"
        )
    if pred_errors:
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "export_and_baseline",
            "executed_at_utc": executed_at_utc,
            "status": "failed",
            "reason": "incomplete_baseline_predictions",
            "is_synthetic_bundle": is_synth,
            "runtime": runtime,
            "diagnostics": pred_errors,
        }

    selected_disk_bytes = sum((target_dir / fn).stat().st_size for fn in selected_file_hashes) + (
        target_dir / "bundle_manifest.json"
    ).stat().st_size

    return {
        "schema_version": PARITY_SCHEMA_VERSION,
        "mode": "export_and_baseline",
        "executed_at_utc": executed_at_utc,
        "status": "passed",
        "reason": "baseline_generated",
        "is_synthetic_bundle": is_synth,
        "model_version": target_manifest.get("model_version"),
        "parent_bundle_manifest_sha256": parent_manifest_sha,
        "selected_manifest_sha256": target_manifest_sha,
        "split_manifest_sha256": target_manifest.get("split_manifest_sha256"),
        "feature_schema_version": (
            (target_manifest.get("feature_schema") or {}).get("feature_schema_version")
            or (target_manifest.get("feature_schema") or {}).get("schema_version")
            or (target_manifest.get("feature_schema") or {}).get("version")
        ),
        "feature_count": len((target_manifest.get("feature_schema") or {}).get("feature_names") or []),
        "origin_at_utc": origin_at_utc.isoformat(),
        "input_fixture_sha256": input_fixture_sha,
        "selected_model_count": len(selected_file_hashes),
        "selected_bundle_disk_mib": round(selected_disk_bytes / (1024.0 * 1024.0), 2),
        "selected_file_sha256s": selected_file_hashes,
        "runtime": runtime,
        "performance": {
            "cold_load_ms": load_elapsed_ms,
            "per_station_infer_ms_avg": round(sum(infer_latencies_ms) / len(infer_latencies_ms), 3) if infer_latencies_ms else None,
            "per_station_infer_ms_max": max(infer_latencies_ms) if infer_latencies_ms else None,
            "peak_tracemalloc_mib": round(peak_py_bytes / (1024.0 * 1024.0), 2),
            "peak_rss_mib": _get_peak_rss_mib(),
        },
        "predictions": predictions,
        "diagnostics": [],
    }


def run_verify_parity(
    *,
    selected_bundle_dir: Path,
    baseline_report: Mapping[str, Any],
    expected_manifest_sha256: str | None = None,
    abs_tol_ug_m3: float = DEFAULT_ABS_TOL_UG_M3,
    rel_tol: float = DEFAULT_REL_TOL,
    allow_synthetic: bool = False,
    require_linux_py312: bool = False,
) -> dict[str, Any]:
    """於目前執行環境載入精選封包並與基線 JSON 逐站逐時距核對 SHA256、ABI 與數值一致性。"""
    executed_at_utc = datetime.now(UTC).isoformat()
    runtime = collect_runtime_environment()

    if require_linux_py312 and (runtime["system"] != "Linux" or runtime["python_minor"] != "3.12"):
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "verify_parity",
            "executed_at_utc": executed_at_utc,
            "status": "blocked",
            "reason": "linux_py312_runtime_required",
            "linux_py312_verified": False,
            "runtime": runtime,
            "diagnostics": [
                f"目前執行環境為 {runtime['system']} Python {runtime['python']}，非 Linux Python 3.12；絕不冒充 Linux ABI 驗證通過。"
            ],
        }

    manifest_path = selected_bundle_dir / "bundle_manifest.json"
    if not manifest_path.is_file():
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "verify_parity",
            "executed_at_utc": executed_at_utc,
            "status": "blocked",
            "reason": "model_artifact_missing",
            "linux_py312_verified": False,
            "runtime": runtime,
            "diagnostics": ["目標目錄缺少 bundle_manifest.json。"],
        }

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    is_synth = _is_manifest_synthetic(manifest)
    if is_synth and not allow_synthetic:
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "verify_parity",
            "executed_at_utc": executed_at_utc,
            "status": "blocked",
            "reason": "synthetic_bundle_disallowed_without_flag",
            "is_synthetic_bundle": True,
            "linux_py312_verified": False,
            "runtime": runtime,
            "diagnostics": ["拒絕以合成封包冒充真實 W3 模型跨平台驗證。"],
        }

    pinned_sha = _validate_sha256_hex(expected_manifest_sha256, field_name="expected_manifest_sha256")
    if not is_synth and pinned_sha is None:
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "verify_parity",
            "executed_at_utc": executed_at_utc,
            "status": "blocked",
            "reason": "manifest_not_pinned_by_owner",
            "is_synthetic_bundle": False,
            "linux_py312_verified": False,
            "runtime": runtime,
            "diagnostics": ["非合成封包必須提供負責人核准之 --expected-manifest-sha256，不可自述可信。"],
        }

    actual_manifest_sha = _sha256_file(manifest_path)
    base_manifest_sha = str(baseline_report.get("selected_manifest_sha256") or "").strip().lower()
    actual_parent_sha = str(manifest.get("parent_bundle_manifest_sha256") or "").strip().lower()
    base_parent_sha = str(baseline_report.get("parent_bundle_manifest_sha256") or "").strip().lower()
    diagnostics: list[str] = []
    if pinned_sha is not None and actual_manifest_sha != pinned_sha:
        diagnostics.append("selected_manifest_sha256_mismatch")
    if base_manifest_sha and actual_manifest_sha != base_manifest_sha:
        diagnostics.append("baseline_selected_manifest_sha256_mismatch")
    if actual_parent_sha and base_parent_sha and actual_parent_sha != base_parent_sha:
        diagnostics.append("parent_bundle_manifest_sha256_mismatch")
    if diagnostics:
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "verify_parity",
            "executed_at_utc": executed_at_utc,
            "status": "failed",
            "reason": "parent_bundle_manifest_sha256_mismatch"
            if diagnostics == ["parent_bundle_manifest_sha256_mismatch"]
            else "manifest_sha256_mismatch",
            "is_synthetic_bundle": is_synth,
            "linux_py312_verified": False,
            "runtime": runtime,
            "diagnostics": diagnostics,
        }

    # 載入模型封包（強制 selected_only + manifest SHA 驗證）
    tracemalloc.start()
    t0 = time.perf_counter()
    try:
        svc = PM25ForecastService.load(
            selected_bundle_dir,
            selected_only=True,
            expected_manifest_sha256=pinned_sha or actual_manifest_sha,
        )
    except Exception as exc:
        tracemalloc.stop()
        err_code = f"model_load_failed:{type(exc).__name__}"
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "verify_parity",
            "executed_at_utc": executed_at_utc,
            "status": "failed",
            "reason": err_code,
            "is_synthetic_bundle": is_synth,
            "linux_py312_verified": False,
            "runtime": runtime,
            "diagnostics": [err_code],
        }
    load_elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    # 檢核每檔 .joblib SHA256、42 維特徵規格、模型版本與 6 站 × 3 時距（18 組）完整覆蓋
    actual_file_hashes = _collect_selected_file_hashes(selected_bundle_dir, manifest)
    cov_errs = _validate_bundle_coverage_and_schema(
        manifest,
        selected_file_hashes=actual_file_hashes,
        is_synth=is_synth,
    )
    if cov_errs:
        tracemalloc.stop()
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "verify_parity",
            "executed_at_utc": executed_at_utc,
            "status": "failed",
            "reason": "incomplete_or_invalid_bundle_coverage",
            "is_synthetic_bundle": is_synth,
            "linux_py312_verified": False,
            "runtime": runtime,
            "diagnostics": cov_errs,
        }

    if baseline_report.get("model_version") and str(manifest.get("model_version") or "") != str(baseline_report["model_version"]):
        tracemalloc.stop()
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "verify_parity",
            "executed_at_utc": executed_at_utc,
            "status": "failed",
            "reason": "model_version_mismatch",
            "is_synthetic_bundle": is_synth,
            "linux_py312_verified": False,
            "runtime": runtime,
            "diagnostics": [
                f"model_version 與基線不符（基線 {baseline_report['model_version']!r}，實測 {manifest.get('model_version')!r}）"
            ],
        }

    base_file_hashes = baseline_report.get("selected_file_sha256s") or {}
    if actual_file_hashes != base_file_hashes:
        tracemalloc.stop()
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "verify_parity",
            "executed_at_utc": executed_at_utc,
            "status": "failed",
            "reason": "selected_file_hashes_mismatch",
            "is_synthetic_bundle": is_synth,
            "linux_py312_verified": False,
            "runtime": runtime,
            "diagnostics": ["精選模型檔案集合或 SHA256 與基線不一致。"],
        }

    origin_dt = datetime.fromisoformat(str(baseline_report["origin_at_utc"])).astimezone(UTC)
    station_ids = sorted(str(s) for s in (manifest.get("stations") or {}).keys())
    fixture, actual_input_sha = build_deterministic_causal_fixture(station_ids, origin_at_utc=origin_dt)
    if actual_input_sha != baseline_report.get("input_fixture_sha256"):
        tracemalloc.stop()
        return {
            "schema_version": PARITY_SCHEMA_VERSION,
            "mode": "verify_parity",
            "executed_at_utc": executed_at_utc,
            "status": "failed",
            "reason": "input_fixture_sha256_mismatch",
            "is_synthetic_bundle": is_synth,
            "linux_py312_verified": False,
            "runtime": runtime,
            "diagnostics": ["固定因果輸入特徵雜湊與基線不符，無法進行公平數值一致性比對。"],
        }

    base_pred_map: dict[tuple[str, int], Mapping[str, Any]] = {}
    for p in baseline_report.get("predictions") or []:
        pair = (str(p["station_id"]), int(p["horizon_h"]))
        if pair in base_pred_map:
            diagnostics.append(f"基線包含重複之 (station_id, horizon_h) 紀錄：{pair}")
        else:
            base_pred_map[pair] = p
    if not is_synth and set(base_pred_map.keys()) != EXPECTED_OFFICIAL_PAIRS:
        diagnostics.append(
            f"正式非合成基線必須精確涵蓋臺中六站 × 1/3/6h 共 18 組（實測 {len(base_pred_map)} 組）"
        )

    comparisons: list[dict[str, Any]] = []
    seen_actual_pairs: set[tuple[str, int]] = set()
    infer_latencies_ms: list[float] = []
    max_abs_diff = 0.0
    max_rel_diff = 0.0
    abs_diffs: list[float] = []

    for sid in station_ids:
        t_inf0 = time.perf_counter()
        res = svc.predict(sid, origin_dt, fixture[sid], horizons=ALLOWED_HORIZONS)
        infer_latencies_ms.append(round((time.perf_counter() - t_inf0) * 1000.0, 3))
        if res.get("status") != "ok":
            diagnostics.append(f"測站 {sid} 推論失敗：{res.get('reason')}")
            continue
        station_horizons: list[int] = []
        for fc in res.get("forecasts") or []:
            if fc.get("status") != "ok" or fc.get("pm25_ug_m3") is None:
                diagnostics.append(f"測站 {sid} horizon={fc.get('horizon_h')} 推論狀態非 ok（{fc.get('status')}/{fc.get('reason')}）")
                continue
            key = (str(fc["station_id"]), int(fc["horizon_h"]))
            if key in seen_actual_pairs:
                diagnostics.append(f"實測推論包含重複組合：{key}")
                continue
            seen_actual_pairs.add(key)
            station_horizons.append(key[1])
            ref = base_pred_map.get(key)
            if ref is None:
                diagnostics.append(f"基線缺少 {key} 之對照紀錄")
                continue
            actual_v = float(fc["pm25_ug_m3"])
            ref_v = float(ref["pm25_ug_m3"])
            abs_d = abs(actual_v - ref_v)
            rel_d = abs_d / max(abs(ref_v), 1e-9)
            within_tol = abs_d <= (abs_tol_ug_m3 + rel_tol * abs(ref_v))
            max_abs_diff = max(max_abs_diff, abs_d)
            max_rel_diff = max(max_rel_diff, rel_d)
            abs_diffs.append(abs_d)
            if str(fc["model_name"]) != str(ref["model_name"]):
                diagnostics.append(f"{key} model_name 不一致（{fc['model_name']} vs {ref['model_name']}）")
            if not within_tol:
                diagnostics.append(
                    f"{key} 推論數值超出容差：actual={actual_v:.6f}, ref={ref_v:.6f}, abs_diff={abs_d:.6g} > tol"
                )
            comparisons.append(
                {
                    "station_id": key[0],
                    "horizon_h": key[1],
                    "model_name": str(fc["model_name"]),
                    "baseline_pm25_ug_m3": ref_v,
                    "actual_pm25_ug_m3": actual_v,
                    "abs_diff_ug_m3": round(abs_d, 8),
                    "rel_diff": round(rel_d, 8),
                    "within_tolerance": within_tol,
                }
            )
        if set(station_horizons) != set(ALLOWED_HORIZONS) or len(station_horizons) != len(ALLOWED_HORIZONS):
            diagnostics.append(f"測站 {sid} 未完整輸出 1/3/6h 預測（實測：{station_horizons}）")

    _, peak_py_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    if len(comparisons) != len(base_pred_map):
        diagnostics.append(f"比對筆數不符（預期 {len(base_pred_map)}，實測 {len(comparisons)}）")
    if not is_synth and (seen_actual_pairs != EXPECTED_OFFICIAL_PAIRS or len(comparisons) != len(EXPECTED_OFFICIAL_PAIRS)):
        diagnostics.append(
            f"正式非合成比對必須精確涵蓋 18 組唯一 (station_id, horizon_h)（實測 {len(comparisons)} 組）"
        )

    base_runtime = baseline_report.get("runtime") or {}
    abi_diffs: dict[str, dict[str, Any]] = {}
    if base_runtime.get("python_minor") != runtime["python_minor"]:
        abi_diffs["python_minor"] = {"baseline": base_runtime.get("python_minor"), "actual": runtime["python_minor"]}
    for pkg, act_ver in runtime["packages"].items():
        ref_ver = (base_runtime.get("packages") or {}).get(pkg)
        if ref_ver is not None and ref_ver != act_ver:
            abi_diffs[pkg] = {"baseline": ref_ver, "actual": act_ver}

    passed = len(diagnostics) == 0
    is_linux_312 = runtime["system"] == "Linux" and runtime["python_minor"] == "3.12"
    linux_verified = bool(
        passed
        and is_linux_312
        and not is_synth
        and seen_actual_pairs == EXPECTED_OFFICIAL_PAIRS
        and len(comparisons) == len(EXPECTED_OFFICIAL_PAIRS)
        and len(actual_file_hashes) == len(EXPECTED_OFFICIAL_PAIRS)
    )
    return {
        "schema_version": PARITY_SCHEMA_VERSION,
        "mode": "verify_parity",
        "executed_at_utc": executed_at_utc,
        "status": "passed" if passed else "failed",
        "reason": "parity_verified" if passed else "parity_check_failed",
        "is_synthetic_bundle": is_synth,
        "linux_py312_verified": linux_verified,
        "model_version": manifest.get("model_version"),
        "parent_bundle_manifest_sha256": actual_parent_sha or None,
        "selected_manifest_sha256": actual_manifest_sha,
        "split_manifest_sha256": manifest.get("split_manifest_sha256"),
        "feature_schema_version": (
            (manifest.get("feature_schema") or {}).get("feature_schema_version")
            or (manifest.get("feature_schema") or {}).get("schema_version")
            or (manifest.get("feature_schema") or {}).get("version")
        ),
        "input_fixture_sha256": actual_input_sha,
        "tolerances": {"abs_tol_ug_m3": abs_tol_ug_m3, "rel_tol": rel_tol},
        "summary": {
            "pairs_compared": len(comparisons),
            "max_abs_diff_ug_m3": round(max_abs_diff, 8),
            "mean_abs_diff_ug_m3": round(sum(abs_diffs) / len(abs_diffs), 8) if abs_diffs else None,
            "max_rel_diff": round(max_rel_diff, 8),
        },
        "abi_differences_vs_baseline": abi_diffs,
        "runtime": runtime,
        "performance": {
            "cold_load_ms": load_elapsed_ms,
            "per_station_infer_ms_avg": round(sum(infer_latencies_ms) / len(infer_latencies_ms), 3) if infer_latencies_ms else None,
            "per_station_infer_ms_max": max(infer_latencies_ms) if infer_latencies_ms else None,
            "peak_tracemalloc_mib": round(peak_py_bytes / (1024.0 * 1024.0), 2),
            "peak_rss_mib": _get_peak_rss_mib(),
        },
        "comparisons": comparisons,
        "diagnostics": diagnostics,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AirGuard W6c2a｜真實 W3 精選 18 模型匯出與 Linux Python 3.12 數值一致性驗證工具")
    parser.add_argument("--mode", choices=("export-and-baseline", "verify-parity"), required=True)
    parser.add_argument("--source-bundle-dir", default=None)
    parser.add_argument("--output-selected-dir", default=None)
    parser.add_argument("--selected-bundle-dir", default=None)
    parser.add_argument("--expected-source-manifest-sha256", default=None)
    parser.add_argument("--expected-manifest-sha256", default=None)
    parser.add_argument("--expected-model-version", default=None)
    parser.add_argument("--baseline-json", default=None)
    parser.add_argument("--json-out", default=None)
    parser.add_argument("--abs-tol", type=float, default=DEFAULT_ABS_TOL_UG_M3)
    parser.add_argument("--rel-tol", type=float, default=DEFAULT_REL_TOL)
    parser.add_argument("--allow-synthetic", action="store_true")
    parser.add_argument("--require-linux-py312", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.mode == "export-and-baseline":
            src_dir = _validate_local_dir_arg(args.source_bundle_dir or "", field_name="--source-bundle-dir")
            out_sel = (
                _validate_local_dir_arg(args.output_selected_dir, field_name="--output-selected-dir")
                if args.output_selected_dir
                else None
            )
            report = run_export_and_baseline(
                source_bundle_dir=src_dir,
                output_selected_dir=out_sel,
                expected_source_manifest_sha256=args.expected_source_manifest_sha256,
                expected_model_version=args.expected_model_version,
                allow_synthetic=args.allow_synthetic,
            )
        else:
            sel_dir = _validate_local_dir_arg(args.selected_bundle_dir or "", field_name="--selected-bundle-dir")
            base_path = _validate_local_dir_arg(args.baseline_json or "", field_name="--baseline-json")
            baseline_data = json.loads(base_path.read_text(encoding="utf-8"))
            report = run_verify_parity(
                selected_bundle_dir=sel_dir,
                baseline_report=baseline_data,
                expected_manifest_sha256=args.expected_manifest_sha256,
                abs_tol_ug_m3=args.abs_tol,
                rel_tol=args.rel_tol,
                allow_synthetic=args.allow_synthetic,
                require_linux_py312=args.require_linux_py312,
            )
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}", file=sys.stderr)
        return 1

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text + "\n", encoding="utf-8")
    print(text)

    if report["status"] == "passed":
        return 0
    if report["status"] == "blocked":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
