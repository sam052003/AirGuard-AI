"""W6-RealML-G1-Prep（Issue #46）｜私有 W3 模型 Linux 驗證工作流範本、不可變 SHA 鎖定、有界下載與脫敏輸出離線測試。

嚴格誠實聲明：
- 本測試檔案**僅使用公開合成假資產與記憶體 Stub**，絕不讀取、存取或上傳任何真實 `.joblib` 模型檔、
  本機 Windows 基線、API Key 或真實觀測資料。
- 本測試全數通過僅代表範本與守門程式符合安全契約，**絕不**代表真實 W3 18 檔已完成 Linux Python 3.12 ABI Parity。
"""
from __future__ import annotations

import hashlib
import io
import json
import math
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
    DownloadSizeLimitExceededError,
    EXPECTED_MODEL_VERSION,
    EXPECTED_SELECTED_MANIFEST_SHA256,
    EXPECTED_SOURCE_MANIFEST_SHA256,
    EXPECTED_SPLIT_MANIFEST_SHA256,
    FAIL_CLOSED_COMMIT_PLACEHOLDER,
    PUBLIC_REPO_SLUG,
    _SafeGitHubAssetRedirectHandler,
    _read_bounded_http_response,
    audit_private_workflow_template,
    fetch_and_verify_private_release_assets,
    minimize_windows_baseline,
    safe_extract_selected_bundle_tarball,
    validate_approved_public_commit_sha,
    verify_sanitized_parity_output,
)
from scripts.w6c2b2a_real_w3_local_parity import (  # noqa: E402
    assert_no_sensitive_paths_or_secrets,
    run_verify_linux_mode,
    validate_windows_baseline_provenance,
)

TEMPLATE_PATH = REPO_ROOT / "docs" / "templates" / "real-w3-private-verify.workflow.yml.example"
RUNBOOK_PATH = REPO_ROOT / "docs" / "real-w3-private-validation-runbook.md"
PRE_G1_PREP_SHA = "80173d80210c60b864b9d592d62e10190afc624b"
STUB_APPROVED_SHA = "1111111111111111111111111111111111111111"
STUB_UNAPPROVED_VALID_SHA = "2222222222222222222222222222222222222222"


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


class _FakeHTTPResponse:
    """用於測試有界 HTTP 讀取之記憶體回應 Stub。"""

    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        self._buf = io.BytesIO(body)
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)


class TestW6RealMLPrivateParityPrep(unittest.TestCase):
    def test_private_workflow_template_uses_fail_closed_placeholder_and_not_in_public_workflows(self) -> None:
        """P0 BLOCKER 1 & 2：範本位於 docs/templates/、不可直接未改動執行、不含過時預檢前預設 SHA、且絕不放入公開 .github/workflows/。"""
        self.assertTrue(TEMPLATE_PATH.is_file())
        yaml_text = TEMPLATE_PATH.read_text(encoding="utf-8")

        # 1) 範本模式（允許 Fail-Closed 佔位符）必通過
        res_tpl = audit_private_workflow_template(yaml_text, require_concrete_approved_sha=False)
        self.assertTrue(res_tpl["passed"], msg=f"Template audit violations: {res_tpl['violations']}")
        self.assertEqual(res_tpl["resolved_checkout_sha"], FAIL_CLOSED_COMMIT_PLACEHOLDER)

        # 2) 部署執行模式（require_concrete_approved_sha=True）未替換佔位符必拒絕（防止未改動直接跑）
        res_exec = audit_private_workflow_template(yaml_text, require_concrete_approved_sha=True)
        self.assertFalse(res_exec["passed"])
        self.assertIn("unconfigured_commit_placeholder_disallowed_for_execution", res_exec["violations"])

        # 3) 替換為獨立核准白名單內之 40 位合併後 SHA 時，部署模式必通過
        provisioned = yaml_text.replace(
            f'APPROVED_PUBLIC_REPO_COMMIT_SHA: "{FAIL_CLOSED_COMMIT_PLACEHOLDER}"',
            f'APPROVED_PUBLIC_REPO_COMMIT_SHA: "{STUB_APPROVED_SHA}"',
            1,
        )
        res_prov = audit_private_workflow_template(
            provisioned,
            require_concrete_approved_sha=True,
            approved_sha_allowlist=[STUB_APPROVED_SHA],
        )
        self.assertTrue(res_prov["passed"], msg=res_prov["violations"])
        self.assertEqual(res_prov["resolved_checkout_sha"], STUB_APPROVED_SHA)

        # 4) 確認公開 .github/workflows/ 絕不含私有模型驗證工作流，且不含真實 Owner manifest SHA
        pub_workflows = REPO_ROOT / ".github" / "workflows"
        for wf_file in pub_workflows.glob("*.yml"):
            self.assertNotIn("private-verify", wf_file.name.lower())
            content = wf_file.read_text(encoding="utf-8")
            self.assertNotIn(EXPECTED_SELECTED_MANIFEST_SHA256, content)
            self.assertNotIn(EXPECTED_SOURCE_MANIFEST_SHA256, content)

        # 5) 確認範本內含核准鎖定常數
        for required_val in (
            EXPECTED_SOURCE_MANIFEST_SHA256,
            EXPECTED_SELECTED_MANIFEST_SHA256,
            EXPECTED_SPLIT_MANIFEST_SHA256,
            EXPECTED_MODEL_VERSION,
        ):
            self.assertIn(required_val, yaml_text)

    def test_commit_sha_trust_boundary_rejects_unapproved_outdated_missing_scripts_and_dispatch_override(self) -> None:
        """P0 BLOCKER 1 & 2 負向測試：有效 40 位格式但未授權 SHA、過時 80173d8...、缺守門腳本、dispatch 輸入覆寫、守門順序錯置必全數拒絕。"""
        base_yaml = TEMPLATE_PATH.read_text(encoding="utf-8")

        # 1) 有效 40 位格式但未在 Owner 核准白名單內 -> 必拒絕
        unapproved_yaml = base_yaml.replace(
            f'APPROVED_PUBLIC_REPO_COMMIT_SHA: "{FAIL_CLOSED_COMMIT_PLACEHOLDER}"',
            f'APPROVED_PUBLIC_REPO_COMMIT_SHA: "{STUB_UNAPPROVED_VALID_SHA}"',
            1,
        )
        res_unapp = audit_private_workflow_template(
            unapproved_yaml,
            require_concrete_approved_sha=True,
            approved_sha_allowlist=[STUB_APPROVED_SHA],
        )
        self.assertFalse(res_unapp["passed"])
        self.assertIn("commit_sha_not_in_owner_approved_allowlist", res_unapp["violations"])

        # 2) 過時預檢前 SHA (80173d80...) 寫入 env 或 checkout ref -> 必拒絕
        outdated_yaml = base_yaml.replace(
            f'APPROVED_PUBLIC_REPO_COMMIT_SHA: "{FAIL_CLOSED_COMMIT_PLACEHOLDER}"',
            f'APPROVED_PUBLIC_REPO_COMMIT_SHA: "{PRE_G1_PREP_SHA}"',
            1,
        )
        res_old = audit_private_workflow_template(outdated_yaml, require_concrete_approved_sha=False)
        self.assertFalse(res_old["passed"])
        self.assertIn("outdated_pre_g1_prep_commit_sha_pinned", res_old["violations"])

        # 3) 嘗試恢復由 workflow_dispatch input 覆寫 public_repo_commit_sha 或 manifest SHA -> 必拒絕
        tampered_input_commit = base_yaml.replace(
            "    inputs:\n      release_tag:",
            "    inputs:\n      public_repo_commit_sha:\n        type: string\n      release_tag:",
        ).replace(
            "ref: ${{ env.APPROVED_PUBLIC_REPO_COMMIT_SHA }}",
            "ref: ${{ inputs.public_repo_commit_sha }}",
        )
        res_inp_c = audit_private_workflow_template(tampered_input_commit)
        self.assertFalse(res_inp_c["passed"])
        self.assertIn("forbidden_dispatch_input_override:public_repo_commit_sha", res_inp_c["violations"])
        self.assertIn("checkout_ref_controlled_by_dispatch_input", res_inp_c["violations"])

        tampered_input_manifest = base_yaml.replace(
            "    inputs:\n      release_tag:",
            "    inputs:\n      expected_selected_manifest_sha256:\n        type: string\n      release_tag:",
        )
        res_inp_m = audit_private_workflow_template(tampered_input_manifest)
        self.assertFalse(res_inp_m["passed"])
        self.assertIn("forbidden_dispatch_input_override:expected_selected_manifest_sha256", res_inp_m["violations"])

        # 4) 驗證 validate_approved_public_commit_sha：核對獨立白名單、過時 SHA、佔位符與檢出目錄是否真實包含守門腳本
        chk_ok = validate_approved_public_commit_sha(
            STUB_APPROVED_SHA,
            approved_sha_allowlist=[STUB_APPROVED_SHA],
            checkout_dir=REPO_ROOT,
        )
        self.assertTrue(chk_ok["passed"], msg=chk_ok)

        chk_unapproved = validate_approved_public_commit_sha(
            STUB_UNAPPROVED_VALID_SHA,
            approved_sha_allowlist=[STUB_APPROVED_SHA],
            checkout_dir=REPO_ROOT,
        )
        self.assertFalse(chk_unapproved["passed"])
        self.assertIn("commit_sha_not_in_owner_approved_allowlist", chk_unapproved["violations"])

        chk_old = validate_approved_public_commit_sha(
            PRE_G1_PREP_SHA,
            approved_sha_allowlist=[STUB_APPROVED_SHA],
            checkout_dir=REPO_ROOT,
        )
        self.assertFalse(chk_old["passed"])
        self.assertIn("commit_sha_is_pre_g1_prep_outdated_sha", chk_old["violations"])

        chk_old_in_allow = validate_approved_public_commit_sha(
            PRE_G1_PREP_SHA,
            approved_sha_allowlist=[PRE_G1_PREP_SHA],
            checkout_dir=REPO_ROOT,
        )
        self.assertFalse(chk_old_in_allow["passed"])
        self.assertIn("approved_commit_allowlist_contains_pre_g1_prep_sha", chk_old_in_allow["violations"])

        chk_placeholder = validate_approved_public_commit_sha(
            FAIL_CLOSED_COMMIT_PLACEHOLDER,
            approved_sha_allowlist=[STUB_APPROVED_SHA],
            checkout_dir=REPO_ROOT,
        )
        self.assertFalse(chk_placeholder["passed"])
        self.assertIn("commit_sha_is_unconfigured_placeholder", chk_placeholder["violations"])

        # 5) 模擬檢出過時目錄（缺少 scripts/w6_realml_private_parity_gate.py）-> 必拒絕
        with tempfile.TemporaryDirectory() as tmp:
            empty_checkout = Path(tmp)
            (empty_checkout / "requirements.lock.txt").write_text("httpx==0.28.1\n", encoding="utf-8")
            chk_missing = validate_approved_public_commit_sha(
                STUB_APPROVED_SHA,
                approved_sha_allowlist=[STUB_APPROVED_SHA],
                checkout_dir=empty_checkout,
            )
            self.assertFalse(chk_missing["passed"])
            self.assertIn("checked_out_commit_missing_required_gate_scripts", chk_missing["violations"])
            self.assertIn("scripts/w6_realml_private_parity_gate.py", chk_missing["missing_required_files"])

        # 6) 若將 git rev-parse HEAD 檢查挪到 pip install 之後 -> 必拒絕
        bad_order = base_yaml.replace(
            'ACTUAL_HEAD="$(git rev-parse HEAD)"',
            'ACTUAL_HEAD="skipped"',
        ) + '\n      - name: late\n        run: git rev-parse HEAD\n'
        res_order = audit_private_workflow_template(bad_order)
        self.assertFalse(res_order["passed"])
        self.assertIn("post_checkout_head_guard_must_precede_pip_install", res_order["violations"])

    def test_workflow_audit_rejects_all_forbidden_triggers_permissions_urls_and_refs(self) -> None:
        """Task B 負向測試：拒絕非 workflow_dispatch、contents: write、公開 Release URL、任意分支 checkout、upload-artifact、set -x。"""
        base_yaml = TEMPLATE_PATH.read_text(encoding="utf-8")

        for trig in ("push:", "pull_request:", "pull_request_target:", "schedule:", "workflow_run:"):
            bad = base_yaml.replace("on:\n  workflow_dispatch:", f"on:\n  {trig}\n  workflow_dispatch:")
            res = audit_private_workflow_template(bad)
            self.assertFalse(res["passed"], msg=f"Should reject trigger {trig}")
            self.assertTrue(any(v.startswith("forbidden_workflow_triggers:") for v in res["violations"]))

        bad_write = base_yaml.replace("  contents: read", "  contents: write")
        res_write = audit_private_workflow_template(bad_write)
        self.assertFalse(res_write["passed"])
        self.assertIn("permissions_not_strictly_contents_read", res_write["violations"])
        self.assertIn("write_permission_detected", res_write["violations"])

        bad_write_all = base_yaml.replace("permissions:\n  contents: read", "permissions: write-all")
        res_wa = audit_private_workflow_template(bad_write_all)
        self.assertFalse(res_wa["passed"])
        self.assertIn("write_all_permission_detected", res_wa["violations"])

        bad_pub_url = base_yaml + f"\n# step\n          curl https://github.com/{PUBLIC_REPO_SLUG}/releases/download/v1/m.tar.gz\n"
        res_url = audit_private_workflow_template(bad_pub_url)
        self.assertFalse(res_url["passed"])
        self.assertIn("forbidden_public_release_url", res_url["violations"])

        bad_ref = base_yaml.replace("ref: ${{ env.APPROVED_PUBLIC_REPO_COMMIT_SHA }}", "ref: main")
        res_ref = audit_private_workflow_template(bad_ref)
        self.assertFalse(res_ref["passed"])
        self.assertIn("checkout_ref_not_immutable_owner_approved_sha", res_ref["violations"])

        bad_action = base_yaml.replace("actions/checkout@v6", "actions/checkout@main")
        res_act = audit_private_workflow_template(bad_action)
        self.assertFalse(res_act["passed"])
        self.assertTrue(any(v.startswith("mutable_branch_action_ref:") for v in res_act["violations"]))

        bad_upload = base_yaml + "\n      - uses: actions/upload-artifact@v4\n"
        self.assertIn("forbidden_upload_artifact_in_private_workflow", audit_private_workflow_template(bad_upload)["violations"])

        bad_cache = base_yaml + "\n      - uses: actions/cache@v4\n"
        self.assertIn("forbidden_actions_cache_in_private_workflow", audit_private_workflow_template(bad_cache)["violations"])

        bad_setx = base_yaml.replace("set -euo pipefail", "set -euxo pipefail", 1)
        self.assertIn("forbidden_shell_xtrace_set_x", audit_private_workflow_template(bad_setx)["violations"])

        bad_synth = base_yaml.replace("--require-linux-py312", "--require-linux-py312 --allow-synthetic-fixture")
        self.assertIn("forbidden_allow_synthetic_flag_in_real_workflow", audit_private_workflow_template(bad_synth)["violations"])

    def test_fetch_and_verify_private_release_assets_happy_path_and_negative_gates(self) -> None:
        """Task A/B：驗證 Private Release API 有界認證下載與載入前 18 檔 SHA256 守門，以及所有負向拒絕情境。"""
        stub = _build_stub_18_bundle_and_baseline()

        def _make_stub_fetcher(
            *,
            is_private: bool = True,
            tar_bytes: bytes | None = stub["tar_bytes"],
            baseline_bytes: bytes | None = stub["baseline_bytes"],
            include_baseline_asset: bool = True,
            declared_bundle_size: int | None = None,
            raise_on_asset: BaseException | None = None,
        ):
            def _fetch(
                url: str,
                *,
                headers: Mapping[str, str],
                timeout_sec: float = 30.0,
                max_bytes: int = 50 * 1024 * 1024,
            ) -> tuple[int, bytes]:
                _ = (timeout_sec, max_bytes)
                assert headers.get("Authorization") == "Bearer test_stub_private_token"
                if url == "https://api.github.com/repos/owner/airguard-w3-private-verify":
                    return 200, json.dumps({"private": is_private, "full_name": "owner/airguard-w3-private-verify"}).encode("utf-8")
                if url == "https://api.github.com/repos/owner/airguard-w3-private-verify/releases/tags/w3-g1-test":
                    bundle_item: dict[str, Any] = {"id": 101, "name": "w3_taichung6_selected18.tar.gz"}
                    if declared_bundle_size is not None:
                        bundle_item["size"] = declared_bundle_size
                    assets = [bundle_item]
                    if include_baseline_asset:
                        assets.append({"id": 102, "name": "windows_baseline_minimal.json", "size": len(baseline_bytes or b"")})
                    return 200, json.dumps({"tag_name": "w3-g1-test", "assets": assets}).encode("utf-8")
                if url == "https://api.github.com/repos/owner/airguard-w3-private-verify/releases/assets/101":
                    if raise_on_asset is not None:
                        raise raise_on_asset
                    assert headers.get("Accept") == "application/octet-stream"
                    return (200, tar_bytes or b"")
                if url == "https://api.github.com/repos/owner/airguard-w3-private-verify/releases/assets/102":
                    assert headers.get("Accept") == "application/octet-stream"
                    return (200, baseline_bytes or b"")
                return 404, b""

            return _fetch

        with patch.dict(os.environ, {"TEST_GH_TOKEN": "test_stub_private_token"}, clear=False):
            # 1) Happy path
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

            # 2) 拒絕公開倉庫與原始 URL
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

            # 3) 拒絕 private: false 之倉庫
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

            # 4) 缺少基線 -> blocked (exit 2)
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

            # 5) 錯 SHA / 單檔竄改 / 非 Windows / 缺站 / CUDA / test_excluded=False / 多餘 .joblib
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
                self.assertIn("selected_manifest_sha256_mismatch", r_sha["diagnostics"])
                self.assertIn("parent_bundle_manifest_sha256_mismatch", r_sha["diagnostics"])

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
                    fetch_fn=_make_stub_fetcher(tar_bytes=tampered_stub["tar_bytes"], baseline_bytes=tampered_stub["baseline_bytes"]),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_tmp, 1)
                self.assertIn("model_file_sha256_mismatch_before_load", r_tmp["diagnostics"])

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
                    fetch_fn=_make_stub_fetcher(tar_bytes=linux_stub["tar_bytes"], baseline_bytes=linux_stub["baseline_bytes"]),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_lin, 1)
                self.assertIn("baseline_not_windows_origin:actual_system=Linux", r_lin["diagnostics"])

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
                    fetch_fn=_make_stub_fetcher(tar_bytes=short_stub["tar_bytes"], baseline_bytes=short_stub["baseline_bytes"]),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_sh, 1)
                self.assertIn("incomplete_taichung6_coverage", r_sh["diagnostics"])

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
                    fetch_fn=_make_stub_fetcher(tar_bytes=no_excl_stub["tar_bytes"], baseline_bytes=no_excl_stub["baseline_bytes"]),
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
                    fetch_fn=_make_stub_fetcher(tar_bytes=extra_stub["tar_bytes"], baseline_bytes=extra_stub["baseline_bytes"]),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_ex, 1)
                self.assertIn("unexpected_extra_or_missing_joblib_files", r_ex["diagnostics"])

            # 6) P2：Release 宣告大小超標、串流實際大小超標、與網路／重導例外脫敏處理
            with tempfile.TemporaryDirectory() as tmp:
                c_big, r_big = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=stub["source_sha"],
                    expected_selected_manifest_sha256=stub["selected_sha"],
                    expected_model_version=stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(declared_bundle_size=99 * 1024 * 1024),
                    nvidia_mib_fn=lambda: 0.0,
                    max_bundle_bytes=10 * 1024 * 1024,
                )
                self.assertEqual(c_big, 1)
                self.assertIn("release_asset_declared_size_exceeded", r_big["diagnostics"])

                c_cap, r_cap = fetch_and_verify_private_release_assets(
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
                    nvidia_mib_fn=lambda: 0.0,
                    max_bundle_bytes=16,
                )
                self.assertEqual(c_cap, 1)
                self.assertIn("response_body_size_limit_exceeded", r_cap["diagnostics"])

                c_net, r_net = fetch_and_verify_private_release_assets(
                    private_repo="owner/airguard-w3-private-verify",
                    release_tag="w3-g1-test",
                    bundle_asset_name="w3_taichung6_selected18.tar.gz",
                    baseline_asset_name="windows_baseline_minimal.json",
                    output_dir=Path(tmp),
                    expected_source_manifest_sha256=stub["source_sha"],
                    expected_selected_manifest_sha256=stub["selected_sha"],
                    expected_model_version=stub["model_version"],
                    token_env_name="TEST_GH_TOKEN",
                    fetch_fn=_make_stub_fetcher(
                        raise_on_asset=urllib.error.URLError("https://secret-signed.example/token=ghp_1234567890abcdef123456")
                    ),
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertEqual(c_net, 2)
                self.assertEqual(r_net["status"], "blocked")
                self.assertIn("github_api_network_or_redirect_error", r_net["diagnostics"])
                self.assertNotIn("secret-signed", json.dumps(r_net))
                self.assertNotIn("ghp_", json.dumps(r_net))

        # 7) 缺少 Token 環境變數 -> blocked (exit 2)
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

    def test_bounded_http_reader_enforces_content_length_and_streaming_cap(self) -> None:
        """P2：_read_bounded_http_response 同時於 Content-Length 標頭與無標頭串流讀取階段強制上限。"""
        ok_resp = _FakeHTTPResponse(b"hello", {"Content-Length": "5"})
        self.assertEqual(_read_bounded_http_response(ok_resp, max_bytes=10), b"hello")

        cl_too_big = _FakeHTTPResponse(b"x" * 5, {"Content-Length": "1024"})
        with self.assertRaises(DownloadSizeLimitExceededError):
            _read_bounded_http_response(cl_too_big, max_bytes=100)

        stream_too_big = _FakeHTTPResponse(b"x" * 256, {})
        with self.assertRaises(DownloadSizeLimitExceededError):
            _read_bounded_http_response(stream_too_big, max_bytes=64)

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

    def test_model_load_exception_masking_and_strict_allowlisted_markdown_sanitization(self) -> None:
        """Task B & P2：模型例外安全遮蔽，且 verify_sanitized_parity_output 嚴格攔截原始預測鍵、Token、未列管欄位與 Markdown/換行注入。"""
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

            # 負向 1：原始預測鍵
            leaky_pred = dict(rep)
            leaky_pred["per_pair_summary"] = [{"station_id": "32", "baseline_pm25_ug_m3": 19.87}]
            ok_lp, errs_lp, _ = verify_sanitized_parity_output(leaky_pred)
            self.assertFalse(ok_lp)
            self.assertTrue(any(e.startswith("forbidden_raw_prediction_keys:") for e in errs_lp))

            # 負向 2：Token 洩漏
            leaky_tok = dict(rep)
            leaky_tok["model_version"] = "ghp_1234567890abcdefghijklmnop"
            ok_lt, errs_lt, _ = verify_sanitized_parity_output(leaky_tok)
            self.assertFalse(ok_lt)
            self.assertTrue(any(e.startswith("secret_token_leak:") for e in errs_lt))

            # 負向 3：Markdown 連結注入 / 換行表格注入 / HTML 注入 / 未知頂層欄位 / NaN
            md_inject_mv = dict(rep)
            md_inject_mv["model_version"] = "w3-v1](https://evil.example/phish)"
            ok_m1, errs_m1, _ = verify_sanitized_parity_output(md_inject_mv)
            self.assertFalse(ok_m1)
            self.assertIn("invalid_model_version_characters", errs_m1)

            md_inject_diag = dict(rep)
            md_inject_diag["diagnostics"] = ["tolerance_exceeded\n| injected | <script>alert(1)</script> |"]
            ok_m2, errs_m2, _ = verify_sanitized_parity_output(md_inject_diag)
            self.assertFalse(ok_m2)
            self.assertIn("invalid_diagnostic_code_characters", errs_m2)

            extra_top = dict(rep)
            extra_top["unexpected_secret_dump"] = "leak"
            ok_m3, errs_m3, _ = verify_sanitized_parity_output(extra_top)
            self.assertFalse(ok_m3)
            self.assertIn("unexpected_top_level_fields", errs_m3)

            nan_metric = dict(rep)
            nan_metric["max_abs_diff_ug_m3"] = math.nan
            ok_m4, errs_m4, _ = verify_sanitized_parity_output(nan_metric)
            self.assertFalse(ok_m4)
            self.assertIn("invalid_numeric_field:max_abs_diff_ug_m3", errs_m4)

    def test_runbook_and_release_gates_preserve_honest_blocked_and_not_run_states(self) -> None:
        """Task B/C + PR-A：操作書與 Release Gates 同步 G1 已驗證證據（Run 51063903844／清理期限 2026-12-29），同時維持 G3/G4 誠實未通過狀態與風險揭露。"""
        self.assertTrue(RUNBOOK_PATH.is_file())
        runbook = RUNBOOK_PATH.read_text(encoding="utf-8")
        for token in (
            "real_w3_linux_py312_abi_parity=passed",
            "51063903844",
            "2026-12-22",
            "2026-12-29",
            "g1_private_release_cleanup=pending_due_2026-12-29",
            "cloud_postgres=not_configured",
            "ml_live_verified=not_run",
            "w3_test_split=sealed_not_evaluated",
            "並非完全零風險",
            "Billing",
            "Hard Stop",
            "7 天內",
            "非密碼學即時抹除",
            FAIL_CLOSED_COMMIT_PLACEHOLDER,
            "PR `#47` 正式合併至 `main`",
            EXPECTED_SOURCE_MANIFEST_SHA256,
            EXPECTED_SELECTED_MANIFEST_SHA256,
            EXPECTED_MODEL_VERSION,
        ):
            self.assertIn(token, runbook)

        roadmap = (REPO_ROOT / "docs" / "w6c2b2b-no-install-roadmap.md").read_text(encoding="utf-8")
        gates = (REPO_ROOT / "docs" / "w6c2b2a-release-gates.md").read_text(encoding="utf-8")
        self.assertIn("real-w3-private-validation-runbook.md", roadmap)
        self.assertIn("real-w3-private-verify.workflow.yml.example", roadmap)
        self.assertIn("real_w3_linux_py312_abi_parity=passed", roadmap)
        self.assertIn("51063903844", roadmap)
        self.assertIn("dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J", roadmap)
        self.assertIn("cloud_postgres=not_configured", roadmap)
        self.assertIn("ml_live_verified=not_run", roadmap)
        self.assertIn("real-w3-private-validation-runbook.md", gates)
        self.assertIn("real-w3-private-verify.workflow.yml.example", gates)


if __name__ == "__main__":
    unittest.main()
