#!/usr/bin/env python3
"""W6c1｜AirGuard AI W3 模型封包唯讀前置驗證工具（Preflight Verification，零密鑰、不外洩本機絕對路徑）。

用途：
- 唯讀檢驗本機或部署目標之 W3 模型封包（預設 `models/w3_taichung6/`）：
  1. 檢查 `bundle_manifest.json` 是否存在；缺失時誠實回報 `status="blocked"`、`reason="model_artifact_missing"`（退出碼 2），絕不偽造驗證成功或以合成模型頂替。
  2. 核對 `bundle_manifest.json` SHA256、模型版本、`w3.model_bundle.v1` Schema、`w3.features.v1` 42 維特徵名稱與嚴格順序。
  3. 核對 `split_manifest_sha256`（可對照既有 Frozen Split Manifest 檔）、`source_sha256s`、各站各時距（預設臺中 6 站 × 1/3/6h = 18 組）之 `selected_best_ml_model`、`fit_window_role="train_plus_validation_excluding_test"`、`test_excluded=true`，以及全部 `.joblib` 檔案實際 SHA256 與磁碟大小（含全量 54 檔與精選 18 檔估算）。
  4. 檢查訓練環境與目前／目標部署環境（Vercel Python 3.12）之 Python／ML 套件版本與 ABI 相容性風險。
  5. 選填 `--verify-load`：僅在所有 SHA256 與契約檢查通過後，呼叫 `PM25ForecastService.load()` 實際反序列化內部受信任模型封包並核對各站 1/3/6h 管線就緒。

安全邊界：
- 嚴格唯讀，不修改任何模型檔或 Frozen Split Manifest，不讀取 `.env` 或任何 API Key，不從外部 URL 下載二進位檔。
- 輸出（stdout／JSON／Markdown）絕不包含機器絕對路徑（僅使用相對檔名或遮罩標籤）、認證 URL、序列化內容或金鑰。
- 狀態退出碼：`0 = ready`、`1 = failed`、`2 = blocked`。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import sys
import zlib
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

# 允許從專案根目錄直接執行 `python scripts/w6c_model_preflight.py`
_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from airguard.baselines import ALLOWED_HORIZONS  # noqa: E402
from airguard.features import FEATURE_NAMES, FEATURE_SCHEMA_VERSION  # noqa: E402

UTC = timezone.utc
MODEL_BUNDLE_SCHEMA_VERSION = "w3.model_bundle.v1"
EXPECTED_TAICHUNG_STATIONS = ("28", "29", "30", "31", "32", "88")
EXPECTED_ML_MODELS = ("ridge", "random_forest", "xgboost")
VERCEL_TARGET_PYTHON_MINOR = "3.12"
DEFAULT_BUNDLE_DIR = Path("models") / "w3_taichung6"
EXPECTED_FIT_WINDOW_ROLE = "train_plus_validation_excluding_test"
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_valid_sha256_hex(val: Any) -> bool:
    return isinstance(val, str) and bool(SHA256_HEX_RE.match(val.strip().lower()))


@dataclass
class PreflightCheckItem:
    check_id: str
    status: str  # "passed" | "warning" | "failed" | "blocked"
    detail: str


def _safe_bundle_label(bundle_dir: Path) -> str:
    """回傳不含機器絕對路徑的安全標籤（相對路徑或目錄尾名）。"""
    try:
        rel = bundle_dir.resolve().relative_to(_REPO_ROOT.resolve())
        return rel.as_posix()
    except ValueError:
        name = bundle_dir.name or "bundle"
        return f"<external>/{name}"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _estimate_joblib_uncompressed_bytes(path: Path) -> int | None:
    """估算 joblib（zlib 壓縮）檔案解壓後之大小；不執行反序列化，僅安全讀取解壓長度。"""
    raw = path.read_bytes()
    # joblib compress=3 使用 zlib header（0x78 0x01 / 0x5e / 0x9c / 0xda）
    if len(raw) >= 2 and raw[0] == 0x78 and raw[1] in {0x01, 0x5E, 0x9C, 0xDA}:
        try:
            decomp = zlib.decompressobj()
            total = 0
            mv = memoryview(raw)
            step = 262144
            for offset in range(0, len(raw), step):
                out = decomp.decompress(mv[offset : offset + step])
                total += len(out)
            total += len(decomp.flush())
            return total
        except zlib.error:
            return len(raw)
    return len(raw)


def _current_runtime_versions() -> dict[str, str | None]:
    versions: dict[str, str | None] = {"python": platform.python_version()}
    for key, mod_name in (
        ("numpy", "numpy"),
        ("scipy", "scipy"),
        ("scikit_learn", "sklearn"),
        ("joblib", "joblib"),
        ("xgboost", "xgboost"),
    ):
        try:
            mod = __import__(mod_name)
            versions[key] = str(getattr(mod, "__version__", "unknown"))
        except ImportError:
            versions[key] = None
    return versions


def _python_major_minor(version_str: str | None) -> str | None:
    if not version_str:
        return None
    m = re.match(r"^(\d+\.\d+)", str(version_str).strip())
    return m.group(1) if m else None


def _parse_station_list(raw: str | Sequence[str]) -> tuple[str, ...]:
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",") if p.strip()]
    else:
        parts = [str(p).strip() for p in raw if str(p).strip()]
    if not parts:
        raise ValueError("expected_stations 不可為空")
    for sid in parts:
        if not re.fullmatch(r"[0-9]{1,6}", sid):
            raise ValueError(f"無效測站 ID：{sid!r}")
    return tuple(dict.fromkeys(parts))


def run_w6c_model_preflight(
    *,
    bundle_dir: Path | str = DEFAULT_BUNDLE_DIR,
    expected_stations: Sequence[str] = EXPECTED_TAICHUNG_STATIONS,
    expected_manifest_sha256: str | None = None,
    expected_model_version: str | None = None,
    expected_split_manifest_sha256: str | None = None,
    split_manifest_path: Path | str | None = None,
    selected_only: bool = False,
    allow_unpinned: bool = False,
    allow_synthetic: bool = False,
    verify_load: bool = False,
) -> dict[str, Any]:
    """執行唯讀 W3 模型封包前置驗收，回傳不含機器絕對路徑與金鑰的結構化報告。"""
    bdir = Path(bundle_dir)
    bundle_label = _safe_bundle_label(bdir)
    stations_expected = _parse_station_list(expected_stations)
    executed_at_utc = datetime.now(UTC).isoformat()
    current_runtime = _current_runtime_versions()

    resolved_expected_split_sha = (expected_split_manifest_sha256 or "").strip().lower() or None
    if split_manifest_path is not None:
        sm_path = Path(split_manifest_path)
        if not sm_path.is_file():
            return {
                "schema_version": "w6c.model_preflight.v1",
                "executed_at_utc": executed_at_utc,
                "bundle_label": bundle_label,
                "status": "failed",
                "reason": "split_manifest_file_not_found",
                "model_artifact_present": False,
                "is_synthetic_bundle": None,
                "current_runtime": current_runtime,
                "checks": [
                    asdict(
                        PreflightCheckItem(
                            "SPLIT_MANIFEST_FILE",
                            "failed",
                            f"指定的 Frozen Split Manifest 檔案不存在（{_safe_bundle_label(sm_path)}）",
                        )
                    )
                ],
                "diagnostics": ["指定的 Frozen Split Manifest 檔案不存在。"],
            }
        file_split_sha = _sha256_file(sm_path)
        if resolved_expected_split_sha and resolved_expected_split_sha != file_split_sha:
            return {
                "schema_version": "w6c.model_preflight.v1",
                "executed_at_utc": executed_at_utc,
                "bundle_label": bundle_label,
                "status": "failed",
                "reason": "split_manifest_sha_argument_conflict",
                "model_artifact_present": False,
                "is_synthetic_bundle": None,
                "current_runtime": current_runtime,
                "checks": [
                    asdict(
                        PreflightCheckItem(
                            "SPLIT_MANIFEST_FILE",
                            "failed",
                            "參數 --expected-split-manifest-sha256 與 --split-manifest 檔案實際雜湊不一致",
                        )
                    )
                ],
                "diagnostics": ["Frozen Split Manifest 預期雜湊與檔案雜湊不一致。"],
            }
        resolved_expected_split_sha = file_split_sha

    manifest_path = bdir / "bundle_manifest.json"
    if not bdir.is_dir() or not manifest_path.is_file():
        return {
            "schema_version": "w6c.model_preflight.v1",
            "executed_at_utc": executed_at_utc,
            "bundle_label": bundle_label,
            "status": "blocked",
            "reason": "model_artifact_missing",
            "model_artifact_present": False,
            "is_synthetic_bundle": None,
            "bundle_manifest_sha256": None,
            "model_version": None,
            "split_manifest_sha256": None,
            "current_runtime": current_runtime,
            "manifest_runtime": None,
            "size_summary": None,
            "station_horizon_coverage": [],
            "checks": [
                asdict(
                    PreflightCheckItem(
                        "BUNDLE_MANIFEST_EXISTS",
                        "blocked",
                        f"找不到受信任模型封包清單（{bundle_label}/bundle_manifest.json）；標記 model_artifact_missing，不以合成模型替代。",
                    )
                )
            ],
            "diagnostics": [
                "model_artifact_missing：目前環境未放置真實 W3 模型封包（models/ 依安全原則已被 .gitignore 排除）。",
                "本機定位／重現方式：由專案負責人於存有 W1 原始快照（data/raw/aqx_p_13_site{28..32,88}/）與既有 Frozen Split Manifest（experiments/w2_frozen_split_manifest_taichung6.json）之工作機核對或依 docs/w3-ml-results.md 重現（保持 Test 密封）。",
            ],
        }

    checks: list[PreflightCheckItem] = []
    diagnostics: list[str] = []
    warnings: list[str] = []
    has_failure = False
    has_block = False

    def _fail(check_id: str, msg: str) -> None:
        nonlocal has_failure
        has_failure = True
        checks.append(PreflightCheckItem(check_id, "failed", msg))
        diagnostics.append(msg)

    def _warn(check_id: str, msg: str) -> None:
        checks.append(PreflightCheckItem(check_id, "warning", msg))
        warnings.append(msg)

    def _pass(check_id: str, msg: str) -> None:
        checks.append(PreflightCheckItem(check_id, "passed", msg))

    def _block(check_id: str, msg: str) -> None:
        nonlocal has_block
        has_block = True
        checks.append(PreflightCheckItem(check_id, "blocked", msg))
        diagnostics.append(msg)

    manifest_sha = _sha256_file(manifest_path)
    manifest_bytes = manifest_path.stat().st_size

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        _fail("MANIFEST_JSON_PARSE", f"bundle_manifest.json 無法解析為合法 JSON：{type(exc).__name__}")
        return {
            "schema_version": "w6c.model_preflight.v1",
            "executed_at_utc": executed_at_utc,
            "bundle_label": bundle_label,
            "status": "failed",
            "reason": "invalid_manifest_json",
            "model_artifact_present": True,
            "is_synthetic_bundle": None,
            "bundle_manifest_sha256": manifest_sha,
            "current_runtime": current_runtime,
            "checks": [asdict(c) for c in checks],
            "diagnostics": diagnostics,
        }

    if not isinstance(manifest, Mapping):
        _fail("MANIFEST_JSON_OBJECT", "bundle_manifest.json 根節點必須為 JSON 物件")
        return {
            "schema_version": "w6c.model_preflight.v1",
            "executed_at_utc": executed_at_utc,
            "bundle_label": bundle_label,
            "status": "failed",
            "reason": "invalid_manifest_structure",
            "model_artifact_present": True,
            "is_synthetic_bundle": None,
            "bundle_manifest_sha256": manifest_sha,
            "current_runtime": current_runtime,
            "checks": [asdict(c) for c in checks],
            "diagnostics": diagnostics,
        }

    # 1. Manifest SHA256 與模型版本核對（嚴格區分檔案雜湊檢核 vs 負責人外部鎖定之可信 Manifest）
    manifest_sha_pinned = False
    model_version_pinned = False
    if expected_manifest_sha256:
        exp_msha = expected_manifest_sha256.strip().lower()
        if not _is_valid_sha256_hex(exp_msha):
            _fail("MANIFEST_SHA256", f"參數 --expected-manifest-sha256 非合法 64 位小寫十六進位 SHA256：{exp_msha!r}")
        elif manifest_sha != exp_msha:
            _fail("MANIFEST_SHA256", f"bundle_manifest.json SHA256 不符（預期 {exp_msha}，實測 {manifest_sha}）")
        else:
            manifest_sha_pinned = True
            _pass("MANIFEST_SHA256", f"bundle_manifest.json SHA256 與負責人鎖定值吻合（{manifest_sha}）")
    else:
        _warn("MANIFEST_SHA256", f"未提供 --expected-manifest-sha256 進行外部鎖定；僅計算得本機雜湊 {manifest_sha}")

    schema_ver = manifest.get("artifact_schema_version")
    if schema_ver != MODEL_BUNDLE_SCHEMA_VERSION:
        _fail("BUNDLE_SCHEMA_VERSION", f"artifact_schema_version 預期 {MODEL_BUNDLE_SCHEMA_VERSION}，實測 {schema_ver!r}")
    else:
        _pass("BUNDLE_SCHEMA_VERSION", f"artifact_schema_version={MODEL_BUNDLE_SCHEMA_VERSION}")

    model_version = str(manifest.get("model_version") or "").strip() or None
    if not model_version:
        _fail("MODEL_VERSION", "manifest 缺少非空 model_version")
    elif expected_model_version:
        if model_version != expected_model_version.strip():
            _fail("MODEL_VERSION", f"model_version 預期 {expected_model_version!r}，實測 {model_version!r}")
        else:
            model_version_pinned = True
            _pass("MODEL_VERSION", f"model_version 與負責人鎖定值吻合（{model_version}）")
    else:
        _warn("MODEL_VERSION", f"未提供 --expected-model-version 進行外部鎖定（manifest 自述 {model_version}）")

    manifest_pinned_by_owner = manifest_sha_pinned and model_version_pinned

    # 2. Synthetic 防冒充與來源完整性／官方驗證三層分離檢查
    data_origin = str(manifest.get("data_origin") or "").strip().lower()
    is_synthetic_bundle = "synthetic" in data_origin or "synthetic" in (model_version or "").lower()
    snapshot_integrity_flag = manifest.get("snapshot_integrity_verified") is True
    official_origin_independently_verified = manifest.get("official_origin_independently_verified") is True

    if is_synthetic_bundle:
        if allow_synthetic:
            _warn(
                "DATA_ORIGIN_SYNTHETIC",
                f"偵測到合成測試模型封包（data_origin={data_origin!r}）；因傳入 --allow-synthetic 僅供離線契約測試，絕不可標記為正式 W3 模型。",
            )
        else:
            _fail(
                "DATA_ORIGIN_SYNTHETIC",
                f"拒絕合成模型封包通過正式預檢（data_origin={data_origin!r}）；不可將 Synthetic 模型冒充正式 W3 臺中模型。",
            )
    else:
        if not snapshot_integrity_flag:
            _fail(
                "SNAPSHOT_INTEGRITY_FLAG",
                f"非合成正式模型封包之 snapshot_integrity_verified 必須為 true（實測 {manifest.get('snapshot_integrity_verified')!r}）",
            )
        else:
            _pass(
                "DATA_ORIGIN",
                f"data_origin={manifest.get('data_origin')!r}, snapshot_integrity_verified=True, "
                f"official_origin_independently_verified={official_origin_independently_verified!r}（絕不因 source_sha256s 非空就推論官方來源已獨立加密驗證）",
            )

    if not is_synthetic_bundle and not manifest_pinned_by_owner:
        if allow_unpinned:
            _warn(
                "OWNER_MANIFEST_PIN",
                "未同時鎖定 --expected-manifest-sha256 與 --expected-model-version；因顯式傳入 --allow-unpinned 僅作本機雜湊檢視，絕不可宣稱已通過正式部署信任鎖定。",
            )
        else:
            _block(
                "OWNER_MANIFEST_PIN",
                "manifest_not_pinned_by_owner：正式模型預檢必須同時傳入負責人核准之 --expected-manifest-sha256 與 --expected-model-version，避免未鎖定 manifest 自述通過。",
            )

    # 3. 42 維特徵規格與嚴格欄位順序驗證
    feat_schema = manifest.get("feature_schema") if isinstance(manifest.get("feature_schema"), Mapping) else {}
    feat_ver = feat_schema.get("feature_schema_version")
    feat_names = feat_schema.get("feature_names")
    feat_count = feat_schema.get("feature_count")
    if feat_ver != FEATURE_SCHEMA_VERSION:
        _fail("FEATURE_SCHEMA_VERSION", f"feature_schema_version 預期 {FEATURE_SCHEMA_VERSION}，實測 {feat_ver!r}")
    elif feat_count != len(FEATURE_NAMES) or list(feat_names or []) != list(FEATURE_NAMES):
        _fail("FEATURE_SCHEMA_NAMES", f"特徵數量或 42 維欄位順序與 {FEATURE_SCHEMA_VERSION} 不一致")
    else:
        _pass("FEATURE_SCHEMA", f"{FEATURE_SCHEMA_VERSION}（{len(FEATURE_NAMES)} 維嚴格因果特徵順序完全一致）")

    # 4. Frozen Split Manifest SHA256 與來源雜湊格式驗證
    bundle_split_sha = str(manifest.get("split_manifest_sha256") or "").strip().lower() or None
    if resolved_expected_split_sha:
        if not _is_valid_sha256_hex(bundle_split_sha) or bundle_split_sha != resolved_expected_split_sha:
            _fail(
                "SPLIT_MANIFEST_SHA256",
                f"split_manifest_sha256 不符（預期 {resolved_expected_split_sha}，實測 {bundle_split_sha}）",
            )
        else:
            _pass("SPLIT_MANIFEST_SHA256", f"split_manifest_sha256 與 Frozen Split Manifest 一致（{bundle_split_sha}）")
    elif not is_synthetic_bundle:
        if not _is_valid_sha256_hex(bundle_split_sha):
            _fail("SPLIT_MANIFEST_SHA256", f"非合成正式模型封包之 split_manifest_sha256 非合法 64 位 SHA256（實測 {bundle_split_sha!r}）")
        else:
            _pass("SPLIT_MANIFEST_SHA256", f"split_manifest_sha256={bundle_split_sha}")
    else:
        _pass("SPLIT_MANIFEST_SHA256", f"split_manifest_sha256={bundle_split_sha}")

    source_shas = manifest.get("source_sha256s") if isinstance(manifest.get("source_sha256s"), list) else []
    if not source_shas:
        _fail("SOURCE_SHA256S", "manifest 缺少非空 source_sha256s")
    elif not all(_is_valid_sha256_hex(s) for s in source_shas):
        _fail("SOURCE_SHA256S", "source_sha256s 包含格式無效之非 64 位十六進位 SHA256")
    else:
        _pass("SOURCE_SHA256S", f"包含 {len(source_shas)} 筆格式有效之來源快照 SHA256（僅代表快照雜湊格式，不等同官方來源獨立簽章驗證）")

    # 5. 測站 × 時距覆蓋、Test 密封證據、.joblib SHA256 與檔案體積統計（支援 full 與 selected_only 雙模式）
    bundle_scope = str(manifest.get("bundle_scope") or "all_candidate_models")
    effective_selected_only = bool(selected_only) or (bundle_scope == "selected_best_only")
    stations_map = manifest.get("stations") if isinstance(manifest.get("stations"), Mapping) else {}
    station_horizon_coverage: list[dict[str, Any]] = []
    base_resolved = bdir.resolve()
    total_joblib_bytes = 0
    total_joblib_uncompressed_bytes = 0
    selected_joblib_bytes = 0
    selected_joblib_uncompressed_bytes = 0
    verified_file_count = 0
    expected_file_count = 0
    selected_best_models_ok = 0
    expected_pairs = len(stations_expected) * len(ALLOWED_HORIZONS)
    test_excluded_violations = 0
    sha_mismatch_count = 0
    missing_file_count = 0

    for sid in stations_expected:
        st_meta = stations_map.get(sid)
        if not isinstance(st_meta, Mapping):
            _fail("STATION_COVERAGE", f"模型封包缺少預期測站 station_id={sid}")
            continue
        horizons_meta = st_meta.get("horizons") if isinstance(st_meta.get("horizons"), Mapping) else {}
        selected_map = (
            st_meta.get("selected_models_by_horizon")
            if isinstance(st_meta.get("selected_models_by_horizon"), Mapping)
            else {}
        )
        for h in ALLOWED_HORIZONS:
            h_key = f"{h}h"
            h_meta = horizons_meta.get(h_key)
            if not isinstance(h_meta, Mapping):
                _fail("HORIZON_COVERAGE", f"測站 {sid} 缺少時距 {h_key} 模型定義")
                continue
            if int(h_meta.get("horizon_h", -1)) != h:
                _fail("HORIZON_VALUE", f"測站 {sid}/{h_key} horizon_h={h_meta.get('horizon_h')!r} 與鍵名不符")
            selected_best = str(h_meta.get("selected_best_ml_model") or "").strip()
            if not selected_best or selected_best not in EXPECTED_ML_MODELS:
                _fail("SELECTED_BEST_MODEL", f"測站 {sid}/{h_key} selected_best_ml_model={selected_best!r} 不合法")
            if selected_map and str(selected_map.get(h_key) or "").strip() != selected_best:
                _fail(
                    "SELECTED_MODEL_CONSISTENCY",
                    f"測站 {sid}/{h_key} selected_models_by_horizon 與 horizons.{h_key}.selected_best_ml_model 不一致",
                )

            models_dict = h_meta.get("models") if isinstance(h_meta.get("models"), Mapping) else {}
            if selected_best not in models_dict:
                _fail("SELECTED_MODEL_MISSING", f"測站 {sid}/{h_key} 缺少最佳模型 {selected_best} 之檔案定義")

            pair_best_ok = False
            pair_selected_file = None
            pair_selected_bytes = None
            pair_val_mae = None
            pair_val_skill = None

            target_models = (
                [(selected_best, models_dict[selected_best])]
                if (effective_selected_only and selected_best in models_dict)
                else list(models_dict.items())
            )
            for m_name, m_meta in target_models:
                expected_file_count += 1
                if not isinstance(m_meta, Mapping):
                    _fail("MODEL_ENTRY", f"測站 {sid}/{h_key}/{m_name} 模型項目非物件")
                    continue
                if m_meta.get("fit_window_role") != EXPECTED_FIT_WINDOW_ROLE or m_meta.get("test_excluded") is not True:
                    test_excluded_violations += 1
                    _fail(
                        "TEST_EXCLUSION_EVIDENCE",
                        f"測站 {sid}/{h_key}/{m_name} 未符合 Train+Validation 排除 Test 契約"
                        f"（fit_window_role={m_meta.get('fit_window_role')!r}, test_excluded={m_meta.get('test_excluded')!r}）",
                    )

                rel_file = str(m_meta.get("file") or "").strip()
                exp_sha = str(m_meta.get("sha256") or "").strip().lower()
                if not rel_file or not _is_valid_sha256_hex(exp_sha):
                    _fail("MODEL_FILE_METADATA", f"測站 {sid}/{h_key}/{m_name} 缺少 file 或非合法 64 位 sha256")
                    continue
                # 防止路徑穿越
                if "/" in rel_file or "\\" in rel_file or ".." in rel_file:
                    _fail("MODEL_FILE_PATH_TRAVERSAL", f"不合法模型檔名（禁止子目錄或路徑穿越）：{rel_file!r}")
                    continue
                fpath = (base_resolved / rel_file).resolve()
                if fpath.parent != base_resolved or not fpath.is_file():
                    missing_file_count += 1
                    _fail("MODEL_FILE_MISSING", f"模型檔案缺失：{rel_file}")
                    continue

                actual_sha = _sha256_file(fpath)
                fsize = fpath.stat().st_size
                uncomp = _estimate_joblib_uncompressed_bytes(fpath) or fsize
                total_joblib_bytes += fsize
                total_joblib_uncompressed_bytes += uncomp

                if actual_sha != exp_sha:
                    sha_mismatch_count += 1
                    _fail("MODEL_FILE_SHA256", f"{rel_file} SHA256 不符（預期 {exp_sha}，實測 {actual_sha}）")
                    continue

                verified_file_count += 1
                if m_name == selected_best:
                    pair_best_ok = True
                    pair_selected_file = rel_file
                    pair_selected_bytes = fsize
                    selected_joblib_bytes += fsize
                    selected_joblib_uncompressed_bytes += uncomp
                    val_ref = (
                        m_meta.get("validation_error_reference")
                        if isinstance(m_meta.get("validation_error_reference"), Mapping)
                        else {}
                    )
                    pair_val_mae = val_ref.get("mae_ug_m3")
                    pair_val_skill = val_ref.get("skill_mae_vs_persistence")

            if pair_best_ok:
                selected_best_models_ok += 1

            station_horizon_coverage.append(
                {
                    "station_id": sid,
                    "station_name": st_meta.get("station_name"),
                    "horizon_h": h,
                    "selected_best_ml_model": selected_best,
                    "selected_file": pair_selected_file,
                    "selected_file_bytes": pair_selected_bytes,
                    "val_mae_ug_m3": pair_val_mae,
                    "val_skill_mae": pair_val_skill,
                    "verified": pair_best_ok,
                }
            )

    if test_excluded_violations == 0 and expected_file_count > 0:
        _pass("TEST_EXCLUSION_EVIDENCE", f"全數 {expected_file_count} 個模型皆確認 fit_window_role={EXPECTED_FIT_WINDOW_ROLE} 且 test_excluded=true")
    if sha_mismatch_count == 0 and missing_file_count == 0 and verified_file_count == expected_file_count and expected_file_count > 0:
        _pass("JOBLIB_FILES_SHA256", f"全部 {verified_file_count}/{expected_file_count} 個 .joblib 模型檔案 SHA256 驗證通過")
    if selected_best_models_ok == expected_pairs:
        _pass("STATION_HORIZON_BEST_MODELS", f"{selected_best_models_ok}/{expected_pairs} 個測站×時距最佳模型全數齊全並通過驗證")

    # 6. Runtime / ABI 相容性風險檢核（比較封包訓練環境、目前執行環境與目標 Vercel Python 3.12）
    manifest_runtime = manifest.get("runtime_versions") if isinstance(manifest.get("runtime_versions"), Mapping) else {}
    manifest_py_mm = _python_major_minor(manifest_runtime.get("python"))
    current_py_mm = _python_major_minor(current_runtime.get("python"))
    abi_compatibility: dict[str, Any] = {
        "manifest_python": manifest_runtime.get("python"),
        "current_python": current_runtime.get("python"),
        "vercel_target_python_minor": VERCEL_TARGET_PYTHON_MINOR,
        "python_minor_matches_current": manifest_py_mm == current_py_mm,
        "python_minor_matches_vercel_312": manifest_py_mm == VERCEL_TARGET_PYTHON_MINOR,
        "package_mismatches_vs_current": {},
    }
    for pkg in ("numpy", "scipy", "scikit_learn", "joblib", "xgboost"):
        m_ver = manifest_runtime.get(pkg)
        c_ver = current_runtime.get(pkg)
        if c_ver is not None and m_ver is not None and str(m_ver) != str(c_ver):
            abi_compatibility["package_mismatches_vs_current"][pkg] = {
                "manifest": str(m_ver),
                "current": str(c_ver),
            }

    if manifest_py_mm and manifest_py_mm != VERCEL_TARGET_PYTHON_MINOR:
        _warn(
            "VERCEL_PYTHON_ABI_COMPAT",
            f"模型封包於 Python {manifest_runtime.get('python')} 序列化，與目標 Vercel Runtime（Python {VERCEL_TARGET_PYTHON_MINOR}）次版本不同；"
            "W6c2 部署前須於目標 Linux Python 3.12 容器實測 joblib.load() 與 scikit-learn／XGBoost／NumPy 數值一致性（或以鎖定 Python 3.12 依原 Frozen Split 重產模型封包）。",
        )
    if abi_compatibility["package_mismatches_vs_current"]:
        _warn(
            "ML_RUNTIME_VERSION_DIFF",
            f"本機套件版本與 manifest 紀錄存在差異：{abi_compatibility['package_mismatches_vs_current']}（scikit-learn / joblib 跨版反序列化存在 ABI 風險）。",
        )

    # 7. 選填：實際呼叫 PM25ForecastService.load() 驗證載入（僅在前面無 failed 時執行）
    load_verified: bool | None = None
    if verify_load:
        if has_failure:
            load_verified = False
            _fail("VERIFY_LOAD_SKIPPED", "因前置 SHA256 或契約驗證失敗，已拒絕反序列化任何 .joblib 檔案。")
        else:
            try:
                from airguard.ml import ModelCompatibilityError, PM25ForecastService
            except ImportError:
                load_verified = False
                _block("VERIFY_LOAD_RUNTIME", "目前環境未安裝 scikit-learn／xgboost 等 ML 推論套件，無法執行 --verify-load。")
            else:
                try:
                    svc = PM25ForecastService.load(
                        bdir,
                        selected_only=effective_selected_only,
                        expected_manifest_sha256=expected_manifest_sha256,
                    )
                    loaded_count = len(svc._pipelines)
                    load_verified = True
                    _pass(
                        "VERIFY_LOAD",
                        f"PM25ForecastService.load(selected_only={effective_selected_only}) 成功反序列化 {loaded_count} 個內部受信任模型管線",
                    )
                except (ModelCompatibilityError, OSError, ValueError, RuntimeError) as exc:
                    load_verified = False
                    _fail("VERIFY_LOAD", f"PM25ForecastService.load() 載入失敗：{type(exc).__name__}")

    file_integrity_verified = (
        sha_mismatch_count == 0
        and missing_file_count == 0
        and test_excluded_violations == 0
        and verified_file_count == expected_file_count
        and expected_file_count > 0
        and selected_best_models_ok == expected_pairs
        and (is_synthetic_bundle or snapshot_integrity_flag)
    )

    # 整體狀態優先序：failed > blocked > ready
    if has_failure:
        overall_status = "failed"
        reason = "preflight_contract_or_integrity_failed"
    elif has_block:
        overall_status = "blocked"
        reason = "manifest_not_pinned_by_owner" if (not is_synthetic_bundle and not manifest_pinned_by_owner) else "preflight_blocked"
    else:
        overall_status = "ready"
        if is_synthetic_bundle:
            reason = "verified_synthetic_test_bundle"
        elif manifest_pinned_by_owner:
            reason = "verified_pinned_w3_bundle"
        else:
            reason = "unpinned_local_integrity_only_not_production_trusted"

    size_summary = {
        "bundle_manifest_bytes": manifest_bytes,
        "all_models_count": verified_file_count,
        "all_models_compressed_bytes": total_joblib_bytes + manifest_bytes,
        "all_models_compressed_mib": round((total_joblib_bytes + manifest_bytes) / (1024 * 1024), 2),
        "all_models_uncompressed_est_bytes": total_joblib_uncompressed_bytes + manifest_bytes,
        "all_models_uncompressed_est_mib": round((total_joblib_uncompressed_bytes + manifest_bytes) / (1024 * 1024), 2),
        "selected_best_models_count": selected_best_models_ok,
        "selected_best_compressed_bytes": selected_joblib_bytes + manifest_bytes,
        "selected_best_compressed_mib": round((selected_joblib_bytes + manifest_bytes) / (1024 * 1024), 2),
        "selected_best_uncompressed_est_bytes": selected_joblib_uncompressed_bytes + manifest_bytes,
        "selected_best_uncompressed_est_mib": round((selected_joblib_uncompressed_bytes + manifest_bytes) / (1024 * 1024), 2),
    }

    return {
        "schema_version": "w6c.model_preflight.v1",
        "executed_at_utc": executed_at_utc,
        "bundle_label": bundle_label,
        "status": overall_status,
        "reason": reason,
        "model_artifact_present": True,
        "is_synthetic_bundle": is_synthetic_bundle,
        "bundle_scope": "selected_best_only" if effective_selected_only else "all_candidate_models",
        "file_integrity_verified": file_integrity_verified,
        "manifest_pinned_by_owner": manifest_pinned_by_owner,
        "bundle_manifest_sha256": manifest_sha,
        "parent_bundle_manifest_sha256": manifest.get("parent_bundle_manifest_sha256"),
        "model_version": model_version,
        "artifact_schema_version": schema_ver,
        "feature_schema_version": feat_ver,
        "feature_count": feat_count,
        "split_manifest_sha256": bundle_split_sha,
        "station_canonical_series_sha256": {
            str(sid): (
                str(stations_map[sid].get("canonical_series_sha256")).strip().lower()
                if isinstance(stations_map.get(sid), Mapping)
                and stations_map[sid].get("canonical_series_sha256")
                else None
            )
            for sid in expected_stations
            if sid in stations_map
        },
        "source_sha256s": [str(s) for s in source_shas],
        "data_origin": manifest.get("data_origin"),
        "snapshot_integrity_verified": snapshot_integrity_flag,
        "official_origin_independently_verified": official_origin_independently_verified,
        "load_verified": load_verified,
        "manifest_runtime": dict(manifest_runtime),
        "current_runtime": current_runtime,
        "abi_compatibility": abi_compatibility,
        "size_summary": size_summary,
        "station_horizon_coverage": station_horizon_coverage,
        "checks": [asdict(c) for c in checks],
        "warnings": warnings,
        "diagnostics": diagnostics,
    }


def render_markdown_report(report: Mapping[str, Any]) -> str:
    lines = [
        "# W6c Model Bundle Preflight Report",
        "",
        f"- **Executed (UTC)**: `{report['executed_at_utc']}`",
        f"- **Bundle Label**: `{report['bundle_label']}`",
        f"- **Status**: **`{report['status']}`**（reason: `{report['reason']}`）",
        f"- **Model Artifact Present**: `{report['model_artifact_present']}`",
        f"- **Is Synthetic Bundle**: `{report.get('is_synthetic_bundle')}`",
        f"- **Bundle Scope**: `{report.get('bundle_scope') or 'unknown'}`",
        f"- **File Integrity Verified (SHA256 + Schema)**: `{report.get('file_integrity_verified')}`",
        f"- **Manifest Pinned by Owner (SHA256 + Version)**: `{report.get('manifest_pinned_by_owner')}`",
        f"- **Official Origin Independently Verified**: `{report.get('official_origin_independently_verified')}`",
        f"- **Model Version**: `{report.get('model_version') or 'unavailable'}`",
        f"- **Bundle Manifest SHA256**: `{report.get('bundle_manifest_sha256') or 'unavailable'}`",
        f"- **Frozen Split Manifest SHA256**: `{report.get('split_manifest_sha256') or 'unavailable'}`",
        f"- **Load Verified (`--verify-load`)**: `{report.get('load_verified')}`",
    ]
    sz = report.get("size_summary")
    if isinstance(sz, Mapping):
        lines.extend(
            [
                "",
                "## Asset Size Footprint",
                "",
                "| Scope | Model Count | Compressed on Disk (MiB) | Estimated Uncompressed (MiB) |",
                "|---|---:|---:|---:|",
                f"| All bundled models + manifest | {sz['all_models_count']} | {sz['all_models_compressed_mib']:.2f} | {sz['all_models_uncompressed_est_mib']:.2f} |",
                f"| Selected best models only (18 pairs) + manifest | {sz['selected_best_models_count']} | {sz['selected_best_compressed_mib']:.2f} | {sz['selected_best_uncompressed_est_mib']:.2f} |",
            ]
        )

    cov = report.get("station_horizon_coverage") or []
    if cov:
        lines.extend(
            [
                "",
                "## Station × Horizon Best Model Coverage",
                "",
                "| Station | Horizon | Selected Best ML | File | Disk Size (KiB) | Val MAE (μg/m³) | Val Skill | Verified |",
                "|---|---:|---|---|---:|---:|---:|---|",
            ]
        )
        for row in cov:
            kib = f"{row['selected_file_bytes'] / 1024:.1f}" if row.get("selected_file_bytes") is not None else "-"
            mae = f"{row['val_mae_ug_m3']:.4f}" if row.get("val_mae_ug_m3") is not None else "-"
            skill = f"{row['val_skill_mae']:+.4f}" if row.get("val_skill_mae") is not None else "-"
            lines.append(
                f"| `{row['station_id']}` {row.get('station_name') or ''} | `{row['horizon_h']}h` | "
                f"`{row['selected_best_ml_model']}` | `{row.get('selected_file') or '-'}` | {kib} | {mae} | {skill} | `{row['verified']}` |"
            )

    lines.extend(["", "## Verification Checks", "", "| Check ID | Status | Detail |", "|---|---|---|"])
    for chk in report.get("checks") or []:
        detail = str(chk.get("detail") or "").replace("|", "\\|")
        lines.append(f"| `{chk['check_id']}` | **`{chk['status']}`** | {detail} |")

    if report.get("warnings"):
        lines.extend(["", "## Warnings", ""])
        for w in report["warnings"]:
            lines.append(f"- {w}")

    if report.get("diagnostics"):
        lines.extend(["", "## Diagnostics", ""])
        for d in report["diagnostics"]:
            lines.append(f"- {d}")

    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AirGuard AI W6c1｜唯讀 W3 模型封包前置驗證工具（零密鑰、不外洩本機絕對路徑）"
    )
    parser.add_argument("--bundle-dir", default=str(DEFAULT_BUNDLE_DIR), help="模型封包目錄（預設 models/w3_taichung6）")
    parser.add_argument(
        "--expected-stations",
        default=",".join(EXPECTED_TAICHUNG_STATIONS),
        help="逗號分隔預期測站 ID（預設 28,29,30,31,32,88）",
    )
    parser.add_argument("--expected-manifest-sha256", default=None, help="選填：預期 bundle_manifest.json SHA256")
    parser.add_argument("--expected-model-version", default=None, help="選填：預期 model_version")
    parser.add_argument("--expected-split-manifest-sha256", default=None, help="選填：預期 Frozen Split Manifest SHA256")
    parser.add_argument("--split-manifest", default=None, help="選填：既有 Frozen Split Manifest 路徑（自動計算 SHA256 比對）")
    parser.add_argument("--selected-only", action="store_true", help="僅驗證並載入各站×時距選定最佳模型（適用於精選 18 模型部署封包）")
    parser.add_argument("--allow-unpinned", action="store_true", help="僅供本機唯讀檢視：允許未外部鎖定 Manifest SHA／版本（仍標記 manifest_pinned_by_owner=false）")
    parser.add_argument("--allow-synthetic", action="store_true", help="僅供離線契約測試：允許驗證合成模型封包（仍標記 is_synthetic_bundle=true）")
    parser.add_argument("--verify-load", action="store_true", help="於 SHA256 全部通過後呼叫 PM25ForecastService.load() 驗證反序列化")
    parser.add_argument("--json-out", default=None, help="選填：輸出 JSON 報告路徑")
    parser.add_argument("--md-out", default=None, help="選填：輸出 Markdown 報告路徑")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="標準輸出格式")
    args = parser.parse_args(argv)

    try:
        report = run_w6c_model_preflight(
            bundle_dir=args.bundle_dir,
            expected_stations=args.expected_stations,
            expected_manifest_sha256=args.expected_manifest_sha256,
            expected_model_version=args.expected_model_version,
            expected_split_manifest_sha256=args.expected_split_manifest_sha256,
            split_manifest_path=args.split_manifest,
            selected_only=args.selected_only,
            allow_unpinned=args.allow_unpinned,
            allow_synthetic=args.allow_synthetic,
            verify_load=args.verify_load,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md_text = render_markdown_report(report)
    if args.md_out:
        md_p = Path(args.md_out)
        md_p.parent.mkdir(parents=True, exist_ok=True)
        md_p.write_text(md_text, encoding="utf-8")

    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(md_text)

    if report["status"] == "ready":
        return 0
    if report["status"] == "blocked":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
