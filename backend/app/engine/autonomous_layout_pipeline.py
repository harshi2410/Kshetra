"""
Phase 5 Autonomous Layout Generation, Constraint Evaluation & Geometry Validation Pipeline.

Connects existing Kshetra engines without duplicating them:
- `planning_norms_engine_instance` (regulatory baselines)
- `nlp_land_parser` (`AUTHORITY_PATTERNS`, `FT_PER_METER`, `SQFT_PER_*`)
- `LandParser`, `RoadNetworkGenerator`, `AmenityPlacer`, `PlotSubdivider`, `LayoutScorer`, `render_clean_svg`
- `ConstraintValidationEngine` & `GeometryEngine`
- `LayoutExporter` (RFC 7946 GeoJSON)

Design Invariants:
1. Pure deterministic geometry & constraint computation — LLM NEVER invents coordinates or areas.
2. Never invents land dimensions, boundaries, scales, or regulatory approvals.
3. Never claims regulatory compliance unless jurisdiction AND scale/inputs are verified.
4. Never silently relaxes a mandatory constraint when inputs cannot satisfy it.
5. Never exposes raw DB objects or internal filesystem paths.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import statistics
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

from shapely.geometry import Polygon as ShapelyPolygon
from shapely.ops import unary_union
from shapely.validation import explain_validity

from app.engine.constraint_validation_engine import constraint_validation_engine_instance
from app.engine.layout_exporter import LayoutExporter
from app.engine.layout_generator.amenity_placer import AmenityPlacer, AmenityZone
from app.engine.layout_generator.land_parser import LandParser, ParsedLand, Point
from app.engine.layout_generator.layout_generator_engine import render_clean_svg
from app.engine.layout_generator.layout_optimizer import LayoutOptimizer
from app.engine.layout_generator.plot_subdivider import GeneratedPlot, PlotSubdivider
from app.engine.layout_generator.road_network_generator import RoadNetwork, RoadNetworkGenerator
from app.engine.layout_scorer import layout_scorer_instance
from app.engine.nlp_land_parser import (
    AUTHORITY_PATTERNS,
    FT_PER_METER,
    SQFT_PER_SQM,
)
from app.engine.planning_norms_engine import (
    MAHARASHTRA_AUTHORITIES,
    PRESETS,
    planning_norms_engine_instance,
)
from app.schemas.autonomous_layout import (
    ConstraintSource,
    LayoutInputIR,
    LayoutUserRequirements,
    PlanningConstraintItem,
    StructuredPlanningConstraints,
    ValidationOutcome,
)

SQFT_TO_SQM = 0.09290304


def _r2(val: float) -> float:
    return float(Decimal(str(float(val))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def compute_boundary_fingerprint(polygon: List[List[float]], crs: str = "LOCAL_CARTESIAN_FT") -> str:
    canonical = json.dumps(
        {"crs": crs, "polygon": [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in polygon]},
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_layout_requirements_nl(
    prompt: Optional[str],
    base_requirements: Optional[LayoutUserRequirements] = None,
) -> Tuple[LayoutUserRequirements, Dict[str, Any]]:
    """
    Deterministically extract structured layout generation parameters and modification intents
    from natural-language user prompts.
    """
    req = base_requirements.model_copy(deep=True) if base_requirements else LayoutUserRequirements()
    raw = (prompt or "").strip()
    lower = raw.lower()
    meta: Dict[str, Any] = {
        "extracted": [],
        "keepBoundaryUnchanged": bool(re.search(r"\bkeep\s+(?:the\s+)?boundary\s+unchanged\b", lower)),
        "requestedAlternative": None,
        "modificationCues": [],
    }
    if not raw:
        return req, meta

    # Jurisdiction / planning authority
    for pattern, auth_id, _ in AUTHORITY_PATTERNS:
        if re.search(pattern, lower):
            req.jurisdictionId = auth_id
            meta["extracted"].append("jurisdictionId")
            break
    if not req.jurisdictionId:
        if re.search(r"\bbda\b|bangalore|bengaluru", lower):
            req.jurisdictionId = "IN_KA_BDA"
            meta["extracted"].append("jurisdictionId")
        elif re.search(r"\bhmda\b|\bghmc\b|hyderabad", lower):
            req.jurisdictionId = "IN_TS_HMDA"
            meta["extracted"].append("jurisdictionId")
        elif re.search(r"\bcmda\b|\bdtcp\b|chennai", lower):
            req.jurisdictionId = "IN_TN_CMDA"
            meta["extracted"].append("jurisdictionId")

    # Land use & congested area
    if re.search(r"\bcommercial\b", lower):
        req.landUse = "COMMERCIAL"
        meta["extracted"].append("landUse")
    elif re.search(r"\bmixed[\s-]*use\b", lower):
        req.landUse = "MIXED_USE"
        meta["extracted"].append("landUse")
    elif re.search(r"\baffordable\b|\bews\b", lower):
        req.landUse = "AFFORDABLE"
        meta["extracted"].append("landUse")
    elif re.search(r"\bresidential\b", lower):
        req.landUse = "RESIDENTIAL"
        meta["extracted"].append("landUse")

    if re.search(r"\bgaothan\b|\bcongested\b", lower):
        req.isCongested = True
        meta["extracted"].append("isCongested")

    # Explicit plot dimensions (e.g., 30x40 ft) or area (e.g., 1500 sqft)
    m_pdim = re.search(
        r"(?:plot(?:s|\s+size|\s+area)?\s*(?:of|to|around|approx|about|:|=)?\s*)?"
        r"(\d{2,3}(?:\.\d+)?)\s*(?:x|×|by|\*)\s*(\d{2,3}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)?\s*(?:plots?)?",
        lower,
    )
    if m_pdim and ("plot" in lower or float(m_pdim.group(1)) <= 150):
        pw = float(m_pdim.group(1))
        ph = float(m_pdim.group(2))
        unit = m_pdim.group(3) or "ft"
        if unit.startswith("m"):
            pw *= FT_PER_METER
            ph *= FT_PER_METER
        req.targetPlotSqft = round(pw * ph, 2)
        meta["extracted"].append("targetPlotSqft")

    m_parea = re.search(
        r"(?:plot(?:s|\s+size|\s+area)?\s*(?:of|to|around|approx|about|:|=)?\s*|each\s+plot\s*(?:of)?\s*)"
        r"(\d{3,5}(?:\.\d+)?)\s*(sq\.?\s*ft|sqft|square\s*feet|sq\.?\s*m|sqm|square\s*meters)",
        lower,
    )
    if m_parea:
        val = float(m_parea.group(1))
        if "m" in m_parea.group(2):
            val *= SQFT_PER_SQM
        req.targetPlotSqft = round(val, 2)
        meta["extracted"].append("targetPlotSqft")

    # Explicit target plot count (e.g., "24 plots")
    m_pcount = re.search(r"\b(\d{1,3})\s+plots?\b", lower)
    if m_pcount:
        req.targetPlotCount = int(m_pcount.group(1))
        meta["extracted"].append("targetPlotCount")

    # Explicit road width
    m_road = re.search(
        r"(\d{1,3}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)\s*(?:wide\s*)?(?:internal\s*|main\s*)?roads?|"
        r"roads?(?:\s+width)?\s*(?:of|to|is|=|:)?\s*(\d{1,3}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)",
        lower,
    )
    if m_road:
        rv = float(m_road.group(1) or m_road.group(3))
        ru = m_road.group(2) or m_road.group(4) or "ft"
        if ru.startswith("m"):
            rv *= FT_PER_METER
        rv_round = round(rv, 2)
        if "internal" in lower:
            req.internalRoadWidthFt = rv_round
            meta["extracted"].append("internalRoadWidthFt")
        else:
            req.roadWidthFt = rv_round
            meta["extracted"].append("roadWidthFt")

    # Explicit open space %
    m_open = re.search(
        r"(\d{1,2}(?:\.\d+)?)\s*%\s*(?:open\s*(?:space|area|areas)|garden|recreational|park)",
        lower,
    )
    if m_open:
        req.openSpacePercentage = round(float(m_open.group(1)), 2)
        meta["extracted"].append("openSpacePercentage")

    # Explicit setback
    m_sb = re.search(
        r"(\d{1,2}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)\s*setback|"
        r"setback\s*(?:of|to|is|=|:)?\s*(\d{1,2}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)",
        lower,
    )
    if m_sb:
        sv = float(m_sb.group(1) or m_sb.group(3))
        su = m_sb.group(2) or m_sb.group(4) or "ft"
        if su.startswith("m"):
            sv *= FT_PER_METER
        req.setbackFt = round(sv, 2)
        meta["extracted"].append("setbackFt")

    # Qualitative modification cues
    if re.search(r"\b(increase|wider|widen|bigger)\b.*\broad|\broad.*\b(wider|increase)\b", lower):
        meta["modificationCues"].append("increase_road_width")
        req.preferredAlternativeFocus = "wide_roads"
    if re.search(r"\b(reduce|fewer|less|decrease)\b.*\bplots?\b|\b(larger|bigger)\s+plots?\b", lower):
        meta["modificationCues"].append("larger_fewer_plots")
    if re.search(r"\b(more|increase)\b.*\bplots?\b|\bsmaller\s+plots?\b", lower):
        meta["modificationCues"].append("more_plots")
        req.preferredAlternativeFocus = "plot_count"
    if re.search(r"\buniform\b|\bconsistent\b|\bequal\b.*\bplots?\b", lower):
        req.uniformPlots = True
        meta["modificationCues"].append("uniform_plots")
        req.preferredAlternativeFocus = "uniform"
    if re.search(r"\b(more|allocate\s+more|increase)\b.*\b(open\s*(?:area|space)|green|park|garden)\b", lower):
        meta["modificationCues"].append("more_open_space")
        req.preferredAlternativeFocus = "open_space"
    if re.search(r"\b(another|different|next|other)\s+alternative\b|\balternative\s*([abc123])\b|\boption\s*([123abc])\b", lower):
        m_alt = re.search(r"\b(?:alternative|option)\s*([abc123])\b", lower)
        if m_alt:
            tok = m_alt.group(1).upper()
            alt_map = {"1": "A", "2": "B", "3": "C", "A": "A", "B": "B", "C": "C"}
            meta["requestedAlternative"] = alt_map.get(tok)
        else:
            meta["modificationCues"].append("cycle_alternative")

    return req, meta


def apply_nl_modification_to_requirements(
    prev_req: LayoutUserRequirements,
    prev_effective: Dict[str, Any],
    mod_prompt: Optional[str],
    explicit_req: Optional[LayoutUserRequirements] = None,
) -> Tuple[LayoutUserRequirements, Dict[str, Any], str]:
    """
    Merge explicit modification overrides or natural-language deltas onto previous parameters.
    Returns `(new_requirements, meta, change_summary)`.
    """
    merged = prev_req.model_copy(deep=True)
    parsed_delta, meta = parse_layout_requirements_nl(mod_prompt, explicit_req)
    changes: List[str] = []

    # Copy any explicit fields provided in parsed_delta
    for fld in (
        "targetPlotSqft",
        "targetPlotCount",
        "roadWidthFt",
        "internalRoadWidthFt",
        "openSpacePercentage",
        "amenitySpacePercentage",
        "setbackFt",
        "jurisdictionId",
        "landUse",
        "isCongested",
        "preferredAlternativeFocus",
        "allowUserOverrideOfNorms",
    ):
        val = getattr(parsed_delta, fld, None)
        if val is not None and val != getattr(merged, fld, None):
            setattr(merged, fld, val)
            changes.append(f"{fld}={val}")

    if parsed_delta.uniformPlots and not merged.uniformPlots:
        merged.uniformPlots = True
        changes.append("uniformPlots=True")

    cues = meta.get("modificationCues") or []
    cur_main_road = float(prev_effective.get("mainRoadWidthFt") or 39.37)
    cur_int_road = float(prev_effective.get("internalRoadWidthFt") or 29.53)
    cur_plot_sqft = float(prev_effective.get("targetPlotSqft") or 1200.0)
    cur_open_pct = float(prev_effective.get("openSpacePercentage") or 10.0)

    if "increase_road_width" in cues and "roadWidthFt" not in meta["extracted"] and "internalRoadWidthFt" not in meta["extracted"]:
        new_main = round(min(60.0, cur_main_road + 6.0), 2)
        new_int = round(min(45.0, cur_int_road + 4.0), 2)
        merged.roadWidthFt = new_main
        merged.internalRoadWidthFt = new_int
        changes.append(f"increased road widths (main={new_main}ft, internal={new_int}ft)")

    if "larger_fewer_plots" in cues and "targetPlotSqft" not in meta["extracted"] and "targetPlotCount" not in meta["extracted"]:
        new_sqft = round(cur_plot_sqft * 1.25, 2)
        merged.targetPlotSqft = new_sqft
        merged.targetPlotCount = None
        changes.append(f"increased target plot area to {new_sqft} sqft (fewer plots)")

    if "more_plots" in cues and "targetPlotSqft" not in meta["extracted"] and "targetPlotCount" not in meta["extracted"]:
        new_sqft = round(max(600.0, cur_plot_sqft * 0.85), 2)
        merged.targetPlotSqft = new_sqft
        merged.targetPlotCount = None
        changes.append(f"reduced target plot area to {new_sqft} sqft (higher plot count)")

    if "more_open_space" in cues and "openSpacePercentage" not in meta["extracted"]:
        new_open = round(min(35.0, cur_open_pct + 5.0), 2)
        merged.openSpacePercentage = new_open
        changes.append(f"increased open space to {new_open}%")

    if "uniform_plots" in cues:
        changes.append("enabled uniform plot sizing")

    summary = "; ".join(changes) if changes else (mod_prompt or "Regenerated layout revision")
    return merged, meta, summary


def resolve_jurisdiction_from_project(
    project_dict: Dict[str, Any],
    req: LayoutUserRequirements,
) -> Tuple[Optional[str], bool, str]:
    """
    Resolve planning jurisdiction strictly from explicit user input or verified project location/authority.
    Never silently assumes Maharashtra UDCPR for an unknown out-of-state or unspecified project.
    """
    if req.jurisdictionId and (req.jurisdictionId in MAHARASHTRA_AUTHORITIES or req.jurisdictionId in PRESETS):
        return req.jurisdictionId, True, "user_requirement"

    loc = project_dict.get("locationDetails") or {}
    land = project_dict.get("landDetails") or {}
    auth_text = str(land.get("approvingAuthority") or "").lower()
    city = str(loc.get("cityVillage") or "").lower()
    state = str(loc.get("state") or "").lower()

    for pattern, auth_id, _ in AUTHORITY_PATTERNS:
        if re.search(pattern, auth_text):
            return auth_id, True, "project_baseline"

    if "maharashtra" in state:
        if "pimpri" in city or "pcmc" in city or "wakad" in city:
            return "IN_MH_PCMC", True, "project_baseline"
        if "pune" in city:
            return "IN_MH_PMC", True, "project_baseline"
        if "nagpur" in city:
            return "IN_MH_NMC", True, "project_baseline"
        if "mumbai" in city:
            return "IN_MH_BMC", True, "project_baseline"
        if "thane" in city:
            return "IN_MH_TMC", True, "project_baseline"
        if "nashik" in city:
            return "IN_MH_NASHIK", True, "project_baseline"
        return "IN_MH_UDCPR_STANDARD", True, "project_baseline"

    if "karnataka" in state and ("bengaluru" in city or "bangalore" in city):
        return "IN_KA_BDA", True, "project_baseline"
    if "telangana" in state and "hyderabad" in city:
        return "IN_TS_HMDA", True, "project_baseline"
    if "tamil nadu" in state and "chennai" in city:
        return "IN_TN_CMDA", True, "project_baseline"

    return None, False, "unspecified"


def build_structured_planning_constraints(
    *,
    land_area_sqm: float,
    project_dict: Dict[str, Any],
    req: LayoutUserRequirements,
    scale_verified: bool,
) -> Tuple[StructuredPlanningConstraints, Dict[str, Any]]:
    """
    Construct typed planning constraints distinguishing user requirements, verified
    regulatory norms, and unspecified rules. Never silently relaxes mandatory constraints.
    """
    jurisdiction_id, jurisdiction_known, jur_source = resolve_jurisdiction_from_project(project_dict, req)
    land_use = (req.landUse or project_dict.get("type") or "RESIDENTIAL").upper()
    if "COMMERCIAL" in land_use:
        land_use = "COMMERCIAL"
    elif "MIXED" in land_use:
        land_use = "MIXED_USE"
    elif "AFFORDABLE" in land_use or "EWS" in land_use:
        land_use = "AFFORDABLE"
    else:
        land_use = "RESIDENTIAL"

    is_congested = bool(req.isCongested)
    warnings: List[str] = []
    missing_inputs: List[str] = []
    contradictions: List[str] = []
    items: List[PlanningConstraintItem] = []

    if jurisdiction_known and jurisdiction_id:
        if jurisdiction_id in MAHARASHTRA_AUTHORITIES:
            norms = planning_norms_engine_instance.calculate_applicable_norms(
                jurisdiction_id=jurisdiction_id,
                land_area_sqm=land_area_sqm,
                land_use=land_use,
                is_congested=is_congested,
            )
            authority_name = norms.authorityName
            regulation = norms.applicableRegulation
            reg_min_plot_sqft = norms.minPlotAreaSqft
            reg_min_frontage_ft = norms.minFrontageFt
            reg_min_depth_ft = norms.minPlotDepthFt
            reg_internal_road_ft = norms.internalRoadWidthFt
            reg_main_road_ft = norms.mainRoadWidthFt
            reg_open_pct = norms.openSpacePercentage
            reg_amenity_pct = norms.amenitySpacePercentage
            reg_utility_pct = norms.utilitySpacePercentage
            reg_setback_ft = norms.outerBoundarySetbackFt
        else:
            preset = planning_norms_engine_instance.get_preset(jurisdiction_id)
            authority_name = preset.authority
            regulation = preset.authorityCitation
            reg_min_plot_sqft = preset.minPlotAreaSqft
            reg_min_frontage_ft = preset.minFrontageFt
            reg_min_depth_ft = preset.minPlotDepthFt
            reg_internal_road_ft = preset.internalRoadWidthFt
            reg_main_road_ft = preset.mainRoadWidthFt
            reg_open_pct = preset.openSpacePercentage
            reg_amenity_pct = preset.amenitySpacePercentage
            reg_utility_pct = preset.utilitySpacePercentage
            reg_setback_ft = preset.outerBoundarySetbackFt

        reg_source = ConstraintSource.VERIFIED_REGULATORY_NORM
        citation = regulation
    else:
        authority_name = None
        regulation = None
        reg_min_plot_sqft = None
        reg_min_frontage_ft = None
        reg_min_depth_ft = None
        reg_internal_road_ft = None
        reg_main_road_ft = None
        reg_open_pct = None
        reg_amenity_pct = None
        reg_utility_pct = None
        reg_setback_ft = None
        reg_source = ConstraintSource.UNSPECIFIED
        citation = None
        missing_inputs.append("Applicable planning authority / jurisdiction (state or municipal authority).")
        warnings.append(
            "Planning jurisdiction is unspecified; statutory compliance cannot be claimed. "
            "Using geometric planning defaults or explicit user parameters for candidate layout generation."
        )

    if not scale_verified:
        warnings.append(
            "Boundary scale/CRS is not verified against a calibrated survey; real-world regulatory compliance cannot be certified."
        )

    # Effective parameter resolution + mandatory contradiction checks (never silently relax!)
    # 1. Minimum plot area
    eff_min_plot_sqft = reg_min_plot_sqft if reg_min_plot_sqft is not None else 1000.0
    eff_target_plot_sqft = req.targetPlotSqft or project_dict.get("desiredPlotSizeSqft") or eff_min_plot_sqft
    if reg_min_plot_sqft is not None and req.targetPlotSqft is not None and req.targetPlotSqft < reg_min_plot_sqft:
        msg = (
            f"Requested plot area ({req.targetPlotSqft:.1f} sqft) is below the regulatory minimum "
            f"({reg_min_plot_sqft:.1f} sqft under {authority_name})."
        )
        contradictions.append(msg)
        if not req.allowUserOverrideOfNorms:
            eff_target_plot_sqft = reg_min_plot_sqft

    items.append(
        PlanningConstraintItem(
            key="minPlotAreaSqft",
            label="Minimum Plot Area",
            value=round(eff_min_plot_sqft, 2),
            unit="sqft",
            source=reg_source if reg_min_plot_sqft is not None else ConstraintSource.UNSPECIFIED,
            applicability="applicable" if jurisdiction_known else "unspecified",
            mandatory=jurisdiction_known,
            regulatoryCitation=citation,
        )
    )
    items.append(
        PlanningConstraintItem(
            key="targetPlotAreaSqft",
            label="Target Plot Area",
            value=round(float(eff_target_plot_sqft), 2),
            unit="sqft",
            source=ConstraintSource.USER_REQUIREMENT if req.targetPlotSqft else (
                reg_source if jurisdiction_known else ConstraintSource.PROJECT_BASELINE
            ),
            applicability="applicable",
            mandatory=False,
        )
    )

    # 2. Minimum plot dimensions (frontage & depth)
    eff_min_frontage_ft = reg_min_frontage_ft if reg_min_frontage_ft is not None else 20.0
    eff_min_depth_ft = reg_min_depth_ft if reg_min_depth_ft is not None else 35.0
    items.append(
        PlanningConstraintItem(
            key="minFrontageFt",
            label="Minimum Plot Frontage",
            value=round(eff_min_frontage_ft, 2),
            unit="ft",
            source=reg_source if reg_min_frontage_ft is not None else ConstraintSource.UNSPECIFIED,
            applicability="applicable" if jurisdiction_known else "unspecified",
            mandatory=jurisdiction_known,
            regulatoryCitation=citation,
        )
    )
    items.append(
        PlanningConstraintItem(
            key="minPlotDepthFt",
            label="Minimum Plot Depth",
            value=round(eff_min_depth_ft, 2),
            unit="ft",
            source=reg_source if reg_min_depth_ft is not None else ConstraintSource.UNSPECIFIED,
            applicability="applicable" if jurisdiction_known else "unspecified",
            mandatory=jurisdiction_known,
            regulatoryCitation=citation,
        )
    )

    # 3. Road widths (internal & main)
    eff_internal_road_ft = req.internalRoadWidthFt or req.roadWidthFt or reg_internal_road_ft or 29.53
    eff_main_road_ft = req.roadWidthFt or reg_main_road_ft or max(eff_internal_road_ft, 39.37)

    if reg_internal_road_ft is not None and req.internalRoadWidthFt is not None and req.internalRoadWidthFt < reg_internal_road_ft - 0.1:
        contradictions.append(
            f"Requested internal road width ({req.internalRoadWidthFt:.1f} ft) is narrower than the mandatory minimum "
            f"({reg_internal_road_ft:.1f} ft under {authority_name})."
        )
    if reg_internal_road_ft is not None and req.roadWidthFt is not None and req.roadWidthFt < reg_internal_road_ft - 0.1:
        contradictions.append(
            f"Requested road width ({req.roadWidthFt:.1f} ft) is narrower than the mandatory minimum "
            f"({reg_internal_road_ft:.1f} ft under {authority_name})."
        )

    items.append(
        PlanningConstraintItem(
            key="internalRoadWidthFt",
            label="Internal Road Width",
            value=round(float(eff_internal_road_ft), 2),
            unit="ft",
            source=ConstraintSource.USER_REQUIREMENT if (req.internalRoadWidthFt or req.roadWidthFt) else reg_source,
            applicability="applicable" if (jurisdiction_known or req.internalRoadWidthFt or req.roadWidthFt) else "unspecified",
            mandatory=jurisdiction_known,
            regulatoryCitation=citation,
        )
    )
    items.append(
        PlanningConstraintItem(
            key="mainRoadWidthFt",
            label="Main Access Road Width",
            value=round(float(eff_main_road_ft), 2),
            unit="ft",
            source=ConstraintSource.USER_REQUIREMENT if req.roadWidthFt else reg_source,
            applicability="applicable" if (jurisdiction_known or req.roadWidthFt) else "unspecified",
            mandatory=jurisdiction_known,
            regulatoryCitation=citation,
        )
    )

    # 4. Setbacks
    eff_setback_ft = req.setbackFt if req.setbackFt is not None else (
        reg_setback_ft if reg_setback_ft is not None else (project_dict.get("setbackFt") or 10.0)
    )
    if reg_setback_ft is not None and req.setbackFt is not None and req.setbackFt < reg_setback_ft - 0.1:
        contradictions.append(
            f"Requested outer boundary setback ({req.setbackFt:.1f} ft) is below the regulatory minimum "
            f"({reg_setback_ft:.1f} ft under {authority_name})."
        )
    items.append(
        PlanningConstraintItem(
            key="outerBoundarySetbackFt",
            label="Outer Boundary Setback",
            value=round(float(eff_setback_ft), 2),
            unit="ft",
            source=ConstraintSource.USER_REQUIREMENT if req.setbackFt is not None else reg_source,
            applicability="applicable" if (jurisdiction_known or req.setbackFt is not None) else "unspecified",
            mandatory=jurisdiction_known,
            regulatoryCitation=citation,
        )
    )

    # 5. Open-space & amenity allocation
    eff_open_pct = req.openSpacePercentage if req.openSpacePercentage is not None else (
        reg_open_pct if reg_open_pct is not None else 10.0
    )
    if reg_open_pct is not None and reg_open_pct > 0 and req.openSpacePercentage is not None and req.openSpacePercentage < reg_open_pct - 0.1:
        contradictions.append(
            f"Requested open space ({req.openSpacePercentage:.1f}%) is below the mandatory minimum "
            f"({reg_open_pct:.1f}% under {authority_name})."
        )
    eff_amenity_pct = req.amenitySpacePercentage if req.amenitySpacePercentage is not None else (
        reg_amenity_pct if reg_amenity_pct is not None else 0.0
    )
    if reg_amenity_pct is not None and reg_amenity_pct > 0 and req.amenitySpacePercentage is not None and req.amenitySpacePercentage < reg_amenity_pct - 0.1:
        contradictions.append(
            f"Requested civic amenity space ({req.amenitySpacePercentage:.1f}%) is below the mandatory minimum "
            f"({reg_amenity_pct:.1f}% under {authority_name})."
        )
    eff_utility_pct = reg_utility_pct if reg_utility_pct is not None else 1.0

    items.append(
        PlanningConstraintItem(
            key="openSpacePercentage",
            label="Recreational Open Space",
            value=round(float(eff_open_pct), 2),
            unit="%",
            source=ConstraintSource.USER_REQUIREMENT if req.openSpacePercentage is not None else reg_source,
            applicability="applicable" if (jurisdiction_known or req.openSpacePercentage is not None) else "unspecified",
            mandatory=bool(jurisdiction_known and (reg_open_pct or 0) > 0),
            regulatoryCitation=citation,
        )
    )
    items.append(
        PlanningConstraintItem(
            key="amenitySpacePercentage",
            label="Civic Amenity Allocation",
            value=round(float(eff_amenity_pct), 2),
            unit="%",
            source=ConstraintSource.USER_REQUIREMENT if req.amenitySpacePercentage is not None else reg_source,
            applicability="applicable" if (jurisdiction_known or req.amenitySpacePercentage is not None) else "unspecified",
            mandatory=bool(jurisdiction_known and (reg_amenity_pct or 0) > 0),
            regulatoryCitation=citation,
        )
    )

    if req.targetPlotCount is not None:
        items.append(
            PlanningConstraintItem(
                key="targetPlotCount",
                label="Target Plot Count",
                value=req.targetPlotCount,
                unit="plots",
                source=ConstraintSource.USER_REQUIREMENT,
                applicability="applicable",
                mandatory=False,
            )
        )

    claimable = bool(jurisdiction_known and scale_verified and not contradictions)
    basis_note = (
        f"Evaluated against {authority_name} ({regulation}) with calibrated scale."
        if claimable
        else (
            "Regulatory compliance cannot be certified because "
            + ("planning jurisdiction is unspecified" if not jurisdiction_known else "")
            + (" and " if (not jurisdiction_known and not scale_verified) else "")
            + ("boundary scale is unverified" if not scale_verified else "")
            + (" and user requirements conflict with mandatory norms" if contradictions else "")
            + "."
        ).replace("because  and ", "because ").strip()
    )

    structured = StructuredPlanningConstraints(
        jurisdictionId=jurisdiction_id,
        jurisdictionKnown=jurisdiction_known,
        authorityName=authority_name,
        applicableRegulation=regulation,
        landUse=land_use,
        isCongested=is_congested,
        regulatoryComplianceClaimable=claimable,
        complianceBasisNote=basis_note,
        constraints=items,
        missingInputs=missing_inputs,
        contradictions=contradictions,
        warnings=warnings,
    )

    effective_params = {
        "jurisdictionId": jurisdiction_id,
        "jurisdictionKnown": jurisdiction_known,
        "landUse": land_use,
        "isCongested": is_congested,
        "minPlotSqft": float(eff_min_plot_sqft),
        "targetPlotSqft": float(eff_target_plot_sqft),
        "minFrontageFt": float(eff_min_frontage_ft),
        "minPlotDepthFt": float(eff_min_depth_ft),
        "mainRoadWidthFt": float(eff_main_road_ft),
        "internalRoadWidthFt": float(eff_internal_road_ft),
        "regulatoryMinRoadWidthFt": float(reg_internal_road_ft) if reg_internal_road_ft is not None else 0.0,
        "regulatoryMinOpenSpacePct": float(reg_open_pct) if reg_open_pct is not None else 0.0,
        "regulatoryMinAmenityPct": float(reg_amenity_pct) if reg_amenity_pct is not None else 0.0,
        "setbackFt": float(eff_setback_ft),
        "openSpacePercentage": float(eff_open_pct),
        "amenitySpacePercentage": float(eff_amenity_pct),
        "utilitySpacePercentage": float(eff_utility_pct),
        "targetPlotCount": req.targetPlotCount,
        "uniformPlots": req.uniformPlots,
    }
    return structured, effective_params


def _polygon_from_pts(pts: Any) -> Tuple[Optional[ShapelyPolygon], List[str]]:
    """Construct raw ShapelyPolygon WITHOUT auto-repairing so self-intersections are honestly caught."""
    issues: List[str] = []
    if not isinstance(pts, list) or len(pts) < 3:
        return None, ["Polygon must contain at least 3 vertices."]

    coords: List[Tuple[float, float]] = []
    for pt in pts:
        if isinstance(pt, dict) and "x" in pt and "y" in pt:
            x, y = pt["x"], pt["y"]
        elif isinstance(pt, (list, tuple)) and len(pt) >= 2:
            x, y = pt[0], pt[1]
        elif hasattr(pt, "x") and hasattr(pt, "y"):
            x, y = pt.x, pt.y
        else:
            return None, ["Invalid vertex coordinate format."]
        try:
            fx, fy = float(x), float(y)
        except (TypeError, ValueError):
            return None, ["Non-numeric coordinate value."]
        if not (math.isfinite(fx) and math.isfinite(fy)):
            return None, ["Non-finite (NaN/Inf) coordinate value."]
        coords.append((fx, fy))

    # Zero-length edge check (excluding closing repeat if matching first)
    ring = coords if coords[0] == coords[-1] else [*coords, coords[0]]
    for i in range(len(ring) - 1):
        if math.hypot(ring[i + 1][0] - ring[i][0], ring[i + 1][1] - ring[i][1]) <= 1e-6:
            issues.append("Zero-length edge / consecutive duplicate vertex detected.")
            break

    if len(ring) < 4:
        return None, [*issues, "Degenerate polygon with fewer than 3 distinct edges."]

    poly = ShapelyPolygon(ring)
    if not poly.is_valid:
        issues.append(f"Self-intersecting or topologically invalid ring: {explain_validity(poly)}")
    if poly.is_empty or poly.area <= 1.0:
        issues.append("Degenerate polygon with near-zero area.")
    return poly, issues


def validate_generated_layout_geometry(
    *,
    input_ir: LayoutInputIR,
    constraints: StructuredPlanningConstraints,
    effective_params: Dict[str, Any],
    boundary_pts: List[List[float]],
    plots: List[GeneratedPlot],
    roads: RoadNetwork,
    amenities: List[AmenityZone],
) -> Dict[str, Any]:
    """
    Comprehensive Phase 5 geometry + planning constraint validation.
    Distinguishes: `valid`, `valid_with_warnings`, `invalid`, `needs_user_review`.
    """
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    def add_err(code: str, entity_id: str, message: str) -> None:
        errors.append({"code": code, "severity": "error", "entityId": entity_id, "message": message})

    def add_warn(code: str, entity_id: str, message: str) -> None:
        warnings.append({"code": code, "severity": "warning", "entityId": entity_id, "message": message})

    # 1. CRS & Unit consistency
    if not input_ir.coordinateReferenceSystem or not input_ir.measurementUnits:
        add_err("MISSING_CRS_OR_UNITS", "layout", "Coordinate reference system or measurement units missing.")
    elif input_ir.measurementUnits not in {"ft", "m"}:
        add_err("UNSUPPORTED_UNITS", "layout", f"Unsupported measurement unit '{input_ir.measurementUnits}'.")

    # 2. Boundary polygon raw validity & closure
    b_closed = len(boundary_pts) >= 4 and boundary_pts[0] == boundary_pts[-1]
    if not b_closed:
        add_warn("BOUNDARY_NOT_EXPLICITLY_CLOSED", "boundary", "Boundary ring was closed implicitly for validation.")
    b_poly, b_issues = _polygon_from_pts(boundary_pts)
    for iss in b_issues:
        add_err("INVALID_BOUNDARY_GEOMETRY", "boundary", iss)

    if not plots:
        add_err("NO_PLOTS_GENERATED", "plots", "No valid plots could be generated within the boundary and constraints.")

    # 3. Validate plots individually (validity, area consistency, duplicate IDs, containment)
    seen_numbers: set[str] = set()
    plot_polys: List[Tuple[str, ShapelyPolygon]] = []
    for p in plots:
        pno = str(p.plot_number or "").strip()
        if not pno:
            add_err("MISSING_PLOT_IDENTIFIER", p.plot_id, "Plot is missing a plot identifier.")
        elif pno.upper() in seen_numbers:
            add_err("DUPLICATE_PLOT_IDENTIFIER", pno, f"Duplicate plot identifier '{pno}'.")
        else:
            seen_numbers.add(pno.upper())

        p_poly, p_issues = _polygon_from_pts([pt.to_dict() for pt in p.polygon])
        for iss in p_issues:
            add_err("INVALID_PLOT_GEOMETRY", pno or p.plot_id, iss)
        if p_poly and p_poly.is_valid and p_poly.area > 1.0:
            plot_polys.append((pno or p.plot_id, p_poly))
            # Area consistency check (stated vs geometric)
            if p.area_sqft > 0 and abs(p_poly.area - p.area_sqft) / max(1.0, p_poly.area) > 0.02:
                add_err(
                    "AREA_CALCULATION_MISMATCH",
                    pno,
                    f"Plot '{pno}' reported area ({p.area_sqft:.2f}) mismatches geometry ({p_poly.area:.2f}).",
                )
            if b_poly and b_poly.is_valid:
                outside = p_poly.difference(b_poly).area
                if outside > max(1.0, p_poly.area * 0.005):
                    add_err(
                        "PLOT_OUTSIDE_BOUNDARY",
                        pno,
                        f"Plot '{pno}' extends outside the land boundary by {outside:.2f} sqft.",
                    )

    # 4. Pairwise plot overlap
    for i in range(len(plot_polys)):
        id_a, poly_a = plot_polys[i]
        for j in range(i + 1, len(plot_polys)):
            id_b, poly_b = plot_polys[j]
            if poly_a.intersects(poly_b):
                overlap = poly_a.intersection(poly_b).area
                if overlap > 0.5:
                    add_err(
                        "PLOT_OVERLAP",
                        f"{id_a}&{id_b}",
                        f"Plot '{id_a}' overlaps Plot '{id_b}' by {overlap:.2f} sqft.",
                    )

    # 5. Roads & amenities geometry validity + conflict with plots + boundary containment
    road_polys: List[Tuple[str, ShapelyPolygon]] = []
    for r in roads.roads:
        r_poly, r_issues = _polygon_from_pts([pt.to_dict() for pt in r.polygon])
        for iss in r_issues:
            add_err("INVALID_ROAD_GEOMETRY", r.road_id, iss)
        if r_poly and r_poly.is_valid and r_poly.area > 1.0:
            road_polys.append((r.road_id, r_poly))
            if b_poly and b_poly.is_valid:
                outside_r = r_poly.difference(b_poly).area
                if outside_r > max(1.0, r_poly.area * 0.01):
                    add_err("ROAD_OUTSIDE_BOUNDARY", r.road_id, f"Road '{r.road_id}' extends outside land boundary.")

    amenity_polys: List[Tuple[str, ShapelyPolygon]] = []
    for a in amenities:
        a_poly, a_issues = _polygon_from_pts([pt.to_dict() for pt in a.polygon])
        for iss in a_issues:
            add_err("INVALID_AMENITY_GEOMETRY", a.zone_id, iss)
        if a_poly and a_poly.is_valid and a_poly.area > 1.0:
            amenity_polys.append((a.zone_id, a_poly))
            if b_poly and b_poly.is_valid:
                outside_a = a_poly.difference(b_poly).area
                if outside_a > max(1.0, a_poly.area * 0.01):
                    add_err("AMENITY_OUTSIDE_BOUNDARY", a.zone_id, f"Zone '{a.zone_id}' extends outside land boundary.")

    if road_polys and plot_polys:
        road_union = unary_union([rp[1] for rp in road_polys])
        for pid, p_poly in plot_polys:
            inter = p_poly.intersection(road_union).area
            if inter > 0.5:
                add_err("PLOT_ROAD_CONFLICT", pid, f"Plot '{pid}' overlaps road corridor by {inter:.2f} sqft.")

    if amenity_polys and plot_polys:
        amen_union = unary_union([ap[1] for ap in amenity_polys])
        for pid, p_poly in plot_polys:
            inter = p_poly.intersection(amen_union).area
            if inter > 0.5:
                add_err("PLOT_AMENITY_CONFLICT", pid, f"Plot '{pid}' overlaps open/amenity space by {inter:.2f} sqft.")

    # 6. Existing 12-rule civil constraint validation engine
    cve_dict: Dict[str, Any] = {}
    if b_poly and b_poly.is_valid and plots:
        cve_rep = constraint_validation_engine_instance.validate_layout(
            boundary_polygon=boundary_pts,
            plots=plots,
            roads=[r.to_dict() for r in roads.roads],
            green_spaces=[a.to_dict() for a in amenities],
            min_plot_sqft=effective_params["minPlotSqft"],
            min_frontage_ft=effective_params["minFrontageFt"],
            min_road_width_ft=max(effective_params["regulatoryMinRoadWidthFt"], effective_params["internalRoadWidthFt"]) * 0.95,
            setback_ft=effective_params["setbackFt"],
        )
        cve_dict = cve_rep.to_dict()
        for v in cve_rep.all_violations:
            if v.severity == "ERROR":
                add_err(v.rule_name, v.entity_id, v.message)
            else:
                add_warn(v.rule_name, v.entity_id, v.message)

    # 7. Contradictions from planning constraints (never silently relaxed!)
    for c_msg in constraints.contradictions:
        add_err("MANDATORY_CONSTRAINT_CONFLICT", "constraints", c_msg)

    # 8. Unverified scale / unspecified jurisdiction review flags
    needs_review = False
    if not input_ir.scaleVerified or not constraints.jurisdictionKnown:
        needs_review = True
        if not input_ir.scaleVerified:
            add_warn("UNVERIFIED_SCALE", "scale", "Scale or survey dimensions not verified from calibrated document.")
        if not constraints.jurisdictionKnown:
            add_warn("UNSPECIFIED_JURISDICTION", "jurisdiction", "Applicable regulatory authority is unspecified.")

    if errors:
        outcome = ValidationOutcome.INVALID.value
    elif needs_review:
        outcome = ValidationOutcome.NEEDS_USER_REVIEW.value
    elif warnings:
        outcome = ValidationOutcome.VALID_WITH_WARNINGS.value
    else:
        outcome = ValidationOutcome.VALID.value

    is_compliant = (len(errors) == 0) and bool(constraints.regulatoryComplianceClaimable)

    return {
        "status": outcome,
        "isValidGeometry": len(errors) == 0,
        "regulatoryCompliant": is_compliant,
        "canApprove": len(errors) == 0,
        "errorsCount": len(errors),
        "warningsCount": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "ruleSummary": cve_dict.get("ruleResults", {}),
        "compliancePercentage": cve_dict.get("compliancePercentage", 0.0 if errors else 100.0),
        "summary": (
            f"Validation {outcome}: {len(errors)} error(s), {len(warnings)} warning(s)."
        ),
    }


def _compute_layout_metrics(
    *,
    land: ParsedLand,
    plots: List[GeneratedPlot],
    roads: RoadNetwork,
    amenities: List[AmenityZone],
    setback_ft: float,
) -> Dict[str, Any]:
    total_sqft = float(land.total_area_sqft)
    total_sqm = total_sqft * SQFT_TO_SQM

    land_poly = land.shapely_polygon
    setback_poly = land_poly.buffer(-setback_ft) if setback_ft > 0 else land_poly
    if setback_poly.is_empty:
        setback_poly = land_poly
    usable_sqft = float(setback_poly.area)
    usable_sqm = usable_sqft * SQFT_TO_SQM

    road_sqft = float(roads.total_road_area_sqft)
    road_sqm = road_sqft * SQFT_TO_SQM

    open_sqft = sum(a.area_sqft for a in amenities if a.zone_type == "RECREATIONAL_OPEN_SPACE")
    open_sqm = open_sqft * SQFT_TO_SQM

    amenity_sqft = sum(a.area_sqft for a in amenities if a.zone_type == "AMENITY_SPACE")
    amenity_sqm = amenity_sqft * SQFT_TO_SQM

    utility_sqft = sum(a.area_sqft for a in amenities if a.zone_type == "UTILITY_SERVICE")
    utility_sqm = utility_sqft * SQFT_TO_SQM

    plot_areas = [float(p.area_sqft) for p in plots]
    total_plot_sqft = sum(plot_areas)
    total_plot_sqm = total_plot_sqft * SQFT_TO_SQM

    utilization_pct = (total_plot_sqft / total_sqft * 100.0) if total_sqft > 0 else 0.0
    road_pct = (road_sqft / total_sqft * 100.0) if total_sqft > 0 else 0.0
    open_pct = (open_sqft / total_sqft * 100.0) if total_sqft > 0 else 0.0
    amenity_pct = (amenity_sqft / total_sqft * 100.0) if total_sqft > 0 else 0.0

    dist = {
        "minSqft": _r2(min(plot_areas)) if plot_areas else 0.0,
        "maxSqft": _r2(max(plot_areas)) if plot_areas else 0.0,
        "avgSqft": _r2(statistics.mean(plot_areas)) if plot_areas else 0.0,
        "medianSqft": _r2(statistics.median(plot_areas)) if plot_areas else 0.0,
        "stdDevSqft": _r2(statistics.pstdev(plot_areas)) if len(plot_areas) > 1 else 0.0,
    }

    return {
        "totalLandAreaSqft": _r2(total_sqft),
        "totalLandAreaSqm": _r2(total_sqm),
        "usableLandAreaSqft": _r2(usable_sqft),
        "usableLandAreaSqm": _r2(usable_sqm),
        "roadAreaSqft": _r2(road_sqft),
        "roadAreaSqm": _r2(road_sqm),
        "openSpaceAreaSqft": _r2(open_sqft),
        "openSpaceAreaSqm": _r2(open_sqm),
        "amenityAreaSqft": _r2(amenity_sqft),
        "amenityAreaSqm": _r2(amenity_sqm),
        "utilityAreaSqft": _r2(utility_sqft),
        "utilityAreaSqm": _r2(utility_sqm),
        "totalPlotAreaSqft": _r2(total_plot_sqft),
        "totalPlotAreaSqm": _r2(total_plot_sqm),
        "plotCount": len(plots),
        "cornerPlotsCount": sum(1 for p in plots if p.is_corner),
        "roadCount": len(roads.roads),
        "landUtilizationPercent": _r2(utilization_pct),
        "roadPercent": _r2(road_pct),
        "openSpacePercent": _r2(open_pct),
        "amenityPercent": _r2(amenity_pct),
        "plotAreaDistribution": dist,
    }


def generate_layout_alternatives(
    *,
    input_ir: LayoutInputIR,
    constraints: StructuredPlanningConstraints,
    effective_params: Dict[str, Any],
    revision_number: int,
    base_rate_per_sqft: float = 2500.0,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Generate up to 3 genuinely distinct candidate layouts (Alternatives A, B, C) using
    the deterministic Kshetra geometry engines, validate each against all rules,
    and package as frontend-independent Layout IR + GeoJSON + SVG preview.
    """
    land = LandParser.parse(
        length_ft=input_ir.lengthFt,
        breadth_ft=input_ir.breadthFt,
        polygon_vertices=input_ir.boundaryPolygon,
        entry_edges=input_ir.entryPoints or None,
        setback_ft=effective_params["setbackFt"],
    )

    total_sqft = land.total_area_sqft
    min_plot_sqft = effective_params["minPlotSqft"]
    min_frontage_ft = effective_params["minFrontageFt"]
    base_target_sqft = effective_params["targetPlotSqft"]
    base_main_road_ft = effective_params["mainRoadWidthFt"]
    base_int_road_ft = effective_params["internalRoadWidthFt"]
    base_open_pct = effective_params["openSpacePercentage"]
    base_amenity_pct = effective_params["amenitySpacePercentage"]
    base_utility_pct = effective_params["utilitySpacePercentage"]
    setback_ft = effective_params["setbackFt"]

    # Check if user requested a specific targetPlotCount
    if effective_params.get("targetPlotCount"):
        req_count = int(effective_params["targetPlotCount"])
        est_usable = max(100.0, total_sqft * max(0.35, 0.72 - (base_open_pct + base_amenity_pct) / 100.0))
        computed_target = est_usable / max(1, req_count)
        if computed_target < min_plot_sqft and constraints.jurisdictionKnown:
            constraints.warnings.append(
                f"Requested {req_count} plots (~{computed_target:.0f} sqft each) is denser than minimum plot area "
                f"({min_plot_sqft:.0f} sqft); clamping to feasible minimum plot area."
            )
            base_target_sqft = min_plot_sqft
        else:
            base_target_sqft = max(min_plot_sqft * 0.85, computed_target)

    # Feasibility pre-check
    min_feasible = min_plot_sqft * 2.0 + (base_int_road_ft * min_frontage_ft)
    if total_sqft < min_feasible:
        return [], [
            f"Parcel area ({total_sqft:.1f} sqft / {total_sqft * SQFT_TO_SQM:.1f} sqm) is too small to fit "
            f"minimum plot area ({min_plot_sqft:.1f} sqft), roads ({base_int_road_ft:.1f} ft), and setbacks ({setback_ft:.1f} ft)."
        ]

    # Build 3 distinct candidate profiles (never meaningless duplicates)
    specs = [
        {
            "code": "A",
            "title": "Alternative A: Higher Plot Count & Yield",
            "badge": "OPTION A — HIGHER PLOT COUNT",
            "strategy": "Orthogonal Grid (Plot Yield Focus)",
            "fn": RoadNetworkGenerator.generate_orthogonal_grid,
            "target_sqft": max(min_plot_sqft, base_target_sqft * (1.0 if effective_params.get("uniformPlots") else 0.92)),
            "main_road_ft": base_main_road_ft,
            "int_road_ft": base_int_road_ft,
            "open_pct": base_open_pct,
        },
        {
            "code": "B",
            "title": "Alternative B: Enhanced Open Space & Courtyard",
            "badge": "OPTION B — MORE OPEN SPACE",
            "strategy": "Central Courtyard & Amenity Frame",
            "fn": RoadNetworkGenerator.generate_central_courtyard,
            "target_sqft": base_target_sqft,
            "main_road_ft": base_main_road_ft,
            "int_road_ft": base_int_road_ft,
            "open_pct": min(35.0, max(base_open_pct + 4.0, 12.0)) if total_sqft >= 20000 else base_open_pct,
        },
        {
            "code": "C",
            "title": "Alternative C: Wider Roads & Spacious Circulation",
            "badge": "OPTION C — WIDER ROADS & ACCESS",
            "strategy": "Arterial Circulation Loop",
            "fn": RoadNetworkGenerator.generate_arterial_loop,
            "target_sqft": max(min_plot_sqft, base_target_sqft * 1.12),
            "main_road_ft": round(min(55.0, base_main_road_ft + 4.0), 2),
            "int_road_ft": round(min(45.0, base_int_road_ft + 4.0), 2),
            "open_pct": base_open_pct,
        },
    ]

    # Reorder preferred alternative first if user asked for a specific focus
    focus = input_ir.userRequirements.preferredAlternativeFocus
    if focus == "open_space":
        specs = [specs[1], specs[0], specs[2]]
    elif focus == "wide_roads":
        specs = [specs[2], specs[0], specs[1]]

    boundary_pts = [[round(p.x, 2), round(p.y, 2)] for p in land.boundary_polygon]
    if boundary_pts and boundary_pts[0] != boundary_pts[-1]:
        boundary_pts.append(boundary_pts[0])

    alternatives: List[Dict[str, Any]] = []
    failure_reasons: List[str] = []

    for spec in specs:
        try:
            roads, amenities, plots, _ = LayoutOptimizer.optimize_variant(
                strategy_func=spec["fn"],
                land=land,
                strategy_name=spec["strategy"],
                target_plot_sqft=spec["target_sqft"],
                min_plot_sqft=min_plot_sqft,
                min_frontage_ft=min_frontage_ft,
                main_road_width_ft=spec["main_road_ft"],
                feeder_road_width_ft=spec["int_road_ft"],
                open_space_percentage=spec["open_pct"],
                amenity_percentage=base_amenity_pct,
                utility_percentage=base_utility_pct,
                base_rate_per_sqft=base_rate_per_sqft,
                setback_ft=setback_ft,
                max_iterations=2 if effective_params.get("uniformPlots") else 1,
            )

            if not roads or not plots:
                failure_reasons.append(f"{spec['title']}: no subdividable plots produced under current setbacks/roads.")
                continue

            # Ensure deterministic plot IDs
            for idx, pl in enumerate(plots, start=1):
                pl.plot_id = f"plot-{idx:03d}"
                pl.plot_number = f"P-{idx:02d}"

            val_report = validate_generated_layout_geometry(
                input_ir=input_ir,
                constraints=constraints,
                effective_params=effective_params,
                boundary_pts=boundary_pts,
                plots=plots,
                roads=roads,
                amenities=amenities,
            )

            metrics = _compute_layout_metrics(
                land=land,
                plots=plots,
                roads=roads,
                amenities=amenities,
                setback_ft=setback_ft,
            )

            score_breakdown = layout_scorer_instance.score_layout(
                gross_land_area_sqft=land.total_area_sqft,
                plots=plots,
                roads=roads.roads,
                green_spaces=amenities,
                validation_report={
                    "statistics": {
                        "totalErrorsCount": val_report["errorsCount"],
                        "totalWarningsCount": val_report["warningsCount"],
                    }
                },
                target_plot_sqft=spec["target_sqft"],
                target_garden_pct=spec["open_pct"],
            ).to_dict()
            score_breakdown["isCompliant"] = val_report["regulatoryCompliant"]

            alt_id = f"alt-{spec['code'].lower()}-v{revision_number}"
            layout_model = {
                "variantId": alt_id,
                "variantNumber": len(alternatives) + 1,
                "strategyName": spec["strategy"],
                "optionBadge": spec["badge"],
                "boundary": {
                    "polygon": [p.to_dict() for p in land.boundary_polygon],
                    "areaSqft": metrics["totalLandAreaSqft"],
                    "areaSqm": metrics["totalLandAreaSqm"],
                    "lengthFt": _r2(land.length_ft),
                    "breadthFt": _r2(land.breadth_ft),
                    "bbox": land.bbox.to_dict(),
                },
                "entryPoints": [ep.to_dict() for ep in land.entry_points],
                "roads": [r.to_dict() for r in roads.roads],
                "plots": [p.to_dict() for p in plots],
                "amenities": [a.to_dict() for a in amenities],
                "statistics": metrics,
                "evaluation": score_breakdown,
                "validation": val_report,
            }

            geojson = LayoutExporter.export_geojson(layout_model)
            svg_content = render_clean_svg(
                boundary_polygon=[p.to_dict() for p in land.boundary_polygon],
                bbox_dict=land.bbox.to_dict(),
                entry_points=[ep.to_dict() for ep in land.entry_points],
                roads=[r.to_dict() for r in roads.roads],
                plots=[p.to_dict() for p in plots],
                amenities=[a.to_dict() for a in amenities],
            )

            open_geoms = [a.to_dict() for a in amenities if a.zone_type == "RECREATIONAL_OPEN_SPACE"]
            amen_geoms = [a.to_dict() for a in amenities if a.zone_type != "RECREATIONAL_OPEN_SPACE"]

            unresolved = list(constraints.missingInputs)
            if not input_ir.scaleVerified:
                unresolved.append("Scale calibration unverified against survey/CAD reference.")

            alternatives.append({
                "alternativeId": alt_id,
                "alternativeCode": spec["code"],
                "title": spec["title"],
                "optionBadge": spec["badge"],
                "strategyName": spec["strategy"],
                "coordinateReferenceSystem": input_ir.coordinateReferenceSystem,
                "measurementUnits": input_ir.measurementUnits,
                "boundaryGeometry": layout_model["boundary"],
                "entryPoints": layout_model["entryPoints"],
                "roadGeometries": layout_model["roads"],
                "plotGeometries": layout_model["plots"],
                "openSpaceGeometries": open_geoms,
                "amenityGeometries": amen_geoms,
                "geoJson": geojson,
                "svgContent": svg_content,
                "metrics": metrics,
                "score": score_breakdown,
                "appliedConstraints": [c.model_dump() for c in constraints.constraints],
                "validationReport": val_report,
                "warnings": [w["message"] for w in val_report["warnings"]],
                "unresolvedAssumptions": unresolved,
                "generationParameters": {
                    "targetPlotSqft": _r2(spec["target_sqft"]),
                    "mainRoadWidthFt": _r2(spec["main_road_ft"]),
                    "internalRoadWidthFt": _r2(spec["int_road_ft"]),
                    "openSpacePercentage": _r2(spec["open_pct"]),
                    "amenitySpacePercentage": _r2(base_amenity_pct),
                    "setbackFt": _r2(setback_ft),
                },
                "provenance": {
                    "sourceLandPlanJobId": input_ir.sourceLandPlanJobId,
                    "sourceBoundaryRevision": input_ir.sourceBoundaryRevision,
                    "boundaryFingerprint": input_ir.boundaryFingerprint,
                    "boundarySource": input_ir.boundarySource,
                    "generatedAt": datetime.now(timezone.utc).isoformat(),
                    "engine": "Kshetra Deterministic Layout Engine v5",
                },
            })
        except Exception as exc:
            failure_reasons.append(f"{spec['title']}: {str(exc)}")

    return alternatives, failure_reasons


def build_alternatives_comparison(alternatives: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Build deterministic side-by-side comparison metrics across generated alternatives."""
    if not alternatives:
        return {"rows": [], "bestPlotCountAlternativeId": None, "bestOpenSpaceAlternativeId": None}

    rows = []
    for alt in alternatives:
        m = alt.get("metrics") or {}
        val = alt.get("validationReport") or {}
        rows.append({
            "alternativeId": alt["alternativeId"],
            "alternativeCode": alt["alternativeCode"],
            "title": alt["title"],
            "plotCount": m.get("plotCount", 0),
            "totalLandAreaSqft": m.get("totalLandAreaSqft", 0),
            "usableLandAreaSqft": m.get("usableLandAreaSqft", 0),
            "roadAreaSqft": m.get("roadAreaSqft", 0),
            "openSpaceAreaSqft": m.get("openSpaceAreaSqft", 0),
            "amenityAreaSqft": m.get("amenityAreaSqft", 0),
            "totalPlotAreaSqft": m.get("totalPlotAreaSqft", 0),
            "avgPlotAreaSqft": (m.get("plotAreaDistribution") or {}).get("avgSqft", 0),
            "landUtilizationPercent": m.get("landUtilizationPercent", 0),
            "validationStatus": val.get("status"),
            "errorsCount": val.get("errorsCount", 0),
            "warningsCount": val.get("warningsCount", 0),
            "regulatoryCompliant": val.get("regulatoryCompliant", False),
        })

    best_count = max(rows, key=lambda r: r["plotCount"])["alternativeId"]
    best_open = max(rows, key=lambda r: r["openSpaceAreaSqft"])["alternativeId"]
    return {
        "rows": rows,
        "bestPlotCountAlternativeId": best_count,
        "bestOpenSpaceAlternativeId": best_open,
    }
