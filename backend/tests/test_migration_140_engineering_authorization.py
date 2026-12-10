"""Coverage for 140_engineering_authorization (the per-user "Engineering" grant:
``users.engineering_authorized`` / ``_at`` / ``_by`` with the named self-FK).

140 is purely additive over one EXISTING table -- three columns and one FK; no table, no data. It
copies 131's export-authorization columns, so this file mirrors
``test_migration_131_document_access.py`` for the ``users`` half. It covers the MIGRATION only (the
grant's predicate and verb are tested with ``app/services/engineering_access.py`` and the API):

1. **Script wiring** -- single head, the down_revision, an id that is the file stem and fits
   ``alembic_version``'s varchar(32).
2. **Model / migration lock-step** -- every column (name, PostgreSQL type, nullability, server
   default) and the FK (name, target, no ``ON DELETE``) are exactly what ``User`` declares (the
   stamped-over hazard), and the default is ``sa.false()`` on both, which fails CLOSED on SQLite.
3. **A real upgrade -> re-run -> downgrade round-trip** over a disposable SQLite database with
   foreign keys OFF, legacy rows, an ``ON DELETE CASCADE`` and a ``SET NULL`` child of ``users``,
   131's export-authorization self-FK already present, and a trigger whose body reads ``users``:
   the rebuild carries every row, child, legacy object and the trigger across in both directions;
   nothing is backfilled (no user holds the grant, read through the model's Boolean); a partially
   built schema recovers each object independently; the downgrade removes exactly what the upgrade
   added, and leaves 131's columns alone.
4. **Foreign-key enforcement** -- both directions refuse before any DDL with
   ``PRAGMA foreign_keys = ON`` and change nothing.
5. **The create_all bootstrap is a no-op.**
6. **The SQL PostgreSQL receives** -- offline rendering of both directions, and the model's own
   PostgreSQL DDL carries the same column and FK clauses.
"""

import importlib.util
import io
import os
import re
from contextlib import contextmanager

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite

import app.models  # noqa: F401  -- registers every table the model references
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from app.models.user import User

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "140_engineering_authorization.py")
REVISION = "140_engineering_authorization"
DOWN_REVISION = "139_part_revisions_customer_bom"

pytestmark = pytest.mark.unit

# The PR contract, copied here independently of both the migration and the model:
# name -> (PostgreSQL type, nullable, server default, Python default).
TIMESTAMP = "TIMESTAMP WITHOUT TIME ZONE"
SA_FALSE = "sa.false()"
CONTRACT = {
    "engineering_authorized": ("BOOLEAN", False, SA_FALSE, False),
    "engineering_authorized_at": (TIMESTAMP, True, None, None),
    "engineering_authorized_by": ("INTEGER", True, None, None),
}
NEW_COLUMNS = tuple(CONTRACT)
CONTRACT_FK = ("fk_users_engineering_authorized_by", "engineering_authorized_by")


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_140", MIGRATION_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _script_directory() -> ScriptDirectory:
    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    return ScriptDirectory.from_config(cfg)


def _pg(type_) -> str:
    return type_.compile(dialect=postgresql.dialect())


def _ws(value) -> str:
    return re.sub(r"\s+", " ", str(value)).strip()


def _migration_columns(module):
    return {column.name: column for column in module._user_columns()}


def _default_spelling(column):
    """A server default as declared: its plain string, or SA_FALSE for ``sa.false()``."""
    arg = column.server_default.arg
    if isinstance(arg, str):
        return arg
    assert isinstance(arg, sa.sql.elements.False_), (column.name, arg)
    return SA_FALSE


# ---------------------------------------------------------------------------- 1. wiring


def test_single_head_and_revision_chain():
    scripts = _script_directory()
    assert len(scripts.get_heads()) == 1, scripts.get_heads()
    assert scripts.get_revision(REVISION).down_revision == DOWN_REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


# ------------------------------------------------------------------- 2. model lock-step


def test_the_migration_declares_the_contract():
    module = _module()
    assert module.USER_COLUMN_NAMES == NEW_COLUMNS
    columns = _migration_columns(module)
    assert tuple(columns) == NEW_COLUMNS
    for name, (pg_type, nullable, server_default, _python_default) in CONTRACT.items():
        column = columns[name]
        assert _pg(column.type) == pg_type, name
        assert column.nullable is nullable, name
        if server_default is None:
            assert column.server_default is None, name
        else:
            assert _default_spelling(column) == server_default, name
        assert not column.index and not column.unique and not column.foreign_keys, name
    assert module.FOREIGN_KEY == CONTRACT_FK


def test_every_column_matches_the_model():
    model_table = User.__table__
    for name, column in _migration_columns(_module()).items():
        model_column = model_table.c[name]
        assert _pg(model_column.type) == _pg(column.type), name
        assert model_column.nullable == column.nullable, name
        if column.server_default is None:
            assert model_column.server_default is None, name
        else:
            assert _default_spelling(model_column) == _default_spelling(column), name
        python_default = CONTRACT[name][3]
        if python_default is None:
            assert model_column.default is None, name
        else:
            assert model_column.default is not None and model_column.default.arg == python_default, name
        assert not model_column.unique, name
    for index in model_table.indexes:
        assert not set(NEW_COLUMNS) & {column.name for column in index.columns}, index.name


def test_the_foreign_key_matches_the_model():
    name, local = CONTRACT_FK
    fks = list(User.__table__.c[local].foreign_keys)
    assert len(fks) == 1
    fk = fks[0]
    assert fk.constraint.name == name
    assert fk.target_fullname == "users.id"
    # No ON DELETE: users are deactivated, never deleted, so a grant keeps naming its grantor.
    assert fk.ondelete is None and fk.onupdate is None
    for other in ("engineering_authorized", "engineering_authorized_at"):
        assert not User.__table__.c[other].foreign_keys, other


def test_engineering_authorized_default_fails_closed_on_both_dialects():
    model_column = User.__table__.c["engineering_authorized"]
    migrated = _migration_columns(_module())["engineering_authorized"]
    for column in (model_column, migrated):
        assert _default_spelling(column) == SA_FALSE
        default = column.server_default.arg
        assert str(default.compile(dialect=postgresql.dialect())) == "false"
        assert str(default.compile(dialect=sqlite.dialect())) == "0"


# ------------------------------------------------------------- 3. real SQLite round-trip

# Synthetic names only: the repository is public. The legacy users table already carries 131's
# export-authorization columns and self-FK, which 140's rebuild must carry across untouched.
USERS_DDL = (
    "CREATE TABLE users (id INTEGER NOT NULL, company_id INTEGER NOT NULL, employee_id VARCHAR(50) NOT NULL, "
    "email VARCHAR(255) NOT NULL, role VARCHAR(14) NOT NULL, is_active BOOLEAN, is_superuser BOOLEAN, "
    "export_authorized BOOLEAN DEFAULT 0 NOT NULL, export_authorized_at DATETIME, export_authorized_by INTEGER, "
    "created_by INTEGER, PRIMARY KEY (id), "
    "CONSTRAINT uq_users_company_email UNIQUE (company_id, email), "
    "CONSTRAINT uq_users_company_employee_id UNIQUE (company_id, employee_id), "
    "FOREIGN KEY(company_id) REFERENCES companies (id), "
    "CONSTRAINT fk_users_export_authorized_by FOREIGN KEY(export_authorized_by) REFERENCES users (id), "
    "CONSTRAINT fk_users_created_by FOREIGN KEY(created_by) REFERENCES users (id) ON DELETE SET NULL)"
)
USER_WORKSPACE_DDL = (
    "CREATE TABLE user_workspace_records (id INTEGER PRIMARY KEY, "
    "user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE, payload TEXT)"
)
WORK_ORDERS_DDL = (
    "CREATE TABLE work_orders (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, created_by INTEGER, "
    "CONSTRAINT fk_work_orders_created_by FOREIGN KEY(created_by) REFERENCES users (id) ON DELETE SET NULL)"
)
USER_NOTE_TRIGGER_SQL = (
    "CREATE TRIGGER tr_user_note_insert BEFORE INSERT ON user_notes\n"
    "BEGIN\n"
    " SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM users AS u WHERE u.id = NEW.user_id AND u.company_id = NEW.company_id)\n"
    " THEN RAISE(ABORT, 'User note must name a tenant user.') END;\n"
    "END"
)

LEGACY_DDL = [
    "CREATE TABLE companies (id INTEGER NOT NULL, name VARCHAR(255) NOT NULL, PRIMARY KEY (id))",
    USERS_DDL,
    "CREATE INDEX ix_users_company_active ON users (company_id, is_active)",
    "CREATE INDEX ix_users_email ON users (email)",
    USER_WORKSPACE_DDL,
    WORK_ORDERS_DDL,
    "CREATE TABLE user_notes (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, user_id INTEGER NOT NULL)",
    USER_NOTE_TRIGGER_SQL,
    "INSERT INTO companies VALUES (1, 'Synthetic Co'), (2, 'Other tenant')",
    "INSERT INTO users VALUES (5, 1, '1001', 'admin@example.test', 'ADMIN', 1, 0, 0, NULL, NULL, NULL)",
    "INSERT INTO users VALUES (6, 1, '1002', 'op@example.test', 'OPERATOR', 1, 0, 1, '2026-11-19 08:00:00', 5, 5)",
    "INSERT INTO users VALUES (7, 2, '2001', 'other@example.test', 'QUALITY', 0, 0, 0, NULL, NULL, NULL)",
    "INSERT INTO user_workspace_records VALUES (1, 5, '{}'), (2, 6, '{}'), (3, 7, '{}')",
    "INSERT INTO work_orders VALUES (1, 1, 5), (2, 1, 6), (3, 2, 7)",
    "INSERT INTO user_notes VALUES (1, 1, 5)",
]

LEGACY_ROWS_SQL = {
    "users": "SELECT id, company_id, employee_id, email, role, is_active, is_superuser, export_authorized, "
    "export_authorized_at, export_authorized_by, created_by FROM users ORDER BY id",
    "user_workspace_records": "SELECT id, user_id, payload FROM user_workspace_records ORDER BY id",
    "work_orders": "SELECT id, company_id, created_by FROM work_orders ORDER BY id",
    "user_notes": "SELECT id, company_id, user_id FROM user_notes ORDER BY id",
}
LEGACY_ROWS = {
    "users": [
        (5, 1, "1001", "admin@example.test", "ADMIN", 1, 0, 0, None, None, None),
        (6, 1, "1002", "op@example.test", "OPERATOR", 1, 0, 1, "2026-11-19 08:00:00", 5, 5),
        (7, 2, "2001", "other@example.test", "QUALITY", 0, 0, 0, None, None, None),
    ],
    "user_workspace_records": [(1, 5, "{}"), (2, 6, "{}"), (3, 7, "{}")],
    "work_orders": [(1, 1, 5), (2, 1, 6), (3, 2, 7)],
    "user_notes": [(1, 1, 5)],
}
GRANT_SQL = "SELECT engineering_authorized, engineering_authorized_at, engineering_authorized_by FROM users ORDER BY id"
NO_GRANT = (0, None, None)


def _enable_foreign_keys(dbapi_connection, _record):
    dbapi_connection.execute("PRAGMA foreign_keys = ON")


def _engine(path, *, enforce: bool, statements=None):
    engine = sa.create_engine(f"sqlite:///{path}")
    if enforce:
        sa.event.listen(engine, "connect", _enable_foreign_keys)
    if statements is not None:
        sa.event.listen(
            engine, "before_cursor_execute", lambda _c, _cur, statement, *_a: statements.append(_ws(statement))
        )
    return engine


@contextmanager
def _migrating(path, *, enforce: bool = False, statements=None):
    engine = _engine(path, enforce=enforce, statements=statements)
    try:
        with engine.begin() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == int(enforce)
            migration = _module()
            migration.op = Operations(MigrationContext.configure(connection))
            yield connection, migration
    finally:
        engine.dispose()


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "m140.db"
    engine = _engine(path, enforce=False)
    with engine.begin() as connection:
        for statement in LEGACY_DDL:
            connection.exec_driver_sql(statement)
    engine.dispose()
    return path


@pytest.fixture
def scratch(db_path):
    with _migrating(db_path) as pair:
        yield pair


def _objects(connection):
    inspector = sa.inspect(connection)
    return {
        "columns": {
            column["name"]: (str(column["type"]), column["nullable"], column["default"])
            for column in inspector.get_columns("users")
        },
        "fks": sorted(
            (
                fk["name"] or "",
                tuple(fk["constrained_columns"]),
                fk["referred_table"],
                tuple(fk["referred_columns"]),
                tuple(sorted((fk.get("options") or {}).items())),
            )
            for fk in inspector.get_foreign_keys("users")
        ),
        "indexes": {
            ix["name"]: (tuple(ix["column_names"]), bool(ix["unique"])) for ix in inspector.get_indexes("users")
        },
        "uniques": {uq["name"]: tuple(uq["column_names"]) for uq in inspector.get_unique_constraints("users")},
    }


def _root_page(connection):
    return connection.exec_driver_sql("SELECT rootpage FROM sqlite_master WHERE name = 'users'").scalar()


def _assert_legacy_rows_intact(connection):
    for table, sql in LEGACY_ROWS_SQL.items():
        assert [tuple(row) for row in connection.exec_driver_sql(sql)] == LEGACY_ROWS[table], table
    triggers = connection.exec_driver_sql("SELECT name, tbl_name FROM sqlite_master WHERE type = 'trigger'")
    assert [tuple(row) for row in triggers] == [("tr_user_note_insert", "user_notes")]
    assert connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    assert not connection.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE name LIKE '_alembic_tmp_%'"
    ).fetchall(), "a rebuild left its temp table behind"


def _granted_through_the_model(connection):
    """Each user's ``engineering_authorized`` read through the MODEL's Boolean type."""
    table = User.__table__
    rows = connection.execute(sa.select(table.c.id, table.c.engineering_authorized).order_by(table.c.id))
    return [(row[0], row[1]) for row in rows]


def _assert_the_trigger_resolves_users(connection, note_id):
    connection.exec_driver_sql(f"INSERT INTO user_notes VALUES ({note_id}, 1, 6)")
    for company_id, user_id in ((1, 999), (2, 6)):
        nested = connection.begin_nested()
        with pytest.raises(sa.exc.IntegrityError, match="User note must name a tenant user"):
            connection.exec_driver_sql(f"INSERT INTO user_notes VALUES ({note_id + 1}, {company_id}, {user_id})")
        nested.rollback()
    connection.exec_driver_sql(f"DELETE FROM user_notes WHERE id = {note_id}")


def test_upgrade_adds_every_object_and_backfills_nothing(scratch):
    connection, migration = scratch
    legacy = _objects(connection)
    page = _root_page(connection)
    migration.upgrade()

    assert _root_page(connection) != page  # the FK forced a SQLite rebuild; everything held THROUGH it
    objects = _objects(connection)
    assert set(objects["columns"]) == set(legacy["columns"]) | set(NEW_COLUMNS)
    for name, value in legacy["columns"].items():
        assert objects["columns"][name] == value, name
    assert [fk for fk in objects["fks"] if fk[0] != CONTRACT_FK[0]] == legacy["fks"]
    assert {fk[0] for fk in objects["fks"]} - {fk[0] for fk in legacy["fks"]} == {CONTRACT_FK[0]}
    assert objects["indexes"] == legacy["indexes"]
    assert objects["uniques"] == legacy["uniques"]

    assert objects["columns"]["engineering_authorized"] == ("BOOLEAN", False, "0")
    assert objects["columns"]["engineering_authorized_at"] == ("DATETIME", True, None)
    assert objects["columns"]["engineering_authorized_by"] == ("INTEGER", True, None)
    _assert_legacy_rows_intact(connection)
    _assert_the_trigger_resolves_users(connection, 10)

    # No backfill: nobody holds the grant -- not even the Admin, not even an export-authorized user.
    assert [tuple(row) for row in connection.exec_driver_sql(GRANT_SQL)] == [NO_GRANT] * 3
    assert _granted_through_the_model(connection) == [(5, False), (6, False), (7, False)]


def test_a_text_false_default_would_fail_open_which_is_why_the_default_is_sa_false(scratch):
    connection, _migration = scratch
    connection.exec_driver_sql("ALTER TABLE users ADD COLUMN engineering_authorized BOOLEAN DEFAULT 'false' NOT NULL")
    assert _granted_through_the_model(connection) == [(5, True), (6, True), (7, True)]


def test_the_upgrade_writes_no_data_on_any_dialect(db_path):
    statements = []
    with _migrating(db_path, statements=statements) as (connection, migration):
        migration.upgrade()
        assert not any(statement.upper().startswith("UPDATE") for statement in statements), statements
        assert _granted_through_the_model(connection) == [(5, False), (6, False), (7, False)]
    assert not any("UPDATE" in statement for statement in _render("upgrade"))


def test_the_not_null_and_the_foreign_key_are_real(scratch):
    connection, migration = scratch
    migration.upgrade()
    nested = connection.begin_nested()
    with pytest.raises(sa.exc.IntegrityError):
        connection.exec_driver_sql("UPDATE users SET engineering_authorized = NULL WHERE id = 5")
    nested.rollback()

    reflected = {fk["name"]: fk for fk in sa.inspect(connection).get_foreign_keys("users") if fk["name"]}
    fk = reflected[CONTRACT_FK[0]]
    assert fk["constrained_columns"] == [CONTRACT_FK[1]]
    assert fk["referred_table"] == "users" and fk["referred_columns"] == ["id"]
    assert not (fk.get("options") or {})  # no ON DELETE / ON UPDATE
    connection.exec_driver_sql(
        "UPDATE users SET engineering_authorized = 1, engineering_authorized_at = '2026-12-10 08:00:00', "
        "engineering_authorized_by = 5 WHERE id = 6"
    )
    assert connection.exec_driver_sql("PRAGMA foreign_key_check(users)").fetchall() == []
    connection.exec_driver_sql("UPDATE users SET engineering_authorized_by = 999 WHERE id = 7")
    violations = connection.exec_driver_sql("PRAGMA foreign_key_check(users)").fetchall()
    assert [(row[0], row[1], row[2]) for row in violations] == [("users", 7, "users")]


def test_a_pre_140_insert_still_lands_without_the_grant(scratch):
    connection, migration = scratch
    migration.upgrade()
    connection.exec_driver_sql(
        "INSERT INTO users (id, company_id, employee_id, email, role) VALUES (8, 1, '1003', 'n@example.test', 'VIEWER')"
    )
    assert connection.exec_driver_sql(GRANT_SQL).fetchall()[-1] == NO_GRANT
    assert _granted_through_the_model(connection)[-1] == (8, False)


def test_a_raw_insert_on_the_create_all_schema_reads_not_granted_through_the_model(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm140_create_all.db'}")
    try:
        User.__table__.create(engine)
        with engine.begin() as connection:
            ddl = connection.exec_driver_sql("SELECT sql FROM sqlite_master WHERE name = 'users'").scalar()
            assert "engineering_authorized BOOLEAN DEFAULT 0 NOT NULL" in _ws(ddl)
            connection.exec_driver_sql(
                "INSERT INTO users (id, company_id, employee_id, email, hashed_password, first_name, last_name, role) "
                "VALUES (1, 1, '1001', 'raw@example.test', 'x', 'Raw', 'Insert', 'OPERATOR')"
            )
            assert connection.exec_driver_sql("SELECT engineering_authorized FROM users").scalar() == 0
            assert _granted_through_the_model(connection) == [(1, False)]
    finally:
        engine.dispose()


def test_rerun_is_a_no_op_and_a_partial_schema_recovers_each_object(scratch):
    connection, migration = scratch
    migration.upgrade()
    connection.exec_driver_sql(
        "UPDATE users SET engineering_authorized = 1, engineering_authorized_at = '2026-12-10 08:00:00', "
        "engineering_authorized_by = 5 WHERE id = 6"
    )
    full = _objects(connection)
    migration.upgrade()  # a re-run is a guarded no-op
    assert _objects(connection) == full

    ops = migration.op
    with migration._sqlite_rebuild_safe(True), ops.batch_alter_table("users") as batch:
        batch.drop_constraint(CONTRACT_FK[0], type_="foreignkey")
    connection.exec_driver_sql("ALTER TABLE users DROP COLUMN engineering_authorized_at")
    assert CONTRACT_FK[0] not in {fk[0] for fk in _objects(connection)["fks"]}
    assert "engineering_authorized_at" not in _objects(connection)["columns"]

    migration.upgrade()
    assert _objects(connection) == full
    # Values in the surviving columns are kept; nothing is overwritten or re-derived.
    assert connection.exec_driver_sql(GRANT_SQL).fetchall() == [NO_GRANT, (1, None, 5), NO_GRANT]
    _assert_legacy_rows_intact(connection)


def test_a_plain_column_alone_is_added_natively_even_with_foreign_keys_enforced(db_path):
    with _migrating(db_path) as (connection, migration):
        migration.upgrade()
        connection.exec_driver_sql("ALTER TABLE users DROP COLUMN engineering_authorized")
    with _migrating(db_path, enforce=True) as (connection, migration):
        page = _root_page(connection)
        migration.upgrade()
        assert _root_page(connection) == page  # never rebuilt
        assert _granted_through_the_model(connection) == [(5, False), (6, False), (7, False)]
        _assert_legacy_rows_intact(connection)


def test_downgrade_removes_exactly_what_upgrade_added_and_replays(scratch):
    connection, migration = scratch
    legacy = _objects(connection)
    migration.upgrade()
    connection.exec_driver_sql(
        "UPDATE users SET engineering_authorized = 1, engineering_authorized_by = 5 WHERE id = 6"
    )
    migration.downgrade()

    # 131's export-authorization columns and FK are untouched; only 140's objects are gone.
    assert _objects(connection) == legacy
    _assert_legacy_rows_intact(connection)
    _assert_the_trigger_resolves_users(connection, 20)
    migration.downgrade()  # a second downgrade is a guarded no-op
    assert _objects(connection) == legacy

    migration.upgrade()  # replays forward cleanly; the downgrade was LOSSY, as the docstring warns
    assert set(NEW_COLUMNS) <= set(_objects(connection)["columns"])
    assert _granted_through_the_model(connection) == [(5, False), (6, False), (7, False)]
    _assert_legacy_rows_intact(connection)


def test_the_connection_keeps_its_own_legacy_alter_table_setting(scratch):
    connection, migration = scratch
    assert connection.exec_driver_sql("PRAGMA legacy_alter_table").scalar() == 0
    migration.upgrade()
    assert connection.exec_driver_sql("PRAGMA legacy_alter_table").scalar() == 0
    connection.exec_driver_sql("PRAGMA legacy_alter_table = ON")
    migration.downgrade()
    assert connection.exec_driver_sql("PRAGMA legacy_alter_table").scalar() == 1


# ------------------------------------------------------- 4. foreign-key enforcement


def test_upgrade_refuses_before_any_ddl_when_foreign_keys_are_enforced(db_path):
    with _migrating(db_path) as (connection, _migration):
        legacy = _objects(connection)
    statements = []
    with _migrating(db_path, enforce=True, statements=statements) as (connection, migration):
        with pytest.raises(RuntimeError, match=r"rebuild users.*PRAGMA foreign_keys = ON"):
            migration.upgrade()
        assert not [s for s in statements if re.match(r"(CREATE|ALTER|DROP|INSERT|UPDATE|DELETE|PRAGMA legacy)", s)]
        assert _objects(connection) == legacy
        _assert_legacy_rows_intact(connection)


def test_downgrade_refuses_before_any_ddl_when_foreign_keys_are_enforced(db_path):
    with _migrating(db_path) as (connection, migration):
        migration.upgrade()
        connection.exec_driver_sql("UPDATE users SET engineering_authorized = 1 WHERE id = 6")
        upgraded = _objects(connection)
    statements = []
    with _migrating(db_path, enforce=True, statements=statements) as (connection, migration):
        with pytest.raises(RuntimeError, match=r"rebuild users.*PRAGMA foreign_keys = ON"):
            migration.downgrade()
        assert not [s for s in statements if re.match(r"(CREATE|ALTER|DROP|INSERT|UPDATE|DELETE|PRAGMA legacy)", s)]
        assert _objects(connection) == upgraded
        assert _granted_through_the_model(connection) == [(5, False), (6, True), (7, False)]


# -------------------------------------------------------- 5. create_all bootstrap no-op


class _Recorder:
    def __init__(self, bind):
        self._bind = bind
        self.calls = []

    def get_bind(self):
        return self._bind

    def get_context(self):
        return MigrationContext.configure(self._bind)

    def __getattr__(self, name):  # any DDL call is recorded instead of run
        def record(*args, **kwargs):
            self.calls.append(name)

        return record


def test_upgrade_over_a_create_all_schema_emits_nothing(tmp_path):
    from app.db.database import Base

    module = _module()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'bootstrap.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys = OFF")
        Base.metadata.create_all(conn, tables=[Base.metadata.tables[name] for name in ("companies", "users")])
        recorder = _Recorder(conn)
        module.op = recorder
        module.upgrade()
    engine.dispose()
    assert recorder.calls == []


# ------------------------------------------------------------- 6. offline PostgreSQL SQL


def _render(function_name: str):
    module = _module()
    buffer = io.StringIO()
    context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buffer})
    module.op = Operations(context)
    with context.begin_transaction():
        getattr(module, function_name)()
    statements = [" ".join(statement.split()) for statement in buffer.getvalue().split(";") if statement.strip()]
    return [statement for statement in statements if statement not in ("BEGIN", "COMMIT")]


EXPECTED_USER_DDL = [
    # Metadata-only on PostgreSQL 11+: nullable with no default, or a constant default; no rewrite.
    "ALTER TABLE users ADD COLUMN engineering_authorized BOOLEAN DEFAULT false NOT NULL",
    f"ALTER TABLE users ADD COLUMN engineering_authorized_at {TIMESTAMP}",
    "ALTER TABLE users ADD COLUMN engineering_authorized_by INTEGER",
    "ALTER TABLE users ADD CONSTRAINT fk_users_engineering_authorized_by FOREIGN KEY(engineering_authorized_by) "
    "REFERENCES users (id)",
]


def _assert_pure_ddl(sql: str):
    assert not re.search(r"\b(UPDATE|INSERT|DELETE)\b", sql), "140 is pure DDL on PostgreSQL: no backfill"
    assert "ON DELETE" not in sql and "ON UPDATE" not in sql
    assert not re.search(r"ROW LEVEL SECURITY|REVOKE|GRANT|\banon\b|authenticated|service_role", sql)
    assert "audit_log" not in sql and "CREATE TABLE" not in sql and "DROP TABLE" not in sql
    assert "TRIGGER" not in sql and "PRAGMA" not in sql and "export_authorized" not in sql


def test_offline_upgrade_renders_the_canonical_postgres_ddl():
    statements = _render("upgrade")
    assert statements == [
        "SET LOCAL lock_timeout = '5s'",
        *EXPECTED_USER_DDL,
        "SET LOCAL lock_timeout = DEFAULT",
    ]
    _assert_pure_ddl("\n".join(statements))


def test_offline_downgrade_drops_exactly_what_upgrade_added_in_reverse():
    statements = _render("downgrade")
    assert statements == [
        "SET LOCAL lock_timeout = '5s'",
        "ALTER TABLE users DROP CONSTRAINT fk_users_engineering_authorized_by",
        "ALTER TABLE users DROP COLUMN engineering_authorized_by",
        "ALTER TABLE users DROP COLUMN engineering_authorized_at",
        "ALTER TABLE users DROP COLUMN engineering_authorized",
        "SET LOCAL lock_timeout = DEFAULT",
    ]
    _assert_pure_ddl("\n".join(statements))


def test_create_all_ddl_carries_the_same_objects_on_postgres():
    statements = []
    engine = sa.create_mock_engine(
        "postgresql://", lambda statement, *a, **k: statements.append(str(statement.compile(dialect=engine.dialect)))
    )
    User.__table__.create(engine, checkfirst=False)
    ddl = " ".join(" ".join(statements).split())
    for statement in EXPECTED_USER_DDL:
        if statement.startswith("ALTER TABLE users ADD COLUMN "):
            column_ddl = statement[len("ALTER TABLE users ADD COLUMN ") :]
            assert re.search(rf"[(,] {re.escape(column_ddl)} ?[,)]", ddl), column_ddl
        else:
            constraint_ddl = statement[len("ALTER TABLE users ADD ") :]
            assert re.search(rf", {re.escape(constraint_ddl)} ?[,)]", ddl), constraint_ddl
