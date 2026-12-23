"""Authoritative auth-cache generations.

Revision ID: 158_auth_cache_generations
Revises: 157_company_feature_flags
Create Date: 2026-12-22

Context
-------
The Redis auth snapshot is HMAC-signed, but replay protection compared that
snapshot to unsigned Redis generation and epoch counters. Anyone who can SET
keys on ``REDIS_URL`` could restore a captured envelope and the matching
counters. This table is the generation a cache hit must match. Redis key
rewrites cannot roll it back.

Shape / compliance
------------------
New counter table. RLS / REVOKE sit outside every table guard. No backfill:
a missing row reads as generation 0, and the first identity write inserts 1.

Lock-step with ``app.models.auth_cache_generation``.

Revision id ``158_auth_cache_generations`` is 27 characters (<= 32).
"""

import sqlalchemy as sa

from alembic import op

revision = "158_auth_cache_generations"
down_revision = "157_company_feature_flags"
branch_labels = None
depends_on = None

TABLE = "auth_cache_generations"
UNIQUE = "uq_auth_cache_generations_subject"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


def security_sql(table_name: str) -> tuple:
    """Byte-identical to ``app.models.auth_cache_generation`` after_create SQL."""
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


def upgrade() -> None:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)

    if not _has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("subject_kind", sa.String(16), nullable=False),
            sa.Column("subject_id", sa.Integer(), nullable=False),
            sa.Column("generation", sa.BigInteger(), nullable=False, server_default="0"),
            sa.UniqueConstraint("subject_kind", "subject_id", name=UNIQUE),
        )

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
