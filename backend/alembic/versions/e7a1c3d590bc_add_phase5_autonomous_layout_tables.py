"""add phase5 autonomous_layout_runs, autonomous_layout_revisions, and approval_audit_records

Revision ID: e7a1c3d590bc
Revises: c4d8e2f910ab
Create Date: 2026-12-13 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e7a1c3d590bc"
down_revision: Union[str, Sequence[str], None] = "c4d8e2f910ab"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create Phase 5 & Phase 6 persistent tables without altering existing records."""
    op.create_table(
        "autonomous_layout_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=64), nullable=True),
        sa.Column("source_land_plan_job_id", sa.String(length=36), nullable=True),
        sa.Column("source_boundary_revision", sa.Integer(), nullable=True),
        sa.Column("boundary_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("current_revision", sa.Integer(), nullable=False),
        sa.Column("selected_alternative_id", sa.String(length=64), nullable=True),
        sa.Column("approved_revision", sa.Integer(), nullable=True),
        sa.Column("approved_alternative_id", sa.String(length=64), nullable=True),
        sa.Column("approved_by", sa.String(length=36), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("last_error_category", sa.String(length=64), nullable=True),
        sa.Column("last_error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["approved_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_land_plan_job_id"], ["land_plan_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_autonomous_layout_runs_conversation_id"), "autonomous_layout_runs", ["conversation_id"], unique=False)
    op.create_index(op.f("ix_autonomous_layout_runs_created_by"), "autonomous_layout_runs", ["created_by"], unique=False)
    op.create_index(op.f("ix_autonomous_layout_runs_idempotency_key"), "autonomous_layout_runs", ["idempotency_key"], unique=False)
    op.create_index(op.f("ix_autonomous_layout_runs_project_id"), "autonomous_layout_runs", ["project_id"], unique=False)
    op.create_index(op.f("ix_autonomous_layout_runs_source_land_plan_job_id"), "autonomous_layout_runs", ["source_land_plan_job_id"], unique=False)
    op.create_index(op.f("ix_autonomous_layout_runs_status"), "autonomous_layout_runs", ["status"], unique=False)
    op.create_index(op.f("ix_autonomous_layout_runs_workspace_id"), "autonomous_layout_runs", ["workspace_id"], unique=False)

    op.create_table(
        "autonomous_layout_revisions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("layout_run_id", sa.String(length=36), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("parent_revision", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("user_prompt", sa.Text(), nullable=True),
        sa.Column("change_summary", sa.Text(), nullable=True),
        sa.Column("selected_alternative_id", sa.String(length=64), nullable=True),
        sa.Column("input_ir_json", sa.Text(), nullable=False),
        sa.Column("constraints_json", sa.Text(), nullable=False),
        sa.Column("alternatives_json", sa.Text(), nullable=False),
        sa.Column("validation_summary_json", sa.Text(), nullable=True),
        sa.Column("warnings_json", sa.Text(), nullable=False),
        sa.Column("provenance_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["layout_run_id"], ["autonomous_layout_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_autonomous_layout_revisions_layout_run_id"), "autonomous_layout_revisions", ["layout_run_id"], unique=False)
    op.create_index(op.f("ix_autonomous_layout_revisions_status"), "autonomous_layout_revisions", ["status"], unique=False)

    op.create_table(
        "approval_audit_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=True),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("operation", sa.String(length=40), nullable=False),
        sa.Column("target_id", sa.String(length=64), nullable=False),
        sa.Column("target_revision", sa.Integer(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("details_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_approval_audit_records_idempotency_key"), "approval_audit_records", ["idempotency_key"], unique=False)
    op.create_index(op.f("ix_approval_audit_records_operation"), "approval_audit_records", ["operation"], unique=False)
    op.create_index(op.f("ix_approval_audit_records_project_id"), "approval_audit_records", ["project_id"], unique=False)
    op.create_index(op.f("ix_approval_audit_records_target_id"), "approval_audit_records", ["target_id"], unique=False)
    op.create_index(op.f("ix_approval_audit_records_user_id"), "approval_audit_records", ["user_id"], unique=False)
    op.create_index(op.f("ix_approval_audit_records_workspace_id"), "approval_audit_records", ["workspace_id"], unique=False)


def downgrade() -> None:
    """Drop Phase 5 & Phase 6 autonomous layout and audit tables."""
    op.drop_index(op.f("ix_approval_audit_records_workspace_id"), table_name="approval_audit_records")
    op.drop_index(op.f("ix_approval_audit_records_user_id"), table_name="approval_audit_records")
    op.drop_index(op.f("ix_approval_audit_records_target_id"), table_name="approval_audit_records")
    op.drop_index(op.f("ix_approval_audit_records_project_id"), table_name="approval_audit_records")
    op.drop_index(op.f("ix_approval_audit_records_operation"), table_name="approval_audit_records")
    op.drop_index(op.f("ix_approval_audit_records_idempotency_key"), table_name="approval_audit_records")
    op.drop_table("approval_audit_records")

    op.drop_index(op.f("ix_autonomous_layout_revisions_status"), table_name="autonomous_layout_revisions")
    op.drop_index(op.f("ix_autonomous_layout_revisions_layout_run_id"), table_name="autonomous_layout_revisions")
    op.drop_table("autonomous_layout_revisions")

    op.drop_index(op.f("ix_autonomous_layout_runs_workspace_id"), table_name="autonomous_layout_runs")
    op.drop_index(op.f("ix_autonomous_layout_runs_status"), table_name="autonomous_layout_runs")
    op.drop_index(op.f("ix_autonomous_layout_runs_source_land_plan_job_id"), table_name="autonomous_layout_runs")
    op.drop_index(op.f("ix_autonomous_layout_runs_project_id"), table_name="autonomous_layout_runs")
    op.drop_index(op.f("ix_autonomous_layout_runs_idempotency_key"), table_name="autonomous_layout_runs")
    op.drop_index(op.f("ix_autonomous_layout_runs_created_by"), table_name="autonomous_layout_runs")
    op.drop_index(op.f("ix_autonomous_layout_runs_conversation_id"), table_name="autonomous_layout_runs")
    op.drop_table("autonomous_layout_runs")
