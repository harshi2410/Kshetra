"""
Test FastAPI endpoints for Maharashtra Planning Norms & Layout Generation.
"""

import pytest
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


from app.db.base import Base
from app.db.session import engine

# Ensure tables are created in SQLite test DB
Base.metadata.create_all(bind=engine)


def test_api_planning_jurisdictions():
    response = client.get("/api/v1/planning-norms/jurisdictions")
    assert response.status_code == 200
    data = response.json()
    assert "authorities" in data
    assert len(data["authorities"]) >= 10
    auth_ids = [a["id"] for a in data["authorities"]]
    assert "IN_MH_PMC" in auth_ids


def test_api_planning_norms_evaluate():
    payload = {
        "jurisdictionId": "IN_MH_PMC",
        "landAreaSqm": 8000.0,
        "landUse": "RESIDENTIAL",
        "isCongested": False
    }
    response = client.post("/api/v1/planning-norms/evaluate", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["openSpacePercentage"] == 10.0
    assert data["amenitySpacePercentage"] == 5.0
    assert data["internalRoadWidthM"] == 9.0
    assert data["minPlotAreaSqm"] == 100.0


def test_api_generate_layouts_and_variants():
    # 1. Create a dedicated test project for test isolation
    create_payload = {
        "name": "Pune Green Enclave Test",
        "developer": "Godrej Properties",
        "type": "Residential",
        "landClassification": "N.A. Residential",
        "description": "Test plotting layout project",
        "state": "Maharashtra",
        "district": "Pune",
        "taluka": "Haveli",
        "cityVillage": "Pune",
        "pincode": "411001",
        "surveyNumbers": ["45/1A", "45/1B"],
        "grossArea": 2.0,
        "areaUnit": "Acres"
    }
    create_resp = client.post("/api/v1/projects", json=create_payload)
    assert create_resp.status_code == 201
    proj_id = create_resp.json()["id"]

    # 2. Trigger generate layouts
    gen_payload = {
        "lengthFt": 320.0,
        "breadthFt": 220.0,
        "jurisdictionId": "IN_MH_PMC",
        "cityArea": "Pune",
        "landUse": "RESIDENTIAL",
        "isCongested": False,
        "planningRegulation": "UDCPR_2020"
    }
    gen_resp = client.post(f"/api/v1/projects/{proj_id}/generate-layouts", json=gen_payload)
    assert gen_resp.status_code == 200
    gen_data = gen_resp.json()

    assert gen_data["validOptionsCount"] in [2, 3]
    assert len(gen_data["variants"]) == gen_data["validOptionsCount"]
    first_var = gen_data["variants"][0]
    assert "OPTION 1" in first_var["optionBadge"]
    assert first_var["complianceStatus"] == "PASS"

    # 3. Fetch variants list
    var_list_resp = client.get(f"/api/v1/projects/{proj_id}/variants")
    assert var_list_resp.status_code == 200
    variants = var_list_resp.json()
    assert len(variants) >= 2

    # 4. Fetch SVG for active variant (13K)
    svg_resp = client.get(f"/api/v1/projects/{proj_id}/variants/{first_var['id']}/svg")
    assert svg_resp.status_code == 200
    svg_data = svg_resp.json()
    assert "<svg" in svg_data["svgContent"]
    assert "RECREATIONAL OPEN SPACE" in svg_data["svgContent"]
    assert "GRAPHIC SCALE" in svg_data["svgContent"]

    # 5. Fetch model JSON
    model_resp = client.get(f"/api/v1/projects/{proj_id}/variants/{first_var['id']}/model")
    assert model_resp.status_code == 200
    model = model_resp.json()
    assert "plots" in model
    assert "roads" in model
    assert "amenities" in model


def test_api_boundary_detection_and_confirmation():
    # 1. Fetch or create project
    p_resp = client.get("/api/v1/projects")
    assert p_resp.status_code == 200
    projects = p_resp.json()
    assert len(projects) > 0
    proj_id = projects[0]["id"]

    # 2. Detect boundary with parameters
    detect_resp = client.post(
        f"/api/v1/projects/{proj_id}/detect-boundary",
        json={"epsilonRatio": 0.012, "detectionMode": "AUTO"}
    )
    assert detect_resp.status_code == 200
    detect_data = detect_resp.json()
    assert "polygon" in detect_data
    assert len(detect_data["polygon"]) >= 3
    assert detect_data["status"] == "DETECTED"

    # 3. Confirm boundary
    poly = detect_data["polygon"]
    confirm_resp = client.post(
        f"/api/v1/projects/{proj_id}/confirm-boundary",
        json={"polygonVertices": poly, "polygon": poly, "boundaryConfirmed": True}
    )
    assert confirm_resp.status_code == 200
    confirm_data = confirm_resp.json()
    assert confirm_data["status"] == "LOCKED"
    assert confirm_data["isLocked"] is True
    assert confirm_data["areaSqft"] > 0

    # 4. Generate 2D Layout inside confirmed boundary
    gen_resp = client.post(
        f"/api/v1/projects/{proj_id}/generate-layouts",
        json={"lengthFt": 350.0, "breadthFt": 240.0, "polygonVertices": poly}
    )
    assert gen_resp.status_code == 200
    gen_data = gen_resp.json()
    assert gen_data["validOptionsCount"] >= 1


def test_api_upload_cad_blueprint_detects_real_l_shape(tmp_path):
    """Verify uploading an L-shaped CAD blueprint extracts the real 6-vertex L-shape, not a default trapezoid."""
    import cv2
    import numpy as np

    h, w = 720, 960
    cad = np.full((h, w, 3), (48, 28, 16), dtype=np.uint8)
    pts_cad = np.array([[140, 120], [780, 120], [780, 360], [560, 360], [560, 590], [140, 590]], np.int32)
    cv2.polylines(cad, [pts_cad], isClosed=True, color=(245, 245, 245), thickness=4)
    img_path = tmp_path / "cad_blueprint_parcel.png"
    cv2.imwrite(str(img_path), cad)

    create_resp = client.post(
        "/api/v1/projects",
        json={
            "name": "CAD L-Shape Regression Test",
            "developer": "LandOS",
            "type": "Residential",
            "landClassification": "N.A. Residential",
            "state": "Maharashtra",
            "district": "Pune",
            "taluka": "Haveli",
            "cityVillage": "Pune",
            "pincode": "411001",
            "surveyNumbers": ["45/1A"],
            "grossArea": 2.0,
            "areaUnit": "Acres",
        },
    )
    assert create_resp.status_code == 201
    proj_id = create_resp.json()["id"]

    # 1. Upload via /layouts then call /detect-boundary
    with open(img_path, "rb") as f:
        up_resp = client.post(
            f"/api/v1/projects/{proj_id}/layouts",
            files={"file": ("cad_blueprint_parcel.png", f, "image/png")},
            data={"scale_ratio": "1:500"},
        )
    assert up_resp.status_code == 201

    det_resp = client.post(
        f"/api/v1/projects/{proj_id}/detect-boundary",
        json={"detectionMode": "AUTO"},
    )
    assert det_resp.status_code == 200
    det_data = det_resp.json()
    assert det_data["inputCategory"] == "CAD_TECHNICAL"
    # L-shape has 6 distinct vertices (+ closing vertex = 7)
    assert len(det_data["polygon"]) >= 7

    # 2. Direct upload-and-detect endpoint
    with open(img_path, "rb") as f:
        direct_resp = client.post(
            f"/api/v1/projects/{proj_id}/detect-boundary-upload",
            files={"file": ("cad_blueprint_parcel.png", f, "image/png")},
        )
    assert direct_resp.status_code == 200
    direct_data = direct_resp.json()
    assert direct_data["inputCategory"] == "CAD_TECHNICAL"
    assert len(direct_data["polygon"]) >= 7


def test_auth_config_and_hosted_cors_and_health():
    """Verify public auth config, health check, CORS for hosted links, and API 404 isolation."""
    cfg_resp = client.get("/api/v1/auth/config")
    assert cfg_resp.status_code == 200
    cfg_data = cfg_resp.json()
    assert "googleClientId" in cfg_data
    assert isinstance(cfg_data["googleClientId"], str)
    assert "YOUR_CLIENT_ID" not in cfg_data["googleClientId"]

    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json().get("status") == "online"

    hosted_origin = "https://landos-preview.vercel.app"
    preflight_resp = client.options(
        "/api/v1/auth/google",
        headers={
            "Origin": hosted_origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert preflight_resp.status_code == 200
    assert preflight_resp.headers.get("access-control-allow-origin") == hosted_origin

    root_json_resp = client.get("/", headers={"Accept": "application/json"})
    assert root_json_resp.status_code == 200
    assert root_json_resp.json().get("status") == "online"

    missing_api_resp = client.get("/api/v1/does-not-exist", headers={"Accept": "text/html"})
    assert missing_api_resp.status_code == 404


def test_crm_persistence_endpoints_for_cross_device_sync():
    """Verify customers, brokers, and payments persist in DB and filter cleanly by project."""
    import uuid

    proj_id = f"proj_crm_{uuid.uuid4().hex[:6]}"
    cust_id = f"cust_crm_{uuid.uuid4().hex[:6]}"
    pay_id = f"pay_crm_{uuid.uuid4().hex[:6]}"
    brok_id = f"brok_crm_{uuid.uuid4().hex[:6]}"

    brok_resp = client.post(
        "/api/v1/crm/brokers",
        json={"id": brok_id, "name": "Mobile Sync Realty", "phone": "+91 98111 00001", "commission": 2.5},
    )
    assert brok_resp.status_code == 200
    assert brok_resp.json()["id"] == brok_id

    cust_resp = client.post(
        "/api/v1/crm/customers",
        json={
            "id": cust_id,
            "name": "Ananya Joshi",
            "phone": "+91 98111 22222",
            "projectId": proj_id,
            "assignedPlots": ["P-31"],
            "plotProjects": {"P-31": proj_id},
            "brokerId": brok_id,
            "brokerName": "Mobile Sync Realty",
            "totalInvested": 1800000,
        },
    )
    assert cust_resp.status_code == 200
    assert cust_resp.json()["assignedPlots"] == ["P-31"]

    pay_resp = client.post(
        "/api/v1/crm/payments",
        json={
            "id": pay_id,
            "customerId": cust_id,
            "customerName": "Ananya Joshi",
            "projectId": proj_id,
            "plotId": "P-31",
            "plotNo": "P-31",
            "amount": 1800000,
            "status": "Completed",
            "brokerId": brok_id,
            "brokerName": "Mobile Sync Realty",
            "autoFromPlotSale": True,
        },
    )
    assert pay_resp.status_code == 200

    state_resp = client.get(f"/api/v1/crm/state?projectId={proj_id}")
    assert state_resp.status_code == 200
    state = state_resp.json()
    assert any(c["id"] == cust_id for c in state["customers"])
    assert any(p["id"] == pay_id and p["amount"] == 1800000 for p in state["payments"])
    assert any(b["id"] == brok_id for b in state["brokers"])

    del_resp = client.delete(f"/api/v1/crm/payments/by-plot/{proj_id}/P-31")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] == 1

    state_after = client.get(f"/api/v1/crm/state?projectId={proj_id}").json()
    assert not any(p["id"] == pay_id for p in state_after["payments"])


def test_postgres_scheme_normalization_for_cloud_hosts(monkeypatch):
    """Ensure postgres:// URLs and Render external URLs normalize cleanly."""
    from app.core.config import Settings

    s = Settings(DATABASE_URL="postgres://user:pass@host:5432/dbname")
    assert s.get_database_url() == "postgresql://user:pass@host:5432/dbname"

    s_ext = Settings(DATABASE_URL="postgres://user:pass@dpg-abc.oregon-postgres.render.com/dbname")
    assert s_ext.get_database_url() == "postgresql://user:pass@dpg-abc.oregon-postgres.render.com/dbname?sslmode=require"

    monkeypatch.setenv("RENDER", "true")
    s_render_no_db = Settings(DATABASE_URL="")
    assert s_render_no_db.get_database_url() == "sqlite:///./landos.db"


def test_single_link_spa_and_api_coexistence():
    """Verify FastAPI serves built React SPA routes alongside API/health endpoints on one link."""
    from app.main import FRONTEND_INDEX_FILE

    if FRONTEND_INDEX_FILE.exists():
        root_html = client.get("/", headers={"Accept": "text/html"})
        assert root_html.status_code == 200
        assert "Kshetra" in root_html.text

        deep_link = client.get("/projects/proj_001/layout", headers={"Accept": "text/html"})
        assert deep_link.status_code == 200
        assert "Kshetra" in deep_link.text

        favicon_resp = client.get("/favicon.svg")
        assert favicon_resp.status_code == 200

        traversal_resp = client.get("/../../backend/app/core/config.py")
        assert traversal_resp.status_code in (200, 404)
        if traversal_resp.status_code == 200:
            assert "POSTGRES_PASSWORD" not in traversal_resp.text


def test_json_store_creates_new_json_files_in_db_folder(tmp_path, monkeypatch):
    """Verify projects, customers, brokers, and payments always create new JSON files in db/json_store."""
    import json

    monkeypatch.setenv("KSHETRA_JSON_DB_DIR", str(tmp_path))

    proj_resp = client.post(
        "/api/v1/projects",
        json={
            "name": "JSON Persistence Project",
            "developer": "Kshetra Infra",
            "type": "Residential",
            "landClassification": "N.A. Residential",
            "state": "Maharashtra",
            "district": "Pune",
            "taluka": "Haveli",
            "cityVillage": "Pune",
            "pincode": "411001",
            "surveyNumbers": ["12/A"],
            "grossArea": 1.5,
            "areaUnit": "Acres",
        },
    )
    assert proj_resp.status_code == 201
    proj_id = proj_resp.json()["id"]

    brok_resp = client.post("/api/v1/crm/brokers", json={"name": "Kshetra Realty", "phone": "+91 98000 11111"})
    assert brok_resp.status_code == 200

    cust_resp = client.post(
        "/api/v1/crm/customers",
        json={"name": "Meera Patil", "phone": "+91 98000 22222", "projectId": proj_id, "assignedPlots": ["P-05"]},
    )
    assert cust_resp.status_code == 200
    cust_id = cust_resp.json()["id"]

    pay_resp1 = client.post(
        "/api/v1/crm/payments",
        json={"customerId": cust_id, "customerName": "Meera Patil", "projectId": proj_id, "plotNo": "P-05", "amount": 500000},
    )
    assert pay_resp1.status_code == 200

    pay_resp2 = client.post(
        "/api/v1/crm/payments",
        json={"customerId": cust_id, "customerName": "Meera Patil", "projectId": proj_id, "plotNo": "P-05", "amount": 750000},
    )
    assert pay_resp2.status_code == 200

    project_files = list((tmp_path / "projects").glob("*.json"))
    customer_files = list((tmp_path / "customers").glob("*.json"))
    payment_files = list((tmp_path / "payments").glob("*.json"))
    broker_files = list((tmp_path / "brokers").glob("*.json"))

    assert len(project_files) >= 4
    assert len(customer_files) == 1
    assert len(payment_files) == 2
    assert len(broker_files) == 1

    latest_list = client.get("/api/v1/crm/json-files?category=payments").json()
    assert latest_list["count"] == 2
    first_file = latest_list["files"][0]
    fetched = client.get(f"/api/v1/crm/json-files/{first_file['relativePath']}").json()
    assert fetched["category"] == "payments"
    assert fetched["data"]["customerName"] == "Meera Patil"

    parsed = json.loads(customer_files[0].read_text(encoding="utf-8"))
    assert parsed["data"]["name"] == "Meera Patil"








