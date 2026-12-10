"""
Phase 1 Automated Test Suite for Kshetra Intelligence Agent.

Separates:
1. Real-schema Fail-Closed Security Tests (no monkeypatch):
   - Verifies signed Bearer authentication fails closed (401 on missing, tampered, expired tokens).
   - Verifies dev signing fallback is strictly disabled when APP_ENV=production.
   - Verifies all 6 tools and `/chat` deny access (`UNAUTHORIZED`) even for `role='admin'`
     when the database schema lacks verified workspace membership, never exposing seeded
     or NULL-workspace projects.
2. Independent Phase 1 Tool & LangGraph Unit Tests (monkeypatching `get_authorized_project_ids`
   in test scope only to simulate an authorized workspace subset, plus cross-workspace denial):
   - Covers all 18 required cases in isolated SQLite test databases.
"""

import json
import uuid
from typing import Any, List, Optional
import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.graph import run_kshetra_agent
from app.agent.memory import InMemoryConversationStore
from app.agent.state import TrustedAuthContext
from app.agent.tools.project_plot_tools import build_project_plot_tools
from app.core.auth import (
    AuthorizationError,
    WORKSPACE_SCHEMA_GAP_MESSAGE,
    create_access_token,
    verify_access_token,
)
from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.project import (
    PlotBooking,
    Project,
    ProjectCommercial,
    ProjectLocation,
    ProjectPlot,
    ProjectSurvey,
)
from app.models.user import User


class ScriptedToolCallingLLM(BaseChatModel):
    """Deterministic BaseChatModel supporting `.bind_tools(...)` for LangGraph tests."""

    scripted_responses: List[AIMessage]
    call_history: List[List[BaseMessage]] = []

    @property
    def _llm_type(self) -> str:
        return "scripted-tool-calling-mock"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedToolCallingLLM":
        return self

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.call_history.append(list(messages))
        msg = self.scripted_responses.pop(0) if self.scripted_responses else AIMessage(content="Completed.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture()
def isolated_db(tmp_path):
    db_file = tmp_path / "test_phase1.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSession()
    try:
        yield db, TestingSession
    finally:
        db.close()
        engine.dispose()


def _seed_sample_workspace(db):
    admin = User(
        id="user-admin-1",
        email="builder@kshetra.app",
        name="Builder Admin",
        role="admin",
        auth_provider="email",
        email_verified=True,
    )
    other_user = User(
        id="user-other-1",
        email="other@kshetra.app",
        name="Other Workspace User",
        role="admin",
        auth_provider="email",
        email_verified=True,
    )
    db.add_all([admin, other_user])

    p1 = Project(
        id="proj-green-valley",
        name="Green Valley",
        developer_name="Sahyadri Infra",
        project_type="Residential",
        land_classification="N.A. Residential",
        status="ACTIVE",
        description="Plotted township in Wagholi",
        land_length_ft=400.0,
        land_breadth_ft=300.0,
    )
    p2 = Project(
        id="proj-sunrise-heights",
        name="Sunrise Heights",
        developer_name="Lotus Estates",
        project_type="Commercial",
        land_classification="N.A. Commercial",
        status="DRAFT",
        description="Commercial plots in Baner",
    )
    p3_other_ws = Project(
        id="proj-other-workspace",
        name="Secret Other Estate",
        developer_name="Other Corp",
        project_type="Residential",
        land_classification="N.A. Residential",
        status="ACTIVE",
    )
    db.add_all([p1, p2, p3_other_ws])
    db.flush()

    db.add_all([
        ProjectLocation(
            id=str(uuid.uuid4()),
            project_id=p1.id,
            state="Maharashtra",
            district="Pune",
            taluka="Haveli",
            city_village="Wagholi",
            pincode="412207",
        ),
        ProjectLocation(
            id=str(uuid.uuid4()),
            project_id=p2.id,
            state="Maharashtra",
            district="Pune",
            taluka="Haveli",
            city_village="Baner",
            pincode="411045",
        ),
        ProjectLocation(
            id=str(uuid.uuid4()),
            project_id=p3_other_ws.id,
            state="Maharashtra",
            district="Nagpur",
            taluka="Nagpur",
            city_village="Nagpur",
            pincode="440001",
        ),
        ProjectSurvey(id=str(uuid.uuid4()), project_id=p1.id, survey_number="Gut 142/1"),
        ProjectSurvey(id=str(uuid.uuid4()), project_id=p2.id, survey_number="Survey 88/2"),
        ProjectSurvey(id=str(uuid.uuid4()), project_id=p3_other_ws.id, survey_number="Gut 999"),
        ProjectCommercial(
            id=str(uuid.uuid4()),
            project_id=p1.id,
            gross_land_area=4.0,
            area_unit="Acres",
            base_rate_per_sqft=3000.0,
        ),
        ProjectCommercial(
            id=str(uuid.uuid4()),
            project_id=p2.id,
            gross_land_area=2.0,
            area_unit="Acres",
        ),
        ProjectCommercial(
            id=str(uuid.uuid4()),
            project_id=p3_other_ws.id,
            gross_land_area=5.0,
            area_unit="Acres",
        ),
    ])

    plot1 = ProjectPlot(
        id="plot-gv-01",
        project_id=p1.id,
        plot_number="P-01",
        polygon_geojson=json.dumps({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": []}, "properties": {"dimensions": "30x40 FT"}}),
        calculated_area_sqft=1200.0,
        facing_direction="EAST",
        status="AVAILABLE",
        base_price=3600000.0,
    )
    plot2 = ProjectPlot(
        id="plot-gv-02",
        project_id=p1.id,
        plot_number="P-02",
        polygon_geojson=json.dumps({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": []}, "properties": {"dimensions": "30x50 FT"}}),
        calculated_area_sqft=1500.0,
        facing_direction="NORTH",
        status="BOOKED",
        base_price=4500000.0,
    )
    plot3 = ProjectPlot(
        id="plot-gv-03",
        project_id=p1.id,
        plot_number="P-03",
        polygon_geojson=json.dumps({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": []}, "properties": {"dimensions": "40x50 FT"}}),
        calculated_area_sqft=2000.0,
        facing_direction="EAST",
        status="SOLD",
        base_price=6000000.0,
    )
    plot4 = ProjectPlot(
        id="plot-gv-04",
        project_id=p1.id,
        plot_number="P-04",
        polygon_geojson=json.dumps({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": []}, "properties": {"dimensions": "30x40 FT"}}),
        calculated_area_sqft=1200.0,
        facing_direction="WEST",
        status="AVAILABLE",
        base_price=None,
    )
    plot_sh_1 = ProjectPlot(
        id="plot-sh-01",
        project_id=p2.id,
        plot_number="C-01",
        polygon_geojson=json.dumps({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": []}, "properties": {"dimensions": "40x60 FT"}}),
        calculated_area_sqft=2400.0,
        facing_direction="NORTH",
        status="AVAILABLE",
        base_price=9600000.0,
    )
    db.add_all([plot1, plot2, plot3, plot4, plot_sh_1])
    db.flush()

    db.add(
        PlotBooking(
            id="booking-gv-02",
            project_id=p1.id,
            plot_id=plot2.id,
            customer_name="Ananya Kulkarni",
            customer_phone="+91 98111 22334",
            total_amount=4500000.0,
            booking_amount=500000.0,
            paid_amount=500000.0,
            remaining_amount=4000000.0,
            payment_status="PARTIAL",
            payment_method="RTGS",
            booking_status="BOOKED",
        )
    )
    db.commit()
    return admin, other_user, p1, p2, p3_other_ws


def _admin_ctx() -> TrustedAuthContext:
    return TrustedAuthContext(user_id="user-admin-1", email="builder@kshetra.app", role="admin", permissions=[])


def _allow_workspace_projects(monkeypatch, allowed_ids):
    """Test helper simulating verified workspace membership strictly for unit testing tool query logic."""
    def _mock_auth(db, auth_context, project_id=None):
        if auth_context.user_id != "user-admin-1":
            raise AuthorizationError("Access denied: user has no verified workspace membership.")
        return list(allowed_ids)

    monkeypatch.setattr("app.agent.tools.project_plot_tools.get_authorized_project_ids", _mock_auth)


def _tool_map(db, auth_ctx: TrustedAuthContext):
    artifacts = {"projects": [], "plots": []}
    tools = build_project_plot_tools(db, auth_ctx, collected_artifacts=artifacts)
    return {t.name: t for t in tools}, artifacts


# ─────────────────── Real-Schema Fail-Closed Security Tests ───────────────────

def test_auth_token_signing_expiration_and_production_secret_guard(isolated_db, monkeypatch):
    db, _ = isolated_db
    admin, _, _, _, _ = _seed_sample_workspace(db)

    tok = create_access_token(admin, ttl_seconds=60)
    claims = verify_access_token(tok)
    assert claims["sub"] == admin.id

    # Tampered signature fails closed
    tampered = tok[:-2] + ("AA" if tok[-2:] != "AA" else "BB")
    with pytest.raises(ValueError):
        verify_access_token(tampered)

    # Expired token fails closed
    expired = create_access_token(admin, ttl_seconds=-10)
    with pytest.raises(ValueError):
        verify_access_token(expired)

    # Production environment rejects missing AUTH_SECRET_KEY (no dev fallback in prod)
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "AUTH_SECRET_KEY", None)
    with pytest.raises(RuntimeError, match="AUTH_SECRET_KEY"):
        create_access_token(admin)


def test_real_schema_fail_closed_denies_all_projects_even_for_admin(isolated_db, monkeypatch):
    """
    Without workspace membership schema in DB, even an authenticated `role='admin'`
    cannot read seeded or NULL-workspace projects through any of the 6 tools or `/chat`.
    """
    db, TestingSession = isolated_db
    admin, _, _, _, _ = _seed_sample_workspace(db)
    tools, artifacts = _tool_map(db, _admin_ctx())

    calls = [
        ("list_projects", {}),
        ("get_project_details", {"project_identifier": "Green Valley"}),
        ("get_project_metrics", {"project_identifier": "Green Valley"}),
        ("list_project_plots", {"project_identifier": "Green Valley"}),
        ("get_plot_details", {"project_identifier": "Green Valley", "plot_identifier": "P-01"}),
        ("search_available_plots", {}),
    ]
    for name, args in calls:
        out = json.loads(tools[name].invoke(args))
        assert out["error"] == "UNAUTHORIZED"
        assert "workspaces" in out["message"].lower()

    assert artifacts["projects"] == []
    assert artifacts["plots"] == []

    # Verify HTTP endpoint enforces 401 without token & 401 on invalid token & fail-closed tool denial with valid token
    def override_get_db():
        s = TestingSession()
        try:
            yield s
        finally:
            s.close()

    mock_llm = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(content="", tool_calls=[{"id": "c1", "name": "list_projects", "args": {}}]),
            AIMessage(content=WORKSPACE_SCHEMA_GAP_MESSAGE),
        ]
    )
    monkeypatch.setattr("app.agent.graph.create_chat_model", lambda **kwargs: mock_llm)

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        assert client.post("/api/v1/ai-copilot/chat", json={"message": "Show projects"}).status_code == 401
        assert client.post(
            "/api/v1/ai-copilot/chat",
            headers={"Authorization": "Bearer invalid.token.sig"},
            json={"message": "Show projects"},
        ).status_code == 401

        token = create_access_token(admin)
        resp = client.post(
            "/api/v1/ai-copilot/chat",
            headers={"Authorization": f"Bearer {token}"},
            json={"message": "Show my projects"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["projects"] == []
        assert body["data"]["plots"] == []
        assert body["data"]["toolCalls"] == [{"tool": "list_projects", "status": "UNAUTHORIZED"}]
    finally:
        app.dependency_overrides.clear()


# ─────────────────── Independent Tool & LangGraph Unit Tests ───────────────────

def test_01_list_projects_scoped_to_authorized_workspace(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley", "proj-sunrise-heights"])
    tools, artifacts = _tool_map(db, _admin_ctx())
    res = json.loads(tools["list_projects"].invoke({}))
    assert res["count"] == 2
    names = {p["name"] for p in res["projects"]}
    assert names == {"Green Valley", "Sunrise Heights"}
    assert "Secret Other Estate" not in names
    assert len(artifacts["projects"]) == 2


def test_02_get_project_details(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley", "proj-sunrise-heights"])
    tools, _ = _tool_map(db, _admin_ctx())
    res = json.loads(tools["get_project_details"].invoke({"project_identifier": "Green Valley"}))
    assert res["project"]["id"] == "proj-green-valley"
    assert res["project"]["locationDetails"]["pincode"] == "412207"
    assert res["project"]["landLengthFt"] == 400.0


def test_03_get_project_metrics_booked_vs_sold_and_missing_price(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    tools, _ = _tool_map(db, _admin_ctx())
    res = json.loads(tools["get_project_metrics"].invoke({"project_identifier": "Green Valley"}))
    assert res["totalPlots"] == 4
    sb = res["statusBreakdown"]
    assert sb["AVAILABLE"] == 2
    assert sb["BOOKED"] == 1
    assert sb["SOLD"] == 1
    assert sb["COMMITTED_BOOKED_PLUS_SOLD"] == 2
    assert res["pricingMetrics"]["pricedPlotsCount"] == 3
    assert res["pricingMetrics"]["unpricedPlotsCount"] == 1
    assert res["pricingMetrics"]["committedPlotValueInr"] == 10500000.0


def test_04_list_project_plots_pagination_and_filter(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    tools, _ = _tool_map(db, _admin_ctx())
    res = json.loads(
        tools["list_project_plots"].invoke(
            {"project_identifier": "Green Valley", "status_filter": "AVAILABLE", "limit": 1, "offset": 0}
        )
    )
    assert res["totalMatching"] == 2
    assert len(res["plots"]) == 1
    assert res["hasMore"] is True


def test_05_get_plot_details_with_active_booking(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    tools, artifacts = _tool_map(db, _admin_ctx())
    res = json.loads(
        tools["get_plot_details"].invoke({"project_identifier": "Green Valley", "plot_identifier": "P-02"})
    )
    plot = res["plot"]
    assert plot["status"] == "BOOKED"
    assert plot["activeBooking"]["customerName"] == "Ananya Kulkarni"
    assert plot["calculatedAreaSqFt"] == 1500.0
    assert artifacts["plots"][0]["plotNo"] == "P-02"


def test_06_search_available_plots_strict_filtering(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley", "proj-sunrise-heights"])
    tools, _ = _tool_map(db, _admin_ctx())
    res = json.loads(
        tools["search_available_plots"].invoke({"min_price": 3000000, "max_price": 5000000})
    )
    assert res["count"] == 1
    assert res["plots"][0]["plotNumber"] == "P-01"
    assert res["excludedMissingPriceCount"] == 1


def test_07_empty_project_list(isolated_db, monkeypatch):
    db, _ = isolated_db
    _allow_workspace_projects(monkeypatch, [])
    tools, _ = _tool_map(db, _admin_ctx())
    res = json.loads(tools["list_projects"].invoke({}))
    assert res["count"] == 0
    assert res["projects"] == []


def test_08_project_not_found(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    tools, _ = _tool_map(db, _admin_ctx())
    res = json.loads(tools["get_project_details"].invoke({"project_identifier": "Nonexistent Oasis"}))
    assert res["error"] == "PROJECT_NOT_FOUND"


def test_09_plot_not_found(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    tools, _ = _tool_map(db, _admin_ctx())
    res = json.loads(
        tools["get_plot_details"].invoke({"project_identifier": "Green Valley", "plot_identifier": "Z-99"})
    )
    assert res["error"] == "PLOT_NOT_FOUND"


def test_10_invalid_tool_input(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    tools, _ = _tool_map(db, _admin_ctx())
    with pytest.raises(ValidationError):
        tools["search_available_plots"].invoke({"min_price": 5000000, "max_price": 1000000})
    with pytest.raises(ValidationError):
        tools["list_project_plots"].invoke({"project_identifier": "Green Valley", "limit": 500})


def test_11_cross_workspace_project_id_manipulation_denied(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    tools, _ = _tool_map(db, _admin_ctx())

    # Attempting to access another workspace's project by direct ID fails closed
    res = json.loads(tools["get_project_details"].invoke({"project_identifier": "proj-other-workspace"}))
    assert res["error"] == "UNAUTHORIZED"

    # Attempting as a different user without workspace membership fails closed
    other_ctx = TrustedAuthContext(user_id="user-other-1", email="other@kshetra.app", role="admin", permissions=[])
    other_tools, _ = _tool_map(db, other_ctx)
    res2 = json.loads(other_tools["list_projects"].invoke({}))
    assert res2["error"] == "UNAUTHORIZED"


def test_12_tool_execution_error_handled_safely(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    tools, _ = _tool_map(db, _admin_ctx())

    def broken_get_projects(_db):
        raise RuntimeError("Simulated DB connection drop")

    monkeypatch.setattr("app.agent.tools.project_plot_tools.project_crud_service_instance.get_projects", broken_get_projects)
    res = json.loads(tools["list_projects"].invoke({}))
    assert res["error"] == "TOOL_EXECUTION_ERROR"
    assert "Simulated DB connection drop" in res["message"]


def test_13_llm_response_without_tool_calling(isolated_db):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    mock_llm = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(content="Hello! Ask me about your Kshetra projects or plot inventory.")
        ]
    )
    store = InMemoryConversationStore()
    res = run_kshetra_agent(
        db=db,
        auth_context=_admin_ctx(),
        user_message="Hi, what can you help me with?",
        llm=mock_llm,
        conversation_store=store,
    )
    assert "Kshetra projects" in res.reply
    assert res.tool_calls == []
    assert res.intent == "AGENT_CONVERSATION"


def test_14_llm_tool_calling_loop(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    mock_llm = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(
                content="",
                tool_calls=[{"id": "call_1", "name": "get_plot_details", "args": {"project_identifier": "Green Valley", "plot_identifier": "P-02"}}],
            ),
            AIMessage(content="Plot P-02 in Green Valley is currently BOOKED by Ananya Kulkarni (1500 sq.ft)."),
        ]
    )
    store = InMemoryConversationStore()
    res = run_kshetra_agent(
        db=db,
        auth_context=_admin_ctx(),
        user_message="Is plot P-02 booked in Green Valley?",
        llm=mock_llm,
        conversation_store=store,
    )
    assert res.intent == "QUERY_PLOT"
    assert res.tool_calls == [{"tool": "get_plot_details", "status": "ok"}]
    assert len(res.plots) == 1
    assert res.plots[0]["plotNo"] == "P-02"
    assert any(isinstance(m, ToolMessage) for m in mock_llm.call_history[-1])


def test_15_multi_tool_execution(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    mock_llm = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "call_a", "name": "get_project_details", "args": {"project_identifier": "Green Valley"}},
                    {"id": "call_b", "name": "get_project_metrics", "args": {"project_identifier": "Green Valley"}},
                ],
            ),
            AIMessage(content="Green Valley (Wagholi, Pune) has 4 plots total: 2 AVAILABLE, 1 BOOKED, 1 SOLD."),
        ]
    )
    store = InMemoryConversationStore()
    res = run_kshetra_agent(
        db=db,
        auth_context=_admin_ctx(),
        user_message="Give me full details and plot breakdown for Green Valley",
        llm=mock_llm,
        conversation_store=store,
    )
    assert [t["tool"] for t in res.tool_calls] == ["get_project_details", "get_project_metrics"]
    assert len(res.projects) == 1
    assert res.projects[0]["totalPlots"] == 4


def test_16_followup_conversation_context_and_user_isolation(isolated_db, monkeypatch):
    db, _ = isolated_db
    _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley", "proj-sunrise-heights"])
    store = InMemoryConversationStore()
    conv_id = "conv-followup-1"

    llm_turn1 = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(content="", tool_calls=[{"id": "c1", "name": "list_projects", "args": {}}]),
            AIMessage(content="1. Green Valley (proj-green-valley)\n2. Sunrise Heights (proj-sunrise-heights)"),
        ]
    )
    r1 = run_kshetra_agent(
        db=db,
        auth_context=_admin_ctx(),
        user_message="Show me my projects",
        conversation_id=conv_id,
        llm=llm_turn1,
        conversation_store=store,
    )
    assert r1.conversation_id == conv_id

    llm_turn2 = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(
                content="",
                tool_calls=[{"id": "c2", "name": "list_project_plots", "args": {"project_identifier": "Sunrise Heights"}}],
            ),
            AIMessage(content="Sunrise Heights has 1 plot: C-01 (AVAILABLE, 2400 sq.ft)."),
        ]
    )
    r2 = run_kshetra_agent(
        db=db,
        auth_context=_admin_ctx(),
        user_message="Show me the plots in the second one",
        conversation_id=conv_id,
        llm=llm_turn2,
        conversation_store=store,
    )
    turn2_msgs = llm_turn2.call_history[0]
    assert any(isinstance(m, HumanMessage) and "Show me my projects" in str(m.content) for m in turn2_msgs)
    assert any(isinstance(m, AIMessage) and "Sunrise Heights" in str(m.content) for m in turn2_msgs)
    assert r2.plots[0]["plotNo"] == "C-01"
    assert store.get_history("another-user-id", conv_id) == []


def test_17_and_18_copilot_route_cards_and_existing_create_project(isolated_db, monkeypatch):
    db, TestingSession = isolated_db
    admin, _, _, _, _ = _seed_sample_workspace(db)
    _allow_workspace_projects(monkeypatch, ["proj-green-valley"])
    token = create_access_token(admin)

    def override_get_db():
        s = TestingSession()
        try:
            yield s
        finally:
            s.close()

    mock_llm = ScriptedToolCallingLLM(
        scripted_responses=[
            AIMessage(content="", tool_calls=[{"id": "c_search", "name": "search_available_plots", "args": {"project_identifier": "Green Valley"}}]),
            AIMessage(content="Available plots in Green Valley: P-01 (1200 sq.ft, EAST) and P-04 (1200 sq.ft, WEST)."),
        ]
    )
    monkeypatch.setattr("app.agent.graph.create_chat_model", lambda **kwargs: mock_llm)

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)

        chat_resp = client.post(
            "/api/v1/ai-copilot/chat",
            headers={"Authorization": f"Bearer {token}"},
            json={"message": "Show available plots in Green Valley"},
        )
        assert chat_resp.status_code == 200
        body = chat_resp.json()
        assert body["intent"] == "QUERY_PLOT"
        assert body["action"] == "AGENT_RESPONSE"
        assert body["conversationId"].startswith("conv_")
        assert len(body["data"]["plots"]) == 2
        assert body["data"]["plots"][0]["plotNo"] in {"P-01", "P-04"}
        assert "projectId" in body["data"]["plots"][0]

        create_resp = client.post(
            "/api/v1/ai-copilot/create-project",
            json={
                "prompt": "Create a 2 acre residential layout called Test Enclave in Baner, Pune by Skyline Estates, gut 210/1, 1200 sqft plots"
            },
        )
        assert create_resp.status_code == 201
        c_data = create_resp.json()
        assert c_data["project"]["name"] == "Test Enclave"
        assert c_data["validOptionsCount"] >= 1
        assert len(c_data["plots"]) > 0
    finally:
        app.dependency_overrides.clear()
