"""W2 離線單元測試：PM2.5 1/3/6h Baseline、來源真偽、Frozen Test、防洩漏、QC 驗證與指標計算。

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
from datetime import datetime, timedelta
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

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "data" / "fixtures"


def _make_synthetic_daily_records(
    *,
    station_id: str = "999",
    station_name: str = "示例測站（合成資料）",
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
            "SiteName": station_name,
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


def _write_snapshot_dir(
    snap_dir: Path,
    records: list[dict],
    *,
    source_id: str = "AQX_P_13",
    station_id: str = "999",
    extra_manifest: dict | None = None,
) -> str:
    snap_dir.mkdir(parents=True, exist_ok=True)
    page_bytes = json.dumps(records, ensure_ascii=False).encode("utf-8")
    page_sha = hashlib.sha256(page_bytes).hexdigest()
    (snap_dir / "page_0000_offset_0.json").write_bytes(page_bytes)
    manifest = {
        "source_id": source_id,
        "source_url": f"https://data.moenv.gov.tw/dataset/detail/{source_id}",
        "query_params_without_api_key": {"limit": 500, "offset": 0, "format": "JSON"},
        "retrieved_at_utc": "2026-12-01T00:00:00+00:00",
        "sha256": page_sha,
        "page_sha256s": [page_sha],
        "record_count": len(records),
        "station_id": station_id,
        "pages": [
            {"page_index": 0, "offset": 0, "limit": 500, "file": "page_0000_offset_0.json", "sha256": page_sha}
        ],
    }
    if extra_manifest:
        manifest.update(extra_manifest)
    (snap_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return page_sha


class BaselineTests(unittest.TestCase):
    def test_exact_1h_3h_6h_predictions_and_diurnal_skill(self):
        # 純週期訊號：y(day, hour) = 10 + 2 * hour（完全以 24 小時為週期重複）
        # Seasonal Naive (24h) 誤差必為 0（MAE=0, RMSE=0, Skill=1.0），
        # Persistence 對於 h=1, 3, 6 必有非零誤差。
        records = _make_synthetic_daily_records(
            num_days=10,
            value_fn=lambda d, h: 10.0 + 2.0 * h,
        )
        rows = parse_hourly_pm25(records)

        # 1) 預設 evaluate_test=False：僅評分 train 與 validation，test 保持密封
        dev_report = evaluate_station_baselines(rows, rolling_folds=3)
        self.assertEqual(dev_report["evaluation_phase"], "development_validation_only")
        self.assertFalse(dev_report["test_split_unsealed"])
        self.assertEqual(dev_report["stations"][0]["metrics_by_split"]["test"]["status"], "sealed_not_evaluated")

        # 2) 明示 evaluate_test=True：解封並評分 test
        report = evaluate_station_baselines(rows, rolling_folds=3, evaluate_test=True)
        self.assertEqual(report["backtest_mode"], "reconstructed_from_observed_at")
        self.assertEqual(report["evaluation_phase"], "final_holdout_test_unsealed")
        self.assertTrue(report["test_split_unsealed"])
        st = report["stations"][0]
        self.assertEqual(st["station_id"], "999")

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

        series = {datetime.fromisoformat(r["observed_at_utc"]): r for r in rows}
        origin_dt = datetime(2026, 10, 3, 7, 0, tzinfo=TW).astimezone(UTC)
        p_val, p_err = predict_persistence(series, origin_dt, 3)
        s_val, s_err = predict_seasonal_naive(series, origin_dt, 3)
        self.assertIsNone(p_err)
        self.assertIsNone(s_err)
        self.assertEqual(p_val, 24.0)
        self.assertEqual(s_val, 30.0)

    def test_timestamp_gap_uses_real_timestamp_not_compressed_row_index(self):
        records = _make_synthetic_daily_records(
            num_days=4,
            skip_days={1},
            value_fn=lambda d, h: float(100 * d + h),
        )
        rows = parse_hourly_pm25(records)
        series = {datetime.fromisoformat(r["observed_at_utc"]): r for r in rows}

        origin_dt = datetime(2026, 10, 3, 4, 0, tzinfo=TW).astimezone(UTC)
        p_val, p_err = predict_persistence(series, origin_dt, 1)
        s_val, s_err = predict_seasonal_naive(series, origin_dt, 1)
        self.assertEqual(p_val, 204.0)
        self.assertIsNone(p_err)
        self.assertIsNone(s_val)
        self.assertEqual(s_err, "unobserved_seasonal_lag")

        origin_missing = datetime(2026, 10, 2, 22, 0, tzinfo=TW).astimezone(UTC)
        p_val2, p_err2 = predict_persistence(series, origin_missing, 3)
        self.assertIsNone(p_val2)
        self.assertEqual(p_err2, "unobserved_origin")

    def test_future_leakage_guard_naive_datetime_and_unsupported_horizons(self):
        t0 = datetime(2026, 10, 5, 0, 0, tzinfo=UTC)
        t_future = t0 + timedelta(hours=1)
        with self.assertRaises(DataLeakageError):
            assert_no_future_leakage(t_future, t0)

        # 公開函式入口必須拒絕 naive datetime（不可依機器本地時區推定）
        naive_dt = datetime(2026, 10, 5, 0, 0)
        series = {t0: {"quality_flag": "ok", "value_ug_m3": 15.0}}
        with self.assertRaisesRegex(DataError, "時區"):
            predict_persistence(series, naive_dt, 1)
        with self.assertRaisesRegex(DataError, "時區"):
            predict_seasonal_naive(series, naive_dt, 1)
        with self.assertRaisesRegex(DataError, "時區"):
            assert_no_future_leakage(naive_dt, t0)
        with self.assertRaisesRegex(DataError, "時區"):
            compute_chronological_splits(naive_dt, t0 + timedelta(days=5))

        # 季節週期小於 horizon 導致 source_at > origin_at 時必須拋出 DataLeakageError
        with self.assertRaises(DataLeakageError):
            predict_seasonal_naive(series, t0, 6, seasonal_period_hours=4)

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
            value_fn=lambda d, h: 500.0 if (d * 24 + h) >= 204 else float(15 + (d % 3) + h),
        )
        rep_a = evaluate_station_baselines(parse_hourly_pm25(records_a), rolling_folds=3, evaluate_test=True)
        rep_b = evaluate_station_baselines(parse_hourly_pm25(records_b), rolling_folds=3, evaluate_test=True)
        st_a, st_b = rep_a["stations"][0], rep_b["stations"][0]

        sp = st_a["splits"]
        self.assertEqual(sp["train"]["timeline_hours"], 168)
        self.assertEqual(sp["validation"]["timeline_hours"], 36)
        self.assertEqual(sp["test"]["timeline_hours"], 36)
        self.assertLess(sp["train"]["end_utc"], sp["validation"]["start_utc"])
        self.assertLess(sp["validation"]["end_utc"], sp["test"]["start_utc"])

        self.assertEqual(st_a["metrics_by_split"]["train"], st_b["metrics_by_split"]["train"])
        self.assertEqual(st_a["metrics_by_split"]["validation"], st_b["metrics_by_split"]["validation"])
        self.assertEqual(st_a["validation_rolling_origin"], st_b["validation_rolling_origin"])
        self.assertNotEqual(st_a["metrics_by_split"]["test"], st_b["metrics_by_split"]["test"])

        self.assertEqual(len(st_a["validation_rolling_origin"]), 3)
        self.assertEqual(sum(f["timeline_hours"] for f in st_a["validation_rolling_origin"]), 36)
        self.assertEqual(st_a["validation_rolling_origin"][0]["start_utc"], sp["validation"]["start_utc"])
        self.assertEqual(st_a["validation_rolling_origin"][-1]["end_utc"], sp["validation"]["end_utc"])

    def test_matched_pairs_fair_comparison_and_missing_handling(self):
        def val_fn(d, h):
            if d == 7 and h == 5:
                return "--"
            if d == 7 and h == 6:
                return "-2"
            return 20.0 + d + 0.5 * h

        rows = parse_hourly_pm25(_make_synthetic_daily_records(num_days=10, value_fn=val_fn))
        report = evaluate_station_baselines(rows, rolling_folds=2)
        h1 = report["stations"][0]["metrics_by_split"]["validation"]["1h"]

        self.assertEqual(h1["n_target_unavailable"], 2)
        self.assertEqual(h1["target_unavailable_reasons"]["missing_target"], 1)
        self.assertEqual(h1["target_unavailable_reasons"]["invalid_target"], 1)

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

    def test_skill_zero_denominator_empty_pairs_and_non_finite_metric_rejection(self):
        const_rows = parse_hourly_pm25(_make_synthetic_daily_records(num_days=5, value_fn=lambda d, h: 12.0))
        const_report = evaluate_station_baselines(const_rows, rolling_folds=2, evaluate_test=True)
        mc_test = const_report["stations"][0]["metrics_by_split"]["test"]["1h"]["matched_comparison"]
        self.assertEqual(mc_test["persistence"]["mae_ug_m3"], 0.0)
        self.assertIsNone(mc_test["seasonal_naive_24h"]["skill_mae"])
        self.assertEqual(mc_test["seasonal_naive_24h"]["skill_reason"], "zero_persistence_mae")

        skill_empty, reason_empty = compute_skill_score(None, None, n_matched=0)
        self.assertIsNone(skill_empty)
        self.assertEqual(reason_empty, "no_matched_pairs")
        self.assertEqual(compute_regression_metrics([], []), {"mae_ug_m3": None, "rmse_ug_m3": None, "bias_ug_m3": None})

        with self.assertRaises(DataError):
            compute_regression_metrics([10.0], [float("nan")])
        with self.assertRaises(DataError):
            compute_regression_metrics([float("inf")], [10.0])

    def test_source_origin_distinguishes_synthetic_local_unverified_and_official_snapshot(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)

            # 1) 合成 fixture（data/fixtures/aqx_p_13_synthetic.json）絕不可標記為官方已驗證來源
            syn_out = root / "syn_out"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = baselines_cli_main([
                    "--input", str(FIXTURES_DIR / "aqx_p_13_synthetic.json"),
                    "--output-dir", str(syn_out),
                ])
            self.assertEqual(rc, 0)
            syn_report = json.loads((syn_out / "w2_baseline_report.json").read_text(encoding="utf-8"))
            self.assertEqual(syn_report["data_origin"], "synthetic")
            self.assertFalse(syn_report["official_verified"])
            self.assertEqual(syn_report["data_provenance"][0]["data_origin"], "synthetic")
            self.assertEqual(syn_report["data_provenance"][0]["source_id"], "synthetic_aqx_p_13")
            self.assertIsNone(syn_report["data_provenance"][0]["source_url"])

            # 2) 一般本機未驗證 JSON 檔（非 fixtures、名稱非合成）必須標記為 local_unverified 且不可偽造官方 URL
            plain_json = root / "local_data.json"
            plain_records = _make_synthetic_daily_records(station_id="32", station_name="西屯", num_days=5)
            plain_json.write_text(json.dumps(plain_records, ensure_ascii=False), encoding="utf-8")
            _, plain_prov, _ = load_hourly_pm25_source(plain_json)
            self.assertEqual(plain_prov["data_origin"], "local_unverified")
            self.assertFalse(plain_prov["official_verified"])
            self.assertIsNone(plain_prov["source_url"])

            # 嘗試強制 --source-kind official_snapshot 於一般 JSON 必須失敗
            with self.assertRaises(DataError):
                load_hourly_pm25_source(plain_json, source_kind="official_snapshot")

            # 3) 具 manifest + page bytes SHA256 驗證之非合成原始快照才可標記 official_snapshot_verified
            snap_dir = root / "verified_snap"
            _write_snapshot_dir(snap_dir, plain_records, station_id="32")
            _, snap_prov, _ = load_hourly_pm25_source(snap_dir)
            self.assertEqual(snap_prov["data_origin"], "official_snapshot_verified")
            self.assertTrue(snap_prov["official_verified"])
            self.assertEqual(snap_prov["source_id"], "AQX_P_13")
            self.assertEqual(snap_prov["source_url"], "https://data.moenv.gov.tw/dataset/detail/AQX_P_13")

            # 若快照內為合成站點，即使有 manifest 也必須標為 synthetic 且拒絕強制 official_snapshot
            syn_snap = root / "syn_snap"
            _write_snapshot_dir(syn_snap, _make_synthetic_daily_records(num_days=5), station_id="999")
            _, syn_snap_prov, _ = load_hourly_pm25_source(syn_snap)
            self.assertEqual(syn_snap_prov["data_origin"], "synthetic")
            self.assertFalse(syn_snap_prov["official_verified"])
            with self.assertRaises(DataError):
                load_hourly_pm25_source(syn_snap, source_kind="official_snapshot")

    def test_frozen_split_manifest_default_sealed_test_and_artifacts_in_written_json(self):
        records = _make_synthetic_daily_records(num_days=6, value_fn=lambda d, h: 12.0 + h)
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            snap_dir = root / "snap_aqx_p_13"
            page_sha = _write_snapshot_dir(snap_dir, records, station_id="999")
            split_manifest_path = root / "frozen_split_manifest.json"
            dev_out = root / "w2_dev"

            # 1) 預設模式（不加 --evaluate-test）：test 密封，並寫出 split manifest 與完整 artifacts
            dev_buf = io.StringIO()
            with redirect_stdout(dev_buf):
                rc_dev = baselines_cli_main([
                    "--input", str(snap_dir),
                    "--station-id", "999",
                    "--rolling-folds", "2",
                    "--save-split-manifest", str(split_manifest_path),
                    "--output-dir", str(dev_out),
                ])
            self.assertEqual(rc_dev, 0)
            dev_json_path = dev_out / "w2_baseline_report.json"
            dev_report = json.loads(dev_json_path.read_text(encoding="utf-8"))
            self.assertEqual(dev_report["evaluation_phase"], "development_validation_only")
            self.assertFalse(dev_report["test_split_unsealed"])
            self.assertEqual(dev_report["stations"][0]["metrics_by_split"]["test"]["status"], "sealed_not_evaluated")
            # 驗證磁碟上寫入的 JSON 報告已包含完整 artifacts 欄位
            self.assertEqual(dev_report["artifacts"]["report_json"], str(dev_json_path))
            self.assertEqual(dev_report["artifacts"]["metrics_csv"], str(dev_out / "w2_baseline_metrics.csv"))
            self.assertEqual(dev_report["artifacts"]["split_manifest"], str(split_manifest_path))
            with (dev_out / "w2_baseline_metrics.csv").open("r", encoding="utf-8") as fh:
                dev_csv = list(csv.DictReader(fh))
            # 僅含 train + validation（2 splits × 3 horizons × 2 scopes × 2 models = 24 rows，不含 test）
            self.assertEqual(len(dev_csv), 24)
            self.assertTrue(all(r["split"] != "test" for r in dev_csv))

            # 2) 使用相同快照、切分比例與 QC 門檻並明示 --evaluate-test + --split-manifest -> 通過並解封 test
            final_out = root / "w2_final"
            final_buf = io.StringIO()
            with redirect_stdout(final_buf):
                rc_final = baselines_cli_main([
                    "--input", str(snap_dir),
                    "--station-id", "999",
                    "--rolling-folds", "2",
                    "--split-manifest", str(split_manifest_path),
                    "--evaluate-test",
                    "--output-dir", str(final_out),
                ])
            self.assertEqual(rc_final, 0)
            final_report = json.loads((final_out / "w2_baseline_report.json").read_text(encoding="utf-8"))
            self.assertEqual(final_report["data_provenance"][0]["sha256"], page_sha)
            self.assertTrue(final_report["test_split_unsealed"])
            self.assertTrue(final_report["experiment_metadata"]["split_manifest_verification"]["verified"])
            with (final_out / "w2_baseline_metrics.csv").open("r", encoding="utf-8") as fh:
                final_csv = list(csv.DictReader(fh))
            self.assertEqual(len(final_csv), 36)

            # 3) 調整切分比例 -> 必須觸發 Frozen Split Manifest 不一致拒絕
            err_ratio = io.StringIO()
            with redirect_stderr(err_ratio):
                rc_ratio = baselines_cli_main([
                    "--input", str(snap_dir),
                    "--station-id", "999",
                    "--train-ratio", "0.60",
                    "--val-ratio", "0.20",
                    "--test-ratio", "0.20",
                    "--rolling-folds", "2",
                    "--split-manifest", str(split_manifest_path),
                ])
            self.assertEqual(rc_ratio, 1)
            self.assertIn("切分設定不符", err_ratio.getvalue())

            # 4) 調整 QC 門檻 -> 必須觸發 Frozen Split Manifest 不一致拒絕
            err_qc = io.StringIO()
            with redirect_stderr(err_qc):
                rc_qc = baselines_cli_main([
                    "--input", str(snap_dir),
                    "--station-id", "999",
                    "--max-pm25", "500",
                    "--rolling-folds", "2",
                    "--split-manifest", str(split_manifest_path),
                ])
            self.assertEqual(rc_qc, 1)
            self.assertIn("QC 參數不符", err_qc.getvalue())

            # 5) 更換原始快照內容（SHA256 改變）-> 必須觸發 Frozen Split Manifest 不一致拒絕
            snap_dir_v2 = root / "snap_aqx_p_13_v2"
            records_v2 = _make_synthetic_daily_records(num_days=6, value_fn=lambda d, h: 15.0 + h)
            _write_snapshot_dir(snap_dir_v2, records_v2, station_id="999")
            err_sha = io.StringIO()
            with redirect_stderr(err_sha):
                rc_sha = baselines_cli_main([
                    "--input", str(snap_dir_v2),
                    "--station-id", "999",
                    "--rolling-folds", "2",
                    "--split-manifest", str(split_manifest_path),
                ])
            self.assertEqual(rc_sha, 1)
            self.assertIn("SHA256 不符", err_sha.getvalue())

            # 6) 非 AQX_P_13 快照與非 hourly JSONL 必須被拒絕
            bad_snap = root / "snap_aqx_p_432"
            _write_snapshot_dir(bad_snap, records, source_id="AQX_P_432", station_id="999")
            err_ds = io.StringIO()
            with redirect_stderr(err_ds):
                rc_ds = baselines_cli_main(["--input", str(bad_snap)])
            self.assertEqual(rc_ds, 1)
            self.assertIn("資料集不符", err_ds.getvalue())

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

    def test_w2_cli_rejects_nan_inf_negative_max_pm25_and_emits_strict_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "qc_nan_probe"
            for bad_arg in ("NaN", "Infinity", "-Infinity", "-10", "0"):
                with self.subTest(bad_arg=bad_arg):
                    err_buf = io.StringIO()
                    with redirect_stderr(err_buf):
                        rc = baselines_cli_main([
                            "--input", str(FIXTURES_DIR / "aqx_p_13_synthetic.json"),
                            f"--max-pm25={bad_arg}",
                            "--output-dir", str(out_dir),
                        ])
                    self.assertEqual(rc, 1)
                    self.assertFalse((out_dir / "w2_baseline_report.json").exists())

            # 正常值與 --disable-max-pm25 可正常執行且產生合法 JSON
            ok_dir = Path(tmpdir) / "qc_disable_ok"
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc_ok = baselines_cli_main([
                    "--input", str(FIXTURES_DIR / "aqx_p_13_synthetic.json"),
                    "--disable-max-pm25",
                    "--output-dir", str(ok_dir),
                ])
            self.assertEqual(rc_ok, 0)
            rep = json.loads((ok_dir / "w2_baseline_report.json").read_text(encoding="utf-8"))
            self.assertIsNone(rep["qc_thresholds"]["max_valid_pm25_ug_m3"])


if __name__ == "__main__":
    unittest.main()
