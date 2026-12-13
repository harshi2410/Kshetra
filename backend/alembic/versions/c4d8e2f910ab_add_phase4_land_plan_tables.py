"""add phase4 land_plan_uploads and land_plan_jobs tables

Revision ID: c4d8e2f910ab
Revises: 9b3e4f21a105
Create Date: 2026-12-13 13:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c4d8e2f910ab"
down_revision: Union[str, Sequence[str], None] = "9b3e4f21a105"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create land_plan_uploads and land_plan_jobs tables for Phase 4 Land & Boundary Intelligence."""
    op.create_table(
        "land_plan_uploads",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("uploaded_by", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=True),
        sa.Column("conversation_id", sa.String(length=64), nullable=True),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("storage_rel_path", sa.String(length=500), nullable=False),
        sa.Column("file_extension", sa.String(length=16), nullable=False),
        sa.Column("mime_type", sa.String(length=100), nullable=False),
        sa.Column("detected_format", sa.String(length=32), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256_hash", sa.String(length=64), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("image_width", sa.Integer(), nullable=True),
        sa.Column("image_height", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_land_plan_uploads_conversation_id"), "land_plan_uploads", ["conversation_id"], unique=False)
    op.create_index(op.f("ix_land_plan_uploads_project_id"), "land_plan_uploads", ["project_id"], unique=False)
    op.create_index(op.f("ix_land_plan_uploads_sha256_hash"), "land_plan_uploads", ["sha256_hash"], unique=False)
    op.create_index(op.f("ix_land_plan_uploads_uploaded_by"), "land_plan_uploads", ["uploaded_by"], unique=False)
    op.create_index(op.f("ix_land_plan_uploads_workspace_id"), "land_plan_uploads", ["workspace_id"], unique=False)

    op.create_table(
        "land_plan_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("upload_id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=True),
        sa.Column("conversation_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("current_stage", sa.String(length=40), nullable=False),
        sa.Column("last_completed_stage", sa.String(length=40), nullable=True),
        sa.Column("completed_stages_json", sa.Text(), nullable=False),
        sa.Column("progress_percentage", sa.Integer(), nullable=False),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("extraction_result_json", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.Column("geometry_json", sa.Text(), nullable=True),
        sa.Column("validation_json", sa.Text(), nullable=True),
        sa.Column("corrections_json", sa.Text(), nullable=False),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["upload_id"], ["land_plan_uploads.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_land_plan_jobs_conversation_id"), "land_plan_jobs", ["conversation_id"], unique=False)
    op.create_index(op.f("ix_land_plan_jobs_created_by"), "land_plan_jobs", ["created_by"], unique=False)
    op.create_index(op.f("ix_land_plan_jobs_project_id"), "land_plan_jobs", ["project_id"], unique=False)
    op.create_index(op.f("ix_land_plan_jobs_status"), "land_plan_jobs", ["status"], unique=False)
    op.create_index(op.f("ix_land_plan_jobs_upload_id"), "land_plan_jobs", ["upload_id"], unique=False)
    op.create_index(op.f("ix_land_plan_jobs_workspace_id"), "land_plan_jobs", ["workspace_id"], unique=False)


def downgrade() -> None:
    """Drop Phase 4 land_plan_jobs and land_plan_uploads tables."""
    op.drop_index(op.f("ix_land_plan_jobs_workspace_id"), table_name="land_plan_jobs")
    op.drop_index(op.f("ix_land_plan_jobs_upload_id"), table_name="land_plan_jobs")
    op.drop_index(op.f("ix_land_plan_jobs_status"), table_name="land_plan_jobs")
    op.drop_index(op.f("ix_land_plan_jobs_project_id"), table_name="land_plan_jobs")
    op.drop_index(op.f("ix_land_plan_jobs_created_by"), table_name="land_plan_jobs")
    op.drop_index(op.f("ix_land_plan_jobs_conversation_id"), table_name="land_plan_jobs")
    op.drop_table("land_plan_jobs")

    op.drop_index(op.f("ix_land_plan_uploads_workspace_id"), table_name="land_plan_uploads")
    op.drop_index(op.f("ix_land_plan_uploads_uploaded_by"), table_name="land_plan_uploads")
    op.drop_index(op.f("ix_land_plan_uploads_sha256_hash"), table_name="land_plan_uploads")
    op.drop_index(op.f("ix_land_plan_uploads_project_id"), table_name="land_plan_uploads")
    op.drop_index(op.f("ix_land_plan_uploads_conversation_id"), table_name="land_plan_uploads")
    op.drop_table("land_plan_uploads")
