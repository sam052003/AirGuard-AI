"""W6｜Vercel Python Runtime 部署入口、延遲 ML 載入與組態回歸測試（全離線，無需外部金鑰）。"""
from __future__ import annotations

import importlib.util
import json
import os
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
VERCEL_ENTRYPOINT = REPO_ROOT / "api" / "index.py"
VERCEL_JSON_PATH = REPO_ROOT / "vercel.json"
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"

EXPECTED_SEVEN_ROUTES = (
    "/api/v1/health",
    "/api/v1/stations",
    "/api/v1/aqi",
    "/api/v1/history",
    "/api/v1/forecast",
    "/api/v1/activity/estimate",
    "/api/v1/agent/query",
)


def _load_vercel_entrypoint_module():
    spec = importlib.util.spec_from_file_location("airguard_vercel_index_test", VERCEL_ENTRYPOINT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class VercelDeploymentTests(unittest.TestCase):
    def test_vercel_entrypoint_exports_fastapi_app_and_serves_all_seven_synthetic_endpoints(self):
        self.assertTrue(VERCEL_ENTRYPOINT.is_file(), "缺少 api/index.py Vercel FastAPI 入口")
        mod = _load_vercel_entrypoint_module()
        self.assertTrue(hasattr(mod, "app"))
        self.assertIsInstance(mod.app, FastAPI)

        openapi_paths = mod.app.openapi().get("paths", {})
        for route in EXPECTED_SEVEN_ROUTES:
            self.assertIn(route, openapi_paths)

        client = TestClient(mod.app)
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

    def test_vercel_json_and_pyproject_configuration_valid_and_prunes_non_api_assets(self):
        self.assertTrue(VERCEL_JSON_PATH.is_file(), "缺少根目錄 vercel.json")
        cfg = json.loads(VERCEL_JSON_PATH.read_text(encoding="utf-8"))

        fn_cfg = cfg.get("functions", {}).get("api/index.py")
        self.assertIsInstance(fn_cfg, dict)
        self.assertGreaterEqual(fn_cfg["maxDuration"], 10)
        self.assertLessEqual(fn_cfg["maxDuration"], 300)
        self.assertGreaterEqual(fn_cfg["memory"], 512)
        self.assertLessEqual(fn_cfg["memory"], 2048)

        exclude_pattern = str(fn_cfg.get("excludeFiles") or "")
        for must_exclude in ("app/**", "docs/**", "tests/**", "experiments/**", "data/**", "models/**"):
            self.assertIn(must_exclude, exclude_pattern)

        rewrites = cfg.get("rewrites", [])
        self.assertTrue(
            any(
                r.get("source") == "/api/v1/(.*)" and r.get("destination") == "/api/index.py"
                for r in rewrites
            )
        )

        pyproject = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
        self.assertEqual(pyproject.get("tool", {}).get("vercel", {}).get("entrypoint"), "api/index.py")

    def test_cold_start_import_does_not_eagerly_import_heavy_ml_packages(self):
        # 驗證冷啟動載入 api/index.py（synthetic_demo 且未掛載模型封包）不載入重型 ML 套件，降低 Vercel 冷啟動時間與記憶體
        probe_code = (
            "import importlib.util, json, sys\n"
            f"spec = importlib.util.spec_from_file_location('vercel_entry', r'{VERCEL_ENTRYPOINT}')\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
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


if __name__ == "__main__":
    unittest.main()
