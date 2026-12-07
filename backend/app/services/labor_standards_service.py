"""The Labor AI learner and the learned-standards index.

``learn_company`` rebuilds ``labor_time_standards`` for one company from its completed
work (spec section 2): it loads the rows once (:mod:`labor_samples`), maps each sample to
its keys, computes robust per-key statistics over ln(hours per unit) (:mod:`labor_stats`),
shrinks each key toward its leave-child-out parent (except a laser nest key, whose centre is its
own history -- owner ruling A, 2026-12-07), and replaces the company's rows in ONE
transaction together with ``labor_ai_state`` and one best-effort audit row.

:class:`StandardsIndex` is the read side: it loads the rows a set of operation contexts
can resolve to (one query), applies leave-one-out when the operation being judged is one
of a key's own samples, and returns the first key in the chain that passes the gate for a
purpose. :func:`expected_hours` turns a resolved standard into hours for a unit count.

The table is derived data: stale keys are physically deleted, and nothing here mutates a
business record.
"""

from __future__ import annotations

import logging
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.labor_ai import LEARNER_VERSION, LaborAiState, LaborTimeStandard
from app.services import labor_stats as stats
from app.services.labor_ai_audit import LaborAiAudit
from app.services.labor_ai_settings_service import get_settings
from app.services.labor_ai_state_service import acquire_lease, record_learn, release_lease
from app.services.labor_ai_types import OperationContext, ResolvedStandard, StandardKey
from app.services.labor_samples import (  # noqa: F401  (constants re-exported, spec 2.1)
    BATCH_GAP_MINUTES,
    CHUNK,
    LEARNING_WINDOW_DAYS,
    MIN_RUN_MINUTES,
    PARTIAL_COVERAGE_MIN,
    SPLIT_WC_MAX_MINORITY,
    SUSPECT_ENTRY_HOURS,
    WORK_CENTER_P90_MIN_ENTRIES,
    LearningRows,
    Sample,
    build_samples,
    context_from_row,
    entry_stats,
    laser_wc_key,
    load_learning_rows,
    operation_keys,
    part_keys,
    program_key,
    sheet_wc_key,
    work_center_key,
)
from app.services.labor_shift import single_job_work_center_ids
from app.services.production_calendar_service import load_production_calendar

logger = logging.getLogger(__name__)

NU0 = 4
SIGMA0_DEFAULT = 0.35
K_DEFAULT: Dict[str, float] = {"laser_program": 0.5, "laser_file": 0.5, "laser_sheet_wc": 1.0, "part_op_wc": 2.0}
# Laser kinds are LINEAR in sheets (owner ruling A, 2026-12-07: "that total time divided by
# the qty of sheets run"): expected = per-sheet rate x sheets, no size exponent, no clamp.
# Part kinds keep the fitted exponent.
BETA_DEFAULT: Dict[str, float] = {"laser": 1.0, "part": 0.85}
EB_MIN_KEYS = 5
# The newest samples kept per key. A known approximation: the leave-one-out recompute (judging an
# operation without its own sample) works from these stored samples, so for a key with more than
# 50 jobs the judged band rests on n <= 49 and a spread that can differ from the stored posterior,
# and an operation older than the newest 50 gets no leave-one-out at all. The approve gate (n >= 3)
# is unaffected; only band width can differ between recomputed and stored keys.
MAX_STORED_SAMPLES = 50
# Size scaling may move an estimate at most this far from the linear (rate x units) one.
SIZE_SCALE_MIN = 0.25
SIZE_SCALE_MAX = 4.0
LEARN_AUDIT_ACTION = "LABOR_AI_LEARN"

LASER_KINDS = ("laser_program", "laser_file", "laser_sheet_wc", "laser_wc")
PART_KINDS = ("part_op_wc", "part_op")
PARENT_KIND: Dict[str, str] = {
    "laser_program": "laser_sheet_wc",
    "laser_file": "laser_sheet_wc",
    "laser_sheet_wc": "laser_wc",
    "part_op_wc": "part_op",
}
# Hops are counted from the canonical position in the chain: an exact key is 0 hops.
CANONICAL_HOPS: Dict[str, int] = {
    "laser_program": 0,
    "laser_file": 0,
    "laser_sheet_wc": 1,
    "laser_wc": 2,
    "part_op_wc": 0,
    "part_op": 1,
}
EXACT_KINDS = ("laser_program", "laser_file", "part_op_wc")
# A nest key's centre is its OWN history (median of its jobs' per-sheet rates), never shrunk
# toward the sheet-size row: different nests on one sheet size run at different speeds.
NEST_KINDS = ("laser_program", "laser_file")
PURPOSES = ("fill", "approve", "veto", "duration")
# Purposes that JUDGE an entry (or close a clock): a laser nest may use only its own key.
JUDGING_PURPOSES = ("approve", "veto", "duration")
# The pooled totals ride in the ``samples`` JSON as one marker element (no migration): every
# reader of points skips it (``point_from_json``), and :func:`totals_from_samples` reads it.
TOTALS_MARKER = "totals"


def _group(kind: str) -> str:
    return "laser" if kind in LASER_KINDS else "part"


def _unit(kind: str) -> str:
    if kind == "work_center":
        return "entry"
    return "sheet" if kind in LASER_KINDS else "unit"


def _basis(kind: str) -> str:
    if kind == "work_center":
        return "entry"
    return "machine" if kind in LASER_KINDS else "person"


def default_kind_params() -> Dict[str, Any]:
    return {
        "sigma0": {kind: SIGMA0_DEFAULT for kind in LASER_KINDS + PART_KINDS},
        "k": dict(K_DEFAULT),
        "beta": dict(BETA_DEFAULT),
    }


def _param(params: Optional[Dict[str, Any]], group: str, key: str, default: float) -> float:
    try:
        value = (params or {}).get(group, {}).get(key)
        return float(value) if value is not None and math.isfinite(float(value)) else default
    except (TypeError, ValueError, AttributeError):
        return default


def kind_k(params: Optional[Dict[str, Any]], kind: str) -> float:
    return _param(params, "k", kind, K_DEFAULT.get(kind, 1.0))


def kind_sigma0(params: Optional[Dict[str, Any]], kind: str) -> float:
    return _param(params, "sigma0", kind, SIGMA0_DEFAULT)


def kind_beta(params: Optional[Dict[str, Any]], kind: str) -> float:
    group = _group(kind)
    if group == "laser":
        return 1.0  # linear in sheets, whatever an older learn stored
    return _param(params, "beta", group, BETA_DEFAULT[group])


def _shrinks(kind: str) -> bool:
    """Whether a kind's centre is shrunk toward its parent (every kind but a nest key)."""
    return kind not in NEST_KINDS


# ---------------------------------------------------------------------------------------------
# Points and per-key statistics (shared by learn time and leave-one-out at read time)
# ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Point:
    op_ids: Tuple[int, ...]
    hours: float
    units: float
    setup: Optional[float]
    actual_end: datetime
    n_entries: int = 0

    @property
    def log_rate(self) -> float:
        return math.log(self.hours / self.units)

    def touches(self, excluded: Iterable[int]) -> bool:
        excluded_set = set(excluded)
        return any(op_id in excluded_set for op_id in self.op_ids)

    def as_json(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "op_id": self.op_ids[0] if len(self.op_ids) == 1 else None,
            "hours": round(self.hours, 6),
            "units": self.units,
            "rate": round(self.hours / self.units, 6),
            "actual_end": self.actual_end.isoformat(),
        }
        if len(self.op_ids) > 1:
            data["op_ids"] = list(self.op_ids)
        if self.setup is not None:
            data["setup"] = round(self.setup, 6)
        return data


def point_from_json(raw: Dict[str, Any]) -> Optional[Point]:
    if not isinstance(raw, dict) or TOTALS_MARKER in raw:
        return None
    try:
        op_ids = tuple(int(x) for x in (raw.get("op_ids") or ([raw["op_id"]] if raw.get("op_id") is not None else [])))
        hours = float(raw["hours"])
        units = float(raw["units"])
        if hours <= 0 or units <= 0:
            return None
        setup = raw.get("setup")
        return Point(
            op_ids=op_ids,
            hours=hours,
            units=units,
            setup=float(setup) if setup is not None else None,
            actual_end=datetime.fromisoformat(str(raw["actual_end"])),
        )
    except (KeyError, TypeError, ValueError):
        return None


def totals_json(points: Sequence[Point]) -> Dict[str, Any]:
    """The pooled totals marker: hours, units and jobs over EVERY kept sample of a key."""
    return {
        TOTALS_MARKER: {
            "hours": round(sum(p.hours for p in points), 6),
            "units": round(sum(p.units for p in points), 6),
            "jobs": len(points),
        }
    }


def totals_from_samples(samples: Any) -> Tuple[Optional[float], Optional[float], Optional[int]]:
    """``(hours_total, units_total, jobs)`` pooled over a key's kept samples (Σ hours, Σ units).

    Read from the totals marker the learner stores; a row learned before the marker existed
    falls back to the stored samples (the newest 50). ``(None, None, None)`` with neither.
    """
    rows = [raw for raw in (samples or ()) if isinstance(raw, dict)]
    for raw in rows:
        marker = raw.get(TOTALS_MARKER)
        if isinstance(marker, dict):
            try:
                return float(marker["hours"]), float(marker["units"]), int(marker["jobs"])
            except (KeyError, TypeError, ValueError):
                break
    points = [p for p in (point_from_json(raw) for raw in rows) if p is not None]
    if not points:
        return None, None, None
    return sum(p.hours for p in points), sum(p.units for p in points), len(points)


@dataclass(frozen=True)
class KeyStats:
    n: int
    m: Optional[float]
    s: float
    inconsistent: bool
    units_median: Optional[float]
    setup_values: Tuple[float, ...]


def key_stats(points: Sequence[Point]) -> KeyStats:
    """Steps 2-3 and the unit / setup summaries over (already trimmed) points."""
    if not points:
        return KeyStats(0, None, 0.0, False, None, ())
    logs = [p.log_rate for p in points]
    m, inconsistent = stats.small_n_center(logs)
    return KeyStats(
        n=len(points),
        m=m,
        s=stats.robust_log_spread(logs),
        inconsistent=inconsistent,
        units_median=stats.median([p.units for p in points]),
        setup_values=tuple(p.setup for p in points if p.setup is not None),
    )


def trim_points(points: Sequence[Point]) -> List[Point]:
    """Step 1: drop gross outliers (n >= 5 only)."""
    if len(points) < stats.TRIM_MIN_N:
        return list(points)
    kept = stats.trim_log_outliers([p.log_rate for p in points])
    return [points[i] for i in kept]


# ---------------------------------------------------------------------------------------------
# Learn
# ---------------------------------------------------------------------------------------------
@dataclass
class LearnResult:
    keys: int = 0
    samples: int = 0
    operations_considered: int = 0
    entries_considered: int = 0
    rejected_by_reason: Dict[str, int] = field(default_factory=dict)
    keys_by_kind: Dict[str, int] = field(default_factory=dict)
    window_days: int = LEARNING_WINDOW_DAYS
    busy: bool = False
    kind_params: Dict[str, Any] = field(default_factory=dict)

    def as_summary(self) -> Dict[str, Any]:
        return {
            "keys": self.keys,
            "samples": self.samples,
            "operations_considered": self.operations_considered,
            "entries_considered": self.entries_considered,
            "rejected_by_reason": dict(self.rejected_by_reason),
            "keys_by_kind": dict(self.keys_by_kind),
            "window_days": self.window_days,
            "busy": self.busy,
        }


@dataclass
class _KeyBuild:
    key: StandardKey
    points: List[Point] = field(default_factory=list)
    kept: List[Point] = field(default_factory=list)
    wc_counts: Counter = field(default_factory=Counter)
    parent: Optional["_KeyBuild"] = None
    own: Optional[KeyStats] = None


def _keys_for_sample(sample: Sample) -> List[StandardKey]:
    ctx = sample.ctx
    if ctx.is_laser:
        keys: List[StandardKey] = []
        exact = program_key(ctx)
        if exact is not None:
            keys.append(exact)
        for maker in (sheet_wc_key, laser_wc_key):
            made = maker(ctx, ctx.work_center_id)
            if made is not None:
                keys.append(made)
        return keys
    return part_keys(ctx)


def _mu_excluding(build: _KeyBuild, excluded: FrozenSet[int], params: Dict[str, Any]) -> Optional[float]:
    """A key's posterior centre computed without the samples touching ``excluded`` (top-down)."""
    points = [p for p in build.kept if not p.touches(excluded)]
    if not points:
        return _mu_excluding(build.parent, excluded, params) if build.parent is not None else None
    own = key_stats(points)
    assert own.m is not None
    kind = build.key.kind
    parent_mu = _mu_excluding(build.parent, excluded, params) if build.parent is not None and _shrinks(kind) else None
    mu, _ = stats.posterior(own.m, own.s, own.n, parent_mu, kind_k(params, kind), kind_sigma0(params, kind), NU0)
    return mu


def _raw_center_excluding(build: _KeyBuild, excluded: FrozenSet[int]) -> Optional[float]:
    points = [p for p in build.kept if not p.touches(excluded)]
    return key_stats(points).m if points else None


def _estimate_kind_params(builds: Dict[Tuple[str, str], _KeyBuild]) -> Dict[str, Any]:
    params = default_kind_params()
    for kind in LASER_KINDS + PART_KINDS:
        of_kind = [b for b in builds.values() if b.key.kind == kind and b.own is not None]
        spreads = [b.own.s for b in of_kind if b.own is not None and b.own.n >= 2]
        params["sigma0"][kind] = stats.eb_sigma0(spreads, default=SIGMA0_DEFAULT, min_keys=EB_MIN_KEYS)
        if kind in K_DEFAULT:
            within: List[float] = []
            deviations: List[float] = []
            for b in of_kind:
                if b.own is None or b.own.n < 2 or b.own.m is None or b.parent is None:
                    continue
                own_ops = frozenset(op for p in b.kept for op in p.op_ids)
                parent_m = _raw_center_excluding(b.parent, own_ops)
                if parent_m is None:
                    continue
                within.append(b.own.s * b.own.s)
                deviations.append((b.own.m - parent_m) ** 2)
            params["k"][kind] = stats.eb_shrinkage_k(within, deviations, default=K_DEFAULT[kind], min_keys=EB_MIN_KEYS)
    per_key = [[(p.units, p.hours) for p in b.kept] for b in builds.values() if b.key.kind == "part_op_wc"]
    params["beta"]["part"] = stats.fit_beta(per_key, default=BETA_DEFAULT["part"], min_keys=EB_MIN_KEYS)
    params["beta"]["laser"] = 1.0  # linear in sheets (ruling A): never fitted
    return params


def _setup_summary(values: Sequence[float]) -> Tuple[int, Optional[float], Optional[float], Optional[float]]:
    if not values:
        return 0, None, None, None
    return len(values), stats.median(values), stats.quantile(values, 0.1), stats.quantile(values, 0.9)


def _row_values(build: _KeyBuild, params: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    key = build.key
    own = build.own
    assert own is not None and own.m is not None
    kind = key.kind
    own_ops = frozenset(op for p in build.kept for op in p.op_ids)
    parent_mu = _mu_excluding(build.parent, own_ops, params) if build.parent is not None and _shrinks(kind) else None
    mu, sigma_pred = stats.posterior(
        own.m, own.s, own.n, parent_mu, kind_k(params, kind), kind_sigma0(params, kind), NU0
    )
    low, high = stats.band(mu, sigma_pred)
    n_setup, setup_median, setup_p10, setup_p90 = _setup_summary(own.setup_values)
    newest = sorted(build.kept, key=lambda p: p.actual_end, reverse=True)[:MAX_STORED_SAMPLES]
    return {
        "label": key.label,
        "unit": _unit(kind),
        "basis": _basis(kind),
        "work_center_id": key.work_center_id,
        "part_id": key.part_id,
        "operation_key": key.operation_key,
        "cnc_number": key.cnc_number,
        "cnc_file_key": key.cnc_file_key,
        "material": key.material,
        "thickness": key.thickness,
        "sheet_size": key.sheet_size,
        "n_jobs": own.n,
        "n_entries": sum(p.n_entries for p in build.kept),
        "n_setup_jobs": n_setup,
        "inconsistent": own.inconsistent,
        "log_center": own.m,
        "log_spread": own.s,
        "post_log_mean": mu,
        "pred_sigma": sigma_pred,
        "hours_per_unit": math.exp(mu),
        "band_low_per_unit": low,
        "band_high_per_unit": high,
        "units_median": own.units_median,
        "setup_hours_median": setup_median,
        "setup_p10": setup_p10,
        "setup_p90": setup_p90,
        "entry_hours_median": None,
        "entry_hours_p90": None,
        "confidence": stats.display_confidence(sigma_pred),
        "parent_key_text": build.parent.key.key_text if build.parent is not None else None,
        "samples": [p.as_json() for p in newest] + [totals_json(build.kept)],
        "first_sample_at": min(p.actual_end for p in build.kept),
        "last_sample_at": max(p.actual_end for p in build.kept),
        "computed_at": now,
        "learner_version": LEARNER_VERSION,
    }


def compute_standards(
    samples: Sequence[Sample],
    wc_entry_hours: Dict[int, List[float]],
    wc_entry_ops: Dict[int, Set[int]],
    wc_names: Dict[int, str],
    *,
    now: datetime,
) -> Tuple[Dict[Tuple[str, str], Dict[str, Any]], Dict[str, Any]]:
    """Pure: ``{(kind, key_text): row values}`` and the per-kind parameters."""
    builds: Dict[Tuple[str, str], _KeyBuild] = {}
    for sample in samples:
        for key in _keys_for_sample(sample):
            hours = sample.machine_hours if key.kind in LASER_KINDS else sample.person_hours
            if hours <= 0 or sample.units <= 0:
                continue
            build = builds.setdefault((key.kind, key.key_text), _KeyBuild(key=key))
            build.points.append(
                Point(
                    op_ids=sample.op_ids,
                    hours=hours,
                    units=sample.units,
                    setup=sample.setup_hours,
                    actual_end=sample.actual_end,
                    n_entries=sample.n_entries,
                )
            )
            build.wc_counts[sample.ctx.work_center_id] += 1

    # Parents are fixed by the key itself: a nest key (which carries its work center) hangs
    # under the sheet key at that work center, else that laser's machine key.
    for build in builds.values():
        key = build.key
        if key.parent_kind and key.parent_key_text:
            build.parent = builds.get((key.parent_kind, key.parent_key_text))
            if build.parent is None and key.parent_kind == "laser_sheet_wc" and key.work_center_id is not None:
                build.parent = builds.get(("laser_wc", f"wc={key.work_center_id}"))
        build.kept = trim_points(build.points)
        build.own = key_stats(build.kept)

    params = _estimate_kind_params(builds)
    rows: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for (kind, text), build in builds.items():
        if not build.kept:
            continue
        rows[(kind, text)] = _row_values(build, params, now)

    for wc_id, hours in wc_entry_hours.items():
        key = work_center_key(wc_id, wc_names.get(wc_id))
        entry_median, entry_p90 = entry_stats(hours)
        rows[(key.kind, key.key_text)] = {
            "label": key.label,
            "unit": "entry",
            "basis": "entry",
            "work_center_id": wc_id,
            "part_id": None,
            "operation_key": None,
            "cnc_number": None,
            "cnc_file_key": None,
            "material": None,
            "thickness": None,
            "sheet_size": None,
            "n_jobs": len(wc_entry_ops.get(wc_id, ())),
            "n_entries": len(hours),
            "n_setup_jobs": 0,
            "inconsistent": False,
            "log_center": None,
            "log_spread": None,
            "post_log_mean": None,
            "pred_sigma": None,
            "hours_per_unit": None,
            "band_low_per_unit": None,
            "band_high_per_unit": None,
            "units_median": None,
            "setup_hours_median": None,
            "setup_p10": None,
            "setup_p90": None,
            "entry_hours_median": entry_median,
            "entry_hours_p90": entry_p90,
            "confidence": 0.0,
            "parent_key_text": None,
            "samples": None,
            "first_sample_at": None,
            "last_sample_at": None,
            "computed_at": now,
            "learner_version": LEARNER_VERSION,
        }
    return rows, params


def learn_company(
    db: Session,
    company_id: int,
    *,
    now: Optional[datetime] = None,
    trigger: str,
    triggered_by: Optional[int] = None,
    lease_token: Optional[str] = None,
) -> LearnResult:
    """Rebuild the company's learned standards (writes and COMMITS).

    Holds the company's lease: pass ``lease_token`` when the caller already holds it (the
    sweep's lazy first learn, Run now); otherwise the ``learn`` lease is taken here and
    released at the end. A held lease returns ``LearnResult(busy=True)`` and writes nothing.
    """
    now = now or datetime.utcnow()
    own_token: Optional[str] = None
    if lease_token is None:
        db.commit()  # acquire_lease commits; never let it carry a caller's half-done work silently
        own_token = acquire_lease(db, company_id, "learn", now=now)
        if own_token is None:
            return LearnResult(busy=True)
    try:
        return _learn(db, company_id, now=now, trigger=trigger, triggered_by=triggered_by)
    except Exception:
        db.rollback()
        raise
    finally:
        if own_token is not None:
            release_lease(db, company_id, own_token)


class _PriorLookup:
    """What the PREVIOUS learn says about an entry's exact work (veto gate, leave-one-out).

    ``lower_band`` (entry -> band low edge per unit) feeds the backfill detector's relative signal
    (ruling B); ``nest_rate`` (entry -> its OWN nest's hours per sheet, laser nests only) weights a
    shared machine segment by expected machine time (ruling A). It reads the standards as they
    stood before this pass, so a job that slipped into the last learn cannot vouch for itself.
    One query; cached per (operation, work center).
    """

    def __init__(self, db: Session, company_id: int, rows: LearningRows):
        self.rows = rows
        self.prior = StandardsIndex.load_all(db, company_id)
        self.cache: Dict[Tuple[int, Optional[int]], Optional[ResolvedStandard]] = {}

    def _resolved(self, entry: Any) -> Optional[ResolvedStandard]:
        if not len(self.prior):
            return None
        op = self.rows.ops.get(entry.operation_id) if entry.operation_id is not None else None
        if op is None:
            return None
        wc_id = entry.work_center_id if entry.work_center_id is not None else op.work_center_id
        cache_key = (op.id, wc_id)
        if cache_key not in self.cache:
            wc = self.rows.work_centers.get(wc_id) if wc_id is not None else None
            ctx = context_from_row(
                op, wc_id, wc.name if wc else None, self.rows.sibling_numbers.get(op.work_order_id, ())
            )
            self.cache[cache_key] = self.prior.resolve(ctx, purpose="veto")
        return self.cache[cache_key]

    def lower_band(self, entry: Any) -> Optional[float]:
        resolved = self._resolved(entry)
        return resolved.band_low_per_unit if resolved is not None else None

    def nest_rate(self, entry: Any) -> Optional[float]:
        resolved = self._resolved(entry)
        if resolved is None or resolved.key_kind not in NEST_KINDS:
            return None
        return resolved.hours_per_unit


def _learn(db: Session, company_id: int, *, now: datetime, trigger: str, triggered_by: Optional[int]) -> LearnResult:
    settings = get_settings(db, company_id)
    rows = load_learning_rows(db, company_id, now=now)
    calendar = load_production_calendar(db, company_id)
    single = single_job_work_center_ids(db, company_id, settings)
    prior = _PriorLookup(db, company_id, rows)
    build = build_samples(
        rows,
        single_job_wc_ids=single,
        calendar=calendar,
        break_windows=list(settings.learning_break_windows or ()),
        lower_band_per_unit=prior.lower_band,
        rate_per_unit=prior.nest_rate,
    )
    wc_names = {wc_id: wc.name for wc_id, wc in rows.work_centers.items()}
    values, params = compute_standards(build.samples, build.wc_entry_hours, build.wc_entry_ops, wc_names, now=now)

    existing = {
        (row.key_kind, row.key_text): row
        for row in db.query(LaborTimeStandard).filter(LaborTimeStandard.company_id == company_id).all()
    }
    for key, row_values in values.items():
        row = existing.pop(key, None)
        if row is None:
            row = LaborTimeStandard(company_id=company_id, key_kind=key[0], key_text=key[1])
            db.add(row)
        for name, value in row_values.items():
            setattr(row, name, value)
    for stale in existing.values():
        db.delete(stale)  # derived data: stale keys are physically removed (not a business record)
    db.flush()

    keys_by_kind: Dict[str, int] = defaultdict(int)
    for kind, _ in values:
        keys_by_kind[kind] += 1
    result = LearnResult(
        keys=len(values),
        samples=len(build.samples),
        operations_considered=build.operations_considered,
        entries_considered=build.entries_considered,
        rejected_by_reason=dict(sorted(build.rejected_by_reason.items())),
        keys_by_kind=dict(sorted(keys_by_kind.items())),
        window_days=LEARNING_WINDOW_DAYS,
        kind_params=params,
    )
    record_learn(db, company_id, now=now, summary=result.as_summary(), kind_params=params)

    audit = LaborAiAudit(db, company_id, trigger=trigger, triggered_by=triggered_by)
    try:
        with db.begin_nested():
            audit.log(
                action=LEARN_AUDIT_ACTION,
                resource_type="system",
                resource_identifier="labor_time_standards",
                description=f"Labor AI learned {result.keys} time standards from {result.samples} completed jobs",
                extra_data={
                    "keys": result.keys,
                    "samples": result.samples,
                    "rejected_by_reason": result.rejected_by_reason,
                    "window_days": result.window_days,
                },
            )
    except Exception:  # best-effort: the learned cache is derived data
        logger.warning("Labor AI learn audit row for company %s could not be written", company_id, exc_info=True)
    db.commit()
    return result


# ---------------------------------------------------------------------------------------------
# Read side
# ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class StandardRow:
    """A detached copy of one ``labor_time_standards`` row (safe across commits)."""

    kind: str
    key_text: str
    label: str
    unit: str
    basis: str
    work_center_id: Optional[int]
    part_id: Optional[int]
    cnc_number: Optional[str]
    n_jobs: int
    n_entries: int
    n_setup_jobs: int
    inconsistent: bool
    log_center: Optional[float]
    log_spread: Optional[float]
    post_log_mean: Optional[float]
    pred_sigma: Optional[float]
    units_median: Optional[float]
    setup_hours_median: Optional[float]
    setup_p10: Optional[float]
    setup_p90: Optional[float]
    entry_hours_median: Optional[float]
    entry_hours_p90: Optional[float]
    confidence: float
    parent_key_text: Optional[str]
    samples: Tuple[Dict[str, Any], ...]
    last_sample_at: Optional[datetime]

    @classmethod
    def from_model(cls, row: LaborTimeStandard) -> "StandardRow":
        return cls(
            kind=row.key_kind,
            key_text=row.key_text,
            label=row.label,
            unit=row.unit,
            basis=row.basis,
            work_center_id=row.work_center_id,
            part_id=row.part_id,
            cnc_number=row.cnc_number,
            n_jobs=int(row.n_jobs or 0),
            n_entries=int(row.n_entries or 0),
            n_setup_jobs=int(row.n_setup_jobs or 0),
            inconsistent=bool(row.inconsistent),
            log_center=row.log_center,
            log_spread=row.log_spread,
            post_log_mean=row.post_log_mean,
            pred_sigma=row.pred_sigma,
            units_median=row.units_median,
            setup_hours_median=row.setup_hours_median,
            setup_p10=row.setup_p10,
            setup_p90=row.setup_p90,
            entry_hours_median=row.entry_hours_median,
            entry_hours_p90=row.entry_hours_p90,
            confidence=float(row.confidence or 0.0),
            parent_key_text=row.parent_key_text,
            samples=tuple(row.samples or ()),
            last_sample_at=row.last_sample_at,
        )

    def points(self) -> List[Point]:
        return [p for p in (point_from_json(raw) for raw in self.samples if isinstance(raw, dict)) if p is not None]

    def contains_op(self, op_id: Optional[int]) -> bool:
        return op_id is not None and any(op_id in p.op_ids for p in self.points())

    def contains_any(self, excluded: FrozenSet[int]) -> bool:
        return any(p.touches(excluded) for p in self.points())


class StandardsIndex:
    """The learned standards a set of contexts can resolve to, plus the last learn's kind parameters."""

    def __init__(self, rows: Iterable[StandardRow], params: Optional[Dict[str, Any]] = None):
        self.rows: Dict[Tuple[str, str], StandardRow] = {(r.kind, r.key_text): r for r in rows}
        self.params: Dict[str, Any] = params or {}

    def __len__(self) -> int:
        return len(self.rows)

    # -- loading ---------------------------------------------------------------------------
    @classmethod
    def _from_result(cls, result: Iterable[Tuple[LaborTimeStandard, Optional[Dict[str, Any]]]]) -> "StandardsIndex":
        rows: List[StandardRow] = []
        params: Optional[Dict[str, Any]] = None
        for model, kind_params in result:
            rows.append(StandardRow.from_model(model))
            if params is None and kind_params:
                params = dict(kind_params)
        return cls(rows, params)

    @classmethod
    def _query(cls, db: Session, company_id: int):
        return (
            db.query(LaborTimeStandard, LaborAiState.learn_kind_params)
            .outerjoin(LaborAiState, LaborAiState.company_id == LaborTimeStandard.company_id)
            .filter(LaborTimeStandard.company_id == company_id)
        )

    @classmethod
    def for_contexts(cls, db: Session, company_id: int, contexts: Iterable[OperationContext]) -> "StandardsIndex":
        """One query: the contexts' candidate keys, their work-center rows, and two levels of stored parents."""
        candidates: Set[str] = set()
        for ctx in contexts:
            candidates.update(key.key_text for key in operation_keys(ctx))
            if ctx.work_center_id is not None:
                candidates.add(work_center_key(ctx.work_center_id, None).key_text)
        if not candidates:
            return cls([], None)
        index = cls([], None)
        ordered = sorted(candidates)
        for i in range(0, len(ordered), CHUNK):
            chunk = ordered[i : i + CHUNK]
            level1 = select(LaborTimeStandard.parent_key_text).where(
                LaborTimeStandard.company_id == company_id, LaborTimeStandard.key_text.in_(chunk)
            )
            level2 = select(LaborTimeStandard.parent_key_text).where(
                LaborTimeStandard.company_id == company_id, LaborTimeStandard.key_text.in_(level1)
            )
            part = cls._from_result(
                cls._query(db, company_id)
                .filter(
                    or_(
                        LaborTimeStandard.key_text.in_(chunk),
                        LaborTimeStandard.key_text.in_(level1),
                        LaborTimeStandard.key_text.in_(level2),
                    )
                )
                .all()
            )
            index.rows.update(part.rows)
            index.params = index.params or part.params
        return index

    @classmethod
    def load_all(cls, db: Session, company_id: int) -> "StandardsIndex":
        """Every standard of the company (nightly fill only)."""
        return cls._from_result(cls._query(db, company_id).all())

    def get(self, kind: str, key_text: Optional[str]) -> Optional[StandardRow]:
        if key_text is None:
            return None
        return self.rows.get((kind, key_text))

    def parent_of(self, row: StandardRow) -> Optional[StandardRow]:
        parent_kind = PARENT_KIND.get(row.kind)
        return self.get(parent_kind, row.parent_key_text) if parent_kind else None

    # -- leave-one-out ---------------------------------------------------------------------
    def _stored_parent_mu(self, row: StandardRow) -> Optional[float]:
        """The parent centre the stored posterior shrank toward (None when it had none)."""
        if not _shrinks(row.kind):
            return None
        if row.parent_key_text is None or row.post_log_mean is None or row.log_center is None or row.n_jobs < 1:
            return None
        k = kind_k(self.params, row.kind)
        if abs(row.post_log_mean - row.log_center) < 1e-12:
            return None
        return ((row.n_jobs + k) * row.post_log_mean - row.n_jobs * row.log_center) / k

    def mu_excluding(self, row: StandardRow, excluded: FrozenSet[int]) -> Optional[float]:
        """The row's posterior centre without the samples touching ``excluded`` (stored samples)."""
        points = row.points()
        touched = any(p.touches(excluded) for p in points)
        parent = self.parent_of(row) if _shrinks(row.kind) else None
        if not touched:
            if parent is not None and parent.contains_any(excluded):
                own = key_stats(points) if points else None
                if own is None or own.m is None:
                    return self.mu_excluding(parent, excluded)
                parent_mu = self.mu_excluding(parent, excluded | _ops_of(points))
                mu, _ = stats.posterior(
                    own.m,
                    own.s,
                    own.n,
                    parent_mu,
                    kind_k(self.params, row.kind),
                    kind_sigma0(self.params, row.kind),
                    NU0,
                )
                return mu
            return row.post_log_mean
        kept = [p for p in points if not p.touches(excluded)]
        if not kept:
            return self.mu_excluding(parent, excluded) if parent is not None else None
        own = key_stats(kept)
        assert own.m is not None
        if parent is not None:
            parent_mu: Optional[float] = self.mu_excluding(parent, excluded | _ops_of(kept))
        else:
            parent_mu = self._stored_parent_mu(row)
        mu, _ = stats.posterior(
            own.m, own.s, own.n, parent_mu, kind_k(self.params, row.kind), kind_sigma0(self.params, row.kind), NU0
        )
        return mu

    def resolved(self, row: StandardRow, *, hops: int, exclude_op_id: Optional[int] = None) -> ResolvedStandard:
        """The row as a gate sees it; recomputed without ``exclude_op_id`` when it is one of its samples."""
        kind = row.kind
        k = kind_k(self.params, kind)
        sigma0 = kind_sigma0(self.params, kind)
        beta = kind_beta(self.params, kind) if kind != "work_center" else 1.0
        base = dict(
            key_kind=kind,
            key_text=row.key_text,
            label=row.label,
            unit=row.unit,
            basis=row.basis,
            parent_key_text=row.parent_key_text,
            shrinkage_k=k,
            sigma0=sigma0,
            beta=beta,
            samples=row.samples,
            hops=hops,
            work_center_id=row.work_center_id,
            part_id=row.part_id,
            cnc_number=row.cnc_number,
            last_sample_at=row.last_sample_at,
            entry_hours_median=row.entry_hours_median,
            entry_hours_p90=row.entry_hours_p90,
        )
        if kind == "work_center":
            return ResolvedStandard(n_jobs=row.n_jobs, n_entries=row.n_entries, **base)  # type: ignore[arg-type]
        excluded_ops = frozenset({exclude_op_id}) if exclude_op_id is not None else frozenset()
        base.update(zip(("hours_total", "units_total", "totals_jobs"), _totals_excluding(row.samples, excluded_ops)))
        # A nest key is never shrunk toward its sheet-size parent (its centre is its own history).
        parent = self.parent_of(row) if _shrinks(kind) else None
        loo = exclude_op_id is not None and (
            row.contains_op(exclude_op_id) or (parent is not None and parent.contains_any(frozenset({exclude_op_id})))
        )
        if not loo:
            parent_mu = (
                self.mu_excluding(parent, _ops_of(row.points())) if parent is not None else self._stored_parent_mu(row)
            )
            return ResolvedStandard(
                n_jobs=row.n_jobs,
                n_entries=row.n_entries,
                n_setup_jobs=row.n_setup_jobs,
                inconsistent=row.inconsistent,
                log_center=row.log_center,
                log_spread=row.log_spread,
                post_log_mean=row.post_log_mean,
                pred_sigma=row.pred_sigma,
                hours_per_unit=math.exp(row.post_log_mean) if row.post_log_mean is not None else None,
                band_low_per_unit=(
                    stats.band(row.post_log_mean, row.pred_sigma)[0]
                    if row.post_log_mean is not None and row.pred_sigma is not None
                    else None
                ),
                band_high_per_unit=(
                    stats.band(row.post_log_mean, row.pred_sigma)[1]
                    if row.post_log_mean is not None and row.pred_sigma is not None
                    else None
                ),
                units_median=row.units_median,
                setup_hours_median=row.setup_hours_median,
                setup_p10=row.setup_p10,
                setup_p90=row.setup_p90,
                confidence=row.confidence,
                parent_mu=parent_mu,
                **base,  # type: ignore[arg-type]
            )
        excluded = frozenset({exclude_op_id}) if exclude_op_id is not None else frozenset()
        kept = [p for p in row.points() if not p.touches(excluded)]
        own = key_stats(kept)
        if parent is not None:
            parent_mu = self.mu_excluding(parent, excluded | _ops_of(kept))
        else:
            parent_mu = self._stored_parent_mu(row)
        return _resolved_from_points(kept, own, parent_mu, base, exclude_op_id)

    # -- resolution ------------------------------------------------------------------------
    def _passes(self, resolved: ResolvedStandard, purpose: str) -> bool:
        n = resolved.n_jobs
        kind = resolved.key_kind
        if purpose == "veto":
            return n >= 1
        if purpose == "duration":
            return n >= 2
        if purpose == "approve":
            return resolved.hops <= 1 and n >= 3 and not resolved.inconsistent
        if purpose == "fill":
            if resolved.inconsistent and n < 4:
                return False
            if kind in EXACT_KINDS:
                if n >= 2:
                    return True
                parent = self.get(PARENT_KIND[kind], resolved.parent_key_text)
                return n >= 1 and parent is not None and parent.n_jobs >= 3
            if kind == "laser_sheet_wc":
                return n >= 3
            if kind == "laser_wc":
                return n >= 5
            if kind == "part_op":
                return n >= 2
            return False
        raise ValueError(f"unknown purpose {purpose!r}")

    @staticmethod
    def _laser_kind_allowed(kind: str, purpose: str) -> bool:
        """Which keys a LASER context may use (owner ruling A, 2026-12-07).

        Judging (approve / veto / duration) uses the nest's OWN key only: another nest on the
        same sheet size is no evidence about this one, so a never-run nest gets no veto and no
        learned band -- it falls to the rules. A fill may borrow the sheet-size row at the same
        laser (labelled as such), never the whole-laser row.
        """
        if purpose in JUDGING_PURPOSES:
            return kind in NEST_KINDS
        return kind != "laser_wc"

    def chain(self, ctx: OperationContext, *, exclude_op_id: Optional[int] = None) -> List[ResolvedStandard]:
        """Every stored key of the context's chain, exact first, as gates see them."""
        result = []
        for key in operation_keys(ctx):
            row = self.get(key.kind, key.key_text)
            if row is not None:
                result.append(self.resolved(row, hops=CANONICAL_HOPS[key.kind], exclude_op_id=exclude_op_id))
        return result

    def resolve(
        self, ctx: OperationContext, *, purpose: str, exclude_op_id: Optional[int] = None
    ) -> Optional[ResolvedStandard]:
        """The first key in the chain passing the gate for ``purpose`` (spec section 2.7), or None."""
        if purpose not in PURPOSES:
            raise ValueError(f"unknown purpose {purpose!r}")
        if exclude_op_id is None:
            exclude_op_id = ctx.operation_id if purpose in JUDGING_PURPOSES else None
        for resolved in self.chain(ctx, exclude_op_id=exclude_op_id):
            if ctx.is_laser and not self._laser_kind_allowed(resolved.key_kind, purpose):
                continue
            if self._passes(resolved, purpose):
                return resolved
        if purpose == "duration" and ctx.is_laser:
            return None  # a never-run nest has no learned duration: rules only
        if purpose == "duration" and ctx.work_center_id is not None:
            row = self.get("work_center", work_center_key(ctx.work_center_id, None).key_text)
            if row is not None and row.n_entries >= WORK_CENTER_P90_MIN_ENTRIES and row.entry_hours_p90 is not None:
                return self.resolved(row, hops=0)
        return None


def _ops_of(points: Iterable[Point]) -> FrozenSet[int]:
    return frozenset(op for p in points for op in p.op_ids)


def _totals_excluding(samples: Any, excluded: FrozenSet[int]) -> Tuple[Optional[float], Optional[float], Optional[int]]:
    """The pooled totals less the stored samples touching ``excluded`` (leave-one-out)."""
    hours, units, jobs = totals_from_samples(samples)
    if hours is None or units is None or jobs is None or not excluded:
        return hours, units, jobs
    for point in (point_from_json(raw) for raw in (samples or ()) if isinstance(raw, dict)):
        if point is not None and point.touches(excluded):
            hours, units, jobs = hours - point.hours, units - point.units, jobs - 1
    if jobs <= 0:
        return None, None, 0
    return max(hours, 0.0), max(units, 0.0), jobs


def _resolved_from_points(
    kept: Sequence[Point],
    own: KeyStats,
    parent_mu: Optional[float],
    base: Dict[str, Any],
    exclude_op_id: Optional[int],
) -> ResolvedStandard:
    if not kept or own.m is None:
        return ResolvedStandard(n_jobs=0, loo_op_id=exclude_op_id, **base)
    mu, sigma_pred = stats.posterior(own.m, own.s, own.n, parent_mu, base["shrinkage_k"], base["sigma0"], NU0)
    low, high = stats.band(mu, sigma_pred)
    n_setup, setup_median, setup_p10, setup_p90 = _setup_summary(own.setup_values)
    return ResolvedStandard(
        n_jobs=own.n,
        n_entries=sum(p.n_entries for p in kept),
        n_setup_jobs=n_setup,
        inconsistent=own.inconsistent,
        log_center=own.m,
        log_spread=own.s,
        post_log_mean=mu,
        pred_sigma=sigma_pred,
        hours_per_unit=math.exp(mu),
        band_low_per_unit=low,
        band_high_per_unit=high,
        units_median=own.units_median,
        setup_hours_median=setup_median,
        setup_p10=setup_p10,
        setup_p90=setup_p90,
        confidence=stats.display_confidence(sigma_pred),
        parent_mu=parent_mu,
        loo_op_id=exclude_op_id,
        **{k: v for k, v in base.items() if k != "samples"},
        samples=tuple(p.as_json() for p in kept),
    )


def _loo_resolved(resolved: ResolvedStandard, exclude_op_id: int) -> ResolvedStandard:
    points = [p for p in (point_from_json(raw) for raw in resolved.samples) if p is not None]
    kept = [p for p in points if exclude_op_id not in p.op_ids]
    base = {
        "key_kind": resolved.key_kind,
        "key_text": resolved.key_text,
        "label": resolved.label,
        "unit": resolved.unit,
        "basis": resolved.basis,
        "parent_key_text": resolved.parent_key_text,
        "shrinkage_k": (
            resolved.shrinkage_k if resolved.shrinkage_k is not None else K_DEFAULT.get(resolved.key_kind, 1)
        ),
        "sigma0": resolved.sigma0 if resolved.sigma0 is not None else SIGMA0_DEFAULT,
        "beta": resolved.beta,
        "samples": resolved.samples,
        "hops": resolved.hops,
        "work_center_id": resolved.work_center_id,
        "part_id": resolved.part_id,
        "cnc_number": resolved.cnc_number,
        "last_sample_at": resolved.last_sample_at,
        "entry_hours_median": resolved.entry_hours_median,
        "entry_hours_p90": resolved.entry_hours_p90,
    }
    left_out = [p for p in points if exclude_op_id in p.op_ids]
    if resolved.hours_total is not None and resolved.units_total is not None and resolved.totals_jobs is not None:
        jobs = resolved.totals_jobs - len(left_out)
        base["hours_total"] = max(resolved.hours_total - sum(p.hours for p in left_out), 0.0) if jobs > 0 else None
        base["units_total"] = max(resolved.units_total - sum(p.units for p in left_out), 0.0) if jobs > 0 else None
        base["totals_jobs"] = max(jobs, 0)
    return _resolved_from_points(kept, key_stats(kept), resolved.parent_mu, base, exclude_op_id)


def expected_hours(
    resolved: Optional[ResolvedStandard],
    units: Optional[float],
    *,
    include_setup: bool,
    exclude_op_id: Optional[int] = None,
) -> Optional[float]:
    """Hours for ``units`` from a resolved standard (size-scaled), plus setup when asked and learned.

    Laser kinds are linear (owner ruling A, 2026-12-07): ``exp(mu) * u`` -- the per-sheet
    rate times the sheets. Part kinds: ``exp(mu) * u_med * (u / u_med) ** beta``, held within
    [0.25, 4] x the linear estimate ``exp(mu) * u``. Setup is added only when ``n_setup_jobs >= 2``. None for a work-center
    (entry-length) row, a missing standard or a non-positive unit count.
    """
    if resolved is None or resolved.key_kind == "work_center" or units is None:
        return None
    try:
        units = float(units)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(units) or units <= 0:
        return None
    if exclude_op_id is not None and resolved.loo_op_id != exclude_op_id:
        if any(p is not None and exclude_op_id in p.op_ids for p in (point_from_json(raw) for raw in resolved.samples)):
            resolved = _loo_resolved(resolved, exclude_op_id)
    if resolved.post_log_mean is None or resolved.n_jobs < 1:
        return None
    rate = math.exp(resolved.post_log_mean)
    linear = rate * units
    if resolved.key_kind in LASER_KINDS or resolved.beta == 1.0:
        hours = linear  # laser (ruling A): per-sheet rate x sheets, exactly linear
    else:
        u_med = resolved.units_median if resolved.units_median and resolved.units_median > 0 else units
        scaled = rate * u_med * (units / u_med) ** resolved.beta
        hours = min(max(scaled, SIZE_SCALE_MIN * linear), SIZE_SCALE_MAX * linear)
    if include_setup and resolved.n_setup_jobs >= 2 and resolved.setup_hours_median:
        hours += resolved.setup_hours_median
    return hours
