"""Per-user guided-tour completion.

Revision ID: 151_user_tour_completions
Revises: 153_first_day_checklist
Create Date: 2026-12-21

Context
-------
Wave 2 slice W2.1. Tour completion used to live only in the browser's
localStorage, so a shared tablet or a second device forgot that an operator
had already finished the first-shift tour. This table stores one row per
(company, user, tour).

Shape / compliance
------------------
New tenant-scoped table. RLS / REVOKE sit outside every table guard. No
backfill: existing localStorage completions stay a client cache until the
person finishes the tour again or the SPA uploads them.

Lock-step with ``app.models.user_tour_completion``.

Revision id ``151_user_tour_completions`` is 26 characters (<= 32).
"""

import sqlalchemy as sa

from alembic import op

revision = "151_user_tour_completions"
down_revision = "153_first_day_checklist"
branch_labels = None
depends_on = None

TABLE = "user_tour_completions"
UNIQUE = "uq_user_tour_completions_company_user_tour"
COMPANY_INDEX = "ix_user_tour_completions_company_id"
USER_INDEX = "ix_user_tour_completions_user_id"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


def security_sql(table_name: str) -> tuple:
    """Byte-identical to ``app.models.user_tour_completion`` after_create SQL."""
    return (
        f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY",
        f"REVOKE ALL ON TABLE {table_name} FROM PUBLIC",
        f"REVOKE ALL ON SEQUENCE {table_name}_id_seq FROM PUBLIC",
        f"""DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE {table_name} FROM anon;
        REVOKE ALL ON SEQUENCE {table_name}_id_seq FROM anon;
      END IF;
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE {table_name} FROM authenticated;
        REVOKE ALL ON SEQUENCE {table_name}_id_seq FROM authenticated;
      END IF;
    END $$""",
    )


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


def _has_index(table_name: str, index_name: str) -> bool:
    if not _has_table(table_name):
        return False
    return any(ix["name"] == index_name for ix in _inspector().get_indexes(table_name))


def upgrade() -> None:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)

    if not _has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "company_id",
                sa.Integer(),
                sa.ForeignKey("companies.id"),
                nullable=False,
            ),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("tour_id", sa.String(64), nullable=False),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("company_id", "user_id", "tour_id", name=UNIQUE),
        )
    if not _has_index(TABLE, COMPANY_INDEX):
        op.create_index(COMPANY_INDEX, TABLE, ["company_id"], unique=False)
    if not _has_index(TABLE, USER_INDEX):
        op.create_index(USER_INDEX, TABLE, ["user_id"], unique=False)

    if postgres:
        for statement in security_sql(TABLE):
            op.execute(statement)
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def downgrade() -> None:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)

    if _offline() or _has_table(TABLE):
        op.drop_table(TABLE)

    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)
