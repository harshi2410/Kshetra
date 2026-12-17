"""
Tests for Kshetra AI Copilot status, preserved project creation endpoints, and backend auth tokens.
Full Phase 1 LangGraph agent tests live in `backend/tests/test_phase1_agent.py`.
"""

import uuid
from fastapi.testclient import TestClient
from app.main import app
from app.db.base import Base
from app.db.session import engine

Base.metadata.create_all(bind=engine)
client = TestClient(app)


def test_ai_copilot_status():
    resp = client.get("/api/v1/ai-copilot/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["online"] is True
    assert data["agentFramework"] == "langgraph"
    assert data["activeProvider"] in {"gemini", "openai", "builtin"}
    assert "geminiConfigured" in data
    assert data["authRequired"] is True


def test_ai_copilot_parse_measurements_and_geography():
    resp = client.post(
        "/api/v1/ai-copilot/parse-project",
        json={
            "message": (
                "Create a 4 acre residential plotting project called Royal Palms in Wagholi, Pune "
                "by Sahyadri Infra, survey gut 142/1 and 142/2, plot size 30x40 ft, 12m road, rate 3200/sqft"
            )
        },
    )
    assert resp.status_code == 200
    draft = resp.json()["draft"]
    assert draft["name"] == "Royal Palms"
    assert draft["developer"] == "Sahyadri Infra"
    assert draft["cityVillage"] == "Wagholi"
    assert draft["district"] == "Pune"
    assert draft["jurisdictionId"] == "IN_MH_PMRDA"
    assert draft["grossArea"] == 4.0
    assert draft["areaUnit"] == "Acres"
    assert abs(draft["computedAreaSqft"] - (4.0 * 43560.0)) < 50.0
    assert draft["targetPlotSqft"] == 1200.0
    assert draft["roadWidthFt"] > 38.0
    assert draft["baseRatePerSqFt"] == 3200.0
    assert len(draft["polygonVertices"]) >= 4
    assert len(draft["satelliteCoords"]) >= 4
    assert "Gut No. 142/1" in draft["surveyNumbers"]


def test_ai_copilot_parse_gunta_and_dimensions():
    resp = client.post(
        "/api/v1/ai-copilot/parse-project",
        json={"message": "New commercial layout in Hingna, Nagpur measuring 40 guntha, 1500 sqft plots"},
    )
    assert resp.status_code == 200
    draft = resp.json()["draft"]
    assert draft["type"] == "Commercial"
    assert draft["cityVillage"] == "Hingna"
    assert draft["district"] == "Nagpur"
    assert draft["jurisdictionId"] == "IN_MH_NMC"
    assert abs(draft["computedAreaSqft"] - 43560.0) < 50.0

    resp2 = client.post(
        "/api/v1/ai-copilot/parse-project",
        json={"message": "Project called Riverfront Vista at 19.9975, 73.7898 land size 400 x 300 ft"},
    )
    assert resp2.status_code == 200
    draft2 = resp2.json()["draft"]
    assert draft2["name"] == "Riverfront Vista"
    assert draft2["lengthFt"] == 400.0
    assert draft2["breadthFt"] == 300.0
    assert draft2["latitude"] == 19.9975
    assert draft2["longitude"] == 73.7898


def test_auth_register_login_and_me_signed_token():
    email = f"phase1_{uuid.uuid4().hex[:8]}@kshetra.app"
    reg = client.post(
        "/api/v1/auth/register",
        json={"name": "Phase One Builder", "email": email, "password": "strongpassword1"},
    )
    assert reg.status_code == 201
    reg_data = reg.json()
    assert reg_data["token"].count(".") == 2
    assert reg_data["user"]["email"] == email

    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {reg_data['token']}"})
    assert me.status_code == 200
    assert me.json()["user"]["email"] == email

    login = client.post("/api/v1/auth/login", json={"email": email, "password": "strongpassword1"})
    assert login.status_code == 200
    assert login.json()["token"].count(".") == 2

    bad_login = client.post("/api/v1/auth/login", json={"email": email, "password": "wrongpassword"})
    assert bad_login.status_code == 401
