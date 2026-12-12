"""MRP run: the retired-component skip report (mrp_runs.total_skipped_lines, mrp_runs.skipped_lines)

Revision ID: 148_mrp_run_skipped_lines
Revises: 147_bom_label_normalized_unique
Create Date: 2026-12-12

Context
-------
Unit change log PR 14: an MRP run no longer plans demand for a BOM component whose part is
deleted, inactive (``is_active`` false or NULL) or not a part of the run's company, and it records
every line it skipped so a planner can see why (``services/mrp_service.py``). The cron run has no
HTTP response, so the report is persisted on the run itself. Two columns on the EXISTING
``mrp_runs`` table, each guarded on its own (``088`` style):

  - ``total_skipped_lines`` Integer NOT NULL, server default ``'0'`` -- the exact number of
    skipped (work order, BOM line) pairs in the run. Every pre-148 run reads 0.
  - ``skipped_lines``       JSON NULL -- the first 200 entries of that report (``run_mrp`` caps
    it; the count above stays exact). NULL on every pre-148 run: "not recorded", as opposed to
    the empty list a post-148 run with nothing skipped stores.

The server default is a plain string, spelled exactly as on the model (``130`` precedent), so the
fresh-bootstrap round trip renders the identical ``DEFAULT '0'``.

Shape / compliance
------------------
- No new table: ``mrp_runs`` has had RLS since ``059`` and no Supabase role is named here.
- No backfill, no data read or written: an MRP run is a computed recommendation, not an audit
  record; ``audit_log`` is untouched.
- Model lock-step: ``MRPRun`` declares the identical two columns.

Idempotent and reversible
-------------------------
- Each column is added only when missing, so over a ``create_all``-bootstrapped schema (or on a
  re-run) the upgrade emits nothing. ``--sql`` (offline) renders the canonical statements.
- Downgrade drops each column only when present. It is lossy only for the skip report of runs
  made after the upgrade; for a CODE rollback prefer ``alembic stamp 147_bom_label_normalized_unique``
  (pre-148 code ignores both columns, and a re-upgrade is then a guarded no-op).

Locking / operations note
-------------------------
Both adds are metadata-only on PostgreSQL 11+ (a constant default, a NULL column) but take ACCESS
EXCLUSIVE on ``mrp_runs`` until the migration commits; the table is small. ``SET LOCAL
lock_timeout = '5s'`` bounds lock acquisition only and is reset afterwards (precedent ``114``-
``147``). SQLite uses its native ``ALTER TABLE ADD / DROP COLUMN`` (``recreate="never"``): no
table rebuild. Apply BEFORE (or with) the release that ships it: new code writes both columns.

Revision id ``148_mrp_run_skipped_lines`` is 25 chars (<= 32, ``alembic_version.version_num``).
"""

from typing import List

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "148_mrp_run_skipped_lines"
down_revision = "147_bom_label_normalized_unique"
branch_labels = None
depends_on = None

TABLE = "mrp_runs"
# Plain string, spelled as on ``MRPRun.total_skipped_lines`` (module docstring).
DEFAULT_TOTAL_SKIPPED_LINES = "0"
LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"
BATCH_RECREATE = "never"


def _columns() -> List[sa.Column]:
    """Fresh ``Column`` objects (a Column can belong to one table only), in model order."""
    return [
        sa.Column("total_skipped_lines", sa.Integer(), nullable=False, server_default=DEFAULT_TOTAL_SKIPPED_LINES),
        sa.Column("skipped_lines", sa.JSON(), nullable=True),
    ]


COLUMN_NAMES = tuple(column.name for column in _columns())


def _offline() -> bool:
    # ``--sql`` has no database to inspect: render the canonical statements.
    return bool(op.get_context().as_sql)


def _is_postgres() -> bool:
    return op.get_context().dialect.name == "postgresql"


def _has_column(column_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        return False
    return any(col["name"] == column_name for col in inspector.get_columns(TABLE))


def upgrade() -> None:
    offline = _offline()
    missing = [column for column in _columns() if offline or not _has_column(column.name)]
    if not missing:
        return  # the create_all bootstrap (or a re-run) already built both columns
    postgres = _is_postgres()
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    with op.batch_alter_table(TABLE, recreate=BATCH_RECREATE) as batch:
        for column in missing:
            batch.add_column(column)
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def downgrade() -> None:
    # Lossy only for the skip report of post-148 runs; a code rollback should STAMP instead.
    offline = _offline()
    present = [name for name in reversed(COLUMN_NAMES) if offline or _has_column(name)]
    if not present:
        return
    postgres = _is_postgres()
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    with op.batch_alter_table(TABLE, recreate=BATCH_RECREATE) as batch:
        for name in present:
            batch.drop_column(name)
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)
