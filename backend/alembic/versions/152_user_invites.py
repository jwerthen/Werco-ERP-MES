"""Hire invites and forced password change for temp passwords.

Revision ID: 152_user_invites
Revises: 150_work_order_batches
Create Date: 2026-12-20

Context
-------
Wave 2 slice W2.2. An Admin can hire a person with an invite link so the hire
sets their own password. Admin-supplied and reset passwords set
``users.must_change_password`` until the person chooses a new one.

Shape / compliance
------------------
One new tenant-scoped table ``user_invites`` (RLS / REVOKE) and one Boolean
column on existing ``users``. Existing users stay ``must_change_password``
false: nobody is locked out by the upgrade.

Lock-step with ``app.models.user.User`` and ``app.models.user_invite``.

Revision id ``152_user_invites`` is 16 characters (<= 32).
Until ``151_user_tour_completions`` (PR #487) lands, this revises
``150_work_order_batches``. After that merge, ``down_revision`` becomes
``151_user_tour_completions``.
"""

import sqlalchemy as sa

from alembic import op

revision = "152_user_invites"
down_revision = "150_work_order_batches"
branch_labels = None
depends_on = None

INVITES = "user_invites"
USERS = "users"
MUST_CHANGE = "must_change_password"
TOKEN_UNIQUE = "uq_user_invites_token_hash"
USER_INDEX = "ix_user_invites_user_id"
COMPANY_INDEX = "ix_user_invites_company_id"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


def security_sql(table_name: str) -> tuple:
    """Byte-identical to ``app.models.user_invite.security_sql`` (a test pins it)."""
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


def _has_column(table_name: str, column_name: str) -> bool:
    if _offline() or not _has_table(table_name):
        return False
    return any(col.get("name") == column_name for col in _inspector().get_columns(table_name))


def _has_index(table_name: str, index_name: str) -> bool:
    if not _has_table(table_name):
        return False
    return any(ix.get("name") == index_name for ix in _inspector().get_indexes(table_name))


def upgrade() -> None:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)

    if not _has_column(USERS, MUST_CHANGE):
        op.add_column(
            USERS,
            sa.Column(MUST_CHANGE, sa.Boolean(), nullable=False, server_default=sa.false()),
        )

    if not _has_table(INVITES):
        op.create_table(
            INVITES,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("company_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("accepted_at", sa.DateTime(), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("token_hash", name=TOKEN_UNIQUE),
            sa.ForeignKeyConstraint(["company_id"], ["companies.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        )

    if not _has_index(INVITES, USER_INDEX):
        op.create_index(USER_INDEX, INVITES, ["user_id"], unique=False)
    if not _has_index(INVITES, COMPANY_INDEX):
        op.create_index(COMPANY_INDEX, INVITES, ["company_id"], unique=False)
    id_index = "ix_user_invites_id"
    if not _has_index(INVITES, id_index):
        op.create_index(id_index, INVITES, ["id"], unique=False)

    if postgres:
        for statement in security_sql(INVITES):
            op.execute(statement)
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def downgrade() -> None:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)

    if _offline() or _has_table(INVITES):
        op.drop_table(INVITES)

    if _offline() or _has_column(USERS, MUST_CHANGE):
        op.drop_column(USERS, MUST_CHANGE)

    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)
