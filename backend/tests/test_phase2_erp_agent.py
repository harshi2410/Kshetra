"""
Phase 2 Automated Test Suite for Kshetra ERP Intelligence Agent.

Covers:
A. Tool Tests (Customer, Payment, Broker, Document/KYC, Cross-Entity, Real-Schema Fail-Closed)
B. Financial Calculation & Precision Tests (Decimal, Status Exclusions, Overdue IST, Anti-Double-Counting)
C. Multi-Tool LangGraph Agent, Follow-Up Memory, Context Isolation, Loop Guards, & Error Handling
D. FastAPI Integration Tests (`/chat`, `/reset`, Auth 401/403, Phase 1 Regression)
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, List, Optional

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.graph import run_kshetra_agent
from app.agent.memory import InMemoryConversationStore
from app.agent.state import TrustedAuthContext
from app.agent.tools import build_all_erp_tools
from app.agent.tools.tool_utils import init_artifact_bucket
from app.core.auth import AuthorizationError, create_access_token
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.crm import CrmBroker, CrmCustomer, CrmPayment
from app.models.project import (
    LayoutSource,
    PlotBooking,
    Project,
    ProjectCommercial,
    ProjectLegal,
    ProjectLocation,
    ProjectPlot,
)
from app.models.user import User
from app.services.erp_intelligence_service import (
    business_today,
    erp_intelligence_service_instance,
    to_decimal,
)


class ScriptedToolCallingLLM(BaseChatModel):
    scripted_responses: List[AIMessage]
    call_history: List[List[BaseMessage]] = []

    @property
    def _llm_type(self) -> str:
        return "scripted-phase2-mock"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedToolCallingLLM":
        return self

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.call_history.append(list(messages))
        msg = self.scripted_responses.pop(0) if self.scripted_responses else AIMessage(content="Done.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


class FailingLLM(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "failing-mock"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "FailingLLM":
        return self

    def _generate(self, messages: List[BaseMessage], **kwargs: Any) -> ChatResult:
        raise RuntimeError("Simulated provider outage")


@pytest.fixture()
def isolated_db(tmp_path):
    db_file = tmp_path / "test_phase2.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSession()
    try:
        yield db, TestingSession
    finally:
        db.close()
        engine.dispose()


def _seed_erp_workspace(db):
    today_ist = business_today()
    past_due = (today_ist - timedelta(days=10)).isoformat()
    future_due = (today_ist + timedelta(days=20)).isoformat()
    last_month_dt = (today_ist.replace(day=1) - timedelta(days=5)).isoformat()
    this_month_dt = today_ist.isoformat()

    admin = User(
        id="user-p2-admin",
        email="erp@kshetra.app",
        name="ERP Admin",
        role="admin",
        auth_provider="email",
        email_verified=True,
    )
    other_user = User(
        id="user-p2-other",
        email="other@kshetra.app",
        name="Other User",
        role="admin",
        auth_provider="email",
        email_verified=True,
    )
    db.add_all([admin, other_user])

    p1 = Project(
        id="proj-gv",
        name="Green Valley",
        developer_name="Sahyadri Infra",
        project_type="Residential",
        land_classification="N.A. Residential",
        status="ACTIVE",
    )
    p2 = Project(
        id="proj-sh",
        name="Sunrise Heights",
        developer_name="Lotus Estates",
        project_type="Commercial",
        land_classification="N.A. Commercial",
        status="ACTIVE",
    )
    p_secret = Project(
        id="proj-secret",
        name="Secret Horizon",
        developer_name="External Corp",
        project_type="Residential",
        land_classification="N.A. Residential",
        status="ACTIVE",
    )
    db.add_all([p1, p2, p_secret])
    db.flush()

    db.add_all([
        ProjectLocation(id=str(uuid.uuid4()), project_id=p1.id, state="MH", district="Pune", taluka="Haveli", city_village="Wagholi", pincode="412207"),
        ProjectLocation(id=str(uuid.uuid4()), project_id=p2.id, state="MH", district="Pune", taluka="Haveli", city_village="Baner", pincode="411045"),
        ProjectLocation(id=str(uuid.uuid4()), project_id=p_secret.id, state="MH", district="Nagpur", taluka="Nagpur", city_village="Nagpur", pincode="440001"),
        ProjectCommercial(id=str(uuid.uuid4()), project_id=p1.id, gross_land_area=4.0, area_unit="Acres", base_rate_per_sqft=3000.0),
        ProjectCommercial(id=str(uuid.uuid4()), project_id=p2.id, gross_land_area=2.0, area_unit="Acres", base_rate_per_sqft=4000.0),
        ProjectLegal(id=str(uuid.uuid4()), project_id=p1.id, rera_number="P52100049281", approval_authority="PMRDA"),
        LayoutSource(
            id="layout-gv-1",
            project_id=p1.id,
            file_name="gv_master.pdf",
            file_path="/uploads/gv_master.pdf",
            file_type="PDF",
            file_size_bytes=1024,
            mime_type="application/pdf",
            upload_status="UPLOADED",
            layout_status="APPROVED",
        ),
    ])

    # Plots in Green Valley (P-01..P-04) & Sunrise Heights (C-01) & Secret (S-01)
    plots = [
        ProjectPlot(id="pl-gv-1", project_id=p1.id, plot_number="P-01", polygon_geojson="{}", calculated_area_sqft=1200, status="SOLD", base_price=2400000),
        ProjectPlot(id="pl-gv-2", project_id=p1.id, plot_number="P-02", polygon_geojson="{}", calculated_area_sqft=1500, status="BOOKED", base_price=3000000),
        ProjectPlot(id="pl-gv-3", project_id=p1.id, plot_number="P-03", polygon_geojson="{}", calculated_area_sqft=1800, status="BOOKED", base_price=4000000),
        ProjectPlot(id="pl-gv-4", project_id=p1.id, plot_number="P-04", polygon_geojson="{}", calculated_area_sqft=1200, status="AVAILABLE", base_price=2400000),
        ProjectPlot(id="pl-sh-1", project_id=p2.id, plot_number="C-01", polygon_geojson="{}", calculated_area_sqft=2000, status="BOOKED", base_price=5000000),
        ProjectPlot(id="pl-sec-1", project_id=p_secret.id, plot_number="S-01", polygon_geojson="{}", calculated_area_sqft=1500, status="SOLD", base_price=9900000),
    ]
    db.add_all(plots)

    # Brokers
    b1 = CrmBroker(id="brok-1", name="Suresh Realtors", phone="+91 98001 12345", agency="Suresh Realty", commission=2.5)
    b2 = CrmBroker(id="brok-2", name="Prime Properties", phone="+91 99887 65432", agency="Prime Group", commission=2.0)
    db.add_all([b1, b2])

    # Customers (including multi-project & cross-workspace customer, and pending KYC)
    c1 = CrmCustomer(
        id="cust-1",
        name="Rajesh Sharma",
        phone="+91 98765 43210",
        email="rajesh@example.com",
        city="Pune",
        pan="ABCDE1234F",
        aadhar="123456789012",
        project_id=p1.id,
        assigned_plots_json=json.dumps(["P-01", "S-01"]),
        plot_projects_json=json.dumps({"P-01": p1.id, "S-01": p_secret.id}),
        broker_id=b1.id,
        broker_name=b1.name,
        total_invested=2400000.0,
        status="Active",
        agreement_status="Registered Sale Deed",
        payment_status="100% Completed",
    )
    c2 = CrmCustomer(
        id="cust-2",
        name="Priya Mehta",
        phone="+91 91234 56789",
        email="priya@example.com",
        city="Pune",
        pan="PENDING",
        aadhar="987654321234",
        project_id=p1.id,
        assigned_plots_json=json.dumps(["P-02"]),
        plot_projects_json=json.dumps({"P-02": p1.id}),
        broker_id=b1.id,
        broker_name=b1.name,
        total_invested=1800000.0,
        status="Active",
        agreement_status="Token Recd & Verified",
        payment_status="PARTIAL",
    )
    c3 = CrmCustomer(
        id="cust-3",
        name="Vikram Singhania",
        phone="+91 98220 11445",
        email="vikram@example.com",
        city="Mumbai",
        pan="PENDING",
        aadhar="PENDING",
        project_id=p1.id,
        assigned_plots_json=json.dumps(["P-03"]),
        plot_projects_json=json.dumps({"P-03": p1.id}),
        broker_id=b2.id,
        broker_name=b2.name,
        total_invested=1000000.0,
        status="Active",
        agreement_status="Awaiting Signature",
        payment_status="PARTIAL",
    )
    c_sh = CrmCustomer(
        id="cust-sh",
        name="Sneha Deshmukh",
        phone="+91 94230 88712",
        city="Pune",
        pan="AADPD8871K",
        aadhar="444455556666",
        project_id=p2.id,
        assigned_plots_json=json.dumps(["C-01"]),
        plot_projects_json=json.dumps({"C-01": p2.id}),
        broker_id=b2.id,
        broker_name=b2.name,
        total_invested=2500000.0,
        status="Active",
        agreement_status="Registered Sale Deed",
        payment_status="PARTIAL",
    )
    c_secret = CrmCustomer(
        id="cust-secret",
        name="Hidden Buyer",
        phone="+91 90000 00000",
        city="Nagpur",
        pan="SECRET1234P",
        aadhar="999988887777",
        project_id=p_secret.id,
        assigned_plots_json=json.dumps(["S-01"]),
        plot_projects_json=json.dumps({"S-01": p_secret.id}),
        broker_id=b2.id,
        broker_name=b2.name,
        total_invested=9900000.0,
        status="Active",
    )
    db.add_all([c1, c2, c3, c_sh, c_secret])

    # Bookings (including a CANCELLED booking on P-04 that must not count as active)
    bk1 = PlotBooking(
        id="bk-gv-1", project_id=p1.id, plot_id="pl-gv-1",
        customer_name="Rajesh Sharma", customer_phone="+91 98765 43210",
        total_amount=2400000, booking_amount=2400000, paid_amount=2400000, remaining_amount=0,
        payment_status="PAID", payment_method="RTGS", booking_status="BOOKED",
    )
    bk2 = PlotBooking(
        id="bk-gv-2", project_id=p1.id, plot_id="pl-gv-2",
        customer_name="Priya Mehta", customer_phone="+91 91234 56789",
        total_amount=3000000, booking_amount=1800000, paid_amount=1800000, remaining_amount=1200000,
        payment_status="PARTIAL", payment_method="RTGS", booking_status="BOOKED",
    )
    bk3 = PlotBooking(
        id="bk-gv-3", project_id=p1.id, plot_id="pl-gv-3",
        customer_name="Vikram Singhania", customer_phone="+91 98220 11445",
        total_amount=4000000, booking_amount=1000000, paid_amount=1000000, remaining_amount=3000000,
        payment_status="PARTIAL", payment_method="UPI", booking_status="BOOKED",
    )
    bk_cancelled = PlotBooking(
        id="bk-gv-cancelled", project_id=p1.id, plot_id="pl-gv-4",
        customer_name="Cancelled Buyer", customer_phone="+91 99999 00000",
        total_amount=2400000, booking_amount=200000, paid_amount=0, remaining_amount=2400000,
        payment_status="PENDING", payment_method="UPI", booking_status="CANCELLED",
    )
    bk_sh = PlotBooking(
        id="bk-sh-1", project_id=p2.id, plot_id="pl-sh-1",
        customer_name="Sneha Deshmukh", customer_phone="+91 94230 88712",
        total_amount=5000000, booking_amount=2500000, paid_amount=2500000, remaining_amount=2500000,
        payment_status="PARTIAL", payment_method="RTGS", booking_status="BOOKED",
    )
    db.add_all([bk1, bk2, bk3, bk_cancelled, bk_sh])

    # Payments (Completed, Overdue, Future Pending, Cancelled, Refunded, Failed, Secret)
    pays = [
        # Rajesh Sharma P-01: 24L completed (same as bk1.paid_amount -> must NOT double count!)
        CrmPayment(
            id="pay-1", customer_id=c1.id, customer_name=c1.name, project_id=p1.id, plot_id="pl-gv-1", plot_no="P-01",
            amount=2400000.0, status="Completed", paid_date=last_month_dt, due_date=last_month_dt,
            receipt="REC-001", transaction_ref="TXN-001", broker_id=b1.id, broker_name=b1.name, auto_from_plot_sale=True,
        ),
        # Priya Mehta P-02: 18L completed + 12L overdue installment
        CrmPayment(
            id="pay-2", customer_id=c2.id, customer_name=c2.name, project_id=p1.id, plot_id="pl-gv-2", plot_no="P-02",
            amount=1800000.0, status="Completed", paid_date=this_month_dt, due_date=last_month_dt,
            receipt="REC-002", transaction_ref="TXN-002", broker_id=b1.id, broker_name=b1.name,
        ),
        CrmPayment(
            id="pay-3", customer_id=c2.id, customer_name=c2.name, project_id=p1.id, plot_id="pl-gv-2", plot_no="P-02",
            amount=1200000.0, status="Pending", paid_date=None, due_date=past_due,
            receipt="REC-003", broker_id=b1.id, broker_name=b1.name,
        ),
        # Vikram Singhania P-03: 10L completed + 15L future pending + 5L refunded + 2L failed + 3L cancelled
        CrmPayment(
            id="pay-4", customer_id=c3.id, customer_name=c3.name, project_id=p1.id, plot_id="pl-gv-3", plot_no="P-03",
            amount=1000000.0, status="Completed", paid_date=this_month_dt, due_date=this_month_dt,
            receipt="REC-004", transaction_ref="TXN-004", broker_id=b2.id, broker_name=b2.name,
        ),
        CrmPayment(
            id="pay-5", customer_id=c3.id, customer_name=c3.name, project_id=p1.id, plot_id="pl-gv-3", plot_no="P-03",
            amount=1500000.0, status="Pending", paid_date=None, due_date=future_due,
            receipt="REC-005", broker_id=b2.id, broker_name=b2.name,
        ),
        CrmPayment(
            id="pay-6-refund", customer_id=c3.id, customer_name=c3.name, project_id=p1.id, plot_id="pl-gv-3", plot_no="P-03",
            amount=500000.0, status="Refunded", paid_date=this_month_dt, receipt="REC-006", broker_id=b2.id, broker_name=b2.name,
        ),
        CrmPayment(
            id="pay-7-failed", customer_id=c3.id, customer_name=c3.name, project_id=p1.id, plot_id="pl-gv-3", plot_no="P-03",
            amount=200000.0, status="Failed", receipt="REC-007", broker_id=b2.id, broker_name=b2.name,
        ),
        CrmPayment(
            id="pay-8-cancel", customer_id=c3.id, customer_name=c3.name, project_id=p1.id, plot_id="pl-gv-3", plot_no="P-03",
            amount=300000.0, status="Cancelled", receipt="REC-008", broker_id=b2.id, broker_name=b2.name,
        ),
        # Sneha Deshmukh Sunrise Heights C-01: 25L completed
        CrmPayment(
            id="pay-sh-1", customer_id=c_sh.id, customer_name=c_sh.name, project_id=p2.id, plot_id="pl-sh-1", plot_no="C-01",
            amount=2500000.0, status="Completed", paid_date=this_month_dt, receipt="REC-SH-1",
            transaction_ref="TXN-SH-1", broker_id=b2.id, broker_name=b2.name,
        ),
        # Secret project payment (must NEVER appear in authorized queries)
        CrmPayment(
            id="pay-secret-1", customer_id=c_secret.id, customer_name=c_secret.name, project_id=p_secret.id, plot_id="pl-sec-1", plot_no="S-01",
            amount=9900000.0, status="Completed", paid_date=this_month_dt, receipt="REC-SEC-1",
            broker_id=b2.id, broker_name=b2.name,
        ),
    ]
    db.add_all(pays)
    db.commit()
    return admin, other_user, p1, p2, p_secret


def _admin_ctx() -> TrustedAuthContext:
    return TrustedAuthContext(user_id="user-p2-admin", email="erp@kshetra.app", role="admin", permissions=[])


def _allow_projects(monkeypatch, allowed_ids):
    def _mock_auth(db, auth_context, project_id=None):
        if auth_context.user_id != "user-p2-admin":
            raise AuthorizationError("Access denied: user has no verified workspace membership.")
        return list(allowed_ids)

    monkeypatch.setattr("app.core.auth.get_authorized_project_ids", _mock_auth)
    monkeypatch.setattr("app.agent.tools.project_plot_tools.get_authorized_project_ids", _mock_auth)


def _all_tools_map(db, auth_ctx: TrustedAuthContext):
    artifacts = init_artifact_bucket()
    tools = build_all_erp_tools(db, auth_ctx, collected_artifacts=artifacts)
    return {t.name: t for t in tools}, artifacts


# ─────────────────── A. Real-Schema Fail-Closed & Tool Tests ───────────────────

def test_phase2_real_schema_fail_closed_denies_all_erp_tools(isolated_db):
    db, _ = isolated_db
    _seed_erp_workspace(db)
    tools, artifacts = _all_tools_map(db, _admin_ctx())

    sample_calls = [
        ("search_customers", {}),
        ("get_customer_details", {"customer_identifier": "Rajesh Sharma"}),
        ("get_customer_bookings", {"customer_identifier": "Rajesh Sharma"}),
        ("get_customer_payment_history", {"customer_identifier": "Rajesh Sharma"}),
        ("get_booking_payment_summary", {"booking_id": "bk-gv-2"}),
        ("search_pending_payments", {}),
        ("get_project_collection_summary", {"project_identifier": "Green Valley"}),
        ("get_payment_details", {"payment_identifier": "pay-1"}),
        ("compare_project_collections", {}),
        ("search_brokers", {}),
        ("get_broker_details", {"broker_identifier": "Suresh Realtors"}),
        ("get_broker_performance", {"broker_identifier": "Suresh Realtors"}),
        ("get_broker_customer_list", {"broker_identifier": "Suresh Realtors"}),
        ("compare_broker_performance", {}),
        ("get_customer_documents", {"customer_identifier": "Rajesh Sharma"}),
        ("get_project_legal_and_layout_docs", {"project_identifier": "Green Valley"}),
        ("get_customers_with_pending_payments", {}),
        ("get_plots_with_booking_and_payment_status", {"project_identifier": "Green Valley"}),
        ("get_project_collection_by_broker", {"project_identifier": "Green Valley"}),
        ("get_customers_with_incomplete_kyc_or_agreement", {}),
    ]
    for name, args in sample_calls:
        out = json.loads(tools[name].invoke(args))
        assert out["error"] == "UNAUTHORIZED", f"{name} failed to fail closed"
        assert "workspaces" in out["message"].lower()

    assert artifacts["customers"] == []
    assert artifacts["payments"] == []
    assert artifacts["brokers"] == []


def test_customer_tools_scoping_pii_masking_and_pagination(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_erp_workspace(db)
    _allow_projects(monkeypatch, ["proj-gv", "proj-sh"])
    tools, artifacts = _all_tools_map(db, _admin_ctx())

    # Search all authorized customers with pagination
    page1 = json.loads(tools["search_customers"].invoke({"limit": 2, "offset": 0}))
    assert page1["totalMatching"] == 4  # cust-secret excluded
    assert page1["count"] == 2
    assert page1["hasMore"] is True
    names_all = {c["name"] for c in json.loads(tools["search_customers"].invoke({"limit": 10}))["customers"]}
    assert "Hidden Buyer" not in names_all

    # Multi-project customer (cust-1 has P-01 in proj-gv AND S-01 in proj-secret): S-01 must be hidden!
    det = json.loads(tools["get_customer_details"].invoke({"customer_identifier": "Rajesh Sharma"}))
    cust = det["customer"]
    assert cust["assignedPlots"] == ["P-01"]
    assert cust["kyc"]["panMasked"] != "ABCDE1234F"
    assert cust["kyc"]["aadharMasked"] == "XXXX-XXXX-9012"

    # Bookings & Payment history
    bks = json.loads(tools["get_customer_bookings"].invoke({"customer_identifier": "Priya Mehta"}))
    assert bks["count"] == 1
    assert bks["bookings"][0]["plotNumber"] == "P-02"
    assert bks["bookings"][0]["remainingAmountInr"] == 1200000.0

    hist = json.loads(tools["get_customer_payment_history"].invoke({"customer_identifier": "Vikram Singhania"}))
    assert hist["totalMatching"] == 5
    assert hist["summary"]["completedTransactionsInr"] == 1000000.0
    assert hist["summary"]["pendingTransactionsInr"] == 1500000.0
    assert hist["summary"]["refundedOrReversedInr"] == 500000.0

    # Unauthorized customer ID fails closed
    denied = json.loads(tools["get_customer_details"].invoke({"customer_identifier": "cust-secret"}))
    assert denied["error"] == "UNAUTHORIZED"
    assert len(artifacts["sources"]) > 0


def test_payment_and_financial_calculation_accuracy(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_erp_workspace(db)
    _allow_projects(monkeypatch, ["proj-gv", "proj-sh"])
    tools, _ = _all_tools_map(db, _admin_ctx())

    # 1. Booking payment summary with anti-double-counting (bk1 has paid_amount=24L AND pay-1=24L)
    bk1_sum = json.loads(tools["get_booking_payment_summary"].invoke({"booking_id": "bk-gv-1"}))
    assert bk1_sum["bookingValueInr"] == 2400000.0
    assert bk1_sum["successfulPaymentsInr"] == 2400000.0  # NOT 48L!
    assert bk1_sum["pendingAmountInr"] == 0.0
    assert bk1_sum["completionPercent"] == 100.0

    # 2. Partial + Overdue booking (Priya Mehta bk-gv-2: 30L total, 18L paid, 12L overdue)
    bk2_sum = json.loads(tools["get_booking_payment_summary"].invoke({"project_identifier": "Green Valley", "plot_identifier": "P-02"}))
    assert bk2_sum["pendingAmountInr"] == 1200000.0
    assert bk2_sum["overdueAmountInr"] == 1200000.0
    assert bk2_sum["overdueDeterminable"] is True

    # 3. Cancelled booking excluded from active receivables
    bk_can = json.loads(tools["get_booking_payment_summary"].invoke({"booking_id": "bk-gv-cancelled"}))
    assert bk_can["bookingStatus"] == "CANCELLED"
    assert bk_can["bookingValueInr"] == 0.0
    assert bk_can["cancelledBookingValueInr"] == 2400000.0

    # 4. Project collection summary:
    # Green Valley active bookings: bk1(24L) + bk2(30L) + bk3(40L) = 94L
    # Valid collections: 24L + 18L + 10L = 52L (refunded 5L, failed 2L, cancelled 3L excluded!)
    # Pending: 0 + 12L + 30L = 42L
    gv_col = json.loads(tools["get_project_collection_summary"].invoke({"project_identifier": "Green Valley"}))
    assert gv_col["activeBookingsCount"] == 3
    assert gv_col["cancelledBookingsCount"] == 1
    assert gv_col["totalBookingValueInr"] == 9400000.0
    assert gv_col["totalValidCollectionInr"] == 5200000.0
    assert gv_col["pendingAmountInr"] == 4200000.0
    assert gv_col["refundedOrReversedInr"] == 500000.0
    assert gv_col["failedPaymentsInr"] == 200000.0
    assert gv_col["cancelledPaymentsInr"] == 300000.0
    assert gv_col["overdueDeterminable"] is False  # bk3 has 30L pending but only 15L scheduled CrmPayment

    # 5. Relative period filtering (last_month vs this_month)
    lm_col = json.loads(tools["get_project_collection_summary"].invoke({"project_identifier": "Green Valley", "period": "last_month"}))
    assert lm_col["totalValidCollectionInr"] == 2400000.0
    tm_col = json.loads(tools["get_project_collection_summary"].invoke({"project_identifier": "Green Valley", "period": "this_month"}))
    assert tm_col["totalValidCollectionInr"] == 2800000.0  # 18L + 10L

    # 6. Pending payments & overdue filter
    ov_only = json.loads(tools["search_pending_payments"].invoke({"overdue_only": True}))
    assert ov_only["totalMatching"] == 1
    assert ov_only["pendingPayments"][0]["customerName"] == "Priya Mehta"

    # 7. Compare project collections
    comp = json.loads(tools["compare_project_collections"].invoke({}))
    assert comp["count"] == 2
    assert comp["totalCollectedAcrossProjectsInr"] == 7700000.0  # 52L + 25L

    # 8. Unauthorized payment details fails closed
    pay_denied = json.loads(tools["get_payment_details"].invoke({"payment_identifier": "pay-secret-1"}))
    assert pay_denied["error"] == "UNAUTHORIZED"


def test_decimal_precision_and_zero_value_edge_cases(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_erp_workspace(db)
    # Add a zero-value booking and fractional Decimal-sensitive payments (0.10 + 0.20)
    p = Project(id="proj-dec", name="Decimal Test", developer_name="Dev", project_type="Res", land_classification="NA", status="ACTIVE")
    db.add(p)
    db.flush()
    pl = ProjectPlot(id="pl-dec-1", project_id=p.id, plot_number="D-01", polygon_geojson="{}", status="BOOKED", base_price=0.0)
    db.add(pl)
    db.flush()
    bk = PlotBooking(
        id="bk-dec-1", project_id=p.id, plot_id=pl.id,
        customer_name="Edge Buyer", customer_phone="9999999999",
        total_amount=0.0, booking_amount=0.0, paid_amount=0.0, remaining_amount=0.0,
        payment_status="PENDING", booking_status="BOOKED",
    )
    db.add(bk)
    db.add_all([
        CrmPayment(id="pay-dec-1", project_id=p.id, plot_no="D-02", amount=0.10, status="Completed"),
        CrmPayment(id="pay-dec-2", project_id=p.id, plot_no="D-02", amount=0.20, status="Completed"),
    ])
    db.commit()

    _allow_projects(monkeypatch, ["proj-dec"])
    tools, _ = _all_tools_map(db, _admin_ctx())

    bk_zero = json.loads(tools["get_booking_payment_summary"].invoke({"booking_id": "bk-dec-1"}))
    assert bk_zero["completionPercent"] is None  # no ZeroDivisionError
    assert bk_zero["pendingAmountInr"] == 0.0

    col = json.loads(tools["get_project_collection_summary"].invoke({"project_identifier": "Decimal Test"}))
    assert to_decimal(col["totalValidCollectionInr"]) == Decimal("0.30")


def test_broker_tools_authorized_scoping_and_collection_vs_booking_value(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_erp_workspace(db)
    # Only proj-gv is authorized (proj-sh and proj-secret excluded!)
    _allow_projects(monkeypatch, ["proj-gv"])
    tools, _ = _all_tools_map(db, _admin_ctx())

    comp = json.loads(tools["compare_broker_performance"].invoke({"sort_by": "collectedAmountInr"}))
    assert comp["count"] == 2
    by_name = {b["name"]: b for b in comp["brokers"]}

    # Suresh Realtors: Rajesh(24L) + Priya(30L booked, 18L collected) => bookingValue=54L, collected=42L
    suresh = by_name["Suresh Realtors"]
    assert suresh["referredCustomersCount"] == 2
    assert suresh["bookingValueInr"] == 5400000.0
    assert suresh["collectedAmountInr"] == 4200000.0
    assert suresh["outstandingAmountInr"] == 1200000.0

    # Prime Properties: strictly scoped to proj-gv (Vikram: 40L booked, 10L collected); Sneha (proj-sh) & Hidden Buyer (proj-secret) MUST NOT leak!
    prime = by_name["Prime Properties"]
    assert prime["referredCustomersCount"] == 1
    assert prime["bookingValueInr"] == 4000000.0
    assert prime["collectedAmountInr"] == 1000000.0

    custs = json.loads(tools["get_broker_customer_list"].invoke({"broker_identifier": "Prime Properties"}))
    assert [c["name"] for c in custs["customers"]] == ["Vikram Singhania"]


def test_document_tools_honest_schema_gap_and_cross_entity_tools(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_erp_workspace(db)
    _allow_projects(monkeypatch, ["proj-gv", "proj-sh"])
    tools, _ = _all_tools_map(db, _admin_ctx())

    doc_res = json.loads(tools["get_customer_documents"].invoke({"customer_identifier": "Priya Mehta"}))
    assert doc_res["documentsTableAvailable"] is False
    assert "no backend" in doc_res["schemaGap"].lower()
    assert doc_res["kycAndAgreementStatus"]["panStatus"] == "PENDING"
    assert doc_res["kycAndAgreementStatus"]["aadharStatus"] == "PROVIDED"
    assert doc_res["projectLegalAndLayoutRecords"][0]["reraNumber"] == "P52100049281"

    # Cross-entity: customers with pending payments sorted highest first
    pend_custs = json.loads(tools["get_customers_with_pending_payments"].invoke({"project_identifier": "Green Valley", "sort_order": "desc"}))
    assert [c["name"] for c in pend_custs["customers"]] == ["Vikram Singhania", "Priya Mehta"]
    assert pend_custs["customers"][0]["pendingAmountInr"] == 3000000.0
    assert pend_custs["customers"][1]["pendingAmountInr"] == 1200000.0

    # Cross-entity: plots with incomplete payments
    inc_plots = json.loads(tools["get_plots_with_booking_and_payment_status"].invoke({"project_identifier": "Green Valley", "incomplete_payment_only": True}))
    assert {p["plotNumber"] for p in inc_plots["plots"]} == {"P-02", "P-03"}

    # Cross-entity: project collection by broker
    by_brok = json.loads(tools["get_project_collection_by_broker"].invoke({"project_identifier": "Green Valley"}))
    assert by_brok["totalProjectCollectionInr"] == 5200000.0
    assert by_brok["brokerAttributedCollectionInr"] == 5200000.0
    assert by_brok["directOrUnattributedCollectionInr"] == 0.0

    # Cross-entity: incomplete KYC
    inc_kyc = json.loads(tools["get_customers_with_incomplete_kyc_or_agreement"].invoke({"project_identifier": "Green Valley"}))
    assert {c["name"] for c in inc_kyc["customers"]} == {"Priya Mehta", "Vikram Singhania"}


def test_tool_input_validation_and_db_error_handling(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_erp_workspace(db)
    _allow_projects(monkeypatch, ["proj-gv"])
    tools, _ = _all_tools_map(db, _admin_ctx())

    with pytest.raises(ValidationError):
        tools["get_booking_payment_summary"].invoke({})
    with pytest.raises(ValidationError):
        tools["search_customers"].invoke({"limit": 500})

    def broken(*args, **kwargs):
        raise RuntimeError("Simulated SQL failure")

    monkeypatch.setattr(erp_intelligence_service_instance, "search_customers", broken)
    res = json.loads(tools["search_customers"].invoke({}))
    assert res["error"] == "TOOL_EXECUTION_ERROR"
    assert "Simulated SQL failure" in res["message"]


# ─────────────────── C. Multi-Tool Agent & Follow-Up Context Tests ───────────────────

def test_multi_tool_agent_followup_context_and_reset_isolation(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_erp_workspace(db)
    _allow_projects(monkeypatch, ["proj-gv", "proj-sh"])
    store = InMemoryConversationStore()
    conv_id = "conv-p2-follow"

    # Turn 1: List customers in Green Valley
    llm1 = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(content="", tool_calls=[{"id": "c1", "name": "search_customers", "args": {"project_identifier": "Green Valley"}}]),
            AIMessage(content="Green Valley has 3 customers: 1. Rajesh Sharma, 2. Priya Mehta, 3. Vikram Singhania."),
        ]
    )
    r1 = run_kshetra_agent(db=db, auth_context=_admin_ctx(), user_message="List customers in Green Valley", conversation_id=conv_id, llm=llm1, conversation_store=store)
    assert r1.intent == "QUERY_CUSTOMER"
    assert r1.follow_up_context["activeProject"]["name"] == "Green Valley"
    assert len(r1.follow_up_context["lastOrderedItems"]) == 3

    # Turn 2: Follow-up "Sort those with pending payments by highest pending amount"
    llm2 = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(content="", tool_calls=[{"id": "c2", "name": "get_customers_with_pending_payments", "args": {"project_identifier": "Green Valley", "sort_order": "desc"}}]),
            AIMessage(content="1. Vikram Singhania (₹30,00,000 pending)\n2. Priya Mehta (₹12,00,000 pending)"),
        ]
    )
    r2 = run_kshetra_agent(db=db, auth_context=_admin_ctx(), user_message="Which ones have pending payments? Sort by highest pending amount.", conversation_id=conv_id, llm=llm2, conversation_store=store)
    assert r2.follow_up_context["lastOrderedItems"][0]["name"] == "Vikram Singhania"
    assert r2.follow_up_context["lastOrderedItems"][1]["name"] == "Priya Mehta"

    # Turn 3: Follow-up "Show me the details of the second one" -> verify CONVERSATION CONTEXT was passed to LLM
    llm3 = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(content="", tool_calls=[{"id": "c3", "name": "get_customer_details", "args": {"customer_identifier": "cust-2"}}]),
            AIMessage(content="Priya Mehta (cust-2) has Plot P-02 in Green Valley with ₹12,00,000 pending."),
        ]
    )
    r3 = run_kshetra_agent(db=db, auth_context=_admin_ctx(), user_message="Show me the details of the second one", conversation_id=conv_id, llm=llm3, conversation_store=store)
    turn3_sys_msgs = [str(m.content) for m in llm3.call_history[0] if isinstance(m, SystemMessage)]
    assert any("CONVERSATION CONTEXT" in s and "Priya Mehta" in s for s in turn3_sys_msgs)
    assert r3.customers[0]["id"] == "cust-2"

    # Isolation: another user cannot see conv_id history or context
    assert store.get_history("user-p2-other", conv_id) == []
    assert store.get_context("user-p2-other", conv_id) == {}

    # Reset clears thread and returns a brand new conversation ID
    llm4 = ScriptedToolCallingLLM(scripted_responses=[AIMessage(content="Fresh start.")])
    r4 = run_kshetra_agent(db=db, auth_context=_admin_ctx(), user_message="Hello", conversation_id=conv_id, reset_conversation=True, llm=llm4, conversation_store=store)
    assert r4.conversation_id != conv_id
    assert store.get_history("user-p2-admin", conv_id) == []


def test_agent_loop_guard_max_iterations_and_provider_failure(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_erp_workspace(db)
    _allow_projects(monkeypatch, ["proj-gv"])
    store = InMemoryConversationStore()

    # 1. Duplicate tool call loop guard
    dup_llm = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(content="", tool_calls=[{"id": "d1", "name": "list_projects", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "d2", "name": "list_projects", "args": {}}]),
        ]
    )
    r_dup = run_kshetra_agent(db=db, auth_context=_admin_ctx(), user_message="List projects", llm=dup_llm, conversation_store=store)
    assert r_dup.error == "DUPLICATE_TOOL_LOOP"

    # 2. Max iterations limit
    loop_llm = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(content="", tool_calls=[{"id": "i1", "name": "list_projects", "args": {"limit": 1}}]),
            AIMessage(content="", tool_calls=[{"id": "i2", "name": "list_projects", "args": {"limit": 2}}]),
        ]
    )
    r_max = run_kshetra_agent(db=db, auth_context=_admin_ctx(), user_message="Loop", llm=loop_llm, max_iterations=2, conversation_store=store)
    assert r_max.error == "MAX_ITERATIONS_REACHED"

    # 3. LLM provider failure
    r_fail = run_kshetra_agent(db=db, auth_context=_admin_ctx(), user_message="Hi", llm=FailingLLM(), conversation_store=store)
    assert r_fail.error == "LLM_ERROR: RuntimeError"


# ─────────────────── D. API Integration Tests ───────────────────

def test_api_integration_phase2_chat_reset_and_auth(isolated_db, monkeypatch):
    db, TestingSession = isolated_db
    admin, _, _, _, _ = _seed_erp_workspace(db)
    _allow_projects(monkeypatch, ["proj-gv", "proj-sh"])
    token = create_access_token(admin)

    def override_get_db():
        s = TestingSession()
        try:
            yield s
        finally:
            s.close()

    mock_llm = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "m1", "name": "get_project_collection_summary", "args": {"project_identifier": "Green Valley"}},
                    {"id": "m2", "name": "get_customers_with_pending_payments", "args": {"project_identifier": "Green Valley", "sort_order": "desc"}},
                ],
            ),
            AIMessage(content="Green Valley has ₹52,00,000 collected and ₹42,00,000 pending across Vikram Singhania and Priya Mehta."),
        ]
    )
    monkeypatch.setattr("app.agent.graph.create_chat_model", lambda **kwargs: mock_llm)

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        # Missing / invalid auth fails closed
        assert client.post("/api/v1/ai-copilot/chat", json={"message": "Hi"}).status_code == 401
        assert client.post("/api/v1/ai-copilot/reset", json={}).status_code == 401

        resp = client.post(
            "/api/v1/ai-copilot/chat",
            headers={"Authorization": f"Bearer {token}"},
            json={"message": "Show Green Valley collections and customers with pending payments"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["intent"] == "QUERY_PAYMENT"
        assert body["conversationId"].startswith("conv_")
        assert len(body["data"]["customers"]) == 2
        assert len(body["sources"]) >= 1
        assert "collection:proj-gv" in body["metrics"]
        assert body["follow_up_context"]["activeProject"]["name"] == "Green Valley"

        reset_resp = client.post(
            "/api/v1/ai-copilot/reset",
            headers={"Authorization": f"Bearer {token}"},
            json={"conversationId": body["conversationId"]},
        )
        assert reset_resp.status_code == 200
        assert reset_resp.json()["reset"] is True
        assert reset_resp.json()["conversationId"] != body["conversationId"]
    finally:
        app.dependency_overrides.clear()
