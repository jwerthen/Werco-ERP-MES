"""Labor AI: settings, state + lease, learned time standards, decision ledger, and provenance columns

Revision ID: 137_labor_ai
Revises: 136_wo_template_plan_snapshot
Create Date: 2026-12-05

Context
-------
Owner rulings 2026-12-05 (``docs/LABOR_AI.md``): Labor AI -- a deterministic statistical
learner, not an LLM -- learns how long work takes from completed operations and their
labor, fills blank estimates, prompts operators about forgotten clocks, and (once an Admin
turns it on) approves plausible entries and closes forgotten clocks. This revision is the
schema half. It creates four tenant tables and adds nullable provenance columns to two
existing ones:

1. ``labor_ai_settings``   -- configuration (one row per company, written only by the audited
   PUT). NO ROW IS SEEDED: a missing row means the code defaults.
2. ``labor_ai_state``      -- bookkeeping + the per-company lease. Never audited.
3. ``labor_time_standards`` -- the learned cache (derived; physically replaced by each learn).
4. ``labor_ai_decisions``  -- the activity ledger; ``uq_labor_ai_decisions_entry_action_mode``
   is the never-twice guarantee for automatic actions. ``time_entry_id`` is a plain FK with
   no cascade (time entries are never physically deleted).
5. ``time_entries``: ``clock_out_source``, ``approval_source`` (String(20)),
   ``still_working_confirmed_at``, ``operator_stopped_confirmed_at`` (DateTime).
6. ``work_order_operations``: ``estimate_source`` (String(20)), ``estimate_filled_at``
   (DateTime), ``estimate_basis`` (String(300)).

Every added column is NULLABLE with no default and NO BACKFILL: NULL is the truthful
"before 137" state, and the code classifies such rows from evidence instead of guessing.
Plain strings, never ``ALTER TYPE``.

Shape / compliance
------------------
- Each new table carries ``TenantMixin``'s non-null, indexed ``company_id``; business keys
  are ``UniqueConstraint("company_id", ...)``.
- RLS / REVOKE for the four new tables runs under the dialect check only, never under a table
  guard (``create_all`` may build them before this revision runs), and names the Supabase
  roles only under a ``pg_roles`` existence check. The statements are identical to
  ``app/models/labor_ai.py::security_sql``. Deny-by-default with zero policies.
- Model lock-step: ``app/models/labor_ai.py``, ``TimeEntry`` (4 columns) and
  ``WorkOrderOperation`` (3 columns) carry the identical types, nullability, defaults and
  constraint / index / FK names.

Idempotent and reversible
-------------------------
- Every object is guarded independently (088 style): each table by ``_has_table``, each
  index by ``_has_index``, each column by ``_has_column``. Over a ``create_all``-bootstrapped
  schema and on a re-run the upgrade emits nothing but the idempotent RLS / REVOKE.
- PostgreSQL: the ``ALTER TABLE ... ADD COLUMN`` statements (metadata-only, nullable, no default) run
  under ``SET LOCAL lock_timeout = '5s'``, handed back afterwards (precedent 114-136).
- ``--sql`` (offline) renders the canonical statements.

Downgrade is LOSSY
------------------
It drops the four tables, the three operation columns and the four time-entry columns, each
guarded by existence. Lost: learned standards (recomputable by the next learn), the ledger
(every automatic action's audit row remains on the hash chain), estimate provenance and
prompt answers. For a CODE rollback prefer a STAMP to ``136_wo_template_plan_snapshot``:
pre-137 code ignores the extra columns and tables, and a re-upgrade is a guarded no-op that
keeps everything. The plan-snapshot schema is not touched, so templates captured after 137
stay valid on 136 code.

Revision id ``137_labor_ai`` is 12 chars (<= 32, ``alembic_version.version_num``).
"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "137_labor_ai"
down_revision = "136_wo_template_plan_snapshot"
branch_labels = None
depends_on = None

SETTINGS = "labor_ai_settings"
STATE = "labor_ai_state"
STANDARDS = "labor_time_standards"
DECISIONS = "labor_ai_decisions"
NEW_TABLES = (SETTINGS, STATE, STANDARDS, DECISIONS)

TIME_ENTRIES = "time_entries"
OPERATIONS = "work_order_operations"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


def _time_entry_columns() -> list:
    """Fresh ``Column`` objects (a Column can belong to one table only)."""
    return [
        sa.Column("clock_out_source", sa.String(length=20), nullable=True),
        sa.Column("approval_source", sa.String(length=20), nullable=True),
        sa.Column("still_working_confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("operator_stopped_confirmed_at", sa.DateTime(), nullable=True),
    ]


def _operation_columns() -> list:
    return [
        sa.Column("estimate_source", sa.String(length=20), nullable=True),
        sa.Column("estimate_filled_at", sa.DateTime(), nullable=True),
        sa.Column("estimate_basis", sa.String(length=300), nullable=True),
    ]


TIME_ENTRY_COLUMN_NAMES = tuple(column.name for column in _time_entry_columns())
OPERATION_COLUMN_NAMES = tuple(column.name for column in _operation_columns())


def _offline() -> bool:
    # ``--sql`` has no database to inspect: emit every statement.
    return bool(op.get_context().as_sql)


def _dialect() -> str:
    return op.get_context().dialect.name


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(table: str) -> bool:
    return not _offline() and _inspector().has_table(table)


def _has_column(table: str, column: str) -> bool:
    return _has_table(table) and any(col["name"] == column for col in _inspector().get_columns(table))


def _has_index(table: str, name: str) -> bool:
    if not _has_table(table):
        return False
    if _dialect() == "sqlite":
        found = op.get_bind().execute(
            sa.text("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = :name"), {"name": name}
        )
        return found.first() is not None
    return any(index["name"] == name for index in _inspector().get_indexes(table))


def _index(table: str, name: str, columns) -> None:
    if _offline() or not _has_index(table, name):
        op.create_index(name, table, columns)


def _company_id() -> sa.Column:
    return sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False)


def _create_settings() -> None:
    if not _has_table(SETTINGS):
        op.create_table(
            SETTINGS,
            sa.Column("id", sa.Integer(), primary_key=True),
            _company_id(),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
            sa.Column("operator_prompts", sa.Boolean(), nullable=False, server_default="true"),
            sa.Column("supervisor_alerts", sa.Boolean(), nullable=False, server_default="true"),
            sa.Column("fill_estimates", sa.Boolean(), nullable=False, server_default="true"),
            sa.Column("auto_approve", sa.Boolean(), nullable=False, server_default="false"),
            sa.Column("auto_close", sa.Boolean(), nullable=False, server_default="false"),
            sa.Column("single_job_work_center_ids", sa.JSON(), nullable=True),
            sa.Column("auto_close_grace_minutes", sa.Integer(), nullable=False, server_default="240"),
            sa.Column("still_working_hold_minutes", sa.Integer(), nullable=False, server_default="120"),
            sa.Column("auto_approve_after_hours", sa.Float(), nullable=False, server_default="24.0"),
            sa.Column("learning_break_windows", sa.JSON(), nullable=True),
            sa.Column("auto_close_enabled_at", sa.DateTime(), nullable=True),
            sa.Column(
                "updated_by",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_labor_ai_settings_updated_by"),
                nullable=True,
            ),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", name="uq_labor_ai_settings_company"),
            sa.CheckConstraint("version >= 1", name="ck_labor_ai_settings_version"),
            sa.CheckConstraint(
                "auto_close_grace_minutes >= 60 AND auto_close_grace_minutes <= 720",
                name="ck_labor_ai_settings_auto_close_grace_minutes",
            ),
            sa.CheckConstraint(
                "still_working_hold_minutes >= 15 AND still_working_hold_minutes <= 480",
                name="ck_labor_ai_settings_still_working_hold_minutes",
            ),
            sa.CheckConstraint(
                "auto_approve_after_hours >= 0 AND auto_approve_after_hours <= 168",
                name="ck_labor_ai_settings_auto_approve_after_hours",
            ),
        )
    _index(SETTINGS, "ix_labor_ai_settings_company_id", ["company_id"])


def _create_state() -> None:
    if not _has_table(STATE):
        op.create_table(
            STATE,
            sa.Column("id", sa.Integer(), primary_key=True),
            _company_id(),
            sa.Column("lease_until", sa.DateTime(), nullable=True),
            sa.Column("lease_token", sa.String(length=36), nullable=True),
            sa.Column("lease_holder", sa.String(length=20), nullable=True),
            sa.Column("last_learned_at", sa.DateTime(), nullable=True),
            sa.Column("last_learn_summary", sa.JSON(), nullable=True),
            sa.Column("last_sweep_at", sa.DateTime(), nullable=True),
            sa.Column("last_sweep_summary", sa.JSON(), nullable=True),
            sa.Column("learn_kind_params", sa.JSON(), nullable=True),
            sa.Column("alerted_entries", sa.JSON(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", name="uq_labor_ai_state_company"),
        )
    # Guarded on its own: a database that ran an earlier build of this revision has the table
    # without it (the per-entry open-clock digest bookkeeping). Online only: offline ``--sql``
    # already emitted it in the CREATE TABLE above.
    if not _offline():
        _add_columns(STATE, [sa.Column("alerted_entries", sa.JSON(), nullable=True)])
    _index(STATE, "ix_labor_ai_state_company_id", ["company_id"])


def _create_standards() -> None:
    if not _has_table(STANDARDS):
        op.create_table(
            STANDARDS,
            sa.Column("id", sa.Integer(), primary_key=True),
            _company_id(),
            sa.Column("key_kind", sa.String(length=30), nullable=False),
            sa.Column("key_text", sa.String(length=500), nullable=False),
            sa.Column("label", sa.String(length=300), nullable=False),
            sa.Column("unit", sa.String(length=10), nullable=False),
            sa.Column("basis", sa.String(length=10), nullable=False),
            sa.Column(
                "work_center_id",
                sa.Integer(),
                sa.ForeignKey("work_centers.id", ondelete="CASCADE", name="fk_labor_time_standards_work_center"),
                nullable=True,
            ),
            sa.Column(
                "part_id",
                sa.Integer(),
                sa.ForeignKey("parts.id", ondelete="CASCADE", name="fk_labor_time_standards_part"),
                nullable=True,
            ),
            sa.Column("operation_key", sa.String(length=60), nullable=True),
            sa.Column("cnc_number", sa.String(length=100), nullable=True),
            sa.Column("cnc_file_key", sa.String(length=255), nullable=True),
            sa.Column("material", sa.String(length=100), nullable=True),
            sa.Column("thickness", sa.String(length=50), nullable=True),
            sa.Column("sheet_size", sa.String(length=100), nullable=True),
            sa.Column("n_jobs", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("n_entries", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("n_setup_jobs", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("inconsistent", sa.Boolean(), nullable=False, server_default="false"),
            sa.Column("log_center", sa.Float(), nullable=True),
            sa.Column("log_spread", sa.Float(), nullable=True),
            sa.Column("post_log_mean", sa.Float(), nullable=True),
            sa.Column("pred_sigma", sa.Float(), nullable=True),
            sa.Column("hours_per_unit", sa.Float(), nullable=True),
            sa.Column("band_low_per_unit", sa.Float(), nullable=True),
            sa.Column("band_high_per_unit", sa.Float(), nullable=True),
            sa.Column("units_median", sa.Float(), nullable=True),
            sa.Column("setup_hours_median", sa.Float(), nullable=True),
            sa.Column("setup_p10", sa.Float(), nullable=True),
            sa.Column("setup_p90", sa.Float(), nullable=True),
            sa.Column("entry_hours_median", sa.Float(), nullable=True),
            sa.Column("entry_hours_p90", sa.Float(), nullable=True),
            sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
            sa.Column("parent_key_text", sa.String(length=500), nullable=True),
            sa.Column("samples", sa.JSON(), nullable=True),
            sa.Column("first_sample_at", sa.DateTime(), nullable=True),
            sa.Column("last_sample_at", sa.DateTime(), nullable=True),
            sa.Column("computed_at", sa.DateTime(), nullable=False),
            sa.Column("learner_version", sa.String(length=30), nullable=False),
            sa.UniqueConstraint("company_id", "key_kind", "key_text", name="uq_labor_time_standards_key"),
        )
    _index(STANDARDS, "ix_labor_time_standards_company_id", ["company_id"])
    _index(STANDARDS, "ix_labor_time_standards_company_wc", ["company_id", "work_center_id"])
    _index(STANDARDS, "ix_labor_time_standards_company_part", ["company_id", "part_id"])
    _index(STANDARDS, "ix_labor_time_standards_company_cnc", ["company_id", "cnc_number"])


def _create_decisions() -> None:
    if not _has_table(DECISIONS):
        op.create_table(
            DECISIONS,
            sa.Column("id", sa.Integer(), primary_key=True),
            _company_id(),
            sa.Column(
                "time_entry_id",
                sa.Integer(),
                sa.ForeignKey("time_entries.id", name="fk_labor_ai_decisions_time_entry"),
                nullable=False,
            ),
            sa.Column("action", sa.String(length=20), nullable=False),
            sa.Column("mode", sa.String(length=20), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("entry_version", sa.Integer(), nullable=False),
            sa.Column("proposed_clock_out", sa.DateTime(), nullable=True),
            sa.Column("lower_bound", sa.DateTime(), nullable=True),
            sa.Column("upper_bound", sa.DateTime(), nullable=True),
            sa.Column("anchor", sa.String(length=40), nullable=True),
            sa.Column("confidence", sa.Float(), nullable=False),
            sa.Column("reasons", sa.JSON(), nullable=False),
            sa.Column("explanation", sa.String(length=500), nullable=False),
            sa.Column("evidence", sa.JSON(), nullable=True),
            sa.Column("final_clock_out", sa.DateTime(), nullable=True),
            sa.Column("via_accept", sa.Boolean(), nullable=True),
            sa.Column(
                "resolved_by",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_labor_ai_decisions_resolved_by"),
                nullable=True,
            ),
            sa.Column("resolved_at", sa.DateTime(), nullable=True),
            sa.Column("trigger", sa.String(length=20), nullable=False),
            sa.Column(
                "triggered_by",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_labor_ai_decisions_triggered_by"),
                nullable=True,
            ),
            sa.Column("learner_version", sa.String(length=30), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "company_id", "time_entry_id", "action", "mode", name="uq_labor_ai_decisions_entry_action_mode"
            ),
            sa.CheckConstraint(
                "mode <> 'automatic' OR action IN ('close', 'approve')", name="ck_labor_ai_decisions_mode_action"
            ),
        )
    _index(DECISIONS, "ix_labor_ai_decisions_company_id", ["company_id"])
    _index(DECISIONS, "ix_labor_ai_decisions_company_created", ["company_id", "created_at"])
    _index(DECISIONS, "ix_labor_ai_decisions_time_entry", ["time_entry_id"])


def _add_columns(table: str, columns: list) -> None:
    offline = _offline()
    if not offline and not _has_table(table):
        return  # no table at all: create_all builds the columns from the model
    missing = [column for column in columns if offline or not _has_column(table, column.name)]
    if not missing:
        return  # the create_all bootstrap (or a re-run) already built every column
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    with op.batch_alter_table(table) as batch:
        for column in missing:
            batch.add_column(column)
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def _drop_columns(table: str, names: tuple) -> None:
    offline = _offline()
    present = [name for name in names if offline or _has_column(table, name)]
    if not present:
        return
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    with op.batch_alter_table(table) as batch:
        for name in reversed(present):
            batch.drop_column(name)
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def _security_statements(table: str) -> tuple:
    return (
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"REVOKE ALL ON TABLE {table} FROM PUBLIC",
        f"REVOKE ALL ON SEQUENCE {table}_id_seq FROM PUBLIC",
        f"""DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE {table} FROM anon;
        REVOKE ALL ON SEQUENCE {table}_id_seq FROM anon;
      END IF;
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE {table} FROM authenticated;
        REVOKE ALL ON SEQUENCE {table}_id_seq FROM authenticated;
      END IF;
    END $$""",  # nosec B608 - ``table`` is one of NEW_TABLES, never input
    )


def upgrade() -> None:
    _create_settings()
    _create_state()
    _create_standards()
    _create_decisions()
    _add_columns(TIME_ENTRIES, _time_entry_columns())
    _add_columns(OPERATIONS, _operation_columns())
    # RLS / REVOKE under the dialect check only -- never under a table guard -- because
    # create_all can build these tables before this revision runs (Postgres-only;
    # idempotent). Deny-by-default with zero policies, like every table since 059.
    if _dialect() == "postgresql":
        for table in NEW_TABLES:
            for statement in _security_statements(table):
                op.execute(statement)


def downgrade() -> None:
    # LOSSY -- see the module docstring before running it.
    # Tables FIRST, then columns: ``labor_ai_decisions.time_entry_id`` references
    # ``time_entries``, and on SQLite the column drop is a batch table RECREATE whose
    # ``DROP TABLE time_entries`` fails "FOREIGN KEY constraint failed" (PRAGMA foreign_keys=ON)
    # while any ledger row still points at it. Dropping the ledger first removes the reference.
    for table in reversed(NEW_TABLES):
        if _offline() or _has_table(table):
            op.drop_table(table)
    _drop_columns(OPERATIONS, OPERATION_COLUMN_NAMES)
    _drop_columns(TIME_ENTRIES, TIME_ENTRY_COLUMN_NAMES)
