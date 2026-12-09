"""W6a｜雲端煙霧驗收腳本（scripts/w6a_cloud_smoke.py）與手動 workflow 離線回歸測試（零外網請求）。"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from unittest.mock import patch

from fastapi.testclient import TestClient

from airguard.api import AirGuardAPIService, create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
SMOKE_SCRIPT_PATH = REPO_ROOT / "scripts" / "w6a_cloud_smoke.py"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "w6a-cloud-smoke.yml"


def _load_smoke_module():
    spec = importlib.util.spec_from_file_location("w6a_cloud_smoke_test_mod", SMOKE_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class W6aCloudSmokeOfflineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.smoke = _load_smoke_module()

    def _build_local_fastapi_requester(self):
        with patch.dict(
            "os.environ",
            {"MOENV_API_KEY": "", "AIRGUARD_MODEL_BUNDLE_DIR": "", "AIRGUARD_LLM_API_KEY": ""},
            clear=False,
        ):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                model_bundle_dir=Path("nonexistent_test_models_dir"),
                env_file=Path("nonexistent_test.env"),
            )
            # 強制模擬 W6a 雲端未掛載本機模型封包與未設定 MOENV_API_KEY 之環境（不依賴開發者本機 models/ 目錄）
            svc._model_bundle_dir = None
            svc._bundle_checked = True
            svc._forecast_service = None
        api = create_app(service=svc, rate_limit_per_min=200)
        client = TestClient(api)
        smoke = self.smoke

        def requester(
            method: str,
            url: str,
            payload: Mapping[str, Any] | None,
            _timeout: float,
        ):
            # 剝除 https://host 前綴，交給本機 TestClient 執行純離線驗證
            path_and_query = url.split("://", 1)[1].split("/", 1)[1]
            path_and_query = "/" + path_and_query
            with patch.dict(
                "os.environ",
                {"MOENV_API_KEY": "", "AIRGUARD_LLM_API_KEY": ""},
                clear=False,
            ):
                if method == "GET":
                    r = client.get(path_and_query)
                else:
                    r = client.post(path_and_query, json=dict(payload or {}))
            return smoke.HttpResponseData(
                status_code=r.status_code,
                headers={k.lower(): v for k, v in r.headers.items()},
                body_text=r.text,
                elapsed_ms=5.0,
            )

        return requester

    def test_validate_base_url_enforces_public_https_and_rejects_local_private_or_credentials(self):
        self.assertEqual(
            self.smoke.validate_base_url("https://air-guard-ai-mu.vercel.app///"),
            "https://air-guard-ai-mu.vercel.app",
        )
        invalid_urls = [
            "",
            "http://air-guard-ai-mu.vercel.app",
            "https://localhost:3000",
            "https://127.0.0.1:8000",
            "https://10.0.0.5",
            "https://192.168.1.10",
            "https://172.16.0.2",
            "https://service.internal",
            "https://user:pass@air-guard-ai-mu.vercel.app",
            "https://air-guard-ai-mu.vercel.app?token=abc",
            "https://air-guard-ai-mu.vercel.app#frag",
        ]
        for bad in invalid_urls:
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    self.smoke.validate_base_url(bad)

    def test_full_12_cases_pass_against_offline_fastapi_app_and_render_markdown(self):
        report = self.smoke.run_w6a_cloud_smoke(
            base_url="https://air-guard-ai-mu.vercel.app",
            requester=self._build_local_fastapi_requester(),
            commit_sha="2fc13417cc1f9fdc5860f57f8cb294eb9eeb37d0",
            now_utc=datetime(2026, 12, 9, 6, 30, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(report["overall_outcome"], "passed", msg=json.dumps(report, ensure_ascii=False))
        self.assertEqual(report["summary"], {"total": 12, "passed": 12, "failed": 0, "blocked": 0})
        case_ids = [c["case_id"] for c in report["cases"]]
        for must_have in (
            "GET_HEALTH_DEMO",
            "GET_HEALTH_LIVE_DEGRADED",
            "GET_STATIONS_DEMO",
            "GET_AQI_DEMO",
            "GET_HISTORY_DEMO",
            "POST_FORECAST_DEMO",
            "POST_ACTIVITY_1H_DEMO",
            "POST_ACTIVITY_2H_PARTIAL_DEMO",
            "POST_AGENT_QUERY_DEMO",
            "NEG_FORECAST_OUT_OF_HORIZON",
            "NEG_ACTIVITY_MISSING_MODEL",
            "NEG_LIVE_AQI_DEGRADED",
        ):
            self.assertIn(must_have, case_ids)

        md = self.smoke.render_markdown_report(report)
        self.assertIn("2026-12-09T06:30:00+00:00", md)
        self.assertIn("2026-12-09T14:30:00+08:00", md)
        self.assertIn("POST_AGENT_QUERY_DEMO", md)
        self.assertIn("非即時監測", md)

    def test_deployment_protection_401_403_302_and_sso_html_classified_as_blocked_not_passed(self):
        smoke = self.smoke
        blocked_responses = [
            smoke.HttpResponseData(status_code=401, headers={}, body_text="Unauthorized", elapsed_ms=10.0),
            smoke.HttpResponseData(status_code=403, headers={}, body_text="Forbidden", elapsed_ms=10.0),
            smoke.HttpResponseData(
                status_code=302,
                headers={"location": "https://vercel.com/login?next=%2Fapi%2Fv1%2Fhealth"},
                body_text="",
                elapsed_ms=10.0,
            ),
            smoke.HttpResponseData(
                status_code=200,
                headers={"content-type": "text/html; charset=utf-8"},
                body_text="<html><title>Vercel Authentication</title><body>Authenticate to continue</body></html>",
                elapsed_ms=10.0,
            ),
        ]
        for fake_resp in blocked_responses:
            with self.subTest(status=fake_resp.status_code):
                report = smoke.run_w6a_cloud_smoke(
                    base_url="https://air-guard-ai-mu.vercel.app",
                    requester=lambda *_args, _r=fake_resp: _r,
                )
                self.assertEqual(report["overall_outcome"], "blocked")
                self.assertEqual(report["summary"]["blocked"], 12)
                self.assertEqual(report["summary"]["passed"], 0)

        # CLI 遇到 blocked 必須回傳退出碼 2（絕不為 0）
        with patch.object(smoke, "default_http_requester", return_value=blocked_responses[0]):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = smoke.main(["--base-url", "https://air-guard-ai-mu.vercel.app", "--format", "json"])
            self.assertEqual(rc, 2)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["overall_outcome"], "blocked")

    def test_contract_violation_and_secret_leak_fail_with_exit_code_1(self):
        smoke = self.smoke
        leaky_resp = smoke.HttpResponseData(
            status_code=200,
            headers={"cache-control": "public, max-age=60"},
            body_text=json.dumps(
                {
                    "status": "ok",
                    "data_mode": "synthetic_demo",
                    "is_synthetic": True,
                    "trace_id": "t-1",
                    "leak": "sk-supersecretkeyvalue123456",
                }
            ),
            elapsed_ms=5.0,
        )
        with tempfile.TemporaryDirectory() as tmp:
            json_out = Path(tmp) / "out.json"
            md_out = Path(tmp) / "out.md"
            with patch.object(smoke, "default_http_requester", return_value=leaky_resp):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = smoke.main(
                        [
                            "--base-url",
                            "https://air-guard-ai-mu.vercel.app",
                            "--json-out",
                            str(json_out),
                            "--md-out",
                            str(md_out),
                        ]
                    )
            self.assertEqual(rc, 1)
            saved = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertEqual(saved["overall_outcome"], "failed")
            joined_diag = "\n".join(d for c in saved["cases"] for d in c["diagnostics"])
            self.assertIn("Cache-Control: no-store", joined_diag)
            self.assertIn("疑似密鑰", joined_diag)
            self.assertTrue(md_out.is_file())

    def test_302_sso_redirect_sanitizes_location_tokens_credentials_query_and_fragment(self):
        smoke = self.smoke
        sensitive_location = (
            "https://sso_user:SUPER_SECRET_PASS_999@vercel.com/login"
            "?token=SECRET_TEST_TOKEN_987654&next=%2Fapi%2Fv1%2Fhealth#frag_secret_123"
        )
        self.assertEqual(smoke.sanitize_redirect_location(sensitive_location), "https://vercel.com/login")
        self.assertEqual(
            smoke.sanitize_redirect_location("/sso/callback?code=SECRET_CODE_123#hash"),
            "/sso/callback",
        )
        self.assertEqual(
            smoke.sanitize_redirect_location("https://vercel.com/auth/sk-secretleaktoken123456"),
            "redirect_suppressed",
        )
        self.assertEqual(smoke.sanitize_redirect_location("javascript:alert(1)"), "redirect_suppressed")
        self.assertEqual(smoke.sanitize_redirect_location(""), "redirect_suppressed")

        fake_302 = smoke.HttpResponseData(
            status_code=302,
            headers={"location": sensitive_location, "cache-control": "no-store"},
            body_text="",
            elapsed_ms=8.0,
        )
        with tempfile.TemporaryDirectory() as tmp:
            json_out = Path(tmp) / "blocked.json"
            md_out = Path(tmp) / "blocked.md"
            with patch.object(smoke, "default_http_requester", return_value=fake_302):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = smoke.main(
                        [
                            "--base-url",
                            "https://air-guard-ai-mu.vercel.app",
                            "--json-out",
                            str(json_out),
                            "--md-out",
                            str(md_out),
                            "--format",
                            "markdown",
                        ]
                    )
            self.assertEqual(rc, 2)
            stdout_text = buf.getvalue()
            json_text = json_out.read_text(encoding="utf-8")
            md_text = md_out.read_text(encoding="utf-8")
            parsed = json.loads(json_text)
            self.assertEqual(parsed["overall_outcome"], "blocked")
            self.assertEqual(parsed["summary"]["blocked"], 12)

            for artifact_name, content in (("stdout", stdout_text), ("json", json_text), ("markdown", md_text)):
                for forbidden in (
                    "SECRET_TEST_TOKEN_987654",
                    "SUPER_SECRET_PASS_999",
                    "sso_user",
                    "next=",
                    "frag_secret_123",
                ):
                    self.assertNotIn(forbidden, content, msg=f"{artifact_name} 不可洩漏重導向敏感字樣：{forbidden}")
                self.assertIn("https://vercel.com/login", content)

    def test_readme_w6a_deployment_status_consistency(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        # README 已發布 W6a Live Demo 網址，不得殘留矛盾的 deployment=not_run
        self.assertIn("https://air-guard-ai-mu.vercel.app/", readme)
        self.assertNotIn("deployment=not_run", readme)
        # W6b2 上線後，Live MOENV 已具備真正 Production 6/6 驗收證據；
        # 不可保留過期 not_run，也不可混淆仍未上線的 W3 Live 模型。
        self.assertIn("live_moenv_verified=passed", readme)
        self.assertNotIn("live_moenv_verified=not_run", readme)
        self.assertIn("actions/runs/48260623830", readme)
        self.assertIn("actions/runs/48261195869", readme)
        self.assertIn("ml_live_verified=not_run", readme)
        self.assertIn("2026-12-01 14:00 TST", readme)

    def test_manual_workflow_is_workflow_dispatch_only_and_uses_no_secrets(self):
        self.assertTrue(WORKFLOW_PATH.is_file(), "缺少 .github/workflows/w6a-cloud-smoke.yml")
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", text)
        self.assertNotIn("pull_request:", text)
        self.assertNotIn("push:", text)
        self.assertNotIn("schedule:", text)
        self.assertNotIn("secrets.", text)
        self.assertIn("scripts/w6a_cloud_smoke.py", text)


if __name__ == "__main__":
    unittest.main()
