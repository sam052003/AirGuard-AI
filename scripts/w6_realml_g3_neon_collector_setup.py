#!/usr/bin/env python3
"""W6-RealML-G3 Phase 2｜公開可審查之 Neon Collector 最小權限安全設定工具。

嚴格安全與隔離契約：
1. 不含任何真實密碼、DSN、API Key、Token 或實際主機憑證，且不提供 `--dsn`/`--password`/`--token` 命令列參數。
2. 僅使用官方維護之 **PyNaCl / libsodium `nacl.public.SealedBox`** 加密 GitHub Actions Secret（嚴禁自製密碼學後備實作）：
   - 執行任何資料庫密碼變更前，先驗證 PyNaCl 可用與目標倉庫 `sam052003/AirGuard-AI` 之 GitHub 公鑰（精確 32 bytes）合法；
     若缺少安全加密套件或公鑰不合法，立即 Fail-Closed（`missing_secure_crypto_dependency`／`github_public_key_invalid`），
     絕不先修改 `airguard_collector` 密碼。
3. 強制 Neon 身分與端點鎖定（全部必填，不可省略）：
   - 僅接受透過遮罩輸入（`getpass.getpass`）提供之 Neon Direct TLS `neondb_owner` 連線字串。
   - 強制鎖定核准專案 ID（`frosty-brook-48819243`）、核准分支 ID（`br-wispy-mud-blqmvv4e`）、核准 Compute Endpoint ID
     （`ep-icy-credit-blhqoaeb`）、核准 Direct Host（`ep-icy-credit-blhqoaeb.c-17.us-east-1.aws.neon.tech`，含官方 `c-17`
     路由標籤與 `us-east-1.aws` 區域／雲端）與資料庫 `neondb`；拒絕無 TLS、不安全 `sslmode`、`-pooler`、非 Neon 主機、
     別名主機、其他路由標籤／區域／雲端、缺漏或空字串 `neon.project_id`／`neon.branch_id` GUC。
   - 唯讀驗證三張資料表存在且均由 `neondb_owner` 擁有、Migration `0001_w6c2_hourly_store_v1` 已套用、三角色存在且符合
     最小權限契約；**絕不重建資料表或更改所有權**。
4. 角色密碼輪替硬鎖定於 `airguard_collector`（`secrets.token_urlsafe(32)`，256-bit 熵、43 字元 URL-safe）：
   - 嚴格拒絕修改 `airguard_migrator`、`airguard_api_reader`、`neondb_owner` 或任何其他角色。
   - 若密碼輪替後發生 Collector 驗證失敗或 GitHub Secret 上傳失敗，自動嘗試將 `airguard_collector` 密碼安全回滾為 `NULL`
     （防止孤兒未知密碼留存）並回傳結構化脫敏恢復資訊，絕不誤報完成。
5. GitHub Secret 目的地硬鎖定為 `sam052003/AirGuard-AI` 之 `AIRGUARD_COLLECTOR_DATABASE_URL`，
   所有標準輸出與錯誤輸出均經防洩漏二次掃描與固定安全錯誤碼收斂。
"""
from __future__ import annotations

import argparse
import base64
import binascii
import getpass
import json
import re
import secrets
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from airguard.hourly_store import HourlyStoreUnavailableError  # noqa: E402
from airguard.postgres_store import (  # noqa: E402
    POSTGRES_MIGRATION_VERSION,
    SECURE_SSLMODES,
    classify_postgres_endpoint,
    validate_and_harden_postgres_dsn,
)

SETUP_TOOL_SCHEMA_VERSION = "w6.realml_g3_neon_collector_setup.v2"
APPROVED_GITHUB_REPO = "sam052003/AirGuard-AI"
TARGET_GITHUB_SECRET_NAME = "AIRGUARD_COLLECTOR_DATABASE_URL"
TARGET_COLLECTOR_ROLE = "airguard_collector"
EXPECTED_OWNER_ROLE = "neondb_owner"
APPROVED_NEON_PROJECT_ID = "frosty-brook-48819243"
APPROVED_NEON_BRANCH_ID = "br-wispy-mud-blqmvv4e"
APPROVED_NEON_ENDPOINT_ID = "ep-icy-credit-blhqoaeb"
APPROVED_NEON_ROUTING_LABEL = "c-17"
APPROVED_NEON_REGION_CLOUD = "us-east-1.aws"
APPROVED_NEON_DIRECT_HOST = (
    f"{APPROVED_NEON_ENDPOINT_ID}.{APPROVED_NEON_ROUTING_LABEL}.{APPROVED_NEON_REGION_CLOUD}.neon.tech"
)
APPROVED_NEON_DATABASE = "neondb"
EXPECTED_TABLES: tuple[str, ...] = (
    "hourly_pm25_observations",
    "hourly_ingest_audit",
    "hourly_store_schema_migrations",
)
EXPECTED_ROLES: tuple[str, ...] = (
    "airguard_migrator",
    "airguard_collector",
    "airguard_api_reader",
)
MIN_COLLECTOR_PASSWORD_LEN = 32

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_SAFE_ENDPOINT_ID_RE = re.compile(r"^ep-[a-z0-9-]{4,80}$")
# Neon 官方 Direct Host 結構（支援 optional c-<n> 路由標籤），但正式核准仍額外強制精確比對 APPROVED_NEON_DIRECT_HOST
_NEON_DIRECT_HOST_RE = re.compile(
    r"^(ep-[a-z0-9-]{4,80})(?:\.(c-[0-9]{1,6}))?\.([a-z0-9-]+)\.([a-z0-9-]+)\.neon\.tech$"
)
_FORBIDDEN_OUTPUT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"postgres(?:ql)?://", re.IGNORECASE),
    re.compile(r"\bnpg_[A-Za-z0-9_-]{6,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{10,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}"),
    re.compile(r"\.neon\.tech\b", re.IGNORECASE),
)


class NeonSetupValidationError(ValueError):
    """安全檢查失敗例外；僅攜帶固定安全錯誤碼與選填脫敏恢復狀態，絕不含密碼、DSN、主機或 Token。"""

    def __init__(self, code: str, *, recovery: Mapping[str, Any] | None = None) -> None:
        self.code = str(code or "neon_setup_validation_failed")
        self.recovery = dict(recovery) if recovery is not None else None
        super().__init__(self.code)


def require_pynacl_sealed_box() -> tuple[Any, Any]:
    """強制載入官方 PyNaCl / libsodium `PublicKey` 與 `SealedBox`；缺套件一律 Fail-Closed，絕不退回自製密碼學。"""
    try:
        from nacl.public import PublicKey, SealedBox  # type: ignore[import-not-found]
    except ImportError as exc:
        raise NeonSetupValidationError("missing_secure_crypto_dependency") from exc
    if PublicKey is None or SealedBox is None:
        raise NeonSetupValidationError("missing_secure_crypto_dependency")
    return PublicKey, SealedBox


def decode_and_validate_github_public_key(public_key_b64: str) -> bytes:
    """嚴格驗證 GitHub Actions Repository Secret 公鑰為合法 Base64 且精確為 32 bytes Curve25519 公鑰。"""
    if not isinstance(public_key_b64, str) or not public_key_b64.strip():
        raise NeonSetupValidationError("github_public_key_invalid")
    try:
        pk_bytes = base64.b64decode(public_key_b64.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise NeonSetupValidationError("github_public_key_invalid") from None
    if len(pk_bytes) != 32:
        raise NeonSetupValidationError("github_public_key_invalid")
    return pk_bytes


def encrypt_secret_with_pynacl(secret_value: str, public_key_b64: str) -> str:
    """僅透過 PyNaCl / libsodium `SealedBox` 加密 Secret 並回傳 Base64 密文。"""
    if not isinstance(secret_value, str) or not secret_value.strip():
        raise NeonSetupValidationError("empty_secret_value")
    pk_bytes = decode_and_validate_github_public_key(public_key_b64)
    public_key_cls, sealed_box_cls = require_pynacl_sealed_box()
    try:
        sealed = sealed_box_cls(public_key_cls(pk_bytes)).encrypt(secret_value.encode("utf-8"))
    except Exception:
        raise NeonSetupValidationError("secret_encryption_failed") from None
    if not isinstance(sealed, (bytes, bytearray)) or len(sealed) < 48:
        raise NeonSetupValidationError("secret_encryption_failed")
    return base64.b64encode(bytes(sealed)).decode("ascii")


def generate_collector_password(num_bytes: int = 32) -> str:
    """使用 CSPRNG 產生 URL-safe 高熵隨機密碼（預設 32 bytes -> 43 字元、256-bit 熵）。"""
    if isinstance(num_bytes, bool) or not isinstance(num_bytes, int) or num_bytes < 24:
        raise NeonSetupValidationError("password_entropy_too_low")
    pw = secrets.token_urlsafe(num_bytes)
    if len(pw) < MIN_COLLECTOR_PASSWORD_LEN:
        raise NeonSetupValidationError("password_length_too_short")
    return pw


def _validate_approved_target_ids(
    *,
    expected_project_id: str,
    expected_branch_id: str,
    expected_endpoint_id: str,
    expected_direct_host: str,
    expected_database: str,
    github_repo: str,
) -> tuple[str, str, str, str, str, str]:
    pid = (expected_project_id or "").strip()
    bid = (expected_branch_id or "").strip()
    eid = (expected_endpoint_id or "").strip().lower()
    ehost = (expected_direct_host or "").strip().lower()
    db = (expected_database or "").strip()
    repo = (github_repo or "").strip()

    if not pid or not _SAFE_ID_RE.fullmatch(pid):
        raise NeonSetupValidationError("invalid_expected_project_id")
    if pid != APPROVED_NEON_PROJECT_ID:
        raise NeonSetupValidationError("unapproved_neon_project_id")

    if not bid or not _SAFE_ID_RE.fullmatch(bid):
        raise NeonSetupValidationError("invalid_expected_branch_id")
    if bid != APPROVED_NEON_BRANCH_ID:
        raise NeonSetupValidationError("unapproved_neon_branch_id")

    if not eid or not _SAFE_ENDPOINT_ID_RE.fullmatch(eid) or "-pooler" in eid:
        raise NeonSetupValidationError("expected_endpoint_id_required")
    if eid != APPROVED_NEON_ENDPOINT_ID:
        raise NeonSetupValidationError("unapproved_neon_endpoint_id")

    if not ehost or "-pooler." in ehost or "-pooler" in ehost.split(".")[0]:
        raise NeonSetupValidationError("expected_direct_host_required")
    m_ehost = _NEON_DIRECT_HOST_RE.fullmatch(ehost)
    if m_ehost is None:
        raise NeonSetupValidationError("expected_direct_host_required")
    if m_ehost.group(1) != eid:
        raise NeonSetupValidationError("expected_direct_host_endpoint_mismatch")
    if ehost != APPROVED_NEON_DIRECT_HOST:
        raise NeonSetupValidationError("unapproved_neon_direct_host")

    if db != APPROVED_NEON_DATABASE:
        raise NeonSetupValidationError("unexpected_database_name")

    if repo != APPROVED_GITHUB_REPO:
        raise NeonSetupValidationError("disallowed_github_repo")

    return pid, bid, eid, ehost, db, repo


def _validate_neon_direct_host_exact(
    host: str,
    *,
    expected_endpoint_id: str,
    expected_direct_host: str,
) -> dict[str, Any]:
    """精確比對 Neon Direct Host（含 c-<n> 路由標籤與 region/cloud），拒絕 Pooler、別名、錯端點、錯路由標籤或錯區域／雲端。"""
    exp_ep = (expected_endpoint_id or "").strip().lower()
    if not exp_ep or not _SAFE_ENDPOINT_ID_RE.fullmatch(exp_ep) or "-pooler" in exp_ep:
        raise NeonSetupValidationError("expected_endpoint_id_required")

    exp_host = (expected_direct_host or "").strip().lower()
    if not exp_host or "-pooler." in exp_host or "-pooler" in exp_host.split(".")[0]:
        raise NeonSetupValidationError("expected_direct_host_required")
    m_exp = _NEON_DIRECT_HOST_RE.fullmatch(exp_host)
    if m_exp is None:
        raise NeonSetupValidationError("expected_direct_host_required")
    if m_exp.group(1) != exp_ep:
        raise NeonSetupValidationError("expected_direct_host_endpoint_mismatch")

    actual_host = (host or "").strip().lower()
    if not actual_host or not actual_host.endswith(".neon.tech"):
        raise NeonSetupValidationError("non_neon_host_rejected")
    if "-pooler." in actual_host or "-pooler" in actual_host.split(".")[0]:
        raise NeonSetupValidationError("neon_pooler_disallowed_require_direct_tls")

    m_host = _NEON_DIRECT_HOST_RE.fullmatch(actual_host)
    if m_host is None:
        raise NeonSetupValidationError("unexpected_neon_direct_host")
    if m_host.group(1) != exp_ep:
        raise NeonSetupValidationError("unexpected_neon_endpoint_id")
    if actual_host != exp_host:
        raise NeonSetupValidationError("unexpected_neon_direct_host")

    return {
        "endpoint_id_verified": exp_ep,
        "routing_label_verified": m_host.group(2),
        "region_cloud_verified": f"{m_host.group(3)}.{m_host.group(4)}",
        "direct_host_exact_match": True,
    }


def validate_neon_owner_direct_dsn(
    raw_dsn: str,
    *,
    expected_database: str = APPROVED_NEON_DATABASE,
    expected_owner_role: str = EXPECTED_OWNER_ROLE,
    expected_endpoint_id: str = APPROVED_NEON_ENDPOINT_ID,
    expected_direct_host: str = APPROVED_NEON_DIRECT_HOST,
) -> tuple[str, dict[str, Any]]:
    """嚴格驗證 Neon Owner Direct TLS 連線字串：強制精確鎖定核准 Direct Host（含 c-17）、Compute Endpoint ID、TLS、非 Pooler、資料庫與擁有者角色。"""
    exp_ep = (expected_endpoint_id or "").strip().lower()
    if not exp_ep or not _SAFE_ENDPOINT_ID_RE.fullmatch(exp_ep) or "-pooler" in exp_ep:
        raise NeonSetupValidationError("expected_endpoint_id_required")
    exp_host = (expected_direct_host or "").strip().lower()
    if not exp_host or "-pooler." in exp_host or "-pooler" in exp_host.split(".")[0]:
        raise NeonSetupValidationError("expected_direct_host_required")
    m_exp = _NEON_DIRECT_HOST_RE.fullmatch(exp_host)
    if m_exp is None:
        raise NeonSetupValidationError("expected_direct_host_required")
    if m_exp.group(1) != exp_ep:
        raise NeonSetupValidationError("expected_direct_host_endpoint_mismatch")

    if not isinstance(raw_dsn, str) or not raw_dsn.strip():
        raise NeonSetupValidationError("empty_dsn")
    cleaned = raw_dsn.strip()
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise NeonSetupValidationError("invalid_dsn_control_chars")
    try:
        parsed = urlsplit(cleaned)
        host = (parsed.hostname or "").strip().lower()
        _ = parsed.port
        query_pairs = dict(parse_qsl(parsed.query, keep_blank_values=False))
    except ValueError:
        raise NeonSetupValidationError("invalid_dsn_format") from None

    # 強制原始 DSN 即明確包含安全 sslmode（拒絕省略 sslmode 與 disable/allow/prefer）
    raw_sslmode = str(query_pairs.get("sslmode") or "").strip().lower()
    if raw_sslmode not in SECURE_SSLMODES:
        raise NeonSetupValidationError("insecure_tls_rejected")

    try:
        hardened = validate_and_harden_postgres_dsn(cleaned, allow_insecure_local=False)
    except HourlyStoreUnavailableError as exc:
        raise NeonSetupValidationError(exc.reason) from None

    ep = classify_postgres_endpoint(hardened)
    if not ep.get("valid") or ep.get("is_local") or not ep.get("is_neon_host") or not host.endswith(".neon.tech"):
        raise NeonSetupValidationError("non_neon_host_rejected")
    if ep.get("is_neon_pooler"):
        raise NeonSetupValidationError("neon_pooler_disallowed_require_direct_tls")
    if ep.get("connection_mode") != "neon_direct_tls" or not ep.get("tls_required"):
        raise NeonSetupValidationError("neon_direct_tls_required")

    host_meta = _validate_neon_direct_host_exact(
        host,
        expected_endpoint_id=exp_ep,
        expected_direct_host=exp_host,
    )

    db_name = parsed.path.lstrip("/")
    if db_name != expected_database:
        raise NeonSetupValidationError("unexpected_database_name")

    user_name = (parsed.username or "").strip()
    if user_name != expected_owner_role:
        raise NeonSetupValidationError("unexpected_owner_role")

    if not (parsed.password or "").strip():
        raise NeonSetupValidationError("missing_owner_password")

    return hardened, {
        "connection_mode": ep["connection_mode"],
        "tls_required": True,
        "is_neon_host": True,
        "is_neon_pooler": False,
        **host_meta,
        "database": db_name,
        "owner_role": user_name,
    }


def build_collector_direct_dsn(
    owner_dsn: str,
    collector_password: str,
    *,
    target_role: str = TARGET_COLLECTOR_ROLE,
    expected_database: str = APPROVED_NEON_DATABASE,
    expected_endpoint_id: str = APPROVED_NEON_ENDPOINT_ID,
    expected_direct_host: str = APPROVED_NEON_DIRECT_HOST,
) -> str:
    """由已驗證的 Direct TLS Owner DSN 建立 `airguard_collector` Direct TLS DSN（精確鎖定核准 Direct Host，拒絕他角、Pooler、無 TLS 與錯端點）。"""
    if target_role != TARGET_COLLECTOR_ROLE:
        raise NeonSetupValidationError("only_airguard_collector_role_allowed")
    if (
        not isinstance(collector_password, str)
        or len(collector_password) < MIN_COLLECTOR_PASSWORD_LEN
        or any(ch.isspace() or ch in "'\";@:/?#[]%" for ch in collector_password)
    ):
        raise NeonSetupValidationError("invalid_collector_password_format")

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

    port_part = f":{port}" if port else ""
    netloc = f"{TARGET_COLLECTOR_ROLE}:{collector_password}@{host}{port_part}"
    q["sslmode"] = "require"
    q.pop("channel_binding", None)
    raw = urlunsplit(("postgresql", netloc, parsed.path, urlencode(q), ""))
    try:
        hardened = validate_and_harden_postgres_dsn(raw, allow_insecure_local=False)
    except HourlyStoreUnavailableError as exc:
        raise NeonSetupValidationError(exc.reason) from None
    ep = classify_postgres_endpoint(hardened)
    if ep.get("connection_mode") != "neon_direct_tls":
        raise NeonSetupValidationError("neon_direct_tls_required")
    return hardened


def audit_neon_schema_and_roles(
    conn: Any,
    *,
    expected_project_id: str = APPROVED_NEON_PROJECT_ID,
    expected_branch_id: str = APPROVED_NEON_BRANCH_ID,
    expected_database: str = APPROVED_NEON_DATABASE,
    expected_owner_role: str = EXPECTED_OWNER_ROLE,
) -> dict[str, Any]:
    """嚴格唯讀稽核：強制要求伺服器回報非空且精確相符之 `neon.project_id` 與 `neon.branch_id`，並檢核三表所有權、Migration 與三角色權限。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT current_database() AS db,
                   current_user AS usr,
                   current_setting('neon.project_id', true) AS neon_project_id,
                   current_setting('neon.branch_id', true) AS neon_branch_id
            """
        )
        ident = dict(cur.fetchone() or {})
        if ident.get("db") != expected_database:
            raise NeonSetupValidationError("unexpected_database_name")
        if ident.get("usr") != expected_owner_role:
            raise NeonSetupValidationError("unexpected_owner_role")

        # P1 BLOCKER 2：neon.project_id 與 neon.branch_id 不可缺失或為空，必須精確符合核准值
        raw_srv_project = ident.get("neon_project_id")
        srv_project = str(raw_srv_project).strip() if raw_srv_project is not None else ""
        if not srv_project:
            raise NeonSetupValidationError("missing_neon_project_id_guc")
        if srv_project != expected_project_id:
            raise NeonSetupValidationError("neon_project_mismatch")

        raw_srv_branch = ident.get("neon_branch_id")
        srv_branch = str(raw_srv_branch).strip() if raw_srv_branch is not None else ""
        if not srv_branch:
            raise NeonSetupValidationError("missing_neon_branch_id_guc")
        if srv_branch != expected_branch_id:
            raise NeonSetupValidationError("neon_branch_mismatch")

        cur.execute(
            """
            SELECT tablename, tableowner
            FROM pg_tables
            WHERE schemaname = 'public' AND tablename = ANY(%s)
            ORDER BY tablename
            """,
            (list(EXPECTED_TABLES),),
        )
        tables = {str(r["tablename"]): str(r["tableowner"]) for r in (cur.fetchall() or [])}
        if set(tables.keys()) != set(EXPECTED_TABLES):
            raise NeonSetupValidationError("missing_expected_tables")
        if any(owner != expected_owner_role for owner in tables.values()):
            raise NeonSetupValidationError("unexpected_table_owner")

        cur.execute("SELECT version, applied_at_utc FROM hourly_store_schema_migrations ORDER BY version")
        migrations = [
            {"version": str(r["version"]), "applied_at_utc": str(r["applied_at_utc"])}
            for r in (cur.fetchall() or [])
        ]
        if not any(m["version"] == POSTGRES_MIGRATION_VERSION for m in migrations):
            raise NeonSetupValidationError("missing_expected_migration")

        cur.execute(
            "SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname = ANY(%s) ORDER BY rolname",
            (list(EXPECTED_ROLES),),
        )
        roles_found = {str(r["rolname"]): {"can_login": bool(r["rolcanlogin"])} for r in (cur.fetchall() or [])}
        if set(roles_found.keys()) != set(EXPECTED_ROLES):
            raise NeonSetupValidationError("missing_expected_roles")

        priv_matrix: dict[str, dict[str, bool]] = {}
        for role_name in EXPECTED_ROLES:
            cur.execute(
                """
                SELECT
                    has_schema_privilege(%s, 'public', 'USAGE') AS schema_usage,
                    has_schema_privilege(%s, 'public', 'CREATE') AS schema_create,
                    has_table_privilege(%s, 'hourly_pm25_observations', 'SELECT') AS obs_select,
                    has_table_privilege(%s, 'hourly_pm25_observations', 'INSERT') AS obs_insert,
                    has_table_privilege(%s, 'hourly_pm25_observations', 'DELETE') AS obs_delete,
                    has_table_privilege(%s, 'hourly_ingest_audit', 'SELECT') AS audit_select,
                    has_table_privilege(%s, 'hourly_ingest_audit', 'INSERT') AS audit_insert,
                    has_table_privilege(%s, 'hourly_ingest_audit', 'DELETE') AS audit_delete,
                    has_table_privilege(%s, 'hourly_store_schema_migrations', 'SELECT') AS mig_select
                """,
                (role_name,) * 9,
            )
            row = cur.fetchone() or {}
            priv_matrix[role_name] = {str(k): bool(v) for k, v in dict(row).items()}

    coll_p = priv_matrix["airguard_collector"]
    if not (
        coll_p.get("schema_usage")
        and not coll_p.get("schema_create")
        and coll_p.get("obs_select")
        and coll_p.get("obs_insert")
        and coll_p.get("obs_delete")
        and coll_p.get("audit_select")
        and coll_p.get("audit_insert")
        and coll_p.get("audit_delete")
        and coll_p.get("mig_select")
    ):
        raise NeonSetupValidationError("collector_privilege_contract_violation")

    ro_p = priv_matrix["airguard_api_reader"]
    if not (
        ro_p.get("schema_usage")
        and not ro_p.get("schema_create")
        and ro_p.get("obs_select")
        and not ro_p.get("obs_insert")
        and not ro_p.get("obs_delete")
        and not ro_p.get("audit_select")
        and not ro_p.get("audit_insert")
        and not ro_p.get("audit_delete")
        and ro_p.get("mig_select")
    ):
        raise NeonSetupValidationError("reader_privilege_contract_violation")

    return {
        "database": expected_database,
        "owner_role": expected_owner_role,
        "server_neon_project_id": srv_project,
        "server_neon_branch_id": srv_branch,
        "tables_and_owners": tables,
        "migrations": migrations,
        "roles_audited": roles_found,
        "privilege_matrix": priv_matrix,
        "schema_or_ownership_modified": False,
    }


def rotate_collector_password_only(
    conn: Any,
    *,
    new_password: str,
    target_role: str = TARGET_COLLECTOR_ROLE,
) -> None:
    """硬鎖定僅允許修改 `airguard_collector` 之登入密碼；絕不修改其他角色、表結構或所有權。"""
    if target_role != TARGET_COLLECTOR_ROLE:
        raise NeonSetupValidationError("only_airguard_collector_role_allowed")
    if (
        not isinstance(new_password, str)
        or len(new_password) < MIN_COLLECTOR_PASSWORD_LEN
        or any(ch.isspace() or ch in "'\";@:/?#[]%" for ch in new_password)
    ):
        raise NeonSetupValidationError("invalid_collector_password_format")

    stmt: Any
    try:
        from psycopg import sql  # type: ignore[import-not-found]

        stmt = sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
            sql.Identifier(TARGET_COLLECTOR_ROLE),
            sql.Literal(new_password),
        )
    except ImportError:
        stmt = f'ALTER ROLE "{TARGET_COLLECTOR_ROLE}" WITH LOGIN PASSWORD \'{new_password}\''

    with conn.cursor() as cur:
        cur.execute(stmt)
    conn.commit()


def rollback_collector_password_to_null(
    conn: Any,
    *,
    target_role: str = TARGET_COLLECTOR_ROLE,
) -> None:
    """於輪替後驗證／GitHub Secret 上傳失敗時，安全將 `airguard_collector` 密碼復原為 NULL，避免孤兒未知憑證留存。"""
    if target_role != TARGET_COLLECTOR_ROLE:
        raise NeonSetupValidationError("only_airguard_collector_role_allowed")
    stmt: Any
    try:
        from psycopg import sql  # type: ignore[import-not-found]

        stmt = sql.SQL("ALTER ROLE {} WITH PASSWORD NULL").format(sql.Identifier(TARGET_COLLECTOR_ROLE))
    except ImportError:
        stmt = f'ALTER ROLE "{TARGET_COLLECTOR_ROLE}" WITH PASSWORD NULL'
    with conn.cursor() as cur:
        cur.execute(stmt)
    conn.commit()


def _default_pg_connect(dsn: str) -> Any:
    try:
        import psycopg  # type: ignore[import-not-found]
        from psycopg.rows import dict_row  # type: ignore[import-not-found]
    except ImportError as exc:
        raise NeonSetupValidationError("psycopg_driver_missing") from exc
    return psycopg.connect(dsn, row_factory=dict_row, connect_timeout=10)


def verify_collector_connection_and_ddl_blocked(
    collector_dsn: str,
    *,
    connect_fn: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """以 `airguard_collector` Direct TLS 連線驗證可查詢且 DDL 遭 PostgreSQL 拒絕。"""
    ep = classify_postgres_endpoint(collector_dsn)
    if ep.get("connection_mode") != "neon_direct_tls" or not ep.get("tls_required"):
        raise NeonSetupValidationError("neon_direct_tls_required")

    connector = connect_fn or _default_pg_connect
    ddl_blocked = False
    obs_count = 0
    with connector(collector_dsn) as cconn:
        with cconn.cursor() as ccur:
            ccur.execute("SELECT current_user AS usr")
            who = dict(ccur.fetchone() or {})
            if who.get("usr") != TARGET_COLLECTOR_ROLE:
                raise NeonSetupValidationError("unexpected_collector_session_role")

            ccur.execute("SELECT COUNT(1) AS cnt FROM hourly_pm25_observations")
            obs_count = int((ccur.fetchone() or {}).get("cnt") or 0)

            try:
                ccur.execute("CREATE TABLE _airguard_ddl_probe_must_fail (id INT)")
                cconn.rollback()
            except Exception as exc:
                cconn.rollback()
                cls_name = type(exc).__name__.lower()
                if "insufficientprivilege" in cls_name or isinstance(exc, PermissionError):
                    ddl_blocked = True
                else:
                    raise NeonSetupValidationError("collector_ddl_probe_unexpected_error") from None

    if not ddl_blocked:
        raise NeonSetupValidationError("collector_unexpectedly_allowed_ddl")

    return {
        "collector_session_role": TARGET_COLLECTOR_ROLE,
        "collector_endpoint_mode": ep["connection_mode"],
        "collector_tls_required": True,
        "collector_existing_observation_rows": obs_count,
        "collector_ddl_blocked": True,
    }


def _default_github_http(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str],
    body: bytes | None = None,
    timeout_sec: float = 15.0,
) -> tuple[int, dict[str, Any]]:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != "api.github.com":
        raise NeonSetupValidationError("github_api_host_disallowed")
    req = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read(2 * 1024 * 1024)
            return int(resp.status), json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        return int(exc.code), {}


def fetch_github_secret_public_key(
    *,
    repo: str = APPROVED_GITHUB_REPO,
    github_token: str,
    http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> tuple[str, str]:
    """預先取得並驗證核准倉庫 `sam052003/AirGuard-AI` 之 GitHub Actions 公鑰（精確 32 bytes Base64）。"""
    if (repo or "").strip() != APPROVED_GITHUB_REPO:
        raise NeonSetupValidationError("disallowed_github_repo")
    if not (github_token or "").strip():
        raise NeonSetupValidationError("missing_github_token")

    caller = http_fn or _default_github_http
    hdr = {
        "Authorization": f"Bearer {github_token.strip()}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "AirGuard-G3-Neon-Collector-Setup",
    }
    c_pk, pk_data = caller(
        "GET",
        f"https://api.github.com/repos/{APPROVED_GITHUB_REPO}/actions/secrets/public-key",
        headers=hdr,
        body=None,
    )
    if c_pk != 200 or not isinstance(pk_data, Mapping):
        raise NeonSetupValidationError("github_public_key_fetch_failed")

    key_id = str(pk_data.get("key_id") or "").strip()
    key_b64 = str(pk_data.get("key") or "").strip()
    if not key_id or not _SAFE_ID_RE.fullmatch(key_id):
        raise NeonSetupValidationError("github_public_key_invalid")
    decode_and_validate_github_public_key(key_b64)
    return key_id, key_b64


def upsert_encrypted_github_secret(
    *,
    repo: str = APPROVED_GITHUB_REPO,
    secret_name: str = TARGET_GITHUB_SECRET_NAME,
    secret_value: str,
    github_token: str,
    prefetched_public_key: tuple[str, str] | None = None,
    http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """僅透過 PyNaCl `SealedBox` 加密寫入硬鎖定 `sam052003/AirGuard-AI` 之 `AIRGUARD_COLLECTOR_DATABASE_URL`。"""
    if (repo or "").strip() != APPROVED_GITHUB_REPO:
        raise NeonSetupValidationError("disallowed_github_repo")
    if secret_name != TARGET_GITHUB_SECRET_NAME:
        raise NeonSetupValidationError("disallowed_github_secret_name")
    if not (secret_value or "").strip():
        raise NeonSetupValidationError("empty_secret_value")
    if not (github_token or "").strip():
        raise NeonSetupValidationError("missing_github_token")

    require_pynacl_sealed_box()
    caller = http_fn or _default_github_http
    if prefetched_public_key is not None:
        key_id, key_b64 = prefetched_public_key
        if not key_id or not _SAFE_ID_RE.fullmatch(key_id):
            raise NeonSetupValidationError("github_public_key_invalid")
        decode_and_validate_github_public_key(key_b64)
    else:
        key_id, key_b64 = fetch_github_secret_public_key(
            repo=APPROVED_GITHUB_REPO,
            github_token=github_token,
            http_fn=caller,
        )

    encrypted_b64 = encrypt_secret_with_pynacl(secret_value, key_b64)
    hdr = {
        "Authorization": f"Bearer {github_token.strip()}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "AirGuard-G3-Neon-Collector-Setup",
    }
    payload = json.dumps({"encrypted_value": encrypted_b64, "key_id": key_id}).encode("utf-8")
    c_put, _ = caller(
        "PUT",
        f"https://api.github.com/repos/{APPROVED_GITHUB_REPO}/actions/secrets/{TARGET_GITHUB_SECRET_NAME}",
        headers=hdr,
        body=payload,
    )
    if c_put not in (201, 204):
        raise NeonSetupValidationError("github_secret_upload_failed")

    return {
        "github_repo": APPROVED_GITHUB_REPO,
        "github_secret_uploaded": TARGET_GITHUB_SECRET_NAME,
        "github_secret_http_status": c_put,
        "encrypted_with_pynacl_sealed_box": True,
    }


def assert_report_contains_no_secrets(
    report_text: str,
    *,
    forbidden_values: Sequence[str] = (),
) -> None:
    """輸出前防洩漏守門：若序列化輸出含任何密碼、DSN、主機或權杖片段，立即阻斷。"""
    for val in forbidden_values:
        if val and len(val) >= 4 and val in report_text:
            raise NeonSetupValidationError("output_sanitization_leak_blocked")
    for pat in _FORBIDDEN_OUTPUT_PATTERNS:
        if pat.search(report_text):
            raise NeonSetupValidationError("output_sanitization_pattern_blocked")


def _load_github_token_from_git_credential() -> str:
    proc = subprocess.run(
        ["git", "credential", "fill"],
        input=f"protocol=https\nhost=github.com\npath={APPROVED_GITHUB_REPO}.git\n\n",
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise NeonSetupValidationError("missing_github_credential")
    for line in proc.stdout.splitlines():
        if line.startswith("password="):
            tok = line.split("=", 1)[1].strip()
            if tok:
                return tok
    raise NeonSetupValidationError("missing_github_credential")


def run_neon_collector_setup(
    *,
    owner_dsn_raw: str,
    confirmed_project_id: str,
    expected_project_id: str = APPROVED_NEON_PROJECT_ID,
    expected_branch_id: str = APPROVED_NEON_BRANCH_ID,
    expected_database: str = APPROVED_NEON_DATABASE,
    expected_owner_role: str = EXPECTED_OWNER_ROLE,
    expected_endpoint_id: str = APPROVED_NEON_ENDPOINT_ID,
    expected_direct_host: str = APPROVED_NEON_DIRECT_HOST,
    github_repo: str = APPROVED_GITHUB_REPO,
    dry_run_audit_only: bool = False,
    rollback_on_failure: bool = True,
    connect_fn: Callable[[str], Any] | None = None,
    password_generator: Callable[[], str] | None = None,
    github_token_fn: Callable[[], str] | None = None,
    github_http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """端到端安全編排：PyNaCl／GitHub 公鑰與目標鎖定預檢 → 唯讀稽核 → 僅改 `airguard_collector` 密碼 → 驗證＋加密上傳（失敗安全回滾）。"""
    pid, bid, eid, ehost, db, repo = _validate_approved_target_ids(
        expected_project_id=expected_project_id,
        expected_branch_id=expected_branch_id,
        expected_endpoint_id=expected_endpoint_id,
        expected_direct_host=expected_direct_host,
        expected_database=expected_database,
        github_repo=github_repo,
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
    ]

    # P1 BLOCKER 1：任何非 dry-run 操作必須於連線或 ALTER ROLE 之前即驗證 PyNaCl 與 GitHub 公鑰就緒
    gh_tok = ""
    prefetched_pk: tuple[str, str] | None = None
    if not dry_run_audit_only:
        require_pynacl_sealed_box()
        gh_tok = (github_token_fn or _load_github_token_from_git_credential)()
        forbidden_vals.append(gh_tok)
        prefetched_pk = fetch_github_secret_public_key(
            repo=repo,
            github_token=gh_tok,
            http_fn=github_http_fn,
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
                "schema_version": SETUP_TOOL_SCHEMA_VERSION,
                "ok": True,
                "mode": "dry_run_audit_only",
                "expected_project_id": pid,
                "expected_branch_id": bid,
                "expected_endpoint_id": eid,
                "dsn_validation": dsn_meta,
                "audit": audit,
                "collector_password_rotated": False,
                "other_roles_modified": False,
                "github_secret_uploaded": None,
                "secrets_or_dsn_printed": False,
            }
            assert_report_contains_no_secrets(json.dumps(report, ensure_ascii=False), forbidden_values=forbidden_vals)
            return report

        collector_pw = (password_generator or generate_collector_password)()
        forbidden_vals.append(collector_pw)
        rotate_collector_password_only(conn, new_password=collector_pw, target_role=TARGET_COLLECTOR_ROLE)

    # 輪替後任何驗證或 Secret 上傳失敗皆進入安全恢復／回滾流程，絕不回報成功亦不留存孤兒未知密碼
    try:
        collector_dsn = build_collector_direct_dsn(
            owner_dsn,
            collector_pw,
            target_role=TARGET_COLLECTOR_ROLE,
            expected_database=db,
            expected_endpoint_id=eid,
            expected_direct_host=ehost,
        )
        forbidden_vals.append(collector_dsn)
        collector_verify = verify_collector_connection_and_ddl_blocked(collector_dsn, connect_fn=connector)
        gh_res = upsert_encrypted_github_secret(
            repo=repo,
            secret_name=TARGET_GITHUB_SECRET_NAME,
            secret_value=collector_dsn,
            github_token=gh_tok,
            prefetched_public_key=prefetched_pk,
            http_fn=github_http_fn,
        )
    except Exception as exc:
        err_code = exc.code if isinstance(exc, NeonSetupValidationError) else f"post_rotation_error:{type(exc).__name__}"
        rollback_attempted = False
        rollback_succeeded = False
        if rollback_on_failure:
            rollback_attempted = True
            try:
                with connector(owner_dsn) as rb_conn:
                    rollback_collector_password_to_null(rb_conn, target_role=TARGET_COLLECTOR_ROLE)
                rollback_succeeded = True
            except Exception:
                rollback_succeeded = False
        recovery = {
            "password_rotated_before_failure": True,
            "rollback_attempted": rollback_attempted,
            "rollback_succeeded": rollback_succeeded,
            "remote_secret_confirmed": False,
            "next_action": "verify_github_access_and_rerun_idempotent_setup",
        }
        raise NeonSetupValidationError(err_code, recovery=recovery) from None

    report = {
        "schema_version": SETUP_TOOL_SCHEMA_VERSION,
        "ok": True,
        "mode": "rotate_collector_and_upload_secret",
        "expected_project_id": pid,
        "expected_branch_id": bid,
        "expected_endpoint_id": eid,
        "dsn_validation": dsn_meta,
        "audit": audit,
        "collector_password_rotated": True,
        "collector_password_length": len(collector_pw),
        "target_role_modified": TARGET_COLLECTOR_ROLE,
        "other_roles_modified": False,
        "collector_verification": collector_verify,
        "github_secret": gh_res,
        "secrets_or_dsn_printed": False,
    }
    assert_report_contains_no_secrets(json.dumps(report, ensure_ascii=False), forbidden_values=forbidden_vals)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "AirGuard W6-RealML-G3｜安全檢查 Neon 資料表／三角色／Migration，"
            "並以 PyNaCl SealedBox 僅更新 airguard_collector 密碼與加密上傳 AIRGUARD_COLLECTOR_DATABASE_URL"
        )
    )
    parser.add_argument("--expected-project-id", default=APPROVED_NEON_PROJECT_ID, help="核准 Neon Project ID")
    parser.add_argument("--expected-branch-id", default=APPROVED_NEON_BRANCH_ID, help="核准 Neon Branch ID")
    parser.add_argument("--expected-endpoint-id", default=APPROVED_NEON_ENDPOINT_ID, help="核准 Neon Direct Compute Endpoint ID（必填）")
    parser.add_argument("--expected-direct-host", default=APPROVED_NEON_DIRECT_HOST, help="核准 Neon Direct Host（精確比對，含 c-17 路由標籤）")
    parser.add_argument("--expected-database", default=APPROVED_NEON_DATABASE, help="預期資料庫名稱（預設 neondb）")
    parser.add_argument(
        "--dry-run-audit-only",
        action="store_true",
        help="僅執行唯讀檢查，不變更 airguard_collector 密碼亦不上傳 GitHub Secret",
    )
    parser.add_argument(
        "--no-rollback-on-failure",
        action="store_true",
        help="僅於已確認需保留輪替後狀態時停用失敗自動復原為 PASSWORD NULL（預設啟用安全回滾）",
    )
    args = parser.parse_args(argv)

    print("AirGuard AI W6-RealML-G3｜Neon Collector 安全設定工具（PyNaCl SealedBox、遮罩輸入、零密碼輸出）")
    print(
        f"Approved Target: Project={args.expected_project_id} / Branch={args.expected_branch_id} "
        f"/ Endpoint={args.expected_endpoint_id} / Routing={APPROVED_NEON_ROUTING_LABEL} "
        f"/ RegionCloud={APPROVED_NEON_REGION_CLOUD} / DB={args.expected_database} / Repo={APPROVED_GITHUB_REPO}"
    )
    print("Policy: Only airguard_collector password may be updated; NO table recreation or ownership change.\n")

    try:
        confirmed_pid = input(f"Confirm target Neon Project ID ({args.expected_project_id}): ").strip()
        owner_dsn_raw = getpass.getpass("Paste Neon neondb_owner Direct TLS DSN (masked, sslmode=require): ").strip()
        report = run_neon_collector_setup(
            owner_dsn_raw=owner_dsn_raw,
            confirmed_project_id=confirmed_pid,
            expected_project_id=args.expected_project_id,
            expected_branch_id=args.expected_branch_id,
            expected_database=args.expected_database,
            expected_endpoint_id=args.expected_endpoint_id,
            expected_direct_host=args.expected_direct_host,
            github_repo=APPROVED_GITHUB_REPO,
            dry_run_audit_only=bool(args.dry_run_audit_only),
            rollback_on_failure=not bool(args.no_rollback_on_failure),
        )
    except NeonSetupValidationError as exc:
        err_payload: dict[str, Any] = {
            "ok": False,
            "error": exc.code,
            "secrets_or_dsn_printed": False,
        }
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
