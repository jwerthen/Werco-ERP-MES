"""Batch-release groups: work_order_batches and work_order_batch_members.

Revision ID: 150_work_order_batches
Revises: 149_bom_item_release
Create Date: 2026-12-18

Context
-------
Slice 3 of batch child work orders. A batch release writes one ``work_order_batches``
row and one member row per generated draft. ``parent_work_order_id`` stays the laser
link. ``work_order_type='batch_pool'`` is a new value of the existing string column;
this revision does not ALTER that column.

Shape / compliance
------------------
Two new tenant-scoped tables. RLS / REVOKE sit outside every table guard. No backfill.

Lock-step with ``app.models.work_order_batch``.

Revision id ``150_work_order_batches`` is 22 characters (<= 32).
"""

import sqlalchemy as sa

from alembic import op

revision = "150_work_order_batches"
down_revision = "149_bom_item_release"
branch_labels = None
depends_on = None

BATCHES = "work_order_batches"
MEMBERS = "work_order_batch_members"
TABLES = (BATCHES, MEMBERS)
DROP_ORDER = (MEMBERS, BATCHES)

MEMBER_UNIQUE_BATCH_WO = "uq_work_order_batch_members_batch_wo"
MEMBER_UNIQUE_WO = "uq_work_order_batch_members_work_order"
BATCH_QTY_CHECK = "ck_work_order_batches_quantity_positive"
MEMBER_ROLE_CHECK = "ck_work_order_batch_members_role"
# Frozen copy of ``app.models.work_order_batch.BATCH_MEMBER_ROLE_CHECK``.
MEMBER_ROLE_CHECK_TEXT = (
    "CASE "
    "WHEN member_role = 'unit' AND release_group IS NULL THEN 1 "
    "WHEN member_role = 'batch_child' AND release_group IS NOT NULL "
    "AND length(trim(release_group)) >= 1 AND length(trim(release_group)) <= 50 THEN 1 "
    "ELSE 0 END = 1"
)

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


def security_sql(table_name: str) -> tuple:
    """Byte-identical to ``app.models.work_order_batch.security_sql`` (a test pins it)."""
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
    return any(ix.get("name") == index_name for ix in _inspector().get_indexes(table_name))


def _batch_columns() -> list:
    return [
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("part_id", sa.Integer(), nullable=False),
        sa.Column("batch_quantity", sa.Integer(), nullable=False),
        sa.Column("customer_po", sa.String(length=100), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("customer_name", sa.String(length=255), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("company_id", sa.Integer(), nullable=False),
    ]


def _member_columns() -> list:
    return [
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("batch_id", sa.Integer(), nullable=False),
        sa.Column("work_order_id", sa.Integer(), nullable=False),
        sa.Column("member_role", sa.String(length=20), nullable=False),
        sa.Column("release_group", sa.String(length=50), nullable=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
    ]


INDEXES = {
    BATCHES: (
        ("ix_work_order_batches_part_id", ("part_id",)),
        ("ix_work_order_batches_created_by", ("created_by",)),
        ("ix_work_order_batches_company_id", ("company_id",)),
    ),
    MEMBERS: (
        ("ix_work_order_batch_members_batch_id", ("batch_id",)),
        ("ix_work_order_batch_members_work_order_id", ("work_order_id",)),
        ("ix_work_order_batch_members_company_id", ("company_id",)),
    ),
}


def _create_batches() -> None:
    op.create_table(
        BATCHES,
        *_batch_columns(),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("batch_quantity >= 1", name=BATCH_QTY_CHECK),
        sa.ForeignKeyConstraint(["part_id"], ["parts.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"]),
    )


def _create_members() -> None:
    op.create_table(
        MEMBERS,
        *_member_columns(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("batch_id", "work_order_id", name=MEMBER_UNIQUE_BATCH_WO),
        sa.UniqueConstraint("work_order_id", name=MEMBER_UNIQUE_WO),
        sa.CheckConstraint(MEMBER_ROLE_CHECK_TEXT, name=MEMBER_ROLE_CHECK),
        sa.ForeignKeyConstraint(["batch_id"], ["work_order_batches.id"]),
        sa.ForeignKeyConstraint(["work_order_id"], ["work_orders.id"]),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"]),
    )


def upgrade() -> None:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)

    if not _has_table(BATCHES):
        _create_batches()
    if not _has_table(MEMBERS):
        _create_members()

    for table_name, indexes in INDEXES.items():
        for index_name, columns in indexes:
            if not _has_index(table_name, index_name):
                op.create_index(index_name, table_name, list(columns), unique=False)

    if postgres:
        for table_name in TABLES:
            for statement in security_sql(table_name):
                op.execute(statement)
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def downgrade() -> None:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)

    for table_name in DROP_ORDER:
        if _offline() or _has_table(table_name):
            op.drop_table(table_name)

    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)
