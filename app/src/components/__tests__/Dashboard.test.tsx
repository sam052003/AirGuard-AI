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
  DataMode,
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
  postAgentQuery: vi.fn(async (payload?: { mode?: DataMode }) => ({
    ok: true,
    httpStatus: 200,
    offline: false,
    dataModeHeader: payload?.mode ?? "synthetic_demo",
    errorMessage: null,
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

  it("displays isolated Live ML Canary Preview and ML Runtime readiness badges without claiming Production cutover", () => {
    render(
      <ModeBanner
        mode="live"
        scenario="normal"
        isIsolatedCanary={true}
        health={{
          status: "ok",
          api_version: "0.3",
          data_mode: "live",
          is_synthetic: false,
          readiness: {
            ...SAMPLE_HEALTH.readiness,
            moenv_ready: true,
            model_bundle_ready: true,
            hourly_store_configured: true,
            ml_runtime_ready: true,
            ml_live_verified: false,
          },
          checked_at_utc: "2026-12-26T09:00:00+00:00",
          trace_id: "trace-canary-banner",
        }}
        offline={false}
        liveDataStatus={{ loading: false, stationsOk: true, aqiOk: true, historyOk: true }}
        onModeChange={vi.fn()}
        onScenarioChange={vi.fn()}
      />,
    );

    expect(screen.getByTestId("isolated-canary-preview-badge")).toHaveTextContent(
      "隔離 Live ML Canary Preview（非正式 Production）",
    );
    expect(screen.getByTestId("live-ml-runtime-badge")).toHaveTextContent(
      "Live ML Runtime：就緒（隔離實測／未簽章切流）",
    );
    expect(screen.queryByTestId("live-ml-not-deployed-notice")).not.toBeInTheDocument();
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

  it("renders structured official_guidance, considered_windows, ranking_reliable, exposure_estimate, MAE, and avoids false ML-not-deployed warning on Live AQI-only or loaded-model failure", async () => {
    const mockedPostAgent = vi.mocked(postAgentQuery);
    mockedPostAgent.mockClear();

    // 1) 完整 8 工具結構化回覆（含官方指引、1/3h 預測＋MAE、保守平手 considered_windows、暴露估算 100% 覆蓋）
    mockedPostAgent.mockResolvedValueOnce({
      httpStatus: 200,
      offline: false,
      dataModeHeader: "live",
      errorMessage: null,
      data: {
        status: "partial",
        planner_mode: "rule_only",
        interpreted_request: {
          station_id: "32",
          activity_type: "cycling",
          population_group: "general",
          requested_horizons: [1, 3],
          ranking_reliable: false,
          preferred_horizon_hours: null,
          forecast_freshness_status: "current",
          missing_long_lags: ["lag_48h", "lag_168h"],
          freshness_warnings: [],
        },
        official_aqi: {
          station_id: "32",
          station_name: "西屯",
          official_aqi: 61,
          aqi_level: "moderate",
          aqi_category: "普通",
          observed_pm25_ug_m3: 24.0,
          published_at_utc: "2026-12-26T05:00:00+00:00",
          retrieved_at_utc: "2026-12-26T05:30:00+00:00",
          is_cached: false,
          freshness_status: "current",
          source_id: "AQX_P_432",
        },
        official_guidance: {
          status: "ok",
          rule_version: "moenv-aqi-rules-2025.1",
          effective_date: "2025-01-01",
          aqi_level: "moderate",
          aqi_category: "普通",
          population_group: "general",
          guidance_text: "正常戶外活動。",
          health_impact: "空氣品質普通。",
          source_url: "https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx",
        },
        forecasts: [
          {
            station_id: "32",
            horizon_hours: 1,
            pm25_ug_m3: 24.8,
            model_name: "xgboost",
            model_version: "w3-v1-f25afb32-ffca6a0b",
            origin_at: "2026-12-26T05:00:00+00:00",
            target_at: "2026-12-26T06:00:00+00:00",
            error_reference: { mae_ug_m3: 2.84 },
            is_official_aqi: false,
          },
          {
            station_id: "32",
            horizon_hours: 3,
            pm25_ug_m3: 25.4,
            model_name: "xgboost",
            model_version: "w3-v1-f25afb32-ffca6a0b",
            origin_at: "2026-12-26T05:00:00+00:00",
            target_at: "2026-12-26T08:00:00+00:00",
            error_reference: { mae_ug_m3: 3.85 },
            is_official_aqi: false,
          },
        ],
        considered_windows: [
          {
            horizon_hours: 1,
            predicted_pm25_ug_m3: 24.8,
            unit: "μg/m³",
            mae_ug_m3: 2.84,
            model_version: "w3-v1-f25afb32-ffca6a0b",
            is_official_aqi: false,
          },
          {
            horizon_hours: 3,
            predicted_pm25_ug_m3: 25.4,
            unit: "μg/m³",
            mae_ug_m3: 3.85,
            model_version: "w3-v1-f25afb32-ffca6a0b",
            is_official_aqi: false,
          },
        ],
        exposure_estimate: {
          status: "ok",
          station_id: "32",
          exposure_index_ug_h_m3: 24.8,
          unit: "μg·h/m³",
          coverage_ratio: 1.0,
          covered_duration_h: 1.0,
          total_duration_h: 1.0,
          is_personal_inhaled_dose: false,
          segments: [
            {
              segment_label: "+1h 未來時段（前 1h）",
              station_id: "32",
              concentration_ug_m3: 24.8,
              duration_h: 1.0,
              unit: "μg/m³",
              concentration_source: "model_pm25:w3-v1-f25afb32-ffca6a0b (+1h)",
            },
          ],
          limitations: [],
        },
        recommendation: "【官方現況 AQX_P_432】西屯測站官方 AQI 為 61。",
        clarification_prompts: [],
        sources: [],
        limitations: [],
        tool_trace: [
          { step: 1, tool_name: "forecast_pm25", status: "ok", elapsed_ms: 15.0, source_version: "w3-v1-f25afb32-ffca6a0b" },
        ],
        verification: { passed: true, checks_run: ["a", "b", "c"], violations: [] },
        generated_at: "2026-12-26T05:30:00+00:00",
        trace_id: "trace-full-8tools",
      },
    });

    const { rerender } = render(
      <AgentQueryPanel
        stationId="32"
        stationName="西屯"
        populationGroup="general"
        mode="live"
        scenario="normal"
        modelBundleReady={true}
      />,
    );

    // 自由輸入查詢應傳送 activity_type: null，讓後端 interpret_query 辨識「騎單車」而非硬編碼 jogging
    fireEvent.change(screen.getByLabelText("輸入空氣品質與戶外活動查詢問題"), {
      target: { value: "未來 1h 與 3h 騎單車 1 小時暴露估算" },
    });
    fireEvent.click(screen.getByTestId("agent-submit-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("agent-exposure-card")).toBeInTheDocument();
    });

    expect(mockedPostAgent).toHaveBeenCalledWith(
      expect.objectContaining({
        activity_type: null,
        query_text: "未來 1h 與 3h 騎單車 1 小時暴露估算",
      }),
      expect.any(AbortSignal),
    );
    expect(screen.getByTestId("agent-official-guidance-card")).toHaveTextContent("moenv-aqi-rules-2025.1");
    expect(screen.getByTestId("agent-window-comparison-card")).toHaveTextContent("誤差範圍內／證據不足，不強制排序");
    expect(screen.getByTestId("agent-exposure-card")).toHaveTextContent("24.80");
    expect(screen.getByTestId("agent-exposure-card")).toHaveTextContent("非個人真實吸入劑量");
    expect(screen.getByTestId("agent-forecast-freshness-disclosure")).toHaveTextContent("lag_48h、lag_168h");
    expect(screen.queryByTestId("agent-live-ml-honesty-note")).not.toBeInTheDocument();

    // 2) Live 模式 modelBundleReady=true 且僅查官方現況（requested_horizons=[]）-> 絕不誤報「真實 ML 尚未啟用」
    mockedPostAgent.mockResolvedValueOnce({
      httpStatus: 200,
      offline: false,
      dataModeHeader: "live",
      errorMessage: null,
      data: {
        status: "ok",
        planner_mode: "rule_only",
        interpreted_request: { station_id: "32", population_group: "general", requested_horizons: [] },
        official_aqi: {
          station_id: "32",
          station_name: "西屯",
          official_aqi: 61,
          aqi_category: "普通",
          published_at_utc: "2026-12-26T05:00:00+00:00",
          is_cached: false,
          freshness_status: "current",
          source_id: "AQX_P_432",
        },
        official_guidance: {
          status: "ok",
          rule_version: "moenv-aqi-rules-2025.1",
          effective_date: "2025-01-01",
          population_group: "general",
          guidance_text: "正常戶外活動。",
          source_url: "https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx",
        },
        forecasts: [],
        considered_windows: [],
        exposure_estimate: null,
        recommendation: "目前官方 AQI 正常。",
        clarification_prompts: [],
        sources: [],
        limitations: [],
        tool_trace: [{ step: 1, tool_name: "get_official_aqi", status: "ok", elapsed_ms: 8.0 }],
        verification: { passed: true, checks_run: ["a"], violations: [] },
        generated_at: "2026-12-26T05:31:00+00:00",
        trace_id: "trace-aqi-only",
      },
    });
    fireEvent.click(screen.getByTestId("task-card-air"));
    await waitFor(() => {
      expect(screen.getByText(/trace-aqi-only/)).toBeInTheDocument();
    });
    expect(screen.queryByTestId("agent-live-ml-honesty-note")).not.toBeInTheDocument();

    // 3) Live 模式 modelBundleReady=true 但因資料過期未產出預測 -> 區分為模型已載入之資料／推論降級，絕不說未部署
    mockedPostAgent.mockResolvedValueOnce({
      httpStatus: 200,
      offline: false,
      dataModeHeader: "live",
      errorMessage: null,
      data: {
        status: "partial",
        planner_mode: "rule_only",
        interpreted_request: { station_id: "32", population_group: "general", requested_horizons: [1, 3] },
        official_aqi: {
          station_id: "32",
          station_name: "西屯",
          official_aqi: 61,
          aqi_category: "普通",
          published_at_utc: "2026-12-26T05:00:00+00:00",
          is_cached: false,
          freshness_status: "current",
          source_id: "AQX_P_432",
        },
        official_guidance: null,
        forecasts: [],
        considered_windows: [],
        exposure_estimate: null,
        recommendation: "官方現況正常，但資料過期無法預測。",
        clarification_prompts: [],
        sources: [],
        limitations: [],
        tool_trace: [{ step: 1, tool_name: "forecast_pm25", status: "unavailable", error_code: "stale_observations", elapsed_ms: 9.0 }],
        verification: { passed: true, checks_run: ["a"], violations: [] },
        generated_at: "2026-12-26T05:32:00+00:00",
        trace_id: "trace-stale-fc",
      },
    });
    fireEvent.click(screen.getByTestId("task-card-window"));
    await waitFor(() => {
      expect(screen.getByTestId("agent-live-ml-honesty-note")).toBeInTheDocument();
    });
    expect(screen.getByTestId("agent-live-ml-honesty-note")).toHaveTextContent("模型已載入，但本次查詢無法產出可靠未來預測（stale_observations）");
    expect(screen.getByTestId("agent-live-ml-honesty-note")).not.toHaveTextContent("尚未啟用");

    // 4) 跨模式 Header 污染防護：Live 模式收到 X-AirGuard-Data-Mode=synthetic_demo 必拒絕顯示且清除先前合法回覆
    mockedPostAgent.mockResolvedValueOnce({
      httpStatus: 200,
      offline: false,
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
        recommendation: "FAKE SYNTHETIC",
        clarification_prompts: [],
        sources: [],
        limitations: [],
        tool_trace: [],
        verification: { passed: true, checks_run: [], violations: [] },
        generated_at: "2026-12-26T05:33:00+00:00",
        trace_id: "trace-cross-mode",
      },
    });
    fireEvent.click(screen.getByTestId("agent-submit-btn"));
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("跨模式污染");
    });
    expect(screen.queryByTestId("agent-response-card")).not.toBeInTheDocument();
    expect(screen.queryByText(/官方現況正常，但資料過期無法預測/)).not.toBeInTheDocument();

    // 5) needs_input 族群未指定時提供一鍵補充條件按鈕
    const onPopChange = vi.fn();
    rerender(
      <AgentQueryPanel
        stationId="32"
        stationName="西屯"
        populationGroup="unspecified"
        mode="synthetic_demo"
        scenario="normal"
        onPopulationChange={onPopChange}
      />,
    );
    mockedPostAgent.mockResolvedValueOnce({
      httpStatus: 200,
      offline: false,
      dataModeHeader: "synthetic_demo",
      errorMessage: null,
      data: {
        status: "needs_input",
        planner_mode: "rule_only",
        interpreted_request: { station_id: "32", population_group: "unspecified" },
        official_aqi: null,
        official_guidance: null,
        forecasts: [],
        considered_windows: [],
        exposure_estimate: null,
        recommendation: null,
        clarification_prompts: ["請確認活動對象為一般民眾或敏感族群。"],
        sources: [],
        limitations: [],
        tool_trace: [],
        verification: { passed: true, checks_run: [], violations: [] },
        generated_at: "2026-12-26T05:34:00+00:00",
        trace_id: "trace-needs-input",
      },
    });
    fireEvent.click(screen.getByTestId("agent-submit-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("agent-clarify-sensitive")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("agent-clarify-sensitive"));
    expect(onPopChange).toHaveBeenCalledWith("sensitive");
  });

  it("PR #68 R1 P1: fails closed on missing, empty, unknown, or mismatched X-AirGuard-Data-Mode headers and clears previous valid response", async () => {
    const mockedPostAgent = vi.mocked(postAgentQuery);
    mockedPostAgent.mockClear();

    const makeMockPayload = (recommendation: string, stationId = "32", traceId = "trace-valid"): AgentQueryResponse => ({
      status: "ok",
      planner_mode: "rule_only",
      interpreted_request: { station_id: stationId, population_group: "general", requested_horizons: [] },
      official_aqi: {
        station_id: stationId,
        station_name: stationId === "32" ? "西屯" : "大里",
        official_aqi: 52,
        aqi_category: "普通",
        published_at_utc: "2026-12-26T08:00:00+00:00",
        is_cached: false,
        freshness_status: "current",
        source_id: "AQX_P_432",
      },
      official_guidance: null,
      forecasts: [],
      considered_windows: [],
      exposure_estimate: null,
      recommendation,
      clarification_prompts: [],
      sources: [],
      limitations: [],
      tool_trace: [{ step: 1, tool_name: "get_official_aqi", status: "ok", elapsed_ms: 5.0 }],
      verification: { passed: true, checks_run: ["a"], violations: [] },
      generated_at: "2026-12-26T08:05:00+00:00",
      trace_id: traceId,
    });

    const { rerender } = render(
      <AgentQueryPanel
        stationId="32"
        stationName="西屯"
        populationGroup="general"
        mode="live"
        scenario="normal"
        modelBundleReady={false}
      />,
    );

    const invalidCases: Array<{
      label: string;
      header: string | null | undefined;
      expectedAlertText: string;
    }> = [
      { label: "undefined header", header: undefined, expectedAlertText: "缺少合法的 X-AirGuard-Data-Mode" },
      { label: "null header", header: null, expectedAlertText: "缺少合法的 X-AirGuard-Data-Mode" },
      { label: "empty header", header: "", expectedAlertText: "缺少合法的 X-AirGuard-Data-Mode" },
      { label: "whitespace header", header: "   ", expectedAlertText: "缺少合法的 X-AirGuard-Data-Mode" },
      { label: "unknown header", header: "staging", expectedAlertText: "不受信任" },
      { label: "mismatched mode header", header: "synthetic_demo", expectedAlertText: "不符或不受信任" },
    ];

    for (const tc of invalidCases) {
      // 先取得一筆合法 Live 回覆並展開 Tool Trace，確認畫面確實顯示舊資料
      mockedPostAgent.mockResolvedValueOnce({
        httpStatus: 200,
        offline: false,
        dataModeHeader: "live",
        errorMessage: null,
        data: makeMockPayload(`先前合法回覆-${tc.label}`, "32", `trace-ok-${tc.label}`),
      });
      fireEvent.click(screen.getByTestId("agent-submit-btn"));
      await waitFor(() => {
        expect(screen.getByTestId("agent-recommendation-summary")).toHaveTextContent(`先前合法回覆-${tc.label}`);
      });

      // 緊接著收到不合法／缺失 Header -> 必須 fail-closed 拒絕，且完全清除先前的回答卡
      mockedPostAgent.mockResolvedValueOnce({
        httpStatus: 200,
        offline: false,
        dataModeHeader: tc.header,
        errorMessage: null,
        data: makeMockPayload(`不應顯示-${tc.label}`, "32", `trace-bad-${tc.label}`),
      });
      fireEvent.click(screen.getByTestId("agent-submit-btn"));
      await waitFor(() => {
        expect(screen.getByRole("alert")).toHaveTextContent(tc.expectedAlertText);
      });
      expect(screen.queryByTestId("agent-response-card")).not.toBeInTheDocument();
      expect(screen.queryByText(new RegExp(`先前合法回覆-${tc.label}`))).not.toBeInTheDocument();
      expect(screen.queryByText(new RegExp(`不應顯示-${tc.label}`))).not.toBeInTheDocument();
    }

    // 驗證跨測站回覆同樣拒絕並清除先前的合法回答
    mockedPostAgent.mockResolvedValueOnce({
      httpStatus: 200,
      offline: false,
      dataModeHeader: "live",
      errorMessage: null,
      data: makeMockPayload("西屯合法回答-待清除", "32", "trace-st32-ok"),
    });
    fireEvent.click(screen.getByTestId("agent-submit-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("agent-recommendation-summary")).toHaveTextContent("西屯合法回答-待清除");
    });

    mockedPostAgent.mockResolvedValueOnce({
      httpStatus: 200,
      offline: false,
      dataModeHeader: "live",
      errorMessage: null,
      data: makeMockPayload("錯誤大里站回答", "30", "trace-st30-bad"),
    });
    fireEvent.click(screen.getByTestId("agent-submit-btn"));
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("測站與目前選取測站不一致");
    });
    expect(screen.queryByTestId("agent-response-card")).not.toBeInTheDocument();
    expect(screen.queryByText(/西屯合法回答-待清除/)).not.toBeInTheDocument();
    expect(screen.queryByText(/錯誤大里站回答/)).not.toBeInTheDocument();

    // 切換至 synthetic_demo 模式：僅接受 X-AirGuard-Data-Mode=synthetic_demo，拒絕 live
    rerender(
      <AgentQueryPanel
        stationId="32"
        stationName="西屯"
        populationGroup="general"
        mode="synthetic_demo"
        scenario="normal"
        modelBundleReady={true}
      />,
    );
    mockedPostAgent.mockResolvedValueOnce({
      httpStatus: 200,
      offline: false,
      dataModeHeader: "synthetic_demo",
      errorMessage: null,
      data: makeMockPayload("合法合成示範回覆", "32", "trace-synth-ok"),
    });
    fireEvent.click(screen.getByTestId("agent-submit-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("agent-recommendation-summary")).toHaveTextContent("合法合成示範回覆");
    });

    mockedPostAgent.mockResolvedValueOnce({
      httpStatus: 200,
      offline: false,
      dataModeHeader: "live",
      errorMessage: null,
      data: makeMockPayload("跨模式 Live 滲入合成模式", "32", "trace-live-into-synth"),
    });
    fireEvent.click(screen.getByTestId("agent-submit-btn"));
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("跨模式污染");
    });
    expect(screen.queryByTestId("agent-response-card")).not.toBeInTheDocument();
    expect(screen.queryByText(/合法合成示範回覆/)).not.toBeInTheDocument();
  });

  it("PR #68 R1 P1: truthfully distinguishes tri-state modelBundleReady (true, false, null, undefined) in Live Mode", async () => {
    const mockedPostAgent = vi.mocked(postAgentQuery);
    mockedPostAgent.mockClear();

    const makeFutureDegradedLiveResponse = (errorCode: string, traceId: string) => ({
      httpStatus: 200,
      offline: false,
      dataModeHeader: "live" as const,
      errorMessage: null,
      data: {
        status: "partial" as const,
        planner_mode: "rule_only" as const,
        interpreted_request: { station_id: "32", population_group: "general", requested_horizons: [1, 3] },
        official_aqi: {
          station_id: "32",
          station_name: "西屯",
          official_aqi: 55,
          aqi_category: "普通",
          published_at_utc: "2026-12-26T08:00:00+00:00",
          is_cached: false,
          freshness_status: "current",
          source_id: "AQX_P_432" as const,
        },
        official_guidance: null,
        forecasts: [],
        considered_windows: [],
        exposure_estimate: null,
        recommendation: "僅有官方即時觀測。",
        clarification_prompts: [],
        sources: [],
        limitations: [],
        tool_trace: [
          { step: 1, tool_name: "forecast_pm25", status: "unavailable", error_code: errorCode, elapsed_ms: 4.0 },
        ],
        verification: { passed: true, checks_run: ["a"], violations: [] },
        generated_at: "2026-12-26T08:05:00+00:00",
        trace_id: traceId,
      },
    });

    // 1) modelBundleReady = undefined -> 空狀態與回覆皆不可宣稱已部署或尚未部署
    const { rerender } = render(
      <AgentQueryPanel
        stationId="32"
        stationName="西屯"
        populationGroup="general"
        mode="live"
        scenario="normal"
        modelBundleReady={undefined}
      />,
    );
    expect(screen.getByTestId("agent-empty-state")).not.toHaveTextContent("尚未部署");

    mockedPostAgent.mockResolvedValueOnce(makeFutureDegradedLiveResponse("forecast_unavailable", "trace-tristate-undef"));
    fireEvent.click(screen.getByTestId("task-card-window"));
    await waitFor(() => {
      expect(screen.getByTestId("agent-live-ml-honesty-note")).toBeInTheDocument();
    });
    const undefNote = screen.getByTestId("agent-live-ml-honesty-note");
    expect(undefNote).toHaveTextContent("目前無法確認 W3 模型就緒狀態");
    expect(undefNote).toHaveTextContent("forecast_unavailable");
    expect(undefNote).not.toHaveTextContent("尚未啟用");
    expect(undefNote).not.toHaveTextContent("尚未部署");
    expect(undefNote).not.toHaveTextContent("模型已載入");

    // 2) modelBundleReady = null -> 同樣維持中立未知狀態，不宣稱已部署或尚未部署
    rerender(
      <AgentQueryPanel
        stationId="32"
        stationName="西屯"
        populationGroup="general"
        mode="live"
        scenario="normal"
        modelBundleReady={null}
      />,
    );
    const nullNote = screen.getByTestId("agent-live-ml-honesty-note");
    expect(nullNote).toHaveTextContent("目前無法確認 W3 模型就緒狀態");
    expect(nullNote).not.toHaveTextContent("尚未啟用");
    expect(nullNote).not.toHaveTextContent("尚未部署");
    expect(nullNote).not.toHaveTextContent("模型已載入");

    // 3) modelBundleReady = true -> 明確區分為模型已載入之資料／推論降級
    rerender(
      <AgentQueryPanel
        stationId="32"
        stationName="西屯"
        populationGroup="general"
        mode="live"
        scenario="normal"
        modelBundleReady={true}
      />,
    );
    const trueNote = screen.getByTestId("agent-live-ml-honesty-note");
    expect(trueNote).toHaveTextContent("模型已載入，但本次查詢無法產出可靠未來預測（forecast_unavailable）");
    expect(trueNote).not.toHaveTextContent("尚未啟用");
    expect(trueNote).not.toHaveTextContent("無法確認");

    // 4) modelBundleReady = false -> 明確告知真實 W3 模型尚未啟用
    rerender(
      <AgentQueryPanel
        stationId="32"
        stationName="西屯"
        populationGroup="general"
        mode="live"
        scenario="normal"
        modelBundleReady={false}
      />,
    );
    const falseNote = screen.getByTestId("agent-live-ml-honesty-note");
    expect(falseNote).toHaveTextContent("真實 W3 1／3／6h 模型或即時逐時持久化尚未啟用");
    expect(falseNote).not.toHaveTextContent("模型已載入");
    expect(falseNote).not.toHaveTextContent("無法確認");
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
