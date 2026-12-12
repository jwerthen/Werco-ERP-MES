"""Migration 142: the part change log (``part_change_entries`` + append-only ``part_change_events``).

Two new tenant tables with named FKs (two ``ON DELETE SET NULL``, the rest plain), named CHECKs,
one composite unique and named indexes; on Postgres only, RLS / REVOKE for both and an
immutability function + two triggers for the events table, all outside every table guard. Every
object is guarded on its own. Postgres-only DDL is asserted by rendering it offline (``as_sql``),
never by executing it on SQLite. The model half must mirror all of it (the fresh-bootstrap test
diffs the full round-trip; these tests pin names, CHECK texts and DDL). Every value is synthetic.
"""

import importlib.util
import io
from datetime import date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).parents[1] / "alembic/versions"
FILENAME = "142_part_change_log.py"
ENTRIES = "part_change_entries"
EVENTS = "part_change_events"
NOW = datetime(2026, 12, 10, 12, 0)
pytestmark = [pytest.mark.unit]


def module():
    spec = importlib.util.spec_from_file_location(FILENAME.removesuffix(".py"), VERSIONS / FILENAME)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _reflect(connection, name):
    return sa.Table(name, sa.MetaData(), autoload_with=connection)


@pytest.fixture
def local_migration(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "part-change-log-migration.db"}')
    with engine.begin() as connection:
        for table in (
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
        ):
            connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text("INSERT INTO companies VALUES (1), (2)"))
        connection.execute(sa.text("INSERT INTO users VALUES (1), (2)"))
        connection.execute(sa.text("INSERT INTO parts VALUES (1), (2)"))
        connection.execute(sa.text("INSERT INTO work_orders VALUES (1)"))
        connection.execute(sa.text("INSERT INTO part_revisions VALUES (1)"))
        migration = module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        yield connection, migration
    engine.dispose()


def _entry(**overrides):
    row = {
        "company_id": 1,
        "part_id": 1,
        "part_revision": "A",
        "kind": "engineering_change",
        "status": "recorded",
        "description": "Trim 1 in off item 7-2 on the DXF.",
        "scope": "all_units",
        "author_id": 1,
        "occurred_on": date(2026, 12, 10),
        "source": "app",
        "created_at": NOW,
        "updated_at": NOW,
        "version": 1,
    }
    return row | overrides


def _event(**overrides):
    row = {
        "company_id": 1,
        "entry_id": 1,
        "kind": "recorded",
        "actor_id": 1,
        "changes": {},
        "created_at": NOW,
    }
    return row | overrides


def test_revision_chain_is_the_assigned_one():
    migration = module()
    assert migration.revision == "142_part_change_log"
    assert migration.down_revision == "141_wo_company_part_idx"
    assert len(migration.revision) <= 32


def test_upgrade_creates_both_empty_tables_with_every_named_object(local_migration):
    connection, migration = local_migration
    inspector = sa.inspect(connection)
    for table, indexes, checks, fks in (
        (ENTRIES, migration.ENTRY_INDEXES, migration.ENTRY_CHECKS, migration.ENTRY_FKS),
        (EVENTS, migration.EVENT_INDEXES, migration.EVENT_CHECKS, migration.EVENT_FKS),
    ):
        assert connection.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar() == 0
        expected_indexes = {name: tuple(columns) for name, columns in indexes}
        if table == ENTRIES:
            expected_indexes[migration.REQUEST_KEY_INDEX] = tuple(migration.REQUEST_KEY_COLUMNS)
        assert {i["name"]: tuple(i["column_names"]) for i in inspector.get_indexes(table)} == expected_indexes
        assert {c["name"]: " ".join(c["sqltext"].split()) for c in inspector.get_check_constraints(table)} == dict(
            checks
        )
        reflected = {
            (
                fk["name"],
                tuple(fk["constrained_columns"]),
                fk["referred_table"],
                (fk.get("options") or {}).get("ondelete"),
            )
            for fk in inspector.get_foreign_keys(table)
        }
        assert reflected == {(name, (local,), referred, ondelete) for name, local, referred, ondelete in fks} | {
            (None, ("company_id",), "companies", None)
        }
        triggers = connection.execute(
            sa.text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :t"), {"t": table}
        )
        assert triggers.all() == []  # Postgres only
    assert {(u["name"], tuple(u["column_names"])) for u in inspector.get_unique_constraints(ENTRIES)} == {
        ("uq_part_change_entries_company_import_ref", ("company_id", "import_source_ref"))
    }


def test_entry_checks_hold_the_kind_status_and_closure_rules(local_migration):
    connection, _ = local_migration
    table = _reflect(connection, ENTRIES)
    good = (
        _entry(),
        _entry(status="needs_reconfirmation"),
        _entry(kind="floor_suggestion", status="open", author_id=None, legacy_initials="xyz"),
        _entry(scope="this_unit_only", unit_number="TU-1000-A"),
        _entry(status="verified", verified_by=2, verified_work_order_id=1),
        _entry(status="verified", verified_by=2, verified_unit_number="TU-1000-A"),
        # A legacy verification from the workbook has no work order and no verifier id.
        _entry(status="verified", source="import", import_source_ref="sheet-1!r7!c3", legacy_initials="xyz"),
    )
    for row in good:
        connection.execute(table.insert().values(**row))
    connection.execute(
        table.insert().values(**_entry(kind="floor_suggestion", status="implemented", implemented_by_entry_id=1))
    )
    for bad in (
        _entry(status="open"),  # a suggestion status on an engineering change
        _entry(kind="floor_suggestion", status="recorded"),
        _entry(kind="floor_suggestion", status="withdrawn"),
        _entry(kind="other"),
        _entry(kind="floor_suggestion", status="implemented"),  # implemented needs its change
        _entry(scope="this_unit_only"),  # needs a unit
        _entry(scope="some_units"),
        _entry(source="excel"),
        _entry(status="verified"),  # verified needs a verifier and a WO or unit
        _entry(status="verified", verified_by=2),
        _entry(author_id=None),  # an author or the workbook's initials
        _entry(description="   "),
        _entry(version=0),
        _entry(part_id=None),
        _entry(occurred_on=None),
        _entry(company_id=None),
        _entry(source="import", import_source_ref="sheet-1!r7!c3"),  # a re-import writes nothing
    ):
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(table.insert().values(**bad))
            pytest.fail(f"accepted an invalid row: {bad}")
    # NULL refs are distinct: app-created rows never collide on the import key.
    connection.execute(table.insert().values(**_entry()))
    connection.execute(
        table.insert().values(**_entry(company_id=2, source="import", import_source_ref="sheet-1!r7!c3"))
    )


def test_event_checks(local_migration):
    connection, _ = local_migration
    connection.execute(_reflect(connection, ENTRIES).insert().values(**_entry()))
    table = _reflect(connection, EVENTS)
    for kind in (
        "recorded",
        "edited",
        "status_changed",
        "responded",
        "verified",
        "reconfirmed",
        "imported",
        "withdrawn",
    ):
        connection.execute(table.insert().values(**_event(kind=kind)))
    connection.execute(table.insert().values(**_event(actor_id=None, legacy_initials="xyz")))
    for bad in (_event(kind="deleted"), _event(actor_id=None), _event(entry_id=None)):
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(table.insert().values(**bad))
            pytest.fail(f"accepted an invalid event: {bad}")


def test_replay_is_a_no_op_and_each_guard_is_independent(local_migration):
    connection, migration = local_migration
    migration.upgrade()
    connection.execute(sa.text("DROP INDEX ix_part_change_entries_company_status"))
    connection.execute(sa.text("DROP INDEX ix_part_change_events_entry_created"))
    migration.upgrade()  # a partial schema recovers exactly the missing objects
    names = {i["name"] for i in sa.inspect(connection).get_indexes(ENTRIES)}
    assert "ix_part_change_entries_company_status" in names
    assert "ix_part_change_events_entry_created" in {i["name"] for i in sa.inspect(connection).get_indexes(EVENTS)}
    assert len(sa.inspect(connection).get_unique_constraints(ENTRIES)) == 1


def test_a_table_built_without_its_constraints_gets_them(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "partial.db"}')
    migration = module()
    with engine.begin() as connection:
        for table in (
            "companies",
            "users",
            "parts",
            "part_revisions",
            "bom_items",
            "laser_nests",
            "laser_nest_revisions",
        ):
            connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        for table in ("documents", "work_orders", "engineering_change_orders"):
            connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        connection.execute(
            sa.text(
                "CREATE TABLE part_change_events (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, "
                "entry_id INTEGER NOT NULL, kind VARCHAR(30) NOT NULL, from_status VARCHAR(30), "
                "to_status VARCHAR(30), body TEXT, decision VARCHAR(30), work_order_id INTEGER, "
                "unit_number VARCHAR(50), actor_id INTEGER, actor_name VARCHAR(255), legacy_initials VARCHAR(20), "
                "occurred_on DATE, changes JSON NOT NULL, created_at DATETIME NOT NULL)"
            )
        )
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        inspector = sa.inspect(connection)
        assert {c["name"] for c in inspector.get_check_constraints(EVENTS)} == {n for n, _ in migration.EVENT_CHECKS}
        assert {fk["name"] for fk in inspector.get_foreign_keys(EVENTS)} == {n for n, *_ in migration.EVENT_FKS}
    engine.dispose()


def test_downgrade_removes_both_tables_and_reupgrade_rebuilds(local_migration):
    connection, migration = local_migration
    connection.execute(_reflect(connection, ENTRIES).insert().values(**_entry()))
    connection.execute(_reflect(connection, EVENTS).insert().values(**_event()))
    migration.downgrade()
    migration.downgrade()  # a second downgrade is a no-op
    inspector = sa.inspect(connection)
    assert not inspector.has_table(ENTRIES) and not inspector.has_table(EVENTS)
    migration.upgrade()
    assert sa.inspect(connection).has_table(ENTRIES) and sa.inspect(connection).has_table(EVENTS)


def _render(migration, step):
    output = io.StringIO()
    migration.op = Operations(
        MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    )
    step()
    return output.getvalue()


def test_postgres_upgrade_renders_every_object_rls_revoke_and_immutability():
    migration = module()
    sql = _render(migration, migration.upgrade)
    assert "SET LOCAL lock_timeout = '5s'" in sql and "SET LOCAL lock_timeout = DEFAULT" in sql
    for table, checks, fks, indexes in (
        (ENTRIES, migration.ENTRY_CHECKS, migration.ENTRY_FKS, migration.ENTRY_INDEXES),
        (EVENTS, migration.EVENT_CHECKS, migration.EVENT_FKS, migration.EVENT_INDEXES),
    ):
        assert f"CREATE TABLE {table}" in sql
        for name, text in checks:
            assert f"CONSTRAINT {name} CHECK ({text})" in sql
        for name, local, referred, ondelete in fks:
            clause = f"CONSTRAINT {name} FOREIGN KEY({local}) REFERENCES {referred} (id)"
            assert (clause + (f" ON DELETE {ondelete}" if ondelete else "")) in sql, name
        for name, columns in indexes:
            assert f"CREATE INDEX {name} ON {table} ({', '.join(columns)})" in sql
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in sql
        for role in ("PUBLIC", "anon", "authenticated"):
            assert f"REVOKE ALL ON TABLE {table} FROM {role}" in sql
            assert f"REVOKE ALL ON SEQUENCE {table}_id_seq FROM {role}" in sql
    assert "CONSTRAINT uq_part_change_entries_company_import_ref UNIQUE (company_id, import_source_ref)" in sql
    assert (
        "CREATE UNIQUE INDEX uq_part_change_entries_company_request_key ON part_change_entries "
        "(company_id, request_key) WHERE request_key IS NOT NULL"
    ) in sql
    for column in ("component_revision VARCHAR(20)", "component_part_revision_id INTEGER", "request_key VARCHAR(80)"):
        assert column in sql, column
    for role in ("anon", "authenticated"):
        assert f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql
    for line in sql.splitlines():
        if "FROM anon" in line or "FROM authenticated" in line:
            assert line.startswith(" "), line  # inside the pg_roles-guarded DO block
    assert "CREATE OR REPLACE FUNCTION part_change_events_refuse_mutation() RETURNS TRIGGER" in sql
    assert (
        f"CREATE TRIGGER trg_part_change_events_no_update_delete BEFORE UPDATE OR DELETE ON {EVENTS} "
        "FOR EACH ROW EXECUTE FUNCTION part_change_events_refuse_mutation()"
    ) in sql
    assert (
        f"CREATE TRIGGER trg_part_change_events_no_truncate BEFORE TRUNCATE ON {EVENTS} "
        "FOR EACH STATEMENT EXECUTE FUNCTION part_change_events_refuse_mutation()"
    ) in sql
    # Only the events table is immutable; the entries table carries no trigger.
    assert f"ON {ENTRIES} FOR EACH" not in sql
    assert "service_role" not in sql and "CREATE POLICY" not in sql
    assert "INSERT INTO" not in sql and "UPDATE " not in sql.replace("BEFORE UPDATE", "").replace(
        "ON DELETE SET NULL", ""
    )


def test_postgres_downgrade_drops_triggers_then_tables():
    migration = module()
    sql = _render(migration, migration.downgrade)
    order = [
        f"DROP TRIGGER IF EXISTS trg_part_change_events_no_truncate ON {EVENTS}",
        f"DROP TRIGGER IF EXISTS trg_part_change_events_no_update_delete ON {EVENTS}",
        "DROP FUNCTION IF EXISTS part_change_events_refuse_mutation()",
        f"DROP TABLE {EVENTS}",
        f"DROP TABLE {ENTRIES}",
    ]
    positions = [sql.index(statement) for statement in order]
    assert positions == sorted(positions)


def test_rls_and_triggers_are_outside_the_guards_in_source():
    source = (VERSIONS / FILENAME).read_text()
    upgrade_body = source[source.index("def upgrade()") : source.index("def downgrade()")]
    tail = upgrade_body[upgrade_body.index("# RLS / REVOKE") :]
    assert 'if _dialect() == "postgresql":' in tail
    assert "_security_statements(" in tail and "_immutability_statements()" in tail
    assert "_has_table" not in tail
    body = source[source.index("import sqlalchemy") :]
    assert "INSERT" not in body and ".update(" not in body and "bulk_insert" not in body


# --- model lock-step ---------------------------------------------------------------------


def test_model_check_texts_equal_the_frozen_migration_copies():
    from app.models import part_change

    migration = module()
    assert dict(migration.ENTRY_CHECKS) == {
        "ck_part_change_entries_kind_status": part_change.KIND_STATUS_CHECK,
        "ck_part_change_entries_scope": part_change.SCOPE_CHECK,
        "ck_part_change_entries_source": part_change.SOURCE_CHECK,
        "ck_part_change_entries_implemented": part_change.IMPLEMENTED_CHECK,
        "ck_part_change_entries_unit_scope": part_change.UNIT_SCOPE_CHECK,
        "ck_part_change_entries_verified": part_change.VERIFIED_CHECK,
        "ck_part_change_entries_author": part_change.AUTHOR_CHECK,
        "ck_part_change_entries_description": part_change.DESCRIPTION_CHECK,
        "ck_part_change_entries_version": part_change.VERSION_CHECK,
        "ck_part_change_entries_request_key": part_change.REQUEST_KEY_CHECK,
    }
    assert migration.REQUEST_KEY_INDEX == part_change.REQUEST_KEY_UNIQUE_INDEX
    assert migration.REQUEST_KEY_PREDICATE == part_change.REQUEST_KEY_PREDICATE
    assert part_change.SOURCES == ("app", "import", "kiosk")
    assert dict(migration.EVENT_CHECKS) == {
        "ck_part_change_events_kind": part_change.EVENT_KIND_CHECK,
        "ck_part_change_events_actor": part_change.EVENT_ACTOR_CHECK,
    }


# Later revisions that alter these tables. The model is the HEAD shape, so the parity test below
# applies them on top of 142 (146 adds ``carried_from_entry_id`` + its FK, CHECK and partial index).
LATER_REVISIONS = ("146_part_change_carried_from.py",)


def _apply_later_revisions(connection):
    for filename in LATER_REVISIONS:
        spec = importlib.util.spec_from_file_location(filename.removesuffix(".py"), VERSIONS / filename)
        later = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(later)
        later.op = Operations(MigrationContext.configure(connection))
        later.upgrade()


@pytest.mark.parametrize("model_name,table", [("PartChangeEntry", ENTRIES), ("PartChangeEvent", EVENTS)])
def test_model_tables_match_the_migration(local_migration, model_name, table):
    import app.models as models

    connection, _ = local_migration
    _apply_later_revisions(connection)
    mapped = getattr(models, model_name).__table__
    assert mapped.name == table
    inspector = sa.inspect(connection)
    columns = {column["name"]: column for column in inspector.get_columns(table)}
    assert set(columns) == set(mapped.columns.keys())
    for column in mapped.columns:
        reflected = columns[column.name]
        assert reflected["nullable"] == column.nullable, column.name
        assert str(reflected["type"]) == str(column.type), column.name
        assert reflected["default"] is None and column.server_default is None, column.name
    assert {row["name"]: tuple(row["column_names"]) for row in inspector.get_indexes(table)} == {
        index.name: tuple(column.name for column in index.columns) for index in mapped.indexes
    }
    assert {(u["name"], tuple(u["column_names"])) for u in inspector.get_unique_constraints(table)} == {
        (constraint.name, tuple(column.name for column in constraint.columns))
        for constraint in mapped.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }
    assert {c["name"]: " ".join(c["sqltext"].split()) for c in inspector.get_check_constraints(table)} == {
        constraint.name: str(constraint.sqltext)
        for constraint in mapped.constraints
        if isinstance(constraint, sa.CheckConstraint)
    }
    reflected_fks = {
        (fk["name"], tuple(fk["constrained_columns"]), fk["referred_table"], (fk.get("options") or {}).get("ondelete"))
        for fk in inspector.get_foreign_keys(table)
    }
    assert reflected_fks == {
        (fk.constraint.name, (fk.parent.name,), fk.column.table.name, fk.ondelete) for fk in mapped.foreign_keys
    }


def test_model_postgres_bootstrap_emits_the_same_security_and_immutability_ddl():
    from app.models import PartChangeEntry, PartChangeEvent

    for model, immutable in ((PartChangeEntry, False), (PartChangeEvent, True)):
        statements = []
        engine = sa.create_mock_engine(
            "postgresql://",
            lambda statement, *args, **kwargs: statements.append(str(statement.compile(dialect=engine.dialect))),
        )
        model.__table__.create(engine, checkfirst=False)
        sql = " ".join(" ".join(statements).split())
        table = model.__tablename__
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in sql
        for role in ("PUBLIC", "anon", "authenticated"):
            assert f"REVOKE ALL ON TABLE {table} FROM {role}" in sql
            assert f"REVOKE ALL ON SEQUENCE {table}_id_seq FROM {role}" in sql
        for role in ("anon", "authenticated"):
            assert f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql
        assert "service_role" not in sql and "CREATE POLICY" not in sql
        trigger = (
            f"CREATE TRIGGER trg_part_change_events_no_update_delete BEFORE UPDATE OR DELETE ON {EVENTS} "
            "FOR EACH ROW EXECUTE FUNCTION part_change_events_refuse_mutation()"
        )
        assert (trigger in sql) is immutable
        if immutable:
            assert (
                f"CREATE TRIGGER trg_part_change_events_no_truncate BEFORE TRUNCATE ON {EVENTS} "
                "FOR EACH STATEMENT EXECUTE FUNCTION part_change_events_refuse_mutation()"
            ) in sql


def test_orm_refuses_update_and_delete_of_an_event():
    from app.models import PartChangeEvent, part_change

    for refused in ("before_update", "before_delete"):
        assert sa.event.contains(PartChangeEvent, refused, part_change._refuse_event_mutation), refused
    with pytest.raises(ValueError, match=part_change.IMMUTABLE_MESSAGE):
        part_change._refuse_event_mutation(None, None, PartChangeEvent(kind="recorded"))


def test_entry_label_is_computed_never_stored():
    from app.models.part_change import PartChangeEntry, entry_label

    assert entry_label(7) == "CL-0007" and entry_label(12345) == "CL-12345"
    assert "label" not in PartChangeEntry.__table__.columns


# --- request_key / component revision / kiosk (folded in before 142 was first applied) ------------


def test_kiosk_source_and_request_key_rules_hold_in_the_database(local_migration):
    connection, _ = local_migration
    table = _reflect(connection, ENTRIES)
    connection.execute(table.insert().values(**_entry(kind="floor_suggestion", status="open", source="kiosk")))
    connection.execute(table.insert().values(**_entry(request_key="zz-key-0001")))
    connection.execute(table.insert().values(**_entry(request_key="z" * 80)))
    connection.execute(table.insert().values(**_entry(company_id=2, request_key="zz-key-0001")))  # per company
    connection.execute(table.insert().values(**_entry()))  # NULL keys never collide
    connection.execute(table.insert().values(**_entry()))
    connection.execute(
        table.insert().values(
            **_entry(component_part_id=2, component_revision="C", component_part_revision_id=1, find_number="7-2")
        )
    )
    for bad in (
        _entry(request_key="zz-key-0001"),  # same company, same key
        _entry(request_key="short7c"),  # 7 chars
        _entry(request_key="z" * 81),
        _entry(source="badge"),
    ):
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(table.insert().values(**bad))
            pytest.fail(f"accepted an invalid row: {bad}")


def test_the_request_key_index_is_partial_and_unique_on_sqlite(local_migration):
    connection, migration = local_migration
    sql = connection.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :n"), {"n": migration.REQUEST_KEY_INDEX}
    ).scalar()
    normalized = " ".join(sql.split())
    assert normalized.startswith("CREATE UNIQUE INDEX uq_part_change_entries_company_request_key")
    assert normalized.endswith("WHERE request_key IS NOT NULL")


def test_the_model_request_key_index_compiles_with_its_postgres_predicate():
    from sqlalchemy.dialects import postgresql, sqlite
    from sqlalchemy.schema import CreateIndex

    from app.models.part_change import REQUEST_KEY_UNIQUE_INDEX, PartChangeEntry

    (index,) = [i for i in PartChangeEntry.__table__.indexes if i.name == REQUEST_KEY_UNIQUE_INDEX]
    for dialect in (postgresql.dialect(), sqlite.dialect()):
        compiled = " ".join(str(CreateIndex(index).compile(dialect=dialect)).split())
        assert compiled == (
            "CREATE UNIQUE INDEX uq_part_change_entries_company_request_key ON part_change_entries "
            "(company_id, request_key) WHERE request_key IS NOT NULL"
        ), compiled


def test_a_rerun_restores_a_missing_fk_check_and_request_key_index(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "guards.db"}')
    migration = module()
    with engine.begin() as connection:
        for table in (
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
        ):
            connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        # Each object is guarded on its own (088 style): drop three and a re-run puts back only those.
        with migration.op.batch_alter_table(ENTRIES) as batch:
            batch.drop_constraint("fk_part_change_entries_component_part_revision", type_="foreignkey")
            batch.drop_constraint("ck_part_change_entries_request_key", type_="check")
        migration.op.drop_index(migration.REQUEST_KEY_INDEX, ENTRIES)
        assert migration.REQUEST_KEY_INDEX not in {i["name"] for i in sa.inspect(connection).get_indexes(ENTRIES)}
        migration.upgrade()
        inspector = sa.inspect(connection)
        assert {"component_revision", "component_part_revision_id", "request_key"} <= {
            c["name"] for c in inspector.get_columns(ENTRIES)
        }
        assert "fk_part_change_entries_component_part_revision" in {
            fk["name"] for fk in inspector.get_foreign_keys(ENTRIES)
        }
        assert "ck_part_change_entries_request_key" in {c["name"] for c in inspector.get_check_constraints(ENTRIES)}
        assert migration.REQUEST_KEY_INDEX in {i["name"] for i in inspector.get_indexes(ENTRIES)}
    engine.dispose()
