"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Bot,
  ChevronDown,
  ChevronUp,
  Clock,
  ExternalLink,
  MapPin,
  Send,
  ShieldCheck,
  Sparkles,
  UserCheck,
  Wind,
} from "lucide-react";
import type {
  AgentQueryResponse,
  AqiResponse,
  DataMode,
  DemoScenario,
  ForecastResponse,
  PopulationGroup,
  StationItem,
} from "@/types/api";
import { postAgentQuery } from "@/lib/api";
import { formatTaipeiDateTime, getFreshnessBadge } from "@/lib/format";
import type { WorkspaceTab } from "./NavigationTabs";

interface AgentQueryPanelProps {
  stationId: string;
  stationName: string;
  populationGroup: PopulationGroup;
  mode: DataMode;
  scenario: DemoScenario;
  stations?: StationItem[];
  aqiResponse?: AqiResponse | null;
  forecastResponse?: ForecastResponse | null;
  modelBundleReady?: boolean | null;
  onSelectStation?: (stationId: string) => void;
  onPopulationChange?: (group: PopulationGroup) => void;
  onNavigateTab?: (tab: WorkspaceTab) => void;
}

interface TaskShortcut {
  id: string;
  title: string;
  subtitle: string;
  query: string;
  activityType: string;
  forcePopulation?: PopulationGroup;
  icon: React.ComponentType<{ className?: string; "aria-hidden"?: boolean }>;
}

export const AGENT_TASK_SHORTCUTS: readonly TaskShortcut[] = [
  {
    id: "jogging",
    title: "今天適合跑步嗎？",
    subtitle: "評估目前 AQI 與 6h 內慢跑條件",
    query: "2 小時後慢跑 40 分鐘，目前適合嗎？",
    activityType: "jogging",
    icon: Activity,
  },
  {
    id: "window",
    title: "何時比較適合外出？",
    subtitle: "比較未來 1／3／6h 離散時段",
    query: "比較未來 1h 與 3h 哪個時段較值得考慮？",
    activityType: "outdoor_walk",
    icon: Clock,
  },
  {
    id: "air",
    title: "這一區空氣如何？",
    subtitle: "讀取環境部官方即時 AQI 與 PM2.5",
    query: "目前這個測站的官方空氣品質與活動指引如何？",
    activityType: "outdoor_walk",
    icon: Wind,
  },
  {
    id: "sensitive",
    title: "敏感族群要注意什麼？",
    subtitle: "切換敏感族群並檢視官方防護建議",
    query: "敏感族群現在外出需要注意什麼？",
    activityType: "outdoor_walk",
    forcePopulation: "sensitive",
    icon: UserCheck,
  },
];

const STATELESS_FOLLOWUPS: ReadonlyArray<{ label: string; query: string; activityType: string }> = [
  {
    label: "比較 1h 與 3h 並估算慢跑暴露",
    query: "請問未來 1 小時和 3 小時哪個時段比較適合一般民眾慢跑 1 小時？請一併提供活動暴露估算。",
    activityType: "jogging",
  },
  {
    label: "比較 1h 與 3h 哪個時段較佳？",
    query: "比較未來 1h 與 3h 哪個時段較值得考慮？",
    activityType: "outdoor_walk",
  },
  {
    label: "明天早上 8 點適合慢跑嗎？（>6h 邊界）",
    query: "請問明天早上 8 點適合去慢跑嗎？",
    activityType: "jogging",
  },
  {
    label: "騎車 1 小時實際吸入劑量？（安全邊界）",
    query: "請問騎車 1 小時的實際吸入劑量是多少？",
    activityType: "cycling",
  },
];

interface PendingTaskQuery {
  query: string;
  activityType: string | null;
  taskId: string | null;
  expectedContextKey: string;
}

export function AgentQueryPanel({
  stationId,
  stationName,
  populationGroup,
  mode,
  scenario,
  stations,
  aqiResponse,
  forecastResponse,
  modelBundleReady,
  onSelectStation,
  onPopulationChange,
  onNavigateTab,
}: AgentQueryPanelProps) {
  const [queryText, setQueryText] = useState("2 小時後慢跑 40 分鐘，目前適合嗎？");
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [response, setResponse] = useState<AgentQueryResponse | null>(null);
  const [responseContextKey, setResponseContextKey] = useState<string>("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [showTrace, setShowTrace] = useState(false);

  const reqSeqRef = useRef<number>(0);
  const abortRef = useRef<AbortController | null>(null);
  const pendingTaskRef = useRef<PendingTaskQuery | null>(null);
  const currentContextKey = `${mode}|${scenario}|${stationId}|${populationGroup}`;

  const runQuery = async (
    textToRun: string,
    opts?: {
      activityType?: string | null;
      populationOverride?: PopulationGroup;
      taskId?: string | null;
      contextKeyOverride?: string;
    },
  ) => {
    const trimmed = textToRun.trim();
    if (!trimmed) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const seq = ++reqSeqRef.current;
    const effectivePop = opts?.populationOverride ?? populationGroup;
    const capturedContextKey = opts?.contextKeyOverride ?? `${mode}|${scenario}|${stationId}|${effectivePop}`;

    setActiveTaskId(opts?.taskId ?? null);
    setSubmitting(true);
    setErrorMsg(null);
    const res = await postAgentQuery(
      {
        query_text: trimmed,
        station_id: stationId,
        city: "臺中市",
        activity_type: opts?.activityType !== undefined ? opts.activityType : null,
        population_group: effectivePop,
        mode,
        scenario,
      },
      controller.signal,
    );

    if (controller.signal.aborted || seq !== reqSeqRef.current || res.aborted) {
      return;
    }

    setSubmitting(false);
    if (res.offline) {
      setErrorMsg(res.errorMessage);
      return;
    }
    if (res.data) {
      const isValidDataModeHeader =
        (res.dataModeHeader === "live" || res.dataModeHeader === "synthetic_demo") &&
        res.dataModeHeader === mode;
      if (!isValidDataModeHeader) {
        setResponse(null);
        setResponseContextKey("");
        setShowTrace(false);
        setErrorMsg(
          res.dataModeHeader && res.dataModeHeader.trim().length > 0
            ? `後端回覆之 X-AirGuard-Data-Mode 標頭（${res.dataModeHeader}）與目前模式（${mode}）不符或不受信任，已拒絕顯示以防跨模式污染。`
            : "後端回覆缺少合法的 X-AirGuard-Data-Mode 標頭，已採 fail-closed 拒絕顯示以防跨模式污染。",
        );
        return;
      }
      const interpretedStationId =
        typeof res.data.interpreted_request?.station_id === "string"
          ? res.data.interpreted_request.station_id
          : undefined;
      const mismatchedStations = [
        interpretedStationId,
        res.data.official_aqi?.station_id,
        res.data.exposure_estimate?.station_id,
        ...(res.data.forecasts || []).map((f) => f.station_id),
      ].filter((sid): sid is string => Boolean(sid) && sid !== stationId);
      if (mismatchedStations.length > 0) {
        setResponse(null);
        setResponseContextKey("");
        setShowTrace(false);
        setErrorMsg("後端回覆之測站與目前選取測站不一致，已拒絕顯示並清除先前結果。");
        return;
      }
      setResponse(res.data);
      setResponseContextKey(capturedContextKey);
    } else {
      setErrorMsg(res.errorMessage || "Agent 查詢失敗。");
    }
  };

  useEffect(() => {
    // 切換測站／模式／情境／族群時，立即中止舊 Agent 查詢並清空前一情境回覆，防止跨模式／跨站污染
    abortRef.current?.abort();
    abortRef.current = null;
    reqSeqRef.current += 1;
    setSubmitting(false);
    setResponse(null);
    setResponseContextKey("");
    setErrorMsg(null);
    setShowTrace(false);

    const pending = pendingTaskRef.current;
    if (pending && pending.expectedContextKey === currentContextKey) {
      pendingTaskRef.current = null;
      void runQuery(pending.query, {
        activityType: pending.activityType,
        taskId: pending.taskId,
        contextKeyOverride: currentContextKey,
      });
    } else {
      pendingTaskRef.current = null;
      setActiveTaskId(null);
    }

    return () => {
      abortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentContextKey]);

  const handleTaskShortcut = (task: TaskShortcut) => {
    setQueryText(task.query);
    if (task.forcePopulation && task.forcePopulation !== populationGroup && onPopulationChange) {
      pendingTaskRef.current = {
        query: task.query,
        activityType: task.activityType,
        taskId: task.id,
        expectedContextKey: `${mode}|${scenario}|${stationId}|${task.forcePopulation}`,
      };
      onPopulationChange(task.forcePopulation);
      return;
    }
    void runQuery(task.query, {
      activityType: task.activityType,
      populationOverride: task.forcePopulation ?? populationGroup,
      taskId: task.id,
      contextKeyOverride: currentContextKey,
    });
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void runQuery(queryText, { taskId: null });
  };

  const safeResponse = responseContextKey === currentContextKey ? response : null;
  const respAqi = safeResponse?.official_aqi ?? aqiResponse?.official_aqi ?? null;
  const respGuidance = safeResponse?.official_guidance ?? null;
  const respFreshness = getFreshnessBadge(respAqi?.freshness_status, respAqi?.is_cached);
  const respForecasts = safeResponse?.forecasts ?? [];
  const respWindows = safeResponse?.considered_windows ?? [];
  const respExposure = safeResponse?.exposure_estimate ?? null;
  const hasForecasts = respForecasts.length > 0;

  const interp = (safeResponse?.interpreted_request ?? {}) as Record<string, unknown>;
  const requestedHorizons = Array.isArray(interp.requested_horizons)
    ? interp.requested_horizons.filter((h): h is number => typeof h === "number")
    : undefined;
  const rankingReliable = typeof interp.ranking_reliable === "boolean" ? interp.ranking_reliable : null;
  const preferredHorizonHours =
    typeof interp.preferred_horizon_hours === "number" ? interp.preferred_horizon_hours : null;
  const forecastFreshnessStatus =
    typeof interp.forecast_freshness_status === "string" ? interp.forecast_freshness_status : null;
  const missingLongLags = Array.isArray(interp.missing_long_lags)
    ? interp.missing_long_lags.filter((x): x is string => typeof x === "string")
    : [];
  const freshnessWarnings = Array.isArray(interp.freshness_warnings)
    ? interp.freshness_warnings.filter((x): x is string => typeof x === "string" && x.trim().length > 0)
    : [];
  const forecastTraceEntry = safeResponse?.tool_trace?.find((t) => t.tool_name === "forecast_pm25");
  const forecastErrorCode = forecastTraceEntry?.error_code || forecastResponse?.reason || null;
  const queryRequestedFuture =
    requestedHorizons !== undefined
      ? requestedHorizons.length > 0
      : Boolean(forecastTraceEntry) || (activeTaskId !== "air" && activeTaskId !== "sensitive");

  const liveMlCalloutKind:
    | "model_not_deployed"
    | "runtime_or_data_unavailable"
    | "model_status_unknown"
    | null =
    safeResponse !== null &&
    mode === "live" &&
    safeResponse.status !== "out_of_horizon" &&
    safeResponse.status !== "needs_input" &&
    !hasForecasts
      ? modelBundleReady === false
        ? "model_not_deployed"
        : queryRequestedFuture
          ? modelBundleReady === true
            ? "runtime_or_data_unavailable"
            : "model_status_unknown"
          : null
      : null;

  const compactAqiLabel =
    aqiResponse?.official_aqi?.official_aqi != null
      ? `AQI ${aqiResponse.official_aqi.official_aqi}（${aqiResponse.official_aqi.aqi_category || aqiResponse.official_aqi.aqi_level || ""}）`
      : aqiResponse?.status === "unavailable"
        ? "AQI 不可用"
        : null;

  return (
    <section
      aria-labelledby="agent-panel-heading"
      data-testid="agent-workspace"
      className="flex flex-col rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5"
    >
      {/* 1. 任務優先主標題與精簡情境控制列 */}
      <div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="inline-flex items-center gap-1 rounded-md bg-indigo-50 px-2 py-0.5 text-[11px] font-semibold text-indigo-800">
            <Bot className="h-3 w-3" aria-hidden="true" />
            W4 受控 Domain Agent · Rule-only + verify_output
          </span>
          {compactAqiLabel && (
            <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-0.5 text-[11px] font-medium text-slate-700 lg:hidden">
              <MapPin className="h-3 w-3 text-sky-600" aria-hidden="true" />
              {stationName} · {compactAqiLabel}
            </span>
          )}
        </div>

        <h2
          id="agent-panel-heading"
          className="mt-2 text-lg font-bold tracking-tight text-slate-900 sm:text-xl"
        >
          今天想讓 AirGuard 幫你做什麼？
        </h2>
        <p className="mt-0.5 text-xs text-slate-500">
          點選下方任務或直接輸入戶外活動問題；所有數值皆由環境部官方資料與受控驗證工具產出，不提供道路導航或醫療診斷。
        </p>

        {/* 精簡情境列：測站與族群切換 */}
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {stations && stations.length > 0 && onSelectStation ? (
            <label className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-700">
              <MapPin className="h-3.5 w-3.5 text-sky-600" aria-hidden="true" />
              <span className="font-medium">測站</span>
              <select
                aria-label="目前決策測站"
                data-testid="agent-station-select"
                value={stationId}
                onChange={(e) => onSelectStation(e.target.value)}
                className="bg-transparent font-semibold text-slate-900 focus:outline-none"
              >
                {stations.map((s) => (
                  <option key={s.station_id} value={s.station_id}>
                    {s.station_name}（ID {s.station_id}）
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <span className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-700">
              <MapPin className="h-3.5 w-3.5 text-sky-600" aria-hidden="true" />
              {stationName}（ID {stationId}）
            </span>
          )}

          {onPopulationChange ? (
            <div
              role="group"
              aria-label="活動族群切換"
              data-testid="agent-population-group"
              className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5 text-xs font-medium"
            >
              {(
                [
                  { id: "general", label: "一般民眾" },
                  { id: "sensitive", label: "敏感族群" },
                  { id: "unspecified", label: "未指定" },
                ] as const
              ).map((item) => (
                <button
                  key={item.id}
                  type="button"
                  aria-pressed={populationGroup === item.id}
                  data-testid={`agent-pop-${item.id}`}
                  onClick={() => onPopulationChange(item.id)}
                  className={`rounded-md px-2.5 py-1 transition ${
                    populationGroup === item.id
                      ? "bg-slate-900 text-white"
                      : "text-slate-600 hover:bg-white"
                  }`}
                >
                  {item.label}
                </button>
              ))}
            </div>
          ) : (
            <span className="text-xs text-slate-500">
              族群：{populationGroup === "sensitive" ? "敏感族群" : populationGroup === "general" ? "一般民眾" : "未指定"}
            </span>
          )}

          {onNavigateTab && (
            <button
              type="button"
              onClick={() => onNavigateTab("map")}
              className="ml-auto hidden items-center gap-1 text-xs font-medium text-sky-700 hover:underline sm:inline-flex lg:hidden"
            >
              <span>地圖選站</span>
              <ArrowRight className="h-3 w-3" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {/* 2. 四張可實際執行的任務快捷入口 */}
      <div
        role="group"
        aria-label="常用戶外決策任務"
        className="mt-3.5 grid grid-cols-2 gap-2"
      >
        {AGENT_TASK_SHORTCUTS.map((task) => {
          const Icon = task.icon;
          const isCurrent = activeTaskId === task.id;
          return (
            <button
              key={task.id}
              type="button"
              disabled={submitting}
              data-testid={`task-card-${task.id}`}
              onClick={() => handleTaskShortcut(task)}
              className={`group flex flex-col items-start rounded-xl border p-3 text-left transition focus:outline-none focus:ring-2 focus:ring-indigo-500 disabled:opacity-60 ${
                isCurrent
                  ? "border-indigo-500 bg-indigo-50/70 ring-1 ring-indigo-200"
                  : "border-slate-200 bg-slate-50/60 hover:border-indigo-300 hover:bg-indigo-50/40"
              }`}
            >
              <div className="flex w-full items-center justify-between gap-1.5">
                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-900 sm:text-sm">
                  <Icon
                    className={`h-3.5 w-3.5 shrink-0 ${
                      isCurrent ? "text-indigo-600" : "text-indigo-500 group-hover:text-indigo-600"
                    }`}
                    aria-hidden={true}
                  />
                  <span>{task.title}</span>
                </span>
              </div>
              <span className="mt-1 line-clamp-2 text-[11px] leading-snug text-slate-500">
                {task.subtitle}
              </span>
            </button>
          );
        })}
      </div>

      {/* 3. 自然語言輸入區：置於任務卡下方、回覆區上方（桌機首屏與回答同時可見；手機固定浮於底部分頁列上方不遮擋） */}
      <form
        onSubmit={handleSubmit}
        data-testid="agent-query-form"
        className="sticky bottom-[64px] z-20 mt-3 rounded-2xl border border-indigo-200 bg-white/95 p-2 shadow-md backdrop-blur md:static md:z-auto md:border-slate-200 md:bg-slate-50/70 md:p-2 md:shadow-none"
      >
        <div className="flex items-center gap-2">
          <input
            type="text"
            value={queryText}
            onChange={(e) => setQueryText(e.target.value)}
            aria-label="輸入空氣品質與戶外活動查詢問題"
            placeholder="輸入問題，例：2 小時後慢跑 40 分鐘適合嗎？"
            className="min-w-0 flex-1 rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-100"
          />
          <button
            type="submit"
            disabled={submitting}
            data-testid="agent-submit-btn"
            className="inline-flex shrink-0 items-center justify-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-sm font-semibold text-white transition hover:bg-indigo-700 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:ring-offset-1 disabled:opacity-50"
          >
            <Send className="h-4 w-4" aria-hidden="true" />
            <span>{submitting ? "分析中…" : "送出查詢"}</span>
          </button>
        </div>
      </form>

      {/* 4. 回覆區塊（Loading / Error / Empty / 決策優先四層回答卡） */}
      <div className="mt-3.5">
        {errorMsg && (
          <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
            {errorMsg}
          </div>
        )}

        {submitting && (
          <div
            role="status"
            data-testid="agent-loading-state"
            className="space-y-2.5 rounded-xl border border-indigo-100 bg-indigo-50/40 p-4"
          >
            <div className="flex items-center gap-2 text-xs font-semibold text-indigo-800">
              <Sparkles className="h-3.5 w-3.5 animate-pulse" aria-hidden="true" />
              <span>正在透過受控工具查詢 {stationName} 測站資料並執行 verify_output…</span>
            </div>
            <div className="h-4 w-5/6 animate-pulse rounded bg-indigo-100/80" />
            <div className="h-4 w-2/3 animate-pulse rounded bg-indigo-100/80" />
          </div>
        )}

        {!submitting && !safeResponse && !errorMsg && (
          <div
            data-testid="agent-empty-state"
            className="rounded-xl border border-dashed border-slate-200 bg-slate-50/60 p-4 text-xs text-slate-600"
          >
            <p className="font-semibold text-slate-800">
              選擇上方任一任務卡，或在下方輸入你想了解的戶外活動時段
            </p>
            <p className="mt-1 leading-relaxed text-slate-500">
              AirGuard 會先整理「行動建議」，再附上官方 AQI 新鮮度、1／3／6h 離散預測狀態（若可用）與可展開的去敏 Tool Trace。
              {mode === "live" && modelBundleReady === false
                ? " 目前 Live 模式尚未部署真實 W3 模型，將誠實僅依官方即時觀測評估。"
                : ""}
            </p>
          </div>
        )}

        {!submitting && safeResponse && (
          <div
            data-testid="agent-response-card"
            className="space-y-3.5 rounded-xl border border-slate-200 bg-slate-50/70 p-4"
          >
            {/* Layer 1：先給決策結論與驗證徽章 */}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <span
                  data-testid="agent-status-badge"
                  className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                    safeResponse.status === "ok"
                      ? "bg-emerald-100 text-emerald-900"
                      : safeResponse.status === "partial"
                        ? "bg-amber-100 text-amber-950"
                        : safeResponse.status === "out_of_horizon"
                          ? "bg-orange-100 text-orange-950"
                          : "bg-rose-100 text-rose-900"
                  }`}
                >
                  狀態：{safeResponse.status}
                </span>
                <span className="rounded-full border border-indigo-200 bg-white px-2.5 py-0.5 text-[11px] font-medium text-indigo-800">
                  Planner：{safeResponse.planner_mode === "rule_only" ? "Rule-only（確定性規則編排）" : safeResponse.planner_mode}
                </span>
                <span className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-600">
                  <ShieldCheck className="h-3.5 w-3.5 text-teal-600" aria-hidden="true" />
                  verify_output：{safeResponse.verification.passed ? "通過" : "已攔截降級"}
                  {safeResponse.verification.checks_run?.length
                    ? `（${safeResponse.verification.checks_run.length} 項檢核）`
                    : ""}
                </span>
              </div>
              <span className="tabular-nums text-[11px] text-slate-500">trace_id：{safeResponse.trace_id}</span>
            </div>

            {safeResponse.verification.violations && safeResponse.verification.violations.length > 0 && (
              <div
                role="alert"
                data-testid="agent-verification-violations"
                className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900"
              >
                <p className="font-semibold">輸出安全檢核攔截項目：</p>
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  {safeResponse.verification.violations.map((v, idx) => (
                    <li key={`${v.code}-${idx}`}>
                      <span className="font-mono text-[11px]">{v.code}</span>：{v.message}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {safeResponse.recommendation && (
              <div
                data-testid="agent-recommendation-summary"
                className="rounded-xl border border-indigo-100 bg-white p-3.5 shadow-sm"
              >
                <p className="text-[11px] font-semibold uppercase tracking-wide text-indigo-700">
                  行動建議
                </p>
                <p className="mt-1 text-sm font-medium leading-relaxed text-slate-900">
                  {safeResponse.recommendation}
                </p>
              </div>
            )}

            {liveMlCalloutKind !== null && (
              <div
                role="status"
                data-testid="agent-live-ml-honesty-note"
                className="flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-950"
              >
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" aria-hidden="true" />
                {liveMlCalloutKind === "model_not_deployed" ? (
                  <p>
                    <strong className="font-semibold">
                      目前僅能根據官方即時觀測評估，無法可靠推薦未來最佳時段。
                    </strong>
                    {" "}
                    真實 W3 1／3／6h 模型或即時逐時持久化尚未啟用，絕不以合成資料或現況濃度編造未來預測、道路路線或醫療診斷。
                  </p>
                ) : liveMlCalloutKind === "runtime_or_data_unavailable" ? (
                  <p>
                    <strong className="font-semibold">
                      模型已載入，但本次查詢無法產出可靠未來預測
                      {forecastErrorCode ? `（${forecastErrorCode}）` : ""}。
                    </strong>
                    {" "}
                    系統已依新鮮度與資料完整性規則安全降級，絕不以現況或過期觀測冒充未來濃度。
                  </p>
                ) : (
                  <p>
                    <strong className="font-semibold">
                      目前無法確認 W3 模型就緒狀態，本次查詢無法產出可靠未來預測
                      {forecastErrorCode ? `（${forecastErrorCode}）` : ""}。
                    </strong>
                    {" "}
                    系統健康檢查尚未完成或暫時不可用，本次僅依已驗證官方即時觀測評估，絕不以合成資料或現況濃度冒充未來預測。
                  </p>
                )}
              </div>
            )}

            {safeResponse.clarification_prompts && safeResponse.clarification_prompts.length > 0 && (
              <div
                data-testid="agent-clarification-box"
                className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-950"
              >
                <p className="font-semibold">需要補充條件：</p>
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  {safeResponse.clarification_prompts.map((p, i) => (
                    <li key={i}>{p}</li>
                  ))}
                </ul>
                {safeResponse.status === "needs_input" && populationGroup === "unspecified" && onPopulationChange && (
                  <div className="mt-2.5 flex flex-wrap gap-2">
                    {(
                      [
                        { group: "general", label: "以一般民眾重新查詢" },
                        { group: "sensitive", label: "以敏感族群重新查詢" },
                      ] as const
                    ).map((opt) => (
                      <button
                        key={opt.group}
                        type="button"
                        data-testid={`agent-clarify-${opt.group}`}
                        onClick={() => {
                          pendingTaskRef.current = {
                            query: queryText,
                            activityType: null,
                            taskId: activeTaskId,
                            expectedContextKey: `${mode}|${scenario}|${stationId}|${opt.group}`,
                          };
                          onPopulationChange(opt.group);
                        }}
                        className="rounded-lg border border-amber-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-amber-950 transition hover:bg-amber-100"
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Layer 2：結構化工具證據（官方即時 AQI、官方活動指引、W3 離散預測、時段比較、暴露估算） */}
            <div
              data-testid="agent-reasoning-strip"
              className="grid grid-cols-1 gap-2 sm:grid-cols-2"
            >
              <div className="rounded-xl border border-slate-200 bg-white p-3 text-xs">
                <div className="flex items-center justify-between gap-1">
                  <span className="font-semibold text-slate-700">官方即時依據（AQX_P_432）</span>
                  {respAqi && (
                    <span className={`rounded-full border px-1.5 py-0.5 text-[10px] font-semibold ${respFreshness.className}`}>
                      {respFreshness.label}
                    </span>
                  )}
                </div>
                {respAqi && respAqi.official_aqi != null ? (
                  <p className="mt-1 tabular-nums text-slate-800">
                    AQI <strong>{respAqi.official_aqi}</strong>（{respAqi.aqi_category || respAqi.aqi_level}）
                    {respAqi.observed_pm25_ug_m3 != null ? ` · PM2.5 ${respAqi.observed_pm25_ug_m3.toFixed(1)} μg/m³` : ""}
                  </p>
                ) : (
                  <p className="mt-1 text-rose-700">官方即時 AQI 不可用或未回傳</p>
                )}
                {respAqi?.published_at_utc && (
                  <p className="mt-0.5 tabular-nums text-[11px] text-slate-500">
                    發布：{formatTaipeiDateTime(respAqi.published_at_utc)}
                  </p>
                )}
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-3 text-xs">
                <div className="flex items-center justify-between gap-1">
                  <span className="font-semibold text-slate-700">未來 1／3／6h 離散預測</span>
                  {hasForecasts && (
                    <span className="rounded-full bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-700">
                      非官方 AQI
                    </span>
                  )}
                </div>
                {hasForecasts ? (
                  <div className="mt-1 space-y-1">
                    <div className="flex flex-wrap gap-1.5 tabular-nums text-slate-800">
                      {respForecasts.map((fc) => (
                        <span
                          key={fc.horizon_hours}
                          className="rounded-md bg-sky-50 px-2 py-0.5 text-[11px] font-medium text-sky-900"
                        >
                          +{fc.horizon_hours}h：{fc.pm25_ug_m3.toFixed(1)} μg/m³
                          {fc.error_reference?.mae_ug_m3 != null
                            ? `（MAE ${fc.error_reference.mae_ug_m3.toFixed(1)}）`
                            : ""}
                        </span>
                      ))}
                    </div>
                    <p className="text-[10px] text-slate-500">
                      模型：{respForecasts[0].model_version} · MAE 為離線 Validation 參考，非預測信賴區間
                    </p>
                    {(forecastFreshnessStatus === "delayed_missing_lag_0h" || missingLongLags.length > 0 || freshnessWarnings.length > 0) && (
                      <p data-testid="agent-forecast-freshness-disclosure" className="text-[10px] font-medium text-amber-800">
                        {forecastFreshnessStatus === "delayed_missing_lag_0h" ? "缺少當小時 lag_0h（延遲推論）；" : ""}
                        {missingLongLags.length > 0 ? `缺少長時距 ${missingLongLags.join("、")}（保留 NaN，不補 0）` : ""}
                      </p>
                    )}
                  </div>
                ) : (
                  <p className="mt-1 text-amber-800">
                    {!queryRequestedFuture
                      ? "本次為官方即時現況查詢，未請求未來模型預測"
                      : forecastErrorCode
                        ? `預測不可用（${forecastErrorCode}）`
                        : "未產出未來預測（不以現況替代）"}
                  </p>
                )}
              </div>
            </div>

            {respGuidance && respGuidance.guidance_text && (
              <div
                data-testid="agent-official-guidance-card"
                className="rounded-xl border border-emerald-200/80 bg-white p-3 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <span className="font-semibold text-emerald-900">
                    環境部官方活動指引（{respGuidance.population_group === "sensitive" ? "敏感族群" : "一般民眾"}）
                  </span>
                  <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-800">
                    {respGuidance.rule_version} · 生效 {respGuidance.effective_date}
                  </span>
                </div>
                <p className="mt-1 text-slate-800">{respGuidance.guidance_text}</p>
                {respGuidance.health_impact && (
                  <p className="mt-0.5 text-[11px] text-slate-500">{respGuidance.health_impact}</p>
                )}
              </div>
            )}

            {(respWindows.length > 0 || respExposure !== null) && (
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {respWindows.length > 0 && (
                  <div
                    data-testid="agent-window-comparison-card"
                    className="rounded-xl border border-slate-200 bg-white p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1">
                      <span className="font-semibold text-slate-800">候選時段保守比較</span>
                      <span
                        data-testid="agent-ranking-badge"
                        className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                          rankingReliable === true
                            ? "bg-teal-50 text-teal-800"
                            : "bg-amber-50 text-amber-900"
                        }`}
                      >
                        {rankingReliable === true && preferredHorizonHours != null
                          ? `優先參考 +${preferredHorizonHours}h（非健康保證）`
                          : "誤差範圍內／證據不足，不強制排序"}
                      </span>
                    </div>
                    <div className="mt-1.5 space-y-1 tabular-nums">
                      {respWindows.map((w) => (
                        <div
                          key={w.horizon_hours}
                          className="flex items-center justify-between rounded-md bg-slate-50 px-2 py-1 text-[11px]"
                        >
                          <span className="font-medium text-slate-700">+{w.horizon_hours}h 預測 PM2.5</span>
                          <span className="text-slate-900">
                            <strong>{w.predicted_pm25_ug_m3.toFixed(1)}</strong> μg/m³
                            {w.mae_ug_m3 != null ? `（MAE ${w.mae_ug_m3.toFixed(1)}）` : ""}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {respExposure && (
                  <div
                    data-testid="agent-exposure-card"
                    className="rounded-xl border border-slate-200 bg-white p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1">
                      <span className="font-semibold text-slate-800">測站尺度暴露估算</span>
                      <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-semibold text-slate-700">
                        非個人真實吸入劑量
                      </span>
                    </div>
                    {respExposure.exposure_index_ug_h_m3 != null ? (
                      <p className="mt-1 tabular-nums text-slate-900">
                        <strong className="text-sm">{respExposure.exposure_index_ug_h_m3.toFixed(2)}</strong>{" "}
                        {respExposure.unit}
                        <span className="ml-1.5 text-[11px] text-slate-600">
                          （覆蓋率 {Math.round(respExposure.coverage_ratio * 100)}%，{respExposure.covered_duration_h}h／{respExposure.total_duration_h}h）
                        </span>
                      </p>
                    ) : (
                      <p className="mt-1 text-amber-800">
                        未來暴露估算不可用（覆蓋率 0%，不以當下或歷史觀測替代）
                      </p>
                    )}
                    {respExposure.segments && respExposure.segments.length > 0 && (
                      <ul className="mt-1.5 space-y-0.5 text-[11px] text-slate-600 tabular-nums">
                        {respExposure.segments.map((seg, idx) => (
                          <li key={idx}>
                            {seg.segment_label || `區間 ${idx + 1}`}：
                            {seg.concentration_ug_m3 != null
                              ? `${seg.concentration_ug_m3.toFixed(1)} μg/m³ × ${seg.duration_h}h`
                              : `缺值（${seg.duration_h}h，不補 0／不插值）`}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}
              </div>
            )}

            {safeResponse.limitations && safeResponse.limitations.length > 0 && (
              <div className="rounded-xl border border-slate-200 bg-white p-3 text-xs text-slate-700">
                <p className="font-semibold text-slate-900">資料與安全限制說明：</p>
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  {safeResponse.limitations.map((lim, i) => (
                    <li key={i}>{lim}</li>
                  ))}
                </ul>
              </div>
            )}

            {safeResponse.sources && safeResponse.sources.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 text-xs">
                <span className="font-semibold text-slate-700">官方來源：</span>
                {safeResponse.sources.map((src, i) => (
                  <a
                    key={`${src.source_id}-${i}`}
                    href={src.source_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2.5 py-0.5 text-[11px] font-medium text-sky-700 hover:underline"
                  >
                    {src.source_id}
                    <ExternalLink className="h-3 w-3" aria-hidden="true" />
                  </a>
                ))}
              </div>
            )}

            {/* Layer 3：可驗證之無狀態跟進範本（明確揭露非多輪記憶） */}
            <div
              data-testid="agent-stateless-followups"
              className="rounded-xl border border-slate-200/80 bg-white p-3"
            >
              <p className="text-[11px] font-semibold text-slate-600">
                無狀態快速跟進（自動帶入 {stationName} · {populationGroup === "sensitive" ? "敏感族群" : populationGroup === "general" ? "一般民眾" : "未指定"} · {mode === "live" ? "Live" : "合成示範"}；非多輪對話記憶）
              </p>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {STATELESS_FOLLOWUPS.map((f) => (
                  <button
                    key={f.query}
                    type="button"
                    disabled={submitting}
                    onClick={() => {
                      setQueryText(f.query);
                      void runQuery(f.query, { activityType: f.activityType, taskId: null });
                    }}
                    className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-700 transition hover:border-indigo-300 hover:bg-indigo-50 hover:text-indigo-900"
                  >
                    {f.label}
                  </button>
                ))}
              </div>
            </div>

            {/* Layer 4：漸進式揭露（預設收合之分析依據與去敏 Tool Trace） */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-2.5">
              {safeResponse.tool_trace && safeResponse.tool_trace.length > 0 ? (
                <button
                  type="button"
                  aria-expanded={showTrace}
                  data-testid="agent-evidence-toggle"
                  onClick={() => setShowTrace((v) => !v)}
                  className="inline-flex items-center gap-1 text-xs font-medium text-slate-600 hover:text-slate-900"
                >
                  {showTrace ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  {showTrace
                    ? "收合去敏 Tool Trace 與分析依據"
                    : `展開去敏 Tool Trace（共 ${safeResponse.tool_trace.length} 步）`}
                </button>
              ) : (
                <span className="text-[11px] text-slate-500">無 Tool Trace 紀錄</span>
              )}

              {onNavigateTab && (
                <button
                  type="button"
                  data-testid="agent-open-evidence-btn"
                  onClick={() => onNavigateTab("evidence")}
                  className="inline-flex items-center gap-1 text-xs font-semibold text-indigo-700 hover:underline"
                >
                  <span>前往「分析依據」看完整圖表與暴露估算</span>
                  <ArrowRight className="h-3 w-3" aria-hidden="true" />
                </button>
              )}
            </div>

            {showTrace && safeResponse.tool_trace && safeResponse.tool_trace.length > 0 && (
              <div
                data-testid="agent-tool-trace-table"
                className="overflow-x-auto rounded-lg border border-slate-200 bg-white p-2"
              >
                <table className="w-full text-left text-[11px]">
                  <thead>
                    <tr className="border-b border-slate-200 text-slate-500">
                      <th className="py-1 pr-2">#</th>
                      <th className="py-1 pr-2">工具</th>
                      <th className="py-1 pr-2">狀態</th>
                      <th className="py-1 pr-2">版本／來源</th>
                      <th className="py-1">耗時</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 tabular-nums">
                    {safeResponse.tool_trace.map((t) => (
                      <tr key={t.step}>
                        <td className="py-1 pr-2 text-slate-500">{t.step}</td>
                        <td className="py-1 pr-2 font-mono text-slate-800">{t.tool_name}</td>
                        <td className="py-1 pr-2">
                          {t.status}
                          {t.error_code ? ` (${t.error_code})` : ""}
                        </td>
                        <td className="py-1 pr-2 text-slate-600">{t.source_version || "—"}</td>
                        <td className="py-1 text-slate-500">{t.elapsed_ms.toFixed(2)} ms</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
