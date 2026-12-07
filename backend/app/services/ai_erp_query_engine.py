"""
Omniscient ERP Query & Intelligence Engine for Kshetra AI Copilot.
Queries SQLite/PostgreSQL across Projects, Plots, Bookings, Layout Variants,
CRM Customers, Brokers, Payments, and Documents (plus optional live frontend
clientContext / seed fallback) to answer any ERP question accurately.
"""

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy.orm import Session, joinedload

from app.models.project import Project, ProjectPlot, PlotBooking, GeneratedLayoutVariant
from app.models.crm import CrmCustomer, CrmBroker, CrmPayment
from app.services.project_dto_formatter import ProjectDtoFormatter
from app.engine.planning_norms_engine import planning_norms_engine_instance

logger = logging.getLogger(__name__)

FRONTEND_DATA_DIR = Path(__file__).resolve().parent.parent.parent.parent / "frontend" / "src" / "data"


def _load_seed_json(filename: str) -> List[Dict[str, Any]]:
    path = FRONTEND_DATA_DIR / filename
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _parse_json_safe(raw: Optional[str], fallback: Any):
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _norm_plot_token(val: Optional[str]) -> str:
    if not val:
        return ""
    s = str(val).strip().upper()
    s = re.sub(r"\s+", "", s)
    return s


def _strip_plot_prefix(val: Optional[str]) -> str:
    s = _norm_plot_token(val)
    return re.sub(r"^P-0*", "", s).lstrip("0") or s


class ErpQueryEngine:
    """Loads unified ERP state and executes grounded natural-language queries."""

    def load_snapshot(
        self,
        db: Session,
        client_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        ctx = client_context or {}

        # 1. Projects from DB
        db_projects = (
            db.query(Project)
            .options(
                joinedload(Project.location),
                joinedload(Project.surveys),
                joinedload(Project.commercial),
                joinedload(Project.legal),
                joinedload(Project.layout_sources),
                joinedload(Project.plots),
            )
            .order_by(Project.created_at.desc())
            .all()
        )
        projects: List[Dict[str, Any]] = [ProjectDtoFormatter.format_project_response(p) for p in db_projects]
        project_by_id: Dict[str, Dict[str, Any]] = {p["id"]: p for p in projects}

        # Include any frontend-only projects if not already in DB
        for cp in ctx.get("projects") or []:
            pid = cp.get("id")
            if pid and pid not in project_by_id:
                projects.append(cp)
                project_by_id[pid] = cp

        # 2. Customers (DB + clientContext / seed fallback)
        db_customers = db.query(CrmCustomer).order_by(CrmCustomer.created_at.desc()).all()
        customers_map: Dict[str, Dict[str, Any]] = {}
        for c in db_customers:
            customers_map[c.id] = {
                "id": c.id,
                "name": c.name,
                "phone": c.phone or "",
                "email": c.email or "",
                "city": c.city or "Pune",
                "address": c.address or "",
                "pan": c.pan or "PENDING",
                "aadhar": c.aadhar or "PENDING",
                "projectId": c.project_id,
                "assignedPlots": _parse_json_safe(c.assigned_plots_json, []),
                "brokerId": c.broker_id,
                "brokerName": c.broker_name,
                "totalInvested": float(c.total_invested or 0),
                "status": c.status or "Active",
                "agreementStatus": c.agreement_status or "Token Recd & Verified",
                "paymentStatus": c.payment_status or "Awaiting Payment",
                "bookingDate": c.booking_date,
            }

        extra_customers = ctx.get("customers") if isinstance(ctx.get("customers"), list) else None
        if extra_customers is None and not customers_map:
            extra_customers = _load_seed_json("customers.json")
        for c in extra_customers or []:
            cid = c.get("id")
            if cid and cid not in customers_map:
                customers_map[cid] = c
        customers = list(customers_map.values())

        # 3. Brokers (DB + clientContext / seed fallback)
        db_brokers = db.query(CrmBroker).order_by(CrmBroker.created_at.desc()).all()
        brokers_map: Dict[str, Dict[str, Any]] = {}
        for b in db_brokers:
            brokers_map[b.id] = {
                "id": b.id,
                "name": b.name,
                "phone": b.phone or "",
                "agency": b.agency or "Independent",
                "commission": float(b.commission or 2.0),
            }
        extra_brokers = ctx.get("brokers") if isinstance(ctx.get("brokers"), list) else None
        if extra_brokers is None and not brokers_map:
            extra_brokers = _load_seed_json("brokers.json")
        for b in extra_brokers or []:
            bid = b.get("id")
            if bid and bid not in brokers_map:
                brokers_map[bid] = b
        brokers = list(brokers_map.values())

        # 4. Payments (DB + clientContext / seed fallback)
        db_payments = db.query(CrmPayment).order_by(CrmPayment.created_at.desc()).all()
        payments_map: Dict[str, Dict[str, Any]] = {}
        for p in db_payments:
            payments_map[p.id] = {
                "id": p.id,
                "customerId": p.customer_id,
                "customerName": p.customer_name or "",
                "projectId": p.project_id,
                "plotId": p.plot_id or p.plot_no or "",
                "plotNo": p.plot_no or p.plot_id or "",
                "amount": float(p.amount or 0),
                "type": p.type or "",
                "method": p.method or "",
                "status": p.status or "Completed",
                "dueDate": p.due_date,
                "paidDate": p.paid_date,
                "receipt": p.receipt,
                "transactionRef": p.transaction_ref,
                "bankName": p.bank_name,
                "notes": p.notes or "",
            }
        extra_payments = ctx.get("payments") if isinstance(ctx.get("payments"), list) else None
        if extra_payments is None and not payments_map:
            extra_payments = _load_seed_json("payments.json")
        for p in extra_payments or []:
            pid = p.get("id")
            if pid and pid not in payments_map:
                payments_map[pid] = p
        payments = list(payments_map.values())

        # 5. Documents (clientContext or seed)
        documents = ctx.get("documents") if isinstance(ctx.get("documents"), list) else _load_seed_json("documents.json")

        # 6. Plots across DB + Bookings + clientContext overrides
        bookings_by_plot: Dict[str, PlotBooking] = {}
        for b in db.query(PlotBooking).order_by(PlotBooking.created_at.desc()).all():
            if b.plot_id not in bookings_by_plot and (b.booking_status or "").upper() != "CANCELLED":
                bookings_by_plot[b.plot_id] = b

        client_plot_overrides: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for cp in ctx.get("plots") or []:
            cp_proj = str(cp.get("projectId") or "")
            cp_no = _norm_plot_token(cp.get("plotNo") or cp.get("plotNumber") or cp.get("id"))
            if cp_no:
                client_plot_overrides[(cp_proj, cp_no)] = cp

        all_plots: List[Dict[str, Any]] = []
        seen_plot_keys = set()

        for proj_orm in db_projects:
            p_name = proj_orm.name
            for pl in proj_orm.plots or []:
                p_no = pl.plot_number or "P-00"
                key = (proj_orm.id, _norm_plot_token(p_no))
                seen_plot_keys.add(key)
                override = client_plot_overrides.get(key) or {}
                booking = bookings_by_plot.get(pl.id)

                raw_status = str(override.get("status") or pl.status or "AVAILABLE").upper()
                if raw_status == "BOOKED":
                    norm_status = "Sold"
                elif raw_status == "SOLD":
                    norm_status = "Sold"
                elif raw_status == "RESERVED":
                    norm_status = "Reserved"
                elif raw_status == "BLOCKED":
                    norm_status = "Blocked"
                else:
                    norm_status = "Available"

                cust_id = override.get("customerId") or pl.customer_id
                matched_cust = customers_map.get(cust_id) if cust_id else None
                if not matched_cust and norm_status in {"Sold", "Reserved"}:
                    for c in customers:
                        assigned = [_norm_plot_token(a) for a in (c.get("assignedPlots") or [])]
                        if _norm_plot_token(p_no) in assigned and (not c.get("projectId") or c.get("projectId") == proj_orm.id):
                            matched_cust = c
                            break

                cust_name = (
                    override.get("customerName")
                    or (booking.customer_name if booking else None)
                    or (matched_cust.get("name") if matched_cust else None)
                    or ""
                )
                cust_phone = (
                    override.get("customerPhone")
                    or (booking.customer_phone if booking else None)
                    or (matched_cust.get("phone") if matched_cust else None)
                    or ""
                )
                cust_email = (
                    override.get("customerEmail")
                    or (booking.customer_email if booking else None)
                    or (matched_cust.get("email") if matched_cust else None)
                    or ""
                )

                all_plots.append({
                    "id": pl.id,
                    "projectId": proj_orm.id,
                    "projectName": p_name,
                    "plotNo": p_no,
                    "status": norm_status,
                    "rawStatus": raw_status,
                    "isSold": norm_status in {"Sold", "Reserved"},
                    "areaSqft": round(float(pl.calculated_area_sqft or override.get("areaSqft") or 0), 1),
                    "price": float(override.get("price") or pl.base_price or 0),
                    "facing": pl.facing_direction or "NORTH",
                    "notes": pl.notes or "",
                    "customerId": cust_id or (matched_cust.get("id") if matched_cust else None),
                    "customerName": cust_name,
                    "customerPhone": cust_phone,
                    "customerEmail": cust_email,
                    "paymentStatus": (booking.payment_status if booking else None) or (matched_cust.get("paymentStatus") if matched_cust else ""),
                    "agreementStatus": matched_cust.get("agreementStatus") if matched_cust else "",
                })

        # Add any extra plots from client_context not in DB
        for cp in ctx.get("plots") or []:
            cp_proj = str(cp.get("projectId") or "")
            cp_no = cp.get("plotNo") or cp.get("plotNumber") or cp.get("id") or ""
            key = (cp_proj, _norm_plot_token(cp_no))
            if cp_no and key not in seen_plot_keys:
                raw_status = str(cp.get("status") or "Available").upper()
                norm_status = "Sold" if raw_status in {"SOLD", "BOOKED"} else ("Reserved" if raw_status == "RESERVED" else ("Blocked" if raw_status == "BLOCKED" else "Available"))
                cust_id = cp.get("customerId")
                matched_cust = customers_map.get(cust_id) if cust_id else None
                all_plots.append({
                    "id": cp.get("id") or cp_no,
                    "projectId": cp_proj,
                    "projectName": (project_by_id.get(cp_proj) or {}).get("name") or cp_proj,
                    "plotNo": cp_no,
                    "status": norm_status,
                    "rawStatus": raw_status,
                    "isSold": norm_status in {"Sold", "Reserved"},
                    "areaSqft": float(cp.get("areaSqft") or cp.get("area") or 0),
                    "price": float(cp.get("price") or 0),
                    "facing": cp.get("facing") or "NORTH",
                    "notes": cp.get("notes") or "",
                    "customerId": cust_id,
                    "customerName": cp.get("customerName") or (matched_cust.get("name") if matched_cust else ""),
                    "customerPhone": cp.get("customerPhone") or (matched_cust.get("phone") if matched_cust else ""),
                    "customerEmail": cp.get("customerEmail") or (matched_cust.get("email") if matched_cust else ""),
                })

        # Enrich project plot counts from unified plots
        plots_by_proj: Dict[str, List[Dict[str, Any]]] = {}
        for pl in all_plots:
            plots_by_proj.setdefault(pl["projectId"], []).append(pl)

        for proj in projects:
            plist = plots_by_proj.get(proj["id"])
            if plist:
                proj["totalPlots"] = len(plist)
                proj["soldPlots"] = sum(1 for x in plist if x["status"] == "Sold")
                proj["reservedPlots"] = sum(1 for x in plist if x["status"] == "Reserved")
                proj["blockedPlots"] = sum(1 for x in plist if x["status"] == "Blocked")
                proj["availablePlots"] = sum(1 for x in plist if x["status"] == "Available")
                proj["revenue"] = sum(x["price"] for x in plist if x["status"] == "Sold")

        return {
            "projects": projects,
            "plots": all_plots,
            "customers": customers,
            "brokers": brokers,
            "payments": payments,
            "documents": documents,
        }

    def _find_matching_project(self, text_lower: str, projects: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        best = None
        best_len = 0
        for p in projects:
            name = (p.get("name") or "").strip().lower()
            if name and len(name) >= 3 and name in text_lower and len(name) > best_len:
                best = p
                best_len = len(name)
        if best:
            return best
        # Token overlap fallback
        words = {w for w in re.findall(r"[a-z0-9]+", text_lower) if len(w) >= 4}
        for p in projects:
            p_words = {w for w in re.findall(r"[a-z0-9]+", (p.get("name") or "").lower()) if len(w) >= 4}
            if len(words & p_words) >= 2:
                return p
        return None

    def _extract_plot_tokens(self, text: str) -> List[str]:
        tokens: List[str] = []
        for m in re.finditer(r"\b([A-Za-z]{1,2}\s*-\s*\d{1,3}|P\d{1,3}|[ABCD]\d{2})\b", text, re.I):
            tokens.append(_norm_plot_token(m.group(1)))
        for m in re.finditer(r"\bplot\s*(?:no\.?|number|#)?\s*(\d{1,3})\b", text, re.I):
            num = int(m.group(1))
            tokens.append(f"P-{num:02d}")
            tokens.append(f"P-{num}")
        return list(dict.fromkeys(tokens))

    def _match_plot(self, plot_row: Dict[str, Any], token: str) -> bool:
        p_norm = _norm_plot_token(plot_row.get("plotNo"))
        if p_norm == token:
            return True
        if _strip_plot_prefix(p_norm) == _strip_plot_prefix(token):
            # Avoid matching A-01 with P-01 unless prefix matches or numeric-only P-
            if token.startswith("P-") or p_norm.startswith("P-"):
                return token[0] == p_norm[0]
        return False

    def answer_query(
        self,
        db: Session,
        message: str,
        client_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Detects ERP query domain (Plot, Customer, Project, Payment, Broker, Document,
        Planning Norms, Portfolio Summary) and returns a grounded answer + rich data cards.
        """
        snapshot = self.load_snapshot(db, client_context)
        projects = snapshot["projects"]
        plots = snapshot["plots"]
        customers = snapshot["customers"]
        brokers = snapshot["brokers"]
        payments = snapshot["payments"]
        documents = snapshot["documents"]

        raw = (message or "").strip()
        lower = raw.lower()

        matched_project = self._find_matching_project(lower, projects)
        plot_tokens = self._extract_plot_tokens(raw)

        # 1. Check Planning Norms / UDCPR question
        if re.search(r"\b(udcpr|planning\s*norms?|setback|open\s*space|amenity\s*space|f\.?s\.?i\.?|regulation)\b", lower) and not plot_tokens:
            from app.engine.nlp_land_parser import nlp_land_parser_instance
            parsed = nlp_land_parser_instance.parse_project_text(raw)
            area_sqm = parsed.get("computedAreaSqm") or 8000.0
            norms = planning_norms_engine_instance.calculate_applicable_norms(
                jurisdiction_id=parsed.get("jurisdictionId", "IN_MH_PMC"),
                land_area_sqm=area_sqm,
                land_use=parsed.get("landUse", "RESIDENTIAL"),
                is_congested=bool(parsed.get("isCongested", False)),
            )
            reply = (
                f"**UDCPR 2020 Norms — {norms.authorityName}**\n"
                f"For a **{area_sqm:,.0f} sq.m** ({parsed.get('grossArea')} {parsed.get('areaUnit')}) **{norms.landUse}** parcel:\n"
                f"• **Internal Road Width**: {norms.internalRoadWidthM}m ({norms.internalRoadWidthFt} ft) | Main Road: {norms.mainRoadWidthM}m\n"
                f"• **Recreational Open Space**: {norms.openSpacePercentage}% ({norms.openSpaceRequiredSqft:,.0f} sq.ft, min contiguous {norms.minSingleOpenSpaceSqm} sq.m)\n"
                f"• **Civic Amenity Space**: {norms.amenitySpacePercentage}% ({norms.amenitySpaceRequiredSqft:,.0f} sq.ft)\n"
                f"• **Peripheral Boundary Setback**: {norms.outerBoundarySetbackM}m ({norms.outerBoundarySetbackFt} ft)\n"
                f"• **Min Plot Area**: {norms.minPlotAreaSqm} sq.m ({norms.minPlotAreaSqft:,.0f} sq.ft)"
            )
            return {
                "intent": "PLANNING_NORMS_QUERY",
                "reply": reply,
                "data": {"norms": norms.model_dump()},
            }

        # 2. Specific Plot Lookup (e.g., "Is plot P-05 sold?", "Check A-01 in Sunrise Villa")
        if plot_tokens or re.search(r"\b(plot|plots|sold|available|unsold|vacant|reserved|booked|blocked)\b", lower):
            scoped_plots = [pl for pl in plots if not matched_project or pl["projectId"] == matched_project["id"]]

            if plot_tokens:
                matched_plots = [
                    pl for pl in scoped_plots
                    if any(self._match_plot(pl, tok) for tok in plot_tokens)
                ]
                if matched_plots:
                    lines = []
                    for pl in matched_plots[:8]:
                        status_badge = pl["status"].upper()
                        price_str = f"₹{pl['price']:,.0f}" if pl["price"] else "Price on request"
                        owner_info = ""
                        if pl["isSold"]:
                            owner_bits = [x for x in [pl.get("customerName"), pl.get("customerPhone"), pl.get("paymentStatus")] if x]
                            owner_info = f" | Buyer: **{' · '.join(owner_bits)}**" if owner_bits else " | Buyer details recorded in booking"
                        lines.append(
                            f"• **{pl['plotNo']}** ({pl['projectName']}): **{status_badge}** — {pl['areaSqft']:,.0f} sq.ft ({pl['facing']} facing, {price_str}){owner_info}"
                        )
                    reply = f"Found **{len(matched_plots)}** matching plot record(s):\n" + "\n".join(lines)
                    return {
                        "intent": "QUERY_PLOT",
                        "reply": reply,
                        "data": {"plots": matched_plots[:10], "projects": [matched_project] if matched_project else []},
                    }
                else:
                    proj_note = f" in **{matched_project['name']}**" if matched_project else ""
                    return {
                        "intent": "QUERY_PLOT",
                        "reply": f"I checked the ERP inventory{proj_note}, and no plot matching **{', '.join(plot_tokens)}** was found.",
                        "data": {"plots": []},
                    }

            # Filter plots by status if asked ("show available plots", "which plots are sold")
            wants_sold = bool(re.search(r"\bsold\b|\bbooked\b", lower))
            wants_avail = bool(re.search(r"\bavailable\b|\bunsold\b|\bvacant\b|\bopen\b", lower))
            wants_reserved = bool(re.search(r"\breserved\b|\bhold\b", lower))

            if wants_sold or wants_avail or wants_reserved or matched_project:
                filtered = scoped_plots
                if wants_sold and not wants_avail:
                    filtered = [pl for pl in scoped_plots if pl["status"] == "Sold"]
                    label = "Sold"
                elif wants_avail and not wants_sold:
                    filtered = [pl for pl in scoped_plots if pl["status"] == "Available"]
                    label = "Available"
                elif wants_reserved:
                    filtered = [pl for pl in scoped_plots if pl["status"] == "Reserved"]
                    label = "Reserved"
                else:
                    label = "Total"

                if filtered:
                    proj_label = f" in **{matched_project['name']}**" if matched_project else " across all projects"
                    avail_c = sum(1 for x in scoped_plots if x["status"] == "Available")
                    sold_c = sum(1 for x in scoped_plots if x["status"] == "Sold")
                    res_c = sum(1 for x in scoped_plots if x["status"] == "Reserved")
                    top_list = "\n".join(
                        f"• **{x['plotNo']}** ({x['projectName']}) — {x['status']} · {x['areaSqft']:,.0f} sq.ft · ₹{x['price']:,.0f}"
                        + (f" · Buyer: {x['customerName']}" if x.get("customerName") else "")
                        for x in filtered[:8]
                    )
                    more_note = f"\n_...and {len(filtered) - 8} more plots._" if len(filtered) > 8 else ""
                    reply = (
                        f"**{label} Plots{proj_label}**: **{len(filtered)}** plot(s) "
                        f"(Inventory breakdown: {avail_c} Available, {sold_c} Sold, {res_c} Reserved).\n"
                        f"{top_list}{more_note}"
                    )
                    return {
                        "intent": "QUERY_PLOT",
                        "reply": reply,
                        "data": {"plots": filtered[:12], "projects": [matched_project] if matched_project else []},
                    }

        # 3. Customer Lookup (by name, phone, email, or general customer query)
        matched_customers: List[Dict[str, Any]] = []
        for c in customers:
            c_name = (c.get("name") or "").strip().lower()
            c_phone = re.sub(r"\D", "", c.get("phone") or "")
            q_digits = re.sub(r"\D", "", raw)
            if c_name and (c_name in lower or any(part in lower for part in c_name.split() if len(part) >= 4)):
                matched_customers.append(c)
            elif len(q_digits) >= 6 and c_phone and q_digits in c_phone:
                matched_customers.append(c)

        if matched_customers or re.search(r"\b(customer|customers|buyer|buyers|client|clients|owner)\b", lower):
            target_custs = matched_customers if matched_customers else customers
            if matched_project and not matched_customers:
                proj_cust_ids = {pl.get("customerId") for pl in plots if pl["projectId"] == matched_project["id"] and pl.get("customerId")}
                filtered_c = [c for c in target_custs if c.get("projectId") == matched_project["id"] or c.get("id") in proj_cust_ids]
                if filtered_c:
                    target_custs = filtered_c

            if not target_custs:
                return {
                    "intent": "QUERY_CUSTOMER",
                    "reply": "No matching customer records were found in the ERP.",
                    "data": {"customers": []},
                }

            lines = []
            for c in target_custs[:6]:
                c_plots = ", ".join(c.get("assignedPlots") or []) or "None assigned"
                lines.append(
                    f"• **{c['name']}** ({c.get('city', 'Pune')}) — Phone: {c.get('phone') or 'N/A'} | Plots: **{c_plots}** | "
                    f"Invested: ₹{float(c.get('totalInvested') or 0):,.0f} | Agreement: {c.get('agreementStatus', 'N/A')} | Payment: **{c.get('paymentStatus', 'N/A')}**"
                )
            header = (
                f"Found **{len(target_custs)}** matching customer(s):"
                if matched_customers
                else f"Here are **{len(target_custs)}** registered customer(s) in Kshetra ERP:"
            )
            # Attach related payments for single customer match
            related_payments = []
            if len(target_custs) == 1:
                cid = target_custs[0].get("id")
                cname = (target_custs[0].get("name") or "").lower()
                related_payments = [
                    pm for pm in payments
                    if pm.get("customerId") == cid or (pm.get("customerName") or "").lower() == cname
                ]
            return {
                "intent": "QUERY_CUSTOMER",
                "reply": f"{header}\n" + "\n".join(lines),
                "data": {"customers": target_custs[:10], "payments": related_payments[:6]},
            }

        # 4. Payments / Revenue / Collections Query
        if re.search(r"\b(payment|payments|pending|overdue|paid|collected|revenue|collection|receipt|installment|due)\b", lower):
            scoped_pays = [pm for pm in payments if not matched_project or pm.get("projectId") == matched_project["id"]]
            if re.search(r"\bpending\b|\bdue\b|\boverdue\b", lower):
                scoped_pays = [pm for pm in scoped_pays if str(pm.get("status", "")).lower() in {"pending", "overdue", "partial"}]
                title_lbl = "Pending / Due Payments"
            elif re.search(r"\bcompleted\b|\bpaid\b|\bcollected\b", lower):
                scoped_pays = [pm for pm in scoped_pays if str(pm.get("status", "")).lower() in {"completed", "paid"}]
                title_lbl = "Completed Payments"
            else:
                title_lbl = "Payments Overview"

            total_amt = sum(float(pm.get("amount") or 0) for pm in scoped_pays)
            lines = [
                f"• **{pm.get('customerName') or pm.get('customerId') or 'Customer'}** — Plot **{pm.get('plotNo') or pm.get('plotId')}** · ₹{float(pm.get('amount') or 0):,.0f} · **{pm.get('status')}** ({pm.get('type') or 'Payment'})"
                for pm in scoped_pays[:7]
            ]
            reply = f"**{title_lbl}**: **{len(scoped_pays)}** transaction(s) totaling **₹{total_amt:,.0f}**.\n" + ("\n".join(lines) if lines else "No matching payment records found.")
            return {
                "intent": "QUERY_PAYMENT",
                "reply": reply,
                "data": {"payments": scoped_pays[:10]},
            }

        # 5. Brokers Query
        if re.search(r"\b(broker|brokers|channel\s*partner|commission|realtor|agency)\b", lower):
            matched_b = [b for b in brokers if (b.get("name") or "").lower() in lower]
            target_b = matched_b or brokers
            lines = [
                f"• **{b['name']}** ({b.get('agency') or b.get('contactPerson') or 'Channel Partner'}) — Phone: {b.get('phone') or 'N/A'} · Commission: **{b.get('commission', 2.0)}%**"
                for b in target_b[:8]
            ]
            return {
                "intent": "QUERY_BROKER",
                "reply": f"**Channel Partners / Brokers ({len(target_b)})**:\n" + ("\n".join(lines) if lines else "No brokers registered."),
                "data": {"brokers": target_b[:10]},
            }

        # 6. Documents / Legal Query
        if re.search(r"\b(document|documents|rera|7/12|satbara|sale\s*deed|na\s*order|noc|sanction|legal)\b", lower):
            matched_docs = [
                d for d in documents
                if (not matched_project or d.get("projectId") == matched_project["id"])
                and (
                    not any(k in lower for k in ["rera", "7/12", "satbara", "deed", "noc", "na"])
                    or any(k in (d.get("name", "") + " " + d.get("type", "")).lower() for k in re.findall(r"rera|7/12|satbara|deed|noc|na|sanction", lower))
                )
            ]
            if not matched_docs:
                matched_docs = documents
            lines = [
                f"• **{d.get('name')}** — {d.get('type')} · Status: **{d.get('status')}** · Reg: `{d.get('regNumber', 'N/A')}`"
                for d in matched_docs[:7]
            ]
            return {
                "intent": "QUERY_DOCUMENT",
                "reply": f"**Legal & Project Documents ({len(matched_docs)})**:\n" + "\n".join(lines),
                "data": {"documents": matched_docs[:10]},
            }

        # 7. Specific Project or List All Projects
        if matched_project:
            p = matched_project
            loc = p.get("locationDetails") or {}
            surveys = ", ".join(loc.get("surveyNumbers") or []) or "N/A"
            reply = (
                f"**{p['name']}** (`{p.get('status')}`)\n"
                f"• **Location**: {p.get('location')} (Pincode: {loc.get('pincode') or 'N/A'})\n"
                f"• **Developer**: {p.get('developer')} | **Type**: {p.get('type')} ({p.get('landClassification')})\n"
                f"• **Total Area**: {p.get('totalArea')} | **Survey/Gut Nos**: {surveys}\n"
                f"• **Authority / RERA**: {loc.get('approvingAuthority') or 'N/A'} | `{loc.get('reraNo') or 'N/A'}`\n"
                f"• **Plot Inventory**: **{p.get('totalPlots', 0)}** total — **{p.get('availablePlots', 0)}** Available, **{p.get('soldPlots', 0)}** Sold, **{p.get('reservedPlots', 0)}** Reserved\n"
                f"• **Booked Revenue**: ₹{float(p.get('revenue') or 0):,.0f}"
            )
            proj_plots = [pl for pl in plots if pl["projectId"] == p["id"]]
            return {
                "intent": "QUERY_PROJECT",
                "reply": reply,
                "data": {"projects": [p], "plots": proj_plots[:8]},
            }

        # 8. Portfolio / All Projects / Summary
        total_plots = sum(p.get("totalPlots", 0) for p in projects)
        total_avail = sum(p.get("availablePlots", 0) for p in projects)
        total_sold = sum(p.get("soldPlots", 0) for p in projects)
        total_rev = sum(float(p.get("revenue") or 0) for p in projects)
        proj_lines = [
            f"• **{p['name']}** ({p.get('location')}) — {p.get('totalArea')} · {p.get('totalPlots', 0)} plots ({p.get('availablePlots', 0)} avail / {p.get('soldPlots', 0)} sold)"
            for p in projects[:8]
        ]
        reply = (
            f"**Kshetra ERP Portfolio Summary**\n"
            f"• **Projects**: {len(projects)} | **Total Plots**: {total_plots} ({total_avail} Available, {total_sold} Sold)\n"
            f"• **Customers**: {len(customers)} | **Payments Recorded**: {len(payments)} | **Brokers**: {len(brokers)}\n"
            f"• **Tracked Sales Revenue**: ₹{total_rev:,.0f}\n\n"
            f"**Active Projects:**\n" + ("\n".join(proj_lines) if proj_lines else "No projects created yet.")
        )
        return {
            "intent": "QUERY_PORTFOLIO",
            "reply": reply,
            "data": {
                "projects": projects[:8],
                "summaryMetrics": {
                    "totalProjects": len(projects),
                    "totalPlots": total_plots,
                    "availablePlots": total_avail,
                    "soldPlots": total_sold,
                    "totalCustomers": len(customers),
                    "totalPayments": len(payments),
                    "totalRevenue": total_rev,
                },
            },
        }


erp_query_engine_instance = ErpQueryEngine()
