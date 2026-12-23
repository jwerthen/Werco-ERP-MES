"""Notification event catalog — the single registry of every notifiable event.

This is the source of truth described in ``docs/NOTIFICATIONS_PLAN.md`` §3.1/§4 and
``PR1_DESIGN_SPEC.md`` §A. One entry per ``event_key`` (dot notation, e.g.
``"wo.blocker_created"``) defines the label/description, category, severity, default
channels, the mandatory (forced-on) channel, SMS eligibility, the re-notify
(``recurring``) policy, the recipient spec, and the emitted ``OperationalEvent.event_type``
strings that map to it (``source_event_types``).

``SOURCE_EVENT_TYPE_TO_KEY`` is the reverse index the transactional-outbox tee uses to
decide whether a committed ``OperationalEvent`` should drive notifications. Emitted event
types with no catalog entry are deliberately ignored (visible future decisions, not silent
drops).

In PR 1 only the entries whose ``source_event_types`` are actually emitted today — or that
are wired via a repointed cron / direct dispatch — actually fire; the remaining entries are
dormant catalog rows so the settings matrix (PR 3) and later PRs already have them.

The recipient resolvers here are pure and MUST be tenant-scoped: every query filters by the
triggering event's ``company_id`` and ``User.is_active == True`` (compliance invariant §8).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from sqlalchemy import select

from app.models.user import UserRole

# ---------------------------------------------------------------------------
# Channels & categories
# ---------------------------------------------------------------------------

CHANNEL_IN_APP = "in_app"
CHANNEL_EMAIL = "email"
CHANNEL_SMS = "sms"
CHANNEL_DIGEST = "digest"
ALL_CHANNELS = frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL, CHANNEL_SMS, CHANNEL_DIGEST})

# Labor AI supervisor alerts stay in-app (owner request 2026-12-22: no Labor AI emails).
# Catalog defaults are in-app only; this set is the send-time fence so a saved preference
# row, an Admin email-recipient list, or a job queued before the change cannot mail them.
LABOR_AI_IN_APP_ONLY_EVENTS = frozenset(
    {
        "labor.clocks_open_after_shift",
        "labor_ai.daily_summary",
        "labor_ai.paused",
    }
)


class Category:
    PRODUCTION = "Production"
    QUALITY = "Quality"
    PURCHASING = "Purchasing & Inventory"
    SALES = "Sales"
    SHIPPING = "Shipping"
    ENGINEERING = "Engineering"
    MAINTENANCE = "Maintenance"
    SYSTEM = "System"


# Resolver signature: (db: Session, event: OperationalEvent, company_id: int) -> list[User]
RecipientResolver = Callable[..., List]


@dataclass(frozen=True)
class CatalogEntry:
    """One notifiable event type. Frozen: entries are static configuration."""

    event_key: str
    label: str
    description: str
    category: str
    severity: str  # "info" | "warning" | "critical"
    default_channels: frozenset = frozenset()
    mandatory_channel: Optional[str] = None
    sms_eligible: bool = False
    recurring: bool = False
    source_event_types: Tuple[str, ...] = ()
    # Declarative recipient spec (used by the outbox ``dispatch_for_event`` path).
    roles: Tuple[UserRole, ...] = ()
    departments: Tuple[str, ...] = ()
    resolver: Optional[RecipientResolver] = None


# ---------------------------------------------------------------------------
# Recipient resolvers (entity-derived, payload-conditional). Tenant-scoped.
# ---------------------------------------------------------------------------


def _active_user(db, user_id: Optional[int], company_id: int):
    if user_id is None:
        return None
    from app.models.user import User

    return db.query(User).filter(User.id == user_id, User.company_id == company_id, User.is_active.is_(True)).first()


def _users_by_department(db, departments: Tuple[str, ...], company_id: int) -> List:
    if not departments:
        return []
    from app.models.user import User

    return (
        db.query(User)
        .filter(
            User.company_id == company_id,
            User.is_active.is_(True),
            User.department.in_(list(departments)),
        )
        .all()
    )


def resolve_wo_creator(db, event, company_id: int) -> List:
    """The work order's creator (tenant-scoped, active)."""
    if not event.work_order_id:
        return []
    from app.models.work_order import WorkOrder

    wo = db.query(WorkOrder).filter(WorkOrder.id == event.work_order_id, WorkOrder.company_id == company_id).first()
    if wo is None:
        return []
    user = _active_user(db, getattr(wo, "created_by", None), company_id)
    return [user] if user else []


def resolve_blocker_created(db, event, company_id: int) -> List:
    """Material-shortage blockers additionally reach Purchasing / Inventory.

    The base roles (supervisors, managers) come from ``entry.roles``; this resolver
    only adds the by-blocker-type departments. ``operation_hold`` carries no
    ``category`` in its payload, so it never adds the material departments.
    """
    payload = event.event_payload or {}
    category = payload.get("category")
    extra = []
    if category == "material_missing":
        extra.extend(_users_by_department(db, ("Purchasing", "Inventory"), company_id))
    extra.extend(_andon_always_notify(db, event, company_id))
    return extra


def resolve_blocker_escalated(db, event, company_id: int) -> List:
    """Andon SLA escalations also reach the always-notify list (Jon Werthen Jr. by default)."""
    return _andon_always_notify(db, event, company_id)


def _andon_always_notify(db, event, company_id: int) -> List:
    from app.services.andon_always_notify import always_notify_users, event_needs_always_notify

    event_key = SOURCE_EVENT_TYPE_TO_KEY.get(getattr(event, "event_type", None))
    if not event_needs_always_notify(event_key or "", getattr(event, "event_payload", None)):
        return []
    return always_notify_users(db, company_id)


def resolve_po_creator(db, event, company_id: int) -> List:
    """The purchase order's creator (tenant-scoped, active)."""
    payload = event.event_payload or {}
    po_id = payload.get("po_id")
    if not po_id:
        return []
    from app.models.purchasing import PurchaseOrder

    po = db.query(PurchaseOrder).filter(PurchaseOrder.id == po_id, PurchaseOrder.company_id == company_id).first()
    if po is None:
        return []
    user = _active_user(db, getattr(po, "created_by", None), company_id)
    return [user] if user else []


def resolve_clocked_in_operators(db, event, company_id: int) -> List:
    """Who is clocked in at the work center a dispatch notice is about (tenant-scoped, active).

    Active users of the event's company holding an OPEN LABOR ``TimeEntry``
    (``clock_out IS NULL``; setup / run / rework / inspection -- the wallboard's
    ``LABOR_ENTRY_TYPES``, so an open break or downtime row never counts) on an
    operation whose CURRENT ``work_center_id`` is the event's ``entity_id``. The
    operation's current machine, not the entry's stamped one, so a job the planner
    moved still reaches the person running it. The actor is excluded later by
    ``_fan_out``.

    Resolved when the worker dispatches (seconds after the commit), not at the moment
    of the change. Known gap, by design of "clocked in": an operator between jobs (the
    kiosk clocks out before completing) holds no open entry and is not found here --
    the floor banner on the queue read is what reaches them.
    """
    if (getattr(event, "entity_type", None) or "").lower() != "work_center" or event.entity_id is None:
        return []
    from app.models.time_entry import TimeEntry
    from app.models.user import User
    from app.models.work_order import WorkOrderOperation
    from app.services.wallboard_service import LABOR_ENTRY_TYPES

    # A subquery of ids rather than a DISTINCT over the user entity: one row per user
    # however many entries they hold open, without asking Postgres to DISTINCT a row.
    clocked_in_user_ids = (
        select(TimeEntry.user_id)
        .join(WorkOrderOperation, TimeEntry.operation_id == WorkOrderOperation.id)
        .where(
            TimeEntry.company_id == company_id,
            TimeEntry.clock_out.is_(None),
            TimeEntry.entry_type.in_(LABOR_ENTRY_TYPES),
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.work_center_id == event.entity_id,
        )
    )
    return (
        db.query(User)
        .filter(
            User.company_id == company_id,
            User.is_active.is_(True),
            User.id.in_(clocked_in_user_ids),
        )
        .order_by(User.id)
        .all()
    )


def resolve_comment_mentioned_users(db, event, company_id: int) -> List:
    """``comment.mention``: the people the comment newly @mentions (the payload's
    ``mentioned_user_ids``), re-checked at dispatch -- same company, active, may view the record,
    and the record and the comment still live. See ``comment_service.mention_recipients``."""
    from app.services.comment_service import mention_recipients

    return mention_recipients(db, event, company_id)


def resolve_comment_watchers(db, event, company_id: int) -> List:
    """``comment.added``: the record's watchers minus everyone mentioned in the comment minus the
    author; nobody once the record or the comment is soft-deleted. See
    ``comment_service.watcher_recipients``."""
    from app.services.comment_service import watcher_recipients

    return watcher_recipients(db, event, company_id)


def resolve_engineering_grant_holders(db, event, company_id: int) -> List:
    """``change_log.suggestion_created``: active users holding the Engineering grant (Admins and
    Managers come from ``roles``). See ``part_change_notifications.engineering_grant_holders``."""
    from app.services.part_change_notifications import engineering_grant_holders

    return engineering_grant_holders(db, event, company_id)


def resolve_change_suggestion_author(db, event, company_id: int) -> List:
    """``change_log.response_posted``: the floor suggestion's author. See
    ``part_change_notifications.suggestion_author``."""
    from app.services.part_change_notifications import suggestion_author

    return suggestion_author(db, event, company_id)


def resolve_change_verifiers(db, event, company_id: int) -> List:
    """``change_log.needs_verification``: Supervisors and Quality minus the change's author and every
    writer/editor -- the WHOLE audience (``roles=()``). See ``part_change_notifications.change_verifiers``."""
    from app.services.part_change_notifications import change_verifiers

    return change_verifiers(db, event, company_id)


def resolve_change_verified_recipients(db, event, company_id: int) -> List:
    """``change_log.verified``: the change's author plus the authors of the suggestions it implemented.
    See ``part_change_notifications.change_verified_recipients``."""
    from app.services.part_change_notifications import change_verified_recipients

    return change_verified_recipients(db, event, company_id)


# ---------------------------------------------------------------------------
# Transition gates (some emits fire on a broad action; only notify on the
# specific transition the catalog event means). Return True to FIRE.
# ---------------------------------------------------------------------------


# These emits (work_order_blocker_updated / ncr_updated / fai_updated) fire on ANY
# edit, and the emitter always carries both status + previous_status. Gate on the
# TRANSITION into the terminal state, not merely on being in it -- otherwise a later
# edit of an already-terminal record (past the 5-min dedup window, a distinct event id
# so notified_at idempotency doesn't help) would re-send a spurious notification.


def gate_blocker_resolved(event) -> bool:
    payload = event.event_payload or {}
    status = str(payload.get("status", "")).lower()
    previous = str(payload.get("previous_status", "")).lower()
    return status == "resolved" and previous != "resolved"


def gate_ncr_closed(event) -> bool:
    payload = event.event_payload or {}
    status = str(payload.get("status", "")).lower()
    previous = str(payload.get("previous_status", "")).lower()
    return status == "closed" and previous != "closed"


_FAI_TERMINAL = {"passed", "failed", "conditional"}


def gate_fai_completed(event) -> bool:
    payload = event.event_payload or {}
    status = str(payload.get("status", "")).lower()
    previous = str(payload.get("previous_status", "")).lower()
    return status in _FAI_TERMINAL and previous not in _FAI_TERMINAL


def gate_inspection_failed(event) -> bool:
    payload = event.event_payload or {}
    try:
        return float(payload.get("quantity_rejected", 0) or 0) > 0
    except (TypeError, ValueError):
        return False


# Map event_key -> gate callable. Absent => always fire.
TRANSITION_GATES: Dict[str, Callable[..., bool]] = {
    "wo.blocker_resolved": gate_blocker_resolved,
    "ncr.closed": gate_ncr_closed,
    "fai.completed": gate_fai_completed,
    "inspection.failed": gate_inspection_failed,
}


# ---------------------------------------------------------------------------
# The v1 catalog
# ---------------------------------------------------------------------------

_ENTRIES: List[CatalogEntry] = [
    CatalogEntry(
        event_key="hank.handoff",
        label="Hank handoff update",
        description="A personal handoff was sent, acknowledged, completed or cancelled. Visible only to its participants.",
        category=Category.SYSTEM,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        mandatory_channel=CHANNEL_IN_APP,
    ),
    CatalogEntry(
        event_key="hank.follow_up",
        label="Hank follow-up finished",
        description="An explicitly saved personal follow-up found its requested condition. Manage follow-ups in Hank.",
        category=Category.SYSTEM,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        # Direct, atomic insertion with the task receipt; never broad role fan-out,
        # email/SMS delivery, or remapping an existing OperationalEvent type.
    ),
    # ---------------- Production ----------------
    CatalogEntry(
        event_key="wo.blocker_created",
        label="Work order blocked / on hold",
        description="A work order or operation was placed on hold or blocked.",
        category=Category.PRODUCTION,
        severity="critical",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        mandatory_channel=CHANNEL_IN_APP,
        sms_eligible=True,
        source_event_types=("work_order_blocker_created", "operation_hold"),
        roles=(UserRole.MANAGER, UserRole.SUPERVISOR),
        resolver=resolve_blocker_created,
    ),
    CatalogEntry(
        event_key="wo.blocker_escalated",
        label="Work order blocker escalated",
        description="An open blocker was escalated to management.",
        category=Category.PRODUCTION,
        severity="critical",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        sms_eligible=True,
        source_event_types=("work_order_blocker_escalated",),
        roles=(UserRole.MANAGER, UserRole.SUPERVISOR),
        resolver=resolve_blocker_escalated,
    ),
    CatalogEntry(
        event_key="wo.blocker_resolved",
        label="Work order blocker resolved",
        description="A blocker on a work order was resolved.",
        category=Category.PRODUCTION,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("work_order_blocker_updated",),
        roles=(UserRole.MANAGER, UserRole.SUPERVISOR),
    ),
    CatalogEntry(
        event_key="wo.released",
        label="Work order released",
        description="A work order was released to the floor.",
        category=Category.PRODUCTION,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("work_order_released",),
        roles=(UserRole.SUPERVISOR,),
    ),
    CatalogEntry(
        event_key="wo.started",
        label="Work order started",
        description="Production started on a work order.",
        category=Category.PRODUCTION,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("work_order_started",),
    ),
    CatalogEntry(
        event_key="wo.completed",
        label="Work order completed",
        description="A work order reached completion.",
        category=Category.PRODUCTION,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=("work_order_completed",),
        roles=(UserRole.SUPERVISOR, UserRole.MANAGER),
        resolver=resolve_wo_creator,
    ),
    CatalogEntry(
        event_key="wo.closed",
        label="Work order closed",
        description="A work order was closed after shipment.",
        category=Category.PRODUCTION,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("work_order_closed",),
        roles=(UserRole.MANAGER,),
    ),
    CatalogEntry(
        event_key="wo.late",
        label="Late work orders",
        description="Once a day: how many released work orders are past their promise date, and the ten most overdue.",
        category=Category.PRODUCTION,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        # One summary per recipient per company day: the summary is keyed on the DAY
        # (related_type "LateWorkOrderSummary", related_id YYYYMMDD), not on a work order.
        recurring=True,
        source_event_types=(),  # cron-driven via dispatch_direct (check_late_work_orders_job)
        roles=(UserRole.SUPERVISOR, UserRole.MANAGER),
    ),
    CatalogEntry(
        event_key="wo.deleted",
        label="Work order deleted",
        description="A work order was soft-deleted.",
        category=Category.PRODUCTION,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.SUPERVISOR,),
    ),
    CatalogEntry(
        event_key="wo.priority_changed",
        label="Work order priority changed",
        description="A work order's priority was changed.",
        category=Category.PRODUCTION,
        severity="info",
        default_channels=frozenset(),  # off by default (available)
        source_event_types=("work_order_priority_updated",),
    ),
    CatalogEntry(
        event_key="op.completed",
        label="Operation completed",
        description="An operation was completed.",
        category=Category.PRODUCTION,
        severity="info",
        default_channels=frozenset(),  # off by default (available)
        source_event_types=("operation_completed",),
    ),
    CatalogEntry(
        event_key="op.ready",
        label="Operation ready",
        description="An operation became ready to run.",
        category=Category.PRODUCTION,
        severity="info",
        default_channels=frozenset(),  # off by default (available)
        source_event_types=("operation_ready",),
    ),
    CatalogEntry(
        event_key="dispatch.changed",
        label="Dispatch order changed",
        description=(
            "The planner changed the run order at a machine you are clocked in at. "
            "Check the shop floor for what runs next."
        ),
        category=Category.PRODUCTION,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        # Owner decision (2026-11-04): the floor banner plus the in-app inbox; no SMS.
        sms_eligible=False,
        # One unread row per (machine, operator) at a time: a planner dragging cards
        # around must not stack a row per drag. The body is therefore deliberately
        # GENERIC -- suppression freezes the first unread row's text, so a "next up"
        # line in it would go stale; the live detail is on the floor banner.
        recurring=True,
        source_event_types=("dispatch_order_changed",),
        resolver=resolve_clocked_in_operators,
    ),
    CatalogEntry(
        event_key="scrap.recorded",
        label="Scrap recorded",
        description="Scrap was recorded against an operation.",
        category=Category.PRODUCTION,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.QUALITY, UserRole.SUPERVISOR),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="production.reduced",
        label="Production quantity reduced",
        description="An operator reduced a previously recorded production quantity.",
        category=Category.PRODUCTION,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("operation_production_reduced",),
        roles=(UserRole.SUPERVISOR,),
    ),
    # ---------------- Quality ----------------
    CatalogEntry(
        event_key="ncr.created",
        label="NCR created",
        description="A non-conformance report was created.",
        category=Category.QUALITY,
        severity="critical",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        mandatory_channel=CHANNEL_IN_APP,
        sms_eligible=True,
        source_event_types=("ncr_created",),
        roles=(UserRole.QUALITY, UserRole.MANAGER),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="ncr.closed",
        label="NCR closed",
        description="A non-conformance report was closed.",
        category=Category.QUALITY,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("ncr_updated",),
        roles=(UserRole.QUALITY,),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="ncr.voided",
        label="NCR voided",
        description="A non-conformance report was voided.",
        category=Category.QUALITY,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.QUALITY, UserRole.MANAGER),
    ),
    CatalogEntry(
        event_key="quality.hold",
        label="Quality hold raised",
        description="A quality hold was raised on a step.",
        category=Category.QUALITY,
        severity="critical",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        mandatory_channel=CHANNEL_IN_APP,
        sms_eligible=True,
        # DORMANT (not wired) — deliberately, to avoid double-notifying the same users.
        # The sole quality-hold path (process_sheet_service.create_quality_hold) ALWAYS, in
        # one transaction, emits BOTH ``ncr_created`` (-> ncr.created, mandatory in-app to
        # Quality) AND ``work_order_blocker_created`` (-> wo.blocker_created, mandatory
        # in-app to supervisors/managers). Every recipient a quality.hold notification would
        # target (Quality via ncr.created; supervisors via wo.blocker_created) is therefore
        # already covered mandatorily by an event fired from the same action, so wiring this
        # would double-notify them. Revisit only if a quality-hold path appears that does NOT
        # also raise an NCR + blocker.
        source_event_types=(),
        roles=(UserRole.QUALITY, UserRole.SUPERVISOR),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="inspection.failed",
        label="Incoming inspection failed",
        description="A receiving inspection rejected material.",
        category=Category.QUALITY,
        severity="critical",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        mandatory_channel=CHANNEL_IN_APP,
        sms_eligible=True,
        source_event_types=("purchase_receipt_inspected",),
        roles=(UserRole.QUALITY, UserRole.MANAGER),
        departments=("Quality", "Purchasing"),
    ),
    CatalogEntry(
        event_key="car.created",
        label="Corrective action created",
        description="A corrective action request was created.",
        category=Category.QUALITY,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=("car_created", "car_created_from_ncr"),
        roles=(UserRole.QUALITY,),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="fai.created",
        label="First article inspection created",
        description="A first article inspection was created.",
        category=Category.QUALITY,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("fai_created",),
        roles=(UserRole.QUALITY,),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="fai.completed",
        label="First article inspection completed",
        description="A first article inspection was completed.",
        category=Category.QUALITY,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("fai_updated",),
        roles=(UserRole.QUALITY,),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="calibration.due",
        label="Calibration due",
        description="Equipment calibration is coming due.",
        category=Category.QUALITY,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_DIGEST}),
        recurring=True,
        source_event_types=(),  # cron-driven via dispatch_direct
        roles=(UserRole.QUALITY,),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="calibration.overdue",
        label="Calibration overdue",
        description="A gauge in service is past its calibration due date.",
        category=Category.QUALITY,
        severity="critical",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_DIGEST}),
        # A standing overdue gauge is ONE unread inbox row per person (re-raised once read, while
        # still overdue), plus the digest line -- not a fresh push every morning.
        recurring=True,
        source_event_types=(),  # cron-driven via dispatch_direct (check_calibrations_job)
        roles=(UserRole.QUALITY,),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="cert.expiring",
        label="Certification expiring",
        description="An operator certification is expiring.",
        category=Category.QUALITY,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_DIGEST}),
        recurring=True,
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.SUPERVISOR, UserRole.QUALITY),
    ),
    CatalogEntry(
        event_key="cert.expired",
        label="Certification expired",
        description="An operator certification has expired.",
        category=Category.QUALITY,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_DIGEST}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.SUPERVISOR, UserRole.QUALITY),
    ),
    CatalogEntry(
        event_key="complaint.received",
        label="Customer complaint received",
        description="A customer complaint was received.",
        category=Category.QUALITY,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.QUALITY, UserRole.MANAGER),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="complaint.status_changed",
        label="Customer complaint updated",
        description="A customer complaint changed status.",
        category=Category.QUALITY,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.QUALITY, UserRole.MANAGER),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="rma.approved",
        label="RMA approved",
        description="A return material authorization was approved.",
        category=Category.QUALITY,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.QUALITY,),
        departments=("Quality",),
    ),
    CatalogEntry(
        event_key="rma.received",
        label="RMA received",
        description="Returned material was received.",
        category=Category.QUALITY,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.QUALITY,),
        departments=("Quality",),
    ),
    # ---------------- Purchasing & Inventory ----------------
    CatalogEntry(
        event_key="po.sent",
        label="Purchase order sent",
        description="A purchase order was sent to a vendor.",
        category=Category.PURCHASING,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("purchase_order_sent",),
        departments=("Purchasing",),
        resolver=resolve_po_creator,
    ),
    CatalogEntry(
        event_key="po.deleted",
        label="Purchase order deleted",
        description="A purchase order was soft-deleted.",
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
        departments=("Purchasing",),
    ),
    CatalogEntry(
        event_key="receipt.created",
        label="Material received",
        description="Material was received against a purchase order.",
        category=Category.PURCHASING,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=("purchase_order_received",),
        departments=("Purchasing",),
        resolver=resolve_po_creator,
    ),
    CatalogEntry(
        event_key="receipt.voided",
        label="Receipt voided",
        description="A posted receipt was voided.",
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("receipt_voided",),
        roles=(UserRole.MANAGER, UserRole.QUALITY),
        departments=("Purchasing",),
    ),
    CatalogEntry(
        event_key="receipt.corrected",
        label="Receipt corrected",
        description="A posted receipt was corrected.",
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("receipt_corrected",),
        roles=(UserRole.MANAGER, UserRole.QUALITY),
        departments=("Purchasing",),
    ),
    CatalogEntry(
        event_key="receipt.inspection_cleared",
        label="Inspection hold cleared",
        description="An incoming-inspection hold was waived and the material posted to stock.",
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("receipt_inspection_cleared",),
        roles=(UserRole.MANAGER, UserRole.QUALITY),
        departments=("Purchasing",),
        # Same audience and shape as receipt.voided / receipt.corrected on purpose:
        # it is the third post-receipt verb and the most quality-relevant of the
        # three -- it takes a lot OFF the inspection queue and puts uninspected
        # material on the shelf. Leaving it uncataloged would have made the one
        # waiver verb the only silent one, while a quantity correction pinged
        # Quality. The audit row alone does not cover it: GET /audit/ is
        # ADMIN/MANAGER-only, so QUALITY -- authorized to perform the waiver --
        # cannot read it back. The deep link is derived by notification_dispatch
        # from entity_type="po_receipt" + the payload's po_id, like its two siblings.
    ),
    CatalogEntry(
        event_key="vendor.deactivated",
        label="Vendor deactivated",
        description="A vendor was deactivated or deleted.",
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
        departments=("Purchasing", "Quality"),
    ),
    CatalogEntry(
        event_key="stock.low",
        label="Low stock",
        description="Parts are at or below their reorder point.",
        category=Category.PURCHASING,
        severity="warning",
        # In-app so it reaches the bell (it was digest-only, and the digest reached almost no one).
        # One daily count; recurring, so an unread one is not stacked by the next morning's.
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_DIGEST}),
        recurring=True,
        source_event_types=(),  # cron-driven via dispatch_direct
        departments=("Purchasing", "Inventory"),
    ),
    CatalogEntry(
        event_key="material.allocation_shortage",
        label="Tied material shortage",
        description=(
            "Consuming material tied to a work order drove the source lot negative — "
            "production was recorded, but stock did not cover it."
        ),
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        # Distinct from ``stock.low`` (cron-driven, reorder-point based): this fires at
        # the moment of consumption, from ``material_consumption_service``.
        source_event_types=("material_allocation_shortage",),
        departments=("Purchasing", "Inventory"),
    ),
    CatalogEntry(
        event_key="material.backflush_shortage",
        label="Backflush material shortage",
        description=(
            "Backflushing a completed work order's components drove a source lot negative — "
            "the job was completed, but stock did not cover its bill of material."
        ),
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        # Sibling of ``material.allocation_shortage``: same moment (consumption), different
        # engine. That one fires from the operation-scoped tie engine; this one from the
        # work-order completion backflush (``completion_inventory_service``). Distinct keys
        # so an operator can tell a tied-material shortage from a BOM shortage, and so the
        # settings matrix can gate them independently.
        #
        # ``backflush_shortage`` has been EMITTED since Batch 6 with no catalog row, so
        # the outbox has been silently dropping it. This entry is the whole wiring; the
        # emit site is unchanged.
        source_event_types=("backflush_shortage",),
        departments=("Purchasing", "Inventory"),
    ),
    CatalogEntry(
        event_key="material.allocation_consumption_failed",
        label="Tied material consumption failed",
        description=(
            "Consuming material tied to a work order raised and was rolled back — "
            "production was recorded, but the tied stock was NOT depleted."
        ),
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        # The DEGRADED sibling of ``material.allocation_shortage``, and it must not be
        # quieter than the condition it degrades from. A shortage still moves stock (a lot
        # goes negative) and notifies; this is "nothing moved at all", which is the worse
        # material-trail gap. Where ``chk_inventory_items_quantity_non_negative`` is live,
        # every shortage becomes THIS -- so without an entry here that deployment gets no
        # consumption notification whatsoever.
        source_event_types=("material_allocation_consumption_failed",),
        departments=("Purchasing", "Inventory"),
    ),
    CatalogEntry(
        event_key="material.backflush_failed",
        label="Backflush consumption failed",
        description=(
            "Backflushing a completed work order's components raised and was rolled back — "
            "the job was completed, but that component's stock was NOT depleted."
        ),
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        # Same relationship to ``material.backflush_shortage`` that
        # ``material.allocation_consumption_failed`` has to
        # ``material.allocation_shortage``: the rolled-back case, kept separately keyed so
        # an operator can tell "stock went negative" from "stock never moved" without
        # opening the audit log, and so the settings matrix can gate them independently.
        source_event_types=("backflush_component_failed",),
        departments=("Purchasing", "Inventory"),
    ),
    CatalogEntry(
        event_key="material.backflush_demand_refused",
        label="Backflush demand refused",
        description=(
            "A completed work order's BOM or routing could not be resolved cleanly, so the backflush "
            "refused that component (or the whole leg) and moved NO material for it."
        ),
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        # The third member of the backflush family, after ``material.backflush_shortage``
        # ("stock went negative") and ``material.backflush_failed`` ("the draw raised and
        # rolled back"). This one is "the system judged the DEMAND itself untrustworthy and
        # declined to issue it" -- a BOM line with quantity 0, a unit-of-measure mismatch, a
        # deleted component, a cycle, a routing/BOM disagreement.
        #
        # It must not be quieter than the two above, and it is the LEAST self-correcting of
        # the three: the refusal fires at completion on a part that is already armed, and
        # nothing disarms it, so every subsequent job under-issues the same component until
        # somebody fixes the BOM line the diagnostic names. The audit row alone
        # (``BACKFLUSH_DEMAND_REFUSED``) is a record, not a signal.
        source_event_types=("backflush_demand_refused",),
        departments=("Purchasing", "Inventory"),
    ),
    CatalogEntry(
        event_key="mrp.expedite_required",
        label="Expedite required",
        description="MRP flagged a part that must be expedited.",
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=(),  # mrp_auto via dispatch_direct
        departments=("Purchasing",),
    ),
    CatalogEntry(
        event_key="mrp.completed",
        label="MRP run completed",
        description="An MRP run finished.",
        category=Category.PURCHASING,
        severity="info",
        default_channels=frozenset({CHANNEL_EMAIL}),
        source_event_types=(),  # MRP jobs via dispatch_direct
        roles=(UserRole.MANAGER,),
    ),
    CatalogEntry(
        event_key="mrp.review_needed",
        label="MRP actions need review",
        description="An MRP run produced actions requiring review.",
        category=Category.PURCHASING,
        severity="info",
        default_channels=frozenset({CHANNEL_EMAIL}),
        source_event_types=(),  # MRP jobs via dispatch_direct
        roles=(UserRole.MANAGER,),
    ),
    CatalogEntry(
        event_key="capacity.overload",
        label="Capacity conflicts detected",
        description="Scheduling detected capacity conflicts.",
        category=Category.PURCHASING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=(),  # scheduling jobs via dispatch_direct
        roles=(UserRole.MANAGER,),
    ),
    # ---------------- Sales / Shipping / Engineering / Maintenance / System ----------------
    CatalogEntry(
        event_key="quote.sent",
        label="Quote sent",
        description="A customer quote was sent.",
        category=Category.SALES,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.MANAGER,),
        departments=("Sales",),
    ),
    CatalogEntry(
        event_key="quote.accepted",
        label="Quote accepted",
        description="A customer accepted a quote.",
        category=Category.SALES,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.MANAGER,),
        departments=("Sales",),
    ),
    CatalogEntry(
        event_key="quote.expiring",
        label="Quote expiring",
        description="A sent quote is about to expire.",
        category=Category.SALES,
        severity="warning",
        default_channels=frozenset({CHANNEL_DIGEST}),
        recurring=True,
        source_event_types=(),  # cron-driven via dispatch_direct
        departments=("Sales",),
    ),
    CatalogEntry(
        event_key="shipment.shipped",
        label="Shipment shipped",
        description="A shipment was shipped.",
        category=Category.SHIPPING,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=("shipment_shipped",),
        roles=(UserRole.SHIPPING,),
        departments=("Sales", "Shipping"),
    ),
    CatalogEntry(
        event_key="shipment.delivery_exception",
        label="Delivery exception",
        description="A shipment hit a delivery exception.",
        category=Category.SHIPPING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.SHIPPING,),
        departments=("Sales", "Shipping"),
    ),
    CatalogEntry(
        event_key="coc.generation_failed",
        label="CoC generation failed",
        description="A certificate of conformance failed to generate.",
        category=Category.SHIPPING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("coc_generation_failed",),
        roles=(UserRole.SHIPPING, UserRole.QUALITY),
        departments=("Shipping", "Quality"),
    ),
    CatalogEntry(
        event_key="eco.submitted",
        label="ECO submitted",
        description="An engineering change order was submitted.",
        category=Category.ENGINEERING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.MANAGER,),
    ),
    CatalogEntry(
        event_key="eco.approved",
        label="ECO approved",
        description="An engineering change order was approved.",
        category=Category.ENGINEERING,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=(),  # PR 6 instrumentation
    ),
    CatalogEntry(
        event_key="eco.rejected",
        label="ECO rejected",
        description="An engineering change order was rejected.",
        category=Category.ENGINEERING,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=(),  # PR 6 instrumentation
    ),
    CatalogEntry(
        event_key="eco.implemented",
        label="ECO implemented",
        description="An engineering change order was implemented.",
        category=Category.ENGINEERING,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=(),  # PR 6 instrumentation
    ),
    # The part change log (PR 5c, ``services/part_change_notifications.py``). Payloads carry the entry
    # label, statuses and ids only -- never the description, title, response or a part number -- and
    # none is SMS-eligible. Every entry but suggestion_created takes its WHOLE audience from its
    # resolver (``roles=()``) and is excluded from Admin Settings -> Email Recipients
    # (``notification_email_recipients.EMAIL_RECIPIENT_EXCLUDED_EVENTS``).
    CatalogEntry(
        event_key="change_log.suggestion_created",
        label="Change suggestion raised",
        description="Someone suggested a change to a part, from the floor or the office.",
        category=Category.ENGINEERING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        sms_eligible=False,
        source_event_types=("part_change_suggestion_created",),
        # Owner ruling Q5 (2026-12-10): Admin, Manager and Engineering-grant holders; no Supervisors.
        roles=(UserRole.ADMIN, UserRole.MANAGER),
        resolver=resolve_engineering_grant_holders,
    ),
    CatalogEntry(
        event_key="change_log.response_posted",
        label="Response to your change suggestion",
        description="Engineering responded to a change you suggested.",
        category=Category.ENGINEERING,
        severity="info",
        # Owner ruling Q9 (2026-12-10): the floor author hears of a response through the BELL only.
        default_channels=frozenset({CHANNEL_IN_APP}),
        sms_eligible=False,
        source_event_types=("part_change_responded",),
        resolver=resolve_change_suggestion_author,
    ),
    CatalogEntry(
        event_key="change_log.needs_verification",
        label="Change verification needed",
        description="An engineering change was recorded and needs verifying on a unit built after it.",
        category=Category.ENGINEERING,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        sms_eligible=False,
        source_event_types=("part_change_recorded",),
        # Supervisor + Quality minus the author and every writer/editor: the resolver is the audience.
        resolver=resolve_change_verifiers,
    ),
    CatalogEntry(
        event_key="change_log.verified",
        label="Change verified",
        description="An engineering change you recorded or suggested was verified on a unit.",
        category=Category.ENGINEERING,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        sms_eligible=False,
        source_event_types=("part_change_verified",),
        resolver=resolve_change_verified_recipients,
    ),
    # Both maintenance entries are direct-dispatched by ``check_maintenance_due_job``
    # (``jobs/notification_jobs.check_maintenance_due_task``), never from an event, to the Maintenance
    # department plus the Admins (owner decision 2026-11-20).
    CatalogEntry(
        event_key="maintenance.due",
        label="Maintenance due",
        description="Preventive maintenance comes due within 7 days (sent once per due date).",
        category=Category.MAINTENANCE,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # direct-dispatched by check_maintenance_due_job
        roles=(UserRole.ADMIN,),
        departments=("Maintenance",),
    ),
    CatalogEntry(
        event_key="maintenance.overdue",
        label="Maintenance overdue",
        description="Preventive maintenance is past its due date.",
        category=Category.MAINTENANCE,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        recurring=True,
        source_event_types=(),  # direct-dispatched by check_maintenance_due_job
        roles=(UserRole.ADMIN,),
        departments=("Maintenance",),
    ),
    CatalogEntry(
        event_key="downtime.started",
        label="Downtime started",
        description="A machine downtime event started.",
        category=Category.MAINTENANCE,
        severity="critical",
        default_channels=frozenset({CHANNEL_IN_APP}),
        sms_eligible=True,
        source_event_types=("downtime_started",),
        roles=(UserRole.SUPERVISOR, UserRole.MANAGER),
    ),
    CatalogEntry(
        event_key="downtime.resolved",
        label="Downtime resolved",
        description="A machine downtime event was resolved.",
        category=Category.MAINTENANCE,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=("downtime_resolved",),
        roles=(UserRole.SUPERVISOR, UserRole.MANAGER),
    ),
    CatalogEntry(
        event_key="comment.mention",
        label="You were mentioned",
        description="You were @mentioned in a comment.",
        category=Category.SYSTEM,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        mandatory_channel=CHANNEL_IN_APP,
        # Emitted by comment_service on create (everyone mentioned) and on edit (only people
        # newly added). Person-addressed: deliberately NOT under Admin Settings -> Email
        # Recipients (notification_email_recipients.EMAIL_RECIPIENT_EXCLUDED_EVENTS). The
        # payload never carries the comment text.
        source_event_types=("comment_mentioned",),
        resolver=resolve_comment_mentioned_users,
    ),
    CatalogEntry(
        event_key="comment.added",
        label="New comment",
        description="A comment was added to a record you watch.",
        category=Category.SYSTEM,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        # Emitted by comment_service on create only (an edit notifies new mentions, not watchers).
        source_event_types=("comment_added",),
        resolver=resolve_comment_watchers,
    ),
    CatalogEntry(
        event_key="account.locked",
        label="Account locked",
        description="An account was locked after repeated failed logins.",
        category=Category.SYSTEM,
        severity="critical",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        mandatory_channel=CHANNEL_EMAIL,
        source_event_types=(),  # PR 6 instrumentation
        roles=(UserRole.ADMIN,),
    ),
    CatalogEntry(
        event_key="import.completed",
        label="Import completed",
        description="A data import finished.",
        category=Category.SYSTEM,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
    ),
    CatalogEntry(
        event_key="import.failed",
        label="Import failed",
        description="A data import failed.",
        category=Category.SYSTEM,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        source_event_types=(),  # PR 6 instrumentation
    ),
    CatalogEntry(
        event_key="visitor.check_in",
        label="Visitor checked in",
        description="A visitor checked in and named you as host.",
        category=Category.SYSTEM,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP, CHANNEL_EMAIL}),
        source_event_types=(),  # not outbox-driven: dispatched directly via dispatch_notification_direct_job
        #                          from visitor_log_service._notify_host_best_effort. As of 2026-07-29 the host
        #                          gets an in-app row + an email that NAMES the visitor (company, purpose,
        #                          Central-formatted arrival time) and renders the visitor_check_in template.
        #                          The description below is the static preferences-matrix label, not the body.
    ),
    CatalogEntry(
        event_key="floor_pin.lockout",
        label="Floor PIN locked out",
        description=(
            "Repeated wrong PINs locked an Employee ID's floor PIN for 24 hours or more — someone may be "
            "guessing it. Unlock it early from Users if the person needs to sign in."
        ),
        category=Category.SYSTEM,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        # A security signal for the people who can act on it: forced on, in-app only.
        mandatory_channel=CHANNEL_IN_APP,
        sms_eligible=False,
        # One unread row per locked user per Admin: an attacker walking a badge up the tiers
        # (24 h -> 48 h -> ...) must not stack a row per tier.
        recurring=True,
        # Emitted by the badge sign-on step (app.api.endpoints.auth._notify_long_floor_pin_lock)
        # when a wrong PIN starts a lock of 24 hours or more. The payload carries the user id and
        # the tier only -- never a PIN, never a badge number. The link lands on Users.
        source_event_types=("floor_pin_lockout",),
        roles=(UserRole.ADMIN,),
    ),
    # --- Labor AI (2026-12-05, spec 5.4). Cron-direct via dispatch_direct from
    # app.jobs.labor_ai_jobs; no SMS (owner ruling 2). Bodies carry counts, times and work
    # center names only -- no person names, part numbers or operation names (NOTIFICATIONS.md
    # section 11.1). Links land on Labor Review (app.services.notification_links).
    CatalogEntry(
        event_key="labor.clocks_open_after_shift",
        label="Clocks still open after shift end",
        description=(
            "Once per shift that ends with labor clocks still open: how many, when they started and "
            "at which work centers, so a supervisor can close them."
        ),
        category=Category.PRODUCTION,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        sms_eligible=False,
        # One digest per shift occurrence: keyed on the shift's end (related_type
        # "LaborOpenClockDigest", related_id = its UTC minute), or on the production day
        # without shifts ("LaborOpenClockDigestDay", YYYYMMDD).
        recurring=True,
        source_event_types=(),  # cron-driven via dispatch_direct (labor_ai_sweep_job)
        roles=(UserRole.SUPERVISOR, UserRole.MANAGER),
    ),
    CatalogEntry(
        event_key="labor_ai.daily_summary",
        label="Labor AI daily summary",
        description=(
            "Once a day: what Labor AI closed and approved on the last production day, what people "
            "reverted, and how many entries still need a person."
        ),
        category=Category.PRODUCTION,
        severity="info",
        default_channels=frozenset({CHANNEL_IN_APP}),
        sms_eligible=False,
        # One summary per company production day ("LaborAiDailySummary", YYYYMMDD).
        recurring=True,
        source_event_types=(),  # cron-driven via dispatch_direct (labor_ai_daily_summary_job)
        roles=(UserRole.SUPERVISOR, UserRole.MANAGER),
    ),
    CatalogEntry(
        event_key="labor_ai.paused",
        label="Labor AI paused automatic closes",
        description=(
            "Labor AI stopped closing forgotten clocks on its own because too many were due at once; "
            "they wait for a person in Labor Review."
        ),
        category=Category.SYSTEM,
        severity="warning",
        default_channels=frozenset({CHANNEL_IN_APP}),
        sms_eligible=False,
        # At most once per production day ("LaborAiPaused", YYYYMMDD).
        recurring=True,
        source_event_types=(),  # cron-driven via dispatch_direct (labor_ai_sweep_job)
        roles=(UserRole.ADMIN, UserRole.MANAGER),
    ),
]


# ---------------------------------------------------------------------------
# Registry + reverse index
# ---------------------------------------------------------------------------

CATALOG: Dict[str, CatalogEntry] = {entry.event_key: entry for entry in _ENTRIES}

# Reverse index: emitted OperationalEvent.event_type -> event_key. Built from every
# entry's source_event_types. A source event type must map to exactly one key.
SOURCE_EVENT_TYPE_TO_KEY: Dict[str, str] = {}
for _entry in _ENTRIES:
    for _source in _entry.source_event_types:
        if _source in SOURCE_EVENT_TYPE_TO_KEY:  # pragma: no cover - config guard
            raise RuntimeError(
                f"Duplicate source_event_type mapping: {_source!r} -> "
                f"{SOURCE_EVENT_TYPE_TO_KEY[_source]!r} and {_entry.event_key!r}"
            )
        SOURCE_EVENT_TYPE_TO_KEY[_source] = _entry.event_key


def get_entry(event_key: str) -> Optional[CatalogEntry]:
    return CATALOG.get(event_key)


def entry_for_event_type(event_type: str) -> Optional[CatalogEntry]:
    key = SOURCE_EVENT_TYPE_TO_KEY.get(event_type)
    return CATALOG.get(key) if key else None


def should_fire(entry: CatalogEntry, event) -> bool:
    """Apply the transition gate for an outbox event. True => fan out."""
    gate = TRANSITION_GATES.get(entry.event_key)
    if gate is None:
        return True
    try:
        return bool(gate(event))
    except Exception:  # pragma: no cover - a bad payload must not fan out
        return False
