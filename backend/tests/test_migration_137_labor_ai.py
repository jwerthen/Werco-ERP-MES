"""Migration 137: the Labor AI tables plus nullable columns on time entries and operations.

Four new tenant tables (no row seeded), four nullable ``time_entries`` columns and three
nullable ``work_order_operations`` columns, never backfilled. Every object is guarded on its
own; RLS / REVOKE run outside the guards (Postgres only) and name the Supabase roles only
under ``pg_roles`` checks. The models mirror the migration so ``create_all`` builds the same
schema.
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
from app.models.labor_ai import LaborAiDecision, LaborAiSettings, LaborAiState, LaborTimeStandard
from app.models.time_entry import TimeEntry
from app.models.work_order import WorkOrderOperation

VERSIONS = Path(__file__).parents[1] / "alembic/versions"
FILENAME = "137_labor_ai.py"
NEW_MODELS = (LaborAiSettings, LaborAiState, LaborTimeStandard, LaborAiDecision)
TIME_ENTRY_COLUMNS = (
    "clock_out_source",
    "approval_source",
    "still_working_confirmed_at",
    "operator_stopped_confirmed_at",
)
OPERATION_COLUMNS = ("estimate_source", "estimate_filled_at", "estimate_basis")
NOW = datetime(2026, 12, 5, 12, 0)
pytestmark = [pytest.mark.unit]


def module():
    spec = importlib.util.spec_from_file_location(FILENAME.removesuffix(".py"), VERSIONS / FILENAME)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _index_names(connection, table):
    rows = connection.execute(
        sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"), {"t": table}
    )
    return {row[0] for row in rows}


@pytest.fixture
def local_migration(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "labor-ai-migration.db"}')
    with engine.begin() as connection:
        connection.execute(sa.text("PRAGMA foreign_keys=ON"))
        for ddl in (
            "CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE work_centers (id INTEGER PRIMARY KEY, code TEXT)",
            "CREATE TABLE parts (id INTEGER PRIMARY KEY, part_number TEXT)",
            "CREATE TABLE work_order_operations (id INTEGER PRIMARY KEY, company_id INTEGER, name TEXT, "
            "run_time_hours FLOAT)",
            "CREATE TABLE time_entries (id INTEGER PRIMARY KEY, company_id INTEGER, user_id INTEGER, "
            "clock_in DATETIME, clock_out DATETIME)",
        ):
            connection.execute(sa.text(ddl))
        connection.execute(sa.text("INSERT INTO companies VALUES (1, 'A'), (2, 'B')"))
        connection.execute(sa.text("INSERT INTO users VALUES (1, 'Admin')"))
        connection.execute(sa.text("INSERT INTO work_centers VALUES (10, 'LASER-1')"))
        connection.execute(sa.text("INSERT INTO parts VALUES (5, 'P-100')"))
        connection.execute(sa.text("INSERT INTO work_order_operations VALUES (1, 1, 'Cut', 0)"))
        connection.execute(sa.text("INSERT INTO time_entries VALUES (1, 1, 1, '2026-12-01 08:00', NULL)"))
        migration = module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        yield connection, migration
    engine.dispose()


def table(connection, name):
    return sa.Table(name, sa.MetaData(), autoload_with=connection)


def _columns(connection, name):
    return {c["name"] for c in sa.inspect(connection).get_columns(name)}


def test_revision_chain_is_the_assigned_one():
    migration = module()
    assert migration.revision == "137_labor_ai"
    assert migration.down_revision == "136_wo_template_plan_snapshot"
    assert len(migration.revision) <= 32


def test_upgrade_adds_tables_and_nullable_columns_without_data(local_migration):
    connection, _ = local_migration
    inspector = sa.inspect(connection)
    for model in NEW_MODELS:
        assert inspector.has_table(model.__tablename__)
        assert connection.execute(sa.text(f"SELECT count(*) FROM {model.__tablename__}")).scalar() == 0
    assert set(TIME_ENTRY_COLUMNS) <= _columns(connection, "time_entries")
    assert set(OPERATION_COLUMNS) <= _columns(connection, "work_order_operations")
    # Never backfilled: the existing rows read NULL.
    row = connection.execute(sa.text(f"SELECT {', '.join(TIME_ENTRY_COLUMNS)} FROM time_entries")).one()
    assert tuple(row) == (None,) * len(TIME_ENTRY_COLUMNS)
    row = connection.execute(sa.text(f"SELECT {', '.join(OPERATION_COLUMNS)} FROM work_order_operations")).one()
    assert tuple(row) == (None,) * len(OPERATION_COLUMNS)


def test_replay_is_a_no_op_and_each_guard_is_independent(local_migration):
    connection, migration = local_migration
    migration.upgrade()  # replay over the already-built schema is a no-op
    for index, owner in (
        ("ix_labor_time_standards_company_wc", "labor_time_standards"),
        ("ix_labor_ai_decisions_time_entry", "labor_ai_decisions"),
        ("ix_labor_ai_settings_company_id", "labor_ai_settings"),
    ):
        connection.execute(sa.text(f"DROP INDEX {index}"))
        migration.upgrade()  # a partial bootstrap recovers the one missing index
        assert index in _index_names(connection, owner)


def test_downgrade_removes_every_object_and_reupgrade_rebuilds(local_migration):
    connection, migration = local_migration
    migration.downgrade()
    migration.downgrade()  # a second downgrade is a no-op
    inspector = sa.inspect(connection)
    for model in NEW_MODELS:
        assert not inspector.has_table(model.__tablename__)
    assert not set(TIME_ENTRY_COLUMNS) & _columns(connection, "time_entries")
    assert not set(OPERATION_COLUMNS) & _columns(connection, "work_order_operations")
    assert connection.execute(sa.text("SELECT name FROM work_order_operations")).scalar() == "Cut"
    migration.upgrade()
    assert set(OPERATION_COLUMNS) <= _columns(connection, "work_order_operations")


def test_downgrade_succeeds_with_ledger_rows_pointing_at_time_entries(local_migration):
    # The ledger FK must be gone before the SQLite batch recreate of time_entries, or its
    # DROP TABLE fails "FOREIGN KEY constraint failed" (the fixture runs PRAGMA foreign_keys=ON).
    connection, migration = local_migration
    connection.execute(
        sa.text(
            "INSERT INTO labor_ai_decisions (company_id, time_entry_id, action, mode, status, entry_version, "
            "confidence, reasons, explanation, trigger, learner_version, created_at, updated_at) VALUES "
            "(1, 1, 'close', 'automatic', 'applied', 1, 0.9, '[]', 'x', 'sweep', 'v', :now, :now)"
        ),
        {"now": NOW},
    )
    connection.execute(
        sa.text("INSERT INTO labor_ai_state (company_id, alerted_entries, updated_at) VALUES (1, :a, :now)"),
        {"a": '{"1": "2026-12-05T12:00:00Z"}', "now": NOW},
    )
    migration.downgrade()
    assert not sa.inspect(connection).has_table("labor_ai_decisions")
    assert not set(TIME_ENTRY_COLUMNS) & _columns(connection, "time_entries")
    assert connection.execute(sa.text("SELECT count(*) FROM time_entries")).scalar() == 1


def test_alerted_entries_is_added_to_a_state_table_built_without_it(local_migration):
    # A database that ran an earlier build of 137 has labor_ai_state without alerted_entries;
    # the column's own guard adds it (JSON, nullable, like the model), and a replay is a no-op.
    connection, migration = local_migration
    with connection.begin_nested():
        connection.execute(sa.text("DROP TABLE labor_ai_state"))
        connection.execute(
            sa.text(
                "CREATE TABLE labor_ai_state (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL "
                "REFERENCES companies (id), updated_at DATETIME NOT NULL)"
            )
        )
    assert "alerted_entries" not in _columns(connection, "labor_ai_state")
    migration.upgrade()
    migration.upgrade()
    reflected = {c["name"]: c for c in sa.inspect(connection).get_columns("labor_ai_state")}
    model_column = LaborAiState.__table__.c.alerted_entries
    assert reflected["alerted_entries"]["nullable"] is True
    assert str(reflected["alerted_entries"]["type"]) == str(model_column.type) == "JSON"


def test_constraints(local_migration):
    connection, _ = local_migration
    settings = table(connection, "labor_ai_settings")
    row = {"company_id": 1, "version": 1, "updated_at": NOW}
    connection.execute(settings.insert().values(**row))
    for bad in (
        {"company_id": 1},  # one row per company
        {"company_id": 2, "version": 0},
        {"company_id": 2, "auto_close_grace_minutes": 59},
        {"company_id": 2, "auto_close_grace_minutes": 721},
        {"company_id": 2, "still_working_hold_minutes": 14},
        {"company_id": 2, "auto_approve_after_hours": 169},
    ):
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(settings.insert().values(**(row | bad)))
    stored = connection.execute(sa.text("SELECT enabled, auto_close, auto_close_grace_minutes FROM labor_ai_settings"))
    enabled, auto_close, grace = stored.one()
    # SQLite keeps the boolean server defaults as their literal text.
    assert str(enabled).lower() in ("1", "true") and str(auto_close).lower() in ("0", "false") and grace == 240

    standards = table(connection, "labor_time_standards")
    std = {
        "company_id": 1,
        "key_kind": "laser_wc",
        "key_text": "wc=10",
        "label": "Laser",
        "unit": "sheet",
        "basis": "machine",
        "computed_at": NOW,
        "learner_version": "labor-learner-2",
    }
    connection.execute(standards.insert().values(**std))
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(standards.insert().values(**std))
    connection.execute(standards.insert().values(**(std | {"company_id": 2})))  # same key, other company
    connection.execute(standards.insert().values(**(std | {"key_kind": "work_center"})))  # same text, other kind

    decisions = table(connection, "labor_ai_decisions")
    decision = {
        "company_id": 1,
        "time_entry_id": 1,
        "action": "close",
        "mode": "automatic",
        "status": "applied",
        "entry_version": 1,
        "confidence": 0.9,
        "reasons": [],
        "explanation": "x",
        "trigger": "sweep",
        "learner_version": "labor-learner-2",
        "created_at": NOW,
        "updated_at": NOW,
    }
    connection.execute(decisions.insert().values(**decision))
    with pytest.raises(IntegrityError), connection.begin_nested():  # never twice
        connection.execute(decisions.insert().values(**decision))
    with pytest.raises(IntegrityError), connection.begin_nested():  # automatic only closes / approves
        connection.execute(decisions.insert().values(**(decision | {"action": "correct"})))
    connection.execute(decisions.insert().values(**(decision | {"action": "correct", "mode": "shadow"})))


def test_models_match_the_migration(local_migration):
    connection, _ = local_migration
    inspector = sa.inspect(connection)
    for model in NEW_MODELS:
        mapped = model.__table__
        columns = {column["name"]: column for column in inspector.get_columns(mapped.name)}
        assert set(columns) == set(mapped.columns.keys()), mapped.name
        for column in mapped.columns:
            reflected = columns[column.name]
            assert reflected["nullable"] == column.nullable, (mapped.name, column.name)
            assert str(reflected["type"]) == str(column.type), (mapped.name, column.name)
            if column.server_default is not None:
                assert str(reflected["default"]).strip("'()") == str(column.server_default.arg), column.name
            else:
                assert reflected["default"] is None, (mapped.name, column.name)
        assert {row["name"]: tuple(row["column_names"]) for row in inspector.get_indexes(mapped.name)} == {
            index.name: tuple(column.name for column in index.columns) for index in mapped.indexes
        }, mapped.name
        assert {
            row["name"]: " ".join(row["sqltext"].split()) for row in inspector.get_check_constraints(mapped.name)
        } == {
            constraint.name: " ".join(str(constraint.sqltext).split())
            for constraint in mapped.constraints
            if isinstance(constraint, sa.CheckConstraint)
        }, mapped.name
        assert {row["name"]: tuple(row["column_names"]) for row in inspector.get_unique_constraints(mapped.name)} == {
            constraint.name: tuple(column.name for column in constraint.columns)
            for constraint in mapped.constraints
            if isinstance(constraint, sa.UniqueConstraint)
        }, mapped.name
        reflected_fks = {
            (
                fk["name"],
                tuple(fk["constrained_columns"]),
                fk["referred_table"],
                (fk.get("options") or {}).get("ondelete"),
            )
            for fk in inspector.get_foreign_keys(mapped.name)
        }
        assert reflected_fks == {
            (fk.constraint.name, (fk.parent.name,), fk.column.table.name, fk.ondelete) for fk in mapped.foreign_keys
        }, mapped.name
    for model, names in ((TimeEntry, TIME_ENTRY_COLUMNS), (WorkOrderOperation, OPERATION_COLUMNS)):
        reflected = {c["name"]: c for c in inspector.get_columns(model.__tablename__)}
        for name in names:
            column = model.__table__.c[name]
            assert column.nullable and column.server_default is None, name
            assert reflected[name]["nullable"] is True
            assert str(reflected[name]["type"]) == str(column.type), name


def test_postgres_migration_and_model_bootstrap_are_default_deny():
    output = io.StringIO()
    migration = module()
    migration.op = Operations(
        MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    )
    migration.upgrade()
    migration_sql = output.getvalue()
    statements = []
    engine = sa.create_mock_engine(
        "postgresql://",
        lambda statement, *args, **kwargs: statements.append(str(statement.compile(dialect=engine.dialect))),
    )
    for model in NEW_MODELS:
        model.__table__.create(engine, checkfirst=False)
    bootstrap_sql = "\n".join(statements)
    for sql in (migration_sql, bootstrap_sql):
        for model in NEW_MODELS:
            name = model.__tablename__
            assert f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY" in sql
            for role in ("PUBLIC", "anon", "authenticated"):
                assert f"REVOKE ALL ON TABLE {name} FROM {role}" in sql
                assert f"REVOKE ALL ON SEQUENCE {name}_id_seq FROM {role}" in sql
        for role in ("anon", "authenticated"):
            assert f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql
        assert "service_role" not in sql
        assert "CREATE POLICY" not in sql
        assert "INSERT INTO" not in sql
    # Every role-naming statement sits inside a pg_roles-guarded DO block.
    for line in migration_sql.splitlines():
        if "FROM anon" in line or "FROM authenticated" in line:
            assert line.startswith(" "), line
    for column in TIME_ENTRY_COLUMNS:
        assert f"ALTER TABLE time_entries ADD COLUMN {column}" in migration_sql
    for column in OPERATION_COLUMNS:
        assert f"ALTER TABLE work_order_operations ADD COLUMN {column}" in migration_sql
    output.seek(0)
    output.truncate(0)
    migration.downgrade()
    downgrade_sql = output.getvalue()
    for model in NEW_MODELS:
        assert f"DROP TABLE {model.__tablename__}" in downgrade_sql
    for column in TIME_ENTRY_COLUMNS:
        assert f"ALTER TABLE time_entries DROP COLUMN {column}" in downgrade_sql


def test_rls_is_outside_the_guards_in_source():
    source = (VERSIONS / FILENAME).read_text()
    upgrade_body = source[source.index("def upgrade()") : source.index("def downgrade()")]
    assert 'if _dialect() == "postgresql":' in upgrade_body
    assert "_security_statements" in upgrade_body
    body = source[source.index("import sqlalchemy") :]
    assert "INSERT" not in body and ".update(" not in body and "bulk_insert" not in body
