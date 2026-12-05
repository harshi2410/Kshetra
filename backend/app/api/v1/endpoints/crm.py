import json
import uuid
from typing import Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.crm import CrmCustomer, CrmBroker, CrmPayment
from app.services.json_store_service import json_store_instance

router = APIRouter()


def _parse_json(raw: Optional[str], fallback):
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _serialize_customer(c: CrmCustomer) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "phone": c.phone or "",
        "email": c.email or "",
        "city": c.city or "Pune",
        "address": c.address or "",
        "pan": c.pan or "PENDING",
        "aadhar": c.aadhar or "PENDING",
        "projectId": c.project_id,
        "assignedPlots": _parse_json(c.assigned_plots_json, []),
        "plotProjects": _parse_json(c.plot_projects_json, {}),
        "brokerId": c.broker_id,
        "brokerName": c.broker_name,
        "totalInvested": float(c.total_invested or 0),
        "status": c.status or "Active",
        "agreementStatus": c.agreement_status or "Token Recd & Verified",
        "paymentStatus": c.payment_status or "Awaiting Payment",
        "bookingDate": c.booking_date,
        "createdAt": c.created_at.isoformat() if c.created_at else None,
    }


def _serialize_broker(b: CrmBroker) -> dict:
    return {
        "id": b.id,
        "name": b.name,
        "phone": b.phone or "",
        "agency": b.agency or "Independent",
        "commission": float(b.commission or 2.0),
        "createdAt": b.created_at.isoformat() if b.created_at else None,
    }


def _serialize_payment(p: CrmPayment) -> dict:
    return {
        "id": p.id,
        "customerId": p.customer_id,
        "customerName": p.customer_name or "",
        "projectId": p.project_id,
        "plotId": p.plot_id or p.plot_no or "P-01",
        "plotNo": p.plot_no or p.plot_id or "P-01",
        "amount": float(p.amount or 0),
        "type": p.type or "Token Advance (10%)",
        "method": p.method or "RTGS / NEFT",
        "status": p.status or "Completed",
        "dueDate": p.due_date,
        "paidDate": p.paid_date,
        "receipt": p.receipt,
        "transactionRef": p.transaction_ref,
        "brokerId": p.broker_id,
        "brokerName": p.broker_name,
        "sourcePlotId": p.source_plot_id,
        "autoFromPlotSale": bool(p.auto_from_plot_sale),
        "bankName": p.bank_name or "HDFC Bank",
        "notes": p.notes or "",
        "createdAt": p.created_at.isoformat() if p.created_at else None,
    }


class CustomerUpsert(BaseModel):
    id: Optional[str] = None
    name: str
    phone: Optional[str] = ""
    email: Optional[str] = ""
    city: Optional[str] = "Pune"
    address: Optional[str] = ""
    pan: Optional[str] = "PENDING"
    aadhar: Optional[str] = "PENDING"
    projectId: Optional[str] = "proj_001"
    assignedPlots: Optional[List[str]] = None
    plotProjects: Optional[Dict[str, str]] = None
    brokerId: Optional[str] = None
    brokerName: Optional[str] = None
    totalInvested: Optional[float] = 0.0
    status: Optional[str] = "Active"
    agreementStatus: Optional[str] = "Token Recd & Verified"
    paymentStatus: Optional[str] = "Awaiting Payment"
    bookingDate: Optional[str] = None


class PaymentUpsert(BaseModel):
    id: Optional[str] = None
    customerId: Optional[str] = None
    customerName: Optional[str] = ""
    projectId: Optional[str] = "proj_001"
    plotId: Optional[str] = "P-01"
    plotNo: Optional[str] = "P-01"
    amount: float = 0.0
    type: Optional[str] = "Token Advance (10%)"
    method: Optional[str] = "RTGS / NEFT"
    status: Optional[str] = "Completed"
    dueDate: Optional[str] = None
    paidDate: Optional[str] = None
    receipt: Optional[str] = None
    transactionRef: Optional[str] = None
    brokerId: Optional[str] = None
    brokerName: Optional[str] = None
    sourcePlotId: Optional[str] = None
    autoFromPlotSale: Optional[bool] = False
    bankName: Optional[str] = "HDFC Bank"
    notes: Optional[str] = ""


class BrokerUpsert(BaseModel):
    id: Optional[str] = None
    name: str
    phone: Optional[str] = ""
    agency: Optional[str] = "Independent"
    commission: Optional[float] = 2.0


@router.get("/state")
def get_crm_state(projectId: Optional[str] = Query(None), db: Session = Depends(get_db)):
    """Return customers, payments, and brokers from DB (optionally filtered by projectId)."""
    cust_query = db.query(CrmCustomer)
    pay_query = db.query(CrmPayment)
    if projectId:
        cust_query = cust_query.filter(CrmCustomer.project_id == projectId)
        pay_query = pay_query.filter(CrmPayment.project_id == projectId)

    customers = [_serialize_customer(c) for c in cust_query.order_by(CrmCustomer.created_at.desc()).all()]
    payments = [_serialize_payment(p) for p in pay_query.order_by(CrmPayment.created_at.desc()).all()]
    brokers = [_serialize_broker(b) for b in db.query(CrmBroker).order_by(CrmBroker.created_at.desc()).all()]
    return {"customers": customers, "payments": payments, "brokers": brokers}


@router.post("/customers")
def upsert_customer(payload: CustomerUpsert, db: Session = Depends(get_db)):
    cid = payload.id or f"cust_{uuid.uuid4().hex[:10]}"
    existing = db.query(CrmCustomer).filter(CrmCustomer.id == cid).first()
    if existing:
        existing.name = payload.name
        existing.phone = payload.phone or ""
        existing.email = payload.email or ""
        existing.city = payload.city or "Pune"
        existing.address = payload.address or ""
        existing.pan = payload.pan or "PENDING"
        existing.aadhar = payload.aadhar or "PENDING"
        existing.project_id = payload.projectId or existing.project_id
        if payload.assignedPlots is not None:
            existing.assigned_plots_json = json.dumps(payload.assignedPlots)
        if payload.plotProjects is not None:
            existing.plot_projects_json = json.dumps(payload.plotProjects)
        existing.broker_id = payload.brokerId
        existing.broker_name = payload.brokerName
        if payload.totalInvested is not None:
            existing.total_invested = float(payload.totalInvested)
        existing.status = payload.status or existing.status
        existing.agreement_status = payload.agreementStatus or existing.agreement_status
        existing.payment_status = payload.paymentStatus or existing.payment_status
        existing.booking_date = payload.bookingDate or existing.booking_date
        db.commit()
        db.refresh(existing)
        data = _serialize_customer(existing)
        json_store_instance.write_new_record("customers", "customer", existing.id, data)
        json_store_instance.write_project_snapshot(db, existing.project_id, event="customer_updated")
        return data

    rec = CrmCustomer(
        id=cid,
        name=payload.name,
        phone=payload.phone or "",
        email=payload.email or "",
        city=payload.city or "Pune",
        address=payload.address or "",
        pan=payload.pan or "PENDING",
        aadhar=payload.aadhar or "PENDING",
        project_id=payload.projectId or "proj_001",
        assigned_plots_json=json.dumps(payload.assignedPlots or []),
        plot_projects_json=json.dumps(payload.plotProjects or {}),
        broker_id=payload.brokerId,
        broker_name=payload.brokerName,
        total_invested=float(payload.totalInvested or 0),
        status=payload.status or "Active",
        agreement_status=payload.agreementStatus or "Token Recd & Verified",
        payment_status=payload.paymentStatus or "Awaiting Payment",
        booking_date=payload.bookingDate,
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    data = _serialize_customer(rec)
    json_store_instance.write_new_record("customers", "customer", rec.id, data)
    json_store_instance.write_project_snapshot(db, rec.project_id, event="customer_created")
    return data


@router.post("/payments")
def upsert_payment(payload: PaymentUpsert, db: Session = Depends(get_db)):
    pid = payload.id or f"pay_{uuid.uuid4().hex[:10]}"
    existing = db.query(CrmPayment).filter(CrmPayment.id == pid).first()
    if existing:
        existing.customer_id = payload.customerId
        existing.customer_name = payload.customerName or ""
        existing.project_id = payload.projectId or existing.project_id
        existing.plot_id = payload.plotId or payload.plotNo or existing.plot_id
        existing.plot_no = payload.plotNo or payload.plotId or existing.plot_no
        existing.amount = float(payload.amount or 0)
        existing.type = payload.type or existing.type
        existing.method = payload.method or existing.method
        existing.status = payload.status or existing.status
        existing.due_date = payload.dueDate
        existing.paid_date = payload.paidDate
        existing.receipt = payload.receipt or existing.receipt
        existing.transaction_ref = payload.transactionRef or existing.transaction_ref
        existing.broker_id = payload.brokerId
        existing.broker_name = payload.brokerName
        existing.source_plot_id = payload.sourcePlotId
        existing.auto_from_plot_sale = bool(payload.autoFromPlotSale)
        existing.bank_name = payload.bankName or existing.bank_name
        existing.notes = payload.notes or ""
        db.commit()
        db.refresh(existing)
        data = _serialize_payment(existing)
        json_store_instance.write_new_record("payments", "payment", existing.id, data)
        json_store_instance.write_project_snapshot(db, existing.project_id, event="payment_updated")
        return data

    rec = CrmPayment(
        id=pid,
        customer_id=payload.customerId,
        customer_name=payload.customerName or "",
        project_id=payload.projectId or "proj_001",
        plot_id=payload.plotId or payload.plotNo or "P-01",
        plot_no=payload.plotNo or payload.plotId or "P-01",
        amount=float(payload.amount or 0),
        type=payload.type or "Token Advance (10%)",
        method=payload.method or "RTGS / NEFT",
        status=payload.status or "Completed",
        due_date=payload.dueDate,
        paid_date=payload.paidDate,
        receipt=payload.receipt,
        transaction_ref=payload.transactionRef,
        broker_id=payload.brokerId,
        broker_name=payload.brokerName,
        source_plot_id=payload.sourcePlotId,
        auto_from_plot_sale=bool(payload.autoFromPlotSale),
        bank_name=payload.bankName or "HDFC Bank",
        notes=payload.notes or "",
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    data = _serialize_payment(rec)
    json_store_instance.write_new_record("payments", "payment", rec.id, data)
    json_store_instance.write_project_snapshot(db, rec.project_id, event="payment_created")
    return data


@router.delete("/payments/by-plot/{project_id}/{plot_no}")
def delete_auto_sale_payment_for_plot(project_id: str, plot_no: str, db: Session = Depends(get_db)):
    """Remove auto-generated plot-sale payments when a plot returns to Available."""
    target = plot_no.strip().upper()
    rows = (
        db.query(CrmPayment)
        .filter(CrmPayment.project_id == project_id, CrmPayment.auto_from_plot_sale.is_(True))
        .all()
    )
    deleted = 0
    for row in rows:
        if (row.plot_no or row.plot_id or "").strip().upper() == target:
            db.delete(row)
            deleted += 1
    if deleted:
        db.commit()
        json_store_instance.write_new_record(
            "payments",
            f"payment_reversal_{project_id}",
            plot_no,
            {"projectId": project_id, "plotNo": plot_no, "deletedCount": deleted},
        )
        json_store_instance.write_project_snapshot(db, project_id, event="payment_reversed")
    return {"deleted": deleted}


@router.post("/brokers")
def upsert_broker(payload: BrokerUpsert, db: Session = Depends(get_db)):
    bid = payload.id or f"brok_{uuid.uuid4().hex[:10]}"
    existing = db.query(CrmBroker).filter(CrmBroker.id == bid).first()
    if existing:
        existing.name = payload.name
        existing.phone = payload.phone or ""
        existing.agency = payload.agency or "Independent"
        existing.commission = float(payload.commission or 2.0)
        db.commit()
        db.refresh(existing)
        data = _serialize_broker(existing)
        json_store_instance.write_new_record("brokers", "broker", existing.id, data)
        return data

    rec = CrmBroker(
        id=bid,
        name=payload.name,
        phone=payload.phone or "",
        agency=payload.agency or "Independent",
        commission=float(payload.commission or 2.0),
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    data = _serialize_broker(rec)
    json_store_instance.write_new_record("brokers", "broker", rec.id, data)
    return data


@router.get("/json-files")
def list_json_store_files(category: Optional[str] = Query(None)):
    """List generated JSON snapshot files inside backend/app/db/json_store/."""
    files = json_store_instance.list_files(category=category)
    return {"count": len(files), "files": files}


@router.get("/json-files/{category}/{filename}")
def get_json_store_file(category: str, filename: str):
    """Read a specific JSON snapshot file from backend/app/db/json_store/."""
    content = json_store_instance.read_file(category=category, filename=filename)
    if content is None:
        raise HTTPException(status_code=404, detail="JSON store file not found")
    return content
