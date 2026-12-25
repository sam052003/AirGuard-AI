export type DataMode = "live" | "synthetic_demo";

export type DemoScenario =
  | "normal"
  | "close_windows"
  | "stale_aqi"
  | "cached_aqi"
  | "api_unavailable"
  | "missing_model"
  | "missing_data"
  | "missing_coords";

export type AppStatus = "ok" | "partial" | "needs_input" | "unavailable" | "out_of_horizon";
export type PopulationGroup = "general" | "sensitive" | "unspecified";

export interface SourceCitation {
  source_id: string;
  source_url: string;
  retrieved_at_utc: string;
  published_at_utc?: string | null;
  rule_version?: string | null;
  effective_date?: string | null;
  note?: string | null;
}

export interface HealthResponse {
  status: "ok" | "degraded" | "unavailable";
  reason?: string | null;
  api_version: string;
  data_mode: DataMode;
  is_synthetic: boolean;
  readiness: {
    moenv_ready: boolean;
    model_bundle_ready: boolean;
    model_bundle_present?: boolean;
    manifest_pinned?: boolean;
    model_trust_status?: string;
    model_rejection_reason?: string | null;
    hourly_store_configured?: boolean;
    hourly_store_backend?: string;
    hourly_store_status?: string;
    linux_abi_verified?: boolean;
    hourly_history_fresh_verified?: boolean;
    ml_runtime_ready?: boolean;
    ml_live_verified?: boolean;
    ml_live_verification_reason?: string | null;
    llm_ready: boolean;
    planner_mode: "rule_only" | "llm_tool_calling";
    rule_version: string;
    supported_horizons: number[];
    notes: string[];
  };
  limitations?: string[];
  checked_at_utc: string;
  trace_id: string;
}

export interface MapCoordinates {
  lat: number;
  lng: number;
  datum: string;
  accuracy_note: string;
}

export interface StationItem {
  station_id: string;
  station_name: string;
  county: string;
  township?: string | null;
  site_type?: string | null;
  longitude_twd97: number | null;
  latitude_twd97: number | null;
  coordinate_system: string;
  coordinate_status: string;
  map_coordinates: MapCoordinates | null;
}

export interface StationsResponse {
  status: AppStatus;
  reason?: string | null;
  data_mode: DataMode;
  is_synthetic: boolean;
  as_of_utc?: string;
  stations: StationItem[];
  sources: SourceCitation[];
  limitations: string[];
  trace_id: string;
}

export interface OfficialAqiData {
  station_id: string;
  station_name?: string | null;
  county?: string | null;
  official_aqi: number | null;
  aqi_level?: string | null;
  aqi_category?: string | null;
  color_zh?: string | null;
  observed_pm25_ug_m3?: number | null;
  pm25_moving_avg_ug_m3?: number | null;
  published_at_utc: string | null;
  retrieved_at_utc?: string | null;
  freshness_status?: string | null;
  is_cached?: boolean;
  source_id: "AQX_P_432";
  source_url?: string | null;
}

export interface OfficialGuidanceData {
  status: string;
  reason?: string | null;
  rule_version: string;
  effective_date: string;
  aqi_level?: string | null;
  aqi_category?: string | null;
  population_group: PopulationGroup | string;
  guidance_text?: string | null;
  health_impact?: string | null;
  source_url: string;
  is_medical_diagnosis?: boolean;
}

export interface AqiResponse {
  status: AppStatus;
  data_mode: DataMode;
  is_synthetic: boolean;
  as_of_utc?: string;
  official_aqi: OfficialAqiData | null;
  official_guidance: OfficialGuidanceData | null;
  sources: SourceCitation[];
  limitations: string[];
  trace_id: string;
}

export interface HistoryObservation {
  station_id: string;
  observed_at_utc: string;
  value_ug_m3: number | null;
  unit: string;
  quality_flag: "ok" | "missing" | "invalid" | string;
}

export interface HistoryResponse {
  status: AppStatus;
  data_mode: DataMode;
  is_synthetic: boolean;
  station_id: string;
  as_of_utc?: string;
  averaging_window: string;
  unit: string;
  observations: HistoryObservation[];
  quality: {
    slots: number;
    ok: number;
    missing: number;
    invalid: number;
    valid_ratio: number | null;
  };
  sources: SourceCitation[];
  limitations: string[];
  trace_id: string;
}

export interface ForecastItem {
  station_id: string;
  station_name?: string | null;
  horizon_hours: 1 | 3 | 6;
  pm25_ug_m3: number;
  unit?: string;
  model_name: string;
  model_version: string;
  dataset_version?: string | null;
  feature_schema_version?: string | null;
  origin_at: string;
  target_at: string;
  error_reference?: {
    mae_ug_m3?: number | null;
    rmse_ug_m3?: number | null;
  } | null;
  observation_age_hours?: number | null;
  freshness_warning?: string | null;
  is_official_aqi?: boolean;
}

export interface ForecastResponse {
  status: AppStatus;
  reason?: string | null;
  data_mode: DataMode;
  is_synthetic: boolean;
  station_id: string;
  server_time_utc?: string;
  origin_at_utc: string;
  latest_valid_observed_at_utc?: string | null;
  observation_age_hours?: number | null;
  slot_alignment_lag_minutes?: number | null;
  forecasts: ForecastItem[];
  sources: SourceCitation[];
  limitations: string[];
  trace_id: string;
}

export interface ConsideredWindow {
  horizon_hours: number;
  target_at?: string | null;
  predicted_pm25_ug_m3: number;
  unit: string;
  mae_ug_m3?: number | null;
  model_version?: string | null;
  is_official_aqi?: boolean;
}

export interface ExposureSegment {
  segment_label?: string;
  station_id: string;
  concentration_ug_m3: number | null;
  duration_h: number;
  unit: string;
  concentration_source: string;
}

export interface ExposureEstimate {
  status: AppStatus | string;
  reason?: string | null;
  station_id: string;
  exposure_index_ug_h_m3: number | null;
  unit: string;
  coverage_ratio: number;
  verified_future_coverage_ratio?: number;
  covered_duration_h: number;
  missing_duration_h?: number;
  total_duration_h: number;
  concentration_sources?: string[];
  is_personal_inhaled_dose: boolean;
  evaluated_horizon_hours?: number;
  segments?: ExposureSegment[];
  limitations: string[];
}

export interface ActivityEstimateResponse {
  status: AppStatus;
  reason?: string | null;
  data_mode: DataMode;
  is_synthetic: boolean;
  station_id: string;
  activity_type?: string | null;
  population_group?: PopulationGroup;
  as_of_utc: string;
  window_comparison: {
    status: string;
    reason?: string | null;
    ranking_reliable: boolean;
    preferred_horizon_hours?: number | null;
    windows: ConsideredWindow[];
    difference_ug_m3?: number | null;
    uncertainty_threshold_mae_ug_m3?: number | null;
    limitations: string[];
  } | null;
  exposure_estimate: ExposureEstimate | null;
  official_guidance: OfficialGuidanceData | null;
  sources: SourceCitation[];
  limitations: string[];
  trace_id: string;
}

export interface ToolTraceItem {
  step: number;
  trace_id?: string | null;
  tool_name: string;
  status: string;
  error_code?: string | null;
  elapsed_ms: number;
  arguments_summary?: Record<string, unknown>;
  source_version?: string | null;
}

export interface AgentQueryResponse {
  status: AppStatus;
  planner_mode: "rule_only" | "mock_llm" | "llm_tool_calling";
  interpreted_request: Record<string, unknown>;
  official_aqi: OfficialAqiData | null;
  official_guidance: OfficialGuidanceData | null;
  forecasts: ForecastItem[];
  considered_windows: ConsideredWindow[];
  exposure_estimate: ExposureEstimate | null;
  recommendation: string | null;
  clarification_prompts: string[];
  sources: SourceCitation[];
  limitations: string[];
  tool_trace: ToolTraceItem[];
  verification: {
    passed: boolean;
    checks_run: string[];
    violations: Array<{ code: string; message: string; severity: string }>;
    downgraded_from?: string | null;
  };
  generated_at: string;
  trace_id: string;
}
