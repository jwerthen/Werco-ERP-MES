"""Laser nest assembly: laser_nests.unit_part_id and laser_nest_packages.unit_part_id

Revision ID: 155_laser_nest_unit_part
Revises: 154_master_data_guardrails
Create Date: 2026-12-22

Context
-------
Phase 2 of laser nest assembly visibility. Phase 1 computed ``nest_units`` from
``laser_nest_parts.unit_part_id`` and laser-child parent parts. Untagged
standalone nests still had nowhere to store the assembly. This revision adds a
nullable ``unit_part_id`` on the nest (the office tag) and on the package (the
shared default when every nest in the package names the same unit).

Shape / compliance
------------------
Both columns are nullable Integer FKs to ``parts.id`` with no ``ON DELETE``
(parts are only soft-deleted), matching ``laser_nest_parts.unit_part_id``.
Indexes ``ix_laser_nests_unit_part_id`` and ``ix_laser_nest_packages_unit_part_id``.
No new table, so no RLS / REVOKE.

Backfill (idempotent, NULL columns only)
---------------------------------------
1. A nest whose live parts rows share exactly one distinct ``unit_part_id``.
2. Else a laser-cutting child whose parent has a ``part_id``.
3. Else a laser-cutting work order that itself has a ``part_id``.
4. A package whose live nests share exactly one distinct nest ``unit_part_id``.

Never overwrites a non-NULL value. Soft-deleted nests are skipped.

Idempotent and reversible
-------------------------
Each column, FK and index is guarded independently. Over a ``create_all``
schema and on a re-run the upgrade is a no-op besides the NULL-only backfill.
SQLite cannot ``DROP COLUMN`` while a foreign key still names it, so both
directions rebuild the table through ``batch_alter_table`` on that dialect.
``--sql`` (offline) renders the canonical statements.

Downgrade is LOSSY: it drops both columns (the office tags). Prefer a stamp
to ``154_master_data_guardrails`` for a code rollback.

Locking
-------
``SET LOCAL lock_timeout = '5s'`` around the DDL on Postgres. Apply BEFORE
(or with) the release that ships it.

Revision id ``155_laser_nest_unit_part`` is 24 characters (<= 32).
"""

from alembic import op
import sqlalchemy as sa

revision = "155_laser_nest_unit_part"
down_revision = "154_master_data_guardrails"
branch_labels = None
depends_on = None

NESTS = "laser_nests"
PACKAGES = "laser_nest_packages"
COLUMN = "unit_part_id"
NEST_FK = "fk_laser_nests_unit_part"
PACKAGE_FK = "fk_laser_nest_packages_unit_part"
NEST_INDEX = "ix_laser_nests_unit_part_id"
PACKAGE_INDEX = "ix_laser_nest_packages_unit_part_id"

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
    return any(ix.get("name") == index_name for ix in _inspector().get_indexes(table_name))


def _has_fk(table_name: str, fk_name: str) -> bool:
    if _offline() or not _has_table(table_name):
        return False
    return any(fk.get("name") == fk_name for fk in _inspector().get_foreign_keys(table_name))


def _add_unit_column(table_name: str, fk_name: str, index_name: str) -> None:
    add_column = _offline() or not _has_column(table_name, COLUMN)
    add_fk = _offline() or not _has_fk(table_name, fk_name)
    if add_column or add_fk:
        if _dialect() == "sqlite":
            with op.batch_alter_table(table_name) as batch:
                if add_column:
                    batch.add_column(sa.Column(COLUMN, sa.Integer(), nullable=True))
                if add_fk:
                    batch.create_foreign_key(fk_name, "parts", [COLUMN], ["id"])
        else:
            if add_column:
                op.add_column(table_name, sa.Column(COLUMN, sa.Integer(), nullable=True))
            if add_fk:
                op.create_foreign_key(fk_name, table_name, "parts", [COLUMN], ["id"])
    if _offline() or not _has_index(table_name, index_name):
        op.create_index(index_name, table_name, [COLUMN], unique=False)


def _drop_unit_column(table_name: str, fk_name: str, index_name: str) -> None:
    if _offline() or _has_index(table_name, index_name):
        op.drop_index(index_name, table_name=table_name)
    drop_fk = _offline() or _has_fk(table_name, fk_name)
    drop_column = _offline() or _has_column(table_name, COLUMN)
    if not (drop_fk or drop_column):
        return
    if _dialect() == "sqlite":
        # SQLite DROP COLUMN leaves the FK pointing at the removed name.
        with op.batch_alter_table(table_name) as batch:
            if drop_fk:
                batch.drop_constraint(fk_name, type_="foreignkey")
            if drop_column:
                batch.drop_column(COLUMN)
        return
    if drop_fk:
        op.drop_constraint(fk_name, table_name, type_="foreignkey")
    if drop_column:
        op.drop_column(table_name, COLUMN)


def _backfill() -> None:
    if _offline():
        return
    bind = op.get_bind()
    dialect = _dialect()
    # 1. Parts-table unit, only when every tagged row on the nest agrees.
    if dialect == "postgresql":
        bind.execute(
            sa.text(
                """
                UPDATE laser_nests AS n
                SET unit_part_id = sub.unit_part_id
                FROM (
                    SELECT laser_nest_id, MIN(unit_part_id) AS unit_part_id
                    FROM laser_nest_parts
                    WHERE unit_part_id IS NOT NULL
                    GROUP BY laser_nest_id
                    HAVING COUNT(DISTINCT unit_part_id) = 1
                ) AS sub
                WHERE n.id = sub.laser_nest_id
                  AND n.unit_part_id IS NULL
                  AND n.is_deleted = false
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE laser_nests AS n
                SET unit_part_id = parent.part_id
                FROM work_order_operations AS op
                JOIN work_orders AS wo ON wo.id = op.work_order_id
                JOIN work_orders AS parent ON parent.id = wo.parent_work_order_id
                WHERE n.work_order_operation_id = op.id
                  AND n.unit_part_id IS NULL
                  AND n.is_deleted = false
                  AND wo.work_order_type = 'laser_cutting'
                  AND parent.part_id IS NOT NULL
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE laser_nests AS n
                SET unit_part_id = wo.part_id
                FROM work_order_operations AS op
                JOIN work_orders AS wo ON wo.id = op.work_order_id
                WHERE n.work_order_operation_id = op.id
                  AND n.unit_part_id IS NULL
                  AND n.is_deleted = false
                  AND wo.work_order_type = 'laser_cutting'
                  AND wo.part_id IS NOT NULL
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE laser_nest_packages AS p
                SET unit_part_id = sub.unit_part_id
                FROM (
                    SELECT package_id, MIN(unit_part_id) AS unit_part_id
                    FROM laser_nests
                    WHERE unit_part_id IS NOT NULL
                      AND is_deleted = false
                    GROUP BY package_id
                    HAVING COUNT(DISTINCT unit_part_id) = 1
                ) AS sub
                WHERE p.id = sub.package_id
                  AND p.unit_part_id IS NULL
                """
            )
        )
        return

    # SQLite (migration tests): correlated updates, same NULL-only rules.
    bind.execute(
        sa.text(
            """
            UPDATE laser_nests
            SET unit_part_id = (
                SELECT MIN(p.unit_part_id)
                FROM laser_nest_parts AS p
                WHERE p.laser_nest_id = laser_nests.id
                  AND p.unit_part_id IS NOT NULL
            )
            WHERE unit_part_id IS NULL
              AND is_deleted = 0
              AND (
                SELECT COUNT(DISTINCT p.unit_part_id)
                FROM laser_nest_parts AS p
                WHERE p.laser_nest_id = laser_nests.id
                  AND p.unit_part_id IS NOT NULL
              ) = 1
            """
        )
    )
    bind.execute(
        sa.text(
            """
            UPDATE laser_nests
            SET unit_part_id = (
                SELECT parent.part_id
                FROM work_order_operations AS op
                JOIN work_orders AS wo ON wo.id = op.work_order_id
                JOIN work_orders AS parent ON parent.id = wo.parent_work_order_id
                WHERE op.id = laser_nests.work_order_operation_id
                  AND wo.work_order_type = 'laser_cutting'
                  AND parent.part_id IS NOT NULL
            )
            WHERE unit_part_id IS NULL
              AND is_deleted = 0
              AND work_order_operation_id IS NOT NULL
            """
        )
    )
    bind.execute(
        sa.text(
            """
            UPDATE laser_nests
            SET unit_part_id = (
                SELECT wo.part_id
                FROM work_order_operations AS op
                JOIN work_orders AS wo ON wo.id = op.work_order_id
                WHERE op.id = laser_nests.work_order_operation_id
                  AND wo.work_order_type = 'laser_cutting'
                  AND wo.part_id IS NOT NULL
            )
            WHERE unit_part_id IS NULL
              AND is_deleted = 0
              AND work_order_operation_id IS NOT NULL
            """
        )
    )
    bind.execute(
        sa.text(
            """
            UPDATE laser_nest_packages
            SET unit_part_id = (
                SELECT MIN(n.unit_part_id)
                FROM laser_nests AS n
                WHERE n.package_id = laser_nest_packages.id
                  AND n.unit_part_id IS NOT NULL
                  AND n.is_deleted = 0
            )
            WHERE unit_part_id IS NULL
              AND (
                SELECT COUNT(DISTINCT n.unit_part_id)
                FROM laser_nests AS n
                WHERE n.package_id = laser_nest_packages.id
                  AND n.unit_part_id IS NOT NULL
                  AND n.is_deleted = 0
              ) = 1
            """
        )
    )


def upgrade() -> None:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)

    if _offline() or _has_table(NESTS):
        _add_unit_column(NESTS, NEST_FK, NEST_INDEX)
    if _offline() or _has_table(PACKAGES):
        _add_unit_column(PACKAGES, PACKAGE_FK, PACKAGE_INDEX)
    if _offline() or (_has_table(NESTS) and _has_column(NESTS, COLUMN)):
        _backfill()

    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def downgrade() -> None:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)

    if _offline() or _has_table(PACKAGES):
        _drop_unit_column(PACKAGES, PACKAGE_FK, PACKAGE_INDEX)
    if _offline() or _has_table(NESTS):
        _drop_unit_column(NESTS, NEST_FK, NEST_INDEX)

    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)
