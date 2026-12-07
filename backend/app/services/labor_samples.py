"""Labor AI sample selection: which completed operations the learner may learn from, and how long they took.

Pure reads (tenant-scoped Core selects of column tuples) plus pure Python. Nothing here
writes. The rules are spec section 2.2-2.3:

* an operation is learned from only when EVERY one of its labor entries is trustworthy;
  one bad entry drops the whole operation (dropping only the entry would leave the
  remaining labor covering all units, biasing the rate low);
* concurrency is split: per person (``person_hours``, the person's time divided evenly across
  every job they held open at once) and per machine (``machine_hours``, laser kinds: the
  machine's time, counted once however many people worked the job, shared among the jobs held
  open at that machine at once IN PROPORTION TO THE SHEETS each booked, evenly when that is
  unknown); laser kinds use machine hours, part kinds person hours;
* on an Admin-listed single-job work center the same operator's next clock-in ends the previous
  job (handoff truncation), unless they kept working on it. No work center is single-job by
  default (owner ruling 2026-12-07);
* overlapping clocks are LEARNED, never rejected (owner ruling 2026-12-07: several clocks open
  at once is routine). Every operation -- a member of a batch (one person clocking into several
  jobs within minutes) included -- is learned on its OWN share of the time, so every laser nest
  trains its own key (owner ruling A, 2026-12-07);
* an operation with a backfilled entry -- work recorded after the fact, found automatically by
  :func:`backfill_signals` -- is never learned from (owner ruling B, 2026-12-07), and a laser
  operation whose timed entries booked under 90% of its sheets is not either (``untimed_sheets``).
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Callable, Collection, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.labor_ai import LaborAiDecision
from app.models.laser_nest import LaserNest
from app.models.time_entry import BASELINE_EXCLUDED_SOURCES, TimeEntry, TimeEntryType
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services.labor_ai_types import OperationContext, StandardKey
from app.services.labor_review_service import LONG_ENTRY_HOURS
from app.services.labor_shift import entry_shift_end, is_laser_work_center
from app.services.labor_stats import (
    interval_union_hours,
    machine_share_hours,
    median,
    quantile,
    split_concurrent,
    subtract_windows,
)
from app.services.laser_nest_text import (
    normalize_material,
    normalize_sheet_size,
    normalize_thickness,
    strip_run_count_tokens_for_key,
)
from app.services.production_calendar import ProductionCalendar

# ---------------------------------------------------------------------------------------------
# Constants (spec section 2.1). The standards service re-exports them.
# ---------------------------------------------------------------------------------------------
LEARNING_WINDOW_DAYS = 365
MIN_RUN_MINUTES = 1.0
BATCH_GAP_MINUTES = 5
SPLIT_WC_MAX_MINORITY = 0.20
PARTIAL_COVERAGE_MIN = 0.5
# A laser operation is learned only when its timed entries booked at least this share of the
# sheets it cycled: sheets booked at a desk or by a force-complete were never timed, and dividing
# the timed hours by them would understate the per-sheet rate (``untimed_sheets``).
LASER_TIMED_COVERAGE_MIN = 0.9
SUSPECT_ENTRY_HOURS = LONG_ENTRY_HOURS
# A close at most this far from the operation's completion is "closed by the completion".
COMPLETION_CLOSE_TOLERANCE = timedelta(seconds=5)
# A supervisor correction "equals" the next clock-in within this tolerance.
HANDOFF_EQUAL_TOLERANCE = timedelta(seconds=1)
# Rule 5 without a learned work-center p90: someone else's action closing > 4 h is untrusted.
OTHER_CLOSE_FALLBACK_HOURS = 4.0
WORK_CENTER_P90_MIN_ENTRIES = 10
# Rule 6: a close more than 2 h past the entry's shift end is suspect.
PAST_SHIFT_SUSPECT = timedelta(hours=2)
# IN-list chunk size for id lookups.
CHUNK = 500

# The backfill detector (owner ruling B, 2026-12-07: "these 0-minute runs to completion are
# backfilling when someone forgot to run the ERP ... automatic, not manual"). See
# :func:`backfill_signal`. Derived on every read, never stored.
BACKFILL_QUICK_MINUTES = 2.0
BACKFILL_LASER_MINUTES_PER_SHEET = 1.0
BACKFILL_RELATIVE_FRACTION = 0.10
BACKFILL_CHAIN_MIN_OPERATIONS = 3
BACKFILL_CHAIN_GAP = timedelta(minutes=10)
# Thickness in a key is compared to the thousandth of an inch (3/16 = 0.1875 -> 0.188).
THICKNESS_KEY_QUANTUM = Decimal("0.001")
_INCH_MARK_RE = re.compile(r"^(?P<num>.+?)\s*(?:\"|″|in\.?|inch|inches)$", re.IGNORECASE)
_FRACTION_RE = re.compile(r"^(?:(?P<whole>\d+)[ -]+)?(?P<num>\d+)\s*/\s*(?P<den>\d+)$")

LABOR_TYPE_VALUES = (
    TimeEntryType.SETUP.value,
    TimeEntryType.RUN.value,
    TimeEntryType.REWORK.value,
    TimeEntryType.INSPECTION.value,
)
SET_CLOCK_OUT_ACTIONS = ("time_entry_set_clock_out", "TIME_ENTRY_SET_CLOCK_OUT")
OPERATION_RESOURCE_TYPES = ("work_order_operation",)
SYNTHETIC_NEST_FILE = re.compile(r"nest-p\d{3,}(-p\d{3,})?(\.pdf)?", re.IGNORECASE)
NEXT_CLOCK_IN_ANCHOR = "next_clock_in_same_wc"

Interval = Tuple[datetime, datetime]


# ---------------------------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------------------------
@dataclass
class OpRow:
    id: int
    work_order_id: int
    work_center_id: Optional[int]
    operation_number: Optional[str]
    sequence: Optional[int]
    name: Optional[str]
    component_part_id: Optional[int]
    operation_group: Optional[str]
    quantity_complete: float
    quantity_scrapped: float
    actual_end: Optional[datetime]
    completed_by: Optional[int]
    wo_part_id: Optional[int]
    has_nest: bool = False
    cnc_number: Optional[str] = None
    cnc_file_name: Optional[str] = None
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None

    @property
    def cycled(self) -> float:
        return float(self.quantity_complete or 0) + float(self.quantity_scrapped or 0)


@dataclass
class EntryRow:
    id: int
    user_id: int
    operation_id: Optional[int]
    work_center_id: Optional[int]
    entry_type: str
    clock_in: datetime
    clock_out: Optional[datetime]
    source: Optional[str]
    clock_out_source: Optional[str]
    quantity_produced: float = 0.0
    quantity_scrapped: float = 0.0
    still_working_confirmed_at: Optional[datetime] = None

    def end(self, now: datetime) -> datetime:
        return self.clock_out or now


@dataclass
class LearningRows:
    """Everything one learn pass reads, loaded once."""

    company_id: int
    now: datetime
    window_start: datetime
    ops: Dict[int, OpRow]
    no_actual_end: int
    entries: List[EntryRow]
    supervisor_entry_ids: Set[int]
    handoff_anchor_entry_ids: Set[int]
    activity: Dict[Tuple[int, int], datetime]
    sibling_numbers: Dict[int, List[Tuple[int, Optional[str]]]]
    work_centers: Dict[int, WorkCenter]
    laser_wc_ids: Set[int]


@dataclass
class Sample:
    """One learnable instance: an operation (or a laser sheet batch) and how long it took."""

    op_ids: Tuple[int, ...]
    ctx: OperationContext
    units: float
    machine_hours: float
    person_hours: float
    setup_hours: Optional[float]
    actual_end: datetime
    n_entries: int
    batch: bool = False


@dataclass
class SampleBuild:
    samples: List[Sample] = field(default_factory=list)
    rejected_by_reason: Counter = field(default_factory=Counter)
    operations_considered: int = 0
    entries_considered: int = 0
    # work_center_id -> trusted entry durations (hours), for the ``work_center`` kind.
    wc_entry_hours: Dict[int, List[float]] = field(default_factory=dict)
    wc_entry_ops: Dict[int, Set[int]] = field(default_factory=dict)


# ---------------------------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------------------------
def _collapse(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    collapsed = " ".join(str(value).split())
    return collapsed or None


def normalize_cnc(value: Optional[str]) -> Optional[str]:
    collapsed = _collapse(value)
    return collapsed.upper() if collapsed else None


def cnc_file_key(name: Optional[str]) -> Optional[str]:
    """The nest file's stem, lower-cased and collapsed; None for the synthetic split names.

    ``_`` / ``-`` read as spaces and the run-count tokens the CNC-file parser reads the planned
    runs from (``qty 5``, ``5x``, ``x5``, ``runs 3``) are dropped, so one nest re-run at a
    different quantity keeps ONE history (``laser_nest_text.strip_run_count_tokens_for_key``:
    whole tokens only, and ``sheet N`` is kept -- it usually names a different nest).
    """
    collapsed = _collapse(name)
    if not collapsed:
        return None
    base = collapsed.replace("\\", "/").rsplit("/", 1)[-1]
    if SYNTHETIC_NEST_FILE.fullmatch(base):
        return None
    stem = base.rsplit(".", 1)[0] if "." in base else base
    spaced = " ".join(re.sub(r"[_\-]+", " ", stem).split())
    stem = (strip_run_count_tokens_for_key(spaced) or spaced).lower()
    return stem[:255] or None


def _thickness_number(text: str) -> Optional[Decimal]:
    """A bare decimal (``0.250``) or a fraction (``3/16``, ``1 1/4``) as a number, else None."""
    match = _FRACTION_RE.match(text)
    try:
        if match:
            den = Decimal(match.group("den"))
            if den == 0:
                return None
            whole = Decimal(match.group("whole") or 0)
            number = whole + Decimal(match.group("num")) / den
        else:
            number = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def canonical_thickness(value: Optional[str]) -> Optional[str]:
    """``normalize_thickness``, then numerically canonical in key text only.

    ``0.250`` -> ``0.25``, and a fraction reads as its decimal to the thousandth, so ``3/16``,
    ``0.1875`` and ``0.188`` are ONE key (``0.188``). An explicit inch mark is kept, spelled
    ``"`` (``3/16"`` == ``0.1875 in`` == ``0.188"``), so it still keys apart from a bare value. A
    gauge or any other unit stays as ``normalize_thickness`` spells it (no unit is inferred). The
    stored record is never touched.
    """
    normalized = normalize_thickness(value)
    if normalized is None:
        return None
    number = _thickness_number(normalized)
    if number is not None:
        return _thickness_text(number)
    # An explicit inch mark (``3/16"``, ``0.1875 in``) is the SAME unit however it is spelled:
    # canonical number + ``"``. It still keys apart from a bare ``0.188`` -- no unit is inferred.
    marked = _INCH_MARK_RE.match(normalized)
    if marked:
        number = _thickness_number(marked.group("num").strip())
        if number is not None:
            return f'{_thickness_text(number)}"'
    return normalized


def _thickness_text(number: Decimal) -> str:
    return format(number.quantize(THICKNESS_KEY_QUANTUM, rounding=ROUND_HALF_UP).normalize(), "f")


def operation_key(
    operation_id: int,
    operation_number: Optional[str],
    sequence: Optional[int],
    name: Optional[str],
    siblings: Sequence[Tuple[int, Optional[str]]] = (),
) -> Optional[str]:
    """Digits of ``operation_number``; ``seq:<sequence>:<name>`` with none, or when a sibling shares them."""
    digits = re.sub(r"\D", "", operation_number or "")
    if digits:
        canonical = str(int(digits))
        shared = any(
            other_id != operation_id
            and re.sub(r"\D", "", other or "")
            and str(int(re.sub(r"\D", "", other or ""))) == canonical
            for other_id, other in siblings
        )
        if not shared:
            return canonical
    if sequence is None:
        return None
    lowered = (" ".join((name or "").split()).lower()).replace("|", "/")
    return f"seq:{sequence}:{lowered}"[:60]


def _v(value: Optional[Any]) -> str:
    return "" if value is None else str(value).replace("|", "/")


def _join(**parts: Optional[Any]) -> str:
    return "|".join(f"{name}={_v(value)}" for name, value in parts.items())


def _label(*parts: Optional[str]) -> str:
    return " · ".join(p for p in parts if p)[:300]


def sheet_wc_key(ctx: OperationContext, wc_id: Optional[int]) -> Optional[StandardKey]:
    mat = normalize_material(ctx.material)
    th = canonical_thickness(ctx.thickness)
    sheet = normalize_sheet_size(ctx.sheet_size)
    if not ctx.is_laser or wc_id is None or not (mat or th):
        return None
    return StandardKey(
        kind="laser_sheet_wc",
        key_text=_join(wc=wc_id, mat=mat, th=th, sheet=sheet),
        label=_label(ctx.work_center_name or f"Work center {wc_id}", mat, th, sheet),
        parent_key_text=_join(wc=wc_id),
        parent_kind="laser_wc",
        work_center_id=wc_id,
        material=mat,
        thickness=th,
        sheet_size=sheet,
    )


def laser_wc_key(ctx: OperationContext, wc_id: Optional[int]) -> Optional[StandardKey]:
    if not ctx.is_laser or wc_id is None:
        return None
    return StandardKey(
        kind="laser_wc",
        key_text=_join(wc=wc_id),
        label=_label(ctx.work_center_name or f"Work center {wc_id}", "any sheet"),
        work_center_id=wc_id,
    )


def _on(label: str, wc_label: Optional[str]) -> str:
    return (f"{label} on {wc_label}" if wc_label else label)[:300]


def program_key(ctx: OperationContext) -> Optional[StandardKey]:
    """The exact laser key -- ONE NEST on ONE laser (program, else file) -- or None.

    Owner ruling A (2026-12-07): a nest is judged by its own history, not by its sheet size.
    The work center is part of the key: one CNC program runs at a different speed on a
    different laser. Its parent is the sheet key at the same work center (else that laser's
    machine key); a nest's own centre is never shrunk toward it.
    """
    if not ctx.is_laser:
        return None
    mat = normalize_material(ctx.material)
    th = canonical_thickness(ctx.thickness)
    sheet = normalize_sheet_size(ctx.sheet_size)
    cnc = normalize_cnc(ctx.cnc_number)
    wc_id = ctx.work_center_id
    wc_label = ctx.work_center_name or (f"Work center {wc_id}" if wc_id is not None else None)
    parent = sheet_wc_key(ctx, wc_id) or laser_wc_key(ctx, wc_id)
    common: Dict[str, Any] = dict(
        parent_key_text=parent.key_text if parent is not None else None,
        parent_kind=parent.kind if parent is not None else None,
        work_center_id=wc_id,
        material=mat,
        thickness=th,
        sheet_size=sheet,
    )
    if cnc:
        return StandardKey(
            kind="laser_program",
            key_text=_join(cnc=cnc, mat=mat, th=th, sheet=sheet, wc=wc_id),
            label=_on(_label(f"CNC {cnc}", mat, th, sheet), wc_label),
            cnc_number=cnc,
            **common,
        )
    file_key = ctx.cnc_file_key
    if file_key:
        return StandardKey(
            kind="laser_file",
            key_text=_join(file=file_key, mat=mat, th=th, sheet=sheet, wc=wc_id),
            label=_on(_label(f"File {file_key}", mat, th, sheet), wc_label),
            cnc_file_key=file_key,
            **common,
        )
    return None


def part_keys(ctx: OperationContext) -> List[StandardKey]:
    if ctx.is_laser or ctx.part_id is None or not ctx.operation_key:
        return []
    op_label = ctx.operation_key if not ctx.operation_key.startswith("seq:") else ctx.operation_key.split(":", 2)[-1]
    parent_text = _join(part=ctx.part_id, op=ctx.operation_key)
    keys = []
    if ctx.work_center_id is not None:
        keys.append(
            StandardKey(
                kind="part_op_wc",
                key_text=_join(part=ctx.part_id, op=ctx.operation_key, wc=ctx.work_center_id),
                label=_label(
                    f"Part {ctx.part_id}", f"Op {op_label}", ctx.work_center_name or f"WC {ctx.work_center_id}"
                ),
                parent_key_text=parent_text,
                parent_kind="part_op",
                work_center_id=ctx.work_center_id,
                part_id=ctx.part_id,
                operation_key=ctx.operation_key,
            )
        )
    keys.append(
        StandardKey(
            kind="part_op",
            key_text=parent_text,
            label=_label(f"Part {ctx.part_id}", f"Op {op_label}"),
            part_id=ctx.part_id,
            operation_key=ctx.operation_key,
        )
    )
    return keys


def operation_keys(ctx: OperationContext) -> List[StandardKey]:
    """The resolution chain for a context, exact key first.

    laser: program | file -> sheet_wc -> laser_wc (all at ``ctx.work_center_id``);
    part: part_op_wc -> part_op. Which purposes may use which link is the standards index's
    rule (a laser nest is judged only by its exact key).
    """
    if ctx.is_laser:
        chain: List[StandardKey] = []
        exact = program_key(ctx)
        sheet = sheet_wc_key(ctx, ctx.work_center_id)
        wc = laser_wc_key(ctx, ctx.work_center_id)
        if exact is not None:
            chain.append(exact)
        if sheet is not None:
            chain.append(sheet)
        if wc is not None:
            chain.append(wc)
        return chain
    return part_keys(ctx)


def work_center_key(wc_id: int, name: Optional[str]) -> StandardKey:
    return StandardKey(
        kind="work_center", key_text=_join(wc=wc_id), label=name or f"Work center {wc_id}", work_center_id=wc_id
    )


def context_from_row(op: OpRow, work_center_id: Optional[int], wc_name: Optional[str], siblings) -> OperationContext:
    return OperationContext(
        work_center_id=work_center_id,
        part_id=op.component_part_id or op.wo_part_id,
        operation_key=operation_key(op.id, op.operation_number, op.sequence, op.name, siblings),
        is_laser=op.has_nest,
        cnc_number=normalize_cnc(op.cnc_number),
        cnc_file_key=cnc_file_key(op.cnc_file_name),
        material=normalize_material(op.material),
        thickness=normalize_thickness(op.thickness),
        sheet_size=normalize_sheet_size(op.sheet_size),
        operation_id=op.id,
        work_center_name=wc_name,
    )


# ---------------------------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------------------------
def _chunks(values: Iterable[int], size: int = CHUNK) -> Iterable[List[int]]:
    ordered = sorted(set(v for v in values if v is not None))
    for i in range(0, len(ordered), size):
        yield ordered[i : i + size]


def _enum_value(value: Any) -> Optional[str]:
    if value is None:
        return None
    return getattr(value, "value", value)


def _op_columns():
    op = WorkOrderOperation
    ln = LaserNest
    return (
        op.id,
        op.work_order_id,
        op.work_center_id,
        op.operation_number,
        op.sequence,
        op.name,
        op.component_part_id,
        op.operation_group,
        op.quantity_complete,
        op.quantity_scrapped,
        op.actual_end,
        op.completed_by,
        WorkOrder.part_id,
        ln.id,
        ln.cnc_number,
        ln.cnc_file_name,
        ln.material,
        ln.thickness,
        ln.sheet_size,
    )


def _op_from_tuple(row: Sequence[Any]) -> OpRow:
    return OpRow(
        id=row[0],
        work_order_id=row[1],
        work_center_id=row[2],
        operation_number=row[3],
        sequence=row[4],
        name=row[5],
        component_part_id=row[6],
        operation_group=row[7],
        quantity_complete=float(row[8] or 0),
        quantity_scrapped=float(row[9] or 0),
        actual_end=row[10],
        completed_by=row[11],
        wo_part_id=row[12],
        has_nest=row[13] is not None,
        cnc_number=row[14],
        cnc_file_name=row[15],
        material=row[16],
        thickness=row[17],
        sheet_size=row[18],
    )


def _op_join(company_id: int):
    op = WorkOrderOperation
    ln = LaserNest
    return (
        select(*_op_columns())
        .select_from(op)
        .join(WorkOrder, WorkOrder.id == op.work_order_id)
        .outerjoin(
            ln,
            and_(ln.work_order_operation_id == op.id, ln.company_id == company_id, ln.is_deleted.is_(False)),
        )
        .where(op.company_id == company_id, WorkOrder.company_id == company_id)
    )


def _dedupe_ops(rows: Iterable[Sequence[Any]]) -> Dict[int, OpRow]:
    """One row per operation (a stray second live nest on one op keeps the lowest nest id)."""
    result: Dict[int, OpRow] = {}
    for row in sorted(rows, key=lambda r: (r[0], r[13] if r[13] is not None else 0)):
        if row[0] not in result:
            result[row[0]] = _op_from_tuple(row)
    return result


def load_sibling_numbers(
    db: Session, company_id: int, work_order_ids: Iterable[int]
) -> Dict[int, List[Tuple[int, Optional[str]]]]:
    """``work_order_id -> [(operation_id, operation_number)]`` for every operation of those work orders."""
    result: Dict[int, List[Tuple[int, Optional[str]]]] = defaultdict(list)
    op = WorkOrderOperation
    for chunk in _chunks(work_order_ids):
        rows = db.execute(
            select(op.work_order_id, op.id, op.operation_number).where(
                op.company_id == company_id, op.work_order_id.in_(chunk)
            )
        ).all()
        for wo_id, op_id, number in rows:
            result[wo_id].append((op_id, number))
    return dict(result)


def _load_work_centers(db: Session, company_id: int) -> Dict[int, WorkCenter]:
    return {wc.id: wc for wc in db.query(WorkCenter).filter(WorkCenter.company_id == company_id).all()}


def load_learning_rows(db: Session, company_id: int, *, now: datetime) -> LearningRows:
    """Every read one learn pass needs (spec section 2.2 (a)-(c), plus own audit activity)."""
    window_start = now - timedelta(days=LEARNING_WINDOW_DAYS)
    op = WorkOrderOperation

    base = _op_join(company_id).where(
        WorkOrder.is_deleted.is_(False),
        WorkOrder.status != WorkOrderStatus.CANCELLED,
        op.status == OperationStatus.COMPLETE,
    )
    ops = _dedupe_ops(db.execute(base.where(op.actual_end >= window_start)).all())
    no_actual_end = int(
        db.execute(
            select(func.count(op.id))
            .select_from(op)
            .join(WorkOrder, WorkOrder.id == op.work_order_id)
            .where(
                op.company_id == company_id,
                WorkOrder.company_id == company_id,
                WorkOrder.is_deleted.is_(False),
                WorkOrder.status != WorkOrderStatus.CANCELLED,
                op.status == OperationStatus.COMPLETE,
                op.actual_end.is_(None),
            )
        ).scalar()
        or 0
    )

    te = TimeEntry
    columns = (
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
    )
    labor_types = [TimeEntryType(v) for v in LABOR_TYPE_VALUES]
    entry_rows: Dict[int, Sequence[Any]] = {}
    recent = db.execute(
        select(*columns).where(
            te.company_id == company_id,
            te.entry_type.in_(labor_types),
            te.clock_in >= window_start - timedelta(days=1),
        )
    ).all()
    for row in recent:
        entry_rows[row[0]] = row
    for chunk in _chunks(ops.keys()):
        for row in db.execute(
            select(*columns).where(
                te.company_id == company_id, te.entry_type.in_(labor_types), te.operation_id.in_(chunk)
            )
        ).all():
            entry_rows[row[0]] = row
    entries = [
        EntryRow(
            id=r[0],
            user_id=r[1],
            operation_id=r[2],
            work_center_id=r[3],
            entry_type=_enum_value(r[4]) or TimeEntryType.RUN.value,
            clock_in=r[5],
            clock_out=r[6],
            source=r[7],
            clock_out_source=r[8],
            quantity_produced=float(r[9] or 0),
            quantity_scrapped=float(r[10] or 0),
            still_working_confirmed_at=r[11],
        )
        for r in entry_rows.values()
    ]
    entries.sort(key=lambda e: (e.clock_in, e.id))

    # (c) pre-137 close evidence: a person's set-clock-out audit row on a NULL-source entry.
    null_source_closed = [e.id for e in entries if e.clock_out is not None and e.clock_out_source is None]
    supervisor_ids: Set[int] = set()
    for chunk in _chunks(null_source_closed):
        rows = db.execute(
            select(AuditLog.resource_id).where(
                AuditLog.company_id == company_id,
                AuditLog.resource_type == "time_entry",
                AuditLog.action.in_(SET_CLOCK_OUT_ACTIONS),
                AuditLog.resource_id.in_(chunk),
            )
        ).all()
        supervisor_ids.update(r[0] for r in rows if r[0] is not None)

    # Labor AI closes whose anchor was the operator's own next clock-in at the work center.
    ai_closed = [e.id for e in entries if e.clock_out_source == "labor_ai"]
    anchor_ids: Set[int] = set()
    for chunk in _chunks(ai_closed):
        rows = db.execute(
            select(LaborAiDecision.time_entry_id).where(
                LaborAiDecision.company_id == company_id,
                LaborAiDecision.time_entry_id.in_(chunk),
                LaborAiDecision.action == "close",
                LaborAiDecision.anchor == NEXT_CLOCK_IN_ANCHOR,
                LaborAiDecision.status != "reverted",
            )
        ).all()
        anchor_ids.update(r[0] for r in rows)

    # (d) each user's latest own audit activity on each operation they hold entries on.
    activity: Dict[Tuple[int, int], datetime] = {}
    users = {e.user_id for e in entries}
    op_ids = {e.operation_id for e in entries if e.operation_id is not None}
    if users and op_ids:
        user_list = sorted(users)
        for chunk in _chunks(op_ids):
            for u_chunk in _chunks(user_list):
                rows = db.execute(
                    select(AuditLog.user_id, AuditLog.resource_id, func.max(AuditLog.timestamp))
                    .where(
                        AuditLog.company_id == company_id,
                        AuditLog.resource_type.in_(OPERATION_RESOURCE_TYPES),
                        AuditLog.resource_id.in_(chunk),
                        AuditLog.user_id.in_(u_chunk),
                    )
                    .group_by(AuditLog.user_id, AuditLog.resource_id)
                ).all()
                for user_id, resource_id, latest in rows:
                    if user_id is not None and resource_id is not None and latest is not None:
                        activity[(user_id, resource_id)] = latest

    work_centers = _load_work_centers(db, company_id)
    return LearningRows(
        company_id=company_id,
        now=now,
        window_start=window_start,
        ops=ops,
        no_actual_end=no_actual_end,
        entries=entries,
        supervisor_entry_ids=supervisor_ids,
        handoff_anchor_entry_ids=anchor_ids,
        activity=activity,
        sibling_numbers=load_sibling_numbers(db, company_id, {o.work_order_id for o in ops.values()}),
        work_centers=work_centers,
        laser_wc_ids={wc_id for wc_id, wc in work_centers.items() if is_laser_work_center(wc)},
    )


def operation_contexts_for(
    db: Session, company_id: int, operations: Sequence[WorkOrderOperation]
) -> Dict[int, OperationContext]:
    """Contexts for live operations (fill / assessment): the operation's own work center, one read each."""
    if not operations:
        return {}
    ids = [o.id for o in operations]
    rows: List[Sequence[Any]] = []
    for chunk in _chunks(ids):
        rows.extend(db.execute(_op_join(company_id).where(WorkOrderOperation.id.in_(chunk))).all())
    op_rows = _dedupe_ops(rows)
    siblings = load_sibling_numbers(db, company_id, {o.work_order_id for o in op_rows.values()})
    wc_names = {
        wc_id: name
        for wc_id, name in db.execute(
            select(WorkCenter.id, WorkCenter.name).where(
                WorkCenter.company_id == company_id,
                WorkCenter.id.in_({o.work_center_id for o in op_rows.values() if o.work_center_id is not None} or {-1}),
            )
        ).all()
    }
    return {
        op_id: context_from_row(
            row, row.work_center_id, wc_names.get(row.work_center_id), siblings.get(row.work_order_id, ())
        )
        for op_id, row in op_rows.items()
    }


def operation_context_for(db: Session, company_id: int, operation: WorkOrderOperation) -> Optional[OperationContext]:
    return operation_contexts_for(db, company_id, [operation]).get(operation.id)


# ---------------------------------------------------------------------------------------------
# Close source, intervals, batches
# ---------------------------------------------------------------------------------------------
def classify_close_source(entry: EntryRow, op: Optional[OpRow], *, supervisor_hit: bool = False) -> Optional[str]:
    """The effective close source (spec 2.2): stored value, else evidence-derived. None while open."""
    if entry.clock_out is None:
        return None
    stored = entry.clock_out_source
    if stored:
        if stored == "operation_complete" and op is not None and op.completed_by == entry.user_id:
            return "own_completion"
        return stored
    if supervisor_hit:
        return "supervisor"
    if (
        op is not None
        and op.actual_end is not None
        and abs(entry.clock_out - op.actual_end) <= COMPLETION_CLOSE_TOLERANCE
    ):
        return "own_completion" if entry.user_id == op.completed_by else "operation_complete"
    return "operator"


def _next_same_wc(entry: EntryRow, user_entries: Sequence[EntryRow]) -> Optional[EntryRow]:
    wc = entry.work_center_id
    for other in user_entries:
        if other.id == entry.id or other.work_center_id != wc:
            continue
        if (other.clock_in, other.id) > (entry.clock_in, entry.id):
            return other
    return None


def handoff_successor(
    entry: EntryRow,
    user_entries: Sequence[EntryRow],
    *,
    now: datetime,
    activity: Dict[Tuple[int, int], datetime],
) -> Optional[EntryRow]:
    """The same-machine clock-in that cuts ``entry`` short on a single-job work center, or None.

    The ONE handoff-truncation rule (:func:`effective_intervals` applies it; the assessment's
    listed-machine overlap review reads it, so it flags exactly the clocks the learner and the
    judgement shorten). The caller checks the work center is listed; ``user_entries`` is the
    person's entries sorted by ``(clock_in, id)``. A successor counts when it is a different
    operation, clocked in at least the batch gap after ``entry`` and before ``entry`` ended, and
    neither the person's own activity nor a still-working answer shows ``entry`` kept running past it.
    """
    successor = _next_same_wc(entry, user_entries)
    if (
        successor is None
        or successor.operation_id == entry.operation_id
        or successor.clock_in - entry.clock_in < timedelta(minutes=BATCH_GAP_MINUTES)
        or successor.clock_in >= entry.end(now)
    ):
        return None
    latest = activity.get((entry.user_id, entry.operation_id)) if entry.operation_id else None
    if latest is not None and latest > successor.clock_in:
        return None
    confirmed = entry.still_working_confirmed_at
    if confirmed is not None and confirmed > successor.clock_in:
        return None
    return successor


def effective_intervals(
    entries: Sequence[EntryRow],
    *,
    now: datetime,
    single_job_wc_ids: Iterable[int],
    activity: Dict[Tuple[int, int], datetime],
    break_windows: Sequence[Any] = (),
    tz: Any = None,
) -> Dict[int, List[Interval]]:
    """Entry id -> its effective pieces (handoff-truncated on single-job work centers, minus breaks)."""
    single = set(single_job_wc_ids)
    by_user: Dict[int, List[EntryRow]] = defaultdict(list)
    for entry in entries:
        by_user[entry.user_id].append(entry)
    result: Dict[int, List[Interval]] = {}
    for user_entries in by_user.values():
        user_entries.sort(key=lambda e: (e.clock_in, e.id))
        for entry in user_entries:
            end = entry.end(now)
            if entry.work_center_id in single:
                successor = handoff_successor(entry, user_entries, now=now, activity=activity)
                if successor is not None:
                    end = min(end, successor.clock_in)
            if break_windows and tz is not None:
                result[entry.id] = subtract_windows((entry.clock_in, end), break_windows, tz)
            else:
                result[entry.id] = [(entry.clock_in, end)] if end > entry.clock_in else []
    return result


def detect_batches(entries: Sequence[EntryRow]) -> List[List[EntryRow]]:
    """Clusters of one user's entries at one work center whose clock-ins chain within 5 minutes
    AND whose intervals actually overlap (each joining entry starts while an earlier member is
    still open), touching two or more operations. Clock-ins alone are not enough: a 07:00-07:01
    clock on the wrong job followed by the right one at 07:02 is a correction, not a batch."""
    groups: Dict[Tuple[int, Optional[int]], List[EntryRow]] = defaultdict(list)
    for entry in entries:
        if entry.operation_id is not None:
            groups[(entry.user_id, entry.work_center_id)].append(entry)
    gap = timedelta(minutes=BATCH_GAP_MINUTES)
    batches: List[List[EntryRow]] = []
    for group in groups.values():
        group.sort(key=lambda e: (e.clock_in, e.id))
        cluster: List[EntryRow] = []
        for entry in group:
            if cluster and (
                entry.clock_in - cluster[-1].clock_in > gap
                or not any(member.clock_out is None or member.clock_out > entry.clock_in for member in cluster)
            ):
                if len({e.operation_id for e in cluster}) >= 2:
                    batches.append(cluster)
                cluster = []
            cluster.append(entry)
        if len({e.operation_id for e in cluster}) >= 2:
            batches.append(cluster)
    return batches


# ---------------------------------------------------------------------------------------------
# Backfill detection (owner ruling B, 2026-12-07)
# ---------------------------------------------------------------------------------------------
def entry_units(entry: Any) -> float:
    """Pieces (sheets on a laser nest) booked on one entry: good + scrap."""
    return float(getattr(entry, "quantity_produced", 0) or 0) + float(getattr(entry, "quantity_scrapped", 0) or 0)


def entry_density(entry: Any, effective: Sequence[Interval]) -> Optional[float]:
    """Units booked on ``entry`` per hour of its effective time, or None (nothing booked / no time).

    The weight of the entry's job in a shared machine segment (``labor_stats.shared_segments``).
    """
    units = entry_units(entry)
    hours = sum((e - s).total_seconds() for s, e in effective if e > s) / 3600.0
    if units <= 0 or hours <= 0:
        return None
    return units / hours


def _entry_minutes(entry: Any) -> Optional[float]:
    if entry.clock_out is None:
        return None
    return max(0.0, (entry.clock_out - entry.clock_in).total_seconds() / 60.0)


def is_quick_entry(entry: Any) -> bool:
    """A closed labor entry that booked pieces in under 2 minutes of clock time.

    Every ``laser_instant`` and ``quick_chain`` entry is quick by construction; a
    ``far_below_learned`` one may not be. Only a QUICK backfilled entry is approvable by the
    backfill rule -- a longer one is real clock time with a suspicious count and goes through
    the normal rules (``labor_ai_assessment_service`` C3b).
    """
    return _quick(entry)


def _quick(entry: Any) -> bool:
    """A closed labor entry that booked pieces in under 2 minutes of clock time."""
    minutes = _entry_minutes(entry)
    return (
        minutes is not None
        and minutes < BACKFILL_QUICK_MINUTES
        and entry_units(entry) > 0
        and _entry_type(entry) in LABOR_TYPE_VALUES
    )


def _entry_type(entry: Any) -> str:
    value = getattr(entry, "entry_type", None)
    return str(getattr(value, "value", value) or "")


def quick_chain_ids(entries: Iterable[Any]) -> Set[int]:
    """Entries in a quick chain: one person's quick entries (:func:`_quick`) whose clock-ins
    follow each other within 10 minutes, touching at least 3 different operations -- someone
    tapping through jobs to record work already done. Other (longer) clocks in between, e.g. a
    nest left running, do not break a chain."""
    by_user: Dict[int, List[Any]] = defaultdict(list)
    for entry in entries:
        if _quick(entry):
            by_user[entry.user_id].append(entry)
    chained: Set[int] = set()

    def close(run: List[Any]) -> None:
        if len({e.operation_id for e in run if e.operation_id is not None}) >= BACKFILL_CHAIN_MIN_OPERATIONS:
            chained.update(e.id for e in run)

    for quick in by_user.values():
        quick.sort(key=lambda e: (e.clock_in, e.id))
        run: List[Any] = []
        for entry in quick:
            if run and entry.clock_in - run[-1].clock_in > BACKFILL_CHAIN_GAP:
                close(run)
                run = []
            run.append(entry)
        close(run)
    return chained


def backfill_signal(
    entry: Any,
    *,
    is_laser: bool,
    lower_band_per_unit: Optional[float] = None,
    in_quick_chain: bool = False,
) -> Optional[str]:
    """Why ``entry`` was recorded after the work rather than timed, or None (PURE; never stored).

    The ONE rule (owner ruling B, 2026-12-07), used by the learner, the assessment, Labor
    Review, the cycle-time learner and the delivery prediction. Only a CLOSED labor entry that
    booked pieces (sheets) can be backfill:

    * ``laser_instant`` -- a laser nest operation: under 2 minutes of clock time and under
      1 minute per sheet. No real nest sheet cuts that fast; this is the "4 sheets in 0 min" a
      person taps in when they forgot to run the ERP.
    * ``far_below_learned`` -- the time per piece is under 10% of the LOW edge of the learned
      band for this exact work (needs learned history; any operation).
    * ``quick_chain`` -- one of 3+ quick entries (each under 2 minutes, pieces booked) by the same
      person on different operations, clock-ins within 10 minutes of each other.

    A non-laser entry is NEVER backfill on its duration alone: a genuine 30-second deburr of
    one piece is real work. ``TimeEntry.source`` is not read or written here.
    """
    minutes = _entry_minutes(entry)
    units = entry_units(entry)
    if minutes is None or units <= 0 or _entry_type(entry) not in LABOR_TYPE_VALUES:
        return None
    if is_laser and minutes < BACKFILL_QUICK_MINUTES and minutes / units < BACKFILL_LASER_MINUTES_PER_SHEET:
        return "laser_instant"
    if (
        lower_band_per_unit is not None
        and lower_band_per_unit > 0
        and (minutes / 60.0) / units < BACKFILL_RELATIVE_FRACTION * lower_band_per_unit
    ):
        return "far_below_learned"
    if in_quick_chain:
        return "quick_chain"
    return None


def backfill_signals(
    entries: Sequence[Any],
    *,
    laser_op_ids: Collection[int],
    lower_band_per_unit: Optional[Callable[[Any], Optional[float]]] = None,
    judged_ids: Optional[Collection[int]] = None,
) -> Dict[int, str]:
    """``entry id -> signal`` for every backfilled entry of ``entries`` (or of ``judged_ids``).

    ``entries`` must include the person's neighbouring entries (the quick-chain rule reads
    them); ``laser_op_ids`` are the operations with a live nest; ``lower_band_per_unit(entry)``
    is the learned band's low edge per unit for that entry's work, when the caller has one.
    """
    chained = quick_chain_ids(entries)
    result: Dict[int, str] = {}
    for entry in entries:
        if judged_ids is not None and entry.id not in judged_ids:
            continue
        band = lower_band_per_unit(entry) if lower_band_per_unit is not None and entry_units(entry) > 0 else None
        signal = backfill_signal(
            entry,
            is_laser=entry.operation_id is not None and entry.operation_id in laser_op_ids,
            lower_band_per_unit=band,
            in_quick_chain=entry.id in chained,
        )
        if signal is not None:
            result[entry.id] = signal
    return result


# ---------------------------------------------------------------------------------------------
# Building samples
# ---------------------------------------------------------------------------------------------
def _op_wc(entry: EntryRow, op: OpRow) -> Optional[int]:
    return entry.work_center_id if entry.work_center_id is not None else op.work_center_id


def _wc_p90(stats: Dict[int, List[float]], wc_id: Optional[int]) -> Optional[float]:
    hours = stats.get(wc_id or -1)
    if not hours or len(hours) < WORK_CENTER_P90_MIN_ENTRIES:
        return None
    return quantile(hours, 0.9)


def build_samples(
    rows: LearningRows,
    *,
    single_job_wc_ids: Iterable[int],
    calendar: Optional[ProductionCalendar] = None,
    break_windows: Sequence[Any] = (),
    lower_band_per_unit: Optional[Callable[[EntryRow], Optional[float]]] = None,
    rate_per_unit: Optional[Callable[[EntryRow], Optional[float]]] = None,
) -> SampleBuild:
    """Apply every rejection rule and return the learnable samples plus the rejection tally.

    ``lower_band_per_unit`` (entry -> the PREVIOUS learn's band low edge per unit for that
    entry's work) feeds the backfill detector's relative signal; without it the detector uses
    its laser and quick-chain signals only. ``rate_per_unit`` (entry -> the PREVIOUS learn's
    hours per sheet of that entry's OWN nest, laser nests only) weights a shared machine segment
    by expected machine time (``labor_stats.shared_segments``); without it, or for a nest with
    no history, the segment is shared by sheets booked or evenly.
    """
    now = rows.now
    single = frozenset(single_job_wc_ids)
    build = SampleBuild()
    build.operations_considered = len(rows.ops) + rows.no_actual_end
    build.entries_considered = len(rows.entries)
    if rows.no_actual_end:
        build.rejected_by_reason["no_actual_end"] += rows.no_actual_end

    tz = calendar.tz if calendar is not None else None
    pieces = effective_intervals(
        rows.entries,
        now=now,
        single_job_wc_ids=single,
        activity=rows.activity,
        break_windows=break_windows,
        tz=tz,
    )
    by_user: Dict[int, List[EntryRow]] = defaultdict(list)
    by_op: Dict[int, List[EntryRow]] = defaultdict(list)
    for entry in rows.entries:
        by_user[entry.user_id].append(entry)
        if entry.operation_id is not None:
            by_op[entry.operation_id].append(entry)
    for user_entries in by_user.values():
        user_entries.sort(key=lambda e: (e.clock_in, e.id))

    # Owner ruling B (2026-12-07): work recorded after the fact is never learned from, and its
    # (near-zero) clock never takes a share of a real clock it happens to overlap.
    backfilled = backfill_signals(
        rows.entries,
        laser_op_ids={op_id for op_id, op in rows.ops.items() if op.has_nest},
        lower_band_per_unit=lower_band_per_unit,
    )

    # Person-split hours per entry: each person's labor timeline cut at every boundary.
    person_share: Dict[int, float] = {}
    for user_entries in by_user.values():
        intervals = [(e.id, piece) for e in user_entries if e.id not in backfilled for piece in pieces.get(e.id, [])]
        person_share.update(split_concurrent(intervals))

    # Sheets per hour booked on each entry: the weight its job carries in a shared machine segment.
    density: Dict[int, Optional[float]] = {e.id: entry_density(e, pieces.get(e.id, [])) for e in rows.entries}
    # Hours per sheet of each laser entry's own nest (previous learn): with density, its expected
    # machine time per hour -- what a shared segment is weighted by when every job open has one.
    rate: Dict[int, Optional[float]] = {}
    for entry in rows.entries:
        op = rows.ops.get(entry.operation_id) if entry.operation_id is not None else None
        rate[entry.id] = (
            rate_per_unit(entry) if (rate_per_unit is not None and op is not None and op.has_nest) else None
        )

    # Per person and work center: their labor pieces sorted by start (machine share, laser kinds).
    at_machine: Dict[
        Tuple[int, Optional[int]], List[Tuple[datetime, datetime, Any, Optional[float], Optional[float]]]
    ] = defaultdict(list)
    for entry in rows.entries:
        if entry.id in backfilled:
            continue
        job = entry.operation_id if entry.operation_id is not None else ("entry", entry.id)
        for start, end in pieces.get(entry.id, []):
            at_machine[(entry.user_id, entry.work_center_id)].append(
                (start, end, job, density[entry.id], rate[entry.id])
            )
    machine_starts: Dict[Tuple[int, Optional[int]], List[datetime]] = {}
    machine_longest: Dict[Tuple[int, Optional[int]], timedelta] = {}
    for key, items in at_machine.items():
        items.sort(key=lambda item: (item[0], item[1]))
        machine_starts[key] = [item[0] for item in items]
        machine_longest[key] = max(item[1] - item[0] for item in items)

    def machine_hours(run_entries: Sequence[EntryRow], member_ops: Set[int]) -> float:
        """The run entries' machine time, shared with any other job the same people held open at
        the same work center at once, in proportion to each job's expected machine time (or the
        sheets booked; ``labor_stats.shared_segments``). ``member_ops`` are the job's own
        operations."""
        own: Dict[int, List[Tuple[datetime, datetime, Optional[float], Optional[float]]]] = defaultdict(list)
        places: Dict[int, Set[Optional[int]]] = defaultdict(set)
        for e in run_entries:
            own[e.user_id].extend((s, t, density[e.id], rate[e.id]) for s, t in pieces.get(e.id, []))
            places[e.user_id].add(e.work_center_id)
        spans = [(p[0], p[1]) for ivs in own.values() for p in ivs]
        if not spans:
            return 0.0
        lo = min(s for s, _ in spans)
        hi = max(e for _, e in spans)
        others: Dict[int, List[Tuple[Any, Interval, Optional[float], Optional[float]]]] = defaultdict(list)
        for user, wcs in places.items():
            for wc in wcs:
                key = (user, wc)
                items = at_machine.get(key)
                if not items:
                    continue
                floor = lo - machine_longest[key]
                index = bisect_left(machine_starts[key], hi) - 1
                while index >= 0 and items[index][0] >= floor:
                    start, end, job, weight, job_rate = items[index]
                    if end > lo and job not in member_ops:
                        others[user].append((job, (start, end), weight, job_rate))
                    index -= 1
        return machine_share_hours(own, others)

    sources: Dict[int, Optional[str]] = {}
    for entry in rows.entries:
        op = rows.ops.get(entry.operation_id) if entry.operation_id is not None else None
        sources[entry.id] = classify_close_source(entry, op, supervisor_hit=entry.id in rows.supervisor_entry_ids)

    # Work-center entry-length stats from trusted entries (rule 5 and the ``work_center`` kind).
    for entry in rows.entries:
        if entry.clock_out is None or entry.source in BASELINE_EXCLUDED_SOURCES or entry.id in backfilled:
            continue
        if sources[entry.id] not in ("operator", "own_completion"):
            continue
        hours = (entry.clock_out - entry.clock_in).total_seconds() / 3600.0
        if hours <= 0 or hours > SUSPECT_ENTRY_HOURS or entry.work_center_id is None:
            continue
        build.wc_entry_hours.setdefault(entry.work_center_id, []).append(hours)
        if entry.operation_id is not None:
            build.wc_entry_ops.setdefault(entry.work_center_id, set()).add(entry.operation_id)

    def entry_reason(entry: EntryRow, op: OpRow) -> Optional[str]:
        if entry.source in BASELINE_EXCLUDED_SOURCES:
            return "backfill_source"
        if entry.clock_out is None:
            return "open_entry"
        source = sources[entry.id]
        user_entries = by_user[entry.user_id]
        if source == "labor_ai" and entry.id not in rows.handoff_anchor_entry_ids:
            return "estimated_close"
        if source == "supervisor":
            nxt = _next_same_wc(entry, user_entries)
            handoff = (
                entry.work_center_id in single
                and nxt is not None
                and abs(nxt.clock_in - entry.clock_out) <= HANDOFF_EQUAL_TOLERANCE
            )
            if not handoff:
                return "estimated_close_person"
        if source in ("operation_complete", "operation_hold"):
            latest = rows.activity.get((entry.user_id, op.id))
            last_own = entry.clock_in if latest is None else max(entry.clock_in, min(latest, entry.clock_out))
            elsewhere = any(
                other.id != entry.id and last_own < other.clock_in < entry.clock_out for other in user_entries
            )
            duration = (entry.clock_out - entry.clock_in).total_seconds() / 3600.0
            p90 = _wc_p90(build.wc_entry_hours, _op_wc(entry, op))
            too_long = duration > p90 if p90 is not None else duration > OTHER_CLOSE_FALLBACK_HOURS
            if elsewhere or too_long:
                return "closed_by_other_action"
        if source in ("operator", "own_completion"):
            duration = (entry.clock_out - entry.clock_in).total_seconds() / 3600.0
            if duration > SUSPECT_ENTRY_HOURS:
                return "suspect_long"
            if calendar is not None:
                shift_end = entry_shift_end(entry.clock_in, entry.clock_out, calendar, entry.work_center_id)
                if shift_end is not None and entry.clock_out > shift_end + PAST_SHIFT_SUSPECT:
                    return "suspect_long"
        return None

    def op_reason(op: OpRow, entries: Sequence[EntryRow]) -> Optional[str]:
        for entry in entries:
            reason = entry_reason(entry, op)
            if reason:
                return reason
        return None

    def op_level_reason(op: OpRow, entries: Sequence[EntryRow]) -> Optional[str]:
        if any(e.id in backfilled for e in entries):
            # One backfilled entry drops the whole instance: its sheets sit in op.cycled while
            # its time is ~0, so the rate would be understated (ruling B).
            return "backfill_detected"
        if op.cycled <= 0:
            return "no_quantity"
        run_entries = [e for e in entries if e.entry_type == TimeEntryType.RUN.value]
        if not run_entries:
            return "no_run"
        run_pieces = [p for e in run_entries for p in pieces.get(e.id, [])]
        if interval_union_hours(run_pieces) * 60.0 < MIN_RUN_MINUTES:
            return "too_short"
        if op.has_nest:
            # A nest's rate is its run time / sheets: every sheet in the denominator must have
            # been booked on a timed entry (desk / force-complete sheets were never timed).
            timed = sum(e.quantity_produced + e.quantity_scrapped for e in entries)
            if timed < LASER_TIMED_COVERAGE_MIN * op.cycled:
                return "untimed_sheets"
        completer_has_entry = op.completed_by is not None and any(e.user_id == op.completed_by for e in entries)
        if not completer_has_entry and not op.has_nest:
            reported = sum(e.quantity_produced + e.quantity_scrapped for e in entries)
            if reported < PARTIAL_COVERAGE_MIN * op.cycled:
                return "partial_coverage"
        per_wc: Dict[Optional[int], List[Interval]] = defaultdict(list)
        for e in run_entries:
            per_wc[_op_wc(e, op)].extend(pieces.get(e.id, []))
        if len(per_wc) > 1:
            shares = {wc: interval_union_hours(p) for wc, p in per_wc.items()}
            total = sum(shares.values())
            if total > 0 and 1.0 - max(shares.values()) / total > SPLIT_WC_MAX_MINORITY:
                return "split_work_centers"
        return None

    def dominant_wc(op: OpRow, entries: Sequence[EntryRow]) -> Optional[int]:
        shares: Dict[Optional[int], float] = defaultdict(float)
        for e in entries:
            if e.entry_type == TimeEntryType.RUN.value:
                shares[_op_wc(e, op)] += interval_union_hours(pieces.get(e.id, []))
        if not shares:
            return op.work_center_id
        return max(shares.items(), key=lambda kv: (kv[1], -(kv[0] or 0)))[0]

    def hours_for(
        op_entries: Sequence[EntryRow], member_ops: Set[int], laser: bool
    ) -> Tuple[float, float, Optional[float]]:
        run = [e for e in op_entries if e.entry_type == TimeEntryType.RUN.value]
        setup = [e for e in op_entries if e.entry_type == TimeEntryType.SETUP.value]
        if laser:
            machine = machine_hours(run, member_ops)
        else:  # not read for part kinds (they learn person hours); kept as the plain union
            machine = interval_union_hours(p for e in run for p in pieces.get(e.id, []))
        person = sum(person_share.get(e.id, 0.0) for e in run)
        setup_hours = interval_union_hours(p for e in setup for p in pieces.get(e.id, [])) if setup else None
        return machine, person, setup_hours

    def add_individual(op_id: int) -> None:
        op = rows.ops[op_id]
        entries = by_op.get(op_id, [])
        wc_id = dominant_wc(op, entries)
        wc = rows.work_centers.get(wc_id) if wc_id is not None else None
        machine, person, setup_hours = hours_for(entries, {op_id}, op.has_nest)
        build.samples.append(
            Sample(
                op_ids=(op_id,),
                ctx=context_from_row(
                    op, wc_id, wc.name if wc else None, rows.sibling_numbers.get(op.work_order_id, ())
                ),
                units=op.cycled,
                machine_hours=machine,
                person_hours=person,
                setup_hours=setup_hours,
                actual_end=op.actual_end or now,
                n_entries=len(entries),
            )
        )

    for op_id, op in rows.ops.items():
        entries = by_op.get(op_id, [])
        reason = op_reason(op, entries) or op_level_reason(op, entries)
        if reason:
            build.rejected_by_reason[reason] += 1
            continue
        # Every operation -- a batch member too -- is learned on its own share of the time, so
        # every laser nest trains its own key (ruling A; the same-spec batch special case that
        # trained only the sheet row is gone).
        add_individual(op_id)
    return build


def entry_stats(hours: Sequence[float]) -> Tuple[Optional[float], Optional[float]]:
    """``(median, p90)`` of entry lengths, or ``(None, None)``."""
    if not hours:
        return None, None
    return median(hours), quantile(hours, 0.9)
