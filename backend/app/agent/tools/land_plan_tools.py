"""Authorized LangGraph tools for Phase 4 Land-Plan Intelligence."""

from __future__ import annotations

import json
import threading
from typing import Any, Dict, List, Optional
from langchain_core.tools import BaseTool, tool
from sqlalchemy.orm import Session

from app.agent.state import TrustedAuthContext
from app.core.auth import AuthorizationError
from app.schemas.land_plan import (
    CorrectionType,
    LandPlanCorrectionItem,
    LandPlanCorrectionsRequest,
)
from app.services.land_plan_service import (
    LandPlanConflictError,
    LandPlanNotFoundError,
    LandPlanValidationError,
    land_plan_service_instance,
)


def build_land_plan_tools(
    *,
    db: Session,
    auth_context: TrustedAuthContext,
    collected_artifacts: Dict[str, Any],
    db_lock: threading.RLock,
) -> List[BaseTool]:
    """Build workspace-authorized Phase 4 land-plan tools (never exposes filesystem paths)."""

    @tool
    def get_land_processing_status(job_id: str) -> str:
        """Get processing stage, progress, and error state for an uploaded land-plan job ID."""
        with db_lock:
            try:
                job = land_plan_service_instance.get_job_response(db, auth_context, job_id)
                collected_artifacts["landPlanJob"] = job.model_dump()
                return json.dumps({
                    "jobId": job.jobId,
                    "status": job.status,
                    "currentStage": job.currentStage,
                    "lastCompletedStage": job.lastCompletedStage,
                    "completedStages": job.completedStages,
                    "progressPercentage": job.progressPercentage,
                    "retryCount": job.retryCount,
                    "revision": job.revision,
                    "errorCategory": job.errorCategory,
                    "errorMessage": job.errorMessage,
                })
            except LandPlanNotFoundError as exc:
                return json.dumps({"error": "NOT_FOUND", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})

    @tool
    def get_land_extraction_results(job_id: str) -> str:
        """Retrieve structured OCR/PDF text metadata, extracted plots, and conflicts for a land-plan job ID."""
        with db_lock:
            try:
                job = land_plan_service_instance.get_job_response(db, auth_context, job_id)
                collected_artifacts["landPlanJob"] = job.model_dump()
                ext = job.extraction or {}
                meta = job.metadata or {}
                return json.dumps({
                    "jobId": job.jobId,
                    "status": job.status,
                    "revision": job.revision,
                    "ocrExecuted": ext.get("ocrExecuted"),
                    "ocrEngineAvailable": ext.get("ocrEngineAvailable"),
                    "warnings": ext.get("warnings", []),
                    "metadataSummary": {
                        "projectName": meta.get("projectName"),
                        "surveyNumbers": meta.get("surveyNumbers", []),
                        "villageLocation": meta.get("villageLocation"),
                        "totalLandArea": meta.get("totalLandArea"),
                        "measurementUnits": meta.get("measurementUnits", []),
                        "plotsCount": len(meta.get("plots") or []),
                        "plots": (meta.get("plots") or [])[:50],
                        "conflicts": meta.get("conflicts", []),
                    },
                })
            except LandPlanNotFoundError as exc:
                return json.dumps({"error": "NOT_FOUND", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})

    @tool
    def get_land_geometry_validation(job_id: str) -> str:
        """Retrieve extracted boundary geometry summary, scale status, and validation issues for a land-plan job ID."""
        with db_lock:
            try:
                job = land_plan_service_instance.get_job_response(db, auth_context, job_id)
                collected_artifacts["landPlanJob"] = job.model_dump()
                geom = job.geometry or {}
                val = job.validation or {}
                return json.dumps({
                    "jobId": job.jobId,
                    "revision": job.revision,
                    "boundary": geom.get("boundary"),
                    "scaleInfo": geom.get("scaleInfo"),
                    "validation": val,
                })
            except LandPlanNotFoundError as exc:
                return json.dumps({"error": "NOT_FOUND", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})

    @tool
    def update_land_extraction_correction(
        job_id: str,
        correction_type: str,
        target_id: Optional[str] = None,
        width: Optional[float] = None,
        length: Optional[float] = None,
        unit: Optional[str] = None,
        value: Optional[Any] = None,
        field: Optional[str] = None,
        note: Optional[str] = None,
    ) -> str:
        """
        Apply a validated correction to an extracted land-plan job (increments revision and revalidates geometry).
        Allowed correction_type values: plot_identifier, plot_dimension, plot_area, unit,
        boundary_points, metadata_field, scale, resolve_conflict, mark_incorrect.
        """
        with db_lock:
            try:
                ctype = CorrectionType(correction_type)
                req = LandPlanCorrectionsRequest(
                    corrections=[
                        LandPlanCorrectionItem(
                            correctionType=ctype,
                            targetId=target_id,
                            field=field,
                            value=value,
                            width=width,
                            length=length,
                            unit=unit,
                            note=note,
                        )
                    ]
                )
                updated = land_plan_service_instance.apply_corrections(db, auth_context, job_id, req)
                resp = land_plan_service_instance.serialize_job(db, updated)
                collected_artifacts["landPlanJob"] = resp.model_dump()
                return json.dumps({
                    "jobId": resp.jobId,
                    "revision": resp.revision,
                    "status": resp.status,
                    "validation": resp.validation,
                })
            except LandPlanNotFoundError as exc:
                return json.dumps({"error": "NOT_FOUND", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})
            except (LandPlanValidationError, LandPlanConflictError, ValueError) as exc:
                return json.dumps({"error": "VALIDATION_ERROR", "message": str(exc)})

    @tool
    def retry_land_processing(job_id: str, from_stage: Optional[str] = None) -> str:
        """Resume a failed or interrupted land-plan processing job from its last incomplete stage."""
        with db_lock:
            try:
                resumed = land_plan_service_instance.retry_job(
                    db, auth_context, job_id, from_stage=from_stage, run_sync=True
                )
                resp = land_plan_service_instance.serialize_job(db, resumed)
                collected_artifacts["landPlanJob"] = resp.model_dump()
                return json.dumps({
                    "jobId": resp.jobId,
                    "status": resp.status,
                    "retryCount": resp.retryCount,
                    "completedStages": resp.completedStages,
                    "validation": resp.validation,
                })
            except LandPlanNotFoundError as exc:
                return json.dumps({"error": "NOT_FOUND", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})
            except (LandPlanValidationError, LandPlanConflictError) as exc:
                return json.dumps({"error": "CONFLICT_OR_VALIDATION", "message": str(exc)})

    @tool
    def cancel_land_processing(job_id: str, reason: Optional[str] = None) -> str:
        """Cancel a queued, active, or awaiting-review land-plan processing job."""
        with db_lock:
            try:
                cancelled = land_plan_service_instance.cancel_job(db, auth_context, job_id, reason=reason)
                resp = land_plan_service_instance.serialize_job(db, cancelled)
                collected_artifacts["landPlanJob"] = resp.model_dump()
                return json.dumps({
                    "jobId": resp.jobId,
                    "status": resp.status,
                })
            except LandPlanNotFoundError as exc:
                return json.dumps({"error": "NOT_FOUND", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})
            except LandPlanConflictError as exc:
                return json.dumps({"error": "CONFLICT", "message": str(exc)})

    return [
        get_land_processing_status,
        get_land_extraction_results,
        get_land_geometry_validation,
        update_land_extraction_correction,
        retry_land_processing,
        cancel_land_processing,
    ]
