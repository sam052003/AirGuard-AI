"""AirGuard AI｜W6-RealML-G3 外部排程四向交叉驗收工具（Read-only，零密鑰輸出）。

安全與誠實原則：
1. `workflow_dispatch.inputs.trigger_source=external_cron` 為非可信自述欄位，本工具絕不單憑此欄位判定外部排程成功。
2. 正式通過條件（`overall_status == "passed"`）必須同時滿足四向交叉核對：
   - (A) Cloudflare Worker 真實 Scheduled Event 執行紀錄（`cron == "35 * * * *"`、`http_status == 204`、合法 UTC 時間）；
   - (B) GitHub Workflow Run 紀錄（`event == "workflow_dispatch"`、`conclusion == "success"`、具 `run_id` 與非空 `actor`，
         且 `0 <= run.created_at - cf.scheduled_time_utc <= max_dispatch_skew_sec`）；
   - (C) Neon 六站（`28,29,30,31,32,88`）實測入庫與特徵就緒報告（`ingestion_status == "passed"`、`ml_history_ready is True`、
         `all_stations_42_features_ready is True`、`conflicting_redeliveries == 0`、`forward_fill_used is False`、
         `missing_filled_with_zero is False`，且六站新鮮度均 `<= 2.0h`）；
   - (D) 上述三層一一對應之成功紀錄涵蓋**連續至少 `min_consecutive_hours`（預設 3）個相鄰 UTC 整點**。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

UTC = timezone.utc
TAICHUNG_6_STATION_IDS: tuple[str, ...] = ("28", "29", "30", "31", "32", "88")
EXPECTED_CLOUDFLARE_CRON = "35 * * * *"
DEFAULT_MIN_CONSECUTIVE_HOURS = 3
DEFAULT_MAX_DISPATCH_SKEW_SEC = 300.0
DEFAULT_MAX_FRESHNESS_HOURS = 2.0


def _parse_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(UTC)


def _is_valid_finite_non_neg(val: Any) -> bool:
    return (
        not isinstance(val, bool)
        and isinstance(val, (int, float))
        and math.isfinite(float(val))
        and float(val) >= 0.0
    )


def _validate_neon_verdict_for_run(
    neon: Mapping[str, Any] | None,
    *,
    max_freshness_hours: float,
) -> tuple[bool, list[str], dict[str, Any]]:
    """核對單次執行對應之 Neon 六站入庫、去重、零衝突與 42 維特徵新鮮度。"""
    issues: list[str] = []
    if not isinstance(neon, Mapping):
        return False, ["missing_neon_verdict"], {}

    if neon.get("ingestion_status") != "passed":
        issues.append(f"ingestion_status_not_passed:{neon.get('ingestion_status')!r}")
    if neon.get("ml_history_ready") is not True:
        issues.append(f"ml_history_ready_not_true:{neon.get('ml_history_ready')!r}")
    if neon.get("all_stations_42_features_ready") is not True:
        issues.append(f"all_stations_42_features_ready_not_true:{neon.get('all_stations_42_features_ready')!r}")
    if neon.get("forward_fill_used") is not False:
        issues.append("forward_fill_used_must_be_false")
    if neon.get("missing_filled_with_zero") is not False:
        issues.append("missing_filled_with_zero_must_be_false")

    conflicts = neon.get("conflicting_redeliveries")
    if isinstance(conflicts, bool) or not isinstance(conflicts, int) or conflicts != 0:
        issues.append(f"conflicting_redeliveries_nonzero:{conflicts!r}")
    inserted = neon.get("inserted")
    dedup = neon.get("deduplicated")
    if isinstance(inserted, bool) or not isinstance(inserted, int) or inserted < 0:
        issues.append(f"invalid_inserted_count:{inserted!r}")
    if isinstance(dedup, bool) or not isinstance(dedup, int) or dedup < 0:
        issues.append(f"invalid_deduplicated_count:{dedup!r}")
    if isinstance(inserted, int) and isinstance(dedup, int) and (inserted + dedup) < len(TAICHUNG_6_STATION_IDS):
        issues.append(f"insufficient_upserted_or_dedup_rows:{inserted + dedup}")

    per_station = neon.get("per_station") if isinstance(neon.get("per_station"), Mapping) else {}
    max_lag: float | None = None
    for sid in TAICHUNG_6_STATION_IDS:
        st = per_station.get(sid)
        if not isinstance(st, Mapping):
            issues.append(f"missing_station_in_neon:{sid}")
            continue
        if _parse_utc(st.get("latest_valid_observed_at_utc")) is None:
            issues.append(f"station_{sid}_missing_latest_valid_observed_at_utc")
        lag = st.get("freshness_lag_hours")
        if not _is_valid_finite_non_neg(lag):
            issues.append(f"station_{sid}_invalid_freshness_lag:{lag!r}")
        else:
            lag_f = float(lag)
            max_lag = lag_f if max_lag is None else max(max_lag, lag_f)
            if lag_f > max_freshness_hours + 1e-9:
                issues.append(f"station_{sid}_stale:{lag_f:.3f}h>{max_freshness_hours}h")
        f_status = st.get("feature_readiness_status")
        if f_status not in {"ready_full_lags", "ready_with_missing_long_lags"}:
            issues.append(f"station_{sid}_feature_not_ready:{f_status!r}")

    summary = {
        "inserted": inserted if isinstance(inserted, int) and not isinstance(inserted, bool) else None,
        "deduplicated": dedup if isinstance(dedup, int) and not isinstance(dedup, bool) else None,
        "conflicting_redeliveries": conflicts if isinstance(conflicts, int) and not isinstance(conflicts, bool) else None,
        "max_freshness_lag_hours": round(max_lag, 3) if max_lag is not None else None,
    }
    return len(issues) == 0, issues, summary


def evaluate_external_schedule_crosscheck(
    *,
    cloudflare_events: Sequence[Mapping[str, Any]],
    github_runs: Sequence[Mapping[str, Any]],
    neon_verdicts_by_run_id: Mapping[str, Mapping[str, Any]],
    expected_cron: str = EXPECTED_CLOUDFLARE_CRON,
    min_consecutive_hours: int = DEFAULT_MIN_CONSECUTIVE_HOURS,
    max_dispatch_skew_sec: float = DEFAULT_MAX_DISPATCH_SKEW_SEC,
    max_freshness_hours: float = DEFAULT_MAX_FRESHNESS_HOURS,
) -> dict[str, Any]:
    """對 Cloudflare Scheduled Events、GitHub Workflow Runs 與 Neon 六站驗證結果執行嚴格四向交叉核對。"""
    if min_consecutive_hours < 1:
        raise ValueError("min_consecutive_hours 必須 >= 1")
    if max_dispatch_skew_sec < 0:
        raise ValueError("max_dispatch_skew_sec 不可為負數")

    # 1) 過濾合法 Cloudflare Scheduled Event 紀錄
    valid_cf: list[tuple[datetime, Mapping[str, Any]]] = []
    rejected_cf: list[dict[str, Any]] = []
    for idx, ev in enumerate(cloudflare_events or ()):
        if not isinstance(ev, Mapping):
            rejected_cf.append({"index": idx, "reason": "non_object_event"})
            continue
        dt = _parse_utc(ev.get("scheduled_time_utc"))
        if dt is None:
            rejected_cf.append({"index": idx, "reason": "invalid_scheduled_time_utc"})
            continue
        if str(ev.get("cron") or "").strip() != expected_cron:
            rejected_cf.append({"index": idx, "scheduled_time_utc": dt.isoformat(), "reason": f"unexpected_cron:{ev.get('cron')!r}"})
            continue
        if ev.get("http_status") != 204 or isinstance(ev.get("http_status"), bool):
            rejected_cf.append({"index": idx, "scheduled_time_utc": dt.isoformat(), "reason": f"http_status_not_204:{ev.get('http_status')!r}"})
            continue
        valid_cf.append((dt, ev))
    valid_cf.sort(key=lambda item: item[0])

    # 2) 索引合法 GitHub workflow_dispatch runs（絕不單憑 trigger_source 跳過 Cloudflare 核對）
    parsed_gh: list[tuple[str, datetime, Mapping[str, Any]]] = []
    for run in github_runs or ():
        if not isinstance(run, Mapping):
            continue
        rid = str(run.get("run_id") or run.get("id") or "").strip()
        dt = _parse_utc(run.get("created_at"))
        actor = str(run.get("actor") or "").strip()
        if not rid or dt is None or not actor:
            continue
        if run.get("event") != "workflow_dispatch":
            continue
        if run.get("conclusion") != "success":
            continue
        parsed_gh.append((rid, dt, run))
    parsed_gh.sort(key=lambda item: item[1])

    # 3) 一對一時間窗關聯：Cloudflare Scheduled Event -> GitHub workflow_dispatch Run -> Neon 6-station verdict
    used_run_ids: set[str] = set()
    corroborated_slots: list[dict[str, Any]] = []
    unmatched_cf: list[dict[str, Any]] = []

    for cf_dt, cf_ev in valid_cf:
        matched_run: tuple[str, datetime, Mapping[str, Any], float] | None = None
        for rid, gh_dt, gh_run in parsed_gh:
            if rid in used_run_ids:
                continue
            skew = (gh_dt - cf_dt).total_seconds()
            if -5.0 <= skew <= max_dispatch_skew_sec:
                matched_run = (rid, gh_dt, gh_run, skew)
                break
        if matched_run is None:
            unmatched_cf.append({
                "scheduled_time_utc": cf_dt.isoformat(),
                "reason": "no_matching_github_workflow_dispatch_run_within_skew",
            })
            continue

        rid, gh_dt, gh_run, skew = matched_run
        used_run_ids.add(rid)
        neon_ok, neon_issues, neon_summary = _validate_neon_verdict_for_run(
            neon_verdicts_by_run_id.get(rid),
            max_freshness_hours=max_freshness_hours,
        )
        slot_hour = cf_dt.replace(minute=0, second=0, microsecond=0)
        entry = {
            "hour_slot_utc": slot_hour.isoformat(),
            "cloudflare_scheduled_time_utc": cf_dt.isoformat(),
            "cloudflare_cron": expected_cron,
            "cloudflare_http_status": 204,
            "github_run_id": rid,
            "github_created_at_utc": gh_dt.isoformat(),
            "github_actor": str(gh_run.get("actor")),
            "github_event": "workflow_dispatch",
            "dispatch_skew_seconds": round(skew, 2),
            "neon_verified": neon_ok,
            "neon_issues": neon_issues,
            "neon_summary": neon_summary,
        }
        corroborated_slots.append(entry)

    # 4) 計算通過全部三層之最長連續相鄰 UTC 整點長度
    verified_hours = sorted({
        _parse_utc(s["hour_slot_utc"])
        for s in corroborated_slots
        if s["neon_verified"] and _parse_utc(s["hour_slot_utc"]) is not None
    })
    max_streak = 0
    best_streak_hours: list[str] = []
    cur_streak: list[datetime] = []
    for h_dt in verified_hours:
        assert h_dt is not None
        if not cur_streak or h_dt == cur_streak[-1] + timedelta(hours=1):
            cur_streak.append(h_dt)
        else:
            cur_streak = [h_dt]
        if len(cur_streak) >= max_streak:
            max_streak = len(cur_streak)
            best_streak_hours = [x.isoformat() for x in cur_streak]

    passed = max_streak >= min_consecutive_hours
    diagnostics: list[str] = []
    if not valid_cf:
        diagnostics.append("no_valid_cloudflare_scheduled_events_provided")
    if unmatched_cf:
        diagnostics.append(f"unmatched_cloudflare_events:{len(unmatched_cf)}")
    failed_neon = [s["github_run_id"] for s in corroborated_slots if not s["neon_verified"]]
    if failed_neon:
        diagnostics.append(f"neon_verdict_failed_for_runs:{failed_neon}")
    if not passed:
        diagnostics.append(
            f"consecutive_verified_hours_below_threshold:{max_streak}<{min_consecutive_hours}"
        )

    return {
        "schema_version": "w6.g3_external_schedule_crosscheck.v1",
        "overall_status": "passed" if passed else "failed",
        "external_schedule_verified": passed,
        "trigger_source_input_is_untrusted": True,
        "cloudflare_best_effort_no_deterministic_sla": True,
        "expected_cron": expected_cron,
        "min_consecutive_hours": min_consecutive_hours,
        "max_consecutive_verified_hours": max_streak,
        "best_consecutive_hour_slots_utc": best_streak_hours,
        "corroborated_slots": corroborated_slots,
        "rejected_cloudflare_events": rejected_cf,
        "unmatched_cloudflare_events": unmatched_cf,
        "diagnostics": diagnostics,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard AI G3 外部排程四向交叉驗收工具（不信任單一 trigger_source 欄位，須提供 Cloudflare / GitHub / Neon 三方證據 JSON）。"
    )
    parser.add_argument("--input-json", required=True, help="包含 cloudflare_events、github_runs、neon_verdicts_by_run_id 之脫敏 JSON 檔案路徑")
    parser.add_argument("--min-consecutive-hours", type=int, default=DEFAULT_MIN_CONSECUTIVE_HOURS)
    parser.add_argument("--max-dispatch-skew-sec", type=float, default=DEFAULT_MAX_DISPATCH_SKEW_SEC)
    parser.add_argument("--max-freshness-hours", type=float, default=DEFAULT_MAX_FRESHNESS_HOURS)
    args = parser.parse_args(argv)

    raw = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
    report = evaluate_external_schedule_crosscheck(
        cloudflare_events=raw.get("cloudflare_events") or [],
        github_runs=raw.get("github_runs") or [],
        neon_verdicts_by_run_id=raw.get("neon_verdicts_by_run_id") or {},
        min_consecutive_hours=args.min_consecutive_hours,
        max_dispatch_skew_sec=args.max_dispatch_skew_sec,
        max_freshness_hours=args.max_freshness_hours,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["external_schedule_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
