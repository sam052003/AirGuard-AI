#!/usr/bin/env python3
"""W6-RealML-G1-Prep｜私有 W3 模型 Linux Python 3.12 驗證守門工具（公開安全程式碼，零私有資料）。

核心用途（全數僅含公開安全邏輯，絕不含任何真實 .joblib、私人基線或金鑰）：
1. `--mode audit-workflow`：
   對私有驗證 GitHub Actions Workflow 範本執行靜態安全契約稽核：
   - 僅允許 `workflow_dispatch` 觸發（拒絕 `push`、`pull_request`、`pull_request_target`、`schedule`、`workflow_run`）。
   - 強制 `permissions: contents: read`（拒絕 `contents: write`、`write-all` 或其他寫入權限）。
   - 強制 Checkout 公開倉庫 `sam052003/AirGuard-AI` 時鎖定 40 位 commit SHA 且 `persist-credentials: false`（拒絕任意分支或未審查 PR）。
   - 強制 Ubuntu Linux Python 3.12、CPU-only `[ml-cpu]`、呼叫既有 `scripts/w6c2b2a_real_w3_local_parity.py --mode verify-linux --require-linux-py312`。
   - 拒絕 `set -x`、拒絕公開 Release URL、拒絕 `actions/upload-artifact` 與 `actions/cache`、拒絕在命令列參數或 stdout 暴露 Token。
2. `--mode fetch-and-verify-assets`：
   供未來經負責人授權之「獨立私有 GitHub Repository」於 Ubuntu Linux Python 3.12 Runner 內執行：
   - 僅透過環境變數讀取私有 Repo 之 `GITHUB_TOKEN`（絕不接受 CLI 參數傳入 Token），先向 GitHub API 確認目標 Repo 為 `private: true` 且非公開倉庫 `sam052003/AirGuard-AI`。
   - 僅透過已驗證之 GitHub Release Asset API（`Accept: application/octet-stream`，跨主機重導時剝離 Authorization 並限制白名單主機）下載受控 Asset；拒絕公開 Release URL。
   - **先解壓安全檢查與全檔 SHA256 驗證，後載入 joblib**：在反序列化任何 `.joblib` 前，強制核對：
     - `bundle_manifest.json` SHA256 == Owner 核准 `expected_selected_manifest_sha256`
     - `parent_bundle_manifest_sha256` == Owner 核准 `expected_source_manifest_sha256`
     - `split_manifest_sha256`（如有指定）與 `model_version`、`test_excluded == True`
     - `w3.features.v1` 42 維特徵名稱與順序
     - 臺中 6 站（`28, 29, 30, 31, 32, 88`）× `1/3/6h` 共 18 檔唯一 `.joblib` 磁碟 SHA256 與 manifest／Windows 基線三方一致
     - Windows 基線確實為 `runtime.system == "Windows"`
     - 目前執行環境實測 `nvidia-* == 0.00 MiB`（CPU-only）
3. `--mode verify-sanitized-output`：
   在輸出至私有執行紀錄／`$GITHUB_STEP_SUMMARY` 前，二次確認脫敏報告不含本機路徑、憑證、Token 或原始預測向量（`baseline_pm25_ug_m3`／`actual_pm25_ug_m3`／`predictions`），並輸出僅含允許值欄位之 Markdown 摘要。
4. `--mode minimize-baseline`：
   供專案負責人日後於本機 Windows（離線）最小化 `export-windows-baseline` 產出之基線 JSON，僅保留 `run_verify_parity` 必要欄位並移除可能含主機資訊的 `runtime.platform` 字串。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tarfile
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

from airguard.features import FEATURE_NAMES, FEATURE_SCHEMA_VERSION  # noqa: E402
from scripts.w6c2_model_linux_parity import (  # noqa: E402
    EXPECTED_OFFICIAL_PAIRS,
    OFFICIAL_TAICHUNG_STATIONS,
)
from scripts.w6c2b2a_real_w3_local_parity import (  # noqa: E402
    assert_no_sensitive_paths_or_secrets,
    measure_nvidia_cuda_mib,
    validate_windows_baseline_provenance,
)

UTC = timezone.utc
GATE_SCHEMA_VERSION = "w6.realml_g1_private_parity_gate.v1"
PUBLIC_REPO_SLUG = "sam052003/AirGuard-AI"
EXPECTED_SOURCE_MANIFEST_SHA256 = "c27baa8035daef0a770164596887211658200e2b498c1ff81d8f3dde696e5ced"
EXPECTED_SELECTED_MANIFEST_SHA256 = "15fd40702bb1ef62b6d68026b8bcd314ad0abd9db8b759c37f4fcfd8c913e9fa"
EXPECTED_SPLIT_MANIFEST_SHA256 = "ffca6a0b446d7ea68298eef9f64c5fca0546f568ab92e47b5fdb368bb96c6b92"
EXPECTED_MODEL_VERSION = "w3-v1-f25afb32-ffca6a0b"

SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SAFE_TAG_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
SAFE_ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,160}$")
SAFE_JOBLIB_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.joblib$")

MAX_SINGLE_ARCHIVE_FILE_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_TOTAL_ARCHIVE_BYTES = 100 * 1024 * 1024  # 100 MiB
MAX_ARCHIVE_MEMBER_COUNT = 25  # 18 .joblib + bundle_manifest.json + optional small manifest

ALLOWED_ASSET_REDIRECT_HOSTS: frozenset[str] = frozenset(
    {
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com",
    }
)

FORBIDDEN_WORKFLOW_TRIGGERS: frozenset[str] = frozenset(
    {
        "push",
        "pull_request",
        "pull_request_target",
        "schedule",
        "workflow_run",
        "release",
        "issue_comment",
        "repository_dispatch",
        "workflow_call",
    }
)

FORBIDDEN_SANITIZED_KEYS: frozenset[str] = frozenset(
    {
        "baseline_pm25_ug_m3",
        "actual_pm25_ug_m3",
        "predictions",
        "raw_predictions",
        "predicted_pm25_ug_m3",
        "y_pred",
    }
)

SECRET_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("github_pat_or_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_fine_grained_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("bearer_header", re.compile(r"Authorization\s*:\s*Bearer\s+\S+", re.IGNORECASE)),
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _strip_yaml_comment(line: str) -> str:
    """移除未在引號內之 YAML 註解（保留引號內之 `#`）。"""
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _extract_top_level_block(lines: list[str], key: str) -> list[str] | None:
    """擷取縮排為 0 的指定頂層 YAML 區塊內容（不含註解行）。"""
    start_idx: int | None = None
    inline_val: str | None = None
    pat = re.compile(rf"^{re.escape(key)}\s*:(.*)$")
    for idx, raw in enumerate(lines):
        cleaned = _strip_yaml_comment(raw)
        if not cleaned.strip():
            continue
        if not raw.startswith((" ", "\t")):
            m = pat.match(cleaned)
            if m:
                start_idx = idx
                inline_val = m.group(1).strip()
                break
    if start_idx is None:
        return None
    block: list[str] = []
    if inline_val:
        block.append(f"__INLINE__:{inline_val}")
    for raw in lines[start_idx + 1 :]:
        cleaned = _strip_yaml_comment(raw)
        if not cleaned.strip():
            continue
        if not raw.startswith((" ", "\t")):
            break
        block.append(cleaned)
    return block


def audit_private_workflow_template(
    yaml_text: str,
    *,
    expected_public_repo: str = PUBLIC_REPO_SLUG,
) -> dict[str, Any]:
    """對私有驗證 GitHub Actions Workflow 範本執行無第三方相依之嚴格安全契約稽核。"""
    violations: list[str] = []
    raw_lines = yaml_text.splitlines()
    code_lines = [_strip_yaml_comment(ln) for ln in raw_lines]
    code_text = "\n".join(code_lines)

    # 1) 檢查 `on:` 僅允許 workflow_dispatch
    on_block = _extract_top_level_block(raw_lines, "on")
    if on_block is None:
        violations.append("missing_on_trigger_block")
    else:
        triggers_found: set[str] = set()
        if on_block and on_block[0].startswith("__INLINE__:"):
            inline = on_block[0].split(":", 1)[1].strip()
            for tok in re.findall(r"[A-Za-z0-9_]+", inline):
                triggers_found.add(tok)
        else:
            indents = [len(ln) - len(ln.lstrip(" ")) for ln in on_block if ln.strip()]
            min_indent = min(indents) if indents else 2
            for ln in on_block:
                indent = len(ln) - len(ln.lstrip(" "))
                stripped = ln.strip()
                if indent == min_indent:
                    if stripped.startswith("- "):
                        triggers_found.add(stripped[2:].strip().strip("\"'"))
                    elif ":" in stripped:
                        triggers_found.add(stripped.split(":", 1)[0].strip().strip("\"'"))
        if "workflow_dispatch" not in triggers_found:
            violations.append("missing_workflow_dispatch_trigger")
        disallowed = sorted(triggers_found & FORBIDDEN_WORKFLOW_TRIGGERS)
        if disallowed:
            violations.append(f"forbidden_workflow_triggers:{','.join(disallowed)}")
        unknown_triggers = sorted(triggers_found - {"workflow_dispatch"} - FORBIDDEN_WORKFLOW_TRIGGERS)
        if unknown_triggers:
            violations.append(f"unexpected_workflow_triggers:{','.join(unknown_triggers)}")

    # 2) 檢查 `permissions:` 強制僅含 `contents: read`
    perm_block = _extract_top_level_block(raw_lines, "permissions")
    if perm_block is None:
        violations.append("missing_top_level_permissions")
    else:
        if perm_block and perm_block[0].startswith("__INLINE__:"):
            inline_perm = perm_block[0].split(":", 1)[1].strip().strip("\"'")
            violations.append(f"invalid_inline_permissions:{inline_perm}")
        else:
            perms: dict[str, str] = {}
            for ln in perm_block:
                stripped = ln.strip()
                if ":" in stripped:
                    k, v = stripped.split(":", 1)
                    perms[k.strip()] = v.strip().strip("\"'")
            if perms != {"contents": "read"}:
                violations.append("permissions_not_strictly_contents_read")
    # 亦檢查 job 層級不得暗藏 write 權限
    if re.search(r"^\s+[a-z0-9_-]+\s*:\s*write\b", code_text, re.IGNORECASE | re.MULTILINE):
        violations.append("write_permission_detected")
    if re.search(r"^\s*permissions\s*:\s*write-all\b", code_text, re.IGNORECASE | re.MULTILINE):
        violations.append("write_all_permission_detected")

    # 3) 檢查 runner 與 Python 3.12 固定版本
    runs_on_matches = re.findall(r"^\s+runs-on\s*:\s*([^\s]+)", code_text, re.MULTILINE)
    if not runs_on_matches or any(r.strip("\"'") not in {"ubuntu-latest", "ubuntu-24.04", "ubuntu-22.04"} for r in runs_on_matches):
        violations.append("runner_must_be_ubuntu_linux")
    if not re.search(r'python-version\s*:\s*["\']?3\.12["\']?', code_text):
        violations.append("python_3_12_not_pinned")

    # 4) 檢查所有 `uses:` Action 皆固定版本（拒絕 @main / @master / @HEAD / 無版本）
    uses_refs = re.findall(r"^\s+(?:-\s+)?uses\s*:\s*([^\s]+)", code_text, re.MULTILINE)
    if not uses_refs:
        violations.append("no_actions_uses_found")
    for ref in uses_refs:
        ref_clean = ref.strip("\"'")
        if ref_clean.startswith("actions/upload-artifact"):
            violations.append("forbidden_upload_artifact_in_private_workflow")
        if ref_clean.startswith("actions/cache"):
            violations.append("forbidden_actions_cache_in_private_workflow")
        if "@" not in ref_clean:
            violations.append(f"unpinned_action_ref:{ref_clean}")
            continue
        _, version_part = ref_clean.rsplit("@", 1)
        if version_part.lower() in {"main", "master", "head", "latest", "develop"}:
            violations.append(f"mutable_branch_action_ref:{ref_clean}")
        elif not (COMMIT_SHA40_RE.fullmatch(version_part) or re.fullmatch(r"v\d+(?:\.\d+\.\d+)?", version_part)):
            violations.append(f"invalid_action_pin:{ref_clean}")

    # 5) 檢查公開倉庫 checkout 必須指定 repository、persist-credentials: false，且 ref 必為固定 commit SHA 驗證流程（禁止任意分支或 PR ref）
    if expected_public_repo not in code_text:
        violations.append("missing_expected_public_repo_checkout")
    if not re.search(r"persist-credentials\s*:\s*false\b", code_text):
        violations.append("checkout_missing_persist_credentials_false")
    # 尋找 checkout block 的 ref 設定
    checkout_refs = re.findall(r"^\s+ref\s*:\s*(.+)$", code_text, re.MULTILINE)
    if not checkout_refs:
        violations.append("checkout_missing_pinned_commit_ref")
    else:
        for cref in checkout_refs:
            cval = cref.strip().strip("\"'")
            is_literal_sha40 = bool(COMMIT_SHA40_RE.fullmatch(cval))
            is_validated_sha_input = (
                cval == "${{ inputs.public_repo_commit_sha }}"
                and bool(re.search(r"\^\[0-9a-f\]\{40\}\$", code_text))
                and bool(re.search(r'default\s*:\s*["\']?[0-9a-f]{40}["\']?', code_text))
            )
            if not (is_literal_sha40 or is_validated_sha_input):
                violations.append("checkout_ref_not_pinned_40hex_commit_sha")
    if re.search(r"\$\{\{\s*github\.(?:head_ref|ref|event\.pull_request)", code_text):
        violations.append("untrusted_pr_or_branch_ref_detected")

    # 6) 禁止公開 Release URL、禁止 set -x、禁止命令列或 stdout 洩漏 Token
    if re.search(
        rf"https?://github\.com/{re.escape(expected_public_repo)}/releases/",
        code_text,
        re.IGNORECASE,
    ):
        violations.append("forbidden_public_release_url")
    if re.search(r"https?://raw\.githubusercontent\.com/", code_text, re.IGNORECASE):
        violations.append("forbidden_public_raw_github_url")
    if re.search(r"\bset\s+(?:-[a-zA-Z]*x[a-zA-Z]*|-o\s+xtrace)\b", code_text):
        violations.append("forbidden_shell_xtrace_set_x")
    if re.search(r"(?:echo|printf)\s+[^\n]*(?:GITHUB_TOKEN|secrets\.)", code_text):
        violations.append("forbidden_token_echo_to_stdout")
    if re.search(r"--token\s+\$|\bBearer\s+\$\{\{\s*secrets\.", code_text):
        violations.append("forbidden_token_in_cli_args")

    # 7) 確認 CPU-only 安裝、先驗雜湊再載入腳本、既有 verify-linux + require-linux-py312 與 always() 清理步驟
    if ".[ml-cpu]" not in code_text or "requirements.lock.txt" not in code_text:
        violations.append("missing_locked_ml_cpu_install")
    if "scripts/w6_realml_private_parity_gate.py" not in code_text or "--mode fetch-and-verify-assets" not in code_text:
        violations.append("missing_preload_asset_fetch_and_hash_gate")
    if (
        "scripts/w6c2b2a_real_w3_local_parity.py" not in code_text
        or "--mode verify-linux" not in code_text
        or "--require-linux-py312" not in code_text
    ):
        violations.append("missing_existing_verify_linux_parity_invocation")
    if "--mode verify-sanitized-output" not in code_text:
        violations.append("missing_sanitized_output_verification_gate")
    if "if: always()" not in code_text or "rm -rf" not in code_text:
        violations.append("missing_always_cleanup_step")

    # 8) 確認禁止公開合成偽裝旗標出現在正式私有驗證工作流
    if "--allow-synthetic" in code_text:
        violations.append("forbidden_allow_synthetic_flag_in_real_workflow")

    deduped = list(dict.fromkeys(violations))
    return {
        "schema_version": GATE_SCHEMA_VERSION,
        "mode": "audit-workflow",
        "status": "passed" if not deduped else "failed",
        "passed": len(deduped) == 0,
        "expected_public_repo": expected_public_repo,
        "violations": deduped,
    }


class _SafeGitHubAssetRedirectHandler(urllib.request.HTTPRedirectHandler):
    """下載 GitHub Private Release Asset 時，僅允許重導至官方資產主機，並於跨主機時剝離 Authorization。"""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        parsed = urllib.parse.urlparse(newurl)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or host not in ALLOWED_ASSET_REDIRECT_HOSTS:
            raise urllib.error.URLError("blocked_untrusted_asset_redirect_host")
        new_headers = {
            k: v
            for k, v in req.header_items()
            if k.lower() not in {"authorization", "host"}
        }
        return urllib.request.Request(newurl, headers=new_headers, method="GET")


def _default_github_api_fetch(
    url: str,
    *,
    headers: Mapping[str, str],
    timeout_sec: float = 30.0,
) -> tuple[int, bytes]:
    """僅存取 https://api.github.com 並在跨主機重導至官方 Asset 主機時自動移除 Authorization。"""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != "api.github.com":
        raise ValueError("non_github_api_url_rejected")
    opener = urllib.request.build_opener(_SafeGitHubAssetRedirectHandler())
    req = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""


def validate_private_repo_slug(private_repo: str) -> tuple[bool, str | None]:
    """驗證目標私有 Repo 格式，嚴格拒絕 URL 與公開倉庫 `sam052003/AirGuard-AI`。"""
    text = (private_repo or "").strip()
    if not text:
        return False, "private_repo_required"
    if "://" in text or text.lower().startswith(("http", "github.com")):
        return False, "public_or_raw_url_disallowed"
    if not REPO_SLUG_RE.fullmatch(text):
        return False, "invalid_private_repo_slug"
    if text.lower() == PUBLIC_REPO_SLUG.lower():
        return False, "public_repo_disallowed_for_private_assets"
    return True, None


def safe_extract_selected_bundle_tarball(
    tarball_path: Path,
    dest_dir: Path,
    *,
    allow_extra_manifest_files: bool = False,
) -> tuple[bool, list[str], list[str]]:
    """安全解壓精選 18 模型 tar.gz（封鎖路徑穿越、符號連結、絕對路徑、超大檔案與未核准副檔名）。"""
    errors: list[str] = []
    extracted_names: list[str] = []
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    total_bytes = 0

    try:
        with tarfile.open(tarball_path, mode="r:*") as tf:
            members = tf.getmembers()
            if not members:
                return False, ["empty_bundle_archive"], []
            if len(members) > MAX_ARCHIVE_MEMBER_COUNT:
                return False, ["archive_member_count_exceeded"], []
            for m in members:
                if m.isdir():
                    continue
                if m.issym() or m.islnk() or not m.isfile():
                    errors.append("archive_disallowed_member_type")
                    continue
                if m.size < 0 or m.size > MAX_SINGLE_ARCHIVE_FILE_BYTES:
                    errors.append("archive_member_size_exceeded")
                    continue
                total_bytes += m.size
                if total_bytes > MAX_TOTAL_ARCHIVE_BYTES:
                    errors.append("archive_total_size_exceeded")
                    break
                raw_name = m.name.replace("\\", "/")
                if not raw_name or raw_name.startswith("/") or ".." in Path(raw_name).parts:
                    errors.append("archive_path_traversal_detected")
                    continue
                while raw_name.startswith("./"):
                    raw_name = raw_name[2:]
                if not raw_name or raw_name.startswith("/") or ".." in Path(raw_name).parts:
                    errors.append("archive_path_traversal_detected")
                    continue
                parts = Path(raw_name).parts
                # 僅允許平鋪檔名，或單層外包裝目錄（例如 w3_taichung6_selected18/<file>）
                if len(parts) > 2:
                    errors.append("archive_nested_directory_disallowed")
                    continue
                fname = parts[-1]
                allowed_name = fname == "bundle_manifest.json" or bool(SAFE_JOBLIB_FILENAME_RE.fullmatch(fname))
                if allow_extra_manifest_files and fname in {"source_manifest.json", "SHA256SUMS.txt"}:
                    allowed_name = True
                if not allowed_name:
                    errors.append("archive_unexpected_filename")
                    continue
                if fname in extracted_names:
                    errors.append("archive_duplicate_filename")
                    continue
                target_path = (dest_dir / fname).resolve()
                if target_path.parent != dest_resolved:
                    errors.append("archive_path_escape_detected")
                    continue
                src_fh = tf.extractfile(m)
                if src_fh is None:
                    errors.append("archive_unreadable_member")
                    continue
                with src_fh:
                    target_path.write_bytes(src_fh.read())
                extracted_names.append(fname)
    except (tarfile.TarError, OSError):
        return False, ["archive_corrupt_or_unreadable"], []

    return len(errors) == 0, list(dict.fromkeys(errors)), sorted(extracted_names)


def verify_extracted_bundle_before_load(
    *,
    selected_bundle_dir: Path,
    baseline_json_path: Path,
    expected_source_manifest_sha256: str,
    expected_selected_manifest_sha256: str,
    expected_model_version: str,
    expected_split_manifest_sha256: str | None = None,
    allow_synthetic_fixture: bool = False,
    nvidia_mib_fn: Callable[[], float] | None = None,
) -> tuple[bool, list[str], dict[str, Any]]:
    """在呼叫任何 `joblib.load()` 前，強制於信任邊界內核對雙重 Manifest SHA、18 檔 SHA、42 維特徵、Windows 基線與零 CUDA。"""
    errors: list[str] = []

    src_pin = (expected_source_manifest_sha256 or "").strip().lower()
    sel_pin = (expected_selected_manifest_sha256 or "").strip().lower()
    split_pin = (expected_split_manifest_sha256 or "").strip().lower() or None
    mv_pin = (expected_model_version or "").strip()

    if not SHA256_HEX_RE.fullmatch(src_pin):
        errors.append("expected_source_manifest_sha256_missing_or_invalid")
    if not SHA256_HEX_RE.fullmatch(sel_pin):
        errors.append("expected_selected_manifest_sha256_missing_or_invalid")
    if split_pin is not None and not SHA256_HEX_RE.fullmatch(split_pin):
        errors.append("expected_split_manifest_sha256_invalid")
    if not mv_pin:
        errors.append("expected_model_version_required")

    cuda_mib = (nvidia_mib_fn or measure_nvidia_cuda_mib)()
    if cuda_mib > 0.0:
        errors.append(f"linux_cuda_wheel_detected:{cuda_mib:.2f}_mib")

    manifest_path = selected_bundle_dir / "bundle_manifest.json"
    if not manifest_path.is_file():
        return False, list(dict.fromkeys(errors + ["selected_manifest_missing"])), {"nvidia_cuda_mib": cuda_mib}

    actual_sel_sha = _sha256_file(manifest_path)
    if SHA256_HEX_RE.fullmatch(sel_pin) and actual_sel_sha != sel_pin:
        errors.append("selected_manifest_sha256_mismatch")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return False, list(dict.fromkeys(errors + ["selected_manifest_unreadable"])), {"nvidia_cuda_mib": cuda_mib}

    if not isinstance(manifest, Mapping):
        return False, list(dict.fromkeys(errors + ["selected_manifest_not_object"])), {"nvidia_cuda_mib": cuda_mib}

    # 拒絕合成封包冒充真實 W3 模型
    origin = str(manifest.get("data_origin") or "").strip().lower()
    actual_mv = str(manifest.get("model_version") or "").strip()
    is_synth = origin in {"synthetic", "synthetic_fixture"} or "syntheti" in actual_mv.lower()
    if is_synth and not allow_synthetic_fixture:
        errors.append("synthetic_bundle_disallowed_without_flag")

    actual_parent_sha = str(manifest.get("parent_bundle_manifest_sha256") or "").strip().lower()
    if not SHA256_HEX_RE.fullmatch(actual_parent_sha):
        errors.append("parent_bundle_manifest_sha256_missing_or_invalid")
    elif SHA256_HEX_RE.fullmatch(src_pin) and actual_parent_sha != src_pin:
        errors.append("parent_bundle_manifest_sha256_mismatch")

    actual_split_sha = str(manifest.get("split_manifest_sha256") or "").strip().lower()
    if split_pin is not None and actual_split_sha != split_pin:
        errors.append("split_manifest_sha256_mismatch")

    if mv_pin and actual_mv != mv_pin:
        errors.append("model_version_mismatch")

    # 42 維特徵名稱與順序檢查
    fs = manifest.get("feature_schema") if isinstance(manifest.get("feature_schema"), Mapping) else {}
    fs_ver = fs.get("feature_schema_version") or fs.get("schema_version") or fs.get("version")
    fs_names = fs.get("feature_names")
    if fs_ver != FEATURE_SCHEMA_VERSION or not isinstance(fs_names, list) or tuple(fs_names) != FEATURE_NAMES:
        errors.append("feature_schema_mismatch")

    # 逐檔核對 manifest 宣告之最佳模型檔案、test_excluded=true、6站×3時距=18檔與磁碟實際 SHA256
    stations = manifest.get("stations") if isinstance(manifest.get("stations"), Mapping) else {}
    station_ids = sorted(str(s) for s in stations.keys())
    if not allow_synthetic_fixture and set(station_ids) != set(OFFICIAL_TAICHUNG_STATIONS):
        errors.append("incomplete_taichung6_coverage")

    manifest_file_hashes: dict[str, str] = {}
    verified_pairs: set[tuple[str, int]] = set()
    check_stations = list(OFFICIAL_TAICHUNG_STATIONS) if not allow_synthetic_fixture else station_ids
    for sid in check_stations:
        st_meta = stations.get(sid)
        if not isinstance(st_meta, Mapping):
            errors.append("incomplete_taichung6_coverage")
            continue
        horizons = st_meta.get("horizons") if isinstance(st_meta.get("horizons"), Mapping) else {}
        for h in (1, 3, 6):
            h_meta = horizons.get(f"{h}h")
            if not isinstance(h_meta, Mapping):
                errors.append("incomplete_taichung6_coverage")
                continue
            best = str(h_meta.get("selected_best_ml_model") or "").strip()
            models_map = h_meta.get("models") if isinstance(h_meta.get("models"), Mapping) else {}
            m_meta = models_map.get(best) if best else None
            if not isinstance(m_meta, Mapping):
                errors.append("incomplete_taichung6_coverage")
                continue
            if m_meta.get("test_excluded") is not True:
                errors.append("test_excluded_flag_missing_or_false")
            fname = str(m_meta.get("file") or "").strip()
            declared_sha = str(m_meta.get("sha256") or "").strip().lower()
            if not SAFE_JOBLIB_FILENAME_RE.fullmatch(fname) or not SHA256_HEX_RE.fullmatch(declared_sha):
                errors.append("manifest_model_entry_invalid")
                continue
            if fname in manifest_file_hashes:
                errors.append("duplicate_model_filename")
                continue
            fpath = selected_bundle_dir / fname
            if not fpath.is_file():
                errors.append("model_file_missing_on_disk")
                continue
            disk_sha = _sha256_file(fpath)
            if disk_sha != declared_sha:
                errors.append("model_file_sha256_mismatch_before_load")
                continue
            manifest_file_hashes[fname] = disk_sha
            verified_pairs.add((sid, h))

    # 拒絕磁碟上出現未列於 manifest 的多餘 .joblib 檔案（防止未稽核 pickle 夾帶）
    disk_joblibs = sorted(p.name for p in selected_bundle_dir.glob("*.joblib"))
    if sorted(manifest_file_hashes.keys()) != disk_joblibs:
        errors.append("unexpected_extra_or_missing_joblib_files")

    if not allow_synthetic_fixture:
        if verified_pairs != EXPECTED_OFFICIAL_PAIRS or len(manifest_file_hashes) != 18:
            errors.append("incomplete_taichung6_coverage")

    # 核對 Windows 來源基線 JSON 與全部 18 檔雜湊一致
    baseline_meta: dict[str, Any] = {}
    if not baseline_json_path.is_file():
        errors.append("windows_baseline_json_missing")
    else:
        try:
            baseline_data = json.loads(baseline_json_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            errors.append("baseline_json_unreadable_or_corrupt")
            baseline_data = None
        if baseline_data is not None:
            ok_base, base_errs, baseline_meta = validate_windows_baseline_provenance(
                baseline_data,
                expected_selected_manifest_sha256=sel_pin,
                expected_model_version=mv_pin,
                expected_source_manifest_sha256=src_pin,
                allow_synthetic_fixture=allow_synthetic_fixture,
            )
            if not ok_base:
                errors.extend(base_errs)
            base_files = baseline_data.get("selected_file_sha256s") if isinstance(baseline_data, Mapping) else None
            if not isinstance(base_files, Mapping) or dict(base_files) != manifest_file_hashes:
                errors.append("selected_file_hashes_mismatch_with_baseline")

    deduped = list(dict.fromkeys(errors))
    summary = {
        "schema_version": GATE_SCHEMA_VERSION,
        "mode": "pre_load_integrity_gate",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "status": "passed" if not deduped else "failed",
        "ready_for_joblib_load": len(deduped) == 0,
        "is_synthetic_bundle": is_synth,
        "model_version": actual_mv or None,
        "parent_bundle_manifest_sha256": actual_parent_sha or None,
        "selected_manifest_sha256": actual_sel_sha,
        "split_manifest_sha256": actual_split_sha or None,
        "feature_schema_version": fs_ver,
        "feature_count": len(fs_names) if isinstance(fs_names, list) else 0,
        "verified_model_file_count": len(manifest_file_hashes),
        "verified_station_ids": sorted({sid for sid, _ in verified_pairs}),
        "nvidia_cuda_mib": cuda_mib,
        "baseline_provenance": baseline_meta,
        "diagnostics": deduped,
        "sanitization_verified": True,
    }
    return len(deduped) == 0, deduped, summary


def fetch_and_verify_private_release_assets(
    *,
    private_repo: str,
    release_tag: str,
    bundle_asset_name: str,
    baseline_asset_name: str,
    output_dir: Path,
    expected_source_manifest_sha256: str,
    expected_selected_manifest_sha256: str,
    expected_model_version: str,
    expected_split_manifest_sha256: str | None = None,
    token_env_name: str = "GITHUB_TOKEN",
    allow_synthetic_fixture: bool = False,
    fetch_fn: Callable[..., tuple[int, bytes]] | None = None,
    nvidia_mib_fn: Callable[[], float] | None = None,
) -> tuple[int, dict[str, Any]]:
    """自獨立私有 GitHub Repository Release Assets 安全下載並於載入 joblib 前完成全檔 SHA256 與契約驗證。"""
    ok_slug, slug_err = validate_private_repo_slug(private_repo)
    if not ok_slug:
        return 1, {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "failed",
            "ready_for_joblib_load": False,
            "diagnostics": [slug_err or "invalid_private_repo_slug"],
            "sanitization_verified": True,
        }

    tag_s = (release_tag or "").strip()
    b_name = (bundle_asset_name or "").strip()
    base_name = (baseline_asset_name or "").strip()
    if not SAFE_TAG_RE.fullmatch(tag_s):
        return 1, {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "failed",
            "ready_for_joblib_load": False,
            "diagnostics": ["invalid_release_tag"],
            "sanitization_verified": True,
        }
    if not SAFE_ASSET_NAME_RE.fullmatch(b_name) or not SAFE_ASSET_NAME_RE.fullmatch(base_name):
        return 1, {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "failed",
            "ready_for_joblib_load": False,
            "diagnostics": ["invalid_asset_name"],
            "sanitization_verified": True,
        }
    if "://" in b_name or "://" in base_name or "://" in tag_s:
        return 1, {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "failed",
            "ready_for_joblib_load": False,
            "diagnostics": ["public_or_raw_url_disallowed"],
            "sanitization_verified": True,
        }

    token = (os.environ.get(token_env_name) or "").strip()
    if not token:
        return 2, {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "blocked",
            "ready_for_joblib_load": False,
            "diagnostics": ["missing_private_release_auth_token"],
            "sanitization_verified": True,
        }

    fetcher = fetch_fn or _default_github_api_fetch
    api_headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "AirGuard-AI-Private-Parity-Gate",
    }

    # 1) 確認目標 Repository 實際為 `private: true`（拒絕任何公開倉庫）
    repo_url = f"https://api.github.com/repos/{private_repo}"
    code_repo, body_repo = fetcher(repo_url, headers=api_headers, timeout_sec=20.0)
    if code_repo != 200:
        return (2 if code_repo in {401, 403, 404} else 1), {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "blocked" if code_repo in {401, 403, 404} else "failed",
            "ready_for_joblib_load": False,
            "diagnostics": [f"private_repo_lookup_http_{code_repo}"],
            "sanitization_verified": True,
        }
    try:
        repo_meta = json.loads(body_repo.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 1, {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "failed",
            "ready_for_joblib_load": False,
            "diagnostics": ["private_repo_metadata_invalid_json"],
            "sanitization_verified": True,
        }
    if repo_meta.get("private") is not True:
        return 1, {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "failed",
            "ready_for_joblib_load": False,
            "diagnostics": ["repository_not_private_rejected"],
            "sanitization_verified": True,
        }

    # 2) 取得指定 Release tag 之 Asset ID（絕不使用公開 browser_download_url）
    rel_url = f"https://api.github.com/repos/{private_repo}/releases/tags/{urllib.parse.quote(tag_s, safe='')}"
    code_rel, body_rel = fetcher(rel_url, headers=api_headers, timeout_sec=20.0)
    if code_rel != 200:
        return (2 if code_rel in {401, 403, 404} else 1), {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "blocked" if code_rel in {401, 403, 404} else "failed",
            "ready_for_joblib_load": False,
            "diagnostics": [f"private_release_lookup_http_{code_rel}"],
            "sanitization_verified": True,
        }
    try:
        rel_meta = json.loads(body_rel.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 1, {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "failed",
            "ready_for_joblib_load": False,
            "diagnostics": ["private_release_metadata_invalid_json"],
            "sanitization_verified": True,
        }

    assets_by_name: dict[str, int] = {}
    for item in rel_meta.get("assets") or []:
        if isinstance(item, Mapping) and isinstance(item.get("id"), int):
            assets_by_name[str(item.get("name") or "")] = int(item["id"])
    missing_assets = [n for n in (b_name, base_name) if n not in assets_by_name]
    if missing_assets:
        return 2, {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "blocked",
            "ready_for_joblib_load": False,
            "diagnostics": ["required_release_asset_missing"],
            "sanitization_verified": True,
        }

    # 3) 透過認證 Asset API 下載至臨時受控目錄
    output_dir.mkdir(parents=True, exist_ok=True)
    bundle_tar_path = output_dir / b_name
    baseline_path = output_dir / base_name
    selected_dir = output_dir / "selected_bundle"

    asset_headers = dict(api_headers)
    asset_headers["Accept"] = "application/octet-stream"

    for fname, dest_path in ((b_name, bundle_tar_path), (base_name, baseline_path)):
        aid = assets_by_name[fname]
        dl_url = f"https://api.github.com/repos/{private_repo}/releases/assets/{aid}"
        dl_code, dl_bytes = fetcher(dl_url, headers=asset_headers, timeout_sec=60.0)
        if dl_code != 200 or not dl_bytes:
            return 1, {
                "schema_version": GATE_SCHEMA_VERSION,
                "mode": "fetch-and-verify-assets",
                "status": "failed",
                "ready_for_joblib_load": False,
                "diagnostics": [f"release_asset_download_http_{dl_code}"],
                "sanitization_verified": True,
            }
        dest_path.write_bytes(dl_bytes)

    # 4) 安全解壓封包
    ok_ext, ext_errs, _ = safe_extract_selected_bundle_tarball(bundle_tar_path, selected_dir)
    if not ok_ext:
        return 1, {
            "schema_version": GATE_SCHEMA_VERSION,
            "mode": "fetch-and-verify-assets",
            "status": "failed",
            "ready_for_joblib_load": False,
            "diagnostics": ext_errs,
            "sanitization_verified": True,
        }

    # 5) 載入 joblib 前的完整雙重 SHA、18 檔 SHA、42 維特徵、Windows 基線與 CPU-only 驗證
    ok_pre, pre_errs, pre_summary = verify_extracted_bundle_before_load(
        selected_bundle_dir=selected_dir,
        baseline_json_path=baseline_path,
        expected_source_manifest_sha256=expected_source_manifest_sha256,
        expected_selected_manifest_sha256=expected_selected_manifest_sha256,
        expected_model_version=expected_model_version,
        expected_split_manifest_sha256=expected_split_manifest_sha256,
        allow_synthetic_fixture=allow_synthetic_fixture,
        nvidia_mib_fn=nvidia_mib_fn,
    )
    pre_summary["mode"] = "fetch-and-verify-assets"
    pre_summary["private_repo_verified"] = True
    pre_summary["release_tag"] = tag_s
    return (0 if ok_pre else 1), pre_summary


def _find_forbidden_keys(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if str(k) in FORBIDDEN_SANITIZED_KEYS:
                found.append(str(k))
            found.extend(_find_forbidden_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_find_forbidden_keys(item))
    return list(dict.fromkeys(found))


def verify_sanitized_parity_output(report: Mapping[str, Any]) -> tuple[bool, list[str], str]:
    """二次稽核脫敏 Parity 報告，確保零路徑、零 Token、零原始預測向量，並產出可公開閱讀之 Markdown 摘要。"""
    errors: list[str] = []
    if not isinstance(report, Mapping):
        return False, ["sanitized_report_not_object"], ""

    forbidden_keys = _find_forbidden_keys(report)
    if forbidden_keys:
        errors.append(f"forbidden_raw_prediction_keys:{','.join(sorted(forbidden_keys))}")

    if report.get("raw_predictions_omitted_for_sanitization") is not True:
        errors.append("missing_raw_predictions_omitted_flag")
    if report.get("sanitization_verified") is not True:
        errors.append("missing_sanitization_verified_flag")

    serialized = json.dumps(report, ensure_ascii=False)
    path_leaks = assert_no_sensitive_paths_or_secrets(serialized)
    if path_leaks:
        errors.append(f"sensitive_path_or_secret_leak:{','.join(path_leaks)}")
    for label, pat in SECRET_TOKEN_PATTERNS:
        if pat.search(serialized):
            errors.append(f"secret_token_leak:{label}")

    if errors:
        return False, list(dict.fromkeys(errors)), ""

    rt = report.get("linux_runtime_versions") if isinstance(report.get("linux_runtime_versions"), Mapping) else {}
    perf = report.get("performance") if isinstance(report.get("performance"), Mapping) else {}
    md_lines = [
        "## W6-RealML-G1｜Linux Python 3.12 Parity 脫敏驗證摘要",
        "",
        "> **脫敏聲明**：本摘要已通過路徑、憑證與原始預測向量過濾檢核，不含任何 `.joblib` 模型檔、原始預測向量或本機絕對路徑。",
        "",
        "| 項目 | 實測結果 |",
        "|---|---|",
        f"| 執行狀態 (`status`) | `{report.get('status')}` |",
        f"| 真實 Linux Py3.12 ABI Gate (`real_w3_linux_py312_abi_parity`) | `{report.get('real_w3_linux_py312_abi_parity')}` |",
        f"| 跨平台 Windows → Linux 驗證 (`cross_platform_windows_to_linux_verified`) | `{report.get('cross_platform_windows_to_linux_verified')}` |",
        f"| 合成封包標記 (`is_synthetic_bundle`) | `{report.get('is_synthetic_bundle')}` |",
        f"| 模型版本 (`model_version`) | `{report.get('model_version')}` |",
        f"| 來源 Manifest SHA256 | `{report.get('source_manifest_sha256')}` |",
        f"| Selected Manifest SHA256 | `{report.get('selected_manifest_sha256')}` |",
        f"| 特徵規格 (`feature_schema_version`) | `{report.get('feature_schema_version')}` |",
        f"| 驗證配對數 (`verified_pairs_count`) | `{report.get('verified_pairs_count')}` |",
        f"| 最大絕對誤差 (`max_abs_diff_ug_m3`) | `{report.get('max_abs_diff_ug_m3')}` (tol <= `1e-4`) |",
        f"| 最大相對誤差 (`max_rel_diff`) | `{report.get('max_rel_diff')}` (tol <= `1e-4`) |",
        f"| Linux Runtime / Python | `{rt.get('system')} {rt.get('machine')} / Python {rt.get('python')}` |",
        f"| NVIDIA CUDA 體積 (`nvidia_cuda_mib`) | `{rt.get('nvidia_cuda_mib')} MiB` |",
        f"| 冷載入 / 單站平均推論 / Peak RSS | `{perf.get('cold_load_ms')} ms` / `{perf.get('per_station_infer_ms_avg')} ms` / `{perf.get('peak_rss_mib')} MiB` |",
        f"| 診斷碼 (`diagnostics`) | `{report.get('diagnostics')}` |",
        "",
    ]
    return True, [], "\n".join(md_lines)


def minimize_windows_baseline(baseline_data: Mapping[str, Any]) -> dict[str, Any]:
    """最小化 Windows 原生基線 JSON：僅保留跨平台比對所需欄位，移除可能含主機名稱之 `runtime.platform` 與效能明細。"""
    rt = baseline_data.get("runtime") if isinstance(baseline_data.get("runtime"), Mapping) else {}
    minimal_preds: list[dict[str, Any]] = []
    for item in baseline_data.get("predictions") or []:
        if not isinstance(item, Mapping):
            continue
        minimal_preds.append(
            {
                "station_id": str(item.get("station_id") or ""),
                "horizon_h": int(item.get("horizon_h") or 0),
                "model_name": str(item.get("model_name") or ""),
                "pm25_ug_m3": float(item["pm25_ug_m3"]),
            }
        )
    return {
        "schema_version": str(baseline_data.get("schema_version") or "w6c2.model_parity.v1"),
        "mode": "export_and_baseline",
        "is_synthetic_bundle": bool(baseline_data.get("is_synthetic_bundle", False)),
        "model_version": str(baseline_data.get("model_version") or ""),
        "parent_bundle_manifest_sha256": str(baseline_data.get("parent_bundle_manifest_sha256") or ""),
        "selected_manifest_sha256": str(baseline_data.get("selected_manifest_sha256") or ""),
        "split_manifest_sha256": baseline_data.get("split_manifest_sha256"),
        "feature_schema_version": str(baseline_data.get("feature_schema_version") or ""),
        "feature_count": int(baseline_data.get("feature_count") or 0),
        "origin_at_utc": str(baseline_data.get("origin_at_utc") or ""),
        "input_fixture_sha256": str(baseline_data.get("input_fixture_sha256") or ""),
        "selected_file_sha256s": dict(baseline_data.get("selected_file_sha256s") or {}),
        "runtime": {
            "system": str(rt.get("system") or ""),
            "machine": str(rt.get("machine") or ""),
            "python": str(rt.get("python") or ""),
            "python_minor": str(rt.get("python_minor") or ""),
            "xgboost_distribution": str(rt.get("xgboost_distribution") or ""),
            "packages": dict(rt.get("packages") or {}),
        },
        "predictions": minimal_preds,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard W6-RealML-G1-Prep｜私有 W3 模型 Linux 驗證守門與安全稽核工具"
    )
    parser.add_argument(
        "--mode",
        choices=("audit-workflow", "fetch-and-verify-assets", "verify-sanitized-output", "minimize-baseline"),
        required=True,
    )
    parser.add_argument("--workflow-path", default="docs/templates/real-w3-private-verify.workflow.yml.example")
    parser.add_argument("--private-repo", default="")
    parser.add_argument("--release-tag", default="")
    parser.add_argument("--bundle-asset-name", default="w3_taichung6_selected18.tar.gz")
    parser.add_argument("--baseline-asset-name", default="windows_baseline_minimal.json")
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--expected-source-manifest-sha256", default=EXPECTED_SOURCE_MANIFEST_SHA256)
    parser.add_argument("--expected-selected-manifest-sha256", default=EXPECTED_SELECTED_MANIFEST_SHA256)
    parser.add_argument("--expected-split-manifest-sha256", default=EXPECTED_SPLIT_MANIFEST_SHA256)
    parser.add_argument("--expected-model-version", default=EXPECTED_MODEL_VERSION)
    parser.add_argument("--token-env", default="GITHUB_TOKEN")
    parser.add_argument("--allow-synthetic-fixture", action="store_true")
    parser.add_argument("--report-json", default="")
    parser.add_argument("--md-out", default="")
    parser.add_argument("--json-out", default="")
    parser.add_argument("--baseline-in", default="")
    parser.add_argument("--baseline-out", default="")
    args = parser.parse_args(argv)

    if args.mode == "audit-workflow":
        wf_path = Path(args.workflow_path)
        res = audit_private_workflow_template(wf_path.read_text(encoding="utf-8"))
        text = json.dumps(res, ensure_ascii=False, indent=2)
        if args.json_out:
            Path(args.json_out).write_text(text + "\n", encoding="utf-8")
        print(text)
        return 0 if res["passed"] else 1

    if args.mode == "fetch-and-verify-assets":
        if not args.output_dir:
            print(json.dumps({"status": "failed", "diagnostics": ["output_dir_required"]}, ensure_ascii=False))
            return 1
        code, res = fetch_and_verify_private_release_assets(
            private_repo=args.private_repo,
            release_tag=args.release_tag,
            bundle_asset_name=args.bundle_asset_name,
            baseline_asset_name=args.baseline_asset_name,
            output_dir=Path(args.output_dir),
            expected_source_manifest_sha256=args.expected_source_manifest_sha256,
            expected_selected_manifest_sha256=args.expected_selected_manifest_sha256,
            expected_model_version=args.expected_model_version,
            expected_split_manifest_sha256=args.expected_split_manifest_sha256 or None,
            token_env_name=args.token_env,
            allow_synthetic_fixture=bool(args.allow_synthetic_fixture),
        )
        text = json.dumps(res, ensure_ascii=False, indent=2)
        if args.json_out:
            Path(args.json_out).write_text(text + "\n", encoding="utf-8")
        print(text)
        return code

    if args.mode == "verify-sanitized-output":
        rp = Path(args.report_json)
        data = json.loads(rp.read_text(encoding="utf-8"))
        ok, errs, md = verify_sanitized_parity_output(data)
        if not ok:
            print(json.dumps({"status": "failed", "diagnostics": errs}, ensure_ascii=False, indent=2))
            return 1
        if args.md_out:
            Path(args.md_out).write_text(md + "\n", encoding="utf-8")
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    if args.mode == "minimize-baseline":
        src_p = Path(args.baseline_in)
        dst_p = Path(args.baseline_out)
        raw = json.loads(src_p.read_text(encoding="utf-8"))
        minimized = minimize_windows_baseline(raw)
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        dst_p.write_text(json.dumps(minimized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(
            json.dumps(
                {
                    "status": "minimized_local_only",
                    "prediction_count": len(minimized["predictions"]),
                    "selected_file_count": len(minimized["selected_file_sha256s"]),
                    "selected_manifest_sha256": minimized["selected_manifest_sha256"],
                    "raw_predictions_omitted_for_sanitization": True,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
