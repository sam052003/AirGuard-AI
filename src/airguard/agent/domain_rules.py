"""W4｜環境部（MOENV）現行官方 AQI 分級與活動指引 Domain Rules（版本化、確定性）。

官方唯一依據：
- 環境部空氣品質監測網《空氣品質指標（AQI）與活動建議》：
  https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx
- 生效日期：2025-01-01（該頁記載自 2025-01-01 起調整 AQI 濃度門檻）
- 來源查核日期：2026-12-01

嚴格工程邊界：
- 官方規則僅適用於「已發布之官方 AQI（source_id == 'AQX_P_432'）」。
- 嚴禁將 W3 模型預測之未來 PM2.5 濃度換算或命名為「官方未來 AQI」。
- 缺值、非有限值、超出 0–500 定義範圍、過期快取或未知發布時間一律安全降級，絕不猜測或偽裝即時。
- 活動指引僅反映環境部公開分級文字，不構成醫療診斷、處方或健康安全保證。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping

from ..baselines import _require_aware_utc
from ..moenv import UTC, DataError, _timestamp

RULE_VERSION = "moenv-aqi-rules-2025.1"
EFFECTIVE_DATE = "2025-01-01"
SOURCE_VERIFIED_DATE = "2026-12-01"
OFFICIAL_AQI_SOURCE_ID = "MOENV_AQI_GUIDANCE"
OFFICIAL_AQI_SOURCE_URL = "https://airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx"
ALLOWED_POPULATION_GROUPS = frozenset({"general", "sensitive", "unspecified"})
DEFAULT_MAX_AQI_AGE_HOURS = 3


@dataclass(frozen=True)
class AQIBand:
    level: str
    category_zh: str
    category_en: str
    color_zh: str
    min_aqi: int
    max_aqi: int
    health_impact_zh: str
    general_guidance_zh: str
    sensitive_guidance_zh: str


OFFICIAL_AQI_BANDS: tuple[AQIBand, ...] = (
    AQIBand(
        level="good",
        category_zh="良好",
        category_en="Good",
        color_zh="綠色",
        min_aqi=0,
        max_aqi=50,
        health_impact_zh="空氣品質為良好，污染程度低或無污染。",
        general_guidance_zh="正常戶外活動。",
        sensitive_guidance_zh="正常戶外活動。",
    ),
    AQIBand(
        level="moderate",
        category_zh="普通",
        category_en="Moderate",
        color_zh="黃色",
        min_aqi=51,
        max_aqi=100,
        health_impact_zh="空氣品質普通；但對非常少數之極敏感族群產生輕微影響。",
        general_guidance_zh="正常戶外活動。",
        sensitive_guidance_zh="極特殊敏感族群建議注意可能產生的咳嗽或呼吸急促症狀，但仍可正常戶外活動。",
    ),
    AQIBand(
        level="unhealthy_for_sensitive",
        category_zh="對敏感族群不健康",
        category_en="Unhealthy for Sensitive Groups",
        color_zh="橘色",
        min_aqi=101,
        max_aqi=150,
        health_impact_zh="空氣污染物可能會對敏感族群的健康造成影響，但是對一般大眾的影響不明顯。",
        general_guidance_zh=(
            "一般民眾如果有不適（如眼痛、咳嗽或喉嚨痛等），應該考慮減少戶外活動；"
            "學生仍可進行戶外活動，但建議減少長時間劇烈運動。"
        ),
        sensitive_guidance_zh=(
            "有心臟、呼吸道及心血管疾病患者、孩童及老年人，建議減少體力消耗活動及戶外活動，"
            "必要外出應配戴口罩；具有氣喘的人可能需增加使用吸入劑的頻率。"
        ),
    ),
    AQIBand(
        level="unhealthy",
        category_zh="對所有族群不健康",
        category_en="Unhealthy",
        color_zh="紅色",
        min_aqi=151,
        max_aqi=200,
        health_impact_zh="對所有人的健康開始產生影響，對於敏感族群可能產生較嚴重的健康影響。",
        general_guidance_zh=(
            "一般民眾如果有不適（如眼痛、咳嗽或喉嚨痛等），應減少體力消耗，特別是減少戶外活動；"
            "學生應避免長時間劇烈運動，進行其他戶外活動時應增加休息時間。"
        ),
        sensitive_guidance_zh=(
            "有心臟、呼吸道及心血管疾病患者、孩童及老年人，建議留在室內並減少體力消耗活動，"
            "必要外出應配戴口罩；具有氣喘的人可能需增加使用吸入劑的頻率。"
        ),
    ),
    AQIBand(
        level="very_unhealthy",
        category_zh="非常不健康",
        category_en="Very Unhealthy",
        color_zh="紫色",
        min_aqi=201,
        max_aqi=300,
        health_impact_zh="健康警報：所有人都可能產生較嚴重的健康影響。",
        general_guidance_zh="一般民眾應減少戶外活動；學生應立即停止戶外活動，並將課程調整於室內進行。",
        sensitive_guidance_zh=(
            "有心臟、呼吸道及心血管疾病患者、孩童及老年人應留在室內並減少體力消耗活動，"
            "必要外出應配戴口罩；具有氣喘的人應增加使用吸入劑的頻率。"
        ),
    ),
    AQIBand(
        level="hazardous",
        category_zh="危害",
        category_en="Hazardous",
        color_zh="褐紅色",
        min_aqi=301,
        max_aqi=500,
        health_impact_zh="健康威脅達到緊急，所有人都可能受到影響。",
        general_guidance_zh=(
            "一般民眾應避免戶外活動，室內應緊閉門窗，必要外出應配戴口罩等防護用具；"
            "學生應立即停止戶外活動，並將課程調整於室內進行。"
        ),
        sensitive_guidance_zh=(
            "有心臟、呼吸道及心血管疾病患者、孩童及老年人應留在室內並避免體力消耗活動，"
            "必要外出應配戴口罩；具有氣喘的人應增加使用吸入劑的頻率。"
        ),
    ),
)


def get_rule_metadata() -> dict[str, Any]:
    """回傳版本化官方 AQI 規則中繼資料。"""
    return {
        "source_id": OFFICIAL_AQI_SOURCE_ID,
        "rule_version": RULE_VERSION,
        "effective_date": EFFECTIVE_DATE,
        "source_verified_date": SOURCE_VERIFIED_DATE,
        "source_url": OFFICIAL_AQI_SOURCE_URL,
        "bands_count": len(OFFICIAL_AQI_BANDS),
        "valid_aqi_range": [0, 500],
        "disclaimer": (
            "僅依環境部公開 AQI 分級提供一般性活動建議，不構成醫療診斷、處方或健康安全保證；"
            "嚴禁將模型預測 PM2.5 換算為官方未來 AQI。"
        ),
    }


def classify_official_aqi(aqi_value: Any) -> dict[str, Any]:
    """依環境部官方六級距分類整數 AQI（0–500）；缺值、非有限值、非整數或越界回傳 unavailable。"""
    base = {
        "rule_version": RULE_VERSION,
        "effective_date": EFFECTIVE_DATE,
        "source_verified_date": SOURCE_VERIFIED_DATE,
        "source_url": OFFICIAL_AQI_SOURCE_URL,
    }
    if aqi_value is None or isinstance(aqi_value, bool):
        return {
            **base,
            "status": "unavailable",
            "reason": "missing_or_invalid_aqi",
            "official_aqi": None,
            "aqi_level": "unknown",
            "aqi_category": "unknown",
            "color_zh": None,
        }
    if not isinstance(aqi_value, (int, float)):
        return {
            **base,
            "status": "unavailable",
            "reason": "invalid_aqi_type",
            "official_aqi": None,
            "aqi_level": "unknown",
            "aqi_category": "unknown",
            "color_zh": None,
        }
    fval = float(aqi_value)
    if not math.isfinite(fval):
        return {
            **base,
            "status": "unavailable",
            "reason": "non_finite_aqi",
            "official_aqi": None,
            "aqi_level": "unknown",
            "aqi_category": "unknown",
            "color_zh": None,
        }
    if not fval.is_integer():
        return {
            **base,
            "status": "unavailable",
            "reason": "non_integer_aqi",
            "official_aqi": None,
            "aqi_level": "unknown",
            "aqi_category": "unknown",
            "color_zh": None,
        }
    ival = int(fval)
    if ival < 0 or ival > 500:
        return {
            **base,
            "status": "unavailable",
            "reason": "aqi_out_of_official_range",
            "official_aqi": None,
            "aqi_level": "unknown",
            "aqi_category": "unknown",
            "color_zh": None,
        }

    for band in OFFICIAL_AQI_BANDS:
        if band.min_aqi <= ival <= band.max_aqi:
            return {
                **base,
                "status": "ok",
                "reason": None,
                "official_aqi": ival,
                "aqi_level": band.level,
                "aqi_category": band.category_zh,
                "aqi_category_en": band.category_en,
                "color_zh": band.color_zh,
                "band_range": [band.min_aqi, band.max_aqi],
                "health_impact": band.health_impact_zh,
                "general_guidance": band.general_guidance_zh,
                "sensitive_guidance": band.sensitive_guidance_zh,
            }
    return {  # pragma: no cover - defensive fallback
        **base,
        "status": "unavailable",
        "reason": "unclassified_aqi",
        "official_aqi": None,
        "aqi_level": "unknown",
        "aqi_category": "unknown",
        "color_zh": None,
    }


def get_official_aqi_guidance(
    official_aqi_record: Mapping[str, Any] | None,
    population_group: str,
    *,
    as_of_utc: datetime | None = None,
    max_aqi_age_hours: int = DEFAULT_MAX_AQI_AGE_HOURS,
) -> dict[str, Any]:
    """依據已發布之環境部官方 AQI（AQX_P_432）與族群條件取得版本化活動指引。

    嚴格保護：
    - 拒絕非 AQX_P_432 來源（例如模型預測 PM2.5 或 AQX_P_13 逐時值），防止偽造「官方未來 AQI」。
    - 拒絕過期快取冒充即時，未知發布時間則標示 partial 並附限制。
    - 未指定族群（unspecified）回傳 needs_input（絕不推測個人疾病）。
    """
    if population_group not in ALLOWED_POPULATION_GROUPS:
        raise ValueError(f"不支援的 population_group：{population_group}（允許 {sorted(ALLOWED_POPULATION_GROUPS)}）")
    if (
        not isinstance(max_aqi_age_hours, int)
        or isinstance(max_aqi_age_hours, bool)
        or max_aqi_age_hours < 0
        or max_aqi_age_hours > 24
    ):
        raise ValueError("max_aqi_age_hours 必須為介於 0 與 24 之間的整數")

    base = {
        "rule_version": RULE_VERSION,
        "effective_date": EFFECTIVE_DATE,
        "source_verified_date": SOURCE_VERIFIED_DATE,
        "source_url": OFFICIAL_AQI_SOURCE_URL,
        "population_group": population_group,
        "is_medical_diagnosis": False,
        "disclaimer": get_rule_metadata()["disclaimer"],
    }

    if not isinstance(official_aqi_record, Mapping):
        return {
            **base,
            "status": "unavailable",
            "reason": "missing_official_aqi_record",
            "aqi_level": "unknown",
            "aqi_category": "unknown",
            "guidance_text": None,
            "health_impact": None,
            "limitations": ["缺少官方 AQX_P_432 即時 AQI 紀錄，無法套用官方活動指引。"],
        }

    source_id = str(official_aqi_record.get("source_id") or "").strip().upper()
    if source_id != "AQX_P_432":
        return {
            **base,
            "status": "unavailable",
            "reason": "forbidden_non_official_aqi_source",
            "aqi_level": "unknown",
            "aqi_category": "unknown",
            "guidance_text": None,
            "health_impact": None,
            "limitations": [
                f"來源 {source_id or '(empty)'} 非環境部已發布官方 AQI（AQX_P_432）；"
                "嚴禁以單一逐時 PM2.5 或模型預測值換算並宣稱為官方 AQI。"
            ],
        }

    classified = classify_official_aqi(official_aqi_record.get("official_aqi"))
    if classified["status"] != "ok":
        return {
            **base,
            "status": "unavailable",
            "reason": classified["reason"],
            "aqi_level": "unknown",
            "aqi_category": "unknown",
            "guidance_text": None,
            "health_impact": None,
            "limitations": ["官方 AQI 數值缺失或超出 0–500 合法定義範圍，無法判定官方等級。"],
        }

    limitations: list[str] = []
    freshness_status = "current"
    pub_raw = official_aqi_record.get("published_at_utc")
    is_cached = bool(official_aqi_record.get("is_cached", False))

    if pub_raw is None or not str(pub_raw).strip():
        freshness_status = "unknown_publication_time"
        limitations.append("官方 AQI 缺少發布時間（published_at_utc=null），無法確認是否為即時資料，不以擷取時間冒充發布時間。")
    else:
        try:
            pub_dt = _timestamp(pub_raw)
        except (DataError, ValueError):
            return {
                **base,
                "status": "unavailable",
                "reason": "invalid_published_timestamp",
                "aqi_level": "unknown",
                "aqi_category": "unknown",
                "guidance_text": None,
                "health_impact": None,
                "limitations": ["官方 AQI 發布時間格式無效，已安全降級。"],
            }
        if as_of_utc is not None:
            ref_utc = _require_aware_utc(as_of_utc, name="as_of_utc")
            age_hours = (ref_utc - pub_dt).total_seconds() / 3600.0
            if age_hours < -0.5:
                freshness_status = "timestamp_inconsistent"
                limitations.append("官方 AQI 發布時間晚於查詢基準時間，資料時序異常。")
            elif age_hours > max_aqi_age_hours:
                return {
                    **base,
                    "status": "unavailable",
                    "reason": "stale_official_aqi",
                    "aqi_level": classified["aqi_level"],
                    "aqi_category": classified["aqi_category"],
                    "official_aqi": classified["official_aqi"],
                    "published_at_utc": pub_dt.isoformat(),
                    "freshness_status": "stale",
                    "guidance_text": None,
                    "health_impact": classified["health_impact"],
                    "limitations": [
                        f"官方 AQI 發布時間（{pub_dt.isoformat()}）距查詢基準已逾 {round(age_hours, 2)} 小時"
                        f"（上限 {max_aqi_age_hours} 小時），不得將過期資料冒充即時活動指引。"
                    ],
                }

    if is_cached:
        return {
            **base,
            "status": "unavailable",
            "reason": "cached_official_aqi_not_live",
            "aqi_level": classified["aqi_level"],
            "aqi_category": classified["aqi_category"],
            "official_aqi": classified["official_aqi"],
            "published_at_utc": pub_raw,
            "freshness_status": "cached_historical",
            "guidance_text": None,
            "health_impact": classified["health_impact"],
            "limitations": ["目前僅有標記日期之歷史快取 AQI，不得冒充即時官方發布值提供即時活動指引。"],
        }

    if population_group == "unspecified":
        return {
            **base,
            "status": "needs_input",
            "reason": "unspecified_population_group",
            "official_aqi": classified["official_aqi"],
            "aqi_level": classified["aqi_level"],
            "aqi_category": classified["aqi_category"],
            "color_zh": classified["color_zh"],
            "freshness_status": freshness_status,
            "health_impact": classified["health_impact"],
            "guidance_text": None,
            "general_reference_if_assumed": classified["general_guidance"],
            "limitations": limitations + [
                "尚未指定一般民眾或敏感族群；依安全規範不推測個人健康或疾病條件，請確認適用族群後再提供對應官方活動指引。"
            ],
        }

    guidance_text = (
        classified["sensitive_guidance"]
        if population_group == "sensitive"
        else classified["general_guidance"]
    )
    final_status = "partial" if freshness_status != "current" else "ok"
    return {
        **base,
        "status": final_status,
        "reason": None if final_status == "ok" else freshness_status,
        "official_aqi": classified["official_aqi"],
        "aqi_level": classified["aqi_level"],
        "aqi_category": classified["aqi_category"],
        "color_zh": classified["color_zh"],
        "freshness_status": freshness_status,
        "health_impact": classified["health_impact"],
        "guidance_text": guidance_text,
        "limitations": limitations,
    }
