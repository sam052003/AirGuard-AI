"""W6-RealML-G4（Issue #40）｜完整 Live ML、唯讀 Neon Reader Pooled TLS、Health 狀態機與六站端到端離線驗證測試。

嚴格誠實聲明：
- 本測試檔全數使用公開合成資料、記憶體／暫存 SQLite 與 Stub 連線，絕不接觸真實私有 `.joblib`、
  不連線正式 Neon、不呼叫正式 MOENV 或 Vercel，亦不代表正式雲端 G4 Cutover 已執行。
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping
from unittest.mock import patch

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "canary", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from airguard.agent import SyntheticToolProvider  # noqa: E402
from airguard.api import AirGuardAPIService, create_app  # noqa: E402
from airguard.baselines import load_hourly_pm25_source  # noqa: E402
from airguard.canary_model_delivery import CanaryModelRuntime  # noqa: E402
from airguard.hourly_store import SQLiteHourlyObservationStore  # noqa: E402
from airguard.ml import evaluate_station_ml, export_selected_model_bundle, save_model_bundle  # noqa: E402
from airguard.moenv import UTC  # noqa: E402
from canary.api.index import create_canary_app  # noqa: E402
from scripts.w6_realml_g3_neon_collector_setup import (  # noqa: E402
    APPROVED_NEON_BRANCH_ID,
    APPROVED_NEON_DATABASE,
    APPROVED_NEON_DIRECT_HOST,
    APPROVED_NEON_ENDPOINT_ID,
    APPROVED_NEON_PROJECT_ID,
    EXPECTED_OWNER_ROLE,
    NeonSetupValidationError,
)
from scripts.w6_realml_g4_neon_reader_setup import (  # noqa: E402
    APPROVED_NEON_POOLED_HOST,
    TARGET_READER_ROLE,
    build_reader_pooled_dsn,
    run_neon_reader_setup,
)
from scripts.w6c_live_ml_smoke import HttpResponseData, run_w6c_live_ml_smoke  # noqa: E402

TAICHUNG_6 = ("28", "29", "30", "31", "32", "88")
STATION_NAMES = {
    "28": "豐原",
    "29": "沙鹿",
    "30": "大里",
    "31": "忠明",
    "32": "西屯",
    "88": "文山",
}
TEST_CANARY_TOKEN = "airguard_g4_integration_test_token_32chars_min"


def _build_runnable_6station_18model_tar(tmp_root: Path, *, is_synthetic_origin: bool = False) -> dict[str, Any]:
    """用公開合成 fixture 訓練並複製為 6 站 × 1/3/6h = 18 檔可真實執行推論之 tar.gz。"""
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
    split_sha = "c" * 64
    src_dir = tmp_root / "synth_src"
    sel_dir = tmp_root / "selected18"
    save_model_bundle(
        src_dir,
        evaluation=eval_res,
        fitted_models=fitted,
        provenances=[prov],
        split_manifest_sha256=split_sha,
        qc_options={"on_duplicate": "dedup_identical", "max_valid_pm25_ug_m3": 1000.0},
    )
    parent_sha = hashlib.sha256((src_dir / "bundle_manifest.json").read_bytes()).hexdigest()
    tmp_sel = tmp_root / "single_sel"
    export_selected_model_bundle(src_dir, tmp_sel, expected_source_manifest_sha256=parent_sha)

    # 將單站 3 個已訓練模型安全複製為臺中 6 站 × 1/3/6h = 18 檔完整選用封包
    sel_dir.mkdir(parents=True, exist_ok=True)
    base_m = json.loads((tmp_sel / "bundle_manifest.json").read_text(encoding="utf-8"))
    base_sid = next(iter(base_m["stations"].keys()))
    base_st_meta = base_m["stations"][base_sid]

    new_stations: dict[str, Any] = {}
    for sid in TAICHUNG_6:
        st_copy = json.loads(json.dumps(base_st_meta))
        st_copy["station_id"] = sid
        st_copy["station_name"] = STATION_NAMES[sid]
        for h_key, h_meta in st_copy["horizons"].items():
            best_name = h_meta["selected_best_ml_model"]
            old_fname = h_meta["models"][best_name]["file"]
            old_bytes = (tmp_sel / old_fname).read_bytes()
            new_fname = f"station_{sid}_{h_key}_{best_name}.joblib"
            (sel_dir / new_fname).write_bytes(old_bytes)
            h_meta["models"][best_name]["file"] = new_fname
            h_meta["models"][best_name]["sha256"] = hashlib.sha256(old_bytes).hexdigest()
            h_meta["models"][best_name]["test_excluded"] = True
        new_stations[sid] = st_copy

    base_m["stations"] = new_stations
    base_m["model_version"] = "w3-v1-g4live-contract-test"
    base_m["parent_bundle_manifest_sha256"] = parent_sha
    base_m["split_manifest_sha256"] = split_sha
    if not is_synthetic_origin:
        base_m["data_origin"] = "g4_offline_pinned_contract_test"
        base_m["is_synthetic_test"] = False

    mbytes = (json.dumps(base_m, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    (sel_dir / "bundle_manifest.json").write_bytes(mbytes)
    selected_sha = hashlib.sha256(mbytes).hexdigest()
    station_series_sha_32 = str(base_m["stations"]["32"]["canonical_series_sha256"])

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        for p in sorted(sel_dir.iterdir(), key=lambda x: x.name):
            if p.is_file():
                data = p.read_bytes()
                ti = tarfile.TarInfo(name=p.name)
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))

    return {
        "tar_bytes": tar_buf.getvalue(),
        "selected_sha": selected_sha,
        "parent_sha": parent_sha,
        "split_sha": split_sha,
        "model_version": "w3-v1-g4live-contract-test",
        "station_series_sha_32": station_series_sha_32,
        "sel_dir": sel_dir,
    }


def _seed_store_hours(store: SQLiteHourlyObservationStore, *, anchor_utc: datetime, hours_count: int) -> None:
    """寫入臺中六站連續 hours_count 小時之新鮮 AQX_P_432 觀測至 store。"""
    origin = anchor_utc.replace(minute=0, second=0, microsecond=0)
    rows = []
    for sid in TAICHUNG_6:
        base_pm = 14.0 + (int(sid) % 7) * 2.0
        for h_back in range(hours_count):
            obs_dt = origin - timedelta(hours=h_back)
            val = round(base_pm + (h_back % 4) * 1.5, 2)
            rows.append(
                {
                    "station_id": sid,
                    "source_id": "AQX_P_432",
                    "observed_at_utc": obs_dt.isoformat(),
                    "published_at_utc": obs_dt.isoformat(),
                    "retrieved_at_utc": anchor_utc.isoformat(),
                    "available_at_utc": anchor_utc.isoformat(),
                    "quality_flag": "ok",
                    "value_ug_m3": val,
                    "unit": "μg/m³",
                    "averaging_window": "hourly",
                }
            )
    store.upsert_observations(rows, ingest_version="g4-test-seed")


class _StubLiveMOENVClient:
    """模擬 W1 MOENVClient 供 LiveW1W3ToolProvider 離線執行六站 AQI 與測站查詢（零外部網路）。"""

    def __init__(self, *, anchor_utc: datetime) -> None:
        self._anchor = anchor_utc
        self.timeout = 10.0

    def fetch(self, dataset_id: str, *, limit: int = 1000, offset: int = 0, timeout: float | None = None) -> dict[str, Any]:
        pub_tw = (self._anchor.replace(minute=0, second=0, microsecond=0) + timedelta(hours=8)).strftime("%Y/%m/%d %H:%M:%S")
        if dataset_id == "AQX_P_07":
            return {
                "records": [
                    {
                        "siteid": sid,
                        "sitename": STATION_NAMES[sid],
                        "county": "臺中市",
                        "twd97lon": "120.6169",
                        "twd97lat": "24.1622",
                        "sitetype": "一般站",
                    }
                    for sid in TAICHUNG_6
                ]
            }
        if dataset_id == "AQX_P_432":
            return {
                "records": [
                    {
                        "siteid": sid,
                        "sitename": STATION_NAMES[sid],
                        "county": "臺中市",
                        "aqi": str(45 + (int(sid) % 10) * 3),
                        "pm2.5": str(15.0 + (int(sid) % 5)),
                        "pm2.5_avg": str(14.5 + (int(sid) % 5)),
                        "status": "良好",
                        "publishtime": pub_tw,
                    }
                    for sid in TAICHUNG_6
                ]
            }
        return {"records": []}


class TestW6RealMLG4Integration(unittest.TestCase):
    def test_phase_f_health_readiness_state_machine_and_6station_live_e2e_and_7case_smoke(self) -> None:
        """Phase B/C/D/F：驗證 Health 狀態機（未配置→blocked_warmup→ready→stale）、6 站全流程推論／Agent 與 7-Case Live ML Smoke。"""
        anchor = datetime(2026, 12, 25, 11, 30, 0, tzinfo=UTC)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bundle = _build_runnable_6station_18model_tar(tmp, is_synthetic_origin=False)
            blob_url = "https://airguard-test.private.blob.vercel-storage.com/w3_taichung6_selected18.tar.gz"

            def _mock_blob_fetch(url: str, *, headers: Mapping[str, str], max_bytes: int, allowed_hosts: Any, allowed_redirect_hosts: Any, timeout_sec: float):
                self.assertEqual(url, blob_url)
                self.assertEqual(headers.get("Authorization"), "Bearer stub_g4_private_blob_tok")
                return 200, bundle["tar_bytes"]

            runtime = CanaryModelRuntime(
                source_type="vercel_private_blob",
                private_blob_url=blob_url,
                expected_manifest_sha256=bundle["selected_sha"],
                expected_parent_manifest_sha256=bundle["parent_sha"],
                expected_split_manifest_sha256=bundle["split_sha"],
                expected_model_version=bundle["model_version"],
                cache_root_dir=tmp / "cache",
                fetch_fn=_mock_blob_fetch,
                nvidia_mib_fn=lambda: 0.0,
            )

            store = SQLiteHourlyObservationStore(tmp / "g4_hourly.sqlite3")
            # Stage 1：僅 1 筆觀測（blocked_warmup）-> hourly_history_fresh_verified=False, ml_live_verified=False
            _seed_store_hours(store, anchor_utc=anchor, hours_count=1)

            with patch.dict(
                "os.environ",
                {
                    "MOENV_API_KEY": "stub_live_moenv_key_for_g4_test",
                    "AIRGUARD_CANARY_BLOB_READ_TOKEN": "stub_g4_private_blob_tok",
                },
                clear=False,
            ):
                svc = AirGuardAPIService(
                    default_mode="live",
                    model_bundle_dir=None,
                    private_model_runtime=runtime,
                    hourly_store=store,
                    now_fn=lambda: anchor,
                    env_file=Path("nonexistent_g4_test.env"),
                    health_freshness_cache_ttl_sec=0.0,
                )
                # 注入離線 stub MOENVClient 至 LiveW1W3ToolProvider（不打真實外網）
                from airguard.agent import LiveW1W3ToolProvider

                svc._live_provider_instance = LiveW1W3ToolProvider(
                    client=_StubLiveMOENVClient(anchor_utc=anchor),  # type: ignore[arg-type]
                    forecast_service=svc._get_trusted_forecast_service(),
                    model_bundle_dir=None,
                    hourly_store=store,
                    env_file=Path("nonexistent_g4_test.env"),
                )

                app = create_canary_app(
                    canary_runtime=runtime,
                    probe_token=TEST_CANARY_TOKEN,
                    service=svc,
                    hourly_store=store,
                    rate_limit_per_min=500,
                )
                client = TestClient(app)
                hdr = {"X-AirGuard-Canary-Token": TEST_CANARY_TOKEN}

                # 未授權 Token -> 401
                self.assertEqual(client.get("/api/v1/health?mode=live").status_code, 401)

                # Warmup 階段 Health：model_bundle_ready=True, manifest_pinned=True, 但 hourly_history_fresh_verified=False, ml_live_verified=False
                r_warm = client.get("/api/v1/health?mode=live", headers=hdr)
                self.assertEqual(r_warm.status_code, 200)
                rw = r_warm.json()["readiness"]
                self.assertTrue(rw["moenv_ready"])
                self.assertTrue(rw["hourly_store_configured"])
                self.assertEqual(rw["hourly_store_status"], "blocked_warmup")
                self.assertFalse(rw["hourly_history_fresh_verified"])
                self.assertTrue(rw["model_bundle_ready"])
                self.assertTrue(rw["manifest_pinned"])
                self.assertEqual(rw["model_trust_status"], "verified_pinned")
                self.assertFalse(rw["ml_live_verified"])

                # Stage 2：補滿 6 小時新鮮觀測（ready_with_missing_long_lags，lag_48h/lag_168h 誠實維持 NaN）
                _seed_store_hours(store, anchor_utc=anchor, hours_count=6)
                r_ready = client.get("/api/v1/health?mode=live", headers=hdr)
                self.assertEqual(r_ready.status_code, 200)
                rr = r_ready.json()["readiness"]
                self.assertTrue(rr["moenv_ready"])
                self.assertTrue(rr["hourly_store_configured"])
                self.assertEqual(rr["hourly_store_status"], "ready_with_missing_long_lags")
                self.assertTrue(rr["hourly_history_fresh_verified"])
                self.assertTrue(rr["model_bundle_ready"])
                self.assertTrue(rr["manifest_pinned"])
                self.assertEqual(rr["model_trust_status"], "verified_pinned")
                self.assertTrue(rr["ml_live_verified"])

                # 同步檢查 /api/v1/canary/health 與 /api/v1/health 一致
                r_ch = client.get("/api/v1/canary/health", headers=hdr)
                self.assertEqual(r_ch.status_code, 200)
                chb = r_ch.json()
                self.assertTrue(chb["hourly_store_configured"])
                self.assertTrue(chb["hourly_history_fresh_verified"])
                self.assertTrue(chb["ml_live_verified"])

                # Phase D：對臺中六站（28, 29, 30, 31, 32, 88）逐一驗證 AQI / History / 1-3-6h Forecast / Activity / 中文 Agent
                for sid in TAICHUNG_6:
                    with self.subTest(station_id=sid):
                        r_aqi = client.get(f"/api/v1/aqi?station_id={sid}&population_group=general&mode=live", headers=hdr)
                        self.assertEqual(r_aqi.status_code, 200)
                        self.assertFalse(r_aqi.json()["is_synthetic"])

                        r_hist = client.get(f"/api/v1/history?station_id={sid}&hours=24&mode=live", headers=hdr)
                        self.assertEqual(r_hist.status_code, 200)
                        hb = r_hist.json()
                        self.assertEqual([s["source_id"] for s in hb["sources"]], ["AQX_P_432"])

                        r_fc = client.post(
                            "/api/v1/forecast",
                            json={"station_id": sid, "horizons": [1, 3, 6], "mode": "live"},
                            headers=hdr,
                        )
                        self.assertEqual(r_fc.status_code, 200, msg=r_fc.text)
                        fb = r_fc.json()
                        self.assertFalse(fb["is_synthetic"])
                        self.assertEqual(len(fb["forecasts"]), 3)
                        self.assertTrue(all(f["is_official_aqi"] is False for f in fb["forecasts"]))
                        self.assertTrue(any("lag_48h" in lim for lim in fb["limitations"]))

                        r_act = client.post(
                            "/api/v1/activity/estimate",
                            json={
                                "station_id": sid,
                                "population_group": "general",
                                "candidate_horizons": [1, 3],
                                "duration_hours": 2.0,
                                "mode": "live",
                            },
                            headers=hdr,
                        )
                        self.assertEqual(r_act.status_code, 200)
                        ab = r_act.json()
                        self.assertEqual(ab["status"], "partial")
                        self.assertAlmostEqual(ab["exposure_estimate"]["coverage_ratio"], 0.5, places=4)
                        self.assertFalse(ab["window_comparison"]["ranking_reliable"])

                        r_ag = client.post(
                            "/api/v1/agent/query",
                            json={
                                "query_text": "今天什麼時候適合跑步？並做一小時暴露估算",
                                "station_id": sid,
                                "population_group": "general",
                                "mode": "live",
                            },
                            headers=hdr,
                        )
                        self.assertEqual(r_ag.status_code, 200, msg=r_ag.text)
                        self.assertEqual(r_ag.headers.get("x-airguard-data-mode"), "live")
                        agb = r_ag.json()
                        self.assertTrue(agb["verification"]["passed"])
                        self.assertEqual(agb["planner_mode"], "rule_only")
                        self.assertGreaterEqual(len(agb["forecasts"]), 1)
                        self.assertEqual(agb["interpreted_request"]["missing_long_lags"], ["lag_48h", "lag_168h"])

                # Phase D：對同一服務執行完整 7-Case Live ML Smoke（w6c_live_ml_smoke.py）-> 7/7 passed + ml_live_verified=True
                def _testclient_requester(method: str, url: str, payload: Mapping[str, Any] | None, timeout_sec: float) -> HttpResponseData:
                    path = url.split("https://air-guard-ai-mu.vercel.app", 1)[1]
                    resp = client.request(method, path, json=payload, headers=hdr)
                    return HttpResponseData(
                        status_code=resp.status_code,
                        headers={k.lower(): v for k, v in resp.headers.items()},
                        body_text=resp.text,
                        elapsed_ms=5.0,
                    )

                smoke = run_w6c_live_ml_smoke(
                    base_url="https://air-guard-ai-mu.vercel.app",
                    station_id="32",
                    expected_model_version=bundle["model_version"],
                    expected_station_series_sha256=bundle["station_series_sha_32"],
                    requester=_testclient_requester,
                )
                self.assertEqual(smoke["overall_outcome"], "passed", msg=json.dumps(smoke, ensure_ascii=False, indent=2))
                self.assertTrue(smoke["ml_live_verified"])
                self.assertEqual(smoke["summary"]["passed"], 7)
                self.assertEqual(smoke["summary"]["failed"], 0)

                # Stage 3：資料過期（伺服器時間前進 3 小時，最新觀測距今 > 2h）-> Health 降級且 Forecast 必回 503
                svc._now_fn = lambda: anchor + timedelta(hours=3)
                r_stale_h = client.get("/api/v1/health?mode=live", headers=hdr)
                self.assertFalse(r_stale_h.json()["readiness"]["hourly_history_fresh_verified"])
                self.assertFalse(r_stale_h.json()["readiness"]["ml_live_verified"])
                r_stale_fc = client.post(
                    "/api/v1/forecast",
                    json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"},
                    headers=hdr,
                )
                self.assertEqual(r_stale_fc.status_code, 503)
                self.assertEqual(r_stale_fc.json()["status"], "unavailable")
            store.close()

    def test_phase_c_neon_reader_pooled_tls_setup_security_and_least_privilege_probes(self) -> None:
        """Phase C：驗證 airguard_api_reader 專用 Pooled TLS 建構、角色鎖定、唯讀四項拒絕探針與失敗回滾。"""
        owner_dsn = f"postgresql://{EXPECTED_OWNER_ROLE}:owner_secret_pw_32chars_valid_01@{APPROVED_NEON_DIRECT_HOST}/{APPROVED_NEON_DATABASE}?sslmode=require"
        reader_pw = "R" * 43

        # 1) 僅允許 airguard_api_reader，拒絕修改 collector / migrator / owner
        for bad_role in ("airguard_collector", "airguard_migrator", "neondb_owner"):
            with self.assertRaises(NeonSetupValidationError) as ctx:
                build_reader_pooled_dsn(owner_dsn, reader_pw, target_role=bad_role)
            self.assertEqual(ctx.exception.code, "only_airguard_api_reader_role_allowed")

        # 2) 成功推導精確 Neon Pooled TLS（-pooler）DSN
        pooled_dsn = build_reader_pooled_dsn(owner_dsn, reader_pw)
        self.assertIn(APPROVED_NEON_POOLED_HOST, pooled_dsn)
        self.assertIn("sslmode=require", pooled_dsn)
        self.assertTrue(pooled_dsn.startswith(f"postgresql://{TARGET_READER_ROLE}:"))

        # 3) 端到端模擬連線：驗證 SELECT 通過且 INSERT / DELETE / CREATE TABLE / SELECT hourly_ingest_audit 皆遭拒；無密碼洩漏
        class _FakeCursor:
            def __init__(self, conn: "_FakeConn") -> None:
                self._conn = conn
                self._rows: list[dict[str, Any]] = []

            def __enter__(self) -> "_FakeCursor":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def execute(self, stmt: Any, params: Any = None) -> None:
                s = str(stmt)
                self._conn.executed.append(s)
                if "neon.project_id" in s:
                    self._rows = [
                        {
                            "db": APPROVED_NEON_DATABASE,
                            "usr": EXPECTED_OWNER_ROLE,
                            "neon_project_id": APPROVED_NEON_PROJECT_ID,
                            "neon_branch_id": APPROVED_NEON_BRANCH_ID,
                        }
                    ]
                elif "pg_tables" in s:
                    self._rows = [
                        {"tablename": "hourly_ingest_audit", "tableowner": EXPECTED_OWNER_ROLE},
                        {"tablename": "hourly_pm25_observations", "tableowner": EXPECTED_OWNER_ROLE},
                        {"tablename": "hourly_store_schema_migrations", "tableowner": EXPECTED_OWNER_ROLE},
                    ]
                elif "hourly_store_schema_migrations ORDER BY" in s:
                    self._rows = [{"version": "0001_w6c2_hourly_store_v1", "applied_at_utc": "2026-12-23T00:00:00+00:00"}]
                elif "pg_roles" in s:
                    self._rows = [
                        {"rolname": "airguard_api_reader", "rolcanlogin": True},
                        {"rolname": "airguard_collector", "rolcanlogin": True},
                        {"rolname": "airguard_migrator", "rolcanlogin": True},
                    ]
                elif "has_schema_privilege" in s:
                    rname = params[0]
                    if rname == "airguard_collector":
                        self._rows = [{
                            "schema_usage": True, "schema_create": False,
                            "obs_select": True, "obs_insert": True, "obs_delete": True,
                            "audit_select": True, "audit_insert": True, "audit_delete": True,
                            "mig_select": True,
                        }]
                    elif rname == "airguard_api_reader":
                        self._rows = [{
                            "schema_usage": True, "schema_create": False,
                            "obs_select": True, "obs_insert": False, "obs_delete": False,
                            "audit_select": False, "audit_insert": False, "audit_delete": False,
                            "mig_select": True,
                        }]
                    else:
                        self._rows = [{
                            "schema_usage": True, "schema_create": True,
                            "obs_select": True, "obs_insert": True, "obs_delete": True,
                            "audit_select": True, "audit_insert": True, "audit_delete": True,
                            "mig_select": True,
                        }]
                elif "SELECT current_user AS usr" in s:
                    self._rows = [{"usr": TARGET_READER_ROLE}]
                elif "FROM hourly_pm25_observations" in s and s.strip().startswith("SELECT"):
                    self._rows = [{"cnt": 36}]
                elif "FROM hourly_store_schema_migrations" in s and s.strip().startswith("SELECT"):
                    self._rows = [{"cnt": 1}]
                elif any(k in s for k in ("INSERT INTO", "DELETE FROM", "CREATE TABLE", "FROM hourly_ingest_audit")):
                    if self._conn.allow_illegal_insert and "INSERT INTO" in s:
                        self._rows = []
                        return
                    raise PermissionError("permission denied")

            def fetchone(self) -> dict[str, Any] | None:
                return self._rows[0] if self._rows else None

            def fetchall(self) -> list[dict[str, Any]]:
                return list(self._rows)

        class _FakeConn:
            def __init__(self, dsn: str, *, allow_illegal_insert: bool = False) -> None:
                self.dsn = dsn
                self.allow_illegal_insert = allow_illegal_insert
                self.executed: list[str] = []
                self.committed = False

            def __enter__(self) -> "_FakeConn":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def cursor(self) -> _FakeCursor:
                return _FakeCursor(self)

            def commit(self) -> None:
                self.committed = True

            def rollback(self) -> None:
                pass

        conns: list[_FakeConn] = []

        def _make_conn(dsn: str) -> _FakeConn:
            c = _FakeConn(dsn)
            conns.append(c)
            return c

        rep = run_neon_reader_setup(
            owner_dsn_raw=owner_dsn,
            confirmed_project_id=APPROVED_NEON_PROJECT_ID,
            connect_fn=_make_conn,
            password_generator=lambda: reader_pw,
        )
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["target_role_modified"], TARGET_READER_ROLE)
        self.assertFalse(rep["other_roles_modified"])
        rv = rep["reader_verification"]
        self.assertTrue(rv["reader_is_neon_pooler"])
        self.assertTrue(rv["reader_insert_blocked"])
        self.assertTrue(rv["reader_delete_blocked"])
        self.assertTrue(rv["reader_ddl_blocked"])
        self.assertTrue(rv["reader_audit_select_blocked"])
        raw_rep = json.dumps(rep, ensure_ascii=False)
        self.assertNotIn(reader_pw, raw_rep)
        self.assertNotIn("owner_secret_pw", raw_rep)
        self.assertNotIn(".neon.tech", raw_rep)

        # 4) 負向：若 reader 意外允許 INSERT -> 必須 fail-closed 並自動回滾 PASSWORD NULL
        rb_conns: list[_FakeConn] = []

        def _make_bad_conn(dsn: str) -> _FakeConn:
            c = _FakeConn(dsn, allow_illegal_insert=(TARGET_READER_ROLE in dsn))
            rb_conns.append(c)
            return c

        with self.assertRaises(NeonSetupValidationError) as bad_ctx:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=_make_bad_conn,
                password_generator=lambda: reader_pw,
            )
        self.assertEqual(bad_ctx.exception.code, "reader_unexpectedly_allowed_insert")
        self.assertIsNotNone(bad_ctx.exception.recovery)
        self.assertTrue(bad_ctx.exception.recovery["rollback_succeeded"])
        self.assertTrue(any("PASSWORD NULL" in stmt for stmt in rb_conns[-1].executed))


if __name__ == "__main__":
    unittest.main()
