"""Laser nest revisions: a revision letter on every nest plus an append-only replacement record

Revision ID: 138_laser_nest_revisions
Revises: 137_labor_ai
Create Date: 2026-12-08

Context
-------
A laser nest (one sheet program on a laser work order, or one nest inside a work order
template's captured plan) can be REPLACED -- the program was optimized, the material or the
part changed, the customer revised the drawing, or the first one was wrong. A replacement
is a change to a controlled production record (AS9100D 8.5.6 / 7.5.3), so it needs a
revision letter on the nest and a record of every change that can never be rewritten. This
revision is the schema half:

1. ``laser_nests.revision`` -- String(10), NOT NULL, ``server_default 'A'``. Every existing
   nest becomes revision ``A`` through the default (no ``UPDATE`` is issued: Postgres 11+
   stores the constant default in the catalog, SQLite's ``ADD COLUMN`` does the same).
2. ``laser_nest_revisions`` -- the append-only, tenant-scoped change record. One row per
   replacement, for either subject:

   - ``work_order_nest``: ``laser_nest_id`` set, ``template_id`` NULL;
   - ``template_nest``:   ``template_id`` + ``template_nest_key`` set, ``laser_nest_id`` NULL;

   enforced by ``ck_laser_nest_revisions_subject``. ``reason_code`` is a closed vocabulary
   (``ck_laser_nest_revisions_reason``), plain strings, never ``ALTER TYPE``.

   ``laser_nest_id`` and ``work_order_id`` deliberately carry NO foreign key: a nest-package
   re-import physically deletes the nests it replaces, and this record must outlive them
   (``work_order_number`` is snapshotted for the same reason, and ``cnc_number_at_replacement``
   -- String(100), NULL -- records the nest's CNC number at the moment of the replacement, so
   the matching rule reads it here and never from ``audit_log``). The other references are
   real, named FKs with no ``ON DELETE``: ``template_id`` (templates are soft-deleted, so the
   row never vanishes), ``old_document_id`` / ``new_document_id`` (a document a revision
   names cannot be hard-deleted out from under it), ``applied_from_revision_id`` (self) and
   ``created_by``. ``ON DELETE SET NULL`` would be an ``UPDATE`` the immutability trigger
   refuses, so none is declared.
3. PostgreSQL only: ``laser_nest_revisions_refuse_mutation()`` and two triggers --
   ``trg_laser_nest_revisions_no_update_delete`` (BEFORE UPDATE OR DELETE, FOR EACH ROW) and
   ``trg_laser_nest_revisions_no_truncate`` (BEFORE TRUNCATE, FOR EACH STATEMENT) -- the
   same posture as ``quote_nesting_revisions`` (``101``): the history is append-only at the
   database, not just in the service. SQLite gets no trigger (the test suite's per-test
   teardown deletes rows from every table).

Shape / compliance
------------------
- ``company_id`` is ``TenantMixin``'s shape: ``Integer``, FK ``companies.id`` (unnamed, as
  ``create_all`` emits it), NOT NULL, indexed as ``ix_laser_nest_revisions_company_id`` --
  the name ``index=True`` generates. Composite read indexes lead with ``company_id``.
- RLS / REVOKE and the trigger DDL run under the dialect check ONLY, never under a table
  guard (``create_all`` may build the table before this revision runs), and they are
  idempotent (``CREATE OR REPLACE FUNCTION``; ``DROP TRIGGER IF EXISTS`` then ``CREATE
  TRIGGER``). The Supabase roles are named only inside ``pg_roles`` existence checks.
  Deny-by-default with zero policies, like every table since ``059``; ``FROM PUBLIC`` too,
  per ``113``.
- Model lock-step: the ``LaserNestRevision`` model and ``LaserNest.revision`` carry the
  identical types, nullability, server defaults and constraint / index / FK / trigger names,
  and the model's ``after_create`` DDL emits the same Postgres statements.

Idempotent and reversible
-------------------------
- Every object is guarded independently (088 style): the table by ``_has_table``, each
  index by ``_has_index``, the column by ``_has_column``. Over a ``create_all``-bootstrapped
  schema and on a re-run the upgrade emits nothing but the idempotent RLS / REVOKE /
  trigger DDL.
- PostgreSQL: the ``ALTER TABLE laser_nests`` add/drop runs under ``SET LOCAL lock_timeout =
  '5s'``, handed back afterwards (precedent 114-137). The add is metadata-only (constant
  default), so the ACCESS EXCLUSIVE lock is held for milliseconds once acquired.
- ``--sql`` (offline) renders the canonical statements.

Downgrade is LOSSY
------------------
It drops the triggers and function, the table (every replacement record in it), then
``laser_nests.revision`` -- each guarded by existence. Every replacement's audit row
remains on the hash chain. For a CODE rollback prefer a STAMP to ``137_labor_ai``: pre-138
code ignores the extra column and table, and a re-upgrade is a guarded no-op that keeps
everything.

Revision id ``138_laser_nest_revisions`` is 24 chars (<= 32, ``alembic_version.version_num``).
"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "138_laser_nest_revisions"
down_revision = "137_labor_ai"
branch_labels = None
depends_on = None

NESTS = "laser_nests"
REVISIONS = "laser_nest_revisions"
REVISION_COLUMN = "revision"
CNC_NUMBER_COLUMN = "cnc_number_at_replacement"

FUNCTION = "laser_nest_revisions_refuse_mutation"
ROW_TRIGGER = "trg_laser_nest_revisions_no_update_delete"
TRUNCATE_TRIGGER = "trg_laser_nest_revisions_no_truncate"

SUBJECT_CHECK = (
    "(subject_type = 'work_order_nest' AND laser_nest_id IS NOT NULL AND template_id IS NULL) "
    "OR (subject_type = 'template_nest' AND template_id IS NOT NULL AND template_nest_key IS NOT NULL "
    "AND laser_nest_id IS NULL)"
)
REASON_CODES = (
    "program_optimized",
    "material_change",
    "part_change",
    "customer_revision",
    "error_correction",
    "other",
)
REASON_CHECK = "reason_code IN (" + ", ".join(f"'{code}'" for code in REASON_CODES) + ")"

INDEXES = (
    ("ix_laser_nest_revisions_company_id", ["company_id"]),
    ("ix_laser_nest_revisions_company_nest", ["company_id", "laser_nest_id", "created_at"]),
    ("ix_laser_nest_revisions_company_template", ["company_id", "template_id", "template_nest_key", "created_at"]),
    ("ix_laser_nest_revisions_company_work_order", ["company_id", "work_order_id"]),
)

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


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


def _revision_column() -> sa.Column:
    return sa.Column(REVISION_COLUMN, sa.String(length=10), nullable=False, server_default="A")


def _cnc_number_column() -> sa.Column:
    # The nest's CNC number at the moment of the replacement: the matching rule reads it
    # here and never from audit_log.
    return sa.Column(CNC_NUMBER_COLUMN, sa.String(length=100), nullable=True)


def _create_revisions_table() -> None:
    if _has_table(REVISIONS):
        # Guarded on its own: a database that ran an earlier build of this revision has the
        # table without it. Nullable, no default, no backfill. Online only: offline ``--sql``
        # emits it in the CREATE TABLE below.
        if not _has_column(REVISIONS, CNC_NUMBER_COLUMN):
            with op.batch_alter_table(REVISIONS) as batch:
                batch.add_column(_cnc_number_column())
        return
    op.create_table(
        REVISIONS,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("subject_type", sa.String(length=20), nullable=False),
        # NO foreign key (deliberate): a package re-import physically deletes nests.
        sa.Column("laser_nest_id", sa.Integer(), nullable=True),
        # NO foreign key (deliberate): the record outlives the work order row it names.
        sa.Column("work_order_id", sa.Integer(), nullable=True),
        sa.Column("work_order_number", sa.String(length=50), nullable=True),
        sa.Column(
            "template_id",
            sa.Integer(),
            sa.ForeignKey("work_order_templates.id", name="fk_laser_nest_revisions_template"),
            nullable=True,
        ),
        sa.Column("template_nest_key", sa.Integer(), nullable=True),
        sa.Column("nest_label", sa.String(length=255), nullable=False),
        _cnc_number_column(),
        sa.Column("previous_revision_label", sa.String(length=10), nullable=False),
        sa.Column("revision_label", sa.String(length=10), nullable=False),
        sa.Column("reason_code", sa.String(length=40), nullable=False),
        sa.Column("change_notes", sa.Text(), nullable=False),
        sa.Column("changed_fields", sa.JSON(), nullable=False),
        sa.Column(
            "old_document_id",
            sa.Integer(),
            sa.ForeignKey("documents.id", name="fk_laser_nest_revisions_old_document"),
            nullable=True,
        ),
        sa.Column(
            "new_document_id",
            sa.Integer(),
            sa.ForeignKey("documents.id", name="fk_laser_nest_revisions_new_document"),
            nullable=True,
        ),
        sa.Column(
            "applied_from_revision_id",
            sa.Integer(),
            sa.ForeignKey(f"{REVISIONS}.id", name="fk_laser_nest_revisions_applied_from"),
            nullable=True,
        ),
        sa.Column("runs_completed_at_replacement", sa.Float(), nullable=True),
        sa.Column("planned_runs_at_replacement", sa.Integer(), nullable=True),
        sa.Column("operation_status_at_replacement", sa.String(length=30), nullable=True),
        sa.Column("runs_started_acknowledged", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_by",
            sa.Integer(),
            sa.ForeignKey("users.id", name="fk_laser_nest_revisions_created_by"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(SUBJECT_CHECK, name="ck_laser_nest_revisions_subject"),
        sa.CheckConstraint(REASON_CHECK, name="ck_laser_nest_revisions_reason"),
    )


def _create_indexes() -> None:
    for name, columns in INDEXES:
        if _offline() or not _has_index(REVISIONS, name):
            op.create_index(name, REVISIONS, columns)


def _add_revision_column() -> None:
    offline = _offline()
    if not offline and not _has_table(NESTS):
        return  # no table at all: create_all builds the column from the model
    if not offline and _has_column(NESTS, REVISION_COLUMN):
        return  # the create_all bootstrap (or a re-run) already built it
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    with op.batch_alter_table(NESTS) as batch:
        batch.add_column(_revision_column())
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def _drop_revision_column() -> None:
    if not _offline() and not _has_column(NESTS, REVISION_COLUMN):
        return
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    with op.batch_alter_table(NESTS) as batch:
        batch.drop_column(REVISION_COLUMN)
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def _security_statements() -> tuple:
    return (
        f"ALTER TABLE {REVISIONS} ENABLE ROW LEVEL SECURITY",
        f"REVOKE ALL ON TABLE {REVISIONS} FROM PUBLIC",
        f"REVOKE ALL ON SEQUENCE {REVISIONS}_id_seq FROM PUBLIC",
        f"""DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE {REVISIONS} FROM anon;
        REVOKE ALL ON SEQUENCE {REVISIONS}_id_seq FROM anon;
      END IF;
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE {REVISIONS} FROM authenticated;
        REVOKE ALL ON SEQUENCE {REVISIONS}_id_seq FROM authenticated;
      END IF;
    END $$""",  # nosec B608 - module constants only, never input
    )


def _immutability_statements() -> tuple:
    return (
        f"""CREATE OR REPLACE FUNCTION {FUNCTION}() RETURNS TRIGGER
      LANGUAGE plpgsql SET search_path = '' AS $$ BEGIN
        RAISE EXCEPTION 'Laser nest revisions are immutable; record a new revision.' USING ERRCODE = '23514';
        RETURN NULL;
      END; $$""",
        f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {REVISIONS}",
        f"CREATE TRIGGER {ROW_TRIGGER} BEFORE UPDATE OR DELETE ON {REVISIONS} "
        f"FOR EACH ROW EXECUTE FUNCTION {FUNCTION}()",
        f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {REVISIONS}",
        f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON {REVISIONS} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {FUNCTION}()",
    )


def upgrade() -> None:
    _add_revision_column()
    _create_revisions_table()
    _create_indexes()
    # RLS / REVOKE / immutability triggers under the dialect check only -- never under a
    # table guard -- because create_all can build the table before this revision runs
    # (Postgres-only; every statement is idempotent).
    if _dialect() == "postgresql":
        for statement in _security_statements():
            op.execute(statement)
        for statement in _immutability_statements():
            op.execute(statement)


def downgrade() -> None:
    # LOSSY -- see the module docstring before running it.
    present = _offline() or _has_table(REVISIONS)
    if _dialect() == "postgresql":
        if present:
            op.execute(f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {REVISIONS}")
            op.execute(f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {REVISIONS}")
        op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}()")
    if present:
        op.drop_table(REVISIONS)  # its indexes go with it
    _drop_revision_column()
