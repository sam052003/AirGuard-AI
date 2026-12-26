"""W6-RealML-G2｜隔離 Vercel ML Canary 私有模型安全交付、載入前雜湊守門與非生產推論自檢。

嚴格安全與誠實邊界：
1. 本模組僅供「獨立隔離之 ML Canary 部署」使用，絕不影響既有 Lite Production（`air-guard-ai-pm7m`）。
2. 支援兩種私有交付管道（皆禁止公開倉庫、公開 URL、Public Vercel Blob、公開 CI Artifacts／Logs）：
   - `github_private_release`：僅供 G2 隔離實驗一次性拉取私有 Release 內之 `w3_taichung6_selected18.tar.gz`
     （先向 GitHub API 驗證 `repo.private === true`、拒絕 `sam052003/AirGuard-AI`、跨主機重導剝離 Authorization、
     有界讀取 `<= 50 MiB`；不下載也不需要 `windows_baseline_minimal.json`；非永久正式模型來源）。
   - `vercel_private_blob`：僅允許 `https://*.private.blob.vercel-storage.com/...`（明確拒絕 `*.public.blob.vercel-storage.com`
     與非 HTTPS／任意第三方主機），需經 Owner 另行核准私有 Store 與唯讀 Token 後始可啟用。
   - `local_dir`：僅供離線單元測試或本機受控目錄驗證使用。
3. **先驗完整雜湊與結構，後載入 joblib**：
   - 在任何 `PM25ForecastService.load()` / `joblib.load()` 呼叫之前，強制核對：
     - Linux CPU-only（`nvidia_cuda_mib == 0.0`）
     - `bundle_manifest.json` SHA256 == `AIRGUARD_MODEL_MANIFEST_SHA256`
     - `parent_bundle_manifest_sha256` == `AIRGUARD_MODEL_PARENT_MANIFEST_SHA256`
     - `split_manifest_sha256` == `AIRGUARD_MODEL_SPLIT_MANIFEST_SHA256`
     - `model_version` == `AIRGUARD_MODEL_VERSION`
     - `w3.features.v1` 精確 42 維特徵名稱與順序
     - 臺中六站（`28, 29, 30, 31, 32, 88`）× `1/3/6h` ＝ 精確 18 檔唯一 `.joblib` 磁碟 SHA256、無多餘 `.joblib`、`test_excluded == True`
   - 暖啟動重用 `/tmp` 快取目錄時亦會重新驗證全檔 SHA256，防 `/tmp` 損毀或竄改。
4. **絕不輸出原始預測向量、模型二進位、Token 或本機絕對路徑**；非生產自檢（`run_non_production_18_model_probe`）
   明確標示 `uses_non_production_synthetic_input=True`、`hourly_history_fresh_verified=False`、`ml_live_verified=False`。
"""
from __future__ import annotations

import ctypes
import hashlib
import importlib.metadata
import json
import math
import os
import re
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .agent.adapters import resolve_trusted_forecast_service
from .baselines import ALLOWED_HORIZONS
from .features import FEATURE_NAMES, FEATURE_SCHEMA_VERSION
from .moenv import UTC

CANARY_RUNTIME_SCHEMA_VERSION = "w6.realml_g2_canary_runtime.v1"
PUBLIC_REPO_SLUG = "sam052003/AirGuard-AI"
OFFICIAL_TAICHUNG_STATIONS: tuple[str, ...] = ("28", "29", "30", "31", "32", "88")
EXPECTED_OFFICIAL_PAIRS: frozenset[tuple[str, int]] = frozenset(
    (sid, h) for sid in OFFICIAL_TAICHUNG_STATIONS for h in ALLOWED_HORIZONS
)
NON_PROD_PROBE_ORIGIN_UTC = datetime(2026, 12, 1, 6, 0, 0, tzinfo=UTC)

SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SAFE_TAG_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
SAFE_ARCHIVE_ASSET_RE = re.compile(r"^[A-Za-z0-9._-]{1,140}\.tar\.gz$")
SAFE_JOBLIB_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.joblib$")
PRIVATE_VERCEL_BLOB_HOST_RE = re.compile(r"^[a-z0-9-]+\.private\.blob\.vercel-storage\.com$")

MAX_API_JSON_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_CANARY_DOWNLOAD_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_SINGLE_MEMBER_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_TOTAL_EXTRACTED_BYTES = 100 * 1024 * 1024  # 100 MiB
MAX_ARCHIVE_MEMBERS = 22
READ_CHUNK_BYTES = 64 * 1024  # 64 KiB

ALLOWED_GITHUB_ASSET_REDIRECT_HOSTS: frozenset[str] = frozenset(
    {
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com",
    }
)

# 僅允許以下暫時性網路／權杖／上游錯誤於冷卻時間後在有界次數內重試；
# 任何 SHA256 不符、缺站、CUDA、公開來源、超限、封包竄改或反序列化不相容一律視為永久拒絕（Fail-Closed，不重試）。
TRANSIENT_CANARY_FETCH_ERRORS: frozenset[str] = frozenset(
    {
        "private_asset_download_timeout",
        "private_asset_fetch_failed",
        "private_repo_lookup_failed",
        "private_asset_download_failed",
        "private_asset_auth_failed",
    }
)
DEFAULT_MAX_TRANSIENT_ATTEMPTS = 3
DEFAULT_RETRY_COOLDOWN_SEC = 15.0
DEFAULT_RETRY_MAX_COOLDOWN_SEC = 60.0


class CanaryDownloadLimitError(ValueError):
    """私有模型下載回應超過安全位元組上限。"""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def measure_runtime_nvidia_cuda_mib(
    *,
    distributions_fn: Callable[[], Any] | None = None,
) -> float:
    """實測目前 Python 執行環境之 `nvidia-*` CUDA 套件磁碟體積（MiB），用於保證 CPU-only 隔離。"""
    dists = distributions_fn() if distributions_fn is not None else importlib.metadata.distributions()
    total_bytes = 0
    seen: set[str] = set()
    for dist in dists:
        raw_name = dist.metadata.get("Name") or ""
        name = raw_name.strip().lower().replace("_", "-")
        if not name.startswith("nvidia-") or name in seen:
            continue
        seen.add(name)
        pkg_bytes = 0
        for rel in dist.files or []:
            try:
                fp = dist.locate_file(rel)
                if fp.exists() and fp.is_file():
                    pkg_bytes += fp.stat().st_size
            except OSError:
                continue
        total_bytes += max(pkg_bytes, 10_486)
    return round(total_bytes / (1024.0 * 1024.0), 2)


def measure_peak_rss_mib() -> float | None:
    """量測目前行程峰值常駐記憶體（MiB）。"""
    try:
        import resource  # type: ignore[import-not-found]

        usage = resource.getrusage(resource.RUSAGE_SELF)
        if sys.platform == "darwin":
            return round(float(usage.ru_maxrss) / (1024.0 * 1024.0), 2)
        return round(float(usage.ru_maxrss) / 1024.0, 2)
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            handle_fn = ctypes.windll.kernel32.GetCurrentProcess  # type: ignore[attr-defined]
            handle_fn.restype = ctypes.c_void_p
            handle = handle_fn()
            k32_mem = ctypes.windll.kernel32.K32GetProcessMemoryInfo  # type: ignore[attr-defined]
            k32_mem.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
            k32_mem.restype = ctypes.c_int
            if k32_mem(handle, ctypes.byref(counters), counters.cb):
                return round(float(counters.PeakWorkingSetSize) / (1024.0 * 1024.0), 2)
        except Exception:
            return None
    return None


def _read_bounded_bytes(resp: Any, *, max_bytes: int) -> bytes:
    """以有界串流方式讀取 HTTP 回應，核對 Content-Length 與實際位元組上限。"""
    if max_bytes <= 0:
        raise ValueError("invalid_max_bytes")
    headers = getattr(resp, "headers", None)
    if headers is not None and hasattr(headers, "get"):
        raw_cl = headers.get("Content-Length")
        if raw_cl is not None:
            try:
                declared = int(str(raw_cl).strip())
            except ValueError as exc:
                raise CanaryDownloadLimitError("invalid_content_length") from exc
            if declared < 0 or declared > max_bytes:
                raise CanaryDownloadLimitError("content_length_exceeded")
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(min(READ_CHUNK_BYTES, max_bytes - total + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise CanaryDownloadLimitError("stream_size_limit_exceeded")
        chunks.append(chunk)
    return b"".join(chunks)


class _StrictRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跨主機重導時僅放行白名單主機並強制剝離 Authorization 標頭。"""

    def __init__(self, allowed_hosts: frozenset[str]) -> None:
        super().__init__()
        self._allowed_hosts = allowed_hosts

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        parsed = urllib.parse.urlparse(newurl)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or host not in self._allowed_hosts:
            raise urllib.error.URLError("blocked_untrusted_redirect_host")
        safe_headers = {
            k: v
            for k, v in req.header_items()
            if k.lower() not in {"authorization", "host"}
        }
        return urllib.request.Request(newurl, headers=safe_headers, method="GET")


def _default_https_fetch(
    url: str,
    *,
    headers: Mapping[str, str],
    timeout_sec: float = 20.0,
    max_bytes: int = MAX_CANARY_DOWNLOAD_BYTES,
    allowed_hosts: frozenset[str] | None = None,
    allowed_redirect_hosts: frozenset[str] = frozenset(),
) -> tuple[int, bytes]:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        raise ValueError("https_url_required")
    if allowed_hosts is not None and host not in allowed_hosts:
        raise ValueError("untrusted_download_host")
    opener = urllib.request.build_opener(_StrictRedirectHandler(allowed_redirect_hosts))
    req = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            return int(resp.status), _read_bounded_bytes(resp, max_bytes=max_bytes)
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""


def validate_private_vercel_blob_url(url: str) -> tuple[bool, str | None]:
    """嚴格驗證 Private Vercel Blob URL，明確拒絕 *.public.blob.vercel-storage.com 與非 HTTPS 網址。"""
    text = (url or "").strip()
    if not text:
        return False, "private_blob_url_required"
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme != "https":
        return False, "private_blob_https_required"
    host = (parsed.hostname or "").lower()
    if ".public.blob.vercel-storage.com" in host:
        return False, "public_vercel_blob_disallowed"
    if not PRIVATE_VERCEL_BLOB_HOST_RE.fullmatch(host):
        return False, "untrusted_private_blob_host"
    if not parsed.path or not parsed.path.endswith(".tar.gz"):
        return False, "private_blob_must_target_tar_gz_archive"
    return True, None


def validate_private_github_release_config(
    *,
    private_repo: str,
    release_tag: str,
    asset_name: str,
) -> tuple[bool, str | None]:
    repo_s = (private_repo or "").strip()
    tag_s = (release_tag or "").strip()
    asset_s = (asset_name or "").strip()
    if not repo_s or "://" in repo_s or not REPO_SLUG_RE.fullmatch(repo_s):
        return False, "invalid_private_github_repo"
    if repo_s.lower() == PUBLIC_REPO_SLUG.lower():
        return False, "public_repo_disallowed_for_canary_models"
    if not SAFE_TAG_RE.fullmatch(tag_s):
        return False, "invalid_private_release_tag"
    if not SAFE_ARCHIVE_ASSET_RE.fullmatch(asset_s):
        return False, "invalid_private_release_asset_name"
    return True, None


def safe_extract_canary_tarball(
    tarball_path: Path,
    dest_dir: Path,
) -> tuple[bool, list[str], list[str]]:
    """安全解壓精選 18 模型 tar.gz（封鎖路徑穿越、符號連結、多餘副檔名與超大成員）。"""
    errors: list[str] = []
    extracted: list[str] = []
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    total_bytes = 0

    try:
        with tarfile.open(tarball_path, mode="r:*") as tf:
            members = tf.getmembers()
            if not members:
                return False, ["empty_canary_archive"], []
            if len(members) > MAX_ARCHIVE_MEMBERS:
                return False, ["canary_archive_member_count_exceeded"], []
            for m in members:
                if m.isdir():
                    continue
                if m.issym() or m.islnk() or not m.isfile():
                    errors.append("canary_archive_disallowed_member_type")
                    continue
                if m.size < 0 or m.size > MAX_SINGLE_MEMBER_BYTES:
                    errors.append("canary_archive_member_size_exceeded")
                    continue
                total_bytes += m.size
                if total_bytes > MAX_TOTAL_EXTRACTED_BYTES:
                    errors.append("canary_archive_total_size_exceeded")
                    break
                raw_name = m.name.replace("\\", "/")
                if not raw_name or raw_name.startswith("/") or ".." in Path(raw_name).parts:
                    errors.append("canary_archive_path_traversal_detected")
                    continue
                while raw_name.startswith("./"):
                    raw_name = raw_name[2:]
                if not raw_name or raw_name.startswith("/") or ".." in Path(raw_name).parts:
                    errors.append("canary_archive_path_traversal_detected")
                    continue
                parts = Path(raw_name).parts
                if len(parts) > 2:
                    errors.append("canary_archive_nested_directory_disallowed")
                    continue
                fname = parts[-1]
                if not (fname == "bundle_manifest.json" or SAFE_JOBLIB_FILENAME_RE.fullmatch(fname)):
                    errors.append("canary_archive_unexpected_filename")
                    continue
                if fname in extracted:
                    errors.append("canary_archive_duplicate_filename")
                    continue
                target = (dest_dir / fname).resolve()
                if target.parent != dest_resolved:
                    errors.append("canary_archive_path_escape_detected")
                    continue
                fh = tf.extractfile(m)
                if fh is None:
                    errors.append("canary_archive_unreadable_member")
                    continue
                with fh:
                    target.write_bytes(fh.read())
                extracted.append(fname)
    except (tarfile.TarError, OSError):
        return False, ["canary_archive_corrupt_or_unreadable"], []

    return len(errors) == 0, list(dict.fromkeys(errors)), sorted(extracted)


def verify_canary_bundle_before_load(
    *,
    bundle_dir: Path,
    expected_manifest_sha256: str,
    expected_parent_manifest_sha256: str,
    expected_model_version: str,
    expected_split_manifest_sha256: str | None = None,
    allow_synthetic_for_tests: bool = False,
    nvidia_mib_fn: Callable[[], float] | None = None,
) -> tuple[bool, list[str], dict[str, Any]]:
    """在呼叫任何 `joblib.load()` 前，核對 CPU-only、雙重 Manifest SHA256、18 檔 SHA256、42 維特徵與 test_excluded。"""
    errors: list[str] = []
    sel_pin = (expected_manifest_sha256 or "").strip().lower()
    parent_pin = (expected_parent_manifest_sha256 or "").strip().lower()
    split_pin = (expected_split_manifest_sha256 or "").strip().lower() or None
    mv_pin = (expected_model_version or "").strip()

    if not SHA256_HEX_RE.fullmatch(sel_pin):
        errors.append("model_manifest_sha256_required_or_invalid")
    if not SHA256_HEX_RE.fullmatch(parent_pin):
        errors.append("model_parent_manifest_sha256_required_or_invalid")
    if split_pin is not None and not SHA256_HEX_RE.fullmatch(split_pin):
        errors.append("model_split_manifest_sha256_invalid")
    if not mv_pin:
        errors.append("model_version_required")

    cuda_mib = (nvidia_mib_fn or measure_runtime_nvidia_cuda_mib)()
    if cuda_mib > 0.0:
        errors.append(f"linux_cuda_wheel_detected:{cuda_mib:.2f}_mib")

    manifest_path = bundle_dir / "bundle_manifest.json"
    if not manifest_path.is_file():
        return False, list(dict.fromkeys(errors + ["model_bundle_missing"])), {"nvidia_cuda_mib": cuda_mib}

    actual_sel_sha = _sha256_file(manifest_path)
    if SHA256_HEX_RE.fullmatch(sel_pin) and actual_sel_sha != sel_pin:
        errors.append("selected_manifest_sha256_mismatch")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return False, list(dict.fromkeys(errors + ["selected_manifest_unreadable"])), {"nvidia_cuda_mib": cuda_mib}
    if not isinstance(manifest, Mapping):
        return False, list(dict.fromkeys(errors + ["selected_manifest_not_object"])), {"nvidia_cuda_mib": cuda_mib}

    origin = str(manifest.get("data_origin") or "").strip().lower()
    actual_mv = str(manifest.get("model_version") or "").strip()
    is_synth = origin in {"synthetic", "synthetic_fixture"} or "syntheti" in actual_mv.lower()
    if is_synth and not allow_synthetic_for_tests:
        errors.append("synthetic_bundle_disallowed_in_canary")

    actual_parent = str(manifest.get("parent_bundle_manifest_sha256") or "").strip().lower()
    if not SHA256_HEX_RE.fullmatch(actual_parent) or (SHA256_HEX_RE.fullmatch(parent_pin) and actual_parent != parent_pin):
        errors.append("parent_bundle_manifest_sha256_mismatch")

    actual_split = str(manifest.get("split_manifest_sha256") or "").strip().lower()
    if split_pin is not None and actual_split != split_pin:
        errors.append("split_manifest_sha256_mismatch")

    if mv_pin and actual_mv != mv_pin:
        errors.append("model_version_mismatch")

    fs = manifest.get("feature_schema") if isinstance(manifest.get("feature_schema"), Mapping) else {}
    fs_ver = fs.get("feature_schema_version") or fs.get("schema_version") or fs.get("version")
    fs_names = fs.get("feature_names")
    if fs_ver != FEATURE_SCHEMA_VERSION or not isinstance(fs_names, list) or tuple(fs_names) != FEATURE_NAMES:
        errors.append("feature_schema_mismatch")

    stations = manifest.get("stations") if isinstance(manifest.get("stations"), Mapping) else {}
    station_ids = sorted(str(s) for s in stations.keys())
    if not allow_synthetic_for_tests and set(station_ids) != set(OFFICIAL_TAICHUNG_STATIONS):
        errors.append("incomplete_taichung6_coverage")

    verified_files: dict[str, str] = {}
    verified_pairs: set[tuple[str, int]] = set()
    target_stations = list(OFFICIAL_TAICHUNG_STATIONS) if not allow_synthetic_for_tests else station_ids
    for sid in target_stations:
        st_meta = stations.get(sid)
        if not isinstance(st_meta, Mapping):
            errors.append("incomplete_taichung6_coverage")
            continue
        horizons_meta = st_meta.get("horizons") if isinstance(st_meta.get("horizons"), Mapping) else {}
        for h in ALLOWED_HORIZONS:
            h_meta = horizons_meta.get(f"{h}h")
            if not isinstance(h_meta, Mapping):
                errors.append("incomplete_taichung6_coverage")
                continue
            best = str(h_meta.get("selected_best_ml_model") or "").strip()
            models_map = h_meta.get("models") if isinstance(h_meta.get("models"), Mapping) else {}
            m_meta = models_map.get(best) if best else None
            if not isinstance(m_meta, Mapping):
                errors.append("incomplete_taichung6_coverage")
                continue
            if m_meta.get("test_excluded") is not True:
                errors.append("test_excluded_flag_missing_or_false")
            fname = str(m_meta.get("file") or "").strip()
            declared_sha = str(m_meta.get("sha256") or "").strip().lower()
            if not SAFE_JOBLIB_FILENAME_RE.fullmatch(fname) or not SHA256_HEX_RE.fullmatch(declared_sha):
                errors.append("manifest_model_entry_invalid")
                continue
            if fname in verified_files:
                errors.append("duplicate_model_filename")
                continue
            fpath = bundle_dir / fname
            if not fpath.is_file():
                errors.append("model_file_missing_on_disk")
                continue
            disk_sha = _sha256_file(fpath)
            if disk_sha != declared_sha:
                errors.append("model_file_sha256_mismatch_before_load")
                continue
            verified_files[fname] = disk_sha
            verified_pairs.add((sid, h))

    disk_joblibs = sorted(p.name for p in bundle_dir.glob("*.joblib"))
    if sorted(verified_files.keys()) != disk_joblibs:
        errors.append("unexpected_extra_or_missing_joblib_files")

    if not allow_synthetic_for_tests and (verified_pairs != EXPECTED_OFFICIAL_PAIRS or len(verified_files) != 18):
        errors.append("incomplete_taichung6_coverage")

    deduped = list(dict.fromkeys(errors))
    summary = {
        "ready_for_joblib_load": len(deduped) == 0,
        "is_synthetic_bundle": is_synth,
        "model_version": actual_mv or None,
        "selected_manifest_sha256": actual_sel_sha,
        "parent_bundle_manifest_sha256": actual_parent or None,
        "split_manifest_sha256": actual_split or None,
        "feature_schema_version": fs_ver,
        "feature_count": len(fs_names) if isinstance(fs_names, list) else 0,
        "verified_model_file_count": len(verified_files),
        "verified_station_ids": sorted({sid for sid, _ in verified_pairs}),
        "nvidia_cuda_mib": cuda_mib,
        "diagnostics": deduped,
    }
    return len(deduped) == 0, deduped, summary


def build_non_production_causal_probe_observations(
    station_ids: Sequence[str],
    *,
    origin_at_utc: datetime = NON_PROD_PROBE_ORIGIN_UTC,
    hours: int = 48,
) -> dict[str, list[dict[str, Any]]]:
    """建構嚴格因果之「非生產合成輸入」觀測（僅用於驗證 Canary 18 模型能否正常推論，絕非即時監測資料）。"""
    out: dict[str, list[dict[str, Any]]] = {}
    for sid in sorted(str(s) for s in station_ids):
        seed_offset = sum(ord(ch) for ch in sid) % 11
        rows: list[dict[str, Any]] = []
        for idx in range(hours):
            ts = origin_at_utc - timedelta(hours=(hours - 1 - idx))
            if idx == hours - 10:
                val: float | None = None
                qflag = "missing"
            else:
                diurnal = 6.5 * math.sin(2.0 * math.pi * (ts.hour + seed_offset) / 24.0)
                val = round(max(4.0, 18.0 + seed_offset * 0.9 + diurnal + 0.15 * idx), 4)
                qflag = "ok"
            rows.append(
                {
                    "source_id": "CANARY_NON_PROD_PROBE_SYNTHETIC_INPUT",
                    "station_id": sid,
                    "pollutant": "PM2.5",
                    "value_ug_m3": val,
                    "unit": "μg/m³",
                    "quality_flag": qflag,
                    "observed_at_utc": ts.isoformat(),
                    "averaging_window": "hourly",
                }
            )
        out[sid] = rows
    return out


class CanaryModelRuntime:
    """隔離 ML Canary 私有模型下載、載入前雜湊守門、`/tmp` 安全快取與非生產 18 模型自檢控制器。"""

    def __init__(
        self,
        *,
        source_type: str | None = None,
        local_bundle_dir: Path | str | None = None,
        cache_root_dir: Path | str | None = None,
        expected_manifest_sha256: str | None = None,
        expected_parent_manifest_sha256: str | None = None,
        expected_split_manifest_sha256: str | None = None,
        expected_model_version: str | None = None,
        github_private_repo: str | None = None,
        github_release_tag: str | None = None,
        github_asset_name: str | None = None,
        github_token_env: str = "AIRGUARD_CANARY_GITHUB_TOKEN",
        private_blob_url: str | None = None,
        private_blob_token_env: str = "AIRGUARD_CANARY_BLOB_READ_TOKEN",
        private_blob_rw_fallback_token_env: str = "BLOB_READ_WRITE_TOKEN",
        allow_blob_rw_token_fallback: bool | None = None,
        allow_synthetic_for_tests: bool = False,
        fetch_fn: Callable[..., tuple[int, bytes]] | None = None,
        nvidia_mib_fn: Callable[[], float] | None = None,
        download_timeout_sec: float = 20.0,
        max_transient_attempts: int = DEFAULT_MAX_TRANSIENT_ATTEMPTS,
        retry_cooldown_sec: float = DEFAULT_RETRY_COOLDOWN_SEC,
        retry_max_cooldown_sec: float = DEFAULT_RETRY_MAX_COOLDOWN_SEC,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        self._source_type = (
            source_type
            if source_type is not None
            else (
                os.environ.get("AIRGUARD_MODEL_DELIVERY_SOURCE")
                or os.environ.get("AIRGUARD_CANARY_MODEL_SOURCE")
                or "disabled"
            )
        ).strip().lower()
        self._local_bundle_dir = (
            Path(local_bundle_dir)
            if local_bundle_dir is not None
            else (
                Path(os.environ["AIRGUARD_MODEL_BUNDLE_DIR"])
                if os.environ.get("AIRGUARD_MODEL_BUNDLE_DIR", "").strip()
                else None
            )
        )
        default_cache = Path(tempfile.gettempdir()) / "airguard_w3_canary"
        env_cache = os.environ.get("AIRGUARD_CANARY_CACHE_DIR", "").strip()
        self._cache_root = Path(cache_root_dir) if cache_root_dir is not None else (Path(env_cache) if env_cache else default_cache)

        self._expected_manifest_sha256 = (
            expected_manifest_sha256
            if expected_manifest_sha256 is not None
            else os.environ.get("AIRGUARD_MODEL_MANIFEST_SHA256", "")
        ).strip().lower()
        self._expected_parent_manifest_sha256 = (
            expected_parent_manifest_sha256
            if expected_parent_manifest_sha256 is not None
            else os.environ.get("AIRGUARD_MODEL_PARENT_MANIFEST_SHA256", "")
        ).strip().lower()
        self._expected_split_manifest_sha256 = (
            expected_split_manifest_sha256
            if expected_split_manifest_sha256 is not None
            else os.environ.get("AIRGUARD_MODEL_SPLIT_MANIFEST_SHA256", "")
        ).strip().lower() or None
        self._expected_model_version = (
            expected_model_version
            if expected_model_version is not None
            else os.environ.get("AIRGUARD_MODEL_VERSION", "")
        ).strip()

        self._github_private_repo = (
            github_private_repo
            if github_private_repo is not None
            else os.environ.get("AIRGUARD_CANARY_GITHUB_PRIVATE_REPO", "")
        ).strip()
        self._github_release_tag = (
            github_release_tag
            if github_release_tag is not None
            else os.environ.get("AIRGUARD_CANARY_GITHUB_RELEASE_TAG", "")
        ).strip()
        self._github_asset_name = (
            github_asset_name
            if github_asset_name is not None
            else os.environ.get("AIRGUARD_CANARY_GITHUB_ASSET_NAME", "w3_taichung6_selected18.tar.gz")
        ).strip()
        self._github_token_env = github_token_env

        self._private_blob_url = (
            private_blob_url
            if private_blob_url is not None
            else (
                os.environ.get("AIRGUARD_MODEL_BLOB_URL")
                or os.environ.get("AIRGUARD_CANARY_BLOB_URL")
                or ""
            )
        ).strip()
        self._private_blob_token_env = private_blob_token_env
        self._private_blob_rw_fallback_token_env = private_blob_rw_fallback_token_env
        if allow_blob_rw_token_fallback is not None:
            self._allow_blob_rw_token_fallback = bool(allow_blob_rw_token_fallback)
        else:
            raw_rw_opt_in = (
                os.environ.get("AIRGUARD_MODEL_ALLOW_BLOB_RW_TOKEN_FALLBACK")
                or os.environ.get("AIRGUARD_CANARY_ALLOW_BLOB_RW_TOKEN_FALLBACK")
                or ""
            ).strip().lower()
            self._allow_blob_rw_token_fallback = raw_rw_opt_in == "true"
        self._blob_token_mode: str = "not_applicable"

        self._allow_synthetic_for_tests = bool(allow_synthetic_for_tests)
        self._fetch_fn = fetch_fn or _default_https_fetch
        self._nvidia_mib_fn = nvidia_mib_fn or measure_runtime_nvidia_cuda_mib
        self._download_timeout_sec = float(download_timeout_sec)
        self._max_transient_attempts = max(1, int(max_transient_attempts))
        self._retry_cooldown_sec = max(0.0, float(retry_cooldown_sec))
        self._retry_max_cooldown_sec = max(self._retry_cooldown_sec, float(retry_max_cooldown_sec))
        self._clock_fn = clock_fn or time.monotonic

        self._lock = threading.Lock()
        self._loaded_ok = False
        self._permanent_failure = False
        self._transient_attempts = 0
        self._next_retry_at: float | None = None
        self._forecast_service: Any | None = None
        self._resolved_bundle_dir: Path | None = None
        self._state: dict[str, Any] = {
            "schema_version": CANARY_RUNTIME_SCHEMA_VERSION,
            "delivery_source": self._source_type,
            "blob_token_mode": self._blob_token_mode,
            "model_bundle_ready": False,
            "verified_18_models_loaded": False,
            "cache_hit": False,
            "cold_download_ms": None,
            "cold_load_ms": None,
            "peak_rss_mib": None,
            "nvidia_cuda_mib": None,
            "model_version": None,
            "selected_manifest_sha256": None,
            "parent_bundle_manifest_sha256": None,
            "split_manifest_sha256": None,
            "feature_schema_version": None,
            "feature_count": 0,
            "verified_station_ids": [],
            "transient_attempts": 0,
            "max_transient_attempts": self._max_transient_attempts,
            "retry_cooldown_active": False,
            "permanent_failure": False,
            "rejection_reason": "not_initialized",
            "diagnostics": [],
        }

    def _safe_fetch(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        max_bytes: int,
        allowed_hosts: frozenset[str] | None = None,
        allowed_redirect_hosts: frozenset[str] = frozenset(),
    ) -> tuple[int, bytes, str | None]:
        """嚴格以完整安全參數契約呼叫 fetch_fn（絕不以 TypeError fallback 偷偷降級略過 max_bytes／allowed_hosts）。"""
        try:
            code, data = self._fetch_fn(
                url,
                headers=headers,
                timeout_sec=self._download_timeout_sec,
                max_bytes=max_bytes,
                allowed_hosts=allowed_hosts,
                allowed_redirect_hosts=allowed_redirect_hosts,
            )
            if len(data) > max_bytes:
                return 0, b"", "private_asset_size_limit_exceeded"
            return int(code), data, None
        except CanaryDownloadLimitError:
            return 0, b"", "private_asset_size_limit_exceeded"
        except TypeError:
            return 0, b"", "private_asset_fetcher_contract_error"
        except TimeoutError:
            return 0, b"", "private_asset_download_timeout"
        except urllib.error.URLError:
            return 0, b"", "private_asset_fetch_failed"
        except ValueError:
            return 0, b"", "untrusted_private_asset_url"
        except OSError:
            return 0, b"", "private_asset_fetch_failed"

    def _download_archive_from_github_private_release(self) -> tuple[bytes | None, str | None]:
        ok_cfg, cfg_err = validate_private_github_release_config(
            private_repo=self._github_private_repo,
            release_tag=self._github_release_tag,
            asset_name=self._github_asset_name,
        )
        if not ok_cfg:
            return None, cfg_err or "invalid_private_github_release_config"

        token = (os.environ.get(self._github_token_env) or "").strip()
        if not token:
            return None, "missing_private_github_token"

        api_headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "AirGuard-AI-Canary-Loader",
        }
        gh_api_host = frozenset({"api.github.com"})

        # 1) 強制核對目標倉庫為 private: true
        c_repo, b_repo, err_repo = self._safe_fetch(
            f"https://api.github.com/repos/{self._github_private_repo}",
            headers=api_headers,
            max_bytes=MAX_API_JSON_BYTES,
            allowed_hosts=gh_api_host,
        )
        if err_repo is not None:
            return None, err_repo
        if c_repo in {401, 403}:
            return None, "private_asset_auth_failed"
        if c_repo != 200:
            return None, "private_repo_lookup_failed"
        try:
            rmeta = json.loads(b_repo.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, "private_repo_metadata_invalid"
        if not isinstance(rmeta, Mapping) or rmeta.get("private") is not True:
            return None, "repository_not_private_rejected"

        # 2) 查詢指定 Release Tag 並檢核 Asset 宣告大小（絕不使用 browser_download_url）
        c_rel, b_rel, err_rel = self._safe_fetch(
            f"https://api.github.com/repos/{self._github_private_repo}/releases/tags/{urllib.parse.quote(self._github_release_tag, safe='')}",
            headers=api_headers,
            max_bytes=MAX_API_JSON_BYTES,
            allowed_hosts=gh_api_host,
        )
        if err_rel is not None:
            return None, err_rel
        if c_rel in {401, 403}:
            return None, "private_asset_auth_failed"
        if c_rel != 200:
            return None, "private_release_not_found"
        try:
            rel_meta = json.loads(b_rel.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, "private_release_metadata_invalid"

        asset_id: int | None = None
        declared_size: int | None = None
        for item in (rel_meta.get("assets") or []) if isinstance(rel_meta, Mapping) else []:
            if isinstance(item, Mapping) and str(item.get("name") or "") == self._github_asset_name:
                if isinstance(item.get("id"), int):
                    asset_id = int(item["id"])
                if isinstance(item.get("size"), int) and not isinstance(item.get("size"), bool):
                    declared_size = int(item["size"])
                break
        if asset_id is None:
            return None, "private_release_asset_missing"
        if declared_size is not None and (declared_size < 0 or declared_size > MAX_CANARY_DOWNLOAD_BYTES):
            return None, "private_asset_size_limit_exceeded"

        # 3) 透過認證 API 下載 tar.gz（跨主機重導至官方 Asset 主機時剝離 Authorization）
        dl_headers = dict(api_headers)
        dl_headers["Accept"] = "application/octet-stream"
        c_dl, b_dl, err_dl = self._safe_fetch(
            f"https://api.github.com/repos/{self._github_private_repo}/releases/assets/{asset_id}",
            headers=dl_headers,
            max_bytes=MAX_CANARY_DOWNLOAD_BYTES,
            allowed_hosts=gh_api_host,
            allowed_redirect_hosts=ALLOWED_GITHUB_ASSET_REDIRECT_HOSTS,
        )
        if err_dl is not None:
            return None, err_dl
        if c_dl in {401, 403}:
            return None, "private_asset_auth_failed"
        if c_dl != 200 or not b_dl:
            return None, "private_asset_download_failed"
        return b_dl, None

    def _resolve_private_blob_token(self) -> tuple[str | None, str, str | None]:
        """解析 Private Blob 認證憑證（優先專用唯讀 Token；Vercel 目前無靜態唯讀 Token 時僅於顯式授權下以 GET-only 回退 `BLOB_READ_WRITE_TOKEN`）。"""
        dedicated_read = (os.environ.get(self._private_blob_token_env) or "").strip()
        if not dedicated_read and self._private_blob_token_env == "AIRGUARD_CANARY_BLOB_READ_TOKEN":
            dedicated_read = (os.environ.get("AIRGUARD_MODEL_BLOB_READ_TOKEN") or "").strip()
        if dedicated_read:
            return dedicated_read, "dedicated_read_token", None
        rw_fallback = (os.environ.get(self._private_blob_rw_fallback_token_env) or "").strip()
        if rw_fallback:
            if self._allow_blob_rw_token_fallback:
                return rw_fallback, "vercel_rw_token_get_only_fallback", None
            return None, "blocked_rw_token_requires_explicit_opt_in", "blob_rw_token_fallback_not_enabled"
        return None, "missing", "missing_private_blob_token"

    def _download_archive_from_vercel_private_blob(self) -> tuple[bytes | None, str | None]:
        ok_u, u_err = validate_private_vercel_blob_url(self._private_blob_url)
        if not ok_u:
            return None, u_err or "invalid_private_blob_url"
        token, tok_mode, tok_err = self._resolve_private_blob_token()
        self._blob_token_mode = tok_mode
        self._state["blob_token_mode"] = tok_mode
        if tok_err is not None or not token:
            return None, tok_err or "missing_private_blob_token"

        host = (urllib.parse.urlparse(self._private_blob_url).hostname or "").lower()
        blob_headers = {
            "Authorization": f"Bearer {token}",
            "User-Agent": "AirGuard-AI-Canary-Loader",
        }
        c_dl, b_dl, err_dl = self._safe_fetch(
            self._private_blob_url,
            headers=blob_headers,
            max_bytes=MAX_CANARY_DOWNLOAD_BYTES,
            allowed_hosts=frozenset({host}),
            allowed_redirect_hosts=frozenset(),
        )
        if err_dl is not None:
            return None, err_dl
        if c_dl in {401, 403}:
            return None, "private_asset_auth_failed"
        if c_dl != 200 or not b_dl:
            return None, "private_asset_download_failed"
        return b_dl, None

    def _materialize_bundle_dir(self) -> tuple[Path | None, bool, float | None, str | None]:
        """取得並安全解壓受控模型目錄，回傳 `(bundle_dir, cache_hit, download_ms, error_code)`。"""
        if self._source_type == "disabled" or not self._source_type:
            return None, False, None, "canary_model_source_not_configured"

        if self._source_type == "local_dir":
            if self._local_bundle_dir is None or not (self._local_bundle_dir / "bundle_manifest.json").is_file():
                return None, False, None, "model_bundle_missing"
            return self._local_bundle_dir, True, 0.0, None

        if self._source_type not in {"github_private_release", "vercel_private_blob"}:
            return None, False, None, "unsupported_canary_model_source"

        if not SHA256_HEX_RE.fullmatch(self._expected_manifest_sha256):
            return None, False, None, "model_manifest_sha256_required_or_invalid"

        # 暖啟動快取目錄（仍會在下游重新檢驗全檔 SHA256）
        target_dir = self._cache_root / f"bundle_{self._expected_manifest_sha256[:12]}"
        if (target_dir / "bundle_manifest.json").is_file():
            return target_dir, True, 0.0, None

        t_dl0 = time.perf_counter()
        if self._source_type == "github_private_release":
            archive_bytes, err = self._download_archive_from_github_private_release()
        else:
            archive_bytes, err = self._download_archive_from_vercel_private_blob()
        dl_ms = round((time.perf_counter() - t_dl0) * 1000.0, 2)
        if err is not None or not archive_bytes:
            return None, False, dl_ms, err or "private_asset_download_failed"

        self._cache_root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self._cache_root, 0o700)
        except OSError:
            pass
        stage_dir = Path(tempfile.mkdtemp(prefix="stage_", dir=str(self._cache_root)))
        try:
            tar_file = stage_dir / "bundle.tar.gz"
            tar_file.write_bytes(archive_bytes)
            extract_dir = stage_dir / "extracted"
            ok_ext, ext_errs, _ = safe_extract_canary_tarball(tar_file, extract_dir)
            if not ok_ext:
                return None, False, dl_ms, ext_errs[0] if ext_errs else "canary_archive_extract_failed"
            if target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            shutil.move(str(extract_dir), str(target_dir))
            return target_dir, False, dl_ms, None
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)

    def ensure_loaded(self) -> tuple[Any | None, dict[str, Any]]:
        """執行受控安全載入（下載／快取驗證 → 載入前全檔 SHA256 守門 → 可信 18 模型載入）。

        失敗語意（Fail-Closed 且防 DoS 濫用）：
        - 永久信任／完整性／組態／SHA／CUDA 錯誤：立即永久快取失敗，絕不重試。
        - 暫時性下載／逾時／上游 5xx／權杖暫時失效：記錄失敗並於退避冷卻期後允許有界重試
          （預設上限 3 次、退避 15s→30s→60s），每次重試均重跑完整 SHA256 與載入前守門，絕不退回 Synthetic。
        """
        if self._loaded_ok and self._forecast_service is not None:
            return self._forecast_service, dict(self._state)
        if self._permanent_failure:
            return None, dict(self._state)

        with self._lock:
            if self._loaded_ok and self._forecast_service is not None:
                return self._forecast_service, dict(self._state)
            if self._permanent_failure:
                return None, dict(self._state)

            now_mono = float(self._clock_fn())
            if self._transient_attempts >= self._max_transient_attempts:
                st = dict(self._state)
                st["retry_cooldown_active"] = False
                if "transient_retry_budget_exhausted" not in st["diagnostics"]:
                    st["diagnostics"] = list(st["diagnostics"]) + ["transient_retry_budget_exhausted"]
                return None, st
            if self._next_retry_at is not None and now_mono < self._next_retry_at:
                st = dict(self._state)
                st["retry_cooldown_active"] = True
                return None, st

            cuda_mib = self._nvidia_mib_fn()
            bdir, cache_hit, dl_ms, mat_err = self._materialize_bundle_dir()
            if mat_err is not None or bdir is None:
                err_code = mat_err or "model_bundle_missing"
                is_transient = err_code in TRANSIENT_CANARY_FETCH_ERRORS
                if is_transient:
                    self._transient_attempts += 1
                    backoff = min(
                        self._retry_max_cooldown_sec,
                        self._retry_cooldown_sec * (2 ** max(0, self._transient_attempts - 1)),
                    )
                    self._next_retry_at = now_mono + backoff
                    diags = [err_code]
                    if self._transient_attempts >= self._max_transient_attempts:
                        diags.append("transient_retry_budget_exhausted")
                else:
                    self._permanent_failure = True
                    diags = [err_code]
                self._state.update(
                    {
                        "model_bundle_ready": False,
                        "verified_18_models_loaded": False,
                        "cache_hit": cache_hit,
                        "cold_download_ms": dl_ms,
                        "nvidia_cuda_mib": cuda_mib,
                        "peak_rss_mib": measure_peak_rss_mib(),
                        "transient_attempts": self._transient_attempts,
                        "retry_cooldown_active": bool(is_transient and self._transient_attempts < self._max_transient_attempts),
                        "permanent_failure": self._permanent_failure,
                        "rejection_reason": err_code,
                        "diagnostics": diags,
                    }
                )
                return None, dict(self._state)

            # 載入任何 joblib 之前強制檢驗全檔 SHA256、雙重 Manifest、18 檔覆蓋、42 維特徵與零 CUDA
            ok_pre, pre_errs, pre_summary = verify_canary_bundle_before_load(
                bundle_dir=bdir,
                expected_manifest_sha256=self._expected_manifest_sha256,
                expected_parent_manifest_sha256=self._expected_parent_manifest_sha256,
                expected_model_version=self._expected_model_version,
                expected_split_manifest_sha256=self._expected_split_manifest_sha256,
                allow_synthetic_for_tests=self._allow_synthetic_for_tests,
                nvidia_mib_fn=lambda: cuda_mib,
            )
            if not ok_pre:
                self._permanent_failure = True
                self._state.update(
                    {
                        "model_bundle_ready": False,
                        "verified_18_models_loaded": False,
                        "cache_hit": cache_hit,
                        "cold_download_ms": dl_ms,
                        "nvidia_cuda_mib": cuda_mib,
                        "peak_rss_mib": measure_peak_rss_mib(),
                        "transient_attempts": self._transient_attempts,
                        "retry_cooldown_active": False,
                        "permanent_failure": True,
                        "rejection_reason": pre_errs[0] if pre_errs else "model_bundle_untrusted",
                        "diagnostics": pre_errs,
                    }
                )
                return None, dict(self._state)

            # 通過全部載入前雜湊檢查後，透過單一信任根載入精選 18 模型
            t_ld0 = time.perf_counter()
            svc, trust_meta = resolve_trusted_forecast_service(
                bdir,
                expected_manifest_sha256=self._expected_manifest_sha256,
                expected_parent_manifest_sha256=self._expected_parent_manifest_sha256,
                expected_model_version=self._expected_model_version,
                allow_synthetic_model_bundle=self._allow_synthetic_for_tests,
                load_mode="selected_only",
                require_taichung6_18=not self._allow_synthetic_for_tests,
            )
            load_ms = round((time.perf_counter() - t_ld0) * 1000.0, 2)
            peak_rss = measure_peak_rss_mib()

            if svc is None:
                reason = str(trust_meta.get("rejection_reason") or "model_bundle_untrusted")
                self._permanent_failure = True
                self._state.update(
                    {
                        "model_bundle_ready": False,
                        "verified_18_models_loaded": False,
                        "cache_hit": cache_hit,
                        "cold_download_ms": dl_ms,
                        "cold_load_ms": load_ms,
                        "peak_rss_mib": peak_rss,
                        "nvidia_cuda_mib": cuda_mib,
                        "transient_attempts": self._transient_attempts,
                        "retry_cooldown_active": False,
                        "permanent_failure": True,
                        "rejection_reason": reason,
                        "diagnostics": [reason],
                    }
                )
                return None, dict(self._state)

            self._forecast_service = svc
            self._resolved_bundle_dir = bdir
            self._loaded_ok = True
            self._next_retry_at = None
            self._state.update(
                {
                    "model_bundle_ready": True,
                    "verified_18_models_loaded": bool(
                        trust_meta.get("verified_taichung6_18")
                        or (self._allow_synthetic_for_tests and pre_summary["verified_model_file_count"] > 0)
                    ),
                    "is_synthetic_model": bool(pre_summary["is_synthetic_bundle"]),
                    "cache_hit": cache_hit,
                    "cold_download_ms": dl_ms,
                    "cold_load_ms": load_ms,
                    "peak_rss_mib": peak_rss,
                    "nvidia_cuda_mib": cuda_mib,
                    "model_version": pre_summary["model_version"],
                    "selected_manifest_sha256": pre_summary["selected_manifest_sha256"],
                    "parent_bundle_manifest_sha256": pre_summary["parent_bundle_manifest_sha256"],
                    "split_manifest_sha256": pre_summary["split_manifest_sha256"],
                    "feature_schema_version": pre_summary["feature_schema_version"],
                    "feature_count": pre_summary["feature_count"],
                    "verified_station_ids": pre_summary["verified_station_ids"],
                    "transient_attempts": self._transient_attempts,
                    "retry_cooldown_active": False,
                    "permanent_failure": False,
                    "rejection_reason": None,
                    "diagnostics": [],
                }
            )
            return self._forecast_service, dict(self._state)

    def get_sanitized_state(self) -> dict[str, Any]:
        self.ensure_loaded()
        return dict(self._state)

    def run_non_production_18_model_probe(self) -> tuple[int, dict[str, Any]]:
        """使用非生產確定性因果輸入實測所有已載入模型推論，僅回傳脫敏效能與契約摘要（絕不回傳原始預測值）。"""
        svc, st = self.ensure_loaded()
        if svc is None:
            return 503, {
                "schema_version": CANARY_RUNTIME_SCHEMA_VERSION,
                "status": "unavailable",
                "canary_isolated": True,
                "uses_non_production_synthetic_input": True,
                "model_bundle_ready": False,
                "verified_18_models_loaded": False,
                "all_18_inferred_ok": False,
                "hourly_history_fresh_verified": False,
                "ml_live_verified": False,
                "w3_test_split": "sealed_not_evaluated",
                "delivery_source": st["delivery_source"],
                "rejection_reason": st["rejection_reason"],
                "diagnostics": list(st["diagnostics"]),
                "cold_download_ms": st["cold_download_ms"],
                "cold_load_ms": st["cold_load_ms"],
                "peak_rss_mib": measure_peak_rss_mib(),
                "nvidia_cuda_mib": st["nvidia_cuda_mib"],
                "raw_predictions_omitted_for_sanitization": True,
                "sanitization_verified": True,
            }

        station_ids = list(st["verified_station_ids"])
        probe_obs = build_non_production_causal_probe_observations(station_ids)
        infer_latencies_ms: list[float] = []
        inferred_pairs: set[tuple[str, int]] = set()
        errors: list[str] = []

        for sid in station_ids:
            t0 = time.perf_counter()
            res = svc.predict(sid, NON_PROD_PROBE_ORIGIN_UTC, probe_obs[sid], horizons=ALLOWED_HORIZONS)
            infer_latencies_ms.append(round((time.perf_counter() - t0) * 1000.0, 3))
            if res.get("status") != "ok":
                errors.append(f"station_infer_failed:{sid}")
                continue
            for fc in res.get("forecasts") or []:
                val = fc.get("pm25_ug_m3")
                if fc.get("status") != "ok" or val is None or not math.isfinite(float(val)) or float(val) < 0.0:
                    errors.append(f"horizon_infer_invalid:{sid}:{fc.get('horizon_h')}")
                    continue
                inferred_pairs.add((str(fc["station_id"]), int(fc["horizon_h"])))

        expected_pairs_ok = (
            inferred_pairs == EXPECTED_OFFICIAL_PAIRS
            if not self._allow_synthetic_for_tests
            else len(inferred_pairs) == len(station_ids) * len(ALLOWED_HORIZONS)
        )
        if not expected_pairs_ok:
            errors.append("incomplete_inferred_pairs")

        all_ok = len(errors) == 0
        payload = {
            "schema_version": CANARY_RUNTIME_SCHEMA_VERSION,
            "status": "ok" if all_ok else "unavailable",
            "canary_isolated": True,
            "uses_non_production_synthetic_input": True,
            "model_bundle_ready": True,
            "is_synthetic_model": bool(st.get("is_synthetic_model", False)),
            "verified_18_models_loaded": bool(st["verified_18_models_loaded"]),
            "all_18_inferred_ok": all_ok,
            "inferred_pairs_count": len(inferred_pairs),
            "verified_station_ids": station_ids,
            "model_version": st["model_version"],
            "selected_manifest_sha256": st["selected_manifest_sha256"],
            "parent_bundle_manifest_sha256": st["parent_bundle_manifest_sha256"],
            "split_manifest_sha256": st["split_manifest_sha256"],
            "feature_schema_version": st["feature_schema_version"],
            "feature_count": st["feature_count"],
            "delivery_source": st["delivery_source"],
            "cache_hit": st["cache_hit"],
            "cold_download_ms": st["cold_download_ms"],
            "cold_load_ms": st["cold_load_ms"],
            "per_station_infer_ms_avg": round(sum(infer_latencies_ms) / len(infer_latencies_ms), 3) if infer_latencies_ms else None,
            "per_station_infer_ms_max": max(infer_latencies_ms) if infer_latencies_ms else None,
            "peak_rss_mib": measure_peak_rss_mib(),
            "nvidia_cuda_mib": st["nvidia_cuda_mib"],
            "hourly_store_configured": False,
            "hourly_history_fresh_verified": False,
            "ml_live_verified": False,
            "w3_test_split": "sealed_not_evaluated",
            "diagnostics": list(dict.fromkeys(errors)),
            "raw_predictions_omitted_for_sanitization": True,
            "sanitization_verified": True,
        }
        return (200 if all_ok else 503), payload
