"""W5｜AirGuard FastAPI 核心服務層（重用 W1–W4 既有資料、模型、規則與 Agent，絕不自寫第二套衝突規則）。"""
from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import math
import os
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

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
    ToolWorkerPoolExhaustedError,
    compare_windows_conservative,
    estimate_exposure_index_deterministic,
    estimate_future_activity_exposure,
    redact_sensitive_text,
)
from ..agent.adapters import resolve_trusted_forecast_service
from ..agent.domain_rules import (
    DEFAULT_MAX_AQI_AGE_HOURS,
    OFFICIAL_AQI_SOURCE_ID,
    OFFICIAL_AQI_SOURCE_URL,
)
from ..agent.tools import (
    DEFAULT_PLANNER_EXECUTOR,
    DEFAULT_TOOL_EXECUTOR,
    _parse_explicit_aware_utc,
    align_utc_hour_slot,
)
from ..baselines import ALLOWED_HORIZONS
from ..canary_model_delivery import CanaryModelRuntime
from ..hourly_collector import assess_six_station_42_feature_readiness
from ..hourly_store import HourlyStoreUnavailableError
from ..moenv import DATASET_DETAIL_URL, UTC, DataError, FetchError, resolve_api_key, validate_station_id
from ..postgres_store import create_hourly_store_from_env
from .schemas import ActivityEstimateRequest, AgentQueryRequest, DataMode, ForecastRequest
from .synthetic_demo import DEMO_AS_OF_UTC, build_synthetic_demo_provider

if TYPE_CHECKING:
    from ..ml import PM25ForecastService

API_CONTRACT_VERSION = "0.3"
DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]
MAX_LIVE_AS_OF_SKEW_SECONDS = 300.0  # live 模式僅允許 ±5 分鐘內時鐘誤差，防止以舊時間冒充即時
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
LIVE_SMOKE_ATTESTATION_SCHEMA_VERSION = "w6c.live_ml_smoke_attestation.v1"
MIN_ATTESTATION_HMAC_KEY_LEN = 32
DEFAULT_MAX_ATTESTATION_AGE_DAYS = 30


def _canonical_attestation_signing_bytes(payload: Mapping[str, Any]) -> bytes:
    """為雲端 7-Case Live ML Smoke 驗收簽章產生確定性正規化位元組（排除 hmac_sha256 本身）。"""
    signed_fields = {
        k: v
        for k, v in payload.items()
        if k != "hmac_sha256"
    }
    return json.dumps(signed_fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def build_signed_live_smoke_attestation(
    *,
    smoke_report: Mapping[str, Any],
    deployment_id: str,
    selected_manifest_sha256: str,
    parent_bundle_manifest_sha256: str,
    hmac_key: str,
    verified_at_utc: str | None = None,
) -> dict[str, Any]:
    """依已通過之 7-Case `w6c_live_ml_smoke` 報告建立綁定 Deployment ID 與模型 SHA256 之 HMAC-SHA256 驗收憑證。"""
    dep = (deployment_id or "").strip()
    if not dep:
        raise ValueError("deployment_id 不可為空")
    sel_sha = (selected_manifest_sha256 or "").strip().lower()
    par_sha = (parent_bundle_manifest_sha256 or "").strip().lower()
    if not SHA256_HEX_RE.fullmatch(sel_sha) or not SHA256_HEX_RE.fullmatch(par_sha):
        raise ValueError("selected_manifest_sha256 與 parent_bundle_manifest_sha256 必須為 64 位十六進位")
    key = (hmac_key or "").strip()
    if len(key) < MIN_ATTESTATION_HMAC_KEY_LEN:
        raise ValueError(f"hmac_key 長度至少需 {MIN_ATTESTATION_HMAC_KEY_LEN} 字元")

    if str(smoke_report.get("schema_version") or "") != "w6c.live_ml_smoke.v1":
        raise ValueError("smoke_report.schema_version 必須為 w6c.live_ml_smoke.v1")
    summary = smoke_report.get("summary") if isinstance(smoke_report.get("summary"), Mapping) else {}
    if (
        str(smoke_report.get("overall_outcome") or "") != "passed"
        or smoke_report.get("ml_live_verified") is not True
        or int(summary.get("passed") or 0) < 7
        or int(summary.get("failed") or 0) != 0
        or int(summary.get("blocked") or 0) != 0
        or int(summary.get("degraded") or 0) != 0
    ):
        raise ValueError("僅允許對完整通過（7/7 passed、0 failed/blocked/degraded）之 w6c_live_ml_smoke 報告簽發驗收憑證")

    model_ver = str(smoke_report.get("observed_model_version") or smoke_report.get("expected_model_version") or "").strip()
    if not model_ver or "synthetic" in model_ver.lower():
        raise ValueError("驗收憑證之 model_version 不可為空或合成模型")

    report_canonical = json.dumps(smoke_report, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    report_sha = hashlib.sha256(report_canonical).hexdigest()
    ver_ts = _parse_explicit_aware_utc(
        verified_at_utc or smoke_report.get("executed_at_utc") or datetime.now(UTC).isoformat(),
        name="verified_at_utc",
    ).isoformat()

    payload: dict[str, Any] = {
        "schema_version": LIVE_SMOKE_ATTESTATION_SCHEMA_VERSION,
        "smoke_report_schema": "w6c.live_ml_smoke.v1",
        "smoke_report_sha256": report_sha,
        "deployment_id": dep,
        "model_version": model_ver,
        "selected_manifest_sha256": sel_sha,
        "parent_bundle_manifest_sha256": par_sha,
        "overall_outcome": "passed",
        "smoke_passed_count": int(summary.get("passed") or 0),
        "smoke_failed_count": 0,
        "smoke_blocked_count": 0,
        "smoke_degraded_count": 0,
        "verified_at_utc": ver_ts,
    }
    sig = hmac.new(key.encode("utf-8"), _canonical_attestation_signing_bytes(payload), hashlib.sha256).hexdigest()
    payload["hmac_sha256"] = sig
    return payload


def verify_live_ml_smoke_attestation(
    attestation: Mapping[str, Any] | None,
    *,
    hmac_key: str | None,
    current_deployment_id: str | None,
    loaded_model_version: str | None,
    loaded_selected_manifest_sha256: str | None,
    loaded_parent_manifest_sha256: str | None,
    server_now_utc: datetime,
    max_age_days: int = DEFAULT_MAX_ATTESTATION_AGE_DAYS,
) -> tuple[bool, str]:
    """嚴格驗證綁定 Deployment ID、模型 SHA256 與雲端 7-Case Smoke 之 HMAC 驗收憑證。

    絕不接受普通布林環境變數或未簽章／跨部署／錯模型 SHA 的憑證。
    """
    if not isinstance(attestation, Mapping) or not attestation:
        return False, "not_attested"

    key = (hmac_key or "").strip()
    if len(key) < MIN_ATTESTATION_HMAC_KEY_LEN:
        return False, "attestation_hmac_key_missing"

    cur_dep = (current_deployment_id or "").strip()
    if not cur_dep:
        return False, "deployment_id_missing"

    if str(attestation.get("schema_version") or "") != LIVE_SMOKE_ATTESTATION_SCHEMA_VERSION:
        return False, "attestation_schema_invalid"
    if str(attestation.get("smoke_report_schema") or "") != "w6c.live_ml_smoke.v1":
        return False, "attestation_smoke_schema_invalid"

    raw_sig = str(attestation.get("hmac_sha256") or "").strip().lower()
    if not SHA256_HEX_RE.fullmatch(raw_sig):
        return False, "attestation_signature_invalid"
    expected_sig = hmac.new(
        key.encode("utf-8"),
        _canonical_attestation_signing_bytes(attestation),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(raw_sig, expected_sig):
        return False, "attestation_signature_invalid"

    if (
        str(attestation.get("overall_outcome") or "") != "passed"
        or int(attestation.get("smoke_passed_count") or 0) < 7
        or int(attestation.get("smoke_failed_count") or 0) != 0
        or int(attestation.get("smoke_blocked_count") or 0) != 0
        or int(attestation.get("smoke_degraded_count") or 0) != 0
        or not SHA256_HEX_RE.fullmatch(str(attestation.get("smoke_report_sha256") or "").strip().lower())
    ):
        return False, "attestation_smoke_incomplete"

    if str(attestation.get("deployment_id") or "").strip() != cur_dep:
        return False, "deployment_id_mismatch"

    att_mv = str(attestation.get("model_version") or "").strip()
    cur_mv = str(loaded_model_version or "").strip()
    if not att_mv or not cur_mv or "synthetic" in att_mv.lower() or att_mv != cur_mv:
        return False, "model_version_mismatch"

    att_sel = str(attestation.get("selected_manifest_sha256") or "").strip().lower()
    cur_sel = str(loaded_selected_manifest_sha256 or "").strip().lower()
    att_par = str(attestation.get("parent_bundle_manifest_sha256") or "").strip().lower()
    cur_par = str(loaded_parent_manifest_sha256 or "").strip().lower()
    if (
        not SHA256_HEX_RE.fullmatch(att_sel)
        or not SHA256_HEX_RE.fullmatch(cur_sel)
        or att_sel != cur_sel
        or not SHA256_HEX_RE.fullmatch(att_par)
        or not SHA256_HEX_RE.fullmatch(cur_par)
        or att_par != cur_par
    ):
        return False, "model_manifest_sha_mismatch"

    try:
        ver_dt = _parse_explicit_aware_utc(attestation.get("verified_at_utc"), name="verified_at_utc")
    except ValueError:
        return False, "attestation_timestamp_invalid"

    age_sec = (server_now_utc - ver_dt).total_seconds()
    if age_sec < -MAX_LIVE_AS_OF_SKEW_SECONDS:
        return False, "attestation_timestamp_future"
    if age_sec > float(max(1, int(max_age_days))) * 86400.0:
        return False, "attestation_expired"

    return True, "verified_7case_smoke"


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
        private_model_runtime: CanaryModelRuntime | None = None,
        expected_manifest_sha256: str | None = None,
        expected_model_version: str | None = None,
        allow_synthetic_model_bundle: bool = False,
        hourly_store: Any = None,
        env_file: Path | str | None = None,
        tool_executor: BoundedTimeoutExecutor | None = None,
        planner_executor: BoundedTimeoutExecutor | None = None,
        max_aqi_age_hours: int = DEFAULT_MAX_AQI_AGE_HOURS,
        now_fn: Callable[[], datetime] | None = None,
        history_range_timeout_sec: float = 10.0,
        health_freshness_cache_ttl_sec: float = 60.0,
        deployment_id: str | None = None,
        live_smoke_attestation: Mapping[str, Any] | None = None,
        attestation_hmac_key: str | None = None,
    ) -> None:
        if (
            isinstance(history_range_timeout_sec, bool)
            or not isinstance(history_range_timeout_sec, (int, float))
            or not math.isfinite(float(history_range_timeout_sec))
            or float(history_range_timeout_sec) <= 0.0
        ):
            raise ValueError("history_range_timeout_sec 必須為有限正數")
        self._env_file = Path(env_file) if env_file is not None else None
        self._tool_executor = tool_executor or DEFAULT_TOOL_EXECUTOR
        self._planner_executor = planner_executor or DEFAULT_PLANNER_EXECUTOR
        self._max_aqi_age_hours = max_aqi_age_hours
        self._history_range_timeout_sec = float(history_range_timeout_sec)
        self._health_freshness_cache_ttl_sec = max(0.0, float(health_freshness_cache_ttl_sec))
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._deployment_id_override = deployment_id
        self._live_smoke_attestation_override = dict(live_smoke_attestation) if live_smoke_attestation is not None else None
        self._attestation_hmac_key_override = attestation_hmac_key
        self._bundle_lock = threading.Lock()
        self._bundle_checked = False
        self._ml_runtime_missing = False
        self._model_bundle_present = False
        self._manifest_pinned = False
        self._model_is_synthetic_test = False
        self._model_rejection_reason: str | None = None
        self._model_nvidia_cuda_mib: float | None = None
        self._loaded_model_version: str | None = None
        self._loaded_selected_manifest_sha256: str | None = None
        self._loaded_parent_manifest_sha256: str | None = None
        self._expected_manifest_sha256 = expected_manifest_sha256
        self._expected_model_version = expected_model_version
        self._allow_synthetic_model_bundle = bool(allow_synthetic_model_bundle)
        self._freshness_lock = threading.Lock()
        self._freshness_cache: tuple[float, bool, str, str | None] | None = None
        if hourly_store is not None:
            self._hourly_store = hourly_store
            self._hourly_store_meta: dict[str, Any] = {
                "configured": True,
                "backend": type(hourly_store).__name__,
                "status": "injected",
            }
        else:
            env_store, env_store_meta = create_hourly_store_from_env(default_auto_migrate=False)
            self._hourly_store = env_store
            self._hourly_store_meta = env_store_meta
        self._forecast_service: PM25ForecastService | None = None
        self._private_model_runtime: CanaryModelRuntime | None = private_model_runtime
        if self._private_model_runtime is None and model_bundle_dir is None:
            env_delivery = (
                os.environ.get("AIRGUARD_MODEL_DELIVERY_SOURCE")
                or os.environ.get("AIRGUARD_CANARY_MODEL_SOURCE")
                or ""
            ).strip().lower()
            if env_delivery and env_delivery != "disabled":
                self._private_model_runtime = CanaryModelRuntime(
                    source_type=env_delivery,
                    expected_manifest_sha256=expected_manifest_sha256,
                    expected_model_version=expected_model_version,
                    allow_synthetic_for_tests=allow_synthetic_model_bundle,
                )
        self._model_bundle_dir = None if self._private_model_runtime is not None else self._discover_model_bundle(model_bundle_dir)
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

    def _extract_history_sources(self, hist_res: Mapping[str, Any]) -> list[dict[str, Any]]:
        """依逐時歷史工具實際融合結果建立真實來源陣列（絕不對純 AQX_P_432 或空結果捏造 AQX_P_13）。"""
        raw_sources = hist_res.get("sources")
        if isinstance(raw_sources, list):
            out: list[dict[str, Any]] = []
            for entry in raw_sources:
                if not isinstance(entry, Mapping):
                    continue
                sid = str(entry.get("source_id") or "").strip()
                if not sid:
                    continue
                item: dict[str, Any] = {
                    "source_id": sid,
                    "source_url": str(entry.get("source_url") or f"{DATASET_DETAIL_URL}/{sid}"),
                    "retrieved_at_utc": str(entry.get("retrieved_at_utc") or datetime.now(UTC).isoformat()),
                }
                if entry.get("published_at_utc") is not None:
                    item["published_at_utc"] = entry["published_at_utc"]
                if entry.get("observation_count") is not None:
                    item["observation_count"] = int(entry["observation_count"])
                out.append(item)
            return out

        # 向後相容舊版僅回傳單一 source_id 之 provider（若 source_id 為空亦不捏造）
        single_src = str(hist_res.get("source_id") or "").strip()
        if not single_src:
            return []
        return [
            {
                "source_id": single_src,
                "source_url": str(hist_res.get("source_url") or f"{DATASET_DETAIL_URL}/{single_src}"),
                "retrieved_at_utc": str(hist_res.get("retrieved_at_utc") or datetime.now(UTC).isoformat()),
            }
        ]

    @staticmethod
    def _merge_sources(existing: list[dict[str, Any]], additions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """合併多工具來源清單，以 (source_id, source_url) 去重並保留較豐富之 published_at／observation_count 欄位。"""
        merged = [dict(x) for x in existing]
        by_key: dict[tuple[str, str], int] = {
            (str(x.get("source_id") or ""), str(x.get("source_url") or "")): idx
            for idx, x in enumerate(merged)
        }
        for add in additions:
            key = (str(add.get("source_id") or ""), str(add.get("source_url") or ""))
            if not key[0]:
                continue
            if key in by_key:
                cur = merged[by_key[key]]
                if cur.get("published_at_utc") is None and add.get("published_at_utc") is not None:
                    cur["published_at_utc"] = add["published_at_utc"]
                if add.get("observation_count") is not None:
                    cur["observation_count"] = add["observation_count"]
            else:
                by_key[key] = len(merged)
                merged.append(dict(add))
        return merged

    def _get_trusted_forecast_service(self) -> PM25ForecastService | None:
        """載入可信任之 W3 模型封包（支援私有遠端交付 CanaryModelRuntime 或本機 resolve_trusted_forecast_service 單一信任根）。"""
        if self._private_model_runtime is not None:
            svc, st = self._private_model_runtime.ensure_loaded()
            with self._bundle_lock:
                self._forecast_service = svc
                self._model_bundle_present = bool(
                    st.get("model_bundle_ready")
                    or st.get("selected_manifest_sha256") is not None
                    or svc is not None
                )
                self._manifest_pinned = bool(
                    svc is not None
                    and bool(st.get("selected_manifest_sha256"))
                    and bool(st.get("parent_bundle_manifest_sha256"))
                )
                self._model_is_synthetic_test = bool(st.get("is_synthetic_model", False))
                rej = st.get("rejection_reason")
                self._ml_runtime_missing = rej == "ml_runtime_not_installed"
                self._model_rejection_reason = str(rej) if rej else None
                raw_cuda = st.get("nvidia_cuda_mib")
                self._model_nvidia_cuda_mib = float(raw_cuda) if isinstance(raw_cuda, (int, float)) else None
                self._loaded_model_version = str(st.get("model_version") or "").strip() or None
                self._loaded_selected_manifest_sha256 = str(st.get("selected_manifest_sha256") or "").strip().lower() or None
                self._loaded_parent_manifest_sha256 = str(st.get("parent_bundle_manifest_sha256") or "").strip().lower() or None
            return svc

        if self._bundle_checked:
            return self._forecast_service
        with self._bundle_lock:
            if self._bundle_checked:
                return self._forecast_service
            svc, meta = resolve_trusted_forecast_service(
                self._model_bundle_dir,
                expected_manifest_sha256=self._expected_manifest_sha256,
                expected_model_version=self._expected_model_version,
                allow_synthetic_model_bundle=self._allow_synthetic_model_bundle,
            )
            self._forecast_service = svc
            self._model_bundle_present = bool(meta["bundle_present"])
            self._manifest_pinned = bool(meta["manifest_pinned"])
            self._model_is_synthetic_test = bool(meta["is_synthetic_test"])
            self._ml_runtime_missing = bool(meta["ml_runtime_missing"])
            self._model_rejection_reason = meta["rejection_reason"]
            self._bundle_checked = True
            return self._forecast_service

    def _load_live_smoke_attestation(self) -> tuple[Mapping[str, Any] | None, str | None, str | None]:
        """載入部署綁定之 7-Case Live ML Smoke 簽章憑證、HMAC 金鑰與當前 Deployment ID。"""
        dep_id = (
            self._deployment_id_override
            if self._deployment_id_override is not None
            else os.environ.get("VERCEL_DEPLOYMENT_ID", "")
        ).strip() or None
        hmac_key = (
            self._attestation_hmac_key_override
            if self._attestation_hmac_key_override is not None
            else os.environ.get("AIRGUARD_ATTESTATION_HMAC_KEY", "")
        ).strip() or None

        if self._live_smoke_attestation_override is not None:
            return self._live_smoke_attestation_override, hmac_key, dep_id

        raw_json = (os.environ.get("AIRGUARD_LIVE_SMOKE_ATTESTATION_JSON") or "").strip()
        if not raw_json:
            att_path = (os.environ.get("AIRGUARD_LIVE_SMOKE_ATTESTATION_PATH") or "").strip()
            if att_path:
                try:
                    p = Path(att_path)
                    if p.is_file():
                        raw_json = p.read_text(encoding="utf-8").strip()
                except OSError:
                    return None, hmac_key, dep_id
        if not raw_json:
            return None, hmac_key, dep_id
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError:
            return None, hmac_key, dep_id
        return (parsed if isinstance(parsed, Mapping) else None), hmac_key, dep_id

    def _check_hourly_history_freshness(self) -> tuple[bool, str, str | None]:
        """唯讀檢核臺中六站逐時觀測新鮮度與 42 維因果特徵就緒度（帶短 TTL 快取，失敗一律 fail-closed）。

        絕不因資料庫連通成功就回報 True；僅在全部六站（28,29,30,31,32,88）皆滿足
        freshness <= 2.0h、valid_history_24h >= 6 且 42 維特徵組裝合法時，才回報 `hourly_history_fresh_verified=True`。
        """
        base_status = str(self._hourly_store_meta.get("status") or "not_configured")
        if self._hourly_store is None or base_status == "invalid_config":
            return False, base_status, None

        now_mono = time.monotonic()
        with self._freshness_lock:
            if self._freshness_cache is not None and self._health_freshness_cache_ttl_sec > 0.0:
                cached_ts, cached_ok, cached_status, cached_overall = self._freshness_cache
                if (now_mono - cached_ts) < self._health_freshness_cache_ttl_sec:
                    return cached_ok, cached_status, cached_overall

        try:
            server_now = _parse_explicit_aware_utc(self._now_fn(), name="server_time_utc")
            verdict = assess_six_station_42_feature_readiness(
                self._hourly_store,
                as_of_utc=server_now,
            )
            overall = str(verdict.get("overall_status") or "failed")
            ready = bool(verdict.get("all_stations_42_features_ready")) and overall in {
                "ready_with_missing_long_lags",
                "ready_full_lags",
            }
            eff_status = overall
        except (HourlyStoreUnavailableError, ValueError, OSError):
            ready = False
            eff_status = "unavailable"
            overall = "unavailable"

        with self._freshness_lock:
            self._freshness_cache = (now_mono, ready, eff_status, overall)
        return ready, eff_status, overall

    def _resolve_mode(self, requested_mode: DataMode | None) -> DataMode:
        return requested_mode or self._default_mode

    def _get_provider(
        self, mode: DataMode, scenario: str | None
    ) -> tuple[DataToolProvider, datetime, datetime, bool]:
        """回傳 (provider, server_time_utc, forecast_origin_utc, is_synthetic)。

        - server_time_utc：精確伺服器當前時間（供官方 AQI 新鮮度與歷史上限驗證）。
        - forecast_origin_utc：對齊已完成 UTC 整點時槽（供 W3 逐時特徵查詢），絕不允許客戶端或 LLM 自行覆寫。
        絕不在 live 模式偷偷改用合成資料。
        """
        if mode == "synthetic_demo":
            demo_dt = datetime.fromisoformat(DEMO_AS_OF_UTC)
            return (
                build_synthetic_demo_provider(scenario or "normal"),
                demo_dt,
                align_utc_hour_slot(demo_dt),
                True,
            )
        server_now = _parse_explicit_aware_utc(self._now_fn(), name="server_time_utc")
        fc_origin = align_utc_hour_slot(server_now)
        if self._live_provider_override is not None:
            return self._live_provider_override, server_now, fc_origin, False
        if self._live_provider_instance is None:
            if self._private_model_runtime is not None:
                parent_svc = self

                class _PrivateRuntimeLiveProvider(LiveW1W3ToolProvider):
                    """透過 CanaryModelRuntime 動態解析受信任模型服務（支援暫時性下載失敗後之有界冷卻自動復原）。"""

                    def _get_forecast_service(self) -> Any | None:
                        resolved = parent_svc._get_trusted_forecast_service()
                        self._model_unavailable_reason = (
                            None if resolved is not None else (parent_svc._model_rejection_reason or "model_bundle_untrusted")
                        )
                        return resolved

                self._live_provider_instance = _PrivateRuntimeLiveProvider(
                    forecast_service=None,
                    model_bundle_dir=None,
                    model_unavailable_reason=self._model_rejection_reason or "model_bundle_untrusted",
                    hourly_store=self._hourly_store,
                    env_file=self._env_file,
                )
            else:
                forecast_svc = self._get_trusted_forecast_service()
                self._live_provider_instance = LiveW1W3ToolProvider(
                    forecast_service=forecast_svc,
                    model_bundle_dir=None,
                    model_unavailable_reason=self._model_rejection_reason,
                    hourly_store=self._hourly_store,
                    env_file=self._env_file,
                )
        return self._live_provider_instance, server_now, fc_origin, False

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
        if is_synthetic:
            moenv_ready = True
        elif self._live_provider_override is None:
            moenv_ready = self._has_moenv_api_key()
        elif bool(getattr(self._live_provider_override, "requires_moenv_api_key", False)):
            moenv_ready = (
                getattr(self._live_provider_override, "_client", None) is not None
                or self._has_moenv_api_key()
            )
        else:
            moenv_ready = True
        trusted_svc = None if is_synthetic else self._get_trusted_forecast_service()
        model_ready = True if is_synthetic else (trusted_svc is not None)
        llm_ready = self._is_live_llm_enabled()
        planner_mode = "llm_tool_calling" if llm_ready else "rule_only"

        if is_synthetic:
            model_bundle_present = True
            manifest_pinned = False
            model_trust_status = "synthetic_demo"
            model_rejection_reason: str | None = None
        else:
            model_bundle_present = self._model_bundle_present
            manifest_pinned = self._manifest_pinned
            model_rejection_reason = self._model_rejection_reason
            if trusted_svc is not None:
                model_trust_status = "verified_synthetic_test" if self._model_is_synthetic_test else "verified_pinned"
            elif self._ml_runtime_missing:
                model_trust_status = "ml_runtime_not_installed"
            elif not self._model_bundle_present:
                model_trust_status = "missing"
            else:
                model_trust_status = "untrusted"

        notes: list[str] = []
        if is_synthetic:
            notes.append("目前為離線合成示範模式（synthetic_demo），供無金鑰展示與自動化測試，非即時環境部監測。")
        else:
            if not moenv_ready:
                notes.append("伺服器未設定 MOENV_API_KEY，正式模式（live）資料端點將安全降級為 unavailable。")
            if not model_ready:
                if self._ml_runtime_missing:
                    notes.append("目前執行環境未安裝 W3 ML 推論套件，正式模式預測端點將安全降級為 unavailable。")
                elif self._model_rejection_reason == "model_manifest_sha256_required":
                    notes.append("正式模式載入非合成模型封包必須設定負責人核准之 AIRGUARD_MODEL_MANIFEST_SHA256，未鎖定前已安全降級為 unavailable。")
                elif self._model_rejection_reason == "model_manifest_sha256_invalid_format":
                    notes.append("AIRGUARD_MODEL_MANIFEST_SHA256 格式不合法（須為 64 位十六進位），已安全降級為 unavailable。")
                elif self._model_rejection_reason == "model_parent_manifest_sha256_invalid_format":
                    notes.append("AIRGUARD_MODEL_PARENT_MANIFEST_SHA256 格式不合法（須為 64 位十六進位），已安全降級為 unavailable。")
                elif self._model_rejection_reason == "model_bundle_incomplete_taichung6":
                    notes.append("模型封包未完整涵蓋臺中六站 × 1/3/6h（18 組）契約，已安全降級為 unavailable。")
                elif self._model_rejection_reason == "model_runtime_incompatible":
                    notes.append("模型封包反序列化與目前執行期 ABI 不相容，已安全降級為 unavailable。")
                elif self._model_rejection_reason == "model_bundle_untrusted":
                    notes.append("模型封包未通過 Manifest SHA256、檔案完整性或信任政策驗證，已安全降級為 unavailable。")
                else:
                    notes.append("伺服器尚未載入可信任之 W3 本機模型封包，正式模式預測端點將安全降級為 unavailable。")
        if not llm_ready:
            notes.append("未啟用外部 LLM API Key，Agent 採確定性 Rule-only 模式運作（絕不將 Mock LLM 冒稱為真實 LLM）。")

        hourly_store_configured = bool(self._hourly_store_meta.get("configured", False))
        hourly_store_backend = str(self._hourly_store_meta.get("backend") or "none")
        if is_synthetic:
            hourly_history_fresh_verified = False
            hourly_store_status = str(self._hourly_store_meta.get("status") or "not_configured")
            linux_abi_verified = False
            ml_runtime_ready = False
            ml_live_verified = False
            ml_live_verification_reason = "synthetic_demo"
        else:
            hourly_history_fresh_verified, hourly_store_status, _feat_overall = self._check_hourly_history_freshness()
            linux_abi_verified = bool(
                trusted_svc is not None
                and self._private_model_runtime is not None
                and not self._model_is_synthetic_test
                and manifest_pinned
                and sys.platform.startswith("linux")
                and self._model_nvidia_cuda_mib == 0.0
            )
            ml_runtime_ready = bool(
                moenv_ready
                and model_ready
                and manifest_pinned
                and model_trust_status == "verified_pinned"
                and model_rejection_reason is None
                and linux_abi_verified
                and hourly_store_configured
                and hourly_history_fresh_verified
            )
            if not ml_runtime_ready:
                ml_live_verified = False
                ml_live_verification_reason = "runtime_not_ready"
            else:
                att_obj, att_key, cur_dep_id = self._load_live_smoke_attestation()
                server_now = _parse_explicit_aware_utc(self._now_fn(), name="server_time_utc")
                ml_live_verified, ml_live_verification_reason = verify_live_ml_smoke_attestation(
                    att_obj,
                    hmac_key=att_key,
                    current_deployment_id=cur_dep_id,
                    loaded_model_version=self._loaded_model_version,
                    loaded_selected_manifest_sha256=self._loaded_selected_manifest_sha256,
                    loaded_parent_manifest_sha256=self._loaded_parent_manifest_sha256,
                    server_now_utc=server_now,
                )

        overall = "ok" if (is_synthetic or moenv_ready) else "degraded"
        return 200, {
            "status": overall,
            "api_version": API_CONTRACT_VERSION,
            "data_mode": resolved_mode,
            "is_synthetic": is_synthetic,
            "readiness": {
                "moenv_ready": moenv_ready,
                "model_bundle_ready": model_ready,
                "model_bundle_present": model_bundle_present,
                "manifest_pinned": manifest_pinned,
                "model_trust_status": model_trust_status,
                "model_rejection_reason": model_rejection_reason,
                "linux_abi_verified": linux_abi_verified,
                "hourly_history_fresh_verified": hourly_history_fresh_verified,
                "hourly_store_configured": hourly_store_configured,
                "hourly_store_backend": hourly_store_backend,
                "hourly_store_status": hourly_store_status,
                "ml_runtime_ready": ml_runtime_ready,
                "ml_live_verified": ml_live_verified,
                "ml_live_verification_reason": ml_live_verification_reason,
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
        provider, as_of_utc, _fc_origin, is_synthetic = self._get_provider(resolved_mode, scenario)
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
        provider, as_of_utc, _fc_origin, is_synthetic = self._get_provider(resolved_mode, scenario)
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
        provider, as_of_utc, _fc_origin, is_synthetic = self._get_provider(resolved_mode, scenario)
        try:
            sid = validate_station_id(station_id)
            if not isinstance(hours, int) or isinstance(hours, bool) or not (1 <= hours <= 168):
                raise ValueError("hours 必須為 1..168 的整數")
            start_dt = _parse_explicit_aware_utc(start_at, name="start_at") if start_at else None
            end_dt = _parse_explicit_aware_utc(end_at, name="end_at") if end_at else None
        except ValueError as exc:
            return 422, {
                "status": "needs_input",
                "reason": "invalid_history_parameters",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": str(station_id),
                "as_of_utc": as_of_utc.isoformat(),
                "averaging_window": "hourly",
                "unit": "μg/m³",
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "sources": [],
                "limitations": [str(exc)],
                "trace_id": tid,
            }

        # 嚴格檢查未來時間與單側／雙側 168h 時間窗上限
        if (start_dt is not None and start_dt > as_of_utc) or (end_dt is not None and end_dt > as_of_utc):
            return 422, {
                "status": "out_of_horizon",
                "reason": "future_history_timestamp_rejected",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": sid,
                "as_of_utc": as_of_utc.isoformat(),
                "averaging_window": "hourly",
                "unit": "μg/m³",
                "observations": [],
                "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "sources": [],
                "limitations": ["歷史查詢 start_at／end_at 不可晚於伺服器基準時間（未來時段請使用 /api/v1/forecast）。"],
                "trace_id": tid,
            }

        eff_start: datetime | None = None
        eff_end: datetime | None = None
        if start_dt is not None or end_dt is not None:
            eff_end = end_dt if end_dt is not None else as_of_utc
            eff_start = start_dt if start_dt is not None else (eff_end - timedelta(hours=hours))
            if eff_end < eff_start:
                return 422, {
                    "status": "needs_input",
                    "reason": "invalid_time_range",
                    "data_mode": resolved_mode,
                    "is_synthetic": is_synthetic,
                    "station_id": sid,
                    "as_of_utc": as_of_utc.isoformat(),
                    "averaging_window": "hourly",
                    "unit": "μg/m³",
                    "observations": [],
                    "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                    "sources": [],
                    "limitations": ["end_at 不可早於 start_at。"],
                    "trace_id": tid,
                }
            if (eff_end - eff_start).total_seconds() > 168 * 3600 + 1e-6:
                return 422, {
                    "status": "needs_input",
                    "reason": "history_window_exceeds_168h",
                    "data_mode": resolved_mode,
                    "is_synthetic": is_synthetic,
                    "station_id": sid,
                    "as_of_utc": as_of_utc.isoformat(),
                    "averaging_window": "hourly",
                    "unit": "μg/m³",
                    "observations": [],
                    "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                    "sources": [],
                    "limitations": ["歷史查詢時間窗（含單側提供 start_at 至基準時間之區間）不可超過 168 小時。"],
                    "trace_id": tid,
                }

        limitations = self._demo_notice(is_synthetic, scenario)
        requested_range: dict[str, str] | None = (
            {"start_at_utc": eff_start.isoformat(), "end_at_utc": eff_end.isoformat()}
            if (eff_start is not None and eff_end is not None)
            else None
        )
        accessible_range: dict[str, str] | None = None

        if eff_start is not None and eff_end is not None:
            range_fn = getattr(provider, "fetch_pm25_history_range", None)
            if not callable(range_fn):
                limitations.append("目前後端歷史資料來源不支援自訂歷史時間區間查詢（historical_range_not_supported），絕不誤報為該時段無觀測值。")
                return 503, {
                    "status": "unavailable",
                    "reason": "historical_range_not_supported",
                    "data_mode": resolved_mode,
                    "is_synthetic": is_synthetic,
                    "station_id": sid,
                    "as_of_utc": as_of_utc.isoformat(),
                    "requested_range": requested_range,
                    "accessible_range": None,
                    "averaging_window": "hourly",
                    "unit": "μg/m³",
                    "observations": [],
                    "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                    "sources": [],
                    "limitations": limitations,
                    "trace_id": tid,
                }
            default_sources = [
                {
                    "source_id": "AQX_P_13",
                    "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
                    "retrieved_at_utc": datetime.now(UTC).isoformat(),
                }
            ]
            try:
                range_kwargs: dict[str, Any] = {
                    "station_id": sid,
                    "start_at_utc": eff_start,
                    "end_at_utc": eff_end,
                    "timeout_sec": self._history_range_timeout_sec,
                }
                try:
                    if "as_of_utc" in inspect.signature(range_fn).parameters:
                        range_kwargs["as_of_utc"] = as_of_utc
                except (TypeError, ValueError):
                    pass
                res = self._tool_executor.run_with_deadline(
                    lambda: range_fn(**range_kwargs),
                    timeout_sec=self._history_range_timeout_sec,
                    label=f"{tid}:history_range",
                )
            except TimeoutError:
                limitations.append(
                    f"歷史區間查詢超過時間上限（{self._history_range_timeout_sec:g}s，history_range_timeout），已安全降級且絕不補 0。"
                )
                return 503, {
                    "status": "unavailable",
                    "reason": "history_range_timeout",
                    "data_mode": resolved_mode,
                    "is_synthetic": is_synthetic,
                    "station_id": sid,
                    "as_of_utc": as_of_utc.isoformat(),
                    "requested_range": requested_range,
                    "accessible_range": None,
                    "averaging_window": "hourly",
                    "unit": "μg/m³",
                    "observations": [],
                    "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                    "sources": default_sources,
                    "limitations": limitations,
                    "trace_id": tid,
                }
            except ToolWorkerPoolExhaustedError:
                limitations.append(
                    "跨請求歷史查詢執行緒配額已滿（history_worker_pool_exhausted），請稍後重試，絕不無界建立背景執行緒。"
                )
                return 503, {
                    "status": "unavailable",
                    "reason": "history_worker_pool_exhausted",
                    "data_mode": resolved_mode,
                    "is_synthetic": is_synthetic,
                    "station_id": sid,
                    "as_of_utc": as_of_utc.isoformat(),
                    "requested_range": requested_range,
                    "accessible_range": None,
                    "averaging_window": "hourly",
                    "unit": "μg/m³",
                    "observations": [],
                    "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                    "sources": default_sources,
                    "limitations": limitations,
                    "trace_id": tid,
                }
            except HourlyStoreUnavailableError as exc:
                limitations.append(
                    f"逐時觀測持久資料庫目前無法存取（{exc.reason}），已安全降級且絕不洩露連線細節或補 0。"
                )
                return 503, {
                    "status": "unavailable",
                    "reason": exc.reason,
                    "data_mode": resolved_mode,
                    "is_synthetic": is_synthetic,
                    "station_id": sid,
                    "as_of_utc": as_of_utc.isoformat(),
                    "requested_range": requested_range,
                    "accessible_range": None,
                    "averaging_window": "hourly",
                    "unit": "μg/m³",
                    "observations": [],
                    "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                    "sources": [],
                    "limitations": limitations,
                    "trace_id": tid,
                }
            except (FetchError, DataError, OSError):
                # 僅將可預期之上游資料擷取／解析失敗降級為 503（不洩露例外明細、金鑰或路徑）；真正未預期程式缺陷仍交由 500 handler
                limitations.append(
                    "上游歷史資料來源暫時無法存取或回應資料異常（history_upstream_unavailable），已安全降級且絕不補 0。"
                )
                return 503, {
                    "status": "unavailable",
                    "reason": "history_upstream_unavailable",
                    "data_mode": resolved_mode,
                    "is_synthetic": is_synthetic,
                    "station_id": sid,
                    "as_of_utc": as_of_utc.isoformat(),
                    "requested_range": requested_range,
                    "accessible_range": None,
                    "averaging_window": "hourly",
                    "unit": "μg/m³",
                    "observations": [],
                    "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                    "sources": default_sources,
                    "limitations": limitations,
                    "trace_id": tid,
                }
            accessible_range = res.get("accessible_range")
        else:
            registry = ToolRegistry(
                provider,
                executor=self._tool_executor,
                request_as_of_utc=as_of_utc,
                trace_id=tid,
            )
            res = registry.execute("get_pm25_history", {"station_id": sid, "hours": hours})

        sources = self._extract_history_sources(res)
        if res.get("status") != "ok":
            err_reason = str(res.get("reason") or "unavailable")
            if err_reason == "historical_range_not_supported":
                span_txt = (
                    f"（目前資料來源可存取範圍：{accessible_range['min_observed_at_utc']} ～ {accessible_range['max_observed_at_utc']}）"
                    if isinstance(accessible_range, Mapping)
                    else ""
                )
                limitations.append(
                    f"查詢之歷史區間超出目前資料來源可存取範圍（historical_range_not_supported）{span_txt}；"
                    "不將資料來源無法存取誤報為該時段不存在觀測值。"
                )
            else:
                limitations.append(f"逐時 PM2.5 歷史資料無法取得（{err_reason}），缺值絕不補 0。")
            return 503, {
                "status": "unavailable",
                "reason": err_reason,
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": sid,
                "as_of_utc": as_of_utc.isoformat(),
                "requested_range": requested_range,
                "accessible_range": accessible_range,
                "averaging_window": "hourly",
                "unit": "μg/m³",
                "observations": [],
                "quality": res.get("quality") or {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                "sources": sources,
                "limitations": limitations,
                "trace_id": tid,
            }

        obs = list(res.get("observations") or [])
        if accessible_range is None and obs:
            obs_times = [str(r.get("observed_at_utc")) for r in obs if r.get("observed_at_utc")]
            if obs_times:
                accessible_range = {
                    "min_observed_at_utc": min(obs_times),
                    "max_observed_at_utc": max(obs_times),
                }
        ok_cnt = sum(1 for r in obs if r.get("quality_flag") == "ok" and r.get("value_ug_m3") is not None)
        invalid_cnt = sum(1 for r in obs if r.get("quality_flag") == "invalid")
        missing_cnt = sum(
            1
            for r in obs
            if r.get("quality_flag") == "missing"
            or (r.get("quality_flag") != "invalid" and r.get("value_ug_m3") is None)
        )
        slots = len(obs)
        qual = {
            "slots": slots,
            "ok": ok_cnt,
            "missing": missing_cnt,
            "invalid": invalid_cnt,
            "valid_ratio": round(ok_cnt / slots, 4) if slots > 0 else None,
        }
        partial_tail = False
        if (
            eff_end is not None
            and isinstance(accessible_range, Mapping)
            and isinstance(accessible_range.get("max_observed_at_utc"), str)
        ):
            try:
                max_avail_dt = _parse_explicit_aware_utc(
                    accessible_range["max_observed_at_utc"], name="max_observed_at_utc"
                )
                if eff_end > max_avail_dt:
                    partial_tail = True
            except ValueError:
                partial_tail = False

        out_reason: str | None = None
        if slots == 0 or ok_cnt == 0:
            app_status = "unavailable"
            out_reason = "no_valid_observations"
            limitations.append("查詢範圍內沒有任何有效逐時 PM2.5 觀測值，絕不以 0 填補。")
        elif missing_cnt > 0 or invalid_cnt > 0 or partial_tail:
            app_status = "partial"
            if partial_tail:
                out_reason = "partial_temporal_coverage"
                limitations.append(
                    f"資料來源目前最新僅涵蓋至 {accessible_range['max_observed_at_utc']}，早於查詢結束時間（{eff_end.isoformat()}），僅回傳可取得區段且不補值。"
                )
            else:
                out_reason = "partial_missing_values"
            if missing_cnt > 0 or invalid_cnt > 0:
                limitations.append(f"歷史序列含 {missing_cnt} 筆缺值與 {invalid_cnt} 筆異常值，均保留為 null 絕不補 0。")
        else:
            app_status = "ok"

        return app_status_to_http_code(app_status), {
            "status": app_status,
            "reason": out_reason,
            "data_mode": resolved_mode,
            "is_synthetic": is_synthetic,
            "station_id": sid,
            "as_of_utc": as_of_utc.isoformat(),
            "requested_range": requested_range,
            "accessible_range": accessible_range,
            "averaging_window": "hourly",
            "unit": "μg/m³",
            "observations": obs,
            "quality": qual,
            "sources": sources,
            "source_breakdown": res.get("source_breakdown"),
            "limitations": limitations,
            "trace_id": tid,
        }

    # ------------------------------------------------------------------
    # 5. POST /api/v1/forecast
    # ------------------------------------------------------------------
    def run_forecast(self, req: ForecastRequest) -> tuple[int, dict[str, Any]]:
        tid = self._new_trace_id("fc")
        resolved_mode = self._resolve_mode(req.mode)
        provider, server_time_utc, forecast_origin_utc, is_synthetic = self._get_provider(resolved_mode, req.scenario)
        limitations = self._demo_notice(is_synthetic, req.scenario)
        slot_lag_min = round((server_time_utc - forecast_origin_utc).total_seconds() / 60.0, 2)

        # 嚴格檢查時距白名單 {1, 3, 6}：禁止內插 2/4/5h 或外插 >6h
        unsupported = [h for h in req.horizons if h not in ALLOWED_HORIZONS]
        if unsupported:
            return 422, {
                "status": "out_of_horizon",
                "reason": "unsupported_forecast_horizons",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": req.station_id,
                "server_time_utc": server_time_utc.isoformat(),
                "origin_at_utc": forecast_origin_utc.isoformat(),
                "latest_valid_observed_at_utc": None,
                "observation_age_hours": None,
                "slot_alignment_lag_minutes": slot_lag_min,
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
            request_as_of_utc=server_time_utc,
            request_forecast_origin_utc=forecast_origin_utc,
            trace_id=tid,
        )
        hist_res = registry.execute("get_pm25_history", {"station_id": req.station_id, "hours": 168})
        sources: list[dict[str, Any]] = self._extract_history_sources(hist_res)
        source_breakdown = hist_res.get("source_breakdown") if isinstance(hist_res.get("source_breakdown"), Mapping) else None
        if hist_res.get("status") != "ok":
            limitations.append(f"無法取得已驗證逐時 PM2.5 歷史資料（{hist_res.get('reason') or 'unavailable'}），無法執行模型預測。")
            return 503, {
                "status": "unavailable",
                "reason": hist_res.get("reason") or "pm25_history_unavailable",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": req.station_id,
                "server_time_utc": server_time_utc.isoformat(),
                "origin_at_utc": forecast_origin_utc.isoformat(),
                "latest_valid_observed_at_utc": None,
                "observation_age_hours": None,
                "slot_alignment_lag_minutes": slot_lag_min,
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

        df_meta = fc_res.get("data_freshness") if isinstance(fc_res.get("data_freshness"), Mapping) else {}
        latest_valid_obs_iso = df_meta.get("latest_valid_observed_at_utc")
        wall_obs_age_h: float | None = None
        if isinstance(latest_valid_obs_iso, str) and latest_valid_obs_iso.strip():
            try:
                latest_dt = _parse_explicit_aware_utc(latest_valid_obs_iso, name="latest_valid_observed_at_utc")
                wall_obs_age_h = round((server_time_utc - latest_dt).total_seconds() / 3600.0, 3)
            except ValueError:
                wall_obs_age_h = None

        if fc_res.get("status") != "ok":
            return 503, {
                "status": "unavailable",
                "reason": fc_res.get("reason") or "forecast_unavailable",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": req.station_id,
                "server_time_utc": server_time_utc.isoformat(),
                "origin_at_utc": forecast_origin_utc.isoformat(),
                "latest_valid_observed_at_utc": latest_valid_obs_iso,
                "observation_age_hours": wall_obs_age_h,
                "slot_alignment_lag_minutes": slot_lag_min,
                "forecasts": [],
                "sources": sources,
                "source_breakdown": source_breakdown,
                "limitations": limitations,
                "trace_id": tid,
            }

        # 雙重防線：以真實伺服器時間複查最新有效觀測牆鐘年齡（<= 2.0h），杜絕整點對齊放行過期資料
        max_wall_age_h = float(df_meta.get("max_observation_age_hours") or 2)
        if not is_synthetic and wall_obs_age_h is not None and wall_obs_age_h > max_wall_age_h + 1e-6:
            limitations.append(
                f"最新有效觀測距伺服器當前時間已逾 {wall_obs_age_h:.2f} 小時（上限 {max_wall_age_h:g} 小時），已拒絕輸出過期預測。"
            )
            return 503, {
                "status": "unavailable",
                "reason": "stale_observations",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": req.station_id,
                "server_time_utc": server_time_utc.isoformat(),
                "origin_at_utc": forecast_origin_utc.isoformat(),
                "latest_valid_observed_at_utc": latest_valid_obs_iso,
                "observation_age_hours": wall_obs_age_h,
                "slot_alignment_lag_minutes": slot_lag_min,
                "forecasts": [],
                "sources": sources,
                "source_breakdown": source_breakdown,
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
                "origin_at": str(fc.get("origin_at_utc") or forecast_origin_utc.isoformat()),
                "target_at": str(fc.get("target_at_utc") or ""),
                "error_reference": fc.get("error_reference"),
                "observation_age_hours": fc.get("observation_age_hours"),
                "freshness_warning": fc.get("freshness_warning"),
                "is_official_aqi": False,
            })

        if slot_lag_min > 0.0:
            limitations.append(
                f"預測起點已由伺服器時間（{server_time_utc.isoformat()}）對齊至已完成 UTC 整點時槽（{forecast_origin_utc.isoformat()}，偏移 {slot_lag_min:g} 分鐘）；"
                "資料新鮮度仍嚴格依真實伺服器時間檢核，未以整點對齊掩蓋延遲。"
            )
        feat_avail = fc_res.get("feature_availability") if isinstance(fc_res.get("feature_availability"), Mapping) else {}
        if isinstance(feat_avail.get("lags_present"), list):
            present_lags = {int(x) for x in feat_avail["lags_present"] if isinstance(x, int)}
            missing_long = [h for h in (48, 168) if h not in present_lags]
            if missing_long:
                lag_labels = "、".join(f"lag_{h}h" for h in missing_long)
                limitations.append(
                    f"長時距歷史特徵（{lag_labels}）目前缺漏，已依 w3.features.v1 保留為 NaN 並標記缺值旗標（絕不前向填補或補 0）。"
                )
        limitations.append("模型輸出為測站尺度逐時 PM2.5 預測（μg/m³），絕不等於官方未來 AQI；error_reference 為離線 Validation MAE，非校準預測區間。")
        app_status = "partial" if (has_delay_warning or len(forecasts_out) < len(set(req.horizons))) else "ok"
        return app_status_to_http_code(app_status), {
            "status": app_status,
            "data_mode": resolved_mode,
            "is_synthetic": is_synthetic,
            "station_id": req.station_id,
            "server_time_utc": server_time_utc.isoformat(),
            "origin_at_utc": forecast_origin_utc.isoformat(),
            "latest_valid_observed_at_utc": latest_valid_obs_iso,
            "observation_age_hours": wall_obs_age_h,
            "slot_alignment_lag_minutes": slot_lag_min,
            "forecasts": forecasts_out,
            "sources": sources,
            "source_breakdown": source_breakdown,
            "limitations": limitations,
            "trace_id": tid,
        }

    # ------------------------------------------------------------------
    # 6. POST /api/v1/activity/estimate
    # ------------------------------------------------------------------
    def estimate_activity(self, req: ActivityEstimateRequest) -> tuple[int, dict[str, Any]]:
        tid = self._new_trace_id("act")
        resolved_mode = self._resolve_mode(req.mode)
        provider, as_of_utc, forecast_origin_utc, is_synthetic = self._get_provider(resolved_mode, req.scenario)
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
                "forecast_origin_utc": forecast_origin_utc.isoformat(),
                "window_comparison": None,
                "exposure_estimate": None,
                "official_guidance": None,
                "sources": [],
                "limitations": limitations + ["請先選擇活動對象為「一般民眾（general）」或「敏感族群（sensitive）」，不自行推測個人健康條件。"],
                "trace_id": tid,
            }

        # 1b) 嚴禁對未來候選時段（+1/+3/+6h）以當下或過去觀測值（official_observed_pm25／history）冒充未來濃度
        if req.source_preference in {"official_observed_pm25", "history"}:
            return 422, {
                "status": "needs_input",
                "reason": "future_window_requires_verified_forecast",
                "data_mode": resolved_mode,
                "is_synthetic": is_synthetic,
                "station_id": req.station_id,
                "as_of_utc": as_of_utc.isoformat(),
                "forecast_origin_utc": forecast_origin_utc.isoformat(),
                "window_comparison": None,
                "exposure_estimate": None,
                "official_guidance": None,
                "sources": [],
                "limitations": limitations + [
                    f"拒絕以 source_preference='{req.source_preference}' 將當下或歷史觀測 PM2.5 替代未來 +1／+3／+6h 活動濃度；"
                    "未來活動估算僅允許使用對應時點已驗證之 W3 模型預測。"
                ],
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
            request_forecast_origin_utc=forecast_origin_utc,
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

        hist_res = registry.execute("get_pm25_history", {"station_id": req.station_id, "hours": 168})
        sources = self._merge_sources(sources, self._extract_history_sources(hist_res))
        fc_res: dict[str, Any] = {"status": "unavailable", "forecasts": []}
        if hist_res.get("status") == "ok":
            fc_res = registry.execute("forecast_pm25", {"station_id": req.station_id, "horizons": dedup_horizons})
            for lim in fc_res.get("limitations") or []:
                if lim not in limitations:
                    limitations.append(lim)

        # 4) 保守活動時段比較（共用 W4/W5 單一實作 compare_windows_conservative，含 duration > 1h 與單一時距降級保護）
        win_comp: dict[str, Any] | None = None
        if fc_res.get("status") == "ok" and fc_res.get("forecasts"):
            win_comp = compare_windows_conservative(
                forecasts=fc_res["forecasts"],
                candidate_horizons=dedup_horizons,
                duration_hours=req.duration_hours,
            )
            for lim in win_comp.get("limitations") or []:
                if lim not in limitations:
                    limitations.append(lim)

        # 5) 確定性測站尺度濃度×時間估算（共用 W4/W5 單一契約 estimate_future_activity_exposure：嚴禁現況／歷史替代未來、duration > 1h 僅覆蓋 1h）
        selected_h = (
            win_comp.get("preferred_horizon_hours")
            if (win_comp and win_comp.get("ranking_reliable") and win_comp.get("preferred_horizon_hours") is not None)
            else dedup_horizons[0]
        )
        exposure = estimate_future_activity_exposure(
            station_id=req.station_id,
            duration_hours=float(req.duration_hours),
            forecasts=fc_res.get("forecasts") if fc_res.get("status") == "ok" else [],
            selected_horizon_hours=int(selected_h),
            forecast_unavailable_reason=str(fc_res.get("reason") or "missing_future_forecast"),
            source_preference="forecast",
        )
        for lim in exposure.get("limitations") or []:
            if lim not in limitations:
                limitations.append(lim)

        # 6) 決定整體狀態（未來時段缺乏已驗證預測即為 unavailable，不得回報誤導性 ok/100% 覆蓋）
        top_reason: str | None = None
        if exposure["status"] == "unavailable" and (win_comp is None or win_comp.get("status") == "unavailable"):
            app_status = "unavailable"
            top_reason = str(fc_res.get("reason") or "future_forecast_unavailable")
        elif (
            exposure["status"] == "partial"
            or (win_comp is not None and win_comp.get("status") == "partial")
            or win_comp is None
            or (guid_res is not None and guid_res.get("status") != "ok")
        ):
            app_status = "partial"
            top_reason = str(
                (win_comp or {}).get("reason")
                or exposure.get("reason")
                or (guid_res or {}).get("reason")
                or "partial_evidence"
            )
        else:
            app_status = "ok"

        return app_status_to_http_code(app_status), {
            "status": app_status,
            "reason": top_reason,
            "data_mode": resolved_mode,
            "is_synthetic": is_synthetic,
            "station_id": req.station_id,
            "activity_type": req.activity_type,
            "population_group": req.population_group,
            "as_of_utc": as_of_utc.isoformat(),
            "forecast_origin_utc": forecast_origin_utc.isoformat(),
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
        provider, server_as_of_utc, forecast_origin_utc, is_synthetic = self._get_provider(resolved_mode, req.scenario)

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
        report = agent.run(query_payload, trace_id=tid, forecast_origin_utc=forecast_origin_utc)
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
