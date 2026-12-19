"""Live status of the other members of a batch-release group.

Reads ``work_order_batch_members``. Progress comes from
``work_order_operation_progress`` — this module does not invent counts and does
not consult ``parent_work_order_id`` (that column stays the laser-child link).

Pure read: no audit row, no reconcile, no start gate.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional

from sqlalchemy.orm import Session, selectinload

from app.models.work_order import WorkOrder
from app.models.work_order_batch import (
    MEMBER_ROLE_BATCH_CHILD,
    MEMBER_ROLE_UNIT,
    WorkOrderBatchMember,
)
from app.services.work_order_state_service import work_order_operation_progress


def batch_status_for_work_order(db: Session, company_id: int, work_order_id: int) -> Optional[dict]:
    """The batch block for one work order, or ``None`` when it is not a member."""
    return batch_status_for_work_orders(db, company_id, [work_order_id]).get(work_order_id)


def batch_status_for_work_orders(
    db: Session, company_id: int, work_order_ids: Iterable[int]
) -> Dict[int, Optional[dict]]:
    """Batch blocks keyed by work-order id. Missing / non-member ids map to ``None``.

    One membership read, one sibling-member read, and one work-order+operations
    read for the whole id list — safe on the kiosk queue poll.
    """
    ids = sorted({int(work_order_id) for work_order_id in work_order_ids if work_order_id is not None})
    result: Dict[int, Optional[dict]] = {work_order_id: None for work_order_id in ids}
    if not ids:
        return result

    own_rows = (
        db.query(WorkOrderBatchMember)
        .filter(
            WorkOrderBatchMember.company_id == company_id,
            WorkOrderBatchMember.work_order_id.in_(ids),
        )
        .all()
    )
    if not own_rows:
        return result

    batch_ids = sorted({row.batch_id for row in own_rows})
    member_rows = (
        db.query(WorkOrderBatchMember)
        .filter(
            WorkOrderBatchMember.company_id == company_id,
            WorkOrderBatchMember.batch_id.in_(batch_ids),
        )
        .all()
    )
    member_wo_ids = sorted({row.work_order_id for row in member_rows})
    work_orders = (
        db.query(WorkOrder)
        .options(selectinload(WorkOrder.operations))
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.id.in_(member_wo_ids),
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .all()
    )
    work_order_by_id = {work_order.id: work_order for work_order in work_orders}

    members_by_batch: Dict[int, List[WorkOrderBatchMember]] = {batch_id: [] for batch_id in batch_ids}
    for row in member_rows:
        members_by_batch.setdefault(row.batch_id, []).append(row)

    own_by_wo = {row.work_order_id: row for row in own_rows}
    for work_order_id in ids:
        own = own_by_wo.get(work_order_id)
        if own is None:
            continue
        siblings = []
        for member in members_by_batch.get(own.batch_id, []):
            if member.work_order_id == work_order_id:
                continue
            sibling = work_order_by_id.get(member.work_order_id)
            if sibling is None:
                continue
            siblings.append(_member_payload(member, sibling))
        siblings.sort(key=_member_sort_key)
        result[work_order_id] = {
            "batch_id": own.batch_id,
            "member_role": own.member_role,
            "release_group": own.release_group,
            "members": siblings,
        }
    return result


def _member_payload(member: WorkOrderBatchMember, work_order: WorkOrder) -> dict:
    metrics = work_order_operation_progress(work_order)
    status = work_order.status.value if hasattr(work_order.status, "value") else work_order.status
    return {
        "work_order_id": work_order.id,
        "work_order_number": work_order.work_order_number,
        "member_role": member.member_role,
        "release_group": member.release_group,
        "status": status,
        "unit_number": work_order.unit_number,
        "operation_count": metrics["operation_count"],
        "operations_complete": metrics["operations_complete"],
        "operation_progress_percent": metrics["operation_progress_percent"],
    }


def _member_sort_key(payload: dict) -> tuple:
    role_rank = 0 if payload["member_role"] == MEMBER_ROLE_BATCH_CHILD else 1
    group = payload.get("release_group") or ""
    unit = payload.get("unit_number") or ""
    return (role_rank, group, unit, payload["work_order_id"])


# Imported by callers that want the role vocabulary without reaching into the model.
BATCH_MEMBER_ROLES = (MEMBER_ROLE_BATCH_CHILD, MEMBER_ROLE_UNIT)
