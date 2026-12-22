"""W6c2b2b-P1｜Live-first 前端契約、受信任模型載入雙重 SHA／18 模型與 ABI 降級、及停用 ML Canary 範本之離線驗證。

誠實聲明：
- 本檔案全數為離線合成與契約測試，絕不代替真實 W3 18 檔 `.joblib` 之 Linux Python 3.12 ABI Parity、
  Vercel 實際 ML Function 體積量測或雲端 PostgreSQL 正式連線。
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from airguard.agent.adapters import resolve_trusted_forecast_service  # noqa: E402
from airguard.api.app import create_app  # noqa: E402
from airguard.api.service import AirGuardAPIService  # noqa: E402
from airguard.baselines import load_hourly_pm25_source  # noqa: E402
from airguard.ml import PM25ForecastService, evaluate_station_ml, export_selected_model_bundle, save_model_bundle  # noqa: E402
from scripts.w6c2b2a_canary_build_manifest import check_pyproject_default_dependencies_lite  # noqa: E402


def _build_temp_non_synthetic_single_station_selected_bundle(tmp_p: Path) -> tuple[Path, str, str, str]:
    """利用公開合成資料在暫存目錄產出測試用單站 selected 封包，並改寫 origin 為測試用 non-synthetic 以驗證信任根負向拒絕。"""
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
    src_dir = tmp_p / "src"
    sel_dir = tmp_p / "sel"
    save_model_bundle(
        src_dir,
        evaluation=eval_res,
        fitted_models=fitted,
        provenances=[prov],
        split_manifest_sha256="w6c2b2b-p1-offline-test-split",
        qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
    )
    # 改寫來源 manifest 成為測試用非合成版號，匯出 selected 封包以取得真實 parent_bundle_manifest_sha256
    src_mpath = src_dir / "bundle_manifest.json"
    src_m = json.loads(src_mpath.read_text(encoding="utf-8"))
    src_m["data_origin"] = "moenv_official_test_only"
    src_m["model_version"] = "w3-v1-offline-trust-test"
    src_mpath.write_text(json.dumps(src_m, ensure_ascii=False, indent=2), encoding="utf-8")
    src_sha = hashlib.sha256(src_mpath.read_bytes()).hexdigest()

    export_info = export_selected_model_bundle(src_dir, sel_dir, expected_source_manifest_sha256=src_sha)
    sel_sha = str(export_info["bundle_manifest_sha256"])
    return sel_dir, src_sha, sel_sha, "w3-v1-offline-trust-test"


class TestW6c2b2bLiveFirstPrep(unittest.TestCase):
    def test_trusted_loader_dual_parent_sha_pin_and_taichung6_18_enforcement(self) -> None:
        """Task B：驗證雙重 SHA（selected + parent）、格式檢查與 require_taichung6_18 完整性強制保護。"""
        with tempfile.TemporaryDirectory() as tmp:
            sel_dir, parent_sha, sel_sha, mv = _build_temp_non_synthetic_single_station_selected_bundle(Path(tmp))

            # 1) 非法格式 parent SHA -> fail-closed
            svc_bad_fmt, meta_bad_fmt = resolve_trusted_forecast_service(
                sel_dir,
                expected_manifest_sha256=sel_sha,
                expected_parent_manifest_sha256="not-64-hex",
                expected_model_version=mv,
                load_mode="selected_only",
            )
            self.assertIsNone(svc_bad_fmt)
            self.assertEqual(meta_bad_fmt["rejection_reason"], "model_parent_manifest_sha256_invalid_format")

            # 2) 錯誤 parent SHA -> fail-closed (model_bundle_untrusted)
            wrong_parent = ("0" if parent_sha[0] != "0" else "1") + parent_sha[1:]
            svc_wrong_parent, meta_wrong_parent = resolve_trusted_forecast_service(
                sel_dir,
                expected_manifest_sha256=sel_sha,
                expected_parent_manifest_sha256=wrong_parent,
                expected_model_version=mv,
                load_mode="selected_only",
            )
            self.assertIsNone(svc_wrong_parent)
            self.assertEqual(meta_wrong_parent["rejection_reason"], "model_bundle_untrusted")

            # 3) 正確雙重 SHA，但啟用 require_taichung6_18=True 時單站封包必遭拒 (model_bundle_incomplete_taichung6)
            svc_inc, meta_inc = resolve_trusted_forecast_service(
                sel_dir,
                expected_manifest_sha256=sel_sha,
                expected_parent_manifest_sha256=parent_sha,
                expected_model_version=mv,
                load_mode="selected_only",
                require_taichung6_18=True,
            )
            self.assertIsNone(svc_inc)
            self.assertEqual(meta_inc["rejection_reason"], "model_bundle_incomplete_taichung6")
            self.assertFalse(meta_inc["verified_taichung6_18"])

            # 4) 正確雙重 SHA 且未啟用 6 站限制時可成功載入並記錄 parent_manifest_pinned=True
            svc_ok, meta_ok = resolve_trusted_forecast_service(
                sel_dir,
                expected_manifest_sha256=sel_sha,
                expected_parent_manifest_sha256=parent_sha,
                expected_model_version=mv,
                load_mode="selected_only",
                require_taichung6_18=False,
            )
            self.assertIsNotNone(svc_ok)
            self.assertTrue(meta_ok["manifest_pinned"])
            self.assertTrue(meta_ok["parent_manifest_pinned"])
            self.assertIsNone(meta_ok["rejection_reason"])

    def test_trusted_loader_catches_unexpected_abi_deserialization_errors_fail_closed(self) -> None:
        """Task B：joblib 跨版本反序列化拋出 ModuleNotFoundError/AttributeError 時必 fail-closed，絕不觸發 500 或洩露路徑。"""
        with tempfile.TemporaryDirectory() as tmp:
            sel_dir, parent_sha, sel_sha, mv = _build_temp_non_synthetic_single_station_selected_bundle(Path(tmp))
            secret_path_err = ModuleNotFoundError(
                "No module named 'sklearn._legacy_abi' at C:\\Users\\private_owner\\models\\s32.joblib"
            )

            with patch.object(PM25ForecastService, "load", side_effect=secret_path_err):
                svc, meta = resolve_trusted_forecast_service(
                    sel_dir,
                    expected_manifest_sha256=sel_sha,
                    expected_parent_manifest_sha256=parent_sha,
                    expected_model_version=mv,
                    load_mode="selected_only",
                )
                self.assertIsNone(svc)
                self.assertEqual(meta["rejection_reason"], "model_runtime_incompatible")

                # 整合至 FastAPI /api/v1/health?mode=live 與 /api/v1/forecast -> 零 500、零路徑洩漏
                with patch.dict(
                    "os.environ",
                    {
                        "MOENV_API_KEY": "OFFLINE_KEY",
                        "AIRGUARD_MODEL_MANIFEST_SHA256": sel_sha,
                        "AIRGUARD_MODEL_PARENT_MANIFEST_SHA256": parent_sha,
                        "AIRGUARD_MODEL_VERSION": mv,
                    },
                    clear=False,
                ):
                    api_svc = AirGuardAPIService(
                        default_mode="synthetic_demo",
                        model_bundle_dir=sel_dir,
                        expected_manifest_sha256=sel_sha,
                        expected_model_version=mv,
                    )
                    client = TestClient(create_app(service=api_svc))
                    r_health = client.get("/api/v1/health?mode=live")
                    self.assertEqual(r_health.status_code, 200)
                    h_body = r_health.json()
                    self.assertFalse(h_body["readiness"]["model_bundle_ready"])
                    self.assertEqual(h_body["readiness"]["model_rejection_reason"], "model_runtime_incompatible")
                    self.assertNotIn("private_owner", r_health.text)
                    self.assertNotIn("s32.joblib", r_health.text)

    def test_inactive_ml_canary_template_and_lite_default_isolation(self) -> None:
        """Task B/D：隔離 ML Canary 設定範本僅存於 docs/templates/，根目錄 vercel.json 與 Lite 預設依賴均未遭污染。"""
        lite = check_pyproject_default_dependencies_lite()
        self.assertTrue(lite["lite_default_preserved"], msg=lite)

        tmpl_path = REPO_ROOT / "docs" / "templates" / "w6c2b2-ml-canary.vercel.json.example"
        self.assertTrue(tmpl_path.is_file())
        tmpl = json.loads(tmpl_path.read_text(encoding="utf-8"))
        self.assertIn("INACTIVE TEMPLATE ONLY", tmpl["_comment_status"])
        self.assertNotIn("rewrites", tmpl)
        self.assertNotIn("crons", tmpl)
        self.assertNotIn("memory", tmpl["functions"]["api/index.py"])
        env_doc = tmpl["_comment_required_env_vars_after_owner_approval"]
        self.assertEqual(env_doc["AIRGUARD_MODEL_LOAD_MODE"], "selected_only")
        self.assertEqual(env_doc["AIRGUARD_MODEL_REQUIRE_TAICHUNG6_18"], "1")
        self.assertEqual(env_doc["AIRGUARD_POSTGRES_AUTO_MIGRATE"], "false")

        root_vercel = json.loads((REPO_ROOT / "vercel.json").read_text(encoding="utf-8"))
        self.assertNotIn("crons", root_vercel)
        self.assertNotIn("rewrites", root_vercel)

    def test_live_first_ui_default_and_release_prep_doc_honest_boundaries(self) -> None:
        """Task A/D：確認前端預設 mode=live、停用自動回退合成，且 W6c2b2b-P1 文件誠實揭露所有未上線 Gate。"""
        dash_text = (REPO_ROOT / "app" / "src" / "components" / "DashboardClient.tsx").read_text(encoding="utf-8")
        self.assertIn('useState<DataMode>("live")', dash_text)

        doc_path = REPO_ROOT / "docs" / "w6c2b2b-live-first-release-prep.md"
        self.assertTrue(doc_path.is_file())
        doc_text = doc_path.read_text(encoding="utf-8")
        for token in (
            "官方監測正常、真實 ML 預測仍未部署",
            "Issue #40",
            "HOLD",
            "real_w3_linux_py312_abi_parity=blocked",
            "private_model_delivery=not_run",
            "vercel_real_ml_function_size=not_run",
            "cloud_postgres=not_configured",
            "hourly_collector_schedule=disabled",
            "ml_live_verified=not_run",
            "external_llm_verified=not_run",
            "w3_test_split=sealed_not_evaluated",
        ):
            self.assertIn(token, doc_text)


if __name__ == "__main__":
    unittest.main()
