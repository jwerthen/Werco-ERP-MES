"""Work order templates store their own captured plan (snapshot) instead of following the source

Revision ID: 136_wo_template_plan_snapshot
Revises: 135_operation_skipped
Create Date: 2026-11-30

Context
-------
Owner decision (2026-11-30): a work order template must hold its OWN copy of the plan,
captured when it is saved, so editing the job it came from no longer changes what the
template produces. The copy engine was split into capture / build
(``services/work_order_duplicate_service``); a template now stores the capture. This
revision is the schema half, over the EXISTING ``work_order_templates`` table
(``app/models/work_order_template.py::WorkOrderTemplate``) -- three NULLABLE columns, no
default:

- ``plan_snapshot``          JSON  -- ``WorkOrderPlanSnapshot.model_dump(mode="json")``;
- ``plan_captured_at``       DateTime (naive UTC, like the table's ``created_at``);
- ``plan_snapshot_version``  Integer -- the snapshot's ``schema_version``.

No backfill here (deliberate)
-----------------------------
Capturing a plan means reading operations, the laser-nest backing (live AND dead nests),
process-sheet step provenance and open material ties exactly the way the copy engine
does. Re-implementing that in SQL would be a SECOND copy implementation -- the drift this
design exists to prevent -- and a migration must not import app services. So existing
rows read NULL and are captured LAZILY by the application, the first time a person reads
or uses the template, inside that transaction and under a required audit row
(``work_order_template_service.ensure_plan_snapshot``). After rollout no template keeps
following its source: the first read or use freezes it.

Shape / compliance
------------------
- ``work_order_templates`` is an existing tenant table (TenantMixin non-null
  ``company_id``, RLS enabled by 087); this revision creates no table, so the ENABLE-RLS
  new-table convention does not apply, and it emits no RLS / ``REVOKE`` / role statement.
- Model lock-step: ``WorkOrderTemplate.plan_snapshot`` / ``.plan_captured_at`` /
  ``.plan_snapshot_version`` carry the identical types and nullability. No index (nothing
  filters on them in a hot path).

Idempotent and reversible
-------------------------
- Each column is guarded independently by ``_has_column`` (088 style), so over a
  ``create_all``-bootstrapped schema and on a re-run the upgrade emits nothing, and a
  partial schema recovers exactly what is missing.
- PostgreSQL: plain ``ALTER TABLE ... ADD COLUMN`` (metadata-only, nullable, no default)
  under ``SET LOCAL lock_timeout = '5s'``, handed back afterwards (precedent 114-135).
- ``--sql`` (offline) renders the canonical statements.

Downgrade is LOSSY
------------------
It drops the three columns, so every captured plan is lost and pre-136 code goes back to
following the source work order live. The audit rows written by save / refresh / backfill
still record each capture's summary. For a CODE rollback prefer a STAMP to
``135_operation_skipped`` -- the columns stay, pre-136 code ignores them, and a
re-upgrade is a guarded no-op that keeps every snapshot.

Revision id ``136_wo_template_plan_snapshot`` is 29 chars (<= 32,
``alembic_version.version_num``).
"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "136_wo_template_plan_snapshot"
down_revision = "135_operation_skipped"
branch_labels = None
depends_on = None

TABLE_NAME = "work_order_templates"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


def _columns() -> list[sa.Column]:
    """Fresh ``Column`` objects (a Column can belong to one table only)."""
    return [
        sa.Column("plan_snapshot", sa.JSON(), nullable=True),
        sa.Column("plan_captured_at", sa.DateTime(), nullable=True),
        sa.Column("plan_snapshot_version", sa.Integer(), nullable=True),
    ]


COLUMN_NAMES = tuple(column.name for column in _columns())


def _offline() -> bool:
    return bool(op.get_context().as_sql)


def _is_postgres() -> bool:
    return op.get_context().dialect.name == "postgresql"


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(table_name: str) -> bool:
    return _inspector().has_table(table_name)


def _has_column(table_name: str, column_name: str) -> bool:
    if not _has_table(table_name):
        return False
    return any(col["name"] == column_name for col in _inspector().get_columns(table_name))


def upgrade() -> None:
    offline = _offline()
    if not offline and not _has_table(TABLE_NAME):
        return  # no table at all: create_all builds the columns from the model

    columns = [column for column in _columns() if offline or not _has_column(TABLE_NAME, column.name)]
    if not columns:
        return  # the create_all bootstrap (or a re-run) already built every column

    postgres = _is_postgres()
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    with op.batch_alter_table(TABLE_NAME) as batch:
        for column in columns:
            batch.add_column(column)
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def downgrade() -> None:
    # LOSSY -- see the module docstring before running it.
    offline = _offline()
    columns = [name for name in COLUMN_NAMES if offline or _has_column(TABLE_NAME, name)]
    if not columns:
        return

    postgres = _is_postgres()
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    with op.batch_alter_table(TABLE_NAME) as batch:
        for name in reversed(columns):
            batch.drop_column(name)
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)
