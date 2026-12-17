"""
Phase 5 Autonomous Layout Generation, Revision & Human-Approval Service.

Responsibilities:
- Connects workspace-authorized Projects + Phase 4 Land-Plan Jobs + Planning Norms +
  Deterministic Layout Engine into a traceable, stage-bounded pipeline.
- Persists immutable layout revisions (`AutonomousLayoutRun` + `AutonomousLayoutRevision`).
- Supports natural-language layout modifications creating new revisions without
  silently overwriting previously approved revisions.
- Enforces strict human-in-the-loop approval gates (`layouts:approve` RBAC, revision lock,
  boundary fingerprint & source-revision check, fresh geometry revalidation, CAS atomic
  duplicate-approval prevention, and `ApprovalAuditRecord` persistence).
"""

from __future__ import annotations

import copy
import json
import logging
import math
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.agent.state import TrustedAuthContext
from app.core.auth import (
    AuthorizationError,
    get_authorized_project_ids,
    verify_workspace_permission,
)
from app.core.observability import log_agent_event, timed_stage
from app.engine.autonomous_layout_pipeline import (
    SQFT_TO_SQM,
    _polygon_from_pts,
    apply_nl_modification_to_requirements,
    build_alternatives_comparison,
    build_structured_planning_constraints,
    compute_boundary_fingerprint,
    generate_layout_alternatives,
    parse_layout_requirements_nl,
    validate_generated_layout_geometry,
)
from app.engine.layout_generator.amenity_placer import AmenityZone
from app.engine.layout_generator.land_parser import Point
from app.engine.layout_generator.plot_subdivider import GeneratedPlot
from app.engine.layout_generator.road_network_generator import RoadNetwork, RoadSegment
from app.engine.nlp_land_parser import SQFT_PER_ACRE, SQFT_PER_GUNTA, SQFT_PER_HECTARE, SQFT_PER_SQM
from app.models.autonomous_layout import (
    ApprovalAuditRecord,
    AutonomousLayoutRevision,
    AutonomousLayoutRun,
)
from app.models.land_plan import LandPlanJob
from app.models.project import Project, ProjectPlot
from app.schemas.autonomous_layout import (
    ApproveAutonomousLayoutRequest,
    AutonomousLayoutResponse,
    GenerateAutonomousLayoutRequest,
    LayoutInputIR,
    LayoutLifecycleStatus,
    LayoutRevisionSummary,
    LayoutUserRequirements,
    ModifyAutonomousLayoutRequest,
    RejectAutonomousLayoutRequest,
    SelectAlternativeRequest,
    StructuredPlanningConstraints,
)
from app.services.json_store_service import json_store_instance
from app.services.project_crud_service import invalidate_projects_cache, project_crud_service_instance

logger = logging.getLogger(__name__)


class LayoutNotFoundError(LookupError):
    pass


class LayoutConflictError(RuntimeError):
    pass


class LayoutValidationError(ValueError):
    pass


class LayoutMissingInformationError(ValueError):
    def __init__(self, message: str, missing_items: Optional[List[str]] = None):
        super().__init__(message)
        self.missing_items = missing_items or []


def _json_load(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return copy.deepcopy(default)
    try:
        return json.loads(raw)
    except Exception:
        return copy.deepcopy(default)


def _area_to_sqft(val: Any, unit: Optional[str]) -> Optional[float]:
    if val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return None
    u = (unit or "sqft").strip().lower().replace(".", "")
    if "acre" in u or u == "ac":
        return num * SQFT_PER_ACRE
    if "gunt" in u:
        return num * SQFT_PER_GUNTA
    if "hect" in u or u == "ha":
        return num * SQFT_PER_HECTARE
    if "sqm" in u or "m2" in u or "meter" in u or u == "sq m":
        return num * SQFT_PER_SQM
    return num


def _scale_polygon_to_area(polygon: List[List[float]], target_sqft: float) -> List[List[float]]:
    """Uniformly scale a valid drawing polygon around its origin/centroid so area == target_sqft."""
    poly, _ = _polygon_from_pts(polygon)
    if poly is None or poly.area <= 0 or target_sqft <= 0:
        return polygon
    factor = math.sqrt(target_sqft / float(poly.area))
    minx, miny, _, _ = poly.bounds
    scaled = [
        [round((float(pt[0]) - minx) * factor, 2), round((float(pt[1]) - miny) * factor, 2)]
        for pt in polygon
    ]
    if scaled and scaled[0] != scaled[-1]:
        scaled.append(scaled[0])
    return scaled


def _reconstruct_objects_from_alternative(
    alt: Dict[str, Any],
) -> Tuple[List[List[float]], List[GeneratedPlot], RoadNetwork, List[AmenityZone]]:
    b_raw = (alt.get("boundaryGeometry") or {}).get("polygon") or []
    b_pts = [[float(p["x"]), float(p["y"])] for p in b_raw]
    if b_pts and b_pts[0] != b_pts[-1]:
        b_pts.append(b_pts[0])

    plots: List[GeneratedPlot] = []
    for p in alt.get("plotGeometries") or []:
        pts = [Point(float(pt["x"]), float(pt["y"])) for pt in (p.get("polygon") or [])]
        plots.append(
            GeneratedPlot(
                plot_id=str(p.get("plotId") or ""),
                plot_number=str(p.get("plotNumber") or ""),
                polygon=pts,
                area_sqft=float(p.get("areaSqft") or 0.0),
                width_ft=float(p.get("widthFt") or 0.0),
                depth_ft=float(p.get("depthFt") or 0.0),
                facing=str(p.get("facing") or "NORTH"),
                road_name=str(p.get("roadName") or ""),
                is_corner=bool(p.get("isCorner", False)),
                status=str(p.get("status") or "AVAILABLE"),
                estimated_price=float(p.get("estimatedPrice") or 0.0),
            )
        )

    roads: List[RoadSegment] = []
    for r in alt.get("roadGeometries") or []:
        pts = [Point(float(pt["x"]), float(pt["y"])) for pt in (r.get("polygon") or [])]
        st = r.get("start") or {"x": 0.0, "y": 0.0}
        en = r.get("end") or {"x": 0.0, "y": 0.0}
        roads.append(
            RoadSegment(
                road_id=str(r.get("roadId") or ""),
                name=str(r.get("name") or "Road"),
                road_type=str(r.get("type") or "FEEDER"),
                width_ft=float(r.get("widthFt") or 0.0),
                start=Point(float(st["x"]), float(st["y"])),
                end=Point(float(en["x"]), float(en["y"])),
                polygon=pts,
            )
        )

    amenities: List[AmenityZone] = []
    for a in [*(alt.get("openSpaceGeometries") or []), *(alt.get("amenityGeometries") or [])]:
        pts = [Point(float(pt["x"]), float(pt["y"])) for pt in (a.get("polygon") or [])]
        amenities.append(
            AmenityZone(
                zone_id=str(a.get("zoneId") or ""),
                name=str(a.get("name") or "Reservation"),
                zone_type=str(a.get("type") or "RECREATIONAL_OPEN_SPACE"),
                polygon=pts,
                area_sqft=float(a.get("areaSqft") or 0.0),
                dimensions=str(a.get("dimensions") or ""),
                color=str(a.get("color") or "#10b981"),
                label=str(a.get("label") or "OPEN SPACE"),
            )
        )

    return b_pts, plots, RoadNetwork(roads), amenities


class AutonomousLayoutService:
    """Service orchestrating Phase 5 Autonomous Layout Generation & Phase 6 Approvals."""

    def _resolve_authorized_project_orm(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        project_identifier: str,
        required_permission: str = "projects:read",
    ) -> Tuple[Project, Dict[str, Any]]:
        authorized_ids = set(get_authorized_project_ids(db, auth_context))
        ident = (project_identifier or "").strip()
        if not ident:
            raise LayoutValidationError("A project ID or name is required.")

        target_id: Optional[str] = None
        if ident in authorized_ids:
            target_id = ident
        else:
            auth_projects = [
                p for p in project_crud_service_instance.get_projects(db) if p.get("id") in authorized_ids
            ]
            exact = [p for p in auth_projects if (p.get("name") or "").strip().lower() == ident.lower()]
            if len(exact) == 1:
                target_id = exact[0]["id"]
            else:
                partial = [p for p in auth_projects if ident.lower() in (p.get("name") or "").strip().lower()]
                if len(partial) == 1:
                    target_id = partial[0]["id"]
                elif len(partial) > 1:
                    names = ", ".join(p["name"] for p in partial[:5])
                    raise LayoutValidationError(
                        f"Multiple authorized projects match '{ident}': {names}. Please specify the exact project."
                    )

        if not target_id:
            if db.query(Project).filter(Project.id == ident).first() is not None:
                raise AuthorizationError("Access denied: project belongs to an unauthorized workspace.")
            raise LayoutNotFoundError(f"Authorized project '{ident}' not found.")

        proj_orm = db.query(Project).filter(Project.id == target_id).first()
        if not proj_orm or not proj_orm.workspace_id:
            raise AuthorizationError("Access denied: project workspace could not be verified.")

        verify_workspace_permission(
            db, auth_context, proj_orm.workspace_id, required_permission=required_permission
        )
        proj_dto = project_crud_service_instance.get_project_by_id(db, proj_orm.id)
        return proj_orm, proj_dto

    def resolve_land_inputs(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        proj_orm: Project,
        proj_dto: Dict[str, Any],
        *,
        land_plan_job_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        user_req: Optional[LayoutUserRequirements] = None,
    ) -> Tuple[LayoutInputIR, List[str]]:
        """
        Retrieve validated land boundary, measurements, scale, and provenance from
        Project + Phase 4 LandPlanJob without inventing missing coordinates or scale.
        """
        missing: List[str] = []
        warnings: List[str] = []

        # 1. Resolve latest Phase 4 LandPlanJob for project (or explicitly passed job_id)
        lp_job: Optional[LandPlanJob] = None
        if land_plan_job_id:
            lp_job = db.query(LandPlanJob).filter(LandPlanJob.id == land_plan_job_id).first()
            if not lp_job:
                raise LayoutNotFoundError(f"Land-plan job '{land_plan_job_id}' not found.")
            if lp_job.workspace_id != proj_orm.workspace_id:
                raise AuthorizationError("Access denied: land-plan job belongs to another workspace.")
        else:
            lp_job = (
                db.query(LandPlanJob)
                .filter(
                    LandPlanJob.project_id == proj_orm.id,
                    LandPlanJob.workspace_id == proj_orm.workspace_id,
                    LandPlanJob.status.in_(["completed", "awaiting_review"]),
                )
                .order_by(LandPlanJob.completed_at.desc(), LandPlanJob.updated_at.desc())
                .first()
            )
            if not lp_job and conversation_id:
                cand_job = (
                    db.query(LandPlanJob)
                    .filter(
                        LandPlanJob.conversation_id == conversation_id,
                        LandPlanJob.workspace_id == proj_orm.workspace_id,
                        LandPlanJob.status.in_(["completed", "awaiting_review"]),
                    )
                    .order_by(LandPlanJob.updated_at.desc())
                    .first()
                )
                if cand_job and (cand_job.project_id is None or cand_job.project_id == proj_orm.id):
                    lp_job = cand_job

        boundary_pts: List[List[float]] = []
        sat_coords: Optional[List[List[float]]] = _json_load(proj_orm.satellite_coords_json, None)
        boundary_source = "none"
        scale_verified = False
        scale_text: Optional[str] = None
        source_job_id: Optional[str] = None
        source_boundary_rev: Optional[int] = None

        if lp_job is not None:
            source_job_id = lp_job.id
            source_boundary_rev = int(lp_job.revision or 1)
            lp_val = _json_load(lp_job.validation_json, {})
            if lp_val.get("blocksAcceptance"):
                err_msgs = [
                    i.get("description") for i in (lp_val.get("issues") or []) if i.get("blocksAcceptance")
                ]
                raise LayoutValidationError(
                    f"Uploaded land-plan job `{lp_job.id}` has blocking geometry errors: "
                    + ("; ".join(err_msgs[:3]) or "please correct them before generating a layout.")
                )
            if lp_job.status != "completed":
                warnings.append(
                    f"Source land-plan job `{lp_job.id}` (v{lp_job.revision}) is `{lp_job.status}` and has not yet been confirmed as completed."
                )

            lp_geom = _json_load(lp_job.geometry_json, {})
            lp_meta = _json_load(lp_job.metadata_json, {})
            lp_boundary = (lp_geom.get("boundary") or {}).get("polygon") or []
            scale_info = lp_geom.get("scaleInfo") or {}
            scale_text = scale_info.get("scaleText")
            scale_verified = scale_info.get("status") == "verified"

            if lp_boundary and len(lp_boundary) >= 3:
                # Convert drawing coordinates to real-world feet ONLY if scale or verified totalLandArea exists
                meta_area = lp_meta.get("totalLandArea") or {}
                meta_sqft = _area_to_sqft(meta_area.get("value"), meta_area.get("unit"))
                proj_sqft = None
                if proj_dto.get("landDetails"):
                    proj_sqft = _area_to_sqft(
                        proj_dto["landDetails"].get("grossArea"),
                        proj_dto["landDetails"].get("areaUnit"),
                    )

                if scale_verified and (meta_sqft or proj_sqft):
                    target_sqft = meta_sqft or proj_sqft
                    boundary_pts = _scale_polygon_to_area(lp_boundary, float(target_sqft))
                    boundary_source = f"land_plan_job:{lp_job.id}:v{lp_job.revision}"
                elif lp_geom.get("boundary", {}).get("userCorrected") and (meta_sqft or proj_sqft):
                    target_sqft = meta_sqft or proj_sqft
                    # If user explicitly supplied real-world coordinates (> 5000 sqft already), keep them
                    raw_poly, _ = _polygon_from_pts(lp_boundary)
                    if raw_poly and raw_poly.area >= 1000.0 and not scale_verified:
                        boundary_pts = lp_boundary
                    else:
                        boundary_pts = _scale_polygon_to_area(lp_boundary, float(target_sqft))
                    boundary_source = f"land_plan_job_corrected:{lp_job.id}:v{lp_job.revision}"
                elif not proj_orm.land_polygon_json:
                    missing.append(
                        f"Verified scale calibration for uploaded land plan `{lp_job.id}` (current scale status: {scale_info.get('status', 'missing')})."
                    )

        # Fallback to Project's locked boundary polygon if no scaled LandPlanJob polygon
        if not boundary_pts and proj_orm.land_polygon_json:
            stored_poly = _json_load(proj_orm.land_polygon_json, [])
            if isinstance(stored_poly, list) and len(stored_poly) >= 3:
                boundary_pts = [[float(pt[0]), float(pt[1])] for pt in stored_poly]
                boundary_source = "project_locked_boundary"
                scale_verified = True
                if source_boundary_rev is None:
                    source_boundary_rev = 1

        # Fallback to explicit Project land_length_ft & land_breadth_ft (rectangular site)
        if not boundary_pts and proj_orm.land_length_ft and proj_orm.land_breadth_ft:
            w = float(proj_orm.land_length_ft)
            h = float(proj_orm.land_breadth_ft)
            if w > 0 and h > 0:
                boundary_pts = [[0.0, 0.0], [w, 0.0], [w, h], [0.0, h], [0.0, 0.0]]
                boundary_source = "project_confirmed_dimensions"
                scale_verified = True
                if source_boundary_rev is None:
                    source_boundary_rev = 1

        if not boundary_pts:
            missing.append(
                "Validated site boundary polygon or explicit land dimensions (length & breadth in feet/meters)."
            )
            raise LayoutMissingInformationError(
                f"Cannot generate layout for project '{proj_orm.name}' without validated boundary geometry or land dimensions.",
                missing_items=missing,
            )

        if boundary_pts[0] != boundary_pts[-1]:
            boundary_pts.append(boundary_pts[0])

        # Validate raw boundary polygon WITHOUT silently modifying it
        b_poly, b_issues = _polygon_from_pts(boundary_pts)
        if b_issues or b_poly is None or not b_poly.is_valid or b_poly.area <= 1.0:
            raise LayoutValidationError(
                "Project land boundary geometry is invalid: " + ("; ".join(b_issues) or "degenerate polygon.")
            )

        minx, miny, maxx, maxy = b_poly.bounds
        length_ft = round(maxx - minx, 2)
        breadth_ft = round(maxy - miny, 2)
        area_sqft = round(float(b_poly.area), 2)
        area_sqm = round(area_sqft * SQFT_TO_SQM, 2)

        entry_points = _json_load(proj_orm.entry_points_json, [])
        if not isinstance(entry_points, list):
            entry_points = []

        crs = "EPSG:4326+LOCAL_FT" if (sat_coords and len(sat_coords) >= 3) else "LOCAL_CARTESIAN_FT"
        fingerprint = compute_boundary_fingerprint(boundary_pts, crs=crs)

        ir = LayoutInputIR(
            projectId=proj_orm.id,
            projectName=proj_orm.name,
            workspaceId=proj_orm.workspace_id,
            sourceLandPlanJobId=source_job_id,
            sourceBoundaryRevision=source_boundary_rev,
            boundaryFingerprint=fingerprint,
            coordinateReferenceSystem=crs,
            measurementUnits="ft",
            boundaryPolygon=boundary_pts,
            satelliteCoords=sat_coords,
            boundarySource=boundary_source,
            scaleVerified=scale_verified,
            scaleText=scale_text,
            landAreaSqft=area_sqft,
            landAreaSqm=area_sqm,
            lengthFt=length_ft,
            breadthFt=breadth_ft,
            entryPoints=entry_points,
            userRequirements=user_req or LayoutUserRequirements(),
        )
        return ir, warnings

    def generate_layout(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        request: GenerateAutonomousLayoutRequest,
    ) -> AutonomousLayoutResponse:
        """Execute the full Phase 5 pipeline and persist revision v1 (`awaiting_approval` / `needs_review` / `validation_failed`)."""
        proj_ident = request.projectId or request.projectIdentifier
        if not proj_ident:
            raise LayoutValidationError("Please specify which project to generate a layout for.")

        proj_orm, proj_dto = self._resolve_authorized_project_orm(
            db, auth_context, proj_ident, required_permission="layouts:generate"
        )

        parsed_req, nl_meta = parse_layout_requirements_nl(request.prompt, request.requirements)

        with timed_stage(
            stage="layout_input_resolution",
            conversation_id=request.conversationId,
            workspace_id=proj_orm.workspace_id,
            project_id=proj_orm.id,
        ):
            input_ir, input_warnings = self.resolve_land_inputs(
                db,
                auth_context,
                proj_orm,
                proj_dto,
                land_plan_job_id=request.landPlanJobId,
                conversation_id=request.conversationId,
                user_req=parsed_req,
            )

        constraints, eff_params = build_structured_planning_constraints(
            land_area_sqm=input_ir.landAreaSqm,
            project_dict=proj_dto,
            req=parsed_req,
            scale_verified=input_ir.scaleVerified,
        )

        # Supersede any prior non-approved active runs for the same project? Keep history cleanly.
        run_id = f"lyt_{uuid.uuid4().hex[:12]}"
        run = AutonomousLayoutRun(
            id=run_id,
            workspace_id=proj_orm.workspace_id,
            project_id=proj_orm.id,
            created_by=auth_context.user_id,
            conversation_id=request.conversationId,
            source_land_plan_job_id=input_ir.sourceLandPlanJobId,
            source_boundary_revision=input_ir.sourceBoundaryRevision,
            boundary_fingerprint=input_ir.boundaryFingerprint,
            status=LayoutLifecycleStatus.GENERATING.value,
            current_revision=1,
        )
        db.add(run)
        db.flush()

        base_rate = float((proj_dto.get("landDetails") or {}).get("baseRatePerSqFt") or 2500.0)
        with timed_stage(
            stage="layout_generation",
            conversation_id=request.conversationId,
            workspace_id=proj_orm.workspace_id,
            project_id=proj_orm.id,
        ) as st_ctx:
            alternatives, failure_reasons = generate_layout_alternatives(
                input_ir=input_ir,
                constraints=constraints,
                effective_params=eff_params,
                revision_number=1,
                base_rate_per_sqft=base_rate,
            )
            st_ctx["extra"] = {"alternativesCount": len(alternatives), "failuresCount": len(failure_reasons)}

        all_warnings = list(dict.fromkeys([*input_warnings, *constraints.warnings]))
        selected_alt_id = alternatives[0]["alternativeId"] if alternatives else None

        # Determine lifecycle status honestly
        if not alternatives:
            rev_status = LayoutLifecycleStatus.VALIDATION_FAILED.value
            val_summary = {
                "status": "invalid",
                "canApprove": False,
                "errorsCount": max(1, len(failure_reasons)),
                "warningsCount": len(all_warnings),
                "failureReasons": failure_reasons,
            }
        else:
            any_valid = any((a.get("validationReport") or {}).get("isValidGeometry") for a in alternatives)
            first_val = alternatives[0].get("validationReport") or {}
            if not any_valid or first_val.get("errorsCount", 0) > 0:
                rev_status = LayoutLifecycleStatus.VALIDATION_FAILED.value
            elif first_val.get("status") == "needs_user_review" or not input_ir.scaleVerified:
                rev_status = LayoutLifecycleStatus.NEEDS_REVIEW.value
            else:
                rev_status = LayoutLifecycleStatus.AWAITING_APPROVAL.value
            val_summary = first_val

        run.status = rev_status
        run.selected_alternative_id = selected_alt_id
        if failure_reasons and not alternatives:
            run.last_error_category = "FEASIBILITY_OR_CONSTRAINT_FAILURE"
            run.last_error_message = "; ".join(failure_reasons[:3])

        rev = AutonomousLayoutRevision(
            id=f"lrev_{uuid.uuid4().hex[:12]}",
            layout_run_id=run.id,
            revision_number=1,
            parent_revision=None,
            created_by=auth_context.user_id,
            status=rev_status,
            user_prompt=request.prompt,
            change_summary="Initial autonomous layout generation",
            selected_alternative_id=selected_alt_id,
            input_ir_json=json.dumps({**input_ir.model_dump(), "effectiveParams": eff_params}),
            constraints_json=constraints.model_dump_json(),
            alternatives_json=json.dumps(alternatives),
            validation_summary_json=json.dumps(val_summary),
            warnings_json=json.dumps(all_warnings),
            provenance_json=json.dumps({
                "nlExtracted": nl_meta.get("extracted", []),
                "boundarySource": input_ir.boundarySource,
                "sourceLandPlanJobId": input_ir.sourceLandPlanJobId,
                "sourceBoundaryRevision": input_ir.sourceBoundaryRevision,
            }),
        )
        db.add(rev)
        db.commit()
        db.refresh(run)

        log_agent_event(
            stage="layout_generation_persisted",
            status="ok" if alternatives else "failed",
            conversation_id=request.conversationId,
            workspace_id=proj_orm.workspace_id,
            project_id=proj_orm.id,
            extra={"layoutId": run.id, "revision": 1, "lifecycle": rev_status, "alternatives": len(alternatives)},
        )
        return self.serialize_layout_run(db, run, proj_dto.get("name"))

    def _get_authorized_run(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        layout_id: str,
        required_permission: str = "projects:read",
    ) -> AutonomousLayoutRun:
        run = db.query(AutonomousLayoutRun).filter(AutonomousLayoutRun.id == layout_id).first()
        if not run:
            raise LayoutNotFoundError(f"Generated layout '{layout_id}' not found.")
        verify_workspace_permission(
            db, auth_context, run.workspace_id, required_permission=required_permission
        )
        return run

    def get_layout(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        layout_id: str,
        revision: Optional[int] = None,
    ) -> AutonomousLayoutResponse:
        run = self._get_authorized_run(db, auth_context, layout_id, required_permission="projects:read")
        proj = db.query(Project).filter(Project.id == run.project_id).first()
        return self.serialize_layout_run(db, run, proj.name if proj else None, revision=revision)

    def get_latest_layout_for_project(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        project_identifier: str,
    ) -> Optional[AutonomousLayoutResponse]:
        proj_orm, proj_dto = self._resolve_authorized_project_orm(
            db, auth_context, project_identifier, required_permission="projects:read"
        )
        run = (
            db.query(AutonomousLayoutRun)
            .filter(AutonomousLayoutRun.project_id == proj_orm.id)
            .order_by(AutonomousLayoutRun.created_at.desc())
            .first()
        )
        if not run:
            return None
        return self.serialize_layout_run(db, run, proj_dto.get("name"))

    def get_latest_layout_for_conversation(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        conversation_id: str,
    ) -> Optional[AutonomousLayoutRun]:
        if not conversation_id:
            return None
        runs = (
            db.query(AutonomousLayoutRun)
            .filter(AutonomousLayoutRun.conversation_id == conversation_id)
            .order_by(AutonomousLayoutRun.updated_at.desc())
            .all()
        )
        for r in runs:
            try:
                verify_workspace_permission(db, auth_context, r.workspace_id, required_permission="projects:read")
                return r
            except AuthorizationError:
                continue
        return None

    def list_layouts_for_project(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        project_id: str,
        limit: int = 20,
    ) -> List[AutonomousLayoutResponse]:
        proj_orm, proj_dto = self._resolve_authorized_project_orm(
            db, auth_context, project_id, required_permission="projects:read"
        )
        runs = (
            db.query(AutonomousLayoutRun)
            .filter(AutonomousLayoutRun.project_id == proj_orm.id)
            .order_by(AutonomousLayoutRun.created_at.desc())
            .limit(min(limit, 50))
            .all()
        )
        return [self.serialize_layout_run(db, r, proj_dto.get("name")) for r in runs]

    def select_alternative(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        layout_id: str,
        req: SelectAlternativeRequest,
    ) -> AutonomousLayoutResponse:
        run = self._get_authorized_run(db, auth_context, layout_id, required_permission="layouts:generate")
        if run.status == LayoutLifecycleStatus.APPROVED.value and (
            req.revision is None or req.revision == run.approved_revision
        ):
            raise LayoutConflictError("Approved layout revision cannot be mutated; create a new revision instead.")

        target_rev_num = req.revision or run.current_revision
        rev = (
            db.query(AutonomousLayoutRevision)
            .filter(
                AutonomousLayoutRevision.layout_run_id == run.id,
                AutonomousLayoutRevision.revision_number == target_rev_num,
            )
            .first()
        )
        if not rev:
            raise LayoutNotFoundError(f"Layout revision v{target_rev_num} not found.")

        alts = _json_load(rev.alternatives_json, [])
        chosen = next((a for a in alts if a.get("alternativeId") == req.alternativeId), None)
        if not chosen:
            raise LayoutValidationError(f"Alternative '{req.alternativeId}' not found in revision v{target_rev_num}.")

        rev.selected_alternative_id = chosen["alternativeId"]
        rev.validation_summary_json = json.dumps(chosen.get("validationReport") or {})
        run.selected_alternative_id = chosen["alternativeId"]
        db.commit()
        db.refresh(run)

        proj = db.query(Project).filter(Project.id == run.project_id).first()
        return self.serialize_layout_run(db, run, proj.name if proj else None, revision=target_rev_num)

    def modify_layout(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        layout_id: str,
        req: ModifyAutonomousLayoutRequest,
    ) -> AutonomousLayoutResponse:
        """
        Translate NL or structured modifications into a NEW layout revision without
        mutating or overwriting any previously approved revision.
        """
        run = self._get_authorized_run(db, auth_context, layout_id, required_permission="layouts:generate")
        if req.expectedRevision is not None and int(run.current_revision) != int(req.expectedRevision):
            raise LayoutConflictError(
                f"Revision mismatch: expected v{req.expectedRevision}, current is v{run.current_revision}."
            )

        proj_orm = db.query(Project).filter(Project.id == run.project_id).first()
        if not proj_orm:
            raise LayoutNotFoundError("Target project no longer exists.")
        proj_dto = project_crud_service_instance.get_project_by_id(db, proj_orm.id)

        prev_rev = (
            db.query(AutonomousLayoutRevision)
            .filter(
                AutonomousLayoutRevision.layout_run_id == run.id,
                AutonomousLayoutRevision.revision_number == run.current_revision,
            )
            .first()
        )
        if not prev_rev:
            raise LayoutNotFoundError("Current layout revision not found.")

        prev_input_raw = _json_load(prev_rev.input_ir_json, {})
        prev_eff = prev_input_raw.get("effectiveParams") or {}
        prev_req = LayoutUserRequirements(**(prev_input_raw.get("userRequirements") or {}))

        new_req, nl_meta, change_summary = apply_nl_modification_to_requirements(
            prev_req=prev_req,
            prev_effective=prev_eff,
            mod_prompt=req.prompt,
            explicit_req=req.requirements,
        )

        # If user simply asked to switch to another existing alternative without parameter changes
        prev_alts = _json_load(prev_rev.alternatives_json, [])
        if (
            nl_meta.get("requestedAlternative")
            and not nl_meta.get("extracted")
            and not [c for c in (nl_meta.get("modificationCues") or []) if c != "cycle_alternative"]
        ):
            code_target = nl_meta["requestedAlternative"]
            match_alt = next((a for a in prev_alts if a.get("alternativeCode") == code_target), None)
            if match_alt and run.status != LayoutLifecycleStatus.APPROVED.value:
                return self.select_alternative(
                    db,
                    auth_context,
                    run.id,
                    SelectAlternativeRequest(alternativeId=match_alt["alternativeId"], revision=run.current_revision),
                )
        elif (
            "cycle_alternative" in (nl_meta.get("modificationCues") or [])
            and not nl_meta.get("extracted")
            and len(prev_alts) > 1
            and run.status != LayoutLifecycleStatus.APPROVED.value
        ):
            cur_idx = next(
                (i for i, a in enumerate(prev_alts) if a.get("alternativeId") == run.selected_alternative_id),
                0,
            )
            next_alt = prev_alts[(cur_idx + 1) % len(prev_alts)]
            return self.select_alternative(
                db,
                auth_context,
                run.id,
                SelectAlternativeRequest(alternativeId=next_alt["alternativeId"], revision=run.current_revision),
            )

        # Re-resolve land inputs (preserves boundary unless project boundary changed)
        input_ir, input_warnings = self.resolve_land_inputs(
            db,
            auth_context,
            proj_orm,
            proj_dto,
            land_plan_job_id=run.source_land_plan_job_id,
            conversation_id=run.conversation_id,
            user_req=new_req,
        )

        constraints, eff_params = build_structured_planning_constraints(
            land_area_sqm=input_ir.landAreaSqm,
            project_dict=proj_dto,
            req=new_req,
            scale_verified=input_ir.scaleVerified,
        )

        next_rev_num = int(run.current_revision) + 1
        base_rate = float((proj_dto.get("landDetails") or {}).get("baseRatePerSqFt") or 2500.0)

        with timed_stage(
            stage="layout_modification_generation",
            conversation_id=run.conversation_id,
            workspace_id=run.workspace_id,
            project_id=run.project_id,
        ):
            alternatives, failure_reasons = generate_layout_alternatives(
                input_ir=input_ir,
                constraints=constraints,
                effective_params=eff_params,
                revision_number=next_rev_num,
                base_rate_per_sqft=base_rate,
            )

        # Mark prior unapproved revisions as superseded (never overwrite approved revision!)
        if prev_rev.status != LayoutLifecycleStatus.APPROVED.value:
            prev_rev.status = LayoutLifecycleStatus.SUPERSEDED.value

        all_warnings = list(dict.fromkeys([*input_warnings, *constraints.warnings]))
        selected_alt_id = alternatives[0]["alternativeId"] if alternatives else None

        if not alternatives:
            rev_status = LayoutLifecycleStatus.VALIDATION_FAILED.value
            val_summary = {
                "status": "invalid",
                "canApprove": False,
                "errorsCount": max(1, len(failure_reasons)),
                "warningsCount": len(all_warnings),
                "failureReasons": failure_reasons,
            }
        else:
            first_val = alternatives[0].get("validationReport") or {}
            if first_val.get("errorsCount", 0) > 0:
                rev_status = LayoutLifecycleStatus.VALIDATION_FAILED.value
            elif first_val.get("status") == "needs_user_review" or not input_ir.scaleVerified:
                rev_status = LayoutLifecycleStatus.NEEDS_REVIEW.value
            else:
                rev_status = LayoutLifecycleStatus.AWAITING_APPROVAL.value
            val_summary = first_val

        new_rev = AutonomousLayoutRevision(
            id=f"lrev_{uuid.uuid4().hex[:12]}",
            layout_run_id=run.id,
            revision_number=next_rev_num,
            parent_revision=prev_rev.revision_number,
            created_by=auth_context.user_id,
            status=rev_status,
            user_prompt=req.prompt,
            change_summary=change_summary,
            selected_alternative_id=selected_alt_id,
            input_ir_json=json.dumps({**input_ir.model_dump(), "effectiveParams": eff_params}),
            constraints_json=constraints.model_dump_json(),
            alternatives_json=json.dumps(alternatives),
            validation_summary_json=json.dumps(val_summary),
            warnings_json=json.dumps(all_warnings),
            provenance_json=json.dumps({
                "parentRevision": prev_rev.revision_number,
                "nlExtracted": nl_meta.get("extracted", []),
                "modificationCues": nl_meta.get("modificationCues", []),
                "boundarySource": input_ir.boundarySource,
            }),
        )
        db.add(new_rev)

        run.current_revision = next_rev_num
        run.status = rev_status
        run.selected_alternative_id = selected_alt_id
        run.boundary_fingerprint = input_ir.boundaryFingerprint
        run.source_boundary_revision = input_ir.sourceBoundaryRevision
        db.commit()
        db.refresh(run)

        log_agent_event(
            stage="layout_revision_created",
            status="ok" if alternatives else "failed",
            conversation_id=run.conversation_id,
            workspace_id=run.workspace_id,
            project_id=run.project_id,
            extra={"layoutId": run.id, "revision": next_rev_num, "parent": prev_rev.revision_number},
        )
        return self.serialize_layout_run(db, run, proj_dto.get("name"))

    def approve_layout(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        layout_id: str,
        req: ApproveAutonomousLayoutRequest,
    ) -> Dict[str, Any]:
        """
        Explicit human-in-the-loop approval gate (Phase 5 + Phase 6).
        Enforces `layouts:approve`, exact revision lock, boundary fingerprint check,
        fresh GEOS validation, atomic CAS duplicate-approval prevention, and audit logging.
        """
        if req.confirm is not True:
            raise LayoutValidationError("Explicit confirmation (`confirm: true`) is required to approve a layout.")

        run = self._get_authorized_run(db, auth_context, layout_id, required_permission="layouts:approve")

        clean_idem = (req.idempotencyKey or "").strip()[:128] or None

        # Duplicate / idempotency check
        if run.status == LayoutLifecycleStatus.APPROVED.value and run.approved_revision == req.revision:
            if clean_idem and run.idempotency_key == clean_idem and run.approved_alternative_id == req.alternativeId:
                proj = db.query(Project).filter(Project.id == run.project_id).first()
                return {
                    "approved": True,
                    "idempotentReplay": True,
                    "layout": self.serialize_layout_run(db, run, proj.name if proj else None).model_dump(),
                }
            raise LayoutConflictError(
                f"Layout '{layout_id}' revision v{req.revision} is already approved; duplicate approval is blocked."
            )

        if int(run.current_revision) != int(req.revision):
            raise LayoutConflictError(
                f"Stale revision approval rejected: requested v{req.revision}, current revision is v{run.current_revision}."
            )

        if run.status in {LayoutLifecycleStatus.REJECTED.value, LayoutLifecycleStatus.FAILED.value, LayoutLifecycleStatus.VALIDATION_FAILED.value}:
            raise LayoutConflictError(f"Cannot approve layout in '{run.status}' state.")

        rev = (
            db.query(AutonomousLayoutRevision)
            .filter(
                AutonomousLayoutRevision.layout_run_id == run.id,
                AutonomousLayoutRevision.revision_number == req.revision,
            )
            .first()
        )
        if not rev:
            raise LayoutNotFoundError(f"Layout revision v{req.revision} not found.")

        alts = _json_load(rev.alternatives_json, [])
        chosen = next((a for a in alts if a.get("alternativeId") == req.alternativeId), None)
        if not chosen:
            raise LayoutValidationError(f"Alternative '{req.alternativeId}' not found in revision v{req.revision}.")

        # Re-verify project & boundary fingerprint have not drifted since generation
        proj_orm = db.query(Project).filter(Project.id == run.project_id).first()
        if not proj_orm:
            raise LayoutNotFoundError("Target project no longer exists.")
        proj_dto = project_crud_service_instance.get_project_by_id(db, proj_orm.id)

        input_raw = _json_load(rev.input_ir_json, {})
        stored_req = LayoutUserRequirements(**(input_raw.get("userRequirements") or {}))
        live_ir, _ = self.resolve_land_inputs(
            db,
            auth_context,
            proj_orm,
            proj_dto,
            land_plan_job_id=run.source_land_plan_job_id,
            conversation_id=run.conversation_id,
            user_req=stored_req,
        )
        if live_ir.boundaryFingerprint != run.boundary_fingerprint or live_ir.sourceBoundaryRevision != run.source_boundary_revision:
            raise LayoutConflictError(
                "Project boundary or land-plan revision changed since this layout revision was generated. "
                "Please regenerate the layout before approving."
            )

        # Fresh geometry revalidation immediately before approval
        constraints_obj = StructuredPlanningConstraints(**_json_load(rev.constraints_json, {}))
        eff_params = input_raw.get("effectiveParams") or {}
        b_pts, plots_obj, road_net, amen_objs = _reconstruct_objects_from_alternative(chosen)
        reval = validate_generated_layout_geometry(
            input_ir=live_ir,
            constraints=constraints_obj,
            effective_params=eff_params,
            boundary_pts=b_pts,
            plots=plots_obj,
            roads=road_net,
            amenities=amen_objs,
        )
        if not reval.get("canApprove"):
            raise LayoutValidationError(
                "Geometry revalidation failed before approval: "
                + "; ".join(e.get("message", "") for e in (reval.get("errors") or [])[:3])
            )

        now_dt = datetime.now(timezone.utc)
        final_idem = clean_idem or f"approve:{run.id}:v{req.revision}:{req.alternativeId}"

        cas_stmt = (
            update(AutonomousLayoutRun)
            .where(
                AutonomousLayoutRun.id == run.id,
                AutonomousLayoutRun.current_revision == req.revision,
                AutonomousLayoutRun.status.in_([
                    LayoutLifecycleStatus.GENERATED.value,
                    LayoutLifecycleStatus.NEEDS_REVIEW.value,
                    LayoutLifecycleStatus.AWAITING_APPROVAL.value,
                ]),
            )
            .values(
                status=LayoutLifecycleStatus.APPROVED.value,
                selected_alternative_id=chosen["alternativeId"],
                approved_revision=req.revision,
                approved_alternative_id=chosen["alternativeId"],
                approved_by=auth_context.user_id,
                approved_at=now_dt,
                idempotency_key=final_idem,
            )
        )
        res = db.execute(cas_stmt)
        if res.rowcount != 1:
            db.rollback()
            raise LayoutConflictError("Concurrent approval or state change detected; please refresh and retry.")

        rev.status = LayoutLifecycleStatus.APPROVED.value
        rev.selected_alternative_id = chosen["alternativeId"]
        rev.validation_summary_json = json.dumps(reval)

        # Optionally persist plots to project_plots ONLY when explicitly requested by user
        materialized_plots = 0
        if req.syncPlotsToInventory:
            db.query(ProjectPlot).filter(ProjectPlot.project_id == proj_orm.id).delete()
            for p in plots_obj:
                poly_coords = [[pt.x, pt.y] for pt in p.polygon]
                if poly_coords and poly_coords[0] != poly_coords[-1]:
                    poly_coords.append(poly_coords[0])
                geojson = {
                    "type": "Feature",
                    "geometry": {"type": "Polygon", "coordinates": [poly_coords]},
                    "properties": {
                        "plotNumber": p.plot_number,
                        "areaSqft": p.area_sqft,
                        "areaSqm": p.area_sqm,
                        "facing": p.facing,
                        "dimensions": p.dimensions_display,
                        "isCorner": p.is_corner,
                    },
                }
                db.add(
                    ProjectPlot(
                        project_id=proj_orm.id,
                        plot_number=p.plot_number,
                        polygon_geojson=json.dumps(geojson),
                        calculated_area_sqft=p.area_sqft,
                        facing_direction=p.facing,
                        centroid_x=p.centroid.x,
                        centroid_y=p.centroid.y,
                        status="AVAILABLE",
                        base_price=p.estimated_price,
                        notes=f"{p.dimensions_display}, {p.road_name}",
                    )
                )
                materialized_plots += 1

        db.add(
            ApprovalAuditRecord(
                workspace_id=run.workspace_id,
                project_id=run.project_id,
                user_id=auth_context.user_id,
                operation="LAYOUT_APPROVE",
                target_id=run.id,
                target_revision=req.revision,
                idempotency_key=final_idem,
                status="APPROVED",
                details_json=json.dumps({
                    "alternativeId": chosen["alternativeId"],
                    "boundaryFingerprint": run.boundary_fingerprint,
                    "syncPlotsToInventory": req.syncPlotsToInventory,
                    "materializedPlotsCount": materialized_plots,
                }),
            )
        )
        db.commit()
        invalidate_projects_cache(db)
        db.refresh(run)

        json_store_instance.write_project_snapshot(
            db,
            proj_orm.id,
            event="ai_phase5_layout_approved",
            extra={"layoutId": run.id, "revision": req.revision, "alternativeId": chosen["alternativeId"]},
        )

        log_agent_event(
            stage="layout_approved",
            status="ok",
            conversation_id=run.conversation_id,
            workspace_id=run.workspace_id,
            project_id=run.project_id,
            extra={
                "layoutId": run.id,
                "revision": req.revision,
                "alternativeId": chosen["alternativeId"],
                "materializedPlots": materialized_plots,
            },
        )
        return {
            "approved": True,
            "idempotentReplay": False,
            "materializedPlotsCount": materialized_plots,
            "layout": self.serialize_layout_run(db, run, proj_orm.name).model_dump(),
        }

    def reject_layout(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        layout_id: str,
        req: RejectAutonomousLayoutRequest,
    ) -> AutonomousLayoutResponse:
        run = self._get_authorized_run(db, auth_context, layout_id, required_permission="layouts:approve")
        if int(run.current_revision) != int(req.revision):
            raise LayoutConflictError(
                f"Stale revision rejection rejected: requested v{req.revision}, current is v{run.current_revision}."
            )
        if run.status == LayoutLifecycleStatus.APPROVED.value and run.approved_revision == req.revision:
            raise LayoutConflictError("Cannot reject a revision that has already been approved.")

        rev = (
            db.query(AutonomousLayoutRevision)
            .filter(
                AutonomousLayoutRevision.layout_run_id == run.id,
                AutonomousLayoutRevision.revision_number == req.revision,
            )
            .first()
        )
        if not rev:
            raise LayoutNotFoundError(f"Layout revision v{req.revision} not found.")

        rev.status = LayoutLifecycleStatus.REJECTED.value
        run.status = LayoutLifecycleStatus.REJECTED.value
        run.last_error_category = "USER_REJECTED"
        run.last_error_message = (req.reason or "Rejected by user").strip()[:300]

        db.add(
            ApprovalAuditRecord(
                workspace_id=run.workspace_id,
                project_id=run.project_id,
                user_id=auth_context.user_id,
                operation="LAYOUT_REJECT",
                target_id=run.id,
                target_revision=req.revision,
                status="REJECTED",
                details_json=json.dumps({"reason": run.last_error_message}),
            )
        )
        db.commit()
        db.refresh(run)

        proj = db.query(Project).filter(Project.id == run.project_id).first()
        return self.serialize_layout_run(db, run, proj.name if proj else None)

    def serialize_layout_run(
        self,
        db: Session,
        run: AutonomousLayoutRun,
        project_name: Optional[str] = None,
        revision: Optional[int] = None,
    ) -> AutonomousLayoutResponse:
        all_revs = (
            db.query(AutonomousLayoutRevision)
            .filter(AutonomousLayoutRevision.layout_run_id == run.id)
            .order_by(AutonomousLayoutRevision.revision_number.asc())
            .all()
        )
        target_num = revision or run.current_revision
        active_rev = next((r for r in all_revs if r.revision_number == target_num), None)
        if active_rev is None and all_revs:
            active_rev = all_revs[-1]

        input_ir = _json_load(active_rev.input_ir_json, {}) if active_rev else {}
        input_ir.pop("effectiveParams", None)
        constraints = _json_load(active_rev.constraints_json, {}) if active_rev else {}
        alternatives = _json_load(active_rev.alternatives_json, []) if active_rev else []
        val_summary = _json_load(active_rev.validation_summary_json, {}) if active_rev else {}
        warnings = _json_load(active_rev.warnings_json, []) if active_rev else []
        provenance = _json_load(active_rev.provenance_json, {}) if active_rev else {}

        rev_summaries = [
            LayoutRevisionSummary(
                revisionNumber=r.revision_number,
                parentRevision=r.parent_revision,
                status=r.status,
                changeSummary=r.change_summary,
                userPrompt=r.user_prompt,
                selectedAlternativeId=r.selected_alternative_id,
                createdAt=r.created_at.isoformat() if r.created_at else None,
            )
            for r in all_revs
        ]

        return AutonomousLayoutResponse(
            layoutId=run.id,
            generationId=active_rev.id if active_rev else run.id,
            projectId=run.project_id,
            projectName=project_name or input_ir.get("projectName"),
            workspaceId=run.workspace_id,
            conversationId=run.conversation_id,
            sourceLandPlanJobId=run.source_land_plan_job_id,
            sourceBoundaryRevision=run.source_boundary_revision,
            boundaryFingerprint=run.boundary_fingerprint,
            status=active_rev.status if (revision and active_rev) else run.status,
            revision=active_rev.revision_number if active_rev else run.current_revision,
            selectedAlternativeId=(
                active_rev.selected_alternative_id if active_rev else run.selected_alternative_id
            ),
            approvedRevision=run.approved_revision,
            approvedAlternativeId=run.approved_alternative_id,
            approvedAt=run.approved_at.isoformat() if run.approved_at else None,
            createdAt=run.created_at.isoformat() if run.created_at else None,
            updatedAt=run.updated_at.isoformat() if run.updated_at else None,
            changeSummary=active_rev.change_summary if active_rev else None,
            inputIR=input_ir,
            constraints=constraints,
            alternatives=alternatives,
            comparison=build_alternatives_comparison(alternatives),
            validationSummary=val_summary,
            warnings=warnings,
            missingInformation=list(constraints.get("missingInputs") or []),
            provenance=provenance,
            revisions=rev_summaries,
        )


autonomous_layout_service_instance = AutonomousLayoutService()
