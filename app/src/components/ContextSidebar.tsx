"use client";

import React from "react";
import {
  AlertTriangle,
  ArrowRight,
  Cpu,
  MapPin,
  ShieldAlert,
} from "lucide-react";
import type {
  AqiResponse,
  DataMode,
  ForecastResponse,
  PopulationGroup,
  StationItem,
} from "@/types/api";
import { formatTaipeiDateTime, getAqiVisualStyle, getFreshnessBadge } from "@/lib/format";
import { getForecastUnavailableHeading } from "./ForecastCards";
import type { WorkspaceTab } from "./NavigationTabs";

interface ContextSidebarProps {
  stations: StationItem[];
  selectedStationId: string;
  stationsLoading: boolean;
  stationsError: string | null;
  aqiResponse: AqiResponse | null;
  forecastResponse: ForecastResponse | null;
  populationGroup: PopulationGroup;
  detailLoading: boolean;
  mode: DataMode;
  moenvReady?: boolean;
  modelBundleReady?: boolean;
  liveMonitoringOk?: boolean;
  onSelectStation: (stationId: string) => void;
  onNavigateTab: (tab: WorkspaceTab) => void;
}

export function ContextSidebar({
  stations,
  selectedStationId,
  stationsLoading,
  stationsError,
  aqiResponse,
  forecastResponse,
  populationGroup,
  detailLoading,
  mode,
  moenvReady,
  modelBundleReady,
  liveMonitoringOk,
  onSelectStation,
  onNavigateTab,
}: ContextSidebarProps) {
  const aqi = aqiResponse?.official_aqi ?? null;
  const guidance = aqiResponse?.official_guidance ?? null;
  const aqiUnavailable = !aqiResponse || aqiResponse.status === "unavailable";
  const visual = getAqiVisualStyle(aqi?.aqi_level);
  const freshness = getFreshnessBadge(aqi?.freshness_status, aqi?.is_cached);

  const forecasts = forecastResponse?.forecasts ?? [];
  const forecastUnavailable = !forecastResponse || forecastResponse.status === "unavailable" || forecasts.length === 0;
  const forecastUnavailableHeading = getForecastUnavailableHeading({
    isLive: mode === "live" || forecastResponse?.data_mode === "live",
    moenvReady,
    modelBundleReady,
    liveMonitoringOk,
    reason: forecastResponse?.reason || "",
  });

  const selectedStation = stations.find((s) => s.station_id === selectedStationId);

  return (
    <aside aria-label="當前測站情境資訊" data-testid="context-sidebar" className="space-y-3.5">
      {/* 1. 臺中六站快選卡片 */}
      <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <MapPin className="h-4 w-4 text-sky-600" aria-hidden="true" />
            <h2 className="text-sm font-semibold text-slate-900">
              測站情境 · {selectedStation?.station_name || `測站 ${selectedStationId}`}
            </h2>
          </div>
          <button
            type="button"
            data-testid="sidebar-open-map-btn"
            onClick={() => onNavigateTab("map")}
            className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-sky-700 transition hover:bg-sky-50"
          >
            <span>在地圖查看</span>
            <ArrowRight className="h-3 w-3" aria-hidden="true" />
          </button>
        </div>

        {stationsError ? (
          <div
            role="alert"
            className="mt-2.5 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
          >
            {stationsError}
          </div>
        ) : stationsLoading ? (
          <div className="mt-2.5 flex flex-wrap gap-1.5">
            {[1, 2, 3, 4, 5, 6].map((i) => (
              <div key={i} className="h-7 w-16 animate-pulse rounded-lg bg-slate-100" />
            ))}
          </div>
        ) : (
          <div className="mt-2.5 flex flex-wrap gap-1.5" role="group" aria-label="快速切換臺中測站">
            {stations.map((st) => {
              const active = st.station_id === selectedStationId;
              return (
                <button
                  key={st.station_id}
                  type="button"
                  data-testid={`quick-station-btn-${st.station_id}`}
                  aria-pressed={active}
                  onClick={() => onSelectStation(st.station_id)}
                  className={`rounded-lg border px-2.5 py-1 text-xs font-medium transition ${
                    active
                      ? "border-sky-500 bg-sky-50 text-sky-900 ring-1 ring-sky-200"
                      : "border-slate-200 bg-slate-50/70 text-slate-700 hover:border-slate-300 hover:bg-white"
                  }`}
                >
                  {st.station_name}
                </button>
              );
            })}
          </div>
        )}
      </section>

      {/* 2. 官方即時 AQI 精簡摘要 */}
      <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm" data-testid="sidebar-aqi-card">
        <div className="flex items-center justify-between gap-2">
          <span className="text-[11px] font-semibold text-slate-600">
            官方即時 AQI · AQX_P_432（不等於模型預測）
          </span>
          {!detailLoading && aqi && (
            <span
              data-testid="sidebar-aqi-freshness"
              className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${freshness.className}`}
            >
              {freshness.label}
            </span>
          )}
        </div>

        {detailLoading ? (
          <div className="mt-3 space-y-2">
            <div className="h-14 animate-pulse rounded-xl bg-slate-100" />
            <div className="h-9 animate-pulse rounded-xl bg-slate-100" />
          </div>
        ) : aqiUnavailable && !aqi ? (
          <div
            role="alert"
            data-testid="sidebar-aqi-unavailable"
            className="mt-2.5 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900"
          >
            <div className="flex items-center gap-1.5 font-semibold">
              <ShieldAlert className="h-3.5 w-3.5 text-rose-600" aria-hidden="true" />
              <span>官方 AQI 目前無法取得（Unavailable）</span>
            </div>
            <p className="mt-1 text-[11px] text-rose-800">
              {aqiResponse?.limitations?.[0] || "無法取得環境部 AQX_P_432 官方資料，絕不以假數值替代。"}
            </p>
          </div>
        ) : (
          <div className="mt-2.5 space-y-2.5">
            <div className={`flex items-center justify-between rounded-xl border border-l-4 border-slate-200 p-3 ${visual.ringClass}`}>
              <div>
                <p className="text-[11px] text-slate-500">官方已發布 AQI</p>
                <div className="mt-0.5 flex items-baseline gap-2">
                  <span
                    data-testid="sidebar-aqi-value"
                    className="tabular-nums text-2xl font-bold text-slate-900"
                  >
                    {aqi?.official_aqi ?? "—"}
                  </span>
                  <span className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold ${visual.badgeClass}`}>
                    {aqi?.aqi_category || visual.label}
                  </span>
                </div>
              </div>
              <div className="text-right">
                <p className="text-[11px] text-slate-500">當小時 PM2.5</p>
                <p className="mt-0.5 tabular-nums text-base font-bold text-slate-900">
                  {aqi?.observed_pm25_ug_m3 !== null && aqi?.observed_pm25_ug_m3 !== undefined
                    ? `${aqi.observed_pm25_ug_m3.toFixed(1)} μg/m³`
                    : "缺值"}
                </p>
              </div>
            </div>

            {aqiResponse?.status === "unavailable" || aqi?.freshness_status === "stale" || aqi?.is_cached ? (
              <div
                role="alert"
                data-testid="sidebar-aqi-stale"
                className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-[11px] text-rose-900"
              >
                官方 AQI 已過期或為歷史快取，已停止輸出即時活動指引。
              </div>
            ) : populationGroup === "unspecified" ? (
              <p className="rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-950">
                目前為「未指定族群」，系統不擅自推定健康條件；請選擇一般或敏感族群檢視官方指引。
              </p>
            ) : guidance?.guidance_text ? (
              <p className="line-clamp-2 rounded-xl border border-slate-100 bg-slate-50 px-3 py-2 text-xs leading-relaxed text-slate-700">
                <span className="font-semibold text-slate-900">官方指引：</span>
                {guidance.guidance_text}
              </p>
            ) : null}

            <p className="tabular-nums text-[11px] text-slate-500">
              發布：{formatTaipeiDateTime(aqi?.published_at_utc)}
            </p>
          </div>
        )}
      </section>

      {/* 3. W3 1/3/6h 預測狀態摘要 */}
      <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm" data-testid="sidebar-forecast-card">
        <div className="flex items-center justify-between gap-2">
          <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-sky-800">
            <Cpu className="h-3.5 w-3.5" aria-hidden="true" />
            W3 1／3／6h 離散 PM2.5 預測
          </span>
          <button
            type="button"
            data-testid="sidebar-open-evidence-btn"
            onClick={() => onNavigateTab("evidence")}
            className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-indigo-700 transition hover:bg-indigo-50"
          >
            <span>完整依據</span>
            <ArrowRight className="h-3 w-3" aria-hidden="true" />
          </button>
        </div>

        {detailLoading ? (
          <div className="mt-2.5 grid grid-cols-3 gap-2">
            {[1, 3, 6].map((h) => (
              <div key={h} className="h-14 animate-pulse rounded-xl bg-slate-100" />
            ))}
          </div>
        ) : forecastUnavailable ? (
          <div
            role="alert"
            data-testid="sidebar-forecast-unavailable"
            className="mt-2.5 rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-950"
          >
            <div className="flex items-start gap-1.5 font-semibold">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" aria-hidden="true" />
              <span>{forecastUnavailableHeading}</span>
            </div>
            <p className="mt-1 text-[11px] text-amber-900">
              {forecastResponse?.limitations?.[0] || "絕不以合成資料、當下或歷史濃度冒充未來預測。"}
            </p>
          </div>
        ) : (
          <div className="mt-2.5 space-y-2">
            <div className="grid grid-cols-3 gap-2">
              {forecasts.map((fc) => (
                <div
                  key={fc.horizon_hours}
                  data-testid={`sidebar-forecast-${fc.horizon_hours}h`}
                  className="rounded-xl border border-slate-200 bg-slate-50/80 p-2.5 text-center"
                >
                  <p className="text-[11px] font-semibold text-sky-800">+{fc.horizon_hours}h</p>
                  <p className="mt-0.5 tabular-nums text-base font-bold text-slate-900">
                    {fc.pm25_ug_m3.toFixed(1)}
                  </p>
                  <p className="text-[10px] text-slate-500">μg/m³</p>
                </div>
              ))}
            </div>
            <p className="text-[11px] text-slate-500">
              僅支援 1／3／6h 離散時點（不內插 2／4／5h）；點「完整依據」檢視 24h 圖表與活動暴露估算。
            </p>
          </div>
        )}
      </section>
    </aside>
  );
}
