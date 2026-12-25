#!/usr/bin/env python3
"""W6-RealML-G4｜公開可審查之 Neon 唯讀 API Reader（airguard_api_reader）Pooled TLS 安全設定工具。

嚴格安全與最小權限契約：
1. 不含任何真實密碼、DSN、API Key 或 Token，且不提供 `--dsn`/`--password`/`--token` 命令列參數。
2. 強制 Neon 身分與端點鎖定（全部必填，不可省略）：
   - 僅接受透過遮罩輸入（`getpass.getpass`）提供之 `neondb_owner` Direct TLS 連線字串。
   - 強制核對核准 Project（`frosty-brook-48819243`）、Branch（`br-wispy-mud-blqmvv4e`）、
     Direct Endpoint（`ep-icy-credit-blhqoaeb`、`ep-icy-credit-blhqoaeb.c-17.us-east-1.aws.neon.tech`）與資料庫 `neondb`。
   - 唯讀稽核三表存在且均由 `neondb_owner` 擁有、Migration `0001_w6c2_hourly_store_v1` 已套用與三角色最小權限矩陣。
3. 密碼輪替硬鎖定於 **`airguard_api_reader`**（256-bit 隨機密碼），嚴格拒絕修改 `airguard_collector`、`airguard_migrator` 或 `neondb_owner`。
4. 為無伺服器 API 查詢產生 **Neon Pooled TLS（`-pooler`）**連線字串（`ep-icy-credit-blhqoaeb-pooler.c-17.us-east-1.aws.neon.tech`、`sslmode=require`），
   並主動實測驗證 `airguard_api_reader`：
   - 可 `SELECT` `hourly_pm25_observations` 與 `hourly_store_schema_migrations`；
   - `INSERT`、`DELETE`、`CREATE TABLE` 與讀取 `hourly_ingest_audit` 全部遭 PostgreSQL 拒絕（`InsufficientPrivilege`）。
5. 驗證失敗時預設安全回滾 `ALTER ROLE airguard_api_reader WITH PASSWORD NULL`，所有 stdout/stderr 經防洩漏二次掃描，
   絕不印出密碼、DSN 或完整主機字串。
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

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

READER_SETUP_SCHEMA_VERSION = "w6.realml_g4_neon_reader_setup.v1"
TARGET_READER_ROLE = "airguard_api_reader"
APPROVED_NEON_POOLED_HOST = (
    f"{APPROVED_NEON_ENDPOINT_ID}-pooler.{APPROVED_NEON_ROUTING_LABEL}.{APPROVED_NEON_REGION_CLOUD}.neon.tech"
)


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
    """於輪替後驗證失敗時安全將 `airguard_api_reader` 密碼復原為 NULL。"""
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
    dry_run_audit_only: bool = False,
    rollback_on_failure: bool = True,
    on_verified_reader_dsn: Callable[[str], Mapping[str, Any]] | None = None,
    connect_fn: Callable[[str], Any] | None = None,
    password_generator: Callable[[], str] | None = None,
) -> dict[str, Any]:
    """端到端安全編排：唯讀稽核 → 僅改 `airguard_api_reader` 密碼 → 驗證 Pooled TLS 唯讀最小權限（失敗自動回滾）。"""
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
                "secrets_or_dsn_printed": False,
            }
            assert_report_contains_no_secrets(json.dumps(report, ensure_ascii=False), forbidden_values=forbidden_vals)
            return report

        reader_pw = (password_generator or generate_collector_password)()
        forbidden_vals.append(reader_pw)
        rotate_reader_password_only(conn, new_password=reader_pw, target_role=TARGET_READER_ROLE)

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
        sink_res: dict[str, Any] | None = None
        if on_verified_reader_dsn is not None:
            sink_res = dict(on_verified_reader_dsn(reader_dsn))
    except Exception as exc:
        err_code = exc.code if isinstance(exc, NeonSetupValidationError) else f"post_rotation_error:{type(exc).__name__}"
        rollback_attempted = False
        rollback_succeeded = False
        if rollback_on_failure:
            rollback_attempted = True
            try:
                with connector(owner_dsn) as rb_conn:
                    rollback_reader_password_to_null(rb_conn, target_role=TARGET_READER_ROLE)
                rollback_succeeded = True
            except Exception:
                rollback_succeeded = False
        recovery = {
            "password_rotated_before_failure": True,
            "rollback_attempted": rollback_attempted,
            "rollback_succeeded": rollback_succeeded,
            "next_action": "verify_neon_and_target_env_access_then_rerun",
        }
        raise NeonSetupValidationError(err_code, recovery=recovery) from None

    report = {
        "schema_version": READER_SETUP_SCHEMA_VERSION,
        "ok": True,
        "mode": "rotate_reader_pooled_tls",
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
        "target_sink": sink_res,
        "secrets_or_dsn_printed": False,
    }
    assert_report_contains_no_secrets(json.dumps(report, ensure_ascii=False), forbidden_values=forbidden_vals)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "AirGuard W6-RealML-G4｜安全檢查 Neon 資料表／三角色，僅輪替 airguard_api_reader 密碼並驗證 Pooled TLS 唯讀最小權限"
        )
    )
    parser.add_argument("--expected-project-id", default=APPROVED_NEON_PROJECT_ID)
    parser.add_argument("--expected-branch-id", default=APPROVED_NEON_BRANCH_ID)
    parser.add_argument("--expected-endpoint-id", default=APPROVED_NEON_ENDPOINT_ID)
    parser.add_argument("--expected-direct-host", default=APPROVED_NEON_DIRECT_HOST)
    parser.add_argument("--expected-database", default=APPROVED_NEON_DATABASE)
    parser.add_argument("--dry-run-audit-only", action="store_true")
    parser.add_argument("--no-rollback-on-failure", action="store_true")
    args = parser.parse_args(argv)

    print("AirGuard AI W6-RealML-G4｜Neon API Reader Pooled TLS 安全設定工具（僅限 airguard_api_reader、零密碼輸出）")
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
            dry_run_audit_only=bool(args.dry_run_audit_only),
            rollback_on_failure=not bool(args.no_rollback_on_failure),
        )
    except NeonSetupValidationError as exc:
        err_payload: dict[str, Any] = {"ok": False, "error": exc.code, "secrets_or_dsn_printed": False}
        if exc.recovery is not None:
            err_payload["recovery"] = exc.recovery
        print(json.dumps(err_payload, ensure_ascii=False, indent=2), file=sys.stderr)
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
