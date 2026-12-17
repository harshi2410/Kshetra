"""
Automated Tests for Gemini Provider Integration, Error Classification,
Content Normalization, and Deterministic Fallback (Stage 2 / Section 11).

All external Gemini API calls are mocked so automated tests consume zero API quota
and never expose real credentials.
"""

from __future__ import annotations

import uuid
from typing import Any, List, Optional
from unittest.mock import MagicMock

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agent import llm as llm_module
from app.agent.graph import _extract_ai_text, run_kshetra_agent
from app.agent.llm import (
    DEFAULT_GEMINI_MODEL,
    LlmConfigurationError,
    classify_llm_error,
    create_chat_model,
    get_llm_provider_info,
)
from app.agent.memory import InMemoryConversationStore
from app.agent.state import TrustedAuthContext
from app.core.config import settings
from app.db.base import Base
from app.models.project import Project, ProjectLocation, ProjectPlot
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember


class _MockGeminiErrorLLM(BaseChatModel):
    exc_to_raise: Exception

    @property
    def _llm_type(self) -> str:
        return "mock-gemini-error"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "_MockGeminiErrorLLM":
        return self

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise self.exc_to_raise


class _MockGeminiContentBlocksLLM(BaseChatModel):
    scripted: List[AIMessage]

    @property
    def _llm_type(self) -> str:
        return "mock-gemini-blocks"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "_MockGeminiContentBlocksLLM":
        return self

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        msg = self.scripted.pop(0) if self.scripted else AIMessage(content="Done.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture()
def erp_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSession()
    try:
        user = User(
            id="user-gemini-1",
            email="gemini.test@kshetra.local",
            name="Gemini Tester",
            role="admin",
            auth_provider="email",
            email_verified=True,
        )
        db.add(user)
        db.flush()
        ws = Workspace(id="ws-gemini-1", name="Gemini WS", owner_user_id=user.id)
        db.add(ws)
        db.flush()
        db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
        proj = Project(
            id="proj-gemini-1",
            name="Sahyadri Crest",
            developer_name="Kshetra Infra",
            project_type="Residential",
            land_classification="N.A. Residential",
            status="ACTIVE",
            workspace_id=ws.id,
            created_by=user.id,
        )
        db.add(proj)
        db.add(
            ProjectLocation(
                id=str(uuid.uuid4()),
                project_id=proj.id,
                state="Maharashtra",
                district="Pune",
                taluka="Haveli",
                city_village="Pune",
                pincode="411001",
            )
        )
        db.add(
            ProjectPlot(
                id="plot-g-1",
                project_id=proj.id,
                plot_number="P-01",
                polygon_geojson='{"type":"Polygon","coordinates":[[[0,0],[30,0],[30,40],[0,40],[0,0]]]}',
                calculated_area_sqft=1200.0,
                facing_direction="EAST",
                centroid_x=15.0,
                centroid_y=20.0,
                status="AVAILABLE",
                base_price=3600000.0,
            )
        )
        db.commit()
        ctx = TrustedAuthContext(
            user_id=user.id,
            email=user.email,
            name=user.name,
            role="admin",
            workspace_ids=[ws.id],
            active_workspace_id=ws.id,
            permissions=["*"],
        )
        yield db, ctx
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)


def test_gemini_missing_key_raises_clean_config_error(monkeypatch):
    monkeypatch.setattr(settings, "AI_PROVIDER", "auto")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", None)

    info = get_llm_provider_info()
    assert info.provider == "gemini"
    assert info.model == DEFAULT_GEMINI_MODEL
    assert info.configured is False

    with pytest.raises(LlmConfigurationError) as exc_info:
        create_chat_model()
    assert "GEMINI_API_KEY" in str(exc_info.value)


def test_gemini_successful_initialization_and_model_override(monkeypatch):
    monkeypatch.setattr(settings, "AI_PROVIDER", "auto")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-fake-gemini-key-not-real")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", None)

    captured = {}

    class _DummyChatGoogle:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(llm_module, "HAS_GEMINI_SDK", True)
    monkeypatch.setattr(llm_module, "ChatGoogleGenerativeAI", _DummyChatGoogle)

    info = get_llm_provider_info()
    assert info.provider == "gemini"
    assert info.model == "gemini-3.5-flash-lite"
    assert info.configured is True
    assert info.supports_tool_calling is True

    model = create_chat_model(timeout=25.0, max_retries=1)
    assert isinstance(model, _DummyChatGoogle)
    assert captured["model"] == "gemini-3.5-flash-lite"
    assert captured["google_api_key"] == "test-fake-gemini-key-not-real"
    assert captured["timeout"] == 25.0
    assert captured["max_retries"] == 1

    # Explicit GEMINI_MODEL override via argument
    create_chat_model(model_override="gemini-3.5-flash")
    assert captured["model"] == "gemini-3.5-flash"


@pytest.mark.parametrize(
    "exc,expected_prefix",
    [
        (RuntimeError("403 API_KEY_INVALID: API key not valid"), "LLM_AUTH_ERROR"),
        (RuntimeError("429 ResourceExhausted: Quota exceeded for free tier"), "LLM_RATE_LIMIT"),
        (TimeoutError("DeadlineExceeded: request timed out"), "LLM_ERROR_TIMEOUT"),
        (RuntimeError("404 NOT_FOUND: model gemini-unknown is not found"), "LLM_ERROR_MODEL"),
        (ConnectionError("Network unreachable while contacting generativelanguage.googleapis.com"), "LLM_ERROR_NETWORK"),
    ],
)
def test_classify_llm_error_handles_all_provider_failures_without_leaking(exc, expected_prefix):
    code, message = classify_llm_error(exc)
    assert code.startswith(expected_prefix)
    assert "AIza" not in message
    assert len(message) > 20


def test_agent_handles_gemini_quota_and_auth_failures_with_deterministic_fallback(erp_db, monkeypatch):
    db, ctx = erp_db
    store = InMemoryConversationStore()

    for err in (
        RuntimeError("429 ResourceExhausted: quota exceeded"),
        RuntimeError("401 API_KEY_INVALID"),
        TimeoutError("Request timed out"),
    ):
        monkeypatch.setattr(
            "app.agent.graph.create_chat_model",
            lambda **kwargs: _MockGeminiErrorLLM(exc_to_raise=err),
        )
        res = run_kshetra_agent(
            db=db,
            auth_context=ctx,
            user_message="List all my projects",
            conversation_store=store,
        )
        assert res.intent == "QUERY_PROJECT"
        assert len(res.projects) == 1
        assert res.projects[0]["name"] == "Sahyadri Crest"


def test_gemini_tool_calling_and_content_block_normalization(erp_db, monkeypatch):
    db, ctx = erp_db
    store = InMemoryConversationStore()

    mock_gemini = _MockGeminiContentBlocksLLM(
        scripted=[
            AIMessage(content="", tool_calls=[{"id": "call_1", "name": "list_projects", "args": {}}]),
            AIMessage(
                content=[
                    {"type": "thinking", "thinking": "Internal reasoning"},
                    {"type": "text", "text": "You have 1 authorized project: **Sahyadri Crest** with 1 available plot."},
                ]
            ),
        ]
    )
    monkeypatch.setattr("app.agent.graph.create_chat_model", lambda **kwargs: mock_gemini)

    res = run_kshetra_agent(
        db=db,
        auth_context=ctx,
        user_message="Summarize my projects and availability",
        conversation_store=store,
    )
    assert res.intent == "QUERY_PROJECT"
    assert res.reply == "You have 1 authorized project: **Sahyadri Crest** with 1 available plot."
    assert "Internal reasoning" not in res.reply
    assert res.tool_calls == [{"tool": "list_projects", "status": "ok"}]


def test_extract_ai_text_handles_string_and_blocks():
    assert _extract_ai_text(AIMessage(content="Hello Kshetra")) == "Hello Kshetra"
    assert (
        _extract_ai_text(
            AIMessage(content=[{"type": "thinking", "thinking": "secret"}, {"type": "text", "text": "Clean answer"}])
        )
        == "Clean answer"
    )
    assert _extract_ai_text(None) == ""


def test_builtin_mode_works_even_when_gemini_key_is_set(erp_db, monkeypatch):
    db, ctx = erp_db
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-key-present")
    monkeypatch.setattr(settings, "AI_PROVIDER", "builtin")

    with pytest.raises(LlmConfigurationError):
        create_chat_model()

    res = run_kshetra_agent(
        db=db,
        auth_context=ctx,
        user_message="Show all my projects",
        conversation_store=InMemoryConversationStore(),
    )
    assert res.intent == "QUERY_PROJECT"
    assert len(res.projects) == 1
