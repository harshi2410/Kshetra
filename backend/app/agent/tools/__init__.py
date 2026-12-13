"""Kshetra Intelligence Agent read-only ERP database tools package."""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional
from langchain_core.tools import BaseTool
from sqlalchemy.orm import Session

from app.agent.state import TrustedAuthContext
from .broker_tools import build_broker_tools
from .cross_entity_tools import build_cross_entity_tools
from .customer_tools import build_customer_tools
from .document_tools import build_document_tools
from .payment_tools import build_payment_tools
from .project_plot_tools import build_project_plot_tools
from .land_plan_tools import build_land_plan_tools
from .layout_tools import build_layout_tools
from .tool_utils import init_artifact_bucket


def build_all_erp_tools(
    db: Session,
    auth_context: TrustedAuthContext,
    collected_artifacts: Optional[Dict[str, Any]] = None,
    conversation_id: Optional[str] = None,
) -> List[BaseTool]:
    """
    Build the complete Phase 1 + Phase 2 + Phase 4 + Phase 5 authorized tool suite
    sharing a single request-scoped Session lock and artifact collector.
    """
    artifacts = init_artifact_bucket(collected_artifacts)
    shared_lock = threading.RLock()
    return [
        *build_project_plot_tools(db=db, auth_context=auth_context, collected_artifacts=artifacts, db_lock=shared_lock),
        *build_customer_tools(db=db, auth_context=auth_context, collected_artifacts=artifacts, db_lock=shared_lock),
        *build_payment_tools(db=db, auth_context=auth_context, collected_artifacts=artifacts, db_lock=shared_lock),
        *build_broker_tools(db=db, auth_context=auth_context, collected_artifacts=artifacts, db_lock=shared_lock),
        *build_document_tools(db=db, auth_context=auth_context, collected_artifacts=artifacts, db_lock=shared_lock),
        *build_cross_entity_tools(db=db, auth_context=auth_context, collected_artifacts=artifacts, db_lock=shared_lock),
        *build_land_plan_tools(db=db, auth_context=auth_context, collected_artifacts=artifacts, db_lock=shared_lock),
        *build_layout_tools(
            db=db,
            auth_context=auth_context,
            collected_artifacts=artifacts,
            db_lock=shared_lock,
            conversation_id=conversation_id,
        ),
    ]


__all__ = [
    "build_all_erp_tools",
    "build_project_plot_tools",
    "build_customer_tools",
    "build_payment_tools",
    "build_broker_tools",
    "build_document_tools",
    "build_cross_entity_tools",
    "build_land_plan_tools",
    "build_layout_tools",
]
