"""Backfill ``laser_nest_parts`` from the nest PDFs already stored in the ERP (PR 6c, no migration).

Nests imported before PR 6 have a stored nest report PDF (``LaserNest.document_id``) but no parts
rows. This module re-reads THAT document -- through ``storage_service``, never a path the caller
names -- with the same deterministic reader the import uses (``laser_nest_parts_table``, the
bounded child process; the preview never calls AI -- the PR 6d fallback for a PDF with no text
layer is a separate, explicit per-nest action), and runs the same matcher. The rules:

* **The preview writes nothing.** :func:`build_backfill_preview` reads nests, documents, parts and
  BOMs and returns proposals. No flush, no ledger row, no audit row, no event. It is safe to re-run.
* **Only documents the caller may open.** A nest whose PDF is above the caller's access level is
  not listed and is the same 404 as a missing nest on commit (``visible_documents_clause`` /
  ``can_view_document``).
* **The commit takes accepted rows only.** For each nest the planner names the rows they accepted
  (``row_index`` + ``part_id``). Those are stored ``confirmed`` (this person's confirmation, a
  ``confirmed`` ledger row each). Every other row of the PDF's table is stored ``unmatched`` with
  no part -- the matcher's proposal is never written as if someone had reviewed it, and the row
  still reaches the unmatched worklist. Every row carries ``match_source = backfill``.
* **Compare-and-swap.** A nest is backfilled only while it has NO parts rows (409 otherwise) and
  still carries the PDF the preview read (409 if it changed). Both are re-checked under the nest's
  row lock, and the table's unique ``(company_id, laser_nest_id, row_index)`` turns a lost race
  into the route's 409 rather than duplicate rows.
* **AI fallback (PR 6d).** A nest whose stored PDF has no text layer may carry an ``ai_read_token``
  from ``POST /laser-nests/{id}/parts/ai-read`` instead of accepted rows. The token is verified
  against THIS nest, its document and the stored bytes (``laser_nest_parts_ai_service``); its rows
  go through the same matcher and are stored as it left them -- ``proposed`` on an exact, unique
  find number, else ``unmatched`` -- with ``match_source = ai``. Never confirmed here: a person
  confirms each on the worklist. The audit row says ``source: ai``.
* **Required audit, ``source: backfill``**, one row per nest, written after every row and ledger
  write (the global audit-chain lock is taken last -- see
  ``laser_nest_parts_service.record_import_superseded_links``).

Every function flushes and never commits; the route owns the transaction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import HTTPException
from sqlalchemy import exists
from sqlalchemy.orm import Query, Session, joinedload

from app.db.tenant_filter import tenant_query
from app.models.document import Document
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart, NestPartMatchSource, NestPartStatus
from app.models.work_order import WorkOrder, WorkOrderOperation
from app.services.audit_service import AuditService
from app.services.document_access import can_view_document, visible_documents_clause
from app.services.laser_nest_parts_matcher import NestMatchInput, match_nests, resolve_unit
from app.services.laser_nest_parts_service import (
    UNIT_NOT_FOUND_DETAIL,
    PlannedNestParts,
    assert_confirmed_parts_still_live,
    audit_nest_parts,
    merge_matches,
    parts_table_preview_dict,
    plan_nest_parts,
    record_new_confirmations,
    write_nest_parts,
)
from app.services.laser_nest_parts_table import NestReportParse, read_nest_report
from app.services.laser_nest_unit_service import apply_nest_unit_part_id, sync_nest_unit_from_parts

BACKFILL_SOURCE = "backfill"
AI_BACKFILL_SOURCE = "ai"
UNIT_BACKFILL_SOURCE = "backfill_unit"
# The same byte cap the bounded reader enforces (``laser_nest_parts_table._reader_limits``), judged
# from the stored size first so an oversized blob is never pulled into memory.
BACKFILL_MAX_DOCUMENT_BYTES = 25 * 1024 * 1024

NEST_NOT_FOUND_DETAIL = "Laser nest not found"
ALREADY_HAS_PARTS_DETAIL = (
    "Laser nest {label} already has parts rows, so it cannot be backfilled. Refresh the backfill list."
)
DOCUMENT_CHANGED_DETAIL = (
    "Laser nest {label} carries a different PDF than the one previewed. Preview the backfill again."
)
NO_TABLE_DETAIL = (
    "Laser nest {label}: no parts table could be read from its stored PDF, so there is nothing to backfill. "
    "Its parts need a manual entry."
)
UNIT_REQUIRED_DETAIL = "Pick the assembly / unit before tagging it on the nest."
UNIT_NOT_RESOLVED_DETAIL = (
    "Laser nest {label}: the assembly / unit could not be resolved. Pick the unit, then tag the assembly."
)


def _label(nest: LaserNest) -> str:
    return nest.cnc_number or nest.nest_name or f"#{nest.id}"


def _eligible_query(db: Session, company_id: int, user: Any) -> Query:
    """Live nests on a live work order's operation, with a PDF ``user`` may open and no parts rows.

    ``tenant_query`` scopes company only; the tombstone filters on the nest and the work order are
    explicit (invariant 3). A nest left with no operation (its work order was hard-deleted) is not
    a backfill target: its ``work_order_deleted`` history is already final.
    """
    has_parts = exists().where(
        LaserNestPart.company_id == company_id,
        LaserNestPart.laser_nest_id == LaserNest.id,
    )
    return (
        tenant_query(db, LaserNest, company_id)
        .join(
            Document,
            (Document.id == LaserNest.document_id) & (Document.company_id == company_id),
        )
        .join(
            WorkOrderOperation,
            (WorkOrderOperation.id == LaserNest.work_order_operation_id)
            & (WorkOrderOperation.company_id == company_id),
        )
        .join(
            WorkOrder,
            (WorkOrder.id == WorkOrderOperation.work_order_id) & (WorkOrder.company_id == company_id),
        )
        .filter(
            LaserNest.is_deleted == False,  # noqa: E712
            WorkOrder.is_deleted == False,  # noqa: E712
            visible_documents_clause(user, company_id),
            ~has_parts,
        )
    )


def stored_document_bytes(document: Document) -> Tuple[Optional[bytes], Optional[str]]:
    """The stored PDF's bytes, or ``(None, warning)``. Never raises. Judged by the stored size
    first so an oversized blob is never pulled into memory."""
    from app.services.storage_service import read_ref_bytes

    if not document.file_path:
        return None, "The parts table was not read: the stored PDF has no file."
    if document.file_size is not None and document.file_size > BACKFILL_MAX_DOCUMENT_BYTES:
        return None, "The parts table was not read: the stored PDF is too large."
    try:
        content = read_ref_bytes(document.file_path)
    except Exception:  # noqa: BLE001 - a missing / unreadable blob is a row warning, never a 500
        return None, "The parts table was not read: the stored PDF could not be opened."
    if len(content) > BACKFILL_MAX_DOCUMENT_BYTES:
        return None, "The parts table was not read: the stored PDF is too large."
    return content, None


def read_stored_nest_report(document: Document) -> NestReportParse:
    """Parse the parts table of a STORED nest PDF. Never raises: a read failure is a warning."""
    content, warning = stored_document_bytes(document)
    if content is None:
        parse = NestReportParse()
        parse.warn(warning or "The parts table was not read.")
        return parse
    return read_nest_report(content)


def _work_order(nest: LaserNest) -> Optional[WorkOrder]:
    operation = nest.operation
    return operation.work_order if operation is not None else None


# --------------------------------------------------------------------------- #
# Preview (pure reads)
# --------------------------------------------------------------------------- #
def build_backfill_preview(
    db: Session,
    *,
    company_id: int,
    user: Any,
    limit: int,
    offset: int,
    work_order_id: Optional[int] = None,
    unit_part_id: Optional[int] = None,
    units: Optional[int] = None,
) -> Dict[str, Any]:
    """One page of nests awaiting a backfill, each with its stored PDF's parts table and the
    matcher's proposals. Reads only. ``unit_part_id`` must be a live part of the company (404)."""
    if unit_part_id is not None and resolve_unit(db, company_id, unit_part_id) is None:
        raise HTTPException(status_code=404, detail=UNIT_NOT_FOUND_DETAIL)
    query = _eligible_query(db, company_id, user)
    if work_order_id is not None:
        query = query.filter(WorkOrder.id == work_order_id)
    total = query.count()
    nests: List[LaserNest] = (
        query.options(
            joinedload(LaserNest.document),
            joinedload(LaserNest.operation).joinedload(WorkOrderOperation.work_order),
        )
        .order_by(LaserNest.id)
        .offset(offset)
        .limit(limit)
        .all()
    )
    parses: List[Tuple[LaserNest, NestReportParse]] = [(nest, read_stored_nest_report(nest.document)) for nest in nests]
    inputs = [NestMatchInput(key=str(nest.id), job=parse.job, rows=parse.rows) for nest, parse in parses if parse.rows]
    result: Dict[str, Any] = {"nests": {}, "quantity_warnings": []}
    if inputs:
        result = match_nests(db, company_id=company_id, nests=inputs, unit_part_id=unit_part_id, units=units)

    out: List[Dict[str, Any]] = []
    for nest, parse in parses:
        table = parts_table_preview_dict(parse, nest.cnc_number)
        nest_result = result["nests"].get(str(nest.id))
        if nest_result is not None:
            table["rows"] = merge_matches(table["rows"], nest_result)
            table["unit"] = nest_result["unit"]
            table["unit_candidates"] = nest_result["unit_candidates"]
            table["warnings"] = list(table["warnings"]) + list(nest_result["warnings"])
        work_order = _work_order(nest)
        out.append(
            {
                "laser_nest_id": nest.id,
                "document_id": nest.document_id,
                "document_file_name": nest.document.file_name if nest.document is not None else None,
                "nest_name": nest.nest_name,
                "cnc_number": nest.cnc_number,
                "revision": nest.revision,
                "planned_runs": nest.planned_runs,
                "work_order_id": work_order.id if work_order is not None else None,
                "work_order_number": work_order.work_order_number if work_order is not None else None,
                "work_order_status": _status_value(work_order),
                "unit_number": work_order.unit_number if work_order is not None else None,
                "can_commit": bool(parse.table_found and parse.rows),
                "parts_table": table,
            }
        )
    return {
        "nests": out,
        "total": total,
        "limit": limit,
        "offset": offset,
        "quantity_warnings": list(result["quantity_warnings"]),
    }


def _status_value(work_order: Optional[WorkOrder]) -> Optional[str]:
    if work_order is None or work_order.status is None:
        return None
    return getattr(work_order.status, "value", str(work_order.status))


# --------------------------------------------------------------------------- #
# Commit
# --------------------------------------------------------------------------- #
@dataclass
class _Decision:
    """``plan_nest_parts`` reads ``row_index`` / ``part_id`` / ``confirm``."""

    row_index: int
    part_id: Optional[int]
    confirm: bool


@dataclass
class _PlannedNest:
    nest_id: int
    document_id: int
    plan: PlannedNestParts
    # Accepted rows whose part the planner picked by hand rather than the exact find-number proposal.
    # Every stored row's match_source is ``backfill``, so the audit row is where this distinction lives.
    manual_row_indexes: List[int] = field(default_factory=list)
    # PR 6d: set when the rows came from a verified AI read of a PDF with no text layer. Those rows are
    # stored as the matcher left them (``proposed`` / ``unmatched``, ``match_source = ai``), never
    # confirmed, and the audit row says ``source: ai``.
    ai: Optional[Any] = None


def _visible_nest_or_404(db: Session, *, company_id: int, user: Any, nest_id: int, lock: bool = False) -> LaserNest:
    query = (
        tenant_query(db, LaserNest, company_id)
        .options(
            joinedload(LaserNest.document),
            joinedload(LaserNest.operation).joinedload(WorkOrderOperation.work_order),
        )
        .filter(LaserNest.id == nest_id, LaserNest.is_deleted == False)  # noqa: E712
    )
    if lock:
        # Lock the nest row only (joined eager loads would widen FOR UPDATE to every joined table).
        # populate_existing: plan_backfill already loaded this nest, and without it the session hands
        # back the plan-time attributes, so the compare-and-swap would read document_id from BEFORE
        # the lock (a PDF swapped in between would go unnoticed).
        tenant_query(db, LaserNest, company_id).filter(
            LaserNest.id == nest_id
        ).with_for_update().populate_existing().first()
        query = query.populate_existing()
    nest = query.first()
    work_order = _work_order(nest) if nest is not None else None
    if (
        nest is None
        or work_order is None
        or work_order.company_id != company_id
        or work_order.is_deleted
        or nest.document is None
        or nest.document.company_id != company_id
        or not can_view_document(user, nest.document)
    ):
        raise HTTPException(status_code=404, detail=NEST_NOT_FOUND_DETAIL)
    return nest


def visible_backfill_nest_or_404(db: Session, *, company_id: int, user: Any, nest_id: int) -> LaserNest:
    """A live nest on a live work order, with a stored PDF ``user`` may open, else 404 (PR 6d's
    AI read uses the backfill's own visibility rule)."""
    return _visible_nest_or_404(db, company_id=company_id, user=user, nest_id=nest_id)


def _has_parts(db: Session, company_id: int, nest_id: int) -> bool:
    return (
        db.query(LaserNestPart.id)
        .filter(LaserNestPart.company_id == company_id, LaserNestPart.laser_nest_id == nest_id)
        .first()
        is not None
    )


def _manual_row_indexes(plan: PlannedNestParts) -> List[int]:
    """Accepted rows the planner picked by hand (not the exact find-number proposal). Read BEFORE
    ``_accepted_only`` overwrites every row's match_source with ``backfill``."""
    return [
        row.row.row_index
        for row in plan.rows
        if row.status == NestPartStatus.CONFIRMED.value and row.match_source == NestPartMatchSource.MANUAL.value
    ]


def _accepted_only(plan: PlannedNestParts) -> PlannedNestParts:
    """Accepted rows stay confirmed; every other row becomes unmatched with no part. All rows are
    marked ``backfill``."""
    for row in plan.rows:
        row.match_source = NestPartMatchSource.BACKFILL.value
        if row.status != NestPartStatus.CONFIRMED.value:
            row.status = NestPartStatus.UNMATCHED.value
            row.part_id = None
            row.bom_item_id = None
    return plan


def _plan_ai_backfill(db: Session, *, company_id: int, user: Any, nest: LaserNest, request: Any) -> _PlannedNest:
    """PR 6d: one nest's rows from a verified AI read of its stored PDF. Reads only.

    400 when the request also accepts rows (AI rows are proposals only) or the token is not a valid
    read by this caller; 409 when the stored PDF now has a readable text table, when the read was of
    other bytes, or when it expired.
    """
    from app.services.laser_nest_parts_ai_service import (
        AI_ROWS_PROPOSED_ONLY_DETAIL,
        assert_no_text_table,
        backfill_binding,
        mark_ai_rows,
        sha256_hex,
        verify_ai_read,
    )

    label = _label(nest)
    if request.accepted:
        raise HTTPException(status_code=400, detail=AI_ROWS_PROPOSED_ONLY_DETAIL)
    content, _warning = stored_document_bytes(nest.document)
    if content is None:
        raise HTTPException(status_code=409, detail=NO_TABLE_DETAIL.format(label=label))
    assert_no_text_table(read_nest_report(content))
    verified = verify_ai_read(
        request.ai_read_token,
        company_id=company_id,
        user_id=user.id,
        binding=backfill_binding(
            laser_nest_id=nest.id, document_id=nest.document_id, document_sha256=sha256_hex(content)
        ),
    )
    parse = verified.parse()
    if not parse.rows:
        raise HTTPException(status_code=409, detail=NO_TABLE_DETAIL.format(label=label))
    plan = plan_nest_parts(
        db,
        company_id=company_id,
        parse=parse,
        unit_part_id=request.unit_part_id,
        decisions=[],
        units=request.units,
        label=label,
    )
    return _PlannedNest(nest_id=nest.id, document_id=nest.document_id, plan=mark_ai_rows(plan), ai=verified)


def plan_backfill(db: Session, *, company_id: int, user: Any, nests: Sequence[Any]) -> List[_PlannedNest]:
    """Validate the whole request and resolve every nest's rows BEFORE the first write.

    Raises 404 (nest / unit / part), 409 (already has parts, PDF changed, no table) or 400 (a row
    the PDF does not have). Reads only.
    """
    planned: List[_PlannedNest] = []
    for request in nests:
        nest = _visible_nest_or_404(db, company_id=company_id, user=user, nest_id=request.laser_nest_id)
        label = _label(nest)
        if nest.document_id != request.document_id:
            raise HTTPException(status_code=409, detail=DOCUMENT_CHANGED_DETAIL.format(label=label))
        if _has_parts(db, company_id, nest.id):
            raise HTTPException(status_code=409, detail=ALREADY_HAS_PARTS_DETAIL.format(label=label))
        ai_token = getattr(request, "ai_read_token", None)
        if ai_token:
            planned.append(_plan_ai_backfill(db, company_id=company_id, user=user, nest=nest, request=request))
            continue
        parse = read_stored_nest_report(nest.document)
        if not (parse.table_found and parse.rows):
            raise HTTPException(status_code=409, detail=NO_TABLE_DETAIL.format(label=label))
        decisions = [_Decision(row.row_index, row.part_id, True) for row in request.accepted]
        plan = plan_nest_parts(
            db,
            company_id=company_id,
            parse=parse,
            unit_part_id=request.unit_part_id,
            decisions=decisions,
            units=request.units,
            label=label,
        )
        manual = _manual_row_indexes(plan)
        planned.append(
            _PlannedNest(
                nest_id=nest.id,
                document_id=nest.document_id,
                plan=_accepted_only(plan),
                manual_row_indexes=manual,
            )
        )
    return planned


def write_backfill(
    db: Session,
    *,
    company_id: int,
    user: Any,
    audit: AuditService,
    planned: Sequence[_PlannedNest],
) -> List[Dict[str, Any]]:
    """Write the planned rows. Flushes; the route commits.

    Order matters: every nest row is locked (ascending id) and its compare-and-swap re-checked
    first; then every parts row and ledger row is written; the audit rows (which take the global
    chain lock) come last. ``AuditWriteError`` propagates -- the route rolls back and answers 503.
    """
    ordered = sorted(planned, key=lambda item: item.nest_id)
    locked: Dict[int, LaserNest] = {}
    for item in ordered:
        nest = _visible_nest_or_404(db, company_id=company_id, user=user, nest_id=item.nest_id, lock=True)
        label = _label(nest)
        if nest.document_id != item.document_id:
            raise HTTPException(status_code=409, detail=DOCUMENT_CHANGED_DETAIL.format(label=label))
        if _has_parts(db, company_id, nest.id):
            raise HTTPException(status_code=409, detail=ALREADY_HAS_PARTS_DETAIL.format(label=label))
        assert_confirmed_parts_still_live(db, item.plan, company_id=company_id)
        locked[item.nest_id] = nest

    written: List[Tuple[LaserNest, _PlannedNest, List[LaserNestPart]]] = []
    for item in ordered:
        nest = locked[item.nest_id]
        rows = write_nest_parts(
            db,
            nest=nest,
            planned=item.plan.rows,
            runs=item.plan.runs,
            company_id=company_id,
            user_id=user.id,
        )
        record_new_confirmations(
            db, rows, nest=nest, company_id=company_id, created_by=user.id, work_order=_work_order(nest)
        )
        if item.plan.unit_part_id is not None:
            apply_nest_unit_part_id(db, nest, item.plan.unit_part_id, company_id=company_id, sync_parts_rows=False)
        else:
            sync_nest_unit_from_parts(db, nest, company_id=company_id)
        written.append((nest, item, rows))

    results: List[Dict[str, Any]] = []
    for nest, item, rows in written:
        confirmed = sum(1 for row in rows if row.status == NestPartStatus.CONFIRMED.value)
        proposed = sum(1 for row in rows if row.status == NestPartStatus.PROPOSED.value)
        work_order = _work_order(nest)
        extra: Dict[str, Any] = {
            "document_id": item.document_id,
            "work_order_id": work_order.id if work_order is not None else None,
            "unit_part_id": item.plan.unit_part_id,
            "units": item.plan.units,
            "manual_pick_row_indexes": item.manual_row_indexes,
            "accepted_proposal_count": confirmed - len(item.manual_row_indexes),
        }
        if item.ai is not None:
            extra.update(item.ai.audit_extra())
            extra["screen"] = BACKFILL_SOURCE
        audit_nest_parts(
            audit,
            nest=nest,
            rows=rows,
            source=AI_BACKFILL_SOURCE if item.ai is not None else BACKFILL_SOURCE,
            required=True,
            extra=extra,
        )
        results.append(
            {
                "laser_nest_id": nest.id,
                "rows_written": len(rows),
                "confirmed": confirmed,
                "proposed": proposed,
                "unmatched": len(rows) - confirmed - proposed,
            }
        )
    return results


def _unmatched_only(plan: PlannedNestParts) -> PlannedNestParts:
    """Every row unmatched with no part, still carrying the resolved unit. ``backfill`` source."""
    for row in plan.rows:
        row.match_source = NestPartMatchSource.BACKFILL.value
        row.status = NestPartStatus.UNMATCHED.value
        row.part_id = None
        row.bom_item_id = None
    return plan


def plan_unit_backfill(db: Session, *, company_id: int, user: Any, nests: Sequence[Any]) -> List[_PlannedNest]:
    """Validate a unit-only tag. Reads only.

    Each nest must name ``unit_part_id``. The stored PDF is re-read; every table row is planned
    unmatched with that unit. 404 nest / unit, 409 CAS / no table, 400 when the unit did not resolve.
    """
    planned: List[_PlannedNest] = []
    for request in nests:
        if request.unit_part_id is None:
            raise HTTPException(status_code=400, detail=UNIT_REQUIRED_DETAIL)
        nest = _visible_nest_or_404(db, company_id=company_id, user=user, nest_id=request.laser_nest_id)
        label = _label(nest)
        if nest.document_id != request.document_id:
            raise HTTPException(status_code=409, detail=DOCUMENT_CHANGED_DETAIL.format(label=label))
        if _has_parts(db, company_id, nest.id):
            raise HTTPException(status_code=409, detail=ALREADY_HAS_PARTS_DETAIL.format(label=label))
        parse = read_stored_nest_report(nest.document)
        if not (parse.table_found and parse.rows):
            raise HTTPException(status_code=409, detail=NO_TABLE_DETAIL.format(label=label))
        plan = plan_nest_parts(
            db,
            company_id=company_id,
            parse=parse,
            unit_part_id=request.unit_part_id,
            decisions=[],
            units=request.units,
            label=label,
        )
        if plan.unit_part_id is None:
            raise HTTPException(status_code=400, detail=UNIT_NOT_RESOLVED_DETAIL.format(label=label))
        planned.append(
            _PlannedNest(
                nest_id=nest.id,
                document_id=nest.document_id,
                plan=_unmatched_only(plan),
            )
        )
    return planned


def write_unit_backfill(
    db: Session,
    *,
    company_id: int,
    user: Any,
    audit: AuditService,
    planned: Sequence[_PlannedNest],
) -> List[Dict[str, Any]]:
    """Write unit-only rows. Same lock / CAS order as :func:`write_backfill`. No confirmations."""
    ordered = sorted(planned, key=lambda item: item.nest_id)
    locked: Dict[int, LaserNest] = {}
    for item in ordered:
        nest = _visible_nest_or_404(db, company_id=company_id, user=user, nest_id=item.nest_id, lock=True)
        label = _label(nest)
        if nest.document_id != item.document_id:
            raise HTTPException(status_code=409, detail=DOCUMENT_CHANGED_DETAIL.format(label=label))
        if _has_parts(db, company_id, nest.id):
            raise HTTPException(status_code=409, detail=ALREADY_HAS_PARTS_DETAIL.format(label=label))
        locked[item.nest_id] = nest

    written: List[Tuple[LaserNest, _PlannedNest, List[LaserNestPart]]] = []
    for item in ordered:
        nest = locked[item.nest_id]
        rows = write_nest_parts(
            db,
            nest=nest,
            planned=item.plan.rows,
            runs=item.plan.runs,
            company_id=company_id,
            user_id=user.id,
        )
        if item.plan.unit_part_id is not None:
            apply_nest_unit_part_id(db, nest, item.plan.unit_part_id, company_id=company_id, sync_parts_rows=False)
        written.append((nest, item, rows))

    results: List[Dict[str, Any]] = []
    for nest, item, rows in written:
        work_order = _work_order(nest)
        audit_nest_parts(
            audit,
            nest=nest,
            rows=rows,
            source=UNIT_BACKFILL_SOURCE,
            required=True,
            extra={
                "document_id": item.document_id,
                "work_order_id": work_order.id if work_order is not None else None,
                "unit_part_id": item.plan.unit_part_id,
                "units": item.plan.units,
            },
        )
        results.append(
            {
                "laser_nest_id": nest.id,
                "rows_written": len(rows),
                "confirmed": 0,
                "proposed": 0,
                "unmatched": len(rows),
                "unit_part_id": item.plan.unit_part_id,
            }
        )
    return results
