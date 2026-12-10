"""
Typed LangGraph AgentState and Trusted Auth Context for Kshetra Intelligence Agent.

Design invariants:
- `messages` uses LangGraph's `add_messages` reducer so nodes return incremental messages
  instead of manually overwriting conversation history.
- `auth_context` holds verified caller identity (user_id, email, role, permissions)
  supplied exclusively by the backend authentication layer—never editable by user prompts
  or LLM tool arguments.
- Database sessions (`sqlalchemy.orm.Session`) are NEVER stored in AgentState so state remains
  serializable for future PostgreSQL checkpointing (Phase 2 / Phase 6).
"""

from typing import Annotated, Any, Dict, List, Optional
from typing_extensions import TypedDict
from pydantic import BaseModel, Field
from langgraph.graph.message import add_messages
from langchain_core.messages import AnyMessage


class TrustedAuthContext(BaseModel):
    """Server-verified caller identity injected outside LLM control."""

    user_id: str = Field(..., min_length=1)
    email: Optional[str] = None
    role: str = Field(default="viewer")
    permissions: List[str] = Field(default_factory=list)


class AgentState(TypedDict):
    """Shared state passed between LangGraph nodes during an agent run."""

    messages: Annotated[List[AnyMessage], add_messages]
    conversation_id: str
    auth_context: Dict[str, Any]
    turn_count: int
    max_iterations: int
    tool_results: List[Dict[str, Any]]
    error: Optional[str]
