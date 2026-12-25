import React from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ModeBanner } from "@/components/ModeBanner";
import { OfficialAqiCard } from "@/components/OfficialAqiCard";
import { ForecastCards } from "@/components/ForecastCards";
import { Pm25TrendChart } from "@/components/Pm25TrendChart";
import { ActivityEstimatorPanel } from "@/components/ActivityEstimatorPanel";
import { AgentQueryPanel } from "@/components/AgentQueryPanel";
import { DesktopTabList, MobileBottomNav } from "@/components/NavigationTabs";
import { postAgentQuery } from "@/lib/api";
import type {
  ActivityEstimateResponse,
  AgentQueryResponse,
  AqiResponse,
  ForecastResponse,
  HealthResponse,
  HistoryResponse,
} from "@/types/api";

vi.mock("@/lib/api", () => ({
  postActivityEstimate: vi.fn(async () => ({
    ok: true,
    httpStatus: 200,
    data: {
      status: "partial",
      reason: "partial_coverage",
      data_mode: "synthetic_demo",
      is_synthetic: true,
      station_id: "32",
      activity_type: "jogging",
      population_group: "general",
      as_of_utc: "2026-12-01T06:00:00+00:00",
      window_comparison: {
        status: "partial",
        reason: "difference_within_uncertainty",
        ranking_reliable: false,
        preferred_horizon_hours: null,
        difference_ug_m3: 2.0,
        uncertainty_threshold_mae_ug_m3: 4.5,
        windows: [
          {
            horizon_hours: 1,
            target_at: "2026-12-01T07:00:00+00:00",
            predicted_pm25_ug_m3: 28.0,
            unit: "ug/m3",
            mae_ug_m3: 3.1,
            model_version: "w3_taichung6_demo",
            is_official_aqi: false,
          },
          {
            horizon_hours: 3,
            target_at: "2026-12-01T09:00:00+00:00",
            predicted_pm25_ug_m3: 26.0,
            unit: "ug/m3",
            mae_ug_m3: 4.5,
            model_version: "w3_taichung6_demo",
            is_official_aqi: false,
          },
        ],
        limitations: ["候選時段差距落於誤差範圍內，不強制指定最佳時段。"],
      },
      exposure_estimate: {
        status: "partial",
        reason: "discrete_horizon_gap",
        station_id: "32",
        exposure_index_ug_h_m3: 26.0,
        unit: "μg·h/m³",
        coverage_ratio: 0.5,
        covered_duration_h: 1.0,
        missing_duration_h: 1.0,
        total_duration_h: 2.0,
        concentration_sources: ["w3_forecast"],
        is_personal_inhaled_dose: false,
        evaluated_horizon_hours: 3,
        segments: [
          {
            segment_label: "t+3h（已覆蓋 1h）",
            station_id: "32",
            concentration_ug_m3: 26.0,
            duration_h: 1.0,
            unit: "ug/m3",
            concentration_source: "w3_forecast",
          },
          {
            segment_label: "中間未採樣小時（缺值）",
            station_id: "32",
            concentration_ug_m3: null,
            duration_h: 1.0,
            unit: "ug/m3",
            concentration_source: "missing_not_interpolated",
          },
        ],
        limitations: ["離散模型僅覆蓋 1h，其餘 1h 缺值不補 0。"],
      },
      official_guidance: null,
      sources: [],
      limitations: ["離散模型僅覆蓋 1h，其餘 1h 缺值不補 0。"],
      trace_id: "trace-act-1",
    } satisfies ActivityEstimateResponse,
    error: null,
  })),
  postAgentQuery: vi.fn(async () => ({
    ok: true,
    httpStatus: 200,
    data: {
      status: "ok",
      planner_mode: "rule_only",
      interpreted_request: {
        station_id: "32",
        activity_type: "jogging",
        population_group: "general",
      },
      official_aqi: {
        station_id: "32",
        station_name: "西屯",
        official_aqi: 76,
        aqi_level: "普通",
        observed_pm25_ug_m3: 25.0,
        pm25_moving_avg_ug_m3: 23.4,
        published_at_utc: "2026-12-01T05:00:00+00:00",
        retrieved_at_utc: "2026-12-01T06:00:00+00:00",
        is_cached: false,
        freshness_status: "fresh",
        source_id: "AQX_P_432",
      },
      official_guidance: {
        status: "ok",
        rule_version: "moenv-aqi-rules-2025.1",
        effective_date: "2025-01-01",
        aqi_level: "普通",
        population_group: "general",
        guidance_text: "正常戶外活動。",
        source_url: "https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicator.aspx",
      },
      forecasts: [],
      considered_windows: [],
      exposure_estimate: null,
      recommendation: "目前西屯站官方 AQI 為 76（普通）；模型預測 3 小時後測站 PM2.5 約 21.8 μg/m³。",
      clarification_prompts: [],
      sources: [
        {
          source_id: "AQX_P_432",
          source_url: "https://data.moenv.gov.tw",
          retrieved_at_utc: "2026-12-01T06:00:00+00:00",
          published_at_utc: "2026-12-01T05:00:00+00:00",
        },
      ],
      limitations: ["本系統僅供測站層級參考，不提供醫療診斷。"],
      tool_trace: [
        {
          step: 1,
          tool_name: "get_official_aqi",
          status: "ok",
          elapsed_ms: 12.4,
          source_version: "AQX_P_432",
        },
      ],
      verification: {
        passed: true,
        checks_run: ["official_aqi_freshness", "forecast_origin_alignment"],
        violations: [],
      },
      generated_at: "2026-12-01T06:00:00+00:00",
      trace_id: "trace-agent-1",
    } satisfies AgentQueryResponse,
    error: null,
  })),
}));

const SAMPLE_HEALTH: HealthResponse = {
  status: "ok",
  api_version: "0.3.0",
  data_mode: "synthetic_demo",
  is_synthetic: true,
  readiness: {
    moenv_ready: false,
    model_bundle_ready: true,
    llm_ready: false,
    planner_mode: "rule_only",
    rule_version: "moenv-aqi-rules-2025.1",
    supported_horizons: [1, 3, 6],
    notes: [],
  },
  checked_at_utc: "2026-12-01T06:00:00+00:00",
  trace_id: "trace-h-1",
};

describe("ModeBanner", () => {
  it("clearly marks Synthetic Demo mode and Rule-only planner", () => {
    render(
      <ModeBanner
        mode="synthetic_demo"
        scenario="normal"
        health={SAMPLE_HEALTH}
        offline={false}
        onModeChange={vi.fn()}
        onScenarioChange={vi.fn()}
      />,
    );
    expect(screen.getByTestId("synthetic-demo-banner")).toHaveTextContent("合成示範資料，非即時監測");
    expect(screen.getByText(/Rule-only/)).toBeInTheDocument();
  });

  it("shows honest Live Mode banner separating MOENV key config from actual dataset availability", () => {
    const liveHealth: HealthResponse = {
      ...SAMPLE_HEALTH,
      data_mode: "live",
      is_synthetic: false,
      readiness: {
        ...SAMPLE_HEALTH.readiness,
        moenv_ready: true,
        model_bundle_ready: false,
        hourly_store_configured: false,
      },
    };
    render(
      <ModeBanner
        mode="live"
        scenario="normal"
        health={liveHealth}
        offline={false}
        liveDataStatus={{ loading: false, stationsOk: true, aqiOk: true, historyOk: true }}
        onModeChange={vi.fn()}
        onScenarioChange={vi.fn()}
      />,
    );
    expect(screen.getByTestId("live-mode-banner")).toBeInTheDocument();
    expect(screen.getByTestId("live-moenv-config-badge")).toHaveTextContent(
      "MOENV 金鑰／來源設定：已設定（個別資料依實際查詢結果判斷）",
    );
    expect(screen.getByTestId("live-moenv-config-badge")).not.toHaveTextContent("已就緒（AQX_P_07/432/13）");
    expect(screen.getByTestId("live-ml-not-deployed-notice")).toHaveTextContent(
      "官方監測正常、真實 ML 預測仍未部署",
    );
    expect(screen.getByTestId("live-hourly-store-badge")).toHaveTextContent(
      "未設定（僅 AQX_P_13 官方日更歷史）",
    );
    expect(screen.queryByTestId("synthetic-demo-banner")).not.toBeInTheDocument();
  });

  it("never claims all MOENV datasets are healthy when moenv_ready=true but /aqi or /history fails", () => {
    const liveHealth: HealthResponse = {
      ...SAMPLE_HEALTH,
      data_mode: "live",
      is_synthetic: false,
      readiness: {
        ...SAMPLE_HEALTH.readiness,
        moenv_ready: true,
        model_bundle_ready: false,
        hourly_store_configured: false,
      },
    };
    render(
      <ModeBanner
        mode="live"
        scenario="normal"
        health={liveHealth}
        offline={false}
        liveDataStatus={{ loading: false, stationsOk: true, aqiOk: false, historyOk: false }}
        onModeChange={vi.fn()}
        onScenarioChange={vi.fn()}
      />,
    );
    expect(screen.getByTestId("live-moenv-config-badge")).toHaveTextContent(
      "已設定（個別資料依實際查詢結果判斷）",
    );
    expect(screen.getByTestId("live-upstream-degraded-notice")).toHaveTextContent("AQX_P_432 AQI");
    expect(screen.getByTestId("live-upstream-degraded-notice")).toHaveTextContent("AQX_P_13 歷史 PM2.5");
    expect(screen.queryByTestId("live-ml-not-deployed-notice")).not.toBeInTheDocument();
    expect(screen.getByTestId("live-mode-banner")).not.toHaveTextContent("官方監測正常");
  });

  it("shows offline notice when backend cannot be reached", () => {
    render(
      <ModeBanner
        mode="live"
        scenario="normal"
        health={null}
        offline={true}
        onModeChange={vi.fn()}
        onScenarioChange={vi.fn()}
      />,
    );
    expect(screen.getByText(/後端 API 離線/)).toBeInTheDocument();
  });

  it("shows fail-closed Backend Not Configured banner when deployment AIRGUARD_API_BASE_URL is missing", () => {
    render(
      <ModeBanner
        mode="synthetic_demo"
        scenario="normal"
        health={null}
        offline={false}
        backendConfigError={{
          reason: "backend_not_configured",
          message: "Vercel 部署環境尚未設定 AIRGUARD_API_BASE_URL；前端已停用 127.0.0.1 回退。",
        }}
        onModeChange={vi.fn()}
        onScenarioChange={vi.fn()}
      />,
    );
    expect(screen.getByTestId("backend-not-configured-banner")).toHaveTextContent("Backend Not Configured");
    expect(screen.getByTestId("backend-not-configured-banner")).toHaveTextContent("backend_not_configured");
    expect(screen.queryByTestId("synthetic-demo-banner")).not.toBeInTheDocument();
  });
});

describe("OfficialAqiCard", () => {
  it("separates official AQI from observed PM2.5 and shows guidance", () => {
    const resp: AqiResponse = {
      status: "ok",
      data_mode: "synthetic_demo",
      is_synthetic: true,
      official_aqi: {
        station_id: "32",
        station_name: "西屯",
        official_aqi: 76,
        aqi_level: "普通",
        observed_pm25_ug_m3: 25.0,
        pm25_moving_avg_ug_m3: 23.4,
        published_at_utc: "2026-12-01T05:00:00+00:00",
        retrieved_at_utc: "2026-12-01T06:00:00+00:00",
        is_cached: false,
        freshness_status: "fresh",
        source_id: "AQX_P_432",
      },
      official_guidance: {
        status: "ok",
        population_group: "general",
        aqi_level: "普通",
        guidance_text: "正常戶外活動。",
        rule_version: "moenv-aqi-rules-2025.1",
        effective_date: "2025-01-01",
        source_url: "https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicator.aspx",
      },
      sources: [],
      limitations: [],
      trace_id: "trace-aqi-1",
    };

    render(
      <OfficialAqiCard
        aqiResponse={resp}
        populationGroup="general"
        loading={false}
        onPopulationChange={vi.fn()}
      />,
    );

    expect(screen.getByTestId("official-aqi-value")).toHaveTextContent("76");
    expect(screen.getByText(/官方即時發布 · AQX_P_432（不等於模型預測）/)).toBeInTheDocument();
    expect(screen.getByText("正常戶外活動。")).toBeInTheDocument();
  });

  it("shows stale AQI degradation warning and suppresses live guidance", () => {
    const staleResp: AqiResponse = {
      status: "partial",
      data_mode: "synthetic_demo",
      is_synthetic: true,
      official_aqi: {
        station_id: "32",
        station_name: "西屯",
        official_aqi: 82,
        aqi_level: "普通",
        observed_pm25_ug_m3: 27.0,
        pm25_moving_avg_ug_m3: 25.1,
        published_at_utc: "2026-12-01T00:00:00+00:00",
        retrieved_at_utc: "2026-12-01T06:00:00+00:00",
        is_cached: false,
        freshness_status: "stale",
        source_id: "AQX_P_432",
      },
      official_guidance: null,
      sources: [],
      limitations: ["官方 AQI 已超過 3 小時新鮮度門檻，不提供即時活動建議。"],
      trace_id: "trace-aqi-stale",
    };

    render(
      <OfficialAqiCard
        aqiResponse={staleResp}
        populationGroup="general"
        loading={false}
        onPopulationChange={vi.fn()}
      />,
    );

    expect(screen.getByTestId("aqi-stale-warning")).toBeInTheDocument();
    expect(screen.getByText(/超過 3 小時/)).toBeInTheDocument();
  });

  it("renders unavailable state cleanly when MOENV API fails", () => {
    render(
      <OfficialAqiCard
        aqiResponse={{
          status: "unavailable",
          data_mode: "synthetic_demo",
          is_synthetic: true,
          official_aqi: null,
          official_guidance: null,
          sources: [],
          limitations: ["MOENV AQX_P_432 暫時無法連線（模擬 503）。"],
          trace_id: "trace-aqi-503",
        }}
        populationGroup="general"
        loading={false}
        onPopulationChange={vi.fn()}
      />,
    );

    expect(screen.getByTestId("aqi-unavailable-state")).toBeInTheDocument();
  });
});

describe("ForecastCards & Pm25TrendChart", () => {
  it("renders discrete 1/3/6h forecast cards and anti-interpolation legend with missing gap", () => {
    const forecastResp: ForecastResponse = {
      status: "ok",
      data_mode: "synthetic_demo",
      is_synthetic: true,
      station_id: "32",
      origin_at_utc: "2026-12-01T06:00:00+00:00",
      forecasts: [
        {
          station_id: "32",
          station_name: "西屯",
          horizon_hours: 1,
          pm25_ug_m3: 24.5,
          model_name: "Ridge",
          model_version: "w3_taichung6_demo",
          origin_at: "2026-12-01T06:00:00+00:00",
          target_at: "2026-12-01T07:00:00+00:00",
          error_reference: { mae_ug_m3: 3.1, rmse_ug_m3: 4.2 },
          is_official_aqi: false,
        },
        {
          station_id: "32",
          station_name: "西屯",
          horizon_hours: 3,
          pm25_ug_m3: 21.8,
          model_name: "LightGBM",
          model_version: "w3_taichung6_demo",
          origin_at: "2026-12-01T06:00:00+00:00",
          target_at: "2026-12-01T09:00:00+00:00",
          error_reference: { mae_ug_m3: 4.5, rmse_ug_m3: 5.8 },
          is_official_aqi: false,
        },
        {
          station_id: "32",
          station_name: "西屯",
          horizon_hours: 6,
          pm25_ug_m3: 18.2,
          model_name: "LightGBM",
          model_version: "w3_taichung6_demo",
          origin_at: "2026-12-01T06:00:00+00:00",
          target_at: "2026-12-01T12:00:00+00:00",
          error_reference: { mae_ug_m3: 5.9, rmse_ug_m3: 7.4 },
          is_official_aqi: false,
        },
      ],
      sources: [],
      limitations: [],
      trace_id: "trace-fc-1",
    };

    const historyResp: HistoryResponse = {
      status: "ok",
      data_mode: "synthetic_demo",
      is_synthetic: true,
      station_id: "32",
      as_of_utc: "2026-12-01T06:00:00+00:00",
      averaging_window: "1h",
      unit: "ug/m3",
      observations: [
        {
          station_id: "32",
          observed_at_utc: "2026-12-01T04:00:00+00:00",
          value_ug_m3: 22.0,
          unit: "ug/m3",
          quality_flag: "ok",
        },
        {
          station_id: "32",
          observed_at_utc: "2026-12-01T05:00:00+00:00",
          value_ug_m3: null,
          unit: "ug/m3",
          quality_flag: "missing",
        },
        {
          station_id: "32",
          observed_at_utc: "2026-12-01T06:00:00+00:00",
          value_ug_m3: 25.0,
          unit: "ug/m3",
          quality_flag: "ok",
        },
      ],
      quality: {
        slots: 3,
        ok: 2,
        missing: 1,
        invalid: 0,
        valid_ratio: 0.667,
      },
      sources: [],
      limitations: [],
      trace_id: "trace-hist-1",
    };

    render(
      <>
        <ForecastCards forecastResponse={forecastResp} loading={false} />
        <Pm25TrendChart
          historyResponse={historyResp}
          forecasts={forecastResp.forecasts}
          originAtUtc={forecastResp.origin_at_utc}
          loading={false}
        />
      </>,
    );

    expect(screen.getByTestId("forecast-card-1h")).toHaveTextContent("24.5");
    expect(screen.getByTestId("forecast-card-3h")).toHaveTextContent("21.8");
    expect(screen.getByTestId("forecast-card-6h")).toHaveTextContent("18.2");
    expect(screen.getByTestId("pm25-trend-svg")).toBeInTheDocument();
    expect(screen.getByText(/虛線僅作視覺連接，不代表模型對未採樣之 2h／4h／5h 時刻的真實濃度預測/)).toBeInTheDocument();
    expect(screen.getByText(/歷史缺值（null，不補 0）/)).toBeInTheDocument();
  });

  it("renders honest Live ML not-deployed notice only when model_bundle_ready=false or reason=model_bundle_missing", () => {
    render(
      <ForecastCards
        forecastResponse={{
          status: "unavailable",
          reason: "model_bundle_missing",
          data_mode: "live",
          is_synthetic: false,
          station_id: "32",
          origin_at_utc: "2026-12-22T03:00:00+00:00",
          forecasts: [],
          sources: [],
          limitations: ["真實 W3 模型封包尚未部署，絕不以合成或歷史數值冒充未來預測。"],
          trace_id: "trace-fc-live-missing",
        }}
        loading={false}
        mode="live"
        moenvReady={true}
        modelBundleReady={false}
        liveMonitoringOk={true}
      />,
    );

    expect(screen.getByTestId("forecast-unavailable-state")).toHaveTextContent(
      "官方監測正常、真實 ML 預測仍未部署（model_bundle_missing）",
    );
    expect(screen.queryByTestId("forecast-card-1h")).not.toBeInTheDocument();
  });

  it("distinguishes stale_observations when model_bundle_ready=true and never mislabels as model not deployed", () => {
    render(
      <ForecastCards
        forecastResponse={{
          status: "unavailable",
          reason: "stale_observations",
          data_mode: "live",
          is_synthetic: false,
          station_id: "32",
          origin_at_utc: "2026-12-22T03:00:00+00:00",
          forecasts: [],
          sources: [],
          limitations: ["最新有效觀測已超過 2 小時新鮮度門檻，已安全拒絕輸出預測。"],
          trace_id: "trace-fc-live-stale",
        }}
        loading={false}
        mode="live"
        moenvReady={true}
        modelBundleReady={true}
        liveMonitoringOk={true}
      />,
    );

    const alert = screen.getByTestId("forecast-unavailable-state");
    expect(alert).toHaveTextContent("模型已載入，但資料過期或歷史觀測不足，目前預測不可用（stale_observations）");
    expect(alert).toHaveTextContent("最新有效觀測已超過 2 小時新鮮度門檻");
    expect(alert).not.toHaveTextContent("真實 ML 預測仍未部署");
    expect(screen.queryByTestId("forecast-card-1h")).not.toBeInTheDocument();
  });

  it("distinguishes transient runtime forecast failure when model_bundle_ready=true without claiming model missing", () => {
    render(
      <ForecastCards
        forecastResponse={{
          status: "unavailable",
          reason: "tool_timeout",
          data_mode: "live",
          is_synthetic: false,
          station_id: "32",
          origin_at_utc: "2026-12-22T03:00:00+00:00",
          forecasts: [],
          sources: [],
          limitations: ["推論請求暫時逾時，請稍後重試。"],
          trace_id: "trace-fc-live-timeout",
        }}
        loading={false}
        mode="live"
        moenvReady={true}
        modelBundleReady={true}
        liveMonitoringOk={true}
      />,
    );

    const alert = screen.getByTestId("forecast-unavailable-state");
    expect(alert).toHaveTextContent("模型已載入，但目前預測不可用（tool_timeout）");
    expect(alert).toHaveTextContent("推論請求暫時逾時");
    expect(alert).not.toHaveTextContent("真實 ML 預測仍未部署");
    expect(screen.queryByTestId("forecast-card-1h")).not.toBeInTheDocument();
  });
});

describe("ActivityEstimatorPanel", () => {
  it("submits 2h duration and renders partial coverage warning and non-inhaled-dose disclaimer", async () => {
    render(
      <ActivityEstimatorPanel
        stationId="32"
        populationGroup="general"
        mode="synthetic_demo"
        scenario="normal"
        initialResult={null}
      />,
    );

    fireEvent.change(screen.getByLabelText("活動時長"), { target: { value: "2" } });
    fireEvent.click(screen.getByTestId("activity-submit-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("ranking-unreliable-banner")).toBeInTheDocument();
    });
    expect(screen.getByTestId("exposure-coverage")).toHaveTextContent("50%");
    expect(screen.getByText(/非個人吸入劑量/)).toBeInTheDocument();
    expect(screen.getByText(/缺值（未補 0）/)).toBeInTheDocument();
  });
});

describe("AgentQueryPanel", () => {
  it("submits natural language query and displays decision-first summary, Rule-only, verify_output, stateless followups, and progressive-disclosure tool trace", async () => {
    render(
      <AgentQueryPanel
        stationId="32"
        stationName="西屯"
        populationGroup="general"
        mode="synthetic_demo"
        scenario="normal"
      />,
    );

    expect(screen.getByText("今天想讓 AirGuard 幫你做什麼？")).toBeInTheDocument();
    expect(screen.getByTestId("agent-empty-state")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("agent-submit-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("agent-response-card")).toBeInTheDocument();
    });

    expect(screen.getByTestId("agent-recommendation-summary")).toHaveTextContent("西屯站官方 AQI 為 76");
    expect(screen.getByText(/Rule-only（確定性規則編排）/)).toBeInTheDocument();
    expect(screen.getByText(/verify_output：通過/)).toBeInTheDocument();
    expect(screen.getByTestId("agent-stateless-followups")).toHaveTextContent("非多輪對話記憶");

    // Progressive disclosure：Tool Trace 預設收合，點擊後展開
    expect(screen.queryByTestId("agent-tool-trace-table")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText(/展開去敏 Tool Trace/));
    expect(screen.getByTestId("agent-tool-trace-table")).toBeInTheDocument();
    expect(screen.getByText("get_official_aqi")).toBeInTheDocument();
  });

  it("executes real Agent queries when clicking task shortcut cards and shows honest Live ML unavailable callout", async () => {
    const mockedPostAgent = vi.mocked(postAgentQuery);
    mockedPostAgent.mockClear();

    render(
      <AgentQueryPanel
        stationId="32"
        stationName="西屯"
        populationGroup="general"
        mode="live"
        scenario="normal"
        modelBundleReady={false}
      />,
    );

    fireEvent.click(screen.getByTestId("task-card-window"));

    await waitFor(() => {
      expect(screen.getByTestId("agent-response-card")).toBeInTheDocument();
    });

    expect(mockedPostAgent).toHaveBeenCalledWith(
      expect.objectContaining({
        query_text: "比較未來 1h 與 3h 哪個時段較值得考慮？",
        station_id: "32",
        population_group: "general",
        mode: "live",
      }),
      expect.any(AbortSignal),
    );
    expect(screen.getByTestId("agent-live-ml-honesty-note")).toHaveTextContent(
      "目前僅能根據官方即時觀測評估，無法可靠推薦未來最佳時段",
    );

    // 敏感族群任務卡應以 population_group="sensitive" 查詢
    fireEvent.click(screen.getByTestId("task-card-sensitive"));
    await waitFor(() => {
      expect(mockedPostAgent).toHaveBeenCalledWith(
        expect.objectContaining({
          query_text: "敏感族群現在外出需要注意什麼？",
          population_group: "sensitive",
          mode: "live",
        }),
        expect.any(AbortSignal),
      );
    });
  });
});

describe("NavigationTabs keyboard accessibility & responsive ARIA IDs", () => {
  it("supports ArrowRight, ArrowLeft, End, and Home keyboard navigation with desktop ARIA tab IDs", () => {
    const onTabChange = vi.fn();
    render(<DesktopTabList activeTab="agent" onTabChange={onTabChange} isDesktop={true} />);

    const agentTab = screen.getByTestId("nav-tab-agent");
    expect(agentTab).toHaveAttribute("id", "desktop-tab-agent");
    expect(agentTab).toHaveAttribute("role", "tab");
    expect(agentTab).toHaveAttribute("aria-selected", "true");
    expect(agentTab).toHaveAttribute("aria-controls", "tabpanel-agent");

    fireEvent.keyDown(agentTab, { key: "ArrowRight" });
    expect(onTabChange).toHaveBeenLastCalledWith("map");

    fireEvent.keyDown(agentTab, { key: "End" });
    expect(onTabChange).toHaveBeenLastCalledWith("evidence");

    fireEvent.keyDown(agentTab, { key: "ArrowLeft" });
    expect(onTabChange).toHaveBeenLastCalledWith("evidence");

    fireEvent.keyDown(screen.getByTestId("nav-tab-evidence"), { key: "Home" });
    expect(onTabChange).toHaveBeenLastCalledWith("agent");
  });

  it("assigns explicit mobile tab IDs, keyboard navigation, and hides inactive viewport tablist from A11y tree", () => {
    const onTabChange = vi.fn();
    render(
      <>
        <DesktopTabList activeTab="agent" onTabChange={onTabChange} isDesktop={false} />
        <MobileBottomNav activeTab="agent" onTabChange={onTabChange} isDesktop={false} />
      </>,
    );

    expect(screen.getByTestId("desktop-tablist")).toHaveAttribute("hidden");
    expect(screen.getByTestId("desktop-tablist")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByTestId("nav-tab-agent")).toHaveAttribute("tabindex", "-1");

    const mobileAgentTab = screen.getByTestId("mobile-nav-tab-agent");
    expect(mobileAgentTab).toHaveAttribute("id", "mobile-tab-agent");
    expect(mobileAgentTab).toHaveAttribute("role", "tab");
    expect(mobileAgentTab).toHaveAttribute("aria-selected", "true");
    expect(mobileAgentTab).toHaveAttribute("aria-controls", "tabpanel-agent");
    expect(mobileAgentTab).toHaveAttribute("tabindex", "0");

    fireEvent.keyDown(mobileAgentTab, { key: "ArrowRight" });
    expect(onTabChange).toHaveBeenLastCalledWith("map");
    fireEvent.keyDown(mobileAgentTab, { key: "End" });
    expect(onTabChange).toHaveBeenLastCalledWith("evidence");
  });
});
