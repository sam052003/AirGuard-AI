"""W4｜W1（MOENV）與 W3（PM25ForecastService）資料／模型安全接線 Adapter。

- `SyntheticToolProvider`：純離線確定性測試與 Track B 30 題驗收使用（不需網路與 API Key），
  可精確模擬超時、缺發布時間、舊快取、非法單位、重複衝突、假引用 URL、同名測站與模型失效。
- `LiveW1W3ToolProvider`：正式串接既有 W1 `MOENVClient`（嚴格重用 `parse_stations`、`parse_aqi`、
  `parse_hourly_pm25`，絕不另寫不一致 parser）與 W3 `PM25ForecastService.load()`（鎖定線上新鮮度門檻
  `max_observation_age_hours=2`、`min_valid_history_24h=6`，禁止 LLM 越權關閉）。
"""
from __future__ import annotations

from datetime import datetime
import inspect
import math
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any, Callable, Mapping, Protocol, Sequence

from ..baselines import ALLOWED_HORIZONS, _require_aware_utc
from ..moenv import (
    DATASET_DETAIL_URL,
    UTC,
    DataError,
    FetchError,
    MOENVClient,
    parse_aqi,
    parse_hourly_pm25,
    parse_stations,
    quality_summary,
    validate_station_id,
)

if TYPE_CHECKING:
    from ..ml import PM25ForecastService

# 與 W3 airguard.ml 相同之保守線上推論門檻（延遲載入 ML 套件時仍嚴格鎖定，禁止外部輸入或 LLM 放寬）
_FALLBACK_INFERENCE_MAX_OBSERVATION_AGE_HOURS = 2
_FALLBACK_INFERENCE_MIN_VALID_HISTORY_24H = 6


def _load_ml_inference_symbols() -> tuple[int, int, type[Exception], Any]:
    """延遲載入 W3 ML 推論相依套件，避免僅使用 synthetic_demo 或官方 AQI 時於冷啟動載入重型科學運算庫。"""
    from ..ml import (
        DEFAULT_INFERENCE_MAX_OBSERVATION_AGE_HOURS,
        DEFAULT_INFERENCE_MIN_VALID_HISTORY_24H,
        ModelCompatibilityError,
        PM25ForecastService,
    )

    return (
        int(DEFAULT_INFERENCE_MAX_OBSERVATION_AGE_HOURS),
        int(DEFAULT_INFERENCE_MIN_VALID_HISTORY_24H),
        ModelCompatibilityError,
        PM25ForecastService,
    )


class DataToolProvider(Protocol):
    """W4 白名單工具所依賴的底層資料與模型提供介面。"""

    def fetch_stations(
        self,
        *,
        county: str | None = None,
        limit: int = 100,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]: ...

    def fetch_official_aqi(
        self,
        *,
        station_id: str,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]: ...

    def fetch_pm25_history(
        self,
        *,
        station_id: str,
        hours: int = 24,
        as_of_utc: datetime | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]: ...

    def run_pm25_forecast(
        self,
        *,
        station_id: str,
        origin_at_utc: datetime,
        observations: Sequence[Mapping[str, Any]],
        horizons: Sequence[int] = ALLOWED_HORIZONS,
    ) -> dict[str, Any]: ...


class SyntheticToolProvider:
    """純離線合成資料／模型 Provider，供 CI 單元測試與 Track B 30 題驗收使用。"""

    def __init__(
        self,
        *,
        stations: Sequence[Mapping[str, Any]] | None = None,
        aqi_by_station: Mapping[str, Mapping[str, Any]] | None = None,
        history_by_station: Mapping[str, Mapping[str, Any]] | None = None,
        forecast_by_station: Mapping[str, Mapping[str, Any]] | None = None,
        faults: Mapping[str, str] | None = None,
        retrieved_at_utc: str = "2026-12-01T00:00:00+00:00",
    ) -> None:
        self._stations = [dict(s) for s in (stations or [])]
        self._aqi_by_station = {str(k): dict(v) for k, v in (aqi_by_station or {}).items()}
        self._history_by_station = {str(k): dict(v) for k, v in (history_by_station or {}).items()}
        self._forecast_by_station = {str(k): dict(v) for k, v in (forecast_by_station or {}).items()}
        self._faults = {str(k): str(v) for k, v in (faults or {}).items()}
        self._retrieved_at_utc = retrieved_at_utc

    def fetch_stations(
        self,
        *,
        county: str | None = None,
        limit: int = 100,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        fault = self._faults.get("list_stations")
        if fault:
            return {
                "status": "unavailable",
                "reason": fault,
                "stations": [],
                "source_id": "AQX_P_07",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_07",
                "retrieved_at_utc": self._retrieved_at_utc,
            }
        items = list(self._stations)
        if county:
            norm_county = county.strip().replace("台", "臺")
            items = [
                s for s in items
                if str(s.get("county") or "").strip().replace("台", "臺") == norm_county
            ]
        items = items[:limit]
        return {
            "status": "ok",
            "reason": None,
            "stations": items,
            "source_id": "AQX_P_07",
            "source_url": f"{DATASET_DETAIL_URL}/AQX_P_07",
            "retrieved_at_utc": self._retrieved_at_utc,
        }

    def fetch_official_aqi(self, *, station_id: str, timeout_sec: float | None = None) -> dict[str, Any]:
        fault = self._faults.get("get_official_aqi")
        if fault:
            return {
                "status": "unavailable",
                "reason": fault,
                "record": None,
                "source_id": "AQX_P_432",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_432",
                "retrieved_at_utc": self._retrieved_at_utc,
            }
        rec = self._aqi_by_station.get(str(station_id))
        if rec is None:
            return {
                "status": "unavailable",
                "reason": "station_not_found",
                "record": None,
                "source_id": "AQX_P_432",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_432",
                "retrieved_at_utc": self._retrieved_at_utc,
            }
        record = dict(rec)
        record.setdefault("source_id", "AQX_P_432")
        record.setdefault("station_id", str(station_id))
        record.setdefault("retrieved_at_utc", self._retrieved_at_utc)
        source_url = record.get("source_url", f"{DATASET_DETAIL_URL}/AQX_P_432")
        return {
            "status": "ok",
            "reason": None,
            "record": record,
            "source_id": "AQX_P_432",
            "source_url": source_url,
            "retrieved_at_utc": record["retrieved_at_utc"],
        }

    def fetch_pm25_history(
        self,
        *,
        station_id: str,
        hours: int = 24,
        as_of_utc: datetime | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        fault = self._faults.get("get_pm25_history")
        if fault:
            return {
                "status": "unavailable",
                "reason": fault,
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "source_id": "AQX_P_13",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                "retrieved_at_utc": self._retrieved_at_utc,
            }
        entry = self._history_by_station.get(str(station_id))
        if entry is None:
            return {
                "status": "unavailable",
                "reason": "pm25_history_unavailable",
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "source_id": "AQX_P_13",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                "retrieved_at_utc": self._retrieved_at_utc,
            }
        if entry.get("status") == "unavailable":
            return {
                "status": "unavailable",
                "reason": str(entry.get("reason") or "pm25_history_unavailable"),
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "source_id": "AQX_P_13",
                "source_url": entry.get("source_url", f"{DATASET_DETAIL_URL}/AQX_P_13"),
                "retrieved_at_utc": entry.get("retrieved_at_utc", self._retrieved_at_utc),
            }
        obs = [dict(r) for r in entry.get("observations", [])]
        if hours > 0 and len(obs) > hours:
            obs = obs[-hours:]
        qual = entry.get("quality") or quality_summary(obs)
        return {
            "status": "ok",
            "reason": None,
            "observations": obs,
            "quality": qual,
            "source_id": "AQX_P_13",
            "source_url": entry.get("source_url", f"{DATASET_DETAIL_URL}/AQX_P_13"),
            "retrieved_at_utc": entry.get("retrieved_at_utc", self._retrieved_at_utc),
        }

    def fetch_pm25_history_range(
        self,
        *,
        station_id: str,
        start_at_utc: datetime,
        end_at_utc: datetime,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """查詢指定 UTC 時間區間之合成歷史觀測；若超出合成資料涵蓋範圍，明確回報 historical_range_not_supported。"""
        start_dt = _require_aware_utc(start_at_utc, name="start_at_utc")
        end_dt = _require_aware_utc(end_at_utc, name="end_at_utc")
        fault = self._faults.get("get_pm25_history")
        if fault:
            return {
                "status": "unavailable",
                "reason": fault,
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "accessible_range": None,
                "source_id": "AQX_P_13",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                "retrieved_at_utc": self._retrieved_at_utc,
            }
        entry = self._history_by_station.get(str(station_id))
        if entry is None or entry.get("status") == "unavailable":
            return {
                "status": "unavailable",
                "reason": str((entry or {}).get("reason") or "pm25_history_unavailable"),
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "accessible_range": None,
                "source_id": "AQX_P_13",
                "source_url": (entry or {}).get("source_url", f"{DATASET_DETAIL_URL}/AQX_P_13"),
                "retrieved_at_utc": (entry or {}).get("retrieved_at_utc", self._retrieved_at_utc),
            }
        all_obs = [dict(r) for r in entry.get("observations", [])]
        parsed_rows: list[tuple[datetime, dict[str, Any]]] = []
        for r in all_obs:
            raw_ts = r.get("observed_at_utc")
            if isinstance(raw_ts, str) and raw_ts.strip():
                ts_norm = raw_ts.strip()
                if ts_norm.endswith(("Z", "z")):
                    ts_norm = ts_norm[:-1] + "+00:00"
                try:
                    dt = _require_aware_utc(datetime.fromisoformat(ts_norm), name="observed_at_utc")
                    parsed_rows.append((dt, r))
                except ValueError:
                    continue
        if not parsed_rows:
            return {
                "status": "unavailable",
                "reason": "pm25_history_unavailable",
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "accessible_range": None,
                "source_id": "AQX_P_13",
                "source_url": entry.get("source_url", f"{DATASET_DETAIL_URL}/AQX_P_13"),
                "retrieved_at_utc": entry.get("retrieved_at_utc", self._retrieved_at_utc),
            }
        parsed_rows.sort(key=lambda pair: pair[0])
        min_dt = parsed_rows[0][0]
        max_dt = parsed_rows[-1][0]
        accessible = {
            "min_observed_at_utc": min_dt.isoformat(),
            "max_observed_at_utc": max_dt.isoformat(),
        }
        # 若查詢起點早於本資料集可取得範圍，或整個查詢區間落在可取得範圍之外，不可假裝「該時段沒有觀測值」
        if start_dt < min_dt or end_dt < min_dt or start_dt > max_dt:
            return {
                "status": "unavailable",
                "reason": "historical_range_not_supported",
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "accessible_range": accessible,
                "source_id": "AQX_P_13",
                "source_url": entry.get("source_url", f"{DATASET_DETAIL_URL}/AQX_P_13"),
                "retrieved_at_utc": entry.get("retrieved_at_utc", self._retrieved_at_utc),
            }
        in_range = [r for dt, r in parsed_rows if start_dt <= dt <= end_dt]
        return {
            "status": "ok",
            "reason": None,
            "observations": in_range,
            "quality": quality_summary(in_range),
            "accessible_range": accessible,
            "source_id": "AQX_P_13",
            "source_url": entry.get("source_url", f"{DATASET_DETAIL_URL}/AQX_P_13"),
            "retrieved_at_utc": entry.get("retrieved_at_utc", self._retrieved_at_utc),
        }

    def run_pm25_forecast(
        self,
        *,
        station_id: str,
        origin_at_utc: datetime,
        observations: Sequence[Mapping[str, Any]],
        horizons: Sequence[int] = ALLOWED_HORIZONS,
    ) -> dict[str, Any]:
        fault = self._faults.get("forecast_pm25")
        if fault:
            return {
                "status": "unavailable",
                "reason": fault,
                "station_id": str(station_id),
                "origin_at_utc": origin_at_utc.astimezone(UTC).isoformat(),
                "forecasts": [],
                "limitations": [f"預測模型服務目前不可用（{fault}）。"],
            }
        entry = self._forecast_by_station.get(str(station_id))
        if entry is None:
            return {
                "status": "unavailable",
                "reason": "station_model_not_available",
                "station_id": str(station_id),
                "origin_at_utc": origin_at_utc.astimezone(UTC).isoformat(),
                "forecasts": [],
                "limitations": [f"測站 {station_id} 尚無可用預測模型封包。"],
            }
        result = dict(entry)
        requested_h = set(horizons)
        if "forecasts" in result and isinstance(result["forecasts"], list):
            result["forecasts"] = [
                dict(fc) for fc in result["forecasts"]
                if int(fc.get("horizon_h", fc.get("horizon_hours", -1))) in requested_h
            ]
        return result


DEFAULT_PROVIDER_TIMEOUT_SEC = 10.0


class LiveW1W3ToolProvider:
    """正式 W1 MOENVClient 與 W3 PM25ForecastService 安全接線 Adapter。

    - 嚴格重用 W1 `parse_stations`、`parse_aqi`、`parse_hourly_pm25`，絕不自寫不一致 parser。
    - 嚴格鎖定 W3 線上推論保守門檻（`max_observation_age_hours=2`、`min_valid_history_24h=6`），
      禁止任何外部輸入或 LLM 越權關閉。
    - 預設單次請求逾時對齊 `ToolRegistry`（10.0 秒），並將上層剩餘 deadline 傳遞至 `MOENVClient.timeout`。
    - API Key 缺失、逾時、網路錯誤或模型封包不相容時，一律回傳明確 unavailable（絕不洩露金鑰）。
    """

    def __init__(
        self,
        *,
        client: MOENVClient | None = None,
        forecast_service: PM25ForecastService | None = None,
        model_bundle_dir: Path | str | None = None,
        model_unavailable_reason: str | None = None,
        hourly_store: Any = None,
        env_file: Path | str | None = None,
        timeout: float = DEFAULT_PROVIDER_TIMEOUT_SEC,
    ) -> None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(float(timeout)) or float(timeout) <= 0:
            raise ValueError("timeout 必須為有限正數")
        self._client = client
        self._client_init_lock = threading.Lock()
        self._env_file = env_file
        self._timeout = float(timeout)
        self._forecast_service = forecast_service
        self._model_bundle_dir = Path(model_bundle_dir) if model_bundle_dir is not None else None
        self._model_unavailable_reason = model_unavailable_reason
        self._hourly_store = hourly_store

    @property
    def timeout(self) -> float:
        return self._timeout

    def _resolve_effective_timeout(self, timeout_sec: float | None) -> float:
        if timeout_sec is None:
            return self._timeout
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or not math.isfinite(float(timeout_sec)) or float(timeout_sec) <= 0:
            raise ValueError("timeout_sec 必須為有限正數")
        return max(0.001, min(self._timeout, float(timeout_sec)))

    def _get_client(self) -> MOENVClient:
        if self._client is None:
            with self._client_init_lock:
                if self._client is None:
                    self._client = MOENVClient(timeout=self._timeout, env_file=self._env_file)
        return self._client

    @staticmethod
    def _call_client_method(
        method: Callable[..., Any],
        *args: Any,
        timeout: float,
        **kwargs: Any,
    ) -> Any:
        """以每次請求獨立 timeout 參數呼叫 client，絕不修改共享 client.timeout 屬性以避免並行競態。"""
        try:
            sig = inspect.signature(method)
            if "timeout" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                kwargs["timeout"] = timeout
        except (TypeError, ValueError):
            pass
        return method(*args, **kwargs)

    def _get_forecast_service(self) -> PM25ForecastService | None:
        if self._forecast_service is not None:
            return self._forecast_service
        if self._model_bundle_dir is not None:
            _, _, _, forecast_service_cls = _load_ml_inference_symbols()
            self._forecast_service = forecast_service_cls.load(self._model_bundle_dir)
        return self._forecast_service

    def fetch_stations(
        self,
        *,
        county: str | None = None,
        limit: int = 100,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        now_iso = datetime.now(UTC).isoformat()
        try:
            eff_timeout = self._resolve_effective_timeout(timeout_sec)
            client = self._get_client()
            payload = self._call_client_method(
                client.fetch,
                "AQX_P_07",
                timeout=eff_timeout,
                limit=min(limit, 1000),
            )
            stations = parse_stations(payload, county=county)
            return {
                "status": "ok",
                "reason": None,
                "stations": stations[:limit],
                "source_id": "AQX_P_07",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_07",
                "retrieved_at_utc": now_iso,
            }
        except (ValueError, DataError, FetchError, OSError) as exc:
            return {
                "status": "unavailable",
                "reason": f"moenv_fetch_failed:{type(exc).__name__}",
                "stations": [],
                "source_id": "AQX_P_07",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_07",
                "retrieved_at_utc": now_iso,
            }

    def fetch_official_aqi(self, *, station_id: str, timeout_sec: float | None = None) -> dict[str, Any]:
        now_iso = datetime.now(UTC).isoformat()
        try:
            sid = validate_station_id(station_id)
            if self._hourly_store is not None:
                ref_dt = _require_aware_utc(as_of_utc, name="as_of_utc") if as_of_utc is not None else datetime.now(UTC)
                origin_dt = ref_dt.replace(minute=0, second=0, microsecond=0)
                fused = self._hourly_store.get_fused_history(
                    station_id=sid,
                    origin_at_utc=origin_dt,
                    as_of_utc=ref_dt,
                    hours=max(1, int(hours)),
                )
                rows = list(fused.get("observations") or [])
                return {
                    "status": "ok" if rows else "unavailable",
                    "reason": None if rows else str(fused.get("reason") or "pm25_history_unavailable"),
                    "observations": rows,
                    "quality": fused.get("quality") or quality_summary(rows),
                    "source_id": "AQX_P_13",
                    "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                    "retrieved_at_utc": now_iso,
                    "fusion_audit": fused.get("audit"),
                }
            eff_timeout = self._resolve_effective_timeout(timeout_sec)
            client = self._get_client()
            payload = self._call_client_method(
                client.fetch,
                "AQX_P_432",
                timeout=eff_timeout,
                limit=1000,
            )
            rows = parse_aqi(payload, station_id=sid)
            if not rows:
                return {
                    "status": "unavailable",
                    "reason": "station_not_found",
                    "record": None,
                    "source_id": "AQX_P_432",
                    "source_url": f"{DATASET_DETAIL_URL}/AQX_P_432",
                    "retrieved_at_utc": now_iso,
                }
            rec = dict(rows[0])
            rec["source_url"] = f"{DATASET_DETAIL_URL}/AQX_P_432"
            return {
                "status": "ok",
                "reason": None,
                "record": rec,
                "source_id": "AQX_P_432",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_432",
                "retrieved_at_utc": rec.get("retrieved_at_utc", now_iso),
            }
        except (ValueError, DataError, FetchError, OSError) as exc:
            return {
                "status": "unavailable",
                "reason": f"moenv_fetch_failed:{type(exc).__name__}",
                "record": None,
                "source_id": "AQX_P_432",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_432",
                "retrieved_at_utc": now_iso,
            }

    def fetch_pm25_history(
        self,
        *,
        station_id: str,
        hours: int = 24,
        as_of_utc: datetime | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        now_iso = datetime.now(UTC).isoformat()
        try:
            sid = validate_station_id(station_id)
            if self._hourly_store is not None:
                ref_dt = _require_aware_utc(as_of_utc, name="as_of_utc") if as_of_utc is not None else datetime.now(UTC)
                origin_dt = ref_dt.replace(minute=0, second=0, microsecond=0)
                fused = self._hourly_store.get_fused_history(
                    station_id=sid,
                    origin_at_utc=origin_dt,
                    as_of_utc=ref_dt,
                    hours=max(1, int(hours)),
                )
                rows = list(fused.get("observations") or [])
                return {
                    "status": "ok" if rows else "unavailable",
                    "reason": None if rows else str(fused.get("reason") or "pm25_history_unavailable"),
                    "observations": rows,
                    "quality": fused.get("quality") or quality_summary(rows),
                    "source_id": "AQX_P_13",
                    "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                    "retrieved_at_utc": now_iso,
                    "fusion_audit": fused.get("audit"),
                }
            eff_timeout = self._resolve_effective_timeout(timeout_sec)
            client = self._get_client()
            fetched = self._call_client_method(
                client.fetch_pages,
                "AQX_P_13",
                timeout=eff_timeout,
                limit=500,
                max_pages=1,
                station_id=sid,
                item_eng_name="PM2.5",
            )
            rows = parse_hourly_pm25(
                fetched["records"],
                on_duplicate="dedup_identical",
                station_id=sid,
            )
            if as_of_utc is not None:
                ref_iso = _require_aware_utc(as_of_utc, name="as_of_utc").isoformat()
                rows = [r for r in rows if r["observed_at_utc"] <= ref_iso]
            if hours > 0 and len(rows) > hours:
                rows = rows[-hours:]
            return {
                "status": "ok" if rows else "unavailable",
                "reason": None if rows else "pm25_history_unavailable",
                "observations": rows,
                "quality": quality_summary(rows),
                "source_id": "AQX_P_13",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                "retrieved_at_utc": fetched["provenance"].get("retrieved_at_utc", now_iso),
            }
        except (ValueError, DataError, FetchError, OSError) as exc:
            return {
                "status": "unavailable",
                "reason": f"moenv_history_failed:{type(exc).__name__}",
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "source_id": "AQX_P_13",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                "retrieved_at_utc": now_iso,
            }

    def fetch_pm25_history_range(
        self,
        *,
        station_id: str,
        start_at_utc: datetime,
        end_at_utc: datetime,
        max_pages: int = 5,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """透過受控分頁查詢 MOENV AQX_P_13 指定 UTC 時間區間；若查詢區間超出可取得分頁範圍，明確回報 historical_range_not_supported。"""
        now_iso = datetime.now(UTC).isoformat()
        try:
            sid = validate_station_id(station_id)
            start_dt = _require_aware_utc(start_at_utc, name="start_at_utc")
            end_dt = _require_aware_utc(end_at_utc, name="end_at_utc")
            eff_timeout = self._resolve_effective_timeout(timeout_sec)
            client = self._get_client()
            fetched = self._call_client_method(
                client.fetch_pages,
                "AQX_P_13",
                timeout=eff_timeout,
                limit=500,
                max_pages=max(1, min(int(max_pages), 10)),
                station_id=sid,
                item_eng_name="PM2.5",
            )
            rows = parse_hourly_pm25(
                fetched["records"],
                on_duplicate="dedup_identical",
                station_id=sid,
            )
            retrieved_iso = fetched["provenance"].get("retrieved_at_utc", now_iso)
            if not rows:
                return {
                    "status": "unavailable",
                    "reason": "pm25_history_unavailable",
                    "observations": [],
                    "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                    "accessible_range": None,
                    "source_id": "AQX_P_13",
                    "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                    "retrieved_at_utc": retrieved_iso,
                }
            parsed_rows: list[tuple[datetime, dict[str, Any]]] = []
            for r in rows:
                raw_ts = str(r.get("observed_at_utc") or "")
                if raw_ts.endswith(("Z", "z")):
                    raw_ts = raw_ts[:-1] + "+00:00"
                parsed_rows.append((_require_aware_utc(datetime.fromisoformat(raw_ts), name="observed_at_utc"), r))
            parsed_rows.sort(key=lambda pair: pair[0])
            min_dt = parsed_rows[0][0]
            max_dt = parsed_rows[-1][0]
            accessible = {
                "min_observed_at_utc": min_dt.isoformat(),
                "max_observed_at_utc": max_dt.isoformat(),
            }
            if start_dt < min_dt or end_dt < min_dt or start_dt > max_dt:
                return {
                    "status": "unavailable",
                    "reason": "historical_range_not_supported",
                    "observations": [],
                    "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                    "accessible_range": accessible,
                    "source_id": "AQX_P_13",
                    "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                    "retrieved_at_utc": retrieved_iso,
                }
            in_range = [r for dt, r in parsed_rows if start_dt <= dt <= end_dt]
            return {
                "status": "ok",
                "reason": None,
                "observations": in_range,
                "quality": quality_summary(in_range),
                "accessible_range": accessible,
                "source_id": "AQX_P_13",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                "retrieved_at_utc": retrieved_iso,
            }
        except (ValueError, DataError, FetchError, OSError) as exc:
            return {
                "status": "unavailable",
                "reason": f"moenv_history_failed:{type(exc).__name__}",
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "accessible_range": None,
                "source_id": "AQX_P_13",
                "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                "retrieved_at_utc": now_iso,
            }

    def run_pm25_forecast(
        self,
        *,
        station_id: str,
        origin_at_utc: datetime,
        observations: Sequence[Mapping[str, Any]],
        horizons: Sequence[int] = ALLOWED_HORIZONS,
    ) -> dict[str, Any]:
        max_age_hours = _FALLBACK_INFERENCE_MAX_OBSERVATION_AGE_HOURS
        min_valid_24h = _FALLBACK_INFERENCE_MIN_VALID_HISTORY_24H
        compat_exc_types: tuple[type[Exception], ...] = ()
        try:
            svc = self._get_forecast_service()
            if svc is None:
                reason_code = self._model_unavailable_reason or "model_bundle_not_configured"
                lim_map = {
                    "ml_runtime_not_installed": "目前執行環境未安裝 W3 ML 推論套件，預測功能已安全降級為不可用。",
                    "model_manifest_sha256_required": "正式模式未設定負責人核准之 AIRGUARD_MODEL_MANIFEST_SHA256，已拒絕載入未鎖定模型封包。",
                    "model_manifest_sha256_invalid_format": "AIRGUARD_MODEL_MANIFEST_SHA256 格式不合法（須為 64 位十六進位），已拒絕載入模型封包。",
                    "model_bundle_untrusted": "模型封包未通過 Manifest SHA256、檔案完整性或信任邊界驗證，已拒絕輸出預測。",
                    "model_bundle_missing": "伺服器尚未載入可信任之 W3 本機模型封包。",
                }
                return {
                    "status": "unavailable",
                    "reason": reason_code,
                    "station_id": str(station_id),
                    "origin_at_utc": _require_aware_utc(origin_at_utc, name="origin_at_utc").isoformat(),
                    "forecasts": [],
                    "limitations": [lim_map.get(reason_code, "尚未載入可信任之 W3 本機模型封包。")],
                }
            try:
                max_age_hours, min_valid_24h, model_compat_cls, _ = _load_ml_inference_symbols()
                compat_exc_types = (model_compat_cls,)
            except ImportError:
                # 允許測試注入 stub/mock forecast_service；仍嚴格鎖定保守門檻（2h / 6h）
                pass
            # 強制鎖定 W3 線上推論保守新鮮度與歷史門檻，絕不允許外部輸入或 LLM 關閉
            return svc.predict(
                station_id,
                origin_at_utc,
                observations,
                horizons=horizons,
                max_observation_age_hours=max_age_hours,
                min_valid_history_24h=min_valid_24h,
            )
        except ImportError:
            return {
                "status": "unavailable",
                "reason": "ml_runtime_not_installed",
                "station_id": str(station_id),
                "origin_at_utc": _require_aware_utc(origin_at_utc, name="origin_at_utc").isoformat(),
                "forecasts": [],
                "limitations": ["目前執行環境未安裝 W3 ML 推論套件，預測功能已安全降級為不可用。"],
            }
        except (*compat_exc_types, ValueError, DataError, OSError) as exc:
            return {
                "status": "unavailable",
                "reason": f"forecast_service_error:{type(exc).__name__}",
                "station_id": str(station_id),
                "origin_at_utc": origin_at_utc.astimezone(UTC).isoformat(),
                "forecasts": [],
                "limitations": ["W3 模型推論服務發生相容性或執行錯誤，已安全降級。"],
            }
