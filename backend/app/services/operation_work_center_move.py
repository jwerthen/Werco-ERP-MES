"""Moving a work-order operation to another work center -- ONE implementation.

Two doors move operations between machines from the office:

* ``PUT /work-orders/operations/{id}`` with ``work_center_id`` (one step: the routing editor's
  Edit dialog, the dispatch board), and
* ``POST /work-orders/{id}/operations/move-work-center`` (every listed step of one work order at
  once -- e.g. sending all of a weld unit's remaining steps to another fit-up station).

Both read their eligibility rule and perform the move through this module, so "which steps may
move, and what a move rewrites" cannot drift between them. The callers own what differs: request
parsing, the dispatch-order lock (taken FIRST, before any read the notice snapshot compares
against), the before/after dispatch notice, the audit rows and the commit.

Pure with respect to the session: nothing here flushes or commits.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrderOperation
from app.services import dispatch_service
from app.services.operation_action_gates import MSG_OPERATION_SKIPPED
from app.services.work_center_type_service import get_work_center_group

MSG_CLOCK_OUT_BEFORE_MOVE = "Clock out before moving the operation to another work center"
MSG_COMPLETED_CANNOT_MOVE = "Completed operations cannot be moved to another work center"
MSG_WORK_CENTER_NOT_FOUND = "Work center not found"


def operation_move_blocker(db: Session, operation: WorkOrderOperation, company_id: int) -> Optional[str]:
    """Why ``operation`` may not change work center right now, or ``None`` when it may.

    * SKIPPED -- off the route; nothing edits it until it is restored (``/unskip``).
    * ANY open time entry -- someone is clocked in, and their session is bound to the old
      machine; they clock out first.
    * COMPLETE -- a finished run's labor history belongs to the machine it actually ran on;
      rewriting it would falsify utilization and traceability records.

    The operation's IN_PROGRESS status is deliberately NOT a reason (owner decision
    2026-12-14): a partly run nest that everyone clocked out of must be movable to another
    machine. Nothing historical is rewritten -- each time entry keeps the ``work_center_id``
    it was clocked in at, so the runs already made stay attributed to the machine that made
    them; only the remaining work moves. The rule is the one the dispatch board renders
    (``dispatch_service.operation_ids_with_open_time_entries``), so the two cannot disagree.
    """
    if operation.status == OperationStatus.SKIPPED:
        return MSG_OPERATION_SKIPPED
    if operation.status == OperationStatus.COMPLETE:
        return MSG_COMPLETED_CANNOT_MOVE
    if dispatch_service.operation_ids_with_open_time_entries(db, company_id, [operation.id]):
        return MSG_CLOCK_OUT_BEFORE_MOVE
    return None


def load_target_work_center(db: Session, work_center_id: int, company_id: int) -> Optional[WorkCenter]:
    """The ACTIVE work center ``work_center_id`` in this company, or ``None`` (callers answer 404)."""
    return (
        db.query(WorkCenter)
        .filter(
            WorkCenter.id == work_center_id,
            WorkCenter.company_id == company_id,
            WorkCenter.is_active == True,  # noqa: E712
        )
        .first()
    )


def apply_work_center_move(operation: WorkOrderOperation, new_work_center: WorkCenter) -> int:
    """Re-point ``operation`` at ``new_work_center``; returns the work center it left.

    The manual dispatch rank is scoped to the column it was ranked in, so it is cleared (the
    step lands unranked at the tail of the new column -- under the work-order plan, at the bottom
    of its own work order's block there). The derived ``operation_group`` follows the new work
    center, as at creation. Callers have already checked :func:`operation_move_blocker`.
    """
    old_work_center_id = operation.work_center_id
    # Compares against the CURRENT work center, so it runs before the reassignment.
    dispatch_service.clear_run_order_on_move(operation, new_work_center.id)
    operation.work_center_id = new_work_center.id
    operation.operation_group = get_work_center_group(new_work_center)
    return old_work_center_id
