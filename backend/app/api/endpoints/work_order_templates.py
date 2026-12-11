"""``/api/v1/work-order-templates`` — a named catalog of jobs the shop re-runs.

WHAT THIS ROUTER IS
-------------------
Seven thin verbs over ``services/work_order_template_service``. The one that matters is
``POST /{id}/use``, and what it does is call
``work_order_duplicate_service.build_work_order_from_plan`` on the plan the template
STORED when it was saved — the build half of the SAME copy engine ``POST
/work-orders/{id}/duplicate`` uses. So the result is a new work order in ``DRAFT`` with
``PENDING`` operations, exactly as if a planner had duplicated the job as it stood when
the template was saved. ``POST /{id}/refresh`` re-captures that plan from a live work
order (owner decision 2026-11-30: a template holds its own copy of the plan, so editing
the source job no longer changes what it produces).

It can do that ``count`` times in one call, producing that many SEPARATE drafts each
with its own number and its own ``unit_number`` — the weld-assembly shape, one unit per
work order. The batch is ONE unit of work: the use verb holds exactly ONE
``with atomic_transaction(db):``, and it wraps the LOOP rather than each copy, because
``atomic_transaction`` is not re-entrant and a batch that half-succeeded would leave a
planner reconciling a form against a work-order list.

THE TWO PROPERTIES WORTH READING BEFORE CHANGING ANYTHING HERE
--------------------------------------------------------------
**1. A template adds a name, not authority.** The role gate on every verb is the
duplicate endpoint's own trio (ADMIN / MANAGER / SUPERVISOR). Every refusal the copy
engine raises reaches the caller untouched: a retired produced part (409), a
process-sheet family with no released revision (409, structured
``code: PROCESS_SHEET_UNAVAILABLE``), an ``IntegrityError`` on generated data (409).
None of them is caught and softened here, because a template that could route around a
gate a planner would have hit by hand is a one-click hole in the create path.

**2. The result is a DRAFT, and that is the whole point of the feature.** Import Nest
Package force-sets ``RELEASED`` (``work_orders.py`` — three separate sites), so a
freshly imported nest job is on the dispatch board before anyone has reviewed it. This
router is the draft door. ``_copy_header`` hard-codes ``DRAFT`` and
``work_order_template_service._assert_landed_as_draft`` re-checks it inside the
transaction, so a regression that ever made the copy land RELEASED rolls back instead
of shipping unreviewed work to the floor.

Note what that guarantee actually rests on. The dispatch query
(``dispatch_service.queued_operations_query``) filters on OPERATION status
(``READY`` / ``IN_PROGRESS``) and on the work order not being terminal — it does NOT
exclude ``DRAFT`` work orders. A template's output is invisible on ``/dispatch`` and in
the kiosk because its operations are born ``PENDING`` and nothing promotes a DRAFT work
order, not because the board filters DRAFT out. Do not restate it the other way in a
doc or a test.

WHAT THIS ROUTER DOES NOT DO
----------------------------
It never touches the source work order. Saving and refreshing a template read it (to
capture its plan); using a template does not read it at all. Its status, quantities,
ties and dispatch position come through unchanged — which is the acceptance criterion
for the feature, not an implementation detail.

The two catalog GETs may WRITE, once per legacy row: a template saved before migration
136 has no stored plan, and the first read by a person captures and stores it
(``ensure_plan_snapshot``, required audit row) — see :func:`_backfill_plans_on_read`.
"""

import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.api.audit_guard import required_audit
from app.api.deps import get_audit_service, get_current_company_id, get_db, require_role
from app.api.endpoints.laser_nests import (
    commit_replacement,
    discard_unpublished_bytes,
    nest_replace_storage,
    parse_replace_values,
    read_replacement_pdf,
    refuse_api_token_nest_replace,
)
from app.core.credentials import is_narrowed_api_token
from app.core.realtime import safe_broadcast
from app.core.time_utils import ensure_utc
from app.core.websocket import broadcast_dashboard_update
from app.db.database import atomic_transaction
from app.models.laser_nest import LaserNest
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderOperation
from app.models.work_order_template import WorkOrderTemplate
from app.schemas.laser_nest_revision import (
    LaserNestRevisionResponse,
    TemplateNestListResponse,
    TemplateNestReplaceResponse,
    TemplateNestResponse,
)
from app.schemas.work_order import WorkOrderResponse
from app.schemas.work_order_template import (
    WorkOrderTemplateCreate,
    WorkOrderTemplateListResponse,
    WorkOrderTemplatePlan,
    WorkOrderTemplateRefreshRequest,
    WorkOrderTemplateResponse,
    WorkOrderTemplateUpdate,
    WorkOrderTemplateUseRequest,
    WorkOrderTemplateUseResponse,
)
from app.services import laser_nest_revision_service as nest_revisions_service
from app.services import work_order_template_service as templates
from app.services.audit_service import AuditService, AuditWriteError

logger = logging.getLogger(__name__)

router = APIRouter()

# The same trio ``POST /work-orders/{id}/duplicate`` and ``POST /work-orders`` require.
# A template must not admit anyone the create path would not, and the frontend gates
# every control on ``work_orders:edit``, which maps to exactly this set — so a hidden
# button and a refused call agree.
TEMPLATE_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR]


def _serialize(template: WorkOrderTemplate, plan: templates.TemplatePlanSummary) -> WorkOrderTemplateResponse:
    """One template + the summary of its STORED plan, as the response schema.

    The counts are computed from the plan the template stored, net of the skips the
    build will apply against today's master data, so the planner is shown what they
    will actually get. See ``TemplatePlanSummary``.
    """
    return WorkOrderTemplateResponse(
        id=template.id,
        name=template.name,
        notes=template.notes,
        source_work_order_id=template.source_work_order_id,
        default_quantity=template.default_quantity,
        created_at=template.created_at,
        updated_at=template.updated_at,
        created_by=template.created_by,
        plan=WorkOrderTemplatePlan(
            available=plan.available,
            unavailable_reason=plan.unavailable_reason,
            source_work_order_deleted=plan.source_work_order_deleted,
            source_work_order_number=plan.source_work_order_number,
            source_status=plan.source_status,
            work_order_type=plan.work_order_type,
            sequential_operations=plan.sequential_operations,
            priority=plan.priority,
            operation_count=plan.operation_count,
            nest_count=plan.nest_count,
            planned_runs_total=plan.planned_runs_total,
            open_material_tie_count=plan.open_material_tie_count,
            work_centers=list(plan.work_centers),
            source_quantity_ordered=plan.source_quantity_ordered,
            plan_captured_at=plan.plan_captured_at,
            plan_snapshot_version=plan.plan_snapshot_version,
            plan_stored=plan.plan_stored,
        ),
    )


def _backfill_plans_on_read(
    db: Session,
    rows: list[WorkOrderTemplate],
    *,
    company_id: int,
    viewer: User,
    audit: AuditService,
) -> None:
    """Capture and store the plan of every pre-136 template on this page. Once per row.

    The lazy backfill (``templates.ensure_plan_snapshot``) runs on a catalog READ so a
    legacy template freezes the first time a person looks at it, not only when it is next
    used — otherwise a template nobody runs for months would keep following its source
    for months. It is a no-op (no query, no write) once every row on the page is stored.

    Fenced like reconcile-on-read: a READ-ONLY or AI-external API token never writes on a
    GET (``credentials.is_narrowed_api_token``) — it is served the in-memory capture the
    summary computes instead, which is exactly what the backfill will store.

    Best-effort for the READ, fail-closed for the RECORD: the captures and their required
    audit rows commit together or not at all. If anything fails, the whole backfill rolls
    back, the read is still served (from in-memory captures), and the next read retries.
    A GET must not 500 because a one-time migration step could not run.
    """
    pending = [template for template in rows if template.plan_snapshot is None]
    if not pending or is_narrowed_api_token(viewer):
        return
    try:
        with atomic_transaction(db):
            for template in pending:
                templates.ensure_plan_snapshot(db, template=template, company_id=company_id, audit=audit)
    except (AuditWriteError, SQLAlchemyError, ValidationError) as exc:
        # ``ValidationError``: a capture that does not validate as a snapshot must not 500
        # the catalog; the summary below reports the row instead.
        logger.warning("Work order template plan backfill on read failed (company %s): %s", company_id, exc)
        # atomic_transaction already rolled back; the rows are expired and re-read below.


def _live_source_or_404(db: Session, work_order_id: int, company_id: int) -> WorkOrder:
    """Resolve the work order a template is being saved FROM, or 404.

    Keeps invariant 3's tombstone filter — via
    ``resolve_catalogable_work_order``, deliberately NOT the read-through
    ``resolve_source_work_order`` an existing template uses. Saving a template is
    SELECTION: a deleted job is not one the shop should be able to catalogue. That an
    already-saved template keeps working over the same tombstone is the asymmetry the
    owner asked for, not an inconsistency; see the service module docstring.

    404 and never 403 for a cross-tenant id, so the response cannot confirm that it
    exists elsewhere.
    """
    source = templates.resolve_catalogable_work_order(db, work_order_id, company_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Work order not found")
    return source


@router.get(
    "",
    response_model=WorkOrderTemplateListResponse,
    summary="List the saved work order templates",
)
def list_work_order_templates(
    search: str = Query("", description="Case-insensitive substring match on name and notes."),
    current_user: User = Depends(require_role(TEMPLATE_ROLES)),
    db: Session = Depends(get_db),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """The catalog, each entry carrying a summary of the plan it stores — what using it would produce.

    Each template holds its OWN copy of the plan, captured when it was saved or last
    refreshed (``plan.plan_captured_at``); editing or deleting the job it came from
    changes nothing it produces. ``plan.source_work_order_deleted`` discloses that the
    source job has been soft-deleted — the template still works exactly as before.

    A template saved before plans were stored has its plan captured from its source the
    first time a person reads it (this call may write that one-time capture, with an
    audit row); ``plan.plan_stored`` is false until it has.

    ``plan.available = false`` means there is no plan to build from, with
    ``plan.unavailable_reason`` naming the cause. Such a template is still listed: one
    that silently vanishes tells the planner nothing.

    Unpaged — see ``WorkOrderTemplateListResponse``.
    """
    query = templates.live_templates_query(db, company_id)
    needle = (search or "").strip()
    if needle:
        pattern = f"%{needle}%"
        query = query.filter(WorkOrderTemplate.name.ilike(pattern) | WorkOrderTemplate.notes.ilike(pattern))
    rows = query.order_by(WorkOrderTemplate.name, WorkOrderTemplate.id).all()
    _backfill_plans_on_read(db, rows, company_id=company_id, viewer=current_user, audit=audit)

    # ONE batched summary read for the whole page, not one per row — the PERF-4 N+1
    # shape this repo has fixed elsewhere.
    summaries = templates.plan_summaries_for(db, rows, company_id)
    return WorkOrderTemplateListResponse(
        templates=[
            _serialize(template, summaries.get(template.id, templates.TemplatePlanSummary())) for template in rows
        ],
        total=len(rows),
    )


@router.get(
    "/{template_id}",
    response_model=WorkOrderTemplateResponse,
    summary="Read one work order template",
)
def get_work_order_template(
    template_id: int,
    current_user: User = Depends(require_role(TEMPLATE_ROLES)),
    db: Session = Depends(get_db),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """One template plus the summary of its stored plan. **404** when it is not live in this company.

    Like the list, the first read by a person of a template saved before plans were
    stored captures its plan (one-time, audited).
    """
    template = templates._live_template_or_404(db, template_id, company_id)
    _backfill_plans_on_read(db, [template], company_id=company_id, viewer=current_user, audit=audit)
    return _serialize(template, templates.summary_for_one(db, template, company_id))


@router.post(
    "",
    response_model=WorkOrderTemplateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Save a work order's plan as a named template",
)
def create_work_order_template(
    payload: WorkOrderTemplateCreate,
    current_user: User = Depends(require_role(TEMPLATE_ROLES)),
    db: Session = Depends(get_db),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Save a work order's plan under a name. **The source work order is not modified.**

    The plan (header, operations and instructions, live laser nests, open material ties)
    is CAPTURED NOW and stored on the template, so later edits to the job never change
    what the template produces; ``POST /{id}/refresh`` takes a newer version on purpose.
    Master data is not frozen: a job whose part is currently retired, or whose
    process-sheet family has no released revision, can still be catalogued, and the
    refusal lands at use time — against the live part and sheets — where the planner can
    see and act on the cause.

    **404** when the source work order is not live in the active company.
    **409** when another LIVE template in this company already holds the name
    (compared case-insensitively — two templates differing only in case are
    indistinguishable in a picker, and the picker is the whole feature). Deleting a
    template frees its name immediately.
    """
    source = _live_source_or_404(db, payload.source_work_order_id, company_id)

    try:
        with atomic_transaction(db):
            template = templates.create_template(
                db,
                source=source,
                name=payload.name,
                notes=payload.notes,
                default_quantity=float(payload.default_quantity) if payload.default_quantity is not None else None,
                company_id=company_id,
                user_id=current_user.id,
                audit=audit,
            )
            template_id = template.id
    except IntegrityError as exc:
        # The partial unique index is the backstop behind the service's own probe: two
        # concurrent saves of the same name both pass the probe and one loses here.
        # Nothing was committed. The message names the ONE cause this can have, and
        # does not say "retry" — a retry with the same name fails identically.
        logger.warning("Work order template create hit a constraint (company %s): %s", company_id, exc)
        raise HTTPException(
            status_code=409,
            detail="A work order template with that name already exists. Pick a different name.",
        ) from exc

    template = templates._live_template_or_404(db, template_id, company_id)
    return _serialize(template, templates.summary_for_one(db, template, company_id))


@router.put(
    "/{template_id}",
    response_model=WorkOrderTemplateResponse,
    summary="Rename a template, or edit its note / default quantity",
)
def update_work_order_template(
    template_id: int,
    payload: WorkOrderTemplateUpdate,
    current_user: User = Depends(require_role(TEMPLATE_ROLES)),
    db: Session = Depends(get_db),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Edit the label, not the plan.

    ``notes`` and ``default_quantity`` are nullable and ``null`` is MEANINGFUL —
    "clear it". ``model_fields_set`` is what keeps an omitted key distinguishable from
    an explicit ``null``, so a planner can undo a typo instead of being stuck with it.

    ``source_work_order_id`` is not editable — see ``WorkOrderTemplateUpdate``.

    **404** when the template is not live in this company. **409** on a name another
    live template holds.
    """
    template = templates._live_template_or_404(db, template_id, company_id)
    provided = payload.model_fields_set

    try:
        with atomic_transaction(db):
            templates.update_template(
                db,
                template=template,
                name=payload.name,
                notes=payload.notes,
                default_quantity=(float(payload.default_quantity) if payload.default_quantity is not None else None),
                notes_provided="notes" in provided,
                default_quantity_provided="default_quantity" in provided,
                company_id=company_id,
                audit=audit,
            )
    except IntegrityError as exc:
        logger.warning("Work order template update hit a constraint (template %s): %s", template_id, exc)
        raise HTTPException(
            status_code=409,
            detail="A work order template with that name already exists. Pick a different name.",
        ) from exc

    template = templates._live_template_or_404(db, template_id, company_id)
    return _serialize(template, templates.summary_for_one(db, template, company_id))


@router.delete(
    "/{template_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete a work order template",
)
def delete_work_order_template(
    template_id: int,
    current_user: User = Depends(require_role(TEMPLATE_ROLES)),
    db: Session = Depends(get_db),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Soft delete (invariant 3). Removes a name from a picker and nothing else.

    The work orders this template created are ordinary work orders and are untouched,
    and so is the source work order it pointed at.

    The name is released for reuse immediately — the unique index is partial
    (``WHERE NOT is_deleted``). There is no restore verb. The template holds a stored
    plan captured at save or last refresh, so pressing "Save as template" on the same
    work order again re-captures that work order's CURRENT plan, which may differ if the
    job was edited since. If the source work order has been deleted, the stored plan
    cannot be re-saved at all. Delete only a template you no longer want.

    **404** on a second delete, which is what makes the tombstone filter observable.
    """
    template = templates._live_template_or_404(db, template_id, company_id)
    name = template.name

    with atomic_transaction(db):
        templates.delete_template(db, template=template, user_id=current_user.id, audit=audit)

    return {"message": f"Work order template '{name}' deleted", "id": template_id}


@router.post(
    "/{template_id}/use",
    response_model=WorkOrderTemplateUseResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create one or more DRAFT work orders from a template",
)
def use_work_order_template(
    template_id: int,
    payload: WorkOrderTemplateUseRequest,
    current_user: User = Depends(require_role(TEMPLATE_ROLES)),
    db: Session = Depends(get_db),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Run the saved plan again: a new work order number, a new due date, **DRAFT**.

    The work order is built from the plan the template STORED when it was saved (or
    last refreshed) by the same build step ``POST /work-orders/{id}/duplicate`` uses, so
    everything that verb decides holds here byte-for-byte: the header plan, operations
    and their instructions, the captured laser nests (CNC number, planned runs,
    material/thickness/sheet, the SHARED drawing reference), the captured OPEN material
    ties with their lot pins cleared, and process-sheet steps snapshotted from each
    family's currently-released revision. Edits to the source job made after the save do
    NOT carry — refresh the template to take them. What the last run actually did stays
    with the source: quantities, actual hours, clocks, lot/serial,
    ``parent_work_order_id``, ``must_ship_by``, dispatch rank. Parts, materials and
    process sheets are checked LIVE at use time.

    **``count`` creates that many SEPARATE work orders** (1-20), each with its own
    number, each a full copy of the plan at the SAME ``quantity_ordered`` — not one work
    order at a multiplied quantity. ``unit_numbers`` gives each of them its own build
    identity, one entry per work order in creation order, blanks allowed. The unit
    number is the ONE field this path supplies that the copy engine deliberately does
    not carry from the source (a duplicate is the next unit, not the same one), so it is
    an input here rather than an inheritance.

    **Nothing reaches the floor.** Every created work order is DRAFT and its operations
    are PENDING, so it contributes zero rows to ``/dispatch`` and to the kiosk queue
    until somebody releases it — which is the difference between this door and Import
    Nest Package, and the reason the feature exists.

    The response is a strict SUPERSET of the ``POST /work-orders/{id}/duplicate``
    envelope: ``work_order`` (the FIRST created draft) and the two skip lists as before,
    plus ``work_orders`` and ``created_count``. ``work_orders[0]`` is ``work_order``.
    Both skip lists are the deduplicated union across the batch — every copy builds the
    same stored plan, so an omission is reported once, not once per copy. They are normally
    empty; when they are not, the drafts are valid but MISSING something the source had,
    and the planner has to be told — a skipped material tie that nobody surfaces means
    the job runs and stock is never deducted.

    **A soft-deleted source work order changes nothing** — the template builds from its
    own stored plan and does not read the source at all. A template saved before plans
    were stored has its plan captured from its source first, inside this same
    transaction, with a required audit row (**503**, nothing created, if that row cannot
    be written).

    **404** when the template is not live in this company.
    **409** when there is no plan to build from (a template saved before plans were
    stored whose source cannot be found, or a stored plan this version cannot read —
    refresh it), when ``count > 1`` on a NEST-BEARING template (a
    laser job's quantity is the sum of its nests' planned runs, so more of it is more
    runs rather than more work orders), when the source's produced part has been
    retired, when an operation's process-sheet family has no released revision
    (structured detail, ``code: PROCESS_SHEET_UNAVAILABLE``), or on a constraint fault
    in the generated data. **Nothing is written in any of those cases, batch included.**
    **422** when no positive quantity can be resolved from the request, the template's
    default, or the source work order; when ``count`` is above the cap; and when
    ``unit_numbers`` does not hold exactly ``count`` entries or repeats a non-blank one.
    """
    template = templates._live_template_or_404(db, template_id, company_id)

    # A template saved before plans were stored has its plan captured inside this same
    # transaction under a REQUIRED audit row; if that row cannot be written the whole use
    # rolls back and the caller gets a 503 -- never a draft built from an unrecorded capture.
    with required_audit(
        db, "The audit record for capturing this template's plan could not be saved; nothing was created. Retry."
    ):
        try:
            # ONE unit of work for the WHOLE BATCH: every created work order, its
            # operations, nest package, nests, material ties, the template's USE audit rows
            # and every row the copies write commit together or not at all. A header without
            # its nests is a plan nobody approved -- and three drafts of a five-draft batch
            # is a form the planner has to reconcile by hand against the work order list.
            #
            # This is the use verb's ONLY atomic_transaction and it wraps the LOOP, never
            # each copy: atomic_transaction is not re-entrant.
            with atomic_transaction(db):
                result = templates.use_template(
                    db,
                    template=template,
                    quantity_ordered=(
                        float(payload.quantity_ordered) if payload.quantity_ordered is not None else None
                    ),
                    due_date=payload.due_date,
                    company_id=company_id,
                    user_id=current_user.id,
                    audit=audit,
                    count=payload.count,
                    unit_numbers=payload.unit_numbers,
                )
                new_work_order_ids = result.work_order_ids
                # Read the skips off the result INSIDE the block: the objects survive the
                # commit, but these lists are the only record of them outside the chain.
                skipped_operations = list(result.skipped_operations)
                skipped_material_allocations = list(result.skipped_allocations)
                bom_revision_warning = result.bom_revision_warning
                nest_part_changes = list(result.nest_part_changes)
        except IntegrityError as exc:
            # Same handling and the same reasoning as the duplicate endpoint: a
            # uniqueness/constraint fault must not surface as a 500 on a poisoned session,
            # and the message deliberately does NOT say "retry" — only the work-order-number
            # race is transient; the rest are properties of the source and fail identically
            # every time.
            logger.warning("Work order template use failed on a constraint error (template %s): %s", template_id, exc)
            detail = (
                "Could not create a work order from this template; a generated record conflicts with an "
                "existing one. If it fails the same way again, the work order this template was saved from has "
                "data that cannot be copied — check its nests and material ties."
            )
            if payload.count > 1:
                # Say it explicitly for a batch. Without this the planner has to guess
                # whether the drafts before the failing one survived, and the safe guess
                # (they did) is the wrong one -- they would then hunt for work orders that
                # do not exist, or worse, not re-run the batch.
                detail += " Nothing was created — the whole batch was rolled back."
            raise HTTPException(status_code=409, detail=detail) from exc

    # ONE query for the whole batch, not one per work order: this is the same eager-load
    # set the single-draft path used, and a per-id read would be the PERF-4 N+1 shape at
    # 20 drafts each carrying its operations, work centers and nest documents.
    created_by_id = {
        work_order.id: work_order
        for work_order in (
            db.query(WorkOrder)
            .options(
                joinedload(WorkOrder.part),
                selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.component_part),
                selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.work_center),
                selectinload(WorkOrder.operations)
                .selectinload(WorkOrderOperation.laser_nest)
                .selectinload(LaserNest.document),
            )
            .filter(WorkOrder.id.in_(new_work_order_ids), WorkOrder.company_id == company_id)
            .all()
        )
    }
    missing = [work_order_id for work_order_id in new_work_order_ids if work_order_id not in created_by_id]
    if missing:
        # Unreachable short of a concurrent hard delete of a row this request committed
        # moments ago. Raised rather than silently dropped: an envelope reporting four
        # of five drafts would send the planner looking for the fifth, when what
        # actually needs finding is whatever removed it.
        raise RuntimeError(
            f"Work order template {template_id} committed work orders {missing} that could not be read "
            f"back in company {company_id}"
        )
    # Creation order (= work-order-number order), taken from the ids rather than from
    # the query, whose row order is not guaranteed by an IN filter.
    created = [created_by_id[work_order_id] for work_order_id in new_work_order_ids]

    for work_order in created:
        _enrich(work_order, db=db, company_id=company_id, viewer=current_user)

        # The same broadcast ``POST /work-orders`` and ``POST /work-orders/{id}/duplicate``
        # emit, ONE PER CREATED WORK ORDER. Without it a template-created draft is
        # invisible on every OTHER open session's Work Orders list until someone reloads,
        # while a duplicate appears -- an unexplained divergence in a pair that is
        # otherwise deliberately identical. Per work order rather than one batch event
        # because the listener keys on ``work_order_id``; a single event would refresh
        # one row of five.
        safe_broadcast(
            broadcast_dashboard_update,
            {
                "event": "work_order_created",
                "work_order_id": work_order.id,
                "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
            },
            company_id=company_id,
        )

    # ``model_validate`` rather than handing the ORM objects straight in, matching the
    # duplicate endpoint line-for-line -- the two "identical envelope" paths should read
    # identically, not merely behave the same via from_attributes.
    serialized = [WorkOrderResponse.model_validate(work_order) for work_order in created]
    return WorkOrderTemplateUseResponse(
        # The SAME object, not a second serialization of the same row: the singular
        # field is the batch's first element by construction, so the two can never
        # disagree for a client reading one and ignoring the other.
        work_order=serialized[0],
        work_orders=serialized,
        created_count=len(serialized),
        skipped_operations=skipped_operations,
        skipped_material_allocations=skipped_material_allocations,
        bom_revision_warning=bom_revision_warning,
        nest_part_changes=nest_part_changes,
    )


@router.post(
    "/{template_id}/refresh",
    response_model=WorkOrderTemplateResponse,
    summary="Re-capture a template's stored plan from a live work order",
)
def refresh_work_order_template(
    template_id: int,
    payload: WorkOrderTemplateRefreshRequest,
    current_user: User = Depends(require_role(TEMPLATE_ROLES)),
    db: Session = Depends(get_db),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Replace the plan a template stores with a fresh capture of a live work order.

    A template holds its own copy of a work order's plan, captured when it was saved, so
    edits to that job do not reach it on their own. This verb is how a planner takes them
    in on purpose: it re-reads ``work_order_id`` (default: the template's current source
    work order) — header plan, operations and instructions, live laser nests, open
    material ties — stores it as the template's plan, and points the template's
    ``source_work_order_id`` at that work order. It is one of the TWO verbs that change
    what a template produces; the other is the template nest replace
    (``POST /work-order-templates/{id}/nests/{nest_key}/replace``), which rewrites one laser
    nest in the stored plan with a recorded revision. The work order itself is not modified.

    Body (all optional): ``work_order_id`` to capture from another job; ``reason``,
    recorded on the audit row; ``expected_plan_captured_at``, the ``plan.plan_captured_at``
    the caller last read — when given and the template has changed since (refreshed, or a
    nest in it replaced), the call answers **409** and changes nothing. It is ignored while the template has no stored
    plan yet (a template saved before plans were stored).

    Writes a REQUIRED audit row (old and new capture time, source work order and counts,
    plus the reason); if it cannot be written the refresh is rolled back and answers
    **503**.

    **404** when the template is not live in this company, or when the work order to
    capture from is soft-deleted or not in this company (a deleted job cannot be
    catalogued — the same rule as saving a template).
    **409** on a stale ``expected_plan_captured_at``.
    """
    # Row-locked for the read-compare-write below, so two concurrent refreshes cannot
    # both pass the compare-and-swap (Postgres; SQLite serialises writers anyway).
    template = (
        templates.live_templates_query(db, company_id)
        .filter(WorkOrderTemplate.id == template_id)
        .with_for_update()
        .first()
    )
    if template is None:
        raise HTTPException(status_code=404, detail="Work order template not found")

    # The compare-and-swap applies only to a STORED plan. A legacy template whose plan is
    # not stored yet has no capture time to compare against (its summary reports
    # ``plan_captured_at: null``), and refusing every refresh of it would strand it.
    if payload.expected_plan_captured_at is not None and template.plan_captured_at is not None:
        stored = ensure_utc(template.plan_captured_at)
        expected = ensure_utc(payload.expected_plan_captured_at)
        if stored != expected:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Template '{template.name}' was changed by someone else since you loaded it (refreshed, or "
                    "a nest in it replaced). Reload it to see the plan it holds now, then refresh again if you "
                    "still need to."
                ),
            )

    source_id = payload.work_order_id if payload.work_order_id is not None else template.source_work_order_id
    source = templates.resolve_catalogable_work_order(db, source_id, company_id)
    if source is None:
        db.rollback()
        raise HTTPException(status_code=404, detail="Work order not found")

    with required_audit(
        db, "The audit record for this template refresh could not be saved; the template was not changed. Retry."
    ):
        with atomic_transaction(db):
            templates.refresh_template(
                db,
                template=template,
                source=source,
                reason=payload.reason,
                company_id=company_id,
                audit=audit,
            )

    template = templates._live_template_or_404(db, template_id, company_id)
    return _serialize(template, templates.summary_for_one(db, template, company_id))


def _enrich(work_order, *, db: Session, company_id: int, viewer: User) -> None:
    """Apply the work-orders router's own response enrichment to the created draft.

    ``db``/``company_id`` are forwarded because the enrichment now also serves hold
    provenance (why an operation is held, by whom, when) and that read is tenant-scoped.
    ``company_id`` is the ACTIVE company the endpoint already resolved, never client input.
    A template always produces a DRAFT with PENDING operations, so nothing here is ever on
    hold and the lookup short-circuits without a query -- forwarded anyway so this path
    cannot silently diverge from the duplicate endpoint it is required to mirror.

    Imported lazily: ``work_orders.py`` imports the duplicate service at load time and
    this module's service imports it too, so a module-scope import here would risk
    closing a cycle for a single call. Same precedent as
    ``work_order_duplicate_service`` importing ``generate_work_order_number`` inside
    the function.

    Reused rather than reimplemented so a template's response is byte-identical to the
    duplicate endpoint's — the frontend renders both through the same result view.
    """
    from app.api.endpoints.work_orders import _enrich_work_order_operations

    _enrich_work_order_operations(work_order, db=db, company_id=company_id, viewer=viewer)


# --------------------------------------------------------------------------- #
# Template nests (migration 138): read the captured nests, replace one.
# --------------------------------------------------------------------------- #


def _template_nests_response(
    db: Session, template: WorkOrderTemplate, *, company_id: int, viewer: User
) -> TemplateNestListResponse:
    view = nest_revisions_service.template_nests_view(db, template, company_id, viewer)
    return TemplateNestListResponse(
        template_id=template.id,
        template_name=template.name,
        plan_captured_at=view.plan_captured_at,
        plan_stored=view.plan_stored,
        nests=[TemplateNestResponse(**nest) for nest in view.nests],
    )


@router.get(
    "/{template_id}/nests",
    response_model=TemplateNestListResponse,
    summary="List the laser nests a template stores, with their replacement history",
)
def list_work_order_template_nests(
    template_id: int,
    current_user: User = Depends(require_role(TEMPLATE_ROLES)),
    db: Session = Depends(get_db),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """The laser nests in the template's stored plan, each with its revision label and history.

    ``nest_key`` is what ``POST /{template_id}/nests/{nest_key}/replace`` addresses. Each nest
    carries its fields as stored, its ``revision`` (A until replaced), its PDF (null when it is
    above your document access level) and its replacement history, newest first.
    ``plan_captured_at`` is the stored plan's last change: echo it as
    ``expected_plan_captured_at`` on a replace (or a refresh) to detect a concurrent change.

    Like the template read, the first read by a person of a template saved before plans were
    stored captures its plan (one-time, audited). **404** when the template is not live in
    this company.
    """
    template = templates._live_template_or_404(db, template_id, company_id)
    _backfill_plans_on_read(db, [template], company_id=company_id, viewer=current_user, audit=audit)
    template = templates._live_template_or_404(db, template_id, company_id)
    return _template_nests_response(db, template, company_id=company_id, viewer=current_user)


@router.post(
    "/{template_id}/nests/{nest_key}/replace",
    response_model=TemplateNestReplaceResponse,
    summary="Replace a laser nest inside a template's stored plan",
)
def replace_work_order_template_nest(
    template_id: int,
    nest_key: int,
    file: Optional[UploadFile] = File(
        None, description="The new nest PDF (50 MB max). Omit only when apply_revision_id is given."
    ),
    apply_revision_id: Optional[int] = Form(
        None,
        description="A work-order nest replacement (its revision id) to apply to this template nest: its new PDF "
        "and the new values of the fields it changed. Its reason and notes are the defaults.",
    ),
    reason_code: Optional[str] = Form(
        None,
        description="program_optimized, material_change, part_change, customer_revision, error_correction or other. "
        "Required unless apply_revision_id supplies it.",
    ),
    change_notes: Optional[str] = Form(
        None, description="What changed and why (2000 characters max). Required unless apply_revision_id supplies it."
    ),
    values: Optional[str] = Form(
        None,
        description="JSON object of the nest fields that change (cnc_number, nest_name, planned_runs, material, "
        "thickness, sheet_size); overrides what apply_revision_id would set. Absent key = unchanged.",
    ),
    expected_plan_captured_at: Optional[datetime] = Form(
        None, description="The plan_captured_at you last read; 409 when the template changed since."
    ),
    current_user: User = Depends(require_role(TEMPLATE_ROLES)),
    db: Session = Depends(get_db),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Replace one laser nest inside the template's stored plan (Admin/Manager/Supervisor).

    Either upload the new PDF (``file``) -- stored as the next revision of the nest's PDF when
    that is a nest drawing filed under no work order, otherwise as a new standalone Rev A
    drawing -- or apply a work-order nest replacement
    (``apply_revision_id``, the "also update template X?" offered after
    ``POST /laser-nests/{id}/replace``): its new PDF and the new values of the fields it
    changed. Exactly one of the two (422). ``values`` overrides either. The nest's revision
    label advances, the run count / generated description / default name on its captured
    operation follow, and a ``laser_nest_revisions`` row records the reason, every changed
    field and both PDFs. Work orders already made from the template are not changed.

    **409** on a stale ``expected_plan_captured_at`` (the template was refreshed, or a nest in
    it replaced, since you loaded it), when the template has no readable stored plan, when the
    PDF is above your document access level, when ``apply_revision_id`` is a replacement of a
    different nest (another PDF history / CNC number), or when the replacement would change
    nothing (that revision is already applied). **404** when the template is not live in this
    company, the nest is not in its plan, or the applied revision is not this company's
    work-order nest replacement. **403** for any API token. The audit record is required: if it
    cannot be written nothing is saved (503).
    """
    refuse_api_token_nest_replace(current_user)
    upload = read_replacement_pdf(file) if file is not None else None
    parsed_values = parse_replace_values(values)
    # A template saved before plans were stored captures its plan first, in its OWN committed
    # transaction (the same one-time backfill the reads run). The capture writes an audit row,
    # which takes the global audit-chain lock; doing it inside the replace would take that lock
    # before the document chain row locks the replace needs -- the wrong order. If the backfill
    # cannot run, the replace still captures it (fail-closed, same transaction).
    template = templates._live_template_or_404(db, template_id, company_id)
    _backfill_plans_on_read(db, [template], company_id=company_id, viewer=current_user, audit=audit)
    storage = nest_replace_storage()
    try:
        with required_audit(db, nest_revisions_service.REQUIRED_AUDIT_DETAIL):
            result = nest_revisions_service.replace_template_nest(
                db,
                template_id=template_id,
                nest_key=nest_key,
                company_id=company_id,
                user=current_user,
                audit=audit,
                upload=upload,
                apply_revision_id=apply_revision_id,
                reason_code=reason_code,
                change_notes=change_notes,
                values=parsed_values,
                expected_plan_captured_at=expected_plan_captured_at,
                storage=storage,
            )
    except Exception:
        db.rollback()
        discard_unpublished_bytes(storage)
        raise
    commit_replacement(db, storage)

    template = templates._live_template_or_404(db, template_id, company_id)
    listing = _template_nests_response(db, template, company_id=company_id, viewer=current_user)
    nest = next((item for item in listing.nests if item.nest_key == nest_key), None)
    if nest is None:
        # Committed, but the nest is no longer in the plan as read back (a concurrent refresh).
        raise HTTPException(status_code=404, detail=nest_revisions_service.TEMPLATE_NEST_NOT_FOUND_DETAIL)
    revision = nest_revisions_service.serialize_revisions(db, company_id, current_user, [result.revision])[0]
    return TemplateNestReplaceResponse(
        template_id=template.id,
        template_name=template.name,
        plan_captured_at=listing.plan_captured_at,
        nest=nest,
        revision=LaserNestRevisionResponse(**revision),
        tie_review_needed=result.tie_review_needed,
        warnings=result.warnings,
    )
