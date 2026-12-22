"""W6c2a｜逐時 PM2.5 觀測持久化契約（`w6c2.hourly_store.v1`）與離線 SQLite Adapter。

設計與安全邊界：
- 定義可替換之 `HourlyObservationStore` Repository Protocol，供未來 W6c2b 經專案負責人核准後接軌受控雲端持久資料庫（如 Postgres）；
  同時提供 `SQLiteHourlyObservationStore` 作為本機與 CI 離線可重現實作。
- **嚴格限制**：本 SQLite Adapter 僅供離線驗證與本機開發使用，**絕不可將 Vercel `/tmp` 或 Serverless 行程記憶體當作 Production 持久資料庫**。
- 寫入前強制驗證所有欄位契約（測站 ID、官方來源白名單、PM2.5 單位與小時窗、QC 旗標與數值範圍、因果時間戳 `available_at_utc >= max(obs, pub, ret)`）；
  支援冪等 upsert（同內容重送去重不膨脹）、保留異值重送與多來源到達順序、站點嚴格隔離、`as_of_utc` 防未來回放、168h+ 留存清理、
  稽核紀錄（`hourly_ingest_audit`）與新鮮度／延遲／完整率 SLI 計算。
- 所有融合推論均直接重用 `src/airguard/live_history.py` 的 `fuse_hourly_pm25_observations()`，絕不另寫第二套衝突或品質規則。
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable
from urllib.parse import urlsplit, urlunsplit

from .live_history import (
    ALLOWED_PM25_POLLUTANTS,
    ALLOWED_QUALITY_FLAGS,
    TRUSTED_HOURLY_SOURCE_PRIORITY,
    _parse_explicit_utc,
    fuse_hourly_pm25_observations,
)
from .moenv import MAX_VALID_PM25_UG_M3, UTC, VALID_PM25_UNITS, validate_max_valid_pm25, validate_station_id

HOURLY_STORE_SCHEMA_VERSION = "w6c2.hourly_store.v1"
DEFAULT_RETENTION_HOURS = 168
W3_FULL_LAG_LOOKBACK_SLOTS = 169  # 涵蓋 [origin - 168h, origin] 含兩端點共 169 個整點時槽（支援 w3.features.v1 lag_168h）
DEFAULT_AUDIT_RETENTION_DAYS = 30
MIN_AUDIT_RETENTION_DAYS = 7
MIN_VALID_HISTORY_24H = 6
MAX_OBSERVATION_AGE_HOURS = 2
FRESHNESS_POLICY_ID = "wall_clock_lte_2h_and_origin_lte_2h_and_valid24h_gte_6"


class HourlyStoreUnavailableError(RuntimeError):
    """逐時持久資料庫無法連線、驅動缺失或設定無效；訊息絕不洩露連線密碼或完整 DSN。"""

    def __init__(self, reason: str, message: str | None = None) -> None:
        self.reason = str(reason or "hourly_store_unavailable")
        super().__init__(message or f"逐時觀測持久資料庫目前不可用（{self.reason}）")


def redact_database_url(dsn: str | None) -> str:
    """移除資料庫連線字串之帳號、密碼與查詢參數；對任意畸形字串皆保證不拋出例外且不洩露原值。"""
    if not dsn or not isinstance(dsn, str):
        return "<unset>"
    text = dsn.strip()
    if not text or any(ch in text for ch in ("\r", "\n", "\x00")):
        return "<invalid_dsn>"
    try:
        parsed = urlsplit(text)
        scheme = (parsed.scheme or "").lower()
        if not scheme:
            return "<invalid_dsn>"
        raw_host = parsed.hostname
        raw_port = parsed.port  # 非法埠號（如 :notaport 或超出範圍）於此處會拋出 ValueError
        if raw_port is not None and not (1 <= raw_port <= 65535):
            return "<invalid_dsn>"
        host = raw_host or "<unknown-host>"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = f":{raw_port}" if raw_port is not None else ""
        netloc = f"***@{host}{port}" if (parsed.username or parsed.password) else f"{host}{port}"
        path = parsed.path or ""
        return urlunsplit((scheme, netloc, path, "", ""))
    except ValueError:
        return "<invalid_dsn>"


def compute_freshness_sli_from_fused(
    *,
    station_id: str,
    as_of_dt: datetime,
    origin_dt: datetime,
    window_hours: int,
    fused: Mapping[str, Any],
    min_observed_at_utc: str | None,
    max_observed_at_utc: str | None,
    stored_rows_for_station: int,
) -> dict[str, Any]:
    """SQLite 與 PostgreSQL 共用之確定性新鮮度／延遲／完整率 SLI 計算（零雙重規則漂移）。"""
    obs = list(fused.get("observations") or [])
    ok_rows = [r for r in obs if r.get("quality_flag") == "ok" and r.get("value_ug_m3") is not None]
    missing_n = sum(1 for r in obs if r.get("quality_flag") == "missing")
    invalid_n = sum(1 for r in obs if r.get("quality_flag") == "invalid")

    latest_ok_dt: datetime | None = None
    if ok_rows:
        latest_ok_dt = max(_parse_explicit_utc(r["observed_at_utc"], field_name="observed_at_utc") for r in ok_rows)

    freshness_lag_h = (
        round((as_of_dt - latest_ok_dt).total_seconds() / 3600.0, 3)
        if latest_ok_dt is not None
        else None
    )
    origin_age_h = (
        int(round((origin_dt - latest_ok_dt).total_seconds() / 3600.0))
        if latest_ok_dt is not None
        else None
    )

    delays_h: list[float] = []
    for r in ok_rows:
        if r.get("available_at_utc"):
            o_dt = _parse_explicit_utc(r["observed_at_utc"], field_name="observed_at_utc")
            a_dt = _parse_explicit_utc(r["available_at_utc"], field_name="available_at_utc")
            delays_h.append(max(0.0, (a_dt - o_dt).total_seconds() / 3600.0))

    retention_span_h: float | None = None
    if min_observed_at_utc and max_observed_at_utc:
        min_d = _parse_explicit_utc(min_observed_at_utc, field_name="min_ts")
        max_d = _parse_explicit_utc(max_observed_at_utc, field_name="max_ts")
        retention_span_h = round((max_d - min_d).total_seconds() / 3600.0, 2)

    valid_24h = len(ok_rows)
    wall_clock_fresh = (
        freshness_lag_h is not None
        and 0.0 <= freshness_lag_h <= float(MAX_OBSERVATION_AGE_HOURS) + 1e-6
    )
    origin_slot_fresh = (
        origin_age_h is not None
        and 0 <= origin_age_h <= MAX_OBSERVATION_AGE_HOURS
    )
    eligible = bool(wall_clock_fresh and origin_slot_fresh and valid_24h >= MIN_VALID_HISTORY_24H)

    return {
        "schema_version": HOURLY_STORE_SCHEMA_VERSION,
        "freshness_policy": FRESHNESS_POLICY_ID,
        "station_id": station_id,
        "as_of_utc": as_of_dt.isoformat(),
        "origin_at_utc": origin_dt.isoformat(),
        "window_hours": window_hours,
        "latest_valid_observed_at_utc": latest_ok_dt.isoformat() if latest_ok_dt is not None else None,
        "freshness_lag_hours": freshness_lag_h,
        "origin_observation_age_hours": origin_age_h,
        "wall_clock_fresh": wall_clock_fresh,
        "origin_slot_fresh": origin_slot_fresh,
        "availability_delay_hours_median": round(median(delays_h), 3) if delays_h else None,
        "valid_count": valid_24h,
        "missing_count": missing_n,
        "invalid_count": invalid_n,
        "completeness_ratio": round(valid_24h / window_hours, 4),
        "error_or_invalid_ratio": round(invalid_n / window_hours, 4),
        "conflict_count": len(fused.get("conflict_log") or []),
        "eligible_for_w3_ml": eligible,
        "retention_span_hours": retention_span_h,
        "stored_rows_for_station": int(stored_rows_for_station),
    }


@runtime_checkable
class HourlyObservationStore(Protocol):
    """可替換之逐時 PM2.5 觀測持久層介面（離線 SQLite／未來受控雲端 DB 共用）。"""

    def upsert_observations(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        ingest_version: str = HOURLY_STORE_SCHEMA_VERSION,
        max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    ) -> dict[str, Any]:
        ...

    def query_observations(
        self,
        station_id: str,
        *,
        start_at_utc: datetime,
        end_at_utc: datetime,
        as_of_utc: datetime | None = None,
        source_ids: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        ...

    def get_fused_history(
        self,
        station_id: str,
        *,
        origin_at_utc: datetime,
        as_of_utc: datetime,
        hours: int = 48,
        on_conflict: str = "flag_invalid",
    ) -> dict[str, Any]:
        ...

    def compute_freshness_sli(
        self,
        station_id: str,
        *,
        as_of_utc: datetime,
        window_hours: int = 24,
    ) -> dict[str, Any]:
        ...

    def prune_older_than(self, cutoff_utc: datetime) -> int:
        ...

    def prune_audit_older_than(self, cutoff_utc: datetime) -> int:
        ...

    def get_audit_log(self, *, limit: int = 100) -> list[dict[str, Any]]:
        ...


def _canonical_payload_sha256(row: Mapping[str, Any]) -> str:
    canonical = {
        "station_id": row["station_id"],
        "source_id": row["source_id"],
        "observed_at_utc": row["observed_at_utc"],
        "quality_flag": row["quality_flag"],
        "value_ug_m3": row["value_ug_m3"],
        "unit": row["unit"],
        "averaging_window": row["averaging_window"],
    }
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _normalize_and_validate_store_record(
    rec: Any,
    *,
    max_pm25: float | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """嚴格檢核單筆待寫入之逐時 PM2.5 觀測；不合法者回傳 (None, reason_code) 絕不寫入髒資料。"""
    if not isinstance(rec, Mapping):
        return None, "record_not_mapping"

    source_id = str(rec.get("source_id") or "").strip()
    if source_id not in TRUSTED_HOURLY_SOURCE_PRIORITY:
        return None, f"untrusted_source:{source_id or 'empty'}"

    try:
        sid = validate_station_id(str(rec.get("station_id") or ""))
    except ValueError:
        return None, "invalid_station_id"

    pollutant = str(rec.get("pollutant") or "PM2.5").strip()
    if pollutant not in ALLOWED_PM25_POLLUTANTS:
        return None, f"invalid_pollutant:{pollutant}"

    unit = str(rec.get("unit") or "μg/m³").strip()
    if unit not in VALID_PM25_UNITS:
        return None, f"invalid_unit:{unit}"

    avg_win = str(rec.get("averaging_window") or "hourly").strip().lower()
    if avg_win != "hourly":
        return None, f"invalid_averaging_window:{avg_win}"

    qflag = str(rec.get("quality_flag") or "").strip().lower()
    if qflag not in ALLOWED_QUALITY_FLAGS:
        return None, f"invalid_quality_flag:{qflag or 'empty'}"

    raw_val = rec.get("value_ug_m3")
    if qflag == "ok":
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            return None, "ok_value_not_numeric"
        fval = float(raw_val)
        if not math.isfinite(fval) or fval < 0.0 or (max_pm25 is not None and fval > max_pm25):
            return None, "ok_value_out_of_bounds"
        val_out: float | None = round(fval, 4)
    else:
        if raw_val is not None:
            return None, f"{qflag}_must_have_null_value"
        val_out = None

    try:
        obs_dt = _parse_explicit_utc(rec.get("observed_at_utc"), field_name="observed_at_utc")
    except ValueError:
        return None, "invalid_observed_at_utc"
    if obs_dt.minute != 0 or obs_dt.second != 0 or obs_dt.microsecond != 0:
        return None, "observed_at_not_hourly_slot"

    try:
        ret_dt = _parse_explicit_utc(rec.get("retrieved_at_utc"), field_name="retrieved_at_utc")
    except ValueError:
        return None, "missing_or_invalid_retrieved_at_utc"

    pub_dt: datetime | None = None
    if rec.get("published_at_utc") is not None and str(rec.get("published_at_utc")).strip():
        try:
            pub_dt = _parse_explicit_utc(rec.get("published_at_utc"), field_name="published_at_utc")
        except ValueError:
            return None, "invalid_published_at_utc"

    # 嚴格因果單調性檢查（防止時間倒流或偽造提前可得時間）
    if pub_dt is not None and pub_dt < obs_dt:
        return None, "contradictory_provenance_timestamp"
    if ret_dt < obs_dt:
        return None, "contradictory_provenance_timestamp"

    min_causal_avail = max(dt for dt in (obs_dt, pub_dt, ret_dt) if dt is not None)
    if rec.get("available_at_utc") is not None and str(rec.get("available_at_utc")).strip():
        try:
            avail_dt = _parse_explicit_utc(rec.get("available_at_utc"), field_name="available_at_utc")
        except ValueError:
            return None, "invalid_available_at_utc"
        if avail_dt < min_causal_avail:
            return None, "contradictory_availability_timestamp"
    else:
        avail_dt = min_causal_avail

    norm = {
        "station_id": sid,
        "source_id": source_id,
        "observed_at_utc": obs_dt.isoformat(),
        "published_at_utc": pub_dt.isoformat() if pub_dt is not None else None,
        "retrieved_at_utc": ret_dt.isoformat(),
        "available_at_utc": avail_dt.isoformat(),
        "quality_flag": qflag,
        "value_ug_m3": val_out,
        "unit": "μg/m³",
        "averaging_window": "hourly",
    }
    norm["payload_sha256"] = _canonical_payload_sha256(norm)
    return norm, None


class SQLiteHourlyObservationStore:
    """本機／CI 離線可重現 SQLite 逐時 PM2.5 持久化儲存（不可用於 Vercel Production `/tmp`）。"""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> SQLiteHourlyObservationStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS hourly_pm25_observations (
                    arrival_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    station_id TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    observed_at_utc TEXT NOT NULL,
                    published_at_utc TEXT,
                    retrieved_at_utc TEXT NOT NULL,
                    available_at_utc TEXT NOT NULL,
                    quality_flag TEXT NOT NULL CHECK (quality_flag IN ('ok', 'missing', 'invalid')),
                    value_ug_m3 REAL,
                    unit TEXT NOT NULL,
                    averaging_window TEXT NOT NULL CHECK (averaging_window = 'hourly'),
                    payload_sha256 TEXT NOT NULL,
                    ingest_version TEXT NOT NULL,
                    ingested_at_utc TEXT NOT NULL,
                    UNIQUE (station_id, source_id, observed_at_utc, payload_sha256)
                );

                CREATE INDEX IF NOT EXISTS idx_hourly_station_obs_avail
                    ON hourly_pm25_observations (station_id, observed_at_utc, available_at_utc);

                CREATE INDEX IF NOT EXISTS idx_hourly_source_obs
                    ON hourly_pm25_observations (source_id, observed_at_utc);

                CREATE TABLE IF NOT EXISTS hourly_ingest_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at_utc TEXT NOT NULL,
                    ingest_version TEXT NOT NULL,
                    station_id TEXT,
                    source_id TEXT,
                    observed_at_utc TEXT,
                    action TEXT NOT NULL,
                    reason TEXT,
                    payload_sha256 TEXT
                );
                """
            )

    def upsert_observations(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        ingest_version: str = HOURLY_STORE_SCHEMA_VERSION,
        max_valid_pm25_ug_m3: float | None = MAX_VALID_PM25_UG_M3,
    ) -> dict[str, Any]:
        max_pm25 = validate_max_valid_pm25(max_valid_pm25_ug_m3)
        now_iso = datetime.now(UTC).isoformat()
        inserted = 0
        deduplicated = 0
        conflicting_redeliveries = 0
        rejected = 0
        rejection_reasons: list[dict[str, Any]] = []

        with self._conn:
            for idx, raw_rec in enumerate(records):
                norm, err = _normalize_and_validate_store_record(raw_rec, max_pm25=max_pm25)
                if err is not None or norm is None:
                    rejected += 1
                    rejection_reasons.append({"index": idx, "reason": err or "invalid_record"})
                    self._conn.execute(
                        """
                        INSERT INTO hourly_ingest_audit
                            (recorded_at_utc, ingest_version, station_id, source_id, observed_at_utc, action, reason, payload_sha256)
                        VALUES (?, ?, ?, ?, ?, 'rejected', ?, NULL)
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

                # 檢查是否為相同 payload 重送（冪等去重）
                same_row = self._conn.execute(
                    """
                    SELECT arrival_seq FROM hourly_pm25_observations
                    WHERE station_id = ? AND source_id = ? AND observed_at_utc = ? AND payload_sha256 = ?
                    """,
                    (norm["station_id"], norm["source_id"], norm["observed_at_utc"], norm["payload_sha256"]),
                ).fetchone()
                if same_row is not None:
                    deduplicated += 1
                    self._conn.execute(
                        """
                        INSERT INTO hourly_ingest_audit
                            (recorded_at_utc, ingest_version, station_id, source_id, observed_at_utc, action, reason, payload_sha256)
                        VALUES (?, ?, ?, ?, ?, 'deduplicated_idempotent', 'identical_payload_sha256', ?)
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

                # 檢查同來源同時刻是否已有不同 payload（保留兩筆以維持 as_of 回放與衝突可稽核）
                other_same_slot = self._conn.execute(
                    """
                    SELECT COUNT(1) AS cnt FROM hourly_pm25_observations
                    WHERE station_id = ? AND source_id = ? AND observed_at_utc = ?
                    """,
                    (norm["station_id"], norm["source_id"], norm["observed_at_utc"]),
                ).fetchone()
                is_conflict_redelivery = bool(other_same_slot and int(other_same_slot["cnt"]) > 0)

                self._conn.execute(
                    """
                    INSERT INTO hourly_pm25_observations
                        (station_id, source_id, observed_at_utc, published_at_utc, retrieved_at_utc, available_at_utc,
                         quality_flag, value_ug_m3, unit, averaging_window, payload_sha256, ingest_version, ingested_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                inserted += 1
                action = "conflicting_redelivery_preserved" if is_conflict_redelivery else "inserted"
                if is_conflict_redelivery:
                    conflicting_redeliveries += 1
                self._conn.execute(
                    """
                    INSERT INTO hourly_ingest_audit
                        (recorded_at_utc, ingest_version, station_id, source_id, observed_at_utc, action, reason, payload_sha256)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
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

        sql = """
            SELECT arrival_seq, station_id, source_id, observed_at_utc, published_at_utc,
                   retrieved_at_utc, available_at_utc, quality_flag, value_ug_m3,
                   unit, averaging_window, payload_sha256, ingest_version, ingested_at_utc
            FROM hourly_pm25_observations
            WHERE station_id = ?
              AND observed_at_utc >= ?
              AND observed_at_utc <= ?
        """
        params: list[Any] = [sid, start_dt.isoformat(), end_dt.isoformat()]
        if as_of_dt is not None:
            sql += " AND available_at_utc <= ?"
            params.append(as_of_dt.isoformat())
        if source_ids:
            clean_srcs = [str(s).strip() for s in source_ids if str(s).strip()]
            if clean_srcs:
                placeholders = ",".join("?" for _ in clean_srcs)
                sql += f" AND source_id IN ({placeholders})"
                params.extend(clean_srcs)
        sql += " ORDER BY observed_at_utc ASC, arrival_seq ASC"

        rows = self._conn.execute(sql, params).fetchall()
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
        """計算指定測站於 as_of_utc 之資料新鮮度、發布延遲、24h 完整率與 W3 可推論資格 SLI。"""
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
        span_row = self._conn.execute(
            """
            SELECT MIN(observed_at_utc) AS min_ts, MAX(observed_at_utc) AS max_ts, COUNT(1) AS total_rows
            FROM hourly_pm25_observations
            WHERE station_id = ? AND available_at_utc <= ?
            """,
            (sid, as_of_dt.isoformat()),
        ).fetchone()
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
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM hourly_pm25_observations WHERE observed_at_utc < ?",
                (cutoff_dt.isoformat(),),
            )
            return int(cur.rowcount or 0)

    def prune_audit_older_than(self, cutoff_utc: datetime) -> int:
        cutoff_dt = _parse_explicit_utc(cutoff_utc, field_name="cutoff_utc")
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM hourly_ingest_audit WHERE recorded_at_utc < ?",
                (cutoff_dt.isoformat(),),
            )
            return int(cur.rowcount or 0)

    def get_audit_log(self, *, limit: int = 100) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 1000))
        rows = self._conn.execute(
            """
            SELECT audit_id, recorded_at_utc, ingest_version, station_id, source_id,
                   observed_at_utc, action, reason, payload_sha256
            FROM hourly_ingest_audit
            ORDER BY audit_id DESC
            LIMIT ?
            """,
            (lim,),
        ).fetchall()
        return [dict(r) for r in rows]
