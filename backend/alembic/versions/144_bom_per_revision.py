"""BOM per revision: per-company/part/revision unique, one active BOM per part, work-order BOM pin

Revision ID: 144_bom_per_revision
Revises: 143_laser_nest_parts
Create Date: 2026-12-11

Context
-------
PR 7a of the unit change log plan (D18). A part will be able to carry one BOM per customer
revision (the verbs that create a second one ship in 7b), so the schema stops saying "one BOM
per part" and starts saying "one BOM per (company, part, revision), at most one of them active":

1. ``boms.part_id``'s GLOBAL single-column unique goes. No migration ever created it --
   ``create_all`` did, from ``unique=True`` on the model -- so it has no name in our code: on
   PostgreSQL it is found through ``pg_constraint`` (a ``UNIQUE`` whose key is exactly
   ``part_id``; ``boms_part_id_key`` is the expected default name, but the catalog decides)
   and dropped ``IF EXISTS``; on SQLite it is unnamed and dropped inside a
   ``batch_alter_table`` with a ``naming_convention`` (alembic's documented recipe). Being
   global, it also let ANOTHER company's row occupy a part id's slot (``_flush_new_bom``'s flat
   400); the replacement is per company, so that defect goes with it.
2. ``uq_boms_company_part_revision`` -- ``UNIQUE (company_id, part_id, revision)``, a full
   constraint (no partial predicate: a soft-deleted revision keeps its label and is restored,
   not re-created -- the ``116`` stance for business keys). ``revision`` is nullable and NULLs
   are distinct; there is deliberately NO backfill of NULL labels (rewriting ``boms.revision``
   would edit released quality records with no audit row -- invariants 2 and 5).
3. ``uq_boms_company_part_active`` -- a PARTIAL unique index on ``(company_id, part_id) WHERE
   is_active``, declared for both dialects (``postgresql_where`` + ``sqlite_where``, the
   074/076/087 convention; a ``postgresql_where`` alone would degrade to a FULL unique on
   SQLite). The predicate is ``is_active`` alone, NOT ``... AND NOT is_deleted``: the two
   ``include_deleted=True`` resolver callers (backflush) must also see at most one row, and
   ``DELETE /bom/{id}`` already clears ``is_active`` with the tombstone, so the stricter
   predicate would buy nothing on any row a supported verb produces. A NULL ``is_active``
   falls out of the predicate and out of every ``is_active == True`` reader alike. This is
   what keeps every existing ``.first()`` "the active BOM" reader correct unchanged. The index
   is not deferrable (no partial index can be), so a verb that switches the active revision
   must clear the old row and flush BEFORE setting the new one (7b's activate verb).
4. ``work_orders.bom_id`` -- nullable, named FK ``fk_work_orders_bom_id`` to ``boms.id`` (no
   ``ON DELETE``: a BOM is soft-deleted, never physically), indexed ``ix_work_orders_bom_id``.
   The BOM a work order was BUILT from, stamped at every create door; readers go through
   ``work_orders.bom_for_work_order``. Existing rows stay NULL -- NULL means "follow the active
   BOM", exactly the pre-144 behavior -- and nothing here backfills them.

Upgrade needs no pre-flight: both new keys are LOOSER than the global unique they replace,
which already guarantees one row per part.

Shape / compliance
------------------
- No new table, so the RLS / REVOKE new-table convention does not apply (``boms`` and
  ``work_orders`` have had RLS since ``059``), and no Supabase role is named anywhere.
- Nothing here reads or writes a business row except the downgrade's refusal COUNT. The
  ``audit_log`` chain is untouched.
- Model lock-step: ``BOM.__table_args__`` declares the identical unique constraint and
  partial index (``app.models.bom.ACTIVE_BOM_PREDICATE`` is the frozen predicate text below,
  pinned equal by the migration test), and ``WorkOrder.bom_id`` the identical named FK +
  index, so the ``create_all`` bootstrap builds the same schema.

Idempotent and reversible
-------------------------
- Every object is guarded independently (``088`` style): the legacy unique (dropped only when
  present), the revision unique, the partial index, the pin column, its FK and its index. Over
  a ``create_all``-bootstrapped schema and on a re-run the upgrade emits nothing.
- SQLite rebuilds run under ``PRAGMA legacy_alter_table = ON`` (precedent ``139``), put back
  afterwards. PostgreSQL never rebuilds.
- ``--sql`` (offline) has no database to inspect: it renders the canonical statements (the
  legacy unique as ``boms_part_id_key``).

Downgrade
---------
REFUSES before any DDL when any ``part_id`` has more than one ``boms`` row -- any company,
deleted rows included, because the restored global unique counts them all. It names the
count, never a part. Otherwise it drops the pin index, FK and column (every pin is lost: a
re-upgrade brings the column back NULL, i.e. "follow the active BOM"), the partial index and
the revision unique, and restores the global unique (``boms_part_id_key`` on PostgreSQL, the
create_all default name; ``uq_boms_part_id`` on SQLite, which the upgrade's discovery finds
again). For a CODE rollback prefer a STAMP to ``143_laser_nest_parts``: pre-144 code ignores the
extra column and keys, and a re-upgrade is a guarded no-op that keeps every pin.

Locking / operations note
-------------------------
``ALTER TABLE boms`` (drop/add constraint) takes ACCESS EXCLUSIVE on a small table; the two
``boms`` keys build over it once. ``work_orders``: the column add is metadata-only (NULL);
the FK validates an all-NULL column and takes SHARE ROW EXCLUSIVE on ``work_orders`` and
``boms`` for that scan; the plain ``CREATE INDEX`` on an all-NULL column holds SHARE (blocks
work-order writes) for the instant of the build -- not ``CONCURRENTLY``, so the whole revision
stays one transaction; at this shop's work-order volume that is milliseconds.
``SET LOCAL lock_timeout = '5s'`` is taken around the DDL and handed back afterwards
(precedent ``114``-``143``), so a long transaction on either table fails the deploy fast
instead of queueing reads behind it. Apply BEFORE (or with) the release that ships it: new
code stamps and reads ``work_orders.bom_id``.

Revision id ``144_bom_per_revision`` is 20 chars (<= 32, ``alembic_version.version_num``).
"""

from contextlib import contextmanager
from typing import Iterator, List

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "144_bom_per_revision"
down_revision = "143_laser_nest_parts"
branch_labels = None
depends_on = None

BOMS = "boms"
PART_COLUMN = "part_id"
# The create_all default name of the global unique on PostgreSQL (``<table>_<column>_key``);
# used only offline and by the downgrade. The upgrade asks the catalog.
LEGACY_UNIQUE_POSTGRES = "boms_part_id_key"
# What ``LEGACY_NAMING_CONVENTION`` names the unnamed SQLite unique inside the batch, and the
# name the SQLite downgrade restores it under.
LEGACY_UNIQUE_SQLITE = "uq_boms_part_id"
LEGACY_NAMING_CONVENTION = {"uq": "uq_%(table_name)s_%(column_0_name)s"}

REVISION_UNIQUE = "uq_boms_company_part_revision"
REVISION_UNIQUE_COLUMNS = ["company_id", "part_id", "revision"]
ACTIVE_INDEX = "uq_boms_company_part_active"
ACTIVE_INDEX_COLUMNS = ["company_id", "part_id"]
# Frozen copy of ``app.models.bom.ACTIVE_BOM_PREDICATE`` (the migration test pins them equal).
ACTIVE_PREDICATE = "is_active"

WORK_ORDERS = "work_orders"
PIN_COLUMN = "bom_id"
PIN_FK = "fk_work_orders_bom_id"
PIN_INDEX = "ix_work_orders_bom_id"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"
LEGACY_ALTER_TABLE_PRAGMA = "PRAGMA legacy_alter_table"

# Every UNIQUE constraint on ``boms`` whose key is exactly ``part_id``, by the catalog's own name.
_LEGACY_UNIQUE_SQL = (
    "SELECT c.conname FROM pg_constraint c "
    "JOIN pg_class t ON t.oid = c.conrelid "
    "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attname = :column "
    "WHERE t.relname = :table AND c.contype = 'u' "
    "AND pg_catalog.pg_table_is_visible(t.oid) "
    "AND c.conkey = ARRAY[a.attnum]::smallint[] "
    "ORDER BY c.conname"
)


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
    return _has_table(table) and any(fk["name"] == name for fk in _inspector().get_foreign_keys(table))


def _has_unique(table: str, name: str) -> bool:
    return _has_table(table) and any(uq.get("name") == name for uq in _inspector().get_unique_constraints(table))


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


def _legacy_part_uniques() -> List[str]:
    """Names of the global single-column unique(s) on ``boms.part_id`` (online only).

    PostgreSQL: the catalog. SQLite: the inspector, an unnamed constraint reported under the
    name ``LEGACY_NAMING_CONVENTION`` gives it inside the batch.
    """
    if not _has_table(BOMS):
        return []
    if _dialect() == "postgresql":
        rows = op.get_bind().execute(sa.text(_LEGACY_UNIQUE_SQL), {"table": BOMS, "column": PART_COLUMN})
        return [row[0] for row in rows]
    return sorted(
        uq.get("name") or LEGACY_UNIQUE_SQLITE
        for uq in _inspector().get_unique_constraints(BOMS)
        if list(uq["column_names"]) == [PART_COLUMN]
    )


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
def _lock_timeout() -> Iterator[None]:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    yield
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def _quote(name: str) -> str:
    return op.get_context().dialect.identifier_preparer.quote(name)


# --- boms ---------------------------------------------------------------------------------


def _upgrade_boms() -> None:
    offline = _offline()
    if not offline and not _has_table(BOMS):
        return  # no table at all: create_all builds it from the model
    legacy = [LEGACY_UNIQUE_POSTGRES] if offline else _legacy_part_uniques()
    add_unique = offline or not _has_unique(BOMS, REVISION_UNIQUE)

    if _dialect() == "sqlite":
        if legacy or add_unique:
            with (
                _sqlite_rebuild_safe(),
                op.batch_alter_table(BOMS, naming_convention=LEGACY_NAMING_CONVENTION) as batch,
            ):
                for name in legacy:
                    batch.drop_constraint(name, type_="unique")
                if add_unique:
                    batch.create_unique_constraint(REVISION_UNIQUE, REVISION_UNIQUE_COLUMNS)
    else:
        for name in legacy:
            op.execute(f"ALTER TABLE {BOMS} DROP CONSTRAINT IF EXISTS {_quote(name)}")
        if add_unique:
            op.create_unique_constraint(REVISION_UNIQUE, BOMS, REVISION_UNIQUE_COLUMNS)

    if offline or not _has_index(BOMS, ACTIVE_INDEX):
        op.create_index(
            ACTIVE_INDEX,
            BOMS,
            ACTIVE_INDEX_COLUMNS,
            unique=True,
            postgresql_where=sa.text(ACTIVE_PREDICATE),
            sqlite_where=sa.text(ACTIVE_PREDICATE),
        )


def _refuse_parts_with_several_boms() -> None:
    """Raise before any DDL when the global ``boms.part_id`` unique could not be rebuilt."""
    part = sa.column(PART_COLUMN)
    shared = sa.select(part).select_from(sa.table(BOMS, part)).group_by(part).having(sa.func.count() > 1).subquery()
    count = op.get_bind().execute(sa.select(sa.func.count()).select_from(shared)).scalar()
    if count:
        raise RuntimeError(
            f"Cannot downgrade {revision}: {int(count)} part(s) have more than one {BOMS} row (a BOM per "
            "revision, deleted rows included), so the global unique on boms.part_id cannot be rebuilt. "
            "Resolve them first; this revision will not choose which BOM to delete. For a code rollback, "
            f"stamp to {down_revision} instead."
        )


def _downgrade_boms() -> None:
    offline = _offline()
    if not offline and not _has_table(BOMS):
        return
    if offline or _has_index(BOMS, ACTIVE_INDEX):
        # Before any batch: a SQLite rebuild re-creates every surviving index.
        op.drop_index(ACTIVE_INDEX, table_name=BOMS)
    drop_unique = offline or _has_unique(BOMS, REVISION_UNIQUE)
    add_legacy = offline or not _legacy_part_uniques()

    if _dialect() == "sqlite":
        if drop_unique or add_legacy:
            with _sqlite_rebuild_safe(), op.batch_alter_table(BOMS) as batch:
                if drop_unique:
                    batch.drop_constraint(REVISION_UNIQUE, type_="unique")
                if add_legacy:
                    batch.create_unique_constraint(LEGACY_UNIQUE_SQLITE, [PART_COLUMN])
    else:
        if drop_unique:
            op.drop_constraint(REVISION_UNIQUE, BOMS, type_="unique")
        if add_legacy:
            op.create_unique_constraint(LEGACY_UNIQUE_POSTGRES, BOMS, [PART_COLUMN])


# --- work_orders.bom_id -------------------------------------------------------------------


def _pin_column() -> sa.Column:
    return sa.Column(PIN_COLUMN, sa.Integer(), nullable=True)


def _upgrade_work_orders() -> None:
    offline = _offline()
    if not offline and not _has_table(WORK_ORDERS):
        return  # create_all builds it from the model
    add_column = offline or not _has_column(WORK_ORDERS, PIN_COLUMN)
    add_fk = offline or not _has_foreign_key(WORK_ORDERS, PIN_FK)
    if add_column or add_fk:
        with _sqlite_rebuild_safe(), op.batch_alter_table(WORK_ORDERS) as batch:
            if add_column:
                batch.add_column(_pin_column())
            if add_fk:
                batch.create_foreign_key(PIN_FK, BOMS, [PIN_COLUMN], ["id"])
    if offline or not _has_index(WORK_ORDERS, PIN_INDEX):
        op.create_index(PIN_INDEX, WORK_ORDERS, [PIN_COLUMN], unique=False)


def _downgrade_work_orders() -> None:
    offline = _offline()
    if offline or _has_index(WORK_ORDERS, PIN_INDEX):
        # Before the batch: a SQLite rebuild re-creates every surviving index.
        op.drop_index(PIN_INDEX, table_name=WORK_ORDERS)
    drop_fk = offline or _has_foreign_key(WORK_ORDERS, PIN_FK)
    drop_column = offline or _has_column(WORK_ORDERS, PIN_COLUMN)
    if drop_fk or drop_column:
        with _sqlite_rebuild_safe(), op.batch_alter_table(WORK_ORDERS) as batch:
            if drop_fk:
                batch.drop_constraint(PIN_FK, type_="foreignkey")
            if drop_column:
                batch.drop_column(PIN_COLUMN)


# --- entry points ------------------------------------------------------------------------


def upgrade() -> None:
    with _lock_timeout():
        _upgrade_boms()
        _upgrade_work_orders()


def downgrade() -> None:
    # The refusal runs before any DDL, so a refused downgrade leaves the schema untouched.
    if not _offline() and _has_table(BOMS):
        _refuse_parts_with_several_boms()
    with _lock_timeout():
        # Work orders first: the pin's FK references boms.
        _downgrade_work_orders()
        _downgrade_boms()
