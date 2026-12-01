"use client";

import React, { useCallback, useEffect, useState } from "react";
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
import { ModeBanner } from "./ModeBanner";
import { TaichungStationMap } from "./TaichungStationMap";
import { OfficialAqiCard } from "./OfficialAqiCard";
import { ForecastCards } from "./ForecastCards";
import { Pm25TrendChart } from "./Pm25TrendChart";
import { ActivityEstimatorPanel } from "./ActivityEstimatorPanel";
import { AgentQueryPanel } from "./AgentQueryPanel";

export function DashboardClient() {
  const [mode, setMode] = useState<DataMode>("synthetic_demo");
  const [scenario, setScenario] = useState<DemoScenario>("normal");
  const [selectedStationId, setSelectedStationId] = useState<string>("32");
  const [populationGroup, setPopulationGroup] = useState<PopulationGroup>("general");

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [offline, setOffline] = useState<boolean>(false);

  const [stations, setStations] = useState<StationItem[]>([]);
  const [stationsLoading, setStationsLoading] = useState<boolean>(true);
  const [stationsError, setStationsError] = useState<string | null>(null);

  const [aqiResponse, setAqiResponse] = useState<AqiResponse | null>(null);
  const [historyResponse, setHistoryResponse] = useState<HistoryResponse | null>(null);
  const [forecastResponse, setForecastResponse] = useState<ForecastResponse | null>(null);
  const [activityResult, setActivityResult] = useState<ActivityEstimateResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState<boolean>(true);

  const loadStationsAndHealth = useCallback(async () => {
    setStationsLoading(true);
    setStationsError(null);
    const [healthRes, stationsRes] = await Promise.all([
      fetchHealth(mode),
      fetchStations(mode, scenario, "臺中市"),
    ]);

    if (healthRes.offline || stationsRes.offline) {
      setOffline(true);
      setStationsLoading(false);
      setStationsError("無法連線至 FastAPI 後端服務。");
      return;
    }

    setOffline(false);
    if (healthRes.data) setHealth(healthRes.data);
    if (stationsRes.data && stationsRes.data.stations.length > 0) {
      setStations(stationsRes.data.stations);
      if (!stationsRes.data.stations.some((s) => s.station_id === selectedStationId)) {
        setSelectedStationId(stationsRes.data.stations[0].station_id);
      }
    } else {
      setStations([]);
      setStationsError(stationsRes.data?.limitations?.[0] || "目前無法載入臺中市官方測站清單。");
    }
    setStationsLoading(false);
  }, [mode, scenario, selectedStationId]);

  const loadStationDetail = useCallback(async () => {
    if (!selectedStationId) return;
    setDetailLoading(true);

    const [aqiRes, histRes, fcRes, actRes] = await Promise.all([
      fetchAqi(selectedStationId, populationGroup, mode, scenario),
      fetchHistory(selectedStationId, 24, mode, scenario),
      postForecast({ station_id: selectedStationId, horizons: [1, 3, 6], mode, scenario }),
      postActivityEstimate({
        station_id: selectedStationId,
        activity_type: "jogging",
        population_group: populationGroup,
        candidate_horizons: [1, 3],
        duration_hours: 1.0,
        mode,
        scenario,
      }),
    ]);

    if (aqiRes.offline || histRes.offline) {
      setOffline(true);
    } else {
      setOffline(false);
    }

    setAqiResponse(aqiRes.data);
    setHistoryResponse(histRes.data);
    setForecastResponse(fcRes.data);
    setActivityResult(actRes.data);
    setDetailLoading(false);
  }, [selectedStationId, populationGroup, mode, scenario]);

  useEffect(() => {
    void loadStationsAndHealth();
  }, [loadStationsAndHealth]);

  useEffect(() => {
    void loadStationDetail();
  }, [loadStationDetail]);

  const selectedStation = stations.find((s) => s.station_id === selectedStationId);
  const selectedStationName = selectedStation?.station_name || `測站 ${selectedStationId}`;

  return (
    <div className="min-h-screen bg-[#f5f7fa]">
      <ModeBanner
        mode={mode}
        scenario={scenario}
        health={health}
        offline={offline}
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
              aqiResponse={aqiResponse}
              populationGroup={populationGroup}
              loading={detailLoading}
              onPopulationChange={(g) => setPopulationGroup(g)}
            />
          </div>
          <div className="xl:col-span-6">
            <ForecastCards forecastResponse={forecastResponse} loading={detailLoading} />
          </div>
        </div>

        {/* 3. PM2.5 24h 歷史趨勢與 1/3/6h 離散預測圖 */}
        <Pm25TrendChart
          historyResponse={historyResponse}
          forecasts={forecastResponse?.forecasts ?? []}
          originAtUtc={forecastResponse?.origin_at_utc ?? historyResponse?.as_of_utc ?? null}
          loading={detailLoading}
        />

        {/* 4. 6h 內活動比較（FR-06）與測站尺度濃度×時間估算（FR-08） */}
        <ActivityEstimatorPanel
          stationId={selectedStationId}
          populationGroup={populationGroup}
          mode={mode}
          scenario={scenario}
          initialResult={activityResult}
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
