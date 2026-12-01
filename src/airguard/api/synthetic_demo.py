"""W5｜臺中六站離線合成示範資料與失效展示情境（絕不冒稱即時環境部觀測）。

所有時間戳皆固定於合成基準時間 `2026-12-01T06:00:00+00:00`（臺北時間 14:00），
供 CI、Playwright E2E、本機無金鑰示範與各種失效降級視覺驗證使用。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..agent.adapters import SyntheticToolProvider
from ..moenv import DATASET_DETAIL_URL

UTC = timezone.utc
DEMO_AS_OF_UTC = "2026-12-01T06:00:00+00:00"
DEMO_PUBLISHED_UTC = "2026-12-01T05:00:00+00:00"
DEMO_STALE_PUBLISHED_UTC = "2026-12-01T01:00:00+00:00"
DEMO_MODEL_VERSION = "w3-synthetic-demo-v1"

# 臺中市六座環境部官方測站（TWD97 地理經緯度；標記為合成示範數值）
TAICHUNG_DEMO_STATIONS: tuple[dict[str, Any], ...] = (
    {
        "station_id": "28",
        "station_name": "豐原",
        "county": "臺中市",
        "township": "豐原區",
        "site_type": "一般站",
        "longitude_twd97": 120.741711,
        "latitude_twd97": 24.256586,
        "coordinate_system": "TWD97",
        "coordinate_status": "ok",
    },
    {
        "station_id": "29",
        "station_name": "沙鹿",
        "county": "臺中市",
        "township": "沙鹿區",
        "site_type": "一般站",
        "longitude_twd97": 120.568794,
        "latitude_twd97": 24.225628,
        "coordinate_system": "TWD97",
        "coordinate_status": "ok",
    },
    {
        "station_id": "30",
        "station_name": "大里",
        "county": "臺中市",
        "township": "大里區",
        "site_type": "一般站",
        "longitude_twd97": 120.677689,
        "latitude_twd97": 24.099611,
        "coordinate_system": "TWD97",
        "coordinate_status": "ok",
    },
    {
        "station_id": "31",
        "station_name": "忠明",
        "county": "臺中市",
        "township": "南屯區",
        "site_type": "一般站",
        "longitude_twd97": 120.641092,
        "latitude_twd97": 24.151958,
        "coordinate_system": "TWD97",
        "coordinate_status": "ok",
    },
    {
        "station_id": "32",
        "station_name": "西屯",
        "county": "臺中市",
        "township": "西屯區",
        "site_type": "一般站",
        "longitude_twd97": 120.616917,
        "latitude_twd97": 24.162197,
        "coordinate_system": "TWD97",
        "coordinate_status": "ok",
    },
    {
        "station_id": "88",
        "station_name": "臺灣大道",
        "county": "臺中市",
        "township": "西屯區",
        "site_type": "交通站",
        "longitude_twd97": 120.637397,
        "latitude_twd97": 24.167003,
        "coordinate_system": "TWD97",
        "coordinate_status": "ok",
    },
)

# 各測站基準合成 AQI 與 1/3/6h PM2.5（刻意涵蓋良好／普通／對敏感族群不健康，方便展示官方分級）
_STATION_PROFILES: dict[str, dict[str, Any]] = {
    "28": {"aqi": 46, "obs_pm25": 13.5, "avg_pm25": 14.1, "base_hist": 14.0, "fc": {1: 13.0, 3: 15.5, 6: 19.0}},
    "29": {"aqi": 58, "obs_pm25": 18.0, "avg_pm25": 17.4, "base_hist": 17.5, "fc": {1: 17.2, 3: 19.8, 6: 23.5}},
    "30": {"aqi": 118, "obs_pm25": 41.0, "avg_pm25": 39.2, "base_hist": 38.0, "fc": {1: 39.5, 3: 31.0, 6: 24.5}},
    "31": {"aqi": 72, "obs_pm25": 23.0, "avg_pm25": 22.1, "base_hist": 22.0, "fc": {1: 22.5, 3: 26.0, 6: 29.0}},
    "32": {"aqi": 64, "obs_pm25": 19.5, "avg_pm25": 18.8, "base_hist": 19.0, "fc": {1: 18.5, 3: 24.0, 6: 31.5}},
    "88": {"aqi": 84, "obs_pm25": 27.5, "avg_pm25": 26.4, "base_hist": 26.0, "fc": {1: 27.0, 3: 29.5, 6: 22.0}},
}

_VALIDATION_MAE_REF: dict[int, dict[str, float]] = {
    1: {"mae_ug_m3": 2.84, "rmse_ug_m3": 4.08},
    3: {"mae_ug_m3": 3.85, "rmse_ug_m3": 6.18},
    6: {"mae_ug_m3": 4.66, "rmse_ug_m3": 7.09},
}


def build_synthetic_demo_provider(scenario: str = "normal") -> SyntheticToolProvider:
    """依指定展示情境建立確定性合成 Provider（零外部網路與零金鑰）。"""
    origin_dt = datetime.fromisoformat(DEMO_AS_OF_UTC)
    stations = [dict(st) for st in TAICHUNG_DEMO_STATIONS]
    if scenario == "missing_coords":
        for st in stations:
            if st["station_id"] == "88":
                st["longitude_twd97"] = None
                st["latitude_twd97"] = None
                st["coordinate_status"] = "missing"

    aqi_by_station: dict[str, dict[str, Any]] = {}
    history_by_station: dict[str, dict[str, Any]] = {}
    forecast_by_station: dict[str, dict[str, Any]] = {}
    faults: dict[str, str] = {}

    if scenario == "api_unavailable":
        faults["get_official_aqi"] = "moenv_api_unavailable"
        faults["get_pm25_history"] = "moenv_history_unavailable"
    elif scenario == "missing_model":
        faults["forecast_pm25"] = "model_bundle_not_configured"

    for st in stations:
        sid = st["station_id"]
        prof = _STATION_PROFILES[sid]
        pub_utc = DEMO_STALE_PUBLISHED_UTC if scenario == "stale_aqi" else DEMO_PUBLISHED_UTC
        is_cached = scenario == "cached_aqi"

        aqi_by_station[sid] = {
            "source_id": "AQX_P_432",
            "station_id": sid,
            "station_name": st["station_name"],
            "county": st["county"],
            "official_aqi": prof["aqi"],
            "observed_pm25_ug_m3": None if scenario == "missing_data" else prof["obs_pm25"],
            "pm25_moving_avg_ug_m3": None if scenario == "missing_data" else prof["avg_pm25"],
            "published_at_utc": pub_utc,
            "retrieved_at_utc": DEMO_AS_OF_UTC,
            "is_cached": is_cached,
            "source_url": f"{DATASET_DETAIL_URL}/AQX_P_432",
        }

        obs_rows: list[dict[str, Any]] = []
        for offset in range(23, -1, -1):
            obs_dt = origin_dt - timedelta(hours=offset)
            # 在正常情境於西屯站 32 刻意保留 1 個缺值小時，展示缺值不補 0
            is_gap = (scenario == "missing_data") or (sid == "32" and offset == 7)
            wave = ((offset % 6) - 2.5) * 0.8
            val = None if is_gap else round(max(2.0, prof["base_hist"] + wave), 1)
            obs_rows.append({
                "source_id": "AQX_P_13",
                "station_id": sid,
                "station_name": st["station_name"],
                "pollutant": "PM2.5",
                "unit": "μg/m³",
                "averaging_window": "hourly",
                "quality_flag": "missing" if is_gap else "ok",
                "value_ug_m3": val,
                "observed_at_utc": obs_dt.isoformat(),
            })

        history_by_station[sid] = {
            "status": "ok",
            "observations": obs_rows,
            "source_url": f"{DATASET_DETAIL_URL}/AQX_P_13",
            "retrieved_at_utc": DEMO_AS_OF_UTC,
        }

        if scenario == "missing_data":
            forecast_by_station[sid] = {
                "status": "unavailable",
                "reason": "insufficient_recent_history",
                "station_id": sid,
                "origin_at_utc": DEMO_AS_OF_UTC,
                "forecasts": [],
                "limitations": ["過去 24 小時皆缺少有效 PM2.5 觀測值，絕不補 0，已安全降級為無法預測。"],
            }
        else:
            fc_values = {1: 18.2, 3: 19.5, 6: 20.1} if scenario == "close_windows" else prof["fc"]
            fc_items: list[dict[str, Any]] = []
            for h in (1, 3, 6):
                tgt_dt = origin_dt + timedelta(hours=h)
                fc_items.append({
                    "station_id": sid,
                    "station_name": st["station_name"],
                    "horizon_h": h,
                    "status": "ok",
                    "pm25_ug_m3": fc_values[h],
                    "unit": "μg/m³",
                    "model_name": "xgboost" if h in (1, 3) else "random_forest",
                    "model_version": DEMO_MODEL_VERSION,
                    "dataset_version": "synthetic-demo-v1",
                    "feature_schema_version": "w3.features.v1",
                    "origin_at_utc": DEMO_AS_OF_UTC,
                    "target_at_utc": tgt_dt.isoformat(),
                    "observation_age_hours": 0,
                    "freshness_warning": None,
                    "error_reference": dict(_VALIDATION_MAE_REF[h]),
                })
            forecast_by_station[sid] = {
                "status": "ok",
                "station_id": sid,
                "origin_at_utc": DEMO_AS_OF_UTC,
                "model_version": DEMO_MODEL_VERSION,
                "forecasts": fc_items,
                "limitations": [
                    "目前為合成示範資料（非即時環境部監測）；error_reference 為 W3 Validation 離線參考，非已校準預測區間。"
                ],
            }

    return SyntheticToolProvider(
        stations=stations,
        aqi_by_station=aqi_by_station,
        history_by_station=history_by_station,
        forecast_by_station=forecast_by_station,
        faults=faults,
        retrieved_at_utc=DEMO_AS_OF_UTC,
    )
