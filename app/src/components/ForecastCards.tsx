"use client";

import React from "react";
import { AlertTriangle, Cpu } from "lucide-react";
import type { DataMode, ForecastResponse } from "@/types/api";
import { formatTaipeiDateTime } from "@/lib/format";

const MODEL_NOT_DEPLOYED_REASONS = new Set([
  "model_bundle_missing",
  "ml_runtime_not_installed",
  "model_manifest_sha256_required",
  "model_manifest_sha256_invalid_format",
  "model_parent_manifest_sha256_invalid_format",
  "model_bundle_untrusted",
  "model_bundle_incomplete_taichung6",
  "model_runtime_incompatible",
  "missing_model",
]);

const DATA_FRESHNESS_OR_HISTORY_REASONS = new Set([
  "stale_observations",
  "insufficient_history",
  "no_recent_valid_observations",
  "pm25_history_unavailable",
  "invalid_observations",
  "contract_validation_failed",
  "hourly_store_unavailable",
  "hourly_store_connection_failed",
]);

interface ForecastCardsProps {
  forecastResponse: ForecastResponse | null;
  loading: boolean;
  mode?: DataMode;
  moenvReady?: boolean;
  modelBundleReady?: boolean;
  liveMonitoringOk?: boolean;
}

export function getForecastUnavailableHeading(params: {
  isLive: boolean;
  moenvReady?: boolean;
  modelBundleReady?: boolean;
  liveMonitoringOk?: boolean;
  reason: string;
}): string {
  const { isLive, moenvReady, modelBundleReady, liveMonitoringOk, reason } = params;
  const reasonLabel = reason || "unavailable";

  // 1) 模型已載入（modelBundleReady=true）且非模型缺失原因：絕不可誤報「真實 ML 預測仍未部署」
  if (modelBundleReady === true && !MODEL_NOT_DEPLOYED_REASONS.has(reason)) {
    if (DATA_FRESHNESS_OR_HISTORY_REASONS.has(reason)) {
      return `模型已載入，但資料過期或歷史觀測不足，目前預測不可用（${reasonLabel}）`;
    }
    return `模型已載入，但目前預測不可用（${reasonLabel}）`;
  }

  // 2) Live 模式且明確模型未就緒（modelBundleReady=false 或回傳模型缺失／未鎖定錯誤碼）
  const explicitlyModelMissing =
    modelBundleReady === false || MODEL_NOT_DEPLOYED_REASONS.has(reason);
  if (isLive && explicitlyModelMissing && !DATA_FRESHNESS_OR_HISTORY_REASONS.has(reason)) {
    if (liveMonitoringOk === true || (liveMonitoringOk === undefined && moenvReady === true)) {
      return `官方監測正常、真實 ML 預測仍未部署（${reasonLabel}）`;
    }
    return `真實 ML 預測仍未部署（${reasonLabel}）`;
  }

  // 3) 其他一般資料過期或暫時性失敗
  if (DATA_FRESHNESS_OR_HISTORY_REASONS.has(reason)) {
    return `近期逐時資料過期或不足，目前無法產出 1／3／6h PM2.5 預測（${reasonLabel}）`;
  }
  return `目前無法產出 1／3／6h PM2.5 模型預測（${reasonLabel}）`;
}

export function ForecastCards({
  forecastResponse,
  loading,
  mode,
  moenvReady,
  modelBundleReady,
  liveMonitoringOk,
}: ForecastCardsProps) {
  const forecasts = forecastResponse?.forecasts ?? [];
  const isUnavailable = !forecastResponse || forecastResponse.status === "unavailable" || forecasts.length === 0;
  const isLive = mode === "live" || forecastResponse?.data_mode === "live";
  const reason = forecastResponse?.reason || "";
  const unavailableHeading = getForecastUnavailableHeading({
    isLive,
    moenvReady,
    modelBundleReady,
    liveMonitoringOk,
    reason,
  });
  const defaultLimitation =
    modelBundleReady === true
      ? "模型已載入，但因資料過期、歷史不足或暫時性推論異常無法輸出預測；絕不以合成資料、當下／歷史濃度或 LLM 補造未來預測值。"
      : "模型封包尚未載入或歷史資料不足，絕不以合成資料、當下／歷史濃度或 LLM 補造未來預測值。";

  return (
    <section
      aria-labelledby="forecast-cards-heading"
      className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-6"
    >
      <div className="flex flex-col gap-1 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <span className="inline-flex items-center gap-1 rounded-md bg-sky-50 px-2 py-0.5 text-[11px] font-semibold text-sky-800">
            <Cpu className="h-3 w-3" aria-hidden="true" />
            W3 機器學習預測 · 測站逐時 PM2.5（非官方未來 AQI）
          </span>
          <h2 id="forecast-cards-heading" className="mt-1.5 text-base font-semibold text-slate-900">
            未來 1／3／6 小時離散預測
          </h2>
        </div>
        {forecastResponse?.origin_at_utc && (
          <span className="tabular-nums text-xs text-slate-500">
            預測起點：{formatTaipeiDateTime(forecastResponse.origin_at_utc)}
          </span>
        )}
      </div>

      {loading ? (
        <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
          {[1, 3, 6].map((h) => (
            <div key={h} className="h-28 animate-pulse rounded-xl bg-slate-100" />
          ))}
        </div>
      ) : isUnavailable ? (
        <div
          role="alert"
          data-testid="forecast-unavailable-state"
          className="mt-4 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-950"
        >
          <div className="flex items-center gap-2 font-semibold">
            <AlertTriangle className="h-4 w-4 text-amber-700" aria-hidden="true" />
            <span>{unavailableHeading}</span>
          </div>
          <ul className="mt-2 list-disc space-y-1 pl-4">
            {(forecastResponse?.limitations?.length ? forecastResponse.limitations : [defaultLimitation]).map(
              (lim, i) => (
                <li key={i}>{lim}</li>
              ),
            )}
          </ul>
        </div>
      ) : (
        <div className="mt-4 space-y-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            {forecasts.map((fc) => (
              <div
                key={fc.horizon_hours}
                data-testid={`forecast-card-${fc.horizon_hours}h`}
                className="rounded-xl border border-slate-200 bg-slate-50/70 p-4"
              >
                <div className="flex items-center justify-between">
                  <span className="rounded-full bg-sky-100 px-2.5 py-0.5 text-xs font-semibold text-sky-900">
                    +{fc.horizon_hours} 小時
                  </span>
                  <span className="text-[11px] font-medium text-slate-500">{fc.model_name}</span>
                </div>
                <div className="mt-2.5 flex items-baseline gap-1.5">
                  <span className="tabular-nums text-2xl font-bold text-slate-900">
                    {fc.pm25_ug_m3.toFixed(1)}
                  </span>
                  <span className="text-xs font-medium text-slate-500">μg/m³</span>
                </div>
                <p className="mt-1 tabular-nums text-[11px] text-slate-600">
                  目標：{formatTaipeiDateTime(fc.target_at)}
                </p>
                <div className="mt-2 flex flex-wrap items-center gap-2 border-t border-slate-200/80 pt-2 text-[11px] text-slate-500">
                  <span>
                    Validation MAE：
                    {fc.error_reference?.mae_ug_m3 != null
                      ? `±${fc.error_reference.mae_ug_m3.toFixed(2)} μg/m³`
                      : "未提供"}
                  </span>
                  <span>·</span>
                  <span>版本：{fc.model_version}</span>
                </div>
                {fc.freshness_warning && (
                  <p className="mt-2 rounded bg-amber-100 px-2 py-1 text-[11px] text-amber-900">
                    {fc.freshness_warning}
                  </p>
                )}
              </div>
            ))}
          </div>
          <p className="text-[11px] leading-relaxed text-slate-500">
            說明：模型僅驗證 1／3／6h 離散時點，不內插 2／4／5h 亦不外插超過 6h；Validation MAE 為離線驗證參考誤差，非經校準之統計預測區間。
          </p>
        </div>
      )}
    </section>
  );
}
