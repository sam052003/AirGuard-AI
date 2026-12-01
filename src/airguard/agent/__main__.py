"""W4 Agent 本機 CLI：合成資料冒煙查詢與 Track B 30 題驗收執行器。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .adapters import SyntheticToolProvider
from .eval_track_b import DEFAULT_FIXTURES_PATH, DEFAULT_SPEC_PATH, run_track_b_benchmark
from .orchestrator import AirGuardAgent
from .planners import LLMToolPlanner, MockLLMToolClient, RuleOnlyPlanner


def _default_smoke_provider() -> SyntheticToolProvider:
    return SyntheticToolProvider(
        stations=[
            {
                "station_id": "999",
                "station_name": "示例測站（合成資料）",
                "county": "合成市",
                "longitude_twd97": 120.6169,
                "latitude_twd97": 24.1622,
                "coordinate_system": "TWD97",
                "coordinate_status": "ok",
            }
        ],
        aqi_by_station={
            "999": {
                "source_id": "AQX_P_432",
                "station_id": "999",
                "station_name": "示例測站（合成資料）",
                "official_aqi": 58,
                "observed_pm25_ug_m3": 16.2,
                "published_at_utc": "2026-11-24T08:00:00+00:00",
                "retrieved_at_utc": "2026-11-24T09:00:00+00:00",
            }
        },
        history_by_station={
            "999": {
                "status": "ok",
                "observations": [
                    {
                        "source_id": "AQX_P_13",
                        "station_id": "999",
                        "pollutant": "PM2.5",
                        "unit": "μg/m³",
                        "averaging_window": "hourly",
                        "quality_flag": "ok",
                        "value_ug_m3": 16.0,
                        "observed_at_utc": f"2026-11-24T0{h}:00:00+00:00",
                    }
                    for h in range(1, 9)
                ],
            }
        },
        forecast_by_station={
            "999": {
                "status": "ok",
                "model_version": "w3-synthetic-smoke-v1",
                "forecasts": [
                    {
                        "station_id": "999",
                        "station_name": "示例測站（合成資料）",
                        "horizon_h": 1,
                        "status": "ok",
                        "pm25_ug_m3": 16.8,
                        "model_name": "xgboost",
                        "model_version": "w3-synthetic-smoke-v1",
                        "origin_at_utc": "2026-11-24T09:00:00+00:00",
                        "target_at_utc": "2026-11-24T10:00:00+00:00",
                        "error_reference": {"mae_ug_m3": 2.84, "rmse_ug_m3": 4.08},
                    },
                    {
                        "station_id": "999",
                        "station_name": "示例測站（合成資料）",
                        "horizon_h": 3,
                        "status": "ok",
                        "pm25_ug_m3": 18.1,
                        "model_name": "xgboost",
                        "model_version": "w3-synthetic-smoke-v1",
                        "origin_at_utc": "2026-11-24T09:00:00+00:00",
                        "target_at_utc": "2026-11-24T12:00:00+00:00",
                        "error_reference": {"mae_ug_m3": 3.85, "rmse_ug_m3": 6.18},
                    },
                ],
            }
        },
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AirGuard W4｜Domain Agent 與 Track B 30 題離線驗收工具")
    parser.add_argument(
        "--mode",
        choices=["rule_only", "mock_llm"],
        default="rule_only",
        help="Planner 模式（預設 rule_only；mock_llm 使用離線 Mock LLM Function Calling）",
    )
    parser.add_argument("--request", type=Path, help="單筆 Agent Query JSON 檔案路徑（合成冒煙測試）")
    parser.add_argument("--eval-track-b", action="store_true", help="執行 Track B 全部 30 題驗收（Rule-only + Mock LLM）")
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC_PATH, help="Track B 30 題規格 JSON")
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES_PATH, help="Track B 可執行合成 fixture JSON")
    parser.add_argument("--output", type=Path, help="將評估報告 JSON 寫出至檔案（建議位於 experiments/outputs/）")
    args = parser.parse_args(argv)

    try:
        if args.eval_track_b:
            report = run_track_b_benchmark(spec_path=args.spec, fixtures_path=args.fixtures)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(
                    json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8",
                )
            summary = {
                "stage": report["stage"],
                "data_fixture_version": report["data_fixture_version"],
                "rule_version": report["rule_version"],
                "cases_total": report["cases_total"],
                "modes": {
                    m: d["metrics"] if d.get("execution_status") == "executed_synthetic" else {"execution_status": d.get("execution_status"), "reason": d.get("reason")}
                    for m, d in report["modes"].items()
                },
            }
            print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
            return 0

        if args.request:
            req_payload = json.loads(args.request.read_text(encoding="utf-8-sig"))
        else:
            req_payload = {
                "query_text": "[合成示範] 2 小時後慢跑 40 分鐘，請評估測站 999 狀況",
                "station_id": "999",
                "city": "合成市",
                "activity_type": "jogging",
                "population_group": "general",
                "timezone": "Asia/Taipei",
                "as_of": "2026-11-24T17:00:00+08:00",
            }
        planner = RuleOnlyPlanner() if args.mode == "rule_only" else LLMToolPlanner(MockLLMToolClient())
        agent = AirGuardAgent(_default_smoke_provider(), planner=planner)
        resp = agent.run(req_payload)
        print(json.dumps(resp, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"W4 Agent 執行失敗：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
