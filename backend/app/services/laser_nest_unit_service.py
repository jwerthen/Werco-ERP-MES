"""Office tag for the assembly a laser nest is cutting for (migration 155).

``laser_nests.unit_part_id`` is the stored tag. Import, backfill, nest-part
edits and the office set-assembly verb keep it in sync with
``laser_nest_parts.unit_part_id``. ``laser_nest_packages.unit_part_id`` is the
shared default when every live nest in the package names the same unit.

Reads of ``nest_units`` prefer this column, then parts-row units, then the
Phase 1 parent / own-part fallback.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session, joinedload

from app.db.tenant_filter import tenant_query
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.laser_nest_part import LaserNestPart
from app.models.part import Part
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderType
from app.services.laser_nest_parts_matcher import resolve_unit
from app.services.laser_nest_units_service import nest_unit_dict, nest_units_for_nests

UNIT_NOT_FOUND_DETAIL = "Assembly part not found"
NEST_NOT_FOUND_DETAIL = "Laser nest not found"
PARENT_NOT_FOUND_DETAIL = "Parent work order not found"
PARENT_NOT_PRODUCTION_DETAIL = "A nest work order can only link to a production assembly work order."
PARENT_HAS_LASER_CHILD_DETAIL = (
    "That assembly already has a laser work order. Link this nest package to a parent with no laser child, "
    "or import onto the existing laser job."
)
NOT_STANDALONE_LASER_DETAIL = "Only a standalone laser nest work order can be linked to a parent assembly."
LASER_CUTTING = WorkOrderType.LASER_CUTTING.value


def resolve_live_unit(db: Session, company_id: int, unit_part_id: int) -> Part:
    part = resolve_unit(db, company_id, unit_part_id)
    if part is None:
        raise HTTPException(status_code=404, detail=UNIT_NOT_FOUND_DETAIL)
    return part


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
    if sync_parts_rows:
        rows = tenant_query(db, LaserNestPart, company_id).filter(LaserNestPart.laser_nest_id == nest.id).all()
        for row in rows:
            row.unit_part_id = unit_part_id
    sync_package_unit_part_id(db, nest.package_id, company_id)


def sync_nest_unit_from_parts(db: Session, nest: LaserNest, *, company_id: int) -> None:
    """Copy a unique parts-row unit onto the nest. Leave a mixed nest untagged."""
    unit_ids = {
        row.unit_part_id for row in (nest.parts or []) if row.company_id == company_id and row.unit_part_id is not None
    }
    if not unit_ids:
        loaded = (
            tenant_query(db, LaserNestPart, company_id)
            .filter(LaserNestPart.laser_nest_id == nest.id, LaserNestPart.unit_part_id.isnot(None))
            .with_entities(LaserNestPart.unit_part_id)
            .all()
        )
        unit_ids = {unit_id for (unit_id,) in loaded}
    if len(unit_ids) == 1:
        nest.unit_part_id = next(iter(unit_ids))
    elif nest.unit_part_id is None and not unit_ids:
        nest.unit_part_id = _fallback_unit_for_nest(db, nest, company_id)
    sync_package_unit_part_id(db, nest.package_id, company_id)


def sync_package_unit_part_id(db: Session, package_id: Optional[int], company_id: int) -> None:
    if package_id is None:
        return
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
        sync_package_unit_part_id(db, nest.package_id, company_id)


def list_nests_with_no_assembly(
    db: Session,
    company_id: int,
    *,
    work_order_id: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """Live nests whose resolved ``nest_units`` is empty. Pure read."""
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
    untagged = [nest for nest in nests if not units_by_nest.get(nest.id)]
    total = len(untagged)
    page = untagged[offset : offset + limit]
    items = []
    for nest in page:
        operation = nest.operation
        work_order = operation.work_order if operation is not None else None
        items.append(
            {
                "laser_nest_id": nest.id,
                "nest_name": nest.nest_name,
                "cnc_number": nest.cnc_number,
                "work_order_id": work_order.id if work_order is not None else None,
                "work_order_number": work_order.work_order_number if work_order is not None else None,
                "parent_work_order_id": work_order.parent_work_order_id if work_order is not None else None,
                "unit_part_id": nest.unit_part_id,
                "planned_runs": nest.planned_runs,
                "material": nest.material,
                "thickness": nest.thickness,
            }
        )
    return {"total": total, "limit": limit, "offset": offset, "items": items}


def link_standalone_laser_work_order(
    db: Session,
    *,
    company_id: int,
    work_order: WorkOrder,
    parent_work_order_id: Optional[int],
) -> WorkOrder:
    """Attach or clear a standalone laser WO's parent assembly. Caller audits."""
    work_order_type = getattr(work_order.work_order_type, "value", work_order.work_order_type)
    if work_order_type != LASER_CUTTING:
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
    existing = (
        tenant_query(db, WorkOrder, company_id)
        .filter(
            WorkOrder.parent_work_order_id == parent.id,
            WorkOrder.work_order_type == LASER_CUTTING,
            WorkOrder.is_deleted == False,  # noqa: E712
            WorkOrder.id != work_order.id,
        )
        .first()
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail=PARENT_HAS_LASER_CHILD_DETAIL)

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
            .filter(
                WorkOrderOperation.work_order_id == work_order.id,
                LaserNest.is_deleted == False,  # noqa: E712
                LaserNest.unit_part_id.is_(None),
            )
            .all()
        )
        for nest in nests:
            apply_nest_unit_part_id(db, nest, parent.part_id, company_id=company_id, sync_parts_rows=True)
    return work_order


def nest_unit_payload(db: Session, company_id: int, nest: LaserNest) -> List[Dict[str, Any]]:
    return nest_units_for_nests(db, company_id, [nest]).get(nest.id, [])


def unit_part_summary(part: Optional[Part]) -> Optional[Dict[str, Any]]:
    return nest_unit_dict(part) if part is not None else None
