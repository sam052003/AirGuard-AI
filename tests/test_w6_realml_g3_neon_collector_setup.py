"""W6-RealML-G3 Phase 2｜公開可審查 Neon Collector 安全設定工具之正負向單元測試。

測試完全離線執行，絕不連線真實 Neon 雲端資料庫、絕不呼叫真實 GitHub API、亦絕不包含任何真實憑證或主機名稱。
"""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import sys
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Mapping
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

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
    EXPECTED_ROLES,
    EXPECTED_TABLES,
    NeonSetupValidationError,
    TARGET_COLLECTOR_ROLE,
    TARGET_GITHUB_SECRET_NAME,
    assert_report_contains_no_secrets,
    audit_neon_schema_and_roles,
    build_collector_direct_dsn,
    decode_and_validate_github_public_key,
    encrypt_secret_with_pynacl,
    fetch_github_secret_public_key,
    generate_collector_password,
    main as setup_cli_main,
    require_pynacl_sealed_box,
    rollback_collector_password_to_null,
    rotate_collector_password_only,
    run_neon_collector_setup,
    upsert_encrypted_github_secret,
    validate_neon_owner_direct_dsn,
    verify_collector_connection_and_ddl_blocked,
)

HAS_REAL_PYNACL = (
    importlib.util.find_spec("nacl") is not None
    and importlib.util.find_spec("nacl.public") is not None
)

FAKE_OWNER_PW = "TestOwnerPassOnly_NotReal_99887766"
FAKE_DIRECT_HOST = APPROVED_NEON_DIRECT_HOST  # ep-icy-credit-blhqoaeb.c-17.us-east-1.aws.neon.tech（僅公開元資料，非憑證）
FAKE_POOLER_HOST = f"{APPROVED_NEON_ENDPOINT_ID}-pooler.{APPROVED_NEON_ROUTING_LABEL}.{APPROVED_NEON_REGION_CLOUD}.neon.tech"
FAKE_POOLER_NO_ROUTING_HOST = f"{APPROVED_NEON_ENDPOINT_ID}-pooler.{APPROVED_NEON_REGION_CLOUD}.neon.tech"
FAKE_NO_ROUTING_HOST = f"{APPROVED_NEON_ENDPOINT_ID}.{APPROVED_NEON_REGION_CLOUD}.neon.tech"
FAKE_WRONG_ROUTING_HOST = f"{APPROVED_NEON_ENDPOINT_ID}.c-18.{APPROVED_NEON_REGION_CLOUD}.neon.tech"
FAKE_MALFORMED_ROUTING_HOST = f"{APPROVED_NEON_ENDPOINT_ID}.c-abc.{APPROVED_NEON_REGION_CLOUD}.neon.tech"
FAKE_WRONG_REGION_HOST = f"{APPROVED_NEON_ENDPOINT_ID}.{APPROVED_NEON_ROUTING_LABEL}.eu-central-1.aws.neon.tech"
FAKE_WRONG_CLOUD_HOST = f"{APPROVED_NEON_ENDPOINT_ID}.{APPROVED_NEON_ROUTING_LABEL}.us-east-1.azure.neon.tech"
FAKE_WRONG_EP_HOST = f"ep-other-compute-999999.{APPROVED_NEON_ROUTING_LABEL}.{APPROVED_NEON_REGION_CLOUD}.neon.tech"
FAKE_ALIAS_HOST = "custom-alias.neon.tech"
FAKE_SUFFIX_SPOOF_HOST = f"{APPROVED_NEON_DIRECT_HOST}.evil.example.com"
FAKE_OWNER_DIRECT_DSN = f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=require"
FAKE_32B_PK_B64 = base64.b64encode(bytes(range(32))).decode("ascii")


def _make_stub_nacl_modules(*, fail_encrypt: bool = False) -> dict[str, Any]:
    """建立僅供無 PyNaCl 離線 CI 驗證 SealedBox 呼叫契約之 stub 模組（絕不當成正式加密實作）。"""
    nacl_mod = types.ModuleType("nacl")
    nacl_pub = types.ModuleType("nacl.public")

    class _StubPublicKey:
        def __init__(self, key_bytes: bytes) -> None:
            if not isinstance(key_bytes, (bytes, bytearray)) or len(key_bytes) != 32:
                raise ValueError("public key must be 32 bytes")
            self.key_bytes = bytes(key_bytes)

    class _StubSealedBox:
        def __init__(self, pk: _StubPublicKey) -> None:
            self.pk = pk

        def encrypt(self, plaintext: bytes) -> bytes:
            if fail_encrypt:
                raise RuntimeError("simulated_libsodium_encrypt_failure_with_raw_plaintext")
            # Deterministic 48-byte header + XORed payload (only for stub call-contract tests)
            mask = self.pk.key_bytes[0] ^ 0x5A
            return b"S" * 32 + b"T" * 16 + bytes(b ^ mask for b in plaintext)

    nacl_pub.PublicKey = _StubPublicKey  # type: ignore[attr-defined]
    nacl_pub.SealedBox = _StubSealedBox  # type: ignore[attr-defined]
    nacl_mod.public = nacl_pub  # type: ignore[attr-defined]
    return {"nacl": nacl_mod, "nacl.public": nacl_pub}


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
        db_name: str = APPROVED_NEON_DATABASE,
        session_user: str = EXPECTED_OWNER_ROLE,
        neon_project_id: str | None = APPROVED_NEON_PROJECT_ID,
        neon_branch_id: str | None = APPROVED_NEON_BRANCH_ID,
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


class TestW6RealMLG3NeonSetupPyNaClCrypto(unittest.TestCase):
    def test_missing_pynacl_fails_closed_before_any_db_alter_role_or_github_call(self) -> None:
        """P1 BLOCKER 1：缺少 PyNaCl 時必須 Fail-Closed，絕不退回自製密碼學，亦絕不先執行 ALTER ROLE 或 GitHub API。"""
        db_calls = [0]
        gh_calls = [0]
        with mock.patch.dict(sys.modules, {"nacl": None, "nacl.public": None}):
            with self.assertRaises(NeonSetupValidationError) as cm_req:
                require_pynacl_sealed_box()
            self.assertEqual(cm_req.exception.code, "missing_secure_crypto_dependency")

            with self.assertRaises(NeonSetupValidationError) as cm_run:
                run_neon_collector_setup(
                    owner_dsn_raw=FAKE_OWNER_DIRECT_DSN,
                    confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                    connect_fn=lambda _d: (db_calls.__setitem__(0, db_calls[0] + 1), _FakeConn())[1],
                    github_token_fn=lambda: "ghp_should_not_be_used_123456",
                    github_http_fn=lambda *a, **kw: (gh_calls.__setitem__(0, gh_calls[0] + 1), (200, {}))[1],
                )
            self.assertEqual(cm_run.exception.code, "missing_secure_crypto_dependency")
            self.assertEqual(db_calls[0], 0)
            self.assertEqual(gh_calls[0], 0)

    def test_invalid_github_public_key_and_encryption_failure_rejected_safely(self) -> None:
        """P1 BLOCKER 1：不合法 Base64／非 32-byte GitHub 公鑰與加密例外必 Fail-Closed 且不洩漏明文。"""
        for bad_key in ("", "   ", "not!!valid!!base64", base64.b64encode(b"too_short_16byte").decode("ascii"), base64.b64encode(b"x" * 64).decode("ascii")):
            with self.subTest(bad_key=bad_key[:16]):
                with self.assertRaises(NeonSetupValidationError) as cm:
                    decode_and_validate_github_public_key(bad_key)
                self.assertEqual(cm.exception.code, "github_public_key_invalid")

        # 模擬 PyNaCl 加密內部失敗 -> 固定錯誤碼 secret_encryption_failed，絕不洩漏明文或內部例外細節
        with mock.patch.dict(sys.modules, _make_stub_nacl_modules(fail_encrypt=True)):
            secret_val = "SuperSecretCollectorDsn_DoNotLeak"
            with self.assertRaises(NeonSetupValidationError) as cm_enc:
                encrypt_secret_with_pynacl(secret_val, FAKE_32B_PK_B64)
            self.assertEqual(cm_enc.exception.code, "secret_encryption_failed")
            self.assertNotIn(secret_val, str(cm_enc.exception))
            self.assertNotIn("simulated_libsodium", str(cm_enc.exception))

        # 預檢階段收到無效 GitHub 公鑰 -> 不得觸發任何 DB 連線或 ALTER ROLE
        db_calls = [0]
        with mock.patch.dict(sys.modules, _make_stub_nacl_modules()):
            with self.assertRaises(NeonSetupValidationError) as cm_bad_pk:
                run_neon_collector_setup(
                    owner_dsn_raw=FAKE_OWNER_DIRECT_DSN,
                    confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                    connect_fn=lambda _d: (db_calls.__setitem__(0, db_calls[0] + 1), _FakeConn())[1],
                    github_token_fn=lambda: "ghp_testtoken1234567890",
                    github_http_fn=lambda m, u, **kw: (200, {"key_id": "k1", "key": "not_base64!!"}),
                )
            self.assertEqual(cm_bad_pk.exception.code, "github_public_key_invalid")
            self.assertEqual(db_calls[0], 0)

    @unittest.skipUnless(HAS_REAL_PYNACL, "PyNaCl 未安裝於目前執行環境（於 postgres-store-tests CI 及本機 requirements-g3-setup.txt 執行）")
    def test_real_pynacl_sealed_box_roundtrip_against_github_public_key_format(self) -> None:
        """P1 BLOCKER 1：使用真實 PyNaCl / libsodium SealedBox 驗證 GitHub 32-byte Base64 公鑰格式加密解密往返。"""
        from nacl.public import PrivateKey, SealedBox  # type: ignore[import-not-found]

        recip_sk = PrivateKey.generate()
        gh_pk_b64 = base64.b64encode(bytes(recip_sk.public_key)).decode("ascii")
        sample_dsn = f"postgresql://airguard_collector:TestRandom43CharPw_1234567890@{FAKE_DIRECT_HOST}/neondb?sslmode=require"

        encrypted_b64 = encrypt_secret_with_pynacl(sample_dsn, gh_pk_b64)
        decrypted = SealedBox(recip_sk).decrypt(base64.b64decode(encrypted_b64)).decode("utf-8")
        self.assertEqual(decrypted, sample_dsn)

    def test_isolated_g3_setup_requirements_never_pollutes_lite_production(self) -> None:
        """P1 BLOCKER 1：PyNaCl 僅鎖定於隔離 requirements-g3-setup.txt，絕不污染根目錄 Lite pyproject.toml 或 requirements.lock.txt。"""
        g3_req = (REPO_ROOT / "requirements-g3-setup.txt").read_text(encoding="utf-8")
        self.assertIn("PyNaCl==1.6.2", g3_req)
        self.assertIn("psycopg[binary]==3.3.6", g3_req)

        pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8").lower()
        lock_text = (REPO_ROOT / "requirements.lock.txt").read_text(encoding="utf-8").lower()
        self.assertNotIn("pynacl", pyproject_text)
        self.assertNotIn("pynacl", lock_text)


class TestW6RealMLG3NeonCollectorSetupNegativeMatrix(unittest.TestCase):
    def test_rejects_missing_endpoint_alias_wrong_endpoint_pooler_no_tls_wrong_db_and_wrong_role(self) -> None:
        """P1 BLOCKER 2：強制鎖定核准 Endpoint ID，拒絕缺端點、錯端點、別名主機、Pooler、無 TLS、非 Neon、錯資料庫與錯角色。"""
        cases = [
            # 缺／空白 expected_endpoint_id 不可略過
            (FAKE_OWNER_DIRECT_DSN, "expected_endpoint_id_required", "", APPROVED_NEON_DIRECT_HOST),
            (FAKE_OWNER_DIRECT_DSN, "expected_endpoint_id_required", "   ", APPROVED_NEON_DIRECT_HOST),
            # 無 sslmode（未明確啟用 TLS）與不安全 sslmode
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb", "insecure_tls_rejected", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=disable", "insecure_tls_rejected", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=allow", "insecure_tls_rejected", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=prefer", "insecure_tls_rejected", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            # Neon Pooler（含 c-17 與不含 c-17）皆必須拒絕
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_POOLER_HOST}/neondb?sslmode=require", "neon_pooler_disallowed_require_direct_tls", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_POOLER_NO_ROUTING_HOST}/neondb?sslmode=require", "neon_pooler_disallowed_require_direct_tls", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            # 非 Neon 主機、尾碼偽造與本機
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@db.example.com:5432/neondb?sslmode=require", "non_neon_host_rejected", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@127.0.0.1:5432/neondb?sslmode=require", "non_neon_host_rejected", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_SUFFIX_SPOOF_HOST}/neondb?sslmode=require", "non_neon_host_rejected", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            # 錯誤 Compute Endpoint ID
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_WRONG_EP_HOST}/neondb?sslmode=require", "unexpected_neon_endpoint_id", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            # 其他路由標籤（c-18／非數字 c-abc／缺 c-17）、其他 Region／Cloud 與別名主機皆拒絕
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_WRONG_ROUTING_HOST}/neondb?sslmode=require", "unexpected_neon_direct_host", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_MALFORMED_ROUTING_HOST}/neondb?sslmode=require", "unexpected_neon_direct_host", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_NO_ROUTING_HOST}/neondb?sslmode=require", "unexpected_neon_direct_host", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_WRONG_REGION_HOST}/neondb?sslmode=require", "unexpected_neon_direct_host", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_WRONG_CLOUD_HOST}/neondb?sslmode=require", "unexpected_neon_direct_host", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_ALIAS_HOST}/neondb?sslmode=require", "unexpected_neon_direct_host", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            # 缺漏或不匹配 expected_direct_host
            (FAKE_OWNER_DIRECT_DSN, "expected_direct_host_required", APPROVED_NEON_ENDPOINT_ID, ""),
            (FAKE_OWNER_DIRECT_DSN, "expected_direct_host_required", APPROVED_NEON_ENDPOINT_ID, FAKE_POOLER_HOST),
            (FAKE_OWNER_DIRECT_DSN, "expected_direct_host_endpoint_mismatch", APPROVED_NEON_ENDPOINT_ID, FAKE_WRONG_EP_HOST),
            # 錯誤資料庫名稱與擁有者角色
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/wrong_db?sslmode=require", "unexpected_database_name", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://airguard_collector:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=require", "unexpected_owner_role", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            (f"postgresql://postgres:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=require", "unexpected_owner_role", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
            # 缺密碼
            (f"postgresql://neondb_owner@{FAKE_DIRECT_HOST}/neondb?sslmode=require", "missing_owner_password", APPROVED_NEON_ENDPOINT_ID, APPROVED_NEON_DIRECT_HOST),
        ]
        for dsn, expected_code, ep_id, exp_host in cases:
            with self.subTest(expected_code=expected_code, ep_id=ep_id, exp_host=exp_host):
                with self.assertRaises(NeonSetupValidationError) as cm:
                    validate_neon_owner_direct_dsn(
                        dsn,
                        expected_endpoint_id=ep_id,
                        expected_direct_host=exp_host,
                    )
                self.assertEqual(cm.exception.code, expected_code)
                self.assertNotIn(FAKE_OWNER_PW, str(cm.exception))
                self.assertNotIn(FAKE_DIRECT_HOST, str(cm.exception))

        # 正例：核准真實 Neon c-17 Direct Host + Direct TLS + neondb_owner + neondb
        self.assertEqual(APPROVED_NEON_DIRECT_HOST, "ep-icy-credit-blhqoaeb.c-17.us-east-1.aws.neon.tech")
        hardened, meta = validate_neon_owner_direct_dsn(
            FAKE_OWNER_DIRECT_DSN,
            expected_endpoint_id=APPROVED_NEON_ENDPOINT_ID,
            expected_direct_host=APPROVED_NEON_DIRECT_HOST,
        )
        self.assertEqual(meta["connection_mode"], "neon_direct_tls")
        self.assertEqual(meta["endpoint_id_verified"], APPROVED_NEON_ENDPOINT_ID)
        self.assertEqual(meta["routing_label_verified"], "c-17")
        self.assertEqual(meta["region_cloud_verified"], "us-east-1.aws")
        self.assertTrue(meta["direct_host_exact_match"])
        self.assertTrue(meta["tls_required"])
        self.assertIn("sslmode=require", hardened)

        # build_collector_direct_dsn 同樣對真實 c-17 Direct Host 放行、對異常主機／Pooler／無 TLS 拒絕
        pw = generate_collector_password()
        coll_dsn = build_collector_direct_dsn(
            FAKE_OWNER_DIRECT_DSN,
            pw,
            expected_endpoint_id=APPROVED_NEON_ENDPOINT_ID,
            expected_direct_host=APPROVED_NEON_DIRECT_HOST,
        )
        self.assertIn(f"postgresql://airguard_collector:{pw}@{APPROVED_NEON_DIRECT_HOST}/neondb", coll_dsn)
        self.assertIn("sslmode=require", coll_dsn)
        for bad_dsn, exp_code in (
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_POOLER_HOST}/neondb?sslmode=require", "neon_pooler_disallowed_require_direct_tls"),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_WRONG_EP_HOST}/neondb?sslmode=require", "unexpected_neon_endpoint_id"),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_WRONG_ROUTING_HOST}/neondb?sslmode=require", "unexpected_neon_direct_host"),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_WRONG_REGION_HOST}/neondb?sslmode=require", "unexpected_neon_direct_host"),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_WRONG_CLOUD_HOST}/neondb?sslmode=require", "unexpected_neon_direct_host"),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_ALIAS_HOST}/neondb?sslmode=require", "unexpected_neon_direct_host"),
            (f"postgresql://neondb_owner:{FAKE_OWNER_PW}@{FAKE_DIRECT_HOST}/neondb?sslmode=disable", "insecure_tls_rejected"),
        ):
            with self.subTest(builder_bad=exp_code):
                with self.assertRaises(NeonSetupValidationError) as cm_b:
                    build_collector_direct_dsn(bad_dsn, pw)
                self.assertEqual(cm_b.exception.code, exp_code)

    def test_mandatory_neon_project_and_branch_gucs_reject_null_empty_and_mismatch(self) -> None:
        """P1 BLOCKER 2：neon.project_id 與 neon.branch_id GUC 缺失（NULL）、空字串、空白或不符時一律 Fail-Closed。"""
        for bad_proj, code in (
            (None, "missing_neon_project_id_guc"),
            ("", "missing_neon_project_id_guc"),
            ("   ", "missing_neon_project_id_guc"),
            ("other-project-999999", "neon_project_mismatch"),
        ):
            with self.subTest(bad_proj=bad_proj):
                with self.assertRaises(NeonSetupValidationError) as cm:
                    audit_neon_schema_and_roles(_FakeConn(neon_project_id=bad_proj))
                self.assertEqual(cm.exception.code, code)

        for bad_branch, code in (
            (None, "missing_neon_branch_id_guc"),
            ("", "missing_neon_branch_id_guc"),
            ("   ", "missing_neon_branch_id_guc"),
            ("br-wrong-branch-111", "neon_branch_mismatch"),
        ):
            with self.subTest(bad_branch=bad_branch):
                with self.assertRaises(NeonSetupValidationError) as cm:
                    audit_neon_schema_and_roles(_FakeConn(neon_branch_id=bad_branch))
                self.assertEqual(cm.exception.code, code)

        # 未核准之 project / branch / endpoint / repo 參數一律於連線前阻斷
        called = [0]
        for kwargs, exp_code in (
            ({"expected_project_id": "other-project-123456"}, "unapproved_neon_project_id"),
            ({"expected_branch_id": "br-other-branch-123"}, "unapproved_neon_branch_id"),
            ({"expected_endpoint_id": ""}, "expected_endpoint_id_required"),
            ({"expected_endpoint_id": "ep-other-compute-999"}, "unapproved_neon_endpoint_id"),
            ({"expected_direct_host": ""}, "expected_direct_host_required"),
            ({"expected_direct_host": FAKE_WRONG_ROUTING_HOST}, "unapproved_neon_direct_host"),
            ({"expected_direct_host": FAKE_NO_ROUTING_HOST}, "unapproved_neon_direct_host"),
            ({"github_repo": "attacker/evil-repo"}, "disallowed_github_repo"),
            ({"confirmed_project_id": "wrong-confirm-000"}, "project_id_confirmation_mismatch"),
        ):
            with self.subTest(exp_code=exp_code):
                params: dict[str, Any] = {
                    "owner_dsn_raw": FAKE_OWNER_DIRECT_DSN,
                    "confirmed_project_id": APPROVED_NEON_PROJECT_ID,
                    "connect_fn": lambda _d: (called.__setitem__(0, called[0] + 1), _FakeConn())[1],
                }
                params.update(kwargs)
                with self.assertRaises(NeonSetupValidationError) as cm:
                    run_neon_collector_setup(**params)
                self.assertEqual(cm.exception.code, exp_code)
        self.assertEqual(called[0], 0)

        # 表所有權錯誤、缺 Migration、缺角色與權限契約違反
        bad_owners = {t: ("airguard_migrator" if t == "hourly_pm25_observations" else EXPECTED_OWNER_ROLE) for t in EXPECTED_TABLES}
        with self.assertRaises(NeonSetupValidationError) as cm_own:
            audit_neon_schema_and_roles(_FakeConn(tables=bad_owners))
        self.assertEqual(cm_own.exception.code, "unexpected_table_owner")

        with self.assertRaises(NeonSetupValidationError) as cm_mig:
            audit_neon_schema_and_roles(_FakeConn(migrations=[]))
        self.assertEqual(cm_mig.exception.code, "missing_expected_migration")

        with self.assertRaises(NeonSetupValidationError) as cm_role:
            audit_neon_schema_and_roles(_FakeConn(roles=("airguard_collector",)))
        self.assertEqual(cm_role.exception.code, "missing_expected_roles")

        conn_coll_ddl = _FakeConn()
        conn_coll_ddl.privileges["airguard_collector"]["schema_create"] = True
        with self.assertRaises(NeonSetupValidationError) as cm_cp:
            audit_neon_schema_and_roles(conn_coll_ddl)
        self.assertEqual(cm_cp.exception.code, "collector_privilege_contract_violation")

        conn_ro_bad = _FakeConn()
        conn_ro_bad.privileges["airguard_api_reader"]["audit_select"] = True
        with self.assertRaises(NeonSetupValidationError) as cm_rp:
            audit_neon_schema_and_roles(conn_ro_bad)
        self.assertEqual(cm_rp.exception.code, "reader_privilege_contract_violation")

    def test_hard_locks_single_role_and_approved_github_destination(self) -> None:
        conn = _FakeConn()
        pw = generate_collector_password()
        self.assertGreaterEqual(len(pw), 43)

        for forbidden_role in ("airguard_migrator", "airguard_api_reader", "neondb_owner", "postgres"):
            with self.assertRaises(NeonSetupValidationError) as cm:
                rotate_collector_password_only(conn, new_password=pw, target_role=forbidden_role)
            self.assertEqual(cm.exception.code, "only_airguard_collector_role_allowed")
            with self.assertRaises(NeonSetupValidationError) as cm_rb:
                rollback_collector_password_to_null(conn, target_role=forbidden_role)
            self.assertEqual(cm_rb.exception.code, "only_airguard_collector_role_allowed")
            with self.assertRaises(NeonSetupValidationError) as cm2:
                build_collector_direct_dsn(FAKE_OWNER_DIRECT_DSN, pw, target_role=forbidden_role)
            self.assertEqual(cm2.exception.code, "only_airguard_collector_role_allowed")
        self.assertEqual(conn.executed, [])

        http_calls = [0]
        with mock.patch.dict(sys.modules, _make_stub_nacl_modules()):
            with self.assertRaises(NeonSetupValidationError) as cm_repo:
                fetch_github_secret_public_key(
                    repo="other-owner/other-repo",
                    github_token="ghp_testtoken1234567890",
                    http_fn=lambda *a, **kw: (http_calls.__setitem__(0, http_calls[0] + 1), (200, {}))[1],
                )
            self.assertEqual(cm_repo.exception.code, "disallowed_github_repo")

            with self.assertRaises(NeonSetupValidationError) as cm_sec:
                upsert_encrypted_github_secret(
                    repo=APPROVED_GITHUB_REPO,
                    secret_name="MOENV_API_KEY",
                    secret_value="dummy",
                    github_token="ghp_testtoken1234567890",
                    http_fn=lambda *a, **kw: (http_calls.__setitem__(0, http_calls[0] + 1), (200, {}))[1],
                )
            self.assertEqual(cm_sec.exception.code, "disallowed_github_secret_name")
        self.assertEqual(http_calls[0], 0)

        coll_dsn = build_collector_direct_dsn(FAKE_OWNER_DIRECT_DSN, pw)
        with self.assertRaises(NeonSetupValidationError) as cm_ddl:
            verify_collector_connection_and_ddl_blocked(
                coll_dsn,
                connect_fn=lambda _d: _FakeConn(session_user=TARGET_COLLECTOR_ROLE, block_ddl=False),
            )
        self.assertEqual(cm_ddl.exception.code, "collector_unexpectedly_allowed_ddl")

    def test_end_to_end_pynacl_orchestrator_and_safe_rollback_recovery_on_upload_failure(self) -> None:
        fake_gh_token = "ghp_UnitTestSecretToken_1234567890abcdef"
        fixed_coll_pw = "CollectorRandomPw_TestOnly_43Chars_12345678"

        # 1) 成功路徑（使用 PyNaCl stub 驗證端到端編排、單一 ALTER ROLE 與零洩漏）
        owner_conn = _FakeConn(session_user=EXPECTED_OWNER_ROLE)
        collector_conn = _FakeConn(session_user=TARGET_COLLECTOR_ROLE, block_ddl=True, obs_count=0)
        captured_put: dict[str, Any] = {}

        def _fake_connect(dsn: str) -> _FakeConn:
            if dsn.startswith("postgresql://neondb_owner:"):
                return owner_conn
            if dsn.startswith("postgresql://airguard_collector:"):
                return collector_conn
            raise AssertionError(f"Unexpected connection role: {dsn[:30]}")

        def _fake_gh_http(
            method: str,
            url: str,
            *,
            headers: Mapping[str, str],
            body: bytes | None = None,
        ) -> tuple[int, dict[str, Any]]:
            self.assertEqual(headers.get("Authorization"), f"Bearer {fake_gh_token}")
            self.assertIn(f"/repos/{APPROVED_GITHUB_REPO}/actions/secrets/", url)
            if method == "GET" and url.endswith("/actions/secrets/public-key"):
                return 200, {"key_id": "test-key-001", "key": FAKE_32B_PK_B64}
            if method == "PUT" and url.endswith(f"/actions/secrets/{TARGET_GITHUB_SECRET_NAME}"):
                captured_put["payload"] = json.loads((body or b"{}").decode("utf-8"))
                return 201, {}
            raise AssertionError(f"Unexpected HTTP call: {method} {url}")

        with mock.patch.dict(sys.modules, _make_stub_nacl_modules()):
            report = run_neon_collector_setup(
                owner_dsn_raw=FAKE_OWNER_DIRECT_DSN,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=_fake_connect,
                password_generator=lambda: fixed_coll_pw,
                github_token_fn=lambda: fake_gh_token,
                github_http_fn=_fake_gh_http,
            )

        self.assertTrue(report["ok"])
        self.assertTrue(report["collector_password_rotated"])
        self.assertEqual(report["target_role_modified"], TARGET_COLLECTOR_ROLE)
        self.assertFalse(report["other_roles_modified"])
        self.assertTrue(report["github_secret"]["encrypted_with_pynacl_sealed_box"])
        self.assertEqual(report["github_secret"]["github_repo"], APPROVED_GITHUB_REPO)
        self.assertEqual(len(owner_conn.mutating_sql), 1)
        self.assertIn("airguard_collector", owner_conn.mutating_sql[0])
        self.assertEqual(captured_put["payload"]["key_id"], "test-key-001")

        dumped = json.dumps(report, ensure_ascii=False)
        for forbidden in (FAKE_OWNER_PW, fixed_coll_pw, FAKE_DIRECT_HOST, fake_gh_token, "postgresql://"):
            self.assertNotIn(forbidden, dumped)

        # 2) 恢復／安全回滾路徑：密碼已輪替，但 GitHub Secret PUT 回 500 -> 自動復原 PASSWORD NULL 且回傳脫敏 recovery 資訊
        owner_conns_fail: list[_FakeConn] = []

        def _fake_connect_fail(dsn: str) -> _FakeConn:
            if dsn.startswith("postgresql://neondb_owner:"):
                c = _FakeConn(session_user=EXPECTED_OWNER_ROLE)
                owner_conns_fail.append(c)
                return c
            return _FakeConn(session_user=TARGET_COLLECTOR_ROLE, block_ddl=True)

        def _fake_gh_put_500(
            method: str,
            url: str,
            *,
            headers: Mapping[str, str],
            body: bytes | None = None,
        ) -> tuple[int, dict[str, Any]]:
            if method == "GET":
                return 200, {"key_id": "test-key-001", "key": FAKE_32B_PK_B64}
            return 500, {}

        with mock.patch.dict(sys.modules, _make_stub_nacl_modules()):
            with self.assertRaises(NeonSetupValidationError) as cm_rec:
                run_neon_collector_setup(
                    owner_dsn_raw=FAKE_OWNER_DIRECT_DSN,
                    confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                    connect_fn=_fake_connect_fail,
                    password_generator=lambda: fixed_coll_pw,
                    github_token_fn=lambda: fake_gh_token,
                    github_http_fn=_fake_gh_put_500,
                )
        self.assertEqual(cm_rec.exception.code, "github_secret_upload_failed")
        rec = cm_rec.exception.recovery
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertTrue(rec["password_rotated_before_failure"])
        self.assertTrue(rec["rollback_attempted"])
        self.assertTrue(rec["rollback_succeeded"])
        self.assertFalse(rec["remote_secret_confirmed"])
        # 驗證第二條 owner 連線確實執行了 ALTER ROLE "airguard_collector" WITH PASSWORD NULL
        self.assertEqual(len(owner_conns_fail), 2)
        self.assertTrue(any("password null" in s.lower() and "airguard_collector" in s.lower() for s in owner_conns_fail[1].mutating_sql))

        # 3) Dry-run 稽核模式：不需要 PyNaCl 亦不修改密碼、不呼叫 GitHub API
        dry_owner = _FakeConn(session_user=EXPECTED_OWNER_ROLE)
        with mock.patch.dict(sys.modules, {"nacl": None, "nacl.public": None}):
            dry_rep = run_neon_collector_setup(
                owner_dsn_raw=FAKE_OWNER_DIRECT_DSN,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                dry_run_audit_only=True,
                connect_fn=lambda _d: dry_owner,
            )
        self.assertEqual(dry_rep["mode"], "dry_run_audit_only")
        self.assertFalse(dry_rep["collector_password_rotated"])
        self.assertEqual(dry_owner.mutating_sql, [])

    def test_leak_detector_cli_redaction_no_custom_crypto_and_static_script_safety(self) -> None:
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

        # CLI 發生例外時絕不洩漏密碼／DSN／主機
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with (
            mock.patch("builtins.input", return_value=APPROVED_NEON_PROJECT_ID),
            mock.patch("getpass.getpass", return_value=FAKE_OWNER_DIRECT_DSN),
            mock.patch(
                "scripts.w6_realml_g3_neon_collector_setup._default_pg_connect",
                side_effect=RuntimeError(f"connection failed to {FAKE_OWNER_DIRECT_DSN}"),
            ),
            redirect_stdout(out_buf),
            redirect_stderr(err_buf),
        ):
            rc = setup_cli_main(["--dry-run-audit-only"])
        self.assertEqual(rc, 1)
        combined = out_buf.getvalue() + "\n" + err_buf.getvalue()
        self.assertIn("unexpected_error:RuntimeError", err_buf.getvalue())
        self.assertNotIn(FAKE_OWNER_PW, combined)
        self.assertNotIn(FAKE_DIRECT_HOST, combined)
        self.assertNotIn("postgresql://", combined)

        # CLI 禁止 --dsn / --github-repo 覆寫
        for bad_args in (["--dsn", FAKE_OWNER_DIRECT_DSN], ["--github-repo", "attacker/repo"]):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm_exit:
                    setup_cli_main(bad_args)
                self.assertEqual(cm_exit.exception.code, 2)

        # 靜態稽核：已徹底移除自製密碼學實作，且無任何真實憑證／連線字串
        script_text = (REPO_ROOT / "scripts" / "w6_realml_g3_neon_collector_setup.py").read_text(encoding="utf-8")
        for forbidden_crypto in ("_x25519_scalar_mult_pure", "_poly1305_mac_pure", "_salsa20_core", "_hsalsa20"):
            self.assertNotIn(forbidden_crypto, script_text)
        for pat in (
            r"\bnpg_[A-Za-z0-9_-]{6,}",
            r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{10,}",
            r"\bgithub_pat_[A-Za-z0-9_]{10,}",
            r"postgresql://",
        ):
            self.assertNotRegex(script_text, pat)


if __name__ == "__main__":
    unittest.main()
