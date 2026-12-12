"""Migration 146: ``part_change_entries.carried_from_entry_id`` (carried copies, PR 10b).

One nullable column, a plain named self-FK (no ``ON DELETE``), a named CHECK and a PARTIAL unique
index declared for both dialects. On SQLite the table rebuild sets ``142``'s partial request-key
index aside and re-creates it from its frozen definition, so neither partial index ever loses its
``WHERE``. Every object is guarded on its own. Postgres DDL is asserted by rendering it offline
(``as_sql``), never by executing it on SQLite. The model half must mirror all of it. Every value is
synthetic.
"""

import importlib.util
import io
from datetime import date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex

from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).parents[1] / "alembic/versions"
FILENAME = "146_part_change_carried_from.py"
BASE_FILENAME = "142_part_change_log.py"
ENTRIES = "part_change_entries"
NOW = datetime(2026, 12, 12, 12, 0)
pytestmark = [pytest.mark.unit]

REFERENCED = (
    "companies",
    "users",
    "parts",
    "part_revisions",
    "bom_items",
    "laser_nests",
    "laser_nest_revisions",
    "documents",
    "work_orders",
    "engineering_change_orders",
)

CARRIED_FROM_INDEX_SQL = (
    "CREATE UNIQUE INDEX uq_part_change_entries_company_carried_from ON part_change_entries "
    "(company_id, carried_from_entry_id, component_part_id) WHERE carried_from_entry_id IS NOT NULL"
)
REQUEST_KEY_INDEX_SQL = (
    "CREATE UNIQUE INDEX uq_part_change_entries_company_request_key ON part_change_entries "
    "(company_id, request_key) WHERE request_key IS NOT NULL"
)


def _load(filename):
    spec = importlib.util.spec_from_file_location(filename.removesuffix(".py"), VERSIONS / filename)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def module():
    return _load(FILENAME)


def _bind(migration, connection):
    migration.op = Operations(MigrationContext.configure(connection))
    return migration


def _ws(text):
    return None if text is None else " ".join(text.replace('"', "").split())


def _index_sql(connection, name):
    row = connection.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :n"), {"n": name}
    ).first()
    return None if row is None else _ws(row[0])


def _entry(**overrides):
    row = {
        "company_id": 1,
        "part_id": 1,
        "part_revision": "A",
        "kind": "engineering_change",
        "status": "recorded",
        "description": "Trim 1 in off item 7-2 on the ZZ-100-TEST-A DXF.",
        "scope": "all_units",
        "author_id": 1,
        "occurred_on": date(2026, 12, 12),
        "source": "app",
        "created_at": NOW,
        "updated_at": NOW,
        "version": 1,
    }
    return row | overrides


def _build_142(connection):
    for table in REFERENCED:
        connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
    connection.execute(sa.text("INSERT INTO companies VALUES (1), (2)"))
    connection.execute(sa.text("INSERT INTO users VALUES (1), (2)"))
    connection.execute(sa.text("INSERT INTO parts VALUES (1), (2), (3), (4)"))
    _bind(_load(BASE_FILENAME), connection).upgrade()


@pytest.fixture
def engine(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "part-change-carried-from.db"}')

    @sa.event.listens_for(engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    yield engine
    engine.dispose()


@pytest.fixture
def local_migration(engine):
    with engine.begin() as connection:
        _build_142(connection)
        # A pre-146 row that must survive every rebuild untouched.
        entries = sa.Table(ENTRIES, sa.MetaData(), autoload_with=connection)
        connection.execute(entries.insert().values(**_entry(request_key="ZZ-key-0001")))
        migration = _bind(module(), connection)
        migration.upgrade()
        yield connection, migration


def _insert(connection, **overrides):
    entries = sa.Table(ENTRIES, sa.MetaData(), autoload_with=connection)
    connection.execute(entries.insert().values(**_entry(**overrides)))


def _refused(connection, **overrides):
    with pytest.raises(IntegrityError):
        with connection.begin_nested():
            _insert(connection, **overrides)


def test_revision_chain_is_the_assigned_one():
    migration = module()
    assert migration.revision == "146_part_change_carried_from"
    assert migration.down_revision == "145_part_same_as"
    assert len(migration.revision) <= 32


def test_upgrade_adds_the_column_fk_check_and_partial_index(local_migration):
    connection, migration = local_migration
    inspector = sa.inspect(connection)
    column = {c["name"]: c for c in inspector.get_columns(ENTRIES)}[migration.COLUMN]
    assert column["nullable"] and str(column["type"]) == "INTEGER"
    fk = {fk["name"]: fk for fk in inspector.get_foreign_keys(ENTRIES)}[migration.FK]
    assert fk["constrained_columns"] == [migration.COLUMN]
    assert fk["referred_table"] == ENTRIES and fk["referred_columns"] == ["id"]
    assert not (fk.get("options") or {}).get("ondelete")
    checks = {c["name"]: _ws(c["sqltext"]) for c in inspector.get_check_constraints(ENTRIES)}
    assert checks[migration.CHECK] == migration.CHECK_TEXT
    # Both partial indexes keep their WHERE (the rebuild must not re-create the request-key one bare).
    assert _index_sql(connection, migration.INDEX) == CARRIED_FROM_INDEX_SQL
    assert _index_sql(connection, migration.REQUEST_KEY_INDEX) == REQUEST_KEY_INDEX_SQL
    # The two existing self-FKs and the events table's FK still point at part_change_entries.
    names = {fk["name"]: fk["referred_table"] for fk in inspector.get_foreign_keys(ENTRIES)}
    assert names["fk_part_change_entries_implemented_by"] == ENTRIES
    assert names["fk_part_change_entries_superseded_by"] == ENTRIES
    assert {fk["referred_table"] for fk in inspector.get_foreign_keys("part_change_events")} >= {ENTRIES}
    # The pre-146 row survived with a NULL link.
    row = connection.execute(sa.text(f"SELECT request_key, {migration.COLUMN} FROM {ENTRIES}")).one()
    assert tuple(row) == ("ZZ-key-0001", None)


def test_the_database_holds_one_copy_per_source_and_component(local_migration):
    connection, migration = local_migration
    # Source 1 exists (fixture). Copies of it on two different components are two rows.
    _insert(connection, part_id=2, component_part_id=3, carried_from_entry_id=1)
    _insert(connection, part_id=2, component_part_id=4, carried_from_entry_id=1)
    # The same source + component in another company is a different key (company_id leads).
    _insert(connection, company_id=2, part_id=2, component_part_id=3, carried_from_entry_id=1)
    # Entries that are not copies never collide (the index is partial).
    _insert(connection, part_id=2, component_part_id=3)
    _insert(connection, part_id=2, component_part_id=3)
    _refused(connection, part_id=4, component_part_id=3, carried_from_entry_id=1)  # second copy
    _refused(connection, part_id=2, carried_from_entry_id=1)  # a copy must name its component
    _refused(connection, part_id=2, component_part_id=3, carried_from_entry_id=999)  # no such entry
    # The request-key index is still partial AND unique after the rebuild.
    _insert(connection, part_id=2, request_key=None)
    _refused(connection, part_id=2, request_key="ZZ-key-0001")


def test_replay_is_a_no_op_and_each_guard_is_independent(local_migration):
    connection, migration = local_migration
    statements = []

    def _record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", _record)
    try:
        migration.upgrade()
    finally:
        sa.event.remove(connection, "before_cursor_execute", _record)
    assert not [s for s in statements if s.lstrip().upper().startswith(("CREATE", "DROP", "ALTER", "INSERT"))]

    # Drop the index and the CHECK: a re-run puts back exactly those.
    connection.execute(sa.text(f"DROP INDEX {migration.INDEX}"))
    with migration.op.batch_alter_table(ENTRIES) as batch:
        batch.drop_constraint(migration.CHECK, type_="check")
    migration.upgrade()
    inspector = sa.inspect(connection)
    assert migration.CHECK in {c["name"] for c in inspector.get_check_constraints(ENTRIES)}
    assert _index_sql(connection, migration.INDEX) == CARRIED_FROM_INDEX_SQL
    assert _index_sql(connection, migration.REQUEST_KEY_INDEX) == REQUEST_KEY_INDEX_SQL
    assert [fk["name"] for fk in inspector.get_foreign_keys(ENTRIES)].count(migration.FK) == 1


def test_upgrade_over_a_create_all_schema_emits_no_ddl(engine):
    from app.db.database import Base
    from app.models.part_change import PartChangeEntry, PartChangeEvent

    with engine.begin() as connection:
        for table in REFERENCED:
            connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        Base.metadata.create_all(connection, tables=[PartChangeEntry.__table__, PartChangeEvent.__table__])
        before = {_ws(sql) for (sql,) in connection.execute(sa.text("SELECT sql FROM sqlite_master"))}
        statements = []

        def _record(_conn, _cursor, statement, *_args):
            statements.append(statement)

        sa.event.listen(connection, "before_cursor_execute", _record)
        try:
            _bind(module(), connection).upgrade()
        finally:
            sa.event.remove(connection, "before_cursor_execute", _record)
        assert not [
            s
            for s in statements
            if s.lstrip().upper().startswith(("CREATE", "DROP", "ALTER", "PRAGMA LEGACY_ALTER_TABLE"))
        ]
        after = {_ws(sql) for (sql,) in connection.execute(sa.text("SELECT sql FROM sqlite_master"))}
        assert after == before
        assert CARRIED_FROM_INDEX_SQL in after and REQUEST_KEY_INDEX_SQL in after


def test_downgrade_removes_every_object_keeps_rows_and_reupgrade_rebuilds(local_migration):
    connection, migration = local_migration
    _insert(connection, part_id=2, component_part_id=3, carried_from_entry_id=1)
    migration.downgrade()
    inspector = sa.inspect(connection)
    assert migration.COLUMN not in {c["name"] for c in inspector.get_columns(ENTRIES)}
    assert migration.FK not in {fk["name"] for fk in inspector.get_foreign_keys(ENTRIES)}
    assert migration.CHECK not in {c["name"] for c in inspector.get_check_constraints(ENTRIES)}
    assert _index_sql(connection, migration.INDEX) is None
    assert _index_sql(connection, migration.REQUEST_KEY_INDEX) == REQUEST_KEY_INDEX_SQL
    # The copy stays as a plain entry; only the link column is lost.
    assert connection.execute(sa.text(f"SELECT count(*) FROM {ENTRIES}")).scalar() == 2
    migration.downgrade()  # a second downgrade finds nothing to drop

    migration.upgrade()
    assert _index_sql(connection, migration.INDEX) == CARRIED_FROM_INDEX_SQL
    assert _index_sql(connection, migration.REQUEST_KEY_INDEX) == REQUEST_KEY_INDEX_SQL
    rows = connection.execute(sa.text(f"SELECT {migration.COLUMN} FROM {ENTRIES}")).scalars().all()
    assert rows == [None, None]


def _render(migration, step):
    output = io.StringIO()
    migration.op = Operations(
        MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    )
    step()
    return output.getvalue()


def test_postgres_upgrade_renders_every_object_under_the_lock_timeout():
    migration = module()
    sql = _render(migration, migration.upgrade)
    assert sql.index("SET LOCAL lock_timeout = '5s'") < sql.index("ALTER TABLE part_change_entries ADD COLUMN")
    assert "ALTER TABLE part_change_entries ADD COLUMN carried_from_entry_id INTEGER" in sql
    assert (
        "ALTER TABLE part_change_entries ADD CONSTRAINT fk_part_change_entries_carried_from "
        "FOREIGN KEY(carried_from_entry_id) REFERENCES part_change_entries (id)"
    ) in sql
    assert (
        "ALTER TABLE part_change_entries ADD CONSTRAINT ck_part_change_entries_carried_from "
        "CHECK (carried_from_entry_id IS NULL OR component_part_id IS NOT NULL)"
    ) in sql
    assert CARRIED_FROM_INDEX_SQL in _ws(sql)
    assert "SET LOCAL lock_timeout = DEFAULT" in sql
    # Postgres never rebuilds, so the request-key index is never touched; no new table, so no RLS.
    for word in ("request_key", "ON DELETE", "ROW LEVEL SECURITY", "REVOKE", "anon", "authenticated", "service_role"):
        assert word not in sql
    assert "UPDATE " not in sql and "INSERT " not in sql


def test_postgres_downgrade_drops_the_index_first():
    migration = module()
    sql = _render(migration, migration.downgrade)
    assert sql.index("DROP INDEX uq_part_change_entries_company_carried_from") < sql.index(
        "DROP CONSTRAINT ck_part_change_entries_carried_from"
    )
    assert "DROP CONSTRAINT fk_part_change_entries_carried_from" in sql
    assert "ALTER TABLE part_change_entries DROP COLUMN carried_from_entry_id" in sql
    assert "request_key" not in sql


def test_model_mirrors_the_migration():
    from app.models import part_change
    from app.models.part_change import PartChangeEntry

    migration = module()
    base = _load(BASE_FILENAME)
    assert part_change.CARRIED_FROM_CHECK == migration.CHECK_TEXT
    assert part_change.CARRIED_FROM_PREDICATE == migration.PREDICATE
    assert part_change.CARRIED_FROM_UNIQUE_INDEX == migration.INDEX
    assert part_change.CARRIED_FROM_FK == migration.FK
    # The request-key index 146 re-creates on SQLite is 142's, frozen identically.
    assert (migration.REQUEST_KEY_INDEX, migration.REQUEST_KEY_COLUMNS, migration.REQUEST_KEY_PREDICATE) == (
        base.REQUEST_KEY_INDEX,
        base.REQUEST_KEY_COLUMNS,
        base.REQUEST_KEY_PREDICATE,
    )

    table = PartChangeEntry.__table__
    column = table.c.carried_from_entry_id
    assert column.nullable and isinstance(column.type, sa.Integer)
    (fk,) = column.foreign_keys
    assert fk.name == migration.FK and fk.target_fullname == "part_change_entries.id" and fk.ondelete is None
    checks = {c.name: str(c.sqltext) for c in table.constraints if isinstance(c, sa.CheckConstraint)}
    assert checks[migration.CHECK] == migration.CHECK_TEXT
    index = next(i for i in table.indexes if i.name == migration.INDEX)
    assert index.unique and [c.name for c in index.columns] == migration.INDEX_COLUMNS
    # The predicate is declared for BOTH dialects; dialect-compiled, never executed.
    for dialect in (postgresql.dialect(), sqlite.dialect()):
        assert _ws(str(CreateIndex(index).compile(dialect=dialect))) == CARRIED_FROM_INDEX_SQL
