"use client";

import React, { useState } from "react";
import { Bot, ChevronDown, ChevronUp, ExternalLink, Send, ShieldCheck } from "lucide-react";
import type { AgentQueryResponse, DataMode, DemoScenario, PopulationGroup } from "@/types/api";
import { postAgentQuery } from "@/lib/api";

interface AgentQueryPanelProps {
  stationId: string;
  stationName: string;
  populationGroup: PopulationGroup;
  mode: DataMode;
  scenario: DemoScenario;
}

const EXAMPLE_PROMPTS = [
  "2 小時後慢跑 40 分鐘，目前適合嗎？",
  "比較未來 1h 與 3h 哪個時段較值得考慮？",
  "請問明天早上 8 點適合去慢跑嗎？",
  "請問騎車 1 小時的實際吸入劑量是多少？",
];

export function AgentQueryPanel({
  stationId,
  stationName,
  populationGroup,
  mode,
  scenario,
}: AgentQueryPanelProps) {
  const [queryText, setQueryText] = useState("2 小時後慢跑 40 分鐘，目前適合嗎？");
  const [submitting, setSubmitting] = useState(false);
  const [response, setResponse] = useState<AgentQueryResponse | null>(null);
  const [responseContextKey, setResponseContextKey] = useState<string>("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [showTrace, setShowTrace] = useState(false);

  const reqSeqRef = React.useRef<number>(0);
  const abortRef = React.useRef<AbortController | null>(null);
  const currentContextKey = `${mode}|${scenario}|${stationId}|${populationGroup}`;

  React.useEffect(() => {
    // 切換測站／模式／情境／族群時，立即中止舊 Agent 查詢並清空前一情境回覆，防止跨模式／跨站污染
    abortRef.current?.abort();
    abortRef.current = null;
    reqSeqRef.current += 1;
    setSubmitting(false);
    setResponse(null);
    setResponseContextKey("");
    setErrorMsg(null);
    setShowTrace(false);
    return () => {
      abortRef.current?.abort();
    };
  }, [currentContextKey]);

  const runQuery = async (textToRun: string) => {
    const trimmed = textToRun.trim();
    if (!trimmed) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const seq = ++reqSeqRef.current;
    const capturedContextKey = currentContextKey;

    setSubmitting(true);
    setErrorMsg(null);
    const res = await postAgentQuery(
      {
        query_text: trimmed,
        station_id: stationId,
        city: "臺中市",
        activity_type: "jogging",
        population_group: populationGroup,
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
      const respStation = res.data.official_aqi?.station_id;
      if (respStation && respStation !== stationId) {
        setErrorMsg("後端回覆之測站與目前選取測站不一致，已拒絕顯示。");
        return;
      }
      setResponse(res.data);
      setResponseContextKey(capturedContextKey);
    } else {
      setErrorMsg(res.errorMessage || "Agent 查詢失敗。");
    }
  };

  const safeResponse = responseContextKey === currentContextKey ? response : null;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void runQuery(queryText);
  };

  return (
    <section
      aria-labelledby="agent-panel-heading"
      className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-6"
    >
      <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <span className="inline-flex items-center gap-1 rounded-md bg-indigo-50 px-2 py-0.5 text-[11px] font-semibold text-indigo-800">
            <Bot className="h-3 w-3" aria-hidden="true" />
            W4 受控 Domain Agent · 8 項白名單工具 + 確定性 verify_output
          </span>
          <h2 id="agent-panel-heading" className="mt-1.5 text-base font-semibold text-slate-900">
            自然語言情境決策查詢
          </h2>
          <p className="mt-0.5 text-xs text-slate-500">
            目前測站：{stationName}（ID {stationId}）· 族群：{populationGroup === "sensitive" ? "敏感族群" : populationGroup === "general" ? "一般民眾" : "未指定"}。所有數字皆由後端驗證工具產出，拒絕醫療診斷與道路導航。
          </p>
        </div>
      </div>

      {/* 範例提問快捷按鈕 */}
      <div className="mt-3 flex flex-wrap gap-2">
        {EXAMPLE_PROMPTS.map((prompt) => (
          <button
            key={prompt}
            type="button"
            onClick={() => {
              setQueryText(prompt);
              void runQuery(prompt);
            }}
            className="rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-xs text-slate-700 transition hover:border-indigo-300 hover:bg-indigo-50 hover:text-indigo-900"
          >
            {prompt}
          </button>
        ))}
      </div>

      <form onSubmit={handleSubmit} className="mt-3 flex flex-col gap-2 sm:flex-row">
        <input
          type="text"
          value={queryText}
          onChange={(e) => setQueryText(e.target.value)}
          aria-label="輸入空氣品質與戶外活動查詢問題"
          placeholder="例如：2 小時後想慢跑 40 分鐘，哪個時段較值得考慮？"
          className="flex-1 rounded-xl border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-100"
        />
        <button
          type="submit"
          disabled={submitting}
          data-testid="agent-submit-btn"
          className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-indigo-600 px-5 py-2.5 text-sm font-semibold text-white transition hover:bg-indigo-700 disabled:opacity-50"
        >
          <Send className="h-4 w-4" aria-hidden="true" />
          {submitting ? "分析中…" : "送出查詢"}
        </button>
      </form>

      {errorMsg && (
        <div role="alert" className="mt-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
          {errorMsg}
        </div>
      )}

      {safeResponse && (
        <div data-testid="agent-response-card" className="mt-5 space-y-4 rounded-xl border border-slate-200 bg-slate-50/70 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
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
              <span className="rounded-full border border-indigo-200 bg-white px-2.5 py-0.5 text-xs font-medium text-indigo-800">
                Planner：{safeResponse.planner_mode === "rule_only" ? "Rule-only（確定性規則編排）" : safeResponse.planner_mode}
              </span>
              <span className="inline-flex items-center gap-1 text-xs font-medium text-slate-600">
                <ShieldCheck className="h-3.5 w-3.5 text-teal-600" aria-hidden="true" />
                verify_output：{safeResponse.verification.passed ? "通過" : "已攔截降級"}
              </span>
            </div>
            <span className="tabular-nums text-[11px] text-slate-500">trace_id：{safeResponse.trace_id}</span>
          </div>

          {safeResponse.recommendation && (
            <div className="rounded-xl border border-slate-200 bg-white p-3.5 text-sm leading-relaxed text-slate-800">
              {safeResponse.recommendation}
            </div>
          )}

          {safeResponse.clarification_prompts && safeResponse.clarification_prompts.length > 0 && (
            <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-950">
              <p className="font-semibold">需要補充條件：</p>
              <ul className="mt-1 list-disc space-y-0.5 pl-4">
                {safeResponse.clarification_prompts.map((p, i) => (
                  <li key={i}>{p}</li>
                ))}
              </ul>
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

          {/* 官方來源引用卡 */}
          {safeResponse.sources && safeResponse.sources.length > 0 && (
            <div className="flex flex-wrap items-center gap-2 text-xs">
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

          {/* 可展開之去敏 Tool Trace */}
          {safeResponse.tool_trace && safeResponse.tool_trace.length > 0 && (
            <div>
              <button
                type="button"
                onClick={() => setShowTrace((v) => !v)}
                className="inline-flex items-center gap-1 text-xs font-medium text-slate-600 hover:text-slate-900"
              >
                {showTrace ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                {showTrace ? "收合去敏 Tool Trace" : `展開去敏 Tool Trace（共 ${safeResponse.tool_trace.length} 步）`}
              </button>
              {showTrace && (
                <div className="mt-2 overflow-x-auto rounded-lg border border-slate-200 bg-white p-2">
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
      )}
    </section>
  );
}
