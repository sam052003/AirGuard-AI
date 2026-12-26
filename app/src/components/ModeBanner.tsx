"use client";

import React from "react";
import { AlertTriangle, CheckCircle2, CloudOff, Database, ShieldCheck } from "lucide-react";
import type { DataMode, DemoScenario, HealthResponse } from "@/types/api";
import { formatTaipeiDateTime } from "@/lib/format";
import { DesktopTabList, type WorkspaceTab } from "./NavigationTabs";

export const DEMO_SCENARIO_OPTIONS: Array<{ value: DemoScenario; label: string }> = [
  { value: "normal", label: "正常示範（臺中六站完整資料）" },
  { value: "close_windows", label: "誤差內不可靠排名（差異 ≤ MAE）" },
  { value: "stale_aqi", label: "官方 AQI 過期（>3h 降級）" },
  { value: "cached_aqi", label: "歷史快取 AQI（非即時降級）" },
  { value: "api_unavailable", label: "MOENV API 失效（503 降級）" },
  { value: "missing_model", label: "缺少 W3 模型封包（僅現況）" },
  { value: "missing_data", label: "逐時資料全缺（不補 0）" },
  { value: "missing_coords", label: "部分測站缺座標（列表仍可選）" },
];

export interface BackendConfigErrorNotice {
  reason: string;
  message: string;
}

export interface LiveDataStatus {
  loading: boolean;
  stationsOk: boolean;
  aqiOk: boolean;
  historyOk: boolean;
}

interface ModeBannerProps {
  mode: DataMode;
  scenario: DemoScenario;
  health: HealthResponse | null;
  isIsolatedCanary?: boolean;
  offline: boolean;
  backendConfigError?: BackendConfigErrorNotice | null;
  liveDataStatus?: LiveDataStatus | null;
  activeTab?: WorkspaceTab;
  isDesktopViewport?: boolean;
  onTabChange?: (tab: WorkspaceTab) => void;
  onModeChange: (mode: DataMode) => void;
  onScenarioChange: (scenario: DemoScenario) => void;
}

export function ModeBanner({
  mode,
  scenario,
  health,
  isIsolatedCanary = false,
  offline,
  backendConfigError = null,
  liveDataStatus = null,
  activeTab,
  isDesktopViewport = true,
  onTabChange,
  onModeChange,
  onScenarioChange,
}: ModeBannerProps) {
  const isSynthetic = mode === "synthetic_demo";
  const failedLiveDatasets: string[] = [];
  if (liveDataStatus && !liveDataStatus.loading) {
    if (!liveDataStatus.stationsOk) failedLiveDatasets.push("AQX_P_07 測站");
    if (!liveDataStatus.aqiOk) failedLiveDatasets.push("AQX_P_432 AQI");
    if (!liveDataStatus.historyOk) failedLiveDatasets.push("AQX_P_13 歷史 PM2.5");
  }
  const allLiveDatasetsConfirmedOk =
    liveDataStatus !== null && !liveDataStatus.loading && failedLiveDatasets.length === 0;
  const anyLiveDatasetFailed =
    liveDataStatus !== null && !liveDataStatus.loading && failedLiveDatasets.length > 0;

  return (
    <header className="sticky top-0 z-30 border-b border-slate-200/90 bg-white/95 backdrop-blur">
      <div className="mx-auto max-w-7xl px-3 py-2.5 sm:px-6 lg:px-8">
        {/* 第一列：品牌識別 ＋ 桌機三分頁導覽 ＋ Live／Demo 切換 */}
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex min-w-0 items-center gap-2">
            <h1 className="text-lg font-bold tracking-tight text-slate-900 sm:text-xl">
              AirGuard AI
            </h1>
            <span className="hidden rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] font-medium text-slate-600 xl:inline-flex">
              臺中六站 · 受控決策 Agent
            </span>
            {health && (
              <span className="hidden items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-800 sm:inline-flex">
                <ShieldCheck className="h-3 w-3" aria-hidden="true" />
                Planner：{health.readiness.planner_mode === "llm_tool_calling" ? "Live LLM" : "Rule-only"}
              </span>
            )}
            {isIsolatedCanary && (
              <span
                data-testid="isolated-canary-preview-badge"
                className="inline-flex items-center gap-1 rounded-full border border-sky-300 bg-sky-50 px-2 py-0.5 text-[11px] font-semibold text-sky-900"
              >
                隔離 Live ML Canary Preview（非正式 Production）
              </span>
            )}
          </div>

          {activeTab && onTabChange && (
            <DesktopTabList
              activeTab={activeTab}
              onTabChange={onTabChange}
              isDesktop={isDesktopViewport}
            />
          )}

          <div className="flex flex-wrap items-center gap-2">
            <div
              role="group"
              aria-label="資料模式切換"
              className="inline-flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-[11px] font-medium sm:text-xs"
            >
              <button
                type="button"
                aria-pressed={!isSynthetic}
                onClick={() => onModeChange("live")}
                className={`rounded-md px-2.5 py-1 transition sm:px-3 ${
                  !isSynthetic
                    ? "bg-slate-900 text-white shadow-sm"
                    : "text-slate-700 hover:bg-white/70"
                }`}
              >
                正式模式（Live）
              </button>
              <button
                type="button"
                aria-pressed={isSynthetic}
                onClick={() => onModeChange("synthetic_demo")}
                className={`rounded-md px-2.5 py-1 transition sm:px-3 ${
                  isSynthetic
                    ? "bg-amber-600 text-white shadow-sm"
                    : "text-slate-700 hover:bg-white/70"
                }`}
              >
                離線合成示範
              </button>
            </div>

            {isSynthetic && (
              <label className="flex items-center gap-1.5 text-xs text-slate-700">
                <span className="sr-only">展示情境</span>
                <select
                  aria-label="合成展示情境"
                  value={scenario}
                  onChange={(e) => onScenarioChange(e.target.value as DemoScenario)}
                  className="max-w-[165px] rounded-lg border border-amber-300 bg-amber-50/70 px-2 py-1 text-xs font-medium text-slate-800 focus:border-amber-500 focus:outline-none focus:ring-2 focus:ring-amber-200"
                >
                  {DEMO_SCENARIO_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
        </div>

        {/* 第二列：精簡、誠實之資料來源與可信度狀態條 */}
        <div className="mt-2">
          {backendConfigError ? (
            <div
              role="alert"
              data-testid="backend-not-configured-banner"
              className="flex items-start gap-2 rounded-xl border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-900"
            >
              <CloudOff className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" aria-hidden="true" />
              <div>
                <span className="font-semibold">
                  後端 API 尚未設定（Backend Not Configured · {backendConfigError.reason}）：
                </span>
                <span className="text-rose-800">{backendConfigError.message}</span>
              </div>
            </div>
          ) : offline ? (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-xl border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-900"
            >
              <CloudOff className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" aria-hidden="true" />
              <div>
                <span className="font-semibold">後端 API 離線（Offline）：</span>
                <span className="text-rose-800">
                  無法連線至 FastAPI 後端，請啟動本機後端（<code className="rounded bg-rose-100 px-1">py -m airguard.api</code>）後重整；畫面不顯示假即時數值。
                </span>
              </div>
            </div>
          ) : isSynthetic ? (
            <div
              role="status"
              data-testid="synthetic-demo-banner"
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950"
            >
              <div className="flex items-center gap-2">
                <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-700" aria-hidden="true" />
                <span>
                  <strong className="font-semibold">合成示範資料，非即時監測</strong>
                  <span className="ml-1 text-amber-900">
                    （固定基準 2026-12-01 14:00 TST，僅供流程與失效展示）
                  </span>
                </span>
              </div>
              {health && (
                <span className="hidden text-[11px] font-medium text-amber-900 sm:inline">
                  規則版本：{health.readiness.rule_version}
                </span>
              )}
            </div>
          ) : (
            <div
              role="status"
              data-testid="live-mode-banner"
              className="space-y-1.5 rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] text-slate-700"
            >
              <div className="flex flex-wrap items-center justify-between gap-1.5">
                <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
                  <span className="inline-flex items-center gap-1 font-semibold text-slate-900">
                    <Database className="h-3 w-3 text-slate-700" aria-hidden="true" />
                    正式模式（Live · MOENV）
                  </span>
                  <span
                    data-testid="live-moenv-config-badge"
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${
                      health?.readiness.moenv_ready
                        ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                        : "border-rose-200 bg-rose-50 text-rose-800"
                    }`}
                  >
                    <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
                    MOENV 金鑰／來源設定：
                    {health?.readiness.moenv_ready
                      ? "已設定（個別資料依實際查詢結果判斷）"
                      : "未設定金鑰（將降級）"}
                  </span>
                  <span
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${
                      health?.readiness.model_bundle_ready
                        ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                        : "border-amber-200 bg-amber-50 text-amber-900"
                    }`}
                  >
                    W3 模型封包：{health?.readiness.model_bundle_ready ? "已載入驗證" : "未部署（預測安全降級）"}
                  </span>
                  <span
                    data-testid="live-hourly-store-badge"
                    className={`hidden items-center gap-1 rounded-full border px-2 py-0.5 lg:inline-flex ${
                      health?.readiness.hourly_store_configured
                        ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                        : "border-slate-200 bg-white text-slate-600"
                    }`}
                  >
                    雲端逐時持久化：{health?.readiness.hourly_store_configured ? "已設定" : "未設定（僅 AQX_P_13 官方日更歷史）"}
                  </span>
                  {health?.readiness.model_bundle_ready && (
                    <span
                      data-testid="live-ml-runtime-badge"
                      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${
                        health.readiness.ml_runtime_ready
                          ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                          : "border-amber-200 bg-amber-50 text-amber-900"
                      }`}
                    >
                      Live ML Runtime：
                      {health.readiness.ml_runtime_ready
                        ? health.readiness.ml_live_verified
                          ? "就緒（已驗收簽章）"
                          : "就緒（隔離實測／未簽章切流）"
                        : "模型已載入（待即時歷史就緒）"}
                    </span>
                  )}
                </div>
                {health && (
                  <span className="hidden tabular-nums text-slate-500 xl:inline">
                    檢查：{formatTaipeiDateTime(health.checked_at_utc)}
                  </span>
                )}
              </div>

              {health?.readiness.moenv_ready && anyLiveDatasetFailed ? (
                <div
                  role="alert"
                  data-testid="live-upstream-degraded-notice"
                  className="flex items-start gap-1.5 rounded-lg border border-rose-200 bg-rose-50/90 px-2.5 py-1.5 text-[11px] text-rose-900"
                >
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-600" aria-hidden="true" />
                  <p>
                    <span className="font-semibold">
                      MOENV 金鑰已設定，但部分官方資料查詢失敗或不可用（{failedLiveDatasets.join("、")}）
                    </span>
                    ：實際可用狀態以各卡片為準，絕不自動回退合成資料。
                    {!health.readiness.model_bundle_ready && "另真實 W3 ML 模型封包尚未部署。"}
                  </p>
                </div>
              ) : health?.readiness.moenv_ready && !health?.readiness.model_bundle_ready ? (
                <div
                  data-testid="live-ml-not-deployed-notice"
                  className="flex items-start gap-1.5 rounded-lg border border-amber-200 bg-amber-50/90 px-2.5 py-1.5 text-[11px] text-amber-950"
                >
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" aria-hidden="true" />
                  <p>
                    <span className="font-semibold">
                      {allLiveDatasetsConfirmedOk
                        ? "官方監測正常、真實 ML 預測仍未部署"
                        : "MOENV 金鑰已設定（個別資料依實測為準）、真實 ML 預測仍未部署"}
                    </span>
                    ：目前僅能依環境部官方即時觀測評估，未來預測維持安全降級；如需預覽完整預測與失效流程，可手動切換「離線合成示範」。
                  </p>
                </div>
              ) : null}
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
