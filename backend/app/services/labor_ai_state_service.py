"""Labor AI bookkeeping (``labor_ai_state``) and the per-company lease.

The sweep, the nightly learn, Admin Run now and the sweep's lazy first learn all hold the
company's lease, so two of them never run at once for one company: a held lease makes the
cron skip that company (logged) and Run now answer 409 ``LABOR_AI_BUSY_DETAIL``. The state
row is bookkeeping, not a business record, and is never audited.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy import insert, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.labor_ai import LaborAiState

logger = logging.getLogger(__name__)

LABOR_AI_BUSY_DETAIL = "Labor AI is already running for this company. Try again in a few minutes."
DEFAULT_LEASE_TTL = timedelta(minutes=20)
# The background sweep is "not running" when it has not finished a pass within this long.
SWEEP_STALE_AFTER = timedelta(hours=1)
LEASE_HOLDERS = ("sweep", "learn", "run_now")


def ensure_state_row(db: Session, company_id: int, now: Optional[datetime] = None) -> None:
    """Create the company's state row if it is missing (``INSERT ... ON CONFLICT DO NOTHING``). No commit."""
    values = {"company_id": company_id, "updated_at": now or datetime.utcnow()}
    table = LaborAiState.__table__
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        db.execute(pg_insert(table).values(**values).on_conflict_do_nothing(index_elements=["company_id"]))
        return
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        db.execute(sqlite_insert(table).values(**values).on_conflict_do_nothing(index_elements=["company_id"]))
        return
    try:
        with db.begin_nested():
            db.execute(insert(table).values(**values))
    except IntegrityError:
        pass


def get_state(db: Session, company_id: int) -> Optional[LaborAiState]:
    """The company's state row, or None (pure read; never creates it)."""
    return db.query(LaborAiState).filter(LaborAiState.company_id == company_id).first()


def acquire_lease(
    db: Session,
    company_id: int,
    holder: str,
    ttl: timedelta = DEFAULT_LEASE_TTL,
    *,
    now: Optional[datetime] = None,
) -> Optional[str]:
    """Take the company's lease in its own short transaction (commits). The token, or None when held.

    ``UPDATE labor_ai_state SET lease_until = now + ttl, lease_token, lease_holder WHERE
    company_id = :cid AND (lease_until IS NULL OR lease_until < now)``: exactly one caller wins.
    Call it on a session with no pending work -- it commits.
    """
    if holder not in LEASE_HOLDERS:
        raise ValueError(f"unknown lease holder {holder!r}")
    now = now or datetime.utcnow()
    token = str(uuid.uuid4())
    ensure_state_row(db, company_id, now)
    result = db.execute(
        update(LaborAiState)
        .where(
            LaborAiState.company_id == company_id,
            (LaborAiState.lease_until.is_(None)) | (LaborAiState.lease_until < now),
        )
        .values(lease_until=now + ttl, lease_token=token, lease_holder=holder, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    if (result.rowcount or 0) == 1:
        return token
    logger.info("Labor AI lease for company %s is held; %s skipped", company_id, holder)
    return None


def release_lease(db: Session, company_id: int, token: Optional[str]) -> None:
    """Clear the lease where the token still matches (another holder's lease is never cleared). Commits."""
    if not token:
        return
    db.execute(
        update(LaborAiState)
        .where(LaborAiState.company_id == company_id, LaborAiState.lease_token == token)
        .values(lease_until=None, lease_token=None, lease_holder=None)
        .execution_options(synchronize_session=False)
    )
    db.commit()


def renew_lease(
    db: Session,
    company_id: int,
    token: Optional[str],
    ttl: timedelta = DEFAULT_LEASE_TTL,
    *,
    now: Optional[datetime] = None,
) -> bool:
    """Extend the lease ``token`` holds to ``now + ttl`` (wall clock by default). Commits. False when lost.

    ``UPDATE ... WHERE company_id = :cid AND lease_token = :token``: a pass that outlived its TTL
    and lost the lease to another holder matches no row and must stop writing. Long passes
    (Run now's learn + fill + sweep, the nightly learn + fill, the sweep's lazy first learn and
    its action loops) renew between phases. Call it on a session with no pending work.
    """
    if not token:
        return False
    now = now or datetime.utcnow()
    result = db.execute(
        update(LaborAiState)
        .where(LaborAiState.company_id == company_id, LaborAiState.lease_token == token)
        .values(lease_until=now + ttl)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    if (result.rowcount or 0) == 1:
        return True
    logger.warning("Labor AI lease for company %s was lost; the pass stops", company_id)
    return False


def record_learn(
    db: Session,
    company_id: int,
    *,
    now: datetime,
    summary: Dict[str, Any],
    kind_params: Dict[str, Any],
) -> None:
    """Write ``last_learned_at`` / ``last_learn_summary`` / ``learn_kind_params``. No commit."""
    ensure_state_row(db, company_id, now)
    db.execute(
        update(LaborAiState)
        .where(LaborAiState.company_id == company_id)
        .values(last_learned_at=now, last_learn_summary=summary, learn_kind_params=kind_params, updated_at=now)
        .execution_options(synchronize_session=False)
    )


def record_sweep(db: Session, company_id: int, *, now: datetime, summary: Dict[str, Any]) -> None:
    """Write ``last_sweep_at`` / ``last_sweep_summary``. No commit."""
    ensure_state_row(db, company_id, now)
    db.execute(
        update(LaborAiState)
        .where(LaborAiState.company_id == company_id)
        .values(last_sweep_at=now, last_sweep_summary=summary, updated_at=now)
        .execution_options(synchronize_session=False)
    )


def alerted_entries(db: Session, company_id: int) -> Dict[str, str]:
    """The open clocks already announced in a supervisor digest (``{"<entry id>": "<UTC ISO>"}``). Pure read."""
    row = db.query(LaborAiState.alerted_entries).filter(LaborAiState.company_id == company_id).first()
    value = row[0] if row is not None else None
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


def record_alerted_entries(db: Session, company_id: int, entries: Dict[str, str], *, now: datetime) -> None:
    """Replace the announced-open-clock map (a Core ``UPDATE`` of that column only). No commit."""
    ensure_state_row(db, company_id, now)
    db.execute(
        update(LaborAiState)
        .where(LaborAiState.company_id == company_id)
        .values(alerted_entries=dict(entries) or None)
        .execution_options(synchronize_session=False)
    )


def sweep_is_stale(state: Optional[LaborAiState], now: Optional[datetime] = None) -> bool:
    """True when the sweep never ran or last ran more than an hour ago."""
    if state is None or state.last_sweep_at is None:
        return True
    return (now or datetime.utcnow()) - state.last_sweep_at > SWEEP_STALE_AFTER


def kind_params(db: Session, company_id: int) -> Dict[str, Any]:
    """The last learn's per-kind parameters (``{}`` before the first learn)."""
    state = get_state(db, company_id)
    return dict(state.learn_kind_params or {}) if state is not None else {}
