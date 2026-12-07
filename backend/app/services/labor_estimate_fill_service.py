"""Labor AI estimate fill: blank operation estimates filled (and learned ones refreshed) from history.

Spec section 6. A narrow, NAMED routing-change exception (owner ruling 2026-12-05 #3): the
system actor may write ``setup_time_hours`` / ``run_time_hours`` on any non-complete
operation, released work orders included, but only zero -> learned (fill) or learned ->
learned (refresh), and every write carries a required audit row with its reason and basis.
No API token, agent or badge can call it or choose its values: it runs only from the sweep,
the nightly pass and two route hooks (laser-nest package import and manual nest add). A
caller of those two routes -- a full API token included, through the MCP tools
``import_laser_nest_package`` / ``add_laser_nest`` -- can trigger the hook, but the values come
from the learned standards alone and every write is audited as Labor AI (with
``triggered_by_user_id``), never as the caller.

Each operation is its own savepoint: write, ``flush()`` (so a concurrent person's edit
surfaces as ``StaleDataError`` and is skipped), then the REQUIRED audit row (an
``AuditWriteError`` rolls back that one operation). Labor AI never zeroes an estimate.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.models.time_entry import TimeEntry
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation
from app.services.audit_service import AuditWriteError
from app.services.labor_ai_audit import LaborAiAudit
from app.services.labor_ai_settings_service import get_settings
from app.services.labor_ai_types import OperationContext, ResolvedStandard
from app.services.labor_samples import canonical_thickness, operation_contexts_for, program_key
from app.services.labor_standards_service import StandardsIndex, expected_hours
from app.services.laser_nest_text import normalize_material, normalize_sheet_size
from app.services.work_order_state_service import TERMINAL_WO_STATUSES, operation_target_quantity

logger = logging.getLogger(__name__)

FILL_ACTION = "labor_ai_estimate_fill"
REFRESH_ACTION = "labor_ai_estimate_refresh"
FILL_REASON = "Labor AI filled a blank estimate from learned history"
REFRESH_REASON = "Labor AI refreshed a learned estimate from newer history"
ROUTING_CHANGE_EXCEPTION = "labor_ai_estimate_fill"
REFRESH_MIN_RELATIVE = 0.10
REFRESH_MIN_HOURS = 0.01
RECENT_FILL_WINDOW = timedelta(days=2)
INELIGIBLE_OPERATION_STATUSES = {OperationStatus.COMPLETE.value, "skipped"}
REFRESH_STATUSES = {OperationStatus.PENDING.value, OperationStatus.READY.value}
ESTIMATE_FIELDS = ("setup_time_hours", "run_time_hours", "run_time_per_piece")


@dataclass
class FillResult:
    filled: int = 0
    refreshed: int = 0
    skipped_no_standard: int = 0
    skipped_stale: int = 0
    skipped_audit: int = 0
    skipped_ineligible: int = 0
    disabled: bool = False
    operation_ids: List[int] = field(default_factory=list)

    def merge(self, other: "FillResult") -> "FillResult":
        for name in (
            "filled",
            "refreshed",
            "skipped_no_standard",
            "skipped_stale",
            "skipped_audit",
            "skipped_ineligible",
        ):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.operation_ids.extend(other.operation_ids)
        self.disabled = self.disabled or other.disabled
        return self

    def as_summary(self) -> Dict[str, Any]:
        return {
            "filled": self.filled,
            "refreshed": self.refreshed,
            "skipped_no_standard": self.skipped_no_standard,
            "skipped_stale": self.skipped_stale,
            "skipped_audit": self.skipped_audit,
            "skipped_ineligible": self.skipped_ineligible,
            "disabled": self.disabled,
        }


def _status(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


def _zero(value: Any) -> bool:
    try:
        return value is None or float(value) == 0.0
    except (TypeError, ValueError):
        return False


def _work_order_open(wo: Optional[WorkOrder]) -> bool:
    return wo is not None and not wo.is_deleted and wo.status not in TERMINAL_WO_STATUSES


def fill_eligible(op: WorkOrderOperation, wo: Optional[WorkOrder]) -> bool:
    """Spec 6.1 minus the settings and standard gates: open, never estimated, all-blank."""
    return (
        _status(op.status) not in INELIGIBLE_OPERATION_STATUSES
        and _work_order_open(wo)
        and op.estimate_source is None
        and all(_zero(getattr(op, name)) for name in ESTIMATE_FIELDS)
    )


def _values(resolved: ResolvedStandard, units: float) -> Optional[Dict[str, float]]:
    run = expected_hours(resolved, units, include_setup=False)
    if run is None or run <= 0:
        return None
    setup = (
        round(float(resolved.setup_hours_median), 4)
        if resolved.n_setup_jobs >= 2 and resolved.setup_hours_median
        else 0.0
    )
    return {"run_time_hours": round(run, 4), "setup_time_hours": setup}


NEST_KINDS = ("laser_program", "laser_file")


def _jobs(n: int) -> str:
    return f"{n} {'job' if n == 1 else 'jobs'}"


def _nest_has_history(index: StandardsIndex, ctx: Optional[OperationContext]) -> bool:
    """Does the nest's OWN key have a stored row (it has run, but too little or too inconsistently
    to pass the fill gate)?"""
    key = program_key(ctx) if ctx is not None else None
    return key is not None and index.get(key.kind, key.key_text) is not None


def _basis(
    resolved: ResolvedStandard, ctx: Optional[OperationContext] = None, *, nest_has_history: bool = False
) -> str:
    """``estimate_basis``: which history the estimate came from, said honestly.

    A laser nest without a usable history of its own is estimated from its sheet size at that
    laser (owner ruling A, 2026-12-07: scheduling only, never judging), and the basis says why:
    ``Estimated from A36 · 0.188 · 120 x 72 on Laser 2 (5 jobs) — this nest has not run yet``,
    or ``… — too little consistent history on this nest`` when its own key exists but does not
    pass the fill gate.
    """
    if resolved.key_kind == "laser_sheet_wc" and ctx is not None:
        sheet = " · ".join(
            part
            for part in (
                normalize_material(ctx.material),
                canonical_thickness(ctx.thickness),
                normalize_sheet_size(ctx.sheet_size),
            )
            if part
        )
        where = ctx.work_center_name or (f"Work center {ctx.work_center_id}" if ctx.work_center_id else None)
        text = f"Estimated from {sheet}{f' on {where}' if where else ''} ({_jobs(resolved.n_jobs)})"
        why = "too little consistent history on this nest" if nest_has_history else "this nest has not run yet"
        return f"{text} — {why}"[:300]
    return f"{resolved.label} ({_jobs(resolved.n_jobs)})"[:300]


def _write(
    db: Session,
    company_id: int,
    op: WorkOrderOperation,
    values: Dict[str, float],
    resolved: ResolvedStandard,
    units: float,
    *,
    action: str,
    reason: str,
    trigger: str,
    triggered_by: Optional[int],
    now: datetime,
    ctx: Optional[OperationContext] = None,
    nest_has_history: bool = False,
) -> str:
    """One operation in its own savepoint: ``'ok'``, ``'stale'`` or ``'audit'``."""
    old = {
        "setup_time_hours": op.setup_time_hours,
        "run_time_hours": op.run_time_hours,
        "estimate_source": op.estimate_source,
    }
    basis = _basis(resolved, ctx, nest_has_history=nest_has_history)
    savepoint = db.begin_nested()
    try:
        op.setup_time_hours = values["setup_time_hours"]
        op.run_time_hours = values["run_time_hours"]
        op.estimate_source = "learned"
        op.estimate_filled_at = now
        op.estimate_basis = basis
        db.flush()
        LaborAiAudit(db, company_id, trigger=trigger, triggered_by=triggered_by).log_update(
            resource_type="work_order_operation",
            resource_id=op.id,
            resource_identifier=str(op.operation_number or op.id),
            old_values=old,
            new_values={
                "setup_time_hours": op.setup_time_hours,
                "run_time_hours": op.run_time_hours,
                "estimate_source": op.estimate_source,
            },
            description=f"{reason}: {basis}",
            action=action,
            extra_data={
                "reason": reason,
                "change_reason": reason,
                "basis": basis,
                "n_jobs": resolved.n_jobs,
                "units": units,
                "standard_key": resolved.key_text,
                "standard_kind": resolved.key_kind,
                "work_order_id": op.work_order_id,
                "routing_change_exception": ROUTING_CHANGE_EXCEPTION,
            },
            required=True,
        )
        savepoint.commit()
        return "ok"
    except StaleDataError:
        savepoint.rollback()
        logger.info("Labor AI estimate fill skipped operation %s: edited concurrently", op.id)
        return "stale"
    except AuditWriteError:
        savepoint.rollback()
        logger.warning("Labor AI estimate fill skipped operation %s: audit row failed", op.id)
        return "audit"


def _contexts(db: Session, company_id: int, operations: Sequence[WorkOrderOperation]) -> Dict[int, OperationContext]:
    return operation_contexts_for(db, company_id, list(operations))


def fill_operations(
    db: Session,
    company_id: int,
    operations: Sequence[WorkOrderOperation],
    *,
    trigger: str,
    now: Optional[datetime] = None,
    standards: Optional[StandardsIndex] = None,
    triggered_by: Optional[int] = None,
    contexts: Optional[Dict[int, Any]] = None,
) -> FillResult:
    """Fill each eligible operation's blank estimate (savepoint per op, NO commit).

    ``contexts`` (operation id -> context) may be passed prebuilt by a caller that already
    built them for a whole batch; an operation missing from it gets its context built here.
    """
    now = now or datetime.utcnow()
    result = FillResult()
    settings = get_settings(db, company_id)
    if not (settings.enabled and settings.fill_estimates):
        result.disabled = True
        return result
    ops = [op for op in operations if op is not None and op.company_id == company_id]
    work_orders = {op.id: op.work_order for op in ops}
    candidates = [op for op in ops if fill_eligible(op, work_orders[op.id])]
    result.skipped_ineligible += len(ops) - len(candidates)
    if not candidates:
        return result
    if contexts is None or any(op.id not in contexts for op in candidates):
        contexts = _contexts(db, company_id, candidates)
    index = standards if standards is not None else StandardsIndex.for_contexts(db, company_id, contexts.values())
    for op in candidates:
        ctx = contexts.get(op.id)
        resolved = index.resolve(ctx, purpose="fill") if ctx is not None else None
        units = operation_target_quantity(op, work_orders[op.id])
        values = _values(resolved, units) if resolved is not None else None
        if resolved is None or values is None:
            result.skipped_no_standard += 1
            continue
        outcome = _write(
            db,
            company_id,
            op,
            values,
            resolved,
            units,
            action=FILL_ACTION,
            reason=FILL_REASON,
            trigger=trigger,
            triggered_by=triggered_by,
            now=now,
            ctx=ctx,
            nest_has_history=_nest_has_history(index, ctx),
        )
        if outcome == "ok":
            result.filled += 1
            result.operation_ids.append(op.id)
        elif outcome == "stale":
            result.skipped_stale += 1
        else:
            result.skipped_audit += 1
    return result


def _open_operations(db: Session, company_id: int, *, since: Optional[datetime] = None) -> List[WorkOrderOperation]:
    query = (
        db.query(WorkOrderOperation)
        .join(WorkOrder, WorkOrder.id == WorkOrderOperation.work_order_id)
        .filter(
            WorkOrderOperation.company_id == company_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted.is_(False),
            WorkOrder.status.notin_(list(TERMINAL_WO_STATUSES)),
            WorkOrderOperation.status != OperationStatus.COMPLETE,
        )
    )
    if since is not None:
        query = query.filter(WorkOrderOperation.created_at >= since)
    return query.order_by(WorkOrderOperation.id).all()


def _commit_each(db: Session, company_id: int, operations: Sequence[WorkOrderOperation], fn) -> FillResult:
    total = FillResult()
    for op in operations:
        part = fn([op])
        db.commit()
        total.merge(part)
        if part.disabled:
            break
    return total


def fill_recent(
    db: Session,
    company_id: int,
    *,
    since: Optional[datetime] = None,
    now: Optional[datetime] = None,
    trigger: str = "sweep",
) -> FillResult:
    """Fill operations created since ``since`` (default the last 2 days). Commits per operation."""
    now = now or datetime.utcnow()
    settings = get_settings(db, company_id)
    if not (settings.enabled and settings.fill_estimates):
        return FillResult(disabled=True)
    recent = [
        op
        for op in _open_operations(db, company_id, since=since or now - RECENT_FILL_WINDOW)
        if op.estimate_source is None
    ]
    # Ineligible operations (a routing already supplied an estimate, ...) are dropped before any
    # context or standards read, so they cost nothing on every sweep.
    operations = [op for op in recent if fill_eligible(op, op.work_order)]
    if not operations:
        return FillResult(skipped_ineligible=len(recent))
    contexts = _contexts(db, company_id, operations)
    index = StandardsIndex.for_contexts(db, company_id, contexts.values())
    total = _commit_each(
        db,
        company_id,
        operations,
        lambda ops: fill_operations(db, company_id, ops, trigger=trigger, now=now, standards=index, contexts=contexts),
    )
    total.skipped_ineligible += len(recent) - len(operations)
    return total


def _has_time_entries(db: Session, company_id: int, op_id: int) -> bool:
    return (
        db.query(TimeEntry.id).filter(TimeEntry.company_id == company_id, TimeEntry.operation_id == op_id).first()
        is not None
    )


def _differs(old: Any, new: float) -> bool:
    previous = float(old or 0.0)
    delta = abs(new - previous)
    if delta <= REFRESH_MIN_HOURS:
        return False
    if previous == 0:
        return True
    return delta / previous > REFRESH_MIN_RELATIVE


def refresh_operations(
    db: Session,
    company_id: int,
    operations: Sequence[WorkOrderOperation],
    *,
    standards: StandardsIndex,
    now: Optional[datetime] = None,
    trigger: str = "nightly",
) -> FillResult:
    """Refresh learned estimates that moved > 10% (and > 0.01 h). NO commit. Never zeroes."""
    now = now or datetime.utcnow()
    result = FillResult()
    eligible = [
        op
        for op in operations
        if op.company_id == company_id
        and op.estimate_source == "learned"
        and _status(op.status) in REFRESH_STATUSES
        and _work_order_open(op.work_order)
        and not _has_time_entries(db, company_id, op.id)
    ]
    result.skipped_ineligible += len(operations) - len(eligible)
    if not eligible:
        return result
    contexts = _contexts(db, company_id, eligible)
    for op in eligible:
        ctx = contexts.get(op.id)
        resolved = standards.resolve(ctx, purpose="fill") if ctx is not None else None
        values = _values(resolved, operation_target_quantity(op, op.work_order)) if resolved is not None else None
        if resolved is None or values is None:
            result.skipped_no_standard += 1  # keeps the learned values: never zeroed
            continue
        # A nest estimated from its sheet size moves to its own key once that key passes the
        # fill gate, even when the numbers barely moved (the basis is what changed).
        moved_to_nest = resolved.key_kind in NEST_KINDS and not (op.estimate_basis or "").startswith(resolved.label)
        if not (
            moved_to_nest
            or _differs(op.run_time_hours, values["run_time_hours"])
            or _differs(op.setup_time_hours, values["setup_time_hours"])
        ):
            continue
        outcome = _write(
            db,
            company_id,
            op,
            values,
            resolved,
            operation_target_quantity(op, op.work_order),
            action=REFRESH_ACTION,
            reason=REFRESH_REASON,
            trigger=trigger,
            triggered_by=None,
            now=now,
            ctx=ctx,
            nest_has_history=_nest_has_history(standards, ctx),
        )
        if outcome == "ok":
            result.refreshed += 1
            result.operation_ids.append(op.id)
        elif outcome == "stale":
            result.skipped_stale += 1
        else:
            result.skipped_audit += 1
    return result


def nightly_pass(db: Session, company_id: int, *, now: Optional[datetime] = None) -> FillResult:
    """Fill every eligible open operation and refresh learned ones. Commits per operation."""
    now = now or datetime.utcnow()
    settings = get_settings(db, company_id)
    if not (settings.enabled and settings.fill_estimates):
        return FillResult(disabled=True)
    index = StandardsIndex.load_all(db, company_id)
    operations = _open_operations(db, company_id)
    blank = [op for op in operations if op.estimate_source is None]
    learned = [op for op in operations if op.estimate_source == "learned"]
    total = _commit_each(
        db,
        company_id,
        blank,
        lambda ops: fill_operations(db, company_id, ops, trigger="nightly", now=now, standards=index),
    )
    total.merge(
        _commit_each(
            db,
            company_id,
            learned,
            lambda ops: refresh_operations(db, company_id, ops, standards=index, now=now, trigger="nightly"),
        )
    )
    return total


def fill_after_route_write(
    db: Session,
    company_id: int,
    operation_ids: Sequence[int],
    *,
    trigger: str,
    triggered_by: Optional[int] = None,
) -> Optional[FillResult]:
    """The import / manual-nest route hook: best-effort, contained, never fails the route.

    Loads the operations and fills them inside ONE outer savepoint; any error (a DB error
    loading standards included) rolls back only the fill, is logged, and returns None. The
    route commits as it always did; with no learned standard it writes nothing at all.
    """
    ids = sorted({op_id for op_id in operation_ids if op_id is not None})
    if not ids:
        return None
    try:
        with db.begin_nested():
            operations = (
                db.query(WorkOrderOperation)
                .filter(WorkOrderOperation.company_id == company_id, WorkOrderOperation.id.in_(ids))
                .order_by(WorkOrderOperation.id)
                .all()
            )
            return fill_operations(db, company_id, operations, trigger=trigger, triggered_by=triggered_by)
    except Exception:  # noqa: BLE001 -- the route's own write must never fail because of the fill
        logger.warning(
            "Labor AI estimate fill after %s failed; the route's write is unaffected", trigger, exc_info=True
        )
        return None
