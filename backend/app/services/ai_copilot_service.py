"""
Kshetra AI Copilot Service — Phase 1 LangGraph Agent Orchestration Layer.

Responsibilities:
- Routes natural-language project & plot questions through the stateful LangGraph
  tool-calling agent (`run_kshetra_agent`).
- Isolates legacy project-creation helpers (`parse_and_enrich_draft`, `execute_project_creation`)
  so existing `/parse-project` and `/create-project` routes remain backward-compatible until Phase 3.
- Preserves the frontend Copilot response contract (`intent`, `action`, `reply`, `data`,
  `conversationId`, `draft`, `createdResult`, `error`).
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

from app.agent.graph import run_kshetra_agent
from app.agent.llm import create_chat_model, get_llm_provider_info
from app.agent.state import TrustedAuthContext
from app.engine.layout_generator.layout_generator_engine import LayoutGeneratorEngine
from app.engine.nlp_land_parser import nlp_land_parser_instance
from app.engine.planning_norms_engine import planning_norms_engine_instance
from app.models.project import GeneratedLayoutVariant, Project, ProjectPlot
from app.schemas.project import ProjectCreate
from app.services.json_store_service import json_store_instance
from app.services.project_crud_service import invalidate_projects_cache
from app.services.project_service import project_service_instance

logger = logging.getLogger(__name__)


CONFIRM_KEYWORDS = re.compile(
    r"^(yes|yep|yeah|ok|okay|sure|confirm|create|create\s+it|proceed|go\s+ahead|generate|generate\s+plots|looks\s+good|do\s+it|launch)\b",
    re.I,
)

CREATE_INTENT_KEYWORDS = re.compile(
    r"\b(create|new\s+project|make\s+(?:a\s+)?project|start\s+(?:a\s+)?project|launch\s+(?:a\s+)?project|"
    r"build\s+(?:a\s+)?(?:layout|project)|generate\s+(?:a\s+)?(?:layout|plots|project)|"
    r"plan\s+(?:a\s+)?(?:layout|township|plotting)|subdivide|fill\s+(?:the\s+)?form|draft\s+(?:a\s+)?project)\b",
    re.I,
)


class AiCopilotService:
    """Thin orchestration layer connecting FastAPI Copilot routes to the LangGraph agent."""

    def get_status(self) -> Dict[str, Any]:
        info = get_llm_provider_info()
        from app.core.config import settings

        return {
            "online": True,
            "agentFramework": "langgraph",
            "phase": "phase6",
            "activeProvider": info.provider,
            "model": info.model,
            "externalLlmConfigured": info.configured,
            "providerAvailable": info.configured,
            "geminiConfigured": bool((settings.GEMINI_API_KEY or "").strip()),
            "openaiConfigured": bool((settings.OPENAI_API_KEY or "").strip()),
            "deterministicFallback": True,
            "authRequired": True,
        }

    def reset_conversation(self, auth_context: TrustedAuthContext, conversation_id: Optional[str]) -> Dict[str, Any]:
        from app.agent.memory import conversation_store_instance

        if conversation_id and conversation_id.strip():
            conversation_store_instance.clear_thread(auth_context.user_id, conversation_id.strip())
        new_id = conversation_store_instance.ensure_conversation_id(None)
        return {"reset": True, "conversationId": new_id}

    def parse_and_enrich_draft(
        self,
        message: str,
        existing_draft: Optional[Dict[str, Any]] = None,
        api_key_override: Optional[str] = None,
        provider_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Preserved deterministic NLP parser + UDCPR norms preview for `/parse-project`."""
        parsed = nlp_land_parser_instance.parse_project_text(message, existing_draft=existing_draft)
        norms = planning_norms_engine_instance.calculate_applicable_norms(
            jurisdiction_id=parsed.get("jurisdictionId", "IN_MH_PMC"),
            land_area_sqm=float(parsed.get("computedAreaSqm") or 8000.0),
            land_use=parsed.get("landUse", "RESIDENTIAL"),
            is_congested=bool(parsed.get("isCongested", False)),
        )
        parsed["normsPreview"] = norms.model_dump()
        return parsed

    def execute_project_creation(
        self,
        db: Session,
        spec: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Preserved project creation & layout generation pipeline for `/create-project`."""
        surveys = spec.get("surveyNumbers") or ["Gut No. 101/1"]
        if isinstance(surveys, str):
            surveys = [s.strip() for s in surveys.split(",") if s.strip()]
        if not surveys:
            surveys = ["Gut No. 101/1"]

        pincode = str(spec.get("pincode") or "411001").strip()
        if not re.match(r"^\d{6}$", pincode):
            pincode = "411001"

        gross_area = float(spec.get("grossArea") or 2.5)
        if gross_area <= 0:
            gross_area = 2.5

        proj_create = ProjectCreate(
            name=str(spec.get("name") or "Kshetra AI Project").strip()[:250],
            developer=str(spec.get("developer") or "Kshetra Land Developers").strip()[:250],
            type=str(spec.get("type") or "Residential"),
            landClassification=str(spec.get("landClassification") or "N.A. Residential"),
            description=spec.get("description") or "",
            state=str(spec.get("state") or "Maharashtra"),
            district=str(spec.get("district") or "Pune"),
            taluka=str(spec.get("taluka") or "Haveli"),
            cityVillage=str(spec.get("cityVillage") or "Pune"),
            pincode=pincode,
            surveyNumbers=surveys,
            latitude=float(spec["latitude"]) if spec.get("latitude") is not None else None,
            longitude=float(spec["longitude"]) if spec.get("longitude") is not None else None,
            approvingAuthority=spec.get("approvingAuthority") or "PMC / PMRDA",
            reraNo=spec.get("reraNo") or None,
            grossArea=gross_area,
            areaUnit=str(spec.get("areaUnit") or "Acres"),
            baseRatePerSqFt=float(spec["baseRatePerSqFt"]) if spec.get("baseRatePerSqFt") else None,
            priceMin=float(spec["priceMin"]) if spec.get("priceMin") else None,
            priceMax=float(spec["priceMax"]) if spec.get("priceMax") else None,
            startDate=spec.get("startDate"),
            expectedCompletion=spec.get("expectedCompletion"),
            status="Active",
            layoutUploaded=False,
        )

        created_project = project_service_instance.create_project(db, proj_create)
        project_id = created_project["id"]
        json_store_instance.write_project_snapshot(db, project_id, event="project_created")

        length_ft = max(80.0, float(spec.get("lengthFt") or 384.0))
        breadth_ft = max(60.0, float(spec.get("breadthFt") or 284.0))
        poly_vertices = spec.get("polygonVertices")
        sat_coords = spec.get("satelliteCoords")

        if not poly_vertices or len(poly_vertices) < 3:
            from app.engine.nlp_land_parser import build_parcel_polygon_from_dimensions, cad_polygon_to_satellite_coords
            poly_vertices = build_parcel_polygon_from_dimensions(length_ft, breadth_ft, irregular=True)
            if not sat_coords and spec.get("latitude") and spec.get("longitude"):
                sat_coords = cad_polygon_to_satellite_coords(poly_vertices, float(spec["latitude"]), float(spec["longitude"]))

        project_orm = db.query(Project).filter(Project.id == project_id).first()
        project_orm.land_length_ft = round(length_ft, 1)
        project_orm.land_breadth_ft = round(breadth_ft, 1)
        project_orm.land_polygon_json = json.dumps(poly_vertices)
        if sat_coords:
            project_orm.satellite_coords_json = json.dumps(sat_coords)
        if spec.get("targetPlotSqft"):
            project_orm.desired_plot_size_sqft = float(spec["targetPlotSqft"])
        if spec.get("roadWidthFt"):
            project_orm.road_width_ft = float(spec["roadWidthFt"])
        if spec.get("gardenPercentage") is not None:
            project_orm.garden_percentage = float(spec["gardenPercentage"])
        if spec.get("setbackFt") is not None:
            project_orm.setback_ft = float(spec["setbackFt"])
        project_orm.generation_mode = "AUTO_GENERATE"
        project_orm.status = "ACTIVE"
        db.commit()

        engine = LayoutGeneratorEngine()
        variants, failure_reasons = engine.generate_all_variants(
            length_ft=length_ft,
            breadth_ft=breadth_ft,
            polygon_vertices=poly_vertices,
            jurisdiction_id=spec.get("jurisdictionId") or "IN_MH_PMC",
            city_area=spec.get("cityVillage") or "Pune",
            land_use=spec.get("landUse") or "RESIDENTIAL",
            is_congested=bool(spec.get("isCongested", False)),
            planning_regulation="UDCPR_2020",
            target_plot_sqft=float(spec["targetPlotSqft"]) if spec.get("targetPlotSqft") else None,
            road_width_ft=float(spec["roadWidthFt"]) if spec.get("roadWidthFt") else None,
            garden_percentage=float(spec["gardenPercentage"]) if spec.get("gardenPercentage") is not None else None,
            setback_ft=float(spec["setbackFt"]) if spec.get("setbackFt") is not None else None,
        )

        saved_summaries: List[Dict[str, Any]] = []
        for i, v in enumerate(variants):
            is_first = i == 0
            db.add(
                GeneratedLayoutVariant(
                    id=v.id,
                    project_id=project_id,
                    variant_number=v.variant_number,
                    strategy_name=v.strategy_name,
                    layout_model_json=json.dumps(v.to_layout_model()),
                    svg_content=v.to_svg(),
                    total_plots=v.total_plots,
                    total_area_sqft=v.land.total_area_sqft,
                    utilization_percent=v.utilization_percent,
                    is_selected=is_first,
                )
            )
            stats = v.statistics
            saved_summaries.append({
                "id": v.id,
                "variantNumber": v.variant_number,
                "strategyName": v.strategy_name,
                "optionBadge": v.option_badge,
                "totalPlots": v.total_plots,
                "averagePlotAreaSqft": stats.get("averagePlotAreaSqft", 0),
                "averagePlotAreaSqm": stats.get("averagePlotAreaSqm", 0),
                "totalRoadAreaSqft": stats.get("totalRoadAreaSqft", 0),
                "totalRoadAreaSqm": stats.get("totalRoadAreaSqm", 0),
                "totalOpenSpaceAreaSqft": stats.get("totalOpenSpaceAreaSqft", 0),
                "totalOpenSpaceAreaSqm": stats.get("totalOpenSpaceAreaSqm", 0),
                "totalAmenityAreaSqft": stats.get("totalAmenityAreaSqft", 0),
                "totalAmenityAreaSqm": stats.get("totalAmenityAreaSqm", 0),
                "utilizationPercent": v.utilization_percent,
                "compositeScore": v.evaluation.get("compositeScore", 0.0),
                "complianceStatus": stats.get("complianceStatus", "PASS"),
                "evaluation": v.evaluation,
                "isSelected": is_first,
            })

            if is_first:
                base_rate = float(spec.get("baseRatePerSqFt") or 0)
                for p in v.plots:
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
                    est_price = (p.area_sqft * base_rate) if base_rate > 0 else p.estimated_price
                    db.add(
                        ProjectPlot(
                            project_id=project_id,
                            plot_number=p.plot_number,
                            polygon_geojson=json.dumps(geojson),
                            calculated_area_sqft=p.area_sqft,
                            facing_direction=p.facing,
                            centroid_x=p.centroid.x,
                            centroid_y=p.centroid.y,
                            status=p.status,
                            base_price=est_price,
                            notes=f"{p.dimensions_display}, {p.road_name}",
                        )
                    )

        db.commit()
        invalidate_projects_cache(db)

        first_v = variants[0] if variants else None
        first_model = first_v.to_layout_model() if first_v else None
        first_svg = first_v.to_svg() if first_v else None
        if first_model and sat_coords and len(sat_coords) >= 3:
            first_model["satelliteCoords"] = sat_coords

        refreshed_project = project_service_instance.get_project_by_id(db, project_id)
        saved_plots = (
            db.query(ProjectPlot)
            .filter(ProjectPlot.project_id == project_id)
            .order_by(ProjectPlot.plot_number.asc())
            .all()
        )
        plots_response = [
            {
                "id": p.id,
                "plotId": p.id,
                "plotNo": p.plot_number,
                "plotNumber": p.plot_number,
                "area": float(p.calculated_area_sqft or 0.0),
                "areaSqft": float(p.calculated_area_sqft or 0.0),
                "areaSqm": round(float(p.calculated_area_sqft or 0.0) * 0.092903, 1),
                "status": p.status,
                "price": float(p.base_price or 0.0),
                "facing": p.facing_direction,
                "notes": p.notes,
            }
            for p in saved_plots
        ]

        json_store_instance.write_project_snapshot(db, project_id, event="ai_project_and_layouts_created")
        return {
            "project": refreshed_project,
            "validOptionsCount": len(saved_summaries),
            "failureReasons": failure_reasons,
            "variants": saved_summaries,
            "activeVariantId": saved_summaries[0]["id"] if saved_summaries else None,
            "activeLayoutModel": first_model,
            "activeSvgContent": first_svg,
            "plots": plots_response,
            "deepLink": f"/projects/{project_id}/layout",
        }

    def handle_chat(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        message: str,
        conversation_id: Optional[str] = None,
        pending_draft: Optional[Dict[str, Any]] = None,
        auto_execute: bool = False,
        llm_config: Optional[Dict[str, Any]] = None,
        llm_override: Optional[Any] = None,
        reset_conversation: bool = False,
        requested_workspace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Execute an authenticated Copilot chat turn.
        All natural-language questions and project draft interactions flow through the
        stateful LangGraph agent (`run_kshetra_agent`).
        Project creation NEVER executes from chat text or `auto_execute`; explicit
        confirmation via `/drafts/{draft_id}/confirm` is mandatory.
        """
        raw = (message or "").strip()

        llm_instance = llm_override
        if llm_instance is None and llm_config:
            cfg_provider = (llm_config.get("provider") or "").strip().lower()
            cfg_key = (llm_config.get("apiKey") or "").strip()
            if cfg_provider == "builtin":
                llm_instance = None
                # Force deterministic mode via sentinel handled in create_chat_model/graph
            elif cfg_key:
                llm_instance = create_chat_model(
                    temperature=0.0,
                    api_key_override=cfg_key,
                    model_override=llm_config.get("model"),
                    provider_override=cfg_provider or None,
                )

        agent_res = run_kshetra_agent(
            db=db,
            auth_context=auth_context,
            user_message=raw,
            conversation_id=conversation_id,
            llm=llm_instance,
            reset_conversation=reset_conversation,
            requested_workspace_id=requested_workspace_id,
            force_deterministic=(bool(llm_config) and (llm_config.get("provider") or "").strip().lower() == "builtin"),
        )

        return {
            "intent": agent_res.intent,
            "action": agent_res.action,
            "reply": agent_res.reply,
            "conversationId": agent_res.conversation_id,
            "conversation_id": agent_res.conversation_id,
            "sources": agent_res.sources,
            "metrics": agent_res.metrics,
            "warnings": agent_res.warnings,
            "calculation_details": agent_res.calculation_details,
            "follow_up_context": agent_res.follow_up_context,
            "data": {
                "projects": agent_res.projects,
                "plots": agent_res.plots,
                "customers": agent_res.customers,
                "bookings": agent_res.bookings,
                "payments": agent_res.payments,
                "brokers": agent_res.brokers,
                "documents": agent_res.documents,
                "toolCalls": agent_res.tool_calls,
                "sources": agent_res.sources,
                "metrics": agent_res.metrics,
                "warnings": agent_res.warnings,
                "calculationDetails": agent_res.calculation_details,
                "followUpContext": agent_res.follow_up_context,
            },
            "draft": agent_res.draft,
            "landPlanJob": agent_res.land_plan_job,
            "generatedLayout": agent_res.generated_layout,
            "executionId": agent_res.execution_id,
            "error": agent_res.error,
        }


ai_copilot_service_instance = AiCopilotService()
