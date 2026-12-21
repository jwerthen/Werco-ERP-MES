import logging
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import String, cast, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, joinedload, selectinload

from app.api.audit_guard import required_audit
from app.api.deps import get_audit_service, get_current_company_id, get_current_user, require_role
from app.core.parse_limits import holds_parse_slot
from app.core.time_utils import to_utc_iso
from app.core.upload_limits import ensure_upload_within_limit, read_upload_within_limit
from app.db.database import get_db
from app.models.bom import (
    BOM,
    UNIQUE_BOM_REVISION,
    UNIQUE_BOM_REVISION_NORMALIZED,
    BOMItem,
    BOMItemType,
    BOMLineType,
    BOMSourcing,
    representative_bom_ids,
)
from app.models.part import Part, UnitOfMeasure, uom_disagrees, uom_label
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.schemas.bom import (
    BOMCompareResponse,
    BOMCreate,
    BOMExploded,
    BOMFlatItem,
    BOMFlattened,
    BOMItemCreate,
    BOMItemResponse,
    BOMItemUpdate,
    BOMItemWithChildren,
    BOMLineUomMismatch,
    BOMResponse,
    BOMUomMismatchReport,
    BOMUpdate,
    ComponentPartInfo,
    PartInfo,
)
from app.schemas.bom_import import (
    BOMImportAssembly,
    BOMImportCommitRequest,
    BOMImportItem,
    BOMImportPreviewResponse,
    BOMImportResponse,
    parse_line_number,
)
from app.schemas.bom_revision import BOMActivateResponse
from app.schemas.master_data_guardrails import BomBulkTagItemResult, BomBulkTagRequest, BomBulkTagResponse
from app.services import bom_revision_service
from app.services.audit_service import AuditService
from app.services.bom_compare_service import compare_boms

# The importer's writer and helpers live in ``services/bom_import_service`` (Unit Change Log
# PR 4b); imported back under their old names for the one-shot ``POST /bom/import`` path and
# the other BOM verbs that share them.
from app.services.bom_import_service import (
    _classify_line_type,
    _coerce_item_type,
    _existing_bom_conflict_detail,
    _flush_new_bom,
    _generate_fallback_part_number,
    _infer_part_type,
    _normalize_uom,
    _promote_existing_part_to_assembly,
    _reject_deleted_part,
    _reject_existing_bom,
    _resolve_import_parent_part_type,
    _resolve_line_uom,
    _rollback_on_refusal,
    _safe_part_number,
    bom_identifier,
    commit_bom_import,
)
from app.services.bom_import_service import ensure_import_part as _ensure_part
from app.services.bom_line_release import apply_release_update, resolve_release_pair
from app.services.bom_line_sourcing import (
    assert_customer_supplied_consistent,
    assert_outsourced_is_buy,
    assert_splice_group_matches,
    normalize_sourcing,
    normalize_splice_group,
    resolve_line_sourcing,
    validate_new_line,
)
from app.services.bom_line_tags import apply_tag_mode, normalize_tags
from app.services.completion_inventory_service import (
    armed_parts_affected_by_bom,
    backflush_armed_edit_warning,
    bom_line_is_backflush_consumed,
)
from app.services.import_service import (
    MAX_CONSECUTIVE_BLANK_ROWS,
    MAX_IMPORT_COLUMNS,
    MAX_IMPORT_ROWS,
    MAX_SCANNED_ROWS,
    ImportFileError,
)
from app.services.llm_service import extract_bom_data_with_llm
from app.services.part_revision_service import lock_live_part_or_404, same_revision_label
from app.services.pdf_service import (
    SUPPORTED_EXTENSIONS,
    extract_text_from_document,
    extraction_warnings,
    save_uploaded_document,
)

logger = logging.getLogger(__name__)

router = APIRouter()
# Deliberately role-only (no Engineering grant, migration 140): widening BOM edits/release is a separate owner decision.

# Document upload cap for ``/import/preview`` and ``/import`` (413 over it, checked before the body
# is read; see ``app.core.upload_limits``). Resolved at call time, so this constant is the one tunable.
BOM_IMPORT_MAX_BYTES = 20 * 1024 * 1024  # 20MB


def parts_with_active_bom(db: Session, part_ids: Iterable[int], company_id: int) -> Set[int]:
    """Which of ``part_ids`` have an active, NON-DELETED BOM in this company.

    THE single ``has_bom`` probe for this module. It drives the expand/drill-down
    affordance in the BOM tree, so it was quietly wrong in two ways at all four sites that
    open-coded it: no ``company_id`` predicate (the residual-foreign-key shape invariant #1
    exists to close), and no ``is_deleted`` predicate on a model that carries
    ``SoftDeleteMixin`` -- so a soft-deleted BOM made the response claim the component is
    an assembly and offered a drill-down into a structure the shop had deleted.
    """
    ids = {pid for pid in part_ids if pid}
    if not ids:
        return set()
    rows = (
        db.query(BOM.part_id)
        .filter(
            BOM.part_id.in_(ids),
            BOM.company_id == company_id,
            BOM.is_active == True,  # noqa: E712
            BOM.is_deleted == False,  # noqa: E712
        )
        .all()
    )
    return {row.part_id for row in rows}


def tenant_parts_by_id(db: Session, part_ids: Iterable[Optional[int]], company_id: int) -> Dict[int, Part]:
    """``{part_id: Part}`` for a BOM's parts, resolved TENANT-SCOPED, in ONE query.

    THE way this module turns a part id on a BOM row into a renderable ``Part`` -- both the
    LINE's ``component_part_id`` and the HEADER's ``part_id``. Never ``BOMItem.
    component_part`` and never ``BOM.part``: both relationships join on the foreign key
    alone (``models/bom.py``) and apply no ``company_id`` predicate, so on a mis-parented
    row either one happily materialises ANOTHER COMPANY's part and every response builder
    here rendered its part number, name and revision straight back to the caller.

    The WRITE side of that hole is already closed -- all four line-write paths scope
    ``component_part_id`` to the active company, and ``create_bom`` / the importers scope
    the header's ``part_id`` -- but the READ side must not lean on that: it renders rows
    written before those fixes, rows a future door might write, and rows a residual foreign
    key left behind. Scoping the LOOKUP means the foreign object is never materialised at
    all, rather than materialised and then carefully not printed (the same reasoning, and
    the same shape, as ``completion_inventory_service._tenant_components``).

    Batched because the read paths are hot: a 40-line BOM must not become 40 round trips.
    A part that does not come back is simply absent from the map, and the callers render
    ``component_part: null`` / ``part: null`` -- exactly what they already did for a
    component whose part row had been hard-deleted.
    """
    ids = {int(pid) for pid in part_ids if pid}
    if not ids:
        return {}
    rows = db.query(Part).filter(Part.id.in_(ids), Part.company_id == company_id).all()
    return {row.id: row for row in rows}


def component_part_info(part: Part, *, has_bom: bool) -> ComponentPartInfo:
    """Render a component part into the response - handles NULL values defensively.

    THE one place the ``ComponentPartInfo`` shape is built; ``has_bom`` is supplied rather
    than probed, because this module knows it in three different ways and two of them
    already hold the answer:

    * PROBE it -- ``get_component_part_info`` (below), for a single part. The general path.
    * A BATCHED ``has_bom_by_part_id`` map, resolved once per page by ``list_boms`` /
      ``get_bom`` and passed down, so a 40-line BOM costs one probe instead of forty.
    * Straight off a BOM ROW already in hand: ``explode_bom_recursive`` has resolved the
      component's own BOM because it needs it to recurse into, and
      ``component_bom is not None`` is the same predicate ``parts_with_active_bom``
      evaluates (same ``part_id`` / ``company_id`` / ``is_active`` / ``is_deleted``
      filters), so probing again was a second identical query per line.

    Keeping the construction here is what stops those three ``has_bom`` sources drifting
    into subtly different ``ComponentPartInfo`` shapes -- three sites had already
    open-coded this constructor, which is how the drift starts.
    """
    return ComponentPartInfo(
        id=part.id,
        part_number=part.part_number or "",
        name=part.name or "",
        revision=part.revision or "A",
        part_type=part.part_type.value if part.part_type else "manufactured",
        has_bom=has_bom,
        drawing_number=(part.drawing_number or "").strip() or None,
        is_deleted=bool(part.is_deleted),
        is_active=part.is_active is True and not part.is_deleted,
    )


def get_component_part_info(part: Part, db: Session, company_id: int) -> ComponentPartInfo:
    """``component_part_info`` for a single part, probing ``has_bom`` itself.

    ``company_id`` is the CALLER'S ACTIVE COMPANY, and it is a required argument rather
    than something read off ``part``. The previous version probed ``part.company_id``,
    which is only ever the right answer when ``part`` was itself resolved tenant-scoped --
    and the one caller that mattered handed it an object off the unscoped
    ``BOMItem.component_part`` relationship. Every caller now resolves the part through
    ``tenant_parts_by_id`` first, so this parameter is the active company by
    construction; taking it explicitly is what stops the next caller re-deriving it from
    data it does not control.

    One query per call: use it on single-item paths only. A path that already knows
    ``has_bom`` -- from a batched probe or from a BOM row it has in hand -- must call
    ``component_part_info`` directly rather than pay for the probe again.
    """
    return component_part_info(part, has_bom=bool(parts_with_active_bom(db, [part.id], company_id)))


# ---------------------------------------------------------------------------
# Released-BOM edit policy
# ---------------------------------------------------------------------------
# FROZEN <=> ``bom.status != "draft"``. Allowlist-shaped ON PURPOSE: a BOM whose status
# column holds junk (an unvalidated ``BOMUpdate.status`` used to be able to write any
# string -- that hole is closed by deleting the field, but rows it already wrote may exist)
# lands on the SAFE side, frozen, instead of being accidentally editable. The comparison is
# against the lowercase literals ``release_bom`` / ``unrelease_bom`` write, nothing else.
#
# Unlike ``routing.py``, which carves out an in-place lane for time standards on a released
# routing, a released BOM is refused OUTRIGHT: BOM has an ``unrelease`` verb (routing does
# not), so ``unrelease -> edit -> re-release`` strands nobody, costs one gated click, and
# leaves a BETTER AS9100D record than an in-place edit would -- withdrawal, changes, and
# re-approval are three separate rows on the chain instead of one silent mutation.
#
# 400, not 409, for every status-state refusal: same class of guard as routing's, and no
# frontend path branches on 409 for BOM. Role refusals stay 403 via ``require_role``.
_BOM_FROZEN_LINE_MSG = (
    "Released BOM: lines cannot be added, changed or removed — unrelease the BOM to edit it, then release it again."
)
_BOM_NOT_DRAFT_MSG = "Cannot modify a BOM with status '{status}'."

# The ONLY field editable on a released BOM header. ``revision`` relabels an approved
# controlled document without re-approval (the revision IS the document's identity),
# ``bom_type`` changes how the BOM explodes into demand (phantom vs standard), and
# ``effective_date`` is AS9100D effectivity stamped by ``release_bom`` -- re-dating it
# rewrites when the approved configuration took effect. A description is metadata ABOUT the
# document, not the configuration.
_BOM_RELEASED_EDITABLE_FIELDS = {"description"}


def _assert_bom_lines_editable(bom: BOM) -> None:
    """Refuse a BOM-LINE write unless the parent BOM is a draft (400).

    Called by all three line verbs (``add_bom_item`` / ``update_bom_item`` /
    ``delete_bom_item``) BEFORE the first ``setattr`` / ``db.add`` / ``db.delete``, so a
    refusal leaves the row untouched -- the same "evaluate before mutating" placement
    ``routing.update_operation`` and ``parts.assert_backflush_change_allowed`` use.

    On ``add_bom_item`` it must also sit AFTER the parent 404, so a foreign ``bom_id``
    cannot be probed by the shape of the error it comes back with.
    """
    if bom.status == "draft":
        return
    if bom.status == "released":
        raise HTTPException(status_code=400, detail=_BOM_FROZEN_LINE_MSG)
    raise HTTPException(status_code=400, detail=_BOM_NOT_DRAFT_MSG.format(status=bom.status))


def bom_line_identifier(
    parent_part_number: Optional[str], item_number: Optional[int], component_part_number: Optional[str]
) -> str:
    """The human handle for a BOM line, used as the audit row's ``resource_identifier``.

    An auditor reads the trail by part number, not by row id, so the identifier names the
    assembly, the line and the component. Both part numbers are resolved TENANT-SCOPED by
    the callers -- never off ``BOMItem.component_part`` / ``BOM.part``, which carry no
    ``company_id`` predicate and on a mis-parented row would write a foreign part number
    into this tenant's audit chain.
    """
    parent = parent_part_number or "?"
    component = f" ({component_part_number})" if component_part_number else ""
    return f"{parent} line {item_number if item_number is not None else '?'}{component}"


def _audit_values(bom: BOM, fields: Iterable[str]) -> Dict[str, Any]:
    """``{field: value}`` for an audit diff, with datetimes normalised to UTC ISO-8601.

    ``old_values`` is read off the persisted row, where a ``DateTime`` column comes back
    NAIVE; ``new_values`` is read back after the setattr, where an ``effective_date`` that
    arrived on the request body is OFFSET-AWARE. Serialised raw, the same instant appears on
    the two halves of one audit row in two different formats ("2026-01-02T03:04:05" vs
    "...+00:00"), which reads as a change of shape rather than of value to anyone diffing
    the chain. Both halves go through ``to_utc_iso`` so the comparison is like-for-like --
    the same "store UTC, serve UTC (Z)" rule the response schemas follow.
    """
    values: Dict[str, Any] = {}
    for field in fields:
        value = getattr(bom, field)
        values[field] = to_utc_iso(value) if isinstance(value, datetime) else value
    return values


def _tenant_part_number(db: Session, part_id: Optional[int], company_id: int) -> Optional[str]:
    """A part number resolved TENANT-SCOPED, or None. Display/audit text only."""
    if part_id is None:
        return None
    return db.query(Part.part_number).filter(Part.id == part_id, Part.company_id == company_id).scalar()


def _assert_component_selectable(component: Part) -> None:
    """409 when a NEW line would name an inactive (retired, or NULL-masked) component part (PR 12b).

    The caller has already refused a missing or deleted component with its own not-found answer.
    Existing lines are untouched: the line update cannot change a component.
    """
    if component.is_active is not True:
        raise HTTPException(
            status_code=409,
            detail=(f"Component part {component.part_number} is inactive. Reactivate the part or choose another one."),
        )


def _assert_work_center_owned(db: Session, work_center_id: Optional[int], company_id: int) -> None:
    """A BOM line's optional ``work_center_id`` must name a machine in THIS company.

    THE guard for every BOM-line write path that accepts the field (invariant #1). The
    component part and the parent part were always scoped; ``work_center_id`` rode in
    unchecked, so a caller in company B could point a line at company A's machine and leak
    that machine's identity back through routing / explosion reports.

    There are FOUR BOM-line write paths (``grep "BOMItem("``). Two accept a caller-supplied
    ``work_center_id`` -- ``add_bom_item`` and ``create_bom``'s inline ``items`` -- and both
    call this. ``update_bom_item`` is the third door onto an existing row and calls it too.
    The two IMPORT paths never set the field at all, so they have nothing to check.

    404 rather than 403, matching the component check, so a foreign id cannot be probed.
    ``None`` is always allowed: it means "no work center", and on the update path it CLEARS
    the reference, which needs no ownership to do.
    """
    if work_center_id is None:
        return
    owned = db.query(WorkCenter.id).filter(WorkCenter.id == work_center_id, WorkCenter.company_id == company_id).first()
    if not owned:
        raise HTTPException(status_code=404, detail="Work center not found")


def _armed_extra_data(armed_parts: Sequence[Part]) -> Optional[Dict[str, Any]]:
    """``extra_data`` naming the backflush-armed parts this BOM edit affects, or None.

    Only when the list is NON-EMPTY -- an empty key on every BOM-line row would be noise on
    a chain that is read by hand. This is what makes the arming verdict and the later edit
    correlatable on ONE chain: the flip is queried as ``resource_type='part' AND
    action='UPDATE' AND extra_data->>'backflush_readiness' IS NOT NULL`` (see
    ``parts.assert_backflush_change_allowed``), and this is its counterpart on the edit
    side. The list is "at least these" -- see ``armed_parts_affected_by_bom`` for the bound.
    """
    if not armed_parts:
        return None
    return {"backflush_armed_parts": [p.part_number or f"part {p.id}" for p in armed_parts]}


def build_bom_item_response(
    item: BOMItem,
    db: Session,
    has_bom_by_part_id: Optional[dict] = None,
    *,
    company_id: int,
    components_by_id: Optional[Dict[int, Part]] = None,
    backflush_armed_warning: Optional[str] = None,
) -> BOMItemResponse:
    """Build BOM item response with part info - handles NULL values defensively.

    ``company_id`` is REQUIRED (keyword-only) because this function renders the component
    part into the response: it resolves ``item.component_part_id`` through
    ``tenant_parts_by_id`` rather than reading the unscoped
    ``BOMItem.component_part`` relationship. ``components_by_id`` is that same map,
    pre-resolved by a list caller so a page of BOMs costs one component query instead of
    one per line; omit it on a single-item path and this does the one scoped read itself.
    """
    # Handle component_part safely - it might be None if the part was deleted, hard-deleted,
    # or (the case this scoping exists for) owned by another tenant.
    component_info = None
    component = (
        components_by_id.get(item.component_part_id)
        if components_by_id is not None
        else tenant_parts_by_id(db, [item.component_part_id], company_id).get(item.component_part_id)
    )
    if component:
        try:
            if has_bom_by_part_id is not None:
                component_info = component_part_info(component, has_bom=has_bom_by_part_id.get(component.id, False))
            else:
                component_info = get_component_part_info(component, db, company_id)
        except Exception as e:
            logger.warning("Failed to get component part info for BOM item %s: %s", item.id, e)

    return BOMItemResponse(
        id=item.id,
        bom_id=item.bom_id,
        component_part_id=item.component_part_id,
        item_number=item.item_number if item.item_number is not None else 10,
        quantity=item.quantity if item.quantity is not None else 1.0,
        item_type=item.item_type if item.item_type else BOMItemType.MAKE,
        line_type=item.line_type if item.line_type else BOMLineType.COMPONENT,
        unit_of_measure=item.unit_of_measure or "each",
        reference_designator=item.reference_designator,
        find_number=item.find_number,
        notes=item.notes,
        torque_spec=item.torque_spec,
        installation_notes=item.installation_notes,
        work_center_id=item.work_center_id,
        operation_sequence=item.operation_sequence if item.operation_sequence is not None else 10,
        scrap_factor=item.scrap_factor if item.scrap_factor is not None else 0.0,
        lead_time_offset=item.lead_time_offset if item.lead_time_offset is not None else 0,
        is_optional=item.is_optional if item.is_optional is not None else False,
        is_alternate=item.is_alternate if item.is_alternate is not None else False,
        alternate_group=item.alternate_group,
        sourcing=item.sourcing or BOMSourcing.IN_HOUSE.value,
        splice_group=item.splice_group,
        release_mode=item.release_mode,
        release_group=item.release_group,
        tags=item.tags,
        component_part=component_info,
        backflush_armed_warning=backflush_armed_warning,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def _clean_text(value: Any) -> Optional[str]:
    """An extracted cell as stripped text, ``None`` when blank. Never raises on a number."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _build_preview(extracted: Dict[str, Any]) -> Tuple[BOMImportAssembly, List[BOMImportItem], List[str], str]:
    warnings: List[str] = []
    items: List[BOMImportItem] = []
    assembly_data = extracted.get("assembly", {}) or {}
    assembly = BOMImportAssembly(
        part_number=_safe_part_number(assembly_data.get("part_number"))
        or _safe_part_number(assembly_data.get("drawing_number")),
        name=assembly_data.get("name"),
        revision=assembly_data.get("revision") or "A",
        description=assembly_data.get("description"),
        drawing_number=_safe_part_number(assembly_data.get("drawing_number")),
        part_type=assembly_data.get("part_type"),
    )

    for idx, item in enumerate(extracted.get("items", []) or [], start=1):
        # An ITEM NO such as "18a" / "29-2" is a find number, not a sequence: keep it as the
        # find number and sequence the line by position (``int()`` here used to 500).
        sequence, leftover = parse_line_number(item.get("line_number"))
        line_number = sequence or (idx * 10)
        find_number = _clean_text(item.get("find_number")) or leftover
        description = (item.get("description") or "").strip()
        part_number = _safe_part_number(item.get("part_number"))
        line_type = _classify_line_type(description, item.get("line_type"))
        item_type = _coerce_item_type(item.get("item_type"))
        if not part_number:
            warnings.append(f"Line {line_number}: missing part number; will be generated if created.")
        if not description:
            warnings.append(f"Line {line_number}: missing description.")
        quantity = item.get("quantity")
        if quantity is None or float(quantity) <= 0:
            warnings.append(f"Line {line_number}: quantity not found or invalid; defaulting to 1.")
        items.append(
            BOMImportItem(
                line_number=line_number,
                part_number=part_number,
                description=description,
                quantity=float(quantity) if quantity and float(quantity) > 0 else 1.0,
                unit_of_measure=_normalize_uom(item.get("unit_of_measure")),
                item_type=item_type,
                line_type=line_type,
                reference_designator=item.get("reference_designator"),
                find_number=find_number,
                notes=item.get("notes"),
                sourcing=item.get("sourcing"),
                splice_group=item.get("splice_group"),
                name=_clean_text(item.get("name")),
                material=_clean_text(item.get("material")),
            )
        )

    extraction_confidence = extracted.get("extraction_confidence", "low")
    return assembly, items, warnings, extraction_confidence


def _normalize_header(value: str) -> str:
    return "".join(ch for ch in value.strip().lower() if ch.isalnum() or ch.isspace()).replace(" ", "")


@holds_parse_slot
def _extract_excel_table(file_path: str, ext: str) -> Tuple[List[str], List[List[str]]]:
    """Extract ``(columns, data rows)`` from an uploaded Excel BOM with a bounded scan.

    Holds a process-wide parse slot (``app.core.parse_limits``) for the whole scan.

    Semantics are unchanged from the original implementation: the first
    non-empty row found anywhere in the workbook becomes ``columns``; every
    later non-empty row across ALL sheets becomes a data row; cell values are
    stringified and stripped.

    The scan is bounded the same way as the Import Center's shared parser
    (:func:`app.services.import_service.parse_import_file`), which fixed this
    exact bug class — one stray formatted/whitespace cell at XFD1048576 used to
    make openpyxl iterate the full 16,384 x 1,048,576 declared grid (minutes of
    CPU for a KB-sized file):

    * at most :data:`MAX_IMPORT_COLUMNS` columns are read per row;
    * a run of more than :data:`MAX_CONSECUTIVE_BLANK_ROWS` blank rows ends the
      scan of THAT sheet only — sheets are independent documents here, so the
      cutoff unit is the sheet and scanning continues with the next one.
      Unlike ``parse_import_file`` there is deliberately NO loud-refusal
      look-ahead past the gap: BOM spreadsheets legitimately scatter data
      blocks down a sheet, and the preview flow shows users exactly which rows
      parsed before anything is committed, so a quiet per-sheet cutoff after a
      1,000-row gap is the right trade-off;
    * a workbook-wide counter of raw rows scanned refuses the file past
      :data:`MAX_SCANNED_ROWS`;
    * collected data rows are capped at :data:`MAX_IMPORT_ROWS`.

    Raises :class:`ImportFileError` (mapped to HTTP 400 by the import
    endpoints) for corrupt/unreadable files and for workbooks that exceed the
    caps.
    """
    columns: List[str] = []
    rows: List[List[str]] = []
    scanned_rows = 0

    def _consume_sheet(sheet_rows: Iterable[Sequence[Any]]) -> None:
        """Fold one sheet's raw rows into ``columns``/``rows`` under the shared caps."""
        nonlocal columns, scanned_rows
        consecutive_blank_rows = 0
        for raw_row in sheet_rows:
            scanned_rows += 1
            if scanned_rows > MAX_SCANNED_ROWS:
                raise ImportFileError(
                    f"The spreadsheet's used range is enormous (over {MAX_SCANNED_ROWS:,} rows scanned). "
                    "Delete trailing empty rows/columns or re-save the data as CSV, then try again."
                )
            row_vals = ["" if cell is None else str(cell).strip() for cell in raw_row]
            # Read-only iteration pads every row to max_col; drop the trailing
            # padding so columns/rows keep the used range's natural width (the
            # shape the mapping UI and _items_from_table indexing expect).
            while row_vals and not row_vals[-1]:
                row_vals.pop()
            if not row_vals:
                consecutive_blank_rows += 1
                if consecutive_blank_rows > MAX_CONSECUTIVE_BLANK_ROWS:
                    return  # used-range bloat on this sheet — move on to the next sheet
                continue
            consecutive_blank_rows = 0
            if not columns:
                columns = row_vals
                continue
            if len(rows) >= MAX_IMPORT_ROWS:
                raise ImportFileError(f"Too many rows (max {MAX_IMPORT_ROWS}). Split the file and import in batches.")
            rows.append(row_vals)

    if ext == ".xlsx":
        from openpyxl import load_workbook

        try:
            wb = load_workbook(file_path, read_only=True, data_only=True)
        except Exception as exc:
            raise ImportFileError("Could not read the Excel file. Re-save it as a standard Excel workbook.") from exc
        try:
            for ws in wb.worksheets:
                _consume_sheet(ws.iter_rows(values_only=True, max_col=MAX_IMPORT_COLUMNS))
        except ImportFileError:
            raise
        except Exception as exc:  # read-only mode parses lazily; corruption can surface mid-iteration
            raise ImportFileError("Could not read the Excel file. Re-save it as a standard Excel workbook.") from exc
        finally:
            wb.close()
    else:
        import xlrd

        try:
            book = xlrd.open_workbook(file_path)
        except Exception as exc:
            raise ImportFileError("Could not read the Excel file. Re-save it as a standard Excel workbook.") from exc
        # The .xls grid is natively capped at 65,536 x 256; the same per-sheet
        # structure, column slice, and workbook-wide counter apply for uniformity.
        for sheet in book.sheets():
            _consume_sheet(
                [sheet.cell_value(r, c) for c in range(min(sheet.ncols, MAX_IMPORT_COLUMNS))]
                for r in range(sheet.nrows)
            )

    # Pad the header out to the widest data row: an unheadered trailing column
    # (notes/vendor exports) must still appear in the mapping UI as "Col N" and
    # stay manually mappable, as it did before the trailing-blank trim.
    max_width = max((len(r) for r in rows), default=0)
    if len(columns) < max_width:
        columns = columns + [""] * (max_width - len(columns))

    return columns, rows


# Header aliases, matched against ``_normalize_header`` output (lower-case, punctuation and
# spaces stripped: "Find #" -> "find", "ITEM NO." -> "itemno", "P/N" -> "pn").
#
# EXACT matches are tried for every field before any SUBSTRING match, and a column is claimed
# by at most one field. The old first-substring scan mis-mapped a drawing BOM's header
# (``ITEM NO | QTY | SHEET DETAIL | PART NAME | MATERIAL | DESCRIPTION``): "part" landed
# part_number on PART NAME, "sheet" landed description on SHEET DETAIL, and the item number
# never reached find_number. So: no bare "part" / "name" / "sheet" / "material" substring
# keys, and the trap substrings ("mb" is inside "number", "type" inside "itemtype") are
# exact-only.
_HEADER_EXACT: Dict[str, List[str]] = {
    "find_number": ["find", "findno", "findnumber", "findnum"],
    "line_number": ["item", "itemno", "itemnumber", "itemnum", "line", "lineno", "linenumber", "seq", "sequence"],
    "part_number": ["partnumber", "partno", "partnum", "pn", "part", "partid"],
    "name": ["partname", "name", "itemname", "componentname"],
    "description": ["description", "desc", "itemdescription", "partdescription", "partnamedescription"],
    "material": ["material", "matl", "materialtype", "matltype", "materialspec"],
    "quantity": ["qty", "quantity", "quantityrequired", "reqqty", "qtyper", "qtyperunit", "qtyunit", "qtyea"],
    "unit_of_measure": ["uom", "unit", "unitofmeasure", "units"],
    "item_type": ["itemtype", "makebuy", "mb"],
    "line_type": ["linetype", "type", "componenttype", "category"],
    "sourcing": ["sourcing"],
    "splice_group": ["splicegroup", "splice"],
}
_HEADER_SUBSTRING: Dict[str, List[str]] = {
    "find_number": ["find"],
    "line_number": ["itemno", "itemnumber", "lineno", "linenumber", "item", "line"],
    "part_number": ["partnumber", "partno", "partnum"],
    "name": ["partname", "itemname"],
    "description": ["description", "desc"],
    "material": ["material", "matl"],
    "quantity": ["qty", "quantity"],
    "unit_of_measure": ["uom", "unitofmeasure", "unit"],
    "item_type": ["itemtype", "makebuy"],
    "line_type": ["linetype", "componenttype", "category"],
    "sourcing": ["sourcing"],
    "splice_group": ["splicegroup", "splice"],
}
# A drawing BOM's ITEM NO *is* its find number (ASME Y14.34). When the sheet has no separate
# find column, the item-number column maps to find_number instead of line_number, and the line
# sequence is the row order.
_ITEM_NUMBER_HEADERS = {"item", "itemno", "itemnumber", "itemnum"}


def _suggest_mapping(columns: List[str]) -> Dict[str, Optional[int]]:
    normalized = [_normalize_header(c) for c in columns]
    mapping: Dict[str, Optional[int]] = {k: None for k in _HEADER_EXACT}
    claimed: Set[int] = set()

    def claim(field: str, idx: int) -> None:
        mapping[field] = idx
        claimed.add(idx)

    for field, keys in _HEADER_EXACT.items():
        for idx, name in enumerate(normalized):
            if idx not in claimed and name in keys:
                claim(field, idx)
                break
    for field, keys in _HEADER_SUBSTRING.items():
        if mapping[field] is not None:
            continue
        for idx, name in enumerate(normalized):
            if idx not in claimed and name and any(key in name for key in keys):
                claim(field, idx)
                break
    line_idx = mapping["line_number"]
    if mapping["find_number"] is None and line_idx is not None and normalized[line_idx] in _ITEM_NUMBER_HEADERS:
        mapping["find_number"], mapping["line_number"] = line_idx, None
    return mapping


def _find_number_text(value: str) -> Optional[str]:
    """A find-number cell as text: ``"5.0"`` (a spreadsheet float) reads as ``"5"``; never 0-stripped."""
    text = value.strip()
    if not text:
        return None
    if re.fullmatch(r"\d+\.0+", text):
        return text.split(".", 1)[0]
    return text


def _items_from_table(
    columns: List[str], rows: List[List[str]], mapping: Dict[str, Optional[int]]
) -> List[BOMImportItem]:
    items: List[BOMImportItem] = []
    next_line = 10
    for row in rows:
        if not any(cell.strip() for cell in row):
            continue

        def get_val(field: str) -> str:
            idx = mapping.get(field)
            if idx is None or idx >= len(row):
                return ""
            return str(row[idx]).strip()

        # A non-integer item number ("18a", "29-2") is a find number, not a sequence.
        sequence, leftover = parse_line_number(get_val("line_number"))
        line_number = sequence if sequence is not None else next_line
        next_line = line_number + 10
        find_number = _find_number_text(get_val("find_number")) or leftover

        description = get_val("description")
        part_number = get_val("part_number")
        qty_val = get_val("quantity")
        try:
            quantity = float(qty_val) if qty_val else 1.0
        except Exception:
            quantity = 1.0
        uom = get_val("unit_of_measure")
        item_type = get_val("item_type")
        line_type = get_val("line_type")
        line_type = _classify_line_type(description, line_type)
        item_type = _coerce_item_type(item_type)

        items.append(
            BOMImportItem(
                line_number=line_number,
                part_number=part_number or None,
                description=description or None,
                quantity=quantity if quantity > 0 else 1.0,
                unit_of_measure=_normalize_uom(uom),
                item_type=item_type,
                line_type=line_type,
                find_number=find_number,
                name=get_val("name") or None,
                material=get_val("material") or None,
                # Passed through as written; normalized and validated on commit.
                sourcing=get_val("sourcing") or None,
                splice_group=get_val("splice_group") or None,
            )
        )
    return items


def _partial_read_messages(extraction_result: Any) -> List[str]:
    """Pages skipped or cut short by the extractor (OCR page cap, time budgets), as warning lines."""
    return [warning.message for warning in extraction_warnings(extraction_result)]


def _no_text_detail(read_warnings: List[str]) -> str:
    """The 400 detail for an upload with no usable text, naming any partial read that explains it."""
    if not read_warnings:
        return "Could not extract text from document"
    return " ".join(["Could not extract text from document.", *read_warnings])


@router.post("/import/preview", response_model=BOMImportPreviewResponse)
async def import_bom_preview(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """
    Upload a BOM or single-part document (PDF/DOC/DOCX/XLSX/XLS) and return a preview for review.
    Files over 20 MB are refused with 413 before any work runs.

    Excel uploads are parsed directly into a raw table plus a suggested column mapping (no LLM
    call) with a bounded scan: all sheets are read, at most 256 columns per row, more than
    1,000 consecutive blank rows ends that sheet's scan (later sheets are still read — review
    the preview rows), and a file is refused with 400 if it yields more than 10,000 data rows,
    scans more than 100,000 raw rows workbook-wide, or cannot be read as an Excel workbook.
    PDF/Word uploads go through text extraction + LLM extraction.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="File name is required")

    ext = f".{file.filename.split('.')[-1]}".lower() if "." in file.filename else ""
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported file type. Use PDF, Word, or Excel documents.")

    # Size first (413 without reading a byte when Starlette already counted too many), then a
    # read bounded at BOM_IMPORT_MAX_BYTES + 1 -- the whole body is never buffered just to measure it.
    ensure_upload_within_limit(file, BOM_IMPORT_MAX_BYTES)
    content = await read_upload_within_limit(file, BOM_IMPORT_MAX_BYTES)
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    filename = file.filename

    # Save + extraction + table parse + LLM call are CPU-bound sync work; run
    # them in the threadpool so a pathological upload can't stall the event
    # loop (the request-scoped Session is used sequentially from one worker
    # thread — same as a sync endpoint).
    def _build_preview_response() -> BOMImportPreviewResponse:
        doc_path = save_uploaded_document(content, filename)

        if ext in [".xlsx", ".xls"]:
            # Excel goes straight to the bounded table parser; the generic
            # text extraction below only feeds the LLM path, so running it
            # here would pay a full-workbook scan for output nobody reads.
            columns, rows = _extract_excel_table(doc_path, ext)
            if not rows:
                raise HTTPException(status_code=400, detail="No data rows found in Excel file.")
            mapping = _suggest_mapping(columns)
            items = _items_from_table(columns, rows, mapping)
            warnings: List[str] = []
            if not mapping.get("part_number"):
                warnings.append("Part number column not detected. Map it in the preview.")
            if not mapping.get("quantity"):
                warnings.append("Quantity column not detected. Map it in the preview.")
            assembly = BOMImportAssembly()
            return BOMImportPreviewResponse(
                document_type="bom",
                assembly=assembly,
                items=items,
                extraction_confidence="medium",
                warnings=warnings,
                raw_columns=columns,
                raw_rows=rows,
                suggested_mapping=mapping,
                source_format="excel",
            )

        extraction_result = extract_text_from_document(doc_path)
        read_warnings = _partial_read_messages(extraction_result)
        if not extraction_result.text or len(extraction_result.text.strip()) < 50:
            raise HTTPException(status_code=400, detail=_no_text_detail(read_warnings))

        extracted = extract_bom_data_with_llm(
            extraction_result.text, is_ocr=extraction_result.is_ocr, company_id=company_id
        )
        if extracted.get("_error"):
            raise HTTPException(status_code=400, detail=extracted.get("_error"))

        llm_assembly, llm_items, llm_warnings, confidence = _build_preview(extracted)
        llm_warnings = read_warnings + llm_warnings
        doc_type = (extracted.get("document_type") or ("bom" if llm_items else "part")).lower()
        if llm_items and doc_type != "bom":
            doc_type = "bom"

        return BOMImportPreviewResponse(
            document_type=doc_type,
            assembly=llm_assembly,
            items=llm_items,
            extraction_confidence=confidence,
            warnings=llm_warnings,
        )

    try:
        return await run_in_threadpool(_build_preview_response)
    except ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/import/commit", response_model=BOMImportResponse, status_code=status.HTTP_201_CREATED)
def import_bom_commit(
    payload: BOMImportCommitRequest,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """
    Commit a reviewed BOM/part import payload.

    Writes tamper-evident audit_log entries (extra_data.source = "bom_import"): one CREATE per
    created part, an UPDATE when an existing part is promoted to part_type=assembly, and one
    CREATE for the BOM with item_count + component part numbers summarized on the parent row.
    Conflicts are refused with actionable 400s and the whole import is rolled back: a part number
    matching a soft-deleted part, or a deleted / inactive / active BOM already occupying the
    assembly part.

    Unit Setup mode (set `unit_setup`, `number_components_from_drawing`, `component_revision`,
    `reconcile_existing_draft`, `assembly.customer_id` or an item's `customer_supplied`):
    drawn components are numbered `{assembly drawing}-{find #}` server-side (hardware and
    consumables keep shared numbers), a blank item type is `make`, new parts get the customer
    link, drawing number and component revision, a NEW part may be flagged customer-supplied,
    and every create is required audit evidence (extra_data.source = "unit_setup"; 503 and
    nothing saved if it cannot be written). An existing part is reused unchanged and listed in
    `reused_parts`; a customer or drawing mismatch is 409. The BOM stays draft.
    `reconcile_existing_draft` appends only find numbers not yet on the assembly's DRAFT BOM
    (a non-draft BOM is 409; nothing is updated or deleted). `dry_run` returns the plan with
    status 200 and writes nothing.
    """
    result = commit_bom_import(payload, db, current_user, company_id, audit)
    if result.dry_run:
        response.status_code = status.HTTP_200_OK
    return result


@router.post("/import", response_model=BOMImportResponse, status_code=status.HTTP_201_CREATED)
async def import_bom_or_part(
    file: UploadFile = File(...),
    create_missing_parts: bool = Form(True),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """
    Upload a BOM or single-part document (PDF/DOC/DOCX/XLSX/XLS) and create parts/BOM items.
    Files over 20 MB are refused with 413 before any work runs.

    The document is text-extracted and parsed by the LLM in one shot (no review step — prefer
    /bom/import/preview + /bom/import/commit for a reviewable flow). Excel text extraction is
    scan-bounded and degrades gracefully at the cap (partial text, "medium" confidence).

    Writes the same tamper-evident audit_log entries as /bom/import/commit
    (extra_data.source = "bom_import") and refuses the same conflicts with actionable 400s
    (soft-deleted part number collision; deleted / inactive / active BOM on the assembly part),
    rolling back the whole import.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="File name is required")

    ext = f".{file.filename.split('.')[-1]}".lower() if "." in file.filename else ""
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported file type. Use PDF, Word, or Excel documents.")

    # Size first (413 without reading a byte when Starlette already counted too many), then a
    # read bounded at BOM_IMPORT_MAX_BYTES + 1 -- the whole body is never buffered just to measure it.
    ensure_upload_within_limit(file, BOM_IMPORT_MAX_BYTES)
    content = await read_upload_within_limit(file, BOM_IMPORT_MAX_BYTES)
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    filename = file.filename

    # Save + extraction + LLM call + DB writes are CPU/DB-bound sync work; run
    # them in the threadpool so a large document can't stall the event loop
    # (the request-scoped Session and audit service are used sequentially from
    # one worker thread — same as a sync endpoint).
    def _run_import() -> BOMImportResponse:
        doc_path = save_uploaded_document(content, filename)
        extraction_result = extract_text_from_document(doc_path)
        read_warnings = _partial_read_messages(extraction_result)
        if not extraction_result.text or len(extraction_result.text.strip()) < 50:
            raise HTTPException(status_code=400, detail=_no_text_detail(read_warnings))

        extracted = extract_bom_data_with_llm(
            extraction_result.text, is_ocr=extraction_result.is_ocr, company_id=company_id
        )
        if extracted.get("_error"):
            raise HTTPException(status_code=400, detail=extracted.get("_error"))

        items = extracted.get("items", []) or []
        assembly = extracted.get("assembly", {}) or {}
        doc_type = (extracted.get("document_type") or ("bom" if items else "part")).lower()
        if items and doc_type != "bom":
            doc_type = "bom"

        warnings: List[str] = list(read_warnings)
        missing_parts: List[str] = []

        assembly_number = _safe_part_number(assembly.get("part_number")) or _safe_part_number(
            assembly.get("drawing_number")
        )
        if not assembly_number:
            assembly_number = (
                _generate_fallback_part_number("ASSY", 1)
                if doc_type == "bom"
                else _generate_fallback_part_number("PART", 1)
            )
            warnings.append("Assembly/part number not found; generated a temporary number.")

        assembly_name = (assembly.get("name") or assembly.get("description") or assembly_number).strip()
        assembly_description = (assembly.get("description") or assembly.get("name") or "").strip()
        assembly_revision = (assembly.get("revision") or "A").strip()
        # The BOM's label (PR 12a): normalized, 422 blank / over 20, refused before any write. The
        # assembly PART keeps ``assembly_revision`` as today (stripped, not upper-cased): this
        # changes BOM labels, not part labels. A part-only import writes no BOM and is not checked.
        bom_label = (
            None
            if doc_type == "part" and not items
            else bom_revision_service.normalize_bom_label(assembly_revision or "A")
        )
        assembly_drawing = _safe_part_number(assembly.get("drawing_number"))
        assembly_part_type = _resolve_import_parent_part_type(doc_type, assembly.get("part_type"))

        # Get or create assembly part
        existing_part = (
            db.query(Part).filter(Part.part_number == assembly_number, Part.company_id == company_id).first()
        )
        if existing_part is not None and existing_part.is_deleted:
            _reject_deleted_part(db, assembly_number)
        if existing_part:
            assembly_part = existing_part
            _promote_existing_part_to_assembly(
                db, assembly_part, doc_type=doc_type, company_id=company_id, audit=audit, warnings=warnings
            )
        else:
            assembly_part = Part(
                part_number=assembly_number,
                revision=assembly_revision,
                name=assembly_name,
                description=assembly_description,
                part_type=assembly_part_type,
                unit_of_measure=UnitOfMeasure.EACH.value,
                drawing_number=assembly_drawing,
                created_by=current_user.id,
                company_id=company_id,
            )
            db.add(assembly_part)
            db.flush()
            audit.log_create(
                "part",
                assembly_part.id,
                assembly_part.part_number,
                new_values=assembly_part,
                extra_data={"source": "bom_import"},
            )

        created_parts = 0 if existing_part else 1
        created_bom_items = 0
        bom_id: Optional[int] = None

        if doc_type == "part" and not items:
            db.commit()
            return BOMImportResponse(
                document_type="part",
                assembly_part_id=assembly_part.id,
                assembly_part_number=assembly_part.part_number,
                bom_id=None,
                created_parts=created_parts,
                created_bom_items=0,
                extraction_confidence=extracted.get("extraction_confidence", "low"),
                warnings=warnings,
            )

        # If any BOM row already occupies the assembly part, block the import.
        _reject_existing_bom(db, assembly_part, company_id)

        if bom_label is None:  # unreachable: the part-only branch returned above
            raise RuntimeError("BOM import reached the BOM branch without a BOM label")
        bom = BOM(
            part_id=assembly_part.id,
            revision=bom_label,
            description=assembly_description,
            status="draft",
            bom_type="standard",
            created_by=current_user.id,
            company_id=company_id,
        )
        db.add(bom)
        _flush_new_bom(db, assembly_part.part_number, retry="retrying the import")
        bom_id = bom.id

        next_line = 10
        component_part_numbers: List[str] = []
        for idx, item in enumerate(items, start=1):
            # Same tolerance as the preview: a non-integer item number is the find number.
            sequence, leftover = parse_line_number(item.get("line_number"))
            item_number = sequence or next_line
            next_line = item_number + 10
            find_number = _clean_text(item.get("find_number")) or leftover
            description = (item.get("description") or "").strip()
            item_part_number = _safe_part_number(item.get("part_number"))
            line_type = _classify_line_type(description, item.get("line_type"))
            item_type = _coerce_item_type(item.get("item_type"))
            part_type = _infer_part_type(line_type, item_type, description)
            uom = item.get("unit_of_measure")

            part_name = _clean_text(item.get("name")) or description or item_part_number or f"Item {item_number}"
            if not item_part_number:
                warnings.append(f"Line {item_number}: missing part number; generated automatically.")

            component_part, missing, was_created = _ensure_part(
                db,
                item_part_number,
                part_name,
                description,
                part_type,
                None,
                uom,
                create_missing_parts,
                idx,
                company_id=company_id,
                audit=audit,
                created_by=current_user.id,
                warnings=warnings,
                line_label=f"Line {item_number}",
            )
            if missing:
                missing_parts.append(missing)
                continue

            if was_created:
                created_parts += 1
            component_part_numbers.append(component_part.part_number)

            # Same optional sourcing / splice-group handling as the review-commit importer.
            line_label = f"Line {item_number}"
            with _rollback_on_refusal(db):
                line_sourcing = resolve_line_sourcing(item.get("sourcing"), component_part, line_label=line_label)
                line_splice_group = normalize_splice_group(item.get("splice_group"), line_label=line_label)
                validate_new_line(
                    sourcing=line_sourcing,
                    item_type=item_type,
                    splice_group=line_splice_group,
                    find_number=find_number,
                    component=component_part,
                    line_label=line_label,
                )

            quantity = float(item.get("quantity") or 1)
            bom_item = BOMItem(
                bom_id=bom.id,
                component_part_id=component_part.id,
                item_number=item_number,
                quantity=quantity if quantity > 0 else 1.0,
                item_type=item_type,
                line_type=line_type,
                # BOM-LINE WRITE PATH 2 of 4 (one-shot upload+commit importer). Same rule
                # as path 1: an unstated unit inherits the component part's.
                unit_of_measure=_resolve_line_uom(uom, component_part, normalize_stated=True),
                reference_designator=item.get("reference_designator"),
                find_number=find_number,
                notes=item.get("notes"),
                sourcing=line_sourcing,
                splice_group=line_splice_group,
                company_id=company_id,
            )
            db.add(bom_item)
            created_bom_items += 1

        if missing_parts:
            db.rollback()
            raise HTTPException(status_code=400, detail=f"Missing parts: {', '.join(missing_parts)}")

        # One audit row for the BOM with the items summarized (house pattern:
        # the WO import logs the parent and summarizes children in extra_data),
        # before the terminal commit so it persists atomically with the import.
        #
        # ``bom_identifier``, NOT the bare part number. Both importers used to write
        # ``"WRC-1001"`` here while the six header verbs write ``"WRC-1001 BOM rev A"`` for
        # the SAME ``resource_type="bom"`` chain -- so an import-born BOM's CREATE row was
        # the one row about that document that did not match the shape of every row that
        # follows it, and the revision (which the importer knows: it just wrote it) appeared
        # nowhere on the row. The bare number also collides visually with the
        # ``resource_type="part"`` rows this same import writes.
        #
        # Forward-only, deliberately: audit rows are immutable and prod already holds bare-
        # shaped rows, so this is a documented discontinuity rather than a rewritten history
        # -- the house "correct-forward, never backfill" posture, and invariant 2 forbids the
        # alternative outright. The discontinuity is one-directional and mild: the new form
        # CONTAINS the old one, and the audit search filters on
        # ``resource_identifier.ilike("%q%")`` (``audit.py``), so an auditor searching the
        # part number still matches rows of both shapes. Only a search for the full new
        # string misses the pre-existing ones.
        audit.log_create(
            "bom",
            bom.id,
            bom_identifier(assembly_part.part_number, bom.revision),
            new_values=bom,
            extra_data={
                "source": "bom_import",
                "item_count": created_bom_items,
                "component_part_numbers": component_part_numbers,
            },
        )

        db.commit()

        return BOMImportResponse(
            document_type="bom",
            assembly_part_id=assembly_part.id,
            assembly_part_number=assembly_part.part_number,
            bom_id=bom_id,
            created_parts=created_parts,
            created_bom_items=created_bom_items,
            extraction_confidence=extracted.get("extraction_confidence", "low"),
            warnings=warnings,
        )

    try:
        return await run_in_threadpool(_run_import)
    except ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/", response_model=List[BOMResponse])
def list_boms(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=10000),
    status: Optional[str] = None,
    active_only: bool = True,
    part_id: Optional[int] = Query(
        None, gt=0, description="Only this part's BOMs (every live revision of it, with active_only=false)."
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """List BOMs. ``part_id`` narrows to one part (with ``active_only=false``, every live revision of it).

    The revision picker and the revision panel read one part's BOMs only."""
    # Use selectinload to avoid N+1 queries for parts and items
    query = (
        db.query(BOM)
        .filter(
            BOM.company_id == company_id,
            # Invariant 3: ``BOM`` carries ``SoftDeleteMixin`` and ``delete_bom`` is now a
            # SOFT delete, so every read path has to say so or a deleted BOM keeps showing
            # up in the list exactly as it did before it was deleted.
            BOM.is_deleted == False,  # noqa: E712
        )
        .options(selectinload(BOM.items))
    )

    if active_only:
        query = query.filter(BOM.is_active == True)

    if status:
        query = query.filter(BOM.status == status)

    if part_id is not None:
        query = query.filter(BOM.part_id == part_id)

    # A stable order, so skip/limit pages never skip or repeat a row.
    boms = query.order_by(BOM.id).offset(skip).limit(limit).all()

    # Preload BOM existence for component parts to avoid per-item queries
    component_ids = {item.component_part_id for bom in boms for item in (bom.items or []) if item.component_part_id}
    has_bom_by_part_id = {pid: True for pid in parts_with_active_bom(db, component_ids, company_id)}
    # One TENANT-SCOPED read for every component on the page. This replaced
    # ``selectinload(BOMItem.component_part)``: that relationship has no ``company_id``
    # predicate, so on a mis-parented line it rendered a FOREIGN part's number and name
    # into this tenant's list response. See ``tenant_parts_by_id``.
    components_by_id = tenant_parts_by_id(db, component_ids, company_id)
    # And the same read for the HEADERS' parent parts, which came off the equally unscoped
    # ``selectinload(BOM.part)``: a mis-parented header rendered a foreign part number and
    # name as the assembly this BOM builds.
    parents_by_id = tenant_parts_by_id(db, {bom.part_id for bom in boms}, company_id)

    result = []
    for bom in boms:
        try:
            # Resolved TENANT-SCOPED above, never off ``bom.part``.
            part = parents_by_id.get(bom.part_id)

            # Build part info safely
            part_info = None
            if part:
                part_info = PartInfo(
                    id=part.id,
                    part_number=part.part_number or "",
                    name=part.name or "",
                    revision=part.revision or "A",
                    part_type=part.part_type.value if part.part_type else "manufactured",
                )

            # Items are already loaded via selectinload
            items = bom.items or []
            items_list = []
            for item in items:
                try:
                    # Resolved TENANT-SCOPED above, never off ``item.component_part``.
                    component = components_by_id.get(item.component_part_id)

                    component_info = None
                    if component:
                        # ``has_bom`` from the ONE batched probe above -- a page of BOMs
                        # must not become one probe per line.
                        component_info = component_part_info(
                            component, has_bom=has_bom_by_part_id.get(component.id, False)
                        )

                    items_list.append(
                        BOMItemResponse(
                            id=item.id,
                            bom_id=item.bom_id,
                            component_part_id=item.component_part_id,
                            item_number=item.item_number if item.item_number is not None else 10,
                            quantity=item.quantity if item.quantity is not None else 1.0,
                            item_type=item.item_type if item.item_type else BOMItemType.MAKE,
                            line_type=item.line_type if item.line_type else BOMLineType.COMPONENT,
                            unit_of_measure=item.unit_of_measure or "each",
                            reference_designator=item.reference_designator,
                            find_number=item.find_number,
                            notes=item.notes,
                            torque_spec=item.torque_spec,
                            installation_notes=item.installation_notes,
                            work_center_id=item.work_center_id,
                            operation_sequence=item.operation_sequence if item.operation_sequence is not None else 10,
                            scrap_factor=item.scrap_factor if item.scrap_factor is not None else 0.0,
                            lead_time_offset=item.lead_time_offset if item.lead_time_offset is not None else 0,
                            is_optional=item.is_optional if item.is_optional is not None else False,
                            is_alternate=item.is_alternate if item.is_alternate is not None else False,
                            alternate_group=item.alternate_group,
                            sourcing=item.sourcing or BOMSourcing.IN_HOUSE.value,
                            splice_group=item.splice_group,
                            release_mode=item.release_mode,
                            release_group=item.release_group,
                            tags=item.tags,
                            component_part=component_info,
                            created_at=item.created_at,
                            updated_at=item.updated_at,
                        )
                    )
                except Exception:
                    pass  # Skip items that fail

            bom_response = BOMResponse(
                id=bom.id,
                part_id=bom.part_id,
                revision=bom.revision or "A",
                description=bom.description or "",
                bom_type=bom.bom_type or "standard",
                status=bom.status or "draft",
                is_active=bom.is_active if bom.is_active is not None else True,
                effective_date=bom.effective_date,
                created_at=bom.created_at,
                updated_at=bom.updated_at,
                part=part_info,
                items=items_list,
            )
            result.append(bom_response)
        except Exception:
            pass  # Skip BOMs that fail

    return result


@router.post("/", response_model=BOMResponse)
def create_bom(
    bom_in: BOMCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Create a new BOM for a part.

    Audited as ``bom`` (CREATE) for the header **plus** one ``bom_line`` (CREATE) per inline
    line. Recording a line added later while not recording the lines the document was born
    with is not a record -- this is BOM-line write path 3 of 4, and PR #194 audited the
    other three.

    **404** for a missing or deleted part; **400** for a missing or deleted component part and
    **409** for an inactive one (choose a live part or reactivate it).
    """
    # The label as stored (PR 12a): stripped and upper-cased, 422 blank or over 20 characters --
    # before anything is read or written. No label pattern on this door (owner Q5).
    label = bom_revision_service.normalize_bom_label(bom_in.revision)

    # Check if part exists
    # A deleted parent part resolves like an absent one (invariant 3; PR 12b).
    part = (
        db.query(Part)
        .filter(Part.id == bom_in.part_id, Part.company_id == company_id, Part.is_deleted == False)  # noqa: E712
        .first()
    )
    if not part:
        raise HTTPException(status_code=404, detail="Part not found")

    # Check if ANY BOM row already occupies this part -- not just an active one, and not just
    # one at this revision. This door creates a part's FIRST BOM only: a second revision's BOM
    # comes from the customer-revision verb (PR 7b) or the BOM revision copy (PR 9), even though
    # the schema now allows one per (company, part, revision) (migration 144). The old
    # ``is_active == True`` probe could not see a soft-deleted (or merely deactivated) row and
    # died on the then-global unique with an IntegrityError 500. Scoped to the active company,
    # which the old probe also was not.
    existing = db.query(BOM).filter(BOM.part_id == bom_in.part_id, BOM.company_id == company_id).first()
    if existing:
        raise HTTPException(
            status_code=400,
            detail=_existing_bom_conflict_detail(
                part.part_number,
                bom_is_deleted=bool(existing.is_deleted),
                bom_is_active=bool(existing.is_active),
                retry="creating a new one",
            ),
        )

    # Resolve every component BEFORE the header is written, so a refused line leaves nothing staged.
    # Validate component part exists IN THIS COMPANY (invariant #1). Unscoped, this resolved
    # another tenant's Part -- which since the UoM change is not merely a disclosure through
    # ``build_bom_item_response`` but a WRITE: ``_resolve_line_uom`` would stamp that foreign
    # part's stocking unit onto this tenant's bom_items row. A deleted component resolves like an
    # absent one, with this door's own not-found answer; an inactive one is refused 409 (PR 12b: a
    # line selection door, like the item add).
    components: List[Part] = []
    for item_data in bom_in.items:
        component = db.query(Part).filter(Part.id == item_data.component_part_id, Part.company_id == company_id).first()
        if not component or component.is_deleted:
            raise HTTPException(status_code=400, detail=f"Component part ID {item_data.component_part_id} not found")
        _assert_component_selectable(component)
        components.append(component)

    # Create BOM
    bom = BOM(
        part_id=bom_in.part_id,
        revision=label,
        description=bom_in.description,
        bom_type=bom_in.bom_type,
        created_by=current_user.id,
    )
    bom.company_id = company_id
    db.add(bom)
    # Last line of defence behind the probe above -- see ``_flush_new_bom``.
    _flush_new_bom(db, part.part_number, retry="creating it")

    # (line, component) pairs, kept so the per-line audit rows below can name the component
    # by the part number this request already resolved TENANT-SCOPED.
    created_lines: List[Tuple[BOMItem, Part]] = []

    # Add items
    for item_data, component in zip(bom_in.items, components):

        # Same ownership rule as the single-add path: this is BOM-line write path 3 of 4
        # and it splats ``model_dump()`` straight into ``BOMItem``, so an unchecked
        # ``work_center_id`` here reopens the hole the other paths close.
        _assert_work_center_owned(db, item_data.work_center_id, company_id)

        # Check for circular reference
        if item_data.component_part_id == bom_in.part_id:
            raise HTTPException(status_code=400, detail="BOM cannot contain itself as a component")

        # BOM-LINE WRITE PATH 3 of 4 (BOM created with its lines in one call). The schema
        # no longer supplies a literal "each", so an omitted unit arrives as ``None`` here
        # and inherits the component part's. Resolved BEFORE the splat, because the splat
        # would otherwise hand ``BOMItem`` an explicit ``None`` and leave whether the
        # column default fires up to SQLAlchemy's insert-time treatment of it.
        line_values = item_data.model_dump()
        line_values["unit_of_measure"] = _resolve_line_uom(line_values.get("unit_of_measure"), component)
        # Sourcing + splice group (migration 139): resolved and validated BEFORE the splat,
        # through the one rule set every BOM-line write path shares.
        with _rollback_on_refusal(db):
            line_values["sourcing"] = resolve_line_sourcing(line_values.get("sourcing"), component)
            line_values["splice_group"] = normalize_splice_group(line_values.get("splice_group"))
            validate_new_line(
                sourcing=line_values["sourcing"],
                item_type=line_values.get("item_type"),
                splice_group=line_values["splice_group"],
                find_number=line_values.get("find_number"),
                component=component,
            )
            # Release marks (migration 149). Omitted stays unset. Never inferred.
            line_values["release_mode"], line_values["release_group"] = resolve_release_pair(
                line_values.get("release_mode"), line_values.get("release_group")
            )
            try:
                line_values["tags"] = normalize_tags(line_values.get("tags"))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        item = BOMItem(bom_id=bom.id, company_id=company_id, **line_values)
        db.add(item)
        created_lines.append((item, component))

    db.flush()  # assigns every item.id for the audit rows below

    # Resolved ONCE, after every line is in place, so the walk sees the finished document
    # rather than a prefix of it -- and so a 40-line assembly does not pay for 40 walks.
    # Same ``extra_data`` shape as the three line verbs, which is what makes an arming
    # verdict and the edits around it correlatable on one chain (see ``_armed_extra_data``).
    armed = armed_parts_affected_by_bom(db, bom, company_id=company_id)
    armed_extra = _armed_extra_data(armed)
    identifier = bom_identifier(part.part_number, bom.revision)

    # BEFORE the terminal commit. AuditService.log() only FLUSHES, and the request session
    # never commits on teardown -- a call placed after db.commit() opens a fresh transaction
    # that get_db teardown rolls back, silently discarding the row. Same rule and same
    # comment as ``add_bom_item``.
    audit.log_create("bom", bom.id, identifier, new_values=bom, extra_data=armed_extra)
    for item, component in created_lines:
        audit.log_create(
            "bom_line",
            item.id,
            bom_line_identifier(part.part_number, item.item_number, component.part_number),
            new_values=item,
            extra_data=armed_extra,
        )

    db.commit()
    db.refresh(bom)

    # Return with full response
    return get_bom(bom.id, db, current_user, company_id)


# How many CANDIDATE rows the mismatch scan will pull before it stops and says so. The
# SQL predicate has already narrowed to disagreeing lines by the time this bites, so a
# tenant would need thousands of genuinely-wrong lines to reach it; the ceiling exists so
# that a pathological BOM set degrades into a truthful "there are at least this many"
# rather than into an unbounded query behind a synchronous request.
_UOM_MISMATCH_SCAN_CEILING = 5000


# DECLARED BEFORE ``@router.get("/{bom_id}")`` ON PURPOSE. FastAPI matches routes in
# declaration order, and ``/{bom_id}`` is a single-segment path parameter that would
# happily swallow the literal ``/uom-mismatches`` and 422 on the int conversion. Moving
# this below that route silently breaks the endpoint. Keep it here.
@router.get(
    "/uom-mismatches",
    response_model=BOMUomMismatchReport,
    summary="BOM lines whose stated unit of measure disagrees with the component part's",
)
def list_bom_uom_mismatches(
    part_id: Optional[int] = Query(None, description="Only lines on this assembly part's own BOM(s)"),
    bom_id: Optional[int] = Query(None, description="Only lines on this BOM"),
    component_part_id: Optional[int] = Query(None, description="Only lines naming this component part"),
    active_only: bool = Query(True, description="Only active BOMs — the ones a backflush actually reads"),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Every BOM line in this company whose stated unit contradicts its component part's.

    **This is the gate on arming a real part for automatic backflush.** The BLOCKING
    ``unit_of_measure_mismatch`` diagnostic refuses ``Part.backflush_components`` at opt-in
    and refuses that component at completion, and nothing in the platform converts units —
    a line stating ``each`` against a part stocked in ``sheets`` would issue the wrong
    quantity of the right material. New lines now inherit the component's unit
    (``_resolve_line_uom``), but this series is **correct-forward and does not backfill**:
    lines written before that change keep what they have. This endpoint is how a human
    finds and corrects them, deliberately, one at a time.

    **Pure read — writes nothing.** No ledger row, no audit row, no operational event.

    The comparison is ``models.part.uom_disagrees``, the SAME predicate the diagnostic
    uses, so the two cannot list different rows. In particular ``ea`` does NOT satisfy
    ``each`` here — that is not a bug to fix by teaching this synonyms, it is a stored
    value a human should normalise, because the gate will keep refusing it either way.

    Scope notes, so the numbers are read correctly:

    * ``part_id`` narrows to lines on that assembly's OWN BOM. It does NOT follow nested
      sub-assembly BOMs, which a readiness check for that part DOES reach. **The
      unfiltered report is the authoritative pre-arming worklist**; the filter is for
      working one assembly at a time.
    * ``blocks_backflush`` is False on alternate / optional / reference lines — the
      backflush never issues those, so they raise no diagnostic and refuse nothing.
    * Soft-deleted component parts are INCLUDED (with ``component_is_deleted``), because
      the readiness explosion resolves them on purpose; filtering them out here would hide
      a row that still blocks.

    Gated to ADMIN / MANAGER / SUPERVISOR: it is a remediation worklist, and that is
    exactly the set of roles that can edit a BOM line (``PUT /bom/items/{id}``) or arm the
    flag (``PUT /parts/{id}``). Handing it to someone who cannot act on it buys nothing.
    """
    assembly_part = aliased(Part)
    component_part = aliased(Part)

    # SQL-side narrowing only. It reproduces ``uom_disagrees`` closely enough to be a cheap
    # pre-filter, but it is NOT the authority: ``Part.unit_of_measure`` is a native enum
    # (hence the cast — Postgres will not apply string functions to it), and SQL ``trim``
    # strips spaces where Python's ``strip`` strips all whitespace. That gap can only ever
    # let a row THROUGH to the Python check below, never hide one from it, so the
    # authoritative predicate runs in Python on every candidate.
    line_label = func.lower(func.trim(func.coalesce(BOMItem.unit_of_measure, "")))
    part_label = func.lower(func.trim(func.coalesce(cast(component_part.unit_of_measure, String), "")))

    query = (
        db.query(BOMItem, BOM, assembly_part, component_part)
        .join(BOM, BOM.id == BOMItem.bom_id)
        .join(assembly_part, assembly_part.id == BOM.part_id)
        .join(component_part, component_part.id == BOMItem.component_part_id)
        .filter(
            # Tenant isolation on every table the row is assembled from. ``BOMItem`` is
            # scoped explicitly rather than inherited through its BOM because the backflush
            # explosion scopes it the same way (``_explode_backflush_bom``), and a report
            # that walked a wider set than the gate does would list rows nobody can act on.
            BOM.company_id == company_id,
            BOMItem.company_id == company_id,
            assembly_part.company_id == company_id,
            component_part.company_id == company_id,
            # A soft-deleted BOM is not a remediation target: nothing explodes it any more
            # (invariant 3), so a line on one blocks nothing and listing it would send a
            # human to fix a document the shop has deleted.
            BOM.is_deleted == False,  # noqa: E712
            line_label != "",
            part_label != "",
            line_label != part_label,
        )
    )

    if active_only:
        query = query.filter(BOM.is_active == True)  # noqa: E712
    if bom_id is not None:
        query = query.filter(BOM.id == bom_id)
    if part_id is not None:
        query = query.filter(BOM.part_id == part_id)
    if component_part_id is not None:
        query = query.filter(BOMItem.component_part_id == component_part_id)

    candidates = (
        query.order_by(
            assembly_part.part_number.asc(),
            BOM.id.asc(),
            BOMItem.item_number.asc(),
            BOMItem.id.asc(),
        )
        .limit(_UOM_MISMATCH_SCAN_CEILING + 1)
        .all()
    )
    truncated = len(candidates) > _UOM_MISMATCH_SCAN_CEILING
    candidates = candidates[:_UOM_MISMATCH_SCAN_CEILING]

    # Two passes on purpose. ``uom_disagrees`` is the AUTHORITY (the SQL predicate above is
    # only a narrowing pre-filter), so an accurate ``total`` genuinely requires walking every
    # candidate -- but building a response model for each one does not. A tenant mid-
    # remediation can hold thousands of legacy ``each`` lines, and constructing all of them to
    # return a page of 100 wasted the work on every page the client asked for.
    passing = [row for row in candidates if uom_disagrees(row[0].unit_of_measure, row[3].unit_of_measure)]

    rows: List[BOMLineUomMismatch] = []
    for item, bom, assembly, component in passing[skip : skip + limit]:
        rows.append(
            BOMLineUomMismatch(
                bom_id=bom.id,
                bom_revision=bom.revision,
                bom_status=bom.status,
                bom_is_active=bool(bom.is_active),
                part_id=assembly.id,
                part_number=assembly.part_number or "",
                bom_item_id=item.id,
                item_number=item.item_number,
                component_part_id=component.id,
                component_part_number=component.part_number or "",
                component_part_name=component.name,
                component_is_deleted=bool(getattr(component, "is_deleted", False)),
                # The NORMALISED labels the comparison actually used, not the raw column
                # text: what the row shows has to be what the gate compared.
                line_unit_of_measure=uom_label(item.unit_of_measure),
                component_unit_of_measure=uom_label(component.unit_of_measure),
                blocks_backflush=bom_line_is_backflush_consumed(item),
            )
        )

    return BOMUomMismatchReport(total=len(passing), returned=len(rows), truncated=truncated, items=rows)


# DECLARED BEFORE ``@router.get("/{bom_id}")`` for the same reason as ``/uom-mismatches``.
@router.get(
    "/compare",
    response_model=BOMCompareResponse,
    summary="Compare two BOM revisions of one part, line by line",
)
def compare_bom_revisions(
    from_bom_id: int = Query(..., gt=0, description="The older BOM (the left column)"),
    to_bom_id: int = Query(..., gt=0, description="The newer BOM (the right column)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Compare two BOMs of the same part (two revisions), line by line. A pure read; writes nothing.

    Lines pair on the find # (trimmed, upper-cased), then on the item number when the find # is
    blank, then on find # + component when a find # repeats. Lines the compare cannot tell apart
    are returned in ``unmatched``, never paired silently. Each row is ``added``, ``removed``,
    ``changed`` (with ``changed_fields``: component, quantity, unit of measure, sourcing, splice
    group, item type, line type, reference designator, optional) or ``unchanged``.

    404 when either BOM is not a live BOM in your company; 422 when they are the same BOM or
    belong to different parts. Open to anyone who can read a BOM.
    """
    return compare_boms(db, company_id, from_bom_id=from_bom_id, to_bom_id=to_bom_id)


@router.get("/{bom_id}", response_model=BOMResponse)
def get_bom(
    bom_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get a specific BOM with all items"""
    try:
        bom = (
            db.query(BOM)
            .options(joinedload(BOM.items))
            .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
            .first()
        )

        if not bom:
            raise HTTPException(status_code=404, detail="BOM not found")

        # The parent part TENANT-SCOPED, never ``bom.part`` -- that relationship carries no
        # ``company_id`` predicate, so on a mis-parented header it rendered another
        # company's part number and name as the assembly. See ``tenant_parts_by_id``.
        parent_part = tenant_parts_by_id(db, [bom.part_id], company_id).get(bom.part_id)

        # Safely get part_type - handle both enum and string values
        part_type_val = "manufactured"
        if parent_part and parent_part.part_type:
            if hasattr(parent_part.part_type, 'value'):
                part_type_val = parent_part.part_type.value
            else:
                part_type_val = str(parent_part.part_type)

        component_ids = {item.component_part_id for item in bom.items if item.component_part_id}
        has_bom_by_part_id = {pid: True for pid in parts_with_active_bom(db, component_ids, company_id)}
        # TENANT-SCOPED component resolution, batched, replacing
        # ``joinedload(BOMItem.component_part)`` -- see ``tenant_parts_by_id``.
        components_by_id = tenant_parts_by_id(db, component_ids, company_id)

        return BOMResponse(
            id=bom.id,
            part_id=bom.part_id,
            revision=bom.revision,
            description=bom.description,
            bom_type=bom.bom_type or "standard",
            status=bom.status,
            is_active=bom.is_active,
            effective_date=bom.effective_date,
            created_at=bom.created_at,
            updated_at=bom.updated_at,
            part=(
                PartInfo(
                    id=parent_part.id,
                    part_number=parent_part.part_number or "",
                    name=parent_part.name or "",
                    revision=parent_part.revision or "A",
                    part_type=part_type_val,
                )
                if parent_part
                else None
            ),
            items=[
                build_bom_item_response(
                    item, db, has_bom_by_part_id, company_id=company_id, components_by_id=components_by_id
                )
                for item in bom.items
            ],
        )
    except HTTPException:
        raise
    except Exception:
        # The traceback goes to the log (and Sentry, via main.py), never to the client:
        # a 500 body is readable by every authenticated caller and a formatted traceback
        # discloses absolute paths, ORM internals and library versions. See the guard at
        # tests/test_no_traceback_in_error_response_guard.py.
        logger.exception("Error getting BOM %s", bom_id)
        raise HTTPException(status_code=500, detail="Error getting BOM")


@router.get("/by-part/{part_id}", response_model=BOMResponse)
def get_bom_by_part(
    part_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get the active BOM for a part"""
    bom = (
        db.query(BOM)
        .filter(
            BOM.part_id == part_id,
            BOM.company_id == company_id,
            BOM.is_active == True,  # noqa: E712
            BOM.is_deleted == False,  # noqa: E712
        )
        .first()
    )

    if not bom:
        raise HTTPException(status_code=404, detail="No active BOM found for this part")

    return get_bom(bom.id, db, current_user, company_id)


@router.put("/{bom_id}", response_model=BOMResponse)
def update_bom(
    bom_id: int,
    bom_in: BOMUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Update a BOM header.

    On a DRAFT BOM every field in ``BOMUpdate`` is editable. On a RELEASED BOM only
    ``description`` is -- ``revision`` / ``bom_type`` / ``effective_date`` are the approved
    document's identity, its explosion semantics and its AS9100D effectivity, and changing
    any of them in place would relabel or re-date an approved configuration without
    re-approval. Unrelease the BOM to change those. Any other status is fully locked.

    ``status`` is NOT in ``BOMUpdate`` and cannot be written here at all -- both transitions
    belong to ``release_bom`` / ``unrelease_bom``, which are Admin/Manager and stamp (or
    clear) the approval evidence. Before that field was deleted a SUPERVISOR could
    ``PUT {"status": "released"}`` and produce a released controlled document with
    ``approved_by``/``approved_at`` NULL -- an approved document with no approver -- while
    bypassing both the Admin/Manager gate and the "no items" precondition on the release
    verb. An unset field on the request body is ignored (Pydantic ``extra="ignore"``), so a
    legacy client still gets 200 with the true status echoed back in ``BOMResponse``.

    A released ``description`` edit deliberately does NOT re-stamp ``approved_by`` /
    ``approved_at`` -- a divergence from ``routing.update_operation``, which re-stamps
    because its carved-out fields ARE the released production content. A BOM description is
    metadata about the document, not the configuration; re-stamping it would overwrite the
    record of who approved the actual configuration in order to record a typo fix.

    ``revision`` (a draft's rename, PR 12a) is stored stripped and upper-cased (**422** blank or
    over 20 characters); a ``null`` or the label already stored (up to case and end spaces) is
    ignored; a rename locks the part, then the BOM, and is **404** when the part is deleted and
    **409** when another BOM of the part (a deleted one counts) already has the label.

    Audited as ``bom`` (UPDATE), and only when something actually changed.
    """
    bom = (
        db.query(BOM)
        .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if not bom:
        raise HTTPException(status_code=404, detail="BOM not found")

    update_data = bom_in.model_dump(exclude_unset=True)

    # The rename (PR 12a). Settled BEFORE ``changed_fields`` and the status gate, and before the
    # first ``setattr`` -- whose loop walks ``update_data``, so a label that must not be written
    # is POPPED from it, never merely left out of ``changed_fields``:
    #
    # * ``"revision": null`` is ignored (owner Q10; ``assert_revision_unchanged``'s rule: an edit
    #   form never clears the label). It used to store NULL and then 500 on the response;
    # * the label already stored, up to case and end whitespace, is ignored too, so a form-shaped
    #   PUT echoing a legacy ``"b"`` is not a rename to ``"B"`` (no existing label is rewritten,
    #   owner Q2) and does not trip a released BOM's freeze on a description edit;
    # * anything else is a rename: normalized (``normalize_bom_label``: 422 blank / over 20), then
    #   the PART row is locked and the BOM re-read ``FOR UPDATE`` -- part, then BOM, the canonical
    #   order (the copy verbs and activate take the same part lock, so every door that can add a
    #   second label to a part is serialized; the BOM lock closes the race with ``release_bom``).
    #   A deleted part's BOM is not renamed (404, owner Q8). The status gate below reads the
    #   locked row, and the label probe runs after it.
    # Set only on a real rename: the locked part the label probe and the clash 409 name.
    rename_part: Optional[Part] = None
    if "revision" in update_data:
        sent = update_data["revision"]
        if sent is None or same_revision_label(sent, bom.revision):
            update_data.pop("revision")
        else:
            label = bom_revision_service.normalize_bom_label(sent)
            part = lock_live_part_or_404(db, company_id, bom.part_id)
            locked = (
                db.query(BOM)
                .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
                .with_for_update()
                .populate_existing()
                .first()
            )
            if locked is None:
                raise HTTPException(status_code=404, detail="BOM not found")
            bom = locked
            if same_revision_label(label, bom.revision):
                update_data.pop("revision")
            else:
                update_data["revision"] = label
                rename_part = part

    # Only fields present in the payload AND different from the current value count as
    # changes (semantics copied from ``routing.update_operation``). Without this, a
    # form-shaped client that PUTs the whole record back would be refused for changing
    # nothing.
    #
    # The comparison is only sound while both sides are of the same shape, and
    # ``effective_date`` is the one field where that took work: the column is a NAIVE
    # ``DateTime`` while ``BOMResponse`` (a ``UTCModel``) serves the value with a trailing
    # ``Z``, so a round-tripped payload parsed to an AWARE datetime -- and ``naive !=
    # aware`` is ``True``. The field therefore counted as changed on EVERY no-op PUT, which
    # 400'd released BOMs (the freeze reads it as an edit to the AS9100D effectivity). The
    # chain itself stayed clean only because ``_audit_values`` below normalizes BOTH halves
    # of the diff and ``log_update`` drops an empty one -- do not remove that belt while
    # relying on this. ``BOMUpdate`` now normalizes the field to naive UTC in the schema
    # (``_normalize_to_naive_utc``); do not add a datetime field to that model without the
    # same validator.
    changed_fields = {f for f, v in update_data.items() if getattr(bom, f) != v}

    # Status gate -- evaluated BEFORE the first setattr, so a refusal leaves the row
    # untouched. See ``_assert_bom_lines_editable`` for the same placement rule on lines.
    if changed_fields:
        if bom.status == "released":
            frozen = changed_fields - _BOM_RELEASED_EDITABLE_FIELDS
            if frozen:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Released BOM: only the description can be edited — unrelease the BOM "
                        "to change revision, BOM type or effectivity."
                    ),
                )
        elif bom.status != "draft":
            raise HTTPException(status_code=400, detail=_BOM_NOT_DRAFT_MSG.format(status=bom.status))

    # A BOM revision label is used once per part (migrations 144 and 147). Probed under the part
    # lock and before the first setattr, so a clash is a clean 409 rather than an IntegrityError at
    # the flush -- deleted rows count, because both unique keys count them. One probe and one text
    # with the copy verbs (``bom_revision_service.assert_bom_label_free``), comparing the
    # normalized label against ``upper(trim(revision))``, the expression migration 147 indexes.
    clash_detail: Optional[str] = None
    if rename_part is not None:
        bom_revision_service.assert_bom_label_free(
            db, rename_part, update_data["revision"], company_id, exclude_bom_id=bom.id
        )
        # Built now, not after the rollback below, which would expire ``rename_part``.
        clash_detail = bom_revision_service.bom_label_taken_detail(rename_part.part_number, update_data["revision"])

    # Named as the document was BEFORE the edit, so the identifier matches what an auditor
    # searching the chain for the prior state would look for; the new revision is in
    # ``new_values``.
    identifier = bom_identifier(_tenant_part_number(db, bom.part_id, company_id), bom.revision)
    old_values = _audit_values(bom, changed_fields)

    for field, value in update_data.items():
        setattr(bom, field, value)

    if changed_fields:
        # BEFORE the terminal commit -- see ``add_bom_item`` for why that ordering is
        # load-bearing. A label a racing writer stored past the probe (or a door that skipped
        # the lock) is refused by a unique key here: 409 with the probe's own text, nothing saved.
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            if clash_detail is not None and _is_bom_label_clash(exc):
                raise HTTPException(status_code=409, detail=clash_detail) from exc
            raise
        audit.log_update(
            "bom",
            bom.id,
            identifier,
            old_values=old_values,
            new_values=_audit_values(bom, changed_fields),
        )

    db.commit()
    db.refresh(bom)
    return get_bom(bom.id, db, current_user, company_id)


@router.post("/{bom_id}/release")
def release_bom(
    bom_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Release a BOM for production use.

    This is the APPROVAL of a controlled document and it is the ONLY door to
    ``status == "released"``. It was unaudited: a BOM went from draft to approved-for-
    production with nothing on the chain saying who approved it or when the state changed
    (``approved_by`` on the row is the current state, not a record of the transition).

    **409** when any line's component part is deleted, inactive or not in this company: the
    detail names the lines (at most ten). Replace or remove them, or reactivate the part, and
    retry; there is no override.
    """
    # The BOM row FOR UPDATE (PR 12a): a rename holds the same row lock (part, then BOM), so a
    # rename judged against a draft can no longer land on a BOM released a moment later, nor a
    # release approve a label renamed under it. Release takes no part lock, so no new ordering.
    bom = (
        db.query(BOM)
        .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .with_for_update()
        .populate_existing()
        .first()
    )
    if not bom:
        raise HTTPException(status_code=404, detail="BOM not found")

    if bom.status == "released":
        raise HTTPException(status_code=400, detail="BOM is already released")

    # Only a DRAFT can be released. Previously anything that was not already ``released``
    # fell through -- including the junk statuses the old unvalidated ``BOMUpdate.status``
    # could write, and a terminal ``obsolete``.
    if bom.status != "draft":
        raise HTTPException(status_code=400, detail=f"Only a draft BOM can be released (this BOM is '{bom.status}').")

    if not bom.items:
        raise HTTPException(status_code=400, detail="Cannot release BOM with no items")

    # PR 12b: a line whose component is deleted, inactive or not in this company refuses the
    # approval 409, naming the lines, before any stamp. No override (owner decision Q6).
    bom_revision_service.assert_no_dead_component_lines(
        db, bom, company_id, lead=f"BOM rev {bom.revision} cannot be released"
    )

    # Read off the row rather than written as a literal -- but the draft-only guard above
    # pins it, so on this verb it is ALWAYS "draft". It is read anyway so the row and the
    # chain cannot disagree if that guard is ever widened, which is exactly what happened to
    # ``unrelease_bom``: the identical expression there IS general (it withdraws any
    # non-draft status back to draft, and the chain has to say which one it was).
    # ``routing.release_routing`` writes the literal; that is the shape not worth copying
    # onto a chain that is supposed to be evidence.
    previous_status = bom.status
    identifier = bom_identifier(_tenant_part_number(db, bom.part_id, company_id), bom.revision)

    bom.status = "released"
    bom.approved_by = current_user.id
    bom.approved_at = datetime.utcnow()
    bom.effective_date = datetime.utcnow()

    # BEFORE the terminal commit -- see ``add_bom_item``.
    audit.log_status_change(
        "bom",
        bom.id,
        identifier,
        old_status=previous_status,
        new_status="released",
        extra_data={"approved_by": current_user.id, "line_count": len(bom.items)},
    )

    db.commit()
    return {"message": "BOM released", "bom_id": bom.id}


@router.post("/{bom_id}/activate", response_model=BOMActivateResponse)
def activate_bom(
    bom_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Make this BOM revision the one its part builds from (D18).

    **Required roles**: Admin or Manager (the release roles); never an API token, a station token
    or a badge-only session (403). The BOM must be **released** and not already active (409). In
    one transaction the part's previous active BOM is made inactive (it stays released) and this
    one active, with a required audit row for each.

    Parts armed for automatic backflush whose demand this BOM states (the part itself, or an armed
    assembly above it) are re-checked against the new structure; any blocking readiness diagnostic
    refuses the activation **409**, naming it, and nothing changes.

    Work orders already created keep the BOM they were built from; activation never changes an
    in-flight job. Open re-confirmation items on the change log do not block activation.
    **503**: an audit row could not be saved; nothing was changed.
    """
    try:
        with required_audit(db, bom_revision_service.ACTIVATE_AUDIT_DETAIL):
            result = bom_revision_service.activate_bom(db, bom_id, current_user, company_id=company_id, audit=audit)
            db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        if not _is_active_bom_clash(exc):
            raise
        raise HTTPException(status_code=409, detail=bom_revision_service.ACTIVATION_RACE_DETAIL) from exc
    return result


@router.post("/{bom_id}/unrelease")
def unrelease_bom(
    bom_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Unrelease a BOM to allow editing.

    This is the WITHDRAWAL of an approved controlled document, and it DESTROYS the approval
    evidence on the row -- it NULLs ``approved_by`` / ``approved_at`` (and now
    ``effective_date``, which a draft has no business carrying: leaving it is the same
    defect class as leaving a stale approver). It wrote nothing anywhere, so the fact that a
    named approval had ever existed was simply gone. The pre-image goes on the chain in
    ``extra_data`` BEFORE the clear.

    **No free-text reason is required**, deliberately, against the NCR-void / receipt-void /
    vendor-delete precedent. Those are irreversible compensating actions whose "why" is
    unrecoverable from state. This is reversible, it is the routine FIRST STEP of the only
    revision workflow BOMs have (``unrelease -> edit -> bump revision -> release``), and its
    "why" is fully reconstructible from the chain: this row (who withdrew, when, what
    approval was cleared) -> the ``bom_line`` rows written while it was open (what changed)
    -> the re-release row (who re-approved). Forcing a reason on the everyday editing
    gesture yields ``"edit"`` and degrades the record.

    **This is also THE de-corruption door, and that is why it refuses only ``draft``
    rather than requiring ``released``.** A BOM's status column has exactly two legal values
    now, but the unvalidated ``BOMUpdate.status`` that was just deleted could write any
    string, so rows holding junk ("RELEASED", "obsolete", garbage) may exist. Every other
    verb refuses those -- ``release_bom`` wants a draft, ``update_bom`` and the three line
    verbs want a draft, ``delete_bom`` wants a draft -- and ``BOM.part_id`` is UNIQUE, so
    the part could never get a working BOM again: the document would be permanently
    unmanageable, readable and useless. Withdrawing anything that is not already a draft
    BACK to draft is both the correct semantic ("this is not a draft; withdraw it") and the
    one escape hatch, and it is a safe widening because nothing downstream treats a junk
    status as approved -- every consumer tests ``status == "released"`` exactly. The
    transition is audited with the ACTUAL prior status, so a normalisation is visible on the
    chain as exactly what it was.
    """
    try:
        bom = (
            db.query(BOM)
            .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
            .first()
        )
        if not bom:
            raise HTTPException(status_code=404, detail="BOM not found")
        if bom.status == "draft":
            # Message unchanged: for the only status a supported verb can produce besides
            # ``released``, "BOM is not released" is exactly what happened.
            raise HTTPException(status_code=400, detail="BOM is not released")

        previous_status = bom.status

        # BEFORE the clear, and before the terminal commit -- the whole point of this row is
        # the approval pre-image, which does not exist anywhere else once the columns are
        # NULLed.
        audit.log_status_change(
            "bom",
            bom.id,
            bom_identifier(_tenant_part_number(db, bom.part_id, company_id), bom.revision),
            old_status=previous_status,
            new_status="draft",
            extra_data={
                "cleared_approved_by": bom.approved_by,
                "cleared_approved_at": to_utc_iso(bom.approved_at),
                "cleared_effective_date": to_utc_iso(bom.effective_date),
            },
        )

        bom.status = "draft"
        bom.approved_by = None
        bom.approved_at = None
        bom.effective_date = None
        db.commit()
        return {"message": "BOM unreleased", "bom_id": bom.id}
    except HTTPException:
        raise
    except Exception:
        db.rollback()
        logger.exception("Error unreleasing BOM %s", bom_id)
        raise HTTPException(status_code=500, detail="Error unreleasing BOM")


@router.delete("/{bom_id}")
def delete_bom(
    bom_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    r"""Delete a BOM (only draft BOMs can be deleted). The delete is SOFT, and audited.

    ``BOM`` carries ``SoftDeleteMixin``, so the previous ``db.delete(bom)`` was a straight
    invariant-3 violation: it physically destroyed a controlled document's header and, with
    a bulk ``db.query(BOMItem)...delete()``, every one of its lines, leaving no record that
    any of it had ever existed.

    **The lines are KEPT, physically intact.** ``BOMItem`` carries only ``TenantMixin``, so
    a physical delete of them WOULD be legitimate under invariant 3 -- but it is wrong here
    for two independent reasons. (1) The header is a tombstone, not a grave: the lines are
    the document's content, and ``POST /bom/{bom_id}/restore`` can only mean something if
    they survive. Wiping them would make "restore" bring back an empty BOM, which is a
    worse outcome than the bug being fixed. (2) Invariant 5 -- preserve historical records.

    **Nothing reads them while the header is deleted.** That claim is what makes retention
    safe, so it is enumerated rather than asserted. Re-verify it with
    ``grep -rn 'query(BOMItem)\|select(BOMItem)\|join(BOMItem' app/``; every hit is one of:

    * reaches the lines through a ``BOM`` header that filters ``is_deleted == False``
      (``bom.py`` throughout, ``work_orders.py`` x2, ``setup.py`` x3, ``parts.py``,
      ``routing.py``, ``completion_inventory_service.py`` x2, and ``mrp_service.py`` via
      the ``BOM.items`` relationship) -- these are the safe majority; or
    * is one of the TWO deliberate exceptions: the "is this part referenced anywhere"
      probes behind ``hard_delete`` in ``parts.py`` (``DELETE /parts/{id}?hard_delete``)
      and ``materials.py`` (``DELETE /materials/{id}?hard_delete``). They query
      ``BOMItem.component_part_id`` with NO header join, and they must not filter one: a
      retained line still holds a real foreign key to the part, so hard-deleting it would
      fail or orphan the line.

    ``prediction_service._calculate_wo_demand`` used to be an unlisted THIRD direct reader
    (``query(BOMItem).filter(component_part_id == part_id)`` -- no join, no ``company_id``,
    no ``is_deleted``). It now reaches through the header like everything else. Anything
    added to this list that is NOT a hard-delete probe should be presumed a defect.

    So there are no per-line DELETE audit rows -- writing them for rows that still exist
    would be a false record. The count of retained lines goes on the header's DELETE row
    instead.
    """
    bom = (
        db.query(BOM)
        .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if not bom:
        raise HTTPException(status_code=404, detail="BOM not found")

    if bom.status != "draft":
        raise HTTPException(status_code=400, detail="Only draft BOMs can be deleted")

    # log_delete serializes the model synchronously, so passing the live attached instance
    # captures the header's full pre-image. Logged BEFORE the terminal commit.
    audit.log_delete(
        "bom",
        bom.id,
        bom_identifier(_tenant_part_number(db, bom.part_id, company_id), bom.revision),
        old_values=bom,
        soft_delete=True,
        # ``previous_is_active`` is recorded because the clear below is unconditional and
        # ``restore_bom`` reinstates ``is_active = True`` unconditionally too. For every row
        # a supported verb can produce that round-trips exactly (this verb and ``restore_bom``
        # are the only two writers of the flag in the backend), but if a legacy or
        # hand-edited inactive row ever exists the chain says what the flag was. It is
        # EVIDENCE only -- ``restore_bom`` deliberately does not read it back to decide what
        # to reinstate; see its docstring for why.
        extra_data={"retained_line_count": len(bom.items), "previous_is_active": bool(bom.is_active)},
    )

    bom.soft_delete(current_user.id)
    # ``is_active`` is what the ten-odd "the active BOM for this part" lookups across the
    # backend key on; clearing it alongside the tombstone means a reader that predates the
    # ``is_deleted`` predicate still cannot resolve this row.
    bom.is_active = False

    db.commit()
    return {"message": "BOM deleted", "can_restore": True}


@router.post("/{bom_id}/restore", summary="Restore a soft-deleted BOM")
def restore_bom(
    bom_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Restore a soft-deleted BOM.

    **Required roles**: Admin or Manager (the same tier that can delete one).

    This endpoint is not optional garnish on the soft-delete conversion, it is a
    PREREQUISITE for it. ``POST /bom/`` and the importers refuse ANY existing BOM row of the
    part, deleted ones included, so a soft-deleted BOM occupies its part's slot: without a
    restore verb, deleting a BOM would mean that part can never have a BOM again. Mirrors
    ``parts.restore_part``, which ``_reject_existing_bom`` and ``create_bom`` already point
    callers at by name.

    The BOM comes back as a DRAFT -- only drafts can be deleted, so that is the state it left
    in, and no approval is resurrected.

    ``is_active`` comes back TRUE -- the exact inverse of ``delete_bom`` clearing it -- UNLESS
    another BOM of the part is active (a part holds one BOM per revision since migration 144),
    in which case it comes back INACTIVE: a restore returns the record, never the permission to
    build from it (invariant 3's restrictive-restore rule), and ``uq_boms_company_part_active``
    allows one active row per part. Making it the active revision is a separate, deliberate
    verb. While the creation doors still refuse a second BOM row per part, the inactive branch
    is unreachable through the API and the round trip is exact.

    **It deliberately does NOT read ``previous_is_active`` back off the DELETE audit row**,
    even though ``delete_bom`` records it. Two reasons, and the first is the general one:
    the audit chain is a RECORD, not a source of truth. Driving a business decision off it
    inverts that -- this verb's behaviour would then depend on the ``extra_data`` shape of a
    row nothing enforces a schema on, and on that row still being resolvable (aged segments
    are archived to cold storage, and a partition drop is a documented DBA option; see
    ``docs/AUDIT_LOG_RETENTION_RUNBOOK.md``), so the same BOM could restore differently
    depending on how old it is. Second, there is nothing to read: the value is TRUE for every
    row a supported verb can produce, and the one case where TRUE would be wrong (another
    revision active) is decided from the live rows above. ``previous_is_active`` stays on the delete row
    as EVIDENCE for a legacy or hand-edited row, which is the right job for an audit row.

    If BOM deactivation ever becomes a real verb ("obsolete this BOM without deleting it"),
    the prior value belongs on the ``boms`` row itself -- a column, set by that verb and
    consulted here -- not in the chain. Adding that column now, for a state nothing can
    reach, would be a migration over live multi-tenant data buying nothing.
    """
    bom = db.query(BOM).filter(BOM.id == bom_id, BOM.company_id == company_id).first()
    if not bom:
        raise HTTPException(status_code=404, detail="BOM not found")

    if not bom.is_deleted:
        raise HTTPException(status_code=400, detail="BOM is not deleted")

    # Another BOM of the part already active (once a part holds a BOM per revision, migration
    # 144) -> the restored one comes back INACTIVE: a restore returns the RECORD, not the
    # permission to build from it (invariant 3's restrictive-restore rule), and the partial
    # unique ``uq_boms_company_part_active`` would refuse a second active row anyway. Making it
    # the active revision is a separate, deliberate verb. Every predicate is this company's.
    other_active = (
        db.query(BOM.id)
        .filter(
            BOM.company_id == company_id,
            BOM.part_id == bom.part_id,
            BOM.id != bom.id,
            BOM.is_active == True,  # noqa: E712
        )
        .first()
    )
    restore_active = other_active is None

    bom.restore()
    bom.is_active = restore_active

    # BEFORE the terminal commit. ``action="restore"`` is the same verb ``restore_part``
    # uses, and log_update's empty-diff self-suppression does not apply to it.
    audit.log_update(
        "bom",
        bom.id,
        bom_identifier(_tenant_part_number(db, bom.part_id, company_id), bom.revision),
        old_values={"is_deleted": True, "is_active": False},
        new_values={"is_deleted": False, "is_active": restore_active},
        action="restore",
    )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if not _is_active_bom_clash(exc):
            # Some other constraint (the audit row's own insert, say): rolled back together with
            # the restore, but not misreported as an activation race.
            raise
        # A concurrent verb activated another BOM of this part between the probe and the commit.
        raise HTTPException(
            status_code=409,
            detail="Another BOM of this part was activated while restoring this one. Reload and retry.",
        )
    # The success body stays exactly the pre-144 shape; ``is_active`` appears only on the
    # (7a-unreachable) inactive branch, which is the one a caller needs told.
    response = {"message": "BOM restored", "bom_id": bom.id}
    if not restore_active:
        response["message"] = "BOM restored as inactive — another BOM of this part is active"
        response["is_active"] = False
    return response


# SQLite names the columns, never the index; ``uq_boms_company_part_revision`` adds
# ``boms.revision`` to the list, so the two keys stay distinguishable.
_ACTIVE_BOM_CLASH_SQLITE = "UNIQUE constraint failed: boms.company_id, boms.part_id"


def _is_active_bom_clash(exc: IntegrityError) -> bool:
    """True only when ``exc`` is the partial unique ``uq_boms_company_part_active`` refusing.

    Postgres reports the constraint name on ``orig.diag``; SQLite (the test engine) reports
    the column list. Anything else is not the activation race and must not be answered as one.
    """
    orig = getattr(exc, "orig", None)
    name = getattr(getattr(orig, "diag", None), "constraint_name", None)
    if name:
        return bool(name == "uq_boms_company_part_active")
    text = str(orig if orig is not None else exc).strip()
    return "uq_boms_company_part_active" in text or text == _ACTIVE_BOM_CLASH_SQLITE


# SQLite reports the raw label key by its columns and an expression index by name; Postgres
# names either on ``orig.diag``.
_BOM_LABEL_KEYS = frozenset({UNIQUE_BOM_REVISION, UNIQUE_BOM_REVISION_NORMALIZED})
_BOM_LABEL_CLASH_SQLITE = "UNIQUE constraint failed: boms.company_id, boms.part_id, boms.revision"


def _is_bom_label_clash(exc: IntegrityError) -> bool:
    """True only when ``exc`` is a BOM label key refusing: the raw ``uq_boms_company_part_revision``
    or migration 147's normalized ``uq_boms_company_part_revision_norm``. The twin of
    :func:`_is_active_bom_clash`; the active-BOM index is not a label clash and is never answered as one.
    """
    orig = getattr(exc, "orig", None)
    name = getattr(getattr(orig, "diag", None), "constraint_name", None)
    if name:
        return bool(name in _BOM_LABEL_KEYS)
    text = str(orig if orig is not None else exc).strip()
    return text == _BOM_LABEL_CLASH_SQLITE or any(key in text for key in _BOM_LABEL_KEYS)


# BOM Item operations
@router.post("/{bom_id}/items/bulk-tag", response_model=BomBulkTagResponse)
def bulk_tag_bom_items(
    bom_id: int,
    payload: BomBulkTagRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Apply, replace, or remove tags on selected draft BOM lines. One audit row per changed line."""
    bom = (
        db.query(BOM)
        .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if not bom:
        raise HTTPException(status_code=404, detail="BOM not found")
    _assert_bom_lines_editable(bom)

    try:
        normalize_tags(payload.tags)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    items = (
        db.query(BOMItem)
        .filter(
            BOMItem.bom_id == bom.id,
            BOMItem.company_id == company_id,
            BOMItem.id.in_(payload.item_ids),
        )
        .all()
    )
    found = {item.id for item in items}
    missing = [item_id for item_id in payload.item_ids if item_id not in found]
    if missing:
        raise HTTPException(status_code=404, detail="One or more BOM lines were not found on this BOM")

    results = []
    updated_count = 0
    for item in items:
        try:
            next_tags = apply_tag_mode(item.tags, payload.tags, payload.mode)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if next_tags == item.tags:
            results.append(BomBulkTagItemResult(item_id=item.id, tags=item.tags))
            continue
        old_tags = item.tags
        item.tags = next_tags
        audit.log_update(
            "bom_line",
            item.id,
            f"BOM {bom.id} line {item.item_number}",
            old_values={"tags": old_tags},
            new_values={"tags": next_tags},
            extra_data={"source": "bom_bulk_tag", "mode": payload.mode, "bom_id": bom.id},
        )
        updated_count += 1
        results.append(BomBulkTagItemResult(item_id=item.id, tags=next_tags))

    db.commit()
    return BomBulkTagResponse(bom_id=bom.id, updated_count=updated_count, items=results)


@router.post("/{bom_id}/items", response_model=BOMItemResponse)
def add_bom_item(
    bom_id: int,
    item_in: BOMItemCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Add an item to a BOM.

    Audited as ``bom_line`` (CREATE). BOM-line writes carried NO audit row of any kind
    before this -- an AS9100D records gap on the controlled document the shop builds parts
    from, and the stated reason the UoM-mismatch worklist shipped read-only.

    **404** for a missing or deleted component part; **409** for an inactive one.
    """
    try:
        bom = (
            db.query(BOM)
            .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
            .first()
        )
        if not bom:
            raise HTTPException(status_code=404, detail="BOM not found")

        # Parent 404 FIRST, then the status gate: a foreign ``bom_id`` must not be
        # distinguishable from a released one by the shape of the refusal.
        _assert_bom_lines_editable(bom)

        # Validate component exists IN THIS COMPANY (invariant #1) -- see the matching
        # scoping in ``create_bom``. A 404 rather than a 403 so a foreign id cannot be probed.
        component = db.query(Part).filter(Part.id == item_in.component_part_id, Part.company_id == company_id).first()
        # PR 12b: a deleted component resolves like an absent one (404); an inactive one is 409.
        if not component or component.is_deleted:
            raise HTTPException(status_code=404, detail="Component part not found")
        _assert_component_selectable(component)

        # Same rule for the OPTIONAL work center (invariant #1) -- BOM-line write path 4 of 4.
        _assert_work_center_owned(db, item_in.work_center_id, company_id)

        # Check for circular reference
        if item_in.component_part_id == bom.part_id:
            raise HTTPException(status_code=400, detail="BOM cannot contain itself")

        # Check for deeper circular references
        if would_create_circular_reference(db, bom.part_id, item_in.component_part_id, company_id):
            raise HTTPException(
                status_code=400, detail="Adding this component would create a circular reference in the BOM structure"
            )

        # Inherit customer_name from parent assembly if component doesn't have one.
        # Tenant-scoped for the same reason: this line WRITES onto ``component``, so an
        # unscoped pair here was a cross-tenant write, not just a read.
        parent_part = db.query(Part).filter(Part.id == bom.part_id, Part.company_id == company_id).first()
        if parent_part and parent_part.customer_name and not component.customer_name:
            component.customer_name = parent_part.customer_name

        # Get item data and ensure enum values are lowercase for PostgreSQL
        item_data = item_in.model_dump()

        # Convert item_type to lowercase string
        if 'item_type' in item_data and item_data['item_type']:
            val = item_data['item_type']
            if hasattr(val, 'value'):
                item_data['item_type'] = val.value.lower()
            elif isinstance(val, str):
                item_data['item_type'] = val.lower()

        # Convert line_type to lowercase string
        if 'line_type' in item_data and item_data['line_type']:
            val = item_data['line_type']
            if hasattr(val, 'value'):
                item_data['line_type'] = val.value.lower()
            elif isinstance(val, str):
                item_data['line_type'] = val.lower()

        # BOM-LINE WRITE PATH 4 of 4 (single add — the one the BOM page and the part BOM
        # tab actually use; NEITHER of them sends a unit at all). An unstated unit inherits
        # the component part's rather than the literal "each" the schema used to supply.
        item_data['unit_of_measure'] = _resolve_line_uom(item_data.get('unit_of_measure'), component)

        # Sourcing + splice group (migration 139) -- the shared rule set, before the insert.
        item_data['sourcing'] = resolve_line_sourcing(item_data.get('sourcing'), component)
        item_data['splice_group'] = normalize_splice_group(item_data.get('splice_group'))
        validate_new_line(
            sourcing=item_data['sourcing'],
            item_type=item_data.get('item_type'),
            splice_group=item_data['splice_group'],
            find_number=item_data.get('find_number'),
            component=component,
        )
        # Release marks (migration 149). An omitted pair stores NULL. The server
        # does not turn a buy or hardware line into skip.
        item_data['release_mode'], item_data['release_group'] = resolve_release_pair(
            item_data.get('release_mode'), item_data.get('release_group')
        )
        try:
            item_data['tags'] = normalize_tags(item_data.get('tags'))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        item = BOMItem(bom_id=bom_id, company_id=company_id, **item_data)
        db.add(item)
        db.flush()  # assigns item.id for the audit row below

        # An INACTIVE BOM (a PR 7b customer-revision draft) is exploded by nothing until it is
        # activated, and activation re-checks every armed part itself -- no warning for it here.
        armed = armed_parts_affected_by_bom(db, bom, company_id=company_id) if bom.is_active else []
        warning = backflush_armed_edit_warning(armed, item_number=item.item_number)

        # Logged BEFORE the terminal commit so the CREATE row commits atomically with the
        # line. AuditService.log() only FLUSHES, and the request session never commits on
        # teardown -- an audit call placed after db.commit() opens a fresh transaction that
        # get_db teardown rolls back, silently discarding the row. Same rule and same
        # comment as routing.py's add_operation.
        audit.log_create(
            "bom_line",
            item.id,
            bom_line_identifier(
                parent_part.part_number if parent_part else None, item.item_number, component.part_number
            ),
            new_values=item,
            extra_data=_armed_extra_data(armed),
        )

        db.commit()
        db.refresh(item)

        # Build response manually to avoid joinedload issues. Single-item path, so the
        # probing helper is the right one -- one component, one probe.
        component_info = get_component_part_info(component, db, company_id) if component else None

        return BOMItemResponse(
            id=item.id,
            bom_id=item.bom_id,
            component_part_id=item.component_part_id,
            item_number=item.item_number,
            quantity=item.quantity,
            item_type=item.item_type,
            line_type=item.line_type,
            unit_of_measure=item.unit_of_measure or "each",
            reference_designator=item.reference_designator,
            find_number=item.find_number,
            notes=item.notes,
            torque_spec=item.torque_spec,
            installation_notes=item.installation_notes,
            work_center_id=item.work_center_id,
            operation_sequence=item.operation_sequence or 10,
            scrap_factor=item.scrap_factor or 0.0,
            lead_time_offset=item.lead_time_offset or 0,
            is_optional=item.is_optional or False,
            is_alternate=item.is_alternate or False,
            alternate_group=item.alternate_group,
            sourcing=item.sourcing or BOMSourcing.IN_HOUSE.value,
            splice_group=item.splice_group,
            release_mode=item.release_mode,
            release_group=item.release_group,
            tags=item.tags,
            component_part=component_info,
            backflush_armed_warning=warning,
            created_at=item.created_at,
            updated_at=item.updated_at,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error adding BOM item to BOM %s", bom_id)
        raise HTTPException(status_code=500, detail="Error adding BOM item")


def _apply_sourcing_update(item: BOMItem, update_data: Dict[str, Any], component: Optional[Part]) -> None:
    """Normalize and validate the sourcing / splice-group half of a line update, in place.

    Raises before the caller's first ``setattr``. A rule is checked only when the update
    CHANGES a field it reads, so restating an existing line -- the BOM item editor sends its
    whole form, and every pre-139 line reads ``in_house`` even when its component has since
    been flagged customer-supplied -- never starts refusing an unrelated edit. No existing row
    is rewritten.
    """
    if "sourcing" in update_data:
        stated = normalize_sourcing(update_data["sourcing"])
        if stated is None:
            raise HTTPException(
                status_code=422,
                detail="sourcing cannot be cleared; use one of customer_supplied, in_house, outsourced.",
            )
        update_data["sourcing"] = stated
    if "splice_group" in update_data:
        update_data["splice_group"] = normalize_splice_group(update_data["splice_group"])

    def _changed(field: str) -> bool:
        if field not in update_data:
            return False
        new = update_data[field]
        old = getattr(item, field)
        return getattr(new, "value", new) != getattr(old, "value", old)

    sourcing = update_data.get("sourcing", item.sourcing) or BOMSourcing.IN_HOUSE.value
    item_type = update_data.get("item_type", item.item_type)
    if _changed("sourcing"):
        assert_customer_supplied_consistent(sourcing, component, component_part_id=item.component_part_id)
    if _changed("sourcing") or _changed("item_type"):
        assert_outsourced_is_buy(sourcing, item_type, component, component_part_id=item.component_part_id)
    if _changed("splice_group") or _changed("find_number"):
        assert_splice_group_matches(
            update_data.get("splice_group", item.splice_group),
            update_data.get("find_number", item.find_number),
            component,
            component_part_id=item.component_part_id,
        )


@router.put("/items/{item_id}", response_model=BOMItemResponse)
def update_bom_item(
    item_id: int,
    item_in: BOMItemUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Update a BOM item.

    A request that does not mention ``unit_of_measure`` leaves it alone (``exclude_unset``)
    — this endpoint is NOT a backfill, and existing lines keep what they have. A request
    that CLEARS it (explicit ``null`` / blank) is treated as "no stated unit" and resolves
    to the component part's, the same rule the four create paths use, rather than writing a
    NULL nobody asked for.

    Audited as ``bom_line`` (UPDATE). ``log_update`` self-suppresses on an empty diff, so an
    idempotent PUT that restates the current values writes no row -- the same behaviour
    ``update_work_center`` relies on.
    """
    item = (
        db.query(BOMItem)
        .join(BOM)
        .filter(BOMItem.id == item_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="BOM item not found")

    bom = (
        db.query(BOM)
        .filter(BOM.id == item.bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if not bom:  # pragma: no cover - the join above already proved it
        raise HTTPException(status_code=404, detail="BOM item not found")

    # The scoped join above IS the tenant proof, so the parent status gate comes next --
    # still before the first setattr.
    _assert_bom_lines_editable(bom)

    # Hoisted out of the UoM branch below: the identifier, the UoM resolution and the
    # cross-tenant guard all need the TENANT-SCOPED component, and one indexed read serves
    # all three. Never ``item.component_part`` -- that relationship carries no company_id.
    component = db.query(Part).filter(Part.id == item.component_part_id, Part.company_id == company_id).first()

    update_data = item_in.model_dump(exclude_unset=True)

    # Same ownership check the two create paths make: ``work_center_id`` is settable here
    # too, so without this the update path reopens the hole they close.
    _assert_work_center_owned(db, update_data.get("work_center_id"), company_id)

    if "unit_of_measure" in update_data:
        # Defense-in-depth (invariant #1): resolve a cleared UoM through the same
        # TENANT-SCOPED Part lookup the other three UoM-resolution sites use — never
        # the unscoped ``component_part`` relationship, which on a mis-parented line
        # would read (and store) a FOREIGN part's stocking unit.
        stated = update_data["unit_of_measure"]
        if component is None and not (stated is not None and str(stated).strip()):
            # Cleared value + unresolvable (foreign/missing) component: NO inheritance.
            # Keep the line's existing value rather than manufacturing one from nothing.
            update_data.pop("unit_of_measure")
        else:
            update_data["unit_of_measure"] = _resolve_line_uom(stated, component)

    _apply_sourcing_update(item, update_data, component)
    # Release marks (migration 149). A request that does not mention them leaves the
    # stored pair alone, so saving an old unset line does not invent a mode.
    apply_release_update(item, update_data)
    if "tags" in update_data:
        try:
            update_data["tags"] = normalize_tags(update_data.get("tags"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Full-row snapshot BEFORE the setattr loop, so the diff is column-true rather than
    # whatever the request happened to name (mirrors ``update_work_center``).
    old_values = {c.key: getattr(item, c.key) for c in item.__table__.columns}

    for field, value in update_data.items():
        setattr(item, field, value)

    # Inactive BOM: nothing explodes it until activation, which re-checks armed parts itself.
    armed = armed_parts_affected_by_bom(db, bom, company_id=company_id) if bom.is_active else []
    warning = backflush_armed_edit_warning(armed, item_number=item.item_number)

    # BEFORE the terminal commit -- see add_bom_item for why that ordering is load-bearing.
    db.flush()
    audit.log_update(
        "bom_line",
        item.id,
        bom_line_identifier(
            _tenant_part_number(db, bom.part_id, company_id),
            item.item_number,
            component.part_number if component else None,
        ),
        old_values=old_values,
        new_values=item,
        extra_data=_armed_extra_data(armed),
    )

    db.commit()
    db.refresh(item)
    return build_bom_item_response(item, db, company_id=company_id, backflush_armed_warning=warning)


@router.delete("/items/{item_id}")
def delete_bom_item(
    item_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Delete a BOM item. The delete is PHYSICAL, and audited.

    ``BOMItem`` has no ``SoftDeleteMixin`` (only ``TenantMixin``), so there is no tombstone
    to write and the row really goes. Adding the mixin is a schema change -- an Alembic
    revision plus an ``is_deleted == False`` predicate at all eleven ``query(BOMItem)``
    sites across eight modules, any one of which, if missed, silently changes what the
    backflush explodes. That is deliberately NOT bundled into a compliance/security fix;
    the record is instead made complete the way ``routing.py``'s ``delete_operation``
    (same shape: a child line row of a controlled document, no mixin) already does it --
    ``log_delete(..., soft_delete=False)`` with the full pre-image, logged while the
    instance is still attached and BEFORE the delete.
    """
    item = (
        db.query(BOMItem)
        .join(BOM)
        .filter(BOMItem.id == item_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="BOM item not found")

    bom = (
        db.query(BOM)
        .filter(BOM.id == item.bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if not bom:  # pragma: no cover - the join above already proved it
        raise HTTPException(status_code=404, detail="BOM item not found")

    # Parent status gate, before the delete is staged.
    _assert_bom_lines_editable(bom)

    # Inactive BOM: nothing explodes it until activation, which re-checks armed parts itself.
    armed = armed_parts_affected_by_bom(db, bom, company_id=company_id) if bom.is_active else []
    warning = backflush_armed_edit_warning(armed, item_number=item.item_number)

    # log_delete serializes the model synchronously, so passing the live attached instance
    # captures its full old state. After db.delete() it is unusable.
    audit.log_delete(
        "bom_line",
        item.id,
        bom_line_identifier(
            _tenant_part_number(db, bom.part_id, company_id),
            item.item_number,
            _tenant_part_number(db, item.component_part_id, company_id),
        ),
        old_values=item,
        soft_delete=False,
        extra_data=_armed_extra_data(armed),
    )

    db.delete(item)
    db.commit()
    return {"message": "BOM item deleted", "backflush_armed_warning": warning}


# Multi-level BOM operations
def would_create_circular_reference(
    db: Session, parent_part_id: int, component_part_id: int, company_id: int, visited: Optional[Set[int]] = None
) -> bool:
    """Check if adding component would create a circular reference.

    Tenant-scoped (invariant #1): every BOM lookup in the walk carries ``company_id`` so the
    recursion can never traverse into — or leak the structure of — another company's BOMs.
    Soft-deleted BOMs are skipped (invariant 3): a structure the shop has deleted cannot
    close a loop, and refusing a legal line because of one would be a phantom refusal.
    """
    if visited is None:
        visited = set()

    if component_part_id in visited:
        return True

    if component_part_id == parent_part_id:
        return True

    visited.add(component_part_id)

    # Get the component's BOM (scoped to the active company)
    component_bom = (
        db.query(BOM)
        .filter(
            BOM.part_id == component_part_id,
            BOM.company_id == company_id,
            BOM.is_active == True,  # noqa: E712
            BOM.is_deleted == False,  # noqa: E712
        )
        .first()
    )

    if not component_bom:
        return False

    # Check each child
    for item in component_bom.items:
        if would_create_circular_reference(db, parent_part_id, item.component_part_id, company_id, visited.copy()):
            return True

    return False


def explode_bom_recursive(
    db: Session,
    bom_id: int,
    company_id: int,
    parent_qty: float = 1.0,
    level: int = 0,
    max_levels: int = 20,
    visited: Optional[Set[int]] = None,
) -> List[BOMItemWithChildren]:
    """Recursively explode a BOM to get all levels.

    Tenant-scoped (invariant #1): the top-level and every sub-BOM lookup filter on
    ``company_id`` so the recursive walk cannot cross a tenant boundary even through a
    corrupt/mis-parented row. Soft-deleted BOMs are not exploded (invariant 3), and every
    component is resolved through ``tenant_parts_by_id`` rather than the unscoped
    ``BOMItem.component_part`` relationship the explosion used to render.
    """
    if visited is None:
        visited = set()

    if level >= max_levels:
        return []

    bom = (
        db.query(BOM)
        .options(joinedload(BOM.items))
        .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )

    if not bom:
        return []

    # One scoped component read per BOM level, not one per line.
    components_by_id = tenant_parts_by_id(db, [i.component_part_id for i in bom.items], company_id)

    result = []
    for item in bom.items:
        if item.component_part_id in visited:
            continue  # Skip to prevent infinite loops

        # Handle NULL values defensively
        qty = item.quantity or 1.0
        scrap = item.scrap_factor if item.scrap_factor is not None else 0.0
        extended_qty = qty * parent_qty * (1 + scrap)

        # Check if component has its own BOM (scoped to the active company). This row is
        # what the recursion descends into AND, below, the component's ``has_bom`` flag --
        # the predicate is identical to ``parts_with_active_bom``'s, so the response builder
        # is handed the answer instead of re-running the same query per line.
        component_bom = (
            db.query(BOM)
            .filter(
                BOM.part_id == item.component_part_id,
                BOM.company_id == company_id,
                BOM.is_active == True,  # noqa: E712
                BOM.is_deleted == False,  # noqa: E712
            )
            .first()
        )

        children = []
        item_type = item.item_type or BOMItemType.MAKE
        if component_bom and item_type != BOMItemType.BUY:
            new_visited = visited.copy()
            new_visited.add(item.component_part_id)
            children = explode_bom_recursive(
                db, component_bom.id, company_id, extended_qty, level + 1, max_levels, new_visited
            )

        item_response = BOMItemWithChildren(
            id=item.id,
            bom_id=item.bom_id,
            component_part_id=item.component_part_id,
            item_number=item.item_number,
            quantity=qty,
            item_type=item_type,
            line_type=item.line_type if item.line_type else BOMLineType.COMPONENT,
            unit_of_measure=item.unit_of_measure or "each",
            reference_designator=item.reference_designator,
            find_number=item.find_number,
            notes=item.notes,
            torque_spec=item.torque_spec,
            installation_notes=item.installation_notes,
            work_center_id=item.work_center_id,
            operation_sequence=item.operation_sequence if item.operation_sequence is not None else 10,
            scrap_factor=scrap,
            lead_time_offset=item.lead_time_offset if item.lead_time_offset is not None else 0,
            is_optional=item.is_optional or False,
            is_alternate=item.is_alternate or False,
            alternate_group=item.alternate_group,
            sourcing=item.sourcing or BOMSourcing.IN_HOUSE.value,
            splice_group=item.splice_group,
            release_mode=item.release_mode,
            release_group=item.release_group,
            tags=item.tags,
            component_part=(
                component_part_info(components_by_id[item.component_part_id], has_bom=component_bom is not None)
                if item.component_part_id in components_by_id
                else None
            ),
            created_at=item.created_at,
            updated_at=item.updated_at,
            children=children,
            level=level,
            extended_quantity=extended_qty,
        )
        result.append(item_response)

    return result


def get_max_level(items: List[BOMItemWithChildren], current_max: int = 0) -> int:
    """Get the maximum nesting level in exploded BOM"""
    for item in items:
        current_max = max(current_max, item.level)
        if item.children:
            current_max = get_max_level(item.children, current_max)
    return current_max


@router.get("/{bom_id}/explode", response_model=BOMExploded)
def explode_bom(
    bom_id: int,
    max_levels: int = Query(default=10, ge=1, le=20, description="Maximum levels to explode"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Explode a BOM to show all levels (multi-level BOM)"""
    # Tenant-scoped (invariant #1): a foreign id gets a flat 404 — never confirm existence.
    bom = (
        db.query(BOM)
        .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if not bom:
        raise HTTPException(status_code=404, detail="BOM not found")

    # The parent part TENANT-SCOPED, never the unscoped ``BOM.part`` relationship this used
    # to ``joinedload`` — see ``tenant_parts_by_id``.
    parent_part = tenant_parts_by_id(db, [bom.part_id], company_id).get(bom.part_id)

    items = explode_bom_recursive(db, bom_id, company_id, 1.0, 0, max_levels)
    total_levels = get_max_level(items) + 1 if items else 0

    return BOMExploded(
        bom_id=bom.id,
        part_id=bom.part_id,
        part_number=parent_part.part_number if parent_part else "",
        part_name=parent_part.name if parent_part else "",
        revision=bom.revision,
        total_levels=total_levels,
        items=items,
    )


def flatten_bom_items(items: List[BOMItemWithChildren], flat_list: List[BOMFlatItem], parent_qty: float = 1.0):
    """Flatten nested BOM items into a single list"""
    for item in items:
        flat_item = BOMFlatItem(
            level=item.level,
            item_number=item.item_number,
            find_number=item.find_number,
            part_id=item.component_part_id,
            part_number=item.component_part.part_number if item.component_part else "",
            part_name=item.component_part.name if item.component_part else "",
            # component_part here is ComponentPartInfo (part_type: str) — enum-or-string safe
            part_type=(
                item.component_part.part_type.value
                if item.component_part and hasattr(item.component_part.part_type, "value")
                else (item.component_part.part_type if item.component_part else "")
            ),
            item_type=item.item_type,
            line_type=item.line_type if item.line_type else BOMLineType.COMPONENT,
            quantity_per=item.quantity,
            extended_quantity=item.extended_quantity,
            unit_of_measure=item.unit_of_measure,
            scrap_factor=item.scrap_factor,
            lead_time_offset=item.lead_time_offset,
            is_optional=item.is_optional,
            is_alternate=item.is_alternate,
            has_children=len(item.children) > 0,
            torque_spec=item.torque_spec,
            installation_notes=item.installation_notes,
            sourcing=item.sourcing,
            splice_group=item.splice_group,
            release_mode=item.release_mode,
            release_group=item.release_group,
        )
        flat_list.append(flat_item)

        if item.children:
            flatten_bom_items(item.children, flat_list, item.extended_quantity)


@router.get("/{bom_id}/flatten", response_model=BOMFlattened)
def flatten_bom(
    bom_id: int,
    max_levels: int = Query(default=10, ge=1, le=20),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get a flattened view of a multi-level BOM (for reports/MRP)"""
    # Tenant-scoped (invariant #1): a foreign id gets a flat 404 — never confirm existence.
    bom = (
        db.query(BOM)
        .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if not bom:
        raise HTTPException(status_code=404, detail="BOM not found")

    # The parent part TENANT-SCOPED — see ``tenant_parts_by_id``.
    parent_part = tenant_parts_by_id(db, [bom.part_id], company_id).get(bom.part_id)

    exploded = explode_bom_recursive(db, bom_id, company_id, 1.0, 0, max_levels)

    flat_items: List[BOMFlatItem] = []
    flatten_bom_items(exploded, flat_items)

    unique_parts = set(item.part_id for item in flat_items)

    return BOMFlattened(
        bom_id=bom.id,
        part_number=parent_part.part_number if parent_part else "",
        part_name=parent_part.name if parent_part else "",
        revision=bom.revision,
        total_items=len(flat_items),
        total_unique_parts=len(unique_parts),
        items=flat_items,
    )


@router.get("/{bom_id}/where-used")
def where_used(
    bom_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Find all parent assemblies that use this BOM's part"""
    # Tenant-scoped (invariant #1): a foreign id gets a flat 404 — never confirm existence.
    bom = (
        db.query(BOM)
        .filter(BOM.id == bom_id, BOM.company_id == company_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if not bom:
        raise HTTPException(status_code=404, detail="BOM not found")

    # Find all BOM items that reference this part — scoped to the active company's BOMs
    usages = (
        db.query(BOMItem)
        .join(BOM, BOMItem.bom_id == BOM.id)
        .options(joinedload(BOMItem.bom))
        .filter(
            BOMItem.component_part_id == bom.part_id,
            BOM.company_id == company_id,
            # A deleted parent assembly is not a "where used" (invariant 3) -- its lines are
            # retained by ``delete_bom`` on purpose, so without this they keep reporting a
            # usage the shop has deleted.
            BOM.is_deleted == False,  # noqa: E712
        )
        .all()
    )

    # Every part this response names — this BOM's own part and each parent assembly's —
    # resolved TENANT-SCOPED in one read, never off ``BOM.part``. That relationship carries
    # no ``company_id`` predicate, and this endpoint prints the part number and name of
    # every assembly it finds; on a mis-parented row it printed a foreign one.
    parent_part_ids = {usage.bom.part_id for usage in usages if usage.bom}
    parent_part_ids.add(bom.part_id)
    parts_by_id = tenant_parts_by_id(db, parent_part_ids, company_id)
    # One BOM per parent assembly (its active revision, else its newest), so a parent holding a
    # BOM per revision (migration 144) is listed once; each row names the revision it came from.
    listed_bom_ids = representative_bom_ids(usage.bom for usage in usages if usage.bom)

    result = []
    for usage in usages:
        if usage.bom_id not in listed_bom_ids:
            continue
        parent_part = parts_by_id.get(usage.bom.part_id) if usage.bom else None
        if parent_part:
            result.append(
                {
                    "parent_part_id": usage.bom.part_id,
                    "parent_part_number": parent_part.part_number,
                    "parent_part_name": parent_part.name,
                    "bom_id": usage.bom_id,
                    "bom_revision": usage.bom.revision,
                    "quantity_used": usage.quantity,
                    # item_type is a String(20) column — handle enum-or-string like get_bom does
                    "item_type": usage.item_type.value if hasattr(usage.item_type, "value") else usage.item_type,
                }
            )

    own_part = parts_by_id.get(bom.part_id)
    return {
        "part_id": bom.part_id,
        "part_number": own_part.part_number if own_part else None,
        "used_in": result,
    }
