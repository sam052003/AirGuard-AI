"""W6｜Vercel Python Runtime 部署入口、延遲 ML 載入與組態回歸測試（全離線，無需外部金鑰）。

注意：本檔驗證的是本機 ASGI 入口契約（`module:variable` 解析、FastAPI 路由、`vercel.json`
Fluid Compute 相容性與冷啟動延遲載入），**不等同**已執行實際 Vercel 雲端建置（雲端驗證維持 `not_run`）。
"""
from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from airguard.agent import LiveW1W3ToolProvider
from airguard.api import AirGuardAPIService, create_app
from airguard.moenv import UTC

REPO_ROOT = Path(__file__).resolve().parents[1]
VERCEL_ENTRYPOINT_FILE = REPO_ROOT / "api" / "index.py"
VERCEL_JSON_PATH = REPO_ROOT / "vercel.json"
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"
MODULE_VARIABLE_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$"
)

EXPECTED_SEVEN_ROUTES = (
    "/api/v1/health",
    "/api/v1/stations",
    "/api/v1/aqi",
    "/api/v1/history",
    "/api/v1/forecast",
    "/api/v1/activity/estimate",
    "/api/v1/agent/query",
)


def _resolve_vercel_entrypoint() -> tuple[str, object, FastAPI]:
    """依 Vercel 官方 `module:variable` 格式解析 `[tool.vercel].entrypoint` 並回傳 `(spec, module, app)`。"""
    pyproject = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    entrypoint = str(pyproject.get("tool", {}).get("vercel", {}).get("entrypoint") or "")
    if not MODULE_VARIABLE_RE.match(entrypoint):
        raise AssertionError(
            f"[tool.vercel].entrypoint 必須符合官方 module:variable 格式，不得使用檔案路徑：{entrypoint!r}"
        )
    module_name, var_name = entrypoint.split(":", 1)
    repo_str = str(REPO_ROOT)
    if repo_str not in sys.path:
        sys.path.insert(0, repo_str)
    module = importlib.import_module(module_name)
    asgi_app = getattr(module, var_name)
    if not isinstance(asgi_app, FastAPI):
        raise AssertionError(f"{entrypoint} 解析結果非 FastAPI 實例：{type(asgi_app)!r}")
    return entrypoint, module, asgi_app


class VercelDeploymentTests(unittest.TestCase):
    def test_pyproject_vercel_entrypoint_uses_official_module_variable_contract(self):
        """驗證 `[tool.vercel].entrypoint` 嚴格採官方 `module:variable` 格式且可於倉庫根目錄正確匯入。"""
        self.assertTrue(VERCEL_ENTRYPOINT_FILE.is_file(), "缺少 api/index.py Vercel FastAPI 入口")
        entrypoint, module, asgi_app = _resolve_vercel_entrypoint()

        self.assertEqual(entrypoint, "api.index:app")
        self.assertNotIn("/", entrypoint)
        self.assertFalse(entrypoint.endswith(".py"))
        self.assertEqual(Path(str(getattr(module, "__file__", ""))).resolve(), VERCEL_ENTRYPOINT_FILE.resolve())

        openapi_paths = asgi_app.openapi().get("paths", {})
        for route in EXPECTED_SEVEN_ROUTES:
            self.assertIn(route, openapi_paths)

    def test_vercel_entrypoint_serves_all_seven_synthetic_endpoints_without_secret_leakage(self):
        _, _, asgi_app = _resolve_vercel_entrypoint()
        client = TestClient(asgi_app)
        with patch.dict(
            os.environ,
            {
                "MOENV_API_KEY": "VERCEL_TEST_SECRET_MOENV_KEY",
                "AIRGUARD_LLM_API_KEY": "sk-vercel-test-secret-llm",
            },
            clear=False,
        ):
            r_health = client.get("/api/v1/health?mode=synthetic_demo")
            self.assertEqual(r_health.status_code, 200)
            self.assertEqual(r_health.headers.get("cache-control"), "no-store")
            self.assertEqual(r_health.headers.get("x-airguard-api-version"), "0.3")
            self.assertTrue(r_health.headers.get("x-airguard-trace-id"))
            self.assertTrue(r_health.json()["is_synthetic"])

            r_stations = client.get("/api/v1/stations?county=臺中市&mode=synthetic_demo")
            self.assertEqual(r_stations.status_code, 200)
            self.assertEqual(len(r_stations.json()["stations"]), 6)

            r_aqi = client.get("/api/v1/aqi?station_id=32&population_group=general&mode=synthetic_demo")
            self.assertEqual(r_aqi.status_code, 200)
            self.assertTrue(r_aqi.json()["is_synthetic"])

            r_hist = client.get("/api/v1/history?station_id=32&hours=24&mode=synthetic_demo")
            self.assertEqual(r_hist.status_code, 200)
            self.assertTrue(r_hist.json()["is_synthetic"])

            r_fc = client.post(
                "/api/v1/forecast",
                json={"station_id": "32", "horizons": [1, 3, 6], "mode": "synthetic_demo"},
            )
            self.assertEqual(r_fc.status_code, 200)
            self.assertEqual(len(r_fc.json()["forecasts"]), 3)

            r_act = client.post(
                "/api/v1/activity/estimate",
                json={
                    "station_id": "32",
                    "activity_type": "jogging",
                    "population_group": "general",
                    "candidate_horizons": [1, 3],
                    "duration_hours": 1.0,
                    "mode": "synthetic_demo",
                },
            )
            self.assertEqual(r_act.status_code, 200)
            self.assertFalse(r_act.json()["exposure_estimate"]["is_personal_inhaled_dose"])

            r_agent = client.post(
                "/api/v1/agent/query",
                json={
                    "query_text": "現在西屯站適合慢跑嗎？",
                    "station_id": "32",
                    "population_group": "general",
                    "mode": "synthetic_demo",
                },
            )
            self.assertEqual(r_agent.status_code, 200)
            self.assertEqual(r_agent.json()["planner_mode"], "rule_only")
            self.assertTrue(r_agent.json()["verification"]["passed"])

            combined = "\n".join(
                resp.text for resp in (r_health, r_stations, r_aqi, r_hist, r_fc, r_act, r_agent)
            )
            self.assertNotIn("VERCEL_TEST_SECRET_MOENV_KEY", combined)
            self.assertNotIn("sk-vercel-test-secret-llm", combined)

    def test_vercel_json_is_fluid_compute_compatible_and_prunes_non_api_assets(self):
        self.assertTrue(VERCEL_JSON_PATH.is_file(), "缺少根目錄 vercel.json")
        cfg = json.loads(VERCEL_JSON_PATH.read_text(encoding="utf-8"))

        fn_cfg = cfg.get("functions", {}).get("api/index.py")
        self.assertIsInstance(fn_cfg, dict)
        # Vercel Fluid Compute 禁止於 vercel.json 設定 function.memory（改由 Dashboard Settings → Functions 管理）
        self.assertNotIn("memory", fn_cfg)
        self.assertGreaterEqual(fn_cfg["maxDuration"], 10)
        self.assertLessEqual(fn_cfg["maxDuration"], 300)

        exclude_pattern = str(fn_cfg.get("excludeFiles") or "")
        for must_exclude in ("app/**", "docs/**", "tests/**", "scripts/**", "experiments/**", "data/**", "models/**"):
            self.assertIn(must_exclude, exclude_pattern)

        # Vercel FastAPI Backend Framework 採原生 ASGI 路由；禁止以內部 rewrite 將 /api/v1/* 改寫至 /api/index.py（否則線上全部 404）
        rewrites = cfg.get("rewrites") or []
        self.assertEqual(rewrites, [])

        # 正式後端 CPU-only ML + PostgreSQL Reader 封裝契約：
        # 1) 嚴禁任何 nvidia-*、pynacl 或未設 Linux 排除條件之 GPU 版 xgboost（避免再觸發 500 MB LAMBDA_SIZE_EXCEEDED）；
        # 2) Linux 強制使用已於 Vercel Py3.12 實測 47.10 MiB artifact / 0 MiB CUDA 之 xgboost-cpu；
        # 3) 保留 optional-dependencies.ml 與 ml-cpu 向後相容，並於 api.index 冷啟動維持延遲載入。
        pyproject = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
        core_deps = [str(d).lower().replace("_", "-") for d in pyproject.get("project", {}).get("dependencies", [])]
        ml_deps = [str(d).lower().replace("_", "-") for d in pyproject.get("project", {}).get("optional-dependencies", {}).get("ml", [])]
        self.assertFalse(any("nvidia-" in d for d in core_deps), "正式依賴嚴禁包含任何 nvidia-* GPU 套件")
        self.assertFalse(any("pynacl" in d for d in core_deps), "正式依賴嚴禁包含本機 G3 設定用 PyNaCl")
        self.assertTrue(
            any("xgboost-cpu" in d and "platform-system == 'linux'" in d for d in core_deps),
            "正式依賴於 Linux 必須明確使用 xgboost-cpu（避免拉取 nvidia-nccl-cu12）",
        )
        for dep in core_deps:
            if dep.startswith("xgboost") and not dep.startswith("xgboost-cpu"):
                self.assertIn(
                    "platform-system != 'linux'",
                    dep,
                    f"非 CPU 版 xgboost 必須排除 Linux 平台：{dep}",
                )
        for required_cpu in ("psycopg[binary]", "numpy", "scipy", "scikit-learn", "joblib", "threadpoolctl"):
            self.assertTrue(
                any(d.startswith(required_cpu) for d in core_deps),
                f"正式依賴應包含已驗證之 CPU-only ML / Postgres 套件：{required_cpu}",
            )
        for heavy in ("xgboost", "scipy", "scikit-learn", "numpy", "joblib"):
            self.assertTrue(any(d.startswith(heavy) for d in ml_deps), f"optional-dependencies.ml 應保留 W3 套件：{heavy}")

    def test_vercel_native_fastapi_routing_never_rewrites_api_v1_to_index_py(self):
        """回歸防護（Issue #21）：驗證 vercel.json 不含會改壞 FastAPI 路徑的 rewrite，且原生 ASGI 路由正確服務 /openapi.json、/docs 與 /api/v1/*。"""
        cfg = json.loads(VERCEL_JSON_PATH.read_text(encoding="utf-8"))
        for rule in cfg.get("rewrites") or []:
            src = str(rule.get("source") or "")
            dst = str(rule.get("destination") or "")
            self.assertNotIn("/api/index.py", dst)
            self.assertFalse(dst.endswith(".py"), f"不可將 FastAPI 路由改寫至 Python 檔案路徑：{rule!r}")
            self.assertFalse(src.startswith("/api/v1"), f"不可攔截改寫 FastAPI 原生 /api/v1/* 路徑：{rule!r}")

        _, _, asgi_app = _resolve_vercel_entrypoint()
        client = TestClient(asgi_app)

        # /openapi.json 與 /docs 由 FastAPI 原生提供 200
        r_openapi = client.get("/openapi.json")
        self.assertEqual(r_openapi.status_code, 200)
        openapi_paths = r_openapi.json().get("paths", {})
        for route in EXPECTED_SEVEN_ROUTES:
            self.assertIn(route, openapi_paths)

        r_docs = client.get("/docs")
        self.assertEqual(r_docs.status_code, 200)

        # 重現根因證據：FastAPI 並無 /api/index.py 路由，因此若被 Vercel rewrite 成 /api/index.py 必回 404
        r_index_py = client.get("/api/index.py")
        self.assertEqual(r_index_py.status_code, 404)

        # 原生 /api/v1/* 路徑保持 200（此為本機 ASGI 契約驗證，真實雲端 200 仍須部署後實測）
        r_health = client.get("/api/v1/health?mode=synthetic_demo")
        self.assertEqual(r_health.status_code, 200)
        self.assertTrue(r_health.json()["is_synthetic"])

    def test_cold_start_import_does_not_eagerly_import_heavy_ml_packages(self):
        # 驗證獨立子行程以官方 module:variable（api.index:app）冷啟動時不預載重型 ML 套件，降低冷啟動延遲與記憶體
        probe_code = (
            "import importlib, json, sys\n"
            f"sys.path.insert(0, r'{REPO_ROOT}')\n"
            "mod = importlib.import_module('api.index')\n"
            "heavy = [m for m in ('airguard.ml', 'numpy', 'scipy', 'sklearn', 'xgboost') if m in sys.modules]\n"
            "print(json.dumps({'heavy_loaded': heavy, 'has_app': hasattr(mod, 'app')}))\n"
        )
        env = dict(os.environ)
        env["AIRGUARD_DATA_MODE"] = "synthetic_demo"
        env["AIRGUARD_MODEL_BUNDLE_DIR"] = str(REPO_ROOT / "nonexistent_models_dir_for_cold_start_test")
        proc = subprocess.run(
            [sys.executable, "-c", probe_code],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(result["has_app"])
        self.assertEqual(result["heavy_loaded"], [])

    def test_missing_ml_runtime_degrades_live_forecast_safely_while_synthetic_demo_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp)
            (bundle_dir / "bundle_manifest.json").write_text("{}", encoding="utf-8")

            with patch.dict(sys.modules, {"airguard.ml": None}):
                svc = AirGuardAPIService(
                    default_mode="synthetic_demo",
                    model_bundle_dir=bundle_dir,
                    env_file=Path("nonexistent_test.env"),
                )
                api = create_app(service=svc, rate_limit_per_min=100)
                client = TestClient(api)

                # Synthetic Demo 全功能照常運作
                r_demo_fc = client.post(
                    "/api/v1/forecast",
                    json={"station_id": "32", "horizons": [1, 3, 6], "mode": "synthetic_demo"},
                )
                self.assertEqual(r_demo_fc.status_code, 200)
                self.assertTrue(r_demo_fc.json()["is_synthetic"])

                # Live health 誠實回報 model_bundle_ready=False 且說明 ML 套件未安裝
                r_live_health = client.get("/api/v1/health?mode=live")
                self.assertEqual(r_live_health.status_code, 200)
                live_body = r_live_health.json()
                self.assertFalse(live_body["readiness"]["model_bundle_ready"])
                self.assertTrue(
                    any("ML 推論套件" in note for note in live_body["readiness"]["notes"])
                )

                # LiveW1W3ToolProvider 直接呼叫 run_pm25_forecast 時回傳 unavailable + ml_runtime_not_installed
                provider = LiveW1W3ToolProvider(
                    model_bundle_dir=bundle_dir,
                    env_file=Path("nonexistent_test.env"),
                )
                fc_res = provider.run_pm25_forecast(
                    station_id="32",
                    origin_at_utc=datetime(2026, 12, 1, 6, 0, tzinfo=UTC),
                    observations=[],
                    horizons=(1, 3, 6),
                )
                self.assertEqual(fc_res["status"], "unavailable")
                self.assertEqual(fc_res["reason"], "ml_runtime_not_installed")
                self.assertEqual(fc_res["forecasts"], [])

    def test_cors_allows_vercel_https_origin_and_strips_wildcard(self):
        svc = AirGuardAPIService(default_mode="synthetic_demo", env_file=Path("nonexistent_test.env"))
        with patch.dict(
            os.environ,
            {"AIRGUARD_CORS_ORIGINS": "https://air-guard-ai.vercel.app, * , https://preview.air-guard-ai.vercel.app"},
            clear=False,
        ):
            api = create_app(service=svc, rate_limit_per_min=100)
            client = TestClient(api)

            r_ok = client.get(
                "/api/v1/health?mode=synthetic_demo",
                headers={"Origin": "https://air-guard-ai.vercel.app"},
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.headers.get("access-control-allow-origin"), "https://air-guard-ai.vercel.app")

            r_blocked = client.get(
                "/api/v1/health?mode=synthetic_demo",
                headers={"Origin": "https://evil.example.com"},
            )
            self.assertEqual(r_blocked.status_code, 200)
            self.assertIsNone(r_blocked.headers.get("access-control-allow-origin"))

    def test_production_lite_rollback_when_model_delivery_disabled(self):
        """驗證正式後端將 AIRGUARD_MODEL_DELIVERY_SOURCE 設為 disabled 時，立即無痛回滾至 Lite 安全降級模式。"""
        with patch.dict(
            os.environ,
            {
                "AIRGUARD_MODEL_DELIVERY_SOURCE": "disabled",
                "AIRGUARD_CANARY_MODEL_SOURCE": "disabled",
                "AIRGUARD_MODEL_BUNDLE_DIR": str(REPO_ROOT / "nonexistent_rollback_models_dir"),
                "AIRGUARD_DATABASE_URL": "",
                "DATABASE_URL": "",
            },
            clear=False,
        ):
            svc = AirGuardAPIService(
                default_mode="live",
                model_bundle_dir=REPO_ROOT / "nonexistent_rollback_models_dir",
                env_file=Path("nonexistent_rollback.env"),
            )
            api = create_app(service=svc, rate_limit_per_min=100)
            client = TestClient(api)

            r_health = client.get("/api/v1/health?mode=live")
            self.assertEqual(r_health.status_code, 200)
            body = r_health.json()
            self.assertFalse(body["readiness"]["model_bundle_ready"])
            self.assertFalse(body["readiness"]["hourly_store_configured"])
            self.assertFalse(body["readiness"]["ml_runtime_ready"])
            self.assertFalse(body["readiness"]["ml_live_verified"])

            r_fc = client.post(
                "/api/v1/forecast",
                json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"},
            )
            self.assertEqual(r_fc.status_code, 503)
            self.assertFalse(r_fc.json()["is_synthetic"])

            r_demo = client.post(
                "/api/v1/forecast",
                json={"station_id": "32", "horizons": [1, 3, 6], "mode": "synthetic_demo"},
            )
            self.assertEqual(r_demo.status_code, 200)
            self.assertTrue(r_demo.json()["is_synthetic"])

    def test_production_ml_dependencies_exact_pinned_to_verified_canary_and_lockfile(self):
        """防版本漂移回歸（防止 Vercel 無 lockfile 建置漂移至 scikit-learn 1.10 / xgboost-cpu 3.5 造成 model_runtime_incompatible）：
        根目錄 pyproject.toml [project].dependencies 所有正式依賴必須使用精確 `==` 鎖版，且與已驗證 Canary 基準完全一致。
        """
        pyproject = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
        canary_pyproject = tomllib.loads((REPO_ROOT / "canary" / "pyproject.toml").read_text(encoding="utf-8"))

        root_deps = [str(d).strip() for d in pyproject.get("project", {}).get("dependencies", [])]
        canary_deps = [str(d).strip() for d in canary_pyproject.get("project", {}).get("dependencies", [])]

        # 1) 所有正式根目錄依賴均須採精確 `==` 鎖定，禁止開放範圍 `>=` / `~=` / `<`（避免 Vercel 漂移）
        for spec in root_deps:
            base = spec.split(";", 1)[0].strip()
            self.assertIn("==", base, f"正式 Production 依賴必須精確鎖版（==），禁止開放範圍：{spec!r}")
            self.assertNotIn(">=", base, f"禁止開放下界（>=）：{spec!r}")
            self.assertNotIn("~=", base, f"禁止模糊版本（~=）：{spec!r}")

        # 2) 精確核對與已驗證 Canary Linux Python 3.12 基準一致之關鍵 ML / DB 版本
        required_exact_specs = (
            "scikit-learn==1.7.2",
            "joblib==1.5.3",
            "threadpoolctl==3.8.0",
            "psycopg[binary]==3.3.6",
            "numpy==2.4.4; python_version >= '3.11'",
            "scipy==1.17.1; python_version >= '3.11'",
            "xgboost-cpu==3.2.0; platform_system == 'Linux'",
            "xgboost==3.2.0; platform_system != 'Linux'",
        )
        for req_spec in required_exact_specs:
            self.assertIn(req_spec, root_deps, f"根目錄 pyproject.toml 缺少已驗證精確鎖版：{req_spec!r}")

        # 3) 交叉驗證 Canary 基準亦使用相同之 scikit-learn / xgboost-cpu / numpy / scipy / joblib / psycopg 版本
        for shared_pin in (
            "scikit-learn==1.7.2",
            "joblib==1.5.3",
            "threadpoolctl==3.8.0",
            "psycopg[binary]==3.3.6",
            "numpy==2.4.4",
            "scipy==1.17.1",
            "xgboost-cpu==3.2.0; platform_system == 'Linux'",
            "xgboost==3.2.0; platform_system != 'Linux'",
        ):
            self.assertIn(shared_pin, canary_deps, f"Canary 基準應包含對應版本：{shared_pin!r}")


if __name__ == "__main__":
    unittest.main()
