"""Migration 143: ``laser_nest_parts`` (the nest <-> part link) + append-only ``laser_nest_part_records``.

Two new tenant tables with named FKs (one ``ON DELETE CASCADE``, one ``SET NULL``, the rest plain),
named CHECKs, one composite unique and named indexes; on Postgres only, RLS / REVOKE for both and
an immutability function + two triggers for the ledger, all outside every table guard. Every
object is guarded on its own. Postgres-only DDL is asserted by rendering it offline (``as_sql``),
never by executing it on SQLite. The model half must mirror all of it. Every value is synthetic.
"""

import importlib.util
import io
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).parents[1] / "alembic/versions"
FILENAME = "143_laser_nest_parts.py"
PARTS = "laser_nest_parts"
RECORDS = "laser_nest_part_records"
NOW = datetime(2026, 12, 11, 12, 0)
pytestmark = [pytest.mark.unit]


def module():
    spec = importlib.util.spec_from_file_location(FILENAME.removesuffix(".py"), VERSIONS / FILENAME)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _reflect(connection, name):
    return sa.Table(name, sa.MetaData(), autoload_with=connection)


REFERENCED = ("companies", "users", "parts", "bom_items", "laser_nests", "documents")


@pytest.fixture
def local_migration(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "laser-nest-parts-migration.db"}')

    @sa.event.listens_for(engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    with engine.begin() as connection:
        for table in REFERENCED:
            connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        for table in REFERENCED:
            connection.execute(sa.text(f"INSERT INTO {table} VALUES (1), (2)"))
        migration = module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        yield connection, migration
    engine.dispose()


def _part_row(**overrides):
    row = {
        "company_id": 1,
        "laser_nest_id": 1,
        "row_index": 1,
        "part_id": 1,
        "unit_part_id": 2,
        "bom_item_id": 1,
        "find_number": "7",
        "find_flags": [],
        "reference_raw": "TEST-A_ITEM 7_ZZ BRACKET",
        "sheet_qty": 6,
        "total_qty": 12,
        "missing_qty": 0,
        "runs_at_parse": 3,
        "match_source": "parsed",
        "status": "proposed",
        "created_at": NOW,
        "updated_at": NOW,
        "version": 1,
    }
    return row | overrides


def _record_row(**overrides):
    row = {
        "company_id": 1,
        "event": "confirmed",
        "laser_nest_id": 99,
        "work_order_id": 98,
        "nest_label": "99001",
        "part_id": 1,
        "document_id": 1,
        "created_at": NOW,
    }
    return row | overrides


def test_revision_chain_is_the_assigned_one():
    migration = module()
    assert migration.revision == "143_laser_nest_parts"
    assert migration.down_revision == "142_part_change_log"
    assert len(migration.revision) <= 32


def test_upgrade_creates_both_empty_tables_with_every_named_object(local_migration):
    connection, migration = local_migration
    inspector = sa.inspect(connection)
    for table, indexes, checks, fks in (
        (PARTS, migration.PART_INDEXES, migration.PART_CHECKS, migration.PART_FKS),
        (RECORDS, migration.RECORD_INDEXES, migration.RECORD_CHECKS, migration.RECORD_FKS),
    ):
        assert connection.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar() == 0
        assert {i["name"]: tuple(i["column_names"]) for i in inspector.get_indexes(table)} == {
            name: tuple(columns) for name, columns in indexes
        }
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
    # The ledger's nest and work order carry no FK, on purpose.
    assert not {fk["constrained_columns"][0] for fk in inspector.get_foreign_keys(RECORDS)} & {
        "laser_nest_id",
        "work_order_id",
    }
    assert {(u["name"], tuple(u["column_names"])) for u in inspector.get_unique_constraints(PARTS)} == {
        ("uq_laser_nest_parts_company_nest_row", ("company_id", "laser_nest_id", "row_index"))
    }
    # Row index is unique per nest -- part_id is NOT (one part can be cut from two DXFs).
    assert all("part_id" not in u["column_names"] for u in inspector.get_unique_constraints(PARTS))


def test_part_checks_tie_part_id_to_the_status(local_migration):
    connection, _ = local_migration
    table = _reflect(connection, PARTS)
    connection.execute(table.insert().values(**_part_row()))
    connection.execute(
        table.insert().values(**_part_row(row_index=2, part_id=None, bom_item_id=None, status="unmatched"))
    )
    # Two rows of one nest may name the same part.
    connection.execute(table.insert().values(**_part_row(row_index=3)))
    for bad in (
        _part_row(row_index=4, part_id=None, status="proposed"),
        _part_row(row_index=4, status="unmatched"),
        _part_row(row_index=4, status="confirmed"),  # no confirmed_at
        _part_row(row_index=4, match_source="guessed"),
        _part_row(row_index=4, status="maybe"),
        _part_row(row_index=0),
        _part_row(row_index=4, version=0),
        _part_row(row_index=1),  # duplicate (company, nest, row)
    ):
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(table.insert().values(**bad))
    connection.execute(
        table.insert().values(**_part_row(row_index=4, status="confirmed", confirmed_by=1, confirmed_at=NOW))
    )


def test_nest_delete_cascades_and_bom_line_delete_sets_null(local_migration):
    connection, _ = local_migration
    table = _reflect(connection, PARTS)
    connection.execute(table.insert().values(**_part_row()))
    connection.execute(sa.text("DELETE FROM bom_items WHERE id = 1"))
    assert connection.execute(sa.text(f"SELECT bom_item_id FROM {PARTS}")).scalar() is None
    connection.execute(sa.text("DELETE FROM laser_nests WHERE id = 1"))
    assert connection.execute(sa.text(f"SELECT count(*) FROM {PARTS}")).scalar() == 0


def test_record_event_check_and_required_part(local_migration):
    connection, _ = local_migration
    table = _reflect(connection, RECORDS)
    for event in ("confirmed", "replaced", "superseded_by_import", "work_order_deleted"):
        connection.execute(table.insert().values(**_record_row(event=event)))
    for bad in (_record_row(event="nest_completed"), _record_row(part_id=None), _record_row(nest_label=None)):
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(table.insert().values(**bad))
    # The document a record names cannot be deleted out from under it.
    with pytest.raises(IntegrityError):
        with connection.begin_nested():
            connection.execute(sa.text("DELETE FROM documents WHERE id = 1"))


def test_replay_is_a_no_op_and_each_guard_is_independent(local_migration):
    connection, migration = local_migration
    migration.upgrade()
    connection.execute(sa.text("DROP INDEX ix_laser_nest_parts_company_status"))
    connection.execute(sa.text("DROP INDEX ix_laser_nest_part_records_company_part"))
    migration.upgrade()
    assert "ix_laser_nest_parts_company_status" in {i["name"] for i in sa.inspect(connection).get_indexes(PARTS)}
    assert "ix_laser_nest_part_records_company_part" in {i["name"] for i in sa.inspect(connection).get_indexes(RECORDS)}
    assert len(sa.inspect(connection).get_unique_constraints(PARTS)) == 1


def test_a_table_built_without_its_constraints_gets_them(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "partial.db"}')
    migration = module()
    with engine.begin() as connection:
        for table in REFERENCED:
            connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        connection.execute(
            sa.text(
                "CREATE TABLE laser_nest_part_records (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, "
                "event VARCHAR(30) NOT NULL, laser_nest_id INTEGER, work_order_id INTEGER, "
                "work_order_number VARCHAR(50), unit_number VARCHAR(50), cnc_number VARCHAR(100), "
                "nest_label VARCHAR(255) NOT NULL, nest_revision_label VARCHAR(10), document_id INTEGER, "
                "part_id INTEGER NOT NULL, unit_part_id INTEGER, find_number VARCHAR(20), "
                "reference_raw VARCHAR(255), sheet_qty INTEGER, total_qty INTEGER, missing_qty INTEGER, "
                "planned_runs INTEGER, completed_runs FLOAT, link_confirmed_by INTEGER, "
                "link_confirmed_at DATETIME, created_by INTEGER, created_at DATETIME NOT NULL)"
            )
        )
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        inspector = sa.inspect(connection)
        assert {c["name"] for c in inspector.get_check_constraints(RECORDS)} == {n for n, _ in migration.RECORD_CHECKS}
        assert {fk["name"] for fk in inspector.get_foreign_keys(RECORDS)} == {n for n, *_ in migration.RECORD_FKS}
    engine.dispose()


def test_downgrade_removes_both_tables_and_reupgrade_rebuilds(local_migration):
    connection, migration = local_migration
    connection.execute(_reflect(connection, PARTS).insert().values(**_part_row()))
    connection.execute(_reflect(connection, RECORDS).insert().values(**_record_row()))
    migration.downgrade()
    migration.downgrade()  # a second downgrade is a no-op
    inspector = sa.inspect(connection)
    assert not inspector.has_table(PARTS) and not inspector.has_table(RECORDS)
    migration.upgrade()
    assert sa.inspect(connection).has_table(PARTS) and sa.inspect(connection).has_table(RECORDS)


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
        (PARTS, migration.PART_CHECKS, migration.PART_FKS, migration.PART_INDEXES),
        (RECORDS, migration.RECORD_CHECKS, migration.RECORD_FKS, migration.RECORD_INDEXES),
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
    assert "CONSTRAINT uq_laser_nest_parts_company_nest_row UNIQUE (company_id, laser_nest_id, row_index)" in sql
    for role in ("anon", "authenticated"):
        assert f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql
    for line in sql.splitlines():
        if "FROM anon" in line or "FROM authenticated" in line:
            assert line.startswith(" "), line  # inside the pg_roles-guarded DO block
    assert "CREATE OR REPLACE FUNCTION laser_nest_part_records_refuse_mutation() RETURNS TRIGGER" in sql
    assert (
        f"CREATE TRIGGER trg_laser_nest_part_records_no_update_delete BEFORE UPDATE OR DELETE ON {RECORDS} "
        "FOR EACH ROW EXECUTE FUNCTION laser_nest_part_records_refuse_mutation()"
    ) in sql
    assert (
        f"CREATE TRIGGER trg_laser_nest_part_records_no_truncate BEFORE TRUNCATE ON {RECORDS} "
        "FOR EACH STATEMENT EXECUTE FUNCTION laser_nest_part_records_refuse_mutation()"
    ) in sql
    assert f"ON {PARTS} FOR EACH" not in sql  # the live link is editable; only the ledger is immutable
    assert "service_role" not in sql and "CREATE POLICY" not in sql
    assert "INSERT INTO" not in sql


def test_postgres_downgrade_drops_triggers_then_tables():
    migration = module()
    sql = _render(migration, migration.downgrade)
    order = [
        f"DROP TRIGGER IF EXISTS trg_laser_nest_part_records_no_truncate ON {RECORDS}",
        f"DROP TRIGGER IF EXISTS trg_laser_nest_part_records_no_update_delete ON {RECORDS}",
        "DROP FUNCTION IF EXISTS laser_nest_part_records_refuse_mutation()",
        f"DROP TABLE {RECORDS}",
        f"DROP TABLE {PARTS}",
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
    from app.models import laser_nest_part

    migration = module()
    assert dict(migration.PART_CHECKS) == {
        "ck_laser_nest_parts_status": laser_nest_part.STATUS_CHECK,
        "ck_laser_nest_parts_confirmed": laser_nest_part.CONFIRMED_CHECK,
        "ck_laser_nest_parts_match_source": laser_nest_part.MATCH_SOURCE_CHECK,
        "ck_laser_nest_parts_version": laser_nest_part.VERSION_CHECK,
        "ck_laser_nest_parts_row_index": laser_nest_part.ROW_INDEX_CHECK,
    }
    assert dict(migration.RECORD_CHECKS) == {"ck_laser_nest_part_records_event": laser_nest_part.RECORD_EVENT_CHECK}


@pytest.mark.parametrize("model_name,table", [("LaserNestPart", PARTS), ("LaserNestPartRecord", RECORDS)])
def test_model_tables_match_the_migration(local_migration, model_name, table):
    import app.models as models

    connection, _ = local_migration
    mapped = getattr(models, model_name).__table__
    assert mapped.name == table
    inspector = sa.inspect(connection)
    columns = {column["name"]: column for column in inspector.get_columns(table)}
    assert set(columns) == set(mapped.columns.keys())
    for column in mapped.columns:
        reflected = columns[column.name]
        assert reflected["nullable"] == column.nullable, column.name
        assert str(reflected["type"]) == str(column.type), column.name
        model_default = column.server_default.arg if column.server_default is not None else None
        reflected_default = (reflected["default"] or "").strip("'") or None
        assert reflected_default == model_default, column.name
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
    from app.models import LaserNestPart, LaserNestPartRecord

    for model, immutable in ((LaserNestPart, False), (LaserNestPartRecord, True)):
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
            f"CREATE TRIGGER trg_laser_nest_part_records_no_update_delete BEFORE UPDATE OR DELETE ON {RECORDS} "
            "FOR EACH ROW EXECUTE FUNCTION laser_nest_part_records_refuse_mutation()"
        )
        assert (trigger in sql) is immutable


def test_orm_refuses_update_and_delete_of_a_record():
    from app.models import LaserNestPartRecord, laser_nest_part

    for refused in ("before_update", "before_delete"):
        assert sa.event.contains(LaserNestPartRecord, refused, laser_nest_part._refuse_record_mutation), refused
    with pytest.raises(ValueError, match=laser_nest_part.IMMUTABLE_MESSAGE):
        laser_nest_part._refuse_record_mutation(None, None, LaserNestPartRecord(event="confirmed"))


def test_the_orm_relationship_cascades_nest_deletes():
    from app.models import LaserNest

    relationship = LaserNest.parts.property
    assert relationship.cascade.delete and relationship.cascade.delete_orphan
