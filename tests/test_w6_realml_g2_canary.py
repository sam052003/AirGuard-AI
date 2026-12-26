"""W6-RealML-G2（Issue #48）｜隔離 Vercel ML Canary 私有交付、載入前雜湊守門、存取保護與 Fail-Closed 離線測試。

嚴格誠實聲明：
- 本檔案全數為離線合成與契約測試，**絕不**讀取真實私有 `.joblib` 模型檔，
  亦**絕不**代表實際隔離 Vercel Canary 雲端部署或 `vercel_real_ml_function_size` 已完成實測。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any, Mapping
from unittest.mock import patch

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
CANARY_DIR = REPO_ROOT / "canary"
if str(CANARY_DIR) not in sys.path:
    sys.path.insert(0, str(CANARY_DIR))

from airguard.baselines import load_hourly_pm25_source  # noqa: E402
from airguard.canary_model_delivery import (  # noqa: E402
    CanaryDownloadLimitError,
    CanaryModelRuntime,
    PUBLIC_REPO_SLUG,
    _read_bounded_bytes,
    safe_extract_canary_tarball,
    validate_private_github_release_config,
    validate_private_vercel_blob_url,
    verify_canary_bundle_before_load,
)
from airguard.features import FEATURE_NAMES, FEATURE_SCHEMA_VERSION  # noqa: E402
from airguard.ml import evaluate_station_ml, export_selected_model_bundle, save_model_bundle  # noqa: E402
from canary.api.index import _resolve_canary_rate_limit, create_canary_app  # noqa: E402
from scripts.w6_realml_g2_canary_probe import (  # noqa: E402
    audit_canary_configuration,
    probe_remote_canary,
    stage_isolated_canary_bundle,
    verify_staged_canary_import,
)

TEST_CANARY_TOKEN = "airguard_g2_unit_test_canary_token_32chars_min"


def _build_stub_18_archive(
    *,
    stations: tuple[str, ...] = ("28", "29", "30", "31", "32", "88"),
    horizons: tuple[int, ...] = (1, 3, 6),
    parent_sha: str = "a" * 64,
    split_sha: str = "b" * 64,
    model_version: str = "w3-v1-g2stub-unit",
    data_origin: str = "stub_canary_contract_test",
    test_excluded: bool = True,
    tamper_joblib: bool = False,
) -> dict[str, Any]:
    """純記憶體假位元組 18 檔壓縮包（僅用於載入前守門與下載測試，絕不觸碰真實模型）。"""
    stations_meta: dict[str, Any] = {}
    file_bytes: dict[str, bytes] = {}
    for sid in stations:
        h_map: dict[str, Any] = {}
        for h in horizons:
            fname = f"station_{sid}_{h}h_xgboost.joblib"
            data = f"STUB_CANARY_MODEL_{sid}_{h}h".encode("utf-8")
            fsha = hashlib.sha256(data).hexdigest()
            file_bytes[fname] = data
            h_map[f"{h}h"] = {
                "horizon_h": h,
                "selected_best_ml_model": "xgboost",
                "models": {"xgboost": {"file": fname, "sha256": fsha, "test_excluded": test_excluded}},
            }
        stations_meta[sid] = {"station_id": sid, "horizons": h_map}

    manifest = {
        "artifact_schema_version": "w3.model_bundle.v1",
        "bundle_scope": "selected_best_only",
        "model_version": model_version,
        "data_origin": data_origin,
        "parent_bundle_manifest_sha256": parent_sha,
        "split_manifest_sha256": split_sha,
        "feature_schema": {"schema_version": FEATURE_SCHEMA_VERSION, "feature_names": list(FEATURE_NAMES)},
        "stations": stations_meta,
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    selected_sha = hashlib.sha256(manifest_bytes).hexdigest()

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo(name="bundle_manifest.json")
        ti.size = len(manifest_bytes)
        tf.addfile(ti, io.BytesIO(manifest_bytes))
        for idx, (fname, payload) in enumerate(sorted(file_bytes.items())):
            content = (payload + b"_CORRUPT") if (tamper_joblib and idx == 0) else payload
            mti = tarfile.TarInfo(name=fname)
            mti.size = len(content)
            tf.addfile(mti, io.BytesIO(content))

    return {
        "parent_sha": parent_sha,
        "selected_sha": selected_sha,
        "split_sha": split_sha,
        "model_version": model_version,
        "tar_bytes": tar_buf.getvalue(),
    }


def _build_real_runnable_synthetic_bundle_tar(tmp_root: Path) -> dict[str, Any]:
    """使用公開合成 fixture 現訓一個可真實載入推論之測試模型 tar.gz（僅供離線端到端驗證）。"""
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
    src_dir = tmp_root / "synth_src"
    sel_dir = tmp_root / "synth_sel"
    split_sha = "c" * 64
    save_model_bundle(
        src_dir,
        evaluation=eval_res,
        fitted_models=fitted,
        provenances=[prov],
        split_manifest_sha256=split_sha,
        qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
    )
    src_sha = hashlib.sha256((src_dir / "bundle_manifest.json").read_bytes()).hexdigest()
    exp = export_selected_model_bundle(src_dir, sel_dir, expected_source_manifest_sha256=src_sha)
    sel_sha = str(exp["bundle_manifest_sha256"])
    mv = str(json.loads((sel_dir / "bundle_manifest.json").read_text(encoding="utf-8"))["model_version"])

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        for p in sorted(sel_dir.iterdir(), key=lambda x: x.name):
            if p.is_file():
                tf.add(p, arcname=p.name, recursive=False)
    return {
        "parent_sha": src_sha,
        "selected_sha": sel_sha,
        "split_sha": split_sha,
        "model_version": mv,
        "tar_bytes": tar_buf.getvalue(),
    }


class TestW6RealMLG2Canary(unittest.TestCase):
    def test_canary_configuration_audit_passes_and_protects_lite_production(self) -> None:
        """Task A/B：隔離 canary/ 組態通過稽核，根目錄 Lite pyproject.toml 與 vercel.json 零污染。"""
        res = audit_canary_configuration(REPO_ROOT)
        self.assertTrue(res["passed"], msg=f"Canary config audit violations: {res['violations']}")
        self.assertEqual(res["status"], "passed")

    def test_private_delivery_url_and_repo_validators_reject_public_sources(self) -> None:
        """Task A/B：拒絕公開倉庫、Public Vercel Blob、非 HTTPS URL 與非 tar.gz 資產。"""
        ok_gh, err_gh = validate_private_github_release_config(
            private_repo="sam052003/airguard-w3-private-verify",
            release_tag="w3-g1-parity-20261222",
            asset_name="w3_taichung6_selected18.tar.gz",
        )
        self.assertTrue(ok_gh, msg=err_gh)

        ok_pub, err_pub = validate_private_github_release_config(
            private_repo=PUBLIC_REPO_SLUG,
            release_tag="w3-g1-parity-20261222",
            asset_name="w3_taichung6_selected18.tar.gz",
        )
        self.assertFalse(ok_pub)
        self.assertEqual(err_pub, "public_repo_disallowed_for_canary_models")

        ok_base, err_base = validate_private_github_release_config(
            private_repo="sam052003/airguard-w3-private-verify",
            release_tag="w3-g1-parity-20261222",
            asset_name="windows_baseline_minimal.json",
        )
        self.assertFalse(ok_base)
        self.assertEqual(err_base, "invalid_private_release_asset_name")

        ok_pb, err_pb = validate_private_vercel_blob_url(
            "https://store123.private.blob.vercel-storage.com/w3/w3_taichung6_selected18.tar.gz"
        )
        self.assertTrue(ok_pb, msg=err_pb)

        ok_pub_blob, err_pub_blob = validate_private_vercel_blob_url(
            "https://store123.public.blob.vercel-storage.com/w3/w3_taichung6_selected18.tar.gz"
        )
        self.assertFalse(ok_pub_blob)
        self.assertEqual(err_pub_blob, "public_vercel_blob_disallowed")

        ok_http, err_http = validate_private_vercel_blob_url(
            "http://store123.private.blob.vercel-storage.com/w3/w3_taichung6_selected18.tar.gz"
        )
        self.assertFalse(ok_http)
        self.assertEqual(err_http, "private_blob_https_required")

    def test_preload_gate_enforces_18_models_dual_sha_42_features_zero_cuda_and_blocks_tamper(self) -> None:
        """Task B：載入任何 joblib 前必驗證 18 檔 SHA、雙重 Manifest、42 維特徵、test_excluded 與 0 MiB CUDA。"""
        stub = _build_stub_18_archive()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            tar_p = tmp_p / "ok.tar.gz"
            tar_p.write_bytes(stub["tar_bytes"])
            ext_dir = tmp_p / "ext"
            ok_ext, ext_errs, names = safe_extract_canary_tarball(tar_p, ext_dir)
            self.assertTrue(ok_ext, msg=ext_errs)
            self.assertEqual(len(names), 19)

            # Happy path pre-load gate
            ok_pre, pre_errs, summary = verify_canary_bundle_before_load(
                bundle_dir=ext_dir,
                expected_manifest_sha256=stub["selected_sha"],
                expected_parent_manifest_sha256=stub["parent_sha"],
                expected_split_manifest_sha256=stub["split_sha"],
                expected_model_version=stub["model_version"],
                allow_synthetic_for_tests=False,
                nvidia_mib_fn=lambda: 0.0,
            )
            self.assertTrue(ok_pre, msg=pre_errs)
            self.assertEqual(summary["verified_model_file_count"], 18)
            self.assertEqual(summary["feature_count"], 42)
            self.assertEqual(summary["nvidia_cuda_mib"], 0.0)

            # Negative 1: wrong selected/parent SHA
            ok_bad_sha, errs_sha, _ = verify_canary_bundle_before_load(
                bundle_dir=ext_dir,
                expected_manifest_sha256="f" * 64,
                expected_parent_manifest_sha256="e" * 64,
                expected_model_version=stub["model_version"],
                allow_synthetic_for_tests=False,
                nvidia_mib_fn=lambda: 0.0,
            )
            self.assertFalse(ok_bad_sha)
            self.assertIn("selected_manifest_sha256_mismatch", errs_sha)
            self.assertIn("parent_bundle_manifest_sha256_mismatch", errs_sha)

            # Negative 2: CUDA wheel present -> fail-closed
            ok_gpu, errs_gpu, _ = verify_canary_bundle_before_load(
                bundle_dir=ext_dir,
                expected_manifest_sha256=stub["selected_sha"],
                expected_parent_manifest_sha256=stub["parent_sha"],
                expected_model_version=stub["model_version"],
                allow_synthetic_for_tests=False,
                nvidia_mib_fn=lambda: 256.5,
            )
            self.assertFalse(ok_gpu)
            self.assertIn("linux_cuda_wheel_detected:256.50_mib", errs_gpu)

        # Negative 3: tampered .joblib & < 18 models & test_excluded=False
        for label, bad_stub, expected_err in (
            ("tampered_joblib", _build_stub_18_archive(tamper_joblib=True), "model_file_sha256_mismatch_before_load"),
            ("only_5_stations", _build_stub_18_archive(stations=("28", "29", "30", "31", "32")), "incomplete_taichung6_coverage"),
            ("test_not_excluded", _build_stub_18_archive(test_excluded=False), "test_excluded_flag_missing_or_false"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                tmp_p = Path(tmp)
                tp = tmp_p / f"{label}.tar.gz"
                tp.write_bytes(bad_stub["tar_bytes"])
                ed = tmp_p / "ext"
                ok_e, _, _ = safe_extract_canary_tarball(tp, ed)
                self.assertTrue(ok_e)
                ok_p, errs_p, _ = verify_canary_bundle_before_load(
                    bundle_dir=ed,
                    expected_manifest_sha256=bad_stub["selected_sha"],
                    expected_parent_manifest_sha256=bad_stub["parent_sha"],
                    expected_model_version=bad_stub["model_version"],
                    allow_synthetic_for_tests=False,
                    nvidia_mib_fn=lambda: 0.0,
                )
                self.assertFalse(ok_p, msg=f"Should fail for {label}")
                self.assertIn(expected_err, errs_p)

    def test_canary_app_enforces_token_protection_fail_closed_and_sanitized_probe(self) -> None:
        """Task B/C：Canary ASGI 強制存取權杖（未授權 401、未設 503）、無模型/錯 SHA/過期 Token 回 503、非生產推論不洩露原始預測值，且 Live /forecast 不回退 Synthetic。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            bundle = _build_real_runnable_synthetic_bundle_tar(tmp_p)

            def _stub_blob_fetch(
                url: str,
                *,
                headers: Mapping[str, str],
                timeout_sec: float,
                max_bytes: int,
                allowed_hosts: frozenset[str] | None,
                allowed_redirect_hosts: frozenset[str],
            ) -> tuple[int, bytes]:
                assert timeout_sec > 0 and max_bytes > 0
                assert allowed_hosts == frozenset({"unit.private.blob.vercel-storage.com"})
                assert allowed_redirect_hosts == frozenset()
                assert headers.get("Authorization") == "Bearer stub_private_blob_read_token"
                assert url.startswith("https://unit.private.blob.vercel-storage.com/")
                return 200, bundle["tar_bytes"]

            with patch.dict(os.environ, {"TEST_BLOB_TOKEN": "stub_private_blob_read_token"}, clear=False):
                rt = CanaryModelRuntime(
                    source_type="vercel_private_blob",
                    cache_root_dir=tmp_p / "cache",
                    expected_manifest_sha256=bundle["selected_sha"],
                    expected_parent_manifest_sha256=bundle["parent_sha"],
                    expected_split_manifest_sha256=bundle["split_sha"],
                    expected_model_version=bundle["model_version"],
                    private_blob_url="https://unit.private.blob.vercel-storage.com/g2/w3_taichung6_selected18.tar.gz",
                    private_blob_token_env="TEST_BLOB_TOKEN",
                    allow_synthetic_for_tests=True,
                    fetch_fn=_stub_blob_fetch,
                    nvidia_mib_fn=lambda: 0.0,
                )
                app = create_canary_app(canary_runtime=rt, probe_token=TEST_CANARY_TOKEN)
                client = TestClient(app)

                # 1) 未帶 Token -> HTTP 401 + noindex
                r_unauth = client.get("/api/v1/canary/health")
                self.assertEqual(r_unauth.status_code, 401)
                self.assertIn("noindex", r_unauth.headers.get("x-robots-tag", ""))

                auth_hdr = {"X-AirGuard-Canary-Token": TEST_CANARY_TOKEN}

                # 2) GET /api/v1/canary/health -> 200 + 完整脫敏遙測 + hourly_history_fresh_verified=False + ml_live_verified=False
                r_hlth = client.get("/api/v1/canary/health", headers=auth_hdr)
                self.assertEqual(r_hlth.status_code, 200, msg=r_hlth.text)
                hb = r_hlth.json()
                self.assertTrue(hb["canary_isolated"])
                self.assertTrue(hb["model_bundle_ready"])
                self.assertFalse(hb["hourly_history_fresh_verified"])
                self.assertFalse(hb["ml_live_verified"])
                self.assertEqual(hb["w3_test_split"], "sealed_not_evaluated")
                self.assertNotIn("stub_private_blob_read_token", r_hlth.text)
                self.assertNotIn(TEST_CANARY_TOKEN, r_hlth.text)

                # 3) POST /api/v1/canary/probe -> 200 + 零原始預測值洩漏
                r_probe = client.post("/api/v1/canary/probe", headers=auth_hdr)
                self.assertEqual(r_probe.status_code, 200, msg=r_probe.text)
                pb = r_probe.json()
                self.assertTrue(pb["all_18_inferred_ok"])
                self.assertTrue(pb["uses_non_production_synthetic_input"])
                self.assertTrue(pb["raw_predictions_omitted_for_sanitization"])
                self.assertNotIn("pm25_ug_m3", r_probe.text)

                # 4) 標準 Live /api/v1/forecast 在無 MOENV/G3 逐時 Store 時必誠實回 HTTP 503（絕不退回 Synthetic）
                with patch.dict(os.environ, {"MOENV_API_KEY": ""}, clear=False):
                    r_fc = client.post(
                        "/api/v1/forecast",
                        headers=auth_hdr,
                        json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"},
                    )
                    self.assertEqual(r_fc.status_code, 503, msg=r_fc.text)
                    fb = r_fc.json()
                    self.assertEqual(fb["data_mode"], "live")
                    self.assertFalse(fb["is_synthetic"])
                    self.assertEqual(fb["status"], "unavailable")

            # 5) 過期 Token (401) / 超時 / 未設存取權杖 -> 全數 Fail-Closed 503
            def _expired_token_fetch(
                url: str,
                *,
                headers: Mapping[str, str],
                timeout_sec: float,
                max_bytes: int,
                allowed_hosts: frozenset[str] | None,
                allowed_redirect_hosts: frozenset[str],
            ) -> tuple[int, bytes]:
                _ = (url, headers, timeout_sec, max_bytes, allowed_hosts, allowed_redirect_hosts)
                return 401, b""

            with patch.dict(os.environ, {"TEST_GH_TOK": "expired_token_value"}, clear=False):
                rt_exp = CanaryModelRuntime(
                    source_type="github_private_release",
                    cache_root_dir=tmp_p / "cache_exp",
                    expected_manifest_sha256="a" * 64,
                    expected_parent_manifest_sha256="b" * 64,
                    expected_model_version="w3-v1-f25afb32-ffca6a0b",
                    github_private_repo="sam052003/airguard-w3-private-verify",
                    github_release_tag="w3-g1-parity-20261222",
                    github_token_env="TEST_GH_TOK",
                    fetch_fn=_expired_token_fetch,
                    nvidia_mib_fn=lambda: 0.0,
                )
                app_exp = create_canary_app(canary_runtime=rt_exp, probe_token=TEST_CANARY_TOKEN)
                c_exp = TestClient(app_exp)
                r_exp = c_exp.post("/api/v1/canary/probe", headers={"X-AirGuard-Canary-Token": TEST_CANARY_TOKEN})
                self.assertEqual(r_exp.status_code, 503)
                self.assertEqual(r_exp.json()["rejection_reason"], "private_asset_auth_failed")
                self.assertNotIn("expired_token_value", r_exp.text)

            # 6) Canary 存取權杖未設定（空字串）-> HTTP 503 Fail-Closed
            app_notok = create_canary_app(canary_runtime=rt_exp, probe_token="")
            c_notok = TestClient(app_notok)
            r_notok = c_notok.get("/api/v1/canary/health")
            self.assertEqual(r_notok.status_code, 503)
            self.assertEqual(r_notok.json()["reason"], "canary_access_token_not_configured")

    def test_remote_canary_probe_rejects_production_urls_and_verifies_contract(self) -> None:
        """Task C：遠端探測工具禁止誤打 Production URL，並驗證未授權 401／健康 200／18 模型 200／Live 503 契約。"""
        with patch.dict(os.environ, {"TEST_PROBE_TOK": TEST_CANARY_TOKEN}, clear=False):
            # 1) 拒絕正式 Production URL
            c_prod, r_prod = probe_remote_canary(
                base_url="https://air-guard-ai-pm7m.vercel.app",
                expected_model_version="w3-v1-f25afb32-ffca6a0b",
                expected_selected_manifest_sha256="1" * 64,
                expected_parent_manifest_sha256="2" * 64,
                token_env_name="TEST_PROBE_TOK",
            )
            self.assertEqual(c_prod, 1)
            self.assertIn("production_url_disallowed_for_canary_probe", r_prod["diagnostics"])

            # 2) 模擬合規隔離 Canary 回應 -> passed (exit 0)
            def _mock_canary_http(
                method: str,
                url: str,
                *,
                headers: Mapping[str, str],
                body: dict[str, Any] | None = None,
                timeout_sec: float = 25.0,
            ) -> tuple[int, dict[str, Any] | None, dict[str, str]]:
                _ = (body, timeout_sec)
                if "X-AirGuard-Canary-Token" not in headers:
                    return 401, {"status": "unauthorized"}, {"x-robots-tag": "noindex, nofollow"}
                if url.endswith("/api/v1/canary/health"):
                    return (
                        200,
                        {
                            "canary_isolated": True,
                            "model_bundle_ready": True,
                            "verified_18_models_loaded": True,
                            "is_synthetic_model": False,
                            "model_version": "w3-v1-f25afb32-ffca6a0b",
                            "selected_manifest_sha256": "1" * 64,
                            "parent_bundle_manifest_sha256": "2" * 64,
                            "nvidia_cuda_mib": 0.0,
                            "hourly_history_fresh_verified": False,
                            "ml_live_verified": False,
                            "cold_download_ms": 1200.0,
                            "cold_load_ms": 480.0,
                            "peak_rss_mib": 240.0,
                        },
                        {"x-robots-tag": "noindex, nofollow"},
                    )
                if url.endswith("/api/v1/canary/probe"):
                    return (
                        200,
                        {
                            "all_18_inferred_ok": True,
                            "inferred_pairs_count": 18,
                            "uses_non_production_synthetic_input": True,
                            "is_synthetic_model": False,
                            "raw_predictions_omitted_for_sanitization": True,
                            "per_station_infer_ms_avg": 46.0,
                            "peak_rss_mib": 245.0,
                        },
                        {"x-robots-tag": "noindex, nofollow"},
                    )
                if url.endswith("/api/v1/forecast"):
                    return 503, {"status": "unavailable", "data_mode": "live", "is_synthetic": False}, {}
                return 404, None, {}

            c_ok, r_ok = probe_remote_canary(
                base_url="https://airguard-w3-ml-canary.vercel.app",
                expected_model_version="w3-v1-f25afb32-ffca6a0b",
                expected_selected_manifest_sha256="1" * 64,
                expected_parent_manifest_sha256="2" * 64,
                token_env_name="TEST_PROBE_TOK",
                http_fn=_mock_canary_http,
            )
            self.assertEqual(c_ok, 0, msg=r_ok)
            self.assertTrue(r_ok["passed"])
            self.assertNotIn(TEST_CANARY_TOKEN, json.dumps(r_ok))

    def test_bounded_reader_and_g2_docs_preserve_honest_gate_separation(self) -> None:
        """Task D：有界讀取強制上限，且 G2 操作書與 Release Gates 明確區分 G1 PASS 與 G2/G3/G4 尚未完成。"""
        class _BigResp:
            headers = {"Content-Length": "9999"}

            def read(self, n: int = -1) -> bytes:
                return b"x" * 10

        with self.assertRaises(CanaryDownloadLimitError):
            _read_bounded_bytes(_BigResp(), max_bytes=100)

        runbook = (REPO_ROOT / "docs" / "w6-realml-g2-canary-runbook.md").read_text(encoding="utf-8")
        for token in (
            "51063903844",
            "dpl_C5JwY72G3Gp9FtkkJkr3998Ekc1J",
            "prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll",
            "244.11 MB",
            "ml_live_verified=not_run",
            "w3_test_split=sealed_not_evaluated",
            "2026-12-29",
            "prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn",
            "prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95",
            "--mode stage-canary",
            "--mode verify-staged-canary",
        ):
            self.assertIn(token, runbook)

    def test_staged_canary_bundle_imports_airguard_cleanly_without_parent_workspace(self) -> None:
        """P1 BLOCKER 1 回歸：獨立 staging 目錄自包含 src/airguard，乾淨子行程必成功匯入；移除 src/airguard 時必失敗。"""
        with tempfile.TemporaryDirectory() as tmp:
            staged_dir = Path(tmp) / "isolated_canary_deploy"
            stage_manifest = stage_isolated_canary_bundle(output_dir=staged_dir, repo_root=REPO_ROOT)
            self.assertTrue(stage_manifest["self_contained_airguard_bundled"])
            self.assertFalse(stage_manifest["contains_private_models_or_secrets"])
            self.assertGreaterEqual(stage_manifest["airguard_file_count"], 10)
            self.assertTrue((staged_dir / "canary_stage_manifest.json").is_file())
            self.assertFalse(any(p.suffix == ".joblib" for p in staged_dir.rglob("*")))

            # 正向：乾淨子行程從 staging 目錄匯入 api.index，強制確認 airguard 來自 staged_dir（非 REPO_ROOT）
            ver_ok = verify_staged_canary_import(staged_dir, forbidden_workspace_root=REPO_ROOT)
            self.assertTrue(ver_ok["passed"], msg=ver_ok)
            self.assertTrue(ver_ok["subprocess_result"]["imported_from_staged"])
            self.assertTrue(ver_ok["subprocess_result"]["is_fastapi"])
            self.assertTrue(ver_ok["subprocess_result"]["has_canary_health"])
            self.assertTrue(ver_ok["subprocess_result"]["has_canary_probe"])
            self.assertTrue(ver_ok["subprocess_result"]["has_v1_forecast"])

            # 負向：若刪除 staging 目錄內的 src/airguard，乾淨子行程必失敗（絕不透過外部工作區偷渡成功）
            shutil.rmtree(staged_dir / "src" / "airguard")
            ver_missing = verify_staged_canary_import(staged_dir, forbidden_workspace_root=REPO_ROOT)
            self.assertFalse(ver_missing["passed"], msg=ver_missing)
            self.assertTrue(
                any(v.startswith("staged_import_failed:ModuleNotFoundError") for v in ver_missing["violations"]),
                msg=ver_missing,
            )

    def test_transient_download_failure_recovers_after_cooldown_and_enforces_retry_budget(self) -> None:
        """P1 BLOCKER 2 回歸：暫時性逾時／5xx 不永久鎖死實例；冷卻內限流、冷卻後安全復原且重驗 SHA256；超次數或永久信任錯必停試。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            bundle = _build_real_runnable_synthetic_bundle_tar(tmp_p)
            fake_clock = [100.0]
            fetch_calls = [0]

            def _flaky_blob_fetch(
                url: str,
                *,
                headers: Mapping[str, str],
                timeout_sec: float,
                max_bytes: int,
                allowed_hosts: frozenset[str] | None,
                allowed_redirect_hosts: frozenset[str],
            ) -> tuple[int, bytes]:
                _ = (url, headers, timeout_sec, max_bytes, allowed_hosts, allowed_redirect_hosts)
                fetch_calls[0] += 1
                if fetch_calls[0] == 1:
                    raise TimeoutError("transient upstream timeout")
                return 200, bundle["tar_bytes"]

            with patch.dict(os.environ, {"TEST_BLOB_RETRY_TOK": "retry_test_token_value"}, clear=False):
                rt = CanaryModelRuntime(
                    source_type="vercel_private_blob",
                    cache_root_dir=tmp_p / "cache_recover",
                    expected_manifest_sha256=bundle["selected_sha"],
                    expected_parent_manifest_sha256=bundle["parent_sha"],
                    expected_split_manifest_sha256=bundle["split_sha"],
                    expected_model_version=bundle["model_version"],
                    private_blob_url="https://unit.private.blob.vercel-storage.com/g2/w3_taichung6_selected18.tar.gz",
                    private_blob_token_env="TEST_BLOB_RETRY_TOK",
                    allow_synthetic_for_tests=True,
                    fetch_fn=_flaky_blob_fetch,
                    nvidia_mib_fn=lambda: 0.0,
                    max_transient_attempts=3,
                    retry_cooldown_sec=15.0,
                    clock_fn=lambda: fake_clock[0],
                )
                app = create_canary_app(canary_runtime=rt, probe_token=TEST_CANARY_TOKEN)
                client = TestClient(app)
                hdr = {"X-AirGuard-Canary-Token": TEST_CANARY_TOKEN}

                # 1) 第 1 次請求遇暫時性逾時 -> Fail-Closed 503，記錄 attempt=1 且啟動冷卻
                r1 = client.post("/api/v1/canary/probe", headers=hdr)
                self.assertEqual(r1.status_code, 503)
                self.assertEqual(r1.json()["rejection_reason"], "private_asset_download_timeout")
                self.assertEqual(fetch_calls[0], 1)

                # 2) 冷卻期內（t=105 < 115）再次呼叫 -> 限流快取 503，絕不發動第二次網路請求
                fake_clock[0] = 105.0
                r2 = client.post("/api/v1/canary/probe", headers=hdr)
                self.assertEqual(r2.status_code, 503)
                self.assertEqual(fetch_calls[0], 1)

                # 3) 過冷卻期後（t=120 >= 115）網路恢復 -> 重試並完整重驗 SHA256 後成功復原（HTTP 200）
                fake_clock[0] = 120.0
                r3 = client.post("/api/v1/canary/probe", headers=hdr)
                self.assertEqual(r3.status_code, 200, msg=r3.text)
                self.assertTrue(r3.json()["all_18_inferred_ok"])
                self.assertEqual(fetch_calls[0], 2)

                # 4) 測試重試上限（max_transient_attempts=2）：連續兩次暫時失敗後不再重試，防 DoS 濫用
                exhaust_calls = [0]

                def _always_503_fetch(
                    url: str,
                    *,
                    headers: Mapping[str, str],
                    timeout_sec: float,
                    max_bytes: int,
                    allowed_hosts: frozenset[str] | None,
                    allowed_redirect_hosts: frozenset[str],
                ) -> tuple[int, bytes]:
                    _ = (url, headers, timeout_sec, max_bytes, allowed_hosts, allowed_redirect_hosts)
                    exhaust_calls[0] += 1
                    return 503, b""

                clk2 = [0.0]
                rt_exhaust = CanaryModelRuntime(
                    source_type="vercel_private_blob",
                    cache_root_dir=tmp_p / "cache_exhaust",
                    expected_manifest_sha256=bundle["selected_sha"],
                    expected_parent_manifest_sha256=bundle["parent_sha"],
                    expected_model_version=bundle["model_version"],
                    private_blob_url="https://unit.private.blob.vercel-storage.com/g2/w3_taichung6_selected18.tar.gz",
                    private_blob_token_env="TEST_BLOB_RETRY_TOK",
                    allow_synthetic_for_tests=True,
                    fetch_fn=_always_503_fetch,
                    nvidia_mib_fn=lambda: 0.0,
                    max_transient_attempts=2,
                    retry_cooldown_sec=10.0,
                    clock_fn=lambda: clk2[0],
                )
                rt_exhaust.ensure_loaded()
                self.assertEqual(exhaust_calls[0], 1)
                clk2[0] = 20.0
                rt_exhaust.ensure_loaded()
                self.assertEqual(exhaust_calls[0], 2)
                clk2[0] = 500.0
                svc_ex, st_ex = rt_exhaust.ensure_loaded()
                self.assertIsNone(svc_ex)
                self.assertEqual(exhaust_calls[0], 2)
                self.assertIn("transient_retry_budget_exhausted", st_ex["diagnostics"])

                # 5) 永久信任失敗（錯 SHA256）-> 立即永久 Fail-Closed，推進時鐘亦絕不重試
                perm_calls = [0]

                def _ok_fetch_wrong_sha(
                    url: str,
                    *,
                    headers: Mapping[str, str],
                    timeout_sec: float,
                    max_bytes: int,
                    allowed_hosts: frozenset[str] | None,
                    allowed_redirect_hosts: frozenset[str],
                ) -> tuple[int, bytes]:
                    _ = (url, headers, timeout_sec, max_bytes, allowed_hosts, allowed_redirect_hosts)
                    perm_calls[0] += 1
                    return 200, bundle["tar_bytes"]

                clk3 = [0.0]
                rt_perm = CanaryModelRuntime(
                    source_type="vercel_private_blob",
                    cache_root_dir=tmp_p / "cache_perm",
                    expected_manifest_sha256="f" * 64,
                    expected_parent_manifest_sha256=bundle["parent_sha"],
                    expected_model_version=bundle["model_version"],
                    private_blob_url="https://unit.private.blob.vercel-storage.com/g2/w3_taichung6_selected18.tar.gz",
                    private_blob_token_env="TEST_BLOB_RETRY_TOK",
                    allow_synthetic_for_tests=True,
                    fetch_fn=_ok_fetch_wrong_sha,
                    nvidia_mib_fn=lambda: 0.0,
                    max_transient_attempts=3,
                    retry_cooldown_sec=5.0,
                    clock_fn=lambda: clk3[0],
                )
                svc_p1, st_p1 = rt_perm.ensure_loaded()
                self.assertIsNone(svc_p1)
                self.assertTrue(st_p1["permanent_failure"])
                self.assertEqual(st_p1["rejection_reason"], "selected_manifest_sha256_mismatch")
                clk3[0] = 999.0
                rt_perm.ensure_loaded()
                self.assertEqual(perm_calls[0], 1)

    def test_safe_fetch_never_downgrades_on_typeerror_missing_security_kwargs(self) -> None:
        """Non-blocking 回歸：_safe_fetch 絕不透過 except TypeError 偷偷略過 max_bytes／allowed_hosts 安全參數。"""
        called = [0]

        def _unsafe_legacy_fetcher(url: str, *, headers: Mapping[str, str], timeout_sec: float = 10.0) -> tuple[int, bytes]:
            _ = (url, headers, timeout_sec)
            called[0] += 1
            return 200, b"should_never_be_called_without_bounds"

        with patch.dict(os.environ, {"TEST_STRICT_TOK": "tok_value"}, clear=False):
            with tempfile.TemporaryDirectory() as tmp:
                rt = CanaryModelRuntime(
                    source_type="vercel_private_blob",
                    cache_root_dir=Path(tmp) / "cache_strict",
                    expected_manifest_sha256="1" * 64,
                    expected_parent_manifest_sha256="2" * 64,
                    expected_model_version="w3-v1-f25afb32-ffca6a0b",
                    private_blob_url="https://unit.private.blob.vercel-storage.com/g2/w3_taichung6_selected18.tar.gz",
                    private_blob_token_env="TEST_STRICT_TOK",
                    fetch_fn=_unsafe_legacy_fetcher,
                    nvidia_mib_fn=lambda: 0.0,
                )
                svc, st = rt.ensure_loaded()
                self.assertIsNone(svc)
                self.assertEqual(called[0], 0)
                self.assertTrue(st["permanent_failure"])
                self.assertEqual(st["rejection_reason"], "private_asset_fetcher_contract_error")

    def test_private_blob_token_precedence_and_fail_closed_rw_fallback(self) -> None:
        """G4 Private Blob：優先專用唯讀 Token；無唯讀 Token 時預設拒用 BLOB_READ_WRITE_TOKEN（Fail-Closed），僅於顯式授權時以 GET-only 讀取且零權杖洩漏。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            bundle = _build_real_runnable_synthetic_bundle_tar(tmp_p)
            seen_auth: list[str] = []

            def _mock_blob_fetch(
                url: str,
                *,
                headers: Mapping[str, str],
                timeout_sec: float,
                max_bytes: int,
                allowed_hosts: frozenset[str] | None,
                allowed_redirect_hosts: frozenset[str],
            ) -> tuple[int, bytes]:
                self.assertIn(".private.blob.vercel-storage.com", url)
                self.assertEqual(allowed_redirect_hosts, frozenset())
                self.assertIsNotNone(allowed_hosts)
                seen_auth.append(str(headers.get("Authorization") or ""))
                return 200, bundle["tar_bytes"]

            rw_secret = "vercel_blob_rw_unit_test_secret_must_never_leak_001"
            ro_secret = "vercel_blob_ro_unit_test_secret_must_never_leak_002"
            blob_url = "https://store6rjozj7kujf091xu.private.blob.vercel-storage.com/models/w3_taichung6_selected18.tar.gz"

            # 1) Fail-Closed 預設：僅有 BLOB_READ_WRITE_TOKEN 但未啟用 AIRGUARD_CANARY_ALLOW_BLOB_RW_TOKEN_FALLBACK -> 拒絕且零網路請求
            with patch.dict(
                os.environ,
                {"BLOB_READ_WRITE_TOKEN": rw_secret, "AIRGUARD_CANARY_BLOB_READ_TOKEN": "", "AIRGUARD_CANARY_ALLOW_BLOB_RW_TOKEN_FALLBACK": "false"},
                clear=False,
            ):
                rt_denied = CanaryModelRuntime(
                    source_type="vercel_private_blob",
                    cache_root_dir=tmp_p / "c1",
                    expected_manifest_sha256=bundle["selected_sha"],
                    expected_parent_manifest_sha256=bundle["parent_sha"],
                    expected_split_manifest_sha256=bundle["split_sha"],
                    expected_model_version=bundle["model_version"],
                    private_blob_url=blob_url,
                    allow_synthetic_for_tests=True,
                    fetch_fn=_mock_blob_fetch,
                    nvidia_mib_fn=lambda: 0.0,
                )
                svc1, st1 = rt_denied.ensure_loaded()
                self.assertIsNone(svc1)
                self.assertEqual(st1["rejection_reason"], "blob_rw_token_fallback_not_enabled")
                self.assertEqual(st1["blob_token_mode"], "blocked_rw_token_requires_explicit_opt_in")
                self.assertEqual(seen_auth, [])
                self.assertNotIn(rw_secret, json.dumps(st1))

            # 2) 顯式授權 GET-only 回退：啟用 AIRGUARD_CANARY_ALLOW_BLOB_RW_TOKEN_FALLBACK=true -> 成功載入且零權杖洩漏
            with patch.dict(
                os.environ,
                {"BLOB_READ_WRITE_TOKEN": rw_secret, "AIRGUARD_CANARY_BLOB_READ_TOKEN": "", "AIRGUARD_CANARY_ALLOW_BLOB_RW_TOKEN_FALLBACK": "true"},
                clear=False,
            ):
                rt_fb = CanaryModelRuntime(
                    source_type="vercel_private_blob",
                    cache_root_dir=tmp_p / "c2",
                    expected_manifest_sha256=bundle["selected_sha"],
                    expected_parent_manifest_sha256=bundle["parent_sha"],
                    expected_split_manifest_sha256=bundle["split_sha"],
                    expected_model_version=bundle["model_version"],
                    private_blob_url=blob_url,
                    allow_synthetic_for_tests=True,
                    fetch_fn=_mock_blob_fetch,
                    nvidia_mib_fn=lambda: 0.0,
                )
                svc2, st2 = rt_fb.ensure_loaded()
                self.assertIsNotNone(svc2)
                self.assertTrue(st2["model_bundle_ready"])
                self.assertEqual(st2["blob_token_mode"], "vercel_rw_token_get_only_fallback")
                self.assertEqual(seen_auth[-1], f"Bearer {rw_secret}")
                app2 = create_canary_app(canary_runtime=rt_fb, probe_token=TEST_CANARY_TOKEN)
                c2 = TestClient(app2)
                r_h = c2.get("/api/v1/canary/health", headers={"X-AirGuard-Canary-Token": TEST_CANARY_TOKEN})
                self.assertEqual(r_h.status_code, 200)
                self.assertEqual(r_h.json()["blob_token_mode"], "vercel_rw_token_get_only_fallback")
                self.assertNotIn(rw_secret, r_h.text)

            # 3) 專用唯讀 Token 優先權：兩者皆存在時優先使用 AIRGUARD_CANARY_BLOB_READ_TOKEN
            with patch.dict(
                os.environ,
                {"BLOB_READ_WRITE_TOKEN": rw_secret, "AIRGUARD_CANARY_BLOB_READ_TOKEN": ro_secret, "AIRGUARD_CANARY_ALLOW_BLOB_RW_TOKEN_FALLBACK": "true"},
                clear=False,
            ):
                rt_ro = CanaryModelRuntime(
                    source_type="vercel_private_blob",
                    cache_root_dir=tmp_p / "c3",
                    expected_manifest_sha256=bundle["selected_sha"],
                    expected_parent_manifest_sha256=bundle["parent_sha"],
                    expected_split_manifest_sha256=bundle["split_sha"],
                    expected_model_version=bundle["model_version"],
                    private_blob_url=blob_url,
                    allow_synthetic_for_tests=True,
                    fetch_fn=_mock_blob_fetch,
                    nvidia_mib_fn=lambda: 0.0,
                )
                svc3, st3 = rt_ro.ensure_loaded()
                self.assertIsNotNone(svc3)
                self.assertEqual(st3["blob_token_mode"], "dedicated_read_token")
                self.assertEqual(seen_auth[-1], f"Bearer {ro_secret}")
                self.assertNotIn(ro_secret, json.dumps(st3))
                self.assertNotIn(rw_secret, json.dumps(st3))

    def test_canary_live_health_reports_moenv_ready_false_when_moenv_key_missing(self) -> None:
        """G4 Phase 1 實測發現回歸：Canary 注入 _CanaryLiveProvider（未帶 client）且未設 MOENV_API_KEY 時，/api/v1/health?mode=live 必須誠實回報 moenv_ready=False。"""
        with tempfile.TemporaryDirectory() as tmp:
            rt = CanaryModelRuntime(
                source_type="disabled",
                cache_root_dir=Path(tmp) / "c_moenv",
                nvidia_mib_fn=lambda: 0.0,
            )
            with patch.dict(os.environ, {"MOENV_API_KEY": ""}, clear=False):
                with patch("airguard.api.service.AirGuardAPIService._has_moenv_api_key", return_value=False):
                    app = create_canary_app(canary_runtime=rt, probe_token=TEST_CANARY_TOKEN)
                    client = TestClient(app)
                    r = client.get("/api/v1/health?mode=live", headers={"X-AirGuard-Canary-Token": TEST_CANARY_TOKEN})
                    self.assertEqual(r.status_code, 200)
                    body = r.json()
                    self.assertEqual(body["status"], "degraded")
                    self.assertFalse(body["readiness"]["moenv_ready"])
                    self.assertFalse(body["readiness"]["ml_runtime_ready"])
                    self.assertFalse(body["readiness"]["ml_live_verified"])

    def test_canary_rate_limit_default_and_bounded_env_override(self) -> None:
        """Isolated Web Preview 多站切換＋Agent 查詢需預設 60 req/min，且環境變數覆寫受 [10, 180] 上下界保護。"""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AIRGUARD_CANARY_RATE_LIMIT_PER_MIN", None)
            self.assertEqual(_resolve_canary_rate_limit(None), 60)
        with patch.dict(os.environ, {"AIRGUARD_CANARY_RATE_LIMIT_PER_MIN": "90"}, clear=False):
            self.assertEqual(_resolve_canary_rate_limit(None), 90)
        with patch.dict(os.environ, {"AIRGUARD_CANARY_RATE_LIMIT_PER_MIN": "9999"}, clear=False):
            self.assertEqual(_resolve_canary_rate_limit(None), 180)
        with patch.dict(os.environ, {"AIRGUARD_CANARY_RATE_LIMIT_PER_MIN": "1"}, clear=False):
            self.assertEqual(_resolve_canary_rate_limit(None), 10)
        with patch.dict(os.environ, {"AIRGUARD_CANARY_RATE_LIMIT_PER_MIN": "not-a-number"}, clear=False):
            self.assertEqual(_resolve_canary_rate_limit(None), 60)
        self.assertEqual(_resolve_canary_rate_limit(120), 120)

    def test_production_api_service_supports_prod_blob_env_names_transient_recovery_and_readonly_postgres_default(self) -> None:
        """正式後端整合回歸（Phase 2/5）：
        1) AirGuardAPIService 透過 AIRGUARD_MODEL_DELIVERY_SOURCE + AIRGUARD_MODEL_BLOB_URL + AIRGUARD_MODEL_BLOB_READ_TOKEN
           直接接通既有 CanaryModelRuntime（免建第二套 Serving）；
        2) 首次暫時性 Private Blob 下載逾時不永久毒化 _live_provider_instance，冷卻後同一實例可自動復原；
        3) 預設 create_hourly_store_from_env(default_auto_migrate=False) 保護最小權限唯讀角色 airguard_api_reader。
        """
        from airguard.api import AirGuardAPIService, create_app

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            bundle = _build_real_runnable_synthetic_bundle_tar(tmp_p / "src_bundle")
            blob_url = "https://store6rjozj.private.blob.vercel-storage.com/models/w3_taichung6_selected18.tar.gz"
            prod_ro_token = "prod_private_blob_readonly_secret_token_32chars"

            clock = [100.0]
            attempts = [0]
            seen_auth: list[str] = []

            def _flaky_blob_fetch(url: str, *, headers=None, **kwargs):
                attempts[0] += 1
                seen_auth.append((headers or {}).get("Authorization", ""))
                if attempts[0] == 1:
                    raise TimeoutError("simulated cold-start transient timeout")
                return 200, bundle["tar_bytes"]

            with patch.dict(
                os.environ,
                {
                    "AIRGUARD_MODEL_DELIVERY_SOURCE": "vercel_private_blob",
                    "AIRGUARD_MODEL_BLOB_URL": blob_url,
                    "AIRGUARD_MODEL_BLOB_READ_TOKEN": prod_ro_token,
                    "AIRGUARD_MODEL_VERSION": bundle["model_version"],
                    "AIRGUARD_MODEL_MANIFEST_SHA256": bundle["selected_sha"],
                    "AIRGUARD_MODEL_PARENT_MANIFEST_SHA256": bundle["parent_sha"],
                    "AIRGUARD_MODEL_SPLIT_MANIFEST_SHA256": bundle["split_sha"],
                    "AIRGUARD_DATABASE_URL": "postgresql://airguard_api_reader:dummy@ep-icy-credit-blhqoaeb-pooler.c-17.us-east-1.aws.neon.tech/neondb?sslmode=require",
                },
                clear=False,
            ):
                os.environ.pop("AIRGUARD_CANARY_MODEL_SOURCE", None)
                os.environ.pop("AIRGUARD_CANARY_BLOB_URL", None)
                os.environ.pop("AIRGUARD_CANARY_BLOB_READ_TOKEN", None)
                os.environ.pop("AIRGUARD_POSTGRES_AUTO_MIGRATE", None)

                rt = CanaryModelRuntime(
                    cache_root_dir=tmp_p / "prod_cache",
                    allow_synthetic_for_tests=True,
                    fetch_fn=_flaky_blob_fetch,
                    nvidia_mib_fn=lambda: 0.0,
                    retry_cooldown_sec=10.0,
                    clock_fn=lambda: clock[0],
                )
                svc = AirGuardAPIService(
                    default_mode="live",
                    private_model_runtime=rt,
                    env_file=Path("nonexistent_prod_test.env"),
                )
                # 確認預設 default_auto_migrate=False（保護唯讀角色不執行 DDL）
                self.assertTrue(svc._hourly_store_meta["configured"])
                self.assertFalse(svc._hourly_store_meta.get("auto_migrate"))

                app = create_app(service=svc, rate_limit_per_min=100)
                client = TestClient(app)

                # 首次冷啟動暫時性逾時 -> 安全降級（model_bundle_ready=False），且 _live_provider_instance 已建立
                r_h1 = client.get("/api/v1/health?mode=live")
                self.assertEqual(r_h1.status_code, 200)
                self.assertFalse(r_h1.json()["readiness"]["model_bundle_ready"])
                self.assertNotIn(prod_ro_token, r_h1.text)

                provider_before, _, _, _ = svc._get_provider("live", None)
                self.assertIsNone(provider_before._get_forecast_service())

                # 冷卻期滿後，同一 _live_provider_instance 與 AirGuardAPIService 必須自動復原並成功載入
                clock[0] += 15.0
                recovered_fc = provider_before._get_forecast_service()
                self.assertIsNotNone(recovered_fc)
                self.assertEqual(attempts[0], 2)
                self.assertEqual(seen_auth[-1], f"Bearer {prod_ro_token}")

                r_h2 = client.get("/api/v1/health?mode=live")
                self.assertEqual(r_h2.status_code, 200)
                self.assertTrue(r_h2.json()["readiness"]["model_bundle_ready"])
                self.assertTrue(r_h2.json()["readiness"]["manifest_pinned"])
                self.assertNotIn(prod_ro_token, r_h2.text)


if __name__ == "__main__":
    unittest.main()
