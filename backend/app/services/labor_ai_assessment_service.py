"""Labor AI's read of a labor entry: the verdict, the reasons, the suggested clock-out (PURE READ).

``assess_entries`` judges a batch of time entries against Labor AI's rules (spec section 3.3):
closed entries are approvable when they match what Labor AI has learned (or are plainly
plausible), open entries are closable when the evidence says the clock was forgotten, and
everything unusual waits for a person with a suggested fix. It writes NOTHING -- no row, no
audit, no event -- and every query carries ``company_id``. The sweep, Labor Review, the clock
prompts and the summaries all read verdicts from here, and every view, count, alert and
summary reads them through ONE helper, :func:`effective_verdict`.

Evidence, in order of trust:

* hard anchors: a valid same-machine handoff (``next_clock_in_same_wc``, Admin-listed
  single-job work centers only) and the operator's own "I already stopped" answer;
* soft anchors: a learned duration, the shift end, the operation's completion (an UPPER bound
  only -- force-complete stamps ``actual_end`` days later), the last activity.
  ``wo.updated_at`` is never evidence.

Overlapping clocks are routine (owner ruling 2026-12-07: several laser nests open on one laser,
a fitter on four fit-up jobs at once). An overlap or a concurrent batch is never a reason to
need a person, and another clock-in never ends or bounds a clock except a later clock-in on the
SAME machine when that machine is an Admin-listed single-job work center (none by default):
there it is a handoff, so an open clock closes at it and a closed clock that ran past it is
offered the one-click correction (``overlap_same_machine``) instead of being approved at a
length the shop's own setting gives to the next job. Learned checks judge an overlapping clock on its SHARE of
the concurrent time -- the same basis the learner stores (``_judgement``) -- and convert a
learned share back to wall-clock time before suggesting a close by integrating the entry's own
sharing segments up to it (``_learned_end`` for an open clock over its raw clock; for a CLOSED
one -- the band edge and the long-entry re-run -- ``_closed_share_reached_at`` on the judged
basis, solved so the corrected record re-judges at the target even where its own weight moves
with its length), never by an average wall/share ratio over the whole entry.

Batched reads (full mode), regardless of row count: the operations of the entries' work orders
with their live nests (contexts + sibling numbers), same-user / same-operation neighbours, own
audit activity, Labor AI's close decisions, the person-made unapprovals and pre-137 set-clock-out
evidence, the users' roles, and one standards query. Prompt mode (the floor polls) runs only the
operations, neighbours and standards queries and reads activity from ``operation.last_reported_at``.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence, Set, Tuple

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.labor_ai import LaborAiDecision
from app.models.laser_nest import LaserNest
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import User, UserRole
from app.models.work_order import OperationStatus, WorkOrderOperation
from app.services import labor_stats as stats
from app.services.labor_ai_explain import ExplainContext, explain
from app.services.labor_ai_types import Assessment, OperationContext, ResolvedStandard, SuccessorRef
from app.services.labor_review_service import (
    LABOR_REVIEW_ROLES,
    LONG_ENTRY_HOURS,
    LONG_ZERO_PIECES_HOURS,
    UNAPPROVE_AUDIT_ACTIONS,
)
from app.services.labor_samples import (
    BATCH_GAP_MINUTES,
    CHUNK,
    SET_CLOCK_OUT_ACTIONS,
    WORK_CENTER_P90_MIN_ENTRIES,
    EntryRow,
    OpRow,
    backfill_signals,
    classify_close_source,
    cnc_file_key,
    effective_intervals,
    entry_density,
    handoff_successor,
    is_quick_entry,
    normalize_cnc,
    operation_key,
    work_center_key,
)
from app.services.labor_shift import NO_SHIFT_IDLE_HOURS, entry_shift_end, entry_shift_name
from app.services.labor_standards_service import NEST_KINDS, StandardsIndex, expected_hours
from app.services.laser_nest_text import normalize_material, normalize_sheet_size, normalize_thickness
from app.services.production_calendar import ProductionCalendar
from app.services.work_order_state_service import TERMINAL_WO_STATUSES, operation_target_quantity

# --------------------------------------------------------------------------------------
# Code constants (an Admin cannot widen any of these)
# --------------------------------------------------------------------------------------
HANDOFF_GRACE_MINUTES = 30
ALERT_AFTER_SHIFT_END_MINUTES = 30
AUTO_CLOSE_MIN_CONFIDENCE = 0.75
RULES_MAX_HOURS_NO_HISTORY = 4.0
RULES_MIN_HOURS_CAP = 2.0
RULES_P90_FACTOR = 1.25
PROMPT_STALE_MINUTES = 60
# A handoff counts only when the successor clocked in within the entry's shift (+60 min), or
# within 10 h of the clock-in when there is no shift.
HANDOFF_SHIFT_SLACK = timedelta(minutes=60)
HANDOFF_NO_SHIFT_MAX = timedelta(hours=10)
CROSSES_SHIFT_SLACK = timedelta(minutes=60)
# "Real activity" before the shift end that makes the shift end a confident close.
REAL_ACTIVITY_WINDOW = timedelta(minutes=45)
LAST_ACTIVITY_PAD = timedelta(minutes=15)
VETO_FACTOR = 3.0
OPERATOR_STOPPED_MIN_ESTIMATE = 0.5
OPERATOR_STOPPED_CONFIDENCE = 0.8
MAX_CONFIDENCE = 0.95
# Reasons that keep an open clock from an automatic close on every path (a person decides).
BLOCKING_REASONS = frozenset({"activity_after_shift_end", "operator_stopped", "conflicting_activity"})

LABOR_TYPES = (TimeEntryType.SETUP, TimeEntryType.RUN, TimeEntryType.REWORK, TimeEntryType.INSPECTION)
LABOR_TYPE_VALUES = tuple(t.value for t in LABOR_TYPES)
NON_LABOR_TYPES = (TimeEntryType.BREAK, TimeEntryType.DOWNTIME)
PIECE_BEARING = (TimeEntryType.RUN.value, TimeEntryType.REWORK.value)

Mode = Literal["full", "prompt"]


def _enum(value: Any) -> Optional[str]:
    if value is None:
        return None
    return getattr(value, "value", value)


# --------------------------------------------------------------------------------------
# effective_verdict: ONE helper for every view, count, alert and summary
# --------------------------------------------------------------------------------------
def effective_verdict(assessment: Optional[Assessment], settings: Any) -> Optional[str]:
    """The verdict as the settings make it act.

    ``auto_closable`` with ``auto_close`` off reads ``needs_review`` (it keeps its suggestion;
    a person's Accept closes it). ``auto_approvable`` stays ``auto_approvable`` either way --
    shown as "Ready to approve" for a person to bulk-approve when ``auto_approve`` is off.
    """
    if assessment is None:
        return None
    if assessment.verdict == "auto_closable" and not bool(getattr(settings, "auto_close", False)):
        return "needs_review"
    return assessment.verdict


# --------------------------------------------------------------------------------------
# The batch's reads
# --------------------------------------------------------------------------------------
@dataclass
class _OpInfo:
    id: int
    work_order_id: int
    operation_number: Optional[str]
    has_nest: bool = False
    cnc_number: Optional[str] = None
    cnc_file_name: Optional[str] = None
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None
    name: Optional[str] = None


@dataclass
class _Bundle:
    company_id: int
    now: datetime
    settings: Any
    calendar: ProductionCalendar
    mode: Mode
    single_job: frozenset
    standards: StandardsIndex
    ops: Dict[int, _OpInfo]
    siblings: Dict[int, List[Tuple[int, Optional[str]]]]
    by_user: Dict[int, List[EntryRow]]
    by_op: Dict[int, List[EntryRow]]
    op_names: Dict[int, Optional[str]]
    activity: Dict[Tuple[int, int], datetime]
    close_anchor: Dict[int, Optional[str]]
    revoked: Set[int]
    supervisor_hits: Set[int]
    reviewers: Set[int]
    contexts: Dict[int, OperationContext] = field(default_factory=dict)
    # entry id -> backfill signal (ruling B, derived on read; see ``labor_samples.backfill_signal``).
    backfill: Dict[int, str] = field(default_factory=dict)
    # operation id -> its earliest clock-in over ALL time (full mode), so "the operation's first
    # entry" is not decided from the neighbour window alone.
    op_first_clock_in: Dict[int, datetime] = field(default_factory=dict)
    rate_cache: Dict[Tuple[int, Optional[int]], Optional[float]] = field(default_factory=dict)
    eff_cache: Dict[int, Dict[int, List[Tuple[datetime, datetime]]]] = field(default_factory=dict)


def _entry_row(te: Any) -> EntryRow:
    return EntryRow(
        id=te.id,
        user_id=te.user_id,
        operation_id=te.operation_id,
        work_center_id=te.work_center_id,
        entry_type=_enum(te.entry_type) or "",
        clock_in=te.clock_in,
        clock_out=te.clock_out,
        source=te.source,
        clock_out_source=te.clock_out_source,
        quantity_produced=float(te.quantity_produced or 0),
        quantity_scrapped=float(te.quantity_scrapped or 0),
        still_working_confirmed_at=te.still_working_confirmed_at,
    )


def _floors_by(entries: Sequence[TimeEntry], key, slack: timedelta) -> Dict[int, datetime]:
    """Per key (a user or an operation id): its earliest clock-in among ``entries``, minus ``slack``."""
    floors: Dict[int, datetime] = {}
    for entry in entries:
        value = key(entry)
        if value is None:
            continue
        floor = entry.clock_in - slack
        if value not in floors or floor < floors[value]:
            floors[value] = floor
    return floors


def _bounded_clause(column, timestamp, floors: Dict[int, datetime]):
    """``OR(column IN (...) AND timestamp >= day)`` with keys bucketed by their floor's UTC day.

    Each key reads back only to its OWN earliest entry, so one months-old open clock no longer
    widens every other user's read to months; bucketing by day (rounded down, a superset) keeps
    the predicate count to the number of distinct floor days.
    """
    buckets: Dict[datetime, List[int]] = defaultdict(list)
    for value, floor in floors.items():
        buckets[floor.replace(hour=0, minute=0, second=0, microsecond=0)].append(value)
    return or_(*(and_(column.in_(sorted(values)), timestamp >= day) for day, values in sorted(buckets.items())))


def _load_neighbours(db: Session, company_id: int, entries: Sequence[TimeEntry]) -> List[Any]:
    """Same-user entries since that user's earliest clock-in (-1 day), plus other users' on the same operations
    since that operation's earliest clock-in (-1 day)."""
    if not entries:
        return []
    te = TimeEntry
    clauses = [_bounded_clause(te.user_id, te.clock_in, _floors_by(entries, lambda e: e.user_id, timedelta(days=1)))]
    op_floors = _floors_by(entries, lambda e: e.operation_id, timedelta(days=1))
    if op_floors:
        clauses.append(_bounded_clause(te.operation_id, te.clock_in, op_floors))
    return list(
        db.execute(
            select(
                te.id,
                te.user_id,
                te.operation_id,
                te.work_center_id,
                te.entry_type,
                te.clock_in,
                te.clock_out,
                te.source,
                te.clock_out_source,
                te.quantity_produced,
                te.quantity_scrapped,
                te.still_working_confirmed_at,
            ).where(te.company_id == company_id, or_(*clauses))
        ).all()
    )


def _load_op_first_clock_in(db: Session, company_id: int, op_ids: Iterable[Optional[int]]) -> Dict[int, datetime]:
    """Each operation's earliest clock-in over all time (tenant-scoped; one grouped query per chunk)."""
    ids = sorted({op_id for op_id in op_ids if op_id is not None})
    result: Dict[int, datetime] = {}
    for i in range(0, len(ids), CHUNK):
        rows = db.execute(
            select(TimeEntry.operation_id, func.min(TimeEntry.clock_in))
            .where(TimeEntry.company_id == company_id, TimeEntry.operation_id.in_(ids[i : i + CHUNK]))
            .group_by(TimeEntry.operation_id)
        ).all()
        result.update({row[0]: row[1] for row in rows if row[0] is not None and row[1] is not None})
    return result


def _load_ops(db: Session, company_id: int, wo_ids: Iterable[int], op_ids: Iterable[int]) -> Dict[int, _OpInfo]:
    """Operations of the entries' work orders and of every neighbour, with their live nest (one query)."""
    wo_ids = sorted(set(wo_ids))
    op_ids = sorted(set(op_ids))
    if not wo_ids and not op_ids:
        return {}
    op = WorkOrderOperation
    ln = LaserNest
    clause = []
    if wo_ids:
        clause.append(op.work_order_id.in_(wo_ids))
    if op_ids:
        clause.append(op.id.in_(op_ids))
    rows = db.execute(
        select(
            op.id,
            op.work_order_id,
            op.operation_number,
            op.name,
            ln.id,
            ln.cnc_number,
            ln.cnc_file_name,
            ln.material,
            ln.thickness,
            ln.sheet_size,
        )
        .select_from(op)
        .outerjoin(ln, and_(ln.work_order_operation_id == op.id, ln.company_id == company_id, ln.is_deleted.is_(False)))
        .where(op.company_id == company_id, or_(*clause))
    ).all()
    result: Dict[int, _OpInfo] = {}
    for row in sorted(rows, key=lambda r: (r[0], r[4] if r[4] is not None else 0)):
        if row[0] in result:
            continue
        result[row[0]] = _OpInfo(
            id=row[0],
            work_order_id=row[1],
            operation_number=row[2],
            name=row[3],
            has_nest=row[4] is not None,
            cnc_number=row[5],
            cnc_file_name=row[6],
            material=row[7],
            thickness=row[8],
            sheet_size=row[9],
        )
    return result


def _load_activity(db: Session, company_id: int, entries: Sequence[TimeEntry]) -> Dict[Tuple[int, int], datetime]:
    """The newest operation activity per (user, operation) of ``entries``, each user read back only
    to their own earliest clock-in (never one global minimum)."""
    ops = sorted({e.operation_id for e in entries if e.operation_id is not None})
    floors = _floors_by(entries, lambda e: e.user_id, timedelta(0))
    if not floors or not ops:
        return {}
    rows = db.execute(
        select(AuditLog.user_id, AuditLog.resource_id, func.max(AuditLog.timestamp))
        .where(
            AuditLog.company_id == company_id,
            AuditLog.resource_type == "work_order_operation",
            AuditLog.resource_id.in_(ops),
            _bounded_clause(AuditLog.user_id, AuditLog.timestamp, floors),
        )
        .group_by(AuditLog.user_id, AuditLog.resource_id)
    ).all()
    return {(uid, rid): ts for uid, rid, ts in rows if uid is not None and rid is not None and ts is not None}


def _load_close_anchors(db: Session, company_id: int, entry_ids: Iterable[int]) -> Dict[int, Optional[str]]:
    ids = sorted(set(entry_ids))
    if not ids:
        return {}
    rows = db.execute(
        select(LaborAiDecision.time_entry_id, LaborAiDecision.anchor).where(
            LaborAiDecision.company_id == company_id,
            LaborAiDecision.time_entry_id.in_(ids),
            LaborAiDecision.action == "close",
            LaborAiDecision.mode == "automatic",
        )
    ).all()
    return {entry_id: anchor for entry_id, anchor in rows}


def _load_person_evidence(db: Session, company_id: int, entry_ids: Iterable[int]) -> Tuple[Set[int], Set[int]]:
    """(person unapprovals, pre-137 set-clock-out rows) for closed entries -- one audit query."""
    ids = sorted(set(entry_ids))
    if not ids:
        return set(), set()
    rows = db.execute(
        select(AuditLog.resource_id, AuditLog.action).where(
            AuditLog.company_id == company_id,
            AuditLog.resource_type == "time_entry",
            AuditLog.action.in_(tuple(UNAPPROVE_AUDIT_ACTIONS) + tuple(SET_CLOCK_OUT_ACTIONS)),
            AuditLog.resource_id.in_(ids),
        )
    ).all()
    revoked: Set[int] = set()
    supervisor: Set[int] = set()
    for resource_id, action in rows:
        if action in UNAPPROVE_AUDIT_ACTIONS:
            revoked.add(resource_id)
        else:
            supervisor.add(resource_id)
    return revoked, supervisor


def _load_reviewers(db: Session, company_id: int, user_ids: Iterable[int]) -> Set[int]:
    ids = sorted(set(user_ids))
    if not ids:
        return set()
    rows = db.execute(select(User.id, User.role, User.is_superuser).where(User.id.in_(ids))).all()
    reviewer_roles = set(LABOR_REVIEW_ROLES) | {UserRole.PLATFORM_ADMIN}
    return {uid for uid, role, superuser in rows if bool(superuser) or role in reviewer_roles}


# --------------------------------------------------------------------------------------
# Contexts
# --------------------------------------------------------------------------------------
def _context(entry: TimeEntry, info: Optional[_OpInfo], siblings, wc_name: Optional[str]) -> OperationContext:
    op = entry.operation
    wo = entry.work_order
    wc_id = entry.work_center_id if entry.work_center_id is not None else (op.work_center_id if op else None)
    part_id = (op.component_part_id if op is not None else None) or (wo.part_id if wo is not None else None)
    key = operation_key(op.id, op.operation_number, op.sequence, op.name, siblings) if op is not None else None
    has_nest = bool(info and info.has_nest)
    return OperationContext(
        work_center_id=wc_id,
        part_id=part_id,
        operation_key=key,
        is_laser=has_nest,
        cnc_number=normalize_cnc(info.cnc_number) if has_nest and info else None,
        cnc_file_key=cnc_file_key(info.cnc_file_name) if has_nest and info else None,
        material=normalize_material(info.material) if has_nest and info else None,
        thickness=normalize_thickness(info.thickness) if has_nest and info else None,
        sheet_size=normalize_sheet_size(info.sheet_size) if has_nest and info else None,
        operation_id=entry.operation_id,
        work_center_name=wc_name,
    )


def _nest_context(info: _OpInfo, work_center_id: Optional[int]) -> OperationContext:
    """A laser nest operation's context at ``work_center_id`` -- enough to resolve its OWN nest key."""
    return OperationContext(
        work_center_id=work_center_id,
        is_laser=True,
        cnc_number=normalize_cnc(info.cnc_number),
        cnc_file_key=cnc_file_key(info.cnc_file_name),
        material=normalize_material(info.material),
        thickness=normalize_thickness(info.thickness),
        sheet_size=normalize_sheet_size(info.sheet_size),
        operation_id=info.id,
    )


# --------------------------------------------------------------------------------------
# Small evidence helpers
# --------------------------------------------------------------------------------------
def _user_entries(b: _Bundle, entry: TimeEntry) -> List[EntryRow]:
    return b.by_user.get(entry.user_id, [])


def _effective(b: _Bundle, user_id: int) -> Dict[int, List[Tuple[datetime, datetime]]]:
    cached = b.eff_cache.get(user_id)
    if cached is not None:
        return cached
    rows = [r for r in b.by_user.get(user_id, []) if r.entry_type in LABOR_TYPE_VALUES]
    result = effective_intervals(
        rows,
        now=b.now,
        single_job_wc_ids=b.single_job,
        activity=b.activity,
        break_windows=list(getattr(b.settings, "learning_break_windows", None) or ()),
        tz=b.calendar.tz,
    )
    b.eff_cache[user_id] = result
    return result


def _job(row: EntryRow) -> Any:
    return row.operation_id if row.operation_id is not None else ("entry", row.id)


def _nest_rate(b: _Bundle, operation_id: Optional[int], work_center_id: Optional[int]) -> Optional[float]:
    """Hours per sheet of the operation's OWN nest at that laser (veto gate, leave-one-out), or None.

    The weight a shared machine segment uses together with the sheet density, exactly as the
    learner's ``_PriorLookup.nest_rate`` (owner ruling A): only a nest key, never a sheet row.
    """
    if operation_id is None:
        return None
    info = b.ops.get(operation_id)
    if info is None or not info.has_nest:
        return None
    key = (operation_id, work_center_id)
    if key not in b.rate_cache:
        resolved = b.standards.resolve(_nest_context(info, work_center_id), purpose="veto")
        b.rate_cache[key] = (
            resolved.hours_per_unit if resolved is not None and resolved.key_kind in NEST_KINDS else None
        )
    return b.rate_cache[key]


def _machine_others(
    b: _Bundle, user_id: int, work_center_id: Optional[int], members: Set[Any], eff: Dict[int, List[Any]]
) -> Dict[int, List[Tuple[Any, Tuple[datetime, datetime], Optional[float], Optional[float]]]]:
    """The person's OTHER jobs at the same work center, as ``(job, piece, density, rate)`` (the machine share).

    The density (sheets booked per hour of the entry) and the job's own nest rate weight the
    share exactly as the learner does; a backfilled entry (ruling B) takes no share of a real
    clock it overlaps.
    """
    others = [
        (_job(row), piece, entry_density(row, eff.get(row.id, [])), _nest_rate(b, row.operation_id, work_center_id))
        for row in b.by_user.get(user_id, [])
        if row.entry_type in LABOR_TYPE_VALUES
        and row.work_center_id == work_center_id
        and _job(row) not in members
        and row.id not in b.backfill
        for piece in eff.get(row.id, [])
    ]
    return {user_id: others}


def _own_row(b: _Bundle, entry: TimeEntry) -> EntryRow:
    """The judged entry as the bundle holds it (falls back to the caller's row)."""
    for row in b.by_user.get(entry.user_id, []):
        if row.id == entry.id:
            return row
    return _entry_row(entry)


def _entry_hours(b: _Bundle, entry: TimeEntry, basis: str) -> float:
    """The entry's hours on the basis the learner stores for ``basis`` (owner ruling 2026-12-07).

    Person basis: its split-concurrent share of the person's time. Machine basis (laser kinds):
    its share of the machine's time -- its own effective time shared with any other job the same
    person held open at the same work center at once, weighted exactly as the learner weights it
    (each nest's expected machine time, else sheets, else evenly; ``labor_stats.shared_segments``).
    Without an overlap both are the entry's own effective time.
    """
    eff = _effective(b, entry.user_id)
    own = eff.get(entry.id, [])
    if basis != "person":
        if entry.operation_id is None:
            return stats.intervals_hours(own)
        return stats.share_hours(_machine_segments(b, entry, eff))
    shares = stats.split_concurrent(_person_intervals(b, entry, eff))
    return float(shares.get(entry.id, 0.0))


def _machine_segments(
    b: _Bundle,
    entry: TimeEntry,
    eff: Dict[int, List[Tuple[datetime, datetime]]],
    until: Optional[datetime] = None,
) -> List[Tuple[datetime, datetime, float]]:
    """The entry's machine-basis segments with the divisor the share used (weighted or even).

    ``until`` re-cuts the entry as if it had been clocked out then with the SAME units booked --
    the record a suggested correction would leave. Its own density (units per hour of its own
    effective time, the weight of its job in a weighted segment) is recomputed over the shorter
    time, exactly as the judgement would recompute it after the correction.
    """
    own = eff.get(entry.id, [])
    if until is not None:
        own = [(s, min(e, until)) for s, e in own if min(e, until) > s]
    density = entry_density(_own_row(b, entry), own)
    rate = _nest_rate(b, entry.operation_id, entry.work_center_id)
    others = _machine_others(b, entry.user_id, entry.work_center_id, {entry.operation_id}, eff)
    return stats.shared_segments({entry.user_id: [(s, e, density, rate) for s, e in own]}, others)


def _person_intervals(
    b: _Bundle, entry: TimeEntry, eff: Dict[int, List[Tuple[datetime, datetime]]]
) -> List[Tuple[int, Tuple[datetime, datetime]]]:
    """The person's labor intervals the person-basis split shares (a backfill takes no share)."""
    return [
        (entry_id, piece)
        for entry_id, pieces in eff.items()
        if entry_id == entry.id or entry_id not in b.backfill
        for piece in pieces
    ]


def _entry_segments(b: _Bundle, entry: TimeEntry, basis: str) -> List[Tuple[datetime, datetime, float]]:
    """The closed entry's effective time cut into segments with the divisor ``k`` of each.

    Exactly the basis :func:`_entry_hours` judges on -- ``share_hours`` of these segments IS the
    judged hours -- so a share-hours instant converted back through them
    (``labor_stats.share_reached_at``) is on the same basis as the hours it was compared with.
    """
    eff = _effective(b, entry.user_id)
    own = eff.get(entry.id, [])
    if basis != "person":
        if entry.operation_id is None:
            return [(s, e, 1.0) for s, e in sorted(own) if e > s]
        return _machine_segments(b, entry, eff)
    return stats.concurrent_segments(_person_intervals(b, entry, eff), entry.id)


# Bisection steps for the self-consistent instant: 2**-50 of the clock is far below a microsecond.
_SOLVE_BISECTIONS = 50
# Fixed-point steps that tighten the upper bracket before the bisection (each stays at or above the
# LATEST self-consistent instant, so a non-monotone share cannot pull the answer earlier than it).
_SOLVE_FIXED_POINT_STEPS = 20


def _closed_share_reached_at(
    b: _Bundle, entry: TimeEntry, basis: str, target_hours: float, *, extrapolate: bool
) -> Optional[datetime]:
    """The clock-out at which a CLOSED entry, re-judged with that clock-out, has a share of ``target_hours``.

    The judged basis (:func:`_entry_segments`, so ``share_hours`` of them IS the judged hours),
    integrated segment by segment (``labor_stats.share_reached_at``). On the person basis and on
    an even or rate-free split the divisor of each segment does not depend on the entry's own
    length, so that integration is already the answer. On a WEIGHTED machine segment it does: the
    entry's weight is its own density (units / its own effective hours), so a shorter clock with
    the same units weighs more and takes a larger share of every segment it still covers.
    Integrating at the current density would then suggest a clock-out whose corrected record is
    still above ``target_hours`` -- each Accept would produce another suggestion. So when the
    corrected record would exceed the target, solve for the instant where the re-weighted share
    equals it: fixed-point steps from above (never earlier than the latest such instant), then a
    bisection whose lower end always re-judges at or below the target. That lower end is returned.

    None when the target is not reached inside the entry and ``extrapolate`` is off; with
    ``extrapolate`` the last share count holds past the clock-out (so the instant lands after it
    and offers no correction). None with no judged segments.
    """
    segments = _entry_segments(b, entry, basis)
    first = stats.share_reached_at(segments, target_hours, extrapolate=False)
    if first is None:
        return stats.share_reached_at(segments, target_hours) if extrapolate else None
    if basis == "person" or entry.operation_id is None:
        return first
    eff = _effective(b, entry.user_id)

    def corrected_share(until: datetime) -> float:
        return stats.share_hours(_machine_segments(b, entry, eff, until=until))

    if corrected_share(first) <= target_hours:
        return first
    hi = first
    for _ in range(_SOLVE_FIXED_POINT_STEPS):
        nxt = stats.share_reached_at(_machine_segments(b, entry, eff, until=hi), target_hours, extrapolate=False)
        if nxt is None or nxt >= hi:
            break
        if corrected_share(nxt) <= target_hours:
            return nxt
        hi = nxt
    lo = entry.clock_in
    for _ in range(_SOLVE_BISECTIONS):
        mid = lo + (hi - lo) / 2
        if mid <= lo or mid >= hi:
            break
        if corrected_share(mid) <= target_hours:
            lo = mid
        else:
            hi = mid
    return lo


def _band_edge_at(b: _Bundle, entry: TimeEntry, basis: str, edge_hours: float) -> Optional[datetime]:
    """The clock-out at which a closed entry's judged share is ``edge_hours`` (the band edge), or None.

    :func:`_closed_share_reached_at`: integrated over the entry's own sharing segments, so an
    overlap that starts or ends partway through moves the instant exactly as it moved the judged
    hours, and self-consistent on a weighted machine split, so the corrected record re-judges
    inside the band. None when the edge is not reached inside the entry, or the instant is not
    strictly between clock-in and clock-out (nothing to correct).
    """
    end = entry.clock_out or b.now
    reached = _closed_share_reached_at(b, entry, basis, edge_hours, extrapolate=False)
    if reached is None or reached <= entry.clock_in or reached >= end:
        return None
    return reached


def _raw_segments(b: _Bundle, entry: TimeEntry, basis: str) -> List[Tuple[datetime, datetime, float]]:
    """The entry's wall-clock time (clock-in to its clock-out, or now) cut into segments with their share count.

    Raw clock intervals (no break windows, no handoff truncation), so a clock that overlaps
    nothing is one segment with share count 1 and its wall time equals the learned hours, as
    before the ruling. Person basis shares with every other labor clock of the person; machine
    basis with the person's other jobs at the same work center. A closed entry (the long-entry
    re-run) ends at its own clock-out, so a clock opened after it never counts as sharing it.
    """
    now = b.now
    own_end = min(entry.clock_out, now) if entry.clock_out is not None else now
    own = {entry.user_id: [(entry.clock_in, own_end)]} if own_end > entry.clock_in else {}
    others: List[Tuple[Any, Tuple[datetime, datetime], Optional[float]]] = []
    for row in b.by_user.get(entry.user_id, []):
        if row.id == entry.id or row.entry_type not in LABOR_TYPE_VALUES or row.id in b.backfill:
            continue
        if basis != "person" and (row.work_center_id != entry.work_center_id or row.operation_id == entry.operation_id):
            continue
        end = min(row.clock_out or now, now)
        if end > row.clock_in:
            # The open clock's own sheets are unknown, so a machine segment splits evenly.
            others.append((row.id if basis == "person" else _job(row), (row.clock_in, end), None))
    return stats.shared_segments(own, {entry.user_id: others})


def _learned_end(
    b: _Bundle, entry: TimeEntry, expected: Optional[float], standard: Optional[ResolvedStandard]
) -> Optional[datetime]:
    """When a clock reaches its learned hours on the wall clock.

    A learned standard is a SHARE of concurrent time, so a clock held open alongside others
    takes longer on the wall clock to reach it. An OPEN clock converts over its raw clock
    (:func:`_raw_segments`; with no overlap this is clock-in + expected). A CLOSED clock (the
    long-entry re-run, C5) converts on the basis it is judged on (:func:`_closed_share_reached_at`:
    its effective time, weighted as the judged hours are, self-consistent after the correction),
    so the suggested close cannot cut time the judgement itself attributes to the entry.
    """
    if expected is None:
        return None
    plain = entry.clock_in + timedelta(hours=expected)
    if standard is None or standard.basis not in ("person", "machine"):
        return plain
    if entry.clock_out is not None:
        reached = _closed_share_reached_at(b, entry, standard.basis, expected, extrapolate=True)
        return reached if reached is not None else plain
    if not _overlap_partners(b, entry):
        return plain
    reached = stats.share_reached_at(_raw_segments(b, entry, standard.basis), expected)
    return reached if reached is not None else plain


def _overlap_partners(b: _Bundle, entry: TimeEntry) -> List[EntryRow]:
    end = entry.clock_out or b.now
    partners = []
    for other in _user_entries(b, entry):
        if other.id == entry.id or other.entry_type not in LABOR_TYPE_VALUES:
            continue
        other_end = other.clock_out or b.now
        if other.clock_in < end and entry.clock_in < other_end:
            partners.append(other)
    return partners


@dataclass
class _Judgement:
    standard: ResolvedStandard
    expected: float
    hours: float
    units: float
    # The entry's own effective time before any sharing (== ``hours`` with no overlap). The LOW
    # side is judged on this (owner ruling C): a share is an attribution of concurrent time, so
    # "quicker than usual" or a low veto is raised only when even the unshared time is low --
    # an overlap can never by itself put an entry in front of a person. The high side stays on
    # the share, which is never more than the unshared time.
    full_hours: float = 0.0

    def low_side_hours(self) -> float:
        return max(self.hours, self.full_hours)


def _judgement(b: _Bundle, entry: TimeEntry, purpose: str, pieces: float) -> Optional[_Judgement]:
    """The learned standard a closed entry is judged against, and its hours on the SAME basis.

    Every entry -- a member of a batch of nests too -- is judged on its own share of the
    concurrent time at its own pieces (:func:`_entry_hours`), which is exactly what the learner
    stores for its operation (owner rulings A and C, 2026-12-07). A laser entry resolves only
    its own nest's key (:meth:`StandardsIndex.resolve`). Learned setup is added to the
    expectation only for the operation's FIRST entry (the one that carried the setup), as the
    open-clock path already does.
    """
    if pieces <= 0:
        return None
    standard = _resolve(b, entry, purpose)
    if standard is None or standard.key_kind == "work_center":
        return None
    expected = expected_hours(standard, pieces, include_setup=_include_setup(b, entry))
    if expected is None or expected <= 0:
        return None
    hours = _entry_hours(b, entry, standard.basis)
    full = stats.intervals_hours(_effective(b, entry.user_id).get(entry.id, []))
    return _Judgement(standard, expected, hours, pieces, full_hours=full)


def _later_entries(b: _Bundle, entry: TimeEntry) -> List[EntryRow]:
    return sorted(
        (r for r in _user_entries(b, entry) if (r.clock_in, r.id) > (entry.clock_in, entry.id)),
        key=lambda r: (r.clock_in, r.id),
    )


@dataclass
class _Successors:
    same_wc: Optional[EntryRow] = None
    valid: bool = False


def _successors(b: _Bundle, entry: TimeEntry, shift_end: Optional[datetime]) -> _Successors:
    result = _Successors()
    for other in _later_entries(b, entry):
        if other.entry_type in LABOR_TYPE_VALUES and other.work_center_id == entry.work_center_id:
            result.same_wc = other
            break
    succ = result.same_wc
    if succ is None or entry.work_center_id not in b.single_job:
        return result
    gap = timedelta(minutes=BATCH_GAP_MINUTES)
    if succ.operation_id == entry.operation_id or succ.clock_in - entry.clock_in < gap:
        return result
    if entry.clock_out is not None and succ.clock_in >= entry.clock_out:
        return result
    own = b.activity.get((entry.user_id, entry.operation_id)) if entry.operation_id else None
    if own is not None and own > succ.clock_in:
        return result
    sw = entry.still_working_confirmed_at
    if sw is not None and sw > succ.clock_in:
        return result  # a still-working answer after the successor drops the anchor permanently
    if shift_end is not None:
        timely = succ.clock_in <= shift_end + HANDOFF_SHIFT_SLACK
    else:
        timely = succ.clock_in - entry.clock_in <= HANDOFF_NO_SHIFT_MAX
    result.valid = timely
    return result


def _own_activity(b: _Bundle, entry: TimeEntry) -> Optional[datetime]:
    """The operator's own last activity on the operation (audit rows; prompt mode: last report)."""
    if entry.operation_id is None:
        return None
    if b.mode == "prompt":
        op = entry.operation
        last = op.last_reported_at if op is not None else None
        produced = float(entry.quantity_produced or 0) + float(entry.quantity_scrapped or 0)
        return last if (last is not None and produced > 0) else None
    return b.activity.get((entry.user_id, entry.operation_id))


def _resolve(b: _Bundle, entry: TimeEntry, purpose: str) -> Optional[ResolvedStandard]:
    ctx = b.contexts.get(entry.id)
    if ctx is None:
        return None
    return b.standards.resolve(ctx, purpose=purpose)


def _open_units(entry: TimeEntry) -> float:
    op = entry.operation
    if op is None:
        return 0.0
    target = operation_target_quantity(op, entry.work_order)
    already = float(op.quantity_complete or 0) - float(entry.quantity_produced or 0)
    return max(0.0, float(target) - already)


def _include_setup(b: _Bundle, entry: TimeEntry) -> bool:
    """Is ``entry`` its operation's FIRST entry (the one that carried the setup)?

    The neighbour window reaches back only a day before the judged clock-in, so the
    operation's earliest clock-in over all time (full mode) is checked first: a SETUP entry two
    days earlier still makes this a later entry.
    """
    first = b.op_first_clock_in.get(entry.operation_id or -1)
    if first is not None and first < entry.clock_in:
        return False
    for other in b.by_op.get(entry.operation_id or -1, []):
        if other.id != entry.id and (other.clock_in, other.id) < (entry.clock_in, entry.id):
            return False
    return True


def _learned_duration(b: _Bundle, entry: TimeEntry) -> Tuple[Optional[float], Optional[ResolvedStandard]]:
    """Expected hours for the open entry (purpose ``duration``, a learned key with n >= 2)."""
    resolved = _resolve(b, entry, "duration")
    if resolved is None or resolved.key_kind == "work_center":
        return None, resolved
    units = _open_units(entry)
    hours = expected_hours(resolved, units, include_setup=_include_setup(b, entry))
    return hours, resolved


# --------------------------------------------------------------------------------------
# Suggested clock-out (spec 3.5)
# --------------------------------------------------------------------------------------
@dataclass
class _Suggestion:
    suggested: datetime
    anchor: str
    confidence: float
    lower: datetime
    upper: datetime
    reasons: List[str]
    expected_hours: Optional[float] = None
    standard: Optional[ResolvedStandard] = None
    successor: Optional[EntryRow] = None
    last_activity: Optional[datetime] = None


def _suggest(
    b: _Bundle,
    entry: TimeEntry,
    *,
    now_eff: datetime,
    shift_end: Optional[datetime],
    succ: _Successors,
) -> _Suggestion:
    reasons: List[str] = []
    own = _own_activity(b, entry)
    if own is not None and own > now_eff:
        own = now_eff
    lower = entry.clock_in
    if own is not None and own > lower:
        lower = own
    sw = entry.still_working_confirmed_at
    if sw is not None and sw > lower and sw <= now_eff:
        lower = sw

    bounds: List[Tuple[datetime, str]] = [(now_eff, "now")]
    # Owner ruling 2026-12-07: holding several clocks at once is routine, so another clock-in
    # (elsewhere, or at the same work center) never bounds this one -- except a later clock-in on
    # the SAME machine when that machine is an Admin-listed single-job work center, where it
    # means the machine moved on to the next job.
    if entry.work_center_id in b.single_job and succ.same_wc is not None and succ.same_wc.clock_in > entry.clock_in:
        bounds.append((succ.same_wc.clock_in, "same_wc"))
    op = entry.operation
    if op is not None and op.status == OperationStatus.COMPLETE and op.actual_end is not None:
        if op.actual_end > entry.clock_in:
            bounds.append((op.actual_end, "operation_completed_bound"))
    stopped = entry.operator_stopped_confirmed_at
    if stopped is not None and stopped > entry.clock_in:
        bounds.append((stopped, "operator_stopped_bound"))
    upper, upper_kind = min(bounds, key=lambda bound: bound[0])

    expected, standard = _learned_duration(b, entry)
    learned_end = _learned_end(b, entry, expected, standard)

    if succ.valid and succ.same_wc is not None:
        estimate, anchor = succ.same_wc.clock_in, "next_clock_in_same_wc"
    elif shift_end is not None and lower > shift_end:
        estimate, anchor = lower + LAST_ACTIVITY_PAD, "last_activity"
    elif learned_end is not None and shift_end is not None and learned_end >= lower:
        if learned_end <= shift_end:
            estimate, anchor = learned_end, "learned_duration"
        else:
            estimate, anchor = shift_end, "shift_end"
    elif shift_end is not None:
        estimate, anchor = shift_end, "shift_end"
    elif learned_end is not None:
        estimate, anchor = learned_end, "learned_duration"
    else:
        estimate = lower + LAST_ACTIVITY_PAD
        anchor = "idle_no_shift" if not b.calendar.has_shifts or shift_end is None else "last_activity"

    conflicting = lower > upper
    if conflicting:
        # The evidence contradicts itself (the person was working after an upper bound), so this
        # only ever goes to a person. The fix offered for their one-click Accept is never earlier
        # than the person's own latest activity / still-working answer: closing before a moment
        # they were known to be working would understate labor. The bounds the activity
        # contradicts are set aside; the ones it does not (now, a later stopped answer) still cap it.
        reasons.append("conflicting_activity")
        uncontradicted = [bound for bound, _ in bounds if bound >= lower]
        ceiling = min(uncontradicted) if uncontradicted else lower
        suggested = min(max(estimate, lower), ceiling)
    else:
        suggested = min(max(estimate, lower), upper)
    suggested = min(suggested, now_eff)
    if not conflicting and estimate > upper and upper_kind == "operation_completed_bound":
        anchor = upper_kind

    # Confidence by anchor (spec 3.5).
    if anchor == "next_clock_in_same_wc":
        confidence = 0.5 if conflicting else 0.95
    elif anchor == "learned_duration":
        within = learned_end is not None and lower <= learned_end <= upper
        display = standard.confidence if standard is not None else 0.0
        confidence = 0.5 + 0.4 * display if within else 0.4
    elif anchor == "shift_end":
        confidence = 0.75 if _real_activity_before(b, entry, shift_end) else 0.55
    elif anchor == "operation_completed_bound":
        confidence = 0.6
    else:
        confidence = 0.45
    if conflicting:
        confidence = min(confidence, 0.5)
    if not conflicting and estimate > upper and upper_kind == "same_wc":
        confidence = min(confidence, 0.6)  # an invalid same-machine successor still bounds it
    return _Suggestion(
        suggested=suggested,
        anchor=anchor,
        confidence=min(confidence, MAX_CONFIDENCE),
        lower=lower,
        upper=upper,
        reasons=reasons,
        expected_hours=expected,
        standard=standard,
        successor=succ.same_wc,
        last_activity=own,
    )


def _bounds_conflict(sug: _Suggestion) -> bool:
    """The evidence contradicts itself: a lower bound (the person's own activity, production
    booking or still-working answer) is later than the earliest upper bound, or than the chosen
    close. Never auto-closable, whatever else anchors it."""
    return "conflicting_activity" in sug.reasons or sug.lower > sug.upper or sug.suggested < sug.lower


def _real_activity_before(b: _Bundle, entry: TimeEntry, shift_end: Optional[datetime]) -> bool:
    """Own audit activity, a report booked on this entry, or a still-working tap within 45 min before SE."""
    if shift_end is None:
        return False
    window_start = shift_end - REAL_ACTIVITY_WINDOW

    def inside(ts: Optional[datetime]) -> bool:
        return ts is not None and window_start <= ts <= shift_end

    if inside(b.activity.get((entry.user_id, entry.operation_id or -1))):
        return True
    if inside(entry.still_working_confirmed_at):
        return True
    op = entry.operation
    reported = float(entry.quantity_produced or 0) + float(entry.quantity_scrapped or 0)
    return bool(op is not None and reported > 0 and inside(op.last_reported_at))


# --------------------------------------------------------------------------------------
# Building an Assessment
# --------------------------------------------------------------------------------------
def _explain_ctx(
    b: _Bundle,
    entry: TimeEntry,
    *,
    hours: Optional[float] = None,
    units: Optional[float] = None,
    standard: Optional[ResolvedStandard] = None,
    expected: Optional[float] = None,
    shift_end: Optional[datetime] = None,
    suggestion: Optional[_Suggestion] = None,
    suggested: Optional[datetime] = None,
    overlap_count: Optional[int] = None,
    limit_hours: Optional[float] = None,
    band: Optional[Tuple[float, float]] = None,
) -> ExplainContext:
    end = entry.clock_out or b.now
    elapsed = None
    if entry.clock_out is None:
        since = shift_end if (shift_end is not None and b.now > shift_end) else entry.clock_in
        elapsed = max(0.0, (b.now - since).total_seconds() / 3600.0)
    wc_name = entry.work_center.name if getattr(entry, "work_center", None) is not None else None
    return ExplainContext(
        tz=b.calendar.tz,
        hours=hours if hours is not None else max(0.0, (end - entry.clock_in).total_seconds() / 3600.0),
        units=units,
        unit=standard.unit if standard is not None else "unit",
        pieces=float(entry.quantity_produced or 0) + float(entry.quantity_scrapped or 0),
        standard_label=standard.label if standard is not None else None,
        n_jobs=standard.n_jobs if standard is not None else None,
        typical_hours_per_unit=standard.hours_per_unit if standard is not None else None,
        total_units=standard.units_total if standard is not None else None,
        total_jobs=standard.totals_jobs if standard is not None else None,
        expected_hours=expected,
        band_low_hours=band[0] if band else None,
        band_high_hours=band[1] if band else None,
        shift_name=(
            entry_shift_name(entry.clock_in, entry.clock_out, b.calendar, entry.work_center_id)
            if shift_end is not None
            else None
        ),
        shift_end=shift_end,
        clock_in=entry.clock_in,
        clock_out=entry.clock_out,
        last_activity=(
            None
            if suggestion is None
            # A conflict names the latest moment the person was known to be working.
            else (suggestion.lower if _bounds_conflict(suggestion) else suggestion.last_activity)
        ),
        suggested=suggested or (suggestion.suggested if suggestion is not None else None),
        successor_clock_in=(
            suggestion.successor.clock_in if suggestion is not None and suggestion.successor is not None else None
        ),
        work_center_name=wc_name,
        answered_at=entry.operator_stopped_confirmed_at or entry.still_working_confirmed_at,
        elapsed_hours=elapsed,
        overlap_count=overlap_count,
        limit_hours=limit_hours,
        since=getattr(b.settings, "auto_close_enabled_at", None),
    )


def _evidence(
    entry: TimeEntry,
    *,
    standard: Optional[ResolvedStandard],
    expected: Optional[float],
    shift_end: Optional[datetime],
    suggestion: Optional[_Suggestion] = None,
    units: Optional[float] = None,
    hours: Optional[float] = None,
) -> Dict[str, Any]:
    successor = suggestion.successor if suggestion is not None else None
    return {
        # The hours the entry was judged on: its share of concurrent time, on the learner's basis.
        "judged_hours": round(hours, 6) if hours is not None else None,
        "standard_key": standard.key_text if standard is not None else None,
        "standard_label": standard.label if standard is not None else None,
        "n_jobs": standard.n_jobs if standard is not None else None,
        "expected_hours": round(expected, 4) if expected is not None else None,
        "entry_shift_end": shift_end.isoformat() if shift_end is not None else None,
        "last_activity_at": (
            suggestion.last_activity.isoformat() if suggestion is not None and suggestion.last_activity else None
        ),
        "successor_entry_id": successor.id if successor is not None else None,
        "successor_clock_in": successor.clock_in.isoformat() if successor is not None else None,
        "units": units,
    }


def _no_opinion(reasons: Sequence[str] = (), **extra: Any) -> Assessment:
    return Assessment(verdict="no_opinion", reasons=tuple(reasons), **extra)


def _listed_machine_handoff(b: _Bundle, entry: TimeEntry) -> Optional[EntryRow]:
    """The later same-machine clock-in that ends ``entry`` on an Admin-listed single-job work
    center -- the same rule (:func:`handoff_successor`) that shortens it in the learner and in
    the judgement. None anywhere else, which is every work center by default."""
    if entry.work_center_id is None or entry.work_center_id not in b.single_job:
        return None
    rows = sorted(
        (r for r in b.by_user.get(entry.user_id, []) if r.entry_type in LABOR_TYPE_VALUES),
        key=lambda r: (r.clock_in, r.id),
    )
    own = next((r for r in rows if r.id == entry.id), None)
    if own is None:
        return None
    return handoff_successor(own, rows, now=b.now, activity=b.activity)


def _assess_closed(b: _Bundle, entry: TimeEntry) -> Assessment:
    end = entry.clock_out
    assert end is not None
    duration = max(0.0, (end - entry.clock_in).total_seconds() / 3600.0)
    shift_end = entry_shift_end(entry.clock_in, end, b.calendar, entry.work_center_id)

    def review(reasons: Sequence[str], **extra: Any) -> Assessment:
        ctx_kwargs = extra.pop("explain", {})
        text = explain(list(reasons) + [extra.get("anchor")], _explain_ctx(b, entry, shift_end=shift_end, **ctx_kwargs))
        return Assessment(
            verdict="needs_review",
            reasons=tuple(reasons),
            explanation=text,
            entry_shift_end=shift_end,
            **extra,
        )

    # C1 a person unapproved it
    if entry.approval_source == "revoked" or (entry.approval_source is None and entry.id in b.revoked):
        return review(["approval_revoked_by_person"])
    # C2 a reviewer's own labor (segregation of duties)
    if entry.user_id in b.reviewers:
        return review(["reviewer_own_labor"])
    # C3 Labor AI never approves its own closes
    if entry.clock_out_source == "labor_ai":
        reasons = ["closed_by_labor_ai"]
        if b.close_anchor.get(entry.id) != "next_clock_in_same_wc":
            reasons.append("estimated_close")
        return review(reasons)
    # C3b (owner ruling B, 2026-12-07): work recorded after the fact -- detected automatically,
    # never by a person. Its clock time is not real, so no learned band, veto or overlap check
    # applies; it is approved by the rules when its own operator closed it, and the learner
    # never learns from it. Never needs_review on this account. ONLY a quick entry (under
    # BACKFILL_QUICK_MINUTES of clock) short-circuits here: a longer clock flagged
    # ``far_below_learned`` (e.g. 14 h for 5000 pieces) is real clock time with a suspicious
    # count, so it stays out of learning but goes through C4-C9 below like any entry -- the
    # long-entry rule and the veto still see it.
    signal = b.backfill.get(entry.id)
    if signal is not None and is_quick_entry(entry):
        source = classify_close_source(_entry_row(entry), _op_row(entry), supervisor_hit=entry.id in b.supervisor_hits)
        if source not in ("operator", "own_completion"):
            return review(["not_operator_closed"], explain={"hours": duration})
        backfill_pieces = float(entry.quantity_produced or 0) + float(entry.quantity_scrapped or 0)
        unit = "sheet" if (b.ops.get(entry.operation_id or -1) and b.ops[entry.operation_id].has_nest) else "piece"
        delay = timedelta(hours=float(getattr(b.settings, "auto_approve_after_hours", 24.0)))
        return Assessment(
            verdict="auto_approvable",
            reasons=("backfill_detected",),
            explanation=explain(
                ["backfill_detected"],
                replace(_explain_ctx(b, entry, shift_end=shift_end, hours=duration, units=backfill_pieces), unit=unit),
            ),
            confidence=0.5,
            entry_shift_end=shift_end,
            evidence={"backfill_signal": signal},
            action_due_at=end + delay,
        )
    # C4 (owner ruling 2026-12-07): an overlap or a concurrent batch is routine and never needs a
    # person by itself; the entry goes through every rule below, judged on its share of the
    # concurrent time. The one exception is an Admin-LISTED single-job work center (none by
    # default): there the shop has said a later clock-in on the same machine ENDS this job, the
    # learner and the judgement below both cut the clock there, so approving the full record
    # would approve time the shop's own setting gives to the next job. Offer the one-click fix.
    handoff = _listed_machine_handoff(b, entry)
    if handoff is not None:
        fake = _Suggestion(
            suggested=handoff.clock_in,
            anchor="next_clock_in_same_wc",
            confidence=0.95,
            lower=entry.clock_in,
            upper=handoff.clock_in,
            reasons=[],
            successor=handoff,
        )
        return review(
            ["overlap_same_machine"],
            suggestion_action="correct",
            suggested_clock_out=handoff.clock_in,
            anchor="next_clock_in_same_wc",
            one_click=True,
            confidence=0.95,
            lower_bound=entry.clock_in,
            upper_bound=handoff.clock_in,
            successor=SuccessorRef(
                time_entry_id=handoff.id,
                operation_id=handoff.operation_id,
                clock_in=handoff.clock_in,
                operation_name=b.op_names.get(handoff.operation_id or -1),
                same_work_center=True,
                valid_handoff=True,
            ),
            explain={"suggestion": fake},
        )
    # C5 long entry: re-run the open-entry suggestion as of the clock-out
    if duration > LONG_ENTRY_HOURS:
        succ = _successors(b, entry, shift_end)
        sug = _suggest(b, entry, now_eff=end, shift_end=shift_end, succ=succ)
        return review(
            ["long_entry"],
            suggestion_action="correct",
            suggested_clock_out=sug.suggested if sug.suggested < end else None,
            anchor=sug.anchor,
            one_click=sug.anchor == "next_clock_in_same_wc",
            confidence=sug.confidence,
            lower_bound=sug.lower,
            upper_bound=sug.upper,
            expected_hours=sug.expected_hours,
            standard=sug.standard,
            explain={"suggestion": sug, "limit_hours": LONG_ENTRY_HOURS, "hours": duration},
        )
    # C6 long with zero pieces
    pieces = float(entry.quantity_produced or 0) + float(entry.quantity_scrapped or 0)
    if _enum(entry.entry_type) in PIECE_BEARING and duration >= LONG_ZERO_PIECES_HOURS and pieces <= 0:
        return review(["long_zero_pieces"], explain={"hours": duration})

    # C7 veto: far outside any learned history
    veto_j = _judgement(b, entry, "veto", pieces)
    if veto_j is not None:
        veto, expected, hours = veto_j.standard, veto_j.expected, veto_j.hours
        if veto_j.low_side_hours() < expected / VETO_FACTOR or hours > expected * VETO_FACTOR:
            return review(
                ["outside_history"],
                standard=veto,
                expected_hours=expected,
                explain={"hours": hours, "standard": veto, "expected": expected, "units": veto_j.units},
                evidence=_evidence(
                    entry, standard=veto, expected=expected, shift_end=shift_end, units=veto_j.units, hours=hours
                ),
            )

    # C8 the learned entry check
    candidate: Optional[Assessment] = None
    crew_on_op = any(
        other.user_id != entry.user_id
        and other.entry_type in LABOR_TYPE_VALUES
        and other.clock_in < end
        and entry.clock_in < (other.clock_out or b.now)
        for other in b.by_op.get(entry.operation_id or -1, [])
    )
    judged = _judgement(b, entry, "approve", pieces) if not crew_on_op else None
    if judged is not None and judged.standard.pred_sigma is not None:
        learned, expected, hours, units = judged.standard, judged.expected, judged.hours, judged.units
        factor = math.exp(stats.Z_BAND * learned.pred_sigma)
        low, high = expected / factor, expected * factor
        evidence = _evidence(entry, standard=learned, expected=expected, shift_end=shift_end, units=units, hours=hours)
        ectx = {"hours": hours, "standard": learned, "expected": expected, "units": units, "band": (low, high)}
        if judged.low_side_hours() < low:
            return review(
                ["below_learned_band"],
                standard=learned,
                expected_hours=expected,
                confidence=learned.confidence,
                explain=ectx,
                evidence=evidence,
            )
        if hours > high:
            # The instant the judged share reached the band edge, integrated over this entry's own
            # sharing segments (an overlap starting or ending partway moves it exactly as it
            # moved the hours). None -> no correction offered; the entry still goes to a person.
            suggested = _band_edge_at(b, entry, learned.basis, high)
            if suggested is None:
                return review(
                    ["above_learned_band"],
                    standard=learned,
                    expected_hours=expected,
                    confidence=learned.confidence,
                    lower_bound=entry.clock_in,
                    upper_bound=end,
                    explain=ectx,
                    evidence=evidence,
                )
            return review(
                ["above_learned_band"],
                standard=learned,
                expected_hours=expected,
                confidence=learned.confidence,
                suggestion_action="correct",
                suggested_clock_out=suggested,
                anchor="learned_duration",
                one_click=False,
                lower_bound=entry.clock_in,
                upper_bound=end,
                explain={**ectx, "suggested": suggested},
                evidence=evidence,
            )
        if hours < low:
            # Shared time below the band while the entry's own clock is within it: the overlap,
            # not the work, made it look quick. The explanation quotes the unshared time.
            ectx["hours"] = judged.low_side_hours()
        candidate = Assessment(
            verdict="auto_approvable",
            reasons=("within_learned_band",),
            explanation=explain(["within_learned_band"], _explain_ctx(b, entry, shift_end=shift_end, **ectx)),
            confidence=learned.confidence,
            standard=learned,
            expected_hours=expected,
            entry_shift_end=shift_end,
            evidence=evidence,
        )

    # C9 rules only
    if candidate is None:
        source = classify_close_source(_entry_row(entry), _op_row(entry), supervisor_hit=entry.id in b.supervisor_hits)
        failures: List[str] = []
        if source not in ("operator", "own_completion"):
            failures.append("not_operator_closed")
        op = entry.operation
        op_cycled = (float(op.quantity_complete or 0) + float(op.quantity_scrapped or 0)) if op is not None else 0.0
        if not (pieces > 0 or (source == "own_completion" and op_cycled > 0)):
            failures.append("no_quantity")
        wc_row = (
            b.standards.get("work_center", work_center_key(entry.work_center_id, None).key_text)
            if entry.work_center_id is not None
            else None
        )
        if (
            wc_row is not None
            and wc_row.n_entries >= WORK_CENTER_P90_MIN_ENTRIES
            and wc_row.entry_hours_p90 is not None
        ):
            limit = max(RULES_MIN_HOURS_CAP, RULES_P90_FACTOR * float(wc_row.entry_hours_p90))
        else:
            limit = RULES_MAX_HOURS_NO_HISTORY
        if duration > limit:
            failures.append("too_long_for_rules")
        if shift_end is not None and end > shift_end + CROSSES_SHIFT_SLACK:
            failures.append("crosses_shift_end")
        if failures:
            return review(failures, explain={"hours": duration, "limit_hours": limit})
        candidate = Assessment(
            verdict="auto_approvable",
            reasons=("plausible_by_rules",),
            explanation=explain(["plausible_by_rules"], _explain_ctx(b, entry, shift_end=shift_end, hours=duration)),
            confidence=0.5,
            entry_shift_end=shift_end,
        )
    # C10
    delay = timedelta(hours=float(getattr(b.settings, "auto_approve_after_hours", 24.0)))
    return replace(candidate, action_due_at=end + delay)


def _op_row(entry: TimeEntry) -> Optional[OpRow]:
    op = entry.operation
    if op is None:
        return None
    return OpRow(
        id=op.id,
        work_order_id=op.work_order_id,
        work_center_id=op.work_center_id,
        operation_number=op.operation_number,
        sequence=op.sequence,
        name=op.name,
        component_part_id=op.component_part_id,
        operation_group=None,
        quantity_complete=float(op.quantity_complete or 0),
        quantity_scrapped=float(op.quantity_scrapped or 0),
        actual_end=op.actual_end,
        completed_by=op.completed_by,
        wo_part_id=entry.work_order.part_id if entry.work_order is not None else None,
    )


def _past(b: _Bundle, shift_end: Optional[datetime], lower: datetime) -> bool:
    if shift_end is not None:
        return b.now >= shift_end
    return b.now - lower >= timedelta(hours=NO_SHIFT_IDLE_HOURS)


def _closed_work(entry: TimeEntry) -> bool:
    op = entry.operation
    wo = entry.work_order
    return bool(
        (op is not None and op.status == OperationStatus.COMPLETE)
        or (wo is not None and wo.status in TERMINAL_WO_STATUSES)
    )


def _successor_ref(b: _Bundle, row: Optional[EntryRow], valid: bool) -> Optional[SuccessorRef]:
    if row is None:
        return None
    return SuccessorRef(
        time_entry_id=row.id,
        operation_id=row.operation_id,
        clock_in=row.clock_in,
        operation_name=b.op_names.get(row.operation_id or -1),
        same_work_center=True,
        valid_handoff=valid,
    )


def _assess_open(b: _Bundle, entry: TimeEntry) -> Assessment:
    now = b.now
    shift_end = entry_shift_end(entry.clock_in, None, b.calendar, entry.work_center_id)
    succ = _successors(b, entry, shift_end)
    own = _own_activity(b, entry)
    lower = max(x for x in (entry.clock_in, own, entry.still_working_confirmed_at) if x is not None)
    stale = bool(
        (shift_end is not None and now > shift_end + timedelta(minutes=PROMPT_STALE_MINUTES))
        or (succ.valid and succ.same_wc is not None)
    )
    settings = b.settings
    base: Dict[str, Any] = {"entry_shift_end": shift_end, "stale": stale}

    # O0 (retired by owner ruling 2026-12-07): a concurrent batch is routine. Its members take
    # the same O-rules as any open clock.
    stopped = entry.operator_stopped_confirmed_at
    sw = entry.still_working_confirmed_at
    stopped_answer = stopped is not None and (sw is None or stopped > sw)

    path: Optional[str] = None
    due: Optional[datetime] = None
    prompt: Optional[str] = None
    sug: Optional[_Suggestion] = None
    reasons: List[str] = []
    anchor: Optional[str] = None
    confidence = 0.0

    if stopped_answer:
        # O1 the operator said they already stopped
        path = "O1"
        sug = _suggest(b, entry, now_eff=now, shift_end=shift_end, succ=succ)
        due = now
        prompt = "open_on_closed_work" if _closed_work(entry) else ("past_shift_end" if stale else None)
        # The stopped answer is hard evidence of an UPPER bound only. It never outvotes
        # contradictory evidence (a lower bound -- the still-working answer, the person's own
        # activity or production booking -- later than the chosen close): that waits for a person.
        if not _bounds_conflict(sug) and sug.confidence >= OPERATOR_STOPPED_MIN_ESTIMATE:
            anchor = "operator_stopped"
            confidence = max(sug.confidence, OPERATOR_STOPPED_CONFIDENCE)
        else:
            anchor = sug.anchor
            confidence = sug.confidence
            reasons.append("operator_stopped")
    elif succ.valid and succ.same_wc is not None:
        # O2 a valid single-job handoff
        path = "O2"
        sug = _suggest(b, entry, now_eff=now, shift_end=shift_end, succ=succ)
        anchor = "next_clock_in_same_wc"
        confidence = sug.confidence
        due = succ.same_wc.clock_in + timedelta(minutes=HANDOFF_GRACE_MINUTES)
        prompt = "superseded_same_machine"
    elif _past(b, shift_end, lower):
        # O3 past the shift / idle
        path = "O3"
        sug = _suggest(b, entry, now_eff=now, shift_end=shift_end, succ=succ)
        anchor = sug.anchor
        confidence = sug.confidence
        grace = timedelta(minutes=int(getattr(settings, "auto_close_grace_minutes", 240)))
        if shift_end is not None:
            due = shift_end + grace
        else:
            due = lower + timedelta(hours=NO_SHIFT_IDLE_HOURS) + grace
        prompt = "open_on_closed_work" if _closed_work(entry) else "past_shift_end"
        if shift_end is not None:
            op = entry.operation
            reported = op.last_reported_at if op is not None else None
            if (reported is not None and reported > shift_end) or (own is not None and own > shift_end):
                reasons.append("activity_after_shift_end")
        if not reasons:
            reasons.append("past_shift_end" if shift_end is not None else "idle_no_shift")
    else:
        # O4 longer than usual, else O5
        expected, standard = _learned_duration(b, entry)
        windows = list(getattr(settings, "learning_break_windows", None) or ())
        pieces = stats.subtract_windows((entry.clock_in, now), windows, b.calendar.tz) if windows else None
        elapsed = (
            stats.intervals_hours(pieces) if pieces is not None else (now - entry.clock_in).total_seconds() / 3600.0
        )
        if expected is not None and standard is not None and standard.basis in ("person", "machine"):
            if _overlap_partners(b, entry):
                # A learned standard is a share of concurrent time: compare the share so far.
                elapsed = _entry_hours(b, entry, standard.basis)
        limit: Optional[float] = None
        if expected is not None and standard is not None and standard.pred_sigma is not None:
            limit = expected * math.exp(stats.Z_BAND * standard.pred_sigma)
        elif standard is not None and standard.key_kind == "work_center" and standard.entry_hours_p90:
            limit = float(standard.entry_hours_p90)
            expected = float(standard.entry_hours_median or standard.entry_hours_p90)
        if limit is not None and elapsed > limit:
            text = explain(
                ["longer_than_usual"],
                _explain_ctx(b, entry, shift_end=shift_end, standard=standard, expected=expected),
            )
            return Assessment(
                verdict="no_opinion",
                reasons=("longer_than_usual",),
                explanation=text,
                expected_hours=expected,
                standard=standard,
                prompt_kind="longer_than_usual",
                lower_bound=lower,
                **base,
            )
        return _no_opinion(lower_bound=lower, expected_hours=expected, standard=standard, **base)

    assert sug is not None
    reasons.extend(r for r in sug.reasons if r not in reasons)
    if _bounds_conflict(sug) and "conflicting_activity" not in reasons:
        reasons.append("conflicting_activity")
    succ_ref = _successor_ref(b, succ.same_wc, succ.valid)
    common = dict(
        suggested_clock_out=sug.suggested,
        suggestion_action="close",
        anchor=anchor,
        lower_bound=sug.lower,
        upper_bound=sug.upper,
        expected_hours=sug.expected_hours,
        standard=sug.standard,
        action_due_at=due,
        prompt_kind=prompt,
        successor=succ_ref,
        evidence=_evidence(
            entry, standard=sug.standard, expected=sug.expected_hours, shift_end=shift_end, suggestion=sug
        ),
        **base,
    )
    ectx = _explain_ctx(
        b, entry, shift_end=shift_end, suggestion=sug, standard=sug.standard, expected=sug.expected_hours
    )

    # The still-working hold, then the close threshold, then the backlog guard (spec 3.3).
    hold = timedelta(minutes=int(getattr(settings, "still_working_hold_minutes", 120)))
    if path != "O1" and sw is not None and sw >= now - hold and (stopped is None or sw > stopped):
        return Assessment(
            verdict="no_opinion",
            reasons=("still_working_confirmed",),
            explanation=explain(["still_working_confirmed"], ectx),
            confidence=confidence,
            one_click=True,
            **common,  # type: ignore[arg-type]
        )
    # No path is exempt: contradictory evidence always waits for a person (O1 adds the
    # ``operator_stopped`` reason only when its answer could not carry the close on its own).
    blocked = bool(BLOCKING_REASONS.intersection(reasons))
    if confidence >= AUTO_CLOSE_MIN_CONFIDENCE and not blocked:
        enabled_at = getattr(settings, "auto_close_enabled_at", None)
        if (
            bool(getattr(settings, "auto_close", False))
            and enabled_at is not None
            and due is not None
            and due < enabled_at
        ):
            return Assessment(
                verdict="needs_review",
                reasons=("automation_backlog",),
                explanation=explain(["automation_backlog"], ectx),
                confidence=confidence,
                one_click=True,
                **common,  # type: ignore[arg-type]
            )
        keys: List[Optional[str]] = [anchor] + [r for r in reasons if r in ("open_on_closed_work",)]
        return Assessment(
            verdict="auto_closable",
            reasons=tuple(r for r in reasons if r not in ("past_shift_end", "idle_no_shift")),
            explanation=explain(keys + list(reasons), ectx),
            confidence=confidence,
            one_click=True,
            **common,  # type: ignore[arg-type]
        )
    if confidence < AUTO_CLOSE_MIN_CONFIDENCE and "low_confidence" not in reasons and not reasons:
        reasons.append("low_confidence")
    # A conflict leads the explanation so the reviewer is told to check the suggested fix.
    keys = sorted(reasons, key=lambda r: r != "conflicting_activity") + [anchor]
    return Assessment(
        verdict="needs_review",
        reasons=tuple(reasons),
        explanation=explain(keys, ectx),
        confidence=confidence,
        one_click=True,
        **common,  # type: ignore[arg-type]
    )


# --------------------------------------------------------------------------------------
# Backfill (ruling B)
# --------------------------------------------------------------------------------------
def detect_backfill(b: _Bundle) -> Dict[int, str]:
    """``entry id -> signal`` for every backfilled entry the bundle holds (ruling B; PURE).

    The one rule is :func:`labor_samples.backfill_signal`; this feeds it the bundle's entries
    (the judged ones plus every neighbour, so a quick chain and a real clock it overlaps are both
    seen) and, for the relative signal, the learned band's low edge of each JUDGED entry's own
    work (veto gate, leave-one-out). A neighbour is classified on the laser and chain signals.
    """
    rows = [r for user_rows in b.by_user.values() for r in user_rows]
    laser_ops = {op_id for op_id, info in b.ops.items() if info.has_nest}

    def lower_band(row: Any) -> Optional[float]:
        ctx = b.contexts.get(row.id)
        if ctx is None:
            return None
        resolved = b.standards.resolve(ctx, purpose="veto")
        return resolved.band_low_per_unit if resolved is not None else None

    return backfill_signals(rows, laser_op_ids=laser_ops, lower_band_per_unit=lower_band)


# --------------------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------------------
def assess_entries(
    db: Session,
    company_id: int,
    entries: Sequence[TimeEntry],
    *,
    now: Optional[datetime] = None,
    settings: Any,
    calendar: ProductionCalendar,
    standards: Optional[StandardsIndex] = None,
    mode: Mode = "full",
    single_job_wc_ids: Optional[Iterable[int]] = None,
) -> Dict[int, Assessment]:
    """Labor AI's read of each entry (entry id -> Assessment). PURE: writes nothing.

    ``entries`` should have ``operation``, ``work_order`` and ``work_center`` loaded (the caller
    joinedloads them). Approved entries get no assessment (absent from the result). Entries of
    another company are ignored. ``mode="prompt"`` (floor polls) assesses OPEN entries only,
    with three queries and activity read from the operation's last report.
    """
    now = now or datetime.utcnow()
    result: Dict[int, Assessment] = {}
    todo: List[TimeEntry] = []
    for entry in entries:
        if entry.company_id != company_id:
            continue
        if entry.entry_type in NON_LABOR_TYPES or entry.operation_id is None:
            result[entry.id] = _no_opinion()
            continue
        if entry.approved is not None:
            continue  # R1: no assessment
        if mode == "prompt" and entry.clock_out is not None:
            continue
        todo.append(entry)
    if not todo:
        return result

    if single_job_wc_ids is None:
        from app.services.labor_shift import single_job_work_center_ids

        single = single_job_work_center_ids(db, company_id, settings)
    else:
        single = frozenset(single_job_wc_ids)

    neighbour_rows = _load_neighbours(db, company_id, todo)
    by_user: Dict[int, List[EntryRow]] = defaultdict(list)
    by_op: Dict[int, List[EntryRow]] = defaultdict(list)
    seen: Set[int] = set()
    for row in neighbour_rows:
        er = EntryRow(
            id=row[0],
            user_id=row[1],
            operation_id=row[2],
            work_center_id=row[3],
            entry_type=_enum(row[4]) or "",
            clock_in=row[5],
            clock_out=row[6],
            source=row[7],
            clock_out_source=row[8],
            quantity_produced=float(row[9] or 0),
            quantity_scrapped=float(row[10] or 0),
            still_working_confirmed_at=row[11],
        )
        seen.add(er.id)
        by_user[er.user_id].append(er)
        if er.operation_id is not None:
            by_op[er.operation_id].append(er)
    # The judged rows themselves, as the caller holds them (a row read before a person's write).
    for entry in todo:
        if entry.id not in seen:
            er = _entry_row(entry)
            by_user[er.user_id].append(er)
            if er.operation_id is not None:
                by_op[er.operation_id].append(er)
    for rows in by_user.values():
        rows.sort(key=lambda r: (r.clock_in, r.id))

    ops = _load_ops(
        db,
        company_id,
        {e.work_order_id for e in todo if e.work_order_id is not None},
        {r.operation_id for rows in by_user.values() for r in rows if r.operation_id is not None},
    )
    siblings: Dict[int, List[Tuple[int, Optional[str]]]] = defaultdict(list)
    for info in ops.values():
        siblings[info.work_order_id].append((info.id, info.operation_number))

    if mode == "full":
        activity = _load_activity(db, company_id, todo)
        closed = [e for e in todo if e.clock_out is not None]
        close_anchor = _load_close_anchors(db, company_id, (e.id for e in closed if e.clock_out_source == "labor_ai"))
        revoked, supervisor_hits = _load_person_evidence(
            db, company_id, (e.id for e in closed if e.approval_source is None)
        )
        reviewers = _load_reviewers(db, company_id, (e.user_id for e in closed))
    else:
        activity, close_anchor, revoked, supervisor_hits, reviewers = {}, {}, set(), set(), set()

    contexts: Dict[int, OperationContext] = {}
    for entry in todo:
        info = ops.get(entry.operation_id or -1)
        wc_name = entry.work_center.name if getattr(entry, "work_center", None) is not None else None
        contexts[entry.id] = _context(entry, info, siblings.get(entry.work_order_id or -1, ()), wc_name)
    if standards is None:
        # Plus every neighbouring laser nest's own key at the work center it ran on: a shared
        # machine segment is weighted by each job's expected machine time (ruling A).
        nest_contexts: Dict[Tuple[int, Optional[int]], OperationContext] = {}
        for rows in by_user.values():
            for r in rows:
                info = ops.get(r.operation_id) if r.operation_id is not None else None
                if info is not None and info.has_nest:
                    nest_contexts.setdefault((info.id, r.work_center_id), _nest_context(info, r.work_center_id))
        standards = StandardsIndex.for_contexts(db, company_id, [*contexts.values(), *nest_contexts.values()])

    bundle = _Bundle(
        company_id=company_id,
        now=now,
        settings=settings,
        calendar=calendar,
        mode=mode,
        single_job=frozenset(single),
        standards=standards,
        ops=ops,
        siblings=dict(siblings),
        by_user=dict(by_user),
        by_op=dict(by_op),
        op_names={op_id: info.name for op_id, info in ops.items()},
        activity=activity,
        close_anchor=close_anchor,
        revoked=revoked,
        supervisor_hits=supervisor_hits,
        reviewers=reviewers,
        contexts=contexts,
    )
    if mode == "full":
        bundle.backfill = detect_backfill(bundle)
        bundle.op_first_clock_in = _load_op_first_clock_in(db, company_id, (e.operation_id for e in todo))

    for entry in todo:
        # R2 deleted work order. (R3, the forced review of a source=backfill / import entry, is
        # gone -- owner ruling B, 2026-12-07: such an entry goes through the normal rules; the
        # learner still never learns from it.)
        wo = entry.work_order
        if wo is not None and bool(getattr(wo, "is_deleted", False)):
            result[entry.id] = Assessment(
                verdict="needs_review",
                reasons=("work_order_deleted",),
                explanation=explain(["work_order_deleted"], _explain_ctx(bundle, entry)),
            )
            continue
        if entry.clock_out is None:
            result[entry.id] = _assess_open(bundle, entry)
        else:
            result[entry.id] = _assess_closed(bundle, entry)
    return result
