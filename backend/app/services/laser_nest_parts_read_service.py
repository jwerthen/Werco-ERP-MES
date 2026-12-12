"""Reads over a laser nest's parts table (PR 6b): a part's Nests tab, the unmatched worklist, the
floor line and the change-log nest link.

Every function here is a PURE READ: no ledger row, no audit row, no event, no flush. Tenancy is
scoped on every table a query touches (``company_id`` on the nest-part row, the nest, the
operation, the work order, the ledger and every part / document / user lookup).

``laser_nest_parts`` is THE nest <-> part link (``models/laser_nest_part.py``); nothing here
derives a second one. The ledger (``laser_nest_part_records``) supplies history for nests whose
live row is gone.

Document visibility: the parts table is read FROM the nest's PDF, so a PDF the caller may not open
withholds what was copied out of it -- the raw reference text on the office reads, the whole parts
list on the floor (owner decision Q1, 2026-12-10).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from sqlalchemy import and_, func, not_, or_
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord, NestPartStatus
from app.models.laser_nest_revision import LaserNestRevision
from app.models.part import Part
from app.models.user import User
from app.models.work_order import WorkOrder, WorkOrderOperation
from app.schemas.laser_nest_part import (
    FloorNestPartLine,
    LaserNestPartResponse,
    NestPartCandidate,
    PartNestEntry,
    PartNestListResponse,
    UnmatchedNestPartListResponse,
    UnmatchedNestPartRow,
)
from app.services.document_access import visible_document_ids
from app.services.laser_nest_parts_matcher import candidate_dict, match_row, unit_bom_lines
from app.services.laser_nest_parts_table import NestPartRow

LINKED_STATUSES = (NestPartStatus.PROPOSED.value, NestPartStatus.CONFIRMED.value)
DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def _value(raw: Any) -> Any:
    return getattr(raw, "value", raw)


def qty_per_run(sheet_qty: Optional[int], runs: Optional[int]) -> Optional[int]:
    """``Sheet`` is pieces across all of a program's runs; per run only when it divides exactly."""
    if sheet_qty is None or not runs or runs <= 0 or sheet_qty % runs:
        return None
    return sheet_qty // runs


def _nest_label(nest: LaserNest) -> str:
    return nest.cnc_number or nest.nest_name or f"#{nest.id}"


def _live_nest_query(db: Session, company_id: int):
    """Live nests on live operations of live work orders, every table scoped to ``company_id``."""
    return (
        tenant_query(db, LaserNest, company_id)
        .join(WorkOrderOperation, WorkOrderOperation.id == LaserNest.work_order_operation_id)
        .join(WorkOrder, WorkOrder.id == WorkOrderOperation.work_order_id)
        .filter(
            LaserNest.is_deleted == False,  # noqa: E712
            WorkOrderOperation.company_id == company_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
    )


def _live_nest_ids(db: Session, company_id: int, nest_ids: Iterable[Optional[int]]) -> Set[int]:
    wanted = sorted({value for value in nest_ids if value is not None})
    if not wanted:
        return set()
    rows = _live_nest_query(db, company_id).filter(LaserNest.id.in_(wanted)).with_entities(LaserNest.id).all()
    return {row.id for row in rows}


def _part_numbers(db: Session, company_id: int, ids: Iterable[Optional[int]]) -> Dict[int, Tuple[str, str]]:
    """``id -> (part_number, name)``, soft-deleted parts included (these are historical labels)."""
    wanted = sorted({value for value in ids if value is not None})
    if not wanted:
        return {}
    rows = (
        tenant_query(db, Part, company_id)
        .filter(Part.id.in_(wanted))
        .with_entities(Part.id, Part.part_number, Part.name)
        .all()
    )
    return {row.id: (row.part_number, row.name) for row in rows}


def _user_names(db: Session, ids: Iterable[Optional[int]]) -> Dict[int, str]:
    """Display names by id. Only ever called with ids read from tenant-scoped rows."""
    wanted = sorted({value for value in ids if value is not None})
    if not wanted:
        return {}
    return {user.id: user.full_name for user in db.query(User).filter(User.id.in_(wanted)).all()}


def _visible_reference(reference: Optional[str], document_id: Optional[int], visible: Set[int]) -> Optional[str]:
    """The raw reference text, unless it was copied out of a PDF the caller may not open.

    Every parts row is read out of a PDF, so the source has to be established: no PDF on the nest
    (or on the ledger record) withholds the text too, fail-closed, rather than showing text copied
    out of a document nobody can now judge the caller's access to.
    """
    if document_id is None or document_id not in visible:
        return None
    return reference


# --------------------------------------------------------------------------- #
# GET /parts/{part_id}/nests
# --------------------------------------------------------------------------- #
def list_part_nests(
    db: Session,
    company_id: int,
    part_id: int,
    viewer: Optional[Any],
    *,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    same_as_part_ids: Optional[Sequence[int]] = None,
) -> PartNestListResponse:
    """The nests that cut ``part_id``: live links first, then history from the ledger.

    Live: every proposed / confirmed ``laser_nest_parts`` row naming the part on a live nest of a
    live work order (two rows of one nest can name one part -- both are listed). History: for each
    nest id with NO such live row, the newest ``laser_nest_part_records`` row for the part. Ledger
    rows are read whatever happened to their nest or work order since -- a historical record
    (invariant 3's records-vs-selection exception): it names what was cut, not what can be picked.

    ``same_as_part_ids`` (PR 10a, the part's same-as group) runs the same rule PER MEMBER -- the
    ledger is grouped by ``(part, nest)`` and a member's history is hidden only by that SAME member's
    live row, so a nest live for member A never hides member B's history on it -- and labels each row
    with ``member_part_id`` / ``member_part_number``. Without it both labels stay null.
    """
    members = sorted(set(same_as_part_ids) | {part_id}) if same_as_part_ids else [part_id]
    label_members = bool(same_as_part_ids)
    live_rows = (
        _live_nest_query(db, company_id)
        .join(
            LaserNestPart,
            and_(LaserNestPart.laser_nest_id == LaserNest.id, LaserNestPart.company_id == company_id),
        )
        .filter(LaserNestPart.part_id.in_(members), LaserNestPart.status.in_(LINKED_STATUSES))
        .with_entities(LaserNestPart, LaserNest, WorkOrder)
        .order_by(
            WorkOrder.work_order_number.desc(), LaserNest.id.desc(), LaserNestPart.part_id, LaserNestPart.row_index
        )
        .all()
    )
    live_nests_by_member: Dict[int, Set[int]] = {}
    for link_row, nest_row, _wo in live_rows:
        live_nests_by_member.setdefault(link_row.part_id, set()).add(nest_row.id)

    # One group per (member, nest id). ``laser_nest_id`` is a nullable plain int; today's only writer
    # (``nest_part_record``) always sets it, but a NULL must never merge unrelated records into one
    # group or vanish under NOT IN, so a NULL groups by its own record id (``-id`` cannot collide
    # with a real, positive nest id) and is kept explicitly below.
    newest = (
        tenant_query(db, LaserNestPartRecord, company_id)
        .filter(LaserNestPartRecord.part_id.in_(members))
        .with_entities(func.max(LaserNestPartRecord.id).label("id"))
        .group_by(
            LaserNestPartRecord.part_id, func.coalesce(LaserNestPartRecord.laser_nest_id, -LaserNestPartRecord.id)
        )
        .subquery()
    )
    record_query = tenant_query(db, LaserNestPartRecord, company_id).filter(
        LaserNestPartRecord.id.in_(db.query(newest.c.id))
    )
    hidden = [
        and_(LaserNestPartRecord.part_id == member, LaserNestPartRecord.laser_nest_id.in_(sorted(nest_ids)))
        for member, nest_ids in sorted(live_nests_by_member.items())
    ]
    if hidden:
        record_query = record_query.filter(or_(LaserNestPartRecord.laser_nest_id.is_(None), not_(or_(*hidden))))
    records = record_query.order_by(LaserNestPartRecord.created_at.desc(), LaserNestPartRecord.id.desc()).all()

    # Paged in Python, deliberately: the list interleaves two sources (live links, then ledger
    # history) whose combined order SQL cannot express in one query here, and a single part is cut
    # by a bounded number of nests. ``limit`` / ``offset`` bound the serialized page and every
    # follow-up lookup (documents, units, people), not these two reads.
    total = len(live_rows) + len(records)
    window: List[Tuple[str, Any]] = [("live", row) for row in live_rows] + [("record", row) for row in records]
    window = window[offset : offset + limit]

    page_live = [row for kind, row in window if kind == "live"]
    page_records = [row for kind, row in window if kind == "record"]
    record_nests_live = _live_nest_ids(db, company_id, [record.laser_nest_id for record in page_records])
    visible = visible_document_ids(
        db,
        company_id,
        viewer,
        [nest.document_id for _l, nest, _w in page_live] + [record.document_id for record in page_records],
    )
    units = _part_numbers(
        db,
        company_id,
        [link.unit_part_id for link, _n, _w in page_live]
        + [record.unit_part_id for record in page_records]
        + (members if label_members else []),
    )
    people = _user_names(
        db,
        [link.confirmed_by for link, _n, _w in page_live] + [record.link_confirmed_by for record in page_records],
    )

    items: List[PartNestEntry] = []
    for kind, row in window:
        if kind == "live":
            link, nest, work_order = row
            document_shown = nest.document_id is not None and nest.document_id in visible
            items.append(
                PartNestEntry(
                    source="live",
                    laser_nest_id=nest.id,
                    nest_exists=True,
                    nest_label=_nest_label(nest),
                    nest_name=nest.nest_name,
                    cnc_number=nest.cnc_number,
                    revision=nest.revision,
                    status=link.status,
                    match_source=link.match_source,
                    row_index=link.row_index,
                    find_number=link.find_number,
                    reference_raw=_visible_reference(link.reference_raw, nest.document_id, visible),
                    sheet_qty=link.sheet_qty,
                    qty_per_run=qty_per_run(link.sheet_qty, link.runs_at_parse),
                    total_qty=link.total_qty,
                    missing_qty=link.missing_qty,
                    planned_runs=nest.planned_runs,
                    completed_runs=float(nest.completed_runs or 0),
                    work_order_id=work_order.id,
                    work_order_number=work_order.work_order_number,
                    work_order_status=_value(work_order.status),
                    unit_number=work_order.unit_number,
                    unit_part_id=link.unit_part_id,
                    unit_part_number=units.get(link.unit_part_id, (None, None))[0] if link.unit_part_id else None,
                    document_id=nest.document_id if document_shown else None,
                    has_document=document_shown,
                    confirmed_by=link.confirmed_by,
                    confirmed_by_name=people.get(link.confirmed_by) if link.confirmed_by else None,
                    confirmed_at=link.confirmed_at,
                    member_part_id=link.part_id if label_members else None,
                    member_part_number=units.get(link.part_id, (None, None))[0] if label_members else None,
                )
            )
        else:
            record = row
            document_shown = record.document_id is not None and record.document_id in visible
            items.append(
                PartNestEntry(
                    source="record",
                    laser_nest_id=record.laser_nest_id,
                    nest_exists=record.laser_nest_id in record_nests_live,
                    nest_label=record.nest_label,
                    cnc_number=record.cnc_number,
                    revision=record.nest_revision_label,
                    event=record.event,
                    find_number=record.find_number,
                    reference_raw=_visible_reference(record.reference_raw, record.document_id, visible),
                    sheet_qty=record.sheet_qty,
                    total_qty=record.total_qty,
                    missing_qty=record.missing_qty,
                    planned_runs=record.planned_runs,
                    completed_runs=record.completed_runs,
                    work_order_id=record.work_order_id,
                    work_order_number=record.work_order_number,
                    unit_number=record.unit_number,
                    unit_part_id=record.unit_part_id,
                    unit_part_number=units.get(record.unit_part_id, (None, None))[0] if record.unit_part_id else None,
                    document_id=record.document_id if document_shown else None,
                    has_document=document_shown,
                    confirmed_by=record.link_confirmed_by,
                    confirmed_by_name=people.get(record.link_confirmed_by) if record.link_confirmed_by else None,
                    confirmed_at=record.link_confirmed_at,
                    recorded_at=record.created_at,
                    member_part_id=record.part_id if label_members else None,
                    member_part_number=units.get(record.part_id, (None, None))[0] if label_members else None,
                )
            )
    return PartNestListResponse(items=items, total=total, live_count=len(live_rows), record_count=len(records))


# --------------------------------------------------------------------------- #
# GET /laser-nests/parts/unmatched
# --------------------------------------------------------------------------- #
@dataclass
class UnmatchedNestPartFilters:
    status: str = NestPartStatus.UNMATCHED.value
    work_order_id: Optional[int] = None
    unit_part_id: Optional[int] = None
    laser_nest_id: Optional[int] = None
    limit: int = DEFAULT_LIMIT
    offset: int = 0


def _stored_row(link: LaserNestPart) -> NestPartRow:
    """The stored row in the matcher's input shape (the PDF is not re-read)."""
    return NestPartRow(
        row_index=link.row_index,
        label_no=link.row_index,
        reference_raw=link.reference_raw,
        find_number=link.find_number,
        flags=tuple(link.find_flags or ()),
        description=None,
        stated_qty_per_unit=link.stated_qty_per_unit,
        sheet_qty=int(link.sheet_qty or 0),
        total_qty=int(link.total_qty or 0),
        missing_qty=int(link.missing_qty or 0),
        weight_raw="",
        dim_x_raw="",
        dim_y_raw="",
        qty_per_run=qty_per_run(link.sheet_qty, link.runs_at_parse),
    )


def list_unmatched_nest_parts(
    db: Session, company_id: int, viewer: Optional[Any], filters: UnmatchedNestPartFilters
) -> UnmatchedNestPartListResponse:
    """Parts-table rows a planner still has to decide, on live nests of live work orders.

    ``status`` ``unmatched`` (the default) or ``proposed``. ``work_order_id`` matches the laser job
    itself or the assembly parent of a laser child. Each row carries the matcher re-run on the
    unit's live BOM (``reason`` / ``candidates``) and ``unit_lines`` carries every unit's BOM lines
    once, for a picker. Pure read.
    """
    query = (
        _live_nest_query(db, company_id)
        .join(
            LaserNestPart,
            and_(LaserNestPart.laser_nest_id == LaserNest.id, LaserNestPart.company_id == company_id),
        )
        .filter(LaserNestPart.status == filters.status)
    )
    if filters.work_order_id is not None:
        query = query.filter(
            (WorkOrder.id == filters.work_order_id) | (WorkOrder.parent_work_order_id == filters.work_order_id)
        )
    if filters.unit_part_id is not None:
        query = query.filter(LaserNestPart.unit_part_id == filters.unit_part_id)
    if filters.laser_nest_id is not None:
        query = query.filter(LaserNest.id == filters.laser_nest_id)

    total = query.with_entities(func.count(LaserNestPart.id)).scalar() or 0
    rows = (
        query.with_entities(LaserNestPart, LaserNest, WorkOrder)
        .order_by(WorkOrder.work_order_number.asc(), LaserNest.id.asc(), LaserNestPart.row_index.asc())
        .limit(filters.limit)
        .offset(filters.offset)
        .all()
    )

    visible = visible_document_ids(db, company_id, viewer, [nest.document_id for _l, nest, _w in rows])
    parts = _part_numbers(
        db, company_id, [link.unit_part_id for link, _n, _w in rows] + [link.part_id for link, _n, _w in rows]
    )
    lines_by_unit = {
        unit_id: unit_bom_lines(db, company_id, unit_id)
        for unit_id in sorted({link.unit_part_id for link, _n, _w in rows if link.unit_part_id is not None})
    }

    items: List[UnmatchedNestPartRow] = []
    for link, nest, work_order in rows:
        lines = lines_by_unit.get(link.unit_part_id, []) if link.unit_part_id is not None else []
        match = match_row(_stored_row(link), lines, has_unit=link.unit_part_id is not None)
        unit = parts.get(link.unit_part_id) if link.unit_part_id else None
        part = parts.get(link.part_id) if link.part_id else None
        items.append(
            UnmatchedNestPartRow(
                id=link.id,
                laser_nest_id=nest.id,
                row_index=link.row_index,
                status=link.status,
                match_source=link.match_source,
                version=link.version,
                nest_label=_nest_label(nest),
                nest_name=nest.nest_name,
                cnc_number=nest.cnc_number,
                revision=nest.revision,
                work_order_id=work_order.id,
                work_order_number=work_order.work_order_number,
                work_order_status=_value(work_order.status),
                parent_work_order_id=work_order.parent_work_order_id,
                unit_number=work_order.unit_number,
                unit_part_id=link.unit_part_id,
                unit_part_number=unit[0] if unit else None,
                unit_part_name=unit[1] if unit else None,
                find_number=link.find_number,
                flags=list(link.find_flags or []),
                reference_raw=_visible_reference(link.reference_raw, nest.document_id, visible),
                sheet_qty=link.sheet_qty,
                total_qty=link.total_qty,
                missing_qty=link.missing_qty,
                runs_at_parse=link.runs_at_parse,
                part_id=link.part_id,
                part_number=part[0] if part else None,
                part_name=part[1] if part else None,
                reason=match.reason,
                candidates=[NestPartCandidate(**candidate) for candidate in match.candidates],
                has_document=nest.document_id is not None and nest.document_id in visible,
                created_at=link.created_at,
            )
        )
    unit_lines = {
        str(unit_id): [
            NestPartCandidate(**candidate_dict(line))
            for line in lines
            if line.component_part is not None and not getattr(line.component_part, "is_deleted", False)
        ]
        for unit_id, lines in lines_by_unit.items()
    }
    return UnmatchedNestPartListResponse(
        items=items, total=total, limit=filters.limit, offset=filters.offset, unit_lines=unit_lines
    )


# --------------------------------------------------------------------------- #
# GET /laser-nests/{laser_nest_id}/parts
# --------------------------------------------------------------------------- #
def live_nest_or_none(db: Session, company_id: int, laser_nest_id: int) -> Optional[LaserNest]:
    """A live nest on a live operation of a live work order of the company, else ``None``."""
    return _live_nest_query(db, company_id).filter(LaserNest.id == laser_nest_id).first()


def nest_part_response(
    db: Session, company_id: int, viewer: Optional[Any], nest: LaserNest, links: Sequence[LaserNestPart]
) -> List[LaserNestPartResponse]:
    """``links`` (rows of ``nest``) in the office response shape, the raw reference gated on the PDF."""
    visible = visible_document_ids(db, company_id, viewer, [nest.document_id])
    parts = _part_numbers(db, company_id, [link.part_id for link in links] + [link.unit_part_id for link in links])
    people = _user_names(db, [link.confirmed_by for link in links])
    rows: List[LaserNestPartResponse] = []
    for link in links:
        part = parts.get(link.part_id) if link.part_id else None
        unit = parts.get(link.unit_part_id) if link.unit_part_id else None
        rows.append(
            LaserNestPartResponse(
                id=link.id,
                laser_nest_id=link.laser_nest_id,
                row_index=link.row_index,
                status=link.status,
                match_source=link.match_source,
                part_id=link.part_id,
                part_number=part[0] if part else None,
                part_name=part[1] if part else None,
                unit_part_id=link.unit_part_id,
                unit_part_number=unit[0] if unit else None,
                bom_item_id=link.bom_item_id,
                find_number=link.find_number,
                find_flags=list(link.find_flags or []),
                reference_raw=_visible_reference(link.reference_raw, nest.document_id, visible),
                sheet_qty=link.sheet_qty,
                total_qty=link.total_qty,
                missing_qty=link.missing_qty,
                runs_at_parse=link.runs_at_parse,
                confirmed_by=link.confirmed_by,
                confirmed_by_name=people.get(link.confirmed_by) if link.confirmed_by else None,
                confirmed_at=link.confirmed_at,
                version=link.version,
            )
        )
    return rows


def list_nest_parts(
    db: Session, company_id: int, laser_nest_id: int, viewer: Optional[Any]
) -> Optional[List[LaserNestPartResponse]]:
    """Every parts-table row of one live nest, in printed order; ``None`` when the nest is not live
    (missing, soft-deleted, another company's, or on a deleted work order). Pure read."""
    nest = live_nest_or_none(db, company_id, laser_nest_id)
    if nest is None:
        return None
    links = (
        tenant_query(db, LaserNestPart, company_id)
        .filter(LaserNestPart.laser_nest_id == nest.id)
        .order_by(LaserNestPart.row_index)
        .all()
    )
    return nest_part_response(db, company_id, viewer, nest, links)


# --------------------------------------------------------------------------- #
# The floor line (kiosk / crew station / shop-floor payloads)
# --------------------------------------------------------------------------- #
def floor_nest_part_lines(nest: LaserNest, document_visible: bool) -> List[Dict[str, Any]]:
    """The CONFIRMED parts lines of ``nest`` for a floor payload (owner decision Q1, 2026-12-10).

    * Gated on ``document_visible`` -- the same decision that shows the nest PDF to this viewer:
      the lines were read out of the PDF, so a PDF the viewer may not open (or no PDF) means no
      lines at all.
    * Confirmed links only, to a live part: a proposal is not a commitment and an unmatched row
      has no controlled identity. The raw reference text is never included (no key).
    * Controlled identity (part number / name) and the printed quantities only.

    Reads ``nest.parts`` -- eager-load ``LaserNest.parts`` -> ``LaserNestPart.part`` on list
    queries so a poll does not issue a SELECT per nest.
    """
    if not document_visible:
        return []
    lines: List[Dict[str, Any]] = []
    for link in nest.parts or []:
        if link.status != NestPartStatus.CONFIRMED.value or link.company_id != nest.company_id:
            continue
        part = link.part
        if part is None or getattr(part, "is_deleted", False) or part.company_id != nest.company_id:
            continue
        lines.append(
            FloorNestPartLine(
                find_number=link.find_number,
                part_id=part.id,
                part_number=part.part_number,
                part_name=part.name,
                sheet_qty=link.sheet_qty,
                qty_per_run=qty_per_run(link.sheet_qty, link.runs_at_parse),
                total_qty=link.total_qty,
            ).model_dump()
        )
    return lines


# --------------------------------------------------------------------------- #
# The change-log nest link (part_change_entries.laser_nest_id / laser_nest_revision_id)
# --------------------------------------------------------------------------- #
def change_entry_nest_links(db: Session, company_id: int, entries: Sequence[Any]) -> Dict[int, Dict[str, Any]]:
    """``entry.id -> link`` for every change-log entry that names a nest or a nest revision.

    ``laser_nest_id`` is ``ON DELETE SET NULL`` (a re-import physically deletes nests), so an entry
    can lose its nest while keeping ``laser_nest_revision_id`` -- an append-only revision row whose
    plain-int ``laser_nest_id`` and snapshots (label, work order number) outlive the nest. The link
    is found again through that revision (``resolved_via`` ``revision``). ``nest_exists`` is true
    only for a live nest on a live work order, and only then is ``laser_nest_id`` returned. Batched,
    tenant-scoped, pure read. Soft-deleted nests are read on purpose (a record names what it named).
    """
    wanted = [entry for entry in entries if entry.laser_nest_id or entry.laser_nest_revision_id]
    if not wanted:
        return {}
    revision_ids = sorted({entry.laser_nest_revision_id for entry in wanted if entry.laser_nest_revision_id})
    revisions = (
        {
            row.id: row
            for row in tenant_query(db, LaserNestRevision, company_id).filter(LaserNestRevision.id.in_(revision_ids))
        }
        if revision_ids
        else {}
    )
    nest_ids: Set[int] = set()
    for entry in wanted:
        if entry.laser_nest_id:
            nest_ids.add(entry.laser_nest_id)
        revision = revisions.get(entry.laser_nest_revision_id) if entry.laser_nest_revision_id else None
        if revision is not None and revision.laser_nest_id:
            nest_ids.add(revision.laser_nest_id)
    nests = (
        {row.id: row for row in tenant_query(db, LaserNest, company_id).filter(LaserNest.id.in_(sorted(nest_ids)))}
        if nest_ids
        else {}
    )
    live = _live_nest_ids(db, company_id, nest_ids)

    links: Dict[int, Dict[str, Any]] = {}
    for entry in wanted:
        revision = revisions.get(entry.laser_nest_revision_id) if entry.laser_nest_revision_id else None
        nest_id = entry.laser_nest_id or (revision.laser_nest_id if revision is not None else None)
        nest = nests.get(nest_id) if nest_id else None
        resolved_via = "nest" if entry.laser_nest_id else "revision"
        if nest is not None:
            links[entry.id] = {
                "laser_nest_id": nest.id if nest.id in live else None,
                "nest_exists": nest.id in live,
                "resolved_via": resolved_via,
                "nest_label": _nest_label(nest),
                "cnc_number": nest.cnc_number,
                "current_revision": nest.revision,
                "revision_label": revision.revision_label if revision is not None else None,
                "work_order_number": revision.work_order_number if revision is not None else None,
                "template_id": revision.template_id if revision is not None else None,
            }
        elif revision is not None:
            links[entry.id] = {
                "laser_nest_id": None,
                "nest_exists": False,
                "resolved_via": "revision",
                "nest_label": revision.nest_label,
                "cnc_number": revision.cnc_number_at_replacement,
                "current_revision": None,
                "revision_label": revision.revision_label,
                "work_order_number": revision.work_order_number,
                "template_id": revision.template_id,
            }
    return links
