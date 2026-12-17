"""
AI Copilot Endpoints for Kshetra Intelligence Agent (Phase 1).
Enforces signed Bearer authentication (`get_current_user` -> 401 fail-closed) on `/chat`.
Workspace-scoped authorization is enforced strictly inside every project/plot tool.
"""

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.memory import conversation_store_instance
from app.core.auth import (
    AuthorizationError,
    build_trusted_auth_context,
    get_current_user,
)
from app.core.observability import get_correlation_id, sanitize_public_error
from app.core.redis_client import redis_service
from app.db.session import get_db
from app.models.user import User
from app.schemas.autonomous_layout import (
    ApproveAutonomousLayoutRequest,
    AutonomousLayoutResponse,
    GenerateAutonomousLayoutRequest,
    ModifyAutonomousLayoutRequest,
    RejectAutonomousLayoutRequest,
    SelectAlternativeRequest,
)
from app.schemas.land_plan import (
    LandPlanCancelRequest,
    LandPlanCorrectionsRequest,
    LandPlanJobResponse,
    LandPlanRetryRequest,
)
from app.schemas.project_draft import (
    CancelProjectDraftRequest,
    ConfirmProjectDraftRequest,
    ProjectDraftResponse,
    StartProjectDraftRequest,
    UpdateProjectDraftRequest,
)
from app.services.ai_copilot_service import ai_copilot_service_instance
from app.services.autonomous_layout_service import (
    LayoutConflictError,
    LayoutMissingInformationError,
    LayoutNotFoundError,
    LayoutValidationError,
    autonomous_layout_service_instance,
)
from app.services.land_plan_service import (
    LandPlanConflictError,
    LandPlanNotFoundError,
    LandPlanValidationError,
    execute_land_plan_background_job,
    land_plan_service_instance,
)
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
    allowed, _ = redis_service.check_rate_limit(
        f"ai_chat:{current_user.id}", max_requests=60, window_seconds=60
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded for AI Copilot chat. Please wait a moment before retrying.",
        )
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
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"AI Copilot failed to process request (ref: {get_correlation_id()}): {sanitize_public_error(exc)}",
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


# ─────────────────── Phase 4: Land-Plan Upload, OCR, Validation & Corrections ───────────────────

@router.post(
    "/land-plans/upload",
    response_model=LandPlanJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a land-plan PDF or image for OCR, boundary extraction, and geometry validation",
)
def upload_land_plan(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    conversationId: Optional[str] = Form(None),
    workspaceId: Optional[str] = Form(None),
    projectId: Optional[str] = Form(None),
    scaleHint: Optional[str] = Form(None),
    processSync: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    allowed, _ = redis_service.check_rate_limit(
        f"land_upload:{current_user.id}", max_requests=20, window_seconds=60
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many land-plan uploads in a short period. Please wait a moment and try again.",
        )
    auth_context = build_trusted_auth_context(current_user)
    conv_id = conversation_store_instance.ensure_conversation_id(conversationId)
    try:
        job = land_plan_service_instance.create_upload_and_job(
            db=db,
            auth_context=auth_context,
            upload_file=file,
            requested_workspace_id=workspaceId,
            project_id=projectId,
            conversation_id=conv_id,
            scale_hint=scaleHint,
        )
        if processSync:
            job = land_plan_service_instance.run_job_pipeline(db, job.id)
        else:
            background_tasks.add_task(execute_land_plan_background_job, job.id)
        return land_plan_service_instance.serialize_job(db, job)
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))


@router.get(
    "/land-plans",
    response_model=List[LandPlanJobResponse],
    summary="List workspace-authorized land-plan processing jobs",
)
def list_land_plan_jobs(
    conversationId: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    return land_plan_service_instance.list_jobs(db, auth_context, conversation_id=conversationId)


@router.get(
    "/land-plans/{job_id}",
    response_model=LandPlanJobResponse,
    summary="Get land-plan processing status, extracted metadata, geometry, and validation results",
)
def get_land_plan_job(
    job_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return land_plan_service_instance.get_job_response(db, auth_context, job_id)
    except LandPlanNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))


@router.post(
    "/land-plans/{job_id}/corrections",
    response_model=LandPlanJobResponse,
    summary="Apply validated user corrections and revalidate land-plan geometry",
)
def apply_land_plan_corrections(
    job_id: str,
    payload: LandPlanCorrectionsRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        updated = land_plan_service_instance.apply_corrections(db, auth_context, job_id, payload)
        return land_plan_service_instance.serialize_job(db, updated)
    except LandPlanNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LandPlanConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except LandPlanValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post(
    "/land-plans/{job_id}/retry",
    response_model=LandPlanJobResponse,
    summary="Resume a failed or interrupted land-plan job from its last incomplete stage",
)
def retry_land_plan_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    payload: Optional[LandPlanRetryRequest] = None,
    processSync: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        job = land_plan_service_instance.retry_job(
            db,
            auth_context,
            job_id,
            from_stage=payload.fromStage if payload else None,
            run_sync=processSync,
        )
        if not processSync:
            background_tasks.add_task(execute_land_plan_background_job, job.id)
        return land_plan_service_instance.serialize_job(db, job)
    except LandPlanNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LandPlanConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except LandPlanValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post(
    "/land-plans/{job_id}/cancel",
    response_model=LandPlanJobResponse,
    summary="Cancel a land-plan processing job",
)
def cancel_land_plan_job(
    job_id: str,
    payload: Optional[LandPlanCancelRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        job = land_plan_service_instance.cancel_job(
            db,
            auth_context,
            job_id,
            reason=payload.reason if payload else None,
        )
        return land_plan_service_instance.serialize_job(db, job)
    except LandPlanNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LandPlanConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.post(
    "/land-plans/{job_id}/complete",
    response_model=LandPlanJobResponse,
    summary="Finalize a reviewed land-plan job when no blocking geometry errors remain",
)
def complete_land_plan_job(
    job_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        job = land_plan_service_instance.complete_job(db, auth_context, job_id)
        return land_plan_service_instance.serialize_job(db, job)
    except LandPlanNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LandPlanConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except LandPlanValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# ─────────────────── Phase 5: Autonomous Layout Generation, Revisions & Human Approval ───────────────────

@router.post(
    "/layouts/generate",
    response_model=AutonomousLayoutResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate validated 2D land layout alternatives for an authorized project",
)
def generate_autonomous_layout(
    payload: GenerateAutonomousLayoutRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return autonomous_layout_service_instance.generate_layout(db, auth_context, payload)
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LayoutNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except LayoutMissingInformationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": str(exc), "missingInformation": exc.missing_items},
        )
    except LayoutValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except LayoutConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.get(
    "/layouts/project/{project_id}",
    response_model=List[AutonomousLayoutResponse],
    summary="List workspace-authorized autonomous layout runs for a project",
)
def list_project_autonomous_layouts(
    project_id: str,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return autonomous_layout_service_instance.list_layouts_for_project(db, auth_context, project_id, limit=limit)
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LayoutNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.get(
    "/layouts/{layout_id}",
    response_model=AutonomousLayoutResponse,
    summary="Retrieve an authorized autonomous layout run and optional historical revision",
)
def get_autonomous_layout(
    layout_id: str,
    revision: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return autonomous_layout_service_instance.get_layout(db, auth_context, layout_id, revision=revision)
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LayoutNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post(
    "/layouts/{layout_id}/select-alternative",
    response_model=AutonomousLayoutResponse,
    summary="Select an alternative (A/B/C) within an unapproved layout revision",
)
def select_autonomous_layout_alternative(
    layout_id: str,
    payload: SelectAlternativeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return autonomous_layout_service_instance.select_alternative(db, auth_context, layout_id, payload)
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LayoutNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except LayoutConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except LayoutValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post(
    "/layouts/{layout_id}/modify",
    response_model=AutonomousLayoutResponse,
    summary="Create a new layout revision from natural-language or parameter modifications",
)
def modify_autonomous_layout(
    layout_id: str,
    payload: ModifyAutonomousLayoutRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return autonomous_layout_service_instance.modify_layout(db, auth_context, layout_id, payload)
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LayoutNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except LayoutConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except (LayoutValidationError, LayoutMissingInformationError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post(
    "/layouts/{layout_id}/approve",
    summary="Explicitly approve a validated layout revision (requires layouts:approve & revision lock)",
)
def approve_autonomous_layout(
    layout_id: str,
    payload: ApproveAutonomousLayoutRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return autonomous_layout_service_instance.approve_layout(db, auth_context, layout_id, payload)
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LayoutNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except LayoutConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except LayoutValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post(
    "/layouts/{layout_id}/reject",
    response_model=AutonomousLayoutResponse,
    summary="Reject a candidate layout revision with audit trail",
)
def reject_autonomous_layout(
    layout_id: str,
    payload: RejectAutonomousLayoutRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_context = build_trusted_auth_context(current_user)
    try:
        return autonomous_layout_service_instance.reject_layout(db, auth_context, layout_id, payload)
    except AuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except LayoutNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except LayoutConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
