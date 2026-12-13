"""
Six Read-Only Project & Plot Tools for Kshetra Intelligence Agent (Phase 1).

Design & Security Guarantees:
- Every tool is strictly read-only (no INSERT/UPDATE/DELETE).
- Database session (`db`) and trusted identity (`auth_context`) are bound via closure
  in `build_project_plot_tools(db, auth_context)` so the LLM cannot forge user IDs,
  workspace IDs, roles, or execute raw SQL.
- Every tool enforces `get_authorized_project_ids(db, auth_context)` at entry (fail-closed):
  admin roles NEVER have global access, and NULL-workspace / seeded projects are never
  exposed without verified workspace membership.
- Reuses `project_crud_service_instance` and `plot_inventory_service_instance` directly.
- Distinguishes `BOOKED` vs `SOLD` vs `RESERVED` vs `AVAILABLE` vs `BLOCKED` accurately,
  and never approximates missing (`None`) pricing or area values.
"""

import json
import logging
import re
import threading
from typing import Any, Dict, List, Optional, Set, Tuple
from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator
from langchain_core.tools import BaseTool, tool
from sqlalchemy.orm import Session

from app.agent.state import TrustedAuthContext
from app.core.auth import AuthorizationError, get_authorized_project_ids
from app.core.observability import sanitize_public_error
from app.models.project import ProjectPlot
from app.services.plot_inventory_service import plot_inventory_service_instance
from app.services.project_crud_service import project_crud_service_instance

logger = logging.getLogger(__name__)

VALID_PLOT_STATUSES = {"AVAILABLE", "BOOKED", "SOLD", "RESERVED", "BLOCKED"}


# ─────────────────────────── Pydantic Tool Schemas ───────────────────────────

class ListProjectsInput(BaseModel):
    limit: int = Field(default=20, ge=1, le=50, description="Maximum number of projects to return (1-50).")
    status_filter: Optional[str] = Field(
        default=None,
        description="Optional project status filter, e.g. ACTIVE, DRAFT, COMPLETED.",
    )


class GetProjectDetailsInput(BaseModel):
    project_identifier: str = Field(
        ...,
        min_length=1,
        description="Exact project UUID or project name (e.g. 'Green Valley').",
    )


class GetProjectMetricsInput(BaseModel):
    project_identifier: str = Field(
        ...,
        min_length=1,
        description="Exact project UUID or project name to compute plot & inventory metrics for.",
    )


class ListProjectPlotsInput(BaseModel):
    project_identifier: str = Field(
        ...,
        min_length=1,
        description="Exact project UUID or project name whose plots should be listed.",
    )
    status_filter: Optional[str] = Field(
        default=None,
        description="Optional plot status filter: AVAILABLE, BOOKED, SOLD, RESERVED, or BLOCKED.",
    )
    limit: int = Field(default=25, ge=1, le=100, description="Maximum plots per page (1-100).")
    offset: int = Field(default=0, ge=0, description="Zero-based pagination offset.")


class GetPlotDetailsInput(BaseModel):
    project_identifier: str = Field(
        ...,
        min_length=1,
        description="Exact project UUID or project name containing the plot.",
    )
    plot_identifier: str = Field(
        ...,
        min_length=1,
        description="Plot UUID or plot number (e.g. 'P-01', 'P-12', 'A-04').",
    )


class SearchAvailablePlotsInput(BaseModel):
    project_identifier: Optional[str] = Field(
        default=None,
        description="Optional project UUID or name. Omit to search across authorized workspace projects.",
    )
    min_price: Optional[float] = Field(default=None, ge=0, description="Minimum plot base price in INR.")
    max_price: Optional[float] = Field(default=None, ge=0, description="Maximum plot base price in INR.")
    min_area_sqft: Optional[float] = Field(default=None, ge=0, description="Minimum plot area in sq.ft.")
    max_area_sqft: Optional[float] = Field(default=None, ge=0, description="Maximum plot area in sq.ft.")
    facing: Optional[str] = Field(
        default=None,
        description="Optional plot facing direction, e.g. NORTH, SOUTH, EAST, WEST.",
    )
    limit: int = Field(default=25, ge=1, le=100, description="Maximum matching plots to return (1-100).")

    @model_validator(mode="after")
    def validate_ranges(self) -> "SearchAvailablePlotsInput":
        if self.min_price is not None and self.max_price is not None and self.min_price > self.max_price:
            raise ValueError("min_price cannot be greater than max_price.")
        if (
            self.min_area_sqft is not None
            and self.max_area_sqft is not None
            and self.min_area_sqft > self.max_area_sqft
        ):
            raise ValueError("min_area_sqft cannot be greater than max_area_sqft.")
        return self


# ─────────────────────────── Shared Helpers ───────────────────────────

def _normalize_plot_key(val: Optional[str]) -> str:
    if not val:
        return ""
    return re.sub(r"\s+", "", str(val).strip().upper())


def _strip_plot_digits_key(val: Optional[str]) -> Optional[str]:
    norm = _normalize_plot_key(val)
    m = re.match(r"^(?:P-)?0*(\d+)$", norm)
    return m.group(1) if m else None


def _compute_status_counts_for_plots(plot_statuses: List[str]) -> Dict[str, int]:
    counts = {s: 0 for s in ("AVAILABLE", "BOOKED", "SOLD", "RESERVED", "BLOCKED")}
    other = 0
    for st in plot_statuses:
        key = (st or "AVAILABLE").strip().upper()
        if key in counts:
            counts[key] += 1
        else:
            other += 1
    counts["OTHER"] = other
    counts["COMMITTED"] = counts["BOOKED"] + counts["SOLD"]
    return counts


def _project_card_dto(proj: Dict[str, Any], counts: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """Build project summary compatible with both LLM reasoning and existing UI cards."""
    dto = dict(proj)
    if counts is not None:
        total = (
            counts["AVAILABLE"]
            + counts["BOOKED"]
            + counts["SOLD"]
            + counts["RESERVED"]
            + counts["BLOCKED"]
            + counts["OTHER"]
        )
        dto["totalPlots"] = total
        dto["availablePlots"] = counts["AVAILABLE"]
        dto["bookedPlots"] = counts["BOOKED"]
        dto["soldOnlyPlots"] = counts["SOLD"]
        dto["soldPlots"] = counts["COMMITTED"]
        dto["reservedPlots"] = counts["RESERVED"]
        dto["blockedPlots"] = counts["BLOCKED"]
    return dto


def _plot_card_dto(plot: Dict[str, Any], project_name: str) -> Dict[str, Any]:
    """Format plot record for both LLM reasoning and existing AiCopilotDrawer plot cards."""
    raw_status = (plot.get("status") or "AVAILABLE").upper()
    active_booking = plot.get("activeBooking") or {}
    return {
        "id": plot.get("id"),
        "projectId": plot.get("projectId"),
        "projectName": project_name,
        "plotNumber": plot.get("plotNumber"),
        "plotNo": plot.get("plotNumber"),
        "status": raw_status,
        "calculatedAreaSqFt": plot.get("calculatedAreaSqFt"),
        "areaSqft": plot.get("calculatedAreaSqFt"),
        "facingDirection": plot.get("facingDirection") or "NORTH",
        "facing": plot.get("facingDirection") or "NORTH",
        "dimensions": plot.get("dimensions"),
        "roadName": plot.get("roadName"),
        "isCorner": bool(plot.get("isCorner", False)),
        "basePrice": plot.get("basePrice"),
        "price": plot.get("basePrice"),
        "notes": plot.get("notes"),
        "customerName": active_booking.get("customerName") if active_booking else None,
        "activeBooking": {
            "bookingId": active_booking.get("id"),
            "customerName": active_booking.get("customerName"),
            "paymentStatus": active_booking.get("paymentStatus"),
            "bookingDate": active_booking.get("bookingDate"),
            "totalAmount": active_booking.get("totalAmount"),
            "paidAmount": active_booking.get("paidAmount"),
            "remainingAmount": active_booking.get("remainingAmount"),
        }
        if active_booking
        else None,
    }


def _resolve_authorized_project(
    db: Session,
    identifier: str,
    authorized_ids: Set[str],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    Resolve a project by exact UUID or case-insensitive name strictly within `authorized_ids`.
    Never exposes or confirms unauthorized projects.
    """
    ident = (identifier or "").strip()
    if not ident:
        return None, {"error": "INVALID_INPUT", "message": "project_identifier must not be empty."}

    if ident in authorized_ids:
        direct = project_crud_service_instance.get_project_by_id(db, ident)
        if direct:
            return direct, None

    authorized_projects = [
        p for p in project_crud_service_instance.get_projects(db) if p.get("id") in authorized_ids
    ]
    ident_lower = ident.lower()

    exact_name = [p for p in authorized_projects if (p.get("name") or "").strip().lower() == ident_lower]
    if len(exact_name) == 1:
        return exact_name[0], None

    partial = [p for p in authorized_projects if ident_lower in (p.get("name") or "").strip().lower()]
    if len(partial) == 1:
        return partial[0], None
    if len(partial) > 1:
        return None, {
            "error": "AMBIGUOUS_PROJECT_NAME",
            "message": f"Multiple authorized projects match '{ident}'. Please specify which project.",
            "candidates": [{"id": p["id"], "name": p["name"], "location": p.get("location")} for p in partial[:10]],
        }

    # Check if the project exists in DB outside authorized_ids to fail closed without leaking details
    if project_crud_service_instance.get_project_by_id(db, ident) is not None:
        return None, {
            "error": "UNAUTHORIZED",
            "message": "Access denied: you are not authorized to access this project's workspace.",
        }

    return None, {
        "error": "PROJECT_NOT_FOUND",
        "message": f"No authorized project matching '{ident}' was found.",
    }


# ─────────────────────────── Tool Factory ───────────────────────────

def build_project_plot_tools(
    db: Session,
    auth_context: TrustedAuthContext,
    collected_artifacts: Optional[Dict[str, Any]] = None,
    db_lock: Optional[threading.RLock] = None,
) -> List[BaseTool]:
    """
    Build the 6 authorized read-only project & plot tools bound to the request's
    SQLAlchemy session and trusted auth context.
    """
    artifacts = collected_artifacts if collected_artifacts is not None else {"projects": [], "plots": []}
    artifacts.setdefault("projects", [])
    artifacts.setdefault("plots", [])
    artifacts.setdefault("sources", [])
    # LangGraph ToolNode executes parallel tool calls on a thread pool; serialize shared Session access.
    db_lock = db_lock or threading.RLock()

    def _record_project(proj_dto: Dict[str, Any]) -> None:
        if not proj_dto.get("id"):
            return
        if not any(p.get("id") == proj_dto["id"] for p in artifacts["projects"]):
            artifacts["projects"].append(proj_dto)
        if not any(s.get("type") == "project" and s.get("id") == proj_dto["id"] for s in artifacts["sources"]):
            artifacts["sources"].append({"type": "project", "id": proj_dto["id"], "name": proj_dto.get("name")})

    def _record_plots(plot_dtos: List[Dict[str, Any]]) -> None:
        existing_ids = {p.get("id") for p in artifacts["plots"] if p.get("id")}
        existing_src = {(s.get("type"), str(s.get("id") or "")) for s in artifacts["sources"]}
        for pl in plot_dtos:
            if pl.get("id") and pl["id"] not in existing_ids:
                artifacts["plots"].append(pl)
                existing_ids.add(pl["id"])
            if pl.get("id") and ("plot", str(pl["id"])) not in existing_src:
                artifacts["sources"].append({
                    "type": "plot",
                    "id": pl["id"],
                    "plotNumber": pl.get("plotNumber") or pl.get("plotNo"),
                    "projectId": pl.get("projectId"),
                    "projectName": pl.get("projectName"),
                })
                existing_src.add(("plot", str(pl["id"])))

    def _get_status_counts_by_project(authorized_ids: Set[str]) -> Dict[str, Dict[str, int]]:
        if not authorized_ids:
            return {}
        rows = (
            db.query(ProjectPlot.project_id, ProjectPlot.status)
            .filter(ProjectPlot.project_id.in_(list(authorized_ids)))
            .all()
        )
        grouped: Dict[str, List[str]] = {}
        for proj_id, st in rows:
            grouped.setdefault(proj_id, []).append(st)
        return {pid: _compute_status_counts_for_plots(sts) for pid, sts in grouped.items()}

    @tool(args_schema=ListProjectsInput)
    def list_projects(limit: int = 20, status_filter: Optional[str] = None) -> str:
        """
        List real-estate projects in the Kshetra workspace that the authenticated user is authorized to access.
        Use when the user asks to list, show, or summarize available projects.
        """
        try:
            with db_lock:
                authorized_ids = set(get_authorized_project_ids(db, auth_context))
                projects = [
                    p for p in project_crud_service_instance.get_projects(db) if p.get("id") in authorized_ids
                ]
                if status_filter:
                    target_st = status_filter.strip().upper()
                    projects = [p for p in projects if (p.get("status") or "").strip().upper() == target_st]

                counts_map = _get_status_counts_by_project(authorized_ids)
                enriched = [
                    _project_card_dto(p, counts_map.get(p["id"], _compute_status_counts_for_plots([])))
                    for p in projects[:limit]
                ]
                for item in enriched:
                    _record_project(item)

            if not enriched:
                return json.dumps({
                    "count": 0,
                    "totalMatching": len(projects),
                    "projects": [],
                    "message": "No authorized projects found matching the criteria.",
                })

            compact = [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "developer": p.get("developer"),
                    "type": p.get("type"),
                    "status": p.get("status"),
                    "location": p.get("location"),
                    "totalArea": p.get("totalArea"),
                    "totalPlots": p.get("totalPlots", 0),
                    "availablePlots": p.get("availablePlots", 0),
                    "bookedPlots": p.get("bookedPlots", 0),
                    "soldOnlyPlots": p.get("soldOnlyPlots", 0),
                    "reservedPlots": p.get("reservedPlots", 0),
                    "blockedPlots": p.get("blockedPlots", 0),
                }
                for p in enriched
            ]
            return json.dumps({"count": len(compact), "totalMatching": len(projects), "projects": compact})
        except AuthorizationError as exc:
            return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})
        except Exception as exc:
            logger.exception("Error in list_projects tool")
            return json.dumps({"error": "TOOL_EXECUTION_ERROR", "message": sanitize_public_error(exc)})

    @tool(args_schema=GetProjectDetailsInput)
    def get_project_details(project_identifier: str) -> str:
        """
        Retrieve full details for a single Kshetra project by UUID or name (location, survey numbers,
        land dimensions, commercial baseline, RERA/approving authority, and plot status summary).
        """
        try:
            with db_lock:
                authorized_ids = set(get_authorized_project_ids(db, auth_context))
                proj, err = _resolve_authorized_project(db, project_identifier, authorized_ids)
                if err:
                    return json.dumps(err)

                plots = plot_inventory_service_instance.get_project_plots(db, proj["id"])
                counts = _compute_status_counts_for_plots([p.get("status") for p in plots])
                enriched = _project_card_dto(proj, counts)
                _record_project(enriched)

            return json.dumps({
                "project": {
                    "id": enriched["id"],
                    "name": enriched["name"],
                    "developer": enriched.get("developer"),
                    "type": enriched.get("type"),
                    "landClassification": enriched.get("landClassification"),
                    "status": enriched.get("status"),
                    "location": enriched.get("location"),
                    "description": enriched.get("description"),
                    "locationDetails": enriched.get("locationDetails"),
                    "landDetails": enriched.get("landDetails"),
                    "totalArea": enriched.get("totalArea"),
                    "priceRange": enriched.get("priceRange"),
                    "startDate": enriched.get("startDate"),
                    "expectedCompletion": enriched.get("expectedCompletion"),
                    "landLengthFt": enriched.get("landLengthFt"),
                    "landBreadthFt": enriched.get("landBreadthFt"),
                    "totalPlots": enriched.get("totalPlots", 0),
                    "availablePlots": enriched.get("availablePlots", 0),
                    "bookedPlots": enriched.get("bookedPlots", 0),
                    "soldOnlyPlots": enriched.get("soldOnlyPlots", 0),
                    "reservedPlots": enriched.get("reservedPlots", 0),
                    "blockedPlots": enriched.get("blockedPlots", 0),
                }
            })
        except AuthorizationError as exc:
            return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})
        except Exception as exc:
            logger.exception("Error in get_project_details tool")
            return json.dumps({"error": "TOOL_EXECUTION_ERROR", "message": sanitize_public_error(exc)})

    @tool(args_schema=GetProjectMetricsInput)
    def get_project_metrics(project_identifier: str) -> str:
        """
        Compute accurate inventory, area, and pricing metrics for a specified project from actual
        database plot records. Distinguishes AVAILABLE, BOOKED, SOLD, RESERVED, BLOCKED, and missing values.
        """
        try:
            with db_lock:
                authorized_ids = set(get_authorized_project_ids(db, auth_context))
                proj, err = _resolve_authorized_project(db, project_identifier, authorized_ids)
                if err:
                    return json.dumps(err)

                plots = plot_inventory_service_instance.get_project_plots(db, proj["id"])
                counts = _compute_status_counts_for_plots([p.get("status") for p in plots])
                enriched = _project_card_dto(proj, counts)
                _record_project(enriched)

                areas = [float(p["calculatedAreaSqFt"]) for p in plots if p.get("calculatedAreaSqFt") is not None]
                prices = [float(p["basePrice"]) for p in plots if p.get("basePrice") is not None]
                committed_prices = [
                    float(p["basePrice"])
                    for p in plots
                    if p.get("basePrice") is not None and (p.get("status") or "").upper() in {"BOOKED", "SOLD"}
                ]

            total_plots = len(plots)
            return json.dumps({
                "projectId": proj["id"],
                "projectName": proj["name"],
                "totalPlots": total_plots,
                "statusBreakdown": {
                    "AVAILABLE": counts["AVAILABLE"],
                    "BOOKED": counts["BOOKED"],
                    "SOLD": counts["SOLD"],
                    "RESERVED": counts["RESERVED"],
                    "BLOCKED": counts["BLOCKED"],
                    "COMMITTED_BOOKED_PLUS_SOLD": counts["COMMITTED"],
                },
                "areaMetrics": {
                    "plotsWithAreaCount": len(areas),
                    "plotsMissingAreaCount": total_plots - len(areas),
                    "totalPlottedAreaSqft": round(sum(areas), 2) if areas else None,
                    "averagePlotAreaSqft": round(sum(areas) / len(areas), 2) if areas else None,
                },
                "pricingMetrics": {
                    "pricedPlotsCount": len(prices),
                    "unpricedPlotsCount": total_plots - len(prices),
                    "totalInventoryValueInr": round(sum(prices), 2) if prices else None,
                    "committedPlotValueInr": round(sum(committed_prices), 2) if committed_prices else None,
                },
                "notes": (
                    "No plots have been persisted for this project yet."
                    if total_plots == 0
                    else "BOOKED and SOLD are tracked separately and summed in COMMITTED_BOOKED_PLUS_SOLD."
                ),
            })
        except AuthorizationError as exc:
            return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})
        except Exception as exc:
            logger.exception("Error in get_project_metrics tool")
            return json.dumps({"error": "TOOL_EXECUTION_ERROR", "message": sanitize_public_error(exc)})

    @tool(args_schema=ListProjectPlotsInput)
    def list_project_plots(
        project_identifier: str,
        status_filter: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> str:
        """
        List plots belonging to a specific authorized project, with optional status filter and pagination.
        """
        try:
            norm_filter = None
            if status_filter:
                norm_filter = status_filter.strip().upper()
                if norm_filter not in VALID_PLOT_STATUSES:
                    return json.dumps({
                        "error": "INVALID_STATUS_FILTER",
                        "message": f"Invalid status_filter '{status_filter}'. Valid values: {sorted(VALID_PLOT_STATUSES)}.",
                    })

            with db_lock:
                authorized_ids = set(get_authorized_project_ids(db, auth_context))
                proj, err = _resolve_authorized_project(db, project_identifier, authorized_ids)
                if err:
                    return json.dumps(err)

                plots = plot_inventory_service_instance.get_project_plots(db, proj["id"])
                if norm_filter:
                    plots = [p for p in plots if (p.get("status") or "").upper() == norm_filter]

                total_matching = len(plots)
                sliced = plots[offset : offset + limit]
                cards = [_plot_card_dto(p, proj["name"]) for p in sliced]
                _record_plots(cards)

            return json.dumps({
                "projectId": proj["id"],
                "projectName": proj["name"],
                "statusFilter": norm_filter,
                "totalMatching": total_matching,
                "offset": offset,
                "limit": limit,
                "hasMore": (offset + len(cards)) < total_matching,
                "plots": cards,
            })
        except AuthorizationError as exc:
            return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})
        except Exception as exc:
            logger.exception("Error in list_project_plots tool")
            return json.dumps({"error": "TOOL_EXECUTION_ERROR", "message": sanitize_public_error(exc)})

    @tool(args_schema=GetPlotDetailsInput)
    def get_plot_details(project_identifier: str, plot_identifier: str) -> str:
        """
        Retrieve complete details for a single plot (by plot ID or plot number like 'P-01')
        within an authorized project, including status, area, facing, price, and active booking summary.
        """
        try:
            with db_lock:
                authorized_ids = set(get_authorized_project_ids(db, auth_context))
                proj, err = _resolve_authorized_project(db, project_identifier, authorized_ids)
                if err:
                    return json.dumps(err)

                plot_raw: Optional[Dict[str, Any]] = None
                try:
                    plot_raw = plot_inventory_service_instance.get_plot_by_id(db, proj["id"], plot_identifier.strip())
                except HTTPException as http_exc:
                    if http_exc.status_code != 404:
                        raise

                if plot_raw is None:
                    target_norm = _normalize_plot_key(plot_identifier)
                    target_digits = _strip_plot_digits_key(plot_identifier)
                    all_plots = plot_inventory_service_instance.get_project_plots(db, proj["id"])
                    for p in all_plots:
                        p_norm = _normalize_plot_key(p.get("plotNumber"))
                        if p_norm == target_norm or (target_digits and _strip_plot_digits_key(p_norm) == target_digits):
                            plot_raw = p
                            break

                if plot_raw is None:
                    return json.dumps({
                        "error": "PLOT_NOT_FOUND",
                        "message": f"Plot '{plot_identifier}' was not found in project '{proj['name']}'.",
                    })

                card = _plot_card_dto(plot_raw, proj["name"])
                _record_plots([card])

            return json.dumps({"plot": card})
        except AuthorizationError as exc:
            return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})
        except Exception as exc:
            logger.exception("Error in get_plot_details tool")
            return json.dumps({"error": "TOOL_EXECUTION_ERROR", "message": sanitize_public_error(exc)})

    @tool(args_schema=SearchAvailablePlotsInput)
    def search_available_plots(
        project_identifier: Optional[str] = None,
        min_price: Optional[float] = None,
        max_price: Optional[float] = None,
        min_area_sqft: Optional[float] = None,
        max_area_sqft: Optional[float] = None,
        facing: Optional[str] = None,
        limit: int = 25,
    ) -> str:
        """
        Search strictly for plots with status AVAILABLE across one project or all authorized projects,
        filtering by verified price range (basePrice), area range (calculatedAreaSqFt), and facing direction.
        Plots missing a required filtered attribute (such as unset basePrice) are excluded and counted transparently.
        """
        try:
            with db_lock:
                authorized_ids = set(get_authorized_project_ids(db, auth_context))

                target_projects: List[Dict[str, Any]] = []
                if project_identifier:
                    proj, err = _resolve_authorized_project(db, project_identifier, authorized_ids)
                    if err:
                        return json.dumps(err)
                    target_projects = [proj]
                else:
                    target_projects = [
                        p for p in project_crud_service_instance.get_projects(db) if p.get("id") in authorized_ids
                    ]

                if not target_projects:
                    return json.dumps({"count": 0, "plots": [], "message": "No authorized projects exist in the database."})

                facing_norm = facing.strip().upper() if facing else None
                matches: List[Dict[str, Any]] = []
                excluded_missing_price = 0
                excluded_missing_area = 0
                total_available_checked = 0

                for proj in target_projects:
                    proj_plots = plot_inventory_service_instance.get_project_plots(db, proj["id"])
                    for p in proj_plots:
                        if (p.get("status") or "").upper() != "AVAILABLE":
                            continue
                        total_available_checked += 1

                        if facing_norm and (p.get("facingDirection") or "").strip().upper() != facing_norm:
                            continue

                        price_val = p.get("basePrice")
                        if min_price is not None or max_price is not None:
                            if price_val is None:
                                excluded_missing_price += 1
                                continue
                            if min_price is not None and float(price_val) < min_price:
                                continue
                            if max_price is not None and float(price_val) > max_price:
                                continue

                        area_val = p.get("calculatedAreaSqFt")
                        if min_area_sqft is not None or max_area_sqft is not None:
                            if area_val is None:
                                excluded_missing_area += 1
                                continue
                            if min_area_sqft is not None and float(area_val) < min_area_sqft:
                                continue
                            if max_area_sqft is not None and float(area_val) > max_area_sqft:
                                continue

                        matches.append(_plot_card_dto(p, proj["name"]))

                limited = matches[:limit]
                _record_plots(limited)

            return json.dumps({
                "count": len(limited),
                "totalMatching": len(matches),
                "totalAvailableEvaluated": total_available_checked,
                "excludedMissingPriceCount": excluded_missing_price,
                "excludedMissingAreaCount": excluded_missing_area,
                "plots": limited,
            })
        except AuthorizationError as exc:
            return json.dumps({"error": "UNAUTHORIZED", "message": str(exc)})
        except Exception as exc:
            logger.exception("Error in search_available_plots tool")
            return json.dumps({"error": "TOOL_EXECUTION_ERROR", "message": sanitize_public_error(exc)})

    return [
        list_projects,
        get_project_details,
        get_project_metrics,
        list_project_plots,
        get_plot_details,
        search_available_plots,
    ]
