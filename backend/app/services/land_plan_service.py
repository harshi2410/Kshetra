"""
Phase 4 Resumable Land-Plan Processing, Authorization & Correction Service.

Manages:
- Workspace-authorized upload creation (`LandPlanUpload` + `LandPlanJob`).
- Idempotent, stage-persisted pipeline execution (`extracting_text` -> `running_ocr` ->
  `extracting_metadata` -> `extracting_geometry` -> `validating_geometry` -> `awaiting_review`).
- Resumable retry from failed/interrupted stage without repeating completed expensive stages.
- Revisioned user corrections with provenance preservation and automatic geometry revalidation.
- Startup recovery of jobs interrupted by process restarts.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional
from fastapi import UploadFile
from sqlalchemy.orm import Session

from app.agent.state import TrustedAuthContext
from app.core.auth import (
    AuthorizationError,
    get_authorized_project_ids,
    resolve_workspace_for_project_creation,
    verify_workspace_permission,
)
from app.db.session import SessionLocal
from app.engine.geometry_engine import GeometryEngine
from app.engine.land_plan_intel import (
    extract_boundary_and_geometry,
    extract_embedded_pdf_text,
    extract_land_plan_metadata,
    run_ocr_extraction,
    validate_land_plan_geometry,
)
from app.models.land_plan import LandPlanJob, LandPlanUpload
from app.schemas.land_plan import (
    ACTIVE_PROCESSING_STATUSES,
    CorrectionType,
    LandPlanCorrectionItem,
    LandPlanCorrectionsRequest,
    LandPlanJobResponse,
    LandPlanStatus,
    LandPlanUploadInfo,
    PIPELINE_STAGE_ORDER,
)
from app.services.land_plan_storage import (
    resolve_safe_land_plan_path,
    validate_and_store_land_plan,
)

logger = logging.getLogger(__name__)


class LandPlanNotFoundError(LookupError):
    pass


class LandPlanConflictError(RuntimeError):
    pass


class LandPlanValidationError(ValueError):
    pass


def _json_load(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return copy.deepcopy(default)
    try:
        return json.loads(raw)
    except Exception:
        return copy.deepcopy(default)


STAGE_PROGRESS = {
    LandPlanStatus.UPLOADED.value: 0,
    LandPlanStatus.QUEUED.value: 5,
    LandPlanStatus.EXTRACTING_TEXT.value: 20,
    LandPlanStatus.RUNNING_OCR.value: 45,
    LandPlanStatus.EXTRACTING_METADATA.value: 65,
    LandPlanStatus.EXTRACTING_GEOMETRY.value: 85,
    LandPlanStatus.VALIDATING_GEOMETRY.value: 95,
    LandPlanStatus.AWAITING_REVIEW.value: 100,
    LandPlanStatus.COMPLETED.value: 100,
}


class LandPlanService:
    """Service layer for Phase 4 Land & Boundary Intelligence."""

    def create_upload_and_job(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        upload_file: UploadFile,
        *,
        requested_workspace_id: Optional[str] = None,
        project_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        scale_hint: Optional[str] = None,
    ) -> LandPlanJob:
        workspace_id = resolve_workspace_for_project_creation(
            db,
            auth_context,
            requested_workspace_id=requested_workspace_id,
        )

        if project_id:
            # Fail-closed check: project must exist and belong to caller's authorized workspace
            get_authorized_project_ids(db, auth_context, project_id=project_id)

        stored = validate_and_store_land_plan(
            workspace_id=workspace_id,
            upload_file=upload_file,
        )

        upload_row = LandPlanUpload(
            id=stored["upload_id"],
            workspace_id=workspace_id,
            uploaded_by=auth_context.user_id,
            project_id=project_id,
            conversation_id=conversation_id,
            original_filename=stored["original_filename"],
            storage_rel_path=stored["storage_rel_path"],
            file_extension=stored["file_extension"],
            mime_type=stored["mime_type"],
            detected_format=stored["detected_format"],
            file_size_bytes=stored["file_size_bytes"],
            sha256_hash=stored["sha256_hash"],
            page_count=stored["page_count"],
            image_width=stored["image_width"],
            image_height=stored["image_height"],
        )
        db.add(upload_row)
        db.flush()

        initial_meta: Dict[str, Any] = {}
        if scale_hint and scale_hint.strip() and scale_hint.strip().lower() != "not specified":
            initial_meta["scaleHint"] = scale_hint.strip()

        job_row = LandPlanJob(
            upload_id=upload_row.id,
            workspace_id=workspace_id,
            created_by=auth_context.user_id,
            project_id=project_id,
            conversation_id=conversation_id,
            status=LandPlanStatus.QUEUED.value,
            current_stage=LandPlanStatus.QUEUED.value,
            completed_stages_json="[]",
            progress_percentage=STAGE_PROGRESS[LandPlanStatus.QUEUED.value],
            metadata_json=json.dumps(initial_meta) if initial_meta else None,
            corrections_json="[]",
        )
        db.add(job_row)
        db.commit()
        db.refresh(job_row)
        return job_row

    def _get_authorized_job(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        job_id: str,
        required_permission: str = "projects:read",
    ) -> LandPlanJob:
        job = db.query(LandPlanJob).filter(LandPlanJob.id == job_id).first()
        if not job:
            raise LandPlanNotFoundError(f"Land-plan job '{job_id}' not found.")
        verify_workspace_permission(
            db,
            auth_context,
            job.workspace_id,
            required_permission=required_permission,
        )
        return job

    def get_job_response(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        job_id: str,
    ) -> LandPlanJobResponse:
        job = self._get_authorized_job(db, auth_context, job_id, required_permission="projects:read")
        return self.serialize_job(db, job)

    def get_latest_job_for_conversation(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        conversation_id: str,
    ) -> Optional[LandPlanJob]:
        if not conversation_id:
            return None
        jobs = (
            db.query(LandPlanJob)
            .filter(
                LandPlanJob.conversation_id == conversation_id,
                LandPlanJob.created_by == auth_context.user_id,
            )
            .order_by(LandPlanJob.created_at.desc())
            .all()
        )
        for j in jobs:
            try:
                verify_workspace_permission(db, auth_context, j.workspace_id, required_permission="projects:read")
                return j
            except AuthorizationError:
                continue
        return None

    def list_jobs(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        *,
        conversation_id: Optional[str] = None,
        limit: int = 20,
    ) -> List[LandPlanJobResponse]:
        # Only return jobs in workspaces where the user holds projects:read
        from app.models.workspace import WorkspaceMember
        from app.core.auth import get_member_permissions

        memberships = (
            db.query(WorkspaceMember)
            .filter(WorkspaceMember.user_id == auth_context.user_id)
            .all()
        )
        allowed_ws = [
            m.workspace_id
            for m in memberships
            if "projects:read" in get_member_permissions(m) or "*" in get_member_permissions(m)
        ]
        if not allowed_ws:
            return []

        q = db.query(LandPlanJob).filter(LandPlanJob.workspace_id.in_(allowed_ws))
        if conversation_id:
            q = q.filter(LandPlanJob.conversation_id == conversation_id)
        rows = q.order_by(LandPlanJob.created_at.desc()).limit(min(limit, 50)).all()
        return [self.serialize_job(db, r) for r in rows]

    def serialize_job(self, db: Session, job: LandPlanJob) -> LandPlanJobResponse:
        upload = db.query(LandPlanUpload).filter(LandPlanUpload.id == job.upload_id).first()
        upload_info = None
        if upload:
            upload_info = LandPlanUploadInfo(
                uploadId=upload.id,
                workspaceId=upload.workspace_id,
                projectId=upload.project_id,
                originalFilename=upload.original_filename,
                fileExtension=upload.file_extension,
                mimeType=upload.mime_type,
                detectedFormat=upload.detected_format,
                fileSizeBytes=int(upload.file_size_bytes),
                sha256Hash=upload.sha256_hash,
                pageCount=int(upload.page_count),
                imageWidth=upload.image_width,
                imageHeight=upload.image_height,
                createdAt=upload.created_at.isoformat() if upload.created_at else None,
            )

        return LandPlanJobResponse(
            jobId=job.id,
            uploadId=job.upload_id,
            workspaceId=job.workspace_id,
            projectId=job.project_id,
            conversationId=job.conversation_id,
            status=job.status,
            currentStage=job.current_stage,
            lastCompletedStage=job.last_completed_stage,
            completedStages=_json_load(job.completed_stages_json, []),
            progressPercentage=int(job.progress_percentage or 0),
            retryCount=int(job.retry_count or 0),
            revision=int(job.revision or 1),
            upload=upload_info,
            extraction=_json_load(job.extraction_result_json, None),
            metadata=_json_load(job.metadata_json, None),
            geometry=_json_load(job.geometry_json, None),
            validation=_json_load(job.validation_json, None),
            corrections=_json_load(job.corrections_json, []),
            errorCategory=job.error_category,
            errorMessage=job.error_message,
            createdAt=job.created_at.isoformat() if job.created_at else None,
            updatedAt=job.updated_at.isoformat() if job.updated_at else None,
            startedAt=job.started_at.isoformat() if job.started_at else None,
            completedAt=job.completed_at.isoformat() if job.completed_at else None,
        )

    def run_job_pipeline(
        self,
        db: Session,
        job_id: str,
        *,
        stage_hooks: Optional[Dict[str, Callable[[], None]]] = None,
        capabilities_override: Optional[Dict[str, Any]] = None,
    ) -> LandPlanJob:
        """
        Execute all remaining stages idempotently for `job_id`.
        Stages already recorded in `completed_stages_json` are skipped so failed/interrupted
        jobs resume without repeating completed work.
        """
        job = db.query(LandPlanJob).filter(LandPlanJob.id == job_id).first()
        if not job:
            raise LandPlanNotFoundError(f"Land-plan job '{job_id}' not found.")
        if job.status == LandPlanStatus.CANCELLED.value:
            return job

        upload = db.query(LandPlanUpload).filter(LandPlanUpload.id == job.upload_id).first()
        if not upload:
            job.status = LandPlanStatus.FAILED.value
            job.error_category = "MISSING_UPLOAD"
            job.error_message = "Associated upload record could not be found."
            db.commit()
            return job

        file_path = resolve_safe_land_plan_path(upload.storage_rel_path)
        completed_stages: List[str] = _json_load(job.completed_stages_json, [])
        if not job.started_at:
            job.started_at = datetime.now(timezone.utc)
        job.error_category = None
        job.error_message = None
        db.commit()

        existing_meta = _json_load(job.metadata_json, {})
        scale_hint = existing_meta.get("scaleHint") if isinstance(existing_meta, dict) else None

        for stage_name in PIPELINE_STAGE_ORDER:
            db.refresh(job)
            if job.status == LandPlanStatus.CANCELLED.value:
                return job
            if stage_name in completed_stages:
                continue

            job.status = stage_name
            job.current_stage = stage_name
            job.progress_percentage = STAGE_PROGRESS.get(stage_name, job.progress_percentage)
            db.commit()

            try:
                if stage_hooks and stage_name in stage_hooks:
                    stage_hooks[stage_name]()

                if stage_name == LandPlanStatus.EXTRACTING_TEXT.value:
                    text_res = extract_embedded_pdf_text(file_path, upload.detected_format)
                    job.extraction_result_json = json.dumps({"textStage": text_res})

                elif stage_name == LandPlanStatus.RUNNING_OCR.value:
                    ext_data = _json_load(job.extraction_result_json, {})
                    text_stage = ext_data.get("textStage") or {}
                    ocr_res = run_ocr_extraction(
                        file_path,
                        upload.detected_format,
                        text_stage,
                        capabilities_override=capabilities_override,
                    )
                    ext_data["ocrStage"] = ocr_res
                    ext_data["allTextElements"] = ocr_res.get("allTextElements", [])
                    ext_data["warnings"] = ocr_res.get("warnings", [])
                    ext_data["ocrEngineAvailable"] = ocr_res.get("ocrEngineAvailable", False)
                    ext_data["ocrExecuted"] = ocr_res.get("ocrExecuted", False)
                    ext_data["ocrSkippedReason"] = ocr_res.get("ocrSkippedReason")
                    ext_data["supportedLanguages"] = ocr_res.get("supportedLanguages", [])
                    ext_data["marathiSupported"] = ocr_res.get("marathiSupported", False)
                    ext_data["averageConfidence"] = ocr_res.get("averageConfidence", 0.0)
                    ext_data["lowConfidence"] = ocr_res.get("lowConfidence", False)
                    job.extraction_result_json = json.dumps(ext_data)

                elif stage_name == LandPlanStatus.EXTRACTING_METADATA.value:
                    ext_data = _json_load(job.extraction_result_json, {})
                    meta_res = extract_land_plan_metadata(ext_data, scale_hint=scale_hint)
                    if scale_hint:
                        meta_res["scaleHint"] = scale_hint
                    job.metadata_json = json.dumps(meta_res)

                elif stage_name == LandPlanStatus.EXTRACTING_GEOMETRY.value:
                    ext_data = _json_load(job.extraction_result_json, {})
                    meta_data = _json_load(job.metadata_json, {})
                    geom_res = extract_boundary_and_geometry(
                        file_path,
                        upload.detected_format,
                        meta_data,
                        ext_data,
                    )
                    job.geometry_json = json.dumps(geom_res)

                elif stage_name == LandPlanStatus.VALIDATING_GEOMETRY.value:
                    meta_data = _json_load(job.metadata_json, {})
                    geom_data = _json_load(job.geometry_json, {})
                    val_res = validate_land_plan_geometry(meta_data, geom_data)
                    job.validation_json = json.dumps(val_res)

                completed_stages.append(stage_name)
                job.completed_stages_json = json.dumps(completed_stages)
                job.last_completed_stage = stage_name
                db.commit()

            except Exception as exc:
                db.rollback()
                logger.exception("Phase 4 stage '%s' failed for job %s: %s", stage_name, job_id, exc)
                failed_job = db.query(LandPlanJob).filter(LandPlanJob.id == job_id).first()
                if failed_job:
                    failed_job.status = LandPlanStatus.FAILED.value
                    failed_job.current_stage = stage_name
                    failed_job.error_category = type(exc).__name__
                    failed_job.error_message = f"Stage '{stage_name}' failed: {str(exc)}"
                    db.commit()
                    db.refresh(failed_job)
                return failed_job or job

        job.status = LandPlanStatus.AWAITING_REVIEW.value
        job.current_stage = LandPlanStatus.AWAITING_REVIEW.value
        job.progress_percentage = 100
        db.commit()
        db.refresh(job)
        return job

    def retry_job(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        job_id: str,
        *,
        from_stage: Optional[str] = None,
        run_sync: bool = False,
        stage_hooks: Optional[Dict[str, Callable[[], None]]] = None,
    ) -> LandPlanJob:
        job = self._get_authorized_job(db, auth_context, job_id, required_permission="projects:create")
        if job.status == LandPlanStatus.CANCELLED.value:
            raise LandPlanConflictError("Cancelled land-plan jobs cannot be resumed.")

        completed_stages: List[str] = _json_load(job.completed_stages_json, [])
        if from_stage:
            if from_stage not in PIPELINE_STAGE_ORDER:
                raise LandPlanValidationError(f"Invalid stage '{from_stage}'.")
            cut_idx = PIPELINE_STAGE_ORDER.index(from_stage)
            completed_stages = [s for s in completed_stages if s in PIPELINE_STAGE_ORDER[:cut_idx]]
            job.completed_stages_json = json.dumps(completed_stages)
            job.last_completed_stage = completed_stages[-1] if completed_stages else None

        job.retry_count = int(job.retry_count or 0) + 1
        job.status = LandPlanStatus.QUEUED.value
        job.error_category = None
        job.error_message = None
        db.commit()
        db.refresh(job)

        if run_sync:
            return self.run_job_pipeline(db, job.id, stage_hooks=stage_hooks)
        return job

    def cancel_job(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        job_id: str,
        reason: Optional[str] = None,
    ) -> LandPlanJob:
        job = self._get_authorized_job(db, auth_context, job_id, required_permission="projects:create")
        if job.status == LandPlanStatus.COMPLETED.value:
            raise LandPlanConflictError("Completed jobs cannot be cancelled.")
        job.status = LandPlanStatus.CANCELLED.value
        job.current_stage = LandPlanStatus.CANCELLED.value
        if reason:
            job.error_category = "USER_CANCELLED"
            job.error_message = reason.strip()[:300]
        db.commit()
        db.refresh(job)
        return job

    def complete_job(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        job_id: str,
    ) -> LandPlanJob:
        job = self._get_authorized_job(db, auth_context, job_id, required_permission="projects:create")
        if job.status == LandPlanStatus.CANCELLED.value:
            raise LandPlanConflictError("Cancelled jobs cannot be completed.")

        validation = _json_load(job.validation_json, {})
        if validation.get("blocksAcceptance"):
            raise LandPlanValidationError(
                "Cannot complete review while blocking geometry validation errors exist. Please correct them first."
            )

        job.status = LandPlanStatus.COMPLETED.value
        job.current_stage = LandPlanStatus.COMPLETED.value
        job.progress_percentage = 100
        job.completed_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(job)
        return job

    def apply_corrections(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        job_id: str,
        request: LandPlanCorrectionsRequest,
    ) -> LandPlanJob:
        """
        Validate and persist user corrections with full audit trail, revision increment,
        immutable raw OCR preservation, and immediate geometry revalidation.
        """
        job = self._get_authorized_job(db, auth_context, job_id, required_permission="projects:create")
        if job.status == LandPlanStatus.CANCELLED.value:
            raise LandPlanConflictError("Cannot modify a cancelled land-plan job.")
        if request.expectedRevision is not None and int(job.revision) != int(request.expectedRevision):
            raise LandPlanConflictError(
                f"Revision mismatch: expected v{request.expectedRevision}, current is v{job.revision}."
            )

        metadata = _json_load(job.metadata_json, {"plots": [], "conflicts": []})
        geometry = _json_load(job.geometry_json, {"boundary": {"polygon": []}, "scaleInfo": {}})
        corrections_log: List[Dict[str, Any]] = _json_load(job.corrections_json, [])

        next_revision = int(job.revision or 1) + 1
        now_iso = datetime.now(timezone.utc).isoformat()
        plots: List[Dict[str, Any]] = metadata.setdefault("plots", [])

        for item in request.corrections:
            original_val: Any = None
            corrected_val: Any = None
            field_name = item.field or item.correctionType.value

            if item.correctionType == CorrectionType.PLOT_IDENTIFIER:
                target_plot = _find_plot(plots, item.targetId)
                if not target_plot:
                    raise LandPlanValidationError(f"Target plot '{item.targetId}' not found.")
                new_num = str(item.value or "").strip()
                if not new_num:
                    raise LandPlanValidationError("New plot identifier cannot be empty.")
                if any(
                    str(p.get("plotNumber", "")).upper() == new_num.upper() and p is not target_plot
                    for p in plots
                ):
                    raise LandPlanValidationError(f"Duplicate plot identifier '{new_num}'.")
                original_val = target_plot.get("plotNumber")
                target_plot["plotNumber"] = new_num
                target_plot["label"] = f"Plot {new_num}"
                target_plot["source"] = "user_corrected"
                target_plot["validationStatus"] = "user_corrected"
                corrected_val = new_num

            elif item.correctionType == CorrectionType.PLOT_DIMENSION:
                target_plot = _find_plot(plots, item.targetId)
                if not target_plot:
                    raise LandPlanValidationError(f"Target plot '{item.targetId}' not found.")
                w = item.width
                l = item.length
                if (w is None or l is None) and isinstance(item.value, dict):
                    w = item.value.get("width", w)
                    l = item.value.get("length", l)
                if w is None or l is None or float(w) <= 0 or float(l) <= 0:
                    raise LandPlanValidationError("Plot width and length must be positive numbers.")
                u = (item.unit or target_plot.get("unit") or "ft").strip().lower()
                if u in {"feet", "foot"}:
                    u = "ft"
                elif u in {"meters", "meter", "mtr"}:
                    u = "m"
                original_val = {
                    "width": target_plot.get("width"),
                    "length": target_plot.get("length"),
                    "unit": target_plot.get("unit"),
                    "area": target_plot.get("area"),
                }
                target_plot["width"] = round(float(w), 2)
                target_plot["length"] = round(float(l), 2)
                target_plot["unit"] = u
                target_plot["area"] = round(float(w) * float(l), 2)
                target_plot["areaUnit"] = f"sq{u}" if u in {"ft", "m"} else target_plot.get("areaUnit")
                target_plot["source"] = "user_corrected"
                target_plot["validationStatus"] = "user_corrected"
                corrected_val = {
                    "width": target_plot["width"],
                    "length": target_plot["length"],
                    "unit": u,
                    "area": target_plot["area"],
                }

            elif item.correctionType == CorrectionType.PLOT_AREA:
                target_plot = _find_plot(plots, item.targetId)
                if not target_plot:
                    raise LandPlanValidationError(f"Target plot '{item.targetId}' not found.")
                area_num = float(item.value)
                if area_num <= 0:
                    raise LandPlanValidationError("Plot area must be positive.")
                original_val = {"area": target_plot.get("area"), "areaUnit": target_plot.get("areaUnit")}
                target_plot["area"] = round(area_num, 2)
                if item.unit:
                    target_plot["areaUnit"] = item.unit.strip().lower()
                target_plot["source"] = "user_corrected"
                target_plot["validationStatus"] = "user_corrected"
                corrected_val = {"area": target_plot["area"], "areaUnit": target_plot.get("areaUnit")}

            elif item.correctionType == CorrectionType.UNIT:
                new_unit = (item.unit or str(item.value or "")).strip().lower()
                if new_unit in {"feet", "foot"}:
                    new_unit = "ft"
                elif new_unit in {"meters", "meter", "mtr"}:
                    new_unit = "m"
                if new_unit not in {"ft", "m", "sqft", "sqm", "acres", "guntha", "hectares"}:
                    raise LandPlanValidationError(f"Unsupported measurement unit '{new_unit}'.")
                if item.targetId:
                    target_plot = _find_plot(plots, item.targetId)
                    if not target_plot:
                        raise LandPlanValidationError(f"Target plot '{item.targetId}' not found.")
                    original_val = target_plot.get("unit")
                    target_plot["unit"] = new_unit
                    target_plot["source"] = "user_corrected"
                    corrected_val = new_unit
                else:
                    original_val = metadata.get("measurementUnits", [])
                    for p in plots:
                        if not p.get("isIncorrect"):
                            p["unit"] = new_unit
                            p["source"] = "user_corrected"
                    metadata["measurementUnits"] = [new_unit]
                    corrected_val = [new_unit]

            elif item.correctionType == CorrectionType.BOUNDARY_POINTS:
                pts = item.value
                if not isinstance(pts, list) or len(pts) < 3:
                    raise LandPlanValidationError("Boundary points must be a list of at least 3 [x, y] coordinates.")
                parsed_pts: List[List[float]] = []
                for pt in pts:
                    if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                        raise LandPlanValidationError("Each boundary point must be [x, y].")
                    x, y = float(pt[0]), float(pt[1])
                    parsed_pts.append([round(x, 2), round(y, 2)])
                if parsed_pts[0] != parsed_pts[-1]:
                    parsed_pts.append(parsed_pts[0])
                boundary_obj = geometry.setdefault("boundary", {})
                original_val = boundary_obj.get("polygon", [])
                geo_stats = GeometryEngine.analyze_polygon(parsed_pts)
                boundary_obj["polygon"] = parsed_pts
                boundary_obj["vertexCount"] = len(parsed_pts) - 1
                boundary_obj["isClosed"] = True
                boundary_obj["drawingArea"] = geo_stats.get("area", 0.0)
                boundary_obj["drawingPerimeter"] = geo_stats.get("perimeter", 0.0)
                boundary_obj["source"] = "user_corrected"
                boundary_obj["userCorrected"] = True
                corrected_val = parsed_pts

            elif item.correctionType == CorrectionType.SCALE:
                scale_text = str(item.value or "").strip()
                if not scale_text:
                    raise LandPlanValidationError("Scale value cannot be empty (e.g. '1:500').")
                scale_obj = geometry.setdefault("scaleInfo", {})
                original_val = copy.deepcopy(scale_obj)
                scale_obj["detected"] = True
                scale_obj["scaleText"] = scale_text
                scale_obj["status"] = "verified"
                scale_obj["source"] = "user_corrected"
                scale_obj["note"] = f"Scale verified by user ({scale_text})."
                coord_spaces = geometry.setdefault("coordinateSpaces", {})
                rw = coord_spaces.setdefault("realWorldMeasurements", {})
                rw["verified"] = True
                corrected_val = scale_obj

            elif item.correctionType == CorrectionType.METADATA_FIELD:
                key = item.field or item.targetId
                if key not in {"projectName", "villageLocation", "surveyNumbers", "totalLandArea"}:
                    raise LandPlanValidationError(f"Unsupported metadata field '{key}'.")
                original_val = metadata.get(key)
                if key == "surveyNumbers":
                    vals = item.value if isinstance(item.value, list) else [v.strip() for v in str(item.value or "").split(",") if v.strip()]
                    metadata[key] = [
                        {
                            "value": v,
                            "unit": None,
                            "pageNumber": 1,
                            "originalText": v,
                            "boundingBox": None,
                            "extractionMethod": "user_correction",
                            "sourceType": "user_correction",
                            "confidence": 1.0,
                            "validationStatus": "user_corrected",
                            "source": "user_corrected",
                        }
                        for v in vals
                    ]
                else:
                    metadata[key] = {
                        "value": item.value,
                        "unit": item.unit,
                        "pageNumber": 1,
                        "originalText": str(item.value),
                        "boundingBox": None,
                        "extractionMethod": "user_correction",
                        "sourceType": "user_correction",
                        "confidence": 1.0,
                        "validationStatus": "user_corrected",
                        "source": "user_corrected",
                    }
                corrected_val = metadata[key]

            elif item.correctionType == CorrectionType.RESOLVE_CONFLICT:
                conflicts = metadata.get("conflicts") or []
                target_conf = next((c for c in conflicts if c.get("conflictId") == item.targetId), None)
                if not target_conf:
                    raise LandPlanValidationError(f"Conflict '{item.targetId}' not found.")
                original_val = copy.deepcopy(target_conf)
                target_conf["resolved"] = True
                target_conf["resolvedValue"] = item.value
                target_conf["resolvedBy"] = auth_context.user_id
                target_conf["resolvedAt"] = now_iso
                corrected_val = item.value

            elif item.correctionType == CorrectionType.MARK_INCORRECT:
                target_plot = _find_plot(plots, item.targetId)
                if not target_plot:
                    raise LandPlanValidationError(f"Target plot '{item.targetId}' not found.")
                original_val = target_plot.get("isIncorrect", False)
                target_plot["isIncorrect"] = True
                target_plot["source"] = "user_corrected"
                target_plot["validationStatus"] = "marked_incorrect"
                corrected_val = True

            corrections_log.append({
                "revision": next_revision,
                "userId": auth_context.user_id,
                "timestamp": now_iso,
                "correctionType": item.correctionType.value,
                "targetId": item.targetId,
                "field": field_name,
                "originalValue": original_val,
                "correctedValue": corrected_val,
                "note": item.note,
            })

        # Revalidate geometry after applying corrections
        revalidated = validate_land_plan_geometry(metadata, geometry)

        job.metadata_json = json.dumps(metadata)
        job.geometry_json = json.dumps(geometry)
        job.validation_json = json.dumps(revalidated)
        job.corrections_json = json.dumps(corrections_log)
        job.revision = next_revision
        if job.status in {LandPlanStatus.COMPLETED.value, LandPlanStatus.AWAITING_REVIEW.value}:
            job.status = LandPlanStatus.AWAITING_REVIEW.value
            job.current_stage = LandPlanStatus.AWAITING_REVIEW.value
        db.commit()
        db.refresh(job)
        return job


def _find_plot(plots: List[Dict[str, Any]], target_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not target_id:
        return None
    norm = re.sub(r"^(?:PLOT|P)[-\s#]*", "", str(target_id).strip(), flags=re.I).upper()
    for p in plots:
        p_id = str(p.get("plotId") or "").upper()
        p_num = str(p.get("plotNumber") or "").upper()
        if p_id == str(target_id).strip().upper() or p_num == norm or p_num == str(target_id).strip().upper():
            return p
    return None


def parse_natural_language_correction(message: str) -> Optional[List[LandPlanCorrectionItem]]:
    """
    Parse structured user corrections from natural language in ASK AI drawer,
    e.g. 'Plot 12 should be 30 by 50 feet, not 30 by 60' or 'Scale is 1:500'.
    """
    text = (message or "").strip()
    if not text:
        return None

    # Pattern 1: Plot X dimension change: "Plot 12 should be 30 by 50 feet"
    m_dim = re.search(
        r"\b(?:plot\s*(?:no\.?|#)?\s*|p\s*[-#]?\s*)(\d+[a-z]?)\b.*?"
        r"(?:should\s+be|is|to|update\s+to|change\s+to|set\s+to|=|:)\s*"
        r"(\d+(?:\.\d+)?)\s*(?:x|×|\*|by)\s*(\d+(?:\.\d+)?)\s*(feet|foot|ft|meters?|mtr|m)?",
        text,
        re.I,
    )
    if m_dim:
        plot_num = m_dim.group(1)
        w = float(m_dim.group(2))
        l = float(m_dim.group(3))
        u_raw = (m_dim.group(4) or "ft").lower()
        u = "m" if u_raw.startswith("m") else "ft"
        return [
            LandPlanCorrectionItem(
                correctionType=CorrectionType.PLOT_DIMENSION,
                targetId=plot_num,
                width=w,
                length=l,
                unit=u,
                note=text[:200],
            )
        ]

    # Pattern 2: Scale confirmation: "Scale is 1:500"
    m_scale = re.search(r"\bscale\s*(?:is|=|:|should\s+be)\s*(1\s*[:/]\s*\d+|[^\s,;]{2,25})", text, re.I)
    if m_scale:
        return [
            LandPlanCorrectionItem(
                correctionType=CorrectionType.SCALE,
                targetId="scaleInfo",
                value=m_scale.group(1).strip(),
                note=text[:200],
            )
        ]

    # Pattern 3: Unit change: "Set unit to feet"
    m_unit = re.search(r"\b(?:set|change|use)\s+unit\s+(?:to|as)\s+(feet|foot|ft|meters?|mtr|m)\b", text, re.I)
    if m_unit:
        return [
            LandPlanCorrectionItem(
                correctionType=CorrectionType.UNIT,
                unit=m_unit.group(1).lower(),
                note=text[:200],
            )
        ]

    return None


def execute_land_plan_background_job(job_id: str) -> None:
    """BackgroundTasks worker with isolated SessionLocal."""
    db = SessionLocal()
    try:
        land_plan_service_instance.run_job_pipeline(db, job_id)
    finally:
        db.close()


def recover_interrupted_land_plan_jobs() -> int:
    """
    On backend startup, transition any in-flight jobs left active by a previous
    server crash/restart into 'failed' (PROCESS_INTERRUPTED) so users can resume them
    from the last completed stage without re-running completed stages.
    """
    db = SessionLocal()
    try:
        stale_jobs = (
            db.query(LandPlanJob)
            .filter(LandPlanJob.status.in_(list(ACTIVE_PROCESSING_STATUSES)))
            .all()
        )
        for j in stale_jobs:
            j.status = LandPlanStatus.FAILED.value
            j.error_category = "PROCESS_INTERRUPTED"
            j.error_message = (
                "Processing was interrupted by a backend restart. "
                "Click Retry / Resume to continue from the last completed stage."
            )
        if stale_jobs:
            db.commit()
            logger.warning("Recovered %d interrupted Phase 4 land-plan job(s) on startup.", len(stale_jobs))
        return len(stale_jobs)
    except Exception as exc:
        db.rollback()
        logger.warning("Could not check interrupted land-plan jobs on startup: %s", exc)
        return 0
    finally:
        db.close()


land_plan_service_instance = LandPlanService()
