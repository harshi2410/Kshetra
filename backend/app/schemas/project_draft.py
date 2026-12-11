"""Typed Pydantic schemas for Kshetra Phase 3 AI Project Drafts & Explicit Confirmation."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class DraftStatus(str, Enum):
    COLLECTING_INFORMATION = "collecting_information"
    NEEDS_CLARIFICATION = "needs_clarification"
    READY_FOR_REVIEW = "ready_for_review"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    CREATING = "creating"
    CREATED = "created"
    CANCELLED = "cancelled"
    FAILED = "failed"


class ProjectTypeEnum(str, Enum):
    RESIDENTIAL = "Residential"
    COMMERCIAL = "Commercial"
    MIXED_USE = "Mixed Use"
    INDUSTRIAL = "Industrial"
    FARM_PLOTS = "Farm Plots"


class AreaUnitEnum(str, Enum):
    ACRES = "Acres"
    GUNTA = "Gunta"
    HECTARES = "Hectares"
    SQ_FT = "Sq. Ft."


REQUIRED_PROJECT_FIELDS: List[str] = [
    "name",
    "developer",
    "type",
    "landClassification",
    "cityVillage",
    "taluka",
    "district",
    "state",
    "pincode",
    "surveyNumbers",
    "grossArea",
    "areaUnit",
]

OPTIONAL_PROJECT_FIELDS: List[str] = [
    "description",
    "approvingAuthority",
    "reraNo",
    "baseRatePerSqFt",
    "priceMin",
    "priceMax",
    "startDate",
    "expectedCompletion",
    "latitude",
    "longitude",
    "status",
]

FIELD_LABELS: Dict[str, str] = {
    "name": "Project Name",
    "developer": "Developer / Builder Entity",
    "type": "Project Type (Residential, Commercial, Mixed Use, Industrial, Farm Plots)",
    "landClassification": "Land Classification",
    "cityVillage": "City / Village / Locality",
    "taluka": "Taluka",
    "district": "District",
    "state": "State",
    "pincode": "6-digit PIN Code",
    "surveyNumbers": "Survey / Gut / Khasra Numbers",
    "grossArea": "Gross Land Area",
    "areaUnit": "Area Unit (Acres, Gunta, Hectares, Sq. Ft.)",
    "description": "Description",
    "approvingAuthority": "Approving Authority",
    "reraNo": "RERA Registration Number",
    "baseRatePerSqFt": "Base Rate per Sq. Ft. (INR)",
    "priceMin": "Minimum Plot Price (INR)",
    "priceMax": "Maximum Plot Price (INR)",
    "startDate": "Launch / Start Date (YYYY-MM-DD)",
    "expectedCompletion": "Expected Completion Date (YYYY-MM-DD)",
    "latitude": "Latitude",
    "longitude": "Longitude",
    "status": "Initial Project Status",
}


class ProjectExtractionPayload(BaseModel):
    """Structured extraction contract for LLM structured output (strictly optional — never invent missing fields)."""

    intent: Literal["create_or_update", "correction", "cancel"] = "create_or_update"
    name: Optional[str] = None
    developer: Optional[str] = None
    type: Optional[str] = None
    landClassification: Optional[str] = None
    description: Optional[str] = None
    state: Optional[str] = None
    district: Optional[str] = None
    taluka: Optional[str] = None
    cityVillage: Optional[str] = None
    pincode: Optional[str] = None
    surveyNumbers: Optional[List[str]] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    approvingAuthority: Optional[str] = None
    reraNo: Optional[str] = None
    grossArea: Optional[float] = None
    areaUnit: Optional[str] = None
    baseRatePerSqFt: Optional[float] = None
    priceMin: Optional[float] = None
    priceMax: Optional[float] = None
    startDate: Optional[str] = None
    expectedCompletion: Optional[str] = None
    mentionedPlotCount: Optional[int] = Field(
        default=None,
        description="Plot count mentioned by user (advisory only; Kshetra generates plots after project creation).",
    )
    isCorrection: bool = False
    contradictions: List[str] = Field(default_factory=list)


class ProjectDraftResponse(BaseModel):
    draft_id: str
    conversation_id: str
    workspace_id: str
    draft_version: int
    status: DraftStatus
    fields: Dict[str, Any] = Field(default_factory=dict)
    required_fields: List[str] = Field(default_factory=lambda: list(REQUIRED_PROJECT_FIELDS))
    optional_fields: List[str] = Field(default_factory=lambda: list(OPTIONAL_PROJECT_FIELDS))
    field_labels: Dict[str, str] = Field(default_factory=lambda: dict(FIELD_LABELS))
    missing_fields: List[str] = Field(default_factory=list)
    validation_errors: Dict[str, str] = Field(default_factory=dict)
    warnings: List[str] = Field(default_factory=list)
    corrections: List[Dict[str, Any]] = Field(default_factory=list)
    can_confirm: bool = False
    confirmation_required: bool = True
    confirmed_version: Optional[int] = None
    created_project_id: Optional[str] = None
    created_project: Optional[Dict[str, Any]] = None
    last_error: Optional[str] = None
    updated_at: Optional[str] = None


class StartProjectDraftRequest(BaseModel):
    prompt: Optional[str] = Field(None, description="Natural-language project description")
    fields: Optional[Dict[str, Any]] = Field(None, description="Optional structured initial fields")
    conversationId: Optional[str] = Field(None, description="Conversation ID to bind the draft to")
    workspaceId: Optional[str] = Field(None, description="Optional target workspace ID (verified against membership)")


class UpdateProjectDraftRequest(BaseModel):
    draftVersion: Optional[int] = Field(None, description="Expected current draft version for optimistic locking")
    fields: Dict[str, Any] = Field(..., description="Updated draft field values")


class ConfirmProjectDraftRequest(BaseModel):
    draftVersion: int = Field(..., ge=1, description="Exact draft version being explicitly confirmed")
    confirm: bool = Field(..., description="Explicit user confirmation flag; must be True")
    idempotencyKey: Optional[str] = Field(None, max_length=128, description="Optional client idempotency key")


class CancelProjectDraftRequest(BaseModel):
    reason: Optional[str] = Field(None, max_length=300)
