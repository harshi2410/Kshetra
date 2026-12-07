"""
Kshetra AI Copilot Service — Unified Agent Orchestrator.
Combines:
1. Natural-Language Project Creation & Auto-Layout / Plot Generation
   (runs the exact same Kshetra DB -> Boundary Lock -> UDCPR Norms -> LayoutGeneratorEngine -> ProjectPlot pipeline).
2. Omniscient ERP Querying across Projects, Plots, Customers, Brokers, Payments, Documents & UDCPR rules.
3. Optional Gemini / OpenAI LLM enhancement (automatically uses built-in Kshetra Domain AI if no key is configured).
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional
import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.engine.nlp_land_parser import nlp_land_parser_instance
from app.engine.planning_norms_engine import planning_norms_engine_instance
from app.engine.layout_generator.layout_generator_engine import LayoutGeneratorEngine
from app.models.project import Project, GeneratedLayoutVariant, ProjectPlot
from app.schemas.project import ProjectCreate
from app.services.project_service import project_service_instance
from app.services.json_store_service import json_store_instance
from app.services.ai_erp_query_engine import erp_query_engine_instance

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

MEASUREMENT_HINTS = re.compile(
    r"\b(\d+(?:\.\d+)?\s*(?:acres?|gunth?a|hectares?|ha\b|sq\.?\s*ft|sqft|sq\.?\s*m|sqm|bigha)|\d{2,4}\s*(?:x|×|by)\s*\d{2,4})\b",
    re.I,
)

ERP_QUESTION_WORDS = re.compile(
    r"\b(is\s+plot|which\s+plot|status\s+of|who\s+bought|sold|available|customer|buyer|payment|pending|"
    r"broker|document|rera\s+doc|7/12|list\s+projects|how\s+many|revenue|summary|overview|tell\s+me\s+about|show\s+me|"
    r"what\s+are|what\s+is|udcpr|planning\s*norms?|setback|open\s*space|amenity\s*space|rules?)\b",
    re.I,
)


class AiCopilotService:
    """Orchestrates conversational project creation and full-ERP intelligence."""

    def get_status(self) -> Dict[str, Any]:
        has_gemini = bool((settings.GEMINI_API_KEY or "").strip())
        has_openai = bool((settings.OPENAI_API_KEY or "").strip())
        provider = "builtin"
        if settings.AI_PROVIDER == "gemini" and has_gemini:
            provider = "gemini"
        elif settings.AI_PROVIDER == "openai" and has_openai:
            provider = "openai"
        elif settings.AI_PROVIDER == "auto":
            if has_gemini:
                provider = "gemini"
            elif has_openai:
                provider = "openai"

        return {
            "online": True,
            "activeProvider": provider,
            "builtinEngine": "Kshetra Domain AI (NLP + Geo + UDCPR 2020 + ERP Graph)",
            "externalLlmConfigured": has_gemini or has_openai,
        }

    def _try_llm_extract_project(
        self,
        message: str,
        existing_draft: Optional[Dict[str, Any]] = None,
        api_key_override: Optional[str] = None,
        provider_override: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Optionally calls Gemini or OpenAI to extract structured project JSON from complex human prose.
        Falls back silently to None so built-in NlpLandParser always succeeds.
        """
        gemini_key = (api_key_override if provider_override == "gemini" else None) or (settings.GEMINI_API_KEY or "").strip()
        openai_key = (api_key_override if provider_override == "openai" else None) or (settings.OPENAI_API_KEY or "").strip()

        if provider_override == "builtin" or (not gemini_key and not openai_key):
            return None

        system_prompt = (
            "You are a Real Estate Land Layout ERP extractor for India (Kshetra ERP). "
            "Extract ONLY a JSON object with any fields explicitly mentioned or strongly implied by the user: "
            "name, developer, type (Residential|Commercial|Mixed Use|Industrial|Farm Plots), "
            "landClassification, state, district, taluka, cityVillage, pincode, surveyNumbers (array of strings), "
            "latitude (float), longitude (float), approvingAuthority, reraNo, grossArea (float), "
            "areaUnit (Acres|Gunta|Hectares|Sq. Ft.), lengthFt (float), breadthFt (float), "
            "targetPlotSqft (float), roadWidthFt (float), gardenPercentage (float), setbackFt (float), "
            "baseRatePerSqFt (float), isCongested (bool). "
            "Convert meters to feet (1m = 3.28084ft). Output strict JSON only."
        )
        user_content = f"Existing draft: {json.dumps(existing_draft or {})}\nUser message: {message}"

        try:
            if gemini_key and (provider_override in (None, "auto", "gemini")):
                model = settings.AI_MODEL or "gemini-2.0-flash"
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
                payload = {
                    "contents": [{"role": "user", "parts": [{"text": f"{system_prompt}\n\n{user_content}"}]}],
                    "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
                }
                with httpx.Client(timeout=12.0) as client:
                    resp = client.post(url, json=payload)
                if resp.status_code == 200:
                    text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                    return json.loads(text)

            if openai_key and (provider_override in (None, "auto", "openai")):
                model = settings.AI_MODEL or "gpt-4o-mini"
                url = "https://api.openai.com/v1/chat/completions"
                payload = {
                    "model": model,
                    "temperature": 0.1,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_content},
                    ],
                }
                with httpx.Client(timeout=12.0) as client:
                    resp = client.post(url, headers={"Authorization": f"Bearer {openai_key}"}, json=payload)
                if resp.status_code == 200:
                    text = resp.json()["choices"][0]["message"]["content"]
                    return json.loads(text)
        except Exception as exc:
            logger.warning(f"External LLM extraction skipped (falling back to built-in NLP): {exc}")
        return None

    def parse_and_enrich_draft(
        self,
        message: str,
        existing_draft: Optional[Dict[str, Any]] = None,
        api_key_override: Optional[str] = None,
        provider_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Merges optional LLM extraction + deterministic NlpLandParser + live UDCPR norms evaluation.
        """
        llm_fields = self._try_llm_extract_project(
            message,
            existing_draft=existing_draft,
            api_key_override=api_key_override,
            provider_override=provider_override,
        )
        seed_draft = dict(existing_draft or {})
        if isinstance(llm_fields, dict):
            for k, v in llm_fields.items():
                if v is not None and v != "" and v != []:
                    seed_draft[k] = v

        parsed = nlp_land_parser_instance.parse_project_text(message, existing_draft=seed_draft)

        # Evaluate UDCPR 2020 norms preview for the parsed parcel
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
        """
        Executes the full Kshetra project creation + boundary lock + UDCPR layout & plot generation pipeline,
        producing the exact same DB records, JSON snapshots, variants, SVG, model, and plots as the UI wizard.
        """
        # 1. Normalize & validate ProjectCreate payload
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

        # 2. Confirm & lock land boundary + satellite coords (same as confirm_boundary + generate_layouts)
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

        json_store_instance.write_new_record("layouts", "boundary_confirmed", project_id, {
            "projectId": project_id,
            "polygon": poly_vertices,
            "satelliteCoords": sat_coords,
            "lengthFt": length_ft,
            "breadthFt": breadth_ft,
        })

        # 3. Generate UDCPR compliant layout variants & persist ProjectPlots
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
            is_first = (i == 0)
            db_variant = GeneratedLayoutVariant(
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
            db.add(db_variant)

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
                    db.add(ProjectPlot(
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
                    ))

        db.commit()

        first_v = variants[0] if variants else None
        first_model = first_v.to_layout_model() if first_v else None
        first_svg = first_v.to_svg() if first_v else None
        if first_model and sat_coords and len(sat_coords) >= 3:
            first_model["satelliteCoords"] = sat_coords

        refreshed_project = project_service_instance.get_project_by_id(db, project_id)
        saved_plots = db.query(ProjectPlot).filter(ProjectPlot.project_id == project_id).order_by(ProjectPlot.plot_number.asc()).all()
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

        json_store_instance.write_new_record("layouts", "generated_layout", project_id, {
            "projectId": project_id,
            "validOptionsCount": len(saved_summaries),
            "activeVariantId": saved_summaries[0]["id"] if saved_summaries else None,
            "plotsCount": len(plots_response),
            "createdVia": "AI_COPILOT",
        })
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
        message: str,
        pending_draft: Optional[Dict[str, Any]] = None,
        auto_execute: bool = False,
        client_context: Optional[Dict[str, Any]] = None,
        llm_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Main AI Copilot turn handler.
        Routes seamlessly between project creation/refinement, immediate execution, and full ERP Q&A.
        """
        raw = (message or "").strip()
        lower = raw.lower()
        llm_cfg = llm_config or {}
        api_key = llm_cfg.get("apiKey")
        provider = llm_cfg.get("provider")

        if not raw:
            return {
                "intent": "GENERAL_HELP",
                "reply": (
                    "Hello! I'm **Kshetra AI Copilot**. I can:\n"
                    "1. **Create a complete project & generate UDCPR plots** from plain English (e.g., *\"Create a 5 acre residential project called Royal Palms in Wagholi Pune with 1200 sqft plots and 30 ft roads\"*).\n"
                    "2. **Answer any ERP question** about your projects, plot status (sold/available), customer details, payments, brokers, or documents."
                ),
                "action": "NONE",
            }

        # Case 1: User confirms an active pending draft
        if pending_draft and CONFIRM_KEYWORDS.search(lower) and not ERP_QUESTION_WORDS.search(lower):
            result = self.execute_project_creation(db, pending_draft)
            proj = result["project"]
            top_var = result["variants"][0] if result["variants"] else None
            reply = (
                f"Created project **{proj['name']}** in **{proj['location']}** and generated **{result['validOptionsCount']}** UDCPR-compliant layout option(s)!\n"
                + (
                    f"• **Active Master Plan**: {top_var['strategyName']} — **{top_var['totalPlots']} plots** "
                    f"(avg {top_var['averagePlotAreaSqft']:,.0f} sq.ft, {top_var['utilizationPercent']:.1f}% efficiency)\n"
                    f"• **Open Space**: {top_var['totalOpenSpaceAreaSqft']:,.0f} sq.ft | **Roads**: {top_var['totalRoadAreaSqft']:,.0f} sq.ft"
                    if top_var
                    else "Project created; check failure reasons for layout constraints."
                )
            )
            return {
                "intent": "PROJECT_CREATED",
                "action": "PROJECT_CREATED",
                "reply": reply,
                "createdResult": result,
                "draft": None,
            }

        # Case 2: Determine if message is an ERP Query vs Project Creation / Refinement
        is_erp_question = bool(ERP_QUESTION_WORDS.search(lower)) and not bool(CREATE_INTENT_KEYWORDS.search(lower))
        is_create_intent = bool(CREATE_INTENT_KEYWORDS.search(lower)) or (
            bool(MEASUREMENT_HINTS.search(lower)) and not is_erp_question
        )
        is_draft_refinement = bool(pending_draft) and not is_erp_question and (
            bool(MEASUREMENT_HINTS.search(lower))
            or bool(re.search(r"\b(change|update|set|rename|make|use|name|developer|survey|gut|road|rate|pincode|city|location|plot\s*size)\b", lower))
        )

        if is_create_intent or is_draft_refinement:
            draft = self.parse_and_enrich_draft(
                raw,
                existing_draft=pending_draft if is_draft_refinement else None,
                api_key_override=api_key,
                provider_override=provider,
            )

            # Check if user asked for instant execution ("create and generate", autoExecute flag)
            instant_words = bool(re.search(r"\b(now|immediately|directly|instant|auto\s*create|and\s+generate\s+plots?)\b", lower))
            if auto_execute or (instant_words and "name" in draft.get("extractedFields", [])):
                result = self.execute_project_creation(db, draft)
                proj = result["project"]
                top_var = result["variants"][0] if result["variants"] else None
                reply = (
                    f"Project **{proj['name']}** created & boundary locked at **{proj['location']}**!\n"
                    + (
                        f"• Generated **{result['validOptionsCount']}** UDCPR 2020 layout option(s) with **{top_var['totalPlots']} plots** "
                        f"(avg {top_var['averagePlotAreaSqft']:,.0f} sq.ft, {top_var['utilizationPercent']:.1f}% plot efficiency).\n"
                        f"• Click **Open Interactive Layout Map** below to view the 2D CAD & Satellite view or click any plot."
                        if top_var
                        else "Project created. Review layout constraints to regenerate."
                    )
                )
                return {
                    "intent": "PROJECT_CREATED",
                    "action": "PROJECT_CREATED",
                    "reply": reply,
                    "createdResult": result,
                    "draft": None,
                }

            extracted_list = ", ".join(draft.get("extractedFields") or ["smart defaults"])
            norms = draft.get("normsPreview") or {}
            missing_note = ""
            if draft.get("missingSuggestions"):
                missing_note = "\n• **Auto-filled defaults**: " + "; ".join(draft["missingSuggestions"])

            reply = (
                f"I understood your project requirements (parsed: `{extracted_list}`). Here is the structured **Kshetra Project & UDCPR Blueprint**:\n"
                f"• **Project**: {draft['name']} ({draft['type']} · {draft['landClassification']})\n"
                f"• **Location**: {draft['cityVillage']}, {draft['taluka']}, {draft['district']} ({draft['pincode']}) — `{draft['latitude']}, {draft['longitude']}`\n"
                f"• **Land Size**: {draft['grossArea']} {draft['areaUnit']} (~{draft['computedAreaSqft']:,.0f} sq.ft · {draft['lengthFt']} × {draft['breadthFt']} ft)\n"
                f"• **Planning Authority**: {draft['approvingAuthority']} (`{draft['jurisdictionId']}`) — Road {norms.get('internalRoadWidthM', 9.0)}m, Open Space {norms.get('openSpacePercentage', 10)}%\n"
                f"• **Target Plot**: ~{draft['targetPlotSqft']:,.0f} sq.ft · Base Rate ₹{draft['baseRatePerSqFt']:,.0f}/sq.ft"
                f"{missing_note}\n\n"
                f"Reply to tweak any detail, or click **Create Project & Generate Plots** below!"
            )
            return {
                "intent": "PROJECT_DRAFT",
                "action": "PREVIEW_DRAFT",
                "reply": reply,
                "draft": draft,
            }

        # Case 3: Grounded ERP Query (Projects, Plots, Customers, Payments, Brokers, Documents, Norms)
        query_res = erp_query_engine_instance.answer_query(db, raw, client_context=client_context)
        return {
            "intent": query_res["intent"],
            "action": "ERP_QUERY_RESULT",
            "reply": query_res["reply"],
            "data": query_res.get("data") or {},
            "draft": pending_draft,
        }


ai_copilot_service_instance = AiCopilotService()
