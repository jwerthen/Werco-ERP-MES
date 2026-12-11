"""Laser nest parts: laser_nest_parts (the nest <-> part link) + append-only laser_nest_part_records

Revision ID: 143_laser_nest_parts
Revises: 142_part_change_log
Create Date: 2026-12-11

Context
-------
A laser nest report PDF prints a parts table: one row per DXF the program cuts. PR 6a of the
unit change log plan reads that table deterministically and ties each row to the unit BOM line
it cuts (by find number, exact and unique only). Two tenant tables hold it; columns, CHECKs and
the reasons behind each FK are documented on the models (``app/models/laser_nest_part.py``):

1. ``laser_nest_parts`` -- the live link, one row per parts-table row of a nest.
   ``part_id`` NULL is an unmatched row. ``fk_laser_nest_parts_laser_nest`` is ``ON DELETE
   CASCADE`` (a package re-import physically deletes nests; the ORM cascade covers SQLite) and
   ``fk_laser_nest_parts_bom_item`` is ``ON DELETE SET NULL`` (BOM lines are physically deleted;
   ``find_number`` snapshots what the row named). ``uq_laser_nest_parts_company_nest_row`` is
   ``UniqueConstraint(company_id, laser_nest_id, row_index)`` -- never a column ``unique=True``,
   and never on ``part_id`` (one part can be cut from two DXFs of one nest).
2. ``laser_nest_part_records`` -- append-only, the ``laser_nest_revisions`` posture (``138``):
   ``laser_nest_id`` / ``work_order_id`` are plain integers with snapshots, every other FK is named
   with no ``ON DELETE`` (``document_id`` included -- ``DELETE /documents/{id}`` refuses a document
   a record names), and on PostgreSQL ``laser_nest_part_records_refuse_mutation()`` plus two
   triggers -- ``trg_laser_nest_part_records_no_update_delete`` (BEFORE UPDATE OR DELETE, FOR EACH
   ROW) and ``trg_laser_nest_part_records_no_truncate`` (BEFORE TRUNCATE, FOR EACH STATEMENT).
   SQLite gets no trigger (the test suite's per-test teardown deletes rows from every table).

Shape / compliance
------------------
- Both tables carry ``TenantMixin``'s ``company_id`` (Integer, unnamed FK ``companies.id`` as
  ``create_all`` emits it, NOT NULL, indexed ``ix_<table>_company_id``).
- RLS / REVOKE (both tables) and the trigger DDL run under the dialect check ONLY, never under a
  table guard (``create_all`` may build the tables before this revision runs), and are idempotent.
  The Supabase roles are named only inside ``pg_roles`` existence checks. Deny-by-default with
  zero policies; ``FROM PUBLIC`` too, per ``113``.
- Nothing here reads or writes a row: both tables start empty (no backfill -- stored nest PDFs
  are re-read only through the planner-reviewed backfill of PR 6c). ``audit_log`` is untouched.
- Model lock-step: ``LaserNestPart`` / ``LaserNestPartRecord`` carry identical names, types, CHECK
  texts (frozen copies below, pinned equal by the migration test), indexes, FKs and DDL.

Idempotent and reversible
-------------------------
- Every object is guarded independently (``088`` style): each table, each index, the unique
  constraint, each CHECK and each named FK. Over a ``create_all``-bootstrapped schema and on a
  re-run the upgrade emits nothing but the idempotent RLS / REVOKE / trigger DDL.
- ``--sql`` (offline) has no database to inspect: it renders the canonical statements.

Downgrade is LOSSY
------------------
It drops the triggers and function, then ``laser_nest_part_records`` and ``laser_nest_parts``
(every link and every ledger row), each guarded by existence. The audit rows every write produced
stay on the hash chain. For a CODE rollback prefer a STAMP to ``142_part_change_log``: pre-143
code ignores both tables, and a re-upgrade is a guarded no-op that keeps everything. A rollback
deploy can also not read a template plan snapshot whose ``PlanLaserNest`` carries the new
``parts`` key (the snapshot models forbid unknown keys) -- re-capture those templates' plans, or
roll forward.

Locking / operations note
-------------------------
Two new, empty tables. The FKs take SHARE ROW EXCLUSIVE on their referenced tables
(``laser_nests``, ``parts``, ``bom_items``, ``documents``, ``users``) for the instant of the
CREATE; nothing is scanned. ``SET LOCAL lock_timeout = '5s'`` is taken around the DDL and handed
back afterwards (precedent ``114``-``142``). Apply BEFORE (or with) the release that ships it.

Revision id ``143_laser_nest_parts`` is 20 chars (<= 32, ``alembic_version.version_num``).
"""

from contextlib import contextmanager
from typing import Iterator, List, Optional, Tuple

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "143_laser_nest_parts"
down_revision = "142_part_change_log"
branch_labels = None
depends_on = None

PARTS = "laser_nest_parts"
RECORDS = "laser_nest_part_records"

# Frozen copies of the CHECK texts in ``app.models.laser_nest_part`` (the migration test pins them equal).
PART_CHECKS: Tuple[Tuple[str, str], ...] = (
    (
        "ck_laser_nest_parts_status",
        "(status = 'unmatched' AND part_id IS NULL) OR (status IN ('proposed', 'confirmed') AND part_id IS NOT NULL)",
    ),
    ("ck_laser_nest_parts_confirmed", "status <> 'confirmed' OR confirmed_at IS NOT NULL"),
    ("ck_laser_nest_parts_match_source", "match_source IN ('parsed', 'ai', 'manual', 'copied', 'backfill')"),
    ("ck_laser_nest_parts_version", "version >= 1"),
    ("ck_laser_nest_parts_row_index", "row_index >= 1"),
)
RECORD_CHECKS: Tuple[Tuple[str, str], ...] = (
    (
        "ck_laser_nest_part_records_event",
        "event IN ('confirmed', 'replaced', 'superseded_by_import', 'work_order_deleted')",
    ),
)

UNIQUE_NEST_ROW = ("uq_laser_nest_parts_company_nest_row", ["company_id", "laser_nest_id", "row_index"])

# (name, local column, referred table, ondelete)
PART_FKS: Tuple[Tuple[str, str, str, Optional[str]], ...] = (
    ("fk_laser_nest_parts_laser_nest", "laser_nest_id", "laser_nests", "CASCADE"),
    ("fk_laser_nest_parts_part", "part_id", "parts", None),
    ("fk_laser_nest_parts_unit_part", "unit_part_id", "parts", None),
    ("fk_laser_nest_parts_bom_item", "bom_item_id", "bom_items", "SET NULL"),
    ("fk_laser_nest_parts_confirmed_by", "confirmed_by", "users", None),
    ("fk_laser_nest_parts_created_by", "created_by", "users", None),
)
RECORD_FKS: Tuple[Tuple[str, str, str, Optional[str]], ...] = (
    ("fk_laser_nest_part_records_document", "document_id", "documents", None),
    ("fk_laser_nest_part_records_part", "part_id", "parts", None),
    ("fk_laser_nest_part_records_unit_part", "unit_part_id", "parts", None),
    ("fk_laser_nest_part_records_link_confirmed_by", "link_confirmed_by", "users", None),
    ("fk_laser_nest_part_records_created_by", "created_by", "users", None),
)

PART_INDEXES: Tuple[Tuple[str, List[str]], ...] = (
    ("ix_laser_nest_parts_company_id", ["company_id"]),
    ("ix_laser_nest_parts_laser_nest", ["laser_nest_id"]),
    ("ix_laser_nest_parts_company_part", ["company_id", "part_id"]),
    ("ix_laser_nest_parts_company_status", ["company_id", "status"]),
)
RECORD_INDEXES: Tuple[Tuple[str, List[str]], ...] = (
    ("ix_laser_nest_part_records_company_id", ["company_id"]),
    ("ix_laser_nest_part_records_company_part", ["company_id", "part_id", "created_at"]),
    ("ix_laser_nest_part_records_company_nest", ["company_id", "laser_nest_id"]),
    ("ix_laser_nest_part_records_company_work_order", ["company_id", "work_order_id"]),
)

FUNCTION = "laser_nest_part_records_refuse_mutation"
ROW_TRIGGER = "trg_laser_nest_part_records_no_update_delete"
TRUNCATE_TRIGGER = "trg_laser_nest_part_records_no_truncate"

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


def _has_index(table: str, name: str) -> bool:
    return _has_table(table) and any(index["name"] == name for index in _inspector().get_indexes(table))


def _has_unique(table: str, name: str) -> bool:
    return _has_table(table) and any(u.get("name") == name for u in _inspector().get_unique_constraints(table))


def _has_check(table: str, name: str) -> bool:
    return _has_table(table) and any(ck.get("name") == name for ck in _inspector().get_check_constraints(table))


def _has_foreign_key(table: str, name: str) -> bool:
    return _has_table(table) and any(fk.get("name") == name for fk in _inspector().get_foreign_keys(table))


@contextmanager
def _lock_timeout() -> Iterator[None]:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    yield
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def _fk_column(fks, column: str, *, nullable: bool = True) -> sa.Column:
    for name, local, referred, ondelete in fks:
        if local == column:
            return sa.Column(
                local, sa.Integer(), sa.ForeignKey(f"{referred}.id", name=name, ondelete=ondelete), nullable=nullable
            )
    raise KeyError(column)  # pragma: no cover - a typo in this module


def _create_parts_table() -> None:
    if _has_table(PARTS):
        return
    op.create_table(
        PARTS,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        _fk_column(PART_FKS, "laser_nest_id", nullable=False),
        sa.Column("row_index", sa.Integer(), nullable=False),
        _fk_column(PART_FKS, "part_id"),
        _fk_column(PART_FKS, "unit_part_id"),
        _fk_column(PART_FKS, "bom_item_id"),
        sa.Column("find_number", sa.String(length=20), nullable=True),
        sa.Column("find_flags", sa.JSON(), nullable=False),
        sa.Column("reference_raw", sa.String(length=255), nullable=False),
        sa.Column("sheet_qty", sa.Integer(), nullable=True),
        sa.Column("total_qty", sa.Integer(), nullable=True),
        sa.Column("missing_qty", sa.Integer(), nullable=True),
        sa.Column("runs_at_parse", sa.Integer(), nullable=True),
        sa.Column("stated_qty_per_unit", sa.Integer(), nullable=True),
        sa.Column("match_source", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        _fk_column(PART_FKS, "confirmed_by"),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        _fk_column(PART_FKS, "created_by"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        *(sa.CheckConstraint(text, name=name) for name, text in PART_CHECKS),
        sa.UniqueConstraint(*UNIQUE_NEST_ROW[1], name=UNIQUE_NEST_ROW[0]),
    )


def _create_records_table() -> None:
    if _has_table(RECORDS):
        return
    op.create_table(
        RECORDS,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("event", sa.String(length=30), nullable=False),
        # NO foreign key (deliberate): the record outlives the nest it names.
        sa.Column("laser_nest_id", sa.Integer(), nullable=True),
        # NO foreign key (deliberate): the record outlives the work order it names.
        sa.Column("work_order_id", sa.Integer(), nullable=True),
        sa.Column("work_order_number", sa.String(length=50), nullable=True),
        sa.Column("unit_number", sa.String(length=50), nullable=True),
        sa.Column("cnc_number", sa.String(length=100), nullable=True),
        sa.Column("nest_label", sa.String(length=255), nullable=False),
        sa.Column("nest_revision_label", sa.String(length=10), nullable=True),
        _fk_column(RECORD_FKS, "document_id"),
        _fk_column(RECORD_FKS, "part_id", nullable=False),
        _fk_column(RECORD_FKS, "unit_part_id"),
        sa.Column("find_number", sa.String(length=20), nullable=True),
        sa.Column("reference_raw", sa.String(length=255), nullable=True),
        sa.Column("sheet_qty", sa.Integer(), nullable=True),
        sa.Column("total_qty", sa.Integer(), nullable=True),
        sa.Column("missing_qty", sa.Integer(), nullable=True),
        sa.Column("planned_runs", sa.Integer(), nullable=True),
        sa.Column("completed_runs", sa.Float(), nullable=True),
        _fk_column(RECORD_FKS, "link_confirmed_by"),
        sa.Column("link_confirmed_at", sa.DateTime(), nullable=True),
        _fk_column(RECORD_FKS, "created_by"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        *(sa.CheckConstraint(text, name=name) for name, text in RECORD_CHECKS),
    )


def _ensure_indexes(table: str, indexes) -> None:
    for name, columns in indexes:
        if _offline() or not _has_index(table, name):
            op.create_index(name, table, columns)


def _ensure_constraints(table: str, checks, fks, unique: Optional[Tuple[str, List[str]]] = None) -> None:
    """Add any CHECK / FK / unique missing from an existing table (each guarded on its own, ``088`` style).

    Online only: offline the CREATE TABLE above rendered every constraint inline.
    """
    if _offline() or not _has_table(table):
        return
    missing_checks = [(name, text) for name, text in checks if not _has_check(table, name)]
    missing_fks = [fk for fk in fks if not _has_foreign_key(table, fk[0])]
    add_unique = unique is not None and not _has_unique(table, unique[0])
    if not (missing_checks or missing_fks or add_unique):
        return
    with op.batch_alter_table(table) as batch:
        for name, text in missing_checks:
            batch.create_check_constraint(name, sa.text(text))
        for name, local, referred, ondelete in missing_fks:
            batch.create_foreign_key(name, referred, [local], ["id"], ondelete=ondelete)
        if add_unique and unique is not None:
            batch.create_unique_constraint(unique[0], unique[1])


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
    END $$""",  # nosec B608 - module constants only, never input
    )


def _immutability_statements() -> tuple:
    return (
        f"""CREATE OR REPLACE FUNCTION {FUNCTION}() RETURNS TRIGGER
      LANGUAGE plpgsql SET search_path = '' AS $$ BEGIN
        RAISE EXCEPTION 'Laser nest part records are immutable; record a new event.' USING ERRCODE = '23514';
        RETURN NULL;
      END; $$""",
        f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {RECORDS}",
        f"CREATE TRIGGER {ROW_TRIGGER} BEFORE UPDATE OR DELETE ON {RECORDS} "
        f"FOR EACH ROW EXECUTE FUNCTION {FUNCTION}()",
        f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {RECORDS}",
        f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON {RECORDS} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {FUNCTION}()",
    )


def upgrade() -> None:
    with _lock_timeout():
        _create_parts_table()
        _ensure_constraints(PARTS, PART_CHECKS, PART_FKS, UNIQUE_NEST_ROW)
        _ensure_indexes(PARTS, PART_INDEXES)
        _create_records_table()
        _ensure_constraints(RECORDS, RECORD_CHECKS, RECORD_FKS)
        _ensure_indexes(RECORDS, RECORD_INDEXES)

    # RLS / REVOKE / immutability triggers under the dialect check only -- never under a table
    # guard -- because create_all can build the tables before this revision runs (Postgres-only;
    # every statement is idempotent).
    if _dialect() == "postgresql":
        for statement in _security_statements(PARTS) + _security_statements(RECORDS):
            op.execute(statement)
        for statement in _immutability_statements():
            op.execute(statement)


def downgrade() -> None:
    # LOSSY -- see the module docstring before running it.
    records_present = _offline() or _has_table(RECORDS)
    parts_present = _offline() or _has_table(PARTS)
    if _dialect() == "postgresql":
        if records_present:
            op.execute(f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {RECORDS}")
            op.execute(f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {RECORDS}")
        op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}()")
    with _lock_timeout():
        if records_present:
            op.drop_table(RECORDS)  # its indexes and constraints go with it
        if parts_present:
            op.drop_table(PARTS)
