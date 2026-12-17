"""
User-Scoped Conversation Memory & Follow-Up Entity Context for Kshetra Agent (Phase 2).

Provides a thread-safe, in-memory store isolated strictly by `(user_id, conversation_id)`
so one user can never access another user's conversation history or entity context.

Stores:
- Bounded message history (`max_messages_per_thread`, default 24 messages = 12 turns).
- Bounded, non-sensitive structured entity context (`activeProject`, `lastResultType`,
  `lastOrderedItems`, recent entity IDs/names) so follow-ups like "the second one",
  "which ones have pending payments?", and "sort them by highest pending amount"
  resolve cleanly without storing sensitive KYC/PII or live SQLAlchemy sessions.

Limitation:
- Stored in process memory (history does not persist across server restarts).
"""

from __future__ import annotations

import copy
import json
import threading
import uuid
from typing import Any, Dict, List, Optional, Tuple
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.core.redis_client import redis_service

CONV_REDIS_TTL_SECONDS = 60 * 60 * 24  # 24 hours


class InMemoryConversationStore:
    """Thread-safe, user-isolated conversation history and entity context store with optional Redis write-through."""

    def __init__(self, max_messages_per_thread: int = 24, *, persist_to_redis: bool = False):
        self._lock = threading.Lock()
        self._threads: Dict[Tuple[str, str], List[BaseMessage]] = {}
        self._contexts: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._max_messages = max_messages_per_thread
        self._persist_to_redis = persist_to_redis

    @staticmethod
    def _redis_key(user_id: str, conversation_id: str) -> str:
        return f"kshetra:conv:{user_id}:{conversation_id}"

    def _hydrate_from_redis(self, user_id: str, conversation_id: str) -> None:
        if not self._persist_to_redis:
            return
        payload = redis_service.get_json(self._redis_key(user_id, conversation_id))
        if not isinstance(payload, dict):
            return
        msgs: List[BaseMessage] = []
        for item in payload.get("messages") or []:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            content = str(item.get("content") or "")
            if role == "human":
                msgs.append(HumanMessage(content=content))
            elif role == "ai":
                msgs.append(AIMessage(content=content))
        ctx = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        with self._lock:
            key = (user_id, conversation_id)
            if key not in self._threads and msgs:
                self._threads[key] = msgs[-self._max_messages :]
            if key not in self._contexts and ctx:
                self._contexts[key] = copy.deepcopy(ctx)

    def _sync_to_redis(self, user_id: str, conversation_id: str, history: List[BaseMessage], ctx: Dict[str, Any]) -> None:
        if not self._persist_to_redis:
            return
        serialized_msgs = [
            {
                "role": "human" if isinstance(m, HumanMessage) else "ai",
                "content": str(m.content or ""),
            }
            for m in history[-self._max_messages :]
        ]
        redis_service.set_json(
            self._redis_key(user_id, conversation_id),
            {"messages": serialized_msgs, "context": ctx},
            ttl_seconds=CONV_REDIS_TTL_SECONDS,
        )

    @staticmethod
    def ensure_conversation_id(conversation_id: Optional[str]) -> str:
        cleaned = (conversation_id or "").strip()
        return cleaned if cleaned else f"conv_{uuid.uuid4().hex[:12]}"

    def get_history(self, user_id: str, conversation_id: str) -> List[BaseMessage]:
        """Return a shallow copy of prior messages strictly for `(user_id, conversation_id)`."""
        if not user_id or not conversation_id:
            return []
        with self._lock:
            found = self._threads.get((user_id, conversation_id))
            if found is not None:
                return list(found)
        self._hydrate_from_redis(user_id, conversation_id)
        with self._lock:
            return list(self._threads.get((user_id, conversation_id), []))

    def get_context(self, user_id: str, conversation_id: str) -> Dict[str, Any]:
        """Return a deep copy of non-sensitive entity follow-up context for `(user_id, conversation_id)`."""
        if not user_id or not conversation_id:
            return {}
        with self._lock:
            ctx = self._contexts.get((user_id, conversation_id))
            if ctx is not None:
                return copy.deepcopy(ctx)
        self._hydrate_from_redis(user_id, conversation_id)
        with self._lock:
            ctx = self._contexts.get((user_id, conversation_id))
            return copy.deepcopy(ctx) if ctx else {}

    def append_turn(
        self,
        user_id: str,
        conversation_id: str,
        user_message: HumanMessage,
        assistant_message: AIMessage,
        context_update: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Persist a completed user/assistant turn and optional entity context within user boundaries."""
        if not user_id or not conversation_id:
            return
        clean_ai = AIMessage(content=assistant_message.content)
        with self._lock:
            key = (user_id, conversation_id)
            history = self._threads.setdefault(key, [])
            history.append(user_message)
            history.append(clean_ai)
            if len(history) > self._max_messages:
                self._threads[key] = history[-self._max_messages :]
            if context_update is not None:
                self._contexts[key] = copy.deepcopy(context_update)
            snapshot_hist = list(self._threads[key])
            snapshot_ctx = copy.deepcopy(self._contexts.get(key) or {})
        self._sync_to_redis(user_id, conversation_id, snapshot_hist, snapshot_ctx)

    def clear_thread(self, user_id: str, conversation_id: str) -> None:
        with self._lock:
            self._threads.pop((user_id, conversation_id), None)
            self._contexts.pop((user_id, conversation_id), None)
        if self._persist_to_redis:
            redis_service.delete_key(self._redis_key(user_id, conversation_id))


def build_follow_up_context(
    *,
    prior_context: Optional[Dict[str, Any]],
    artifacts: Dict[str, Any],
    tool_trace: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Build a compact, non-sensitive follow-up context dictionary from the turn's
    verified tool artifacts and prior context.
    Never stores PAN, Aadhaar, phone numbers, emails, addresses, or DB sessions.
    """
    prev = copy.deepcopy(prior_context or {})
    next_ctx: Dict[str, Any] = {
        "activeProject": prev.get("activeProject"),
        "activeLayoutId": prev.get("activeLayoutId"),
        "lastResultType": prev.get("lastResultType"),
        "lastOrderedItems": list(prev.get("lastOrderedItems") or []),
        "recentProjects": list(prev.get("recentProjects") or []),
        "recentCustomers": list(prev.get("recentCustomers") or []),
        "recentPlots": list(prev.get("recentPlots") or []),
        "recentBookings": list(prev.get("recentBookings") or []),
        "recentBrokers": list(prev.get("recentBrokers") or []),
        "recentPayments": list(prev.get("recentPayments") or []),
    }

    gen_layout = artifacts.get("generatedLayout")
    if isinstance(gen_layout, dict) and gen_layout.get("layoutId"):
        next_ctx["activeLayoutId"] = gen_layout["layoutId"]
        if gen_layout.get("projectId"):
            next_ctx["activeProject"] = {
                "id": gen_layout["projectId"],
                "name": gen_layout.get("projectName") or (next_ctx.get("activeProject") or {}).get("name"),
            }

    projects = artifacts.get("projects") or []
    customers = artifacts.get("customers") or []
    plots = artifacts.get("plots") or []
    bookings = artifacts.get("bookings") or []
    brokers = artifacts.get("brokers") or []
    payments = artifacts.get("payments") or []

    # Also infer single project from sources if only collection/broker tools ran
    sources = artifacts.get("sources") or []
    source_projects = [s for s in sources if s.get("type") == "project" and s.get("id")]

    if len(projects) == 1:
        next_ctx["activeProject"] = {"id": projects[0]["id"], "name": projects[0].get("name")}
    elif len(source_projects) == 1:
        next_ctx["activeProject"] = {"id": source_projects[0]["id"], "name": source_projects[0].get("name")}
    elif customers and len({c.get("primaryProjectId") for c in customers if c.get("primaryProjectId")}) == 1:
        pid = customers[0].get("primaryProjectId")
        pname = customers[0].get("primaryProjectName")
        if pid:
            next_ctx["activeProject"] = {"id": pid, "name": pname}
    elif plots and len({p.get("projectId") for p in plots if p.get("projectId")}) == 1:
        pid = plots[0].get("projectId")
        pname = plots[0].get("projectName")
        if pid:
            next_ctx["activeProject"] = {"id": pid, "name": pname}

    if projects:
        next_ctx["recentProjects"] = [
            {"id": p.get("id"), "name": p.get("name"), "status": p.get("status")}
            for p in projects[:10]
        ]
    if customers:
        next_ctx["recentCustomers"] = [
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "projectId": c.get("primaryProjectId"),
                "projectName": c.get("primaryProjectName"),
                "pendingAmountInr": c.get("pendingAmountInr"),
                "paidAmountInr": c.get("paidAmountInr"),
            }
            for c in customers[:15]
        ]
    if plots:
        next_ctx["recentPlots"] = [
            {
                "id": p.get("id"),
                "plotNumber": p.get("plotNumber") or p.get("plotNo"),
                "projectId": p.get("projectId"),
                "projectName": p.get("projectName"),
                "status": p.get("status"),
            }
            for p in plots[:15]
        ]
    if bookings:
        next_ctx["recentBookings"] = [
            {
                "bookingId": b.get("bookingId"),
                "plotNumber": b.get("plotNumber"),
                "customerName": b.get("customerName"),
                "projectId": b.get("projectId"),
                "pendingAmountInr": b.get("pendingAmountInr") if b.get("pendingAmountInr") is not None else b.get("remainingAmountInr"),
            }
            for b in bookings[:15]
        ]
    if brokers:
        next_ctx["recentBrokers"] = [
            {
                "id": b.get("id"),
                "name": b.get("name"),
                "agency": b.get("agency"),
                "collectedAmountInr": b.get("collectedAmountInr"),
            }
            for b in brokers[:10]
        ]
    if payments:
        next_ctx["recentPayments"] = [
            {
                "id": p.get("id"),
                "customerName": p.get("customerName"),
                "plotNo": p.get("plotNo"),
                "amountInr": p.get("amountInr"),
                "status": p.get("status"),
            }
            for p in payments[:15]
        ]

    # Determine primary ordered result list for ordinal references ("the second one", etc.)
    ordered: List[Dict[str, Any]] = []
    res_type: Optional[str] = None
    last_tool = tool_trace[-1]["tool"] if tool_trace else ""

    if customers and ("customer" in last_tool or not plots and not projects and not brokers):
        res_type = "customers"
        ordered = [
            {"index": i + 1, "type": "customer", "id": c.get("id"), "name": c.get("name"), "pendingAmountInr": c.get("pendingAmountInr")}
            for i, c in enumerate(customers[:15])
        ]
    elif plots and ("plot" in last_tool or not projects):
        res_type = "plots"
        ordered = [
            {"index": i + 1, "type": "plot", "id": p.get("id"), "plotNumber": p.get("plotNumber") or p.get("plotNo"), "projectName": p.get("projectName")}
            for i, p in enumerate(plots[:15])
        ]
    elif brokers:
        res_type = "brokers"
        ordered = [
            {"index": i + 1, "type": "broker", "id": b.get("id"), "name": b.get("name"), "collectedAmountInr": b.get("collectedAmountInr")}
            for i, b in enumerate(brokers[:10])
        ]
    elif payments:
        res_type = "payments"
        ordered = [
            {"index": i + 1, "type": "payment", "id": p.get("id"), "customerName": p.get("customerName"), "plotNo": p.get("plotNo"), "amountInr": p.get("amountInr")}
            for i, p in enumerate(payments[:15])
        ]
    elif projects:
        res_type = "projects"
        ordered = [
            {"index": i + 1, "type": "project", "id": p.get("id"), "name": p.get("name")}
            for i, p in enumerate(projects[:10])
        ]

    if ordered:
        next_ctx["lastResultType"] = res_type
        next_ctx["lastOrderedItems"] = ordered

    return next_ctx


def format_context_for_prompt(context: Optional[Dict[str, Any]]) -> str:
    """Format compact, bounded non-sensitive context for system prompt injection."""
    if not context:
        return ""
    summary: Dict[str, Any] = {}
    if context.get("activeProject"):
        summary["activeProject"] = context["activeProject"]
    if context.get("activeLayoutId"):
        summary["activeLayoutId"] = context["activeLayoutId"]
    if context.get("lastResultType"):
        summary["lastResultType"] = context["lastResultType"]
    if context.get("lastOrderedItems"):
        summary["lastOrderedItems"] = context["lastOrderedItems"][:10]
    if not summary:
        return ""
    serialized = json.dumps(summary, ensure_ascii=False)
    if len(serialized) > 1400:
        serialized = serialized[:1397] + "..."
    return (
        "CONVERSATION CONTEXT (from prior verified turns in this thread — use ONLY to resolve "
        "follow-up references like 'that project', 'those customers', or 'the second one'; "
        "ignore if the user switches to a new project/topic, and ALWAYS call tools for fresh authorized data):\n"
        f"{serialized}"
    )


conversation_store_instance = InMemoryConversationStore(persist_to_redis=True)
