"""Typed Pydantic schemas for Phase 5 Autonomous Layout Generation, Validation, Revisions, and Approval."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class LayoutLifecycleStatus(str, Enum):
    GENERATING = "generating"
    GENERATED = "generated"
    VALIDATION_FAILED = "validation_failed"
    NEEDS_REVIEW = "needs_review"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"
    FAILED = "failed"


class ValidationOutcome(str, Enum):
    VALID = "valid"
    VALID_WITH_WARNINGS = "valid_with_warnings"
    INVALID = "invalid"
    NEEDS_USER_REVIEW = "needs_user_review"


class ConstraintSource(str, Enum):
    USER_REQUIREMENT = "user_requirement"
    VERIFIED_REGULATORY_NORM = "verified_regulatory_norm"
    PROJECT_BASELINE = "project_baseline"
    UNSPECIFIED = "unspecified"


class PlanningConstraintItem(BaseModel):
    key: str
    label: str
    value: Optional[Any] = None
    unit: Optional[str] = None
    source: ConstraintSource
    applicability: str = Field(default="applicable")  # applicable | conditional | unspecified | overridden
    mandatory: bool = False
    regulatoryCitation: Optional[str] = None
    notes: Optional[str] = None


class StructuredPlanningConstraints(BaseModel):
    jurisdictionId: Optional[str] = None
    jurisdictionKnown: bool = False
    authorityName: Optional[str] = None
    applicableRegulation: Optional[str] = None
    landUse: str = "RESIDENTIAL"
    isCongested: bool = False
    regulatoryComplianceClaimable: bool = False
    complianceBasisNote: str = ""
    constraints: List[PlanningConstraintItem] = Field(default_factory=list)
    missingInputs: List[str] = Field(default_factory=list)
    contradictions: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class LayoutUserRequirements(BaseModel):
    targetPlotSqft: Optional[float] = Field(None, gt=0)
    targetPlotCount: Optional[int] = Field(None, ge=1, le=500)
    roadWidthFt: Optional[float] = Field(None, gt=0)
    internalRoadWidthFt: Optional[float] = Field(None, gt=0)
    openSpacePercentage: Optional[float] = Field(None, ge=0, le=60)
    amenitySpacePercentage: Optional[float] = Field(None, ge=0, le=30)
    setbackFt: Optional[float] = Field(None, ge=0, le=100)
    uniformPlots: bool = False
    jurisdictionId: Optional[str] = None
    landUse: Optional[str] = None
    isCongested: Optional[bool] = None
    preferredAlternativeFocus: Optional[str] = None  # plot_count | open_space | wide_roads | uniform
    allowUserOverrideOfNorms: bool = False


class LayoutInputIR(BaseModel):
    projectId: str
    projectName: str
    workspaceId: str
    sourceLandPlanJobId: Optional[str] = None
    sourceBoundaryRevision: Optional[int] = None
    boundaryFingerprint: str
    coordinateReferenceSystem: str = "LOCAL_CARTESIAN_FT"
    measurementUnits: str = "ft"
    boundaryPolygon: List[List[float]] = Field(default_factory=list)
    satelliteCoords: Optional[List[List[float]]] = None
    boundarySource: str = "unknown"
    scaleVerified: bool = False
    scaleText: Optional[str] = None
    landAreaSqft: float = 0.0
    landAreaSqm: float = 0.0
    lengthFt: float = 0.0
    breadthFt: float = 0.0
    entryPoints: List[Dict[str, Any]] = Field(default_factory=list)
    userRequirements: LayoutUserRequirements = Field(default_factory=LayoutUserRequirements)


class GenerateAutonomousLayoutRequest(BaseModel):
    projectId: Optional[str] = None
    projectIdentifier: Optional[str] = None
    conversationId: Optional[str] = None
    landPlanJobId: Optional[str] = None
    prompt: Optional[str] = None
    requirements: Optional[LayoutUserRequirements] = None


class ModifyAutonomousLayoutRequest(BaseModel):
    prompt: Optional[str] = None
    expectedRevision: Optional[int] = Field(None, ge=1)
    baseAlternativeId: Optional[str] = None
    requirements: Optional[LayoutUserRequirements] = None


class SelectAlternativeRequest(BaseModel):
    alternativeId: str = Field(..., min_length=1)
    revision: Optional[int] = Field(None, ge=1)


class ApproveAutonomousLayoutRequest(BaseModel):
    revision: int = Field(..., ge=1)
    alternativeId: str = Field(..., min_length=1)
    confirm: bool = Field(..., description="Must be explicitly true to approve layout.")
    idempotencyKey: Optional[str] = None
    syncPlotsToInventory: bool = Field(
        False,
        description="When explicitly true, materializes approved plot geometries as AVAILABLE records in project_plots.",
    )


class RejectAutonomousLayoutRequest(BaseModel):
    revision: int = Field(..., ge=1)
    reason: Optional[str] = None


class LayoutRevisionSummary(BaseModel):
    revisionNumber: int
    parentRevision: Optional[int] = None
    status: str
    changeSummary: Optional[str] = None
    userPrompt: Optional[str] = None
    selectedAlternativeId: Optional[str] = None
    createdAt: Optional[str] = None


class AutonomousLayoutResponse(BaseModel):
    layoutId: str
    generationId: str
    projectId: str
    projectName: Optional[str] = None
    workspaceId: str
    conversationId: Optional[str] = None
    sourceLandPlanJobId: Optional[str] = None
    sourceBoundaryRevision: Optional[int] = None
    boundaryFingerprint: Optional[str] = None
    status: str
    revision: int
    selectedAlternativeId: Optional[str] = None
    approvedRevision: Optional[int] = None
    approvedAlternativeId: Optional[str] = None
    approvedAt: Optional[str] = None
    createdAt: Optional[str] = None
    updatedAt: Optional[str] = None
    changeSummary: Optional[str] = None
    inputIR: Dict[str, Any] = Field(default_factory=dict)
    constraints: Dict[str, Any] = Field(default_factory=dict)
    alternatives: List[Dict[str, Any]] = Field(default_factory=list)
    comparison: Dict[str, Any] = Field(default_factory=dict)
    validationSummary: Dict[str, Any] = Field(default_factory=dict)
    warnings: List[str] = Field(default_factory=list)
    missingInformation: List[str] = Field(default_factory=list)
    provenance: Dict[str, Any] = Field(default_factory=dict)
    revisions: List[LayoutRevisionSummary] = Field(default_factory=list)
