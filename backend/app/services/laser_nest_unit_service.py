"""Office tag for the assembly a laser nest is cutting for (migration 155).

``laser_nests.unit_part_id`` is the stored tag. Import, backfill, nest-part
edits and the office set-assembly verb keep it in sync with
``laser_nest_parts.unit_part_id``. ``laser_nest_packages.unit_part_id`` is the
shared default when every live nest in the package names the same unit.

The office set-assembly verb tags every live nest on the nest's laser-cutting
work order, so one job carries one assembly. Reads of ``nest_units`` prefer
this column, then parts-row units, then the Phase 1 parent / own-part fallback.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import HTTPException
from sqlalchemy import exists
from sqlalchemy.orm import Session, aliased, joinedload

from app.db.locks import acquire_generator_lock
from app.db.tenant_filter import tenant_query
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.laser_nest_part import LaserNestPart
from app.models.part import Part
from app.models.work_order import (
    TERMINAL_WORK_ORDER_STATUSES,
    WorkOrder,
    WorkOrderOperation,
    WorkOrderType,
)
from app.services.bom_component_scope import part_is_component_of_active_bom
from app.services.laser_nest_parts_matcher import resolve_unit
from app.services.laser_nest_units_service import nest_unit_dict, nest_units_for_nests

UNIT_NOT_FOUND_DETAIL = "Assembly part not found"
UNIT_IS_SUB_ASSEMBLY_DETAIL = "Pick the main assembly. That part is a sub-assembly on an active bill of materials."
NEST_NOT_FOUND_DETAIL = "Laser nest not found"
PARENT_NOT_FOUND_DETAIL = "Parent work order not found"
PARENT_NOT_PRODUCTION_DETAIL = "A nest work order can only link to a production assembly work order."
PARENT_HAS_LASER_CHILD_DETAIL = (
    "That assembly already has a laser work order. Link this nest package to a parent with no laser child, "
    "or import onto the existing laser job."
)
NOT_STANDALONE_LASER_DETAIL = "Only a standalone laser nest work order can be linked to a parent assembly."
PARENT_TERMINAL_DETAIL = "cannot add or replace nests on a work order in terminal status '{status}'"
LASER_CUTTING = WorkOrderType.LASER_CUTTING.value


def resolve_live_unit(db: Session, company_id: int, unit_part_id: int) -> Part:
    part = resolve_unit(db, company_id, unit_part_id)
    if part is None:
        raise HTTPException(status_code=404, detail=UNIT_NOT_FOUND_DETAIL)
    return part


def assert_office_unit_is_main_assembly(db: Session, company_id: int, unit_part_id: Optional[int]) -> None:
    """Office nest tags name a main assembly. Clearing stays allowed.

    A newly assigned ``unit_part_id`` that is a component of any active,
    non-deleted BOM of this company is refused 400. Import, backfill and
    parts-row matching keep their own unit resolution and do not call this.
    """
    if unit_part_id is None:
        return
    resolve_live_unit(db, company_id, unit_part_id)
    if part_is_component_of_active_bom(db, company_id, unit_part_id):
        raise HTTPException(status_code=400, detail=UNIT_IS_SUB_ASSEMBLY_DETAIL)


def apply_nest_unit_part_id(
    db: Session,
    nest: LaserNest,
    unit_part_id: Optional[int],
    *,
    company_id: int,
    sync_parts_rows: bool = True,
) -> None:
    """Write the nest tag. Optionally stamp every parts row to the same unit."""
    if unit_part_id is not None:
        resolve_live_unit(db, company_id, unit_part_id)
    nest.unit_part_id = unit_part_id
    nest.unit_assembly_cleared = unit_part_id is None
    if sync_parts_rows:
        rows = tenant_query(db, LaserNestPart, company_id).filter(LaserNestPart.laser_nest_id == nest.id).all()
        for row in rows:
            row.unit_part_id = unit_part_id
    sync_package_unit_part_id(db, nest.package_id, company_id)


def _work_order_for_nest(db: Session, nest: LaserNest, company_id: int) -> Optional[WorkOrder]:
    operation = nest.operation
    if operation is None and nest.work_order_operation_id is not None:
        operation = (
            tenant_query(db, WorkOrderOperation, company_id)
            .filter(WorkOrderOperation.id == nest.work_order_operation_id)
            .first()
        )
    if operation is None:
        return None
    work_order = operation.work_order
    if work_order is None:
        work_order = tenant_query(db, WorkOrder, company_id).filter(WorkOrder.id == operation.work_order_id).first()
    return work_order


def live_nests_for_work_order(db: Session, company_id: int, work_order_id: int) -> List[LaserNest]:
    """Live nests on one work order, oldest id first."""
    return (
        tenant_query(db, LaserNest, company_id)
        .join(
            WorkOrderOperation,
            (WorkOrderOperation.id == LaserNest.work_order_operation_id)
            & (WorkOrderOperation.company_id == company_id),
        )
        .options(joinedload(LaserNest.parts), joinedload(LaserNest.operation))
        .filter(
            WorkOrderOperation.work_order_id == work_order_id,
            LaserNest.is_deleted == False,  # noqa: E712
        )
        .order_by(LaserNest.id.asc())
        .all()
    )


def apply_laser_work_order_unit_part_id(
    db: Session,
    nest: LaserNest,
    unit_part_id: Optional[int],
    *,
    company_id: int,
) -> List[Tuple[LaserNest, Optional[int], bool]]:
    """Tag every live nest on this nest's laser work order with one assembly.

    A nest with no work order is tagged alone. Classic laser children keep
    their parent link; the office tag is what ``nest_units`` then prefers.
    Returns ``(nest, old_unit_part_id, old_cleared)`` for each nest written.
    """
    work_order = _work_order_for_nest(db, nest, company_id)
    work_order_type = getattr(
        getattr(work_order, "work_order_type", None), "value", getattr(work_order, "work_order_type", None)
    )
    if work_order is not None and work_order_type == LASER_CUTTING:
        targets = live_nests_for_work_order(db, company_id, work_order.id)
        if not any(target.id == nest.id for target in targets):
            targets = [nest, *targets]
    else:
        targets = [nest]
    written: List[Tuple[LaserNest, Optional[int], bool]] = []
    for target in targets:
        old_unit = target.unit_part_id
        old_cleared = bool(target.unit_assembly_cleared)
        apply_nest_unit_part_id(db, target, unit_part_id, company_id=company_id, sync_parts_rows=True)
        written.append((target, old_unit, old_cleared))
    return written


def _parts_unit_ids(db: Session, nest: LaserNest, company_id: int) -> set:
    unit_ids = {
        row.unit_part_id for row in (nest.parts or []) if row.company_id == company_id and row.unit_part_id is not None
    }
    if unit_ids:
        return unit_ids
    loaded = (
        tenant_query(db, LaserNestPart, company_id)
        .filter(LaserNestPart.laser_nest_id == nest.id, LaserNestPart.unit_part_id.isnot(None))
        .with_entities(LaserNestPart.unit_part_id)
        .all()
    )
    return {unit_id for (unit_id,) in loaded}


def sync_nest_unit_from_parts(db: Session, nest: LaserNest, *, company_id: int) -> None:
    """Copy a unique parts-row unit onto an untagged nest. Never overwrite an office tag."""
    if nest.unit_part_id is not None:
        sync_package_unit_part_id(db, nest.package_id, company_id)
        return
    unit_ids = _parts_unit_ids(db, nest, company_id)
    if len(unit_ids) == 1:
        nest.unit_part_id = next(iter(unit_ids))
        nest.unit_assembly_cleared = False
    elif not unit_ids and not nest.unit_assembly_cleared:
        nest.unit_part_id = _fallback_unit_for_nest(db, nest, company_id)
    sync_package_unit_part_id(db, nest.package_id, company_id)


def sync_package_unit_part_id(db: Session, package_id: Optional[int], company_id: int) -> None:
    if package_id is None:
        return
    # The nest tags this read uses may still be pending in the session.
    db.flush()
    package = tenant_query(db, LaserNestPackage, company_id).filter(LaserNestPackage.id == package_id).first()
    if package is None:
        return
    unit_ids = {
        unit_id
        for (unit_id,) in tenant_query(db, LaserNest, company_id)
        .filter(
            LaserNest.package_id == package_id,
            LaserNest.is_deleted == False,  # noqa: E712
            LaserNest.unit_part_id.isnot(None),
        )
        .with_entities(LaserNest.unit_part_id)
        .all()
    }
    package.unit_part_id = next(iter(unit_ids)) if len(unit_ids) == 1 else None


def _fallback_unit_for_nest(db: Session, nest: LaserNest, company_id: int) -> Optional[int]:
    operation = nest.operation
    if operation is None and nest.work_order_operation_id is not None:
        operation = (
            tenant_query(db, WorkOrderOperation, company_id)
            .filter(WorkOrderOperation.id == nest.work_order_operation_id)
            .first()
        )
    if operation is None:
        return None
    work_order = operation.work_order
    if work_order is None:
        work_order = tenant_query(db, WorkOrder, company_id).filter(WorkOrder.id == operation.work_order_id).first()
    if work_order is None:
        return None
    work_order_type = getattr(work_order.work_order_type, "value", work_order.work_order_type)
    if work_order_type != LASER_CUTTING:
        return None
    if work_order.parent_work_order_id is not None:
        parent = tenant_query(db, WorkOrder, company_id).filter(WorkOrder.id == work_order.parent_work_order_id).first()
        if parent is not None and parent.part_id is not None:
            return parent.part_id
    return work_order.part_id


def stamp_imported_nest_unit(
    db: Session,
    nest: LaserNest,
    *,
    company_id: int,
    unit_part_id: Optional[int],
    parent_work_order: Optional[WorkOrder] = None,
) -> None:
    """Set the nest tag after import: planner pick, then parts rows, then parent part."""
    chosen = unit_part_id
    if chosen is None:
        sync_nest_unit_from_parts(db, nest, company_id=company_id)
        if nest.unit_part_id is not None:
            return
        if parent_work_order is not None and parent_work_order.part_id is not None:
            chosen = parent_work_order.part_id
    if chosen is not None:
        apply_nest_unit_part_id(db, nest, chosen, company_id=company_id, sync_parts_rows=False)
        if nest.parts:
            for row in nest.parts:
                if row.unit_part_id is None:
                    row.unit_part_id = chosen
        nest.unit_assembly_cleared = False
        sync_package_unit_part_id(db, nest.package_id, company_id)


def resolve_parent_assembly_for_link(
    db: Session,
    *,
    company_id: int,
    parent_work_order_id: int,
    linking_work_order_id: Optional[int] = None,
) -> WorkOrder:
    """Load a production parent that can take a standalone laser child. Takes the child-create lock."""
    parent = (
        tenant_query(db, WorkOrder, company_id)
        .filter(WorkOrder.id == parent_work_order_id, WorkOrder.is_deleted == False)  # noqa: E712
        .first()
    )
    if parent is None:
        raise HTTPException(status_code=404, detail=PARENT_NOT_FOUND_DETAIL)
    parent_type = getattr(parent.work_order_type, "value", parent.work_order_type)
    if parent_type == LASER_CUTTING or parent.part_id is None:
        raise HTTPException(status_code=409, detail=PARENT_NOT_PRODUCTION_DETAIL)
    parent_status = getattr(parent.status, "value", parent.status)
    if parent.status in TERMINAL_WORK_ORDER_STATUSES:
        raise HTTPException(status_code=409, detail=PARENT_TERMINAL_DETAIL.format(status=parent_status))
    acquire_generator_lock(db, f"laser_child_work_order:{parent.id}", company_id)
    existing_filters = [
        WorkOrder.parent_work_order_id == parent.id,
        WorkOrder.work_order_type == LASER_CUTTING,
        WorkOrder.is_deleted == False,  # noqa: E712
    ]
    if linking_work_order_id is not None:
        existing_filters.append(WorkOrder.id != linking_work_order_id)
    existing = tenant_query(db, WorkOrder, company_id).filter(*existing_filters).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail=PARENT_HAS_LASER_CHILD_DETAIL)
    return parent


def apply_eligible_laser_parent_filter(query, db: Session, *, company_id: int, linking_work_order_id: int):
    """Narrow a work-order list to parents ``resolve_parent_assembly_for_link`` would accept.

    Same rules as the link verb: live, same company, not laser-cutting, has a part,
    not terminal, and no other live laser child. The linking job's current parent
    stays eligible because that child is excluded from the occupancy check.
    """
    linking = (
        tenant_query(db, WorkOrder, company_id)
        .filter(WorkOrder.id == linking_work_order_id, WorkOrder.is_deleted == False)  # noqa: E712
        .first()
    )
    if linking is None:
        raise HTTPException(status_code=404, detail="Work order not found")
    laser_child = aliased(WorkOrder)
    occupied = exists().where(
        laser_child.company_id == company_id,
        laser_child.is_deleted == False,  # noqa: E712
        laser_child.work_order_type == LASER_CUTTING,
        laser_child.parent_work_order_id == WorkOrder.id,
        laser_child.id != linking_work_order_id,
    )
    return query.filter(
        WorkOrder.id != linking_work_order_id,
        WorkOrder.part_id.isnot(None),
        WorkOrder.work_order_type != LASER_CUTTING,
        WorkOrder.status.notin_(TERMINAL_WORK_ORDER_STATUSES),
        ~occupied,
    )


def _sheet_label(nest: LaserNest) -> Optional[str]:
    parts = [part for part in (nest.material, nest.thickness, nest.sheet_size) if part]
    return " ".join(parts) if parts else None


def _sheet_summary(nests: Sequence[LaserNest]) -> Optional[str]:
    labels: List[str] = []
    seen = set()
    for nest in nests:
        label = _sheet_label(nest)
        if label and label not in seen:
            seen.add(label)
            labels.append(label)
    if not labels:
        return None
    if len(labels) == 1:
        return labels[0]
    return f"{len(labels)} sheets: " + ", ".join(labels)


def _program_payload(nest: LaserNest) -> Dict[str, Any]:
    return {
        "laser_nest_id": nest.id,
        "nest_name": nest.nest_name,
        "cnc_number": nest.cnc_number,
        "unit_part_id": nest.unit_part_id,
        "planned_runs": nest.planned_runs,
        "material": nest.material,
        "thickness": nest.thickness,
        "sheet_size": nest.sheet_size,
    }


def list_nests_with_no_assembly(
    db: Session,
    company_id: int,
    *,
    work_order_id: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """Laser nest work orders that still have a live nest with empty ``nest_units``.

    One row per work order. ``programs`` lists every live nest on that job.
    Pure read. ``total`` is the number of work orders, not nests.
    """
    query = (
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
        .options(joinedload(LaserNest.operation).joinedload(WorkOrderOperation.work_order), joinedload(LaserNest.parts))
        .filter(
            LaserNest.is_deleted == False,  # noqa: E712
            WorkOrder.is_deleted == False,  # noqa: E712
        )
    )
    if work_order_id is not None:
        query = query.filter(WorkOrder.id == work_order_id)
    nests = query.order_by(LaserNest.id.desc()).all()
    units_by_nest = nest_units_for_nests(db, company_id, nests)
    untagged_ids = {nest.id for nest in nests if not units_by_nest.get(nest.id)}
    grouped: OrderedDict[Any, List[LaserNest]] = OrderedDict()
    work_orders: Dict[Any, Optional[WorkOrder]] = {}
    for nest in nests:
        operation = nest.operation
        work_order = operation.work_order if operation is not None else None
        key: Any = work_order.id if work_order is not None else f"nest:{nest.id}"
        grouped.setdefault(key, []).append(nest)
        work_orders[key] = work_order
    jobs = []
    for key, job_nests in grouped.items():
        if not any(nest.id in untagged_ids for nest in job_nests):
            continue
        job_nests_sorted = sorted(job_nests, key=lambda nest: nest.id)
        representative = next(nest for nest in job_nests_sorted if nest.id in untagged_ids)
        work_order = work_orders[key]
        jobs.append(
            {
                "laser_nest_id": representative.id,
                "work_order_id": work_order.id if work_order is not None else None,
                "work_order_number": work_order.work_order_number if work_order is not None else None,
                "parent_work_order_id": work_order.parent_work_order_id if work_order is not None else None,
                "nest_count": len(job_nests_sorted),
                "untagged_count": sum(1 for nest in job_nests_sorted if nest.id in untagged_ids),
                "total_planned_runs": sum(nest.planned_runs or 0 for nest in job_nests_sorted),
                "sheet_summary": _sheet_summary(job_nests_sorted),
                "programs": [_program_payload(nest) for nest in job_nests_sorted],
            }
        )
    total = len(jobs)
    page = jobs[offset : offset + limit]
    return {"total": total, "limit": limit, "offset": offset, "items": page}


def link_standalone_laser_work_order(
    db: Session,
    *,
    company_id: int,
    work_order: WorkOrder,
    parent_work_order_id: Optional[int],
) -> WorkOrder:
    """Attach or clear a standalone laser WO's parent assembly. Caller audits."""
    work_order_type = getattr(work_order.work_order_type, "value", work_order.work_order_type)
    if work_order_type != LASER_CUTTING or work_order.part_id is not None:
        raise HTTPException(status_code=409, detail=NOT_STANDALONE_LASER_DETAIL)
    if parent_work_order_id is None:
        work_order.parent_work_order_id = None
        package = (
            tenant_query(db, LaserNestPackage, company_id)
            .filter(LaserNestPackage.child_work_order_id == work_order.id)
            .first()
        )
        if package is not None:
            package.parent_work_order_id = None
        return work_order

    parent = resolve_parent_assembly_for_link(
        db,
        company_id=company_id,
        parent_work_order_id=parent_work_order_id,
        linking_work_order_id=work_order.id,
    )

    work_order.parent_work_order_id = parent.id
    package = (
        tenant_query(db, LaserNestPackage, company_id)
        .filter(LaserNestPackage.child_work_order_id == work_order.id)
        .first()
    )
    if package is not None:
        package.parent_work_order_id = parent.id
    if parent.part_id is not None:
        nests = (
            tenant_query(db, LaserNest, company_id)
            .join(
                WorkOrderOperation,
                (WorkOrderOperation.id == LaserNest.work_order_operation_id)
                & (WorkOrderOperation.company_id == company_id),
            )
            .options(joinedload(LaserNest.parts))
            .filter(
                WorkOrderOperation.work_order_id == work_order.id,
                LaserNest.is_deleted == False,  # noqa: E712
                LaserNest.unit_part_id.is_(None),
            )
            .all()
        )
        for nest in nests:
            if nest.unit_assembly_cleared:
                continue
            unit_ids = _parts_unit_ids(db, nest, company_id)
            if len(unit_ids) > 1:
                continue
            if len(unit_ids) == 1:
                nest.unit_part_id = next(iter(unit_ids))
                nest.unit_assembly_cleared = False
                sync_package_unit_part_id(db, nest.package_id, company_id)
                continue
            apply_nest_unit_part_id(db, nest, parent.part_id, company_id=company_id, sync_parts_rows=False)
            rows = tenant_query(db, LaserNestPart, company_id).filter(LaserNestPart.laser_nest_id == nest.id).all()
            for row in rows:
                if row.unit_part_id is None:
                    row.unit_part_id = parent.part_id
    return work_order


def nest_unit_payload(db: Session, company_id: int, nest: LaserNest) -> List[Dict[str, Any]]:
    return nest_units_for_nests(db, company_id, [nest]).get(nest.id, [])


def unit_part_summary(part: Optional[Part]) -> Optional[Dict[str, Any]]:
    return nest_unit_dict(part) if part is not None else None
