"""
Phase 2 Read-Only Broker & Sales Intelligence Tools for Kshetra Agent.

Tools:
1. `search_brokers`
2. `get_broker_details`
3. `get_broker_performance`
4. `get_broker_customer_list`
5. `compare_broker_performance`
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool, tool
from sqlalchemy.orm import Session

from app.agent.state import TrustedAuthContext
from app.agent.tools.tool_utils import (
    init_artifact_bucket,
    record_calculation_detail,
    record_sources,
    record_unique_items,
    run_authorized_tool,
)
from app.services.erp_intelligence_service import erp_intelligence_service_instance


class SearchBrokersInput(BaseModel):
    query: Optional[str] = Field(
        default=None,
        description="Optional broker name, agency, or ID search filter.",
    )
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional authorized project UUID or name filter.",
    )
    limit: int = Field(default=20, ge=1, le=50, description="Maximum brokers per page (1-50).")
    offset: int = Field(default=0, ge=0, description="Zero-based pagination offset.")


class BrokerLookupInput(BaseModel):
    broker_identifier: str = Field(
        ...,
        min_length=1,
        description="Broker ID, name, or agency name.",
    )
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional authorized project UUID or name to scope metrics.",
    )


class BrokerCustomerListInput(BaseModel):
    broker_identifier: str = Field(
        ...,
        min_length=1,
        description="Broker ID, name, or agency name.",
    )
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional authorized project UUID or name filter.",
    )
    limit: int = Field(default=25, ge=1, le=100, description="Maximum customers per page (1-100).")
    offset: int = Field(default=0, ge=0, description="Zero-based pagination offset.")


class CompareBrokerPerformanceInput(BaseModel):
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional authorized project UUID or name. Omit to compare across all authorized projects.",
    )
    sort_by: str = Field(
        default="collectedAmountInr",
        description="Sort metric: collectedAmountInr, bookingValueInr, referredCustomersCount, activeBookingsOrDealsCount, outstandingAmountInr.",
    )
    limit: int = Field(default=10, ge=1, le=50, description="Maximum brokers to return (1-50).")


def build_broker_tools(
    db: Session,
    auth_context: TrustedAuthContext,
    collected_artifacts: Optional[Dict[str, Any]] = None,
    db_lock: Optional[threading.RLock] = None,
) -> List[BaseTool]:
    artifacts = init_artifact_bucket(collected_artifacts)
    lock = db_lock or threading.RLock()

    @tool(args_schema=SearchBrokersInput)
    def search_brokers(
        query: Optional[str] = None,
        project_identifier: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> str:
        """
        Search registered brokers / channel partners and summarize their performance strictly
        within authorized workspace projects.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.search_brokers(
                db=db,
                authorized_ids=authorized_ids,
                query=query,
                project_identifier=project_identifier,
                limit=limit,
                offset=offset,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "brokers", res.get("brokers"))
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="search_brokers", fn=_run
        )

    @tool(args_schema=BrokerLookupInput)
    def get_broker_details(
        broker_identifier: str,
        project_identifier: Optional[str] = None,
    ) -> str:
        """
        Retrieve broker profile (agency, phone, commission rate) and authorized project footprint.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_broker_details(
                db=db,
                authorized_ids=authorized_ids,
                broker_identifier=broker_identifier,
                project_identifier=project_identifier,
            )
            if res.get("broker"):
                record_unique_items(artifacts, "brokers", [res["broker"]])
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="get_broker_details", fn=_run
        )

    @tool(args_schema=BrokerLookupInput)
    def get_broker_performance(
        broker_identifier: str,
        project_identifier: Optional[str] = None,
    ) -> str:
        """
        Compute broker sales & collection performance within authorized projects, clearly separating
        referredCustomersCount, activeBookingsOrDealsCount, bookingValueInr, collectedAmountInr,
        outstandingAmountInr, and estimated commission.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_broker_performance(
                db=db,
                authorized_ids=authorized_ids,
                broker_identifier=broker_identifier,
                project_identifier=project_identifier,
            )
            if res.get("performance"):
                record_unique_items(artifacts, "brokers", [res["performance"]])
                record_calculation_detail(artifacts, res.get("calculationDetails"))
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="get_broker_performance", fn=_run
        )

    @tool(args_schema=BrokerCustomerListInput)
    def get_broker_customer_list(
        broker_identifier: str,
        project_identifier: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> str:
        """
        List authorized customers referred by a given broker, optionally filtered to one project.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_broker_customer_list(
                db=db,
                authorized_ids=authorized_ids,
                broker_identifier=broker_identifier,
                project_identifier=project_identifier,
                limit=limit,
                offset=offset,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "customers", res.get("customers"))
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="get_broker_customer_list", fn=_run
        )

    @tool(args_schema=CompareBrokerPerformanceInput)
    def compare_broker_performance(
        project_identifier: Optional[str] = None,
        sort_by: str = "collectedAmountInr",
        limit: int = 10,
    ) -> str:
        """
        Rank and compare brokers within a project or across all authorized projects by actual
        collected amount, booking value, referred customers, or deals.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.compare_broker_performance(
                db=db,
                authorized_ids=authorized_ids,
                project_identifier=project_identifier,
                sort_by=sort_by,
                limit=limit,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "brokers", res.get("brokers"))
                record_calculation_detail(artifacts, res.get("calculationDetails"))
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="compare_broker_performance", fn=_run
        )

    return [
        search_brokers,
        get_broker_details,
        get_broker_performance,
        get_broker_customer_list,
        compare_broker_performance,
    ]
