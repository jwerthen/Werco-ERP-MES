"""Per-user engineering authorization (the "Engineering" grant)

Revision ID: 140_engineering_authorization
Revises: 139_part_revisions_customer_bom
Create Date: 2026-12-10

Context
-------
Permissions in this system are per role. Engineering work (a part revision bump, an ECO write, a
controlled-document upload or new document revision) is gated to ADMIN / MANAGER, so the people
who actually do that work could only do it by being given the Manager role. This revision adds
the columns of ONE per-user grant an Admin can give on top of a user's role. The grant only ever
ADDS: no role loses anything. The rule that reads it lives in ``app/services/engineering_access.py``
(``has_engineering_grant`` / ``can_engineer``); this revision adds only the columns, each object
guarded on its own.

It copies migration ``131``'s per-user export authorization column for column -- the proven,
audited pattern -- and touches only ``users`` (``User``):

  - ``engineering_authorized``     Boolean NOT NULL, server default ``sa.false()``.
  - ``engineering_authorized_at``  DateTime NULL -- when it was granted (naive UTC).
  - ``engineering_authorized_by``  Integer NULL, FK ``fk_users_engineering_authorized_by`` ->
    ``users.id``, no ``ON DELETE`` (NO ACTION): who granted it. Users are deactivated, never
    physically deleted, so a grant always keeps naming its grantor.

A column rather than a generic grants table is a recorded decision (PR 2 brief): one grant needs
no table; a ``user_permission_grants`` table can come when a second per-user grant appears.

No backfill (deliberate)
------------------------
After upgrade NOBODY holds the grant (``engineering_authorized`` false, ``_at`` / ``_by`` NULL),
which is the truthful state: a grant is an Admin's audited decision through
``PUT /users/{id}/engineering-authorization``, never a migration's inference. Nothing is
inferred from roles. ``audit_log`` is untouched, and no dialect receives an ``UPDATE``.

The server default is ``sa.false()`` -- NOT the plain string ``"false"`` -- because this is a
permission flag that must fail CLOSED: SQLite stores a string ``DEFAULT 'false'`` as the TEXT
``'false'``, which SQLAlchemy's SQLite Boolean reads as True, so any insert that omits the column
(raw SQL, a test fixture, pre-140 code running during a stamp rollback) would grant engineering
authority. ``sa.false()`` renders ``DEFAULT false`` on PostgreSQL and ``DEFAULT 0`` on SQLite, which
the ORM reads as False. Model and migration use the same expression, so ``create_all`` and the
migration chain render the same DEFAULT and the fresh-bootstrap diff holds.

Tenant / compliance shape
-------------------------
- ``users`` is an EXISTING per-company table (``company_id`` NOT NULL); RLS has been on since
  ``059``. No table is created, so the ENABLE-RLS new-table convention does not apply, and this
  revision emits no RLS / ``REVOKE`` / role-naming statement. Existing table-level grants and
  revokes cover new columns.
- ``users`` is not soft-deletable; ``is_active`` is untouched. Nothing here deletes a row; the
  SQLite rebuild below carries every row across.

Lock-step with the models (the stamped-over hazard)
---------------------------------------------------
Every column and the FK name are declared on ``User`` (``app/models/user.py``) in the same PR, so
the ``create_all`` -> stamp -> upgrade bootstrap builds them from the model and every guard here
no-ops. ``tests/test_migration_140_engineering_authorization.py`` pins every column and the FK to
the model's, and ``tests/test_migration_fresh_bootstrap.py``'s ``downgrade 088`` -> ``upgrade head``
round-trip diffs the result against ``create_all``, FK names included.

Idempotent and reversible
-------------------------
- Every object is guarded independently (088 / 127 / 129 / 131 style): each column by
  ``_has_column``, the FK by name. A re-run, the bootstrap path, or a partially built schema
  converges object by object.
- Downgrade drops exactly what upgrade added, in reverse: the FK, then the columns in reverse.
  Each drop is guarded.
- ``--sql`` (offline) has no database to inspect, so it renders the canonical PostgreSQL path.
  Offline SQLite is not supported: the rebuild below reflects the live table (as ``129`` / ``131``).

SQLite: why ``users`` IS rebuilt here, and what keeps that safe
---------------------------------------------------------------
Exactly ``131``'s reasoning (read its docstring): SQLite's ``ALTER TABLE`` cannot add a table-level
FK, an inline ``REFERENCES`` reflects with no name (so the schema would differ from ``create_all``),
and a native ``DROP COLUMN`` cannot remove a column a table-level FK names. So adding or dropping
the FK, or dropping a column, runs through ``batch_alter_table`` (copy, ``DROP TABLE``, rename);
a plain column added alone stays native (``recreate="never"``). On PostgreSQL batch mode never
rebuilds: it is plain ``ALTER TABLE`` either way.

  - **Cascades.** ``user_workspace_records.user_id`` is ``ON DELETE CASCADE`` against ``users`` and
    several provenance FKs are ``ON DELETE SET NULL``. Under ``PRAGMA foreign_keys = ON`` a
    rebuild's ``DROP TABLE`` would cascade-delete or null those rows. Neither the app nor
    ``alembic/env.py`` turns foreign keys on (SQLite's default is OFF); the migration still READS
    the pragma before any DDL and, when it is ON and a rebuild is due, raises having changed
    nothing (fail closed).
  - **Triggers.** The rebuild runs under ``PRAGMA legacy_alter_table = ON`` (``129``'s wrapper, the
    prior value put back after), so a later trigger whose body reads ``users`` cannot break this
    revision's rebuild in the fresh-bootstrap round-trip.

Downgrade is LOSSY. Read before running it.
-------------------------------------------
Dropping the columns discards every engineering grant; on re-upgrade nobody holds it. The
``ENGINEERING_AUTHORIZATION_GRANT`` / ``_REVOKE`` audit rows still record who held it, but nothing
re-derives the columns from them. Before running it, export the grantees
(``SELECT id, company_id, engineering_authorized_at, engineering_authorized_by FROM users WHERE
engineering_authorized``) and re-apply them through the verb afterwards.

Pre-140 code never reads these columns and its inserts satisfy the NOT NULL through the server
default, so a CODE rollback does NOT need this downgrade -- it needs a STAMP: from a checkout of
the CURRENT release run ``alembic stamp 139_part_revisions_customer_bom`` (this revision's
``down_revision``) before redeploying the older image. The grants stay (inert under the old code,
which gates on role alone -- a rollback only ever NARROWS access), and the next forward upgrade
re-runs this revision as a guarded no-op that keeps them.

Locking / operations note
-------------------------
- Every ``ADD COLUMN`` is metadata-only on PostgreSQL 11+: the nullable columns have no default,
  and the NOT NULL column carries a constant server default stored once in the catalog
  (``attmissingval``) -- no table rewrite, no NOT NULL verification scan.
- The FK validates against an all-NULL column (one quick scan of ``users``, which it references
  itself); ``users`` is small.
- ``users`` takes an ACCESS EXCLUSIVE lock, held to the end of the migration transaction, and is
  read by every authenticated request, so the wait is what matters: ``SET LOCAL lock_timeout =
  '5s'`` bounds every wait when there is DDL to run and is handed back (``SET LOCAL lock_timeout =
  DEFAULT``) as soon as it is done (precedent 114-117, 122, 127-131). A timeout rolls the whole
  migration back cleanly.

Deploy ordering: run BEFORE (or with) the release that maps the columns -- the migration runs at
API boot (``backend/start.sh``). Old code is safe on the new schema (it never selects the columns,
its inserts take the default). New code on the un-migrated schema is NOT: every user load would
select missing columns, failing every sign-in and authenticated request, so deploy the API before
or with the ARQ worker.

Revision id ``140_engineering_authorization`` is 29 chars (<= 32, ``alembic_version.version_num``).
"""

from contextlib import contextmanager
from typing import Iterator, List, NamedTuple, Tuple

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "140_engineering_authorization"
down_revision = "139_part_revisions_customer_bom"
branch_labels = None
depends_on = None

USERS = "users"

# The server default, exactly as on the model: ``sa.false()`` (renders ``false`` on PostgreSQL,
# ``0`` on SQLite), never the string "false", which SQLite stores as TEXT that the ORM reads as
# True -- a permission flag must fail closed (module docstring).
DEFAULT_ENGINEERING_AUTHORIZED = sa.false()

# (constraint name, local column); it references ``users.id``.
FOREIGN_KEY: Tuple[str, str] = ("fk_users_engineering_authorized_by", "engineering_authorized_by")

# PostgreSQL only, and LOCAL: bounds the wait for each lock, then hands the normal timeout back.
LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"

# SQLite only: lets a rebuild's drop + rename survive a trigger whose body names the table (129).
LEGACY_ALTER_TABLE_PRAGMA = "PRAGMA legacy_alter_table"
FOREIGN_KEYS_PRAGMA = "PRAGMA foreign_keys"

FOREIGN_KEYS_ON_REFUSAL = (
    "140_engineering_authorization must rebuild users on SQLite (SQLite's ALTER TABLE cannot add or "
    "drop a FOREIGN KEY), and this connection has PRAGMA foreign_keys = ON: the rebuild's DROP TABLE "
    "would run an implicit DELETE that cascade-deletes or nulls every row referencing the table. "
    "Nothing was changed. Re-run with foreign keys off (SQLite's default, and what the app and "
    "alembic/env.py use)."
)


def _user_columns() -> List[sa.Column]:
    """Fresh ``Column`` objects (a Column can belong to one table only), in model order. The FK
    is a separate, named constraint: a ``ForeignKey`` on the Column would make SQLite's native ADD
    COLUMN path try an ALTER ADD CONSTRAINT it does not have."""
    return [
        sa.Column(
            "engineering_authorized", sa.Boolean(), nullable=False, server_default=DEFAULT_ENGINEERING_AUTHORIZED
        ),
        sa.Column("engineering_authorized_at", sa.DateTime(), nullable=True),
        sa.Column("engineering_authorized_by", sa.Integer(), nullable=True),
    ]


USER_COLUMN_NAMES = tuple(column.name for column in _user_columns())


def _offline() -> bool:
    # ``--sql`` has no database to inspect: render the canonical statements.
    return bool(op.get_context().as_sql)


def _is_postgres() -> bool:
    return op.get_context().dialect.name == "postgresql"


def _is_sqlite() -> bool:
    return op.get_context().dialect.name == "sqlite"


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(table_name: str) -> bool:
    return _inspector().has_table(table_name)


def _has_column(table_name: str, column_name: str) -> bool:
    if not _has_table(table_name):
        return False
    return any(col["name"] == column_name for col in _inspector().get_columns(table_name))


def _has_foreign_key(table_name: str, constraint_name: str) -> bool:
    if not _has_table(table_name):
        return False
    return any(fk["name"] == constraint_name for fk in _inspector().get_foreign_keys(table_name))


class _Pending(NamedTuple):
    columns: List[sa.Column]
    foreign_key: bool


def _missing(offline: bool) -> _Pending:
    return _Pending(
        [column for column in _user_columns() if offline or not _has_column(USERS, column.name)],
        offline or not _has_foreign_key(USERS, FOREIGN_KEY[0]),
    )


def _present(offline: bool) -> _Pending:
    return _Pending(
        [column for column in _user_columns() if offline or _has_column(USERS, column.name)],
        offline or _has_foreign_key(USERS, FOREIGN_KEY[0]),
    )


def _has_work(work: _Pending) -> bool:
    return bool(work.columns or work.foreign_key)


def _rebuilds(work: _Pending, dropping: bool) -> bool:
    """Whether the batch is a copy-and-rename rebuild on SQLite: adding or dropping the FK always
    is; dropping a column is (a create_all FK may name it); a plain column added alone is not
    (native ADD COLUMN). Never on PostgreSQL."""
    if work.foreign_key:
        return True
    return dropping and bool(work.columns)


def _refuse_rebuild_under_enforced_foreign_keys(work: _Pending, dropping: bool) -> None:
    """Fail closed BEFORE any DDL when a SQLite rebuild is due on a connection enforcing foreign
    keys: its DROP TABLE would cascade-delete or null the rows referencing ``users`` (module
    docstring). The pragma cannot be switched off inside a transaction, so it is read, not set."""
    if not _is_sqlite() or _offline():
        return
    if _rebuilds(work, dropping) and op.get_bind().exec_driver_sql(FOREIGN_KEYS_PRAGMA).scalar():
        raise RuntimeError(FOREIGN_KEYS_ON_REFUSAL)


@contextmanager
def _sqlite_rebuild_safe(rebuild: bool) -> Iterator[None]:
    """Run a rebuilding ``batch_alter_table`` under ``PRAGMA legacy_alter_table = ON`` on SQLite,
    then put the connection's previous value back (129's wrapper). A no-op for a native ALTER and
    on every other dialect."""
    if not (rebuild and _is_sqlite()):
        yield
        return
    previous = 0 if _offline() else op.get_bind().exec_driver_sql(LEGACY_ALTER_TABLE_PRAGMA).scalar()
    op.execute(f"{LEGACY_ALTER_TABLE_PRAGMA} = ON")
    try:
        yield
    finally:
        op.execute(f"{LEGACY_ALTER_TABLE_PRAGMA} = {'ON' if previous else 'OFF'}")


def upgrade() -> None:
    offline = _offline()
    work = _missing(offline)
    if not _has_work(work):
        return  # the create_all bootstrap (or a re-run) already built every object
    _refuse_rebuild_under_enforced_foreign_keys(work, dropping=False)

    postgres = _is_postgres()
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    rebuild = _rebuilds(work, dropping=False)
    # Columns first (the FK names one), then the FK. No backfill follows: nobody holds the grant.
    with _sqlite_rebuild_safe(rebuild), op.batch_alter_table(USERS, recreate="auto" if rebuild else "never") as batch:
        for column in work.columns:
            batch.add_column(column)
        if work.foreign_key:
            batch.create_foreign_key(FOREIGN_KEY[0], USERS, [FOREIGN_KEY[1]], ["id"])
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def downgrade() -> None:
    # LOSSY: every engineering grant is discarded. A code rollback needs
    # ``alembic stamp 139_part_revisions_customer_bom``, not this (module docstring).
    offline = _offline()
    work = _present(offline)
    if not _has_work(work):
        return
    _refuse_rebuild_under_enforced_foreign_keys(work, dropping=True)

    postgres = _is_postgres()
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    rebuild = _rebuilds(work, dropping=True)
    with _sqlite_rebuild_safe(rebuild), op.batch_alter_table(USERS, recreate="auto" if rebuild else "never") as batch:
        if work.foreign_key:
            batch.drop_constraint(FOREIGN_KEY[0], type_="foreignkey")
        for column in reversed(work.columns):
            batch.drop_column(column.name)
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)
