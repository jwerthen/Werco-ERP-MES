"""Create the draft work orders a batch release preview planned.

One transaction: one ``work_order_batches`` row, G ``batch_pool`` children, N unit
jobs, one member row per work order, one audit row per work order. ``batch_quantity``
is the request's own N. ``parent_work_order_id`` is left null on every row.

When ``unit_work_order_ids`` is set, the N unit jobs already exist. Create inserts
only the grouped children and the batch, locks those unit rows, and links them as
members. It does not mint duplicate unit work orders. Unworked component steps
that duplicate a grouped child's work are removed from each attached unit so the
unit traveler stays the housing route. A step that already has a production
record refuses the attach.

A set group uses that set part. A flat group uses the first live housing BOM
member of that release group so the ``part_id`` CHECK holds, even when that
member is itself an unrouted set whose make lines became the operations. A
Batch line that already has a released routing or a line work center stays one
operation for that subassembly. Deleted,
inactive, and foreign first members are skipped, matching the preview.
Receipt, backflush and MRP skip ``batch_pool`` either way.
``bom_id`` stays null on a child and is never pinned: a pin would stamp the set
part's active BOM, and a GET reconcile would then rewrite the planned piece counts.
A child part with no released routing still creates: the preview already resolved
the BOM-line work center or the group default, and the synthesized operation has
no process sheet.
"""

from __future__ import annotations

from typing import List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.bom import BOM, BOMItem
from app.models.part import Part
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus, WorkOrderType
from app.models.work_order_batch import (
    MEMBER_ROLE_BATCH_CHILD,
    MEMBER_ROLE_UNIT,
    WorkOrderBatch,
    WorkOrderBatchMember,
)
from app.schemas.batch_release import (
    BatchReleaseCreatedWorkOrder,
    BatchReleaseCreateRequest,
    BatchReleaseCreateResponse,
    BatchReleasePreviewOperation,
    BatchReleasePreviewWorkOrder,
)
from app.services import process_sheet_service
from app.services.audit_service import AuditService
from app.services.batch_release_attach import (
    attaching_existing_units,
    grouped_component_ids,
    load_attachable_units,
    strip_overlapping_unit_operations,
)
from app.services.batch_release_preview import exploded_batch_set_ids, preview_batch_release
from app.services.bom_revision_service import dead_component_reason, tenant_component_parts
from app.services.work_center_type_service import get_work_center_group
from app.services.work_order_process_sheet_service import released_routings_by_part


def create_batch_release(
    db: Session,
    company_id: int,
    body: BatchReleaseCreateRequest,
    *,
    user_id: int,
    audit: AuditService,
) -> BatchReleaseCreateResponse:
    attaching = attaching_existing_units(body.unit_work_order_ids)
    attached_units: List[WorkOrder] = []
    if attaching:
        attached_units = load_attachable_units(db, company_id, body.part_id, body.unit_work_order_ids or [], lock=True)

    planned = preview_batch_release(db, company_id, body)
    children = [row for row in planned.work_orders if row.role == "batch_child"]
    units = [row for row in planned.work_orders if row.role == "unit"]

    resolved_children = []
    for child in children:
        part = _batch_pool_part(db, company_id, planned.part_id, child)
        _assert_child_operations_ready(child)
        resolved_children.append((child, part))

    housing = (
        db.query(Part)
        .filter(Part.id == planned.part_id, Part.company_id == company_id, Part.is_deleted == False)  # noqa: E712
        .first()
    )
    if housing is None:
        raise HTTPException(status_code=404, detail="Part not found")

    batch = WorkOrderBatch(
        company_id=company_id,
        part_id=housing.id,
        batch_quantity=body.batch_quantity,
        customer_po=body.customer_po,
        due_date=body.due_date,
        customer_name=body.customer_name,
        created_by=user_id,
    )
    db.add(batch)
    db.flush()

    created_pairs: List[tuple[WorkOrder, BatchReleaseCreatedWorkOrder]] = []
    for child, part in resolved_children:
        work_order = _insert_header(
            db,
            company_id,
            user_id,
            part_id=part.id,
            work_order_type=WorkOrderType.BATCH_POOL.value,
            quantity_ordered=float(body.batch_quantity),
            sequential_operations=False,
            unit_number=None,
            body=body,
            pin_bom=False,
        )
        _insert_child_operations(db, company_id, work_order, child.operations)
        _add_member(db, company_id, batch.id, work_order.id, MEMBER_ROLE_BATCH_CHILD, child.release_group)
        created_pairs.append((work_order, _created_row(work_order, child, part)))

    if attaching:
        planned_by_id = {unit.work_order_id: unit for unit in units}
        component_ids = grouped_component_ids(children) | exploded_batch_set_ids(db, company_id, housing.id)
        for work_order in attached_units:
            planned_unit = planned_by_id.get(work_order.id)
            if planned_unit is None:
                raise HTTPException(
                    status_code=409, detail="The preview no longer lists every selected unit work order."
                )
            strip_overlapping_unit_operations(db, company_id, work_order, component_ids)
            _add_member(db, company_id, batch.id, work_order.id, MEMBER_ROLE_UNIT, None)
            created_pairs.append((work_order, _created_row(work_order, planned_unit, housing)))
    else:
        housing_routing = released_routings_by_part(db, company_id, [housing.id]).get(housing.id)
        for unit in units:
            work_order = _insert_header(
                db,
                company_id,
                user_id,
                part_id=housing.id,
                work_order_type=WorkOrderType.PRODUCTION.value,
                quantity_ordered=1,
                sequential_operations=True,
                unit_number=unit.unit_number,
                body=body,
                pin_bom=True,
            )
            _insert_housing_operations(db, company_id, work_order, housing_routing)
            _add_member(db, company_id, batch.id, work_order.id, MEMBER_ROLE_UNIT, None)
            created_pairs.append((work_order, _created_row(work_order, unit, housing)))

    db.flush()
    created = [row for _, row in created_pairs]
    # Every insert is flushed before the first audit row. The first log_create
    # takes the global audit-chain lock, held until commit, so nothing here
    # re-reads a work order after that lock is taken.
    attached_ids = {work_order.id for work_order in attached_units}
    for work_order, row in created_pairs:
        extra_data = {
            "source": "batch_release_attach" if work_order.id in attached_ids else "batch_release",
            "batch_id": batch.id,
            "member_role": row.role,
            "release_group": row.release_group,
            "part_number": row.part_number,
            "quantity": float(work_order.quantity_ordered),
            "operation_count": len(row.operations),
        }
        if work_order.id in attached_ids:
            audit.log(
                action=audit.ACTIONS["UPDATE"],
                resource_type="work_order",
                resource_id=work_order.id,
                resource_identifier=work_order.work_order_number,
                description=f"Attached {work_order.work_order_number} to batch {batch.id}",
                extra_data=extra_data,
            )
            continue
        audit.log_create(
            resource_type="work_order",
            resource_id=work_order.id,
            resource_identifier=work_order.work_order_number,
            new_values=work_order,
            extra_data=extra_data,
        )

    return BatchReleaseCreateResponse(
        batch_id=batch.id,
        part_id=planned.part_id,
        part_number=planned.part_number,
        batch_quantity=planned.batch_quantity,
        customer_po=planned.customer_po,
        due_date=planned.due_date,
        customer_name=planned.customer_name,
        work_orders=created,
        warnings=planned.warnings,
    )


def _batch_pool_part(db: Session, company_id: int, housing_part_id: int, child: BatchReleasePreviewWorkOrder) -> Part:
    part_id = child.part_id
    if part_id is None:
        part_id = _flat_group_member_part_id(db, company_id, housing_part_id, child.release_group)
    if part_id is None:
        raise HTTPException(
            status_code=409,
            detail=f"Release group {child.release_group} has no set part to put on a batch-pool work order.",
        )
    part = (
        db.query(Part)
        .filter(Part.id == part_id, Part.company_id == company_id, Part.is_deleted == False)  # noqa: E712
        .first()
    )
    if part is None:
        raise HTTPException(status_code=404, detail="Part not found")
    return part


def _flat_group_member_part_id(
    db: Session, company_id: int, housing_part_id: int, release_group: Optional[str]
) -> Optional[int]:
    """First live housing BOM member of a flat group. Not the first exploded operation part.

    Preview skips deleted, inactive, and foreign components, so create must skip the same
    lines. Taking a dead first member would 404 or stamp a retired part on the child.
    """
    if not release_group:
        return None
    bom = (
        db.query(BOM)
        .filter(
            BOM.part_id == housing_part_id,
            BOM.company_id == company_id,
            BOM.is_active == True,  # noqa: E712
            BOM.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if bom is None:
        return None
    lines = (
        db.query(BOMItem)
        .filter(
            BOMItem.bom_id == bom.id,
            BOMItem.company_id == company_id,
            BOMItem.release_mode == "batch",
            BOMItem.release_group == release_group,
        )
        .order_by(BOMItem.item_number.asc(), BOMItem.id.asc())
        .all()
    )
    parts = tenant_component_parts(db, [line.component_part_id for line in lines], company_id)
    for line in lines:
        if dead_component_reason(parts.get(line.component_part_id)) is None:
            return line.component_part_id
    return None


def _assert_child_operations_ready(child: BatchReleasePreviewWorkOrder) -> None:
    if not child.operations:
        raise HTTPException(
            status_code=409,
            detail=f"Release group {child.release_group} has no operations to create.",
        )
    for operation in child.operations:
        if operation.work_center_id is None:
            raise HTTPException(
                status_code=409,
                detail=f"{operation.part_number or operation.name} has no work center, so the batch child cannot be created.",
            )


def _insert_header(
    db: Session,
    company_id: int,
    user_id: int,
    *,
    part_id: int,
    work_order_type: str,
    quantity_ordered: float,
    sequential_operations: bool,
    unit_number: Optional[str],
    body: BatchReleaseCreateRequest,
    pin_bom: bool,
) -> WorkOrder:
    from app.api.endpoints.work_orders import generate_work_order_number, pin_work_order_bom

    work_order = WorkOrder(
        work_order_number=generate_work_order_number(db, company_id),
        part_id=part_id,
        parent_work_order_id=None,
        work_order_type=work_order_type,
        quantity_ordered=quantity_ordered,
        sequential_operations=sequential_operations,
        unit_number=unit_number,
        customer_po=body.customer_po,
        due_date=body.due_date,
        customer_name=body.customer_name,
        status=WorkOrderStatus.DRAFT,
        created_by=user_id,
        company_id=company_id,
        bom_id=None,
    )
    if pin_bom:
        pin_work_order_bom(db, work_order, company_id)
    db.add(work_order)
    db.flush()
    return work_order


def _insert_child_operations(
    db: Session,
    company_id: int,
    work_order: WorkOrder,
    operations: List[BatchReleasePreviewOperation],
) -> None:
    center_ids = [operation.work_center_id for operation in operations if operation.work_center_id]
    centers = {
        center.id: center
        for center in db.query(WorkCenter)
        .filter(WorkCenter.id.in_(center_ids), WorkCenter.company_id == company_id)
        .all()
    }
    component_ids = [operation.component_part_id for operation in operations if operation.component_part_id]
    routings = released_routings_by_part(db, company_id, component_ids)
    pairs = []
    for operation in operations:
        center = centers.get(operation.work_center_id)
        if center is None:
            raise HTTPException(
                status_code=409, detail="A batch child operation names a work center that is not in this company."
            )
        sheet_id = _first_step_process_sheet_id(routings.get(operation.component_part_id))
        row = WorkOrderOperation(
            work_order_id=work_order.id,
            company_id=company_id,
            work_center_id=center.id,
            sequence=operation.sequence,
            operation_number=str(operation.sequence),
            name=operation.name,
            component_part_id=operation.component_part_id,
            component_quantity=operation.component_quantity or 0,
            status=OperationStatus.PENDING,
            operation_group=get_work_center_group(center),
        )
        db.add(row)
        pairs.append((row, sheet_id))
    db.flush()
    process_sheet_service.snapshot_steps_for_work_order(db, company_id, pairs)


def _first_step_process_sheet_id(routing) -> Optional[int]:
    if routing is None:
        return None
    steps = [step for step in sorted(routing.operations, key=lambda row: row.sequence) if step.is_active]
    if not steps:
        return None
    return steps[0].process_sheet_id


def _insert_housing_operations(db: Session, company_id: int, work_order: WorkOrder, routing) -> None:
    """Copy the housing routing only. Do not walk the housing BOM onto the unit job."""
    if routing is None:
        return
    from app.api.endpoints.work_orders import _is_inspection_operation

    pairs = []
    for step in sorted(routing.operations, key=lambda row: row.sequence):
        if not step.is_active:
            continue
        work_center = step.work_center
        operation = WorkOrderOperation(
            work_order_id=work_order.id,
            company_id=company_id,
            sequence=step.sequence,
            operation_number=step.operation_number or str(step.sequence),
            name=step.name,
            description=step.description,
            work_center_id=step.work_center_id,
            setup_time_hours=step.setup_hours,
            run_time_hours=float(step.run_hours_per_unit or 0),
            setup_instructions=step.setup_instructions,
            run_instructions=step.work_instructions,
            requires_inspection=step.is_inspection_point,
            inspection_type="final" if _is_inspection_operation(step) else None,
            status=OperationStatus.PENDING,
            operation_group=get_work_center_group(work_center) if work_center else None,
        )
        db.add(operation)
        pairs.append((operation, step.process_sheet_id))
    db.flush()
    process_sheet_service.snapshot_steps_for_work_order(db, company_id, pairs)


def _add_member(
    db: Session,
    company_id: int,
    batch_id: int,
    work_order_id: int,
    role: str,
    release_group: Optional[str],
) -> None:
    db.add(
        WorkOrderBatchMember(
            company_id=company_id,
            batch_id=batch_id,
            work_order_id=work_order_id,
            member_role=role,
            release_group=release_group,
        )
    )


def _created_row(
    work_order: WorkOrder, planned: BatchReleasePreviewWorkOrder, part: Part
) -> BatchReleaseCreatedWorkOrder:
    return BatchReleaseCreatedWorkOrder(
        id=work_order.id,
        work_order_number=work_order.work_order_number,
        status=work_order.status.value if hasattr(work_order.status, "value") else str(work_order.status),
        work_order_type=work_order.work_order_type,
        role=planned.role,
        release_group=planned.release_group,
        part_id=part.id,
        part_number=part.part_number,
        quantity_ordered=float(work_order.quantity_ordered),
        sequential_operations=bool(work_order.sequential_operations),
        unit_number=work_order.unit_number,
        work_order_id=work_order.id,
        operations=planned.operations,
    )
