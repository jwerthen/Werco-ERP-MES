"""Laser nest assembly: laser_nests.unit_assembly_cleared

Revision ID: 156_laser_nest_unit_cleared
Revises: 155_laser_nest_unit_part
Create Date: 2026-12-22

Context
-------
Office ``POST /laser-nests/{id}/unit`` with ``unit_part_id`` null clears the
nest tag. Without a stored clear, ``nest_units`` falls back to the parent or
own part of a laser child, so "No assembly" immediately redisplays the parent
assembly and the nest stays off the no-assembly worklist.

Shape / compliance
------------------
``laser_nests.unit_assembly_cleared`` is a non-nullable Boolean, default false.
Existing rows stay false (never-tagged or tagged). SQLite coerces the string
default ``'false'`` to 0 on the rows present at upgrade. No new table, so no
RLS / REVOKE.

Idempotent and reversible
-------------------------
The column add is guarded. Over a ``create_all`` schema and on a re-run the
upgrade is a no-op. Downgrade drops the column (lossy for office clears).

Locking
-------
``SET LOCAL lock_timeout = '5s'`` around the DDL on Postgres.

Revision id ``156_laser_nest_unit_cleared`` is 28 characters (<= 32).
"""

from alembic import op
import sqlalchemy as sa

revision = "156_laser_nest_unit_cleared"
down_revision = "155_laser_nest_unit_part"
branch_labels = None
depends_on = None

NESTS = "laser_nests"
COLUMN = "unit_assembly_cleared"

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
    added = _offline() or not _has_column(NESTS, COLUMN)
    if added:
        with op.batch_alter_table(NESTS) as batch:
            batch.add_column(
                sa.Column(COLUMN, sa.Boolean(), nullable=False, server_default="false"),
            )
        # SQLite stores the string default ``'false'`` on existing rows; coerce to 0
        # so the Boolean type reads a real false. Postgres stores a real boolean.
        if not _offline() and _dialect() == "sqlite":
            op.get_bind().execute(sa.text(f"UPDATE {NESTS} SET {COLUMN} = 0"))
    if _dialect() == "postgresql":
        op.execute(sa.text(RESET_LOCK_TIMEOUT_SQL))


def downgrade() -> None:
    if _dialect() == "postgresql":
        op.execute(sa.text(LOCK_TIMEOUT_SQL))
    if _offline() or _has_column(NESTS, COLUMN):
        with op.batch_alter_table(NESTS) as batch:
            batch.drop_column(COLUMN)
    if _dialect() == "postgresql":
        op.execute(sa.text(RESET_LOCK_TIMEOUT_SQL))
