"""Authorized LangGraph tools for Phase 5 Autonomous Land Layout Generation & Modification."""

from __future__ import annotations

import json
import threading
from typing import Any, Dict, List, Optional
from langchain_core.tools import BaseTool, tool
from sqlalchemy.orm import Session

from app.agent.state import TrustedAuthContext
from app.core.auth import AuthorizationError
from app.core.observability import log_agent_event
from app.engine.autonomous_layout_pipeline import (
    build_structured_planning_constraints,
    parse_layout_requirements_nl,
)
from app.schemas.autonomous_layout import (
    GenerateAutonomousLayoutRequest,
    ModifyAutonomousLayoutRequest,
)
from app.services.autonomous_layout_service import (
    LayoutConflictError,
    LayoutMissingInformationError,
    LayoutNotFoundError,
    LayoutValidationError,
    autonomous_layout_service_instance,
)


def _compact_layout_summary_for_llm(layout_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Return bounded layout summary for LLM context (never passes raw SVG/GeoJSON bloat)."""
    alts_compact = []
    for a in layout_dict.get("alternatives") or []:
        m = a.get("metrics") or {}
        val = a.get("validationReport") or {}
        alts_compact.append({
            "alternativeId": a.get("alternativeId"),
            "code": a.get("alternativeCode"),
            "title": a.get("title"),
            "plotCount": m.get("plotCount"),
            "totalLandAreaSqft": m.get("totalLandAreaSqft"),
            "usableLandAreaSqft": m.get("usableLandAreaSqft"),
            "roadAreaSqft": m.get("roadAreaSqft"),
            "openSpaceAreaSqft": m.get("openSpaceAreaSqft"),
            "amenityAreaSqft": m.get("amenityAreaSqft"),
            "totalPlotAreaSqft": m.get("totalPlotAreaSqft"),
            "landUtilizationPercent": m.get("landUtilizationPercent"),
            "plotAreaDistribution": m.get("plotAreaDistribution"),
            "validationStatus": val.get("status"),
            "regulatoryCompliant": val.get("regulatoryCompliant"),
            "errorsCount": val.get("errorsCount"),
            "warningsCount": val.get("warningsCount"),
        })

    constraints = layout_dict.get("constraints") or {}
    return {
        "layoutId": layout_dict.get("layoutId"),
        "projectId": layout_dict.get("projectId"),
        "projectName": layout_dict.get("projectName"),
        "status": layout_dict.get("status"),
        "revision": layout_dict.get("revision"),
        "selectedAlternativeId": layout_dict.get("selectedAlternativeId"),
        "sourceLandPlanJobId": layout_dict.get("sourceLandPlanJobId"),
        "sourceBoundaryRevision": layout_dict.get("sourceBoundaryRevision"),
        "changeSummary": layout_dict.get("changeSummary"),
        "jurisdictionId": constraints.get("jurisdictionId"),
        "jurisdictionKnown": constraints.get("jurisdictionKnown"),
        "regulatoryComplianceClaimable": constraints.get("regulatoryComplianceClaimable"),
        "complianceBasisNote": constraints.get("complianceBasisNote"),
        "contradictions": constraints.get("contradictions", []),
        "missingInformation": layout_dict.get("missingInformation", []),
        "warnings": layout_dict.get("warnings", []),
        "alternatives": alts_compact,
        "approvalNote": "Candidate layout awaits explicit user approval via the Approve Layout button; never claim it is already approved.",
    }


def build_layout_tools(
    *,
    db: Session,
    auth_context: TrustedAuthContext,
    collected_artifacts: Dict[str, Any],
    db_lock: threading.RLock,
    conversation_id: Optional[str] = None,
) -> List[BaseTool]:
    """Build workspace-authorized Phase 5 autonomous layout tools (never approves layouts)."""

    @tool
    def get_project_land_inputs(project_identifier: str, land_plan_job_id: Optional[str] = None) -> str:
        """
        Inspect an authorized project's available land boundary, scale verification, dimensions,
        and reviewed Phase 4 land-plan job to determine readiness for layout generation.
        """
        with db_lock:
            try:
                proj_orm, proj_dto = autonomous_layout_service_instance._resolve_authorized_project_orm(
                    db, auth_context, project_identifier, required_permission="projects:read"
                )
                ir, warnings = autonomous_layout_service_instance.resolve_land_inputs(
                    db,
                    auth_context,
                    proj_orm,
                    proj_dto,
                    land_plan_job_id=land_plan_job_id,
                    conversation_id=conversation_id,
                )
                return json.dumps({
                    "readyForGeneration": True,
                    "projectId": ir.projectId,
                    "projectName": ir.projectName,
                    "boundarySource": ir.boundarySource,
                    "sourceLandPlanJobId": ir.sourceLandPlanJobId,
                    "sourceBoundaryRevision": ir.sourceBoundaryRevision,
                    "scaleVerified": ir.scaleVerified,
                    "scaleText": ir.scaleText,
                    "coordinateReferenceSystem": ir.coordinateReferenceSystem,
                    "measurementUnits": ir.measurementUnits,
                    "landAreaSqft": ir.landAreaSqft,
                    "landAreaSqm": ir.landAreaSqm,
                    "lengthFt": ir.lengthFt,
                    "breadthFt": ir.breadthFt,
                    "vertexCount": len(ir.boundaryPolygon),
                    "warnings": warnings,
                })
            except LayoutMissingInformationError as exc:
                return json.dumps({
                    "readyForGeneration": False,
                    "error": "MISSING_LAND_INPUTS",
                    "message": str(exc),
                    "missingItems": exc.missing_items,
                })
            except (LayoutNotFoundError, LayoutValidationError) as exc:
                return json.dumps({"readyForGeneration": False, "error": "INVALID_OR_NOT_FOUND", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})

    @tool
    def evaluate_layout_constraints(project_identifier: str, requirements_text: Optional[str] = None) -> str:
        """
        Evaluate applicable planning norms, jurisdiction status, user requirements, and any
        constraint contradictions for an authorized project before generating a layout.
        """
        with db_lock:
            try:
                proj_orm, proj_dto = autonomous_layout_service_instance._resolve_authorized_project_orm(
                    db, auth_context, project_identifier, required_permission="projects:read"
                )
                ir, warnings = autonomous_layout_service_instance.resolve_land_inputs(
                    db, auth_context, proj_orm, proj_dto, conversation_id=conversation_id
                )
                parsed_req, _ = parse_layout_requirements_nl(requirements_text)
                constraints, _ = build_structured_planning_constraints(
                    land_area_sqm=ir.landAreaSqm,
                    project_dict=proj_dto,
                    req=parsed_req,
                    scale_verified=ir.scaleVerified,
                )
                out = constraints.model_dump()
                out["inputWarnings"] = warnings
                return json.dumps(out)
            except LayoutMissingInformationError as exc:
                return json.dumps({"error": "MISSING_LAND_INPUTS", "message": str(exc), "missingItems": exc.missing_items})
            except (LayoutNotFoundError, LayoutValidationError) as exc:
                return json.dumps({"error": "VALIDATION_ERROR", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})

    @tool
    def generate_project_layout(
        project_identifier: str,
        requirements_text: Optional[str] = None,
        land_plan_job_id: Optional[str] = None,
    ) -> str:
        """
        Generate validated 2D land layout alternatives (with plots, roads, open spaces, amenities,
        metrics, and validation report) for an authorized project using its confirmed boundary.
        Produces a candidate revision awaiting explicit human approval.
        """
        with db_lock:
            try:
                resp = autonomous_layout_service_instance.generate_layout(
                    db,
                    auth_context,
                    GenerateAutonomousLayoutRequest(
                        projectIdentifier=project_identifier,
                        conversationId=conversation_id,
                        landPlanJobId=land_plan_job_id,
                        prompt=requirements_text,
                    ),
                )
                resp_dict = resp.model_dump()
                collected_artifacts["generatedLayout"] = resp_dict
                log_agent_event(
                    stage="tool_generate_project_layout",
                    status="ok",
                    conversation_id=conversation_id,
                    workspace_id=resp.workspaceId,
                    project_id=resp.projectId,
                    tool_name="generate_project_layout",
                )
                return json.dumps(_compact_layout_summary_for_llm(resp_dict))
            except LayoutMissingInformationError as exc:
                return json.dumps({
                    "error": "MISSING_LAND_INPUTS",
                    "message": str(exc),
                    "missingItems": exc.missing_items,
                })
            except (LayoutNotFoundError, LayoutValidationError, LayoutConflictError) as exc:
                return json.dumps({"error": "LAYOUT_GENERATION_ERROR", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})

    @tool
    def modify_project_layout(layout_or_project_identifier: str, modification_request: str) -> str:
        """
        Modify an existing generated layout via natural-language parameters (e.g., wider roads,
        fewer/larger plots, uniform plots, more open space, or switching alternatives), creating
        a new revision without overwriting previously approved revisions.
        """
        with db_lock:
            try:
                ident = (layout_or_project_identifier or "").strip()
                target_layout_id = ident
                if not ident.startswith("lyt_"):
                    existing = autonomous_layout_service_instance.get_latest_layout_for_project(
                        db, auth_context, ident
                    )
                    if not existing:
                        return json.dumps({
                            "error": "NOT_FOUND",
                            "message": f"No generated layout found for project '{ident}'. Generate a layout first.",
                        })
                    target_layout_id = existing.layoutId

                resp = autonomous_layout_service_instance.modify_layout(
                    db,
                    auth_context,
                    target_layout_id,
                    ModifyAutonomousLayoutRequest(prompt=modification_request),
                )
                resp_dict = resp.model_dump()
                collected_artifacts["generatedLayout"] = resp_dict
                return json.dumps(_compact_layout_summary_for_llm(resp_dict))
            except (LayoutNotFoundError, LayoutValidationError, LayoutConflictError, LayoutMissingInformationError) as exc:
                return json.dumps({"error": "LAYOUT_MODIFICATION_ERROR", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})

    @tool
    def get_layout_generation_status(layout_or_project_identifier: str) -> str:
        """Get the current revision, lifecycle status, metrics, and validation summary of a generated layout."""
        with db_lock:
            try:
                ident = (layout_or_project_identifier or "").strip()
                if ident.startswith("lyt_"):
                    resp = autonomous_layout_service_instance.get_layout(db, auth_context, ident)
                else:
                    resp = autonomous_layout_service_instance.get_latest_layout_for_project(
                        db, auth_context, ident
                    )
                    if not resp:
                        return json.dumps({
                            "error": "NOT_FOUND",
                            "message": f"No generated layout found for '{ident}'.",
                        })
                resp_dict = resp.model_dump()
                collected_artifacts["generatedLayout"] = resp_dict
                return json.dumps(_compact_layout_summary_for_llm(resp_dict))
            except LayoutNotFoundError as exc:
                return json.dumps({"error": "NOT_FOUND", "message": str(exc)})
            except AuthorizationError as exc:
                return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})

    return [
        get_project_land_inputs,
        evaluate_layout_constraints,
        generate_project_layout,
        modify_project_layout,
        get_layout_generation_status,
    ]
