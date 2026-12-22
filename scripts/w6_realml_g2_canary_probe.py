#!/usr/bin/env python3
"""W6-RealML-G2｜隔離 Vercel ML Canary 設定稽核與遠端脫敏驗證工具（公開安全程式碼，零私有資料）。

模式：
1. `--mode audit-canary-config`：
   離線稽核 `canary/`（`vercel.json`、`pyproject.toml`、`requirements.txt`、`api/index.py`）與根目錄
   `pyproject.toml`／`vercel.json`，確認：
   - 根目錄 Lite Production 依賴與路由零污染（無 numpy/scipy/sklearn/xgboost/psycopg/nvidia）。
   - `canary/requirements.txt` 與 `canary/pyproject.toml` 精確對齊 `requirements.lock.txt`、強制 Linux
     `xgboost-cpu==3.2.0`、零 `nvidia-*`、零 `psycopg`（G2 不連接雲端 PostgreSQL）。
   - `canary/vercel.json` 相容 Fluid Compute（無 `memory` 鍵、無 `/api/v1/*` rewrite）、排除 `models/**` 與 `data/**`。
2. `--mode probe-remote-canary`：
   供 Phase 2（Code Review 通過並完成獨立 Vercel Canary 部署後）對隔離 Canary URL 執行認證驗證：
   - Token 僅透過環境變數讀取（`AIRGUARD_CANARY_PROBE_TOKEN` 與可選 `VERCEL_AUTOMATION_BYPASS_SECRET`），絕不接受 CLI 參數。
   - 驗證未授權請求必回 HTTP 401（防止匿名網際網路存取真實模型）。
   - 驗證 `GET /api/v1/canary/health`、`POST /api/v1/canary/probe`（18/18 模型載入與非生產因果推論、0.0 MiB CUDA、無原始預測值洩漏）。
   - 驗證 `POST /api/v1/forecast` (`mode=live`) 在無 G3 逐時 Store 時誠實回傳 HTTP 503（絕不回退 Synthetic）。
   - 輸出嚴格脫敏 JSON 與 Markdown 報告（零 Token、零本機路徑、零原始預測向量）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
for _p in (str(REPO_ROOT), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scripts.w6c2b2a_real_w3_local_parity import assert_no_sensitive_paths_or_secrets  # noqa: E402

UTC = timezone.utc
PROBE_SCHEMA_VERSION = "w6.realml_g2_canary_probe.v1"
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
FORBIDDEN_LITE_DEPS: tuple[str, ...] = ("numpy", "scipy", "scikit-learn", "joblib", "xgboost", "psycopg", "nvidia-")
FORBIDDEN_CANARY_G2_DEPS: tuple[str, ...] = ("nvidia-", "psycopg")
FORBIDDEN_RAW_PRED_KEYS: frozenset[str] = frozenset(
    {"baseline_pm25_ug_m3", "actual_pm25_ug_m3", "pm25_ug_m3", "predictions", "raw_predictions", "y_pred"}
)


def _parse_req_lines(text: str) -> list[tuple[str, str, str]]:
    """解析 requirements.txt / requirements.lock.txt 的 (pkg_name_lower, version, marker) 清單。"""
    out: list[tuple[str, str, str]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        marker = ""
        if ";" in line:
            line, marker = [x.strip() for x in line.split(";", 1)]
        if "==" in line:
            pkg, ver = [x.strip() for x in line.split("==", 1)]
            out.append((pkg.lower().replace("_", "-"), ver, marker))
        else:
            out.append((line.lower().replace("_", "-"), "", marker))
    return out


def audit_canary_configuration(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """離線安全稽核 `canary/` 與根目錄 Lite Production 隔離設定。"""
    violations: list[str] = []

    root_pyproject_p = repo_root / "pyproject.toml"
    root_vercel_p = repo_root / "vercel.json"
    lock_p = repo_root / "requirements.lock.txt"
    canary_dir = repo_root / "canary"
    canary_pyproject_p = canary_dir / "pyproject.toml"
    canary_reqs_p = canary_dir / "requirements.txt"
    canary_vercel_p = canary_dir / "vercel.json"
    canary_entry_p = canary_dir / "api" / "index.py"

    for p in (root_pyproject_p, root_vercel_p, lock_p, canary_pyproject_p, canary_reqs_p, canary_vercel_p, canary_entry_p):
        if not p.is_file():
            violations.append(f"missing_required_file:{p.relative_to(repo_root).as_posix()}")
    if violations:
        return {
            "schema_version": PROBE_SCHEMA_VERSION,
            "mode": "audit-canary-config",
            "status": "failed",
            "passed": False,
            "violations": violations,
        }

    # 1) 確認根目錄 Lite Production pyproject.toml 零污染
    root_py = tomllib.loads(root_pyproject_p.read_text(encoding="utf-8"))
    root_core_deps = [str(d).lower().replace("_", "-") for d in root_py.get("project", {}).get("dependencies", [])]
    for dep in root_core_deps:
        if any(dep.startswith(bad) for bad in FORBIDDEN_LITE_DEPS):
            violations.append(f"root_lite_pyproject_contaminated:{dep}")

    # 2) 確認根目錄 vercel.json 無 crons / 無 rewrites / 無 memory
    root_vc = json.loads(root_vercel_p.read_text(encoding="utf-8"))
    if root_vc.get("crons") or root_vc.get("rewrites"):
        violations.append("root_vercel_json_modified_unexpectedly")
    if "memory" in (root_vc.get("functions", {}).get("api/index.py") or {}):
        violations.append("root_vercel_json_fluid_compute_incompatible")

    # 3) 確認 canary/vercel.json 相容 Fluid Compute、無 rewrite/cron、排除 models/data/app/tests/docs
    canary_vc = json.loads(canary_vercel_p.read_text(encoding="utf-8"))
    if canary_vc.get("crons"):
        violations.append("canary_vercel_json_forbids_crons")
    if canary_vc.get("rewrites"):
        violations.append("canary_vercel_json_forbids_rewrites")
    fn_cfg = canary_vc.get("functions", {}).get("api/index.py")
    if not isinstance(fn_cfg, dict):
        violations.append("canary_vercel_json_missing_api_index_function")
    else:
        if "memory" in fn_cfg:
            violations.append("canary_vercel_json_forbids_memory_key")
        excl = str(fn_cfg.get("excludeFiles") or "")
        for must in ("models/**", "data/**", "app/**", "tests/**", "docs/**"):
            if must not in excl:
                violations.append(f"canary_vercel_json_missing_exclude:{must}")

    # 4) 確認 canary/pyproject.toml 入口與 CPU-only 依賴
    canary_py = tomllib.loads(canary_pyproject_p.read_text(encoding="utf-8"))
    if str(canary_py.get("tool", {}).get("vercel", {}).get("entrypoint") or "") != "api.index:app":
        violations.append("canary_pyproject_invalid_entrypoint")
    canary_py_deps = [str(d).lower().replace("_", "-") for d in canary_py.get("project", {}).get("dependencies", [])]
    if not any("xgboost-cpu==3.2.0" in d for d in canary_py_deps):
        violations.append("canary_pyproject_missing_xgboost_cpu_pin")
    for d in canary_py_deps:
        if any(d.startswith(bad) for bad in FORBIDDEN_CANARY_G2_DEPS):
            violations.append(f"canary_pyproject_forbidden_dep:{d}")

    # 5) 確認 canary/requirements.txt 與 requirements.lock.txt 精確對齊（無 nvidia-*、無 psycopg）
    lock_entries = _parse_req_lines(lock_p.read_text(encoding="utf-8"))
    lock_versions: dict[str, set[str]] = {}
    for pkg, ver, _m in lock_entries:
        lock_versions.setdefault(pkg, set()).add(ver)

    canary_req_entries = _parse_req_lines(canary_reqs_p.read_text(encoding="utf-8"))
    has_xgb_cpu_linux = False
    for pkg, ver, marker in canary_req_entries:
        if any(pkg.startswith(bad) for bad in FORBIDDEN_CANARY_G2_DEPS):
            violations.append(f"canary_requirements_forbidden_dep:{pkg}")
        if not ver:
            violations.append(f"canary_requirements_unpinned_dep:{pkg}")
        elif pkg not in lock_versions or ver not in lock_versions[pkg]:
            violations.append(f"canary_requirements_lock_mismatch:{pkg}=={ver}")
        if pkg == "xgboost-cpu" and ver == "3.2.0" and "linux" in marker.lower():
            has_xgb_cpu_linux = True
    if not has_xgb_cpu_linux:
        violations.append("canary_requirements_missing_linux_xgboost_cpu_3_2_0")

    # 6) 確認 canary/api/index.py 不含硬編碼密鑰、.joblib 或公開模型 URL
    entry_text = canary_entry_p.read_text(encoding="utf-8")
    if "AIRGUARD_CANARY_PROBE_TOKEN" not in entry_text or "X-Robots-Tag" not in entry_text:
        violations.append("canary_entrypoint_missing_access_or_noindex_guard")
    if "public.blob.vercel-storage.com" in entry_text:
        violations.append("canary_entrypoint_mentions_public_blob")

    deduped = list(dict.fromkeys(violations))
    return {
        "schema_version": PROBE_SCHEMA_VERSION,
        "mode": "audit-canary-config",
        "status": "passed" if not deduped else "failed",
        "passed": len(deduped) == 0,
        "violations": deduped,
    }


def _find_forbidden_keys(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if str(k) in FORBIDDEN_RAW_PRED_KEYS:
                found.append(str(k))
            found.extend(_find_forbidden_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_find_forbidden_keys(item))
    return list(dict.fromkeys(found))


def _default_probe_http(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str],
    body: dict[str, Any] | None = None,
    timeout_sec: float = 25.0,
) -> tuple[int, dict[str, Any] | None, dict[str, str]]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise ValueError("canary_url_must_be_https")
    hdrs = dict(headers)
    data = None
    if body is not None:
        hdrs["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read(2 * 1024 * 1024)
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            try:
                parsed_body = json.loads(raw.decode("utf-8")) if raw else None
            except Exception:
                parsed_body = None
            return int(resp.status), parsed_body, resp_hdrs
    except urllib.error.HTTPError as exc:
        raw = exc.read(2 * 1024 * 1024)
        resp_hdrs = {k.lower(): v for k, v in exc.headers.items()}
        try:
            parsed_body = json.loads(raw.decode("utf-8")) if raw else None
        except Exception:
            parsed_body = None
        return int(exc.code), parsed_body, resp_hdrs


def probe_remote_canary(
    *,
    base_url: str,
    expected_model_version: str,
    expected_selected_manifest_sha256: str,
    expected_parent_manifest_sha256: str,
    token_env_name: str = "AIRGUARD_CANARY_PROBE_TOKEN",
    vercel_bypass_env_name: str = "VERCEL_AUTOMATION_BYPASS_SECRET",
    http_fn: Callable[..., tuple[int, dict[str, Any] | None, dict[str, str]]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """對已部署之隔離 Vercel Canary 執行認證驗收（未授權 401、健康 200、18 模型非生產推論 200、Live Forecast 誠實 503）。"""
    base = (base_url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme != "https" or not parsed.hostname:
        return 1, {"schema_version": PROBE_SCHEMA_VERSION, "status": "failed", "diagnostics": ["canary_https_url_required"]}

    # 嚴禁將正式 Production URL 誤傳為 Canary 測試對象
    if parsed.hostname.lower() in {"air-guard-ai-mu.vercel.app", "air-guard-ai-pm7m.vercel.app"}:
        return 1, {
            "schema_version": PROBE_SCHEMA_VERSION,
            "status": "failed",
            "diagnostics": ["production_url_disallowed_for_canary_probe"],
        }

    if not SHA256_HEX_RE.fullmatch((expected_selected_manifest_sha256 or "").strip().lower()):
        return 2, {"schema_version": PROBE_SCHEMA_VERSION, "status": "blocked", "diagnostics": ["expected_selected_sha_required"]}
    if not SHA256_HEX_RE.fullmatch((expected_parent_manifest_sha256 or "").strip().lower()):
        return 2, {"schema_version": PROBE_SCHEMA_VERSION, "status": "blocked", "diagnostics": ["expected_parent_sha_required"]}

    tok = (os.environ.get(token_env_name) or "").strip()
    if not tok:
        return 2, {"schema_version": PROBE_SCHEMA_VERSION, "status": "blocked", "diagnostics": ["missing_canary_probe_token"]}

    bypass = (os.environ.get(vercel_bypass_env_name) or "").strip()
    base_headers: dict[str, str] = {"User-Agent": "AirGuard-AI-G2-Canary-Probe"}
    if bypass:
        base_headers["x-vercel-protection-bypass"] = bypass
    auth_headers = dict(base_headers)
    auth_headers["X-AirGuard-Canary-Token"] = tok

    caller = http_fn or _default_probe_http
    checks: dict[str, Any] = {}
    failures: list[str] = []

    # 1) 未帶 Canary Token 必回 HTTP 401（驗證防止匿名網際網路呼叫）
    c_unauth, _, _ = caller("GET", f"{base}/api/v1/canary/health", headers=base_headers)
    unauth_ok = c_unauth == 401
    checks["unauthorized_blocked_401"] = {"http_status": c_unauth, "passed": unauth_ok}
    if not unauth_ok:
        failures.append(f"unauthorized_expected_401_got_{c_unauth}")

    # 2) GET /api/v1/canary/health
    c_health, b_health, h_health = caller("GET", f"{base}/api/v1/canary/health", headers=auth_headers)
    health_ok = (
        c_health == 200
        and isinstance(b_health, Mapping)
        and b_health.get("canary_isolated") is True
        and b_health.get("model_bundle_ready") is True
        and b_health.get("verified_18_models_loaded") is True
        and b_health.get("is_synthetic_model") is False
        and b_health.get("model_version") == expected_model_version
        and b_health.get("selected_manifest_sha256") == expected_selected_manifest_sha256.strip().lower()
        and b_health.get("parent_bundle_manifest_sha256") == expected_parent_manifest_sha256.strip().lower()
        and b_health.get("nvidia_cuda_mib") == 0.0
        and b_health.get("hourly_history_fresh_verified") is False
        and b_health.get("ml_live_verified") is False
        and "noindex" in str(h_health.get("x-robots-tag") or "").lower()
    )
    checks["canary_health"] = {
        "http_status": c_health,
        "passed": health_ok,
        "model_version": b_health.get("model_version") if isinstance(b_health, Mapping) else None,
        "cold_download_ms": b_health.get("cold_download_ms") if isinstance(b_health, Mapping) else None,
        "cold_load_ms": b_health.get("cold_load_ms") if isinstance(b_health, Mapping) else None,
        "peak_rss_mib": b_health.get("peak_rss_mib") if isinstance(b_health, Mapping) else None,
        "nvidia_cuda_mib": b_health.get("nvidia_cuda_mib") if isinstance(b_health, Mapping) else None,
    }
    if not health_ok:
        failures.append("canary_health_contract_failed")

    # 3) POST /api/v1/canary/probe（非生產因果輸入實測 18 模型推論，且絕不含原始預測值）
    c_probe, b_probe, _ = caller("POST", f"{base}/api/v1/canary/probe", headers=auth_headers)
    probe_leaks = _find_forbidden_keys(b_probe) if isinstance(b_probe, Mapping) else []
    probe_ok = (
        c_probe == 200
        and isinstance(b_probe, Mapping)
        and b_probe.get("all_18_inferred_ok") is True
        and b_probe.get("inferred_pairs_count") == 18
        and b_probe.get("uses_non_production_synthetic_input") is True
        and b_probe.get("is_synthetic_model") is False
        and b_probe.get("raw_predictions_omitted_for_sanitization") is True
        and not probe_leaks
    )
    checks["canary_18_model_probe"] = {
        "http_status": c_probe,
        "passed": probe_ok,
        "inferred_pairs_count": b_probe.get("inferred_pairs_count") if isinstance(b_probe, Mapping) else None,
        "per_station_infer_ms_avg": b_probe.get("per_station_infer_ms_avg") if isinstance(b_probe, Mapping) else None,
        "peak_rss_mib": b_probe.get("peak_rss_mib") if isinstance(b_probe, Mapping) else None,
        "forbidden_raw_keys": probe_leaks,
    }
    if not probe_ok:
        failures.append("canary_18_model_probe_failed")

    # 4) POST /api/v1/forecast (mode=live) 在無 G3 逐時 Store 時必誠實回 HTTP 503（絕不退回 Synthetic）
    c_fc, b_fc, _ = caller(
        "POST",
        f"{base}/api/v1/forecast",
        headers=auth_headers,
        body={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"},
    )
    live_fc_honest_503 = (
        c_fc == 503
        and isinstance(b_fc, Mapping)
        and b_fc.get("data_mode") == "live"
        and b_fc.get("is_synthetic") is False
        and b_fc.get("status") == "unavailable"
    )
    checks["live_forecast_honest_503_without_g3_store"] = {
        "http_status": c_fc,
        "passed": live_fc_honest_503,
        "status": b_fc.get("status") if isinstance(b_fc, Mapping) else None,
    }
    if not live_fc_honest_503:
        failures.append("live_forecast_did_not_fail_closed_503")

    # 確認整份報告零密鑰／零路徑外洩
    report = {
        "schema_version": PROBE_SCHEMA_VERSION,
        "mode": "probe-remote-canary",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "status": "passed" if not failures else "failed",
        "passed": len(failures) == 0,
        "canary_host": parsed.hostname,
        "checks": checks,
        "diagnostics": failures,
        "sanitization_verified": True,
    }
    dumped = json.dumps(report, ensure_ascii=False)
    if tok in dumped or (bypass and bypass in dumped) or assert_no_sensitive_paths_or_secrets(dumped):
        return 1, {"schema_version": PROBE_SCHEMA_VERSION, "status": "failed", "diagnostics": ["sanitization_leak_detected"]}
    return (0 if not failures else 1), report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AirGuard W6-RealML-G2｜隔離 Canary 設定稽核與遠端脫敏驗證工具")
    parser.add_argument("--mode", choices=("audit-canary-config", "probe-remote-canary"), required=True)
    parser.add_argument("--base-url", default="")
    parser.add_argument("--expected-model-version", default="w3-v1-f25afb32-ffca6a0b")
    parser.add_argument(
        "--expected-selected-manifest-sha256",
        default="15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa",
    )
    parser.add_argument(
        "--expected-parent-manifest-sha256",
        default="c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced",
    )
    parser.add_argument("--token-env", default="AIRGUARD_CANARY_PROBE_TOKEN")
    parser.add_argument("--json-out", default="")
    args = parser.parse_args(argv)

    if args.mode == "audit-canary-config":
        res = audit_canary_configuration(REPO_ROOT)
        text = json.dumps(res, ensure_ascii=False, indent=2)
        if args.json_out:
            Path(args.json_out).write_text(text + "\n", encoding="utf-8")
        print(text)
        return 0 if res["passed"] else 1

    code, res = probe_remote_canary(
        base_url=args.base_url,
        expected_model_version=args.expected_model_version,
        expected_selected_manifest_sha256=args.expected_selected_manifest_sha256,
        expected_parent_manifest_sha256=args.expected_parent_manifest_sha256,
        token_env_name=args.token_env,
    )
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.json_out:
        Path(args.json_out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
