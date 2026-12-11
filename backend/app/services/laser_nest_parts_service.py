"""Writes to a laser nest's parts table (``laser_nest_parts``) and its ledger (``laser_nest_part_records``).

Every function here flushes and never commits; callers own the transaction. The rules:

* **Rows come from the PDF, decisions from the planner.** At import the server re-reads the
  parts table from the nest PDF it is storing (``laser_nest_parts_table``) and takes only the
  planner's per-row decision from the request (:func:`plan_nest_parts`). A row with no decision
  keeps the matcher's proposal; a ``proposed`` row is never a commitment.
* **Confirmations are a person's.** A confirmed row carries ``confirmed_by`` / ``confirmed_at``,
  writes a ``confirmed`` ledger record, and is audited REQUIRED (:func:`audit_nest_parts`). API
  tokens are refused 403 before any write (the callers check
  ``operation_action_gates.API_TOKEN_NEST_PART_CONFIRM``).
* **A confirmed link is never destroyed without a record.** Before a re-import wipes, a
  replacement clears, or a work order hard delete orphans a nest, every CONFIRMED row it carries
  is written to the ledger (:func:`record_confirmed_links`) in the same transaction, before the
  delete. Proposed and unmatched rows are not history and are dropped silently. A work order hard
  delete also removes the live rows (:func:`clear_nest_parts`): the nest survives with no
  operation, and a live link there would contradict the ``work_order_deleted`` ledger row.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.bom import BOMItem
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import (
    LaserNestPart,
    LaserNestPartRecord,
    NestPartMatchSource,
    NestPartRecordEvent,
    NestPartStatus,
)
from app.models.part import Part
from app.services.audit_service import AuditService
from app.services.laser_nest_parts_matcher import (
    NestMatchInput,
    RowMatch,
    match_nests,
    resolve_unit,
    unit_bom_lines,
)
from app.services.laser_nest_parts_table import NestPartRow, NestReportParse

NEST_PART_AUDIT_RESOURCE = "laser_nest_parts"
UNIT_NOT_FOUND_DETAIL = "The unit part was not found."
PART_NOT_FOUND_DETAIL = "A part picked for a laser nest parts row was not found."


@dataclass
class PlannedNestPart:
    """One row to write: the PDF's row plus the decided part."""

    row: NestPartRow
    unit_part_id: Optional[int]
    part_id: Optional[int]
    bom_item_id: Optional[int]
    match_source: str
    status: str
    flags: List[str] = field(default_factory=list)


@dataclass
class PlannedNestParts:
    """Everything one nest's import needs, resolved and validated before the first write."""

    rows: List[PlannedNestPart]
    runs: Optional[int]
    unit_part_id: Optional[int]
    units: Optional[int]
    warnings: List[str] = field(default_factory=list)

    @property
    def confirms(self) -> bool:
        return any(row.status == NestPartStatus.CONFIRMED.value for row in self.rows)


def _live_part(db: Session, company_id: int, part_id: int) -> Optional[Part]:
    return (
        db.query(Part)
        .filter(Part.company_id == company_id, Part.id == part_id, Part.is_deleted == False)  # noqa: E712
        .first()
    )


def _line_for_part(lines: Sequence[BOMItem], part_id: int) -> Optional[BOMItem]:
    hits = [line for line in lines if line.component_part_id == part_id]
    return hits[0] if len(hits) == 1 else None


def plan_nest_parts(
    db: Session,
    *,
    company_id: int,
    parse: NestReportParse,
    unit_part_id: Optional[int],
    decisions: Sequence[Any],
    units: Optional[int],
    label: str,
) -> PlannedNestParts:
    """Resolve one nest's parts rows. Reads only; raises 400 / 404 before anything is written.

    ``decisions`` are ``LaserNestImportPartDecision``-shaped (``row_index``, ``part_id``, ``confirm``).
    """
    if unit_part_id is not None and resolve_unit(db, company_id, unit_part_id) is None:
        raise HTTPException(status_code=404, detail=UNIT_NOT_FOUND_DETAIL)
    by_index = {row.row_index: row for row in parse.rows}
    seen: set[int] = set()
    for decision in decisions:
        if decision.row_index in seen:
            raise HTTPException(
                status_code=400, detail=f"Nest {label}: parts row {decision.row_index} is decided twice."
            )
        seen.add(decision.row_index)
        if decision.row_index not in by_index:
            raise HTTPException(
                status_code=400,
                detail=f"Nest {label}: the PDF's parts table has no row {decision.row_index}. Preview the package "
                "again.",
            )
    result = match_nests(
        db,
        company_id=company_id,
        nests=[NestMatchInput(key=label, job=parse.job, rows=parse.rows)],
        unit_part_id=unit_part_id,
    )
    nest_result = result["nests"][label]
    matches: Dict[int, RowMatch] = {match.row_index: match for match in nest_result["_matches"]}
    unit = nest_result["unit"]
    resolved_unit_id = unit["part_id"] if unit else None
    lines = unit_bom_lines(db, company_id, resolved_unit_id) if resolved_unit_id is not None else []
    decided = {decision.row_index: decision for decision in decisions}
    checked_parts: Dict[int, bool] = {}

    planned: List[PlannedNestPart] = []
    for row in parse.rows:
        match = matches[row.row_index]
        decision = decided.get(row.row_index)
        flags = list(match.flags)
        if decision is None:
            planned.append(
                PlannedNestPart(
                    row=row,
                    unit_part_id=resolved_unit_id,
                    part_id=match.part_id,
                    bom_item_id=match.bom_item_id,
                    match_source=NestPartMatchSource.PARSED.value,
                    status=match.status,
                    flags=flags,
                )
            )
            continue
        if decision.part_id is None:
            planned.append(
                PlannedNestPart(
                    row=row,
                    unit_part_id=resolved_unit_id,
                    part_id=None,
                    bom_item_id=None,
                    match_source=NestPartMatchSource.MANUAL.value,
                    status=NestPartStatus.UNMATCHED.value,
                    flags=flags,
                )
            )
            continue
        if decision.part_id not in checked_parts:
            checked_parts[decision.part_id] = _live_part(db, company_id, decision.part_id) is not None
        if not checked_parts[decision.part_id]:
            raise HTTPException(status_code=404, detail=PART_NOT_FOUND_DETAIL)
        if decision.part_id == match.part_id:
            source, bom_item_id = NestPartMatchSource.PARSED.value, match.bom_item_id
        else:
            line = _line_for_part(lines, decision.part_id)
            source, bom_item_id = NestPartMatchSource.MANUAL.value, line.id if line is not None else None
        planned.append(
            PlannedNestPart(
                row=row,
                unit_part_id=resolved_unit_id,
                part_id=decision.part_id,
                bom_item_id=bom_item_id,
                match_source=source,
                status=NestPartStatus.CONFIRMED.value if decision.confirm else NestPartStatus.PROPOSED.value,
                flags=flags,
            )
        )
    return PlannedNestParts(
        rows=planned,
        runs=parse.runs,
        unit_part_id=resolved_unit_id,
        units=units,
        warnings=list(parse.warnings) + list(nest_result["warnings"]),
    )


PART_GONE_SINCE_PLAN_DETAIL = (
    "A part confirmed for a laser nest parts row was deleted while the import ran. Preview the package again."
)


def assert_confirmed_parts_still_live(db: Session, planned: PlannedNestParts, *, company_id: int) -> None:
    """409 when a part the planner CONFIRMED stopped being live after :func:`plan_nest_parts` ran.

    The plan is validated before the import's transaction; this re-reads, inside it, the parts
    the confirmations name, so a part soft-deleted in between is never linked as confirmed.
    """
    part_ids = {
        row.part_id for row in planned.rows if row.status == NestPartStatus.CONFIRMED.value and row.part_id is not None
    }
    if not part_ids:
        return
    live = {
        part_id
        for (part_id,) in db.query(Part.id)
        .filter(Part.company_id == company_id, Part.id.in_(part_ids), Part.is_deleted == False)  # noqa: E712
        .all()
    }
    if part_ids - live:
        raise HTTPException(status_code=409, detail=PART_GONE_SINCE_PLAN_DETAIL)


def write_nest_parts(
    db: Session,
    *,
    nest: LaserNest,
    planned: Iterable[PlannedNestPart],
    runs: Optional[int],
    company_id: int,
    user_id: Optional[int],
    now: Optional[datetime] = None,
) -> List[LaserNestPart]:
    """Insert one ``laser_nest_parts`` row per planned row. Flushes."""
    stamp = now or datetime.utcnow()
    rows: List[LaserNestPart] = []
    for item in planned:
        confirmed = item.status == NestPartStatus.CONFIRMED.value
        link = LaserNestPart(
            company_id=company_id,
            laser_nest_id=nest.id,
            row_index=item.row.row_index,
            part_id=item.part_id,
            unit_part_id=item.unit_part_id,
            bom_item_id=item.bom_item_id,
            find_number=item.row.find_number,
            find_flags=list(dict.fromkeys(item.flags)),
            reference_raw=item.row.reference_raw,
            sheet_qty=item.row.sheet_qty,
            total_qty=item.row.total_qty,
            missing_qty=item.row.missing_qty,
            runs_at_parse=runs,
            stated_qty_per_unit=item.row.stated_qty_per_unit,
            match_source=item.match_source,
            status=item.status,
            confirmed_by=user_id if confirmed else None,
            confirmed_at=stamp if confirmed else None,
            created_by=user_id,
            created_at=stamp,
            updated_at=stamp,
            version=1,
        )
        db.add(link)
        rows.append(link)
    db.flush()
    return rows


def _nest_work_order(nest: LaserNest) -> Any:
    operation = getattr(nest, "operation", None)
    if operation is not None and getattr(operation, "work_order", None) is not None:
        return operation.work_order
    package = getattr(nest, "package", None)
    return getattr(package, "child_work_order", None) if package is not None else None


def nest_part_record(
    nest: LaserNest,
    link: LaserNestPart,
    *,
    event: NestPartRecordEvent,
    company_id: int,
    created_by: Optional[int],
    work_order: Any = None,
    now: Optional[datetime] = None,
) -> LaserNestPartRecord:
    """One ledger row snapshotting ``link`` on ``nest`` (and its work order) at this moment."""
    work_order = work_order if work_order is not None else _nest_work_order(nest)
    return LaserNestPartRecord(
        company_id=company_id,
        event=event.value,
        laser_nest_id=nest.id,
        work_order_id=getattr(work_order, "id", None),
        work_order_number=getattr(work_order, "work_order_number", None),
        unit_number=getattr(work_order, "unit_number", None),
        cnc_number=nest.cnc_number,
        nest_label=(nest.cnc_number or nest.nest_name or f"#{nest.id}")[:255],
        nest_revision_label=nest.revision,
        document_id=nest.document_id,
        part_id=link.part_id,
        unit_part_id=link.unit_part_id,
        find_number=link.find_number,
        reference_raw=link.reference_raw,
        sheet_qty=link.sheet_qty,
        total_qty=link.total_qty,
        missing_qty=link.missing_qty,
        planned_runs=nest.planned_runs,
        completed_runs=float(nest.completed_runs or 0),
        link_confirmed_by=link.confirmed_by,
        link_confirmed_at=link.confirmed_at,
        created_by=created_by,
        created_at=now or datetime.utcnow(),
    )


def confirmed_links(db: Session, nest: LaserNest, company_id: int) -> List[LaserNestPart]:
    return (
        db.query(LaserNestPart)
        .filter(
            LaserNestPart.company_id == company_id,
            LaserNestPart.laser_nest_id == nest.id,
            LaserNestPart.status == NestPartStatus.CONFIRMED.value,
        )
        .order_by(LaserNestPart.row_index)
        .all()
    )


def record_confirmed_links(
    db: Session,
    nests: Iterable[LaserNest],
    *,
    event: NestPartRecordEvent,
    company_id: int,
    created_by: Optional[int],
    work_order: Any = None,
) -> List[LaserNestPartRecord]:
    """Write one ledger row per CONFIRMED link on ``nests``. Flushes. Call BEFORE the delete."""
    now = datetime.utcnow()
    records: List[LaserNestPartRecord] = []
    for nest in nests:
        for link in confirmed_links(db, nest, company_id):
            record = nest_part_record(
                nest,
                link,
                event=event,
                company_id=company_id,
                created_by=created_by,
                work_order=work_order,
                now=now,
            )
            db.add(record)
            records.append(record)
    if records:
        db.flush()
    return records


def record_import_superseded_links(
    db: Session, *, child_work_order: Any, company_id: int, created_by: Optional[int]
) -> List[LaserNestPartRecord]:
    """Ledger every CONFIRMED link on the nests a package re-import of ``child_work_order`` will
    wipe (``superseded_by_import``). Flushes. The import route calls this BEFORE it takes the
    global audit-chain lock: each ledger insert takes key-share locks on document / part / user
    rows this transaction did not create, and taking those while holding the chain lock would
    deadlock against a concurrent delete that locks the row first and then audits."""
    from app.models.laser_nest import LaserNestPackage

    packages = (
        db.query(LaserNestPackage)
        .filter(
            LaserNestPackage.company_id == company_id,
            LaserNestPackage.child_work_order_id == child_work_order.id,
        )
        .all()
    )
    return record_confirmed_links(
        db,
        [nest for package in packages for nest in package.nests],
        event=NestPartRecordEvent.SUPERSEDED_BY_IMPORT,
        company_id=company_id,
        created_by=created_by,
        work_order=child_work_order,
    )


def clear_nest_parts(
    db: Session,
    nest: LaserNest,
    *,
    event: NestPartRecordEvent,
    company_id: int,
    created_by: Optional[int],
    work_order: Any = None,
) -> tuple[List[LaserNestPartRecord], int]:
    """Record the nest's confirmed links (``event``), then delete every row. Returns ``(records, removed)``."""
    records = record_confirmed_links(
        db, [nest], event=event, company_id=company_id, created_by=created_by, work_order=work_order
    )
    rows = db.query(LaserNestPart).filter(
        LaserNestPart.company_id == company_id, LaserNestPart.laser_nest_id == nest.id
    )
    removed = 0
    for row in rows.all():
        if row in nest.parts:
            nest.parts.remove(row)
        db.delete(row)
        removed += 1
    db.flush()
    return records, removed


def parts_summary(rows: Sequence[LaserNestPart]) -> List[Dict[str, Any]]:
    """The audit row's view of a nest's parts (no raw reference text beyond the row's own)."""
    return [
        {
            "row_index": row.row_index,
            "find_number": row.find_number,
            "part_id": row.part_id,
            "bom_item_id": row.bom_item_id,
            "status": row.status,
            "match_source": row.match_source,
            "sheet_qty": row.sheet_qty,
            "total_qty": row.total_qty,
        }
        for row in rows
    ]


def audit_nest_parts(
    audit: AuditService,
    *,
    nest: LaserNest,
    rows: Sequence[LaserNestPart],
    source: str,
    extra: Optional[Dict[str, Any]] = None,
    required: bool = False,
) -> None:
    """One audit row for a nest's freshly written parts. REQUIRED when any row is confirmed, or
    when the caller asks (``required``, the backfill commit: every backfill is a planner's
    decision) -- ``AuditWriteError`` propagates and the caller rolls back; best-effort otherwise."""
    if not rows:
        return
    confirmed = [row for row in rows if row.status == NestPartStatus.CONFIRMED.value]
    label = nest.cnc_number or nest.nest_name or f"#{nest.id}"
    kwargs = {
        "resource_id": nest.id,
        "resource_identifier": label,
        "description": f"Recorded {len(rows)} parts-table rows on laser nest {label} ({len(confirmed)} confirmed)",
        "new_values": {"parts": parts_summary(rows)},
        "extra_data": {
            "source": source,
            "laser_nest_id": nest.id,
            "row_count": len(rows),
            "confirmed_count": len(confirmed),
            **(extra or {}),
        },
    }
    if confirmed or required:
        audit.log_required(action="CREATE", resource_type=NEST_PART_AUDIT_RESOURCE, **kwargs)
    else:
        audit.log(action="CREATE", resource_type=NEST_PART_AUDIT_RESOURCE, **kwargs)


def record_new_confirmations(
    db: Session,
    rows: Sequence[LaserNestPart],
    *,
    nest: LaserNest,
    company_id: int,
    created_by: Optional[int],
    work_order: Any = None,
) -> List[LaserNestPartRecord]:
    """``confirmed`` ledger rows for links confirmed just now. Flushes."""
    now = datetime.utcnow()
    records = [
        nest_part_record(
            nest,
            row,
            event=NestPartRecordEvent.CONFIRMED,
            company_id=company_id,
            created_by=created_by,
            work_order=work_order,
            now=now,
        )
        for row in rows
        if row.status == NestPartStatus.CONFIRMED.value
    ]
    for record in records:
        db.add(record)
    if records:
        db.flush()
    return records


def has_confirmed_links_on_work_order(db: Session, *, work_order_id: int, company_id: int) -> bool:
    """True when any nest of a package on this laser work order carries a CONFIRMED part link."""
    from app.models.laser_nest import LaserNestPackage

    return (
        db.query(LaserNestPart.id)
        .join(LaserNest, LaserNest.id == LaserNestPart.laser_nest_id)
        .join(LaserNestPackage, LaserNestPackage.id == LaserNest.package_id)
        .filter(
            LaserNestPart.company_id == company_id,
            LaserNestPart.status == NestPartStatus.CONFIRMED.value,
            LaserNest.company_id == company_id,
            LaserNestPackage.company_id == company_id,
            LaserNestPackage.child_work_order_id == work_order_id,
        )
        .first()
        is not None
    )


# --------------------------------------------------------------------------- #
# Preview (pure reads)
# --------------------------------------------------------------------------- #
CNC_MISMATCH_FLAG = "cnc_mismatch"


def _cnc_key(value: Optional[str]) -> str:
    return "".join((value or "").split()).upper()


def parts_table_preview_dict(parse: NestReportParse, extracted_cnc: Optional[str]) -> Dict[str, Any]:
    """The preview's ``parts_table`` value: the parse, plus the CNC cross-check.

    The CNC number printed in the parts table's header must equal the one the row carries
    (AI / filename). A difference is a loud warning, never a silent pick: one of them is wrong,
    and the planner decides which.
    """
    data = parse.as_dict()
    mismatch = bool(parse.cnc_number and extracted_cnc and _cnc_key(parse.cnc_number) != _cnc_key(extracted_cnc))
    data["cnc_mismatch"] = mismatch
    if mismatch:
        data["warnings"] = [
            f"The nest report prints CNC {parse.cnc_number}, but this row reads CNC {extracted_cnc}. "
            "Check which one is right before importing.",
            *data["warnings"],
        ]
    return data


def rows_from_dicts(rows: Sequence[Dict[str, Any]]) -> List[NestPartRow]:
    return [
        NestPartRow(
            row_index=int(row["row_index"]),
            label_no=int(row.get("label_no") or row["row_index"]),
            reference_raw=str(row["reference_raw"]),
            find_number=row.get("find_number"),
            flags=tuple(row.get("flags") or ()),
            description=row.get("description"),
            stated_qty_per_unit=row.get("stated_qty_per_unit"),
            sheet_qty=int(row.get("sheet_qty") or 0),
            total_qty=int(row.get("total_qty") or 0),
            missing_qty=int(row.get("missing_qty") or 0),
            weight_raw=str(row.get("weight_raw") or ""),
            dim_x_raw=str(row.get("dim_x_raw") or ""),
            dim_y_raw=str(row.get("dim_y_raw") or ""),
            qty_per_run=row.get("qty_per_run"),
        )
        for row in rows
    ]


def merge_matches(rows: Sequence[Dict[str, Any]], nest_result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Row dicts with the matcher's proposal fields folded in (shallow copies)."""
    by_index = {match["row_index"]: match for match in nest_result["rows"]}
    merged: List[Dict[str, Any]] = []
    for row in rows:
        out = dict(row)
        match = by_index.get(row["row_index"])
        if match is not None:
            for key in ("status", "part_id", "bom_item_id", "part_number", "part_name", "reason", "candidates"):
                out[key] = match[key]
            out["flags"] = list(dict.fromkeys(match["flags"]))
        merged.append(out)
    return merged


def annotate_preview_parts(
    db: Session, *, company_id: int, nests: Sequence[Dict[str, Any]], units: Optional[int] = None
) -> tuple[List[Dict[str, Any]], List[str]]:
    """Fold the matcher's proposals into each preview row's ``parts_table``. Reads only.

    Returns ``(rows, quantity_warnings)``; rows without a parts table pass through unchanged
    (the same dict objects).
    """
    inputs = [
        NestMatchInput(
            key=str(nest.get("source_file") or index),
            job=nest["parts_table"].get("job"),
            rows=rows_from_dicts(nest["parts_table"].get("rows") or []),
        )
        for index, nest in enumerate(nests)
        if nest.get("parts_table")
    ]
    if not inputs:
        return list(nests), []
    result = match_nests(db, company_id=company_id, nests=inputs, units=units)
    out: List[Dict[str, Any]] = []
    for index, nest in enumerate(nests):
        table = nest.get("parts_table")
        if not table:
            out.append(nest)
            continue
        nest_result = result["nests"][str(nest.get("source_file") or index)]
        new_table = dict(table)
        new_table["rows"] = merge_matches(table.get("rows") or [], nest_result)
        new_table["unit"] = nest_result["unit"]
        new_table["unit_candidates"] = nest_result["unit_candidates"]
        new_table["warnings"] = list(table.get("warnings") or []) + list(nest_result["warnings"])
        row = dict(nest)
        row["parts_table"] = new_table
        out.append(row)
    return out, list(result["quantity_warnings"])


# --------------------------------------------------------------------------- #
# Plan snapshot carry (duplicate / template use)
# --------------------------------------------------------------------------- #
CARRY_PDF_CHANGED = "pdf_changed"
CARRY_BOM_CHANGED = "bom_changed"
CARRY_UNIT_GONE = "unit_not_available"
CARRY_PART_GONE = "part_not_available"
CARRY_API_TOKEN = "api_token"
CARRY_PDF_NOT_VISIBLE = "pdf_not_visible"


def _exact_line(lines: Sequence[BOMItem], find_number: Optional[str]) -> Optional[BOMItem]:
    key = (find_number or "").strip().upper()
    if not key:
        return None
    hits = [
        line
        for line in lines
        if (line.find_number or "").strip().upper() == key
        and line.component_part is not None
        and not getattr(line.component_part, "is_deleted", False)
    ]
    return hits[0] if len(hits) == 1 else None


def carry_plan_nest_parts(
    db: Session,
    *,
    plan_nest: Any,
    new_nest: LaserNest,
    new_work_order: Any,
    company_id: int,
    user_id: Optional[int],
    audit: AuditService,
) -> List[Any]:
    """Write a captured nest's parts rows onto its copy. Returns the changes to report.

    Owner decision Q3: a captured CONFIRMED link stays confirmed only when the new nest carries
    the same PDF the row was read from AND the find number still resolves (exact, unique) to the
    same component on the unit's LIVE BOM. Then it is re-stamped as this builder's confirmation
    (``match_source`` ``copied``), gets its own ``confirmed`` ledger row and a REQUIRED audit row.
    Otherwise it lands ``proposed`` and is reported. A captured part that is no longer live
    lands ``unmatched`` and is reported. A standing API token never confirms, so its builds
    land every confirmed row ``proposed`` (reported as ``api_token``). A builder who may not open
    the nest's PDF (document visibility) never becomes the recorded confirmer of what it cuts, so
    those rows land ``proposed`` too (reported as ``pdf_not_visible``). The captured confirmer
    (when the snapshot carries one) is kept on the audit row as ``carried_confirmations``.
    """
    from app.core.credentials import is_api_token_credential
    from app.models.document import Document
    from app.schemas.work_order import WorkOrderDuplicateNestPartChange
    from app.services.document_access import can_view_document

    label = (plan_nest.cnc_number or plan_nest.nest_name or f"#{plan_nest.source_nest_id}")[:255]
    builder = getattr(audit, "user", None)
    token_builder = is_api_token_credential(builder)
    nest_document = getattr(new_nest, "document", None)
    if nest_document is None and new_nest.document_id is not None:
        nest_document = (
            db.query(Document).filter(Document.company_id == company_id, Document.id == new_nest.document_id).first()
        )
    pdf_visible = can_view_document(builder, nest_document)
    unit_ids = {row.unit_part_id for row in plan_nest.parts if row.unit_part_id is not None}
    live_units = {unit_id for unit_id in unit_ids if resolve_unit(db, company_id, unit_id) is not None}
    lines_by_unit = {unit_id: unit_bom_lines(db, company_id, unit_id) for unit_id in live_units}
    part_ids = {row.part_id for row in plan_nest.parts if row.part_id is not None}
    live_parts = {
        part_id
        for (part_id,) in db.query(Part.id)
        .filter(Part.company_id == company_id, Part.id.in_(part_ids), Part.is_deleted == False)  # noqa: E712
        .all()
    }
    now = datetime.utcnow()
    changes: List[Any] = []
    carried: List[Dict[str, Any]] = []
    rows: List[LaserNestPart] = []
    for captured in sorted(plan_nest.parts, key=lambda row: row.row_index):
        unit_id = captured.unit_part_id if captured.unit_part_id in live_units else None
        lines = lines_by_unit.get(unit_id, []) if unit_id is not None else []
        line = _exact_line(lines, captured.find_number)
        status = captured.status
        part_id = captured.part_id
        reason: Optional[str] = None
        if part_id is not None and part_id not in live_parts:
            status, part_id, reason = NestPartStatus.UNMATCHED.value, None, CARRY_PART_GONE
        elif status == NestPartStatus.CONFIRMED.value:
            if token_builder:
                reason = CARRY_API_TOKEN
            elif captured.document_id is None or captured.document_id != new_nest.document_id:
                reason = CARRY_PDF_CHANGED
            elif not pdf_visible:
                reason = CARRY_PDF_NOT_VISIBLE
            elif captured.unit_part_id is not None and unit_id is None:
                reason = CARRY_UNIT_GONE
            elif line is None or line.component_part_id != part_id:
                reason = CARRY_BOM_CHANGED
            if reason is not None:
                status = NestPartStatus.PROPOSED.value
        if status == NestPartStatus.UNMATCHED.value:
            part_id = None
        confirmed = status == NestPartStatus.CONFIRMED.value
        bom_item_id = (
            line.id if line is not None and part_id is not None and line.component_part_id == part_id else None
        )
        link = LaserNestPart(
            company_id=company_id,
            laser_nest_id=new_nest.id,
            row_index=captured.row_index,
            part_id=part_id,
            unit_part_id=unit_id,
            bom_item_id=bom_item_id,
            find_number=captured.find_number,
            find_flags=list(captured.find_flags),
            reference_raw=captured.reference_raw,
            sheet_qty=captured.sheet_qty,
            total_qty=captured.total_qty,
            missing_qty=captured.missing_qty,
            runs_at_parse=captured.runs_at_parse,
            stated_qty_per_unit=captured.stated_qty_per_unit,
            match_source=NestPartMatchSource.COPIED.value,
            status=status,
            confirmed_by=user_id if confirmed else None,
            confirmed_at=now if confirmed else None,
            created_by=user_id,
            created_at=now,
            updated_at=now,
            version=1,
        )
        db.add(link)
        rows.append(link)
        if confirmed:
            carried.append(
                {
                    "row_index": captured.row_index,
                    "source_confirmed_by": captured.confirmed_by,
                    "source_confirmed_at": captured.confirmed_at.isoformat() if captured.confirmed_at else None,
                }
            )
        if reason is not None:
            changes.append(
                WorkOrderDuplicateNestPartChange(
                    source_nest_id=plan_nest.source_nest_id,
                    nest_label=label,
                    row_index=captured.row_index,
                    find_number=captured.find_number,
                    part_id=captured.part_id,
                    status=status,
                    reason=reason,
                )
            )
    db.flush()
    record_new_confirmations(
        db, rows, nest=new_nest, company_id=company_id, created_by=user_id, work_order=new_work_order
    )
    audit_nest_parts(
        audit,
        nest=new_nest,
        rows=rows,
        source="work_order_duplicate",
        extra={
            "source_nest_id": plan_nest.source_nest_id,
            "work_order_id": getattr(new_work_order, "id", None),
            "changes": [change.model_dump() for change in changes],
            "carried_confirmations": carried,
        },
    )
    return changes


# --------------------------------------------------------------------------- #
# A planner's decision on one stored row (PUT /laser-nests/parts/{nest_part_id})
# --------------------------------------------------------------------------- #
NEST_PART_NOT_FOUND_DETAIL = "Laser nest parts row not found."
NEST_PART_STALE_DETAIL = (
    "This laser nest parts row was changed by someone else since you loaded it. Reload the list and decide again."
)
NEST_PART_CONFIRMED_DETAIL = (
    "This laser nest parts row is already confirmed. A confirmed link changes only when the nest is replaced or "
    "re-imported, so its record is kept."
)


def assign_nest_part(
    db: Session,
    *,
    nest_part_id: int,
    company_id: int,
    user_id: Optional[int],
    part_id: Optional[int],
    confirm: bool,
    version: int,
    audit: AuditService,
) -> tuple[LaserNest, LaserNestPart]:
    """Record a planner's decision on one stored parts-table row. Flushes, never commits.

    Refusals, all before the first write: **404** when the row is not on a live nest of a live work
    order of the company, or when ``part_id`` is not a live part of the company; **409** when the
    row is already CONFIRMED (un-confirming would destroy a confirmed link with no ledger event to
    record it -- a replacement or re-import is the door) or when ``version`` is stale.

    ``part_id`` null -> ``unmatched``; a part -> ``proposed``, or ``confirmed`` with ``confirm``
    (stamped, plus a ``confirmed`` ledger row). Like the import, any live part of the company may
    be picked (the planner decides; nothing is matched by number or description); ``bom_item_id``
    is the unit's one BOM line for that part, else null. A pick equal to the row's current part
    keeps its ``match_source``; any other pick is ``manual``. An unchanged decision writes nothing.

    Lock order: the row lock first, then the ledger insert (key-share locks on part / document /
    user rows), and the REQUIRED audit row (the global chain lock) last.
    """
    from app.services.laser_nest_parts_read_service import live_nest_or_none

    located = (
        db.query(LaserNestPart.laser_nest_id)
        .filter(LaserNestPart.company_id == company_id, LaserNestPart.id == nest_part_id)
        .first()
    )
    nest = live_nest_or_none(db, company_id, located.laser_nest_id) if located is not None else None
    if nest is None:
        raise HTTPException(status_code=404, detail=NEST_PART_NOT_FOUND_DETAIL)
    row = (
        db.query(LaserNestPart)
        .filter(
            LaserNestPart.company_id == company_id,
            LaserNestPart.id == nest_part_id,
            LaserNestPart.laser_nest_id == nest.id,
        )
        .populate_existing()
        .with_for_update()
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail=NEST_PART_NOT_FOUND_DETAIL)
    if row.status == NestPartStatus.CONFIRMED.value:
        raise HTTPException(status_code=409, detail=NEST_PART_CONFIRMED_DETAIL)
    if row.version != version:
        raise HTTPException(status_code=409, detail=NEST_PART_STALE_DETAIL)
    if part_id is not None and _live_part(db, company_id, part_id) is None:
        raise HTTPException(status_code=404, detail=PART_NOT_FOUND_DETAIL)

    if part_id is None:
        new_status = NestPartStatus.UNMATCHED.value
    elif confirm:
        new_status = NestPartStatus.CONFIRMED.value
    else:
        new_status = NestPartStatus.PROPOSED.value
    if part_id == row.part_id and new_status == row.status:
        return nest, row

    old_values = {
        "part_id": row.part_id,
        "bom_item_id": row.bom_item_id,
        "status": row.status,
        "match_source": row.match_source,
        "version": row.version,
    }
    was_ai = row.match_source == NestPartMatchSource.AI.value
    if part_id is None:
        bom_item_id, source = None, NestPartMatchSource.MANUAL.value
    else:
        if part_id == row.part_id:
            bom_item_id, source = row.bom_item_id, row.match_source
        else:
            lines = unit_bom_lines(db, company_id, row.unit_part_id) if row.unit_part_id is not None else []
            line = _line_for_part(lines, part_id)
            bom_item_id, source = (line.id if line is not None else None), NestPartMatchSource.MANUAL.value
    now = datetime.utcnow()
    row.part_id = part_id
    row.bom_item_id = bom_item_id
    row.match_source = source
    row.status = new_status
    if new_status == NestPartStatus.CONFIRMED.value:
        row.confirmed_by = user_id
        row.confirmed_at = now
    row.version = (row.version or 1) + 1
    row.updated_at = now
    db.flush()

    if new_status == NestPartStatus.CONFIRMED.value:
        record_new_confirmations(db, [row], nest=nest, company_id=company_id, created_by=user_id)

    label = nest.cnc_number or nest.nest_name or f"#{nest.id}"
    audit.log_required(
        action="UPDATE",
        resource_type=NEST_PART_AUDIT_RESOURCE,
        resource_id=row.id,
        resource_identifier=f"{label} row {row.row_index}",
        description=f"Set laser nest {label} parts row {row.row_index} to {new_status}",
        old_values=old_values,
        new_values={
            "part_id": row.part_id,
            "bom_item_id": row.bom_item_id,
            "status": row.status,
            "match_source": row.match_source,
            "version": row.version,
        },
        extra_data={
            # PR 6d: a decision on a row the AI read (its stored match_source was ``ai``) is recorded
            # as ``source: ai`` so an AI-originated link stays attributable through its confirmation.
            "source": NestPartMatchSource.AI.value if was_ai else "worklist",
            "laser_nest_id": nest.id,
            "row_index": row.row_index,
            "find_number": row.find_number,
            **({"decided_in": "worklist"} if was_ai else {}),
        },
    )
    return nest, row


def nest_has_parts_rows(db: Session, laser_nest_id: int, company_id: int) -> bool:
    """True when the nest carries any ``laser_nest_parts`` row (any status)."""
    return (
        db.query(LaserNestPart.id)
        .filter(LaserNestPart.company_id == company_id, LaserNestPart.laser_nest_id == laser_nest_id)
        .first()
        is not None
    )
