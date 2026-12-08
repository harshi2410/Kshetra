# Kshetra LandOS
deployed : https://kshetra-app.onrender.com
**AI Real Estate Operating System & Maharashtra UDCPR 2020 Plot Layout Generator**

LandOS combines automated boundary perception (satellite/aerial imagery, blueprints, PDFs, and DXF CAD files) with a computational-geometry layout generation engine (`Shapely` / GEOS + `OpenCV`) and an interactive React + Leaflet workspace.

---

## Key Capabilities

- **Multi-Format Boundary Perception (`backend/app/engine/`)**:
  - Extracts land boundaries from satellite/aerial imagery (`satellite_boundary_detector.py`), scanned/vector PDFs, raster blueprints, and `.dxf` CAD files (`boundary_detection_engine.py`, `cad_parser.py`).
  - Supports interactive vertex editing, georeferencing, and boundary locking.
- **Maharashtra UDCPR 2020 Planning Norms (`planning_norms_engine.py`)**:
  - Enforces authority-specific setbacks, internal/main road widths, recreational open space (Rule 3.4), civic amenity space (Rule 3.5), and utility reservations across Maharashtra planning jurisdictions (PMC, PCMC, BMC, PMRDA, UDCPR Standard, etc.).
- **Multi-Alternative 2D Layout Generator (`backend/app/engine/layout_generator/`)**:
  - Produces up to 3 distinct compliant layout variants (Orthogonal Grid, Arterial Circulation Loop, Central Courtyard), validates 12 hard geometric constraints, and exports SVG, GeoJSON, DXF, and CSV.
- **Project & Inventory Workspace (`frontend/`)**:
  - React + Vite + TailwindCSS UI with project creation wizard, interactive SVG/Leaflet satellite map, plot drawer, review & approval lifecycle, CRM/sales tracking, and analytics.

---

## Project Structure

```text
landos/
├── backend/
│   ├── alembic/                  # Database migrations
│   ├── app/
│   │   ├── api/v1/               # FastAPI routers & endpoints
│   │   ├── core/                 # Settings & configuration
│   │   ├── db/                   # SQLAlchemy session, init/migrations & engine test suites
│   │   ├── engine/               # Boundary detection, UDCPR norms & layout generator
│   │   ├── models/               # ORM models
│   │   ├── schemas/              # Pydantic schemas
│   │   └── services/             # Review, versioning, benchmark & ground truth services
│   ├── tests/                    # API & UDCPR generation tests
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── auth/                 # Auth context & Google OAuth integration
│   │   ├── components/           # Geometry editor, boundary confirmation & UI kit
│   │   ├── pages/                # Dashboard, Projects workspace, LayoutMap, CRM views
│   │   ├── services/             # Backend API clients
│   │   └── utils/                # Geo-projection & formatting helpers
│   └── package.json
├── docs/                         # Architecture reports & design documentation
├── scripts/start-backend.js      # Cross-platform backend launcher
├── main.py                       # Root ASGI entrypoint
├── package.json                  # Unified dev/build scripts
├── pytest.ini                    # Root pytest configuration
├── start_all.bat                 # Windows CMD full-stack launcher
└── start_all.ps1                 # Windows PowerShell full-stack launcher
```

---

## Prerequisites

- **Python** 3.10+ (tested on Python 3.12)
- **Node.js** 18+ and **npm**

---

## Setup

### 1. Environment Configuration

Copy the example environment templates and customize if needed (SQLite is used by default for local development):

```bash
cp .env.example .env
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env
```

### 2. Backend Dependencies

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r backend/requirements.txt
```

### 3. Frontend & Root Dependencies

```bash
npm run install:all
```

---

## Running the Application

Start both the FastAPI backend (`http://127.0.0.1:8000`) and Vite frontend (`http://localhost:5173`) together:

```bash
npm run dev
```

Or on Windows:

```powershell
.\start_all.ps1
```

- **Frontend UI:** `http://localhost:5173`
- **Backend API & Swagger Docs:** `http://127.0.0.1:8000/docs`

On startup, `backend/app/main.py` automatically runs `init_db()` to create SQLite/PostgreSQL tables, apply column migrations, and seed initial demonstration projects if the database is empty.

---

## Running Tests & Build Verification

### Backend Tests (56 tests)

```bash
pytest
```

### Frontend Unit Tests, Lint & Production Build

```bash
npx --prefix frontend vitest run
npm run lint --prefix frontend
npm run build --prefix frontend
```
