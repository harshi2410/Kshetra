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
) -> Optional[Dict[str, Any]]:
    """
    Attempt to answer a supported ERP query deterministically using authorized tools.
    Returns None if the query requires LLM reasoning and cannot be routed deterministically.
    """
    text = (user_message or "").strip()
    lower = text.lower()
    tools_by_name = {t.name: t for t in tools}

    tool_trace: List[Dict[str, Any]] = []
    intent = "AGENT_CONVERSATION"
    reply_lines: List[str] = []

    # 1. Pending / Overdue payments
    if re.search(r"\b(pending\s+payments?|overdue|unpaid|who\s+owes)\b", lower):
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

    # 3. Plot lookup (e.g. "is plot P-01 sold", "available plots", "plot A-101")
    elif re.search(r"\b(available\s+plots?|plot\s+[a-z0-9-]+|plots\s+in)\b", lower):
        plot_match = re.search(r"\bplot\s+([a-z0-9-]+)\b", text, re.I)
        if plot_match and "available" not in lower:
            plot_num = plot_match.group(1)
            proj_res, proj_tr = _invoke_tool(tools_by_name, "list_projects", {})
            tool_trace.append(proj_tr)
            projects = proj_res.get("projects") or []
            intent = "QUERY_PLOT"
            if proj_res.get("error"):
                reply_lines.append(proj_res.get("message") or f"Plot lookup failed ({proj_res['error']}).")
            elif not projects:
                reply_lines.append("No authorized projects found to look up that plot.")
            else:
                matched_plot = None
                for proj in projects:
                    if proj.get("name", "").lower() in lower or len(projects) == 1:
                        res, tr = _invoke_tool(
                            tools_by_name,
                            "get_plot_details",
                            {"project_identifier": proj["id"], "plot_identifier": plot_num},
                        )
                        tool_trace.append(tr)
                        if not res.get("error"):
                            matched_plot = res.get("plot") or {}
                            break
                if matched_plot is None and len(projects) > 1:
                    for proj in projects:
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
                    reply_lines.append(
                        f"Plot **{matched_plot.get('plotNo') or plot_num}** in **{matched_plot.get('projectName') or 'your project'}** is **{matched_plot.get('status', 'UNKNOWN')}**."
                    )
                else:
                    reply_lines.append(f"Plot **{plot_num}** was not found in your authorized projects.")
        else:
            res, tr = _invoke_tool(tools_by_name, "search_available_plots", {})
            tool_trace.append(tr)
            intent = "QUERY_PLOT"
            if res.get("error"):
                reply_lines.append(res.get("message") or f"Plot search failed ({res['error']}).")
            else:
                plots = res.get("plots") or []
                reply_lines.append(
                    f"Found **{len(plots)}** available plot(s) across your authorized projects (deterministic lookup)."
                )

    # 4. Customer lookup (e.g. "customer details for Rajesh Sharma", "customer Priya")
    elif re.search(r"\bcustomers?\b", lower):
        cust_match = re.search(r"(?:customer(?:\s+details)?\s+(?:for|named|called)?\s*|about\s+)([a-zA-Z][a-zA-Z\s]{1,50})", text, re.I)
        query_name = cust_match.group(1).strip() if cust_match else ""
        res, tr = _invoke_tool(tools_by_name, "search_customers", {"query": query_name})
        tool_trace.append(tr)
        intent = "QUERY_CUSTOMER"
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Customer lookup failed ({res['error']}).")
        else:
            custs = res.get("customers") or []
            reply_lines.append(
                f"Found **{len(custs)}** matching customer record(s) in your authorized workspace (deterministic lookup)."
            )

    # 5. Collection summary
    elif re.search(r"\b(collections?|collection\s+summary|compare\s+project\s+collections)\b", lower):
        res, tr = _invoke_tool(tools_by_name, "compare_project_collections", {})
        tool_trace.append(tr)
        intent = "QUERY_PAYMENT"
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Collection query failed ({res['error']}).")
        else:
            projects = res.get("projects") or []
            reply_lines.append(
                f"Computed collection summary across **{len(projects)}** authorized project(s) (deterministic lookup)."
            )

    # 6. Project list / inventory / count
    elif re.search(r"\b(list|show|how\s+many|which|all|my)\b.*\bprojects?\b|\bplot\s+inventory\b", lower):
        res, tr = _invoke_tool(tools_by_name, "list_projects", {})
        tool_trace.append(tr)
        intent = "QUERY_PROJECT"
        if res.get("error"):
            reply_lines.append(res.get("message") or f"Project lookup failed ({res['error']}).")
        else:
            projects = res.get("projects") or []
            if not projects:
                reply_lines.append("You currently have **0** projects in your authorized workspace.")
            else:
                names = ", ".join(p.get("name", "Unnamed") for p in projects[:6])
                reply_lines.append(
                    f"You have **{len(projects)}** authorized project(s): {names}."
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
        return None

    warnings = list(collected_artifacts.get("warnings") or [])
    warnings.append(
        f"Answered via deterministic Kshetra ERP lookup because external LLM is unavailable ({llm_error_reason})."
    )
    collected_artifacts["warnings"] = warnings

    return {
        "reply": "\n".join(reply_lines),
        "intent": intent,
        "tool_trace": tool_trace,
        "action": "DETERMINISTIC_FALLBACK",
    }
