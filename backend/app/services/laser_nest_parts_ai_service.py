"""AI fallback read of a laser nest report's parts table, for PDFs with no text layer (PR 6d, no migration).

The deterministic reader (``laser_nest_parts_table``) reads the parts table from the PDF's text
layer. A scanned / image-only nest PDF has none, so that reader returns no rows. For exactly that
case a planner may press **Read parts with AI** -- in the nest import review or on the backfill
screen -- and this module asks the model to TRANSCRIBE the table. The rules:

* **Explicit action only.** Nothing here runs on upload, on preview or from a GET. The two routes
  that call :func:`read_parts_table_with_ai` are POSTs a person presses.
* **Fail-closed egress.** ``llm_client.ai_egress_allowed`` is checked FIRST: with the company's
  ``allow_ai_egress`` off nothing is read and nothing is sent (403, ``AI_EGRESS_OFF_DETAIL``).
  ``run_llm_task`` checks the switch again on its own.
* **Only a PDF with no text layer.** The bounded child reader runs first; when it finds rows
  the PDF is never sent (409, ``TEXT_LAYER_DETAIL``), and neither is one whose text layer holds no
  parseable table (409, ``TEXT_LAYER_NO_TABLE_DETAIL``) -- the same rule the UI offers the action
  under. A PDF the reader cannot open safely is not sent either. Bytes and pages are capped (``AI_MAX_PDF_BYTES``, ``AI_MAX_PAGES``); the PDF goes to
  the model as a native ``document`` block, the same bounded path the nest field extraction uses.
* **The AI reads text; it never picks a part.** The reply is a forced tool call validated against
  :class:`AiPartsTable`. Each row is rebuilt through ``laser_nest_parts_table.row_from_fields``, so
  the find number and its flags (dash, possibly truncated, ambiguous) come from the transcribed
  Reference text by the text reader's own rules, and the 6a matcher proposes a part only on an
  exact, unique find number on the unit's live BOM.
* **The read writes nothing.** No parts row, no ledger row, no audit row; the call's telemetry is
  the ``ai_usage_events`` row ``run_llm_task`` writes. What was read comes back with a signed
  ``ai_read_token`` (:func:`sign_ai_read`): HMAC over the transcribed table, the caller, the
  company and the exact PDF it read. The import commit and the backfill commit accept AI rows ONLY
  through a token they verify (:func:`verify_ai_read`), so a client can neither invent rows nor
  replay a read of another PDF. Rows saved from it are always ``proposed`` (or ``unmatched``) with
  ``match_source = 'ai'``; a person confirms each one afterwards like any other proposal.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.services import llm_client
from app.services.laser_nest_parts_table import NestReportParse, parse_nest_report_text, row_from_fields
from app.services.llm_model_router import LLMTaskContext
from app.services.prompts.laser_nest_parts import (
    LASER_NEST_PARTS_AI_READ_PROMPT,
    LASER_NEST_PARTS_TOOL,
    LASER_NEST_PARTS_TOOL_NAME,
    LASER_NEST_PARTS_USER_INSTRUCTION,
)

logger = logging.getLogger(__name__)

AI_TASK = "laser_nest_parts_ai_read"
AI_FEATURE = "laser_nest_parts_ai_read"
AI_SOURCE = "ai"
# A nest report is one page of well under a megabyte. Bounded well below the API's own limits.
AI_MAX_PDF_BYTES = 10 * 1024 * 1024
AI_MAX_PAGES = 3
# A real nest table has at most a dozen rows; the parser's own cap is MAX_ROWS.
AI_MAX_ROWS = 60
AI_MAX_OUTPUT_TOKENS = 4096
AI_TIMEOUT_SECONDS = 90.0
AI_MAX_RETRIES = 1
TOKEN_TTL_SECONDS = 2 * 60 * 60
TOKEN_MAX_CHARS = 65_536
_TOKEN_VERSION = 1
_TOKEN_KEY_LABEL = b"werco:laser-nest-parts-ai-read:v1\x00"

AI_EGRESS_OFF_DETAIL = (
    "AI reading is turned off for this company (AI egress is disabled), so the PDF was not sent to the AI. "
    "Enter this nest's parts by hand, or ask an Admin to turn AI egress on."
)
TEXT_LAYER_DETAIL = (
    "This nest PDF's parts table can be read from its text, so it is not sent to the AI. "
    "Use the parts table already shown."
)
TEXT_LAYER_NO_TABLE_DETAIL = (
    "This nest PDF has a text layer, so it is not sent to the AI, but no parts table was found in its "
    "text. Link its parts by hand."
)
TOO_LARGE_DETAIL = "This nest PDF is larger than {mb} MB, so it is not sent to the AI. Enter its parts by hand."
TOO_MANY_PAGES_DETAIL = "This nest PDF has {pages} pages; AI reading takes at most {cap}. Enter its parts by hand."
UNREADABLE_DETAIL = "This nest PDF could not be opened safely, so it is not sent to the AI. Enter its parts by hand."
NOT_CONFIGURED_DETAIL = "AI reading is not set up on this server. Enter this nest's parts by hand."
AI_FAILED_DETAIL = "The AI read of this nest PDF failed. Try again, or enter its parts by hand."
AI_BAD_REPLY_DETAIL = (
    "The AI's reply could not be used, so nothing was read. Try again, or enter this nest's parts by hand."
)
AI_READ_WARNING = (
    "These rows were read by AI from an image of the PDF. Check every row against the PDF; "
    "they are saved as proposals only and each needs a person's confirmation."
)
AI_NO_TABLE_WARNING = "The AI could not read a parts table on this PDF. Enter its parts by hand."

TOKEN_INVALID_DETAIL = "The AI read could not be verified. Read the PDF with AI again."
TOKEN_EXPIRED_DETAIL = "The AI read has expired. Read the PDF with AI again."
TOKEN_MISMATCH_DETAIL = "The AI read was of a different PDF than this one. Read the PDF with AI again."
AI_ROWS_PROPOSED_ONLY_DETAIL = (
    "Rows read by AI are saved as proposals only; confirm each one afterwards on the unmatched-parts worklist. "
    "Send no confirmed or accepted rows with an AI read."
)


# --------------------------------------------------------------------------- #
# The validated reply
# --------------------------------------------------------------------------- #
def _cell(value: Optional[str], limit: int) -> Optional[str]:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text[:limit] or None


class AiPartsRow(BaseModel):
    """One transcribed row. Quantities are bounded like the text parser's regex (7 digits)."""

    model_config = ConfigDict(extra="ignore")

    label_no: int = Field(..., ge=0, le=9999)
    reference: str = Field(..., min_length=1, max_length=255)
    sheet: int = Field(..., ge=0, le=9_999_999)
    total: int = Field(..., ge=0, le=9_999_999)
    missing: int = Field(..., ge=0, le=9_999_999)
    weight: Optional[str] = Field(None, max_length=40)
    dim_x: Optional[str] = Field(None, max_length=40)
    dim_y: Optional[str] = Field(None, max_length=40)

    @field_validator("reference")
    @classmethod
    def _reference(cls, value: str) -> str:
        text = " ".join(value.split())
        if not text:
            raise ValueError("an empty reference")
        return text

    @field_validator("weight", "dim_x", "dim_y")
    @classmethod
    def _short(cls, value: Optional[str]) -> Optional[str]:
        return _cell(value, 40)


class AiPartsTable(BaseModel):
    """The forced tool call's input. Anything outside these bounds is a reply we do not use."""

    model_config = ConfigDict(extra="ignore")

    table_legible: bool
    job: Optional[str] = Field(None, max_length=120)
    cnc_number: Optional[str] = Field(None, max_length=100)
    runs: Optional[int] = Field(None, ge=1, le=999_999)
    rows: List[AiPartsRow] = Field(default_factory=list, max_length=AI_MAX_ROWS)

    @field_validator("job", "cnc_number")
    @classmethod
    def _header(cls, value: Optional[str]) -> Optional[str]:
        return _cell(value, 120)


# --------------------------------------------------------------------------- #
# The model call (the drift guard renders exactly this builder)
# --------------------------------------------------------------------------- #
@dataclass
class AiTableReply:
    table: AiPartsTable
    model: str
    prompt_version: str


def build_ai_request(pdf_bytes: bytes) -> Dict[str, Any]:
    """The request's model-visible parts. System + tool are stable (the cached prefix); only the
    document block varies."""
    return {
        "system": [
            {
                "type": "text",
                "text": LASER_NEST_PARTS_AI_READ_PROMPT.text,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "tools": [LASER_NEST_PARTS_TOOL],
        "tool_choice": {"type": "tool", "name": LASER_NEST_PARTS_TOOL_NAME},
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": base64.standard_b64encode(pdf_bytes).decode(),
                        },
                    },
                    {"type": "text", "text": LASER_NEST_PARTS_USER_INSTRUCTION},
                ],
            }
        ],
    }


def _tool_input(response: Any) -> Optional[Any]:
    for block in getattr(response, "content", None) or []:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == LASER_NEST_PARTS_TOOL_NAME:
            return getattr(block, "input", None)
    return None


def request_ai_table(pdf_bytes: bytes, *, company_id: int) -> AiTableReply:
    """One ``run_llm_task`` call, validated. Raises ``HTTPException`` (502 / 503 / 403); never
    returns an unvalidated value."""
    request = build_ai_request(pdf_bytes)
    try:
        result = llm_client.run_llm_task(
            LLMTaskContext(task=AI_TASK, input_chars=0, has_pdf_document=True, max_output_tokens=AI_MAX_OUTPUT_TOKENS),
            messages=request["messages"],
            system=request["system"],
            tools=request["tools"],
            tool_choice=request["tool_choice"],
            max_tokens=AI_MAX_OUTPUT_TOKENS,
            company_id=company_id,
            feature=AI_FEATURE,
            prompt_version=LASER_NEST_PARTS_AI_READ_PROMPT.version,
            timeout=AI_TIMEOUT_SECONDS,
            max_retries=AI_MAX_RETRIES,
        )
    except llm_client.LLMEgressDisabledError as exc:
        raise HTTPException(status_code=403, detail=AI_EGRESS_OFF_DETAIL) from exc
    except llm_client.LLMNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=NOT_CONFIGURED_DETAIL) from exc
    except Exception as exc:  # noqa: BLE001 - an API failure is a retryable refusal, never a 500
        logger.warning("Laser nest parts AI read failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail=AI_FAILED_DETAIL) from exc
    raw = _tool_input(result.raw_response)
    try:
        table = AiPartsTable.model_validate(raw)
    except ValidationError as exc:
        logger.warning("Laser nest parts AI reply failed validation (%d errors)", len(exc.errors()))
        raise HTTPException(status_code=502, detail=AI_BAD_REPLY_DETAIL) from exc
    return AiTableReply(table=table, model=result.model, prompt_version=LASER_NEST_PARTS_AI_READ_PROMPT.version)


# --------------------------------------------------------------------------- #
# Gates, then the read
# --------------------------------------------------------------------------- #
def assert_ai_egress_allowed(company_id: int) -> None:
    """403 (no read, no call) when the company's AI egress is off. Fails closed."""
    if not llm_client.ai_egress_allowed(company_id):
        raise HTTPException(status_code=403, detail=AI_EGRESS_OFF_DETAIL)


def _reader_limits():
    from app.services.pdf_text_reader import PdfReadLimits

    return PdfReadLimits(
        max_bytes=AI_MAX_PDF_BYTES,
        max_pages=AI_MAX_PAGES,
        max_page_chars=60_000,
        max_total_chars=120_000,
        cpu_seconds=10,
        wall_seconds=20.0,
    )


def text_layer_parse(content: bytes) -> Tuple[NestReportParse, int]:
    """The deterministic read through the bounded child (never in-process pypdf), plus the page
    count. 409 when the PDF cannot be opened safely: an unreadable PDF is never sent to the AI."""
    from app.services.pdf_text_reader import PdfReadError, read_pdf_pages

    try:
        result = read_pdf_pages(content, _reader_limits(), layout=True)
    except PdfReadError as exc:
        if exc.reason == "too_large":
            raise HTTPException(
                status_code=409, detail=TOO_LARGE_DETAIL.format(mb=AI_MAX_PDF_BYTES // (1024 * 1024))
            ) from exc
        raise HTTPException(status_code=409, detail=UNREADABLE_DETAIL) from exc
    except Exception as exc:  # noqa: BLE001 - the reader failing is a refusal, never a 500
        raise HTTPException(status_code=409, detail=UNREADABLE_DETAIL) from exc
    return parse_nest_report_text(result.pages), result.page_count


def assert_no_text_table(parse: NestReportParse) -> None:
    """409 for any PDF with a text layer: only a PDF with NO usable text (scanned / image-only) is
    ever sent. Rows from the text read is the plain case; a text layer the 6a reader could not turn
    into rows is refused too, so a broken text parse is never papered over with AI rows, and the
    server holds exactly the rule the UI offers the action under (``canOfferAiRead``)."""
    if parse.rows:
        raise HTTPException(status_code=409, detail=TEXT_LAYER_DETAIL)
    if parse.text_found:
        raise HTTPException(status_code=409, detail=TEXT_LAYER_NO_TABLE_DETAIL)


def read_parts_table_with_ai(content: bytes, *, company_id: int) -> AiTableReply:
    """The full gated read. Order: egress (nothing touched), byte cap, text layer (bounded child),
    page cap, then the one model call. Writes nothing but the call's usage telemetry."""
    assert_ai_egress_allowed(company_id)
    if len(content) > AI_MAX_PDF_BYTES:
        raise HTTPException(status_code=409, detail=TOO_LARGE_DETAIL.format(mb=AI_MAX_PDF_BYTES // (1024 * 1024)))
    parse, page_count = text_layer_parse(content)
    assert_no_text_table(parse)
    if page_count > AI_MAX_PAGES:
        raise HTTPException(status_code=409, detail=TOO_MANY_PAGES_DETAIL.format(pages=page_count, cap=AI_MAX_PAGES))
    return request_ai_table(content, company_id=company_id)


def parse_from_ai_table(table: AiPartsTable) -> NestReportParse:
    """A :class:`NestReportParse` from the transcribed table, built by the text reader's own row
    rules (find number, flags, per-run quantity, warnings). ``text_found`` stays False: no text
    layer was read."""
    parse = NestReportParse()
    parse.job = table.job
    parse.cnc_number = table.cnc_number
    parse.runs = table.runs
    parse.warn(AI_READ_WARNING)
    if not table.table_legible or not table.rows:
        parse.warn(AI_NO_TABLE_WARNING)
        return parse
    parse.table_found = True
    for index, row in enumerate(table.rows, start=1):  # AiPartsTable caps rows at AI_MAX_ROWS
        parse.rows.append(
            row_from_fields(
                row_index=index,
                label_no=row.label_no,
                reference=row.reference,
                sheet=row.sheet,
                total=row.total,
                missing=row.missing,
                weight_raw=row.weight or "",
                dim_x_raw=row.dim_x or "",
                dim_y_raw=row.dim_y or "",
                runs=table.runs,
                parse=parse,
            )
        )
    if parse.job is None:
        parse.warn("The Job line could not be read.")
    if parse.cnc_number is None:
        parse.warn("The CNC line could not be read.")
    if parse.runs is None:
        parse.warn("The Quantity (runs) could not be read.")
    return parse


# --------------------------------------------------------------------------- #
# The signed hand-back (stateless: the read writes nothing)
# --------------------------------------------------------------------------- #
def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _key() -> bytes:
    from app.core.config import settings

    return hashlib.sha256(_TOKEN_KEY_LABEL + settings.SECRET_KEY.encode("utf-8")).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign_ai_read(
    reply: AiTableReply,
    *,
    binding: Dict[str, Any],
    company_id: int,
    user_id: int,
    now: Optional[float] = None,
) -> str:
    """``<payload>.<hmac>``: the transcribed table bound to the caller, the company, the exact PDF
    (``binding``) and an expiry. Opaque to the client; verified by :func:`verify_ai_read`."""
    payload = {
        "v": _TOKEN_VERSION,
        "company_id": company_id,
        "user_id": user_id,
        "binding": binding,
        "exp": int((now if now is not None else time.time()) + TOKEN_TTL_SECONDS),
        "model": reply.model,
        "prompt_version": reply.prompt_version,
        "table": reply.table.model_dump(mode="json"),
    }
    body = _b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(_key(), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


@dataclass
class VerifiedAiRead:
    table: AiPartsTable
    model: str
    prompt_version: str

    def parse(self) -> NestReportParse:
        return parse_from_ai_table(self.table)

    def audit_extra(self) -> Dict[str, Any]:
        return {"read_by": AI_SOURCE, "ai_model": self.model, "ai_prompt_version": self.prompt_version}


def verify_ai_read(
    token: str,
    *,
    company_id: int,
    user_id: int,
    binding: Dict[str, Any],
    now: Optional[float] = None,
) -> VerifiedAiRead:
    """The table a valid token carries. 400 when it is not one of ours (or not this caller's);
    409 when it expired or was read from a different PDF."""
    if not isinstance(token, str) or len(token) > TOKEN_MAX_CHARS or token.count(".") != 1:
        raise HTTPException(status_code=400, detail=TOKEN_INVALID_DETAIL)
    body, signature = token.split(".")
    expected = hmac.new(_key(), body.encode("ascii", errors="replace"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=400, detail=TOKEN_INVALID_DETAIL)
    try:
        payload = json.loads(_unb64(body))
        table = AiPartsTable.model_validate(payload["table"])
    except (ValueError, KeyError, TypeError, binascii.Error, ValidationError) as exc:
        raise HTTPException(status_code=400, detail=TOKEN_INVALID_DETAIL) from exc
    if payload.get("v") != _TOKEN_VERSION or payload.get("company_id") != company_id:
        raise HTTPException(status_code=400, detail=TOKEN_INVALID_DETAIL)
    if payload.get("user_id") != user_id:
        raise HTTPException(status_code=400, detail=TOKEN_INVALID_DETAIL)
    if int(payload.get("exp") or 0) < (now if now is not None else time.time()):
        raise HTTPException(status_code=409, detail=TOKEN_EXPIRED_DETAIL)
    if payload.get("binding") != binding:
        raise HTTPException(status_code=409, detail=TOKEN_MISMATCH_DETAIL)
    return VerifiedAiRead(
        table=table, model=str(payload.get("model") or ""), prompt_version=str(payload.get("prompt_version") or "")
    )


def import_binding(*, package_sha256: str, source_file: str, source_pages: Optional[List[int]]) -> Dict[str, Any]:
    """What an import-review read is bound to: the uploaded package's bytes and the row's file."""
    return {
        "kind": "import",
        "package_sha256": package_sha256,
        "source_file": source_file.strip(),
        "source_pages": list(source_pages) if source_pages else None,
    }


def backfill_binding(*, laser_nest_id: int, document_id: int, document_sha256: str) -> Dict[str, Any]:
    """What a backfill read is bound to: the nest, its stored PDF and that PDF's bytes."""
    return {
        "kind": "backfill",
        "laser_nest_id": laser_nest_id,
        "document_id": document_id,
        "document_sha256": document_sha256,
    }


def mark_ai_rows(plan: Any) -> Any:
    """Every planned row read by AI: ``match_source = 'ai'`` wherever the matcher (not a person)
    supplied the part, and never confirmed. Mutates and returns ``plan``."""
    from app.models.laser_nest_part import NestPartMatchSource, NestPartStatus

    for row in plan.rows:
        if row.status == NestPartStatus.CONFIRMED.value:
            raise HTTPException(status_code=400, detail=AI_ROWS_PROPOSED_ONLY_DETAIL)
        if row.match_source == NestPartMatchSource.PARSED.value:
            row.match_source = NestPartMatchSource.AI.value
    return plan


# --------------------------------------------------------------------------- #
# Route helpers
# --------------------------------------------------------------------------- #
PACKAGE_ROW_NOT_FOUND_DETAIL = (
    "That nest PDF is not in the uploaded package. Upload the same package the preview read, and pick its row again."
)
PACKAGE_UNREADABLE_DETAIL = "The uploaded package could not be opened. Upload the same package the preview read."


def nest_pdf_from_package(
    content: bytes,
    *,
    filename: str,
    content_type: Optional[str],
    source_file: str,
    source_pages: Optional[List[int]],
) -> bytes:
    """The bytes of ONE nest PDF of an import package, located exactly as the import commit locates
    it: a bare PDF is split by the row's ``source_pages`` (the preview's deterministic names), a ZIP
    is unpacked under the zip-bomb caps and ``source_file`` resolved inside it (no traversal).
    Raises 400 when the row is not in the package."""
    import os
    import tempfile
    from pathlib import Path

    from app.services.laser_nest_pdf_split_service import is_bare_pdf_upload, segment_file_name, split_pdf_segments
    from app.services.laser_nest_service import LaserZipLimitError, extract_laser_nest_zip_within_limits

    source = (source_file or "").strip()
    if not source:
        raise HTTPException(status_code=400, detail=PACKAGE_ROW_NOT_FOUND_DETAIL)
    with tempfile.TemporaryDirectory() as work:
        upload_path = os.path.join(work, "upload" + (".pdf" if filename.lower().endswith(".pdf") else ".zip"))
        with open(upload_path, "wb") as handle:
            handle.write(content)
        package_dir = os.path.join(work, "package")
        try:
            if is_bare_pdf_upload(filename, content_type):
                pages = [int(page) for page in (source_pages or [])]
                if not pages or segment_file_name(pages) != source:
                    raise HTTPException(status_code=400, detail=PACKAGE_ROW_NOT_FOUND_DETAIL)
                os.makedirs(package_dir, exist_ok=True)
                split_pdf_segments(upload_path, [pages], package_dir)
            else:
                extract_laser_nest_zip_within_limits(upload_path, package_dir)
        except HTTPException:
            raise
        except (LaserZipLimitError, ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=PACKAGE_UNREADABLE_DETAIL) from exc
        except Exception as exc:  # noqa: BLE001 - a corrupt archive (BadZipFile) is a 400, never a 500
            raise HTTPException(status_code=400, detail=PACKAGE_UNREADABLE_DETAIL) from exc
        root = Path(package_dir).resolve()
        target = (root / source).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=PACKAGE_ROW_NOT_FOUND_DETAIL) from exc
        if not target.is_file() or target.suffix.lower() != ".pdf":
            raise HTTPException(status_code=400, detail=PACKAGE_ROW_NOT_FOUND_DETAIL)
        if target.stat().st_size > AI_MAX_PDF_BYTES:
            raise HTTPException(status_code=409, detail=TOO_LARGE_DETAIL.format(mb=AI_MAX_PDF_BYTES // (1024 * 1024)))
        return target.read_bytes()


def matched_preview(
    db: Any,
    *,
    company_id: int,
    parse: NestReportParse,
    unit_part_id: Optional[int],
    units: Optional[int],
    extracted_cnc: Optional[str] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    """``(parts_table, quantity_warnings)`` for an AI read: the 6a matcher's proposals folded into
    the parse, exactly as the backfill preview builds them. Reads only. ``unit_part_id`` must be a
    live part of the company (404)."""
    from app.services.laser_nest_parts_matcher import NestMatchInput, match_nests, resolve_unit
    from app.services.laser_nest_parts_service import UNIT_NOT_FOUND_DETAIL, merge_matches, parts_table_preview_dict

    if unit_part_id is not None and resolve_unit(db, company_id, unit_part_id) is None:
        raise HTTPException(status_code=404, detail=UNIT_NOT_FOUND_DETAIL)
    table = parts_table_preview_dict(parse, extracted_cnc)
    if not parse.rows:
        return table, []
    result = match_nests(
        db,
        company_id=company_id,
        nests=[NestMatchInput(key="ai", job=parse.job, rows=parse.rows)],
        unit_part_id=unit_part_id,
        units=units,
    )
    nest_result = result["nests"]["ai"]
    table["rows"] = merge_matches(table["rows"], nest_result)
    table["unit"] = nest_result["unit"]
    table["unit_candidates"] = nest_result["unit_candidates"]
    table["warnings"] = list(table["warnings"]) + list(nest_result["warnings"])
    return table, list(result["quantity_warnings"])
