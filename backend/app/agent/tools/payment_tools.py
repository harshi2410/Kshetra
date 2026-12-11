"""
Phase 2 Read-Only Payment & Financial Collection Tools for Kshetra Agent.

Tools:
1. `get_booking_payment_summary`
2. `search_pending_payments`
3. `get_project_collection_summary`
4. `get_payment_details`
5. `compare_project_collections`
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, model_validator
from langchain_core.tools import BaseTool, tool
from sqlalchemy.orm import Session

from app.agent.state import TrustedAuthContext
from app.agent.tools.tool_utils import (
    init_artifact_bucket,
    record_calculation_detail,
    record_sources,
    record_unique_items,
    record_warnings,
    run_authorized_tool,
)
from app.services.erp_intelligence_service import erp_intelligence_service_instance


class GetBookingPaymentSummaryInput(BaseModel):
    booking_id: Optional[str] = Field(
        default=None,
        description="Exact PlotBooking UUID. Provide either booking_id OR (project_identifier + plot_identifier).",
    )
    project_identifier: Optional[str] = Field(
        default=None,
        description="Project UUID or name when looking up booking by plot.",
    )
    plot_identifier: Optional[str] = Field(
        default=None,
        description="Plot number (e.g. 'P-02') or plot UUID when looking up booking by plot.",
    )

    @model_validator(mode="after")
    def validate_lookup_keys(self) -> "GetBookingPaymentSummaryInput":
        if not self.booking_id and not (self.project_identifier and self.plot_identifier):
            raise ValueError("Provide either booking_id OR both project_identifier and plot_identifier.")
        return self


class SearchPendingPaymentsInput(BaseModel):
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional project UUID or name filter.",
    )
    customer_identifier: Optional[str] = Field(
        default=None,
        description="Optional customer ID or name filter.",
    )
    overdue_only: bool = Field(
        default=False,
        description="Set True to return only payments verified as overdue in IST.",
    )
    due_before: Optional[str] = Field(
        default=None,
        description="Optional YYYY-MM-DD cutoff date to filter pending payments with due_date <= due_before.",
    )
    limit: int = Field(default=25, ge=1, le=100, description="Maximum records per page (1-100).")
    offset: int = Field(default=0, ge=0, description="Zero-based pagination offset.")


class GetProjectCollectionSummaryInput(BaseModel):
    project_identifier: str = Field(
        ...,
        min_length=1,
        description="Authorized project UUID or name.",
    )
    period: Optional[str] = Field(
        default=None,
        description="Optional relative period: this_month, last_month, last_30_days, this_year, this_fy.",
    )
    start_date: Optional[str] = Field(
        default=None,
        description="Optional inclusive start date (YYYY-MM-DD, IST).",
    )
    end_date: Optional[str] = Field(
        default=None,
        description="Optional inclusive end date (YYYY-MM-DD, IST).",
    )


class GetPaymentDetailsInput(BaseModel):
    payment_identifier: str = Field(
        ...,
        min_length=1,
        description="Payment ID (e.g. 'pay_001'), receipt number, or transaction reference.",
    )


class CompareProjectCollectionsInput(BaseModel):
    project_identifiers: Optional[List[str]] = Field(
        default=None,
        description="Optional list of authorized project names/IDs to compare. Omit to compare all authorized projects.",
    )
    period: Optional[str] = Field(
        default=None,
        description="Optional relative period: this_month, last_month, last_30_days, this_year, this_fy.",
    )
    start_date: Optional[str] = Field(default=None, description="Optional inclusive start date (YYYY-MM-DD, IST).")
    end_date: Optional[str] = Field(default=None, description="Optional inclusive end date (YYYY-MM-DD, IST).")


def build_payment_tools(
    db: Session,
    auth_context: TrustedAuthContext,
    collected_artifacts: Optional[Dict[str, Any]] = None,
    db_lock: Optional[threading.RLock] = None,
) -> List[BaseTool]:
    artifacts = init_artifact_bucket(collected_artifacts)
    lock = db_lock or threading.RLock()

    @tool(args_schema=GetBookingPaymentSummaryInput)
    def get_booking_payment_summary(
        booking_id: Optional[str] = None,
        project_identifier: Optional[str] = None,
        plot_identifier: Optional[str] = None,
    ) -> str:
        """
        Compute reconciled financial summary for a plot booking: booking value, successful payments,
        pending balance, overdue amount (when due dates exist), completion percentage, and excluded
        refunded/cancelled/failed transactions without double-counting.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_booking_payment_summary(
                db=db,
                authorized_ids=authorized_ids,
                booking_id=booking_id,
                project_identifier=project_identifier,
                plot_identifier=plot_identifier,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "bookings", [res], id_field="bookingId")
                record_unique_items(artifacts, "payments", res.get("transactions"))
                record_warnings(artifacts, res.get("warnings"))
                record_calculation_detail(artifacts, res.get("calculationDetails"))
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="get_booking_payment_summary", fn=_run
        )

    @tool(args_schema=SearchPendingPaymentsInput)
    def search_pending_payments(
        project_identifier: Optional[str] = None,
        customer_identifier: Optional[str] = None,
        overdue_only: bool = False,
        due_before: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> str:
        """
        Search pending or overdue payment installments and outstanding booking balances across
        authorized projects, optionally filtered by project, customer, overdue flag, or due date.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.search_pending_payments(
                db=db,
                authorized_ids=authorized_ids,
                project_identifier=project_identifier,
                customer_identifier=customer_identifier,
                overdue_only=overdue_only,
                due_before=due_before,
                limit=limit,
                offset=offset,
            )
            if not res.get("error"):
                record_unique_items(artifacts, "payments", res.get("pendingPayments"))
                record_sources(artifacts, res.get("sources"))
                if res.get("totalPendingAmountInr") is not None:
                    artifacts["metrics"]["totalPendingMatchingInr"] = res["totalPendingAmountInr"]
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="search_pending_payments", fn=_run
        )

    @tool(args_schema=GetProjectCollectionSummaryInput)
    def get_project_collection_summary(
        project_identifier: str,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> str:
        """
        Compute verified financial collections, booking value, pending balance, overdue amount
        (when determinable), refunded/cancelled exclusions, and transaction count for a project,
        optionally filtered to a relative period (e.g. 'last_month', 'this_month') or date range in IST.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_project_collection_summary(
                db=db,
                authorized_ids=authorized_ids,
                project_identifier=project_identifier,
                period=period,
                start_date=start_date,
                end_date=end_date,
            )
            if not res.get("error"):
                artifacts["metrics"][f"collection:{res['projectId']}"] = {
                    "projectName": res["projectName"],
                    "totalValidCollectionInr": res.get("totalValidCollectionInr"),
                    "pendingAmountInr": res.get("pendingAmountInr"),
                    "overdueAmountInr": res.get("overdueAmountInr"),
                    "totalBookingValueInr": res.get("totalBookingValueInr"),
                    "validTransactionCount": res.get("validTransactionCount"),
                    "dateRangeApplied": res.get("dateRangeApplied"),
                }
                record_warnings(artifacts, res.get("warnings"))
                record_calculation_detail(artifacts, res.get("calculationDetails"))
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="get_project_collection_summary", fn=_run
        )

    @tool(args_schema=GetPaymentDetailsInput)
    def get_payment_details(payment_identifier: str) -> str:
        """
        Retrieve a single payment transaction by payment ID, receipt number, or transaction reference
        after verifying workspace/project authorization.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.get_payment_details(
                db=db,
                authorized_ids=authorized_ids,
                payment_identifier=payment_identifier,
            )
            if res.get("payment"):
                record_unique_items(artifacts, "payments", [res["payment"]])
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="get_payment_details", fn=_run
        )

    @tool(args_schema=CompareProjectCollectionsInput)
    def compare_project_collections(
        project_identifiers: Optional[List[str]] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> str:
        """
        Compare valid collections, pending amounts, and transaction counts across multiple authorized
        projects (or all authorized projects) using identical verified calculation rules.
        """
        def _run(authorized_ids):
            res = erp_intelligence_service_instance.compare_project_collections(
                db=db,
                authorized_ids=authorized_ids,
                project_identifiers=project_identifiers,
                period=period,
                start_date=start_date,
                end_date=end_date,
            )
            if not res.get("error"):
                artifacts["metrics"]["projectCollectionComparison"] = {
                    "totalCollectedAcrossProjectsInr": res.get("totalCollectedAcrossProjectsInr"),
                    "totalPendingAcrossProjectsInr": res.get("totalPendingAcrossProjectsInr"),
                    "dateRangeApplied": res.get("dateRangeApplied"),
                    "projectCount": res.get("count"),
                }
                for p in res.get("projects") or []:
                    record_warnings(artifacts, p.get("warnings"))
                record_sources(artifacts, res.get("sources"))
            return res

        return run_authorized_tool(
            db=db, db_lock=lock, auth_context=auth_context, tool_name="compare_project_collections", fn=_run
        )

    return [
        get_booking_payment_summary,
        search_pending_payments,
        get_project_collection_summary,
        get_payment_details,
        compare_project_collections,
    ]
