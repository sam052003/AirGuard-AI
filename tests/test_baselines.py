"""W2 離線單元測試：PM2.5 1/3/6h Baseline、時間切分、防洩漏、缺值與公平指標計算。

全部使用合成資料，不讀取真實 .env 或官方原始檔。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from airguard.baselines import (
    DataLeakageError,
    assert_no_future_leakage,
    compute_chronological_splits,
    compute_regression_metrics,
    compute_skill_score,
    evaluate_station_baselines,
    load_hourly_pm25_source,
    main as baselines_cli_main,
    predict_persistence,
    predict_seasonal_naive,
)
from airguard.moenv import DataError, TW, UTC, parse_hourly_pm25


def _make_synthetic_daily_records(
    *,
    station_id: str = "999",
    start_date: str = "2026-10-01",
    num_days: int = 10,
    skip_days: set[int] | None = None,
    value_fn=None,
) -> list[dict]:
    """產生合成 AQX_P_13 寬表紀錄（每日 24 小時）。"""
    skip_days = skip_days or set()
    base = datetime.strptime(start_date, "%Y-%m-%d")
    records = []
    for d in range(num_days):
        if d in skip_days:
            continue
        day_str = (base + timedelta(days=d)).strftime("%Y-%m-%d")
        rec = {
            "SiteId": station_id,
            "SiteName": "示例測站（合成資料）",
            "ItemEngName": "PM2.5",
            "ItemName": "細懸浮微粒",
            "ItemUnit": "μg/m3",
            "MonitorDate": day_str,
        }
        for h in range(24):
            val = value_fn(d, h) if value_fn else float(10 + h)
            rec[f"MonitorValue{h:02d}"] = str(val)
        records.append(rec)
    return records


class BaselineTests(unittest.TestCase):
    def test_exact_1h_3h_6h_predictions_and_diurnal_skill(self):
        # 純週期訊號：y(day, hour) = 10 + 2 * hour（完全以 24 小時為週期重複）
        # 因此 Seasonal Naive (24h) 誤差必為 0（MAE=0, RMSE=0, Skill=1.0），
        # 而 Persistence 對於 h=1, 3, 6 必有可精確手算的非零誤差！
        records = _make_synthetic_daily_records(
            num_days=10,
            value_fn=lambda d, h: 10.0 + 2.0 * h,
        )
        rows = parse_hourly_pm25(records)
        report = evaluate_station_baselines(rows, rolling_folds=3)
        self.assertEqual(report["backtest_mode"], "reconstructed_from_observed_at")
        st = report["stations"][0]
        self.assertEqual(st["station_id"], "999")

        # 驗證 validation 與 test 上 Seasonal Naive 精確達到 MAE=0, RMSE=0, Skill=1.0
        for split_name in ("validation", "test"):
            for h_key in ("1h", "3h", "6h"):
                mc = st["metrics_by_split"][split_name][h_key]["matched_comparison"]
                self.assertGreater(mc["n_matched"], 0)
                self.assertEqual(mc["seasonal_naive_24h"]["mae_ug_m3"], 0.0)
                self.assertEqual(mc["seasonal_naive_24h"]["rmse_ug_m3"], 0.0)
                self.assertEqual(mc["seasonal_naive_24h"]["skill_mae"], 1.0)
                self.assertEqual(mc["seasonal_naive_24h"]["skill_reason"], "ok")
                self.assertGreater(mc["persistence"]["mae_ug_m3"], 0.0)
                self.assertEqual(mc["persistence"]["skill_mae"], 0.0)

        # 驗證單點預測公式：target = 2026-10-03 10:00+08:00 (= 2026-10-03 02:00Z)
        # h=3 -> origin = 2026-10-03 07:00+08:00 (value = 24.0)
        # seasonal source = target - 24h = 2026-10-02 10:00+08:00 (value = 30.0)
        series = {datetime.fromisoformat(r["observed_at_utc"]): r for r in rows}
        origin_dt = datetime(2026, 10, 3, 7, 0, tzinfo=TW).astimezone(UTC)
        p_val, p_err = predict_persistence(series, origin_dt, 3)
        s_val, s_err = predict_seasonal_naive(series, origin_dt, 3)
        self.assertIsNone(p_err)
        self.assertIsNone(s_err)
        self.assertEqual(p_val, 24.0)
        self.assertEqual(s_val, 30.0)

    def test_timestamp_gap_uses_real_timestamp_not_compressed_row_index(self):
        # 故意跳過第 1 天（day=1 -> 2026-10-02 完全缺漏未觀測）
        # 若誤用壓縮列索引偏移 -24，2026-10-03 05:00 會錯誤抓到 2026-10-01 05:00；
        # 正確依真實 timestamp 查詢 2026-10-02 05:00 必須回傳 (None, "unobserved_seasonal_lag")！
        records = _make_synthetic_daily_records(
            num_days=4,
            skip_days={1},
            value_fn=lambda d, h: float(100 * d + h),
        )
        rows = parse_hourly_pm25(records)
        series = {datetime.fromisoformat(r["observed_at_utc"]): r for r in rows}

        # target = 2026-10-03 05:00+08:00, h=1 -> origin = 04:00 (存在), target-24h = 2026-10-02 05:00 (整日缺漏)
        origin_dt = datetime(2026, 10, 3, 4, 0, tzinfo=TW).astimezone(UTC)
        p_val, p_err = predict_persistence(series, origin_dt, 1)
        s_val, s_err = predict_seasonal_naive(series, origin_dt, 1)
        self.assertEqual(p_val, 204.0)
        self.assertIsNone(p_err)
        self.assertIsNone(s_val)
        self.assertEqual(s_err, "unobserved_seasonal_lag")

        # target = 2026-10-03 01:00+08:00, h=3 -> origin = 2026-10-02 22:00 (整日缺漏)
        origin_missing = datetime(2026, 10, 2, 22, 0, tzinfo=TW).astimezone(UTC)
        p_val2, p_err2 = predict_persistence(series, origin_missing, 3)
        self.assertIsNone(p_val2)
        self.assertEqual(p_err2, "unobserved_origin")

    def test_future_leakage_guard_and_unsupported_horizons(self):
        t0 = datetime(2026, 10, 5, 0, 0, tzinfo=UTC)
        t_future = t0 + timedelta(hours=1)
        with self.assertRaises(DataLeakageError):
            assert_no_future_leakage(t_future, t0)

        series = {t0: {"quality_flag": "ok", "value_ug_m3": 15.0}}
        # 若 seasonal_period_hours < horizon_h（例如 period=4, h=6），source_at = t + 2h > t，必拋出 DataLeakageError
        with self.assertRaises(DataLeakageError):
            predict_seasonal_naive(series, t0, 6, seasonal_period_hours=4)

        # 不允許 1/3/6 以外之時距
        for bad_h in (0, 2, 4, 12, 24):
            with self.subTest(bad_h=bad_h):
                with self.assertRaises(ValueError):
                    predict_persistence(series, t0, bad_h)
                with self.assertRaises(ValueError):
                    predict_seasonal_naive(series, t0, bad_h)

    def test_chronological_split_boundaries_and_zero_test_leakage(self):
        # 10 天 = 240 小時：70% = 168h train (idx 0..167), 15% = 36h val (idx 168..203), 15% = 36h test (idx 204..239)
        records_a = _make_synthetic_daily_records(num_days=10, value_fn=lambda d, h: float(15 + (d % 3) + h))
        records_b = _make_synthetic_daily_records(
            num_days=10,
            # 僅將完全屬於 test 區間（idx >= 204）的數值大幅改成 500.0，確認 train 與 validation 指標絲毫不受影響
            value_fn=lambda d, h: 500.0 if (d * 24 + h) >= 204 else float(15 + (d % 3) + h),
        )
        rep_a = evaluate_station_baselines(parse_hourly_pm25(records_a), rolling_folds=3)
        rep_b = evaluate_station_baselines(parse_hourly_pm25(records_b), rolling_folds=3)
        st_a, st_b = rep_a["stations"][0], rep_b["stations"][0]

        # 驗證時間切分嚴格遞增且不重疊
        sp = st_a["splits"]
        self.assertEqual(sp["train"]["timeline_hours"], 168)
        self.assertEqual(sp["validation"]["timeline_hours"], 36)
        self.assertEqual(sp["test"]["timeline_hours"], 36)
        self.assertLess(sp["train"]["end_utc"], sp["validation"]["start_utc"])
        self.assertLess(sp["validation"]["end_utc"], sp["test"]["start_utc"])

        # train、validation 與 validation_rolling_origin 在修改 test 資料前後必須完全一致（結構性無未來洩漏）
        self.assertEqual(st_a["metrics_by_split"]["train"], st_b["metrics_by_split"]["train"])
        self.assertEqual(st_a["metrics_by_split"]["validation"], st_b["metrics_by_split"]["validation"])
        self.assertEqual(st_a["validation_rolling_origin"], st_b["validation_rolling_origin"])
        self.assertNotEqual(st_a["metrics_by_split"]["test"], st_b["metrics_by_split"]["test"])

        # 驗證 validation rolling-origin 3 折連續涵蓋全部 36 小時
        self.assertEqual(len(st_a["validation_rolling_origin"]), 3)
        self.assertEqual(sum(f["timeline_hours"] for f in st_a["validation_rolling_origin"]), 36)
        self.assertEqual(st_a["validation_rolling_origin"][0]["start_utc"], sp["validation"]["start_utc"])
        self.assertEqual(st_a["validation_rolling_origin"][-1]["end_utc"], sp["validation"]["end_utc"])

    def test_matched_pairs_fair_comparison_and_missing_handling(self):
        # 10 天資料，在 validation 期間故意於特定小時製造缺值與負值（invalid）
        def val_fn(d, h):
            if d == 7 and h == 5:
                return "--"  # missing
            if d == 7 and h == 6:
                return "-2"  # invalid
            return 20.0 + d + 0.5 * h

        rows = parse_hourly_pm25(_make_synthetic_daily_records(num_days=10, value_fn=val_fn))
        report = evaluate_station_baselines(rows, rolling_folds=2)
        h1 = report["stations"][0]["metrics_by_split"]["validation"]["1h"]

        # 缺值與無效目標不可計入 n_eligible
        self.assertEqual(h1["n_target_unavailable"], 2)
        self.assertEqual(h1["target_unavailable_reasons"]["missing_target"], 1)
        self.assertEqual(h1["target_unavailable_reasons"]["invalid_target"], 1)

        # validation 共 36 小時（idx 168..203），扣掉 d=7,h=5(173) 缺值與 d=7,h=6(174) 無效值後，n_eligible=34：
        # - Persistence 因 d=7,h=6 無效，在 target=d=7,h=7(175) 少 1 筆 -> n_pers=33
        # - Seasonal Naive 因 24h 後的 target=d=8,h=5(197), h=6(198) 仍在 validation 內且 lag 指向 d=7,h=5,6，少 2 筆 -> n_seas=32
        # - 兩者缺漏時點不同，共同有效樣本 matched_comparison 的 n_matched 必為 34 - 1 - 2 = 31
        n_pers = h1["models"]["persistence"]["n_predicted"]
        n_seas = h1["models"]["seasonal_naive_24h"]["n_predicted"]
        n_matched = h1["matched_comparison"]["n_matched"]
        self.assertEqual(h1["n_eligible"], 34)
        self.assertEqual(n_pers, 33)
        self.assertEqual(n_seas, 32)
        self.assertEqual(n_matched, 31)
        self.assertEqual(h1["models"]["persistence"]["skip_reasons"].get("invalid_origin"), 1)
        self.assertEqual(h1["models"]["seasonal_naive_24h"]["skip_reasons"].get("missing_seasonal_lag"), 1)
        self.assertEqual(h1["models"]["seasonal_naive_24h"]["skip_reasons"].get("invalid_seasonal_lag"), 1)

    def test_skill_zero_denominator_and_empty_matched_pairs(self):
        # 1) 常數序列：Persistence 與 Seasonal Naive MAE 均為 0 -> Skill 分母為 0，必須回傳 None + "zero_persistence_mae"
        const_rows = parse_hourly_pm25(_make_synthetic_daily_records(num_days=5, value_fn=lambda d, h: 12.0))
        const_report = evaluate_station_baselines(const_rows, rolling_folds=2)
        mc_test = const_report["stations"][0]["metrics_by_split"]["test"]["1h"]["matched_comparison"]
        self.assertEqual(mc_test["persistence"]["mae_ug_m3"], 0.0)
        self.assertIsNone(mc_test["seasonal_naive_24h"]["skill_mae"])
        self.assertEqual(mc_test["seasonal_naive_24h"]["skill_reason"], "zero_persistence_mae")

        # 2) 無共同有效樣本 -> 回傳 None + "no_matched_pairs"
        skill_empty, reason_empty = compute_skill_score(None, None, n_matched=0)
        self.assertIsNone(skill_empty)
        self.assertEqual(reason_empty, "no_matched_pairs")
        self.assertEqual(compute_regression_metrics([], []), {"mae_ug_m3": None, "rmse_ug_m3": None, "bias_ug_m3": None})

    def test_cli_end_to_end_on_raw_snapshot_and_dataset_mismatch_rejected(self):
        records = _make_synthetic_daily_records(num_days=6, value_fn=lambda d, h: 12.0 + h)
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            snap_dir = root / "snap_aqx_p_13"
            snap_dir.mkdir()
            page_bytes = json.dumps(records, ensure_ascii=False).encode("utf-8")
            page_sha = hashlib.sha256(page_bytes).hexdigest()
            (snap_dir / "page_0000_offset_0.json").write_bytes(page_bytes)
            manifest = {
                "source_id": "AQX_P_13",
                "source_url": "https://data.moenv.gov.tw/dataset/detail/AQX_P_13",
                "query_params_without_api_key": {"limit": 500, "offset": 0, "format": "JSON"},
                "retrieved_at_utc": "2026-12-01T00:00:00+00:00",
                "sha256": page_sha,
                "page_sha256s": [page_sha],
                "record_count": len(records),
                "station_id": "999",
                "pages": [{"page_index": 0, "offset": 0, "limit": 500, "file": "page_0000_offset_0.json", "sha256": page_sha}],
            }
            (snap_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            out_dir = root / "w2_out"
            stdout_buf = io.StringIO()
            with redirect_stdout(stdout_buf):
                rc = baselines_cli_main([
                    "--input", str(snap_dir),
                    "--station-id", "999",
                    "--rolling-folds", "2",
                    "--output-dir", str(out_dir),
                ])
            self.assertEqual(rc, 0)
            summary = json.loads(stdout_buf.getvalue())
            self.assertEqual(summary["stage"], "W2_PM25_BASELINES")
            self.assertEqual(summary["backtest_mode"], "reconstructed_from_observed_at")

            report_json = json.loads((out_dir / "w2_baseline_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report_json["data_provenance"][0]["sha256"], page_sha)
            self.assertEqual(report_json["experiment_metadata"]["parsing_options"]["max_valid_pm25_ug_m3"], 1000.0)
            with (out_dir / "w2_baseline_metrics.csv").open("r", encoding="utf-8") as fh:
                csv_rows = list(csv.DictReader(fh))
            # 1 station × 3 splits × 3 horizons × 2 scopes × 2 models = 36 rows
            self.assertEqual(len(csv_rows), 36)

            # 非 AQX_P_13 快照必須被拒絕
            bad_snap = root / "snap_aqx_p_432"
            bad_snap.mkdir()
            (bad_snap / "page_0000_offset_0.json").write_bytes(page_bytes)
            bad_manifest = dict(manifest, source_id="AQX_P_432")
            (bad_snap / "manifest.json").write_text(json.dumps(bad_manifest), encoding="utf-8")
            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                bad_rc = baselines_cli_main(["--input", str(bad_snap)])
            self.assertEqual(bad_rc, 1)
            self.assertIn("資料集不符", err_buf.getvalue())

            # JSONL 混入移動平均（非 hourly）必須被拒絕
            bad_jsonl = root / "bad_avg.jsonl"
            bad_jsonl.write_text(
                json.dumps({
                    "source_id": "AQX_P_13",
                    "station_id": "999",
                    "pollutant": "PM2.5",
                    "value_ug_m3": 10.0,
                    "quality_flag": "ok",
                    "observed_at_utc": "2026-10-01T00:00:00+00:00",
                    "averaging_window": "moving_avg_24h",
                }) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(DataError, "averaging_window"):
                load_hourly_pm25_source(bad_jsonl)


if __name__ == "__main__":
    unittest.main()
