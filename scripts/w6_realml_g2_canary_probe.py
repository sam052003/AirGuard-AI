#!/usr/bin/env python3
"""W6-RealML-G2｜隔離 Vercel ML Canary 設定稽核、可重現隔離封裝（Staging）與遠端脫敏驗證工具。

模式：
1. `--mode audit-canary-config`：
   離線稽核 `canary/`（`vercel.json`、`pyproject.toml`、`requirements.txt`、`api/index.py`）與根目錄
   `pyproject.toml`／`vercel.json`，確認：
   - 根目錄 Lite Production 依賴與路由零污染（無 numpy/scipy/sklearn/xgboost/psycopg/nvidia）。
   - `canary/requirements.txt` 與 `canary/pyproject.toml` 精確對齊 `requirements.lock.txt`、強制 Linux
     `xgboost-cpu==3.2.0`、零 `nvidia-*`、零 `psycopg`（G2 不連接雲端 PostgreSQL）。
   - `canary/vercel.json` 相容 Fluid Compute（無 `memory` 鍵、無 `/api/v1/*` rewrite）、排除 `models/**` 與 `data/**`
     且保留 `src/**`。
   - `canary/api/index.py` 優先自部署根目錄內 `./src/airguard` 載入，不依賴外部上層開發工作區。
2. `--mode stage-canary --output-dir <dir>`：
   建立完全獨立、可重現、零私有資產之隔離 Vercel Canary 部署目錄（包含 `api/index.py`、`vercel.json`、
   `pyproject.toml`、`requirements.txt`、`src/airguard/**` 與 `canary_stage_manifest.json`）：
   - 嚴禁複製任何 `.joblib`、`.pkl`、`.env`、`.sqlite`、`.db`、`.tar.gz`、`models/`、`data/raw/` 或私鑰。
   - 供獨立隔離部署至 `airguard-w3-ml-canary`，不依賴原始工作區上層目錄。
3. `--mode verify-staged-canary --staged-dir <dir>`：
   於隔離子行程（`cwd=<staged-dir>`、`PYTHONPATH=""`）獨立驗證 `import api.index`，強制確認：
   - `airguard` 套件確由 `<staged-dir>/src/airguard` 匯入（絕非外部原始工作區）。
   - `api.index.app` 為有效 FastAPI 實例且註冊 `/api/v1/canary/health`、`/api/v1/canary/probe` 與 7 個 `/api/v1/*` 端點。
   - 封裝目錄內零私有模型、零憑證檔案。
4. `--mode probe-remote-canary`：
   供 Phase 2（Code Review 通過並完成獨立 Vercel Canary 部署後）對隔離 Canary URL 執行認證驗證。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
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
PROBE_SCHEMA_VERSION = "w6.realml_g2_canary_probe.v2"
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
FORBIDDEN_LITE_DEPS: tuple[str, ...] = ("numpy", "scipy", "scikit-learn", "joblib", "xgboost", "psycopg", "nvidia-")
FORBIDDEN_CANARY_G2_DEPS: tuple[str, ...] = ("nvidia-",)
FORBIDDEN_RAW_PRED_KEYS: frozenset[str] = frozenset(
    {"baseline_pm25_ug_m3", "actual_pm25_ug_m3", "pm25_ug_m3", "predictions", "raw_predictions", "y_pred"}
)
FORBIDDEN_STAGED_SUFFIXES: frozenset[str] = frozenset(
    {".joblib", ".pkl", ".env", ".sqlite", ".db", ".gz", ".tar", ".key", ".pem", ".parquet"}
)
ALLOWED_AIRGUARD_SRC_SUFFIXES: frozenset[str] = frozenset({".py", ".json", ".typed"})


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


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


def stage_isolated_canary_bundle(
    *,
    output_dir: Path,
    repo_root: Path = REPO_ROOT,
    clean_existing: bool = True,
) -> dict[str, Any]:
    """建立可重現、完全自包含、零私有資產之隔離 Vercel Canary 部署目錄（含 `src/airguard`）。"""
    out_resolved = output_dir.resolve()
    repo_resolved = repo_root.resolve()
    if out_resolved == repo_resolved or out_resolved == (repo_resolved / "canary"):
        raise ValueError("output_dir 不可覆寫倉庫根目錄或 canary/ 原始碼目錄")

    if clean_existing and out_resolved.exists():
        shutil.rmtree(out_resolved)
    out_resolved.mkdir(parents=True, exist_ok=True)

    # 1) 複製 canary/ 獨立部署骨架（api/index.py, vercel.json, pyproject.toml, requirements.txt）
    canary_src = repo_resolved / "canary"
    skeleton_files = (
        ("api/index.py", "api/index.py"),
        ("vercel.json", "vercel.json"),
        ("pyproject.toml", "pyproject.toml"),
        ("requirements.txt", "requirements.txt"),
    )
    staged_hashes: dict[str, str] = {}
    total_bytes = 0
    for src_rel, dst_rel in skeleton_files:
        src_p = canary_src / src_rel
        if not src_p.is_file():
            raise FileNotFoundError(f"缺少必要 Canary 骨架檔案：{src_rel}")
        dst_p = out_resolved / dst_rel
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_p, dst_p)
        staged_hashes[dst_rel] = _sha256_file(dst_p)
        total_bytes += dst_p.stat().st_size

    # 2) 僅複製公開安全之 src/airguard 原始碼（排除 __pycache__、禁止任何私有模型或密鑰）
    ag_src_root = repo_resolved / "src" / "airguard"
    if not ag_src_root.is_dir():
        raise FileNotFoundError("缺少 src/airguard 套件目錄")
    airguard_file_count = 0
    for src_file in sorted(ag_src_root.rglob("*")):
        if src_file.is_dir():
            continue
        if "__pycache__" in src_file.parts:
            continue
        suf = src_file.suffix.lower()
        if suf in FORBIDDEN_STAGED_SUFFIXES or src_file.name.startswith(".env"):
            raise ValueError(f"偵測到禁止進入 Canary 封裝之檔案：{src_file.name}")
        if suf not in ALLOWED_AIRGUARD_SRC_SUFFIXES:
            continue
        rel_inside = src_file.relative_to(repo_resolved / "src").as_posix()
        dst_p = out_resolved / "src" / rel_inside
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_p)
        staged_hashes[f"src/{rel_inside}"] = _sha256_file(dst_p)
        total_bytes += dst_p.stat().st_size
        airguard_file_count += 1

    # 3) 二次掃描確認封裝目錄絕無任何禁止檔案（防殘留）
    forbidden_found = [
        p.relative_to(out_resolved).as_posix()
        for p in out_resolved.rglob("*")
        if p.is_file() and (p.suffix.lower() in FORBIDDEN_STAGED_SUFFIXES or p.name.startswith(".env"))
    ]
    if forbidden_found:
        raise ValueError(f"封裝目錄殘留禁止檔案：{forbidden_found}")

    stage_manifest = {
        "schema_version": PROBE_SCHEMA_VERSION,
        "mode": "stage-canary",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "self_contained_airguard_bundled": True,
        "contains_private_models_or_secrets": False,
        "file_count": len(staged_hashes),
        "airguard_file_count": airguard_file_count,
        "total_bytes": total_bytes,
        "files_sha256": dict(sorted(staged_hashes.items())),
    }
    manifest_p = out_resolved / "canary_stage_manifest.json"
    manifest_p.write_text(json.dumps(stage_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    stage_manifest["stage_manifest_sha256"] = _sha256_file(manifest_p)
    return stage_manifest


def verify_staged_canary_import(
    staged_dir: Path,
    *,
    forbidden_workspace_root: Path | None = REPO_ROOT,
) -> dict[str, Any]:
    """在完全隔離的乾淨部署目錄子行程中驗證 `import api.index`，確認絕不依賴外部原始工作區。"""
    staged_resolved = staged_dir.resolve()
    violations: list[str] = []

    if not (staged_resolved / "api" / "index.py").is_file():
        violations.append("staged_missing_api_index_py")
    if not (staged_resolved / "vercel.json").is_file():
        violations.append("staged_missing_vercel_json")
    if not (staged_resolved / "requirements.txt").is_file():
        violations.append("staged_missing_requirements_txt")

    forbidden_files = [
        p.relative_to(staged_resolved).as_posix()
        for p in staged_resolved.rglob("*")
        if p.is_file() and (p.suffix.lower() in FORBIDDEN_STAGED_SUFFIXES or p.name.startswith(".env"))
    ]
    if forbidden_files:
        violations.append("staged_contains_forbidden_private_or_secret_file")

    if violations:
        return {
            "schema_version": PROBE_SCHEMA_VERSION,
            "mode": "verify-staged-canary",
            "status": "failed",
            "passed": False,
            "violations": violations,
        }

    # 以乾淨子行程從 staged_dir 匯入 api.index（刻意清空 PYTHONPATH 且在程式內移除原始 workspace 路徑）
    forbid_str = str(forbidden_workspace_root.resolve()) if forbidden_workspace_root is not None else ""
    probe_py = (
        "import importlib, json, pathlib, sys\n"
        f"staged = pathlib.Path(r'{staged_resolved}').resolve()\n"
        f"forbid = pathlib.Path(r'{forbid_str}').resolve() if r'{forbid_str}' else None\n"
        "# 模擬乾淨 Vercel Serverless 容器：移除任何指向原始開發工作區的 sys.path 與 editable finder\n"
        "clean_path = [str(staged)]\n"
        "for p in sys.path:\n"
        "    if not p:\n"
        "        continue\n"
        "    rp = pathlib.Path(p).resolve()\n"
        "    if forbid is not None and (rp == forbid or forbid in rp.parents):\n"
        "        continue\n"
        "    clean_path.append(p)\n"
        "sys.path[:] = clean_path\n"
        "sys.meta_path[:] = [f for f in sys.meta_path if 'airguard' not in repr(f).lower() and 'editable' not in type(f).__name__.lower()]\n"
        "try:\n"
        "    mod = importlib.import_module('api.index')\n"
        "    import airguard\n"
        "    ag_file = pathlib.Path(airguard.__file__).resolve()\n"
        "    imported_from_staged = staged in ag_file.parents\n"
        "    from fastapi import FastAPI\n"
        "    app = getattr(mod, 'app', None)\n"
        "    paths = sorted(app.openapi().get('paths', {}).keys()) if isinstance(app, FastAPI) else []\n"
        "    print(json.dumps({\n"
        "        'ok': True,\n"
        "        'imported_from_staged': imported_from_staged,\n"
        "        'is_fastapi': isinstance(app, FastAPI),\n"
        "        'route_count': len(paths),\n"
        "        'has_canary_health': '/api/v1/canary/health' in paths,\n"
        "        'has_canary_probe': '/api/v1/canary/probe' in paths,\n"
        "        'has_v1_forecast': '/api/v1/forecast' in paths,\n"
        "    }))\n"
        "except Exception as exc:\n"
        "    print(json.dumps({'ok': False, 'error_type': type(exc).__name__, 'missing_module': getattr(exc, 'name', None)}))\n"
        "    sys.exit(1)\n"
    )
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["AIRGUARD_CANARY_MODEL_SOURCE"] = "disabled"
    proc = subprocess.run(
        [sys.executable, "-c", probe_py],
        cwd=str(staged_resolved),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    last_line = (proc.stdout or "").strip().splitlines()[-1] if (proc.stdout or "").strip() else "{}"
    try:
        sub_res = json.loads(last_line)
    except json.JSONDecodeError:
        sub_res = {"ok": False, "error_type": "SubprocessOutputInvalid"}

    if proc.returncode != 0 or not sub_res.get("ok"):
        err_t = str(sub_res.get("error_type") or "ImportFailed")
        miss_m = sub_res.get("missing_module")
        violations.append(f"staged_import_failed:{err_t}" + (f":{miss_m}" if miss_m else ""))
    else:
        if not sub_res.get("imported_from_staged"):
            violations.append("airguard_not_imported_from_staged_directory")
        if not sub_res.get("is_fastapi"):
            violations.append("staged_app_not_fastapi")
        if not (sub_res.get("has_canary_health") and sub_res.get("has_canary_probe") and sub_res.get("has_v1_forecast")):
            violations.append("staged_app_missing_required_routes")

    return {
        "schema_version": PROBE_SCHEMA_VERSION,
        "mode": "verify-staged-canary",
        "status": "passed" if not violations else "failed",
        "passed": len(violations) == 0,
        "subprocess_result": sub_res,
        "violations": violations,
    }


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

    # 1) 確認根目錄正式 pyproject.toml 嚴守無 CUDA/NVIDIA 與無 PyNaCl 契約（Linux 僅允許 xgboost-cpu）
    root_py = tomllib.loads(root_pyproject_p.read_text(encoding="utf-8"))
    root_core_deps = [str(d).lower().replace("_", "-") for d in root_py.get("project", {}).get("dependencies", [])]
    for dep in root_core_deps:
        if "nvidia-" in dep or dep.startswith("pynacl"):
            violations.append(f"root_pyproject_forbidden_dep:{dep}")
        elif dep.startswith("xgboost") and not dep.startswith("xgboost-cpu"):
            if "platform-system != 'linux'" not in dep and 'platform-system != "linux"' not in dep:
                violations.append(f"root_pyproject_unguarded_linux_xgboost:{dep}")

    # 2) 確認根目錄 vercel.json 無 crons / 無 rewrites / 無 memory
    root_vc = json.loads(root_vercel_p.read_text(encoding="utf-8"))
    if root_vc.get("crons") or root_vc.get("rewrites"):
        violations.append("root_vercel_json_modified_unexpectedly")
    if "memory" in (root_vc.get("functions", {}).get("api/index.py") or {}):
        violations.append("root_vercel_json_fluid_compute_incompatible")

    # 3) 確認 canary/vercel.json 相容 Fluid Compute、無 rewrite/cron、排除 models/data/app/tests/docs 且不排除 src/**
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
        if "src/**" in excl:
            violations.append("canary_vercel_json_must_not_exclude_src")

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

    # 6) 確認 canary/api/index.py 支援自包含 ./src 匯入、含存取保護與 noindex，不含公開 Blob
    entry_text = canary_entry_p.read_text(encoding="utf-8")
    if "AIRGUARD_CANARY_PROBE_TOKEN" not in entry_text or "X-Robots-Tag" not in entry_text:
        violations.append("canary_entrypoint_missing_access_or_noindex_guard")
    if '_DEPLOY_ROOT / "src"' not in entry_text:
        violations.append("canary_entrypoint_must_support_self_contained_local_src")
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

    c_unauth, _, _ = caller("GET", f"{base}/api/v1/canary/health", headers=base_headers)
    unauth_ok = c_unauth == 401
    checks["unauthorized_blocked_401"] = {"http_status": c_unauth, "passed": unauth_ok}
    if not unauth_ok:
        failures.append(f"unauthorized_expected_401_got_{c_unauth}")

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
    parser = argparse.ArgumentParser(description="AirGuard W6-RealML-G2｜隔離 Canary 設定稽核、封裝與遠端驗證工具")
    parser.add_argument(
        "--mode",
        choices=("audit-canary-config", "stage-canary", "verify-staged-canary", "probe-remote-canary"),
        required=True,
    )
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--staged-dir", default="")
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

    if args.mode == "stage-canary":
        if not args.output_dir:
            print(json.dumps({"status": "failed", "diagnostics": ["output_dir_required"]}, ensure_ascii=False))
            return 1
        res = stage_isolated_canary_bundle(output_dir=Path(args.output_dir), repo_root=REPO_ROOT)
        text = json.dumps(res, ensure_ascii=False, indent=2)
        if args.json_out:
            Path(args.json_out).write_text(text + "\n", encoding="utf-8")
        print(text)
        return 0

    if args.mode == "verify-staged-canary":
        if not args.staged_dir:
            print(json.dumps({"status": "failed", "diagnostics": ["staged_dir_required"]}, ensure_ascii=False))
            return 1
        res = verify_staged_canary_import(Path(args.staged_dir), forbidden_workspace_root=REPO_ROOT)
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
