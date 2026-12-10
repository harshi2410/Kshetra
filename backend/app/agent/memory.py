"""
User-Scoped Conversation Memory for Kshetra Intelligence Agent (Phase 1).

Provides an in-memory conversation store isolated by `(user_id, conversation_id)` so
one user can never access another user's conversation history.

Limitation (Phase 1):
- Stored in process memory; history does not persist across server restarts.
- Designed with a clean store interface so Phase 2/6 can swap in PostgreSQL-backed
  LangGraph checkpoints without changing the graph or endpoint contract.
"""

import threading
import uuid
from typing import Dict, List, Optional, Tuple
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage


class InMemoryConversationStore:
    """Thread-safe, user-isolated conversation history store."""

    def __init__(self, max_messages_per_thread: int = 24):
        self._lock = threading.Lock()
        self._threads: Dict[Tuple[str, str], List[BaseMessage]] = {}
        self._max_messages = max_messages_per_thread

    @staticmethod
    def ensure_conversation_id(conversation_id: Optional[str]) -> str:
        cleaned = (conversation_id or "").strip()
        return cleaned if cleaned else f"conv_{uuid.uuid4().hex[:12]}"

    def get_history(self, user_id: str, conversation_id: str) -> List[BaseMessage]:
        """Return a shallow copy of prior messages strictly for `(user_id, conversation_id)`."""
        if not user_id or not conversation_id:
            return []
        with self._lock:
            return list(self._threads.get((user_id, conversation_id), []))

    def append_turn(
        self,
        user_id: str,
        conversation_id: str,
        user_message: HumanMessage,
        assistant_message: AIMessage,
    ) -> None:
        """Persist a completed user/assistant turn within user boundaries."""
        if not user_id or not conversation_id:
            return
        # Ensure persisted AIMessage carries clean text without dangling tool_calls
        clean_ai = AIMessage(content=assistant_message.content)
        with self._lock:
            key = (user_id, conversation_id)
            history = self._threads.setdefault(key, [])
            history.append(user_message)
            history.append(clean_ai)
            if len(history) > self._max_messages:
                self._threads[key] = history[-self._max_messages :]

    def clear_thread(self, user_id: str, conversation_id: str) -> None:
        with self._lock:
            self._threads.pop((user_id, conversation_id), None)


conversation_store_instance = InMemoryConversationStore()
