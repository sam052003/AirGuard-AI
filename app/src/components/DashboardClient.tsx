"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { ArrowRight, MapPin, Sparkles } from "lucide-react";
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
import { getAqiVisualStyle } from "@/lib/format";
import { ModeBanner, type BackendConfigErrorNotice } from "./ModeBanner";
import {
  getTabButtonId,
  MobileBottomNav,
  parseTabFromHash,
  useIsDesktopViewport,
  type WorkspaceTab,
} from "./NavigationTabs";
import { ContextSidebar } from "./ContextSidebar";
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
  "invalid_upstream_auth_config",
  "disallowed_canary_upstream_host",
  "upstream_auth_failed",
  "upstream_auth_redirect_blocked",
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
  // Agent-first UX（Issue #54）：預設進入「AI 決策」分頁，並於 Client mount 後支援 URL hash（#agent / #map / #evidence）
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("agent");
  const isDesktopViewport = useIsDesktopViewport();
  const navVariant: "desktop" | "mobile" = isDesktopViewport ? "desktop" : "mobile";

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [isIsolatedCanary, setIsIsolatedCanary] = useState<boolean>(false);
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

  // SSR-safe URL hash deep-link 與瀏覽器返回／前進同步
  useEffect(() => {
    const syncFromHash = () => {
      const parsed = parseTabFromHash(window.location.hash);
      setActiveTab(parsed ?? "agent");
    };
    syncFromHash();
    window.addEventListener("hashchange", syncFromHash);
    window.addEventListener("popstate", syncFromHash);
    return () => {
      window.removeEventListener("hashchange", syncFromHash);
      window.removeEventListener("popstate", syncFromHash);
    };
  }, []);

  const handleTabChange = useCallback((nextTab: WorkspaceTab) => {
    setActiveTab(nextTab);
    if (typeof window !== "undefined") {
      const targetHash = `#${nextTab}`;
      if (window.location.hash !== targetHash) {
        window.history.pushState(null, "", targetHash);
      }
    }
  }, []);

  // 1. 載入健康檢查與測站清單（綁定 AbortController ＋ monotonic sequence id，切換 mode／scenario 立即清除舊狀態）
  useEffect(() => {
    const seq = ++stationsSeqRef.current;
    const controller = new AbortController();

    setStationsLoading(true);
    setStationsError(null);
    setHealth(null);
    setIsIsolatedCanary(false);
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
      setIsIsolatedCanary(
        Boolean(healthRes.canaryHeader === "g4-isolated" || stationsRes.canaryHeader === "g4-isolated"),
      );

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

  const liveMonitoringOk = liveDataStatus
    ? !liveDataStatus.loading && liveDataStatus.stationsOk && liveDataStatus.aqiOk && liveDataStatus.historyOk
    : undefined;

  const selectedAqiVisual = getAqiVisualStyle(safeAqi?.official_aqi?.aqi_level);

  return (
    <div className="flex min-h-screen flex-col bg-[#f5f7fa]">
      <ModeBanner
        mode={mode}
        scenario={scenario}
        health={safeHealth}
        isIsolatedCanary={isIsolatedCanary}
        offline={offline}
        backendConfigError={backendConfigError}
        liveDataStatus={liveDataStatus}
        activeTab={activeTab}
        isDesktopViewport={isDesktopViewport}
        onTabChange={handleTabChange}
        onModeChange={(nextMode) => setMode(nextMode)}
        onScenarioChange={(nextScenario) => setScenario(nextScenario)}
      />

      <main className="mx-auto w-full max-w-7xl flex-1 px-3 py-4 sm:px-6 lg:px-8">
        {/* 分頁 1（預設）：AI 決策 — 保持掛載以保留已完成回答、輸入文字與進行中查詢；隱藏時透過 hidden + aria-hidden 移除鍵盤焦點與無障礙樹曝光 */}
        <div
          role="tabpanel"
          id="tabpanel-agent"
          aria-labelledby={getTabButtonId("agent", navVariant)}
          aria-hidden={activeTab !== "agent" || undefined}
          hidden={activeTab !== "agent"}
          data-testid="tabpanel-agent"
          className={
            activeTab === "agent"
              ? "grid grid-cols-1 gap-4 lg:grid-cols-12 lg:items-start"
              : "hidden"
          }
        >
          <div className="lg:col-span-7">
            <AgentQueryPanel
              stationId={selectedStationId}
              stationName={selectedStationName}
              populationGroup={populationGroup}
              mode={mode}
              scenario={scenario}
              stations={stations}
              aqiResponse={safeAqi}
              forecastResponse={safeForecast}
              modelBundleReady={safeHealth?.readiness.model_bundle_ready}
              onSelectStation={(sid) => setSelectedStationId(sid)}
              onPopulationChange={(g) => setPopulationGroup(g)}
              onNavigateTab={handleTabChange}
            />
          </div>

          <div className="lg:col-span-5">
            <ContextSidebar
              stations={stations}
              selectedStationId={selectedStationId}
              stationsLoading={stationsLoading}
              stationsError={stationsError}
              aqiResponse={safeAqi}
              forecastResponse={safeForecast}
              populationGroup={populationGroup}
              detailLoading={detailLoading}
              mode={mode}
              moenvReady={safeHealth?.readiness.moenv_ready}
              modelBundleReady={safeHealth?.readiness.model_bundle_ready}
              liveMonitoringOk={liveMonitoringOk}
              onSelectStation={(sid) => setSelectedStationId(sid)}
              onNavigateTab={handleTabChange}
            />
          </div>
        </div>

        {/* 分頁 2：空品地圖 — 可互動臺中六站地圖 ＋ 選定站點即時決策導流列 */}
        {activeTab === "map" && (
          <div
            role="tabpanel"
            id="tabpanel-map"
            aria-labelledby={getTabButtonId("map", navVariant)}
            data-testid="tabpanel-map"
            className="space-y-4"
          >
            <div
              data-testid="map-selected-station-bar"
              className="flex flex-col gap-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="flex flex-wrap items-center gap-2.5">
                <span className="inline-flex items-center gap-1.5 text-sm font-semibold text-slate-900">
                  <MapPin className="h-4 w-4 text-sky-600" aria-hidden="true" />
                  已選擇：{selectedStationName}（ID {selectedStationId}）
                </span>
                {safeAqi?.official_aqi?.official_aqi != null ? (
                  <span
                    className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold tabular-nums ${selectedAqiVisual.badgeClass}`}
                  >
                    官方 AQI {safeAqi.official_aqi.official_aqi} · {safeAqi.official_aqi.aqi_category || selectedAqiVisual.label}
                  </span>
                ) : detailLoading ? (
                  <span className="text-xs text-slate-500">載入官方 AQI 中…</span>
                ) : (
                  <span className="rounded-full border border-rose-200 bg-rose-50 px-2.5 py-0.5 text-xs font-semibold text-rose-800">
                    官方 AQI 不可用
                  </span>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  data-testid="map-ask-agent-btn"
                  onClick={() => handleTabChange("agent")}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-indigo-700"
                >
                  <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>以此測站詢問 AI 決策</span>
                </button>
                <button
                  type="button"
                  data-testid="map-open-evidence-btn"
                  onClick={() => handleTabChange("evidence")}
                  className="inline-flex items-center gap-1 rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-xs font-semibold text-slate-700 transition hover:bg-slate-100"
                >
                  <span>查看分析依據</span>
                  <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                </button>
              </div>
            </div>

            <TaichungStationMap
              stations={stations}
              selectedStationId={selectedStationId}
              loading={stationsLoading}
              error={stationsError}
              onSelectStation={(sid) => setSelectedStationId(sid)}
            />
          </div>
        )}

        {/* 分頁 3：分析依據 — 完整官方 AQI、W3 1/3/6h 模型卡、24h 趨勢圖與活動暴露估算 */}
        {activeTab === "evidence" && (
          <div
            role="tabpanel"
            id="tabpanel-evidence"
            aria-labelledby={getTabButtonId("evidence", navVariant)}
            data-testid="tabpanel-evidence"
            className="space-y-5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-slate-200 bg-white px-4 py-3 shadow-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm font-semibold text-slate-900">
                  分析依據 · {selectedStationName}（ID {selectedStationId}）
                </span>
                {stations.length > 0 && (
                  <select
                    aria-label="切換分析依據測站"
                    value={selectedStationId}
                    onChange={(e) => setSelectedStationId(e.target.value)}
                    className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-800 focus:border-indigo-500 focus:outline-none"
                  >
                    {stations.map((s) => (
                      <option key={s.station_id} value={s.station_id}>
                        {s.station_name}（ID {s.station_id}）
                      </option>
                    ))}
                  </select>
                )}
              </div>
              <button
                type="button"
                onClick={() => handleTabChange("agent")}
                className="inline-flex items-center gap-1 text-xs font-semibold text-indigo-700 hover:underline"
              >
                <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                <span>返回「AI 決策」提問</span>
              </button>
            </div>

            {/* 官方 AQI 與 W3 1/3/6h 預測嚴格分卡 */}
            <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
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
                  liveMonitoringOk={liveMonitoringOk}
                />
              </div>
            </div>

            {/* PM2.5 24h 歷史趨勢與 1/3/6h 離散預測圖 */}
            <Pm25TrendChart
              historyResponse={safeHistory}
              forecasts={safeForecast?.forecasts ?? []}
              originAtUtc={safeForecast?.origin_at_utc ?? safeHistory?.as_of_utc ?? null}
              loading={detailLoading}
            />

            {/* 6h 內活動比較（FR-06）與測站尺度濃度×時間估算（FR-08） */}
            <ActivityEstimatorPanel
              stationId={selectedStationId}
              populationGroup={populationGroup}
              mode={mode}
              scenario={scenario}
              initialResult={safeActivity}
            />
          </div>
        )}
      </main>

      <footer className="mt-6 border-t border-slate-200 bg-white pb-24 pt-4 md:pb-5">
        <div className="mx-auto max-w-7xl px-4 text-[11px] leading-relaxed text-slate-500 sm:px-6 lg:px-8">
          <p className="font-medium text-slate-700">
            AirGuard AI｜物聯網數據分析與應用（AIoT-DA）第二組專題原型（Agent-first UX）
          </p>
          <p className="mt-0.5">
            資料來源：環境部資料開放平臺（AQX_P_07、AQX_P_432、AQX_P_13）與空氣品質監測網官方分級規則（moenv-aqi-rules-2025.1，生效 2025-01-01）。僅供測站尺度公開資料與短期模型參考，不提供街道級低污染導航、醫療診斷、個人真實吸入劑量或保證降低暴露宣稱。
          </p>
        </div>
      </footer>

      <MobileBottomNav
        activeTab={activeTab}
        onTabChange={handleTabChange}
        isDesktop={isDesktopViewport}
      />
    </div>
  );
}
