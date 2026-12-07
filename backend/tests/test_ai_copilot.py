"""
Tests for Kshetra AI Copilot:
- Natural-language project, land measurement, and geographical parsing
- End-to-end AI project creation -> boundary lock -> UDCPR layout & plot generation
- Multi-turn draft refinement & confirmation
- Smart ERP query detection (plot sold/available, customer details, payments, brokers, projects)
"""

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
    assert data["activeProvider"] in {"builtin", "gemini", "openai"}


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
    assert draft["roadWidthFt"] > 38.0  # 12m ~ 39.4ft
    assert draft["baseRatePerSqFt"] == 3200.0
    assert len(draft["polygonVertices"]) >= 4
    assert len(draft["satelliteCoords"]) >= 4
    assert "Gut No. 142/1" in draft["surveyNumbers"]


def test_ai_copilot_parse_gunta_and_dimensions():
    # 40 Gunta = 1 Acre = 43,560 sqft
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

    # Explicit dimensions 400 x 300 ft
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


def test_ai_copilot_multiturn_create_and_plot_customer_queries():
    # 1. Draft preview
    chat1 = client.post(
        "/api/v1/ai-copilot/chat",
        json={
            "message": "Create a 2.5 acre residential project called Emerald Meadows in Kharadi, Pune by Lotus Builders, gut 88/2, 1200 sqft plots"
        },
    )
    assert chat1.status_code == 200
    d1 = chat1.json()
    assert d1["intent"] == "PROJECT_DRAFT"
    assert d1["action"] == "PREVIEW_DRAFT"
    draft = d1["draft"]
    assert draft["name"] == "Emerald Meadows"

    # 2. Refine draft
    chat2 = client.post(
        "/api/v1/ai-copilot/chat",
        json={"message": "update rate 4100/sqft", "pendingDraft": draft},
    )
    assert chat2.status_code == 200
    d2 = chat2.json()
    assert d2["draft"]["baseRatePerSqFt"] == 4100.0

    # 3. Confirm creation -> executes DB create + boundary lock + UDCPR layout & plot generation
    chat3 = client.post(
        "/api/v1/ai-copilot/chat",
        json={"message": "yes create it", "pendingDraft": d2["draft"]},
    )
    assert chat3.status_code == 200
    d3 = chat3.json()
    assert d3["intent"] == "PROJECT_CREATED"
    created = d3["createdResult"]
    proj = created["project"]
    assert proj["name"] == "Emerald Meadows"
    assert created["validOptionsCount"] >= 1
    assert len(created["plots"]) > 0
    assert "<svg" in created["activeSvgContent"]
    assert created["deepLink"] == f"/projects/{proj['id']}/layout"

    # Verify the project plots exist in normal project API too
    plots_resp = client.get(f"/api/v1/projects/{proj['id']}/plots")
    assert plots_resp.status_code == 200
    db_plots = plots_resp.json()
    assert len(db_plots) == len(created["plots"])

    # 4. Book first plot so we can verify AI detects SOLD status and buyer details
    first_plot = db_plots[0]
    plot_no = first_plot["plotNumber"]
    book_resp = client.post(
        f"/api/v1/projects/{proj['id']}/plots/{first_plot['id']}/book",
        json={
            "customerName": "Ananya Kulkarni",
            "customerPhone": "+91 98111 22334",
            "customerEmail": "ananya.k@example.com",
            "bookingAmount": 500000,
            "paymentMethod": "RTGS",
        },
    )
    assert book_resp.status_code == 201

    # 5. Ask AI if that plot is sold or not
    q_sold = client.post(
        "/api/v1/ai-copilot/chat",
        json={"message": f"Is plot {plot_no} sold in Emerald Meadows?"},
    )
    assert q_sold.status_code == 200
    qs_data = q_sold.json()
    assert qs_data["intent"] == "QUERY_PLOT"
    assert "SOLD" in qs_data["reply"].upper()
    assert "Ananya Kulkarni" in qs_data["reply"]
    assert qs_data["data"]["plots"][0]["isSold"] is True

    # 6. Ask AI about an available plot (second plot)
    second_plot_no = db_plots[1]["plotNumber"]
    q_avail = client.post(
        "/api/v1/ai-copilot/chat",
        json={"message": f"Check status of plot {second_plot_no} in Emerald Meadows"},
    )
    assert q_avail.status_code == 200
    qa_data = q_avail.json()
    assert qa_data["intent"] == "QUERY_PLOT"
    assert "AVAILABLE" in qa_data["reply"].upper()
    assert qa_data["data"]["plots"][0]["isSold"] is False

    # 7. Ask AI about customer details (using clientContext CRM customer + payments)
    q_cust = client.post(
        "/api/v1/ai-copilot/chat",
        json={
            "message": "Show customer details for Rajesh Sharma",
            "clientContext": {
                "customers": [
                    {
                        "id": "cust_test_01",
                        "name": "Rajesh Sharma",
                        "phone": "+91 98765 43210",
                        "city": "Pune",
                        "assignedPlots": ["P-01"],
                        "totalInvested": 4800000,
                        "agreementStatus": "Registered Sale Deed",
                        "paymentStatus": "100% Completed",
                    }
                ]
            },
        },
    )
    assert q_cust.status_code == 200
    qc_data = q_cust.json()
    assert qc_data["intent"] == "QUERY_CUSTOMER"
    assert "Rajesh Sharma" in qc_data["reply"]
    assert "+91 98765 43210" in qc_data["reply"]
    assert "Registered Sale Deed" in qc_data["reply"]


def test_ai_copilot_instant_auto_execute_and_full_erp_queries():
    # 1. Instant project creation via prompt
    create_resp = client.post(
        "/api/v1/ai-copilot/create-project",
        json={
            "prompt": "Create a 3 acre residential layout called Sahyadri Heights in Baner, Pune by Skyline Estates, gut 210/1, 1200 sqft plots"
        },
    )
    assert create_resp.status_code == 201
    c_data = create_resp.json()
    assert c_data["project"]["name"] == "Sahyadri Heights"
    assert c_data["validOptionsCount"] >= 1
    assert len(c_data["plots"]) > 0
    assert c_data["project"]["landPolygonJson"] is not None
    assert c_data["project"]["satelliteCoordsJson"] is not None

    # 2. Portfolio summary query
    port_resp = client.post(
        "/api/v1/ai-copilot/chat",
        json={"message": "Show all my projects and portfolio summary"},
    )
    assert port_resp.status_code == 200
    assert "Sahyadri Heights" in port_resp.json()["reply"]

    # 3. Payments, Brokers, Documents & UDCPR queries
    pay_resp = client.post("/api/v1/ai-copilot/chat", json={"message": "Show all pending payments"})
    assert pay_resp.status_code == 200
    assert pay_resp.json()["intent"] == "QUERY_PAYMENT"

    brok_resp = client.post("/api/v1/ai-copilot/chat", json={"message": "List all brokers and commissions"})
    assert brok_resp.status_code == 200
    assert brok_resp.json()["intent"] == "QUERY_BROKER"

    doc_resp = client.post("/api/v1/ai-copilot/chat", json={"message": "Show RERA and 7/12 documents"})
    assert doc_resp.status_code == 200
    assert doc_resp.json()["intent"] == "QUERY_DOCUMENT"

    udcpr_resp = client.post("/api/v1/ai-copilot/chat", json={"message": "What are UDCPR setback and open space rules for 5 acres in Pune PMC?"})
    assert udcpr_resp.status_code == 200
    assert udcpr_resp.json()["intent"] == "PLANNING_NORMS_QUERY"
    assert "UDCPR" in udcpr_resp.json()["reply"]

