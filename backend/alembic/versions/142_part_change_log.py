"""Part change log: part_change_entries + append-only part_change_events

Revision ID: 142_part_change_log
Revises: 141_wo_company_part_idx
Create Date: 2026-12-10

Context
-------
The unit change log (PR 4a of that plan) replaces the per-unit Excel workbook with two tenant
tables, written only by ``services/part_change_service.py``:

1. ``part_change_entries`` -- one recorded engineering change or floor suggestion against one part
   at one revision. Mutable through service verbs only (each writes an event + a REQUIRED audit
   row), never deleted. Columns and CHECKs are documented on the model
   (``app/models/part_change.py``). Named FKs, all with no ``ON DELETE`` except two declared
   ``SET NULL``: ``fk_part_change_entries_bom_item`` (BOM lines are physically deleted and copied
   with new ids; the ``find_number`` snapshot carries the meaning) and
   ``fk_part_change_entries_laser_nest`` (a nest-package re-import physically deletes nests).
   ``uq_part_change_entries_company_import_ref`` (company_id, import_source_ref) makes a workbook
   re-import write nothing; NULLs are distinct, so app-created rows never collide.
   ``uq_part_change_entries_company_request_key`` is a PARTIAL unique index on
   (company_id, request_key) WHERE request_key IS NOT NULL -- a create's idempotency key (a re-tap
   writes nothing) -- with ``ck_part_change_entries_request_key`` bounding its length to 8-80.
   ``component_revision`` snapshots the component's revision; ``component_part_revision_id`` is a
   plain named FK to the append-only ``part_revisions`` (``fk_part_change_entries_component_part_revision``).
2. ``part_change_events`` -- append-only, the ``part_revisions`` posture (``139``): on PostgreSQL
   ``part_change_events_refuse_mutation()`` and two triggers --
   ``trg_part_change_events_no_update_delete`` (BEFORE UPDATE OR DELETE, FOR EACH ROW) and
   ``trg_part_change_events_no_truncate`` (BEFORE TRUNCATE, FOR EACH STATEMENT). Every FK is named
   with no ``ON DELETE`` (a ``SET NULL`` would be an ``UPDATE`` the trigger refuses). SQLite gets
   no trigger (the test suite's per-test teardown deletes rows from every table).

Shape / compliance
------------------
- Both tables carry ``TenantMixin``'s ``company_id`` (Integer, unnamed FK ``companies.id`` as
  ``create_all`` emits it, NOT NULL, indexed ``ix_<table>_company_id``).
- RLS / REVOKE (both tables) and the trigger DDL run under the dialect check ONLY, never under a
  table guard (``create_all`` may build the tables before this revision runs), and are idempotent.
  The Supabase roles are named only inside ``pg_roles`` existence checks. Deny-by-default with
  zero policies; ``FROM PUBLIC`` too, per ``113``.
- Nothing here reads or writes a row. The ``audit_log`` chain is untouched.
- Model lock-step: ``PartChangeEntry`` / ``PartChangeEvent`` carry identical names, types,
  CHECK texts (frozen copies below, pinned equal by the migration test), indexes, FKs and DDL.

Idempotent and reversible
-------------------------
- Every object is guarded independently (``088`` style): each table, each index, the unique
  constraint, each CHECK and each named FK. Over a ``create_all``-bootstrapped schema and on a
  re-run the upgrade emits nothing but the idempotent RLS / REVOKE / trigger DDL.
- ``--sql`` (offline) has no database to inspect: it renders the canonical statements.

Downgrade is LOSSY
------------------
It drops the triggers and function, then ``part_change_events`` and ``part_change_entries`` (every
change-log row), each guarded by existence. The audit rows every verb wrote stay on the hash chain.
For a CODE rollback prefer a STAMP to ``141_wo_company_part_idx``: pre-142 code ignores the
tables, and a re-upgrade is a guarded no-op that keeps everything.

Locking / operations note
-------------------------
Two new, empty tables. The FKs take SHARE ROW EXCLUSIVE on their referenced tables (``parts``,
``bom_items``, ``laser_nests``, ``laser_nest_revisions``, ``part_revisions``, ``documents``, ``work_orders``,
``engineering_change_orders``, ``users``) for the instant of the CREATE; nothing is scanned.
``SET LOCAL lock_timeout = '5s'`` is taken around the DDL and handed back afterwards (precedent
``114``-``139``). Apply BEFORE (or with) the release that ships it.

Revision id ``142_part_change_log`` is 19 chars (<= 32, ``alembic_version.version_num``).
"""

from contextlib import contextmanager
from typing import Iterator, List, Optional, Tuple

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "142_part_change_log"
down_revision = "141_wo_company_part_idx"
branch_labels = None
depends_on = None

ENTRIES = "part_change_entries"
EVENTS = "part_change_events"

# Frozen copies of the CHECK texts in ``app.models.part_change`` (the migration test pins them equal).
ENTRY_CHECKS: Tuple[Tuple[str, str], ...] = (
    (
        "ck_part_change_entries_kind_status",
        "(kind = 'engineering_change' AND status IN ('recorded', 'verified', 'superseded', 'withdrawn', "
        "'needs_reconfirmation')) OR (kind = 'floor_suggestion' AND status IN ('open', 'under_review', "
        "'approved', 'rejected', 'implemented'))",
    ),
    ("ck_part_change_entries_scope", "scope IN ('all_units', 'this_unit_only')"),
    ("ck_part_change_entries_source", "source IN ('app', 'import', 'kiosk')"),
    ("ck_part_change_entries_implemented", "status <> 'implemented' OR implemented_by_entry_id IS NOT NULL"),
    ("ck_part_change_entries_unit_scope", "scope <> 'this_unit_only' OR unit_number IS NOT NULL"),
    (
        "ck_part_change_entries_verified",
        "status <> 'verified' OR source = 'import' OR "
        "(verified_by IS NOT NULL AND (verified_work_order_id IS NOT NULL OR verified_unit_number IS NOT NULL))",
    ),
    ("ck_part_change_entries_author", "author_id IS NOT NULL OR legacy_initials IS NOT NULL"),
    ("ck_part_change_entries_description", "length(trim(description)) > 0"),
    ("ck_part_change_entries_version", "version >= 1"),
    ("ck_part_change_entries_request_key", "request_key IS NULL OR length(request_key) BETWEEN 8 AND 80"),
)
EVENT_CHECKS: Tuple[Tuple[str, str], ...] = (
    (
        "ck_part_change_events_kind",
        "kind IN ('recorded', 'edited', 'status_changed', 'responded', 'verified', 'reconfirmed', "
        "'imported', 'withdrawn')",
    ),
    ("ck_part_change_events_actor", "actor_id IS NOT NULL OR legacy_initials IS NOT NULL"),
)

UNIQUE_IMPORT_REF = "uq_part_change_entries_company_import_ref"

# Partial unique index on the create's idempotency key (frozen copy of the model's predicate).
REQUEST_KEY_INDEX = "uq_part_change_entries_company_request_key"
REQUEST_KEY_COLUMNS = ["company_id", "request_key"]
REQUEST_KEY_PREDICATE = "request_key IS NOT NULL"

# (name, local column, referred table, ondelete)
ENTRY_FKS: Tuple[Tuple[str, str, str, Optional[str]], ...] = (
    ("fk_part_change_entries_part", "part_id", "parts", None),
    ("fk_part_change_entries_component_part", "component_part_id", "parts", None),
    ("fk_part_change_entries_component_part_revision", "component_part_revision_id", "part_revisions", None),
    ("fk_part_change_entries_bom_item", "bom_item_id", "bom_items", "SET NULL"),
    ("fk_part_change_entries_laser_nest", "laser_nest_id", "laser_nests", "SET NULL"),
    ("fk_part_change_entries_laser_nest_revision", "laser_nest_revision_id", "laser_nest_revisions", None),
    ("fk_part_change_entries_document", "document_id", "documents", None),
    ("fk_part_change_entries_work_order", "work_order_id", "work_orders", None),
    ("fk_part_change_entries_eco", "eco_id", "engineering_change_orders", None),
    ("fk_part_change_entries_implemented_by", "implemented_by_entry_id", ENTRIES, None),
    ("fk_part_change_entries_superseded_by", "superseded_by_entry_id", ENTRIES, None),
    ("fk_part_change_entries_author", "author_id", "users", None),
    ("fk_part_change_entries_verified_by", "verified_by", "users", None),
    ("fk_part_change_entries_verified_work_order", "verified_work_order_id", "work_orders", None),
    ("fk_part_change_entries_response_by", "response_by", "users", None),
    ("fk_part_change_entries_created_by", "created_by", "users", None),
    ("fk_part_change_entries_updated_by", "updated_by", "users", None),
)
EVENT_FKS: Tuple[Tuple[str, str, str, Optional[str]], ...] = (
    ("fk_part_change_events_entry", "entry_id", ENTRIES, None),
    ("fk_part_change_events_work_order", "work_order_id", "work_orders", None),
    ("fk_part_change_events_actor", "actor_id", "users", None),
)

ENTRY_INDEXES: Tuple[Tuple[str, List[str]], ...] = (
    ("ix_part_change_entries_company_id", ["company_id"]),
    ("ix_part_change_entries_company_part_rev", ["company_id", "part_id", "part_revision", "created_at", "id"]),
    ("ix_part_change_entries_company_status", ["company_id", "status"]),
    ("ix_part_change_entries_company_work_order", ["company_id", "work_order_id"]),
    ("ix_part_change_entries_company_document", ["company_id", "document_id"]),
)
EVENT_INDEXES: Tuple[Tuple[str, List[str]], ...] = (
    ("ix_part_change_events_company_id", ["company_id"]),
    ("ix_part_change_events_entry_created", ["entry_id", "created_at", "id"]),
)

FUNCTION = "part_change_events_refuse_mutation"
ROW_TRIGGER = "trg_part_change_events_no_update_delete"
TRUNCATE_TRIGGER = "trg_part_change_events_no_truncate"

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


def _fk(name: str, column: str, referred: str, ondelete: Optional[str]) -> sa.Column:
    return sa.Column(column, sa.Integer(), sa.ForeignKey(f"{referred}.id", name=name, ondelete=ondelete), nullable=True)


def _entry_fk_column(column: str) -> sa.Column:
    for name, local, referred, ondelete in ENTRY_FKS:
        if local == column:
            return _fk(name, local, referred, ondelete)
    raise KeyError(column)  # pragma: no cover - a typo in this module


def _create_entries_table() -> None:
    if _has_table(ENTRIES):
        return
    part = _entry_fk_column("part_id")
    part.nullable = False
    op.create_table(
        ENTRIES,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        part,
        sa.Column("part_revision", sa.String(length=20), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("find_number", sa.String(length=20), nullable=True),
        _entry_fk_column("component_part_id"),
        sa.Column("component_revision", sa.String(length=20), nullable=True),
        _entry_fk_column("component_part_revision_id"),
        _entry_fk_column("bom_item_id"),
        _entry_fk_column("laser_nest_id"),
        _entry_fk_column("laser_nest_revision_id"),
        _entry_fk_column("document_id"),
        _entry_fk_column("work_order_id"),
        sa.Column("unit_number", sa.String(length=50), nullable=True),
        _entry_fk_column("eco_id"),
        _entry_fk_column("implemented_by_entry_id"),
        _entry_fk_column("superseded_by_entry_id"),
        sa.Column("scope", sa.String(length=20), nullable=False),
        _entry_fk_column("author_id"),
        sa.Column("author_name", sa.String(length=255), nullable=True),
        sa.Column("legacy_initials", sa.String(length=20), nullable=True),
        sa.Column("occurred_on", sa.Date(), nullable=False),
        _entry_fk_column("verified_by"),
        sa.Column("verified_at", sa.DateTime(), nullable=True),
        _entry_fk_column("verified_work_order_id"),
        sa.Column("verified_unit_number", sa.String(length=50), nullable=True),
        sa.Column("response_text", sa.Text(), nullable=True),
        _entry_fk_column("response_by"),
        sa.Column("response_on", sa.Date(), nullable=True),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("import_source_ref", sa.String(length=200), nullable=True),
        sa.Column("request_key", sa.String(length=80), nullable=True),
        _entry_fk_column("created_by"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        _entry_fk_column("updated_by"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        *(sa.CheckConstraint(text, name=name) for name, text in ENTRY_CHECKS),
        sa.UniqueConstraint("company_id", "import_source_ref", name=UNIQUE_IMPORT_REF),
    )


def _create_events_table() -> None:
    if _has_table(EVENTS):
        return
    entry_name, entry_column, entry_table, _ = EVENT_FKS[0]
    op.create_table(
        EVENTS,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column(entry_column, sa.Integer(), sa.ForeignKey(f"{entry_table}.id", name=entry_name), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column("from_status", sa.String(length=30), nullable=True),
        sa.Column("to_status", sa.String(length=30), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("decision", sa.String(length=30), nullable=True),
        _fk(*EVENT_FKS[1]),
        sa.Column("unit_number", sa.String(length=50), nullable=True),
        _fk(*EVENT_FKS[2]),
        sa.Column("actor_name", sa.String(length=255), nullable=True),
        sa.Column("legacy_initials", sa.String(length=20), nullable=True),
        sa.Column("occurred_on", sa.Date(), nullable=True),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        *(sa.CheckConstraint(text, name=name) for name, text in EVENT_CHECKS),
    )


def _ensure_request_key_index() -> None:
    if _offline() or not _has_index(ENTRIES, REQUEST_KEY_INDEX):
        op.create_index(
            REQUEST_KEY_INDEX,
            ENTRIES,
            REQUEST_KEY_COLUMNS,
            unique=True,
            postgresql_where=sa.text(REQUEST_KEY_PREDICATE),
            sqlite_where=sa.text(REQUEST_KEY_PREDICATE),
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
        RAISE EXCEPTION 'Part change events are immutable; record a new event.' USING ERRCODE = '23514';
        RETURN NULL;
      END; $$""",
        f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {EVENTS}",
        f"CREATE TRIGGER {ROW_TRIGGER} BEFORE UPDATE OR DELETE ON {EVENTS} "
        f"FOR EACH ROW EXECUTE FUNCTION {FUNCTION}()",
        f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {EVENTS}",
        f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON {EVENTS} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {FUNCTION}()",
    )


def upgrade() -> None:
    with _lock_timeout():
        _create_entries_table()
        _ensure_constraints(ENTRIES, ENTRY_CHECKS, ENTRY_FKS, (UNIQUE_IMPORT_REF, ["company_id", "import_source_ref"]))
        _ensure_indexes(ENTRIES, ENTRY_INDEXES)
        _ensure_request_key_index()
        _create_events_table()
        _ensure_constraints(EVENTS, EVENT_CHECKS, EVENT_FKS)
        _ensure_indexes(EVENTS, EVENT_INDEXES)

    # RLS / REVOKE / immutability triggers under the dialect check only -- never under a table
    # guard -- because create_all can build the tables before this revision runs (Postgres-only;
    # every statement is idempotent).
    if _dialect() == "postgresql":
        for statement in _security_statements(ENTRIES) + _security_statements(EVENTS):
            op.execute(statement)
        for statement in _immutability_statements():
            op.execute(statement)


def downgrade() -> None:
    # LOSSY -- see the module docstring before running it.
    events_present = _offline() or _has_table(EVENTS)
    entries_present = _offline() or _has_table(ENTRIES)
    if _dialect() == "postgresql":
        if events_present:
            op.execute(f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {EVENTS}")
            op.execute(f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {EVENTS}")
        op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}()")
    with _lock_timeout():
        if events_present:
            op.drop_table(EVENTS)  # its indexes and constraints go with it
        if entries_present:
            op.drop_table(ENTRIES)
