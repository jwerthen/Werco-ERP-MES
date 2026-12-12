"""Part change log: carried copies (part_change_entries.carried_from_entry_id)

Revision ID: 146_part_change_carried_from
Revises: 145_part_same_as
Create Date: 2026-12-12

Context
-------
PR 10b of the unit change log plan: a recorded engineering change on one part can be carried, by
an explicit per-target action, to the other members of its same-as group (``145``). Each copy is a
new ``part_change_entries`` row born ``recorded`` on the sibling's unit, linked back to its source:

1. ``part_change_entries.carried_from_entry_id`` -- nullable Integer, the entry this row is a copy
   of. NULL on every existing row and on every entry that is not a copy (no backfill).
2. ``fk_part_change_entries_carried_from`` -- a PLAIN self-FK to ``part_change_entries.id`` with no
   ``ON DELETE`` (entries are never physically deleted), the precedent being the table's two
   existing self-FKs ``fk_part_change_entries_implemented_by`` / ``..._superseded_by``.
3. ``ck_part_change_entries_carried_from`` -- ``carried_from_entry_id IS NULL OR component_part_id
   IS NOT NULL``: a copy always names its BOM component. This is what makes the partial unique
   below exact on PostgreSQL, where NULLs are distinct.
4. ``uq_part_change_entries_company_carried_from`` -- a PARTIAL unique index on ``(company_id,
   carried_from_entry_id, component_part_id) WHERE carried_from_entry_id IS NOT NULL``, declared for
   both dialects (``postgresql_where`` + ``sqlite_where``; a ``postgresql_where`` alone would degrade
   to a FULL unique on SQLite). One copy of one source per component. It is the last-resort
   backstop behind the service's row locks, and it serves the ``carried_to`` reverse lookup.

The SQLite rebuild and the existing partial index
-------------------------------------------------
A SQLite ``batch_alter_table`` rebuild re-creates every surviving index from reflection, and the
table already carries the partial ``uq_part_change_entries_company_request_key`` (``142``). So on
SQLite that index is dropped (guarded) before the batch and re-created after it with ``142``'s
frozen columns and predicate, in upgrade and in downgrade -- a reflected copy could lose its
``WHERE`` and silently become a full unique. The rebuild runs under ``PRAGMA legacy_alter_table =
ON`` (precedent ``139`` / ``144``) because ``part_change_events`` references this table and the
table references itself twice. PostgreSQL never rebuilds; nothing there touches the request-key
index.

Shape / compliance
------------------
- No new table, so the RLS / REVOKE new-table convention does not apply (RLS has been enabled on
  ``part_change_entries`` since ``142`` and by the model's ``after_create``), and no Supabase role
  is named anywhere.
- Nothing here reads or writes a business row. ``part_change_events`` (append-only) and the
  ``audit_log`` chain are untouched.
- Model lock-step: ``PartChangeEntry`` declares the identical column, named FK, CHECK and partial
  index; ``app.models.part_change.CARRIED_FROM_PREDICATE`` / ``CARRIED_FROM_CHECK`` are pinned equal
  to the frozen copies below by the migration test.

Idempotent and reversible
-------------------------
- Every object is guarded independently (``088`` style): the column, the FK, the CHECK, the index.
  Over a ``create_all``-bootstrapped schema and on a re-run the upgrade emits nothing.
- ``--sql`` (offline) has no database to inspect: it renders the canonical statements.
- Downgrade drops the carried-from index first, then (SQLite: around the request-key index) the
  CHECK, FK and column. What is lost is the link column only: the copies stay as plain ``recorded``
  entries, and their ``recorded`` event snapshots (append-only) and audit rows keep
  ``carried_from_entry_id``. For a CODE rollback prefer a STAMP to ``145_part_same_as``: pre-146
  code ignores the column, and a re-upgrade is a guarded no-op that keeps every link.

Locking / operations note
-------------------------
The column add is metadata-only (NULL) but takes ACCESS EXCLUSIVE on ``part_change_entries``,
which (one transaction) is held from the ``ADD COLUMN`` onward until the migration commits -- reads
and writes of the table wait for it. The CHECK and the FK each scan the table to validate (every
row passes: the column is NULL), and the plain ``CREATE UNIQUE INDEX`` scans it too (the predicate
only limits which rows enter the index). Not ``CONCURRENTLY`` and not ``NOT VALID``, so the
revision stays one transaction; the table is small (if it ever grows large, ``NOT VALID`` +
``VALIDATE CONSTRAINT`` is the option). ``SET LOCAL lock_timeout = '5s'`` bounds lock ACQUISITION
only, and is reset to the session default afterwards (precedent ``114``-``145``). Apply BEFORE (or with) the release that ships it: new code reads the column.

Revision id ``146_part_change_carried_from`` is 28 chars (<= 32, ``alembic_version.version_num``).
"""

from contextlib import contextmanager
from typing import Iterator

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "146_part_change_carried_from"
down_revision = "145_part_same_as"
branch_labels = None
depends_on = None

ENTRIES = "part_change_entries"

COLUMN = "carried_from_entry_id"
FK = "fk_part_change_entries_carried_from"
CHECK = "ck_part_change_entries_carried_from"
# Frozen copy of ``app.models.part_change.CARRIED_FROM_CHECK`` (the migration test pins them equal).
CHECK_TEXT = "carried_from_entry_id IS NULL OR component_part_id IS NOT NULL"
INDEX = "uq_part_change_entries_company_carried_from"
INDEX_COLUMNS = ["company_id", "carried_from_entry_id", "component_part_id"]
# Frozen copy of ``app.models.part_change.CARRIED_FROM_PREDICATE``.
PREDICATE = "carried_from_entry_id IS NOT NULL"

# ``142``'s partial request-key index, frozen exactly as ``142`` creates it; re-created around the
# SQLite rebuild only.
REQUEST_KEY_INDEX = "uq_part_change_entries_company_request_key"
REQUEST_KEY_COLUMNS = ["company_id", "request_key"]
REQUEST_KEY_PREDICATE = "request_key IS NOT NULL"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"
LEGACY_ALTER_TABLE_PRAGMA = "PRAGMA legacy_alter_table"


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


def _has_foreign_key(table: str, name: str) -> bool:
    return _has_table(table) and any(fk.get("name") == name for fk in _inspector().get_foreign_keys(table))


def _has_check(table: str, name: str) -> bool:
    return _has_table(table) and any(ck.get("name") == name for ck in _inspector().get_check_constraints(table))


def _has_index(table: str, name: str) -> bool:
    if not _has_table(table):
        return False
    if _dialect() == "sqlite":
        # The stored DDL, not the inspector: it sees partial indexes on every SQLAlchemy version.
        row = (
            op.get_bind()
            .execute(sa.text("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = :name"), {"name": name})
            .first()
        )
        return row is not None
    return any(index["name"] == name for index in _inspector().get_indexes(table))


@contextmanager
def _sqlite_rebuild_safe() -> Iterator[None]:
    """Run a ``batch_alter_table`` under ``PRAGMA legacy_alter_table = ON`` on SQLite, then put the
    connection's previous value back. A no-op on every other dialect (PostgreSQL never rebuilds)."""
    if _dialect() != "sqlite":
        yield
        return
    previous = 0 if _offline() else op.get_bind().exec_driver_sql(LEGACY_ALTER_TABLE_PRAGMA).scalar()
    op.execute(f"{LEGACY_ALTER_TABLE_PRAGMA} = ON")
    try:
        yield
    finally:
        op.execute(f"{LEGACY_ALTER_TABLE_PRAGMA} = {'ON' if previous else 'OFF'}")


@contextmanager
def _request_key_index_set_aside() -> Iterator[None]:
    """On SQLite, drop ``142``'s partial request-key index around a table rebuild and re-create it
    from its frozen definition afterwards, so the rebuild cannot re-create it from reflection
    without its ``WHERE``. A no-op on every other dialect."""
    if _dialect() != "sqlite":
        yield
        return
    if _offline() or _has_index(ENTRIES, REQUEST_KEY_INDEX):
        op.drop_index(REQUEST_KEY_INDEX, table_name=ENTRIES)
    yield
    if _offline() or not _has_index(ENTRIES, REQUEST_KEY_INDEX):
        op.create_index(
            REQUEST_KEY_INDEX,
            ENTRIES,
            REQUEST_KEY_COLUMNS,
            unique=True,
            sqlite_where=sa.text(REQUEST_KEY_PREDICATE),
        )


@contextmanager
def _lock_timeout() -> Iterator[None]:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    yield
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def _ensure_carried_from_index() -> None:
    if _offline() or not _has_index(ENTRIES, INDEX):
        op.create_index(
            INDEX,
            ENTRIES,
            INDEX_COLUMNS,
            unique=True,
            postgresql_where=sa.text(PREDICATE),
            sqlite_where=sa.text(PREDICATE),
        )


def upgrade() -> None:
    offline = _offline()
    if not offline and not _has_table(ENTRIES):
        return  # no table at all: create_all builds it from the model
    add_column = offline or not _has_column(ENTRIES, COLUMN)
    add_fk = offline or not _has_foreign_key(ENTRIES, FK)
    add_check = offline or not _has_check(ENTRIES, CHECK)
    with _lock_timeout():
        if add_column or add_fk or add_check:
            with (
                _request_key_index_set_aside(),
                _sqlite_rebuild_safe(),
                op.batch_alter_table(ENTRIES) as batch,
            ):
                if add_column:
                    batch.add_column(sa.Column(COLUMN, sa.Integer(), nullable=True))
                if add_fk:
                    batch.create_foreign_key(FK, ENTRIES, [COLUMN], ["id"])
                if add_check:
                    batch.create_check_constraint(CHECK, sa.text(CHECK_TEXT))
        _ensure_carried_from_index()


def downgrade() -> None:
    offline = _offline()
    if not offline and not _has_table(ENTRIES):
        return
    with _lock_timeout():
        if offline or _has_index(ENTRIES, INDEX):
            # Before any batch: a SQLite rebuild re-creates every surviving index.
            op.drop_index(INDEX, table_name=ENTRIES)
        drop_check = offline or _has_check(ENTRIES, CHECK)
        drop_fk = offline or _has_foreign_key(ENTRIES, FK)
        drop_column = offline or _has_column(ENTRIES, COLUMN)
        if drop_check or drop_fk or drop_column:
            with (
                _request_key_index_set_aside(),
                _sqlite_rebuild_safe(),
                op.batch_alter_table(ENTRIES) as batch,
            ):
                if drop_check:
                    batch.drop_constraint(CHECK, type_="check")
                if drop_fk:
                    batch.drop_constraint(FK, type_="foreignkey")
                if drop_column:
                    batch.drop_column(COLUMN)
