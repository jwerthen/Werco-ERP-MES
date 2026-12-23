"""Per-company feature-flag overrides.

Revision ID: 157_company_feature_flags
Revises: 156_laser_nest_unit_cleared
Create Date: 2026-12-22

Context
-------
``LABOR_COST_ROLLUP_ENABLED`` and ``REQUIRE_APPROVED_LABOR_FOR_COST`` were
install-wide settings because ``companies`` had no feature-flag store. This
table holds per-company overrides. A missing row keeps the setting default
(both flags OFF), so existing tenants behave exactly as before.

Shape / compliance
------------------
New tenant-scoped table. RLS / REVOKE sit outside every table guard. No
backfill.

Lock-step with ``app.models.company_feature_flag``.

Revision id ``157_company_feature_flags`` is 26 characters (<= 32).
"""

import sqlalchemy as sa

from alembic import op

revision = "157_company_feature_flags"
down_revision = "156_laser_nest_unit_cleared"
branch_labels = None
depends_on = None

TABLE = "company_feature_flags"
UNIQUE = "uq_company_feature_flags_company_key"
COMPANY_INDEX = "ix_company_feature_flags_company_id"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


def security_sql(table_name: str) -> tuple:
    """Byte-identical to ``app.models.company_feature_flag`` after_create SQL."""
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
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("flag_key", sa.String(64), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.UniqueConstraint("company_id", "flag_key", name=UNIQUE),
        )
    if not _has_index(TABLE, COMPANY_INDEX):
        op.create_index(COMPANY_INDEX, TABLE, ["company_id"], unique=False)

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
