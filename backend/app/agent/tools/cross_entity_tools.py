"""
Phase 2 Cross-Entity ERP Intelligence Tools for Kshetra Agent.

Tools:
1. `get_customers_with_pending_payments`
2. `get_plots_with_booking_and_payment_status`
3. `get_project_collection_by_broker`
4. `get_customers_with_incomplete_kyc_or_agreement`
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
    record_sources,
    record_unique_items,
    record_warnings,
    run_authorized_tool,
)
from app.services.erp_intelligence_service import erp_intelligence_service_instance


class CustomersPendingPaymentsInput(BaseModel):
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional authorized project UUID or name. Omit to check across all authorized projects.",
    )
    overdue_only: bool = Field(
        default=False,
        description="Set True to restrict to customers with verified overdue installments.",
    )
    sort_order: str = Field(
        default="desc",
        description="Sort by pendingAmountInr: 'desc' (highest pending first) or 'asc'.",
    )
    limit: int = Field(default=25, ge=1, le=100, description="Maximum customers per page (1-100).")
    offset: int = Field(default=0, ge=0, description="Zero-based pagination offset.")


class PlotsWithBookingPaymentInput(BaseModel):
    project_identifier: str = Field(
        ...,
        min_length=1,
        description="Authorized project UUID or name.",
    )
    incomplete_payment_only: bool = Field(
        default=False,
        description="Set True to return only booked/sold/reserved plots with remaining pending balance > 0.",
    )
    status_filter: Optional[str] = Field(
        default=None,
        description="Optional plot status filter: AVAILABLE, BOOKED, SOLD, RESERVED, BLOCKED, or COMMITTED.",
    )
    limit: int = Field(default=25, ge=1, le=100, description="Maximum plots per page (1-100).")
    offset: int = Field(default=0, ge=0, description="Zero-based pagination offset.")


class ProjectCollectionByBrokerInput(BaseModel):
    project_identifier: str = Field(
        ...,
        min_length=1,
        description="Authorized project UUID or name.",
    )


class IncompleteKycCustomersInput(BaseModel):
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional authorized project UUID or name.",
    )
    limit: int = Field(default=25, ge=1, le=100, description="Maximum customers to return (1-100).")


def build_cross_entity_tools(
    db: Session,
    auth_context: TrustedAuthContext,
    collected_artifacts: Optional[Dict[str, Any]] = None,
    db_lock: Optional[threading.RLock] = None,
) -> List[BaseTool]:
    artifacts = init_artifact_bucket(collected_artifacts)
    lock = db_lock or threading.RLock()

    @tool(args_schema=CustomersPendingPaymentsInput)
    def get_customers_with_pending_payments(
        project_identifier: Optional[str] = None,
        overdue_only: bool = False,
        sort_order: str = "desc",
        limit: int = 25,
        offset: int = 0,
    ) -> str:
        """
        Combine authorized project, customer, booking, and payment data to list customers
        with pending (or overdue) balances, sorted by pending amount.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_customers_with_pending_payments(
                db=db,
                authorized_ids=authorized_ids,
                project_identifier=project_identifier,
                overdue_only=overdue_only,
                sort_order=sort_order,
                limit=limit,
                offset=offset,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "customers", res.get("customers"))
                record_sources(artifacts, res.get("sources"))
                if res.get("totalPendingAmountInr") is not None:
                    artifacts["metrics"]["customersTotalPendingInr"] = res["totalPendingAmountInr"]
            return res

        return run_authorized_tool(
            db=db,
            db_lock=lock,
            auth_context=auth_context,
            tool_name="get_customers_with_pending_payments",
            fn=_run,
        )

    @tool(args_schema=PlotsWithBookingPaymentInput)
    def get_plots_with_booking_and_payment_status(
        project_identifier: str,
        incomplete_payment_only: bool = False,
        status_filter: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> str:
        """
        Join plots with active bookings and payment transactions for an authorized project.
        Ideal for answering which sold/booked plots have incomplete payments and who bought them.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_plots_with_booking_and_payment_status(
                db=db,
                authorized_ids=authorized_ids,
                project_identifier=project_identifier,
                incomplete_payment_only=incomplete_payment_only,
                status_filter=status_filter,
                limit=limit,
                offset=offset,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "plots", res.get("plots"))
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db,
            db_lock=lock,
            auth_context=auth_context,
            tool_name="get_plots_with_booking_and_payment_status",
            fn=_run,
        )

    @tool(args_schema=ProjectCollectionByBrokerInput)
    def get_project_collection_by_broker(project_identifier: str) -> str:
        """
        Break down an authorized project's collections, deals, and referred customers by broker,
        also showing direct/unattributed project collections.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_project_collection_by_broker(
                db=db,
                authorized_ids=authorized_ids,
                project_identifier=project_identifier,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "brokers", res.get("brokers"))
                record_sources(artifacts, res.get("sources"))
                artifacts["metrics"][f"collectionByBroker:{res['projectId']}"] = {
                    "projectName": res["projectName"],
                    "totalProjectCollectionInr": res.get("totalProjectCollectionInr"),
                    "brokerAttributedCollectionInr": res.get("brokerAttributedCollectionInr"),
                    "directOrUnattributedCollectionInr": res.get("directOrUnattributedCollectionInr"),
                }
            return res

        return run_authorized_tool(
            db=db,
            db_lock=lock,
            auth_context=auth_context,
            tool_name="get_project_collection_by_broker",
            fn=_run,
        )

    @tool(args_schema=IncompleteKycCustomersInput)
    def get_customers_with_incomplete_kyc_or_agreement(
        project_identifier: Optional[str] = None,
        limit: int = 25,
    ) -> str:
        """
        Identify customers with pending KYC fields (PAN/Aadhaar = PENDING) or incomplete agreement
        status within authorized projects, explicitly noting that no documents table exists in DB.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_customers_with_incomplete_kyc_or_agreement(
                db=db,
                authorized_ids=authorized_ids,
                project_identifier=project_identifier,
                limit=limit,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "customers", res.get("customers"))
                if res.get("schemaGap"):
                    record_warnings(artifacts, [res["schemaGap"]])
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db,
            db_lock=lock,
            auth_context=auth_context,
            tool_name="get_customers_with_incomplete_kyc_or_agreement",
            fn=_run,
        )

    return [
        get_customers_with_pending_payments,
        get_plots_with_booking_and_payment_status,
        get_project_collection_by_broker,
        get_customers_with_incomplete_kyc_or_agreement,
    ]
