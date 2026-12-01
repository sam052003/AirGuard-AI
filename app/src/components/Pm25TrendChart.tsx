"use client";

import React, { useMemo, useState } from "react";
import type { ForecastItem, HistoryResponse } from "@/types/api";
import { formatTaipeiDateTime, formatTaipeiHour } from "@/lib/format";

interface Pm25TrendChartProps {
  historyResponse: HistoryResponse | null;
  forecasts: ForecastItem[];
  originAtUtc: string | null;
  loading: boolean;
}

interface ChartPoint {
  kind: "history" | "missing" | "forecast";
  tsMs: number;
  iso: string;
  value: number | null;
  mae?: number | null;
  horizon?: number;
  modelName?: string;
  modelVersion?: string;
}

export function Pm25TrendChart({
  historyResponse,
  forecasts,
  originAtUtc,
  loading,
}: Pm25TrendChartProps) {
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const points = useMemo<ChartPoint[]>(() => {
    const out: ChartPoint[] = [];
    for (const obs of historyResponse?.observations ?? []) {
      const ms = Date.parse(obs.observed_at_utc);
      if (Number.isNaN(ms)) continue;
      const isOk = obs.quality_flag === "ok" && obs.value_ug_m3 !== null;
      out.push({
        kind: isOk ? "history" : "missing",
        tsMs: ms,
        iso: obs.observed_at_utc,
        value: isOk ? Number(obs.value_ug_m3) : null,
      });
    }
    for (const fc of forecasts) {
      const ms = Date.parse(fc.target_at);
      if (Number.isNaN(ms)) continue;
      out.push({
        kind: "forecast",
        tsMs: ms,
        iso: fc.target_at,
        value: Number(fc.pm25_ug_m3),
        mae: fc.error_reference?.mae_ug_m3 ?? null,
        horizon: fc.horizon_hours,
        modelName: fc.model_name,
        modelVersion: fc.model_version,
      });
    }
    return out.sort((a, b) => a.tsMs - b.tsMs);
  }, [historyResponse, forecasts]);

  const width = 760;
  const height = 270;
  const pad = { top: 24, right: 28, bottom: 40, left: 48 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const validValues = points
    .filter((p) => p.value !== null)
    .flatMap((p) => (p.mae ? [Math.max(0, p.value! - p.mae), p.value! + p.mae] : [p.value!]));

  const minMs = points.length > 0 ? points[0].tsMs : 0;
  const maxMs = points.length > 1 ? points[points.length - 1].tsMs : minMs + 3600_000;
  const maxVal = validValues.length > 0 ? Math.max(35, Math.ceil(Math.max(...validValues) * 1.15)) : 50;

  const scaleX = (ms: number) =>
    maxMs === minMs ? pad.left + plotW / 2 : pad.left + ((ms - minMs) / (maxMs - minMs)) * plotW;
  const scaleY = (v: number) => pad.top + plotH - (Math.max(0, v) / maxVal) * plotH;

  // Build non-interpolated history polylines (break path at every missing slot!)
  const historySegments: string[] = [];
  let currentPath: string[] = [];
  for (const p of points) {
    if (p.kind === "history" && p.value !== null) {
      currentPath.push(`${currentPath.length === 0 ? "M" : "L"}${scaleX(p.tsMs).toFixed(1)},${scaleY(p.value).toFixed(1)}`);
    } else if (p.kind === "missing") {
      if (currentPath.length >= 2) historySegments.push(currentPath.join(" "));
      currentPath = [];
    }
  }
  if (currentPath.length >= 2) historySegments.push(currentPath.join(" "));

  // Optional visual-only dashed connector between discrete forecast points (1h -> 3h -> 6h)
  const forecastPoints = points.filter((p) => p.kind === "forecast" && p.value !== null);
  const dashedForecastGuide =
    forecastPoints.length >= 2
      ? forecastPoints
          .map((p, idx) => `${idx === 0 ? "M" : "L"}${scaleX(p.tsMs).toFixed(1)},${scaleY(p.value!).toFixed(1)}`)
          .join(" ")
      : "";

  const originMs = originAtUtc ? Date.parse(originAtUtc) : NaN;
  const showOriginLine = !Number.isNaN(originMs) && originMs >= minMs && originMs <= maxMs;

  const yTicks = [0, Math.round(maxVal * 0.25), Math.round(maxVal * 0.5), Math.round(maxVal * 0.75), maxVal];
  const xTickIndices =
    points.length > 1
      ? Array.from(new Set([0, Math.floor(points.length * 0.25), Math.floor(points.length * 0.5), Math.floor(points.length * 0.75), points.length - 1]))
      : [];

  const activePoint = hoveredIdx !== null ? points[hoveredIdx] ?? null : null;

  return (
    <section
      aria-labelledby="pm25-chart-heading"
      className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-6"
    >
      <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h2 id="pm25-chart-heading" className="text-base font-semibold text-slate-900">
            逐時 PM2.5 歷史趨勢（AQX_P_13）與 1／3／6h 離散預測
          </h2>
          <p className="mt-0.5 text-xs text-slate-500">
            時間軸為臺灣時間（Asia/Taipei），單位 μg/m³；歷史缺值以空心標記斷開（絕不補 0）。
          </p>
        </div>
        {historyResponse && (
          <div className="flex flex-wrap gap-2 text-xs text-slate-600">
            <span>有效 {historyResponse.quality.ok}/{historyResponse.quality.slots} 小時</span>
            {historyResponse.quality.missing > 0 && (
              <span className="rounded bg-amber-100 px-1.5 py-0.5 font-medium text-amber-900">
                缺值 {historyResponse.quality.missing} 筆（保留 null）
              </span>
            )}
          </div>
        )}
      </div>

      {loading ? (
        <div className="mt-4 h-[270px] animate-pulse rounded-xl bg-slate-100" />
      ) : points.length === 0 || validValues.length === 0 ? (
        <div
          data-testid="chart-empty-state"
          className="mt-4 flex h-[220px] flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 bg-slate-50 px-4 text-center"
        >
          <p className="text-sm font-medium text-slate-700">目前無可繪製之有效 PM2.5 逐時歷史或預測資料</p>
          <p className="mt-1 text-xs text-slate-500">
            資料缺失或來源不可用時保留空白，絕不以 0 填補曲線。
          </p>
        </div>
      ) : (
        <div className="mt-4">
          <div className="overflow-x-auto">
            <svg
              role="img"
              data-testid="pm25-trend-svg"
              aria-label="臺中測站逐時 PM2.5 歷史與未來 1、3、6 小時離散預測圖表"
              viewBox={`0 0 ${width} ${height}`}
              className="h-auto w-full min-w-[540px]"
            >
              {/* 水平網格線與 Y 軸刻度 */}
              {yTicks.map((tv) => {
                const y = scaleY(tv);
                return (
                  <g key={tv}>
                    <line x1={pad.left} y1={y} x2={width - pad.right} y2={y} stroke="#e2e8f0" strokeDasharray="3 3" />
                    <text x={pad.left - 8} y={y + 4} textAnchor="end" className="fill-slate-500 text-[10px]">
                      {tv}
                    </text>
                  </g>
                );
              })}

              {/* 預測起點垂直分隔線 */}
              {showOriginLine && (
                <g>
                  <line
                    x1={scaleX(originMs)}
                    y1={pad.top}
                    x2={scaleX(originMs)}
                    y2={height - pad.bottom}
                    stroke="#64748b"
                    strokeWidth={1.5}
                    strokeDasharray="4 4"
                  />
                  <text
                    x={scaleX(originMs)}
                    y={pad.top - 7}
                    textAnchor="middle"
                    className="fill-slate-600 text-[10px] font-semibold"
                  >
                    預測起點
                  </text>
                </g>
              )}

              {/* 歷史實線（缺值處斷開） */}
              {historySegments.map((d, idx) => (
                <path key={idx} d={d} fill="none" stroke="#334155" strokeWidth={2} />
              ))}

              {/* 離散預測點間僅供視覺導引的虛線（圖例明示不代表 2/4/5h 預測） */}
              {dashedForecastGuide && (
                <path
                  d={dashedForecastGuide}
                  fill="none"
                  stroke="#0284c7"
                  strokeWidth={1.5}
                  strokeDasharray="5 5"
                  opacity={0.65}
                />
              )}

              {/* 逐點資料與誤差棒 */}
              {points.map((p, idx) => {
                const x = scaleX(p.tsMs);
                if (p.kind === "missing") {
                  const yGap = height - pad.bottom - 10;
                  return (
                    <g
                      key={`m-${idx}`}
                      tabIndex={0}
                      onMouseEnter={() => setHoveredIdx(idx)}
                      onFocus={() => setHoveredIdx(idx)}
                      onMouseLeave={() => setHoveredIdx(null)}
                      onBlur={() => setHoveredIdx(null)}
                      className="cursor-pointer focus:outline-none"
                    >
                      <circle cx={x} cy={yGap} r={4} fill="#fff" stroke="#d97706" strokeWidth={2} />
                    </g>
                  );
                }
                const y = scaleY(p.value!);
                if (p.kind === "forecast") {
                  const yTop = p.mae ? scaleY(p.value! + p.mae) : y;
                  const yBot = p.mae ? scaleY(Math.max(0, p.value! - p.mae)) : y;
                  return (
                    <g
                      key={`f-${idx}`}
                      tabIndex={0}
                      onMouseEnter={() => setHoveredIdx(idx)}
                      onFocus={() => setHoveredIdx(idx)}
                      onMouseLeave={() => setHoveredIdx(null)}
                      onBlur={() => setHoveredIdx(null)}
                      className="cursor-pointer focus:outline-none"
                    >
                      {p.mae && (
                        <>
                          <line x1={x} y1={yTop} x2={x} y2={yBot} stroke="#0284c7" strokeWidth={2} opacity={0.55} />
                          <line x1={x - 5} y1={yTop} x2={x + 5} y2={yTop} stroke="#0284c7" strokeWidth={1.5} />
                          <line x1={x - 5} y1={yBot} x2={x + 5} y2={yBot} stroke="#0284c7" strokeWidth={1.5} />
                        </>
                      )}
                      <polygon
                        points={`${x},${y - 6} ${x + 6},${y} ${x},${y + 6} ${x - 6},${y}`}
                        fill="#0284c7"
                        stroke="#ffffff"
                        strokeWidth={1.5}
                      />
                      <text x={x} y={yTop - 6} textAnchor="middle" className="fill-sky-800 text-[10px] font-semibold">
                        +{p.horizon}h
                      </text>
                    </g>
                  );
                }
                return (
                  <circle
                    key={`h-${idx}`}
                    cx={x}
                    cy={y}
                    r={hoveredIdx === idx ? 5 : 3}
                    fill="#334155"
                    stroke="#ffffff"
                    strokeWidth={1}
                    tabIndex={0}
                    onMouseEnter={() => setHoveredIdx(idx)}
                    onFocus={() => setHoveredIdx(idx)}
                    onMouseLeave={() => setHoveredIdx(null)}
                    onBlur={() => setHoveredIdx(null)}
                    className="cursor-pointer focus:outline-none"
                  />
                );
              })}

              {/* X 軸 Asia/Taipei 刻度 */}
              {xTickIndices.map((idx) => {
                const p = points[idx];
                return (
                  <text
                    key={`x-${idx}`}
                    x={scaleX(p.tsMs)}
                    y={height - 14}
                    textAnchor="middle"
                    className="fill-slate-500 text-[10px]"
                  >
                    {formatTaipeiHour(p.iso)}
                  </text>
                );
              })}
            </svg>
          </div>

          {/* 動態焦點資訊列（支援滑鼠與鍵盤聚焦） */}
          <div className="mt-2 min-h-[36px] rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-700">
            {activePoint ? (
              <div className="flex flex-wrap items-center gap-3 tabular-nums">
                <span className="font-semibold text-slate-900">
                  {formatTaipeiDateTime(activePoint.iso)}
                </span>
                {activePoint.kind === "missing" ? (
                  <span className="font-medium text-amber-800">歷史缺值（quality_flag=missing，未補 0）</span>
                ) : activePoint.kind === "forecast" ? (
                  <>
                    <span className="font-semibold text-sky-800">
                      +{activePoint.horizon}h 模型預測：{activePoint.value?.toFixed(1)} μg/m³
                    </span>
                    {activePoint.mae && <span>Validation MAE：±{activePoint.mae.toFixed(2)} μg/m³</span>}
                    <span className="text-slate-500">
                      {activePoint.modelName} ({activePoint.modelVersion})
                    </span>
                  </>
                ) : (
                  <span>歷史觀測 PM2.5：{activePoint.value?.toFixed(1)} μg/m³（AQX_P_13）</span>
                )}
              </div>
            ) : (
              <span className="text-slate-500">
                將游標移至或以鍵盤聚焦任一圓點／菱形可檢視該小時精確數值、單位與模型誤差參考。
              </span>
            )}
          </div>

          {/* 明確圖例與反插值聲明 */}
          <div
            data-testid="chart-legend"
            className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-1.5 text-[11px] text-slate-600"
          >
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block h-2.5 w-2.5 rounded-full bg-slate-700" />
              歷史逐時 PM2.5（AQX_P_13）
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block h-2.5 w-2.5 rounded-full border-2 border-amber-600 bg-white" />
              歷史缺值（null，不補 0）
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block h-2.5 w-2.5 rotate-45 bg-sky-600" />
              W3 離散 1／3／6h 預測點（含 ±Validation MAE 參考）
            </span>
            <span className="text-slate-500">
              ※ 虛線僅作視覺連接，不代表模型對未採樣之 2h／4h／5h 時刻的真實濃度預測。
            </span>
          </div>
        </div>
      )}
    </section>
  );
}
