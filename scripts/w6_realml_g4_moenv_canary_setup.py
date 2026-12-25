#!/usr/bin/env python3
"""W6-RealML-G4｜隔離 Canary 專用 `MOENV_API_KEY` 遮罩驗證與非破壞性 Sensitive Env 安全交付工具。

嚴格安全與非破壞性交付契約（與 `w6_realml_g4_neon_reader_setup.py` 一致）：
1. 僅透過遮罩輸入（`getpass.getpass`）接收有效之環境部 OpenData `MOENV_API_KEY`，不接受 `--api-key`／`--token` 命令列參數。
2. 嚴格鎖定 Vercel 目標白名單：僅允許隔離 G4 Canary（`prj_pEg3Da7EuTTFwWIhxHFXbNM014Ll` / `airguard-w3-ml-canary` / Team `team_CUfQ9qW8KQWHBigVq8RBHbxJ`），
   明文禁止寫入任何正式 Production 專案（`prj_XnmE7Qp5Vao5KxlFcRO8DuEVSVsn`、`prj_h2b6ASOYVkoZ9nC20t5w9WwJgi95`）。
3. **寫入前完整預檢與既有 Secret 保護（Fail-Closed）**：
   - 在任何寫入之前，呼叫 `GET /v2/user`、`GET /v9/projects/{id}` 與 `GET /v10/projects/{id}/env` 完整檢核權限與既有變數。
   - 若隔離 Canary 已存在任何 `MOENV_API_KEY`，預設直接 Fail-Closed（`existing_canary_moenv_key_requires_controlled_rotation`），
     絕不默默覆寫或刪除既有 Secret；輪替須經獨立受控輪替流程。
4. **上游實測驗證**：使用既有 `MOENVClient`＋`parse_stations`／`parse_aqi`／`parse_hourly_pm25` 實測三個官方資料集
   （`AQX_P_07`、`AQX_P_432`、`AQX_P_13`）；無效、過期或被撤銷金鑰一律於任何 Vercel 寫入前 Fail-Closed。
5. **非覆寫首次建立與嚴格寫後驗證**：
   - 採用非覆寫 `POST /v10/projects/{id}/env?teamId=...`（嚴禁 `upsert=true`），防並發覆寫。
   - 寫後 `GET /env` 必須精確驗證本次建立的 `created.id`、型別為 `sensitive` 且涵蓋全部指定 `target`（`preview`、`production`）。
6. **非破壞性歸屬清理與不確定狀態保護**：
   - 若 `POST` 發生 API 逾時、網路錯誤、HTTP 5xx 或缺少 `created.id`（狀態不明／歸屬未確認），嚴禁盲刪任何同名 Secret、
     絕不回報成功，並提供脫敏人工復原資訊（`partial_state_manual_action_required=true`）。
   - 若已取得本次建立之確切 `created.id` 但寫後驗證失敗，僅允許刪除該確切歸屬 ID（絕不查詢掃描盲刪，絕不觸碰既有 Secret）。
   - 所有 stdout 與 stderr 均經 `assert_report_contains_no_secrets()` 二次驗證，零 Secret 洩漏。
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

MOENV_SETUP_SCHEMA_VERSION = "w6.realml_g4_moenv_canary_setup.v2"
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


def preflight_vercel_canary_moenv_env(
    *,
    project_id: str,
    team_id: str,
    targets: Sequence[str],
    vercel_token: str,
    http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """寫入前完整預檢 Vercel 登入、隔離 Canary 身分、`/env` 權限與既有 `MOENV_API_KEY`（存在即 Fail-Closed）。"""
    pid, tid, norm_targets = validate_vercel_canary_delivery_target(
        project_id=project_id,
        team_id=team_id,
        targets=targets,
    )
    caller = http_fn or _default_vercel_http
    hdr = _vercel_headers(vercel_token)

    c_u, d_u = caller("GET", "https://api.vercel.com/v2/user", headers=hdr, body=None)
    if c_u in (401, 403) or not isinstance(d_u, Mapping) or not isinstance(d_u.get("user"), Mapping):
        raise NeonSetupValidationError("vercel_auth_failed")

    c_p, d_p = caller(
        "GET",
        f"https://api.vercel.com/v9/projects/{quote(pid, safe='')}?teamId={quote(tid, safe='')}",
        headers=hdr,
        body=None,
    )
    if c_p == 401:
        raise NeonSetupValidationError("vercel_auth_failed")
    if c_p == 403:
        raise NeonSetupValidationError("vercel_permission_denied")
    if c_p == 404:
        raise NeonSetupValidationError("vercel_canary_project_not_found")
    if c_p != 200 or not isinstance(d_p, Mapping):
        raise NeonSetupValidationError("vercel_preflight_failed")
    if str(d_p.get("id") or "") != pid or str(d_p.get("name") or "") != APPROVED_CANARY_VERCEL_PROJECT_NAME:
        raise NeonSetupValidationError("vercel_project_identity_mismatch")

    c_e, d_e = caller(
        "GET",
        f"https://api.vercel.com/v10/projects/{quote(pid, safe='')}/env?teamId={quote(tid, safe='')}",
        headers=hdr,
        body=None,
    )
    if c_e == 401:
        raise NeonSetupValidationError("vercel_auth_failed")
    if c_e == 403:
        raise NeonSetupValidationError("vercel_env_permission_denied")
    if c_e != 200 or not isinstance(d_e, Mapping) or not isinstance(d_e.get("envs"), list):
        raise NeonSetupValidationError("vercel_env_preflight_failed")

    existing_moenv_count = 0
    existing_moenv_ids: list[str] = []
    for item in d_e.get("envs") or []:
        if not isinstance(item, Mapping):
            continue
        if str(item.get("key") or "") == "MOENV_API_KEY":
            existing_moenv_count += 1
            eid = str(item.get("id") or "").strip()
            if eid:
                existing_moenv_ids.append(eid)

    if existing_moenv_count > 0:
        raise NeonSetupValidationError(
            "existing_canary_moenv_key_requires_controlled_rotation",
            recovery={
                "existing_moenv_key_detected_count": existing_moenv_count,
                "preexisting_secret_untouched": True,
                "vercel_cleanup_attempted": False,
                "partial_state_manual_action_required": False,
                "next_action": "do_not_overwrite_existing_secret_use_controlled_rotation_workflow",
            },
        )

    return {
        "vercel_preflight_passed": True,
        "vercel_project_id": pid,
        "vercel_project_name": APPROVED_CANARY_VERCEL_PROJECT_NAME,
        "vercel_team_id": tid,
        "vercel_targets": list(norm_targets),
        "existing_moenv_key_env_ids": existing_moenv_ids,
    }


def cleanup_owned_canary_moenv_env(
    *,
    project_id: str,
    team_id: str,
    vercel_token: str,
    created_env_ids: Sequence[str] = (),
    preexisting_env_ids: Sequence[str] = (),
    http_fn: Callable[..., tuple[int, dict[str, Any]]] | None = None,
) -> tuple[bool, int]:
    """非破壞性清理：僅刪除本次操作建立且已確認歸屬之 `created_env_ids`，絕不透過 GET 掃描刪除同名變數，亦絕不刪除既有 Secret。"""
    caller = http_fn or _default_vercel_http
    hdr = _vercel_headers(vercel_token)
    preexisting_set = {str(i).strip() for i in preexisting_env_ids if str(i).strip()}

    owned_ids: list[str] = []
    for raw_id in created_env_ids:
        eid = str(raw_id or "").strip()
        if not eid:
            continue
        if eid in preexisting_set:
            return False, 0
        if eid not in owned_ids:
            owned_ids.append(eid)

    if not owned_ids:
        return True, 0

    deleted = 0
    all_ok = True
    for eid in owned_ids:
        try:
            c_del, _ = caller(
                "DELETE",
                f"https://api.vercel.com/v10/projects/{quote(project_id, safe='')}/env/{quote(eid, safe='')}?teamId={quote(team_id, safe='')}",
                headers=hdr,
                body=None,
            )
            if c_del in (200, 204, 404):
                deleted += 1
            else:
                all_ok = False
        except Exception:
            all_ok = False
    return all_ok, deleted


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
    """完整預檢（含既有 MOENV_API_KEY Fail-Closed）→ 實測 MOENV 三官方資料集 → 非覆寫建立 Sensitive Env → 精確核對 ID／型別／目標範圍。"""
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

    # 1) 寫入前完整預檢 Vercel 權限與既有 MOENV_API_KEY（已存在即 Fail-Closed）
    preflight = preflight_vercel_canary_moenv_env(
        project_id=pid,
        team_id=tid,
        targets=norm_targets,
        vercel_token=vtok,
        http_fn=caller,
    )
    preexisting_ids = tuple(preflight.get("existing_moenv_key_env_ids") or ())

    # 2) 實測 MOENV 三大官方資料集
    moenv_verify = validate_moenv_api_key_live(key, client_factory=client_factory)

    if dry_run_validate_only:
        rep = {
            "schema_version": MOENV_SETUP_SCHEMA_VERSION,
            "ok": True,
            "mode": "dry_run_validate_only",
            "vercel_project_id": pid,
            "vercel_project_name": APPROVED_CANARY_VERCEL_PROJECT_NAME,
            "vercel_targets": list(norm_targets),
            "moenv_verification": moenv_verify,
            "moenv_key_delivered_as_sensitive": False,
            "secrets_printed": False,
        }
        assert_report_contains_no_secrets(json.dumps(rep, ensure_ascii=False), forbidden_values=forbidden_vals)
        return rep

    # 3) 首次非覆寫建立 MOENV_API_KEY (sensitive)（嚴禁 upsert=true，防並發覆寫）
    payload = json.dumps(
        {
            "key": "MOENV_API_KEY",
            "value": key,
            "type": "sensitive",
            "target": list(norm_targets),
        },
        ensure_ascii=False,
    ).encode("utf-8")

    created_id: str | None = None
    write_indeterminate = False
    try:
        try:
            c_post, r_post = caller(
                "POST",
                f"https://api.vercel.com/v10/projects/{quote(pid, safe='')}/env?teamId={quote(tid, safe='')}",
                headers=hdr,
                body=payload,
            )
        except (NeonSetupValidationError, TimeoutError, OSError) as exc:
            if isinstance(exc, NeonSetupValidationError) and exc.code not in {"vercel_api_network_error"}:
                raise
            write_indeterminate = True
            raise NeonSetupValidationError("vercel_moenv_key_write_timeout_or_network_error") from None

        if c_post == 401:
            raise NeonSetupValidationError("vercel_auth_failed")
        if c_post == 403:
            raise NeonSetupValidationError("vercel_env_write_permission_denied")
        if c_post in (400, 409, 422):
            err_obj = r_post.get("error") if isinstance(r_post, Mapping) and isinstance(r_post.get("error"), Mapping) else {}
            err_code_api = str(err_obj.get("code") or "").upper()
            if c_post == 409 or "EXIST" in err_code_api:
                raise NeonSetupValidationError("canary_moenv_key_already_exists_concurrent")
            raise NeonSetupValidationError("vercel_moenv_key_create_rejected")
        if c_post not in (200, 201):
            write_indeterminate = True
            raise NeonSetupValidationError("vercel_moenv_key_write_indeterminate_http_error")

        created_obj = r_post.get("created") if isinstance(r_post, Mapping) else None
        if isinstance(created_obj, Mapping) and str(created_obj.get("id") or "").strip():
            created_id = str(created_obj["id"]).strip()
        elif isinstance(r_post, Mapping) and str(r_post.get("id") or "").strip():
            created_id = str(r_post["id"]).strip()

        if not created_id or created_id in preexisting_ids:
            created_id = None
            write_indeterminate = True
            raise NeonSetupValidationError("vercel_moenv_key_created_id_unconfirmed")

        # 4) 寫後唯讀複查：必須精確確認本次建立之 created_id、type==sensitive 且涵蓋全部指定 targets（preview, production）
        try:
            c_ver, d_ver = caller(
                "GET",
                f"https://api.vercel.com/v10/projects/{quote(pid, safe='')}/env?teamId={quote(tid, safe='')}",
                headers=hdr,
                body=None,
            )
        except (NeonSetupValidationError, TimeoutError, OSError):
            raise NeonSetupValidationError("vercel_env_post_write_verification_failed") from None

        if c_ver != 200 or not isinstance(d_ver, Mapping) or not isinstance(d_ver.get("envs"), list):
            raise NeonSetupValidationError("vercel_env_post_write_verification_failed")

        matched_entry: Mapping[str, Any] | None = None
        for item in d_ver.get("envs") or []:
            if (
                isinstance(item, Mapping)
                and str(item.get("key") or "") == "MOENV_API_KEY"
                and str(item.get("id") or "").strip() == created_id
            ):
                matched_entry = item
                break

        if matched_entry is None:
            raise NeonSetupValidationError("vercel_moenv_key_created_id_not_found_after_write")
        if str(matched_entry.get("type") or "").lower() != "sensitive":
            raise NeonSetupValidationError("vercel_moenv_key_not_confirmed_sensitive")

        raw_targets = matched_entry.get("target")
        confirmed_targets = {
            str(t).strip().lower()
            for t in (raw_targets if isinstance(raw_targets, (list, tuple)) else [raw_targets])
            if str(t or "").strip()
        }
        if confirmed_targets != set(norm_targets):
            raise NeonSetupValidationError("vercel_moenv_key_targets_mismatch")

    except NeonSetupValidationError as exc:
        cleanup_attempted = False
        cleanup_succeeded = True
        cleanup_deleted = 0
        cleanup_skipped_reason: str | None = None

        if write_indeterminate:
            cleanup_attempted = False
            cleanup_succeeded = False
            cleanup_skipped_reason = "indeterminate_write_or_unconfirmed_ownership"
        elif created_id:
            cleanup_attempted = True
            cleanup_succeeded, cleanup_deleted = cleanup_owned_canary_moenv_env(
                project_id=pid,
                team_id=tid,
                vercel_token=vtok,
                created_env_ids=[created_id],
                preexisting_env_ids=preexisting_ids,
                http_fn=caller,
            )
        else:
            cleanup_attempted = False
            cleanup_succeeded = True
            cleanup_skipped_reason = "no_created_moenv_key_owned_by_this_run"

        partial_manual_required = write_indeterminate or (cleanup_attempted and not cleanup_succeeded)
        if write_indeterminate:
            next_action = "manual_verify_canary_moenv_key_and_reconcile_required"
            manual_guidance = (
                "Vercel API write outcome was indeterminate or created env ID was unconfirmed; "
                "no blind DELETE was issued. Inspect Canary project env MOENV_API_KEY in Vercel Dashboard "
                "and remove only any orphan entry created during this run before retrying."
            )
        elif partial_manual_required:
            next_action = "manual_reconcile_canary_moenv_key_required"
            manual_guidance = (
                "Post-write verification failed and owned env cleanup did not confirm completion. "
                "Inspect Canary project env MOENV_API_KEY in Vercel Dashboard before retrying."
            )
        else:
            next_action = "verify_canary_env_state_then_rerun"
            manual_guidance = None

        recovery = {
            "vercel_moenv_key_ownership_confirmed": bool(created_id) and not write_indeterminate,
            "vercel_write_state_indeterminate": write_indeterminate,
            "vercel_cleanup_attempted": cleanup_attempted,
            "vercel_cleanup_succeeded": cleanup_succeeded,
            "vercel_cleanup_skipped_reason": cleanup_skipped_reason,
            "vercel_moenv_key_env_deleted_count": cleanup_deleted,
            "preexisting_secrets_untouched": True,
            "partial_state_manual_action_required": partial_manual_required,
            "next_action": next_action,
            "manual_recovery_guidance": manual_guidance,
        }
        raise NeonSetupValidationError(exc.code, recovery=recovery) from None

    rep = {
        "schema_version": MOENV_SETUP_SCHEMA_VERSION,
        "ok": True,
        "mode": "validate_and_create_canary_moenv_key",
        "vercel_project_id": pid,
        "vercel_project_name": APPROVED_CANARY_VERCEL_PROJECT_NAME,
        "vercel_team_id": tid,
        "vercel_targets": list(norm_targets),
        "created_moenv_env_id": created_id,
        "created_moenv_env_ownership_confirmed": True,
        "moenv_verification": moenv_verify,
        "moenv_key_delivered_as_sensitive": True,
        "post_write_verified": True,
        "secrets_printed": False,
    }
    assert_report_contains_no_secrets(json.dumps(rep, ensure_ascii=False), forbidden_values=forbidden_vals)
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard W6-RealML-G4｜隔離 Canary 專用 MOENV_API_KEY 遮罩驗證與非破壞性 Sensitive Env 安全交付工具"
    )
    parser.add_argument("--vercel-project-id", default=APPROVED_CANARY_VERCEL_PROJECT_ID)
    parser.add_argument("--vercel-team-id", default=APPROVED_VERCEL_TEAM_ID)
    parser.add_argument("--vercel-targets", default=",".join(DEFAULT_CANARY_VERCEL_TARGETS))
    parser.add_argument("--dry-run-validate-only", action="store_true")
    args = parser.parse_args(argv)

    targets = tuple(t.strip() for t in str(args.vercel_targets or "").split(",") if t.strip())
    print(
        f"AirGuard AI W6-RealML-G4｜隔離 Canary MOENV_API_KEY 安全驗證與非破壞性首次交付工具（目標：{args.vercel_project_id} / 零金鑰輸出）"
    )
    moenv_key = ""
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
        err_payload: dict[str, Any] = {"ok": False, "error": exc.code, "secrets_printed": False}
        if exc.recovery is not None:
            err_payload["recovery"] = exc.recovery
        err_text = json.dumps(err_payload, ensure_ascii=False, indent=2)
        try:
            assert_report_contains_no_secrets(
                err_text,
                forbidden_values=[moenv_key] if moenv_key else (),
            )
        except NeonSetupValidationError:
            err_text = json.dumps({"ok": False, "error": "redacted_error", "secrets_printed": False})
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
