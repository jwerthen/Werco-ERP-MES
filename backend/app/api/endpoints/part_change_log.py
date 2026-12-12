"""The part change log (migration 142): recorded engineering changes and floor suggestions per part.

Thin: validate, call ``services/part_change_service.py`` (the one writer), return a schema. Every
write is wrapped in ``required_audit`` (503, nothing saved, when the audit row cannot be written)
and translates a lost version race to 409. Every write refuses an API token 403 before it reads
anything. Reads are open to anyone who can open the part.

PR 4d adds the workbook import (``POST /part-change-log/import/preview`` and ``/commit``, Admin /
Manager, ``services/part_change_import_service.py``) and the sheet export
(``GET /parts/{part_id}/change-log/export``, ``services/part_change_export_service.py``).

``POST /part-change-log`` takes an optional ``request_key``: a replay by the same author answers 200
with the entry it created (nothing written), anyone else 409 -- including when two requests race
past the service's lookup and the partial unique index catches the second one.
"""

from typing import Callable, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.api.audit_guard import required_audit
from app.api.deps import (
    get_audit_service,
    get_current_company_id,
    get_current_user,
    require_role,
    require_role_or_engineering,
)
from app.db.database import get_db
from app.models.part_change import CARRIED_FROM_UNIQUE_INDEX, REQUEST_KEY_UNIQUE_INDEX, PartChangeEntry, entry_label
from app.models.user import User, UserRole
from app.schemas.part_change import (
    EntryKind,
    PartBomChangeCreate,
    PartBomChangeRecordResponse,
    PartChangeCarryOutcome,
    PartChangeCarryRequest,
    PartChangeCarryResult,
    PartChangeEntryCreate,
    PartChangeEntryDetail,
    PartChangeEntryList,
    PartChangeEntryUpdate,
    PartChangeImplementedRequest,
    PartChangeReconfirmRequest,
    PartChangeRespondRequest,
    PartChangeSupersedeRequest,
    PartChangeVerifyRequest,
    PartChangeWithdrawRequest,
    PartChangeWorkOrderUnverified,
)
from app.schemas.part_change_import import ChangeLogImportResponse
from app.services import part_change_carry_service as carrier
from app.services import part_change_export_service as exporter
from app.services import part_change_import_service as importer
from app.services import part_change_service as service
from app.services import part_same_as_service
from app.services.audit_service import AuditService
from app.services.export_audit import log_export
from app.services.export_safety import attachment_content_disposition
from app.services.import_service import MAX_IMPORT_FILE_BYTES, ImportFileError

router = APIRouter()

BASE = "/part-change-log"
# Owner decision Q1 (2026-12-10): the workbook import creates parts and BOM lines, so Admin / Manager
# only -- the Engineering grant alone does not reach it.
IMPORT_ROLES = [UserRole.ADMIN, UserRole.MANAGER]
# Owner ruling Q7: the sheet export is Admin / Manager / Quality, or the Engineering grant.
EXPORT_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.QUALITY]
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _is_request_key_collision(exc: IntegrityError) -> bool:
    """The partial unique index on (company_id, request_key): Postgres names it, SQLite names its columns."""
    text = str(getattr(exc, "orig", exc))
    return REQUEST_KEY_UNIQUE_INDEX in text or "part_change_entries.request_key" in text


def _is_carry_collision(exc: IntegrityError) -> bool:
    """``uq_part_change_entries_company_carried_from`` (PR 10b): Postgres names the index, SQLite its columns.
    Neither text contains ``part_change_entries.request_key``, so :func:`_is_request_key_collision` never
    misfires on it."""
    text = str(getattr(exc, "orig", exc))
    return CARRIED_FROM_UNIQUE_INDEX in text or (
        "part_change_entries.company_id, part_change_entries.carried_from_entry_id, "
        "part_change_entries.component_part_id" in text
    )


def _is_part_revision_collision(exc: IntegrityError) -> bool:
    """``uq_part_revisions_company_part_revision``: two bumps of one part met (Postgres names it, SQLite its columns)."""
    text = str(getattr(exc, "orig", exc))
    return (
        "uq_part_revisions_company_part_revision" in text
        or "part_revisions.company_id, part_revisions.part_id, part_revisions.revision" in text
    )


def _commit(
    db: Session,
    operation: Callable[[], service.RecordResult],
    *,
    replay: Optional[Callable[[], Optional[PartChangeEntry]]] = None,
) -> Tuple[PartChangeEntry, bool]:
    try:
        with required_audit(db, service.REQUIRED_AUDIT_DETAIL):
            result = operation()
            db.commit()
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=service.STALE_DETAIL) from exc
    except IntegrityError as exc:
        db.rollback()
        if replay is not None and _is_request_key_collision(exc):
            # A concurrent create with the same key won the race: answer as its replay (same author)
            # or 409 (anyone else) -- never a second row.
            existing = replay()
            if existing is not None:
                return existing, False
        if _is_part_revision_collision(exc):
            # A component bump met a concurrent bump of the same part (the row lock serializes them
            # on Postgres; SQLite ignores it). Nothing was saved.
            raise HTTPException(status_code=409, detail=service.REVISION_RACE_DETAIL) from exc
        # A constraint the service's pre-checks did not catch (usually a concurrent write on a linked
        # record): "refresh the entry" would be the wrong advice, so say what actually happened.
        raise HTTPException(status_code=409, detail=service.CONFLICT_DETAIL) from exc
    return result.entry, result.created


def _commit_carry(db: Session, operation: Callable[[], carrier.CarryResult]) -> carrier.CarryResult:
    """:func:`_commit` for the carry, whose result is many outcomes, not one entry (PR 10b).

    Same ``required_audit`` scope and ``StaleDataError`` / ``IntegrityError`` mapping. A carry that
    raced past the locks into the carried-from unique index is rolled back WHOLE and re-run ONCE: the
    re-run re-probes, reports the winner's copy as ``already_carried`` and writes the other targets. A
    second collision is 409 -- never a loop, never a second copy.
    """
    for attempt in (1, 2):
        try:
            with required_audit(db, service.REQUIRED_AUDIT_DETAIL):
                result = operation()
                db.commit()
            return result
        except StaleDataError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail=service.STALE_DETAIL) from exc
        except IntegrityError as exc:
            db.rollback()
            if attempt == 1 and _is_carry_collision(exc):
                continue
            raise HTTPException(status_code=409, detail=service.CONFLICT_DETAIL) from exc
    raise AssertionError("unreachable")  # pragma: no cover


def _write(db: Session, company_id: int, user: User, operation: Callable[[], PartChangeEntry]) -> PartChangeEntryDetail:
    entry, _ = _commit(db, lambda: service.RecordResult(operation(), True))
    return service.entry_detail(db, company_id, user, entry.id)


def _list(
    db: Session,
    company_id: int,
    user: User,
    *,
    part_id: Optional[int],
    revision: Optional[str],
    find_number: Optional[str],
    component_part_id: Optional[int],
    kind: Optional[str],
    status: Optional[List[str]],
    work_order_id: Optional[int],
    unit_number: Optional[str],
    open_only: bool,
    search: Optional[str],
    skip: int,
    limit: int,
    include_component: bool = False,
    same_as_part_ids: Optional[List[int]] = None,
) -> PartChangeEntryList:
    return service.list_entries(
        db,
        company_id,
        user,
        part_id=part_id,
        revision=revision,
        find_number=find_number,
        component_part_id=component_part_id,
        kind=kind,
        statuses=service.validate_status_filter(status),
        work_order_id=work_order_id,
        unit_number=unit_number,
        open_only=open_only,
        search=search,
        skip=skip,
        limit=limit,
        include_component=include_component,
        same_as_part_ids=same_as_part_ids,
    )


@router.get("/parts/{part_id}/change-log", response_model=PartChangeEntryList)
def list_part_change_log(
    part_id: int,
    revision: Optional[str] = Query(None, max_length=20, description="Only entries recorded at this part revision"),
    find_number: Optional[str] = Query(None, max_length=20, description="Only entries on this BOM find number"),
    component_part_id: Optional[int] = Query(None, ge=1),
    kind: Optional[EntryKind] = Query(None),
    status: Optional[List[str]] = Query(None, description="One or more statuses"),
    work_order_id: Optional[int] = Query(None, ge=1, description="Recorded or verified on this work order"),
    unit_number: Optional[str] = Query(None, max_length=50, description="Recorded for or verified on this unit"),
    open_only: bool = Query(False, description="Only unverified changes and undecided / unimplemented suggestions"),
    include_component: bool = Query(
        False, description="Also entries recorded on an assembly that name this part as the changed component"
    ),
    include_same_as: bool = Query(
        False, description="Also every member of this part's same-as group (implies include_component)"
    ),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """List one part's change log: recorded engineering changes and floor suggestions, newest first.

    Paged (``skip`` / ``limit``). Returns ``{items, total, status_counts}``; ``status_counts`` counts
    every status under the other filters, so a status chip shows how many it would select. A
    soft-deleted part's log is still readable. 404 for a part that is not in your company.

    By default only entries recorded ON this part. ``include_component=true`` adds the entries that
    name it as their component (a BOM-row change or kiosk suggestion recorded on its unit);
    ``revision`` then matches such a row's ``component_revision``. ``include_same_as=true`` does the
    same for every part in this part's same-as group (deleted and inactive members included) and
    labels each row with ``member_part_id`` / ``member_part_number``; display only. Both are false
    by default, and then those two keys are null.
    """
    service.part_for_read_or_404(db, company_id, part_id)
    members = part_same_as_service.member_part_ids(db, company_id, part_id) if include_same_as else None
    return _list(
        db,
        company_id,
        current_user,
        part_id=part_id,
        revision=revision,
        find_number=find_number,
        component_part_id=component_part_id,
        kind=kind,
        status=status,
        work_order_id=work_order_id,
        unit_number=unit_number,
        open_only=open_only,
        search=None,
        skip=skip,
        limit=limit,
        include_component=include_component,
        same_as_part_ids=members,
    )


@router.post("/parts/{part_id}/change-log", response_model=PartBomChangeRecordResponse, status_code=201)
def record_part_bom_change(
    part_id: int,
    payload: PartBomChangeCreate,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Record an engineering change from a line of this part's BOM, optionally bumping that line's component.

    Admin / Manager or the Engineering grant. Works on a released BOM too (the BOM line itself is not
    changed). The entry is recorded on THIS part at its current revision, with the line's find number
    and component taken from the line (``bom_item_id``; 404 when the line is not on this part's live
    BOM, 422 when its component is this part). ``document_id`` must be a document you can open (404)
    and belong to this part, to the line's component or to no part (422).

    ``bump`` moves the line's COMPONENT -- never this part -- to ``new_revision`` (1-5 letters or
    digits, never one it has had: 422 / 409), with its own required ``reason``, citing the entry's
    document and ECO. Refused when the component's revision is no longer ``expected_current_revision``
    (409), when it is customer-supplied (422), and when another assembly also uses it and is not in
    ``confirm_used_on_part_ids`` (409 naming them). Without ``bump`` this is ``POST /part-change-log``
    for an engineering change on that line. A bump, like every revision change, sends the COMPONENT's
    open all-units engineering changes back for re-confirmation (``needs_reconfirmation``); their ids
    are in ``component_carried_forward_entry_ids`` (the same ids on a ``request_key`` replay).

    Everything commits together: if any required audit row cannot be saved, nothing is (503).
    ``request_key`` makes a retry safe (the same person gets the same entry back with 200, nothing
    written twice). Not available to API tokens (403) or a badge-only kiosk session (403), and not an
    MCP tool.
    """
    entry, created = _commit(
        db,
        lambda: service.record_bom_change(db, part_id, payload, current_user, company_id=company_id, audit=audit),
        replay=(
            (lambda: service.replayed_bom_change(db, company_id, current_user, part_id, payload))
            if payload.request_key
            else None
        ),
    )
    if not created:
        response.status_code = 200
    detail = service.entry_detail(db, company_id, current_user, entry.id)
    # Read from the record, not from the call: a replay re-carries nothing but answers the same ids.
    carried = service.carried_entry_ids_for_bump(db, company_id, entry.component_part_revision_id)
    return PartBomChangeRecordResponse(**detail.model_dump(), component_carried_forward_entry_ids=carried)


@router.get(BASE, response_model=PartChangeEntryList)
def list_change_log(
    part_id: Optional[int] = Query(None, ge=1),
    search: Optional[str] = Query(None, max_length=200, description="Text in the title, description or find number"),
    revision: Optional[str] = Query(None, max_length=20),
    find_number: Optional[str] = Query(None, max_length=20),
    component_part_id: Optional[int] = Query(None, ge=1),
    kind: Optional[EntryKind] = Query(None),
    status: Optional[List[str]] = Query(None),
    work_order_id: Optional[int] = Query(None, ge=1),
    unit_number: Optional[str] = Query(None, max_length=50),
    open_only: bool = Query(False),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """List the company-wide part change log, newest first, with the same filters as a part's log.

    Returns ``{items, total, status_counts}``. ``search`` matches the title, description or find number.
    """
    return _list(
        db,
        company_id,
        current_user,
        part_id=part_id,
        revision=revision,
        find_number=find_number,
        component_part_id=component_part_id,
        kind=kind,
        status=status,
        work_order_id=work_order_id,
        unit_number=unit_number,
        open_only=open_only,
        search=search,
        skip=skip,
        limit=limit,
    )


def _read_upload(file: UploadFile) -> bytes:
    # Bounded read: one byte past the cap is enough for the import to refuse the file.
    return file.file.read(MAX_IMPORT_FILE_BYTES + 1)


# DECLARED BEFORE ``/part-change-log/{entry_id}`` (keep every literal path above the parameterized ones).
@router.post(BASE + "/import/preview", response_model=ChangeLogImportResponse)
def preview_change_log_import(
    file: UploadFile = File(...),
    customer_id: int = Form(..., ge=1),
    initials_map: Optional[str] = Form(None, max_length=20_000),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(IMPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """Preview a unit change log workbook (.xlsx) import. WRITES NOTHING.

    Admin / Manager only; never an API token (403). Reads every visible sheet by position
    (columns A-R) and returns, per sheet, the unit part and BOM lines the import would create or
    find, one row per change / suggestion with its outcome (``new``, ``already_imported``,
    ``already_recorded``), the skipped "log it" reminders, flags for a person to judge (identical
    splice-piece sizes, sub-items not marked SPLICED, cell comments, blank statuses), unmapped
    initials, warnings and errors, plus ``plan_hash``. ``customer_id`` is the unit's customer.
    ``initials_map`` is a JSON object mapping the sheet's initials to an active user of your
    company (``{"xyz": 12}``); initials left unmapped are kept as written. The response's
    ``source_hash`` and each sheet's ``plan_hash`` are what the commit echoes back.
    """
    service.assert_person_writer(current_user)
    service.assert_not_badge_only(current_user)  # same refusal the commit gives, said at preview
    content = _read_upload(file)
    try:
        result = importer.preview_import(
            db,
            company_id=company_id,
            filename=file.filename,
            content=content,
            customer_id=customer_id,
            initials_map=importer.parse_initials_map(initials_map),
        )
    except ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        db.rollback()  # a preview writes nothing; end its read transaction
    return result


@router.post(BASE + "/import/commit", response_model=ChangeLogImportResponse)
def commit_change_log_import(
    file: UploadFile = File(...),
    customer_id: int = Form(..., ge=1),
    sheet_names: str = Form(..., max_length=20_000, description="JSON list of the sheets to import"),
    expected_source_hash: str = Form(..., min_length=64, max_length=64),
    expected_plan_hashes: str = Form(..., max_length=20_000, description="JSON object: sheet name -> plan_hash"),
    initials_map: Optional[str] = Form(None, max_length=20_000),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(IMPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Import the selected sheets of a previewed unit change log workbook. ALL-OR-NOTHING.

    Admin / Manager only; never an API token (403). The file, the customer and the initials map
    must be the preview's: ``expected_source_hash`` is the preview's ``source_hash`` and
    ``expected_plan_hashes`` each selected sheet's ``plan_hash`` -- a different file, a changed
    initials map or anything the ERP changed since is 409 (preview again). Any error on a selected
    sheet is 409 and nothing is written. Creates the unit part and the BOM lines it is missing
    (left DRAFT; a BOM that already has every item is never touched, released or not), then one
    change-log entry per new change / suggestion with its events, each with a required audit row,
    plus one summary row. A re-run writes nothing, not even an audit row.
    """
    service.assert_person_writer(current_user)
    names, plan_hashes = importer.parse_sheet_selection(sheet_names, expected_plan_hashes)
    mapping = importer.parse_initials_map(initials_map)
    content = _read_upload(file)
    try:
        with required_audit(db, importer.REQUIRED_AUDIT_DETAIL):
            result = importer.commit_import(
                db,
                company_id=company_id,
                user=current_user,
                filename=file.filename,
                content=content,
                customer_id=customer_id,
                initials_map=mapping,
                sheet_names=names,
                expected_source_hash=expected_source_hash,
                expected_plan_hashes=plan_hashes,
                audit=audit,
            )
            db.commit()
    except ImportFileError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        db.rollback()
        raise
    except (StaleDataError, IntegrityError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=service.CONFLICT_DETAIL) from exc
    return result


@router.get("/parts/{part_id}/change-log/export")
def export_part_change_log(
    part_id: int,
    revision: Optional[str] = Query(None, max_length=20, description="Only entries recorded at this part revision"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role_or_engineering(EXPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Download one part's change log as an .xlsx in the unit change log workbook's layout.

    Admin / Manager / Quality or the Engineering grant; a read-only or AI-external API token is
    refused 403. One row per BOM line (columns A-R, the four column groups), a second change or
    suggestion on the same item on its own continuation row; withdrawn and superseded entries
    are left off. MATL THK / MATL TYPE carry only "Hardware" / "SUPPLIED". The export is audited.
    A soft-deleted part's log still exports; 404 for a part not in your company. With ``revision``
    the rows are that revision's BOM lines; when no BOM carries the label the active BOM's lines
    are used and the sheet prints that BOM's own label beside C3 ("BOM lines: Rev. X"). Two live
    BOMs sharing the label is a 409 (nothing exported, nothing audited).
    """
    part = service.part_for_read_or_404(db, company_id, part_id)
    sheet = exporter.load_change_log_sheet(db, company_id, part, revision=revision)
    log_export(
        db,
        audit,
        dataset="part_change_log",
        label="change log entry",
        row_count=len(sheet.entries),
        export_format="xlsx",
        columns=exporter.EXPORT_COLUMNS,
        # Which BOM's lines the file discloses, not only the label asked for: the label can fall
        # back to the active BOM (printed on the sheet), so the record names the BOM actually used.
        filters={"revision": revision, "bom_id": sheet.bom_id, "bom_revision": sheet.bom_revision},
        resource_id=part.id,
        resource_identifier=part.part_number,
    )
    content = exporter.build_change_log_workbook(sheet)
    filename = exporter.export_filename(part.part_number, sheet.revision)
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": attachment_content_disposition(filename)},
    )


@router.get(BASE + "/work-orders/{work_order_id}/unverified", response_model=PartChangeWorkOrderUnverified)
def list_work_order_unverified_changes(
    work_order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """The unverified engineering changes that flag one work order -- the office "changed -- verify" chip.

    A change flags the job when it is recorded and not yet verified, withdrawn or superseded, or when
    it is ``needs_reconfirmation`` (the part moved to a new revision since) and this job was released
    -- or, with no release record, created -- before that revision change and the change has not yet
    been verified on such a job (a draft is never such a job); and it is about what the job
    builds: its part (whole unit), a component of it, the component when the job builds that component, or a laser nest on one of its operations; a ``this_unit_only`` change only on
    its own unit; never a job that finished before the change was recorded. The same rules put the
    badge on the kiosk. ``can_verify`` says whether the caller's role may verify here; the verify verb
    (``POST /part-change-log/{entry_id}/verify``) still applies its own checks. Pure read. 404 for a
    work order that is missing, deleted or another company's.
    """
    return service.work_order_unverified_changes(db, company_id, current_user, work_order_id)


@router.get(BASE + "/{entry_id}", response_model=PartChangeEntryDetail)
def get_change_log_entry(
    entry_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get one change-log entry (``CL-0001``) with its full event history, oldest first."""
    return service.entry_detail(db, company_id, current_user, entry_id)


@router.post(BASE, response_model=PartChangeEntryDetail, status_code=201)
def record_change_log_entry(
    payload: PartChangeEntryCreate,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Record an engineering change or raise a floor suggestion against a part.

    ``kind = engineering_change``: Admin / Manager or the Engineering grant; it starts ``recorded``.
    ``kind = floor_suggestion``: any person signed in to the app; it starts ``open``. The entry
    snapshots the part's current revision (and a linked component's). Every linked id must be your
    company's (404). Not available to API tokens (403); a badge-only kiosk session may raise a floor
    suggestion but not record an engineering change (403).

    ``request_key`` (optional, 8-80 of ``A-Z a-z 0-9 _ -``) makes the call safe to retry: the same
    person re-sending the same key gets the entry it created back with 200 and nothing is written
    again; a key someone else used (or used for another part or kind) is 409.
    """
    entry, created = _commit(
        db,
        lambda: service.record_entry_result(db, payload, current_user, company_id=company_id, audit=audit),
        replay=(lambda: service.replayed_entry(db, company_id, current_user, payload)) if payload.request_key else None,
    )
    if not created:
        response.status_code = 200
    return service.entry_detail(db, company_id, current_user, entry.id)


@router.patch(BASE + "/{entry_id}", response_model=PartChangeEntryDetail)
def edit_change_log_entry(
    entry_id: int,
    payload: PartChangeEntryUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Edit an entry's text or links while it is ``recorded`` / ``open`` (Admin / Manager or Engineering grant).

    Only the fields sent change; ``null`` clears a link. ``expected_version`` must match (409).
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.edit_entry(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/respond", response_model=PartChangeEntryDetail)
def respond_to_change_log_entry(
    entry_id: int,
    payload: PartChangeRespondRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Respond to a floor suggestion and optionally decide it (``under_review`` / ``approved`` / ``rejected``).

    Admin / Manager or the Engineering grant.
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.respond(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/implemented", response_model=PartChangeEntryDetail)
def mark_change_log_entry_implemented(
    entry_id: int,
    payload: PartChangeImplementedRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Close a floor suggestion as implemented by an engineering change on the same part (not withdrawn).

    Admin / Manager or the Engineering grant.
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.mark_implemented(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/verify", response_model=PartChangeEntryDetail)
def verify_change_log_entry(
    entry_id: int,
    payload: PartChangeVerifyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Mark an engineering change production-verified on a unit built on a work order for this part.

    Supervisor, Quality, Admin or Manager -- never the person who recorded or edited the change, and
    never from a badge-only kiosk session (403). The work order must be live and released, and be for
    this part, for the change's component, or the laser work order carrying the change's nest; one
    that finished before the change was recorded is refused (422). A given ``unit_number`` must equal
    its unit, and a ``this_unit_only`` change must be verified on its own unit (422).

    A ``recorded`` change becomes ``verified``. A ``needs_reconfirmation`` change (its part moved to a
    new revision since) is verifiable only on a job released -- or, with no release record, created --
    before that revision change (409 otherwise, naming the work order and revision), and only once
    since then (409 on a second); that verification appends a ``verified`` event and an audit row but
    leaves the entry's status, verified fields and ``version`` unchanged -- engineering still
    re-confirms it for the new revision.
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.verify(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/withdraw", response_model=PartChangeEntryDetail)
def withdraw_change_log_entry(
    entry_id: int,
    payload: PartChangeWithdrawRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Withdraw an engineering change, with a reason. Nothing is deleted; the entry stays on the log.

    Admin / Manager or the Engineering grant. A floor suggestion is rejected through respond instead.
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.withdraw(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/supersede", response_model=PartChangeEntryDetail)
def supersede_change_log_entry(
    entry_id: int,
    payload: PartChangeSupersedeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Mark an engineering change superseded, with a reason and optionally the change that replaces it.

    Admin / Manager or the Engineering grant.
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.supersede(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/reconfirm", response_model=PartChangeEntryDetail)
def reconfirm_change_log_entry(
    entry_id: int,
    payload: PartChangeReconfirmRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Answer an engineering change a revision change sent back for re-confirmation (``needs_reconfirmation``).

    Any revision change of the part carries its open all-units changes forward: New revision, a new
    customer revision, or a unit change log component bump. Refused **409** while the part is still at
    the revision the change was recorded against (compared trimmed and case-folded).

    Admin / Manager or the Engineering grant; never an API token or a badge-only session (403). A
    reason is required. ``decision``:

    * ``still_needed`` -- the change is recorded again at the part's current revision (a new entry,
      its BOM line link re-pointed by find number to the new revision's BOM) and this entry becomes
      ``superseded`` by it, so the record at the old revision is never rewritten;
    * ``obsolete`` -- this entry is ``withdrawn``.

    Until it is answered, the change still flags -- and may be verified on -- jobs released before the
    revision change (once verified on one, on none). ``still_needed`` puts a "changed -- verify" flag
    back on every running job of the part (the new entry is ``recorded``), including old-revision jobs
    that had verified this one; ``obsolete`` removes it from every job. The change-log list read carries
    ``old_revision_verifications`` so the caller can say how many old-revision jobs verified it.

    Returns this entry; for ``still_needed`` its ``superseded_by_entry_id`` names the new one.
    """
    return _write(
        db,
        company_id,
        current_user,
        lambda: service.reconfirm(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )


@router.post(BASE + "/{entry_id}/carry", response_model=PartChangeCarryResult)
def carry_change_log_entry(
    entry_id: int,
    payload: PartChangeCarryRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Carry a recorded engineering change to other parts of its same-as group (PR 10b).

    Admin / Manager or the Engineering grant; never an API token or a badge-only session (403). A
    reason is required. The source must be an ``all_units`` engineering change, ``recorded`` or
    ``verified``, not itself a copy, on a part (or naming a component) in a same-as group (409).

    Each target names another member of the group (``component_part_id``) and the unit that builds it
    (``unit_part_id``): that unit's ACTIVE BOM must list the member (409 otherwise -- an older or draft
    revision does not count). Each copy is a new ``recorded`` change on that unit at its current
    revision, naming the member at its current revision and the active BOM's line for it (no line and
    no find # when several lines name it). Title and description are copied; the ECO and drawing only
    while still valid; the nest, work order, unit #, verification and responses never. The source is
    not changed. Nothing is bumped.

    One copy per member, ever: a member that already has a copy of this change (or of the change it
    was re-confirmed from) answers ``already_carried`` and nothing is written. An inactive or deleted
    member or unit is skipped. Answers 200 with one outcome per target, even when nothing was written.
    """
    result = _commit_carry(
        db,
        lambda: carrier.carry_to_same_as(db, entry_id, payload, current_user, company_id=company_id, audit=audit),
    )
    numbers = result.part_numbers
    return PartChangeCarryResult(
        source=service.entry_detail(db, company_id, current_user, result.source.id),
        outcomes=[
            PartChangeCarryOutcome(
                component_part_id=outcome.component_part_id,
                component_part_number=numbers.get(outcome.component_part_id),
                unit_part_id=outcome.unit_part_id,
                unit_part_number=numbers.get(outcome.unit_part_id),
                outcome=outcome.outcome,
                entry_id=outcome.entry.id if outcome.entry is not None else None,
                label=entry_label(outcome.entry.id) if outcome.entry is not None else None,
                status=outcome.entry.status if outcome.entry is not None else None,
                existing_unit_part_id=outcome.existing_unit_part_id,
                existing_unit_part_number=(
                    numbers.get(outcome.existing_unit_part_id) if outcome.existing_unit_part_id else None
                ),
                dropped_links=list(outcome.dropped_links),
                ambiguous_bom_line=outcome.ambiguous_bom_line,
                verifiable_now=outcome.verifiable_now,
            )
            for outcome in result.outcomes
        ],
    )
