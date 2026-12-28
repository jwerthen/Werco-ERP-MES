"""Read-only Quote-to-Production Identity Bridge & Shadow Calibration Service (Wave 2 / PR #3).

Connects approved ``FabricationQuote`` snapshots through ``erp_quote_id`` to ERP
``Quote`` / ``QuoteLine`` -> ``WorkOrder`` -> closed ``TimeEntry`` / ``JobCost`` records
and manual ``FabricationQuoteActual`` observations so every completed job automatically
accumulates estimate-vs-actual variance and shadow-mode calibration readiness.

Invariants
----------
* **Read-only & shadow-only.** Never mutates quotes, rates, profiles, or work orders.
  Calibration factors are explicitly tagged ``shadow_only=True`` and gate on ``n >= 20``
  paired observations before being marked ``ready_for_shadow_review``.
* **Tenant-scoped.** Every query filters ``company_id``; cross-tenant ``quote_id`` raises
  404 via ``fabrication_quote_service.get_quote``.
* **Lean Phase 1 provenance.** Live baseline labor excludes ``BASELINE_EXCLUDED_SOURCES``
  (``import`` / ``backfill``) and reports those hours separately so paper backfills never
  corrupt calibration ratios.
"""

from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from app.models.fabrication_quote import (
    FabricationQuote,
    FabricationQuoteActual,
    FabricationQuoteRevision,
)
from app.models.job_costing import JobCost
from app.models.quote import Quote, QuoteLine
from app.models.time_entry import BASELINE_EXCLUDED_SOURCES, TimeEntry, TimeEntryType
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services import fabrication_quote_service as quote_service

MIN_CALIBRATION_SAMPLES = 20


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(Decimal(str(val)))
    except Exception:
        return None


def _entry_duration_hours(entry: TimeEntry) -> float:
    if entry.duration_hours is not None and entry.duration_hours >= 0:
        return float(entry.duration_hours)
    if entry.clock_in is not None and entry.clock_out is not None:
        delta = (entry.clock_out - entry.clock_in).total_seconds() / 3600.0
        return max(0.0, delta)
    return 0.0


def _entry_type_value(entry: TimeEntry) -> str:
    raw = entry.entry_type
    return raw.value if hasattr(raw, "value") else str(raw or "")


def _status_value(val: Any) -> str:
    return val.value if hasattr(val, "value") else str(val or "")


def _load_authoritative_snapshot(
    db: Session, company_id: int, quote: FabricationQuote
) -> Tuple[Optional[int], Dict[str, Any], Dict[str, Any]]:
    """Return (snapshot_revision, plan_dict, calculation_dict), preferring approved snapshot."""
    if quote.approved_revision is not None:
        rev_row = (
            db.query(FabricationQuoteRevision)
            .filter(
                FabricationQuoteRevision.company_id == company_id,
                FabricationQuoteRevision.quote_id == quote.id,
                FabricationQuoteRevision.revision == quote.approved_revision,
            )
            .first()
        )
        if rev_row is not None and isinstance(rev_row.snapshot_json, dict):
            snap = rev_row.snapshot_json
            return (
                quote.approved_revision,
                snap.get("plan") or quote.plan_json or {},
                snap.get("calculation") or quote.calculation_json or {},
            )
    return (None, quote.plan_json or {}, quote.calculation_json or {})


def _linked_work_orders(
    db: Session, company_id: int, erp_quote_id: Optional[int]
) -> Tuple[Optional[Quote], List[WorkOrder]]:
    if erp_quote_id is None:
        return None, []
    erp_quote = db.query(Quote).filter(Quote.company_id == company_id, Quote.id == erp_quote_id).first()
    if erp_quote is None:
        return None, []

    wo_ids: set[int] = set()
    if erp_quote.work_order_id is not None:
        wo_ids.add(erp_quote.work_order_id)
    line_wo_ids = (
        db.query(QuoteLine.work_order_id)
        .filter(
            QuoteLine.company_id == company_id,
            QuoteLine.quote_id == erp_quote.id,
            QuoteLine.work_order_id.isnot(None),
        )
        .all()
    )
    for (wo_id,) in line_wo_ids:
        if wo_id is not None:
            wo_ids.add(int(wo_id))

    if not wo_ids:
        return erp_quote, []

    work_orders = (
        db.query(WorkOrder)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.id.in_(sorted(wo_ids)),
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .order_by(WorkOrder.id)
        .all()
    )
    return erp_quote, work_orders


def get_quote_variance(db: Session, company_id: int, quote_id: int) -> Dict[str, Any]:
    """Compute read-only estimate-vs-actual variance across linked WOs, TimeEntries, JobCosts, and manual actuals."""
    quote = quote_service.get_quote(db, company_id, quote_id)
    approved_rev, plan, calc = _load_authoritative_snapshot(db, company_id, quote)
    totals = calc.get("totals") or {}
    op_lines: List[Dict[str, Any]] = calc.get("operation_lines") or []
    plan_ops_by_id = {op.get("id"): op for op in (plan.get("operations") or []) if isinstance(op, dict)}

    estimated_labor_seconds = sum(_to_float(op.get("labor_seconds")) or 0.0 for op in op_lines)
    estimated_machine_seconds = sum(_to_float(op.get("machine_seconds")) or 0.0 for op in op_lines)
    estimated_labor_hours = estimated_labor_seconds / 3600.0
    estimated_total_cost = _to_float(totals.get("total_cost"))
    estimated_selling_price = _to_float(totals.get("selling_price"))
    estimated_margin_pct = (
        round((estimated_selling_price - estimated_total_cost) / estimated_selling_price * 100.0, 2)
        if estimated_selling_price and estimated_selling_price > 0 and estimated_total_cost is not None
        else None
    )

    erp_quote, work_orders = _linked_work_orders(db, company_id, quote.erp_quote_id)
    wo_ids = [wo.id for wo in work_orders]

    # Closed time entries on linked work orders, split into live baseline vs. excluded backfill/import
    setup_hours = 0.0
    run_hours = 0.0
    rework_hours = 0.0
    inspection_hours = 0.0
    downtime_hours = 0.0
    excluded_backfill_hours = 0.0
    live_entry_count = 0

    if wo_ids:
        closed_entries = (
            db.query(TimeEntry)
            .filter(
                TimeEntry.company_id == company_id,
                TimeEntry.work_order_id.in_(wo_ids),
                TimeEntry.clock_out.isnot(None),
            )
            .all()
        )
        for entry in closed_entries:
            hrs = _entry_duration_hours(entry)
            if entry.source in BASELINE_EXCLUDED_SOURCES:
                excluded_backfill_hours += hrs
                continue
            live_entry_count += 1
            etype = _entry_type_value(entry)
            if etype == TimeEntryType.SETUP.value:
                setup_hours += hrs
            elif etype == TimeEntryType.RUN.value:
                run_hours += hrs
            elif etype == TimeEntryType.REWORK.value:
                rework_hours += hrs
            elif etype == TimeEntryType.INSPECTION.value:
                inspection_hours += hrs
            elif etype == TimeEntryType.DOWNTIME.value:
                downtime_hours += hrs

    productive_hours = setup_hours + run_hours + inspection_hours
    total_live_labor_hours = productive_hours + rework_hours
    hidden_factory_rework_pct = (
        round((rework_hours / total_live_labor_hours) * 100.0, 1) if total_live_labor_hours > 0 else None
    )

    # Linked JobCost rollups (tenant-scoped)
    job_costs: List[JobCost] = []
    if wo_ids:
        job_costs = db.query(JobCost).filter(JobCost.company_id == company_id, JobCost.work_order_id.in_(wo_ids)).all()
    actual_job_cost_total: Optional[float] = None
    actual_job_cost_breakdown: Optional[Dict[str, float]] = None
    if job_costs:
        mat = sum(float(jc.actual_material_cost or 0.0) for jc in job_costs)
        lab = sum(float(jc.actual_labor_cost or 0.0) for jc in job_costs)
        ovh = sum(float(jc.actual_overhead_cost or 0.0) for jc in job_costs)
        sub = sum(float(jc.actual_subcontract_cost or 0.0) for jc in job_costs)
        tot = sum(float(jc.actual_total_cost or 0.0) for jc in job_costs)
        actual_job_cost_total = round(tot, 2)
        actual_job_cost_breakdown = {
            "material_cost": round(mat, 2),
            "labor_cost": round(lab, 2),
            "overhead_cost": round(ovh, 2),
            "subcontract_cost": round(sub, 2),
            "total_cost": round(tot, 2),
        }

    # Manual FabricationQuoteActual observations for the approved revision
    actual_rows = (
        db.query(FabricationQuoteActual)
        .filter(
            FabricationQuoteActual.company_id == company_id,
            FabricationQuoteActual.quote_id == quote.id,
        )
        .order_by(FabricationQuoteActual.created_at.desc())
        .all()
    )
    relevant_actuals = [r for r in actual_rows if approved_rev is None or r.quote_revision == approved_rev]
    complete_manual_count = 0
    actuals_by_op: Dict[str, List[Dict[str, Any]]] = {}
    for row in relevant_actuals:
        obs = row.observation_json or {}
        if obs.get("completeness") == "complete":
            complete_manual_count += 1
        op_id = str(obs.get("operation_id") or "")
        actuals_by_op.setdefault(op_id, []).append(obs)

    operation_variances: List[Dict[str, Any]] = []
    for op in op_lines:
        op_id = str(op.get("id") or "")
        est_lab = _to_float(op.get("labor_seconds")) or 0.0
        est_mach = _to_float(op.get("machine_seconds")) or 0.0
        plan_op = plan_ops_by_id.get(op_id, {})
        process = str(plan_op.get("process") or (plan_op.get("recipe") or {}).get("kind") or "manual")
        obs_list = actuals_by_op.get(op_id, [])
        complete_obs = [o for o in obs_list if o.get("completeness") == "complete"]
        act_lab: Optional[float] = None
        act_mach: Optional[float] = None
        lab_ratio: Optional[float] = None
        lab_var_pct: Optional[float] = None
        if complete_obs:
            act_lab = sum(
                (_to_float(o.get("setup_labor_seconds")) or 0.0) + (_to_float(o.get("run_labor_seconds")) or 0.0)
                for o in complete_obs
            )
            act_mach = sum(_to_float(o.get("machine_seconds")) or 0.0 for o in complete_obs)
            if est_lab > 0:
                lab_ratio = round(act_lab / est_lab, 4)
                lab_var_pct = round((act_lab - est_lab) / est_lab * 100.0, 1)
        operation_variances.append(
            {
                "operation_id": op_id,
                "part_id": op.get("part_id"),
                "process": process,
                "estimated_labor_seconds": round(est_lab, 2),
                "estimated_machine_seconds": round(est_mach, 2),
                "manual_observations_count": len(obs_list),
                "complete_observations_count": len(complete_obs),
                "actual_labor_seconds": round(act_lab, 2) if act_lab is not None else None,
                "actual_machine_seconds": round(act_mach, 2) if act_mach is not None else None,
                "labor_ratio": lab_ratio,
                "labor_variance_pct": lab_var_pct,
            }
        )

    # Package-level labor & cost variances
    labor_hours_variance: Optional[float] = None
    labor_hours_variance_pct: Optional[float] = None
    if live_entry_count > 0:
        labor_hours_variance = round(total_live_labor_hours - estimated_labor_hours, 4)
        if estimated_labor_hours > 0:
            labor_hours_variance_pct = round(
                (total_live_labor_hours - estimated_labor_hours) / estimated_labor_hours * 100.0, 1
            )

    cost_variance: Optional[float] = None
    cost_variance_pct: Optional[float] = None
    realized_margin_pct: Optional[float] = None
    margin_leakage_pct_pts: Optional[float] = None
    if actual_job_cost_total is not None and estimated_total_cost is not None:
        cost_variance = round(actual_job_cost_total - estimated_total_cost, 2)
        if estimated_total_cost > 0:
            cost_variance_pct = round((actual_job_cost_total - estimated_total_cost) / estimated_total_cost * 100.0, 1)
        if estimated_selling_price and estimated_selling_price > 0:
            realized_margin_pct = round(
                (estimated_selling_price - actual_job_cost_total) / estimated_selling_price * 100.0, 2
            )
            if estimated_margin_pct is not None:
                margin_leakage_pct_pts = round(estimated_margin_pct - realized_margin_pct, 2)

    completed_wos = sum(1 for wo in work_orders if _status_value(wo.status) == WorkOrderStatus.COMPLETE.value)
    calibration_eligible = approved_rev is not None and (live_entry_count > 0 or complete_manual_count > 0)

    return {
        "quote_id": quote.id,
        "title": quote.title,
        "status": quote.status,
        "approved_revision": approved_rev,
        "erp_quote_id": erp_quote.id if erp_quote else None,
        "erp_quote_number": erp_quote.quote_number if erp_quote else None,
        "linked_work_orders": [
            {
                "id": wo.id,
                "work_order_number": wo.work_order_number,
                "status": _status_value(wo.status),
                "quantity_ordered": float(wo.quantity_ordered or 0.0),
                "quantity_complete": float(wo.quantity_complete or 0.0),
                "quantity_scrapped": float(wo.quantity_scrapped or 0.0),
            }
            for wo in work_orders
        ],
        "estimated": {
            "labor_hours": round(estimated_labor_hours, 4),
            "machine_hours": round(estimated_machine_seconds / 3600.0, 4),
            "total_cost": round(estimated_total_cost, 2) if estimated_total_cost is not None else None,
            "selling_price": round(estimated_selling_price, 2) if estimated_selling_price is not None else None,
            "gross_margin_pct": estimated_margin_pct,
        },
        "actual_production": {
            "live_time_entries_count": live_entry_count,
            "setup_hours": round(setup_hours, 4),
            "run_hours": round(run_hours, 4),
            "inspection_hours": round(inspection_hours, 4),
            "rework_hours": round(rework_hours, 4),
            "downtime_hours": round(downtime_hours, 4),
            "total_live_labor_hours": round(total_live_labor_hours, 4),
            "hidden_factory_rework_pct": hidden_factory_rework_pct,
            "excluded_backfill_import_hours": round(excluded_backfill_hours, 4),
            "job_cost": actual_job_cost_breakdown,
        },
        "variance": {
            "labor_hours_delta": labor_hours_variance,
            "labor_hours_variance_pct": labor_hours_variance_pct,
            "total_cost_delta": cost_variance,
            "total_cost_variance_pct": cost_variance_pct,
            "realized_margin_pct": realized_margin_pct,
            "margin_leakage_pct_pts": margin_leakage_pct_pts,
        },
        "operation_variances": operation_variances,
        "data_completeness": {
            "has_approved_revision": approved_rev is not None,
            "has_handoff_quote": erp_quote is not None,
            "linked_work_order_count": len(work_orders),
            "work_orders_completed_count": completed_wos,
            "live_time_entries_count": live_entry_count,
            "manual_actuals_count": len(relevant_actuals),
            "complete_manual_actuals_count": complete_manual_count,
            "calibration_eligible": calibration_eligible,
        },
        "shadow_only": True,
        "generated_at": datetime.utcnow().isoformat() + "Z",
    }


def _median(vals: Sequence[float]) -> float:
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return 0.5 * (s[mid - 1] + s[mid])


def _sample_var(vals: Sequence[float]) -> float:
    n = len(vals)
    if n < 2:
        return 0.0
    m = sum(vals) / n
    return sum((v - m) ** 2 for v in vals) / (n - 1)


def get_calibration_summary(db: Session, company_id: int) -> Dict[str, Any]:
    """Tenant-scoped shadow-mode Empirical-Bayes calibration readiness across all approved quotes.

    Never auto-applies multipliers; reports per-process data readiness (n >= 20 gate),
    partial-pooled shadow multipliers with 80% predictive intervals, and nearest recent
    analogs for estimator review.
    """
    approved_revs = (
        db.query(FabricationQuoteRevision)
        .filter(
            FabricationQuoteRevision.company_id == company_id,
            FabricationQuoteRevision.action == "approve",
        )
        .all()
    )
    rev_lookup: Dict[Tuple[int, int], Dict[str, Any]] = {
        (r.quote_id, r.revision): (r.snapshot_json or {}) for r in approved_revs
    }

    actuals = (
        db.query(FabricationQuoteActual)
        .filter(FabricationQuoteActual.company_id == company_id)
        .order_by(FabricationQuoteActual.created_at.desc())
        .limit(2000)
        .all()
    )

    # Paired observations per process family: (est_sec, act_sec, log_ratio, analog_meta)
    by_process: Dict[str, List[Tuple[float, float, float, Dict[str, Any]]]] = {}
    all_log_ratios: List[float] = []

    for row in actuals:
        obs = row.observation_json or {}
        if obs.get("completeness") != "complete":
            continue
        snap = rev_lookup.get((row.quote_id, row.quote_revision))
        if not snap:
            continue
        calc = snap.get("calculation") or {}
        plan = snap.get("plan") or {}
        op_id = str(obs.get("operation_id") or "")
        calc_op = next((o for o in (calc.get("operation_lines") or []) if str(o.get("id")) == op_id), None)
        plan_op = next((o for o in (plan.get("operations") or []) if str(o.get("id")) == op_id), None)
        if not calc_op:
            continue
        est_sec = _to_float(calc_op.get("labor_seconds")) or 0.0
        act_sec = (_to_float(obs.get("setup_labor_seconds")) or 0.0) + (_to_float(obs.get("run_labor_seconds")) or 0.0)
        if est_sec <= 0.0 or act_sec <= 0.0:
            continue
        process = str(
            (plan_op or {}).get("process") or ((plan_op or {}).get("recipe") or {}).get("kind") or "manual"
        ).lower()
        lr = math.log(act_sec / est_sec)
        all_log_ratios.append(lr)
        analog = {
            "quote_id": row.quote_id,
            "quote_title": snap.get("title"),
            "quote_revision": row.quote_revision,
            "operation_id": op_id,
            "estimated_labor_seconds": round(est_sec, 1),
            "actual_labor_seconds": round(act_sec, 1),
            "ratio": round(act_sec / est_sec, 3),
            "observed_on": obs.get("observed_on"),
        }
        by_process.setdefault(process, []).append((est_sec, act_sec, lr, analog))

    # Count handed-off quotes & linked WOs for bridge adoption visibility
    handed_off_quotes = (
        db.query(FabricationQuote)
        .filter(
            FabricationQuote.company_id == company_id,
            FabricationQuote.erp_quote_id.isnot(None),
        )
        .all()
    )
    linked_wo_quote_count = 0
    for fq in handed_off_quotes:
        _, wos = _linked_work_orders(db, company_id, fq.erp_quote_id)
        if wos:
            linked_wo_quote_count += 1

    global_mu = (sum(all_log_ratios) / len(all_log_ratios)) if all_log_ratios else 0.0
    within_vars = [_sample_var([item[2] for item in items]) for items in by_process.values() if len(items) >= 4]
    sigma2_within = _median(within_vars) if within_vars else 0.04
    proc_means = [sum(item[2] for item in items) / len(items) for items in by_process.values() if len(items) >= 3]
    tau2_between = max(0.015, _sample_var(proc_means) if len(proc_means) >= 2 else 0.03)
    kappa = sigma2_within / tau2_between

    process_summaries: List[Dict[str, Any]] = []
    for process in sorted(by_process.keys()):
        items = by_process[process]
        n = len(items)
        ratios = [act / est for est, act, _, _ in items]
        lrs = [lr for _, _, lr, _ in items]
        raw_mu = sum(lrs) / n
        post_mu = (n * raw_mu + kappa * global_mu) / (n + kappa)
        obs_var = _sample_var(lrs) if n >= 10 else sigma2_within
        pred_sd = math.sqrt((sigma2_within / (n + kappa)) + obs_var)
        mape = sum(abs(est - act) / act for est, act, _, _ in items) / n * 100.0
        process_summaries.append(
            {
                "process": process,
                "sample_count": n,
                "min_recommended_samples": MIN_CALIBRATION_SAMPLES,
                "data_readiness_status": (
                    "ready_for_shadow_review" if n >= MIN_CALIBRATION_SAMPLES else "insufficient_data"
                ),
                "mean_ratio": round(sum(ratios) / n, 4),
                "median_ratio": round(_median(ratios), 4),
                "baseline_mape_pct": round(mape, 2),
                "shadow_eb_multiplier": round(math.exp(post_mu), 4),
                "shadow_ci80_lower": round(math.exp(post_mu - 1.2816 * pred_sd), 4),
                "shadow_ci80_upper": round(math.exp(post_mu + 1.2816 * pred_sd), 4),
                "recent_analogs": [item[3] for item in items[:5]],
            }
        )

    total_pairs = len(all_log_ratios)
    return {
        "shadow_only": True,
        "min_recommended_samples_per_process": MIN_CALIBRATION_SAMPLES,
        "overall_paired_operations": total_pairs,
        "handed_off_quotes_count": len(handed_off_quotes),
        "quotes_with_linked_work_orders_count": linked_wo_quote_count,
        "overall_readiness_status": (
            "ready_for_shadow_review" if total_pairs >= MIN_CALIBRATION_SAMPLES else "insufficient_data"
        ),
        "by_process": process_summaries,
        "generated_at": datetime.utcnow().isoformat() + "Z",
    }
