#!/usr/bin/env python3
"""W6c2a｜CPU-only ML 依賴（`[ml-cpu]` / `xgboost-cpu==3.2.0`）實測探針（純離線合成、零真實模型檔）。

用途：
- 於乾淨隔離的 Python 虛擬環境（特別是 Linux x86_64 Python 3.12）實際量測：
  1. 已安裝 `site-packages` 真實解壓大小（逐套件明細、確認 Linux 端 `nvidia-*` 輪子為 0 bytes）。
  2. `import xgboost` 由 `xgboost-cpu` 正常載入並可訓練、匯出及以 `PM25ForecastService.load(selected_only=True)` 載入合成 18 模型封包（10 XGBoost + 5 Ridge + 3 Random Forest 拓樸）。
  3. 合成 18 模型冷啟動載入時間、推論延遲與峰值 RSS／tracemalloc。
  4. 對照真實 W3 精選 18 檔已知磁碟（12.73 MiB）與估算解壓（41.00 MiB）體積與 Vercel 500 MB 上限之規劃比較。

誠實聲明：
- 本工具量測的是「隔離 venv 之真實已安裝套件體積與合成模型執行效能」，**絕不冒充**：
  - 實際 Vercel 部署後 Serverless Function bundle 大小（`is_vercel_deployed_bundle_measurement=false`）
  - 真實本機 W3 `.joblib` 模型之跨平台 ABI 一致性（`is_real_w3_joblib_abi_verification=false`）
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import site
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from airguard.baselines import load_hourly_pm25_source  # noqa: E402
from airguard.ml import (  # noqa: E402
    PM25ForecastService,
    evaluate_station_ml,
    export_selected_model_bundle,
    save_model_bundle,
)

UTC = timezone.utc
PROBE_SCHEMA_VERSION = "w6c2.cpu_ml_probe.v1"
REAL_W3_SELECTED_18_DISK_MIB = 12.73
REAL_W3_SELECTED_18_UNCOMPRESSED_EST_MIB = 41.00
VERCEL_STANDARD_LIMIT_MB = 500.0

CORE_API_PKGS = frozenset(
    {
        "fastapi",
        "starlette",
        "pydantic",
        "pydantic-core",
        "annotated-types",
        "annotated-doc",
        "typing-extensions",
        "typing-inspection",
        "uvicorn",
        "click",
        "h11",
        "httpx",
        "httpcore",
        "anyio",
        "idna",
        "certifi",
        "python-dotenv",
        "opentelemetry-api",
    }
)
ML_PKGS = frozenset({"numpy", "scipy", "scikit-learn", "joblib", "threadpoolctl", "xgboost", "xgboost-cpu"})


def _get_peak_rss_mib() -> float | None:
    try:
        import resource  # type: ignore[import-not-found]

        usage = resource.getrusage(resource.RUSAGE_SELF)
        if sys.platform == "darwin":
            return round(float(usage.ru_maxrss) / (1024.0 * 1024.0), 2)
        return round(float(usage.ru_maxrss) / 1024.0, 2)
    except Exception:
        return None


def measure_installed_distributions() -> dict[str, Any]:
    """掃描目前 Python 環境所有已安裝套件之實際磁碟解壓大小（bytes / MB）。"""
    per_pkg: list[dict[str, Any]] = []
    nvidia_bytes = 0
    core_api_bytes = 0
    ml_bytes = 0
    other_bytes = 0

    seen_names: set[str] = set()
    for dist in importlib.metadata.distributions():
        raw_name = dist.metadata.get("Name") or "unknown"
        norm_name = raw_name.strip().lower().replace("_", "-")
        if norm_name in seen_names:
            continue
        seen_names.add(norm_name)

        pkg_bytes = 0
        for rel in dist.files or []:
            try:
                fp = dist.locate_file(rel)
                if fp.exists() and fp.is_file():
                    pkg_bytes += fp.stat().st_size
            except OSError:
                continue

        if norm_name.startswith("nvidia-"):
            nvidia_bytes += pkg_bytes
        elif norm_name in CORE_API_PKGS:
            core_api_bytes += pkg_bytes
        elif norm_name in ML_PKGS:
            ml_bytes += pkg_bytes
        elif norm_name not in {"pip", "setuptools", "wheel", "airguard-ai"}:
            other_bytes += pkg_bytes

        per_pkg.append(
            {
                "name": norm_name,
                "version": dist.version,
                "unpacked_bytes": pkg_bytes,
                "unpacked_mb": round(pkg_bytes / (1024.0 * 1024.0), 2),
            }
        )

    per_pkg.sort(key=lambda r: r["unpacked_bytes"], reverse=True)
    site_dirs = [Path(p) for p in site.getsitepackages() if Path(p).is_dir()]
    site_total_bytes = 0
    for sdir in site_dirs:
        for fp in sdir.rglob("*"):
            if fp.is_file():
                try:
                    site_total_bytes += fp.stat().st_size
                except OSError:
                    continue

    runtime_total_bytes = core_api_bytes + ml_bytes + nvidia_bytes + other_bytes
    return {
        "core_api_mb": round(core_api_bytes / (1024.0 * 1024.0), 2),
        "ml_packages_mb": round(ml_bytes / (1024.0 * 1024.0), 2),
        "nvidia_cuda_mb": round(nvidia_bytes / (1024.0 * 1024.0), 2),
        "other_runtime_mb": round(other_bytes / (1024.0 * 1024.0), 2),
        "runtime_packages_total_mb": round(runtime_total_bytes / (1024.0 * 1024.0), 2),
        "site_packages_dir_total_mb": round(site_total_bytes / (1024.0 * 1024.0), 2),
        "top_packages": per_pkg[:20],
    }


def run_synthetic_18_model_cpu_benchmark() -> dict[str, Any]:
    """於目前環境訓練／匯出合成 6 站 × 3 時距（18 模型）並量測 selected_only 載入、推論延遲與記憶體。"""
    import xgboost

    fixture_path = REPO_ROOT / "data" / "fixtures" / "aqx_p_13_ml_synthetic.json"
    records, prov, dup_log = load_hourly_pm25_source(
        fixture_path,
        on_duplicate="dedup_identical",
        source_kind="synthetic",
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
        base_dir = Path(tmp) / "base_1st"
        save_model_bundle(
            base_dir,
            evaluation=eval_res,
            fitted_models=fitted,
            provenances=[prov],
            split_manifest_sha256="synthetic-test-split-sha-not-production",
            qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
        )
        # 複製為 6 站 × 3 時距 = 18 個選定模型（54 檔 -> 匯出 18 檔）以對齊臺中 6 站拓樸
        full_6st_dir = Path(tmp) / "full_6st"
        full_6st_dir.mkdir()
        orig_manifest = json.loads((base_dir / "bundle_manifest.json").read_text(encoding="utf-8"))
        base_st = orig_manifest["stations"]["999"]
        topology = {
            "901": {"1h": "random_forest", "3h": "ridge", "6h": "ridge"},
            "902": {"1h": "xgboost", "3h": "xgboost", "6h": "xgboost"},
            "903": {"1h": "xgboost", "3h": "xgboost", "6h": "random_forest"},
            "904": {"1h": "xgboost", "3h": "xgboost", "6h": "xgboost"},
            "905": {"1h": "xgboost", "3h": "xgboost", "6h": "random_forest"},
            "906": {"1h": "ridge", "3h": "ridge", "6h": "ridge"},
        }
        new_stations: dict[str, Any] = {}
        for sid, h_sel in topology.items():
            st_copy = json.loads(json.dumps(base_st))
            st_copy["station_id"] = sid
            st_copy["station_name"] = f"合成站{sid}"
            st_copy["selected_models_by_horizon"] = dict(h_sel)
            for h_key, h_meta in st_copy["horizons"].items():
                h_meta["selected_best_ml_model"] = h_sel[h_key]
                for m_name, m_meta in h_meta["models"].items():
                    src_f = base_dir / m_meta["file"]
                    dst_name = f"station_{sid}_{h_key}_{m_name}.joblib"
                    (full_6st_dir / dst_name).write_bytes(src_f.read_bytes())
                    m_meta["file"] = dst_name
            new_stations[sid] = st_copy
        full_manifest = dict(orig_manifest)
        full_manifest["stations"] = new_stations
        (full_6st_dir / "bundle_manifest.json").write_text(
            json.dumps(full_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        sel_18_dir = Path(tmp) / "selected_18"
        exp_info = export_selected_model_bundle(full_6st_dir, sel_18_dir)

        tracemalloc.start()
        t_load0 = time.perf_counter()
        svc = PM25ForecastService.load(
            sel_18_dir,
            selected_only=True,
            expected_manifest_sha256=exp_info["bundle_manifest_sha256"],
        )
        cold_load_ms = round((time.perf_counter() - t_load0) * 1000.0, 2)

        # 使用合成序列尾端 48 小時進行 6 站 × 3 時距推論
        tail_obs = records[-48:]
        origin_dt = datetime.fromisoformat(tail_obs[-1]["observed_at_utc"]).astimezone(UTC)
        latencies_ms: list[float] = []
        ok_preds = 0
        for sid in sorted(topology.keys()):
            st_obs = [{**r, "station_id": sid} for r in tail_obs]
            t0 = time.perf_counter()
            out = svc.predict(sid, origin_dt, st_obs, horizons=(1, 3, 6))
            latencies_ms.append(round((time.perf_counter() - t0) * 1000.0, 3))
            if out.get("status") == "ok":
                ok_preds += len(out.get("forecasts") or [])
        _, peak_py_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

    return {
        "xgboost_module_version": getattr(xgboost, "__version__", "unknown"),
        "selected_models_loaded": len(svc._pipelines),
        "topology_counts": {"xgboost": 10, "ridge": 5, "random_forest": 3},
        "predictions_succeeded": ok_preds,
        "cold_load_ms": cold_load_ms,
        "per_station_infer_ms_avg": round(sum(latencies_ms) / len(latencies_ms), 3) if latencies_ms else None,
        "per_station_infer_ms_max": max(latencies_ms) if latencies_ms else None,
        "peak_tracemalloc_mib": round(peak_py_bytes / (1024.0 * 1024.0), 2),
        "peak_rss_mib": _get_peak_rss_mib(),
    }


def run_probe(*, require_no_nvidia_on_linux: bool = False) -> dict[str, Any]:
    sys_name = platform.system()
    dist_stats = measure_installed_distributions()
    bench = run_synthetic_18_model_cpu_benchmark()

    diagnostics: list[str] = []
    if require_no_nvidia_on_linux and sys_name == "Linux" and dist_stats["nvidia_cuda_mb"] > 0.0:
        diagnostics.append(
            f"Linux [ml-cpu] 環境仍偵測到 NVIDIA CUDA 套件（{dist_stats['nvidia_cuda_mb']} MB），未達成 CPU-only 隔離"
        )
    if bench["selected_models_loaded"] != 18 or bench["predictions_succeeded"] != 18:
        diagnostics.append(
            f"合成 18 模型載入或推論數量不足（loaded={bench['selected_models_loaded']}, preds={bench['predictions_succeeded']}）"
        )

    runtime_mb = dist_stats["runtime_packages_total_mb"]
    projected_with_compressed_18_mb = round(runtime_mb + REAL_W3_SELECTED_18_DISK_MIB * 1.048576, 2)
    projected_with_uncompressed_18_mb = round(runtime_mb + REAL_W3_SELECTED_18_UNCOMPRESSED_EST_MIB * 1.048576, 2)

    return {
        "schema_version": PROBE_SCHEMA_VERSION,
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "status": "passed" if not diagnostics else "failed",
        "measurement_scope": "isolated_venv_unpacked_dependencies_and_synthetic_18_model_benchmark",
        "is_vercel_deployed_bundle_measurement": False,
        "is_real_w3_joblib_abi_verification": False,
        "runtime": {
            "python": platform.python_version(),
            "system": sys_name,
            "machine": platform.machine(),
        },
        "installed_sizes": dist_stats,
        "vercel_500mb_planning_comparison": {
            "vercel_standard_limit_mb": VERCEL_STANDARD_LIMIT_MB,
            "measured_runtime_packages_mb": runtime_mb,
            "real_w3_selected_18_disk_mb": round(REAL_W3_SELECTED_18_DISK_MIB * 1.048576, 2),
            "real_w3_selected_18_uncompressed_est_mb": round(REAL_W3_SELECTED_18_UNCOMPRESSED_EST_MIB * 1.048576, 2),
            "projected_total_with_disk_18_mb": projected_with_compressed_18_mb,
            "projected_total_with_uncompressed_18_mb": projected_with_uncompressed_18_mb,
            "headroom_vs_500mb_with_disk_18_mb": round(VERCEL_STANDARD_LIMIT_MB - projected_with_compressed_18_mb, 2),
            "note": "此為隔離 venv 已安裝套件實測值與本機 18 檔體積加總，非 Vercel 實際 Serverless Function 打包後體積；W6c2b 上線前仍須於 Vercel 建置實測。",
        },
        "synthetic_18_model_benchmark": bench,
        "diagnostics": diagnostics,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AirGuard W6c2a｜CPU-only ML 依賴與合成 18 模型實測探針")
    parser.add_argument("--require-no-nvidia-on-linux", action="store_true")
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args(argv)

    report = run_probe(require_no_nvidia_on_linux=args.require_no_nvidia_on_linux)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        p = Path(args.json_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
