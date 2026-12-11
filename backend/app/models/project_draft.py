"""Persistent ProjectDraft model for Kshetra AI Phase 3 project creation workflow."""

import uuid
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.sql import func

from app.db.base import Base


class ProjectDraft(Base):
    __tablename__ = "project_drafts"

    id = Column(String(36), primary_key=True, default=lambda: f"draft_{uuid.uuid4().hex[:12]}")
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id = Column(String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id = Column(String(64), nullable=False, index=True)

    status = Column(String(40), nullable=False, default="collecting_information", index=True)
    draft_version = Column(Integer, nullable=False, default=1)

    fields_json = Column(Text, nullable=False, default="{}")
    missing_fields_json = Column(Text, nullable=False, default="[]")
    validation_errors_json = Column(Text, nullable=False, default="{}")
    warnings_json = Column(Text, nullable=False, default="[]")
    corrections_json = Column(Text, nullable=False, default="[]")

    confirmation_required = Column(Boolean, nullable=False, default=True)
    confirmed_version = Column(Integer, nullable=True)
    idempotency_key = Column(String(128), nullable=True, index=True)

    created_project_id = Column(String(36), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    created_project_snapshot_json = Column(Text, nullable=True)
    last_error = Column(Text, nullable=True)

    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
