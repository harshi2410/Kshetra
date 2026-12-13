"""Persistent SQLAlchemy models for Phase 5 Autonomous Layout Generation, Revisions & Phase 6 Approval Audit."""

import uuid
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class AutonomousLayoutRun(Base):
    """Tracks a project's AI-generated layout lifecycle, source boundary binding, and approval state."""

    __tablename__ = "autonomous_layout_runs"

    id = Column(String(36), primary_key=True, default=lambda: f"lyt_{uuid.uuid4().hex[:12]}")
    workspace_id = Column(String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = Column(String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    created_by = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id = Column(String(64), nullable=True, index=True)

    source_land_plan_job_id = Column(
        String(36), ForeignKey("land_plan_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_boundary_revision = Column(Integer, nullable=True)
    boundary_fingerprint = Column(String(64), nullable=True)

    status = Column(String(40), nullable=False, default="generating", index=True)
    current_revision = Column(Integer, nullable=False, default=1)
    selected_alternative_id = Column(String(64), nullable=True)

    approved_revision = Column(Integer, nullable=True)
    approved_alternative_id = Column(String(64), nullable=True)
    approved_by = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    idempotency_key = Column(String(128), nullable=True, index=True)

    last_error_category = Column(String(64), nullable=True)
    last_error_message = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    revisions = relationship(
        "AutonomousLayoutRevision",
        cascade="all, delete-orphan",
        back_populates="layout_run",
        order_by="AutonomousLayoutRevision.revision_number.asc()",
    )


class AutonomousLayoutRevision(Base):
    """Immutable snapshot of each generated or modified layout revision (v1, v2, ...)."""

    __tablename__ = "autonomous_layout_revisions"

    id = Column(String(36), primary_key=True, default=lambda: f"lrev_{uuid.uuid4().hex[:12]}")
    layout_run_id = Column(
        String(36), ForeignKey("autonomous_layout_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    revision_number = Column(Integer, nullable=False)
    parent_revision = Column(Integer, nullable=True)
    created_by = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)

    status = Column(String(40), nullable=False, default="generated", index=True)
    user_prompt = Column(Text, nullable=True)
    change_summary = Column(Text, nullable=True)
    selected_alternative_id = Column(String(64), nullable=True)

    input_ir_json = Column(Text, nullable=False, default="{}")
    constraints_json = Column(Text, nullable=False, default="{}")
    alternatives_json = Column(Text, nullable=False, default="[]")
    validation_summary_json = Column(Text, nullable=True)
    warnings_json = Column(Text, nullable=False, default="[]")
    provenance_json = Column(Text, nullable=False, default="{}")

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    layout_run = relationship("AutonomousLayoutRun", back_populates="revisions")


class ApprovalAuditRecord(Base):
    """Immutable audit log of human approval/rejection gates across consequential operations."""

    __tablename__ = "approval_audit_records"

    id = Column(String(36), primary_key=True, default=lambda: f"aud_{uuid.uuid4().hex[:12]}")
    workspace_id = Column(String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = Column(String(36), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    operation = Column(String(40), nullable=False, index=True)
    target_id = Column(String(64), nullable=False, index=True)
    target_revision = Column(Integer, nullable=True)
    idempotency_key = Column(String(128), nullable=True, index=True)
    status = Column(String(40), nullable=False)
    details_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
