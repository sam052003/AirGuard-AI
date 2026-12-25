"""W6-RealML-G3 Phase 2｜公開可審查 Neon Collector 安全設定工具之正負向單元測試。

測試完全離線執行，絕不連線真實 Neon 雲端資料庫、絕不呼叫真實 GitHub API、亦絕不包含任何真實憑證或主機名稱。
"""
from __future__ import annotations

import base64
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Mapping
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.w6_realml_g3_neon_collector_setup import (  # noqa: E402
    DEFAULT_EXPECTED_BRANCH_ID,
    DEFAULT_EXPECTED_DATABASE,
    DEFAULT_EXPECTED_PROJECT_ID,
    DEFAULT_GITHUB_REPO,
    EXPECTED_OWNER_ROLE,
    EXPECTED_ROLES,
    EXPECTED_TABLES,
    NeonSetupValidationError,
    TARGET_COLLECTOR_ROLE,
    TARGET_GITHUB_SECRET_NAME,
    _hsalsa20,
    _poly1305_mac_pure,
    _x25519_public_from_private_pure,
    _x25519_scalar_mult_pure,
    _xsalsa20_poly1305_decrypt,
    _xsalsa20_poly1305_encrypt,
    assert_report_contains_no_secrets,
    audit_neon_schema_and_roles,
    build_collector_direct_dsn,
    crypto_box_seal,
    crypto_box_seal_open,
    generate_collector_password,
    main as setup_cli_main,
    rotate_collector_password_only,
    run_neon_collector_setup,
    upsert_encrypted_github_secret,
    validate_neon_owner_direct_dsn,
    verify_collector_connection_and_ddl_blocked,
)

FAKE_OWNER_PW = "TestOwnerPassOnly_NotReal_99887766"
FAKE_DIRECT_HOST = "ep-unit-test-123456.us-east-1.aws.neon.tech"
FAKE_POOLER_HOST = "ep-unit-test-123456-pooler.us-east-1.aws.neon.tech"
FAKE_OWNER_DIRECT_DSN = f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=require"


class _FakeCursor:
    def __init__(self, conn: "_FakeConn") -> None:
        self._conn = conn
        self._result_one: Any = None
        self._result_all: list[Any] = []

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def execute(self, stmt: Any, params: Any = None) -> None:
        text = stmt.as_string(None) if hasattr(stmt, "as_string") and not isinstance(stmt, str) else str(stmt)
        # Support psycopg.sql.Composed without a live connection
        if hasattr(stmt, "_wrapped"):
            text = repr(stmt)
        self._conn.executed.append((text, params))
        low = text.lower()

        if "create table _airguard_ddl_probe_must_fail" in low:
            if self._conn.block_ddl:
                raise PermissionError("permission denied for schema public")
            return

        if "alter role" in low:
            self._conn.mutating_sql.append(text)
            return

        if "current_database()" in low:
            self._result_one = {
                "db": self._conn.db_name,
                "usr": self._conn.session_user,
                "neon_project_id": self._conn.neon_project_id,
                "neon_branch_id": self._conn.neon_branch_id,
            }
            return

        if "select current_user as usr" in low:
            self._result_one = {"usr": self._conn.session_user}
            return

        if "from pg_tables" in low:
            self._result_all = [
                {"tablename": t, "tableowner": owner} for t, owner in self._conn.tables.items()
            ]
            return

        if "from hourly_store_schema_migrations" in low:
            self._result_all = list(self._conn.migrations)
            return

        if "from pg_roles" in low:
            self._result_all = [
                {"rolname": r, "rolcanlogin": True} for r in self._conn.roles
            ]
            return

        if "has_schema_privilege" in low:
            role_name = params[0]
            self._result_one = dict(self._conn.privileges[role_name])
            return

        if "count(1) as cnt from hourly_pm25_observations" in low:
            self._result_one = {"cnt": self._conn.obs_count}
            return

        raise AssertionError(f"Unexpected SQL in fake connection: {text}")

    def fetchone(self) -> Any:
        return self._result_one

    def fetchall(self) -> list[Any]:
        return list(self._result_all)


class _FakeConn:
    def __init__(
        self,
        *,
        db_name: str = DEFAULT_EXPECTED_DATABASE,
        session_user: str = EXPECTED_OWNER_ROLE,
        neon_project_id: str | None = DEFAULT_EXPECTED_PROJECT_ID,
        neon_branch_id: str | None = DEFAULT_EXPECTED_BRANCH_ID,
        tables: dict[str, str] | None = None,
        migrations: list[dict[str, str]] | None = None,
        roles: tuple[str, ...] = EXPECTED_ROLES,
        privileges: dict[str, dict[str, bool]] | None = None,
        block_ddl: bool = True,
        obs_count: int = 0,
    ) -> None:
        self.db_name = db_name
        self.session_user = session_user
        self.neon_project_id = neon_project_id
        self.neon_branch_id = neon_branch_id
        self.tables = (
            dict(tables)
            if tables is not None
            else {t: EXPECTED_OWNER_ROLE for t in EXPECTED_TABLES}
        )
        self.migrations = (
            list(migrations)
            if migrations is not None
            else [{"version": "0001_w6c2_hourly_store_v1", "applied_at_utc": "2026-12-23T00:00:00+00:00"}]
        )
        self.roles = tuple(roles)
        self.privileges = privileges or {
            "airguard_migrator": {
                "schema_usage": True, "schema_create": True,
                "obs_select": False, "obs_insert": False, "obs_delete": False,
                "audit_select": False, "audit_insert": False, "audit_delete": False,
                "mig_select": False,
            },
            "airguard_collector": {
                "schema_usage": True, "schema_create": False,
                "obs_select": True, "obs_insert": True, "obs_delete": True,
                "audit_select": True, "audit_insert": True, "audit_delete": True,
                "mig_select": True,
            },
            "airguard_api_reader": {
                "schema_usage": True, "schema_create": False,
                "obs_select": True, "obs_insert": False, "obs_delete": False,
                "audit_select": False, "audit_insert": False, "audit_delete": False,
                "mig_select": True,
            },
        }
        self.block_ddl = block_ddl
        self.obs_count = obs_count
        self.executed: list[tuple[str, Any]] = []
        self.mutating_sql: list[str] = []
        self.committed = False
        self.rolled_back = False

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class TestW6RealMLG3NeonCollectorSetupCrypto(unittest.TestCase):
    def test_official_rfc7748_rfc8439_nacl_vectors_and_sealed_box_roundtrip(self) -> None:
        # 1) RFC 7748 Section 6.1 X25519 Alice/Bob test vector
        alice_sk = bytes.fromhex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")
        alice_pk = bytes.fromhex("8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a")
        bob_pk = bytes.fromhex("de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f")
        expected_shared = bytes.fromhex("4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742")

        self.assertEqual(_x25519_public_from_private_pure(alice_sk), alice_pk)
        self.assertEqual(_x25519_scalar_mult_pure(alice_sk, bob_pk), expected_shared)

        # 2) RFC 8439 Section 2.5.2 Poly1305 official test vector
        poly_key = bytes.fromhex("85d6be7857556d337f4452fe42d506a80103808afb0db2fd4abff6af4149f51b")
        poly_msg = b"Cryptographic Forum Research Group"
        self.assertEqual(_poly1305_mac_pure(poly_key, poly_msg), bytes.fromhex("a8061dc1305136c6c22b8baf0c0127a9"))

        # 3) Official NaCl crypto_box_beforenm + crypto_box_afternm test vector
        beforenm = _hsalsa20(expected_shared, b"\x00" * 16)
        self.assertEqual(beforenm, bytes.fromhex("1b27556473e985d462cd51197a9a46c76009549eac6474f206c4ee0844f68389"))
        nonce24 = bytes.fromhex("69696ee955b62b73cd62bda875fc73d68219e0036b7a0b37")
        pt = bytes.fromhex(
            "be075fc53c81f2d5cf141316ebeb0c7b5228c52a4c62cbd44b66849b64244ffce5ecbaaf33bd751a1ac728d45e6c61296cdc3c01233561f41db66cce314adb310e3be8250c46f06dceea3a7fa1348057e2f6556ad6b1318a024a838f21af1fde048977eb48f59ffd4924ca1c60902e52f0a089bc76897040e082f937763848645e0705"
        )
        expected_box = bytes.fromhex(
            "f3ffc7703f9400e52a7dfb4b3d3305d98e993b9f48681273c29650ba32fc76ce48332ea7164d96a4476fb8c531a1186ac0dfc17c98dce87b4da7f011ec48c97271d2c20f9b928fe2270d6fb863d51738b48eeee314a7cc8ab932164548e526ae90224368517acfeabd6bb3732bc0e9da99832b61ca01b6de56244a9e88d5f9b37973f622a43d14a6599b1f654cb45a74e355a5"
        )
        self.assertEqual(_xsalsa20_poly1305_encrypt(pt, nonce24, beforenm), expected_box)
        self.assertEqual(_xsalsa20_poly1305_decrypt(expected_box, nonce24, beforenm), pt)

        # 4) Sealed box round-trip (both default backend & forced pure-Python backend) + tamper detection
        recip_sk = bytes.fromhex("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
        recip_pk = _x25519_public_from_private_pure(recip_sk)
        secret_msg = b"postgresql://airguard_collector:TestRandomPw@ep-demo.us-east-1.aws.neon.tech/neondb?sslmode=require"
        for force_pure in (False, True):
            sealed = crypto_box_seal(secret_msg, recip_pk, force_pure_python=force_pure)
            self.assertEqual(len(sealed), 32 + 16 + len(secret_msg))
            self.assertEqual(crypto_box_seal_open(sealed, recip_sk), secret_msg)
            tampered = sealed[:-1] + bytes([sealed[-1] ^ 0x01])
            with self.assertRaises(ValueError):
                crypto_box_seal_open(tampered, recip_sk)


class TestW6RealMLG3NeonCollectorSetupNegativeMatrix(unittest.TestCase):
    def test_rejects_no_tls_insecure_tls_pooler_non_neon_wrong_db_wrong_role_and_wrong_endpoint(self) -> None:
        cases = [
            # 無 sslmode（未明確啟用 TLS）
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb", "insecure_tls_rejected", None),
            # sslmode=disable / allow / prefer
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=disable", "insecure_tls_rejected", None),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=prefer", "insecure_tls_rejected", None),
            # Neon Pooler 必須拒絕（不可靜默覆寫）
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_POOLER_HOST}/neondb?sslmode=require", "neon_pooler_disallowed_require_direct_tls", None),
            # 非 Neon 主機與本機
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@db.example.com:5432/neondb?sslmode=require", "non_neon_host_rejected", None),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@127.0.0.1:5432/neondb?sslmode=require", "non_neon_host_rejected", None),
            # 錯誤資料庫名稱
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/wrong_db?sslmode=require", "unexpected_database_name", None),
            # 錯誤擁有者角色
            (f"postgresql://airguard_collector:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=require", "unexpected_owner_role", None),
            (f"postgresql://postgres:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=require", "unexpected_owner_role", None),
            # 缺密碼
            (f"postgresql://neondb_owner@{FAKE_DIRECT_HOST}/neondb?sslmode=require", "missing_owner_password", None),
            # 錯誤 Neon Endpoint ID（鎖定專案端點不符）
            (FAKE_OWNER_DIRECT_DSN, "unexpected_neon_endpoint_id", "ep-other-project-999"),
        ]
        for dsn, expected_code, ep_id in cases:
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(NeonSetupValidationError) as cm:
                    validate_neon_owner_direct_dsn(dsn, expected_endpoint_id=ep_id)
                self.assertEqual(cm.exception.code, expected_code)
                self.assertNotIn(FAKE_OWNER_PW, str(cm.exception))
                self.assertNotIn(FAKE_DIRECT_HOST, str(cm.exception))

        # 正例：Direct TLS + neondb_owner + neondb + 相符 endpoint ID
        hardened, meta = validate_neon_owner_direct_dsn(
            FAKE_OWNER_DIRECT_DSN,
            expected_endpoint_id="ep-unit-test-123456",
        )
        self.assertEqual(meta["connection_mode"], "neon_direct_tls")
        self.assertTrue(meta["tls_required"])
        self.assertIn("sslmode=require", hardened)

    def test_rejects_wrong_project_wrong_branch_wrong_table_owner_and_privilege_violations(self) -> None:
        # 1) 專案確認輸入不符 -> 未連 DB 即阻斷
        called = [0]
        with self.assertRaises(NeonSetupValidationError) as cm_pid:
            run_neon_collector_setup(
                owner_dsn_raw=FAKE_OWNER_DIRECT_DSN,
                confirmed_project_id="wrong-project-00000000",
                connect_fn=lambda _dsn: called.__setitem__(0, called[0] + 1),
            )
        self.assertEqual(cm_pid.exception.code, "project_id_confirmation_mismatch")
        self.assertEqual(called[0], 0)

        # 2) 伺服器回報錯誤 Neon Project ID
        with self.assertRaises(NeonSetupValidationError) as cm_srv_p:
            audit_neon_schema_and_roles(_FakeConn(neon_project_id="other-project-999999"))
        self.assertEqual(cm_srv_p.exception.code, "neon_project_mismatch")

        # 3) 伺服器回報錯誤 Neon Branch ID
        with self.assertRaises(NeonSetupValidationError) as cm_srv_b:
            audit_neon_schema_and_roles(_FakeConn(neon_branch_id="br-wrong-branch-111"))
        self.assertEqual(cm_srv_b.exception.code, "neon_branch_mismatch")

        # 4) 資料表所有權非 neondb_owner -> 拒絕（不更改所有權）
        bad_owners = {t: ("airguard_migrator" if t == "hourly_pm25_observations" else EXPECTED_OWNER_ROLE) for t in EXPECTED_TABLES}
        with self.assertRaises(NeonSetupValidationError) as cm_own:
            audit_neon_schema_and_roles(_FakeConn(tables=bad_owners))
        self.assertEqual(cm_own.exception.code, "unexpected_table_owner")

        # 5) 缺少 Migration 或缺少角色
        with self.assertRaises(NeonSetupValidationError) as cm_mig:
            audit_neon_schema_and_roles(_FakeConn(migrations=[]))
        self.assertEqual(cm_mig.exception.code, "missing_expected_migration")

        with self.assertRaises(NeonSetupValidationError) as cm_role:
            audit_neon_schema_and_roles(_FakeConn(roles=("airguard_collector",)))
        self.assertEqual(cm_role.exception.code, "missing_expected_roles")

        # 6) airguard_collector 意外具 CREATE DDL 權限 -> 拒絕
        conn_coll_ddl = _FakeConn()
        conn_coll_ddl.privileges["airguard_collector"]["schema_create"] = True
        with self.assertRaises(NeonSetupValidationError) as cm_cp:
            audit_neon_schema_and_roles(conn_coll_ddl)
        self.assertEqual(cm_cp.exception.code, "collector_privilege_contract_violation")

        # 7) airguard_api_reader 意外具寫入或稽核表讀取權限 -> 拒絕
        conn_ro_bad = _FakeConn()
        conn_ro_bad.privileges["airguard_api_reader"]["audit_select"] = True
        with self.assertRaises(NeonSetupValidationError) as cm_rp:
            audit_neon_schema_and_roles(conn_ro_bad)
        self.assertEqual(cm_rp.exception.code, "reader_privilege_contract_violation")

    def test_hard_locks_single_role_password_rotation_and_github_secret_name(self) -> None:
        conn = _FakeConn()
        pw = generate_collector_password()
        self.assertGreaterEqual(len(pw), 43)

        # 禁止修改任何非 airguard_collector 角色
        for forbidden_role in ("airguard_migrator", "airguard_api_reader", "neondb_owner", "postgres"):
            with self.assertRaises(NeonSetupValidationError) as cm:
                rotate_collector_password_only(conn, new_password=pw, target_role=forbidden_role)
            self.assertEqual(cm.exception.code, "only_airguard_collector_role_allowed")
            with self.assertRaises(NeonSetupValidationError) as cm2:
                build_collector_direct_dsn(FAKE_OWNER_DIRECT_DSN, pw, target_role=forbidden_role)
            self.assertEqual(cm2.exception.code, "only_airguard_collector_role_allowed")
        self.assertEqual(conn.executed, [])

        # 禁止對 Pooler 或無 TLS 建立 Collector DSN
        with self.assertRaises(NeonSetupValidationError) as cm_pool:
            build_collector_direct_dsn(
                f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_POOLER_HOST}/neondb?sslmode=require",
                pw,
            )
        self.assertEqual(cm_pool.exception.code, "neon_pooler_disallowed_require_direct_tls")

        with self.assertRaises(NeonSetupValidationError) as cm_notls:
            build_collector_direct_dsn(
                f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=disable",
                pw,
            )
        self.assertEqual(cm_notls.exception.code, "insecure_tls_rejected")

        # 禁止覆寫其他 GitHub Secret 名稱
        http_calls = [0]
        with self.assertRaises(NeonSetupValidationError) as cm_sec:
            upsert_encrypted_github_secret(
                repo=DEFAULT_GITHUB_REPO,
                secret_name="MOENV_API_KEY",
                secret_value="dummy",
                github_token="ghp_testtoken1234567890",
                http_fn=lambda *a, **kw: (http_calls.__setitem__(0, http_calls[0] + 1), (200, {}))[1],
            )
        self.assertEqual(cm_sec.exception.code, "disallowed_github_secret_name")
        self.assertEqual(http_calls[0], 0)

        # 若 Collector 連線實測允許 CREATE TABLE DDL -> 必須 Fail-Closed
        coll_dsn = build_collector_direct_dsn(FAKE_OWNER_DIRECT_DSN, pw)
        with self.assertRaises(NeonSetupValidationError) as cm_ddl:
            verify_collector_connection_and_ddl_blocked(
                coll_dsn,
                connect_fn=lambda _d: _FakeConn(session_user=TARGET_COLLECTOR_ROLE, block_ddl=False),
            )
        self.assertEqual(cm_ddl.exception.code, "collector_unexpectedly_allowed_ddl")

    def test_end_to_end_orchestrator_rotates_only_collector_encrypts_secret_and_leaks_nothing(self) -> None:
        recip_sk = bytes.fromhex("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
        recip_pk = _x25519_public_from_private_pure(recip_sk)
        fake_gh_token = "ghp_UnitTestSecretToken_1234567890abcdef"
        fixed_coll_pw = "CollectorRandomPw_TestOnly_43Chars_12345678"

        owner_conn = _FakeConn(session_user=EXPECTED_OWNER_ROLE)
        collector_conn = _FakeConn(session_user=TARGET_COLLECTOR_ROLE, block_ddl=True, obs_count=0)
        seen_dsns: list[str] = []

        def _fake_connect(dsn: str) -> _FakeConn:
            seen_dsns.append(dsn)
            if dsn.startswith("postgresql://neondb_owner:"):
                return owner_conn
            if dsn.startswith("postgresql://airguard_collector:"):
                return collector_conn
            raise AssertionError(f"Unexpected connection role: {dsn[:30]}")

        captured_put: dict[str, Any] = {}

        def _fake_gh_http(
            method: str,
            url: str,
            *,
            headers: Mapping[str, str],
            body: bytes | None = None,
        ) -> tuple[int, dict[str, Any]]:
            self.assertEqual(headers.get("Authorization"), f"Bearer {fake_gh_token}")
            if method == "GET" and url.endswith("/actions/secrets/public-key"):
                return 200, {"key_id": "test-key-001", "key": base64.b64encode(recip_pk).decode("ascii")}
            if method == "PUT" and url.endswith(f"/actions/secrets/{TARGET_GITHUB_SECRET_NAME}"):
                captured_put["url"] = url
                captured_put["payload"] = json.loads((body or b"{}").decode("utf-8"))
                return 201, {}
            raise AssertionError(f"Unexpected HTTP call: {method} {url}")

        report = run_neon_collector_setup(
            owner_dsn_raw=FAKE_OWNER_DIRECT_DSN,
            confirmed_project_id=DEFAULT_EXPECTED_PROJECT_ID,
            expected_project_id=DEFAULT_EXPECTED_PROJECT_ID,
            expected_branch_id=DEFAULT_EXPECTED_BRANCH_ID,
            expected_database=DEFAULT_EXPECTED_DATABASE,
            expected_endpoint_id="ep-unit-test-123456",
            connect_fn=_fake_connect,
            password_generator=lambda: fixed_coll_pw,
            github_token_fn=lambda: fake_gh_token,
            github_http_fn=_fake_gh_http,
        )

        self.assertTrue(report["ok"])
        self.assertTrue(report["collector_password_rotated"])
        self.assertEqual(report["target_role_modified"], TARGET_COLLECTOR_ROLE)
        self.assertFalse(report["other_roles_modified"])
        self.assertFalse(report["audit"]["schema_or_ownership_modified"])
        self.assertTrue(report["collector_verification"]["collector_ddl_blocked"])
        self.assertEqual(report["github_secret"]["github_secret_http_status"], 201)

        # 僅有一條 ALTER ROLE，且對象鎖定 airguard_collector（絕無 CREATE TABLE / OWNER TO / 其他角色）
        self.assertEqual(len(owner_conn.mutating_sql), 1)
        self.assertIn("airguard_collector", owner_conn.mutating_sql[0])
        self.assertNotIn("airguard_migrator", owner_conn.mutating_sql[0])
        self.assertNotIn("airguard_api_reader", owner_conn.mutating_sql[0])
        self.assertNotIn("neondb_owner", owner_conn.mutating_sql[0])

        # 解密送往 GitHub Secrets API 的密文，確認內容為精確之 Direct TLS Collector DSN
        sealed_bytes = base64.b64decode(captured_put["payload"]["encrypted_value"])
        decrypted_dsn = crypto_box_seal_open(sealed_bytes, recip_sk).decode("utf-8")
        self.assertIn(f"postgresql://airguard_collector:{fixed_coll_pw}@{FAKE_DIRECT_HOST}/neondb", decrypted_dsn)
        self.assertIn("sslmode=require", decrypted_dsn)
        self.assertNotIn("-pooler", decrypted_dsn)

        # 報告全文嚴禁包含任何密碼、DSN、主機或 GitHub Token
        dumped = json.dumps(report, ensure_ascii=False)
        for forbidden in (FAKE_OWNER_PW, fixed_coll_pw, FAKE_DIRECT_HOST, fake_gh_token, "postgresql://"):
            self.assertNotIn(forbidden, dumped)

        # Dry-run 稽核模式：零密碼變更、零 GitHub API 呼叫
        dry_owner = _FakeConn(session_user=EXPECTED_OWNER_ROLE)
        dry_gh_calls = [0]
        dry_rep = run_neon_collector_setup(
            owner_dsn_raw=FAKE_OWNER_DIRECT_DSN,
            confirmed_project_id=DEFAULT_EXPECTED_PROJECT_ID,
            dry_run_audit_only=True,
            connect_fn=lambda _d: dry_owner,
            github_http_fn=lambda *a, **kw: (dry_gh_calls.__setitem__(0, dry_gh_calls[0] + 1), (200, {}))[1],
        )
        self.assertEqual(dry_rep["mode"], "dry_run_audit_only")
        self.assertFalse(dry_rep["collector_password_rotated"])
        self.assertEqual(dry_owner.mutating_sql, [])
        self.assertEqual(dry_gh_calls[0], 0)

    def test_leak_detector_cli_exception_redaction_and_static_script_safety(self) -> None:
        # 1) assert_report_contains_no_secrets 必須攔截密碼、DSN、Neon 主機與 Token
        for leaky in (
            '{"msg": "leaked TestSecretPw123"}',
            '{"dsn": "postgresql://u:p@h/db"}',
            '{"pw": "npg_abcdef123456"}',
            '{"tok": "ghp_1234567890abcdef"}',
            '{"tok": "github_pat_1234567890abcdef"}',
            '{"host": "ep-abc.us-east-1.aws.neon.tech"}',
        ):
            with self.assertRaises(NeonSetupValidationError):
                assert_report_contains_no_secrets(leaky, forbidden_values=("TestSecretPw123",))

        # 2) CLI 發生未預期例外（訊息內含密碼與主機）時，stderr 絕不可洩露任何敏感字元
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with (
            mock.patch("builtins.input", return_value=DEFAULT_EXPECTED_PROJECT_ID),
            mock.patch("getpass.getpass", return_value=FAKE_OWNER_DIRECT_DSN),
            mock.patch(
                "scripts.w6_realml_g3_neon_collector_setup._default_pg_connect",
                side_effect=RuntimeError(f"connection failed to {FAKE_OWNER_DIRECT_DSN}"),
            ),
            redirect_stdout(out_buf),
            redirect_stderr(err_buf),
        ):
            rc = setup_cli_main([])
        self.assertEqual(rc, 1)
        combined = out_buf.getvalue() + "\n" + err_buf.getvalue()
        self.assertIn("unexpected_error:RuntimeError", err_buf.getvalue())
        self.assertNotIn(FAKE_OWNER_PW, combined)
        self.assertNotIn(FAKE_DIRECT_HOST, combined)
        self.assertNotIn("postgresql://", combined)

        # 3) CLI 禁止提供明文 --dsn / --password 參數
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm_exit:
                setup_cli_main(["--dsn", FAKE_OWNER_DIRECT_DSN])
            self.assertEqual(cm_exit.exception.code, 2)

        # 4) 公開工具程式碼本身不含任何真實憑證、DSN 或 Neon 實例主機
        script_text = (REPO_ROOT / "scripts" / "w6_realml_g3_neon_collector_setup.py").read_text(encoding="utf-8")
        for pat in (
            r"\bnpg_[A-Za-z0-9_-]{6,}",
            r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{10,}",
            r"\bgithub_pat_[A-Za-z0-9_]{10,}",
            r"postgresql://",
            r"ep-[a-z0-9-]+\.[a-z0-9-]+\.aws\.neon\.tech",
        ):
            self.assertNotRegex(script_text, pat)


if __name__ == "__main__":
    unittest.main()
