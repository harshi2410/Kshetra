"""
Isolated LLM Provider Factory for Kshetra Intelligence Agent.

Keeps provider-specific SDK initialization (OpenAI today, swappable to Gemini/Anthropic later)
decoupled from the LangGraph orchestration graph and FastAPI endpoints.
Makes zero network requests on import or application startup.
"""

from dataclasses import dataclass
from typing import Optional
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI

from app.core.config import settings

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"


class LlmConfigurationError(RuntimeError):
    """Raised when no usable LLM provider configuration is available."""


@dataclass(frozen=True)
class LlmProviderInfo:
    provider: str
    model: str
    configured: bool
    supports_tool_calling: bool = True


def get_llm_provider_info(
    provider_override: Optional[str] = None,
    model_override: Optional[str] = None,
    api_key_override: Optional[str] = None,
) -> LlmProviderInfo:
    """Inspect active LLM configuration without exposing secret keys."""
    provider = (provider_override or settings.AI_PROVIDER or "auto").strip().lower()
    api_key = (api_key_override or settings.OPENAI_API_KEY or "").strip()

    if provider == "builtin":
        return LlmProviderInfo(
            provider="builtin",
            model="kshetra-deterministic",
            configured=False,
            supports_tool_calling=False,
        )

    if provider == "auto":
        provider = "openai"

    model = (model_override or settings.AI_MODEL or DEFAULT_OPENAI_MODEL).strip()

    return LlmProviderInfo(
        provider=provider,
        model=model,
        configured=bool(api_key),
        supports_tool_calling=True,
    )


def create_chat_model(
    *,
    temperature: float = 0.0,
    model_override: Optional[str] = None,
    api_key_override: Optional[str] = None,
    provider_override: Optional[str] = None,
    timeout: float = 30.0,
    max_retries: int = 2,
) -> BaseChatModel:
    """
    Construct a LangChain tool-calling chat model from Kshetra settings.

    Note: Does NOT execute any network request during construction.
    Raises LlmConfigurationError cleanly if provider is builtin or OPENAI_API_KEY is missing.
    """
    provider = (provider_override or settings.AI_PROVIDER or "auto").strip().lower()
    if provider == "builtin":
        raise LlmConfigurationError(
            "Built-in deterministic mode is active (AI_PROVIDER=builtin). External LLM is disabled."
        )

    api_key = (api_key_override or settings.OPENAI_API_KEY or "").strip()
    if not api_key:
        raise LlmConfigurationError(
            "OpenAI API key is not configured. Set OPENAI_API_KEY in the backend environment."
        )

    model_name = (model_override or settings.AI_MODEL or DEFAULT_OPENAI_MODEL).strip()

    return ChatOpenAI(
        model=model_name,
        api_key=api_key,
        temperature=temperature,
        timeout=timeout,
        max_retries=max_retries,
    )
