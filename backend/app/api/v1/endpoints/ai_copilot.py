"""
AI Copilot Endpoints for Kshetra Intelligence Agent (Phase 1).
Enforces signed Bearer authentication (`get_current_user` -> 401 fail-closed) on `/chat`.
Workspace-scoped authorization is enforced strictly inside every project/plot tool.
"""

from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.memory import conversation_store_instance
from app.core.auth import (
    AuthorizationError,
    build_trusted_auth_context,
    get_current_user,
)
from app.db.session import get_db
from app.models.user import User
from app.schemas.project_draft import (
    CancelProjectDraftRequest,
    ConfirmProjectDraftRequest,
    ProjectDraftResponse,
    StartProjectDraftRequest,
    UpdateProjectDraftRequest,
)
from app.services.ai_copilot_service import ai_copilot_service_instance
from app.services.project_draft_service import (
    DraftConflictError,
    DraftNotFoundError,
    DraftValidationError,
    project_draft_service_instance,
)

router = APIRouter()


class AiCopilotChatRequest(BaseModel):
    message: str = Field(..., description="Natural language prompt or ERP question")
    conversationId: Optional[str] = Field(None, description="Conversation identifier for follow-up context")
    resetConversation: bool = Field(False, description="When True, clears prior thread and starts a fresh conversation")
    pendingDraft: Optional[Dict[str, Any]] = Field(None, description="Optional in-progress project draft")
    autoExecute: bool = Field(False, description="Optional flag for existing quick-create route")
    clientContext: Optional[Dict[str, Any]] = Field(None, description="Deprecated; ignored for DB queries")
    workspaceId: Optional[str] = Field(None, description="Optional target workspace ID (verified server-side)")
    llmConfig: Optional[Dict[str, Any]] = Field(None, description="Optional runtime LLM override {provider, apiKey}")


class AiCopilotResetRequest(BaseModel):
    conversationId: Optional[str] = Field(None, description="Conversation identifier to clear")


class AiCopilotCreateProjectRequest(BaseModel):
    spec: Optional[Dict[str, Any]] = Field(None, description="Structured or edited project draft specification")
    prompt: Optional[str] = Field(None, description="Optional raw text to parse and execute directly")


@router.get("/status", summary="Get Kshetra AI Copilot engine status")
def get_copilot_status():
    return ai_copilot_service_instance.get_status()


@router.post("/chat", summary="Send an authenticated natural-language message to Kshetra AI Agent")
def copilot_chat(
    payload: AiCopilotChatRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return ai_copilot_service_instance.handle_chat(
            db=db,
            auth_context=auth_context,
            message=payload.message,
            conversation_id=payload.conversationId,
            pending_draft=payload.pendingDraft,
            auto_execute=payload.autoExecute,
            llm_config=payload.llmConfig,
            reset_conversation=payload.resetConversation,
            requested_workspace_id=payload.workspaceId,
        )
    except AuthorizationError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"AI Copilot failed to process request: {str(exc)}",
        )


@router.post("/reset", summary="Reset an authenticated Copilot conversation thread")
def reset_copilot_conversation(
    payload: Optional[AiCopilotResetRequest] = None,
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    conv_id = payload.conversationId if payload else None
    return ai_copilot_service_instance.reset_conversation(auth_context, conv_id)


# ─────────────────── Phase 3: Authenticated Project Draft & Confirmation Routes ───────────────────

@router.post(
    "/drafts",
    response_model=ProjectDraftResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a structured, workspace-scoped project creation draft",
)
def start_project_draft(
    payload: StartProjectDraftRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    conv_id = conversation_store_instance.ensure_conversation_id(payload.conversationId)
    try:
        return project_draft_service_instance.start_draft(
            db=db,
            auth_context=auth_context,
            conversation_id=conv_id,
            prompt=payload.prompt,
            initial_fields=payload.fields,
            requested_workspace_id=payload.workspaceId,
        )
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except DraftValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get(
    "/drafts/{draft_id}",
    response_model=ProjectDraftResponse,
    summary="Retrieve an owned, workspace-authorized project draft",
)
def get_project_draft(
    draft_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return project_draft_service_instance.get_draft(db, auth_context, draft_id)
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except DraftConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.patch(
    "/drafts/{draft_id}",
    response_model=ProjectDraftResponse,
    summary="Edit and revalidate project draft fields (increments revision, invalidates old confirmations)",
)
def update_project_draft(
    draft_id: str,
    payload: UpdateProjectDraftRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return project_draft_service_instance.update_draft_fields(
            db=db,
            auth_context=auth_context,
            draft_id=draft_id,
            field_updates=payload.fields,
            expected_version=payload.draftVersion,
        )
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except DraftConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.post(
    "/drafts/{draft_id}/confirm",
    summary="Explicitly confirm a validated project draft revision and create the real project idempotently",
)
def confirm_project_draft(
    draft_id: str,
    payload: ConfirmProjectDraftRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return project_draft_service_instance.confirm_and_create_project(
            db=db,
            auth_context=auth_context,
            draft_id=draft_id,
            draft_version=payload.draftVersion,
            confirm=payload.confirm,
            idempotency_key=payload.idempotencyKey,
        )
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except DraftConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except DraftValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


@router.post(
    "/drafts/{draft_id}/cancel",
    response_model=ProjectDraftResponse,
    summary="Cancel an owned project draft",
)
def cancel_project_draft(
    draft_id: str,
    payload: Optional[CancelProjectDraftRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return project_draft_service_instance.cancel_draft(
            db=db,
            auth_context=auth_context,
            draft_id=draft_id,
            reason=payload.reason if payload else None,
        )
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except DraftConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.post("/parse-project", summary="Parse human project description into structured Kshetra project fields")
def parse_project_prompt(payload: AiCopilotChatRequest):
    try:
        draft = ai_copilot_service_instance.parse_and_enrich_draft(
            message=payload.message,
            existing_draft=payload.pendingDraft,
            api_key_override=(payload.llmConfig or {}).get("apiKey"),
            provider_override=(payload.llmConfig or {}).get("provider"),
        )
        return {"draft": draft}
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to parse project prompt: {str(exc)}",
        )


@router.post("/create-project", status_code=status.HTTP_201_CREATED, summary="Execute full project creation, boundary lock, and UDCPR plot generation from AI spec or prompt")
def copilot_create_project(payload: AiCopilotCreateProjectRequest, db: Session = Depends(get_db)):
    try:
        spec = payload.spec
        if not spec and payload.prompt:
            spec = ai_copilot_service_instance.parse_and_enrich_draft(payload.prompt)
        if not spec:
            raise HTTPException(status_code=400, detail="Either 'spec' or 'prompt' must be provided.")
        return ai_copilot_service_instance.execute_project_creation(db, spec)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"AI Copilot project creation failed: {str(exc)}",
        )
