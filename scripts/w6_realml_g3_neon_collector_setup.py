#!/usr/bin/env python3
"""W6-RealML-G3 Phase 2｜公開可審查之 Neon Collector 最小權限安全設定工具。

嚴格安全與隔離契約：
1. 不含任何真實密碼、DSN、API Key、Token 或主機資訊，且不提供 `--dsn`/`--password`/`--token` 命令列參數。
2. 僅接受透過遮罩輸入（`getpass.getpass`）提供之 Neon Direct TLS `neondb_owner` 連線字串：
   - 明確拒絕非 Neon 主機、本機位址、`-pooler` 連線池主機、省略或非加密 `sslmode`（僅允許 `require`/`verify-ca`/`verify-full`）、
     錯誤資料庫名稱與錯誤擁有者角色。
   - 連線後先執行唯讀稽核：驗證專案 ID／分支 ID（若伺服器回報）、三張資料表存在且均由 `neondb_owner` 擁有、
     Migration `0001_w6c2_hourly_store_v1` 已套用、三組角色存在且符合最小權限邊界。**絕不重建資料表或更改所有權**。
3. 角色密碼變更硬鎖定於 `airguard_collector`：
   - 使用密碼學安全隨機數產生器（`secrets.token_urlsafe(32)`，256-bit 熵、43 字元 URL-safe），僅在記憶體中處理。
   - 嚴格拒絕修改 `airguard_migrator`、`airguard_api_reader`、`neondb_owner` 或任何其他角色。
4. 驗證新建 `airguard_collector` Direct TLS 連線可正常查詢且 **DDL（`CREATE TABLE`）遭 PostgreSQL 拒絕**。
5. 僅透過 GitHub Actions Encrypted Secrets API（libsodium `crypto_box_seal`：Curve25519 + XSalsa20-Poly1305）
   將加密後之 Direct TLS DSN 寫入硬鎖定之 `AIRGUARD_COLLECTOR_DATABASE_URL`，並對輸出執行防洩漏二次掃描。
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import re
import secrets
import struct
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

SETUP_TOOL_SCHEMA_VERSION = "w6.realml_g3_neon_collector_setup.v1"
DEFAULT_GITHUB_REPO = "sam052003/AirGuard-AI"
TARGET_GITHUB_SECRET_NAME = "AIRGUARD_COLLECTOR_DATABASE_URL"
TARGET_COLLECTOR_ROLE = "airguard_collector"
EXPECTED_OWNER_ROLE = "neondb_owner"
DEFAULT_EXPECTED_PROJECT_ID = "frosty-brook-48819243"
DEFAULT_EXPECTED_BRANCH_ID = "br-wispy-mud-blqmvv4e"
DEFAULT_EXPECTED_DATABASE = "neondb"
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
_SAFE_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_FORBIDDEN_OUTPUT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"postgres(?:ql)?://", re.IGNORECASE),
    re.compile(r"\bnpg_[A-Za-z0-9_-]{6,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{10,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}"),
    re.compile(r"\.neon\.tech\b", re.IGNORECASE),
)

# ---------------------------------------------------------------------------
# Pure-Python RFC 7748 (X25519) + RFC 8439 (Poly1305) + NaCl XSalsa20
# 優先使用 PyNaCl／cryptography，若環境未安裝則以標準函式庫精確執行 libsodium crypto_box_seal。
# ---------------------------------------------------------------------------
_SIGMA = b"expand 32-byte k"
_CURVE25519_P = (1 << 255) - 19
_CURVE25519_A24 = 121665


def _cswap(swap: int, x_2: int, x_3: int) -> tuple[int, int]:
    dummy = (-swap) & (x_2 ^ x_3)
    return x_2 ^ dummy, x_3 ^ dummy


def _x25519_scalar_mult_pure(scalar_bytes: bytes, u_bytes: bytes) -> bytes:
    """RFC 7748 Section 5 exact Curve25519 Montgomery ladder."""
    if len(scalar_bytes) != 32 or len(u_bytes) != 32:
        raise ValueError("x25519_invalid_key_length")
    k_ba = bytearray(scalar_bytes)
    k_ba[0] &= 248
    k_ba[31] &= 127
    k_ba[31] |= 64
    k = int.from_bytes(k_ba, "little")

    u_ba = bytearray(u_bytes)
    u_ba[31] &= 127
    u = int.from_bytes(u_ba, "little") % _CURVE25519_P

    x_1 = u
    x_2, z_2 = 1, 0
    x_3, z_3 = u, 1
    swap = 0
    p = _CURVE25519_P

    for t in range(254, -1, -1):
        k_t = (k >> t) & 1
        swap ^= k_t
        x_2, x_3 = _cswap(swap, x_2, x_3)
        z_2, z_3 = _cswap(swap, z_2, z_3)
        swap = k_t

        a = (x_2 + z_2) % p
        aa = (a * a) % p
        b = (x_2 - z_2) % p
        bb = (b * b) % p
        e = (aa - bb) % p
        c = (x_3 + z_3) % p
        d = (x_3 - z_3) % p
        da = (d * a) % p
        cb = (c * b) % p
        x_3 = pow(da + cb, 2, p)
        z_3 = (x_1 * pow(da - cb, 2, p)) % p
        x_2 = (aa * bb) % p
        z_2 = (e * (aa + _CURVE25519_A24 * e)) % p

    x_2, x_3 = _cswap(swap, x_2, x_3)
    z_2, z_3 = _cswap(swap, z_2, z_3)
    res = (x_2 * pow(z_2, p - 2, p)) % p
    return res.to_bytes(32, "little")


def _x25519_public_from_private_pure(sk_bytes: bytes) -> bytes:
    basepoint = bytes([9]) + bytes(31)
    return _x25519_scalar_mult_pure(sk_bytes, basepoint)


def _poly1305_mac_pure(key32: bytes, msg: bytes) -> bytes:
    """RFC 8439 Section 2.5 exact Poly1305 one-time authenticator."""
    if len(key32) != 32:
        raise ValueError("poly1305_invalid_key_length")
    r_int = int.from_bytes(key32[:16], "little") & 0x0FFFFFFC0FFFFFFC0FFFFFFC0FFFFFFF
    s_int = int.from_bytes(key32[16:32], "little")
    p = (1 << 130) - 5
    acc = 0
    for i in range(0, len(msg), 16):
        block = msg[i : i + 16]
        n = int.from_bytes(block + b"\x01", "little")
        acc = ((acc + n) * r_int) % p
    return ((acc + s_int) & ((1 << 128) - 1)).to_bytes(16, "little")


def _rotl32(v: int, c: int) -> int:
    return ((v << c) & 0xFFFFFFFF) | (v >> (32 - c))


def _salsa20_core(in16: list[int], *, add_input: bool) -> list[int]:
    x = list(in16)
    for _ in range(10):
        x[4] ^= _rotl32((x[0] + x[12]) & 0xFFFFFFFF, 7)
        x[8] ^= _rotl32((x[4] + x[0]) & 0xFFFFFFFF, 9)
        x[12] ^= _rotl32((x[8] + x[4]) & 0xFFFFFFFF, 13)
        x[0] ^= _rotl32((x[12] + x[8]) & 0xFFFFFFFF, 18)

        x[9] ^= _rotl32((x[5] + x[1]) & 0xFFFFFFFF, 7)
        x[13] ^= _rotl32((x[9] + x[5]) & 0xFFFFFFFF, 9)
        x[1] ^= _rotl32((x[13] + x[9]) & 0xFFFFFFFF, 13)
        x[5] ^= _rotl32((x[1] + x[13]) & 0xFFFFFFFF, 18)

        x[14] ^= _rotl32((x[10] + x[6]) & 0xFFFFFFFF, 7)
        x[2] ^= _rotl32((x[14] + x[10]) & 0xFFFFFFFF, 9)
        x[6] ^= _rotl32((x[2] + x[14]) & 0xFFFFFFFF, 13)
        x[10] ^= _rotl32((x[6] + x[2]) & 0xFFFFFFFF, 18)

        x[3] ^= _rotl32((x[15] + x[11]) & 0xFFFFFFFF, 7)
        x[7] ^= _rotl32((x[3] + x[15]) & 0xFFFFFFFF, 9)
        x[11] ^= _rotl32((x[7] + x[3]) & 0xFFFFFFFF, 13)
        x[15] ^= _rotl32((x[11] + x[7]) & 0xFFFFFFFF, 18)

        x[1] ^= _rotl32((x[0] + x[3]) & 0xFFFFFFFF, 7)
        x[2] ^= _rotl32((x[1] + x[0]) & 0xFFFFFFFF, 9)
        x[3] ^= _rotl32((x[2] + x[1]) & 0xFFFFFFFF, 13)
        x[0] ^= _rotl32((x[3] + x[2]) & 0xFFFFFFFF, 18)

        x[6] ^= _rotl32((x[5] + x[4]) & 0xFFFFFFFF, 7)
        x[7] ^= _rotl32((x[6] + x[5]) & 0xFFFFFFFF, 9)
        x[4] ^= _rotl32((x[7] + x[6]) & 0xFFFFFFFF, 13)
        x[5] ^= _rotl32((x[4] + x[7]) & 0xFFFFFFFF, 18)

        x[11] ^= _rotl32((x[10] + x[9]) & 0xFFFFFFFF, 7)
        x[8] ^= _rotl32((x[11] + x[10]) & 0xFFFFFFFF, 9)
        x[9] ^= _rotl32((x[8] + x[11]) & 0xFFFFFFFF, 13)
        x[10] ^= _rotl32((x[9] + x[8]) & 0xFFFFFFFF, 18)

        x[12] ^= _rotl32((x[15] + x[14]) & 0xFFFFFFFF, 7)
        x[13] ^= _rotl32((x[12] + x[15]) & 0xFFFFFFFF, 9)
        x[14] ^= _rotl32((x[13] + x[12]) & 0xFFFFFFFF, 13)
        x[15] ^= _rotl32((x[14] + x[13]) & 0xFFFFFFFF, 18)

    if add_input:
        return [(x[i] + in16[i]) & 0xFFFFFFFF for i in range(16)]
    return x


def _hsalsa20(key: bytes, nonce16: bytes) -> bytes:
    if len(key) != 32 or len(nonce16) != 16:
        raise ValueError("hsalsa20_invalid_input_length")
    c = struct.unpack("<4I", _SIGMA)
    k = struct.unpack("<8I", key)
    n = struct.unpack("<4I", nonce16)
    state = [
        c[0], k[0], k[1], k[2],
        k[3], c[1], n[0], n[1],
        n[2], n[3], c[2], k[4],
        k[5], k[6], k[7], c[3],
    ]
    out = _salsa20_core(state, add_input=False)
    return struct.pack("<8I", out[0], out[5], out[10], out[15], out[6], out[7], out[8], out[9])


def _salsa20_stream(key: bytes, nonce8: bytes, length: int) -> bytes:
    if len(key) != 32 or len(nonce8) != 8:
        raise ValueError("salsa20_invalid_input_length")
    c = struct.unpack("<4I", _SIGMA)
    k = struct.unpack("<8I", key)
    n0, n1 = struct.unpack("<2I", nonce8)
    out = bytearray()
    counter = 0
    while len(out) < length:
        state = [
            c[0], k[0], k[1], k[2],
            k[3], c[1], n0, n1,
            counter & 0xFFFFFFFF, (counter >> 32) & 0xFFFFFFFF, c[2], k[4],
            k[5], k[6], k[7], c[3],
        ]
        out.extend(struct.pack("<16I", *_salsa20_core(state, add_input=True)))
        counter += 1
    return bytes(out[:length])


def _xsalsa20_poly1305_encrypt(plaintext: bytes, nonce24: bytes, key32: bytes) -> bytes:
    subkey = _hsalsa20(key32, nonce24[:16])
    stream = _salsa20_stream(subkey, nonce24[16:], 32 + len(plaintext))
    poly_key = stream[:32]
    cipher = bytes(a ^ b for a, b in zip(plaintext, stream[32:]))
    try:
        from cryptography.hazmat.primitives.poly1305 import Poly1305  # type: ignore[import-not-found]

        tag = Poly1305.generate_tag(poly_key, cipher)
    except ImportError:
        tag = _poly1305_mac_pure(poly_key, cipher)
    return tag + cipher


def _xsalsa20_poly1305_decrypt(boxed: bytes, nonce24: bytes, key32: bytes) -> bytes:
    if len(boxed) < 16:
        raise ValueError("ciphertext_too_short")
    subkey = _hsalsa20(key32, nonce24[:16])
    tag = boxed[:16]
    cipher = boxed[16:]
    stream = _salsa20_stream(subkey, nonce24[16:], 32 + len(cipher))
    poly_key = stream[:32]
    expected_tag = _poly1305_mac_pure(poly_key, cipher)
    if not secrets.compare_digest(tag, expected_tag):
        raise ValueError("poly1305_mac_verification_failed")
    return bytes(a ^ b for a, b in zip(cipher, stream[32:]))


def crypto_box_seal(plaintext: bytes, recipient_pk_bytes: bytes, *, force_pure_python: bool = False) -> bytes:
    """使用 libsodium `crypto_box_seal` 規格加密 GitHub Actions Secret（ephemeral_pk || tag || ciphertext）。"""
    if len(recipient_pk_bytes) != 32:
        raise ValueError("recipient_public_key_must_be_32_bytes")
    if not force_pure_python:
        try:
            from nacl.public import PublicKey, SealedBox  # type: ignore[import-not-found]

            return bytes(SealedBox(PublicKey(recipient_pk_bytes)).encrypt(plaintext))
        except ImportError:
            pass
        try:
            from cryptography.hazmat.primitives.asymmetric.x25519 import (  # type: ignore[import-not-found]
                X25519PrivateKey,
                X25519PublicKey,
            )
            from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # type: ignore[import-not-found]

            eph_sk = X25519PrivateKey.generate()
            eph_pk = eph_sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
            shared = eph_sk.exchange(X25519PublicKey.from_public_bytes(recipient_pk_bytes))
            box_key = _hsalsa20(shared, b"\x00" * 16)
            nonce = hashlib.blake2b(eph_pk + recipient_pk_bytes, digest_size=24).digest()
            return eph_pk + _xsalsa20_poly1305_encrypt(plaintext, nonce, box_key)
        except ImportError:
            pass

    eph_sk_bytes = secrets.token_bytes(32)
    eph_pk_bytes = _x25519_public_from_private_pure(eph_sk_bytes)
    shared = _x25519_scalar_mult_pure(eph_sk_bytes, recipient_pk_bytes)
    box_key = _hsalsa20(shared, b"\x00" * 16)
    nonce = hashlib.blake2b(eph_pk_bytes + recipient_pk_bytes, digest_size=24).digest()
    return eph_pk_bytes + _xsalsa20_poly1305_encrypt(plaintext, nonce, box_key)


def crypto_box_seal_open(sealed: bytes, recipient_sk_bytes: bytes) -> bytes:
    """解密 `crypto_box_seal` 密文（僅供自動化單元測試驗證端到端加密正確性）。"""
    if len(sealed) < 48 or len(recipient_sk_bytes) != 32:
        raise ValueError("invalid_sealed_box_input")
    eph_pk_bytes = sealed[:32]
    recip_pk_bytes = _x25519_public_from_private_pure(recipient_sk_bytes)
    shared = _x25519_scalar_mult_pure(recipient_sk_bytes, eph_pk_bytes)
    box_key = _hsalsa20(shared, b"\x00" * 16)
    nonce = hashlib.blake2b(eph_pk_bytes + recip_pk_bytes, digest_size=24).digest()
    return _xsalsa20_poly1305_decrypt(sealed[32:], nonce, box_key)


# ---------------------------------------------------------------------------
# Fail-closed validation, audit, single-role rotation & encrypted GitHub Secret upload
# ---------------------------------------------------------------------------
class NeonSetupValidationError(ValueError):
    """安全檢查失敗例外；只攜帶固定安全錯誤碼，絕不包含密碼、DSN、主機名或 Token。"""

    def __init__(self, code: str) -> None:
        self.code = str(code or "neon_setup_validation_failed")
        super().__init__(self.code)


def generate_collector_password(num_bytes: int = 32) -> str:
    """使用 CSPRNG 產生 URL-safe 高熵隨機密碼（預設 32 bytes -> 43 字元、256-bit 熵）。"""
    if isinstance(num_bytes, bool) or not isinstance(num_bytes, int) or num_bytes < 24:
        raise NeonSetupValidationError("password_entropy_too_low")
    pw = secrets.token_urlsafe(num_bytes)
    if len(pw) < MIN_COLLECTOR_PASSWORD_LEN:
        raise NeonSetupValidationError("password_length_too_short")
    return pw


def validate_neon_owner_direct_dsn(
    raw_dsn: str,
    *,
    expected_database: str = DEFAULT_EXPECTED_DATABASE,
    expected_owner_role: str = EXPECTED_OWNER_ROLE,
    expected_endpoint_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """嚴格驗證 Neon Owner Direct TLS 連線字串：拒絕無 TLS、Pooler、非 Neon、錯誤資料庫與錯誤角色。"""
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

    # 明確強制原始連線字串即具備安全 sslmode（拒絕省略 sslmode 或 disable/allow/prefer）
    raw_sslmode = str(query_pairs.get("sslmode") or "").strip().lower()
    if raw_sslmode not in SECURE_SSLMODES:
        raise NeonSetupValidationError("insecure_tls_rejected")

    try:
        hardened = validate_and_harden_postgres_dsn(cleaned, allow_insecure_local=False)
    except HourlyStoreUnavailableError as exc:
        raise NeonSetupValidationError(exc.reason) from None

    ep = classify_postgres_endpoint(hardened)
    if not ep.get("valid") or ep.get("is_local") or not ep.get("is_neon_host"):
        raise NeonSetupValidationError("non_neon_host_rejected")
    if ep.get("is_neon_pooler"):
        raise NeonSetupValidationError("neon_pooler_disallowed_require_direct_tls")
    if ep.get("connection_mode") != "neon_direct_tls" or not ep.get("tls_required"):
        raise NeonSetupValidationError("neon_direct_tls_required")

    db_name = parsed.path.lstrip("/")
    if db_name != expected_database:
        raise NeonSetupValidationError("unexpected_database_name")

    user_name = (parsed.username or "").strip()
    if user_name != expected_owner_role:
        raise NeonSetupValidationError("unexpected_owner_role")

    if not (parsed.password or "").strip():
        raise NeonSetupValidationError("missing_owner_password")

    if expected_endpoint_id:
        exp_ep = expected_endpoint_id.strip().lower()
        if not _SAFE_ID_RE.fullmatch(exp_ep) or not host.startswith(f"{exp_ep}."):
            raise NeonSetupValidationError("unexpected_neon_endpoint_id")

    return hardened, {
        "connection_mode": ep["connection_mode"],
        "tls_required": True,
        "is_neon_host": True,
        "is_neon_pooler": False,
        "database": db_name,
        "owner_role": user_name,
    }


def build_collector_direct_dsn(
    owner_dsn: str,
    collector_password: str,
    *,
    target_role: str = TARGET_COLLECTOR_ROLE,
    expected_database: str = DEFAULT_EXPECTED_DATABASE,
) -> str:
    """由已驗證的 Direct TLS Owner DSN 建立 `airguard_collector` Direct TLS DSN（拒絕他角與 Pooler）。"""
    if target_role != TARGET_COLLECTOR_ROLE:
        raise NeonSetupValidationError("only_airguard_collector_role_allowed")
    if (
        not isinstance(collector_password, str)
        or len(collector_password) < MIN_COLLECTOR_PASSWORD_LEN
        or any(ch.isspace() or ch in "@:/?#[]%" for ch in collector_password)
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
    if not host.endswith(".neon.tech"):
        raise NeonSetupValidationError("non_neon_host_rejected")
    if "-pooler." in host or "-pooler" in host.split(".")[0]:
        raise NeonSetupValidationError("neon_pooler_disallowed_require_direct_tls")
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
    expected_project_id: str = DEFAULT_EXPECTED_PROJECT_ID,
    expected_branch_id: str = DEFAULT_EXPECTED_BRANCH_ID,
    expected_database: str = DEFAULT_EXPECTED_DATABASE,
    expected_owner_role: str = EXPECTED_OWNER_ROLE,
) -> dict[str, Any]:
    """嚴格唯讀稽核：驗證 Neon 專案／分支／資料庫／資料表所有權／Migration 與三角色最小權限。"""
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

        srv_project = (ident.get("neon_project_id") or "").strip() or None
        srv_branch = (ident.get("neon_branch_id") or "").strip() or None
        if srv_project is not None and srv_project != expected_project_id:
            raise NeonSetupValidationError("neon_project_mismatch")
        if srv_branch is not None and srv_branch != expected_branch_id:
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

    # 驗證 collector 與 api_reader 嚴格遵守最小權限契約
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
        # 離線單元測試無 psycopg 時仍以白名單字面安全構造（已驗證不含空白與引號）
        stmt = f'ALTER ROLE "{TARGET_COLLECTOR_ROLE}" WITH LOGIN PASSWORD \'{new_password}\''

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


def upsert_encrypted_github_secret(
    *,
    repo: str,
    secret_name: str,
    secret_value: str,
    github_token: str,
    http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """透過 GitHub Actions Encrypted Secrets API 加密寫入硬鎖定之 `AIRGUARD_COLLECTOR_DATABASE_URL`。"""
    if secret_name != TARGET_GITHUB_SECRET_NAME:
        raise NeonSetupValidationError("disallowed_github_secret_name")
    if not _SAFE_REPO_RE.fullmatch((repo or "").strip()):
        raise NeonSetupValidationError("invalid_github_repo")
    if not (secret_value or "").strip():
        raise NeonSetupValidationError("empty_secret_value")
    if not (github_token or "").strip():
        raise NeonSetupValidationError("missing_github_token")

    caller = http_fn or _default_github_http
    hdr = {
        "Authorization": f"Bearer {github_token.strip()}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "AirGuard-G3-Neon-Collector-Setup",
    }
    c_pk, pk_data = caller(
        "GET",
        f"https://api.github.com/repos/{repo.strip()}/actions/secrets/public-key",
        headers=hdr,
        body=None,
    )
    if c_pk != 200 or not pk_data.get("key") or not pk_data.get("key_id"):
        raise NeonSetupValidationError("github_public_key_fetch_failed")

    try:
        pk_bytes = base64.b64decode(str(pk_data["key"]))
    except Exception:
        raise NeonSetupValidationError("github_public_key_invalid") from None

    sealed = crypto_box_seal(secret_value.encode("utf-8"), pk_bytes)
    payload = json.dumps(
        {
            "encrypted_value": base64.b64encode(sealed).decode("ascii"),
            "key_id": str(pk_data["key_id"]),
        }
    ).encode("utf-8")
    c_put, _ = caller(
        "PUT",
        f"https://api.github.com/repos/{repo.strip()}/actions/secrets/{secret_name}",
        headers=hdr,
        body=payload,
    )
    if c_put not in (201, 204):
        raise NeonSetupValidationError("github_secret_upload_failed")

    return {
        "github_repo": repo.strip(),
        "github_secret_uploaded": secret_name,
        "github_secret_http_status": c_put,
        "encrypted_with_libsodium_sealed_box": True,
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
        input="protocol=https\nhost=github.com\n\n",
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
    expected_project_id: str = DEFAULT_EXPECTED_PROJECT_ID,
    expected_branch_id: str = DEFAULT_EXPECTED_BRANCH_ID,
    expected_database: str = DEFAULT_EXPECTED_DATABASE,
    expected_owner_role: str = EXPECTED_OWNER_ROLE,
    expected_endpoint_id: str | None = None,
    github_repo: str = DEFAULT_GITHUB_REPO,
    dry_run_audit_only: bool = False,
    connect_fn: Callable[[str], Any] | None = None,
    password_generator: Callable[[], str] | None = None,
    github_token_fn: Callable[[], str] | None = None,
    github_http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """端到端安全編排：驗證輸入與專案確認 → 唯讀稽核 → 僅改 `airguard_collector` 密碼 → 驗證 Direct TLS＋拒 DDL → 加密上傳 Secret。"""
    if not _SAFE_ID_RE.fullmatch((expected_project_id or "").strip()):
        raise NeonSetupValidationError("invalid_expected_project_id")
    if not _SAFE_ID_RE.fullmatch((expected_branch_id or "").strip()):
        raise NeonSetupValidationError("invalid_expected_branch_id")
    if (confirmed_project_id or "").strip() != expected_project_id.strip():
        raise NeonSetupValidationError("project_id_confirmation_mismatch")

    owner_dsn, dsn_meta = validate_neon_owner_direct_dsn(
        owner_dsn_raw,
        expected_database=expected_database,
        expected_owner_role=expected_owner_role,
        expected_endpoint_id=expected_endpoint_id,
    )
    parsed_owner = urlsplit(owner_dsn)
    forbidden_vals: list[str] = [
        owner_dsn_raw.strip(),
        owner_dsn,
        (parsed_owner.password or "").strip(),
        (parsed_owner.hostname or "").strip(),
    ]

    connector = connect_fn or _default_pg_connect
    with connector(owner_dsn) as conn:
        audit = audit_neon_schema_and_roles(
            conn,
            expected_project_id=expected_project_id.strip(),
            expected_branch_id=expected_branch_id.strip(),
            expected_database=expected_database,
            expected_owner_role=expected_owner_role,
        )

        if dry_run_audit_only:
            report = {
                "schema_version": SETUP_TOOL_SCHEMA_VERSION,
                "ok": True,
                "mode": "dry_run_audit_only",
                "expected_project_id": expected_project_id.strip(),
                "expected_branch_id": expected_branch_id.strip(),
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

    collector_dsn = build_collector_direct_dsn(
        owner_dsn,
        collector_pw,
        target_role=TARGET_COLLECTOR_ROLE,
        expected_database=expected_database,
    )
    forbidden_vals.append(collector_dsn)

    collector_verify = verify_collector_connection_and_ddl_blocked(collector_dsn, connect_fn=connector)

    gh_tok = (github_token_fn or _load_github_token_from_git_credential)()
    forbidden_vals.append(gh_tok)
    gh_res = upsert_encrypted_github_secret(
        repo=github_repo,
        secret_name=TARGET_GITHUB_SECRET_NAME,
        secret_value=collector_dsn,
        github_token=gh_tok,
        http_fn=github_http_fn,
    )

    report = {
        "schema_version": SETUP_TOOL_SCHEMA_VERSION,
        "ok": True,
        "mode": "rotate_collector_and_upload_secret",
        "expected_project_id": expected_project_id.strip(),
        "expected_branch_id": expected_branch_id.strip(),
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
            "並以遮罩輸入僅更新 airguard_collector 密碼與加密上傳 AIRGUARD_COLLECTOR_DATABASE_URL"
        )
    )
    parser.add_argument("--expected-project-id", default=DEFAULT_EXPECTED_PROJECT_ID, help="預期 Neon Project ID")
    parser.add_argument("--expected-branch-id", default=DEFAULT_EXPECTED_BRANCH_ID, help="預期 Neon Branch ID")
    parser.add_argument("--expected-database", default=DEFAULT_EXPECTED_DATABASE, help="預期資料庫名稱（預設 neondb）")
    parser.add_argument("--expected-endpoint-id", default=None, help="選填：鎖定預期 Neon Direct Endpoint ID（ep-...）")
    parser.add_argument("--github-repo", default=DEFAULT_GITHUB_REPO, help="目標 GitHub 倉庫（owner/repo）")
    parser.add_argument(
        "--dry-run-audit-only",
        action="store_true",
        help="僅執行唯讀檢查，不變更 airguard_collector 密碼亦不上傳 GitHub Secret",
    )
    args = parser.parse_args(argv)

    print("AirGuard AI W6-RealML-G3｜Neon Collector 安全設定工具（遮罩輸入、零密碼輸出）")
    print(f"Expected Target: Project={args.expected_project_id} / Branch={args.expected_branch_id} / DB={args.expected_database}")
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
            github_repo=args.github_repo,
            dry_run_audit_only=bool(args.dry_run_audit_only),
        )
    except NeonSetupValidationError as exc:
        print(json.dumps({"ok": False, "error": exc.code, "secrets_or_dsn_printed": False}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    except Exception as exc:
        # 絕不將原始 psycopg／系統例外訊息印至終端或日誌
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
