"""Pydantic schemas and validated lifecycle enums for Phase 4 Land-Plan Intelligence."""

from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class LandPlanStatus(str, Enum):
    UPLOADED = "uploaded"
    QUEUED = "queued"
    EXTRACTING_TEXT = "extracting_text"
    RUNNING_OCR = "running_ocr"
    EXTRACTING_METADATA = "extracting_metadata"
    EXTRACTING_GEOMETRY = "extracting_geometry"
    VALIDATING_GEOMETRY = "validating_geometry"
    AWAITING_REVIEW = "awaiting_review"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


PIPELINE_STAGE_ORDER: List[str] = [
    LandPlanStatus.EXTRACTING_TEXT.value,
    LandPlanStatus.RUNNING_OCR.value,
    LandPlanStatus.EXTRACTING_METADATA.value,
    LandPlanStatus.EXTRACTING_GEOMETRY.value,
    LandPlanStatus.VALIDATING_GEOMETRY.value,
]

ACTIVE_PROCESSING_STATUSES = {
    LandPlanStatus.QUEUED.value,
    LandPlanStatus.EXTRACTING_TEXT.value,
    LandPlanStatus.RUNNING_OCR.value,
    LandPlanStatus.EXTRACTING_METADATA.value,
    LandPlanStatus.EXTRACTING_GEOMETRY.value,
    LandPlanStatus.VALIDATING_GEOMETRY.value,
}


class CorrectionType(str, Enum):
    PLOT_IDENTIFIER = "plot_identifier"
    PLOT_DIMENSION = "plot_dimension"
    PLOT_AREA = "plot_area"
    UNIT = "unit"
    BOUNDARY_POINTS = "boundary_points"
    METADATA_FIELD = "metadata_field"
    SCALE = "scale"
    RESOLVE_CONFLICT = "resolve_conflict"
    MARK_INCORRECT = "mark_incorrect"


class LandPlanCorrectionItem(BaseModel):
    correctionType: CorrectionType
    targetId: Optional[str] = Field(None, description="Plot ID/number, conflict ID, or metadata field key")
    field: Optional[str] = Field(None, description="Specific field name when updating metadata or plot")
    value: Any = Field(None, description="New corrected value (e.g. dimensions, unit, points list, identifier)")
    width: Optional[float] = Field(None, gt=0)
    length: Optional[float] = Field(None, gt=0)
    unit: Optional[str] = None
    note: Optional[str] = None


class LandPlanCorrectionsRequest(BaseModel):
    expectedRevision: Optional[int] = Field(None, ge=1)
    corrections: List[LandPlanCorrectionItem] = Field(..., min_length=1)


class LandPlanRetryRequest(BaseModel):
    fromStage: Optional[str] = Field(
        None,
        description="Optional stage to restart from; defaults to resuming from the first incomplete stage.",
    )


class LandPlanCancelRequest(BaseModel):
    reason: Optional[str] = None


class LandPlanUploadInfo(BaseModel):
    uploadId: str
    workspaceId: str
    projectId: Optional[str] = None
    originalFilename: str
    fileExtension: str
    mimeType: str
    detectedFormat: str
    fileSizeBytes: int
    sha256Hash: str
    pageCount: int
    imageWidth: Optional[int] = None
    imageHeight: Optional[int] = None
    createdAt: Optional[str] = None


class LandPlanJobResponse(BaseModel):
    jobId: str
    uploadId: str
    workspaceId: str
    projectId: Optional[str] = None
    conversationId: Optional[str] = None
    status: str
    currentStage: str
    lastCompletedStage: Optional[str] = None
    completedStages: List[str] = Field(default_factory=list)
    progressPercentage: int = 0
    retryCount: int = 0
    revision: int = 1
    upload: Optional[LandPlanUploadInfo] = None
    extraction: Optional[Dict[str, Any]] = None
    metadata: Optional[Dict[str, Any]] = None
    geometry: Optional[Dict[str, Any]] = None
    validation: Optional[Dict[str, Any]] = None
    corrections: List[Dict[str, Any]] = Field(default_factory=list)
    errorCategory: Optional[str] = None
    errorMessage: Optional[str] = None
    createdAt: Optional[str] = None
    updatedAt: Optional[str] = None
    startedAt: Optional[str] = None
    completedAt: Optional[str] = None
