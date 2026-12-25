#!/usr/bin/env python3
"""W6-RealML-G4｜隔離 Canary 專用 `MOENV_API_KEY` 遮罩驗證與 Sensitive Env 安全設定工具。

嚴格安全契約：
1. 僅透過遮罩輸入（`getpass.getpass`）接收有效之環境部 OpenData `MOENV_API_KEY`，不接受 `--api-key`／`--token` 命令列參數。
2. 寫入 Vercel 前強制對環境部真實上游實測三個官方資料集（`AQX_P_07`、`AQX_P_432`、`AQX_P_13`），
   使用既有 `MOENVClient`＋`parse_stations`／`parse_aqi`／`parse_hourly_pm25` 驗證金鑰確實有效；無效、過期或被撤銷金鑰一律 Fail-Closed。
3. 嚴格鎖定 Vercel 目標白名單：僅允許隔離 G4 Canary（`prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll` / `airguard-w3-ml-canary` / Team `team_CUfQ9qW8KQWHBigVq8RBHbxJ`），
   明文禁止寫入任何正式 Production 專案（`prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn`、`prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`）。
4. 寫入型別硬鎖定為 `sensitive`（`preview`, `production`）並於寫後複查確認；全程通過 `assert_report_contains_no_secrets()` 零密鑰洩漏。
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
for _p in (REPO_ROOT, SRC_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from airguard.moenv import (  # noqa: E402
    DataError,
    FetchError,
    MOENVClient,
    parse_aqi,
    parse_hourly_pm25,
    parse_stations,
)
from scripts.w6_realml_g3_neon_collector_setup import (  # noqa: E402
    NeonSetupValidationError,
    assert_report_contains_no_secrets,
)
from scripts.w6_realml_g4_neon_reader_setup import (  # noqa: E402
    APPROVED_CANARY_VERCEL_PROJECT_ID,
    APPROVED_CANARY_VERCEL_PROJECT_NAME,
    APPROVED_VERCEL_TEAM_ID,
    DEFAULT_CANARY_VERCEL_TARGETS,
    _default_vercel_http,
    _vercel_headers,
    load_vercel_cli_token,
    validate_vercel_canary_delivery_target,
)

MOENV_SETUP_SCHEMA_VERSION = "w6.realml_g4_moenv_canary_setup.v1"
MIN_MOENV_KEY_LEN = 16


def validate_moenv_api_key_live(
    api_key: str,
    *,
    client_factory: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """對 MOENV 三大官方資料集（AQX_P_07 / AQX_P_432 / AQX_P_13）實測驗證 API Key 真實有效性。"""
    key = (api_key or "").strip()
    if len(key) < MIN_MOENV_KEY_LEN or any(ch.isspace() for ch in key):
        raise NeonSetupValidationError("invalid_moenv_api_key_format")

    client = client_factory(key) if client_factory is not None else MOENVClient(api_key=key, timeout=15.0)
    try:
        raw_p07 = client.fetch("AQX_P_07", limit=100)
        stations = parse_stations(raw_p07, county="臺中市")
        if len(stations) < 6:
            raise NeonSetupValidationError("moenv_aqx_p07_taichung_stations_incomplete")

        raw_p432 = client.fetch("AQX_P_432", limit=100)
        aqi_recs = parse_aqi(raw_p432, station_id="32")
        aqi_rec = aqi_recs[0] if isinstance(aqi_recs, list) and aqi_recs else (aqi_recs if isinstance(aqi_recs, Mapping) else None)
        if not isinstance(aqi_rec, Mapping) or not aqi_rec.get("published_at_utc"):
            raise NeonSetupValidationError("moenv_aqx_p432_station32_invalid")

        raw_p13 = client.fetch("AQX_P_13", limit=50)
        p13_recs = parse_hourly_pm25(raw_p13, station_id=None, on_duplicate="dedup_identical")
        if not p13_recs:
            raise NeonSetupValidationError("moenv_aqx_p13_empty")
    except NeonSetupValidationError:
        raise
    except (FetchError, DataError, ValueError, OSError, TimeoutError):
        raise NeonSetupValidationError("moenv_api_key_upstream_verification_failed") from None

    return {
        "moenv_live_verified": True,
        "aqx_p07_taichung_station_count": len(stations),
        "aqx_p432_station32_published_at_utc": str(aqi_rec.get("published_at_utc")),
        "aqx_p13_records_parsed": len(p13_recs),
    }


def run_canary_moenv_key_setup(
    *,
    moenv_api_key_raw: str,
    vercel_project_id: str = APPROVED_CANARY_VERCEL_PROJECT_ID,
    vercel_team_id: str = APPROVED_VERCEL_TEAM_ID,
    vercel_targets: Sequence[str] = DEFAULT_CANARY_VERCEL_TARGETS,
    dry_run_validate_only: bool = False,
    client_factory: Callable[[str], Any] | None = None,
    vercel_token_fn: Callable[[], str] | None = None,
    vercel_http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """驗證 Vercel 隔離 Canary 白名單與權限 → 實測 MOENV 三官方資料集 → 以 Sensitive 寫入隔離 Canary 並複查。"""
    pid, tid, norm_targets = validate_vercel_canary_delivery_target(
        project_id=vercel_project_id,
        team_id=vercel_team_id,
        targets=vercel_targets,
    )
    key = (moenv_api_key_raw or "").strip()
    vtok = (vercel_token_fn or load_vercel_cli_token)()
    caller = vercel_http_fn or _default_vercel_http
    hdr = _vercel_headers(vtok)
    forbidden_vals = [key, vtok]

    # 1) 預檢 Vercel Token、隔離 Canary 身分與環境變數權限
    c_u, d_u = caller("GET", "https://api.vercel.com/v2/user", headers=hdr, body=None)
    if c_u in (401, 403) or not isinstance(d_u, Mapping) or not isinstance(d_u.get("user"), Mapping):
        raise NeonSetupValidationError("vercel_auth_failed")

    c_p, d_p = caller(
        "GET",
        f"https://api.vercel.com/v9/projects/{quote(pid, safe='')}?teamId={quote(tid, safe='')}",
        headers=hdr,
        body=None,
    )
    if c_p in (401, 403):
        raise NeonSetupValidationError("vercel_permission_denied")
    if c_p != 200 or str(d_p.get("id") or "") != pid or str(d_p.get("name") or "") != APPROVED_CANARY_VERCEL_PROJECT_NAME:
        raise NeonSetupValidationError("vercel_project_identity_mismatch")

    # 2) 實測 MOENV 三大官方資料集
    moenv_verify = validate_moenv_api_key_live(key, client_factory=client_factory)

    if dry_run_validate_only:
        rep = {
            "schema_version": MOENV_SETUP_SCHEMA_VERSION,
            "ok": True,
            "mode": "dry_run_validate_only",
            "vercel_project_id": pid,
            "vercel_project_name": APPROVED_CANARY_VERCEL_PROJECT_NAME,
            "moenv_verification": moenv_verify,
            "moenv_key_delivered_as_sensitive": False,
            "secrets_printed": False,
        }
        assert_report_contains_no_secrets(json.dumps(rep, ensure_ascii=False), forbidden_values=forbidden_vals)
        return rep

    # 3) 安全寫入 MOENV_API_KEY (sensitive) 至隔離 Canary ONLY
    payload = json.dumps(
        {
            "key": "MOENV_API_KEY",
            "value": key,
            "type": "sensitive",
            "target": list(norm_targets),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    c_post, _ = caller(
        "POST",
        f"https://api.vercel.com/v10/projects/{quote(pid, safe='')}/env?upsert=true&teamId={quote(tid, safe='')}",
        headers=hdr,
        body=payload,
    )
    if c_post == 401:
        raise NeonSetupValidationError("vercel_auth_failed")
    if c_post == 403:
        raise NeonSetupValidationError("vercel_env_write_permission_denied")
    if c_post not in (200, 201):
        raise NeonSetupValidationError("vercel_moenv_key_upsert_failed")

    # 4) 寫後複查確認 MOENV_API_KEY 確為 sensitive
    c_ver, d_ver = caller(
        "GET",
        f"https://api.vercel.com/v10/projects/{quote(pid, safe='')}/env?teamId={quote(tid, safe='')}",
        headers=hdr,
        body=None,
    )
    if c_ver != 200 or not isinstance(d_ver, Mapping) or not isinstance(d_ver.get("envs"), list):
        raise NeonSetupValidationError("vercel_env_post_write_verification_failed")
    confirmed_sensitive = any(
        isinstance(e, Mapping)
        and str(e.get("key") or "") == "MOENV_API_KEY"
        and str(e.get("type") or "").lower() == "sensitive"
        for e in (d_ver.get("envs") or [])
    )
    if not confirmed_sensitive:
        raise NeonSetupValidationError("vercel_moenv_key_not_confirmed_sensitive")

    rep = {
        "schema_version": MOENV_SETUP_SCHEMA_VERSION,
        "ok": True,
        "mode": "validate_and_deliver_canary_moenv_key",
        "vercel_project_id": pid,
        "vercel_project_name": APPROVED_CANARY_VERCEL_PROJECT_NAME,
        "vercel_team_id": tid,
        "vercel_targets": list(norm_targets),
        "moenv_verification": moenv_verify,
        "moenv_key_delivered_as_sensitive": True,
        "post_write_verified": True,
        "secrets_printed": False,
    }
    assert_report_contains_no_secrets(json.dumps(rep, ensure_ascii=False), forbidden_values=forbidden_vals)
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard W6-RealML-G4｜隔離 Canary 專用 MOENV_API_KEY 遮罩驗證與 Sensitive Env 安全交付工具"
    )
    parser.add_argument("--vercel-project-id", default=APPROVED_CANARY_VERCEL_PROJECT_ID)
    parser.add_argument("--vercel-team-id", default=APPROVED_VERCEL_TEAM_ID)
    parser.add_argument("--vercel-targets", default=",".join(DEFAULT_CANARY_VERCEL_TARGETS))
    parser.add_argument("--dry-run-validate-only", action="store_true")
    args = parser.parse_args(argv)

    targets = tuple(t.strip() for t in str(args.vercel_targets or "").split(",") if t.strip())
    print(
        f"AirGuard AI W6-RealML-G4｜隔離 Canary MOENV_API_KEY 安全驗證與設定工具（目標：{args.vercel_project_id} / 零金鑰輸出）"
    )
    try:
        moenv_key = getpass.getpass("Paste valid MOENV_API_KEY (masked): ").strip()
        rep = run_canary_moenv_key_setup(
            moenv_api_key_raw=moenv_key,
            vercel_project_id=args.vercel_project_id,
            vercel_team_id=args.vercel_team_id,
            vercel_targets=targets,
            dry_run_validate_only=bool(args.dry_run_validate_only),
        )
    except NeonSetupValidationError as exc:
        err_text = json.dumps({"ok": False, "error": exc.code, "secrets_printed": False}, ensure_ascii=False, indent=2)
        print(err_text, file=sys.stderr)
        return 1
    except Exception as exc:
        print(
            json.dumps({"ok": False, "error": f"unexpected_error:{type(exc).__name__}", "secrets_printed": False}),
            file=sys.stderr,
        )
        return 1

    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
