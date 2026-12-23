"""Andon SLA clock start on work_order_blockers.

Revision ID: 158_andon_raised_at
Revises: 157_andon_escalation
Create Date: 2026-12-22

Context
-------
Flagging an ordinary hold as Andon must start the SLA clock at the flag, not
at the earlier hold's ``reported_at``. ``andon_raised_at`` is that clock.
A first-time Andon raise stamps it to the same instant as ``reported_at``.

Shape / compliance
------------------
``work_order_blockers.andon_raised_at`` is nullable TIMESTAMPTZ. Existing
rows stay NULL; the worker falls back to ``reported_at`` for a pre-158 Andon
call. No new table, so no RLS / REVOKE.

Idempotent and reversible
-------------------------
The column add is guarded. Over a ``create_all`` schema and on a re-run the
upgrade is a no-op. Downgrade drops the column (lossy for flag times).

Locking
-------
``SET LOCAL lock_timeout = '5s'`` around the DDL on Postgres.

Revision id ``158_andon_raised_at`` is 20 characters (<= 32).
"""

import sqlalchemy as sa

from alembic import op

revision = "158_andon_raised_at"
down_revision = "157_andon_escalation"
branch_labels = None
depends_on = None

TABLE = "work_order_blockers"
COLUMN = "andon_raised_at"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


def _offline() -> bool:
    return bool(op.get_context().as_sql)


def _dialect() -> str:
    return op.get_context().dialect.name


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(table_name: str) -> bool:
    if _offline():
        return False
    return _inspector().has_table(table_name)


def _has_column(table_name: str, column_name: str) -> bool:
    if _offline() or not _has_table(table_name):
        return False
    return any(col.get("name") == column_name for col in _inspector().get_columns(table_name))


def upgrade() -> None:
    if _dialect() == "postgresql":
        op.execute(sa.text(LOCK_TIMEOUT_SQL))
    if _offline() or not _has_column(TABLE, COLUMN):
        with op.batch_alter_table(TABLE) as batch:
            batch.add_column(sa.Column(COLUMN, sa.DateTime(timezone=True), nullable=True))
    if _dialect() == "postgresql":
        op.execute(sa.text(RESET_LOCK_TIMEOUT_SQL))


def downgrade() -> None:
    if _dialect() == "postgresql":
        op.execute(sa.text(LOCK_TIMEOUT_SQL))
    if _offline() or _has_column(TABLE, COLUMN):
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column(COLUMN)
    if _dialect() == "postgresql":
        op.execute(sa.text(RESET_LOCK_TIMEOUT_SQL))
