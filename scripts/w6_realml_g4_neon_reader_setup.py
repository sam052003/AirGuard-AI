#!/usr/bin/env python3
"""W6-RealML-G4｜公開可審查之 Neon 唯讀 API Reader（airguard_api_reader）Pooled TLS 安全設定與 Vercel Canary Sensitive Env 交付工具。

嚴格安全與最小權限契約：
1. 不含任何真實密碼、DSN、API Key 或 Token，且不提供 `--dsn`/`--password`/`--token` 命令列參數。
2. 強制 Vercel 目標白名單（僅允許隔離 G4 Canary `prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll` / Team `team_CUfQ9qW8KQWHBigVq8RBHbxJ`；
   明文禁止寫入正式前端 `prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn` 與正式 Lite 後端 `prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`）。
3. **輪替前強制預檢與既有 Secret 保護（Fail-Closed）**：在連線 Neon 或執行任何 `ALTER ROLE` 之前，先驗證本機 Vercel 登入 Token、
   目標專案身分（`id` 與 `name == airguard-w3-ml-canary`）與專案環境變數權限；若 Canary 專案已存在既有 `AIRGUARD_DATABASE_URL`，
   本工具預設直接 Fail-Closed 中止（不輪替資料庫密碼、不覆寫也不刪除既有 Secret）。未來若需支援受控線上輪替，須另設明確模式並確保可精確恢復原 Secret 與資料庫登入狀態。
4. 強制 Neon 身分與端點鎖定（全部必填，不可省略）：
   - 僅接受透過遮罩輸入（`getpass.getpass`）提供之 `neondb_owner` Direct TLS 連線字串。
   - 強制核對核准 Project（`frosty-brook-48819243`）、Branch（`br-wispy-mud-blqmvv4e`）、
     Direct Endpoint（`ep-icy-credit-blhqoaeb`、`ep-icy-credit-blhqoaeb.c-17.us-east-1.aws.neon.tech`）與資料庫 `neondb`。
   - 唯讀稽核三表存在且均由 `neondb_owner` 擁有、Migration `0001_w6c2_hourly_store_v1` 已套用與三角色最小權限矩陣。
5. 密碼輪替硬鎖定於 **`airguard_api_reader`**（256-bit 隨機密碼），嚴格拒絕修改 `airguard_collector`、`airguard_migrator` 或 `neondb_owner`。
6. 為無伺服器 API 查詢產生 **Neon Pooled TLS（`-pooler`）**連線字串（`ep-icy-credit-blhqoaeb-pooler.c-17.us-east-1.aws.neon.tech`、`sslmode=require`），
   主動實測驗證 `airguard_api_reader` 唯讀最小權限（SELECT 通過；INSERT／DELETE／CREATE TABLE／讀 `hourly_ingest_audit` 全數遭拒），
   並安全寫入隔離 Canary 的 `AIRGUARD_POSTGRES_AUTO_MIGRATE=false`（`plain`）與非覆寫建立 `AIRGUARD_DATABASE_URL`（`sensitive`），
   寫入後複查確認本次建立之確切 Env ID 確實以 `sensitive` 落地。
7. **非破壞性歸屬清理契約**：清理流程僅允許刪除「本次操作建立且已確認歸屬」的 `AIRGUARD_DATABASE_URL` ID，絕不查詢掃描刪除所有同名變數，
   亦絕不刪除 Preflight 之前存在的 Secret；當 Vercel API 逾時、5xx、寫入狀態不明或無法確認建立 ID 歸屬時，採 Fail-Closed（零盲刪）
   並將 Neon `airguard_api_reader` 回滾為 `PASSWORD NULL`，同時輸出脫敏人工復原指示；所有 stdout/stderr 均經防洩漏二次掃描。
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
for _p in (REPO_ROOT, SRC_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from airguard.hourly_store import HourlyStoreUnavailableError  # noqa: E402
from airguard.postgres_store import (  # noqa: E402
    SECURE_SSLMODES,
    classify_postgres_endpoint,
    validate_and_harden_postgres_dsn,
)
from scripts.w6_realml_g3_neon_collector_setup import (  # noqa: E402
    APPROVED_GITHUB_REPO,
    APPROVED_NEON_BRANCH_ID,
    APPROVED_NEON_DATABASE,
    APPROVED_NEON_DIRECT_HOST,
    APPROVED_NEON_ENDPOINT_ID,
    APPROVED_NEON_PROJECT_ID,
    APPROVED_NEON_REGION_CLOUD,
    APPROVED_NEON_ROUTING_LABEL,
    EXPECTED_OWNER_ROLE,
    MIN_COLLECTOR_PASSWORD_LEN,
    NeonSetupValidationError,
    _default_pg_connect,
    _validate_approved_target_ids,
    _validate_neon_direct_host_exact,
    assert_report_contains_no_secrets,
    audit_neon_schema_and_roles,
    generate_collector_password,
    validate_neon_owner_direct_dsn,
)

READER_SETUP_SCHEMA_VERSION = "w6.realml_g4_neon_reader_setup.v2"
TARGET_READER_ROLE = "airguard_api_reader"
APPROVED_NEON_POOLED_HOST = (
    f"{APPROVED_NEON_ENDPOINT_ID}-pooler.{APPROVED_NEON_ROUTING_LABEL}.{APPROVED_NEON_REGION_CLOUD}.neon.tech"
)

# Vercel 隔離 Canary 目標嚴格白名單（絕不允許意外寫入正式前端或正式 Lite 後端）
APPROVED_CANARY_VERCEL_PROJECT_ID = "prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll"
APPROVED_CANARY_VERCEL_PROJECT_NAME = "airguard-w3-ml-canary"
APPROVED_VERCEL_TEAM_ID = "team_CUfQ9qW8KQWHBigVq8RBHbxJ"
FORBIDDEN_PRODUCTION_PROJECT_IDS: frozenset[str] = frozenset(
    {
        "prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn",  # air-guard-ai (Production Frontend)
        "prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95",  # air-guard-ai-pm7m (Production Lite Backend)
    }
)
ALLOWED_VERCEL_PROJECT_IDS: frozenset[str] = frozenset({APPROVED_CANARY_VERCEL_PROJECT_ID})
ALLOWED_VERCEL_TEAM_IDS: frozenset[str] = frozenset({APPROVED_VERCEL_TEAM_ID})
ALLOWED_VERCEL_TARGETS: frozenset[str] = frozenset({"preview", "development", "production"})
DEFAULT_CANARY_VERCEL_TARGETS: tuple[str, ...] = ("preview", "production")
ALLOWED_VERCEL_ENV_NAMES: frozenset[str] = frozenset(
    {
        "AIRGUARD_DATABASE_URL",
        "AIRGUARD_POSTGRES_AUTO_MIGRATE",
    }
)


def validate_vercel_canary_delivery_target(
    *,
    project_id: str,
    team_id: str,
    targets: Sequence[str],
) -> tuple[str, str, tuple[str, ...]]:
    """嚴格白名單驗證 Vercel 交付目標：僅允許隔離 G4 Canary，明文禁止任何正式 Production Project ID。"""
    pid = (project_id or "").strip()
    tid = (team_id or "").strip()
    if pid in FORBIDDEN_PRODUCTION_PROJECT_IDS:
        raise NeonSetupValidationError("production_vercel_project_forbidden")
    if pid not in ALLOWED_VERCEL_PROJECT_IDS:
        raise NeonSetupValidationError("disallowed_vercel_project_id")
    if tid not in ALLOWED_VERCEL_TEAM_IDS:
        raise NeonSetupValidationError("disallowed_vercel_team_id")

    norm_targets: list[str] = []
    for raw_t in targets or ():
        t = str(raw_t or "").strip().lower()
        if not t:
            continue
        if t not in ALLOWED_VERCEL_TARGETS:
            raise NeonSetupValidationError("disallowed_vercel_env_target")
        if t not in norm_targets:
            norm_targets.append(t)
    if not norm_targets:
        raise NeonSetupValidationError("empty_vercel_env_targets")
    return pid, tid, tuple(norm_targets)


def load_vercel_cli_token() -> str:
    """從環境變數 `VERCEL_TOKEN` 或本機 Vercel CLI `auth.json` 載入權杖（嚴禁命令列參數或輸出）。"""
    env_tok = (os.environ.get("VERCEL_TOKEN") or "").strip()
    if env_tok:
        return env_tok

    candidates: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "com.vercel.cli" / "Data" / "auth.json")
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        candidates.append(Path(xdg) / "com.vercel.cli" / "auth.json")
    candidates.append(Path.home() / ".local" / "share" / "com.vercel.cli" / "auth.json")
    candidates.append(Path.home() / "Library" / "Application Support" / "com.vercel.cli" / "auth.json")

    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        tok = str(data.get("token") or "").strip() if isinstance(data, Mapping) else ""
        if tok:
            return tok

    raise NeonSetupValidationError("missing_vercel_auth_token")


def _default_vercel_http(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str],
    body: bytes | None = None,
    timeout_sec: float = 20.0,
) -> tuple[int, dict[str, Any]]:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != "api.vercel.com":
        raise NeonSetupValidationError("vercel_api_host_disallowed")
    req = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read(2 * 1024 * 1024)
            return int(resp.status), json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(512 * 1024)
            err_body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            err_body = {}
        return int(exc.code), err_body if isinstance(err_body, dict) else {}
    except (urllib.error.URLError, TimeoutError, OSError):
        raise NeonSetupValidationError("vercel_api_network_error") from None


def _vercel_headers(vercel_token: str) -> dict[str, str]:
    tok = (vercel_token or "").strip()
    if not tok:
        raise NeonSetupValidationError("missing_vercel_auth_token")
    return {
        "Authorization": f"Bearer {tok}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "AirGuard-G4-Neon-Reader-Setup",
    }


def preflight_vercel_canary_env_access(
    *,
    project_id: str,
    team_id: str,
    targets: Sequence[str],
    vercel_token: str,
    http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """輪替 Neon 密碼前強制預檢 Vercel 登入狀態、隔離 Canary 專案身分與專案環境變數權限。"""
    pid, tid, norm_targets = validate_vercel_canary_delivery_target(
        project_id=project_id,
        team_id=team_id,
        targets=targets,
    )
    caller = http_fn or _default_vercel_http
    hdr = _vercel_headers(vercel_token)

    # 1) 驗證 Vercel 登入 Token 有效（未過期／未撤銷）
    c_u, d_u = caller("GET", "https://api.vercel.com/v2/user", headers=hdr, body=None)
    if c_u in (401, 403):
        raise NeonSetupValidationError("vercel_auth_failed")
    if c_u != 200 or not isinstance(d_u, Mapping) or not isinstance(d_u.get("user"), Mapping):
        raise NeonSetupValidationError("vercel_preflight_failed")

    # 2) 驗證目標專案存在且精確匹配隔離 Canary ID 與名稱（杜絕誤寫 Production）
    c_p, d_p = caller(
        "GET",
        f"https://api.vercel.com/v9/projects/{quote(pid, safe='')}?teamId={quote(tid, safe='')}",
        headers=hdr,
        body=None,
    )
    if c_p == 401:
        raise NeonSetupValidationError("vercel_auth_failed")
    if c_p == 403:
        raise NeonSetupValidationError("vercel_permission_denied")
    if c_p == 404:
        raise NeonSetupValidationError("vercel_canary_project_not_found")
    if c_p != 200 or not isinstance(d_p, Mapping):
        raise NeonSetupValidationError("vercel_preflight_failed")
    if str(d_p.get("id") or "") != pid or str(d_p.get("name") or "") != APPROVED_CANARY_VERCEL_PROJECT_NAME:
        raise NeonSetupValidationError("vercel_project_identity_mismatch")

    # 3) 驗證目標專案環境變數查詢／管理權限；若 Canary 已存在 AIRGUARD_DATABASE_URL，預設 Fail-Closed 保護既有 Secret
    c_e, d_e = caller(
        "GET",
        f"https://api.vercel.com/v10/projects/{quote(pid, safe='')}/env?teamId={quote(tid, safe='')}",
        headers=hdr,
        body=None,
    )
    if c_e == 401:
        raise NeonSetupValidationError("vercel_auth_failed")
    if c_e == 403:
        raise NeonSetupValidationError("vercel_env_permission_denied")
    if c_e != 200 or not isinstance(d_e, Mapping) or not isinstance(d_e.get("envs"), list):
        raise NeonSetupValidationError("vercel_env_preflight_failed")

    existing_db_env_count = 0
    existing_db_env_ids: list[str] = []
    existing_auto_mig_ids: list[str] = []
    for item in d_e.get("envs") or []:
        if not isinstance(item, Mapping):
            continue
        k = str(item.get("key") or "")
        eid = str(item.get("id") or "").strip()
        if k == "AIRGUARD_DATABASE_URL":
            existing_db_env_count += 1
            if eid:
                existing_db_env_ids.append(eid)
        elif k == "AIRGUARD_POSTGRES_AUTO_MIGRATE" and eid:
            existing_auto_mig_ids.append(eid)

    if existing_db_env_count > 0:
        raise NeonSetupValidationError(
            "existing_canary_database_url_requires_controlled_rotation",
            recovery={
                "password_rotated_before_failure": False,
                "existing_database_url_detected_count": existing_db_env_count,
                "preexisting_secret_untouched": True,
                "partial_state_manual_action_required": False,
                "next_action": "do_not_overwrite_existing_secret_use_future_controlled_rotation_or_manual_decommission_first",
            },
        )

    return {
        "vercel_preflight_passed": True,
        "vercel_project_id": pid,
        "vercel_project_name": APPROVED_CANARY_VERCEL_PROJECT_NAME,
        "vercel_team_id": tid,
        "vercel_targets": list(norm_targets),
        "existing_database_url_env_ids": existing_db_env_ids,
        "existing_auto_migrate_env_ids": existing_auto_mig_ids,
    }


def _write_single_vercel_env(
    *,
    project_id: str,
    team_id: str,
    key: str,
    value: str,
    env_type: str,
    targets: Sequence[str],
    vercel_token: str,
    http_fn: Callable[..., tuple[int, dict[str, Any]]],
    allow_upsert: bool,
) -> tuple[int, dict[str, Any], str | None]:
    if key not in ALLOWED_VERCEL_ENV_NAMES:
        raise NeonSetupValidationError("disallowed_vercel_env_name")
    if env_type not in {"sensitive", "plain"}:
        raise NeonSetupValidationError("disallowed_vercel_env_type")
    if key == "AIRGUARD_DATABASE_URL":
        if env_type != "sensitive":
            raise NeonSetupValidationError("database_url_must_be_sensitive")
        if allow_upsert:
            raise NeonSetupValidationError("database_url_upsert_forbidden_use_non_destructive_create")

    hdr = _vercel_headers(vercel_token)
    payload = json.dumps(
        {
            "key": key,
            "value": value,
            "type": env_type,
            "target": list(targets),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    qs = f"upsert=true&teamId={quote(team_id, safe='')}" if allow_upsert else f"teamId={quote(team_id, safe='')}"
    url = f"https://api.vercel.com/v10/projects/{quote(project_id, safe='')}/env?{qs}"
    code, resp = http_fn("POST", url, headers=hdr, body=payload)

    created_id: str | None = None
    created = resp.get("created") if isinstance(resp, Mapping) else None
    if isinstance(created, Mapping) and str(created.get("id") or "").strip():
        created_id = str(created["id"]).strip()
    elif isinstance(resp, Mapping) and str(resp.get("id") or "").strip():
        created_id = str(resp["id"]).strip()
    return code, (resp if isinstance(resp, dict) else {}), created_id


def cleanup_vercel_canary_database_url(
    *,
    project_id: str,
    team_id: str,
    vercel_token: str,
    created_env_ids: Sequence[str] = (),
    preexisting_env_ids: Sequence[str] = (),
    http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> tuple[bool, int]:
    """非破壞性清理：僅刪除本次操作建立且已確認歸屬之 `created_env_ids`，絕不透過 GET 掃描刪除所有同名變數，亦絕不刪除既有 Secret。"""
    caller = http_fn or _default_vercel_http
    hdr = _vercel_headers(vercel_token)
    preexisting_set = {str(i).strip() for i in preexisting_env_ids if str(i).strip()}

    owned_ids: list[str] = []
    refused_preexisting = False
    for raw_id in created_env_ids:
        eid = str(raw_id or "").strip()
        if not eid:
            continue
        if eid in preexisting_set:
            refused_preexisting = True
            continue
        if eid not in owned_ids:
            owned_ids.append(eid)

    if refused_preexisting:
        return False, 0
    if not owned_ids:
        return True, 0

    deleted = 0
    all_ok = True
    for eid in owned_ids:
        try:
            c_del, _ = caller(
                "DELETE",
                f"https://api.vercel.com/v10/projects/{quote(project_id, safe='')}/env/{quote(eid, safe='')}?teamId={quote(team_id, safe='')}",
                headers=hdr,
                body=None,
            )
            if c_del in (200, 204, 404):
                deleted += 1
            else:
                all_ok = False
        except Exception:
            all_ok = False
    return all_ok, deleted


def deliver_reader_env_to_vercel_canary(
    *,
    project_id: str,
    team_id: str,
    targets: Sequence[str],
    reader_pooled_dsn: str,
    vercel_token: str,
    preexisting_database_url_env_ids: Sequence[str] = (),
    http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
    state_tracker: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """安全寫入 `AIRGUARD_POSTGRES_AUTO_MIGRATE=false` 與非覆寫建立 `AIRGUARD_DATABASE_URL`（Sensitive），並嚴格驗證歸屬 ID 與寫後型別。"""
    pid, tid, norm_targets = validate_vercel_canary_delivery_target(
        project_id=project_id,
        team_id=team_id,
        targets=targets,
    )
    ep = classify_postgres_endpoint(reader_pooled_dsn)
    if ep.get("connection_mode") != "neon_pooled_tls" or not ep.get("is_neon_pooler") or not ep.get("tls_required"):
        raise NeonSetupValidationError("neon_pooled_tls_required")

    caller = http_fn or _default_vercel_http
    tracker = state_tracker if state_tracker is not None else {}
    preexisting_set = {str(i).strip() for i in preexisting_database_url_env_ids if str(i).strip()}

    # 1) 先寫入 AIRGUARD_POSTGRES_AUTO_MIGRATE=false（非敏感冪等開關，確保絕不於唯讀角色觸發 DDL）
    c_am, _r_am, auto_mig_id = _write_single_vercel_env(
        project_id=pid,
        team_id=tid,
        key="AIRGUARD_POSTGRES_AUTO_MIGRATE",
        value="false",
        env_type="plain",
        targets=norm_targets,
        vercel_token=vercel_token,
        http_fn=caller,
        allow_upsert=True,
    )
    if c_am == 401:
        raise NeonSetupValidationError("vercel_auth_failed")
    if c_am == 403:
        raise NeonSetupValidationError("vercel_env_write_permission_denied")
    if c_am not in (200, 201):
        raise NeonSetupValidationError("vercel_env_upsert_failed:AIRGUARD_POSTGRES_AUTO_MIGRATE")
    tracker["vercel_auto_migrate_written"] = True
    if auto_mig_id:
        tracker["written_auto_migrate_id"] = auto_mig_id

    # 2) 再以非覆寫（no upsert）建立 Sensitive AIRGUARD_DATABASE_URL（Pooled TLS），精確判別確定拒收與狀態不明（逾時／5xx／無歸屬 ID）
    try:
        c_db, r_db, db_env_id = _write_single_vercel_env(
            project_id=pid,
            team_id=tid,
            key="AIRGUARD_DATABASE_URL",
            value=reader_pooled_dsn,
            env_type="sensitive",
            targets=norm_targets,
            vercel_token=vercel_token,
            http_fn=caller,
            allow_upsert=False,
        )
    except (NeonSetupValidationError, TimeoutError, OSError) as exc:
        if isinstance(exc, NeonSetupValidationError) and exc.code not in {"vercel_api_network_error"}:
            raise
        tracker["vercel_database_url_write_indeterminate"] = True
        tracker["vercel_database_url_ownership_confirmed"] = False
        raise NeonSetupValidationError("vercel_database_url_write_timeout_or_network_error") from None

    if c_db == 401:
        raise NeonSetupValidationError("vercel_auth_failed")
    if c_db == 403:
        raise NeonSetupValidationError("vercel_env_write_permission_denied")
    if c_db in (400, 409, 422):
        err_obj = r_db.get("error") if isinstance(r_db.get("error"), Mapping) else {}
        err_code_api = str(err_obj.get("code") or "").upper()
        if c_db == 409 or "EXIST" in err_code_api:
            raise NeonSetupValidationError("canary_database_url_already_exists_concurrent")
        raise NeonSetupValidationError("vercel_env_create_rejected:AIRGUARD_DATABASE_URL")
    if c_db not in (200, 201):
        # 5xx 或非預期狀態：遠端是否實際建立 Secret 狀態不明，不可盲刪同名變數，須交由脫敏人工復原
        tracker["vercel_database_url_write_indeterminate"] = True
        tracker["vercel_database_url_ownership_confirmed"] = False
        raise NeonSetupValidationError("vercel_database_url_write_indeterminate_http_error")

    if not db_env_id or db_env_id in preexisting_set:
        tracker["vercel_database_url_write_indeterminate"] = True
        tracker["vercel_database_url_ownership_confirmed"] = False
        raise NeonSetupValidationError("vercel_database_url_created_id_unconfirmed")

    tracker["vercel_database_url_written"] = True
    tracker["vercel_database_url_ownership_confirmed"] = True
    tracker.setdefault("created_database_url_env_ids", []).append(db_env_id)

    # 3) 寫後唯讀複查：精確核對本次建立之 db_env_id 存在且型別確為 sensitive，絕不將 GET 回傳之其他 ID 納入清理清單
    hdr = _vercel_headers(vercel_token)
    c_ver, d_ver = caller(
        "GET",
        f"https://api.vercel.com/v10/projects/{quote(pid, safe='')}/env?teamId={quote(tid, safe='')}",
        headers=hdr,
        body=None,
    )
    if c_ver != 200 or not isinstance(d_ver, Mapping) or not isinstance(d_ver.get("envs"), list):
        raise NeonSetupValidationError("vercel_env_post_write_verification_failed")

    found_owned_db_sensitive = False
    found_auto_mig = False
    for item in d_ver.get("envs") or []:
        if not isinstance(item, Mapping):
            continue
        k = str(item.get("key") or "")
        t = str(item.get("type") or "").lower()
        eid = str(item.get("id") or "").strip()
        if k == "AIRGUARD_DATABASE_URL" and eid == db_env_id:
            if t == "sensitive":
                found_owned_db_sensitive = True
        elif k == "AIRGUARD_POSTGRES_AUTO_MIGRATE":
            val = item.get("value")
            if val is None or str(val).strip().lower() == "false":
                found_auto_mig = True

    if not found_owned_db_sensitive:
        raise NeonSetupValidationError("vercel_database_url_not_confirmed_sensitive")
    if not found_auto_mig:
        raise NeonSetupValidationError("vercel_auto_migrate_not_confirmed")

    return {
        "vercel_project_id": pid,
        "vercel_project_name": APPROVED_CANARY_VERCEL_PROJECT_NAME,
        "vercel_team_id": tid,
        "vercel_targets": list(norm_targets),
        "created_database_url_env_ownership_confirmed": True,
        "database_url_delivered_as_sensitive": True,
        "postgres_auto_migrate_set_false": True,
        "post_write_verified": True,
    }


def build_reader_pooled_dsn(
    owner_dsn: str,
    reader_password: str,
    *,
    target_role: str = TARGET_READER_ROLE,
    expected_database: str = APPROVED_NEON_DATABASE,
    expected_endpoint_id: str = APPROVED_NEON_ENDPOINT_ID,
    expected_direct_host: str = APPROVED_NEON_DIRECT_HOST,
) -> str:
    """由已驗證之 Owner Direct TLS DSN 推導 `airguard_api_reader` 專用 Neon Pooled TLS（`-pooler`）連線字串。"""
    if target_role != TARGET_READER_ROLE:
        raise NeonSetupValidationError("only_airguard_api_reader_role_allowed")
    if (
        not isinstance(reader_password, str)
        or len(reader_password) < MIN_COLLECTOR_PASSWORD_LEN
        or any(ch.isspace() or ch in "'\";@:/?#[]%" for ch in reader_password)
    ):
        raise NeonSetupValidationError("invalid_reader_password_format")

    try:
        parsed = urlsplit(owner_dsn.strip())
        host = (parsed.hostname or "").strip().lower()
        port = parsed.port
        q = dict(parse_qsl(parsed.query, keep_blank_values=False))
    except ValueError:
        raise NeonSetupValidationError("invalid_dsn_format") from None

    if str(q.get("sslmode") or "").strip().lower() not in SECURE_SSLMODES:
        raise NeonSetupValidationError("insecure_tls_rejected")
    _validate_neon_direct_host_exact(
        host,
        expected_endpoint_id=expected_endpoint_id,
        expected_direct_host=expected_direct_host,
    )
    if parsed.path.lstrip("/") != expected_database:
        raise NeonSetupValidationError("unexpected_database_name")

    # 嚴格將第一個標籤 `<ep-id>` 轉為 `<ep-id>-pooler`（與 Neon 官方 Pooled Endpoint 一致）
    host_labels = host.split(".")
    pooled_host = ".".join([f"{host_labels[0]}-pooler", *host_labels[1:]])
    if pooled_host != APPROVED_NEON_POOLED_HOST:
        raise NeonSetupValidationError("unexpected_neon_pooled_host")

    port_part = f":{port}" if port else ""
    netloc = f"{TARGET_READER_ROLE}:{reader_password}@{pooled_host}{port_part}"
    q["sslmode"] = "require"
    q.pop("channel_binding", None)
    raw = urlunsplit(("postgresql", netloc, parsed.path, urlencode(q), ""))
    try:
        hardened = validate_and_harden_postgres_dsn(raw, allow_insecure_local=False)
    except HourlyStoreUnavailableError as exc:
        raise NeonSetupValidationError(exc.reason) from None
    ep = classify_postgres_endpoint(hardened)
    if ep.get("connection_mode") != "neon_pooled_tls" or not ep.get("is_neon_pooler") or not ep.get("tls_required"):
        raise NeonSetupValidationError("neon_pooled_tls_required")
    return hardened


def rotate_reader_password_only(
    conn: Any,
    *,
    new_password: str,
    target_role: str = TARGET_READER_ROLE,
) -> None:
    """硬鎖定僅允許修改 `airguard_api_reader` 之登入密碼；絕不修改其他角色、表結構或所有權。"""
    if target_role != TARGET_READER_ROLE:
        raise NeonSetupValidationError("only_airguard_api_reader_role_allowed")
    if (
        not isinstance(new_password, str)
        or len(new_password) < MIN_COLLECTOR_PASSWORD_LEN
        or any(ch.isspace() or ch in "'\";@:/?#[]%" for ch in new_password)
    ):
        raise NeonSetupValidationError("invalid_reader_password_format")

    stmt: Any
    try:
        from psycopg import sql  # type: ignore[import-not-found]

        stmt = sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
            sql.Identifier(TARGET_READER_ROLE),
            sql.Literal(new_password),
        )
    except ImportError:
        stmt = f'ALTER ROLE "{TARGET_READER_ROLE}" WITH LOGIN PASSWORD \'{new_password}\''

    with conn.cursor() as cur:
        cur.execute(stmt)
    conn.commit()


def rollback_reader_password_to_null(
    conn: Any,
    *,
    target_role: str = TARGET_READER_ROLE,
) -> None:
    """於輪替後驗證或 Vercel 交付失敗時安全將 `airguard_api_reader` 密碼復原為 NULL。"""
    if target_role != TARGET_READER_ROLE:
        raise NeonSetupValidationError("only_airguard_api_reader_role_allowed")
    stmt: Any
    try:
        from psycopg import sql  # type: ignore[import-not-found]

        stmt = sql.SQL("ALTER ROLE {} WITH PASSWORD NULL").format(sql.Identifier(TARGET_READER_ROLE))
    except ImportError:
        stmt = f'ALTER ROLE "{TARGET_READER_ROLE}" WITH PASSWORD NULL'
    with conn.cursor() as cur:
        cur.execute(stmt)
    conn.commit()


def _probe_statement_denied(conn: Any, cur: Any, sql_text: str, *, err_code_if_unexpected: str) -> bool:
    """執行受禁 SQL 並驗證遭 PostgreSQL 拒絕（InsufficientPrivilege / PermissionError），絕不留存變更。"""
    try:
        cur.execute(sql_text)
        conn.rollback()
        return False
    except Exception as exc:
        conn.rollback()
        cls_name = type(exc).__name__.lower()
        if "insufficientprivilege" in cls_name or isinstance(exc, PermissionError):
            return True
        raise NeonSetupValidationError(err_code_if_unexpected) from None


def verify_reader_pooled_connection_and_least_privilege(
    reader_pooled_dsn: str,
    *,
    connect_fn: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """以 `airguard_api_reader` Pooled TLS 實測驗證：僅允許 SELECT 觀測與遷移表；寫入／刪除／DDL／讀稽核表全數遭拒。"""
    ep = classify_postgres_endpoint(reader_pooled_dsn)
    if ep.get("connection_mode") != "neon_pooled_tls" or not ep.get("is_neon_pooler") or not ep.get("tls_required"):
        raise NeonSetupValidationError("neon_pooled_tls_required")

    connector = connect_fn or _default_pg_connect
    with connector(reader_pooled_dsn) as rconn:
        with rconn.cursor() as rcur:
            rcur.execute("SELECT current_user AS usr")
            who = dict(rcur.fetchone() or {})
            if who.get("usr") != TARGET_READER_ROLE:
                raise NeonSetupValidationError("unexpected_reader_session_role")

            rcur.execute("SELECT COUNT(1) AS cnt FROM hourly_pm25_observations")
            obs_count = int((rcur.fetchone() or {}).get("cnt") or 0)

            rcur.execute("SELECT COUNT(1) AS cnt FROM hourly_store_schema_migrations")
            mig_count = int((rcur.fetchone() or {}).get("cnt") or 0)

            insert_blocked = _probe_statement_denied(
                rconn,
                rcur,
                "INSERT INTO hourly_pm25_observations (station_id, source_id, observed_at_utc, retrieved_at_utc, available_at_utc, quality_flag, unit, averaging_window, payload_sha256, ingest_version, ingested_at_utc) VALUES ('99','AQX_P_432','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00','missing','μg/m³','hourly','probe','probe','2026-01-01T00:00:00+00:00')",
                err_code_if_unexpected="reader_insert_probe_unexpected_error",
            )
            delete_blocked = _probe_statement_denied(
                rconn,
                rcur,
                "DELETE FROM hourly_pm25_observations WHERE station_id = '__never_exists__'",
                err_code_if_unexpected="reader_delete_probe_unexpected_error",
            )
            ddl_blocked = _probe_statement_denied(
                rconn,
                rcur,
                "CREATE TABLE _airguard_reader_ddl_probe_must_fail (id INT)",
                err_code_if_unexpected="reader_ddl_probe_unexpected_error",
            )
            audit_select_blocked = _probe_statement_denied(
                rconn,
                rcur,
                "SELECT COUNT(1) FROM hourly_ingest_audit",
                err_code_if_unexpected="reader_audit_probe_unexpected_error",
            )

    if not insert_blocked:
        raise NeonSetupValidationError("reader_unexpectedly_allowed_insert")
    if not delete_blocked:
        raise NeonSetupValidationError("reader_unexpectedly_allowed_delete")
    if not ddl_blocked:
        raise NeonSetupValidationError("reader_unexpectedly_allowed_ddl")
    if not audit_select_blocked:
        raise NeonSetupValidationError("reader_unexpectedly_allowed_audit_select")

    return {
        "reader_session_role": TARGET_READER_ROLE,
        "reader_endpoint_mode": ep["connection_mode"],
        "reader_is_neon_pooler": True,
        "reader_tls_required": True,
        "reader_existing_observation_rows": obs_count,
        "reader_existing_migration_rows": mig_count,
        "reader_insert_blocked": True,
        "reader_delete_blocked": True,
        "reader_ddl_blocked": True,
        "reader_audit_select_blocked": True,
    }


def run_neon_reader_setup(
    *,
    owner_dsn_raw: str,
    confirmed_project_id: str,
    expected_project_id: str = APPROVED_NEON_PROJECT_ID,
    expected_branch_id: str = APPROVED_NEON_BRANCH_ID,
    expected_database: str = APPROVED_NEON_DATABASE,
    expected_owner_role: str = EXPECTED_OWNER_ROLE,
    expected_endpoint_id: str = APPROVED_NEON_ENDPOINT_ID,
    expected_direct_host: str = APPROVED_NEON_DIRECT_HOST,
    vercel_project_id: str = APPROVED_CANARY_VERCEL_PROJECT_ID,
    vercel_team_id: str = APPROVED_VERCEL_TEAM_ID,
    vercel_targets: Sequence[str] = DEFAULT_CANARY_VERCEL_TARGETS,
    deliver_to_vercel_canary: bool = True,
    dry_run_audit_only: bool = False,
    rollback_on_failure: bool = True,
    on_verified_reader_dsn: Callable[[str], Mapping[str, Any]] | None = None,
    connect_fn: Callable[[str], Any] | None = None,
    password_generator: Callable[[], str] | None = None,
    vercel_token_fn: Callable[[], str] | None = None,
    vercel_http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """端到端安全編排：Vercel 權限與白名單預檢 → Neon 唯讀稽核 → 僅改 `airguard_api_reader` 密碼 → 驗證 Pooled TLS → 寫入 Vercel Canary Sensitive Env（失敗雙向回滾）。"""
    pid, bid, eid, ehost, db, _repo = _validate_approved_target_ids(
        expected_project_id=expected_project_id,
        expected_branch_id=expected_branch_id,
        expected_endpoint_id=expected_endpoint_id,
        expected_direct_host=expected_direct_host,
        expected_database=expected_database,
        github_repo=APPROVED_GITHUB_REPO,
    )
    if (confirmed_project_id or "").strip() != pid:
        raise NeonSetupValidationError("project_id_confirmation_mismatch")

    owner_dsn, dsn_meta = validate_neon_owner_direct_dsn(
        owner_dsn_raw,
        expected_database=db,
        expected_owner_role=expected_owner_role,
        expected_endpoint_id=eid,
        expected_direct_host=ehost,
    )
    parsed_owner = urlsplit(owner_dsn)
    forbidden_vals: list[str] = [
        owner_dsn_raw.strip(),
        owner_dsn,
        (parsed_owner.password or "").strip(),
        (parsed_owner.hostname or "").strip(),
        APPROVED_NEON_POOLED_HOST,
    ]

    # P0 關鍵守門：在輪替任何 Neon 密碼之前，先驗證 Vercel 目標白名單、登入狀態與專案環境變數權限（Fail-Closed）
    use_vercel_delivery = bool(deliver_to_vercel_canary) and on_verified_reader_dsn is None
    vercel_tok = ""
    vercel_preflight: dict[str, Any] | None = None
    v_pid = ""
    v_tid = ""
    v_targets: tuple[str, ...] = ()
    if not dry_run_audit_only and use_vercel_delivery:
        v_pid, v_tid, v_targets = validate_vercel_canary_delivery_target(
            project_id=vercel_project_id,
            team_id=vercel_team_id,
            targets=vercel_targets,
        )
        vercel_tok = (vercel_token_fn or load_vercel_cli_token)()
        forbidden_vals.append(vercel_tok)
        vercel_preflight = preflight_vercel_canary_env_access(
            project_id=v_pid,
            team_id=v_tid,
            targets=v_targets,
            vercel_token=vercel_tok,
            http_fn=vercel_http_fn,
        )

    connector = connect_fn or _default_pg_connect
    with connector(owner_dsn) as conn:
        audit = audit_neon_schema_and_roles(
            conn,
            expected_project_id=pid,
            expected_branch_id=bid,
            expected_database=db,
            expected_owner_role=expected_owner_role,
        )
        if dry_run_audit_only:
            report = {
                "schema_version": READER_SETUP_SCHEMA_VERSION,
                "ok": True,
                "mode": "dry_run_audit_only",
                "expected_project_id": pid,
                "expected_branch_id": bid,
                "expected_endpoint_id": eid,
                "dsn_validation": dsn_meta,
                "audit": audit,
                "reader_password_rotated": False,
                "other_roles_modified": False,
                "vercel_delivery": None,
                "secrets_or_dsn_printed": False,
            }
            assert_report_contains_no_secrets(json.dumps(report, ensure_ascii=False), forbidden_values=forbidden_vals)
            return report

        reader_pw = (password_generator or generate_collector_password)()
        forbidden_vals.append(reader_pw)
        rotate_reader_password_only(conn, new_password=reader_pw, target_role=TARGET_READER_ROLE)

    delivery_tracker: dict[str, Any] = {
        "vercel_auto_migrate_written": False,
        "vercel_database_url_written": False,
        "vercel_database_url_ownership_confirmed": False,
        "vercel_database_url_write_indeterminate": False,
        "created_database_url_env_ids": [],
    }
    preexisting_db_ids = tuple(
        str(i).strip()
        for i in ((vercel_preflight or {}).get("existing_database_url_env_ids") or [])
        if str(i).strip()
    )
    try:
        reader_dsn = build_reader_pooled_dsn(
            owner_dsn,
            reader_pw,
            target_role=TARGET_READER_ROLE,
            expected_database=db,
            expected_endpoint_id=eid,
            expected_direct_host=ehost,
        )
        forbidden_vals.append(reader_dsn)
        reader_verify = verify_reader_pooled_connection_and_least_privilege(reader_dsn, connect_fn=connector)

        vercel_delivery_res: dict[str, Any] | None = None
        sink_res: dict[str, Any] | None = None
        if on_verified_reader_dsn is not None:
            sink_res = dict(on_verified_reader_dsn(reader_dsn))
        elif use_vercel_delivery:
            vercel_delivery_res = deliver_reader_env_to_vercel_canary(
                project_id=v_pid,
                team_id=v_tid,
                targets=v_targets,
                reader_pooled_dsn=reader_dsn,
                vercel_token=vercel_tok,
                preexisting_database_url_env_ids=preexisting_db_ids,
                http_fn=vercel_http_fn,
                state_tracker=delivery_tracker,
            )
    except Exception as exc:
        err_code = exc.code if isinstance(exc, NeonSetupValidationError) else f"post_rotation_error:{type(exc).__name__}"
        db_rollback_attempted = False
        db_rollback_succeeded = False
        vercel_cleanup_attempted = False
        vercel_cleanup_succeeded = True
        vercel_cleanup_skipped_reason: str | None = None
        vercel_cleaned_count = 0
        write_indeterminate = bool(delivery_tracker.get("vercel_database_url_write_indeterminate"))
        owned_created_ids = [
            str(eid).strip()
            for eid in (delivery_tracker.get("created_database_url_env_ids") or [])
            if str(eid).strip() and str(eid).strip() not in preexisting_db_ids
        ]
        ownership_confirmed = bool(delivery_tracker.get("vercel_database_url_ownership_confirmed")) and bool(owned_created_ids)

        if rollback_on_failure:
            # 1) 非破壞性歸屬清理：僅刪除本次操作建立且已確認歸屬之 Secret ID；狀態不明或歸屬未確認時絕不盲刪同名變數
            if use_vercel_delivery:
                if write_indeterminate:
                    vercel_cleanup_attempted = False
                    vercel_cleanup_succeeded = False
                    vercel_cleanup_skipped_reason = "indeterminate_write_or_unconfirmed_ownership"
                elif ownership_confirmed:
                    vercel_cleanup_attempted = True
                    vercel_cleanup_succeeded, vercel_cleaned_count = cleanup_vercel_canary_database_url(
                        project_id=v_pid,
                        team_id=v_tid,
                        vercel_token=vercel_tok,
                        created_env_ids=owned_created_ids,
                        preexisting_env_ids=preexisting_db_ids,
                        http_fn=vercel_http_fn,
                    )
                else:
                    vercel_cleanup_attempted = False
                    vercel_cleanup_succeeded = True
                    vercel_cleanup_skipped_reason = "no_created_database_url_owned_by_this_run"

            # 2) 將 Neon airguard_api_reader 密碼安全復原為 PASSWORD NULL（避免輪替後的資料庫密碼留存）
            db_rollback_attempted = True
            try:
                with connector(owner_dsn) as rb_conn:
                    rollback_reader_password_to_null(rb_conn, target_role=TARGET_READER_ROLE)
                db_rollback_succeeded = True
            except Exception:
                db_rollback_succeeded = False

        partial_manual_required = (
            write_indeterminate
            or (not db_rollback_succeeded)
            or (vercel_cleanup_attempted and not vercel_cleanup_succeeded)
        )
        if write_indeterminate:
            next_action = "manual_verify_canary_database_url_and_reconcile_required"
            manual_guidance = (
                "Vercel API write outcome was indeterminate or ownership was unconfirmed; "
                "no blind DELETE was issued. Inspect Canary project env AIRGUARD_DATABASE_URL in Vercel Dashboard, "
                "remove only any orphan entry created during this run, and verify Neon role airguard_api_reader has PASSWORD NULL."
            )
        elif partial_manual_required:
            next_action = "manual_reconcile_neon_role_and_canary_env_required"
            manual_guidance = (
                "Automated rollback did not fully complete. Verify Canary project env AIRGUARD_DATABASE_URL "
                "and Neon role airguard_api_reader PASSWORD NULL before retrying."
            )
        else:
            next_action = "verify_vercel_and_neon_then_rerun"
            manual_guidance = None

        recovery = {
            "password_rotated_before_failure": True,
            "vercel_auto_migrate_written": bool(delivery_tracker.get("vercel_auto_migrate_written")),
            "vercel_database_url_written": bool(delivery_tracker.get("vercel_database_url_written")),
            "vercel_database_url_ownership_confirmed": ownership_confirmed,
            "vercel_write_state_indeterminate": write_indeterminate,
            "vercel_cleanup_attempted": vercel_cleanup_attempted,
            "vercel_cleanup_succeeded": vercel_cleanup_succeeded,
            "vercel_cleanup_skipped_reason": vercel_cleanup_skipped_reason,
            "vercel_database_url_env_deleted_count": vercel_cleaned_count,
            "preexisting_secrets_untouched": True,
            "rollback_attempted": db_rollback_attempted,
            "rollback_succeeded": db_rollback_succeeded,
            "db_rollback_attempted": db_rollback_attempted,
            "db_rollback_succeeded": db_rollback_succeeded,
            "partial_state_manual_action_required": partial_manual_required,
            "next_action": next_action,
            "manual_recovery_guidance": manual_guidance,
        }
        raise NeonSetupValidationError(err_code, recovery=recovery) from None

    report = {
        "schema_version": READER_SETUP_SCHEMA_VERSION,
        "ok": True,
        "mode": "rotate_reader_pooled_tls_and_deliver_canary_env" if use_vercel_delivery else "rotate_reader_pooled_tls",
        "expected_project_id": pid,
        "expected_branch_id": bid,
        "expected_endpoint_id": eid,
        "dsn_validation": dsn_meta,
        "audit": audit,
        "reader_password_rotated": True,
        "reader_password_length": len(reader_pw),
        "target_role_modified": TARGET_READER_ROLE,
        "other_roles_modified": False,
        "reader_verification": reader_verify,
        "vercel_delivery": vercel_delivery_res,
        "target_sink": sink_res,
        "secrets_or_dsn_printed": False,
    }
    assert_report_contains_no_secrets(json.dumps(report, ensure_ascii=False), forbidden_values=forbidden_vals)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "AirGuard W6-RealML-G4｜安全檢查 Neon 資料表／三角色，預檢 Vercel Canary 權限後，"
            "僅輪替 airguard_api_reader 密碼、驗證 Pooled TLS 唯讀最小權限並安全寫入隔離 Canary Sensitive Env"
        )
    )
    parser.add_argument("--expected-project-id", default=APPROVED_NEON_PROJECT_ID)
    parser.add_argument("--expected-branch-id", default=APPROVED_NEON_BRANCH_ID)
    parser.add_argument("--expected-endpoint-id", default=APPROVED_NEON_ENDPOINT_ID)
    parser.add_argument("--expected-direct-host", default=APPROVED_NEON_DIRECT_HOST)
    parser.add_argument("--expected-database", default=APPROVED_NEON_DATABASE)
    parser.add_argument(
        "--vercel-project-id",
        default=APPROVED_CANARY_VERCEL_PROJECT_ID,
        help="目標隔離 Canary Vercel Project ID（嚴格白名單，禁止正式 Production ID）",
    )
    parser.add_argument(
        "--vercel-team-id",
        default=APPROVED_VERCEL_TEAM_ID,
        help="目標 Vercel Team ID（嚴格白名單）",
    )
    parser.add_argument(
        "--vercel-targets",
        default=",".join(DEFAULT_CANARY_VERCEL_TARGETS),
        help="逗號分隔 Vercel 環境目標（僅允許 preview,development,production；限隔離 Canary 專案）",
    )
    parser.add_argument("--dry-run-audit-only", action="store_true")
    parser.add_argument("--no-rollback-on-failure", action="store_true")
    args = parser.parse_args(argv)

    targets = tuple(t.strip() for t in str(args.vercel_targets or "").split(",") if t.strip())

    print("AirGuard AI W6-RealML-G4｜Neon API Reader Pooled TLS + Vercel Canary Sensitive Env 安全設定工具（零密碼輸出）")
    print(
        f"Approved Targets: Neon={args.expected_project_id}/{args.expected_branch_id}/{args.expected_database} "
        f"| Vercel Canary={args.vercel_project_id} ({APPROVED_CANARY_VERCEL_PROJECT_NAME}) / Team={args.vercel_team_id}\n"
    )
    try:
        confirmed_pid = input(f"Confirm target Neon Project ID ({args.expected_project_id}): ").strip()
        owner_dsn_raw = getpass.getpass("Paste Neon neondb_owner Direct TLS DSN (masked, sslmode=require): ").strip()
        report = run_neon_reader_setup(
            owner_dsn_raw=owner_dsn_raw,
            confirmed_project_id=confirmed_pid,
            expected_project_id=args.expected_project_id,
            expected_branch_id=args.expected_branch_id,
            expected_database=args.expected_database,
            expected_endpoint_id=args.expected_endpoint_id,
            expected_direct_host=args.expected_direct_host,
            vercel_project_id=args.vercel_project_id,
            vercel_team_id=args.vercel_team_id,
            vercel_targets=targets,
            deliver_to_vercel_canary=True,
            dry_run_audit_only=bool(args.dry_run_audit_only),
            rollback_on_failure=not bool(args.no_rollback_on_failure),
        )
    except NeonSetupValidationError as exc:
        err_payload: dict[str, Any] = {"ok": False, "error": exc.code, "secrets_or_dsn_printed": False}
        if exc.recovery is not None:
            err_payload["recovery"] = exc.recovery
        err_text = json.dumps(err_payload, ensure_ascii=False, indent=2)
        try:
            assert_report_contains_no_secrets(err_text)
        except NeonSetupValidationError:
            err_text = json.dumps({"ok": False, "error": "redacted_error", "secrets_or_dsn_printed": False})
        print(err_text, file=sys.stderr)
        return 1
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "error": f"unexpected_error:{type(exc).__name__}", "secrets_or_dsn_printed": False},
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
