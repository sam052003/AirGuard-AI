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

function makeHealth(mode: DataMode): ApiResult<HealthResponse> {
  return {
    httpStatus: 200,
    offline: false,
    aborted: false,
    errorMessage: null,
    data: {
      status: "ok",
      api_version: "0.3",
      data_mode: mode,
      is_synthetic: mode === "synthetic_demo",
      readiness: {
        moenv_ready: true,
        model_bundle_ready: true,
        llm_ready: false,
        planner_mode: "rule_only",
        rule_version: "moenv-aqi-rules-2025.1",
        supported_horizons: [1, 3, 6],
        notes: [],
      },
      checked_at_utc: "2026-12-01T06:00:00+00:00",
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
        published_at_utc: "2026-12-01T05:00:00+00:00",
        retrieved_at_utc: "2026-12-01T06:00:00+00:00",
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
      as_of_utc: "2026-12-01T06:00:00+00:00",
      averaging_window: "hourly",
      unit: "μg/m³",
      observations: [
        {
          station_id: stationId,
          observed_at_utc: "2026-12-01T06:00:00+00:00",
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
      origin_at_utc: "2026-12-01T06:00:00+00:00",
      forecasts: [
        {
          station_id: stationId,
          horizon_hours: 1,
          pm25_ug_m3: pm1h,
          model_name: "xgboost",
          model_version: `v-${mode}`,
          origin_at: "2026-12-01T06:00:00+00:00",
          target_at: "2026-12-01T07:00:00+00:00",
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

function makeActivity(stationId: string, mode: DataMode, expVal: number): ApiResult<ActivityEstimateResponse> {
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
      as_of_utc: "2026-12-01T06:00:00+00:00",
      window_comparison: null,
      exposure_estimate: {
        status: "ok",
        station_id: stationId,
        exposure_index_ug_h_m3: expVal,
        unit: "μg·h/m³",
        coverage_ratio: 1.0,
        covered_duration_h: 1.0,
        total_duration_h: 1.0,
        is_personal_inhaled_dose: false,
        limitations: [],
      },
      official_guidance: null,
      sources: [],
      limitations: [],
      trace_id: `act-${stationId}-${mode}`,
    },
  };
}

describe("BLOCKER 2: Async Race Condition & Context Isolation Guards", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("never overwrites Live Mode UI when an older Synthetic Demo response arrives late", async () => {
    const slowSyntheticAqi = createDeferred<ApiResult<AqiResponse>>();
    const slowSyntheticFc = createDeferred<ApiResult<ForecastResponse>>();

    mockFetchHealth.mockImplementation(async (mode: DataMode) => makeHealth(mode));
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

    // 1. 初始在 Synthetic Demo 且請求 A 尚未回來 -> 使用者立即切換至正式模式（Live）
    fireEvent.click(screen.getByRole("button", { name: "正式模式（Live）" }));

    // 2. 新請求 B（Live）先完成，畫面顯示 Live Mode 與 AQI=99、預測=41.2
    await waitFor(() => {
      expect(screen.getByTestId("live-mode-banner")).toBeInTheDocument();
      expect(screen.getByTestId("official-aqi-value")).toHaveTextContent("99");
      expect(screen.getByTestId("forecast-card-1h")).toHaveTextContent("41.2");
    });

    // 3. 舊請求 A（Synthetic Demo）較晚才解析，攜帶 AQI=64 與預測=18.5
    await act(async () => {
      slowSyntheticAqi.resolve(makeAqi("32", "synthetic_demo", 64));
      slowSyntheticFc.resolve(makeForecast("32", "synthetic_demo", 18.5));
      await Promise.resolve();
    });

    // 4. 畫面絕不可被舊 Synthetic 資料覆蓋，仍維持 Live 的 99 與 41.2
    expect(screen.getByTestId("live-mode-banner")).toBeInTheDocument();
    expect(screen.getByTestId("official-aqi-value")).toHaveTextContent("99");
    expect(screen.getByTestId("forecast-card-1h")).toHaveTextContent("41.2");
  });

  it("never shows previous station data when station 32 responds after station 30", async () => {
    const slowStation32Aqi = createDeferred<ApiResult<AqiResponse>>();
    const slowStation32Fc = createDeferred<ApiResult<ForecastResponse>>();

    mockFetchHealth.mockResolvedValue(makeHealth("synthetic_demo"));
    mockFetchStations.mockResolvedValue(makeStations("synthetic_demo"));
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

    // 等測站列表出現後立即切換至大里（30）
    await waitFor(() => {
      expect(screen.getByTestId("station-btn-30")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("station-btn-30"));

    // 測站 30 先回傳 AQI=88
    await waitFor(() => {
      expect(screen.getByTestId("official-aqi-value")).toHaveTextContent("88");
      expect(screen.getByTestId("forecast-card-1h")).toHaveTextContent("31.0");
    });

    // 舊的測站 32 遲到回傳 AQI=64 -> 必須被丟棄
    await act(async () => {
      slowStation32Aqi.resolve(makeAqi("32", "synthetic_demo", 64));
      slowStation32Fc.resolve(makeForecast("32", "synthetic_demo", 18.5));
      await Promise.resolve();
    });

    expect(screen.getByTestId("official-aqi-value")).toHaveTextContent("88");
    expect(screen.getByTestId("forecast-card-1h")).toHaveTextContent("31.0");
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
          generated_at: "2026-12-01T06:00:00+00:00",
          trace_id: "stale-agent-32",
        },
      });
      await Promise.resolve();
    });

    expect(screen.queryByTestId("exposure-index-value")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-response-card")).not.toBeInTheDocument();
    expect(screen.queryByText(/舊測站 32 的合成回覆/)).not.toBeInTheDocument();
  });
});
