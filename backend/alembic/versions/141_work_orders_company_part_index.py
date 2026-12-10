"""Work orders by part, per company: ``ix_work_orders_company_part``

Revision ID: 141_wo_company_part_idx
Revises: 140_engineering_authorization
Create Date: 2026-12-10

Context
-------
The part workspace's Related tab lists every work order for one part
(``GET /api/v1/work-orders/?part_id=…&all_statuses=true``): ``WHERE company_id = ? AND
part_id = ?``. ``work_orders.part_id`` has no index today (the column is a plain FK), so that
read scans the company's whole work-order history. This revision adds ONE non-unique btree
index on ``(company_id, part_id)`` -- tenant-led, like every other work-order index -- and
nothing else.

It is a pure read-path speedup: no constraint, no column, no table (so the RLS new-table
convention does not apply), and it reads or writes ZERO rows. Component usage through
``work_order_operations.component_part_id`` is deliberately out of scope (a follow-up).

Lock-step with the model (load-bearing)
---------------------------------------
``WorkOrder.__table_args__`` declares the identical index, so the ``create_all`` bootstrap
path builds it too and a future stamp cannot skip it (the 042/078/079 convention).

Dialects and locking
--------------------
``work_orders`` is written on every release, start, completion and reconcile-on-read, so on
PostgreSQL the index is built with ``CREATE INDEX CONCURRENTLY IF NOT EXISTS`` inside
``op.get_context().autocommit_block()`` (precedent 042/078/079/114): a concurrent build blocks
neither reads nor writes. The downgrade drops it ``CONCURRENTLY`` the same way. SQLite (local
``create_all`` / pytest) builds and drops it with a plain ``CREATE`` / ``DROP INDEX`` and never
opens an autocommit block.

Guarded and self-healing
------------------------
The index is guarded on its own: an existing VALID index is a no-op (the bootstrap path, where
``create_all`` already built it). An interrupted concurrent build leaves an INVALID index
(``pg_index.indisvalid = false``) that the inspector still reports as present, so the guard
probes validity and drops + rebuilds such a leftover instead of masking it forever. The
downgrade drops the index only when present.

Revision id is 23 characters (``alembic_version.version_num`` is ``varchar(32)`` on a freshly
bootstrapped database).
"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "141_wo_company_part_idx"
down_revision = "140_engineering_authorization"
branch_labels = None
depends_on = None

TABLE_NAME = "work_orders"
INDEX_NAME = "ix_work_orders_company_part"
INDEX_COLUMNS = ["company_id", "part_id"]

_INDEX_VALIDITY_SQL = (
    "SELECT i.indisvalid "
    "FROM pg_index i "
    "JOIN pg_class ic ON ic.oid = i.indexrelid "
    "JOIN pg_class tc ON tc.oid = i.indrelid "
    "WHERE ic.relname = :index_name AND tc.relname = :table_name "
    "AND pg_catalog.pg_table_is_visible(ic.oid)"
)


def _is_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _has_index(table_name: str, index_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table_name):
        return False
    return any(idx["name"] == index_name for idx in inspector.get_indexes(table_name))


def _index_state(table_name: str, index_name: str) -> str:
    """``"absent"`` | ``"valid"`` | ``"invalid"``; ``"invalid"`` is only ever reported on PostgreSQL."""
    if not _has_index(table_name, index_name):
        return "absent"
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return "valid"
    row = bind.execute(
        sa.text(_INDEX_VALIDITY_SQL),
        {"index_name": index_name, "table_name": table_name},
    ).fetchone()
    if row is None or row[0]:
        return "valid"
    return "invalid"


def upgrade() -> None:
    state = _index_state(TABLE_NAME, INDEX_NAME)
    if state == "valid":
        return

    if not _is_postgres():
        if state == "invalid":  # pragma: no cover - only PostgreSQL reports an invalid index
            op.drop_index(INDEX_NAME, table_name=TABLE_NAME)
        op.create_index(INDEX_NAME, TABLE_NAME, INDEX_COLUMNS, unique=False)
        return

    # CONCURRENTLY cannot run inside a transaction.
    with op.get_context().autocommit_block():
        if state == "invalid":
            op.drop_index(INDEX_NAME, table_name=TABLE_NAME, postgresql_concurrently=True, if_exists=True)
        op.create_index(
            INDEX_NAME,
            TABLE_NAME,
            INDEX_COLUMNS,
            unique=False,
            postgresql_concurrently=True,
            if_not_exists=True,
        )


def downgrade() -> None:
    if not _has_index(TABLE_NAME, INDEX_NAME):
        return

    if not _is_postgres():
        op.drop_index(INDEX_NAME, table_name=TABLE_NAME)
        return

    with op.get_context().autocommit_block():
        op.drop_index(INDEX_NAME, table_name=TABLE_NAME, postgresql_concurrently=True, if_exists=True)
