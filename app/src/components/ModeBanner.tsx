"use client";

import React from "react";
import { AlertTriangle, CheckCircle2, CloudOff, Database, ShieldCheck } from "lucide-react";
import type { DataMode, DemoScenario, HealthResponse } from "@/types/api";
import { formatTaipeiDateTime } from "@/lib/format";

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
  offline: boolean;
  backendConfigError?: BackendConfigErrorNotice | null;
  liveDataStatus?: LiveDataStatus | null;
  onModeChange: (mode: DataMode) => void;
  onScenarioChange: (scenario: DemoScenario) => void;
}

export function ModeBanner({
  mode,
  scenario,
  health,
  offline,
  backendConfigError = null,
  liveDataStatus = null,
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
    <header className="border-b border-slate-200 bg-white">
      <div className="mx-auto max-w-7xl px-4 py-4 sm:px-6 lg:px-8">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="text-xl font-bold tracking-tight text-slate-900 sm:text-2xl">
                AirGuard AI
              </h1>
              <span className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-0.5 text-xs font-medium text-slate-600">
                臺中市測站尺度 · 1／3／6h 決策原型（W5）
              </span>
              {health && (
                <span className="inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-xs font-medium text-indigo-800">
                  <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
                  Planner：{health.readiness.planner_mode === "llm_tool_calling" ? "Live LLM" : "Rule-only（未啟用外部 LLM Key）"}
                </span>
              )}
            </div>
            <p className="mt-1 text-sm text-slate-600">
              整合環境部官方 AQI（AQX_P_432）、逐時 PM2.5（AQX_P_13）、W3 離散 1／3／6h 預測與官方活動指引；不推論道路微環境或個人吸入劑量。
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <div
              role="group"
              aria-label="資料模式切換"
              className="inline-flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs font-medium"
            >
              <button
                type="button"
                aria-pressed={!isSynthetic}
                onClick={() => onModeChange("live")}
                className={`rounded-md px-3 py-1.5 transition ${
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
                className={`rounded-md px-3 py-1.5 transition ${
                  isSynthetic
                    ? "bg-amber-600 text-white shadow-sm"
                    : "text-slate-700 hover:bg-white/70"
                }`}
              >
                離線合成示範
              </button>
            </div>

            {isSynthetic && (
              <label className="flex items-center gap-2 text-xs text-slate-700">
                <span className="font-medium whitespace-nowrap">展示情境</span>
                <select
                  aria-label="合成展示情境"
                  value={scenario}
                  onChange={(e) => onScenarioChange(e.target.value as DemoScenario)}
                  className="rounded-lg border border-amber-300 bg-amber-50/70 px-2.5 py-1.5 text-xs font-medium text-slate-800 focus:border-amber-500 focus:outline-none focus:ring-2 focus:ring-amber-200"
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

        {/* 狀態與模式誠實揭露橫幅 */}
        <div className="mt-4">
          {backendConfigError ? (
            <div
              role="alert"
              data-testid="backend-not-configured-banner"
              className="flex items-start gap-2.5 rounded-xl border border-rose-300 bg-rose-50 px-4 py-3 text-sm text-rose-900"
            >
              <CloudOff className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" aria-hidden="true" />
              <div>
                <p className="font-semibold">
                  後端 API 尚未設定（Backend Not Configured · {backendConfigError.reason}）
                </p>
                <p className="text-xs text-rose-800">{backendConfigError.message}</p>
              </div>
            </div>
          ) : offline ? (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-xl border border-rose-300 bg-rose-50 px-4 py-3 text-sm text-rose-900"
            >
              <CloudOff className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" aria-hidden="true" />
              <div>
                <p className="font-semibold">後端 API 離線（Offline）</p>
                <p className="text-xs text-rose-800">
                  目前無法連線至 FastAPI 後端，請啟動本機後端（<code className="rounded bg-rose-100 px-1">py -m airguard.api</code>）後重新整理；畫面不顯示假即時數值。
                </p>
              </div>
            </div>
          ) : isSynthetic ? (
            <div
              role="status"
              data-testid="synthetic-demo-banner"
              className="flex flex-col gap-1.5 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-950 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="flex items-start gap-2.5">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
                <div>
                  <span className="font-semibold">合成示範資料，非即時監測</span>
                  <span className="ml-1.5 text-xs text-amber-900">
                    （固定合成基準時間：2026-12-01 14:00 TST，僅供系統流程與失效降級展示，不是臺中市目前實際空品數值）
                  </span>
                </div>
              </div>
              {health && (
                <span className="text-xs font-medium text-amber-900 whitespace-nowrap">
                  規則版本：{health.readiness.rule_version}
                </span>
              )}
            </div>
          ) : (
            <div
              role="status"
              data-testid="live-mode-banner"
              className="space-y-2 rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs text-slate-700"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2.5">
                  <span className="inline-flex items-center gap-1.5 font-semibold text-slate-900">
                    <Database className="h-3.5 w-3.5 text-slate-700" aria-hidden="true" />
                    正式模式（Live Mode · MOENV 官方資料）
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
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${
                      health?.readiness.hourly_store_configured
                        ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                        : "border-slate-200 bg-white text-slate-600"
                    }`}
                  >
                    雲端逐時持久化：{health?.readiness.hourly_store_configured ? "已設定" : "未設定（僅 AQX_P_13 官方日更歷史）"}
                  </span>
                </div>
                {health && (
                  <span className="tabular-nums text-slate-500">
                    健康檢查：{formatTaipeiDateTime(health.checked_at_utc)}
                  </span>
                )}
              </div>

              {health?.readiness.moenv_ready && anyLiveDatasetFailed ? (
                <div
                  role="alert"
                  data-testid="live-upstream-degraded-notice"
                  className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50/90 px-3 py-2 text-xs text-rose-900"
                >
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-600" aria-hidden="true" />
                  <p>
                    <span className="font-semibold">
                      MOENV 金鑰已設定，但部分官方資料查詢失敗或不可用（{failedLiveDatasets.join("、")}）
                    </span>
                    ：各資料集實際可用狀態請以對應卡片為準，絕不宣稱全部官方資料正常或自動回退合成資料。
                    {!health.readiness.model_bundle_ready && "另真實 W3 ML 模型封包尚未部署，未來預測維持安全降級。"}
                  </p>
                </div>
              ) : health?.readiness.moenv_ready && !health?.readiness.model_bundle_ready ? (
                <div
                  data-testid="live-ml-not-deployed-notice"
                  className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50/90 px-3 py-2 text-xs text-amber-950"
                >
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" aria-hidden="true" />
                  <p>
                    <span className="font-semibold">
                      {allLiveDatasetsConfirmedOk
                        ? "官方監測正常、真實 ML 預測仍未部署"
                        : "MOENV 金鑰已設定（個別資料依下方卡片實測為準）、真實 ML 預測仍未部署"}
                    </span>
                    ：目前可查詢環境部官方測站（AQX_P_07）、官方 AQI（AQX_P_432）與歷史 PM2.5（AQX_P_13）；因真實 W3 1／3／6h 模型與雲端逐時持久化尚未啟用，未來預測、活動時段比較與暴露估算維持安全降級，絕不以合成資料、當下或歷史濃度冒充未來預測。如需預覽完整預測與失效流程，可手動切換「離線合成示範」。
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
