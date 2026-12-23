"""Andon escalation SLA fields on work_order_blockers.

Revision ID: 157_andon_escalation
Revises: 156_laser_nest_unit_cleared
Create Date: 2026-12-22

Context
-------
Lean Phase 2a extends the existing WorkOrderBlocker (no new model) with
escalation and response tracking so a one-tap Andon call can age, escalate,
and be acknowledged against an SLA.

Shape / compliance
------------------
Nullable / defaulted columns only:
- escalation_tier INTEGER NOT NULL DEFAULT 0
- last_escalated_at TIMESTAMPTZ NULL
- responded_at TIMESTAMPTZ NULL
- responded_by INTEGER NULL FK users.id
- raised_via VARCHAR(20) NULL
- sla_minutes INTEGER NULL

Existing rows stay at tier 0 with no response stamps. No new table, so no
RLS / REVOKE.

Idempotent and reversible
-------------------------
Each column add is guarded. Over a create_all schema and on a re-run the
upgrade is a no-op. Downgrade drops the columns (lossy for Andon stamps).

Locking
-------
SET LOCAL lock_timeout = '5s' around the DDL on Postgres.

Revision id 157_andon_escalation is 22 characters (<= 32).
"""

import sqlalchemy as sa

from alembic import op

revision = "157_andon_escalation"
down_revision = "156_laser_nest_unit_cleared"
branch_labels = None
depends_on = None

TABLE = "work_order_blockers"
COLUMNS = (
    ("escalation_tier", sa.Column("escalation_tier", sa.Integer(), nullable=False, server_default="0")),
    ("last_escalated_at", sa.Column("last_escalated_at", sa.DateTime(timezone=True), nullable=True)),
    ("responded_at", sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True)),
    ("responded_by", sa.Column("responded_by", sa.Integer(), nullable=True)),
    ("raised_via", sa.Column("raised_via", sa.String(length=20), nullable=True)),
    ("sla_minutes", sa.Column("sla_minutes", sa.Integer(), nullable=True)),
)
INDEX_NAME = "ix_work_order_blockers_company_escalation"
FK_NAME = "fk_work_order_blockers_responded_by_users"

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


def _has_index(table_name: str, index_name: str) -> bool:
    if _offline() or not _has_table(table_name):
        return False
    return any(idx.get("name") == index_name for idx in _inspector().get_indexes(table_name))


def _has_fk(table_name: str, fk_name: str) -> bool:
    if _offline() or not _has_table(table_name):
        return False
    return any(fk.get("name") == fk_name for fk in _inspector().get_foreign_keys(table_name))


def upgrade() -> None:
    if _dialect() == "postgresql":
        op.execute(sa.text(LOCK_TIMEOUT_SQL))
    for name, column in COLUMNS:
        if _offline() or not _has_column(TABLE, name):
            with op.batch_alter_table(TABLE) as batch:
                batch.add_column(column)
    if _dialect() == "postgresql" and (_offline() or not _has_fk(TABLE, FK_NAME)):
        op.create_foreign_key(FK_NAME, TABLE, "users", ["responded_by"], ["id"])
    if _offline() or not _has_index(TABLE, INDEX_NAME):
        op.create_index(INDEX_NAME, TABLE, ["company_id", "status", "escalation_tier"])
    if _dialect() == "postgresql":
        op.execute(sa.text(RESET_LOCK_TIMEOUT_SQL))


def downgrade() -> None:
    if _dialect() == "postgresql":
        op.execute(sa.text(LOCK_TIMEOUT_SQL))
    if _offline() or _has_index(TABLE, INDEX_NAME):
        op.drop_index(INDEX_NAME, table_name=TABLE)
    if _dialect() == "postgresql" and (_offline() or _has_fk(TABLE, FK_NAME)):
        op.drop_constraint(FK_NAME, TABLE, type_="foreignkey")
    for name, _column in reversed(COLUMNS):
        if _offline() or _has_column(TABLE, name):
            with op.batch_alter_table(TABLE) as batch:
                batch.drop_column(name)
    if _dialect() == "postgresql":
        op.execute(sa.text(RESET_LOCK_TIMEOUT_SQL))
