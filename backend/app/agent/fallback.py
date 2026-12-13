"""
Deterministic Authorized Fallback Router for Kshetra Intelligence Agent.

When no external LLM API key is configured (or AI_PROVIDER=builtin), supported
deterministic ERP queries are executed directly through the same workspace-authorized
LangChain tools used by the LangGraph agent—never fabricating data or bypassing RBAC.
Complex queries that genuinely require LLM reasoning return an honest, actionable
CONFIGURATION_ERROR response.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from langchain_core.tools import BaseTool

logger = logging.getLogger(__name__)


def _invoke_tool(tools_by_name: Dict[str, BaseTool], name: str, args: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    tool = tools_by_name.get(name)
    if not tool:
        return {"error": "TOOL_NOT_FOUND", "message": f"Tool '{name}' is unavailable."}, {"tool": name, "status": "TOOL_NOT_FOUND"}

    raw_out = tool.invoke(args)
    try:
        parsed = json.loads(raw_out) if isinstance(raw_out, str) else raw_out
    except Exception:
        parsed = {"raw": str(raw_out)}

    if not isinstance(parsed, dict):
        parsed = {"result": parsed}

    status_val = str(parsed.get("error") or "ok")
    return parsed, {"tool": name, "status": status_val}


def run_deterministic_erp_fallback(
    *,
    user_message: str,
    tools: List[BaseTool],
    collected_artifacts: Dict[str, Any],
    llm_error_reason: str,
    follow_up_context: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Attempt to answer a supported ERP or Phase 5 Layout Generation/Modification query
    deterministically using authorized tools.
    Returns None if the query requires LLM reasoning and cannot be routed deterministically.
    """
    text = (user_message or "").strip()
    lower = text.lower()
    tools_by_name = {t.name: t for t in tools}

    tool_trace: List[Dict[str, Any]] = []
    intent = "AGENT_CONVERSATION"
    action_out = "DETERMINISTIC_FALLBACK"
    reply_lines: List[str] = []

    # 0A. Phase 5 Layout Modification (follow-up or explicit layout/project reference)
    if re.search(
        r"\b(increase\s+(?:the\s+)?road\s*width|wider\s+(?:internal\s+)?roads?|reduce\s+(?:the\s+)?(?:number\s+of\s+)?plots?|"
        r"fewer\s+plots?|more\s+plots?|make\s+(?:the\s+)?plots?\s+more\s+uniform|uniform\s+plots?|"
        r"(?:allocate|more)\s+(?:space\s+for\s+)?open\s*(?:areas?|spaces?)|"
        r"show\s+(?:me\s+)?(?:another|next|different)\s+alternative|"
        r"regenerate\s+(?:layout\s+)?with|keep\s+(?:the\s+)?boundary\s+unchanged|"
        r"switch\s+to\s+(?:alternative|option)\s*[abc123])\b",
        lower,
    ):
        ctx = follow_up_context or {}
        target_id = ctx.get("activeLayoutId") or (ctx.get("activeProject") or {}).get("id")
        m_lyt = re.search(r"\b(lyt_[a-z0-9]+)\b", text, re.I)
        if m_lyt:
            target_id = m_lyt.group(1)
        if not target_id:
            proj_res, proj_tr = _invoke_tool(tools_by_name, "list_projects", {})
            tool_trace.append(proj_tr)
            projs = proj_res.get("projects") or []
            matched = [p for p in projs if (p.get("name") or "").lower() in lower]
            if len(matched) == 1:
                target_id = matched[0]["id"]
            elif len(projs) == 1:
                target_id = projs[0]["id"]

        if not target_id:
            return {
                "reply": "Please specify which project or layout ID (`lyt_...`) you would like to modify.",
                "intent": "LAYOUT_MODIFICATION_CLARIFY",
                "tool_trace": tool_trace,
                "action": "LAYOUT_CLARIFY",
            }

        res, tr = _invoke_tool(
            tools_by_name,
            "modify_project_layout",
            {"layout_or_project_identifier": target_id, "modification_request": text},
        )
        tool_trace.append(tr)
        intent = "LAYOUT_MODIFIED"
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Could not modify layout ({res['error']}).")
            action_out = "LAYOUT_ERROR"
        else:
            rev = res.get("revision")
            alts = res.get("alternatives") or []
            first_alt = alts[0] if alts else {}
            reply_lines.append(
                f"Created layout revision **v{rev}** for **{res.get('projectName') or target_id}** "
                f"({res.get('changeSummary') or 'updated parameters'})."
            )
            if first_alt:
                reply_lines.append(
                    f"Active option: **{first_alt.get('title')}** — {first_alt.get('plotCount')} plots, "
                    f"utilization {first_alt.get('landUtilizationPercent')}%, validation `{first_alt.get('validationStatus')}`."
                )
            reply_lines.append("Review the updated 2D layout below and click **Approve Layout** when ready.")
            action_out = "LAYOUT_GENERATED"

    # 0B. Phase 5 Autonomous Layout Generation
    elif re.search(
        r"\b(generate\s+(?:a\s+|an\s+)?(?:[a-z\s-]{0,25}\s+)?layout|create\s+plots\s+with\s+(?:internal\s+)?roads|"
        r"show\s+(?:me\s+)?(?:the\s+)?layout|subdivide\s+(?:this\s+|the\s+)?land)\b",
        lower,
    ):
        ctx = follow_up_context or {}
        proj_res, proj_tr = _invoke_tool(tools_by_name, "list_projects", {})
        tool_trace.append(proj_tr)
        projs = proj_res.get("projects") or []
        target_proj = None

        if proj_res.get("error"):
            reply_lines.append(proj_res.get("message") or f"Authorization check failed ({proj_res['error']}).")
            intent = "LAYOUT_ERROR"
            action_out = "LAYOUT_ERROR"
        else:
            matched = [p for p in projs if (p.get("name") or "").lower() in lower]
            if len(matched) == 1:
                target_proj = matched[0]["id"]
            elif ctx.get("activeProject") and (ctx["activeProject"].get("id") in {p["id"] for p in projs}):
                target_proj = ctx["activeProject"]["id"]
            elif len(projs) == 1:
                target_proj = projs[0]["id"]

            if not target_proj:
                if not projs:
                    reply_lines.append("No authorized projects were found in your workspace to generate a layout for.")
                else:
                    names = ", ".join(p.get("name", p["id"]) for p in projs[:6])
                    reply_lines.append(
                        f"Which project should I generate the layout for? Your authorized projects: {names}."
                    )
                intent = "LAYOUT_GENERATION_CLARIFY"
                action_out = "LAYOUT_CLARIFY"
            else:
                res, tr = _invoke_tool(
                    tools_by_name,
                    "generate_project_layout",
                    {"project_identifier": target_proj, "requirements_text": text},
                )
                tool_trace.append(tr)
                if res.get("error"):
                    intent = "LAYOUT_GENERATION_MISSING_INPUT" if res["error"] == "MISSING_LAND_INPUTS" else "LAYOUT_ERROR"
                    action_out = "LAYOUT_ERROR"
                    reply_lines.append(res.get("message") or f"Layout generation failed ({res['error']}).")
                    for mi in res.get("missingItems") or []:
                        reply_lines.append(f"• Missing: {mi}")
                else:
                    intent = "LAYOUT_GENERATED"
                    action_out = "LAYOUT_GENERATED"
                    alts = res.get("alternatives") or []
                    first_alt = alts[0] if alts else {}
                    reply_lines.append(
                        f"Generated **{len(alts)}** candidate layout alternative(s) (revision **v{res.get('revision', 1)}**) "
                        f"for **{res.get('projectName')}** (status: `{res.get('status')}`)."
                    )
                    if first_alt:
                        reply_lines.append(
                            f"• **{first_alt.get('title')}**: **{first_alt.get('plotCount')}** plots · "
                            f"Utilization **{first_alt.get('landUtilizationPercent')}%** · "
                            f"Validation: `{first_alt.get('validationStatus')}`."
                        )
                    if res.get("complianceBasisNote"):
                        reply_lines.append(f"• Constraints: {res['complianceBasisNote']}")
                    reply_lines.append(
                        "Inspect the interactive 2D layout, metrics, and validation report below. "
                        "Explicitly click **Approve Layout** when you are ready to approve."
                    )

    # 1. Pending / Overdue payments
    elif re.search(r"\b(pending\s+payments?|overdue|unpaid|who\s+owes)\b", lower):
        if "customer" in lower or "who" in lower:
            res, tr = _invoke_tool(tools_by_name, "get_customers_with_pending_payments", {})
        else:
            res, tr = _invoke_tool(tools_by_name, "search_pending_payments", {})
        tool_trace.append(tr)
        intent = "QUERY_PAYMENT"
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Payment query failed ({res['error']}).")
        else:
            items = res.get("customers") or res.get("payments") or []
            reply_lines.append(
                f"Found **{len(items)}** matching pending payment record(s) in your authorized workspace (deterministic lookup)."
            )

    # 2. Broker leaderboard / performance
    elif re.search(r"\b(broker\s+leaderboard|compare\s+broker|broker\s+performance|brokers)\b", lower):
        res, tr = _invoke_tool(tools_by_name, "compare_broker_performance", {})
        tool_trace.append(tr)
        intent = "QUERY_BROKER"
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Broker query failed ({res['error']}).")
        else:
            brokers = res.get("brokers") or []
            reply_lines.append(
                f"Retrieved performance metrics for **{len(brokers)}** authorized broker(s) (deterministic lookup)."
            )

    # 3. Project list / inventory / count (prioritized above single-plot lookup for "plot inventory" / "all my projects")
    elif re.search(r"\b(list|show|how\s+many|which|all|my)\b.*\bprojects?\b|\bplot\s+inventory\b", lower):
        res, tr = _invoke_tool(tools_by_name, "list_projects", {})
        tool_trace.append(tr)
        intent = "QUERY_PROJECT"
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Project lookup failed ({res['error']}).")
        else:
            projects = res.get("projects") or []
            if not projects:
                reply_lines.append(
                    "You currently have **0** projects in your authorized workspace. "
                    "(For tenant isolation, unassigned or other-workspace projects are hidden. "
                    "Click **Draft Nagpur project** -> **Confirm & Create Project**, or create a project while signed in.)"
                )
            else:
                names = ", ".join(p.get("name", "Unnamed") for p in projects[:6])
                tot_plots = sum(int(p.get("totalPlots") or 0) for p in projects)
                avail_plots = sum(int(p.get("availablePlots") or 0) for p in projects)
                booked_plots = sum(int(p.get("bookedPlots") or 0) for p in projects)
                sold_plots = sum(int(p.get("soldPlots") or 0) for p in projects)
                reply_lines.append(
                    f"You have **{len(projects)}** authorized project(s): {names}. "
                    f"Inventory totals: **{tot_plots}** plots (**{avail_plots}** available, "
                    f"**{booked_plots}** booked, **{sold_plots}** sold)."
                )

    # 4. Plot lookup (supports both "plot P-05" and bare tokens like "p-05 of sahyadri crest is available?")
    elif re.search(
        r"\b(available\s+plots?|plots?\s+(?:are\s+|that\s+are\s+)?available|plot\s+(?!inventory\b|summary\b|details\b|list\b|status\b|count\b|price\b|info\b|size\b|area\b|metrics\b|report\b)[a-z0-9-]+|plots\s+in)\b",
        lower,
    ) or re.search(r"\b([a-z]{1,2}-\d{1,3}|p\d{1,3}|c\d{1,3})\b", lower):
        plot_match = re.search(
            r"\bplot\s+(?!inventory\b|summary\b|details\b|list\b|status\b|count\b|price\b|info\b|size\b|area\b|metrics\b|report\b)([a-z0-9-]+)\b",
            text,
            re.I,
        ) or re.search(r"\b([a-z]{1,2}-\d{1,3}|p\d{1,3}|c\d{1,3})\b", text, re.I)
        if plot_match and not re.search(r"\b(available\s+plots?|plots?\s+(?:are\s+|that\s+are\s+)?available)\b", lower):
            raw_plot = plot_match.group(1).upper()
            if re.match(r"^[PC]\d{1,3}$", raw_plot):
                plot_num = f"{raw_plot[0]}-{raw_plot[1:].zfill(2)}"
            else:
                plot_num = raw_plot
            proj_res, proj_tr = _invoke_tool(tools_by_name, "list_projects", {})
            tool_trace.append(proj_tr)
            projects = proj_res.get("projects") or []
            intent = "QUERY_PLOT"
            if proj_res.get("error"):
                reply_lines.append(proj_res.get("message") or f"Plot lookup failed ({proj_res['error']}).")
            elif not projects:
                reply_lines.append(
                    "No authorized projects were found in your workspace to look up that plot."
                )
            else:
                matched_plot = None
                preferred_projs = [p for p in projects if (p.get("name") or "").lower() in lower]
                search_order = preferred_projs + [p for p in projects if p not in preferred_projs]
                for proj in search_order:
                    res, tr = _invoke_tool(
                        tools_by_name,
                        "get_plot_details",
                        {"project_identifier": proj["id"], "plot_identifier": plot_num},
                    )
                    tool_trace.append(tr)
                    if not res.get("error"):
                        matched_plot = res.get("plot") or {}
                        break
                if matched_plot:
                    buyer_txt = ""
                    if matched_plot.get("customerName"):
                        buyer_txt = f" · Buyer: **{matched_plot['customerName']}**"
                    price_val = matched_plot.get("price") or matched_plot.get("basePrice")
                    area_val = matched_plot.get("areaSqft") or matched_plot.get("area")
                    details_parts = []
                    if area_val:
                        details_parts.append(f"{int(area_val)} sq.ft")
                    if price_val:
                        details_parts.append(f"₹{int(float(price_val)):,}")
                    extra = f" ({', '.join(details_parts)})" if details_parts else ""
                    reply_lines.append(
                        f"Plot **{matched_plot.get('plotNo') or matched_plot.get('plotNumber') or plot_num}** in **{matched_plot.get('projectName') or 'your project'}** is **{matched_plot.get('status', 'UNKNOWN')}**{extra}{buyer_txt}."
                    )
                else:
                    reply_lines.append(f"Plot **{plot_num}** was not found in your projects.")
        else:
            proj_res, proj_tr = _invoke_tool(tools_by_name, "list_projects", {})
            tool_trace.append(proj_tr)
            projects = proj_res.get("projects") or []
            matched_proj = next((p for p in projects if (p.get("name") or "").lower() in lower), None)
            avail_args = {"project_identifier": matched_proj["id"]} if matched_proj else {}
            res, tr = _invoke_tool(tools_by_name, "search_available_plots", avail_args)
            tool_trace.append(tr)
            intent = "QUERY_PLOT"
            if res.get("error"):
                reply_lines.append(res.get("message") or f"Plot search failed ({res['error']}).")
            else:
                plots = res.get("plots") or []
                scope_label = f" in **{matched_proj['name']}**" if matched_proj else " across your projects"
                reply_lines.append(
                    f"Found **{len(plots)}** available plot(s){scope_label}."
                )

    # 5. Customer lookup (e.g. "customer details for Aarav Deshmukh", "customers in Vindhya Meadows")
    elif re.search(r"\bcustomers?\b", lower):
        proj_res, proj_tr = _invoke_tool(tools_by_name, "list_projects", {})
        tool_trace.append(proj_tr)
        projects = proj_res.get("projects") or []
        matched_proj = next((p for p in projects if (p.get("name") or "").lower() in lower), None)
        cust_match = re.search(r"(?:customer(?:\s+details)?\s+(?:for|named|called)?\s*|about\s+)([a-zA-Z][a-zA-Z\s]{1,50})", text, re.I)
        query_name = ""
        if cust_match and not matched_proj:
            cand = cust_match.group(1).strip()
            if cand.lower() not in {"in", "of", "for", "all", "list", "show", "details"}:
                query_name = cand
        search_args = {"query": query_name}
        if matched_proj:
            search_args["project_identifier"] = matched_proj["id"]
        res, tr = _invoke_tool(tools_by_name, "search_customers", search_args)
        tool_trace.append(tr)
        intent = "QUERY_CUSTOMER"
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Customer lookup failed ({res['error']}).")
        else:
            custs = res.get("customers") or []
            scope_label = f" in **{matched_proj['name']}**" if matched_proj else ""
            reply_lines.append(
                f"Found **{len(custs)}** matching customer record(s){scope_label}."
            )

    # 6. Payments / collections summary
    elif re.search(r"\b(payments?|collections?|collection\s+summary|compare\s+project\s+collections|revenue)\b", lower):
        res, tr = _invoke_tool(tools_by_name, "compare_project_collections", {})
        tool_trace.append(tr)
        intent = "QUERY_PAYMENT"
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Collection query failed ({res['error']}).")
        else:
            projects = res.get("projects") or []
            reply_lines.append(
                f"Computed payment & collection summary across **{len(projects)}** project(s)."
            )

    # 7. Legal / layout documents
    elif re.search(r"\b(legal|rera|layout\s+docs?|documents?)\b", lower):
        res, tr = _invoke_tool(tools_by_name, "get_project_legal_and_layout_docs", {})
        tool_trace.append(tr)
        intent = "QUERY_DOCUMENT"
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Document lookup failed ({res['error']}).")
        else:
            docs = res.get("records") or res.get("documents") or []
            reply_lines.append(
                f"Retrieved **{len(docs)}** project legal/layout record(s) (deterministic lookup)."
            )

    # 8. Phase 4 Land-Plan job lookup / retry / cancel by job_id
    elif re.search(r"\b(lpjob_[a-z0-9]+|land\s*plan)\b", lower):
        m_job = re.search(r"\b(lpjob_[a-z0-9]+)\b", text, re.I)
        if not m_job:
            return None
        job_id = m_job.group(1)
        if "retry" in lower or "resume" in lower:
            res, tr = _invoke_tool(tools_by_name, "retry_land_processing", {"job_id": job_id})
            intent = "LAND_PLAN_RETRY"
        elif "cancel" in lower:
            res, tr = _invoke_tool(tools_by_name, "cancel_land_processing", {"job_id": job_id})
            intent = "LAND_PLAN_CANCEL"
        elif "validat" in lower or "geometry" in lower:
            res, tr = _invoke_tool(tools_by_name, "get_land_geometry_validation", {"job_id": job_id})
            intent = "LAND_PLAN_VALIDATION"
        else:
            res, tr = _invoke_tool(tools_by_name, "get_land_processing_status", {"job_id": job_id})
            intent = "LAND_PLAN_STATUS"
        tool_trace.append(tr)
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Land-plan query failed ({res['error']}).")
        else:
            reply_lines.append(f"Land-plan job `{job_id}` status: **{res.get('status', 'unknown')}**.")

    else:
        # Check if user asked about a specific authorized project by name (without saying "project")
        proj_res, proj_tr = _invoke_tool(tools_by_name, "list_projects", {})
        projs = proj_res.get("projects") or []
        matched_proj = next((p for p in projs if (p.get("name") or "").strip().lower() in lower), None)
        if matched_proj:
            tool_trace.append(proj_tr)
            det_res, det_tr = _invoke_tool(
                tools_by_name, "get_project_details", {"project_identifier": matched_proj["id"]}
            )
            tool_trace.append(det_tr)
            intent = "QUERY_PROJECT"
            p = det_res.get("project") or matched_proj
            reply_lines.append(
                f"**{p.get('name')}** ({p.get('location') or 'Location N/A'}) — "
                f"**{p.get('totalPlots', 0)}** plots (**{p.get('availablePlots', 0)}** available, "
                f"**{p.get('soldPlots', 0)}** sold)."
            )
        else:
            return None

    warnings = list(collected_artifacts.get("warnings") or [])
    if "LLM_RATE_LIMIT" in (llm_error_reason or ""):
        warnings.append(
            "External provider rate limit reached; answered directly using Kshetra's built-in engine."
        )
    elif llm_error_reason and llm_error_reason != "smart_auto_router":
        warnings.append(
            f"Answered via built-in Kshetra engine ({llm_error_reason})."
        )
    collected_artifacts["warnings"] = warnings

    return {
        "reply": "\n".join(reply_lines),
        "intent": intent,
        "tool_trace": tool_trace,
        "action": action_out,
    }
