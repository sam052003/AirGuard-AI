import type {
  ActivityEstimateResponse,
  AgentQueryResponse,
  AqiResponse,
  DataMode,
  DemoScenario,
  ForecastResponse,
  HealthResponse,
  HistoryResponse,
  PopulationGroup,
  StationsResponse,
} from "@/types/api";

const API_PREFIX = (process.env.NEXT_PUBLIC_API_BASE_URL || "").replace(/\/+$/, "");

export interface ApiResult<T> {
  httpStatus: number;
  offline: boolean;
  aborted?: boolean;
  dataModeHeader?: string | null;
  canaryHeader?: string | null;
  data: T | null;
  errorMessage: string | null;
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<ApiResult<T>> {
  try {
    const resp = await fetch(`${API_PREFIX}${path}`, {
      cache: "no-store",
      ...init,
      headers: {
        Accept: "application/json",
        ...(init?.body ? { "Content-Type": "application/json" } : {}),
        ...(init?.headers || {}),
      },
    });
    const text = await resp.text();
    let parsed: T | null = null;
    if (text) {
      try {
        parsed = JSON.parse(text) as T;
      } catch {
        parsed = null;
      }
    }
    return {
      httpStatus: resp.status,
      offline: false,
      aborted: false,
      dataModeHeader: resp.headers.get("x-airguard-data-mode"),
      canaryHeader: resp.headers.get("x-airguard-canary"),
      data: parsed,
      errorMessage: resp.ok ? null : `HTTP ${resp.status}`,
    };
  } catch (err) {
    if (
      (err instanceof DOMException && err.name === "AbortError") ||
      (err instanceof Error && err.name === "AbortError") ||
      init?.signal?.aborted
    ) {
      return {
        httpStatus: 0,
        offline: false,
        aborted: true,
        data: null,
        errorMessage: null,
      };
    }
    return {
      httpStatus: 0,
      offline: true,
      aborted: false,
      data: null,
      errorMessage: "無法連線至 FastAPI 後端服務（離線或服務未啟動）。",
    };
  }
}

function buildQuery(params: Record<string, string | number | undefined | null>): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && String(v).trim() !== "") {
      qs.set(k, String(v));
    }
  }
  const s = qs.toString();
  return s ? `?${s}` : "";
}

export function fetchHealth(mode: DataMode, signal?: AbortSignal): Promise<ApiResult<HealthResponse>> {
  return requestJson<HealthResponse>(`/api/v1/health${buildQuery({ mode })}`, { signal });
}

export function fetchStations(
  mode: DataMode,
  scenario: DemoScenario,
  county = "臺中市",
  signal?: AbortSignal,
): Promise<ApiResult<StationsResponse>> {
  return requestJson<StationsResponse>(
    `/api/v1/stations${buildQuery({
      county,
      limit: 100,
      mode,
      scenario: mode === "synthetic_demo" ? scenario : undefined,
    })}`,
    { signal },
  );
}

export function fetchAqi(
  stationId: string,
  populationGroup: PopulationGroup,
  mode: DataMode,
  scenario: DemoScenario,
  signal?: AbortSignal,
): Promise<ApiResult<AqiResponse>> {
  return requestJson<AqiResponse>(
    `/api/v1/aqi${buildQuery({
      station_id: stationId,
      population_group: populationGroup,
      mode,
      scenario: mode === "synthetic_demo" ? scenario : undefined,
    })}`,
    { signal },
  );
}

export function fetchHistory(
  stationId: string,
  hours: number,
  mode: DataMode,
  scenario: DemoScenario,
  signal?: AbortSignal,
): Promise<ApiResult<HistoryResponse>> {
  return requestJson<HistoryResponse>(
    `/api/v1/history${buildQuery({
      station_id: stationId,
      hours,
      mode,
      scenario: mode === "synthetic_demo" ? scenario : undefined,
    })}`,
    { signal },
  );
}

export function postForecast(
  payload: {
    station_id: string;
    horizons: number[];
    mode: DataMode;
    scenario?: DemoScenario;
  },
  signal?: AbortSignal,
): Promise<ApiResult<ForecastResponse>> {
  const body = {
    station_id: payload.station_id,
    horizons: payload.horizons,
    mode: payload.mode,
    ...(payload.mode === "synthetic_demo" && payload.scenario ? { scenario: payload.scenario } : {}),
  };
  return requestJson<ForecastResponse>("/api/v1/forecast", {
    method: "POST",
    body: JSON.stringify(body),
    signal,
  });
}

export function postActivityEstimate(
  payload: {
    station_id: string;
    activity_type: string;
    population_group: PopulationGroup;
    candidate_horizons: number[];
    duration_hours: number;
    mode: DataMode;
    scenario?: DemoScenario;
  },
  signal?: AbortSignal,
): Promise<ApiResult<ActivityEstimateResponse>> {
  const body = {
    station_id: payload.station_id,
    activity_type: payload.activity_type,
    population_group: payload.population_group,
    candidate_horizons: payload.candidate_horizons,
    duration_hours: payload.duration_hours,
    mode: payload.mode,
    ...(payload.mode === "synthetic_demo" && payload.scenario ? { scenario: payload.scenario } : {}),
  };
  return requestJson<ActivityEstimateResponse>("/api/v1/activity/estimate", {
    method: "POST",
    body: JSON.stringify(body),
    signal,
  });
}

export function postAgentQuery(
  payload: {
    query_text: string;
    station_id: string | null;
    city: string | null;
    activity_type: string | null;
    population_group: PopulationGroup;
    mode: DataMode;
    scenario?: DemoScenario;
  },
  signal?: AbortSignal,
): Promise<ApiResult<AgentQueryResponse>> {
  const body = {
    query_text: payload.query_text,
    station_id: payload.station_id,
    city: payload.city,
    activity_type: payload.activity_type,
    population_group: payload.population_group,
    timezone: "Asia/Taipei" as const,
    mode: payload.mode,
    ...(payload.mode === "synthetic_demo" && payload.scenario ? { scenario: payload.scenario } : {}),
  };
  return requestJson<AgentQueryResponse>("/api/v1/agent/query", {
    method: "POST",
    body: JSON.stringify(body),
    signal,
  });
}
