"""W2 離線單元測試：PM2.5 1/3/6h Baseline、完整性與來源分離、Frozen Test 鎖定、多來源 SHA、防洩漏與指標計算。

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
    SPLIT_MANIFEST_VERSION,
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

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = REPO_ROOT / "data" / "fixtures"
EXPERIMENTS_DIR = REPO_ROOT / "experiments"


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
        records = _make_synthetic_daily_records(
            num_days=10,
            value_fn=lambda d, h: 10.0 + 2.0 * h,
        )
        rows = parse_hourly_pm25(records)

        dev_report = evaluate_station_baselines(rows, rolling_folds=3)
        self.assertEqual(dev_report["evaluation_phase"], "development_validation_only")
        self.assertFalse(dev_report["test_split_unsealed"])
        self.assertEqual(dev_report["stations"][0]["metrics_by_split"]["test"]["status"], "sealed_not_evaluated")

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

        with self.assertRaises(DataLeakageError):
            predict_seasonal_naive(series, t0, 6, seasonal_period_hours=4)

        for bad_h in (0, 2, 4, 12, 24):
            with self.subTest(bad_h=bad_h):
                with self.assertRaises(ValueError):
                    predict_persistence(series, t0, bad_h)
                with self.assertRaises(ValueError):
                    predict_seasonal_naive(series, t0, bad_h)

    def test_chronological_split_boundaries_and_zero_test_leakage(self):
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

    def test_integrity_and_official_origin_evidence_are_strictly_separated(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)

            # 1) 合成 fixture：檔案完整性 False、官方來源獨立驗證 False、evidence=synthetic_test_data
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
            self.assertFalse(syn_report["snapshot_integrity_verified"])
            self.assertFalse(syn_report["official_origin_independently_verified"])
            self.assertEqual(syn_report["official_origin_evidence"], "synthetic_test_data")
            self.assertIsNone(syn_report["data_provenance"][0]["source_url"])

            # 2) 一般本機未驗證 JSON：無快照完整性，也無官方來源證據
            plain_json = root / "local_data.json"
            plain_records = _make_synthetic_daily_records(station_id="32", station_name="西屯", num_days=5)
            plain_json.write_text(json.dumps(plain_records, ensure_ascii=False), encoding="utf-8")
            _, plain_prov, _ = load_hourly_pm25_source(plain_json)
            self.assertEqual(plain_prov["data_origin"], "local_unverified")
            self.assertFalse(plain_prov["snapshot_integrity_verified"])
            self.assertFalse(plain_prov["official_origin_independently_verified"])
            self.assertEqual(plain_prov["official_origin_evidence"], "none_unverified_local_file")
            self.assertIsNone(plain_prov["source_url"])

            with self.assertRaises(DataError):
                load_hourly_pm25_source(plain_json, source_kind="local_snapshot")

            # 3) 自製的「西屯」本機快照（無 MOENVClient 擷取中繼資料）：
            #    僅通過本地檔案完整性檢查（snapshot_integrity_verified=True），絕不冒稱已獨立核實官方來源！
            crafted_snap = root / "crafted_xitun_snap"
            _write_snapshot_dir(crafted_snap, plain_records, station_id="32")
            _, crafted_prov, _ = load_hourly_pm25_source(crafted_snap)
            self.assertEqual(crafted_prov["data_origin"], "local_snapshot_integrity_verified")
            self.assertTrue(crafted_prov["snapshot_integrity_verified"])
            self.assertFalse(crafted_prov["official_origin_independently_verified"])
            self.assertEqual(crafted_prov["official_origin_evidence"], "unverified_local_manifest_claim")
            self.assertIsNone(crafted_prov["source_url"])

            # 4) 具 MOENVClient 擷取紀錄之快照：標記為「自述本機擷取、非獨立加密簽章驗證」
            client_snap = root / "moenv_client_snap"
            _write_snapshot_dir(
                client_snap,
                plain_records,
                station_id="32",
                extra_manifest={
                    "capture_metadata": {
                        "tool": "airguard.MOENVClient",
                        "endpoint_host": "data.moenv.gov.tw",
                        "transport": "https",
                        "signed_by_moenv": False,
                    }
                },
            )
            _, client_prov, _ = load_hourly_pm25_source(client_snap)
            self.assertEqual(client_prov["data_origin"], "local_snapshot_integrity_verified")
            self.assertTrue(client_prov["snapshot_integrity_verified"])
            self.assertFalse(client_prov["official_origin_independently_verified"])
            self.assertEqual(
                client_prov["official_origin_evidence"],
                "self_recorded_moenv_capture_not_independently_verified",
            )

    def test_frozen_test_requires_manifest_and_blocks_unlocked_unseal(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            unlocked_out = root / "unlocked_probe"

            # 1) 重現 Review 反例：無 --split-manifest 直接 --evaluate-test 必須以 exit=1 拒絕且不產出檔案
            err_no_manifest = io.StringIO()
            with redirect_stderr(err_no_manifest):
                rc_no_manifest = baselines_cli_main([
                    "--input", str(FIXTURES_DIR / "aqx_p_13_synthetic.json"),
                    "--train-ratio", "0.60",
                    "--val-ratio", "0.20",
                    "--test-ratio", "0.20",
                    "--evaluate-test",
                    "--output-dir", str(unlocked_out),
                ])
            self.assertEqual(rc_no_manifest, 1)
            self.assertIn("--split-manifest", err_no_manifest.getvalue())
            self.assertFalse((unlocked_out / "w2_baseline_report.json").exists())

            # 2) 禁止同時 --evaluate-test 與 --save-split-manifest（不可在解封時順便改鎖）
            snap_dir = root / "snap_single"
            _write_snapshot_dir(snap_dir, _make_synthetic_daily_records(num_days=6), station_id="999")
            manifest_path = root / "frozen_split.json"
            err_both = io.StringIO()
            with redirect_stderr(err_both):
                rc_both = baselines_cli_main([
                    "--input", str(snap_dir),
                    "--station-id", "999",
                    "--save-split-manifest", str(manifest_path),
                    "--split-manifest", str(manifest_path),
                    "--evaluate-test",
                ])
            self.assertEqual(rc_both, 1)
            self.assertIn("--save-split-manifest", err_both.getvalue())

    def test_multi_source_sha_and_station_set_verification_in_split_manifest(self):
        # 同一測站 999 拆為兩份快照：A (Oct 1..3) 與 B (Oct 4..6)
        # 驗證修改第一份 A（但保持 B 完全相同、首尾日期與切分邊界皆不變）時，Manifest 必須偵測並拒絕！
        recs_a = _make_synthetic_daily_records(
            station_id="999", start_date="2026-10-01", num_days=3, value_fn=lambda d, h: 10.0 + h
        )
        recs_b = _make_synthetic_daily_records(
            station_id="999", start_date="2026-10-04", num_days=3, value_fn=lambda d, h: 15.0 + h
        )
        recs_a_modified = _make_synthetic_daily_records(
            station_id="999",
            start_date="2026-10-01",
            num_days=3,
            # 只修改中間一天（d=1, h=12）的單一數值，首尾時間戳完全相同
            value_fn=lambda d, h: 88.0 if (d == 1 and h == 12) else (10.0 + h),
        )
        recs_extra_station = _make_synthetic_daily_records(
            station_id="998", start_date="2026-10-01", num_days=6, value_fn=lambda d, h: 20.0 + h
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            snap_a = root / "snap_a"
            snap_b = root / "snap_b"
            snap_a_mod = root / "snap_a_mod"
            snap_998 = root / "snap_998"
            sha_a = _write_snapshot_dir(snap_a, recs_a, station_id="999")
            sha_b = _write_snapshot_dir(snap_b, recs_b, station_id="999")
            _write_snapshot_dir(snap_a_mod, recs_a_modified, station_id="999")
            _write_snapshot_dir(snap_998, recs_extra_station, station_id="998")

            manifest_path = root / "multi_source_manifest.json"
            dev_out = root / "dev_out"
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc_dev = baselines_cli_main([
                    "--input", str(snap_a), str(snap_b),
                    "--rolling-folds", "2",
                    "--save-split-manifest", str(manifest_path),
                    "--output-dir", str(dev_out),
                ])
            self.assertEqual(rc_dev, 0)
            saved_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_manifest["manifest_version"], SPLIT_MANIFEST_VERSION)
            self.assertEqual(saved_manifest["all_source_sha256s"], sorted([sha_a, sha_b]))
            self.assertEqual(saved_manifest["stations"]["999"]["source_sha256s"], sorted([sha_a, sha_b]))
            self.assertEqual(len(saved_manifest["stations"]["999"]["canonical_series_sha256"]), 64)

            # 1) 原始 A + B 搭配 --split-manifest + --evaluate-test 通過且產出完整 artifacts
            final_out = root / "final_out"
            final_buf = io.StringIO()
            with redirect_stdout(final_buf):
                rc_ok = baselines_cli_main([
                    "--input", str(snap_a), str(snap_b),
                    "--rolling-folds", "2",
                    "--split-manifest", str(manifest_path),
                    "--evaluate-test",
                    "--output-dir", str(final_out),
                ])
            self.assertEqual(rc_ok, 0)
            final_json = json.loads((final_out / "w2_baseline_report.json").read_text(encoding="utf-8"))
            self.assertTrue(final_json["test_split_unsealed"])
            self.assertEqual(final_json["artifacts"]["report_json"], str(final_out / "w2_baseline_report.json"))
            with (final_out / "w2_baseline_metrics.csv").open("r", encoding="utf-8") as fh:
                self.assertEqual(len(list(csv.DictReader(fh))), 36)

            # 2) 修改第一份快照 A 但不改第二份 B（首尾日期與切分完全相同）-> 必須偵測 SHA 不一致並拒絕解封 Test
            mod_out = root / "mod_out"
            err_mod = io.StringIO()
            with redirect_stderr(err_mod):
                rc_mod = baselines_cli_main([
                    "--input", str(snap_a_mod), str(snap_b),
                    "--rolling-folds", "2",
                    "--split-manifest", str(manifest_path),
                    "--evaluate-test",
                    "--output-dir", str(mod_out),
                ])
            self.assertEqual(rc_mod, 1)
            self.assertIn("SHA256", err_mod.getvalue())
            self.assertFalse((mod_out / "w2_baseline_report.json").exists())

            # 3) 新增未鎖定站點 998 -> 站點集合不符，必須拒絕
            err_add = io.StringIO()
            with redirect_stderr(err_add):
                rc_add = baselines_cli_main([
                    "--input", str(snap_a), str(snap_b), str(snap_998),
                    "--rolling-folds", "2",
                    "--split-manifest", str(manifest_path),
                    "--evaluate-test",
                ])
            self.assertEqual(rc_add, 1)
            self.assertIn("站點集合不符", err_add.getvalue())

            # 4) 鎖定兩站 (998 + 999) 後移除其中一站 (只跑 999) -> 站點集合不符，必須拒絕
            two_station_manifest = root / "two_station_manifest.json"
            with redirect_stdout(io.StringIO()):
                rc_two = baselines_cli_main([
                    "--input", str(snap_a), str(snap_b), str(snap_998),
                    "--rolling-folds", "2",
                    "--save-split-manifest", str(two_station_manifest),
                ])
            self.assertEqual(rc_two, 0)
            err_rem = io.StringIO()
            with redirect_stderr(err_rem):
                rc_rem = baselines_cli_main([
                    "--input", str(snap_a), str(snap_b),
                    "--rolling-folds", "2",
                    "--split-manifest", str(two_station_manifest),
                    "--evaluate-test",
                ])
            self.assertEqual(rc_rem, 1)
            self.assertIn("站點集合不符", err_rem.getvalue())

            # 5) 調整比例或 QC 門檻 -> 必須拒絕
            err_ratio = io.StringIO()
            with redirect_stderr(err_ratio):
                rc_ratio = baselines_cli_main([
                    "--input", str(snap_a), str(snap_b),
                    "--train-ratio", "0.60", "--val-ratio", "0.20", "--test-ratio", "0.20",
                    "--rolling-folds", "2",
                    "--split-manifest", str(manifest_path),
                    "--evaluate-test",
                ])
            self.assertEqual(rc_ratio, 1)
            self.assertIn("切分設定不符", err_ratio.getvalue())

            err_qc = io.StringIO()
            with redirect_stderr(err_qc):
                rc_qc = baselines_cli_main([
                    "--input", str(snap_a), str(snap_b),
                    "--max-pm25", "500",
                    "--rolling-folds", "2",
                    "--split-manifest", str(manifest_path),
                    "--evaluate-test",
                ])
            self.assertEqual(rc_qc, 1)
            self.assertIn("QC 參數不符", err_qc.getvalue())

    def test_w2_cli_rejects_nan_inf_negative_max_pm25_and_bad_inputs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            out_dir = root / "qc_nan_probe"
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

            ok_dir = root / "qc_disable_ok"
            with redirect_stdout(io.StringIO()):
                rc_ok = baselines_cli_main([
                    "--input", str(FIXTURES_DIR / "aqx_p_13_synthetic.json"),
                    "--disable-max-pm25",
                    "--output-dir", str(ok_dir),
                ])
            self.assertEqual(rc_ok, 0)
            rep = json.loads((ok_dir / "w2_baseline_report.json").read_text(encoding="utf-8"))
            self.assertIsNone(rep["qc_thresholds"]["max_valid_pm25_ug_m3"])

            # 非 AQX_P_13 快照與非 hourly JSONL 必須拒絕
            bad_snap = root / "snap_aqx_p_432"
            _write_snapshot_dir(bad_snap, _make_synthetic_daily_records(num_days=4), source_id="AQX_P_432")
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

    def test_versioned_w2_frozen_split_manifests_are_sanitized_and_valid(self):
        for name, expected_stations in (
            ("w2_frozen_split_manifest_site32.json", ["32"]),
            ("w2_frozen_split_manifest_taichung6.json", ["28", "29", "30", "31", "32", "88"]),
        ):
            path = EXPERIMENTS_DIR / name
            with self.subTest(manifest=name):
                raw_text = path.read_text(encoding="utf-8")
                self.assertNotIn("api_key", raw_text.lower())
                self.assertNotIn("MOENV_API_KEY", raw_text)
                manifest = json.loads(raw_text)
                self.assertEqual(manifest["manifest_version"], SPLIT_MANIFEST_VERSION)
                self.assertEqual(manifest["station_ids"], expected_stations)
                self.assertFalse(manifest["official_origin_independently_verified"])
                self.assertEqual(manifest["split_config"]["train_ratio"], 0.7)
                self.assertEqual(manifest["split_config"]["val_ratio"], 0.15)
                self.assertEqual(manifest["split_config"]["test_ratio"], 0.15)
                for sid in expected_stations:
                    st = manifest["stations"][sid]
                    self.assertTrue(st["source_sha256s"])
                    self.assertEqual(len(st["canonical_series_sha256"]), 64)
                    self.assertLess(st["splits"]["train"]["end_utc"], st["splits"]["validation"]["start_utc"])
                    self.assertLess(st["splits"]["validation"]["end_utc"], st["splits"]["test"]["start_utc"])


if __name__ == "__main__":
    unittest.main()
