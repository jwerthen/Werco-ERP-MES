"""Backfill detection on read, for callers outside the Labor AI learner and assessment.

Owner ruling B (2026-12-07): an entry recorded AFTER the work (someone forgot to run the ERP
and taps the sheets in at the end -- "4 sheets in 0 min") is found automatically, is never a
person's job to mark, and never feeds an average. The ONE rule is
:func:`app.services.labor_samples.backfill_signal`; this module only loads what it reads:

* :func:`detect_backfill_entries` -- the Labor Review badge (``backfill_detected``);
* :func:`backfilled_operation_ids` -- the operations the cycle-time learner and the delivery
  prediction leave out of their actual / estimate ratios.

Both are PURE reads (tenant-scoped, nothing written, nothing persisted; ``TimeEntry.source``
is never read for this or rewritten). They apply the laser and quick-chain signals only: the
relative signal ("far below the learned band") needs the learned standards and is applied by
the learner and the assessment, which hold them.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Collection, Dict, Iterable, List, Optional, Sequence, Set

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.laser_nest import LaserNest
from app.models.time_entry import TimeEntry
from app.services.labor_samples import BACKFILL_CHAIN_GAP, BACKFILL_QUICK_MINUTES, CHUNK, backfill_signals

# A quick chain is one person's quick entries with clock-ins within BACKFILL_CHAIN_GAP of each
# other; the neighbours read around the judged entries must reach far enough to see one.
NEIGHBOUR_WINDOW = timedelta(days=1)


def laser_operation_ids(db: Session, company_id: int, operation_ids: Iterable[Optional[int]]) -> Set[int]:
    """The operations among ``operation_ids`` with a live laser nest (tenant-scoped)."""
    ids = sorted({op_id for op_id in operation_ids if op_id is not None})
    result: Set[int] = set()
    for i in range(0, len(ids), CHUNK):
        chunk = ids[i : i + CHUNK]
        rows = (
            tenant_query(db, LaserNest, company_id)
            .with_entities(LaserNest.work_order_operation_id)
            .filter(LaserNest.is_deleted.is_(False), LaserNest.work_order_operation_id.in_(chunk))
            .all()
        )
        result.update(row[0] for row in rows if row[0] is not None)
    return result


def _quick_candidates(query):
    """Closed entries short enough to be quick and that booked pieces (a superset of every
    entry :func:`labor_samples.backfill_signal` can flag on the laser or chain signal)."""
    return query.filter(
        TimeEntry.clock_out.isnot(None),
        or_(TimeEntry.duration_hours.is_(None), TimeEntry.duration_hours <= BACKFILL_QUICK_MINUTES / 60.0),
        (func.coalesce(TimeEntry.quantity_produced, 0) + func.coalesce(TimeEntry.quantity_scrapped, 0)) > 0,
    )


def _signals(db: Session, company_id: int, rows: Sequence[Any], judged: Optional[Collection[int]]) -> Dict[int, str]:
    laser = laser_operation_ids(db, company_id, (row.operation_id for row in rows))
    return backfill_signals(rows, laser_op_ids=laser, judged_ids=judged)


def detect_backfill_entries(db: Session, company_id: int, entries: Sequence[TimeEntry]) -> Dict[int, str]:
    """``entry id -> signal`` for the backfilled entries among ``entries`` (Labor Review badge).

    Reads each person's quick entries within a day of the judged ones, so a quick chain that
    spans the page boundary is still seen. One query for the neighbours, one for the nests.
    """
    judged = [e for e in entries if e.company_id == company_id and e.clock_out is not None]
    if not judged:
        return {}
    users = sorted({e.user_id for e in judged})
    lo = min(e.clock_in for e in judged) - NEIGHBOUR_WINDOW
    hi = max(e.clock_in for e in judged) + NEIGHBOUR_WINDOW
    neighbours: List[Any] = []
    for i in range(0, len(users), CHUNK):
        neighbours.extend(
            _quick_candidates(tenant_query(db, TimeEntry, company_id))
            .filter(TimeEntry.user_id.in_(users[i : i + CHUNK]), TimeEntry.clock_in >= lo, TimeEntry.clock_in <= hi)
            .all()
        )
    seen = {row.id for row in neighbours}
    rows = neighbours + [e for e in judged if e.id not in seen]
    return _signals(db, company_id, rows, {e.id for e in judged})


def backfilled_operation_ids(db: Session, company_id: int, *, since: datetime) -> Set[int]:
    """Operations holding a backfilled entry clocked in since ``since`` (tenant-scoped).

    The cycle-time learner and the delivery prediction drop these from their actual / estimate
    ratios: the sheets were booked but the time was not recorded, so the ratio reads as
    impossibly fast. The window is widened by the chain gap so a chain that started just
    before ``since`` is still whole.
    """
    rows = (
        _quick_candidates(tenant_query(db, TimeEntry, company_id))
        .filter(TimeEntry.clock_in >= since - BACKFILL_CHAIN_GAP, TimeEntry.operation_id.isnot(None))
        .all()
    )
    if not rows:
        return set()
    flagged = _signals(db, company_id, rows, None)
    by_id = {row.id: row for row in rows}
    return {by_id[entry_id].operation_id for entry_id in flagged if by_id[entry_id].operation_id is not None}
