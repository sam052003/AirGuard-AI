"""W5｜FastAPI Pydantic v2 請求契約模型（嚴格 extra='forbid'，與 docs/api-contract.md v0.3 同步）。"""
from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..agent.tools import MIN_ACTIVITY_DURATION_HOURS

DataMode = Literal["live", "synthetic_demo"]
DemoScenario = Literal[
    "normal",
    "close_windows",
    "stale_aqi",
    "cached_aqi",
    "api_unavailable",
    "missing_model",
    "missing_data",
    "missing_coords",
]
PopulationGroup = Literal["general", "sensitive", "unspecified"]
SourcePreference = Literal["auto", "forecast", "official_observed_pm25", "history"]


class ForecastRequest(BaseModel):
    """POST /api/v1/forecast 請求（嚴禁客戶端自行傳入 observations 冒稱已驗證證據）。"""

    model_config = ConfigDict(extra="forbid")

    station_id: str = Field(..., pattern=r"^[0-9]{1,6}$")
    horizons: list[int] = Field(default_factory=lambda: [1, 3, 6], min_length=1, max_length=6)
    mode: DataMode | None = None
    scenario: DemoScenario | None = None


class ActivityEstimateRequest(BaseModel):
    """POST /api/v1/activity/estimate 請求（嚴禁客戶端自行傳入濃度或 segments）。"""

    model_config = ConfigDict(extra="forbid")

    station_id: str = Field(..., pattern=r"^[0-9]{1,6}$")
    activity_type: str | None = Field(default="jogging", max_length=64)
    population_group: PopulationGroup = "general"
    candidate_horizons: list[int] = Field(default_factory=lambda: [1, 3, 6], min_length=1, max_length=6)
    duration_hours: float = Field(default=1.0, ge=MIN_ACTIVITY_DURATION_HOURS, le=6.0)
    source_preference: SourcePreference = "auto"
    mode: DataMode | None = None
    scenario: DemoScenario | None = None

    @field_validator("duration_hours")
    @classmethod
    def _validate_finite_duration(cls, value: float) -> float:
        if not math.isfinite(value) or value < MIN_ACTIVITY_DURATION_HOURS:
            raise ValueError(f"duration_hours 必須為至少 {MIN_ACTIVITY_DURATION_HOURS:g} 小時的有限正數")
        return value


class AgentQueryRequest(BaseModel):
    """POST /api/v1/agent/query 請求（對應 docs/schemas/query.schema.json + 選填 mode/scenario）。"""

    model_config = ConfigDict(extra="forbid")

    query_text: str = Field(..., min_length=1, max_length=1000)
    station_id: str | None = Field(default=None, pattern=r"^[0-9A-Za-z_-]{1,32}$")
    city: str | None = Field(default=None, max_length=64)
    activity_type: str | None = Field(default=None, max_length=64)
    population_group: PopulationGroup = "unspecified"
    start_at: str | None = None
    end_at: str | None = None
    timezone: Literal["Asia/Taipei"] = "Asia/Taipei"
    as_of: str | None = None
    mode: DataMode | None = None
    scenario: DemoScenario | None = None
