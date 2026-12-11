"""
ERP Intelligence & Financial Calculation Service for Kshetra Agent (Phase 2).

Provides verified, authorization-scoped, Decimal-accurate domain queries and
financial aggregations across Projects, Plots, PlotBookings, CrmCustomers,
CrmPayments, CrmBrokers, and DB-backed Legal/KYC/Layout metadata.

Key invariants:
- Never executes unrestricted raw SQL; uses parameterized SQLAlchemy queries.
- All financial arithmetic uses `decimal.Decimal` (never float accumulation).
- Prevents double-counting between `plot_bookings.paid_amount` and `crm_payments`
  when both exist for the same `(project_id, plot)`.
- Cancelled bookings (`BOOKING_STATUS == CANCELLED`) and non-successful payments
  (`CANCELLED`, `FAILED`, `REVERSED`, `REFUNDED`) are never counted as successful
  collections or active booking receivables.
- Overdue amounts are computed strictly in business timezone (`Asia/Kolkata`, UTC+05:30)
  and only when `due_date` (on `crm_payments`) or explicit `OVERDUE` status exists;
  never fabricated when due dates are absent.
- Every returned summary carries transparent `sources` and `calculationDetails`.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.models.crm import CrmBroker, CrmCustomer, CrmPayment
from app.models.project import (
    LayoutSource,
    PlotBooking,
    Project,
    ProjectLegal,
    ProjectPlot,
)

# ─────────────────────────── Constants & Taxonomies ───────────────────────────

IST_TZ = timezone(timedelta(hours=5, minutes=30))

COMPLETED_PAYMENT_STATUSES = {"COMPLETED", "PAID", "SETTLED", "SUCCESS"}
PENDING_PAYMENT_STATUSES = {"PENDING", "PARTIAL", "DUE", "AWAITING", "OVERDUE"}
CANCELLED_PAYMENT_STATUSES = {"CANCELLED", "CANCELED"}
FAILED_PAYMENT_STATUSES = {"FAILED", "BOUNCED", "REJECTED"}
REVERSED_PAYMENT_STATUSES = {"REVERSED", "REFUNDED"}

ACTIVE_BOOKING_STATUSES = {"BOOKED", "SOLD", "CONFIRMED", "ACTIVE"}
CANCELLED_BOOKING_STATUSES = {"CANCELLED", "CANCELED"}

CENT = Decimal("0.01")


# ─────────────────────────── Helper Functions ───────────────────────────

def to_decimal(val: Any) -> Decimal:
    """Convert numeric/string values safely to Decimal without float binary drift."""
    if val is None or val == "":
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val.quantize(CENT, rounding=ROUND_HALF_UP)
    try:
        return Decimal(str(val)).quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0.00")


def money_float(val: Decimal) -> float:
    """Serialize quantized Decimal to 2-decimal float for JSON DTO boundaries."""
    return float(val.quantize(CENT, rounding=ROUND_HALF_UP))


def business_today(as_of_date: Optional[date] = None) -> date:
    """Return current calendar date in IST (Asia/Kolkata, UTC+05:30)."""
    if as_of_date is not None:
        return as_of_date
    return datetime.now(IST_TZ).date()


def parse_iso_date(raw: Optional[Any]) -> Optional[date]:
    """Parse YYYY-MM-DD or ISO datetime string into a calendar date in IST."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
        return dt.astimezone(IST_TZ).date()
    if isinstance(raw, date):
        return raw
    txt = str(raw).strip()
    if not txt:
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", txt)
    if m:
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST_TZ)
        return dt.astimezone(IST_TZ).date()
    except ValueError:
        return None


def normalize_plot_key(val: Optional[str]) -> str:
    if not val:
        return ""
    return re.sub(r"\s+", "", str(val).strip().upper())


def normalize_phone(val: Optional[str]) -> str:
    if not val:
        return ""
    digits = re.sub(r"\D", "", str(val))
    return digits[-10:] if len(digits) >= 10 else digits


def _parse_json_safe(raw: Optional[str], fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(fallback)) else fallback
    except Exception:
        return fallback


def mask_pan(pan: Optional[str]) -> Tuple[str, str]:
    """Return (kyc_status, masked_value) without exposing full PAN."""
    val = (pan or "").strip().upper()
    if not val or val in {"PENDING", "NA", "N/A", "NONE"}:
        return "PENDING", "PENDING"
    if len(val) >= 5:
        return "PROVIDED", f"{val[:2]}****{val[-2:]}"
    return "PROVIDED", "****"


def mask_aadhar(aadhar: Optional[str]) -> Tuple[str, str]:
    """Return (kyc_status, masked_value) keeping only last 4 digits."""
    val = (aadhar or "").strip()
    if not val or val.upper() in {"PENDING", "NA", "N/A", "NONE"}:
        return "PENDING", "PENDING"
    digits = re.sub(r"\D", "", val)
    if len(digits) >= 4:
        return "PROVIDED", f"XXXX-XXXX-{digits[-4:]}"
    return "PROVIDED", "XXXX-XXXX-****"


def classify_payment_status(raw_status: Optional[str]) -> str:
    """Normalize CrmPayment.status into canonical category."""
    s = (raw_status or "").strip().upper()
    if s in COMPLETED_PAYMENT_STATUSES:
        return "COMPLETED"
    if s in PENDING_PAYMENT_STATUSES:
        return "PENDING"
    if s in CANCELLED_PAYMENT_STATUSES:
        return "CANCELLED"
    if s in FAILED_PAYMENT_STATUSES:
        return "FAILED"
    if s in REVERSED_PAYMENT_STATUSES:
        return "REVERSED"
    return "OTHER"


def is_payment_overdue(payment: CrmPayment, ref_date: Optional[date] = None) -> Optional[bool]:
    """
    Determine overdue status for a pending CrmPayment.
    Returns:
      True  -> explicitly OVERDUE or pending with valid due_date < ref_date (IST)
      False -> pending with valid due_date >= ref_date (IST)
      None  -> pending without a valid due_date (cannot determine overdue)
    """
    cat = classify_payment_status(payment.status)
    if cat != "PENDING":
        return False
    if (payment.status or "").strip().upper() == "OVERDUE":
        return True
    due = parse_iso_date(payment.due_date)
    if due is None:
        return None
    return due < business_today(ref_date)


def resolve_period_bounds(
    period: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    ref_date: Optional[date] = None,
) -> Tuple[Optional[date], Optional[date], str]:
    """
    Resolve relative periods ('this_month', 'last_month', 'this_quarter', 'this_year', 'last_30_days')
    or explicit YYYY-MM-DD bounds in IST (Asia/Kolkata).
    """
    today = business_today(ref_date)
    if start_date or end_date:
        s = parse_iso_date(start_date) if start_date else None
        e = parse_iso_date(end_date) if end_date else None
        if start_date and s is None:
            raise ValueError(f"Invalid start_date '{start_date}'. Expected YYYY-MM-DD.")
        if end_date and e is None:
            raise ValueError(f"Invalid end_date '{end_date}'. Expected YYYY-MM-DD.")
        if s and e and s > e:
            raise ValueError("start_date cannot be after end_date.")
        label = f"{s.isoformat() if s else 'earliest'} to {e.isoformat() if e else 'latest'} (IST)"
        return s, e, label

    if not period:
        return None, None, "All time (no date filter applied)"

    norm = re.sub(r"[\s-]+", "_", period.strip().lower())
    if norm in {"this_month", "current_month"}:
        s = today.replace(day=1)
        return s, today, f"{s.isoformat()} to {today.isoformat()} (This month, IST)"
    if norm in {"last_month", "previous_month"}:
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        first_prev = last_prev.replace(day=1)
        return first_prev, last_prev, f"{first_prev.isoformat()} to {last_prev.isoformat()} (Last month, IST)"
    if norm in {"last_30_days", "past_30_days"}:
        s = today - timedelta(days=29)
        return s, today, f"{s.isoformat()} to {today.isoformat()} (Last 30 days, IST)"
    if norm in {"this_year", "current_year"}:
        s = today.replace(month=1, day=1)
        return s, today, f"{s.isoformat()} to {today.isoformat()} (This calendar year, IST)"
    if norm in {"this_fy", "current_fy", "financial_year"}:
        fy_year = today.year if today.month >= 4 else today.year - 1
        s = date(fy_year, 4, 1)
        return s, today, f"{s.isoformat()} to {today.isoformat()} (FY {fy_year}-{str(fy_year + 1)[-2:]}, IST)"

    raise ValueError(
        f"Unsupported period '{period}'. Supported values: this_month, last_month, last_30_days, this_year, this_fy, or explicit start_date/end_date."
    )


# ─────────────────────────── Core Service Class ───────────────────────────

class ErpIntelligenceService:
    """Authorized, Decimal-accurate ERP intelligence service backed by SQLAlchemy."""

    # ── Project & Plot Helpers ───────────────────────────────────────────

    def get_authorized_projects_map(
        self,
        db: Session,
        authorized_ids: Set[str],
    ) -> Dict[str, Project]:
        if not authorized_ids:
            return {}
        rows = (
            db.query(Project)
            .options(joinedload(Project.location), joinedload(Project.legal))
            .filter(Project.id.in_(list(authorized_ids)))
            .all()
        )
        return {p.id: p for p in rows}

    def resolve_project_filter(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_identifier: Optional[str],
    ) -> Tuple[Optional[Project], Optional[Dict[str, Any]]]:
        """Resolve an optional project identifier strictly within `authorized_ids`."""
        if not project_identifier or not project_identifier.strip():
            return None, None
        ident = project_identifier.strip()
        proj_map = self.get_authorized_projects_map(db, authorized_ids)

        if ident in proj_map:
            return proj_map[ident], None

        ident_low = ident.lower()
        exact = [p for p in proj_map.values() if (p.name or "").strip().lower() == ident_low]
        if len(exact) == 1:
            return exact[0], None

        partial = [p for p in proj_map.values() if ident_low in (p.name or "").strip().lower()]
        if len(partial) == 1:
            return partial[0], None
        if len(partial) > 1:
            return None, {
                "error": "AMBIGUOUS_PROJECT_NAME",
                "message": f"Multiple authorized projects match '{ident}'. Please specify which project.",
                "candidates": [{"id": p.id, "name": p.name} for p in partial[:10]],
            }

        exists_outside = db.query(Project.id).filter(Project.id == ident).first()
        if exists_outside is not None:
            return None, {
                "error": "UNAUTHORIZED",
                "message": "Access denied: you are not authorized to access this project's workspace.",
            }
        return None, {
            "error": "PROJECT_NOT_FOUND",
            "message": f"No authorized project matching '{ident}' was found.",
        }

    # ── Authorized Customer Fetching & Scoping ───────────────────────────

    def _fetch_authorized_crm_customers(
        self,
        db: Session,
        authorized_ids: Set[str],
    ) -> List[CrmCustomer]:
        if not authorized_ids:
            return []
        auth_list = list(authorized_ids)
        pay_cust_ids_subq = (
            db.query(CrmPayment.customer_id)
            .filter(
                CrmPayment.project_id.in_(auth_list),
                CrmPayment.customer_id.isnot(None),
            )
            .distinct()
        )
        filters = [
            CrmCustomer.project_id.in_(auth_list),
            CrmCustomer.id.in_(pay_cust_ids_subq),
        ]
        for pid in auth_list:
            filters.append(CrmCustomer.plot_projects_json.contains(pid))

        candidates = (
            db.query(CrmCustomer)
            .filter(or_(*filters))
            .order_by(CrmCustomer.created_at.desc())
            .all()
        )

        # Verify exact project membership in Python so JSON substring never leaks
        verified: List[CrmCustomer] = []
        pay_cust_ids = {
            r[0]
            for r in db.query(CrmPayment.customer_id)
            .filter(CrmPayment.project_id.in_(auth_list), CrmPayment.customer_id.isnot(None))
            .distinct()
            .all()
        }
        for c in candidates:
            plot_proj = _parse_json_safe(c.plot_projects_json, {})
            has_proj_map = any(v in authorized_ids for v in plot_proj.values())
            if c.project_id in authorized_ids or c.id in pay_cust_ids or has_proj_map:
                verified.append(c)
        return verified

    def _customer_authorized_plots(
        self,
        customer: CrmCustomer,
        authorized_ids: Set[str],
        payments_for_cust: List[CrmPayment],
    ) -> Tuple[List[Dict[str, str]], Set[str]]:
        """Return only the plot assignments & project IDs within `authorized_ids`."""
        plot_proj_map = _parse_json_safe(customer.plot_projects_json, {})
        assigned_raw = _parse_json_safe(customer.assigned_plots_json, [])
        entries: Dict[Tuple[str, str], Dict[str, str]] = {}
        proj_ids: Set[str] = set()

        if customer.project_id in authorized_ids:
            proj_ids.add(customer.project_id)

        for plot_no in assigned_raw:
            p_str = str(plot_no or "").strip()
            if not p_str:
                continue
            mapped_proj = plot_proj_map.get(p_str) or customer.project_id
            if mapped_proj in authorized_ids:
                proj_ids.add(mapped_proj)
                key = (mapped_proj, normalize_plot_key(p_str))
                entries[key] = {"projectId": mapped_proj, "plotNumber": p_str}

        for p_str, mapped_proj in plot_proj_map.items():
            if mapped_proj in authorized_ids and str(p_str or "").strip():
                proj_ids.add(mapped_proj)
                key = (mapped_proj, normalize_plot_key(p_str))
                entries.setdefault(key, {"projectId": mapped_proj, "plotNumber": str(p_str).strip()})

        for pay in payments_for_cust:
            if pay.project_id in authorized_ids:
                proj_ids.add(pay.project_id)
                p_lbl = (pay.plot_no or pay.plot_id or "").strip()
                if p_lbl:
                    key = (pay.project_id, normalize_plot_key(p_lbl))
                    entries.setdefault(key, {"projectId": pay.project_id, "plotNumber": p_lbl})

        return list(entries.values()), proj_ids

    def _build_unified_customers(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_filter_id: Optional[str] = None,
        ref_date: Optional[date] = None,
    ) -> List[Dict[str, Any]]:
        """
        Build a unified, deduplicated customer directory combining `crm_customers`
        and active `plot_bookings` strictly within `authorized_ids`.
        """
        if not authorized_ids:
            return []

        scope_ids = {project_filter_id} if project_filter_id else authorized_ids
        scope_list = list(scope_ids)
        proj_map = self.get_authorized_projects_map(db, scope_ids)

        crm_customers = self._fetch_authorized_crm_customers(db, scope_ids)
        payments = (
            db.query(CrmPayment)
            .filter(CrmPayment.project_id.in_(scope_list))
            .order_by(CrmPayment.created_at.desc())
            .all()
        )
        bookings = (
            db.query(PlotBooking)
            .options(joinedload(PlotBooking.plot))
            .filter(PlotBooking.project_id.in_(scope_list))
            .order_by(PlotBooking.booking_date.desc())
            .all()
        )

        # Group payments by customer_id and by lowercase customer_name
        pays_by_cid: Dict[str, List[CrmPayment]] = {}
        pays_by_name: Dict[str, List[CrmPayment]] = {}
        for p in payments:
            if p.customer_id:
                pays_by_cid.setdefault(p.customer_id, []).append(p)
            if p.customer_name:
                pays_by_name.setdefault(p.customer_name.strip().lower(), []).append(p)

        # Group active bookings by (name_lower, phone_norm) and name_lower
        bookings_by_identity: Dict[Tuple[str, str], List[PlotBooking]] = {}
        bookings_by_name: Dict[str, List[PlotBooking]] = {}
        for b in bookings:
            if (b.booking_status or "").strip().upper() in CANCELLED_BOOKING_STATUSES:
                continue
            n_key = (b.customer_name or "").strip().lower()
            p_key = normalize_phone(b.customer_phone)
            bookings_by_identity.setdefault((n_key, p_key), []).append(b)
            bookings_by_name.setdefault(n_key, []).append(b)

        unified: List[Dict[str, Any]] = []
        matched_booking_ids: Set[str] = set()

        for c in crm_customers:
            c_pays = list({p.id: p for p in pays_by_cid.get(c.id, [])}.values())
            plot_entries, cust_proj_ids = self._customer_authorized_plots(c, scope_ids, c_pays)
            if project_filter_id and project_filter_id not in cust_proj_ids:
                continue

            # Match PlotBookings for this CRM customer
            n_key = (c.name or "").strip().lower()
            p_key = normalize_phone(c.phone)
            cust_bookings = bookings_by_identity.get((n_key, p_key), [])
            if not cust_bookings and n_key:
                cust_bookings = [
                    b for b in bookings_by_name.get(n_key, [])
                    if b.project_id in scope_ids
                ]
            for b in cust_bookings:
                matched_booking_ids.add(b.id)
                if b.plot and b.plot.plot_number:
                    key_tup = (b.project_id, normalize_plot_key(b.plot.plot_number))
                    if not any(
                        e["projectId"] == key_tup[0] and normalize_plot_key(e["plotNumber"]) == key_tup[1]
                        for e in plot_entries
                    ):
                        plot_entries.append({"projectId": b.project_id, "plotNumber": b.plot.plot_number})

            fin = self._reconcile_customer_financials(
                crm_customer=c,
                bookings=cust_bookings,
                payments=c_pays,
                scope_ids=scope_ids,
                ref_date=ref_date,
            )

            pan_status, pan_masked = mask_pan(c.pan)
            aadhar_status, aadhar_masked = mask_aadhar(c.aadhar)
            primary_proj_id = c.project_id if c.project_id in proj_map else (next(iter(cust_proj_ids), None))

            unified.append({
                "id": c.id,
                "source": "crm_customers",
                "name": c.name,
                "phone": c.phone or "",
                "email": c.email or "",
                "city": c.city or "",
                "primaryProjectId": primary_proj_id,
                "primaryProjectName": proj_map[primary_proj_id].name if primary_proj_id and primary_proj_id in proj_map else None,
                "projectIds": sorted(cust_proj_ids),
                "projectNames": [proj_map[pid].name for pid in sorted(cust_proj_ids) if pid in proj_map],
                "assignedPlots": [e["plotNumber"] for e in plot_entries],
                "plotEntries": [
                    {**e, "projectName": proj_map[e["projectId"]].name if e["projectId"] in proj_map else e["projectId"]}
                    for e in plot_entries
                ],
                "brokerId": c.broker_id,
                "brokerName": c.broker_name,
                "status": c.status or "Active",
                "agreementStatus": c.agreement_status or "Not Set",
                "paymentStatus": c.payment_status or "Not Set",
                "bookingDate": c.booking_date,
                "kyc": {
                    "panStatus": pan_status,
                    "panMasked": pan_masked,
                    "aadharStatus": aadhar_status,
                    "aadharMasked": aadhar_masked,
                },
                **fin,
            })

        # Add booking-only customers (present in `plot_bookings` without a `crm_customers` row)
        booking_groups: Dict[Tuple[str, str], List[PlotBooking]] = {}
        for b in bookings:
            if b.id in matched_booking_ids:
                continue
            if (b.booking_status or "").strip().upper() in CANCELLED_BOOKING_STATUSES:
                continue
            n_key = (b.customer_name or "").strip().lower()
            p_key = normalize_phone(b.customer_phone)
            booking_groups.setdefault((n_key, p_key), []).append(b)

        for (n_key, _p_key), b_list in booking_groups.items():
            rep = b_list[0]
            cust_pays = [p for p in pays_by_name.get(n_key, []) if p.project_id in scope_ids]
            fin = self._reconcile_customer_financials(
                crm_customer=None,
                bookings=b_list,
                payments=cust_pays,
                scope_ids=scope_ids,
                ref_date=ref_date,
            )
            p_ids = sorted({b.project_id for b in b_list if b.project_id in proj_map})
            plot_entries = [
                {
                    "projectId": b.project_id,
                    "projectName": proj_map[b.project_id].name if b.project_id in proj_map else b.project_id,
                    "plotNumber": b.plot.plot_number if b.plot else b.plot_id,
                }
                for b in b_list
            ]
            unified.append({
                "id": f"booking_customer:{rep.id}",
                "bookingIds": [b.id for b in b_list],
                "source": "plot_bookings",
                "name": rep.customer_name,
                "phone": rep.customer_phone or "",
                "email": rep.customer_email or "",
                "city": "",
                "primaryProjectId": rep.project_id,
                "primaryProjectName": proj_map[rep.project_id].name if rep.project_id in proj_map else None,
                "projectIds": p_ids,
                "projectNames": [proj_map[pid].name for pid in p_ids if pid in proj_map],
                "assignedPlots": [e["plotNumber"] for e in plot_entries],
                "plotEntries": plot_entries,
                "brokerId": None,
                "brokerName": None,
                "status": "Active",
                "agreementStatus": "Booking Recorded",
                "paymentStatus": rep.payment_status,
                "bookingDate": rep.booking_date.date().isoformat() if rep.booking_date else None,
                "kyc": {
                    "panStatus": "UNAVAILABLE_ON_BOOKING",
                    "panMasked": "Not stored on PlotBooking",
                    "aadharStatus": "UNAVAILABLE_ON_BOOKING",
                    "aadharMasked": "Not stored on PlotBooking",
                },
                **fin,
            })

        return unified

    def _reconcile_customer_financials(
        self,
        *,
        crm_customer: Optional[CrmCustomer],
        bookings: List[PlotBooking],
        payments: List[CrmPayment],
        scope_ids: Set[str],
        ref_date: Optional[date] = None,
    ) -> Dict[str, Any]:
        """
        Compute non-double-counted financial totals for a customer within `scope_ids`.
        Distinguishes totalBookingValue, paidAmount, pendingAmount, overdueAmount,
        and non-revenue transactions (refunded/reversed/cancelled/failed).
        """
        scoped_payments = [p for p in payments if p.project_id in scope_ids]
        scoped_bookings = [
            b for b in bookings
            if b.project_id in scope_ids
            and (b.booking_status or "").strip().upper() not in CANCELLED_BOOKING_STATUSES
        ]

        # Group by (project_id, plot_key) to avoid double counting PlotBooking vs CrmPayment
        unit_bookings: Dict[Tuple[str, str], PlotBooking] = {}
        for b in scoped_bookings:
            pno = b.plot.plot_number if b.plot else b.plot_id
            unit_bookings[(b.project_id, normalize_plot_key(pno))] = b

        unit_payments: Dict[Tuple[str, str], List[CrmPayment]] = {}
        for p in scoped_payments:
            pno = p.plot_no or p.plot_id or "GENERAL"
            unit_payments.setdefault((p.project_id, normalize_plot_key(pno)), []).append(p)

        all_keys = set(unit_bookings.keys()) | set(unit_payments.keys())

        total_booking_value = Decimal("0.00")
        has_known_booking_value = False
        total_paid = Decimal("0.00")
        total_pending = Decimal("0.00")
        total_overdue = Decimal("0.00")
        overdue_determinable = True
        missing_due_date_pending = Decimal("0.00")
        refunded_reversed = Decimal("0.00")
        cancelled_amt = Decimal("0.00")
        failed_amt = Decimal("0.00")
        valid_tx_count = 0

        for key in all_keys:
            b = unit_bookings.get(key)
            p_list = unit_payments.get(key, [])

            crm_completed = Decimal("0.00")
            crm_pending = Decimal("0.00")
            crm_overdue = Decimal("0.00")
            crm_missing_due = Decimal("0.00")

            for p in p_list:
                amt = to_decimal(p.amount)
                cat = classify_payment_status(p.status)
                if cat == "COMPLETED":
                    crm_completed += amt
                    valid_tx_count += 1
                elif cat == "PENDING":
                    crm_pending += amt
                    ov = is_payment_overdue(p, ref_date=ref_date)
                    if ov is True:
                        crm_overdue += amt
                    elif ov is None:
                        crm_missing_due += amt
                elif cat == "REVERSED":
                    refunded_reversed += amt
                elif cat == "CANCELLED":
                    cancelled_amt += amt
                elif cat == "FAILED":
                    failed_amt += amt

            if b is not None:
                b_total = to_decimal(b.total_amount)
                b_paid = to_decimal(b.paid_amount)
                total_booking_value += b_total
                has_known_booking_value = True

                # Avoid double counting PlotBooking.paid_amount + CrmPayment Completed
                unit_paid = max(b_paid, crm_completed) if crm_completed > 0 else b_paid
                unit_pending = max(Decimal("0.00"), b_total - unit_paid)
                total_paid += unit_paid
                total_pending += unit_pending

                if crm_overdue > 0:
                    total_overdue += crm_overdue
                unscheduled_pending = max(Decimal("0.00"), unit_pending - crm_pending)
                unit_missing_due = crm_missing_due + unscheduled_pending
                if unit_missing_due > 0:
                    overdue_determinable = False
                    missing_due_date_pending += unit_missing_due
            else:
                total_paid += crm_completed
                total_pending += crm_pending
                total_overdue += crm_overdue
                if crm_missing_due > 0:
                    overdue_determinable = False
                    missing_due_date_pending += crm_missing_due

        # Fallback if customer has no bookings & no payments, only CrmCustomer.total_invested within primary project
        if not all_keys and crm_customer is not None and crm_customer.project_id in scope_ids:
            total_paid = to_decimal(crm_customer.total_invested)

        return {
            "totalBookingValueInr": money_float(total_booking_value) if has_known_booking_value else None,
            "paidAmountInr": money_float(total_paid),
            "pendingAmountInr": money_float(total_pending),
            "overdueAmountInr": money_float(total_overdue) if overdue_determinable or total_overdue > 0 else None,
            "overdueDeterminable": overdue_determinable,
            "pendingWithoutDueDateInr": money_float(missing_due_date_pending),
            "refundedOrReversedInr": money_float(refunded_reversed),
            "cancelledPaymentInr": money_float(cancelled_amt),
            "failedPaymentInr": money_float(failed_amt),
            "validTransactionCount": valid_tx_count,
            "activeBookingCount": len(scoped_bookings),
        }

    # ── Customer Operations ──────────────────────────────────────────────

    def search_customers(
        self,
        db: Session,
        authorized_ids: Set[str],
        query: Optional[str] = None,
        project_identifier: Optional[str] = None,
        payment_status_filter: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Dict[str, Any]:
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return err

        customers = self._build_unified_customers(
            db,
            authorized_ids,
            project_filter_id=proj.id if proj else None,
        )

        if query and query.strip():
            q = query.strip().lower()
            q_digits = re.sub(r"\D", "", q)
            filtered = []
            for c in customers:
                if (
                    q in (c.get("name") or "").lower()
                    or q in (c.get("city") or "").lower()
                    or q in (c.get("id") or "").lower()
                    or q in (c.get("email") or "").lower()
                    or (len(q_digits) >= 4 and q_digits in re.sub(r"\D", "", c.get("phone") or ""))
                    or any(q in str(pl).lower() for pl in (c.get("assignedPlots") or []))
                ):
                    filtered.append(c)
            customers = filtered

        if payment_status_filter and payment_status_filter.strip():
            pf = payment_status_filter.strip().upper()
            if pf == "PENDING":
                customers = [
                    c for c in customers
                    if (c.get("pendingAmountInr") or 0) > 0
                    or "PENDING" in (c.get("paymentStatus") or "").upper()
                    or "PARTIAL" in (c.get("paymentStatus") or "").upper()
                    or "AWAITING" in (c.get("paymentStatus") or "").upper()
                ]
            elif pf in {"PAID", "COMPLETED"}:
                customers = [
                    c for c in customers
                    if (c.get("pendingAmountInr") or 0) == 0
                    and (
                        (c.get("paidAmountInr") or 0) > 0
                        or "COMPLET" in (c.get("paymentStatus") or "").upper()
                        or "PAID" in (c.get("paymentStatus") or "").upper()
                    )
                ]
            else:
                customers = [c for c in customers if pf in (c.get("paymentStatus") or "").upper()]

        total_matching = len(customers)
        sliced = customers[offset : offset + limit]
        sources = [
            {
                "type": "customer",
                "id": c["id"],
                "name": c["name"],
                "projectId": c.get("primaryProjectId"),
                "projectName": c.get("primaryProjectName"),
            }
            for c in sliced
        ]
        return {
            "count": len(sliced),
            "totalMatching": total_matching,
            "offset": offset,
            "limit": limit,
            "hasMore": (offset + len(sliced)) < total_matching,
            "projectScope": {"id": proj.id, "name": proj.name} if proj else None,
            "customers": sliced,
            "sources": sources,
        }

    def _resolve_single_customer(
        self,
        db: Session,
        authorized_ids: Set[str],
        customer_identifier: str,
        project_identifier: Optional[str] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        ident = (customer_identifier or "").strip()
        if not ident:
            return None, {"error": "INVALID_INPUT", "message": "customer_identifier must not be empty."}

        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return None, err

        customers = self._build_unified_customers(
            db,
            authorized_ids,
            project_filter_id=proj.id if proj else None,
        )

        # Exact ID match
        for c in customers:
            if c["id"] == ident or ident in (c.get("bookingIds") or []):
                return c, None

        ident_low = ident.lower()
        exact_name = [c for c in customers if (c.get("name") or "").strip().lower() == ident_low]
        if len(exact_name) == 1:
            return exact_name[0], None
        if len(exact_name) > 1:
            return None, {
                "error": "AMBIGUOUS_CUSTOMER",
                "message": f"Multiple authorized customers match '{ident}'. Please specify by ID.",
                "candidates": [{"id": c["id"], "name": c["name"], "projects": c["projectNames"]} for c in exact_name[:10]],
            }

        partial = [c for c in customers if ident_low in (c.get("name") or "").strip().lower()]
        if len(partial) == 1:
            return partial[0], None
        if len(partial) > 1:
            return None, {
                "error": "AMBIGUOUS_CUSTOMER",
                "message": f"Multiple authorized customers match '{ident}'. Please specify which customer.",
                "candidates": [{"id": c["id"], "name": c["name"], "projects": c["projectNames"]} for c in partial[:10]],
            }

        # Check if customer exists in unauthorized project to fail closed safely
        exists_crm = db.query(CrmCustomer.id).filter(CrmCustomer.id == ident).first()
        if exists_crm is not None:
            return None, {
                "error": "UNAUTHORIZED",
                "message": "Access denied: you are not authorized to access this customer record.",
            }
        return None, {
            "error": "CUSTOMER_NOT_FOUND",
            "message": f"No authorized customer matching '{ident}' was found.",
        }

    def get_customer_details(
        self,
        db: Session,
        authorized_ids: Set[str],
        customer_identifier: str,
        project_identifier: Optional[str] = None,
    ) -> Dict[str, Any]:
        cust, err = self._resolve_single_customer(db, authorized_ids, customer_identifier, project_identifier)
        if err:
            return err
        return {
            "customer": cust,
            "sources": [
                {
                    "type": "customer",
                    "id": cust["id"],
                    "name": cust["name"],
                    "projectId": cust.get("primaryProjectId"),
                    "projectName": cust.get("primaryProjectName"),
                }
            ],
        }

    def get_customer_bookings(
        self,
        db: Session,
        authorized_ids: Set[str],
        customer_identifier: str,
        project_identifier: Optional[str] = None,
        include_cancelled: bool = True,
    ) -> Dict[str, Any]:
        cust, err = self._resolve_single_customer(db, authorized_ids, customer_identifier, project_identifier)
        if err:
            return err

        scope_ids = set(cust["projectIds"] or authorized_ids) & authorized_ids
        if project_identifier:
            proj, perr = self.resolve_project_filter(db, authorized_ids, project_identifier)
            if perr:
                return perr
            scope_ids = {proj.id} if proj else scope_ids

        proj_map = self.get_authorized_projects_map(db, authorized_ids)
        bookings_q = (
            db.query(PlotBooking)
            .options(joinedload(PlotBooking.plot))
            .filter(PlotBooking.project_id.in_(list(scope_ids or authorized_ids)))
            .order_by(PlotBooking.booking_date.desc())
            .all()
        )

        cust_name_low = cust["name"].strip().lower()
        cust_phone_norm = normalize_phone(cust.get("phone"))
        matched_bookings: List[Dict[str, Any]] = []
        seen_plot_keys: Set[Tuple[str, str]] = set()

        for b in bookings_q:
            b_status = (b.booking_status or "BOOKED").strip().upper()
            if not include_cancelled and b_status in CANCELLED_BOOKING_STATUSES:
                continue
            name_match = (b.customer_name or "").strip().lower() == cust_name_low
            phone_match = bool(cust_phone_norm and normalize_phone(b.customer_phone) == cust_phone_norm)
            id_match = b.id in (cust.get("bookingIds") or [])
            if not (id_match or name_match or phone_match):
                continue

            plot_no = b.plot.plot_number if b.plot else b.plot_id
            seen_plot_keys.add((b.project_id, normalize_plot_key(plot_no)))
            matched_bookings.append({
                "bookingId": b.id,
                "source": "plot_bookings",
                "projectId": b.project_id,
                "projectName": proj_map[b.project_id].name if b.project_id in proj_map else b.project_id,
                "plotId": b.plot_id,
                "plotNumber": plot_no,
                "plotStatus": b.plot.status if b.plot else None,
                "areaSqft": float(b.plot.calculated_area_sqft) if (b.plot and b.plot.calculated_area_sqft is not None) else None,
                "bookingStatus": b_status,
                "bookingDate": b.booking_date.isoformat() if b.booking_date else None,
                "totalAmountInr": money_float(to_decimal(b.total_amount)),
                "bookingAmountInr": money_float(to_decimal(b.booking_amount)),
                "paidAmountInr": money_float(to_decimal(b.paid_amount)),
                "remainingAmountInr": money_float(to_decimal(b.remaining_amount)),
                "paymentStatus": b.payment_status,
                "paymentMethod": b.payment_method,
                "transactionId": b.transaction_id,
            })

        # Include CRM plot assignments that do not have a PlotBooking row
        for entry in cust.get("plotEntries") or []:
            pid = entry["projectId"]
            pno = entry["plotNumber"]
            if pid not in (scope_ids or authorized_ids):
                continue
            if (pid, normalize_plot_key(pno)) in seen_plot_keys:
                continue
            plot_row = (
                db.query(ProjectPlot)
                .filter(ProjectPlot.project_id == pid, ProjectPlot.plot_number == pno)
                .first()
            )
            matched_bookings.append({
                "bookingId": None,
                "source": "crm_customers_plot_assignment",
                "projectId": pid,
                "projectName": proj_map[pid].name if pid in proj_map else pid,
                "plotId": plot_row.id if plot_row else None,
                "plotNumber": pno,
                "plotStatus": plot_row.status if plot_row else None,
                "areaSqft": float(plot_row.calculated_area_sqft) if (plot_row and plot_row.calculated_area_sqft is not None) else None,
                "bookingStatus": "ASSIGNED_IN_CRM",
                "bookingDate": cust.get("bookingDate"),
                "totalAmountInr": money_float(to_decimal(plot_row.base_price)) if (plot_row and plot_row.base_price is not None) else None,
                "bookingAmountInr": None,
                "paidAmountInr": None,
                "remainingAmountInr": None,
                "paymentStatus": cust.get("paymentStatus"),
                "paymentMethod": None,
                "transactionId": None,
            })

        sources = [
            {
                "type": "booking" if b.get("bookingId") else "plot",
                "id": b.get("bookingId") or b.get("plotId") or b.get("plotNumber"),
                "projectId": b["projectId"],
                "projectName": b["projectName"],
                "plotNumber": b["plotNumber"],
            }
            for b in matched_bookings
        ]
        return {
            "customer": {"id": cust["id"], "name": cust["name"]},
            "count": len(matched_bookings),
            "bookings": matched_bookings,
            "sources": sources,
        }

    def get_customer_payment_history(
        self,
        db: Session,
        authorized_ids: Set[str],
        customer_identifier: str,
        project_identifier: Optional[str] = None,
        status_filter: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> Dict[str, Any]:
        cust, err = self._resolve_single_customer(db, authorized_ids, customer_identifier, project_identifier)
        if err:
            return err

        scope_ids = authorized_ids
        if project_identifier:
            proj, perr = self.resolve_project_filter(db, authorized_ids, project_identifier)
            if perr:
                return perr
            scope_ids = {proj.id} if proj else authorized_ids

        proj_map = self.get_authorized_projects_map(db, scope_ids)
        q = db.query(CrmPayment).filter(CrmPayment.project_id.in_(list(scope_ids)))
        cust_name_low = cust["name"].strip().lower()
        rows = q.order_by(CrmPayment.created_at.desc()).all()

        matched: List[CrmPayment] = []
        for p in rows:
            if p.customer_id == cust["id"] or (p.customer_name or "").strip().lower() == cust_name_low:
                if status_filter and status_filter.strip():
                    sf = status_filter.strip().upper()
                    if classify_payment_status(p.status) != sf and (p.status or "").strip().upper() != sf:
                        continue
                matched.append(p)

        total_matching = len(matched)
        sliced = matched[offset : offset + limit]
        formatted = [self._serialize_payment_dto(p, proj_map) for p in sliced]

        completed_sum = sum((to_decimal(p.amount) for p in matched if classify_payment_status(p.status) == "COMPLETED"), Decimal("0.00"))
        pending_sum = sum((to_decimal(p.amount) for p in matched if classify_payment_status(p.status) == "PENDING"), Decimal("0.00"))
        overdue_sum = sum((to_decimal(p.amount) for p in matched if is_payment_overdue(p) is True), Decimal("0.00"))
        reversed_sum = sum((to_decimal(p.amount) for p in matched if classify_payment_status(p.status) == "REVERSED"), Decimal("0.00"))

        sources = [
            {
                "type": "payment",
                "id": p["id"],
                "receipt": p.get("receipt"),
                "transactionRef": p.get("transactionRef"),
                "projectId": p["projectId"],
                "projectName": p.get("projectName"),
                "plotNo": p.get("plotNo"),
            }
            for p in formatted
        ]
        return {
            "customer": {"id": cust["id"], "name": cust["name"]},
            "count": len(formatted),
            "totalMatching": total_matching,
            "offset": offset,
            "limit": limit,
            "hasMore": (offset + len(formatted)) < total_matching,
            "summary": {
                "completedTransactionsInr": money_float(completed_sum),
                "pendingTransactionsInr": money_float(pending_sum),
                "overdueTransactionsInr": money_float(overdue_sum),
                "refundedOrReversedInr": money_float(reversed_sum),
                "bookingPaidInr": cust.get("paidAmountInr"),
                "bookingPendingInr": cust.get("pendingAmountInr"),
            },
            "payments": formatted,
            "sources": sources,
        }

    def _serialize_payment_dto(self, p: CrmPayment, proj_map: Dict[str, Project]) -> Dict[str, Any]:
        ov = is_payment_overdue(p)
        return {
            "id": p.id,
            "customerId": p.customer_id,
            "customerName": p.customer_name or "",
            "projectId": p.project_id,
            "projectName": proj_map[p.project_id].name if p.project_id in proj_map else p.project_id,
            "plotId": p.plot_id or p.plot_no,
            "plotNo": p.plot_no or p.plot_id,
            "amountInr": money_float(to_decimal(p.amount)),
            "type": p.type,
            "method": p.method,
            "status": p.status,
            "statusCategory": classify_payment_status(p.status),
            "isOverdue": ov,
            "dueDate": p.due_date,
            "paidDate": p.paid_date,
            "receipt": p.receipt,
            "transactionRef": p.transaction_ref,
            "brokerId": p.broker_id,
            "brokerName": p.broker_name,
            "autoFromPlotSale": bool(p.auto_from_plot_sale),
            "bankName": p.bank_name,
        }

    # ── Payment & Collection Operations ──────────────────────────────────

    def get_booking_payment_summary(
        self,
        db: Session,
        authorized_ids: Set[str],
        booking_id: Optional[str] = None,
        project_identifier: Optional[str] = None,
        plot_identifier: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not booking_id and not (project_identifier and plot_identifier):
            return {
                "error": "INVALID_INPUT",
                "message": "Provide either booking_id OR both project_identifier and plot_identifier.",
            }

        booking: Optional[PlotBooking] = None
        if booking_id:
            booking = (
                db.query(PlotBooking)
                .options(joinedload(PlotBooking.plot))
                .filter(PlotBooking.id == booking_id.strip())
                .first()
            )
            if not booking:
                return {"error": "BOOKING_NOT_FOUND", "message": f"Booking '{booking_id}' was not found."}
            if booking.project_id not in authorized_ids:
                return {
                    "error": "UNAUTHORIZED",
                    "message": "Access denied: you are not authorized to access this booking's project.",
                }
        else:
            proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
            if err:
                return err
            target_key = normalize_plot_key(plot_identifier)
            candidates = (
                db.query(PlotBooking)
                .options(joinedload(PlotBooking.plot))
                .filter(PlotBooking.project_id == proj.id)
                .order_by(PlotBooking.created_at.desc())
                .all()
            )
            for b in candidates:
                pno = b.plot.plot_number if b.plot else b.plot_id
                if normalize_plot_key(pno) == target_key or b.plot_id == plot_identifier.strip():
                    booking = b
                    break
            if not booking:
                return {
                    "error": "BOOKING_NOT_FOUND",
                    "message": f"No booking found for plot '{plot_identifier}' in project '{proj.name}'.",
                }

        proj_map = self.get_authorized_projects_map(db, {booking.project_id})
        proj_name = proj_map[booking.project_id].name if booking.project_id in proj_map else booking.project_id
        plot_no = booking.plot.plot_number if booking.plot else booking.plot_id
        plot_key = normalize_plot_key(plot_no)

        all_proj_payments = (
            db.query(CrmPayment)
            .filter(CrmPayment.project_id == booking.project_id)
            .order_by(CrmPayment.created_at.desc())
            .all()
        )
        matching_pays = [
            p for p in all_proj_payments
            if normalize_plot_key(p.plot_no or p.plot_id) == plot_key or p.plot_id == booking.plot_id
        ]

        b_status = (booking.booking_status or "BOOKED").strip().upper()
        is_cancelled = b_status in CANCELLED_BOOKING_STATUSES
        booking_val = to_decimal(booking.total_amount)
        booking_paid_recorded = to_decimal(booking.paid_amount)

        crm_completed = Decimal("0.00")
        crm_pending = Decimal("0.00")
        crm_overdue = Decimal("0.00")
        crm_refunded = Decimal("0.00")
        crm_cancelled = Decimal("0.00")
        crm_failed = Decimal("0.00")
        missing_due = False
        warnings: List[str] = []
        seen_refs: Set[str] = set()

        for p in matching_pays:
            amt = to_decimal(p.amount)
            cat = classify_payment_status(p.status)
            if p.transaction_ref and cat == "COMPLETED":
                ref_norm = p.transaction_ref.strip().upper()
                if ref_norm in seen_refs:
                    warnings.append(f"Duplicate transaction_ref '{p.transaction_ref}' detected on plot {plot_no}.")
                seen_refs.add(ref_norm)

            if cat == "COMPLETED":
                crm_completed += amt
            elif cat == "PENDING":
                crm_pending += amt
                ov = is_payment_overdue(p)
                if ov is True:
                    crm_overdue += amt
                elif ov is None:
                    missing_due = True
            elif cat == "REVERSED":
                crm_refunded += amt
            elif cat == "CANCELLED":
                crm_cancelled += amt
            elif cat == "FAILED":
                crm_failed += amt

        if is_cancelled:
            warnings.append("Booking status is CANCELLED; excluded from active booking value and pending receivables.")
            successful_paid = crm_completed
            pending_amt = Decimal("0.00")
            completion_pct = None
            overdue_amt: Optional[float] = 0.0
            overdue_determinable = True
        else:
            if crm_completed > 0:
                if crm_completed != booking_paid_recorded and booking_paid_recorded > 0:
                    warnings.append(
                        f"Booking paid_amount (₹{money_float(booking_paid_recorded):,.2f}) differs from CrmPayment completed sum (₹{money_float(crm_completed):,.2f}); using max without double-counting."
                    )
                successful_paid = max(booking_paid_recorded, crm_completed)
            else:
                successful_paid = booking_paid_recorded

            pending_amt = max(Decimal("0.00"), booking_val - successful_paid)
            completion_pct = round(float((successful_paid / booking_val) * Decimal("100")), 2) if booking_val > 0 else None

            unscheduled_pending = max(Decimal("0.00"), pending_amt - crm_pending)
            if pending_amt == 0:
                overdue_amt = 0.0
                overdue_determinable = True
            elif not missing_due and unscheduled_pending == 0:
                overdue_amt = money_float(crm_overdue)
                overdue_determinable = True
            else:
                overdue_amt = None
                overdue_determinable = False
                warnings.append(
                    "Overdue amount cannot be determined reliably because no installment due_date records cover the remaining balance."
                )

        return {
            "bookingId": booking.id,
            "projectId": booking.project_id,
            "projectName": proj_name,
            "plotId": booking.plot_id,
            "plotNumber": plot_no,
            "customerName": booking.customer_name,
            "bookingStatus": b_status,
            "paymentStatus": booking.payment_status,
            "bookingValueInr": money_float(booking_val) if not is_cancelled else 0.0,
            "cancelledBookingValueInr": money_float(booking_val) if is_cancelled else 0.0,
            "successfulPaymentsInr": money_float(successful_paid),
            "pendingAmountInr": money_float(pending_amt),
            "overdueAmountInr": overdue_amt,
            "overdueDeterminable": overdue_determinable,
            "completionPercent": completion_pct,
            "refundedOrReversedInr": money_float(crm_refunded),
            "cancelledPaymentsInr": money_float(crm_cancelled),
            "failedPaymentsInr": money_float(crm_failed),
            "transactions": [self._serialize_payment_dto(p, proj_map) for p in matching_pays],
            "warnings": warnings,
            "calculationDetails": {
                "formula": "pendingAmount = max(0, bookingValue - max(booking.paid_amount, sum(completed CrmPayment)))",
                "excludedStatuses": sorted(CANCELLED_PAYMENT_STATUSES | FAILED_PAYMENT_STATUSES | REVERSED_PAYMENT_STATUSES),
                "timezone": "Asia/Kolkata (UTC+05:30)",
            },
            "sources": [
                {
                    "type": "booking",
                    "id": booking.id,
                    "projectId": booking.project_id,
                    "projectName": proj_name,
                    "plotNumber": plot_no,
                }
            ],
        }

    def search_pending_payments(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_identifier: Optional[str] = None,
        customer_identifier: Optional[str] = None,
        overdue_only: bool = False,
        due_before: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> Dict[str, Any]:
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return err

        cust_filter: Optional[Dict[str, Any]] = None
        if customer_identifier:
            cust_filter, cerr = self._resolve_single_customer(db, authorized_ids, customer_identifier, project_identifier)
            if cerr:
                return cerr

        due_cutoff = parse_iso_date(due_before) if due_before else None
        if due_before and due_cutoff is None:
            return {"error": "INVALID_INPUT", "message": f"Invalid due_before date '{due_before}'. Use YYYY-MM-DD."}

        scope_ids = {proj.id} if proj else authorized_ids
        if not scope_ids:
            return {"count": 0, "totalMatching": 0, "pendingPayments": [], "sources": []}

        proj_map = self.get_authorized_projects_map(db, scope_ids)
        rows = (
            db.query(CrmPayment)
            .filter(CrmPayment.project_id.in_(list(scope_ids)))
            .order_by(CrmPayment.due_date.asc().nullslast(), CrmPayment.created_at.desc())
            .all()
        )

        items: List[Dict[str, Any]] = []
        matched_booking_keys: Set[Tuple[str, str]] = set()
        for p in rows:
            if classify_payment_status(p.status) != "PENDING":
                continue
            if cust_filter:
                c_name_low = cust_filter["name"].strip().lower()
                if p.customer_id != cust_filter["id"] and (p.customer_name or "").strip().lower() != c_name_low:
                    continue

            ov = is_payment_overdue(p)
            if overdue_only and ov is not True:
                continue
            if due_cutoff:
                p_due = parse_iso_date(p.due_date)
                if p_due is None or p_due > due_cutoff:
                    continue

            p_lbl = p.plot_no or p.plot_id or ""
            matched_booking_keys.add((p.project_id, normalize_plot_key(p_lbl)))
            items.append({
                "recordSource": "crm_payments",
                **self._serialize_payment_dto(p, proj_map),
                "pendingAmountInr": money_float(to_decimal(p.amount)),
            })

        # Also include active PlotBookings with remaining_amount > 0 not already represented by pending CrmPayments
        if not overdue_only and not due_cutoff:
            bookings = (
                db.query(PlotBooking)
                .options(joinedload(PlotBooking.plot))
                .filter(PlotBooking.project_id.in_(list(scope_ids)))
                .order_by(PlotBooking.booking_date.desc())
                .all()
            )
            for b in bookings:
                if (b.booking_status or "").strip().upper() in CANCELLED_BOOKING_STATUSES:
                    continue
                if cust_filter:
                    if (b.customer_name or "").strip().lower() != cust_filter["name"].strip().lower():
                        continue
                rem = max(Decimal("0.00"), to_decimal(b.total_amount) - to_decimal(b.paid_amount))
                if rem <= 0:
                    continue
                p_no = b.plot.plot_number if b.plot else b.plot_id
                if (b.project_id, normalize_plot_key(p_no)) in matched_booking_keys:
                    continue
                items.append({
                    "recordSource": "plot_bookings",
                    "id": b.id,
                    "bookingId": b.id,
                    "customerId": None,
                    "customerName": b.customer_name,
                    "projectId": b.project_id,
                    "projectName": proj_map[b.project_id].name if b.project_id in proj_map else b.project_id,
                    "plotId": b.plot_id,
                    "plotNo": p_no,
                    "amountInr": money_float(rem),
                    "pendingAmountInr": money_float(rem),
                    "totalBookingValueInr": money_float(to_decimal(b.total_amount)),
                    "paidAmountInr": money_float(to_decimal(b.paid_amount)),
                    "type": "Booking Balance",
                    "method": b.payment_method,
                    "status": b.payment_status,
                    "statusCategory": "PENDING",
                    "isOverdue": None,
                    "dueDate": None,
                    "paidDate": None,
                    "receipt": None,
                    "transactionRef": b.transaction_id,
                })

        total_matching = len(items)
        total_pending_val = sum((to_decimal(x["pendingAmountInr"]) for x in items), Decimal("0.00"))
        sliced = items[offset : offset + limit]
        sources = [
            {
                "type": "payment" if x["recordSource"] == "crm_payments" else "booking",
                "id": x["id"],
                "projectId": x["projectId"],
                "projectName": x["projectName"],
                "plotNo": x.get("plotNo"),
            }
            for x in sliced
        ]
        return {
            "count": len(sliced),
            "totalMatching": total_matching,
            "totalPendingAmountInr": money_float(total_pending_val),
            "offset": offset,
            "limit": limit,
            "hasMore": (offset + len(sliced)) < total_matching,
            "overdueOnly": overdue_only,
            "pendingPayments": sliced,
            "sources": sources,
        }

    def get_payment_details(
        self,
        db: Session,
        authorized_ids: Set[str],
        payment_identifier: str,
    ) -> Dict[str, Any]:
        ident = (payment_identifier or "").strip()
        if not ident:
            return {"error": "INVALID_INPUT", "message": "payment_identifier must not be empty."}

        payment = (
            db.query(CrmPayment)
            .filter(
                or_(
                    CrmPayment.id == ident,
                    CrmPayment.receipt == ident,
                    CrmPayment.transaction_ref == ident,
                )
            )
            .first()
        )
        if not payment:
            return {"error": "PAYMENT_NOT_FOUND", "message": f"No payment record matching '{ident}' was found."}
        if payment.project_id not in authorized_ids:
            return {
                "error": "UNAUTHORIZED",
                "message": "Access denied: you are not authorized to access this payment record.",
            }

        proj_map = self.get_authorized_projects_map(db, {payment.project_id})
        dto = self._serialize_payment_dto(payment, proj_map)
        dto["notes"] = payment.notes or ""
        return {
            "payment": dto,
            "sources": [
                {
                    "type": "payment",
                    "id": dto["id"],
                    "receipt": dto.get("receipt"),
                    "transactionRef": dto.get("transactionRef"),
                    "projectId": dto["projectId"],
                    "projectName": dto.get("projectName"),
                    "plotNo": dto.get("plotNo"),
                }
            ],
        }

    def get_project_collection_summary(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_identifier: str,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return err

        try:
            s_date, e_date, period_label = resolve_period_bounds(period, start_date, end_date)
        except ValueError as exc:
            return {"error": "INVALID_DATE_RANGE", "message": str(exc)}

        return self._compute_project_collection_summary(db, proj, s_date, e_date, period_label)

    def _compute_project_collection_summary(
        self,
        db: Session,
        proj: Project,
        s_date: Optional[date],
        e_date: Optional[date],
        period_label: str,
    ) -> Dict[str, Any]:
        bookings = (
            db.query(PlotBooking)
            .options(joinedload(PlotBooking.plot))
            .filter(PlotBooking.project_id == proj.id)
            .all()
        )
        payments = (
            db.query(CrmPayment)
            .filter(CrmPayment.project_id == proj.id)
            .all()
        )

        has_date_filter = s_date is not None or e_date is not None
        warnings: List[str] = []

        # If a date range is applied, compute period-filtered valid collections from dated payments & bookings
        if has_date_filter:
            valid_period_collection = Decimal("0.00")
            valid_tx_count = 0
            undated_excluded = 0
            refunded_period = Decimal("0.00")
            cancelled_period = Decimal("0.00")
            failed_period = Decimal("0.00")

            all_crm_paid_plots = {
                normalize_plot_key(p.plot_no or p.plot_id)
                for p in payments
                if classify_payment_status(p.status) == "COMPLETED" and (p.plot_no or p.plot_id)
            }
            for p in payments:
                cat = classify_payment_status(p.status)
                tx_date = parse_iso_date(p.paid_date) or parse_iso_date(p.created_at)
                if tx_date is None:
                    undated_excluded += 1
                    continue
                if s_date and tx_date < s_date:
                    continue
                if e_date and tx_date > e_date:
                    continue
                amt = to_decimal(p.amount)
                if cat == "COMPLETED":
                    valid_period_collection += amt
                    valid_tx_count += 1
                elif cat == "REVERSED":
                    refunded_period += amt
                elif cat == "CANCELLED":
                    cancelled_period += amt
                elif cat == "FAILED":
                    failed_period += amt

            # Include PlotBookings inside date range ONLY if that plot has no Completed CrmPayment record
            for b in bookings:
                if (b.booking_status or "").strip().upper() in CANCELLED_BOOKING_STATUSES:
                    continue
                p_key = normalize_plot_key(b.plot.plot_number if b.plot else b.plot_id)
                if p_key in all_crm_paid_plots:
                    continue
                b_date = parse_iso_date(b.booking_date)
                if b_date is None:
                    continue
                if s_date and b_date < s_date:
                    continue
                if e_date and b_date > e_date:
                    continue
                paid_amt = to_decimal(b.paid_amount)
                if paid_amt > 0:
                    valid_period_collection += paid_amt
                    valid_tx_count += 1

            if undated_excluded > 0:
                warnings.append(f"{undated_excluded} payment record(s) lacked a valid date and were excluded from the date-filtered collection.")

            return {
                "projectId": proj.id,
                "projectName": proj.name,
                "dateRangeApplied": period_label,
                "totalValidCollectionInr": money_float(valid_period_collection),
                "validTransactionCount": valid_tx_count,
                "totalBookingValueInr": None,
                "pendingAmountInr": None,
                "overdueAmountInr": None,
                "overdueDeterminable": False,
                "refundedOrReversedInr": money_float(refunded_period),
                "cancelledPaymentsInr": money_float(cancelled_period),
                "failedPaymentsInr": money_float(failed_period),
                "warnings": warnings,
                "calculationDetails": {
                    "scope": "Date-bounded successful collections only (IST Asia/Kolkata).",
                    "includedStatuses": sorted(COMPLETED_PAYMENT_STATUSES),
                    "excludedStatuses": sorted(CANCELLED_PAYMENT_STATUSES | FAILED_PAYMENT_STATUSES | REVERSED_PAYMENT_STATUSES),
                    "dateRange": period_label,
                },
                "sources": [{"type": "project", "id": proj.id, "name": proj.name}],
            }

        # Full-project cumulative reconciliation (no date filter)
        unit_bookings: Dict[str, PlotBooking] = {}
        cancelled_bookings_count = 0
        cancelled_bookings_value = Decimal("0.00")
        for b in bookings:
            if (b.booking_status or "").strip().upper() in CANCELLED_BOOKING_STATUSES:
                cancelled_bookings_count += 1
                cancelled_bookings_value += to_decimal(b.total_amount)
                continue
            p_key = normalize_plot_key(b.plot.plot_number if b.plot else b.plot_id)
            unit_bookings[p_key] = b

        unit_payments: Dict[str, List[CrmPayment]] = {}
        for p in payments:
            p_key = normalize_plot_key(p.plot_no or p.plot_id or f"UNPLOTTED_{p.id}")
            unit_payments.setdefault(p_key, []).append(p)

        all_units = set(unit_bookings.keys()) | set(unit_payments.keys())
        total_booking_val = Decimal("0.00")
        total_collected = Decimal("0.00")
        total_pending = Decimal("0.00")
        total_overdue = Decimal("0.00")
        overdue_determinable = True
        pending_without_due_date = Decimal("0.00")
        refunded_reversed = Decimal("0.00")
        cancelled_pay = Decimal("0.00")
        failed_pay = Decimal("0.00")
        valid_tx_count = 0

        for u_key in all_units:
            b = unit_bookings.get(u_key)
            p_list = unit_payments.get(u_key, [])

            crm_completed = Decimal("0.00")
            crm_pending = Decimal("0.00")
            crm_overdue = Decimal("0.00")
            crm_missing_due = Decimal("0.00")

            for p in p_list:
                amt = to_decimal(p.amount)
                cat = classify_payment_status(p.status)
                if cat == "COMPLETED":
                    crm_completed += amt
                    valid_tx_count += 1
                elif cat == "PENDING":
                    crm_pending += amt
                    ov = is_payment_overdue(p)
                    if ov is True:
                        crm_overdue += amt
                    elif ov is None:
                        crm_missing_due += amt
                elif cat == "REVERSED":
                    refunded_reversed += amt
                elif cat == "CANCELLED":
                    cancelled_pay += amt
                elif cat == "FAILED":
                    failed_pay += amt

            if b is not None:
                b_total = to_decimal(b.total_amount)
                b_paid = to_decimal(b.paid_amount)
                total_booking_val += b_total
                unit_collected = max(b_paid, crm_completed) if crm_completed > 0 else b_paid
                if crm_completed > 0 and b_paid > 0 and crm_completed != b_paid:
                    warnings.append(
                        f"Plot {b.plot.plot_number if b.plot else b.plot_id}: PlotBooking paid_amount differs from CrmPayment completed sum; reconciled via max without double-counting."
                    )
                unit_pending = max(Decimal("0.00"), b_total - unit_collected)
                total_collected += unit_collected
                total_pending += unit_pending
                if crm_completed == 0 and b_paid > 0:
                    valid_tx_count += 1
                if crm_overdue > 0:
                    total_overdue += crm_overdue
                unscheduled_pending = max(Decimal("0.00"), unit_pending - crm_pending)
                unit_missing_due = crm_missing_due + unscheduled_pending
                if unit_missing_due > 0:
                    overdue_determinable = False
                    pending_without_due_date += unit_missing_due
            else:
                total_collected += crm_completed
                total_pending += crm_pending
                total_overdue += crm_overdue
                if crm_missing_due > 0:
                    overdue_determinable = False
                    pending_without_due_date += crm_missing_due

        if not overdue_determinable:
            warnings.append(
                f"₹{money_float(pending_without_due_date):,.2f} of pending receivables lacks installment due dates, so total overdue may be understated or not determinable."
            )

        completion_pct = (
            round(float((total_collected / total_booking_val) * Decimal("100")), 2)
            if total_booking_val > 0
            else None
        )

        return {
            "projectId": proj.id,
            "projectName": proj.name,
            "dateRangeApplied": period_label,
            "activeBookingsCount": len(unit_bookings),
            "cancelledBookingsCount": cancelled_bookings_count,
            "cancelledBookingValueInr": money_float(cancelled_bookings_value),
            "totalBookingValueInr": money_float(total_booking_val),
            "totalValidCollectionInr": money_float(total_collected),
            "pendingAmountInr": money_float(total_pending),
            "overdueAmountInr": money_float(total_overdue) if overdue_determinable or total_overdue > 0 else None,
            "overdueDeterminable": overdue_determinable,
            "pendingWithoutDueDateInr": money_float(pending_without_due_date),
            "collectionCompletionPercent": completion_pct,
            "validTransactionCount": valid_tx_count,
            "refundedOrReversedInr": money_float(refunded_reversed),
            "cancelledPaymentsInr": money_float(cancelled_pay),
            "failedPaymentsInr": money_float(failed_pay),
            "warnings": warnings,
            "calculationDetails": {
                "formula": "Reconciled per plot: max(PlotBooking.paid_amount, sum(Completed CrmPayment)) without double-counting; pending = max(0, totalBookingValue - collected) + scheduled pending CrmPayments without PlotBooking.",
                "includedBookingStatuses": ["BOOKED / active (excluding CANCELLED)"],
                "includedPaymentStatuses": sorted(COMPLETED_PAYMENT_STATUSES),
                "excludedStatuses": sorted(CANCELLED_PAYMENT_STATUSES | FAILED_PAYMENT_STATUSES | REVERSED_PAYMENT_STATUSES),
                "timezone": "Asia/Kolkata (UTC+05:30)",
            },
            "sources": [{"type": "project", "id": proj.id, "name": proj.name}],
        }

    def compare_project_collections(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_identifiers: Optional[List[str]] = None,
        period: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        try:
            s_date, e_date, period_label = resolve_period_bounds(period, start_date, end_date)
        except ValueError as exc:
            return {"error": "INVALID_DATE_RANGE", "message": str(exc)}

        target_projects: List[Project] = []
        if project_identifiers:
            for ident in project_identifiers:
                proj, err = self.resolve_project_filter(db, authorized_ids, ident)
                if err:
                    return err
                if proj and all(p.id != proj.id for p in target_projects):
                    target_projects.append(proj)
        else:
            proj_map = self.get_authorized_projects_map(db, authorized_ids)
            target_projects = sorted(proj_map.values(), key=lambda p: (p.name or "").lower())

        comparisons = [
            self._compute_project_collection_summary(db, p, s_date, e_date, period_label)
            for p in target_projects
        ]
        comparisons.sort(key=lambda x: x.get("totalValidCollectionInr") or 0.0, reverse=True)

        grand_collected = sum((to_decimal(c.get("totalValidCollectionInr")) for c in comparisons), Decimal("0.00"))
        grand_pending = sum((to_decimal(c.get("pendingAmountInr")) for c in comparisons if c.get("pendingAmountInr") is not None), Decimal("0.00"))

        return {
            "count": len(comparisons),
            "dateRangeApplied": period_label,
            "totalCollectedAcrossProjectsInr": money_float(grand_collected),
            "totalPendingAcrossProjectsInr": money_float(grand_pending) if (s_date is None and e_date is None) else None,
            "projects": comparisons,
            "sources": [{"type": "project", "id": c["projectId"], "name": c["projectName"]} for c in comparisons],
        }

    # ── Broker & Sales Operations ────────────────────────────────────────

    def _compute_broker_metrics(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_filter_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if not authorized_ids:
            return []

        scope_ids = {project_filter_id} if project_filter_id else authorized_ids
        scope_list = list(scope_ids)
        proj_map = self.get_authorized_projects_map(db, scope_ids)

        brokers = db.query(CrmBroker).order_by(CrmBroker.name.asc()).all()
        customers = self._build_unified_customers(db, scope_ids, project_filter_id=project_filter_id)
        payments = (
            db.query(CrmPayment)
            .filter(CrmPayment.project_id.in_(scope_list))
            .all()
        )
        plots = (
            db.query(ProjectPlot)
            .filter(ProjectPlot.project_id.in_(scope_list))
            .all()
        )
        plot_price_map: Dict[Tuple[str, str], Decimal] = {}
        for pl in plots:
            if pl.base_price is not None:
                plot_price_map[(pl.project_id, normalize_plot_key(pl.plot_number))] = to_decimal(pl.base_price)

        bookings = (
            db.query(PlotBooking)
            .options(joinedload(PlotBooking.plot))
            .filter(PlotBooking.project_id.in_(scope_list))
            .all()
        )
        booking_val_map: Dict[Tuple[str, str], Decimal] = {}
        for b in bookings:
            if (b.booking_status or "").strip().upper() in CANCELLED_BOOKING_STATUSES:
                continue
            pno = b.plot.plot_number if b.plot else b.plot_id
            booking_val_map[(b.project_id, normalize_plot_key(pno))] = to_decimal(b.total_amount)

        results: List[Dict[str, Any]] = []
        for b in brokers:
            b_id = b.id
            b_name_low = (b.name or "").strip().lower()

            referred_custs = [
                c for c in customers
                if c.get("brokerId") == b_id
                or (b_name_low and (c.get("brokerName") or "").strip().lower() == b_name_low)
            ]
            referred_cust_ids = {c["id"] for c in referred_custs}

            broker_pays = [
                p for p in payments
                if p.broker_id == b_id
                or (not p.broker_id and b_name_low and (p.broker_name or "").strip().lower() == b_name_low)
                or (not p.broker_id and not (p.broker_name or "").strip() and p.customer_id and p.customer_id in referred_cust_ids)
            ]

            deal_keys: Set[Tuple[str, str]] = set()
            for c in referred_custs:
                for pe in c.get("plotEntries") or []:
                    if pe["projectId"] in scope_ids:
                        deal_keys.add((pe["projectId"], normalize_plot_key(pe["plotNumber"])))
            for p in broker_pays:
                pno = p.plot_no or p.plot_id
                if pno and p.project_id in scope_ids:
                    deal_keys.add((p.project_id, normalize_plot_key(pno)))

            collected = Decimal("0.00")
            pending_tx = Decimal("0.00")
            valid_tx_count = 0
            seen_pay_ids: Set[str] = set()
            for p in broker_pays:
                if p.id in seen_pay_ids:
                    continue
                seen_pay_ids.add(p.id)
                cat = classify_payment_status(p.status)
                if cat == "COMPLETED":
                    collected += to_decimal(p.amount)
                    valid_tx_count += 1
                elif cat == "PENDING":
                    pending_tx += to_decimal(p.amount)

            booking_val = Decimal("0.00")
            deals_missing_val = 0
            for dk in deal_keys:
                val = booking_val_map.get(dk) or plot_price_map.get(dk)
                if val is not None:
                    booking_val += val
                else:
                    deals_missing_val += 1

            # If a customer has a PlotBooking paid_amount with no CrmPayment, avoid missing collection
            for c in referred_custs:
                if c.get("validTransactionCount", 0) == 0 and (c.get("paidAmountInr") or 0) > 0:
                    collected += to_decimal(c["paidAmountInr"])

            outstanding = (
                max(Decimal("0.00"), booking_val - collected)
                if deals_missing_val == 0 and booking_val > 0
                else pending_tx
            )
            comm_rate = to_decimal(b.commission)
            est_comm = (collected * comm_rate / Decimal("100")).quantize(CENT, rounding=ROUND_HALF_UP)

            active_proj_ids = sorted({dk[0] for dk in deal_keys if dk[0] in proj_map})
            results.append({
                "id": b.id,
                "name": b.name,
                "agency": b.agency or "Independent",
                "phone": b.phone or "",
                "commissionRatePercent": float(comm_rate),
                "referredCustomersCount": len(referred_custs),
                "activeBookingsOrDealsCount": len(deal_keys),
                "bookingValueInr": money_float(booking_val) if (deal_keys and deals_missing_val == 0) else (money_float(booking_val) if booking_val > 0 else None),
                "dealsMissingValueCount": deals_missing_val,
                "collectedAmountInr": money_float(collected),
                "outstandingAmountInr": money_float(outstanding),
                "validTransactionCount": valid_tx_count,
                "estimatedCommissionOnCollectedInr": money_float(est_comm),
                "commissionNote": "Calculated from collectedAmount * commissionRatePercent; actual payout disbursement ledger is not in DB.",
                "authorizedProjectIds": active_proj_ids,
                "authorizedProjectNames": [proj_map[pid].name for pid in active_proj_ids],
                "referredCustomerIds": [c["id"] for c in referred_custs],
            })

        return results

    def search_brokers(
        self,
        db: Session,
        authorized_ids: Set[str],
        query: Optional[str] = None,
        project_identifier: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Dict[str, Any]:
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return err
        metrics = self._compute_broker_metrics(db, authorized_ids, project_filter_id=proj.id if proj else None)
        if proj:
            metrics = [
                m for m in metrics
                if proj.id in m["authorizedProjectIds"] or m["referredCustomersCount"] > 0 or m["validTransactionCount"] > 0
            ]
        if query and query.strip():
            q = query.strip().lower()
            metrics = [
                m for m in metrics
                if q in m["name"].lower() or q in m["agency"].lower() or q == m["id"].lower()
            ]
        total = len(metrics)
        sliced = metrics[offset : offset + limit]
        return {
            "count": len(sliced),
            "totalMatching": total,
            "offset": offset,
            "limit": limit,
            "hasMore": (offset + len(sliced)) < total,
            "brokers": sliced,
            "sources": [{"type": "broker", "id": m["id"], "name": m["name"]} for m in sliced],
        }

    def _resolve_single_broker(
        self,
        db: Session,
        authorized_ids: Set[str],
        broker_identifier: str,
        project_identifier: Optional[str] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        ident = (broker_identifier or "").strip()
        if not ident:
            return None, {"error": "INVALID_INPUT", "message": "broker_identifier must not be empty."}
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return None, err

        all_brokers = self._compute_broker_metrics(db, authorized_ids, project_filter_id=proj.id if proj else None)
        for m in all_brokers:
            if m["id"] == ident:
                return m, None
        ident_low = ident.lower()
        exact = [m for m in all_brokers if m["name"].strip().lower() == ident_low]
        if len(exact) == 1:
            return exact[0], None
        partial = [m for m in all_brokers if ident_low in m["name"].lower() or ident_low in m["agency"].lower()]
        if len(partial) == 1:
            return partial[0], None
        if len(partial) > 1:
            return None, {
                "error": "AMBIGUOUS_BROKER",
                "message": f"Multiple brokers match '{ident}'.",
                "candidates": [{"id": m["id"], "name": m["name"], "agency": m["agency"]} for m in partial[:10]],
            }
        return None, {"error": "BROKER_NOT_FOUND", "message": f"No broker matching '{ident}' was found."}

    def get_broker_details(
        self,
        db: Session,
        authorized_ids: Set[str],
        broker_identifier: str,
        project_identifier: Optional[str] = None,
    ) -> Dict[str, Any]:
        b, err = self._resolve_single_broker(db, authorized_ids, broker_identifier, project_identifier)
        if err:
            return err
        return {
            "broker": b,
            "sources": [{"type": "broker", "id": b["id"], "name": b["name"]}],
        }

    def get_broker_performance(
        self,
        db: Session,
        authorized_ids: Set[str],
        broker_identifier: str,
        project_identifier: Optional[str] = None,
    ) -> Dict[str, Any]:
        b, err = self._resolve_single_broker(db, authorized_ids, broker_identifier, project_identifier)
        if err:
            return err
        return {
            "performance": b,
            "calculationDetails": {
                "bookingValueVsCollection": "bookingValueInr represents total plot/booking value of broker-attributed deals; collectedAmountInr represents verified Completed/Paid transactions only.",
                "commissionFormula": "estimatedCommissionOnCollectedInr = collectedAmountInr * (commissionRatePercent / 100)",
            },
            "sources": [{"type": "broker", "id": b["id"], "name": b["name"]}],
        }

    def get_broker_customer_list(
        self,
        db: Session,
        authorized_ids: Set[str],
        broker_identifier: str,
        project_identifier: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> Dict[str, Any]:
        b, err = self._resolve_single_broker(db, authorized_ids, broker_identifier, project_identifier)
        if err:
            return err
        proj, perr = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if perr:
            return perr
        custs = self._build_unified_customers(db, authorized_ids, project_filter_id=proj.id if proj else None)
        cust_ids = set(b.get("referredCustomerIds") or [])
        filtered = [c for c in custs if c["id"] in cust_ids]
        total = len(filtered)
        sliced = filtered[offset : offset + limit]
        return {
            "broker": {"id": b["id"], "name": b["name"], "agency": b["agency"]},
            "count": len(sliced),
            "totalMatching": total,
            "offset": offset,
            "limit": limit,
            "hasMore": (offset + len(sliced)) < total,
            "customers": sliced,
            "sources": [
                {"type": "broker", "id": b["id"], "name": b["name"]},
                *[{"type": "customer", "id": c["id"], "name": c["name"]} for c in sliced],
            ],
        }

    def compare_broker_performance(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_identifier: Optional[str] = None,
        sort_by: str = "collectedAmountInr",
        limit: int = 10,
    ) -> Dict[str, Any]:
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return err

        metrics = self._compute_broker_metrics(db, authorized_ids, project_filter_id=proj.id if proj else None)
        if proj:
            metrics = [
                m for m in metrics
                if proj.id in m["authorizedProjectIds"] or m["referredCustomersCount"] > 0 or m["validTransactionCount"] > 0
            ]

        valid_sorts = {
            "collectedAmountInr": lambda m: m.get("collectedAmountInr") or 0.0,
            "bookingValueInr": lambda m: m.get("bookingValueInr") or 0.0,
            "referredCustomersCount": lambda m: m.get("referredCustomersCount") or 0,
            "activeBookingsOrDealsCount": lambda m: m.get("activeBookingsOrDealsCount") or 0,
            "outstandingAmountInr": lambda m: m.get("outstandingAmountInr") or 0.0,
        }
        key_fn = valid_sorts.get(sort_by, valid_sorts["collectedAmountInr"])
        metrics.sort(key=key_fn, reverse=True)
        sliced = metrics[:limit]

        return {
            "projectScope": {"id": proj.id, "name": proj.name} if proj else None,
            "sortBy": sort_by if sort_by in valid_sorts else "collectedAmountInr",
            "count": len(sliced),
            "brokers": sliced,
            "calculationDetails": {
                "note": "PlotBooking table has no broker_id column; broker attribution comes from CrmCustomer and CrmPayment records within authorized projects.",
            },
            "sources": [{"type": "broker", "id": m["id"], "name": m["name"]} for m in sliced],
        }

    # ── Document & KYC Intelligence (Schema-Truthful) ────────────────────

    def get_customer_documents(
        self,
        db: Session,
        authorized_ids: Set[str],
        customer_identifier: str,
        project_identifier: Optional[str] = None,
    ) -> Dict[str, Any]:
        cust, err = self._resolve_single_customer(db, authorized_ids, customer_identifier, project_identifier)
        if err:
            return err

        cust_proj_ids = [pid for pid in (cust.get("projectIds") or []) if pid in authorized_ids]
        legal_docs = self._get_projects_legal_and_layouts(db, set(cust_proj_ids))

        kyc = cust.get("kyc") or {}
        pending_items: List[str] = []
        if kyc.get("panStatus") == "PENDING":
            pending_items.append("PAN (CrmCustomer.pan = PENDING)")
        if kyc.get("aadharStatus") == "PENDING":
            pending_items.append("Aadhaar (CrmCustomer.aadhar = PENDING)")

        return {
            "customer": {"id": cust["id"], "name": cust["name"]},
            "documentsTableAvailable": False,
            "schemaGap": (
                "No backend `documents` or `customer_documents` table or required-document checklist exists in the Kshetra database. "
                "Uploaded sale deeds, allotment letters, and NOCs in the UI currently live in browser localStorage/static JSON, not SQLAlchemy. "
                "Only database-backed KYC fields (`pan`, `aadhar`, `agreement_status`) and project legal/layout records are returned here."
            ),
            "kycAndAgreementStatus": {
                "panStatus": kyc.get("panStatus"),
                "panMasked": kyc.get("panMasked"),
                "aadharStatus": kyc.get("aadharStatus"),
                "aadharMasked": kyc.get("aadharMasked"),
                "agreementStatus": cust.get("agreementStatus"),
                "pendingKycFields": pending_items,
            },
            "projectLegalAndLayoutRecords": legal_docs,
            "sources": [
                {"type": "customer", "id": cust["id"], "name": cust["name"]},
                *[{"type": "project", "id": ld["projectId"], "name": ld["projectName"]} for ld in legal_docs],
            ],
        }

    def _get_projects_legal_and_layouts(
        self,
        db: Session,
        project_ids: Set[str],
    ) -> List[Dict[str, Any]]:
        if not project_ids:
            return []
        projects = (
            db.query(Project)
            .options(joinedload(Project.legal), joinedload(Project.layout_sources))
            .filter(Project.id.in_(list(project_ids)))
            .all()
        )
        out: List[Dict[str, Any]] = []
        for p in projects:
            leg: Optional[ProjectLegal] = p.legal
            layouts: List[LayoutSource] = p.layout_sources or []
            out.append({
                "projectId": p.id,
                "projectName": p.name,
                "reraNumber": leg.rera_number if leg else None,
                "approvingAuthority": leg.approval_authority if leg else None,
                "layoutFiles": [
                    {
                        "id": ls.id,
                        "fileName": ls.file_name,
                        "fileType": ls.file_type,
                        "uploadStatus": ls.upload_status,
                        "layoutStatus": ls.layout_status,
                        "layoutVersion": ls.layout_version,
                        "approvedAt": ls.approved_at.isoformat() if ls.approved_at else None,
                        "approvedBy": ls.approved_by,
                    }
                    for ls in layouts
                ],
            })
        return out

    def get_project_legal_and_layout_docs(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_identifier: str,
    ) -> Dict[str, Any]:
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return err
        records = self._get_projects_legal_and_layouts(db, {proj.id})
        return {
            "documentsTableAvailable": False,
            "schemaGap": (
                "No backend `documents` table exists for RERA/7-12/NOC PDFs yet; returning DB-backed "
                "`project_legal` (RERA & approving authority) and `layout_sources` blueprint records."
            ),
            "projectLegalAndLayout": records[0] if records else None,
            "sources": [{"type": "project", "id": proj.id, "name": proj.name}],
        }

    # ── Cross-Entity Queries ─────────────────────────────────────────────

    def get_customers_with_pending_payments(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_identifier: Optional[str] = None,
        overdue_only: bool = False,
        sort_order: str = "desc",
        limit: int = 25,
        offset: int = 0,
    ) -> Dict[str, Any]:
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return err

        customers = self._build_unified_customers(
            db,
            authorized_ids,
            project_filter_id=proj.id if proj else None,
        )
        matching = [
            c for c in customers
            if (c.get("pendingAmountInr") or 0) > 0
            and (not overdue_only or (c.get("overdueAmountInr") or 0) > 0)
        ]
        reverse = (sort_order or "desc").strip().lower() != "asc"
        matching.sort(key=lambda c: c.get("pendingAmountInr") or 0.0, reverse=reverse)

        total_matching = len(matching)
        total_pending = sum((to_decimal(c.get("pendingAmountInr")) for c in matching), Decimal("0.00"))
        sliced = matching[offset : offset + limit]

        return {
            "projectScope": {"id": proj.id, "name": proj.name} if proj else None,
            "overdueOnly": overdue_only,
            "sortOrder": "asc" if not reverse else "desc",
            "count": len(sliced),
            "totalMatching": total_matching,
            "totalPendingAmountInr": money_float(total_pending),
            "offset": offset,
            "limit": limit,
            "hasMore": (offset + len(sliced)) < total_matching,
            "customers": sliced,
            "sources": [
                {
                    "type": "customer",
                    "id": c["id"],
                    "name": c["name"],
                    "projectId": c.get("primaryProjectId"),
                    "projectName": c.get("primaryProjectName"),
                }
                for c in sliced
            ],
        }

    def get_plots_with_booking_and_payment_status(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_identifier: str,
        incomplete_payment_only: bool = False,
        status_filter: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> Dict[str, Any]:
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return err

        plots = (
            db.query(ProjectPlot)
            .options(joinedload(ProjectPlot.bookings))
            .filter(ProjectPlot.project_id == proj.id)
            .order_by(ProjectPlot.plot_number.asc())
            .all()
        )
        payments = db.query(CrmPayment).filter(CrmPayment.project_id == proj.id).all()
        pays_by_plot: Dict[str, List[CrmPayment]] = {}
        for p in payments:
            k = normalize_plot_key(p.plot_no or p.plot_id)
            if k:
                pays_by_plot.setdefault(k, []).append(p)

        rows: List[Dict[str, Any]] = []
        for pl in plots:
            st = (pl.status or "AVAILABLE").upper()
            if status_filter:
                sf_up = status_filter.strip().upper()
                if sf_up == "COMMITTED":
                    if st not in {"BOOKED", "SOLD"}:
                        continue
                elif st != sf_up:
                    continue

            active_b = None
            for b in pl.bookings or []:
                if (b.booking_status or "").strip().upper() not in CANCELLED_BOOKING_STATUSES:
                    active_b = b
                    break

            p_list = pays_by_plot.get(normalize_plot_key(pl.plot_number), [])
            crm_completed = sum((to_decimal(p.amount) for p in p_list if classify_payment_status(p.status) == "COMPLETED"), Decimal("0.00"))
            crm_pending = sum((to_decimal(p.amount) for p in p_list if classify_payment_status(p.status) == "PENDING"), Decimal("0.00"))

            if active_b is not None:
                b_val = to_decimal(active_b.total_amount)
                b_paid = max(to_decimal(active_b.paid_amount), crm_completed) if crm_completed > 0 else to_decimal(active_b.paid_amount)
                pending_val = max(Decimal("0.00"), b_val - b_paid)
                customer_name = active_b.customer_name
            else:
                b_val = to_decimal(pl.base_price) if pl.base_price is not None else None
                b_paid = crm_completed
                if crm_pending > 0:
                    pending_val = crm_pending
                elif b_val is not None and st in {"BOOKED", "SOLD"}:
                    pending_val = max(Decimal("0.00"), b_val - b_paid)
                else:
                    pending_val = Decimal("0.00")
                customer_name = next((p.customer_name for p in p_list if p.customer_name), None)

            is_incomplete = pending_val > 0
            if incomplete_payment_only and (st not in {"BOOKED", "SOLD", "RESERVED"} or not is_incomplete):
                continue

            rows.append({
                "id": pl.id,
                "projectId": proj.id,
                "projectName": proj.name,
                "plotNumber": pl.plot_number,
                "plotNo": pl.plot_number,
                "status": st,
                "areaSqft": float(pl.calculated_area_sqft) if pl.calculated_area_sqft is not None else None,
                "basePriceInr": money_float(to_decimal(pl.base_price)) if pl.base_price is not None else None,
                "bookingId": active_b.id if active_b else None,
                "customerName": customer_name,
                "bookingValueInr": money_float(b_val) if b_val is not None else None,
                "paidAmountInr": money_float(b_paid),
                "pendingAmountInr": money_float(pending_val),
                "paymentComplete": not is_incomplete if st in {"BOOKED", "SOLD"} else None,
            })

        total_matching = len(rows)
        sliced = rows[offset : offset + limit]
        return {
            "projectId": proj.id,
            "projectName": proj.name,
            "incompletePaymentOnly": incomplete_payment_only,
            "count": len(sliced),
            "totalMatching": total_matching,
            "offset": offset,
            "limit": limit,
            "hasMore": (offset + len(sliced)) < total_matching,
            "plots": sliced,
            "sources": [
                {"type": "plot", "id": r["id"], "plotNumber": r["plotNumber"], "projectId": proj.id, "projectName": proj.name}
                for r in sliced
            ],
        }

    def get_project_collection_by_broker(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_identifier: str,
    ) -> Dict[str, Any]:
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return err

        broker_metrics = self._compute_broker_metrics(db, authorized_ids, project_filter_id=proj.id)
        broker_rows = [
            m for m in broker_metrics
            if proj.id in m["authorizedProjectIds"] or m["referredCustomersCount"] > 0 or m["validTransactionCount"] > 0
        ]
        broker_rows.sort(key=lambda m: m.get("collectedAmountInr") or 0.0, reverse=True)

        # Also quantify direct (unattributed to any broker) collections in this project
        proj_summary = self._compute_project_collection_summary(db, proj, None, None, "All time")
        broker_collected_total = sum((to_decimal(m["collectedAmountInr"]) for m in broker_rows), Decimal("0.00"))
        proj_collected_total = to_decimal(proj_summary.get("totalValidCollectionInr"))
        direct_collected = max(Decimal("0.00"), proj_collected_total - broker_collected_total)

        return {
            "projectId": proj.id,
            "projectName": proj.name,
            "totalProjectCollectionInr": money_float(proj_collected_total),
            "brokerAttributedCollectionInr": money_float(broker_collected_total),
            "directOrUnattributedCollectionInr": money_float(direct_collected),
            "brokersCount": len(broker_rows),
            "brokers": broker_rows,
            "sources": [
                {"type": "project", "id": proj.id, "name": proj.name},
                *[{"type": "broker", "id": m["id"], "name": m["name"]} for m in broker_rows],
            ],
        }

    def get_customers_with_incomplete_kyc_or_agreement(
        self,
        db: Session,
        authorized_ids: Set[str],
        project_identifier: Optional[str] = None,
        limit: int = 25,
    ) -> Dict[str, Any]:
        proj, err = self.resolve_project_filter(db, authorized_ids, project_identifier)
        if err:
            return err

        customers = self._build_unified_customers(db, authorized_ids, project_filter_id=proj.id if proj else None)
        flagged: List[Dict[str, Any]] = []
        for c in customers:
            kyc = c.get("kyc") or {}
            issues: List[str] = []
            if kyc.get("panStatus") == "PENDING":
                issues.append("PAN pending")
            if kyc.get("aadharStatus") == "PENDING":
                issues.append("Aadhaar pending")
            if kyc.get("panStatus") == "UNAVAILABLE_ON_BOOKING":
                issues.append("Booking-only record (no CRM KYC record)")
            agr = (c.get("agreementStatus") or "").strip().lower()
            if not agr or "await" in agr or "pending" in agr or "not set" in agr:
                issues.append(f"Agreement status: {c.get('agreementStatus')}")
            if issues:
                flagged.append({
                    **c,
                    "incompleteReasons": issues,
                })

        sliced = flagged[:limit]
        return {
            "projectScope": {"id": proj.id, "name": proj.name} if proj else None,
            "documentsTableAvailable": False,
            "schemaGap": (
                "No backend `documents` table or required-document checklist exists; "
                "this check covers DB-backed KYC (`pan`, `aadhar`) and `agreement_status` only."
            ),
            "count": len(sliced),
            "totalMatching": len(flagged),
            "customers": sliced,
            "sources": [{"type": "customer", "id": c["id"], "name": c["name"]} for c in sliced],
        }


erp_intelligence_service_instance = ErpIntelligenceService()
