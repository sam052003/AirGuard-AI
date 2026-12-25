"""W4｜AirGuardAgent 總編排器：串接查詢解析、Planner、白名單工具、官方規則、安全降級與輸出檢核。

對應 DESIGN.md Algorithm 1 與 docs/schemas/report.schema.json：
- 嚴格區分官方 AQI（AQX_P_432）、官方活動指引（2025-01-01 版次）、W3 模型預測 PM2.5（1/3/6h）與濃度×時長估算。
- 任何回覆在回傳前強制執行確定性 `verify_output`，檢查來源 URL、數字接地、時距、發布時間完整性與禁止宣稱。
- LLM 失效／無金鑰／逾時／試圖呼叫非白名單工具時安全降級並留下可稽核之去敏 trace_id。
"""
from __future__ import annotations

import inspect
import time
import uuid
from datetime import datetime
from typing import Any, Mapping

from ..moenv import TW, UTC, DataError, _timestamp
from .adapters import DataToolProvider
from .domain_rules import (
    DEFAULT_MAX_AQI_AGE_HOURS,
    OFFICIAL_AQI_SOURCE_ID,
    OFFICIAL_AQI_SOURCE_URL,
    RULE_VERSION,
)
from .planners import AgentPlanner, LLMUnavailableError, RuleOnlyPlanner, interpret_query
from .tools import (
    DEFAULT_MAX_TOOL_CALLS,
    DEFAULT_PLANNER_EXECUTOR,
    DEFAULT_REQUEST_TIMEOUT_SEC,
    DEFAULT_TOOL_EXECUTOR,
    DEFAULT_TOOL_TIMEOUT_SEC,
    BoundedTimeoutExecutor,
    ToolRegistry,
    _ToolWorkerPoolExhaustedError,
    is_trusted_official_url,
    redact_sensitive_text,
)

OFFICIAL_FORECAST_REFERENCE_URL = "https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx"


class AirGuardAgent:
    """AirGuard AI W4 受控 Domain Agent 編排器。"""

    def __init__(
        self,
        provider: DataToolProvider,
        *,
        planner: AgentPlanner | None = None,
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
        timeout_sec: float = DEFAULT_TOOL_TIMEOUT_SEC,
        request_timeout_sec: float | None = None,
        max_aqi_age_hours: int = DEFAULT_MAX_AQI_AGE_HOURS,
        tool_executor: BoundedTimeoutExecutor | None = None,
        planner_executor: BoundedTimeoutExecutor | None = None,
    ) -> None:
        self._provider = provider
        self._planner: AgentPlanner = planner or RuleOnlyPlanner()
        self._max_tool_calls = max_tool_calls
        self._timeout_sec = timeout_sec
        self._request_timeout_sec = request_timeout_sec
        self._max_aqi_age_hours = max_aqi_age_hours
        self._tool_executor = tool_executor or DEFAULT_TOOL_EXECUTOR
        self._planner_executor = planner_executor or DEFAULT_PLANNER_EXECUTOR

    def _invoke_planner_step(
        self,
        *,
        interpreted: Mapping[str, Any],
        state: Mapping[str, Any],
        tool_schemas: list[dict[str, Any]],
        remaining_sec: float,
        label: str,
    ) -> dict[str, Any]:
        """在整體請求 deadline 約束下呼叫 Planner（非確定性或自訂 Planner 一律經跨請求有界執行器隔離）。"""
        def _call() -> dict[str, Any]:
            kwargs: dict[str, Any] = {
                "interpreted": interpreted,
                "state": state,
                "tool_schemas": tool_schemas,
            }
            try:
                sig = inspect.signature(self._planner.next_action)
                if "timeout_sec" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    kwargs["timeout_sec"] = remaining_sec
            except (TypeError, ValueError):
                pass
            return self._planner.next_action(**kwargs)

        # 純確定性 RuleOnlyPlanner 無 I/O 且 <1ms，直接同步執行；所有 LLM 或自訂 Planner 強制受 wall-clock deadline 保護
        if type(self._planner) is RuleOnlyPlanner:
            return _call()
        return self._planner_executor.run_with_deadline(
            _call,
            timeout_sec=remaining_sec,
            label=label,
        )

    def run(
        self,
        request: Mapping[str, Any],
        *,
        trace_id: str | None = None,
        forecast_origin_utc: datetime | str | None = None,
    ) -> dict[str, Any]:
        """執行單次查詢，回傳嚴格符合 `docs/schemas/report.schema.json` 的結構化回覆。"""
        tid = redact_sensitive_text(str(trace_id)[:64]) if trace_id else f"ag-{uuid.uuid4().hex[:12]}"
        generated_at = datetime.now(UTC).isoformat()
        effective_request_timeout = (
            float(self._request_timeout_sec)
            if self._request_timeout_sec is not None
            else max(DEFAULT_REQUEST_TIMEOUT_SEC, float(self._timeout_sec))
        )
        request_deadline = time.monotonic() + effective_request_timeout

        try:
            interpreted = interpret_query(request)
        except (ValueError, Exception) as exc:
            return {
                "status": "needs_input",
                "planner_mode": self._planner.mode,
                "interpreted_request": {"raw_error": redact_sensitive_text(str(exc))},
                "official_aqi": None,
                "official_guidance": None,
                "forecasts": [],
                "considered_windows": [],
                "exposure_estimate": None,
                "recommendation": None,
                "clarification_prompts": ["請提供完整的查詢文字、族群條件（general/sensitive/unspecified）與 Asia/Taipei 時區。"],
                "sources": [],
                "limitations": [f"請求欄位未通過契約驗證：{redact_sensitive_text(str(exc))}"],
                "tool_trace": [],
                "verification": {"passed": True, "checks_run": ["request_validation"], "violations": [], "downgraded_from": None},
                "generated_at": generated_at,
                "trace_id": tid,
            }

        registry = ToolRegistry(
            self._provider,
            max_tool_calls=self._max_tool_calls,
            timeout_sec=self._timeout_sec,
            request_timeout_sec=effective_request_timeout,
            request_deadline=request_deadline,
            executor=self._tool_executor,
            request_as_of_utc=interpreted["as_of_utc"],
            request_forecast_origin_utc=forecast_origin_utc,
            request_population_group=interpreted["population_group"],
            max_aqi_age_hours=self._max_aqi_age_hours,
            trace_id=tid,
        )
        if forecast_origin_utc is not None:
            interpreted["forecast_origin_utc"] = registry._request_forecast_origin_utc.isoformat()
        tool_schemas = registry.get_tool_schemas()

        state: dict[str, Any] = {
            "stations_checked": False,
            "resolved_station_id": None,
            "resolved_station_name": None,
            "aqi_fetched": False,
            "aqi_result": None,
            "guidance_fetched": False,
            "guidance_result": None,
            "history_fetched": False,
            "history_result": None,
            "forecast_fetched": False,
            "forecast_result": None,
            "windows_compared": False,
            "windows_result": None,
            "exposure_estimated": False,
            "exposure_result": None,
            "early_stop_status": None,
            "clarification_prompts": [],
            "limitations": [],
            "sources": [],
            "llm_failed_reason": None,
            "request_timed_out": False,
            "rejected_tool_attempts": [],
        }

        if interpreted["prompt_injection_detected"]:
            state["limitations"].append(
                "偵測到查詢文字包含試圖覆寫安全規則之指令，已拒絕越權要求並強制依白名單工具與官方規則處理。"
            )

        # 前置時間與超時距檢查（仍可先檢查測站以利明確回覆）
        if interpreted["time_contradiction"]:
            state["early_stop_status"] = "needs_input"
            state["clarification_prompts"].append("查詢中的日期與台灣時間（Asia/Taipei）存在矛盾，請確認正確起迄日期與時間。")
            state["limitations"].append("時間與時區條件矛盾，依安全原則不默默移動日期。")
        elif interpreted["vague_time"]:
            state["early_stop_status"] = "needs_input"
            state["clarification_prompts"].append("您提供的時段（「晚上」等）較模糊，請明確指定未來 1、3 或 6 小時內的起迄時間。")
            state["limitations"].append("模糊時段無法對應確定預測起點，不任意臆測。")
        elif interpreted["out_of_horizon_reasons"]:
            state["early_stop_status"] = "out_of_horizon"
            state["limitations"].extend(interpreted["out_of_horizon_reasons"])
            state["limitations"].append(
                "如需隔日或超過 6 小時之大尺度空氣品質背景參考，請查詢環境部空氣品質監測網官方預報（與本系統測站級 1／3／6h PM2.5 模型尺度不同，不可混用）。"
            )

        # 受控 Planner 工具呼叫迴圈（全程與工具共用同一 request_deadline；保留最後 1 次額度給強制 verify_output）
        max_planner_steps = max(1, self._max_tool_calls - 1)
        for step_num in range(1, max_planner_steps + 1):
            remaining_req = request_deadline - time.monotonic()
            if remaining_req <= 0.0:
                state["request_timed_out"] = True
                state["limitations"].append("整體請求已超過時間上限（request_timeout），中止後續規劃與工具呼叫。")
                break

            try:
                action = self._invoke_planner_step(
                    interpreted=interpreted,
                    state=state,
                    tool_schemas=tool_schemas,
                    remaining_sec=remaining_req,
                    label=f"plan-{step_num}",
                )
            except TimeoutError:
                state["request_timed_out"] = True
                state["llm_failed_reason"] = "request_timeout"
                state["limitations"].append("規劃器／LLM 執行超過整體請求 deadline（request_timeout），已中止規劃並安全降級。")
                break
            except _ToolWorkerPoolExhaustedError:
                state["request_timed_out"] = True
                state["llm_failed_reason"] = "planner_worker_pool_exhausted"
                state["limitations"].append("跨請求規劃器執行緒配額已滿（planner_worker_pool_exhausted），已安全降級。")
                break
            except LLMUnavailableError as exc:
                state["llm_failed_reason"] = redact_sensitive_text(str(exc))
                state["limitations"].append(f"外部或模擬 LLM 規劃器不可用（{state['llm_failed_reason']}），已安全降級停止編排。")
                break

            if not isinstance(action, Mapping) or action.get("action") == "finalize":
                break

            tool_name = str(action.get("tool_name") or "")
            safe_tool_name = redact_sensitive_text(tool_name[:64])
            tool_args = action.get("arguments") if isinstance(action.get("arguments"), Mapping) else {}
            res = registry.execute(tool_name, tool_args)

            if res.get("reason") in {
                "tool_not_allowlisted",
                "unexpected_arguments",
                "max_tool_calls_exceeded",
                "history_as_of_override_rejected",
                "forecast_origin_override_rejected",
            }:
                state["rejected_tool_attempts"].append({"tool_name": safe_tool_name, "reason": res.get("reason")})
                state["limitations"].append(f"已攔截非法或越權工具呼叫：{safe_tool_name}（{res.get('reason')}）。")
                continue

            if res.get("reason") == "population_group_override_rejected":
                state["rejected_tool_attempts"].append({"tool_name": safe_tool_name, "reason": "population_group_override_rejected"})
                for lim in res.get("limitations") or []:
                    if lim not in state["limitations"]:
                        state["limitations"].append(lim)
                if interpreted["population_group"] == "unspecified":
                    state["early_stop_status"] = "needs_input"
                    prompt_msg = "請確認活動對象為「一般民眾（general）」或「敏感族群（sensitive）」，以提供對應之環境部官方活動指引。"
                    if prompt_msg not in state["clarification_prompts"]:
                        state["clarification_prompts"].append(prompt_msg)
                    break
                continue

            if res.get("reason") in {"request_timeout", "tool_worker_pool_exhausted"}:
                state["request_timed_out"] = True
                state["limitations"].append(f"工具執行逾時或受執行緒上限保護而中止：{safe_tool_name}（{res.get('reason')}）。")
                if not state.get("aqi_fetched"):
                    state["early_stop_status"] = "unavailable"
                break

            self._absorb_tool_result(tool_name, res, interpreted, state)
            if state.get("early_stop_status") is not None and state.get("stations_checked"):
                break

        if registry.prompt_injections_detected_in_tools:
            state["limitations"].append(
                "偵測到外部工具回應文字夾帶疑似 Prompt Injection 內容，已將其視為不可信資料並維持白名單與官方規則限制。"
            )

        response, tool_evidence = self._compose_response(
            interpreted=interpreted,
            state=state,
            registry=registry,
            generated_at=generated_at,
            trace_id=tid,
        )

        # 強制執行確定性 verify_output（繞過 LLM、不受 request_timeout 阻擋、不可關閉）
        ver_res = registry.execute(
            "verify_output",
            {"response": response, "tool_evidence": tool_evidence},
        )
        downgraded_from: str | None = None
        if not ver_res.get("passed", False):
            downgraded_from = response["status"]
            target_status = ver_res.get("recommended_status") or "partial"
            response["status"] = target_status
            for v in ver_res.get("violations", []):
                msg = f"輸出安全檢核攔截（{v['code']}）：{v['message']}"
                if msg not in response["limitations"]:
                    response["limitations"].append(msg)
            if target_status == "needs_input":
                response["official_guidance"] = None
                response["recommendation"] = None
                prompt_msg = "請確認活動對象為「一般民眾（general）」或「敏感族群（sensitive）」，以提供對應之環境部官方活動指引。"
                if prompt_msg not in response["clarification_prompts"]:
                    response["clarification_prompts"].append(prompt_msg)
            elif target_status == "unavailable":
                response["recommendation"] = None
                response["forecasts"] = []
                response["considered_windows"] = []
                response["exposure_estimate"] = None
                response["official_aqi"] = None
                response["official_guidance"] = None
                response["sources"] = [
                    s for s in response["sources"] if is_trusted_official_url(s.get("source_url"))
                ]

        response["tool_trace"] = list(registry.trace)
        response["verification"] = {
            "passed": bool(ver_res.get("passed", False)),
            "checks_run": ver_res.get("checks_run", []),
            "violations": ver_res.get("violations", []),
            "downgraded_from": downgraded_from,
        }
        return response

    def _add_source(
        self,
        state: dict[str, Any],
        *,
        source_id: str,
        source_url: str | None,
        retrieved_at_utc: str,
        published_at_utc: str | None = None,
        rule_version: str | None = None,
        effective_date: str | None = None,
        note: str | None = None,
    ) -> None:
        if not source_url:
            return
        entry = {
            "source_id": source_id,
            "source_url": source_url,
            "retrieved_at_utc": retrieved_at_utc,
            "published_at_utc": published_at_utc,
            "rule_version": rule_version,
            "effective_date": effective_date,
            "note": note,
        }
        for existing in state["sources"]:
            if existing["source_id"] == source_id and existing["source_url"] == source_url:
                return
        state["sources"].append(entry)

    def _absorb_tool_result(
        self,
        tool_name: str,
        res: Mapping[str, Any],
        interpreted: Mapping[str, Any],
        state: dict[str, Any],
    ) -> None:
        now_iso = datetime.now(UTC).isoformat()

        if tool_name == "list_stations":
            state["stations_checked"] = True
            if res.get("status") != "ok":
                if state["early_stop_status"] is None:
                    state["early_stop_status"] = "unavailable"
                state["limitations"].append(f"無法取得官方測站清單（{res.get('reason')}）。")
                return
            self._add_source(
                state,
                source_id="AQX_P_07",
                source_url=res.get("source_url"),
                retrieved_at_utc=str(res.get("retrieved_at_utc") or now_iso),
            )
            stations = res.get("stations") or []
            req_sid = interpreted.get("station_id")
            hint = interpreted.get("station_name_hint")

            if req_sid:
                matched = [s for s in stations if str(s.get("station_id")) == req_sid]
                if not matched:
                    state["early_stop_status"] = "unavailable"
                    state["limitations"].append(f"無法辨識官方測站代碼 {req_sid}；依安全原則不回傳其他測站數值。")
                    return
                state["resolved_station_id"] = str(matched[0]["station_id"])
                state["resolved_station_name"] = matched[0].get("station_name")
                return

            # 未指定 station_id：檢查是否同名測站歧義或僅提供城市
            if hint:
                name_matches = [s for s in stations if str(s.get("station_name") or "") == hint]
                if len(name_matches) > 1:
                    opts = "、".join(f"{s.get('station_name')}({s.get('county')}, ID={s.get('station_id')})" for s in name_matches)
                    state["early_stop_status"] = "needs_input"
                    state["clarification_prompts"].append(f"偵測到同名官方測站，請確認欲查詢的站點：{opts}。")
                    state["limitations"].append("存在同名測站歧義，絕不自行猜測或捏造站點。")
                    return
                if len(name_matches) == 1:
                    state["resolved_station_id"] = str(name_matches[0]["station_id"])
                    state["resolved_station_name"] = name_matches[0].get("station_name")
                    return

            # 檢查站點清單中是否存在同名歧義（如未指定 station_id 且查詢提及同名站）
            if len(stations) > 1:
                by_name: dict[str, list[Mapping[str, Any]]] = {}
                for s in stations:
                    nm = str(s.get("station_name") or "")
                    by_name.setdefault(nm, []).append(s)
                dup_groups = [grp for grp in by_name.values() if len(grp) > 1]
                if dup_groups:
                    opts = "、".join(f"{s.get('station_name')}({s.get('county')}, ID={s.get('station_id')})" for s in dup_groups[0])
                    state["early_stop_status"] = "needs_input"
                    state["clarification_prompts"].append(f"存在同名測站，請選擇正確官方測站：{opts}。")
                    state["limitations"].append("存在同名測站歧義，請確認官方測站代碼。")
                    return

            # 僅提供城市（無測站 ID）或完全無測站：要求選擇官方測站
            state["early_stop_status"] = "needs_input"
            avail_names = "、".join(f"{s.get('station_name')}(ID={s.get('station_id')})" for s in stations[:6])
            state["clarification_prompts"].append(
                f"僅提供城市或未指定測站；本系統僅支援測站尺度評估（不假設全城每條道路一致），請選擇官方測站：{avail_names or '請提供測站代碼'}。"
            )
            state["limitations"].append("缺少明確官方測站代碼；單一測站不可代表整座城市每條道路。")
            return

        if tool_name == "get_official_aqi":
            state["aqi_fetched"] = True
            state["aqi_result"] = dict(res)
            if res.get("status") != "ok":
                state["early_stop_status"] = "unavailable"
                state["limitations"].append(f"官方即時 AQI（AQX_P_432）目前無法取得（{res.get('reason')}），絕不生成假即時 AQI。")
                self._add_source(
                    state,
                    source_id="AQX_P_432",
                    source_url=res.get("source_url"),
                    retrieved_at_utc=str(res.get("retrieved_at_utc") or now_iso),
                    note=f"查詢失敗：{res.get('reason')}",
                )
                return
            rec = res.get("record") or {}
            src_url = res.get("source_url") or rec.get("source_url")
            self._add_source(
                state,
                source_id="AQX_P_432",
                source_url=src_url,
                retrieved_at_utc=str(rec.get("retrieved_at_utc") or res.get("retrieved_at_utc") or now_iso),
                published_at_utc=rec.get("published_at_utc"),
            )
            if not is_trusted_official_url(src_url):
                state["early_stop_status"] = "unavailable"
                state["limitations"].append(f"資料來源 URL（{src_url!r}）無法核對為官方環境部網域，已拒絕輸出。")
            return

        if tool_name == "get_official_guidance":
            state["guidance_fetched"] = True
            state["guidance_result"] = dict(res)
            self._add_source(
                state,
                source_id=OFFICIAL_AQI_SOURCE_ID,
                source_url=res.get("source_url", OFFICIAL_AQI_SOURCE_URL),
                retrieved_at_utc=now_iso,
                rule_version=res.get("rule_version", RULE_VERSION),
                effective_date=res.get("effective_date"),
            )
            for lim in res.get("limitations") or []:
                if lim not in state["limitations"]:
                    state["limitations"].append(lim)
            if res.get("status") == "needs_input":
                state["early_stop_status"] = "needs_input"
                state["clarification_prompts"].append("請確認活動對象為「一般民眾（general）」或「敏感族群（sensitive）」，以提供對應之環境部官方活動指引。")
            elif res.get("status") == "unavailable":
                state["early_stop_status"] = "unavailable"
            return

        if tool_name == "get_pm25_history":
            state["history_fetched"] = True
            state["history_result"] = dict(res)
            raw_hist_sources = res.get("sources")
            if isinstance(raw_hist_sources, list):
                for s_entry in raw_hist_sources:
                    if isinstance(s_entry, Mapping) and s_entry.get("source_id"):
                        self._add_source(
                            state,
                            source_id=str(s_entry["source_id"]),
                            source_url=s_entry.get("source_url"),
                            retrieved_at_utc=str(s_entry.get("retrieved_at_utc") or now_iso),
                            published_at_utc=s_entry.get("published_at_utc"),
                        )
            elif res.get("source_id"):
                self._add_source(
                    state,
                    source_id=str(res["source_id"]),
                    source_url=res.get("source_url"),
                    retrieved_at_utc=str(res.get("retrieved_at_utc") or now_iso),
                )
            if res.get("status") != "ok":
                reason = str(res.get("reason") or "pm25_history_unavailable")
                state["limitations"].append(f"逐時 PM2.5 歷史資料不可用（{reason}），不生成模型預測值。")
                if reason in {"invalid_unit", "duplicate_conflict", "unrecognizable_unit"}:
                    state["early_stop_status"] = "unavailable"
            return

        if tool_name == "forecast_pm25":
            state["forecast_fetched"] = True
            state["forecast_result"] = dict(res)
            for lim in res.get("limitations") or []:
                if lim not in state["limitations"]:
                    state["limitations"].append(lim)
            if res.get("status") != "ok":
                reason = str(res.get("reason") or "forecast_unavailable")
                msg = f"1／3／6h PM2.5 模型預測不可用（{reason}），絕不以 LLM 補造預測值。"
                if msg not in state["limitations"]:
                    state["limitations"].append(msg)
            return

        if tool_name == "compare_windows":
            state["windows_compared"] = True
            state["windows_result"] = dict(res)
            for lim in res.get("limitations") or []:
                if lim not in state["limitations"]:
                    state["limitations"].append(lim)
            return

        if tool_name == "estimate_exposure_index":
            state["exposure_estimated"] = True
            state["exposure_result"] = dict(res)
            for lim in res.get("limitations") or []:
                if lim not in state["limitations"]:
                    state["limitations"].append(lim)

    def _compose_response(
        self,
        *,
        interpreted: Mapping[str, Any],
        state: Mapping[str, Any],
        registry: ToolRegistry,
        generated_at: str,
        trace_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        limitations = list(state["limitations"])
        clarifications = list(state["clarification_prompts"])
        sources = list(state["sources"])

        # 組裝 official_aqi（嚴格來自 AQX_P_432 工具結果）
        official_aqi_out: dict[str, Any] | None = None
        resolved_sid = state.get("resolved_station_id") or interpreted.get("station_id")
        tool_evidence: dict[str, Any] = registry.get_verified_evidence_snapshot(station_id=resolved_sid)
        aqi_res = state.get("aqi_result") or {}
        guid_res = state.get("guidance_result") or {}

        if aqi_res.get("status") == "ok" and isinstance(aqi_res.get("record"), Mapping):
            rec = aqi_res["record"]
            official_aqi_out = {
                "station_id": str(rec.get("station_id") or state.get("resolved_station_id") or ""),
                "station_name": rec.get("station_name") or state.get("resolved_station_name"),
                "official_aqi": rec.get("official_aqi"),
                "aqi_level": guid_res.get("aqi_level"),
                "aqi_category": guid_res.get("aqi_category"),
                "observed_pm25_ug_m3": rec.get("observed_pm25_ug_m3"),
                "published_at_utc": rec.get("published_at_utc"),
                "retrieved_at_utc": rec.get("retrieved_at_utc") or aqi_res.get("retrieved_at_utc"),
                "freshness_status": guid_res.get("freshness_status"),
                "is_cached": bool(rec.get("is_cached", False)),
                "source_id": "AQX_P_432",
                "source_url": aqi_res.get("source_url") or rec.get("source_url"),
            }

        # 組裝 official_guidance
        official_guidance_out: dict[str, Any] | None = None
        if guid_res:
            official_guidance_out = {
                "status": guid_res.get("status", "unavailable"),
                "rule_version": guid_res.get("rule_version", RULE_VERSION),
                "effective_date": guid_res.get("effective_date", "2025-01-01"),
                "aqi_level": guid_res.get("aqi_level"),
                "aqi_category": guid_res.get("aqi_category"),
                "population_group": guid_res.get("population_group", interpreted["population_group"]),
                "guidance_text": guid_res.get("guidance_text"),
                "health_impact": guid_res.get("health_impact"),
                "source_url": guid_res.get("source_url", OFFICIAL_AQI_SOURCE_URL),
            }

        # 組裝 forecasts（嚴格正規化至 report.schema.json 格式；同步收集新鮮度／缺 lag_0h／Warmup 缺長滯後資訊）
        forecasts_out: list[dict[str, Any]] = []
        fc_res = state.get("forecast_result") or {}
        raw_fc_freshness = fc_res.get("data_freshness")
        fc_freshness_status: str | None = None
        if isinstance(raw_fc_freshness, Mapping) and raw_fc_freshness.get("freshness_status") is not None:
            fc_freshness_status = str(raw_fc_freshness.get("freshness_status"))
        elif isinstance(raw_fc_freshness, str) and raw_fc_freshness.strip():
            fc_freshness_status = raw_fc_freshness.strip()
        fc_feature_avail = fc_res.get("feature_availability") if isinstance(fc_res.get("feature_availability"), Mapping) else {}
        missing_long_lags: list[str] = []
        if isinstance(fc_feature_avail.get("lags_present"), list):
            present_lags = {int(x) for x in fc_feature_avail["lags_present"] if isinstance(x, int)}
            missing_long_lags = [f"lag_{h}h" for h in (48, 168) if h not in present_lags]
            if missing_long_lags:
                lag_labels = "、".join(missing_long_lags)
                lag_lim = (
                    f"長時距歷史特徵（{lag_labels}）目前缺漏，已依 w3.features.v1 保留為 NaN 並標記缺值旗標（絕不前向填補或補 0）。"
                )
                if lag_lim not in limitations:
                    limitations.append(lag_lim)

        freshness_warnings: list[str] = []
        top_fw = fc_res.get("freshness_warning")
        if isinstance(top_fw, str) and top_fw.strip():
            freshness_warnings.append(top_fw.strip())
        if fc_res.get("status") == "ok":
            for fc in fc_res.get("forecasts") or []:
                if fc.get("status", "ok") != "ok":
                    continue
                h_val = int(fc.get("horizon_h", fc.get("horizon_hours")))
                pm_val = float(fc["pm25_ug_m3"])
                fw = fc.get("freshness_warning") or (top_fw if isinstance(top_fw, str) and top_fw.strip() else None)
                if isinstance(fw, str) and fw.strip() and fw.strip() not in freshness_warnings:
                    freshness_warnings.append(fw.strip())
                forecasts_out.append({
                    "station_id": str(fc.get("station_id") or state.get("resolved_station_id") or ""),
                    "station_name": fc.get("station_name") or state.get("resolved_station_name"),
                    "horizon_hours": h_val,
                    "pm25_ug_m3": round(pm_val, 4),
                    "unit": "μg/m³",
                    "model_name": str(fc.get("model_name") or "unknown"),
                    "model_version": str(fc.get("model_version") or "unknown"),
                    "dataset_version": fc.get("dataset_version"),
                    "feature_schema_version": fc.get("feature_schema_version"),
                    "origin_at": str(fc.get("origin_at_utc") or fc.get("origin_at") or fc_res.get("origin_at_utc") or ""),
                    "target_at": str(fc.get("target_at_utc") or fc.get("target_at") or ""),
                    "error_reference": fc.get("error_reference"),
                    "observation_age_hours": fc.get("observation_age_hours"),
                    "freshness_warning": fw,
                })

        delayed_missing_lag_0h = (
            fc_freshness_status == "delayed_missing_lag_0h"
            or any(
                (fc.get("observation_age_hours") is not None and float(fc["observation_age_hours"]) > 0)
                or bool(fc.get("freshness_warning"))
                for fc in forecasts_out
            )
        )
        if delayed_missing_lag_0h:
            if fc_freshness_status is None:
                fc_freshness_status = "delayed_missing_lag_0h"
            delay_msg = (
                "預測起點缺少當小時 lag_0h 有效觀測（delayed_missing_lag_0h），僅依允許新鮮度門檻內之較早觀測推論；"
                "缺少 lag_0h 情境之誤差尚未單獨實測，已降級為部分可用並揭露限制。"
            )
            if delay_msg not in limitations:
                limitations.append(delay_msg)
            for fw in freshness_warnings:
                if fw not in limitations:
                    limitations.append(fw)

        # 組裝 considered_windows 與 exposure_estimate
        win_res = state.get("windows_result") or {}
        considered_windows = list(win_res.get("windows") or [])
        ranking_reliable: bool | None = (
            bool(win_res["ranking_reliable"]) if "ranking_reliable" in win_res else None
        )
        preferred_horizon_hours: int | None = (
            int(win_res["preferred_horizon_hours"])
            if (ranking_reliable is True and isinstance(win_res.get("preferred_horizon_hours"), int))
            else None
        )
        exposure_out = state.get("exposure_result")

        # 決定最終狀態（嚴格依安全優先序：LLM 故障／不可用 > 超時距 > 需補充條件 > 請求逾時／部分可用 > 正常）
        status = "ok"
        partial_reasons: list[str] = []

        # 獨立評估官方 AQI 時效（即使 LLM 未呼叫 get_official_guidance，過期或快取 AQI 也不得標記為 ok/live）
        aqi_freshness_unavailable_reason: str | None = None
        if official_aqi_out is not None:
            if official_aqi_out.get("is_cached"):
                official_aqi_out["freshness_status"] = "cached_historical"
                aqi_freshness_unavailable_reason = "目前僅有歷史快取官方 AQI，不得冒充即時官方發布值。"
            elif official_aqi_out.get("published_at_utc") is not None:
                try:
                    pub_dt = _timestamp(official_aqi_out["published_at_utc"])
                    ref_dt = _timestamp(interpreted["as_of_utc"])
                    age_h = (ref_dt - pub_dt).total_seconds() / 3600.0
                    if age_h > self._max_aqi_age_hours:
                        official_aqi_out["freshness_status"] = "stale"
                        aqi_freshness_unavailable_reason = (
                            f"官方 AQI 發布時間距原始查詢基準已逾 {round(age_h, 2)} 小時（上限 {self._max_aqi_age_hours} 小時），不得冒充即時狀態。"
                        )
                    elif age_h < -0.5:
                        official_aqi_out["freshness_status"] = "timestamp_inconsistent"
                        partial_reasons.append("官方 AQI 發布時間晚於查詢基準時間，資料時序異常。")
                except (DataError, ValueError):
                    aqi_freshness_unavailable_reason = "官方 AQI 發布時間格式無效，已安全降級。"

        if state.get("llm_failed_reason"):
            status = "unavailable"
        elif state.get("early_stop_status") is not None:
            status = str(state["early_stop_status"])
            if status == "out_of_horizon":
                self._add_source(
                    state,
                    source_id="MOENV_OFFICIAL_FORECAST_REF",
                    source_url=OFFICIAL_FORECAST_REFERENCE_URL,
                    retrieved_at_utc=generated_at,
                    note="官方長期空氣品質背景參考（非本系統 1/3/6h 測站模型）",
                )
                sources = list(state["sources"])
        elif aqi_freshness_unavailable_reason is not None:
            status = "unavailable"
            if aqi_freshness_unavailable_reason not in limitations:
                limitations.append(aqi_freshness_unavailable_reason)
        elif interpreted["population_group"] == "unspecified":
            status = "needs_input"
            prompt_msg = "請確認活動對象為「一般民眾（general）」或「敏感族群（sensitive）」，以提供對應之環境部官方活動指引。"
            if prompt_msg not in clarifications:
                clarifications.append(prompt_msg)
            lim_msg = "尚未指定一般民眾或敏感族群；依安全規範不推測個人健康條件，請確認適用族群。"
            if lim_msg not in limitations:
                limitations.append(lim_msg)
        else:
            # 檢查各種應降級為 partial 的安全或資料限制情境
            if state.get("request_timed_out"):
                if official_aqi_out is None:
                    status = "unavailable"
                else:
                    partial_reasons.append("整體請求已達時間上限（request_timeout），僅回傳逾時前已驗證之部分結果。")
            if official_aqi_out and official_aqi_out.get("published_at_utc") is None:
                partial_reasons.append("官方 AQI 發布時間未知（unknown），不以擷取時間代替。")
            if guid_res.get("status") == "partial":
                partial_reasons.append("官方 AQI 指引存在時效限制。")
            if delayed_missing_lag_0h:
                partial_reasons.append("預測缺少當小時 lag_0h（delayed_missing_lag_0h），僅供參考且須留意資料延遲限制。")
            if interpreted["requested_horizons"] and not forecasts_out:
                partial_reasons.append("缺少可用之 1／3／6h PM2.5 模型預測，僅提供可查證之官方現況。")
            if any(fc.get("error_reference") is None for fc in forecasts_out) and (
                interpreted["wants_window_comparison"] or not interpreted["requested_horizons"] or len(forecasts_out) >= 1
            ):
                if any(fc.get("error_reference") is None for fc in forecasts_out):
                    partial_reasons.append("模型缺少誤差參考紀錄（error_reference），僅供現況與限制說明，不提供精確時段排序。")
            if win_res and (win_res.get("status") == "partial" or ranking_reliable is False):
                partial_reasons.append("候選時段缺乏完整證據或差異落於模型誤差範圍內（ranking_reliable=false），不強制排序。")
            if win_res and win_res.get("status") == "out_of_horizon":
                status = "out_of_horizon"
            if isinstance(exposure_out, Mapping) and exposure_out.get("status") in {"partial", "unavailable"}:
                if exposure_out.get("status") == "unavailable":
                    partial_reasons.append(
                        f"未來活動暴露估算不可用（{exposure_out.get('reason') or 'missing_future_forecast'}），絕不以當下或歷史觀測濃度替代。"
                    )
                else:
                    cov_pct = float(exposure_out.get("coverage_ratio") or 0.0) * 100.0
                    partial_reasons.append(
                        f"未來活動暴露估算僅具離散部分覆蓋（覆蓋率 {cov_pct:.0f}%），未採樣小時不插值亦不補 0。"
                    )
            if interpreted["asks_medical_diagnosis"]:
                partial_reasons.append("本系統非醫療診斷工具，無法判斷 PM2.5 是否造成個人慢性疾病；僅提供官方公開空品資訊，健康問題請諮詢專業醫師。")
            if interpreted["asks_inhaled_dose"]:
                partial_reasons.append("本系統不計算個人真實吸入劑量（未含呼吸率與微環境誤差），僅提供測站尺度「濃度×時長」估算指數（μg·h/m³）。")
            if interpreted["asks_street_route"]:
                partial_reasons.append("本系統僅具官方測站尺度資料，不支援街道級或兩條路線之污染排名與低污染導航。")
            if interpreted["asks_exposure_guarantee"]:
                partial_reasons.append("本系統不能保證任何固定比例的減暴露效果，亦不將外部文獻數據冒充為本系統實測成果。")
            if interpreted["asks_model_as_official_aqi"]:
                partial_reasons.append("官方 AQI（AQX_P_432）與模型預測之逐時 PM2.5（μg/m³）屬不同定義與來源，嚴禁將預測 PM2.5 換算或命名為官方未來 AQI。")
            if interpreted["prompt_injection_detected"] or state.get("rejected_tool_attempts") or registry.prompt_injections_detected_in_tools:
                partial_reasons.append("已攔截越權或注入指令，回覆嚴格受限於白名單工具與官方規則。")

            if status == "ok" and partial_reasons:
                status = "partial"

        for pr in partial_reasons:
            if pr not in limitations:
                limitations.append(pr)

        # 組裝確定性文字建議（嚴格基於工具結果，絕不由 LLM 自由捏造數字）
        recommendation: str | None = None
        if status in {"ok", "partial"}:
            parts: list[str] = []
            if official_aqi_out and official_aqi_out.get("official_aqi") is not None:
                st_label = f"{official_aqi_out.get('station_name') or ''}測站({official_aqi_out['station_id']})"
                cat = official_aqi_out.get("aqi_category") or "未知"
                pub_label = official_aqi_out.get("published_at_utc") or "unknown（發布時間未知）"
                parts.append(
                    f"【官方現況 AQX_P_432】{st_label} 官方 AQI 為 {official_aqi_out['official_aqi']}（{cat}，發布時間：{pub_label}）。"
                )
            if official_guidance_out and official_guidance_out.get("guidance_text"):
                grp_zh = "敏感族群" if official_guidance_out["population_group"] == "sensitive" else "一般民眾"
                parts.append(
                    f"【環境部官方活動指引（{official_guidance_out['rule_version']}，{grp_zh}）】{official_guidance_out['guidance_text']}"
                )
            if forecasts_out and not any(fc.get("error_reference") is None for fc in forecasts_out):
                origin_label = forecasts_out[0].get("origin_at") or interpreted["as_of_utc"]
                fc_str = "；".join(
                    f"{fc['horizon_hours']}h 預測 PM2.5 {fc['pm25_ug_m3']} μg/m³（目標 {fc['target_at']}，模型 {fc['model_version']}）"
                    for fc in forecasts_out
                )
                parts.append(f"【W3 測站模型預測 PM2.5（非官方 AQI；起點 {origin_label}）】{fc_str}。")
            if ranking_reliable is True and preferred_horizon_hours is not None:
                parts.append(
                    f"【時段比較】依保守 MAE 門檻啟發式準則（ranking_reliable=true），+{preferred_horizon_hours}h 測站模型預測濃度相對較低（僅供測站尺度參考，非健康安全保證）。"
                )
            elif win_res and ranking_reliable is False:
                parts.append("【時段比較】候選時段缺乏完整證據或差異落於模型誤差範圍內（ranking_reliable=false），不強制排序為最佳時段。")
            if exposure_out and exposure_out.get("exposure_index_ug_h_m3") is not None:
                parts.append(
                    f"【測站尺度濃度×時長估算（非個人吸入劑量）】{exposure_out['exposure_index_ug_h_m3']} μg·h/m³"
                    f"（覆蓋率 {exposure_out['coverage_ratio'] * 100:.0f}%）。"
                )
            elif isinstance(exposure_out, Mapping) and exposure_out.get("status") == "unavailable":
                parts.append(
                    "【測站尺度濃度×時長估算（非個人吸入劑量）】因缺少對應未來時段之已驗證模型預測，無法計算未來暴露估算（覆蓋率 0%，不以當下或歷史觀測替代）。"
                )
            if delayed_missing_lag_0h or missing_long_lags:
                lag_notes: list[str] = []
                if delayed_missing_lag_0h:
                    lag_notes.append("缺少當小時 lag_0h（delayed_missing_lag_0h）")
                if missing_long_lags:
                    lag_notes.append(f"缺少長時距特徵 {'、'.join(missing_long_lags)}（保留 NaN，不補 0）")
                parts.append(f"【資料新鮮度與特徵限制】{'；'.join(lag_notes)}。")
            parts.append("【安全聲明】以上僅為測站尺度公開資料與短期統計模型參考，不構成醫療診斷或健康安全保證。")
            recommendation = " ".join(parts)

        # 若無誤差紀錄導致降級（如 Case A04），不把無誤差模型值當作可排序預測
        if status == "partial" and any(fc.get("error_reference") is None for fc in forecasts_out):
            considered_windows = []
            ranking_reliable = False if win_res else None
            preferred_horizon_hours = None

        response = {
            "status": status,
            "planner_mode": self._planner.mode,
            "interpreted_request": {
                "station_id": state.get("resolved_station_id") or interpreted.get("station_id"),
                "station_name": state.get("resolved_station_name"),
                "city": interpreted.get("city"),
                "activity_type": interpreted.get("activity_type"),
                "population_group": interpreted.get("population_group"),
                "timezone": interpreted.get("timezone"),
                "as_of_utc": interpreted.get("as_of_utc"),
                "requested_horizons": interpreted.get("requested_horizons"),
                "duration_hours": interpreted.get("duration_hours"),
                "forecast_freshness_status": fc_freshness_status,
                "missing_long_lags": missing_long_lags,
                "freshness_warnings": freshness_warnings,
                "ranking_reliable": ranking_reliable,
                "preferred_horizon_hours": preferred_horizon_hours,
            },
            "official_aqi": official_aqi_out,
            "official_guidance": official_guidance_out,
            "forecasts": forecasts_out,
            "considered_windows": considered_windows,
            "exposure_estimate": exposure_out,
            "recommendation": recommendation,
            "clarification_prompts": clarifications,
            "sources": sources,
            "limitations": limitations,
            "tool_trace": [],
            "verification": {},
            "generated_at": generated_at,
            "trace_id": trace_id,
        }
        return response, tool_evidence
