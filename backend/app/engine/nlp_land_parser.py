"""
NLP Land, Measurement & Geographical Parser for Kshetra AI Copilot.
Transforms free-form human project descriptions (land measurements, Indian units,
geographical areas, survey numbers, road widths, plot sizes, pricing, and planning
authorities) into validated Kshetra ProjectCreate + LayoutGeneration specifications.
"""

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple


SQFT_PER_ACRE = 43560.0
SQFT_PER_GUNTA = 1089.0
SQFT_PER_HECTARE = 107639.104
SQFT_PER_SQM = 10.7639104
SQFT_PER_SQYD = 9.0
SQFT_PER_BIGHA = 27225.0
FT_PER_METER = 3.2808399
METERS_PER_DEG_LAT = 111139.0


# Geographical Knowledge Base: Locality / City -> Admin + Coords + Jurisdiction
GEO_LOCATIONS: Dict[str, Dict[str, Any]] = {
    # Pune Region
    "wagholi": {
        "cityVillage": "Wagholi", "taluka": "Haveli", "district": "Pune", "state": "Maharashtra",
        "pincode": "412207", "lat": 18.5793, "lng": 73.9814,
        "jurisdictionId": "IN_MH_PMRDA", "approvingAuthority": "PMRDA / PMC",
    },
    "hinjewadi": {
        "cityVillage": "Hinjewadi", "taluka": "Mulshi", "district": "Pune", "state": "Maharashtra",
        "pincode": "411057", "lat": 18.5913, "lng": 73.7389,
        "jurisdictionId": "IN_MH_PMRDA", "approvingAuthority": "PMRDA",
    },
    "baner": {
        "cityVillage": "Baner", "taluka": "Haveli", "district": "Pune", "state": "Maharashtra",
        "pincode": "411045", "lat": 18.5590, "lng": 73.7868,
        "jurisdictionId": "IN_MH_PMC", "approvingAuthority": "PMC",
    },
    "wakad": {
        "cityVillage": "Wakad", "taluka": "Mulshi", "district": "Pune", "state": "Maharashtra",
        "pincode": "411057", "lat": 18.5987, "lng": 73.7604,
        "jurisdictionId": "IN_MH_PCMC", "approvingAuthority": "PCMC",
    },
    "kharadi": {
        "cityVillage": "Kharadi", "taluka": "Haveli", "district": "Pune", "state": "Maharashtra",
        "pincode": "411014", "lat": 18.5515, "lng": 73.9348,
        "jurisdictionId": "IN_MH_PMC", "approvingAuthority": "PMC",
    },
    "hadapsar": {
        "cityVillage": "Hadapsar", "taluka": "Haveli", "district": "Pune", "state": "Maharashtra",
        "pincode": "411028", "lat": 18.5089, "lng": 73.9259,
        "jurisdictionId": "IN_MH_PMC", "approvingAuthority": "PMC",
    },
    "lohegaon": {
        "cityVillage": "Lohegaon", "taluka": "Haveli", "district": "Pune", "state": "Maharashtra",
        "pincode": "411047", "lat": 18.5960, "lng": 73.9220,
        "jurisdictionId": "IN_MH_PMC", "approvingAuthority": "PMC",
    },
    "chakan": {
        "cityVillage": "Chakan", "taluka": "Khed", "district": "Pune", "state": "Maharashtra",
        "pincode": "410501", "lat": 18.7606, "lng": 73.8636,
        "jurisdictionId": "IN_MH_PMRDA", "approvingAuthority": "PMRDA",
    },
    "talegaon": {
        "cityVillage": "Talegaon Dabhade", "taluka": "Maval", "district": "Pune", "state": "Maharashtra",
        "pincode": "410506", "lat": 18.7356, "lng": 73.6756,
        "jurisdictionId": "IN_MH_PMRDA", "approvingAuthority": "PMRDA",
    },
    "pirangut": {
        "cityVillage": "Pirangut", "taluka": "Mulshi", "district": "Pune", "state": "Maharashtra",
        "pincode": "412115", "lat": 18.5106, "lng": 73.6815,
        "jurisdictionId": "IN_MH_PMRDA", "approvingAuthority": "PMRDA",
    },
    "undri": {
        "cityVillage": "Undri", "taluka": "Haveli", "district": "Pune", "state": "Maharashtra",
        "pincode": "411060", "lat": 18.4557, "lng": 73.9144,
        "jurisdictionId": "IN_MH_PMC", "approvingAuthority": "PMC",
    },
    "saswad": {
        "cityVillage": "Saswad", "taluka": "Purandar", "district": "Pune", "state": "Maharashtra",
        "pincode": "412301", "lat": 18.3436, "lng": 74.0315,
        "jurisdictionId": "IN_MH_PMRDA", "approvingAuthority": "PMRDA",
    },
    "lonavala": {
        "cityVillage": "Lonavala", "taluka": "Maval", "district": "Pune", "state": "Maharashtra",
        "pincode": "410401", "lat": 18.7557, "lng": 73.4091,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "Lonavala Municipal Council",
    },
    "baramati": {
        "cityVillage": "Baramati", "taluka": "Baramati", "district": "Pune", "state": "Maharashtra",
        "pincode": "413102", "lat": 18.1517, "lng": 74.5777,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "Baramati Municipal Council",
    },
    "pimpri": {
        "cityVillage": "Pimpri-Chinchwad", "taluka": "Haveli", "district": "Pune", "state": "Maharashtra",
        "pincode": "411018", "lat": 18.6298, "lng": 73.7997,
        "jurisdictionId": "IN_MH_PCMC", "approvingAuthority": "PCMC",
    },
    "pcmc": {
        "cityVillage": "Pimpri-Chinchwad", "taluka": "Haveli", "district": "Pune", "state": "Maharashtra",
        "pincode": "411018", "lat": 18.6298, "lng": 73.7997,
        "jurisdictionId": "IN_MH_PCMC", "approvingAuthority": "PCMC",
    },
    "pune": {
        "cityVillage": "Pune", "taluka": "Haveli", "district": "Pune", "state": "Maharashtra",
        "pincode": "411001", "lat": 18.5204, "lng": 73.8567,
        "jurisdictionId": "IN_MH_PMC", "approvingAuthority": "PMC",
    },
    # Nagpur Region
    "hingna": {
        "cityVillage": "Hingna", "taluka": "Hingna", "district": "Nagpur", "state": "Maharashtra",
        "pincode": "441110", "lat": 21.0912, "lng": 78.9722,
        "jurisdictionId": "IN_MH_NMC", "approvingAuthority": "NMRDA / NMC",
    },
    "mihan": {
        "cityVillage": "MIHAN", "taluka": "Nagpur", "district": "Nagpur", "state": "Maharashtra",
        "pincode": "441108", "lat": 21.0642, "lng": 79.0488,
        "jurisdictionId": "IN_MH_NMC", "approvingAuthority": "NMC / MIHAN",
    },
    "wardha road": {
        "cityVillage": "Wardha Road", "taluka": "Nagpur", "district": "Nagpur", "state": "Maharashtra",
        "pincode": "440025", "lat": 21.0846, "lng": 79.0668,
        "jurisdictionId": "IN_MH_NMC", "approvingAuthority": "NMC Nagpur",
    },
    "besa": {
        "cityVillage": "Besa", "taluka": "Nagpur", "district": "Nagpur", "state": "Maharashtra",
        "pincode": "440034", "lat": 21.0863, "lng": 79.0928,
        "jurisdictionId": "IN_MH_NMC", "approvingAuthority": "NMC / NMRDA",
    },
    "nagpur": {
        "cityVillage": "Nagpur", "taluka": "Nagpur", "district": "Nagpur", "state": "Maharashtra",
        "pincode": "440001", "lat": 21.1458, "lng": 79.0882,
        "jurisdictionId": "IN_MH_NMC", "approvingAuthority": "NMC / NIT",
    },
    # Mumbai & MMR
    "navi mumbai": {
        "cityVillage": "Navi Mumbai", "taluka": "Thane", "district": "Thane", "state": "Maharashtra",
        "pincode": "400703", "lat": 19.0330, "lng": 73.0297,
        "jurisdictionId": "IN_MH_NMMC", "approvingAuthority": "NMMC / CIDCO",
    },
    "panvel": {
        "cityVillage": "Panvel", "taluka": "Panvel", "district": "Raigad", "state": "Maharashtra",
        "pincode": "410206", "lat": 18.9894, "lng": 73.1175,
        "jurisdictionId": "IN_MH_NMMC", "approvingAuthority": "CIDCO / PMC Panvel",
    },
    "kharghar": {
        "cityVillage": "Kharghar", "taluka": "Panvel", "district": "Raigad", "state": "Maharashtra",
        "pincode": "410210", "lat": 19.0473, "lng": 73.0699,
        "jurisdictionId": "IN_MH_NMMC", "approvingAuthority": "CIDCO / PMC Panvel",
    },
    "thane": {
        "cityVillage": "Thane", "taluka": "Thane", "district": "Thane", "state": "Maharashtra",
        "pincode": "400601", "lat": 19.2183, "lng": 72.9781,
        "jurisdictionId": "IN_MH_TMC", "approvingAuthority": "TMC Thane",
    },
    "kalyan": {
        "cityVillage": "Kalyan", "taluka": "Kalyan", "district": "Thane", "state": "Maharashtra",
        "pincode": "421301", "lat": 19.2403, "lng": 73.1305,
        "jurisdictionId": "IN_MH_MMRDA", "approvingAuthority": "KDMC / MMRDA",
    },
    "karjat": {
        "cityVillage": "Karjat", "taluka": "Karjat", "district": "Raigad", "state": "Maharashtra",
        "pincode": "410201", "lat": 18.9107, "lng": 73.3235,
        "jurisdictionId": "IN_MH_MMRDA", "approvingAuthority": "MMRDA / Collectorate",
    },
    "alibaug": {
        "cityVillage": "Alibaug", "taluka": "Alibaug", "district": "Raigad", "state": "Maharashtra",
        "pincode": "402201", "lat": 18.6414, "lng": 72.8722,
        "jurisdictionId": "IN_MH_REGIONAL_PLAN", "approvingAuthority": "Raigad Regional Plan",
    },
    "mumbai": {
        "cityVillage": "Mumbai", "taluka": "Mumbai", "district": "Mumbai", "state": "Maharashtra",
        "pincode": "400001", "lat": 19.0760, "lng": 72.8777,
        "jurisdictionId": "IN_MH_BMC", "approvingAuthority": "BMC / MCGM",
    },
    # Other Maharashtra Cities
    "nashik": {
        "cityVillage": "Nashik", "taluka": "Nashik", "district": "Nashik", "state": "Maharashtra",
        "pincode": "422001", "lat": 19.9975, "lng": 73.7898,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "NMC Nashik / UDCPR",
    },
    "igatpuri": {
        "cityVillage": "Igatpuri", "taluka": "Igatpuri", "district": "Nashik", "state": "Maharashtra",
        "pincode": "422403", "lat": 19.6962, "lng": 73.5625,
        "jurisdictionId": "IN_MH_REGIONAL_PLAN", "approvingAuthority": "Nashik Regional Plan",
    },
    "aurangabad": {
        "cityVillage": "Chhatrapati Sambhajinagar", "taluka": "Aurangabad", "district": "Chhatrapati Sambhajinagar",
        "state": "Maharashtra", "pincode": "431001", "lat": 19.8762, "lng": 75.3433,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "CSMC / UDCPR",
    },
    "chhatrapati sambhajinagar": {
        "cityVillage": "Chhatrapati Sambhajinagar", "taluka": "Aurangabad", "district": "Chhatrapati Sambhajinagar",
        "state": "Maharashtra", "pincode": "431001", "lat": 19.8762, "lng": 75.3433,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "CSMC / UDCPR",
    },
    "kolhapur": {
        "cityVillage": "Kolhapur", "taluka": "Karvir", "district": "Kolhapur", "state": "Maharashtra",
        "pincode": "416001", "lat": 16.7050, "lng": 74.2433,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "KMC Kolhapur",
    },
    "satara": {
        "cityVillage": "Satara", "taluka": "Satara", "district": "Satara", "state": "Maharashtra",
        "pincode": "415001", "lat": 17.6805, "lng": 74.0183,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "Satara Municipal Council",
    },
    "solapur": {
        "cityVillage": "Solapur", "taluka": "Solapur North", "district": "Solapur", "state": "Maharashtra",
        "pincode": "413001", "lat": 17.6599, "lng": 75.9064,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "SMC Solapur",
    },
    "amravati": {
        "cityVillage": "Amravati", "taluka": "Amravati", "district": "Amravati", "state": "Maharashtra",
        "pincode": "444601", "lat": 20.9374, "lng": 77.7796,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "AMC Amravati",
    },
    "nanded": {
        "cityVillage": "Nanded", "taluka": "Nanded", "district": "Nanded", "state": "Maharashtra",
        "pincode": "431601", "lat": 19.1383, "lng": 77.3210,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "NWCMC Nanded",
    },
    "ahmednagar": {
        "cityVillage": "Ahilyanagar", "taluka": "Nagar", "district": "Ahilyanagar", "state": "Maharashtra",
        "pincode": "414001", "lat": 19.0948, "lng": 74.7480,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "AMC Ahilyanagar",
    },
    "sangli": {
        "cityVillage": "Sangli", "taluka": "Miraj", "district": "Sangli", "state": "Maharashtra",
        "pincode": "416416", "lat": 16.8524, "lng": 74.5815,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "SMKC Sangli",
    },
    "jalgaon": {
        "cityVillage": "Jalgaon", "taluka": "Jalgaon", "district": "Jalgaon", "state": "Maharashtra",
        "pincode": "425001", "lat": 21.0077, "lng": 75.5626,
        "jurisdictionId": "IN_MH_COUNCILS", "approvingAuthority": "JCMC Jalgaon",
    },
    # Other India Hubs
    "bengaluru": {
        "cityVillage": "Bengaluru", "taluka": "Bengaluru", "district": "Bengaluru Urban", "state": "Karnataka",
        "pincode": "560001", "lat": 12.9716, "lng": 77.5946,
        "jurisdictionId": "IN_MH_UDCPR_STANDARD", "approvingAuthority": "BDA / BBMP",
    },
    "bangalore": {
        "cityVillage": "Bengaluru", "taluka": "Bengaluru", "district": "Bengaluru Urban", "state": "Karnataka",
        "pincode": "560001", "lat": 12.9716, "lng": 77.5946,
        "jurisdictionId": "IN_MH_UDCPR_STANDARD", "approvingAuthority": "BDA / BBMP",
    },
    "hyderabad": {
        "cityVillage": "Hyderabad", "taluka": "Hyderabad", "district": "Hyderabad", "state": "Telangana",
        "pincode": "500001", "lat": 17.3850, "lng": 78.4867,
        "jurisdictionId": "IN_MH_UDCPR_STANDARD", "approvingAuthority": "HMDA / GHMC",
    },
    "indore": {
        "cityVillage": "Indore", "taluka": "Indore", "district": "Indore", "state": "Madhya Pradesh",
        "pincode": "452001", "lat": 22.7196, "lng": 75.8577,
        "jurisdictionId": "IN_MH_UDCPR_STANDARD", "approvingAuthority": "IDA / IMC",
    },
}


AUTHORITY_PATTERNS: List[Tuple[str, str, str]] = [
    (r"\bpmrda\b", "IN_MH_PMRDA", "PMRDA"),
    (r"\bpcmc\b|pimpri", "IN_MH_PCMC", "PCMC"),
    (r"\bpmc\b", "IN_MH_PMC", "PMC"),
    (r"\bbmc\b|mcgm", "IN_MH_BMC", "BMC / MCGM"),
    (r"\bmmrda\b", "IN_MH_MMRDA", "MMRDA"),
    (r"\bnmmc\b|\bcidco\b", "IN_MH_NMMC", "NMMC / CIDCO"),
    (r"\btmc\b", "IN_MH_TMC", "TMC Thane"),
    (r"\bnmc\b|\bnit\b|nmrda", "IN_MH_NMC", "NMC / NIT"),
    (r"regional\s*plan|collector|rural\s*na", "IN_MH_REGIONAL_PLAN", "Collectorate / Regional Plan"),
    (r"municipal\s*council|nagar\s*parishad", "IN_MH_COUNCILS", "Maharashtra Municipal Council"),
]


def cad_polygon_to_satellite_coords(
    cad_polygon: List[List[float]],
    center_lat: float,
    center_lng: float,
) -> List[List[float]]:
    """
    Projects a 2D CAD polygon (in feet) onto geographic [lat, lng] coordinates
    centered at (center_lat, center_lng), matching frontend geoProjection.js math.
    """
    if not cad_polygon or len(cad_polygon) < 3:
        return []

    pts = cad_polygon[:-1] if (
        len(cad_polygon) > 3 and cad_polygon[0] == cad_polygon[-1]
    ) else cad_polygon

    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)

    cos_lat = math.cos(math.radians(center_lat))
    meters_per_deg_lng = METERS_PER_DEG_LAT * max(0.1, cos_lat)

    geo_pts: List[List[float]] = []
    for x_ft, y_ft in pts:
        dx_m = (x_ft - cx) / FT_PER_METER
        dy_m = (y_ft - cy) / FT_PER_METER
        lat = center_lat + (dy_m / METERS_PER_DEG_LAT)
        lng = center_lng + (dx_m / meters_per_deg_lng)
        geo_pts.append([round(lat, 6), round(lng, 6)])
    return geo_pts


def build_parcel_polygon_from_dimensions(
    length_ft: float,
    breadth_ft: float,
    irregular: bool = False,
) -> List[List[float]]:
    """
    Builds a closed boundary polygon in CAD feet matching the target area.
    If irregular=True, creates a gentle realistic trapezoidal parcel whose
    exact geometric area still equals length_ft * breadth_ft.
    """
    w = max(60.0, float(length_ft))
    h = max(60.0, float(breadth_ft))
    if not irregular:
        return [[0.0, 0.0], [round(w, 2), 0.0], [round(w, 2), round(h, 2)], [0.0, round(h, 2)], [0.0, 0.0]]

    # Subtle authentic taper keeping exact Shoelace area = w * h
    taper = min(w * 0.06, 22.0)
    return [
        [0.0, 0.0],
        [round(w + taper, 2), 0.0],
        [round(w - taper, 2), round(h, 2)],
        [0.0, round(h, 2)],
        [0.0, 0.0],
    ]


def _extract_money_inr(text_val: str) -> Optional[float]:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(cr|crore|crores|l|lac|lakh|lakhs|k|thousand)?", text_val, re.I)
    if not m:
        return None
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit in {"cr", "crore", "crores"}:
        return num * 10_000_000.0
    if unit in {"l", "lac", "lakh", "lakhs"}:
        return num * 100_000.0
    if unit in {"k", "thousand"}:
        return num * 1_000.0
    return num


def _to_title_clean(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw.strip(" \"'.,;:-"))
    return " ".join(w.capitalize() if w.islower() else w for w in cleaned.split())


class NlpLandParser:
    """Extracts structured land, geographic, commercial, and planning fields from human text."""

    def parse_project_text(
        self,
        text: str,
        existing_draft: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Parses natural language text and merges into any existing draft.
        Returns a comprehensive specification ready for preview OR immediate project + plot creation.
        """
        raw = (text or "").strip()
        lower = raw.lower()
        draft = dict(existing_draft or {})
        extracted_fields: List[str] = list(draft.get("extractedFields") or [])

        def mark(field: str):
            if field not in extracted_fields:
                extracted_fields.append(field)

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
                draft["latitude"] = round(lat_v, 6)
                draft["longitude"] = round(lng_v, 6)
                mark("coordinates")

        # 2. Pincode
        pin_match = re.search(r"\b([1-8]\d{5})\b", raw)
        if pin_match:
            draft["pincode"] = pin_match.group(1)
            mark("pincode")

        # 3. Geographical Location Resolution
        matched_geo = None
        for key in sorted(GEO_LOCATIONS.keys(), key=len, reverse=True):
            if re.search(rf"\b{re.escape(key)}\b", lower):
                matched_geo = GEO_LOCATIONS[key]
                break

        if matched_geo:
            draft.setdefault("state", matched_geo["state"])
            draft["state"] = matched_geo["state"]
            draft["district"] = matched_geo["district"]
            draft["taluka"] = matched_geo["taluka"]
            draft["cityVillage"] = matched_geo["cityVillage"]
            if not pin_match:
                draft["pincode"] = matched_geo["pincode"]
            if "coordinates" not in extracted_fields:
                draft["latitude"] = matched_geo["lat"]
                draft["longitude"] = matched_geo["lng"]
            draft.setdefault("jurisdictionId", matched_geo["jurisdictionId"])
            draft.setdefault("approvingAuthority", matched_geo["approvingAuthority"])
            mark("location")
        else:
            # Generic "in <Place>" extraction if not in known gazetteer
            in_loc = re.search(r"\b(?:in|at|near)\s+([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?)", raw)
            if in_loc and not draft.get("cityVillage"):
                city_guess = in_loc.group(1).strip()
                if city_guess.lower() not in {"maharashtra", "india", "acres", "gunta", "hectares"}:
                    draft["cityVillage"] = city_guess
                    draft.setdefault("district", city_guess)
                    draft.setdefault("taluka", city_guess)
                    mark("location")

        # 4. Planning Authority / Jurisdiction Override
        for pattern, auth_id, auth_label in AUTHORITY_PATTERNS:
            if re.search(pattern, lower):
                draft["jurisdictionId"] = auth_id
                draft["approvingAuthority"] = auth_label
                mark("jurisdictionId")
                break

        # 5. Project Type & Land Classification
        if re.search(r"\bcommercial\b|\bretail\b|\boffice\b|\bshopping\b", lower):
            draft["type"] = "Commercial"
            draft["landClassification"] = "N.A. Commercial"
            draft["landUse"] = "COMMERCIAL"
            mark("type")
        elif re.search(r"\bmixed[\s-]*use\b|\bresidential\s*\+\s*commercial\b", lower):
            draft["type"] = "Mixed Use"
            draft["landClassification"] = "N.A. Mixed Use"
            draft["landUse"] = "MIXED_USE"
            mark("type")
        elif re.search(r"\bindustrial\b|\bwarehous|\blogistics\b|\bmidc\b", lower):
            draft["type"] = "Industrial"
            draft["landClassification"] = "Industrial NA"
            draft["landUse"] = "COMMERCIAL"
            mark("type")
        elif re.search(r"\bfarm\s*plot|\bagri|\bweekend\s*estate", lower):
            draft["type"] = "Farm Plots"
            draft["landClassification"] = "Agricultural / Farm Plots"
            draft["landUse"] = "RESIDENTIAL"
            mark("type")
        elif re.search(r"\bresidential\b|\bplotting\b|\bplotted\b|\bvilla\b|\btownship\b|\bhousing\b", lower):
            draft["type"] = "Residential"
            draft["landClassification"] = "N.A. Residential"
            draft["landUse"] = "RESIDENTIAL"
            mark("type")

        if re.search(r"\bgaothan\b|\bcongested\b|\bold\s*city\b", lower):
            draft["isCongested"] = True
            mark("isCongested")

        # 6. Project Name & Developer Extraction
        name_patterns = [
            r"(?:project\s+(?:named|called|title)|named|called|name\s*[:=])\s*[\"']?([A-Za-z0-9][A-Za-z0-9\s\-&']{2,45}?)[\"']?(?=(?:\s+(?:in|at|near|by|with|of|on|spread|measuring|having|area|land|survey|gut|for)\b|,|\.|$))",
            r"[\"']([A-Za-z0-9][A-Za-z0-9\s\-&']{2,45})[\"']",
        ]
        for pat in name_patterns:
            nm = re.search(pat, raw, re.I)
            if nm:
                candidate = _to_title_clean(nm.group(1))
                if len(candidate) >= 3 and not re.match(r"^\d+\s*(acres?|gunta|hectare|sqft|ft)", candidate, re.I):
                    draft["name"] = candidate
                    mark("name")
                    break

        dev_match = re.search(
            r"(?:developer\s*[:=]?\s*|developed\s+by\s+|builder\s*[:=]?\s*|by\s+)([A-Za-z0-9][A-Za-z0-9\s.&'\-]{2,45}?)(?=(?:\s+(?:in|at|near|with|having|survey|gut|rera|on|for|plot|road)\b|,|\.|$))",
            raw,
            re.I,
        )
        if dev_match:
            dev_clean = _to_title_clean(dev_match.group(1))
            if len(dev_clean) >= 3 and dev_clean.lower() not in {"me", "ai", "agent", "kshetra"}:
                draft["developer"] = dev_clean
                mark("developer")

        # 7. Survey / Gut / Khasra Numbers
        survey_matches = re.findall(
            r"(?:survey|gut|gat|khasra)\s*(?:no\.?|number|nos\.?)?\s*[:\-]?\s*([0-9]+(?:/[0-9A-Za-z]+)*(?:\s*(?:,|and|&)\s*[0-9]+(?:/[0-9A-Za-z]+)*)*)",
            raw,
            re.I,
        )
        if survey_matches:
            surveys: List[str] = []
            for grp in survey_matches:
                parts = re.split(r"\s*(?:,|and|&)\s*", grp.strip())
                for p in parts:
                    p_clean = p.strip()
                    if p_clean:
                        prefix = "Gut No." if "gut" in lower or "gat" in lower else ("Khasra" if "khasra" in lower else "Survey No.")
                        surveys.append(f"{prefix} {p_clean}")
            if surveys:
                draft["surveyNumbers"] = list(dict.fromkeys(surveys))
                mark("surveyNumbers")

        # 8. RERA Number
        rera_match = re.search(r"\b(P\d{11})\b", raw, re.I)
        if rera_match:
            draft["reraNo"] = rera_match.group(1).upper()
            mark("reraNo")

        # 9. Land Dimensions & Gross Area Parsing (carefully distinguish land vs plot dimensions)
        # First check explicit plot size / plot dimensions so we don't confuse them with total land dimensions
        plot_dim_match = re.search(
            r"(?:plot(?:s|\s+size|\s+area)?\s*(?:of|around|approx|about|:|=)?\s*)(\d{2,3}(?:\.\d+)?)\s*(?:x|×|by|\*)\s*(\d{2,3}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)?",
            lower,
        )
        if plot_dim_match:
            pw = float(plot_dim_match.group(1))
            ph = float(plot_dim_match.group(2))
            unit = plot_dim_match.group(3) or "ft"
            if unit.startswith("m"):
                pw *= FT_PER_METER
                ph *= FT_PER_METER
            draft["targetPlotSqft"] = round(pw * ph, 1)
            mark("targetPlotSqft")

        plot_area_match = re.search(
            r"(?:plot(?:s|\s+size|\s+area)?\s*(?:of|around|approx|about|size|:|=)?\s*|each\s+plot\s*(?:of)?\s*)(\d{3,5}(?:\.\d+)?)\s*(sq\.?\s*ft|sqft|square\s*feet|sq\.?\s*m|sqm|square\s*meters|gunta|guntha)",
            lower,
        )
        if plot_area_match:
            val = float(plot_area_match.group(1))
            u = plot_area_match.group(2)
            if "m" in u:
                val *= SQFT_PER_SQM
            elif "gunt" in u:
                val *= SQFT_PER_GUNTA
            draft["targetPlotSqft"] = round(val, 1)
            mark("targetPlotSqft")

        # Road width
        road_match = re.search(
            r"(\d{1,3}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)\s*(?:wide\s*)?(?:internal\s*)?roads?|roads?\s*(?:of|width)?\s*(\d{1,3}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)",
            lower,
        )
        if road_match:
            r_val = float(road_match.group(1) or road_match.group(3))
            r_unit = road_match.group(2) or road_match.group(4) or "ft"
            if r_unit.startswith("m"):
                r_val *= FT_PER_METER
            draft["roadWidthFt"] = round(r_val, 1)
            mark("roadWidthFt")

        # Garden / Open space %
        garden_match = re.search(r"(\d{1,2}(?:\.\d+)?)\s*%\s*(?:open\s*space|garden|recreational|park)", lower)
        if garden_match:
            draft["gardenPercentage"] = min(35.0, max(5.0, float(garden_match.group(1))))
            mark("gardenPercentage")

        # Setback
        setback_match = re.search(r"(\d{1,2}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)\s*setback|setback\s*(?:of)?\s*(\d{1,2}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)", lower)
        if setback_match:
            sb_val = float(setback_match.group(1) or setback_match.group(3))
            sb_u = setback_match.group(2) or setback_match.group(4) or "ft"
            if sb_u.startswith("m"):
                sb_val *= FT_PER_METER
            draft["setbackFt"] = round(sb_val, 1)
            mark("setbackFt")

        # Land dimensions (excluding the matched plot dimension span)
        text_for_land = raw
        if plot_dim_match:
            text_for_land = raw[:plot_dim_match.start()] + " " + raw[plot_dim_match.end():]

        land_dim_match = re.search(
            r"(\d{2,5}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)?\s*(?:x|×|by|\*)\s*(\d{2,5}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)?",
            text_for_land,
            re.I,
        )
        if not land_dim_match:
            land_dim_match = re.search(
                r"length\s*(?:of|=|:)?\s*(\d{2,5}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)?.*?(?:breadth|width)\s*(?:of|=|:)?\s*(\d{2,5}(?:\.\d+)?)\s*(ft|feet|m|meter|meters)?",
                text_for_land,
                re.I,
            )

        if land_dim_match:
            l_val = float(land_dim_match.group(1))
            l_u = (land_dim_match.group(2) or land_dim_match.group(4) or "ft").lower()
            b_val = float(land_dim_match.group(3))
            b_u = (land_dim_match.group(4) or land_dim_match.group(2) or "ft").lower()
            if l_u.startswith("m"):
                l_val *= FT_PER_METER
            if b_u.startswith("m"):
                b_val *= FT_PER_METER
            if l_val >= 50 and b_val >= 50:
                draft["lengthFt"] = round(max(l_val, b_val), 1)
                draft["breadthFt"] = round(min(l_val, b_val), 1)
                total_sqft = draft["lengthFt"] * draft["breadthFt"]
                draft["grossArea"] = round(total_sqft / SQFT_PER_ACRE, 2) if total_sqft >= 21780 else round(total_sqft, 1)
                draft["areaUnit"] = "Acres" if total_sqft >= 21780 else "Sq. Ft."
                mark("dimensions")
                mark("grossArea")

        # Gross Land Area (Acres, Gunta, Hectares, SqFt, SqM, Bigha)
        area_match = re.search(
            r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*(acres?|gunth?a|gunthe|hectares?|ha\b|sq\.?\s*ft|sqft|square\s*feet|sq\.?\s*m|sqm|square\s*meters|bigha|sq\.?\s*yards?|gaj)",
            text_for_land,
            re.I,
        )
        if area_match and "dimensions" not in extracted_fields:
            num_val = float(area_match.group(1).replace(",", ""))
            u_raw = area_match.group(2).lower()
            if "acre" in u_raw:
                draft["grossArea"] = num_val
                draft["areaUnit"] = "Acres"
                total_sqft = num_val * SQFT_PER_ACRE
            elif "gunt" in u_raw:
                draft["grossArea"] = num_val
                draft["areaUnit"] = "Gunta"
                total_sqft = num_val * SQFT_PER_GUNTA
            elif "hect" in u_raw or u_raw == "ha":
                draft["grossArea"] = num_val
                draft["areaUnit"] = "Hectares"
                total_sqft = num_val * SQFT_PER_HECTARE
            elif "bigha" in u_raw:
                draft["grossArea"] = round((num_val * SQFT_PER_BIGHA) / SQFT_PER_ACRE, 2)
                draft["areaUnit"] = "Acres"
                total_sqft = num_val * SQFT_PER_BIGHA
            elif "gaj" in u_raw or "yard" in u_raw:
                total_sqft = num_val * SQFT_PER_SQYD
                draft["grossArea"] = round(total_sqft, 1)
                draft["areaUnit"] = "Sq. Ft."
            elif "m" in u_raw:
                total_sqft = num_val * SQFT_PER_SQM
                draft["grossArea"] = round(total_sqft / SQFT_PER_ACRE, 2) if total_sqft >= 21780 else round(total_sqft, 1)
                draft["areaUnit"] = "Acres" if total_sqft >= 21780 else "Sq. Ft."
            else:
                total_sqft = num_val
                draft["grossArea"] = num_val
                draft["areaUnit"] = "Sq. Ft."

            # Derive realistic rectangular/trapezoidal parcel dimensions (~1.35:1)
            aspect = 1.35
            breadth_ft = math.sqrt(max(3600.0, total_sqft) / aspect)
            length_ft = breadth_ft * aspect
            draft["lengthFt"] = round(length_ft, 1)
            draft["breadthFt"] = round(breadth_ft, 1)
            mark("grossArea")

        # 10. Commercial Rate / Pricing
        rate_match = re.search(
            r"(?:rate|price|@)\s*(?:of|is|rs\.?|₹)?\s*(\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:/|\s*per\s*)?(?:sq\.?\s*ft|sqft)",
            lower,
        )
        if rate_match:
            draft["baseRatePerSqFt"] = float(rate_match.group(1).replace(",", ""))
            mark("baseRatePerSqFt")

        price_range_match = re.search(
            r"(?:budget|price(?:\s*range)?|ticket\s*size)\s*(?:of|from|between|:)?\s*₹?\s*(\d+(?:\.\d+)?\s*(?:cr|crore|l|lac|lakh|lakhs|k)?)\s*(?:to|-|–)\s*₹?\s*(\d+(?:\.\d+)?\s*(?:cr|crore|l|lac|lakh|lakhs|k)?)",
            lower,
        )
        if price_range_match:
            p_min = _extract_money_inr(price_range_match.group(1))
            p_max = _extract_money_inr(price_range_match.group(2))
            if p_min and p_max:
                draft["priceMin"] = min(p_min, p_max)
                draft["priceMax"] = max(p_min, p_max)
                mark("priceRange")

        # 11. Smart Defaults for any remaining required Kshetra ProjectCreate fields
        city = draft.get("cityVillage") or "Pune"
        draft.setdefault("state", "Maharashtra")
        draft.setdefault("district", "Pune")
        draft.setdefault("taluka", "Haveli")
        draft.setdefault("cityVillage", city)
        draft.setdefault("pincode", "411001")
        draft.setdefault("latitude", 18.5204)
        draft.setdefault("longitude", 73.8567)
        draft.setdefault("type", "Residential")
        draft.setdefault("landClassification", "N.A. Residential")
        draft.setdefault("landUse", "RESIDENTIAL")
        draft.setdefault("isCongested", False)
        draft.setdefault("jurisdictionId", "IN_MH_PMC")
        draft.setdefault("approvingAuthority", "PMC / PMRDA")
        draft.setdefault("developer", "Kshetra Land Developers")
        draft.setdefault("surveyNumbers", ["Gut No. 101/1"])
        draft.setdefault("grossArea", 2.5)
        draft.setdefault("areaUnit", "Acres")
        draft.setdefault("lengthFt", 384.0)
        draft.setdefault("breadthFt", 284.0)
        draft.setdefault("targetPlotSqft", 1200.0)
        draft.setdefault("roadWidthFt", 30.0)
        draft.setdefault("gardenPercentage", 10.0)
        draft.setdefault("setbackFt", 10.0)
        draft.setdefault("baseRatePerSqFt", 2800.0)
        if not draft.get("priceMin") or not draft.get("priceMax"):
            est_plot_price = draft["targetPlotSqft"] * draft["baseRatePerSqFt"]
            draft["priceMin"] = round(est_plot_price * 0.85, -4)
            draft["priceMax"] = round(est_plot_price * 1.85, -4)

        if not draft.get("name"):
            type_suffix = "Business Park" if draft["type"] == "Commercial" else "Enclave"
            draft["name"] = f"{draft['cityVillage']} Green {type_suffix}"

        draft.setdefault("description", f"AI-structured {draft['type']} plotted layout project at {draft['cityVillage']}, {draft['district']}.")
        draft.setdefault("startDate", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        draft.setdefault("expectedCompletion", (datetime.now(timezone.utc) + timedelta(days=730)).strftime("%Y-%m-%d"))

        # 12. Build Authentic Boundary Polygon & Satellite Coordinates
        poly_cad = build_parcel_polygon_from_dimensions(
            draft["lengthFt"],
            draft["breadthFt"],
            irregular=True,
        )
        sat_coords = cad_polygon_to_satellite_coords(
            poly_cad,
            float(draft["latitude"]),
            float(draft["longitude"]),
        )

        area_sqft = round(draft["lengthFt"] * draft["breadthFt"], 1)
        area_sqm = round(area_sqft / SQFT_PER_SQM, 1)

        draft["polygonVertices"] = poly_cad
        draft["satelliteCoords"] = sat_coords
        draft["computedAreaSqft"] = area_sqft
        draft["computedAreaSqm"] = area_sqm
        draft["extractedFields"] = extracted_fields

        # Compute missing critical info check (so agent knows whether user gave specifics or used defaults)
        missing_prompts: List[str] = []
        if "name" not in extracted_fields:
            missing_prompts.append("Project Name (auto-suggested: " + draft["name"] + ")")
        if "location" not in extracted_fields and "coordinates" not in extracted_fields:
            missing_prompts.append("City / Locality or Lat-Lng (defaulted to Pune)")
        if "grossArea" not in extracted_fields and "dimensions" not in extracted_fields:
            missing_prompts.append("Land Area or Dimensions (defaulted to 2.5 Acres)")

        draft["missingSuggestions"] = missing_prompts
        draft["readyToCreate"] = True
        return draft


nlp_land_parser_instance = NlpLandParser()
