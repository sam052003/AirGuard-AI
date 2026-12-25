"""W6c2b1｜可替換之 PostgreSQL 逐時 PM2.5 觀測持久化 Adapter（`w6c2.hourly_store.v1`）。

設計與安全邊界：
- 嚴格實作 `src/airguard/hourly_store.py::HourlyObservationStore` Protocol，與離線 `SQLiteHourlyObservationStore`
  共用 `_normalize_and_validate_store_record()`、`fuse_hourly_pm25_observations()` 與 `compute_freshness_sli_from_fused()`，
  確保 SQLite 與 PostgreSQL 具完全一致的欄位驗證、冪等 upsert、異值衝突保留、站點隔離、`as_of_utc` 防未來回放與新鮮度 SLI 契約。
- **延遲載入 `psycopg`**：模組頂層不 `import psycopg`，確保未安裝 `[postgres]` 的 Lite FastAPI／Vercel Preview 正常啟動與運作。
- **預設強制 TLS 與有限逾時**：非本機連線一律強制 `sslmode=require`（或更嚴格模式），並加上有界 `connect_timeout` 與 `statement_timeout`。
- **零憑證洩漏與安全降級**：任何連線／DSN 錯誤均包裝為 `HourlyStoreUnavailableError`（絕不含密碼或完整連線字串），由 API 層統一降級為 HTTP 503。
- **本階段未建立任何正式雲端資料庫**：僅於開發者本機或 GitHub Actions 暫時性 Postgres 容器測試。
"""
from __future__ import annotations

import hashlib
import math
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .hourly_store import (
    HOURLY_STORE_SCHEMA_VERSION,
    W3_FULL_LAG_LOOKBACK_SLOTS,
    HourlyStoreUnavailableError,
    _normalize_and_validate_store_record,
    compute_freshness_sli_from_fused,
    redact_database_url,
)
from .live_history import _parse_explicit_utc, fuse_hourly_pm25_observations
from .moenv import MAX_VALID_PM25_UG_M3, UTC, validate_max_valid_pm25, validate_station_id

POSTGRES_MIGRATION_VERSION = "0001_w6c2_hourly_store_v1"
ALLOWED_POSTGRES_SCHEMES = frozenset({"postgres", "postgresql"})
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
SECURE_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})
DEFAULT_CONNECT_TIMEOUT_SEC = 5
DEFAULT_STATEMENT_TIMEOUT_MS = 5000
DEFAULT_MAX_RETRIES = 2


def _import_psycopg() -> tuple[Any, Any]:
    """延遲載入 psycopg 與 dict_row，避免 Lite Runtime 缺少驅動時無法匯入本模組。"""
    try:
        import psycopg  # type: ignore[import-not-found]
        from psycopg.rows import dict_row  # type: ignore[import-not-found]
    except ImportError as exc:
        raise HourlyStoreUnavailableError(
            "hourly_store_driver_missing",
            "伺服器未安裝 PostgreSQL 驅動程式（psycopg），逐時持久資料庫已安全降級。",
        ) from exc
    return psycopg, dict_row


def _slot_advisory_lock_key(station_id: str, source_id: str, observed_at_utc: str) -> int:
    """為邏輯時槽 `(station_id, source_id, observed_at_utc)` 產生確定性 64-bit signed PostgreSQL advisory lock key。"""
    digest = hashlib.sha256(f"{station_id}|{source_id}|{observed_at_utc}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def validate_and_harden_postgres_dsn(
    dsn: str,
    *,
    allow_insecure_local: bool = False,
    connect_timeout_sec: int = DEFAULT_CONNECT_TIMEOUT_SEC,
) -> str:
    """驗證 PostgreSQL 連線字串格式、主機、埠號（1..65535）、非本機強制 TLS（sslmode>=require）與有限連線逾時。

    任何驗證失敗一律拋出不含原 DSN／密碼之 `HourlyStoreUnavailableError`。
    """
    if not isinstance(dsn, str) or not dsn.strip():
        raise HourlyStoreUnavailableError("hourly_store_invalid_dsn", "資料庫連線字串不可為空。")
    raw = dsn.strip()
    if any(ch in raw for ch in ("\r", "\n", "\x00")):
        raise HourlyStoreUnavailableError("hourly_store_invalid_dsn", "資料庫連線字串包含非法控制字元。")
    try:
        parsed = urlsplit(raw)
        scheme = (parsed.scheme or "").lower()
        raw_host = parsed.hostname
        raw_port = parsed.port
    except ValueError as exc:
        raise HourlyStoreUnavailableError("hourly_store_invalid_dsn", "資料庫連線字串格式或埠號不合法。") from None

    if scheme not in ALLOWED_POSTGRES_SCHEMES:
        raise HourlyStoreUnavailableError(
            "hourly_store_invalid_dsn",
            "僅支援 postgres:// 或 postgresql:// 連線協定。",
        )
    host = (raw_host or "").strip().lower()
    if not host or any(ch.isspace() for ch in host):
        raise HourlyStoreUnavailableError("hourly_store_invalid_dsn", "資料庫連線字串缺少有效主機位址。")
    if raw_port is not None and not (1 <= raw_port <= 65535):
        raise HourlyStoreUnavailableError("hourly_store_invalid_dsn", "資料庫連線埠號超出合法範圍（1..65535）。")
    if not parsed.path or parsed.path == "/":
        raise HourlyStoreUnavailableError("hourly_store_invalid_dsn", "資料庫連線字串缺少資料庫名稱。")

    if isinstance(connect_timeout_sec, bool) or not isinstance(connect_timeout_sec, int) or not (1 <= connect_timeout_sec <= 30):
        raise ValueError("connect_timeout_sec 必須為 1..30 的整數")

    try:
        query_pairs = dict(parse_qsl(parsed.query, keep_blank_values=False))
    except ValueError:
        raise HourlyStoreUnavailableError("hourly_store_invalid_dsn", "資料庫連線查詢參數格式不合法。") from None

    is_local = host in LOCAL_HOSTS
    sslmode = str(query_pairs.get("sslmode") or "").strip().lower()

    if not is_local:
        if not sslmode:
            query_pairs["sslmode"] = "require"
        elif sslmode not in SECURE_SSLMODES:
            raise HourlyStoreUnavailableError(
                "hourly_store_insecure_tls_rejected",
                "非本機 PostgreSQL 連線強制要求 TLS（sslmode 必須為 require／verify-ca／verify-full）。",
            )
    else:
        if sslmode and sslmode not in SECURE_SSLMODES and not allow_insecure_local:
            raise HourlyStoreUnavailableError(
                "hourly_store_insecure_tls_rejected",
                "未明確啟用本機測試模式（allow_insecure_local=True）時，禁止停用 TLS。",
            )
        if not sslmode and not allow_insecure_local:
            query_pairs["sslmode"] = "require"

    query_pairs.setdefault("connect_timeout", str(connect_timeout_sec))
    rebuilt_query = urlencode(query_pairs)
    try:
        return urlunsplit((scheme, parsed.netloc, parsed.path, rebuilt_query, ""))
    except ValueError:
        raise HourlyStoreUnavailableError("hourly_store_invalid_dsn", "無法重建合法資料庫連線字串。") from None


def classify_postgres_endpoint(dsn: str) -> dict[str, Any]:
    """唯讀判別 PostgreSQL 連線端點型態（本機／遠端 TLS／Neon Direct vs Pooler），絕不輸出帳密或完整主機字串。"""
    if not isinstance(dsn, str) or not dsn.strip():
        return {"valid": False, "is_local": False, "is_neon_host": False, "is_neon_pooler": False, "sslmode": None}
    try:
        parsed = urlsplit(dsn.strip())
        host = (parsed.hostname or "").strip().lower()
        _ = parsed.port
        query_pairs = dict(parse_qsl(parsed.query, keep_blank_values=False))
    except ValueError:
        return {"valid": False, "is_local": False, "is_neon_host": False, "is_neon_pooler": False, "sslmode": None}
    if not host:
        return {"valid": False, "is_local": False, "is_neon_host": False, "is_neon_pooler": False, "sslmode": None}
    is_local = host in LOCAL_HOSTS
    is_neon = host.endswith(".neon.tech") or ".neon.tech" in host
    is_neon_pooler = is_neon and ("-pooler." in host or "-pooler" in host.split(".")[0])
    sslmode = str(query_pairs.get("sslmode") or "").strip().lower() or None
    return {
        "valid": True,
        "is_local": is_local,
        "is_neon_host": is_neon,
        "is_neon_pooler": is_neon_pooler,
        "connection_mode": (
            "local"
            if is_local
            else ("neon_pooled_tls" if is_neon_pooler else ("neon_direct_tls" if is_neon else "remote_tls"))
        ),
        "sslmode": sslmode,
        "tls_required": (sslmode in SECURE_SSLMODES) if sslmode else (not is_local),
    }


POSTGRES_DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS hourly_store_schema_migrations (
        version TEXT PRIMARY KEY,
        applied_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS hourly_pm25_observations (
        arrival_seq BIGSERIAL PRIMARY KEY,
        station_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        observed_at_utc TEXT NOT NULL,
        published_at_utc TEXT,
        retrieved_at_utc TEXT NOT NULL,
        available_at_utc TEXT NOT NULL,
        quality_flag TEXT NOT NULL CHECK (quality_flag IN ('ok', 'missing', 'invalid')),
        value_ug_m3 DOUBLE PRECISION,
        unit TEXT NOT NULL,
        averaging_window TEXT NOT NULL CHECK (averaging_window = 'hourly'),
        payload_sha256 TEXT NOT NULL,
        ingest_version TEXT NOT NULL,
        ingested_at_utc TEXT NOT NULL,
        UNIQUE (station_id, source_id, observed_at_utc, payload_sha256)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_hourly_station_obs_avail
        ON hourly_pm25_observations (station_id, observed_at_utc, available_at_utc)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_hourly_source_obs
        ON hourly_pm25_observations (source_id, observed_at_utc)
    """,
    """
    CREATE TABLE IF NOT EXISTS hourly_ingest_audit (
        audit_id BIGSERIAL PRIMARY KEY,
        recorded_at_utc TEXT NOT NULL,
        ingest_version TEXT NOT NULL,
        station_id TEXT,
        source_id TEXT,
        observed_at_utc TEXT,
        action TEXT NOT NULL,
        reason TEXT,
        payload_sha256 TEXT
    )
    """,
)


class PostgresHourlyObservationStore:
    """PostgreSQL 逐時 PM2.5 持久化實作（相容 Neon／Supabase／本機／GitHub Actions Postgres 16）。

    特性：
    - 延遲初始化（`lazy_init=True` 時建構不立即連線，首次讀寫才套用冪等遷移並連線）。
    - 每次操作使用獨立短連線搭配有界重試與 `statement_timeout`，適合 Serverless 與多執行緒並行存取。
    - `upsert_observations()` 使用 `ON CONFLICT DO NOTHING RETURNING arrival_seq`，確保多寫入者並行寫入具原子冪等性。
    """

    def __init__(
        self,
        dsn: str,
        *,
        allow_insecure_local: bool = False,
        connect_timeout_sec: int = DEFAULT_CONNECT_TIMEOUT_SEC,
        statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_sec: float = 0.15,
        lazy_init: bool = False,
        auto_migrate: bool = True,
        connect_fn: Callable[..., Any] | None = None,
    ) -> None:
        if isinstance(statement_timeout_ms, bool) or not isinstance(statement_timeout_ms, int) or not (500 <= statement_timeout_ms <= 30000):
            raise ValueError("statement_timeout_ms 必須為 500..30000 的整數")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or not (0 <= max_retries <= 5):
            raise ValueError("max_retries 必須為 0..5 的整數")
        if isinstance(retry_backoff_sec, bool) or not isinstance(retry_backoff_sec, (int, float)) or not math.isfinite(float(retry_backoff_sec)) or float(retry_backoff_sec) < 0.0:
            raise ValueError("retry_backoff_sec 必須為非負有限數值")

        self._raw_redacted = redact_database_url(dsn)
        self._connect_timeout_sec = int(connect_timeout_sec)
        self._statement_timeout_ms = int(statement_timeout_ms)
        self._max_retries = int(max_retries)
        self._retry_backoff_sec = float(retry_backoff_sec)
        self._auto_migrate = bool(auto_migrate)
        self._connect_fn = connect_fn
        self._schema_lock = threading.Lock()
        self._schema_initialized = not self._auto_migrate
        self._closed = False
        self._init_error: HourlyStoreUnavailableError | None = None
        self._is_pooler = False

        try:
            self._dsn = validate_and_harden_postgres_dsn(
                dsn,
                allow_insecure_local=allow_insecure_local,
                connect_timeout_sec=self._connect_timeout_sec,
            )
            self._raw_redacted = redact_database_url(self._dsn)
            self._is_pooler = bool(classify_postgres_endpoint(self._dsn).get("is_neon_pooler"))
        except HourlyStoreUnavailableError as exc:
            if not lazy_init:
                raise
            self._dsn = ""
            self._init_error = exc

        if not lazy_init and self._auto_migrate:
            self.ensure_schema()

    def __repr__(self) -> str:
        return f"PostgresHourlyObservationStore(dsn={self._raw_redacted!r})"

    @property
    def redacted_dsn(self) -> str:
        return self._raw_redacted

    @property
    def init_error_reason(self) -> str | None:
        return self._init_error.reason if self._init_error is not None else None

    def close(self) -> None:
        self._closed = True

    def __enter__(self) -> PostgresHourlyObservationStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _open_connection(self) -> Any:
        if self._closed:
            raise HourlyStoreUnavailableError("hourly_store_closed", "逐時觀測持久資料庫連線已關閉。")
        if self._init_error is not None:
            raise self._init_error

        # Neon PgBouncer (-pooler) 交易連線池拒絕於 startup packet 帶入 `options=-c statement_timeout=...`
        # （會觸發 FATAL: unsupported startup parameter: statement_timeout）。
        # 因此絕不於 startup options 設定 statement_timeout，改由 `_run_with_connection()` 於交易內以
        # 交易作用域 `SELECT set_config('statement_timeout', %s, true)` 安全套用；
        # 並於 Neon Pooler 停用 client-side prepared statements (`prepare_threshold=None`) 防交易池衝突。
        connect_kwargs: dict[str, Any] = {
            "connect_timeout": self._connect_timeout_sec,
        }
        if self._is_pooler:
            connect_kwargs["prepare_threshold"] = None

        if self._connect_fn is not None:
            return self._connect_fn(self._dsn, **connect_kwargs)

        psycopg, dict_row = _import_psycopg()
        return psycopg.connect(
            self._dsn,
            row_factory=dict_row,
            **connect_kwargs,
        )

    def _run_with_connection(self, op: Callable[[Any], Any], *, transactional: bool = False) -> Any:
        """執行受有界重試與安全錯誤轉譯保護之資料庫操作（絕不洩露密碼／完整 DSN）。"""
        last_reason = "hourly_store_connection_failed"
        attempts = self._max_retries + 1
        timeout_setting = f"{self._statement_timeout_ms}ms"
        for attempt in range(attempts):
            conn = None
            try:
                conn = self._open_connection()
                # 無論讀寫一律以交易內 local set_config 套用 statement_timeout，
                # 確保 PgBouncer 交易連線池與直連 PostgreSQL 皆強制執行且不污染共享工作階段。
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT set_config('statement_timeout', %s, true)",
                            (timeout_setting,),
                        )
                    return op(conn)
            except HourlyStoreUnavailableError:
                raise
            except ValueError:
                raise
            except Exception as exc:
                cls_name = type(exc).__name__.lower()
                if "timeout" in cls_name or "querycanceled" in cls_name:
                    last_reason = "hourly_store_timeout"
                elif "operationalerror" in cls_name or "interfaceerror" in cls_name or isinstance(exc, OSError):
                    last_reason = "hourly_store_connection_failed"
                else:
                    last_reason = "hourly_store_query_failed"
                if attempt + 1 < attempts and last_reason in {"hourly_store_connection_failed", "hourly_store_timeout"}:
                    if self._retry_backoff_sec > 0:
                        time.sleep(self._retry_backoff_sec * (attempt + 1))
                    continue
                raise HourlyStoreUnavailableError(
                    last_reason,
                    f"PostgreSQL 逐時持久資料庫操作失敗（{last_reason}，已隱藏敏感連線細節）。",
                ) from None
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        raise HourlyStoreUnavailableError(last_reason)

    def ensure_schema(self) -> list[str]:
        """以冪等交易套用 `w6c2.hourly_store.v1` 資料表與索引遷移，並回傳已套用遷移版本清單。"""
        if self._schema_initialized:
            return [POSTGRES_MIGRATION_VERSION]
        with self._schema_lock:
            if self._schema_initialized:
                return [POSTGRES_MIGRATION_VERSION]
            now_iso = datetime.now(UTC).isoformat()

            def _apply(conn: Any) -> list[str]:
                with conn.cursor() as cur:
                    for ddl in POSTGRES_DDL_STATEMENTS:
                        cur.execute(ddl)
                    cur.execute(
                        """
                        INSERT INTO hourly_store_schema_migrations (version, applied_at_utc)
                        VALUES (%s, %s)
                        ON CONFLICT (version) DO NOTHING
                        """,
                        (POSTGRES_MIGRATION_VERSION, now_iso),
                    )
                    cur.execute("SELECT version FROM hourly_store_schema_migrations ORDER BY version ASC")
                    rows = cur.fetchall()
                return [str(r["version"]) if isinstance(r, Mapping) else str(r[0]) for r in rows]

            versions = self._run_with_connection(_apply, transactional=True)
            self._schema_initialized = True
            return versions

    def upsert_observations(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        ingest_version: str = HOURLY_STORE_SCHEMA_VERSION,
        max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    ) -> dict[str, Any]:
        max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)
        if self._auto_migrate:
            self.ensure_schema()
        now_iso = datetime.now(UTC).isoformat()

        # 先於交易外完成不可變欄位驗證，並彙整待鎖定之邏輯時槽集合（依固定順序上鎖，杜絕跨批次死鎖）
        validated_items: list[tuple[int, Any, dict[str, Any] | None, str | None]] = []
        unique_slots: set[tuple[str, str, str]] = set()
        for idx, raw_rec in enumerate(records):
            norm, err = _normalize_and_validate_store_record(raw_rec, max_pm25=max_pm25)
            validated_items.append((idx, raw_rec, norm, err))
            if err is None and norm is not None:
                unique_slots.add((norm["station_id"], norm["source_id"], norm["observed_at_utc"]))
        ordered_lock_keys = [
            _slot_advisory_lock_key(sid, src, obs_ts)
            for sid, src, obs_ts in sorted(unique_slots)
        ]

        def _op(conn: Any) -> dict[str, Any]:
            inserted = 0
            deduplicated = 0
            conflicting_redeliveries = 0
            rejected = 0
            rejection_reasons: list[dict[str, Any]] = []

            with conn.cursor() as cur:
                # 交易級邏輯時槽序列化鎖（pg_advisory_xact_lock）：
                # 確保兩筆並行交易對同一 (station_id, source_id, observed_at_utc) 寫入不同 SHA256 時，
                # 第二筆必然於第一筆提交後才判定槽位筆數並精確寫入 conflicting_redelivery_preserved 稽核。
                for lock_key in ordered_lock_keys:
                    cur.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key,))

                for idx, raw_rec, norm, err in validated_items:
                    if err is not None or norm is None:
                        rejected += 1
                        rejection_reasons.append({"index": idx, "reason": err or "invalid_record"})
                        cur.execute(
                            """
                            INSERT INTO hourly_ingest_audit
                                (recorded_at_utc, ingest_version, station_id, source_id, observed_at_utc, action, reason, payload_sha256)
                            VALUES (%s, %s, %s, %s, %s, 'rejected', %s, NULL)
                            """,
                            (
                                now_iso,
                                ingest_version,
                                str(raw_rec.get("station_id")) if isinstance(raw_rec, Mapping) and raw_rec.get("station_id") is not None else None,
                                str(raw_rec.get("source_id")) if isinstance(raw_rec, Mapping) and raw_rec.get("source_id") is not None else None,
                                str(raw_rec.get("observed_at_utc")) if isinstance(raw_rec, Mapping) and raw_rec.get("observed_at_utc") is not None else None,
                                err,
                            ),
                        )
                        continue

                    # 原子性冪等寫入：相同 (station_id, source_id, observed_at_utc, payload_sha256) 絕不重複插入
                    cur.execute(
                        """
                        INSERT INTO hourly_pm25_observations
                            (station_id, source_id, observed_at_utc, published_at_utc, retrieved_at_utc, available_at_utc,
                             quality_flag, value_ug_m3, unit, averaging_window, payload_sha256, ingest_version, ingested_at_utc)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (station_id, source_id, observed_at_utc, payload_sha256) DO NOTHING
                        RETURNING arrival_seq
                        """,
                        (
                            norm["station_id"],
                            norm["source_id"],
                            norm["observed_at_utc"],
                            norm["published_at_utc"],
                            norm["retrieved_at_utc"],
                            norm["available_at_utc"],
                            norm["quality_flag"],
                            norm["value_ug_m3"],
                            norm["unit"],
                            norm["averaging_window"],
                            norm["payload_sha256"],
                            ingest_version,
                            now_iso,
                        ),
                    )
                    inserted_row = cur.fetchone()
                    if inserted_row is None:
                        deduplicated += 1
                        cur.execute(
                            """
                            INSERT INTO hourly_ingest_audit
                                (recorded_at_utc, ingest_version, station_id, source_id, observed_at_utc, action, reason, payload_sha256)
                            VALUES (%s, %s, %s, %s, %s, 'deduplicated_idempotent', 'identical_payload_sha256', %s)
                            """,
                            (
                                now_iso,
                                ingest_version,
                                norm["station_id"],
                                norm["source_id"],
                                norm["observed_at_utc"],
                                norm["payload_sha256"],
                            ),
                        )
                        continue

                    cur.execute(
                        """
                        SELECT COUNT(1) AS cnt FROM hourly_pm25_observations
                        WHERE station_id = %s AND source_id = %s AND observed_at_utc = %s
                        """,
                        (norm["station_id"], norm["source_id"], norm["observed_at_utc"]),
                    )
                    cnt_row = cur.fetchone()
                    slot_cnt = int(cnt_row["cnt"]) if isinstance(cnt_row, Mapping) else int(cnt_row[0])
                    is_conflict_redelivery = slot_cnt > 1

                    inserted += 1
                    action = "conflicting_redelivery_preserved" if is_conflict_redelivery else "inserted"
                    if is_conflict_redelivery:
                        conflicting_redeliveries += 1
                    cur.execute(
                        """
                        INSERT INTO hourly_ingest_audit
                            (recorded_at_utc, ingest_version, station_id, source_id, observed_at_utc, action, reason, payload_sha256)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            now_iso,
                            ingest_version,
                            norm["station_id"],
                            norm["source_id"],
                            norm["observed_at_utc"],
                            action,
                            "different_payload_same_source_slot" if is_conflict_redelivery else None,
                            norm["payload_sha256"],
                        ),
                    )

            return {
                "schema_version": HOURLY_STORE_SCHEMA_VERSION,
                "ingest_version": ingest_version,
                "total_input": len(records),
                "inserted": inserted,
                "deduplicated": deduplicated,
                "conflicting_redeliveries": conflicting_redeliveries,
                "rejected": rejected,
                "rejection_reasons": rejection_reasons,
            }

        return self._run_with_connection(_op, transactional=True)

    def query_observations(
        self,
        station_id: str,
        *,
        start_at_utc: datetime,
        end_at_utc: datetime,
        as_of_utc: datetime | None = None,
        source_ids: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        sid = validate_station_id(station_id)
        start_dt = _parse_explicit_utc(start_at_utc, field_name="start_at_utc")
        end_dt = _parse_explicit_utc(end_at_utc, field_name="end_at_utc")
        as_of_dt = _parse_explicit_utc(as_of_utc, field_name="as_of_utc") if as_of_utc is not None else None
        if self._auto_migrate:
            self.ensure_schema()

        sql = """
            SELECT arrival_seq, station_id, source_id, observed_at_utc, published_at_utc,
                   retrieved_at_utc, available_at_utc, quality_flag, value_ug_m3,
                   unit, averaging_window, payload_sha256, ingest_version, ingested_at_utc
            FROM hourly_pm25_observations
            WHERE station_id = %s
              AND observed_at_utc >= %s
              AND observed_at_utc <= %s
        """
        params: list[Any] = [sid, start_dt.isoformat(), end_dt.isoformat()]
        if as_of_dt is not None:
            sql += " AND available_at_utc <= %s"
            params.append(as_of_dt.isoformat())
        if source_ids:
            clean_srcs = [str(s).strip() for s in source_ids if str(s).strip()]
            if clean_srcs:
                placeholders = ",".join("%s" for _ in clean_srcs)
                sql += f" AND source_id IN ({placeholders})"
                params.extend(clean_srcs)
        sql += " ORDER BY observed_at_utc ASC, arrival_seq ASC"

        def _op(conn: Any) -> list[dict[str, Any]]:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "arrival_seq": int(r["arrival_seq"]),
                        "station_id": str(r["station_id"]),
                        "source_id": str(r["source_id"]),
                        "pollutant": "PM2.5",
                        "observed_at_utc": str(r["observed_at_utc"]),
                        "published_at_utc": str(r["published_at_utc"]) if r["published_at_utc"] is not None else None,
                        "retrieved_at_utc": str(r["retrieved_at_utc"]),
                        "available_at_utc": str(r["available_at_utc"]),
                        "quality_flag": str(r["quality_flag"]),
                        "value_ug_m3": float(r["value_ug_m3"]) if r["value_ug_m3"] is not None else None,
                        "unit": str(r["unit"]),
                        "averaging_window": str(r["averaging_window"]),
                        "payload_sha256": str(r["payload_sha256"]),
                        "ingest_version": str(r["ingest_version"]),
                    }
                )
            return out

        return self._run_with_connection(_op, transactional=False)

    def get_fused_history(
        self,
        station_id: str,
        *,
        origin_at_utc: datetime,
        as_of_utc: datetime,
        hours: int = 48,
        on_conflict: str = "flag_invalid",
    ) -> dict[str, Any]:
        sid = validate_station_id(station_id)
        origin_dt = _parse_explicit_utc(origin_at_utc, field_name="origin_at_utc")
        as_of_dt = _parse_explicit_utc(as_of_utc, field_name="as_of_utc")
        lookback_hours = max(1, min(int(hours), W3_FULL_LAG_LOOKBACK_SLOTS))
        start_dt = origin_dt - timedelta(hours=lookback_hours - 1)

        raw_rows = self.query_observations(
            sid,
            start_at_utc=start_dt,
            end_at_utc=origin_dt,
            as_of_utc=as_of_dt,
        )
        return fuse_hourly_pm25_observations(
            station_id=sid,
            origin_at_utc=origin_dt,
            as_of_utc=as_of_dt,
            records=raw_rows,
            on_conflict=on_conflict,
            require_provenance_timestamp=True,
        )

    def compute_freshness_sli(
        self,
        station_id: str,
        *,
        as_of_utc: datetime,
        window_hours: int = 24,
    ) -> dict[str, Any]:
        sid = validate_station_id(station_id)
        as_of_dt = _parse_explicit_utc(as_of_utc, field_name="as_of_utc")
        origin_dt = as_of_dt.replace(minute=0, second=0, microsecond=0)
        win_h = max(1, min(int(window_hours), 168))

        fused = self.get_fused_history(
            sid,
            origin_at_utc=origin_dt,
            as_of_utc=as_of_dt,
            hours=win_h,
        )

        def _span(conn: Any) -> dict[str, Any] | None:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT MIN(observed_at_utc) AS min_ts, MAX(observed_at_utc) AS max_ts, COUNT(1) AS total_rows
                    FROM hourly_pm25_observations
                    WHERE station_id = %s AND available_at_utc <= %s
                    """,
                    (sid, as_of_dt.isoformat()),
                )
                return cur.fetchone()

        span_row = self._run_with_connection(_span, transactional=False)
        return compute_freshness_sli_from_fused(
            station_id=sid,
            as_of_dt=as_of_dt,
            origin_dt=origin_dt,
            window_hours=win_h,
            fused=fused,
            min_observed_at_utc=str(span_row["min_ts"]) if (span_row and span_row["min_ts"]) else None,
            max_observed_at_utc=str(span_row["max_ts"]) if (span_row and span_row["max_ts"]) else None,
            stored_rows_for_station=int(span_row["total_rows"]) if span_row else 0,
        )

    def prune_older_than(self, cutoff_utc: datetime) -> int:
        cutoff_dt = _parse_explicit_utc(cutoff_utc, field_name="cutoff_utc")
        if self._auto_migrate:
            self.ensure_schema()

        def _op(conn: Any) -> int:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM hourly_pm25_observations WHERE observed_at_utc < %s",
                    (cutoff_dt.isoformat(),),
                )
                return int(cur.rowcount or 0)

        return self._run_with_connection(_op, transactional=True)

    def prune_audit_older_than(self, cutoff_utc: datetime) -> int:
        cutoff_dt = _parse_explicit_utc(cutoff_utc, field_name="cutoff_utc")
        if self._auto_migrate:
            self.ensure_schema()

        def _op(conn: Any) -> int:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM hourly_ingest_audit WHERE recorded_at_utc < %s",
                    (cutoff_dt.isoformat(),),
                )
                return int(cur.rowcount or 0)

        return self._run_with_connection(_op, transactional=True)

    def get_audit_log(self, *, limit: int = 100) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 1000))
        if self._auto_migrate:
            self.ensure_schema()

        def _op(conn: Any) -> list[dict[str, Any]]:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT audit_id, recorded_at_utc, ingest_version, station_id, source_id,
                           observed_at_utc, action, reason, payload_sha256
                    FROM hourly_ingest_audit
                    ORDER BY audit_id DESC
                    LIMIT %s
                    """,
                    (lim,),
                )
                return [dict(r) for r in cur.fetchall()]

        return self._run_with_connection(_op, transactional=False)


def create_hourly_store_from_env(
    *,
    env: Mapping[str, str] | None = None,
    default_auto_migrate: bool = True,
) -> tuple[PostgresHourlyObservationStore | None, dict[str, Any]]:
    """從伺服器環境變數建立延遲連線之 PostgreSQL 儲存（未設定時回傳 None，絕不影響 Lite／Demo 模式）。

    僅讀取 `AIRGUARD_DATABASE_URL`（優先）或 `DATABASE_URL`；絕不自前端變數讀取，亦不回傳密碼。
    """
    env_map = os.environ if env is None else env
    raw_dsn = str(env_map.get("AIRGUARD_DATABASE_URL") or env_map.get("DATABASE_URL") or "").strip()
    if not raw_dsn:
        return None, {
            "configured": False,
            "backend": "none",
            "status": "not_configured",
        }

    allow_local = str(env_map.get("AIRGUARD_POSTGRES_ALLOW_INSECURE_LOCAL") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    raw_auto_mig = str(env_map.get("AIRGUARD_POSTGRES_AUTO_MIGRATE") or "").strip().lower()
    # 正式唯讀／最小權限 API 角色可設 AIRGUARD_POSTGRES_AUTO_MIGRATE=false（或由呼叫端傳入 default_auto_migrate=False）
    if raw_auto_mig in {"0", "false", "no"}:
        auto_migrate = False
    elif raw_auto_mig in {"1", "true", "yes"}:
        auto_migrate = True
    else:
        auto_migrate = bool(default_auto_migrate)

    ep_info = classify_postgres_endpoint(raw_dsn)
    store = PostgresHourlyObservationStore(
        raw_dsn,
        allow_insecure_local=allow_local,
        lazy_init=True,
        auto_migrate=auto_migrate,
    )
    if store.init_error_reason is not None:
        return store, {
            "configured": True,
            "backend": "postgres",
            "status": "invalid_config",
            "reason": store.init_error_reason,
            "connection_mode": ep_info.get("connection_mode"),
        }
    return store, {
        "configured": True,
        "backend": "postgres",
        "status": "configured_lazy",
        "connection_mode": ep_info.get("connection_mode"),
        "auto_migrate": auto_migrate,
    }
