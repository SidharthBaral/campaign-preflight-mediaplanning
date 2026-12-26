import os
from typing import Optional
from utils.llm_interface import BaseLLM, UnifiedLLM

# DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
DEFAULT_PROVIDER = os.environ.get("LLM_PROVIDER", "google_genai")
DEFAULT_MODEL = (
    os.environ.get("LLM_MODEL")
    or os.environ.get("GEMINI_MODEL")
    or "gemini-3.5-flash-lite"
)

def get_normalization_model(
    model_name: str = DEFAULT_MODEL,
    model_provider: str = DEFAULT_PROVIDER,
    api_key: Optional[str] = None,
) -> BaseLLM:
    """Objective 1: Strict, zero-temperature extraction & multi-doc normalization."""
    return UnifiedLLM(
        model_name=model_name,
        model_provider=model_provider,
        api_key=api_key,
        temperature=0.0,
    )


def get_semantic_gap_model(
    model_name: str = DEFAULT_MODEL,
    model_provider: str = DEFAULT_PROVIDER,
    api_key: Optional[str] = None,
) -> BaseLLM:
    """Objective 2: Detecting vague targeting & drafting client clarification emails."""
    return UnifiedLLM(
        model_name=model_name,
        model_provider=model_provider,
        api_key=api_key,
        temperature=0.1,
    )


def get_targeting_judge_model(
    model_name: str = DEFAULT_MODEL,
    model_provider: str = DEFAULT_PROVIDER,
    api_key: Optional[str] = None,
) -> BaseLLM:
    """Objective 3: LLM-as-a-Judge comparing targeting intent vs. platform setup."""
    return UnifiedLLM(
        model_name=model_name,
        model_provider=model_provider,
        api_key=api_key,
        temperature=0.0,
    )