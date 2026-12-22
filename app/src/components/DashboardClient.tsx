"use client";

import React, { useEffect, useRef, useState } from "react";
import type {
  ActivityEstimateResponse,
  AqiResponse,
  DataMode,
  DemoScenario,
  ForecastResponse,
  HealthResponse,
  HistoryResponse,
  PopulationGroup,
  StationItem,
} from "@/types/api";
import {
  fetchAqi,
  fetchHealth,
  fetchHistory,
  fetchStations,
  postActivityEstimate,
  postForecast,
} from "@/lib/api";
import { ModeBanner, type BackendConfigErrorNotice } from "./ModeBanner";
import { TaichungStationMap } from "./TaichungStationMap";
import { OfficialAqiCard } from "./OfficialAqiCard";
import { ForecastCards } from "./ForecastCards";
import { Pm25TrendChart } from "./Pm25TrendChart";
import { ActivityEstimatorPanel } from "./ActivityEstimatorPanel";
import { AgentQueryPanel } from "./AgentQueryPanel";

function matchesMode<T extends { data_mode: DataMode; is_synthetic: boolean }>(
  data: T | null,
  expectedMode: DataMode,
): T | null {
  if (!data) return null;
  const expectSynthetic = expectedMode === "synthetic_demo";
  if (data.data_mode !== expectedMode || Boolean(data.is_synthetic) !== expectSynthetic) {
    return null;
  }
  return data;
}

function matchesStationAndMode<T extends { data_mode: DataMode; is_synthetic: boolean; station_id?: string }>(
  data: T | null,
  expectedMode: DataMode,
  expectedStationId: string,
): T | null {
  const modeChecked = matchesMode(data, expectedMode);
  if (!modeChecked) return null;
  if (modeChecked.station_id && modeChecked.station_id !== expectedStationId) {
    return null;
  }
  return modeChecked;
}

function matchesAqiContext(
  data: AqiResponse | null,
  expectedMode: DataMode,
  expectedStationId: string,
): AqiResponse | null {
  const modeChecked = matchesMode(data, expectedMode);
  if (!modeChecked) return null;
  if (modeChecked.official_aqi?.station_id && modeChecked.official_aqi.station_id !== expectedStationId) {
    return null;
  }
  return modeChecked;
}

const BACKEND_CONFIG_ERROR_REASONS = new Set([
  "backend_not_configured",
  "invalid_production_api_base_url",
  "invalid_api_base_url",
]);

function extractBackendConfigError(
  payload: { reason?: string | null; limitations?: string[] } | null,
): BackendConfigErrorNotice | null {
  const reason = payload?.reason ?? null;
  if (!reason || !BACKEND_CONFIG_ERROR_REASONS.has(reason)) {
    return null;
  }
  return {
    reason,
    message:
      payload?.limitations?.[0] ||
      "部署環境尚未設定合法 HTTPS 的 AIRGUARD_API_BASE_URL；前端已停止連線 127.0.0.1 且不顯示假即時數值。",
  };
}

export function DashboardClient() {
  // W6c2b2b-P1 Live-first：首次載入與重新整理一律預設正式模式（Live），絕不在 API 失敗時自動回退合成示範
  const [mode, setMode] = useState<DataMode>("live");
  const [scenario, setScenario] = useState<DemoScenario>("normal");
  const [selectedStationId, setSelectedStationId] = useState<string>("32");
  const [populationGroup, setPopulationGroup] = useState<PopulationGroup>("general");

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [offline, setOffline] = useState<boolean>(false);
  const [backendConfigError, setBackendConfigError] = useState<BackendConfigErrorNotice | null>(null);

  const [stations, setStations] = useState<StationItem[]>([]);
  const [stationsLoading, setStationsLoading] = useState<boolean>(true);
  const [stationsError, setStationsError] = useState<string | null>(null);

  const [aqiResponse, setAqiResponse] = useState<AqiResponse | null>(null);
  const [historyResponse, setHistoryResponse] = useState<HistoryResponse | null>(null);
  const [forecastResponse, setForecastResponse] = useState<ForecastResponse | null>(null);
  const [activityResult, setActivityResult] = useState<ActivityEstimateResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState<boolean>(true);

  const stationsSeqRef = useRef<number>(0);
  const detailSeqRef = useRef<number>(0);
  const selectedStationRef = useRef<string>(selectedStationId);
  selectedStationRef.current = selectedStationId;

  // 1. 載入健康檢查與測站清單（綁定 AbortController ＋ monotonic sequence id，切換 mode／scenario 立即清除舊狀態）
  useEffect(() => {
    const seq = ++stationsSeqRef.current;
    const controller = new AbortController();

    setStationsLoading(true);
    setStationsError(null);
    setHealth(null);
    setStations([]);

    const run = async () => {
      const [healthRes, stationsRes] = await Promise.all([
        fetchHealth(mode, controller.signal),
        fetchStations(mode, scenario, "臺中市", controller.signal),
      ]);

      if (controller.signal.aborted || seq !== stationsSeqRef.current) {
        return;
      }
      if (healthRes.aborted || stationsRes.aborted) {
        return;
      }

      if (healthRes.offline || stationsRes.offline) {
        setBackendConfigError(null);
        setOffline(true);
        setStationsLoading(false);
        setStationsError("無法連線至 FastAPI 後端服務。");
        return;
      }

      const configErr =
        extractBackendConfigError(healthRes.data) || extractBackendConfigError(stationsRes.data);
      if (configErr) {
        setBackendConfigError(configErr);
        setOffline(false);
        setHealth(null);
        setStations([]);
        setStationsError(configErr.message);
        setStationsLoading(false);
        return;
      }

      setBackendConfigError(null);
      setOffline(false);
      const validHealth = matchesMode(healthRes.data, mode);
      setHealth(validHealth);

      const validStations = matchesMode(stationsRes.data, mode);
      if (validStations && validStations.stations.length > 0) {
        setStations(validStations.stations);
        if (!validStations.stations.some((s) => s.station_id === selectedStationRef.current)) {
          setSelectedStationId(validStations.stations[0].station_id);
        }
      } else {
        setStations([]);
        setStationsError(
          validStations?.limitations?.[0] ||
            stationsRes.data?.limitations?.[0] ||
            "目前無法載入臺中市官方測站清單。",
        );
      }
      setStationsLoading(false);
    };

    void run();

    return () => {
      controller.abort();
    };
  }, [mode, scenario]);

  // 2. 載入指定測站細節（AQI、History、Forecast、Activity），切換測站／模式／情境／族群時立即清空舊結果並中止舊請求
  useEffect(() => {
    if (!selectedStationId) return;
    const seq = ++detailSeqRef.current;
    const controller = new AbortController();

    setDetailLoading(true);
    setAqiResponse(null);
    setHistoryResponse(null);
    setForecastResponse(null);
    setActivityResult(null);

    const reqStation = selectedStationId;
    const reqMode = mode;
    const reqScenario = scenario;
    const reqPop = populationGroup;

    const run = async () => {
      const [aqiRes, histRes, fcRes, actRes] = await Promise.all([
        fetchAqi(reqStation, reqPop, reqMode, reqScenario, controller.signal),
        fetchHistory(reqStation, 24, reqMode, reqScenario, controller.signal),
        postForecast({ station_id: reqStation, horizons: [1, 3, 6], mode: reqMode, scenario: reqScenario }, controller.signal),
        postActivityEstimate(
          {
            station_id: reqStation,
            activity_type: "jogging",
            population_group: reqPop,
            candidate_horizons: [1, 3],
            duration_hours: 1.0,
            mode: reqMode,
            scenario: reqScenario,
          },
          controller.signal,
        ),
      ]);

      if (controller.signal.aborted || seq !== detailSeqRef.current) {
        return;
      }
      if (aqiRes.aborted || histRes.aborted || fcRes.aborted || actRes.aborted) {
        return;
      }

      if (aqiRes.offline || histRes.offline) {
        setOffline(true);
        setAqiResponse(null);
        setHistoryResponse(null);
        setForecastResponse(null);
        setActivityResult(null);
        setDetailLoading(false);
        return;
      }

      setOffline(false);
      // 嚴格核對 data_mode / is_synthetic / station_id，防止合成結果滲入 Live 模式或舊站資料覆寫新站
      setAqiResponse(matchesAqiContext(aqiRes.data, reqMode, reqStation));
      setHistoryResponse(matchesStationAndMode(histRes.data, reqMode, reqStation));
      setForecastResponse(matchesStationAndMode(fcRes.data, reqMode, reqStation));
      setActivityResult(matchesStationAndMode(actRes.data, reqMode, reqStation));
      setDetailLoading(false);
    };

    void run();

    return () => {
      controller.abort();
    };
  }, [selectedStationId, populationGroup, mode, scenario]);

  const selectedStation = stations.find((s) => s.station_id === selectedStationId);
  const selectedStationName = selectedStation?.station_name || `測站 ${selectedStationId}`;

  // Render-level defense-in-depth：再次確保任何傳入卡片的資料均吻合當前 mode 與 stationId
  const safeHealth = matchesMode(health, mode);
  const safeAqi = matchesAqiContext(aqiResponse, mode, selectedStationId);
  const safeHistory = matchesStationAndMode(historyResponse, mode, selectedStationId);
  const safeForecast = matchesStationAndMode(forecastResponse, mode, selectedStationId);
  const safeActivity = matchesStationAndMode(activityResult, mode, selectedStationId);

  const liveDataStatus =
    mode === "live"
      ? {
          loading: stationsLoading || detailLoading,
          stationsOk: !stationsLoading && stations.length > 0 && !stationsError,
          aqiOk: !detailLoading && safeAqi !== null && safeAqi.status !== "unavailable" && safeAqi.official_aqi !== null,
          historyOk:
            !detailLoading &&
            safeHistory !== null &&
            safeHistory.status !== "unavailable" &&
            safeHistory.observations.length > 0,
        }
      : null;

  return (
    <div className="min-h-screen bg-[#f5f7fa]">
      <ModeBanner
        mode={mode}
        scenario={scenario}
        health={safeHealth}
        offline={offline}
        backendConfigError={backendConfigError}
        liveDataStatus={liveDataStatus}
        onModeChange={(nextMode) => setMode(nextMode)}
        onScenarioChange={(nextScenario) => setScenario(nextScenario)}
      />

      <main className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6 lg:px-8">
        {/* 1. 臺中六站地圖與列表 */}
        <TaichungStationMap
          stations={stations}
          selectedStationId={selectedStationId}
          loading={stationsLoading}
          error={stationsError}
          onSelectStation={(sid) => setSelectedStationId(sid)}
        />

        {/* 2. 官方 AQI 與 W3 1/3/6h 預測嚴格分卡 */}
        <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
          <div className="xl:col-span-6">
            <OfficialAqiCard
              aqiResponse={safeAqi}
              populationGroup={populationGroup}
              loading={detailLoading}
              onPopulationChange={(g) => setPopulationGroup(g)}
            />
          </div>
          <div className="xl:col-span-6">
            <ForecastCards
              forecastResponse={safeForecast}
              loading={detailLoading}
              mode={mode}
              moenvReady={safeHealth?.readiness.moenv_ready}
              modelBundleReady={safeHealth?.readiness.model_bundle_ready}
              liveMonitoringOk={
                liveDataStatus ? !liveDataStatus.loading && liveDataStatus.stationsOk && liveDataStatus.aqiOk && liveDataStatus.historyOk : undefined
              }
            />
          </div>
        </div>

        {/* 3. PM2.5 24h 歷史趨勢與 1/3/6h 離散預測圖 */}
        <Pm25TrendChart
          historyResponse={safeHistory}
          forecasts={safeForecast?.forecasts ?? []}
          originAtUtc={safeForecast?.origin_at_utc ?? safeHistory?.as_of_utc ?? null}
          loading={detailLoading}
        />

        {/* 4. 6h 內活動比較（FR-06）與測站尺度濃度×時間估算（FR-08） */}
        <ActivityEstimatorPanel
          stationId={selectedStationId}
          populationGroup={populationGroup}
          mode={mode}
          scenario={scenario}
          initialResult={safeActivity}
        />

        {/* 5. W4 Domain Agent 自然語言查詢面板 */}
        <AgentQueryPanel
          stationId={selectedStationId}
          stationName={selectedStationName}
          populationGroup={populationGroup}
          mode={mode}
          scenario={scenario}
        />
      </main>

      <footer className="mt-8 border-t border-slate-200 bg-white py-6">
        <div className="mx-auto max-w-7xl px-4 text-xs leading-relaxed text-slate-500 sm:px-6 lg:px-8">
          <p className="font-medium text-slate-700">
            AirGuard AI｜物聯網數據分析與應用（AIoT-DA）第二組專題原型（v3 / W5）
          </p>
          <p className="mt-1">
            資料來源：環境部資料開放平臺（AQX_P_07、AQX_P_432、AQX_P_13）與空氣品質監測網官方分級規則（moenv-aqi-rules-2025.1，生效 2025-01-01）。本系統僅供測站尺度公開資料與短期模型參考，不提供街道級低污染導航、醫療診斷、個人真實吸入劑量或保證降低暴露宣稱。
          </p>
        </div>
      </footer>
    </div>
  );
}
