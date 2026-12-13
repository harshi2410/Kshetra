import sys
import os
import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from sqlalchemy import text

# Add backend directory to sys.path
backend_dir = Path(__file__).resolve().parent.parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from app.db.session import engine, SessionLocal
from app.models import (
    Base, Project, ProjectLocation, ProjectSurvey, ProjectCommercial, ProjectLegal, ProjectPlot
)
from app.models.crm import CrmCustomer, CrmBroker, CrmPayment

logger = logging.getLogger(__name__)

def migrate_columns():
    """
    Applies non-destructive schema migrations for existing SQLite and PostgreSQL databases.
    Adds any missing columns to projects, project_plots, and layout_sources tables.
    """
    dialect = engine.dialect.name
    logger.info(f"Checking database schema migrations for dialect: {dialect}...")

    with engine.begin() as conn:
        if dialect == "sqlite":
            # 1. Projects table
            try:
                existing_proj_cols = {
                    row[1] for row in conn.execute(text("PRAGMA table_info(projects)")).fetchall()
                }
                project_col_defs = {
                    "generation_mode": "VARCHAR(50) DEFAULT 'AUTO_GENERATE'",
                    "land_length_ft": "REAL",
                    "land_breadth_ft": "REAL",
                    "land_polygon_json": "TEXT",
                    "entry_points_json": "TEXT",
                    "desired_plot_size_sqft": "REAL DEFAULT 1200.0",
                    "min_plot_sqft": "REAL DEFAULT 800.0",
                    "max_plot_sqft": "REAL DEFAULT 4000.0",
                    "road_width_ft": "REAL DEFAULT 30.0",
                    "setback_ft": "REAL DEFAULT 10.0",
                    "garden_percentage": "REAL DEFAULT 10.0",
                    "satellite_coords_json": "TEXT",
                    "workspace_id": "VARCHAR(36)",
                    "created_by": "VARCHAR(36)",
                }
                for col_name, col_type in project_col_defs.items():
                    if col_name not in existing_proj_cols:
                        conn.execute(text(f"ALTER TABLE projects ADD COLUMN {col_name} {col_type};"))
                        logger.info(f"SQLite migration: Added column 'projects.{col_name}'")
            except Exception as e:
                logger.warning(f"Note on SQLite projects migration: {e}")

            # 2. Project_plots table
            try:
                existing_plot_cols = {
                    row[1] for row in conn.execute(text("PRAGMA table_info(project_plots)")).fetchall()
                }
                plot_col_defs = {
                    "notes": "TEXT",
                    "customer_id": "VARCHAR(36)",
                    "reservation_date": "TIMESTAMP",
                }
                for col_name, col_type in plot_col_defs.items():
                    if col_name not in existing_plot_cols:
                        conn.execute(text(f"ALTER TABLE project_plots ADD COLUMN {col_name} {col_type};"))
                        logger.info(f"SQLite migration: Added column 'project_plots.{col_name}'")
            except Exception as e:
                logger.warning(f"Note on SQLite project_plots migration: {e}")

            # 3. Layout_sources table
            try:
                existing_layout_cols = {
                    row[1] for row in conn.execute(text("PRAGMA table_info(layout_sources)")).fetchall()
                }
                layout_col_defs = {
                    "layout_status": "VARCHAR(50) DEFAULT 'DRAFT'",
                    "layout_version": "INTEGER DEFAULT 1",
                    "geometry_revision": "INTEGER DEFAULT 1",
                    "approved_at": "TIMESTAMP",
                    "approved_by": "VARCHAR(150)",
                }
                for col_name, col_type in layout_col_defs.items():
                    if col_name not in existing_layout_cols:
                        conn.execute(text(f"ALTER TABLE layout_sources ADD COLUMN {col_name} {col_type};"))
                        logger.info(f"SQLite migration: Added column 'layout_sources.{col_name}'")
            except Exception as e:
                logger.warning(f"Note on SQLite layout_sources migration: {e}")

        elif dialect == "postgresql":
            try:
                conn.execute(text("ALTER TABLE project_plots ADD COLUMN IF NOT EXISTS notes TEXT;"))
                conn.execute(text("ALTER TABLE project_plots ADD COLUMN IF NOT EXISTS customer_id VARCHAR(36);"))
                conn.execute(text("ALTER TABLE project_plots ADD COLUMN IF NOT EXISTS reservation_date TIMESTAMP WITH TIME ZONE;"))
                conn.execute(text("ALTER TABLE layout_sources ADD COLUMN IF NOT EXISTS layout_status VARCHAR(50) DEFAULT 'DRAFT';"))
                conn.execute(text("ALTER TABLE layout_sources ADD COLUMN IF NOT EXISTS layout_version INTEGER DEFAULT 1;"))
                conn.execute(text("ALTER TABLE layout_sources ADD COLUMN IF NOT EXISTS geometry_revision INTEGER DEFAULT 1;"))
                conn.execute(text("ALTER TABLE layout_sources ADD COLUMN IF NOT EXISTS approved_at TIMESTAMP WITH TIME ZONE;"))
                conn.execute(text("ALTER TABLE layout_sources ADD COLUMN IF NOT EXISTS approved_by VARCHAR(150);"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS generation_mode VARCHAR(50) DEFAULT 'AUTO_GENERATE';"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS land_length_ft DOUBLE PRECISION;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS land_breadth_ft DOUBLE PRECISION;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS land_polygon_json TEXT;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS entry_points_json TEXT;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS desired_plot_size_sqft DOUBLE PRECISION DEFAULT 1200.0;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS min_plot_sqft DOUBLE PRECISION DEFAULT 800.0;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS max_plot_sqft DOUBLE PRECISION DEFAULT 4000.0;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS road_width_ft DOUBLE PRECISION DEFAULT 30.0;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS setback_ft DOUBLE PRECISION DEFAULT 10.0;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS garden_percentage DOUBLE PRECISION DEFAULT 10.0;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS satellite_coords_json TEXT;"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS workspace_id VARCHAR(36);"))
                conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS created_by VARCHAR(36);"))
            except Exception as e:
                logger.warning(f"Note on PostgreSQL column migration: {e}")

def seed_initial_data_if_empty():
    """
    Seeds structured baseline projects, plots, and CRM records if the database is empty.
    """
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if db.query(Project).count() == 0:
            logger.info("Database is empty — seeding structured baseline projects...")

            seed_projects = [
                {
                    "id": "a1b2c3d4-1111-4000-8000-000000000001",
                    "name": "Sahyadri Crest",
                    "developer": "Kshetra Infra Developers",
                    "type": "Residential",
                    "land_class": "N.A. Residential",
                    "desc": "Plotted residential enclave in Kharadi with PMRDA-compliant 30 ft internal roads and open garden spaces.",
                    "length": 450.0,
                    "breadth": 320.0,
                    "poly": "[[0,0],[450,0],[450,320],[0,320],[0,0]]",
                    "sat": "[[18.5522,73.9410],[18.5522,73.9424],[18.5508,73.9424],[18.5508,73.9410],[18.5522,73.9410]]",
                    "loc": ("Maharashtra", "Pune", "Haveli", "Kharadi", "411014", 18.5515, 73.9417),
                    "survey": "Gut 142/1A",
                    "comm": (4.5, "Acres", 2800.0, 3360000.0, 5600000.0),
                    "legal": ("P52100051401", "PMRDA"),
                },
                {
                    "id": "a1b2c3d4-2222-4000-8000-000000000002",
                    "name": "Vindhya Meadows",
                    "developer": "Kshetra Infra Developers",
                    "type": "Residential",
                    "land_class": "N.A. Residential",
                    "desc": "NMRDA-sanctioned residential layout near MIHAN corridor with landscaped parks and underground utilities.",
                    "length": 360.0,
                    "breadth": 260.0,
                    "poly": "[[0,0],[360,0],[360,260],[0,260],[0,0]]",
                    "sat": "[[21.0602,79.0481],[21.0602,79.0495],[21.0588,79.0495],[21.0588,79.0481],[21.0602,79.0481]]",
                    "loc": ("Maharashtra", "Nagpur", "Hingna", "Nagpur", "441108", 21.0595, 79.0488),
                    "survey": "Khasra 84/2",
                    "comm": (3.2, "Acres", 1850.0, 2220000.0, 3700000.0),
                    "legal": ("P50500048912", "NMRDA"),
                },
                {
                    "id": "a1b2c3d4-3333-4000-8000-000000000003",
                    "name": "Deccan Business Enclave",
                    "developer": "Deccan Urban Ventures",
                    "type": "Commercial",
                    "land_class": "Commercial NA",
                    "desc": "Highway-facing commercial plotted hub designed for showrooms, offices, and logistics.",
                    "length": 300.0,
                    "breadth": 220.0,
                    "poly": "[[0,0],[300,0],[300,220],[0,220],[0,0]]",
                    "sat": "[[19.9569,73.7647],[19.9569,73.7661],[19.9555,73.7661],[19.9555,73.7647],[19.9569,73.7647]]",
                    "loc": ("Maharashtra", "Nashik", "Nashik", "Nashik", "422010", 19.9562, 73.7654),
                    "survey": "Survey 218/B",
                    "comm": (2.0, "Acres", 3400.0, 4080000.0, 6800000.0),
                    "legal": ("P51600050234", "NMC"),
                },
            ]

            for sp in seed_projects:
                db.add(Project(
                    id=sp["id"],
                    name=sp["name"],
                    developer_name=sp["developer"],
                    project_type=sp["type"],
                    land_classification=sp["land_class"],
                    status="ACTIVE",
                    description=sp["desc"],
                    generation_mode="AUTO_GENERATE",
                    land_length_ft=sp["length"],
                    land_breadth_ft=sp["breadth"],
                    land_polygon_json=sp["poly"],
                    satellite_coords_json=sp["sat"],
                    desired_plot_size_sqft=1200.0,
                    min_plot_sqft=800.0,
                    max_plot_sqft=4000.0,
                    road_width_ft=30.0,
                    setback_ft=10.0,
                    garden_percentage=10.0,
                    created_at=now,
                    updated_at=now,
                ))
                st, dist, tal, city, pin, lat, lng = sp["loc"]
                db.add(ProjectLocation(
                    id=str(uuid.uuid4()),
                    project_id=sp["id"],
                    state=st,
                    district=dist,
                    taluka=tal,
                    city_village=city,
                    pincode=pin,
                    latitude=lat,
                    longitude=lng,
                ))
                db.add(ProjectSurvey(
                    id=str(uuid.uuid4()),
                    project_id=sp["id"],
                    survey_number=sp["survey"],
                ))
                ga, au, br, pmin, pmax = sp["comm"]
                db.add(ProjectCommercial(
                    id=str(uuid.uuid4()),
                    project_id=sp["id"],
                    gross_land_area=ga,
                    area_unit=au,
                    base_rate_per_sqft=br,
                    min_price=pmin,
                    max_price=pmax,
                ))
                rera, auth = sp["legal"]
                db.add(ProjectLegal(
                    id=str(uuid.uuid4()),
                    project_id=sp["id"],
                    rera_number=rera,
                    approval_authority=auth,
                ))

            # Seed plots matching frontend/src/data/plots.json if available
            plots_path = Path(__file__).resolve().parent.parent.parent.parent / "frontend" / "src" / "data" / "plots.json"
            if plots_path.exists():
                for idx, pl in enumerate(json.loads(plots_path.read_text(encoding="utf-8"))):
                    col = idx % 4
                    row = idx // 4
                    x0, y0 = 20 + col * 65, 20 + row * 55
                    poly_geo = json.dumps({
                        "type": "Feature",
                        "properties": {
                            "plotNumber": pl["plotNo"],
                            "areaSqft": pl["area"],
                            "dimensions": pl.get("dimensions", "30x40"),
                            "facing": pl.get("facing", "East"),
                            "isCorner": bool(pl.get("isCorner")),
                        },
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[x0, y0], [x0 + 50, y0], [x0 + 50, y0 + 40], [x0, y0 + 40], [x0, y0]]],
                        },
                    })
                    db.add(ProjectPlot(
                        id=pl["id"],
                        project_id=pl["projectId"],
                        plot_number=pl["plotNo"],
                        polygon_geojson=poly_geo,
                        calculated_area_sqft=pl["area"],
                        facing_direction=str(pl.get("facing", "EAST")).upper(),
                        centroid_x=x0 + 25,
                        centroid_y=y0 + 20,
                        status=str(pl.get("status", "AVAILABLE")).upper(),
                        base_price=pl["price"],
                        notes=pl.get("notes") or None,
                        customer_id=pl.get("customerId"),
                    ))

            db.commit()
            logger.info("Successfully seeded structured baseline projects and plots!")

        data_dir = Path(__file__).resolve().parent.parent.parent.parent / "frontend" / "src" / "data"
        if db.query(CrmBroker).count() == 0 and (data_dir / "brokers.json").exists():
            for b in json.loads((data_dir / "brokers.json").read_text(encoding="utf-8")):
                db.add(CrmBroker(
                    id=b["id"],
                    name=b["name"],
                    phone=b.get("phone", ""),
                    agency=b.get("agency") or b["name"],
                    commission=float(b.get("commission", 2.0)),
                ))
            db.commit()

        if db.query(CrmCustomer).count() == 0 and (data_dir / "customers.json").exists():
            for c in json.loads((data_dir / "customers.json").read_text(encoding="utf-8")):
                db.add(CrmCustomer(
                    id=c["id"],
                    name=c["name"],
                    phone=c.get("phone", ""),
                    email=c.get("email", ""),
                    city=c.get("city", "Pune"),
                    address=c.get("address", ""),
                    pan=c.get("pan", "PENDING"),
                    aadhar=c.get("aadhar", "PENDING"),
                    project_id=c.get("projectId", "a1b2c3d4-1111-4000-8000-000000000001"),
                    assigned_plots_json=json.dumps(c.get("assignedPlots", [])),
                    plot_projects_json=json.dumps(c.get("plotProjects", {})),
                    broker_id=c.get("brokerId"),
                    broker_name=c.get("brokerName"),
                    total_invested=float(c.get("totalInvested", 0)),
                    status=c.get("status", "Active"),
                    agreement_status=c.get("agreementStatus", "Token Recd & Verified"),
                    payment_status=c.get("paymentStatus", "Awaiting Payment"),
                    booking_date=c.get("bookingDate"),
                ))
            db.commit()

        if db.query(CrmPayment).count() == 0 and (data_dir / "payments.json").exists():
            for p in json.loads((data_dir / "payments.json").read_text(encoding="utf-8")):
                db.add(CrmPayment(
                    id=p["id"],
                    customer_id=p.get("customerId"),
                    customer_name=p.get("customerName", ""),
                    project_id=p.get("projectId", "a1b2c3d4-1111-4000-8000-000000000001"),
                    plot_id=p.get("plotId", "P-01"),
                    plot_no=p.get("plotNo", "P-01"),
                    amount=float(p.get("amount", 0)),
                    type=p.get("type", "Full Payment (100%)"),
                    method=p.get("method", "RTGS / NEFT"),
                    status=p.get("status", "Completed"),
                    due_date=p.get("dueDate"),
                    paid_date=p.get("paidDate"),
                    receipt=p.get("receipt"),
                    transaction_ref=p.get("transactionRef"),
                    broker_id=p.get("brokerId"),
                    broker_name=p.get("brokerName"),
                    bank_name=p.get("bankName", "HDFC Bank"),
                    notes=p.get("notes", ""),
                ))
            db.commit()
    except Exception as e:
        db.rollback()
        logger.warning(f"Note on initial seed data: {e}")
    finally:
        db.close()

_DB_INITIALIZED = False

def init_db():
    """
    Initializes database tables, runs column migrations, and seeds initial data.
    Safe to run repeatedly on startup across any developer machine.
    """
    global _DB_INITIALIZED
    logger.info("Initializing database schema...")
    Base.metadata.create_all(bind=engine)
    migrate_columns()
    seed_initial_data_if_empty()
    _DB_INITIALIZED = True
    logger.info("Database initialization and schema checks completed successfully!")

def ensure_db_initialized():
    """Lazy one-time retry if startup lifespan init_db failed (e.g. cold cloud Postgres)."""
    if _DB_INITIALIZED:
        return
    init_db()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    init_db()
