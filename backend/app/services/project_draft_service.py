"""
Project Draft Extraction, Schema Validation & Safe Execution Service (Phase 3).

Key Guarantees:
1. Never invents missing required `ProjectCreate` fields (no fake names, developers,
   survey numbers, pincodes, or land areas).
2. Uses `decimal.Decimal` for land area conversions and monetary fields (`grossArea`,
   `baseRatePerSqFt`, `priceMin`, `priceMax`) to prevent binary floating-point drift.
3. Enforces workspace-scoped authorization (`resolve_workspace_for_project_creation` /
   `verify_workspace_permission`) and strict draft ownership (`draft.user_id == caller`).
4. Increments `draft_version` on every field edit and invalidates prior confirmations.
5. Never creates a project from natural-language text or LLM tool calls; creation only
   executes in `confirm_and_create_project` after atomic version + status + idempotency
   checks and delegates persistence to the authoritative `project_service_instance.create_project`.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.agent.state import TrustedAuthContext
from app.core.auth import (
    AuthorizationError,
    resolve_workspace_for_project_creation,
    verify_workspace_permission,
)
from app.engine.nlp_land_parser import GEO_LOCATIONS
from app.models.project_draft import ProjectDraft
from app.schemas.project import ProjectCreate
from app.schemas.project_draft import (
    AreaUnitEnum,
    DraftStatus,
    FIELD_LABELS,
    OPTIONAL_PROJECT_FIELDS,
    ProjectDraftResponse,
    ProjectExtractionPayload,
    ProjectTypeEnum,
    REQUIRED_PROJECT_FIELDS,
)
from app.services.json_store_service import json_store_instance
from app.services.project_service import project_service_instance

logger = logging.getLogger(__name__)

# Exact Decimal area conversion factors to Sq. Ft.
SQFT_FACTORS: Dict[str, Decimal] = {
    AreaUnitEnum.ACRES.value: Decimal("43560"),
    AreaUnitEnum.GUNTA.value: Decimal("1089"),
    AreaUnitEnum.HECTARES.value: Decimal("107639.104"),
    AreaUnitEnum.SQ_FT.value: Decimal("1"),
}
SQFT_TO_SQM_FACTOR = Decimal("0.09290304")

TYPE_DEFAULT_CLASSIFICATION: Dict[str, str] = {
    ProjectTypeEnum.RESIDENTIAL.value: "N.A. Residential",
    ProjectTypeEnum.COMMERCIAL.value: "N.A. Commercial",
    ProjectTypeEnum.MIXED_USE.value: "N.A. Mixed Use",
    ProjectTypeEnum.INDUSTRIAL.value: "Industrial NA",
    ProjectTypeEnum.FARM_PLOTS.value: "Agricultural / Farm Plots",
}

ALLOWED_STATUSES = {"DRAFT", "ACTIVE", "Active", "Draft", "Planning", "Upcoming"}

ACTIVE_DRAFT_STATUSES = {
    DraftStatus.COLLECTING_INFORMATION.value,
    DraftStatus.NEEDS_CLARIFICATION.value,
    DraftStatus.READY_FOR_REVIEW.value,
    DraftStatus.AWAITING_CONFIRMATION.value,
    DraftStatus.FAILED.value,
}

DRAFT_EXPIRY_DAYS = 7

CANCEL_INTENT_RE = re.compile(
    r"^\s*(cancel|abort|discard|stop|never\s*mind|quit)\b(?:\s+(?:this\s+)?(?:draft|project|creation))?",
    re.I,
)

CORRECTION_CUE_RE = re.compile(
    r"\b(change|update|modify|edit|correct|instead|actually|make\s+it|set\s+\w+\s+to|rename|replace|fix)\b",
    re.I,
)


class DraftConflictError(RuntimeError):
    """Raised on draft version mismatch, invalid lifecycle state, or concurrent creation."""


class DraftNotFoundError(LookupError):
    """Raised when a draft does not exist."""


class DraftValidationError(ValueError):
    """Raised when a draft cannot be confirmed because fields are missing or invalid."""


def _parse_json_dict(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def _parse_json_list(raw: Optional[str]) -> List[Any]:
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else []
    except Exception:
        return []


def canonicalize_project_type(raw: Any) -> Tuple[Optional[str], Optional[str]]:
    if raw is None or str(raw).strip() == "":
        return None, None
    txt = str(raw).strip()
    low = re.sub(r"[\s_-]+", " ", txt.lower())
    mapping = {
        "residential": ProjectTypeEnum.RESIDENTIAL.value,
        "plotted": ProjectTypeEnum.RESIDENTIAL.value,
        "plotted development": ProjectTypeEnum.RESIDENTIAL.value,
        "commercial": ProjectTypeEnum.COMMERCIAL.value,
        "mixed use": ProjectTypeEnum.MIXED_USE.value,
        "mixed": ProjectTypeEnum.MIXED_USE.value,
        "industrial": ProjectTypeEnum.INDUSTRIAL.value,
        "farm plots": ProjectTypeEnum.FARM_PLOTS.value,
        "farm plot": ProjectTypeEnum.FARM_PLOTS.value,
        "agricultural": ProjectTypeEnum.FARM_PLOTS.value,
    }
    if low in mapping:
        return mapping[low], None
    return txt, (
        f"Invalid project type '{txt}'. Supported types: Residential, Commercial, Mixed Use, Industrial, Farm Plots."
    )


def canonicalize_area_unit(raw: Any) -> Tuple[Optional[str], Optional[str]]:
    if raw is None or str(raw).strip() == "":
        return None, None
    txt = str(raw).strip()
    low = re.sub(r"\s+", " ", txt.lower().replace(".", ""))
    mapping = {
        "acre": AreaUnitEnum.ACRES.value,
        "acres": AreaUnitEnum.ACRES.value,
        "ac": AreaUnitEnum.ACRES.value,
        "gunta": AreaUnitEnum.GUNTA.value,
        "guntas": AreaUnitEnum.GUNTA.value,
        "guntha": AreaUnitEnum.GUNTA.value,
        "gunthe": AreaUnitEnum.GUNTA.value,
        "hectare": AreaUnitEnum.HECTARES.value,
        "hectares": AreaUnitEnum.HECTARES.value,
        "ha": AreaUnitEnum.HECTARES.value,
        "sq ft": AreaUnitEnum.SQ_FT.value,
        "sqft": AreaUnitEnum.SQ_FT.value,
        "square feet": AreaUnitEnum.SQ_FT.value,
        "square foot": AreaUnitEnum.SQ_FT.value,
        "sft": AreaUnitEnum.SQ_FT.value,
    }
    if low in mapping:
        return mapping[low], None
    return txt, (
        f"Unsupported area unit '{txt}'. Supported units: Acres, Gunta, Hectares, Sq. Ft."
    )


def convert_area_decimal(gross_area: Any, area_unit: Optional[str]) -> Tuple[Optional[float], Optional[float]]:
    """Convert gross_area in canonical area_unit to (sqft, sqm) using Decimal arithmetic."""
    if gross_area is None or not area_unit or area_unit not in SQFT_FACTORS:
        return None, None
    try:
        dec_area = Decimal(str(gross_area))
    except (InvalidOperation, ValueError, TypeError):
        return None, None
    if dec_area <= 0:
        return None, None
    sqft = (dec_area * SQFT_FACTORS[area_unit]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    sqm = (sqft * SQFT_TO_SQM_FACTOR).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(sqft), float(sqm)


def _to_decimal_safe(val: Any) -> Tuple[Optional[Decimal], bool]:
    if val is None or val == "":
        return None, True
    try:
        d = Decimal(str(val).replace(",", "").strip())
        if not d.is_finite():
            return None, False
        return d, True
    except (InvalidOperation, ValueError, TypeError):
        return None, False


def _clean_title(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw.strip(" \"'.,;:-"))
    return " ".join(w.capitalize() if w.islower() else w for w in cleaned.split())


def _parse_date_str(val: Any) -> Tuple[Optional[str], Optional[str]]:
    if val is None or str(val).strip() == "":
        return None, None
    txt = str(val).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", txt):
        return txt, "Date must be in YYYY-MM-DD format."
    try:
        datetime.strptime(txt, "%Y-%m-%d")
        return txt, None
    except ValueError:
        return txt, f"Invalid calendar date '{txt}'."


def validate_and_normalize_fields(
    raw_fields: Dict[str, Any],
    *,
    external_errors: Optional[Dict[str, str]] = None,
    external_warnings: Optional[List[str]] = None,
) -> Tuple[Dict[str, Any], List[str], Dict[str, str], List[str]]:
    """
    Validate and normalize project draft fields against actual Kshetra `ProjectCreate` rules.
    Returns `(normalized_fields, missing_required_fields, validation_errors, warnings)`.
    Never fabricates missing required fields.
    """
    fields: Dict[str, Any] = copy.deepcopy(raw_fields or {})
    errors: Dict[str, str] = dict(external_errors or {})
    warnings: List[str] = list(dict.fromkeys(w for w in (external_warnings or []) if w))

    # Normalize strings & strip whitespace
    for str_key in (
        "name",
        "developer",
        "landClassification",
        "description",
        "state",
        "district",
        "taluka",
        "cityVillage",
        "pincode",
        "approvingAuthority",
        "reraNo",
    ):
        if str_key in fields and fields[str_key] is not None:
            cleaned = str(fields[str_key]).strip()
            fields[str_key] = cleaned if cleaned != "" else None

    # Validate min length fields when provided
    for min2_key, label in (
        ("name", "Project name"),
        ("developer", "Developer entity"),
        ("state", "State"),
        ("district", "District"),
        ("taluka", "Taluka"),
        ("cityVillage", "City / Village"),
    ):
        val = fields.get(min2_key)
        if val is not None and len(str(val)) < 2:
            errors.setdefault(min2_key, f"{label} must be at least 2 characters.")

    if fields.get("name") and len(str(fields["name"])) > 250:
        errors.setdefault("name", "Project name must be 250 characters or fewer.")
    if fields.get("developer") and len(str(fields["developer"])) > 250:
        errors.setdefault("developer", "Developer name must be 250 characters or fewer.")

    # Type & derived default landClassification (only when type is valid and landClassification not set)
    if fields.get("type") is not None:
        canon_type, type_err = canonicalize_project_type(fields["type"])
        fields["type"] = canon_type
        if type_err:
            errors.setdefault("type", type_err)
        elif not fields.get("landClassification") and canon_type in TYPE_DEFAULT_CLASSIFICATION:
            fields["landClassification"] = TYPE_DEFAULT_CLASSIFICATION[canon_type]

    # Pincode
    if fields.get("pincode") is not None:
        pin = str(fields["pincode"]).strip()
        fields["pincode"] = pin
        if not re.match(r"^\d{6}$", pin):
            errors.setdefault("pincode", "Pincode must be a valid 6-digit numeric code.")

    # Survey numbers
    raw_surveys = fields.get("surveyNumbers")
    if isinstance(raw_surveys, str):
        parsed_surveys = [s.strip() for s in re.split(r"[,;\n]+", raw_surveys) if s.strip()]
        fields["surveyNumbers"] = list(dict.fromkeys(parsed_surveys))
    elif isinstance(raw_surveys, list):
        parsed_surveys = [str(s).strip() for s in raw_surveys if s is not None and str(s).strip()]
        fields["surveyNumbers"] = list(dict.fromkeys(parsed_surveys))
    elif raw_surveys is None:
        fields["surveyNumbers"] = []
    else:
        errors.setdefault("surveyNumbers", "Survey numbers must be a list of survey/gut strings.")
        fields["surveyNumbers"] = []

    # Area unit
    if fields.get("areaUnit") is not None:
        canon_unit, unit_err = canonicalize_area_unit(fields["areaUnit"])
        fields["areaUnit"] = canon_unit
        if unit_err:
            errors.setdefault("areaUnit", unit_err)

    # Gross area (Decimal precision)
    if fields.get("grossArea") is not None and fields.get("grossArea") != "":
        dec_area, ok_area = _to_decimal_safe(fields["grossArea"])
        if not ok_area or dec_area is None:
            errors.setdefault("grossArea", "Gross area must be a valid positive number.")
        elif dec_area <= 0:
            errors.setdefault("grossArea", "Gross land area must be greater than 0.")
        elif dec_area > Decimal("100000"):
            errors.setdefault("grossArea", "Gross land area exceeds maximum allowed limit (100,000).")
        else:
            fields["grossArea"] = float(dec_area.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
    else:
        fields["grossArea"] = None

    # Coordinates
    for coord_key, lo, hi in (("latitude", -90.0, 90.0), ("longitude", -180.0, 180.0)):
        if fields.get(coord_key) is not None and fields.get(coord_key) != "":
            dec_c, ok_c = _to_decimal_safe(fields[coord_key])
            if not ok_c or dec_c is None:
                errors.setdefault(coord_key, f"{coord_key.capitalize()} must be numeric.")
            else:
                f_val = float(dec_c)
                if f_val < lo or f_val > hi:
                    errors.setdefault(coord_key, f"{coord_key.capitalize()} must be between {lo} and {hi}.")
                else:
                    fields[coord_key] = round(f_val, 6)
        else:
            fields[coord_key] = None

    # Pricing (Decimal precision)
    dec_rate = None
    if fields.get("baseRatePerSqFt") is not None and fields.get("baseRatePerSqFt") != "":
        dec_rate, ok_r = _to_decimal_safe(fields["baseRatePerSqFt"])
        if not ok_r or dec_rate is None or dec_rate <= 0:
            errors.setdefault("baseRatePerSqFt", "Base rate per sq.ft must be greater than 0.")
        else:
            fields["baseRatePerSqFt"] = float(dec_rate.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    else:
        fields["baseRatePerSqFt"] = None

    dec_min = None
    if fields.get("priceMin") is not None and fields.get("priceMin") != "":
        dec_min, ok_min = _to_decimal_safe(fields["priceMin"])
        if not ok_min or dec_min is None or dec_min < 0:
            errors.setdefault("priceMin", "Minimum price must be 0 or greater.")
        else:
            fields["priceMin"] = float(dec_min.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    else:
        fields["priceMin"] = None

    dec_max = None
    if fields.get("priceMax") is not None and fields.get("priceMax") != "":
        dec_max, ok_max = _to_decimal_safe(fields["priceMax"])
        if not ok_max or dec_max is None or dec_max < 0:
            errors.setdefault("priceMax", "Maximum price must be 0 or greater.")
        else:
            fields["priceMax"] = float(dec_max.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    else:
        fields["priceMax"] = None

    if dec_min is not None and dec_max is not None and dec_min > dec_max:
        errors.setdefault("priceMax", "Maximum price must be greater than or equal to minimum price.")

    # Dates
    s_date, s_err = _parse_date_str(fields.get("startDate"))
    fields["startDate"] = s_date
    if s_err:
        errors.setdefault("startDate", s_err)

    e_date, e_err = _parse_date_str(fields.get("expectedCompletion"))
    fields["expectedCompletion"] = e_date
    if e_err:
        errors.setdefault("expectedCompletion", e_err)

    if s_date and e_date and not s_err and not e_err and e_date < s_date:
        errors.setdefault("expectedCompletion", "Expected completion date cannot be earlier than start date.")

    # Status
    raw_st = (fields.get("status") or "DRAFT").strip()
    if raw_st not in ALLOWED_STATUSES:
        errors.setdefault("status", f"Unsupported initial status '{raw_st}'. Allowed: DRAFT, Active, Planning, Upcoming.")
    else:
        fields["status"] = raw_st

    # RERA format check (advisory/format if provided)
    if fields.get("reraNo"):
        fields["reraNo"] = str(fields["reraNo"]).strip().upper()
        if len(fields["reraNo"]) < 5:
            errors.setdefault("reraNo", "RERA registration number looks too short.")

    # Computed area preview (never mutates grossArea/areaUnit)
    sqft, sqm = convert_area_decimal(fields.get("grossArea"), fields.get("areaUnit"))
    if sqft is not None:
        fields["computedAreaSqft"] = sqft
        fields["computedAreaSqm"] = sqm
    else:
        fields.pop("computedAreaSqft", None)
        fields.pop("computedAreaSqm", None)

    # Compute missing required fields
    missing_fields: List[str] = []
    for req_key in REQUIRED_PROJECT_FIELDS:
        val = fields.get(req_key)
        if req_key == "surveyNumbers":
            if not val:
                missing_fields.append(req_key)
        elif val is None or (isinstance(val, str) and not val.strip()):
            missing_fields.append(req_key)

    # Cross-check with actual Pydantic `ProjectCreate` when no missing fields & no field errors yet
    if not missing_fields and not errors:
        try:
            _build_project_create_model(fields)
        except Exception as exc:
            errors["__schema__"] = f"Project validation failed: {exc}"

    return fields, missing_fields, errors, warnings


def _build_project_create_model(fields: Dict[str, Any]) -> ProjectCreate:
    """Construct the authoritative `ProjectCreate` Pydantic schema from validated draft fields."""
    return ProjectCreate(
        name=str(fields["name"]).strip(),
        developer=str(fields["developer"]).strip(),
        type=str(fields["type"]).strip(),
        landClassification=str(fields["landClassification"]).strip(),
        description=fields.get("description") or "",
        state=str(fields["state"]).strip(),
        district=str(fields["district"]).strip(),
        taluka=str(fields["taluka"]).strip(),
        cityVillage=str(fields["cityVillage"]).strip(),
        pincode=str(fields["pincode"]).strip(),
        surveyNumbers=list(fields["surveyNumbers"]),
        latitude=fields.get("latitude"),
        longitude=fields.get("longitude"),
        approvingAuthority=fields.get("approvingAuthority"),
        reraNo=fields.get("reraNo"),
        grossArea=float(fields["grossArea"]),
        areaUnit=str(fields["areaUnit"]).strip(),
        baseRatePerSqFt=fields.get("baseRatePerSqFt"),
        priceMin=fields.get("priceMin"),
        priceMax=fields.get("priceMax"),
        startDate=fields.get("startDate"),
        expectedCompletion=fields.get("expectedCompletion"),
        status=str(fields.get("status") or "DRAFT"),
        layoutUploaded=False,
    )


def _extract_money_inr(text_val: str) -> Optional[float]:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(cr|crore|crores|l|lac|lakh|lakhs|k|thousand)?", text_val, re.I)
    if not m:
        return None
    dec = Decimal(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit in {"cr", "crore", "crores"}:
        dec *= Decimal("10000000")
    elif unit in {"l", "lac", "lakh", "lakhs"}:
        dec *= Decimal("100000")
    elif unit in {"k", "thousand"}:
        dec *= Decimal("1000")
    return float(dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def extract_project_fields_deterministic(
    text: str,
    existing_fields: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, str], List[str], bool]:
    """
    Deterministic schema-aware extractor for natural-language project creation and clarification.
    Returns `(extracted_updates, detected_errors, warnings, is_correction)`.
    NEVER invents defaults for omitted required fields.
    """
    raw = (text or "").strip()
    lower = raw.lower()
    updates: Dict[str, Any] = {}
    errors: Dict[str, str] = {}
    warnings: List[str] = []
    is_correction = bool(CORRECTION_CUE_RE.search(lower))

    # 1. Explicit Coordinates (lat, lng)
    coord_match = re.search(
        r"(?:lat(?:itude)?\s*[:=]?\s*)?(-?\d{1,2}\.\d{3,8})\s*[,\s/]+(?:lon(?:gitude)?|lng)?\s*[:=]?\s*(-?\d{1,3}\.\d{3,8})",
        raw,
        re.I,
    )
    if coord_match:
        lat_v = float(coord_match.group(1))
        lng_v = float(coord_match.group(2))
        if 6.0 <= lat_v <= 38.0 and 68.0 <= lng_v <= 98.0:
            updates["latitude"] = round(lat_v, 6)
            updates["longitude"] = round(lng_v, 6)

    # 2. Explicit Pincode (never guessed from city name!)
    pin_explicit = re.search(r"(?:pin\s*code|pincode|pin|postal\s*code)\s*(?:is|:|=)?\s*([A-Za-z0-9-]+)", raw, re.I)
    if pin_explicit:
        updates["pincode"] = pin_explicit.group(1).strip()
    else:
        pin_match = re.search(r"\b([1-8]\d{5})\b", raw)
        if pin_match:
            updates["pincode"] = pin_match.group(1)

    # 3. Geographical Location Resolution & Contradiction Check
    matched_geo_keys: List[str] = []
    for key in sorted(GEO_LOCATIONS.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(key)}\b", lower):
            # Avoid matching substring city if a sub-locality of same city already matched (e.g. wagholi + pune)
            matched_geo_keys.append(key)

    distinct_cities = []
    for k in matched_geo_keys:
        c_name = GEO_LOCATIONS[k]["cityVillage"]
        dist_name = GEO_LOCATIONS[k]["district"]
        # e.g. "Wagholi, Pune" shares district Pune -> not contradictory!
        if not any(
            GEO_LOCATIONS[prev]["cityVillage"] == c_name or GEO_LOCATIONS[prev]["district"] == dist_name
            for prev in distinct_cities
        ):
            distinct_cities.append(k)

    if len(distinct_cities) > 1:
        city_names = [GEO_LOCATIONS[k]["cityVillage"] for k in distinct_cities]
        errors["cityVillage"] = (
            f"Contradictory locations detected ({', '.join(city_names)}). Please specify a single project location."
        )
    elif matched_geo_keys:
        # Prefer the most specific locality (longest key)
        best_geo = GEO_LOCATIONS[matched_geo_keys[0]]
        updates["cityVillage"] = best_geo["cityVillage"]
        updates["taluka"] = best_geo["taluka"]
        updates["district"] = best_geo["district"]
        updates["state"] = best_geo["state"]
        if not (existing_fields or {}).get("approvingAuthority") and best_geo.get("approvingAuthority"):
            updates["approvingAuthority"] = best_geo["approvingAuthority"]
        if "latitude" not in updates and not (existing_fields or {}).get("latitude"):
            updates["latitude"] = best_geo["lat"]
            updates["longitude"] = best_geo["lng"]
    else:
        # Check explicit labelled fields: city/village, taluka, district, state
        for fld, pat in (
            ("cityVillage", r"(?:city(?:\s*/\s*village)?|village|location|town)\s*(?:is|:|=)\s*([A-Za-z][A-Za-z\s-]{1,40}?)(?=(?:,|\.|\btaluka\b|\bdistrict\b|\bstate\b|\bpin|$))"),
            ("taluka", r"\btaluka\s*(?:is|:|=)\s*([A-Za-z][A-Za-z\s-]{1,40}?)(?=(?:,|\.|\bdistrict\b|\bstate\b|\bpin|$))"),
            ("district", r"\bdistrict\s*(?:is|:|=)\s*([A-Za-z][A-Za-z\s-]{1,40}?)(?=(?:,|\.|\bstate\b|\bpin|$))"),
            ("state", r"\bstate\s*(?:is|:|=)\s*([A-Za-z][A-Za-z\s-]{1,40}?)(?=(?:,|\.|\bpin|$))"),
        ):
            m = re.search(pat, raw, re.I)
            if m:
                updates[fld] = _clean_title(m.group(1))

        if "cityVillage" not in updates:
            in_loc = re.search(
                r"\b(?:in|at|near|location\s+to)\s+([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?)",
                raw,
            )
            if in_loc:
                city_guess = in_loc.group(1).strip()
                if city_guess.lower() not in {"maharashtra", "india", "acres", "gunta", "hectares", "residential", "commercial"}:
                    updates["cityVillage"] = city_guess

    # 4. Project Type & Contradiction Check
    explicit_type = re.search(r"(?:project\s+type|type)\s*(?:is|:|=|to)\s*([A-Za-z][A-Za-z\s-]{1,30}?)(?=(?:,|\.|\bwith\b|\bin\b|\band\b|$))", raw, re.I)
    if explicit_type:
        cand_t = explicit_type.group(1).strip()
        updates["type"] = cand_t
    else:
        found_types: List[str] = []
        if re.search(r"\bmixed[\s-]*use\b|\bresidential\s*\+\s*commercial\b", lower):
            found_types.append(ProjectTypeEnum.MIXED_USE.value)
        else:
            if re.search(r"\bresidential\b|\bplotting\b|\bplotted\b|\bvilla\b|\btownship\b|\bhousing\b", lower):
                found_types.append(ProjectTypeEnum.RESIDENTIAL.value)
            if re.search(r"\bcommercial\b|\bretail\b|\boffice\b|\bshopping\b", lower):
                found_types.append(ProjectTypeEnum.COMMERCIAL.value)
            if re.search(r"\bindustrial\b|\bwarehous|\blogistics\b|\bmidc\b", lower):
                found_types.append(ProjectTypeEnum.INDUSTRIAL.value)
            if re.search(r"\bfarm\s*plot|\bagri|\bweekend\s*estate", lower):
                found_types.append(ProjectTypeEnum.FARM_PLOTS.value)

        if len(found_types) > 1:
            if set(found_types) == {ProjectTypeEnum.RESIDENTIAL.value, ProjectTypeEnum.COMMERCIAL.value}:
                updates["type"] = ProjectTypeEnum.MIXED_USE.value
            else:
                errors["type"] = (
                    f"Contradictory project types detected ({', '.join(found_types)}). Please specify one project type."
                )
        elif len(found_types) == 1:
            updates["type"] = found_types[0]

    # Land classification if explicitly specified
    lc_match = re.search(r"land\s*classification\s*(?:is|:|=)\s*([A-Za-z0-9.\s/-]{2,40}?)(?=(?:,|\.|$))", raw, re.I)
    if lc_match:
        updates["landClassification"] = lc_match.group(1).strip()

    # 5. Project Name
    name_patterns = [
        r"(?:rename\s+(?:project\s+)?(?:to|as)|change\s+(?:the\s+)?(?:project\s+)?name\s+to|project\s+(?:named|called|title)\s*(?:is|:|=)?|named|called|project\s+name\s*(?:is|:|=)|name\s*[:=])\s*[\"']?([A-Za-z0-9][A-Za-z0-9\s\-&']{1,50}?)[\"']?(?=(?:\s+(?:in|at|near|by|with|of|on|spread|measuring|having|area|land|survey|gut|khasra|developer|pincode|for)\b|,|\.|$))",
        r"(?:create|start|new|launch|build)\s+(?:a\s+)?(?:(?:residential|commercial|mixed[\s-]*use|industrial|farm\s*plots?)\s+)?project\s+(?:for\s+)?([A-Z][A-Za-z0-9\s\-&']{1,45}?)(?=(?:\s+(?:in|at|near|by|with|of|on|spread|measuring|having|survey|gut|khasra|developer|pincode)\b|,|\.|$))",
        r"[\"']([A-Za-z0-9][A-Za-z0-9\s\-&']{2,50})[\"']",
    ]
    for pat in name_patterns:
        nm = re.search(pat, raw, re.I)
        if nm:
            candidate = _clean_title(nm.group(1))
            if len(candidate) >= 2 and not re.match(r"^\d+\s*(acres?|gunth?a|hectares?|sq\.?\s*ft)", candidate, re.I):
                updates["name"] = candidate
                break

    # 6. Developer Entity
    dev_patterns = [
        r"(?:developer(?:\s+name|\s+entity)?|builder(?:\s+name)?)\s*(?:is|:|=|to)\s*[\"']?([A-Za-z0-9][A-Za-z0-9\s.&'\-]{1,60}?)[\"']?(?=(?:\s+(?:in|at|near|with|having|survey|gut|khasra|rera|pincode|pin|on|for|and)\b|,|\.|$))",
        r"(?:developed\s+by|built\s+by|\bby)\s+([A-Za-z0-9][A-Za-z0-9\s.&'\-]{2,60}?)(?=(?:\s+(?:in|at|near|with|having|survey|gut|khasra|rera|pincode|pin|on|for)\b|,|\.|$))",
    ]
    for pat in dev_patterns:
        dev_match = re.search(pat, raw, re.I)
        if dev_match:
            dev_clean = _clean_title(dev_match.group(1))
            if len(dev_clean) >= 2 and dev_clean.lower() not in {"me", "ai", "agent", "kshetra"}:
                updates["developer"] = dev_clean
                break

    # 7. Survey / Gut / Khasra Numbers
    survey_matches = re.findall(
        r"(?:survey|gut|gat|khasra)\s*(?:no\.?|number|nos\.?|numbers)?\s*(?:is|are|:|=|\-)?\s*([0-9]+(?:/[0-9A-Za-z]+)*(?:\s*(?:,|and|&)\s*(?:(?:survey|gut|gat|khasra)\s*(?:no\.?|number)?\s*)?[0-9]+(?:/[0-9A-Za-z]+)*(?!\.\d|\s*(?:acres?|ac\b|gunth?a|gunthe|hectares?|ha\b|sq\.?\s*ft|sqft|bigha|marla|kanal|gaj|lakh|crore|\/)))*)",
        raw,
        re.I,
    )
    if survey_matches:
        surveys: List[str] = []
        prefix = "Gut No." if ("gut" in lower or "gat" in lower) else ("Khasra" if "khasra" in lower else "Survey No.")
        for grp in survey_matches:
            parts = re.split(r"\s*(?:,|and|&)\s*", grp.strip())
            for p in parts:
                p_clean = re.sub(r"^(?:survey|gut|gat|khasra)\s*(?:no\.?|number)?\s*", "", p, flags=re.I).strip()
                if p_clean:
                    surveys.append(f"{prefix} {p_clean}")
        if surveys:
            updates["surveyNumbers"] = list(dict.fromkeys(surveys))

    # 8. Land Area & Unit (supports negative/zero detection, unsupported units, and intra-message conflict detection)
    area_matches = list(re.finditer(
        r"(-?\d+(?:,\d{3})*(?:\.\d+)?)\s*(acres?|ac\b|gunth?a|gunthe|hectares?|ha\b|sq\.?\s*ft|sqft|square\s*feet|sft|bigha|marla|kanal|gaj|sq\.?\s*yards?|sq\.?\s*m|sqm|square\s*meters)\b",
        raw,
        re.I,
    ))
    if area_matches:
        valid_pairs: List[Tuple[float, str]] = []
        for m in area_matches:
            num_str, unit_str = m.group(1), m.group(2)
            pre_ctx = lower[max(0, m.start() - 24) : m.start()]
            post_ctx = lower[m.end() : m.end() + 14]
            # Skip individual plot-size or rate mentions (e.g. "plot size 1200 sqft", "1200 sqft plot", "rate 3200/sqft")
            if re.search(r"(?:plot\s*(?:size|area)|target\s*plot|each\s*plot|rate|price)\s*(?:is|of|:|=)?\s*$", pre_ctx) or re.match(r"^\s*(?:plots?\b|/\s*plot|per\s*plot)", post_ctx):
                continue
            val = float(num_str.replace(",", ""))
            canon_u, u_err = canonicalize_area_unit(unit_str)
            if u_err:
                updates["grossArea"] = val
                updates["areaUnit"] = unit_str.strip()
                errors["areaUnit"] = u_err
            else:
                valid_pairs.append((val, canon_u))

        if len(valid_pairs) > 1:
            distinct_areas = {(v, u) for v, u in valid_pairs}
            if len(distinct_areas) > 1:
                errors["grossArea"] = (
                    f"Contradictory land area values detected ({', '.join(f'{v} {u}' for v, u in valid_pairs)}). "
                    "Please clarify the exact gross land area."
                )
        elif len(valid_pairs) == 1 and "areaUnit" not in errors:
            updates["grossArea"] = valid_pairs[0][0]
            updates["areaUnit"] = valid_pairs[0][1]

    # 9. RERA & Approving Authority
    rera_match = re.search(r"\b(P\d{11})\b", raw, re.I)
    if rera_match:
        updates["reraNo"] = rera_match.group(1).upper()

    # 10. Base Rate & Price Range
    rate_match = re.search(
        r"(?:rate|base\s*rate)\s*(?:is|of|:|=|rs\.?|₹)?\s*(\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:/|\s*per\s*)?(?:sq\.?\s*ft|sqft)?",
        lower,
    )
    if rate_match:
        updates["baseRatePerSqFt"] = float(rate_match.group(1).replace(",", ""))

    price_range_match = re.search(
        r"(?:budget|price(?:\s*range)?|ticket\s*size)\s*(?:of|from|between|:)?\s*₹?\s*(\d+(?:\.\d+)?\s*(?:cr|crore|l|lac|lakh|lakhs|k)?)\s*(?:to|-|–)\s*₹?\s*(\d+(?:\.\d+)?\s*(?:cr|crore|l|lac|lakh|lakhs|k)?)",
        lower,
    )
    if price_range_match:
        p_min = _extract_money_inr(price_range_match.group(1))
        p_max = _extract_money_inr(price_range_match.group(2))
        if p_min is not None:
            updates["priceMin"] = p_min
        if p_max is not None:
            updates["priceMax"] = p_max

    # 11. Plot count advisory note (never invent a ProjectCreate column!)
    plot_count_match = re.search(r"\b(\d+)\s+plots?\b", lower)
    if plot_count_match:
        warnings.append(
            f"Noted your target of {plot_count_match.group(1)} plots. In Kshetra, individual plot records are created "
            "during layout generation after the project is created."
        )

    return updates, errors, warnings, is_correction


def extract_project_fields_with_optional_llm(
    *,
    text: str,
    existing_fields: Optional[Dict[str, Any]] = None,
    llm: Optional[BaseChatModel] = None,
) -> Tuple[Dict[str, Any], Dict[str, str], List[str], bool, bool]:
    """
    Combine structured LLM extraction (when a real model supporting `.with_structured_output` is
    available) with deterministic schema extraction & contradiction detection.
    Returns `(updates, errors, warnings, is_correction, cancel_requested)`.
    """
    raw = (text or "").strip()
    if CANCEL_INTENT_RE.match(raw):
        return {}, {}, [], False, True

    det_updates, det_errors, det_warnings, is_correction = extract_project_fields_deterministic(
        raw, existing_fields=existing_fields
    )

    llm_updates: Dict[str, Any] = {}
    llm_contradictions: List[str] = []
    if llm is not None and hasattr(llm, "with_structured_output"):
        try:
            structured_llm = llm.with_structured_output(ProjectExtractionPayload)
            sys_prompt = (
                "Extract ONLY project creation fields explicitly stated by the user. "
                "NEVER invent or guess missing fields (leave omitted fields as null). "
                "Valid areaUnit values: Acres, Gunta, Hectares, Sq. Ft. "
                "Valid type values: Residential, Commercial, Mixed Use, Industrial, Farm Plots. "
                "If the user supplies contradictory values in the message, list them in `contradictions`."
            )
            ctx_msg = f"Existing draft fields: {json.dumps(existing_fields or {}, default=str)}\nUser message: {raw}"
            parsed: Any = structured_llm.invoke([SystemMessage(content=sys_prompt), HumanMessage(content=ctx_msg)])
            if isinstance(parsed, BaseException):
                raise parsed
            if isinstance(parsed, dict):
                parsed = ProjectExtractionPayload(**parsed)
            if isinstance(parsed, ProjectExtractionPayload):
                if parsed.intent == "cancel":
                    return {}, {}, [], False, True
                is_correction = is_correction or parsed.isCorrection or (parsed.intent == "correction")
                llm_contradictions = list(parsed.contradictions or [])
                if parsed.mentionedPlotCount:
                    det_warnings.append(
                        f"Noted target of {parsed.mentionedPlotCount} plots for post-creation layout planning."
                    )
                for key in REQUIRED_PROJECT_FIELDS + OPTIONAL_PROJECT_FIELDS:
                    val = getattr(parsed, key, None)
                    if val is not None and val != [] and val != "":
                        llm_updates[key] = val
        except NotImplementedError:
            # Mock/scripted LLMs in tests may not implement structured output
            pass
        except Exception as exc:
            logger.debug("Optional LLM structured extraction skipped (%s): %s", type(exc).__name__, exc)

    # Merge: deterministic extraction takes precedence for explicit numeric/unit/contradiction checks;
    # LLM fills any remaining fields not captured by regex.
    merged_updates = {**llm_updates, **det_updates}
    merged_errors = dict(det_errors)
    if llm_contradictions and not merged_errors:
        merged_errors["__contradiction__"] = " ".join(llm_contradictions)

    return merged_updates, merged_errors, det_warnings, is_correction, False


class ProjectDraftService:
    """Authoritative backend manager for Phase 3 Project Draft lifecycle & explicit confirmation."""

    def _to_response(self, db: Session, draft: ProjectDraft) -> ProjectDraftResponse:
        fields = _parse_json_dict(draft.fields_json)
        missing = [str(x) for x in _parse_json_list(draft.missing_fields_json)]
        errors = _parse_json_dict(draft.validation_errors_json)
        warnings = [str(x) for x in _parse_json_list(draft.warnings_json)]
        corrections = [c for c in _parse_json_list(draft.corrections_json) if isinstance(c, dict)]

        created_proj = None
        if draft.created_project_snapshot_json:
            created_proj = _parse_json_dict(draft.created_project_snapshot_json) or None
        elif draft.created_project_id:
            created_proj = project_service_instance.get_project_by_id(db, draft.created_project_id)

        st_enum = DraftStatus(draft.status) if draft.status in {s.value for s in DraftStatus} else DraftStatus.FAILED
        can_confirm = (
            st_enum in {DraftStatus.READY_FOR_REVIEW, DraftStatus.AWAITING_CONFIRMATION, DraftStatus.FAILED}
            and len(missing) == 0
            and len(errors) == 0
            and draft.created_project_id is None
        )

        return ProjectDraftResponse(
            draft_id=draft.id,
            conversation_id=draft.conversation_id,
            workspace_id=draft.workspace_id,
            draft_version=draft.draft_version,
            status=st_enum,
            fields=fields,
            missing_fields=missing,
            validation_errors={str(k): str(v) for k, v in errors.items()},
            warnings=warnings,
            corrections=corrections,
            can_confirm=can_confirm,
            confirmation_required=bool(draft.confirmation_required),
            confirmed_version=draft.confirmed_version,
            created_project_id=draft.created_project_id,
            created_project=created_proj,
            last_error=draft.last_error,
            updated_at=draft.updated_at.isoformat() if draft.updated_at else None,
        )

    def _compute_lifecycle_status(
        self,
        *,
        fields: Dict[str, Any],
        missing_fields: List[str],
        validation_errors: Dict[str, str],
        current_status: Optional[str] = None,
    ) -> str:
        if current_status == DraftStatus.CANCELLED.value:
            return DraftStatus.CANCELLED.value
        if current_status == DraftStatus.CREATED.value:
            return DraftStatus.CREATED.value
        if validation_errors:
            return DraftStatus.NEEDS_CLARIFICATION.value
        if missing_fields:
            # If user has provided zero fields yet -> collecting_information; else needs_clarification
            has_any = any(
                bool(fields.get(k))
                for k in REQUIRED_PROJECT_FIELDS
            )
            return DraftStatus.NEEDS_CLARIFICATION.value if has_any else DraftStatus.COLLECTING_INFORMATION.value
        return DraftStatus.AWAITING_CONFIRMATION.value

    def _is_expired(self, draft: ProjectDraft) -> bool:
        if not draft.expires_at:
            return False
        exp = draft.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= exp

    def get_active_draft_for_conversation(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        conversation_id: str,
    ) -> Optional[ProjectDraft]:
        if not conversation_id:
            return None
        draft = (
            db.query(ProjectDraft)
            .filter(
                ProjectDraft.user_id == auth_context.user_id,
                ProjectDraft.conversation_id == conversation_id,
                ProjectDraft.status.in_(list(ACTIVE_DRAFT_STATUSES)),
            )
            .order_by(ProjectDraft.updated_at.desc())
            .first()
        )
        if draft and self._is_expired(draft):
            draft.status = DraftStatus.CANCELLED.value
            draft.last_error = "Draft expired."
            db.commit()
            return None
        return draft

    def get_authorized_draft(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        draft_id: str,
    ) -> ProjectDraft:
        draft = db.query(ProjectDraft).filter(ProjectDraft.id == draft_id).first()
        if not draft:
            raise DraftNotFoundError(f"Project draft '{draft_id}' was not found.")
        if draft.user_id != auth_context.user_id:
            raise AuthorizationError("Access denied: you do not own this project draft.")
        verify_workspace_permission(
            db,
            auth_context,
            draft.workspace_id,
            required_permission="projects:create",
        )
        if self._is_expired(draft) and draft.status in ACTIVE_DRAFT_STATUSES:
            draft.status = DraftStatus.CANCELLED.value
            draft.last_error = "Draft expired."
            db.commit()
            raise DraftConflictError("This project draft has expired. Please start a new draft.")
        return draft

    def start_or_update_draft_from_message(
        self,
        *,
        db: Session,
        auth_context: TrustedAuthContext,
        conversation_id: str,
        user_message: str,
        llm: Optional[BaseChatModel] = None,
        requested_workspace_id: Optional[str] = None,
    ) -> Tuple[ProjectDraftResponse, Dict[str, Any]]:
        """
        Create or update the conversation's active ProjectDraft from natural-language input.
        Enforces workspace project-creation authorization first.
        Never executes project creation.
        """
        workspace_id = resolve_workspace_for_project_creation(
            db,
            auth_context,
            requested_workspace_id=requested_workspace_id,
        )

        existing = self.get_active_draft_for_conversation(db, auth_context, conversation_id)
        existing_fields = _parse_json_dict(existing.fields_json) if existing else {}

        updates, ext_errors, ext_warnings, is_correction, cancel_req = extract_project_fields_with_optional_llm(
            text=user_message,
            existing_fields=existing_fields,
            llm=llm,
        )

        if cancel_req:
            if existing:
                return self.cancel_draft(db, auth_context, existing.id, reason="Cancelled via chat"), {
                    "cancelled": True,
                    "hadDraft": True,
                }
            # No active draft to cancel
            raise DraftNotFoundError("There is no active project draft in this conversation to cancel.")

        # If exactly one field was missing in the existing draft and user sent a plain single-value reply
        if existing and not updates and not ext_errors:
            prior_missing = _parse_json_list(existing.missing_fields_json)
            cleaned_reply = (user_message or "").strip()
            if len(prior_missing) == 1 and cleaned_reply and not re.search(r"\b(confirm|create|proceed|yes|ok|okay)\b", cleaned_reply, re.I):
                sole_field = prior_missing[0]
                if sole_field == "surveyNumbers":
                    updates["surveyNumbers"] = [s.strip() for s in re.split(r"[,;\n]+", cleaned_reply) if s.strip()]
                elif sole_field in {"name", "developer", "pincode", "cityVillage", "taluka", "district", "state", "landClassification", "type"}:
                    updates[sole_field] = cleaned_reply

        # Merge new fields onto existing valid fields without resetting unrelated fields
        merged = copy.deepcopy(existing_fields)
        corrections_log: List[Dict[str, Any]] = _parse_json_list(existing.corrections_json) if existing else []
        changed_fields: List[str] = []

        for k, v in updates.items():
            prev_v = merged.get(k)
            if prev_v != v:
                changed_fields.append(k)
                if existing and prev_v is not None and prev_v != [] and (is_correction or k in updates):
                    corrections_log.append({
                        "field": k,
                        "previous": prev_v,
                        "updated": v,
                        "at": datetime.now(timezone.utc).isoformat(),
                    })
            merged[k] = v

        # Clear stale error for fields the user just updated unless extractor found an explicit new error on it
        prior_errors = _parse_json_dict(existing.validation_errors_json) if existing else {}
        carry_errors = {
            k: v for k, v in prior_errors.items()
            if k not in updates and not k.startswith("__")
        }
        carry_errors.update(ext_errors)

        prior_warnings = _parse_json_list(existing.warnings_json) if existing else []
        norm_fields, missing_fields, val_errors, norm_warnings = validate_and_normalize_fields(
            merged,
            external_errors=carry_errors,
            external_warnings=[*prior_warnings, *ext_warnings],
        )

        next_status = self._compute_lifecycle_status(
            fields=norm_fields,
            missing_fields=missing_fields,
            validation_errors=val_errors,
        )

        if existing is None:
            draft = ProjectDraft(
                id=f"draft_{uuid.uuid4().hex[:12]}",
                user_id=auth_context.user_id,
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                status=next_status,
                draft_version=1,
                fields_json=json.dumps(norm_fields),
                missing_fields_json=json.dumps(missing_fields),
                validation_errors_json=json.dumps(val_errors),
                warnings_json=json.dumps(norm_warnings),
                corrections_json=json.dumps(corrections_log[-20:]),
                confirmation_required=True,
                confirmed_version=None,
                expires_at=datetime.now(timezone.utc) + timedelta(days=DRAFT_EXPIRY_DAYS),
            )
            db.add(draft)
        else:
            draft = existing
            if (
                not changed_fields
                and not ext_errors
                and norm_fields == existing_fields
                and val_errors == prior_errors
                and next_status == existing.status
            ):
                return self._to_response(db, existing), {
                    "cancelled": False,
                    "changedFields": [],
                    "isCorrection": False,
                }
            draft.status = next_status
            draft.draft_version = int(draft.draft_version or 1) + 1
            draft.confirmed_version = None  # Invalidate any prior confirmation on edit
            draft.last_error = None
            draft.fields_json = json.dumps(norm_fields)
            draft.missing_fields_json = json.dumps(missing_fields)
            draft.validation_errors_json = json.dumps(val_errors)
            draft.warnings_json = json.dumps(norm_warnings)
            draft.corrections_json = json.dumps(corrections_log[-20:])

        db.commit()
        db.refresh(draft)
        return self._to_response(db, draft), {
            "cancelled": False,
            "changedFields": changed_fields,
            "isCorrection": is_correction,
        }

    def start_draft(
        self,
        *,
        db: Session,
        auth_context: TrustedAuthContext,
        conversation_id: str,
        prompt: Optional[str] = None,
        initial_fields: Optional[Dict[str, Any]] = None,
        requested_workspace_id: Optional[str] = None,
        llm: Optional[BaseChatModel] = None,
    ) -> ProjectDraftResponse:
        workspace_id = resolve_workspace_for_project_creation(
            db,
            auth_context,
            requested_workspace_id=requested_workspace_id,
        )
        base_fields: Dict[str, Any] = copy.deepcopy(initial_fields or {})
        ext_errors: Dict[str, str] = {}
        ext_warnings: List[str] = []

        if prompt and prompt.strip():
            updates, ext_errors, ext_warnings, _, cancel_req = extract_project_fields_with_optional_llm(
                text=prompt.strip(),
                existing_fields=base_fields,
                llm=llm,
            )
            if not cancel_req:
                base_fields.update(updates)

        norm_fields, missing_fields, val_errors, norm_warnings = validate_and_normalize_fields(
            base_fields,
            external_errors=ext_errors,
            external_warnings=ext_warnings,
        )
        status_val = self._compute_lifecycle_status(
            fields=norm_fields,
            missing_fields=missing_fields,
            validation_errors=val_errors,
        )
        draft = ProjectDraft(
            id=f"draft_{uuid.uuid4().hex[:12]}",
            user_id=auth_context.user_id,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            status=status_val,
            draft_version=1,
            fields_json=json.dumps(norm_fields),
            missing_fields_json=json.dumps(missing_fields),
            validation_errors_json=json.dumps(val_errors),
            warnings_json=json.dumps(norm_warnings),
            corrections_json="[]",
            confirmation_required=True,
            confirmed_version=None,
            expires_at=datetime.now(timezone.utc) + timedelta(days=DRAFT_EXPIRY_DAYS),
        )
        db.add(draft)
        db.commit()
        db.refresh(draft)
        return self._to_response(db, draft)

    def get_draft(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        draft_id: str,
    ) -> ProjectDraftResponse:
        draft = self.get_authorized_draft(db, auth_context, draft_id)
        return self._to_response(db, draft)

    def update_draft_fields(
        self,
        *,
        db: Session,
        auth_context: TrustedAuthContext,
        draft_id: str,
        field_updates: Dict[str, Any],
        expected_version: Optional[int] = None,
    ) -> ProjectDraftResponse:
        draft = self.get_authorized_draft(db, auth_context, draft_id)
        if draft.status in {DraftStatus.CREATED.value, DraftStatus.CANCELLED.value, DraftStatus.CREATING.value}:
            raise DraftConflictError(
                f"Cannot edit draft in '{draft.status}' state."
            )
        if expected_version is not None and int(draft.draft_version) != int(expected_version):
            raise DraftConflictError(
                f"Draft revision conflict: expected version {expected_version}, current version is {draft.draft_version}."
            )

        existing_fields = _parse_json_dict(draft.fields_json)
        merged = copy.deepcopy(existing_fields)
        corrections_log = _parse_json_list(draft.corrections_json)

        allowed_keys = set(REQUIRED_PROJECT_FIELDS) | set(OPTIONAL_PROJECT_FIELDS)
        for k, v in (field_updates or {}).items():
            if k not in allowed_keys:
                continue
            if merged.get(k) != v:
                corrections_log.append({
                    "field": k,
                    "previous": merged.get(k),
                    "updated": v,
                    "source": "ui_edit",
                    "at": datetime.now(timezone.utc).isoformat(),
                })
            merged[k] = v

        norm_fields, missing_fields, val_errors, norm_warnings = validate_and_normalize_fields(merged)
        next_status = self._compute_lifecycle_status(
            fields=norm_fields,
            missing_fields=missing_fields,
            validation_errors=val_errors,
        )

        draft.fields_json = json.dumps(norm_fields)
        draft.missing_fields_json = json.dumps(missing_fields)
        draft.validation_errors_json = json.dumps(val_errors)
        draft.warnings_json = json.dumps(norm_warnings)
        draft.corrections_json = json.dumps(corrections_log[-20:])
        draft.status = next_status
        draft.draft_version = int(draft.draft_version or 1) + 1
        draft.confirmed_version = None  # Invalidate any prior confirmation!
        draft.last_error = None
        db.commit()
        db.refresh(draft)
        return self._to_response(db, draft)

    def cancel_draft(
        self,
        db: Session,
        auth_context: TrustedAuthContext,
        draft_id: str,
        reason: Optional[str] = None,
    ) -> ProjectDraftResponse:
        draft = self.get_authorized_draft(db, auth_context, draft_id)
        if draft.status == DraftStatus.CREATED.value:
            raise DraftConflictError("Cannot cancel a draft whose project has already been created.")
        if draft.status == DraftStatus.CREATING.value:
            raise DraftConflictError("Cannot cancel while project creation is actively executing.")
        draft.status = DraftStatus.CANCELLED.value
        draft.confirmed_version = None
        if reason:
            draft.last_error = reason.strip()[:300]
        db.commit()
        db.refresh(draft)
        return self._to_response(db, draft)

    def confirm_and_create_project(
        self,
        *,
        db: Session,
        auth_context: TrustedAuthContext,
        draft_id: str,
        draft_version: int,
        confirm: bool,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Dedicated, authenticated, revision-locked, idempotent project creation execution.
        Reuses `project_service_instance.create_project` as the single authoritative creator.
        """
        if confirm is not True:
            raise DraftValidationError("Explicit confirmation (`confirm: true`) is required to create a project.")

        draft = self.get_authorized_draft(db, auth_context, draft_id)

        # Idempotent replay if already created
        if draft.status == DraftStatus.CREATED.value and draft.created_project_id:
            resp_draft = self._to_response(db, draft)
            return {
                "created": True,
                "idempotentReplay": True,
                "draft": resp_draft.model_dump(),
                "project": resp_draft.created_project,
                "projectId": draft.created_project_id,
            }

        if draft.status == DraftStatus.CANCELLED.value:
            raise DraftConflictError("This project draft was cancelled and cannot be confirmed.")
        if draft.status == DraftStatus.CREATING.value:
            raise DraftConflictError("Project creation is already in progress for this draft.")

        if int(draft.draft_version) != int(draft_version):
            raise DraftConflictError(
                f"Stale draft confirmation rejected: you confirmed version {draft_version}, "
                f"but the current draft version is {draft.draft_version}. Please review the latest draft."
            )

        # Revalidate all fields on the backend before acquiring execution lock
        raw_fields = _parse_json_dict(draft.fields_json)
        norm_fields, missing_fields, val_errors, norm_warnings = validate_and_normalize_fields(raw_fields)
        if missing_fields or val_errors:
            draft.fields_json = json.dumps(norm_fields)
            draft.missing_fields_json = json.dumps(missing_fields)
            draft.validation_errors_json = json.dumps(val_errors)
            draft.warnings_json = json.dumps(norm_warnings)
            draft.status = DraftStatus.NEEDS_CLARIFICATION.value
            db.commit()
            raise DraftValidationError(
                "Draft cannot be confirmed because required fields are missing or invalid."
            )

        proj_create = _build_project_create_model(norm_fields)

        # Atomic compare-and-swap transition to `creating` to prevent duplicate creation on concurrent clicks
        clean_idem = (idempotency_key or "").strip()[:128] or f"confirm:{draft.id}:v{draft_version}"
        cas_stmt = (
            update(ProjectDraft)
            .where(
                ProjectDraft.id == draft.id,
                ProjectDraft.user_id == auth_context.user_id,
                ProjectDraft.draft_version == draft_version,
                ProjectDraft.created_project_id.is_(None),
                ProjectDraft.status.in_([
                    DraftStatus.READY_FOR_REVIEW.value,
                    DraftStatus.AWAITING_CONFIRMATION.value,
                    DraftStatus.FAILED.value,
                ]),
            )
            .values(
                status=DraftStatus.CREATING.value,
                confirmed_version=draft_version,
                idempotency_key=clean_idem,
                last_error=None,
            )
        )
        res = db.execute(cas_stmt)
        db.commit()

        if res.rowcount != 1:
            db.expire_all()
            latest = db.query(ProjectDraft).filter(ProjectDraft.id == draft_id).first()
            if latest and latest.status == DraftStatus.CREATED.value and latest.created_project_id:
                resp_draft = self._to_response(db, latest)
                return {
                    "created": True,
                    "idempotentReplay": True,
                    "draft": resp_draft.model_dump(),
                    "project": resp_draft.created_project,
                    "projectId": latest.created_project_id,
                }
            raise DraftConflictError("Draft state changed concurrently; please refresh and try again.")

        # Execute authoritative Kshetra project creation service
        try:
            created_project = project_service_instance.create_project(
                db,
                proj_create,
                workspace_id=draft.workspace_id,
                created_by=auth_context.user_id,
            )
            project_id = created_project["id"]
            json_store_instance.write_project_snapshot(
                db,
                project_id,
                event="ai_phase3_project_created",
                extra={"draftId": draft.id, "draftVersion": draft_version, "createdBy": auth_context.user_id},
            )

            from app.models.autonomous_layout import ApprovalAuditRecord

            latest = db.query(ProjectDraft).filter(ProjectDraft.id == draft_id).first()
            latest.status = DraftStatus.CREATED.value
            latest.created_project_id = project_id
            latest.created_project_snapshot_json = json.dumps(created_project, default=str)
            latest.last_error = None
            db.add(
                ApprovalAuditRecord(
                    workspace_id=draft.workspace_id,
                    project_id=project_id,
                    user_id=auth_context.user_id,
                    operation="PROJECT_CREATE",
                    target_id=draft.id,
                    target_revision=draft_version,
                    idempotency_key=clean_idem,
                    status="APPROVED",
                    details_json=json.dumps({"projectName": created_project.get("name")}),
                )
            )
            db.commit()
            db.refresh(latest)

            resp_draft = self._to_response(db, latest)
            return {
                "created": True,
                "idempotentReplay": False,
                "draft": resp_draft.model_dump(),
                "project": created_project,
                "projectId": project_id,
            }
        except Exception as exc:
            logger.exception("Project creation failed for draft %s", draft_id)
            db.rollback()
            recoverable = db.query(ProjectDraft).filter(ProjectDraft.id == draft_id).first()
            if recoverable and recoverable.created_project_id is None:
                recoverable.status = DraftStatus.FAILED.value
                recoverable.confirmed_version = None
                recoverable.last_error = f"Project creation failed: {str(exc)}"
                db.commit()
            raise RuntimeError(f"Project creation failed safely; your draft has been preserved: {str(exc)}") from exc


project_draft_service_instance = ProjectDraftService()
