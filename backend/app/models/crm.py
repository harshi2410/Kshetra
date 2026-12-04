import uuid
from sqlalchemy import Column, String, Text, Float, Boolean, DateTime
from sqlalchemy.sql import func
from app.db.base import Base


class CrmCustomer(Base):
    __tablename__ = "crm_customers"

    id = Column(String(64), primary_key=True, default=lambda: f"cust_{uuid.uuid4().hex[:12]}")
    name = Column(String(255), nullable=False)
    phone = Column(String(64), nullable=False, default="")
    email = Column(String(255), nullable=True, default="")
    city = Column(String(120), nullable=True, default="Pune")
    address = Column(Text, nullable=True, default="")
    pan = Column(String(32), nullable=True, default="PENDING")
    aadhar = Column(String(64), nullable=True, default="PENDING")
    project_id = Column(String(64), nullable=False, default="proj_001", index=True)
    assigned_plots_json = Column(Text, nullable=False, default="[]")
    plot_projects_json = Column(Text, nullable=False, default="{}")
    broker_id = Column(String(64), nullable=True)
    broker_name = Column(String(255), nullable=True)
    total_invested = Column(Float, nullable=False, default=0.0)
    status = Column(String(64), nullable=False, default="Active")
    agreement_status = Column(String(120), nullable=True, default="Token Recd & Verified")
    payment_status = Column(String(120), nullable=True, default="Awaiting Payment")
    booking_date = Column(String(32), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class CrmBroker(Base):
    __tablename__ = "crm_brokers"

    id = Column(String(64), primary_key=True, default=lambda: f"brok_{uuid.uuid4().hex[:12]}")
    name = Column(String(255), nullable=False)
    phone = Column(String(64), nullable=True, default="")
    agency = Column(String(255), nullable=True, default="Independent")
    commission = Column(Float, nullable=False, default=2.0)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CrmPayment(Base):
    __tablename__ = "crm_payments"

    id = Column(String(64), primary_key=True, default=lambda: f"pay_{uuid.uuid4().hex[:12]}")
    customer_id = Column(String(64), nullable=True, index=True)
    customer_name = Column(String(255), nullable=True, default="")
    project_id = Column(String(64), nullable=False, default="proj_001", index=True)
    plot_id = Column(String(64), nullable=True, default="P-01")
    plot_no = Column(String(64), nullable=True, default="P-01")
    amount = Column(Float, nullable=False, default=0.0)
    type = Column(String(120), nullable=True, default="Token Advance (10%)")
    method = Column(String(80), nullable=True, default="RTGS / NEFT")
    status = Column(String(64), nullable=False, default="Completed", index=True)
    due_date = Column(String(32), nullable=True)
    paid_date = Column(String(32), nullable=True)
    receipt = Column(String(64), nullable=True)
    transaction_ref = Column(String(128), nullable=True)
    broker_id = Column(String(64), nullable=True)
    broker_name = Column(String(255), nullable=True)
    source_plot_id = Column(String(64), nullable=True)
    auto_from_plot_sale = Column(Boolean, nullable=False, default=False)
    bank_name = Column(String(120), nullable=True, default="HDFC Bank")
    notes = Column(Text, nullable=True, default="")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
