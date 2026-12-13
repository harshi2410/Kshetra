"""Persistent SQLAlchemy models for Phase 4 Land-Plan Upload, OCR, Geometry Validation, and Resumable Jobs."""

import uuid
from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class LandPlanUpload(Base):
    __tablename__ = "land_plan_uploads"

    id = Column(String(36), primary_key=True, default=lambda: f"plan_{uuid.uuid4().hex[:12]}")
    workspace_id = Column(String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    uploaded_by = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = Column(String(36), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True)
    conversation_id = Column(String(64), nullable=True, index=True)

    original_filename = Column(String(255), nullable=False)
    storage_rel_path = Column(String(500), nullable=False)
    file_extension = Column(String(16), nullable=False)
    mime_type = Column(String(100), nullable=False)
    detected_format = Column(String(32), nullable=False)
    file_size_bytes = Column(BigInteger, nullable=False)
    sha256_hash = Column(String(64), nullable=False, index=True)
    page_count = Column(Integer, nullable=False, default=1)
    image_width = Column(Integer, nullable=True)
    image_height = Column(Integer, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    jobs = relationship("LandPlanJob", cascade="all, delete-orphan", back_populates="upload")


class LandPlanJob(Base):
    __tablename__ = "land_plan_jobs"

    id = Column(String(36), primary_key=True, default=lambda: f"lpjob_{uuid.uuid4().hex[:12]}")
    upload_id = Column(String(36), ForeignKey("land_plan_uploads.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id = Column(String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    created_by = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = Column(String(36), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True)
    conversation_id = Column(String(64), nullable=True, index=True)

    status = Column(String(40), nullable=False, default="uploaded", index=True)
    current_stage = Column(String(40), nullable=False, default="uploaded")
    last_completed_stage = Column(String(40), nullable=True)
    completed_stages_json = Column(Text, nullable=False, default="[]")
    progress_percentage = Column(Integer, nullable=False, default=0)
    retry_count = Column(Integer, nullable=False, default=0)
    revision = Column(Integer, nullable=False, default=1)

    extraction_result_json = Column(Text, nullable=True)
    metadata_json = Column(Text, nullable=True)
    geometry_json = Column(Text, nullable=True)
    validation_json = Column(Text, nullable=True)
    corrections_json = Column(Text, nullable=False, default="[]")

    error_category = Column(String(64), nullable=True)
    error_message = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    upload = relationship("LandPlanUpload", back_populates="jobs")
