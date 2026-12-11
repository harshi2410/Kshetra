"""
Phase 2 Read-Only Customer Intelligence Tools for Kshetra Agent.

Tools:
1. `search_customers`
2. `get_customer_details`
3. `get_customer_bookings`
4. `get_customer_payment_history`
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
    run_authorized_tool,
)
from app.services.erp_intelligence_service import erp_intelligence_service_instance


class SearchCustomersInput(BaseModel):
    query: Optional[str] = Field(
        default=None,
        description="Optional customer name, city, plot number, email, phone digits, or ID.",
    )
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional project UUID or name to filter customers by authorized project.",
    )
    payment_status_filter: Optional[str] = Field(
        default=None,
        description="Optional payment status filter such as PENDING, PAID, COMPLETED, or PARTIAL.",
    )
    limit: int = Field(default=20, ge=1, le=50, description="Maximum customers per page (1-50).")
    offset: int = Field(default=0, ge=0, description="Zero-based pagination offset.")


class GetCustomerDetailsInput(BaseModel):
    customer_identifier: str = Field(
        ...,
        min_length=1,
        description="Customer ID or full/partial customer name (e.g. 'Priya Mehta' or 'cust_002').",
    )
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional project UUID or name to scope/disambiguate customer lookup.",
    )


class GetCustomerBookingsInput(BaseModel):
    customer_identifier: str = Field(
        ...,
        min_length=1,
        description="Customer ID or name whose plot bookings and assignments should be retrieved.",
    )
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional project UUID or name filter.",
    )
    include_cancelled: bool = Field(
        default=True,
        description="Whether to include cancelled bookings (labelled CANCELLED separately from active bookings).",
    )


class GetCustomerPaymentHistoryInput(BaseModel):
    customer_identifier: str = Field(
        ...,
        min_length=1,
        description="Customer ID or name whose payment ledger should be retrieved.",
    )
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional project UUID or name filter.",
    )
    status_filter: Optional[str] = Field(
        default=None,
        description="Optional payment status filter: COMPLETED, PENDING, OVERDUE, CANCELLED, FAILED, REVERSED.",
    )
    limit: int = Field(default=25, ge=1, le=100, description="Maximum payment records per page (1-100).")
    offset: int = Field(default=0, ge=0, description="Zero-based pagination offset.")


def build_customer_tools(
    db: Session,
    auth_context: TrustedAuthContext,
    collected_artifacts: Optional[Dict[str, Any]] = None,
    db_lock: Optional[threading.RLock] = None,
) -> List[BaseTool]:
    artifacts = init_artifact_bucket(collected_artifacts)
    lock = db_lock or threading.RLock()

    @tool(args_schema=SearchCustomersInput)
    def search_customers(
        query: Optional[str] = None,
        project_identifier: Optional[str] = None,
        payment_status_filter: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> str:
        """
        Search authorized Kshetra customers (combining CRM customers and plot booking buyers)
        by name, plot, city, project, or payment status. Supports pagination.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.search_customers(
                db=db,
                authorized_ids=authorized_ids,
                query=query,
                project_identifier=project_identifier,
                payment_status_filter=payment_status_filter,
                limit=limit,
                offset=offset,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "customers", res.get("customers"))
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="search_customers", fn=_run
        )

    @tool(args_schema=GetCustomerDetailsInput)
    def get_customer_details(
        customer_identifier: str,
        project_identifier: Optional[str] = None,
    ) -> str:
        """
        Retrieve detailed profile, authorized projects, assigned plots, masked KYC status,
        and reconciled paid/pending/overdue totals for a single customer.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_customer_details(
                db=db,
                authorized_ids=authorized_ids,
                customer_identifier=customer_identifier,
                project_identifier=project_identifier,
            )
            if res.get("customer"):
                record_unique_items(artifacts, "customers", [res["customer"]])
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="get_customer_details", fn=_run
        )

    @tool(args_schema=GetCustomerBookingsInput)
    def get_customer_bookings(
        customer_identifier: str,
        project_identifier: Optional[str] = None,
        include_cancelled: bool = True,
    ) -> str:
        """
        Retrieve all plot bookings and plot assignments for a customer across authorized projects,
        including plot area, status, booking value, paid amount, and remaining balance.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_customer_bookings(
                db=db,
                authorized_ids=authorized_ids,
                customer_identifier=customer_identifier,
                project_identifier=project_identifier,
                include_cancelled=include_cancelled,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "bookings", res.get("bookings"), id_field="bookingId")
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="get_customer_bookings", fn=_run
        )

    @tool(args_schema=GetCustomerPaymentHistoryInput)
    def get_customer_payment_history(
        customer_identifier: str,
        project_identifier: Optional[str] = None,
        status_filter: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> str:
        """
        Retrieve a customer's chronological payment records (date, amount, status, method,
        receipt, transaction reference, due date) across authorized projects.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_customer_payment_history(
                db=db,
                authorized_ids=authorized_ids,
                customer_identifier=customer_identifier,
                project_identifier=project_identifier,
                status_filter=status_filter,
                limit=limit,
                offset=offset,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "payments", res.get("payments"))
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="get_customer_payment_history", fn=_run
        )

    return [
        search_customers,
        get_customer_details,
        get_customer_bookings,
        get_customer_payment_history,
    ]
