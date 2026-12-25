"""Andon SLA windows and escalation-tier arithmetic.

One reader for the configurable lead / supervisor / manager thresholds so the
create path, the live board, and the 5-minute worker cannot disagree.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from app.core.config import settings
from app.core.time_utils import ensure_utc
from app.models.work_order_blocker import WorkOrderBlockerSeverity

# Glossary benchmark: lead 60-90 s, supervisor 5 min, manager 15-30 min.
# Per-severity multipliers keep a critical call tighter than a low one.
_SEVERITY_MULTIPLIER = {
    WorkOrderBlockerSeverity.CRITICAL.value: 0.5,
    WorkOrderBlockerSeverity.HIGH.value: 1.0,
    WorkOrderBlockerSeverity.MEDIUM.value: 2.0,
    WorkOrderBlockerSeverity.LOW.value: 3.0,
}

MAX_ESCALATION_TIER = 3

ANDON_BUTTON_CATEGORIES = {
    "material": "material_missing",
    "tooling_machine": "machine_down",
    "quality_drawing": "quality_hold",
    "supervisor": "other",
}

ANDON_BUTTON_TITLES = {
    "material": "Andon: Material",
    "tooling_machine": "Andon: Tooling / Machine",
    "quality_drawing": "Andon: Quality / Drawing",
    "supervisor": "Andon: Supervisor",
}

ANDON_CATEGORY_TITLES = {
    "material_missing": "Material Missing",
    "machine_down": "Machine Down",
    "tooling_missing": "Tooling Missing",
    "quality_hold": "Quality Hold",
    "labor_unavailable": "Labor Unavailable",
    "engineering_question": "Engineering Question",
    "previous_operation": "Previous Operation",
    "other": "Other",
}


def _multiplier(severity: Optional[str]) -> float:
    return _SEVERITY_MULTIPLIER.get((severity or "").lower(), 1.0)


def lead_sla_minutes(severity: Optional[str] = None) -> int:
    raw = float(settings.ANDON_SLA_LEAD_MINUTES) * _multiplier(severity)
    return max(1, int(round(raw)))


def supervisor_sla_minutes(severity: Optional[str] = None) -> int:
    raw = float(settings.ANDON_SLA_SUPERVISOR_MINUTES) * _multiplier(severity)
    return max(1, int(round(raw)))


def manager_sla_minutes(severity: Optional[str] = None) -> int:
    raw = float(settings.ANDON_SLA_MANAGER_MINUTES) * _multiplier(severity)
    return max(1, int(round(raw)))


def sla_minutes_for_tier(tier: int, severity: Optional[str] = None) -> int:
    if tier <= 0:
        return lead_sla_minutes(severity)
    if tier == 1:
        return supervisor_sla_minutes(severity)
    return manager_sla_minutes(severity)


def andon_clock_started_at(blocker) -> Optional[datetime]:
    """When this Andon call's SLA and board elapsed timer start.

    A flagged ordinary hold keeps its original ``reported_at`` and starts the
    Andon clock at ``andon_raised_at``. A pre-158 Andon row with no stamp
    falls back to ``reported_at``.
    """
    started = getattr(blocker, "andon_raised_at", None)
    if started is not None:
        return started
    return getattr(blocker, "reported_at", None)


def due_escalation_tier(
    *,
    reported_at: Optional[datetime],
    current_tier: int,
    severity: Optional[str],
    now: datetime,
    sla_minutes: Optional[int] = None,
) -> int:
    """Highest tier whose SLA has elapsed since the call was raised.

    Tier 0 is the raise itself. Crossing the lead window moves to 1, the
    supervisor window to 2, and the manager window to 3. The worker never
    lowers a tier.
    """
    if reported_at is None:
        return current_tier
    reported_utc = ensure_utc(reported_at)
    now_utc = ensure_utc(now)
    if reported_utc is None or now_utc is None:
        return current_tier
    elapsed = now_utc - reported_utc
    if elapsed < timedelta(0):
        return current_tier
    # A missing sla_minutes is a pre-Andon / ordinary hold. Callers that escalate
    # must skip those rows; this fallback is only for an Andon call whose stamp
    # was lost, never a reason to put an ordinary hold on the short Andon clock.
    lead = timedelta(minutes=sla_minutes if sla_minutes else lead_sla_minutes(severity))
    supervisor = timedelta(minutes=supervisor_sla_minutes(severity))
    manager = timedelta(minutes=manager_sla_minutes(severity))
    due = 0
    if elapsed >= lead:
        due = 1
    if elapsed >= lead + supervisor:
        due = 2
    if elapsed >= lead + supervisor + manager:
        due = 3
    return max(current_tier, min(due, MAX_ESCALATION_TIER))
