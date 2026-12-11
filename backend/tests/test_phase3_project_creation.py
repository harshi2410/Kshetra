"""
Phase 3 Automated Test Suite:
Natural-Language Project Creation, Structured Extraction, Clarification,
Editable Draft Lifecycle, Workspace RBAC, Explicit Confirmation, and Idempotency.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, List, Optional

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.graph import run_kshetra_agent
from app.agent.memory import InMemoryConversationStore
from app.agent.state import TrustedAuthContext
from app.core.auth import create_access_token
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.project import Project
from app.models.project_draft import ProjectDraft
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.schemas.project_draft import DraftStatus
from app.services.project_draft_service import (
    convert_area_decimal,
    extract_project_fields_deterministic,
    project_draft_service_instance,
    validate_and_normalize_fields,
)


class ScriptedMockLLM(BaseChatModel):
    scripted_responses: List[AIMessage]
    call_history: List[List[BaseMessage]] = []

    @property
    def _llm_type(self) -> str:
        return "scripted-phase3-mock"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedMockLLM":
        return self

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.call_history.append(list(messages))
        msg = self.scripted_responses.pop(0) if self.scripted_responses else AIMessage(content="Done.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture()
def isolated_db(tmp_path):
    db_file = tmp_path / "test_phase3.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSession()
    try:
        yield db, TestingSession
    finally:
        db.close()
        engine.dispose()


def _seed_users_and_workspaces(db):
    owner = User(
        id="u-owner-1",
        email="owner@kshetra.app",
        name="Owner Builder",
        role="admin",
        auth_provider="email",
        email_verified=True,
    )
    viewer = User(
        id="u-viewer-1",
        email="viewer@kshetra.app",
        name="Viewer User",
        role="viewer",
        auth_provider="email",
        email_verified=True,
    )
    other_owner = User(
        id="u-other-1",
        email="other@kshetra.app",
        name="Other Builder",
        role="admin",
        auth_provider="email",
        email_verified=True,
    )
    no_ws_admin = User(
        id="u-nows-admin",
        email="nows@kshetra.app",
        name="No Workspace Admin",
        role="admin",
        auth_provider="email",
        email_verified=True,
    )
    db.add_all([owner, viewer, other_owner, no_ws_admin])
    db.flush()

    ws1 = Workspace(id="ws-primary", name="Owner Workspace", owner_user_id=owner.id)
    ws2 = Workspace(id="ws-other", name="Other Workspace", owner_user_id=other_owner.id)
    db.add_all([ws1, ws2])
    db.flush()

    db.add_all([
        WorkspaceMember(id="wm-1", workspace_id=ws1.id, user_id=owner.id, role="owner"),
        WorkspaceMember(id="wm-2", workspace_id=ws1.id, user_id=viewer.id, role="viewer"),
        WorkspaceMember(id="wm-3", workspace_id=ws2.id, user_id=other_owner.id, role="owner"),
    ])
    db.commit()
    return owner, viewer, other_owner, no_ws_admin, ws1, ws2


def _make_client(TestingSession):
    def override_get_db():
        s = TestingSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


# ─────────────────── A. Extraction & Validation Tests ───────────────────

def test_a1_complete_project_extraction_and_optional_fields():
    text = (
        "Create a residential project called Sahyadri Greens in Wagholi, Pune "
        "by Sahyadri Infra, pincode 412207, survey gut 142/1 and 142/2, "
        "4.5 acres, RERA P52100054321, rate 3200/sqft, budget 25L to 85L"
    )
    updates, errors, warnings, _ = extract_project_fields_deterministic(text)
    fields, missing, val_errors, _ = validate_and_normalize_fields(
        updates, external_errors=errors, external_warnings=warnings
    )
    assert missing == []
    assert val_errors == {}
    assert fields["name"] == "Sahyadri Greens"
    assert fields["developer"] == "Sahyadri Infra"
    assert fields["type"] == "Residential"
    assert fields["landClassification"] == "N.A. Residential"
    assert fields["cityVillage"] == "Wagholi"
    assert fields["district"] == "Pune"
    assert fields["state"] == "Maharashtra"
    assert fields["pincode"] == "412207"
    assert fields["surveyNumbers"] == ["Gut No. 142/1", "Gut No. 142/2"]
    assert fields["grossArea"] == 4.5
    assert fields["areaUnit"] == "Acres"
    assert fields["reraNo"] == "P52100054321"
    assert fields["baseRatePerSqFt"] == 3200.0
    assert fields["priceMin"] == 2500000.0
    assert fields["priceMax"] == 8500000.0


def test_a2_missing_required_fields_never_fabricated():
    text = "Create a residential project called Green Valley in Nagpur with 5 acres of land and 120 plots."
    updates, errors, warnings, _ = extract_project_fields_deterministic(text)
    fields, missing, val_errors, out_warnings = validate_and_normalize_fields(
        updates, external_errors=errors, external_warnings=warnings
    )
    assert fields["name"] == "Green Valley"
    assert fields["cityVillage"] == "Nagpur"
    assert fields["grossArea"] == 5.0
    assert fields["areaUnit"] == "Acres"
    assert "developer" in missing
    assert "pincode" in missing
    assert "surveyNumbers" in missing
    assert val_errors == {}
    assert any("120 plots" in w for w in out_warnings)


def test_a3_area_units_decimal_precision_and_unsupported_unit():
    # Supported units use Decimal without binary float drift
    sqft_acres, _ = convert_area_decimal(Decimal("5"), "Acres")
    sqft_gunta, _ = convert_area_decimal(Decimal("40"), "Gunta")
    sqft_ha, _ = convert_area_decimal(Decimal("1"), "Hectares")
    sqft_raw, _ = convert_area_decimal(Decimal("12500"), "Sq. Ft.")
    assert sqft_acres == 217800.0
    assert sqft_gunta == 43560.0
    assert sqft_ha == 107639.1
    assert sqft_raw == 12500.0

    # Unsupported regional/ambiguous unit is rejected instead of silently guessed
    updates, errors, _, _ = extract_project_fields_deterministic(
        "Create a residential project called Test Plot in Nagpur with 5 bigha"
    )
    _, _, val_errors, _ = validate_and_normalize_fields(updates, external_errors=errors)
    assert "areaUnit" in val_errors
    assert "Unsupported area unit" in val_errors["areaUnit"]


def test_a4_invalid_numerics_types_and_dates():
    fields, missing, val_errors, _ = validate_and_normalize_fields({
        "name": "Bad Project",
        "developer": "Dev Corp",
        "type": "Spaceship",
        "landClassification": "N.A. Residential",
        "cityVillage": "Nagpur",
        "taluka": "Nagpur",
        "district": "Nagpur",
        "state": "Maharashtra",
        "pincode": "4400",
        "surveyNumbers": ["Gut 1"],
        "grossArea": -5,
        "areaUnit": "Acres",
        "priceMin": 5000000,
        "priceMax": 2000000,
        "startDate": "2027-06-01",
        "expectedCompletion": "2027-01-01",
    })
    assert "type" in val_errors
    assert "pincode" in val_errors
    assert "grossArea" in val_errors
    assert "priceMax" in val_errors
    assert "expectedCompletion" in val_errors


def test_a5_contradictory_inputs_detected():
    updates, errors, _, _ = extract_project_fields_deterministic(
        "Create a residential project called Dual Site in Nagpur and Pune with 5 acres and 8 acres"
    )
    _, _, val_errors, _ = validate_and_normalize_fields(updates, external_errors=errors)
    assert "cityVillage" in val_errors
    assert "grossArea" in val_errors

    updates2, errors2, _, _ = extract_project_fields_deterministic(
        "Create a residential and industrial project called Conflict Type in Nagpur"
    )
    _, _, val_errors2, _ = validate_and_normalize_fields(updates2, external_errors=errors2)
    assert "type" in val_errors2


def test_a6_multi_field_clarification_and_targeted_correction(isolated_db):
    db, _ = isolated_db
    owner, _, _, _, _, _ = _seed_users_and_workspaces(db)
    auth_ctx = TrustedAuthContext(user_id=owner.id, email=owner.email, role="admin")
    store = InMemoryConversationStore()

    # Turn 1: Partial description
    r1 = run_kshetra_agent(
        db=db,
        auth_context=auth_ctx,
        user_message="Create a residential project called Green Valley in Nagpur with 5 acres of land and 120 plots.",
        conversation_id="conv-clarify-1",
        conversation_store=store,
    )
    assert r1.intent == "PROJECT_DRAFT_CLARIFY"
    assert r1.draft["status"] == DraftStatus.NEEDS_CLARIFICATION.value
    assert set(r1.draft["missing_fields"]) == {"developer", "pincode", "surveyNumbers"}
    assert Project.id and db.query(Project).count() == 0

    # Turn 2: Supply multiple missing fields in one message
    r2 = run_kshetra_agent(
        db=db,
        auth_context=auth_ctx,
        user_message="Developer is Vidarbha Infra, pincode 440025, survey numbers Gut 45/1 and 45/2",
        conversation_id="conv-clarify-1",
        conversation_store=store,
    )
    assert r2.intent == "PROJECT_DRAFT_REVIEW"
    assert r2.draft["draft_version"] == 2
    assert r2.draft["missing_fields"] == []
    assert r2.draft["can_confirm"] is True
    assert r2.draft["fields"]["name"] == "Green Valley"
    assert r2.draft["fields"]["developer"] == "Vidarbha Infra"
    assert r2.draft["fields"]["pincode"] == "440025"

    # Turn 3: Correction preserves unrelated fields
    r3 = run_kshetra_agent(
        db=db,
        auth_context=auth_ctx,
        user_message="Actually change area to 6.5 acres and rename project to Green Meadows",
        conversation_id="conv-clarify-1",
        conversation_store=store,
    )
    assert r3.draft["draft_version"] == 3
    assert r3.draft["fields"]["name"] == "Green Meadows"
    assert r3.draft["fields"]["grossArea"] == 6.5
    assert r3.draft["fields"]["developer"] == "Vidarbha Infra"
    assert r3.draft["fields"]["cityVillage"] == "Nagpur"
    assert db.query(Project).count() == 0


# ─────────────────── B. Draft Lifecycle, Isolation & Versioning Tests ───────────────────

def test_b1_draft_lifecycle_isolation_and_expiry(isolated_db):
    db, TestingSession = isolated_db
    owner, viewer, other_owner, no_ws_admin, ws1, ws2 = _seed_users_and_workspaces(db)
    owner_tok = create_access_token(owner)
    viewer_tok = create_access_token(viewer)
    other_tok = create_access_token(other_owner)
    nows_tok = create_access_token(no_ws_admin)

    client = _make_client(TestingSession)
    try:
        # 1. Start draft via POST /drafts (unauthenticated -> 401)
        assert client.post("/api/v1/ai-copilot/drafts", json={"prompt": "Create project X"}).status_code == 401

        # 2. Viewer lacking projects:create -> 403
        assert client.post(
            "/api/v1/ai-copilot/drafts",
            headers={"Authorization": f"Bearer {viewer_tok}"},
            json={"prompt": "Create a residential project called Viewer Attempt in Nagpur"},
        ).status_code == 403

        # 3. Admin user without workspace membership -> 403 (no global admin bypass!)
        assert client.post(
            "/api/v1/ai-copilot/drafts",
            headers={"Authorization": f"Bearer {nows_tok}"},
            json={"prompt": "Create a residential project called Admin NoWS in Nagpur"},
        ).status_code == 403

        # 4. Owner attempting to spoof another workspace -> 403
        assert client.post(
            "/api/v1/ai-copilot/drafts",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"prompt": "Create a residential project called Spoof in Nagpur", "workspaceId": ws2.id},
        ).status_code == 403

        # 5. Valid draft start
        start_resp = client.post(
            "/api/v1/ai-copilot/drafts",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={
                "prompt": "Create a residential project called Green Valley in Nagpur with 5 acres",
                "conversationId": "conv_iso_1",
            },
        )
        assert start_resp.status_code == 201
        d1 = start_resp.json()
        draft_id = d1["draft_id"]
        assert d1["draft_version"] == 1
        assert d1["status"] == "needs_clarification"
        assert d1["can_confirm"] is False

        # 6. Other user cannot GET / PATCH / CANCEL / CONFIRM owner's draft
        assert client.get(
            f"/api/v1/ai-copilot/drafts/{draft_id}",
            headers={"Authorization": f"Bearer {other_tok}"},
        ).status_code == 403
        assert client.patch(
            f"/api/v1/ai-copilot/drafts/{draft_id}",
            headers={"Authorization": f"Bearer {other_tok}"},
            json={"draftVersion": 1, "fields": {"developer": "Hijack"}},
        ).status_code == 403
        assert client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/cancel",
            headers={"Authorization": f"Bearer {other_tok}"},
        ).status_code == 403

        # 7. Patch invalid value preserves previous valid values & increments version
        bad_patch = client.patch(
            f"/api/v1/ai-copilot/drafts/{draft_id}",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"draftVersion": 1, "fields": {"grossArea": -10}},
        )
        assert bad_patch.status_code == 200
        d2 = bad_patch.json()
        assert d2["draft_version"] == 2
        assert "grossArea" in d2["validation_errors"]
        assert d2["fields"]["name"] == "Green Valley"
        assert d2["can_confirm"] is False

        # 8. Separate conversation does NOT inherit conv_iso_1 draft
        other_conv_chat = client.post(
            "/api/v1/ai-copilot/chat",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"message": "I want to start a new project", "conversationId": "conv_iso_2"},
        )
        assert other_conv_chat.status_code == 200
        d_other_conv = other_conv_chat.json()["draft"]
        assert d_other_conv["draft_id"] != draft_id
        assert d_other_conv["status"] == "collecting_information"

        # 9. Cancel draft
        cancel_resp = client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/cancel",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"reason": "Testing cancel"},
        )
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == "cancelled"
        assert cancel_resp.json()["can_confirm"] is False

        # 10. Expired draft check
        draft_row = db.query(ProjectDraft).filter(ProjectDraft.id == d_other_conv["draft_id"]).first()
        draft_row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        db.commit()
        exp_resp = client.get(
            f"/api/v1/ai-copilot/drafts/{d_other_conv['draft_id']}",
            headers={"Authorization": f"Bearer {owner_tok}"},
        )
        assert exp_resp.status_code == 409
    finally:
        app.dependency_overrides.clear()


# ─────────────────── C. Confirmation, Safety & Idempotency Tests ───────────────────

def test_c1_explicit_confirmation_security_idempotency_and_failure_recovery(isolated_db, monkeypatch):
    db, TestingSession = isolated_db
    owner, viewer, other_owner, _, ws1, _ = _seed_users_and_workspaces(db)
    owner_tok = create_access_token(owner)
    viewer_tok = create_access_token(viewer)
    other_tok = create_access_token(other_owner)

    client = _make_client(TestingSession)
    try:
        # Step 1: Chat starts incomplete draft; even autoExecute=True MUST NOT create project
        c1 = client.post(
            "/api/v1/ai-copilot/chat",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={
                "message": "Create a residential project called Green Valley in Nagpur with 5 acres and 120 plots",
                "conversationId": "conv_e2e_1",
                "autoExecute": True,
            },
        )
        assert c1.status_code == 200
        draft = c1.json()["draft"]
        draft_id = draft["draft_id"]
        assert c1.json().get("createdResult") is None
        assert db.query(Project).count() == 0

        # Cannot confirm incomplete draft
        bad_confirm = client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/confirm",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"draftVersion": 1, "confirm": True},
        )
        assert bad_confirm.status_code == 400
        assert db.query(Project).count() == 0

        # Step 2: Patch missing fields
        p2 = client.patch(
            f"/api/v1/ai-copilot/drafts/{draft_id}",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={
                "draftVersion": 1,
                "fields": {
                    "developer": "Vidarbha Infra",
                    "pincode": "440025",
                    "surveyNumbers": ["Gut No. 45/1", "Gut No. 45/2"],
                },
            },
        )
        assert p2.status_code == 200
        d2 = p2.json()
        assert d2["draft_version"] == 2
        assert d2["status"] == "awaiting_confirmation"
        assert d2["can_confirm"] is True

        # Step 3: Even typing "confirm" or "yes create it" in chat NEVER creates project!
        chat_confirm = client.post(
            "/api/v1/ai-copilot/chat",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"message": "yes create it", "conversationId": "conv_e2e_1"},
        )
        assert chat_confirm.status_code == 200
        assert "Confirm & Create Project" in chat_confirm.json()["reply"]
        assert db.query(Project).count() == 0

        # Step 4: Edit after review invalidates old version (v2 -> v3)
        p3 = client.patch(
            f"/api/v1/ai-copilot/drafts/{draft_id}",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"draftVersion": 2, "fields": {"grossArea": 5.5}},
        )
        assert p3.status_code == 200
        assert p3.json()["draft_version"] == 3

        # Stale version v2 must be rejected with 409
        stale_conf = client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/confirm",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"draftVersion": 2, "confirm": True},
        )
        assert stale_conf.status_code == 409
        assert db.query(Project).count() == 0

        # Security checks on confirm endpoint
        assert client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/confirm",
            json={"draftVersion": 3, "confirm": True},
        ).status_code == 401
        assert client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/confirm",
            headers={"Authorization": f"Bearer {viewer_tok}"},
            json={"draftVersion": 3, "confirm": True},
        ).status_code == 403
        assert client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/confirm",
            headers={"Authorization": f"Bearer {other_tok}"},
            json={"draftVersion": 3, "confirm": True},
        ).status_code == 403
        assert client.post(
            "/api/v1/ai-copilot/drafts/draft_nonexistent/confirm",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"draftVersion": 1, "confirm": True},
        ).status_code == 404
        assert client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/confirm",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"draftVersion": 3, "confirm": False},
        ).status_code == 400

        # Step 5: Simulated creation service failure preserves recoverable draft & zero DB rows
        orig_create = project_draft_service_instance
        from app.services import project_draft_service as pds_mod
        real_create_fn = pds_mod.project_service_instance.create_project

        def failing_create(*args, **kwargs):
            raise RuntimeError("Simulated DB failure")

        monkeypatch.setattr(pds_mod.project_service_instance, "create_project", failing_create)
        fail_conf = client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/confirm",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"draftVersion": 3, "confirm": True},
        )
        assert fail_conf.status_code == 500
        assert db.query(Project).count() == 0

        # Draft preserved as recoverable 'failed'
        after_fail = client.get(
            f"/api/v1/ai-copilot/drafts/{draft_id}",
            headers={"Authorization": f"Bearer {owner_tok}"},
        ).json()
        assert after_fail["status"] == "failed"
        assert after_fail["can_confirm"] is True
        assert after_fail["fields"]["name"] == "Green Valley"

        # Step 6: Restore authoritative create_project and confirm explicitly
        monkeypatch.setattr(pds_mod.project_service_instance, "create_project", real_create_fn)
        ok_conf = client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/confirm",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"draftVersion": 3, "confirm": True, "idempotencyKey": "idem-1"},
        )
        assert ok_conf.status_code == 200
        body = ok_conf.json()
        assert body["created"] is True
        assert body["idempotentReplay"] is False
        proj = body["project"]
        assert proj["name"] == "Green Valley"
        assert proj["developer"] == "Vidarbha Infra"
        assert proj["landDetails"]["grossArea"] == 5.5
        assert proj["landDetails"]["areaUnit"] == "Acres"
        assert db.query(Project).count() == 1

        # Verify workspace & creator attribution on ORM row
        orm_proj = db.query(Project).filter(Project.id == proj["id"]).first()
        assert orm_proj.workspace_id == ws1.id
        assert orm_proj.created_by == owner.id

        # Step 7: Duplicate / repeated confirmation is idempotent and NEVER creates a second project
        replay_conf = client.post(
            f"/api/v1/ai-copilot/drafts/{draft_id}/confirm",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"draftVersion": 3, "confirm": True, "idempotencyKey": "idem-2"},
        )
        assert replay_conf.status_code == 200
        replay_body = replay_conf.json()
        assert replay_body["idempotentReplay"] is True
        assert replay_body["projectId"] == proj["id"]
        assert db.query(Project).count() == 1

        # Step 8: Visible in normal Kshetra projects listing & detail endpoint
        list_resp = client.get("/api/v1/projects")
        assert list_resp.status_code == 200
        assert any(p["id"] == proj["id"] and p["name"] == "Green Valley" for p in list_resp.json())
        det_resp = client.get(f"/api/v1/projects/{proj['id']}")
        assert det_resp.status_code == 200
        assert det_resp.json()["name"] == "Green Valley"

        # Step 9: Visible through Phase 1/2 LangGraph read-only query in owner's workspace!
        mock_llm = ScriptedMockLLM(
            scripted_responses=[
                AIMessage(content="", tool_calls=[{"id": "q1", "name": "list_projects", "args": {}}]),
                AIMessage(content="You have 1 project: Green Valley."),
            ]
        )
        monkeypatch.setattr("app.agent.graph.create_chat_model", lambda **kwargs: mock_llm)
        q_resp = client.post(
            "/api/v1/ai-copilot/chat",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={"message": "How many projects do I have?", "conversationId": "conv_query_after"},
        )
        assert q_resp.status_code == 200
        q_body = q_resp.json()
        assert q_body["intent"] == "QUERY_PROJECT"
        assert len(q_body["data"]["projects"]) == 1
        assert q_body["data"]["projects"][0]["id"] == proj["id"]
    finally:
        app.dependency_overrides.clear()


def test_d1_ambiguous_request_triggers_clarification_and_read_query_stays_on_erp_path(isolated_db, monkeypatch):
    db, _ = isolated_db
    owner, _, _, _, _, _ = _seed_users_and_workspaces(db)
    auth_ctx = TrustedAuthContext(user_id=owner.id, email=owner.email, role="admin")
    store = InMemoryConversationStore()

    # 1. Ambiguous start request
    r1 = run_kshetra_agent(
        db=db,
        auth_context=auth_ctx,
        user_message="I want to start a new project",
        conversation_id="conv-route-1",
        conversation_store=store,
    )
    assert r1.draft["status"] == DraftStatus.COLLECTING_INFORMATION.value
    assert len(r1.draft["missing_fields"]) == 12

    # 2. Read-only query even while an active draft exists routes to ERP query node, not project_draft!
    mock_llm = ScriptedMockLLM(
        scripted_responses=[
            AIMessage(content="", tool_calls=[{"id": "t1", "name": "list_projects", "args": {}}]),
            AIMessage(content="You currently have 0 projects in your workspace."),
        ]
    )
    r2 = run_kshetra_agent(
        db=db,
        auth_context=auth_ctx,
        user_message="How many projects do I have?",
        conversation_id="conv-route-1",
        llm=mock_llm,
        conversation_store=store,
    )
    assert r2.tool_calls == [{"tool": "list_projects", "status": "ok"}]
    assert r2.draft is None
