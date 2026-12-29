"""Active Flow & Dispatch Control: LUMS COR Workload Control (WLC) and ATC/COVERT
priority queue dispatching (Wave 2 #2).

Architecture & safety invariants:
- Pure deterministic scoring/simulation core (``evaluate_lums_cor_pool``,
  ``rank_dispatch_queue_atc_covert``, ``simulate_queue_kpis``) with zero hidden
  side effects and full unit testability.
- Strictly tenant-scoped (``company_id``) and soft-delete filtered
  (``WorkOrder.is_deleted == False``) on every query.
- Release execution delegates directly to ``work_order_release_service.bulk_release_work_orders``
  so all lock-ordering, savepoints, status transitions, and audit logs remain single-sourced.
- Dispatch apply delegates directly to ``dispatch_service.apply_run_order_or_http`` under
  ``acquire_dispatch_order_lock`` and preserves Werco's advisory-only posture (never gates
  operation start) and work-order plan precedence.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Any, Literal, Optional, Sequence, Union

from sqlalchemy.orm import Session, defaultload, joinedload

from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services import dispatch_service
from app.services.work_order_state_service import FINISHED_OPERATION_STATUSES

DispatchRule = Literal["atc", "covert", "edd"]

# Priority (1 = highest urgency, 10 = lowest) -> tardiness weight w_j for ATC/COVERT.
_PRIORITY_WEIGHTS: dict[int, float] = {
    1: 5.0,
    2: 3.0,
    3: 1.5,
    4: 1.0,
    5: 0.7,
}

DEFAULT_NORM_DAYS = 3.0
DEFAULT_STARVATION_DAYS = 0.5
DEFAULT_LOOKAHEAD_K = 2.0
DEFAULT_WAIT_FACTOR = 2.0
MIN_PROCESSING_HOURS = 0.1


def priority_weight(priority: Optional[int]) -> float:
    """Map WorkOrder.priority (1..10, lower = more urgent) to a positive tardiness weight."""
    if priority is None:
        return 1.5
    if priority <= 1:
        return 5.0
    if priority in _PRIORITY_WEIGHTS:
        return _PRIORITY_WEIGHTS[priority]
    return max(0.3, round(1.0 / (priority - 3), 2))


def remaining_operation_hours(op: WorkOrderOperation, wo: WorkOrder) -> float:
    """Estimate remaining machine/labor hours for an unfinished operation."""
    if op.status in FINISHED_OPERATION_STATUSES:
        return 0.0
    setup_h = max(0.0, float(op.setup_time_hours or 0.0))
    run_h = max(0.0, float(op.run_time_hours or 0.0))
    qty_ord = max(1.0, float(wo.quantity_ordered or 1.0))
    qty_done = max(0.0, float(op.quantity_complete or 0.0))
    rem_frac = max(0.0, min(1.0, (qty_ord - qty_done) / qty_ord))
    if op.status == OperationStatus.IN_PROGRESS:
        # Setup is mostly consumed once running; scale run hours by remaining fraction.
        actual_setup = max(0.0, float(op.actual_setup_hours or 0.0))
        rem_setup = max(0.0, setup_h - actual_setup)
        rem = rem_setup + run_h * rem_frac
    else:
        rem = setup_h + run_h * rem_frac
    return round(max(MIN_PROCESSING_HOURS, rem), 3)


def _as_naive_utc(dt: Optional[Union[datetime, date]]) -> Optional[datetime]:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    # Pure calendar date: treat as end of workday (17:00) for slack computation.
    return datetime.combine(dt, time(17, 0, 0))


def _hours_until_due(due_date: Optional[Union[datetime, date]], now: datetime) -> Optional[float]:
    d = _as_naive_utc(due_date)
    if d is None:
        return None
    return (d - now).total_seconds() / 3600.0


# ---------------------------------------------------------------------------
# 1. Pure LUMS COR Workload Control Engine
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WlcWorkCenterInput:
    id: int
    code: str
    name: str
    capacity_hours_per_day: float
    direct_load_hours: float
    corrected_aggregate_load_hours: float
    queued_op_count: int
    upstream_pending_op_count: int


@dataclass(frozen=True)
class WlcDraftStep:
    operation_id: int
    sequence: int
    work_center_id: int
    hours: float
    position: int  # 1-indexed routing position (LUMS COR denominator)


@dataclass(frozen=True)
class WlcDraftJobInput:
    work_order_id: int
    work_order_number: str
    part_number: Optional[str]
    customer_name: Optional[str]
    priority: int
    due_date: Optional[Union[datetime, date]]
    quantity_ordered: float
    steps: tuple[WlcDraftStep, ...]


def evaluate_lums_cor_pool(
    work_centers: Sequence[WlcWorkCenterInput],
    draft_jobs: Sequence[WlcDraftJobInput],
    *,
    now: datetime,
    norm_days: float = DEFAULT_NORM_DAYS,
    starvation_days: float = DEFAULT_STARVATION_DAYS,
) -> dict[str, Any]:
    """Run LUMS COR (Land & Gaalman Corrected Aggregate Load + Starvation Trigger)
    over active work centers and the DRAFT pre-shop pool.

    Algorithm:
    1. Compute each work center's workload norm cap (``capacity_per_day * norm_days``)
       and starvation threshold (``capacity_per_day * starvation_days``).
    2. Sort DRAFT jobs by urgency: ``(priority_tier, slack_hours, due_date, work_order_id)``.
    3. Phase A — Continuous Starvation Trigger: for any work center whose
       ``direct_load_hours < starvation_threshold_hours``, select the most urgent DRAFT
       job whose FIRST operation feeds that work center so the machine never starves.
    4. Phase B — Periodic Corrected-Aggregate-Load Release: scan remaining DRAFT jobs;
       recommend releasing any job whose corrected load additions (``hours / position``)
       keep EVERY visited work center at or below its workload norm cap. Jobs exceeding
       any work center's norm cap remain held in the pre-shop pool with the exact
       blocking bottleneck named.
    """
    wc_by_id = {wc.id: wc for wc in work_centers}
    proj_direct: dict[int, float] = {wc.id: wc.direct_load_hours for wc in work_centers}
    proj_corrected: dict[int, float] = {wc.id: wc.corrected_aggregate_load_hours for wc in work_centers}
    norm_cap: dict[int, float] = {
        wc.id: round(max(1.0, wc.capacity_hours_per_day) * norm_days, 2) for wc in work_centers
    }
    starve_cap: dict[int, float] = {
        wc.id: round(max(1.0, wc.capacity_hours_per_day) * starvation_days, 2) for wc in work_centers
    }

    def job_urgency_key(job: WlcDraftJobInput) -> tuple[float, float, int]:
        total_h = sum(s.hours for s in job.steps)
        hrs_due = _hours_until_due(job.due_date, now)
        # Modified due-date / slack score weighted by priority (lower = more urgent)
        slack = (hrs_due - total_h) if hrs_due is not None else 99999.0
        prio_bias = (job.priority - 1) * 16.0
        return (slack + prio_bias, hrs_due if hrs_due is not None else 99999.0, job.work_order_id)

    ordered_drafts = sorted(draft_jobs, key=job_urgency_key)
    decisions: dict[int, dict[str, Any]] = {}
    selected_ids: set[int] = set()

    def _add_job_load(job: WlcDraftJobInput) -> None:
        for step in job.steps:
            if step.work_center_id not in proj_corrected:
                continue
            if step.position == 1:
                proj_direct[step.work_center_id] += step.hours
            proj_corrected[step.work_center_id] += step.hours / max(1, step.position)

    # Phase A: Continuous Starvation Trigger (feeds starving machines immediately)
    starving_wcs = [wc for wc in work_centers if proj_direct[wc.id] < starve_cap[wc.id]]
    for wc in sorted(starving_wcs, key=lambda w: proj_direct[w.id] / max(0.1, starve_cap[w.id])):
        for job in ordered_drafts:
            if job.work_order_id in selected_ids or not job.steps:
                continue
            if job.steps[0].work_center_id != wc.id:
                continue
            selected_ids.add(job.work_order_id)
            _add_job_load(job)
            decisions[job.work_order_id] = {
                "action": "release",
                "release_reason": "starvation_trigger",
                "reason_detail": (
                    f"Continuous starvation trigger: {wc.code} direct load "
                    f"({round(wc.direct_load_hours, 2)}h) is below {starve_cap[wc.id]}h floor."
                ),
                "blocking_work_center_code": None,
                "projected_bottleneck_pct": None,
            }
            if proj_direct[wc.id] >= starve_cap[wc.id]:
                break

    # Phase B: Periodic Corrected Aggregate Load Norm Gate
    for job in ordered_drafts:
        if job.work_order_id in selected_ids:
            continue
        if not job.steps:
            decisions[job.work_order_id] = {
                "action": "hold_in_pool",
                "release_reason": "no_operations",
                "reason_detail": "Draft work order has no routed operations.",
                "blocking_work_center_code": None,
                "projected_bottleneck_pct": None,
            }
            continue

        # Aggregate corrected contribution per work center for this job
        additions: dict[int, float] = {}
        for step in job.steps:
            if step.work_center_id in proj_corrected:
                additions[step.work_center_id] = additions.get(step.work_center_id, 0.0) + (
                    step.hours / max(1, step.position)
                )

        blocking_wc: Optional[WlcWorkCenterInput] = None
        worst_pct = 0.0
        for wc_id, delta_h in additions.items():
            cap = norm_cap[wc_id]
            projected_h = proj_corrected[wc_id] + delta_h
            pct = (projected_h / cap) * 100.0 if cap > 0 else 999.0
            if projected_h > cap + 1e-6 and pct > worst_pct:
                worst_pct = pct
                blocking_wc = wc_by_id[wc_id]

        if blocking_wc is None:
            selected_ids.add(job.work_order_id)
            _add_job_load(job)
            decisions[job.work_order_id] = {
                "action": "release",
                "release_reason": "within_norm",
                "reason_detail": f"Fits within {norm_days:g}-day corrected workload norm across all routed work centers.",
                "blocking_work_center_code": None,
                "projected_bottleneck_pct": None,
            }
        else:
            decisions[job.work_order_id] = {
                "action": "hold_in_pool",
                "release_reason": "norm_exceeded",
                "reason_detail": (
                    f"Held in pre-shop pool: releasing would push {blocking_wc.code} to "
                    f"{round(worst_pct, 1)}% of its {norm_cap[blocking_wc.id]}h corrected load norm."
                ),
                "blocking_work_center_code": blocking_wc.code,
                "projected_bottleneck_pct": round(worst_pct, 1),
            }

    wc_rows: list[dict[str, Any]] = []
    for wc in work_centers:
        cap = norm_cap[wc.id]
        starve = starve_cap[wc.id]
        corr_pct = round((wc.corrected_aggregate_load_hours / cap) * 100.0, 1) if cap > 0 else 0.0
        proj_pct = round((proj_corrected[wc.id] / cap) * 100.0, 1) if cap > 0 else 0.0
        if wc.direct_load_hours < starve:
            status = "starving"
        elif wc.corrected_aggregate_load_hours > cap:
            status = "congested"
        else:
            status = "balanced"
        wc_rows.append(
            {
                "work_center_id": wc.id,
                "code": wc.code,
                "name": wc.name,
                "capacity_hours_per_day": round(wc.capacity_hours_per_day, 2),
                "direct_load_hours": round(wc.direct_load_hours, 2),
                "corrected_aggregate_load_hours": round(wc.corrected_aggregate_load_hours, 2),
                "projected_direct_load_hours": round(proj_direct[wc.id], 2),
                "projected_corrected_load_hours": round(proj_corrected[wc.id], 2),
                "workload_norm_hours": cap,
                "starvation_threshold_hours": starve,
                "norm_utilization_pct": corr_pct,
                "projected_norm_utilization_pct": proj_pct,
                "queued_op_count": wc.queued_op_count,
                "upstream_pending_op_count": wc.upstream_pending_op_count,
                "status": status,
            }
        )

    pool_rows: list[dict[str, Any]] = []
    for job in ordered_drafts:
        dec = decisions[job.work_order_id]
        total_h = round(sum(s.hours for s in job.steps), 2)
        hrs_due = _hours_until_due(job.due_date, now)
        first_wc = wc_by_id.get(job.steps[0].work_center_id) if job.steps else None
        pool_rows.append(
            {
                "work_order_id": job.work_order_id,
                "work_order_number": job.work_order_number,
                "part_number": job.part_number,
                "customer_name": job.customer_name,
                "priority": job.priority,
                "due_date": job.due_date.isoformat() if job.due_date else None,
                "slack_hours": round(hrs_due - total_h, 1) if hrs_due is not None else None,
                "quantity_ordered": job.quantity_ordered,
                "total_routing_hours": total_h,
                "step_count": len(job.steps),
                "first_work_center_code": first_wc.code if first_wc else None,
                **dec,
            }
        )

    recommended_ids = [r["work_order_id"] for r in pool_rows if r["action"] == "release"]
    starvation_ids = [r["work_order_id"] for r in pool_rows if r["release_reason"] == "starvation_trigger"]
    return {
        "as_of": now.isoformat() + "Z",
        "parameters": {
            "norm_days": norm_days,
            "starvation_days": starvation_days,
        },
        "summary": {
            "active_work_centers": len(wc_rows),
            "starving_work_centers": sum(1 for w in wc_rows if w["status"] == "starving"),
            "congested_work_centers": sum(1 for w in wc_rows if w["status"] == "congested"),
            "draft_pool_count": len(pool_rows),
            "recommended_release_count": len(recommended_ids),
            "starvation_trigger_count": len(starvation_ids),
            "held_in_pool_count": len(pool_rows) - len(recommended_ids),
        },
        "recommended_release_ids": recommended_ids,
        "work_centers": wc_rows,
        "pre_shop_pool": pool_rows,
    }


# ---------------------------------------------------------------------------
# 2. Pure ATC / COVERT Dispatch Queue Ranker & Single-Machine Simulator
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DispatchJobInput:
    operation_id: int
    work_order_id: int
    work_order_number: str
    operation_name: str
    operation_number: Optional[str]
    part_number: Optional[str]
    status: str
    priority: int
    due_date: Optional[Union[datetime, date]]
    processing_hours: float
    remaining_wo_hours: float
    current_position: int  # 1-indexed position in live queue
    current_run_order: Optional[int]
    effective_dispatch_rank: Optional[int]


def simulate_queue_kpis(
    ordered_jobs: Sequence[DispatchJobInput],
    *,
    now: datetime,
    capacity_hours_per_day: float = 8.0,
) -> dict[str, Any]:
    """Simulate sequential single-machine execution on ``ordered_jobs`` and compute
    weighted tardiness, total tardiness, late-job count, and mean flow time.

    Converts machine processing hours into elapsed calendar hours using
    ``24 / max(1, capacity_hours_per_day)`` so due-date comparisons are honest against
    the work center's daily shift capacity.
    """
    if not ordered_jobs:
        return {
            "job_count": 0,
            "late_job_count": 0,
            "total_tardiness_hours": 0.0,
            "weighted_tardiness_hours": 0.0,
            "mean_flow_time_hours": 0.0,
        }
    cal_factor = 24.0 / max(1.0, capacity_hours_per_day)
    cum_proc_h = 0.0
    total_tardiness = 0.0
    weighted_tardiness = 0.0
    late_count = 0
    total_flow = 0.0

    for job in ordered_jobs:
        cum_proc_h += job.processing_hours
        completion_cal_h = cum_proc_h * cal_factor
        total_flow += cum_proc_h
        hrs_due = _hours_until_due(job.due_date, now)
        if hrs_due is not None:
            # Remaining downstream work after this op also eats into slack before due date
            downstream_cal_h = max(0.0, job.remaining_wo_hours - job.processing_hours) * cal_factor
            tardiness = max(0.0, (completion_cal_h + downstream_cal_h) - hrs_due)
            if tardiness > 0.01:
                late_count += 1
                total_tardiness += tardiness
                weighted_tardiness += priority_weight(job.priority) * tardiness

    return {
        "job_count": len(ordered_jobs),
        "late_job_count": late_count,
        "total_tardiness_hours": round(total_tardiness, 2),
        "weighted_tardiness_hours": round(weighted_tardiness, 2),
        "mean_flow_time_hours": round(total_flow / len(ordered_jobs), 2),
    }


def rank_dispatch_queue_atc_covert(
    jobs: Sequence[DispatchJobInput],
    *,
    now: datetime,
    capacity_hours_per_day: float = 8.0,
    rule: DispatchRule = "atc",
    lookahead_k: float = DEFAULT_LOOKAHEAD_K,
    wait_factor: float = DEFAULT_WAIT_FACTOR,
    respect_work_order_plan: bool = True,
) -> dict[str, Any]:
    """Compute ATC, COVERT, and EDD scores for every queued operation at one work center,
    rank them (optionally preserving ``WorkOrder.dispatch_rank`` blocks), and simulate
    weighted tardiness reduction vs. the current queue order.
    """
    if not jobs:
        empty_kpis = simulate_queue_kpis([], now=now, capacity_hours_per_day=capacity_hours_per_day)
        return {
            "rule": rule,
            "lookahead_k": lookahead_k,
            "respect_work_order_plan": respect_work_order_plan,
            "recommended_operation_ids": [],
            "items": [],
            "kpi_comparison": {
                "current": empty_kpis,
                "edd": empty_kpis,
                "atc": empty_kpis,
                "covert": empty_kpis,
                "selected_rule": empty_kpis,
                "weighted_tardiness_reduction_pct": 0.0,
            },
        }

    p_bar = sum(j.processing_hours for j in jobs) / len(jobs)
    cal_factor = 24.0 / max(1.0, capacity_hours_per_day)
    # Expected waiting time baseline for COVERT (half of average queue depth in calendar hours)
    expected_wait_h = max(p_bar * cal_factor, (sum(j.processing_hours for j in jobs) * 0.5) * cal_factor)

    scored: dict[int, dict[str, Any]] = {}
    for job in jobs:
        w = priority_weight(job.priority)
        p = max(MIN_PROCESSING_HOURS, job.processing_hours)
        hrs_due = _hours_until_due(job.due_date, now)
        rem_cal = job.remaining_wo_hours * cal_factor
        if hrs_due is None:
            # Undated jobs get generous positive slack so urgent dated jobs always outrank them.
            slack = 10.0 * lookahead_k * p_bar * cal_factor
        else:
            slack = hrs_due - rem_cal

        # ATC: (w / p) * exp(-max(0, slack) / (K * p_bar_cal))
        denom = max(0.5, lookahead_k * p_bar * cal_factor)
        atc_score = (w / p) * math.exp(-max(0.0, slack) / denom)

        # COVERT: (w / p) * max(0, 1 - max(0, slack) / (k_w * expected_wait))
        wait_denom = max(1.0, wait_factor * expected_wait_h)
        if slack <= 0:
            covert_score = w / p
        else:
            covert_score = (w / p) * max(0.0, 1.0 - (slack / wait_denom))

        scored[job.operation_id] = {
            "weight": w,
            "slack_hours": round(slack, 1) if hrs_due is not None else None,
            "atc_score": round(atc_score, 4),
            "covert_score": round(covert_score, 4),
            "is_late_risk": hrs_due is not None and slack < 0,
        }

    def plan_bucket(job: DispatchJobInput) -> tuple[int, int]:
        if not respect_work_order_plan or job.effective_dispatch_rank is None:
            return (1 if respect_work_order_plan else 0, 0)
        return (0, job.effective_dispatch_rank)

    def sort_by(target_rule: DispatchRule) -> list[DispatchJobInput]:
        if target_rule == "edd":
            return sorted(
                jobs,
                key=lambda j: (
                    plan_bucket(j),
                    _as_naive_utc(j.due_date) or datetime.max,
                    j.priority,
                    j.operation_id,
                ),
            )
        score_key = "atc_score" if target_rule == "atc" else "covert_score"
        return sorted(
            jobs,
            key=lambda j: (
                plan_bucket(j),
                -scored[j.operation_id][score_key],
                j.priority,
                j.operation_id,
            ),
        )

    current_order = list(jobs)
    edd_order = sort_by("edd")
    atc_order = sort_by("atc")
    covert_order = sort_by("covert")
    selected_order = atc_order if rule == "atc" else covert_order if rule == "covert" else edd_order

    kpi_current = simulate_queue_kpis(current_order, now=now, capacity_hours_per_day=capacity_hours_per_day)
    kpi_edd = simulate_queue_kpis(edd_order, now=now, capacity_hours_per_day=capacity_hours_per_day)
    kpi_atc = simulate_queue_kpis(atc_order, now=now, capacity_hours_per_day=capacity_hours_per_day)
    kpi_covert = simulate_queue_kpis(covert_order, now=now, capacity_hours_per_day=capacity_hours_per_day)
    kpi_sel = kpi_atc if rule == "atc" else kpi_covert if rule == "covert" else kpi_edd

    curr_wt = kpi_current["weighted_tardiness_hours"]
    sel_wt = kpi_sel["weighted_tardiness_hours"]
    reduction_pct = round(((curr_wt - sel_wt) / curr_wt) * 100.0, 1) if curr_wt > 0.01 else 0.0

    items: list[dict[str, Any]] = []
    for new_pos, job in enumerate(selected_order, start=1):
        sc = scored[job.operation_id]
        items.append(
            {
                "recommended_rank": new_pos,
                "current_position": job.current_position,
                "position_delta": job.current_position - new_pos,
                "operation_id": job.operation_id,
                "work_order_id": job.work_order_id,
                "work_order_number": job.work_order_number,
                "operation_name": job.operation_name,
                "operation_number": job.operation_number,
                "part_number": job.part_number,
                "status": job.status,
                "priority": job.priority,
                "weight": sc["weight"],
                "due_date": job.due_date.isoformat() if job.due_date else None,
                "processing_hours": job.processing_hours,
                "remaining_wo_hours": job.remaining_wo_hours,
                "slack_hours": sc["slack_hours"],
                "is_late_risk": sc["is_late_risk"],
                "atc_score": sc["atc_score"],
                "covert_score": sc["covert_score"],
                "effective_dispatch_rank": job.effective_dispatch_rank,
            }
        )

    return {
        "rule": rule,
        "lookahead_k": lookahead_k,
        "respect_work_order_plan": respect_work_order_plan,
        "recommended_operation_ids": [j.operation_id for j in selected_order],
        "items": items,
        "kpi_comparison": {
            "current": kpi_current,
            "edd": kpi_edd,
            "atc": kpi_atc,
            "covert": kpi_covert,
            "selected_rule": kpi_sel,
            "weighted_tardiness_reduction_pct": reduction_pct,
        },
    }


# ---------------------------------------------------------------------------
# 3. Tenant-Scoped DB Loaders
# ---------------------------------------------------------------------------


def build_lums_cor_report(
    db: Session,
    company_id: int,
    *,
    norm_days: float = DEFAULT_NORM_DAYS,
    starvation_days: float = DEFAULT_STARVATION_DAYS,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Load live tenant work centers, released/in-progress operations, and draft pool,
    then evaluate LUMS COR workload control."""
    ref_now = now or datetime.utcnow()
    wcs = (
        db.query(WorkCenter)
        .filter(WorkCenter.company_id == company_id, WorkCenter.is_active == True)  # noqa: E712
        .order_by(WorkCenter.code)
        .all()
    )
    wc_ids = {wc.id for wc in wcs}

    # Live shop-floor WOs (RELEASED or IN_PROGRESS, not ON_HOLD/deleted)
    live_wos = (
        db.query(WorkOrder)
        .options(joinedload(WorkOrder.operations))
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
            WorkOrder.status.in_([WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS]),
        )
        .all()
    )

    direct_load: dict[int, float] = {wc_id: 0.0 for wc_id in wc_ids}
    corrected_load: dict[int, float] = {wc_id: 0.0 for wc_id in wc_ids}
    queued_cnt: dict[int, int] = {wc_id: 0 for wc_id in wc_ids}
    pending_cnt: dict[int, int] = {wc_id: 0 for wc_id in wc_ids}

    for wo in live_wos:
        remaining_ops = [
            op
            for op in sorted(wo.operations, key=lambda o: o.sequence)
            if op.status not in FINISHED_OPERATION_STATUSES and op.status != OperationStatus.ON_HOLD
        ]
        for pos, op in enumerate(remaining_ops, start=1):
            if op.work_center_id not in wc_ids:
                continue
            rem_h = remaining_operation_hours(op, wo)
            if op.status in (OperationStatus.READY, OperationStatus.IN_PROGRESS):
                direct_load[op.work_center_id] += rem_h
                corrected_load[op.work_center_id] += rem_h
                queued_cnt[op.work_center_id] += 1
            elif op.status == OperationStatus.PENDING:
                corrected_load[op.work_center_id] += rem_h / pos
                pending_cnt[op.work_center_id] += 1

    wc_inputs = [
        WlcWorkCenterInput(
            id=wc.id,
            code=wc.code,
            name=wc.name,
            capacity_hours_per_day=float(wc.capacity_hours_per_day or 8.0),
            direct_load_hours=direct_load[wc.id],
            corrected_aggregate_load_hours=corrected_load[wc.id],
            queued_op_count=queued_cnt[wc.id],
            upstream_pending_op_count=pending_cnt[wc.id],
        )
        for wc in wcs
    ]

    # Pre-shop pool: DRAFT WOs
    draft_wos = (
        db.query(WorkOrder)
        .options(joinedload(WorkOrder.operations), joinedload(WorkOrder.part))
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
            WorkOrder.status == WorkOrderStatus.DRAFT,
        )
        .order_by(WorkOrder.priority, WorkOrder.due_date, WorkOrder.id)
        .all()
    )

    draft_inputs: list[WlcDraftJobInput] = []
    for wo in draft_wos:
        ops = sorted(wo.operations, key=lambda o: o.sequence)
        steps = tuple(
            WlcDraftStep(
                operation_id=op.id,
                sequence=op.sequence,
                work_center_id=op.work_center_id,
                hours=remaining_operation_hours(op, wo),
                position=idx,
            )
            for idx, op in enumerate(ops, start=1)
        )
        draft_inputs.append(
            WlcDraftJobInput(
                work_order_id=wo.id,
                work_order_number=wo.work_order_number,
                part_number=wo.part.part_number if wo.part else None,
                customer_name=wo.customer_name,
                priority=int(wo.priority or 3),
                due_date=wo.due_date,
                quantity_ordered=float(wo.quantity_ordered or 1.0),
                steps=steps,
            )
        )

    return evaluate_lums_cor_pool(
        wc_inputs,
        draft_inputs,
        now=ref_now,
        norm_days=norm_days,
        starvation_days=starvation_days,
    )


def build_dispatch_ranking_report(
    db: Session,
    company_id: int,
    *,
    work_center_id: Optional[int] = None,
    rule: DispatchRule = "atc",
    lookahead_k: float = DEFAULT_LOOKAHEAD_K,
    respect_work_order_plan: bool = True,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Build ATC/COVERT dispatch ranking & tardiness comparison for one or all active work centers."""
    ref_now = now or datetime.utcnow()
    if work_center_id is not None:
        wcs = [dispatch_service.resolve_active_work_center_or_http(db, company_id, work_center_id)]
    else:
        wcs = dispatch_service.active_work_centers(db, company_id)

    wc_ids = [wc.id for wc in wcs]
    if not wc_ids:
        return {
            "as_of": ref_now.isoformat() + "Z",
            "rule": rule,
            "lookahead_k": lookahead_k,
            "work_centers": [],
        }

    queued_ops = dispatch_service.queued_operations(
        db,
        company_id,
        wc_ids,
        load_options=(
            *dispatch_service.queue_row_load_options(),
            defaultload(WorkOrderOperation.work_order).joinedload(WorkOrder.operations),
        ),
    )

    by_wc: dict[int, list[WorkOrderOperation]] = {wc_id: [] for wc_id in wc_ids}
    for op in queued_ops:
        if op.work_center_id in by_wc:
            by_wc[op.work_center_id].append(op)

    results: list[dict[str, Any]] = []
    for wc in wcs:
        ops = by_wc.get(wc.id, [])
        job_inputs: list[DispatchJobInput] = []
        for pos, op in enumerate(ops, start=1):
            wo = op.work_order
            rem_wo_h = sum(
                remaining_operation_hours(sibling, wo)
                for sibling in (wo.operations or [op])
                if sibling.status not in FINISHED_OPERATION_STATUSES
            )
            eff_rank = dispatch_service.effective_dispatch_rank(op, wo)
            job_inputs.append(
                DispatchJobInput(
                    operation_id=op.id,
                    work_order_id=wo.id,
                    work_order_number=wo.work_order_number,
                    operation_name=op.name,
                    operation_number=op.operation_number,
                    part_number=wo.part.part_number if wo.part else None,
                    status=op.status.value if hasattr(op.status, "value") else str(op.status),
                    priority=int(wo.priority or 3),
                    due_date=wo.due_date,
                    processing_hours=remaining_operation_hours(op, wo),
                    remaining_wo_hours=round(rem_wo_h, 3),
                    current_position=pos,
                    current_run_order=op.run_order,
                    effective_dispatch_rank=eff_rank,
                )
            )
        ranked = rank_dispatch_queue_atc_covert(
            job_inputs,
            now=ref_now,
            capacity_hours_per_day=float(wc.capacity_hours_per_day or 8.0),
            rule=rule,
            lookahead_k=lookahead_k,
            respect_work_order_plan=respect_work_order_plan,
        )
        results.append(
            {
                "work_center_id": wc.id,
                "code": wc.code,
                "name": wc.name,
                "capacity_hours_per_day": round(float(wc.capacity_hours_per_day or 8.0), 2),
                **ranked,
            }
        )

    return {
        "as_of": ref_now.isoformat() + "Z",
        "rule": rule,
        "lookahead_k": lookahead_k,
        "work_centers": results,
    }
