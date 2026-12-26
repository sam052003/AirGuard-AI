"""W6c2b2a｜真實 W3 Linux Parity 包裝工具、Canary Build Manifest、六站收集就緒與停用模板之離線負向／契約測試。

誠實聲明：
- 本檔案全數為離線合成與契約測試，**絕不**代替真實本機 18 檔 W3 模型於 Linux Python 3.12 之 ABI Parity，
  亦**絕不**代替 Vercel 實際部署後之 500 MB Function Bundle 量測。
"""
from __future__ import annotations

import json
import hashlib
import platform
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from airguard.baselines import load_hourly_pm25_source  # noqa: E402
from airguard.hourly_collector import (  # noqa: E402
    TAICHUNG_6_STATION_IDS,
    collect_aqx_p432_payload_once,
    evaluate_collector_readiness,
)
from airguard.hourly_store import SQLiteHourlyObservationStore  # noqa: E402
from airguard.ml import evaluate_station_ml, save_model_bundle  # noqa: E402
from airguard.moenv import UTC  # noqa: E402
from scripts.w6c2_model_linux_parity import run_export_and_baseline  # noqa: E402
from scripts.w6c2b2a_canary_build_manifest import (  # noqa: E402
    build_canary_manifest,
    check_pyproject_default_dependencies_lite,
    collect_wheel_inventory_and_lock_audit,
    parse_lockfile_pins,
)
from scripts.w6c2b2a_real_w3_local_parity import (  # noqa: E402
    assert_no_sensitive_paths_or_secrets,
    probe_local_linux_runtime,
    run_export_windows_baseline_mode,
    run_local_parity_workflow,
    run_verify_linux_mode,
    sanitize_parity_report,
)


def _fake_verify_ok_6_stations(*, is_synthetic: bool = False) -> dict[str, Any]:
    comparisons = []
    for sid in ("28", "29", "30", "31", "32", "88"):
        for h in (1, 3, 6):
            comparisons.append(
                {
                    "station_id": sid,
                    "horizon_h": h,
                    "model_name": "xgboost",
                    "baseline_pm25_ug_m3": 25.1234,  # 應於脫敏報告中剔除
                    "actual_pm25_ug_m3": 25.123401,  # 應於脫敏報告中剔除
                    "abs_diff_ug_m3": 1e-6,
                    "rel_diff": 5e-8,
                    "within_tolerance": True,
                }
            )
    return {
        "status": "passed",
        "is_synthetic_bundle": is_synthetic,
        "linux_py312_verified": not is_synthetic,
        "model_version": "w3-v1-f25afb32-ffca6a0b",
        "selected_manifest_sha256": "a" * 64,
        "split_manifest_sha256": "b" * 64,
        "feature_schema_version": "w3.features.v1",
        "runtime": {"system": "Linux", "machine": "x86_64", "python": "3.12.16", "packages": {"xgboost": "3.2.0"}},
        "performance": {"cold_load_ms": 120.5, "per_station_infer_ms_avg": 14.2, "peak_rss_mib": 210.0},
        "comparisons": comparisons,
        "diagnostics": [],
    }


def _fake_windows_baseline_json(
    *,
    system: str = "Windows",
    offset_pm25: float = 0.0,
    parent_sha: str = "c" * 64,
) -> dict[str, Any]:
    preds = []
    sel_files: dict[str, str] = {}
    for sid in ("28", "29", "30", "31", "32", "88"):
        for h in (1, 3, 6):
            preds.append(
                {
                    "station_id": sid,
                    "horizon_h": h,
                    "model_name": "xgboost",
                    "pm25_ug_m3": round(25.0 + offset_pm25, 4),
                }
            )
            sel_files[f"station_{sid}_h{h}_xgboost.joblib"] = "f" * 64
    return {
        "schema_version": "w6c2.model_parity.v1",
        "runtime": {"system": system, "machine": "AMD64", "python": "3.14.3"},
        "input_fixture_sha256": "e" * 64,
        "model_version": "w3-v1-f25afb32-ffca6a0b",
        "parent_bundle_manifest_sha256": parent_sha,
        "selected_manifest_sha256": "a" * 64,
        "selected_file_sha256s": sel_files,
        "feature_schema_version": "w3.features.v1",
        "predictions": preds,
    }


def _make_fake_dist(name: str, version: str) -> Any:
    return SimpleNamespace(
        metadata={"Name": name},
        version=version,
        read_text=lambda fname: f"{name}-{version}.dist-info/METADATA,,100\n" if fname == "RECORD" else None,
        files=[],
    )


class TestW6c2b2aRealW3LocalParityWrapper(unittest.TestCase):
    def test_probe_read_only_no_linux_backends_returns_blocked_exit_2(self) -> None:
        probe = probe_local_linux_runtime(
            which_fn=lambda _name: None,
            system_name="Windows",
            python_version_tuple=(3, 14),
        )
        self.assertFalse(probe["linux_runtime_available"])
        self.assertEqual(probe["available_backends"], [])
        self.assertFalse(probe["os_modified"])

        code, rep = run_local_parity_workflow(
            mode="probe-only",
            expected_source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256="d" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            probe_fn=lambda: probe,
        )
        self.assertEqual(code, 2)
        self.assertEqual(rep["status"], "blocked")
        self.assertEqual(rep["gate_reason"], "linux_py312_runtime_unavailable")
        self.assertEqual(rep["real_w3_linux_py312_abi_parity"], "blocked")
        self.assertFalse(rep["linux_py312_verified"])
        self.assertEqual(assert_no_sensitive_paths_or_secrets(json.dumps(rep, ensure_ascii=False)), [])

    def test_probe_docker_binary_present_but_daemon_down_selects_wsl_not_docker(self) -> None:
        """修正 2 回歸：docker.exe 存在但 Daemon 未啟動時，available_backends 不可含 docker。"""
        def _fake_which(name: str) -> str | None:
            return f"C:\\Tools\\{name}.exe" if name in {"docker", "wsl"} else None

        def _fake_run(cmd: list[str], **_kwargs: Any) -> Any:
            if cmd[0] == "docker":
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"error during connect: daemon not running")
            out = "  NAME            STATE           VERSION\r\n* Ubuntu-24.04    Running         2\r\n".encode("utf-16-le")
            return SimpleNamespace(returncode=0, stdout=out, stderr=b"")

        probe = probe_local_linux_runtime(
            which_fn=_fake_which,
            run_fn=_fake_run,
            system_name="Windows",
            python_version_tuple=(3, 14),
        )
        self.assertTrue(probe["linux_runtime_available"])
        self.assertNotIn("docker", probe["available_backends"])
        self.assertEqual(probe["available_backends"], ["wsl2"])
        self.assertFalse(probe["checks"]["docker"]["available"])
        self.assertTrue(probe["checks"]["wsl2"]["available"])

    def test_probe_handles_utf16_wsl_no_distro_without_crash(self) -> None:
        def _fake_which(name: str) -> str | None:
            return "C:\\Windows\\System32\\wsl.exe" if name == "wsl" else None

        def _fake_run(_cmd: list[str], **_kwargs: Any) -> Any:
            msg = "未安裝Windows 子系統 Linux 版。".encode("utf-16-le")
            return SimpleNamespace(returncode=1, stdout=b"", stderr=msg)

        probe = probe_local_linux_runtime(
            which_fn=_fake_which,
            run_fn=_fake_run,
            system_name="Windows",
            python_version_tuple=(3, 14),
        )
        self.assertFalse(probe["linux_runtime_available"])
        self.assertEqual(probe["checks"]["wsl2"]["reason"], "no_wsl_distro_installed")

    def test_missing_source_or_selected_external_sha_pin_is_blocked(self) -> None:
        """修正 2 回歸：source 與 selected 兩組 64 位 SHA256 皆強制外部鎖定，缺任一必回 blocked。"""
        fake_probe = {"linux_runtime_available": True, "available_backends": ["native_linux_py312"], "os_modified": False}

        # 缺 source SHA
        code1, rep1 = run_local_parity_workflow(
            mode="verify-linux",
            expected_source_manifest_sha256="not-a-64-hex-sha",
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            probe_fn=lambda: fake_probe,
        )
        self.assertEqual(code1, 2)
        self.assertEqual(rep1["gate_reason"], "expected_source_manifest_sha256_required")

        # 缺 selected SHA（絕不可退回自算 SHA）
        code2, rep2 = run_local_parity_workflow(
            mode="verify-linux",
            expected_source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256=None,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            probe_fn=lambda: fake_probe,
        )
        self.assertEqual(code2, 2)
        self.assertEqual(rep2["gate_reason"], "expected_selected_manifest_sha256_required")

        # 缺模型版號
        code3, rep3 = run_local_parity_workflow(
            mode="verify-linux",
            expected_source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="",
            probe_fn=lambda: fake_probe,
        )
        self.assertEqual(code3, 2)
        self.assertEqual(rep3["gate_reason"], "expected_model_version_required")

    def test_verify_linux_requires_windows_baseline_and_fails_when_windows_differs_from_linux_self(self) -> None:
        """修正 1 回歸：缺 Windows 基線必 blocked、Linux 來源基線必 failed、Windows 數值刻意與 Linux 不同必 failed。"""
        native_linux_probe = {"linux_runtime_available": True, "available_backends": ["native_linux_py312"], "os_modified": False}

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            sel_dir = tmp_p / "selected_18"
            sel_dir.mkdir()
            (sel_dir / "bundle_manifest.json").write_text("{}", encoding="utf-8")

            # 1) 缺少 Windows 基線檔 -> blocked（絕不在 Linux 自己生基線比對自己）
            c_missing, r_missing = run_verify_linux_mode(
                selected_bundle_dir=sel_dir,
                baseline_json=None,
                expected_source_manifest_sha256="c" * 64,
                expected_selected_manifest_sha256="a" * 64,
                expected_model_version="w3-v1-f25afb32-ffca6a0b",
                probe_fn=lambda: native_linux_probe,
                nvidia_mib_fn=lambda: 0.0,
            )
            self.assertEqual(c_missing, 2)
            self.assertEqual(r_missing["gate_reason"], "windows_baseline_json_required")
            self.assertEqual(r_missing["real_w3_linux_py312_abi_parity"], "blocked")

            # 2) 傳入 Linux 產出的基線（自我比對偽裝）-> failed
            linux_base_file = tmp_p / "linux_self_baseline.json"
            linux_base_file.write_text(json.dumps(_fake_windows_baseline_json(system="Linux")), encoding="utf-8")
            c_self, r_self = run_verify_linux_mode(
                selected_bundle_dir=sel_dir,
                baseline_json=linux_base_file,
                expected_source_manifest_sha256="c" * 64,
                expected_selected_manifest_sha256="a" * 64,
                expected_model_version="w3-v1-f25afb32-ffca6a0b",
                probe_fn=lambda: native_linux_probe,
                nvidia_mib_fn=lambda: 0.0,
            )
            self.assertEqual(c_self, 1)
            self.assertEqual(r_self["status"], "failed")
            self.assertEqual(r_self["real_w3_linux_py312_abi_parity"], "failed")
            self.assertTrue(any("baseline_not_windows_origin" in d for d in r_self["diagnostics"]))

            # 3) 模擬 Linux 自我預測為 25.0（自比誤差為 0），但 Windows 基線刻意為 25.25（差 0.25 > 1e-4）-> 必須 failed！
            win_diff_file = tmp_p / "win_diff_baseline.json"
            win_diff_file.write_text(json.dumps(_fake_windows_baseline_json(system="Windows", offset_pm25=0.25)), encoding="utf-8")

            def _mock_linux_verify_against_baseline(
                *,
                selected_bundle_dir: Path,
                baseline_report: Mapping[str, Any],
                expected_manifest_sha256: str | None = None,
                require_linux_py312: bool = False,
                allow_synthetic: bool = False,
            ) -> dict[str, Any]:
                # 嚴格對齊真實 run_verify_parity() 簽章（接收 baseline_report: Mapping，不吞 **_kwargs）
                _ = (selected_bundle_dir, expected_manifest_sha256, require_linux_py312, allow_synthetic)
                comparisons = []
                any_fail = False
                for p in baseline_report["predictions"]:
                    linux_pred = 25.0  # Linux 本身推論固定為 25.0
                    win_pred = float(p["pm25_ug_m3"])
                    abs_d = abs(linux_pred - win_pred)
                    rel_d = abs_d / max(abs(win_pred), 1e-9)
                    within = abs_d <= 1e-4 and rel_d <= 1e-4
                    if not within:
                        any_fail = True
                    comparisons.append(
                        {
                            "station_id": p["station_id"],
                            "horizon_h": p["horizon_h"],
                            "model_name": p["model_name"],
                            "baseline_pm25_ug_m3": win_pred,
                            "actual_pm25_ug_m3": linux_pred,
                            "abs_diff_ug_m3": abs_d,
                            "rel_diff": rel_d,
                            "within_tolerance": within,
                        }
                    )
                return {
                    "status": "failed" if any_fail else "passed",
                    "is_synthetic_bundle": False,
                    "linux_py312_verified": not any_fail,
                    "model_version": "w3-v1-f25afb32-ffca6a0b",
                    "selected_manifest_sha256": "a" * 64,
                    "split_manifest_sha256": "b" * 64,
                    "feature_schema_version": "w3.features.v1",
                    "runtime": {"system": "Linux", "machine": "x86_64", "python": "3.12.16", "packages": {"xgboost": "3.2.0"}},
                    "performance": {"cold_load_ms": 88.0, "per_station_infer_ms_avg": 12.0, "peak_rss_mib": 190.0},
                    "comparisons": comparisons,
                    "diagnostics": ["tolerance_exceeded"] if any_fail else [],
                }

            c_diff, r_diff = run_verify_linux_mode(
                selected_bundle_dir=sel_dir,
                baseline_json=win_diff_file,
                expected_source_manifest_sha256="c" * 64,
                expected_selected_manifest_sha256="a" * 64,
                expected_model_version="w3-v1-f25afb32-ffca6a0b",
                probe_fn=lambda: native_linux_probe,
                nvidia_mib_fn=lambda: 0.0,
                verify_fn=_mock_linux_verify_against_baseline,
            )
            self.assertEqual(c_diff, 1)
            self.assertEqual(r_diff["status"], "failed")
            self.assertEqual(r_diff["real_w3_linux_py312_abi_parity"], "failed")
            self.assertFalse(r_diff["cross_platform_windows_to_linux_verified"])
            self.assertGreater(r_diff["max_abs_diff_ug_m3"], 0.2)

            # 4) Windows 基線吻合（25.0）＋ 零 CUDA -> passed，且報告中不含未脫敏預測值欄位
            win_ok_file = tmp_p / "win_ok_baseline.json"
            win_ok_file.write_text(json.dumps(_fake_windows_baseline_json(system="Windows", offset_pm25=0.0)), encoding="utf-8")
            c_ok, r_ok = run_verify_linux_mode(
                selected_bundle_dir=sel_dir,
                baseline_json=win_ok_file,
                expected_source_manifest_sha256="c" * 64,
                expected_selected_manifest_sha256="a" * 64,
                expected_model_version="w3-v1-f25afb32-ffca6a0b",
                probe_fn=lambda: native_linux_probe,
                nvidia_mib_fn=lambda: 0.0,
                verify_fn=_mock_linux_verify_against_baseline,
            )
            self.assertEqual(c_ok, 0)
            self.assertEqual(r_ok["status"], "passed")
            self.assertTrue(r_ok["cross_platform_windows_to_linux_verified"])
            self.assertTrue(r_ok["raw_predictions_omitted_for_sanitization"])
            for pair in r_ok["per_pair_summary"]:
                self.assertNotIn("baseline_pm25_ug_m3", pair)
                self.assertNotIn("actual_pm25_ug_m3", pair)

    def test_sanitize_parity_report_enforces_sha_version_stations_cuda_drift_and_no_path_leak(self) -> None:
        fake_probe = {"linux_runtime_available": True, "available_backends": ["docker"], "os_modified": False}
        win_prov = {"baseline_system": "Windows", "baseline_python": "3.14.3"}

        # 1) 合法 6 站 × 3 時距（18/18）、零 CUDA、Windows 來源 -> passed 且不含未脫敏預測值
        ok = sanitize_parity_report(
            _fake_verify_ok_6_stations(is_synthetic=False),
            linux_probe=fake_probe,
            source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=0.0,
            baseline_provenance=win_prov,
        )
        self.assertEqual(ok["status"], "passed")
        self.assertEqual(ok["real_w3_linux_py312_abi_parity"], "passed")
        self.assertEqual(ok["verified_pairs_count"], 18)
        self.assertNotIn("baseline_pm25_ug_m3", json.dumps(ok))

        # 2) 未執行 CUDA 檢查（nvidia_cuda_mib=None）-> failed（不可略過 CPU-only 驗證）
        no_cuda_check = sanitize_parity_report(
            _fake_verify_ok_6_stations(is_synthetic=False),
            linux_probe=fake_probe,
            source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=None,
            baseline_provenance=win_prov,
        )
        self.assertEqual(no_cuda_check["status"], "failed")
        self.assertIn("linux_cuda_check_missing", no_cuda_check["diagnostics"])

        # 3) 合成封包絕不可標記 real_w3_linux_py312_abi_parity == passed
        synth = sanitize_parity_report(
            _fake_verify_ok_6_stations(is_synthetic=True),
            linux_probe=fake_probe,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=0.0,
            baseline_provenance=win_prov,
        )
        self.assertEqual(synth["real_w3_linux_py312_abi_parity"], "not_applicable_synthetic_fixture")
        self.assertFalse(synth["linux_py312_verified"])

        # 4) 模型版本／SHA／缺站／NVIDIA CUDA／數值飄移／敏感路徑 -> 全數攔截或脫敏
        bad_ver = sanitize_parity_report(
            _fake_verify_ok_6_stations(is_synthetic=False),
            linux_probe=fake_probe,
            source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v9-wrong",
            nvidia_cuda_mib=0.0,
            baseline_provenance=win_prov,
        )
        self.assertEqual(bad_ver["status"], "failed")

        bad_cuda = sanitize_parity_report(
            _fake_verify_ok_6_stations(is_synthetic=False),
            linux_probe=fake_probe,
            source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=310.5,
            baseline_provenance=win_prov,
        )
        self.assertEqual(bad_cuda["status"], "failed")
        self.assertTrue(any("linux_cuda_wheel_detected" in d for d in bad_cuda["diagnostics"]))

        leaky_raw = _fake_verify_ok_6_stations(is_synthetic=False)
        leaky_raw["diagnostics"] = ["error at C:\\Users\\secret_owner\\Desktop\\AirGuard-AI\\models\\x.joblib"]
        cleaned = sanitize_parity_report(
            leaky_raw,
            linux_probe=fake_probe,
            source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=0.0,
            baseline_provenance=win_prov,
        )
        self.assertNotIn("secret_owner", json.dumps(cleaned, ensure_ascii=False))
        self.assertIn("redacted_path_diagnostic", cleaned["diagnostics"])
        self.assertIn("windows_abs_path", assert_no_sensitive_paths_or_secrets("C:\\Users\\alice\\project"))
        self.assertIn("windows_abs_path", assert_no_sensitive_paths_or_secrets("D:\\Research\\models\\m.joblib"))
        self.assertIn("windows_unc_path", assert_no_sensitive_paths_or_secrets("\\\\fileserver\\private\\model.joblib"))
        self.assertIn("posix_abs_path", assert_no_sensitive_paths_or_secrets("/home/alice/project"))
        self.assertIn("posix_abs_path", assert_no_sensitive_paths_or_secrets("/work/models/s32.joblib"))
        self.assertIn("posix_abs_path", assert_no_sensitive_paths_or_secrets("/tmp/private/baseline.json"))
        self.assertIn("db_password_url", assert_no_sensitive_paths_or_secrets("postgresql://u:pw@host/db"))

    def test_real_end_to_end_verify_linux_mode_without_mock_synthetic_fixture(self) -> None:
        """Round 2 BLOCKER 1 端到端整合回歸：不注入 verify_fn Mock，真實呼叫底層 run_verify_parity() 驗證介面與誤差檢核。"""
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
            src_dir = tmp_p / "src_bundle"
            sel_dir = tmp_p / "selected_bundle"
            save_model_bundle(
                src_dir,
                evaluation=eval_res,
                fitted_models=fitted,
                provenances=[prov],
                split_manifest_sha256="synthetic-w6c2b2a-e2e-split",
                qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
            )
            src_sha = hashlib.sha256((src_dir / "bundle_manifest.json").read_bytes()).hexdigest()
            raw_manifest = json.loads((src_dir / "bundle_manifest.json").read_text(encoding="utf-8"))
            mv = str(raw_manifest["model_version"])

            base_report = run_export_and_baseline(
                source_bundle_dir=src_dir,
                output_selected_dir=sel_dir,
                expected_source_manifest_sha256=src_sha,
                expected_model_version=mv,
                allow_synthetic=True,
            )
            self.assertEqual(base_report["status"], "passed", msg=base_report.get("diagnostics"))
            sel_sha = str(base_report["selected_manifest_sha256"])

            # 標記為 Windows 來源之合成基線 JSON，驗證真實 run_verify_parity(baseline_report=...) 端到端介面
            win_base = json.loads(json.dumps(base_report))
            win_base.setdefault("runtime", {})["system"] = "Windows"
            win_base_path = tmp_p / "win_synth_baseline.json"
            win_base_path.write_text(json.dumps(win_base, ensure_ascii=False), encoding="utf-8")

            is_linux_py312 = platform.system() == "Linux" and sys.version_info[:2] == (3, 12)
            # 關鍵：verify_fn=None 直接呼叫真實 run_verify_parity()！
            code_ok, rep_ok = run_verify_linux_mode(
                selected_bundle_dir=sel_dir,
                baseline_json=win_base_path,
                expected_source_manifest_sha256=src_sha,
                expected_selected_manifest_sha256=sel_sha,
                expected_model_version=mv,
                allow_synthetic_fixture=True,
                require_linux_py312=is_linux_py312,
                nvidia_mib_fn=lambda: 0.0,
                verify_fn=None,
            )
            self.assertEqual(code_ok, 0, msg=rep_ok)
            self.assertEqual(rep_ok["status"], "passed")
            # 誠實界線：合成 Fixture 端到端成功絕不可宣稱真實 W3 Linux ABI 通過
            self.assertEqual(rep_ok["real_w3_linux_py312_abi_parity"], "not_applicable_synthetic_fixture")
            self.assertFalse(rep_ok["linux_py312_verified"])
            self.assertTrue(rep_ok["raw_predictions_omitted_for_sanitization"])
            self.assertEqual(assert_no_sensitive_paths_or_secrets(json.dumps(rep_ok, ensure_ascii=False)), [])

            # 刻意竄改 Windows 基線數值 +0.5 μg/m³ -> 真實 run_verify_parity() 必回 failed (exit 1)
            drifted_base = json.loads(json.dumps(win_base))
            drifted_base["predictions"][0]["pm25_ug_m3"] = float(drifted_base["predictions"][0]["pm25_ug_m3"]) + 0.5
            drifted_path = tmp_p / "win_synth_baseline_drifted.json"
            drifted_path.write_text(json.dumps(drifted_base, ensure_ascii=False), encoding="utf-8")

            code_fail, rep_fail = run_verify_linux_mode(
                selected_bundle_dir=sel_dir,
                baseline_json=drifted_path,
                expected_source_manifest_sha256=src_sha,
                expected_selected_manifest_sha256=sel_sha,
                expected_model_version=mv,
                allow_synthetic_fixture=True,
                require_linux_py312=is_linux_py312,
                nvidia_mib_fn=lambda: 0.0,
                verify_fn=None,
            )
            self.assertEqual(code_fail, 1)
            self.assertEqual(rep_fail["status"], "failed")
            self.assertGreaterEqual(rep_fail["max_abs_diff_ug_m3"], 0.49)
            self.assertEqual(rep_fail["real_w3_linux_py312_abi_parity"], "not_applicable_synthetic_fixture")

    def test_model_runtime_exceptions_fail_closed_without_traceback_or_path_leak(self) -> None:
        """Round 2 BLOCKER 2 回歸：模型反序列化／ABI 例外必安全回 failed 與脫敏診斷碼，絕不洩露路徑或密碼。"""
        native_linux_probe = {"linux_runtime_available": True, "available_backends": ["native_linux_py312"], "os_modified": False}

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            sel_dir = tmp_p / "selected_18"
            sel_dir.mkdir()
            (sel_dir / "bundle_manifest.json").write_text("{}", encoding="utf-8")
            win_base_file = tmp_p / "win_base.json"
            win_base_file.write_text(json.dumps(_fake_windows_baseline_json(system="Windows")), encoding="utf-8")

            for exc_obj, expected_cls in (
                (ModuleNotFoundError("No module named 'sklearn._legacy' at C:\\Users\\alice\\work\\models\\s32.joblib"), "ModuleNotFoundError"),
                (AttributeError("Can't get attribute '_xgb' on /work/models/secret.joblib and D:\\Research\\pw=topsecret"), "AttributeError"),
            ):
                def _boom(
                    *,
                    selected_bundle_dir: Path,
                    baseline_report: Mapping[str, Any],
                    expected_manifest_sha256: str | None = None,
                    require_linux_py312: bool = False,
                    allow_synthetic: bool = False,
                    _err: BaseException = exc_obj,
                ) -> dict[str, Any]:
                    _ = (selected_bundle_dir, baseline_report, expected_manifest_sha256, require_linux_py312, allow_synthetic)
                    raise _err

                code, rep = run_verify_linux_mode(
                    selected_bundle_dir=sel_dir,
                    baseline_json=win_base_file,
                    expected_source_manifest_sha256="c" * 64,
                    expected_selected_manifest_sha256="a" * 64,
                    expected_model_version="w3-v1-f25afb32-ffca6a0b",
                    probe_fn=lambda: native_linux_probe,
                    nvidia_mib_fn=lambda: 0.0,
                    verify_fn=_boom,
                )
                self.assertEqual(code, 1)
                self.assertEqual(rep["status"], "failed")
                self.assertEqual(rep["reason"], f"model_runtime_exception:{expected_cls}")
                self.assertEqual(rep["real_w3_linux_py312_abi_parity"], "failed")
                self.assertFalse(rep["linux_py312_verified"])
                self.assertEqual(rep["diagnostics"], [f"model_runtime_exception:{expected_cls}"])
                dumped = json.dumps(rep, ensure_ascii=False)
                for secret in ("alice", "C:\\Users", "/work/models", "D:\\Research", "topsecret", "s32.joblib"):
                    self.assertNotIn(secret, dumped)
                self.assertEqual(assert_no_sensitive_paths_or_secrets(dumped), [])

            # Windows 匯出路徑發生反序列化例外同樣必須 fail-closed 且零 UNC 路徑洩漏
            def _boom_export(**_kwargs: Any) -> dict[str, Any]:
                raise AttributeError("pickle load failed at \\\\fileserver\\private\\model.joblib")

            exp_code, exp_rep = run_export_windows_baseline_mode(
                source_bundle_dir=sel_dir,
                output_selected_dir=tmp_p / "out_sel",
                baseline_json_out=tmp_p / "out_base.json",
                expected_source_manifest_sha256="c" * 64,
                expected_selected_manifest_sha256="a" * 64,
                expected_model_version="w3-v1-f25afb32-ffca6a0b",
                system_name="Windows",
                export_fn=_boom_export,
            )
            self.assertEqual(exp_code, 1)
            self.assertEqual(exp_rep["status"], "failed")
            self.assertEqual(exp_rep["reason"], "model_runtime_exception:AttributeError")
            self.assertEqual(exp_rep["real_w3_linux_py312_abi_parity"], "blocked")
            exp_dumped = json.dumps(exp_rep, ensure_ascii=False)
            self.assertNotIn("fileserver", exp_dumped)
            self.assertEqual(assert_no_sensitive_paths_or_secrets(exp_dumped), [])

    def test_ps1_and_sh_wrappers_route_through_unified_sanitizer_and_probe_backends(self) -> None:
        """修正 2 回歸：確認 .sh 與 .ps1 皆經過同一脫敏入口並依 probe available_backends 選後端。"""
        sh_text = (REPO_ROOT / "scripts" / "w6c2b2a_real_w3_local_parity.sh").read_text(encoding="utf-8")
        self.assertIn("scripts/w6c2b2a_real_w3_local_parity.py", sh_text)
        self.assertIn("--mode verify-linux", sh_text)
        self.assertIn("--expected-source-manifest-sha256", sh_text)
        self.assertIn("--expected-selected-manifest-sha256", sh_text)
        self.assertIn("--expected-model-version", sh_text)
        self.assertNotIn("scripts/w6c2_model_linux_parity.py", sh_text)

        ps1_text = (REPO_ROOT / "scripts" / "w6c2b2a_real_w3_local_parity.ps1").read_text(encoding="utf-8")
        self.assertIn("ConvertFrom-Json", ps1_text)
        self.assertIn("available_backends", ps1_text)
        self.assertIn("--mode export-windows-baseline", ps1_text)
        self.assertNotIn("Get-Command docker", ps1_text)


class TestW6c2b2aSixStationCollectorReadinessGate(unittest.TestCase):
    def test_collector_readiness_six_stations_missing_warmup_stale_and_ready(self) -> None:
        """修正 3 回歸：驗證缺站（1/6）、初期暖機（6/6 最新但歷史<6）、過期（1 站 >2h）與六站完整達標。"""
        with SQLiteHourlyObservationStore(":memory:") as store:
            obs_t0 = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)
            ret_t0 = obs_t0 + timedelta(minutes=10)

            # 1) 僅 1 站寫入、其餘 5 站缺漏 -> ingestion degraded, ml_readiness failed (絕不因 accepted > 0 就通過)
            payload_1st = {
                "records": [
                    {"siteid": "32", "sitename": "西屯", "aqi": "55", "pm2.5": "18", "publishtime": "2026/12/01 22:00:00"}
                ]
            }
            rep_1st = collect_aqx_p432_payload_once(payload_1st, store, retrieved_at_utc=ret_t0)
            v1 = evaluate_collector_readiness(rep_1st)
            self.assertEqual(v1["ingestion_status"], "degraded")
            self.assertFalse(v1["ingestion_success"])
            self.assertEqual(v1["ml_readiness_status"], "failed")
            self.assertFalse(v1["ml_history_ready"])
            self.assertEqual(v1["failing_station_count"], 5)

        # 2) 6/6 站皆成功寫入 1 小時（新鮮 <=2h，但尚缺 24h >= 6 筆）-> ingestion passed 但 ml_readiness 為 blocked_warmup（ml_history_ready=False）
        with SQLiteHourlyObservationStore(":memory:") as store_warm, tempfile.TemporaryDirectory() as tmp:
            payload_6st = {
                "records": [
                    {"siteid": sid, "sitename": f"站{sid}", "aqi": "55", "pm2.5": "18", "publishtime": "2026/12/01 22:00:00"}
                    for sid in TAICHUNG_6_STATION_IDS
                ]
            }
            rep_warm = collect_aqx_p432_payload_once(payload_6st, store_warm, retrieved_at_utc=ret_t0)
            v_warm = evaluate_collector_readiness(rep_warm)
            self.assertEqual(v_warm["ingestion_status"], "passed")
            self.assertTrue(v_warm["ingestion_success"])
            self.assertEqual(v_warm["ml_readiness_status"], "blocked_warmup")
            self.assertFalse(v_warm["ml_history_ready"])
            self.assertEqual(v_warm["warmup_station_count"], 6)

            # CLI verify-readiness 預設嚴格回 exit 2；帶 --allow-warmup-exit-zero 回 exit 0 且仍標 ml_history_ready=False
            warm_json = Path(tmp) / "warm.json"
            warm_json.write_text(json.dumps(rep_warm, ensure_ascii=False), encoding="utf-8")
            p_strict = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "w6c2b_hourly_collector.py"), "--mode", "verify-readiness", "--readiness-input-json", str(warm_json)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_strict.returncode, 2)
            p_warm = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "w6c2b_hourly_collector.py"), "--mode", "verify-readiness", "--readiness-input-json", str(warm_json), "--allow-warmup-exit-zero"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_warm.returncode, 0)
            self.assertFalse(json.loads(p_warm.stdout)["ml_history_ready"])

            # 3) 連續 6 小時（09:00Z..14:00Z）6 站完整收集 -> 6/6 同時滿足 ingestion_success & ml_history_ready
            for h_off in range(5):
                obs = datetime(2026, 12, 1, 9 + h_off, 0, tzinfo=UTC)
                tw_str = (obs + timedelta(hours=8)).strftime("%Y/%m/%d %H:%M:%S")
                p_h = {
                    "records": [
                        {"siteid": sid, "sitename": f"站{sid}", "aqi": "55", "pm2.5": str(18 + h_off), "publishtime": tw_str}
                        for sid in TAICHUNG_6_STATION_IDS
                    ]
                }
                collect_aqx_p432_payload_once(p_h, store_warm, retrieved_at_utc=obs + timedelta(minutes=10))
            rep_ready = collect_aqx_p432_payload_once(payload_6st, store_warm, retrieved_at_utc=ret_t0 + timedelta(minutes=2))
            v_ready = evaluate_collector_readiness(rep_ready)
            self.assertEqual(v_ready["ingestion_status"], "passed")
            self.assertEqual(v_ready["ml_readiness_status"], "passed")
            self.assertTrue(v_ready["ml_history_ready"])
            self.assertEqual(v_ready["ready_station_count"], 6)

            # 4) 其中 1 站（站 30）資料過期（lag = 2.5h > 2.0h）-> ml_readiness 必為 failed（即使帶 --allow-warmup-exit-zero 也回 exit 1）
            rep_stale = json.loads(json.dumps(rep_ready))
            rep_stale["per_station_freshness_sli"]["30"]["freshness_lag_hours"] = 2.5
            rep_stale["per_station_freshness_sli"]["30"]["wall_clock_fresh"] = False
            rep_stale["per_station_freshness_sli"]["30"]["eligible_for_w3_ml"] = False
            v_stale = evaluate_collector_readiness(rep_stale)
            self.assertEqual(v_stale["ml_readiness_status"], "failed")
            self.assertFalse(v_stale["ml_history_ready"])
            self.assertEqual(v_stale["failing_stations"], ["30"])

            stale_json = Path(tmp) / "stale.json"
            stale_json.write_text(json.dumps(rep_stale, ensure_ascii=False), encoding="utf-8")
            p_stale = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "w6c2b_hourly_collector.py"), "--mode", "verify-readiness", "--readiness-input-json", str(stale_json), "--allow-warmup-exit-zero"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_stale.returncode, 1)


class TestW6c2b2aCanaryManifestAndTemplates(unittest.TestCase):
    def test_pyproject_lite_default_preserved_and_polluted_rejected(self) -> None:
        real_check = check_pyproject_default_dependencies_lite()
        self.assertTrue(real_check["lite_default_preserved"], msg=real_check)
        self.assertTrue(real_check["cpu_only_production_safe"], msg=real_check)
        self.assertTrue(real_check["has_linux_xgboost_cpu"], msg=real_check)
        self.assertEqual(real_check["forbidden_heavy_deps_found"], [])

        with tempfile.TemporaryDirectory() as tmp:
            bad_toml = Path(tmp) / "pyproject.toml"
            bad_toml.write_text(
                '[project]\nname = "x"\ndependencies = ["fastapi>=0.115.0", "xgboost>=3.1.0", "nvidia-nccl-cu12==2.32.7", "PyNaCl==1.6.2"]\n',
                encoding="utf-8",
            )
            bad_check = check_pyproject_default_dependencies_lite(bad_toml)
            self.assertFalse(bad_check["lite_default_preserved"])
            self.assertFalse(bad_check["cpu_only_production_safe"])
            self.assertIn("xgboost(unguarded_linux_cuda)", bad_check["forbidden_heavy_deps_found"])
            self.assertIn("nvidia-nccl-cu12", bad_check["forbidden_heavy_deps_found"])
            self.assertIn("pynacl", bad_check["forbidden_heavy_deps_found"])

    def test_canary_lock_audit_rejects_empty_missing_required_and_linux_gpu_wheels(self) -> None:
        """修正 4 回歸：空清單、缺 xgboost-cpu、缺 psycopg-binary 或含 Linux nvidia-* 皆必回 audit_passed=False。"""
        _, linux_pins = parse_lockfile_pins(python_version="3.12", platform_system="Linux")
        full_linux_dists = [
            _make_fake_dist(name, vers[0])
            for name, vers in linux_pins.items()
            if name not in {"xgboost", "nvidia-nccl-cu12"}
        ]

        # 1) 完整目標 Linux [ml-cpu,postgres] 環境 -> audit_passed=True 且明示 RECORD 非密碼學簽章
        ok = collect_wheel_inventory_and_lock_audit(
            distributions=full_linux_dists,
            python_version="3.12",
            platform_system="Linux",
            require_postgres=True,
            enforce_cpu_only_on_linux=True,
        )
        self.assertTrue(ok["audit_passed"], msg=ok)
        self.assertEqual(ok["missing_required_packages"], [])
        self.assertEqual(ok["incompatible_or_forbidden_packages"], [])
        self.assertFalse(ok["record_fingerprint_is_cryptographic_attestation"])

        # 2) 空安裝清單 -> 絕不可為 True
        empty = collect_wheel_inventory_and_lock_audit(
            distributions=[],
            python_version="3.12",
            platform_system="Linux",
        )
        self.assertFalse(empty["audit_passed"])
        self.assertFalse(empty["all_required_packages_present"])
        self.assertFalse(empty["all_checked_packages_match_lock"])
        self.assertIn("xgboost-cpu", empty["missing_required_packages"])
        self.assertIn("psycopg-binary", empty["missing_required_packages"])

        # 3) 缺少 xgboost-cpu -> 必失敗
        no_xgb = [d for d in full_linux_dists if d.metadata["Name"] != "xgboost-cpu"]
        res_no_xgb = collect_wheel_inventory_and_lock_audit(
            distributions=no_xgb,
            python_version="3.12",
            platform_system="Linux",
        )
        self.assertFalse(res_no_xgb["audit_passed"])
        self.assertEqual(res_no_xgb["missing_required_packages"], ["xgboost-cpu"])

        # 4) 缺少 psycopg-binary -> 必失敗
        no_pg = [d for d in full_linux_dists if d.metadata["Name"] != "psycopg-binary"]
        res_no_pg = collect_wheel_inventory_and_lock_audit(
            distributions=no_pg,
            python_version="3.12",
            platform_system="Linux",
        )
        self.assertFalse(res_no_pg["audit_passed"])
        self.assertEqual(res_no_pg["missing_required_packages"], ["psycopg-binary"])

        # 5) 含 Linux GPU nvidia-nccl-cu12 -> 必失敗
        with_gpu = list(full_linux_dists) + [_make_fake_dist("nvidia-nccl-cu12", "2.32.7")]
        res_gpu = collect_wheel_inventory_and_lock_audit(
            distributions=with_gpu,
            python_version="3.12",
            platform_system="Linux",
            enforce_cpu_only_on_linux=True,
        )
        self.assertFalse(res_gpu["audit_passed"])
        self.assertIn("nvidia-nccl-cu12", res_gpu["incompatible_or_forbidden_packages"])

    def test_canary_build_manifest_dry_run_honesty_and_lock_audit(self) -> None:
        manifest = build_canary_manifest(
            require_no_nvidia_on_linux=False,
            require_postgres=False,  # python-tests (py3.11/3.12) 未安裝 [postgres]；完整 [ml-cpu,postgres] 由 cpu-ml-packaging-probe 嚴格驗證
            run_synthetic_benchmark=False,
            check_lite_boot=True,
            max_standard_limit_mb=2000.0,
        )
        self.assertEqual(manifest["mode"], "dry_run_no_deploy")
        self.assertTrue(manifest["authorization_guards"]["dry_run_only"])
        self.assertFalse(manifest["authorization_guards"]["vercel_api_called"])
        self.assertFalse(manifest["authorization_guards"]["production_settings_modified"])
        self.assertFalse(manifest["authorization_guards"]["private_models_uploaded"])
        self.assertTrue(manifest["lite_production_protection"]["lite_default_preserved"])
        self.assertFalse(manifest["requirements_lock_audit"]["record_fingerprint_is_cryptographic_attestation"])
        ev = manifest["vercel_deployed_canary_evidence"]
        self.assertEqual(ev["status"], "not_run")
        self.assertFalse(ev["is_vercel_deployed_bundle_measurement"])
        self.assertFalse(ev["vercel_large_functions_5gb_beta_assumed"])
        self.assertIsNone(ev["deployment_id"])
        self.assertIsNone(ev["build_log_uncompressed_mb"])

    def test_least_privilege_sql_and_disabled_collector_template_exist_safely(self) -> None:
        sql_path = REPO_ROOT / "docs" / "sql" / "w6c2b_postgres_least_privilege.sql"
        self.assertTrue(sql_path.is_file())
        sql_text = sql_path.read_text(encoding="utf-8")
        for role_name in ("airguard_migrator", "airguard_collector", "airguard_api_reader"):
            self.assertIn(role_name, sql_text)
        self.assertIn("REVOKE CREATE ON SCHEMA public FROM PUBLIC", sql_text)
        self.assertIn("REVOKE ALL ON TABLE hourly_ingest_audit FROM airguard_api_reader", sql_text)

        tmpl_path = REPO_ROOT / "docs" / "templates" / "w6c2b2-hourly-collector.workflow.yml.example"
        self.assertTrue(tmpl_path.is_file())
        tmpl_text = tmpl_path.read_text(encoding="utf-8")
        self.assertIn("--prune-retention-hours 168", tmpl_text)
        self.assertIn("--prune-audit-retention-days 30", tmpl_text)
        self.assertIn("--mode verify-readiness", tmpl_text)
        self.assertIn('AIRGUARD_POSTGRES_AUTO_MIGRATE: "false"', tmpl_text)
        self.assertNotIn("accepted_for_upsert'] == 0", tmpl_text)
        for line in tmpl_text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("#"):
                self.assertNotRegex(stripped, r"^schedule\s*:")


if __name__ == "__main__":
    unittest.main()
