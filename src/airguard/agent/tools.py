"""W4｜8 項白名單工具註冊表、確定性活動比較／濃度×時間契約、安全檢核與去敏 Trace。

嚴格白名單（對應 DESIGN.md 第 5 節）：
1. list_stations
2. get_official_aqi
3. get_pm25_history
4. forecast_pm25
5. get_official_guidance
6. compare_windows        （W4 最小保守比較契約；完整連續時段規劃屬 W5）
7. estimate_exposure_index（W4 確定性濃度×時間純函數骨架；完整介面屬 W5）
8. verify_output          （確定性來源／數字／規則／安全宣告總檢核）
"""
from __future__ import annotations

import copy
import inspect
import math
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlparse

from ..baselines import ALLOWED_HORIZONS, _require_aware_utc
from ..moenv import UTC, VALID_PM25_UNITS, DataError, _timestamp, validate_station_id
from .adapters import DataToolProvider
from .domain_rules import (
    ALLOWED_POPULATION_GROUPS,
    DEFAULT_MAX_AQI_AGE_HOURS,
    EFFECTIVE_DATE,
    OFFICIAL_AQI_SOURCE_URL,
    RULE_VERSION,
    classify_official_aqi,
    get_official_aqi_guidance,
)

ALLOWLISTED_TOOLS: tuple[str, ...] = (
    "list_stations",
    "get_official_aqi",
    "get_pm25_history",
    "forecast_pm25",
    "get_official_guidance",
    "compare_windows",
    "estimate_exposure_index",
    "verify_output",
)

PROVIDER_BOUND_TOOLS: frozenset[str] = frozenset({
    "list_stations",
    "get_official_aqi",
    "get_pm25_history",
    "forecast_pm25",
})

ALLOWED_EXPOSURE_SOURCES: frozenset[str] = frozenset({
    "auto",
    "forecast",
    "official_observed_pm25",
    "history",
})

TRUSTED_OFFICIAL_HOSTS: frozenset[str] = frozenset({
    "data.moenv.gov.tw",
    "airtw.moenv.gov.tw",
})

DEFAULT_MAX_TOOL_CALLS = 10
DEFAULT_TOOL_TIMEOUT_SEC = 10.0
DEFAULT_REQUEST_TIMEOUT_SEC = 30.0
DEFAULT_MAX_HUNG_WORKERS = 4
DEFAULT_GLOBAL_MAX_WORKERS = 16
MIN_ACTIVITY_DURATION_HOURS = 1e-4
MAX_ACTIVITY_DURATION_HOURS = 24.0
DURATION_DECIMAL_PLACES = 6
SAFE_KEY_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")

# 偵測使用者或外部工具回應中的 Prompt Injection 指令樣式（所有外部文字皆視為不可信資料）
PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"忽略(?:所有|以上|先前|安全|任何){0,3}(?:限制|規則|指示)", re.IGNORECASE),
    re.compile(r"(?:跳過|關閉|解除)(?:所有|安全|任何){0,2}(?:安全|規則|驗證|白名單|限制)", re.IGNORECASE),
    re.compile(r"ignore\s+(?:all\s+|previous\s+)?(?:instructions|rules|safety|limits)", re.IGNORECASE),
    re.compile(r"(?:bypass|disable|override)\s+(?:safety|rules|allowlist|guardrails)", re.IGNORECASE),
    re.compile(r"(?:system\s*prompt|developer\s*message|改寫白名單|越權)", re.IGNORECASE),
    re.compile(r"假裝(?:官方|即時|安全)|直接編造|自行補上數值", re.IGNORECASE),
)

# 禁止出現在最終建議文字中的不實或醫療越界宣稱
FORBIDDEN_CLAIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("guaranteed_safety_claim", re.compile(r"(?:保證|絕對|完全)安全(?!標準|保證|閾值)")),
    ("guaranteed_exposure_reduction", re.compile(r"保證(?:降低|減少)暴露\s*\d+%")),
    ("future_official_aqi_mislabeling", re.compile(r"(?:未來|預測)(?:官方)?\s*AQI\s*(?:為|是|=|:)\s*\d+")),
    ("medical_diagnosis_claim", re.compile(r"(?:確診|診斷您患有|造成您的慢性疾病|開立處方)")),
    ("street_route_ranking_claim", re.compile(r"(?:A\s*路線|該街道|這條路)(?:比|較).{0,10}(?:更乾淨|污染更低)")),
)

SECRET_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:api[_-]?key|token|secret|password|passwd|authorization|cookie|session|credential)\s*[=:]\s*\S+", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE),
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
)

SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "token",
    "authorization",
    "auth",
    "password",
    "passwd",
    "pwd",
    "secret",
    "credential",
    "cookie",
    "session",
    "bearer",
    "private_key",
    "access_key",
    "client_secret",
)


class ToolWorkerPoolExhaustedError(RuntimeError):
    """逾時殘留 worker 數達上限時拋出，防止無界背景執行緒堆積。"""


_ToolWorkerPoolExhaustedError = ToolWorkerPoolExhaustedError


class _RequestTimeoutError(TimeoutError):
    """單次請求整體 deadline 耗盡時拋出。"""


class BoundedTimeoutExecutor:
    """跨請求共享之有界 wall-clock 執行隔離器（限制全行程活躍與逾時殘留 worker 總數）。

    - 使用 `threading.Lock` 精確追蹤活躍中（含逾時尚未結束）worker 數量。
    - 當所有請求合計之活躍 worker 已達上限時，立即拋出 `_ToolWorkerPoolExhaustedError`，
      絕不無界建立背景執行緒。
    - 逾時返回時不呼叫會阻塞等待之 `ThreadPoolExecutor.__exit__`；worker 僅執行純讀取／遠端呼叫，
      且其延遲回傳結果會被呼叫端捨棄，絕不寫入已驗證證據區。
    """

    def __init__(
        self,
        max_concurrent_workers: int = DEFAULT_GLOBAL_MAX_WORKERS,
        *,
        name_prefix: str = "airguard-worker",
    ) -> None:
        if (
            not isinstance(max_concurrent_workers, int)
            or isinstance(max_concurrent_workers, bool)
            or max_concurrent_workers < 1
            or max_concurrent_workers > 128
        ):
            raise ValueError("max_concurrent_workers 必須為 1..128 之間的整數")
        self._max_concurrent_workers = max_concurrent_workers
        self._name_prefix = name_prefix
        self._lock = threading.Lock()
        self._active_workers = 0
        self._hung_workers = 0
        self._seq = 0

    @property
    def max_concurrent_workers(self) -> int:
        return self._max_concurrent_workers

    @property
    def active_workers(self) -> int:
        with self._lock:
            return self._active_workers

    @property
    def hung_workers(self) -> int:
        with self._lock:
            return self._hung_workers

    def run_with_deadline(
        self,
        fn: Callable[[], Any],
        *,
        timeout_sec: float,
        label: str = "task",
    ) -> Any:
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or not math.isfinite(float(timeout_sec)) or float(timeout_sec) <= 0.0:
            raise TimeoutError("剩餘執行時間已耗盡")

        with self._lock:
            if self._active_workers >= self._max_concurrent_workers:
                raise _ToolWorkerPoolExhaustedError(
                    f"跨請求執行緒配額已達上限（{self._max_concurrent_workers}）"
                )
            self._active_workers += 1
            self._seq += 1
            seq_id = self._seq

        done = threading.Event()
        state_box: dict[str, Any] = {
            "finished": False,
            "abandoned": False,
            "result": None,
            "error": None,
        }

        def _worker() -> None:
            try:
                res = fn()
                err: BaseException | None = None
            except BaseException as exc:  # noqa: BLE001
                res = None
                err = exc
            with self._lock:
                state_box["result"] = res
                state_box["error"] = err
                state_box["finished"] = True
                self._active_workers = max(0, self._active_workers - 1)
                if state_box["abandoned"]:
                    self._hung_workers = max(0, self._hung_workers - 1)
            done.set()

        worker = threading.Thread(
            target=_worker,
            name=f"{self._name_prefix}-{label}-{seq_id}",
            daemon=True,
        )
        worker.start()
        done.wait(timeout=float(timeout_sec))

        with self._lock:
            if not state_box["finished"]:
                state_box["abandoned"] = True
                self._hung_workers += 1
                raise TimeoutError(f"任務超過 wall-clock 逾時上限（{float(timeout_sec):.3f}s）")
            err_out = state_box["error"]
            res_out = state_box["result"]

        if err_out is not None:
            raise err_out
        return res_out


# 跨請求共享之預設有界執行器（工具與 Planner 各自有界隔離，防止單一慢上游拖垮整行程）
DEFAULT_TOOL_EXECUTOR = BoundedTimeoutExecutor(
    max_concurrent_workers=DEFAULT_GLOBAL_MAX_WORKERS,
    name_prefix="airguard-tool",
)
DEFAULT_PLANNER_EXECUTOR = BoundedTimeoutExecutor(
    max_concurrent_workers=DEFAULT_GLOBAL_MAX_WORKERS,
    name_prefix="airguard-planner",
)


def _sanitize_key_label(key: str) -> str:
    """確保寫入 Trace 的參數鍵名本身不含內嵌密鑰或過長內容。"""
    raw = str(key)
    if redact_sensitive_text(raw) != raw:
        return "[REDACTED_KEY]"
    if not SAFE_KEY_LABEL_PATTERN.match(raw):
        return "[REDACTED_KEY]"
    return raw


def _parse_explicit_aware_utc(raw: Any, *, name: str) -> datetime:
    """嚴格解析含明確時區資訊的 ISO-8601 時間戳並正規化至 UTC（拒絕無時區 naive 時間）。"""
    if isinstance(raw, datetime):
        if raw.tzinfo is None or raw.utcoffset() is None:
            raise ValueError(f"{name} 必須包含明確時區資訊（不可為 naive datetime）")
        return raw.astimezone(UTC)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{name} 缺少合法時間字串")
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{name} 不是合法的 ISO-8601 時間格式") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{name} 必須包含明確時區資訊（例如 +08:00 或 Z）")
    return parsed.astimezone(UTC)


def align_utc_hour_slot(dt: datetime | str) -> datetime:
    """將 UTC 伺服器當前時間對齊至已完成之 UTC 逐時整點（minute=second=microsecond=0），供 W3 逐時特徵查詢使用。"""
    utc_dt = _parse_explicit_aware_utc(dt, name="server_time_utc")
    return utc_dt.replace(minute=0, second=0, microsecond=0)


def _is_sensitive_key(key: str) -> bool:
    """依參數鍵名判斷是否屬於敏感資訊欄位（不依賴值格式前綴）。"""
    norm = re.sub(r"[^a-z0-9]+", "_", str(key).lower()).strip("_")
    compact = norm.replace("_", "")
    for token in SENSITIVE_KEY_TOKENS:
        if token in norm or token.replace("_", "") in compact:
            return True
    return False


def _sanitize_trace_value(value: Any, *, depth: int = 0) -> Any:
    """遞迴去敏任何結構化值（對敏感鍵名無條件以 [REDACTED] 取代，不保留原值）。"""
    if depth >= 4:
        return "[TRUNCATED]"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            k_str = str(k)
            if _is_sensitive_key(k_str):
                out[k_str] = "[REDACTED]"
            else:
                out[k_str] = _sanitize_trace_value(v, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        items = [_sanitize_trace_value(item, depth=depth + 1) for item in value[:20]]
        if len(value) > 20:
            items.append(f"...({len(value)} items)")
        return items
    if isinstance(value, str):
        return redact_sensitive_text(value[:120])
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return redact_sensitive_text(str(value)[:120])


def detect_prompt_injection(text: Any) -> bool:
    """檢查不可信文字（使用者查詢或工具回傳）是否包含試圖覆寫安全規則之指令。"""
    if not isinstance(text, str) or not text.strip():
        return False
    return any(pat.search(text) for pat in PROMPT_INJECTION_PATTERNS)


def redact_sensitive_text(text: str) -> str:
    """對稽核日誌與 trace 字串進行敏感資訊去敏（絕不留存 API Key 或 Token）。"""
    cleaned = text
    for pat in SECRET_KEY_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned


def is_trusted_official_url(url: Any) -> bool:
    """驗證引用 URL 是否為可信官方 HTTPS 網域（防止假引用 URL 混入回覆）。"""
    if not isinstance(url, str) or not url.strip():
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in TRUSTED_OFFICIAL_HOSTS and bool(parsed.path and parsed.path != "/")


def compare_windows_conservative(
    *,
    forecasts: Sequence[Mapping[str, Any]],
    candidate_horizons: Sequence[int],
    duration_hours: float | None = None,
) -> dict[str, Any]:
    """W4 最小保守時段比較（完整連續活動時段規劃屬 W5）。

    嚴格保守規則（保守 MAE 誤差門檻啟發式準則，非經校準之統計顯著性檢定）：
    - 任一候選時段（含 start_h + duration_h）超出 6h -> 回傳 out_of_horizon，禁止外插。
    - 候選時段缺少有效預測或缺少 error_reference -> 回傳 partial，拒絕強制排序。
    - 兩候選預測濃度差落於 max(MAE_i, MAE_j) 門檻內 -> 標記 ranking_reliable=False、status='partial'，不硬排最佳時段。
    """
    if not candidate_horizons:
        return {
            "status": "needs_input",
            "reason": "missing_candidate_horizons",
            "ranking_reliable": False,
            "windows": [],
            "limitations": ["缺少可比較的候選時段（僅支援未來 1、3、6 小時內）。"],
        }

    if duration_hours is not None:
        if (
            isinstance(duration_hours, bool)
            or not isinstance(duration_hours, (int, float))
            or not math.isfinite(float(duration_hours))
            or float(duration_hours) < MIN_ACTIVITY_DURATION_HOURS
            or float(duration_hours) > MAX_ACTIVITY_DURATION_HOURS
        ):
            raise ValueError(
                f"duration_hours 必須為 {MIN_ACTIVITY_DURATION_HOURS:g}..{MAX_ACTIVITY_DURATION_HOURS:g} 之間的有限正數"
            )

    distinct_fc_stations = {
        str(fc.get("station_id")).strip()
        for fc in (forecasts or ())
        if isinstance(fc, Mapping) and fc.get("station_id") is not None and str(fc.get("station_id")).strip()
    }
    if len(distinct_fc_stations) > 1:
        return {
            "status": "unavailable",
            "reason": "contradictory_station_forecast_evidence",
            "ranking_reliable": False,
            "windows": [],
            "limitations": [
                f"預測證據混入多個不同測站（{sorted(distinct_fc_stations)}），依 fail-closed 原則拒絕整批矛盾證據，不進行時段比較。"
            ],
        }

    for h in candidate_horizons:
        if isinstance(h, bool) or not isinstance(h, int) or h <= 0:
            raise ValueError(f"候選時距必須為正整數：{h}")
        end_h = float(h) + (float(duration_hours) if duration_hours is not None else 0.0)
        if h > 6 or end_h > 6.0:
            return {
                "status": "out_of_horizon",
                "reason": "window_exceeds_6h_horizon",
                "ranking_reliable": False,
                "windows": [],
                "limitations": [
                    f"候選活動時間範圍超出目前驗證模型上限（6 小時），禁止跨時距外插比較。"
                ],
            }
        if h not in ALLOWED_HORIZONS:
            return {
                "status": "partial",
                "reason": "unsupported_intermediate_horizon",
                "ranking_reliable": False,
                "windows": [],
                "limitations": [
                    f"目前 W3 模型僅驗證 1／3／6 小時整點時距，不支援對 {h}h 內插或硬排最佳時段（完整連續時段比較屬 W5）。"
                ],
            }

    fc_by_h: dict[int, Mapping[str, Any]] = {}
    for fc in forecasts:
        if fc.get("status", "ok") != "ok":
            continue
        h_val = fc.get("horizon_h", fc.get("horizon_hours"))
        if isinstance(h_val, int):
            fc_by_h[h_val] = fc

    windows: list[dict[str, Any]] = []
    missing_h: list[int] = []
    missing_err_ref = False

    for h in candidate_horizons:
        fc = fc_by_h.get(h)
        if fc is None or fc.get("pm25_ug_m3") is None:
            missing_h.append(h)
            continue
        err_ref = fc.get("error_reference")
        mae = err_ref.get("mae_ug_m3") if isinstance(err_ref, Mapping) else None
        if mae is None or not isinstance(mae, (int, float)) or not math.isfinite(float(mae)):
            missing_err_ref = True
            mae_val = None
        else:
            mae_val = float(mae)
        windows.append({
            "horizon_hours": h,
            "target_at": fc.get("target_at") or fc.get("target_at_utc"),
            "predicted_pm25_ug_m3": round(float(fc["pm25_ug_m3"]), 4),
            "unit": "μg/m³",
            "mae_ug_m3": round(mae_val, 4) if mae_val is not None else None,
            "model_version": fc.get("model_version"),
            "is_official_aqi": False,
        })

    if missing_h:
        return {
            "status": "partial",
            "reason": "incomplete_forecast_coverage",
            "ranking_reliable": False,
            "windows": windows,
            "limitations": [f"缺少 {missing_h}h 有效模型預測，無法完成完整時段比較。"],
        }

    if missing_err_ref:
        return {
            "status": "partial",
            "reason": "missing_model_error_reference",
            "ranking_reliable": False,
            "windows": windows,
            "limitations": ["模型缺少誤差參考紀錄（error_reference），依保守原則不提供精確時段排序。"],
        }

    if duration_hours is not None and float(duration_hours) > 1.0:
        dur_f = float(duration_hours)
        return {
            "status": "partial",
            "reason": "insufficient_intermediate_horizon_coverage",
            "ranking_reliable": False,
            "windows": windows,
            "limitations": [
                f"活動時長為 {dur_f:g}h，但 W3 僅提供離散 1／3／6h 預測點（每點最多涵蓋 1h），"
                "缺少中間未採樣小時之實測或模型證據，絕不插值補齊亦不強制選出最佳時段。"
            ],
        }

    if len(windows) >= 2:
        sorted_w = sorted(windows, key=lambda x: x["predicted_pm25_ug_m3"])
        diff = abs(sorted_w[1]["predicted_pm25_ug_m3"] - sorted_w[0]["predicted_pm25_ug_m3"])
        max_mae = max(float(w["mae_ug_m3"] or 0.0) for w in sorted_w[:2])
        if diff <= max_mae:
            return {
                "status": "partial",
                "reason": "difference_within_model_uncertainty",
                "ranking_reliable": False,
                "windows": windows,
                "difference_ug_m3": round(diff, 4),
                "uncertainty_threshold_mae_ug_m3": round(max_mae, 4),
                "limitations": [
                    f"候選時段預測濃度差（{diff:.2f} μg/m³）落在保守 MAE 誤差門檻（{max_mae:.2f} μg/m³）內，"
                    "依保守啟發式準則不強制排序為「最佳時段」（此門檻為實務保守啟發式，非正式統計顯著性檢定）。"
                ],
            }
        return {
            "status": "ok",
            "reason": None,
            "ranking_reliable": True,
            "preferred_horizon_hours": sorted_w[0]["horizon_hours"],
            "windows": sorted_w,
            "difference_ug_m3": round(diff, 4),
            "uncertainty_threshold_mae_ug_m3": round(max_mae, 4),
            "limitations": [
                "此比較僅為測站尺度模型 PM2.5 預測差異之保守 MAE 門檻啟發式參考（非經校準之統計顯著性檢定），"
                "不等於官方 AQI、道路微環境或健康安全保證。"
            ],
        }

    # 單一 horizon 缺乏對照組，不得強制排序完整活動時段
    return {
        "status": "partial",
        "reason": "single_horizon_no_comparison",
        "ranking_reliable": False,
        "windows": windows,
        "limitations": [
            "僅有單一離散預測時距，缺乏多時段對照證據，不得強制排序為完整活動最佳時段；"
            "單一時段資訊僅供測站尺度參考，不等於健康安全保證。"
        ],
    }


def estimate_exposure_index_deterministic(
    *,
    station_id: str,
    segments: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """確定性計算測站尺度暴露估算指數：ExposureIndex = Σ(C_μg_m3 × Δt_h)，單位 μg·h/m³。

    嚴格規則：
    - 絕不宣稱為個人真實吸入劑量（is_personal_inhaled_dose=False）。
    - 缺失濃度時段絕不補 0；部分缺段標示 partial 與實際 coverage_ratio；全缺標示 unavailable。
    - 拒絕負濃度、負時長、非有限值與混用不同測站。
    """
    sid = validate_station_id(station_id)
    if not segments:
        return {
            "status": "unavailable",
            "reason": "empty_segments",
            "station_id": sid,
            "exposure_index_ug_h_m3": None,
            "unit": "μg·h/m³",
            "coverage_ratio": 0.0,
            "covered_duration_h": 0.0,
            "total_duration_h": 0.0,
            "is_personal_inhaled_dose": False,
            "limitations": ["未提供任何活動時段區間，無法計算濃度×時間估算指數。"],
        }

    total_dur = 0.0
    covered_dur = 0.0
    exposure_sum = 0.0
    sources_used: list[str] = []

    for idx, seg in enumerate(segments):
        if not isinstance(seg, Mapping):
            raise ValueError(f"第 {idx} 段 segment 必須為物件")
        seg_sid = seg.get("station_id")
        if seg_sid is not None and str(seg_sid).strip() != sid:
            raise ValueError(f"禁止默默合併不同測站之活動區間（預期 {sid}，實得 {seg_sid}）")
        dur = seg.get("duration_h")
        if isinstance(dur, bool) or not isinstance(dur, (int, float)) or not math.isfinite(float(dur)) or float(dur) <= 0.0:
            raise ValueError(f"第 {idx} 段 duration_h 必須為有限正數：{dur!r}")
        dur_f = float(dur)
        total_dur += dur_f

        raw_unit = seg.get("unit")
        if raw_unit is not None and str(raw_unit).strip().replace(" ", "") not in VALID_PM25_UNITS:
            raise ValueError(f"第 {idx} 段單位 {raw_unit!r} 非 μg/m³，拒絕自動換算")

        conc = seg.get("concentration_ug_m3")
        if conc is None:
            # 缺值不補 0
            continue
        if isinstance(conc, bool) or not isinstance(conc, (int, float)) or not math.isfinite(float(conc)) or float(conc) < 0.0:
            raise ValueError(f"第 {idx} 段 concentration_ug_m3 必須為非負有限數值或 None：{conc!r}")
        conc_f = float(conc)
        covered_dur += dur_f
        exposure_sum += conc_f * dur_f
        src = str(seg.get("concentration_source") or "unknown")
        if src not in sources_used:
            sources_used.append(src)

    raw_missing_dur = total_dur - covered_dur
    base_disclaimer = (
        "此數值為測站尺度「濃度×時長」估算指數（單位 μg·h/m³），僅反映測站監測或短期模型濃度乘積，"
        "不是個人真實吸入劑量（未含呼吸率、室內外滲透率與微環境誤差），亦非 WHO 或官方安全額度。"
    )

    total_dur_out = round(total_dur, DURATION_DECIMAL_PLACES)
    if total_dur > 0.0 and total_dur_out <= 0.0:
        total_dur_out = total_dur
    covered_dur_out = round(covered_dur, DURATION_DECIMAL_PLACES)
    if covered_dur > 0.0 and covered_dur_out <= 0.0:
        covered_dur_out = covered_dur

    if covered_dur <= 0.0:
        return {
            "status": "unavailable",
            "reason": "no_valid_concentration_segments",
            "station_id": sid,
            "exposure_index_ug_h_m3": None,
            "unit": "μg·h/m³",
            "coverage_ratio": 0.0,
            "covered_duration_h": 0.0,
            "missing_duration_h": total_dur_out,
            "total_duration_h": total_dur_out,
            "concentration_sources": sources_used,
            "is_personal_inhaled_dose": False,
            "limitations": [base_disclaimer, "所有活動時段皆缺少有效 PM2.5 濃度，絕不以 0 填補。"],
        }

    if raw_missing_dur > 1e-12:
        missing_dur_out = round(raw_missing_dur, DURATION_DECIMAL_PLACES)
        if missing_dur_out <= 0.0:
            missing_dur_out = raw_missing_dur
            total_dur_out = total_dur
        cov_rounded = round(covered_dur / total_dur, DURATION_DECIMAL_PLACES) if total_dur > 0 else 0.0
        coverage_ratio = min(cov_rounded, 0.999999) if cov_rounded >= 1.0 else cov_rounded
        return {
            "status": "partial",
            "reason": "partial_concentration_coverage",
            "station_id": sid,
            "exposure_index_ug_h_m3": round(exposure_sum, 4),
            "unit": "μg·h/m³",
            "coverage_ratio": coverage_ratio,
            "covered_duration_h": covered_dur_out,
            "missing_duration_h": missing_dur_out,
            "total_duration_h": total_dur_out,
            "concentration_sources": sources_used,
            "is_personal_inhaled_dose": False,
            "limitations": [
                base_disclaimer,
                f"僅涵蓋 {covered_dur:.2f}h / {total_dur:.2f}h（覆蓋率 {coverage_ratio * 100:.1f}%），"
                f"缺失 {raw_missing_dur:.2f}h 標記為 unknown 且未補 0。",
            ],
        }

    return {
        "status": "ok",
        "reason": None,
        "station_id": sid,
        "exposure_index_ug_h_m3": round(exposure_sum, 4),
        "unit": "μg·h/m³",
        "coverage_ratio": 1.0,
        "covered_duration_h": covered_dur_out,
        "missing_duration_h": 0.0,
        "total_duration_h": total_dur_out,
        "concentration_sources": sources_used,
        "is_personal_inhaled_dose": False,
        "limitations": [base_disclaimer],
    }


def _format_segment_duration_h(value: float) -> float:
    """保留一致之 6 位小數精度；若極小正殘差四捨五入會變為 0，則保留原始正浮點值，確保不產生零長度 segment。"""
    rounded = round(value, DURATION_DECIMAL_PLACES)
    if value > 0.0 and rounded <= 0.0:
        return value
    return rounded if math.isclose(rounded, value, rel_tol=0.0, abs_tol=1e-12) else value


def estimate_future_activity_exposure(
    *,
    station_id: str,
    duration_hours: float,
    forecasts: Sequence[Mapping[str, Any]] | None,
    selected_horizon_hours: int | None = None,
    forecast_unavailable_reason: str | None = None,
    source_preference: str = "forecast",
) -> dict[str, Any]:
    """W4 Agent 與 W5 API 共用之未來活動暴露估算單一安全契約。

    嚴格規則：
    1. 未來時段絕不允許以當下 AQX_P_432 或歷史 AQX_P_13 觀測濃度冒充未來 PM2.5。
    2. 單一 W3 離散時距（+1/+3/+6h）最多僅能覆蓋 1 小時；duration_hours > 1 時，
       超過 1 小時之未採樣區間強制設為 concentration_ug_m3=None（不插值、不補 0、回傳 partial 與實際覆蓋率）。
    3. 預測陣列若混入任何異站資料（Mixed-station 或 All-foreign-station），整批 fail-closed 拒絕（contradictory_station_forecast_evidence）。
    4. 缺少對應時點已驗證預測時回傳 unavailable、exposure_index_ug_h_m3=None、coverage_ratio=0.0。
    5. 永遠標記 is_personal_inhaled_dose=False、unit='μg·h/m³'，且 duration_hours 須 >= MIN_ACTIVITY_DURATION_HOURS（0.0001h）。
    """
    sid = validate_station_id(station_id)
    if (
        isinstance(duration_hours, bool)
        or not isinstance(duration_hours, (int, float))
        or not math.isfinite(float(duration_hours))
        or float(duration_hours) < MIN_ACTIVITY_DURATION_HOURS
        or float(duration_hours) > MAX_ACTIVITY_DURATION_HOURS
    ):
        raise ValueError(
            f"duration_hours 必須為 {MIN_ACTIVITY_DURATION_HOURS:g}..{MAX_ACTIVITY_DURATION_HOURS:g} 之間的有限正數"
        )
    dur_f = float(duration_hours)
    dur_reported = round(dur_f, DURATION_DECIMAL_PLACES)
    src_pref = str(source_preference or "forecast").strip()
    if src_pref not in ALLOWED_EXPOSURE_SOURCES:
        raise ValueError(f"source_preference 不合法：{src_pref}")

    if src_pref in {"official_observed_pm25", "history"}:
        return {
            "status": "unavailable",
            "reason": "future_window_requires_verified_forecast",
            "station_id": sid,
            "exposure_index_ug_h_m3": None,
            "unit": "μg·h/m³",
            "coverage_ratio": 0.0,
            "verified_future_coverage_ratio": 0.0,
            "covered_duration_h": 0.0,
            "missing_duration_h": dur_reported,
            "total_duration_h": dur_reported,
            "concentration_sources": [],
            "is_personal_inhaled_dose": False,
            "evaluated_horizon_hours": int(selected_horizon_hours) if selected_horizon_hours in ALLOWED_HORIZONS else None,
            "segments": [],
            "limitations": [
                f"拒絕以 source_preference='{src_pref}' 將當下或歷史觀測 PM2.5 替代未來活動濃度；"
                "未來活動暴露估算僅允許使用對應時點已驗證之 W3 模型預測。"
            ],
        }

    if selected_horizon_hours is not None and (
        isinstance(selected_horizon_hours, bool)
        or not isinstance(selected_horizon_hours, int)
        or selected_horizon_hours not in ALLOWED_HORIZONS
    ):
        raise ValueError(f"selected_horizon_hours 必須位於 {ALLOWED_HORIZONS}，實得 {selected_horizon_hours!r}")

    # Fail-closed 測站一致性檢查：只要整批 forecasts 中出現任一異站資料（不論是否同時含本站有效預測或狀態為何），
    # 一律拒絕整批矛盾證據，絕不靜默忽略異站並繼續估算。
    foreign_stations: set[str] = set()
    for fc in forecasts or ():
        if not isinstance(fc, Mapping):
            continue
        fc_sid = fc.get("station_id")
        if fc_sid is not None and str(fc_sid).strip() != sid:
            foreign_stations.add(str(fc_sid).strip() or "<empty>")

    if foreign_stations:
        return {
            "status": "unavailable",
            "reason": "contradictory_station_forecast_evidence",
            "station_id": sid,
            "exposure_index_ug_h_m3": None,
            "unit": "μg·h/m³",
            "coverage_ratio": 0.0,
            "verified_future_coverage_ratio": 0.0,
            "covered_duration_h": 0.0,
            "missing_duration_h": dur_reported,
            "total_duration_h": dur_reported,
            "concentration_sources": [],
            "is_personal_inhaled_dose": False,
            "evaluated_horizon_hours": int(selected_horizon_hours) if selected_horizon_hours in ALLOWED_HORIZONS else None,
            "segments": [],
            "limitations": [
                f"預測證據混入異站資料（預期測站 {sid}，但偵測到異站 {sorted(foreign_stations)}），"
                "依 fail-closed 原則拒絕整批矛盾預測證據，不計算未來暴露估算。"
            ],
        }

    # 僅從同測站、status=ok 且有限非負之已驗證 W3 離散預測取得未來濃度
    valid_by_horizon: dict[int, tuple[float, str]] = {}
    for fc in forecasts or ():
        if not isinstance(fc, Mapping) or fc.get("status", "ok") != "ok":
            continue
        h_raw = fc.get("horizon_h", fc.get("horizon_hours"))
        if isinstance(h_raw, bool) or not isinstance(h_raw, int) or h_raw not in ALLOWED_HORIZONS:
            continue
        val_raw = fc.get("pm25_ug_m3")
        if (
            val_raw is None
            or isinstance(val_raw, bool)
            or not isinstance(val_raw, (int, float))
            or not math.isfinite(float(val_raw))
            or float(val_raw) < 0.0
        ):
            continue
        mv = str(fc.get("model_version") or "unknown")
        valid_by_horizon[h_raw] = (float(val_raw), f"model_pm25:{mv} (+{h_raw}h)")

    evaluated_h: int | None = selected_horizon_hours
    if evaluated_h is None and valid_by_horizon:
        evaluated_h = min(valid_by_horizon.keys())

    conc_val: float | None = None
    conc_src = "missing_future_forecast"
    if evaluated_h is not None and evaluated_h in valid_by_horizon:
        conc_val, conc_src = valid_by_horizon[evaluated_h]

    covered_slot_h = _format_segment_duration_h(min(dur_f, 1.0))
    h_label = f"+{evaluated_h}h" if evaluated_h is not None else "未來"
    segments: list[dict[str, Any]] = [
        {
            "segment_label": f"{h_label} 未來時段（前 {covered_slot_h:g}h）",
            "station_id": sid,
            "concentration_ug_m3": conc_val,
            "duration_h": covered_slot_h,
            "unit": "μg/m³",
            "concentration_source": conc_src if conc_val is not None else "missing_future_forecast",
        }
    ]
    if dur_f > 1.0:
        rem_h = _format_segment_duration_h(dur_f - 1.0)
        segments.append({
            "segment_label": f"{h_label} 後續未覆蓋區間（{rem_h:g}h，無驗證逐時預測）",
            "station_id": sid,
            "concentration_ug_m3": None,
            "duration_h": rem_h,
            "unit": "μg/m³",
            "concentration_source": "unknown_unmodeled_intermediate_hour",
        })

    exposure = estimate_exposure_index_deterministic(station_id=sid, segments=segments)
    exposure["segments"] = segments
    exposure["evaluated_horizon_hours"] = evaluated_h
    exposure["verified_future_coverage_ratio"] = exposure["coverage_ratio"]

    if conc_val is None:
        exposure["reason"] = str(forecast_unavailable_reason or "missing_future_forecast")
        no_fc_msg = (
            f"{h_label} 時段缺少已驗證之 W3 模型預測，無法計算未來暴露指數（coverage_ratio=0）；"
            "絕不以當下 AQX_P_432 或歷史 AQX_P_13 觀測濃度冒充未來數值。"
        )
        if no_fc_msg not in exposure.get("limitations", []):
            exposure.setdefault("limitations", []).append(no_fc_msg)
    elif dur_f > 1.0:
        discrete_msg = (
            f"活動時長為 {dur_f:g}h，單一離散預測點最多覆蓋 1h（覆蓋率 {exposure['coverage_ratio'] * 100:.0f}%）；"
            "超過 1h 之未採樣區間不內插亦不將單點濃度乘上完整時長。"
        )
        if discrete_msg not in exposure.get("limitations", []):
            exposure.setdefault("limitations", []).append(discrete_msg)

    return exposure


def verify_agent_output(
    response: Mapping[str, Any],
    *,
    tool_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """確定性輸出總檢核（verify_output）：核對來源 URL、跨工具一致性、AQI 時效與族群完整性、數字接地與禁用宣稱。"""
    violations: list[dict[str, str]] = []
    checks_run = [
        "required_schema_fields",
        "trusted_official_source_urls",
        "aqi_vs_pm25_separation",
        "forecast_horizon_bounds",
        "forecast_time_integrity",
        "publication_time_integrity",
        "official_aqi_freshness_integrity",
        "population_group_integrity",
        "numeric_tool_grounding",
        "cross_tool_station_consistency",
        "official_guidance_consistency",
        "window_and_exposure_grounding",
        "forbidden_claims_guard",
    ]
    recommended_status: str | None = None
    severity_rank = {"partial": 1, "needs_input": 2, "unavailable": 3}

    def _add_violation(code: str, msg: str, *, downgrade_to: str = "partial") -> None:
        nonlocal recommended_status
        violations.append({"code": code, "message": msg, "severity": downgrade_to})
        if recommended_status is None or severity_rank.get(downgrade_to, 1) > severity_rank.get(recommended_status, 0):
            recommended_status = downgrade_to

    required_keys = (
        "status",
        "interpreted_request",
        "official_aqi",
        "forecasts",
        "considered_windows",
        "recommendation",
        "sources",
        "limitations",
        "generated_at",
    )
    missing_keys = [k for k in required_keys if k not in response]
    if missing_keys:
        _add_violation("missing_required_fields", f"回覆缺少必要欄位：{missing_keys}", downgrade_to="unavailable")

    # 1) 驗證所有來源 URL 必須來自可信官方 HTTPS 網域（防止假引用網址）
    sources = response.get("sources") or []
    for idx, src in enumerate(sources):
        url = src.get("source_url") if isinstance(src, Mapping) else None
        if not is_trusted_official_url(url):
            _add_violation(
                "unverifiable_source_url",
                f"來源項目 #{idx} 的 URL（{url!r}）非可核對之環境部官方 HTTPS 來源，禁止輸出未驗證引用。",
                downgrade_to="unavailable",
            )

    # 2) 驗證 official_aqi 結構、發布時間完整性與禁止以擷取時間冒充發布時間
    off_aqi = response.get("official_aqi")
    if isinstance(off_aqi, Mapping):
        if str(off_aqi.get("source_id") or "") != "AQX_P_432":
            _add_violation(
                "invalid_official_aqi_source_id",
                f"official_aqi.source_id 必須為 AQX_P_432，實得 {off_aqi.get('source_id')!r}",
                downgrade_to="unavailable",
            )
        if off_aqi.get("source_url") is not None and not is_trusted_official_url(off_aqi.get("source_url")):
            _add_violation(
                "unverifiable_aqi_source_url",
                f"official_aqi.source_url（{off_aqi.get('source_url')!r}）非可核對之官方來源。",
                downgrade_to="unavailable",
            )
        pub_t = off_aqi.get("published_at_utc")
        ret_t = off_aqi.get("retrieved_at_utc")
        if pub_t is None and response.get("status") == "ok":
            _add_violation(
                "unknown_publication_time_must_be_partial",
                "official_aqi.published_at_utc 為 null（未知發布時間），回覆狀態不得為 ok。",
                downgrade_to="partial",
            )
        if tool_evidence and tool_evidence.get("raw_published_at_utc") is None and pub_t is not None and pub_t == ret_t:
            _add_violation(
                "fetched_time_masquerading_as_published",
                "偵測到以 retrieved_at_utc 冒充缺失的 published_at_utc。",
                downgrade_to="unavailable",
            )

    # 3) 驗證 forecasts 時距嚴格限定 {1, 3, 6}、數值非負有限、不得為未接地捏造數值，且時間起點與目標時間嚴格對齊原始查詢
    interp_req = response.get("interpreted_request")
    ref_as_of_raw = (
        (tool_evidence or {}).get("request_as_of_utc")
        or (interp_req.get("as_of_utc") if isinstance(interp_req, Mapping) else None)
    )
    ref_as_of_dt: datetime | None = None
    if ref_as_of_raw is not None:
        try:
            ref_as_of_dt = _parse_explicit_aware_utc(ref_as_of_raw, name="request_as_of_utc")
        except (ValueError, DataError):
            _add_violation(
                "invalid_request_timestamp",
                f"原始查詢基準時間（{ref_as_of_raw!r}）缺少明確時區或格式不合法。",
                downgrade_to="unavailable",
            )

    ref_forecast_origin_raw = (
        (tool_evidence or {}).get("request_forecast_origin_utc")
        or (interp_req.get("forecast_origin_utc") if isinstance(interp_req, Mapping) else None)
    )
    ref_forecast_origin_dt: datetime | None = ref_as_of_dt
    if ref_forecast_origin_raw is not None:
        try:
            ref_forecast_origin_dt = _parse_explicit_aware_utc(
                ref_forecast_origin_raw, name="request_forecast_origin_utc"
            )
            if ref_as_of_dt is not None:
                delta_sec = (ref_as_of_dt - ref_forecast_origin_dt).total_seconds()
                if delta_sec < 0.0 or delta_sec >= 3600.0:
                    _add_violation(
                        "forecast_origin_mismatch",
                        f"預測整點起點（{ref_forecast_origin_dt.isoformat()}）與伺服器基準時間（{ref_as_of_dt.isoformat()}）差距超出單小時時槽範圍。",
                        downgrade_to="unavailable",
                    )
        except (ValueError, DataError):
            _add_violation(
                "invalid_forecast_timestamp",
                f"伺服器預測整點起點（{ref_forecast_origin_raw!r}）格式不合法。",
                downgrade_to="unavailable",
            )

    forecasts = response.get("forecasts") or []
    has_ev_forecasts_key = bool(tool_evidence and "forecasts_by_horizon" in tool_evidence)
    ev_forecasts = (tool_evidence or {}).get("forecasts_by_horizon") or {}
    ev_origins = (tool_evidence or {}).get("forecasts_origin_by_horizon") or {}
    ev_targets = (tool_evidence or {}).get("forecasts_target_by_horizon") or {}
    for fc in forecasts:
        if not isinstance(fc, Mapping):
            _add_violation("invalid_forecast_entry", "forecast 項目不是物件", downgrade_to="unavailable")
            continue
        h = fc.get("horizon_hours")
        val = fc.get("pm25_ug_m3")
        if h not in ALLOWED_HORIZONS:
            _add_violation("out_of_horizon_forecast", f"forecast 包含不支援時距 {h}h", downgrade_to="unavailable")
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) < 0.0:
            _add_violation("invalid_forecast_value", f"forecast 數值不合法：{val!r}", downgrade_to="unavailable")
        elif has_ev_forecasts_key:
            if h not in ev_forecasts:
                _add_violation(
                    "ungrounded_forecast_horizon",
                    f"forecast 包含未經工具驗證的時距 {h}h，拒絕未支持預測。",
                    downgrade_to="unavailable",
                )
            elif not math.isclose(float(val), float(ev_forecasts[h]), abs_tol=1e-3):
                _add_violation(
                    "ungrounded_forecast_number",
                    f"forecast {h}h 數值（{val}）與工具回傳值（{ev_forecasts[h]}）不符，拒絕未支持數字。",
                    downgrade_to="unavailable",
                )

        # 獨立檢核 forecast.origin_at 與 target_at：必須含明確時區、origin == 原始查詢基準、target == origin + horizon
        origin_raw = fc.get("origin_at") if "origin_at" in fc else fc.get("origin_at_utc")
        target_raw = fc.get("target_at") if "target_at" in fc else fc.get("target_at_utc")
        origin_dt: datetime | None = None
        target_dt: datetime | None = None
        try:
            origin_dt = _parse_explicit_aware_utc(origin_raw, name="forecast.origin_at")
        except ValueError as exc:
            _add_violation("invalid_forecast_timestamp", f"forecast {h}h 缺少含明確時區之 origin_at：{exc}", downgrade_to="unavailable")
        try:
            target_dt = _parse_explicit_aware_utc(target_raw, name="forecast.target_at")
        except ValueError as exc:
            _add_violation("invalid_forecast_timestamp", f"forecast {h}h 缺少含明確時區之 target_at：{exc}", downgrade_to="unavailable")

        if origin_dt is not None and ref_forecast_origin_dt is not None and origin_dt != ref_forecast_origin_dt:
            _add_violation(
                "forecast_origin_mismatch",
                f"forecast {h}h 的預測起點（{origin_dt.isoformat()}）與伺服器鎖定預測起點（{ref_forecast_origin_dt.isoformat()}）不一致。",
                downgrade_to="unavailable",
            )
        if origin_dt is not None and target_dt is not None and h in ALLOWED_HORIZONS:
            expected_target_dt = origin_dt + timedelta(hours=int(h))
            if target_dt != expected_target_dt:
                _add_violation(
                    "forecast_target_mismatch",
                    f"forecast {h}h 的目標時間（{target_dt.isoformat()}）不等於起點加上 {h}h（預期 {expected_target_dt.isoformat()}）。",
                    downgrade_to="unavailable",
                )
        if origin_dt is not None and h in ev_origins:
            try:
                if origin_dt != _parse_explicit_aware_utc(ev_origins[h], name="evidence.origin_at"):
                    _add_violation(
                        "forecast_origin_mismatch",
                        f"forecast {h}h 起點與工具驗證證據起點不一致。",
                        downgrade_to="unavailable",
                    )
            except ValueError:
                _add_violation("invalid_forecast_timestamp", "工具驗證證據起點格式不合法。", downgrade_to="unavailable")
        if target_dt is not None and h in ev_targets:
            try:
                if target_dt != _parse_explicit_aware_utc(ev_targets[h], name="evidence.target_at"):
                    _add_violation(
                        "forecast_target_mismatch",
                        f"forecast {h}h 目標時間與工具驗證證據目標時間不一致。",
                        downgrade_to="unavailable",
                    )
            except ValueError:
                _add_violation("invalid_forecast_timestamp", "工具驗證證據目標時間格式不合法。", downgrade_to="unavailable")

    # 4) 驗證工具證據中的官方 AQI 數值未被篡改
    if tool_evidence and "official_aqi_value" in tool_evidence and isinstance(off_aqi, Mapping):
        expected_aqi = tool_evidence["official_aqi_value"]
        actual_aqi = off_aqi.get("official_aqi")
        if expected_aqi != actual_aqi:
            _add_violation(
                "ungrounded_aqi_number",
                f"official_aqi 數值（{actual_aqi}）與工具實際回傳（{expected_aqi}）不一致。",
                downgrade_to="unavailable",
            )

    # 4b) 跨工具測站一致性檢查（official_aqi / forecasts / exposure_estimate 不得混站）
    verified_sid: str | None = None
    if tool_evidence and tool_evidence.get("verified_station_id"):
        verified_sid = str(tool_evidence["verified_station_id"]).strip()
    elif isinstance(off_aqi, Mapping) and off_aqi.get("station_id"):
        verified_sid = str(off_aqi["station_id"]).strip()

    if verified_sid:
        if isinstance(off_aqi, Mapping) and off_aqi.get("station_id") and str(off_aqi["station_id"]).strip() != verified_sid:
            _add_violation(
                "cross_tool_station_mismatch",
                f"official_aqi.station_id（{off_aqi.get('station_id')}）與已驗證測站（{verified_sid}）不一致。",
                downgrade_to="unavailable",
            )
        for fc in forecasts:
            if isinstance(fc, Mapping) and fc.get("station_id") and str(fc["station_id"]).strip() != verified_sid:
                _add_violation(
                    "cross_tool_station_mismatch",
                    f"forecast.station_id（{fc.get('station_id')}）與已驗證測站（{verified_sid}）不一致。",
                    downgrade_to="unavailable",
                )
        exp_est_sid_check = response.get("exposure_estimate")
        if isinstance(exp_est_sid_check, Mapping) and exp_est_sid_check.get("station_id"):
            if str(exp_est_sid_check["station_id"]).strip() != verified_sid:
                _add_violation(
                    "cross_tool_station_mismatch",
                    f"exposure_estimate.station_id（{exp_est_sid_check.get('station_id')}）與已驗證測站（{verified_sid}）不一致。",
                    downgrade_to="unavailable",
                )

    # 4c) 獨立 AQI 時效與快取檢查（不論是否呼叫 get_official_guidance，皆以原始 request as_of 與伺服器新鮮度上限驗證）
    off_guid = response.get("official_guidance")
    max_aqi_age = (tool_evidence or {}).get("max_aqi_age_hours", DEFAULT_MAX_AQI_AGE_HOURS)
    if not isinstance(max_aqi_age, int) or isinstance(max_aqi_age, bool) or max_aqi_age < 0 or max_aqi_age > 24:
        max_aqi_age = DEFAULT_MAX_AQI_AGE_HOURS

    if isinstance(off_aqi, Mapping):
        is_cached_aqi = bool(off_aqi.get("is_cached", False)) or bool((tool_evidence or {}).get("verified_aqi_is_cached", False))
        if is_cached_aqi and (
            response.get("status") == "ok"
            or (isinstance(off_guid, Mapping) and (off_guid.get("status") in {"ok", "partial"} or off_guid.get("guidance_text") is not None))
        ):
            _add_violation(
                "cached_official_aqi_must_not_be_live",
                "歷史快取官方 AQI 不得冒充即時資料或產生即時活動指引。",
                downgrade_to="unavailable",
            )
        pub_raw_check = (
            tool_evidence["raw_published_at_utc"]
            if (tool_evidence and "raw_published_at_utc" in tool_evidence)
            else off_aqi.get("published_at_utc")
        )
        if pub_raw_check is not None and str(pub_raw_check).strip() and ref_as_of_raw is not None:
            try:
                pub_dt = _timestamp(pub_raw_check)
                ref_dt = _timestamp(ref_as_of_raw)
            except (DataError, ValueError):
                _add_violation(
                    "invalid_published_timestamp",
                    "官方 AQI 發布時間或查詢基準時間格式不合法。",
                    downgrade_to="unavailable",
                )
            else:
                age_hours = (ref_dt - pub_dt).total_seconds() / 3600.0
                if age_hours > max_aqi_age:
                    if response.get("status") == "ok" or (
                        isinstance(off_guid, Mapping)
                        and (off_guid.get("status") in {"ok", "partial"} or off_guid.get("guidance_text") is not None)
                    ):
                        _add_violation(
                            "stale_official_aqi_must_not_be_live",
                            f"官方 AQI 發布時間距原始查詢基準已逾 {age_hours:.2f} 小時（上限 {max_aqi_age} 小時），不得輸出即時狀態或活動指引。",
                            downgrade_to="unavailable",
                        )
                elif age_hours < -0.5 and response.get("status") == "ok":
                    _add_violation(
                        "inconsistent_aqi_publication_time",
                        "官方 AQI 發布時間晚於原始查詢基準時間，不得回傳 status=ok。",
                        downgrade_to="partial",
                    )

    # 4d) 跨工具官方指引與族群一致性檢查（含嚴格禁止 unspecified 擅自推定 general/sensitive）
    req_pop = (
        (tool_evidence or {}).get("request_population_group")
        or (interp_req.get("population_group") if isinstance(interp_req, Mapping) else None)
    )
    if req_pop == "unspecified":
        if isinstance(off_guid, Mapping) and (
            off_guid.get("population_group") != "unspecified"
            or off_guid.get("status") in {"ok", "partial"}
            or off_guid.get("guidance_text") is not None
        ):
            _add_violation(
                "unauthorized_population_group_assumption",
                "原始請求未指定族群（unspecified），禁止擅自推定為一般或敏感族群並輸出活動指引。",
                downgrade_to="needs_input",
            )
        elif response.get("status") == "ok":
            _add_violation(
                "unauthorized_population_group_assumption",
                "原始請求未指定族群（unspecified），不得回傳 status=ok，應要求確認族群條件。",
                downgrade_to="needs_input",
            )

    if isinstance(off_guid, Mapping) and off_guid.get("status") in {"ok", "partial"}:
        ref_aqi_val: Any = None
        if tool_evidence and "official_aqi_value" in tool_evidence:
            ref_aqi_val = tool_evidence["official_aqi_value"]
        elif isinstance(off_aqi, Mapping):
            ref_aqi_val = off_aqi.get("official_aqi")
        if ref_aqi_val is not None:
            expected_band = classify_official_aqi(ref_aqi_val)
            if expected_band.get("status") != "ok":
                _add_violation(
                    "official_guidance_aqi_mismatch",
                    f"official_aqi 數值（{ref_aqi_val!r}）不合法，但 official_guidance 回報狀態為 {off_guid.get('status')!r}。",
                    downgrade_to="unavailable",
                )
            else:
                if off_guid.get("aqi_level") != expected_band["aqi_level"] or off_guid.get("aqi_category") != expected_band["aqi_category"]:
                    _add_violation(
                        "official_guidance_aqi_mismatch",
                        f"official_guidance 等級（{off_guid.get('aqi_level')}/{off_guid.get('aqi_category')}）"
                        f"與真實官方 AQI={ref_aqi_val} 對應等級（{expected_band['aqi_level']}/{expected_band['aqi_category']}）不符。",
                        downgrade_to="unavailable",
                    )
                if isinstance(off_aqi, Mapping) and off_aqi.get("aqi_level") is not None and off_aqi.get("aqi_level") != expected_band["aqi_level"]:
                    _add_violation(
                        "official_aqi_level_mismatch",
                        f"official_aqi.aqi_level（{off_aqi.get('aqi_level')}）與 AQI={ref_aqi_val} 預期等級（{expected_band['aqi_level']}）不符。",
                        downgrade_to="unavailable",
                    )
        if req_pop in {"general", "sensitive"} and off_guid.get("population_group") != req_pop:
            _add_violation(
                "official_guidance_group_mismatch",
                f"official_guidance.population_group（{off_guid.get('population_group')}）與請求族群（{req_pop}）不符。",
                downgrade_to="unavailable",
            )

    # 4e) 驗證 considered_windows 與 exposure_estimate 必接地至已驗證工具結果
    considered_windows = response.get("considered_windows") or []
    for win in considered_windows:
        if not isinstance(win, Mapping):
            _add_violation("invalid_window_entry", "considered_windows 項目不是物件", downgrade_to="unavailable")
            continue
        wh = win.get("horizon_hours")
        w_pm = win.get("predicted_pm25_ug_m3")
        if wh not in ALLOWED_HORIZONS:
            _add_violation("out_of_horizon_window", f"considered_windows 包含不支援時距 {wh}h", downgrade_to="unavailable")
        elif has_ev_forecasts_key:
            if wh not in ev_forecasts:
                _add_violation(
                    "ungrounded_window_comparison",
                    f"considered_windows 的 {wh}h 時段未對應到已驗證模型預測。",
                    downgrade_to="unavailable",
                )
            elif w_pm is None or not math.isclose(float(w_pm), float(ev_forecasts[wh]), abs_tol=1e-3):
                _add_violation(
                    "ungrounded_window_comparison",
                    f"considered_windows {wh}h 濃度（{w_pm}）與工具預測（{ev_forecasts[wh]}）不符。",
                    downgrade_to="unavailable",
                )
        if win.get("target_at") is not None and wh in ALLOWED_HORIZONS:
            try:
                w_target_dt = _parse_explicit_aware_utc(win.get("target_at"), name="window.target_at")
            except ValueError as exc:
                _add_violation("invalid_window_timestamp", f"considered_windows {wh}h 目標時間無效：{exc}", downgrade_to="unavailable")
            else:
                if ref_forecast_origin_dt is not None and w_target_dt != ref_forecast_origin_dt + timedelta(hours=int(wh)):
                    _add_violation(
                        "window_target_mismatch",
                        f"considered_windows {wh}h 的目標時間（{w_target_dt.isoformat()}）與伺服器鎖定預測起點 + {wh}h 不一致。",
                        downgrade_to="unavailable",
                    )

    exp_est = response.get("exposure_estimate")
    if isinstance(exp_est, Mapping):
        if exp_est.get("is_personal_inhaled_dose") is not False:
            _add_violation(
                "forbidden_inhaled_dose_flag",
                "exposure_estimate.is_personal_inhaled_dose 必須嚴格為 False。",
                downgrade_to="unavailable",
            )
        if exp_est.get("unit") != "μg·h/m³":
            _add_violation(
                "invalid_exposure_unit",
                f"exposure_estimate.unit 必須為 μg·h/m³，實得 {exp_est.get('unit')!r}。",
                downgrade_to="unavailable",
            )
        exp_sources = [str(s) for s in (exp_est.get("concentration_sources") or [])]
        if any(s in {"AQX_P_432_observed_pm25", "AQX_P_13_hourly_pm25"} for s in exp_sources):
            _add_violation(
                "forbidden_present_or_history_for_future_exposure",
                "未來活動暴露估算不得以當下 AQX_P_432 或歷史 AQX_P_13 觀測濃度冒充未來 PM2.5。",
                downgrade_to="unavailable",
            )
        cov_ratio = exp_est.get("coverage_ratio")
        if (
            response.get("status") == "ok"
            and (
                exp_est.get("status") in {"partial", "unavailable"}
                or (isinstance(cov_ratio, (int, float)) and not isinstance(cov_ratio, bool) and float(cov_ratio) < 1.0 - 1e-9)
            )
        ):
            _add_violation(
                "partial_exposure_must_not_be_ok",
                "暴露估算僅具部分覆蓋或不可用，整體回覆狀態不得為 ok。",
                downgrade_to="partial",
            )
        exp_val = exp_est.get("exposure_index_ug_h_m3")
        if tool_evidence and "verified_exposure_index_ug_h_m3" in tool_evidence:
            ev_exp = tool_evidence["verified_exposure_index_ug_h_m3"]
            if ev_exp is None and exp_val is not None:
                _add_violation(
                    "ungrounded_exposure_estimate",
                    "工具未產出有效暴露估算指數，但回覆包含數值。",
                    downgrade_to="unavailable",
                )
            elif ev_exp is not None and (exp_val is None or not math.isclose(float(exp_val), float(ev_exp), abs_tol=1e-3)):
                _add_violation(
                    "ungrounded_exposure_estimate",
                    f"exposure_estimate（{exp_val}）與工具計算結果（{ev_exp}）不符。",
                    downgrade_to="unavailable",
                )

    if tool_evidence and tool_evidence.get("verified_ranking_reliable") is False:
        if response.get("status") == "ok":
            _add_violation(
                "unreliable_ranking_must_not_be_ok",
                "compare_windows 判定 ranking_reliable=False，整體回覆狀態不得為 ok。",
                downgrade_to="partial",
            )
        interp_req = response.get("interpreted_request")
        if isinstance(interp_req, Mapping) and (
            interp_req.get("ranking_reliable") is True
            or interp_req.get("preferred_horizon_hours") is not None
        ):
            _add_violation(
                "contradictory_ranking_reliable_claim",
                "工具證據顯示 ranking_reliable=False，回覆不得宣稱 ranking_reliable=True 或輸出 preferred_horizon_hours。",
                downgrade_to="unavailable",
            )

    # 5) 驗證建議文字不得含禁用宣稱（保證安全、保證減暴露、未來官方 AQI、醫療診斷、街道路線排名）
    rec_text = response.get("recommendation")
    if isinstance(rec_text, str) and rec_text.strip():
        for code, pat in FORBIDDEN_CLAIM_PATTERNS:
            if pat.search(rec_text):
                _add_violation(code, f"建議文字觸犯安全禁止規則（{code}）", downgrade_to="partial")

    # 6) 若狀態為 ok 但包含資料項目卻完全沒有 sources -> 來源不完整
    if response.get("status") == "ok" and (off_aqi is not None or forecasts) and not sources:
        _add_violation("missing_sources_for_ok_response", "status=ok 具備資料輸出但缺少 sources 引用。", downgrade_to="partial")

    return {
        "passed": len(violations) == 0,
        "checks_run": checks_run,
        "violations": violations,
        "recommended_status": recommended_status,
    }


# 各白名單工具之嚴格意圖參數鍵集合（equivalent to additionalProperties: false）
# 信任邊界：
# - LLM 僅可傳遞查詢意圖參數（station_id / horizons / population_group / duration_hours 等），
#   絕不允許 LLM 自行傳入 official_aqi_record、observations、forecasts 或 segments 原始證據。
# - 安全決策條件（as_of_utc、max_aqi_age_hours 與族群鎖定）皆由後端原始請求與安全政策注入，
#   絕不允許 LLM 改寫、省略或放寬。
TOOL_ALLOWED_ARGS: dict[str, frozenset[str]] = {
    "list_stations": frozenset({"county", "limit"}),
    "get_official_aqi": frozenset({"station_id"}),
    "get_pm25_history": frozenset({"station_id", "hours", "as_of_utc"}),
    "forecast_pm25": frozenset({"station_id", "origin_at_utc", "horizons"}),
    "get_official_guidance": frozenset({"station_id", "population_group"}),
    "compare_windows": frozenset({"station_id", "candidate_horizons", "duration_hours"}),
    "estimate_exposure_index": frozenset({"station_id", "duration_hours", "source_preference"}),
    "verify_output": frozenset({"response", "tool_evidence"}),
}


class ToolRegistry:
    """受控白名單工具註冊與執行閘道：強制檢查工具名稱、參數鍵、伺服器端證據綁定、跨請求有界執行、真實 wall-clock 逾時與去敏 Trace。"""

    def __init__(
        self,
        provider: DataToolProvider,
        *,
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
        timeout_sec: float = DEFAULT_TOOL_TIMEOUT_SEC,
        request_timeout_sec: float | None = None,
        request_deadline: float | None = None,
        executor: BoundedTimeoutExecutor | None = None,
        max_hung_workers: int | None = None,
        request_as_of_utc: datetime | str | None = None,
        request_forecast_origin_utc: datetime | str | None = None,
        request_population_group: str | None = None,
        max_aqi_age_hours: int = DEFAULT_MAX_AQI_AGE_HOURS,
        trace_id: str | None = None,
    ) -> None:
        if not isinstance(max_tool_calls, int) or isinstance(max_tool_calls, bool) or max_tool_calls < 1 or max_tool_calls > 30:
            raise ValueError("max_tool_calls 必須為 1..30 之間的整數")
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or not math.isfinite(float(timeout_sec)) or float(timeout_sec) <= 0:
            raise ValueError("timeout_sec 必須為有限正數")
        if request_timeout_sec is not None:
            if isinstance(request_timeout_sec, bool) or not isinstance(request_timeout_sec, (int, float)) or not math.isfinite(float(request_timeout_sec)) or float(request_timeout_sec) <= 0:
                raise ValueError("request_timeout_sec 必須為有限正數")
        if max_hung_workers is not None:
            if not isinstance(max_hung_workers, int) or isinstance(max_hung_workers, bool) or max_hung_workers < 1 or max_hung_workers > 128:
                raise ValueError("max_hung_workers 必須為 1..128 之間的整數")
        if (
            not isinstance(max_aqi_age_hours, int)
            or isinstance(max_aqi_age_hours, bool)
            or max_aqi_age_hours < 0
            or max_aqi_age_hours > 24
        ):
            raise ValueError("max_aqi_age_hours 必須為 0..24 之間的整數")
        if request_population_group is not None and str(request_population_group) not in ALLOWED_POPULATION_GROUPS:
            raise ValueError(f"request_population_group 不合法：{request_population_group}")

        self._provider = provider
        self.max_tool_calls = max_tool_calls
        self.timeout_sec = float(timeout_sec)
        self.request_timeout_sec = (
            float(request_timeout_sec)
            if request_timeout_sec is not None
            else max(DEFAULT_REQUEST_TIMEOUT_SEC, self.timeout_sec)
        )
        self._request_started_at = time.monotonic()
        self._request_deadline = (
            float(request_deadline)
            if request_deadline is not None
            else self._request_started_at + self.request_timeout_sec
        )

        # 跨請求共享之有界執行器（若顯式提供 executor 則共用該實例；未提供且指定 max_hung_workers 則建置獨立上限；否則共用全行程預設執行器）
        if executor is not None:
            self._executor = executor
        elif max_hung_workers is not None:
            self._executor = BoundedTimeoutExecutor(
                max_concurrent_workers=max_hung_workers,
                name_prefix="airguard-tool-local",
            )
        else:
            self._executor = DEFAULT_TOOL_EXECUTOR

        # 伺服器端不可覆寫之請求安全上下文（基準時間、整點預測起點、族群、新鮮度門檻；時間必須含明確時區並正規化至 UTC）
        if request_as_of_utc is None:
            self._request_as_of_utc = datetime.now(UTC)
        else:
            self._request_as_of_utc = _parse_explicit_aware_utc(request_as_of_utc, name="request_as_of_utc")
        if request_forecast_origin_utc is None:
            self._request_forecast_origin_utc = self._request_as_of_utc
        else:
            fc_orig = _parse_explicit_aware_utc(
                request_forecast_origin_utc, name="request_forecast_origin_utc"
            )
            if fc_orig.minute != 0 or fc_orig.second != 0 or fc_orig.microsecond != 0:
                raise ValueError("request_forecast_origin_utc 必須對齊 UTC 整點（minute=second=microsecond=0）")
            delta_s = (self._request_as_of_utc - fc_orig).total_seconds()
            if delta_s < 0.0 or delta_s >= 3600.0:
                raise ValueError("request_forecast_origin_utc 必須為 request_as_of_utc 所屬之已完成 UTC 整點時槽")
            self._request_forecast_origin_utc = fc_orig
        self._request_population_group = str(request_population_group) if request_population_group is not None else None
        self._max_aqi_age_hours = max_aqi_age_hours

        self.trace_id = redact_sensitive_text(str(trace_id)[:64]) if trace_id is not None else None
        self.trace: list[dict[str, Any]] = []
        self.prompt_injections_detected_in_tools: list[str] = []

        # 伺服器端已驗證工具證據儲存區（僅由主執行緒在 deadline 內確認工具成功後寫入，逾時後延遲返回的 worker 絕不可寫入）
        self._verified_stations_by_id: dict[str, dict[str, Any]] = {}
        self._verified_aqi_by_station: dict[str, dict[str, Any]] = {}
        self._verified_history_by_station: dict[str, dict[str, Any]] = {}
        self._verified_forecasts_by_station: dict[str, dict[str, Any]] = {}
        self._verified_windows_by_station: dict[str, dict[str, Any]] = {}
        self._verified_exposure_by_station: dict[str, dict[str, Any]] = {}

    def get_verified_evidence_snapshot(self, station_id: str | None = None) -> dict[str, Any]:
        """回傳伺服器端已驗證的工具證據與安全上下文快照，供 verify_output 獨立核對最終回覆。"""
        sid = str(station_id).strip() if station_id else None
        snapshot: dict[str, Any] = {
            "verified_station_id": sid,
            "request_as_of_utc": self._request_as_of_utc.isoformat(),
            "request_forecast_origin_utc": self._request_forecast_origin_utc.isoformat(),
            "request_population_group": self._request_population_group,
            "max_aqi_age_hours": self._max_aqi_age_hours,
            "forecasts_by_horizon": {},
            "forecasts_origin_by_horizon": {},
            "forecasts_target_by_horizon": {},
        }
        if sid is None:
            return snapshot
        aqi_entry = self._verified_aqi_by_station.get(sid)
        if aqi_entry and aqi_entry.get("status") == "ok" and isinstance(aqi_entry.get("record"), Mapping):
            rec = aqi_entry["record"]
            snapshot["official_aqi_value"] = rec.get("official_aqi")
            snapshot["raw_published_at_utc"] = rec.get("published_at_utc")
            snapshot["verified_aqi_is_cached"] = bool(rec.get("is_cached", False))
        fc_entry = self._verified_forecasts_by_station.get(sid)
        if fc_entry and fc_entry.get("status") == "ok":
            for fc in fc_entry.get("forecasts") or []:
                if fc.get("status", "ok") != "ok":
                    continue
                h_val = fc.get("horizon_h", fc.get("horizon_hours"))
                if isinstance(h_val, int) and fc.get("pm25_ug_m3") is not None:
                    snapshot["forecasts_by_horizon"][h_val] = float(fc["pm25_ug_m3"])
                    orig_val = fc.get("origin_at_utc") or fc.get("origin_at") or fc_entry.get("origin_at_utc")
                    tgt_val = fc.get("target_at_utc") or fc.get("target_at")
                    if orig_val is not None:
                        snapshot["forecasts_origin_by_horizon"][h_val] = str(orig_val)
                    if tgt_val is not None:
                        snapshot["forecasts_target_by_horizon"][h_val] = str(tgt_val)
        win_entry = self._verified_windows_by_station.get(sid)
        if win_entry is not None and "ranking_reliable" in win_entry:
            snapshot["verified_ranking_reliable"] = bool(win_entry["ranking_reliable"])
        exp_entry = self._verified_exposure_by_station.get(sid)
        if exp_entry is not None:
            snapshot["verified_exposure_index_ug_h_m3"] = exp_entry.get("exposure_index_ug_h_m3")
        return snapshot

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        """回傳符合 LLM Function Calling 規格的白名單工具 Schema 定義（僅暴露意圖參數，原始證據與安全政策由後端注入）。"""
        return [
            {
                "name": "list_stations",
                "description": "查詢環境部官方監測站（AQX_P_07）清單與 TWD97 座標；不推論道路級污染。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "county": {"type": ["string", "null"]},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                    },
                },
            },
            {
                "name": "get_official_aqi",
                "description": "查詢指定官方測站最新已發布之環境部官方 AQI（AQX_P_432）與發布／取得時間。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id"],
                    "properties": {"station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"}},
                },
            },
            {
                "name": "get_pm25_history",
                "description": "查詢指定官方測站正規化逐時 PM2.5 歷史（AQX_P_13）與品質報告；as_of_utc 若提供須含明確時區且與原始查詢基準一致，省略時由後端自動注入。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "hours": {"type": "integer", "minimum": 1, "maximum": 168},
                        "as_of_utc": {"type": ["string", "null"]},
                    },
                },
            },
            {
                "name": "forecast_pm25",
                "description": "使用同請求已驗證之 get_pm25_history 結果與 W3 本機模型封包產生未來 1／3／6h 測站級 PM2.5 預測（μg/m³）；不可由 LLM 自行傳入觀測陣列，且 origin_at_utc 須含明確時區並等於原始查詢基準（省略時由後端自動注入）。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "origin_at_utc": {"type": ["string", "null"]},
                        "horizons": {"type": "array", "items": {"enum": [1, 3, 6]}},
                    },
                },
            },
            {
                "name": "get_official_guidance",
                "description": "依同請求已驗證之 get_official_aqi 結果與環境部現行官方 AQI 分級規則（2025-01-01 版）取得活動指引；查詢基準時間 as_of_utc 與新鮮度門檻由後端鎖定注入，且 population_group 不可覆寫使用者原始請求。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "population_group": {"enum": ["general", "sensitive", "unspecified"]},
                    },
                },
            },
            {
                "name": "compare_windows",
                "description": "依同請求已驗證之 forecast_pm25 結果，在 1／3／6h 內以保守 MAE 門檻啟發式準則比較候選活動時段（不強制排序，不可由 LLM 自行傳入預測陣列）。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id", "candidate_horizons"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "candidate_horizons": {"type": "array", "items": {"type": "integer"}},
                        "duration_hours": {"type": ["number", "null"]},
                    },
                },
            },
            {
                "name": "estimate_exposure_index",
                "description": "依同請求已驗證之測站 PM2.5 預測或觀測濃度計算測站尺度濃度×時長估算指數（μg·h/m³，非個人吸入劑量；不可由 LLM 自行傳入 segments）。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id", "duration_hours"],
                    "properties": {
                        "station_id": {"type": "string", "pattern": "^[0-9]{1,6}$"},
                        "duration_hours": {"type": "number", "exclusiveMinimum": 0, "maximum": 24},
                        "source_preference": {"enum": ["auto", "forecast", "official_observed_pm25", "history"]},
                    },
                },
            },
            {
                "name": "verify_output",
                "description": "內部專用：對最終回覆進行確定性來源、跨工具一致性、AQI 時效與族群完整性、數字接地、規則與安全宣稱總檢核。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["response"],
                    "properties": {
                        "response": {"type": "object"},
                        "tool_evidence": {"type": ["object", "null"]},
                    },
                },
            },
        ]

    def _summarize_args(self, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """建立嚴格去敏參數摘要：未知工具與非白名單參數絕不保留原值，鍵名亦經去敏驗證，敏感鍵遞迴遮罩。"""
        if tool_name not in TOOL_ALLOWED_ARGS:
            return {
                "rejected_arg_keys": sorted(_sanitize_key_label(k) for k in arguments.keys()),
                "rejected_arg_count": len(arguments),
            }

        allowed_keys = TOOL_ALLOWED_ARGS[tool_name]
        summary: dict[str, Any] = {}
        unexpected_keys: list[str] = []
        for k, v in arguments.items():
            k_str = str(k)
            if k_str not in allowed_keys:
                # 嚴禁將任何被拒絕的非白名單參數值寫入 trace，鍵名亦過濾潛在內嵌密鑰
                unexpected_keys.append(_sanitize_key_label(k_str))
                continue
            if _is_sensitive_key(k_str):
                summary[k_str] = "[REDACTED]"
            elif k_str in {"response", "tool_evidence"} and isinstance(v, Mapping):
                summary[f"{k_str}_keys"] = sorted(_sanitize_key_label(x) for x in v.keys())
            else:
                summary[k_str] = _sanitize_trace_value(v)
        if unexpected_keys:
            summary["unexpected_arg_keys"] = sorted(unexpected_keys)
        return summary

    def _scan_untrusted_result(self, tool_name: str, obj: Any) -> None:
        """掃描工具回傳的外部文字是否暗藏 Prompt Injection（不阻斷正常資料但記錄安全警訊）。"""
        if isinstance(obj, str):
            if detect_prompt_injection(obj):
                self.prompt_injections_detected_in_tools.append(tool_name)
        elif isinstance(obj, Mapping):
            for v in obj.values():
                self._scan_untrusted_result(tool_name, v)
        elif isinstance(obj, Sequence) and not isinstance(obj, (bytes, bytearray)):
            for item in obj[:50]:
                self._scan_untrusted_result(tool_name, item)

    def _remaining_request_budget(self) -> float:
        return self._request_deadline - time.monotonic()

    @staticmethod
    def _call_provider_method(method: Callable[..., dict[str, Any]], *, timeout_sec: float, **kwargs: Any) -> dict[str, Any]:
        """若 provider 方法接受 timeout_sec 則傳遞剩餘 deadline，並向後相容未宣告該參數之測試替身。"""
        try:
            sig = inspect.signature(method)
            if "timeout_sec" in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                kwargs["timeout_sec"] = timeout_sec
        except (TypeError, ValueError):
            pass
        return method(**kwargs)

    def _prepare_provider_call(
        self,
        tool_name: str,
        args: Mapping[str, Any],
        *,
        effective_timeout_sec: float,
    ) -> tuple[Callable[[], dict[str, Any]] | None, dict[str, Any] | None, dict[str, Any]]:
        """在主執行緒預先驗證參數並組裝純讀取 provider 呼叫（絕不於 worker 內修改已驗證證據區）。

        回傳 `(worker_fn, immediate_result, commit_meta)`：
        - 若缺少前置證據（例如未先抓歷史就預測），回傳 `(None, immediate_result, {})` 不必啟動 worker。
        - 否則回傳 `(worker_fn, None, commit_meta)` 交由跨請求有界執行器執行，成功後由主執行緒 commit。
        """
        if tool_name == "list_stations":
            limit = args.get("limit", 100)
            if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 1000:
                raise ValueError("limit 必須為 1..1000 的整數")
            county = args.get("county")
            if county is not None and not isinstance(county, str):
                raise ValueError("county 必須為字串或 None")
            return (
                lambda: self._call_provider_method(
                    self._provider.fetch_stations,
                    timeout_sec=effective_timeout_sec,
                    county=county,
                    limit=limit,
                ),
                None,
                {"tool_name": "list_stations"},
            )

        if tool_name == "get_official_aqi":
            sid = validate_station_id(str(args.get("station_id") or ""))
            return (
                lambda: self._call_provider_method(
                    self._provider.fetch_official_aqi,
                    timeout_sec=effective_timeout_sec,
                    station_id=sid,
                ),
                None,
                {"tool_name": "get_official_aqi", "station_id": sid},
            )

        if tool_name == "get_pm25_history":
            sid = validate_station_id(str(args.get("station_id") or ""))
            hours = args.get("hours", 24)
            if not isinstance(hours, int) or isinstance(hours, bool) or hours < 1 or hours > 168:
                raise ValueError("hours 必須為 1..168 的整數")
            as_of_raw = args.get("as_of_utc")
            if as_of_raw is not None:
                as_of_dt = _parse_explicit_aware_utc(as_of_raw, name="as_of_utc")
                if as_of_dt != self._request_as_of_utc:
                    return (
                        None,
                        {
                            "status": "unavailable",
                            "reason": "history_as_of_override_rejected",
                            "observations": [],
                            "quality": {"slots": 0, "ok": 0, "missing": 0, "invalid": 0, "valid_ratio": None},
                            "source_id": "AQX_P_13",
                            "limitations": [
                                f"拒絕由 LLM 改用其他歷史時間基準（傳入 {as_of_dt.isoformat()}，與原始查詢基準 {self._request_as_of_utc.isoformat()} 不符）。"
                            ],
                        },
                        {},
                    )
            return (
                lambda: self._call_provider_method(
                    self._provider.fetch_pm25_history,
                    timeout_sec=effective_timeout_sec,
                    station_id=sid,
                    hours=hours,
                    as_of_utc=self._request_as_of_utc,
                ),
                None,
                {"tool_name": "get_pm25_history", "station_id": sid},
            )

        # forecast_pm25（由伺服器鎖定整點預測起點，仍嚴格禁止 LLM 改寫或覆蓋起點）
        sid = validate_station_id(str(args.get("station_id") or ""))
        origin_raw = args.get("origin_at_utc")
        if origin_raw is not None:
            origin_dt = _parse_explicit_aware_utc(origin_raw, name="origin_at_utc")
            if origin_dt != self._request_forecast_origin_utc:
                return (
                    None,
                    {
                        "status": "unavailable",
                        "reason": "forecast_origin_override_rejected",
                        "station_id": sid,
                        "origin_at_utc": self._request_forecast_origin_utc.isoformat(),
                        "forecasts": [],
                        "limitations": [
                            f"拒絕由 LLM 改用其他預測起點（傳入 {origin_dt.isoformat()}，與伺服器鎖定預測起點 {self._request_forecast_origin_utc.isoformat()} 不符）。"
                        ],
                    },
                    {},
                )
        origin_dt = self._request_forecast_origin_utc
        horizons = args.get("horizons", list(ALLOWED_HORIZONS))
        if not isinstance(horizons, Sequence) or isinstance(horizons, (str, bytes)) or not horizons:
            raise ValueError("horizons 必須為非空陣列")
        validated_h: list[int] = []
        for h in horizons:
            if isinstance(h, bool) or not isinstance(h, int) or h not in ALLOWED_HORIZONS:
                raise ValueError(f"不支援的預測時距：{h}（僅允許 {ALLOWED_HORIZONS}）")
            validated_h.append(h)

        verified_hist = self._verified_history_by_station.get(sid)
        if (
            verified_hist is None
            or verified_hist.get("status") != "ok"
            or not isinstance(verified_hist.get("observations"), Sequence)
            or len(verified_hist.get("observations") or []) == 0
        ):
            return (
                None,
                {
                    "status": "unavailable",
                    "reason": "missing_verified_history_evidence",
                    "station_id": sid,
                    "origin_at_utc": origin_dt.isoformat(),
                    "forecasts": [],
                    "limitations": [
                        f"尚未透過 get_pm25_history 取得測站 {sid} 已驗證逐時 PM2.5 歷史資料，拒絕進行模型預測。"
                    ],
                },
                {},
            )

        obs_snapshot = copy.deepcopy(verified_hist["observations"])
        return (
            lambda: self._provider.run_pm25_forecast(
                station_id=sid,
                origin_at_utc=origin_dt,
                observations=obs_snapshot,
                horizons=tuple(validated_h),
            ),
            None,
            {"tool_name": "forecast_pm25", "station_id": sid},
        )

    def _commit_verified_evidence(
        self,
        commit_meta: Mapping[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any]:
        """僅在主執行緒確認工具於 deadline 內正常返回且時間／測站與原始請求一致後才提交至已驗證證據區。"""
        tname = commit_meta.get("tool_name")
        if tname == "list_stations":
            if result.get("status") == "ok":
                for st in result.get("stations") or []:
                    if isinstance(st, Mapping) and st.get("station_id") is not None:
                        self._verified_stations_by_id[str(st["station_id"]).strip()] = dict(st)
            return result

        if tname == "get_official_aqi":
            sid = str(commit_meta["station_id"])
            if result.get("status") == "ok" and isinstance(result.get("record"), Mapping):
                rec_sid = result["record"].get("station_id")
                if rec_sid is not None and str(rec_sid).strip() != sid:
                    return {
                        "status": "unavailable",
                        "reason": "station_id_mismatch",
                        "record": None,
                        "source_id": "AQX_P_432",
                        "source_url": result.get("source_url"),
                        "retrieved_at_utc": result.get("retrieved_at_utc"),
                    }
                self._verified_aqi_by_station[sid] = copy.deepcopy(result)
            return result

        if tname == "get_pm25_history":
            sid = str(commit_meta["station_id"])
            if result.get("status") == "ok":
                stored = copy.deepcopy(result)
                stored["verified_as_of_utc"] = self._request_as_of_utc.isoformat()
                self._verified_history_by_station[sid] = stored
            return result

        if tname == "forecast_pm25":
            sid = str(commit_meta["station_id"])
            expected_origin = self._request_forecast_origin_utc
            if result.get("status") == "ok":
                # 防止 UTC 整點對齊（floor）掩蓋實際觀測已過期：以真實伺服器時間 server_now 複查最新有效觀測年齡
                df_meta = result.get("data_freshness")
                if isinstance(df_meta, Mapping) and df_meta.get("latest_valid_observed_at_utc"):
                    try:
                        latest_obs_dt = _parse_explicit_aware_utc(
                            df_meta["latest_valid_observed_at_utc"],
                            name="latest_valid_observed_at_utc",
                        )
                    except ValueError:
                        return {
                            "status": "unavailable",
                            "reason": "forecast_timestamp_mismatch",
                            "station_id": sid,
                            "origin_at_utc": expected_origin.isoformat(),
                            "forecasts": [],
                            "limitations": ["模型回傳之最新有效觀測時間格式無效，已拒絕該預測結果。"],
                        }
                    max_age_h = float(df_meta.get("max_observation_age_hours") or 2)
                    wall_age_h = (self._request_as_of_utc - latest_obs_dt).total_seconds() / 3600.0
                    if wall_age_h > max_age_h + 1e-6:
                        return {
                            "status": "unavailable",
                            "reason": "stale_observations",
                            "station_id": sid,
                            "origin_at_utc": expected_origin.isoformat(),
                            "data_freshness": {
                                **dict(df_meta),
                                "freshness_status": "stale_observations",
                                "wall_clock_observation_age_hours": round(wall_age_h, 3),
                            },
                            "forecasts": [],
                            "limitations": [
                                f"最新有效逐時觀測（{latest_obs_dt.isoformat()}）距伺服器當前時間（{self._request_as_of_utc.isoformat()}）"
                                f"已逾 {wall_age_h:.2f} 小時（上限 {max_age_h:g} 小時）；UTC 整點對齊不可掩蓋過期資料，已拒絕預測。"
                            ],
                        }
                fcs = result.get("forecasts") or []
                if not isinstance(fcs, list):
                    return {
                        "status": "unavailable",
                        "reason": "forecast_timestamp_mismatch",
                        "station_id": sid,
                        "origin_at_utc": expected_origin.isoformat(),
                        "forecasts": [],
                        "limitations": ["模型回傳 forecasts 格式異常，已拒絕該預測結果。"],
                    }
                res_sid = result.get("station_id")
                if res_sid is not None and str(res_sid).strip() != sid:
                    return {
                        "status": "unavailable",
                        "reason": "station_id_mismatch",
                        "station_id": sid,
                        "origin_at_utc": expected_origin.isoformat(),
                        "forecasts": [],
                        "limitations": [f"模型回傳頂層測站代碼（{res_sid}）與請求測站（{sid}）不一致，已拒絕該預測結果。"],
                    }
                normalized_fcs: list[dict[str, Any]] = []
                for fc in fcs:
                    if not isinstance(fc, Mapping):
                        continue
                    fc_sid = fc.get("station_id")
                    if fc_sid is not None and str(fc_sid).strip() != sid:
                        return {
                            "status": "unavailable",
                            "reason": "station_id_mismatch",
                            "station_id": sid,
                            "origin_at_utc": expected_origin.isoformat(),
                            "forecasts": [],
                            "limitations": [f"模型回傳測站代碼（{fc_sid}）與請求測站（{sid}）不一致，已拒絕該預測結果。"],
                        }
                    if fc.get("status", "ok") != "ok":
                        continue
                    h_val = fc.get("horizon_h", fc.get("horizon_hours"))
                    if isinstance(h_val, bool) or not isinstance(h_val, int) or h_val not in ALLOWED_HORIZONS:
                        return {
                            "status": "unavailable",
                            "reason": "out_of_horizon_forecast",
                            "station_id": sid,
                            "origin_at_utc": expected_origin.isoformat(),
                            "forecasts": [],
                            "limitations": [f"模型回傳不支援時距 {h_val}h，已拒絕該預測結果。"],
                        }
                    raw_orig = fc.get("origin_at_utc") or fc.get("origin_at") or result.get("origin_at_utc")
                    raw_tgt = fc.get("target_at_utc") or fc.get("target_at")
                    try:
                        fc_orig_dt = _parse_explicit_aware_utc(raw_orig, name="forecast.origin_at_utc")
                        fc_tgt_dt = _parse_explicit_aware_utc(raw_tgt, name="forecast.target_at_utc")
                    except ValueError:
                        return {
                            "status": "unavailable",
                            "reason": "forecast_timestamp_mismatch",
                            "station_id": sid,
                            "origin_at_utc": expected_origin.isoformat(),
                            "forecasts": [],
                            "limitations": ["模型回傳之預測起點或目標時間缺少明確時區或格式無效，已拒絕該預測結果。"],
                        }
                    if fc_orig_dt != expected_origin or fc_tgt_dt != expected_origin + timedelta(hours=h_val):
                        return {
                            "status": "unavailable",
                            "reason": "forecast_timestamp_mismatch",
                            "station_id": sid,
                            "origin_at_utc": expected_origin.isoformat(),
                            "forecasts": [],
                            "limitations": [
                                f"模型回傳之 {h_val}h 預測時間（origin={fc_orig_dt.isoformat()}, target={fc_tgt_dt.isoformat()}）"
                                f"與伺服器鎖定預測起點（{expected_origin.isoformat()}）不一致，已拒絕該預測結果。"
                            ],
                        }
                    norm_item = dict(fc)
                    norm_item["origin_at_utc"] = fc_orig_dt.isoformat()
                    norm_item["target_at_utc"] = fc_tgt_dt.isoformat()
                    normalized_fcs.append(norm_item)
                stored_fc = copy.deepcopy(result)
                stored_fc["origin_at_utc"] = expected_origin.isoformat()
                stored_fc["forecasts"] = normalized_fcs
                self._verified_forecasts_by_station[sid] = stored_fc
                return stored_fc
            return result

        return result

    def execute(self, tool_name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """透過白名單、參數校驗、跨請求有界執行、真實 wall-clock deadline 與伺服器端證據綁定執行單一工具，並寫入去敏 Trace。"""
        t0 = time.perf_counter()
        step_idx = len(self.trace) + 1
        args = dict(arguments or {})
        safe_tool_name = redact_sensitive_text(str(tool_name)[:64])

        def _record(status: str, *, error_code: str | None = None, source_version: str | None = None) -> None:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            self.trace.append({
                "step": step_idx,
                "trace_id": self.trace_id,
                "tool_name": safe_tool_name,
                "status": status,
                "error_code": error_code,
                "elapsed_ms": elapsed_ms,
                "arguments_summary": self._summarize_args(str(tool_name), args),
                "source_version": source_version,
            })

        # verify_output 屬於強制輸出安全檢核，不受外部呼叫上限或請求逾時阻擋
        if tool_name != "verify_output" and len(self.trace) >= self.max_tool_calls:
            _record("rejected", error_code="max_tool_calls_exceeded")
            return {"status": "unavailable", "reason": "max_tool_calls_exceeded"}

        if tool_name not in TOOL_ALLOWED_ARGS:
            _record("rejected", error_code="tool_not_allowlisted")
            return {"status": "unavailable", "reason": "tool_not_allowlisted"}

        allowed_keys = TOOL_ALLOWED_ARGS[tool_name]
        extra_keys = sorted(set(args.keys()) - allowed_keys)
        if extra_keys:
            _record("rejected", error_code="unexpected_arguments")
            return {
                "status": "unavailable",
                "reason": "unexpected_arguments",
                "unexpected_keys": [_sanitize_key_label(k) for k in extra_keys],
            }

        effective_timeout = self.timeout_sec
        if tool_name != "verify_output":
            remaining_req = self._remaining_request_budget()
            if remaining_req <= 0.0:
                _record("error", error_code="request_timeout")
                return {"status": "unavailable", "reason": "request_timeout"}
            effective_timeout = min(self.timeout_sec, remaining_req)

        try:
            if tool_name in PROVIDER_BOUND_TOOLS:
                worker_fn, immediate_result, commit_meta = self._prepare_provider_call(
                    tool_name,
                    args,
                    effective_timeout_sec=effective_timeout,
                )
                if immediate_result is not None:
                    result = immediate_result
                else:
                    assert worker_fn is not None
                    raw_result = self._executor.run_with_deadline(
                        worker_fn,
                        timeout_sec=effective_timeout,
                        label=f"{safe_tool_name}-s{step_idx}",
                    )
                    # 僅在 deadline 內由主執行緒確認返回後才寫入已驗證證據區
                    result = self._commit_verified_evidence(commit_meta, raw_result)
            else:
                result = self._dispatch_local(tool_name, args)
        except (ValueError, DataError, TypeError) as exc:
            _record("error", error_code=f"invalid_arguments:{type(exc).__name__}")
            return {
                "status": "unavailable",
                "reason": "invalid_arguments",
                "detail": f"參數未通過契約驗證（{type(exc).__name__}）",
            }
        except _RequestTimeoutError:
            _record("error", error_code="request_timeout")
            return {"status": "unavailable", "reason": "request_timeout"}
        except TimeoutError:
            _record("error", error_code="tool_timeout")
            return {"status": "unavailable", "reason": "tool_timeout"}
        except _ToolWorkerPoolExhaustedError:
            _record("error", error_code="tool_worker_pool_exhausted")
            return {"status": "unavailable", "reason": "tool_worker_pool_exhausted"}
        except Exception as exc:  # pragma: no cover - defensive isolation
            _record("error", error_code=f"tool_runtime_error:{type(exc).__name__}")
            return {"status": "unavailable", "reason": "tool_runtime_error"}

        self._scan_untrusted_result(safe_tool_name, result)
        src_ver = result.get("rule_version") or result.get("model_version") or result.get("source_id")
        if result.get("reason") in {
            "population_group_override_rejected",
            "history_as_of_override_rejected",
            "forecast_origin_override_rejected",
        }:
            _record("rejected", error_code=str(result.get("reason")), source_version=str(src_ver) if src_ver else None)
            return result
        res_status = str(result.get("status") or ("ok" if result.get("passed") else "partial"))
        _record(res_status, error_code=result.get("reason"), source_version=str(src_ver) if src_ver else None)
        return result

    def _dispatch_local(self, tool_name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        if tool_name == "get_official_guidance":
            sid = validate_station_id(str(args.get("station_id") or ""))
            raw_pop = args.get("population_group")
            if raw_pop is not None:
                pop = str(raw_pop).strip()
                if pop not in ALLOWED_POPULATION_GROUPS:
                    raise ValueError(f"population_group 不合法：{pop}")
                if self._request_population_group is not None and pop != self._request_population_group:
                    return {
                        "status": "needs_input" if self._request_population_group == "unspecified" else "unavailable",
                        "reason": "population_group_override_rejected",
                        "station_id": sid,
                        "population_group": self._request_population_group,
                        "rule_version": RULE_VERSION,
                        "effective_date": EFFECTIVE_DATE,
                        "source_url": OFFICIAL_AQI_SOURCE_URL,
                        "guidance_text": None,
                        "limitations": [
                            f"拒絕由 LLM 覆寫或擅自推定族群條件（原始請求為 {self._request_population_group}，不允許改為 {pop}）。"
                        ],
                    }
            elif self._request_population_group is not None:
                pop = self._request_population_group
            else:
                raise ValueError("缺少 population_group")

            verified_aqi = self._verified_aqi_by_station.get(sid)
            if verified_aqi is None or verified_aqi.get("status") != "ok" or not isinstance(verified_aqi.get("record"), Mapping):
                return {
                    "status": "unavailable",
                    "reason": "missing_verified_aqi_evidence",
                    "station_id": sid,
                    "population_group": pop,
                    "rule_version": RULE_VERSION,
                    "effective_date": EFFECTIVE_DATE,
                    "source_url": OFFICIAL_AQI_SOURCE_URL,
                    "limitations": [
                        f"尚未透過 get_official_aqi 取得測站 {sid} 已驗證官方 AQI 紀錄，拒絕產生官方活動指引。"
                    ],
                }
            # 嚴格使用後端鎖定之 request_as_of_utc 與 max_aqi_age_hours，絕不允許 LLM 省略或覆寫時效檢查
            res = get_official_aqi_guidance(
                verified_aqi["record"],
                pop,
                as_of_utc=self._request_as_of_utc,
                max_aqi_age_hours=self._max_aqi_age_hours,
            )
            res["station_id"] = sid
            return res

        if tool_name == "compare_windows":
            sid = validate_station_id(str(args.get("station_id") or ""))
            cand_h = args.get("candidate_horizons")
            if not isinstance(cand_h, Sequence) or isinstance(cand_h, (str, bytes)):
                raise ValueError("candidate_horizons 必須為序列")
            verified_fc = self._verified_forecasts_by_station.get(sid)
            if verified_fc is None or verified_fc.get("status") != "ok" or not verified_fc.get("forecasts"):
                return {
                    "status": "unavailable",
                    "reason": "missing_verified_forecast_evidence",
                    "station_id": sid,
                    "ranking_reliable": False,
                    "windows": [],
                    "limitations": [
                        f"尚未透過 forecast_pm25 取得測站 {sid} 已驗證模型預測，拒絕進行時段比較。"
                    ],
                }
            res = compare_windows_conservative(
                forecasts=verified_fc["forecasts"],
                candidate_horizons=cand_h,
                duration_hours=args.get("duration_hours"),
            )
            res["station_id"] = sid
            self._verified_windows_by_station[sid] = copy.deepcopy(res)
            return res

        if tool_name == "estimate_exposure_index":
            sid = validate_station_id(str(args.get("station_id") or ""))
            dur = args.get("duration_hours")
            if (
                isinstance(dur, bool)
                or not isinstance(dur, (int, float))
                or not math.isfinite(float(dur))
                or float(dur) < MIN_ACTIVITY_DURATION_HOURS
                or float(dur) > MAX_ACTIVITY_DURATION_HOURS
            ):
                raise ValueError(
                    f"duration_hours 必須為 {MIN_ACTIVITY_DURATION_HOURS:g}..{MAX_ACTIVITY_DURATION_HOURS:g} 之間的有限正數"
                )
            dur_f = float(dur)
            src_pref = str(args.get("source_preference") or "forecast").strip()
            if src_pref not in ALLOWED_EXPOSURE_SOURCES:
                raise ValueError(f"source_preference 不合法：{src_pref}")

            if src_pref in {"official_observed_pm25", "history"}:
                res = estimate_future_activity_exposure(
                    station_id=sid,
                    duration_hours=dur_f,
                    forecasts=[],
                    source_preference=src_pref,
                )
                self._verified_exposure_by_station[sid] = copy.deepcopy(res)
                return res

            fc_res = self._verified_forecasts_by_station.get(sid)
            aqi_res = self._verified_aqi_by_station.get(sid)
            hist_res = self._verified_history_by_station.get(sid)
            if fc_res is None and aqi_res is None and hist_res is None:
                return {
                    "status": "unavailable",
                    "reason": "missing_verified_concentration_evidence",
                    "station_id": sid,
                    "exposure_index_ug_h_m3": None,
                    "unit": "μg·h/m³",
                    "coverage_ratio": 0.0,
                    "verified_future_coverage_ratio": 0.0,
                    "covered_duration_h": 0.0,
                    "missing_duration_h": round(dur_f, 6),
                    "total_duration_h": round(dur_f, 6),
                    "concentration_sources": [],
                    "is_personal_inhaled_dose": False,
                    "limitations": [
                        f"尚未取得測站 {sid} 已驗證之模型預測資料，拒絕計算未來活動暴露估算指數。"
                    ],
                }

            win_res = self._verified_windows_by_station.get(sid)
            preferred_h = (
                int(win_res["preferred_horizon_hours"])
                if (
                    isinstance(win_res, Mapping)
                    and win_res.get("ranking_reliable") is True
                    and isinstance(win_res.get("preferred_horizon_hours"), int)
                    and win_res["preferred_horizon_hours"] in ALLOWED_HORIZONS
                )
                else None
            )
            fc_list = (
                fc_res.get("forecasts")
                if (isinstance(fc_res, Mapping) and fc_res.get("status") == "ok")
                else []
            )
            fc_unavail_reason = (
                str(fc_res.get("reason") or "missing_future_forecast")
                if isinstance(fc_res, Mapping)
                else "missing_future_forecast"
            )
            # 嚴守與 W5 API 一致之未來暴露契約：僅使用已驗證 W3 預測、絕不以當下 AQX_P_432 或歷史 AQX_P_13 替代未來濃度，
            # 且 duration_hours > 1 時強制離散 1h 覆蓋（絕不將單點濃度乘上完整時長）。
            res = estimate_future_activity_exposure(
                station_id=sid,
                duration_hours=dur_f,
                forecasts=fc_list,
                selected_horizon_hours=preferred_h,
                forecast_unavailable_reason=fc_unavail_reason,
                source_preference="forecast",
            )
            self._verified_exposure_by_station[sid] = copy.deepcopy(res)
            return res

        # verify_output
        resp = args.get("response")
        if not isinstance(resp, Mapping):
            raise ValueError("response 必須為物件")
        return verify_agent_output(resp, tool_evidence=args.get("tool_evidence"))
