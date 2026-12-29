"""Bounded AI PDF & blueprint extractor for Fabrication Quoting (Quoting Redo PR F).

Design & safety invariants:
1. **Explicit action only** — never runs on upload, preview, or GET.
2. **Quadruple fail-closed export-control gate**:
   - Gate 1: ``Company.allow_ai_egress`` must be enabled (fail-closed; checked again by ``run_llm_task``).
   - Gate 2: ``export_control_service.controlled_customers`` + ``customer_former_names`` must not match
     the quote's customer, title, or filename (fails closed on any DB error).
   - Gate 3: ``evaluate_intake_triage`` ``cloud_ai_blocked`` must be False AND a fresh scan of the
     PDF's native text layer, filename, and quote title must contain zero ITAR/EAR/USML/CUI/NOFORN/
     Distribution-Statement cues.
   - Gate 4: If the quote has no assigned customer yet, the caller must explicitly pass
     ``confirm_non_export_controlled=True``.
3. **Native Anthropic PDF + Prompt Caching + Full Multi-Page Support**:
   - Caps payloads to ``AI_MAX_PDF_BYTES`` (20 MiB) and ``AI_MAX_PAGES`` (100 pages — Anthropic's native
     PDF ceiling, slicing with ``pypdf`` only if a caller requests a smaller ``max_pages`` or a packet
     exceeds 100 pages).
   - Routes to ``claude-sonnet-4-6`` by default, with optional ``claude-opus-4-8`` reasoning escalation.
   - Forced tool call (``record_drawing_quote_extraction``) with cached system/tool prefix.
4. **Multi-Signal Grounding & Conformal Abstention**:
   - Verifies ``source_page`` bounds and ``verbatim_evidence`` token overlap against native PDF text
     when present; ungrounded or below-threshold (< 0.80) fields are forced to ``status="abstained"``.
   - Cross-checks AI thickness against deterministic STEP CAD thickness on the quote, flagging >10%
     discrepancies as ``cad_conflict`` (``status="abstained"``).
   - Quantity, welds, GD&T/tolerances, and outside special processes ALWAYS require human confirmation.
5. **HMAC-Signed Apply & Zero Silent Overwrites**:
   - ``extract_token`` cryptographically binds the grounded extraction to ``(company_id, user_id,
     quote_id, file_id, file_sha256, exp)``.
   - ``apply`` checks ``ai_egress_allowed`` again (owner ruling 3), verifies the token, never mutates
     any ``evidence.reviewed == True`` item, and tags every applied item ``evidence.reviewed = False``
     with ``FieldProvenance(origin="ai_extracted", status="proposed", source_sha256=file.sha256)``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import io
import json
import logging
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from app.core.config import settings
from app.fabrication_quote.intake_triage import evaluate_intake_triage
from app.fabrication_quote.schemas import (
    Assumption,
    BrakeRecipe,
    Evidence,
    FieldProvenance,
    HardwareLine,
    OperationLine,
    PartDefinition,
    QuotePlan,
    RootDemand,
    WeldRecipe,
)
from app.models.customer import Customer
from app.models.fabrication_quote import FabricationQuote, FabricationQuoteFile
from app.services import export_control_service, llm_client
from app.services.llm_model_router import LLMTaskContext
from app.services.prompts.fabrication_quote_drawing import (
    FABRICATION_QUOTE_DRAWING_EXTRACT_PROMPT,
    FABRICATION_QUOTE_DRAWING_TOOL,
    FABRICATION_QUOTE_DRAWING_TOOL_NAME,
    FABRICATION_QUOTE_DRAWING_USER_INSTRUCTION,
)

logger = logging.getLogger(__name__)

AI_TASK = "fabrication_quote_drawing_extract"
AI_FEATURE = "fabrication_quote_drawing_extract"
EXTRACTOR_VERSION = f"{FABRICATION_QUOTE_DRAWING_EXTRACT_PROMPT.id}@{FABRICATION_QUOTE_DRAWING_EXTRACT_PROMPT.version}"

AI_MAX_PDF_BYTES = 20 * 1024 * 1024
AI_MAX_PAGES = 100
AI_MAX_OUTPUT_TOKENS = 16384
AI_TIMEOUT_SECONDS = 180.0
AI_MAX_RETRIES = 1
DEFAULT_CONFIDENCE_THRESHOLD = 0.80
TOKEN_TTL_SECONDS = 2 * 60 * 60
TOKEN_MAX_CHARS = 131_072
_TOKEN_VERSION = 1
_TOKEN_KEY_LABEL = b"werco:fab-quote-drawing-ai-extract:v1\x00"

AI_EGRESS_OFF_DETAIL = (
    "AI blueprint extraction is turned off for this company (AI egress is disabled), so no drawing bytes "
    "were sent to Claude. Review the PDF manually or ask an Admin to enable AI egress."
)
CONTROLLED_CUSTOMER_DETAIL = (
    "Cloud AI extraction is blocked: this quote is linked to an ITAR/export-controlled/CUI customer "
    "or references a controlled customer name."
)
EXPORT_CONTROL_CUE_DETAIL = (
    "Cloud AI extraction is blocked: ITAR, EAR, USML, ECCN, CUI, NOFORN, or restricted distribution "
    "indicators were detected in this quote package or PDF."
)
UNASSIGNED_CUSTOMER_CONFIRM_DETAIL = (
    "This draft quote has no customer assigned yet. Assign a cleared commercial customer or explicitly "
    "pass confirm_non_export_controlled=true to confirm the drawing is not ITAR/EAR/CUI."
)
NOT_PDF_DETAIL = "AI blueprint extraction only accepts PDF files attached to the quote."
TOO_LARGE_DETAIL = "This PDF exceeds the 20 MiB AI extraction limit. Review the drawing manually."
UNREADABLE_PDF_DETAIL = "This PDF is encrypted or could not be opened safely for AI extraction."
NOT_CONFIGURED_DETAIL = "Anthropic AI extraction is not configured on this server."
AI_FAILED_DETAIL = "The AI blueprint extraction call failed. Retry or enter requirements manually."
AI_BAD_REPLY_DETAIL = "The AI blueprint extraction reply failed strict schema validation and was discarded."
TOKEN_INVALID_DETAIL = "The AI extraction token is invalid or tampered. Run AI extraction again."
TOKEN_EXPIRED_DETAIL = "The AI extraction token has expired. Run AI extraction again."
TOKEN_MISMATCH_DETAIL = "The AI extraction token belongs to a different quote or PDF revision. Run AI extraction again."

_EXPORT_CONTROL_CUE_RE = re.compile(
    r"\b("
    r"ITAR|EAR99|USML|ECCN|DDTC|CUI|CONTROLLED\s+UNCLASSIFIED|"
    r"EXPORT\s+CONTROLLED|22\s*CFR\s*12\d|15\s*CFR\s*7\d{2}|"
    r"NOFORN|DISTRIBUTION\s+STATEMENT\s+[BCDEF]"
    r")\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Strict validated AI tool output schemas
# ---------------------------------------------------------------------------


class RawGroundedString(BaseModel):
    model_config = ConfigDict(extra="ignore")
    value: Optional[str] = Field(default=None, max_length=300)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source_page: Optional[int] = Field(default=None, ge=1, le=500)
    verbatim_evidence: Optional[str] = Field(default=None, max_length=500)


class RawGroundedNumber(BaseModel):
    model_config = ConfigDict(extra="ignore")
    value: Optional[float] = Field(default=None)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source_page: Optional[int] = Field(default=None, ge=1, le=500)
    verbatim_evidence: Optional[str] = Field(default=None, max_length=500)


class RawTitleBlock(BaseModel):
    model_config = ConfigDict(extra="ignore")
    part_number: Optional[RawGroundedString] = None
    part_name: Optional[RawGroundedString] = None
    revision: Optional[RawGroundedString] = None
    quantity: Optional[RawGroundedNumber] = None
    units: Optional[RawGroundedString] = None


def _nonpositive_to_none(v: Any) -> Any:
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v <= 0:
        return None
    return v


class RawMaterialSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    material_family: Optional[
        Literal["aluminum", "carbon_steel", "stainless_steel", "titanium", "copper_brass", "other"]
    ] = None
    alloy: Optional[str] = Field(default=None, max_length=250)
    spec: Optional[str] = Field(default=None, max_length=250)
    thickness_mm: Optional[float] = Field(default=None, gt=0, le=500)
    thickness_raw: Optional[str] = Field(default=None, max_length=200)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source_page: Optional[int] = Field(default=None, ge=1, le=500)
    verbatim_evidence: Optional[str] = Field(default=None, max_length=500)

    @field_validator("thickness_mm", mode="before")
    @classmethod
    def _coerce_thickness(cls, v: Any) -> Any:
        return _nonpositive_to_none(v)


class RawFormingSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    bend_count: Optional[int] = Field(default=None, ge=0, le=500)
    bend_notes: Optional[str] = Field(default=None, max_length=500)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source_page: Optional[int] = Field(default=None, ge=1, le=500)
    verbatim_evidence: Optional[str] = Field(default=None, max_length=500)


class RawWeldCallout(BaseModel):
    model_config = ConfigDict(extra="ignore")
    process: Literal["MIG", "TIG", "fiber_laser", "other"] = "MIG"
    weld_size_mm: Optional[float] = Field(default=None, gt=0, le=100)
    weld_length_mm: Optional[float] = Field(default=None, gt=0, le=100_000)
    callout_text: str = Field(..., min_length=1, max_length=400)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source_page: Optional[int] = Field(default=None, ge=1, le=500)
    verbatim_evidence: Optional[str] = Field(default=None, max_length=500)

    @field_validator("weld_size_mm", "weld_length_mm", mode="before")
    @classmethod
    def _coerce_weld_nums(cls, v: Any) -> Any:
        return _nonpositive_to_none(v)


class RawHardwareCallout(BaseModel):
    model_config = ConfigDict(extra="ignore")
    manufacturer: Optional[str] = Field(default=None, max_length=120)
    mpn: Optional[str] = Field(default=None, max_length=120)
    description: str = Field(..., min_length=1, max_length=300)
    quantity_per_part: Optional[float] = Field(default=None, gt=0, le=100_000)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source_page: Optional[int] = Field(default=None, ge=1, le=500)
    verbatim_evidence: Optional[str] = Field(default=None, max_length=500)

    @field_validator("quantity_per_part", mode="before")
    @classmethod
    def _coerce_qty(cls, v: Any) -> Any:
        return _nonpositive_to_none(v)


class RawOutsideProcess(BaseModel):
    model_config = ConfigDict(extra="ignore")
    process_name: str = Field(..., min_length=1, max_length=200)
    spec: Optional[str] = Field(default=None, max_length=200)
    nadcap_implied: bool = False
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source_page: Optional[int] = Field(default=None, ge=1, le=500)
    verbatim_evidence: Optional[str] = Field(default=None, max_length=500)


class RawGdtCallout(BaseModel):
    model_config = ConfigDict(extra="ignore")
    callout_text: str = Field(..., min_length=1, max_length=400)
    tightest_tolerance_mm: Optional[float] = Field(default=None, gt=0, le=50)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source_page: Optional[int] = Field(default=None, ge=1, le=500)
    verbatim_evidence: Optional[str] = Field(default=None, max_length=500)

    @field_validator("tightest_tolerance_mm", mode="before")
    @classmethod
    def _coerce_tol(cls, v: Any) -> Any:
        return _nonpositive_to_none(v)


class RawComplianceCue(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: Literal["itar_ear_cui", "dfars_specialty_metals", "as9102_fai", "nadcap", "other"] = "other"
    source_page: Optional[int] = Field(default=None, ge=1, le=500)
    verbatim_evidence: str = Field(..., min_length=1, max_length=400)


class RawDrawingExtraction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    drawing_legible: bool = False
    title_block: RawTitleBlock = Field(default_factory=RawTitleBlock)
    material: Optional[RawMaterialSpec] = None
    forming: Optional[RawFormingSpec] = None
    welds: list[RawWeldCallout] = Field(default_factory=list, max_length=250)
    hardware: list[RawHardwareCallout] = Field(default_factory=list, max_length=250)
    outside_processes: list[RawOutsideProcess] = Field(default_factory=list, max_length=100)
    gdt_and_tolerances: list[RawGdtCallout] = Field(default_factory=list, max_length=200)
    compliance_cues: list[RawComplianceCue] = Field(default_factory=list, max_length=100)


# ---------------------------------------------------------------------------
# PDF slicing & native text reading (bounded, pure Python via pypdf)
# ---------------------------------------------------------------------------


@dataclass
class BoundedPdfPayload:
    pdf_bytes: bytes
    total_pages: int
    pages_analyzed: int
    page_texts: dict[int, str]
    truncated_pages: bool


def slice_pdf_pages(pdf_bytes: bytes, *, max_pages: int = AI_MAX_PAGES) -> BoundedPdfPayload:
    """Validate and slice a PDF to at most ``max_pages`` pages, extracting native page text."""
    if not pdf_bytes or len(pdf_bytes) > AI_MAX_PDF_BYTES:
        raise HTTPException(413, TOO_LARGE_DETAIL)
    cap = max(1, min(int(max_pages), AI_MAX_PAGES))
    try:
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(io.BytesIO(pdf_bytes))
        if reader.is_encrypted:
            raise HTTPException(422, UNREADABLE_PDF_DETAIL)
        total_pages = len(reader.pages)
        if total_pages < 1:
            raise HTTPException(422, UNREADABLE_PDF_DETAIL)
        pages_analyzed = min(total_pages, cap)
        page_texts: dict[int, str] = {}
        for idx in range(pages_analyzed):
            try:
                txt = reader.pages[idx].extract_text() or ""
            except Exception:
                txt = ""
            page_texts[idx + 1] = txt[:40_000]

        if total_pages > cap:
            writer = PdfWriter()
            for idx in range(pages_analyzed):
                writer.add_page(reader.pages[idx])
            out = io.BytesIO()
            writer.write(out)
            bounded_bytes = out.getvalue()
            if len(bounded_bytes) > AI_MAX_PDF_BYTES:
                raise HTTPException(413, TOO_LARGE_DETAIL)
        else:
            bounded_bytes = pdf_bytes

        return BoundedPdfPayload(
            pdf_bytes=bounded_bytes,
            total_pages=total_pages,
            pages_analyzed=pages_analyzed,
            page_texts=page_texts,
            truncated_pages=total_pages > cap,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Could not parse PDF for AI extraction: %s", type(exc).__name__)
        raise HTTPException(422, UNREADABLE_PDF_DETAIL) from exc


# ---------------------------------------------------------------------------
# Quadruple fail-closed export-control gate
# ---------------------------------------------------------------------------


def assert_drawing_ai_allowed(
    db: Session,
    *,
    company_id: int,
    quote: FabricationQuote,
    file_row: FabricationQuoteFile,
    files: list[dict[str, Any]],
    plan: QuotePlan,
    page_texts: dict[int, str],
    confirm_non_export_controlled: bool,
) -> dict[str, Any]:
    """Enforce all 4 fail-closed export-control gates before any PDF byte leaves the boundary."""
    # Gate 1: Company AI egress kill switch
    if not llm_client.ai_egress_allowed(company_id):
        raise HTTPException(403, AI_EGRESS_OFF_DETAIL)

    # Gate 2: Controlled customer & former-name check (fail closed on any DB error)
    try:
        controlled = export_control_service.controlled_customers(db, company_id)
        if quote.customer_id is not None and quote.customer_id in controlled:
            raise HTTPException(403, CONTROLLED_CUSTOMER_DETAIL)
        if controlled:
            controlled_ids = list(controlled.keys())
            former_map = export_control_service.customer_former_names(db, company_id, controlled_ids)
            current_rows = (
                db.query(Customer.id, Customer.name, Customer.code)
                .filter(Customer.company_id == company_id, Customer.id.in_(controlled_ids))
                .all()
            )
            forbidden_names: set[str] = set()
            for crow in current_rows:
                for val in (crow.name, crow.code):
                    norm = export_control_service.normalize_customer_key(val)
                    if len(norm) >= 4:
                        forbidden_names.add(norm)
            for names in former_map.values():
                for n in names:
                    if len(n) >= 4:
                        forbidden_names.add(n)
            haystack = export_control_service.normalize_customer_key(f"{quote.title or ''} {file_row.file_name or ''}")
            for fname in forbidden_names:
                if fname and fname in haystack:
                    raise HTTPException(403, CONTROLLED_CUSTOMER_DETAIL)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Export-control customer check failed (fail-closed): %s", exc)
        raise HTTPException(403, CONTROLLED_CUSTOMER_DETAIL) from exc

    # Gate 3: Package L3 triage + live native PDF text scan for ITAR/EAR/CUI/Distribution Statement cues
    triage = evaluate_intake_triage(files, plan, quote_title=quote.title)
    if triage.get("cloud_ai_blocked"):
        raise HTTPException(403, EXPORT_CONTROL_CUE_DETAIL)
    for text in [quote.title or "", file_row.file_name or "", *page_texts.values()]:
        if text and _EXPORT_CONTROL_CUE_RE.search(text):
            raise HTTPException(403, EXPORT_CONTROL_CUE_DETAIL)

    # Gate 4: Explicit human attestation when quote has no customer assigned yet
    unassigned_warning = False
    if quote.customer_id is None:
        if not confirm_non_export_controlled:
            raise HTTPException(422, UNASSIGNED_CUSTOMER_CONFIRM_DETAIL)
        unassigned_warning = True

    return {
        "egress_allowed": True,
        "customer_cleared": quote.customer_id is not None,
        "unassigned_customer_attested": unassigned_warning,
        "triage_level": triage.get("triage_level"),
    }


# ---------------------------------------------------------------------------
# Anthropic request builder (fingerprinted by test_prompt_drift_guard.py)
# ---------------------------------------------------------------------------


def build_drawing_extract_request(pdf_bytes: bytes) -> dict[str, Any]:
    """Deterministic model-visible request parts. System + tool are cached; only PDF varies."""
    return {
        "system": [
            {
                "type": "text",
                "text": FABRICATION_QUOTE_DRAWING_EXTRACT_PROMPT.text,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "tools": [FABRICATION_QUOTE_DRAWING_TOOL],
        "tool_choice": {"type": "tool", "name": FABRICATION_QUOTE_DRAWING_TOOL_NAME},
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": base64.standard_b64encode(pdf_bytes).decode("ascii"),
                        },
                    },
                    {"type": "text", "text": FABRICATION_QUOTE_DRAWING_USER_INSTRUCTION},
                ],
            }
        ],
    }


def _extract_tool_input(response: Any) -> Optional[Any]:
    for block in getattr(response, "content", None) or []:
        if (
            getattr(block, "type", None) == "tool_use"
            and getattr(block, "name", None) == FABRICATION_QUOTE_DRAWING_TOOL_NAME
        ):
            return getattr(block, "input", None)
    return None


@dataclass
class RawAiDrawingReply:
    extraction: RawDrawingExtraction
    model: str
    tier: str
    prompt_version: str
    input_tokens: int
    output_tokens: int
    cache_creation_tokens: int
    cache_read_tokens: int
    estimated_cost_usd: Optional[str]
    latency_ms: int


def _clamp_str(value: Any, max_len: int) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len]


def _clamp_confidence(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if num > 1.0 and num <= 100.0:
        num = num / 100.0
    return max(0.0, min(1.0, num))


def _clamp_page(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = int(float(value))
    except (TypeError, ValueError):
        return None
    return num if 1 <= num <= 500 else None


def _clamp_pos_float(value: Any, max_val: float) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num <= 0 or num > max_val:
        return None
    return num


def _clamp_nonneg_int(value: Any, max_val: int) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    return num if 0 <= num <= max_val else None


def _norm_material_family(value: Any) -> Optional[str]:
    if value is None:
        return None
    raw = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if not raw:
        return None
    valid = {"aluminum", "carbon_steel", "stainless_steel", "titanium", "copper_brass", "other"}
    if raw in valid:
        return raw
    if any(k in raw for k in ("stainless", "cres", "304", "316", "17_4", "15_5", "ss")):
        return "stainless_steel"
    if any(k in raw for k in ("alum", "6061", "5052", "7075", "2024", "3003")):
        return "aluminum"
    if any(k in raw for k in ("titan", "ti_6", "ti6")):
        return "titanium"
    if any(k in raw for k in ("copper", "brass", "bronze", "c110", "c260", "c360")):
        return "copper_brass"
    if any(k in raw for k in ("steel", "a36", "a500", "a1008", "a1011", "crs", "hrs", "hrpo", "crpo", "mild", "iron")):
        return "carbon_steel"
    return "other"


def _norm_weld_process(value: Any) -> str:
    if value is None:
        return "MIG"
    raw = str(value).strip().lower()
    if raw in ("mig", "gmaw", "fcaw", "wire"):
        return "MIG"
    if raw in ("tig", "gtaw"):
        return "TIG"
    if "laser" in raw:
        return "fiber_laser"
    return "other"


def _norm_compliance_code(value: Any) -> str:
    raw = str(value or "").strip().lower()
    valid = {"itar_ear_cui", "dfars_specialty_metals", "as9102_fai", "nadcap", "other"}
    if raw in valid:
        return raw
    if any(k in raw for k in ("itar", "ear", "cui", "export")):
        return "itar_ear_cui"
    if "dfars" in raw:
        return "dfars_specialty_metals"
    if "9102" in raw or "fai" in raw:
        return "as9102_fai"
    if "nadcap" in raw:
        return "nadcap"
    return "other"


def _sanitize_grounded_string(item: Any) -> Optional[dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    return {
        "value": _clamp_str(item.get("value"), 300),
        "confidence": _clamp_confidence(item.get("confidence")),
        "source_page": _clamp_page(item.get("source_page")),
        "verbatim_evidence": _clamp_str(item.get("verbatim_evidence"), 500),
    }


def _sanitize_grounded_number(item: Any) -> Optional[dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    raw_val = item.get("value")
    num_val: Optional[float] = None
    if raw_val is not None and not isinstance(raw_val, bool):
        try:
            num_val = float(raw_val)
        except (TypeError, ValueError):
            num_val = None
    return {
        "value": num_val,
        "confidence": _clamp_confidence(item.get("confidence")),
        "source_page": _clamp_page(item.get("source_page")),
        "verbatim_evidence": _clamp_str(item.get("verbatim_evidence"), 500),
    }


def sanitize_raw_tool_input(raw_tool: Any) -> Any:
    """Normalize benign LLM formatting quirks (over-long strings, null lists/confidences,
    enum aliases, >50 weld callouts on multi-page packets) without fabricating missing claims.

    Non-dict payloads are returned untouched so Pydantic validation still fails closed (502).
    """
    if not isinstance(raw_tool, dict):
        return raw_tool

    tb_raw = raw_tool.get("title_block")
    tb_clean: dict[str, Any] = {}
    if isinstance(tb_raw, dict):
        for k in ("part_number", "part_name", "revision", "units"):
            tb_clean[k] = _sanitize_grounded_string(tb_raw.get(k))
        tb_clean["quantity"] = _sanitize_grounded_number(tb_raw.get("quantity"))

    mat_raw = raw_tool.get("material")
    mat_clean: Optional[dict[str, Any]] = None
    if isinstance(mat_raw, dict):
        mat_clean = {
            "material_family": _norm_material_family(mat_raw.get("material_family")),
            "alloy": _clamp_str(mat_raw.get("alloy"), 250),
            "spec": _clamp_str(mat_raw.get("spec"), 250),
            "thickness_mm": _clamp_pos_float(mat_raw.get("thickness_mm"), 500.0),
            "thickness_raw": _clamp_str(mat_raw.get("thickness_raw"), 200),
            "confidence": _clamp_confidence(mat_raw.get("confidence")),
            "source_page": _clamp_page(mat_raw.get("source_page")),
            "verbatim_evidence": _clamp_str(mat_raw.get("verbatim_evidence"), 500),
        }

    form_raw = raw_tool.get("forming")
    form_clean: Optional[dict[str, Any]] = None
    if isinstance(form_raw, dict):
        form_clean = {
            "bend_count": _clamp_nonneg_int(form_raw.get("bend_count"), 500),
            "bend_notes": _clamp_str(form_raw.get("bend_notes"), 500),
            "confidence": _clamp_confidence(form_raw.get("confidence")),
            "source_page": _clamp_page(form_raw.get("source_page")),
            "verbatim_evidence": _clamp_str(form_raw.get("verbatim_evidence"), 500),
        }

    welds_clean: list[dict[str, Any]] = []
    for w in (raw_tool.get("welds") or [])[:250]:
        if not isinstance(w, dict):
            continue
        callout = _clamp_str(w.get("callout_text"), 400)
        if not callout:
            continue
        welds_clean.append(
            {
                "process": _norm_weld_process(w.get("process")),
                "weld_size_mm": _clamp_pos_float(w.get("weld_size_mm"), 100.0),
                "weld_length_mm": _clamp_pos_float(w.get("weld_length_mm"), 100_000.0),
                "callout_text": callout,
                "confidence": _clamp_confidence(w.get("confidence")),
                "source_page": _clamp_page(w.get("source_page")),
                "verbatim_evidence": _clamp_str(w.get("verbatim_evidence"), 500),
            }
        )

    hw_clean: list[dict[str, Any]] = []
    for h in (raw_tool.get("hardware") or [])[:250]:
        if not isinstance(h, dict):
            continue
        desc = _clamp_str(h.get("description") or h.get("mpn"), 300)
        if not desc:
            continue
        hw_clean.append(
            {
                "manufacturer": _clamp_str(h.get("manufacturer"), 120),
                "mpn": _clamp_str(h.get("mpn"), 120),
                "description": desc,
                "quantity_per_part": _clamp_pos_float(h.get("quantity_per_part"), 100_000.0),
                "confidence": _clamp_confidence(h.get("confidence")),
                "source_page": _clamp_page(h.get("source_page")),
                "verbatim_evidence": _clamp_str(h.get("verbatim_evidence"), 500),
            }
        )

    outside_clean: list[dict[str, Any]] = []
    for op in (raw_tool.get("outside_processes") or [])[:100]:
        if not isinstance(op, dict):
            continue
        pname = _clamp_str(op.get("process_name"), 200)
        if not pname:
            continue
        outside_clean.append(
            {
                "process_name": pname,
                "spec": _clamp_str(op.get("spec"), 200),
                "nadcap_implied": bool(op.get("nadcap_implied")) if op.get("nadcap_implied") is not None else False,
                "confidence": _clamp_confidence(op.get("confidence")),
                "source_page": _clamp_page(op.get("source_page")),
                "verbatim_evidence": _clamp_str(op.get("verbatim_evidence"), 500),
            }
        )

    gdt_clean: list[dict[str, Any]] = []
    for g in (raw_tool.get("gdt_and_tolerances") or [])[:200]:
        if not isinstance(g, dict):
            continue
        callout = _clamp_str(g.get("callout_text"), 400)
        if not callout:
            continue
        gdt_clean.append(
            {
                "callout_text": callout,
                "tightest_tolerance_mm": _clamp_pos_float(g.get("tightest_tolerance_mm"), 50.0),
                "confidence": _clamp_confidence(g.get("confidence")),
                "source_page": _clamp_page(g.get("source_page")),
                "verbatim_evidence": _clamp_str(g.get("verbatim_evidence"), 500),
            }
        )

    cues_clean: list[dict[str, Any]] = []
    for c in (raw_tool.get("compliance_cues") or [])[:100]:
        if not isinstance(c, dict):
            continue
        ev = _clamp_str(c.get("verbatim_evidence"), 400)
        if not ev:
            continue
        cues_clean.append(
            {
                "code": _norm_compliance_code(c.get("code")),
                "source_page": _clamp_page(c.get("source_page")),
                "verbatim_evidence": ev,
            }
        )

    return {
        "drawing_legible": (
            bool(raw_tool.get("drawing_legible")) if raw_tool.get("drawing_legible") is not None else False
        ),
        "title_block": tb_clean,
        "material": mat_clean,
        "forming": form_clean,
        "welds": welds_clean,
        "hardware": hw_clean,
        "outside_processes": outside_clean,
        "gdt_and_tolerances": gdt_clean,
        "compliance_cues": cues_clean,
    }


def request_ai_drawing_extraction(
    pdf_bytes: bytes,
    *,
    company_id: int,
    escalate_reasoning: bool = False,
) -> RawAiDrawingReply:
    """Invoke Claude via ``run_llm_task`` and validate the forced tool reply."""
    req = build_drawing_extract_request(pdf_bytes)
    ctx = LLMTaskContext(
        task=AI_TASK,
        input_chars=0,
        has_pdf_document=True,
        max_output_tokens=AI_MAX_OUTPUT_TOKENS,
        metadata={"escalate_reasoning": bool(escalate_reasoning)},
    )
    try:
        res = llm_client.run_llm_task(
            ctx,
            messages=req["messages"],
            system=req["system"],
            tools=req["tools"],
            tool_choice=req["tool_choice"],
            max_tokens=AI_MAX_OUTPUT_TOKENS,
            company_id=company_id,
            feature=AI_FEATURE,
            prompt_version=FABRICATION_QUOTE_DRAWING_EXTRACT_PROMPT.version,
            timeout=AI_TIMEOUT_SECONDS,
            max_retries=AI_MAX_RETRIES,
        )
    except llm_client.LLMEgressDisabledError as exc:
        raise HTTPException(403, AI_EGRESS_OFF_DETAIL) from exc
    except llm_client.LLMNotConfiguredError as exc:
        raise HTTPException(503, NOT_CONFIGURED_DETAIL) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI blueprint extraction failed: %s", type(exc).__name__)
        raise HTTPException(502, AI_FAILED_DETAIL) from exc

    raw_tool = _extract_tool_input(res.raw_response)
    sanitized = sanitize_raw_tool_input(raw_tool)
    try:
        parsed = RawDrawingExtraction.model_validate(sanitized)
    except ValidationError as exc:
        stop_reason = getattr(res.raw_response, "stop_reason", None)
        err_locs = [f"{'.'.join(str(p) for p in e.get('loc', ()))}:{e.get('type')}" for e in exc.errors()[:8]]
        logger.warning(
            "AI blueprint extraction failed validation (%d errors, stop_reason=%s, fields=%s)",
            len(exc.errors()),
            stop_reason,
            ",".join(err_locs),
        )
        raise HTTPException(502, AI_BAD_REPLY_DETAIL) from exc

    return RawAiDrawingReply(
        extraction=parsed,
        model=res.model,
        tier=res.tier,
        prompt_version=FABRICATION_QUOTE_DRAWING_EXTRACT_PROMPT.version,
        input_tokens=res.input_tokens,
        output_tokens=res.output_tokens,
        cache_creation_tokens=res.cache_creation_tokens,
        cache_read_tokens=res.cache_read_tokens,
        estimated_cost_usd=str(res.estimated_cost_usd) if res.estimated_cost_usd is not None else None,
        latency_ms=res.latency_ms,
    )


# ---------------------------------------------------------------------------
# Multi-signal grounding & conformal abstention engine (pure deterministic)
# ---------------------------------------------------------------------------


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) >= 2}


def _check_grounding(
    *,
    confidence: float,
    source_page: Optional[int],
    verbatim_evidence: Optional[str],
    page_texts: dict[int, str],
    pages_analyzed: int,
    threshold: float,
) -> tuple[Literal["proposed", "abstained"], Optional[str]]:
    """Verify page bounds, evidence presence, confidence threshold, and native-text token overlap."""
    if confidence < threshold:
        return "abstained", f"low_confidence ({confidence:.2f} < {threshold:.2f})"
    if source_page is None or source_page < 1 or source_page > pages_analyzed:
        return "abstained", "missing_or_out_of_range_page"
    ev = (verbatim_evidence or "").strip()
    if not ev:
        return "abstained", "missing_verbatim_evidence"

    # When the PDF page has a readable native text layer, require >= 50% token grounding.
    native_text = (page_texts.get(source_page) or "").strip()
    if len(native_text) >= 40:
        ev_toks = _tokens(ev)
        if ev_toks:
            page_toks = _tokens(native_text)
            overlap = len(ev_toks & page_toks) / len(ev_toks)
            if overlap < 0.50:
                return "abstained", f"ungrounded_against_pdf_text (overlap={overlap:.2f})"
    return "proposed", None


def ground_and_abstain_extraction(
    raw: RawDrawingExtraction,
    *,
    page_texts: dict[int, str],
    pages_analyzed: int,
    cad_thicknesses_mm: list[float] | None = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> dict[str, Any]:
    """Run multi-signal grounding, CAD cross-checking, and conformal abstention."""
    abstained_fields: list[dict[str, Any]] = []
    cad_conflicts: list[dict[str, Any]] = []
    warnings: list[str] = []

    if not raw.drawing_legible:
        warnings.append("Model reported drawing is not reliably legible; all extracted fields require manual entry.")

    def eval_field(
        field_path: str,
        value: Any,
        confidence: float,
        source_page: Optional[int],
        verbatim_evidence: Optional[str],
        *,
        always_confirm: bool = False,
    ) -> dict[str, Any]:
        if value is None:
            return {
                "value": None,
                "status": "unknown",
                "confidence": round(confidence, 3),
                "source_page": source_page,
                "verbatim_evidence": verbatim_evidence,
                "abstention_reason": None,
                "requires_human_confirmation": always_confirm,
            }
        status, reason = _check_grounding(
            confidence=confidence,
            source_page=source_page,
            verbatim_evidence=verbatim_evidence,
            page_texts=page_texts,
            pages_analyzed=pages_analyzed,
            threshold=confidence_threshold,
        )
        if status == "abstained":
            abstained_fields.append(
                {
                    "field": field_path,
                    "candidate_value": value,
                    "confidence": round(confidence, 3),
                    "reason": reason,
                    "source_page": source_page,
                }
            )
        return {
            "value": value,
            "status": status,
            "confidence": round(confidence, 3),
            "source_page": source_page,
            "verbatim_evidence": (verbatim_evidence or "").strip() or None,
            "abstention_reason": reason,
            "requires_human_confirmation": always_confirm or status == "abstained",
        }

    # 1. Title block (quantity ALWAYS requires human confirmation)
    tb_out: dict[str, Any] = {}
    for fname, always_confirm in (
        ("part_number", False),
        ("part_name", False),
        ("revision", False),
        ("quantity", True),
        ("units", False),
    ):
        item = getattr(raw.title_block, fname, None)
        if item is not None:
            tb_out[fname] = eval_field(
                f"title_block.{fname}",
                item.value,
                item.confidence,
                item.source_page,
                item.verbatim_evidence,
                always_confirm=always_confirm,
            )
        else:
            tb_out[fname] = {
                "value": None,
                "status": "unknown",
                "confidence": 0.0,
                "source_page": None,
                "verbatim_evidence": None,
                "abstention_reason": None,
                "requires_human_confirmation": always_confirm,
            }

    # 2. Material & CAD thickness cross-check
    mat_out: dict[str, Any] | None = None
    if raw.material is not None:
        m = raw.material
        has_any = any(v is not None for v in (m.material_family, m.alloy, m.spec, m.thickness_mm, m.thickness_raw))
        if has_any:
            status, reason = _check_grounding(
                confidence=m.confidence,
                source_page=m.source_page,
                verbatim_evidence=m.verbatim_evidence,
                page_texts=page_texts,
                pages_analyzed=pages_analyzed,
                threshold=confidence_threshold,
            )
            thickness_status = status
            thickness_reason = reason
            if m.thickness_mm is not None and cad_thicknesses_mm:
                nearest_cad = min(cad_thicknesses_mm, key=lambda c: abs(c - m.thickness_mm))
                rel_diff = abs(m.thickness_mm - nearest_cad) / max(nearest_cad, 1e-6)
                if rel_diff > 0.10:
                    thickness_status = "abstained"
                    thickness_reason = f"cad_thickness_conflict (AI={m.thickness_mm:.3f}mm vs CAD={nearest_cad:.3f}mm)"
                    cad_conflicts.append(
                        {
                            "field": "material.thickness_mm",
                            "ai_value_mm": m.thickness_mm,
                            "cad_value_mm": nearest_cad,
                            "relative_diff_pct": round(rel_diff * 100.0, 1),
                        }
                    )
                    abstained_fields.append(
                        {
                            "field": "material.thickness_mm",
                            "candidate_value": m.thickness_mm,
                            "confidence": round(m.confidence, 3),
                            "reason": thickness_reason,
                            "source_page": m.source_page,
                        }
                    )
            if status == "abstained":
                abstained_fields.append(
                    {
                        "field": "material",
                        "candidate_value": m.alloy or m.material_family,
                        "confidence": round(m.confidence, 3),
                        "reason": reason,
                        "source_page": m.source_page,
                    }
                )
            mat_out = {
                "material_family": m.material_family,
                "alloy": m.alloy,
                "spec": m.spec,
                "thickness_mm": m.thickness_mm,
                "thickness_raw": m.thickness_raw,
                "status": status,
                "thickness_status": thickness_status,
                "confidence": round(m.confidence, 3),
                "source_page": m.source_page,
                "verbatim_evidence": (m.verbatim_evidence or "").strip() or None,
                "abstention_reason": reason or thickness_reason,
                "requires_human_confirmation": True,
            }

    # 3. Forming / bends
    forming_out: dict[str, Any] | None = None
    if raw.forming is not None and (raw.forming.bend_count is not None or raw.forming.bend_notes):
        f = raw.forming
        status, reason = _check_grounding(
            confidence=f.confidence,
            source_page=f.source_page,
            verbatim_evidence=f.verbatim_evidence,
            page_texts=page_texts,
            pages_analyzed=pages_analyzed,
            threshold=confidence_threshold,
        )
        if status == "abstained":
            abstained_fields.append(
                {
                    "field": "forming",
                    "candidate_value": f.bend_count,
                    "confidence": round(f.confidence, 3),
                    "reason": reason,
                    "source_page": f.source_page,
                }
            )
        forming_out = {
            "bend_count": f.bend_count,
            "bend_notes": f.bend_notes,
            "status": status,
            "confidence": round(f.confidence, 3),
            "source_page": f.source_page,
            "verbatim_evidence": (f.verbatim_evidence or "").strip() or None,
            "abstention_reason": reason,
            "requires_human_confirmation": True,
        }

    # 4. Welds (ALWAYS require human confirmation)
    welds_out: list[dict[str, Any]] = []
    for idx, w in enumerate(raw.welds):
        status, reason = _check_grounding(
            confidence=w.confidence,
            source_page=w.source_page,
            verbatim_evidence=w.verbatim_evidence,
            page_texts=page_texts,
            pages_analyzed=pages_analyzed,
            threshold=confidence_threshold,
        )
        if status == "abstained":
            abstained_fields.append(
                {
                    "field": f"welds.{idx}",
                    "candidate_value": w.callout_text,
                    "confidence": round(w.confidence, 3),
                    "reason": reason,
                    "source_page": w.source_page,
                }
            )
        welds_out.append(
            {
                "process": w.process,
                "weld_size_mm": w.weld_size_mm,
                "weld_length_mm": w.weld_length_mm,
                "callout_text": w.callout_text,
                "status": status,
                "confidence": round(w.confidence, 3),
                "source_page": w.source_page,
                "verbatim_evidence": (w.verbatim_evidence or "").strip() or None,
                "abstention_reason": reason,
                "requires_human_confirmation": True,
            }
        )

    # 5. Hardware callouts
    hw_out: list[dict[str, Any]] = []
    for idx, h in enumerate(raw.hardware):
        status, reason = _check_grounding(
            confidence=h.confidence,
            source_page=h.source_page,
            verbatim_evidence=h.verbatim_evidence,
            page_texts=page_texts,
            pages_analyzed=pages_analyzed,
            threshold=confidence_threshold,
        )
        if status == "abstained":
            abstained_fields.append(
                {
                    "field": f"hardware.{idx}",
                    "candidate_value": h.mpn or h.description,
                    "confidence": round(h.confidence, 3),
                    "reason": reason,
                    "source_page": h.source_page,
                }
            )
        hw_out.append(
            {
                "manufacturer": h.manufacturer,
                "mpn": h.mpn,
                "description": h.description,
                "quantity_per_part": h.quantity_per_part,
                "status": status,
                "confidence": round(h.confidence, 3),
                "source_page": h.source_page,
                "verbatim_evidence": (h.verbatim_evidence or "").strip() or None,
                "abstention_reason": reason,
                "requires_human_confirmation": True,
            }
        )

    # 6. Outside special processes (ALWAYS require human confirmation)
    out_procs: list[dict[str, Any]] = []
    for idx, op in enumerate(raw.outside_processes):
        status, reason = _check_grounding(
            confidence=op.confidence,
            source_page=op.source_page,
            verbatim_evidence=op.verbatim_evidence,
            page_texts=page_texts,
            pages_analyzed=pages_analyzed,
            threshold=confidence_threshold,
        )
        if status == "abstained":
            abstained_fields.append(
                {
                    "field": f"outside_processes.{idx}",
                    "candidate_value": op.process_name,
                    "confidence": round(op.confidence, 3),
                    "reason": reason,
                    "source_page": op.source_page,
                }
            )
        out_procs.append(
            {
                "process_name": op.process_name,
                "spec": op.spec,
                "nadcap_implied": op.nadcap_implied,
                "status": status,
                "confidence": round(op.confidence, 3),
                "source_page": op.source_page,
                "verbatim_evidence": (op.verbatim_evidence or "").strip() or None,
                "abstention_reason": reason,
                "requires_human_confirmation": True,
            }
        )

    # 7. GD&T & tight tolerances (ALWAYS require human confirmation)
    gdt_out: list[dict[str, Any]] = []
    for idx, g in enumerate(raw.gdt_and_tolerances):
        status, reason = _check_grounding(
            confidence=g.confidence,
            source_page=g.source_page,
            verbatim_evidence=g.verbatim_evidence,
            page_texts=page_texts,
            pages_analyzed=pages_analyzed,
            threshold=confidence_threshold,
        )
        if status == "abstained":
            abstained_fields.append(
                {
                    "field": f"gdt_and_tolerances.{idx}",
                    "candidate_value": g.callout_text,
                    "confidence": round(g.confidence, 3),
                    "reason": reason,
                    "source_page": g.source_page,
                }
            )
        gdt_out.append(
            {
                "callout_text": g.callout_text,
                "tightest_tolerance_mm": g.tightest_tolerance_mm,
                "status": status,
                "confidence": round(g.confidence, 3),
                "source_page": g.source_page,
                "verbatim_evidence": (g.verbatim_evidence or "").strip() or None,
                "abstention_reason": reason,
                "requires_human_confirmation": True,
            }
        )

    # 8. Visual compliance cues (belt-and-suspenders catch on rasterized scans)
    cues_out = [
        {
            "code": c.code,
            "source_page": c.source_page,
            "verbatim_evidence": c.verbatim_evidence.strip(),
        }
        for c in raw.compliance_cues
    ]
    visual_export_control = any(c["code"] == "itar_ear_cui" for c in cues_out)
    if visual_export_control:
        warnings.append(
            "HARD STOP: Visual scan detected an ITAR/EAR/CUI notice inside the rendered drawing. "
            "Do not send further pages to cloud AI; verify export classification immediately."
        )

    return {
        "drawing_legible": raw.drawing_legible,
        "confidence_threshold": confidence_threshold,
        "title_block": tb_out,
        "material": mat_out,
        "forming": forming_out,
        "welds": welds_out,
        "hardware": hw_out,
        "outside_processes": out_procs,
        "gdt_and_tolerances": gdt_out,
        "compliance_cues": cues_out,
        "visual_export_control_detected": visual_export_control,
        "abstained_fields": abstained_fields,
        "cad_conflicts": cad_conflicts,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# HMAC-signed extract token (binds apply to exact server-verified extraction)
# ---------------------------------------------------------------------------


def _hmac_key() -> bytes:
    secret = (settings.SECRET_KEY or "").encode("utf-8")
    return hashlib.sha256(_TOKEN_KEY_LABEL + secret).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def sign_drawing_extract(
    *,
    company_id: int,
    user_id: int,
    quote_id: int,
    file_id: int,
    file_sha256: str,
    model: str,
    prompt_version: str,
    grounded: dict[str, Any],
    now: Optional[float] = None,
) -> str:
    ts = int(now if now is not None else time.time())
    payload = {
        "v": _TOKEN_VERSION,
        "company_id": company_id,
        "user_id": user_id,
        "quote_id": quote_id,
        "file_id": file_id,
        "file_sha256": file_sha256,
        "model": model,
        "prompt_version": prompt_version,
        "exp": ts + TOKEN_TTL_SECONDS,
        "grounded": grounded,
    }
    body = _b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_hmac_key(), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


@dataclass
class VerifiedDrawingExtract:
    grounded: dict[str, Any]
    model: str
    prompt_version: str


def verify_drawing_extract(
    token: str,
    *,
    company_id: int,
    user_id: int,
    quote_id: int,
    file_id: int,
    file_sha256: str,
    now: Optional[float] = None,
) -> VerifiedDrawingExtract:
    if not token or len(token) > TOKEN_MAX_CHARS or token.count(".") != 1:
        raise HTTPException(400, TOKEN_INVALID_DETAIL)
    body, signature = token.split(".")
    expected = hmac.new(_hmac_key(), body.encode("ascii", errors="replace"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(400, TOKEN_INVALID_DETAIL)
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(400, TOKEN_INVALID_DETAIL) from exc
    if (
        payload.get("v") != _TOKEN_VERSION
        or payload.get("company_id") != company_id
        or payload.get("user_id") != user_id
    ):
        raise HTTPException(400, TOKEN_INVALID_DETAIL)
    if int(payload.get("exp") or 0) < int(now if now is not None else time.time()):
        raise HTTPException(409, TOKEN_EXPIRED_DETAIL)
    if (
        payload.get("quote_id") != quote_id
        or payload.get("file_id") != file_id
        or payload.get("file_sha256") != file_sha256
    ):
        raise HTTPException(409, TOKEN_MISMATCH_DETAIL)
    grounded = payload.get("grounded")
    if not isinstance(grounded, dict):
        raise HTTPException(400, TOKEN_INVALID_DETAIL)
    return VerifiedDrawingExtract(
        grounded=grounded,
        model=str(payload.get("model") or ""),
        prompt_version=str(payload.get("prompt_version") or ""),
    )


# ---------------------------------------------------------------------------
# Pure QuotePlan applier (strictly review-gated, preserves reviewed items)
# ---------------------------------------------------------------------------

ApplySection = Literal[
    "title_block",
    "material_note",
    "forming",
    "welds",
    "hardware",
    "outside_processes",
    "gdt_and_tolerances",
]

ALL_APPLY_SECTIONS: tuple[ApplySection, ...] = (
    "title_block",
    "material_note",
    "forming",
    "welds",
    "hardware",
    "outside_processes",
    "gdt_and_tolerances",
)


def apply_grounded_extract_to_plan(
    plan: QuotePlan | dict[str, Any],
    grounded: dict[str, Any],
    *,
    file_id: int,
    file_name: str,
    file_sha256: str,
    sections: list[ApplySection] | None = None,
    target_part_id: Optional[str] = None,
    extractor_version: str = EXTRACTOR_VERSION,
) -> tuple[QuotePlan, dict[str, Any]]:
    """Apply estimator-selected grounded AI findings onto a QuotePlan.

    Invariants:
    - Never applies abstained fields.
    - Never modifies any item with ``evidence.reviewed == True``.
    - Every created/updated item enters with ``evidence.reviewed = False`` and
      ``FieldProvenance(origin="ai_extracted", status="proposed", source_sha256=file_sha256)``.
    """
    base_plan = QuotePlan.model_validate(plan.model_dump() if isinstance(plan, QuotePlan) else plan)
    selected = set(sections if sections is not None else ALL_APPLY_SECTIONS)

    parts = list(base_plan.parts)
    roots = list(base_plan.roots)
    operations = list(base_plan.operations)
    hardware = list(base_plan.hardware)
    assumptions = list(base_plan.assumptions)

    part_ids = {p.id for p in parts}
    root_part_ids = {r.part_id for r in roots}
    op_ids = {o.id for o in operations}
    hw_ids = {h.id for h in hardware}
    assumption_ids = {a.id for a in assumptions}

    prov = FieldProvenance(
        origin="ai_extracted",
        status="proposed",
        extractor_version=extractor_version,
        source_sha256=file_sha256,
    )
    src_base = f"{file_name}; SHA-256 {file_sha256}"

    added_parts = 0
    added_ops = 0
    added_hw = 0
    added_assumptions = 0
    skipped_abstained = len(grounded.get("abstained_fields") or [])

    # Resolve target part (or create an unreviewed part from title block if none exists)
    chosen_part_id = (
        target_part_id if target_part_id and target_part_id in part_ids else (parts[0].id if parts else None)
    )
    tb = grounded.get("title_block") or {}

    if "title_block" in selected:
        pn_obj = tb.get("part_number") or {}
        name_obj = tb.get("part_name") or {}
        rev_obj = tb.get("revision") or {}
        pn = pn_obj.get("value") if pn_obj.get("status") == "proposed" else None
        pname = name_obj.get("value") if name_obj.get("status") == "proposed" else None
        prev = rev_obj.get("value") if rev_obj.get("status") == "proposed" else None
        label = " · ".join(x for x in (pn, pname, f"Rev {prev}" if prev else None) if x)
        if label:
            if chosen_part_id is None:
                chosen_part_id = f"ai-part-pdf-{file_id}"
                if chosen_part_id not in part_ids:
                    parts.append(
                        PartDefinition(
                            id=chosen_part_id,
                            name=label[:300],
                            make_or_buy="make",
                            costing_complete=False,
                            evidence=Evidence(
                                reviewed=False,
                                source=src_base,
                                status="assumption",
                                note=f"AI-extracted title block from {file_name} (p.{pn_obj.get('source_page') or name_obj.get('source_page') or 1}). Verify part number, revision, and quantity.",
                                provenance=prov,
                            ),
                        )
                    )
                    part_ids.add(chosen_part_id)
                    added_parts += 1
                if chosen_part_id not in root_part_ids:
                    roots.append(RootDemand(part_id=chosen_part_id, quantity=Decimal("1")))
                    root_part_ids.add(chosen_part_id)
            else:
                # Only update name if existing part is unreviewed
                for idx, p in enumerate(parts):
                    if p.id == chosen_part_id and not p.evidence.reviewed:
                        parts[idx] = p.model_copy(
                            update={
                                "name": label[:300],
                                "evidence": p.evidence.model_copy(update={"provenance": prov}),
                            }
                        )
                        break

    # Ensure a part anchor exists if we need to attach ops/hardware
    def ensure_part() -> str:
        nonlocal chosen_part_id, added_parts
        if chosen_part_id is not None:
            return chosen_part_id
        chosen_part_id = f"ai-part-pdf-{file_id}"
        if chosen_part_id not in part_ids:
            parts.append(
                PartDefinition(
                    id=chosen_part_id,
                    name=file_name.rsplit(".", 1)[0][:300],
                    make_or_buy="make",
                    costing_complete=False,
                    evidence=Evidence(
                        reviewed=False,
                        source=src_base,
                        status="assumption",
                        note=f"Unreviewed part created for AI drawing extraction from {file_name}.",
                        provenance=prov,
                    ),
                )
            )
            part_ids.add(chosen_part_id)
            added_parts += 1
        if chosen_part_id not in root_part_ids:
            roots.append(RootDemand(part_id=chosen_part_id, quantity=Decimal("1")))
            root_part_ids.add(chosen_part_id)
        return chosen_part_id

    if "material_note" in selected:
        mat = grounded.get("material")
        if mat and mat.get("status") == "proposed":
            aid = f"ai-mat-spec-pdf-{file_id}"
            if aid not in assumption_ids:
                thick_str = (
                    f", thickness {mat['thickness_mm']} mm ({mat.get('thickness_raw') or 'converted'})"
                    if mat.get("thickness_mm") and mat.get("thickness_status") == "proposed"
                    else ""
                )
                assumptions.append(
                    Assumption(
                        id=aid,
                        description=(
                            f"[AI Drawing Spec p.{mat.get('source_page')}] Material: "
                            f"{mat.get('alloy') or mat.get('material_family') or 'unspecified'}"
                            f"{(' (' + mat['spec'] + ')') if mat.get('spec') else ''}{thick_str}. "
                            f"Evidence: \"{mat.get('verbatim_evidence') or ''}\""
                        ),
                        reviewed=False,
                        source=f"{file_name} p.{mat.get('source_page') or 1}",
                    )
                )
                assumption_ids.add(aid)
                added_assumptions += 1

    if "forming" in selected:
        forming = grounded.get("forming")
        if forming and forming.get("status") == "proposed" and forming.get("bend_count") is not None:
            pid = ensure_part()
            oid = f"ai-op-brake-pdf-{file_id}"
            if oid not in op_ids:
                operations.append(
                    OperationLine(
                        id=oid,
                        part_id=pid,
                        name=f"Brake · {forming['bend_count']} bend(s) (AI extract)",
                        process="brake",
                        setup_basis="per_quote",
                        run_basis="per_unit",
                        batch_size=Decimal("1"),
                        recipe=BrakeRecipe(
                            kind="brake",
                            hits=int(forming["bend_count"]),
                            feasibility_reviewed=False,
                        ),
                        evidence=Evidence(
                            reviewed=False,
                            source=f"{src_base} (p.{forming.get('source_page') or 1})",
                            status="assumption",
                            note=(
                                f"AI-extracted bend count ({forming['bend_count']} hits). "
                                f"Notes: {forming.get('bend_notes') or 'none'}. "
                                f"Evidence: \"{forming.get('verbatim_evidence') or ''}\". "
                                "Verify bend sequence, tooling feasibility, and rates."
                            ),
                            provenance=prov,
                        ),
                    )
                )
                op_ids.add(oid)
                added_ops += 1

    if "welds" in selected:
        for idx, w in enumerate(grounded.get("welds") or []):
            if w.get("status") != "proposed":
                continue
            pid = ensure_part()
            oid = f"ai-op-weld-pdf-{file_id}-{idx + 1}"
            if oid in op_ids:
                continue
            proc: Literal["MIG", "TIG", "fiber_laser"] = (
                w["process"] if w.get("process") in ("MIG", "TIG", "fiber_laser") else "MIG"
            )
            operations.append(
                OperationLine(
                    id=oid,
                    part_id=pid,
                    name=f"Weld ({proc}) · {w['callout_text'][:60]}",
                    process="weld",
                    setup_basis="per_quote",
                    run_basis="per_unit",
                    batch_size=Decimal("1"),
                    recipe=WeldRecipe(
                        kind="weld",
                        process=proc,
                        weld_length_mm=(
                            Decimal(str(round(float(w["weld_length_mm"]), 3)))
                            if w.get("weld_length_mm") is not None
                            else None
                        ),
                        weld_size_mm=(
                            Decimal(str(round(float(w["weld_size_mm"]), 3)))
                            if w.get("weld_size_mm") is not None
                            else None
                        ),
                        procedure_reference=w["callout_text"][:500],
                    ),
                    evidence=Evidence(
                        reviewed=False,
                        source=f"{src_base} (p.{w.get('source_page') or 1})",
                        status="assumption",
                        note=(
                            f"AI-extracted weld callout (human confirmation required): \"{w.get('verbatim_evidence') or w['callout_text']}\"."
                        ),
                        provenance=prov,
                    ),
                )
            )
            op_ids.add(oid)
            added_ops += 1

    if "hardware" in selected:
        for idx, h in enumerate(grounded.get("hardware") or []):
            if h.get("status") != "proposed":
                continue
            mpn = (h.get("mpn") or "").strip()
            if not mpn:
                # Without a concrete MPN, record as an unreviewed assumption instead of fabricating an MPN.
                aid = f"ai-hw-note-pdf-{file_id}-{idx + 1}"
                if aid not in assumption_ids:
                    assumptions.append(
                        Assumption(
                            id=aid,
                            description=(
                                f"[AI Hardware Callout p.{h.get('source_page')}] {h['description']} "
                                f"(qty/part: {h.get('quantity_per_part') or '?'}) — confirm exact manufacturer & MPN."
                            ),
                            reviewed=False,
                            source=f"{file_name} p.{h.get('source_page') or 1}",
                        )
                    )
                    assumption_ids.add(aid)
                    added_assumptions += 1
                continue
            pid = ensure_part()
            hid = f"ai-hw-pdf-{file_id}-{idx + 1}"
            if hid in hw_ids:
                continue
            qty_per = Decimal(str(h["quantity_per_part"])) if h.get("quantity_per_part") else Decimal("1")
            hardware.append(
                HardwareLine(
                    id=hid,
                    part_id=pid,
                    manufacturer=(h.get("manufacturer") or "TBD-VERIFY")[:120],
                    mpn=mpn[:120],
                    quantity_per_part=qty_per,
                    evidence=Evidence(
                        reviewed=False,
                        source=f"{src_base} (p.{h.get('source_page') or 1})",
                        status="assumption",
                        note=f"AI-extracted hardware: {h['description']}. Evidence: \"{h.get('verbatim_evidence') or ''}\". Confirm MPN & supplier offer.",
                        provenance=prov,
                    ),
                )
            )
            hw_ids.add(hid)
            added_hw += 1

    if "outside_processes" in selected:
        for idx, op in enumerate(grounded.get("outside_processes") or []):
            if op.get("status") != "proposed":
                continue
            aid = f"ai-outside-pdf-{file_id}-{idx + 1}"
            if aid in assumption_ids:
                continue
            nadcap = " [NADCAP]" if op.get("nadcap_implied") else ""
            spec_str = f" ({op['spec']})" if op.get("spec") else ""
            assumptions.append(
                Assumption(
                    id=aid,
                    description=(
                        f"[AI Outside Process{nadcap} p.{op.get('source_page')}] "
                        f"{op['process_name']}{spec_str}. Evidence: \"{op.get('verbatim_evidence') or ''}\". "
                        "Confirm outside vendor quote, minimum lot charge, and lead time."
                    ),
                    reviewed=False,
                    source=f"{file_name} p.{op.get('source_page') or 1}",
                )
            )
            assumption_ids.add(aid)
            added_assumptions += 1

    if "gdt_and_tolerances" in selected:
        for idx, g in enumerate(grounded.get("gdt_and_tolerances") or []):
            if g.get("status") != "proposed":
                continue
            aid = f"ai-gdt-pdf-{file_id}-{idx + 1}"
            if aid in assumption_ids:
                continue
            tol = f" (tightest: {g['tightest_tolerance_mm']} mm)" if g.get("tightest_tolerance_mm") else ""
            assumptions.append(
                Assumption(
                    id=aid,
                    description=(
                        f"[AI GD&T / Tight Tolerance p.{g.get('source_page')}] "
                        f"{g['callout_text']}{tol}. Evidence: \"{g.get('verbatim_evidence') or ''}\". "
                        "Verify process capability, secondary machining, and CMM inspection."
                    ),
                    reviewed=False,
                    source=f"{file_name} p.{g.get('source_page') or 1}",
                )
            )
            assumption_ids.add(aid)
            added_assumptions += 1

    next_plan = base_plan.model_copy(
        update={
            "parts": parts,
            "roots": roots,
            "operations": operations,
            "hardware": hardware,
            "assumptions": assumptions,
        }
    )
    validated = QuotePlan.model_validate(next_plan.model_dump())
    return validated, {
        "parts_added": added_parts,
        "operations_added": added_ops,
        "hardware_added": added_hw,
        "assumptions_added": added_assumptions,
        "skipped_abstained_count": skipped_abstained,
        "sections_applied": sorted(selected),
    }
