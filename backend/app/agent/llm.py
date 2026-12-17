"""
Isolated LLM Provider Factory for Kshetra Intelligence Agent.

Keeps provider-specific SDK initialization (Gemini primary, OpenAI optional,
and built-in deterministic mode) decoupled from the LangGraph orchestration graph
and FastAPI endpoints. Makes zero network requests on import or startup.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple
from langchain_core.language_models.chat_models import BaseChatModel

from app.core.config import settings

# Gemini 3.5 Flash-Lite: current Google-recommended free-tier Flash model with native tool-calling support.
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"

try:
    from langchain_google_genai import ChatGoogleGenerativeAI
    HAS_GEMINI_SDK = True
except ImportError:  # pragma: no cover - optional runtime guard
    ChatGoogleGenerativeAI = None  # type: ignore[assignment]
    HAS_GEMINI_SDK = False

try:
    from langchain_openai import ChatOpenAI
    HAS_OPENAI_SDK = True
except ImportError:  # pragma: no cover - optional runtime guard
    ChatOpenAI = None  # type: ignore[assignment]
    HAS_OPENAI_SDK = False


class LlmConfigurationError(RuntimeError):
    """Raised when no usable LLM provider configuration is available."""


@dataclass(frozen=True)
class LlmProviderInfo:
    provider: str
    model: str
    configured: bool
    supports_tool_calling: bool = True


def _resolve_provider_and_key(
    *,
    provider_override: Optional[str] = None,
    api_key_override: Optional[str] = None,
) -> Tuple[str, str]:
    raw_provider = (provider_override or settings.AI_PROVIDER or "auto").strip().lower()
    if raw_provider == "builtin":
        return "builtin", ""

    gemini_key = (settings.GEMINI_API_KEY or "").strip()
    openai_key = (settings.OPENAI_API_KEY or "").strip()
    override_key = (api_key_override or "").strip()

    if raw_provider in {"gemini", "google"}:
        return "gemini", (override_key or gemini_key)
    if raw_provider == "openai":
        return "openai", (override_key or openai_key)

    # Auto mode: Gemini is Kshetra's primary provider when configured (or when an override key looks like Gemini/unspecified).
    if override_key:
        if override_key.startswith("sk-"):
            return "openai", override_key
        return "gemini", override_key

    if gemini_key:
        return "gemini", gemini_key
    if openai_key:
        return "openai", openai_key

    return "gemini", ""


def _resolve_model_name(provider: str, model_override: Optional[str] = None) -> str:
    if model_override and model_override.strip():
        return model_override.strip()
    if provider == "gemini":
        return (settings.GEMINI_MODEL or settings.AI_MODEL or DEFAULT_GEMINI_MODEL).strip()
    if provider == "openai":
        return (settings.AI_MODEL or DEFAULT_OPENAI_MODEL).strip()
    return "kshetra-deterministic"


def get_llm_provider_info(
    provider_override: Optional[str] = None,
    model_override: Optional[str] = None,
    api_key_override: Optional[str] = None,
) -> LlmProviderInfo:
    """Inspect active LLM configuration without exposing secret keys."""
    provider, api_key = _resolve_provider_and_key(
        provider_override=provider_override,
        api_key_override=api_key_override,
    )

    if provider == "builtin":
        return LlmProviderInfo(
            provider="builtin",
            model="kshetra-deterministic",
            configured=False,
            supports_tool_calling=False,
        )

    sdk_available = HAS_GEMINI_SDK if provider == "gemini" else HAS_OPENAI_SDK
    model = _resolve_model_name(provider, model_override=model_override)

    return LlmProviderInfo(
        provider=provider,
        model=model,
        configured=bool(api_key) and sdk_available,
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
    Raises LlmConfigurationError cleanly if provider is builtin or required API key is missing.
    """
    provider, api_key = _resolve_provider_and_key(
        provider_override=provider_override,
        api_key_override=api_key_override,
    )

    if provider == "builtin":
        raise LlmConfigurationError(
            "Built-in deterministic mode is active (AI_PROVIDER=builtin). External LLM is disabled."
        )

    model_name = _resolve_model_name(provider, model_override=model_override)

    if provider == "gemini":
        if not HAS_GEMINI_SDK or ChatGoogleGenerativeAI is None:
            raise LlmConfigurationError(
                "Gemini SDK (langchain-google-genai) is not installed in the backend environment."
            )
        if not api_key:
            raise LlmConfigurationError(
                "Gemini API key is not configured. Set GEMINI_API_KEY in the backend environment."
            )
        gemini_kwargs = {
            "model": model_name,
            "google_api_key": api_key,
            "timeout": timeout,
            "max_retries": max_retries,
        }
        # Gemini 2.5/3.5 models use fixed sampling defaults; omit temperature=0.0 to avoid SDK warnings.
        if temperature is not None and not (
            temperature == 0.0 and any(ver in model_name.lower() for ver in ("gemini-2.5", "gemini-3."))
        ):
            gemini_kwargs["temperature"] = temperature
        return ChatGoogleGenerativeAI(**gemini_kwargs)

    if provider == "openai":
        if not HAS_OPENAI_SDK or ChatOpenAI is None:
            raise LlmConfigurationError(
                "OpenAI SDK (langchain-openai) is not installed in the backend environment."
            )
        if not api_key:
            raise LlmConfigurationError(
                "OpenAI API key is not configured. Set OPENAI_API_KEY in the backend environment."
            )
        return ChatOpenAI(
            model=model_name,
            api_key=api_key,
            temperature=temperature,
            timeout=timeout,
            max_retries=max_retries,
        )

    raise LlmConfigurationError(f"Unsupported AI provider '{provider}'.")


def classify_llm_error(exc: Exception) -> Tuple[str, str]:
    """
    Map provider SDK exceptions to safe error codes and user-friendly messages.
    Never exposes API keys, raw HTTP headers, or provider stack traces.
    """
    err_name = type(exc).__name__
    err_lower = str(exc or "").lower()

    if any(
        tok in err_lower
        for tok in (
            "api_key_invalid",
            "api key not valid",
            "invalid api key",
            "incorrect api key",
            "permission_denied",
            "permissiondenied",
            "unauthenticated",
            "401",
            "403",
        )
    ):
        return (
            f"LLM_AUTH_ERROR: {err_name}",
            "AI provider authentication failed. Please verify the configured API key, or use built-in deterministic queries and Phase 4 land-plan tools.",
        )

    if any(
        tok in err_lower
        for tok in (
            "resource_exhausted",
            "resourceexhausted",
            "quota",
            "rate limit",
            "rate_limit",
            "429",
            "too many requests",
        )
    ):
        return (
            f"LLM_RATE_LIMIT: {err_name}",
            "External AI quota or rate limit was reached right now. Try asking specifically about a project, plot (e.g., P-05), customer, payment, broker, or layout.",
        )

    if isinstance(exc, TimeoutError) or any(
        tok in err_lower
        for tok in ("timeout", "timed out", "deadline_exceeded", "deadlineexceeded", "504")
    ):
        return (
            f"LLM_ERROR_TIMEOUT: {err_name}",
            "The AI model request timed out. Please retry in a moment or ask a targeted ERP lookup.",
        )

    if any(
        tok in err_lower
        for tok in ("not_found", "not found", "model", "404", "unsupported")
    ) and ("model" in err_lower or "404" in err_lower or "not_found" in err_lower):
        return (
            f"LLM_ERROR_MODEL: {err_name}",
            "The configured AI model is currently unavailable. Check GEMINI_MODEL / AI_MODEL configuration or use deterministic ERP mode.",
        )

    if any(
        tok in err_lower
        for tok in (
            "connection",
            "connecterror",
            "dns",
            "name resolution",
            "network",
            "unreachable",
            "503",
            "service unavailable",
        )
    ):
        return (
            f"LLM_ERROR_NETWORK: {err_name}",
            "Could not reach the external AI provider due to a network error. Deterministic ERP lookups, drafts, and layout tools remain available.",
        )

    return (
        f"LLM_ERROR: {err_name}",
        "I encountered an error while communicating with the AI model. Deterministic queries, project drafts, and Phase 4 land-plan processing remain available.",
    )
