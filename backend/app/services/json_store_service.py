import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

DEFAULT_JSON_STORE_DIR = Path(__file__).resolve().parent.parent / "db" / "json_store"


def _get_store_root() -> Path:
    override = os.getenv("KSHETRA_JSON_DB_DIR", "").strip()
    root = Path(override) if override else DEFAULT_JSON_STORE_DIR
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_slug(val: Any) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(val or "item").strip())
    return cleaned.strip("._-") or "item"


def _timestamp_token() -> str:
    now = datetime.now(timezone.utc)
    return f"{now.strftime('%Y%m%d_%H%M%S_%f')}_{uuid.uuid4().hex[:4]}"


class JsonStoreService:
    """
    Persists timestamped, human-readable JSON files inside `backend/app/db/json_store/`
    whenever any project, boundary, layout, plot, booking, customer, broker, payment,
    or user record is created or updated. Always creates a new JSON file per event.
    """

    def write_new_record(
        self,
        category: str,
        prefix: str,
        record_id: Any,
        payload: Dict[str, Any],
    ) -> Optional[Path]:
        try:
            root = _get_store_root()
            safe_cat = _safe_slug(category)
            target_dir = root / safe_cat
            target_dir.mkdir(parents=True, exist_ok=True)

            filename = f"{_safe_slug(prefix)}_{_safe_slug(record_id)}_{_timestamp_token()}.json"
            file_path = target_dir / filename

            envelope = {
                "savedAt": datetime.now(timezone.utc).isoformat(),
                "category": safe_cat,
                "recordId": str(record_id or ""),
                "fileName": filename,
                "data": payload,
            }
            file_path.write_text(
                json.dumps(envelope, indent=2, ensure_ascii=False, default=str),
                encoding="utf-8",
            )
            return file_path
        except Exception as exc:
            logger.warning(f"Failed writing JSON store record ({category}/{record_id}): {exc}")
            return None

    def write_project_snapshot(
        self,
        db: Session,
        project_id: str,
        event: str = "update",
        extra: Optional[Dict[str, Any]] = None,
    ) -> Optional[Path]:
        if not project_id:
            return None
        try:
            from app.models.project import Project, ProjectPlot, PlotBooking, GeneratedLayoutVariant
            from app.models.crm import CrmCustomer, CrmPayment, CrmBroker
            from app.services.project_dto_formatter import ProjectDtoFormatter

            project = db.query(Project).filter(Project.id == project_id).first()
            project_dto = ProjectDtoFormatter.format_project_response(project) if project else None

            plots = db.query(ProjectPlot).filter(ProjectPlot.project_id == project_id).all()
            plots_payload = [
                {
                    "id": p.id,
                    "plotNumber": p.plot_number,
                    "status": p.status,
                    "areaSqft": float(p.calculated_area_sqft or 0),
                    "facing": p.facing_direction,
                    "basePrice": float(p.base_price or 0),
                    "customerId": p.customer_id,
                    "notes": p.notes,
                }
                for p in plots
            ]

            bookings = db.query(PlotBooking).filter(PlotBooking.project_id == project_id).all()
            bookings_payload = [
                {
                    "id": b.id,
                    "plotId": b.plot_id,
                    "customerName": b.customer_name,
                    "customerPhone": b.customer_phone,
                    "totalAmount": float(b.total_amount or 0),
                    "paidAmount": float(b.paid_amount or 0),
                    "remainingAmount": float(b.remaining_amount or 0),
                    "paymentStatus": b.payment_status,
                    "bookingStatus": b.booking_status,
                }
                for b in bookings
            ]

            variants = db.query(GeneratedLayoutVariant).filter(GeneratedLayoutVariant.project_id == project_id).all()
            variants_payload = [
                {
                    "id": v.id,
                    "variantNumber": v.variant_number,
                    "strategyName": v.strategy_name,
                    "totalPlots": v.total_plots,
                    "totalAreaSqft": v.total_area_sqft,
                    "utilizationPercent": v.utilization_percent,
                    "isSelected": bool(v.is_selected),
                }
                for v in variants
            ]

            customers = db.query(CrmCustomer).filter(CrmCustomer.project_id == project_id).all()
            customers_payload = [
                {
                    "id": c.id,
                    "name": c.name,
                    "phone": c.phone,
                    "email": c.email,
                    "assignedPlots": json.loads(c.assigned_plots_json or "[]"),
                    "totalInvested": float(c.total_invested or 0),
                    "brokerName": c.broker_name,
                }
                for c in customers
            ]

            payments = db.query(CrmPayment).filter(CrmPayment.project_id == project_id).all()
            payments_payload = [
                {
                    "id": p.id,
                    "customerId": p.customer_id,
                    "customerName": p.customer_name,
                    "plotNo": p.plot_no or p.plot_id,
                    "amount": float(p.amount or 0),
                    "status": p.status,
                    "method": p.method,
                    "receipt": p.receipt,
                    "brokerName": p.broker_name,
                }
                for p in payments
            ]

            brokers = db.query(CrmBroker).all()
            brokers_payload = [
                {"id": b.id, "name": b.name, "phone": b.phone, "agency": b.agency}
                for b in brokers
            ]

            snapshot = {
                "event": event,
                "project": project_dto,
                "plots": plots_payload,
                "bookings": bookings_payload,
                "variants": variants_payload,
                "customers": customers_payload,
                "payments": payments_payload,
                "brokers": brokers_payload,
            }
            if extra:
                snapshot["extra"] = extra

            return self.write_new_record("projects", "project", project_id, snapshot)
        except Exception as exc:
            logger.warning(f"Failed writing project JSON snapshot ({project_id}): {exc}")
            return None

    def list_files(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        root = _get_store_root()
        files: List[Dict[str, Any]] = []
        search_dirs = [root / _safe_slug(category)] if category else [p for p in root.iterdir() if p.is_dir()]
        for d in search_dirs:
            if not d.exists() or not d.is_dir():
                continue
            for fp in sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
                stat = fp.stat()
                files.append({
                    "category": d.name,
                    "fileName": fp.name,
                    "relativePath": f"{d.name}/{fp.name}",
                    "sizeBytes": stat.st_size,
                    "modifiedAt": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                })
        return files

    def read_file(self, category: str, filename: str) -> Optional[Dict[str, Any]]:
        root = _get_store_root().resolve()
        candidate = (root / _safe_slug(category) / filename).resolve()
        if not candidate.is_relative_to(root) or candidate.suffix != ".json" or not candidate.is_file():
            return None
        return json.loads(candidate.read_text(encoding="utf-8"))


json_store_instance = JsonStoreService()
