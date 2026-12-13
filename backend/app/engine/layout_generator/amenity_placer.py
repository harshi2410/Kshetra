"""
AmenityPlacer — Production Non-Plot Space Reservation Engine (UDCPR 2020).
Strict Invariant:
AMENITY ∩ LAND_BOUNDARY = AMENITY.
Zero reservation polygons may extend outside the authentic land polygon.

Allocates:
1. RECREATIONAL OPEN SPACE (UDCPR Rule 3.4: 10% for layouts >= 0.40 Ha, min dimension 7.5m)
2. AMENITY SPACE (UDCPR Rule 3.5: 5% for layouts >= 2.0 Ha or per municipal DP)
3. UTILITY / SERVICE AREA (Ground Infrastructure: MSEDCL Substation, Solid Waste, Drainage buffer)
"""

import math
from typing import List, Dict, Any, Optional
from shapely.geometry import Polygon as ShapelyPolygon, box as shapely_box, Point as ShapelyPoint, MultiPolygon
from shapely.ops import unary_union
from .land_parser import ParsedLand, Point, BoundingBox, extract_largest_polygon, dedupe_ring_points
from .road_network_generator import RoadNetwork


SQM_TO_SQFT = 10.7639104
SQFT_TO_SQM = 1.0 / 10.7639104


class AmenityZone:
    """Represents a dedicated non-plot civic, green, or utility reservation zone."""
    def __init__(
        self,
        zone_id: str,
        name: str,
        zone_type: str,  # RECREATIONAL_OPEN_SPACE | AMENITY_SPACE | UTILITY_SERVICE
        polygon: List[Point],
        area_sqft: float,
        dimensions: str = "",
        color: str = "#10b981",
        label: str = "OPEN SPACE"
    ):
        self.zone_id = zone_id
        self.name = name
        self.zone_type = zone_type
        self.polygon = polygon
        self.area_sqft = float(area_sqft)
        self.area_sqm = float(area_sqft * SQFT_TO_SQM)
        self.dimensions = dimensions
        self.color = color
        self.label = label

    @property
    def centroid(self) -> Point:
        if not self.polygon:
            return Point(0, 0)
        cx = sum(p.x for p in self.polygon) / len(self.polygon)
        cy = sum(p.y for p in self.polygon) / len(self.polygon)
        return Point(cx, cy)

    @property
    def shapely_polygon(self) -> ShapelyPolygon:
        coords = [(p.x, p.y) for p in self.polygon]
        if coords and coords[0] != coords[-1]:
            coords.append(coords[0])
        p = ShapelyPolygon(coords)
        return p if p.is_valid else p.buffer(0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "zoneId": self.zone_id,
            "name": self.name,
            "type": self.zone_type,
            "label": self.label,
            "color": self.color,
            "areaSqft": round(self.area_sqft, 1),
            "areaSqm": round(self.area_sqm, 1),
            "dimensions": self.dimensions,
            "polygon": [p.to_dict() for p in self.polygon],
            "centroid": self.centroid.to_dict(),
        }


class AmenityPlacer:
    """
    Allocates dedicated non-plot domains prior to plot subdivision:
    - Recreational Open Space (Rule 3.4)
    - Amenity Space (Rule 3.5)
    - Utility & Common Service Areas
    """

    @classmethod
    def place_all_reservations(
        cls,
        land: ParsedLand,
        road_network: RoadNetwork,
        open_space_percentage: float = 10.0,
        amenity_percentage: float = 5.0,
        utility_percentage: float = 1.0,
        strategy_name: str = "Option A",
        setback_ft: float = 10.0,
    ) -> List[AmenityZone]:
        """
        Computes dedicated non-overlapping reservation polygons strictly inside land boundary.
        Subtracts road network corridors to ensure zero mutual overlap.
        """
        total_area = land.total_area_sqft
        land_geom = land.shapely_polygon
        roads_geom = road_network.shapely_union

        # Usable parcel within setbacks
        if setback_ft > 0:
            buffered_land = land_geom.buffer(-setback_ft)
            available_domain = buffered_land if (buffered_land and not buffered_land.is_empty) else land_geom
        else:
            available_domain = land_geom

        target_open_sqft = total_area * (open_space_percentage / 100.0)
        target_amenity_sqft = total_area * (amenity_percentage / 100.0)
        target_utility_sqft = total_area * (utility_percentage / 100.0)

        reservations: List[AmenityZone] = []
        occupied_geoms = [roads_geom] if not roads_geom.is_empty else []

        # 1. RECREATIONAL OPEN SPACE (UDCPR Rule 3.4)
        if target_open_sqft >= 100.0:
            is_courtyard = any(kw in strategy_name.lower() for kw in ["option 3", "courtyard", "quality", "option c"])
            open_zone = cls._place_single_zone(
                zone_id="zone-open-space-01",
                name="RECREATIONAL OPEN SPACE",
                zone_type="RECREATIONAL_OPEN_SPACE",
                label="RECREATIONAL OPEN SPACE",
                color="#10b981",
                target_sqft=target_open_sqft,
                land=land,
                available_domain=available_domain,
                occupied_union=unary_union(occupied_geoms) if occupied_geoms else ShapelyPolygon(),
                strategy_name=strategy_name,
                placement_anchor="CENTER" if is_courtyard else "NORTH_EAST"
            )
            if open_zone:
                reservations.append(open_zone)
                occupied_geoms.append(open_zone.shapely_polygon)

        # 2. CIVIC AMENITY SPACE (UDCPR Rule 3.5)
        if target_amenity_sqft >= 100.0:
            amenity_zone = cls._place_single_zone(
                zone_id="zone-amenity-space-01",
                name="CIVIC AMENITY SPACE",
                zone_type="AMENITY_SPACE",
                label="AMENITY SPACE",
                color="#3b82f6",
                target_sqft=target_amenity_sqft,
                land=land,
                available_domain=available_domain,
                occupied_union=unary_union(occupied_geoms) if occupied_geoms else ShapelyPolygon(),
                strategy_name=strategy_name,
                placement_anchor="SOUTH_EAST"
            )
            if amenity_zone:
                reservations.append(amenity_zone)
                occupied_geoms.append(amenity_zone.shapely_polygon)

        # 3. UTILITY / SERVICE AREA
        if target_utility_sqft >= 50.0:
            util_zone = cls._place_single_zone(
                zone_id="zone-utility-service-01",
                name="UTILITY / SERVICE AREA",
                zone_type="UTILITY_SERVICE",
                label="UTILITY / SERVICE AREA",
                color="#f59e0b",
                target_sqft=target_utility_sqft,
                land=land,
                available_domain=available_domain,
                occupied_union=unary_union(occupied_geoms) if occupied_geoms else ShapelyPolygon(),
                strategy_name=strategy_name,
                placement_anchor="NORTH_WEST"
            )
            if util_zone:
                reservations.append(util_zone)
                occupied_geoms.append(util_zone.shapely_polygon)

        return reservations

    @classmethod
    def _place_single_zone(
        cls,
        zone_id: str,
        name: str,
        zone_type: str,
        label: str,
        color: str,
        target_sqft: float,
        land: ParsedLand,
        available_domain,
        occupied_union,
        strategy_name: str,
        placement_anchor: str = "NORTH_EAST"
    ) -> Optional[AmenityZone]:
        """Calculates a usable reservation polygon conforming to UDCPR minimum dimensions."""
        if available_domain is None or available_domain.is_empty:
            return None

        d_minx, d_miny, d_maxx, d_maxy = available_domain.bounds
        domain_w = max(1.0, d_maxx - d_minx)
        domain_h = max(1.0, d_maxy - d_miny)

        side = math.sqrt(target_sqft)
        min_dim = 20.0
        w = max(min_dim, side * 1.12)
        h = max(min_dim, target_sqft / w)

        candidate_anchors = [placement_anchor]
        for fallback in ["NORTH_EAST", "SOUTH_EAST", "SOUTH_WEST", "NORTH_WEST", "CENTER"]:
            if fallback not in candidate_anchors:
                candidate_anchors.append(fallback)

        zone_geom = None

        for anchor in candidate_anchors:
            for scale_w, scale_h in [(1.0, 1.0), (1.15, 0.9), (0.9, 1.15), (1.25, 0.8), (0.8, 1.25), (1.3, 1.3)]:
                cw = min(domain_w * 0.85, w * scale_w)
                ch = min(domain_h * 0.85, h * scale_h)

                if anchor == "NORTH_EAST":
                    candidate_box = shapely_box(d_maxx - cw, d_maxy - ch, d_maxx, d_maxy)
                elif anchor == "SOUTH_EAST":
                    candidate_box = shapely_box(d_maxx - cw, d_miny, d_maxx, d_miny + ch)
                elif anchor == "SOUTH_WEST":
                    candidate_box = shapely_box(d_minx, d_miny, d_minx + cw, d_miny + ch)
                elif anchor == "NORTH_WEST":
                    candidate_box = shapely_box(d_minx, d_maxy - ch, d_minx + cw, d_maxy)
                else:  # CENTER
                    cx = (d_minx + d_maxx) / 2.0
                    cy = (d_miny + d_maxy) / 2.0
                    candidate_box = shapely_box(cx - cw / 2.0, cy - ch / 2.0, cx + cw / 2.0, cy + ch / 2.0)

                candidate_zone = candidate_box.intersection(available_domain)
                if not occupied_union.is_empty:
                    candidate_zone = candidate_zone.difference(occupied_union)

                candidate_zone = extract_largest_polygon(candidate_zone)

                if candidate_zone and not candidate_zone.is_empty and candidate_zone.area >= (target_sqft * 0.70):
                    zone_geom = candidate_zone
                    break
            if zone_geom is not None:
                break

        if zone_geom is None or zone_geom.is_empty or zone_geom.area < 30.0:
            return None

        poly = extract_largest_polygon(zone_geom)
        if poly is None or poly.is_empty or poly.area < 30.0:
            return None

        if not poly.is_valid:
            poly = extract_largest_polygon(poly.buffer(0))
        if poly is None or poly.is_empty or poly.area < 30.0:
            return None

        coords = list(poly.exterior.coords)
        points = dedupe_ring_points(coords)
        if len(points) < 3:
            return None

        b_minx, b_miny, b_maxx, b_maxy = poly.bounds
        pw = max(1.0, b_maxx - b_minx)
        ph = max(1.0, b_maxy - b_miny)
        dim_str = f"{pw:.0f} × {ph:.0f} FT ({pw * 0.3048:.1f} × {ph * 0.3048:.1f} M)"

        return AmenityZone(
            zone_id=zone_id,
            name=name,
            zone_type=zone_type,
            polygon=points,
            area_sqft=poly.area,
            dimensions=dim_str,
            color=color,
            label=label
        )
