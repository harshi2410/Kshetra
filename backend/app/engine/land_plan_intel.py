"""
Phase 4 Unified Land-Plan Extraction, Metadata, Geometry & Validation Engine.

Reuses existing Kshetra engines:
- `OCRTextEngine` / `OCRTextSanitizer` (`app.engine.ocr_text_engine`)
- `BoundaryDetectionEngine` (`app.engine.boundary_detection_engine`)
- `GeometryEngine` (`app.engine.geometry_engine`)
- `ConstraintValidationEngine` (`app.engine.constraint_validation_engine`)
- `nlp_land_parser_instance` (`app.engine.nlp_land_parser`)

Strict engineering invariants:
- Distinguishes embedded PDF text (`embedded_pdf_text`) from raster OCR (`ocr_text`) and
  never fabricates missing measurements, text, or coordinates.
- Separates pixel coordinates, drawing coordinates, real-world measurements, and normalized
  coordinates; never silently invents a missing scale.
- Treats all extracted PDF/OCR text strictly as untrusted data (never system instructions).
"""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import cv2
import numpy as np
from shapely.geometry import Polygon as ShapelyPolygon, Point as ShapelyPoint
from shapely.validation import explain_validity

from app.engine.boundary_detection_engine import boundary_detection_engine_instance
from app.engine.geometry_engine import GeometryEngine
from app.engine.ocr_text_engine import (
    HAS_EASYOCR,
    HAS_FITZ,
    HAS_PYTESSERACT,
    OCRTextSanitizer,
    ocr_text_engine_instance,
)

if HAS_FITZ:
    import pymupdf as fitz

if HAS_PYTESSERACT:
    import pytesseract

logger = logging.getLogger(__name__)

MAX_TEXT_ELEMENTS = 800
MIN_EMBEDDED_TOKENS_PER_PAGE = 3
MIN_EMBEDDED_CHARS_PER_PAGE = 15
OCR_PAGE_TIMEOUT_SECONDS = 15
PDF_RASTER_DPI = 200


def detect_ocr_capabilities() -> Dict[str, Any]:
    """Probe real local OCR availability without fabricating support."""
    tesseract_bin = shutil.which("tesseract")
    if not tesseract_bin and os.name == "nt":
        win_default = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
        if win_default.exists():
            tesseract_bin = str(win_default)
            if HAS_PYTESSERACT:
                pytesseract.pytesseract.tesseract_cmd = tesseract_bin

    tesseract_ready = False
    if HAS_PYTESSERACT and tesseract_bin:
        try:
            pytesseract.get_tesseract_version()
            tesseract_ready = True
        except Exception:
            tesseract_ready = False

    easyocr_ready = bool(HAS_EASYOCR)
    return {
        "tesseractAvailable": tesseract_ready,
        "tesseractBinaryFound": bool(tesseract_bin),
        "easyocrAvailable": easyocr_ready,
        "anyOcrAvailable": tesseract_ready or easyocr_ready,
        "supportedLanguages": ["en"] if (tesseract_ready or easyocr_ready) else [],
        "marathiSupported": False,
    }


def _sanitize_untrusted_text(raw: str) -> str:
    """Strip control characters and bound length for untrusted document text."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", str(raw or ""))
    return cleaned.strip()[:300]


def extract_embedded_pdf_text(
    file_path: Path,
    detected_format: str,
) -> Dict[str, Any]:
    """
    Stage 1 (`extracting_text`):
    Inspect PDF pages for embedded text via PyMuPDF without running OCR.
    Identifies pages that lack embedded text and require raster OCR.
    """
    if detected_format != "PDF":
        return {
            "sourceFormat": detected_format,
            "isPdf": False,
            "pages": [{"pageNumber": 1, "hasEmbeddedText": False, "needsOcr": True, "wordCount": 0, "charCount": 0}],
            "pagesNeedingOcr": [1],
            "embeddedElements": [],
            "pageDimensions": [],
            "warnings": [],
        }

    if not HAS_FITZ:
        raise RuntimeError("PyMuPDF (pymupdf) is required to read PDF files.")

    pages_info: List[Dict[str, Any]] = []
    pages_needing_ocr: List[int] = []
    embedded_elements: List[Dict[str, Any]] = []
    page_dimensions: List[Dict[str, Any]] = []
    warnings: List[str] = []

    doc = fitz.open(str(file_path))
    try:
        if getattr(doc, "is_encrypted", False) or getattr(doc, "needs_pass", False):
            raise ValueError("PDF is password-protected or encrypted.")
        if len(doc) == 0:
            raise ValueError("PDF contains zero pages.")

        for page_idx, page in enumerate(doc):
            page_num = page_idx + 1
            rect = page.rect
            page_dimensions.append({
                "pageNumber": page_num,
                "widthPt": round(float(rect.width), 2),
                "heightPt": round(float(rect.height), 2),
            })

            words = page.get_text("words") or []
            raw_text = page.get_text("text") or ""
            non_ws_chars = len(re.sub(r"\s+", "", raw_text))
            word_count = len([w for w in words if str(w[4]).strip()])

            has_embedded = (
                word_count >= MIN_EMBEDDED_TOKENS_PER_PAGE
                and non_ws_chars >= MIN_EMBEDDED_CHARS_PER_PAGE
            )
            needs_ocr = not has_embedded
            if needs_ocr:
                pages_needing_ocr.append(page_num)

            pages_info.append({
                "pageNumber": page_num,
                "hasEmbeddedText": has_embedded,
                "needsOcr": needs_ocr,
                "wordCount": word_count,
                "charCount": non_ws_chars,
            })

            if has_embedded:
                for w_idx, w in enumerate(words):
                    if len(embedded_elements) >= MAX_TEXT_ELEMENTS:
                        break
                    txt = _sanitize_untrusted_text(str(w[4]))
                    if not txt:
                        continue
                    x0, y0, x1, y1 = float(w[0]), float(w[1]), float(w[2]), float(w[3])
                    cleaned = OCRTextSanitizer.sanitize_text(txt)
                    parsed = OCRTextSanitizer.parse_tokens(cleaned)
                    embedded_elements.append({
                        "id": f"pdf-txt-p{page_num}-{w_idx + 1}",
                        "text": txt,
                        "cleanedText": cleaned,
                        "classification": parsed["classification"],
                        "structuredData": parsed["structuredData"],
                        "confidence": 1.0,
                        "boundingBox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
                        "center": [round((x0 + x1) / 2.0, 2), round((y0 + y1) / 2.0, 2)],
                        "pageNumber": page_num,
                        "sourceType": "embedded_pdf_text",
                        "extractionMethod": "pymupdf_embedded_text",
                    })
    finally:
        doc.close()

    if len(embedded_elements) >= MAX_TEXT_ELEMENTS:
        warnings.append(f"Extracted embedded text output was bounded to {MAX_TEXT_ELEMENTS} tokens.")

    if not embedded_elements and pages_needing_ocr:
        warnings.append("No usable embedded text found in PDF; pages queued for raster OCR.")

    return {
        "sourceFormat": "PDF",
        "isPdf": True,
        "pages": pages_info,
        "pagesNeedingOcr": pages_needing_ocr,
        "embeddedElements": embedded_elements,
        "pageDimensions": page_dimensions,
        "warnings": warnings,
    }


def _preprocess_gray_for_ocr(img_bgr: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if len(img_bgr.shape) == 3 else img_bgr.copy()
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    return clahe.apply(gray)


def _ocr_single_image_array(
    img_bgr: np.ndarray,
    *,
    page_number: int,
    caps: Dict[str, Any],
    temp_img_path: Optional[Path] = None,
) -> Tuple[List[Dict[str, Any]], str, Optional[str]]:
    """Run real OCR (PyTesseract then EasyOCR fallback) on a single raster page image."""
    gray = _preprocess_gray_for_ocr(img_bgr)
    elements: List[Dict[str, Any]] = []

    if caps.get("tesseractAvailable") and HAS_PYTESSERACT:
        try:
            data = pytesseract.image_to_data(
                gray,
                output_type=pytesseract.Output.DICT,
                timeout=OCR_PAGE_TIMEOUT_SECONDS,
            )
            n_boxes = len(data.get("text", []))
            for i in range(n_boxes):
                if len(elements) >= MAX_TEXT_ELEMENTS:
                    break
                raw_txt = _sanitize_untrusted_text(str(data["text"][i]))
                try:
                    conf_val = float(data["conf"][i])
                except Exception:
                    conf_val = -1.0
                if not raw_txt or conf_val <= 0:
                    continue
                x, y, w, h = int(data["left"][i]), int(data["top"][i]), int(data["width"][i]), int(data["height"][i])
                x0, y0, x1, y1 = float(x), float(y), float(x + w), float(y + h)
                cleaned = OCRTextSanitizer.sanitize_text(raw_txt)
                parsed = OCRTextSanitizer.parse_tokens(cleaned)
                elements.append({
                    "id": f"ocr-tess-p{page_number}-{i + 1}",
                    "text": raw_txt,
                    "cleanedText": cleaned,
                    "classification": parsed["classification"],
                    "structuredData": parsed["structuredData"],
                    "confidence": round(conf_val / 100.0, 3),
                    "boundingBox": [x0, y0, x1, y1],
                    "center": [round((x0 + x1) / 2.0, 2), round((y0 + y1) / 2.0, 2)],
                    "pageNumber": page_number,
                    "sourceType": "ocr_text",
                    "extractionMethod": "ocr_tesseract",
                })
            return elements, "ocr_tesseract", None
        except RuntimeError as timeout_err:
            return [], "ocr_tesseract", f"OCR timed out on page {page_number}: {timeout_err}"
        except Exception as tess_err:
            logger.warning("PyTesseract failed on page %s: %s", page_number, tess_err)

    if caps.get("easyocrAvailable") and HAS_EASYOCR:
        reader = ocr_text_engine_instance._get_easyocr_reader()
        if reader:
            try:
                target_input: Any = str(temp_img_path) if temp_img_path else img_bgr
                results = reader.readtext(target_input)
                for idx, (bbox_pts, text_str, conf_score) in enumerate(results):
                    if len(elements) >= MAX_TEXT_ELEMENTS:
                        break
                    txt = _sanitize_untrusted_text(str(text_str))
                    if not txt or float(conf_score) < 0.1:
                        continue
                    pts = np.array(bbox_pts)
                    x0, y0 = float(pts[:, 0].min()), float(pts[:, 1].min())
                    x1, y1 = float(pts[:, 0].max()), float(pts[:, 1].max())
                    cleaned = OCRTextSanitizer.sanitize_text(txt)
                    parsed = OCRTextSanitizer.parse_tokens(cleaned)
                    elements.append({
                        "id": f"ocr-easy-p{page_number}-{idx + 1}",
                        "text": txt,
                        "cleanedText": cleaned,
                        "classification": parsed["classification"],
                        "structuredData": parsed["structuredData"],
                        "confidence": round(float(conf_score), 3),
                        "boundingBox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
                        "center": [round((x0 + x1) / 2.0, 2), round((y0 + y1) / 2.0, 2)],
                        "pageNumber": page_number,
                        "sourceType": "ocr_text",
                        "extractionMethod": "ocr_easyocr",
                    })
                return elements, "ocr_easyocr", None
            except Exception as easy_err:
                return [], "ocr_easyocr", f"EasyOCR failed on page {page_number}: {easy_err}"

    return [], "none", "No local OCR engine (Tesseract binary or EasyOCR) is available."


def run_ocr_extraction(
    file_path: Path,
    detected_format: str,
    text_stage_result: Dict[str, Any],
    capabilities_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Stage 2 (`running_ocr`):
    Executes OCR ONLY for raster images or PDF pages lacking embedded text.
    Never runs OCR unnecessarily on vector PDFs that already have embedded text.
    """
    caps = capabilities_override or detect_ocr_capabilities()
    pages_needing_ocr = list(text_stage_result.get("pagesNeedingOcr") or [])
    embedded_elements = list(text_stage_result.get("embeddedElements") or [])
    warnings = list(text_stage_result.get("warnings") or [])

    if not pages_needing_ocr:
        return {
            "ocrExecuted": False,
            "ocrSkippedReason": "Embedded PDF text was present on all pages; OCR skipped.",
            "ocrEngineAvailable": caps["anyOcrAvailable"],
            "supportedLanguages": caps["supportedLanguages"],
            "marathiSupported": caps["marathiSupported"],
            "ocrElements": [],
            "allTextElements": embedded_elements[:MAX_TEXT_ELEMENTS],
            "averageConfidence": 1.0 if embedded_elements else 0.0,
            "lowConfidence": False,
            "warnings": warnings,
        }

    ocr_elements: List[Dict[str, Any]] = []
    if not caps.get("anyOcrAvailable"):
        warnings.append(
            "Local OCR engine (Tesseract binary / EasyOCR) is not installed on this server; "
            "scanned raster OCR could not extract text. Vector geometry and manual review remain available."
        )
        return {
            "ocrExecuted": False,
            "ocrSkippedReason": "OCR engine unavailable on server.",
            "ocrEngineAvailable": False,
            "supportedLanguages": [],
            "marathiSupported": False,
            "ocrElements": [],
            "allTextElements": embedded_elements[:MAX_TEXT_ELEMENTS],
            "averageConfidence": 1.0 if embedded_elements else 0.0,
            "lowConfidence": False,
            "warnings": warnings,
        }

    if detected_format == "PDF":
        doc = fitz.open(str(file_path))
        try:
            with tempfile.TemporaryDirectory(prefix="kshetra_ocr_") as tmp_dir:
                for page_num in pages_needing_ocr:
                    if len(ocr_elements) >= MAX_TEXT_ELEMENTS:
                        break
                    if page_num < 1 or page_num > len(doc):
                        continue
                    page = doc[page_num - 1]
                    pix = page.get_pixmap(dpi=PDF_RASTER_DPI)
                    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                    if pix.n == 4:
                        img_bgr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
                    elif pix.n == 3:
                        img_bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
                    else:
                        img_bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)

                    tmp_png = Path(tmp_dir) / f"page_{page_num}.png"
                    cv2.imwrite(str(tmp_png), img_bgr)
                    page_elems, _, page_err = _ocr_single_image_array(
                        img_bgr, page_number=page_num, caps=caps, temp_img_path=tmp_png
                    )
                    if page_err:
                        warnings.append(page_err)
                    ocr_elements.extend(page_elems)
        finally:
            doc.close()
    else:
        img_bgr = cv2.imread(str(file_path))
        if img_bgr is None or img_bgr.size == 0:
            raise ValueError("Could not decode raster image for OCR.")
        page_elems, _, page_err = _ocr_single_image_array(
            img_bgr, page_number=1, caps=caps, temp_img_path=file_path
        )
        if page_err:
            warnings.append(page_err)
        ocr_elements.extend(page_elems)

    combined = (embedded_elements + ocr_elements)[:MAX_TEXT_ELEMENTS]
    if not combined:
        warnings.append("No text elements were detected in this document.")

    confs = [float(e.get("confidence", 0.0)) for e in ocr_elements if e.get("confidence") is not None]
    avg_ocr_conf = round(sum(confs) / len(confs), 3) if confs else (1.0 if embedded_elements else 0.0)
    low_conf = bool(ocr_elements and avg_ocr_conf < 0.55)
    if low_conf:
        warnings.append(
            f"Average OCR confidence is low ({avg_ocr_conf:.2f}); verify extracted labels and measurements carefully."
        )

    return {
        "ocrExecuted": True,
        "ocrSkippedReason": None,
        "ocrEngineAvailable": True,
        "supportedLanguages": caps["supportedLanguages"],
        "marathiSupported": caps["marathiSupported"],
        "ocrElements": ocr_elements,
        "allTextElements": combined,
        "averageConfidence": avg_ocr_conf,
        "lowConfidence": low_conf,
        "warnings": warnings,
    }


def _group_elements_into_lines(elements: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Group extracted word tokens into spatial reading lines per page."""
    by_page: Dict[int, List[Dict[str, Any]]] = {}
    for el in elements:
        by_page.setdefault(int(el.get("pageNumber") or 1), []).append(el)

    lines: List[Dict[str, Any]] = []
    for page_num in sorted(by_page.keys()):
        items = sorted(
            by_page[page_num],
            key=lambda e: (round((e.get("center") or [0, 0])[1] / 10.0), (e.get("center") or [0, 0])[0]),
        )
        current_group: List[Dict[str, Any]] = []
        last_y: Optional[float] = None
        for item in items:
            cy = float((item.get("center") or [0, 0])[1])
            if last_y is None or abs(cy - last_y) <= 12.0:
                current_group.append(item)
                last_y = cy if last_y is None else (last_y + cy) / 2.0
            else:
                if current_group:
                    lines.append(_finalize_line(page_num, current_group))
                current_group = [item]
                last_y = cy
        if current_group:
            lines.append(_finalize_line(page_num, current_group))
    return lines


def _finalize_line(page_num: int, group: List[Dict[str, Any]]) -> Dict[str, Any]:
    ordered = sorted(group, key=lambda e: float((e.get("center") or [0, 0])[0]))
    text = " ".join(str(e.get("text") or "").strip() for e in ordered if str(e.get("text") or "").strip())
    xs0 = [float((e.get("boundingBox") or [0, 0, 0, 0])[0]) for e in ordered]
    ys0 = [float((e.get("boundingBox") or [0, 0, 0, 0])[1]) for e in ordered]
    xs1 = [float((e.get("boundingBox") or [0, 0, 0, 0])[2]) for e in ordered]
    ys1 = [float((e.get("boundingBox") or [0, 0, 0, 0])[3]) for e in ordered]
    confs = [float(e.get("confidence") or 0.0) for e in ordered]
    methods = sorted({str(e.get("extractionMethod") or "unknown") for e in ordered})
    return {
        "pageNumber": page_num,
        "text": _sanitize_untrusted_text(text),
        "boundingBox": [round(min(xs0), 2), round(min(ys0), 2), round(max(xs1), 2), round(max(ys1), 2)],
        "confidence": round(sum(confs) / len(confs), 3) if confs else 0.0,
        "extractionMethod": methods[0] if len(methods) == 1 else "mixed",
        "sourceType": ordered[0].get("sourceType", "unknown"),
    }


def _provenance_item(
    *,
    value: Any,
    unit: Optional[str],
    line: Dict[str, Any],
    validation_status: str = "unverified",
) -> Dict[str, Any]:
    return {
        "value": value,
        "unit": unit,
        "pageNumber": line["pageNumber"],
        "originalText": line["text"],
        "boundingBox": line["boundingBox"],
        "extractionMethod": line["extractionMethod"],
        "sourceType": line["sourceType"],
        "confidence": line["confidence"],
        "validationStatus": validation_status,
        "source": "auto_extracted",
    }


def extract_land_plan_metadata(
    extraction_result: Dict[str, Any],
    scale_hint: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Stage 3 (`extracting_metadata`):
    Extracts supported project metadata, survey numbers, total land area, roads,
    plot numbers, dimensions, areas, north indicator, and scale info with full provenance
    and explicit conflict preservation.
    """
    elements = list(extraction_result.get("allTextElements") or [])
    lines = _group_elements_into_lines(elements)

    survey_numbers: List[Dict[str, Any]] = []
    project_names: List[Dict[str, Any]] = []
    villages: List[Dict[str, Any]] = []
    total_areas: List[Dict[str, Any]] = []
    road_widths: List[Dict[str, Any]] = []
    direction_labels: List[Dict[str, Any]] = []
    north_indicators: List[Dict[str, Any]] = []
    scale_candidates: List[Dict[str, Any]] = []
    annotations: List[Dict[str, Any]] = []

    plots_by_num: Dict[str, Dict[str, Any]] = {}
    conflicts: List[Dict[str, Any]] = []
    units_seen: set[str] = set()

    if scale_hint and scale_hint.strip() and scale_hint.strip().lower() != "not specified":
        scale_candidates.append({
            "value": scale_hint.strip(),
            "unit": None,
            "pageNumber": 1,
            "originalText": scale_hint.strip(),
            "boundingBox": None,
            "extractionMethod": "user_upload_hint",
            "sourceType": "user_hint",
            "confidence": 1.0,
            "validationStatus": "needs_review",
            "source": "auto_extracted",
        })

    for line in lines:
        txt = line["text"]
        if not txt:
            continue
        upper = txt.upper()

        # Project Name
        m_proj = re.search(r"(?:PROJECT\s*(?:NAME)?\s*[:\-]\s*)([A-Za-z0-9\s,&.'-]{2,80})", txt, re.I)
        if m_proj:
            project_names.append(_provenance_item(value=m_proj.group(1).strip(), unit=None, line=line))

        # Survey / Gut / Khasra number
        for m_surv in re.finditer(
            r"\b((?:SURVEY|SY\.?|S\.|GUT|KHASRA)\s*(?:NO\.?|NUMBER)?\s*[:\-]?\s*[0-9A-Za-z/-]+(?:\s*,\s*[0-9A-Za-z/-]+)*)",
            txt,
            re.I,
        ):
            survey_numbers.append(_provenance_item(value=m_surv.group(1).strip(), unit=None, line=line))

        # Village / Location
        m_vil = re.search(r"(?:VILLAGE|MOUZA|TALUKA|LOCATION|CITY)\s*[:\-]\s*([A-Za-z0-9\s,.-]{2,60})", txt, re.I)
        if m_vil:
            villages.append(_provenance_item(value=m_vil.group(1).strip(), unit=None, line=line))

        # Scale (e.g. "Scale 1:500", "Scale: 1 inch = 30 ft")
        m_scale = re.search(r"\bSCALE\s*[:\-]?\s*(1\s*[:/]\s*\d+|[^\s,;]{2,25}(?:\s*=\s*[^\s,;]{2,20})?)", txt, re.I)
        if m_scale:
            scale_candidates.append(_provenance_item(value=m_scale.group(1).strip(), unit=None, line=line))

        # North indicator & Direction labels
        if re.search(r"\bNORTH\b|\bN\s*[↑^]\b", upper):
            north_indicators.append(_provenance_item(value="NORTH", unit=None, line=line))
        for dir_word in ("NORTH", "SOUTH", "EAST", "WEST"):
            if re.search(rf"\b{dir_word}\b", upper):
                direction_labels.append(_provenance_item(value=dir_word, unit=None, line=line))

        # Total land area
        if re.search(r"\b(TOTAL\s*(?:LAND\s*)?AREA|GROSS\s*AREA|SITE\s*AREA)\b", upper):
            m_area = re.search(
                r"(\d+(?:\.\d+)?)\s*(SQ\.?\s*FT|SQFT|SQ\.?\s*M|SQM|ACRES?|HECTARES?|GUNTHAS?)",
                upper,
            )
            if m_area:
                unit_norm = _normalize_area_unit(m_area.group(2))
                units_seen.add(unit_norm)
                total_areas.append(_provenance_item(value=float(m_area.group(1)), unit=unit_norm, line=line))

        # Road widths
        m_road = re.search(
            r"(\d+(?:\.\d+)?)\s*(FT|FEET|'|M|MTR|METERS?)\s*(?:WIDE)?\s*(?:ROAD|STREET|AVENUE|R\.?O\.?W\.?|LANE)",
            upper,
        )
        if m_road:
            r_unit = "m" if m_road.group(2).startswith("M") else "ft"
            units_seen.add(r_unit)
            road_widths.append(
                _provenance_item(
                    value={"label": txt, "width": float(m_road.group(1))},
                    unit=r_unit,
                    line=line,
                )
            )

        # Plot line parsing (e.g. "Plot 12: 30 x 60 ft (1800 sqft)" or "P-01 30x40 ft")
        m_plot = re.search(
            r"\b(?:PLOT\s*(?:NO\.?|#)?\s*|P\s*[-#]\s*)(\d+[A-Za-z]?)\b",
            upper,
        )
        if m_plot:
            p_num = m_plot.group(1)
            dim_match = re.search(
                r"(\d+(?:\.\d+)?)\s*(?:'|FT|FEET|M|MTR|METERS?)?\s*[X×*]\s*(\d+(?:\.\d+)?)\s*(FT|FEET|'|M|MTR|METERS?)?",
                upper,
            )
            area_match = re.search(
                r"(\d+(?:\.\d+)?)\s*(SQ\.?\s*FT|SQFT|SQ\.?\s*M|SQM)",
                upper,
            )

            width_val = float(dim_match.group(1)) if dim_match else None
            length_val = float(dim_match.group(2)) if dim_match else None
            dim_unit = None
            if dim_match:
                u_tok = (dim_match.group(3) or "").upper()
                if u_tok.startswith("M"):
                    dim_unit = "m"
                elif u_tok in {"FT", "FEET", "'"} or "FT" in upper or "FEET" in upper or "'" in txt:
                    dim_unit = "ft"
                elif "MTR" in upper or "METERS" in upper:
                    dim_unit = "m"
                else:
                    dim_unit = "unknown"
                if dim_unit != "unknown":
                    units_seen.add(dim_unit)

            area_val = float(area_match.group(1)) if area_match else None
            area_unit = _normalize_area_unit(area_match.group(2)) if area_match else None
            if area_unit:
                units_seen.add(area_unit)

            existing = plots_by_num.get(p_num)
            new_dim_tuple = (width_val, length_val, dim_unit) if width_val and length_val else None
            if existing is None:
                plots_by_num[p_num] = {
                    "plotId": f"extracted-plot-{p_num}",
                    "plotNumber": p_num,
                    "label": f"Plot {p_num}",
                    "width": width_val,
                    "length": length_val,
                    "unit": dim_unit,
                    "area": area_val if area_val is not None else (round(width_val * length_val, 2) if width_val and length_val else None),
                    "areaUnit": area_unit or (f"sq{dim_unit}" if dim_unit in {"ft", "m"} else None),
                    "pageNumber": line["pageNumber"],
                    "originalText": txt,
                    "boundingBox": line["boundingBox"],
                    "extractionMethod": line["extractionMethod"],
                    "sourceType": line["sourceType"],
                    "confidence": line["confidence"],
                    "source": "auto_extracted",
                    "isIncorrect": False,
                    "validationStatus": "needs_review",
                    "polygon": None,
                }
            else:
                # Preserve conflict if duplicate plot mentions disagree on dimensions or area
                old_dim_tuple = (existing.get("width"), existing.get("length"), existing.get("unit"))
                if new_dim_tuple and existing.get("width") and new_dim_tuple != old_dim_tuple:
                    conflicts.append({
                        "conflictId": f"conflict-plot-{p_num}-{len(conflicts) + 1}",
                        "entityType": "PLOT",
                        "entityId": p_num,
                        "field": "dimensions",
                        "description": f"Conflicting dimensions extracted for Plot {p_num}.",
                        "candidates": [
                            {
                                "value": f"{existing['width']} x {existing['length']} {existing.get('unit') or ''}".strip(),
                                "width": existing["width"],
                                "length": existing["length"],
                                "unit": existing.get("unit"),
                                "pageNumber": existing["pageNumber"],
                                "originalText": existing["originalText"],
                            },
                            {
                                "value": f"{width_val} x {length_val} {dim_unit or ''}".strip(),
                                "width": width_val,
                                "length": length_val,
                                "unit": dim_unit,
                                "pageNumber": line["pageNumber"],
                                "originalText": txt,
                            },
                        ],
                        "resolved": False,
                    })
                elif new_dim_tuple and not existing.get("width"):
                    existing["width"] = width_val
                    existing["length"] = length_val
                    existing["unit"] = dim_unit
                    if existing.get("area") is None:
                        existing["area"] = round(width_val * length_val, 2)

        # General layout annotation fallback
        if any(k in upper for k in ("GARDEN", "OPEN SPACE", "AMENITY", "SETBACK", "ENTRY", "GATE", "LEGEND")):
            annotations.append(_provenance_item(value=txt, unit=None, line=line))

    # Detect conflicts on total land area or scale if multiple distinct values appeared
    distinct_areas = {(a["value"], a["unit"]) for a in total_areas}
    if len(distinct_areas) > 1:
        conflicts.append({
            "conflictId": f"conflict-total-area-{len(conflicts) + 1}",
            "entityType": "METADATA",
            "entityId": "totalLandArea",
            "field": "totalLandArea",
            "description": "Conflicting total land area values detected across document.",
            "candidates": total_areas,
            "resolved": False,
        })

    distinct_scales = {str(s["value"]).upper() for s in scale_candidates}
    if len(distinct_scales) > 1:
        conflicts.append({
            "conflictId": f"conflict-scale-{len(conflicts) + 1}",
            "entityType": "METADATA",
            "entityId": "scaleInfo",
            "field": "scale",
            "description": "Conflicting drawing scale values detected.",
            "candidates": scale_candidates,
            "resolved": False,
        })

    def _sort_plot_key(p: Dict[str, Any]) -> Tuple[int, str]:
        m = re.match(r"^(\d+)", str(p.get("plotNumber") or ""))
        return (int(m.group(1)) if m else 999999, str(p.get("plotNumber") or ""))

    plots_list = sorted(plots_by_num.values(), key=_sort_plot_key)

    return {
        "projectName": project_names[0] if project_names else None,
        "surveyNumbers": survey_numbers,
        "villageLocation": villages[0] if villages else None,
        "totalLandArea": total_areas[0] if total_areas else None,
        "totalLandAreaCandidates": total_areas,
        "roadWidths": road_widths,
        "directionLabels": direction_labels,
        "northIndicator": north_indicators[0] if north_indicators else None,
        "measurementUnits": sorted(units_seen),
        "scaleCandidates": scale_candidates,
        "plots": plots_list,
        "annotations": annotations[:50],
        "conflicts": conflicts,
        "lineCount": len(lines),
    }


def _normalize_area_unit(raw_unit: str) -> str:
    u = (raw_unit or "").upper().replace(".", "").replace(" ", "")
    if "SQFT" in u or "SQUAREFEET" in u:
        return "sqft"
    if "SQM" in u:
        return "sqm"
    if "ACRE" in u:
        return "acres"
    if "HECTARE" in u:
        return "hectares"
    if "GUNTHA" in u:
        return "guntha"
    return raw_unit.lower()


def extract_boundary_and_geometry(
    file_path: Path,
    detected_format: str,
    metadata: Dict[str, Any],
    extraction_result: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Stage 4 (`extracting_geometry`):
    Extracts boundary points, line segments, polygon candidates, and plot outlines,
    explicitly separating pixel coordinates, drawing coordinates, real-world measurements,
    and normalized coordinates. Never invents polygon coordinates from labels alone and
    never silently assigns a scale.
    """
    width_px = 0
    height_px = 0
    width_pt = 0.0
    height_pt = 0.0

    img_bgr: Optional[np.ndarray] = None
    vector_polygon_candidates: List[List[List[float]]] = []

    if detected_format == "PDF" and HAS_FITZ:
        doc = fitz.open(str(file_path))
        try:
            if len(doc) > 0:
                page = doc[0]
                rect = page.rect
                width_pt = round(float(rect.width), 2)
                height_pt = round(float(rect.height), 2)

                # Inspect authentic PDF vector closed paths if available
                drawings = page.get_drawings() or []
                for drw in drawings:
                    pts: List[List[float]] = []
                    for item in drw.get("items", []):
                        op = item[0]
                        if op == "re" and len(item) >= 2:
                            r = item[1]
                            pts = [
                                [round(float(r.x0), 2), round(float(r.y0), 2)],
                                [round(float(r.x1), 2), round(float(r.y0), 2)],
                                [round(float(r.x1), 2), round(float(r.y1), 2)],
                                [round(float(r.x0), 2), round(float(r.y1), 2)],
                                [round(float(r.x0), 2), round(float(r.y0), 2)],
                            ]
                            vector_polygon_candidates.append(pts)
                            pts = []
                        elif op == "l" and len(item) >= 3:
                            p1, p2 = item[1], item[2]
                            if not pts:
                                pts.append([round(float(p1.x), 2), round(float(p1.y), 2)])
                            pts.append([round(float(p2.x), 2), round(float(p2.y), 2)])
                    if len(pts) >= 3:
                        if pts[0] != pts[-1]:
                            pts.append(pts[0])
                        vector_polygon_candidates.append(pts)

                pix = page.get_pixmap(dpi=150)
                width_px = pix.width
                height_px = pix.height
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                if pix.n == 4:
                    img_bgr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
                elif pix.n == 3:
                    img_bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
                else:
                    img_bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
        finally:
            doc.close()
    else:
        img_bgr = cv2.imread(str(file_path))
        if img_bgr is not None and img_bgr.size > 0:
            height_px, width_px = img_bgr.shape[:2]

    # Detect outer boundary candidate via existing BoundaryDetectionEngine + vector paths
    boundary_verts: List[List[float]] = []
    boundary_source = "none"
    boundary_confidence = 0.0
    shape_type = "UNKNOWN"
    plot_outlines: List[Dict[str, Any]] = []

    if vector_polygon_candidates:
        analyzed_vec = []
        page_area_pt = max(1.0, width_pt * height_pt)
        for idx, cand in enumerate(vector_polygon_candidates):
            info = GeometryEngine.analyze_polygon(cand)
            if info["isValid"] and info["area"] > 100.0 and info["area"] < page_area_pt * 0.98:
                analyzed_vec.append((info["area"], idx, info))
        analyzed_vec.sort(key=lambda x: x[0], reverse=True)
        if analyzed_vec:
            largest = analyzed_vec[0][2]
            boundary_verts = largest["vertices"]
            boundary_source = "pdf_vector_path"
            boundary_confidence = 0.95
            shape_type = "POLYGON"
            for rank, (_, _, p_info) in enumerate(analyzed_vec[1:40], start=1):
                if p_info["area"] < largest["area"] * 0.85:
                    plot_outlines.append({
                        "outlineId": f"vec-outline-{rank}",
                        "polygon": p_info["vertices"],
                        "drawingArea": p_info["area"],
                        "centroid": p_info["centroid"],
                        "coordinateSpace": "drawing_pt",
                        "source": "pdf_vector_path",
                    })

    if not boundary_verts and img_bgr is not None:
        det = boundary_detection_engine_instance.detect_from_image(img_bgr)
        if det.get("isValid") and det.get("polygon"):
            boundary_verts = det["polygon"]
            boundary_source = f"opencv_{det.get('inputCategory', 'image').lower()}"
            boundary_confidence = float(det.get("confidence", 0.0))
            shape_type = det.get("shapeType", "UNKNOWN")

    # Build line segments from boundary polygon
    boundary_segments: List[Dict[str, Any]] = []
    for i in range(max(0, len(boundary_verts) - 1)):
        p1 = boundary_verts[i]
        p2 = boundary_verts[i + 1]
        seg_len = round(math.hypot(p2[0] - p1[0], p2[1] - p1[1]), 2)
        boundary_segments.append({
            "segmentIndex": i + 1,
            "start": p1,
            "end": p2,
            "drawingLength": seg_len,
        })

    # Normalize coordinates safely without inventing real-world scale
    norm_boundary: List[List[float]] = []
    denom_x = float(width_pt if boundary_source == "pdf_vector_path" and width_pt > 0 else max(width_px, 1))
    denom_y = float(height_pt if boundary_source == "pdf_vector_path" and height_pt > 0 else max(height_px, 1))
    for pt in boundary_verts:
        norm_boundary.append([round(float(pt[0]) / denom_x, 4), round(float(pt[1]) / denom_y, 4)])

    # Scale status — NEVER silently invent a scale
    scale_candidates = metadata.get("scaleCandidates") or []
    scale_text = scale_candidates[0]["value"] if scale_candidates else None
    scale_status = "missing"
    if len({str(s["value"]).upper() for s in scale_candidates}) > 1:
        scale_status = "ambiguous"
    elif scale_text:
        scale_status = "unverified"

    geo_stats = GeometryEngine.analyze_polygon(boundary_verts) if len(boundary_verts) >= 3 else {"isValid": False, "area": 0.0, "perimeter": 0.0}

    return {
        "boundary": {
            "polygon": boundary_verts,
            "segments": boundary_segments,
            "vertexCount": max(0, len(boundary_verts) - 1) if boundary_verts and boundary_verts[0] == boundary_verts[-1] else len(boundary_verts),
            "shapeType": shape_type,
            "source": boundary_source,
            "confidence": boundary_confidence,
            "drawingArea": geo_stats.get("area", 0.0),
            "drawingPerimeter": geo_stats.get("perimeter", 0.0),
            "isClosed": bool(len(boundary_verts) >= 4 and boundary_verts[0] == boundary_verts[-1]),
            "userCorrected": False,
        },
        "plotOutlines": plot_outlines,
        "roadCandidates": metadata.get("roadWidths") or [],
        "scaleInfo": {
            "detected": bool(scale_text),
            "scaleText": scale_text,
            "status": scale_status,
            "note": (
                "No drawing scale detected; pixel/drawing coordinates cannot be converted to verified real-world feet/meters without scale calibration."
                if scale_status == "missing"
                else "Drawing scale text detected; verify or confirm scale before final layout generation."
            ),
        },
        "coordinateSpaces": {
            "pixelCoordinates": {
                "widthPx": width_px,
                "heightPx": height_px,
                "boundaryVerticesPx": boundary_verts if boundary_source != "pdf_vector_path" else [],
            },
            "drawingCoordinates": {
                "widthPt": width_pt,
                "heightPt": height_pt,
                "unit": "pt" if boundary_source == "pdf_vector_path" else "px",
                "boundaryVerticesDrawing": boundary_verts,
            },
            "realWorldMeasurements": {
                "verified": scale_status == "verified",
                "totalLandArea": metadata.get("totalLandArea"),
                "plotCount": len(metadata.get("plots") or []),
            },
            "normalizedCoordinates": {
                "boundaryVerticesNorm": norm_boundary,
            },
        },
    }


def _make_issue(
    *,
    code: str,
    severity: str,
    entity_type: str,
    entity_id: str,
    description: str,
    affected_fields: Optional[List[str]] = None,
    affected_coordinates: Optional[List[Any]] = None,
    suggested_correction: Optional[str] = None,
    blocks_acceptance: Optional[bool] = None,
) -> Dict[str, Any]:
    return {
        "issueId": f"val_{uuid.uuid4().hex[:8]}",
        "code": code,
        "severity": severity,
        "entityType": entity_type,
        "entityId": entity_id,
        "description": description,
        "affectedFields": affected_fields or [],
        "affectedCoordinates": affected_coordinates or [],
        "suggestedCorrection": suggested_correction,
        "blocksAcceptance": (severity == "error") if blocks_acceptance is None else blocks_acceptance,
    }


def validate_land_plan_geometry(
    metadata: Dict[str, Any],
    geometry: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Stage 5 (`validating_geometry`) & Correction Revalidation:
    Validates boundary polygon, plot polygons, dimensions, units, scale, and conflicts
    without automatically mutating geometry meaning.
    """
    issues: List[Dict[str, Any]] = []
    boundary_info = geometry.get("boundary") or {}
    raw_pts = boundary_info.get("polygon") or []

    # 1. Boundary point count, finite coordinate check, duplicates, zero-length segments, closure
    valid_numeric_pts: List[Tuple[float, float]] = []
    invalid_coord_found = False
    for pt in raw_pts:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            invalid_coord_found = True
            continue
        try:
            x, y = float(pt[0]), float(pt[1])
            if not (math.isfinite(x) and math.isfinite(y)):
                invalid_coord_found = True
                continue
            valid_numeric_pts.append((x, y))
        except (TypeError, ValueError):
            invalid_coord_found = True

    if invalid_coord_found:
        issues.append(_make_issue(
            code="INVALID_COORDINATE_VALUES",
            severity="error",
            entity_type="BOUNDARY",
            entity_id="site_boundary",
            description="Boundary contains non-numeric or non-finite (NaN/Inf) coordinates.",
            affected_fields=["boundary.polygon"],
            suggested_correction="Provide valid numeric [x, y] boundary coordinates.",
        ))

    if len(valid_numeric_pts) < 3:
        issues.append(_make_issue(
            code="MISSING_BOUNDARY_POINTS",
            severity="error",
            entity_type="BOUNDARY",
            entity_id="site_boundary",
            description=f"Site boundary requires at least 3 distinct vertices; found {len(valid_numeric_pts)}.",
            affected_fields=["boundary.polygon"],
            suggested_correction="Supply or adjust boundary polygon coordinates with at least 3 vertices.",
        ))
    else:
        # Check closure
        is_closed = valid_numeric_pts[0] == valid_numeric_pts[-1]
        if not is_closed:
            issues.append(_make_issue(
                code="UNCLOSED_BOUNDARY_POLYGON",
                severity="warning",
                entity_type="BOUNDARY",
                entity_id="site_boundary",
                description="Boundary polygon ring is not explicitly closed (first and last points differ).",
                affected_fields=["boundary.polygon"],
                affected_coordinates=[list(valid_numeric_pts[0]), list(valid_numeric_pts[-1])],
                suggested_correction="Close the polygon by matching the final vertex to the first vertex.",
                blocks_acceptance=False,
            ))

        # Check duplicate points & zero-length segments (ignoring intentional closing vertex equal to first)
        ring_check = valid_numeric_pts if is_closed else [*valid_numeric_pts, valid_numeric_pts[0]]
        dup_points: List[List[float]] = []
        for idx in range(len(ring_check) - 1):
            p1, p2 = ring_check[idx], ring_check[idx + 1]
            if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) <= 1e-6:
                dup_points.append([p1[0], p1[1]])
        if dup_points:
            issues.append(_make_issue(
                code="DUPLICATE_OR_ZERO_LENGTH_SEGMENT",
                severity="error",
                entity_type="BOUNDARY",
                entity_id="site_boundary",
                description=f"Boundary contains {len(dup_points)} duplicate point(s) / zero-length segment(s).",
                affected_fields=["boundary.polygon"],
                affected_coordinates=dup_points,
                suggested_correction="Remove consecutive duplicate boundary vertices.",
            ))

        # Shapely topological validity (self-intersection / degeneracy)
        try:
            poly = ShapelyPolygon(ring_check)
            if not poly.is_valid:
                reason = explain_validity(poly)
                issues.append(_make_issue(
                    code="SELF_INTERSECTING_BOUNDARY",
                    severity="error",
                    entity_type="BOUNDARY",
                    entity_id="site_boundary",
                    description=f"Boundary polygon is topologically invalid (self-intersecting): {reason}.",
                    affected_fields=["boundary.polygon"],
                    suggested_correction="Reorder or adjust intersecting boundary vertices.",
                ))
            elif poly.is_empty or poly.area <= 1e-3:
                issues.append(_make_issue(
                    code="DEGENERATE_BOUNDARY_POLYGON",
                    severity="error",
                    entity_type="BOUNDARY",
                    entity_id="site_boundary",
                    description="Boundary polygon is degenerate (zero or collinear area).",
                    affected_fields=["boundary.polygon"],
                    suggested_correction="Ensure boundary points form a non-collinear enclosed area.",
                ))
        except Exception as exc:
            issues.append(_make_issue(
                code="BOUNDARY_TOPOLOGY_ERROR",
                severity="error",
                entity_type="BOUNDARY",
                entity_id="site_boundary",
                description=f"Could not construct valid boundary geometry: {exc}",
                affected_fields=["boundary.polygon"],
            ))

    # 2. Validate extracted plot entries (dimensions, area consistency, units, polygons)
    plots = metadata.get("plots") or []
    plot_units = set()
    plot_polys: List[Tuple[str, ShapelyPolygon]] = []
    boundary_poly_for_containment: Optional[ShapelyPolygon] = None
    if len(valid_numeric_pts) >= 3:
        try:
            cand_b = ShapelyPolygon(valid_numeric_pts if valid_numeric_pts[0] == valid_numeric_pts[-1] else [*valid_numeric_pts, valid_numeric_pts[0]])
            if cand_b.is_valid and not cand_b.is_empty:
                boundary_poly_for_containment = cand_b
        except Exception:
            boundary_poly_for_containment = None

    for p in plots:
        if p.get("isIncorrect"):
            continue
        pid = str(p.get("plotNumber") or p.get("plotId") or "unknown")
        w = p.get("width")
        l = p.get("length")
        u = p.get("unit")
        area_val = p.get("area")
        if u and u != "unknown":
            plot_units.add(str(u).lower())

        if (w is not None and float(w) <= 0) or (l is not None and float(l) <= 0):
            issues.append(_make_issue(
                code="INVALID_PLOT_DIMENSIONS",
                severity="error",
                entity_type="PLOT",
                entity_id=pid,
                description=f"Plot {pid} has non-positive dimensions ({w} x {l}).",
                affected_fields=[f"plots.{pid}.width", f"plots.{pid}.length"],
                suggested_correction="Enter positive width and length values.",
            ))
        elif w is not None and l is not None and area_val is not None:
            expected_area = float(w) * float(l)
            if expected_area > 0 and abs(float(area_val) - expected_area) / expected_area > 0.12:
                issues.append(_make_issue(
                    code="CONTRADICTORY_PLOT_MEASUREMENTS",
                    severity="warning",
                    entity_type="PLOT",
                    entity_id=pid,
                    description=(
                        f"Plot {pid} stated area ({area_val}) differs by >12% from "
                        f"width x length ({w} x {l} = {expected_area:.1f})."
                    ),
                    affected_fields=[f"plots.{pid}.dimensions", f"plots.{pid}.area"],
                    suggested_correction=f"Confirm whether Plot {pid} area should be {expected_area:.1f}.",
                    blocks_acceptance=False,
                ))

        if p.get("polygon") and len(p["polygon"]) >= 3:
            try:
                pp = ShapelyPolygon(p["polygon"])
                if not pp.is_valid or pp.area <= 0:
                    issues.append(_make_issue(
                        code="INVALID_PLOT_POLYGON",
                        severity="error",
                        entity_type="PLOT",
                        entity_id=pid,
                        description=f"Plot {pid} polygon is invalid or degenerate.",
                        affected_fields=[f"plots.{pid}.polygon"],
                    ))
                else:
                    plot_polys.append((pid, pp))
                    if boundary_poly_for_containment is not None:
                        outside = pp.difference(boundary_poly_for_containment).area
                        if outside > max(1.0, pp.area * 0.02):
                            issues.append(_make_issue(
                                code="PLOT_OUTSIDE_SITE_BOUNDARY",
                                severity="error",
                                entity_type="PLOT",
                                entity_id=pid,
                                description=f"Plot {pid} polygon extends outside the detected site boundary.",
                                affected_fields=[f"plots.{pid}.polygon", "boundary.polygon"],
                            ))
            except Exception:
                pass

    # Check plot-to-plot overlaps where plot polygons exist
    for i in range(len(plot_polys)):
        pid_a, poly_a = plot_polys[i]
        for j in range(i + 1, len(plot_polys)):
            pid_b, poly_b = plot_polys[j]
            if poly_a.intersects(poly_b):
                overlap = poly_a.intersection(poly_b).area
                if overlap > max(1.0, min(poly_a.area, poly_b.area) * 0.01):
                    issues.append(_make_issue(
                        code="OVERLAPPING_PLOT_POLYGONS",
                        severity="error",
                        entity_type="PLOT",
                        entity_id=f"{pid_a}&{pid_b}",
                        description=f"Plot {pid_a} overlaps Plot {pid_b} by {overlap:.1f} sq units.",
                        affected_fields=[f"plots.{pid_a}.polygon", f"plots.{pid_b}.polygon"],
                    ))

    # 3. Unit consistency check
    if len(plot_units) > 1:
        issues.append(_make_issue(
            code="INCONSISTENT_UNITS",
            severity="warning",
            entity_type="METADATA",
            entity_id="measurementUnits",
            description=f"Mixed measurement units detected ({', '.join(sorted(plot_units))}). Standardize units for accurate area calculations.",
            affected_fields=["measurementUnits"],
            suggested_correction="Set a consistent unit (e.g. ft or m) across plots.",
            blocks_acceptance=False,
        ))

    # 4. Scale check
    scale_info = geometry.get("scaleInfo") or {}
    if scale_info.get("status") in {"missing", "ambiguous"}:
        issues.append(_make_issue(
            code="MISSING_OR_AMBIGUOUS_SCALE",
            severity="warning",
            entity_type="SCALE",
            entity_id="scaleInfo",
            description=(
                "Drawing scale is missing or ambiguous; pixel/drawing coordinates represent unscaled geometry."
                if scale_info.get("status") == "missing"
                else "Multiple conflicting scales were detected in the drawing."
            ),
            affected_fields=["scaleInfo"],
            suggested_correction="Provide or confirm the drawing scale (e.g. 1:500).",
            blocks_acceptance=False,
        ))

    # 5. Unresolved conflicts check
    for conflict in metadata.get("conflicts") or []:
        if not conflict.get("resolved"):
            issues.append(_make_issue(
                code="UNRESOLVED_EXTRACTION_CONFLICT",
                severity="warning",
                entity_type=conflict.get("entityType", "METADATA"),
                entity_id=str(conflict.get("entityId") or conflict.get("conflictId")),
                description=conflict.get("description", "Conflicting extracted values require review."),
                affected_fields=[str(conflict.get("field") or "")],
                blocks_acceptance=False,
            ))

    errors_count = sum(1 for i in issues if i["severity"] == "error")
    warnings_count = sum(1 for i in issues if i["severity"] == "warning")
    blocks_acceptance = any(i["blocksAcceptance"] for i in issues)

    return {
        "isValid": errors_count == 0,
        "blocksAcceptance": blocks_acceptance,
        "errorsCount": errors_count,
        "warningsCount": warnings_count,
        "issues": issues,
        "summary": (
            "Geometry validation passed with no errors."
            if errors_count == 0 and warnings_count == 0
            else f"Validation found {errors_count} error(s) and {warnings_count} warning(s)."
        ),
    }
