"""W5｜AirGuard FastAPI 核心服務層（重用 W1–W4 既有資料、模型、規則與 Agent，絕不自寫第二套衝突規則）。"""
from __future__ import annotations

import math
import os
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..agent import (
    AirGuardAgent,
    BoundedTimeoutExecutor,
    DataToolProvider,
    LLMToolPlanner,
    LiveW1W3ToolProvider,
    OpenAICompatibleLLMClient,
    RULE_VERSION,
    RuleOnlyPlanner,
    ToolRegistry,
    compare_windows_conservative,
    estimate_exposure_index_deterministic,
    redact_sensitive_text,
)
from ..agent.domain_rules import (
    DEFAULT_MAX_AQI_AGE_HOURS,
    OFFICIAL_AQI_SOURCE_ID,
    OFFICIAL_AQI_SOURCE_URL,
)
from ..agent.tools import (
    DEFAULT_PLANNER_EXECUTOR,
    DEFAULT_TOOL_EXECUTOR,
    _parse_explicit_aware_utc,
)
from ..baselines import ALLOWED_HORIZONS
from ..ml import ModelCompatibilityError, PM25ForecastService
from ..moenv import DATASET_DETAIL_URL, UTC, DataError, resolve_api_key, validate_station_id
from .schemas import ActivityEstimateRequest, AgentQueryRequest, DataMode, ForecastRequest
from .synthetic_demo import DEMO_AS_OF_UTC, build_synthetic_demo_provider

API_CONTRACT_VERSION = "0.3"
DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]
MAX_LIVE_AS_OF_SKEW_SECONDS = 300.0  # live 模式僅允許 ±5 分鐘內時鐘誤差，防止以舊時間冒充即時


def app_status_to_http_code(app_status: str) -> int:
    """依 docs/api-contract.md v0.3 將應用程式狀態對映至標準 HTTP 狀態碼。"""
    mapping = {
        "ok": 200,
        "partial": 200,
        "needs_input": 422,
        "out_of_horizon": 422,
        "unavailable": 503,
    }
    return mapping.get(str(app_status), 503)


def _enrich_station_coordinates(station: Mapping[str, Any]) -> dict[str, Any]:
    """驗證 TWD97 地理經緯度範圍並產生顯式地圖座標物件；座標缺失或非法時設為 null，絕不捏造圖釘。"""
    out = dict(station)
    lon = out.get("longitude_twd97")
    lat = out.get("latitude_twd97")
    coord_status = str(out.get("coordinate_status") or "missing")
    if (
        coord_status == "ok"
        and isinstance(lon, (int, float))
        and isinstance(lat, (int, float))
        and not isinstance(lon, bool)
        and not isinstance(lat, bool)
        and math.isfinite(float(lon))
        and math.isfinite(float(lat))
        and 118.0 <= float(lon) <= 123.0
        and 21.0 <= float(lat) <= 26.0
    ):
        out["map_coordinates"] = {
            "lat": round(float(lat), 6),
            "lng": round(float(lon), 6),
            "datum": "WGS84_FROM_TWD97_GEOGRAPHIC",
            "accuracy_note": "TWD97(GRS80) 經緯度與 WGS84 水平差異小於 1 公尺；圖釘僅標示官方測站位置，非道路級污染。",
        }
    else:
        out["coordinate_status"] = "missing" if coord_status == "ok" else coord_status
        out["map_coordinates"] = None
    return out


class AirGuardAPIService:
    """W5 FastAPI 服務協調層：嚴格分離 live 與 synthetic_demo，重用 W1–W4 既有模組。"""

    def __init__(
        self,
        *,
        default_mode: DataMode | None = None,
        live_provider: DataToolProvider | None = None,
        model_bundle_dir: Path | str | None = None,
        env_file: Path | str | None = None,
        tool_executor: BoundedTimeoutExecutor | None = None,
        planner_executor: BoundedTimeoutExecutor | None = None,
        max_aqi_age_hours: int = DEFAULT_MAX_AQI_AGE_HOURS,
    ) -> None:
        self._env_file = Path(env_file) if env_file is not None else None
        self._tool_executor = tool_executor or DEFAULT_TOOL_EXECUTOR
        self._planner_executor = planner_executor or DEFAULT_PLANNER_EXECUTOR
        self._max_aqi_age_hours = max_aqi_age_hours
        self._bundle_lock = threading.Lock()
        self._bundle_checked = False
        self._forecast_service: PM25ForecastService | None = None
        self._model_bundle_dir = self._discover_model_bundle(model_bundle_dir)
        self._live_provider_override = live_provider
        self._live_provider_instance: LiveW1W3ToolProvider | None = None

        env_mode = os.environ.get("AIRGUARD_DATA_MODE", "").strip().lower()
        if default_mode is not None:
            self._default_mode: DataMode = default_mode
        elif env_mode in {"live", "synthetic_demo"}:
            self._default_mode = env_mode  # type: ignore[assignment]
        else:
            # 預設依據是否具 MOENV_API_KEY 決定預設模式；未設金鑰時預設 synthetic_demo 並明示合成標記
            self._default_mode = "live" if self._has_moenv_api_key() else "synthetic_demo"

    def _discover_model_bundle(self, explicit_dir: Path | str | None) -> Path | None:
        candidates: list[Path] = []
        if explicit_dir is not None:
            candidates.append(Path(explicit_dir))
        env_dir = os.environ.get("AIRGUARD_MODEL_BUNDLE_DIR", "").strip()
        if env_dir:
            candidates.append(Path(env_dir))
        candidates.append(DEFAULT_REPO_ROOT / "models" / "w3_taichung6")
        candidates.append(DEFAULT_REPO_ROOT / "models" / "w3_site32")
        for cand in candidates:
            if (cand / "bundle_manifest.json").is_file():
                return cand
        return None

    def _has_moenv_api_key(self) -> bool:
        try:
            resolve_api_key(env_file=self._env_file, load_dotenv_file=True)
            return True
        except ValueError:
            return False

    def _is_live_llm_enabled(self) -> bool:
        key = os.environ.get("AIRGUARD_LLM_API_KEY", "").strip()
        flag = os.environ.get("AIRGUARD_ENABLE_LIVE_LLM", "").strip().lower()
        return bool(key) and flag in {"1", "true", "yes"}

    def _get_trusted_forecast_service(self) -> PM25ForecastService | None:
        if self._bundle_checked:
            return self._forecast_service
        with self._bundle_lock:
            if self._bundle_checked:
                return self._forecast_service
            if self._model_bundle_dir is not None:
                try:
                    self._forecast_service = PM25ForecastService.load(self._model_bundle_dir)
                except (ModelCompatibilityError, OSError, ValueError):
                    self._forecast_service = None
            self._bundle_checked = True
            return self._forecast_service

    def _resolve_mode(self, requested_mode: DataMode | None) -> DataMode:
        return requested_mode or self._default_mode

    def _get_provider(self, mode: DataMode, scenario: str | None) -> tuple[DataToolProvider, datetime, bool]:
        """回傳 (provider, server_as_of_utc, is_synthetic)。絕不在 live 模式偷偷改用合成資料。"""
        if mode == "synthetic_demo":
            return (
                build_synthetic_demo_provider(scenario or "normal"),
                datetime.fromisoformat(DEMO_AS_OF_UTC),
                True,
            )
        if self._live_provider_override is not None:
            return self._live_provider_override, datetime.now(UTC), False
        if self._live_provider_instance is None:
            self._live_provider_instance = LiveW1W3ToolProvider(
                forecast_service=self._get_trusted_forecast_service(),
                env_file=self._env_file,
            )
        return self._live_provider_instance, datetime.now(UTC), False

    def _new_trace_id(self, prefix: str = "agw") -> str:
        return f"{prefix}-{uuid.uuid4().hex[:12]}"

    def _demo_notice(self, is_synthetic: bool, scenario: str | None) -> list[str]:
        if not is_synthetic:
            return []
        sc = scenario or "normal"
        return [
            f"目前為離線合成示範模式（synthetic_demo / 情境：{sc}，固定基準時間 {DEMO_AS_OF_UTC}），非臺中市目前即時環境部監測資料。"
        ]

    # ------------------------------------------------------------------
    # 1. GET /api/v1/health
    # ------------------------------------------------------------------
    def get_health(self, *, mode: DataMode | None = None) -> tuple[int, dict[str, Any]]:
        resolved_mode = self._resolve_mode(mode)
        is_synthetic = resolved_mode == "synthetic_demo"
        moenv_ready = True if is_synthetic else (self._live_provider_override is not None or self._has_moenv_api_key())
        model_ready = True if is_synthetic else (self._get_trusted_forecast_service() is not None)
        llm_ready = self._is_live_llm_enabled()
        planner_mode = "llm_tool_calling" if llm_ready else "rule_only"

        notes: list[str] = []
        if is_synthetic:
            notes.append("目前為離線合成示範模式（synthetic_demo），供無金鑰展示與自動化測試，非即時環境部監測。")
        else:
            if not moenv_ready:
                notes.append("伺服器未設定 MOENV_API_KEY，正式模式（live）資料端點將安全降級為 unavailable。")
            if not model_ready:
                notes.append("伺服器尚未載入可信任之 W3 本機模型封包，正式模式預測端點將安全降級為 unavailable。")
        if not llm_ready:
            notes.append("未啟用外部 LLM API Key，Agent 採確定性 Rule-only 模式運作（絕不將 Mock LLM 冒稱為真實 LLM）。")

        overall = "ok" if (is_synthetic or moenv_ready) else "degraded"
        return 200, {
            "status": overall,
            "api_version": API_CONTRACT_VERSION,
            "data_mode": resolved_mode,
            "is_synthetic": is_synthetic,
            "readiness": {
                "moenv_ready": moenv_ready,
                "model_bundle_ready": model_ready,
                "llm_ready": llm_ready,
                "planner_mode": planner_mode,
                "rule_version": RULE_VERSION,
                "supported_horizons": list(ALLOWED_HORIZONS),
                "notes": notes,
            },
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "trace_id": self._new_trace_id("health"),
        }

    # ------------------------------------------------------------------
    # 2. GET /api/v1/stations
    # ------------------------------------------------------------------
    def get_stations(
        self,
        *,
        county: str | None = None,
        limit: int = 100,
        mode: DataMode | None = None,
        scenario: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        tid = self._new_trace_id("stn")
        resolved_mode = self._resolve_mode(mode)
        provider, as_of_utc, is_synthetic = self._get_provider(resolved_mode, scenario)
        registry = ToolRegistry(
            provider,
            executor=self._tool_executor,
            request_as_of_utc=as_of_utc,
            trace_id=tid,
        )
        res = registry.execute("list_stations", {"county": county, "limit": limit})
        status = str(res.get("status") or "unavailable")
        limitations = self._demo_notice(is_synthetic, scenario)
        stations_out = [_enrich_station_coordinates(s) for s in (res.get("stations") or [])]

        if status != "ok":
            limitations.append(f"無法取得官方測站清單（{res.get('reason') or 'unknown'}）。")
        elif any(s.get("map_coordinates") is None for s in stations_out):
            limitations.append("部分測站缺少有效 TWD97 座標，列表仍可選站但不在地圖上捏造定位點。")

        payload = {
            "status": status,
            "data_mode": resolved_mode,
            "is_synthetic": is_synthetic,
            "as_of_utc": as_of_utc.isoformat(),
            "stations": stations_out,
            "sources": [
                {
                    "source_id": "AQX_P_07",
                    "source_url": res.get("source_url") or f"{DATASET_DETAIL_URL}/AQX_P_07",
                    "retrieved_at_utc": res.get("retrieved_at_utc") or datetime.now(UTC).isoformat(),
                }
            ],
            "limitations": limitations,
            "trace_id": tid,
        }
        return app_status_to_http_code(status), payload

    # ------------------------------------------------------------------
    # 3. GET /api/v1/aqi
    # ------------------------------------------------------------------
    def get_aqi(
        self,
        *,
        station_id: str,
        population_group: str = "general",
        mode: DataMode | None = None,
        scenario: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        tid = self._new_trace_id("aqi")
        try:
            sid = validate_station_id(station_id)
        except ValueError as exc:
            return 422, {
                "status": "needs_input",
                "data_mode": self._resolve_mode(mode),
                "is_synthetic": self._resolve_mode(mode) == "synthetic_demo",
                "official_aqi": None,
                "official_guidance": None,
                "sources": [],
                "limitations": [str(exc)],
                "trace_id": tid,
            }

        resolved_mode = self._resolve_mode(mode)
        provider, as_of_utc, is_synthetic = self._get_provider(resolved_mode, scenario)
        registry = ToolRegistry(
            provider,
            executor=self._tool_executor,
            request_as_of_utc=as_of_utc,
            request_population_group=population_group,
            max_aqi_age_hours=self._max_aqi_age_hours,
            trace_id=tid,
        )
        aqi_res = registry.execute("get_official_aqi", {"station_id": sid})
        limitations = self._demo_notice(is_synthetic, scenario)
        sources: list[dict[str, Any]] = [
            {
                "source_id": "AQX_P_432",
                "source_url": aqi_res.get("source_url") or f"{DATASET_DETAIL_URL}/AQX_P_432",
                "retrieved_at_utc": aqi_res.get("retrieved_at_utc") or datetime.now(UTC).isoformat(),
            }
        ]

        if aqi_res.get("status") != "ok" or not isinstance(aqi_res.get("record"), Mapping):
            limitations.append(f"官方即時 AQI（AQX_P_432）目前無法取得（{aqi_res.get('reason') or 'unavailable'}），絕不生成假即時數值。")
            return 503, {
                "status": "unavailable",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "as_of_utc": as_of_utc.isoformat(),
                "official_aqi": None,
                "official_guidance": None,
                "sources": sources,
                "limitations": limitations,
                "trace_id": tid,
            }

        guid_res = registry.execute("get_official_guidance", {"station_id": sid, "population_group": population_group})
        rec = aqi_res["record"]
        sources[0]["published_at_utc"] = rec.get("published_at_utc")
        sources.append({
            "source_id": OFFICIAL_AQI_SOURCE_ID,
            "source_url": OFFICIAL_AQI_SOURCE_URL,
            "retrieved_at_utc": datetime.now(UTC).isoformat(),
            "rule_version": RULE_VERSION,
            "effective_date": guid_res.get("effective_date", "2025-01-01"),
        })
        for lim in guid_res.get("limitations") or []:
            if lim not in limitations:
                limitations.append(lim)

        official_aqi_out = {
            "station_id": str(rec.get("station_id") or sid),
            "station_name": rec.get("station_name"),
            "county": rec.get("county"),
            "official_aqi": rec.get("official_aqi"),
            "aqi_level": guid_res.get("aqi_level"),
            "aqi_category": guid_res.get("aqi_category"),
            "color_zh": guid_res.get("color_zh"),
            "observed_pm25_ug_m3": rec.get("observed_pm25_ug_m3"),
            "pm25_moving_avg_ug_m3": rec.get("pm25_moving_avg_ug_m3"),
            "published_at_utc": rec.get("published_at_utc"),
            "retrieved_at_utc": rec.get("retrieved_at_utc") or aqi_res.get("retrieved_at_utc"),
            "freshness_status": guid_res.get("freshness_status"),
            "is_cached": bool(rec.get("is_cached", False)),
            "source_id": "AQX_P_432",
            "source_url": aqi_res.get("source_url") or f"{DATASET_DETAIL_URL}/AQX_P_432",
        }

        app_status = str(guid_res.get("status") or "unavailable")
        payload = {
            "status": app_status,
            "data_mode": resolved_mode,
            "is_synthetic": is_synthetic,
            "as_of_utc": as_of_utc.isoformat(),
            "official_aqi": official_aqi_out,
            "official_guidance": {
                "status": app_status,
                "reason": guid_res.get("reason"),
                "rule_version": guid_res.get("rule_version", RULE_VERSION),
                "effective_date": guid_res.get("effective_date", "2025-01-01"),
                "aqi_level": guid_res.get("aqi_level"),
                "aqi_category": guid_res.get("aqi_category"),
                "population_group": guid_res.get("population_group", population_group),
                "guidance_text": guid_res.get("guidance_text"),
                "health_impact": guid_res.get("health_impact"),
                "source_url": guid_res.get("source_url", OFFICIAL_AQI_SOURCE_URL),
                "is_medical_diagnosis": False,
            },
            "sources": sources,
            "limitations": limitations,
            "trace_id": tid,
        }
        return app_status_to_http_code(app_status), payload

    # ------------------------------------------------------------------
    # 4. GET /api/v1/history
    # ------------------------------------------------------------------
    def get_history(
        self,
        *,
        station_id: str,
        hours: int = 24,
        start_at: str | None = None,
        end_at: str | None = None,
        mode: DataMode | None = None,
        scenario: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        tid = self._new_trace_id("hist")
        resolved_mode = self._resolve_mode(mode)
        is_synthetic = resolved_mode == "synthetic_demo"
        try:
            sid = validate_station_id(station_id)
            if not isinstance(hours, int) or isinstance(hours, bool) or not (1 <= hours <= 168):
                raise ValueError("hours 必須為 1..168 的整數")
            start_dt = _parse_explicit_aware_utc(start_at, name="start_at") if start_at else None
            end_dt = _parse_explicit_aware_utc(end_at, name="end_at") if end_at else None
            if start_dt is not None and end_dt is not None:
                if end_dt < start_dt:
                    raise ValueError("end_at 不可早於 start_at")
                if (end_dt - start_dt).total_seconds() > 168 * 3600:
                    raise ValueError("歷史查詢時間窗不可超過 168 小時")
        except ValueError as exc:
            return 422, {
                "status": "needs_input",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": str(station_id),
                "averaging_window": "hourly",
                "unit": "μg/m³",
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "sources": [],
                "limitations": [str(exc)],
                "trace_id": tid,
            }

        provider, as_of_utc, is_synthetic = self._get_provider(resolved_mode, scenario)
        registry = ToolRegistry(
            provider,
            executor=self._tool_executor,
            request_as_of_utc=as_of_utc,
            trace_id=tid,
        )
        res = registry.execute("get_pm25_history", {"station_id": sid, "hours": hours})
        limitations = self._demo_notice(is_synthetic, scenario)
        sources = [
            {
                "source_id": "AQX_P_13",
                "source_url": res.get("source_url") or f"{DATASET_DETAIL_URL}/AQX_P_13",
                "retrieved_at_utc": res.get("retrieved_at_utc") or datetime.now(UTC).isoformat(),
            }
        ]
        if res.get("status") != "ok":
            limitations.append(f"逐時 PM2.5 歷史資料無法取得（{res.get('reason') or 'unavailable'}），缺值絕不補 0。")
            return 503, {
                "status": "unavailable",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": sid,
                "as_of_utc": as_of_utc.isoformat(),
                "averaging_window": "hourly",
                "unit": "μg/m³",
                "observations": [],
                "quality": res.get("quality") or {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "sources": sources,
                "limitations": limitations,
                "trace_id": tid,
            }

        obs = list(res.get("observations") or [])
        if start_dt is not None or end_dt is not None:
            filtered: list[dict[str, Any]] = []
            for row in obs:
                try:
                    odt = _parse_explicit_aware_utc(row.get("observed_at_utc"), name="observed_at_utc")
                except ValueError:
                    continue
                if start_dt is not None and odt < start_dt:
                    continue
                if end_dt is not None and odt > end_dt:
                    continue
                filtered.append(row)
            obs = filtered

        ok_cnt = sum(1 for r in obs if r.get("quality_flag") == "ok" and r.get("value_ug_m3") is not None)
        missing_cnt = sum(1 for r in obs if r.get("quality_flag") == "missing" or r.get("value_ug_m3") is None)
        invalid_cnt = sum(1 for r in obs if r.get("quality_flag") == "invalid")
        slots = len(obs)
        qual = {
            "slots": slots,
            "ok": ok_cnt,
            "missing": missing_cnt,
            "invalid": invalid_cnt,
            "valid_ratio": round(ok_cnt / slots, 4) if slots > 0 else None,
        }
        if slots == 0 or ok_cnt == 0:
            app_status = "unavailable"
            limitations.append("查詢範圍內沒有任何有效逐時 PM2.5 觀測值，絕不以 0 填補。")
        elif missing_cnt > 0 or invalid_cnt > 0:
            app_status = "partial"
            limitations.append(f"歷史序列含 {missing_cnt} 筆缺值與 {invalid_cnt} 筆異常值，均保留為 null 絕不補 0。")
        else:
            app_status = "ok"

        return app_status_to_http_code(app_status), {
            "status": app_status,
            "data_mode": resolved_mode,
            "is_synthetic": is_synthetic,
            "station_id": sid,
            "as_of_utc": as_of_utc.isoformat(),
            "averaging_window": "hourly",
            "unit": "μg/m³",
            "observations": obs,
            "quality": qual,
            "sources": sources,
            "limitations": limitations,
            "trace_id": tid,
        }

    # ------------------------------------------------------------------
    # 5. POST /api/v1/forecast
    # ------------------------------------------------------------------
    def run_forecast(self, req: ForecastRequest) -> tuple[int, dict[str, Any]]:
        tid = self._new_trace_id("fc")
        resolved_mode = self._resolve_mode(req.mode)
        provider, as_of_utc, is_synthetic = self._get_provider(resolved_mode, req.scenario)
        limitations = self._demo_notice(is_synthetic, req.scenario)

        # 嚴格檢查時距白名單 {1, 3, 6}：禁止內插 2/4/5h 或外插 >6h
        unsupported = [h for h in req.horizons if h not in ALLOWED_HORIZONS]
        if unsupported:
            return 422, {
                "status": "out_of_horizon",
                "reason": "unsupported_forecast_horizons",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": req.station_id,
                "origin_at_utc": as_of_utc.isoformat(),
                "forecasts": [],
                "sources": [],
                "limitations": limitations + [
                    f"不支援的預測時距 {unsupported}h；W3 模型僅驗證 1／3／6 小時離散時點，禁止內插 2／4／5h 或外插超過 6h。"
                ],
                "trace_id": tid,
            }

        registry = ToolRegistry(
            provider,
            executor=self._tool_executor,
            request_as_of_utc=as_of_utc,
            trace_id=tid,
        )
        hist_res = registry.execute("get_pm25_history", {"station_id": req.station_id, "hours": 48})
        sources: list[dict[str, Any]] = [
            {
                "source_id": "AQX_P_13",
                "source_url": hist_res.get("source_url") or f"{DATASET_DETAIL_URL}/AQX_P_13",
                "retrieved_at_utc": hist_res.get("retrieved_at_utc") or datetime.now(UTC).isoformat(),
            }
        ]
        if hist_res.get("status") != "ok":
            limitations.append(f"無法取得已驗證逐時 PM2.5 歷史資料（{hist_res.get('reason') or 'unavailable'}），無法執行模型預測。")
            return 503, {
                "status": "unavailable",
                "reason": hist_res.get("reason") or "pm25_history_unavailable",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": req.station_id,
                "origin_at_utc": as_of_utc.isoformat(),
                "forecasts": [],
                "sources": sources,
                "limitations": limitations,
                "trace_id": tid,
            }

        fc_res = registry.execute(
            "forecast_pm25",
            {"station_id": req.station_id, "horizons": list(dict.fromkeys(req.horizons))},
        )
        for lim in fc_res.get("limitations") or []:
            if lim not in limitations:
                limitations.append(lim)

        if fc_res.get("status") != "ok":
            return 503, {
                "status": "unavailable",
                "reason": fc_res.get("reason") or "forecast_unavailable",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": req.station_id,
                "origin_at_utc": as_of_utc.isoformat(),
                "forecasts": [],
                "sources": sources,
                "limitations": limitations,
                "trace_id": tid,
            }

        forecasts_out: list[dict[str, Any]] = []
        has_delay_warning = False
        for fc in fc_res.get("forecasts") or []:
            if fc.get("status", "ok") != "ok":
                continue
            if fc.get("freshness_warning"):
                has_delay_warning = True
            forecasts_out.append({
                "station_id": str(fc.get("station_id") or req.station_id),
                "station_name": fc.get("station_name"),
                "horizon_hours": int(fc.get("horizon_h", fc.get("horizon_hours"))),
                "pm25_ug_m3": round(float(fc["pm25_ug_m3"]), 4),
                "unit": "μg/m³",
                "model_name": str(fc.get("model_name") or "unknown"),
                "model_version": str(fc.get("model_version") or "unknown"),
                "dataset_version": fc.get("dataset_version"),
                "feature_schema_version": fc.get("feature_schema_version"),
                "origin_at": str(fc.get("origin_at_utc") or as_of_utc.isoformat()),
                "target_at": str(fc.get("target_at_utc") or ""),
                "error_reference": fc.get("error_reference"),
                "observation_age_hours": fc.get("observation_age_hours"),
                "freshness_warning": fc.get("freshness_warning"),
                "is_official_aqi": False,
            })

        limitations.append("模型輸出為測站尺度逐時 PM2.5 預測（μg/m³），絕不等於官方未來 AQI；error_reference 為離線 Validation MAE，非校準預測區間。")
        app_status = "partial" if (has_delay_warning or len(forecasts_out) < len(set(req.horizons))) else "ok"
        return app_status_to_http_code(app_status), {
            "status": app_status,
            "data_mode": resolved_mode,
            "is_synthetic": is_synthetic,
            "station_id": req.station_id,
            "origin_at_utc": as_of_utc.isoformat(),
            "forecasts": forecasts_out,
            "sources": sources,
            "limitations": limitations,
            "trace_id": tid,
        }

    # ------------------------------------------------------------------
    # 6. POST /api/v1/activity/estimate
    # ------------------------------------------------------------------
    def estimate_activity(self, req: ActivityEstimateRequest) -> tuple[int, dict[str, Any]]:
        tid = self._new_trace_id("act")
        resolved_mode = self._resolve_mode(req.mode)
        provider, as_of_utc, is_synthetic = self._get_provider(resolved_mode, req.scenario)
        limitations = self._demo_notice(is_synthetic, req.scenario)

        # 1) 未指定族群時依安全原則回傳 needs_input（絕不擅自推定一般民眾）
        if req.population_group == "unspecified":
            return 422, {
                "status": "needs_input",
                "reason": "unspecified_population_group",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": req.station_id,
                "as_of_utc": as_of_utc.isoformat(),
                "window_comparison": None,
                "exposure_estimate": None,
                "official_guidance": None,
                "sources": [],
                "limitations": limitations + ["請先選擇活動對象為「一般民眾（general）」或「敏感族群（sensitive）」，不自行推測個人健康條件。"],
                "trace_id": tid,
            }

        # 2) 驗證候選時段嚴格位於 1/3/6h 且不超出 6h
        dedup_horizons = list(dict.fromkeys(req.candidate_horizons))
        for h in dedup_horizons:
            if h <= 0:
                return 422, {
                    "status": "needs_input",
                    "reason": "invalid_candidate_horizon",
                    "data_mode": resolved_mode,
                    "is_synthetic": is_synthetic,
                    "station_id": req.station_id,
                    "as_of_utc": as_of_utc.isoformat(),
                    "window_comparison": None,
                    "exposure_estimate": None,
                    "official_guidance": None,
                    "sources": [],
                    "limitations": limitations + [f"候選時距必須為正整數：{h}"],
                    "trace_id": tid,
                }
            if h > 6 or (float(h) + float(req.duration_hours) > 6.0 + 1e-6):
                return 422, {
                    "status": "out_of_horizon",
                    "reason": "window_exceeds_6h_horizon",
                    "data_mode": resolved_mode,
                    "is_synthetic": is_synthetic,
                    "station_id": req.station_id,
                    "as_of_utc": as_of_utc.isoformat(),
                    "window_comparison": None,
                    "exposure_estimate": None,
                    "official_guidance": None,
                    "sources": [],
                    "limitations": limitations + [
                        f"候選時段（自 +{h}h 開始、持續 {req.duration_hours:g}h）超出 6 小時已驗證模型上限，禁止外插。"
                    ],
                    "trace_id": tid,
                }
            if h not in ALLOWED_HORIZONS:
                return 422, {
                    "status": "out_of_horizon",
                    "reason": "unsupported_intermediate_horizon",
                    "data_mode": resolved_mode,
                    "is_synthetic": is_synthetic,
                    "station_id": req.station_id,
                    "as_of_utc": as_of_utc.isoformat(),
                    "window_comparison": None,
                    "exposure_estimate": None,
                    "official_guidance": None,
                    "sources": [],
                    "limitations": limitations + [
                        f"目前 W3 模型僅驗證 1／3／6 小時離散時點，不支援將未採樣的 {h}h 內插為真實預測濃度。"
                    ],
                    "trace_id": tid,
                }

        registry = ToolRegistry(
            provider,
            executor=self._tool_executor,
            request_as_of_utc=as_of_utc,
            request_population_group=req.population_group,
            max_aqi_age_hours=self._max_aqi_age_hours,
            trace_id=tid,
        )

        # 3) 取得已驗證之官方 AQI、官方指引、逐時歷史與 1/3/6h 預測
        aqi_res = registry.execute("get_official_aqi", {"station_id": req.station_id})
        guid_res: dict[str, Any] | None = None
        sources: list[dict[str, Any]] = []
        if aqi_res.get("status") == "ok":
            rec = aqi_res["record"]
            sources.append({
                "source_id": "AQX_P_432",
                "source_url": aqi_res.get("source_url") or f"{DATASET_DETAIL_URL}/AQX_P_432",
                "retrieved_at_utc": aqi_res.get("retrieved_at_utc") or datetime.now(UTC).isoformat(),
                "published_at_utc": rec.get("published_at_utc"),
            })
            guid_res = registry.execute("get_official_guidance", {"station_id": req.station_id, "population_group": req.population_group})
            sources.append({
                "source_id": OFFICIAL_AQI_SOURCE_ID,
                "source_url": OFFICIAL_AQI_SOURCE_URL,
                "retrieved_at_utc": datetime.now(UTC).isoformat(),
                "rule_version": RULE_VERSION,
                "effective_date": guid_res.get("effective_date", "2025-01-01"),
            })
            for lim in guid_res.get("limitations") or []:
                if lim not in limitations:
                    limitations.append(lim)

        hist_res = registry.execute("get_pm25_history", {"station_id": req.station_id, "hours": 48})
        sources.append({
            "source_id": "AQX_P_13",
            "source_url": hist_res.get("source_url") or f"{DATASET_DETAIL_URL}/AQX_P_13",
            "retrieved_at_utc": hist_res.get("retrieved_at_utc") or datetime.now(UTC).isoformat(),
        })
        fc_res: dict[str, Any] = {"status": "unavailable", "forecasts": []}
        if hist_res.get("status") == "ok":
            fc_res = registry.execute("forecast_pm25", {"station_id": req.station_id, "horizons": dedup_horizons})
            for lim in fc_res.get("limitations") or []:
                if lim not in limitations:
                    limitations.append(lim)

        # 4) 保守活動時段比較（僅對 1/3/6h 有效預測；duration > 1h 時嚴禁將單點預測當作連續多小時已知）
        win_comp: dict[str, Any] | None = None
        if fc_res.get("status") == "ok" and fc_res.get("forecasts"):
            win_comp = compare_windows_conservative(
                forecasts=fc_res["forecasts"],
                candidate_horizons=dedup_horizons,
                duration_hours=req.duration_hours,
            )
            if req.duration_hours > 1.0:
                win_comp["status"] = "partial"
                win_comp["reason"] = "insufficient_intermediate_horizon_coverage"
                win_comp["ranking_reliable"] = False
                win_comp.pop("preferred_horizon_hours", None)
                msg = (
                    f"活動時長為 {req.duration_hours:g}h，但 W3 僅提供離散 1／3／6h 預測點（每點最多涵蓋 1h），"
                    "缺少中間未採樣小時之實測或模型證據，絕不插值補齊亦不強制選出最佳時段。"
                )
                win_comp.setdefault("limitations", []).append(msg)
            for lim in win_comp.get("limitations") or []:
                if lim not in limitations:
                    limitations.append(lim)

        # 5) 確定性測站尺度濃度×時間估算（嚴格依單點最多涵蓋 1h、缺段標 null 不補 0）
        selected_h = (
            win_comp.get("preferred_horizon_hours")
            if (win_comp and win_comp.get("ranking_reliable") and win_comp.get("preferred_horizon_hours") is not None)
            else dedup_horizons[0]
        )
        conc_val: float | None = None
        conc_src = "unknown"
        if req.source_preference in {"auto", "forecast"} and fc_res.get("status") == "ok":
            for fc in fc_res.get("forecasts") or []:
                if fc.get("status", "ok") == "ok" and int(fc.get("horizon_h", fc.get("horizon_hours", -1))) == int(selected_h):
                    conc_val = float(fc["pm25_ug_m3"])
                    conc_src = f"model_pm25:{fc.get('model_version')} (+{selected_h}h)"
                    break
        if conc_val is None and req.source_preference in {"auto", "official_observed_pm25"} and aqi_res.get("status") == "ok":
            obs_pm = (aqi_res.get("record") or {}).get("observed_pm25_ug_m3")
            if obs_pm is not None:
                conc_val = float(obs_pm)
                conc_src = "AQX_P_432_observed_pm25"
        if conc_val is None and req.source_preference in {"auto", "history"} and hist_res.get("status") == "ok":
            ok_rows = [r for r in (hist_res.get("observations") or []) if r.get("quality_flag") == "ok" and r.get("value_ug_m3") is not None]
            if ok_rows:
                conc_val = float(ok_rows[-1]["value_ug_m3"])
                conc_src = "AQX_P_13_hourly_pm25"

        covered_slot_h = min(float(req.duration_hours), 1.0)
        segments: list[dict[str, Any]] = [
            {
                "segment_label": f"+{selected_h}h 時段（前 {covered_slot_h:g}h）",
                "station_id": req.station_id,
                "concentration_ug_m3": conc_val,
                "duration_h": round(covered_slot_h, 4),
                "unit": "μg/m³",
                "concentration_source": conc_src if conc_val is not None else "missing_concentration",
            }
        ]
        if float(req.duration_hours) > 1.0:
            rem_h = round(float(req.duration_hours) - 1.0, 4)
            segments.append({
                "segment_label": f"+{selected_h}h 後續未覆蓋區間（{rem_h:g}h，無驗證逐時預測）",
                "station_id": req.station_id,
                "concentration_ug_m3": None,
                "duration_h": rem_h,
                "unit": "μg/m³",
                "concentration_source": "unknown_unmodeled_intermediate_hour",
            })

        exposure = estimate_exposure_index_deterministic(station_id=req.station_id, segments=segments)
        exposure["segments"] = segments
        exposure["evaluated_horizon_hours"] = int(selected_h)
        for lim in exposure.get("limitations") or []:
            if lim not in limitations:
                limitations.append(lim)

        # 6) 決定整體狀態（任何來源不可用、缺模型、過期 AQI 或不完整覆蓋皆誠實降級）
        if exposure["status"] == "unavailable" and (win_comp is None or win_comp.get("status") == "unavailable"):
            app_status = "unavailable"
        elif (
            exposure["status"] == "partial"
            or (win_comp is not None and win_comp.get("status") == "partial")
            or win_comp is None
            or (guid_res is not None and guid_res.get("status") != "ok")
        ):
            app_status = "partial"
        else:
            app_status = "ok"

        return app_status_to_http_code(app_status), {
            "status": app_status,
            "data_mode": resolved_mode,
            "is_synthetic": is_synthetic,
            "station_id": req.station_id,
            "activity_type": req.activity_type,
            "population_group": req.population_group,
            "as_of_utc": as_of_utc.isoformat(),
            "window_comparison": win_comp,
            "exposure_estimate": exposure,
            "official_guidance": guid_res,
            "sources": sources,
            "limitations": limitations,
            "trace_id": tid,
        }

    # ------------------------------------------------------------------
    # 7. POST /api/v1/agent/query
    # ------------------------------------------------------------------
    def run_agent_query(self, req: AgentQueryRequest) -> tuple[int, dict[str, Any], DataMode]:
        tid = self._new_trace_id("ag")
        resolved_mode = self._resolve_mode(req.mode)
        provider, server_as_of_utc, is_synthetic = self._get_provider(resolved_mode, req.scenario)

        # Server Time Policy：live 模式強制使用伺服器受信任 now_utc，拒絕客戶端提供過舊的 as_of 冒充即時
        effective_as_of = server_as_of_utc.isoformat()
        if resolved_mode == "live" and req.as_of is not None:
            try:
                client_dt = _parse_explicit_aware_utc(req.as_of, name="as_of")
            except ValueError as exc:
                return 422, self._agent_needs_input_response(
                    tid=tid,
                    planner_mode="llm_tool_calling" if self._is_live_llm_enabled() else "rule_only",
                    message=f"as_of 時間格式不合法：{exc}",
                ), resolved_mode
            if abs((client_dt - server_as_of_utc).total_seconds()) > MAX_LIVE_AS_OF_SKEW_SECONDS:
                return 422, self._agent_needs_input_response(
                    tid=tid,
                    planner_mode="llm_tool_calling" if self._is_live_llm_enabled() else "rule_only",
                    message="即時模式（live）不接受自訂歷史基準時間 as_of，請省略 as_of 以使用受信任伺服器時間，或改用離線合成示範模式。",
                ), resolved_mode
        elif resolved_mode == "synthetic_demo" and req.as_of is not None:
            try:
                _parse_explicit_aware_utc(req.as_of, name="as_of")
            except ValueError as exc:
                return 422, self._agent_needs_input_response(
                    tid=tid,
                    planner_mode="rule_only",
                    message=f"as_of 時間格式不合法：{exc}",
                ), resolved_mode
            effective_as_of = DEMO_AS_OF_UTC

        planner: Any = RuleOnlyPlanner()
        if self._is_live_llm_enabled():
            planner = LLMToolPlanner(OpenAICompatibleLLMClient())

        agent = AirGuardAgent(
            provider,
            planner=planner,
            tool_executor=self._tool_executor,
            planner_executor=self._planner_executor,
            max_aqi_age_hours=self._max_aqi_age_hours,
        )
        query_payload: dict[str, Any] = {
            "query_text": req.query_text,
            "station_id": req.station_id,
            "city": req.city,
            "activity_type": req.activity_type,
            "population_group": req.population_group,
            "start_at": req.start_at,
            "end_at": req.end_at,
            "timezone": req.timezone,
            "as_of": effective_as_of,
        }
        report = agent.run(query_payload, trace_id=tid)
        if is_synthetic:
            for notice in self._demo_notice(True, req.scenario):
                if notice not in report["limitations"]:
                    report["limitations"].insert(0, notice)

        http_code = app_status_to_http_code(str(report.get("status") or "unavailable"))
        return http_code, report, resolved_mode

    def _agent_needs_input_response(self, *, tid: str, planner_mode: str, message: str) -> dict[str, Any]:
        return {
            "status": "needs_input",
            "planner_mode": planner_mode,
            "interpreted_request": {"raw_error": redact_sensitive_text(message)},
            "official_aqi": None,
            "official_guidance": None,
            "forecasts": [],
            "considered_windows": [],
            "exposure_estimate": None,
            "recommendation": None,
            "clarification_prompts": [redact_sensitive_text(message)],
            "sources": [],
            "limitations": [redact_sensitive_text(message)],
            "tool_trace": [],
            "verification": {"passed": True, "checks_run": ["server_time_policy"], "violations": [], "downgraded_from": None},
            "generated_at": datetime.now(UTC).isoformat(),
            "trace_id": tid,
        }
