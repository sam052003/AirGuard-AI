"""W3 離線單元與整合測試：無未來洩漏特徵、5 折擴張重擬合、三模型 1/3/6h、Frozen Manifest 與模型封包推論。"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import numpy as np

from airguard.baselines import (
    SPLIT_MANIFEST_VERSION,
    DataLeakageError,
    build_split_manifest,
    evaluate_station_baselines,
    load_hourly_pm25_source,
)
from airguard.features import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    build_supervised_samples,
    extract_origin_features,
    index_station_series,
)
from airguard.ml import (
    ALL_COMPARED_MODELS,
    ML_MODELS,
    MODEL_BUNDLE_SCHEMA_VERSION,
    ModelCompatibilityError,
    PM25ForecastService,
    build_ml_pipeline,
    evaluate_station_ml,
    main as ml_cli_main,
    save_model_bundle,
)
from airguard.moenv import DataError, parse_hourly_pm25

UTC = timezone.utc
TW = timezone(timedelta(hours=8))
FIXTURES_DIR = Path(__file__).resolve().parent.parent / "data" / "fixtures"


def _make_daily_records(
    *,
    station_id: str = "999",
    station_name: str = "示例測站（合成資料）",
    start_date: str = "2026-10-01",
    num_days: int = 12,
    value_fn: Callable[[int, int], float | str | None] | None = None,
) -> list[dict[str, str]]:
    start = datetime.strptime(start_date, "%Y-%m-%d")
    records: list[dict[str, str]] = []
    for d in range(num_days):
        day = start + timedelta(days=d)
        row: dict[str, str] = {
            "SiteId": station_id,
            "SiteName": station_name,
            "ItemEngName": "PM2.5",
            "ItemName": "細懸浮微粒",
            "ItemUnit": "μg/m3",
            "MonitorDate": day.strftime("%Y/%m/%d"),
        }
        for h in range(24):
            if value_fn is None:
                val: float | str | None = round(
                    18.0 + 7.5 * math.sin(2.0 * math.pi * h / 24.0) + 0.4 * d, 2
                )
            else:
                val = value_fn(d, h)
            row[f"MonitorValue{h:02d}"] = "" if val is None else str(val)
        records.append(row)
    return records


def _write_snapshot_dir(
    snap_dir: Path,
    records: list[dict[str, str]],
    *,
    source_id: str = "AQX_P_13",
    station_id: str = "32",
) -> str:
    snap_dir.mkdir(parents=True, exist_ok=True)
    page_bytes = json.dumps({"records": records}, ensure_ascii=False).encode("utf-8")
    page_sha = hashlib.sha256(page_bytes).hexdigest()
    (snap_dir / "page_0000_offset_0.json").write_bytes(page_bytes)
    manifest = {
        "source_id": source_id,
        "source_url": f"https://data.moenv.gov.tw/dataset/detail/{source_id}",
        "query_params_without_api_key": {
            "limit": 1000,
            "start_offset": 0,
            "max_pages_requested": 1,
            "pages_fetched": 1,
            "filters": f"siteid,EQ,{station_id}|itemengname,EQ,PM2.5",
            "format": "JSON",
        },
        "retrieved_at_utc": "2026-12-01T00:00:00+00:00",
        "sha256": page_sha,
        "page_sha256s": [page_sha],
        "record_count": len(records),
        "station_id": station_id,
        "license_notes": "MOENV Open Data License",
        "schema_version": "w1.v1",
        "pages": [
            {
                "page_index": 0,
                "offset": 0,
                "limit": 1000,
                "file": "page_0000_offset_0.json",
                "sha256": page_sha,
                "record_count": len(records),
            }
        ],
    }
    (snap_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return page_sha


class MLTests(unittest.TestCase):
    def test_timestamp_gap_exact_utc_lags_and_no_zero_fill(self):
        # 構造 3 天資料並刻意製造：
        # 1) 某小時完全缺時槽（timestamp gap）
        # 2) 某小時空字串 missing
        # 3) 某小時負數 invalid
        recs = _make_daily_records(num_days=3, value_fn=lambda d, h: float(10 + d * 10 + h))
        recs[1]["MonitorValue10"] = ""      # missing
        recs[1]["MonitorValue11"] = "-5.0"  # invalid
        rows = parse_hourly_pm25({"records": recs})
        # 物理刪除 day=1 hour=09 的列（製造 timestamp gap，驗證絕不用壓縮索引）
        gap_ts = datetime(2026, 10, 2, 9, 0, tzinfo=TW).astimezone(UTC).isoformat()
        rows = [r for r in rows if r["observed_at_utc"] != gap_ts]

        by_station, _, _ = index_station_series(rows)
        series = by_station["999"]
        origin_dt = datetime(2026, 10, 2, 12, 0, tzinfo=TW).astimezone(UTC)

        vec, avail = extract_origin_features(series, origin_dt)
        feat = dict(zip(FEATURE_NAMES, vec))

        # lag_0h = day 1, h=12 -> 32.0
        self.assertEqual(feat["lag_0h"], 32.0)
        self.assertEqual(feat["lag_0h_is_missing"], 0.0)
        # lag_1h = day 1, h=11 -> invalid (-5.0) => 必須是 NaN 且標記缺值，絕不可補 0
        self.assertTrue(math.isnan(feat["lag_1h"]))
        self.assertEqual(feat["lag_1h_is_missing"], 1.0)
        # lag_3h = day 1, h=09 -> timestamp gap => 必須是 NaN 且標記缺值，絕不可往前挪用 h=08
        self.assertTrue(math.isnan(feat["lag_3h"]))
        self.assertEqual(feat["lag_3h_is_missing"], 1.0)
        # lag_6h = day 1, h=06 -> 26.0
        self.assertEqual(feat["lag_6h"], 26.0)
        # lag_24h = day 0, h=12 -> 22.0
        self.assertEqual(feat["lag_24h"], 22.0)
        # lag_168h 超過資料範圍 => NaN + missing flag
        self.assertTrue(math.isnan(feat["lag_168h"]))
        self.assertEqual(feat["lag_168h_is_missing"], 1.0)

        # roll_3h 包含 h=12(32.0), h=11(invalid), h=10(missing) => 僅 1 筆有效，std 必須為 NaN
        self.assertEqual(feat["roll_3h_valid_count"], 1.0)
        self.assertEqual(feat["roll_3h_mean"], 32.0)
        self.assertTrue(math.isnan(feat["roll_3h_std"]))
        self.assertTrue(avail["eligible_for_ml"])

        # 若過去 24h 完全沒有有效觀測 => eligible_for_ml 必須為 False
        empty_origin = datetime(2026, 10, 1, 0, 0, tzinfo=TW).astimezone(UTC) - timedelta(hours=5)
        _, empty_avail = extract_origin_features(series, empty_origin)
        self.assertFalse(empty_avail["eligible_for_ml"])
        self.assertEqual(empty_avail["skip_reason"], "insufficient_recent_history")

    def test_features_and_supervised_samples_strictly_exclude_future(self):
        recs = _make_daily_records(num_days=4)
        rows = parse_hourly_pm25({"records": recs})
        by_station, _, _ = index_station_series(rows)
        series = by_station["999"]
        origin_dt = datetime(2026, 10, 3, 6, 0, tzinfo=TW).astimezone(UTC)

        vec_clean, avail_clean = extract_origin_features(series, origin_dt)

        # 將所有嚴格晚於 origin_dt 的觀測改為極端值 999.0，驗證特徵向量位元級完全一致
        series_future_mutated = {
            dt: ({**rec, "value_ug_m3": 999.0, "quality_flag": "ok"} if dt > origin_dt else dict(rec))
            for dt, rec in series.items()
        }
        vec_mut, avail_mut = extract_origin_features(series_future_mutated, origin_dt)
        self.assertEqual(avail_clean, avail_mut)
        for a, b in zip(vec_clean, vec_mut):
            if math.isnan(a):
                self.assertTrue(math.isnan(b))
            else:
                self.assertEqual(a, b)

        # naive datetime 必須拒絕
        with self.assertRaises(DataError):
            extract_origin_features(series, datetime(2026, 10, 3, 6, 0))

        # max_series_utc 截斷違反必須拋出 DataLeakageError
        with self.assertRaises(DataLeakageError):
            build_supervised_samples(
                series,
                origin_dt,
                origin_dt + timedelta(hours=6),
                horizon_h=1,
                station_id="999",
                max_series_utc=origin_dt + timedelta(hours=3),
            )

    def test_train_only_imputer_scaler_and_zero_test_or_future_fold_leakage(self):
        # 12 天（288 小時）：train=201h, val=43h, test=44h；刻意放入缺值觸發 Imputer
        def val_fn(d: int, h: int) -> float | str:
            if (d == 1 and h == 5) or (d == 8 and h == 10):
                return ""
            return round(15.0 + 6.0 * math.sin(2.0 * math.pi * h / 24.0) + 0.5 * d, 2)

        recs = _make_daily_records(num_days=12, value_fn=val_fn)
        rows_base = parse_hourly_pm25({"records": recs})

        # 驗證 1：將整個 Test 區間（最後 44 小時）全部改為 950.0 -> Validation 5 折所有結果必須完全相同
        sorted_obs = sorted(r["observed_at_utc"] for r in rows_base)
        test_start_iso = sorted_obs[201 + 43]
        rows_mut_test = [
            ({**r, "value_ug_m3": 950.0, "quality_flag": "ok"} if r["observed_at_utc"] >= test_start_iso else dict(r))
            for r in rows_base
        ]

        eval_base, _ = evaluate_station_ml(rows_base, rolling_folds=3, fast_grid=True, random_seed=42, n_jobs=1)
        eval_mut_test, _ = evaluate_station_ml(rows_mut_test, rolling_folds=3, fast_grid=True, random_seed=42, n_jobs=1)

        st_base = eval_base["stations"][0]
        st_mut_test = eval_mut_test["stations"][0]

        def _strip_timing(obj):
            if isinstance(obj, dict):
                return {
                    k: _strip_timing(v)
                    for k, v in obj.items()
                    if k not in {"fit_duration_sec", "total_cv_fit_duration_sec"}
                }
            if isinstance(obj, list):
                return [_strip_timing(x) for x in obj]
            return obj

        self.assertEqual(
            _strip_timing(st_base["metrics_by_split"]["validation"]),
            _strip_timing(st_mut_test["metrics_by_split"]["validation"]),
        )
        self.assertEqual(st_base["metrics_by_split"]["test"]["status"], "sealed_not_evaluated")

        # 驗證 2：修改 Validation Fold 2 與 Fold 3（不動 Train 與 Fold 1）
        # -> 固定超參數時，Fold 1 訓練集與預測結果必須與未來 Fold 2/3 完全無關（零跨折洩漏）
        fold2_start_iso = st_base["metrics_by_split"]["validation"]["1h"]["expanding_rolling_origin_folds"][1]["start_utc"]
        rows_mut_fold2 = [
            ({**r, "value_ug_m3": 950.0, "quality_flag": "ok"} if r["observed_at_utc"] >= fold2_start_iso else dict(r))
            for r in rows_base
        ]
        eval_mut_f2, _ = evaluate_station_ml(rows_mut_fold2, rolling_folds=3, fast_grid=True, random_seed=42, n_jobs=1)
        for h_key in ("1h", "3h", "6h"):
            f1_base = st_base["metrics_by_split"]["validation"][h_key]["expanding_rolling_origin_folds"][0]
            f1_mut = eval_mut_f2["stations"][0]["metrics_by_split"]["validation"][h_key]["expanding_rolling_origin_folds"][0]
            # 固定候選之模型（RF、XGBoost 與兩 Baseline）在 Fold 1 必須位元級完全一致
            for m in ("persistence", "seasonal_naive_24h", "random_forest", "xgboost"):
                self.assertEqual(f1_base["matched_models"][m], f1_mut["matched_models"][m])
            for m in ML_MODELS:
                self.assertTrue(f1_base["ml_fold_training"][m]["retrained_per_fold"])
                self.assertLess(f1_base["ml_fold_training"][m]["train_target_end_utc"], f1_base["start_utc"])

        # 亦對 Ridge 固定單一 alpha=1.0 直接驗證 Fold 1 不受 Fold 2/3 改動影響
        from airguard.ml import _compute_validation_folds, _evaluate_candidate_expanding_cv
        from airguard.baselines import compute_chronological_splits
        from airguard.moenv import _timestamp

        by_st_base, _, _ = index_station_series(rows_base)
        by_st_mut, _, _ = index_station_series(rows_mut_fold2)
        dts = sorted(by_st_base["999"].keys())
        sp = compute_chronological_splits(dts[0], dts[-1])
        folds = _compute_validation_folds(sp["validation"]["_start_dt"], sp["validation"]["_end_dt"], rolling_folds=3)

        def _prep_dev_samples(series):
            ds = build_supervised_samples(
                series,
                sp["train"]["_start_dt"],
                sp["validation"]["_end_dt"],
                1,
                station_id="999",
                max_series_utc=sp["validation"]["_end_dt"],
            )
            for s in ds["samples"]:
                s["_target_dt"] = _timestamp(s["target_at_utc"])
                s["_origin_dt"] = _timestamp(s["origin_at_utc"])
            return ds["samples"]

        ridge_base = _evaluate_candidate_expanding_cv(
            "ridge", {"alpha": 1.0}, _prep_dev_samples(by_st_base["999"]), folds, random_seed=42, n_jobs=1
        )
        ridge_mut = _evaluate_candidate_expanding_cv(
            "ridge", {"alpha": 1.0}, _prep_dev_samples(by_st_mut["999"]), folds, random_seed=42, n_jobs=1
        )
        self.assertEqual(
            _strip_timing(ridge_base["fold_records"][0]),
            _strip_timing(ridge_mut["fold_records"][0]),
        )

        # 驗證 3：直接檢查 Pipeline 的 Imputer 與 Scaler 統計量僅取決於 train fit 資料
        X_train = np.array([[10.0, np.nan], [20.0, 4.0], [30.0, 6.0]])
        y_train = np.array([12.0, 22.0, 32.0])
        pipe = build_ml_pipeline("ridge", {"alpha": 1.0}, random_seed=42)
        pipe.fit(X_train, y_train)
        np.testing.assert_allclose(pipe.named_steps["imputer"].statistics_, [20.0, 5.0])
        np.testing.assert_allclose(pipe.named_steps["scaler"].mean_, [20.0, 5.0])

    def test_all_three_models_1_3_6h_and_seed_reproducibility(self):
        payload = json.loads((FIXTURES_DIR / "aqx_p_13_ml_synthetic.json").read_text(encoding="utf-8"))
        rows = parse_hourly_pm25(payload)

        eval_1, _ = evaluate_station_ml(rows, rolling_folds=2, fast_grid=True, random_seed=42, n_jobs=1)
        eval_2, _ = evaluate_station_ml(rows, rolling_folds=2, fast_grid=True, random_seed=42, n_jobs=1)

        st1 = eval_1["stations"][0]
        st2 = eval_2["stations"][0]
        for h_key in ("1h", "3h", "6h"):
            h1 = st1["metrics_by_split"]["validation"][h_key]
            h2 = st2["metrics_by_split"]["validation"][h_key]
            self.assertEqual(h1["all_models_matched_comparison"], h2["all_models_matched_comparison"])
            self.assertEqual(h1["pairwise_vs_persistence"], h2["pairwise_vs_persistence"])
            self.assertIn(h1["selected_best_ml_model"], ML_MODELS)
            self.assertGreater(h1["all_models_matched_comparison"]["n_matched"], 0)
            for model_name in ALL_COMPARED_MODELS:
                mm = h1["all_models_matched_comparison"]["models"][model_name]
                self.assertIsNotNone(mm["mae_ug_m3"])
                self.assertIsNotNone(mm["rmse_ug_m3"])
                self.assertGreaterEqual(mm["mae_ug_m3"], 0.0)
            self.assertTrue(h1["monthly_breakdown_matched"])
            self.assertEqual(h1["regime_breakdown_matched"]["threshold_ug_m3"], 35.5)

    def test_frozen_manifest_required_for_non_synthetic_and_mismatch_rejected(self):
        recs = _make_daily_records(station_id="32", station_name="西屯", num_days=10)
        recs_tampered = _make_daily_records(
            station_id="32",
            station_name="西屯",
            num_days=10,
            value_fn=lambda d, h: 77.0 if (d == 2 and h == 8) else round(18.0 + 7.5 * math.sin(2.0 * math.pi * h / 24.0) + 0.4 * d, 2),
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            snap_ok = root / "snap_32"
            snap_bad = root / "snap_32_tampered"
            sha_ok = _write_snapshot_dir(snap_ok, recs, station_id="32")
            _write_snapshot_dir(snap_bad, recs_tampered, station_id="32")

            # 1) 非合成快照缺少 --split-manifest 必須拒絕執行
            err_no_man = io.StringIO()
            with redirect_stderr(err_no_man):
                rc_no_man = ml_cli_main([
                    "--input", str(snap_ok),
                    "--rolling-folds", "2",
                    "--fast-grid",
                ])
            self.assertEqual(rc_no_man, 1)
            self.assertIn("--split-manifest", err_no_man.getvalue())

            # 1b) 非合成原始快照強制指定 --source-kind synthetic 嘗試繞過 Frozen Manifest -> 必須拒絕且不寫檔
            bypass_snap_out = root / "bypass_snap_out"
            err_bypass_snap = io.StringIO()
            with redirect_stderr(err_bypass_snap):
                rc_bypass_snap = ml_cli_main([
                    "--input", str(snap_ok),
                    "--source-kind", "synthetic",
                    "--rolling-folds", "2",
                    "--fast-grid",
                    "--output-dir", str(bypass_snap_out),
                ])
            self.assertEqual(rc_bypass_snap, 1)
            self.assertIn("synthetic", err_bypass_snap.getvalue())
            self.assertFalse((bypass_snap_out / "w3_ml_report.json").exists())

            # 1c) 非合成一般本機 JSON（西屯站 32 無合成標記）強制指定 --source-kind synthetic -> 亦必須拒絕免除 Manifest
            plain_non_syn = root / "site32_plain.json"
            plain_non_syn.write_text(json.dumps({"records": recs}, ensure_ascii=False), encoding="utf-8")
            bypass_plain_out = root / "bypass_plain_out"
            err_bypass_plain = io.StringIO()
            with redirect_stderr(err_bypass_plain):
                rc_bypass_plain = ml_cli_main([
                    "--input", str(plain_non_syn),
                    "--source-kind", "synthetic",
                    "--rolling-folds", "2",
                    "--fast-grid",
                    "--output-dir", str(bypass_plain_out),
                ])
            self.assertEqual(rc_bypass_plain, 1)
            self.assertIn("--split-manifest", err_bypass_plain.getvalue())
            self.assertFalse((bypass_plain_out / "w3_ml_report.json").exists())

            # 1d) 原始快照複本在 manifest.json 加入 is_synthetic=True 或 data_origin="synthetic" -> 仍必須強制要求 Frozen Manifest
            for extra_key, extra_val in (("is_synthetic", True), ("data_origin", "synthetic")):
                with self.subTest(manifest_spoof=extra_key):
                    spoof_dir = root / f"snap_spoof_{extra_key}"
                    _write_snapshot_dir(spoof_dir, recs, station_id="32")
                    mf_path = spoof_dir / "manifest.json"
                    mf_obj = json.loads(mf_path.read_text(encoding="utf-8"))
                    mf_obj[extra_key] = extra_val
                    mf_path.write_text(json.dumps(mf_obj, ensure_ascii=False, indent=2), encoding="utf-8")
                    spoof_out = root / f"out_spoof_{extra_key}"
                    err_spoof = io.StringIO()
                    with redirect_stderr(err_spoof):
                        rc_spoof = ml_cli_main([
                            "--input", str(spoof_dir),
                            "--source-kind", "auto",
                            "--rolling-folds", "2",
                            "--fast-grid",
                            "--output-dir", str(spoof_out),
                        ])
                    self.assertEqual(rc_spoof, 1)
                    self.assertIn("--split-manifest", err_spoof.getvalue())
                    self.assertFalse((spoof_out / "w3_ml_report.json").exists())

            # 1e) 原始快照放入名為 fixtures 的子目錄 -> 仍不得繞過 Frozen Manifest
            fixtures_snap_dir = root / "fixtures" / "aqx_p_13_site32"
            _write_snapshot_dir(fixtures_snap_dir, recs, station_id="32")
            fixtures_snap_out = root / "out_fixtures_snap"
            err_fix_snap = io.StringIO()
            with redirect_stderr(err_fix_snap):
                rc_fix_snap = ml_cli_main([
                    "--input", str(fixtures_snap_dir),
                    "--source-kind", "auto",
                    "--rolling-folds", "2",
                    "--fast-grid",
                    "--output-dir", str(fixtures_snap_out),
                ])
            self.assertEqual(rc_fix_snap, 1)
            self.assertIn("--split-manifest", err_fix_snap.getvalue())
            self.assertFalse((fixtures_snap_out / "w3_ml_report.json").exists())

            # 1f) 一般非合成真實 JSON 放入 fixtures 子目錄（本體無合成標記）-> 亦不得繞過 Frozen Manifest
            fixtures_plain = root / "fixtures" / "site32_real_copy.json"
            fixtures_plain.write_text(json.dumps({"records": recs}, ensure_ascii=False), encoding="utf-8")
            err_fix_plain = io.StringIO()
            with redirect_stderr(err_fix_plain):
                rc_fix_plain = ml_cli_main([
                    "--input", str(fixtures_plain),
                    "--source-kind", "auto",
                    "--rolling-folds", "2",
                    "--fast-grid",
                ])
            self.assertEqual(rc_fix_plain, 1)
            self.assertIn("--split-manifest", err_fix_plain.getvalue())

            # 1g) 合法合成 JSON fixture（data/fixtures/aqx_p_13_ml_synthetic.json）仍正常通過
            with redirect_stdout(io.StringIO()):
                rc_legit_syn = ml_cli_main([
                    "--input", str(FIXTURES_DIR / "aqx_p_13_ml_synthetic.json"),
                    "--source-kind", "synthetic",
                    "--rolling-folds", "2",
                    "--fast-grid",
                ])
            self.assertEqual(rc_legit_syn, 0)

            # 建立合法 w2.split.v2 Frozen Split Manifest
            rows_ok = parse_hourly_pm25({"records": recs})
            w2_eval = evaluate_station_baselines(rows_ok, rolling_folds=2, evaluate_test=False)
            prov_ok = [{
                "sha256": sha_ok,
                "station_id": "32",
                "station_ids_present": ["32"],
                "data_origin": "local_snapshot_integrity_verified",
                "snapshot_integrity_verified": True,
                "official_origin_independently_verified": False,
                "official_origin_evidence": "unverified_local_manifest_claim",
            }]
            manifest_obj = build_split_manifest(
                w2_eval, prov_ok, on_duplicate="dedup_identical", max_valid_pm25_ug_m3=1000.0
            )
            manifest_path = root / "frozen_site32.json"
            manifest_path.write_text(json.dumps(manifest_obj, ensure_ascii=False, indent=2), encoding="utf-8")

            # 2) 正確快照 + 合法 Manifest 通過，且 Test 維持密封
            out_ok = root / "out_ok"
            with redirect_stdout(io.StringIO()):
                rc_ok = ml_cli_main([
                    "--input", str(snap_ok),
                    "--split-manifest", str(manifest_path),
                    "--rolling-folds", "2",
                    "--fast-grid",
                    "--output-dir", str(out_ok),
                ])
            self.assertEqual(rc_ok, 0)
            rep = json.loads((out_ok / "w3_ml_report.json").read_text(encoding="utf-8"))
            self.assertFalse(rep["test_split_unsealed"])
            self.assertEqual(rep["stations"][0]["metrics_by_split"]["test"]["status"], "sealed_not_evaluated")
            self.assertEqual(rep["experiment_metadata"]["split_manifest_verification"]["manifest_version"], SPLIT_MANIFEST_VERSION)
            with (out_ok / "w3_ml_metrics.csv").open("r", encoding="utf-8") as fh:
                csv_rows = list(csv.DictReader(fh))
            # 3 horizons × 2 scopes × 5 models = 30 rows
            self.assertEqual(len(csv_rows), 30)

            # 3) 竄改資料快照 SHA 不符 -> 拒絕執行且不寫檔
            out_bad = root / "out_bad"
            err_bad = io.StringIO()
            with redirect_stderr(err_bad):
                rc_bad = ml_cli_main([
                    "--input", str(snap_bad),
                    "--split-manifest", str(manifest_path),
                    "--rolling-folds", "2",
                    "--fast-grid",
                    "--output-dir", str(out_bad),
                ])
            self.assertEqual(rc_bad, 1)
            self.assertIn("SHA256", err_bad.getvalue())
            self.assertFalse((out_bad / "w3_ml_report.json").exists())

            # 4) 竄改 QC 門檻或切分比例 -> 拒絕執行
            err_qc = io.StringIO()
            with redirect_stderr(err_qc):
                rc_qc = ml_cli_main([
                    "--input", str(snap_ok),
                    "--split-manifest", str(manifest_path),
                    "--max-pm25", "500",
                    "--rolling-folds", "2",
                    "--fast-grid",
                ])
            self.assertEqual(rc_qc, 1)
            self.assertIn("QC 參數不符", err_qc.getvalue())

    def test_model_bundle_save_load_reproducible_inference_and_tamper_rejection(self):
        payload = json.loads((FIXTURES_DIR / "aqx_p_13_ml_synthetic.json").read_text(encoding="utf-8"))
        rows = parse_hourly_pm25(payload)

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            bundle_dir = root / "bundle_999"
            out_dir = root / "out_999"
            with redirect_stdout(io.StringIO()):
                rc = ml_cli_main([
                    "--input", str(FIXTURES_DIR / "aqx_p_13_ml_synthetic.json"),
                    "--rolling-folds", "2",
                    "--fast-grid",
                    "--source-kind", "synthetic",
                    "--save-models-dir", str(bundle_dir),
                    "--output-dir", str(out_dir),
                ])
            self.assertEqual(rc, 0)
            self.assertTrue((bundle_dir / "bundle_manifest.json").is_file())

            service = PM25ForecastService.load(bundle_dir)
            self.assertEqual(service.manifest["artifact_schema_version"], MODEL_BUNDLE_SCHEMA_VERSION)
            self.assertEqual(service.manifest["feature_schema"]["feature_schema_version"], FEATURE_SCHEMA_VERSION)

            origin_dt = datetime(2026, 10, 10, 12, 0, tzinfo=TW).astimezone(UTC)
            pred_1 = service.predict("999", origin_dt, rows)
            pred_2 = service.predict("999", origin_dt, rows)
            self.assertEqual(pred_1["status"], "ok")
            self.assertEqual(pred_1, pred_2)
            self.assertEqual([f["horizon_h"] for f in pred_1["forecasts"]], [1, 3, 6])
            for fc in pred_1["forecasts"]:
                self.assertEqual(fc["status"], "ok")
                self.assertEqual(fc["unit"], "μg/m³")
                self.assertGreaterEqual(fc["pm25_ug_m3"], 0.0)
                self.assertIn(fc["model_name"], ML_MODELS)
                self.assertIsNotNone(fc["error_reference"]["mae_ug_m3"])

            # 推論端防未來洩漏：竄改 origin_dt 之後的所有觀測 -> 預測結果必須完全一致
            mutated_rows = [
                ({**r, "value_ug_m3": 999.0, "quality_flag": "ok"} if r["observed_at_utc"] > origin_dt.isoformat() else dict(r))
                for r in rows
            ]
            pred_future_mut = service.predict("999", origin_dt, mutated_rows)
            self.assertEqual(pred_1["forecasts"], pred_future_mut["forecasts"])

            # 觀測不足時必須安全降級為 unavailable，不捏造數值
            pred_empty = service.predict("999", origin_dt, [])
            self.assertEqual(pred_empty["status"], "unavailable")
            self.assertEqual(pred_empty["reason"], "no_recent_valid_observations")
            self.assertEqual(pred_empty["forecasts"], [])

            # 未知測站必須安全降級
            pred_unknown = service.predict("32", origin_dt, rows)
            self.assertEqual(pred_unknown["status"], "unavailable")
            self.assertEqual(pred_unknown["reason"], "station_model_not_available")

            # 非法時距與非法模型名稱必須拒絕
            with self.assertRaises(ValueError):
                service.predict("999", origin_dt, rows, horizons=(12,))
            with self.assertRaises(ValueError):
                service.predict("999", origin_dt, rows, model_name="catboost")

            # 竄改模型檔位元組 -> 載入前 SHA256 檢查必須拒絕（絕不直接反序列化）
            any_joblib = next(bundle_dir.glob("*.joblib"))
            any_joblib.write_bytes(any_joblib.read_bytes() + b"tampered")
            with self.assertRaisesRegex(ModelCompatibilityError, "SHA256"):
                PM25ForecastService.load(bundle_dir)

    def test_inference_input_contract_freshness_staleness_sparsity_and_delayed_lag0(self):
        payload = json.loads((FIXTURES_DIR / "aqx_p_13_ml_synthetic.json").read_text(encoding="utf-8"))
        rows = parse_hourly_pm25(payload)
        origin_dt = datetime(2026, 10, 10, 12, 0, tzinfo=TW).astimezone(UTC)

        with tempfile.TemporaryDirectory() as tmpdir:
            bundle_dir = Path(tmpdir) / "bundle_contract"
            with redirect_stdout(io.StringIO()):
                rc = ml_cli_main([
                    "--input", str(FIXTURES_DIR / "aqx_p_13_ml_synthetic.json"),
                    "--rolling-folds", "2",
                    "--fast-grid",
                    "--source-kind", "synthetic",
                    "--save-models-dir", str(bundle_dir),
                ])
            self.assertEqual(rc, 0)
            service = PM25ForecastService.load(bundle_dir)

            def _make_obs(
                offset_h: int,
                *,
                val: object = 20.0,
                flag: str = "ok",
                pollutant: str = "PM2.5",
                unit: str | None = "μg/m³",
                avg_window: str = "hourly",
            ) -> dict[str, object]:
                rec: dict[str, object] = {
                    "station_id": "999",
                    "pollutant": pollutant,
                    "averaging_window": avg_window,
                    "quality_flag": flag,
                    "value_ug_m3": val,
                    "observed_at_utc": (origin_dt - timedelta(hours=offset_h)).isoformat(),
                }
                if unit is not None:
                    rec["unit"] = unit
                return rec

            # 1) 僅 t-23h 有一筆有效觀測（過期資料）-> 必須回 unavailable (stale_observations)，絕不回 ok
            stale_only = [_make_obs(23, val=18.5)]
            res_stale = service.predict("999", origin_dt, stale_only)
            self.assertEqual(res_stale["status"], "unavailable")
            self.assertEqual(res_stale["reason"], "stale_observations")
            self.assertEqual(res_stale["data_freshness"]["observation_age_hours"], 23)
            self.assertEqual(res_stale["data_freshness"]["freshness_status"], "stale")
            self.assertEqual(res_stale["forecasts"], [])

            # 2) 資料稀疏（雖有最新 t 與 t-1h，但過去 24h 僅 2 筆 < 預設門檻 6 筆）-> insufficient_recent_history
            sparse_obs = [_make_obs(0, val=19.0), _make_obs(1, val=18.0)]
            res_sparse = service.predict("999", origin_dt, sparse_obs)
            self.assertEqual(res_sparse["status"], "unavailable")
            self.assertEqual(res_sparse["reason"], "insufficient_recent_history")
            self.assertEqual(res_sparse["forecasts"], [])

            # 3) 缺少 lag_0h 但最新有效觀測為 t-1h（在 max_observation_age_hours=2 內）且近 24h >= 6 筆
            #    -> 允許推論，但必須明確揭露延遲時數、最新有效時間與未單獨驗證之誤差風險
            delayed_obs = [_make_obs(0, val=None, flag="missing")] + [
                _make_obs(h, val=18.0 + 0.5 * h) for h in range(1, 10)
            ]
            res_delayed = service.predict("999", origin_dt, delayed_obs)
            self.assertEqual(res_delayed["status"], "ok")
            self.assertEqual(res_delayed["data_freshness"]["freshness_status"], "delayed_missing_lag_0h")
            self.assertEqual(res_delayed["data_freshness"]["observation_age_hours"], 1)
            self.assertEqual(
                res_delayed["data_freshness"]["latest_valid_observed_at_utc"],
                (origin_dt - timedelta(hours=1)).isoformat(),
            )
            self.assertTrue(res_delayed["limitations"])
            self.assertIn("lag_0h", res_delayed["limitations"][0])
            for fc in res_delayed["forecasts"]:
                self.assertEqual(fc["observation_age_hours"], 1)
                self.assertIsNotNone(fc["freshness_warning"])

            # 4) 錯誤單位／缺單位 -> invalid_unit
            for bad_unit in ("ppb", "ppm", "", None):
                with self.subTest(bad_unit=bad_unit):
                    bad_obs = [_make_obs(h, unit=bad_unit) for h in range(8)]
                    res_u = service.predict("999", origin_dt, bad_obs)
                    self.assertEqual(res_u["status"], "unavailable")
                    self.assertEqual(res_u["reason"], "invalid_unit")
                    self.assertEqual(res_u["forecasts"], [])

            # 5) 移動平均誤用取代 hourly -> invalid_averaging_window
            bad_avg = [_make_obs(h, avg_window="moving_avg_24h") for h in range(8)]
            res_avg = service.predict("999", origin_dt, bad_avg)
            self.assertEqual(res_avg["status"], "unavailable")
            self.assertEqual(res_avg["reason"], "invalid_averaging_window")
            self.assertEqual(res_avg["forecasts"], [])

            # 6) 錯誤污染物（AQI / PM10）-> invalid_pollutant_schema
            bad_pol = [_make_obs(h, pollutant="AQI") for h in range(8)]
            res_pol = service.predict("999", origin_dt, bad_pol)
            self.assertEqual(res_pol["status"], "unavailable")
            self.assertEqual(res_pol["reason"], "invalid_pollutant_schema")

            # 7) quality_flag='ok' 但數值非法（NaN / Inf / 字串 / 負數 / 超 QC 上限 / bool）
            #    -> 絕不拋出未處理 ValueError，一律安全降級為 unavailable (invalid_observation_value)
            for bad_val in (float("nan"), float("inf"), "not-a-number", -5.0, 1500.0, True, None):
                with self.subTest(bad_val=bad_val):
                    bad_val_obs = [_make_obs(0, val=bad_val)] + [_make_obs(h) for h in range(1, 8)]
                    res_v = service.predict("999", origin_dt, bad_val_obs)
                    self.assertEqual(res_v["status"], "unavailable")
                    self.assertEqual(res_v["reason"], "invalid_observation_value")
                    self.assertEqual(res_v["forecasts"], [])

            # 8) 重複時間戳 -> duplicate_observation_timestamp
            dup_obs = [_make_obs(h) for h in range(8)] + [_make_obs(0, val=25.0)]
            res_dup = service.predict("999", origin_dt, dup_obs)
            self.assertEqual(res_dup["status"], "unavailable")
            self.assertEqual(res_dup["reason"], "duplicate_observation_timestamp")
            self.assertEqual(res_dup["forecasts"], [])

            # 9) 未來觀測（observed_at_utc > origin_at_utc）-> 必須被忽略且記錄於 input_audit，不影響預測
            clean_obs = [_make_obs(h, val=15.0 + h) for h in range(10)]
            with_future = clean_obs + [_make_obs(-1, val=999.0), _make_obs(-3, val=888.0)]
            res_clean = service.predict("999", origin_dt, clean_obs)
            res_future = service.predict("999", origin_dt, with_future)
            self.assertEqual(res_clean["status"], "ok")
            self.assertEqual(res_clean["forecasts"], res_future["forecasts"])
            self.assertEqual(res_future["input_audit"]["future_observations_ignored"], 2)

            # 10) 防禦性參數驗證：max_observation_age_hours 與 min_valid_history_24h 拒絕 NaN／Inf／float／bool／超範圍
            for bad_age in (float("nan"), float("inf"), float("-inf"), 1.5, True, False, -1, 25, "2"):
                with self.subTest(bad_age=bad_age):
                    with self.assertRaises(ValueError):
                        service.predict("999", origin_dt, clean_obs, max_observation_age_hours=bad_age)  # type: ignore[arg-type]
            for bad_min_hist in (float("nan"), float("inf"), 2.5, True, False, 0, 25, "6"):
                with self.subTest(bad_min_hist=bad_min_hist):
                    with self.assertRaises(ValueError):
                        service.predict("999", origin_dt, clean_obs, min_valid_history_24h=bad_min_hist)  # type: ignore[arg-type]

            # 11) JSONL -> load_hourly_pm25_source() -> PM25ForecastService.predict() 單位欄位一致性與錯誤單位拒絕
            jsonl_ok = Path(tmpdir) / "normalized_site999.jsonl"
            jsonl_lines = [
                json.dumps({
                    "source_id": "AQX_P_13",
                    "station_id": "999",
                    "station_name": "示例測站（合成資料）",
                    "pollutant": "PM2.5",
                    "value_ug_m3": 15.0 + h,
                    "quality_flag": "ok",
                    "observed_at_utc": (origin_dt - timedelta(hours=h)).isoformat(),
                    "published_at_utc": None,
                    "averaging_window": "hourly",
                }, ensure_ascii=False)
                for h in range(10)
            ]
            jsonl_ok.write_text("\n".join(jsonl_lines) + "\n", encoding="utf-8")
            loaded_jsonl_rows, _, _ = load_hourly_pm25_source(jsonl_ok)
            self.assertTrue(all(r.get("unit") == "μg/m³" for r in loaded_jsonl_rows))
            res_jsonl = service.predict("999", origin_dt, loaded_jsonl_rows)
            self.assertEqual(res_jsonl["status"], "ok")
            self.assertEqual(res_jsonl["forecasts"], res_clean["forecasts"])

            jsonl_bad_unit = Path(tmpdir) / "bad_unit.jsonl"
            jsonl_bad_unit.write_text(
                json.dumps({
                    "source_id": "AQX_P_13",
                    "station_id": "999",
                    "pollutant": "PM2.5",
                    "value_ug_m3": 15.0,
                    "unit": "ppb",
                    "quality_flag": "ok",
                    "observed_at_utc": origin_dt.isoformat(),
                    "averaging_window": "hourly",
                }) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(DataError, "unit"):
                load_hourly_pm25_source(jsonl_bad_unit)

    def test_zero_denominator_skill_invalid_models_and_bad_qc(self):
        # 全常數序列 -> Persistence MAE = 0.0 => 所有模型 skill_mae 為 None 且原因為 zero_persistence_mae
        const_recs = _make_daily_records(num_days=8, value_fn=lambda d, h: 20.0)
        const_rows = parse_hourly_pm25({"records": const_recs})
        const_eval, _ = evaluate_station_ml(const_rows, rolling_folds=2, fast_grid=True, random_seed=42, n_jobs=1)
        am = const_eval["stations"][0]["metrics_by_split"]["validation"]["1h"]["all_models_matched_comparison"]
        for m in ALL_COMPARED_MODELS:
            self.assertIsNone(am["models"][m]["skill_mae"])
            self.assertEqual(am["models"][m]["skill_reason"], "zero_persistence_mae")
        # 確保整個報告嚴格無 NaN/Infinity（allow_nan=False 可成功序列化）
        json.dumps(const_eval, allow_nan=False)

        with self.assertRaises(ValueError):
            build_ml_pipeline("unsupported_model", {})
        with self.assertRaises(ValueError):
            build_ml_pipeline("ridge", {"alpha": -1.0})

        for bad_arg in ("NaN", "Infinity", "-5"):
            with self.subTest(bad_arg=bad_arg):
                err = io.StringIO()
                with redirect_stderr(err):
                    rc = ml_cli_main([
                        "--input", str(FIXTURES_DIR / "aqx_p_13_ml_synthetic.json"),
                        f"--max-pm25={bad_arg}",
                        "--source-kind", "synthetic",
                    ])
                self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
