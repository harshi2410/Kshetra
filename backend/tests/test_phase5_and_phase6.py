"""
Comprehensive Phase 5 (Autonomous Layout Generation) & Phase 6 (Production Readiness)
Automated Backend Test Suite.

Runs in completely isolated in-memory / tmp_path SQLite databases — never touches
the development or production database.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, List, Optional

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agent.graph import run_kshetra_agent
from app.agent.memory import InMemoryConversationStore
from app.agent.tools import build_all_erp_tools
from app.core.auth import (
    build_trusted_auth_context,
    create_access_token,
    hash_password,
)
from app.core.observability import redact_sensitive_text, sanitize_public_error
from app.db.base import Base
from app.db.session import get_db
from app.engine.autonomous_layout_pipeline import (
    build_structured_planning_constraints,
    validate_generated_layout_geometry,
)
from app.engine.layout_generator.amenity_placer import AmenityZone
from app.engine.layout_generator.land_parser import Point
from app.engine.layout_generator.plot_subdivider import GeneratedPlot
from app.engine.layout_generator.road_network_generator import RoadNetwork, RoadSegment
from app.main import app
from app.models.autonomous_layout import ApprovalAuditRecord, AutonomousLayoutRun
from app.models.land_plan import LandPlanJob, LandPlanUpload
from app.models.project import (
    Project,
    ProjectCommercial,
    ProjectLegal,
    ProjectLocation,
    ProjectPlot,
    ProjectSurvey,
)
from app.models.user import User, UserCredential
from app.models.workspace import Workspace, WorkspaceMember
from app.schemas.autonomous_layout import LayoutInputIR, LayoutUserRequirements


class ScriptedLayoutLLM(BaseChatModel):
    """Deterministic BaseChatModel for testing LangGraph Phase 5 tool selection & limits."""

    scripted_responses: List[AIMessage]

    @property
    def _llm_type(self) -> str:
        return "scripted-phase5-llm"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedLayoutLLM":
        return self

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        msg = self.scripted_responses.pop(0) if self.scripted_responses else AIMessage(content="Done.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture()
def isolated_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSession()
    try:
        yield db, TestingSession
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)


def _create_user_with_workspace(db, *, email: str, role: str = "admin", ws_role: str = "owner"):
    user = User(
        id=str(uuid.uuid4()),
        email=email,
        name=email.split("@")[0],
        role=role,
        auth_provider="email",
        email_verified=True,
    )
    db.add(user)
    db.flush()
    db.add(UserCredential(user_id=user.id, password_hash=hash_password("secret123")))
    ws = Workspace(id=str(uuid.uuid4()), name=f"{user.name}'s WS", owner_user_id=user.id)
    db.add(ws)
    db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=ws_role))
    db.commit()
    db.refresh(user)
    return user, ws


def _create_project(
    db,
    *,
    workspace_id: str,
    user_id: str,
    name: str = "Sahyadri Heights",
    state: str = "Maharashtra",
    city: str = "Pune",
    approving_authority: Optional[str] = "PMC",
    length_ft: Optional[float] = 360.0,
    breadth_ft: Optional[float] = 240.0,
    polygon_vertices: Optional[List[List[float]]] = None,
) -> Project:
    proj = Project(
        id=str(uuid.uuid4()),
        name=name,
        developer_name="Sahyadri Infra",
        project_type="Residential",
        land_classification="N.A. Residential",
        status="ACTIVE",
        workspace_id=workspace_id,
        created_by=user_id,
        land_length_ft=length_ft,
        land_breadth_ft=breadth_ft,
        land_polygon_json=json.dumps(polygon_vertices) if polygon_vertices is not None else None,
        desired_plot_size_sqft=1200.0,
        road_width_ft=30.0,
        setback_ft=10.0,
        garden_percentage=10.0,
    )
    db.add(proj)
    db.flush()
    db.add(
        ProjectLocation(
            id=str(uuid.uuid4()),
            project_id=proj.id,
            state=state,
            district=city,
            taluka=city,
            city_village=city,
            pincode="411001",
            latitude=18.5204,
            longitude=73.8567,
        )
    )
    db.add(ProjectSurvey(id=str(uuid.uuid4()), project_id=proj.id, survey_number="Gut No. 45/1"))
    db.add(
        ProjectCommercial(
            id=str(uuid.uuid4()),
            project_id=proj.id,
            gross_land_area=2.0,
            area_unit="Acres",
            base_rate_per_sqft=2800.0,
        )
    )
    if approving_authority:
        db.add(
            ProjectLegal(
                id=str(uuid.uuid4()),
                project_id=proj.id,
                approval_authority=approving_authority,
            )
        )
    db.commit()
    db.refresh(proj)
    return proj


def _client_with_db(TestingSession):
    def override_get_db():
        s = TestingSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


# ───────────────────────── PHASE 5 TESTS ─────────────────────────


def test_phase5_generate_multiple_alternatives_metrics_and_validation(isolated_db):
    db, TestingSession = isolated_db
    user, ws = _create_user_with_workspace(db, email="owner5@kshetra.app")
    proj = _create_project(db, workspace_id=ws.id, user_id=user.id, length_ft=380.0, breadth_ft=260.0)
    token = create_access_token(user)

    client = _client_with_db(TestingSession)
    try:
        resp = client.post(
            "/api/v1/ai-copilot/layouts/generate",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "projectId": proj.id,
                "prompt": "Generate a residential layout with internal roads and open space",
            },
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["status"] == "awaiting_approval"
        assert data["revision"] == 1
        assert data["approvedRevision"] is None
        assert len(data["alternatives"]) >= 2

        for alt in data["alternatives"]:
            m = alt["metrics"]
            assert m["totalLandAreaSqft"] > 0
            assert m["usableLandAreaSqft"] > 0
            assert m["roadAreaSqft"] > 0
            assert m["totalPlotAreaSqft"] > 0
            assert m["plotCount"] > 0
            assert 0 < m["landUtilizationPercent"] < 100
            assert alt["validationReport"]["isValidGeometry"] is True
            assert alt["validationReport"]["errorsCount"] == 0
            assert alt["geoJson"]["type"] == "FeatureCollection"
            assert "<svg" in alt["svgContent"]

        # Must NEVER automatically approve or create saleable plots before explicit approval
        assert db.query(ProjectPlot).filter(ProjectPlot.project_id == proj.id).count() == 0
    finally:
        app.dependency_overrides.clear()


def test_phase5_uses_reviewed_phase4_land_plan_boundary(isolated_db):
    db, TestingSession = isolated_db
    user, ws = _create_user_with_workspace(db, email="phase4link@kshetra.app")
    # Project has no manual polygon/dimensions yet — relies on Phase 4 reviewed LandPlanJob
    proj = _create_project(
        db,
        workspace_id=ws.id,
        user_id=user.id,
        length_ft=None,
        breadth_ft=None,
        polygon_vertices=None,
    )
    upload = LandPlanUpload(
        id="plan_test123",
        workspace_id=ws.id,
        uploaded_by=user.id,
        project_id=proj.id,
        original_filename="survey.pdf",
        storage_rel_path="ws/survey.pdf",
        file_extension="pdf",
        mime_type="application/pdf",
        detected_format="PDF",
        file_size_bytes=1200,
        sha256_hash="abc123",
        page_count=1,
    )
    db.add(upload)
    db.flush()
    lp_job = LandPlanJob(
        id="lpjob_test123",
        upload_id=upload.id,
        workspace_id=ws.id,
        created_by=user.id,
        project_id=proj.id,
        status="completed",
        current_stage="completed",
        last_completed_stage="validating_geometry",
        completed_stages_json="[]",
        progress_percentage=100,
        revision=2,
        metadata_json=json.dumps({"totalLandArea": {"value": 2.0, "unit": "Acres"}}),
        geometry_json=json.dumps({
            "boundary": {
                "polygon": [[0, 0], [300, 0], [300, 200], [0, 200], [0, 0]],
                "vertexCount": 4,
                "isClosed": True,
            },
            "scaleInfo": {"detected": True, "scaleText": "1:500", "status": "verified"},
        }),
        validation_json=json.dumps({"isValid": True, "blocksAcceptance": False, "errorsCount": 0}),
    )
    db.add(lp_job)
    db.commit()

    token = create_access_token(user)
    client = _client_with_db(TestingSession)
    try:
        resp = client.post(
            "/api/v1/ai-copilot/layouts/generate",
            headers={"Authorization": f"Bearer {token}"},
            json={"projectId": proj.id},
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["sourceLandPlanJobId"] == "lpjob_test123"
        assert data["sourceBoundaryRevision"] == 2
        assert abs(data["inputIR"]["landAreaSqft"] - (2.0 * 43560.0)) < 50.0
    finally:
        app.dependency_overrides.clear()


def test_phase5_missing_measurements_and_invalid_boundary_fail_honestly(isolated_db):
    db, TestingSession = isolated_db
    user, ws = _create_user_with_workspace(db, email="missing@kshetra.app")
    proj_missing = _create_project(
        db,
        workspace_id=ws.id,
        user_id=user.id,
        name="Empty Parcel",
        length_ft=None,
        breadth_ft=None,
        polygon_vertices=None,
    )
    # Self-intersecting bowtie polygon
    proj_invalid = _create_project(
        db,
        workspace_id=ws.id,
        user_id=user.id,
        name="Bowtie Parcel",
        length_ft=None,
        breadth_ft=None,
        polygon_vertices=[[0, 0], [300, 300], [300, 0], [0, 300], [0, 0]],
    )
    token = create_access_token(user)
    client = _client_with_db(TestingSession)
    try:
        r1 = client.post(
            "/api/v1/ai-copilot/layouts/generate",
            headers={"Authorization": f"Bearer {token}"},
            json={"projectId": proj_missing.id},
        )
        assert r1.status_code == 422
        assert "missingInformation" in r1.json()["detail"]

        r2 = client.post(
            "/api/v1/ai-copilot/layouts/generate",
            headers={"Authorization": f"Bearer {token}"},
            json={"projectId": proj_invalid.id},
        )
        assert r2.status_code == 400
        assert "invalid" in r2.json()["detail"].lower()
    finally:
        app.dependency_overrides.clear()


def test_phase5_unspecified_jurisdiction_and_mandatory_constraint_conflict(isolated_db):
    db, _ = isolated_db
    user, ws = _create_user_with_workspace(db, email="norms@kshetra.app")
    # Out-of-state project without approving authority
    proj_unknown = _create_project(
        db,
        workspace_id=ws.id,
        user_id=user.id,
        state="Goa",
        city="Panaji",
        approving_authority=None,
    )
    from app.services.project_crud_service import project_crud_service_instance

    dto_unknown = project_crud_service_instance.get_project_by_id(db, proj_unknown.id)
    c_unknown, _ = build_structured_planning_constraints(
        land_area_sqm=8000.0,
        project_dict=dto_unknown,
        req=LayoutUserRequirements(),
        scale_verified=True,
    )
    assert c_unknown.jurisdictionKnown is False
    assert c_unknown.regulatoryComplianceClaimable is False
    assert any(item.source.value == "unspecified" for item in c_unknown.constraints)

    # Known PMC project where user asks for illegally narrow 10ft internal road
    proj_pmc = _create_project(db, workspace_id=ws.id, user_id=user.id, approving_authority="PMC")
    dto_pmc = project_crud_service_instance.get_project_by_id(db, proj_pmc.id)
    c_conflict, _ = build_structured_planning_constraints(
        land_area_sqm=8000.0,
        project_dict=dto_pmc,
        req=LayoutUserRequirements(internalRoadWidthFt=10.0),
        scale_verified=True,
    )
    assert c_conflict.jurisdictionKnown is True
    assert len(c_conflict.contradictions) >= 1
    assert c_conflict.regulatoryComplianceClaimable is False


def test_phase5_geometry_validator_catches_overlap_out_of_bounds_and_duplicates():
    ir = LayoutInputIR(
        projectId="p1",
        projectName="ValTest",
        workspaceId="w1",
        boundaryFingerprint="fp1",
        boundaryPolygon=[[0, 0], [200, 0], [200, 200], [0, 200], [0, 0]],
        scaleVerified=True,
        landAreaSqft=40000.0,
        landAreaSqm=3716.12,
        lengthFt=200.0,
        breadthFt=200.0,
    )
    constraints, eff = build_structured_planning_constraints(
        land_area_sqm=3716.12,
        project_dict={"type": "Residential", "locationDetails": {"state": "Maharashtra", "cityVillage": "Pune"}},
        req=LayoutUserRequirements(jurisdictionId="IN_MH_PMC"),
        scale_verified=True,
    )

    p1 = GeneratedPlot("p1", "P-01", [Point(10, 10), Point(60, 10), Point(60, 50), Point(10, 50)], 2000.0, 50, 40)
    # Overlaps p1 AND duplicates plot number P-01!
    p2 = GeneratedPlot("p2", "P-01", [Point(40, 10), Point(90, 10), Point(90, 50), Point(40, 50)], 2000.0, 50, 40)
    # Extends outside [0..200, 0..200] boundary
    p3 = GeneratedPlot("p3", "P-03", [Point(180, 10), Point(230, 10), Point(230, 50), Point(180, 50)], 2000.0, 50, 40)

    road = RoadSegment(
        "r1",
        "Main Road",
        "MAIN",
        30.0,
        Point(10, 65),
        Point(190, 65),
        [Point(10, 50), Point(190, 50), Point(190, 80), Point(10, 80)],
    )
    rep = validate_generated_layout_geometry(
        input_ir=ir,
        constraints=constraints,
        effective_params=eff,
        boundary_pts=[[0, 0], [200, 0], [200, 200], [0, 200], [0, 0]],
        plots=[p1, p2, p3],
        roads=RoadNetwork([road]),
        amenities=[],
    )
    codes = {e["code"] for e in rep["errors"]}
    assert rep["status"] == "invalid"
    assert rep["canApprove"] is False
    assert "DUPLICATE_PLOT_IDENTIFIER" in codes
    assert "PLOT_OVERLAP" in codes
    assert "PLOT_OUTSIDE_BOUNDARY" in codes


def test_phase5_modification_revisions_and_explicit_approval_gates(isolated_db):
    db, TestingSession = isolated_db
    owner, ws = _create_user_with_workspace(db, email="approve_owner@kshetra.app", ws_role="owner")
    planner = User(
        id=str(uuid.uuid4()),
        email="planner@kshetra.app",
        name="Planner",
        role="planner",
        auth_provider="email",
        email_verified=True,
    )
    db.add(planner)
    db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=planner.id, role="planner"))
    db.commit()

    proj = _create_project(db, workspace_id=ws.id, user_id=owner.id, length_ft=380.0, breadth_ft=260.0)
    owner_tok = create_access_token(owner)
    planner_tok = create_access_token(planner)

    client = _client_with_db(TestingSession)
    try:
        gen_r = client.post(
            "/api/v1/ai-copilot/layouts/generate",
            headers={"Authorization": f"Bearer {planner_tok}"},
            json={"projectId": proj.id, "prompt": "Generate residential layout"},
        )
        assert gen_r.status_code == 201
        v1 = gen_r.json()
        layout_id = v1["layoutId"]
        alt_id_v1 = v1["selectedAlternativeId"]

        # Modify via NL -> creates v2 without overwriting v1
        mod_r = client.post(
            f"/api/v1/ai-copilot/layouts/{layout_id}/modify",
            headers={"Authorization": f"Bearer {planner_tok}"},
            json={"prompt": "Increase the road width", "expectedRevision": 1},
        )
        assert mod_r.status_code == 200, mod_r.text
        v2 = mod_r.json()
        assert v2["revision"] == 2
        assert len(v2["revisions"]) == 2
        assert v2["revisions"][0]["status"] == "superseded"

        # Planner CANNOT approve (lacks layouts:approve permission)
        unauth_app = client.post(
            f"/api/v1/ai-copilot/layouts/{layout_id}/approve",
            headers={"Authorization": f"Bearer {planner_tok}"},
            json={"revision": 2, "alternativeId": v2["selectedAlternativeId"], "confirm": True},
        )
        assert unauth_app.status_code == 403

        # Stale revision approval (v1) is rejected
        stale_app = client.post(
            f"/api/v1/ai-copilot/layouts/{layout_id}/approve",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"revision": 1, "alternativeId": alt_id_v1, "confirm": True},
        )
        assert stale_app.status_code == 409

        # Owner approves exact v2 with syncPlotsToInventory=True
        app_r = client.post(
            f"/api/v1/ai-copilot/layouts/{layout_id}/approve",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={
                "revision": 2,
                "alternativeId": v2["selectedAlternativeId"],
                "confirm": True,
                "idempotencyKey": "idem-approve-v2",
                "syncPlotsToInventory": True,
            },
        )
        assert app_r.status_code == 200, app_r.text
        assert app_r.json()["approved"] is True
        assert app_r.json()["materializedPlotsCount"] > 0
        assert db.query(ApprovalAuditRecord).filter(ApprovalAuditRecord.target_id == layout_id).count() == 1

        # Duplicate approval without same idempotency key is blocked
        dup_app = client.post(
            f"/api/v1/ai-copilot/layouts/{layout_id}/approve",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={
                "revision": 2,
                "alternativeId": v2["selectedAlternativeId"],
                "confirm": True,
                "idempotencyKey": "different-key",
            },
        )
        assert dup_app.status_code == 409

        # Modifying AFTER approval creates v3 and leaves v2 approved intact
        mod_v3 = client.post(
            f"/api/v1/ai-copilot/layouts/{layout_id}/modify",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"prompt": "Allocate more space for open areas", "expectedRevision": 2},
        )
        assert mod_v3.status_code == 200
        v3 = mod_v3.json()
        assert v3["revision"] == 3
        assert v3["revisions"][1]["status"] == "approved"
        assert v3["approvedRevision"] == 2
    finally:
        app.dependency_overrides.clear()


def test_phase5_langgraph_agent_and_deterministic_fallback(isolated_db):
    db, _ = isolated_db
    user, ws = _create_user_with_workspace(db, email="agent5@kshetra.app")
    proj = _create_project(
        db,
        workspace_id=ws.id,
        user_id=user.id,
        name="Lotus Enclave",
        length_ft=360.0,
        breadth_ft=240.0,
    )
    auth = build_trusted_auth_context(user)
    store = InMemoryConversationStore()

    # 1. Deterministic mode (no OpenAI key): generate + follow-up modify
    res1 = run_kshetra_agent(
        db=db,
        auth_context=auth,
        user_message="I want to generate a residential layout for Lotus Enclave. Apply planning norms and create plots with internal roads.",
        conversation_id="conv_phase5_det",
        conversation_store=store,
        force_deterministic=True,
    )
    assert res1.intent == "LAYOUT_GENERATED"
    assert res1.generated_layout is not None
    assert res1.generated_layout["projectId"] == proj.id
    assert res1.generated_layout["status"] == "awaiting_approval"

    res2 = run_kshetra_agent(
        db=db,
        auth_context=auth,
        user_message="Increase the road width",
        conversation_id="conv_phase5_det",
        conversation_store=store,
        force_deterministic=True,
    )
    assert res2.intent == "LAYOUT_MODIFIED"
    assert res2.generated_layout["revision"] == 2

    # 2. Scripted Tool-Calling LLM mode
    fake_llm = ScriptedLayoutLLM(
        scripted_responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_1",
                        "name": "generate_project_layout",
                        "args": {"project_identifier": "Lotus Enclave", "requirements_text": "residential plots"},
                    }
                ],
            ),
            AIMessage(content="Generated a candidate layout for Lotus Enclave awaiting your approval."),
        ]
    )
    res_llm = run_kshetra_agent(
        db=db,
        auth_context=auth,
        user_message="Generate a layout for Lotus Enclave",
        conversation_id="conv_phase5_llm",
        llm=fake_llm,
        conversation_store=store,
    )
    assert res_llm.intent == "LAYOUT_GENERATED"
    assert res_llm.generated_layout is not None
    assert res_llm.error is None


# ───────────────────────── PHASE 6 PRODUCTION HARDENING TESTS ─────────────────────────


def test_phase6_cross_workspace_isolation_and_auth_failures(isolated_db):
    db, TestingSession = isolated_db
    owner_a, ws_a = _create_user_with_workspace(db, email="ownerA@kshetra.app")
    owner_b, ws_b = _create_user_with_workspace(db, email="ownerB@kshetra.app")
    proj_a = _create_project(db, workspace_id=ws_a.id, user_id=owner_a.id, name="Alpha Project")

    tok_a = create_access_token(owner_a)
    tok_b = create_access_token(owner_b)
    expired = create_access_token(owner_a, ttl_seconds=-10)

    client = _client_with_db(TestingSession)
    try:
        # Expired / missing tokens fail closed (401)
        assert client.post("/api/v1/ai-copilot/layouts/generate", json={"projectId": proj_a.id}).status_code == 401
        assert (
            client.post(
                "/api/v1/ai-copilot/layouts/generate",
                headers={"Authorization": f"Bearer {expired}"},
                json={"projectId": proj_a.id},
            ).status_code
            == 401
        )

        # Owner A generates layout
        gen_a = client.post(
            "/api/v1/ai-copilot/layouts/generate",
            headers={"Authorization": f"Bearer {tok_a}"},
            json={"projectId": proj_a.id},
        )
        assert gen_a.status_code == 201
        lyt_a = gen_a.json()

        # Owner B cross-workspace access blocked on generate, read, modify, select, approve, reject
        assert (
            client.post(
                "/api/v1/ai-copilot/layouts/generate",
                headers={"Authorization": f"Bearer {tok_b}"},
                json={"projectId": proj_a.id},
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/ai-copilot/layouts/{lyt_a['layoutId']}",
                headers={"Authorization": f"Bearer {tok_b}"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/ai-copilot/layouts/{lyt_a['layoutId']}/modify",
                headers={"Authorization": f"Bearer {tok_b}"},
                json={"prompt": "Increase road width"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/ai-copilot/layouts/{lyt_a['layoutId']}/approve",
                headers={"Authorization": f"Bearer {tok_b}"},
                json={"revision": 1, "alternativeId": lyt_a["selectedAlternativeId"], "confirm": True},
            ).status_code
            == 403
        )
    finally:
        app.dependency_overrides.clear()


def test_phase6_tool_permissions_iteration_limits_and_secret_redaction(isolated_db):
    db, _ = isolated_db
    owner, ws = _create_user_with_workspace(db, email="safe_owner@kshetra.app", ws_role="owner")
    viewer = User(
        id=str(uuid.uuid4()),
        email="viewer@kshetra.app",
        name="Viewer",
        role="viewer",
        auth_provider="email",
        email_verified=True,
    )
    db.add(viewer)
    db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=viewer.id, role="viewer"))
    db.commit()

    proj = _create_project(db, workspace_id=ws.id, user_id=owner.id, name="Safe Project")
    viewer_auth = build_trusted_auth_context(viewer)

    # No approval tool exists in the LLM tool suite
    tools = build_all_erp_tools(db=db, auth_context=viewer_auth)
    tool_names = {t.name for t in tools}
    assert not any("approve" in n for n in tool_names)

    # Viewer cannot execute generate_project_layout
    gen_tool = next(t for t in tools if t.name == "generate_project_layout")
    out = json.loads(gen_tool.invoke({"project_identifier": proj.id}))
    assert out["error"] == "UNAUTHORIZED"

    # Graph iteration limit prevents infinite loops
    loop_llm = ScriptedLayoutLLM(
        scripted_responses=[
            AIMessage(content="", tool_calls=[{"id": "c1", "name": "list_projects", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "c2", "name": "get_project_details", "args": {"project_identifier": proj.id}}]),
            AIMessage(content="", tool_calls=[{"id": "c3", "name": "get_project_metrics", "args": {"project_identifier": proj.id}}]),
        ]
    )
    res_limit = run_kshetra_agent(
        db=db,
        auth_context=build_trusted_auth_context(owner),
        user_message="Check everything repeatedly",
        llm=loop_llm,
        max_iterations=2,
        conversation_store=InMemoryConversationStore(),
    )
    assert res_limit.error == "MAX_ITERATIONS_REACHED"

    # Sensitive data redaction
    raw_secret = "Bearer eyJhbGciOiJIUzI1NiJ9.abc.def sk-1234567890abcdef postgres://admin:pass@db:5432/prod C:\\Users\\secret\\file.env"
    redacted = redact_sensitive_text(raw_secret, max_len=500)
    assert "eyJhbGciOiJIUzI1NiJ9" not in redacted
    assert "sk-1234567890abcdef" not in redacted
    assert "pass@db" not in redacted
    assert "C:\\Users\\secret" not in redacted
    assert "sk-" not in sanitize_public_error(RuntimeError(raw_secret))


class FailingProviderLLM(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "failing-provider"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "FailingProviderLLM":
        return self

    def _generate(self, messages: List[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        raise ConnectionError("Upstream LLM provider 503 unavailable")


class QuotaExceededLLM(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "quota-exceeded-provider"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "QuotaExceededLLM":
        return self

    def _generate(self, messages: List[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        raise RuntimeError("Error code: 429 - You exceeded your current quota, please check your plan and billing details.")


def test_phase6_provider_failure_db_failure_boundary_drift_and_reject(isolated_db, monkeypatch):
    db, TestingSession = isolated_db
    owner, ws = _create_user_with_workspace(db, email="resilience@kshetra.app", ws_role="owner")
    proj = _create_project(db, workspace_id=ws.id, user_id=owner.id, name="Resilience Park", length_ft=360.0, breadth_ft=240.0)
    auth = build_trusted_auth_context(owner)

    # 1. Runtime LLM provider failure on open-ended query returns clean error without traceback
    res_fail = run_kshetra_agent(
        db=db,
        auth_context=auth,
        user_message="Summarize my portfolio",
        llm=FailingProviderLLM(),
        conversation_store=InMemoryConversationStore(),
    )
    assert res_fail.error and res_fail.error.startswith("LLM_ERROR")
    assert "Traceback" not in res_fail.reply

    # 1b. Runtime OpenAI 429 quota/rate-limit transparently falls back to deterministic engine for supported ERP & Phase 5 layout workflows
    conv_store = InMemoryConversationStore()
    res_proj_q = run_kshetra_agent(
        db=db,
        auth_context=auth,
        user_message="Show all my projects and plot inventory summary",
        conversation_id="conv_quota_fallback",
        llm=QuotaExceededLLM(),
        conversation_store=conv_store,
    )
    assert res_proj_q.error is None
    assert len(res_proj_q.projects) == 1
    assert "Resilience Park" in res_proj_q.reply
    assert any("quota" in w.lower() or "rate limit" in w.lower() for w in res_proj_q.warnings)

    res_lyt_q = run_kshetra_agent(
        db=db,
        auth_context=auth,
        user_message="I want to generate a residential layout for this land. Use the uploaded boundary, apply the applicable planning norms, create plots with internal roads, and show me the layout.",
        conversation_id="conv_quota_fallback",
        llm=QuotaExceededLLM(),
        conversation_store=conv_store,
    )
    assert res_lyt_q.error is None
    assert res_lyt_q.intent == "LAYOUT_GENERATED"
    assert res_lyt_q.generated_layout is not None
    assert res_lyt_q.generated_layout["projectId"] == proj.id

    # 2. Database failure inside tool execution handled cleanly without leaking connection strings
    tools = build_all_erp_tools(db=db, auth_context=auth)
    list_tool = next(t for t in tools if t.name == "list_projects")

    def boom_get_projects(_db):
        raise RuntimeError("psycopg2 error at postgres://user:secret@prod-db:5432/landos")

    monkeypatch.setattr(
        "app.services.project_crud_service.project_crud_service_instance.get_projects",
        boom_get_projects,
    )
    tool_out = json.loads(list_tool.invoke({}))
    assert tool_out["error"] == "TOOL_EXECUTION_ERROR"
    assert "secret@prod-db" not in tool_out["message"]
    monkeypatch.undo()

    # 3. Boundary drift between generation and approval blocks approval (409) + Reject works
    tok = create_access_token(owner)
    client = _client_with_db(TestingSession)
    try:
        g = client.post(
            "/api/v1/ai-copilot/layouts/generate",
            headers={"Authorization": f"Bearer {tok}"},
            json={"projectId": proj.id},
        )
        assert g.status_code == 201
        lyt = g.json()

        # Mutate project boundary behind the scenes
        p_row = db.query(Project).filter(Project.id == proj.id).first()
        p_row.land_length_ft = 420.0
        db.commit()

        drift_app = client.post(
            f"/api/v1/ai-copilot/layouts/{lyt['layoutId']}/approve",
            headers={"Authorization": f"Bearer {tok}"},
            json={"revision": 1, "alternativeId": lyt["selectedAlternativeId"], "confirm": True},
        )
        assert drift_app.status_code == 409
        assert "changed" in drift_app.json()["detail"].lower()

        rej = client.post(
            f"/api/v1/ai-copilot/layouts/{lyt['layoutId']}/reject",
            headers={"Authorization": f"Bearer {tok}"},
            json={"revision": 1, "reason": "Boundary updated"},
        )
        assert rej.status_code == 200
        assert rej.json()["status"] == "rejected"
    finally:
        app.dependency_overrides.clear()


def test_phase6_manual_project_creation_with_auth_binds_workspace_and_remains_isolated(isolated_db):
    db, TestingSession = isolated_db
    owner_a, ws_a = _create_user_with_workspace(db, email="manual_a@kshetra.app", ws_role="owner")
    owner_b, _ = _create_user_with_workspace(db, email="manual_b@kshetra.app", ws_role="owner")
    tok_a = create_access_token(owner_a)
    tok_b = create_access_token(owner_b)

    client = _client_with_db(TestingSession)
    try:
        # Authenticated manual creation attaches user's workspace_id cleanly
        create_auth = client.post(
            "/api/v1/projects",
            headers={"Authorization": f"Bearer {tok_a}"},
            json={
                "name": "Manual Auth Meadows",
                "developer": "Kshetra Dev",
                "type": "Residential",
                "landClassification": "N.A. Residential",
                "state": "Maharashtra",
                "district": "Pune",
                "taluka": "Haveli",
                "cityVillage": "Wagholi",
                "pincode": "412207",
                "surveyNumbers": ["12/1"],
                "grossArea": 2.0,
                "areaUnit": "Acres",
                "baseRatePerSqFt": 2500.0,
            },
        )
        assert create_auth.status_code == 201, create_auth.text
        proj_id = create_auth.json()["id"]

        db.expire_all()
        proj_row = db.query(Project).filter(Project.id == proj_id).first()
        assert proj_row.workspace_id == ws_a.id
        assert proj_row.created_by == owner_a.id

        # Anonymous manual creation remains backward-compatible and stays hidden from AI workspace queries
        create_anon = client.post(
            "/api/v1/projects",
            json={
                "name": "Legacy Unscoped Parcel",
                "developer": "Legacy Dev",
                "type": "Residential",
                "landClassification": "N.A. Residential",
                "state": "Maharashtra",
                "district": "Pune",
                "taluka": "Haveli",
                "cityVillage": "Pune",
                "pincode": "411001",
                "surveyNumbers": ["99/1"],
                "grossArea": 1.0,
                "areaUnit": "Acres",
                "baseRatePerSqFt": 2000.0,
            },
        )
        assert create_anon.status_code == 201

        # Owner A sees ONLY Manual Auth Meadows via ASK AI
        chat_a = client.post(
            "/api/v1/ai-copilot/chat",
            headers={"Authorization": f"Bearer {tok_a}"},
            json={"message": "Show all my projects and plot inventory summary"},
        )
        assert chat_a.status_code == 200
        a_names = [p["name"] for p in chat_a.json()["data"]["projects"]]
        assert a_names == ["Manual Auth Meadows"]

        # Owner B sees 0 projects with clear workspace explanation
        chat_b = client.post(
            "/api/v1/ai-copilot/chat",
            headers={"Authorization": f"Bearer {tok_b}"},
            json={"message": "Show all my projects and plot inventory summary"},
        )
        assert chat_b.status_code == 200
        assert chat_b.json()["data"]["projects"] == []
        assert "authorized workspace" in chat_b.json()["reply"].lower()
    finally:
        app.dependency_overrides.clear()
