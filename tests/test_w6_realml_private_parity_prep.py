"""W6-RealML-G1-Prep（Issue #46）｜私有 W3 模型 Linux 驗證工作流範本、載入前雜湊守門與脫敏輸出離線測試。

嚴格誠實聲明：
- 本測試檔案**僅使用公開合成假資產與記憶體 Stub**，絕不讀取、存取或上傳任何真實 `.joblib` 模型檔、
  本機 Windows 基線、API Key 或真實觀測資料。
- 本測試全數通過僅代表範本與守門程式符合安全契約，**絕不**代表真實 W3 18 檔已完成 Linux Python 3.12 ABI Parity。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Mapping
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from airguard.features import FEATURE_NAMES, FEATURE_SCHEMA_VERSION  # noqa: E402
from scripts.w6_realml_private_parity_gate import (  # noqa: E402
    EXPECTED_MODEL_VERSION,
    EXPECTED_SELECTED_MANIFEST_SHA256,
    EXPECTED_SOURCE_MANIFEST_SHA256,
    EXPECTED_SPLIT_MANIFEST_SHA256,
    PUBLIC_REPO_SLUG,
    _SafeGitHubAssetRedirectHandler,
    audit_private_workflow_template,
    fetch_and_verify_private_release_assets,
    minimize_windows_baseline,
    safe_extract_selected_bundle_tarball,
    verify_extracted_bundle_before_load,
    verify_sanitized_parity_output,
)
from scripts.w6c2b2a_real_w3_local_parity import (  # noqa: E402
    assert_no_sensitive_paths_or_secrets,
    run_verify_linux_mode,
    validate_windows_baseline_provenance,
)

TEMPLATE_PATH = REPO_ROOT / "docs" / "templates" / "real-w3-private-verify.workflow.yml.example"
RUNBOOK_PATH = REPO_ROOT / "docs" / "real-w3-private-validation-runbook.md"


def _build_stub_18_bundle_and_baseline(
    *,
    stations: tuple[str, ...] = ("28", "29", "30", "31", "32", "88"),
    horizons: tuple[int, ...] = (1, 3, 6),
    source_sha: str = "a" * 64,
    split_sha: str = "b" * 64,
    model_version: str = "w3-v1-stub18-unit",
    data_origin: str = "stub_private_release_contract_test",
    baseline_system: str = "Windows",
    test_excluded: bool = True,
    tamper_disk_joblib: bool = False,
    extra_joblib_on_disk: bool = False,
) -> dict[str, Any]:
    """在記憶體中建立純文字假位元組之 18 檔結構（絕不觸碰真實模型或執行 joblib.load）。"""
    stations_meta: dict[str, Any] = {}
    file_bytes_map: dict[str, bytes] = {}
    file_sha_map: dict[str, str] = {}
    predictions: list[dict[str, Any]] = []

    for sid in stations:
        h_map: dict[str, Any] = {}
        for h in horizons:
            fname = f"station_{sid}_{h}h_xgboost.joblib"
            payload = f"STUB_NOT_REAL_MODEL_{sid}_{h}h".encode("utf-8")
            fsha = hashlib.sha256(payload).hexdigest()
            file_bytes_map[fname] = payload
            file_sha_map[fname] = fsha
            h_map[f"{h}h"] = {
                "horizon_h": h,
                "selected_best_ml_model": "xgboost",
                "models": {
                    "xgboost": {
                        "file": fname,
                        "sha256": fsha,
                        "test_excluded": test_excluded,
                    }
                },
            }
            predictions.append(
                {
                    "station_id": sid,
                    "horizon_h": h,
                    "model_name": "xgboost",
                    "pm25_ug_m3": 22.5,
                }
            )
        stations_meta[sid] = {
            "station_id": sid,
            "horizons": h_map,
        }

    manifest = {
        "artifact_schema_version": "w3.model_bundle.v1",
        "bundle_scope": "selected_best_only",
        "model_version": model_version,
        "data_origin": data_origin,
        "parent_bundle_manifest_sha256": source_sha,
        "split_manifest_sha256": split_sha,
        "feature_schema": {
            "schema_version": FEATURE_SCHEMA_VERSION,
            "feature_names": list(FEATURE_NAMES),
        },
        "stations": stations_meta,
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    selected_sha = hashlib.sha256(manifest_bytes).hexdigest()

    baseline = {
        "schema_version": "w6c2.model_parity.v1",
        "mode": "export_and_baseline",
        "is_synthetic_bundle": False,
        "model_version": model_version,
        "parent_bundle_manifest_sha256": source_sha,
        "selected_manifest_sha256": selected_sha,
        "split_manifest_sha256": split_sha,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_count": len(FEATURE_NAMES),
        "origin_at_utc": "2026-12-01T06:00:00+00:00",
        "input_fixture_sha256": "e" * 64,
        "selected_file_sha256s": dict(file_sha_map),
        "runtime": {
            "system": baseline_system,
            "machine": "AMD64",
            "python": "3.14.3",
            "python_minor": "3.14",
            "platform": "Windows-11-PrivateHostName-SHOULD-BE-STRIPPED",
            "xgboost_distribution": "xgboost==3.2.0",
            "packages": {"xgboost": "3.2.0", "scikit-learn": "1.7.2"},
        },
        "predictions": predictions,
    }

    # 打包為記憶體 tar.gz
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name="bundle_manifest.json")
        info.size = len(manifest_bytes)
        tf.addfile(info, io.BytesIO(manifest_bytes))
        for idx, (fname, data) in enumerate(sorted(file_bytes_map.items())):
            content = (data + b"_TAMPERED") if (tamper_disk_joblib and idx == 0) else data
            ti = tarfile.TarInfo(name=fname)
            ti.size = len(content)
            tf.addfile(ti, io.BytesIO(content))
        if extra_joblib_on_disk:
            ex = b"UNMANIFESTED_EXTRA_PICKLE"
            ti = tarfile.TarInfo(name="station_99_1h_evil.joblib")
            ti.size = len(ex)
            tf.addfile(ti, io.BytesIO(ex))

    return {
        "source_sha": source_sha,
        "selected_sha": selected_sha,
        "split_sha": split_sha,
        "model_version": model_version,
        "tar_bytes": tar_buf.getvalue(),
        "baseline": baseline,
        "baseline_bytes": json.dumps(baseline, ensure_ascii=False).encode("utf-8"),
    }


class TestW6RealMLPrivateParityPrep(unittest.TestCase):
    def test_private_workflow_template_passes_strict_security_audit_and_not_in_public_workflows(self) -> None:
        """Task A/C：範本必須僅存在於 docs/templates/、絕不可放入公開 .github/workflows/，且通過全項安全稽核。"""
        self.assertTrue(TEMPLATE_PATH.is_file())
        yaml_text = TEMPLATE_PATH.read_text(encoding="utf-8")
        res = audit_private_workflow_template(yaml_text)
        self.assertTrue(res["passed"], msg=f"Template audit violations: {res['violations']}")
        self.assertEqual(res["status"], "passed")

        # 確認公開 .github/workflows/ 絕不含私有模型驗證工作流，且不含真實 Owner manifest SHA
        pub_workflows = REPO_ROOT / ".github" / "workflows"
        for wf_file in pub_workflows.glob("*.yml"):
            self.assertNotIn("private-verify", wf_file.name.lower())
            content = wf_file.read_text(encoding="utf-8")
            self.assertNotIn(EXPECTED_SELECTED_MANIFEST_SHA256, content)
            self.assertNotIn(EXPECTED_SOURCE_MANIFEST_SHA256, content)

        # 確認範本內含核准鎖定常數
        for required_val in (
            EXPECTED_SOURCE_MANIFEST_SHA256,
            EXPECTED_SELECTED_MANIFEST_SHA256,
            EXPECTED_SPLIT_MANIFEST_SHA256,
            EXPECTED_MODEL_VERSION,
        ):
            self.assertIn(required_val, yaml_text)

    def test_workflow_audit_rejects_all_forbidden_triggers_permissions_urls_and_refs(self) -> None:
        """Task B 負向測試：拒絕非 workflow_dispatch、contents: write、公開 Release URL、任意分支 checkout、upload-artifact、set -x。"""
        base_yaml = TEMPLATE_PATH.read_text(encoding="utf-8")

        # 1) 非 workflow_dispatch 觸發（push / pull_request / pull_request_target / schedule / workflow_run）
        for trig in ("push:", "pull_request:", "pull_request_target:", "schedule:", "workflow_run:"):
            bad = base_yaml.replace("on:\n  workflow_dispatch:", f"on:\n  {trig}\n  workflow_dispatch:")
            res = audit_private_workflow_template(bad)
            self.assertFalse(res["passed"], msg=f"Should reject trigger {trig}")
            self.assertTrue(any(v.startswith("forbidden_workflow_triggers:") for v in res["violations"]))

        # 2) permissions: contents: write 或 write-all
        bad_write = base_yaml.replace("  contents: read", "  contents: write")
        res_write = audit_private_workflow_template(bad_write)
        self.assertFalse(res_write["passed"])
        self.assertIn("permissions_not_strictly_contents_read", res_write["violations"])
        self.assertIn("write_permission_detected", res_write["violations"])

        bad_write_all = base_yaml.replace("permissions:\n  contents: read", "permissions: write-all")
        res_wa = audit_private_workflow_template(bad_write_all)
        self.assertFalse(res_wa["passed"])
        self.assertIn("write_all_permission_detected", res_wa["violations"])

        # 3) 公開 Release URL
        bad_pub_url = base_yaml + f"\n# step\n          curl https://github.com/{PUBLIC_REPO_SLUG}/releases/download/v1/m.tar.gz\n"
        res_url = audit_private_workflow_template(bad_pub_url)
        self.assertFalse(res_url["passed"])
        self.assertIn("forbidden_public_release_url", res_url["violations"])

        # 4) 任意分支 checkout ref（例如 ref: main）或未鎖定 action branch（@main）
        bad_ref = base_yaml.replace("ref: ${{ inputs.public_repo_commit_sha }}", "ref: main")
        res_ref = audit_private_workflow_template(bad_ref)
        self.assertFalse(res_ref["passed"])
        self.assertIn("checkout_ref_not_pinned_40hex_commit_sha", res_ref["violations"])

        bad_action = base_yaml.replace("actions/checkout@v6", "actions/checkout@main")
        res_act = audit_private_workflow_template(bad_action)
        self.assertFalse(res_act["passed"])
        self.assertTrue(any(v.startswith("mutable_branch_action_ref:") for v in res_act["violations"]))

        # 5) 禁止 private artifact upload、actions/cache、set -x、--allow-synthetic
        bad_upload = base_yaml + "\n      - uses: actions/upload-artifact@v4\n"
        self.assertIn("forbidden_upload_artifact_in_private_workflow", audit_private_workflow_template(bad_upload)["violations"])

        bad_cache = base_yaml + "\n      - uses: actions/cache@v4\n"
        self.assertIn("forbidden_actions_cache_in_private_workflow", audit_private_workflow_template(bad_cache)["violations"])

        bad_setx = base_yaml.replace("set -euo pipefail", "set -euxo pipefail", 1)
        self.assertIn("forbidden_shell_xtrace_set_x", audit_private_workflow_template(bad_setx)["violations"])

        bad_synth = base_yaml.replace("--require-linux-py312", "--require-linux-py312 --allow-synthetic-fixture")
        self.assertIn("forbidden_allow_synthetic_flag_in_real_workflow", audit_private_workflow_template(bad_synth)["violations"])

    def test_fetch_and_verify_private_release_assets_happy_path_and_negative_gates(self) -> None:
        """Task A/B：驗證 Private Release API 認證下載與載入前 18 檔 SHA256 守門，以及所有負向拒絕情境。"""
        stub = _build_stub_18_bundle_and_baseline()

        def _make_stub_fetcher(
            *,
            is_private: bool = True,
            tar_bytes: bytes | None = stub["tar_bytes"],
            baseline_bytes: bytes | None = stub["baseline_bytes"],
            include_baseline_asset: bool = True,
        ):
            def _fetch(url: str, *, headers: Mapping[str, str], timeout_sec: float = 30.0) -> tuple[int, bytes]:
                _ = timeout_sec
                assert headers.get("Authorization") == "Bearer test_stub_private_token"
                if url == "https://api.github.com/repos/owner/airguard-w3-private-verify":
                    return 200, json.dumps({"private": is_private, "full_name": "owner/airguard-w3-private-verify"}).encode("utf-8")
                if url == "https://api.github.com/repos/owner/airguard-w3-private-verify/releases/tags/w3-g1-test":
                    assets = [{"id": 101, "name": "w3_taichung6_selected18.tar.gz"}]
                    if include_baseline_asset:
                        assets.append({"id": 102, "name": "windows_baseline_minimal.json"})
                    return 200, json.dumps({"tag_name": "w3-g1-test", "assets": assets}).encode("utf-8")
                if url == "https://api.github.com/repos/owner/airguard-w3-private-verify/releases/assets/101":
                    assert headers.get("Accept") == "application/octet-stream"
                    return (200, tar_bytes or b"")
                if url == "https://api.github.com/repos/owner/airguard-w3-private-verify/releases/assets/102":
                    assert headers.get("Accept") == "application/octet-stream"
                    return (200, baseline_bytes or b"")
                return 404, b""

            return _fetch

        with patch.dict(os.environ, {"TEST_GH_TOKEN": "test_stub_private_token"}, clear=False):
            # 1) Happy path（全部 18 檔＋雙重 SHA＋Windows 基線＋0.00 MiB CUDA）
            with tempfile.TemporaryDirectory() as tmp:
                code, rep = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=stub["source_sha"],
                    expected_selected_manifest_sha256=stub["selected_sha"],
                    expected_model_version=stub["model_version"],
                    expected_split_manifest_sha256=stub["split_sha"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(code, 0, msg=rep)
                self.assertTrue(rep["ready_for_joblib_load"])
                self.assertEqual(rep["verified_model_file_count"], 18)
                self.assertEqual(rep["verified_station_ids"], ["28", "29", "30", "31", "32", "88"])
                self.assertEqual(rep["nvidia_cuda_mib"], 0.0)
                self.assertNotIn("test_stub_private_token", json.dumps(rep))

            # 2) 拒絕公開倉庫 sam052003/AirGuard-AI 與原始公開 URL
            with tempfile.TemporaryDirectory() as tmp:
                c_pub, r_pub = fetch_and_verify_private_release_assets(
                    private_repo=PUBLIC_REPO_SLUG,
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=stub["source_sha"],
                    expected_selected_manifest_sha256=stub["selected_sha"],
                    expected_model_version=stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_pub, 1)
                self.assertIn("public_repo_disallowed_for_private_assets", r_pub["diagnostics"])

                c_url, r_url = fetch_and_verify_private_release_assets(
                    private_repo="https://github.com/owner/airguard-w3-private-verify/releases/download/v1",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=stub["source_sha"],
                    expected_selected_manifest_sha256=stub["selected_sha"],
                    expected_model_version=stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_url, 1)
                self.assertIn("public_or_raw_url_disallowed", r_url["diagnostics"])

            # 3) 拒絕 GitHub API 回報 private: false 之倉庫
            with tempfile.TemporaryDirectory() as tmp:
                c_notpriv, r_notpriv = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=stub["source_sha"],
                    expected_selected_manifest_sha256=stub["selected_sha"],
                    expected_model_version=stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(is_private=False),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_notpriv, 1)
                self.assertIn("repository_not_private_rejected", r_notpriv["diagnostics"])

            # 4) 缺少 Windows 基線資產 -> blocked (exit 2)
            with tempfile.TemporaryDirectory() as tmp:
                c_nobase, r_nobase = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=stub["source_sha"],
                    expected_selected_manifest_sha256=stub["selected_sha"],
                    expected_model_version=stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(include_baseline_asset=False),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_nobase, 2)
                self.assertEqual(r_nobase["status"], "blocked")
                self.assertIn("required_release_asset_missing", r_nobase["diagnostics"])

            # 5) 錯 Selected SHA / 錯 Source SHA
            with tempfile.TemporaryDirectory() as tmp:
                c_sha, r_sha = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256="f" * 64,
                    expected_selected_manifest_sha256="9" * 64,
                    expected_model_version=stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_sha, 1)
                self.assertFalse(r_sha["ready_for_joblib_load"])
                self.assertIn("selected_manifest_sha256_mismatch", r_sha["diagnostics"])
                self.assertIn("parent_bundle_manifest_sha256_mismatch", r_sha["diagnostics"])

            # 6) 單一 .joblib 遭竄改（在載入前即被 SHA256 攔截）
            tampered_stub = _build_stub_18_bundle_and_baseline(tamper_disk_joblib=True)
            with tempfile.TemporaryDirectory() as tmp:
                c_tmp, r_tmp = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=tampered_stub["source_sha"],
                    expected_selected_manifest_sha256=tampered_stub["selected_sha"],
                    expected_model_version=tampered_stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(
                        tar_bytes=tampered_stub["tar_bytes"],
                        baseline_bytes=tampered_stub["baseline_bytes"],
                    ),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_tmp, 1)
                self.assertIn("model_file_sha256_mismatch_before_load", r_tmp["diagnostics"])

            # 7) 非 Windows provenance（Linux 自我比對偽造基線）
            linux_stub = _build_stub_18_bundle_and_baseline(baseline_system="Linux")
            with tempfile.TemporaryDirectory() as tmp:
                c_lin, r_lin = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=linux_stub["source_sha"],
                    expected_selected_manifest_sha256=linux_stub["selected_sha"],
                    expected_model_version=linux_stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(
                        tar_bytes=linux_stub["tar_bytes"],
                        baseline_bytes=linux_stub["baseline_bytes"],
                    ),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_lin, 1)
                self.assertIn("baseline_not_windows_origin:actual_system=Linux", r_lin["diagnostics"])

            # 8) 少於 18 站/時距（僅 5 站）
            short_stub = _build_stub_18_bundle_and_baseline(stations=("28", "29", "30", "31", "32"))
            with tempfile.TemporaryDirectory() as tmp:
                c_sh, r_sh = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=short_stub["source_sha"],
                    expected_selected_manifest_sha256=short_stub["selected_sha"],
                    expected_model_version=short_stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(
                        tar_bytes=short_stub["tar_bytes"],
                        baseline_bytes=short_stub["baseline_bytes"],
                    ),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_sh, 1)
                self.assertIn("incomplete_taichung6_coverage", r_sh["diagnostics"])

            # 9) CUDA / non-CPU 環境（偵測到 nvidia-* 輪子必拒收）
            with tempfile.TemporaryDirectory() as tmp:
                c_gpu, r_gpu = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=stub["source_sha"],
                    expected_selected_manifest_sha256=stub["selected_sha"],
                    expected_model_version=stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(),
                    nvidia_mib_fn=lambda: 280.4,
                )
                self.assertEqual(c_gpu, 1)
                self.assertIn("linux_cuda_wheel_detected:280.40_mib", r_gpu["diagnostics"])

            # 10) test_excluded=False 或夾帶未宣告之額外 .joblib 檔
            no_excl_stub = _build_stub_18_bundle_and_baseline(test_excluded=False)
            with tempfile.TemporaryDirectory() as tmp:
                c_te, r_te = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=no_excl_stub["source_sha"],
                    expected_selected_manifest_sha256=no_excl_stub["selected_sha"],
                    expected_model_version=no_excl_stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(
                        tar_bytes=no_excl_stub["tar_bytes"],
                        baseline_bytes=no_excl_stub["baseline_bytes"],
                    ),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_te, 1)
                self.assertIn("test_excluded_flag_missing_or_false", r_te["diagnostics"])

            extra_stub = _build_stub_18_bundle_and_baseline(extra_joblib_on_disk=True)
            with tempfile.TemporaryDirectory() as tmp:
                c_ex, r_ex = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=extra_stub["source_sha"],
                    expected_selected_manifest_sha256=extra_stub["selected_sha"],
                    expected_model_version=extra_stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(
                        tar_bytes=extra_stub["tar_bytes"],
                        baseline_bytes=extra_stub["baseline_bytes"],
                    ),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_ex, 1)
                self.assertIn("unexpected_extra_or_missing_joblib_files", r_ex["diagnostics"])

        # 11) 缺少 Token 環境變數 -> blocked (exit 2)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MISSING_GH_TOKEN_VAR", None)
            with tempfile.TemporaryDirectory() as tmp:
                c_nt, r_nt = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=stub["source_sha"],
                    expected_selected_manifest_sha256=stub["selected_sha"],
                    expected_model_version=stub["model_version"],
                    token_env_name="MISSING_GH_TOKEN_VAR",
                    fetch_fn=_make_stub_fetcher(),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_nt, 2)
                self.assertEqual(r_nt["status"], "blocked")
                self.assertIn("missing_private_release_auth_token", r_nt["diagnostics"])

    def test_redirect_handler_strips_authorization_and_blocks_untrusted_hosts(self) -> None:
        """Task B：跨主機重導至 GitHub Asset 主機時必剝離 Authorization，非白名單主機必阻擋。"""
        handler = _SafeGitHubAssetRedirectHandler()
        orig_req = urllib.request.Request(
            "https://api.github.com/repos/owner/priv/releases/assets/101",
            headers={"Authorization": "Bearer secret_token_123", "Accept": "application/octet-stream"},
        )
        ok_req = handler.redirect_request(
            orig_req,
            None,
            302,
            "Found",
            {},
            "https://objects.githubusercontent.com/github-production-release-asset/foo?sig=bar",
        )
        self.assertIsNotNone(ok_req)
        assert ok_req is not None
        header_keys_lower = {k.lower() for k, _ in ok_req.header_items()}
        self.assertNotIn("authorization", header_keys_lower)

        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(
                orig_req,
                None,
                302,
                "Found",
                {},
                "https://evil.example.com/steal-token",
            )

    def test_safe_tar_extract_blocks_traversal_symlinks_and_unexpected_files(self) -> None:
        """Task B：解壓封包必封鎖路徑穿越、符號連結與非白名單副檔名（例如 .py）。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            tar_p = tmp_p / "evil.tar.gz"
            with tarfile.open(tar_p, "w:gz") as tf:
                ti1 = tarfile.TarInfo(name="../escape.joblib")
                ti1.size = 4
                tf.addfile(ti1, io.BytesIO(b"evil"))

                ti2 = tarfile.TarInfo(name="link.joblib")
                ti2.type = tarfile.SYMTYPE
                ti2.linkname = "/etc/passwd"
                tf.addfile(ti2)

                ti3 = tarfile.TarInfo(name="payload.py")
                ti3.size = 6
                tf.addfile(ti3, io.BytesIO(b"print()"))

            ok, errs, extracted = safe_extract_selected_bundle_tarball(tar_p, tmp_p / "out")
            self.assertFalse(ok)
            self.assertEqual(extracted, [])
            self.assertIn("archive_path_traversal_detected", errs)
            self.assertIn("archive_disallowed_member_type", errs)
            self.assertIn("archive_unexpected_filename", errs)

    def test_model_load_exception_masking_and_sanitized_output_verification(self) -> None:
        """Task B：模型反序列化例外安全遮蔽，且 verify_sanitized_parity_output 攔截任何原始預測向量／路徑／Token。"""
        stub = _build_stub_18_bundle_and_baseline()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            sel_dir = tmp_p / "selected"
            sel_dir.mkdir()
            (sel_dir / "bundle_manifest.json").write_text("{}", encoding="utf-8")
            base_p = tmp_p / "windows_baseline_minimal.json"
            minimized = minimize_windows_baseline(stub["baseline"])
            self.assertNotIn("platform", minimized["runtime"])
            ok_min, min_errs, _ = validate_windows_baseline_provenance(
                minimized,
                expected_selected_manifest_sha256=stub["selected_sha"],
                expected_model_version=stub["model_version"],
                expected_source_manifest_sha256=stub["source_sha"],
                allow_synthetic_fixture=False,
            )
            self.assertTrue(ok_min, msg=min_errs)
            base_p.write_text(json.dumps(minimized, ensure_ascii=False), encoding="utf-8")

            def _boom_verify(**kwargs: Any) -> dict[str, Any]:
                _ = kwargs
                raise ModuleNotFoundError("Cannot unpickle /tmp/private/s32.joblib with token ghp_1234567890abcdefghijkl")

            code, rep = run_verify_linux_mode(
                selected_bundle_dir=sel_dir,
                baseline_json=base_p,
                expected_source_manifest_sha256=stub["source_sha"],
                expected_selected_manifest_sha256=stub["selected_sha"],
                expected_model_version=stub["model_version"],
                allow_synthetic_fixture=False,
                require_linux_py312=True,
                probe_fn=lambda: {
                    "host_system": "Linux",
                    "host_python": "3.12",
                    "linux_runtime_available": True,
                    "available_backends": ["native_linux_py312"],
                    "os_modified": False,
                },
                nvidia_mib_fn=lambda: 0.0,
                verify_fn=_boom_verify,
            )
            self.assertEqual(code, 1)
            self.assertEqual(rep["status"], "failed")
            self.assertEqual(rep["reason"], "model_runtime_exception:ModuleNotFoundError")
            dumped = json.dumps(rep, ensure_ascii=False)
            self.assertNotIn("s32.joblib", dumped)
            self.assertNotIn("ghp_", dumped)
            self.assertEqual(assert_no_sensitive_paths_or_secrets(dumped), [])

            ok_san, san_errs, md = verify_sanitized_parity_output(rep)
            self.assertTrue(ok_san, msg=san_errs)
            self.assertIn("model_runtime_exception:ModuleNotFoundError", md)
            self.assertNotIn("s32.joblib", md)

            # 負向：若報告中混入原始預測向量欄位或 GitHub Token，verify_sanitized_parity_output 必攔截
            leaky_pred = dict(rep)
            leaky_pred["per_pair_summary"] = [{"station_id": "32", "baseline_pm25_ug_m3": 19.87}]
            ok_lp, errs_lp, _ = verify_sanitized_parity_output(leaky_pred)
            self.assertFalse(ok_lp)
            self.assertTrue(any(e.startswith("forbidden_raw_prediction_keys:") for e in errs_lp))

            leaky_tok = dict(rep)
            leaky_tok["model_version"] = "ghp_1234567890abcdefghijklmnop"
            ok_lt, errs_lt, _ = verify_sanitized_parity_output(leaky_tok)
            self.assertFalse(ok_lt)
            self.assertTrue(any(e.startswith("secret_token_leak:") for e in errs_lt))

    def test_runbook_and_release_gates_preserve_honest_blocked_and_not_run_states(self) -> None:
        """Task B/C：操作書與 Release Gates 文件維持誠實未通過狀態，並揭露非零風險 Runner、計費與 7 天刪除規定。"""
        self.assertTrue(RUNBOOK_PATH.is_file())
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        for token in (
            "real_w3_linux_py312_abi_parity=blocked",
            "private_model_delivery=not_run",
            "ml_live_verified=not_run",
            "w3_test_split=sealed_not_evaluated",
            "並非完全零風險",
            "Billing",
            "Hard Stop",
            "7 天內",
            "非密碼學即時抹除",
            EXPECTED_SOURCE_MANIFEST_SHA256,
            EXPECTED_SELECTED_MANIFEST_SHA256,
            EXPECTED_MODEL_VERSION,
        ):
            self.assertIn(token, runbook)

        roadmap = (REPO_ROOT / "docs" / "w6c2b2b-no-install-roadmap.md").read_text(encoding="utf-8")
        gates = (REPO_ROOT / "docs" / "w6c2b2a-release-gates.md").read_text(encoding="utf-8")
        self.assertIn("real-w3-private-validation-runbook.md", roadmap)
        self.assertIn("real-w3-private-verify.workflow.yml.example", roadmap)
        self.assertIn("real_w3_linux_py312_abi_parity=blocked", roadmap)
        self.assertIn("real-w3-private-validation-runbook.md", gates)
        self.assertIn("real-w3-private-verify.workflow.yml.example", gates)


if __name__ == "__main__":
    unittest.main()
