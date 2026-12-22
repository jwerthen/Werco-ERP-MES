"""Derived assembly / unit display for laser nests.

``nest_units`` is computed on read. Read endpoints never parse a nest PDF.

Resolution, per work order and per live nest:

1. ``laser_nests.unit_part_id`` when the office tag is set (migration 155).
2. Else distinct ``unit_part_id`` on parts rows of live, non-deleted nests.
3. Else, for a laser-cutting work order that has a parent (or its own ``part_id``),
   the parent's part, or the work order's own part when the parent has none.
   Skipped when the office cleared the nest tag (``unit_assembly_cleared``).
4. Else ``[]``.

The list is deduped and ordered by part number, then part id.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart
from app.models.part import Part
from app.models.work_order import WorkOrder, WorkOrderOperation
from app.services.laser_nest_service import active_laser_nest

LASER_CUTTING = "laser_cutting"


def nest_unit_dict(part: Part) -> Dict[str, Any]:
    return {
        "part_id": part.id,
        "part_number": part.part_number,
        "part_name": part.name,
        "drawing_number": part.drawing_number,
    }


def _sort_units(units: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(units, key=lambda unit: ((unit.get("part_number") or "").lower(), unit["part_id"]))


def _parts_by_id(db: Session, company_id: int, part_ids: Iterable[int]) -> Dict[int, Part]:
    ids = {part_id for part_id in part_ids if part_id is not None}
    if not ids:
        return {}
    rows = tenant_query(db, Part, company_id).filter(Part.id.in_(ids)).all()
    return {part.id: part for part in rows}


def _units_from_ids(part_ids: Iterable[int], parts: Dict[int, Part]) -> List[Dict[str, Any]]:
    seen = set()
    units: List[Dict[str, Any]] = []
    for part_id in part_ids:
        if part_id in seen:
            continue
        part = parts.get(part_id)
        if part is None:
            continue
        seen.add(part_id)
        units.append(nest_unit_dict(part))
    return _sort_units(units)


def _live_nests_for_work_orders(
    db: Session, company_id: int, work_order_ids: Sequence[int]
) -> List[Tuple[int, int, Optional[int], bool]]:
    """``(work_order_id, laser_nest_id, unit_part_id, unit_assembly_cleared)`` for live nests."""
    if not work_order_ids:
        return []
    return (
        tenant_query(db, LaserNest, company_id)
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
            WorkOrder.id.in_(list(work_order_ids)),
        )
        .with_entities(WorkOrder.id, LaserNest.id, LaserNest.unit_part_id, LaserNest.unit_assembly_cleared)
        .all()
    )


def _record_unit_id(
    by_nest: Dict[int, List[int]], seen: Dict[int, set], nest_id: int, unit_part_id: Optional[int]
) -> None:
    if unit_part_id is None or unit_part_id in seen[nest_id]:
        return
    seen[nest_id].add(unit_part_id)
    by_nest[nest_id].append(unit_part_id)


def _unit_ids_by_nest(db: Session, company_id: int, nest_ids: Sequence[int]) -> Dict[int, List[int]]:
    by_nest: Dict[int, List[int]] = defaultdict(list)
    if not nest_ids:
        return by_nest
    tagged = (
        tenant_query(db, LaserNest, company_id)
        .filter(LaserNest.id.in_(list(nest_ids)))
        .with_entities(LaserNest.id, LaserNest.unit_part_id, LaserNest.unit_assembly_cleared)
        .all()
    )
    seen: Dict[int, set] = defaultdict(set)
    skip_ids = set()
    for nest_id, unit_part_id, cleared in tagged:
        if unit_part_id is not None:
            skip_ids.add(nest_id)
            _record_unit_id(by_nest, seen, nest_id, unit_part_id)
        elif cleared:
            skip_ids.add(nest_id)
    remaining = [nest_id for nest_id in nest_ids if nest_id not in skip_ids]
    if not remaining:
        return by_nest
    rows = (
        tenant_query(db, LaserNestPart, company_id)
        .filter(
            LaserNestPart.laser_nest_id.in_(remaining),
            LaserNestPart.unit_part_id.isnot(None),
        )
        .with_entities(LaserNestPart.laser_nest_id, LaserNestPart.unit_part_id)
        .all()
    )
    for nest_id, unit_part_id in rows:
        _record_unit_id(by_nest, seen, nest_id, unit_part_id)
    return by_nest


def _unit_ids_for_nests(db: Session, company_id: int, nests: Sequence[LaserNest]) -> Dict[int, List[int]]:
    """Unit ids from already-loaded ``nest.parts`` when present; otherwise one batched query.

    Shop-floor reads already ``selectinload(LaserNest.parts)`` for the floor parts
    line. Reusing that collection keeps the station queue at one
    ``laser_nest_parts`` read.
    """
    by_nest: Dict[int, List[int]] = defaultdict(list)
    seen: Dict[int, set] = defaultdict(set)
    unloaded_ids: List[int] = []
    for nest in nests:
        if nest.unit_part_id is not None:
            _record_unit_id(by_nest, seen, nest.id, nest.unit_part_id)
            continue
        if getattr(nest, "unit_assembly_cleared", False):
            continue
        if "parts" in sa_inspect(nest).unloaded:
            unloaded_ids.append(nest.id)
            continue
        for link in nest.parts or []:
            if link.company_id != company_id:
                continue
            _record_unit_id(by_nest, seen, nest.id, link.unit_part_id)
    if unloaded_ids:
        for nest_id, unit_ids in _unit_ids_by_nest(db, company_id, unloaded_ids).items():
            for unit_part_id in unit_ids:
                _record_unit_id(by_nest, seen, nest_id, unit_part_id)
    return by_nest


def _fallback_part_id(
    work_order: WorkOrder,
    parents: Dict[int, WorkOrder],
) -> Optional[int]:
    """Parent part, else the job's own part, only for a laser job with a parent or a part."""
    work_order_type = getattr(work_order.work_order_type, "value", work_order.work_order_type)
    if work_order_type != LASER_CUTTING:
        return None
    parent_id = work_order.parent_work_order_id
    if parent_id is not None:
        parent = parents.get(parent_id)
        if parent is not None and parent.part_id is not None:
            return parent.part_id
        if work_order.part_id is not None:
            return work_order.part_id
        return None
    return None


def _load_parents(db: Session, company_id: int, work_orders: Sequence[WorkOrder]) -> Dict[int, WorkOrder]:
    parent_ids = {wo.parent_work_order_id for wo in work_orders if wo.parent_work_order_id is not None}
    if not parent_ids:
        return {}
    rows = tenant_query(db, WorkOrder, company_id).filter(WorkOrder.id.in_(list(parent_ids))).all()
    return {parent.id: parent for parent in rows}


def nest_units_for_work_orders(
    db: Session, company_id: int, work_orders: Sequence[WorkOrder]
) -> Dict[int, List[Dict[str, Any]]]:
    """Batch ``nest_units`` for a page of work orders. Two nest/part reads, never per row."""
    result: Dict[int, List[Dict[str, Any]]] = {wo.id: [] for wo in work_orders}
    if not work_orders:
        return result

    nest_rows = _live_nests_for_work_orders(db, company_id, [wo.id for wo in work_orders])
    nest_ids = [nest_id for _wo_id, nest_id, _unit_id, _cleared in nest_rows]
    units_by_nest = _unit_ids_by_nest(db, company_id, nest_ids)

    unit_ids_by_wo: Dict[int, List[int]] = defaultdict(list)
    seen_by_wo: Dict[int, set] = defaultdict(set)
    fallback_ok: Dict[int, bool] = {wo.id: True for wo in work_orders}
    nests_on_wo: Dict[int, int] = defaultdict(int)
    cleared_on_wo: Dict[int, int] = defaultdict(int)
    for work_order_id, nest_id, nest_unit_id, cleared in nest_rows:
        nests_on_wo[work_order_id] += 1
        if cleared and nest_unit_id is None:
            cleared_on_wo[work_order_id] += 1
            continue
        unit_ids = [nest_unit_id] if nest_unit_id is not None else units_by_nest.get(nest_id, [])
        for unit_part_id in unit_ids:
            if unit_part_id in seen_by_wo[work_order_id]:
                continue
            seen_by_wo[work_order_id].add(unit_part_id)
            unit_ids_by_wo[work_order_id].append(unit_part_id)
    for work_order_id, nest_count in nests_on_wo.items():
        if nest_count and cleared_on_wo[work_order_id] == nest_count:
            fallback_ok[work_order_id] = False

    parents = _load_parents(db, company_id, work_orders)
    fallback_ids = []
    for work_order in work_orders:
        if unit_ids_by_wo.get(work_order.id) or not fallback_ok.get(work_order.id, True):
            continue
        fallback = _fallback_part_id(work_order, parents)
        if fallback is not None:
            fallback_ids.append(fallback)

    parts = _parts_by_id(
        db,
        company_id,
        [unit_id for ids in unit_ids_by_wo.values() for unit_id in ids] + fallback_ids,
    )
    for work_order in work_orders:
        unit_ids = unit_ids_by_wo.get(work_order.id) or []
        if unit_ids:
            result[work_order.id] = _units_from_ids(unit_ids, parts)
            continue
        if not fallback_ok.get(work_order.id, True):
            result[work_order.id] = []
            continue
        fallback = _fallback_part_id(work_order, parents)
        result[work_order.id] = _units_from_ids([fallback], parts) if fallback is not None else []
    return result


def nest_units_for_nests(
    db: Session,
    company_id: int,
    nests: Sequence[LaserNest],
    work_orders_by_id: Optional[Dict[int, WorkOrder]] = None,
) -> Dict[int, List[Dict[str, Any]]]:
    """Batch ``nest_units`` for live nests. Fallback uses each nest's work order."""
    result: Dict[int, List[Dict[str, Any]]] = {nest.id: [] for nest in nests}
    if not nests:
        return result

    units_by_nest = _unit_ids_for_nests(db, company_id, nests)
    work_order_ids = set()
    nest_work_order: Dict[int, Optional[WorkOrder]] = {}
    for nest in nests:
        work_order = None
        operation = getattr(nest, "operation", None)
        if operation is not None:
            work_order = getattr(operation, "work_order", None)
            if work_order is None and operation.work_order_id is not None:
                work_order_ids.add(operation.work_order_id)
        nest_work_order[nest.id] = work_order
        if work_order is not None:
            work_order_ids.add(work_order.id)

    loaded: Dict[int, WorkOrder] = dict(work_orders_by_id or {})
    missing = [wo_id for wo_id in work_order_ids if wo_id not in loaded]
    if missing:
        for work_order in tenant_query(db, WorkOrder, company_id).filter(WorkOrder.id.in_(missing)).all():
            loaded[work_order.id] = work_order

    resolved_orders = []
    for nest in nests:
        work_order = nest_work_order[nest.id]
        if work_order is None:
            operation = getattr(nest, "operation", None)
            if operation is not None and operation.work_order_id is not None:
                work_order = loaded.get(operation.work_order_id)
                nest_work_order[nest.id] = work_order
        if work_order is not None:
            resolved_orders.append(work_order)

    parents = _load_parents(db, company_id, resolved_orders)
    fallback_ids = []
    for nest in nests:
        if units_by_nest.get(nest.id):
            continue
        work_order = nest_work_order[nest.id]
        if work_order is None or getattr(nest, "unit_assembly_cleared", False):
            continue
        fallback = _fallback_part_id(work_order, parents)
        if fallback is not None:
            fallback_ids.append(fallback)

    parts = _parts_by_id(
        db,
        company_id,
        [unit_id for ids in units_by_nest.values() for unit_id in ids] + fallback_ids,
    )
    for nest in nests:
        unit_ids = units_by_nest.get(nest.id) or []
        if unit_ids:
            result[nest.id] = _units_from_ids(unit_ids, parts)
            continue
        work_order = nest_work_order[nest.id]
        if getattr(nest, "unit_assembly_cleared", False):
            result[nest.id] = []
            continue
        fallback = _fallback_part_id(work_order, parents) if work_order is not None else None
        result[nest.id] = _units_from_ids([fallback], parts) if fallback is not None else []
    return result


def attach_work_order_nest_units(db: Session, company_id: int, work_order: WorkOrder) -> None:
    """Inject ``nest_units`` (and header part labels) onto a work-order response object."""
    with db.no_autoflush:
        work_order.part_number = work_order.part.part_number if work_order.part else None
        work_order.part_name = work_order.part.name if work_order.part else None
        work_order.nest_units = nest_units_for_work_orders(db, company_id, [work_order]).get(work_order.id, [])

        nests: List[LaserNest] = []
        for operation in work_order.operations or []:
            nest = active_laser_nest(operation)
            if nest is not None:
                nests.append(nest)
        by_nest = nest_units_for_nests(db, company_id, nests, work_orders_by_id={int(work_order.id): work_order})
        for nest in nests:
            nest.nest_units = by_nest.get(nest.id, [])


def attach_operation_nest_units(db: Session, company_id: int, operations: Sequence[WorkOrderOperation]) -> None:
    """Inject ``nest_units`` onto each live nest of these operations."""
    nests: List[LaserNest] = []
    work_orders: Dict[int, WorkOrder] = {}
    for operation in operations:
        nest = active_laser_nest(operation)
        if nest is None:
            continue
        nests.append(nest)
        work_order = getattr(operation, "work_order", None)
        if work_order is not None:
            work_orders[int(work_order.id)] = work_order
    with db.no_autoflush:
        by_nest = nest_units_for_nests(db, company_id, nests, work_orders_by_id=work_orders)
    for nest in nests:
        nest.nest_units = by_nest.get(nest.id, [])
