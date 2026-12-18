"""BOM line release marks: bom_items.release_mode and bom_items.release_group.

Revision ID: 149_bom_item_release
Revises: 148_mrp_run_skipped_lines
Create Date: 2026-12-18

Context
-------
A planner marks each BOM line for a later batch release: ``batch`` plus a typed group
(``BRAKE``, ``ROLL``, ``WELD-SUB``), or ``skip``. NULL is unset, not a mode. This
migration adds the two columns and ``ck_bom_items_release``. It does not create work
orders, and it does not write a mode onto any existing line.

Shape / compliance
------------------
- No new table. ``bom_items`` already has RLS. No Supabase role is named here.
- No backfill and no server default. Every pre-149 line stays ``(NULL, NULL)``.
- Model lock-step: ``BOMItem.release_mode`` / ``release_group`` and ``BOM_RELEASE_CHECK``.

Idempotent and reversible
-------------------------
Each column and the CHECK are added only when missing, so a ``create_all`` schema
(or a re-run) upgrades as a no-op. ``--sql`` renders the canonical statements.
Downgrade drops the CHECK and both columns only when present. A code rollback can
``alembic stamp 148_mrp_run_skipped_lines`` instead: pre-149 code ignores the columns.

Locking
-------
The PostgreSQL path takes ACCESS EXCLUSIVE on ``bom_items`` for the metadata change.
``SET LOCAL lock_timeout = '5s'`` bounds only lock acquisition. SQLite rebuilds the
table under ``PRAGMA legacy_alter_table`` (the columns sit on an existing table that
already has CHECKs). Apply with the release that reads the columns.

Revision id ``149_bom_item_release`` is 20 characters (<= 32).
"""

from contextlib import contextmanager
from typing import Iterator

import sqlalchemy as sa

from alembic import op

revision = "149_bom_item_release"
down_revision = "148_mrp_run_skipped_lines"
branch_labels = None
depends_on = None

TABLE = "bom_items"
MODE_COLUMN = "release_mode"
GROUP_COLUMN = "release_group"
CHECK_NAME = "ck_bom_items_release"
# Frozen copy of ``app.models.bom.BOM_RELEASE_CHECK``. The migration test pins them equal.
CHECK_TEXT = (
    "CASE "
    "WHEN release_mode IS NULL AND release_group IS NULL THEN 1 "
    "WHEN release_mode = 'skip' AND release_group IS NULL THEN 1 "
    "WHEN release_mode = 'batch' AND release_group IS NOT NULL "
    "AND length(trim(release_group)) >= 1 AND length(trim(release_group)) <= 50 THEN 1 "
    "ELSE 0 END = 1"
)

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"
LEGACY_ALTER_TABLE_PRAGMA = "PRAGMA legacy_alter_table"


def _offline() -> bool:
    return bool(op.get_context().as_sql)


def _dialect() -> str:
    return op.get_context().dialect.name


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(table: str) -> bool:
    return not _offline() and _inspector().has_table(table)


def _has_column(table: str, column: str) -> bool:
    return _has_table(table) and any(col["name"] == column for col in _inspector().get_columns(table))


def _has_check(table: str, name: str) -> bool:
    return _has_table(table) and any(ck.get("name") == name for ck in _inspector().get_check_constraints(table))


@contextmanager
def _sqlite_rebuild_safe() -> Iterator[None]:
    if _dialect() != "sqlite":
        yield
        return
    previous = 0 if _offline() else op.get_bind().exec_driver_sql(LEGACY_ALTER_TABLE_PRAGMA).scalar()
    op.execute(f"{LEGACY_ALTER_TABLE_PRAGMA} = ON")
    try:
        yield
    finally:
        op.execute(f"{LEGACY_ALTER_TABLE_PRAGMA} = {'ON' if previous else 'OFF'}")


@contextmanager
def _lock_timeout() -> Iterator[None]:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    yield
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def _mode_column() -> sa.Column:
    return sa.Column(MODE_COLUMN, sa.String(length=20), nullable=True)


def _group_column() -> sa.Column:
    return sa.Column(GROUP_COLUMN, sa.String(length=50), nullable=True)


def upgrade() -> None:
    offline = _offline()
    if not offline and not _has_table(TABLE):
        return
    add_mode = offline or not _has_column(TABLE, MODE_COLUMN)
    add_group = offline or not _has_column(TABLE, GROUP_COLUMN)
    add_check = offline or not _has_check(TABLE, CHECK_NAME)
    if not (add_mode or add_group or add_check):
        return
    with _lock_timeout(), _sqlite_rebuild_safe(), op.batch_alter_table(TABLE) as batch:
        if add_mode:
            batch.add_column(_mode_column())
        if add_group:
            batch.add_column(_group_column())
        if add_check:
            batch.create_check_constraint(CHECK_NAME, sa.text(CHECK_TEXT))


def downgrade() -> None:
    offline = _offline()
    if not offline and not _has_table(TABLE):
        return
    drop_check = offline or _has_check(TABLE, CHECK_NAME)
    drop_group = offline or _has_column(TABLE, GROUP_COLUMN)
    drop_mode = offline or _has_column(TABLE, MODE_COLUMN)
    if not (drop_check or drop_group or drop_mode):
        return
    with _lock_timeout(), _sqlite_rebuild_safe(), op.batch_alter_table(TABLE) as batch:
        if drop_check:
            batch.drop_constraint(CHECK_NAME, type_="check")
        if drop_group:
            batch.drop_column(GROUP_COLUMN)
        if drop_mode:
            batch.drop_column(MODE_COLUMN)
