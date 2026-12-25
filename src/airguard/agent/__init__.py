"""AirGuard AI W4｜Domain Agent、版本化官方 AQI 規則、8 項白名單工具與 Track B 驗收套件。"""
from .adapters import DataToolProvider, LiveW1W3ToolProvider, SyntheticToolProvider
from .domain_rules import (
    EFFECTIVE_DATE,
    OFFICIAL_AQI_BANDS,
    OFFICIAL_AQI_SOURCE_URL,
    RULE_VERSION,
    classify_official_aqi,
    get_official_aqi_guidance,
    get_rule_metadata,
)
from .orchestrator import AirGuardAgent
from .planners import (
    LLMToolPlanner,
    LLMUnavailableError,
    MockLLMToolClient,
    OpenAICompatibleLLMClient,
    RuleOnlyPlanner,
    interpret_query,
)
from .tools import (
    ALLOWLISTED_TOOLS,
    BoundedTimeoutExecutor,
    ToolRegistry,
    ToolWorkerPoolExhaustedError,
    compare_windows_conservative,
    detect_prompt_injection,
    estimate_exposure_index_deterministic,
    estimate_future_activity_exposure,
    is_trusted_official_url,
    redact_sensitive_text,
    verify_agent_output,
)

__all__ = [
    "ALLOWLISTED_TOOLS",
    "AirGuardAgent",
    "BoundedTimeoutExecutor",
    "DataToolProvider",
    "EFFECTIVE_DATE",
    "LLMToolPlanner",
    "LLMUnavailableError",
    "LiveW1W3ToolProvider",
    "MockLLMToolClient",
    "OFFICIAL_AQI_BANDS",
    "OFFICIAL_AQI_SOURCE_URL",
    "OpenAICompatibleLLMClient",
    "RULE_VERSION",
    "RuleOnlyPlanner",
    "SyntheticToolProvider",
    "ToolRegistry",
    "ToolWorkerPoolExhaustedError",
    "classify_official_aqi",
    "compare_windows_conservative",
    "detect_prompt_injection",
    "estimate_exposure_index_deterministic",
    "estimate_future_activity_exposure",
    "get_official_aqi_guidance",
    "get_rule_metadata",
    "interpret_query",
    "is_trusted_official_url",
    "redact_sensitive_text",
    "verify_agent_output",
]
