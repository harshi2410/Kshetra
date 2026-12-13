"""
Shared Execution, Authorization, and Artifact-Collection Utilities for Phase 2 Tools.

All Phase 2 tools enforce workspace authorization via `app.core.auth.get_authorized_project_ids`
before querying any ERP table and serialize shared SQLAlchemy Session access via `db_lock`.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set
from sqlalchemy.orm import Session

import app.core.auth as auth_module
from app.agent.state import TrustedAuthContext
from app.core.auth import AuthorizationError
from app.core.observability import log_agent_event, sanitize_public_error

logger = logging.getLogger(__name__)


def init_artifact_bucket(collected_artifacts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    bucket = collected_artifacts if collected_artifacts is not None else {}
    for key in (
        "projects",
        "plots",
        "customers",
        "bookings",
        "payments",
        "brokers",
        "documents",
        "sources",
        "warnings",
        "calculationDetails",
    ):
        bucket.setdefault(key, [])
    bucket.setdefault("metrics", {})
    bucket.setdefault("landPlanJob", None)
    bucket.setdefault("generatedLayout", None)
    return bucket


def record_sources(artifacts: Dict[str, Any], sources: Optional[List[Dict[str, Any]]]) -> None:
    if not sources:
        return
    existing = {
        (s.get("type"), str(s.get("id") or ""), str(s.get("plotNumber") or s.get("plotNo") or ""))
        for s in artifacts["sources"]
    }
    for src in sources:
        sig = (src.get("type"), str(src.get("id") or ""), str(src.get("plotNumber") or src.get("plotNo") or ""))
        if sig not in existing:
            artifacts["sources"].append(src)
            existing.add(sig)


def record_unique_items(artifacts: Dict[str, Any], key: str, items: Optional[List[Dict[str, Any]]], id_field: str = "id") -> None:
    if not items:
        return
    existing_ids = {str(x.get(id_field)) for x in artifacts[key] if x.get(id_field) is not None}
    for item in items:
        item_id = item.get(id_field)
        if item_id is None or str(item_id) not in existing_ids:
            artifacts[key].append(item)
            if item_id is not None:
                existing_ids.add(str(item_id))


def record_warnings(artifacts: Dict[str, Any], warnings: Optional[List[str]]) -> None:
    if not warnings:
        return
    for w in warnings:
        if w and w not in artifacts["warnings"]:
            artifacts["warnings"].append(w)


def record_calculation_detail(artifacts: Dict[str, Any], detail: Optional[Dict[str, Any]]) -> None:
    if not detail:
        return
    if detail not in artifacts["calculationDetails"]:
        artifacts["calculationDetails"].append(detail)


def run_authorized_tool(
    *,
    db: Session,
    db_lock: threading.RLock,
    auth_context: TrustedAuthContext,
    tool_name: str,
    fn: Callable[[Set[str]], Dict[str, Any]],
) -> str:
    """
    Execute a read-only ERP tool inside `db_lock` after verifying `get_authorized_project_ids`.
    Never catches ValidationError (let Pydantic surface invalid args cleanly when invoked directly)
    and fails closed on AuthorizationError or unexpected DB errors.
    """
    t0 = time.perf_counter()
    try:
        with db_lock:
            authorized_ids = set(auth_module.get_authorized_project_ids(db, auth_context))
            result = fn(authorized_ids)
        dur = (time.perf_counter() - t0) * 1000.0
        err_code = result.get("error") if isinstance(result, dict) else None
        log_agent_event(
            stage="tool_executed",
            status="error" if err_code else "ok",
            tool_name=tool_name,
            duration_ms=dur,
            error_category=str(err_code) if err_code else None,
        )
        return json.dumps(result, default=str)
    except AuthorizationError as exc:
        dur = (time.perf_counter() - t0) * 1000.0
        log_agent_event(
            stage="tool_executed",
            status="denied",
            tool_name=tool_name,
            duration_ms=dur,
            error_category="UNAUTHORIZED",
        )
        return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})
    except Exception as exc:
        dur = (time.perf_counter() - t0) * 1000.0
        logger.exception("Error in Phase 2 tool '%s'", tool_name)
        log_agent_event(
            stage="tool_executed",
            status="error",
            tool_name=tool_name,
            duration_ms=dur,
            error_category=type(exc).__name__,
        )
        return json.dumps({"error": "TOOL_EXECUTION_ERROR", "message": sanitize_public_error(exc)})
