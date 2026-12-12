"""A part's audited change history: the part, its revisions, its BOM and BOM lines, its routings
and their steps, and its documents. Pure read over ``audit_logs``; never writes.

What a row may say (owner decision 2026-12-10: visible to anyone who can open the part):

* a fixed title per (resource type, action), and the NAMES of the changed fields from a
  reviewed allowlist -- never an old or new value, a reason, a description, the
  ``resource_identifier`` (it embeds part / document numbers and reasons), an email, an IP, or
  any cost / price / rate / note / instruction field, not even as a name;
* changed fields come from ``extra_data["changes"]`` -- ``log_update`` stores FULL model dicts
  in old/new values, so their keys would mark every column as changed. ``new_values`` keys are
  read only for the small explicit writers (status change, access-level change, revision bump);
* a document row the reader may not open is DROPPED in SQL, before the limit (a deleted
  document by its last known level), so neither a page's size nor its cursor reveals one;
* a line on another assembly's BOM that uses this part as a component reads
  "Used in <parent part number>: ..." -- the part numbers Where Used shows the same readers,
  except that history also names a parent whose BOM or part has since been deleted (a
  historical record keeps naming who it named; Where Used lists live parents only).

Two sources share the engine's ``(timestamp, source, id)`` keyset. The audit source's category is
a SQL ``CASE`` evaluated before the limit. The change-log source (PR 4a, category ``change_log``)
reads ``part_change_events`` for every entry whose part OR component part is this part -- the
event kind (recorded / edited / responded / verified / withdrawn / superseded / implemented), the
entry's kind and, for an edit, the reviewed NAMES of the edited fields. Never the entry's title,
description, response, reason, unit number or ``CL-`` label: those are values, and this tab is
open to every role. An entry on another part that uses this one as a component reads
"On <part number>: ...", the numbers Where Used already shows.
"""

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from fastapi import HTTPException
from sqlalchemy import String, and_, case, cast, false, literal, or_, select

from app.db.tenant_filter import tenant_query
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.document import Document
from app.models.part import Part
from app.models.part_change import (
    EVENT_EDITED,
    EVENT_IMPORTED,
    EVENT_RECONFIRMED,
    EVENT_RECORDED,
    EVENT_RESPONDED,
    EVENT_STATUS_CHANGED,
    EVENT_VERIFIED,
    EVENT_WITHDRAWN,
    KIND_ENGINEERING_CHANGE,
    KIND_FLOOR_SUGGESTION,
    STATUS_APPROVED,
    STATUS_IMPLEMENTED,
    STATUS_NEEDS_RECONFIRMATION,
    STATUS_REJECTED,
    STATUS_SUPERSEDED,
    STATUS_UNDER_REVIEW,
    PartChangeEntry,
    PartChangeEvent,
)
from app.models.routing import Routing, RoutingOperation
from app.services.document_access import document_audit_visibility_clause
from app.services.entity_timeline import (
    TimelineSource,
    actor_in_tenant,
    changed_field_names,
    check_window,
    decode_cursor,
    run_timeline,
)

PART_NOT_FOUND_DETAIL = "Part not found"
REVISION_BUMP_EVENT = "part_revision_bump"

# ``material`` rows are a part's own rows too: the materials router creates and deletes the same
# ``parts`` rows under that resource type.
PART_RESOURCE_TYPES = ("part", "material")
BOM_RESOURCE_TYPES = ("bom", "bom_line")
ROUTING_RESOURCE_TYPES = ("routing", "routing_operation")

# Reviewed field NAMES per record kind, mapped to the label shown. Anything absent -- every
# cost / price / rate, customer name and customer part number, inspection requirements, notes,
# installation notes, instructions, outside cost -- is never listed, even by name.
PART_FIELDS = {
    "part_number": "part number",
    "revision": "revision",
    "name": "name",
    "description": "description",
    "part_type": "type",
    "status": "status",
    "is_active": "active",
    "unit_of_measure": "unit of measure",
    "is_critical": "critical flag",
    "drawing_number": "drawing number",
    "backflush_components": "backflush",
    "customer_id": "customer link",
    "customer_supplied": "customer supplied",
}
BOM_FIELDS = {"status": "status", "revision": "revision", "is_active": "active", "effective_date": "effective date"}
BOM_LINE_FIELDS = {
    "quantity": "quantity",
    "item_number": "item number",
    "find_number": "find #",
    "sourcing": "sourcing",
    "splice_group": "splice group",
    "scrap_factor": "scrap factor",
    "component_part_id": "component",
    "unit_of_measure": "unit of measure",
}
ROUTING_FIELDS = {
    "status": "status",
    "revision": "revision",
    "name": "name",
    "sequence": "sequence",
    "operation_number": "operation #",
    "work_center_id": "work center",
    "setup_hours": "time standards",
    "run_hours_per_unit": "time standards",
}
DOCUMENT_FIELDS = {"access_level": "access level", "revision": "revision", "status": "status"}

FIELDS_BY_RESOURCE = {
    "part": PART_FIELDS,
    "material": PART_FIELDS,
    "bom": BOM_FIELDS,
    "bom_line": BOM_LINE_FIELDS,
    "routing": ROUTING_FIELDS,
    "routing_operation": ROUTING_FIELDS,
    "document": DOCUMENT_FIELDS,
}

SOURCE_LABELS = {
    "part": "Part",
    "material": "Part",
    "bom": "BOM",
    "bom_line": "BOM line",
    "routing": "Routing",
    "routing_operation": "Routing step",
    "document": "Document",
}

# Actions whose small, explicit ``new_values`` name exactly what changed (no ``changes`` diff).
NEW_VALUES_ACTIONS = frozenset({"STATUS_CHANGE", "RESTORE", "ACCESS_LEVEL_CHANGE"})

FALLBACK_TITLE = "Recorded change"

TITLES = {
    ("part", "CREATE"): "Part created",
    ("part", "UPDATE"): "Part updated",
    ("part", "DELETE"): "Part deleted",
    ("part", "RESTORE"): "Part restored",
    ("bom", "CREATE"): "BOM created",
    ("bom", "UPDATE"): "BOM updated",
    ("bom", "DELETE"): "BOM deleted",
    ("bom", "RESTORE"): "BOM restored",
    ("bom_line", "CREATE"): "BOM line added",
    ("bom_line", "UPDATE"): "BOM line changed",
    ("bom_line", "DELETE"): "BOM line removed",
    ("routing", "CREATE"): "Routing created",
    ("routing_operation", "CREATE"): "Routing step added",
    ("routing_operation", "UPDATE"): "Routing step changed",
    ("routing_operation", "DELETE"): "Routing step removed",
    ("document", "CREATE"): "Document uploaded",
    ("document", "UPDATE"): "Document attached to a work order",
    ("document", "ACCESS_LEVEL_CHANGE"): "Document access level changed",
    ("document", "DELETE"): "Document deleted",
}
STATUS_TITLES = {
    ("bom", "released"): "BOM released",
    ("bom", "draft"): "BOM unreleased",
    ("routing", "released"): "Routing released",
}
COMPONENT_LINE_VERBS = {"CREATE": "line added", "UPDATE": "line changed", "DELETE": "line removed"}

CHANGE_LOG_CATEGORY = "change_log"
CHANGE_LOG_SOURCE = "change_event"
# Reviewed NAMES of the change-log fields an edit may touch (``part_change_service.LINK_FIELDS``).
CHANGE_LOG_FIELDS = {
    "title": "title",
    "description": "description",
    "bom_item_id": "BOM line",
    "find_number": "BOM line",
    "component_part_id": "BOM line",
    "laser_nest_id": "laser nest",
    "laser_nest_revision_id": "laser nest",
    "document_id": "document",
    "work_order_id": "work order",
    "unit_number": "unit",
    "eco_id": "ECO",
    "scope": "scope",
    "occurred_on": "date",
}
CHANGE_KIND_NOUNS = {KIND_ENGINEERING_CHANGE: "Engineering change", KIND_FLOOR_SUGGESTION: "Floor suggestion"}
CHANGE_LOG_FALLBACK_NOUN = "Change-log entry"
RESPONSE_TITLES = {
    STATUS_UNDER_REVIEW: "Floor suggestion under review",
    STATUS_APPROVED: "Floor suggestion approved",
    STATUS_REJECTED: "Floor suggestion rejected",
}


def _event_tag():
    """SQL: ``extra_data ->> 'event'`` (Postgres) / ``JSON_EXTRACT(extra_data, '$."event"')`` (SQLite)."""
    return AuditLog.extra_data["event"].as_string()


def category_expression():
    """SQL CASE giving each audit row its history category. The category filter compares
    against exactly these literals, so a filter can never disagree with the label."""
    return case(
        (
            and_(AuditLog.resource_type.in_(PART_RESOURCE_TYPES), _event_tag() == REVISION_BUMP_EVENT),
            literal("revision"),
        ),
        (AuditLog.resource_type.in_(PART_RESOURCE_TYPES), literal("part")),
        (AuditLog.resource_type.in_(BOM_RESOURCE_TYPES), literal("bom")),
        (AuditLog.resource_type.in_(ROUTING_RESOURCE_TYPES), literal("routing")),
        else_=literal("document"),
    )


def _as_id(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _old_value_text(key: str):
    """``old_values[key]`` as TEXT on every dialect: ``->>`` on Postgres, a CAST of
    ``JSON_EXTRACT`` on SQLite. Compared to stringified ids, never CAST to an integer, so a
    malformed historical value simply fails to match instead of aborting the query."""
    return cast(AuditLog.old_values[key].as_string(), String)


def _id_texts(ids: Iterable[int]) -> List[str]:
    return [str(value) for value in sorted(ids)]


def _deleted_rows(db, company_id: int, resource_type: str, match: Any, keys: Tuple[str, ...] = ()) -> List[Tuple]:
    """``(resource id, *old_values[key] as text)`` of this company's successful hard-DELETE rows
    of one type whose old values point at this part.

    After a hard delete the row's parent survives only in the audit row's ``old_values``. The
    match runs IN SQL (``match`` is a predicate over ``_old_value_text``) and only the id plus the
    named keys are selected, so a page read never loads the company's whole delete history; the
    values are used to MATCH and label a record and never leave this module.

    Matching is by ``resource_id`` alone downstream: Postgres sequences never reuse an id. (The
    SQLite test/local engine can reuse one, which could enrol a later record's rows.)
    """
    columns = [AuditLog.resource_id] + [_old_value_text(key) for key in keys]
    return [
        tuple(row)
        for row in db.query(*columns)
        .filter(
            AuditLog.company_id == company_id,
            AuditLog.resource_type == resource_type,
            AuditLog.action == "DELETE",
            AuditLog.success == "true",
            AuditLog.resource_id.isnot(None),
            match,
        )
        .all()
    ]


def _changed_keys(row: AuditLog) -> List[str]:
    extra = row.extra_data if isinstance(row.extra_data, dict) else {}
    changes = extra.get("changes")
    if isinstance(changes, dict):
        return [key for key in changes if isinstance(key, str)]
    if row.action in NEW_VALUES_ACTIONS or extra.get("event") == REVISION_BUMP_EVENT:
        values = row.new_values if isinstance(row.new_values, dict) else {}
        return [key for key in values if isinstance(key, str)]
    return []


def _new_value(row: AuditLog, key: str) -> Any:
    """A changed field's NEW value, read only to choose a fixed title (never returned)."""
    extra = row.extra_data if isinstance(row.extra_data, dict) else {}
    changes = extra.get("changes")
    if isinstance(changes, dict) and isinstance(changes.get(key), dict):
        return changes[key].get("new")
    values = row.new_values if isinstance(row.new_values, dict) else {}
    return values.get(key)


def _title(row: AuditLog, category: str) -> str:
    resource_type = "part" if row.resource_type in PART_RESOURCE_TYPES else row.resource_type
    action = row.action or ""
    if resource_type == "part" and category == "revision":
        return "Revision changed"
    if resource_type == "part" and action == "UPDATE":
        extra = row.extra_data if isinstance(row.extra_data, dict) else {}
        if "new_part_number" in extra or "old_part_number" in extra:
            return "Part renumbered"
        changed = _changed_keys(row)
        if "is_active" in changed:
            active = _new_value(row, "is_active")
            if active is False:
                return "Part deactivated"
            if active is True:
                return "Part reactivated"
    if action == "STATUS_CHANGE":
        status = _new_value(row, "status")
        title = STATUS_TITLES.get((resource_type, status)) if isinstance(status, str) else None
        if title:
            return title
        if resource_type in ("bom", "routing"):
            return "BOM status changed" if resource_type == "bom" else "Routing status changed"
    return TITLES.get((resource_type, action), FALLBACK_TITLE)


def _detail(row: AuditLog) -> Optional[str]:
    if row.action in ("CREATE", "DELETE"):
        return None
    labels = changed_field_names(_changed_keys(row), FIELDS_BY_RESOURCE.get(row.resource_type, {}))
    return "Updated " + ", ".join(labels) if labels else None


def list_part_history(
    db,
    company_id: int,
    part_id: int,
    *,
    viewer: Any,
    category: Optional[str] = None,
    actor_id: Optional[int] = None,
    start_at: Optional[datetime] = None,
    end_at: Optional[datetime] = None,
    cursor: Optional[str] = None,
    limit: int = 30,
) -> Dict[str, Any]:
    """One page of the part's history, newest first. Same 404 as ``GET /parts/{id}`` (a
    soft-deleted part is served; another company's is not)."""
    part = tenant_query(db, Part, company_id).filter(Part.id == part_id).first()
    if part is None:
        raise HTTPException(404, PART_NOT_FOUND_DETAIL)
    if actor_id is not None and not actor_in_tenant(db, company_id, actor_id):
        return {"items": [], "next_cursor": None}
    after = decode_cursor(cursor)
    check_window(start_at, end_at)

    # Every subselect carries its OWN company predicate: the outer tenant filter on audit_logs
    # does not reach into a subquery.
    bom_ids_q = select(BOM.id).where(BOM.company_id == company_id, BOM.part_id == part.id)
    own_bom_ids: Set[int] = set(db.scalars(bom_ids_q).all())
    routing_ids_q = select(Routing.id).where(Routing.company_id == company_id, Routing.part_id == part.id)
    own_routing_ids: Set[int] = set(db.scalars(routing_ids_q).all())
    live_line_ids_q = select(BOMItem.id).where(
        BOMItem.company_id == company_id,
        or_(BOMItem.bom_id.in_(bom_ids_q), BOMItem.component_part_id == part.id),
    )
    operation_ids_q = select(RoutingOperation.id).where(
        RoutingOperation.company_id == company_id, RoutingOperation.routing_id.in_(routing_ids_q)
    )
    document_ids_q = select(Document.id).where(Document.company_id == company_id, Document.part_id == part.id)

    # Hard-deleted children: their parent survives only in the DELETE row's old values.
    part_text = str(part.id)
    line_match = _old_value_text("component_part_id") == part_text
    if own_bom_ids:
        line_match = or_(_old_value_text("bom_id").in_(_id_texts(own_bom_ids)), line_match)
    deleted_lines: Dict[int, Tuple[Optional[int], Optional[int]]] = {
        line_id: (_as_id(bom_id), _as_id(component_id))
        for line_id, bom_id, component_id in _deleted_rows(
            db, company_id, "bom_line", line_match, ("bom_id", "component_part_id")
        )
    }
    deleted_operations = (
        sorted(
            op_id
            for (op_id,) in _deleted_rows(
                db,
                company_id,
                "routing_operation",
                _old_value_text("routing_id").in_(_id_texts(own_routing_ids)),
            )
        )
        if own_routing_ids
        else []
    )
    deleted_documents = sorted(
        doc_id for (doc_id,) in _deleted_rows(db, company_id, "document", _old_value_text("part_id") == part_text)
    )

    def ids_in(ids: List[int]):
        return AuditLog.resource_id.in_(ids) if ids else false()

    scope = or_(
        and_(AuditLog.resource_type.in_(PART_RESOURCE_TYPES), AuditLog.resource_id == part.id),
        and_(AuditLog.resource_type == "bom", AuditLog.resource_id.in_(bom_ids_q)),
        and_(
            AuditLog.resource_type == "bom_line",
            or_(AuditLog.resource_id.in_(live_line_ids_q), ids_in(sorted(deleted_lines))),
        ),
        and_(AuditLog.resource_type == "routing", AuditLog.resource_id.in_(routing_ids_q)),
        and_(
            AuditLog.resource_type == "routing_operation",
            or_(AuditLog.resource_id.in_(operation_ids_q), ids_in(deleted_operations)),
        ),
        and_(
            AuditLog.resource_type == "document",
            or_(AuditLog.resource_id.in_(document_ids_q), ids_in(deleted_documents)),
        ),
    )
    filters: List[Any] = [AuditLog.success == "true", scope]
    visibility = document_audit_visibility_clause(db, company_id, viewer, deleted_documents)
    if visibility is not None:
        filters.append(visibility)

    url = f"/parts/{part.id}?tab=history"

    def render(row: AuditLog):
        return (
            FALLBACK_TITLE,
            _detail(row),
            SOURCE_LABELS.get(row.resource_type, "Record"),
            f"{url}#event-audit:{row.id}",
        )

    def finalize(entries: List[Dict[str, Any]]) -> None:
        audit_entries = [entry for entry in entries if entry["_source"] == "audit"]
        for entry in audit_entries:
            entry["title"] = _title(entry["_row"], entry["category"])
        _label_component_lines(db, company_id, part.id, own_bom_ids, deleted_lines, audit_entries)
        _label_change_events(db, company_id, part.id, [entry for entry in entries if entry["_source"] != "audit"])

    change_entry_ids_q = select(PartChangeEntry.id).where(
        PartChangeEntry.company_id == company_id,
        or_(PartChangeEntry.part_id == part.id, PartChangeEntry.component_part_id == part.id),
    )

    def render_change(row: PartChangeEvent):
        return (
            FALLBACK_TITLE,
            None,
            "Change log",
            f"/parts/{part.id}?tab=changes&entry={row.entry_id}",
        )

    change_source = TimelineSource(
        model=PartChangeEvent,
        source=CHANGE_LOG_SOURCE,
        category=CHANGE_LOG_CATEGORY,
        at=PartChangeEvent.created_at,
        actor=PartChangeEvent.actor_id,
        filters=[PartChangeEvent.entry_id.in_(change_entry_ids_q)],
        render=render_change,
        annotate=lambda row: {"_row": row},
    )

    source = TimelineSource(
        model=AuditLog,
        source="audit",
        category="part",
        at=AuditLog.timestamp,
        actor=AuditLog.user_id,
        filters=filters,
        render=render,
        evidence="audit",
        annotate=lambda row: {"_row": row},
        category_expr=category_expression(),
    )
    return run_timeline(
        db,
        company_id,
        [source, change_source],
        category=category,
        actor_id=actor_id,
        start_at=start_at,
        end_at=end_at,
        after=after,
        limit=limit,
        finalize=finalize,
    )


def _label_component_lines(
    db,
    company_id: int,
    part_id: int,
    own_bom_ids: Set[int],
    deleted_lines: Dict[int, Tuple[Optional[int], Optional[int]]],
    entries: List[Dict[str, Any]],
) -> None:
    """Retitle a BOM-line row whose line sits on ANOTHER part's BOM (this part is its component)
    as "Used in <parent part number>: line ...". A line on this part's own BOM keeps its title."""
    line_rows = [entry for entry in entries if entry["_row"].resource_type == "bom_line"]
    if not line_rows:
        return
    line_ids = {entry["_row"].resource_id for entry in line_rows}
    bom_of: Dict[int, Optional[int]] = {line_id: bom_id for line_id, (bom_id, _) in deleted_lines.items()}
    for line in tenant_query(db, BOMItem, company_id).filter(BOMItem.id.in_(line_ids)).all():
        bom_of[line.id] = line.bom_id
    foreign_boms = {bom_of.get(line_id) for line_id in line_ids} - own_bom_ids - {None}
    parent_of: Dict[int, int] = {
        bom.id: bom.part_id for bom in tenant_query(db, BOM, company_id).filter(BOM.id.in_(foreign_boms)).all()
    }
    numbers: Dict[int, str] = {
        row.id: row.part_number
        for row in tenant_query(db, Part, company_id).filter(Part.id.in_(set(parent_of.values()))).all()
    }
    for entry in line_rows:
        row = entry["_row"]
        bom_id = bom_of.get(row.resource_id)
        if bom_id in own_bom_ids:
            continue
        if bom_id is None:
            # A removed line whose DELETE row lost its bom_id matched only as this part's
            # COMPONENT line, so it sits on another assembly (a part is never its own component).
            removed = deleted_lines.get(row.resource_id)
            if removed is None or removed[1] != part_id:
                continue
        verb = COMPONENT_LINE_VERBS.get(row.action or "", "line changed")
        parent_number = numbers.get(parent_of.get(bom_id, -1))
        entry["title"] = f"Used in {parent_number}: {verb}" if parent_number else f"Used in another assembly: {verb}"


def _change_event_title(event: PartChangeEvent, entry_kind: Optional[str]) -> str:
    noun = CHANGE_KIND_NOUNS.get(entry_kind or "", CHANGE_LOG_FALLBACK_NOUN)
    kind = event.kind
    if kind == EVENT_RECORDED:
        return "Floor suggestion raised" if entry_kind == KIND_FLOOR_SUGGESTION else f"{noun} recorded"
    if kind == EVENT_EDITED:
        return f"{noun} edited"
    if kind == EVENT_RESPONDED:
        if event.to_status != event.from_status and event.to_status in RESPONSE_TITLES:
            return RESPONSE_TITLES[event.to_status]
        return "Floor suggestion answered"
    if kind == EVENT_VERIFIED:
        if event.to_status == STATUS_NEEDS_RECONFIRMATION:
            # Unit change log PR 13: verified on a job built at the OLD revision; the entry stays open.
            revision = (event.changes or {}).get("part_revision") if isinstance(event.changes, dict) else None
            job = f"a rev {revision} job" if revision else "an old-revision job"
            return f"{noun} verified on {job} (re-confirmation pending)"
        return f"{noun} verified on a unit"
    if kind == EVENT_WITHDRAWN:
        return f"{noun} withdrawn"
    if kind == EVENT_STATUS_CHANGED and event.to_status == STATUS_SUPERSEDED:
        return f"{noun} superseded"
    if kind == EVENT_STATUS_CHANGED and event.to_status == STATUS_IMPLEMENTED:
        return f"{noun} implemented"
    if kind == EVENT_RECONFIRMED:
        return f"{noun} reconfirmed"
    if kind == EVENT_IMPORTED:
        return f"{noun} imported"
    return f"{noun} status changed"


def _label_change_events(db, company_id: int, part_id: int, entries: List[Dict[str, Any]]) -> None:
    """Title change-log rows from the event kind and the entry's kind (one batched, tenant-scoped
    read of the page's entries, one of their parts). Detail is the edited field NAMES only."""
    if not entries:
        return
    entry_ids = {entry["_row"].entry_id for entry in entries}
    change_entries: Dict[int, Tuple[str, int]] = {
        row.id: (row.kind, row.part_id)
        for row in tenant_query(db, PartChangeEntry, company_id).filter(PartChangeEntry.id.in_(entry_ids)).all()
    }
    other_parts = {owner for _, owner in change_entries.values() if owner != part_id}
    numbers: Dict[int, str] = (
        {row.id: row.part_number for row in tenant_query(db, Part, company_id).filter(Part.id.in_(other_parts)).all()}
        if other_parts
        else {}
    )
    for entry in entries:
        event: PartChangeEvent = entry["_row"]
        entry_kind, owner = change_entries.get(event.entry_id, (None, part_id))
        title = _change_event_title(event, entry_kind)
        if owner != part_id:
            number = numbers.get(owner)
            title = f"On {number}: {title}" if number else f"On another part: {title}"
        entry["title"] = title
        if event.kind == EVENT_EDITED and isinstance(event.changes, dict):
            labels = changed_field_names([key for key in event.changes if isinstance(key, str)], CHANGE_LOG_FIELDS)
            entry["detail"] = "Updated " + ", ".join(labels) if labels else None
