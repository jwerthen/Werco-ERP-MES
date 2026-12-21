"""Master-data guardrails: BOM line tags and laser thickness routing.

Revision ID: 154_master_data_guardrails
Revises: 152_user_invites
Create Date: 2026-12-21

Context
-------
Wave 3 slice W3.1. BOM lines gain an optional tags string so planners can
bulk-tag selected lines. Laser nest import can route by thickness once an
Admin stores inclusive inch windows.

Shape / compliance
------------------
``bom_items.tags`` is nullable; existing rows stay untagged. New tenant table
``laser_thickness_routes`` with RLS / REVOKE. No backfill.

Lock-step with ``app.models.bom.BOMItem`` and ``app.models.laser_thickness_route``.

Revision id ``154_master_data_guardrails`` is 26 characters (<= 32).
Revises ``152_user_invites``, the head on main.
"""

import sqlalchemy as sa

from alembic import op

revision = "154_master_data_guardrails"
down_revision = "152_user_invites"
branch_labels = None
depends_on = None

BOM_ITEMS = "bom_items"
TAGS = "tags"
ROUTES = "laser_thickness_routes"
COMPANY_INDEX = "ix_laser_thickness_routes_company_id"
WC_INDEX = "ix_laser_thickness_routes_work_center_id"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


def security_sql(table_name: str) -> tuple:
    """Byte-identical to ``app.models.laser_thickness_route.security_sql`` (a test pins it)."""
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

    if not _has_column(BOM_ITEMS, TAGS):
        op.add_column(BOM_ITEMS, sa.Column(TAGS, sa.String(length=255), nullable=True))

    if not _has_table(ROUTES):
        op.create_table(
            ROUTES,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("company_id", sa.Integer(), nullable=False),
            sa.Column("min_thickness_in", sa.Float(), nullable=False),
            sa.Column("max_thickness_in", sa.Float(), nullable=False),
            sa.Column("work_center_id", sa.Integer(), nullable=False),
            sa.Column("notes", sa.String(length=255), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["company_id"], ["companies.id"]),
            sa.ForeignKeyConstraint(["work_center_id"], ["work_centers.id"]),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        )

    if not _has_index(ROUTES, COMPANY_INDEX):
        op.create_index(COMPANY_INDEX, ROUTES, ["company_id"], unique=False)
    if not _has_index(ROUTES, WC_INDEX):
        op.create_index(WC_INDEX, ROUTES, ["work_center_id"], unique=False)
    id_index = "ix_laser_thickness_routes_id"
    if not _has_index(ROUTES, id_index):
        op.create_index(id_index, ROUTES, ["id"], unique=False)

    if postgres:
        for statement in security_sql(ROUTES):
            op.execute(statement)
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def downgrade() -> None:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)

    if _offline() or _has_table(ROUTES):
        op.drop_table(ROUTES)

    if _offline() or _has_column(BOM_ITEMS, TAGS):
        op.drop_column(BOM_ITEMS, TAGS)

    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)
