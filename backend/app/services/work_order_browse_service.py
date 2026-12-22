"""Bounded, read-only work-order browsing; legacy reconciliation reads are unchanged."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.orm import joinedload, selectinload

from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart
from app.models.part import Part, PartType
from app.models.work_order import (
    TERMINAL_WORK_ORDER_STATUSES,
    WorkOrder,
    WorkOrderOperation,
    WorkOrderStatus,
)
from app.models.work_order_blocker import UNRESOLVED_BLOCKER_STATUSES, WorkOrderBlocker
from app.schemas.work_order import WorkOrderSummary
from app.services.laser_nest_units_service import nest_units_for_work_orders
from app.services.work_order_state_service import work_order_operation_progress

TERMINAL = TERMINAL_WORK_ORDER_STATUSES
EXCLUDED_TYPES = (PartType.PURCHASED, PartType.HARDWARE, PartType.RAW_MATERIAL)
# Work on the floor or held there: what the daily late-jobs summary (``wo.late``) counts. A DRAFT
# is not yet promised to the floor, so it is never late in that sense.
LATE_STATUSES = (WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS, WorkOrderStatus.ON_HOLD)


def _live_nest_on_work_order(company_id):
    return and_(
        LaserNest.company_id == company_id,
        LaserNest.is_deleted.is_(False),
        WorkOrderOperation.id == LaserNest.work_order_operation_id,
        WorkOrderOperation.company_id == company_id,
        WorkOrderOperation.work_order_id == WorkOrder.id,
    )


def _nest_has_resolved_unit(company_id):
    """A live nest on this WO already resolves a unit from its tag or parts rows."""
    tagged = exists().where(
        _live_nest_on_work_order(company_id),
        LaserNest.unit_part_id.isnot(None),
    )
    parts_unit = exists().where(
        _live_nest_on_work_order(company_id),
        LaserNest.unit_part_id.is_(None),
        LaserNest.unit_assembly_cleared.is_(False),
        LaserNestPart.company_id == company_id,
        LaserNestPart.laser_nest_id == LaserNest.id,
        LaserNestPart.unit_part_id.isnot(None),
    )
    return or_(tagged, parts_unit)


def _all_live_nests_cleared(company_id):
    """Every live nest on this WO was office-cleared, so parent fallback must not run."""
    live = exists().where(_live_nest_on_work_order(company_id))
    still_open = exists().where(
        _live_nest_on_work_order(company_id),
        or_(LaserNest.unit_assembly_cleared.is_(False), LaserNest.unit_part_id.isnot(None)),
    )
    return and_(live, ~still_open)


def _laser_assembly_fallback_ok(company_id):
    """Parent / own-part fallback is allowed only when nest_units would still use it."""
    return and_(~_nest_has_resolved_unit(company_id), ~_all_live_nests_cleared(company_id))


def _assembly_part_clause(company_id, assembly_part_id):
    """Work orders whose displayed assembly matches ``assembly_part_id``.

    Precedence matches ``nest_units``: office tag, else parts-row units on an
    untagged uncleared nest, else the laser child's parent / own part when no
    nest on the job has resolved a unit and not every live nest was cleared.
    """
    nest_tag = exists().where(_live_nest_on_work_order(company_id), LaserNest.unit_part_id == assembly_part_id)
    parts_unit = exists().where(
        _live_nest_on_work_order(company_id),
        LaserNest.unit_part_id.is_(None),
        LaserNest.unit_assembly_cleared.is_(False),
        LaserNestPart.company_id == company_id,
        LaserNestPart.laser_nest_id == LaserNest.id,
        LaserNestPart.unit_part_id == assembly_part_id,
    )
    ParentWO = WorkOrder.__table__.alias("assembly_parent")
    parent_part = exists(
        select(ParentWO.c.id).where(
            ParentWO.c.id == WorkOrder.parent_work_order_id,
            ParentWO.c.company_id == company_id,
            ParentWO.c.part_id == assembly_part_id,
        )
    )
    fallback = and_(
        WorkOrder.work_order_type == "laser_cutting",
        _laser_assembly_fallback_ok(company_id),
        or_(parent_part, WorkOrder.part_id == assembly_part_id),
    )
    own_part = and_(
        WorkOrder.work_order_type != "laser_cutting",
        WorkOrder.part_id == assembly_part_id,
    )
    return or_(own_part, nest_tag, parts_unit, fallback)


def _part_matches_pattern(part_alias, pattern):
    return or_(part_alias.c.part_number.ilike(pattern, escape="\\"), part_alias.c.name.ilike(pattern, escape="\\"))


def _nest_assembly_search_clause(company_id, pattern):
    unit_part = Part.__table__.alias("nest_unit_part")
    tagged = exists(
        select(LaserNest.id)
        .select_from(LaserNest)
        .join(
            WorkOrderOperation,
            and_(
                WorkOrderOperation.id == LaserNest.work_order_operation_id,
                WorkOrderOperation.company_id == company_id,
            ),
        )
        .join(unit_part, and_(unit_part.c.id == LaserNest.unit_part_id, unit_part.c.company_id == company_id))
        .where(
            WorkOrderOperation.work_order_id == WorkOrder.id,
            LaserNest.company_id == company_id,
            LaserNest.is_deleted.is_(False),
            _part_matches_pattern(unit_part, pattern),
        )
    )
    parts_part = Part.__table__.alias("nest_parts_unit_part")
    parts_match = exists(
        select(LaserNest.id)
        .select_from(LaserNest)
        .join(
            WorkOrderOperation,
            and_(
                WorkOrderOperation.id == LaserNest.work_order_operation_id,
                WorkOrderOperation.company_id == company_id,
            ),
        )
        .join(
            LaserNestPart,
            and_(
                LaserNestPart.laser_nest_id == LaserNest.id,
                LaserNestPart.company_id == company_id,
                LaserNestPart.unit_part_id.isnot(None),
            ),
        )
        .join(parts_part, and_(parts_part.c.id == LaserNestPart.unit_part_id, parts_part.c.company_id == company_id))
        .where(
            WorkOrderOperation.work_order_id == WorkOrder.id,
            LaserNest.company_id == company_id,
            LaserNest.is_deleted.is_(False),
            LaserNest.unit_part_id.is_(None),
            LaserNest.unit_assembly_cleared.is_(False),
            _part_matches_pattern(parts_part, pattern),
        )
    )
    ParentWO = WorkOrder.__table__.alias("search_assembly_parent")
    parent_part = Part.__table__.alias("search_assembly_parent_part")
    parent_match = exists(
        select(ParentWO.c.id)
        .select_from(ParentWO)
        .join(parent_part, and_(parent_part.c.id == ParentWO.c.part_id, parent_part.c.company_id == company_id))
        .where(
            ParentWO.c.id == WorkOrder.parent_work_order_id,
            ParentWO.c.company_id == company_id,
            _part_matches_pattern(parent_part, pattern),
        )
    )
    fallback = and_(
        WorkOrder.work_order_type == "laser_cutting",
        _laser_assembly_fallback_ok(company_id),
        parent_match,
    )
    return or_(tagged, parts_match, fallback)


def _nest_assembly_part_number(company_id):
    unit_part = Part.__table__.alias("group_nest_unit_part")
    tagged = (
        select(func.min(unit_part.c.part_number))
        .select_from(LaserNest)
        .join(
            WorkOrderOperation,
            and_(
                WorkOrderOperation.id == LaserNest.work_order_operation_id,
                WorkOrderOperation.company_id == company_id,
            ),
        )
        .join(unit_part, and_(unit_part.c.id == LaserNest.unit_part_id, unit_part.c.company_id == company_id))
        .where(
            WorkOrderOperation.work_order_id == WorkOrder.id,
            LaserNest.company_id == company_id,
            LaserNest.is_deleted.is_(False),
            LaserNest.unit_part_id.isnot(None),
        )
        .correlate(WorkOrder)
        .scalar_subquery()
    )
    parts_part = Part.__table__.alias("group_nest_parts_unit_part")
    parts_unit = (
        select(func.min(parts_part.c.part_number))
        .select_from(LaserNest)
        .join(
            WorkOrderOperation,
            and_(
                WorkOrderOperation.id == LaserNest.work_order_operation_id,
                WorkOrderOperation.company_id == company_id,
            ),
        )
        .join(
            LaserNestPart,
            and_(
                LaserNestPart.laser_nest_id == LaserNest.id,
                LaserNestPart.company_id == company_id,
                LaserNestPart.unit_part_id.isnot(None),
            ),
        )
        .join(parts_part, and_(parts_part.c.id == LaserNestPart.unit_part_id, parts_part.c.company_id == company_id))
        .where(
            WorkOrderOperation.work_order_id == WorkOrder.id,
            LaserNest.company_id == company_id,
            LaserNest.is_deleted.is_(False),
            LaserNest.unit_part_id.is_(None),
            LaserNest.unit_assembly_cleared.is_(False),
        )
        .correlate(WorkOrder)
        .scalar_subquery()
    )
    ParentWO = WorkOrder.__table__.alias("group_assembly_parent")
    parent_part = Part.__table__.alias("group_assembly_parent_part")
    parent_number = (
        select(parent_part.c.part_number)
        .select_from(ParentWO)
        .join(parent_part, and_(parent_part.c.id == ParentWO.c.part_id, parent_part.c.company_id == company_id))
        .where(
            ParentWO.c.id == WorkOrder.parent_work_order_id,
            ParentWO.c.company_id == company_id,
        )
        .correlate(WorkOrder)
        .scalar_subquery()
    )
    fallback = case(
        (
            and_(WorkOrder.work_order_type == "laser_cutting", _laser_assembly_fallback_ok(company_id)),
            parent_number,
        ),
        else_=None,
    )
    return func.coalesce(tagged, parts_unit, fallback)


def late_promise_date():
    """The promise date a late job is judged on: ``must_ship_by`` when set, else ``due_date``."""
    return func.coalesce(WorkOrder.must_ship_by, WorkOrder.due_date)


def late_work_order_clause(today):
    """THE one definition of a late work order, shared by the ``wo.late`` summary cron and the
    Work Orders list's ``scope=late`` (the page the summary links to), so the email's count and the
    list it opens are the same set. Callers add the tenant and ``is_deleted`` predicates."""
    promise = late_promise_date()
    return and_(WorkOrder.status.in_(LATE_STATUSES), promise.isnot(None), promise < today)


def held_or_blocked_clause(company_id):
    """THE one definition of a held-or-blocked work order: not terminal, and ON_HOLD or carrying at
    least one unresolved blocker (the wallboard's blocked set). An ``EXISTS`` -- never a join -- so a
    work order with several blockers is still one row, and the blocker read is scoped to the same
    company as the work order, so another company's blocker can never pull a row in. The dashboard's
    "Blocked / on hold" tile counts this set and links to the list filtered by it. Callers add the
    tenant and ``is_deleted`` predicates for the work order itself."""
    has_unresolved_blocker = exists().where(
        WorkOrderBlocker.work_order_id == WorkOrder.id,
        WorkOrderBlocker.company_id == company_id,
        WorkOrderBlocker.status.in_(UNRESOLVED_BLOCKER_STATUSES),
    )
    return and_(
        WorkOrder.status.not_in(TERMINAL),
        or_(WorkOrder.status == WorkOrderStatus.ON_HOLD, has_unresolved_blocker),
    )


def summary(wo, nest_units=None):
    metrics = work_order_operation_progress(wo)
    return WorkOrderSummary(
        id=wo.id,
        version=wo.version,
        work_order_number=wo.work_order_number,
        part_id=wo.part_id,
        parent_work_order_id=wo.parent_work_order_id,
        work_order_type=wo.work_order_type,
        sequential_operations=wo.sequential_operations,
        unit_number=wo.unit_number,
        part_number=wo.part.part_number if wo.part else None,
        part_name=wo.part.name if wo.part else None,
        part_type=wo.part.part_type.value if wo.part and wo.part.part_type else None,
        nest_units=nest_units or [],
        status=wo.status,
        priority=wo.priority,
        quantity_ordered=wo.quantity_ordered,
        quantity_complete=wo.quantity_complete,
        due_date=wo.due_date,
        customer_name=wo.customer_name,
        customer_po=wo.customer_po,
        po_line_item=wo.po_line_item,
        **metrics,
    )


def browse_work_orders(
    db,
    company_id,
    *,
    skip=0,
    limit=50,
    status=None,
    search=None,
    customer=None,
    hide_cots=True,
    scope=None,
    work_order_type=None,
    assembly_part_id=None,
    sort='priority',
    direction='asc',
    group='none',
    today=None,
):
    today = today or datetime.now(ZoneInfo('America/Chicago')).date()
    query = (
        db.query(WorkOrder)
        .outerjoin(Part, and_(Part.id == WorkOrder.part_id, Part.company_id == company_id))
        .filter(WorkOrder.company_id == company_id, WorkOrder.is_deleted.is_(False))
    )
    query = query.filter(WorkOrder.status == status) if status else query.filter(WorkOrder.status.not_in(TERMINAL))
    if search and search.strip():
        # Treat user search as literal text, not SQL wildcard syntax.
        pattern = '%' + search.strip().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        query = query.filter(
            or_(
                *[
                    column.ilike(pattern, escape='\\')
                    for column in (
                        WorkOrder.work_order_number,
                        WorkOrder.customer_name,
                        WorkOrder.customer_po,
                        WorkOrder.lot_number,
                        WorkOrder.unit_number,
                        Part.part_number,
                        Part.name,
                    )
                ],
                _nest_assembly_search_clause(company_id, pattern),
            )
        )
    if hide_cots:
        query = query.filter(or_(Part.part_type.is_(None), Part.part_type.not_in(EXCLUDED_TYPES)))
    active = WorkOrder.status.not_in(TERMINAL)
    overdue = and_(active, WorkOrder.due_date < today)
    due_today = and_(active, WorkOrder.due_date == today)
    if scope == 'overdue':
        query = query.filter(overdue)
    elif scope == 'due_today':
        query = query.filter(due_today)
    elif scope == 'late':
        query = query.filter(late_work_order_clause(today))
    elif scope == 'held_or_blocked':
        query = query.filter(held_or_blocked_clause(company_id))
    # The type filter (production vs. laser-cutting nest package) is a FACET: the
    # customer list below honors it, and `type_counts` deliberately ignores it so the
    # quick-filter chips can say how many of each type the OTHER filters leave --
    # "Nest packages (12)" must not read 0 just because "Production" is selected.
    work_order_type = getattr(work_order_type, 'value', work_order_type)
    # ``production`` is every non-laser job, including a batch-pool child. An exact
    # match on ``production`` would hide those drafts from the Production chip.
    if work_order_type == 'production':
        type_predicate = WorkOrder.work_order_type != 'laser_cutting'
    elif work_order_type:
        type_predicate = WorkOrder.work_order_type == work_order_type
    else:
        type_predicate = None
    if assembly_part_id is not None:
        query = query.filter(_assembly_part_clause(company_id, assembly_part_id))
    customer_query = query.filter(type_predicate) if type_predicate is not None else query
    customer_rows = (
        customer_query.with_entities(WorkOrder.customer_name)
        .filter(WorkOrder.customer_name.is_not(None), WorkOrder.customer_name != '')
        .distinct()
        .order_by(WorkOrder.customer_name)
        .limit(1001)
        .all()
    )
    if customer:
        query = query.filter(WorkOrder.customer_name == customer)
    type_counts = {'production': 0, 'laser_cutting': 0}
    for wo_type, count in (
        query.with_entities(WorkOrder.work_order_type, func.count(WorkOrder.id))
        .group_by(WorkOrder.work_order_type)
        .all()
    ):
        if wo_type == 'laser_cutting':
            type_counts['laser_cutting'] += count
        else:
            type_counts['production'] += count
    if type_predicate is not None:
        query = query.filter(type_predicate)
    total, overdue_count, in_progress_count, today_count, on_hold_count = query.with_entities(
        func.count(WorkOrder.id),
        func.sum(case((overdue, 1), else_=0)),
        func.sum(case((WorkOrder.status == WorkOrderStatus.IN_PROGRESS, 1), else_=0)),
        func.sum(case((due_today, 1), else_=0)),
        func.sum(case((WorkOrder.status == WorkOrderStatus.ON_HOLD, 1), else_=0)),
    ).one()
    # Clamp an obsolete page after deletion/filter changes, so the UI can recover.
    skip = min(skip, max(0, ((total - 1) // limit) * limit))
    # Trim only to detect a blank. A nonblank persisted customer / PO stays the
    # group identity, matching the customer PO dashboard's exact-value filter.
    customer_blank = or_(WorkOrder.customer_name.is_(None), func.trim(WorkOrder.customer_name) == '')
    po_blank = or_(WorkOrder.customer_po.is_(None), func.trim(WorkOrder.customer_po) == '')
    customer_group = case((customer_blank, 'No Customer'), else_=WorkOrder.customer_name)
    po_group = case((po_blank, 'No PO'), else_=WorkOrder.customer_po)
    group_expr = {
        'customer': customer_group,
        'customer_po': customer_group,
        'part': func.coalesce(
            Part.part_number, case((WorkOrder.work_order_type == 'laser_cutting', 'Nest Packages'), else_='No Part')
        ),
        'assembly': case(
            (
                WorkOrder.work_order_type == 'laser_cutting',
                func.coalesce(_nest_assembly_part_number(company_id), 'No assembly'),
            ),
            else_=func.coalesce(Part.part_number, 'No Part'),
        ),
        'status': WorkOrder.status,
    }.get(group)
    columns = {
        'work_order_number': WorkOrder.work_order_number,
        'part': Part.part_number,
        'customer': WorkOrder.customer_name,
        'due_date': WorkOrder.due_date,
        'priority': WorkOrder.priority,
        'status': WorkOrder.status,
    }
    column = columns[sort]
    ordering = []
    if group == 'customer_po':
        # Named customers first, then "No Customer"; within a customer, named POs
        # first, then "No PO". Customer/PO names stay A-Z so a group is a stable
        # block; the caller's sort still orders rows inside each PO.
        ordering.extend(
            [
                case((customer_group == 'No Customer', 1), else_=0).asc(),
                customer_group.desc() if sort == 'customer' and direction == 'desc' else customer_group.asc(),
                case((po_group == 'No PO', 1), else_=0).asc(),
                po_group.asc(),
            ]
        )
    elif group_expr is not None:
        ordering.append(group_expr.asc())
    ordering.append((column.desc() if direction == 'desc' else column.asc()).nulls_last())
    if sort == 'priority':
        ordering.append(WorkOrder.due_date.asc().nulls_last())
    ordering.append(WorkOrder.id.asc())
    rows = (
        query.options(
            joinedload(WorkOrder.part.and_(Part.company_id == company_id)),
            selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.laser_nest),
        )
        .order_by(*ordering)
        .offset(skip)
        .limit(limit)
        .all()
    )
    groups = {}
    if group_expr is not None and rows:
        visible_groups = (
            query.with_entities(group_expr).filter(WorkOrder.id.in_([wo.id for wo in rows])).distinct().all()
        )
        groups = {
            getattr(name, 'value', name): count
            for name, count in query.with_entities(group_expr, func.count(WorkOrder.id))
            .filter(group_expr.in_([value[0] for value in visible_groups]))
            .group_by(group_expr)
            .all()
        }
    units_by_wo = nest_units_for_work_orders(db, company_id, rows)
    return {
        'items': [summary(wo, units_by_wo.get(wo.id, [])) for wo in rows],
        'total': total,
        'skip': skip,
        'limit': limit,
        'has_next': skip + len(rows) < total,
        'stats': {
            'overdue': overdue_count or 0,
            'in_progress': in_progress_count or 0,
            'due_today': today_count or 0,
            'on_hold': on_hold_count or 0,
        },
        'customers': [row[0] for row in customer_rows[:1000]],
        'customers_truncated': len(customer_rows) > 1000,
        'group_totals': groups,
        'type_counts': type_counts,
    }
