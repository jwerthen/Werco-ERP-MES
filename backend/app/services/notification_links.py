"""The single source of truth for every SPA route the backend may put in a notification.

A notification's ``link`` is a RELATIVE path handed to the React SPA. It is rendered two
ways: in-app as a ``<Link to={...}>`` in the bell popover / inbox, and in email as
``FRONTEND_BASE_URL + link`` in the "Open in Werco" button. If the path does not match a
route declared in ``frontend/src/App.tsx``, the SPA falls through to its catch-all
``NotFound`` — which is mounted with NO ``Layout`` and NO ``PrivateRoute``, so the sidebar,
the top bar and the notification bell itself all disappear. To the user that does not read
as "bad link", it reads as "the app broke". That is why this module exists.

Three rules, enforced by ``backend/tests/test_notification_link_routes.py``:

1. **A link value comes from a template in this module, never an inline f-string at a call
   site.** The guard test greps ``backend/app/**`` for ``link=f"/..."`` and
   ``"link_path": f"/..."`` and fails on a hit. That is what makes the route-resolution
   test TOTAL rather than a sample of whatever someone remembered to register.
2. **The destination page must be able to HONOUR the link.** A record-bearing link (one
   carrying an id) requires the landing page to resolve that id — ideally by a by-id fetch.
   A page that filters an already-loaded, windowed array can silently miss, which is worse
   than a 404 because it looks like success. If the page cannot resolve by id, either fix
   the page or emit a link with no record id in it.
3. **When there is no honest destination, emit ``None``.** A non-navigating notification
   row is correct; a link into a page that cannot honour it is not.
4. **The RECIPIENTS must be able to reach the route.** A catalog entry's audience is its
   ``roles`` ∪ ``departments``, and a department is role-agnostic — so a Quality-role user
   can receive a Purchasing-department event. ``App.tsx``'s ``routeAccessRequirements``
   then bounces them to ``/unauthorized``, which — like ``NotFound`` — renders with no
   ``Layout``: another chrome-less dead end, just a different one. Before adding a link,
   cross-check the entry's audience in ``notification_catalog.py`` against the route's
   permission in ``App.tsx`` and the role's grants in ``frontend/src/utils/permissions.ts``.
   This is why ``inspection.failed`` (roles QUALITY, MANAGER) deliberately carries NO link:
   the QUALITY role has no ``purchasing:view``, so ``/purchasing/{id}`` would send half its
   audience to Access Denied — strictly worse than the non-navigating row it has today.

   KNOWN LIMITATION, not solved here: ``link`` is computed per EVENT while access is per
   RECIPIENT, so a mixed-audience entry cannot satisfy everyone. ``receipt.created``,
   ``receipt.voided``, ``receipt.corrected``, ``receipt.inspection_cleared``, ``po.sent``,
   ``quote.expiring`` and ``calibration.due`` all have audiences that include roles lacking the destination's
   permission; those users get Access Denied where they previously got a 404. Both are dead
   ends, so this change is lateral for them and a genuine fix for everyone else. Making it
   right means a per-recipient link, which needs a backend mirror of the frontend
   permission map — a second source of truth, and a separate decision.

A purchase order has a genuine by-id route, ``/purchasing/{po_id}``
(``pages/PurchaseOrderDetailPage.tsx``), which fetches the PO and puts received lines
on the page. Older rows still carry ``/purchasing?po={id}``; ``Purchasing.tsx``
redirects that query onto the detail route. Other records still land on a list page
plus a param that page already reads.

``LEGACY_LINK_SHAPES`` records the shapes written to ``notifications.link`` — and mailed as
ABSOLUTE urls — before this module existed. Those emails are in mailboxes forever, and
``frontend/vercel.json`` rewrites every path to ``index.html``, so a cold click from a mail
client is resolved client-side by React Router. ``App.tsx`` therefore keeps a permanent
route for each shape (a redirect, or the live purchase-order detail page for
``/purchasing/{id}``); the guard test asserts they still resolve.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Emittable link templates. Every one of these MUST resolve against App.tsx.
# ---------------------------------------------------------------------------

HANK_TASK = "/?hank_task={task_id}"
HANK_HANDOFF = "/?hank_work=handoff&hank_id={handoff_id}"
WORK_ORDER_DETAIL = "/work-orders/{work_order_id}"
PART_DETAIL = "/parts/{part_id}"
# One part change-log entry, opened BY ID: ``PartDetail.tsx`` reads ``?entry=`` from any tab and
# fetches the entry itself (``GET /part-change-log/{id}``), so rule 2 holds; ``/parts`` needs
# ``parts:view``, which every role holds, so rule 4 holds for every change-log audience.
PART_CHANGE_ENTRY = "/parts/{part_id}?tab=changes&entry={entry_id}"
PURCHASE_ORDER = "/purchasing/{po_id}"
QUOTE = "/quotes?id={quote_id}"
QUALITY_FAI_DETAIL = "/quality?tab=fai&fai={fai_id}"
QUALITY_NCR_LIST = "/quality?tab=ncr"
QUALITY_CAR_LIST = "/quality?tab=car"
# Deliberately UNFILTERED, and this is load-bearing. `?filter=due` looks more helpful and is
# provably empty: the calibration cron selects in-service gauges by DATE whatever their stored
# status (jobs/notification_jobs.py), while `GET /calibration/equipment?status=due` filters on the
# PERSISTED status column BEFORE `update_equipment_status` recomputes it
# (api/endpoints/calibration.py) — so the very rows that trigger a notification are the rows
# that filter excludes. The unfiltered list orders by `next_calibration_date` ascending (due
# item first) AND repairs the stale status for every row it returns. See rule 2 above: a
# filtered landing that silently shows nothing is worse than the 404 it replaced.
CALIBRATION_LIST = "/calibration"
# Record-less: the Maintenance page's Schedules / Work Orders tab (``Maintenance.tsx`` follows ``?tab=``,
# also when the page is already open). The Schedules list is ordered by next due date; the Work Orders
# list shows the due work order among the open ones (it is ordered by scheduled date). Reachable by every role
# (``/maintenance`` requires ``work_orders:view``, which all roles hold), so rule 4 holds for the
# Maintenance department and the Admins ``maintenance.due`` / ``maintenance.overdue`` reach.
MAINTENANCE_SCHEDULES = "/maintenance?tab=schedules"
MAINTENANCE_WORK_ORDERS = "/maintenance?tab=work_orders"
DOWNTIME_LIST = "/downtime"
# Record-less: the Work Orders list with its "Late" scope (``WorkOrders.tsx`` reads ``?scope=late``),
# where the daily late-jobs summary (``wo.late``) lands. ``scope=late`` is the summary's own predicate
# (``work_order_browse_service.late_work_order_clause``) and ``cots=1`` keeps the list from hiding
# purchased/hardware jobs the summary counted. Its Supervisor and Manager audience holds
# ``work_orders:view``.
WORK_ORDERS_LATE = "/work-orders?scope=late&cots=1"
INVENTORY_LIST = "/inventory"
# Record-less: the Warehouse page's Inventory tab with the low-stock filter on (``Inventory.tsx``
# reads ``?filter=low_stock``); the same list ``GET /inventory/low-stock`` serves and the
# ``stock.low`` alert counts. The operations inbox's low-stock items land here too.
INVENTORY_LOW_STOCK = "/warehouse?tab=inventory&filter=low_stock"
MRP_LIST = "/mrp"
SCHEDULING_LIST = "/scheduling"
# Record-less: a dispatch notice names a work center, and the operations page shows that
# machine's queue in dispatch order. Reachable by every role (``/shop-floor`` requires
# ``work_orders:view``, which all roles hold), so rule 4 holds for the clocked-in operators
# ``dispatch.changed`` reaches.
SHOP_FLOOR_OPERATIONS = "/shop-floor/operations"
VISITOR_LOG = "/visitor-log"
# Record-less: the Users admin page, where an Admin sees a floor-PIN lock and unlocks it
# (``floor_pin.lockout`` is delivered to Admins only, who all reach ``/users``).
USERS_ADMIN = "/users"
# Record-less: Labor Review's "Needs you" view (``LaborReview.tsx`` reads ``?view=`` and
# ``?status=``), where Labor AI's alerts land -- the open-clock digest on the still-open clocks,
# the daily summary and the paused alert on everything waiting for a person. ``/labor-review``
# requires ``quality:inspect``, which every role these entries reach (Admin, Manager,
# Supervisor) holds, so rule 4 holds. Deliberately not Admin -> Labor AI: a Manager receives
# ``labor_ai.paused`` and lacks ``admin:settings``.
LABOR_REVIEW_NEEDS_YOU = "/labor-review?view=needs_you"
LABOR_REVIEW_OPEN = "/labor-review?view=needs_you&status=open"

ALL_LINK_TEMPLATES: tuple[str, ...] = (
    HANK_HANDOFF,
    HANK_TASK,
    WORK_ORDER_DETAIL,
    PART_DETAIL,
    PART_CHANGE_ENTRY,
    PURCHASE_ORDER,
    QUOTE,
    QUALITY_FAI_DETAIL,
    QUALITY_NCR_LIST,
    QUALITY_CAR_LIST,
    CALIBRATION_LIST,
    MAINTENANCE_SCHEDULES,
    MAINTENANCE_WORK_ORDERS,
    DOWNTIME_LIST,
    WORK_ORDERS_LATE,
    INVENTORY_LIST,
    INVENTORY_LOW_STOCK,
    MRP_LIST,
    SCHEDULING_LIST,
    SHOP_FLOOR_OPERATIONS,
    VISITOR_LOG,
    USERS_ADMIN,
    LABOR_REVIEW_NEEDS_YOU,
    LABOR_REVIEW_OPEN,
)

# Shapes written to notifications.link (and DigestQueue.event_data["link"], and mailed as
# absolute URLs) BEFORE this fix. App.tsx must keep a redirect route for each one FOREVER —
# a delivered email cannot be migrated. The guard test enforces their continued existence,
# so deleting one from App.tsx turns a backend test red.
LEGACY_LINK_SHAPES: tuple[str, ...] = (
    "/purchasing/{id}",
    "/quality/ncr/{id}",
    "/quality/fai/{id}",
    # auto_evidence_service.py emits this shape as a module_link; the same redirect covers it.
    "/quality/car/{id}",
    "/shipping/{id}",
    "/calibration/{id}",
    "/quotes/{id}",
)


# ---------------------------------------------------------------------------
# Builders for the record-bearing templates
# ---------------------------------------------------------------------------


def work_order_detail(work_order_id: int) -> str:
    """Deep link to the work-order detail page (a genuine by-id route)."""
    return WORK_ORDER_DETAIL.format(work_order_id=work_order_id)


def part_detail(part_id: int) -> str:
    """Deep link to the part detail page (a genuine by-id route)."""
    return PART_DETAIL.format(part_id=part_id)


def part_change_entry(part_id: int, entry_id: int) -> str:
    """Deep link to one change-log entry on its part (the Change Log tab, entry open)."""
    return PART_CHANGE_ENTRY.format(part_id=part_id, entry_id=entry_id)


def purchase_order(po_id: int) -> str:
    """Deep link to the purchase-order detail page (a genuine by-id route)."""
    return PURCHASE_ORDER.format(po_id=po_id)


def quote(quote_id: int) -> str:
    """Land on Quotes with the quote selected (``?id=``, with a by-id fetch fallback)."""
    return QUOTE.format(quote_id=quote_id)


def quality_fai_detail(fai_id: int) -> str:
    """Land on the Quality FAI tab with the report open. ``openFaiDetail`` does a real
    ``GET /quality/fai/{id}``, so this record-bearing link can always be honoured."""
    return QUALITY_FAI_DETAIL.format(fai_id=fai_id)


def hank_task(task_id: int) -> str:
    return HANK_TASK.format(task_id=task_id)


def hank_handoff(handoff_id: int) -> str:
    return HANK_HANDOFF.format(handoff_id=handoff_id)
