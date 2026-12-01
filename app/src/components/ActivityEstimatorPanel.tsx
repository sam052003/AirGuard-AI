"use client";

import React, { useState } from "react";
import { Activity, AlertTriangle, CheckCircle2, Scale } from "lucide-react";
import type { ActivityEstimateResponse, DataMode, DemoScenario, PopulationGroup } from "@/types/api";
import { postActivityEstimate } from "@/lib/api";
import { formatTaipeiDateTime } from "@/lib/format";

interface ActivityEstimatorPanelProps {
  stationId: string;
  populationGroup: PopulationGroup;
  mode: DataMode;
  scenario: DemoScenario;
  initialResult: ActivityEstimateResponse | null;
}

const HORIZON_OPTIONS = [1, 3, 6] as const;

export function ActivityEstimatorPanel({
  stationId,
  populationGroup,
  mode,
  scenario,
  initialResult,
}: ActivityEstimatorPanelProps) {
  const [activityType, setActivityType] = useState("jogging");
  const [selectedHorizons, setSelectedHorizons] = useState<number[]>([1, 3]);
  const [durationHours, setDurationHours] = useState<number>(1.0);
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<ActivityEstimateResponse | null>(initialResult);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const reqSeqRef = React.useRef<number>(0);
  const abortRef = React.useRef<AbortController | null>(null);

  const matchesContext = React.useCallback(
    (data: ActivityEstimateResponse | null): ActivityEstimateResponse | null => {
      if (!data) return null;
      const expectSynthetic = mode === "synthetic_demo";
      if (
        data.data_mode !== mode ||
        Boolean(data.is_synthetic) !== expectSynthetic ||
        data.station_id !== stationId
      ) {
        return null;
      }
      return data;
    },
    [mode, stationId],
  );

  React.useEffect(() => {
    // 切換測站／模式／情境／族群時，立即中止舊的手動估算請求並清空過期結果
    abortRef.current?.abort();
    abortRef.current = null;
    reqSeqRef.current += 1;
    setSubmitting(false);
    setResult(matchesContext(initialResult));
    setErrorMsg(null);
    return () => {
      abortRef.current?.abort();
    };
  }, [initialResult, stationId, mode, scenario, populationGroup, matchesContext]);

  const toggleHorizon = (h: number) => {
    setSelectedHorizons((prev) =>
      prev.includes(h) ? (prev.length > 1 ? prev.filter((x) => x !== h) : prev) : [...prev, h].sort((a, b) => a - b),
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const seq = ++reqSeqRef.current;

    const reqMode = mode;
    const reqStation = stationId;

    setSubmitting(true);
    setErrorMsg(null);
    const res = await postActivityEstimate(
      {
        station_id: reqStation,
        activity_type: activityType,
        population_group: populationGroup,
        candidate_horizons: selectedHorizons,
        duration_hours: durationHours,
        mode: reqMode,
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
      const expectSynthetic = reqMode === "synthetic_demo";
      if (
        res.data.data_mode !== reqMode ||
        Boolean(res.data.is_synthetic) !== expectSynthetic ||
        res.data.station_id !== reqStation
      ) {
        setErrorMsg("後端回覆之模式或測站與目前畫面不一致，已拒絕寫入。");
        return;
      }
      setResult(res.data);
    } else {
      setErrorMsg(res.errorMessage || "活動估算請求失敗。");
    }
  };

  const safeResult = matchesContext(result);
  const winComp = safeResult?.window_comparison ?? null;
  const exp = safeResult?.exposure_estimate ?? null;

  return (
    <section
      aria-labelledby="activity-estimator-heading"
      className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-6"
    >
      <div>
        <span className="inline-flex items-center gap-1 rounded-md bg-teal-50 px-2 py-0.5 text-[11px] font-semibold text-teal-800">
          <Scale className="h-3 w-3" aria-hidden="true" />
          FR-06 候選時段保守比較 · FR-08 測站尺度濃度×時長估算
        </span>
        <h2 id="activity-estimator-heading" className="mt-1.5 text-base font-semibold text-slate-900">
          6 小時內活動比較與暴露估算指數
        </h2>
        <p className="mt-0.5 text-xs text-slate-500">
          僅使用同測站已驗證之 1／3／6h 離散預測；不插值 2／4／5h、不將缺值補 0，且不等於個人真實吸入劑量。
        </p>
      </div>

      <form onSubmit={handleSubmit} className="mt-4 grid grid-cols-1 gap-4 rounded-xl border border-slate-200 bg-slate-50/80 p-4 sm:grid-cols-4">
        <label className="flex flex-col gap-1 text-xs">
          <span className="font-medium text-slate-700">活動類型（僅作紀錄）</span>
          <select
            value={activityType}
            onChange={(e) => setActivityType(e.target.value)}
            className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-sm text-slate-800"
          >
            <option value="jogging">慢跑</option>
            <option value="cycling">騎車</option>
            <option value="brisk_walking">快走</option>
            <option value="walking">散步</option>
          </select>
        </label>

        <fieldset className="flex flex-col gap-1 text-xs">
          <legend className="font-medium text-slate-700">候選起點（僅支援 1／3／6h）</legend>
          <div className="mt-0.5 flex items-center gap-2">
            {HORIZON_OPTIONS.map((h) => {
              const checked = selectedHorizons.includes(h);
              return (
                <label
                  key={h}
                  className={`inline-flex cursor-pointer items-center gap-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium ${
                    checked
                      ? "border-sky-500 bg-sky-50 text-sky-900"
                      : "border-slate-300 bg-white text-slate-600"
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => toggleHorizon(h)}
                    className="sr-only"
                  />
                  +{h}h
                </label>
              );
            })}
          </div>
        </fieldset>

        <label className="flex flex-col gap-1 text-xs">
          <span className="font-medium text-slate-700">活動時長（小時）</span>
          <select
            aria-label="活動時長"
            value={durationHours}
            onChange={(e) => setDurationHours(Number(e.target.value))}
            className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-sm text-slate-800"
          >
            <option value={0.5}>0.5 小時（30 分鐘）</option>
            <option value={1}>1.0 小時（60 分鐘）</option>
            <option value={2}>2.0 小時（將顯示未覆蓋中間時段）</option>
          </select>
        </label>

        <div className="flex items-end">
          <button
            type="submit"
            disabled={submitting}
            data-testid="activity-submit-btn"
            className="w-full rounded-xl bg-slate-900 px-4 py-2 text-sm font-semibold text-white transition hover:bg-slate-800 disabled:opacity-50"
          >
            {submitting ? "計算中…" : "重新比較與估算"}
          </button>
        </div>
      </form>

      {errorMsg && (
        <div role="alert" className="mt-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
          {errorMsg}
        </div>
      )}

      {safeResult && (
        <div className="mt-5 grid grid-cols-1 gap-4 lg:grid-cols-2">
          {/* 左側：保守時段比較 */}
          <div className="rounded-xl border border-slate-200 p-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-slate-900">候選時段比較（保守啟發式）</h3>
              <span
                data-testid="activity-status-badge"
                className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                  safeResult.status === "ok"
                    ? "bg-emerald-50 text-emerald-800"
                    : safeResult.status === "partial"
                      ? "bg-amber-50 text-amber-900"
                      : "bg-rose-50 text-rose-800"
                }`}
              >
                狀態：{safeResult.status}
              </span>
            </div>

            {safeResult.status === "needs_input" || safeResult.status === "out_of_horizon" ? (
              <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-950">
                {(safeResult.limitations || []).map((lim, i) => (
                  <p key={i}>{lim}</p>
                ))}
              </div>
            ) : winComp ? (
              <div className="mt-3 space-y-3">
                {winComp.ranking_reliable && winComp.preferred_horizon_hours != null ? (
                  <div className="flex items-start gap-2 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-950">
                    <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700" aria-hidden="true" />
                    <div>
                      <p className="font-semibold">
                        相對較低濃度參考時點：+{winComp.preferred_horizon_hours} 小時
                      </p>
                      {winComp.difference_ug_m3 != null && winComp.uncertainty_threshold_mae_ug_m3 != null && (
                        <p className="mt-0.5 text-emerald-900">
                          濃度差 {winComp.difference_ug_m3.toFixed(1)} μg/m³ 大於保守 MAE 門檻（{winComp.uncertainty_threshold_mae_ug_m3.toFixed(2)} μg/m³）；僅供測站尺度參考，非健康安全保證。
                        </p>
                      )}
                    </div>
                  </div>
                ) : (
                  <div
                    data-testid="ranking-unreliable-banner"
                    className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-950"
                  >
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
                    <div>
                      <p className="font-semibold">不強制選出「最佳時段」（{winComp.reason || "partial"}）</p>
                      <p className="mt-0.5">
                        {winComp.limitations?.[0] || "候選時段差異落於誤差範圍內或缺少中間小時證據，依保守原則不硬排最佳時段。"}
                      </p>
                    </div>
                  </div>
                )}

                <div className="space-y-1.5">
                  {winComp.windows.map((w) => (
                    <div
                      key={w.horizon_hours}
                      className="flex items-center justify-between rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs"
                    >
                      <div>
                        <span className="font-semibold text-slate-900">+{w.horizon_hours}h</span>
                        <span className="ml-2 tabular-nums text-slate-500">
                          {formatTaipeiDateTime(w.target_at)}
                        </span>
                      </div>
                      <div className="tabular-nums text-right">
                        <span className="font-semibold text-slate-900">
                          {w.predicted_pm25_ug_m3.toFixed(1)} μg/m³
                        </span>
                        {w.mae_ug_m3 != null && (
                          <span className="ml-2 text-[11px] text-slate-500">MAE ±{w.mae_ug_m3.toFixed(2)}</span>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <p className="mt-3 text-xs text-slate-500">無可用模型預測資料進行時段比較。</p>
            )}
          </div>

          {/* 右側：測站尺度濃度×時間估算（FR-08） */}
          <div className="rounded-xl border border-slate-200 p-4">
            <div className="flex items-center justify-between">
              <h3 className="inline-flex items-center gap-1.5 text-sm font-semibold text-slate-900">
                <Activity className="h-4 w-4 text-teal-700" aria-hidden="true" />
                測站尺度濃度×時間估算
              </h3>
              <span className="rounded bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-700">
                非個人吸入劑量
              </span>
            </div>

            {exp ? (
              <div className="mt-3 space-y-3">
                <div className="flex items-baseline justify-between rounded-lg bg-slate-50 p-3">
                  <div>
                    <p className="text-[11px] text-slate-500">估算暴露指數（Σ C × Δt）</p>
                    <div className="mt-0.5 flex items-baseline gap-1.5">
                      <span
                        data-testid="exposure-index-value"
                        className="tabular-nums text-2xl font-bold text-slate-900"
                      >
                        {exp.exposure_index_ug_h_m3 != null ? exp.exposure_index_ug_h_m3.toFixed(2) : "無法計算"}
                      </span>
                      <span className="text-xs font-medium text-slate-600">{exp.unit}</span>
                    </div>
                  </div>
                  <div className="text-right text-xs">
                    <p className="text-slate-500">資料覆蓋率</p>
                    <p data-testid="exposure-coverage" className="tabular-nums font-bold text-slate-900">
                      {(exp.coverage_ratio * 100).toFixed(0)}%（{exp.covered_duration_h}h / {exp.total_duration_h}h）
                    </p>
                  </div>
                </div>

                {/* 覆蓋率進度條 */}
                <div className="h-2 w-full overflow-hidden rounded-full bg-slate-200" aria-hidden="true">
                  <div
                    className={`h-full rounded-full ${
                      exp.coverage_ratio >= 1 ? "bg-teal-600" : exp.coverage_ratio > 0 ? "bg-amber-500" : "bg-rose-500"
                    }`}
                    style={{ width: `${Math.round(exp.coverage_ratio * 100)}%` }}
                  />
                </div>

                {/* 分段計算明細表 */}
                {exp.segments && exp.segments.length > 0 && (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-[11px]">
                      <thead>
                        <tr className="border-b border-slate-200 text-slate-500">
                          <th className="py-1.5 pr-2 font-medium">區間</th>
                          <th className="py-1.5 pr-2 font-medium">濃度</th>
                          <th className="py-1.5 pr-2 font-medium">時長</th>
                          <th className="py-1.5 font-medium">來源</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100 tabular-nums">
                        {exp.segments.map((seg, idx) => (
                          <tr key={idx}>
                            <td className="py-1.5 pr-2 text-slate-800">{seg.segment_label || `段落 ${idx + 1}`}</td>
                            <td className="py-1.5 pr-2 font-medium text-slate-900">
                              {seg.concentration_ug_m3 != null ? `${seg.concentration_ug_m3.toFixed(1)} μg/m³` : "缺值（未補 0）"}
                            </td>
                            <td className="py-1.5 pr-2 text-slate-700">{seg.duration_h}h</td>
                            <td className="py-1.5 text-slate-500">{seg.concentration_source}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                <p className="text-[11px] leading-relaxed text-slate-500">
                  此指標僅為測站尺度濃度×時長乘積，未含個人呼吸率、室內外滲透率或道路微環境誤差，絕非個人真實吸入劑量或 WHO 安全額度。
                </p>
              </div>
            ) : (
              <p className="mt-3 text-xs text-slate-500">請選擇完整活動條件後點擊「重新比較與估算」。</p>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
