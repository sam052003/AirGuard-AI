import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { DashboardClient } from "@/components/DashboardClient";
import { ActivityEstimatorPanel } from "@/components/ActivityEstimatorPanel";
import { AgentQueryPanel } from "@/components/AgentQueryPanel";
import type { ApiResult } from "@/lib/api";
import type {
  ActivityEstimateResponse,
  AgentQueryResponse,
  AqiResponse,
  DataMode,
  ForecastResponse,
  HealthResponse,
  HistoryResponse,
  StationsResponse,
} from "@/types/api";

// Mock Leaflet dynamic map so DashboardClient renders cleanly in jsdom
vi.mock("@/components/TaichungStationMap", () => ({
  TaichungStationMap: ({
    stations,
    selectedStationId,
    onSelectStation,
  }: {
    stations: Array<{ station_id: string; station_name: string }>;
    selectedStationId: string;
    onSelectStation: (sid: string) => void;
  }) => (
    <div data-testid="mock-station-map">
      {stations.map((s) => (
        <button
          key={s.station_id}
          type="button"
          data-testid={`station-btn-${s.station_id}`}
          aria-pressed={s.station_id === selectedStationId}
          onClick={() => onSelectStation(s.station_id)}
        >
          {s.station_name}
        </button>
      ))}
    </div>
  ),
}));

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
}

function createDeferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

const mockFetchHealth = vi.fn();
const mockFetchStations = vi.fn();
const mockFetchAqi = vi.fn();
const mockFetchHistory = vi.fn();
const mockPostForecast = vi.fn();
const mockPostActivityEstimate = vi.fn();
const mockPostAgentQuery = vi.fn();

vi.mock("@/lib/api", () => ({
  fetchHealth: (...args: unknown[]) => mockFetchHealth(...args),
  fetchStations: (...args: unknown[]) => mockFetchStations(...args),
  fetchAqi: (...args: unknown[]) => mockFetchAqi(...args),
  fetchHistory: (...args: unknown[]) => mockFetchHistory(...args),
  postForecast: (...args: unknown[]) => mockPostForecast(...args),
  postActivityEstimate: (...args: unknown[]) => mockPostActivityEstimate(...args),
  postAgentQuery: (...args: unknown[]) => mockPostAgentQuery(...args),
}));

function makeHealth(
  mode: DataMode,
  opts?: { moenvReady?: boolean; modelReady?: boolean; hourlyStoreConfigured?: boolean },
): ApiResult<HealthResponse> {
  const isSynth = mode === "synthetic_demo";
  return {
    httpStatus: 200,
    offline: false,
    aborted: false,
    errorMessage: null,
    data: {
      status: isSynth || (opts?.moenvReady ?? true) ? "ok" : "degraded",
      api_version: "0.3",
      data_mode: mode,
      is_synthetic: isSynth,
      readiness: {
        moenv_ready: opts?.moenvReady ?? true,
        model_bundle_ready: opts?.modelReady ?? isSynth,
        hourly_store_configured: opts?.hourlyStoreConfigured ?? false,
        llm_ready: false,
        planner_mode: "rule_only",
        rule_version: "moenv-aqi-rules-2025.1",
        supported_horizons: [1, 3, 6],
        notes: [],
      },
      checked_at_utc: "2026-12-22T03:00:00+00:00",
      trace_id: `h-${mode}`,
    },
  };
}

function makeStations(mode: DataMode): ApiResult<StationsResponse> {
  return {
    httpStatus: 200,
    offline: false,
    aborted: false,
    errorMessage: null,
    data: {
      status: "ok",
      data_mode: mode,
      is_synthetic: mode === "synthetic_demo",
      stations: [
        {
          station_id: "32",
          station_name: "西屯",
          county: "臺中市",
          longitude_twd97: 120.6169,
          latitude_twd97: 24.1622,
          coordinate_system: "TWD97",
          coordinate_status: "ok",
          map_coordinates: { lat: 24.1622, lng: 120.6169, datum: "WGS84", accuracy_note: "ok" },
        },
        {
          station_id: "30",
          station_name: "大里",
          county: "臺中市",
          longitude_twd97: 120.6777,
          latitude_twd97: 24.0996,
          coordinate_system: "TWD97",
          coordinate_status: "ok",
          map_coordinates: { lat: 24.0996, lng: 120.6777, datum: "WGS84", accuracy_note: "ok" },
        },
      ],
      sources: [],
      limitations: [],
      trace_id: `st-${mode}`,
    },
  };
}

function makeAqi(stationId: string, mode: DataMode, aqiValue: number): ApiResult<AqiResponse> {
  return {
    httpStatus: 200,
    offline: false,
    aborted: false,
    errorMessage: null,
    data: {
      status: "ok",
      data_mode: mode,
      is_synthetic: mode === "synthetic_demo",
      official_aqi: {
        station_id: stationId,
        station_name: stationId === "32" ? "西屯" : "大里",
        official_aqi: aqiValue,
        aqi_level: "moderate",
        aqi_category: "普通",
        observed_pm25_ug_m3: 20.0,
        pm25_moving_avg_ug_m3: 19.0,
        published_at_utc: "2026-12-22T02:00:00+00:00",
        retrieved_at_utc: "2026-12-22T03:00:00+00:00",
        freshness_status: "current",
        is_cached: false,
        source_id: "AQX_P_432",
      },
      official_guidance: {
        status: "ok",
        rule_version: "moenv-aqi-rules-2025.1",
        effective_date: "2025-01-01",
        aqi_level: "moderate",
        population_group: "general",
        guidance_text: `測站 ${stationId} (${mode}) 指引`,
        source_url: "https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx",
      },
      sources: [],
      limitations: [],
      trace_id: `aqi-${stationId}-${mode}`,
    },
  };
}

function makeHistory(stationId: string, mode: DataMode): ApiResult<HistoryResponse> {
  return {
    httpStatus: 200,
    offline: false,
    aborted: false,
    errorMessage: null,
    data: {
      status: "ok",
      data_mode: mode,
      is_synthetic: mode === "synthetic_demo",
      station_id: stationId,
      as_of_utc: "2026-12-22T03:00:00+00:00",
      averaging_window: "hourly",
      unit: "μg/m³",
      observations: [
        {
          station_id: stationId,
          observed_at_utc: "2026-12-22T02:00:00+00:00",
          value_ug_m3: stationId === "32" ? 18.0 : 33.0,
          unit: "μg/m³",
          quality_flag: "ok",
        },
      ],
      quality: { slots: 1, ok: 1, missing: 0, invalid: 0, valid_ratio: 1 },
      sources: [],
      limitations: [],
      trace_id: `hist-${stationId}-${mode}`,
    },
  };
}

function makeForecast(stationId: string, mode: DataMode, pm1h: number): ApiResult<ForecastResponse> {
  return {
    httpStatus: 200,
    offline: false,
    aborted: false,
    errorMessage: null,
    data: {
      status: "ok",
      data_mode: mode,
      is_synthetic: mode === "synthetic_demo",
      station_id: stationId,
      origin_at_utc: "2026-12-22T03:00:00+00:00",
      forecasts: [
        {
          station_id: stationId,
          horizon_hours: 1,
          pm25_ug_m3: pm1h,
          model_name: "xgboost",
          model_version: `v-${mode}`,
          origin_at: "2026-12-22T03:00:00+00:00",
          target_at: "2026-12-22T04:00:00+00:00",
          error_reference: { mae_ug_m3: 2.5 },
          is_official_aqi: false,
        },
      ],
      sources: [],
      limitations: [],
      trace_id: `fc-${stationId}-${mode}`,
    },
  };
}

function makeForecastUnavailable(stationId: string, mode: DataMode): ApiResult<ForecastResponse> {
  return {
    httpStatus: 503,
    offline: false,
    aborted: false,
    errorMessage: null,
    data: {
      status: "unavailable",
      reason: "model_bundle_missing",
      data_mode: mode,
      is_synthetic: mode === "synthetic_demo",
      station_id: stationId,
      origin_at_utc: "2026-12-22T03:00:00+00:00",
      forecasts: [],
      sources: [],
      limitations: ["真實 W3 模型尚未部署，不以當下或歷史濃度冒充未來預測。"],
      trace_id: `fc-unavail-${stationId}-${mode}`,
    },
  };
}

function makeActivity(stationId: string, mode: DataMode, expVal: number | null): ApiResult<ActivityEstimateResponse> {
  const unavailable = expVal === null;
  return {
    httpStatus: unavailable ? 503 : 200,
    offline: false,
    aborted: false,
    errorMessage: null,
    data: {
      status: unavailable ? "unavailable" : "ok",
      reason: unavailable ? "model_bundle_missing" : null,
      data_mode: mode,
      is_synthetic: mode === "synthetic_demo",
      station_id: stationId,
      as_of_utc: "2026-12-22T03:00:00+00:00",
      window_comparison: null,
      exposure_estimate: {
        status: unavailable ? "unavailable" : "ok",
        reason: unavailable ? "model_bundle_missing" : null,
        station_id: stationId,
        exposure_index_ug_h_m3: expVal,
        unit: "μg·h/m³",
        coverage_ratio: unavailable ? 0.0 : 1.0,
        covered_duration_h: unavailable ? 0.0 : 1.0,
        total_duration_h: 1.0,
        is_personal_inhaled_dose: false,
        limitations: unavailable ? ["無已驗證未來預測，覆蓋率 0%。"] : [],
      },
      official_guidance: null,
      sources: [],
      limitations: unavailable ? ["無已驗證未來預測，覆蓋率 0%。"] : [],
      trace_id: `act-${stationId}-${mode}`,
    },
  };
}

function makeAgentResponse(
  stationId: string,
  populationGroup: string,
  mode: DataMode = "live",
): ApiResult<AgentQueryResponse> {
  return {
    httpStatus: 200,
    offline: false,
    aborted: false,
    dataModeHeader: mode,
    errorMessage: null,
    data: {
      status: "ok",
      planner_mode: "rule_only",
      interpreted_request: { station_id: stationId, population_group: populationGroup },
      official_aqi: {
        station_id: stationId,
        station_name: stationId === "32" ? "西屯" : "大里",
        official_aqi: 58,
        aqi_level: "moderate",
        aqi_category: "普通",
        observed_pm25_ug_m3: 18.0,
        published_at_utc: "2026-12-22T02:00:00+00:00",
        retrieved_at_utc: "2026-12-22T03:00:00+00:00",
        freshness_status: "current",
        is_cached: false,
        source_id: "AQX_P_432",
      },
      official_guidance: null,
      forecasts: [],
      considered_windows: [],
      exposure_estimate: null,
      recommendation: `測站 ${stationId}（${populationGroup}）官方即時評估完成。`,
      clarification_prompts: [],
      sources: [
        {
          source_id: "AQX_P_432",
          source_url: "https://data.moenv.gov.tw",
          retrieved_at_utc: "2026-12-22T03:00:00+00:00",
        },
      ],
      limitations: ["真實 W3 模型尚未部署。"],
      tool_trace: [
        { step: 1, tool_name: "get_official_aqi", status: "ok", elapsed_ms: 8.2, source_version: "AQX_P_432" },
      ],
      verification: { passed: true, checks_run: ["official_aqi_freshness"], violations: [] },
      generated_at: "2026-12-22T03:00:00+00:00",
      trace_id: `agent-${stationId}-${populationGroup}`,
    },
  };
}

describe("Agent-first Navigation, Live-first Default, Fail-Closed Degradation & Async Race Condition Guards", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.history.replaceState(null, "", "/");
  });

  it("lands on AI 決策 tab in Live Mode by default, renders official context, degrades missing ML safely across tabs, and executes sensitive task shortcut without race abort", async () => {
    mockFetchHealth.mockImplementation(async (mode: DataMode) =>
      makeHealth(mode, { moenvReady: true, modelReady: false, hourlyStoreConfigured: false }),
    );
    mockFetchStations.mockImplementation(async (mode: DataMode) => makeStations(mode));
    mockFetchAqi.mockImplementation(async (sid: string, _g: string, mode: DataMode) => makeAqi(sid, mode, 58));
    mockFetchHistory.mockImplementation(async (sid: string, _h: number, mode: DataMode) => makeHistory(sid, mode));
    mockPostForecast.mockImplementation(async (payload: { station_id: string; mode: DataMode }) =>
      makeForecastUnavailable(payload.station_id, payload.mode),
    );
    mockPostActivityEstimate.mockImplementation(async (payload: { station_id: string; mode: DataMode }) =>
      makeActivity(payload.station_id, payload.mode, null),
    );
    mockPostAgentQuery.mockImplementation(
      async (payload: { station_id: string; population_group: string; mode: DataMode }) =>
        makeAgentResponse(payload.station_id, payload.population_group, payload.mode),
    );

    render(<DashboardClient />);

    // 1. 預設落地在「AI 決策」分頁 ＋ Live Mode，首屏即可看到任務快捷與情境側欄
    await waitFor(() => {
      expect(screen.getByTestId("tabpanel-agent")).toBeInTheDocument();
      expect(screen.getByTestId("live-mode-banner")).toBeInTheDocument();
      expect(screen.getByTestId("sidebar-aqi-value")).toHaveTextContent("58");
      expect(screen.getByTestId("sidebar-forecast-unavailable")).toHaveTextContent(
        "官方監測正常、真實 ML 預測仍未部署",
      );
    });

    expect(mockFetchHealth).toHaveBeenCalledWith("live", expect.any(AbortSignal));
    expect(screen.getByTestId("live-ml-not-deployed-notice")).toHaveTextContent(
      "官方監測正常、真實 ML 預測仍未部署",
    );
    expect(screen.queryByTestId("synthetic-demo-banner")).not.toBeInTheDocument();

    // 2. 點擊「敏感族群要注意什麼？」自動切換族群為 sensitive 並安全完成 Agent 查詢（不被 effect 中止）
    fireEvent.click(screen.getByTestId("task-card-sensitive"));
    await waitFor(() => {
      expect(screen.getByTestId("agent-pop-sensitive")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByTestId("agent-response-card")).toBeInTheDocument();
    });
    expect(screen.getByTestId("agent-recommendation-summary")).toHaveTextContent("測站 32（sensitive）");
    expect(screen.getByTestId("agent-live-ml-honesty-note")).toHaveTextContent(
      "目前僅能根據官方即時觀測評估，無法可靠推薦未來最佳時段",
    );

    // 3. 切換至「分析依據」分頁，驗證完整官方 AQI、預測降級與暴露覆蓋率 0%
    fireEvent.click(screen.getByTestId("nav-tab-evidence"));
    await waitFor(() => {
      expect(screen.getByTestId("tabpanel-evidence")).toBeInTheDocument();
      expect(screen.getByTestId("official-aqi-value")).toHaveTextContent("58");
      expect(screen.getByTestId("forecast-unavailable-state")).toHaveTextContent(
        "官方監測正常、真實 ML 預測仍未部署",
      );
      expect(screen.getByTestId("exposure-index-value")).toHaveTextContent("無法計算");
      expect(screen.getByTestId("exposure-coverage")).toHaveTextContent("0%");
    });
    expect(window.location.hash).toBe("#evidence");
  });

  it("never auto-falls back to Synthetic Demo when Live MOENV API returns 503 unavailable", async () => {
    mockFetchHealth.mockResolvedValue(makeHealth("live", { moenvReady: false, modelReady: false }));
    mockFetchStations.mockResolvedValue({
      httpStatus: 503,
      offline: false,
      aborted: false,
      errorMessage: null,
      data: {
        status: "unavailable",
        reason: "moenv_api_key_missing",
        data_mode: "live",
        is_synthetic: false,
        stations: [],
        sources: [],
        limitations: ["尚未設定 MOENV_API_KEY，絕不自動回退至合成資料。"],
        trace_id: "st-503",
      },
    });
    mockFetchAqi.mockResolvedValue({
      httpStatus: 503,
      offline: false,
      aborted: false,
      errorMessage: null,
      data: {
        status: "unavailable",
        data_mode: "live",
        is_synthetic: false,
        official_aqi: null,
        official_guidance: null,
        sources: [],
        limitations: ["MOENV AQX_P_432 不可用（503），不回退合成資料。"],
        trace_id: "aqi-503",
      },
    });
    mockFetchHistory.mockResolvedValue({
      httpStatus: 503,
      offline: false,
      aborted: false,
      errorMessage: null,
      data: {
        status: "unavailable",
        data_mode: "live",
        is_synthetic: false,
        station_id: "32",
        averaging_window: "hourly",
        unit: "μg/m³",
        observations: [],
        quality: { slots: 0, ok: 0, missing: 0, invalid: 0, valid_ratio: null },
        sources: [],
        limitations: [],
        trace_id: "hist-503",
      },
    });
    mockPostForecast.mockResolvedValue(makeForecastUnavailable("32", "live"));
    mockPostActivityEstimate.mockResolvedValue(makeActivity("32", "live", null));

    render(<DashboardClient />);

    await waitFor(() => {
      expect(screen.getByTestId("live-mode-banner")).toBeInTheDocument();
      expect(screen.getByTestId("sidebar-aqi-unavailable")).toBeInTheDocument();
      expect(screen.getByTestId("sidebar-forecast-unavailable")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId("nav-tab-evidence"));
    await waitFor(() => {
      expect(screen.getByTestId("aqi-unavailable-state")).toBeInTheDocument();
      expect(screen.getByTestId("forecast-unavailable-state")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("synthetic-demo-banner")).not.toBeInTheDocument();
    expect(mockFetchHealth).not.toHaveBeenCalledWith("synthetic_demo", expect.anything());
  });

  it("reports per-dataset failure and loaded-model stale forecast truthfully when moenv_ready=true and model_bundle_ready=true", async () => {
    mockFetchHealth.mockResolvedValue(
      makeHealth("live", { moenvReady: true, modelReady: true, hourlyStoreConfigured: true }),
    );
    mockFetchStations.mockResolvedValue(makeStations("live"));
    mockFetchAqi.mockResolvedValue({
      httpStatus: 503,
      offline: false,
      aborted: false,
      errorMessage: null,
      data: {
        status: "unavailable",
        data_mode: "live",
        is_synthetic: false,
        official_aqi: null,
        official_guidance: null,
        sources: [],
        limitations: ["AQX_P_432 上游暫時逾時。"],
        trace_id: "aqi-live-upstream-fail",
      },
    });
    mockFetchHistory.mockResolvedValue({
      httpStatus: 503,
      offline: false,
      aborted: false,
      errorMessage: null,
      data: {
        status: "unavailable",
        data_mode: "live",
        is_synthetic: false,
        station_id: "32",
        averaging_window: "hourly",
        unit: "μg/m³",
        observations: [],
        quality: { slots: 0, ok: 0, missing: 0, invalid: 0, valid_ratio: null },
        sources: [],
        limitations: ["AQX_P_13 上游暫時不可用。"],
        trace_id: "hist-live-upstream-fail",
      },
    });
    mockPostForecast.mockResolvedValue({
      httpStatus: 503,
      offline: false,
      aborted: false,
      errorMessage: null,
      data: {
        status: "unavailable",
        reason: "stale_observations",
        data_mode: "live",
        is_synthetic: false,
        station_id: "32",
        origin_at_utc: "2026-12-22T03:00:00+00:00",
        forecasts: [],
        sources: [],
        limitations: ["最新有效觀測超過 2 小時新鮮度門檻，不產出預測。"],
        trace_id: "fc-live-stale",
      },
    });
    mockPostActivityEstimate.mockResolvedValue(makeActivity("32", "live", null));

    render(<DashboardClient />);

    await waitFor(() => {
      expect(screen.getByTestId("live-upstream-degraded-notice")).toBeInTheDocument();
      expect(screen.getByTestId("sidebar-forecast-unavailable")).toHaveTextContent(
        "模型已載入，但資料過期或歷史觀測不足，目前預測不可用（stale_observations）",
      );
    });

    // 1) 絕不宣稱 AQX_P_07/432/13 全部正常，並明確列出失敗之資料集
    expect(screen.getByTestId("live-moenv-config-badge")).toHaveTextContent(
      "已設定（個別資料依實際查詢結果判斷）",
    );
    expect(screen.getByTestId("live-upstream-degraded-notice")).toHaveTextContent("AQX_P_432 AQI");
    expect(screen.getByTestId("live-upstream-degraded-notice")).toHaveTextContent("AQX_P_13 歷史 PM2.5");
    expect(screen.getByTestId("live-mode-banner")).not.toHaveTextContent("官方監測正常");

    // 2) 切至「分析依據」確認 ForecastCards 同樣精確呈現 stale_observations，絕不誤報未部署
    fireEvent.click(screen.getByTestId("nav-tab-evidence"));
    await waitFor(() => {
      expect(screen.getByTestId("forecast-unavailable-state")).toBeInTheDocument();
    });
    const fcAlert = screen.getByTestId("forecast-unavailable-state");
    expect(fcAlert).toHaveTextContent("模型已載入，但資料過期或歷史觀測不足，目前預測不可用（stale_observations）");
    expect(fcAlert).not.toHaveTextContent("真實 ML 預測仍未部署");
    expect(screen.queryByTestId("forecast-card-1h")).not.toBeInTheDocument();
    expect(screen.queryByTestId("synthetic-demo-banner")).not.toBeInTheDocument();
  });

  it("never overwrites Live Mode UI when an older Synthetic Demo response arrives late after toggling Live -> Demo -> Live", async () => {
    const slowSyntheticAqi = createDeferred<ApiResult<AqiResponse>>();
    const slowSyntheticFc = createDeferred<ApiResult<ForecastResponse>>();

    mockFetchHealth.mockImplementation(async (mode: DataMode) => makeHealth(mode, { modelReady: true }));
    mockFetchStations.mockImplementation(async (mode: DataMode) => makeStations(mode));
    mockFetchHistory.mockImplementation(async (sid: string, _h: number, mode: DataMode) => makeHistory(sid, mode));
    mockPostActivityEstimate.mockImplementation(async (payload: { station_id: string; mode: DataMode }) =>
      makeActivity(payload.station_id, payload.mode, payload.mode === "live" ? 41.2 : 18.5),
    );
    mockFetchAqi.mockImplementation((sid: string, _g: string, mode: DataMode) => {
      if (mode === "synthetic_demo") return slowSyntheticAqi.promise;
      return Promise.resolve(makeAqi(sid, "live", 99));
    });
    mockPostForecast.mockImplementation((payload: { station_id: string; mode: DataMode }) => {
      if (payload.mode === "synthetic_demo") return slowSyntheticFc.promise;
      return Promise.resolve(makeForecast(payload.station_id, "live", 41.2));
    });

    render(<DashboardClient />);

    // 1. 初始預設在 Live 模式，確認側欄 AQI=99
    await waitFor(() => {
      expect(screen.getByTestId("live-mode-banner")).toBeInTheDocument();
      expect(screen.getByTestId("sidebar-aqi-value")).toHaveTextContent("99");
    });

    // 2. 使用者切換至離線合成示範（請求尚未回傳），隨即切回正式模式（Live）
    fireEvent.click(screen.getByRole("button", { name: "離線合成示範" }));
    expect(screen.getByTestId("synthetic-demo-banner")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "正式模式（Live）" }));

    // 3. 新請求（Live）先完成，畫面顯示 Live Mode 與 AQI=99、預測=41.2
    await waitFor(() => {
      expect(screen.getByTestId("live-mode-banner")).toBeInTheDocument();
      expect(screen.getByTestId("sidebar-aqi-value")).toHaveTextContent("99");
      expect(screen.getByTestId("sidebar-forecast-1h")).toHaveTextContent("41.2");
    });

    // 4. 舊請求（Synthetic Demo）較晚才解析，攜帶 AQI=64 與預測=18.5 -> 絕不可覆蓋 Live UI
    await act(async () => {
      slowSyntheticAqi.resolve(makeAqi("32", "synthetic_demo", 64));
      slowSyntheticFc.resolve(makeForecast("32", "synthetic_demo", 18.5));
      await Promise.resolve();
    });

    expect(screen.getByTestId("live-mode-banner")).toBeInTheDocument();
    expect(screen.getByTestId("sidebar-aqi-value")).toHaveTextContent("99");
    expect(screen.getByTestId("sidebar-forecast-1h")).toHaveTextContent("41.2");

    // 切至「分析依據」同樣保持 Live 資料，無合成污染
    fireEvent.click(screen.getByTestId("nav-tab-evidence"));
    expect(screen.getByTestId("official-aqi-value")).toHaveTextContent("99");
    expect(screen.getByTestId("forecast-card-1h")).toHaveTextContent("41.2");
  });

  it("never shows previous station data when station 32 responds after station 30 across Map and Agent tabs", async () => {
    const slowStation32Aqi = createDeferred<ApiResult<AqiResponse>>();
    const slowStation32Fc = createDeferred<ApiResult<ForecastResponse>>();

    mockFetchHealth.mockResolvedValue(makeHealth("live", { modelReady: true }));
    mockFetchStations.mockResolvedValue(makeStations("live"));
    mockFetchHistory.mockImplementation(async (sid: string, _h: number, mode: DataMode) => makeHistory(sid, mode));
    mockPostActivityEstimate.mockImplementation(async (payload: { station_id: string; mode: DataMode }) =>
      makeActivity(payload.station_id, payload.mode, payload.station_id === "30" ? 31.0 : 18.5),
    );
    mockFetchAqi.mockImplementation((sid: string, _g: string, mode: DataMode) => {
      if (sid === "32") return slowStation32Aqi.promise;
      return Promise.resolve(makeAqi("30", mode, 88));
    });
    mockPostForecast.mockImplementation((payload: { station_id: string; mode: DataMode }) => {
      if (payload.station_id === "32") return slowStation32Fc.promise;
      return Promise.resolve(makeForecast("30", payload.mode, 31.0));
    });

    render(<DashboardClient />);

    // 切至「空品地圖」選取大里（30），再點擊「以此測站詢問 AI 決策」回到首頁
    fireEvent.click(screen.getByTestId("nav-tab-map"));
    await waitFor(() => {
      expect(screen.getByTestId("station-btn-30")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("station-btn-30"));
    fireEvent.click(screen.getByTestId("map-ask-agent-btn"));

    // 測站 30 先回傳 AQI=88
    await waitFor(() => {
      expect(screen.getByTestId("tabpanel-agent")).toBeInTheDocument();
      expect(screen.getByTestId("sidebar-aqi-value")).toHaveTextContent("88");
      expect(screen.getByTestId("sidebar-forecast-1h")).toHaveTextContent("31.0");
    });

    // 舊的測站 32 遲到回傳 AQI=64 -> 必須被丟棄
    await act(async () => {
      slowStation32Aqi.resolve(makeAqi("32", "live", 64));
      slowStation32Fc.resolve(makeForecast("32", "live", 18.5));
      await Promise.resolve();
    });

    expect(screen.getByTestId("sidebar-aqi-value")).toHaveTextContent("88");
    expect(screen.getByTestId("sidebar-forecast-1h")).toHaveTextContent("31.0");
  });

  it("discards in-flight Activity and Agent responses after switching station or mode", async () => {
    const slowAct32 = createDeferred<ApiResult<ActivityEstimateResponse>>();
    const slowAgent32 = createDeferred<ApiResult<AgentQueryResponse>>();

    mockPostActivityEstimate.mockReturnValueOnce(slowAct32.promise);
    mockPostAgentQuery.mockReturnValueOnce(slowAgent32.promise);

    const { rerender } = render(
      <>
        <ActivityEstimatorPanel
          stationId="32"
          populationGroup="general"
          mode="synthetic_demo"
          scenario="normal"
          initialResult={null}
        />
        <AgentQueryPanel
          stationId="32"
          stationName="西屯"
          populationGroup="general"
          mode="synthetic_demo"
          scenario="normal"
        />
      </>,
    );

    // 1. 於測站 32 (synthetic_demo) 送出查詢
    fireEvent.click(screen.getByTestId("activity-submit-btn"));
    fireEvent.click(screen.getByTestId("agent-submit-btn"));

    // 2. 在回應抵達前，使用者切換至測站 30 + Live 模式
    rerender(
      <>
        <ActivityEstimatorPanel
          stationId="30"
          populationGroup="general"
          mode="live"
          scenario="normal"
          initialResult={null}
        />
        <AgentQueryPanel
          stationId="30"
          stationName="大里"
          populationGroup="general"
          mode="live"
          scenario="normal"
        />
      </>,
    );

    // 3. 舊的測站 32 (synthetic_demo) 回覆遲到抵達 -> 絕不可渲染於新畫面
    await act(async () => {
      slowAct32.resolve(makeActivity("32", "synthetic_demo", 19.99));
      slowAgent32.resolve({
        httpStatus: 200,
        offline: false,
        aborted: false,
        dataModeHeader: "synthetic_demo",
        errorMessage: null,
        data: {
          status: "ok",
          planner_mode: "rule_only",
          interpreted_request: { station_id: "32" },
          official_aqi: null,
          official_guidance: null,
          forecasts: [],
          considered_windows: [],
          exposure_estimate: null,
          recommendation: "舊測站 32 的合成回覆",
          clarification_prompts: [],
          sources: [],
          limitations: [],
          tool_trace: [],
          verification: { passed: true, checks_run: [], violations: [] },
          generated_at: "2026-12-22T03:00:00+00:00",
          trace_id: "stale-agent-32",
        },
      });
      await Promise.resolve();
    });

    expect(screen.queryByTestId("exposure-index-value")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-response-card")).not.toBeInTheDocument();
    expect(screen.queryByText(/舊測站 32 的合成回覆/)).not.toBeInTheDocument();
  });

  it("PR #55 R1 P1: preserves Agent answer, typed query, and expanded trace across Map/Evidence round-trip with zero redundant POST", async () => {
    mockFetchHealth.mockResolvedValue(makeHealth("live", { moenvReady: true, modelReady: false }));
    mockFetchStations.mockResolvedValue(makeStations("live"));
    mockFetchAqi.mockImplementation(async (sid: string, _g: string, mode: DataMode) => makeAqi(sid, mode, 58));
    mockFetchHistory.mockImplementation(async (sid: string, _h: number, mode: DataMode) => makeHistory(sid, mode));
    mockPostForecast.mockImplementation(async (p: { station_id: string; mode: DataMode }) =>
      makeForecastUnavailable(p.station_id, p.mode),
    );
    mockPostActivityEstimate.mockImplementation(async (p: { station_id: string; mode: DataMode }) =>
      makeActivity(p.station_id, p.mode, null),
    );
    mockPostAgentQuery.mockImplementation(
      async (p: { station_id: string; population_group: string; mode: DataMode }) =>
        makeAgentResponse(p.station_id, p.population_group, p.mode),
    );

    render(<DashboardClient />);

    await waitFor(() => {
      expect(screen.getByTestId("sidebar-aqi-value")).toHaveTextContent("58");
    });

    const input = screen.getByLabelText("輸入空氣品質與戶外活動查詢問題") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "請問西屯現在適合散步 30 分鐘嗎？" } });
    fireEvent.click(screen.getByTestId("agent-submit-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("agent-response-card")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("agent-evidence-toggle"));
    expect(screen.getByTestId("agent-tool-trace-table")).toBeInTheDocument();
    expect(mockPostAgentQuery).toHaveBeenCalledTimes(1);

    // 1. 切至空品地圖 -> Agent tabpanel 隱藏且 aria-hidden="true"，不重複呼叫 API
    fireEvent.click(screen.getByTestId("nav-tab-map"));
    expect(screen.getByTestId("tabpanel-map")).toHaveAttribute("aria-labelledby", "desktop-tab-map");
    expect(screen.getByTestId("tabpanel-agent")).toHaveAttribute("hidden");
    expect(screen.getByTestId("tabpanel-agent")).toHaveAttribute("aria-hidden", "true");

    // 2. 返回 AI 決策 -> 原輸入文字、回答與展開中的 Tool Trace 完整保留，且無冗餘 POST
    fireEvent.click(screen.getByTestId("nav-tab-agent"));
    expect(screen.getByTestId("tabpanel-agent")).not.toHaveAttribute("hidden");
    expect(input.value).toBe("請問西屯現在適合散步 30 分鐘嗎？");
    expect(screen.getByTestId("agent-recommendation-summary")).toHaveTextContent("測站 32（general）");
    expect(screen.getByTestId("agent-tool-trace-table")).toBeInTheDocument();
    expect(mockPostAgentQuery).toHaveBeenCalledTimes(1);

    // 3. 經「分析依據」再返回 -> 同樣保留上下文與回答，仍僅 1 次 POST
    fireEvent.click(screen.getByTestId("agent-open-evidence-btn"));
    expect(screen.getByTestId("tabpanel-evidence")).toHaveAttribute("aria-labelledby", "desktop-tab-evidence");
    fireEvent.click(screen.getByTestId("nav-tab-agent"));
    expect(screen.getByTestId("agent-recommendation-summary")).toHaveTextContent("測站 32（general）");
    expect(mockPostAgentQuery).toHaveBeenCalledTimes(1);
  });

  it("PR #55 R1 P1: keeps in-flight Agent query alive across unchanged tab switches, but invalidates and rejects late response when station/population/mode changes away", async () => {
    const deferredAgent1 = createDeferred<ApiResult<AgentQueryResponse>>();
    const deferredAgent2 = createDeferred<ApiResult<AgentQueryResponse>>();

    mockFetchHealth.mockImplementation(async (mode: DataMode) => makeHealth(mode, { moenvReady: true, modelReady: false }));
    mockFetchStations.mockImplementation(async (mode: DataMode) => makeStations(mode));
    mockFetchAqi.mockImplementation(async (sid: string, _g: string, mode: DataMode) => makeAqi(sid, mode, 58));
    mockFetchHistory.mockImplementation(async (sid: string, _h: number, mode: DataMode) => makeHistory(sid, mode));
    mockPostForecast.mockImplementation(async (p: { station_id: string; mode: DataMode }) =>
      makeForecastUnavailable(p.station_id, p.mode),
    );
    mockPostActivityEstimate.mockImplementation(async (p: { station_id: string; mode: DataMode }) =>
      makeActivity(p.station_id, p.mode, null),
    );
    mockPostAgentQuery
      .mockReturnValueOnce(deferredAgent1.promise)
      .mockReturnValueOnce(deferredAgent2.promise);

    render(<DashboardClient />);

    await waitFor(() => {
      expect(screen.getByTestId("sidebar-aqi-value")).toHaveTextContent("58");
    });

    // 1. 進行中查詢切換至「空品地圖」再切至「分析依據」（測站／模式未變）-> 查詢完成後返回 AI 決策可見結果
    fireEvent.click(screen.getByTestId("agent-submit-btn"));
    fireEvent.click(screen.getByTestId("nav-tab-map"));
    fireEvent.click(screen.getByTestId("nav-tab-evidence"));

    await act(async () => {
      deferredAgent1.resolve(makeAgentResponse("32", "general"));
      await Promise.resolve();
    });

    fireEvent.click(screen.getByTestId("nav-tab-agent"));
    expect(screen.getByTestId("agent-recommendation-summary")).toHaveTextContent("測站 32（general）");

    // 2. 在「空品地圖」切換測站至大里（30）-> 返回 AI 決策時舊的西屯回答必須清除
    fireEvent.click(screen.getByTestId("nav-tab-map"));
    fireEvent.click(screen.getByTestId("station-btn-30"));
    fireEvent.click(screen.getByTestId("map-ask-agent-btn"));
    expect(screen.queryByTestId("agent-response-card")).not.toBeInTheDocument();

    // 3. 在大里送出延遲查詢 -> 切到「分析依據」並切換為離線合成示範 -> 舊的 Live 回應遲到必須被拒收
    fireEvent.click(screen.getByTestId("agent-submit-btn"));
    fireEvent.click(screen.getByTestId("nav-tab-evidence"));
    fireEvent.click(screen.getByRole("button", { name: "離線合成示範" }));

    await act(async () => {
      deferredAgent2.resolve(makeAgentResponse("30", "general"));
      await Promise.resolve();
    });

    fireEvent.click(screen.getByTestId("nav-tab-agent"));
    expect(screen.queryByTestId("agent-response-card")).not.toBeInTheDocument();
  });

  it("PR #55 R1 P2: links tabpanel aria-labelledby to mobile-tab-* IDs when viewport is mobile (< 768px)", async () => {
    const origMatchMedia = window.matchMedia;
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: false,
        media: query,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
      })),
    });

    try {
      mockFetchHealth.mockResolvedValue(makeHealth("live", { moenvReady: true, modelReady: false }));
      mockFetchStations.mockResolvedValue(makeStations("live"));
      mockFetchAqi.mockResolvedValue(makeAqi("32", "live", 58));
      mockFetchHistory.mockResolvedValue(makeHistory("32", "live"));
      mockPostForecast.mockResolvedValue(makeForecastUnavailable("32", "live"));
      mockPostActivityEstimate.mockResolvedValue(makeActivity("32", "live", null));

      render(<DashboardClient />);

      await waitFor(() => {
        expect(screen.getByTestId("tabpanel-agent")).toHaveAttribute("aria-labelledby", "mobile-tab-agent");
      });
      expect(screen.getByTestId("mobile-nav-tab-agent")).toHaveAttribute("id", "mobile-tab-agent");
      expect(screen.getByTestId("desktop-tablist")).toHaveAttribute("hidden");
      expect(screen.getByTestId("desktop-tablist")).toHaveAttribute("aria-hidden", "true");

      fireEvent.click(screen.getByTestId("mobile-nav-tab-map"));
      expect(screen.getByTestId("tabpanel-map")).toHaveAttribute("aria-labelledby", "mobile-tab-map");
      expect(screen.getByTestId("tabpanel-agent")).toHaveAttribute("hidden");
    } finally {
      Object.defineProperty(window, "matchMedia", { writable: true, value: origMatchMedia });
    }
  });
});
