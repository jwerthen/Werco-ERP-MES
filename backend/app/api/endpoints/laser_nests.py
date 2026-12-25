"""Per-nest laser-nest endpoints: edit, soft-delete, and PDF attach/detach/preview.

Manual laser-nest CREATE lives on the work-orders router
(``POST /work-orders/{id}/laser-nests/manual``) because it is scoped under a
parent work order. The per-nest routes here are addressed by nest id and do not
fit the ``/work-orders`` prefix, so they live under their own ``/laser-nests``
mount (see ``app/api/router.py``).
"""

import json
import logging
import os
import tempfile
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.api.audit_guard import required_audit
from app.api.date_window import LOCAL_DATE_FROM_DESCRIPTION, LOCAL_DATE_TO_DESCRIPTION, company_date_window
from app.api.deps import get_audit_service, get_current_company_id, get_current_user, require_role
from app.core.credentials import (
    API_TOKEN_NEST_REPLACE,
    API_TOKEN_NEST_UNIT,
    is_api_token_credential,
    is_interactive_person,
)
from app.core.upload_limits import (
    ensure_upload_within_limit,
    read_upload_within_limit,
    read_upload_within_limit_sync,
)
from app.db.database import get_db
from app.db.tenant_filter import tenant_query
from app.models.document import Document
from app.models.laser_nest import LaserNest
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder
from app.schemas.laser_nest_part import MAX_UNITS as NEST_PARTS_MAX_UNITS
from app.schemas.laser_nest_part import (
    LaserNestPartResponse,
    LaserNestPartUpdate,
    NestPartsMatchRequest,
    NestPartsMatchResponse,
    UnmatchedNestPartListResponse,
    UnmatchedNestPartStatus,
)
from app.schemas.laser_nest_parts_ai import LaserNestPartsAiReadRequest, LaserNestPartsAiReadResponse
from app.schemas.laser_nest_parts_backfill import (
    LaserNestPartsBackfillCommitRequest,
    LaserNestPartsBackfillCommitResponse,
    LaserNestPartsBackfillCommitUnitRequest,
    LaserNestPartsBackfillCommitUnitResponse,
    LaserNestPartsBackfillPreviewRequest,
    LaserNestPartsBackfillPreviewResponse,
)
from app.schemas.laser_nest_revision import (
    LaserNestReplaceResponse,
    LaserNestReplaceValues,
    LaserNestRevisionListResponse,
    LaserNestRevisionResponse,
    MatchingTemplateNest,
)
from app.schemas.untied_nests import (
    NestTieCoverageResponse,
    UntiedNestListResponse,
    UntiedNestStatusFilter,
    UntiedSheetReportResponse,
    WorkOrderNestTieSummary,
)
from app.schemas.work_order import (
    LaserNestAttachDocument,
    LaserNestManualResponse,
    LaserNestPdfExtractionResponse,
    LaserNestUnitUpdate,
    LaserNestUpdate,
    NoAssemblyNestListResponse,
)
from app.services.audit_service import AuditService, AuditWriteError
from app.services.document_access import can_view_document, visible_document_or_404
from app.services.laser_nest_extraction_service import extract_nest_fields_from_pdf
from app.services.laser_nest_parts_ai_service import (
    assert_ai_egress_allowed,
)
from app.services.laser_nest_parts_ai_service import backfill_binding as ai_backfill_binding
from app.services.laser_nest_parts_ai_service import import_binding as ai_import_binding
from app.services.laser_nest_parts_ai_service import (
    matched_preview,
    nest_pdf_from_package,
    parse_from_ai_table,
    read_parts_table_with_ai,
)
from app.services.laser_nest_parts_ai_service import sha256_hex as ai_sha256_hex
from app.services.laser_nest_parts_ai_service import (
    sign_ai_read,
)
from app.services.laser_nest_parts_backfill_service import ALREADY_HAS_PARTS_DETAIL as BACKFILL_ALREADY_HAS_PARTS_DETAIL
from app.services.laser_nest_parts_backfill_service import (
    build_backfill_preview,
    plan_backfill,
    plan_unit_backfill,
    stored_document_bytes,
    visible_backfill_nest_or_404,
    write_backfill,
    write_unit_backfill,
)
from app.services.laser_nest_parts_matcher import NestMatchInput, match_nests
from app.services.laser_nest_parts_matcher import resolve_unit as resolve_nest_unit
from app.services.laser_nest_parts_read_service import (
    UnmatchedNestPartFilters,
    list_nest_parts,
    list_unmatched_nest_parts,
    nest_part_response,
)
from app.services.laser_nest_parts_service import UNIT_NOT_FOUND_DETAIL as NEST_UNIT_NOT_FOUND_DETAIL
from app.services.laser_nest_parts_service import assign_nest_part
from app.services.laser_nest_parts_service import merge_matches as merge_nest_matches
from app.services.laser_nest_parts_service import nest_has_parts_rows, parts_table_preview_dict
from app.services.laser_nest_parts_service import rows_from_dicts as nest_rows_from_dicts
from app.services.laser_nest_parts_table import parse_find_number, read_nest_report
from app.services.laser_nest_restore_service import restore_laser_nest
from app.services.laser_nest_revision_service import (
    REQUIRED_AUDIT_DETAIL,
    DocumentStorage,
    UploadedPdf,
    company_revisions,
    nest_revisions,
    replace_work_order_nest,
    serialize_revisions,
)
from app.services.laser_nest_service import (
    assert_planned_runs_change_allowed,
    manual_nest_response_dict,
    read_extracted_planned_runs,
    soft_delete_laser_nest,
    sync_laser_nest_to_operation,
)
from app.services.laser_nest_text import normalize_material, normalize_sheet_size, normalize_thickness
from app.services.laser_nest_unit_service import (
    apply_laser_work_order_unit_part_id,
    assert_office_unit_is_main_assembly,
    list_nests_with_no_assembly,
    nest_unit_payload,
)
from app.services.operation_action_gates import (
    API_TOKEN_NEST_PART_AI_READ,
    API_TOKEN_NEST_PART_ASSIGN,
    API_TOKEN_NEST_PART_BACKFILL,
)
from app.services.part_change_service import assert_not_badge_only
from app.services.storage_service import is_s3_ref, open_ref_stream, ref_exists
from app.services.untied_nest_service import (
    DEFAULT_COVERAGE_MONTHS,
    DEFAULT_LIST_LIMIT,
    MAX_COVERAGE_MONTHS,
    MAX_LIST_LIMIT,
    UntiedNestFilters,
    coverage_first_month,
    list_untied_nests,
    nest_tie_coverage,
    untied_sheet_report,
    work_order_nest_tie_summary,
)

router = APIRouter()
logger = logging.getLogger(__name__)

# RBAC: mutating laser-nest actions are limited to the same trio that may create
# them. The inline PDF preview (GET .../document) is intentionally readable by
# any authenticated user -- operators need to view the shop drawing.
# Deliberately role-only (no Engineering grant, migration 140): nest replace has its own door and owner rulings.
_NEST_WRITE_ROLES = require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])

# Single-nest PDF cap for ``POST /laser-nests/extract`` (413 over it, checked before the body is read;
# see ``app.core.upload_limits``). It matches the laser package upload cap
# (``work_orders.LASER_UPLOAD_MAX_BYTES``, 50 MB), and is deliberately ABOVE the extractor's ~20 MB
# native-PDF cap (``laser_nest_extraction_service._MAX_NATIVE_PDF_BYTES``): a PDF between the two is
# still read through the flattened-text fallback, exactly as the bare-PDF package preview reads it.
# Capping at the native size would turn that fallback into a 413 that the manual-nest modal drops
# silently. Resolved at call time, so this constant is the one tunable; a test pins the relationship.
LASER_NEST_EXTRACT_MAX_BYTES = 50 * 1024 * 1024  # 50MB

# The untied-nest reads are office planning screens: the same trio that may tie a sheet
# (``work_order_materials.WRITE_ROLES``), so every row's "Tie this sheet" is a button the
# reader can actually press. The frontend gates the page and its nav entry on
# ``work_orders:edit``, which those three roles (and a platform admin) hold. Operators,
# the kiosk and the dispatch board never read these -- an untied operation renders
# nothing on a floor screen, by recorded contract.
_UNTIED_NEST_READ_ROLES = require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])


@router.get("/untied", response_model=UntiedNestListResponse)
def list_untied_laser_nests(
    status: UntiedNestStatusFilter = Query(
        "all", description="'open' (not yet complete), 'completed' (in the window) or 'all' (both)"
    ),
    work_order_id: Optional[int] = Query(
        None, description="Only this laser job's nests, or the nests of this assembly job's laser children"
    ),
    work_center_id: Optional[int] = Query(None, description="Only nests queued at this work center"),
    completed_from: Optional[date] = Query(
        None,
        description=f"Completed-nest window. {LOCAL_DATE_FROM_DESCRIPTION}. Default: the last 90 days, or no window when work_order_id is set",
    ),
    completed_to: Optional[date] = Query(None, description=f"Completed-nest window. {LOCAL_DATE_TO_DESCRIPTION}"),
    limit: int = Query(DEFAULT_LIST_LIMIT, ge=1, le=MAX_LIST_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(_UNTIED_NEST_READ_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """Laser nests with no sheet tied: open nests, plus nests completed in the window.

    A nest is untied when no live (not cancelled) operation-scoped material tie names its operation. Each
    row carries the job, program number, sheet descriptor and the sheet matcher's answer;
    ``proposed_tie`` (set only when the matcher identified one part and the job is not
    finished) is the exact body for ``POST /work-orders/{work_order_id}/material-allocations``.
    A nest on a finished job is listed with ``tieable: false``.

    Pure read: writes no ledger row, audit row or event. Open nests first, then completed
    ones newest first.
    """
    window_start, window_end = company_date_window(db, company_id, completed_from, completed_to)
    return list_untied_nests(
        db,
        company_id,
        UntiedNestFilters(
            status=status,
            work_order_id=work_order_id,
            work_center_id=work_center_id,
            completed_from=window_start,
            completed_to=window_end,
            limit=limit,
            offset=offset,
        ),
    )


@router.get("/untied/coverage", response_model=NestTieCoverageResponse)
def get_laser_nest_tie_coverage(
    months: int = Query(DEFAULT_COVERAGE_MONTHS, ge=1, le=MAX_COVERAGE_MONTHS),
    db: Session = Depends(get_db),
    current_user: User = Depends(_UNTIED_NEST_READ_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """Per company-local month: completed laser nests and how many carried a sheet tie.

    One entry per month for the last ``months`` months (the current one included), zeros
    included, oldest first. Pure read.
    """
    first_month = coverage_first_month(db, company_id, months)
    window_start, _ = company_date_window(db, company_id, first_month, None)
    return nest_tie_coverage(db, company_id, first_month, months, window_start)


@router.get("/untied/sheet-report", response_model=UntiedSheetReportResponse)
def get_untied_sheet_report(
    completed_from: Optional[date] = Query(
        None,
        description=f"{LOCAL_DATE_FROM_DESCRIPTION}. Default (neither date given): the last 90 days",
    ),
    completed_to: Optional[date] = Query(None, description=LOCAL_DATE_TO_DESCRIPTION),
    db: Session = Depends(get_db),
    current_user: User = Depends(_UNTIED_NEST_READ_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """Completed untied nests grouped by sheet spec: sheets burned and the matched stock part.

    Sizes the sheet that left stock without a deduction. Each group names the matcher's
    part and any scheduled / in-progress cycle count already scoped to it, so the office
    can count that part through the existing ``POST /inventory/cycle-counts``. Grouping
    reads free-text descriptors and is approximate. Pure read: no back-dated ledger rows.
    """
    window_start, window_end = company_date_window(db, company_id, completed_from, completed_to)
    return untied_sheet_report(db, company_id, window_start, window_end)


@router.get("/work-orders/{work_order_id}/tie-summary", response_model=WorkOrderNestTieSummary)
def get_work_order_nest_tie_summary(
    work_order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(_UNTIED_NEST_READ_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """'N of M nests have no sheet tied' for one job: its own nests plus its laser child jobs'.

    For the Work Order Detail materials panel and the Release confirm, where it is a
    warning only -- release never refuses an untied nest. A job with no nests answers
    ``nest_count: 0``. Pure read.
    """
    work_order = (
        tenant_query(db, WorkOrder, company_id)
        .filter(WorkOrder.id == work_order_id, WorkOrder.is_deleted == False)  # noqa: E712
        .first()
    )
    if work_order is None:
        raise HTTPException(status_code=404, detail="Work order not found")
    return work_order_nest_tie_summary(db, company_id, work_order)


# --------------------------------------------------------------------------- #
# Nest replacement (migration 138): shared upload helpers + the company log.
# --------------------------------------------------------------------------- #

# Who may read the company-wide replacement log: the office roles that plan, run and
# answer for the laser work. One nest's own history (``GET /{id}/revisions``) is open to
# any signed-in user, like the nest PDF itself.
# Deliberately role-only (no Engineering grant, migration 140), like the nest write gate above.
_NEST_REVISION_LOG_ROLES = require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR, UserRole.QUALITY])
NEST_REVISION_LOG_MAX_LIMIT = 200


def refuse_api_token_nest_replace(user: User) -> None:
    """403 for every API token, before anything is read: a nest replacement is a person's judgment."""
    if is_api_token_credential(user):
        raise HTTPException(status_code=403, detail=API_TOKEN_NEST_REPLACE)


def read_replacement_pdf(file: UploadFile) -> UploadedPdf:
    """The replacement nest PDF, checked (PDF only, 50 MB cap, not empty) and read.

    The size is judged before the body is read (413), with the same cap as
    ``POST /laser-nests/extract`` -- the planner usually runs that on the same file first.
    Synchronous: both replace routes are plain ``def`` routes (FastAPI runs them in its
    threadpool, like every other sync route), and Starlette has already spooled the part, so
    this is a bounded read of a local temporary file.
    """
    file_name = (file.filename or "").strip() or "nest.pdf"
    is_pdf = file.content_type == "application/pdf" or file_name.lower().endswith(".pdf")
    if not is_pdf:
        raise HTTPException(status_code=400, detail="The replacement nest must be a PDF")
    ensure_upload_within_limit(file, LASER_NEST_EXTRACT_MAX_BYTES)
    content = read_upload_within_limit_sync(file, LASER_NEST_EXTRACT_MAX_BYTES)
    if not content:
        raise HTTPException(status_code=400, detail="The replacement nest PDF is empty")
    return UploadedPdf(content=content, file_name=file_name, mime_type="application/pdf")


def parse_replace_values(raw: Optional[str]) -> LaserNestReplaceValues:
    """The ``values`` form field (a JSON object) as ``LaserNestReplaceValues``; 422 when malformed."""
    if raw is None or not raw.strip():
        return LaserNestReplaceValues()
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="values must be a JSON object") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="values must be a JSON object")
    try:
        return LaserNestReplaceValues.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error.get('loc', ())) or 'values'}: {error.get('msg')}"
            for error in exc.errors()
        )
        raise HTTPException(status_code=422, detail=f"values: {problems}") from exc


def nest_replace_storage() -> DocumentStorage:
    """The document upload route's storage seam (read at call time, so its test patches apply)."""
    from app.api.endpoints import documents as documents_endpoint

    return DocumentStorage(backend=documents_endpoint.get_storage(), local_dir=documents_endpoint.UPLOAD_DIR)


def discard_unpublished_bytes(storage: DocumentStorage) -> None:
    """Remove every blob a refused replacement stored. Earlier revisions are never touched.

    Only for a failure BEFORE the commit was attempted (:func:`commit_replacement`): once COMMIT
    has been sent, a failure is ambiguous -- the document row may be committed -- and deleting its
    bytes could leave a released document with no file.
    """
    for ref in storage.stored_refs:
        try:
            storage.backend.delete(ref)
        except Exception:  # noqa: BLE001 - best-effort compensation, never masks the real error
            logger.error("Could not remove an unpublished nest replacement upload")
    storage.stored_refs.clear()


def commit_replacement(db: Session, storage: DocumentStorage) -> None:
    """Commit a replacement. A failure here is AMBIGUOUS (the commit may have reached the database),
    so the stored bytes are kept, never discarded: an orphaned blob is recoverable, a committed
    document without its file is not."""
    try:
        db.commit()
    except Exception:
        db.rollback()
        if storage.stored_refs:
            logger.error(
                "A nest replacement commit failed after its PDF was stored; the stored file was kept because "
                "the commit may have completed"
            )
        raise


@router.get("/revisions", response_model=LaserNestRevisionListResponse)
def list_laser_nest_revisions(
    work_order_id: Optional[int] = Query(None, description="Only replacements of nests on this laser work order"),
    template_id: Optional[int] = Query(None, description="Only replacements of nests inside this template"),
    cnc_number: Optional[str] = Query(
        None, max_length=100, description="Substring of the nest label (CNC number, else nest name)"
    ),
    limit: int = Query(50, ge=1, le=NEST_REVISION_LOG_MAX_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_REVISION_LOG_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """The company's laser nest change log: every replacement, work-order and template, newest first.

    Each row records the reason (category + notes), every changed field (old and new), the old
    and new PDF, and -- for a work-order nest -- the runs done, planned runs and operation
    status when it was replaced. A PDF the caller may not open is shown as null. Pure read.

    Declared as a static ``/revisions`` GET so it is matched ahead of the ``/{laser_nest_id}`` routes.
    """
    rows, total = company_revisions(
        db,
        company_id,
        work_order_id=work_order_id,
        template_id=template_id,
        cnc_number=cnc_number,
        limit=limit,
        offset=offset,
    )
    return LaserNestRevisionListResponse(
        revisions=[LaserNestRevisionResponse(**row) for row in serialize_revisions(db, company_id, current_user, rows)],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/extract", response_model=LaserNestPdfExtractionResponse)
async def extract_laser_nest_from_pdf(
    file: UploadFile = File(...),
    filename_is_cnc_hint: bool = Form(
        True,
        description=(
            "Whether the file name may be read as the CNC number. True (the default) lets the reader "
            "use it as a hint and fall back to the file-name stem when the sheet shows none. False "
            "takes the CNC number from the sheet only and leaves it null when the sheet shows none; "
            "the nest-replace dialog sends False, because a replacement PDF's name often carries a "
            "revision suffix."
        ),
    ),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """Auto-extract nest fields (CNC #, material, size) from a single nest PDF.

    Stateless: no DB write, no audit. Feeds the manual-modal auto-fill -- the
    planner still verifies and saves. ``company_id`` is passed through for
    tenant-scoped AI-usage telemetry on the underlying ``run_llm_task`` call.
    PDFs over 50 MB are refused with 413 before any work runs; a PDF over the
    extractor's ~20 MB native-document cap is still read, via the text fallback.

    ``planned_runs`` is null, and ``confidence`` "low", whenever the run count was
    not cleanly read as a whole number from 1 to 9,999; a count above 9,999 also
    adds a ``warning``.

    Declared as a static literal ``/extract`` POST so it is matched ahead of the
    dynamic ``/{laser_nest_id}`` routes.
    """
    file_name = file.filename or "nest.pdf"
    is_pdf = file.content_type == "application/pdf" or file_name.lower().endswith(".pdf")
    if not is_pdf:
        raise HTTPException(status_code=400, detail="Only PDF files are supported for nest extraction")

    # Size first (413 without reading a byte when Starlette already counted too many), then a
    # read bounded at LASER_NEST_EXTRACT_MAX_BYTES + 1. Both run BEFORE the temp file exists, so a
    # refused upload writes nothing to disk. A 413 is a refusal of the request, not an extraction
    # failure, so it does not break the "never raises" contract below.
    ensure_upload_within_limit(file, LASER_NEST_EXTRACT_MAX_BYTES)
    content = await read_upload_within_limit(file, LASER_NEST_EXTRACT_MAX_BYTES)

    # extract_nest_fields_from_pdf is sync + blocking (native-PDF document block,
    # or flattened-text fallback, + LLM call); run it off the event loop. It NEVER
    # raises -- a bad PDF degrades to a filename-only result with a warning.
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as temp:
            # Capture the path BEFORE the write, so a failed write still hits
            # the finally cleanup and never leaks the temp file.
            temp_path = temp.name
            temp.write(content)
        result = await run_in_threadpool(
            extract_nest_fields_from_pdf,
            temp_path,
            file_name,
            company_id,
            filename_is_cnc_hint=filename_is_cnc_hint,
        )
    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)

    # The run count is AI output and never reaches the response raw. Handed over
    # as-is, "N/A", "3 sheets" or 2.5 failed the response model's int check (a
    # 500 the manual modal swallowed, losing every other pre-filled field), and an
    # 11-digit misread pre-filled the form with a count the manual-create route
    # refuses. The package preview's own rule decides (``read_extracted_planned_runs``);
    # this door only turns its floored, not-read 1 into a real null.
    runs = read_extracted_planned_runs(result)
    # The parts table, for the Replace nest dialog's parts difference. Deterministic and never
    # raises (a failure is a warning on the parse); nothing is matched or written.
    report = await run_in_threadpool(read_nest_report, content)
    parts_table = parts_table_preview_dict(report, result.get("cnc_number"))

    return LaserNestPdfExtractionResponse(
        cnc_number=result.get("cnc_number"),
        material=result.get("material"),
        thickness=result.get("thickness"),
        sheet_size=result.get("sheet_size"),
        planned_runs=runs.count if runs.was_read else None,
        confidence=runs.confidence,
        source=result.get("source", "none"),
        warning=runs.warning,
        passes=result.get("passes"),
        parts_table=parts_table,
    )


def _load_nest(db: Session, laser_nest_id: int, company_id: int) -> LaserNest:
    """Load a non-deleted, tenant-scoped nest eager on its operation + document.

    Returns 404 for a missing nest, a cross-tenant nest, OR a soft-deleted nest
    (a soft-deleted nest is treated as gone for all per-nest operations).
    """
    nest = (
        db.query(LaserNest)
        .options(joinedload(LaserNest.operation), joinedload(LaserNest.document))
        .filter(
            LaserNest.id == laser_nest_id,
            LaserNest.company_id == company_id,
            LaserNest.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if not nest:
        raise HTTPException(status_code=404, detail="Laser nest not found")
    return nest


def _nest_old_values(nest: LaserNest) -> dict:
    return {
        "nest_name": nest.nest_name,
        "cnc_number": nest.cnc_number,
        "planned_runs": nest.planned_runs,
        "material": nest.material,
        "thickness": nest.thickness,
        "sheet_size": nest.sheet_size,
        "document_id": nest.document_id,
    }


@router.post("/parts/match", response_model=NestPartsMatchResponse)
def match_laser_nest_parts(
    payload: NestPartsMatchRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """Re-run the nest parts matcher after the planner picks a unit or types the unit count.

    A pure read: nothing is written, no audit row, no event. Only an exact, unique find number
    on the unit's live BOM is ever ``proposed``; everything else comes back ``unmatched`` with
    its candidates. The find number is re-derived on the server from each row's
    ``reference_raw`` (a client cannot send one). ``unit_part_id`` must be a live part of the
    active company (404). The quantity cross-check runs only when ``units`` is sent and is
    advisory.
    """
    if payload.unit_part_id is not None and resolve_nest_unit(db, company_id, payload.unit_part_id) is None:
        raise HTTPException(status_code=404, detail=NEST_UNIT_NOT_FOUND_DETAIL)
    inputs = []
    raw_rows = {}
    for nest in payload.nests:
        rows = []
        for row in nest.rows:
            find_number, flags = parse_find_number(row.reference_raw)
            runs = nest.runs or 0
            rows.append(
                {
                    "row_index": row.row_index,
                    "label_no": row.row_index,
                    "reference_raw": row.reference_raw,
                    "find_number": find_number,
                    "flags": list(flags),
                    "sheet_qty": row.sheet_qty,
                    "total_qty": row.total_qty,
                    "missing_qty": row.missing_qty,
                    "qty_per_run": row.sheet_qty // runs if runs and row.sheet_qty % runs == 0 else None,
                }
            )
        raw_rows[nest.key] = rows
        inputs.append(NestMatchInput(key=nest.key, job=nest.job, rows=nest_rows_from_dicts(rows)))
    result = match_nests(
        db, company_id=company_id, nests=inputs, unit_part_id=payload.unit_part_id, units=payload.units
    )
    nests = []
    for nest in payload.nests:
        nest_result = result["nests"][nest.key]
        nests.append(
            {
                "key": nest.key,
                "unit": nest_result["unit"],
                "unit_candidates": nest_result["unit_candidates"],
                "rows": merge_nest_matches(raw_rows[nest.key], nest_result),
                "warnings": nest_result["warnings"],
            }
        )
    return {"nests": nests, "quantity_warnings": result["quantity_warnings"]}


# --------------------------------------------------------------------------- #
# Backfill nest parts from the stored nest PDFs (PR 6c, no migration)
# --------------------------------------------------------------------------- #
BACKFILL_AUDIT_UNAVAILABLE_DETAIL = (
    "The audit record for the laser nest parts backfill could not be saved; nothing was changed. Retry."
)
BACKFILL_RACE_DETAIL = "A laser nest was given parts rows while this backfill ran. Refresh the backfill list."


def refuse_non_person_nest_part_backfill(user: User) -> None:
    """403 for an API token and for a crew-station badge token, before anything is read: the
    backfill records which parts a planner accepted, a person's judgment in their own session.
    A badge-only sign-in (badge, no PIN) is refused too, with the part change log's text (owner
    ruling 2026-12-10: a badge alone may raise a floor suggestion, nothing more)."""
    if is_api_token_credential(user) or not is_interactive_person(user):
        raise HTTPException(status_code=403, detail=API_TOKEN_NEST_PART_BACKFILL)
    assert_not_badge_only(user)


_NEST_PART_ROW_UNIQUE = "uq_laser_nest_parts_company_nest_row"


def _is_nest_part_row_race(exc: IntegrityError) -> bool:
    """True only for the (company, nest, row_index) unique: Postgres names the constraint, SQLite
    names its columns. Any other integrity failure (a CHECK, an FK) is not a race and re-raises."""
    text = str(getattr(exc, "orig", exc))
    return _NEST_PART_ROW_UNIQUE in text or (
        "UNIQUE constraint failed: laser_nest_parts.company_id, laser_nest_parts.laser_nest_id" in text
    )


@router.post("/parts/backfill/preview", response_model=LaserNestPartsBackfillPreviewResponse)
def preview_laser_nest_parts_backfill(
    payload: LaserNestPartsBackfillPreviewRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """Re-read the parts table of stored nest PDFs for nests that have no parts rows yet.

    A pure read: nothing is written, no audit row, no event. Lists live nests on live work orders
    whose stored PDF the caller may open, oldest first, one page at a time; each carries the parsed
    table and the matcher's ADVISORY proposals (only an exact, unique find number on the unit's live
    BOM is ever ``proposed``). Deterministic text-layer parsing only -- no AI: a PDF with no
    readable table comes back ``can_commit: false``. API tokens and crew-station badges: 403.
    """
    refuse_non_person_nest_part_backfill(current_user)
    return build_backfill_preview(
        db,
        company_id=company_id,
        user=current_user,
        limit=payload.limit,
        offset=payload.offset,
        work_order_id=payload.work_order_id,
        unit_part_id=payload.unit_part_id,
        units=payload.units,
    )


@router.post("/parts/backfill/commit", response_model=LaserNestPartsBackfillCommitResponse)
def commit_laser_nest_parts_backfill(
    payload: LaserNestPartsBackfillCommitRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Record the parts a planner accepted on nests that have no parts rows yet. All or nothing.

    The rows are re-read from each nest's stored PDF on the server; the request carries only the
    accepted ``row_index`` -> ``part_id`` pairs. Accepted rows are stored ``confirmed`` (a
    ``confirmed`` ledger row each); every other row of the table is stored ``unmatched``, never as
    an unreviewed proposal. 409 when a nest already has parts rows or carries a different PDF than
    ``document_id``, or when its PDF has no readable table; 404 for a nest (or its PDF) the caller
    cannot see. One REQUIRED audit row per nest (``source: backfill``): 503 and nothing saved when
    it cannot be written. API tokens and crew-station badges: 403.
    """
    refuse_non_person_nest_part_backfill(current_user)
    planned = plan_backfill(db, company_id=company_id, user=current_user, nests=payload.nests)
    try:
        with required_audit(db, BACKFILL_AUDIT_UNAVAILABLE_DETAIL):
            results = write_backfill(db, company_id=company_id, user=current_user, audit=audit, planned=planned)
        db.commit()
    except IntegrityError as exc:
        # The unique (company, nest, row_index) caught a concurrent backfill or import.
        db.rollback()
        if not _is_nest_part_row_race(exc):
            raise
        raise HTTPException(status_code=409, detail=BACKFILL_RACE_DETAIL) from exc
    except HTTPException:
        db.rollback()
        raise
    return {"nests": results}


@router.post("/parts/backfill/commit-unit", response_model=LaserNestPartsBackfillCommitUnitResponse)
def commit_laser_nest_parts_backfill_unit(
    payload: LaserNestPartsBackfillCommitUnitRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Tag the assembly / unit on nests that have no parts rows yet, without confirming cut parts.

    Each nest must name ``unit_part_id``. The stored PDF is re-read; every table row is stored
    ``unmatched`` with that unit and no part. Same compare-and-swap, document visibility (404)
    and required audit as the full commit (``source: backfill_unit``). The nest then leaves the
    backfill list. API tokens and crew-station badges: 403.
    """
    refuse_non_person_nest_part_backfill(current_user)
    planned = plan_unit_backfill(db, company_id=company_id, user=current_user, nests=payload.nests)
    try:
        with required_audit(db, BACKFILL_AUDIT_UNAVAILABLE_DETAIL):
            results = write_unit_backfill(db, company_id=company_id, user=current_user, audit=audit, planned=planned)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if not _is_nest_part_row_race(exc):
            raise
        raise HTTPException(status_code=409, detail=BACKFILL_RACE_DETAIL) from exc
    except HTTPException:
        db.rollback()
        raise
    return {"nests": results}


# --------------------------------------------------------------------------- #
# AI fallback for nest PDFs with no text layer (PR 6d, no migration)
# --------------------------------------------------------------------------- #
def refuse_non_person_nest_part_ai_read(user: User) -> None:
    """403 for an API token, a crew-station badge token and a badge-only sign-in, before anything is
    read: the AI read is an explicit action by a person signed in as themselves."""
    if is_api_token_credential(user) or not is_interactive_person(user):
        raise HTTPException(status_code=403, detail=API_TOKEN_NEST_PART_AI_READ)
    assert_not_badge_only(user)


def _parse_source_pages(raw: Optional[str]) -> Optional[list[int]]:
    if raw is None or not raw.strip():
        return None
    try:
        pages = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="source_pages must be a JSON array of page numbers") from exc
    if (
        not isinstance(pages, list)
        or not pages
        or len(pages) > 500
        or not all(isinstance(page, int) and not isinstance(page, bool) and page >= 1 for page in pages)
    ):
        raise HTTPException(status_code=400, detail="source_pages must be a JSON array of page numbers")
    return pages


@router.post("/parts/ai-read", response_model=LaserNestPartsAiReadResponse)
async def ai_read_laser_nest_parts_from_package(
    file: UploadFile = File(..., description="The package being imported: the same file the preview read."),
    source_file: str = Form(..., min_length=1, max_length=1000, description="The import-review row's source_file."),
    source_pages: Optional[str] = Form(
        None, description="The row's source_pages as a JSON array (a bare-PDF package only)."
    ),
    unit_part_id: Optional[int] = Form(None, gt=0, description="The unit to match against (else the job prefix)."),
    units: Optional[int] = Form(None, ge=1, le=NEST_PARTS_MAX_UNITS, description="Units in the job; blank skips."),
    cnc_number: Optional[str] = Form(None, max_length=100, description="The row's CNC number, for the cross-check."),
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """Read one import-review nest's parts table with AI, for a nest PDF with no text layer.

    An explicit action, never automatic: the text-layer reader runs first and a PDF whose table it
    can read is refused **409** without calling the AI. With the company's AI egress off the PDF is
    not read or sent (**403**, "AI reading is turned off ..."). The PDF must be at most 10 MB and 3
    pages (**409**). The model only transcribes cells; the find number is derived on the server and
    only an exact, unique find number on the unit's live BOM is ``proposed``.

    Writes nothing (the call's usage telemetry aside). Send the returned ``ai_read_token`` on the
    row's ``ai_read_token`` in the import commit to save the rows -- always as proposals
    (``match_source`` ``ai``), each confirmed afterwards by a person. API tokens, crew-station badges
    and badge-only sign-ins: **403**. Admin / Manager / Supervisor.
    """
    refuse_non_person_nest_part_ai_read(current_user)
    assert_ai_egress_allowed(company_id)
    pages = _parse_source_pages(source_pages)
    if unit_part_id is not None and resolve_nest_unit(db, company_id, unit_part_id) is None:
        raise HTTPException(status_code=404, detail=NEST_UNIT_NOT_FOUND_DETAIL)
    ensure_upload_within_limit(file, LASER_NEST_EXTRACT_MAX_BYTES)
    content = await read_upload_within_limit(file, LASER_NEST_EXTRACT_MAX_BYTES)
    pdf = await run_in_threadpool(
        nest_pdf_from_package,
        content,
        filename=file.filename or "package.zip",
        content_type=file.content_type,
        source_file=source_file,
        source_pages=pages,
    )
    reply = await run_in_threadpool(read_parts_table_with_ai, pdf, company_id=company_id)
    parse = parse_from_ai_table(reply.table)
    table, quantity_warnings = matched_preview(
        db, company_id=company_id, parse=parse, unit_part_id=unit_part_id, units=units, extracted_cnc=cnc_number
    )
    token = (
        sign_ai_read(
            reply,
            binding=ai_import_binding(
                package_sha256=ai_sha256_hex(content), source_file=source_file, source_pages=pages
            ),
            company_id=company_id,
            user_id=current_user.id,
        )
        if parse.rows
        else None
    )
    return {
        "read_by": "ai",
        "source_file": source_file.strip(),
        "parts_table": table,
        "quantity_warnings": quantity_warnings,
        "ai_read_token": token,
        "model": reply.model,
        "prompt_version": reply.prompt_version,
    }


AI_READ_STORED_UNREADABLE_DETAIL = (
    "Laser nest {label}: its stored PDF could not be opened, so nothing was sent to the AI."
)


@router.post("/{laser_nest_id}/parts/ai-read", response_model=LaserNestPartsAiReadResponse)
def ai_read_stored_laser_nest_parts(
    laser_nest_id: int,
    payload: Optional[LaserNestPartsAiReadRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """Read a stored nest PDF's parts table with AI, for the backfill screen (no text layer).

    Only a live nest on a live work order whose stored PDF the caller may open (else **404**), with
    no parts rows yet (**409**). The same gates as the import-review read: AI egress off **403**
    (nothing read or sent), a PDF whose table the text layer gives **409** (the AI is not called), at
    most 10 MB and 3 pages (**409**). Writes nothing but the call's usage telemetry. Send the
    returned ``ai_read_token`` on the nest's ``ai_read_token`` in
    ``POST /laser-nests/parts/backfill/commit`` (with no accepted rows) to save the rows as
    proposals (``match_source`` ``ai``, audit ``source: ai``); a person confirms each on the
    unmatched-parts worklist. API tokens, crew-station badges and badge-only sign-ins: **403**.
    """
    refuse_non_person_nest_part_ai_read(current_user)
    assert_ai_egress_allowed(company_id)
    request = payload or LaserNestPartsAiReadRequest()
    nest = visible_backfill_nest_or_404(db, company_id=company_id, user=current_user, nest_id=laser_nest_id)
    label = nest.cnc_number or nest.nest_name or f"#{nest.id}"
    if nest_has_parts_rows(db, nest.id, company_id):
        raise HTTPException(status_code=409, detail=BACKFILL_ALREADY_HAS_PARTS_DETAIL.format(label=label))
    if request.unit_part_id is not None and resolve_nest_unit(db, company_id, request.unit_part_id) is None:
        raise HTTPException(status_code=404, detail=NEST_UNIT_NOT_FOUND_DETAIL)
    content, _warning = stored_document_bytes(nest.document)
    if content is None:
        raise HTTPException(status_code=409, detail=AI_READ_STORED_UNREADABLE_DETAIL.format(label=label))
    reply = read_parts_table_with_ai(content, company_id=company_id)
    parse = parse_from_ai_table(reply.table)
    table, quantity_warnings = matched_preview(
        db,
        company_id=company_id,
        parse=parse,
        unit_part_id=request.unit_part_id,
        units=request.units,
        extracted_cnc=nest.cnc_number,
    )
    token = (
        sign_ai_read(
            reply,
            binding=ai_backfill_binding(
                laser_nest_id=nest.id, document_id=nest.document_id, document_sha256=ai_sha256_hex(content)
            ),
            company_id=company_id,
            user_id=current_user.id,
        )
        if parse.rows
        else None
    )
    return {
        "read_by": "ai",
        "laser_nest_id": nest.id,
        "document_id": nest.document_id,
        "parts_table": table,
        "quantity_warnings": quantity_warnings,
        "ai_read_token": token,
        "model": reply.model,
        "prompt_version": reply.prompt_version,
    }


@router.get("/parts/unmatched", response_model=UnmatchedNestPartListResponse)
def list_unmatched_laser_nest_parts(
    status: UnmatchedNestPartStatus = Query(
        "unmatched", description="'unmatched' (no part yet) or 'proposed' (a suggestion nobody has confirmed)"
    ),
    work_order_id: Optional[int] = Query(
        None, ge=1, description="Only this laser job's nests, or the nests of this assembly job's laser children"
    ),
    unit_part_id: Optional[int] = Query(None, ge=1, description="Only rows read against this unit (assembly) part"),
    laser_nest_id: Optional[int] = Query(None, ge=1, description="Only this nest's rows"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(_UNTIED_NEST_READ_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """Laser nest parts-table rows a planner still has to decide: the unmatched-parts worklist.

    Rows on live nests of live work orders whose ``status`` is ``unmatched`` (the default) or
    ``proposed``, ordered by work order, nest and row. Each row carries what the PDF printed
    (find number, flags, Sheet / Total / Missing), the unit it was read against, and the matcher
    re-run on that unit's live BOM: ``reason`` (why nothing was proposed) and ``candidates`` (the
    lines it would offer, never a pick). ``unit_lines`` lists each unit's BOM lines once, for a
    picker. Only an exact, unique find number is ever proposed; nothing is matched by part number
    or description. The raw reference text is null when you may not open the nest PDF.

    Admin / Manager / Supervisor. Pure read: writes no link, ledger row, audit row or event.
    """
    return list_unmatched_nest_parts(
        db,
        company_id,
        current_user,
        UnmatchedNestPartFilters(
            status=status,
            work_order_id=work_order_id,
            unit_part_id=unit_part_id,
            laser_nest_id=laser_nest_id,
            limit=limit,
            offset=offset,
        ),
    )


@router.get("/no-assembly", response_model=NoAssemblyNestListResponse)
def list_laser_nests_with_no_assembly(
    work_order_id: Optional[int] = Query(None, ge=1, description="Only this laser job's nests"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(_UNTIED_NEST_READ_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """Laser nest work orders that still have a live nest with no assembly.

    One row per work order. A nest is untagged when ``nest_units`` resolves to
    ``[]`` — no stored ``unit_part_id``, no parts-row unit, and no laser-child
    parent / own part. ``programs`` lists every live nest on the job.
    Pure read: writes nothing. Admin / Manager / Supervisor.
    """
    return list_nests_with_no_assembly(db, company_id, work_order_id=work_order_id, limit=limit, offset=offset)


NEST_PART_AUDIT_UNAVAILABLE_DETAIL = (
    "The audit record for this laser nest parts decision could not be saved; nothing was changed. Retry."
)


@router.put("/parts/{nest_part_id}", response_model=LaserNestPartResponse)
def update_laser_nest_part(
    nest_part_id: int,
    payload: LaserNestPartUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Assign, confirm or clear the part one stored laser nest parts-table row cuts (the worklist's verb).

    ``part_id`` null clears the row to ``unmatched``; a part leaves it ``proposed``, or with
    ``confirm`` true confirms it (stamped with you and now, and a ``confirmed`` record written to
    the nest-parts ledger). Any live part of the active company may be picked; nothing is matched
    by part number or description. ``version`` is the row's value as you last read it.

    Refused before anything is written: **403** for any API token (which part a nest cuts is a
    person's judgment); **404** when the row is not on a live nest of a live work order, or the
    part is not a live part; **409** when the row is already confirmed (it changes only by a nest
    replacement or re-import) or ``version`` is stale. Admin / Manager / Supervisor. The audit
    record is required: if it cannot be written nothing is saved (503).
    """
    if is_api_token_credential(current_user):
        raise HTTPException(status_code=403, detail=API_TOKEN_NEST_PART_ASSIGN)
    with required_audit(db, NEST_PART_AUDIT_UNAVAILABLE_DETAIL):
        nest, row = assign_nest_part(
            db,
            nest_part_id=nest_part_id,
            company_id=company_id,
            user_id=current_user.id,
            part_id=payload.part_id,
            confirm=payload.confirm,
            version=payload.version,
            audit=audit,
        )
        from app.services.laser_nest_unit_service import sync_nest_unit_from_parts

        sync_nest_unit_from_parts(db, nest, company_id=company_id)
        db.commit()
    db.refresh(row)
    return nest_part_response(db, company_id, current_user, nest, [row])[0]


NEST_UNIT_AUDIT_UNAVAILABLE_DETAIL = (
    "The audit record for this nest assembly tag could not be saved; nothing was changed. Retry."
)


@router.post("/{laser_nest_id}/unit", response_model=LaserNestManualResponse)
def set_laser_nest_unit(
    laser_nest_id: int,
    payload: LaserNestUnitUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Set or clear the assembly / unit for this nest's laser work order.

    ``unit_part_id`` null clears the tag. A live part of the active company is
    required otherwise (404). A newly assigned part that is a component of an
    active, non-deleted BOM is refused 400 — pick the main assembly. Every live
    nest on the same laser-cutting work order is stamped to that one assembly,
    including parts-table rows and the package header when the nests agree. A
    nest with no work order is tagged alone. Admin / Manager / Supervisor. Any
    API token is 403. The audit records are required: if they cannot be written
    nothing is saved (503).
    """
    if is_api_token_credential(current_user) or not is_interactive_person(current_user):
        raise HTTPException(status_code=403, detail=API_TOKEN_NEST_UNIT)
    assert_not_badge_only(current_user)
    nest = _load_nest(db, laser_nest_id, company_id)
    assert_office_unit_is_main_assembly(db, company_id, payload.unit_part_id)
    with required_audit(db, NEST_UNIT_AUDIT_UNAVAILABLE_DETAIL):
        written = apply_laser_work_order_unit_part_id(db, nest, payload.unit_part_id, company_id=company_id)
        work_order_ids = sorted(
            {
                target.operation.work_order_id
                for target, _old_unit, _old_cleared in written
                if target.operation is not None and target.operation.work_order_id is not None
            }
        )
        for target, old_unit, old_cleared in written:
            audit.log_update(
                resource_type="laser_nest",
                resource_id=target.id,
                resource_identifier=target.cnc_number or target.nest_name,
                old_values={"unit_part_id": old_unit, "unit_assembly_cleared": old_cleared},
                new_values={
                    "unit_part_id": target.unit_part_id,
                    "unit_assembly_cleared": bool(target.unit_assembly_cleared),
                },
                extra_data={
                    "source": "nest_unit",
                    "scope": "laser_work_order",
                    "applied_from_laser_nest_id": nest.id,
                    "work_order_ids": work_order_ids,
                    "laser_nest_ids": [item.id for item, _old, _cleared in written],
                },
            )
        db.commit()
    db.refresh(nest)
    payload_units = nest_unit_payload(db, company_id, nest)
    nest.nest_units = payload_units
    return LaserNestManualResponse(**manual_nest_response_dict(nest, current_user))


@router.patch("/{laser_nest_id}", response_model=LaserNestManualResponse)
def update_laser_nest(
    laser_nest_id: int,
    payload: LaserNestUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Edit a manual laser nest. Lowering planned_runs below completed_runs is allowed (over-run is
    acceptable); RAISING it on a completed nest, or on a finished laser work order, is refused 409.
    An API token may not lower planned_runs once work is recorded on the nest (403).

    A nest's planned runs are its operation's target, so raising them on a COMPLETE nest would
    turn a completed operation into a short one with nothing declared (owner ruling 1: a
    completed operation is never short), and on a COMPLETE / CLOSED / CANCELLED laser work order
    would re-target a finished job. Refused before any write; add a nest (or a new work order)
    for the extra runs instead. Every other field stays editable, at any status.

    A standing API token LOWERING planned_runs once the nest's operation has recorded good,
    scrap, a start or any labor is refused **403** (``API_TOKEN_COUNT_JUDGMENT``), before any
    write: it lowers the operation's target and the laser work order's derived order, deciding
    the missing runs were never started -- this PR's extension of the 2026-11-07 decision, the
    per-nest twin of the token rule on ``quantity_ordered``. A person, and a token lowering an
    untouched nest, are unchanged.
    """
    nest = _load_nest(db, laser_nest_id, company_id)
    old_values = _nest_old_values(nest)

    fields = payload.model_dump(exclude_unset=True)
    planned_runs_changed = "planned_runs" in fields and fields["planned_runs"] != nest.planned_runs

    # Owner ruling 1 (the same rule PUT /work-orders/{id} applies to raising quantity_ordered
    # after a stage completed) and this PR's credential rule on lowering, judged before the
    # first write so a refusal leaves the nest, its operation and the work order's derived
    # quantity untouched. ONE implementation, shared with the replace verb.
    if planned_runs_changed:
        assert_planned_runs_change_allowed(db, nest, fields["planned_runs"], user=current_user, company_id=company_id)

    if "cnc_number" in fields:
        cnc = (fields["cnc_number"] or "").strip()
        nest.cnc_number = cnc or None
    if "nest_name" in fields:
        nest.nest_name = (fields["nest_name"] or "").strip() or nest.nest_name
    if "planned_runs" in fields and fields["planned_runs"] is not None:
        nest.planned_runs = fields["planned_runs"]
    # Canonicalized on the way in, exactly as on the import paths -- an edit is
    # another way a nest is written, and a hand-typed "144x60" here would
    # reintroduce the fragmentation the import normalization removes. The audit
    # row below records the STORED value, so the chain shows what the column
    # actually holds rather than what was typed.
    if "material" in fields:
        nest.material = normalize_material(fields["material"])
    if "thickness" in fields:
        nest.thickness = normalize_thickness(fields["thickness"])
    if "sheet_size" in fields:
        nest.sheet_size = normalize_sheet_size(fields["sheet_size"])

    if planned_runs_changed:
        # Reverse-sync the operation's component_quantity + child WO rollup.
        sync_laser_nest_to_operation(db, nest)

    audit.log_update(
        resource_type="laser_nest",
        resource_id=nest.id,
        resource_identifier=nest.cnc_number or nest.nest_name,
        old_values=old_values,
        new_values=_nest_old_values(nest),
    )
    db.commit()
    db.refresh(nest)
    return LaserNestManualResponse(**manual_nest_response_dict(nest, current_user))


# A nest's parts table was read out of its PDF, and its rows are shown (or withheld) by that PDF's
# access level. Swapping or removing the PDF underneath would leave text from one document judged
# by another's level, so the door for a nest with a parts table is Replace Nest, which clears and
# re-proposes the rows and records the confirmed ones.
NEST_PARTS_PDF_CHANGE_DETAIL = (
    "This nest's parts table was read from its current PDF. Use Replace Nest to change the PDF, so the parts are "
    "read again and the confirmed links are recorded."
)


@router.post("/{laser_nest_id}/attach-document", response_model=LaserNestManualResponse)
def attach_laser_nest_document(
    laser_nest_id: int,
    payload: LaserNestAttachDocument,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Attach an already-uploaded PDF Document (from /documents/upload) to a nest.

    PDF-only: matches the validation used by the work-order-drawing attach path. A
    document the caller may not open (its access level) is the same 404 as a missing
    one, before the PDF check.
    """
    nest = _load_nest(db, laser_nest_id, company_id)
    document = visible_document_or_404(db, company_id, current_user, payload.document_id)

    file_name = document.file_name or ""
    is_pdf = document.mime_type == "application/pdf" or file_name.lower().endswith(".pdf")
    if not is_pdf:
        raise HTTPException(status_code=400, detail="Only PDF documents can be attached to a laser nest")

    old_document_id = nest.document_id
    if document.id != old_document_id and nest_has_parts_rows(db, nest.id, company_id):
        raise HTTPException(status_code=409, detail=NEST_PARTS_PDF_CHANGE_DETAIL)
    nest.document_id = document.id
    # Flush the link before the audit row. The audit row takes the global chain lock
    # with a raw statement that does not autoflush, so an unflushed link would take its
    # key-share lock on the document row only after the chain lock: the opposite order
    # to DELETE /documents/{id}, which locks the document row first and could deadlock
    # against this attach on Postgres.
    db.flush()

    audit.log_update(
        resource_type="laser_nest",
        resource_id=nest.id,
        resource_identifier=nest.cnc_number or nest.nest_name,
        old_values={"document_id": old_document_id},
        new_values={"document_id": nest.document_id},
        description=f"Attached drawing to laser nest: {nest.cnc_number or nest.nest_name}",
    )
    db.commit()
    db.refresh(nest)
    return LaserNestManualResponse(**manual_nest_response_dict(nest, current_user))


@router.delete("/{laser_nest_id}/document", response_model=LaserNestManualResponse)
def detach_laser_nest_document(
    laser_nest_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Detach the attached PDF from a nest. Only clears the FK -- the Document row
    (and its stored bytes) is left intact."""
    nest = _load_nest(db, laser_nest_id, company_id)
    old_document_id = nest.document_id
    if old_document_id is not None and nest_has_parts_rows(db, nest.id, company_id):
        raise HTTPException(status_code=409, detail=NEST_PARTS_PDF_CHANGE_DETAIL)
    nest.document_id = None

    audit.log_update(
        resource_type="laser_nest",
        resource_id=nest.id,
        resource_identifier=nest.cnc_number or nest.nest_name,
        old_values={"document_id": old_document_id},
        new_values={"document_id": None},
        description=f"Detached drawing from laser nest: {nest.cnc_number or nest.nest_name}",
    )
    db.commit()
    db.refresh(nest)
    return LaserNestManualResponse(**manual_nest_response_dict(nest, current_user))


@router.get("/{laser_nest_id}/parts", response_model=list[LaserNestPartResponse])
def get_laser_nest_parts(
    laser_nest_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(_UNTIED_NEST_READ_ROLES),
    company_id: int = Depends(get_current_company_id),
):
    """One laser nest's stored parts-table rows (proposed, confirmed and unmatched), in printed order.

    404 unless the nest is live on a live work order of the active company. The raw reference
    text is null when you may not open the nest PDF or the nest has none. Admin / Manager /
    Supervisor. Pure read.
    """
    rows = list_nest_parts(db, company_id, laser_nest_id, current_user)
    if rows is None:
        raise HTTPException(status_code=404, detail="Laser nest not found")
    return rows


@router.get("/{laser_nest_id}/document")
def get_laser_nest_document(
    laser_nest_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Serve the attached PDF INLINE for operator preview.

    Read-only and intentionally available to ANY authenticated user (operators
    must preview the shop drawing), but still strictly tenant-scoped: the nest
    AND the document are both filtered by company_id, so no cross-tenant bytes
    can be served. A PDF above the caller's access level (``restricted`` /
    ``export_controlled``) is the same 404 ``No document attached`` as a nest
    without one, as the nest payloads report it.
    """
    nest = _load_nest(db, laser_nest_id, company_id)
    if nest.document_id is None:
        raise HTTPException(status_code=404, detail="No document attached")

    document = (
        db.query(Document)
        .filter(
            Document.id == nest.document_id,
            Document.company_id == company_id,
        )
        .first()
    )
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    if not can_view_document(current_user, document):
        raise HTTPException(status_code=404, detail="No document attached")

    filename = document.file_name or f"laser-nest-{nest.id}.pdf"
    inline_disposition = f'inline; filename="{filename}"'

    # Per-row storage dispatch mirrors documents.py download, but forces an inline
    # PDF so the operator preview can embed it rather than download it.
    if is_s3_ref(document.file_path):
        if not ref_exists(document.file_path):
            raise HTTPException(status_code=404, detail="File not found")
        return StreamingResponse(
            open_ref_stream(document.file_path),
            media_type="application/pdf",
            headers={"Content-Disposition": inline_disposition},
        )

    if not document.file_path or not os.path.exists(document.file_path):
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(
        document.file_path,
        media_type="application/pdf",
        headers={"Content-Disposition": inline_disposition},
    )


@router.post("/{laser_nest_id}/restore", response_model=LaserNestManualResponse)
def restore_laser_nest_endpoint(
    laser_nest_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Restore a cancelled nest, its planned quantity and eligible operation."""
    try:
        nest = restore_laser_nest(db, nest_id=laser_nest_id, company_id=company_id, audit=audit)
    except AuditWriteError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="The restoration audit could not be saved; please retry") from exc
    response = LaserNestManualResponse(**manual_nest_response_dict(nest, current_user))
    db.commit()
    return response


@router.delete("/{laser_nest_id}")
def delete_laser_nest(
    laser_nest_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Soft-delete a manual laser nest and put its operation ON_HOLD."""
    nest = _load_nest(db, laser_nest_id, company_id)
    old_values = _nest_old_values(nest)
    identifier = nest.cnc_number or nest.nest_name

    soft_delete_laser_nest(db, nest, current_user.id)

    audit.log_delete(
        resource_type="laser_nest",
        resource_id=nest.id,
        resource_identifier=identifier,
        old_values=old_values,
        soft_delete=True,
    )
    db.commit()
    return {"message": "Laser nest deleted", "id": laser_nest_id}


@router.get("/{laser_nest_id}/revisions", response_model=LaserNestRevisionListResponse)
def get_laser_nest_revisions(
    laser_nest_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """One laser nest's replacement history, newest first. Readable by any signed-in user.

    The history outlives the nest: it still reads after the nest was removed or a package
    re-import replaced it. 404 when this company has neither the nest nor any record of it. A
    PDF the caller may not open is shown as null (id and file name). Pure read.
    """
    rows = nest_revisions(db, laser_nest_id, company_id)
    return LaserNestRevisionListResponse(
        revisions=[LaserNestRevisionResponse(**row) for row in serialize_revisions(db, company_id, current_user, rows)],
        total=len(rows),
        limit=len(rows),
        offset=0,
    )


@router.post("/{laser_nest_id}/replace", response_model=LaserNestReplaceResponse)
def replace_laser_nest(
    laser_nest_id: int,
    file: UploadFile = File(..., description="The new nest PDF (50 MB max)."),
    reason_code: str = Form(
        ...,
        description="program_optimized, material_change, part_change, customer_revision, error_correction or other.",
    ),
    change_notes: str = Form(..., description="What changed and why (required, 2000 characters max)."),
    acknowledge_runs_started: bool = Form(
        False, description="Required (true) when the nest already has runs recorded or its operation was started."
    ),
    values: Optional[str] = Form(
        None,
        description="JSON object of the nest fields that change: cnc_number, nest_name, planned_runs, material, "
        "thickness, sheet_size. An absent key is unchanged; null or '' clears a nullable one.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(_NEST_WRITE_ROLES),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Replace a laser nest with a new nest PDF, recording what changed and why (Admin/Manager/Supervisor).

    When the nest's current PDF is a nest drawing (a drawing linked to no part and no vendor)
    filed under no work order or under this job (the laser work order or its parent), the new
    PDF is stored as its NEXT REVISION (chained onto the newest revision of that drawing, with
    the change notes as its revision notes). Otherwise -- no PDF, a controlled document such as
    a part drawing, or a drawing filed under another job (a duplicate shares its source's PDF)
    -- it is stored as a new standalone Rev A drawing on the laser work order. The old PDF is left
    exactly as it is: other jobs and templates may still use it. The nest takes the changed
    fields and its revision label advances (A -> B -> ...), and a ``laser_nest_revisions`` row
    records the reason, every changed field, both PDFs and how far the nest had been cut.

    Refused, before anything is written: **409** when the laser work order is finished, when the
    nest is complete, when it is partly cut and ``acknowledge_runs_started`` is not true, when a
    planned-runs change breaks the rules ``PATCH /laser-nests/{id}`` applies, or when its current
    PDF is above your document access level; **403** for any API token (a replacement is a
    person's judgment). A changed sheet with a material tie on the nest's operation sets
    ``tie_review_needed`` -- the tie itself is never changed. ``matching_templates`` lists the
    templates holding the same nest, to offer "also update template X?" through
    ``POST /work-order-templates/{template_id}/nests/{nest_key}/replace`` with
    ``apply_revision_id``. The audit record is required: if it cannot be written nothing is
    saved (503).
    """
    refuse_api_token_nest_replace(current_user)
    upload = read_replacement_pdf(file)
    parsed_values = parse_replace_values(values)
    storage = nest_replace_storage()
    try:
        with required_audit(db, REQUIRED_AUDIT_DETAIL):
            result = replace_work_order_nest(
                db,
                nest_id=laser_nest_id,
                company_id=company_id,
                user=current_user,
                audit=audit,
                upload=upload,
                reason_code=reason_code,
                change_notes=change_notes,
                acknowledge_runs_started=acknowledge_runs_started,
                values=parsed_values,
                storage=storage,
            )
    except Exception:
        db.rollback()
        discard_unpublished_bytes(storage)
        raise
    commit_replacement(db, storage)

    nest = _load_nest(db, laser_nest_id, company_id)
    revision_row = serialize_revisions(db, company_id, current_user, [result.revision])[0]
    return LaserNestReplaceResponse(
        nest=LaserNestManualResponse(**manual_nest_response_dict(nest, current_user)),
        revision=LaserNestRevisionResponse(**revision_row),
        matching_templates=[
            MatchingTemplateNest(
                template_id=match.template_id,
                template_name=match.template_name,
                nest_key=match.nest_key,
                nest_label=match.nest_label,
            )
            for match in result.matching_templates
        ],
        tie_review_needed=result.tie_review_needed,
        warnings=result.warnings,
    )
