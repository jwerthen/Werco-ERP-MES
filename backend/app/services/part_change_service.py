"""The part change log: THE one writer of ``part_change_entries`` / ``part_change_events`` (migration 142).

Every write verb here:

* refuses ANY API token 403 (``credentials.API_TOKEN_PART_CHANGE``) and any caller who is not a
  person signed in to the app, before it reads anything (:func:`assert_person_writer`);
* checks ``expected_version`` against the locked row (409), on top of the mapper's
  ``version_id_col``;
* checks every referenced record against the active company BEFORE the first write (404 for a
  record that is missing, another company's or -- a document -- above the caller's access);
* writes exactly one immutable event and one REQUIRED audit row (``AuditService.log_required``) in
  the same transaction, flushing every link before the audit row (the audit-chain lock is global
  and is taken last). The router wraps the verb in ``app.api.audit_guard.required_audit``, so a
  failed audit write rolls everything back and answers 503;
* never deletes: an engineering change is withdrawn or superseded, a suggestion rejected.

Nothing here commits.

Gates (owner decisions 2026-12-10)
----------------------------------
* Record an engineering change, edit an entry (while ``recorded`` / ``open``), respond to or decide
  a suggestion, mark one implemented, withdraw, supersede: Admin / Manager, or the Engineering grant
  (``engineering_access.can_engineer`` -- the in-body form of
  ``require_role_or_engineering([ADMIN, MANAGER])``, because ``POST /part-change-log`` gates by
  ``kind``).
* Raise a floor suggestion: any person signed in to the app (Operator, Viewer, Shipping included).
* Verify a change on a unit: Supervisor, Quality, Admin or Manager, by ROLE -- the list is spelled
  out (:data:`VERIFY_ROLES`) and is NOT ``require_role``, which would wave a superuser flag or the
  Platform Admin role through; neither verifies here unless their role is on the list. Never the
  entry's author, and never anyone who wrote a ``recorded`` or ``edited`` event on it (403). A
  legacy entry with no author id is verifiable; the audit row carries ``author_unknown``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_PART_CHANGE, is_api_token_credential, is_interactive_person
from app.db.tenant_filter import tenant_query
from app.models.bom import BOM, BOMItem
from app.models.document import Document
from app.models.engineering_change import EngineeringChangeOrder
from app.models.laser_nest import LaserNest
from app.models.laser_nest_revision import LaserNestRevision
from app.models.part import Part
from app.models.part_change import (
    EVENT_EDITED,
    EVENT_RECORDED,
    EVENT_RESPONDED,
    EVENT_STATUS_CHANGED,
    EVENT_VERIFIED,
    EVENT_WITHDRAWN,
    KIND_ENGINEERING_CHANGE,
    KIND_FLOOR_SUGGESTION,
    OPEN_STATUSES,
    SCOPE_ALL_UNITS,
    SCOPE_THIS_UNIT_ONLY,
    SOURCE_APP,
    STATUS_APPROVED,
    STATUS_IMPLEMENTED,
    STATUS_NEEDS_RECONFIRMATION,
    STATUS_OPEN,
    STATUS_RECORDED,
    STATUS_REJECTED,
    STATUS_SUPERSEDED,
    STATUS_UNDER_REVIEW,
    STATUS_VERIFIED,
    STATUS_WITHDRAWN,
    STATUSES_BY_KIND,
    PartChangeEntry,
    PartChangeEvent,
    entry_label,
)
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.schemas.part_change import (
    PartChangeEntryCreate,
    PartChangeEntryDetail,
    PartChangeEntryList,
    PartChangeEntryResponse,
    PartChangeEntryUpdate,
    PartChangeEventResponse,
    PartChangeImplementedRequest,
    PartChangeRespondRequest,
    PartChangeSupersedeRequest,
    PartChangeVerifyRequest,
    PartChangeWithdrawRequest,
)
from app.services.audit_service import AuditService
from app.services.company_time import company_today
from app.services.document_access import visible_document_ids, visible_document_or_404
from app.services.engineering_access import can_engineer

RESOURCE_TYPE = "part_change_entry"
REQUIRED_AUDIT_DETAIL = "The audit record for this change-log entry could not be saved; nothing was changed. Retry."
STALE_DETAIL = "This change-log entry changed. Refresh it before saving again."
CONFLICT_DETAIL = "The change could not be saved because a linked record changed at the same time. Try again."
ENTRY_NOT_FOUND = "Change-log entry not found"
PART_NOT_FOUND = "Part not found"
INSUFFICIENT = "Insufficient permissions"

# Verify is by ROLE, spelled out (see the module docstring).
VERIFY_ROLES = frozenset({UserRole.SUPERVISOR, UserRole.QUALITY, UserRole.ADMIN, UserRole.MANAGER})

# Floor-suggestion decisions: from-status -> the statuses a response may move it to.
SUGGESTION_DECISIONS: Dict[str, frozenset] = {
    STATUS_OPEN: frozenset({STATUS_UNDER_REVIEW, STATUS_APPROVED, STATUS_REJECTED}),
    STATUS_UNDER_REVIEW: frozenset({STATUS_APPROVED, STATUS_REJECTED}),
    STATUS_APPROVED: frozenset({STATUS_UNDER_REVIEW, STATUS_REJECTED}),
    STATUS_REJECTED: frozenset({STATUS_UNDER_REVIEW, STATUS_APPROVED}),
}
EDITABLE_STATUSES = frozenset({STATUS_RECORDED, STATUS_OPEN})
IMPLEMENTABLE_STATUSES = frozenset({STATUS_OPEN, STATUS_UNDER_REVIEW, STATUS_APPROVED})
RETIRABLE_STATUSES = frozenset({STATUS_RECORDED, STATUS_VERIFIED, STATUS_NEEDS_RECONFIRMATION})

LINK_FIELDS = (
    "title",
    "description",
    "bom_item_id",
    "find_number",
    "component_part_id",
    "laser_nest_id",
    "laser_nest_revision_id",
    "document_id",
    "work_order_id",
    "unit_number",
    "eco_id",
    "scope",
    "occurred_on",
)


# --------------------------------------------------------------------------- gates


def assert_person_writer(user: Any) -> None:
    """Refuse an API token (its own text) and any non-person credential, before anything is read."""
    if is_api_token_credential(user):
        raise HTTPException(status_code=403, detail=API_TOKEN_PART_CHANGE)
    if not is_interactive_person(user):
        raise HTTPException(status_code=403, detail=INSUFFICIENT)


def _require_engineering(user: Any) -> None:
    if not can_engineer(user):
        raise HTTPException(status_code=403, detail=INSUFFICIENT)


def can_verify(user: Any) -> bool:
    """True when ``user``'s ROLE may verify a change (not counting the non-author rule)."""
    return getattr(user, "role", None) in VERIFY_ROLES


# --------------------------------------------------------------------------- helpers


def _clean(text: Optional[str]) -> Optional[str]:
    if text is None:
        return None
    stripped = text.strip()
    return stripped or None


def _required_text(text: Optional[str], field: str) -> str:
    value = _clean(text)
    if value is None:
        raise HTTPException(status_code=422, detail=f"{field} is required")
    return value


def _json(value: Any) -> Any:
    return value.isoformat() if isinstance(value, (date, datetime)) else value


def _live_part_or_404(db: Session, company_id: int, part_id: int) -> Part:
    part = tenant_query(db, Part, company_id).filter(Part.id == part_id, Part.is_deleted == False).first()  # noqa: E712
    if part is None:
        raise HTTPException(status_code=404, detail=PART_NOT_FOUND)
    return part


def _lock_entry_or_404(db: Session, company_id: int, entry_id: int) -> PartChangeEntry:
    entry = (
        tenant_query(db, PartChangeEntry, company_id)
        .filter(PartChangeEntry.id == entry_id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if entry is None:
        raise HTTPException(status_code=404, detail=ENTRY_NOT_FOUND)
    return entry


def _expect_version(entry: PartChangeEntry, expected_version: int) -> None:
    if entry.version != expected_version:
        raise HTTPException(status_code=409, detail=STALE_DETAIL)


def _require_kind(entry: PartChangeEntry, kind: str, verb: str) -> None:
    if entry.kind != kind:
        noun = "an engineering change" if kind == KIND_ENGINEERING_CHANGE else "a floor suggestion"
        raise HTTPException(status_code=409, detail=f"Only {noun} can be {verb}.")


def _require_status(entry: PartChangeEntry, allowed: Iterable[str], verb: str) -> None:
    if entry.status not in set(allowed):
        raise HTTPException(
            status_code=409, detail=f"{entry_label(entry.id)} is {entry.status.replace('_', ' ')} and cannot be {verb}."
        )


def _same_unit(left: Optional[str], right: Optional[str]) -> bool:
    return (left or "").strip().casefold() == (right or "").strip().casefold()


# A draft job was never authorized for production and a cancelled one was never built: neither
# can carry evidence that a change was seen on a unit.
UNBUILT_WORK_ORDER_STATUSES = frozenset({WorkOrderStatus.DRAFT.value, WorkOrderStatus.CANCELLED.value})


def _status_value(status: Any) -> str:
    return str(getattr(status, "value", status))


def _live_work_order_or_404(db: Session, company_id: int, work_order_id: int) -> WorkOrder:
    work_order = (
        tenant_query(db, WorkOrder, company_id)
        .filter(WorkOrder.id == work_order_id, WorkOrder.is_deleted == False)  # noqa: E712
        .first()
    )
    if work_order is None:
        raise HTTPException(status_code=404, detail="Work order not found")
    return work_order


def _same_part_engineering_change(
    db: Session, company_id: int, entry: PartChangeEntry, other_id: int, *, verb: str
) -> PartChangeEntry:
    other = tenant_query(db, PartChangeEntry, company_id).filter(PartChangeEntry.id == other_id).first()
    if other is None:
        raise HTTPException(status_code=404, detail=ENTRY_NOT_FOUND)
    if other.id == entry.id:
        raise HTTPException(status_code=422, detail=f"An entry cannot be {verb} by itself.")
    if other.part_id != entry.part_id or other.kind != KIND_ENGINEERING_CHANGE:
        raise HTTPException(
            status_code=422, detail=f"{entry_label(other.id)} is not an engineering change on this part."
        )
    if other.status == STATUS_WITHDRAWN:
        raise HTTPException(status_code=409, detail=f"{entry_label(other.id)} was withdrawn.")
    # A replacement that is itself retired, or that already names this entry as ITS replacement,
    # would leave the record with an ambiguous (or circular) chain of which change stands.
    if other.status == STATUS_SUPERSEDED:
        raise HTTPException(status_code=409, detail=f"{entry_label(other.id)} was itself superseded.")
    if other.superseded_by_entry_id == entry.id:
        raise HTTPException(status_code=409, detail=f"{entry_label(other.id)} is already superseded by this entry.")
    return other


def _resolve_links(
    db: Session,
    company_id: int,
    user: Any,
    part: Part,
    sent: Dict[str, Any],
    current: Dict[str, Any],
) -> Dict[str, Any]:
    """Validate the link fields in ``sent`` against the active company and return the values to write.

    ``current`` is the entry's stored values (empty on create); only fields present in ``sent`` are
    looked up, so an unrelated edit never re-checks a link the editor could not have chosen. The
    pairing rules (BOM line vs find # / component, nest vs nest revision, work order vs unit, scope
    vs unit) run over the merged result. Raises 404 / 422 before anything is written.
    """
    updates: Dict[str, Any] = {}
    merged = dict(current)

    def put(field: str, value: Any) -> None:
        updates[field] = value
        merged[field] = value

    for field in ("title", "find_number", "unit_number"):
        if field in sent:
            put(field, _clean(sent[field]))
    if "description" in sent:
        put("description", _required_text(sent["description"], "description"))
    if "scope" in sent:
        put("scope", sent["scope"] or SCOPE_ALL_UNITS)
    if "occurred_on" in sent:
        occurred = sent["occurred_on"] or company_today(db, company_id)
        if occurred > company_today(db, company_id):
            raise HTTPException(status_code=422, detail="occurred_on cannot be in the future")
        put("occurred_on", occurred)

    if "component_part_id" in sent:
        component_id = sent["component_part_id"]
        if component_id is not None:
            component_id = _live_part_or_404(db, company_id, component_id).id
        put("component_part_id", component_id)

    if "bom_item_id" in sent:
        item_id = sent["bom_item_id"]
        if item_id is not None:
            item = (
                tenant_query(db, BOMItem, company_id)
                .join(BOM, BOM.id == BOMItem.bom_id)
                .filter(
                    BOMItem.id == item_id,
                    BOM.company_id == company_id,
                    BOM.part_id == part.id,
                    BOM.is_deleted == False,  # noqa: E712
                )
                .first()
            )
            if item is None:
                raise HTTPException(status_code=404, detail="BOM line not found on this part's BOM")
            find = _clean(item.find_number)
            if "find_number" in sent and _clean(sent["find_number"]) not in (None, find):
                raise HTTPException(status_code=422, detail="find_number does not match the BOM line's find number")
            if "component_part_id" in sent and sent["component_part_id"] not in (None, item.component_part_id):
                raise HTTPException(status_code=422, detail="component_part_id does not match the BOM line's component")
            put("bom_item_id", item.id)
            put("find_number", find)
            put("component_part_id", item.component_part_id)
        else:
            put("bom_item_id", None)

    nest_sent = "laser_nest_id" in sent and sent["laser_nest_id"] is not None
    if "laser_nest_id" in sent:
        nest_id = sent["laser_nest_id"]
        if nest_id is not None:
            nest = (
                tenant_query(db, LaserNest, company_id)
                .filter(LaserNest.id == nest_id, LaserNest.is_deleted == False)  # noqa: E712
                .first()
            )
            if nest is None:
                raise HTTPException(status_code=404, detail="Laser nest not found")
        put("laser_nest_id", nest_id)
    if "laser_nest_revision_id" in sent:
        revision_id = sent["laser_nest_revision_id"]
        if revision_id is not None:
            revision = (
                tenant_query(db, LaserNestRevision, company_id).filter(LaserNestRevision.id == revision_id).first()
            )
            if revision is None:
                raise HTTPException(status_code=404, detail="Laser nest revision not found")
            if revision.laser_nest_id is None:
                raise HTTPException(status_code=422, detail="That nest revision is not a work-order nest's revision")
            if merged.get("laser_nest_id") is None and not nest_sent:
                # The revision's laser_nest_id is a plain integer (no FK): resolve it live before linking.
                copied = (
                    tenant_query(db, LaserNest, company_id)
                    .filter(LaserNest.id == revision.laser_nest_id, LaserNest.is_deleted == False)  # noqa: E712
                    .first()
                )
                if copied is None:
                    raise HTTPException(status_code=404, detail="Laser nest not found")
                put("laser_nest_id", copied.id)
        put("laser_nest_revision_id", revision_id)
    if ("laser_nest_id" in updates or "laser_nest_revision_id" in updates) and merged.get("laser_nest_revision_id"):
        revision = db.get(LaserNestRevision, merged["laser_nest_revision_id"])
        if revision is None or revision.laser_nest_id != merged.get("laser_nest_id"):
            raise HTTPException(status_code=422, detail="laser_nest_revision_id is not a revision of laser_nest_id")

    if "document_id" in sent:
        document_id = sent["document_id"]
        if document_id is not None:
            document_id = visible_document_or_404(db, company_id, user, document_id).id
        put("document_id", document_id)

    if "eco_id" in sent:
        eco_id = sent["eco_id"]
        if eco_id is not None:
            eco = (
                tenant_query(db, EngineeringChangeOrder, company_id).filter(EngineeringChangeOrder.id == eco_id).first()
            )
            if eco is None:
                raise HTTPException(status_code=404, detail="Engineering change order not found")
        put("eco_id", eco_id)

    # The linked work order is where the change was noticed or made; it is deliberately NOT required
    # to be for this part (a change can surface on a sub-assembly's job). Verify, the evidence
    # verb, is the one that requires a work order for this part.
    if "work_order_id" in sent or ("unit_number" in sent and merged.get("work_order_id") is not None):
        work_order_id = merged.get("work_order_id") if "work_order_id" not in sent else sent["work_order_id"]
        if work_order_id is not None:
            work_order = _live_work_order_or_404(db, company_id, work_order_id)
            wo_unit = _clean(work_order.unit_number)
            if wo_unit is not None:
                if merged.get("unit_number") is None:
                    put("unit_number", wo_unit)
                elif not _same_unit(merged.get("unit_number"), wo_unit):
                    raise HTTPException(
                        status_code=422, detail=f"unit_number does not match work order {work_order.work_order_number}"
                    )
        if "work_order_id" in sent:
            put("work_order_id", work_order_id)

    if merged.get("scope") == SCOPE_THIS_UNIT_ONLY and not merged.get("unit_number"):
        raise HTTPException(status_code=422, detail="A this_unit_only change needs a unit_number")
    return updates


def _record_event(
    db: Session,
    entry: PartChangeEntry,
    user: Any,
    *,
    kind: str,
    from_status: Optional[str] = None,
    to_status: Optional[str] = None,
    body: Optional[str] = None,
    decision: Optional[str] = None,
    work_order_id: Optional[int] = None,
    unit_number: Optional[str] = None,
    changes: Optional[Dict[str, Any]] = None,
    now: datetime,
) -> PartChangeEvent:
    event = PartChangeEvent(
        company_id=entry.company_id,
        entry_id=entry.id,
        kind=kind,
        from_status=from_status,
        to_status=to_status,
        body=body,
        decision=decision,
        work_order_id=work_order_id,
        unit_number=unit_number,
        actor_id=user.id,
        actor_name=user.full_name,
        occurred_on=entry.occurred_on if kind == EVENT_RECORDED else company_today(db, entry.company_id),
        changes={key: _json(value) for key, value in (changes or {}).items()},
        created_at=now,
    )
    db.add(event)
    db.flush()
    return event


def _audit(
    audit: AuditService,
    entry: PartChangeEntry,
    event: PartChangeEvent,
    *,
    action: str,
    description: str,
    old_values: Optional[Dict[str, Any]] = None,
    new_values: Optional[Dict[str, Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    audit.log_required(
        AuditService.ACTIONS[action],
        RESOURCE_TYPE,
        resource_id=entry.id,
        resource_identifier=entry_label(entry.id),
        description=description,
        old_values={k: _json(v) for k, v in (old_values or {}).items()} or None,
        new_values={k: _json(v) for k, v in (new_values or {}).items()},
        extra_data={
            "event": f"part_change_{event.kind}",
            "event_id": event.id,
            "part_id": entry.part_id,
            "part_revision": entry.part_revision,
            "kind": entry.kind,
            "version": entry.version,
            **(extra or {}),
        },
        company_id=entry.company_id,
    )


def _touch(entry: PartChangeEntry, user: Any, now: datetime) -> None:
    entry.updated_by = user.id
    entry.updated_at = now


# --------------------------------------------------------------------------- verbs


def record_entry(
    db: Session, payload: PartChangeEntryCreate, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Record an engineering change or raise a floor suggestion. Gate by ``kind`` (module docstring)."""
    assert_person_writer(user)
    if payload.kind == KIND_ENGINEERING_CHANGE:
        _require_engineering(user)
    part = _live_part_or_404(db, company_id, payload.part_id)
    revision = (part.revision or "").strip()
    if not revision:
        # The snapshot is a traceability record: never invent a revision the part does not carry.
        raise HTTPException(status_code=409, detail="Set the part's revision before recording a change against it.")
    sent = payload.model_dump(include=set(LINK_FIELDS), exclude_unset=True)
    sent["description"] = payload.description
    sent.setdefault("occurred_on", None)
    sent.setdefault("scope", SCOPE_ALL_UNITS)
    values = _resolve_links(db, company_id, user, part, sent, {})

    now = datetime.utcnow()
    status = STATUS_RECORDED if payload.kind == KIND_ENGINEERING_CHANGE else STATUS_OPEN
    entry = PartChangeEntry(
        company_id=company_id,
        part_id=part.id,
        part_revision=revision,
        kind=payload.kind,
        status=status,
        author_id=user.id,
        author_name=user.full_name,
        source=SOURCE_APP,
        created_by=user.id,
        created_at=now,
        updated_by=user.id,
        updated_at=now,
        **values,
    )
    db.add(entry)
    db.flush()
    snapshot = {field: getattr(entry, field) for field in LINK_FIELDS if getattr(entry, field) is not None}
    event = _record_event(db, entry, user, kind=EVENT_RECORDED, to_status=status, changes=snapshot, now=now)
    noun = "engineering change" if payload.kind == KIND_ENGINEERING_CHANGE else "floor suggestion"
    _audit(
        audit,
        entry,
        event,
        action="CREATE",
        description=f"Recorded {noun} {entry_label(entry.id)} on part {part.part_number} rev {entry.part_revision}",
        new_values={"status": status, **snapshot},
    )
    return entry


def edit_entry(
    db: Session, entry_id: int, payload: PartChangeEntryUpdate, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Edit an entry's text and links while it is ``recorded`` / ``open``. Engineering only."""
    assert_person_writer(user)
    _require_engineering(user)
    entry = _lock_entry_or_404(db, company_id, entry_id)
    _expect_version(entry, payload.expected_version)
    _require_status(entry, EDITABLE_STATUSES, "edited")
    part = tenant_query(db, Part, company_id).filter(Part.id == entry.part_id).first()
    sent = {field: getattr(payload, field) for field in payload.model_fields_set if field in LINK_FIELDS}
    current = {field: getattr(entry, field) for field in LINK_FIELDS}
    updates = _resolve_links(db, company_id, user, part, sent, current)
    changes = {field: [current[field], value] for field, value in updates.items() if current[field] != value}
    if not changes:
        return entry  # an unchanged submit writes nothing

    now = datetime.utcnow()
    for field, (_, value) in changes.items():
        setattr(entry, field, value)
    _touch(entry, user, now)
    db.flush()
    event = _record_event(
        db,
        entry,
        user,
        kind=EVENT_EDITED,
        changes={field: [_json(old), _json(new)] for field, (old, new) in changes.items()},
        now=now,
    )
    _audit(
        audit,
        entry,
        event,
        action="UPDATE",
        description=f"Edited change-log entry {entry_label(entry.id)}: {', '.join(sorted(changes))}",
        old_values={field: old for field, (old, _) in changes.items()},
        new_values={field: new for field, (_, new) in changes.items()},
    )
    return entry


def respond(
    db: Session, entry_id: int, payload: PartChangeRespondRequest, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Respond to a floor suggestion, optionally deciding it. Engineering only."""
    assert_person_writer(user)
    _require_engineering(user)
    entry = _lock_entry_or_404(db, company_id, entry_id)
    _expect_version(entry, payload.expected_version)
    _require_kind(entry, KIND_FLOOR_SUGGESTION, "responded to")
    _require_status(entry, SUGGESTION_DECISIONS.keys(), "responded to")
    text = _required_text(payload.response_text, "response_text")
    previous = entry.status
    decision = payload.decision
    if decision is not None and decision != previous and decision not in SUGGESTION_DECISIONS[previous]:
        raise HTTPException(
            status_code=409, detail=f"A {previous.replace('_', ' ')} suggestion cannot move to {decision}."
        )

    now = datetime.utcnow()
    today = company_today(db, company_id)
    if decision is not None:
        entry.status = decision
    entry.response_text = text
    entry.response_by = user.id
    entry.response_on = today
    _touch(entry, user, now)
    db.flush()
    event = _record_event(
        db,
        entry,
        user,
        kind=EVENT_RESPONDED,
        from_status=previous,
        to_status=entry.status,
        body=text,
        decision=decision,
        now=now,
    )
    changed = entry.status != previous
    _audit(
        audit,
        entry,
        event,
        action="STATUS_CHANGE" if changed else "UPDATE",
        description=(
            f"Responded to floor suggestion {entry_label(entry.id)}"
            + (f": {previous} -> {entry.status}" if changed else "")
        ),
        old_values={"status": previous},
        new_values={"status": entry.status, "response_text": text, "decision": decision},
    )
    return entry


def mark_implemented(
    db: Session,
    entry_id: int,
    payload: PartChangeImplementedRequest,
    user: Any,
    *,
    company_id: int,
    audit: AuditService,
) -> PartChangeEntry:
    """Close a floor suggestion as implemented by an engineering change on the same part. Engineering only."""
    assert_person_writer(user)
    _require_engineering(user)
    entry = _lock_entry_or_404(db, company_id, entry_id)
    _expect_version(entry, payload.expected_version)
    _require_kind(entry, KIND_FLOOR_SUGGESTION, "marked implemented")
    _require_status(entry, IMPLEMENTABLE_STATUSES, "marked implemented")
    change = _same_part_engineering_change(db, company_id, entry, payload.implemented_by_entry_id, verb="implemented")

    now = datetime.utcnow()
    previous = entry.status
    entry.status = STATUS_IMPLEMENTED
    entry.implemented_by_entry_id = change.id
    _touch(entry, user, now)
    db.flush()
    event = _record_event(
        db,
        entry,
        user,
        kind=EVENT_STATUS_CHANGED,
        from_status=previous,
        to_status=STATUS_IMPLEMENTED,
        body=_clean(payload.note),
        changes={"implemented_by_entry_id": change.id},
        now=now,
    )
    _audit(
        audit,
        entry,
        event,
        action="STATUS_CHANGE",
        description=f"Floor suggestion {entry_label(entry.id)} implemented by {entry_label(change.id)}",
        old_values={"status": previous},
        new_values={"status": STATUS_IMPLEMENTED, "implemented_by_entry_id": change.id},
    )
    return entry


def verify(
    db: Session, entry_id: int, payload: PartChangeVerifyRequest, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Record that a change was seen on a unit built on a work order for this part (D4)."""
    assert_person_writer(user)
    if not can_verify(user):
        raise HTTPException(status_code=403, detail=INSUFFICIENT)
    entry = _lock_entry_or_404(db, company_id, entry_id)
    _expect_version(entry, payload.expected_version)
    _require_kind(entry, KIND_ENGINEERING_CHANGE, "verified")
    _require_status(entry, {STATUS_RECORDED}, "verified")

    # Independence: never the author, never anyone who wrote or edited the entry.
    if entry.author_id is not None and entry.author_id == user.id:
        raise HTTPException(status_code=403, detail="The person who recorded a change cannot verify it.")
    wrote = (
        db.query(PartChangeEvent.id)
        .filter(
            PartChangeEvent.company_id == company_id,
            PartChangeEvent.entry_id == entry.id,
            PartChangeEvent.kind.in_((EVENT_RECORDED, EVENT_EDITED)),
            PartChangeEvent.actor_id == user.id,
        )
        .first()
    )
    if wrote is not None:
        raise HTTPException(status_code=403, detail="A person who wrote or edited a change cannot verify it.")

    work_order = _live_work_order_or_404(db, company_id, payload.work_order_id)
    if _status_value(work_order.status) in UNBUILT_WORK_ORDER_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Work order {work_order.work_order_number} is {_status_value(work_order.status)}: a change is "
                "verified on a unit from a released job."
            ),
        )
    if work_order.part_id != entry.part_id:
        raise HTTPException(
            status_code=422, detail=f"Work order {work_order.work_order_number} is not for this change's part."
        )
    wo_unit = _clean(work_order.unit_number)
    unit = _clean(payload.unit_number)
    if unit is not None and not _same_unit(unit, wo_unit):
        raise HTTPException(
            status_code=422, detail=f"unit_number does not match work order {work_order.work_order_number}'s unit."
        )
    unit = unit if unit is not None else wo_unit
    if entry.scope == SCOPE_THIS_UNIT_ONLY and not _same_unit(unit, entry.unit_number):
        raise HTTPException(
            status_code=422, detail=f"This change applies only to unit {entry.unit_number}; verify it on that unit."
        )

    now = datetime.utcnow()
    previous = entry.status
    entry.status = STATUS_VERIFIED
    entry.verified_by = user.id
    entry.verified_at = now
    entry.verified_work_order_id = work_order.id
    entry.verified_unit_number = unit
    _touch(entry, user, now)
    db.flush()
    event = _record_event(
        db,
        entry,
        user,
        kind=EVENT_VERIFIED,
        from_status=previous,
        to_status=STATUS_VERIFIED,
        body=_clean(payload.note),
        work_order_id=work_order.id,
        unit_number=unit,
        now=now,
    )
    _audit(
        audit,
        entry,
        event,
        action="STATUS_CHANGE",
        description=(
            f"Verified change {entry_label(entry.id)} on work order {work_order.work_order_number}"
            + (f" unit {unit}" if unit else "")
        ),
        old_values={"status": previous},
        new_values={"status": STATUS_VERIFIED, "verified_work_order_id": work_order.id, "verified_unit_number": unit},
        extra={"author_unknown": entry.author_id is None},
    )
    return entry


def withdraw(
    db: Session, entry_id: int, payload: PartChangeWithdrawRequest, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Withdraw an engineering change (a status, never a delete). Engineering only; a reason is required."""
    assert_person_writer(user)
    _require_engineering(user)
    entry = _lock_entry_or_404(db, company_id, entry_id)
    _expect_version(entry, payload.expected_version)
    if entry.kind == KIND_FLOOR_SUGGESTION:
        raise HTTPException(status_code=409, detail="A floor suggestion is not withdrawn: respond with rejected.")
    _require_status(entry, RETIRABLE_STATUSES, "withdrawn")
    reason = _required_text(payload.reason, "reason")
    return _retire(db, entry, user, audit, STATUS_WITHDRAWN, EVENT_WITHDRAWN, reason, None)


def supersede(
    db: Session, entry_id: int, payload: PartChangeSupersedeRequest, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Mark an engineering change superseded, optionally by a newer one. Engineering only; a reason is required."""
    assert_person_writer(user)
    _require_engineering(user)
    entry = _lock_entry_or_404(db, company_id, entry_id)
    _expect_version(entry, payload.expected_version)
    _require_kind(entry, KIND_ENGINEERING_CHANGE, "superseded")
    _require_status(entry, RETIRABLE_STATUSES, "superseded")
    reason = _required_text(payload.reason, "reason")
    replacement = None
    if payload.superseded_by_entry_id is not None:
        replacement = _same_part_engineering_change(
            db, company_id, entry, payload.superseded_by_entry_id, verb="superseded"
        ).id
    return _retire(db, entry, user, audit, STATUS_SUPERSEDED, EVENT_STATUS_CHANGED, reason, replacement)


def _retire(
    db: Session,
    entry: PartChangeEntry,
    user: Any,
    audit: AuditService,
    status: str,
    event_kind: str,
    reason: str,
    replacement: Optional[int],
) -> PartChangeEntry:
    now = datetime.utcnow()
    previous = entry.status
    entry.status = status
    if replacement is not None:
        entry.superseded_by_entry_id = replacement
    _touch(entry, user, now)
    db.flush()
    changes = {"superseded_by_entry_id": replacement} if replacement is not None else {}
    event = _record_event(
        db, entry, user, kind=event_kind, from_status=previous, to_status=status, body=reason, changes=changes, now=now
    )
    _audit(
        audit,
        entry,
        event,
        action="STATUS_CHANGE",
        description=f"Change-log entry {entry_label(entry.id)} {status}: {reason}",
        old_values={"status": previous},
        new_values={"status": status, "reason": reason, **changes},
    )
    return entry


# --------------------------------------------------------------------------- reads


def _user_names(db: Session, company_id: int, ids: Iterable[Optional[int]]) -> Dict[int, str]:
    """Display names for users named on the active company's rows (a platform account may sit in another
    company, so this resolves by id; it only ever reads ids taken from tenant-scoped rows)."""
    wanted = sorted({value for value in ids if value is not None})
    if not wanted:
        return {}
    rows = db.query(User).filter(User.id.in_(wanted)).all()
    return {user.id: user.full_name for user in rows}


def _serialize(
    db: Session, company_id: int, user: Any, entries: Sequence[PartChangeEntry]
) -> List[PartChangeEntryResponse]:
    """Response rows for ``entries`` with display names resolved in a handful of batched, tenant-scoped reads.

    A linked document's title is returned only when ``user`` may open it.
    """
    part_ids = {e.part_id for e in entries} | {e.component_part_id for e in entries if e.component_part_id}
    part_numbers = (
        {
            row.id: row.part_number
            for row in tenant_query(db, Part, company_id)
            .filter(Part.id.in_(sorted(part_ids)))
            .with_entities(Part.id, Part.part_number)
            .all()
        }
        if part_ids
        else {}
    )
    wo_ids = {e.work_order_id for e in entries} | {e.verified_work_order_id for e in entries}
    wo_ids.discard(None)
    wo_numbers = (
        {
            row.id: row.work_order_number
            for row in tenant_query(db, WorkOrder, company_id)
            .filter(WorkOrder.id.in_(sorted(wo_ids)))
            .with_entities(WorkOrder.id, WorkOrder.work_order_number)
            .all()
        }
        if wo_ids
        else {}
    )
    eco_ids = {e.eco_id for e in entries if e.eco_id}
    eco_numbers = (
        {
            row.id: row.eco_number
            for row in tenant_query(db, EngineeringChangeOrder, company_id)
            .filter(EngineeringChangeOrder.id.in_(sorted(eco_ids)))
            .with_entities(EngineeringChangeOrder.id, EngineeringChangeOrder.eco_number)
            .all()
        }
        if eco_ids
        else {}
    )
    visible = visible_document_ids(db, company_id, user, [e.document_id for e in entries])
    titles = (
        {
            row.id: row.title
            for row in tenant_query(db, Document, company_id)
            .filter(Document.id.in_(sorted(visible)))
            .with_entities(Document.id, Document.title)
            .all()
        }
        if visible
        else {}
    )
    people = _user_names(db, company_id, [e.verified_by for e in entries] + [e.response_by for e in entries])
    rows: List[PartChangeEntryResponse] = []
    for entry in entries:
        rows.append(
            PartChangeEntryResponse(
                id=entry.id,
                label=entry_label(entry.id),
                part_id=entry.part_id,
                part_number=part_numbers.get(entry.part_id),
                part_revision=entry.part_revision,
                kind=entry.kind,
                status=entry.status,
                title=entry.title,
                description=entry.description,
                find_number=entry.find_number,
                component_part_id=entry.component_part_id,
                component_part_number=part_numbers.get(entry.component_part_id) if entry.component_part_id else None,
                bom_item_id=entry.bom_item_id,
                laser_nest_id=entry.laser_nest_id,
                laser_nest_revision_id=entry.laser_nest_revision_id,
                document_id=entry.document_id,
                document_title=titles.get(entry.document_id) if entry.document_id else None,
                work_order_id=entry.work_order_id,
                work_order_number=wo_numbers.get(entry.work_order_id) if entry.work_order_id else None,
                unit_number=entry.unit_number,
                eco_id=entry.eco_id,
                eco_number=eco_numbers.get(entry.eco_id) if entry.eco_id else None,
                implemented_by_entry_id=entry.implemented_by_entry_id,
                superseded_by_entry_id=entry.superseded_by_entry_id,
                scope=entry.scope,
                author_id=entry.author_id,
                author_name=entry.author_name,
                legacy_initials=entry.legacy_initials,
                occurred_on=entry.occurred_on,
                verified_by=entry.verified_by,
                verified_by_name=people.get(entry.verified_by) if entry.verified_by else None,
                verified_at=entry.verified_at,
                verified_work_order_id=entry.verified_work_order_id,
                verified_work_order_number=(
                    wo_numbers.get(entry.verified_work_order_id) if entry.verified_work_order_id else None
                ),
                verified_unit_number=entry.verified_unit_number,
                response_text=entry.response_text,
                response_by=entry.response_by,
                response_by_name=people.get(entry.response_by) if entry.response_by else None,
                response_on=entry.response_on,
                source=entry.source,
                created_by=entry.created_by,
                created_at=entry.created_at,
                updated_at=entry.updated_at,
                version=entry.version,
            )
        )
    return rows


def entry_detail(db: Session, company_id: int, user: Any, entry_id: int) -> PartChangeEntryDetail:
    """One entry with its events, oldest first. 404 for another company's entry. Pure read."""
    entry = tenant_query(db, PartChangeEntry, company_id).filter(PartChangeEntry.id == entry_id).first()
    if entry is None:
        raise HTTPException(status_code=404, detail=ENTRY_NOT_FOUND)
    events = (
        tenant_query(db, PartChangeEvent, company_id)
        .filter(PartChangeEvent.entry_id == entry.id)
        .order_by(PartChangeEvent.created_at, PartChangeEvent.id)
        .all()
    )
    wo_ids = sorted({e.work_order_id for e in events if e.work_order_id})
    wo_numbers = (
        {
            row.id: row.work_order_number
            for row in tenant_query(db, WorkOrder, company_id)
            .filter(WorkOrder.id.in_(wo_ids))
            .with_entities(WorkOrder.id, WorkOrder.work_order_number)
            .all()
        }
        if wo_ids
        else {}
    )
    base = _serialize(db, company_id, user, [entry])[0]
    return PartChangeEntryDetail(
        **base.model_dump(),
        events=[
            PartChangeEventResponse(
                id=event.id,
                entry_id=event.entry_id,
                kind=event.kind,
                from_status=event.from_status,
                to_status=event.to_status,
                body=event.body,
                decision=event.decision,
                work_order_id=event.work_order_id,
                work_order_number=wo_numbers.get(event.work_order_id) if event.work_order_id else None,
                unit_number=event.unit_number,
                actor_id=event.actor_id,
                actor_name=event.actor_name,
                legacy_initials=event.legacy_initials,
                occurred_on=event.occurred_on,
                changes=event.changes or {},
                created_at=event.created_at,
            )
            for event in events
        ],
    )


def list_entries(
    db: Session,
    company_id: int,
    user: Any,
    *,
    part_id: Optional[int] = None,
    revision: Optional[str] = None,
    find_number: Optional[str] = None,
    component_part_id: Optional[int] = None,
    kind: Optional[str] = None,
    statuses: Optional[Sequence[str]] = None,
    work_order_id: Optional[int] = None,
    unit_number: Optional[str] = None,
    open_only: bool = False,
    search: Optional[str] = None,
    skip: int = 0,
    limit: int = 50,
) -> PartChangeEntryList:
    """Change-log entries, newest first, with ``status_counts`` over every filter except status / open_only."""
    query = tenant_query(db, PartChangeEntry, company_id)
    if part_id is not None:
        query = query.filter(PartChangeEntry.part_id == part_id)
    if revision:
        query = query.filter(func.upper(PartChangeEntry.part_revision) == revision.strip().upper())
    if find_number:
        query = query.filter(PartChangeEntry.find_number == find_number.strip())
    if component_part_id is not None:
        query = query.filter(PartChangeEntry.component_part_id == component_part_id)
    if kind:
        query = query.filter(PartChangeEntry.kind == kind)
    if work_order_id is not None:
        query = query.filter(
            or_(PartChangeEntry.work_order_id == work_order_id, PartChangeEntry.verified_work_order_id == work_order_id)
        )
    if unit_number:
        unit = unit_number.strip()
        query = query.filter(or_(PartChangeEntry.unit_number == unit, PartChangeEntry.verified_unit_number == unit))
    if search:
        escaped = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        query = query.filter(
            or_(
                PartChangeEntry.title.ilike(pattern, escape="\\"),
                PartChangeEntry.description.ilike(pattern, escape="\\"),
                PartChangeEntry.find_number.ilike(pattern, escape="\\"),
            )
        )
    counts = {
        status: count
        for status, count in query.with_entities(PartChangeEntry.status, func.count(PartChangeEntry.id))
        .group_by(PartChangeEntry.status)
        .all()
    }
    if statuses:
        query = query.filter(PartChangeEntry.status.in_(list(statuses)))
    if open_only:
        query = query.filter(PartChangeEntry.status.in_(OPEN_STATUSES))
    total = query.count()
    rows = query.order_by(PartChangeEntry.created_at.desc(), PartChangeEntry.id.desc()).offset(skip).limit(limit).all()
    return PartChangeEntryList(items=_serialize(db, company_id, user, rows), total=total, status_counts=counts)


def part_for_read_or_404(db: Session, company_id: int, part_id: int) -> Part:
    """The active company's part, a soft-deleted one included (the change log is a record). 404 otherwise."""
    part = tenant_query(db, Part, company_id).filter(Part.id == part_id).first()
    if part is None:
        raise HTTPException(status_code=404, detail=PART_NOT_FOUND)
    return part


def validate_status_filter(statuses: Optional[Sequence[str]]) -> List[str]:
    known: Set[str] = {status for values in STATUSES_BY_KIND.values() for status in values}
    chosen = [status for status in (statuses or []) if status]
    unknown = sorted(set(chosen) - known)
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown status: {', '.join(unknown)}")
    return chosen


# --------------------------------------------------------------------------- hard-delete refusals


def entry_references(db: Session, company_id: int, **columns: int) -> Tuple[int, Optional[str]]:
    """Count the active company's entries whose ``column == value`` for any given column, plus one label."""
    clauses = [getattr(PartChangeEntry, column) == value for column, value in columns.items()]
    query = tenant_query(db, PartChangeEntry, company_id).filter(or_(*clauses))
    count = query.count()
    first = query.order_by(PartChangeEntry.id).with_entities(PartChangeEntry.id).first()
    return count, (entry_label(first.id) if first else None)


def work_order_reference_refusal(db: Session, company_id: int, work_order_id: int) -> Optional[str]:
    """Say why a work order a change-log entry or event names cannot be physically deleted, or None.

    ``part_change_entries.work_order_id`` / ``verified_work_order_id`` and
    ``part_change_events.work_order_id`` are plain FKs with no ``ON DELETE`` (the events are
    immutable), so a physical delete would fail at flush on Postgres. Scoped to the active company.
    """
    count, label = entry_references(db, company_id, work_order_id=work_order_id, verified_work_order_id=work_order_id)
    events = (
        tenant_query(db, PartChangeEvent, company_id).filter(PartChangeEvent.work_order_id == work_order_id).count()
    )
    if not count and not events:
        return None
    named = f" ({label})" if label else ""
    return (
        f"This work order is named in the part change log{named}. The change log is a permanent record of where a "
        "change was made and verified, so the work order cannot be permanently deleted. Soft delete instead."
    )


def document_reference_refusal(db: Session, company_id: int, document_id: int) -> Optional[str]:
    """Say why a document a change-log entry links cannot be physically deleted, or None."""
    count, label = entry_references(db, company_id, document_id=document_id)
    if not count:
        return None
    return (
        f"This document is linked to part change-log entry {label}. The change log is a permanent record of "
        "what changed, so the document must remain available."
    )


def part_reference_count(db: Session, company_id: int, part_id: int) -> int:
    """How many of the active company's entries name ``part_id`` as their part or their component."""
    count, _ = entry_references(db, company_id, part_id=part_id, component_part_id=part_id)
    return count


__all__ = [
    "REQUIRED_AUDIT_DETAIL",
    "CONFLICT_DETAIL",
    "STALE_DETAIL",
    "VERIFY_ROLES",
    "assert_person_writer",
    "can_verify",
    "document_reference_refusal",
    "edit_entry",
    "entry_detail",
    "list_entries",
    "mark_implemented",
    "part_for_read_or_404",
    "part_reference_count",
    "record_entry",
    "respond",
    "supersede",
    "validate_status_filter",
    "verify",
    "withdraw",
    "work_order_reference_refusal",
]
