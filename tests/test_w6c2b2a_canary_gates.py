"""W6c2b2a｜真實 W3 Linux Parity 包裝工具、Canary Build Manifest 與停用模板之離線負向／契約測試。

誠實聲明：
- 本檔案全數為離線合成與契約測試，**絕不**代替真實本機 18 檔 W3 模型於 Linux Python 3.12 之 ABI Parity，
  亦**絕不**代替 Vercel 實際部署後之 500 MB Function Bundle 量測。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.w6c2b2a_canary_build_manifest import (  # noqa: E402
    build_canary_manifest,
    check_pyproject_default_dependencies_lite,
    collect_wheel_inventory_and_lock_audit,
)
from scripts.w6c2b2a_real_w3_local_parity import (  # noqa: E402
    assert_no_sensitive_paths_or_secrets,
    probe_local_linux_runtime,
    run_local_parity_workflow,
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
            source_bundle_dir=Path("models/w3_taichung6"),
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

    def test_probe_handles_utf16_wsl_no_distro_without_crash(self) -> None:
        def _fake_which(name: str) -> str | None:
            return "C:\\Windows\\System32\\wsl.exe" if name == "wsl" else None

        def _fake_run(cmd: list[str], **_kwargs: Any) -> Any:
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

    def test_missing_or_invalid_external_sha_pin_is_blocked(self) -> None:
        fake_probe = {"linux_runtime_available": True, "available_backends": ["native_linux_py312"], "os_modified": False}
        code1, rep1 = run_local_parity_workflow(
            source_bundle_dir=Path("models/w3_taichung6"),
            expected_source_manifest_sha256="not-a-64-hex-sha",
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            probe_fn=lambda: fake_probe,
        )
        self.assertEqual(code1, 2)
        self.assertEqual(rep1["gate_reason"], "expected_source_manifest_sha256_required")

        code2, rep2 = run_local_parity_workflow(
            source_bundle_dir=Path("models/w3_taichung6"),
            expected_source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="",
            probe_fn=lambda: fake_probe,
        )
        self.assertEqual(code2, 2)
        self.assertEqual(rep2["gate_reason"], "expected_model_version_required")

    def test_sanitize_parity_report_enforces_sha_version_stations_cuda_drift_and_no_path_leak(self) -> None:
        fake_probe = {"linux_runtime_available": True, "available_backends": ["docker"], "os_modified": False}

        # 1) 合法 6 站 × 3 時距（18/18）、零 CUDA -> passed
        ok = sanitize_parity_report(
            _fake_verify_ok_6_stations(is_synthetic=False),
            linux_probe=fake_probe,
            source_manifest_sha256="c" * 64,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=0.0,
        )
        self.assertEqual(ok["status"], "passed")
        self.assertEqual(ok["real_w3_linux_py312_abi_parity"], "passed")
        self.assertEqual(ok["verified_pairs_count"], 18)

        # 2) 合成封包絕不可標記 real_w3_linux_py312_abi_parity == passed
        synth = sanitize_parity_report(
            _fake_verify_ok_6_stations(is_synthetic=True),
            linux_probe=fake_probe,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=0.0,
        )
        self.assertEqual(synth["real_w3_linux_py312_abi_parity"], "not_applicable_synthetic_fixture")
        self.assertFalse(synth["linux_py312_verified"])

        # 3) 模型版本不符 -> failed
        bad_ver = sanitize_parity_report(
            _fake_verify_ok_6_stations(is_synthetic=False),
            linux_probe=fake_probe,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v9-wrong",
            nvidia_cuda_mib=0.0,
        )
        self.assertEqual(bad_ver["status"], "failed")
        self.assertEqual(bad_ver["real_w3_linux_py312_abi_parity"], "failed")

        # 4) Selected SHA 不符 -> failed
        bad_sha = sanitize_parity_report(
            _fake_verify_ok_6_stations(is_synthetic=False),
            linux_probe=fake_probe,
            expected_selected_manifest_sha256="f" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=0.0,
        )
        self.assertEqual(bad_sha["status"], "failed")

        # 5) 缺站（少站 88 -> 只有 15 組）-> failed
        incomplete_raw = _fake_verify_ok_6_stations(is_synthetic=False)
        incomplete_raw["comparisons"] = [c for c in incomplete_raw["comparisons"] if c["station_id"] != "88"]
        incomplete = sanitize_parity_report(
            incomplete_raw,
            linux_probe=fake_probe,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=0.0,
        )
        self.assertEqual(incomplete["status"], "failed")
        self.assertTrue(any("incomplete_taichung6_coverage" in d for d in incomplete["diagnostics"]))

        # 6) Linux 偵測到 NVIDIA CUDA（錯 CPU 套件）-> failed
        bad_cuda = sanitize_parity_report(
            _fake_verify_ok_6_stations(is_synthetic=False),
            linux_probe=fake_probe,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=310.5,
        )
        self.assertEqual(bad_cuda["status"], "failed")
        self.assertTrue(any("linux_cuda_wheel_detected" in d for d in bad_cuda["diagnostics"]))

        # 7) 數值差異超容差（底層 status=failed）-> failed
        drift_raw = _fake_verify_ok_6_stations(is_synthetic=False)
        drift_raw["status"] = "failed"
        drift_raw["linux_py312_verified"] = False
        drift_raw["comparisons"][0]["abs_diff_ug_m3"] = 0.05
        drift_raw["comparisons"][0]["within_tolerance"] = False
        drift = sanitize_parity_report(
            drift_raw,
            linux_probe=fake_probe,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=0.0,
        )
        self.assertEqual(drift["status"], "failed")

        # 8) 敏感絕對路徑自動過濾／防洩漏偵測
        leaky_raw = _fake_verify_ok_6_stations(is_synthetic=False)
        leaky_raw["diagnostics"] = ["error at C:\\Users\\secret_owner\\Desktop\\AirGuard-AI\\models\\x.joblib"]
        cleaned = sanitize_parity_report(
            leaky_raw,
            linux_probe=fake_probe,
            expected_selected_manifest_sha256="a" * 64,
            expected_model_version="w3-v1-f25afb32-ffca6a0b",
            nvidia_cuda_mib=0.0,
        )
        self.assertNotIn("secret_owner", json.dumps(cleaned, ensure_ascii=False))
        self.assertIn("redacted_path_diagnostic", cleaned["diagnostics"])

        # 直接掃描絕對路徑與密碼 URL 必須被抓到
        self.assertIn("windows_user_path", assert_no_sensitive_paths_or_secrets("C:\\Users\\alice\\project"))
        self.assertIn("posix_home_path", assert_no_sensitive_paths_or_secrets("/home/alice/project"))
        self.assertIn("db_password_url", assert_no_sensitive_paths_or_secrets("postgresql://u:pw@host/db"))


class TestW6c2b2aCanaryManifestAndTemplates(unittest.TestCase):
    def test_pyproject_lite_default_preserved_and_polluted_rejected(self) -> None:
        real_check = check_pyproject_default_dependencies_lite()
        self.assertTrue(real_check["lite_default_preserved"], msg=real_check)
        self.assertEqual(real_check["forbidden_heavy_deps_found"], [])

        with tempfile.TemporaryDirectory() as tmp:
            bad_toml = Path(tmp) / "pyproject.toml"
            bad_toml.write_text(
                '[project]\nname = "x"\ndependencies = ["fastapi>=0.115.0", "xgboost-cpu>=3.1.0", "psycopg>=3.2.0"]\n',
                encoding="utf-8",
            )
            bad_check = check_pyproject_default_dependencies_lite(bad_toml)
            self.assertFalse(bad_check["lite_default_preserved"])
            self.assertIn("xgboost-cpu", bad_check["forbidden_heavy_deps_found"])
            self.assertIn("psycopg", bad_check["forbidden_heavy_deps_found"])

    def test_canary_build_manifest_dry_run_honesty_and_lock_audit(self) -> None:
        lock_audit = collect_wheel_inventory_and_lock_audit()
        self.assertEqual(len(lock_audit["requirements_lock_sha256"]), 64)
        self.assertGreater(lock_audit["locked_packages_checked"], 5)

        manifest = build_canary_manifest(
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
        # 嚴格確認未實測前 Vercel deployed Canary 維持 not_run 且所有實測欄位為 null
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
        self.assertIn('AIRGUARD_POSTGRES_AUTO_MIGRATE: "false"', tmpl_text)
        # 模板內 schedule 必須保持註解停用
        for line in tmpl_text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("#"):
                self.assertNotRegex(stripped, r"^schedule\s*:")


if __name__ == "__main__":
    unittest.main()
