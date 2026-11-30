"""Coverage for 136_wo_template_plan_snapshot: the template's stored plan columns.

136 is purely additive over the EXISTING ``work_order_templates`` table: three nullable
columns (``plan_snapshot`` JSON, ``plan_captured_at`` DateTime, ``plan_snapshot_version``
Integer), no default, no index, no backfill (the app captures legacy rows lazily — see the
migration docstring). This file covers:

1. script wiring — single head, the down_revision, an id that is the file stem and fits
   ``alembic_version``'s varchar(32);
2. model / migration lock-step — identical types (PostgreSQL and SQLite) and nullability;
3. a real upgrade -> re-run -> downgrade round trip over a disposable SQLite database built
   from the model's own pre-136 DDL, with a legacy row that must survive both directions;
4. the create_all bootstrap — over the full model table the upgrade emits nothing;
5. the SQL PostgreSQL receives — offline rendering: lock_timeout LOCAL and handed back,
   three ``ADD COLUMN`` / ``DROP COLUMN``, no backfill, no RLS / role statement.
"""

import importlib.util
import io
import os
import re

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateTable

import app.models  # noqa: F401  -- registers every table the model references
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from app.models.work_order_template import WorkOrderTemplate

pytestmark = [pytest.mark.unit]

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "136_wo_template_plan_snapshot.py")
REVISION = "136_wo_template_plan_snapshot"
DOWN_REVISION = "135_operation_skipped"
TABLE = "work_order_templates"
NEW_COLUMNS = ("plan_snapshot", "plan_captured_at", "plan_snapshot_version")
# The PR contract, independent of both the migration and the model.
CONTRACT = {
    "plan_snapshot": "JSON",
    "plan_captured_at": "TIMESTAMP WITHOUT TIME ZONE",
    "plan_snapshot_version": "INTEGER",
}


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_136", MIGRATION_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _script_directory() -> ScriptDirectory:
    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    return ScriptDirectory.from_config(cfg)


# ---------------------------------------------------------------------------- 1. wiring


def test_single_head_and_revision_chain():
    scripts = _script_directory()
    assert len(scripts.get_heads()) == 1, scripts.get_heads()
    assert scripts.get_revision(REVISION).down_revision == DOWN_REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert module.branch_labels is None and module.depends_on is None
    assert len(REVISION) <= 32


# ---------------------------------------------------------------------------- 2. lock-step


@pytest.mark.parametrize("dialect", [postgresql.dialect(), sqlite.dialect()], ids=["postgresql", "sqlite"])
def test_the_columns_match_the_model(dialect):
    migrated = {column.name: column for column in _module()._columns()}
    assert tuple(migrated) == NEW_COLUMNS
    for name in NEW_COLUMNS:
        model_column = WorkOrderTemplate.__table__.c[name]
        assert model_column.type.compile(dialect=dialect) == migrated[name].type.compile(dialect=dialect), name
        assert model_column.nullable is migrated[name].nullable is True, name
        assert model_column.server_default is None and migrated[name].server_default is None, name
        assert not model_column.index and not model_column.unique and not model_column.foreign_keys, name


def test_the_postgres_types_are_the_contract():
    migrated = {column.name: column for column in _module()._columns()}
    for name, expected in CONTRACT.items():
        assert migrated[name].type.compile(dialect=postgresql.dialect()) == expected


# ---------------------------------------------------------------------------- 3. round trip


def _pre_136_table_ddl() -> str:
    """``work_order_templates`` exactly as the model declares it, minus the 136 columns."""
    metadata = sa.MetaData()
    columns = [
        sa.Column(column.name, column.type, nullable=column.nullable, primary_key=column.primary_key)
        for column in WorkOrderTemplate.__table__.columns
        if column.name not in NEW_COLUMNS
    ]
    table = sa.Table(TABLE, metadata, *columns)
    return str(CreateTable(table).compile(dialect=sqlite.dialect()))


@pytest.fixture
def scratch(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm136.db'}")
    with engine.begin() as connection:
        connection.exec_driver_sql(_pre_136_table_ddl())
        connection.exec_driver_sql(
            f"INSERT INTO {TABLE} (id, name, source_work_order_id, created_at, updated_at, is_deleted, company_id) "
            "VALUES (1, 'Legacy', 7, '2026-08-01 00:00:00', '2026-08-01 00:00:00', 0, 1)"
        )
        migration = _module()
        migration.op = Operations(MigrationContext.configure(connection))
        yield connection, migration
    engine.dispose()


def _column_names(connection) -> list:
    return [column["name"] for column in sa.inspect(connection).get_columns(TABLE)]


def test_upgrade_rerun_downgrade_round_trip(scratch):
    connection, migration = scratch
    before = _column_names(connection)

    migration.upgrade()
    after = _column_names(connection)
    assert after == before + list(NEW_COLUMNS)
    # The legacy row survives and reads NULL in every new column -- the lazy-backfill state.
    row = connection.exec_driver_sql(f"SELECT name, {', '.join(NEW_COLUMNS)} FROM {TABLE} WHERE id = 1").one()
    assert tuple(row) == ("Legacy", None, None, None)

    # A re-run is a guarded no-op and keeps a captured plan.
    connection.exec_driver_sql(f"UPDATE {TABLE} SET plan_snapshot_version = 1 WHERE id = 1")
    migration.upgrade()
    assert _column_names(connection) == after
    assert connection.exec_driver_sql(f"SELECT plan_snapshot_version FROM {TABLE}").scalar() == 1

    migration.downgrade()
    assert _column_names(connection) == before
    assert connection.exec_driver_sql(f"SELECT name FROM {TABLE} WHERE id = 1").scalar() == "Legacy"
    # And a downgrade over a schema without the columns is a no-op.
    migration.downgrade()
    assert _column_names(connection) == before


def test_a_partial_schema_recovers_exactly_what_is_missing(scratch):
    connection, migration = scratch
    connection.exec_driver_sql(f"ALTER TABLE {TABLE} ADD COLUMN plan_captured_at DATETIME")
    migration.upgrade()
    names = _column_names(connection)
    assert all(names.count(column) == 1 for column in NEW_COLUMNS)


# ---------------------------------------------------------------------------- 4. create_all bootstrap


def test_the_upgrade_emits_nothing_over_the_create_all_schema(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm136_full.db'}")
    with engine.begin() as connection:
        metadata = sa.MetaData()
        sa.Table(
            TABLE,
            metadata,
            *[
                sa.Column(column.name, column.type, nullable=column.nullable, primary_key=column.primary_key)
                for column in WorkOrderTemplate.__table__.columns
            ],
        ).create(connection)
        before = _column_names(connection)
        migration = _module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        assert _column_names(connection) == before
    engine.dispose()


# ---------------------------------------------------------------------------- 5. offline PostgreSQL SQL


def _render(function_name: str):
    module = _module()
    buffer = io.StringIO()
    context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buffer})
    module.op = Operations(context)
    with context.begin_transaction():
        getattr(module, function_name)()
    statements = [" ".join(statement.split()) for statement in buffer.getvalue().split(";") if statement.strip()]
    return [statement for statement in statements if statement not in ("BEGIN", "COMMIT")]


def _assert_pure_column_ddl(sql: str):
    assert not re.search(r"\b(UPDATE|INSERT|DELETE)\b", sql), "136 is pure DDL: no backfill"
    assert not re.search(r"\b(INDEX|CONSTRAINT|FOREIGN KEY|CHECK|UNIQUE|TRIGGER)\b", sql)
    assert not re.search(r"ROW LEVEL SECURITY|REVOKE|GRANT|POLICY|pg_roles|\banon\b|authenticated|service_role", sql)


def test_offline_upgrade_renders_the_canonical_postgres_ddl():
    statements = _render("upgrade")
    assert statements == [
        "SET LOCAL lock_timeout = '5s'",
        f"ALTER TABLE {TABLE} ADD COLUMN plan_snapshot JSON",
        f"ALTER TABLE {TABLE} ADD COLUMN plan_captured_at TIMESTAMP WITHOUT TIME ZONE",
        f"ALTER TABLE {TABLE} ADD COLUMN plan_snapshot_version INTEGER",
        "SET LOCAL lock_timeout = DEFAULT",
    ]
    _assert_pure_column_ddl(" ; ".join(statements))


def test_offline_downgrade_drops_exactly_the_three_columns():
    statements = _render("downgrade")
    assert statements == [
        "SET LOCAL lock_timeout = '5s'",
        f"ALTER TABLE {TABLE} DROP COLUMN plan_snapshot_version",
        f"ALTER TABLE {TABLE} DROP COLUMN plan_captured_at",
        f"ALTER TABLE {TABLE} DROP COLUMN plan_snapshot",
        "SET LOCAL lock_timeout = DEFAULT",
    ]
    _assert_pure_column_ddl(" ; ".join(statements))
