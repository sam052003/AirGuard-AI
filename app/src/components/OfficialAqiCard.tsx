"use client";

import React from "react";
import { ExternalLink, ShieldAlert, Info } from "lucide-react";
import type { AqiResponse, PopulationGroup } from "@/types/api";
import { formatTaipeiDateTime, getAqiVisualStyle, getFreshnessBadge } from "@/lib/format";

interface OfficialAqiCardProps {
  aqiResponse: AqiResponse | null;
  populationGroup: PopulationGroup;
  loading: boolean;
  onPopulationChange: (group: PopulationGroup) => void;
}

export function OfficialAqiCard({
  aqiResponse,
  populationGroup,
  loading,
  onPopulationChange,
}: OfficialAqiCardProps) {
  const aqi = aqiResponse?.official_aqi ?? null;
  const guidance = aqiResponse?.official_guidance ?? null;
  const isUnavailable = !aqiResponse || aqiResponse.status === "unavailable";
  const visual = getAqiVisualStyle(aqi?.aqi_level);
  const freshness = getFreshnessBadge(aqi?.freshness_status, aqi?.is_cached);

  return (
    <section
      aria-labelledby="official-aqi-heading"
      className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-6"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <span className="inline-flex items-center rounded-md bg-slate-100 px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-slate-600">
            官方即時發布 · AQX_P_432（不等於模型預測）
          </span>
          <h2 id="official-aqi-heading" className="mt-1.5 text-base font-semibold text-slate-900">
            官方 AQI 與環境部活動指引
          </h2>
        </div>

        <div
          role="group"
          aria-label="活動族群切換"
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
      </div>

      {loading ? (
        <div className="mt-5 space-y-3">
          <div className="h-20 animate-pulse rounded-xl bg-slate-100" />
          <div className="h-16 animate-pulse rounded-xl bg-slate-100" />
        </div>
      ) : isUnavailable && !aqi ? (
        <div
          role="alert"
          data-testid="aqi-unavailable-state"
          className="mt-4 rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-900"
        >
          <div className="flex items-center gap-2 font-semibold">
            <ShieldAlert className="h-4 w-4 text-rose-600" aria-hidden="true" />
            <span>官方 AQI 目前無法取得（Unavailable）</span>
          </div>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-rose-800">
            {(aqiResponse?.limitations ?? ["無法取得環境部 AQX_P_432 官方資料，絕不以假數值替代。"]).map(
              (lim, i) => (
                <li key={i}>{lim}</li>
              ),
            )}
          </ul>
        </div>
      ) : (
        <div className="mt-5 space-y-4">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            {/* 官方 AQI 主卡 */}
            <div className={`rounded-xl border-l-4 border border-slate-200 p-4 ${visual.ringClass}`}>
              <p className="text-xs font-medium text-slate-500">官方已發布 AQI</p>
              <div className="mt-1 flex items-baseline gap-2">
                <span
                  data-testid="official-aqi-value"
                  className="tabular-nums text-3xl font-bold text-slate-900"
                >
                  {aqi?.official_aqi ?? "—"}
                </span>
                <span className={`rounded-full border px-2 py-0.5 text-xs font-semibold ${visual.badgeClass}`}>
                  {aqi?.aqi_category || visual.label}
                </span>
              </div>
              <p className="mt-2 text-[11px] text-slate-500">多污染物官方綜合指標</p>
            </div>

            {/* 官方當小時 PM2.5（獨立欄位） */}
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4">
              <p className="text-xs font-medium text-slate-500">官方當小時 PM2.5 觀測</p>
              <div className="mt-1 flex items-baseline gap-1.5">
                <span className="tabular-nums text-2xl font-bold text-slate-900">
                  {aqi?.observed_pm25_ug_m3 !== null && aqi?.observed_pm25_ug_m3 !== undefined
                    ? aqi.observed_pm25_ug_m3.toFixed(1)
                    : "缺值"}
                </span>
                <span className="text-xs font-medium text-slate-500">μg/m³</span>
              </div>
              <p className="mt-2 text-[11px] text-slate-500">AQX_P_432 原始逐時濃度</p>
            </div>

            {/* 移動平均 PM2.5（獨立欄位） */}
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4">
              <p className="text-xs font-medium text-slate-500">官方 PM2.5 移動平均</p>
              <div className="mt-1 flex items-baseline gap-1.5">
                <span className="tabular-nums text-2xl font-bold text-slate-900">
                  {aqi?.pm25_moving_avg_ug_m3 !== null && aqi?.pm25_moving_avg_ug_m3 !== undefined
                    ? aqi.pm25_moving_avg_ug_m3.toFixed(1)
                    : "缺值"}
                </span>
                <span className="text-xs font-medium text-slate-500">μg/m³</span>
              </div>
              <p className="mt-2 text-[11px] text-slate-500">不同於逐時建模目標值</p>
            </div>
          </div>

          {/* 新鮮度與時間戳 */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span
                data-testid="aqi-freshness-badge"
                className={`rounded-full border px-2.5 py-0.5 font-semibold ${freshness.className}`}
              >
                {freshness.label}
              </span>
              <span className="tabular-nums text-slate-600">
                發布時間：{formatTaipeiDateTime(aqi?.published_at_utc)}
              </span>
              <span className="tabular-nums text-slate-500">
                擷取時間：{formatTaipeiDateTime(aqi?.retrieved_at_utc)}
              </span>
            </div>
            {aqi?.source_url && (
              <a
                href={aqi.source_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 font-medium text-sky-700 hover:underline"
              >
                AQX_P_432 官方來源
                <ExternalLink className="h-3 w-3" aria-hidden="true" />
              </a>
            )}
          </div>

          {/* 官方活動指引 */}
          {aqiResponse?.status === "needs_input" ? (
            <div
              role="status"
              className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-950"
            >
              <p className="font-semibold">請選擇適用族群（一般民眾／敏感族群）</p>
              <p className="mt-1">
                依安全規範，未指定族群時不擅自推定個人健康條件，請點擊上方「一般民眾」或「敏感族群」以檢視對應環境部官方指引。
              </p>
            </div>
          ) : aqiResponse?.status === "unavailable" || aqi?.freshness_status === "stale" || aqi?.is_cached ? (
            <div
              role="alert"
              data-testid="aqi-stale-warning"
              className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-xs text-rose-900"
            >
              <p className="font-semibold">官方 AQI 已過期或為歷史快取，已停止輸出即時活動指引</p>
              <ul className="mt-1.5 list-disc space-y-1 pl-4">
                {(aqiResponse?.limitations || []).map((lim, i) => (
                  <li key={i}>{lim}</li>
                ))}
              </ul>
            </div>
          ) : guidance?.guidance_text ? (
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800">
                  <Info className="h-3.5 w-3.5 text-sky-600" aria-hidden="true" />
                  環境部官方活動指引（{guidance.population_group === "sensitive" ? "敏感族群" : "一般民眾"} · {guidance.rule_version}）
                </span>
                <a
                  href={guidance.source_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-[11px] font-medium text-sky-700 hover:underline"
                >
                  官方分級頁（生效 {guidance.effective_date}）
                  <ExternalLink className="h-3 w-3" aria-hidden="true" />
                </a>
              </div>
              <p data-testid="official-guidance-text" className="mt-2 text-sm leading-relaxed text-slate-800">
                {guidance.guidance_text}
              </p>
              <p className="mt-2 text-[11px] text-slate-500">
                非醫療診斷或健康安全保證；如有呼吸道或心血管症狀請諮詢專業醫師。
              </p>
            </div>
          ) : null}
        </div>
      )}
    </section>
  );
}
