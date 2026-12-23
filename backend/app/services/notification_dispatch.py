"""Notification dispatch core — the single fan-out path for every channel.

Two entry points funnel into ``_fan_out``:

* ``dispatch_for_event(db, event)`` — the transactional-outbox path. Runs in the ARQ
  ``dispatch_notification_job`` from a committed ``OperationalEvent``; derives
  title/body/link/recipients from the event + catalog. Does NOT commit (the job commits
  the notification rows + the ``notified_at`` marker in one transaction).
* ``dispatch_direct(db, ...)`` — for crons / MRP / scheduling that already resolved the
  triggering entities and recipients in worker context. Commits its own writes.

Compliance (``NOTIFICATIONS_PLAN.md`` §8, ``PR1_DESIGN_SPEC.md`` §C/§D/§K):
* every recipient-resolution source is filtered by the event's ``company_id`` and
  ``User.is_active``;
* every written row (``Notification``, ``NotificationLog``, ``DigestQueue``) stamps
  ``company_id`` from the event — never derived-from-nothing;
* actor exclusion applies to automatic audiences; explicit admin email subscriptions
  receive emails for their own actions as well;
* preferences are resolved in memory with NO row auto-create (§9.8);
* mandatory-channel events force their catalog-named channel on regardless of prefs — and
  where that channel is EMAIL but the recipient has no deliverable address, IN_APP is forced
  on as well, so the "can never be fully muted" guarantee still lands somewhere. That
  fallback lives in :func:`channels_from_pref`, the SHARED resolver the settings API renders
  from, NOT in the fan-out: the two must never disagree about what will be sent, and while
  it sat in the fan-out they did — a badge-only recipient who muted ``in_app`` for
  ``account.locked`` was shown "nothing" by the settings screen and sent an in-app row;
* the email leg never records a delivery it did not attempt: an address this system minted
  as a placeholder (``user_identity.is_synthetic_email`` — badge-only accounts, legacy
  ``.local`` imports) — or no address at all — is not enqueued, and its ``NotificationLog``
  row is written ``sent=False`` with the cause in ``error``;
* the SMS leg (§3.4) sends only bodies built by ``sms_content.build_sms_body`` from the
  catalog label + a sanitized record identifier + at most one vetted closed-vocabulary
  classifier — never the caller-composed title/body — and only for opted-in, SMS-eligible
  events to users with a phone on file; the ``allow_sms_egress`` kill switch is enforced
  fail-closed in ``sms_service``.

Content rules (revised 2026-07-29, after CMMC L2 was descoped — the boundary decision of
record is ``docs/NOTIFICATIONS.md`` §11.1; read it before widening either allowlist):
* EMAIL/in-app bodies carry the catalog description plus a detail line composed from the
  ``_DETAIL_KEYS`` payload allowlist (statuses, quantities, day counts, short reasons).
  Composition reads the PAYLOAD only — no DB re-query. Receipt emails additionally
  show the received line's part number/name, quantity/unit and lot snapshot.
* SMS is relaxed far less, because an SMS renders on a locked screen: one classifier from
  the ``_SMS_DETAIL_KEYS`` FIELD allowlist, vetted again by ``safe_detail`` as a VALUE.
  Two fences, both required. ``reason`` is in the email allowlist and NOT the SMS one.

Runs only in the ARQ worker (a running event loop always exists), so emails/SMS are
enqueued with ``await enqueue_job(...)``; never ``enqueue_job_best_effort`` (which
``asyncio.run``s and would RuntimeError inside the loop).
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional, Sequence

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.queue import enqueue_job, get_redis_pool
from app.models.notification import DigestQueue, Notification, NotificationLog, NotificationPreference
from app.models.user import User
from app.services import notification_links as links
from app.services.background_email_status import notify_background_email_failure
from app.services.notification_catalog import (
    ALL_CHANNELS,
    CHANNEL_DIGEST,
    CHANNEL_EMAIL,
    CHANNEL_IN_APP,
    CHANNEL_SMS,
    LABOR_AI_IN_APP_ONLY_EVENTS,
    CatalogEntry,
    entry_for_event_type,
    get_entry,
    should_fire,
)
from app.services.notification_email_recipients import email_recipient_ids
from app.services.sms_content import build_sms_body
from app.services.sms_service import SMS_COLLAPSE_DELAY_SECONDS, SMS_HOURLY_CAP_PER_USER, reserve_sms_quota
from app.services.user_identity import is_synthetic_email

logger = logging.getLogger(__name__)

# Per-recipient/per-channel Redis dedup window (seconds). Guards retry re-enqueue,
# the enqueue-vs-sweeper race, and multiple emits within one flow. Best-effort: if
# Redis is down we skip dedup (the notified_at marker still bounds duplicates).
_DEDUP_WINDOW_SECONDS = 300
_DEDUP_KEYS_HELD: ContextVar[Optional[List[str]]] = ContextVar("notify_dedup_keys", default=None)
_DEDUP_LOST: ContextVar[bool] = ContextVar("notify_dedup_lost", default=False)

# Delay applied to the SMS send job so the NotificationLog row the dispatcher creates
# for it is committed before the job reads it (see _dispatch_sms).
_SMS_ENQUEUE_DEFER_SECONDS = 2

# Recorded in NotificationLog.error when the email leg refuses to enqueue because the
# recipient's address is a placeholder this system minted (see the fan-out loop). Written
# for an operator reading the delivery log, not for a developer: it names the cause and
# implies the fix (put a real address on the account), and it never claims a send happened.
_UNDELIVERABLE_EMAIL_ERROR = (
    "No deliverable address: placeholder minted for a badge-only or legacy imported "
    "account. Nothing was sent. Add a real email address to this user to receive these."
)

# The OTHER undeliverable shape, and it gets its own wording rather than reusing the one
# above: an empty/whitespace address is not a minted placeholder, and a row claiming a
# placeholder was minted would send an operator looking for a badge-only account that does
# not exist. ``NotificationLog.error`` can never be corrected after the fact any more than
# an audit row can, so the two causes are recorded as the two different problems they are.
_MISSING_EMAIL_ERROR = (
    "No deliverable address: this account has no email address on file. Nothing was sent. "
    "Add a real email address to this user to receive these."
)

_IDENTIFIER_KEYS = (
    "work_order_number",
    "ncr_number",
    "receipt_number",
    "po_number",
    "fai_number",
    "car_number",
    "shipment_number",
    "quote_number",
    "equipment_id",
    "blocker_id",
    # LAST on purpose (Dispatch v2, 2026-11-04 -- docs/NOTIFICATIONS.md section 11.1): the
    # machine code titles a dispatch.changed row ("Dispatch order changed: BRAKE-1").
    # Appended after every record key so no existing event's title can change; inert for
    # them (no other emitted payload carries it).
    "work_center_code",
    # LAST on purpose (part change log, PR 5c): the entry label ("CL-0007") titles every
    # change_log.* row and a comment on a change-log entry. Appended after every other key so no
    # existing event's title can change. A LABEL only -- the payload never carries the entry's
    # description, title, response or part number.
    "change_entry_label",
)

# Payload keys whose value may appear as the SMS classifier. This is the FIRST of
# two fences (``sms_content.safe_detail`` is the second): it decides which FIELD is
# eligible, so a field carrying operator-typed text can never be considered at all.
# Every key here must hold a str-backed ENUM value, never free text -- deliberately
# excluding "title", "note", "reason", "scrap_reason", "defect_type" and "step_label",
# all of which are operator-typed and routinely contain customer and part detail.
_SMS_DETAIL_KEYS = (
    "category",
    "planned_type",
    "source",
)

# Payload keys allowed into the EMAIL detail line, with their display labels. Email
# is a mailbox rather than a lock screen, so this is broader than the SMS allowlist
# (quantities and short reasons are permitted -- see the boundary decision recorded
# in docs/NOTIFICATIONS.md section 11.1). It is still an allowlist rather than "dump
# the payload": that keeps a future emit site from silently widening what is mailed.
_DETAIL_KEYS = (
    ("status", "Status"),
    ("old_status", "From"),
    ("new_status", "To"),
    ("quantity_complete", "Qty complete"),
    ("quantity_scrapped", "Qty scrapped"),
    ("quantity_affected", "Qty affected"),
    ("quantity_received", "Qty received"),
    ("quantity_accepted", "Qty accepted"),
    ("quantity_rejected", "Qty rejected"),
    ("old_priority", "Priority was"),
    ("new_priority", "Priority now"),
    ("days_late", "Days late"),
    ("days_until_expiry", "Days to expiry"),
    ("disposition", "Disposition"),
    ("category", "Category"),
    ("source", "Source"),
    ("inspection_method", "Inspection"),
    ("reason", "Reason"),
    # LAST on purpose (work-order comments, 2026-11-16): the author's name on a comment.mention /
    # comment.added email ("By: Jane Doe") -- the "who" of a notification whose comment TEXT is
    # deliberately never sent. Appended after every existing key so no existing email changes
    # (no other emitted payload carries it). Never in _SMS_DETAIL_KEYS: a person's name does not
    # go on a lock screen. Deliberately not ``actor_display``, which section 11.1 keeps out of
    # email.
    ("comment_author", "By"),
)

# Detail values are truncated so a long operator-typed reason cannot turn an email
# subject line into a wall of text. Email is far more permissive than SMS, but not
# unbounded.
_EMAIL_DETAIL_VALUE_MAX = 120


# ---------------------------------------------------------------------------
# Content + link builders (identifier + event + allowlisted payload detail, §11.1)
# ---------------------------------------------------------------------------


def _payload_identifier(payload: Dict) -> Optional[str]:
    for key in _IDENTIFIER_KEYS:
        value = payload.get(key)
        if value:
            return str(value)
    return None


def _payload_sms_detail(payload: Dict) -> Optional[str]:
    """First fence for the SMS classifier: pick the first allowlisted ENUM field.

    ``sms_content.safe_detail`` is the second fence and rejects the value if it is
    not a single enum-shaped token. Both are required.
    """
    for key in _SMS_DETAIL_KEYS:
        value = payload.get(key)
        if value:
            return str(value)
    return None


def _payload_detail_line(payload: Dict) -> Optional[str]:
    """Compose the email detail line from the ``_DETAIL_KEYS`` allowlist.

    Returns e.g. ``"Qty complete: 40 | Qty scrapped: 2 | Reason: material"`` or
    ``None`` when the payload carries none of the allowlisted keys.
    """
    parts = []
    for key, label in _DETAIL_KEYS:
        value = payload.get(key)
        if value is None or value == "":
            continue
        text = " ".join(str(value).split())
        if len(text) > _EMAIL_DETAIL_VALUE_MAX:
            text = text[: _EMAIL_DETAIL_VALUE_MAX - 3].rstrip() + "..."
        parts.append(f"{label}: {text}")
    return " | ".join(parts) if parts else None


def _content_for_event(entry: CatalogEntry, event) -> tuple[str, str]:
    """Title/body for an outbox event.

    Title is the catalog label plus the record identifier. Body is the catalog
    description plus a detail line composed from the ``_DETAIL_KEYS`` payload
    allowlist -- quantities, statuses, transitions and short reasons, so the email
    is triageable without logging in (boundary decision of record:
    docs/NOTIFICATIONS.md section 11.1, 2026-07-29).

    Reads the PAYLOAD only. The dispatcher deliberately does not query the database
    to resolve ``part_id`` into a part number, so part numbers and customer names
    stay absent -- that is a scope/N+1 decision, not a security boundary.

    ``entry.description`` stays a static string because it is also served to the
    preferences matrix by ``GET /notifications/catalog``; the composition happens
    here instead of mutating the catalog.
    """
    payload = event.event_payload or {}
    identifier = _payload_identifier(payload)
    title = f"{entry.label}: {identifier}" if identifier else entry.label
    detail = _payload_detail_line(payload)
    body = f"{entry.description}\n\n{detail}" if detail else entry.description
    return title, body


def _receipt_email_context(event) -> Optional[Dict]:
    """Explicit, receipt-only email fields from the immutable event snapshot.

    Old events without a part snapshot retain the generic notification. Each
    receipt represents one PO line; never show every ordered line as received.
    """
    if event.event_type != "purchase_order_received":
        return None
    payload = event.event_payload or {}
    part_number = payload.get("part_number")
    if not isinstance(part_number, str) or not part_number.strip():
        return None
    try:
        quantity = Decimal(str(payload.get("quantity_received")))
    except InvalidOperation:
        return None
    if not quantity.is_finite() or quantity <= 0:
        return None
    quantity_text = format(quantity, "f")
    if "." in quantity_text:
        quantity_text = quantity_text.rstrip("0").rstrip(".")

    def text(key):
        value = payload.get(key)
        return value.strip() if isinstance(value, str) else ""

    return {
        "po_number": text("po_number"),
        "receipt_status": text("status").replace("_", " ").capitalize(),
        "received_items": [
            {
                "part_number": part_number.strip(),
                "part_name": text("part_name"),
                "quantity": quantity_text,
                "unit": text("unit_of_measure"),
                "lot_number": text("lot_number"),
            }
        ],
    }


def _is_positive_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _link_for_event(event) -> Optional[str]:
    """Relative SPA route for an outbox event's deep link, or ``None``.

    CONTRACT: every path returned here MUST resolve to a real route declared in
    ``frontend/src/App.tsx``. An unresolvable path renders App.tsx's catch-all
    ``NotFound``, which is mounted with no ``Layout`` and no ``PrivateRoute`` — the whole
    chrome vanishes and it reads to the user as "the app broke", not "bad link". Work
    orders, parts, and purchase orders have by-id detail routes; other records land on
    an existing list page plus a param that page already reads. When no honest
    destination exists, return ``None`` — a non-navigating row is correct; a link
    into a page that cannot honour it is not.

    Every value comes from ``app/services/notification_links.py``; never build one inline.
    ``tests/test_notification_link_routes.py`` parses App.tsx and enforces both halves.

    Pure function of the event — reads ``work_order_id`` / ``entity_type`` / ``entity_id``
    and the PAYLOAD only, no DB re-query (same rule as ``_title_body_for_event``).
    """
    payload = event.event_payload or {}
    entity_type = (event.entity_type or "").lower()
    entity_id = event.entity_id
    # ABOVE the work-order fallback: a change-log event (and a comment on a change-log entry) may
    # carry the work order it was raised on or verified on -- for that work order's timeline -- but it
    # is ABOUT the entry, so it links to the entry on its part, never to the work order.
    if entity_type == "part_change_event" or (
        entity_type == "comment" and payload.get("record_type") == "part_change_entry"
    ):
        part_id, entry_id = payload.get("part_id"), payload.get("entry_id")
        if _is_positive_int(part_id) and _is_positive_int(entry_id):
            return links.part_change_entry(part_id, entry_id)
        return None
    if event.work_order_id:
        return links.work_order_detail(event.work_order_id)
    if entity_type == "po_receipt" and payload.get("po_id"):
        return links.purchase_order(payload["po_id"])
    if entity_type == "purchase_order" and entity_id:
        return links.purchase_order(entity_id)
    if entity_type == "fai" and entity_id:
        return links.quality_fai_detail(entity_id)
    # NCR / CAR / downtime land RECORD-LESS on purpose: the app has no detail view for any
    # of the three, so an id in the URL would be a promise the page cannot keep. No
    # ``entity_id`` is required to build these.
    if entity_type == "ncr":
        return links.QUALITY_NCR_LIST
    if entity_type == "car":
        return links.QUALITY_CAR_LIST
    if entity_type == "downtime_event":
        return links.DOWNTIME_LIST
    # A dispatch notice is about a MACHINE's queue. Record-less on purpose: the shop-floor
    # operations page is where its recipients (operators clocked in there; every role
    # holds work_orders:view) see the new order, and it needs no id to honour the link.
    if entity_type == "work_center":
        return links.SHOP_FLOOR_OPERATIONS
    # A floor-PIN lockout alert names a USER (its only recipients are Admins): record-less, on the
    # Users page where the lock shows and the Unlock verb is.
    if entity_type == "user":
        return links.USERS_ADMIN
    # entity_type == "shipment" is deliberately absent: shipments.work_order_id is
    # nullable=False (models/shipping.py), so the work_order_id branch above always wins
    # first and the old /shipping/{id} branch was unreachable dead code. Do not "restore" it.
    return None


# ---------------------------------------------------------------------------
# Recipient resolution (outbox path)
# ---------------------------------------------------------------------------


def catalog_audience(db: Session, entry: CatalogEntry, company_id: int) -> List[User]:
    """The catalog entry's declared audience: the company's ACTIVE users holding one of
    ``entry.roles`` OR sitting in one of ``entry.departments``, each once, ordered by id.

    The one reading of "who does this event reach by default". The outbox path adds the
    entry's record-derived resolver on top; the scheduled jobs (calibration, low stock, late
    jobs, maintenance) call this directly, so a Quality-ROLE user hears about a gauge whatever
    their Department says, and the Admin Email Recipients preview shows the same people."""
    from sqlalchemy import or_

    conditions = []
    if entry.roles:
        conditions.append(User.role.in_(list(entry.roles)))
    if entry.departments:
        conditions.append(User.department.in_(list(entry.departments)))
    if not conditions:
        return []
    return (
        db.query(User)
        .filter(User.company_id == company_id, User.is_active.is_(True), or_(*conditions))
        .order_by(User.id)
        .all()
    )


def catalog_audience_for(db: Session, event_key: str, company_id: int) -> List[User]:
    """``catalog_audience`` by event key; an uncataloged key reaches nobody."""
    entry = get_entry(event_key)
    return catalog_audience(db, entry, company_id) if entry is not None else []


def _recipients_for_entry(db: Session, entry: CatalogEntry, event, company_id: int) -> List[User]:
    """Resolve the recipient set for a catalog entry, tenant-scoped & active-filtered.

    (roles ∪ departments ∪ entity-derived resolver) − actor. De-duplicated by user id.
    Every source filters by ``company_id`` and ``User.is_active`` (§8).
    """
    by_id: Dict[int, User] = {user.id: user for user in catalog_audience(db, entry, company_id)}

    if entry.resolver is not None:
        for user in entry.resolver(db, event, company_id) or []:
            if user is not None and getattr(user, "is_active", False):
                by_id[user.id] = user

    return list(by_id.values())


# ---------------------------------------------------------------------------
# Preference resolution (in memory, NO row auto-create) + dedup + suppression
# ---------------------------------------------------------------------------


def get_preference_row(db: Session, user_id: int) -> Optional[NotificationPreference]:
    """Fetch a user's saved preference row, or ``None``.

    Read-only by design: it NEVER constructs a row (today's auto-create omits
    ``company_id``, a non-null TenantMixin column — §9.8). A row exists only after an
    explicit save through ``PUT /users/me/notification-preferences``.
    """
    return db.query(NotificationPreference).filter(NotificationPreference.user_id == user_id).first()


def _undeliverable_email_reason(email_address: str) -> Optional[str]:
    """``None`` when mail can actually reach this address, else the cause to record.

    Takes an ALREADY-stripped address. Two shapes are undeliverable and they are
    deliberately distinguishable (see the two constants): an address this system minted
    for itself, and no address at all.
    """
    if not email_address:
        return _MISSING_EMAIL_ERROR
    if is_synthetic_email(email_address):
        return _UNDELIVERABLE_EMAIL_ERROR
    return None


def email_deliverable_for_user(user: User) -> bool:
    """Can the email channel actually reach this user?

    Public because it is an INPUT to :func:`channels_from_pref` (the mandatory-EMAIL
    fallback below), and every caller that renders or performs channel resolution has to
    pass the same answer or the two will disagree — which is the defect this seam exists
    to prevent. The self-service preferences API (``api/endpoints/users.py``) is the other
    caller: it must hand this to :func:`channels_from_pref` so the settings screen shows
    what the dispatcher will really do for THIS user, not for a hypothetical one with a
    working mailbox.
    """
    return _undeliverable_email_reason((user.email or "").strip()) is None


def channels_from_pref(
    pref: Optional[NotificationPreference],
    entry: CatalogEntry,
    *,
    email_deliverable: bool = True,
) -> set:
    """Pure resolution of enabled channels from a (possibly absent) preference row.

    Catalog defaults unless the user saved an explicit entry for this event; the
    mandatory channel is always forced on afterwards, so a mandatory-critical event
    can never be fully muted (§8.9).

    ``email_deliverable`` says whether the recipient's address can actually receive mail
    (:func:`email_deliverable_for_user`). It exists because "forced on" is a guarantee
    about DELIVERY, not about a set-membership: forcing EMAIL for a recipient whose
    address is a placeholder this system minted guarantees nothing at all, so IN_APP is
    forced on beside it and the guarantee lands somewhere the person can read it. EMAIL is
    NOT removed from the set — the fan-out must still write the undeliverable log row that
    records this recipient's address as the problem.

    Scoped to ``mandatory_channel == EMAIL``: the IN_APP-mandatory entries already land in
    the inbox, and an untested "undeliverable -> force in_app" with no channel test would
    start inventing undeliverable EMAIL rows for events nobody asked to be emailed about.

    It DEFAULTS to ``True`` — today's behavior — so a caller that genuinely does not know
    (no user in hand) resolves exactly as before rather than silently widening every
    recipient's channel set. A caller that HAS the user must pass it.
    """
    channels: set = set(entry.default_channels)
    if pref is not None and isinstance(pref.preferences, dict):
        raw = pref.preferences.get(entry.event_key)
        if isinstance(raw, dict):
            channels = {channel for channel in ALL_CHANNELS if raw.get(channel)}
    if entry.mandatory_channel:
        channels.add(entry.mandatory_channel)
        if entry.mandatory_channel == CHANNEL_EMAIL and not email_deliverable:
            channels.add(CHANNEL_IN_APP)
    if entry.event_key in LABOR_AI_IN_APP_ONLY_EVENTS:
        channels.discard(CHANNEL_EMAIL)
        channels.discard(CHANNEL_DIGEST)
    return channels


def resolve_channels(db: Session, user: User, entry: CatalogEntry, *, email_deliverable: bool = True) -> set:
    """Enabled channels for this user+event (loads the preference row, then resolves).

    Public because the self-service preferences API renders the SAME resolution the
    dispatcher applies — one source of truth for "what will actually be sent". Callers
    resolving many events for one user should load the row once with
    :func:`get_preference_row` and call :func:`channels_from_pref` per entry.

    ``email_deliverable`` is passed straight through and carries the same default and the
    same obligation: this wrapper does NOT derive it from ``user`` on the caller's behalf,
    because a silent derivation here would make the two resolution entry points disagree
    in the opposite direction — one deriving, one defaulting — which is the class of
    divergence this parameter exists to close. Pass
    ``email_deliverable=email_deliverable_for_user(user)``."""
    return channels_from_pref(get_preference_row(db, user.id), entry, email_deliverable=email_deliverable)


def _has_unread(db: Session, *, company_id: int, user_id: int, entry: CatalogEntry, related_type, related_id) -> bool:
    return (
        db.query(Notification.id)
        .filter(
            Notification.company_id == company_id,
            Notification.user_id == user_id,
            Notification.event_key == entry.event_key,
            Notification.related_type == related_type,
            Notification.related_id == related_id,
            Notification.is_read.is_(False),
        )
        .first()
        is not None
    )


async def _dedup_reserve(event_key: str, related_type, related_id, user_id: int, channel: str, scope: str = "") -> bool:
    """Atomically reserve the per-recipient/channel dedup key. Returns True when this
    caller won the slot (proceed), False when a recent duplicate already holds it.
    Best-effort: any Redis error returns True (do not suppress on infra failure).

    ``scope="andon"`` keeps an Andon raise off the ordinary-hold reservation for
    the same blocker, so always-notify can still fire after a hold ping. A second
    dispatch of that same Andon event still loses the Andon slot. Flagging a hold
    still reserves the ordinary-hold slot for the original audience, so whichever
    of the two events dispatches first, that audience is notified once.
    """
    try:
        redis = await get_redis_pool()
        scoped = f"{event_key}:{scope}" if scope else event_key
        key = f"werco:notify:dedup:{scoped}:{related_type}:{related_id}:{user_id}:{channel}"
        result = await redis.set(key, "1", ex=_DEDUP_WINDOW_SECONDS, nx=True)
        if result:
            held = _DEDUP_KEYS_HELD.get()
            if held is not None:
                held.append(key)
            return True
        _DEDUP_LOST.set(True)
        return False
    except Exception:  # pragma: no cover - dedup is best-effort
        logger.debug("notification dedup check failed (continuing without dedup)", exc_info=True)
        return True


def begin_dedup_tracking() -> tuple:
    """Start recording Redis slots reserved by this dispatch attempt."""
    return _DEDUP_KEYS_HELD.set([]), _DEDUP_LOST.set(False)


def end_dedup_tracking(tokens: tuple) -> None:
    keys_token, lost_token = tokens
    _DEDUP_KEYS_HELD.reset(keys_token)
    _DEDUP_LOST.reset(lost_token)


def dedup_reservation_lost() -> bool:
    return bool(_DEDUP_LOST.get())


async def release_held_dedup_keys() -> None:
    """Drop Redis slots reserved by a dispatch that did not commit.

    A rolled-back flag must not keep the ordinary-hold slot, or the hold
    dispatch and the flag retry both lose it and the original audience gets
    neither alert.
    """
    keys = list(_DEDUP_KEYS_HELD.get() or [])
    if not keys:
        return
    try:
        redis = await get_redis_pool()
        await redis.delete(*keys)
    except Exception:  # pragma: no cover - dedup is best-effort
        logger.debug("notification dedup release failed", exc_info=True)
    held = _DEDUP_KEYS_HELD.get()
    if held is not None:
        held.clear()


def _already_notified_blocker_created(db: Session, *, company_id: int, user_id: int, related_type, related_id) -> bool:
    """True when this user already has a wo.blocker_created row for the blocker."""
    if related_id is None:
        return False
    if (
        db.query(Notification.id)
        .filter(
            Notification.company_id == company_id,
            Notification.user_id == user_id,
            Notification.event_key == "wo.blocker_created",
            Notification.related_type == related_type,
            Notification.related_id == related_id,
        )
        .first()
        is not None
    ):
        return True
    if (
        db.query(NotificationLog.id)
        .filter(
            NotificationLog.company_id == company_id,
            NotificationLog.user_id == user_id,
            NotificationLog.event_type == "wo.blocker_created",
            NotificationLog.related_type == related_type,
            NotificationLog.related_id == related_id,
        )
        .first()
        is not None
    ):
        return True
    digest_rows = (
        db.query(DigestQueue)
        .filter(
            DigestQueue.company_id == company_id,
            DigestQueue.user_id == user_id,
            DigestQueue.event_type == "wo.blocker_created",
        )
        .all()
    )
    for row in digest_rows:
        data = row.event_data or {}
        if data.get("related_type") == related_type and data.get("related_id") == related_id:
            return True
    return False


def blocker_created_alert_exists(db: Session, event) -> bool:
    """True when any durable wo.blocker_created row already exists for this event's entity."""
    related_type = getattr(event, "entity_type", None)
    related_id = getattr(event, "entity_id", None)
    company_id = getattr(event, "company_id", None)
    if related_id is None or company_id is None:
        return False
    if (
        db.query(Notification.id)
        .filter(
            Notification.company_id == company_id,
            Notification.event_key == "wo.blocker_created",
            Notification.related_type == related_type,
            Notification.related_id == related_id,
        )
        .first()
        is not None
    ):
        return True
    if (
        db.query(NotificationLog.id)
        .filter(
            NotificationLog.company_id == company_id,
            NotificationLog.event_type == "wo.blocker_created",
            NotificationLog.related_type == related_type,
            NotificationLog.related_id == related_id,
        )
        .first()
        is not None
    ):
        return True
    digest_rows = (
        db.query(DigestQueue)
        .filter(
            DigestQueue.company_id == company_id,
            DigestQueue.event_type == "wo.blocker_created",
        )
        .all()
    )
    for row in digest_rows:
        data = row.event_data or {}
        if data.get("related_type") == related_type and data.get("related_id") == related_id:
            return True
    return False


def should_retry_blocker_dispatch(db: Session, event, created: int) -> bool:
    """Leave a hold or flag event pending when dedup lost and no alert committed.

    An in-flight or rolled-back sibling can hold the Redis slot without a durable
    row. Marking this event notified would silence the original audience.
    """
    if getattr(event, "event_type", None) != "work_order_blocker_created":
        return False
    if created:
        return False
    if not dedup_reservation_lost():
        return False
    return not blocker_created_alert_exists(db, event)


def _skip_blocker_created_recipient(
    db: Session,
    *,
    company_id: int,
    user_id: int,
    related_type,
    related_id,
    always_notify_ids: set,
    skip_prior_blocker_audience: bool,
    skip_already_notified_blocker: bool,
) -> bool:
    """Skip a second ``wo.blocker_created`` alert for the same blocker.

    Flagging a hold skips the original audience once that hold has already
    notified them, and still lets always-notify through. The ordinary-hold
    dispatch skips anyone who already received this blocker's alert, including
    when the flag event committed first.
    """
    if not skip_prior_blocker_audience and not skip_already_notified_blocker:
        return False
    if skip_prior_blocker_audience and user_id in always_notify_ids:
        return False
    return _already_notified_blocker_created(
        db,
        company_id=company_id,
        user_id=user_id,
        related_type=related_type,
        related_id=related_id,
    )


# ---------------------------------------------------------------------------
# Shared fan-out
# ---------------------------------------------------------------------------


async def _fan_out(
    db: Session,
    *,
    entry: CatalogEntry,
    company_id: int,
    actor_user_id: Optional[int],
    candidates: Sequence[User],
    related_type: Optional[str],
    related_id: Optional[int],
    title: str,
    body: Optional[str],
    link: Optional[str],
    template: Optional[str],
    context: Optional[Dict],
    sms_identifier: Optional[str] = None,
    sms_detail: Optional[str] = None,
    always_notify_ids: Optional[set] = None,
    dedup_scope: str = "",
    skip_prior_blocker_audience: bool = False,
    skip_already_notified_blocker: bool = False,
    share_ordinary_hold_slot: bool = False,
) -> int:
    """Fan out to every recipient/channel. Adds rows + enqueues emails; does NOT commit.

    Returns the number of in-app rows created (for logging/tests)."""
    severity = entry.severity
    created = 0

    # Relative-path fence. ``link`` is String(500) with no validation and reaches the SPA
    # as ``<Link to={item.link}>``; react-router treats a value with a scheme or a leading
    # "//" as EXTERNAL and renders a plain <a href> with the SPA click handler dropped, so
    # "//evil.example/x" or "javascript:..." would become a live anchor. Not reachable
    # today (every value is a template over an integer PK) but ``dispatch_direct(link=...)``
    # is an open kwarg for future callers. Guards the Notification row and the DigestQueue
    # copy alike, which is why it sits above both.
    if link is not None and not (link.startswith("/") and not link.startswith("//")):
        logger.error("Dropping non-relative notification link %r for %s", link, entry.event_key)
        link = None

    # Preserve existing in-app/SMS audiences. Explicit email subscribers can be
    # any active company user, including the actor, regardless of role or prefs.
    selected_email_ids = email_recipient_ids(db, company_id, entry.event_key)
    always_notify_ids = set(always_notify_ids or ())
    if always_notify_ids and selected_email_ids is not None:
        selected_email_ids = set(selected_email_ids) | always_notify_ids
    recipients: Dict[int, User] = {}
    for user in candidates:
        if user is None:
            continue
        if actor_user_id is not None and user.id == actor_user_id and user.id not in always_notify_ids:
            continue
        if not getattr(user, "is_active", False) or user.company_id != company_id:
            continue
        if _skip_blocker_created_recipient(
            db,
            company_id=company_id,
            user_id=user.id,
            related_type=related_type,
            related_id=related_id,
            always_notify_ids=always_notify_ids,
            skip_prior_blocker_audience=skip_prior_blocker_audience,
            skip_already_notified_blocker=skip_already_notified_blocker,
        ):
            continue
        recipients[user.id] = user

    automatic_ids = set(recipients)
    if selected_email_ids:
        for user in (
            db.query(User)
            .filter(User.company_id == company_id, User.is_active.is_(True), User.id.in_(selected_email_ids))
            .all()
        ):
            if _skip_blocker_created_recipient(
                db,
                company_id=company_id,
                user_id=user.id,
                related_type=related_type,
                related_id=related_id,
                always_notify_ids=always_notify_ids,
                skip_prior_blocker_audience=skip_prior_blocker_audience,
                skip_already_notified_blocker=skip_already_notified_blocker,
            ):
                continue
            recipients[user.id] = user

    for user in recipients.values():
        # Deliverability is resolved ONCE per recipient, before any leg runs, because two
        # of them below depend on the answer.
        #
        # A badge-only account's address is a placeholder this system minted itself, on a
        # domain it owns and never delivers to (``user_identity.is_synthetic_email`` --
        # @users.werco.com, plus the legacy @werco.local imports). It is syntactically
        # valid and non-empty, so every truthiness check passes and the mail is handed to
        # send_email_job for a mailbox that does not exist. The empty address is the other
        # half of the same problem and is judged in the same place, not by a truthiness
        # check further down that would drop it out of the leg without a trace.
        #
        # WHY A FALSE ``sent=True`` IS WORSE THAN NO ROW AT ALL: notification_logs is the
        # record an auditor reconstructs "who was notified of NCR-1234, and when" from. A
        # row claiming sent=True for an address that could only bounce is not a small
        # inaccuracy -- it is evidence that a control operated when it did not, and it is
        # the kind of evidence that ENDS an investigation ("they were told") instead of
        # starting one. A missing row is a visible gap someone can chase; a false row is an
        # invisible untruth nobody will. Under AS9100D the false row is the worse artifact.
        # So the leg still writes its row -- the notification genuinely was raised -- but it
        # records sent=False and names the cause, which is the truth in both directions.
        email_address = (user.email or "").strip()
        undeliverable_reason = _undeliverable_email_reason(email_address)
        email_deliverable = undeliverable_reason is None

        # The mandatory-EMAIL -> IN_APP fallback (§8.9) is applied INSIDE the shared
        # resolver, not here: the settings API renders from the same function, and while
        # this branch lived in the fan-out the screen and the sender disagreed for exactly
        # the recipients the fallback exists to protect. Today one entry is affected
        # (``account.locked``, mandatory EMAIL); see channels_from_pref for the scoping.
        channels = (
            resolve_channels(db, user, entry, email_deliverable=email_deliverable)
            if user.id in automatic_ids
            else set()
        )
        if selected_email_ids is not None:
            channels.discard(CHANNEL_EMAIL)
            channels.discard(CHANNEL_DIGEST)
            if user.id in selected_email_ids:
                channels.add(CHANNEL_EMAIL)
        if entry.event_key in LABOR_AI_IN_APP_ONLY_EVENTS:
            channels.discard(CHANNEL_EMAIL)
            channels.discard(CHANNEL_DIGEST)

        if not channels:
            continue

        # Recurring re-notify suppression (§3.1): while an unread in-app row for the
        # same (event_key, entity, user) exists, suppress the push channels so a
        # standing condition (e.g. a WO late for two weeks) is ONE inbox row + the
        # digest, not 14 emails. The digest channel still accrues.
        # PR-3 FOLLOW-UP: this keys off an unread IN-APP row, so a recipient who (via the
        # PR-3 preferences UI) turns in_app OFF but keeps email ON for a recurring event
        # would never create a suppressing row and would get an email every cron cycle.
        # Unreachable in PR 1 (no preference-write endpoint yet; defaults for the only
        # recurring+email entry, wo.late, include in_app). When PR 3 lands editable prefs,
        # suppression must also consider email/SMS-only recipients (e.g. a per-(user,key,
        # entity) "last notified" marker independent of the in-app row).
        suppress_push = entry.recurring and _has_unread(
            db,
            company_id=company_id,
            user_id=user.id,
            entry=entry,
            related_type=related_type,
            related_id=related_id,
        )

        in_app_id: Optional[int] = None

        if share_ordinary_hold_slot and user.id in always_notify_ids:
            # Claim the ordinary-hold slot so a later or concurrent hold dispatch
            # cannot ping this always-notify recipient a second time. The Andon
            # send itself still uses the separate andon slot.
            for hold_channel in (CHANNEL_IN_APP, CHANNEL_EMAIL, CHANNEL_SMS, CHANNEL_DIGEST):
                await _dedup_reserve(entry.event_key, related_type, related_id, user.id, hold_channel, "")

        recipient_scope = "" if share_ordinary_hold_slot and user.id not in always_notify_ids else dedup_scope

        if CHANNEL_IN_APP in channels and not suppress_push:
            if await _dedup_reserve(
                entry.event_key, related_type, related_id, user.id, CHANNEL_IN_APP, recipient_scope
            ):
                notification = Notification(
                    company_id=company_id,
                    user_id=user.id,
                    event_key=entry.event_key,
                    severity=severity,
                    title=title,
                    body=body,
                    link=link,
                    related_type=related_type,
                    related_id=related_id,
                )
                db.add(notification)
                db.flush()  # assign id for NotificationLog linkage
                in_app_id = notification.id
                created += 1

        # NO ``user.email`` truthiness gate. It used to be here, and it silently defeated
        # the whole point of the leg for the one address shape that needs it most: a
        # literal empty string is falsy, so the recipient with NO address at all -- the
        # loudest undeliverable case there is -- fell out of the leg entirely and wrote no
        # row, which is the silence this change exists to end. Emptiness is handled where
        # every other undeliverable shape is: in ``_undeliverable_email_reason`` above, so
        # the leg's behavior matches the comment describing it.
        if CHANNEL_EMAIL in channels and not suppress_push:
            # The dedup reservation stays OUTSIDE the deliverability branch on purpose: it
            # must be taken whether or not anything is enqueued, or a retry of this same
            # fan-out would write a second log row for the same recipient/channel.
            if await _dedup_reserve(entry.event_key, related_type, related_id, user.id, CHANNEL_EMAIL, recipient_scope):
                log = NotificationLog(
                    company_id=company_id,
                    user_id=user.id,
                    event_type=entry.event_key,
                    channel=CHANNEL_EMAIL,
                    subject=title,
                    body=body,
                    sent=False,
                    error=undeliverable_reason,
                    provider_status='queued' if email_deliverable else 'failed',
                    related_type=related_type,
                    related_id=related_id,
                    notification_id=in_app_id,
                )
                db.add(log)
                db.flush()
                if email_deliverable:
                    try:
                        await _enqueue_email(
                            user=user,
                            title=title,
                            body=body,
                            link=link,
                            template=template,
                            context=context,
                            notification_log_id=log.id,
                            company_id=company_id,
                        )
                    except Exception:
                        # Preserve an honest visible failure even when Redis is down;
                        # do not roll this log back or label enqueue as SMTP acceptance.
                        log.provider_status = 'failed'
                        log.error = 'Email could not be queued. No email was sent.'
                        logger.warning('Could not enqueue notification email log %s', log.id)
                notify_background_email_failure(db, log)

        # SMS leg (§3.4). Fires only when the user opted the SMS channel ON for an
        # SMS-ELIGIBLE event, the recurring-suppression window is clear, AND a phone is
        # on file -- an SMS toggle is inert without a phone. The per-company
        # ``allow_sms_egress`` kill switch is enforced fail-closed inside sms_service,
        # so nothing leaves the boundary even if this leg enqueues.
        if CHANNEL_SMS in channels and entry.sms_eligible and not suppress_push and getattr(user, "phone", None):
            if await _dedup_reserve(entry.event_key, related_type, related_id, user.id, CHANNEL_SMS, recipient_scope):
                await _dispatch_sms(
                    db,
                    entry=entry,
                    company_id=company_id,
                    user=user,
                    related_type=related_type,
                    related_id=related_id,
                    title=title,
                    sms_identifier=sms_identifier,
                    sms_detail=sms_detail,
                    in_app_id=in_app_id,
                )

        if CHANNEL_DIGEST in channels:
            if await _dedup_reserve(
                entry.event_key, related_type, related_id, user.id, CHANNEL_DIGEST, recipient_scope
            ):
                db.add(
                    DigestQueue(
                        company_id=company_id,
                        user_id=user.id,
                        event_type=entry.event_key,
                        event_data={
                            "title": title,
                            "body": body,
                            "link": link,
                            "related_type": related_type,
                            "related_id": related_id,
                        },
                        digest_date=date.today(),
                    )
                )

    return created


async def _dispatch_sms(
    db: Session,
    *,
    entry: CatalogEntry,
    company_id: int,
    user: User,
    related_type: Optional[str],
    related_id: Optional[int],
    title: Optional[str],
    sms_identifier: Optional[str],
    sms_detail: Optional[str] = None,
    in_app_id: Optional[int],
) -> None:
    """Storm-check, log, and enqueue one notification SMS.

    The body is built ONLY by ``sms_content.build_sms_body``, from the catalog label, a
    sanitized record identifier, and at most one closed-vocabulary classifier — never from
    the caller-composed ``title``/``body``, which is written freely and may carry names and
    other detail that must not land on a locked phone screen (§3.4 / §11.1). ``title`` is
    stored on the ``NotificationLog`` row below for the in-app/admin delivery view; it is
    not an input to the body.

    The classifier reaches here already field-allowlisted (``_SMS_DETAIL_KEYS``) and is
    vetted again by ``safe_detail`` inside the builder; an unsafe value is dropped and the
    body degrades rather than raising.

    A ``NotificationLog`` row is created here (``company_id`` stamped from the EVENT,
    never from the recipient) and its id handed to the job, which updates that same row
    with the Twilio SID + status. One row per delivery, retries included.

    Storm control runs before the enqueue: over-cap messages are recorded as suppressed
    (visible in the delivery log rather than silently vanishing) and the first overflow
    schedules the deferred collapse message.
    """
    body = build_sms_body(label=entry.label, identifier=sms_identifier, detail=sms_detail)
    decision = await reserve_sms_quota(user.id)

    log = NotificationLog(
        company_id=company_id,
        user_id=user.id,
        event_type=entry.event_key,
        channel=CHANNEL_SMS,
        subject=title,
        body=body,
        sent=False,
        related_type=related_type,
        related_id=related_id,
        notification_id=in_app_id,
    )
    db.add(log)

    if not decision.send:
        log.error = f"suppressed: per-user SMS cap ({SMS_HOURLY_CAP_PER_USER}/hour) reached"
        if decision.arm_collapse:
            await enqueue_job(
                "send_sms_overflow_job",
                company_id=company_id,
                user_id=user.id,
                _defer_by=timedelta(seconds=SMS_COLLAPSE_DELAY_SECONDS),
            )
        return

    db.flush()  # assign the log id so the job can settle THIS row
    await enqueue_job(
        "send_sms_job",
        company_id=company_id,
        user_id=user.id,
        body=body,
        notification_log_id=log.id,
        event_type=entry.event_key,
        # Small defer so the row above is COMMITTED before a (possibly different)
        # worker looks it up. Without it a fast pickup would miss the uncommitted row
        # and insert a second one. Delivery-irrelevant at this scale; the job is
        # correct either way, this just keeps one attempt = one log row.
        _defer_by=timedelta(seconds=_SMS_ENQUEUE_DEFER_SECONDS),
    )


async def _enqueue_email(
    *,
    user: User,
    title: str,
    body: Optional[str],
    link: Optional[str],
    template: Optional[str],
    context: Optional[Dict],
    notification_log_id: Optional[int] = None,
    company_id: Optional[int] = None,
) -> None:
    email_context = dict(context or {})
    email_context.setdefault("base_url", settings.FRONTEND_BASE_URL)
    email_context.setdefault("year", datetime.utcnow().year)
    email_context.setdefault("title", title)
    email_context.setdefault("body", body)
    # Only compose the "Open in Werco" button when we can make it ABSOLUTE. With an empty
    # FRONTEND_BASE_URL this used to emit <a href="/quality?tab=ncr"> inside an email — a
    # relative href no mail client can resolve. base.html already guards the footer the
    # same way; this makes the button match (and makes the docs' claim true).
    if link and settings.FRONTEND_BASE_URL:
        email_context.setdefault("notification_link", f"{settings.FRONTEND_BASE_URL}{link}")
    await enqueue_job(
        "send_email_job",
        to=user.email,
        subject=title,
        body=None,
        template=template or "notification",
        context=email_context,
        notification_log_id=notification_log_id,
        company_id=company_id,
        user_id=user.id,
        _defer_by=timedelta(seconds=5),
    )


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


async def dispatch_for_event(db: Session, event) -> int:
    """Outbox path: fan out notifications for one committed OperationalEvent.

    Resolves the catalog entry from ``event.event_type``, applies the transition gate,
    then fans out tenant-scoped to ``event.company_id`` with the actor excluded. Does NOT
    commit — the caller (dispatch_notification_job) commits the rows + the notified_at
    marker atomically."""
    entry = entry_for_event_type(event.event_type)
    if entry is None:
        return 0
    if not should_fire(entry, event):
        return 0

    title, body = _content_for_event(entry, event)
    link = _link_for_event(event)
    related_type = event.entity_type
    related_id = event.entity_id
    candidates = _recipients_for_entry(db, entry, event, event.company_id)
    receipt_context = _receipt_email_context(event)
    from app.services.andon_always_notify import always_notify_user_ids, event_needs_always_notify

    always_ids = (
        always_notify_user_ids(db, event.company_id)
        if event_needs_always_notify(entry.event_key, event.event_payload)
        else set()
    )

    return await _fan_out(
        db,
        entry=entry,
        company_id=event.company_id,
        actor_user_id=event.user_id,
        candidates=candidates,
        related_type=related_type,
        related_id=related_id,
        title=title,
        body=body,
        link=link,
        template="receipt_received" if receipt_context else None,
        context={"title": title, "body": body, **(receipt_context or {})},
        # The record number only -- the SMS body is built from this + the catalog
        # label, never from the payload at large (§3.4).
        sms_identifier=_payload_identifier(event.event_payload or {}),
        sms_detail=_payload_sms_detail(event.event_payload or {}),
        always_notify_ids=always_ids,
        dedup_scope="andon" if event_needs_always_notify(entry.event_key, event.event_payload) else "",
        skip_prior_blocker_audience=bool((event.event_payload or {}).get("upgraded_from_hold")),
        skip_already_notified_blocker=(
            event.event_type == "work_order_blocker_created"
            and event.entity_type == "work_order_blocker"
            and not bool((event.event_payload or {}).get("andon"))
        ),
        share_ordinary_hold_slot=bool((event.event_payload or {}).get("upgraded_from_hold")),
    )


async def dispatch_direct(
    db: Session,
    *,
    event_key: str,
    company_id: int,
    recipients: Sequence[User],
    related_type: Optional[str] = None,
    related_id: Optional[int] = None,
    title: str,
    body: Optional[str] = None,
    link: Optional[str] = None,
    actor_user_id: Optional[int] = None,
    template: Optional[str] = None,
    context: Optional[Dict] = None,
    sms_identifier: Optional[str] = None,
    sms_detail: Optional[str] = None,
    commit: bool = True,
) -> int:
    """Direct path: fan out to an already-resolved recipient set (crons / MRP / scheduling).

    Callers resolve their entities + recipients in worker context and pass them in. Commits
    its own writes unless ``commit=False``.

    ``sms_identifier`` is the record number to put in an SMS body (e.g. ``"WO-1042"``).
    Direct callers compose ``title``/``body`` freely, and that free text must never land on
    a locked phone screen — so an SMS-eligible direct dispatch that omits this simply sends
    the catalog label with no identifier rather than borrowing the title (§3.4). No
    currently-wired direct caller targets an SMS-eligible event.

    ``sms_detail`` mirrors the outbox path's closed-vocabulary classifier and is subject to
    the same two fences: the caller must source it from an enum-valued field, and
    ``sms_content.safe_detail`` vets the value again before it can reach a body."""
    entry = get_entry(event_key)
    if entry is None:  # pragma: no cover - programming error
        logger.error("dispatch_direct called with uncataloged event_key %r", event_key)
        return 0

    created = await _fan_out(
        db,
        entry=entry,
        company_id=company_id,
        actor_user_id=actor_user_id,
        candidates=recipients,
        related_type=related_type,
        related_id=related_id,
        title=title,
        body=body,
        link=link,
        template=template,
        context=context,
        sms_identifier=sms_identifier,
        sms_detail=sms_detail,
    )
    if commit:
        db.commit()
    return created
