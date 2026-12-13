"""
Secure Land-Plan File Upload & Storage Service (Phase 4).

Security guarantees:
- Validates file extension, MIME type, AND actual magic-byte file signature.
- Prevents path traversal and generates server-side file/storage identifiers.
- Rejects empty (0-byte), oversized, encrypted/corrupted PDFs, excessive page counts,
  and out-of-bounds image dimensions.
- Stores files outside publicly served static directories under workspace-scoped paths.
- Never returns absolute filesystem paths in public DTOs or LLM contexts.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple
import cv2
import numpy as np
from fastapi import HTTPException, UploadFile, status

try:
    import pymupdf as fitz
    HAS_PYMUPDF = True
except ImportError:
    try:
        import fitz
        HAS_PYMUPDF = True
    except ImportError:
        HAS_PYMUPDF = False

logger = logging.getLogger(__name__)

BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent
LAND_PLAN_STORAGE_ROOT = BACKEND_ROOT / "storage" / "land_plans"

MAX_LAND_PLAN_SIZE_BYTES = int(os.getenv("MAX_LAND_PLAN_SIZE_BYTES", str(25 * 1024 * 1024)))
MAX_LAND_PLAN_PDF_PAGES = int(os.getenv("MAX_LAND_PLAN_PDF_PAGES", "25"))
MIN_IMAGE_DIMENSION_PX = 16
MAX_IMAGE_DIMENSION_PX = int(os.getenv("MAX_LAND_PLAN_IMAGE_DIM", "12000"))

ALLOWED_LAND_PLAN_EXTENSIONS: Set[str] = {".pdf", ".png", ".jpg", ".jpeg", ".tiff", ".tif"}
ALLOWED_LAND_PLAN_MIMES: Dict[str, Set[str]] = {
    ".pdf": {"application/pdf", "application/x-pdf", "application/octet-stream"},
    ".png": {"image/png", "application/octet-stream"},
    ".jpg": {"image/jpeg", "image/jpg", "application/octet-stream"},
    ".jpeg": {"image/jpeg", "image/jpg", "application/octet-stream"},
    ".tiff": {"image/tiff", "image/tif", "application/octet-stream"},
    ".tif": {"image/tiff", "image/tif", "application/octet-stream"},
}


def sanitize_display_filename(raw_filename: str) -> str:
    """Reject traversal indicators and return a clean safe basename for display."""
    if not raw_filename or "\x00" in raw_filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename.",
        )
    # Reject explicit path traversal attempts in client filename
    normalized = raw_filename.replace("\\", "/")
    if ".." in normalized.split("/") or normalized.startswith("/") or ":" in raw_filename[:3]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename: path traversal characters are not permitted.",
        )
    base = os.path.basename(normalized).strip()
    if not base:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Filename cannot be empty.")
    safe = re.sub(r"[^a-zA-Z0-9._-]", "_", base)
    return safe[:180] or "land_plan"


def detect_magic_format(header: bytes) -> Optional[str]:
    """Identify true file format from binary signature bytes."""
    if not header:
        return None
    if b"%PDF-" in header[:1024]:
        return "PDF"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if header.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if header.startswith(b"II*\x00") or header.startswith(b"MM\x00*"):
        return "TIFF"
    return None


def expected_format_for_extension(ext: str) -> str:
    ext = ext.lower()
    if ext == ".pdf":
        return "PDF"
    if ext == ".png":
        return "PNG"
    if ext in {".jpg", ".jpeg"}:
        return "JPEG"
    if ext in {".tiff", ".tif"}:
        return "TIFF"
    return "UNKNOWN"


def validate_and_store_land_plan(
    *,
    workspace_id: str,
    upload_file: UploadFile,
    max_size_bytes: Optional[int] = None,
    max_pdf_pages: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Validate an uploaded land-plan file (extension, MIME, magic bytes, size,
    PDF page count / encryption, image dimensions) and persist it securely under
    workspace-scoped private storage.
    """
    effective_max_size = MAX_LAND_PLAN_SIZE_BYTES if max_size_bytes is None else max_size_bytes
    effective_max_pages = MAX_LAND_PLAN_PDF_PAGES if max_pdf_pages is None else max_pdf_pages
    if not workspace_id or not re.match(r"^[a-zA-Z0-9_-]{4,64}$", workspace_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid workspace identifier.",
        )

    raw_name = upload_file.filename or ""
    safe_name = sanitize_display_filename(raw_name)
    ext = os.path.splitext(safe_name)[1].lower()
    if ext not in ALLOWED_LAND_PLAN_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unsupported file extension '{ext or '(none)'}'. "
                "Supported land-plan formats: PDF, PNG, JPG, JPEG, TIFF."
            ),
        )

    mime_type = (upload_file.content_type or "application/octet-stream").split(";")[0].strip().lower()
    allowed_mimes = ALLOWED_LAND_PLAN_MIMES.get(ext, set())
    if mime_type and mime_type not in allowed_mimes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"MIME type '{mime_type}' does not match expected type for '{ext}'.",
        )

    upload_id = f"plan_{uuid.uuid4().hex[:12]}"
    dest_dir = (LAND_PLAN_STORAGE_ROOT / workspace_id / upload_id).resolve()
    storage_root_resolved = LAND_PLAN_STORAGE_ROOT.resolve()
    if not dest_dir.is_relative_to(storage_root_resolved):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid storage path.")

    dest_dir.mkdir(parents=True, exist_ok=True)
    server_filename = f"original{ext}"
    dest_path = (dest_dir / server_filename).resolve()

    hasher = hashlib.sha256()
    total_bytes = 0
    first_chunk = b""

    try:
        with dest_path.open("wb") as out_f:
            while chunk := upload_file.file.read(64 * 1024):
                if not first_chunk:
                    first_chunk = chunk[:2048]
                total_bytes += len(chunk)
                if total_bytes > effective_max_size:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"File exceeds maximum allowed size of {effective_max_size // (1024 * 1024) or 1} MB.",
                    )
                hasher.update(chunk)
                out_f.write(chunk)

        if total_bytes == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded file is empty (0 bytes).",
            )

        detected_fmt = detect_magic_format(first_chunk)
        expected_fmt = expected_format_for_extension(ext)
        if not detected_fmt or detected_fmt != expected_fmt:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"File content signature ({detected_fmt or 'unknown'}) does not match "
                    f"declared format '{expected_fmt}'."
                ),
            )

        page_count = 1
        img_width: Optional[int] = None
        img_height: Optional[int] = None

        if detected_fmt == "PDF":
            if not HAS_PYMUPDF:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="PDF processing library (PyMuPDF) is unavailable on the server.",
                )
            try:
                doc = fitz.open(str(dest_path))
                try:
                    if getattr(doc, "is_encrypted", False) or getattr(doc, "needs_pass", False):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Password-protected or encrypted PDFs are not supported. Upload an unlocked PDF.",
                        )
                    page_count = len(doc)
                    if page_count < 1:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Uploaded PDF contains 0 pages.",
                        )
                    if page_count > effective_max_pages:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"PDF has {page_count} pages, exceeding the limit of {effective_max_pages} pages.",
                        )
                    first_rect = doc[0].rect
                    img_width = int(round(float(first_rect.width)))
                    img_height = int(round(float(first_rect.height)))
                finally:
                    doc.close()
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Malformed or unreadable PDF file: {str(exc)}",
                ) from exc
        else:
            raw_bytes = dest_path.read_bytes()
            arr = np.frombuffer(raw_bytes, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
            if img is None or img.size == 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Malformed or unreadable image file.",
                )
            img_height, img_width = int(img.shape[0]), int(img.shape[1])
            if (
                img_width < MIN_IMAGE_DIMENSION_PX
                or img_height < MIN_IMAGE_DIMENSION_PX
                or img_width > MAX_IMAGE_DIMENSION_PX
                or img_height > MAX_IMAGE_DIMENSION_PX
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Image dimensions ({img_width}x{img_height} px) must be between "
                        f"{MIN_IMAGE_DIMENSION_PX}px and {MAX_IMAGE_DIMENSION_PX}px."
                    ),
                )

        storage_rel_path = f"{workspace_id}/{upload_id}/{server_filename}"
        effective_mime = (
            "application/pdf"
            if detected_fmt == "PDF"
            else f"image/{detected_fmt.lower()}"
        )

        return {
            "upload_id": upload_id,
            "original_filename": safe_name,
            "storage_rel_path": storage_rel_path,
            "file_extension": ext,
            "mime_type": effective_mime,
            "detected_format": detected_fmt,
            "file_size_bytes": total_bytes,
            "sha256_hash": hasher.hexdigest(),
            "page_count": page_count,
            "image_width": img_width,
            "image_height": img_height,
        }
    except Exception:
        # Clean up directory on any validation or write failure
        try:
            if dest_path.exists():
                dest_path.unlink()
            if dest_dir.exists():
                dest_dir.rmdir()
        except Exception:
            pass
        raise


def resolve_safe_land_plan_path(storage_rel_path: str) -> Path:
    """Resolve stored relative path strictly inside LAND_PLAN_STORAGE_ROOT."""
    root = LAND_PLAN_STORAGE_ROOT.resolve()
    candidate = (root / storage_rel_path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("Path traversal blocked while resolving stored land plan.")
    if not candidate.exists() or not candidate.is_file():
        raise FileNotFoundError("Stored land-plan file is missing.")
    return candidate
