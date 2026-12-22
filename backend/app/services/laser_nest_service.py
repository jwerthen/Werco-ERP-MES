"""Laser nest package parsing and import helpers."""

from __future__ import annotations

import os
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.credentials import is_api_token_credential
from app.core.upload_limits import format_byte_limit
from app.models.document import Document, DocumentType
from app.models.laser_nest import MAX_PLANNED_RUNS, LaserNest, LaserNestPackage
from app.models.part import Part
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderType
from app.models.work_order_material import AllocationSource, AllocationStatus, WorkOrderMaterialAllocation
from app.services.audit_service import AuditService
from app.services.document_access import can_view_document
from app.services.laser_nest_extraction_service import extract_nest_fields_from_pdf
from app.services.laser_nest_parts_service import (
    has_confirmed_links_on_work_order,
    record_import_superseded_links,
)
from app.services.laser_nest_text import (
    normalize_material,
    normalize_nest_descriptors,
    normalize_sheet_size,
    normalize_thickness,
    strip_run_count_tokens,
)
from app.services.material_consumption_service import cancel_allocations_for_operations
from app.services.operation_action_gates import (
    API_TOKEN_COUNT_JUDGMENT,
    nest_planned_runs_raise_message,
    operation_has_recorded_work,
    operation_label,
)
from app.services.storage_service import get_storage, resolve_upload_dir, sanitize_ext
from app.services.work_center_type_service import get_work_center_group
from app.services.work_order_state_service import QTY_EPSILON, TERMINAL_WO_STATUSES

if TYPE_CHECKING:
    from app.schemas.work_order import LaserNestManualCreate

CNC_EXTENSIONS = {
    ".cnc",
    ".eia",
    ".fgc",
    ".lcc",
    ".mpf",
    ".nc",
    ".ncc",
    ".ord",
    ".pgm",
    ".tap",
}

# Per-package cap on PDF nest sheets. AI-always extraction means each PDF costs
# one LLM call, so a runaway ZIP is both a latency and a cost concern -- the
# preview/import endpoints reject anything over this with a 400.
LASER_PDF_PACKAGE_MAX = 50

# Zip-bomb caps for an uploaded laser package, checked against the archive's central directory
# BEFORE a single member is extracted (``check_laser_zip_limits``). The 50 MB upload cap bounds the
# COMPRESSED bytes only; a deflated run of zeros expands about 1000:1, so without these a 50 MB
# upload could unpack to tens of GB on the API container's disk. 200 MB is 4x the upload cap
# (nest-report PDFs are already-compressed streams and barely shrink in a ZIP, so a real package
# unpacks to roughly its upload size), and 200 members is 4x the 50-PDF cap, which leaves room for
# folder entries. Both are resolved at call time, so these constants are the one tunable.
# Shared on purpose: the preview enforces them today; the package IMPORT adopts them in #9-6.
LASER_ZIP_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
LASER_ZIP_MAX_MEMBERS = 200


class LaserZipLimitError(ValueError):
    """An uploaded laser-package ZIP is over ``LASER_ZIP_MAX_MEMBERS`` or ``LASER_ZIP_MAX_UNCOMPRESSED_BYTES``.

    Endpoints map it to **413** (the message is plain language, safe to show). It subclasses
    ``ValueError`` so a caller that has not mapped it yet still answers the existing 400 for a bad
    package rather than a 500.
    """


@dataclass(frozen=True)
class ParsedLaserNest:
    nest_name: str
    cnc_file_name: str
    cnc_file_path: Optional[str]
    planned_runs: int
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None
    # PDF-package extras. cnc_number / confidence come from the AI extraction;
    # pdf_source_path is the absolute server path to the PDF bytes (used to
    # create + attach a Document on import) and is INTERNAL ONLY -- it is
    # deliberately kept out of as_dict() so it never leaks to the client.
    cnc_number: Optional[str] = None
    pdf_source_path: Optional[str] = None
    confidence: Optional[str] = None
    # Bare-multi-page-PDF extras (None for ZIP/CNC/folder rows). source_pages is
    # the segment's 1-based page list in the ORIGINAL uploaded PDF (a tuple --
    # the dataclass is frozen); field_confidence is the merged per-field
    # confidence dict from the two-pass extraction; warning surfaces a degraded
    # extraction / skipped verification; passes records 1 or 2 AI reads.
    source_pages: Optional[tuple[int, ...]] = None
    field_confidence: Optional[dict] = None
    warning: Optional[str] = None
    passes: Optional[int] = None
    # Per-row work-center override (PDF confirm-and-commit import): when set, the
    # nest's operation is created on THIS work center instead of the package-level
    # laser work center. IMPORT-SIDE INSTRUCTION only -- deliberately kept out of
    # as_dict() so it never appears in a preview response.
    work_center_id: Optional[int] = None
    # Per-row MATERIAL TIE (PDF confirm-and-commit import): the stock part this nest
    # consumes, and how much of it per completed run. When material_part_id is set the
    # build creates an operation-scoped WorkOrderMaterialAllocation on the nest's
    # operation, so the material is deducted when the laser WO finishes. Like
    # work_center_id these are IMPORT-SIDE INSTRUCTIONS only -- deliberately kept out
    # of as_dict() so they never appear in a preview response. There is NO fuzzy
    # auto-match from the AI-extracted ``material`` free text: a wrong auto-tie would
    # deplete the wrong heat lot into an as-built record, so the planner picks
    # explicitly or the nest ships untied.
    #
    # 2026-08-10: the PREVIEW now carries a server-computed ``sheet_suggestion``
    # (``services/sheet_stock_matcher.py``), and the reasoning above is exactly why
    # that is not the same thing. Nothing is matched by fuzzy string similarity, and
    # nothing is derived on the client at all. A suggestion is pre-filled only after
    # clearing an exact-thickness gate, a real alloy agreement, an 8-point ambiguity
    # margin and a sheet-form test -- and it reaches THIS field only once the planner
    # has confirmed it in the review grid. What lands here is still, always, a value
    # a human committed to.
    material_part_id: Optional[int] = None
    qty_per_run: Optional[float] = None
    # PR 6 (migration 143): the PDF's parts table, read DETERMINISTICALLY from its text layer
    # (``laser_nest_parts_table.read_nest_report``, never AI) -- ``NestReportParse.as_dict()``.
    # Preview-only and advisory: the import re-reads the PDF itself and never trusts this.
    # None for CNC-file rows, and left out of ``as_dict()`` when None so every pre-PR-6 row
    # serializes byte-identically.
    parts_table: Optional[dict] = None

    def as_dict(self) -> dict:
        return {
            "nest_name": self.nest_name,
            "cnc_file_name": self.cnc_file_name,
            "cnc_file_path": self.cnc_file_path,
            "planned_runs": self.planned_runs,
            "material": self.material,
            "thickness": self.thickness,
            "sheet_size": self.sheet_size,
            "cnc_number": self.cnc_number,
            "confidence": self.confidence,
            # For PDFs this is the relative path within the package (the import
            # row key); for CNC-file nests it is the CNC file's relative path.
            "source_file": self.cnc_file_path,
            "source_pages": list(self.source_pages) if self.source_pages is not None else None,
            "field_confidence": self.field_confidence,
            "warning": self.warning,
            "passes": self.passes,
            **({"parts_table": self.parts_table} if self.parts_table is not None else {}),
        }


def parse_laser_nest_folder(source_path: str) -> list[ParsedLaserNest]:
    root = Path(source_path).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise ValueError("Source path must be an existing folder")
    return _parse_entries(_iter_cnc_files(root))


def parse_laser_nest_zip(zip_path: str) -> list[ParsedLaserNest]:
    with TemporaryDirectory() as temp_dir:
        with zipfile.ZipFile(zip_path) as archive:
            _safe_extract_zip(archive, Path(temp_dir))
        return parse_laser_nest_folder(temp_dir)


def package_has_pdfs(folder: str) -> bool:
    """True if the folder contains at least one PDF (recursively).

    Detection switch for the import/preview endpoints: PDFs and ``CNC_EXTENSIONS``
    are disjoint, so a package is treated as a PDF nest-report package iff it
    contains any ``*.pdf``; otherwise it falls back to the CNC-program path.
    """
    root = Path(folder).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        return False
    return any(p.is_file() for p in root.rglob("*.pdf"))


def parse_laser_nest_pdf_package(folder: str, company_id: int) -> list[ParsedLaserNest]:
    """Parse a folder of laser-nest report PDFs via AI extraction.

    Globs ``*.pdf`` (recursively, sorted) and runs ``extract_nest_fields_from_pdf``
    on each, building one ``ParsedLaserNest`` per file keyed by relative path.

    The AI calls here run SEQUENTIALLY -- the extraction function is sync and
    blocking. The async preview endpoint parallelizes the per-PDF extraction with
    bounded concurrency; this sync helper is the simple/offline path and is also
    handy in tests. Enforces ``LASER_PDF_PACKAGE_MAX``.

    Raises ``ValueError`` on an empty package or one over the cap (the endpoints
    translate that to a 400).
    """
    root = Path(folder).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise ValueError("Source path must be an existing folder")

    pdf_paths = sorted(p for p in root.rglob("*.pdf") if p.is_file())
    if not pdf_paths:
        raise ValueError("No PDF files found in package")
    if len(pdf_paths) > LASER_PDF_PACKAGE_MAX:
        raise ValueError(
            f"Package has {len(pdf_paths)} PDFs; the limit is {LASER_PDF_PACKAGE_MAX}. "
            "Split the package into smaller batches."
        )

    nests: list[ParsedLaserNest] = []
    for path in pdf_paths:
        rel_path = str(path.relative_to(root))
        result = extract_nest_fields_from_pdf(str(path), path.name, company_id)
        nests.append(build_parsed_nest_from_extraction(result, abs_path=str(path), rel_path=rel_path))
    return nests


def _parse_planned_runs(value: object) -> Optional[int]:
    """The run count a model-supplied ``planned_runs`` STATES, or None if it states none.

    No floor and no ceiling -- that is ``read_planned_runs``' job. This only
    decides what number, if any, the value says. It never raises: the extraction
    result is AI output, so the value may be a non-numeric string, a float-ish
    string, or junk, and a raise here would sink a whole 50-nest preview batch
    over one odd row.

    Accepted shapes, widened deliberately: the previous rule was int-or-digit-
    string ONLY, so every near-miss a model actually emits for this field --
    ``3.0`` (JSON has one number type), ``"3"`` with stray whitespace, ``"3
    sheets"``, ``"x3"`` -- landed on the same silent 1 as genuine junk. Each of
    those is an unambiguous 3, and reading it is strictly better than defaulting
    it. A LEADING integer is required for the free-text case: ``"3 of 5"`` is 3,
    while ``"sheet 4"`` states no count rather than reading a label as one.

    A FRACTIONAL count is refused on BOTH the number and the string path, and
    the two must not drift apart: half a run is not a sheet count, and rounding
    one would invent a quantity nobody wrote. ``2.5`` and ``"2.5"`` therefore
    both state no count -- reading the string form as 2 would make the answer
    depend on whether the model happened to quote its JSON number, which is the
    one thing a caller can neither see nor control.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        # NOTE: there is deliberately no `text.isdigit()` fast path here, and
        # the character class is `[0-9]` rather than `\d`. Both guard the same
        # hazard -- this function promises never to raise, and a raise here
        # would 400 a whole 50-nest batch over one odd row.
        #
        # `str.isdigit()` is True for superscripts and other non-ASCII digits
        # ('³'), and `int()` rejects exactly those, so that fast path was
        # the one surviving ValueError route. It was also redundant: the regex
        # reads "007", "12" and "0" identically. `\d` is Unicode-aware under
        # `re` for str patterns and would re-open the same hole, so the class is
        # spelled out.
        #
        # The trailing \b keeps this conservative: "3 sheets" and "3 of 5" read
        # as 3, but "3abc" does not -- a digit glued to a word is not a count.
        match = re.match(r"^[xX]?\s*([0-9]+)(\.[0-9]+)?\b", text)
        if match:
            fraction = match.group(2)
            if fraction and float(fraction) != 0:
                return None
            digits = match.group(1).lstrip("0") or "0"
            if len(digits) > len(str(MAX_PLANNED_RUNS)):
                # Longer than any count the bound admits, so the exact value no
                # longer matters -- only that it is over. Skipping int() here also
                # keeps the never-raise promise: int() refuses a digit string past
                # Python's 4,300-digit conversion limit.
                return MAX_PLANNED_RUNS + 1
            return int(digits)
    return None


def read_planned_runs(value: object) -> tuple[int, bool]:
    """Read a model-supplied ``planned_runs``: ``(count, was_read)``.

    ``was_read`` is True only when the value states a whole count from 1 to
    ``MAX_PLANNED_RUNS``. Everything else -- missing, junk, a fraction, 0 or a
    negative, or a count above the bound -- is ``(1, False)``: the preview's
    non-optional field gets its floor of 1, and the caller MUST mark it low
    confidence. ``read_extracted_planned_runs`` does that for both doors that show
    an extracted count (the preview row and ``POST /laser-nests/extract``); reach
    for it rather than calling this directly from a new one.

    THE FLOOR IS NOT A READ. ``planned_runs`` is a non-optional ``int`` on the
    preview wire, so a nest whose run count could not be found and a nest that
    genuinely runs once are the SAME 1 in the response. Only
    ``field_confidence["planned_runs"]`` tells them apart, which is why the
    wizard counts the low-confidence ones out loud rather than presenting 40
    identical-looking 1s as read values. ``was_read`` exists because the two-pass
    merge cannot supply that signal on its own: it scores AGREEMENT, so two
    passes that both answered "N/A", or both misread the same 11-digit number,
    come out "high". Do not "simplify" ``was_read`` away.

    A count above ``MAX_PLANNED_RUNS`` is not clamped to the bound: 9,999 is no
    more a reading of "99999999999" than 1 is, and the floor is the one value
    every consumer already treats as "not read" once it carries ``low``.
    """
    count = _parse_planned_runs(value)
    if count is None or count < 1 or count > MAX_PLANNED_RUNS:
        return 1, False
    return count, True


def planned_runs_bound_warning(value: object) -> Optional[str]:
    """The planner-facing warning for a run count over ``MAX_PLANNED_RUNS``, else None.

    Only an over-the-bound count gets words: a missing or unreadable one is
    already flagged by its low confidence, while a huge one is a number the AI
    did read and the planner should know it was thrown away, not just doubted.
    """
    count = _parse_planned_runs(value)
    if count is None or count <= MAX_PLANNED_RUNS:
        return None
    try:
        shown = str(value).strip()
    except ValueError:  # an int past Python's 4,300-digit str() limit
        shown = "a very long number"
    if len(shown) > 40:
        shown = shown[:40] + "…"
    return f"Run count '{shown}' looked wrong — enter it by hand (the limit is {MAX_PLANNED_RUNS:,} runs per nest)."


def _join_warnings(*warnings: Optional[str]) -> Optional[str]:
    joined = "; ".join(warning for warning in warnings if warning)
    return joined or None


def _coerce_field_confidence(value: object) -> Optional[dict]:
    """Sanitize the extraction result's per-field ``confidence`` dict for rows.

    Defensive: on the two-pass merge path this is a well-formed
    ``{field: "high"|"medium"|"low"}`` dict, but when verification is skipped
    the pass-1 dict is raw AI output. Only string-ish entries survive; junk
    shapes collapse to None so one odd response can't 500 a preview batch.
    """
    if not isinstance(value, dict):
        return None
    coerced = {str(key): str(entry) for key, entry in value.items() if isinstance(entry, (str, int, float))}
    return coerced or None


@dataclass(frozen=True)
class PlannedRunsReading:
    """One extraction result's run count, with the not-read rule already applied.

    ``count`` is floored at 1 (the preview row's non-optional field); ``was_read`` is
    the only thing that says whether that 1 is real. When the count was NOT read,
    ``field_confidence["planned_runs"]`` and the overall ``confidence`` are both
    ``"low"`` and ``warning`` carries the over-the-bound sentence, if any, after the
    result's own warning. When it WAS read, all three are the result's own values.
    """

    count: int
    was_read: bool
    confidence: Optional[str]
    field_confidence: Optional[dict]
    warning: Optional[str]


def read_extracted_planned_runs(result: dict) -> PlannedRunsReading:
    """Apply the not-read rule to an ``extract_nest_fields_from_pdf`` result.

    THE ONE COPY of the rule. Both doors that show an AI-extracted run count to a
    planner call it -- ``build_parsed_nest_from_extraction`` (the package preview
    row, which keeps the floored ``count``) and ``POST /laser-nests/extract`` (the
    manual modal's auto-fill, which turns a not-read count into a real null) -- so
    the two can never disagree about what was read, how sure it is, or what the
    planner is told. Keep it here; a second copy in a router is how they drift.

    The merge scores agreement, not readability, so whatever it said about this
    field, a count that was not cleanly read is LOW -- and so is the whole result,
    because the overall confidence is the minimum across its fields. Without this,
    two passes that both answered "N/A" floor to a "high" 1, and two that both
    misread one 11-digit number pass it through "high" into the import, where it
    overflowed the int4 column.
    """
    raw_runs = result.get("planned_runs")
    count, was_read = read_planned_runs(raw_runs)
    warning = result.get("warning")
    own_warning = warning if isinstance(warning, str) else None
    field_confidence = _coerce_field_confidence(result.get("confidence"))
    confidence = result.get("extraction_confidence")
    if was_read:
        return PlannedRunsReading(count, True, confidence, field_confidence, own_warning)
    return PlannedRunsReading(
        count=count,
        was_read=False,
        confidence="low",
        field_confidence={**(field_confidence or {}), "planned_runs": "low"},
        warning=_join_warnings(own_warning, planned_runs_bound_warning(raw_runs)),
    )


def build_parsed_nest_from_extraction(result: dict, *, abs_path: str, rel_path: str) -> ParsedLaserNest:
    """Map an ``extract_nest_fields_from_pdf`` result dict to a ``ParsedLaserNest``.

    Shared by the sync package parser and the async (parallelized) preview path
    so both assemble rows identically. ``planned_runs`` floors at 1, and a floor
    is never presented as a read: the count, both confidences and the warning come
    from ``read_extracted_planned_runs``.
    """
    cnc_number = result.get("cnc_number")
    file_name = Path(abs_path).name
    passes = result.get("passes")
    # Canonicalize the sheet descriptors HERE, at the earliest point they exist,
    # rather than only at the DB write: the wizard shows this row to the planner
    # and echoes it back on commit, so normalizing later would mean the planner
    # confirmed one spelling and a different one was stored.
    material, thickness, sheet_size = normalize_nest_descriptors(
        result.get("material"), result.get("thickness"), result.get("sheet_size")
    )
    runs = read_extracted_planned_runs(result)
    return ParsedLaserNest(
        nest_name=cnc_number or Path(file_name).stem,
        cnc_file_name=file_name,
        cnc_file_path=rel_path,
        planned_runs=runs.count,
        material=material,
        thickness=thickness,
        sheet_size=sheet_size,
        cnc_number=cnc_number,
        pdf_source_path=abs_path,
        confidence=runs.confidence,
        field_confidence=runs.field_confidence,
        warning=runs.warning,
        passes=passes if isinstance(passes, int) and not isinstance(passes, bool) else None,
    )


def preview_laser_nest_package(source_path: Optional[str] = None, zip_path: Optional[str] = None) -> list[dict]:
    if zip_path:
        nests = parse_laser_nest_zip(zip_path)
    elif source_path:
        nests = parse_laser_nest_folder(source_path)
    else:
        raise ValueError("Provide a zipped package or source folder")
    return [nest.as_dict() for nest in nests]


def copy_laser_nest_folder(source_path: str, destination: str) -> None:
    source = Path(source_path).expanduser().resolve()
    dest = Path(destination).resolve()
    if not source.exists() or not source.is_dir():
        raise ValueError("Source path must be an existing folder")
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(source, dest)


def extract_laser_nest_zip(zip_path: str, destination: str) -> None:
    """Extract a laser package with NO size or member cap -- the package IMPORT's path until #9-6.

    New callers use ``extract_laser_nest_zip_within_limits``.
    """
    dest = Path(destination).resolve()
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as archive:
        _safe_extract_zip(archive, dest)


def check_laser_zip_limits(archive: zipfile.ZipFile) -> None:
    """Refuse a package whose central directory declares too many members or too many bytes.

    Raises ``LaserZipLimitError``; reads only the central directory and writes nothing.

    Summing the DECLARED ``ZipInfo.file_size`` is a sound bound, not a hopeful one, because of two
    facts the extraction side must keep true:

    * CPython's extractor never yields more than a member's declared ``file_size`` (``ZipExtFile``
      truncates its output to that count, then fails the CRC check), so a header that under-declares
      a member cannot write past what was counted here.
    * ``_safe_extract_zip`` extracts each central-directory ENTRY exactly once (``members=`` the
      ``infolist()``). A name that repeats is counted once per entry here and written once per entry
      there. Extracting by NAME instead (``extractall()``'s default) would re-resolve every repeat to
      the last, largest entry and write it once per repeat, so the sum would bound nothing.
    """
    members = archive.infolist()
    max_members = LASER_ZIP_MAX_MEMBERS
    if len(members) > max_members:
        raise LaserZipLimitError(
            f"The ZIP package contains {len(members)} files and folders; the limit is {max_members}. "
            "Split the package into smaller batches."
        )
    max_bytes = LASER_ZIP_MAX_UNCOMPRESSED_BYTES
    if sum(member.file_size for member in members) > max_bytes:
        raise LaserZipLimitError(
            f"The ZIP package is too large once unpacked (over the {format_byte_limit(max_bytes)} limit). "
            "Split the package into smaller batches."
        )


def extract_laser_nest_zip_within_limits(zip_path: str, destination: str) -> None:
    """``extract_laser_nest_zip`` with the zip-bomb caps checked first (``check_laser_zip_limits``).

    The check runs before ``destination`` is touched, so a refused package writes nothing.
    Synchronous file I/O and decompression: call it from a worker thread, never on the event loop.
    """
    with zipfile.ZipFile(zip_path) as archive:
        check_laser_zip_limits(archive)
        dest = Path(destination).resolve()
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=True)
        _safe_extract_zip(archive, dest)


def _create_nest_document(
    db: Session,
    *,
    nest: ParsedLaserNest,
    work_order: WorkOrder,
    company_id: int,
    created_by: Optional[int],
    saved_storage_keys: Optional[list[str]] = None,
) -> Optional[Document]:
    """Persist a nest's source PDF as a DRAWING Document and return it.

    Mirrors ``documents.upload_document`` storage handling: tenant-prefixed
    object key on remote storage, legacy ``UPLOAD_DIR/{uuid}{ext}`` layout
    locally. The drawing is scoped to ``work_order`` -- the PARENT assembly WO
    in the classic flow (matching the manual-modal attach path), or the
    standalone laser-cutting WO itself when there is no parent. Returns None
    when the nest has no PDF source.

    ``storage.save`` writes a REAL blob (disk/S3) BEFORE the surrounding
    transaction commits. Every reference it returns is appended to
    ``saved_storage_keys`` (when supplied) so the caller can reap orphaned blobs
    if the transaction later rolls back -- these blobs live outside the temp
    package dir, so they are not reaped by the package-dir cleanup.
    """
    if not nest.pdf_source_path:
        return None

    with open(nest.pdf_source_path, "rb") as handle:
        content = handle.read()

    storage = get_storage()
    if storage.is_remote:
        key = f"{company_id}/documents/{uuid.uuid4()}{sanitize_ext(nest.cnc_file_name)}"
    else:
        file_ext = os.path.splitext(nest.cnc_file_name or "")[1] or ".pdf"
        key = os.path.join(resolve_upload_dir(), f"{uuid.uuid4()}{file_ext}")
    file_path = storage.save(content, key=key)
    if saved_storage_keys is not None:
        # Record the STORED reference (what delete()/delete_ref() expects back):
        # an ``s3://...`` ref on remote, the filesystem path locally.
        saved_storage_keys.append(file_path)

    # Local import avoids importing the documents endpoint module at service load.
    from app.api.endpoints.documents import generate_document_number

    document = Document(
        document_number=generate_document_number(db, "drawing"),
        revision="A",
        title=nest.cnc_number or nest.nest_name,
        document_type=DocumentType.DRAWING,
        work_order_id=work_order.id,
        file_name=nest.cnc_file_name,
        file_path=file_path,
        file_size=len(content),
        mime_type="application/pdf",
        status="released",
        created_by=created_by,
        company_id=company_id,
    )
    db.add(document)
    db.flush()
    return document


def _uom_value(part: Part) -> str:
    """``Part.unit_of_measure`` as the lowercase enum VALUE the snapshot column stores.

    Mirrors ``api/endpoints/work_order_materials._uom_value`` so a nest-created tie and
    a hand-created one snapshot the unit identically (``Part.unit_of_measure`` passes
    ``values_callable``, so it persists the lowercase value).
    """
    uom = part.unit_of_measure
    return getattr(uom, "value", uom) or "each"


def create_nest_material_allocation(
    db: Session,
    *,
    work_order: WorkOrder,
    operation: WorkOrderOperation,
    part: Part,
    qty_per_run: Optional[float],
    planned_runs: int,
    company_id: int,
    created_by: Optional[int],
    audit: AuditService,
) -> WorkOrderMaterialAllocation:
    """Create the OPERATION-scoped material tie for one laser nest.

    The single tie-creation seam shared by the package import
    (``build_laser_nest_child_work_order``) and the manual single-nest endpoint, so both
    produce byte-identical rows AND identical hash-chain entries -- the same field set,
    the same UoM snapshot, and the same ``log_create`` resource type / description /
    ``extra_data`` shape as ``POST /work-orders/{id}/material-allocations``
    (``api/endpoints/work_order_materials``). Keep the three in lock-step.

    ``operation`` must already be flushed (its ``id`` is the tie's scope). ``part`` is
    resolved and tenant-validated by the CALLER -- a tie naming another company's part is
    a security defect, and the caller is the layer that can answer it with a 404.

    **This seam does NOT re-check the terminal-work-order refusal that
    ``POST .../material-allocations`` enforces (409, "a tie that can never consume is a
    lie").** It does not need to, but the reason is a COUPLING rather than a guard, so it
    is written down here: both nest callers run ``work_orders._release_laser_work_order_for_nests``
    inside the same transaction before reaching this function (the import at
    ``work_orders._run_laser_nest_import``, the manual route at
    ``create_manual_laser_nest_endpoint``), which forces the work order RELEASED -- or,
    for an ON_HOLD job, deliberately KEEPS it on hold (a corrective re-import must not lift
    a hold). Both outcomes are non-terminal, so a terminal work order is unreachable by
    construction and the tie stays consumable once the hold is lifted. That coupling is
    invisible from this signature -- if a third caller is ever added, or either existing
    one stops forcing the status, this function will happily create a tie that can never
    consume. Add the explicit check then.

    Ships UNPINNED by design: no ``pinned_inventory_item_id``, so FIFO picks the lot at
    consume time. Operator/planner lot-picking is deliberately deferred.

    ``qty_per_run`` defaults to 1.0 when the planner named a part but no quantity (one
    sheet per run -- the headline nest case). ``qty_planned`` is the run-scaled total:
    the engine is reconcile-to-target, so this is planning demand, not a commitment.

    ``audit`` is REQUIRED (invariant #2): creating a tie is a state change on a tenant
    table, so there is no caller for whom an unaudited tie is correct. ``AuditService.log``
    only flushes, so the row commits atomically with the allocation.

    NOTE ON TIMING: at the import call site this MUST run after
    ``cancel_allocations_for_operations`` and the operation wipe. A superseded tie is
    CANCELLED (never deleted), so the partial unique index
    ``uq_wo_material_alloc_open_op (company_id, work_order_operation_id, part_id)
    WHERE status = 'OPEN'`` only ever sees one OPEN row per key -- and the new operation
    id is fresh anyway. Creating before the cancel would be a collision waiting to happen.
    """
    effective_qty_per_run = float(qty_per_run) if qty_per_run is not None else 1.0
    allocation = WorkOrderMaterialAllocation(
        company_id=company_id,
        work_order_id=work_order.id,
        work_order_operation_id=operation.id,
        part_id=part.id,
        source=AllocationSource.NEST,
        status=AllocationStatus.OPEN,
        qty_per_run=effective_qty_per_run,
        qty_planned=effective_qty_per_run * float(planned_runs),
        # Snapshot so the tie stays readable after the part's UoM is changed.
        unit_of_measure=_uom_value(part),
        qty_consumed=0.0,
        # No lot pin: FIFO selects at consume time.
        pinned_inventory_item_id=None,
        pinned_lot_number=None,
        notes=None,
        created_by=created_by,
    )
    db.add(allocation)
    db.flush()

    audit.log_create(
        "work_order_material_allocation",
        allocation.id,
        f"WO {work_order.work_order_number} / part {part.part_number}",
        new_values=allocation,
        description=(
            f"Tied {allocation.qty_planned} {allocation.unit_of_measure} of part {part.part_number} "
            f"to work order {work_order.work_order_number}"
            f" operation {operation.operation_number or operation.id}"
        ),
        extra_data={
            "work_order_id": work_order.id,
            "work_order_operation_id": allocation.work_order_operation_id,
            "part_id": part.id,
            "source": allocation.source.value,
            "pinned_inventory_item_id": allocation.pinned_inventory_item_id,
        },
    )
    return allocation


def laser_import_wipe_operation_ids(db: Session, *, child_work_order: WorkOrder, company_id: int) -> list[int]:
    """The ids of every operation a package import onto ``child_work_order`` would DELETE.

    IMPORT REPLACES EVERYTHING: the wipe in ``build_laser_nest_child_work_order`` takes every
    operation on the laser work order whose ``operation_group`` is ``LASER`` plus every
    operation a nest (live or tombstoned) points at -- ops derive ``operation_group`` from
    THEIR work center, so a nest op on an unusually-named work center may not carry group
    ``LASER``, and the id list keeps the wipe exhaustive regardless. One definition, read by
    the wipe itself, by the import route's operation lock (taken first, in the floor's SFI-1
    order) and by its API-token refusal, so the three can never judge different sets. A pure,
    tenant-scoped read: it writes nothing.
    """
    nest_backed_operation_ids = [
        row[0]
        for row in (
            db.query(LaserNest.work_order_operation_id)
            .join(WorkOrderOperation, LaserNest.work_order_operation_id == WorkOrderOperation.id)
            .filter(
                LaserNest.company_id == company_id,
                WorkOrderOperation.work_order_id == child_work_order.id,
            )
            .all()
        )
        if row[0] is not None
    ]
    operation_wipe_filter = WorkOrderOperation.operation_group == "LASER"
    if nest_backed_operation_ids:
        operation_wipe_filter = or_(operation_wipe_filter, WorkOrderOperation.id.in_(nest_backed_operation_ids))
    return [
        row[0]
        for row in db.query(WorkOrderOperation.id)
        .filter(
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.work_order_id == child_work_order.id,
            operation_wipe_filter,
        )
        .all()
    ]


def import_would_wipe_recorded_work(db: Session, *, laser_work_order: Optional[WorkOrder], company_id: int) -> bool:
    """True when a package import onto ``laser_work_order`` would erase recorded work.

    The predicate behind the route's API_TOKEN_NEST_REIMPORT refusal (this PR's extension of
    the 2026-11-07 decision, not part of it). IMPORT REPLACES EVERYTHING does two destructive
    things, and each is judged:

    * it DELETES every operation in ``laser_import_wipe_operation_ids`` -- refused when any of
      them has ``operation_action_gates.operation_has_recorded_work`` (good, scrap, a start, or
      ANY tenant-scoped ``TimeEntry``), the one per-operation rule the ``planned_runs`` and
      ``quantity_ordered`` lowerings use too;
    * it ZEROES the laser work order's header ``quantity_complete`` / ``quantity_scrapped``
      unconditionally -- refused when either is already above zero, which covers counts a
      person set on the header by hand and work recorded on an operation outside the wipe set.

    Both reads come from the DATABASE, not the session's identity map: the route asks once
    before the upload is unpacked and again under the import's lock, in one request
    transaction, so without ``populate_existing()`` the re-check would reuse the first check's
    loaded operations and miss a desk edit committed in between (the header is read as plain
    columns, which never touch the identity map). The route's re-check runs right after the
    import has row-locked and refreshed this same set (``_lock_laser_import_wipe_operations``
    in ``work_orders.py``, the first thing its transaction does), so it judges the locked rows,
    which nobody can change before the wipe; and since nothing writes these rows before that
    lock, refreshing them here discards nothing.

    ``None`` (no laser work order yet: a standalone import, or a classic parent with no live
    laser child) wipes nothing. A pure read: callers raise the refusal before any write and
    before any audit row.
    """
    if laser_work_order is None:
        return False
    operation_ids = laser_import_wipe_operation_ids(db, child_work_order=laser_work_order, company_id=company_id)
    if operation_ids:
        operations = (
            db.query(WorkOrderOperation)
            .filter(
                WorkOrderOperation.company_id == company_id,
                WorkOrderOperation.id.in_(operation_ids),
            )
            .populate_existing()
            .all()
        )
        if any(operation_has_recorded_work(db, operation, company_id) for operation in operations):
            return True
    header = (
        db.query(WorkOrder.quantity_complete, WorkOrder.quantity_scrapped)
        .filter(WorkOrder.company_id == company_id, WorkOrder.id == laser_work_order.id)
        .first()
    )
    if header is None:
        return False
    return float(header[0] or 0) > QTY_EPSILON or float(header[1] or 0) > QTY_EPSILON


def import_would_wipe_confirmed_part_links(
    db: Session, *, laser_work_order: Optional[WorkOrder], company_id: int
) -> bool:
    """True when a package import onto ``laser_work_order`` would replace a CONFIRMED nest <-> part link.

    Owner decision Q4 (PR 6): the import wipes every nest of the job and, with them, the part links
    a person confirmed, so a standing API token may not do it. The ledger would keep the record,
    but the live links -- what the kiosk and the part's Nests tab read -- would be gone. ``None``
    wipes nothing. A pure read.
    """
    if laser_work_order is None:
        return False
    return has_confirmed_links_on_work_order(db, work_order_id=laser_work_order.id, company_id=company_id)


def build_laser_nest_child_work_order(
    db: Session,
    *,
    parent_work_order: Optional[WorkOrder],
    child_work_order: WorkOrder,
    package_name: str,
    package_source_path: Optional[str],
    nests: list[ParsedLaserNest],
    laser_work_center: WorkCenter,
    company_id: int,
    created_by: Optional[int],
    saved_storage_keys: Optional[list[str]] = None,
    row_work_centers: Optional[dict[int, WorkCenter]] = None,
    row_material_parts: Optional[dict[int, Part]] = None,
    audit: AuditService,
    superseded_links_recorded: bool = False,
) -> LaserNestPackage:
    """Replace a laser WO's nest tasks with the supplied package plan.

    ``superseded_links_recorded`` is True when the caller already ledgered the confirmed nest
    <-> part links this wipe destroys (``record_import_superseded_links``) -- the import route
    does, before it takes the audit-chain lock. Otherwise this records them, before its own
    first audit row.

    ``parent_work_order`` is the assembly WO in the classic child-laser-WO flow.
    It is ``None`` for a STANDALONE nest WO (part-less laser-cutting WO with no
    parent): the package then carries ``parent_work_order_id IS NULL``, no
    parent linkage is written onto ``child_work_order``, and nest-PDF Documents
    attach to ``child_work_order`` itself instead of a parent.

    ``saved_storage_keys`` (when supplied) collects every storage reference this
    build writes for nest-PDF Documents. ``storage.save`` writes the blob BEFORE
    the surrounding ``atomic_transaction`` commits, so on rollback the caller must
    reap these refs (they live outside the temp package dir). On commit they are
    durable Documents and must NOT be deleted.

    ``row_work_centers`` resolves per-nest work-center overrides: a nest whose
    ``work_center_id`` is set lands on that work center (management may spread a
    package's nests across multiple lasers); nests without one land on the
    package-level ``laser_work_center``. The CALLER validates each distinct
    override as an active, company-scoped work center and hands the resolved
    rows in here -- an override missing from the mapping is a caller bug and
    raises ``ValueError`` rather than silently falling back.

    ``row_material_parts`` resolves per-nest MATERIAL TIES the same way: a nest whose
    ``material_part_id`` is set gets an operation-scoped ``WorkOrderMaterialAllocation``
    on its freshly-created operation, so that material is deducted when the laser WO
    finishes. The CALLER validates each distinct part as a non-deleted, company-scoped
    part (404 on a miss -- never 403) and hands the resolved rows in here; a
    ``material_part_id`` missing from the mapping is a caller bug and raises
    ``ValueError`` rather than tying nothing. Nests without one are untied and stay
    byte-identical to their pre-feature behavior -- no allocation row, no audit row.

    ``audit`` is REQUIRED and records the material-tie cancellations the operation wipe
    forces (invariant #2 -- cancelling a tie is a state change on a tenant table, so
    there is no caller for whom an unaudited wipe is correct). Raises
    ``MaterialAllocationConsumedError`` -- which the endpoint maps to HTTP 409 -- if any
    allocation on a to-be-wiped operation has already consumed material; nothing is
    deleted in that case. Surviving ties are cancelled AND detached from the operation
    (their ``work_order_operation_id`` is cleared): that FK carries no ``ON DELETE``, so
    without the detach the ``db.delete(operation)`` below FK-violates on Postgres.
    """

    # IMPORT REPLACES EVERYTHING (by design). Importing a laser package wipes ALL
    # existing packages, LASER operations, and nests on this child WO and rebuilds
    # them from the package plan -- including any MANUALLY-entered nests. This is
    # intentional: the product decision is "manual OR import per job", the two
    # paths are never mixed, so an import is the authoritative source of truth and
    # cleanly supersedes prior manual entry. Do not soften this into coexistence.
    #
    # Resolve the operations this rebuild will destroy BEFORE anything is deleted, so
    # the material-tie guard can run first. Deleting an operation out from under posted
    # consumption would orphan the ISSUE rows that carry its lot genealogy, so a wipe
    # touching a CONSUMED allocation raises MaterialAllocationConsumedError (-> 409) and
    # nothing is destroyed; untouched ties are CANCELLED with an audit row. Computing
    # the ids here rather than after the package delete is equivalent -- the package
    # cascade removes nests, never operations. The same helper is what the import
    # route's API-token refusal reads (``import_would_wipe_recorded_work``), so the set
    # it judges is exactly the set this wipe deletes.
    wipe_operation_ids = laser_import_wipe_operation_ids(db, child_work_order=child_work_order, company_id=company_id)
    existing_packages = (
        db.query(LaserNestPackage)
        .filter(
            LaserNestPackage.company_id == company_id,
            LaserNestPackage.child_work_order_id == child_work_order.id,
        )
        .all()
    )
    # The package cascade below physically deletes every nest (live and removed) and, through
    # ``LaserNest.parts``, every parts-table row. A CONFIRMED nest <-> part link is a traceability
    # record, so it is written to the append-only ledger first, in this transaction (migration
    # 143). Proposed and unmatched rows are not history and go with their nests.
    #
    # Lock order: these ledger inserts take key-share locks on documents / parts / users rows this
    # transaction did not create, so they run BEFORE the first audit row (the tie cancellation's
    # below, or the route's), never after it -- the audit chain lock is global, and a concurrent
    # delete that locks the row and then audits would otherwise deadlock against this import.
    if not superseded_links_recorded:
        record_import_superseded_links(
            db, child_work_order=child_work_order, company_id=company_id, created_by=created_by
        )
    cancel_allocations_for_operations(
        db,
        work_order=child_work_order,
        operation_ids=wipe_operation_ids,
        company_id=company_id,
        audit=audit,
    )

    for package in existing_packages:
        db.delete(package)
    db.flush()

    existing_operations = (
        db.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.id.in_(wipe_operation_ids),
        )
        .all()
        if wipe_operation_ids
        else []
    )
    for operation in existing_operations:
        db.delete(operation)
    db.flush()

    package = LaserNestPackage(
        company_id=company_id,
        parent_work_order_id=parent_work_order.id if parent_work_order is not None else None,
        child_work_order_id=child_work_order.id,
        package_name=package_name,
        source_path=package_source_path,
        import_status="imported",
        created_by=created_by,
    )
    db.add(package)
    db.flush()

    overrides = row_work_centers or {}
    material_parts = row_material_parts or {}
    for index, nest in enumerate(nests, start=1):
        sequence = index * 10
        if nest.work_center_id:
            op_work_center = overrides.get(nest.work_center_id)
            if op_work_center is None:
                raise ValueError(f"Unresolved nest work-center override: {nest.work_center_id}")
        else:
            op_work_center = laser_work_center
        operation = WorkOrderOperation(
            company_id=company_id,
            work_order_id=child_work_order.id,
            work_center_id=op_work_center.id,
            sequence=sequence,
            operation_number=f"Nest {index}",
            name=f"Laser Cut - {nest.nest_name}",
            description=_laser_operation_description(nest),
            component_quantity=float(nest.planned_runs),
            setup_time_hours=0.0,
            run_time_hours=0.0,
            run_time_per_piece=0.0,
            # Laser WOs are DISPATCH POOLS, not routings: every nest is startable
            # (and kiosk-visible) immediately, so all nest ops are born READY.
            # The distinct sequence values stay -- labels ("Nest N") and stable
            # ordering depend on them -- but carry no precedence semantics (see
            # work_order_state_service.is_laser_dispatch_work_order).
            status=OperationStatus.READY,
            operation_group=get_work_center_group(op_work_center),
        )
        db.add(operation)
        db.flush()

        # Optional MATERIAL TIE for this nest. Runs after the operation flush (the
        # tie is scoped to operation.id) and, critically, after the cancel+wipe
        # above, so the OPEN partial unique index can never see two live rows for
        # the same (company, operation, part). A nest with no material_part_id
        # creates NOTHING -- no allocation row, no audit row.
        if nest.material_part_id:
            material_part = material_parts.get(nest.material_part_id)
            if material_part is None:
                raise ValueError(f"Unresolved nest material part: {nest.material_part_id}")
            create_nest_material_allocation(
                db,
                work_order=child_work_order,
                operation=operation,
                part=material_part,
                qty_per_run=nest.qty_per_run,
                planned_runs=nest.planned_runs,
                company_id=company_id,
                created_by=created_by,
                audit=audit,
            )

        # PDF nests carry their source bytes: store them as a DRAWING Document
        # and attach it via document_id. Scoped to the parent WO in the classic
        # flow; to the standalone laser WO itself when there is no parent.
        # CNC-file nests have no pdf_source_path, so this is a no-op for the
        # legacy import path.
        document = _create_nest_document(
            db,
            nest=nest,
            work_order=parent_work_order if parent_work_order is not None else child_work_order,
            company_id=company_id,
            created_by=created_by,
            saved_storage_keys=saved_storage_keys,
        )

        # Re-normalized rather than trusted: these rows can arrive from the
        # planner-EDITED import payload, not only from the extraction mapper
        # (which already normalized). Cheap, idempotent, and it closes the one
        # path by which a hand-typed spelling could still reach the column.
        nest_material, nest_thickness, nest_sheet_size = normalize_nest_descriptors(
            nest.material, nest.thickness, nest.sheet_size
        )
        db.add(
            LaserNest(
                company_id=company_id,
                package_id=package.id,
                work_order_operation_id=operation.id,
                nest_name=nest.nest_name,
                cnc_number=nest.cnc_number,
                cnc_file_name=nest.cnc_file_name,
                cnc_file_path=nest.cnc_file_path,
                document_id=document.id if document is not None else None,
                planned_runs=nest.planned_runs,
                completed_runs=0,
                material=nest_material,
                thickness=nest_thickness,
                sheet_size=nest_sheet_size,
            )
        )

    # Flush so EVERY just-added nest is persisted before the caller queries them
    # back (the PDF-import path SELECTs the package's nests to write one audit
    # CREATE row each). The session uses autoflush=False, so without this the
    # SELECT would miss the last nest -- silently dropping its audit row.
    db.flush()

    total_runs = sum(nest.planned_runs for nest in nests)
    child_work_order.quantity_ordered = float(total_runs or 1)
    # Standalone nest WOs stay parent-less: never write a parent linkage (and
    # never self-reference) when there is no parent assembly WO.
    if parent_work_order is not None:
        child_work_order.parent_work_order_id = parent_work_order.id
    child_work_order.work_order_type = WorkOrderType.LASER_CUTTING.value
    return package


def sync_laser_nest_from_operation(operation: WorkOrderOperation) -> None:
    if operation.laser_nest:
        operation.laser_nest.completed_runs = float(operation.quantity_complete or 0)


def active_laser_nest(operation: WorkOrderOperation) -> Optional[LaserNest]:
    """Return the operation's laser nest only if it is not soft-deleted.

    ``WorkOrderOperation.laser_nest`` is a ``uselist=False`` relationship that
    eagerly loads whatever row points at the operation -- including a
    soft-deleted one. Serialization paths that surface a nest to a
    WorkOrderResponse or to the operator queue MUST route through this accessor
    so a soft-deleted manual nest never leaks back into the UI, the operator
    queue, or quantity rollups.
    """
    nest = operation.laser_nest
    if nest is None or getattr(nest, "is_deleted", False):
        return None
    return nest


def _recompute_child_quantity_ordered(db: Session, child_work_order: WorkOrder, company_id: int) -> float:
    """Set the child laser WO's ``quantity_ordered`` to the sum of planned runs.

    Sums ``planned_runs`` over the child's NON-deleted nests only (soft-deleted
    nests must not contribute to the rollup). Floors at 1 so a child WO never
    drops to a zero ordered quantity. Returns the new value.
    """
    # Flush pending in-memory nest changes (planned_runs edit / soft-delete flag)
    # so the aggregate SELECT below reflects them even when autoflush is off.
    db.flush()
    total = (
        db.query(func.coalesce(func.sum(LaserNest.planned_runs), 0))
        .join(WorkOrderOperation, LaserNest.work_order_operation_id == WorkOrderOperation.id)
        .filter(
            LaserNest.company_id == company_id,
            LaserNest.is_deleted == False,  # noqa: E712
            WorkOrderOperation.work_order_id == child_work_order.id,
        )
        .scalar()
    )
    child_work_order.quantity_ordered = float(total or 0) or 1.0
    return child_work_order.quantity_ordered


def _manual_operation_description(
    *,
    cnc_number: Optional[str],
    planned_runs: int,
    material: Optional[str],
    thickness: Optional[str],
    sheet_size: Optional[str],
) -> str:
    """Mirror ``_laser_operation_description`` for a manually-keyed nest."""
    parts = []
    if cnc_number:
        parts.append(f"CNC#: {cnc_number}")
    parts.append(f"Planned runs: {planned_runs}")
    if material:
        parts.append(f"Material: {material}")
    if thickness:
        parts.append(f"Thickness: {thickness}")
    if sheet_size:
        parts.append(f"Sheet: {sheet_size}")
    return " | ".join(parts)


def create_manual_laser_nest(
    db: Session,
    *,
    parent_work_order: Optional[WorkOrder],
    child_work_order: WorkOrder,
    laser_work_center: WorkCenter,
    data: "LaserNestManualCreate | dict",
    company_id: int,
    user_id: Optional[int],
) -> LaserNest:
    """Append one manually-keyed laser nest (and its shop-floor operation).

    Standalone creation path -- it does NOT touch existing import behavior. The
    caller (a thin endpoint) has already resolved the child laser WO and the
    laser work center via the endpoint-local helpers and hands them in here.
    ``parent_work_order`` is ``None`` when the target is a standalone nest WO
    (a part-less laser-cutting WO with no parent assembly).

    All manual nests for a parent (or for one standalone nest WO) live under
    ONE reusable "Manual entry" package (``source_path IS NULL``); each call
    appends one operation + one nest to the laser WO and re-derives its
    ordered quantity.
    """
    payload = data if isinstance(data, dict) else data.model_dump()
    cnc_number = (payload.get("cnc_number") or "").strip()
    planned_runs = int(payload.get("planned_runs") or 1)
    nest_name = (payload.get("nest_name") or "").strip() or cnc_number
    material, thickness, sheet_size = normalize_nest_descriptors(
        payload.get("material"), payload.get("thickness"), payload.get("sheet_size")
    )

    # Find or create the single reusable "Manual entry" package on this parent/child.
    # Standalone nest WOs carry parent_work_order_id IS NULL on their packages.
    parent_filter = (
        LaserNestPackage.parent_work_order_id == parent_work_order.id
        if parent_work_order is not None
        else LaserNestPackage.parent_work_order_id.is_(None)
    )
    package = (
        db.query(LaserNestPackage)
        .filter(
            LaserNestPackage.company_id == company_id,
            parent_filter,
            LaserNestPackage.child_work_order_id == child_work_order.id,
            LaserNestPackage.package_name == "Manual entry",
            LaserNestPackage.source_path.is_(None),
        )
        .first()
    )
    if package is None:
        package = LaserNestPackage(
            company_id=company_id,
            parent_work_order_id=parent_work_order.id if parent_work_order is not None else None,
            child_work_order_id=child_work_order.id,
            package_name="Manual entry",
            source_path=None,
            import_status="imported",
            created_by=user_id,
        )
        db.add(package)
        db.flush()

    # Next nest sequence on the child = current max + 10 (default 10).
    #
    # Counted over the operations that actually CARRY a nest, not over
    # ``operation_group == "LASER"``. A nest op derives its group from its work
    # center (``get_work_center_group``, keyed on the literal token "LASER" in the
    # machine's type or name), so nests running on an Ermaksan row spelled
    # "Ermaksan 6KW Bay 2" / type ``fabrication`` carry group "OTHER" -- the group
    # probe then returns NULL on a WO that already has nests, and every added nest
    # lands back at sequence 10 labelled "Nest 1", colliding with the one already
    # there. Same blind spot, and same remedy, as ``import_nest_package``'s wipe
    # filter and ``_laser_work_center_for_added_nest``'s incumbent probe.
    # Soft-deleted nests still count: their sequences are taken.
    max_sequence = (
        db.query(func.max(WorkOrderOperation.sequence))
        .join(LaserNest, LaserNest.work_order_operation_id == WorkOrderOperation.id)
        .filter(
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.work_order_id == child_work_order.id,
            LaserNest.company_id == company_id,
        )
        .scalar()
    )
    # Belt and braces for a WO carrying group-LASER operations with no nest row.
    max_group_sequence = (
        db.query(func.max(WorkOrderOperation.sequence))
        .filter(
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.work_order_id == child_work_order.id,
            WorkOrderOperation.operation_group == "LASER",
        )
        .scalar()
    )
    sequence = max(int(max_sequence or 0), int(max_group_sequence or 0)) + 10

    operation = WorkOrderOperation(
        company_id=company_id,
        work_order_id=child_work_order.id,
        work_center_id=laser_work_center.id,
        sequence=sequence,
        operation_number=f"Nest {sequence // 10}",
        name=f"Laser Cut - {nest_name}",
        description=_manual_operation_description(
            cnc_number=cnc_number,
            planned_runs=planned_runs,
            material=material,
            thickness=thickness,
            sheet_size=sheet_size,
        ),
        component_quantity=float(planned_runs),
        setup_time_hours=0.0,
        run_time_hours=0.0,
        run_time_per_piece=0.0,
        # Laser WOs are DISPATCH POOLS, not routings: every nest -- manual ones
        # included -- is startable (and kiosk-visible) immediately, so nest ops
        # are born READY regardless of how many nests already exist (see
        # work_order_state_service.is_laser_dispatch_work_order).
        status=OperationStatus.READY,
        operation_group="LASER",
    )
    db.add(operation)
    db.flush()

    nest = LaserNest(
        company_id=company_id,
        package_id=package.id,
        work_order_operation_id=operation.id,
        nest_name=nest_name,
        cnc_number=cnc_number or None,
        cnc_file_name=None,
        cnc_file_path=None,
        document_id=None,
        planned_runs=planned_runs,
        completed_runs=0,
        material=material,
        thickness=thickness,
        sheet_size=sheet_size,
    )
    db.add(nest)
    db.flush()

    _recompute_child_quantity_ordered(db, child_work_order, company_id)
    return nest


def assert_planned_runs_change_allowed(
    db: Session,
    nest: LaserNest,
    new_planned_runs: Optional[int],
    *,
    user: Any,
    company_id: int,
) -> None:
    """The planned-runs rules every nest edit applies, judged BEFORE the first write.

    Shared by ``PATCH /laser-nests/{id}`` and the replace verb (``laser_nest_revision_service``)
    so the two doors that change a nest's runs cannot drift. ``None`` or an unchanged count is
    always allowed.

    * RAISING the runs on a COMPLETE nest, or on a COMPLETE / CLOSED / CANCELLED laser work
      order, is **409** (owner ruling 1: a completed operation is never short, and a finished
      job is not re-targeted) -- ``nest_planned_runs_raise_message``.
    * LOWERING them is allowed (an over-run is acceptable), except that a standing API token
      may not lower them once the nest's operation has recorded work -- **403**
      ``API_TOKEN_COUNT_JUDGMENT``: it decides the missing runs were never started.
    """
    if new_planned_runs is None or new_planned_runs == nest.planned_runs:
        return
    current = float(nest.planned_runs or 0)
    operation = nest.operation
    if float(new_planned_runs) > current:
        laser_work_order = operation.work_order if operation is not None else None
        nest_label = operation_label(operation) if operation is not None else (nest.cnc_number or nest.nest_name)
        if laser_work_order is not None and laser_work_order.status in TERMINAL_WO_STATUSES:
            status_value = getattr(laser_work_order.status, "value", laser_work_order.status)
            raise HTTPException(
                status_code=409,
                detail=nest_planned_runs_raise_message(nest_label, current, str(status_value)),
            )
        if operation is not None and operation.status == OperationStatus.COMPLETE:
            raise HTTPException(status_code=409, detail=nest_planned_runs_raise_message(nest_label, current, None))
        return
    if is_api_token_credential(user) and operation_has_recorded_work(db, operation, company_id):
        raise HTTPException(status_code=403, detail=API_TOKEN_COUNT_JUDGMENT)


def sync_laser_nest_to_operation(db: Session, nest: LaserNest) -> None:
    """Reverse of ``sync_laser_nest_from_operation``: push planned_runs forward.

    On a planned_runs edit, set the backing operation's ``component_quantity`` to
    the new planned run count and re-derive the child laser WO's ordered quantity
    over its non-deleted nests.
    """
    operation = nest.operation
    if operation is None:
        return
    operation.component_quantity = float(nest.planned_runs or 0)

    child_work_order = (
        db.query(WorkOrder)
        .filter(WorkOrder.id == operation.work_order_id, WorkOrder.company_id == nest.company_id)
        .first()
    )
    if child_work_order is not None:
        _recompute_child_quantity_ordered(db, child_work_order, nest.company_id)


def manual_nest_response_dict(nest: LaserNest, viewer: Any) -> dict:
    """Serialize a nest into the LaserNestManualResponse shape.

    Returns the nest id + its backing operation (id + status) so the client can
    render the nest as a clock-in-able operation, plus document attachment state.
    A nest PDF ``viewer`` may not open (``app.services.document_access``) reads as
    no PDF: ``document_id`` / ``document_file_name`` null, ``has_document`` false.
    """
    operation = nest.operation
    document_visible = bool(nest.document_id) and can_view_document(viewer, nest.document)
    return {
        "id": nest.id,
        "nest_name": nest.nest_name,
        "cnc_number": nest.cnc_number,
        "planned_runs": nest.planned_runs,
        "completed_runs": float(nest.completed_runs or 0),
        "remaining_runs": nest.remaining_runs,
        "revision": nest.revision or "A",
        "material": nest.material,
        "thickness": nest.thickness,
        "sheet_size": nest.sheet_size,
        "work_order_operation_id": nest.work_order_operation_id,
        "operation_status": operation.status if operation is not None else None,
        "document_id": nest.document_id if document_visible else None,
        "has_document": document_visible,
        "document_file_name": nest.document.file_name if document_visible else None,
        "unit_part_id": nest.unit_part_id,
        "nest_units": getattr(nest, "nest_units", None) or [],
    }


def soft_delete_laser_nest(db: Session, nest: LaserNest, user_id: Optional[int]) -> None:
    """Soft-delete a manual nest and deactivate its operation.

    Sets the backing operation to ON_HOLD: ``OperationStatus`` has no op-level
    CANCELLED, and ON_HOLD is the closest inactive/terminal state. ON_HOLD
    removes the op from the work-center queue, which filters
    ``status.in_([READY, IN_PROGRESS])``. Never hard-deletes -- traceability and
    the package's run history must survive.
    """
    nest.soft_delete(user_id)
    operation = nest.operation
    if operation is not None:
        operation.status = OperationStatus.ON_HOLD

    child_work_order = None
    if operation is not None:
        child_work_order = (
            db.query(WorkOrder)
            .filter(WorkOrder.id == operation.work_order_id, WorkOrder.company_id == nest.company_id)
            .first()
        )
    if child_work_order is not None:
        _recompute_child_quantity_ordered(db, child_work_order, nest.company_id)


def _iter_cnc_files(root: Path) -> Iterable[tuple[Path, str]]:
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix.lower() not in CNC_EXTENSIONS:
            continue
        rel_path = str(path.relative_to(root))
        yield path, rel_path


def _parse_entries(entries: Iterable[tuple[Path, str]]) -> list[ParsedLaserNest]:
    nests = []
    for path, rel_path in entries:
        nests.append(_parse_filename(path.name, rel_path))
    if not nests:
        raise ValueError("No CNC files found in package")
    return nests


def _parse_filename(file_name: str, rel_path: str) -> ParsedLaserNest:
    stem = Path(file_name).stem
    cleaned = re.sub(r"[_\-]+", " ", stem).strip()
    planned_runs = _infer_planned_runs(cleaned)
    nest_name = _infer_nest_name(cleaned)
    return ParsedLaserNest(
        nest_name=nest_name,
        cnc_file_name=file_name,
        cnc_file_path=rel_path,
        planned_runs=planned_runs,
        # The filename-inference fallback goes through the same canonicalizer as
        # the AI path, so a CNC-file nest and a PDF nest describing the same
        # sheet land on one grouping key.
        material=normalize_material(_infer_material(cleaned)),
        thickness=normalize_thickness(_infer_thickness(cleaned)),
        sheet_size=normalize_sheet_size(_infer_sheet_size(cleaned)),
    )


def _infer_planned_runs(text: str) -> int:
    patterns = [
        r"(?:^|\s)(?:runs?|qty|quantity|sheets?)\s*[:#-]?\s*(\d{1,4})(?:\s|$)",
        r"(?:^|\s)(\d{1,4})\s*x(?:\s|$)",
        r"(?:^|\s)x\s*(\d{1,4})(?:\s|$)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return max(1, int(match.group(1)))
    return 1


def _infer_nest_name(text: str) -> str:
    name = strip_run_count_tokens(text)
    return name or text or "Laser Nest"


def _infer_material(text: str) -> Optional[str]:
    material_patterns = [
        r"\b(A36|A572|A514|AR400|AR500|SS304|SS316|304SS|316SS|AL5052|AL6061|CRS|HRS)\b",
        r"\b(Aluminum|Aluminium|Stainless|Mild Steel|Carbon Steel)\b",
    ]
    for pattern in material_patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _infer_thickness(text: str) -> Optional[str]:
    match = re.search(r"\b(\d+(?:\.\d+)?\s*(?:ga|gauge|in|inch|mm))\b", text, flags=re.IGNORECASE)
    if match:
        return match.group(1).replace(" ", "")
    return None


def _infer_sheet_size(text: str) -> Optional[str]:
    match = re.search(r"\b(\d{2,3})\s*[xX]\s*(\d{2,3})\b", text)
    if match:
        return f"{match.group(1)}x{match.group(2)}"
    return None


def _laser_operation_description(nest: ParsedLaserNest) -> str:
    return imported_operation_description(
        cnc_file_name=nest.cnc_file_name,
        planned_runs=nest.planned_runs,
        material=nest.material,
        thickness=nest.thickness,
        sheet_size=nest.sheet_size,
    )


def imported_operation_description(
    *,
    cnc_file_name: Optional[str],
    planned_runs: Any,
    material: Optional[str],
    thickness: Optional[str],
    sheet_size: Optional[str],
) -> str:
    """The description an IMPORTED nest's operation is born with (``_laser_operation_description``)."""
    parts = [f"CNC: {cnc_file_name}", f"Planned runs: {planned_runs}"]
    if material:
        parts.append(f"Material: {material}")
    if thickness:
        parts.append(f"Thickness: {thickness}")
    if sheet_size:
        parts.append(f"Sheet: {sheet_size}")
    return " | ".join(parts)


def regenerated_operation_description(
    current: Optional[str], *, old: dict, new: dict, cnc_file_name: Optional[str]
) -> Optional[str]:
    """The nest operation's description re-generated from ``new`` values, or ``None`` to leave it.

    Only when ``current`` still equals what one of the two generators -- the manual-entry one
    (``_manual_operation_description``) or the import one (:func:`imported_operation_description`)
    -- produces from the ``old`` values; that generator is then re-run with ``new``. A description
    somebody edited by hand matches neither and is never overwritten. ``old`` / ``new`` carry
    ``cnc_number``, ``planned_runs``, ``material``, ``thickness`` and ``sheet_size``.
    """

    def _manual(values: dict) -> str:
        return _manual_operation_description(
            cnc_number=values.get("cnc_number"),
            planned_runs=values.get("planned_runs"),
            material=values.get("material"),
            thickness=values.get("thickness"),
            sheet_size=values.get("sheet_size"),
        )

    def _imported(values: dict) -> str:
        return imported_operation_description(
            cnc_file_name=cnc_file_name,
            planned_runs=values.get("planned_runs"),
            material=values.get("material"),
            thickness=values.get("thickness"),
            sheet_size=values.get("sheet_size"),
        )

    for generator in (_manual, _imported):
        if current == generator(old):
            regenerated = generator(new)
            return regenerated if regenerated != current else None
    return None


def _safe_extract_zip(archive: zipfile.ZipFile, destination: Path) -> None:
    destination = destination.resolve()
    members = archive.infolist()
    for member in members:
        target = (destination / member.filename).resolve()
        try:
            target.relative_to(destination)
        except ValueError as exc:
            raise ValueError("Zip package contains an unsafe path") from exc
    # ``members=`` the central-directory ENTRIES, never the default ``namelist()``. Given names,
    # ``extractall`` looks each one up again and always gets the LAST entry with that name, so a
    # name repeated N times inflates and writes its largest entry N times -- 200 x the zip cap
    # from a ~200 KB upload, past ``check_laser_zip_limits``'s declared-size sum. By entry, each
    # is written once and truncated to its own declared size. Later duplicates still overwrite
    # earlier ones, so what ends up on disk is unchanged.
    archive.extractall(destination, members=members)
