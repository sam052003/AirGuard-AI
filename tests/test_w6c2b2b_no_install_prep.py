"""W6c2b2b-Prep｜免安裝 WSL2/Docker 策略下之 CI-first 合成 Linux Parity、來源 SHA 交叉核對、診斷白名單與 Canary 三層分離測試。

誠實聲明：
- 本檔案全數為離線合成與契約測試，**絕不**代表真實 W3 18 檔 `.joblib` 已完成 Linux Python 3.12 ABI Parity，
  亦**絕不**代表 Vercel 實際部署後之 500 MB Function Bundle 量測已執行。
"""
from __future__ import annotations

import hashlib
import json
import platform
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from airguard.baselines import load_hourly_pm25_source  # noqa: E402
from airguard.ml import evaluate_station_ml, save_model_bundle  # noqa: E402
from scripts.w6c2_model_linux_parity import run_export_and_baseline, run_verify_parity  # noqa: E402
from scripts.w6c2b2a_canary_build_manifest import build_canary_manifest  # noqa: E402
from scripts.w6c2b2a_real_w3_local_parity import (  # noqa: E402
    assert_no_sensitive_paths_or_secrets,
    run_ci_synthetic_parity_mode,
    run_verify_linux_mode,
    sanitize_parity_report,
    validate_windows_baseline_provenance,
)


def _valid_real_baseline_dict(*, parent_sha: str = "c" * 64, sel_sha: str = "a" * 64) -> dict[str, Any]:
    preds = []
    sel_files: dict[str, str] = {}
    for sid in ("28", "29", "30", "31", "32", "88"):
        for h in (1, 3, 6):
            preds.append(
                {
                    "station_id": sid,
                    "horizon_h": h,
                    "model_name": "xgboost",
                    "pm25_ug_m3": 24.5,
                }
            )
            sel_files[f"station_{sid}_h{h}_xgboost.joblib"] = "d" * 64
    return {
        "schema_version": "w6c2.model_parity.v1",
        "runtime": {"system": "Windows", "machine": "AMD64", "python": "3.14.3"},
        "input_fixture_sha256": "e" * 64,
        "model_version": "w3-v1-f25afb32-ffca6a0b",
        "parent_bundle_manifest_sha256": parent_sha,
        "selected_manifest_sha256": sel_sha,
        "selected_file_sha256s": sel_files,
        "feature_schema_version": "w3.features.v1",
        "predictions": preds,
    }


class TestW6c2b2bNoInstallPrep(unittest.TestCase):
    def test_windows_baseline_parent_source_sha_and_selected_files_cross_check(self) -> None:
        """Task A/C：缺 parent_bundle_manifest_sha256、與 expected_source_manifest_sha256 不符、或 selected_file_sha256s 異常必拒收。"""
        base = _valid_real_baseline_dict(parent_sha="c" * 64, sel_sha="a" * 64)
        ok, errs, meta = validate_windows_baseline_provenance(
            base,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            expected_source_manifest_sha256="c" * 64,
            allow_synthetic_fixture=False,
        )
        self.assertTrue(ok, msg=errs)
        self.assertEqual(meta["provenance_mode"], "real_windows_baseline")
        self.assertEqual(meta["selected_file_count"], 18)

        # 1) 缺少 parent_bundle_manifest_sha256 -> failed
        no_parent = dict(base)
        no_parent.pop("parent_bundle_manifest_sha256")
        ok1, errs1, _ = validate_windows_baseline_provenance(
            no_parent,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            expected_source_manifest_sha256="c" * 64,
            allow_synthetic_fixture=False,
        )
        self.assertFalse(ok1)
        self.assertIn("baseline_missing_or_invalid_parent_bundle_manifest_sha256", errs1)

        # 2) 偽造／不符之 parent_bundle_manifest_sha256 -> failed
        wrong_parent = dict(base)
        wrong_parent["parent_bundle_manifest_sha256"] = "9" * 64
        ok2, errs2, _ = validate_windows_baseline_provenance(
            wrong_parent,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            expected_source_manifest_sha256="c" * 64,
            allow_synthetic_fixture=False,
        )
        self.assertFalse(ok2)
        self.assertIn("baseline_parent_bundle_manifest_sha256_mismatch", errs2)

        # 3) selected_file_sha256s 缺檔（少於 18 檔）-> failed
        incomplete_files = dict(base)
        incomplete_files["selected_file_sha256s"] = {"station_32_h1_xgboost.joblib": "d" * 64}
        ok3, errs3, _ = validate_windows_baseline_provenance(
            incomplete_files,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            expected_source_manifest_sha256="c" * 64,
            allow_synthetic_fixture=False,
        )
        self.assertFalse(ok3)
        self.assertIn("baseline_incomplete_selected_file_sha256s", errs3)

        # 4) selected_file_sha256s 含路徑穿越字元 -> failed
        traversal_files = dict(base)
        bad_map = dict(base["selected_file_sha256s"])
        first_k = next(iter(bad_map))
        bad_map.pop(first_k)
        bad_map["../evil.joblib"] = "d" * 64
        traversal_files["selected_file_sha256s"] = bad_map
        ok4, errs4, _ = validate_windows_baseline_provenance(
            traversal_files,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            expected_source_manifest_sha256="c" * 64,
            allow_synthetic_fixture=False,
        )
        self.assertFalse(ok4)
        self.assertIn("baseline_missing_or_invalid_selected_file_sha256s", errs4)

    def test_verify_linux_mode_rejects_parent_source_sha_mismatch_on_real_verify_parity(self) -> None:
        """Task A/C：當 Windows Baseline 與 Selected Manifest 之 parent_bundle_manifest_sha256 不符時，底層 run_verify_parity 與包裝皆必攔截。"""
        fixture_path = REPO_ROOT / "data" / "fixtures" / "aqx_p_13_ml_synthetic.json"
        records, prov, dup_log = load_hourly_pm25_source(
            fixture_path, on_duplicate="dedup_identical", source_kind="synthetic"
        )
        eval_res, fitted = evaluate_station_ml(
            records,
            rolling_folds=2,
            duplicate_log=dup_log,
            random_seed=42,
            n_jobs=1,
            fast_grid=True,
            fit_final_models=True,
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            src_dir = tmp_p / "src"
            sel_dir = tmp_p / "sel"
            save_model_bundle(
                src_dir,
                evaluation=eval_res,
                fitted_models=fitted,
                provenances=[prov],
                split_manifest_sha256="synthetic-parent-mismatch-test",
                qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
            )
            src_sha = hashlib.sha256((src_dir / "bundle_manifest.json").read_bytes()).hexdigest()
            mv = str(json.loads((src_dir / "bundle_manifest.json").read_text(encoding="utf-8"))["model_version"])
            base = run_export_and_baseline(
                source_bundle_dir=src_dir,
                output_selected_dir=sel_dir,
                expected_source_manifest_sha256=src_sha,
                expected_model_version=mv,
                allow_synthetic=True,
            )
            sel_sha = str(base["selected_manifest_sha256"])

            # 1) 直接呼叫底層 run_verify_parity 並竄改基線之 parent_bundle_manifest_sha256
            bad_base = json.loads(json.dumps(base))
            bad_base["parent_bundle_manifest_sha256"] = ("0" if src_sha[0] != "0" else "1") + src_sha[1:]
            ver = run_verify_parity(
                selected_bundle_dir=sel_dir,
                baseline_report=bad_base,
                expected_manifest_sha256=sel_sha,
                allow_synthetic=True,
                require_linux_py312=False,
            )
            self.assertEqual(ver["status"], "failed")
            self.assertEqual(ver["reason"], "parent_bundle_manifest_sha256_mismatch")

            # 2) 透過 run_verify_linux_mode 傳入不符之 expected_source_manifest_sha256 -> failed
            win_base = json.loads(json.dumps(base))
            win_base.setdefault("runtime", {})["system"] = "Windows"
            win_base_p = tmp_p / "win_base.json"
            win_base_p.write_text(json.dumps(win_base, ensure_ascii=False), encoding="utf-8")
            wrong_src_pin = ("0" if src_sha[0] != "0" else "1") + src_sha[1:]
            code, rep = run_verify_linux_mode(
                selected_bundle_dir=sel_dir,
                baseline_json=win_base_p,
                expected_source_manifest_sha256=wrong_src_pin,
                expected_selected_manifest_sha256=sel_sha,
                expected_model_version=mv,
                allow_synthetic_fixture=True,
                require_linux_py312=False,
                nvidia_mib_fn=lambda: 0.0,
                verify_fn=None,
            )
            self.assertEqual(code, 1)
            self.assertEqual(rep["status"], "failed")
            self.assertIn("baseline_parent_bundle_manifest_sha256_mismatch", rep["diagnostics"])
            self.assertEqual(rep["provenance_mode"], "simulated_synthetic_fixture")
            self.assertFalse(rep["actual_real_w3_model_bytes_present"])

    def test_sanitize_parity_report_enforces_strict_diagnostic_allowlist(self) -> None:
        """Task A：任意未白名單之原始例外字串、金鑰或預測向量皆不可出現在公開摘要 diagnostics 中。"""
        fake_probe = {"linux_runtime_available": True, "available_backends": ["native_linux_py312"], "os_modified": False}
        raw = {
            "status": "failed",
            "is_synthetic_bundle": True,
            "linux_py312_verified": False,
            "model_version": "w3-synth-test",
            "selected_manifest_sha256": "a" * 64,
            "parent_bundle_manifest_sha256": "c" * 64,
            "feature_schema_version": "w3.features.v1",
            "runtime": {"system": "Linux", "machine": "x86_64", "python": "3.12.16", "packages": {}},
            "performance": {},
            "comparisons": [],
            "diagnostics": [
                "Traceback: ValueError raw_prediction_vector=[12.34, 56.78, 99.12] secret_hint=xyz",
                "failed reading C:\\Users\\owner\\models\\s32.joblib",
                "tolerance_exceeded",
            ],
        }
        cleaned = sanitize_parity_report(
            raw,
            linux_probe=fake_probe,
            source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-synth-test",
            nvidia_cuda_mib=0.0,
            baseline_provenance={"baseline_system": "Windows", "parent_bundle_manifest_sha256": "c" * 64},
        )
        dumped = json.dumps(cleaned, ensure_ascii=False)
        for forbidden in ("raw_prediction_vector", "56.78", "secret_hint", "owner", "s32.joblib"):
            self.assertNotIn(forbidden, dumped)
        self.assertIn("redacted_unallowlisted_diagnostic", cleaned["diagnostics"])
        self.assertIn("redacted_path_diagnostic", cleaned["diagnostics"])
        self.assertIn("tolerance_exceeded", cleaned["diagnostics"])
        self.assertFalse(cleaned["actual_real_w3_model_bytes_present"])
        self.assertEqual(cleaned["provenance_mode"], "simulated_synthetic_fixture")
        self.assertEqual(cleaned["real_w3_linux_py312_abi_parity"], "not_applicable_synthetic_fixture")
        self.assertEqual(cleaned["real_w3_gate_status"], "blocked")

    def test_ci_synthetic_parity_mode_runs_genuine_verify_parity_with_honesty_markers(self) -> None:
        """Task A：ci-synthetic-parity 模式以無 Mock 真實 run_verify_parity 驗證正向＋6 項負向，且誠實標記非真實 W3 模型。"""
        is_linux_py312 = platform.system() == "Linux" and sys.version_info[:2] == (3, 12)
        code, summary = run_ci_synthetic_parity_mode(
            require_linux_py312=is_linux_py312,
            nvidia_mib_fn=lambda: 0.0,
        )
        self.assertEqual(code, 0, msg=summary)
        self.assertEqual(summary["status"], "passed")
        self.assertTrue(summary["ci_synthetic_parity_passed"])
        self.assertTrue(summary["is_synthetic_bundle"])
        self.assertFalse(summary["actual_real_w3_model_bytes_present"])
        self.assertEqual(summary["provenance_mode"], "simulated_synthetic_fixture")
        self.assertEqual(summary["real_w3_linux_py312_abi_parity"], "not_applicable_synthetic_fixture")
        self.assertEqual(summary["real_w3_gate_status"], "blocked")
        self.assertFalse(summary["linux_py312_verified"])
        self.assertFalse(summary["cross_platform_windows_to_linux_verified"])
        self.assertTrue(summary["raw_predictions_omitted_for_sanitization"])

        neg = summary["negative_checks"]
        for key in (
            "tampered_baseline_value",
            "tampered_parent_source_sha",
            "tampered_selected_manifest_sha",
            "wrong_gpu_cuda_wheel",
            "missing_stations_non_synthetic_policy",
            "runtime_exception_sanitized",
        ):
            self.assertTrue(neg[key]["passed"], msg=f"negative check {key} failed: {neg[key]}")

        self.assertEqual(assert_no_sensitive_paths_or_secrets(json.dumps(summary, ensure_ascii=False)), [])

        # 若強制 require_linux_py312=True 但探測為 Windows 主機 -> 必回 blocked (exit 2)
        win_probe = {"host_system": "Windows", "host_python": "3.14", "linux_runtime_available": False, "available_backends": [], "os_modified": False}
        code_blk, rep_blk = run_ci_synthetic_parity_mode(
            require_linux_py312=True,
            probe_fn=lambda: win_probe,
        )
        self.assertEqual(code_blk, 2)
        self.assertEqual(rep_blk["status"], "blocked")
        self.assertEqual(rep_blk["real_w3_gate_status"], "blocked")
        self.assertFalse(rep_blk["actual_real_w3_model_bytes_present"])

    def test_canary_manifest_three_tier_size_summary_and_no_install_ci_contract(self) -> None:
        """Task B/C：Canary Build Manifest 三層容量清楚分離，且 CI 與文件遵守免安裝／零私有資產上傳契約。"""
        manifest = build_canary_manifest(
            require_no_nvidia_on_linux=False,
            require_postgres=False,
            run_synthetic_benchmark=False,
            check_lite_boot=True,
            max_standard_limit_mb=2000.0,
        )
        tiers = manifest["three_tier_size_summary"]
        self.assertTrue(tiers["tier_1_linux_venv_plus_app_measured"]["is_measured"])
        self.assertFalse(tiers["tier_1_linux_venv_plus_app_measured"]["is_vercel_deployed_measurement"])
        self.assertTrue(tiers["tier_2_real_18_models_estimated"]["is_estimated"])
        self.assertFalse(tiers["tier_2_real_18_models_estimated"]["is_vercel_deployed_measurement"])
        self.assertEqual(tiers["tier_3_vercel_deployed_uncompressed_function"]["status"], "not_run")
        self.assertFalse(tiers["tier_3_vercel_deployed_uncompressed_function"]["is_vercel_deployed_measurement"])
        self.assertIsNone(tiers["tier_3_vercel_deployed_uncompressed_function"]["build_log_uncompressed_mb"])

        ci_text = (REPO_ROOT / ".github" / "workflows" / "python-ci.yml").read_text(encoding="utf-8")
        self.assertIn("--mode ci-synthetic-parity", ci_text)
        self.assertIn("--require-linux-py312", ci_text)
        self.assertNotIn("MOENV_API_KEY", ci_text)
        self.assertNotIn("AIRGUARD_MODEL_MANIFEST_SHA256", ci_text)
        self.assertNotIn(".joblib", ci_text)

        roadmap_path = REPO_ROOT / "docs" / "w6c2b2b-no-install-roadmap.md"
        self.assertTrue(roadmap_path.is_file())
        roadmap_text = roadmap_path.read_text(encoding="utf-8")
        for token in (
            "real_w3_linux_py312_abi_parity=passed",
            "51063903844",
            "dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J",
            "cloud_postgres=not_configured",
            "hourly_collector_schedule=disabled",
            "ml_live_verified=not_run",
            "actual_real_w3_model_bytes_present",
            "Owner Approval Checklist",
            "w3_test_split=sealed_not_evaluated",
        ):
            self.assertIn(token, roadmap_text)


if __name__ == "__main__":
    unittest.main()
