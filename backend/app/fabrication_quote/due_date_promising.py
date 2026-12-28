"""Load-aware and contingent-RFQ due-date promising engine.

Pure deterministic domain logic (zero ORM or HTTP imports). Replaces flat fixed
lead-time allowances (e.g., hardcoded 14 days) with shop-load-aware estimates
that incorporate:
  1. Active committed shop backlog per work-center process family.
  2. Expected contingent load from OTHER open quotes weighted by win probability.
  3. This quote's calculated routing hours, engineering time, material lead time,
     and outside-service lead time.
  4. Effective daily capacity per work-center family (explicitly warning when
     falling back to an uncalibrated 8 h/day default).
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

DEFAULT_DAILY_CAPACITY_HOURS = 8.0
NAIVE_FIXED_LEAD_DAYS = 14


def normalize_process_family(raw: str | None) -> str:
    """Map operation process names or work_center_type values to canonical families."""
    text = (raw or "").strip().lower()
    if any(tok in text for tok in ("laser", "plasma", "waterjet", "punch", "cut", "turret", "shear")):
        return "laser"
    if any(tok in text for tok in ("brake", "bend", "form", "press", "roll")):
        return "brake"
    if any(tok in text for tok in ("weld", "tig", "mig", "gmaw", "gtaw", "spot")):
        return "weld"
    if any(tok in text for tok in ("machin", "cnc", "mill", "lathe", "turn", "drill", "tap")):
        return "machining"
    if any(tok in text for tok in ("paint", "powder", "anodiz", "plat", "finish", "heat", "ndt", "outside", "subcon")):
        return "outside"
    if any(tok in text for tok in ("assem", "hardware", "pem", "rivet", "pack")):
        return "assembly"
    return "general"


def add_business_days(start: date, business_days: int) -> date:
    """Advance ``start`` by ``business_days`` weekdays (Mon-Fri)."""
    remaining = max(0, int(business_days))
    current = start
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def extract_quote_process_hours(
    plan: dict[str, Any] | None,
    calculation: dict[str, Any] | None,
) -> tuple[dict[str, float], bool]:
    """Return ``(hours_by_process_family, has_outside_process)`` for a quote."""
    hours: dict[str, float] = {}
    has_outside = False

    ops_by_id: dict[str, dict[str, Any]] = {}
    for op in (plan or {}).get("operations") or []:
        if isinstance(op, dict) and op.get("id"):
            ops_by_id[str(op["id"])] = op
            outside_cost = op.get("outside_cost_per_run")
            if outside_cost is not None:
                try:
                    if Decimal(str(outside_cost)) > 0:
                        has_outside = True
                except Exception:
                    pass
            if normalize_process_family(op.get("process")) == "outside":
                has_outside = True

    op_lines = (calculation or {}).get("operation_lines") or []
    for line in op_lines:
        if not isinstance(line, dict):
            continue
        op_id = str(line.get("id") or "")
        op_def = ops_by_id.get(op_id, {})
        proc = op_def.get("process") or line.get("process") or "general"
        family = normalize_process_family(proc)
        labor_s = float(line["labor_seconds"]) if line.get("labor_seconds") is not None else 0.0
        machine_s = float(line["machine_seconds"]) if line.get("machine_seconds") is not None else 0.0
        elapsed_h = max(labor_s, machine_s) / 3600.0
        if elapsed_h > 0:
            hours[family] = round(hours.get(family, 0.0) + elapsed_h, 4)

    # Fallback when quote has operations defined but hasn't been fully priced yet:
    # reserve a minimal placeholder family entry so backlog on those work centers is still checked.
    if not hours and ops_by_id:
        for op in ops_by_id.values():
            family = normalize_process_family(op.get("process"))
            if family != "outside":
                hours.setdefault(family, 0.5)

    return hours, has_outside


def _money_with_surcharge(base_price: Decimal | None, surcharge_pct: Decimal) -> str | None:
    if base_price is None:
        return None
    factor = Decimal("1") + (surcharge_pct / Decimal("100"))
    val = (base_price * factor).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return format(val, "f")


def compute_due_date_promise(
    *,
    quote_process_hours: dict[str, float],
    committed_backlog_hours: dict[str, float],
    contingent_rfq_hours: dict[str, float],
    daily_capacity_by_family: dict[str, float],
    as_of: date,
    engineering_days: int = 1,
    material_procurement_days: int = 2,
    outside_service_days: int = 0,
    include_contingent_rfq: bool = True,
    buffer_factor: float = 1.15,
    base_selling_price: Decimal | None = None,
    currency: str = "USD",
) -> dict[str, Any]:
    """Compute realistic load-aware + contingent-RFQ promised dates and lead-time tiers."""
    families = sorted(f for f in quote_process_hours.keys() if f != "outside")
    if not families:
        families = ["general"]

    bottlenecks: list[dict[str, Any]] = []
    warnings: list[str] = []
    committed_queue_days_total = 0.0
    contingent_queue_days_total = 0.0
    quote_run_days_total = 0.0

    for family in families:
        this_h = max(0.0, float(quote_process_hours.get(family, 0.0)))
        committed_h = max(0.0, float(committed_backlog_hours.get(family, 0.0)))
        contingent_h = max(0.0, float(contingent_rfq_hours.get(family, 0.0)))
        cap_raw = daily_capacity_by_family.get(family)
        if cap_raw is not None and cap_raw > 0:
            cap_h = float(cap_raw)
            cap_source = "work_centers"
        else:
            cap_h = DEFAULT_DAILY_CAPACITY_HOURS
            cap_source = "uncalibrated_default"
            warnings.append(
                f"No active work center configured for '{family}'; using uncalibrated default {DEFAULT_DAILY_CAPACITY_HOURS:.1f} h/day."
            )

        committed_days = (committed_h + this_h) / cap_h
        effective_contingent_h = contingent_h if include_contingent_rfq else 0.0
        total_load_h = committed_h + effective_contingent_h + this_h
        projected_days = total_load_h / cap_h
        run_only_days = this_h / cap_h

        committed_queue_days_total += committed_days
        contingent_queue_days_total += projected_days
        quote_run_days_total += run_only_days

        if projected_days >= 10.0:
            util_status = "congested"
        elif projected_days >= 5.0:
            util_status = "tight"
        else:
            util_status = "normal"

        bottlenecks.append(
            {
                "process_family": family,
                "committed_backlog_hours": round(committed_h, 2),
                "contingent_rfq_hours": round(contingent_h, 2),
                "this_quote_hours": round(this_h, 2),
                "effective_daily_capacity_hours": round(cap_h, 2),
                "capacity_source": cap_source,
                "projected_queue_days": round(projected_days, 2),
                "utilization_status": util_status,
            }
        )

    base_non_shop_days = max(0, engineering_days) + max(0, material_procurement_days) + max(0, outside_service_days)
    committed_only_days = max(1, base_non_shop_days + math.ceil(committed_queue_days_total * buffer_factor))
    standard_days = max(1, base_non_shop_days + math.ceil(contingent_queue_days_total * buffer_factor))

    # Expedite compresses queue wait via priority dispatch / overtime; Rush uses dedicated overtime slot.
    min_run_days = max(1, math.ceil(quote_run_days_total))
    expedite_shop_days = max(min_run_days, math.ceil(contingent_queue_days_total * 0.65))
    rush_shop_days = max(min_run_days, math.ceil(contingent_queue_days_total * 0.40))

    expedite_days = max(1, min(standard_days, base_non_shop_days + expedite_shop_days))
    rush_days = max(1, min(expedite_days, base_non_shop_days + rush_shop_days))

    if any(b["utilization_status"] == "congested" for b in bottlenecks):
        warnings.append(
            "One or more required work-center families are congested (>= 10 business days of projected load)."
        )

    at_risk_if_fixed = standard_days > NAIVE_FIXED_LEAD_DAYS
    if at_risk_if_fixed:
        warnings.append(
            f"A flat {NAIVE_FIXED_LEAD_DAYS}-day promise is at risk: projected load requires {standard_days} business days."
        )

    lead_time_tiers = [
        {
            "tier_code": "standard",
            "label": "Standard (Load-Aware)",
            "business_days": standard_days,
            "promised_date": add_business_days(as_of, standard_days).isoformat(),
            "rush_surcharge_pct": "0",
            "selling_price": _money_with_surcharge(base_selling_price, Decimal("0")),
            "currency": currency,
            "capacity_status": (
                "congested"
                if any(b["utilization_status"] == "congested" for b in bottlenecks)
                else "tight" if any(b["utilization_status"] == "tight" for b in bottlenecks) else "normal"
            ),
        },
        {
            "tier_code": "expedite",
            "label": "Expedite (Priority Queue / +15%)",
            "business_days": expedite_days,
            "promised_date": add_business_days(as_of, expedite_days).isoformat(),
            "rush_surcharge_pct": "15",
            "selling_price": _money_with_surcharge(base_selling_price, Decimal("15")),
            "currency": currency,
            "capacity_status": "overtime_recommended" if expedite_days < standard_days else "normal",
        },
        {
            "tier_code": "rush",
            "label": "Rush (Dedicated Overtime / +30%)",
            "business_days": rush_days,
            "promised_date": add_business_days(as_of, rush_days).isoformat(),
            "rush_surcharge_pct": "30",
            "selling_price": _money_with_surcharge(base_selling_price, Decimal("30")),
            "currency": currency,
            "capacity_status": "management_approval_required",
        },
    ]

    return {
        "as_of": as_of.isoformat(),
        "include_contingent_rfq": include_contingent_rfq,
        "buffer_factor": buffer_factor,
        "allowances": {
            "engineering_days": engineering_days,
            "material_procurement_days": material_procurement_days,
            "outside_service_days": outside_service_days,
        },
        "comparison": {
            "naive_fixed_days": NAIVE_FIXED_LEAD_DAYS,
            "committed_only_days": committed_only_days,
            "load_and_contingent_days": standard_days,
            "contingent_rfq_delta_days": max(0, standard_days - committed_only_days),
            "at_risk_if_fixed_promise": at_risk_if_fixed,
        },
        "recommended_standard_days": standard_days,
        "recommended_due_date": add_business_days(as_of, standard_days).isoformat(),
        "lead_time_tiers": lead_time_tiers,
        "bottlenecks": bottlenecks,
        "warnings": warnings,
    }
