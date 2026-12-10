"""Part revision history, part -> customer link, BOM line sourcing / splice group, per-company ECO numbers, CAD document type

Revision ID: 139_part_revisions_customer_bom
Revises: 138_laser_nest_revisions
Create Date: 2026-12-10

Context
-------
The data foundation for the unit change log (PR 1 of that plan). Five independent pieces:

1. ``part_revisions`` -- the append-only, tenant-scoped history of a part's revision labels.
   One row per revision the part has been at, written only by
   ``services/part_revision_service.bump_part_revision`` (which also writes a lazy SEED row for
   the revision a part already carried on its first bump -- there is NO backfill here).
   Columns: ``part_id`` (FK ``fk_part_revisions_part``), ``revision`` / ``previous_revision``
   String(20), ``effective_at``, ``reason`` Text NOT NULL, ``source_document_id`` (FK
   ``fk_part_revisions_source_document`` -> documents), ``eco_id`` (FK ``fk_part_revisions_eco``
   -> engineering_change_orders), ``created_by`` (FK ``fk_part_revisions_created_by``),
   ``created_at``, and ``uq_part_revisions_company_part_revision`` (company_id, part_id,
   revision). Every FK is named with no ``ON DELETE``: ``ON DELETE SET NULL`` would be an
   ``UPDATE`` the immutability trigger refuses.
2. PostgreSQL only: ``part_revisions_refuse_mutation()`` and two triggers --
   ``trg_part_revisions_no_update_delete`` (BEFORE UPDATE OR DELETE, FOR EACH ROW) and
   ``trg_part_revisions_no_truncate`` (BEFORE TRUNCATE, FOR EACH STATEMENT) -- the posture of
   ``laser_nest_revisions`` (``138``) and ``quote_nesting_revisions`` (``101``). SQLite gets no
   trigger (the test suite's per-test teardown deletes rows from every table).
3. ``parts.customer_id`` -- nullable Integer, FK ``fk_parts_customer_id`` -> customers, index
   ``ix_parts_customer_id``. ``parts.customer_name`` stays as the display snapshot. NO backfill:
   linking an existing part is a person's audited ``PUT``.
4. ``bom_items.sourcing`` -- String(20) NOT NULL, ``server_default 'in_house'``, CHECK
   ``ck_bom_items_sourcing`` IN (in_house, outsourced, customer_supplied); and
   ``bom_items.splice_group`` -- String(20), nullable. Every existing line reads ``in_house``
   through the constant default (no ``UPDATE``).
5. ``engineering_change_orders.eco_number`` -- the global unique becomes
   ``uq_engineering_change_orders_company_eco_number`` (company_id, eco_number), keeping a
   plain ``ix_engineering_change_orders_eco_number`` lookup index: the ``115`` / ``116`` shape.
   ECO numbers are minted per company (``ECO-YYYYMMDD-NNN``), so a second company's first ECO
   of a day would otherwise collide on the global index and 500. Both legacy storage shapes are
   handled: ``create_all`` (and ``024``'s ``create_table``, which emits the same thing) builds
   ``eco_number unique=True, index=True`` as a UNIQUE INDEX ``ix_engineering_change_orders_eco_number``;
   any NAMED single-column unique CONSTRAINT on the column (e.g. Postgres's
   ``engineering_change_orders_eco_number_key``) is dropped too, probed by reflection.
6. ``documenttype`` gains the label ``'CAD'`` (PostgreSQL only). ``documents.document_type`` is
   ``SQLEnum(DocumentType)`` with no ``values_callable``, so the NATIVE type ``documenttype``
   (lower-cased class name) stores the member NAME -- the labels ``create_all`` built on prod are
   ``'DRAWING'`` .. ``'OTHER'`` -- and SQLAlchemy writes ``'CAD'`` for ``DocumentType.CAD``, so
   that is the label added (the ``066`` analysis; ``047`` / ``052`` added lowercase labels, which
   SQLAlchemy never writes, and never ran on prod, which was stamped at ``058``). SQLite has no
   native enum: the column is a non-constrained VARCHAR whose length (the longest NAME) is
   unchanged, so nothing is emitted there.

Shape / compliance
------------------
- ``part_revisions.company_id`` is ``TenantMixin``'s shape: Integer, FK ``companies.id``
  (unnamed, as ``create_all`` emits it), NOT NULL, indexed ``ix_part_revisions_company_id``.
- ``part_revisions`` RLS / REVOKE and the trigger DDL run under the dialect check ONLY, never
  under a table guard (``create_all`` may build the table before this revision runs), and they
  are idempotent (``CREATE OR REPLACE FUNCTION``; ``DROP TRIGGER IF EXISTS`` then ``CREATE
  TRIGGER``). The Supabase roles are named only inside ``pg_roles`` existence checks.
  Deny-by-default with zero policies; ``FROM PUBLIC`` too, per ``113``.
- The three altered tables have had RLS since ``059``; existing grants cover new columns.
- Nothing here reads or writes a row except the ECO downgrade's duplicate count. The
  ``audit_log`` chain is untouched; no soft-delete column is touched.
- Model lock-step: ``PartRevision`` (``app/models/part_revision.py``), ``Part.customer_id``,
  ``BOMItem.sourcing`` / ``.splice_group`` / ``ck_bom_items_sourcing`` (the CHECK text built
  from ``BOM_SOURCING_CHECK``), ``EngineeringChangeOrder``'s ``__table_args__`` and
  ``DocumentType.CAD`` (declared LAST, so ``create_all`` orders the labels as ``ADD VALUE``
  appends them) carry identical names, types, defaults and DDL.

Idempotent and reversible
-------------------------
- Every object is guarded independently (``088`` style): the table, each column, each named FK,
  each CHECK, each index and each unique constraint. Over a ``create_all``-bootstrapped schema
  and on a re-run the upgrade emits nothing but the idempotent RLS / REVOKE / trigger DDL and
  the ``ADD VALUE IF NOT EXISTS``.
- ``parts`` / ``bom_items`` / ``engineering_change_orders`` changes run in batch mode: plain
  ``ALTER TABLE`` on PostgreSQL; a table rebuild on SQLite (it cannot add an FK or CHECK in
  place), under ``PRAGMA legacy_alter_table = ON`` (precedent ``129``) because ``104``'s
  ``tr_stock_observation_insert`` trigger body reads ``parts``. The pragma is connection-scoped
  and put back afterwards. PostgreSQL never rebuilds.
- The ``ALTER TYPE`` runs FIRST, inside ``autocommit_block()`` (precedent ``047`` / ``052`` /
  ``066``): a value added inside a transaction cannot be used until it commits. Running it
  first means everything after it in this revision stays one transaction; a later failure
  leaves only the (harmless, unused) label behind, and a re-run is an ``IF NOT EXISTS`` no-op.
  It is skipped when no ``documenttype`` type exists (online only).
- ``--sql`` (offline) has no database to inspect: it renders the canonical statements.

Downgrade is LOSSY
------------------
It drops the triggers and function, ``part_revisions`` (every revision history row in it),
``parts.customer_id`` (every customer link), ``bom_items.sourcing`` / ``splice_group``, and
restores the global ECO unique -- each guarded by existence. The ECO step REFUSES before any
DDL when two rows share an ``eco_number`` (two companies may now hold the same number); it names
the count, never the values. The ``'CAD'`` label stays in the Postgres enum (an enum value cannot
be dropped without rebuilding the type; same stance as ``002`` .. ``066``) -- harmless while
unused, but a ``cad`` document written meanwhile keeps it. Every bump's audit row remains on the
hash chain. For a CODE rollback prefer a STAMP to ``138_laser_nest_revisions``: pre-139 code
ignores the extra table and columns (its BOM inserts satisfy the NOT NULL through the server
default), and a re-upgrade is a guarded no-op that keeps everything.

Locking / operations note
-------------------------
PostgreSQL ``ALTER TABLE`` on ``parts``, ``bom_items`` and ``engineering_change_orders`` take
ACCESS EXCLUSIVE locks, held until the deploy commits. The column adds are metadata-only (NULL,
or a constant default); the FK on ``parts.customer_id`` validates an all-NULL column and takes
SHARE ROW EXCLUSIVE on ``customers``; the sourcing CHECK scans ``bom_items`` once (every row is
``'in_house'``); the ECO unique builds over a small register. ``SET LOCAL lock_timeout = '5s'``
is taken when there is table DDL, and handed back afterwards (precedent ``114``-``138``), so a
long transaction on one of these tables fails the deploy fast instead of queueing reads behind
it. Apply BEFORE (or with) the release that ships it: new code reads every new object.

Revision id ``139_part_revisions_customer_bom`` is 31 chars (<= 32, ``alembic_version.version_num``).
"""

from contextlib import contextmanager
from typing import Dict, Iterator, List, Optional

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "139_part_revisions_customer_bom"
down_revision = "138_laser_nest_revisions"
branch_labels = None
depends_on = None

# --- part_revisions ----------------------------------------------------------------------
REVISIONS = "part_revisions"
UNIQUE_REVISION = "uq_part_revisions_company_part_revision"
REVISION_INDEXES = (("ix_part_revisions_company_id", ["company_id"]),)

FUNCTION = "part_revisions_refuse_mutation"
ROW_TRIGGER = "trg_part_revisions_no_update_delete"
TRUNCATE_TRIGGER = "trg_part_revisions_no_truncate"

# --- parts.customer_id -------------------------------------------------------------------
PARTS = "parts"
CUSTOMER_COLUMN = "customer_id"
CUSTOMER_FK = "fk_parts_customer_id"
CUSTOMER_INDEX = "ix_parts_customer_id"

# --- bom_items ---------------------------------------------------------------------------
BOM_ITEMS = "bom_items"
SOURCING_COLUMN = "sourcing"
SPLICE_COLUMN = "splice_group"
SOURCING_CHECK_NAME = "ck_bom_items_sourcing"
# Frozen copy of ``app.models.bom.BOM_SOURCING_CHECK`` (the migration test pins them equal).
SOURCING_CHECK = "sourcing IN ('in_house', 'outsourced', 'customer_supplied')"
# The plain string the model declares, never ``sa.text`` (the fresh-bootstrap diff compares it).
SOURCING_DEFAULT = "in_house"

# --- engineering_change_orders -----------------------------------------------------------
ECOS = "engineering_change_orders"
ECO_COLUMN = "eco_number"
ECO_INDEX = "ix_engineering_change_orders_eco_number"
ECO_UNIQUE = "uq_engineering_change_orders_company_eco_number"

# --- documenttype ------------------------------------------------------------------------
ENUM_TYPE_NAME = "documenttype"
NEW_ENUM_LABEL = "CAD"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"
# SQLite only: lets a batch rebuild's drop + rename survive a trigger whose body names the table
# (104's ``tr_stock_observation_insert`` reads ``parts``). See the module docstring.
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
    return _has_table(table) and any(fk["name"] == name for fk in _inspector().get_foreign_keys(table))


def _has_check(table: str, name: str) -> bool:
    return _has_table(table) and any(ck["name"] == name for ck in _inspector().get_check_constraints(table))


def _unique_constraints(table: str) -> Dict[str, List[str]]:
    """Named unique constraints on ``table`` -> their column list."""
    if not _has_table(table):
        return {}
    return {
        constraint["name"]: list(constraint["column_names"])
        for constraint in _inspector().get_unique_constraints(table)
        if constraint.get("name")
    }


def _index_state(table: str, name: str) -> Optional[bool]:
    """``None`` when the index is absent, otherwise whether it is UNIQUE."""
    if not _has_table(table):
        return None
    if _dialect() == "sqlite":
        row = (
            op.get_bind()
            .execute(sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :name"), {"name": name})
            .first()
        )
        if row is None:
            return None
        return bool(row[0]) and row[0].lstrip().upper().startswith("CREATE UNIQUE")
    for index in _inspector().get_indexes(table):
        if index["name"] == name:
            return bool(index.get("unique"))
    return None


def _has_index(table: str, name: str) -> bool:
    return _index_state(table, name) is not None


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


# --- documenttype ------------------------------------------------------------------------


def _documenttype_exists() -> bool:
    if _offline():
        return True
    found = op.get_bind().execute(sa.text("SELECT 1 FROM pg_type WHERE typname = :name"), {"name": ENUM_TYPE_NAME})
    return found.first() is not None


def _add_cad_document_type() -> None:
    if _dialect() != "postgresql" or not _documenttype_exists():
        return
    # ALTER TYPE ... ADD VALUE outside the migration transaction (autocommit); IF NOT EXISTS
    # keeps it idempotent. Module constants only, never input.
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TYPE {ENUM_TYPE_NAME} ADD VALUE IF NOT EXISTS '{NEW_ENUM_LABEL}'")


# --- part_revisions ----------------------------------------------------------------------


def _create_revisions_table() -> None:
    if _has_table(REVISIONS):
        return
    op.create_table(
        REVISIONS,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("part_id", sa.Integer(), sa.ForeignKey("parts.id", name="fk_part_revisions_part"), nullable=False),
        sa.Column("revision", sa.String(length=20), nullable=False),
        sa.Column("previous_revision", sa.String(length=20), nullable=True),
        sa.Column("effective_at", sa.DateTime(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "source_document_id",
            sa.Integer(),
            sa.ForeignKey("documents.id", name="fk_part_revisions_source_document"),
            nullable=True,
        ),
        sa.Column(
            "eco_id",
            sa.Integer(),
            sa.ForeignKey("engineering_change_orders.id", name="fk_part_revisions_eco"),
            nullable=True,
        ),
        sa.Column(
            "created_by",
            sa.Integer(),
            sa.ForeignKey("users.id", name="fk_part_revisions_created_by"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("company_id", "part_id", "revision", name=UNIQUE_REVISION),
    )


def _create_revision_indexes() -> None:
    for name, columns in REVISION_INDEXES:
        if _offline() or not _has_index(REVISIONS, name):
            op.create_index(name, REVISIONS, columns)


def _revisions_unique_missing() -> bool:
    # Guarded on its own: a table built by an earlier draft (or by hand) without the key.
    return not _offline() and _has_table(REVISIONS) and UNIQUE_REVISION not in _unique_constraints(REVISIONS)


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
        RAISE EXCEPTION 'Part revisions are immutable; record a new revision.' USING ERRCODE = '23514';
        RETURN NULL;
      END; $$""",
        f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {REVISIONS}",
        f"CREATE TRIGGER {ROW_TRIGGER} BEFORE UPDATE OR DELETE ON {REVISIONS} "
        f"FOR EACH ROW EXECUTE FUNCTION {FUNCTION}()",
        f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {REVISIONS}",
        f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON {REVISIONS} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {FUNCTION}()",
    )


# --- parts.customer_id -------------------------------------------------------------------


def _customer_column() -> sa.Column:
    return sa.Column(CUSTOMER_COLUMN, sa.Integer(), nullable=True)


def _upgrade_parts() -> None:
    offline = _offline()
    if not offline and not _has_table(PARTS):
        return  # no table at all: create_all builds it from the model
    add_column = offline or not _has_column(PARTS, CUSTOMER_COLUMN)
    add_fk = offline or not _has_foreign_key(PARTS, CUSTOMER_FK)
    if add_column or add_fk:
        with _sqlite_rebuild_safe(), op.batch_alter_table(PARTS) as batch:
            if add_column:
                batch.add_column(_customer_column())
            if add_fk:
                batch.create_foreign_key(CUSTOMER_FK, "customers", [CUSTOMER_COLUMN], ["id"])
    if offline or not _has_index(PARTS, CUSTOMER_INDEX):
        op.create_index(CUSTOMER_INDEX, PARTS, [CUSTOMER_COLUMN], unique=False)


def _downgrade_parts() -> None:
    offline = _offline()
    if offline or _has_index(PARTS, CUSTOMER_INDEX):
        # Before the batch: a SQLite rebuild re-creates every surviving index.
        op.drop_index(CUSTOMER_INDEX, table_name=PARTS)
    drop_fk = offline or _has_foreign_key(PARTS, CUSTOMER_FK)
    drop_column = offline or _has_column(PARTS, CUSTOMER_COLUMN)
    if drop_fk or drop_column:
        with _sqlite_rebuild_safe(), op.batch_alter_table(PARTS) as batch:
            if drop_fk:
                batch.drop_constraint(CUSTOMER_FK, type_="foreignkey")
            if drop_column:
                batch.drop_column(CUSTOMER_COLUMN)


# --- bom_items ---------------------------------------------------------------------------


def _sourcing_column() -> sa.Column:
    return sa.Column(SOURCING_COLUMN, sa.String(length=20), nullable=False, server_default=SOURCING_DEFAULT)


def _splice_column() -> sa.Column:
    return sa.Column(SPLICE_COLUMN, sa.String(length=20), nullable=True)


def _upgrade_bom_items() -> None:
    offline = _offline()
    if not offline and not _has_table(BOM_ITEMS):
        return
    add_sourcing = offline or not _has_column(BOM_ITEMS, SOURCING_COLUMN)
    add_splice = offline or not _has_column(BOM_ITEMS, SPLICE_COLUMN)
    add_check = offline or not _has_check(BOM_ITEMS, SOURCING_CHECK_NAME)
    if not (add_sourcing or add_splice or add_check):
        return
    # Columns first (the CHECK names ``sourcing``). No UPDATE: every row takes the default.
    with _sqlite_rebuild_safe(), op.batch_alter_table(BOM_ITEMS) as batch:
        if add_sourcing:
            batch.add_column(_sourcing_column())
        if add_splice:
            batch.add_column(_splice_column())
        if add_check:
            batch.create_check_constraint(SOURCING_CHECK_NAME, sa.text(SOURCING_CHECK))


def _downgrade_bom_items() -> None:
    offline = _offline()
    drop_check = offline or _has_check(BOM_ITEMS, SOURCING_CHECK_NAME)
    drop_splice = offline or _has_column(BOM_ITEMS, SPLICE_COLUMN)
    drop_sourcing = offline or _has_column(BOM_ITEMS, SOURCING_COLUMN)
    if not (drop_check or drop_splice or drop_sourcing):
        return
    with _sqlite_rebuild_safe(), op.batch_alter_table(BOM_ITEMS) as batch:
        if drop_check:
            batch.drop_constraint(SOURCING_CHECK_NAME, type_="check")
        if drop_splice:
            batch.drop_column(SPLICE_COLUMN)
        if drop_sourcing:
            batch.drop_column(SOURCING_COLUMN)


# --- engineering_change_orders -----------------------------------------------------------


def _legacy_eco_constraints(constraints: Dict[str, List[str]]) -> List[str]:
    """Named single-column unique constraints on ``eco_number`` (the global shapes)."""
    return sorted(name for name, columns in constraints.items() if columns == [ECO_COLUMN])


def _upgrade_ecos() -> None:
    offline = _offline()
    if not offline and not _has_table(ECOS):
        return
    if offline:
        legacy: List[str] = []
        add_unique = True
    else:
        constraints = _unique_constraints(ECOS)
        legacy = _legacy_eco_constraints(constraints)
        add_unique = ECO_UNIQUE not in constraints
    if legacy or add_unique:
        with _sqlite_rebuild_safe(), op.batch_alter_table(ECOS) as batch:
            for name in legacy:
                batch.drop_constraint(name, type_="unique")
            if add_unique:
                batch.create_unique_constraint(ECO_UNIQUE, ["company_id", ECO_COLUMN])
    # Re-probed after the constraints are gone: on PostgreSQL a constraint sharing the ``ix_``
    # name owns that index, and dropping it drops the index with it (precedent 116).
    state = True if offline else _index_state(ECOS, ECO_INDEX)
    if state is True:
        op.drop_index(ECO_INDEX, table_name=ECOS)
        op.create_index(ECO_INDEX, ECOS, [ECO_COLUMN], unique=False)
    elif state is None:
        op.create_index(ECO_INDEX, ECOS, [ECO_COLUMN], unique=False)


def _refuse_cross_row_eco_duplicates() -> None:
    """Raise before any DDL when the global unique could not be rebuilt."""
    value = sa.column(ECO_COLUMN)
    duplicated = (
        sa.select(value)
        .select_from(sa.table(ECOS, value))
        .where(value.isnot(None))
        .group_by(value)
        .having(sa.func.count() > 1)
        .subquery()
    )
    count = op.get_bind().execute(sa.select(sa.func.count()).select_from(duplicated)).scalar()
    if count:
        raise RuntimeError(
            f"Cannot downgrade {revision}: {int(count)} {ECOS}.{ECO_COLUMN} value(s) are shared by more "
            "than one row (two companies may now hold the same ECO number), so the global unique index "
            "cannot be rebuilt. Resolve the collisions first; this revision will not choose which "
            "company's ECO to renumber."
        )


def _downgrade_ecos() -> None:
    offline = _offline()
    if not offline and not _has_table(ECOS):
        return
    drop_unique = offline or ECO_UNIQUE in _unique_constraints(ECOS)
    if drop_unique:
        with _sqlite_rebuild_safe(), op.batch_alter_table(ECOS) as batch:
            batch.drop_constraint(ECO_UNIQUE, type_="unique")
    state = False if offline else _index_state(ECOS, ECO_INDEX)
    if state is False:
        op.drop_index(ECO_INDEX, table_name=ECOS)
        op.create_index(ECO_INDEX, ECOS, [ECO_COLUMN], unique=True)
    elif state is None:
        op.create_index(ECO_INDEX, ECOS, [ECO_COLUMN], unique=True)


# --- entry points ------------------------------------------------------------------------


def upgrade() -> None:
    # First, and in autocommit: see the module docstring.
    _add_cad_document_type()

    with _lock_timeout():
        _upgrade_parts()
        _upgrade_bom_items()
        _upgrade_ecos()
        _create_revisions_table()
        _create_revision_indexes()
        if _revisions_unique_missing():
            with _sqlite_rebuild_safe(), op.batch_alter_table(REVISIONS) as batch:
                batch.create_unique_constraint(UNIQUE_REVISION, ["company_id", "part_id", "revision"])

    # RLS / REVOKE / immutability triggers under the dialect check only -- never under a table
    # guard -- because create_all can build the table before this revision runs (Postgres-only;
    # every statement is idempotent).
    if _dialect() == "postgresql":
        for statement in _security_statements():
            op.execute(statement)
        for statement in _immutability_statements():
            op.execute(statement)


def downgrade() -> None:
    # LOSSY -- see the module docstring before running it. The ECO duplicate check runs before
    # any DDL, so a refusal leaves the schema untouched.
    if not _offline() and _has_table(ECOS):
        _refuse_cross_row_eco_duplicates()

    present = _offline() or _has_table(REVISIONS)
    if _dialect() == "postgresql":
        if present:
            op.execute(f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {REVISIONS}")
            op.execute(f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {REVISIONS}")
        op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}()")

    with _lock_timeout():
        if present:
            op.drop_table(REVISIONS)  # its indexes and unique constraint go with it
        _downgrade_ecos()
        _downgrade_bom_items()
        _downgrade_parts()
    # The 'CAD' documenttype label is deliberately left in place (module docstring).
