"""Existing draft unit work orders a batch release can attach.

A unit job is attachable when it is this company's live DRAFT production work
order for the housing part, quantity 1, and not already a ``work_order_batch_members``
row. ``batch_pool`` children, released jobs, and jobs of another part stay out.

Create locks the selected rows in id order so two attaches cannot claim the same
unit. Preview reads the same predicate and writes nothing.

A draft created through ``POST /work-orders/`` with the default auto-routing
already carries BOM-component operations, including the BRAKE / ROLL / WELD
work the grouped children now own. Attach removes those unworked overlapping
steps so the unit traveler is not a second copy of the batch children. A step
that already has a production record refuses the attach instead of deleting
that record.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import exists
from sqlalchemy.orm import Session, selectinload

from app.db.tenant_filter import tenant_query
from app.models.part import Part
from app.models.process_sheet import WOOperationStep
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderStatus, WorkOrderType
from app.models.work_order_batch import WorkOrderBatchMember
from app.schemas.batch_release import (
    MAX_BATCH_QUANTITY,
    BatchReleaseEligibleUnit,
    BatchReleaseEligibleUnitsResponse,
    BatchReleasePreviewOperation,
    BatchReleasePreviewWorkOrder,
)
from app.services.operation_action_gates import operation_ids_with_recorded_work
from app.services.work_order_part_change_service import rebuild_blockers

_ELIGIBLE_LIMIT = 200


def attaching_existing_units(unit_work_order_ids: Optional[Sequence[int]]) -> bool:
    return bool(unit_work_order_ids)


def list_eligible_unit_work_orders(
    db: Session,
    company_id: int,
    part_id: int,
    search: Optional[str] = None,
) -> BatchReleaseEligibleUnitsResponse:
    part = _housing_part(db, company_id, part_id)
    query = _eligible_query(db, company_id, part.id)
    needle = (search or "").strip()
    if needle:
        like = f"%{needle}%"
        query = query.filter(
            WorkOrder.work_order_number.ilike(like)
            | WorkOrder.unit_number.ilike(like)
            | WorkOrder.customer_name.ilike(like)
            | WorkOrder.customer_po.ilike(like)
        )
    rows = query.order_by(WorkOrder.work_order_number.asc(), WorkOrder.id.asc()).limit(_ELIGIBLE_LIMIT).all()
    return BatchReleaseEligibleUnitsResponse(
        part_id=part.id,
        part_number=part.part_number,
        work_orders=[_eligible_row(row) for row in rows],
    )


def load_attachable_units(
    db: Session,
    company_id: int,
    part_id: int,
    unit_work_order_ids: Sequence[int],
    *,
    lock: bool,
) -> List[WorkOrder]:
    """The selected unit jobs, in request order, after the attach checks.

    ``lock=True`` takes ``FOR UPDATE`` in ascending id order. Call that only
    inside the create transaction.
    """
    ids = list(unit_work_order_ids)
    if not ids:
        raise HTTPException(status_code=422, detail="Select at least one draft unit work order to attach.")
    if len(ids) > MAX_BATCH_QUANTITY:
        raise HTTPException(
            status_code=422,
            detail=f"Attach at most {MAX_BATCH_QUANTITY} draft unit work orders.",
        )

    query = (
        db.query(WorkOrder)
        .options(selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.work_center))
        .filter(WorkOrder.company_id == company_id, WorkOrder.id.in_(ids), WorkOrder.is_deleted == False)  # noqa: E712
        .order_by(WorkOrder.id.asc())
    )
    if lock:
        query = query.with_for_update()
    found = {row.id: row for row in query.all()}

    missing = [work_order_id for work_order_id in ids if work_order_id not in found]
    if missing:
        raise HTTPException(status_code=404, detail="Work order not found")

    claimed = {
        row.work_order_id
        for row in db.query(WorkOrderBatchMember.work_order_id)
        .filter(
            WorkOrderBatchMember.company_id == company_id,
            WorkOrderBatchMember.work_order_id.in_(ids),
        )
        .all()
    }

    ordered: List[WorkOrder] = []
    for work_order_id in ids:
        work_order = found[work_order_id]
        _assert_attachable(work_order, part_id, claimed)
        ordered.append(work_order)
    return ordered


def grouped_component_ids(children: Sequence[BatchReleasePreviewWorkOrder]) -> set[int]:
    """Component parts named on the grouped children, plus a single-member set header.

    A set inside a multi-line group is exploded onto the child and is not named
    on ``part_id``. Callers union ``exploded_batch_set_ids`` so those set steps
    are treated as overlap too. A Batch subassembly that stayed one operation is
    already named on the child, so attach strips that subassembly and leaves
    unrelated child-BOM leaf steps on the unit.
    """
    ids: set[int] = set()
    for child in children:
        if child.part_id is not None:
            ids.add(child.part_id)
        for operation in child.operations:
            if operation.component_part_id is not None:
                ids.add(operation.component_part_id)
    return ids


def overlapping_unit_operations(work_order: WorkOrder, component_ids: set[int]) -> List[WorkOrderOperation]:
    return [
        operation
        for operation in work_order.operations
        if operation.component_part_id is not None and operation.component_part_id in component_ids
    ]


def assert_overlaps_removable(
    db: Session,
    company_id: int,
    work_order: WorkOrder,
    overlaps: Sequence[WorkOrderOperation],
) -> None:
    if not overlaps:
        return
    recorded = operation_ids_with_recorded_work(db, overlaps, company_id)
    blockers = rebuild_blockers(db, company_id, [operation.id for operation in overlaps])
    if recorded or blockers:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{work_order.work_order_number} already has recorded work on a step the batch children "
                "will perform, so it cannot be attached without deleting that record."
            ),
        )


def strip_overlapping_unit_operations(
    db: Session,
    company_id: int,
    work_order: WorkOrder,
    component_ids: set[int],
) -> List[int]:
    """Drop unworked unit steps the grouped children now own. Returns the removed ids."""
    overlaps = overlapping_unit_operations(work_order, component_ids)
    assert_overlaps_removable(db, company_id, work_order, overlaps)
    if not overlaps:
        return []
    overlap_ids = [operation.id for operation in overlaps]
    if work_order.current_operation_id in overlap_ids:
        work_order.current_operation_id = None
        db.flush()
    for step in tenant_query(db, WOOperationStep, company_id).filter(
        WOOperationStep.work_order_operation_id.in_(overlap_ids)
    ):
        db.delete(step)
    db.flush()
    for operation in overlaps:
        db.delete(operation)
    db.flush()
    db.expire(work_order, ["operations"])
    return overlap_ids


def preview_units_from_existing(
    work_orders: Sequence[WorkOrder],
    part: Part,
    component_ids: set[int],
) -> List[BatchReleasePreviewWorkOrder]:
    hidden = component_ids
    units: List[BatchReleasePreviewWorkOrder] = []
    for work_order in work_orders:
        operations = [
            BatchReleasePreviewOperation(
                name=operation.name,
                part_number=part.part_number,
                component_part_id=operation.component_part_id,
                component_quantity=operation.component_quantity,
                work_center_id=operation.work_center_id,
                work_center_name=operation.work_center.name if operation.work_center is not None else None,
                sequence=operation.sequence,
            )
            for operation in sorted(work_order.operations, key=lambda row: (row.sequence, row.id))
            if operation.component_part_id is None or operation.component_part_id not in hidden
        ]
        units.append(
            BatchReleasePreviewWorkOrder(
                role="unit",
                release_group=None,
                part_id=part.id,
                part_number=part.part_number,
                quantity_ordered=1,
                sequential_operations=bool(work_order.sequential_operations),
                unit_number=work_order.unit_number,
                work_order_id=work_order.id,
                work_order_number=work_order.work_order_number,
                operations=operations,
            )
        )
    return units


def _housing_part(db: Session, company_id: int, part_id: int) -> Part:
    part = (
        db.query(Part)
        .filter(Part.id == part_id, Part.company_id == company_id, Part.is_deleted == False)  # noqa: E712
        .first()
    )
    if part is None:
        raise HTTPException(status_code=404, detail="Part not found")
    return part


def _eligible_query(db: Session, company_id: int, part_id: int):
    already_batched = exists().where(
        WorkOrderBatchMember.work_order_id == WorkOrder.id,
        WorkOrderBatchMember.company_id == company_id,
    )
    return db.query(WorkOrder).filter(
        WorkOrder.company_id == company_id,
        WorkOrder.part_id == part_id,
        WorkOrder.is_deleted == False,  # noqa: E712
        WorkOrder.status == WorkOrderStatus.DRAFT,
        WorkOrder.work_order_type == WorkOrderType.PRODUCTION.value,
        WorkOrder.quantity_ordered == 1,
        ~already_batched,
    )


def _eligible_row(work_order: WorkOrder) -> BatchReleaseEligibleUnit:
    return BatchReleaseEligibleUnit(
        id=work_order.id,
        work_order_number=work_order.work_order_number,
        unit_number=work_order.unit_number,
        customer_name=work_order.customer_name,
        customer_po=work_order.customer_po,
        quantity_ordered=float(work_order.quantity_ordered),
        status=work_order.status.value if hasattr(work_order.status, "value") else str(work_order.status),
        work_order_type=work_order.work_order_type,
        part_id=work_order.part_id,
    )


def _assert_attachable(work_order: WorkOrder, part_id: int, claimed: set) -> None:
    label = work_order.work_order_number
    if work_order.work_order_type == WorkOrderType.BATCH_POOL.value:
        raise HTTPException(
            status_code=409,
            detail=f"{label} is a batch-pool child and cannot be attached as a unit job.",
        )
    if work_order.work_order_type != WorkOrderType.PRODUCTION.value:
        raise HTTPException(
            status_code=409,
            detail=f"{label} is not a production unit work order.",
        )
    status = work_order.status.value if hasattr(work_order.status, "value") else str(work_order.status)
    if work_order.status != WorkOrderStatus.DRAFT:
        raise HTTPException(
            status_code=409,
            detail=f"{label} is {status}, so it cannot be attached. Attach draft unit work orders only.",
        )
    if work_order.part_id != part_id:
        raise HTTPException(
            status_code=409,
            detail=f"{label} is not a work order for this assembly part.",
        )
    if float(work_order.quantity_ordered) != 1:
        raise HTTPException(
            status_code=409,
            detail=f"{label} has quantity {work_order.quantity_ordered:g}, and a unit job must be quantity 1.",
        )
    if work_order.id in claimed:
        raise HTTPException(
            status_code=409,
            detail=f"{label} is already in a batch.",
        )
