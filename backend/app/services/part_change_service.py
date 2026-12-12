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
  legacy entry with no author id is verifiable; the audit row carries ``author_unknown``. A
  ``needs_reconfirmation`` change is verifiable only on a job built at its old revision
  (``part_change_era``, PR 13); that verification appends an event and an audit row and never
  writes the entry row.
* A badge-only kiosk session (``user._auth_methods == ["badge"]``: a badge / employee-ID sign-in
  with no PIN) may raise a floor suggestion and nothing else: every other verb answers 403
  :data:`BADGE_ONLY_DETAIL` (:func:`assert_not_badge_only`). Badge + PIN and password sessions pass.

Idempotent create
-----------------
A create may carry a ``request_key``. Under a transaction advisory lock on (company, key) -- a
no-op on SQLite -- the key is looked up first: the same author re-sending it with the same part,
kind, text and links gets the entry it created back (no second row, no second event, no second
audit row; the route answers 200); anyone else, or a re-send whose content differs from the
``recorded`` event's snapshot, is 409. The partial unique index ``uq_part_change_entries_company_request_key`` is the backstop
the route maps the same way when two requests race past the lookup.

:func:`record_entry` is :func:`build_entry` (gates, replay lookup, links, the row, the ``recorded``
event; no audit) followed by :func:`log_entry_recorded` (the required audit row), so a composite
verb (PR 4c's BOM-row change + component bump) can order its own locks between the two.

Floor suggestions from the kiosk (PR 5a)
----------------------------------------
:func:`record_floor_suggestion` is the door ``POST /shop-floor/operations/{operation_id}/change-suggestions``
calls: the single-operator ``/kiosk`` session AND the crew station's 5-minute badge token, which
:func:`assert_person_writer` refuses and whose path fence keeps it off ``/part-change-log``. Its gate
is the narrower :func:`assert_floor_person` (an API token 403 ``API_TOKEN_PART_CHANGE``; any scope
other than none or ``kiosk`` 403) and it creates ONLY a ``floor_suggestion``, ``source='kiosk'``,
through the same insert, ``recorded`` event and required audit row as :func:`record_entry`. The
client sends the text; every link is derived here from the operation (work order, unit, part,
component, active laser nest, and the BOM line only when exactly one line of the work order part's
BOM carries the operation's component -- never a guess). A part-less work order (a standalone laser
job) falls back to the operation's component part, else 409 :data:`FLOOR_NO_PART_DETAIL` (owner
ruling Q3). It never touches the operation's status or any labor record.

Notifications (PR 5c)
---------------------
A created suggestion (floor or office), a recorded engineering change, a response and a verification
each emit one change-log event through :mod:`app.services.part_change_notifications` -- after the
entry and its immutable event are flushed, BEFORE the required audit row, best-effort in a savepoint
(a notification never fails the write). Payloads carry the label, statuses and ids only. A replay,
an edit, mark-implemented, withdraw, supersede and the workbook import emit nothing.

A kiosk suggestion may name a photo (``photo_document_id``) uploaded first through
``POST /shop-floor/operations/{operation_id}/change-suggestions/photo``: a separate evidence link,
kept in the ``recorded`` event's snapshot -- never the entry's CAD ``document_id`` slot -- and only
when that photo is the same person's floor-suggestion photo from the same job
(:func:`_floor_photo_or_404`).

Carry to the same-as parts (PR 10b)
-----------------------------------
``app.services.part_change_carry_service.carry_to_same_as`` writes carried copies (``carried_from_entry_id``,
migration 146) through this module's helpers (:func:`_record_event`, :func:`log_entry_carried`); it
lives in its own module only because it reads ``part_same_as_service`` and ``bom_revision_service``,
both of which import this one. A copy's component is frozen (:func:`edit_entry`, 409), and the
SOURCE's writers may not verify a copy (:func:`verify`, :func:`source_writer_ids`, owner Q12).

Workbook import (PR 4d)
-----------------------
:func:`record_imported_entry` is the import's writer (``source='import'``, the sheet's author --
a mapped user or the initials as written -- the sheet's dates and status, an ``imported`` event
plus ``verified`` / ``responded`` events carrying the sheet's person and date), and
:func:`log_entry_imported` its required audit row; ``part_change_import_service`` calls both and
writes every audit row after its last flush.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session

from app.core.credentials import (
    API_TOKEN_PART_CHANGE,
    KIOSK_TOKEN_SCOPE,
    is_api_token_credential,
    is_interactive_person,
)
from app.db.locks import acquire_generator_lock
from app.db.tenant_filter import tenant_query
from app.models.bom import BOM, BOMItem, BOMSourcing
from app.models.document import Document, DocumentType
from app.models.engineering_change import EngineeringChangeOrder
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.laser_nest_revision import LaserNestRevision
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
    OPEN_STATUSES,
    SCOPE_ALL_UNITS,
    SCOPE_THIS_UNIT_ONLY,
    SOURCE_APP,
    SOURCE_IMPORT,
    SOURCE_KIOSK,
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
from app.models.part_revision import PartRevision
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.schemas.part_change import (
    PartBomChangeCreate,
    PartChangeCarriedFrom,
    PartChangeCarriedTo,
    PartChangeEntryCreate,
    PartChangeEntryDetail,
    PartChangeEntryList,
    PartChangeEntryResponse,
    PartChangeEntryUpdate,
    PartChangeEventResponse,
    PartChangeFloorSuggestionCreate,
    PartChangeImplementedRequest,
    PartChangeNestLink,
    PartChangeNestWorkOrder,
    PartChangeReconfirmRequest,
    PartChangeRespondRequest,
    PartChangeSupersedeRequest,
    PartChangeVerifyRequest,
    PartChangeWithdrawRequest,
    PartChangeWorkOrderUnverified,
)
from app.services import part_change_notifications as notifications
from app.services.audit_service import AuditService
from app.services.company_time import company_today, company_window
from app.services.document_access import visible_document_ids, visible_document_or_404
from app.services.engineering_access import can_engineer
from app.services.laser_nest_parts_read_service import change_entry_nest_links
from app.services.laser_nest_service import active_laser_nest
from app.services.part_change_era import (
    entry_era,
    is_old_revision_work_order,
    naive_utc,
    revision_phrase,
)
from app.services.part_change_lineage import (  # noqa: F401 -- source_writer_ids is re-exported
    RECONFIRM_DECISION_STILL_NEEDED,
    carried_source_writer_ids,
    source_writer_ids,
)
from app.services.part_revision_service import (
    RevisionBump,
    apply_part_revision_bump,
    lock_live_part_or_404,
    log_part_revision_bump,
    normalize_reason,
    normalize_revision_label,
)
from app.services.process_sheet_service import ALLOWED_PHOTO_MIME_TYPES, store_evidence_document

RESOURCE_TYPE = "part_change_entry"
REQUIRED_AUDIT_DETAIL = "The audit record for this change-log entry could not be saved; nothing was changed. Retry."
STALE_DETAIL = "This change-log entry changed. Refresh it before saving again."
CONFLICT_DETAIL = "The change could not be saved because a linked record changed at the same time. Try again."
ENTRY_NOT_FOUND = "Change-log entry not found"
PART_NOT_FOUND = "Part not found"
INSUFFICIENT = "Insufficient permissions"
BADGE_ONLY_DETAIL = "Sign in with your PIN or password to do this."
REQUEST_KEY_CONFLICT_DETAIL = "This request key was already used for a different submission. Refresh the change log."
FINISHED_BEFORE_DETAIL = "This work order finished before the change was recorded."
REQUEST_KEY_LOCK_NAMESPACE = "part_change_request_key"
OPERATION_NOT_FOUND = "Operation not found"
FLOOR_PHOTO_NOT_FOUND = "Photo not found"
# The kiosk suggestion's photo: a key of the ``recorded`` event's snapshot, never an entry column.
PHOTO_EVIDENCE_FIELD = "photo_document_id"
# Event ``changes`` keys that name a document (redacted for a reader who may not open it).
DOCUMENT_CHANGE_KEYS: Tuple[str, ...] = ("document_id", PHOTO_EVIDENCE_FIELD)
FLOOR_NO_PART_DETAIL = (
    "This job has no part to suggest a change against, so the suggestion was not saved. Tell a supervisor."
)
BOM_CHANGE_SELF_DETAIL = (
    "This BOM line's component is the part itself. Record a change to the part on its Change Log tab, and change "
    "its revision on the Revisions tab."
)
BOM_CHANGE_NO_COMPONENT_DETAIL = "This BOM line names no component part, so a change cannot be recorded against it."
BOM_CHANGE_DOCUMENT_DETAIL = (
    "That document belongs to a different part. Link a document of this part, of the line's component, or one that "
    "is not linked to any part."
)
CARRIED_COMPONENT_FROZEN_DETAIL = (
    "{label} was carried from {source} to this part, so the part it names cannot be changed. Record a new change "
    "for the other part instead."
)
CARRIED_SOURCE_WRITER_DETAIL = (
    "You wrote the change this copy was carried from; someone who did not write it must verify it."
)
REVISION_RACE_DETAIL = (
    "This part's revision was changed by another request at the same time; nothing was saved. Reload and retry."
)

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

LINK_FIELDS: Tuple[str, ...] = (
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
# What the ``recorded`` event and the create's audit row snapshot: the links plus the component's
# revision (computed on the server, never sent).
SNAPSHOT_FIELDS: Tuple[str, ...] = LINK_FIELDS + ("component_revision",)


# --------------------------------------------------------------------------- gates


def assert_person_writer(user: Any) -> None:
    """Refuse an API token (its own text) and any non-person credential, before anything is read."""
    if is_api_token_credential(user):
        raise HTTPException(status_code=403, detail=API_TOKEN_PART_CHANGE)
    if not is_interactive_person(user):
        raise HTTPException(status_code=403, detail=INSUFFICIENT)


def assert_floor_person(user: Any) -> None:
    """The floor-suggestion door's gate: a person at the kiosk, never a machine credential.

    Refuses an API token (its own text) and any scoped credential other than the crew station's
    badge token (``scope="kiosk"``, a PERSON at the kiosk per ``app.core.credentials``), before
    anything is read. A scope-less session (the single-operator ``/kiosk``, or the office) passes,
    badge-only included: a badge alone may raise a floor suggestion (owner ruling Q1). Deliberately
    NOT :func:`assert_person_writer`, which keeps refusing a badge token on every other verb.
    """
    if is_api_token_credential(user):
        raise HTTPException(status_code=403, detail=API_TOKEN_PART_CHANGE)
    if getattr(user, "_token_scope", None) not in (None, KIOSK_TOKEN_SCOPE):
        raise HTTPException(status_code=403, detail=INSUFFICIENT)


def is_badge_only_session(user: Any) -> bool:
    """True for a badge / employee-ID sign-in with no PIN (``amr == ["badge"]``)."""
    return list(getattr(user, "_auth_methods", None) or ()) == ["badge"]


def assert_not_badge_only(user: Any) -> None:
    """Owner ruling 2026-12-10: a badge alone may raise a floor suggestion, nothing more (403)."""
    if is_badge_only_session(user):
        raise HTTPException(status_code=403, detail=BADGE_ONLY_DETAIL)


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


def same_unit(left: Optional[str], right: Optional[str]) -> bool:
    return (left or "").strip().casefold() == (right or "").strip().casefold()


# A draft job was never authorized for production and a cancelled one was never built: neither
# can carry evidence that a change was seen on a unit.
UNBUILT_WORK_ORDER_STATUSES = frozenset({WorkOrderStatus.DRAFT.value, WorkOrderStatus.CANCELLED.value})


def _status_value(status: Any) -> str:
    return str(getattr(status, "value", status))


def unbuilt_work_order_detail(work_order: WorkOrder) -> Optional[str]:
    """Why ``work_order`` cannot carry a verification at all (draft / cancelled), or None. One text for
    the verify verb's 409 and the office chip's ``verify_blocked_reason``."""
    status = _status_value(work_order.status)
    if status not in UNBUILT_WORK_ORDER_STATUSES:
        return None
    return f"Work order {work_order.work_order_number} is {status}: a change is verified on a unit from a released job."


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


def _nest_work_order_ids(db: Session, company_id: int, nest_id: int) -> Set[int]:
    """The laser work order(s) that carry nest ``nest_id``: its operation's work order and its
    package's laser child work order. Tenant-scoped.

    The nest is read without an ``is_deleted`` filter on purpose (invariant 3, a historical read):
    the entry names the nest it named, and verify asks where that nest was cut, not whether it can
    still be selected.
    """
    nest = tenant_query(db, LaserNest, company_id).filter(LaserNest.id == nest_id).first()
    if nest is None:
        return set()
    found: Set[int] = set()
    if nest.work_order_operation_id is not None:
        operation_wo = (
            tenant_query(db, WorkOrderOperation, company_id)
            .filter(WorkOrderOperation.id == nest.work_order_operation_id)
            .with_entities(WorkOrderOperation.work_order_id)
            .scalar()
        )
        if operation_wo is not None:
            found.add(operation_wo)
    child_wo = (
        tenant_query(db, LaserNestPackage, company_id)
        .filter(LaserNestPackage.id == nest.package_id)
        .with_entities(LaserNestPackage.child_work_order_id)
        .scalar()
    )
    if child_wo is not None:
        found.add(child_wo)
    return found


def _nest_on_work_order(db: Session, company_id: int, nest_id: int, work_order_id: int) -> bool:
    """True when ``work_order_id`` is a laser work order that carries nest ``nest_id``."""
    return work_order_id in _nest_work_order_ids(db, company_id, nest_id)


def _work_order_carries_entry(db: Session, company_id: int, work_order: WorkOrder, entry: PartChangeEntry) -> bool:
    """Where a change can be seen: a job for the entry's part, for its component, or the laser job
    that cuts its nest (a part-less laser work order has no ``part_id`` to match)."""
    if work_order.part_id is not None and work_order.part_id in (entry.part_id, entry.component_part_id):
        return True
    return entry.laser_nest_id is not None and _nest_on_work_order(db, company_id, entry.laser_nest_id, work_order.id)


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
                elif not same_unit(merged.get("unit_number"), wo_unit):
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
    actor: Optional["ImportedPerson"] = None,
    occurred_on: Optional[date] = None,
) -> PartChangeEvent:
    """Append one event. ``actor`` / ``occurred_on`` override the signed-in user and the default date
    (the workbook import: the sheet's person -- a user or legacy initials -- and the sheet's date)."""
    if actor is not None:
        actor_id, actor_name, initials = actor.user_id, actor.name, actor.initials
    else:
        actor_id, actor_name, initials = user.id, user.full_name, None
    if occurred_on is None:
        occurred_on = entry.occurred_on if kind == EVENT_RECORDED else company_today(db, entry.company_id)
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
        actor_id=actor_id,
        actor_name=actor_name,
        legacy_initials=initials,
        occurred_on=occurred_on,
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


class RecordResult(NamedTuple):
    """What :func:`build_entry` produced: the entry, and whether this call created it (False = a replay)."""

    entry: PartChangeEntry
    created: bool


def _by_request_key(db: Session, company_id: int, request_key: str) -> Optional[PartChangeEntry]:
    return (
        tenant_query(db, PartChangeEntry, company_id)
        .filter(PartChangeEntry.request_key == request_key)
        .populate_existing()
        .first()
    )


def replayed_entry(
    db: Session, company_id: int, user: Any, payload: PartChangeEntryCreate
) -> Optional[PartChangeEntry]:
    """The entry ``payload.request_key`` already created for ``user`` in this company, or None.

    409 when the key belongs to someone else's entry, to the caller's entry for another part or kind,
    or when the text or links differ from what the create recorded (a different submission, never
    silently answered with the wrong record).
    """
    if not payload.request_key:
        return None
    existing = _by_request_key(db, company_id, payload.request_key)
    if existing is None:
        return None
    if existing.author_id != user.id or existing.part_id != payload.part_id or existing.kind != payload.kind:
        raise HTTPException(status_code=409, detail=REQUEST_KEY_CONFLICT_DETAIL)
    if not _same_submission(db, existing, payload):
        raise HTTPException(status_code=409, detail=REQUEST_KEY_CONFLICT_DETAIL)
    return existing


# Link fields the server may fill in itself on create (from the BOM line, the nest revision, the work
# order, or a default): a retry that leaves one of these out still matches what was recorded.
_DERIVED_ON_CREATE = frozenset(
    {"find_number", "component_part_id", "laser_nest_id", "unit_number", "scope", "occurred_on"}
)
_CLEANED_TEXT = frozenset({"title", "description", "find_number", "unit_number"})


def _same_submission(db: Session, existing: PartChangeEntry, payload: PartChangeEntryCreate) -> bool:
    """Whether ``payload`` re-sends what ``existing``'s ``recorded`` event captured.

    Compared against that immutable snapshot -- never the entry's current values -- so a retry after
    a later edit still replays, while a retry whose text or links changed after a lost response is
    a 409 instead of being silently answered with the first submission.
    """
    event = (
        tenant_query(db, PartChangeEvent, existing.company_id)
        .filter(PartChangeEvent.entry_id == existing.id, PartChangeEvent.kind == EVENT_RECORDED)
        .order_by(PartChangeEvent.id)
        .first()
    )
    if event is None or not isinstance(event.changes, dict):  # pragma: no cover - every create writes one
        return False
    recorded: Dict[str, Any] = event.changes
    sent = payload.model_dump(include=set(LINK_FIELDS), exclude_unset=True)
    sent["description"] = payload.description
    for field in LINK_FIELDS:
        value = sent.get(field)
        if field in _CLEANED_TEXT:
            value = _clean(value)
        if value is None and field in _DERIVED_ON_CREATE:
            continue
        if _json(value) != recorded.get(field):
            return False
    return True


def _gate_record(user: Any, payload: PartChangeEntryCreate) -> None:
    assert_person_writer(user)
    if payload.kind == KIND_ENGINEERING_CHANGE:
        assert_not_badge_only(user)
        _require_engineering(user)


def _component_revision(db: Session, company_id: int, component_part_id: Optional[int]) -> Optional[str]:
    if component_part_id is None:
        return None
    component = tenant_query(db, Part, company_id).filter(Part.id == component_part_id).first()
    return _clean(component.revision) if component is not None else None


class _Prepared(NamedTuple):
    """A create's resolved inputs: the live part, its revision snapshot and the link values to write."""

    part: Part
    revision: str
    values: Dict[str, Any]


def _prepare_entry(db: Session, payload: PartChangeEntryCreate, user: Any, *, company_id: int) -> _Prepared:
    """Read the live part and resolve every link (404 / 409 / 422) -- reads only, nothing written."""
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
    return _Prepared(part, revision, values)


def _insert_entry(
    db: Session,
    payload: PartChangeEntryCreate,
    user: Any,
    prepared: _Prepared,
    *,
    company_id: int,
    component_part_revision_id: Optional[int] = None,
    source: str = SOURCE_APP,
    evidence: Optional[Dict[str, Any]] = None,
) -> PartChangeEntry:
    """Add the entry and its ``recorded`` event, flushing both. The component revision is read NOW.

    ``evidence`` (the kiosk's ``photo_document_id``) joins the ``recorded`` event's snapshot only --
    a separate evidence link, not an entry column.
    """
    now = datetime.utcnow()
    status = STATUS_RECORDED if payload.kind == KIND_ENGINEERING_CHANGE else STATUS_OPEN
    entry = PartChangeEntry(
        company_id=company_id,
        part_id=prepared.part.id,
        part_revision=prepared.revision,
        kind=payload.kind,
        status=status,
        component_revision=_component_revision(db, company_id, prepared.values.get("component_part_id")),
        component_part_revision_id=component_part_revision_id,
        author_id=user.id,
        author_name=user.full_name,
        source=source,
        request_key=payload.request_key,
        created_by=user.id,
        created_at=now,
        updated_by=user.id,
        updated_at=now,
        **prepared.values,
    )
    db.add(entry)
    db.flush()
    event = _record_event(
        db,
        entry,
        user,
        kind=EVENT_RECORDED,
        to_status=status,
        changes={**_snapshot(entry), **(evidence or {})},
        now=now,
    )
    notifications.emit_change_event(
        db,
        event_type=(
            notifications.SUGGESTION_CREATED_EVENT_TYPE
            if entry.kind == KIND_FLOOR_SUGGESTION
            else notifications.RECORDED_EVENT_TYPE
        ),
        entry=entry,
        event=event,
        actor=user,
        work_order_id=entry.work_order_id,
        status=status,
    )
    return entry


def build_entry(db: Session, payload: PartChangeEntryCreate, user: Any, *, company_id: int) -> RecordResult:
    """Gates, replay lookup, link resolution, the row and its ``recorded`` event -- everything but the audit.

    A replay (same ``request_key``, same author) returns the existing entry with ``created=False``
    and writes nothing. Otherwise the caller MUST follow with :func:`log_entry_recorded` in the same
    transaction (invariant 2).
    """
    _gate_record(user, payload)
    if payload.request_key:
        acquire_generator_lock(db, f"{REQUEST_KEY_LOCK_NAMESPACE}:{payload.request_key}", company_id)
        existing = replayed_entry(db, company_id, user, payload)
        if existing is not None:
            return RecordResult(existing, False)
    prepared = _prepare_entry(db, payload, user, company_id=company_id)
    return RecordResult(_insert_entry(db, payload, user, prepared, company_id=company_id), True)


def _snapshot(entry: PartChangeEntry) -> Dict[str, Any]:
    return {field: getattr(entry, field) for field in SNAPSHOT_FIELDS if getattr(entry, field) is not None}


def log_entry_recorded(
    db: Session, audit: AuditService, entry: PartChangeEntry, *, extra: Optional[Dict[str, Any]] = None
) -> None:
    """The REQUIRED audit row for an entry :func:`build_entry` just created (reads its event and part).

    ``extra`` is merged into the row's ``extra_data`` (the BOM-row verb names the component bump there).
    """
    event = (
        tenant_query(db, PartChangeEvent, entry.company_id)
        .filter(PartChangeEvent.entry_id == entry.id, PartChangeEvent.kind == EVENT_RECORDED)
        .order_by(PartChangeEvent.id)
        .first()
    )
    if event is None:  # pragma: no cover - build_entry always writes it
        raise RuntimeError(f"{entry_label(entry.id)} has no recorded event")
    part_number = (
        tenant_query(db, Part, entry.company_id)
        .filter(Part.id == entry.part_id)
        .with_entities(Part.part_number)
        .scalar()
    )
    noun = "engineering change" if entry.kind == KIND_ENGINEERING_CHANGE else "floor suggestion"
    _audit(
        audit,
        entry,
        event,
        action="CREATE",
        description=f"Recorded {noun} {entry_label(entry.id)} on part {part_number} rev {entry.part_revision}",
        new_values={"status": entry.status, **_snapshot(entry)},
        extra={**({"request_key": entry.request_key} if entry.request_key else {}), **(extra or {})} or None,
    )


def log_entry_carried(
    audit: AuditService,
    entry: PartChangeEntry,
    event: PartChangeEvent,
    *,
    unit_part_number: Optional[str],
    source: PartChangeEntry,
    reason: str,
    dropped_links: Sequence[str],
) -> None:
    """The REQUIRED audit row for a copy ``carry_to_same_as`` wrote (PR 10b). Written after the last flush."""
    _audit(
        audit,
        entry,
        event,
        action="CREATE",
        description=(
            f"Recorded engineering change {entry_label(entry.id)} on part {unit_part_number} rev "
            f"{entry.part_revision}, carried from {entry_label(source.id)}"
        ),
        new_values={"status": entry.status, **_snapshot(entry)},
        extra={
            "carried_from_entry_id": source.id,
            "carried_from_label": entry_label(source.id),
            "reason": reason,
            **({"dropped_links": list(dropped_links)} if dropped_links else {}),
        },
    )


def record_entry_result(
    db: Session, payload: PartChangeEntryCreate, user: Any, *, company_id: int, audit: AuditService
) -> RecordResult:
    """:func:`build_entry` then, unless it was a replay, :func:`log_entry_recorded`."""
    result = build_entry(db, payload, user, company_id=company_id)
    if result.created:
        log_entry_recorded(db, audit, result.entry)
    return result


def record_entry(
    db: Session, payload: PartChangeEntryCreate, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Record an engineering change or raise a floor suggestion. Gate by ``kind`` (module docstring)."""
    return record_entry_result(db, payload, user, company_id=company_id, audit=audit).entry


# --------------------------------------------------------------------------- floor suggestions (PR 5a)


def _floor_operation_or_404(db: Session, company_id: int, operation_id: int) -> WorkOrderOperation:
    """The active company's operation on a live work order (404 otherwise -- another company's included)."""
    operation = (
        tenant_query(db, WorkOrderOperation, company_id)
        .join(WorkOrder, WorkOrder.id == WorkOrderOperation.work_order_id)
        .filter(
            WorkOrderOperation.id == operation_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if operation is None or operation.work_order is None:
        raise HTTPException(status_code=404, detail=OPERATION_NOT_FOUND)
    return operation


def _live_part_id(db: Session, company_id: int, part_id: Optional[int]) -> Optional[int]:
    if part_id is None:
        return None
    found = (
        tenant_query(db, Part, company_id)
        .filter(Part.id == part_id, Part.is_deleted == False)  # noqa: E712
        .with_entities(Part.id)
        .scalar()
    )
    return found


def single_bom_line_id(db: Session, company_id: int, bom: Optional[BOM], component_part_id: int) -> Optional[int]:
    """The one line of ``bom`` whose component is ``component_part_id``, or None.

    ``bom`` is the BOM the work order builds from (``work_orders.bom_for_work_order``, migration
    144): the revision the job was pinned to, which need not be the part's active BOM any more --
    the find number on the job's traveller is that revision's. Only that one BOM is searched, so a
    line is never borrowed from another revision. None when there is no BOM, when it is
    soft-deleted, when no line matches AND when more than one does: the find number is never
    guessed. An ``obsolete`` BOM is left unlinked too: its find numbers may be stale, and this link
    is derived for the operator rather than chosen by them. (A pinned revision that is merely no
    longer ACTIVE still links -- that is the revision the job builds from.)
    """
    if bom is None or bom.is_deleted or bom.company_id != company_id or bom.status == "obsolete":
        return None
    ids = [
        row[0]
        for row in tenant_query(db, BOMItem, company_id)
        .filter(BOMItem.bom_id == bom.id, BOMItem.component_part_id == component_part_id)
        .with_entities(BOMItem.id)
        .limit(2)
        .all()
    ]
    return ids[0] if len(ids) == 1 else None


def floor_suggestion_create(
    db: Session, company_id: int, operation: WorkOrderOperation, payload: PartChangeFloorSuggestionCreate
) -> PartChangeEntryCreate:
    """The ``floor_suggestion`` create the operation implies: the client's text, the server's links.

    The part is the work order's (the unit part); on a part-less work order (a standalone laser
    job) the operation's component part (owner ruling Q3), else 409 :data:`FLOOR_NO_PART_DETAIL`.
    The component is linked when it is a live part other than the entry's part; the BOM line (and
    with it the find number) only when exactly one line of the BOM the work order builds from (its
    pinned revision, ``bom_for_work_order``) carries that component; the nest when the operation
    has a live one. The unit comes from the work order.
    """
    work_order: WorkOrder = operation.work_order
    part_id: Optional[int]
    if work_order.part_id is not None:
        part_id = _live_part_or_404(db, company_id, work_order.part_id).id
    else:
        part_id = _live_part_id(db, company_id, operation.component_part_id)
        if part_id is None:
            raise HTTPException(status_code=409, detail=FLOOR_NO_PART_DETAIL)
    links: Dict[str, Any] = {"work_order_id": work_order.id}
    component_id = _live_part_id(db, company_id, operation.component_part_id)
    if component_id is not None and component_id != part_id:
        links["component_part_id"] = component_id
        if work_order.part_id == part_id:
            # Lazy import, as the other services do: the endpoint module imports the service layer.
            from app.api.endpoints.work_orders import bom_for_work_order

            bom = bom_for_work_order(db, work_order, company_id)
            bom_item_id = single_bom_line_id(db, company_id, bom, component_id)
            if bom_item_id is not None:
                links["bom_item_id"] = bom_item_id
    nest = active_laser_nest(operation)
    if nest is not None:
        links["laser_nest_id"] = nest.id
    if payload.title is not None:
        links["title"] = payload.title
    if payload.request_key is not None:
        links["request_key"] = payload.request_key
    return PartChangeEntryCreate(kind=KIND_FLOOR_SUGGESTION, part_id=part_id, description=payload.description, **links)


def replayed_floor_suggestion(
    db: Session, company_id: int, user: Any, operation_id: int, payload: PartChangeFloorSuggestionCreate
) -> Optional[PartChangeEntry]:
    """The suggestion ``payload.request_key`` already created for ``user`` from this operation's job, or None.

    409 when the key belongs to anyone else's entry, to an entry that is not a kiosk floor
    suggestion, to one raised on another work order, or when the text differs from what the
    ``recorded`` event captured. Compared on the text and the work order only -- never on the
    links the server derives, which may have moved since (a nest replaced, a BOM line added).
    """
    if not payload.request_key:
        return None
    existing = _by_request_key(db, company_id, payload.request_key)
    if existing is None:
        return None
    operation = _floor_operation_or_404(db, company_id, operation_id)
    event = (
        tenant_query(db, PartChangeEvent, company_id)
        .filter(PartChangeEvent.entry_id == existing.id, PartChangeEvent.kind == EVENT_RECORDED)
        .order_by(PartChangeEvent.id)
        .first()
    )
    recorded: Dict[str, Any] = event.changes if event is not None and isinstance(event.changes, dict) else {}
    if (
        existing.author_id != user.id
        or existing.kind != KIND_FLOOR_SUGGESTION
        or existing.source != SOURCE_KIOSK
        or recorded.get("work_order_id") != operation.work_order_id
        or recorded.get("description") != _clean(payload.description)
        or recorded.get("title") != _clean(payload.title)
        or recorded.get(PHOTO_EVIDENCE_FIELD) != payload.photo_document_id
    ):
        raise HTTPException(status_code=409, detail=REQUEST_KEY_CONFLICT_DETAIL)
    return existing


def record_floor_suggestion(
    db: Session,
    operation_id: int,
    payload: PartChangeFloorSuggestionCreate,
    user: Any,
    *,
    company_id: int,
    audit: AuditService,
) -> RecordResult:
    """Raise a floor suggestion from the kiosk against the job an operation belongs to.

    Gate (:func:`assert_floor_person`), then -- under the request-key lock -- a same-actor replay
    returns the earlier entry with nothing written; otherwise the links are derived from the
    operation, the entry (``source='kiosk'``) and its ``recorded`` event are written, and the
    REQUIRED audit row follows (``extra_data`` names the channel and the operation; ``AuditService``
    folds in the session's ``auth_methods``). Reads the operation but never writes it, its work
    order or any labor record. Nothing here commits.
    """
    assert_floor_person(user)
    if payload.request_key:
        acquire_generator_lock(db, f"{REQUEST_KEY_LOCK_NAMESPACE}:{payload.request_key}", company_id)
        existing = replayed_floor_suggestion(db, company_id, user, operation_id, payload)
        if existing is not None:
            return RecordResult(existing, False)
    operation = _floor_operation_or_404(db, company_id, operation_id)
    evidence: Dict[str, Any] = {}
    if payload.photo_document_id is not None:
        evidence[PHOTO_EVIDENCE_FIELD] = _floor_photo_or_404(
            db, company_id, user, operation, payload.photo_document_id
        ).id
    create = floor_suggestion_create(db, company_id, operation, payload)
    prepared = _prepare_entry(db, create, user, company_id=company_id)
    entry = _insert_entry(db, create, user, prepared, company_id=company_id, source=SOURCE_KIOSK, evidence=evidence)
    log_entry_recorded(
        db,
        audit,
        entry,
        extra={
            "channel": SOURCE_KIOSK,
            "operation_id": operation.id,
            "credential_scope": getattr(user, "_token_scope", None) or "session",
            **evidence,
        },
    )
    return RecordResult(entry, True)


def _floor_photo_or_404(
    db: Session, company_id: int, user: Any, operation: WorkOrderOperation, document_id: int
) -> Document:
    """The photo a kiosk suggestion may name: the SAME person's image evidence on the SAME job, else 404.

    Visibility first (:func:`visible_document_or_404`, so nothing about another document leaks),
    then: uploaded by ``user``, a QUALITY_RECORD on the operation's work order, an image type. One
    404 for every miss -- the suggestion door never links somebody else's document.
    """
    document = visible_document_or_404(db, company_id, user, document_id)
    if (
        document.created_by != user.id
        or document.work_order_id != operation.work_order_id
        or document.document_type != DocumentType.QUALITY_RECORD
        or (document.mime_type or "") not in ALLOWED_PHOTO_MIME_TYPES
    ):
        raise HTTPException(status_code=404, detail=FLOOR_PHOTO_NOT_FOUND)
    return document


def store_floor_suggestion_photo(
    db: Session,
    operation_id: int,
    *,
    content: bytes,
    filename: Optional[str],
    content_type: Optional[str],
    user: Any,
    company_id: int,
    audit: AuditService,
) -> Document:
    """Store a photo for a kiosk suggestion on the operation's job (the step-evidence path). Nothing commits.

    Same gate as the suggestion (:func:`assert_floor_person`); the operation must be the active
    company's on a live work order (404). The photo is a released QUALITY_RECORD document on the
    work order, written through ``process_sheet_service.store_evidence_document`` (no new storage),
    with a REQUIRED audit row. Its id is then sent as ``photo_document_id`` on the suggestion.
    """
    assert_floor_person(user)
    operation = _floor_operation_or_404(db, company_id, operation_id)
    work_order: WorkOrder = operation.work_order
    where = f"{work_order.work_order_number} op {operation.operation_number or operation.sequence}"
    document = store_evidence_document(
        db,
        company_id,
        content=content,
        filename=filename,
        content_type=content_type,
        allowed_types=ALLOWED_PHOTO_MIME_TYPES,
        unsupported_for="a suggestion photo",
        storage_folder="suggestion-photos",
        title=f"Suggestion photo — {where}",
        description="Photo for a floor change suggestion",
        work_order_id=work_order.id,
        user=user,
    )
    audit.log_required(
        AuditService.ACTIONS["CREATE"],
        "document",
        resource_id=document.id,
        resource_identifier=document.document_number,
        description=f"Uploaded a floor suggestion photo for {where}",
        new_values={
            "document_type": DocumentType.QUALITY_RECORD.value,
            "work_order_id": work_order.id,
            "file_size": document.file_size,
            "mime_type": document.mime_type,
        },
        extra_data={
            "channel": SOURCE_KIOSK,
            "operation_id": operation.id,
            "credential_scope": getattr(user, "_token_scope", None) or "session",
        },
        company_id=company_id,
    )
    return document


# --------------------------------------------------------------------------- workbook import (PR 4d)


@dataclass(frozen=True)
class ImportedPerson:
    """Who a workbook cell names: a mapped user (``user_id`` + ``name``) and/or the initials as written.

    At least one of ``user_id`` / ``initials`` is set (the entry's ``AUTHOR_CHECK`` and the event's
    ``EVENT_ACTOR_CHECK``). The import keeps the sheet's initials even when they are mapped, so the
    record still says what the workbook said (D14).
    """

    user_id: Optional[int]
    name: Optional[str]
    initials: Optional[str]


@dataclass(frozen=True)
class ImportedVerification:
    on: date
    by: ImportedPerson


@dataclass(frozen=True)
class ImportedResponse:
    text: str
    on: date
    by: ImportedPerson
    decision: Optional[str]


@dataclass(frozen=True)
class ImportedEntrySpec:
    """One workbook group the importer resolved: everything :func:`record_imported_entry` writes.

    ``import_source_ref`` is the importer's stable key (``ucl1|{drawing}|{find}|{group}|{occ}``);
    ``provenance`` (sheet, row, source hash, ...) is snapshotted onto the ``imported`` event.
    """

    part_id: int
    kind: str
    status: str
    description: str
    occurred_on: date
    author: ImportedPerson
    import_source_ref: str
    find_number: Optional[str] = None
    component_part_id: Optional[int] = None
    bom_item_id: Optional[int] = None
    implemented_by_entry_id: Optional[int] = None
    verification: Optional[ImportedVerification] = None
    response: Optional[ImportedResponse] = None
    provenance: Dict[str, Any] = dataclass_field(default_factory=dict)


IMPORTED_STATUSES = {
    KIND_ENGINEERING_CHANGE: frozenset({STATUS_RECORDED, STATUS_VERIFIED}),
    KIND_FLOOR_SUGGESTION: frozenset(
        {STATUS_OPEN, STATUS_UNDER_REVIEW, STATUS_APPROVED, STATUS_REJECTED, STATUS_IMPLEMENTED}
    ),
}


class ImportedEntryResult(NamedTuple):
    """What :func:`record_imported_entry` wrote: the entry and its ``imported`` event (for the audit row)."""

    entry: PartChangeEntry
    imported_event: PartChangeEvent


def record_imported_entry(
    db: Session, spec: ImportedEntrySpec, user: Any, *, company_id: int, part: Optional[Part] = None
) -> ImportedEntryResult:
    """Write one entry from the change-log workbook (``source='import'``) with its events. No audit row.

    The import's own writer, beside :func:`build_entry` (which always writes ``source='app'``, the
    signed-in author and today's event dates). Here the author is the sheet's person (a mapped
    user or legacy initials), every date is the sheet's, and the status is the sheet's: an
    engineering change ``recorded`` or ``verified`` (the import-only ``VERIFIED_CHECK`` waiver --
    the workbook names no work order or unit), a floor suggestion in any of its five statuses
    (``implemented`` needs ``implemented_by_entry_id``, an engineering change on the same part).
    Events: one ``imported`` (actor = the person running the import), then ``verified`` and
    ``responded`` with the sheet's person and date when the sheet carries them.

    The caller (``part_change_import_service``) has already validated every value, resolved the
    part, BOM line and people against the active company and refused a duplicate ref; the
    ``(company_id, import_source_ref)`` unique is the backstop. The caller MUST follow with
    :func:`log_entry_imported` in the same transaction (invariant 2).
    """
    assert_person_writer(user)
    assert_not_badge_only(user)
    if spec.status not in IMPORTED_STATUSES.get(spec.kind, ()):
        raise HTTPException(status_code=422, detail=f"An imported {spec.kind} cannot be {spec.status}.")
    if (spec.status == STATUS_VERIFIED) != (spec.verification is not None):
        raise HTTPException(
            status_code=422, detail="An imported change is verified exactly when it carries a verification."
        )
    if spec.response is not None and spec.kind != KIND_FLOOR_SUGGESTION:
        raise HTTPException(status_code=422, detail="Only a floor suggestion carries an engineering response.")
    if spec.author.user_id is None and not spec.author.initials:
        raise HTTPException(status_code=422, detail="An imported entry needs an author or the initials as written.")
    # ``part``: the caller's already-loaded, tenant-scoped unit (one read per sheet, not per entry);
    # anything that is not exactly this company's row for ``spec.part_id`` is re-read from the database.
    if part is None or part.id != spec.part_id or part.company_id != company_id:
        part = tenant_query(db, Part, company_id).filter(Part.id == spec.part_id).first()
    if part is None:
        raise HTTPException(status_code=404, detail=PART_NOT_FOUND)
    revision = (part.revision or "").strip()
    if not revision:
        raise HTTPException(status_code=409, detail="Set the part's revision before recording a change against it.")
    if spec.status == STATUS_IMPLEMENTED:
        change = (
            tenant_query(db, PartChangeEntry, company_id)
            .filter(PartChangeEntry.id == spec.implemented_by_entry_id)
            .first()
        )
        if change is None or change.part_id != part.id or change.kind != KIND_ENGINEERING_CHANGE:
            raise HTTPException(
                status_code=422, detail="An implemented suggestion needs an engineering change on its part."
            )

    now = datetime.utcnow()
    verification, response = spec.verification, spec.response
    entry = PartChangeEntry(
        company_id=company_id,
        part_id=part.id,
        part_revision=revision,
        kind=spec.kind,
        status=spec.status,
        description=_required_text(spec.description, "description"),
        find_number=_clean(spec.find_number),
        component_part_id=spec.component_part_id,
        component_revision=_component_revision(db, company_id, spec.component_part_id),
        bom_item_id=spec.bom_item_id,
        implemented_by_entry_id=spec.implemented_by_entry_id if spec.status == STATUS_IMPLEMENTED else None,
        scope=SCOPE_ALL_UNITS,
        author_id=spec.author.user_id,
        author_name=spec.author.name,
        legacy_initials=spec.author.initials,
        occurred_on=spec.occurred_on,
        verified_by=verification.by.user_id if verification else None,
        # The sheet gives a company-local DAY: store that day's local midnight as naive UTC, so the
        # Central display reads the sheet's date (UTC midnight would show the evening before).
        verified_at=company_window(db, company_id, verification.on, verification.on)[0] if verification else None,
        response_text=response.text if response else None,
        response_by=response.by.user_id if response else None,
        response_on=response.on if response else None,
        source=SOURCE_IMPORT,
        import_source_ref=spec.import_source_ref,
        created_by=user.id,
        created_at=now,
        updated_by=user.id,
        updated_at=now,
    )
    db.add(entry)
    db.flush()
    imported_event = _record_event(
        db,
        entry,
        user,
        kind=EVENT_IMPORTED,
        to_status=entry.status,
        changes={
            **_snapshot(entry),
            "import_source_ref": spec.import_source_ref,
            "legacy_initials": spec.author.initials,
            **spec.provenance,
        },
        now=now,
        occurred_on=spec.occurred_on,
    )
    if verification is not None:
        _record_event(
            db,
            entry,
            user,
            kind=EVENT_VERIFIED,
            from_status=STATUS_RECORDED,
            to_status=STATUS_VERIFIED,
            now=now,
            actor=verification.by,
            occurred_on=verification.on,
        )
    if response is not None:
        _record_event(
            db,
            entry,
            user,
            kind=EVENT_RESPONDED,
            from_status=STATUS_OPEN,
            to_status=entry.status,
            body=response.text,
            decision=response.decision,
            now=now,
            actor=response.by,
            occurred_on=response.on,
        )
    return ImportedEntryResult(entry, imported_event)


def log_entry_imported(
    db: Session,
    audit: AuditService,
    entry: PartChangeEntry,
    *,
    extra: Dict[str, Any],
    event: Optional[PartChangeEvent] = None,
    part_number: Optional[str] = None,
) -> None:
    """The REQUIRED audit row for an entry :func:`record_imported_entry` just wrote (``extra``: sheet, row, ...).

    ``event`` / ``part_number``: what the importer already holds (the result's ``imported_event``, the
    unit's number), so a large import does not re-read them per entry; either is looked up when absent.
    """
    if event is None or event.entry_id != entry.id or event.kind != EVENT_IMPORTED:
        event = (
            tenant_query(db, PartChangeEvent, entry.company_id)
            .filter(PartChangeEvent.entry_id == entry.id, PartChangeEvent.kind == EVENT_IMPORTED)
            .order_by(PartChangeEvent.id)
            .first()
        )
    if event is None:  # pragma: no cover - record_imported_entry always writes it
        raise RuntimeError(f"{entry_label(entry.id)} has no imported event")
    if part_number is None:
        part_number = (
            tenant_query(db, Part, entry.company_id)
            .filter(Part.id == entry.part_id)
            .with_entities(Part.part_number)
            .scalar()
        )
    noun = "engineering change" if entry.kind == KIND_ENGINEERING_CHANGE else "floor suggestion"
    _audit(
        audit,
        entry,
        event,
        action="CREATE",
        description=f"Imported {noun} {entry_label(entry.id)} on part {part_number} rev {entry.part_revision}",
        new_values={
            "status": entry.status,
            "source": entry.source,
            "import_source_ref": entry.import_source_ref,
            "legacy_initials": entry.legacy_initials,
            "author_id": entry.author_id,
            **_snapshot(entry),
        },
        extra={"source": "change_log_import", **extra},
    )


# --------------------------------------------------------------------------- record from a BOM line (PR 4c)


def _bom_change_as_create(part_id: int, payload: PartBomChangeCreate) -> PartChangeEntryCreate:
    """The ``POST /part-change-log`` body this BOM-row change is: an engineering change with the same links.

    Only the fields the caller SENT are set, so the replay comparison (``_same_submission``) treats
    an omitted field exactly as the plain create does.
    """
    sent = payload.model_dump(exclude_unset=True, exclude={"bump"})
    sent["description"] = payload.description
    sent["bom_item_id"] = payload.bom_item_id
    return PartChangeEntryCreate(kind=KIND_ENGINEERING_CHANGE, part_id=part_id, **sent)


def replayed_bom_change(
    db: Session, company_id: int, user: Any, part_id: int, payload: PartBomChangeCreate
) -> Optional[PartChangeEntry]:
    """The entry ``payload.request_key`` already created for ``user`` from this BOM line, or None.

    The plain create's replay rules (409 for another author, part, kind or content), plus: the earlier
    submission must have bumped the component exactly when this one asks to, and to the same label.
    """
    existing = replayed_entry(db, company_id, user, _bom_change_as_create(part_id, payload))
    if existing is None:
        return None
    revision_id = existing.component_part_revision_id
    if (payload.bump is None) != (revision_id is None):
        raise HTTPException(status_code=409, detail=REQUEST_KEY_CONFLICT_DETAIL)
    if payload.bump is not None:
        row = tenant_query(db, PartRevision, company_id).filter(PartRevision.id == revision_id).first()
        label = (payload.bump.new_revision or "").strip().upper()
        if row is None or row.revision != label:
            raise HTTPException(status_code=409, detail=REQUEST_KEY_CONFLICT_DETAIL)
    return existing


def _assert_document_on_unit_or_component(
    db: Session, company_id: int, document_id: Optional[int], unit_id: int, component_id: int
) -> None:
    """A linked document must belong to the unit, to the line's component, or to no part (422).

    ``_resolve_links`` has already proved it is the company's and visible to the caller; this only
    keeps a third part's drawing from being recorded -- and, with a bump, cited -- as this change's.
    """
    if document_id is None:
        return
    owner = tenant_query(db, Document, company_id).filter(Document.id == document_id).with_entities(Document.part_id)
    owner_id = owner.scalar()
    if owner_id is not None and owner_id not in (unit_id, component_id):
        raise HTTPException(status_code=422, detail=BOM_CHANGE_DOCUMENT_DETAIL)


def assemblies_using_component(db: Session, company_id: int, component_id: int, *, excluding: int) -> List[Part]:
    """Every OTHER live assembly whose live BOM lists ``component_id`` -- what ``GET /parts/{id}/where-used`` shows.

    Each predicate is tenant-scoped on its own (the line, its BOM and the parent part), and deleted
    BOMs and deleted parents are left out, the same rows the where-used read returns.
    """
    return (
        db.query(Part)
        .join(BOM, BOM.part_id == Part.id)
        .join(BOMItem, BOMItem.bom_id == BOM.id)
        .filter(
            BOMItem.component_part_id == component_id,
            BOMItem.company_id == company_id,
            BOM.company_id == company_id,
            BOM.is_deleted == False,  # noqa: E712
            Part.company_id == company_id,
            Part.is_deleted == False,  # noqa: E712
            Part.id != excluding,
        )
        .distinct()
        .order_by(Part.part_number)
        .all()
    )


def _assert_where_used_confirmed(
    db: Session, company_id: int, component: Part, unit_id: int, confirmed: Sequence[int]
) -> None:
    """Owner decision 2026-12-10: a shared component is bumped only after a where-used confirmation (409).

    Every other assembly using it must be in ``confirmed``. Read after the component's row lock is
    taken, so a usage COMMITTED after the caller looked is caught. It is not serialized against a BOM
    line still being written: adding a BOM line does not lock the component's part row, so a line a
    concurrent transaction commits after this read is not seen (accepted -- the bump's own audit row
    and ``part_revisions`` history still record it). An id the caller listed that no longer uses the
    component is ignored (confirming more than needed is harmless).
    """
    confirmed_ids = set(confirmed)
    missing = [
        other
        for other in assemblies_using_component(db, company_id, component.id, excluding=unit_id)
        if other.id not in confirmed_ids
    ]
    if missing:
        names = ", ".join(other.part_number for other in missing)
        raise HTTPException(
            status_code=409,
            detail=(
                f"Component {component.part_number} is also used on {names}. Its revision changes for every "
                "assembly that uses it: confirm each one (confirm_used_on_part_ids) and retry."
            ),
        )


def record_bom_change(
    db: Session,
    part_id: int,
    payload: PartBomChangeCreate,
    user: Any,
    *,
    company_id: int,
    audit: AuditService,
) -> RecordResult:
    """Record an engineering change from a line of ``part_id``'s BOM and, optionally, bump the line's COMPONENT.

    The entry stays on the unit (``part_id``) at the unit's unchanged revision; the bump, when asked
    for, moves ``bom_item.component_part_id`` -- resolved here from the line, never sent -- through
    the one revision writer (:func:`apply_part_revision_bump`). Without ``bump`` this is exactly
    ``POST /part-change-log`` for an engineering change on that line.

    Order (all in the caller's one transaction; nothing commits here):

    1. gates -- every API token and non-person 403, a badge-only session 403, Admin / Manager or the
       Engineering grant -- before anything is read;
    2. the bump label and reason are normalized (422) before any lock;
    3. ``request_key``: advisory lock, then a same-author replay returns the entry (``created=False``);
    4. the unit is read live (404) and every link resolved (404 / 422); the line must be on the
       unit's live BOM (404); its component must not be the unit (422); a linked document must be
       the unit's, the component's or no part's (422);
    5. with a bump: the component is row-locked live (404), refused when customer-supplied -- the part
       flag or the line's ``sourcing`` (422) -- or
       when its revision is not ``expected_current_revision`` (409) or when another assembly using
       it was not confirmed (409); then the bump is written and flushed, citing the entry's
       document and ECO -- which also sends the COMPONENT's open all-units engineering changes back
       for re-confirmation (PR 11; the component's entries are locked after the component);
    6. the entry and its ``recorded`` event are written and flushed, snapshotting the component's
       revision (the new one, after a bump) and the bump row;
    7. the REQUIRED audit rows last -- the bump's and its carried rows, then the entry's -- so the
       global audit-chain lock is never held while a row lock is awaited.
    """
    assert_person_writer(user)
    assert_not_badge_only(user)
    _require_engineering(user)
    if payload.bump is not None:
        label = normalize_revision_label(payload.bump.new_revision)
        reason = normalize_reason(payload.bump.reason)
    create = _bom_change_as_create(part_id, payload)
    if payload.request_key:
        acquire_generator_lock(db, f"{REQUEST_KEY_LOCK_NAMESPACE}:{payload.request_key}", company_id)
        existing = replayed_bom_change(db, company_id, user, part_id, payload)
        if existing is not None:
            return RecordResult(existing, False)

    prepared = _prepare_entry(db, create, user, company_id=company_id)
    unit = prepared.part
    component_id = prepared.values.get("component_part_id")
    if component_id is None:
        raise HTTPException(status_code=422, detail=BOM_CHANGE_NO_COMPONENT_DETAIL)
    if component_id == unit.id:
        raise HTTPException(status_code=422, detail=BOM_CHANGE_SELF_DETAIL)
    _assert_document_on_unit_or_component(db, company_id, prepared.values.get("document_id"), unit.id, component_id)

    bump: Optional[RevisionBump] = None
    component: Optional[Part] = None
    if payload.bump is not None:
        component = lock_live_part_or_404(db, company_id, component_id)
        # Either half says "customer-furnished": the part flag, or this assembly's own line. The two
        # agree when a line is written, but clearing the part flag later leaves the line as it was.
        line_sourcing = (
            tenant_query(db, BOMItem, company_id)
            .filter(BOMItem.id == prepared.values.get("bom_item_id"))
            .with_entities(BOMItem.sourcing)
            .scalar()
        )
        if component.customer_supplied or line_sourcing == BOMSourcing.CUSTOMER_SUPPLIED.value:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Component {component.part_number} is customer-supplied: its revision is the customer's, so it "
                    "is not changed here. Record the change without a revision bump."
                ),
            )
        # A blank legacy revision reads as 'A', exactly as the revision writer records it as previous.
        current = (component.revision or "").strip() or "A"
        if current.upper() != payload.bump.expected_current_revision.strip().upper():
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Component {component.part_number} is now at revision {current}, not "
                    f"{payload.bump.expected_current_revision.strip()}. Refresh and retry."
                ),
            )
        _assert_where_used_confirmed(db, company_id, component, unit.id, payload.bump.confirm_used_on_part_ids)
        # The writer also carries the COMPONENT's own open all-units changes forward (PR 11); the new
        # entry below is on the unit and is inserted after, so it is never carried.
        bump = apply_part_revision_bump(
            db,
            component,
            label,
            reason,
            user,
            company_id=company_id,
            carry_source="bom_change",
            source_document_id=prepared.values.get("document_id"),
            eco_id=prepared.values.get("eco_id"),
        )

    entry = _insert_entry(
        db,
        create,
        user,
        prepared,
        company_id=company_id,
        component_part_revision_id=bump.row.id if bump is not None else None,
    )

    if bump is not None and component is not None:
        log_part_revision_bump(
            audit,
            component,
            bump,
            company_id=company_id,
            extra_data={
                "part_change_entry_id": entry.id,
                "unit_part_id": unit.id,
                "bom_item_id": entry.bom_item_id,
            },
        )
        log_entry_recorded(
            db,
            audit,
            entry,
            extra={
                "part_revision_id": bump.row.id,
                "component_revision_from": bump.previous,
                "component_revision_to": bump.label,
            },
        )
    else:
        log_entry_recorded(db, audit, entry)
    return RecordResult(entry, True)


def edit_entry(
    db: Session, entry_id: int, payload: PartChangeEntryUpdate, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Edit an entry's text and links while it is ``recorded`` / ``open``. Engineering only."""
    assert_person_writer(user)
    assert_not_badge_only(user)
    _require_engineering(user)
    entry = _lock_entry_or_404(db, company_id, entry_id)
    _expect_version(entry, payload.expected_version)
    _require_status(entry, EDITABLE_STATUSES, "edited")
    part = tenant_query(db, Part, company_id).filter(Part.id == entry.part_id).first()
    sent = {field: getattr(payload, field) for field in payload.model_fields_set if field in LINK_FIELDS}
    current = {field: getattr(entry, field) for field in LINK_FIELDS}
    updates = _resolve_links(db, company_id, user, part, sent, current)
    changes = {field: [current[field], value] for field, value in updates.items() if current[field] != value}
    if entry.carried_from_entry_id is not None and "component_part_id" in changes:
        # Owner Q6 (PR 10b): a carried copy names the same-as part it was carried to; changing (or
        # clearing) that part -- directly or through a BOM line naming another component -- would make
        # it describe a different item while still claiming to be the copy. Judged on the COMPUTED
        # change, before the first setattr.
        raise HTTPException(
            status_code=409,
            detail=CARRIED_COMPONENT_FROZEN_DETAIL.format(
                label=entry_label(entry.id), source=entry_label(entry.carried_from_entry_id)
            ),
        )
    if "component_part_id" in changes:
        # The snapshot follows the component; a revision row recorded against the old one no longer applies.
        new_component = changes["component_part_id"][1]
        for field, value in (
            ("component_revision", _component_revision(db, company_id, new_component)),
            ("component_part_revision_id", None),
        ):
            if getattr(entry, field) != value:
                changes[field] = [getattr(entry, field), value]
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
    assert_not_badge_only(user)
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
    notifications.emit_change_event(
        db,
        event_type=notifications.RESPONDED_EVENT_TYPE,
        entry=entry,
        event=event,
        actor=user,
        work_order_id=entry.work_order_id,
        **({"old_status": previous, "new_status": entry.status} if changed else {"status": entry.status}),
    )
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
    assert_not_badge_only(user)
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


VERIFIABLE_STATUSES = frozenset({STATUS_RECORDED, STATUS_NEEDS_RECONFIRMATION})


def new_revision_work_detail(entry: PartChangeEntry, work_order: WorkOrder) -> str:
    """409: a ``needs_reconfirmation`` change verified on a job that is not old-revision work."""
    label = entry_label(entry.id)
    return (
        f"Work order {work_order.work_order_number} was released after this part moved past "
        f"{revision_phrase(entry.part_revision)}; engineering must re-confirm {label} before it can be "
        "verified on new work."
    )


def already_verified_since_detail(entry: PartChangeEntry) -> str:
    """409: a ``needs_reconfirmation`` change already verified on an old-revision job."""
    return (
        f"{entry_label(entry.id)} has already been verified on a job built at "
        f"{revision_phrase(entry.part_revision)} since the revision change."
    )


def verify(
    db: Session, entry_id: int, payload: PartChangeVerifyRequest, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Record that a change was seen on a unit built on a work order for this part, its component or its nest (D4).

    A ``recorded`` change moves to ``verified`` (with its ``verified_*`` snapshot). A
    ``needs_reconfirmation`` change (the part moved to a new revision since, unit change log PR 13) is
    verifiable only on an OLD-revision job (``part_change_era``) and only once since the revision
    change; that verification is evidence the old-revision unit was built per the change, not
    engineering's answer for the new drawing, so it appends a ``verified`` event (from and to
    ``needs_reconfirmation``) and a required audit row and never writes the entry row: status,
    ``verified_*`` and ``version`` all stay as they were (owner Q3, 2026-12-12).
    """
    assert_person_writer(user)
    assert_not_badge_only(user)
    if not can_verify(user):
        raise HTTPException(status_code=403, detail=INSUFFICIENT)
    entry = _lock_entry_or_404(db, company_id, entry_id)
    _expect_version(entry, payload.expected_version)
    _require_kind(entry, KIND_ENGINEERING_CHANGE, "verified")
    _require_status(entry, VERIFIABLE_STATUSES, "verified")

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
    if user.id in carried_source_writer_ids(db, company_id, entry):
        # Owner Q12 (PR 10b): a carried copy's words are the source's; its writers do not verify it either.
        # Read through the re-confirmation chain: a copy re-confirmed at a new revision is still that copy.
        raise HTTPException(status_code=403, detail=CARRIED_SOURCE_WRITER_DETAIL)

    work_order = _live_work_order_or_404(db, company_id, payload.work_order_id)
    unbuilt = unbuilt_work_order_detail(work_order)
    if unbuilt is not None:
        raise HTTPException(status_code=409, detail=unbuilt)
    if not _work_order_carries_entry(db, company_id, work_order, entry):
        raise HTTPException(
            status_code=422, detail=f"Work order {work_order.work_order_number} is not for this change's part."
        )
    if work_order.actual_end is not None and naive_utc(work_order.actual_end) < naive_utc(entry.created_at):
        raise HTTPException(status_code=422, detail=FINISHED_BEFORE_DETAIL)
    wo_unit = _clean(work_order.unit_number)
    unit = _clean(payload.unit_number)
    if unit is not None and not same_unit(unit, wo_unit):
        raise HTTPException(
            status_code=422, detail=f"unit_number does not match work order {work_order.work_order_number}'s unit."
        )
    unit = unit if unit is not None else wo_unit
    if entry.scope == SCOPE_THIS_UNIT_ONLY and not same_unit(unit, entry.unit_number):
        raise HTTPException(
            status_code=422, detail=f"This change applies only to unit {entry.unit_number}; verify it on that unit."
        )
    if entry.status == STATUS_NEEDS_RECONFIRMATION:
        return _verify_on_old_revision_job(db, entry, payload, user, work_order, unit, company_id, audit)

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
    notifications.emit_change_event(
        db,
        event_type=notifications.VERIFIED_EVENT_TYPE,
        entry=entry,
        event=event,
        actor=user,
        work_order_id=work_order.id,
        status=STATUS_VERIFIED,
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


def _verify_on_old_revision_job(
    db: Session,
    entry: PartChangeEntry,
    payload: PartChangeVerifyRequest,
    user: Any,
    work_order: WorkOrder,
    unit: Optional[str],
    company_id: int,
    audit: AuditService,
) -> PartChangeEntry:
    """:func:`verify`'s ``needs_reconfirmation`` branch (unit change log PR 13). The caller holds the entry
    lock and has run every shared check (credentials, independence, the work order's link and unit).

    The era is read AFTER that lock, so a second concurrent old-job verify (which the unmoved ``version``
    cannot catch) waits and then sees the first one's event. NO attribute of the entry is assigned --
    not even ``_touch`` -- so the mapper issues no UPDATE and ``version_id_col`` does not move: an open
    Reconfirm dialog is not made stale by a floor verify.
    """
    era = entry_era(db, company_id, entry.id)
    if era.carry_at is None or not is_old_revision_work_order(work_order, era.carry_at):
        raise HTTPException(status_code=409, detail=new_revision_work_detail(entry, work_order))
    if era.verified_since:
        raise HTTPException(status_code=409, detail=already_verified_since_detail(entry))

    now = datetime.utcnow()
    event = _record_event(
        db,
        entry,
        user,
        kind=EVENT_VERIFIED,
        from_status=STATUS_NEEDS_RECONFIRMATION,
        to_status=STATUS_NEEDS_RECONFIRMATION,
        body=_clean(payload.note),
        work_order_id=work_order.id,
        unit_number=unit,
        changes={
            "part_revision": entry.part_revision,
            "carry_event_id": era.carry_event_id,
            "old_revision_job": True,
        },
        now=now,
    )
    notifications.emit_change_event(
        db,
        event_type=notifications.VERIFIED_EVENT_TYPE,
        entry=entry,
        event=event,
        actor=user,
        work_order_id=work_order.id,
        status=STATUS_NEEDS_RECONFIRMATION,
    )
    _audit(
        audit,
        entry,
        event,
        action="UPDATE",
        description=(
            f"Verified change {entry_label(entry.id)} on {revision_phrase(entry.part_revision)} work order "
            f"{work_order.work_order_number}" + (f" unit {unit}" if unit else "") + " (re-confirmation pending)"
        ),
        old_values={"status": STATUS_NEEDS_RECONFIRMATION},
        new_values={"status": STATUS_NEEDS_RECONFIRMATION},
        extra={
            "awaiting_reconfirmation": True,
            "verified_work_order_id": work_order.id,
            "verified_unit_number": unit,
            "author_unknown": entry.author_id is None,
        },
    )
    return entry


def withdraw(
    db: Session, entry_id: int, payload: PartChangeWithdrawRequest, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Withdraw an engineering change (a status, never a delete). Engineering only; a reason is required."""
    assert_person_writer(user)
    assert_not_badge_only(user)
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
    assert_not_badge_only(user)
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


# --------------------------------------------------------------------------- carry forward on a revision bump (PR 7b, PR 11)

# RECONFIRM_DECISION_STILL_NEEDED lives in ``part_change_lineage`` (the re-confirmation chain reads it).
RECONFIRM_DECISION_OBSOLETE = "obsolete"
RECONFIRM_SAME_REVISION_DETAIL = (
    "This part is still at the revision the change was recorded against, so there is nothing to re-confirm it "
    "against. Move the part to a new revision first."
)


def carry_forward_candidates(db: Session, part: Part, *, company_id: int, lock: bool) -> List[PartChangeEntry]:
    """The part's open all-units engineering changes a revision bump sends back for re-confirmation.

    THE carry selector (unit change log PR 11), shared by the bump (``lock=True``, inside
    ``part_revision_service.apply_part_revision_bump``) and the pure-read preview
    ``GET /parts/{id}/revision-carry-preview`` (``lock=False``), so the count a dialog shows before
    the click is the set the bump moves. Active company only; ``part_id == part.id``,
    ``kind = engineering_change``, ``scope = all_units``, ``status = recorded``; id order.

    No revision-label predicate (owner Q6 default, 2026-12-11): every entry is written at the label
    its part carried at the time (``_prepare_entry``, the workbook import, ``reconfirm`` and a same-as
    copy all snapshot it), so at bump time each ``recorded`` entry was recorded against the drawing
    being left or an earlier one. That heals an entry left ``recorded`` by a bump made before PR 11,
    and an entry recorded at a pre-history label the bump re-uses. ``this_unit_only`` changes stay
    with their unit (owner decision 4); verified, withdrawn and superseded entries are closed; an
    entry already ``needs_reconfirmation`` is not selected again (owner Q5); floor suggestions are not
    decisions.

    ``lock=True`` row-locks the entries (ascending id) and refreshes them; the caller has already
    locked the part, so the order is part, then entries -- the order ``reconfirm`` takes them.
    """
    query = (
        tenant_query(db, PartChangeEntry, company_id)
        .filter(
            PartChangeEntry.part_id == part.id,
            PartChangeEntry.kind == KIND_ENGINEERING_CHANGE,
            PartChangeEntry.scope == SCOPE_ALL_UNITS,
            PartChangeEntry.status == STATUS_RECORDED,
        )
        .order_by(PartChangeEntry.id)
    )
    if lock:
        query = query.with_for_update().populate_existing()
    return query.all()


def carry_forward_for_new_revision(
    db: Session,
    entries: Sequence[PartChangeEntry],
    *,
    previous_revision: str,
    new_revision: str,
    reason: str,
    source: str,
    part_revision_id: int,
    user: Any,
) -> List[Tuple[PartChangeEntry, PartChangeEvent]]:
    """Move ``entries`` -- the rows :func:`carry_forward_candidates` just selected and LOCKED -- to
    ``needs_reconfirmation``, one ``status_changed`` event each.

    Called only from ``part_revision_service.apply_part_revision_bump`` (every revision door: New
    revision, a new customer revision, a unit change log component bump), after the bump row and
    ``parts.revision`` are written and flushed and BEFORE any audit row (the audit-chain lock is
    global and taken last). It does not re-select. Each event's ``changes`` names the new and previous
    part revision, the door (``bump_source``) and the ``part_revisions`` row, which is how a replayed
    unit change log record finds what its bump carried. Writes and flushes; NO audit row --
    :func:`log_carried_forward` writes one per entry (``part_revision_service.log_part_revision_bump``
    calls it). Returns the moved entries with their events, in id order.
    """
    now = datetime.utcnow()
    moved: List[Tuple[PartChangeEntry, PartChangeEvent]] = []
    for entry in entries:
        entry.status = STATUS_NEEDS_RECONFIRMATION
        _touch(entry, user, now)
        db.flush()
        event = _record_event(
            db,
            entry,
            user,
            kind=EVENT_STATUS_CHANGED,
            from_status=STATUS_RECORDED,
            to_status=STATUS_NEEDS_RECONFIRMATION,
            body=f"Part moved to revision {new_revision}: {reason}",
            changes={
                "new_part_revision": new_revision,
                "previous_part_revision": previous_revision,
                "bump_source": source,
                "part_revision_id": part_revision_id,
            },
            now=now,
        )
        moved.append((entry, event))
    return moved


def log_carried_forward(audit: AuditService, moved: Sequence[Tuple[PartChangeEntry, PartChangeEvent]]) -> None:
    """One REQUIRED audit row per entry :func:`carry_forward_for_new_revision` moved.

    Every value is read from the entry's own event, so the audit row cannot disagree with it.
    """
    for entry, event in moved:
        changes = event.changes or {}
        new_revision = changes.get("new_part_revision")
        _audit(
            audit,
            entry,
            event,
            action="STATUS_CHANGE",
            description=f"Change-log entry {entry_label(entry.id)} needs re-confirmation at revision {new_revision}",
            old_values={"status": STATUS_RECORDED},
            new_values={"status": STATUS_NEEDS_RECONFIRMATION},
            extra={
                "new_part_revision": new_revision,
                "bump_source": changes.get("bump_source"),
                "part_revision_id": changes.get("part_revision_id"),
            },
        )


def carried_entry_ids_for_bump(db: Session, company_id: int, part_revision_id: Optional[int]) -> List[int]:
    """Ids of the entries the bump which wrote ``part_revision_id`` carried forward.

    Read from the record, never from a call: the carry events name their ``part_revisions`` row, so a
    replayed ``POST /parts/{id}/change-log`` answers the same ids as the request that bumped. The part is
    taken from that ``part_revisions`` row (never from the change-log entry, whose component an edit may
    have changed since), and only that bump's window of events is read. Tenant-scoped; ``[]`` when there
    was no bump.
    """
    if part_revision_id is None:
        return []
    bump = (
        tenant_query(db, PartRevision, company_id)
        .filter(PartRevision.id == part_revision_id)
        .with_entities(PartRevision.part_id, PartRevision.created_at)
        .first()
    )
    if bump is None:
        return []
    rows = (
        tenant_query(db, PartChangeEvent, company_id)
        .join(PartChangeEntry, PartChangeEntry.id == PartChangeEvent.entry_id)
        .filter(
            PartChangeEntry.company_id == company_id,
            PartChangeEntry.part_id == bump.part_id,
            PartChangeEvent.kind == EVENT_STATUS_CHANGED,
            PartChangeEvent.from_status == STATUS_RECORDED,
            PartChangeEvent.to_status == STATUS_NEEDS_RECONFIRMATION,
            PartChangeEvent.created_at >= bump.created_at,
        )
        .with_entities(PartChangeEvent.entry_id, PartChangeEvent.changes)
        .all()
    )
    return sorted(
        {entry_id for entry_id, changes in rows if (changes or {}).get("part_revision_id") == part_revision_id}
    )


def normalized_find_number(value: Optional[str]) -> Optional[str]:
    """The compare key of a find number: trimmed and upper-cased, or None when blank."""
    text = (value or "").strip().upper()
    return text or None


def _repointed_bom_item_id(db: Session, entry: PartChangeEntry, part: Part, revision: str) -> Optional[int]:
    """The line of the part's BOM at ``revision`` that carries ``entry``'s find number, or None.

    Matched on the normalized find number; when several lines carry it, the one with the entry's
    component is taken only if exactly one does. Anything still ambiguous -- or a blank find
    number, or no BOM at that revision -- links nothing: ``bom_item_id`` is a convenience link and
    the find-number snapshot carries the meaning (``app.models.part_change``).
    """
    key = normalized_find_number(entry.find_number)
    if key is None:
        return None
    bom = (
        tenant_query(db, BOM, part.company_id)
        .filter(BOM.part_id == part.id, BOM.revision == revision, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if bom is None:
        return None
    lines = [
        line
        for line in tenant_query(db, BOMItem, part.company_id).filter(BOMItem.bom_id == bom.id).all()
        if normalized_find_number(line.find_number) == key
    ]
    if len(lines) > 1:
        lines = [line for line in lines if line.component_part_id == entry.component_part_id]
    return lines[0].id if len(lines) == 1 else None


def _reconfirm_links(
    db: Session, entry: PartChangeEntry, user: Any, *, company_id: int
) -> Tuple[Optional[int], Optional[int], Optional[int], List[str]]:
    """The component, drawing and ECO a re-confirmed replacement may still cite, plus the links it may not.

    ``still_needed`` writes a NEW record, so its links are re-validated the way the record path
    (``_resolve_links``) validates a fresh one, never copied blind: the component must still be a
    live part of the company, the drawing must still be the company's and open to this actor
    (``visible_document_or_404``'s rule), and the ECO must still be the company's. A link that no
    longer passes is DROPPED from the new entry rather than refusing the answer -- the old entry
    keeps citing it exactly as recorded -- and its field name is returned so the caller discloses
    the drop on the ``recorded`` event and the audit row. A dropped component leaves the find
    number, which carries the line's meaning (``app.models.part_change``).
    """
    dropped: List[str] = []
    component_part_id = entry.component_part_id
    if component_part_id is not None:
        live = (
            tenant_query(db, Part, company_id)
            .filter(Part.id == component_part_id, Part.is_deleted == False)  # noqa: E712
            .with_entities(Part.id)
            .scalar()
        )
        if live is None:
            component_part_id = None
            dropped.append("component_part_id")
    document_id = entry.document_id
    if document_id is not None and not visible_document_ids(db, company_id, user, [document_id]):
        document_id = None
        dropped.append("document_id")
    eco_id = entry.eco_id
    if eco_id is not None:
        found = (
            tenant_query(db, EngineeringChangeOrder, company_id)
            .filter(EngineeringChangeOrder.id == eco_id)
            .with_entities(EngineeringChangeOrder.id)
            .scalar()
        )
        if found is None:
            eco_id = None
            dropped.append("eco_id")
    return component_part_id, document_id, eco_id, dropped


def reconfirm(
    db: Session, entry_id: int, payload: PartChangeReconfirmRequest, user: Any, *, company_id: int, audit: AuditService
) -> PartChangeEntry:
    """Answer a carried-forward engineering change (PR 7b). Engineering only; a reason is required.

    ``still_needed``: a NEW ``recorded`` engineering change at the part's CURRENT revision, carrying
    the title, description, find number, component (its revision read now), drawing and ECO, its
    ``bom_item_id`` re-pointed to the line with the same find number on the BOM at that revision;
    this entry becomes ``superseded`` with ``superseded_by_entry_id`` naming the new one, so the
    record at the old revision stays exactly as it was. ``obsolete``: this entry is ``withdrawn``.
    Either way this entry gets one ``reconfirmed`` event and a required audit row; a new entry
    also gets its ``recorded`` event and its own required audit row.
    """
    assert_person_writer(user)
    assert_not_badge_only(user)
    _require_engineering(user)
    # Lock order: the PART, then the entry -- the order ``create_customer_revision`` takes them
    # (part lock, then the carry-forward entry locks), so the two verbs never deadlock on Postgres.
    part_id = (
        tenant_query(db, PartChangeEntry, company_id)
        .filter(PartChangeEntry.id == entry_id)
        .with_entities(PartChangeEntry.part_id)
        .scalar()
    )
    if part_id is None:
        raise HTTPException(status_code=404, detail=ENTRY_NOT_FOUND)
    part = tenant_query(db, Part, company_id).filter(Part.id == part_id).with_for_update().populate_existing().first()
    entry = _lock_entry_or_404(db, company_id, entry_id)
    _expect_version(entry, payload.expected_version)
    _require_kind(entry, KIND_ENGINEERING_CHANGE, "re-confirmed")
    _require_status(entry, (STATUS_NEEDS_RECONFIRMATION,), "re-confirmed")
    reason = _required_text(payload.reason, "reason")
    now = datetime.utcnow()
    previous = entry.status

    if payload.decision == RECONFIRM_DECISION_OBSOLETE:
        entry.status = STATUS_WITHDRAWN
        _touch(entry, user, now)
        db.flush()
        event = _record_event(
            db,
            entry,
            user,
            kind=EVENT_RECONFIRMED,
            from_status=previous,
            to_status=STATUS_WITHDRAWN,
            body=reason,
            decision=RECONFIRM_DECISION_OBSOLETE,
            now=now,
        )
        _audit(
            audit,
            entry,
            event,
            action="STATUS_CHANGE",
            description=f"Change-log entry {entry_label(entry.id)} no longer needed at the new revision: {reason}",
            old_values={"status": previous},
            new_values={"status": STATUS_WITHDRAWN, "reason": reason},
            extra={"decision": RECONFIRM_DECISION_OBSOLETE},
        )
        return entry

    if part is None or part.is_deleted:
        # A retired part builds nothing new; withdrawing (obsolete) stays possible.
        raise HTTPException(status_code=404, detail=PART_NOT_FOUND)
    revision = (part.revision or "").strip()
    # Trimmed and case-folded, the carry's rule: an entry at " 0 " is at revision 0.
    if not revision or revision.upper() == (entry.part_revision or "").strip().upper():
        raise HTTPException(status_code=409, detail=RECONFIRM_SAME_REVISION_DETAIL)
    component_part_id, document_id, eco_id, dropped = _reconfirm_links(db, entry, user, company_id=company_id)
    replacement = PartChangeEntry(
        company_id=company_id,
        part_id=part.id,
        part_revision=revision,
        kind=KIND_ENGINEERING_CHANGE,
        status=STATUS_RECORDED,
        title=entry.title,
        description=entry.description,
        find_number=entry.find_number,
        component_part_id=component_part_id,
        component_revision=_component_revision(db, company_id, component_part_id),
        bom_item_id=_repointed_bom_item_id(db, entry, part, revision),
        document_id=document_id,
        eco_id=eco_id,
        scope=SCOPE_ALL_UNITS,
        author_id=user.id,
        author_name=user.full_name,
        occurred_on=company_today(db, company_id),
        source=SOURCE_APP,
        created_by=user.id,
        created_at=now,
        updated_by=user.id,
        updated_at=now,
    )
    db.add(replacement)
    db.flush()
    recorded = _record_event(
        db,
        replacement,
        user,
        kind=EVENT_RECORDED,
        to_status=STATUS_RECORDED,
        body=f"Re-confirmed from {entry_label(entry.id)} (rev {entry.part_revision}): {reason}",
        changes={
            **_snapshot(replacement),
            "reconfirmed_from_entry_id": entry.id,
            **({"dropped_links": dropped} if dropped else {}),
        },
        now=now,
    )
    entry.status = STATUS_SUPERSEDED
    entry.superseded_by_entry_id = replacement.id
    _touch(entry, user, now)
    db.flush()
    event = _record_event(
        db,
        entry,
        user,
        kind=EVENT_RECONFIRMED,
        from_status=previous,
        to_status=STATUS_SUPERSEDED,
        body=reason,
        decision=RECONFIRM_DECISION_STILL_NEEDED,
        changes={"superseded_by_entry_id": replacement.id, "part_revision": revision},
        now=now,
    )
    # Audit rows last, after every row above is flushed (the audit-chain lock is global).
    _audit(
        audit,
        replacement,
        recorded,
        action="CREATE",
        description=(
            f"Recorded engineering change {entry_label(replacement.id)} on part {part.part_number} rev {revision}, "
            f"re-confirmed from {entry_label(entry.id)}"
        ),
        new_values={"status": STATUS_RECORDED, **_snapshot(replacement)},
        extra={"reconfirmed_from_entry_id": entry.id, **({"dropped_links": dropped} if dropped else {})},
    )
    _audit(
        audit,
        entry,
        event,
        action="STATUS_CHANGE",
        description=(
            f"Change-log entry {entry_label(entry.id)} still needed at rev {revision}: superseded by "
            f"{entry_label(replacement.id)}: {reason}"
        ),
        old_values={"status": previous},
        new_values={"status": STATUS_SUPERSEDED, "superseded_by_entry_id": replacement.id, "reason": reason},
        extra={"decision": RECONFIRM_DECISION_STILL_NEEDED},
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
    db: Session,
    company_id: int,
    user: Any,
    entries: Sequence[PartChangeEntry],
    *,
    members: Optional[Set[int]] = None,
    old_revision_verifications: Optional[Dict[int, int]] = None,
) -> List[PartChangeEntryResponse]:
    """Response rows for ``entries`` with display names resolved in a handful of batched, tenant-scoped reads.

    A linked document -- its id as well as its title -- is returned only when ``user`` may open it;
    a document above the caller's access is left out entirely, as part history leaves it out.

    ``members`` (a same-as read, PR 10a) labels each row with the member it came from: the component
    when it is a member, else the part. Without it both labels stay null.

    ``old_revision_verifications`` (the list read, PR 13: :func:`old_revision_verification_counts`)
    fills each row's count, 0 when absent from the map; without it the field stays null.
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
    nest_links = change_entry_nest_links(db, company_id, entries)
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
                component_revision=entry.component_revision,
                component_part_revision_id=entry.component_part_revision_id,
                bom_item_id=entry.bom_item_id,
                laser_nest_id=entry.laser_nest_id,
                laser_nest_revision_id=entry.laser_nest_revision_id,
                laser_nest_link=(PartChangeNestLink(**nest_links[entry.id]) if entry.id in nest_links else None),
                document_id=entry.document_id if entry.document_id in visible else None,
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
                member_part_id=_member_of(entry, members),
                member_part_number=part_numbers.get(_member_of(entry, members) or 0),
                carried_from_entry_id=entry.carried_from_entry_id,
                carried_from_label=(
                    entry_label(entry.carried_from_entry_id) if entry.carried_from_entry_id is not None else None
                ),
                old_revision_verifications=(
                    old_revision_verifications.get(entry.id, 0) if old_revision_verifications is not None else None
                ),
            )
        )
    return rows


def old_revision_verification_counts(db: Session, company_id: int, entry_ids: Iterable[int]) -> Dict[int, int]:
    """``{entry_id: n}``: how many times each entry was verified on an old-revision job since its revision
    change (``verified`` events from ``needs_reconfirmation``, a shape only :func:`verify` writes).

    ONE grouped, tenant-scoped COUNT over the given ids; no query for an empty page. Entries never so
    verified are absent from the map. Feeds the Reconfirm checklist's disclosure (PR 13).
    """
    wanted = sorted({entry_id for entry_id in entry_ids if entry_id is not None})
    if not wanted:
        return {}
    rows = (
        tenant_query(db, PartChangeEvent, company_id)
        .filter(
            PartChangeEvent.entry_id.in_(wanted),
            PartChangeEvent.kind == EVENT_VERIFIED,
            PartChangeEvent.from_status == STATUS_NEEDS_RECONFIRMATION,
        )
        .with_entities(PartChangeEvent.entry_id, func.count(PartChangeEvent.id))
        .group_by(PartChangeEvent.entry_id)
        .all()
    )
    return {entry_id: int(count) for entry_id, count in rows}


def _member_of(entry: PartChangeEntry, members: Optional[Set[int]]) -> Optional[int]:
    if not members:
        return None
    if entry.component_part_id in members:
        return entry.component_part_id
    return entry.part_id if entry.part_id in members else None


def _document_ids_in_changes(changes: Any) -> List[Any]:
    """The document id(s) an event's ``changes`` names (:data:`DOCUMENT_CHANGE_KEYS`): a snapshot value or an
    edit's ``[old, new]``."""
    if not isinstance(changes, dict):
        return []
    ids: List[Any] = []
    for key in DOCUMENT_CHANGE_KEYS:
        if key in changes:
            value = changes[key]
            ids.extend(value if isinstance(value, list) else [value])
    return ids


def _redact_document_changes(changes: Dict[str, Any], visible: Set[int]) -> Dict[str, Any]:
    """``changes`` with any document id the caller may not open replaced by None (the event row is untouched)."""
    if not any(key in changes for key in DOCUMENT_CHANGE_KEYS):
        return changes

    def shown(value: Any) -> Any:
        return value if value is None or (isinstance(value, int) and value in visible) else None

    redacted = dict(changes)
    for key in DOCUMENT_CHANGE_KEYS:
        if key in changes:
            value = changes[key]
            redacted[key] = [shown(item) for item in value] if isinstance(value, list) else shown(value)
    return redacted


def _carry_links(
    db: Session, company_id: int, entry: PartChangeEntry
) -> Tuple[Optional[PartChangeCarriedFrom], List[PartChangeCarriedTo], List[int]]:
    """PR 10b, display only: the source of a carried copy (with its status, so a copy can say "source
    withdrawn"), the copies carried from this entry (one query on the carried-from index), and -- on a
    copy -- the source's writers, who may not verify it (owner Q12). Tenant-scoped."""
    source = None
    if entry.carried_from_entry_id is not None:
        source = (
            tenant_query(db, PartChangeEntry, company_id)
            .filter(PartChangeEntry.id == entry.carried_from_entry_id)
            .first()
        )
    copies = (
        tenant_query(db, PartChangeEntry, company_id)
        .filter(PartChangeEntry.carried_from_entry_id == entry.id)
        .order_by(PartChangeEntry.id)
        .all()
    )
    part_ids = {c.part_id for c in copies} | {c.component_part_id for c in copies if c.component_part_id}
    if source is not None:
        part_ids |= {source.part_id} | ({source.component_part_id} if source.component_part_id else set())
    numbers = (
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
    carried_from = (
        PartChangeCarriedFrom(
            entry_id=source.id,
            label=entry_label(source.id),
            part_id=source.part_id,
            part_number=numbers.get(source.part_id),
            component_part_id=source.component_part_id,
            component_part_number=numbers.get(source.component_part_id) if source.component_part_id else None,
            status=source.status,
        )
        if source is not None
        else None
    )
    carried_to = [
        PartChangeCarriedTo(
            entry_id=copy.id,
            label=entry_label(copy.id),
            component_part_id=copy.component_part_id,
            component_part_number=numbers.get(copy.component_part_id),
            unit_part_id=copy.part_id,
            unit_part_number=numbers.get(copy.part_id),
            status=copy.status,
        )
        for copy in copies
        if copy.component_part_id is not None
    ]
    # Through the re-confirmation chain, so a re-confirmed copy still names its source's writers (Q12).
    writers = sorted(carried_source_writer_ids(db, company_id, entry))
    return carried_from, carried_to, writers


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
    event_document_ids = [entry.document_id] + [
        value for event in events for value in _document_ids_in_changes(event.changes)
    ]
    visible_documents = visible_document_ids(db, company_id, user, event_document_ids)
    nest_wo_ids = sorted(_nest_work_order_ids(db, company_id, entry.laser_nest_id)) if entry.laser_nest_id else []
    nest_work_orders = (
        [
            PartChangeNestWorkOrder(
                id=row.id,
                work_order_number=row.work_order_number,
                unit_number=row.unit_number,
                status=getattr(row.status, "value", row.status),
            )
            for row in tenant_query(db, WorkOrder, company_id)
            .filter(WorkOrder.id.in_(nest_wo_ids), WorkOrder.is_deleted == False)  # noqa: E712
            .order_by(WorkOrder.id)
            .all()
        ]
        if nest_wo_ids
        else []
    )
    recorded = next((event for event in events if event.kind == EVENT_RECORDED), None)
    photo_id = (recorded.changes or {}).get(PHOTO_EVIDENCE_FIELD) if recorded is not None else None
    photo_id = photo_id if isinstance(photo_id, int) and photo_id in visible_documents else None
    photo_title = (
        tenant_query(db, Document, company_id).filter(Document.id == photo_id).with_entities(Document.title).scalar()
        if photo_id is not None
        else None
    )
    carried_from, carried_to, source_writers = _carry_links(db, company_id, entry)
    return PartChangeEntryDetail(
        **base.model_dump(),
        carried_from=carried_from,
        carried_to=carried_to,
        carried_from_writer_ids=source_writers,
        photo_document_id=photo_id,
        photo_document_title=photo_title,
        nest_work_orders=nest_work_orders,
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
                changes=_redact_document_changes(event.changes or {}, visible_documents),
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
    include_component: bool = False,
    same_as_part_ids: Optional[Sequence[int]] = None,
) -> PartChangeEntryList:
    """Change-log entries, newest first, with ``status_counts`` over every filter except status / open_only.

    With ``part_id``: by default only entries recorded ON the part. ``include_component`` (owner
    decision Q9, PR 10a) also returns the entries that name it as their ``component_part_id`` -- the
    BOM-row changes and kiosk suggestions recorded on its unit. ``same_as_part_ids`` (the part's
    same-as group, from ``part_same_as_service.member_part_ids``) widens both halves to every member
    and labels each row with its member. On the OR, ``revision`` reads ``part_revision`` for a row
    recorded on a member and ``component_revision`` for a row that names a member only as its
    component; every other filter ANDs on top. Each row carries ``old_revision_verifications`` (PR 13),
    from one grouped COUNT over the page's ids.
    """
    query = tenant_query(db, PartChangeEntry, company_id)
    members: Optional[Set[int]] = None
    component_shaped = None
    if part_id is not None:
        if same_as_part_ids:
            members = set(same_as_part_ids) | {part_id}
        wanted = sorted(members) if members else [part_id]
        if include_component or members:
            query = query.filter(
                or_(PartChangeEntry.part_id.in_(wanted), PartChangeEntry.component_part_id.in_(wanted))
            )
            component_shaped = and_(
                PartChangeEntry.component_part_id.in_(wanted), PartChangeEntry.part_id.notin_(wanted)
            )
        else:
            query = query.filter(PartChangeEntry.part_id == part_id)
    if revision:
        label = revision.strip().upper()
        if component_shaped is not None:
            query = query.filter(
                case(
                    (component_shaped, func.upper(PartChangeEntry.component_revision)),
                    else_=func.upper(PartChangeEntry.part_revision),
                )
                == label
            )
        else:
            query = query.filter(func.upper(PartChangeEntry.part_revision) == label)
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
    verifications = old_revision_verification_counts(db, company_id, [row.id for row in rows])
    return PartChangeEntryList(
        items=_serialize(db, company_id, user, rows, members=members, old_revision_verifications=verifications),
        total=total,
        status_counts=counts,
    )


def work_order_unverified_changes(
    db: Session, company_id: int, user: Any, work_order_id: int
) -> PartChangeWorkOrderUnverified:
    """The office chip on a work order: every unverified engineering change that flags it. Pure read.

    The flag rules are ``part_change_floor_view``'s (the same ones the kiosk badge uses). 404 for a
    work order that is missing, deleted or another company's.
    """
    from app.services.part_change_floor_view import unverified_entries_for_work_order

    work_order = _live_work_order_or_404(db, company_id, work_order_id)
    entries = unverified_entries_for_work_order(db, company_id=company_id, work_order=work_order)
    return PartChangeWorkOrderUnverified(
        work_order_id=work_order.id,
        work_order_number=work_order.work_order_number,
        unit_number=work_order.unit_number,
        verify_blocked_reason=unbuilt_work_order_detail(work_order),
        can_verify=(
            can_verify(user)
            and is_interactive_person(user)
            and not is_api_token_credential(user)
            and not is_badge_only_session(user)
        ),
        items=_serialize(db, company_id, user, entries),
    )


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
    "BADGE_ONLY_DETAIL",
    "FINISHED_BEFORE_DETAIL",
    "REQUEST_KEY_CONFLICT_DETAIL",
    "ImportedEntryResult",
    "ImportedEntrySpec",
    "ImportedPerson",
    "ImportedResponse",
    "ImportedVerification",
    "RecordResult",
    "log_entry_imported",
    "record_imported_entry",
    "VERIFY_ROLES",
    "assert_not_badge_only",
    "assert_person_writer",
    "build_entry",
    "is_badge_only_session",
    "log_entry_recorded",
    "record_entry_result",
    "replayed_entry",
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
