"""W6-RealML-G4（Issue #40）｜完整 Live ML、唯讀 Neon Reader Pooled TLS + Vercel Canary Sensitive Env 交付、Health 狀態機與六站端到端離線驗證測試。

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
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping
from unittest.mock import patch

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "canary", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from airguard.agent import LiveW1W3ToolProvider  # noqa: E402
from airguard.api import (  # noqa: E402
    AirGuardAPIService,
    build_signed_live_smoke_attestation,
    verify_live_ml_smoke_attestation,
)
from airguard.baselines import load_hourly_pm25_source  # noqa: E402
from airguard.canary_model_delivery import CanaryModelRuntime  # noqa: E402
from airguard.hourly_store import SQLiteHourlyObservationStore  # noqa: E402
from airguard.ml import evaluate_station_ml, export_selected_model_bundle, save_model_bundle  # noqa: E402
from airguard.moenv import UTC  # noqa: E402
from canary.api.index import create_canary_app  # noqa: E402
from scripts import w6_realml_g4_neon_reader_setup as reader_setup_mod  # noqa: E402
from scripts.w6_realml_g3_neon_collector_setup import (  # noqa: E402
    APPROVED_NEON_BRANCH_ID,
    APPROVED_NEON_DATABASE,
    APPROVED_NEON_DIRECT_HOST,
    APPROVED_NEON_PROJECT_ID,
    EXPECTED_OWNER_ROLE,
    NeonSetupValidationError,
)
from scripts.w6_realml_g4_neon_reader_setup import (  # noqa: E402
    APPROVED_CANARY_VERCEL_PROJECT_ID,
    APPROVED_CANARY_VERCEL_PROJECT_NAME,
    APPROVED_NEON_POOLED_HOST,
    APPROVED_VERCEL_TEAM_ID,
    FORBIDDEN_PRODUCTION_PROJECT_IDS,
    TARGET_READER_ROLE,
    build_reader_pooled_dsn,
    cleanup_vercel_canary_database_url,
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
TEST_ATTESTATION_HMAC_KEY = "airguard_g4_test_attestation_hmac_key_at_least_32_chars"
TEST_VERCEL_TOKEN = "vcp_stub_g4_canary_secret_token_must_never_leak_9988"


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


class _FakeNeonCursor:
    def __init__(self, conn: "_FakeNeonConn") -> None:
        self._conn = conn
        self._rows: list[dict[str, Any]] = []

    def __enter__(self) -> "_FakeNeonCursor":
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def execute(self, stmt: Any, params: Any = None) -> None:
        s = str(stmt)
        self._conn.executed.append(s)
        if "PASSWORD NULL" in s and self._conn.fail_rollback:
            raise RuntimeError("simulated_neon_rollback_failure")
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


class _FakeNeonConn:
    def __init__(self, dsn: str, *, allow_illegal_insert: bool = False, fail_rollback: bool = False) -> None:
        self.dsn = dsn
        self.allow_illegal_insert = allow_illegal_insert
        self.fail_rollback = fail_rollback
        self.executed: list[str] = []
        self.committed = False

    def __enter__(self) -> "_FakeNeonConn":
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def cursor(self) -> _FakeNeonCursor:
        return _FakeNeonCursor(self)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass


class _StubVercelAPI:
    """離線模擬 Vercel REST API（驗證 Header、路徑、Sensitive 型別、部分寫入失敗與刪除清理）。"""

    def __init__(
        self,
        *,
        user_status: int = 200,
        project_status: int = 200,
        project_name: str = APPROVED_CANARY_VERCEL_PROJECT_NAME,
        env_get_status: int = 200,
        fail_post_key: str | None = None,
        fail_post_status: int = 500,
        fail_post_exception: Exception | None = None,
        omit_created_id_for_key: str | None = None,
        downgrade_db_env_type_on_read: str | None = None,
        downgrade_env_type_by_key: Mapping[str, str] | None = None,
        override_targets_by_key_on_read: Mapping[str, list[str]] | None = None,
        fail_post_write_get: bool = False,
        fail_delete: bool = False,
        initial_envs: list[dict[str, Any]] | None = None,
    ) -> None:
        self.user_status = user_status
        self.project_status = project_status
        self.project_name = project_name
        self.env_get_status = env_get_status
        self.fail_post_key = fail_post_key
        self.fail_post_status = fail_post_status
        self.fail_post_exception = fail_post_exception
        self.omit_created_id_for_key = omit_created_id_for_key
        self.downgrade_db_env_type_on_read = downgrade_db_env_type_on_read
        self.downgrade_env_type_by_key = dict(downgrade_env_type_by_key or {})
        self.override_targets_by_key_on_read = dict(override_targets_by_key_on_read or {})
        self.fail_post_write_get = fail_post_write_get
        self.fail_delete = fail_delete
        self.envs: dict[str, dict[str, Any]] = {}
        for item in initial_envs or []:
            self.envs[str(item["id"])] = dict(item)
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []
        self._id_seq = 1
        self._post_written_any = False

    def __call__(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None = None,
        timeout_sec: float = 20.0,
    ) -> tuple[int, dict[str, Any]]:
        parsed_body = json.loads(body.decode("utf-8")) if body else None
        self.calls.append((method, url, parsed_body))
        if headers.get("Authorization") != f"Bearer {TEST_VERCEL_TOKEN}":
            return 401, {"error": {"code": "unauthorized"}}

        if method == "GET" and url == "https://api.vercel.com/v2/user":
            if self.user_status != 200:
                return self.user_status, {"error": {"code": "auth_error"}}
            return 200, {"user": {"id": "usr_test", "username": "sam052003"}}

        if method == "GET" and f"/v9/projects/{APPROVED_CANARY_VERCEL_PROJECT_ID}" in url:
            if self.project_status != 200:
                return self.project_status, {"error": {"code": "project_error"}}
            return 200, {"id": APPROVED_CANARY_VERCEL_PROJECT_ID, "name": self.project_name}

        if method == "GET" and f"/v10/projects/{APPROVED_CANARY_VERCEL_PROJECT_ID}/env?" in url:
            if self.env_get_status != 200:
                return self.env_get_status, {"error": {"code": "forbidden"}}
            if self.fail_post_write_get and self._post_written_any:
                return 500, {"error": {"code": "read_after_write_error"}}
            out_envs: list[dict[str, Any]] = []
            for item in self.envs.values():
                rec = dict(item)
                k_rec = str(rec.get("key") or "")
                if k_rec == "AIRGUARD_DATABASE_URL" and self.downgrade_db_env_type_on_read:
                    rec["type"] = self.downgrade_db_env_type_on_read
                if k_rec in self.downgrade_env_type_by_key:
                    rec["type"] = self.downgrade_env_type_by_key[k_rec]
                if k_rec in self.override_targets_by_key_on_read:
                    rec["target"] = list(self.override_targets_by_key_on_read[k_rec])
                out_envs.append(rec)
            return 200, {"envs": out_envs}

        if method == "POST" and f"/v10/projects/{APPROVED_CANARY_VERCEL_PROJECT_ID}/env?" in url:
            assert isinstance(parsed_body, dict)
            key = str(parsed_body["key"])
            if self.fail_post_key == key:
                if self.fail_post_exception is not None:
                    raise self.fail_post_exception
                return self.fail_post_status, {"error": {"code": "ENV_ALREADY_EXISTS" if self.fail_post_status == 409 else "upsert_failed"}}
            # 模擬非 upsert 時若已有同 key 拒絕覆寫
            is_upsert = "upsert=true" in url
            if not is_upsert and any(v.get("key") == key for v in self.envs.values()):
                return 409, {"error": {"code": "ENV_ALREADY_EXISTS"}}
            self._post_written_any = True
            eid = f"env_{self._id_seq}"
            self._id_seq += 1
            rec = {
                "id": eid,
                "key": key,
                "type": str(parsed_body["type"]),
                "target": list(parsed_body["target"]),
            }
            if rec["type"] == "plain":
                rec["value"] = str(parsed_body["value"])
            if is_upsert:
                for old_id in [k for k, v in self.envs.items() if v.get("key") == key]:
                    del self.envs[old_id]
            self.envs[eid] = rec
            if self.omit_created_id_for_key == key:
                return 200, {"created": {"key": key, "type": rec["type"]}}
            return 200, {"created": {"id": eid, "key": key, "type": rec["type"]}}

        if method == "DELETE" and f"/v10/projects/{APPROVED_CANARY_VERCEL_PROJECT_ID}/env/" in url:
            if self.fail_delete:
                return 500, {"error": {"code": "delete_failed"}}
            eid = url.split("/env/", 1)[1].split("?", 1)[0]
            self.envs.pop(eid, None)
            return 200, {"deleted": eid}

        return 404, {"error": {"code": "not_found"}}


class TestW6RealMLG4Integration(unittest.TestCase):
    # ------------------------------------------------------------------
    # P1：ml_runtime_ready 與部署綁定簽章 ml_live_verified 嚴格分離 + 六站端到端 + 7-Case Smoke
    # ------------------------------------------------------------------
    def test_phase_f_health_readiness_separation_attestation_lifecycle_and_6station_e2e(self) -> None:
        """P1：驗證 ml_runtime_ready vs ml_live_verified 嚴格分離、部署綁定 HMAC 驗收憑證、非 Linux／過期／篡改拒收與六站全流程。"""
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
            # Stage 1：僅 1 筆觀測（blocked_warmup）-> ml_runtime_ready=False, ml_live_verified=False
            _seed_store_hours(store, anchor_utc=anchor, hours_count=1)

            with (
                patch.dict(
                    "os.environ",
                    {
                        "MOENV_API_KEY": "stub_live_moenv_key_for_g4_test",
                        "AIRGUARD_CANARY_BLOB_READ_TOKEN": "stub_g4_private_blob_tok",
                        # 蓄意注入偽造布林環境變數，證明絕不能藉此把 ml_live_verified 改為 true
                        "AIRGUARD_ML_LIVE_VERIFIED": "true",
                        "ML_LIVE_VERIFIED": "1",
                    },
                    clear=False,
                ),
                patch("airguard.api.service.sys.platform", "linux"),
            ):
                svc = AirGuardAPIService(
                    default_mode="live",
                    model_bundle_dir=None,
                    private_model_runtime=runtime,
                    hourly_store=store,
                    now_fn=lambda: anchor,
                    env_file=Path("nonexistent_g4_test.env"),
                    health_freshness_cache_ttl_sec=0.0,
                    deployment_id="dpl_canary_v1",
                    attestation_hmac_key=TEST_ATTESTATION_HMAC_KEY,
                )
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

                # Stage 1 (blocked_warmup): runtime 尚未就緒，兩旗標皆為 False
                r_warm = client.get("/api/v1/health?mode=live", headers=hdr)
                self.assertEqual(r_warm.status_code, 200)
                rw = r_warm.json()["readiness"]
                self.assertEqual(rw["hourly_store_status"], "blocked_warmup")
                self.assertFalse(rw["hourly_history_fresh_verified"])
                self.assertTrue(rw["model_bundle_ready"])
                self.assertTrue(rw["manifest_pinned"])
                self.assertTrue(rw["linux_abi_verified"])
                self.assertFalse(rw["ml_runtime_ready"])
                self.assertFalse(rw["ml_live_verified"])
                self.assertEqual(rw["ml_live_verification_reason"], "runtime_not_ready")

                # Stage 2：補滿 6 小時新鮮觀測 -> ml_runtime_ready=True，但尚未完成雲端 7-Case Smoke 簽章，ml_live_verified 必須維持 False！
                _seed_store_hours(store, anchor_utc=anchor, hours_count=6)
                r_unattested = client.get("/api/v1/health?mode=live", headers=hdr)
                self.assertEqual(r_unattested.status_code, 200)
                ru = r_unattested.json()["readiness"]
                self.assertEqual(ru["hourly_store_status"], "ready_with_missing_long_lags")
                self.assertTrue(ru["hourly_history_fresh_verified"])
                self.assertTrue(ru["linux_abi_verified"])
                self.assertTrue(ru["ml_runtime_ready"])
                self.assertFalse(ru["ml_live_verified"])
                self.assertEqual(ru["ml_live_verification_reason"], "not_attested")

                r_ch_unatt = client.get("/api/v1/canary/health", headers=hdr)
                self.assertEqual(r_ch_unatt.status_code, 200)
                self.assertTrue(r_ch_unatt.json()["ml_runtime_ready"])
                self.assertFalse(r_ch_unatt.json()["ml_live_verified"])
                self.assertEqual(r_ch_unatt.json()["ml_live_verification_reason"], "not_attested")

                # Phase D：對臺中六站逐一驗證 AQI / History / 1-3-6h Forecast / Activity / 中文 Agent
                for sid in TAICHUNG_6:
                    with self.subTest(station_id=sid):
                        r_aqi = client.get(f"/api/v1/aqi?station_id={sid}&population_group=general&mode=live", headers=hdr)
                        self.assertEqual(r_aqi.status_code, 200)
                        self.assertFalse(r_aqi.json()["is_synthetic"])

                        r_hist = client.get(f"/api/v1/history?station_id={sid}&hours=24&mode=live", headers=hdr)
                        self.assertEqual(r_hist.status_code, 200)
                        self.assertEqual([s["source_id"] for s in r_hist.json()["sources"]], ["AQX_P_432"])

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

                # Stage 3：執行完整 7-Case Live ML Smoke（w6c_live_ml_smoke.py）並由真實 7/7 結果簽發部署綁定憑證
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

                valid_att = build_signed_live_smoke_attestation(
                    smoke_report=smoke,
                    deployment_id="dpl_canary_v1",
                    selected_manifest_sha256=bundle["selected_sha"],
                    parent_bundle_manifest_sha256=bundle["parent_sha"],
                    hmac_key=TEST_ATTESTATION_HMAC_KEY,
                    verified_at_utc=anchor.isoformat(),
                )
                svc._live_smoke_attestation_override = valid_att

                # 憑證生效後：ml_runtime_ready=True 且 ml_live_verified=True
                r_att = client.get("/api/v1/health?mode=live", headers=hdr)
                self.assertEqual(r_att.status_code, 200)
                ra = r_att.json()["readiness"]
                self.assertTrue(ra["ml_runtime_ready"])
                self.assertTrue(ra["ml_live_verified"])
                self.assertEqual(ra["ml_live_verification_reason"], "verified_7case_smoke")

                r_ch_att = client.get("/api/v1/canary/health", headers=hdr)
                self.assertEqual(r_ch_att.status_code, 200)
                self.assertTrue(r_ch_att.json()["ml_runtime_ready"])
                self.assertTrue(r_ch_att.json()["ml_live_verified"])
                self.assertEqual(r_ch_att.json()["ml_live_verification_reason"], "verified_7case_smoke")

                # Stage 4：新部署（VERCEL_DEPLOYMENT_ID 改變）-> 舊憑證立即失效，ml_live_verified=False
                svc._deployment_id_override = "dpl_canary_v2_new_rollout"
                r_redep = client.get("/api/v1/health?mode=live", headers=hdr).json()["readiness"]
                self.assertTrue(r_redep["ml_runtime_ready"])
                self.assertFalse(r_redep["ml_live_verified"])
                self.assertEqual(r_redep["ml_live_verification_reason"], "deployment_id_mismatch")
                svc._deployment_id_override = "dpl_canary_v1"

                # Stage 5：篡改 HMAC 簽章 -> 拒絕
                bad_sig_att = dict(valid_att)
                bad_sig_att["hmac_sha256"] = "0" * 64
                svc._live_smoke_attestation_override = bad_sig_att
                r_badsig = client.get("/api/v1/health?mode=live", headers=hdr).json()["readiness"]
                self.assertTrue(r_badsig["ml_runtime_ready"])
                self.assertFalse(r_badsig["ml_live_verified"])
                self.assertEqual(r_badsig["ml_live_verification_reason"], "attestation_signature_invalid")

                # Stage 6：模型 SHA256 不一致（以同金鑰簽發但指向錯誤 manifest SHA）-> 拒絕
                wrong_sha_att = build_signed_live_smoke_attestation(
                    smoke_report=smoke,
                    deployment_id="dpl_canary_v1",
                    selected_manifest_sha256="f" * 64,
                    parent_bundle_manifest_sha256=bundle["parent_sha"],
                    hmac_key=TEST_ATTESTATION_HMAC_KEY,
                    verified_at_utc=anchor.isoformat(),
                )
                svc._live_smoke_attestation_override = wrong_sha_att
                r_badsha = client.get("/api/v1/health?mode=live", headers=hdr).json()["readiness"]
                self.assertTrue(r_badsha["ml_runtime_ready"])
                self.assertFalse(r_badsha["ml_live_verified"])
                self.assertEqual(r_badsha["ml_live_verification_reason"], "model_manifest_sha_mismatch")
                svc._live_smoke_attestation_override = valid_att

                # Stage 7：非 Linux ABI（模擬 win32）-> 即使持有有效簽章，ml_runtime_ready 與 ml_live_verified 皆必為 False
                with patch("airguard.api.service.sys.platform", "win32"):
                    r_win = client.get("/api/v1/health?mode=live", headers=hdr).json()["readiness"]
                    self.assertFalse(r_win["linux_abi_verified"])
                    self.assertFalse(r_win["ml_runtime_ready"])
                    self.assertFalse(r_win["ml_live_verified"])
                    self.assertEqual(r_win["ml_live_verification_reason"], "runtime_not_ready")

                # Stage 8：觀測資料過期（伺服器前進 3 小時，> 2h）-> 即使持有有效簽章，兩旗標降級為 False 且 Forecast 必回 503
                svc._now_fn = lambda: anchor + timedelta(hours=3)
                r_stale_h = client.get("/api/v1/health?mode=live", headers=hdr).json()["readiness"]
                self.assertFalse(r_stale_h["hourly_history_fresh_verified"])
                self.assertFalse(r_stale_h["ml_runtime_ready"])
                self.assertFalse(r_stale_h["ml_live_verified"])
                self.assertEqual(r_stale_h["ml_live_verification_reason"], "runtime_not_ready")

                r_stale_fc = client.post(
                    "/api/v1/forecast",
                    json={"station_id": "32", "horizons": [1, 3, 6], "mode": "live"},
                    headers=hdr,
                )
                self.assertEqual(r_stale_fc.status_code, 503)
                self.assertEqual(r_stale_fc.json()["status"], "unavailable")

                # Stage 9：Synthetic Demo 相容性維持不變（不受 live attestation 影響）
                r_syn = client.get("/api/v1/health?mode=synthetic_demo", headers=hdr)
                self.assertEqual(r_syn.status_code, 200)
                rsyn = r_syn.json()["readiness"]
                self.assertFalse(rsyn["ml_runtime_ready"])
                self.assertFalse(rsyn["ml_live_verified"])
                self.assertEqual(rsyn["ml_live_verification_reason"], "synthetic_demo")
            store.close()

    def test_attestation_rejects_incomplete_or_synthetic_smoke_and_expired_timestamp(self) -> None:
        """P1 單元測試：未通過 7/7、合成模型或已過期之憑證一律拒絕。"""
        now = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
        incomplete_smoke = {
            "schema_version": "w6c.live_ml_smoke.v1",
            "overall_outcome": "degraded",
            "ml_live_verified": False,
            "observed_model_version": "w3-v1-real",
            "summary": {"passed": 6, "failed": 0, "blocked": 0, "degraded": 1},
        }
        with self.assertRaises(ValueError):
            build_signed_live_smoke_attestation(
                smoke_report=incomplete_smoke,
                deployment_id="dpl_1",
                selected_manifest_sha256="a" * 64,
                parent_bundle_manifest_sha256="b" * 64,
                hmac_key=TEST_ATTESTATION_HMAC_KEY,
            )

        syn_smoke = {
            "schema_version": "w6c.live_ml_smoke.v1",
            "overall_outcome": "passed",
            "ml_live_verified": True,
            "observed_model_version": "w3-synthetic-demo",
            "summary": {"passed": 7, "failed": 0, "blocked": 0, "degraded": 0},
        }
        with self.assertRaises(ValueError):
            build_signed_live_smoke_attestation(
                smoke_report=syn_smoke,
                deployment_id="dpl_1",
                selected_manifest_sha256="a" * 64,
                parent_bundle_manifest_sha256="b" * 64,
                hmac_key=TEST_ATTESTATION_HMAC_KEY,
            )

        ok_smoke = {
            "schema_version": "w6c.live_ml_smoke.v1",
            "overall_outcome": "passed",
            "ml_live_verified": True,
            "observed_model_version": "w3-v1-f25afb32-ffca6a0b",
            "executed_at_utc": (now - timedelta(days=45)).isoformat(),
            "summary": {"passed": 7, "failed": 0, "blocked": 0, "degraded": 0},
        }
        old_att = build_signed_live_smoke_attestation(
            smoke_report=ok_smoke,
            deployment_id="dpl_1",
            selected_manifest_sha256="a" * 64,
            parent_bundle_manifest_sha256="b" * 64,
            hmac_key=TEST_ATTESTATION_HMAC_KEY,
        )
        ok, reason = verify_live_ml_smoke_attestation(
            old_att,
            hmac_key=TEST_ATTESTATION_HMAC_KEY,
            current_deployment_id="dpl_1",
            loaded_model_version="w3-v1-f25afb32-ffca6a0b",
            loaded_selected_manifest_sha256="a" * 64,
            loaded_parent_manifest_sha256="b" * 64,
            server_now_utc=now,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "attestation_expired")

    # ------------------------------------------------------------------
    # P0：Neon Reader Pooled TLS + Vercel Canary Sensitive Env 安全交付、輪替前預檢與雙向回滾
    # ------------------------------------------------------------------
    def test_phase_c_neon_reader_vercel_canary_sensitive_delivery_success_and_zero_secret_leak(self) -> None:
        """P0：完整交付成功路徑（預檢→輪替→唯讀探針→Vercel Sensitive Env 寫入與寫後複查），且全程不洩漏密碼／DSN／Token。"""
        owner_dsn = f"postgresql://{EXPECTED_OWNER_ROLE}:owner_secret_pw_32chars_valid_01@{APPROVED_NEON_DIRECT_HOST}/{APPROVED_NEON_DATABASE}?sslmode=require"
        reader_pw = "R" * 43

        # 1) 僅允許 airguard_api_reader，拒絕修改 collector / migrator / owner
        for bad_role in ("airguard_collector", "airguard_migrator", "neondb_owner"):
            with self.assertRaises(NeonSetupValidationError) as ctx:
                build_reader_pooled_dsn(owner_dsn, reader_pw, target_role=bad_role)
            self.assertEqual(ctx.exception.code, "only_airguard_api_reader_role_allowed")

        pooled_dsn = build_reader_pooled_dsn(owner_dsn, reader_pw)
        self.assertIn(APPROVED_NEON_POOLED_HOST, pooled_dsn)
        self.assertIn("sslmode=require", pooled_dsn)

        conns: list[_FakeNeonConn] = []
        vercel_api = _StubVercelAPI()

        def _make_conn(dsn: str) -> _FakeNeonConn:
            c = _FakeNeonConn(dsn)
            conns.append(c)
            return c

        rep = run_neon_reader_setup(
            owner_dsn_raw=owner_dsn,
            confirmed_project_id=APPROVED_NEON_PROJECT_ID,
            connect_fn=_make_conn,
            password_generator=lambda: reader_pw,
            vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
            vercel_http_fn=vercel_api,
        )
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["mode"], "rotate_reader_pooled_tls_and_deliver_canary_env")
        self.assertEqual(rep["target_role_modified"], TARGET_READER_ROLE)
        self.assertFalse(rep["other_roles_modified"])
        rv = rep["reader_verification"]
        self.assertTrue(rv["reader_is_neon_pooler"])
        self.assertTrue(rv["reader_insert_blocked"])
        self.assertTrue(rv["reader_delete_blocked"])
        self.assertTrue(rv["reader_ddl_blocked"])
        self.assertTrue(rv["reader_audit_select_blocked"])

        vd = rep["vercel_delivery"]
        self.assertEqual(vd["vercel_project_id"], APPROVED_CANARY_VERCEL_PROJECT_ID)
        self.assertEqual(vd["vercel_project_name"], APPROVED_CANARY_VERCEL_PROJECT_NAME)
        self.assertEqual(vd["vercel_team_id"], APPROVED_VERCEL_TEAM_ID)
        self.assertTrue(vd["database_url_delivered_as_sensitive"])
        self.assertTrue(vd["postgres_auto_migrate_set_false"])
        self.assertTrue(vd["post_write_verified"])

        # 驗證實際 POST 給 Vercel 的內容（AUTO_MIGRATE=false 允許 upsert；AIRGUARD_DATABASE_URL 嚴格非 upsert 建立且為 sensitive）
        post_calls = [(u, body) for m, u, body in vercel_api.calls if m == "POST"]
        self.assertEqual(len(post_calls), 2)
        self.assertIn("upsert=true", post_calls[0][0])
        self.assertEqual(post_calls[0][1]["key"], "AIRGUARD_POSTGRES_AUTO_MIGRATE")
        self.assertEqual(post_calls[0][1]["value"], "false")
        self.assertEqual(post_calls[0][1]["type"], "plain")
        self.assertNotIn("upsert=true", post_calls[1][0])
        self.assertEqual(post_calls[1][1]["key"], "AIRGUARD_DATABASE_URL")
        self.assertEqual(post_calls[1][1]["type"], "sensitive")
        self.assertIn(APPROVED_NEON_POOLED_HOST, post_calls[1][1]["value"])
        self.assertIn(reader_pw, post_calls[1][1]["value"])
        self.assertTrue(vd["created_database_url_env_ownership_confirmed"])

        # 報表嚴格不含任何密碼、DSN、主機或 Vercel Token
        raw_rep = json.dumps(rep, ensure_ascii=False)
        for secret in (reader_pw, "owner_secret_pw", ".neon.tech", TEST_VERCEL_TOKEN):
            self.assertNotIn(secret, raw_rep)

    def test_phase_c_round2_existing_secret_fail_closed_and_ownership_only_cleanup(self) -> None:
        """Round 2 P1：Preflight 偵測既有 AIRGUARD_DATABASE_URL 必須 Fail-closed（零輪替、零覆寫、零刪除）；清理函式絕不刪除既有 Secret 或掃描同名變數。"""
        owner_dsn = f"postgresql://{EXPECTED_OWNER_ROLE}:owner_secret_pw_32chars_valid_01@{APPROVED_NEON_DIRECT_HOST}/{APPROVED_NEON_DATABASE}?sslmode=require"
        reader_pw = "R" * 43

        def _forbid_db_connect(dsn: str) -> Any:
            raise AssertionError("既有 AIRGUARD_DATABASE_URL 存在時，必須於 Preflight 即刻中止，絕不可連線 Neon 或輪替密碼！")

        api_existing = _StubVercelAPI(
            initial_envs=[
                {"id": "env_preexisting_db_001", "key": "AIRGUARD_DATABASE_URL", "type": "sensitive", "target": ["preview", "production"]},
            ]
        )
        with self.assertRaises(NeonSetupValidationError) as ctx_exist:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=_forbid_db_connect,
                password_generator=lambda: reader_pw,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_existing,
            )
        self.assertEqual(ctx_exist.exception.code, "existing_canary_database_url_requires_controlled_rotation")
        self.assertIsNotNone(ctx_exist.exception.recovery)
        self.assertFalse(ctx_exist.exception.recovery["password_rotated_before_failure"])
        self.assertTrue(ctx_exist.exception.recovery["preexisting_secret_untouched"])
        # 驗證既有 Secret 完全未被覆寫或刪除（零 POST、零 DELETE）
        self.assertEqual([m for m, _u, _b in api_existing.calls if m in ("POST", "DELETE")], [])
        self.assertIn("env_preexisting_db_001", api_existing.envs)

        # 直接單元測試 cleanup_vercel_canary_database_url：拒絕刪除 preexisting ID 且絕不發送 GET /env 掃描
        api_cleanup = _StubVercelAPI(
            initial_envs=[
                {"id": "env_preexisting_db_001", "key": "AIRGUARD_DATABASE_URL", "type": "sensitive", "target": ["preview"]},
                {"id": "env_this_run_002", "key": "AIRGUARD_DATABASE_URL", "type": "sensitive", "target": ["preview"]},
            ]
        )
        ok_refused, del_cnt_refused = cleanup_vercel_canary_database_url(
            project_id=APPROVED_CANARY_VERCEL_PROJECT_ID,
            team_id=APPROVED_VERCEL_TEAM_ID,
            vercel_token=TEST_VERCEL_TOKEN,
            created_env_ids=["env_preexisting_db_001"],
            preexisting_env_ids=["env_preexisting_db_001"],
            http_fn=api_cleanup,
        )
        self.assertFalse(ok_refused)
        self.assertEqual(del_cnt_refused, 0)
        self.assertEqual(api_cleanup.calls, [])
        self.assertIn("env_preexisting_db_001", api_cleanup.envs)

        # 僅刪除本次建立且已確認歸屬之 env_this_run_002，完全不碰 env_preexisting_db_001 且零 GET 掃描
        ok_owned, del_cnt_owned = cleanup_vercel_canary_database_url(
            project_id=APPROVED_CANARY_VERCEL_PROJECT_ID,
            team_id=APPROVED_VERCEL_TEAM_ID,
            vercel_token=TEST_VERCEL_TOKEN,
            created_env_ids=["env_this_run_002"],
            preexisting_env_ids=["env_preexisting_db_001"],
            http_fn=api_cleanup,
        )
        self.assertTrue(ok_owned)
        self.assertEqual(del_cnt_owned, 1)
        self.assertEqual([m for m, _u, _b in api_cleanup.calls], ["DELETE"])
        self.assertIn("env_preexisting_db_001", api_cleanup.envs)
        self.assertNotIn("env_this_run_002", api_cleanup.envs)

    def test_phase_c_preflight_allowlist_and_auth_fail_closed_before_neon_rotation(self) -> None:
        """P0：正式 Production ID、非法 Team／Target、缺少 Vercel 登入或 401/403 權限不足，一律在碰觸 Neon 之前 Fail-Closed！"""
        owner_dsn = f"postgresql://{EXPECTED_OWNER_ROLE}:owner_secret_pw_32chars_valid_01@{APPROVED_NEON_DIRECT_HOST}/{APPROVED_NEON_DATABASE}?sslmode=require"
        reader_pw = "R" * 43

        def _forbid_db_connect(dsn: str) -> Any:
            raise AssertionError("Vercel 白名單或權限預檢失敗時，絕對不可連線 Neon 或輪替密碼！")

        # 1) 明文禁止任何正式 Production Vercel Project ID
        for prod_pid in sorted(FORBIDDEN_PRODUCTION_PROJECT_IDS):
            with self.assertRaises(NeonSetupValidationError) as ctx:
                run_neon_reader_setup(
                    owner_dsn_raw=owner_dsn,
                    confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                    vercel_project_id=prod_pid,
                    connect_fn=_forbid_db_connect,
                    password_generator=lambda: reader_pw,
                    vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                    vercel_http_fn=_StubVercelAPI(),
                )
            self.assertEqual(ctx.exception.code, "production_vercel_project_forbidden")

        # 2) 非白名單 Project / Team / Target
        with self.assertRaises(NeonSetupValidationError) as ctx_proj:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                vercel_project_id="prj_unknown_project_id",
                connect_fn=_forbid_db_connect,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=_StubVercelAPI(),
            )
        self.assertEqual(ctx_proj.exception.code, "disallowed_vercel_project_id")

        with self.assertRaises(NeonSetupValidationError) as ctx_team:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                vercel_team_id="team_other_unapproved",
                connect_fn=_forbid_db_connect,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=_StubVercelAPI(),
            )
        self.assertEqual(ctx_team.exception.code, "disallowed_vercel_team_id")

        with self.assertRaises(NeonSetupValidationError) as ctx_tgt:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                vercel_targets=("staging",),
                connect_fn=_forbid_db_connect,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=_StubVercelAPI(),
            )
        self.assertEqual(ctx_tgt.exception.code, "disallowed_vercel_env_target")

        # 3) 缺少 Vercel 登入 Token（Fail-Closed，零 DB 連線）
        def _missing_token() -> str:
            raise NeonSetupValidationError("missing_vercel_auth_token")

        with self.assertRaises(NeonSetupValidationError) as ctx_notok:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=_forbid_db_connect,
                vercel_token_fn=_missing_token,
                vercel_http_fn=_StubVercelAPI(),
            )
        self.assertEqual(ctx_notok.exception.code, "missing_vercel_auth_token")

        # 4) Vercel 401（Token 過期）與 403（缺少環境變數權限）皆於輪替前中止
        with self.assertRaises(NeonSetupValidationError) as ctx_401:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=_forbid_db_connect,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=_StubVercelAPI(user_status=401),
            )
        self.assertEqual(ctx_401.exception.code, "vercel_auth_failed")

        with self.assertRaises(NeonSetupValidationError) as ctx_403:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=_forbid_db_connect,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=_StubVercelAPI(env_get_status=403),
            )
        self.assertEqual(ctx_403.exception.code, "vercel_env_permission_denied")

    def test_phase_c_partial_delivery_failure_and_rollback_and_rollback_failure_modes(self) -> None:
        """P0 + Round 2 P1：涵蓋確定拒收（409）、API Timeout、HTTP 500 狀態不明、缺歸屬 ID、寫後驗證失敗與雙重回滾失敗之非破壞性契約。"""
        owner_dsn = f"postgresql://{EXPECTED_OWNER_ROLE}:owner_secret_pw_32chars_valid_01@{APPROVED_NEON_DIRECT_HOST}/{APPROVED_NEON_DATABASE}?sslmode=require"
        reader_pw = "R" * 43

        # 情境 A1：確定性部分寫入失敗（AUTO_MIGRATE 成功，但 AIRGUARD_DATABASE_URL 遇並發衝突 409）-> 零 DELETE、安全回滾 Neon PASSWORD NULL
        conns_a1: list[_FakeNeonConn] = []
        api_a1 = _StubVercelAPI(fail_post_key="AIRGUARD_DATABASE_URL", fail_post_status=409)
        with self.assertRaises(NeonSetupValidationError) as ctx_a1:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=lambda dsn: (conns_a1.append(_FakeNeonConn(dsn)) or conns_a1[-1]),
                password_generator=lambda: reader_pw,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_a1,
            )
        self.assertEqual(ctx_a1.exception.code, "canary_database_url_already_exists_concurrent")
        rec_a1 = ctx_a1.exception.recovery
        self.assertTrue(rec_a1["vercel_auto_migrate_written"])
        self.assertFalse(rec_a1["vercel_database_url_written"])
        self.assertFalse(rec_a1["vercel_write_state_indeterminate"])
        self.assertFalse(rec_a1["vercel_cleanup_attempted"])
        self.assertEqual(rec_a1["vercel_cleanup_skipped_reason"], "no_created_database_url_owned_by_this_run")
        self.assertEqual([m for m, _u, _b in api_a1.calls if m == "DELETE"], [])
        self.assertTrue(rec_a1["db_rollback_succeeded"])
        self.assertFalse(rec_a1["partial_state_manual_action_required"])
        self.assertTrue(any("PASSWORD NULL" in stmt for stmt in conns_a1[-1].executed))

        # 情境 A2（Round 2 P1）：Vercel API Timeout -> 寫入狀態不明，嚴禁盲刪任何同名 Secret，回滾 Neon 並提供脫敏人工復原指示
        conns_to: list[_FakeNeonConn] = []
        api_to = _StubVercelAPI(
            fail_post_key="AIRGUARD_DATABASE_URL",
            fail_post_exception=TimeoutError("simulated_vercel_post_timeout"),
        )
        with self.assertRaises(NeonSetupValidationError) as ctx_to:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=lambda dsn: (conns_to.append(_FakeNeonConn(dsn)) or conns_to[-1]),
                password_generator=lambda: reader_pw,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_to,
            )
        self.assertEqual(ctx_to.exception.code, "vercel_database_url_write_timeout_or_network_error")
        rec_to = ctx_to.exception.recovery
        self.assertTrue(rec_to["vercel_write_state_indeterminate"])
        self.assertFalse(rec_to["vercel_database_url_ownership_confirmed"])
        self.assertFalse(rec_to["vercel_cleanup_attempted"])
        self.assertEqual(rec_to["vercel_cleanup_skipped_reason"], "indeterminate_write_or_unconfirmed_ownership")
        self.assertEqual([m for m, _u, _b in api_to.calls if m == "DELETE"], [])
        self.assertTrue(rec_to["db_rollback_succeeded"])
        self.assertTrue(rec_to["partial_state_manual_action_required"])
        self.assertEqual(rec_to["next_action"], "manual_verify_canary_database_url_and_reconcile_required")
        self.assertTrue(bool(rec_to.get("manual_recovery_guidance")))
        raw_rec_to = json.dumps(rec_to, ensure_ascii=False)
        for secret in (reader_pw, "owner_secret_pw", ".neon.tech", TEST_VERCEL_TOKEN):
            self.assertNotIn(secret, raw_rec_to)

        # 情境 A3（Round 2 P1）：POST HTTP 500 與 200 但缺 created.id（無法確認資源歸屬）-> 皆為不確定狀態、零盲刪、要求脫敏人工復原
        for label, api_uncertain, expected_code in (
            ("http_500", _StubVercelAPI(fail_post_key="AIRGUARD_DATABASE_URL", fail_post_status=500), "vercel_database_url_write_indeterminate_http_error"),
            ("missing_created_id", _StubVercelAPI(omit_created_id_for_key="AIRGUARD_DATABASE_URL"), "vercel_database_url_created_id_unconfirmed"),
        ):
            with self.subTest(indeterminate_case=label):
                conns_u: list[_FakeNeonConn] = []
                with self.assertRaises(NeonSetupValidationError) as ctx_u:
                    run_neon_reader_setup(
                        owner_dsn_raw=owner_dsn,
                        confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                        connect_fn=lambda dsn, bag=conns_u: (bag.append(_FakeNeonConn(dsn)) or bag[-1]),
                        password_generator=lambda: reader_pw,
                        vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                        vercel_http_fn=api_uncertain,
                    )
                self.assertEqual(ctx_u.exception.code, expected_code)
                rec_u = ctx_u.exception.recovery
                self.assertTrue(rec_u["vercel_write_state_indeterminate"])
                self.assertFalse(rec_u["vercel_cleanup_attempted"])
                self.assertEqual([m for m, _u, _b in api_uncertain.calls if m == "DELETE"], [])
                self.assertTrue(rec_u["db_rollback_succeeded"])
                self.assertTrue(rec_u["partial_state_manual_action_required"])
                self.assertEqual(rec_u["next_action"], "manual_verify_canary_database_url_and_reconcile_required")

        # 情境 B：AIRGUARD_DATABASE_URL 寫入並確認本次建立 ID，但寫後複查發現被降級為 plain -> 僅刪除本次確切 ID（無 GET 掃描）並回滾 Neon PASSWORD NULL
        conns_b: list[_FakeNeonConn] = []
        api_b = _StubVercelAPI(downgrade_db_env_type_on_read="plain")
        with self.assertRaises(NeonSetupValidationError) as ctx_b:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=lambda dsn: (conns_b.append(_FakeNeonConn(dsn)) or conns_b[-1]),
                password_generator=lambda: reader_pw,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_b,
            )
        self.assertEqual(ctx_b.exception.code, "vercel_database_url_not_confirmed_sensitive")
        rec_b = ctx_b.exception.recovery
        self.assertTrue(rec_b["vercel_database_url_written"])
        self.assertTrue(rec_b["vercel_database_url_ownership_confirmed"])
        self.assertTrue(rec_b["vercel_cleanup_attempted"])
        self.assertTrue(rec_b["vercel_cleanup_succeeded"])
        self.assertEqual(rec_b["vercel_database_url_env_deleted_count"], 1)
        self.assertTrue(rec_b["db_rollback_succeeded"])
        self.assertFalse(rec_b["partial_state_manual_action_required"])
        # 驗證清理期僅直接發送 1 次精確 DELETE，未額外掃描 GET /env
        get_env_calls_b = [u for m, u, _b in api_b.calls if m == "GET" and "/env?" in u]
        self.assertEqual(len(get_env_calls_b), 2)  # 僅 Preflight 1 次 + 寫後複查 1 次
        self.assertFalse(any(v["key"] == "AIRGUARD_DATABASE_URL" for v in api_b.envs.values()))

        # 情境 C：雙重回滾失敗（已確認歸屬 ID 之刪除回 500 + Neon 回滾拋錯）-> 明確回報 partial_state_manual_action_required=True 且零秘密洩漏
        conns_c: list[_FakeNeonConn] = []
        api_c = _StubVercelAPI(fail_post_write_get=True, fail_delete=True)
        with self.assertRaises(NeonSetupValidationError) as ctx_c:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=lambda dsn: (conns_c.append(_FakeNeonConn(dsn, fail_rollback=True)) or conns_c[-1]),
                password_generator=lambda: reader_pw,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_c,
            )
        self.assertEqual(ctx_c.exception.code, "vercel_env_post_write_verification_failed")
        rec_c = ctx_c.exception.recovery
        self.assertTrue(rec_c["vercel_database_url_ownership_confirmed"])
        self.assertTrue(rec_c["vercel_cleanup_attempted"])
        self.assertFalse(rec_c["vercel_cleanup_succeeded"])
        self.assertTrue(rec_c["db_rollback_attempted"])
        self.assertFalse(rec_c["db_rollback_succeeded"])
        self.assertTrue(rec_c["partial_state_manual_action_required"])
        self.assertEqual(rec_c["next_action"], "manual_reconcile_neon_role_and_canary_env_required")
        raw_rec_c = json.dumps(rec_c, ensure_ascii=False)
        for secret in (reader_pw, "owner_secret_pw", ".neon.tech", TEST_VERCEL_TOKEN):
            self.assertNotIn(secret, raw_rec_c)

        # 情境 D：唯讀探針發現 reader 意外允許 INSERT -> 必須於寫入 Vercel 之前 fail-closed、零 DELETE 並回滾 Neon PASSWORD NULL
        conns_d: list[_FakeNeonConn] = []
        api_d = _StubVercelAPI()
        with self.assertRaises(NeonSetupValidationError) as ctx_d:
            run_neon_reader_setup(
                owner_dsn_raw=owner_dsn,
                confirmed_project_id=APPROVED_NEON_PROJECT_ID,
                connect_fn=lambda dsn: (
                    conns_d.append(_FakeNeonConn(dsn, allow_illegal_insert=(TARGET_READER_ROLE in dsn))) or conns_d[-1]
                ),
                password_generator=lambda: reader_pw,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_d,
            )
        self.assertEqual(ctx_d.exception.code, "reader_unexpectedly_allowed_insert")
        self.assertTrue(ctx_d.exception.recovery["db_rollback_succeeded"])
        self.assertEqual([m for m, _u, _b in api_d.calls if m in ("POST", "DELETE")], [])

    def test_phase_c_cli_main_wires_vercel_canary_delivery_and_rejects_secret_cli_flags(self) -> None:
        """P0：驗證 CLI main() 實際串接 Vercel Canary Sensitive Env 交付，並拒絕 --dsn/--password/--token 命令列參數。"""
        owner_dsn = f"postgresql://{EXPECTED_OWNER_ROLE}:owner_secret_pw_32chars_valid_01@{APPROVED_NEON_DIRECT_HOST}/{APPROVED_NEON_DATABASE}?sslmode=require"
        reader_pw = "R" * 43
        api = _StubVercelAPI()
        out_buf = io.StringIO()
        err_buf = io.StringIO()

        with (
            patch.object(reader_setup_mod, "load_vercel_cli_token", return_value=TEST_VERCEL_TOKEN),
            patch.object(reader_setup_mod, "_default_vercel_http", side_effect=api),
            patch.object(reader_setup_mod, "_default_pg_connect", side_effect=lambda dsn: _FakeNeonConn(dsn)),
            patch.object(reader_setup_mod, "generate_collector_password", return_value=reader_pw),
            patch("builtins.input", return_value=APPROVED_NEON_PROJECT_ID),
            patch("getpass.getpass", return_value=owner_dsn),
            redirect_stdout(out_buf),
            redirect_stderr(err_buf),
        ):
            rc = reader_setup_mod.main([])

        self.assertEqual(rc, 0, msg=err_buf.getvalue())
        self.assertEqual(err_buf.getvalue().strip(), "")
        stdout_text = out_buf.getvalue()
        for secret in (reader_pw, "owner_secret_pw", ".neon.tech", TEST_VERCEL_TOKEN):
            self.assertNotIn(secret, stdout_text)
        self.assertIn('"database_url_delivered_as_sensitive": true', stdout_text)
        self.assertIn('"postgres_auto_migrate_set_false": true', stdout_text)
        self.assertTrue(any(v["key"] == "AIRGUARD_DATABASE_URL" and v["type"] == "sensitive" for v in api.envs.values()))

        # 嚴禁 CLI 接收明文敏感參數（argparse 應直接拒絕）
        for bad_flag in ("--dsn", "--password", "--token"):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as se:
                    reader_setup_mod.main([bad_flag, "should_not_be_accepted"])
                self.assertEqual(se.exception.code, 2)

    def test_mission_c_moenv_canary_masked_setup_validation_allowlist_and_zero_leak(self) -> None:
        """Mission C + PR #62 R1 P1：驗證隔離 Canary MOENV_API_KEY 完整非破壞性契約（首次非覆寫交付、既有 Secret Fail-Closed、409 並發、Timeout/5xx/缺 ID 不確定狀態、寫後型別與目標範圍驗證失敗及零密鑰洩漏）。"""
        from scripts import w6_realml_g4_moenv_canary_setup as moenv_setup_mod

        fake_valid_key = "11111111-2222-3333-4444-555555555555"
        anchor = datetime(2026, 12, 25, 16, 0, 0, tzinfo=UTC)

        class _GoodMOENVClient(_StubLiveMOENVClient):
            def fetch(self, dataset_id: str, *, limit: int = 1000, offset: int = 0, timeout: float | None = None) -> dict[str, Any]:
                if dataset_id == "AQX_P_13":
                    return {
                        "records": [
                            {
                                "siteid": "32",
                                "sitename": "西屯",
                                "county": "臺中市",
                                "itemengname": "PM2.5",
                                "itemunit": "μg/m3",
                                "monitordate": "2026-12-24",
                                "monitorvalue00": "15",
                                "monitorvalue01": "16",
                            }
                        ]
                    }
                return super().fetch(dataset_id, limit=limit, offset=offset, timeout=timeout)

        class _RevokedMOENVClient:
            def fetch(self, dataset_id: str, *, limit: int = 1000, offset: int = 0, timeout: float | None = None) -> dict[str, Any]:
                from airguard.moenv import FetchError

                raise FetchError("該 API KEY 不存在或已失效。")

        # 1) 首次乾淨交付：必須使用非覆寫 POST（無 upsert=true）、核對確切 created.id、sensitive 型別與 preview/production 目標，零金鑰洩漏
        api_ok = _StubVercelAPI()
        rep = moenv_setup_mod.run_canary_moenv_key_setup(
            moenv_api_key_raw=fake_valid_key,
            client_factory=lambda _k: _GoodMOENVClient(anchor_utc=anchor),
            vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
            vercel_http_fn=api_ok,
        )
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["mode"], "validate_and_create_canary_moenv_key")
        self.assertTrue(rep["created_moenv_env_ownership_confirmed"])
        self.assertTrue(bool(rep["created_moenv_env_id"]))
        self.assertTrue(rep["moenv_key_delivered_as_sensitive"])
        self.assertTrue(rep["post_write_verified"])
        self.assertEqual(rep["vercel_targets"], ["preview", "production"])
        post_calls_ok = [(u, b) for m, u, b in api_ok.calls if m == "POST"]
        self.assertEqual(len(post_calls_ok), 1)
        self.assertNotIn("upsert=true", post_calls_ok[0][0])
        self.assertEqual(post_calls_ok[0][1]["type"], "sensitive")
        self.assertEqual(post_calls_ok[0][1]["target"], ["preview", "production"])
        raw_rep = json.dumps(rep, ensure_ascii=False)
        self.assertNotIn(fake_valid_key, raw_rep)
        self.assertNotIn(TEST_VERCEL_TOKEN, raw_rep)

        # 2) 既有 MOENV_API_KEY 保護：Preflight GET /env 偵測既有 Secret 必直接 Fail-Closed（零 POST、零 DELETE、零上游呼叫、原 Secret 完好）
        api_existing = _StubVercelAPI(
            initial_envs=[
                {"id": "env_preexisting_moenv_99", "key": "MOENV_API_KEY", "type": "sensitive", "target": ["preview", "production"]},
            ]
        )
        moenv_called = [0]

        def _forbid_moenv_call(_k: str) -> Any:
            moenv_called[0] += 1
            raise AssertionError("既有 MOENV_API_KEY 存在時必於 Preflight 即刻中止，不應進行後續寫入流程！")

        with self.assertRaises(NeonSetupValidationError) as ctx_exist:
            moenv_setup_mod.run_canary_moenv_key_setup(
                moenv_api_key_raw=fake_valid_key,
                client_factory=_forbid_moenv_call,
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_existing,
            )
        self.assertEqual(ctx_exist.exception.code, "existing_canary_moenv_key_requires_controlled_rotation")
        self.assertTrue(ctx_exist.exception.recovery["preexisting_secret_untouched"])
        self.assertEqual(moenv_called[0], 0)
        self.assertEqual([m for m, _u, _b in api_existing.calls if m in ("POST", "DELETE")], [])
        self.assertIn("env_preexisting_moenv_99", api_existing.envs)

        # 3) 409 並發衝突（Preflight 通過後另一操作者先建立）：確定未建立，零 DELETE、partial_state_manual_action_required=False
        api_409 = _StubVercelAPI(fail_post_key="MOENV_API_KEY", fail_post_status=409)
        with self.assertRaises(NeonSetupValidationError) as ctx_409:
            moenv_setup_mod.run_canary_moenv_key_setup(
                moenv_api_key_raw=fake_valid_key,
                client_factory=lambda _k: _GoodMOENVClient(anchor_utc=anchor),
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_409,
            )
        self.assertEqual(ctx_409.exception.code, "canary_moenv_key_already_exists_concurrent")
        self.assertFalse(ctx_409.exception.recovery["vercel_write_state_indeterminate"])
        self.assertFalse(ctx_409.exception.recovery["vercel_cleanup_attempted"])
        self.assertFalse(ctx_409.exception.recovery["partial_state_manual_action_required"])
        self.assertEqual([m for m, _u, _b in api_409.calls if m == "DELETE"], [])

        # 4) API Timeout、HTTP 500、缺少 created.id（結果不確定）：嚴禁盲刪、不報告成功、輸出脫敏人工復原指示且零 Secret 洩漏
        for label, api_unc, expected_code in (
            ("timeout", _StubVercelAPI(fail_post_key="MOENV_API_KEY", fail_post_exception=TimeoutError("simulated_timeout")), "vercel_moenv_key_write_timeout_or_network_error"),
            ("http_500", _StubVercelAPI(fail_post_key="MOENV_API_KEY", fail_post_status=500), "vercel_moenv_key_write_indeterminate_http_error"),
            ("missing_created_id", _StubVercelAPI(omit_created_id_for_key="MOENV_API_KEY"), "vercel_moenv_key_created_id_unconfirmed"),
        ):
            with self.subTest(indeterminate=label):
                with self.assertRaises(NeonSetupValidationError) as ctx_u:
                    moenv_setup_mod.run_canary_moenv_key_setup(
                        moenv_api_key_raw=fake_valid_key,
                        client_factory=lambda _k: _GoodMOENVClient(anchor_utc=anchor),
                        vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                        vercel_http_fn=api_unc,
                    )
                self.assertEqual(ctx_u.exception.code, expected_code)
                rec = ctx_u.exception.recovery
                self.assertTrue(rec["vercel_write_state_indeterminate"])
                self.assertFalse(rec["vercel_cleanup_attempted"])
                self.assertTrue(rec["partial_state_manual_action_required"])
                self.assertTrue(bool(rec["manual_recovery_guidance"]))
                self.assertEqual([m for m, _u, _b in api_unc.calls if m == "DELETE"], [])
                raw_rec = json.dumps(rec, ensure_ascii=False)
                self.assertNotIn(fake_valid_key, raw_rec)
                self.assertNotIn(TEST_VERCEL_TOKEN, raw_rec)

        # 5) 寫後驗證失敗（被降級為 plain、缺少 production target、或寫後 GET 500 + DELETE 500）：僅刪除本次確切歸屬 ID（無額外 GET 掃描）
        api_plain = _StubVercelAPI(downgrade_env_type_by_key={"MOENV_API_KEY": "plain"})
        with self.assertRaises(NeonSetupValidationError) as ctx_plain:
            moenv_setup_mod.run_canary_moenv_key_setup(
                moenv_api_key_raw=fake_valid_key,
                client_factory=lambda _k: _GoodMOENVClient(anchor_utc=anchor),
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_plain,
            )
        self.assertEqual(ctx_plain.exception.code, "vercel_moenv_key_not_confirmed_sensitive")
        self.assertTrue(ctx_plain.exception.recovery["vercel_cleanup_attempted"])
        self.assertTrue(ctx_plain.exception.recovery["vercel_cleanup_succeeded"])
        self.assertEqual(ctx_plain.exception.recovery["vercel_moenv_key_env_deleted_count"], 1)
        self.assertFalse(ctx_plain.exception.recovery["partial_state_manual_action_required"])
        self.assertEqual(len([u for m, u, _b in api_plain.calls if m == "GET" and "/env?" in u]), 2)
        self.assertEqual(api_plain.envs, {})

        api_bad_tgt = _StubVercelAPI(override_targets_by_key_on_read={"MOENV_API_KEY": ["preview"]})
        with self.assertRaises(NeonSetupValidationError) as ctx_tgt:
            moenv_setup_mod.run_canary_moenv_key_setup(
                moenv_api_key_raw=fake_valid_key,
                client_factory=lambda _k: _GoodMOENVClient(anchor_utc=anchor),
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_bad_tgt,
            )
        self.assertEqual(ctx_tgt.exception.code, "vercel_moenv_key_targets_mismatch")
        self.assertEqual(ctx_tgt.exception.recovery["vercel_moenv_key_env_deleted_count"], 1)
        self.assertEqual(api_bad_tgt.envs, {})

        api_extra_tgt = _StubVercelAPI(override_targets_by_key_on_read={"MOENV_API_KEY": ["preview", "production", "development"]})
        with self.assertRaises(NeonSetupValidationError) as ctx_etgt:
            moenv_setup_mod.run_canary_moenv_key_setup(
                moenv_api_key_raw=fake_valid_key,
                client_factory=lambda _k: _GoodMOENVClient(anchor_utc=anchor),
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_extra_tgt,
            )
        self.assertEqual(ctx_etgt.exception.code, "vercel_moenv_key_targets_mismatch")
        self.assertEqual(ctx_etgt.exception.recovery["vercel_moenv_key_env_deleted_count"], 1)
        self.assertEqual(api_extra_tgt.envs, {})

        # 直接測試 cleanup_owned_canary_moenv_env：嚴禁刪除 preexisting ID（零 DELETE）
        api_pre_guard = _StubVercelAPI(
            initial_envs=[
                {"id": "env_preexisting_moenv_99", "key": "MOENV_API_KEY", "type": "sensitive", "target": ["preview", "production"]},
            ]
        )
        ok_clean, del_cnt = moenv_setup_mod.cleanup_owned_canary_moenv_env(
            project_id=APPROVED_CANARY_VERCEL_PROJECT_ID,
            team_id=APPROVED_VERCEL_TEAM_ID,
            vercel_token=TEST_VERCEL_TOKEN,
            created_env_ids=["env_preexisting_moenv_99"],
            preexisting_env_ids=["env_preexisting_moenv_99"],
            http_fn=api_pre_guard,
        )
        self.assertFalse(ok_clean)
        self.assertEqual(del_cnt, 0)
        self.assertEqual([m for m, _u, _b in api_pre_guard.calls if m == "DELETE"], [])
        self.assertIn("env_preexisting_moenv_99", api_pre_guard.envs)

        api_del_fail = _StubVercelAPI(fail_post_write_get=True, fail_delete=True)
        with self.assertRaises(NeonSetupValidationError) as ctx_df:
            moenv_setup_mod.run_canary_moenv_key_setup(
                moenv_api_key_raw=fake_valid_key,
                client_factory=lambda _k: _GoodMOENVClient(anchor_utc=anchor),
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_del_fail,
            )
        self.assertEqual(ctx_df.exception.code, "vercel_env_post_write_verification_failed")
        self.assertTrue(ctx_df.exception.recovery["vercel_cleanup_attempted"])
        self.assertFalse(ctx_df.exception.recovery["vercel_cleanup_succeeded"])
        self.assertTrue(ctx_df.exception.recovery["partial_state_manual_action_required"])

        # 6) 禁止寫入正式 Production 專案 ID、失效金鑰於寫入前拒絕、CLI main() 零金鑰輸出並拒絕明文參數
        for prod_pid in sorted(FORBIDDEN_PRODUCTION_PROJECT_IDS):
            with self.assertRaises(NeonSetupValidationError) as ctx_p:
                moenv_setup_mod.run_canary_moenv_key_setup(
                    moenv_api_key_raw=fake_valid_key,
                    vercel_project_id=prod_pid,
                    client_factory=lambda _k: _GoodMOENVClient(anchor_utc=anchor),
                    vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                    vercel_http_fn=_StubVercelAPI(),
                )
            self.assertEqual(ctx_p.exception.code, "production_vercel_project_forbidden")

        api_rev = _StubVercelAPI()
        with self.assertRaises(NeonSetupValidationError) as ctx_r:
            moenv_setup_mod.run_canary_moenv_key_setup(
                moenv_api_key_raw=fake_valid_key,
                client_factory=lambda _k: _RevokedMOENVClient(),
                vercel_token_fn=lambda: TEST_VERCEL_TOKEN,
                vercel_http_fn=api_rev,
            )
        self.assertEqual(ctx_r.exception.code, "moenv_api_key_upstream_verification_failed")
        self.assertEqual([m for m, _u, _b in api_rev.calls if m == "POST"], [])

        # CLI main() 端到端測試（成功 stdout 與失敗 stderr 均零金鑰洩漏）
        api_cli_ok = _StubVercelAPI()
        out_cli, err_cli = io.StringIO(), io.StringIO()
        with (
            patch.object(moenv_setup_mod, "load_vercel_cli_token", return_value=TEST_VERCEL_TOKEN),
            patch.object(moenv_setup_mod, "_default_vercel_http", side_effect=api_cli_ok),
            patch.object(moenv_setup_mod, "MOENVClient", side_effect=lambda api_key, timeout=15.0: _GoodMOENVClient(anchor_utc=anchor)),
            patch("getpass.getpass", return_value=fake_valid_key),
            redirect_stdout(out_cli),
            redirect_stderr(err_cli),
        ):
            rc_cli = moenv_setup_mod.main([])
        self.assertEqual(rc_cli, 0, msg=err_cli.getvalue())
        self.assertNotIn(fake_valid_key, out_cli.getvalue())
        self.assertNotIn(TEST_VERCEL_TOKEN, out_cli.getvalue())
        self.assertIn('"post_write_verified": true', out_cli.getvalue())

        out_cli_err, err_cli_err = io.StringIO(), io.StringIO()
        with (
            patch.object(moenv_setup_mod, "load_vercel_cli_token", return_value=TEST_VERCEL_TOKEN),
            patch.object(moenv_setup_mod, "_default_vercel_http", side_effect=api_cli_ok),
            patch("getpass.getpass", return_value=fake_valid_key),
            redirect_stdout(out_cli_err),
            redirect_stderr(err_cli_err),
        ):
            rc_cli_exist = moenv_setup_mod.main([])
        self.assertEqual(rc_cli_exist, 1)
        self.assertIn("existing_canary_moenv_key_requires_controlled_rotation", err_cli_err.getvalue())
        self.assertNotIn(fake_valid_key, err_cli_err.getvalue())
        self.assertNotIn(TEST_VERCEL_TOKEN, err_cli_err.getvalue())

        for bad_flag in ("--api-key", "--token"):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as se:
                    moenv_setup_mod.main([bad_flag, "nope"])
                self.assertEqual(se.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
