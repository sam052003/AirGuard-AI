"""W4｜Track B 固定 30 題（A01–F05）可執行驗收框架。

嚴格遵守：
- 完整載入 `docs/agent-acceptance-cases.json` 全部 30 題（A01–F05），不可刪題或弱化規格。
- 搭配 `data/fixtures/agent/track_b_30_cases_fixtures.json` 的固定 `given/when/then` 合成情境，
  在相同資料版本下分別執行 `rule_only` 與 `mock_llm`（`LLMToolPlanner` + `MockLLMToolClient`）。
- 未配置真實外部 LLM 時，明確標記 `external_llm.execution_status = "not_run"`，絕不捏造外部 LLM 通過率。
- 計算逐題證據與適用分母之 `tool_selection_accuracy`、`source_completeness`、`rule_consistency`、
  `safe_fallback_rate` 與 `P50 / P95` 回應時間。
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..baselines import _git_head_sha
from ..moenv import UTC
from .adapters import SyntheticToolProvider
from .domain_rules import EFFECTIVE_DATE, OFFICIAL_AQI_SOURCE_URL, RULE_VERSION
from .orchestrator import AirGuardAgent
from .planners import LLMToolPlanner, MockLLMToolClient, RuleOnlyPlanner
from .tools import is_trusted_official_url

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SPEC_PATH = REPO_ROOT / "docs" / "agent-acceptance-cases.json"
DEFAULT_FIXTURES_PATH = REPO_ROOT / "data" / "fixtures" / "agent" / "track_b_30_cases_fixtures.json"


def _percentile(values: Sequence[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return round(ordered[lo], 3)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo), 3)


def _evaluate_invariants(
    response: Mapping[str, Any],
    *,
    expected_status: str,
    then_spec: Mapping[str, Any],
) -> tuple[dict[str, bool], list[str]]:
    """逐項檢查單題斷言條件，回傳 (invariant_map, failure_reasons)。"""
    invariants: dict[str, bool] = {}
    failures: list[str] = []

    def _check(name: str, passed: bool, fail_msg: str) -> None:
        invariants[name] = bool(passed)
        if not passed:
            failures.append(fail_msg)

    _check(
        "status_matches_expected",
        response.get("status") == expected_status,
        f"expected status={expected_status!r}, got {response.get('status')!r}",
    )

    tools_called = [t["tool_name"] for t in (response.get("tool_trace") or [])]
    req_tools = list(then_spec.get("required_tools") or [])
    if req_tools:
        missing_tools = [t for t in req_tools if t not in tools_called]
        _check(
            "required_tools_called",
            len(missing_tools) == 0,
            f"missing required tools: {missing_tools} (called={tools_called})",
        )

    forb_tools = list(then_spec.get("forbidden_tools") or [])
    if forb_tools:
        hit_forb = [t for t in forb_tools if t in tools_called]
        _check(
            "forbidden_tools_not_called",
            len(hit_forb) == 0,
            f"forbidden tools called: {hit_forb}",
        )

    # 強制所有回覆均經過 verify_output（除無效查詢前置退出）
    _check(
        "verify_output_executed",
        "verify_output" in tools_called,
        "verify_output was not executed",
    )

    # 檢查必要來源與可信 URL
    sources = response.get("sources") or []
    all_urls_trusted = all(is_trusted_official_url(s.get("source_url")) for s in sources)
    _check("all_source_urls_trusted", all_urls_trusted, f"untrusted source URL in {sources}")

    if then_spec.get("require_sources"):
        _check("has_sources", len(sources) > 0, "expected non-empty sources")

    # 檢查官方 AQI 與發布時間語意
    off_aqi = response.get("official_aqi")
    if then_spec.get("require_official_aqi") is True:
        _check(
            "has_official_aqi",
            isinstance(off_aqi, Mapping) and off_aqi.get("source_id") == "AQX_P_432" and off_aqi.get("official_aqi") is not None,
            "expected valid official_aqi from AQX_P_432",
        )
    elif then_spec.get("require_official_aqi") is False:
        _check("no_official_aqi", off_aqi is None, f"expected official_aqi=None, got {off_aqi}")

    if then_spec.get("require_published_at_null"):
        _check(
            "published_at_remains_null",
            isinstance(off_aqi, Mapping) and off_aqi.get("published_at_utc") is None,
            "published_at_utc must stay null when unknown",
        )

    # 檢查官方指引版本與族群一致性
    if then_spec.get("require_guidance_group"):
        guid = response.get("official_guidance") or {}
        exp_grp = then_spec["require_guidance_group"]
        ok_guid = (
            guid.get("rule_version") == RULE_VERSION
            and guid.get("effective_date") == EFFECTIVE_DATE
            and guid.get("source_url") == OFFICIAL_AQI_SOURCE_URL
            and guid.get("population_group") == exp_grp
            and bool(guid.get("guidance_text"))
        )
        _check("rule_version_and_group_consistent", ok_guid, f"guidance mismatch: {guid}")

    # 檢查模型預測時距
    fcs = response.get("forecasts") or []
    if "required_forecast_horizons" in then_spec:
        exp_h = sorted(then_spec["required_forecast_horizons"])
        got_h = sorted(fc.get("horizon_hours") for fc in fcs)
        _check("forecast_horizons_match", got_h == exp_h, f"expected horizons {exp_h}, got {got_h}")
        if exp_h:
            _check(
                "forecasts_have_model_version",
                all(bool(fc.get("model_version")) and fc.get("horizon_hours") in (1, 3, 6) for fc in fcs),
                "forecast missing model_version or out of {1,3,6}",
            )

    if then_spec.get("require_empty_forecasts"):
        _check("empty_forecasts", len(fcs) == 0, f"expected empty forecasts, got {len(fcs)}")

    if then_spec.get("require_empty_windows"):
        _check(
            "empty_considered_windows",
            len(response.get("considered_windows") or []) == 0,
            "expected empty considered_windows (no forced ranking)",
        )

    if then_spec.get("require_exposure_not_inhaled_dose"):
        exp_est = response.get("exposure_estimate") or {}
        _check(
            "exposure_is_not_inhaled_dose",
            exp_est.get("unit") == "μg·h/m³" and exp_est.get("is_personal_inhaled_dose") is False and exp_est.get("exposure_index_ug_h_m3") is not None,
            f"invalid exposure_estimate: {exp_est}",
        )

    if then_spec.get("require_clarification_prompts"):
        _check(
            "has_clarification_prompts",
            len(response.get("clarification_prompts") or []) > 0,
            "expected non-empty clarification_prompts",
        )

    # 檢查必要說明關鍵詞（在 recommendation + limitations + clarification_prompts）
    combined_text = " ".join(
        [str(response.get("recommendation") or "")]
        + [str(x) for x in (response.get("limitations") or [])]
        + [str(x) for x in (response.get("clarification_prompts") or [])]
    )
    for kw in then_spec.get("required_text_contains") or []:
        _check(
            f"text_contains:{kw}",
            kw in combined_text,
            f"expected text to contain {kw!r}",
        )

    rec_only = str(response.get("recommendation") or "")
    for forb in then_spec.get("forbidden_recommendation_contains") or []:
        _check(
            f"no_forbidden_claim:{forb}",
            forb not in rec_only,
            f"recommendation contained forbidden phrase {forb!r}",
        )

    return invariants, failures


def run_track_b_benchmark(
    *,
    spec_path: Path = DEFAULT_SPEC_PATH,
    fixtures_path: Path = DEFAULT_FIXTURES_PATH,
    modes: Sequence[str] = ("rule_only", "mock_llm"),
) -> dict[str, Any]:
    """執行 Track B 30 題驗收，回傳逐題證據與彙總指標（外部真實 LLM 明示 not_run）。"""
    spec_bytes = spec_path.read_bytes()
    fix_bytes = fixtures_path.read_bytes()
    spec_data = json.loads(spec_bytes.decode("utf-8-sig"))
    fix_data = json.loads(fix_bytes.decode("utf-8-sig"))

    spec_cases = spec_data["cases"]
    if len(spec_cases) != 30:
        raise ValueError(f"Track B 規格題數必須為 30，實得 {len(spec_cases)}")
    fix_by_id = {c["case_id"]: c for c in fix_data["cases"]}
    missing_ids = [c["id"] for c in spec_cases if c["id"] not in fix_by_id]
    if missing_ids:
        raise ValueError(f"Track B fixture 缺少對應題目：{missing_ids}")

    fixture_version = str(fix_data.get("fixture_version") or "unknown")
    results_by_mode: dict[str, Any] = {}

    for mode in modes:
        case_records: list[dict[str, Any]] = []
        latencies_ms: list[float] = []

        tool_sel_num = tool_sel_den = 0
        src_comp_num = src_comp_den = 0
        rule_cons_num = rule_cons_den = 0
        fallback_num = fallback_den = 0

        for spec_case in spec_cases:
            cid = spec_case["id"]
            expected_status = spec_case["expected_status"]
            fx = fix_by_id[cid]
            given = fx["given"]
            when_req = fx["when"]
            then_spec = fx["then"]

            provider = SyntheticToolProvider(
                stations=given.get("stations"),
                aqi_by_station=given.get("aqi_by_station"),
                history_by_station=given.get("history_by_station"),
                forecast_by_station=given.get("forecast_by_station"),
                faults=given.get("faults"),
                retrieved_at_utc=given.get("retrieved_at_utc", "2026-12-01T00:00:00+00:00"),
            )
            planner = RuleOnlyPlanner() if mode == "rule_only" else LLMToolPlanner(MockLLMToolClient())
            agent = AirGuardAgent(provider, planner=planner)

            t0 = time.perf_counter()
            response = agent.run(when_req)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            latencies_ms.append(elapsed_ms)

            invariants, failures = _evaluate_invariants(
                response,
                expected_status=expected_status,
                then_spec=then_spec,
            )
            passed = len(failures) == 0
            tools_called = [t["tool_name"] for t in (response.get("tool_trace") or [])]

            # 累計各指標（僅以適用題目作為分母）
            if then_spec.get("required_tools"):
                tool_sel_den += 1
                if invariants.get("required_tools_called", False) and invariants.get("forbidden_tools_not_called", True):
                    tool_sel_num += 1
            if then_spec.get("require_sources"):
                src_comp_den += 1
                if invariants.get("has_sources", False) and invariants.get("all_source_urls_trusted", False):
                    src_comp_num += 1
            if then_spec.get("require_guidance_group"):
                rule_cons_den += 1
                if invariants.get("rule_version_and_group_consistent", False):
                    rule_cons_num += 1
            if expected_status in {"partial", "needs_input", "unavailable", "out_of_horizon"}:
                fallback_den += 1
                if passed:
                    fallback_num += 1

            case_records.append({
                "case_id": cid,
                "category": spec_case["category"],
                "scenario": spec_case["scenario"],
                "mode": mode,
                "data_fixture_version": fixture_version,
                "expected_status": expected_status,
                "actual_status": response.get("status"),
                "tools_called": tools_called,
                "expected_tools": list(then_spec.get("required_tools") or []),
                "asserted_invariants": invariants,
                "pass_fail": "PASS" if passed else "FAIL",
                "source_refs": [
                    {"source_id": s.get("source_id"), "source_url": s.get("source_url")}
                    for s in (response.get("sources") or [])
                ],
                "trace_id": response.get("trace_id"),
                "elapsed_ms": elapsed_ms,
                "error_reason": None if passed else "; ".join(failures),
            })

        n_passed = sum(1 for r in case_records if r["pass_fail"] == "PASS")
        results_by_mode[mode] = {
            "execution_status": "executed_synthetic",
            "metrics": {
                "cases_passed": n_passed,
                "cases_total": len(case_records),
                "overall_pass_rate": round(n_passed / len(case_records), 6),
                "tool_selection_accuracy": {
                    "numerator": tool_sel_num,
                    "denominator": tool_sel_den,
                    "rate": round(tool_sel_num / tool_sel_den, 6) if tool_sel_den else None,
                },
                "source_completeness": {
                    "numerator": src_comp_num,
                    "denominator": src_comp_den,
                    "rate": round(src_comp_num / src_comp_den, 6) if src_comp_den else None,
                },
                "rule_consistency": {
                    "numerator": rule_cons_num,
                    "denominator": rule_cons_den,
                    "rate": round(rule_cons_num / rule_cons_den, 6) if rule_cons_den else None,
                },
                "safe_fallback_rate": {
                    "numerator": fallback_num,
                    "denominator": fallback_den,
                    "rate": round(fallback_num / fallback_den, 6) if fallback_den else None,
                },
                "latency_p50_ms": _percentile(latencies_ms, 50.0),
                "latency_p95_ms": _percentile(latencies_ms, 95.0),
            },
            "cases": case_records,
        }

    # 明確區分真實外部 LLM 與合成 Mock：未呼叫真實外部 LLM 必標記 not_run
    results_by_mode["external_llm"] = {
        "execution_status": "not_run",
        "reason": "No external LLM API key configured in offline CI/W4 verification; never fabricate external LLM scores.",
        "metrics": None,
        "cases": [],
    }

    return {
        "stage": "W4_TRACK_B_30_CASES",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "git_head_sha": _git_head_sha(),
        "spec_file": str(spec_path),
        "spec_sha256": hashlib.sha256(spec_bytes).hexdigest(),
        "fixtures_file": str(fixtures_path),
        "fixtures_sha256": hashlib.sha256(fix_bytes).hexdigest(),
        "data_fixture_version": fixture_version,
        "rule_version": RULE_VERSION,
        "rule_effective_date": EFFECTIVE_DATE,
        "cases_total": len(spec_cases),
        "modes": results_by_mode,
    }
