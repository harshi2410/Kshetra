"""
AI Copilot Endpoints for Natural-Language Project Creation, Plot Generation, and Full ERP Queries.
"""

from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.services.ai_copilot_service import ai_copilot_service_instance

router = APIRouter()


class AiCopilotChatRequest(BaseModel):
    message: str = Field(..., description="Natural language prompt or ERP question")
    pendingDraft: Optional[Dict[str, Any]] = Field(None, description="Current in-progress project draft if refining")
    autoExecute: bool = Field(False, description="If true and create intent detected, immediately create project & generate plots")
    clientContext: Optional[Dict[str, Any]] = Field(None, description="Optional live frontend CRM/plot state for unified querying")
    llmConfig: Optional[Dict[str, Any]] = Field(None, description="Optional runtime LLM override {provider, apiKey}")


class AiCopilotCreateProjectRequest(BaseModel):
    spec: Optional[Dict[str, Any]] = Field(None, description="Structured or edited project draft specification")
    prompt: Optional[str] = Field(None, description="Optional raw text to parse and execute directly")


@router.get("/status", summary="Get Kshetra AI Copilot engine status")
def get_copilot_status():
    return ai_copilot_service_instance.get_status()


@router.post("/chat", summary="Send a natural-language message to Kshetra AI Copilot")
def copilot_chat(payload: AiCopilotChatRequest, db: Session = Depends(get_db)):
    try:
        return ai_copilot_service_instance.handle_chat(
            db=db,
            message=payload.message,
            pending_draft=payload.pendingDraft,
            auto_execute=payload.autoExecute,
            client_context=payload.clientContext,
            llm_config=payload.llmConfig,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"AI Copilot failed to process request: {str(exc)}",
        )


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
