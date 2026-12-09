"""W6b1｜Live MOENV 雲端接入準備、W6b 驗收腳本與 Synthetic/ML 隔離離線回歸測試（零外網、零真實金鑰）。"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping
from unittest.mock import patch

from fastapi.testclient import TestClient

from airguard.agent import LiveW1W3ToolProvider
from airguard.api import AirGuardAPIService, create_app
from airguard.moenv import UTC, FetchError, MOENVClient, parse_aqi
from urllib.error import HTTPError

REPO_ROOT = Path(__file__).resolve().parents[1]
W6A_SCRIPT_PATH = REPO_ROOT / "scripts" / "w6a_cloud_smoke.py"
W6B_SCRIPT_PATH = REPO_ROOT / "scripts" / "w6b_live_moenv_smoke.py"
W6B_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "w6b-live-moenv-smoke.yml"

FIXED_NOW_UTC = datetime(2026, 12, 9, 8, 0, 0, tzinfo=UTC)


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeMOENVClient:
    """純離線模擬 MOENVClient（涵蓋 AQX_P_07、AQX_P_432、AQX_P_13 與各類上游失效）。"""

    def __init__(
        self,
        *,
        stations_records: list[dict[str, Any]] | None = None,
        aqi_records: list[dict[str, Any]] | None = None,
        history_records: list[dict[str, Any]] | None = None,
        faults: Mapping[str, Exception] | None = None,
    ) -> None:
        self._stations = stations_records
        self._aqi = aqi_records
        self._history = history_records
        self._faults = dict(faults or {})
        self.timeout = 10.0

    def fetch(self, dataset: str, *, limit: int = 1000, timeout: float | None = None, **_kwargs: Any) -> dict[str, Any]:
        if dataset in self._faults:
            raise self._faults[dataset]
        if dataset == "AQX_P_07":
            return {"records": list(self._stations or [])}
        if dataset == "AQX_P_432":
            return {"records": list(self._aqi or [])}
        raise AssertionError(f"Unexpected fetch dataset: {dataset}")

    def fetch_pages(
        self,
        dataset: str,
        *,
        limit: int = 500,
        max_pages: int = 1,
        station_id: str | None = None,
        item_eng_name: str | None = None,
        timeout: float | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        if dataset in self._faults:
            raise self._faults[dataset]
        return {
            "records": list(self._history or []),
            "provenance": {
                "source_id": dataset,
                "retrieved_at_utc": FIXED_NOW_UTC.isoformat(),
            },
        }


def _make_mock_live_records(*, aqi_pub_tst: str = "2026/12/09 15:00:00", include_history_gap: bool = False):
    stations = [
        {
            "siteid": "32",
            "sitename": "西屯",
            "county": "臺中市",
            "township": "西屯區",
            "sitetype": "一般站",
            "twd97lon": "120.616917",
            "twd97lat": "24.162197",
        },
        {
            "siteid": "30",
            "sitename": "大里",
            "county": "臺中市",
            "township": "大里區",
            "sitetype": "一般站",
            "twd97lon": "120.677689",
            "twd97lat": "24.099611",
        },
        {
            "siteid": "88",
            "sitename": "臺灣大道",
            "county": "臺中市",
            "township": "西區",
            "sitetype": "交通站",
            "twd97lon": "",
            "twd97lat": "",
        },
    ]
    aqi = [
        {
            "siteid": "32",
            "sitename": "西屯",
            "county": "臺中市",
            "aqi": "58",
            "pm2.5": "17.4",
            "pm2.5_avg": "16.2",
            "publishtime": aqi_pub_tst,
        }
    ]
    # AQX_P_13 官方為每日批次更新：模擬前一日（2026-12-08）24 小時逐時 PM2.5 寬表
    hist_row: dict[str, Any] = {
        "siteid": "32",
        "sitename": "西屯",
        "county": "臺中市",
        "itemengname": "PM2.5",
        "itemname": "細懸浮微粒",
        "itemunit": "μg/m3",
        "monitordate": "2026-12-08",
    }
    for hr in range(24):
        hist_row[f"monitorvalue{hr:02d}"] = "x" if (include_history_gap and hr == 10) else str(round(14.0 + hr * 0.3, 1))
    return stations, aqi, [hist_row]


class W6bLiveMoenvReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.w6a = _load_script_module("w6a_smoke_w6b_test", W6A_SCRIPT_PATH)
        cls.w6b = _load_script_module("w6b_live_smoke_test", W6B_SCRIPT_PATH)

    def _build_requester_for_app(self, app):
        client = TestClient(app)
        w6b = self.w6b

        def requester(method: str, url: str, payload: Mapping[str, Any] | None, _timeout: float):
            path_and_query = "/" + url.split("://", 1)[1].split("/", 1)[1]
            if method == "GET":
                r = client.get(path_and_query)
            else:
                r = client.post(path_and_query, json=dict(payload or {}))
            return w6b.HttpResponseData(
                status_code=r.status_code,
                headers={k.lower(): v for k, v in r.headers.items()},
                body_text=r.text,
                elapsed_ms=6.0,
            )

        return requester

    def test_parse_aqi_separates_aqi_observed_pm25_and_moving_avg_pm25_without_zero_fill(self):
        rows = parse_aqi(
            {
                "records": [
                    {
                        "siteid": "32",
                        "sitename": "西屯",
                        "county": "臺中市",
                        "aqi": "62",
                        "pm2.5": "19.1",
                        "pm2.5_avg": "18.4",
                        "publishtime": "2026/12/09 15:00:00",
                    },
                    {
                        "siteid": "30",
                        "sitename": "大里",
                        "county": "臺中市",
                        "aqi": "",
                        "pm2.5": "-",
                        "pm2.5_avg": "",
                        "publishtime": "2026/12/09 15:00:00",
                    },
                ]
            },
            fetched_at=FIXED_NOW_UTC,
        )
        self.assertEqual(rows[0]["official_aqi"], 62)
        self.assertEqual(rows[0]["observed_pm25_ug_m3"], 19.1)
        self.assertEqual(rows[0]["pm25_moving_avg_ug_m3"], 18.4)
        self.assertEqual(rows[0]["pm25_moving_avg_status"], "ok")
        self.assertIsNone(rows[1]["official_aqi"])
        self.assertIsNone(rows[1]["observed_pm25_ug_m3"])
        self.assertIsNone(rows[1]["pm25_moving_avg_ug_m3"])
        self.assertEqual(rows[1]["pm25_moving_avg_status"], "missing")

    def test_default_mode_stays_synthetic_demo_even_when_moenv_key_present_and_live_get_rate_limited(self):
        stations, aqi, history = _make_mock_live_records()
        fake_provider = LiveW1W3ToolProvider(
            client=_FakeMOENVClient(stations_records=stations, aqi_records=aqi, history_records=history),
            forecast_service=None,
        )
        with patch.dict(
            "os.environ",
            {
                "AIRGUARD_DATA_MODE": "synthetic_demo",
                "MOENV_API_KEY": "TEST_SECRET_MOENV_NEVER_LEAK_777",
                "AIRGUARD_LLM_API_KEY": "",
            },
            clear=False,
        ):
            svc = AirGuardAPIService(
                live_provider=fake_provider,
                env_file=Path("nonexistent_test.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            svc._model_bundle_dir = None
            svc._bundle_checked = True
            svc._forecast_service = None
            api = create_app(service=svc, rate_limit_per_min=3)
            client = TestClient(api)

            # 無 mode 參數時必須維持 synthetic_demo，保護預設示範體驗
            r_default = client.get("/api/v1/health")
            self.assertEqual(r_default.status_code, 200)
            self.assertEqual(r_default.json()["data_mode"], "synthetic_demo")
            self.assertTrue(r_default.json()["is_synthetic"])

            # Live GET 端點受速率限制保護（防上游 MOENV API 配額耗盡），第 4 次觸發 429
            for _ in range(3):
                r_live = client.get("/api/v1/stations?county=臺中市&mode=live")
                self.assertEqual(r_live.status_code, 200)
                self.assertFalse(r_live.json()["is_synthetic"])
                self.assertNotIn("TEST_SECRET_MOENV_NEVER_LEAK_777", r_live.text)
            r_limited = client.get("/api/v1/stations?county=臺中市&mode=live")
            self.assertEqual(r_limited.status_code, 429)
            self.assertEqual(r_limited.json()["reason"], "rate_limit_exceeded")

            # Synthetic Demo GET 不受 Live GET 速率限制誤殺
            r_demo = client.get("/api/v1/stations?county=臺中市&mode=synthetic_demo")
            self.assertEqual(r_demo.status_code, 200)

    def test_w6b_smoke_blocks_when_moenv_key_not_configured_never_passes(self):
        with patch.dict("os.environ", {"MOENV_API_KEY": "", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                env_file=Path("nonexistent_test.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            svc._model_bundle_dir = None
            svc._bundle_checked = True
            svc._forecast_service = None
            api = create_app(service=svc, rate_limit_per_min=100)

            report = self.w6b.run_w6b_live_moenv_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                requester=self._build_requester_for_app(api),
                now_utc=FIXED_NOW_UTC,
            )
        self.assertEqual(report["overall_outcome"], "blocked")
        self.assertFalse(report["moenv_key_configured"])
        self.assertFalse(report["live_upstream_data_verified"])
        self.assertEqual(report["summary"]["blocked"], 1)
        self.assertEqual(report["summary"]["not_run"], 5)
        self.assertEqual(report["summary"]["passed"], 0)

    def test_w6b_smoke_passes_with_mock_live_moenv_and_enforces_ml_no_fake_future_guard(self):
        stations, aqi, history = _make_mock_live_records(aqi_pub_tst="2026/12/09 15:00:00", include_history_gap=False)
        fake_provider = LiveW1W3ToolProvider(
            client=_FakeMOENVClient(stations_records=stations, aqi_records=aqi, history_records=history),
            forecast_service=None,
        )
        with patch.dict(
            "os.environ",
            {"MOENV_API_KEY": "MOCK_KEY_FOR_OFFLINE_TEST_ONLY", "AIRGUARD_LLM_API_KEY": ""},
            clear=False,
        ):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=fake_provider,
                env_file=Path("nonexistent_test.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            svc._model_bundle_dir = None
            svc._bundle_checked = True
            svc._forecast_service = None
            api = create_app(service=svc, rate_limit_per_min=100)

            report = self.w6b.run_w6b_live_moenv_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                requester=self._build_requester_for_app(api),
                now_utc=FIXED_NOW_UTC,
            )
        self.assertEqual(report["overall_outcome"], "passed", msg=json.dumps(report, ensure_ascii=False))
        self.assertTrue(report["moenv_key_configured"])
        self.assertTrue(report["live_upstream_data_verified"])
        for ds in ("AQX_P_07", "AQX_P_432", "AQX_P_13"):
            self.assertTrue(report["official_sources_verified"][ds]["verified"])
            self.assertEqual(report["official_sources_verified"][ds]["outcome"], "passed")
        self.assertEqual(report["summary"], {"total": 6, "passed": 6, "degraded": 0, "failed": 0, "blocked": 0, "not_run": 0})

        # 驗證不硬編碼 6 站（本 mock 僅 3 站且含 1 站缺座標），仍正確識別座標狀態
        st_case = next(c for c in report["cases"] if c["case_id"] == "LIVE_STATIONS_TAICHUNG")
        self.assertEqual(st_case["excerpt"]["station_count"], 3)
        self.assertEqual(st_case["excerpt"]["coords_ok"], 2)
        self.assertEqual(st_case["excerpt"]["coords_missing"], 1)

        # 驗證 AQX_P_432 成功帶出 pm25_moving_avg_ug_m3
        aqi_case = next(c for c in report["cases"] if c["case_id"] == "LIVE_AQI_STATION")
        self.assertEqual(aqi_case["excerpt"]["official_aqi"], 58)
        self.assertEqual(aqi_case["excerpt"]["observed_pm25_ug_m3"], 17.4)
        self.assertEqual(aqi_case["excerpt"]["pm25_moving_avg_ug_m3"], 16.2)

        # 驗證 AQX_P_13 每日批次更新延遲可正確揭露且不被誤判為失敗
        hist_case = next(c for c in report["cases"] if c["case_id"] == "LIVE_HISTORY_STATION")
        self.assertGreater(hist_case["excerpt"]["lag_hours_from_run"], 12.0)
        self.assertIsNotNone(hist_case["excerpt"]["accessible_range"])

        # 驗證同時在有 Key 的環境下，W6a `synthetic_only` profile 仍 10/10 通過（不誤報）
        w6a_synth = self.w6a.run_w6a_cloud_smoke(
            base_url="https://air-guard-ai-mu.vercel.app",
            profile="synthetic_only",
            requester=self._build_requester_for_app(api),
            now_utc=FIXED_NOW_UTC,
        )
        self.assertEqual(w6a_synth["overall_outcome"], "passed")
        self.assertEqual(w6a_synth["summary"], {"total": 10, "passed": 10, "failed": 0, "blocked": 0})

    def test_w6b_smoke_classifies_stale_aqi_partial_history_and_upstream_503_as_degraded_exit_3(self):
        # 模擬 AQI 發布時間過期（>3h）＋ AQX_P_13 含 1 筆缺值
        stations, aqi, history = _make_mock_live_records(aqi_pub_tst="2026/12/09 09:00:00", include_history_gap=True)
        fake_provider = LiveW1W3ToolProvider(
            client=_FakeMOENVClient(stations_records=stations, aqi_records=aqi, history_records=history),
            forecast_service=None,
        )
        with patch.dict("os.environ", {"MOENV_API_KEY": "MOCK_KEY_DEGRADED", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=fake_provider,
                env_file=Path("nonexistent_test.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            svc._model_bundle_dir = None
            svc._bundle_checked = True
            svc._forecast_service = None
            api = create_app(service=svc, rate_limit_per_min=100)

            with patch.object(self.w6b, "default_http_requester", side_effect=self._build_requester_for_app(api)):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = self.w6b.main(["--base-url", "https://air-guard-ai-mu.vercel.app", "--format", "json"])
            self.assertEqual(rc, 3)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["overall_outcome"], "degraded")
            self.assertFalse(parsed["live_upstream_data_verified"])
            self.assertTrue(parsed["official_sources_verified"]["AQX_P_07"]["verified"])
            self.assertFalse(parsed["official_sources_verified"]["AQX_P_432"]["verified"])
            self.assertTrue(parsed["official_sources_verified"]["AQX_P_13"]["verified"])
            aqi_case = next(c for c in parsed["cases"] if c["case_id"] == "LIVE_AQI_STATION")
            hist_case = next(c for c in parsed["cases"] if c["case_id"] == "LIVE_HISTORY_STATION")
            self.assertEqual(aqi_case["outcome"], "degraded")
            self.assertEqual(hist_case["outcome"], "degraded")

        # 模擬上游 MOENV API 全面失效（FetchError / timeout）→ 安全降級 503，分類為 degraded（絕不回退合成資料）
        fault_provider = LiveW1W3ToolProvider(
            client=_FakeMOENVClient(
                faults={
                    "AQX_P_07": FetchError("環境部 API 擷取失敗（資料集 AQX_P_07）"),
                    "AQX_P_432": FetchError("環境部 API 擷取失敗（資料集 AQX_P_432）"),
                    "AQX_P_13": FetchError("環境部 API 擷取失敗（資料集 AQX_P_13）"),
                }
            ),
            forecast_service=None,
        )
        with patch.dict("os.environ", {"MOENV_API_KEY": "MOCK_KEY_UPSTREAM_DOWN", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc2 = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=fault_provider,
                env_file=Path("nonexistent_test.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            svc2._model_bundle_dir = None
            svc2._bundle_checked = True
            svc2._forecast_service = None
            api2 = create_app(service=svc2, rate_limit_per_min=100)
            rep2 = self.w6b.run_w6b_live_moenv_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                requester=self._build_requester_for_app(api2),
                now_utc=FIXED_NOW_UTC,
            )
        self.assertEqual(rep2["overall_outcome"], "degraded")
        self.assertTrue(rep2["moenv_key_configured"])
        self.assertFalse(rep2["live_upstream_data_verified"])

    def test_w6b_smoke_url_allowlist_302_redaction_and_manual_workflow_contract(self):
        # 預設僅允許受控正式前端網域，拒絕任意外部網域與私網／本機／帳密
        for bad in (
            "http://air-guard-ai-mu.vercel.app",
            "https://evil.example.com",
            "https://127.0.0.1:8000",
            "https://10.0.0.1",
            "https://user:pass@air-guard-ai-mu.vercel.app",
        ):
            with self.assertRaises(ValueError):
                self.w6b.validate_base_url(bad)

        # 302 SSO redirect 必須分類為 blocked（退出碼 2）且絕不洩漏 token/帳密/query/fragment
        fake_302 = self.w6b.HttpResponseData(
            status_code=302,
            headers={"location": "https://u:PASS999@vercel.com/login?token=SECRET_LIVE_TOKEN_XYZ#frag1"},
            body_text="",
            elapsed_ms=5.0,
        )
        with tempfile.TemporaryDirectory() as tmp:
            jout = Path(tmp) / "w6b.json"
            mout = Path(tmp) / "w6b.md"
            with patch.object(self.w6b, "default_http_requester", return_value=fake_302):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = self.w6b.main(
                        [
                            "--base-url",
                            "https://air-guard-ai-mu.vercel.app",
                            "--json-out",
                            str(jout),
                            "--md-out",
                            str(mout),
                        ]
                    )
            self.assertEqual(rc, 2)
            for txt in (buf.getvalue(), jout.read_text(encoding="utf-8"), mout.read_text(encoding="utf-8")):
                self.assertNotIn("SECRET_LIVE_TOKEN_XYZ", txt)
                self.assertNotIn("PASS999", txt)
                self.assertNotIn("frag1", txt)
                self.assertIn("https://vercel.com/login", txt)

        # Workflow 必須嚴格僅限 workflow_dispatch 且零 Secrets
        wf_text = W6B_WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", wf_text)
        self.assertNotIn("pull_request:", wf_text)
        self.assertNotIn("push:", wf_text)
        self.assertNotIn("schedule:", wf_text)
        self.assertNotIn("secrets.", wf_text)
        self.assertIn("scripts/w6b_live_moenv_smoke.py", wf_text)

    def test_live_history_range_not_supported_and_upstream_http_401_403_429_500_never_leak_key(self):
        stations, aqi, history = _make_mock_live_records()
        fake_provider = LiveW1W3ToolProvider(
            client=_FakeMOENVClient(stations_records=stations, aqi_records=aqi, history_records=history),
            forecast_service=None,
        )
        svc = AirGuardAPIService(
            default_mode="synthetic_demo",
            live_provider=fake_provider,
            env_file=Path("nonexistent_test.env"),
            now_fn=lambda: FIXED_NOW_UTC,
        )
        api = create_app(service=svc, rate_limit_per_min=100)
        client = TestClient(api)

        # 查詢早於 AQX_P_13 可取得區間（2026-12-07T16:00Z）之歷史時段 -> 503 historical_range_not_supported
        r_old = client.get(
            "/api/v1/history?station_id=32&start_at=2026-12-05T00:00:00%2B00:00&end_at=2026-12-06T00:00:00%2B00:00&mode=live"
        )
        self.assertEqual(r_old.status_code, 503)
        body = r_old.json()
        self.assertEqual(body["status"], "unavailable")
        self.assertEqual(body["reason"], "historical_range_not_supported")
        self.assertFalse(body["is_synthetic"])
        self.assertIsNotNone(body["accessible_range"])

        # 模擬 MOENVClient 遭遇上游 HTTP 401/403/429/500（URL 含真實 api_key），驗證零金鑰洩漏
        secret_key = "SUPER_SECRET_MOENV_KEY_W6B_999"
        moenv_client = MOENVClient(api_key=secret_key, load_dotenv_file=False)
        for http_code in (401, 403, 429, 500):
            err_url = f"https://data.moenv.gov.tw/api/v2/AQX_P_432?api_key={secret_key}&limit=10"
            fake_err = HTTPError(err_url, http_code, "Upstream Error", hdrs=None, fp=None)
            with patch("airguard.moenv.urlopen", side_effect=fake_err):
                with self.assertRaises(FetchError) as ctx:
                    moenv_client.fetch_page_with_metadata("AQX_P_432", limit=10)
                self.assertNotIn(secret_key, str(ctx.exception))
                self.assertNotIn("api_key=", str(ctx.exception))

    def test_w6b_smoke_fails_if_synthetic_leaks_into_live_or_secret_appears_in_body(self):
        fake_bad = self.w6b.HttpResponseData(
            status_code=200,
            headers={"cache-control": "no-store", "x-airguard-data-mode": "live"},
            body_text=json.dumps(
                {
                    "status": "ok",
                    "data_mode": "live",
                    "is_synthetic": True,
                    "readiness": {
                        "moenv_ready": True,
                        "model_bundle_ready": False,
                        "planner_mode": "rule_only",
                    },
                    "trace_id": "health-bad",
                    "debug_url": "https://data.moenv.gov.tw/api/v2/AQX_P_432?api_key=LEAKED_KEY_123",
                }
            ),
            elapsed_ms=4.0,
        )
        rep = self.w6b.run_w6b_live_moenv_smoke(
            base_url="https://air-guard-ai-mu.vercel.app",
            requester=lambda *_args: fake_bad,
            now_utc=FIXED_NOW_UTC,
        )
        self.assertEqual(rep["overall_outcome"], "failed")
        joined = "\n".join(rep["cases"][0]["diagnostics"])
        self.assertIn("is_synthetic", joined)
        self.assertIn("疑似金鑰", joined)

    def test_w6b_smoke_requires_all_three_official_sources_before_live_upstream_verified(self):
        stations, aqi, history = _make_mock_live_records(aqi_pub_tst="2026/12/09 15:00:00", include_history_gap=False)
        # 情境 A：僅 AQX_P_07 回傳 200，AQX_P_432 與 AQX_P_13 皆上游 503 → 絕不可誤判 live_upstream_data_verified=True
        partial_fault_provider = LiveW1W3ToolProvider(
            client=_FakeMOENVClient(
                stations_records=stations,
                faults={
                    "AQX_P_432": FetchError("環境部 API 擷取失敗（資料集 AQX_P_432）"),
                    "AQX_P_13": FetchError("環境部 API 擷取失敗（資料集 AQX_P_13）"),
                },
            ),
            forecast_service=None,
        )
        with patch.dict("os.environ", {"MOENV_API_KEY": "MOCK_KEY_PARTIAL_UPSTREAM", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=partial_fault_provider,
                env_file=Path("nonexistent_test.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            svc._model_bundle_dir = None
            svc._bundle_checked = True
            svc._forecast_service = None
            api = create_app(service=svc, rate_limit_per_min=100)
            rep = self.w6b.run_w6b_live_moenv_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                requester=self._build_requester_for_app(api),
                now_utc=FIXED_NOW_UTC,
            )
        self.assertTrue(rep["moenv_key_configured"])
        self.assertEqual(rep["overall_outcome"], "degraded")
        self.assertFalse(rep["live_upstream_data_verified"])
        self.assertTrue(rep["official_sources_verified"]["AQX_P_07"]["verified"])
        self.assertFalse(rep["official_sources_verified"]["AQX_P_432"]["verified"])
        self.assertFalse(rep["official_sources_verified"]["AQX_P_13"]["verified"])
        md = self.w6b.render_markdown_report(rep)
        self.assertIn("`AQX_P_07`", md)
        self.assertIn("`AQX_P_432`", md)
        self.assertIn("`AQX_P_13`", md)
        self.assertIn("Degraded Notice", md)

        # 情境 B：AQX_P_07=200 ok + AQX_P_432=200 fresh ok + AQX_P_13=200 partial（含 1 筆官方缺值 null）
        # 三個官方資料集均有實質驗證證據，但 overall_outcome 維持 degraded（不得宣稱全數 passed）
        _, _, hist_with_gap = _make_mock_live_records(aqi_pub_tst="2026/12/09 15:00:00", include_history_gap=True)
        gap_provider = LiveW1W3ToolProvider(
            client=_FakeMOENVClient(stations_records=stations, aqi_records=aqi, history_records=hist_with_gap),
            forecast_service=None,
        )
        with patch.dict("os.environ", {"MOENV_API_KEY": "MOCK_KEY_GAP_OK", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc2 = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=gap_provider,
                env_file=Path("nonexistent_test.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            svc2._model_bundle_dir = None
            svc2._bundle_checked = True
            svc2._forecast_service = None
            api2 = create_app(service=svc2, rate_limit_per_min=100)
            rep2 = self.w6b.run_w6b_live_moenv_smoke(
                base_url="https://air-guard-ai-mu.vercel.app",
                requester=self._build_requester_for_app(api2),
                now_utc=FIXED_NOW_UTC,
            )
        self.assertEqual(rep2["overall_outcome"], "degraded")
        self.assertTrue(rep2["official_sources_verified"]["AQX_P_07"]["verified"])
        self.assertTrue(rep2["official_sources_verified"]["AQX_P_432"]["verified"])
        self.assertTrue(rep2["official_sources_verified"]["AQX_P_13"]["verified"])
        self.assertEqual(rep2["official_sources_verified"]["AQX_P_13"]["outcome"], "degraded")
        self.assertTrue(rep2["live_upstream_data_verified"])

    def test_w6b_smoke_aqx_p13_negative_contract_checks_never_pass(self):
        stations, aqi, history = _make_mock_live_records(aqi_pub_tst="2026/12/09 15:00:00", include_history_gap=False)
        fake_provider = LiveW1W3ToolProvider(
            client=_FakeMOENVClient(stations_records=stations, aqi_records=aqi, history_records=history),
            forecast_service=None,
        )
        with patch.dict("os.environ", {"MOENV_API_KEY": "MOCK_KEY_P13_NEG", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=fake_provider,
                env_file=Path("nonexistent_test.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            svc._model_bundle_dir = None
            svc._bundle_checked = True
            svc._forecast_service = None
            api = create_app(service=svc, rate_limit_per_min=200)
            base_requester = self._build_requester_for_app(api)

            def _valid_history_payload() -> dict[str, Any]:
                return {
                    "status": "ok",
                    "reason": None,
                    "data_mode": "live",
                    "is_synthetic": False,
                    "station_id": "32",
                    "as_of_utc": FIXED_NOW_UTC.isoformat(),
                    "requested_range": None,
                    "accessible_range": {
                        "min_observed_at_utc": "2026-12-06T00:00:00+00:00",
                        "max_observed_at_utc": "2026-12-08T15:00:00+00:00",
                    },
                    "averaging_window": "hourly",
                    "unit": "μg/m³",
                    "observations": [
                        {
                            "source_id": "AQX_P_13",
                            "station_id": "32",
                            "observed_at_utc": "2026-12-08T14:00:00+00:00",
                            "value_ug_m3": 16.5,
                            "quality_flag": "ok",
                        },
                        {
                            "source_id": "AQX_P_13",
                            "station_id": "32",
                            "observed_at_utc": "2026-12-08T15:00:00+00:00",
                            "value_ug_m3": 18.2,
                            "quality_flag": "ok",
                        },
                    ],
                    "quality": {"slots": 2, "ok": 2, "missing": 0, "invalid": 0, "valid_ratio": 1.0},
                    "sources": [
                        {
                            "source_id": "AQX_P_13",
                            "source_url": "https://data.moenv.gov.tw/dataset/detail/AQX_P_13",
                            "retrieved_at_utc": FIXED_NOW_UTC.isoformat(),
                        }
                    ],
                    "limitations": [],
                    "trace_id": "hist-test-valid",
                }

            def _run_with_history_override(hist_payload: dict[str, Any]):
                def custom_requester(method: str, url: str, payload: Mapping[str, Any] | None, timeout: float):
                    if "/api/v1/history" in url:
                        return self.w6b.HttpResponseData(
                            status_code=200,
                            headers={
                                "cache-control": "no-store",
                                "x-airguard-data-mode": "live",
                                "x-airguard-trace-id": str(hist_payload.get("trace_id") or "hist-override"),
                            },
                            body_text=json.dumps(hist_payload, ensure_ascii=False),
                            elapsed_ms=4.0,
                        )
                    return base_requester(method, url, payload, timeout)

                return self.w6b.run_w6b_live_moenv_smoke(
                    base_url="https://air-guard-ai-mu.vercel.app",
                    requester=custom_requester,
                    now_utc=FIXED_NOW_UTC,
                )

            # 正向對照：accessible_range 比回傳的 2 筆區間更寬（上游保留多日歷史）仍應通過
            rep_ok = _run_with_history_override(_valid_history_payload())
            self.assertEqual(rep_ok["overall_outcome"], "passed", msg=json.dumps(rep_ok, ensure_ascii=False))
            self.assertTrue(rep_ok["live_upstream_data_verified"])

            # 負向契約矩陣：每一項錯誤都必須回傳 failed 且 live_upstream_data_verified=False（絕不可為 passed）
            negative_mutations: list[tuple[str, Any]] = [
                ("missing_aqx_p13_source", lambda p: p.update({"sources": [{"source_id": "AQX_P_488", "retrieved_at_utc": FIXED_NOW_UTC.isoformat()}]})),
                ("wrong_top_station_id", lambda p: p.update({"station_id": "30"})),
                ("wrong_row_station_id", lambda p: p["observations"][0].update({"station_id": "30"})),
                ("naive_observed_at_utc", lambda p: p["observations"][0].update({"observed_at_utc": "2026-12-08T14:00:00"})),
                ("missing_observed_at_utc", lambda p: p["observations"][0].update({"observed_at_utc": None})),
                (
                    "status_ok_with_empty_observations_and_fake_quality",
                    lambda p: p.update({"observations": [], "quality": {"slots": 1, "ok": 1, "missing": 0, "invalid": 0, "valid_ratio": 1.0}}),
                ),
                ("negative_pm25_value", lambda p: p["observations"][0].update({"value_ug_m3": -3.2})),
                (
                    "zero_filled_missing_value",
                    lambda p: (
                        p.update({"status": "partial", "quality": {"slots": 2, "ok": 1, "missing": 1, "invalid": 0, "valid_ratio": 0.5}}),
                        p["observations"][1].update({"quality_flag": "missing", "value_ug_m3": 0.0}),
                    ),
                ),
                ("inconsistent_quality_counts", lambda p: p.update({"quality": {"slots": 2, "ok": 1, "missing": 1, "invalid": 0, "valid_ratio": 0.5}})),
                (
                    "accessible_range_narrower_than_observations",
                    lambda p: p.update(
                        {
                            "accessible_range": {
                                "min_observed_at_utc": "2026-12-08T14:30:00+00:00",
                                "max_observed_at_utc": "2026-12-08T14:45:00+00:00",
                            }
                        }
                    ),
                ),
                ("missing_accessible_range_on_200", lambda p: p.update({"accessible_range": None})),
            ]
            for label, mutator in negative_mutations:
                with self.subTest(case=label):
                    bad_payload = _valid_history_payload()
                    mutator(bad_payload)
                    rep_bad = _run_with_history_override(bad_payload)
                    hist_case = next(c for c in rep_bad["cases"] if c["case_id"] == "LIVE_HISTORY_STATION")
                    self.assertEqual(hist_case["outcome"], "failed", msg=f"{label}: {hist_case}")
                    self.assertEqual(rep_bad["overall_outcome"], "failed", msg=label)
                    self.assertFalse(rep_bad["official_sources_verified"]["AQX_P_13"]["verified"], msg=label)
                    self.assertFalse(rep_bad["live_upstream_data_verified"], msg=label)

    def test_w6b_smoke_mixed_failed_and_blocked_prioritizes_failed_exit_1(self):
        stations, aqi, history = _make_mock_live_records(aqi_pub_tst="2026/12/09 15:00:00", include_history_gap=False)
        fake_provider = LiveW1W3ToolProvider(
            client=_FakeMOENVClient(stations_records=stations, aqi_records=aqi, history_records=history),
            forecast_service=None,
        )
        with patch.dict("os.environ", {"MOENV_API_KEY": "MOCK_KEY_MIXED", "AIRGUARD_LLM_API_KEY": ""}, clear=False):
            svc = AirGuardAPIService(
                default_mode="synthetic_demo",
                live_provider=fake_provider,
                env_file=Path("nonexistent_test.env"),
                now_fn=lambda: FIXED_NOW_UTC,
            )
            svc._model_bundle_dir = None
            svc._bundle_checked = True
            svc._forecast_service = None
            api = create_app(service=svc, rate_limit_per_min=100)
            base_requester = self._build_requester_for_app(api)

            def mixed_requester(method: str, url: str, payload: Mapping[str, Any] | None, timeout: float):
                # LIVE_STATIONS_TAICHUNG 發生合成資料汙染契約錯誤 (failed)
                if "/api/v1/stations" in url:
                    return self.w6b.HttpResponseData(
                        status_code=200,
                        headers={"cache-control": "no-store", "x-airguard-data-mode": "live"},
                        body_text=json.dumps(
                            {
                                "status": "ok",
                                "data_mode": "live",
                                "is_synthetic": True,
                                "stations": [],
                                "sources": [{"source_id": "AQX_P_07"}],
                                "trace_id": "stn-leaked-synthetic",
                            }
                        ),
                        elapsed_ms=3.0,
                    )
                # LIVE_AQI_STATION 同時遇到 403 Deployment Protection 阻擋 (blocked)
                if "/api/v1/aqi" in url:
                    return self.w6b.HttpResponseData(
                        status_code=403,
                        headers={},
                        body_text="Forbidden",
                        elapsed_ms=3.0,
                    )
                return base_requester(method, url, payload, timeout)

            with tempfile.TemporaryDirectory() as tmp:
                jout = Path(tmp) / "mixed.json"
                mout = Path(tmp) / "mixed.md"
                with patch.object(self.w6b, "default_http_requester", side_effect=mixed_requester):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = self.w6b.main(
                            [
                                "--base-url",
                                "https://air-guard-ai-mu.vercel.app",
                                "--json-out",
                                str(jout),
                                "--md-out",
                                str(mout),
                            ]
                        )
                self.assertEqual(rc, 1)
                parsed = json.loads(jout.read_text(encoding="utf-8"))
                md_text = mout.read_text(encoding="utf-8")
            self.assertEqual(parsed["overall_outcome"], "failed")
            self.assertGreaterEqual(parsed["summary"]["failed"], 1)
            self.assertGreaterEqual(parsed["summary"]["blocked"], 1)
            self.assertFalse(parsed["live_upstream_data_verified"])
            self.assertFalse(parsed["official_sources_verified"]["AQX_P_07"]["verified"])
            self.assertEqual(parsed["official_sources_verified"]["AQX_P_432"]["outcome"], "blocked")
            self.assertIn("Priority Notice", md_text)


if __name__ == "__main__":
    unittest.main()
