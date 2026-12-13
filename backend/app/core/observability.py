"""
Structured Observability, Correlation Tracing & Safe Error Redaction for Kshetra AI Agent (Phase 6).

Provides:
- Request-scoped correlation IDs via contextvars (`get_correlation_id`, `set_correlation_id`).
- Structured JSON event logging across all agent & pipeline stages without leaking
  secrets, Bearer tokens, API keys, database URLs, filesystem paths, or PII (PAN/Aadhaar/phone).
- Timing context manager (`timed_stage`) for expensive operations (OCR, layout generation, validation).
- Safe error message sanitization (`sanitize_public_error`).
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, Optional

logger = logging.getLogger("kshetra.observability")

_correlation_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "kshetra_correlation_id", default=None
)
_execution_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "kshetra_execution_id", default=None
)

# Patterns that must never appear in logs or public error messages
_SENSITIVE_PATTERNS = [
    re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.I),
    re.compile(r"sk-[A-Za-z0-9]{12,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"postgres(?:ql)?://[^\s\"']+", re.I),
    re.compile(r"[A-Z]{5}\d{4}[A-Z]"),  # Indian PAN
    re.compile(r"\b\d{4}\s?\d{4}\s?\d{4}\b"),  # Aadhaar-like 12-digit
    re.compile(r"(?:[A-Za-z]:\\|/(?:Users|home|var|etc|app)/)[^\s\"']+"),  # internal paths
]

_SENSITIVE_KEYS = {
    "token",
    "accesstoken",
    "access_token",
    "apikey",
    "api_key",
    "secret",
    "password",
    "password_hash",
    "authorization",
    "pan",
    "aadhar",
    "aadhaar",
    "phone",
    "customer_phone",
    "database_url",
    "raw_text",
    "file_path",
    "storage_rel_path",
}


def get_correlation_id() -> str:
    cid = _correlation_id_var.get()
    if not cid:
        cid = f"req_{uuid.uuid4().hex[:12]}"
        _correlation_id_var.set(cid)
    return cid


def set_correlation_id(cid: Optional[str]) -> str:
    clean = (cid or "").strip()[:64] or f"req_{uuid.uuid4().hex[:12]}"
    _correlation_id_var.set(clean)
    return clean


def get_execution_id() -> Optional[str]:
    return _execution_id_var.get()


def set_execution_id(eid: Optional[str]) -> str:
    clean = (eid or "").strip()[:64] or f"exec_{uuid.uuid4().hex[:12]}"
    _execution_id_var.set(clean)
    return clean


def redact_sensitive_text(text: Any, max_len: int = 240) -> str:
    s = str(text or "")
    for pat in _SENSITIVE_PATTERNS:
        s = pat.sub("[REDACTED]", s)
    if len(s) > max_len:
        s = s[: max_len - 3] + "..."
    return s


def _sanitize_dict(data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not data:
        return {}
    clean: Dict[str, Any] = {}
    for k, v in data.items():
        if str(k).lower().replace("-", "_") in _SENSITIVE_KEYS:
            clean[k] = "[REDACTED]"
        elif isinstance(v, dict):
            clean[k] = _sanitize_dict(v)
        elif isinstance(v, (int, float, bool)) or v is None:
            clean[k] = v
        else:
            clean[k] = redact_sensitive_text(v, max_len=180)
    return clean


def sanitize_public_error(exc: Exception, fallback: str = "An unexpected error occurred.") -> str:
    """Return a user-safe error summary without stack traces, paths, or secrets."""
    raw = str(exc or "").strip()
    if not raw:
        return fallback
    return redact_sensitive_text(raw, max_len=220)


def log_agent_event(
    *,
    stage: str,
    status: str = "ok",
    conversation_id: Optional[str] = None,
    workspace_id: Optional[str] = None,
    project_id: Optional[str] = None,
    tool_name: Optional[str] = None,
    duration_ms: Optional[float] = None,
    error_category: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Emit a structured JSON log event for agent observability."""
    event: Dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "correlationId": get_correlation_id(),
        "executionId": get_execution_id(),
        "stage": stage,
        "status": status,
    }
    if conversation_id:
        event["conversationId"] = conversation_id
    if workspace_id:
        event["workspaceId"] = workspace_id
    if project_id:
        event["projectId"] = project_id
    if tool_name:
        event["toolName"] = tool_name
    if duration_ms is not None:
        event["durationMs"] = round(float(duration_ms), 2)
    if error_category:
        event["errorCategory"] = error_category
    if extra:
        event["meta"] = _sanitize_dict(extra)

    level = logging.WARNING if status in {"error", "failed", "denied", "timeout"} else logging.INFO
    logger.log(level, json.dumps(event, default=str))
    return event


@contextmanager
def timed_stage(
    *,
    stage: str,
    conversation_id: Optional[str] = None,
    workspace_id: Optional[str] = None,
    project_id: Optional[str] = None,
    tool_name: Optional[str] = None,
) -> Iterator[Dict[str, Any]]:
    """Measure stage duration and automatically emit start/completion/error structured logs."""
    t0 = time.perf_counter()
    ctx: Dict[str, Any] = {"stage": stage, "status": "ok"}
    try:
        yield ctx
        dur = (time.perf_counter() - t0) * 1000.0
        log_agent_event(
            stage=stage,
            status=ctx.get("status", "ok"),
            conversation_id=conversation_id,
            workspace_id=workspace_id,
            project_id=project_id,
            tool_name=tool_name,
            duration_ms=dur,
            error_category=ctx.get("error_category"),
            extra=ctx.get("extra"),
        )
    except Exception as exc:
        dur = (time.perf_counter() - t0) * 1000.0
        log_agent_event(
            stage=stage,
            status="error",
            conversation_id=conversation_id,
            workspace_id=workspace_id,
            project_id=project_id,
            tool_name=tool_name,
            duration_ms=dur,
            error_category=type(exc).__name__,
        )
        raise
