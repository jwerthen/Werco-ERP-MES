"""Migration 138: ``laser_nests.revision`` plus the append-only ``laser_nest_revisions`` record.

One NOT NULL column with a constant server default (existing nests read ``A``, no UPDATE),
one new tenant table with two CHECKs, four indexes and named FKs -- except ``laser_nest_id``
and ``work_order_id``, which deliberately have none -- and, on Postgres only, RLS / REVOKE and
an immutability function + two triggers that run outside every table guard. Every object is
guarded on its own. Postgres-only DDL is asserted by rendering it offline (``as_sql``), never
by executing it on SQLite. The model half (``LaserNestRevision`` / ``LaserNest.revision``)
must mirror all of it so ``create_all`` builds the same schema.
"""

import importlib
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
FILENAME = "138_laser_nest_revisions.py"
TABLE = "laser_nest_revisions"
INDEXES = {
    "ix_laser_nest_revisions_company_id": ("company_id",),
    "ix_laser_nest_revisions_company_nest": ("company_id", "laser_nest_id", "created_at"),
    "ix_laser_nest_revisions_company_template": ("company_id", "template_id", "template_nest_key", "created_at"),
    "ix_laser_nest_revisions_company_work_order": ("company_id", "work_order_id"),
}
NAMED_FKS = {
    ("fk_laser_nest_revisions_template", ("template_id",), "work_order_templates"),
    ("fk_laser_nest_revisions_old_document", ("old_document_id",), "documents"),
    ("fk_laser_nest_revisions_new_document", ("new_document_id",), "documents"),
    ("fk_laser_nest_revisions_applied_from", ("applied_from_revision_id",), TABLE),
    ("fk_laser_nest_revisions_created_by", ("created_by",), "users"),
}
NOW = datetime(2026, 12, 8, 12, 0)
pytestmark = [pytest.mark.unit]


def module():
    spec = importlib.util.spec_from_file_location(FILENAME.removesuffix(".py"), VERSIONS / FILENAME)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _revision_model():
    """The model half, written alongside this revision. Resolved lazily so the migration
    tests above it run on their own; the lock-step tests fail loudly until it exists."""
    models = importlib.import_module("app.models")
    model = getattr(models, "LaserNestRevision", None)
    assert model is not None, "app.models must export LaserNestRevision (model lock-step with migration 138)"
    assert model.__tablename__ == TABLE
    return model


def _index_names(connection, table):
    rows = connection.execute(
        sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"), {"t": table}
    )
    return {row[0] for row in rows}


def _columns(connection, name):
    return {c["name"]: c for c in sa.inspect(connection).get_columns(name)}


def _reflect(connection, name):
    return sa.Table(name, sa.MetaData(), autoload_with=connection)


@pytest.fixture
def local_migration(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "laser-nest-revisions-migration.db"}')

    # Enforce FKs from the first statement. ``PRAGMA foreign_keys`` is a silent no-op inside an
    # open transaction, so it is set on connect, before ``engine.begin()`` opens one.
    @sa.event.listens_for(engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    with engine.begin() as connection:
        assert connection.execute(sa.text("PRAGMA foreign_keys")).scalar() == 1
        for ddl in (
            "CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE documents (id INTEGER PRIMARY KEY, company_id INTEGER REFERENCES companies (id), "
            "title TEXT)",
            "CREATE TABLE work_order_templates (id INTEGER PRIMARY KEY, company_id INTEGER REFERENCES "
            "companies (id), name TEXT)",
            "CREATE TABLE laser_nest_packages (id INTEGER PRIMARY KEY, company_id INTEGER, package_name TEXT)",
            "CREATE TABLE laser_nests (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES "
            "companies (id), package_id INTEGER NOT NULL REFERENCES laser_nest_packages (id), "
            "nest_name VARCHAR(255) NOT NULL, document_id INTEGER REFERENCES documents (id), "
            "planned_runs INTEGER NOT NULL)",
        ):
            connection.execute(sa.text(ddl))
        connection.execute(sa.text("INSERT INTO companies VALUES (1, 'A'), (2, 'B')"))
        connection.execute(sa.text("INSERT INTO users VALUES (1, 'Admin')"))
        connection.execute(sa.text("INSERT INTO documents VALUES (10, 1, 'nest-1.pdf'), (11, 1, 'nest-1b.pdf')"))
        connection.execute(sa.text("INSERT INTO work_order_templates VALUES (20, 1, 'Weld kit')"))
        connection.execute(sa.text("INSERT INTO laser_nest_packages VALUES (1, 1, 'PKG')"))
        connection.execute(
            sa.text("INSERT INTO laser_nests VALUES (1, 1, 1, 'Nest 1', 10, 4), (2, 1, 1, 'Nest 2', NULL, 1)")
        )
        migration = module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        yield connection, migration
    engine.dispose()


def _work_order_row(**overrides):
    row = {
        "company_id": 1,
        "subject_type": "work_order_nest",
        "laser_nest_id": 1,
        "work_order_id": 7,
        "work_order_number": "WO-0007",
        "nest_label": "Nest 1",
        "cnc_number_at_replacement": "4471",
        "previous_revision_label": "A",
        "revision_label": "B",
        "reason_code": "program_optimized",
        "change_notes": "Tighter nest, one fewer sheet.",
        "changed_fields": ["document_id", "planned_runs"],
        "old_document_id": 10,
        "new_document_id": 11,
        "runs_completed_at_replacement": 1.0,
        "planned_runs_at_replacement": 4,
        "operation_status_at_replacement": "in_progress",
        "created_by": 1,
        "created_at": NOW,
    }
    return row | overrides


def _template_row(**overrides):
    row = _work_order_row(
        subject_type="template_nest",
        laser_nest_id=None,
        work_order_id=None,
        work_order_number=None,
        template_id=20,
        template_nest_key=3,
    )
    return row | overrides


def test_revision_chain_is_the_assigned_one():
    migration = module()
    assert migration.revision == "138_laser_nest_revisions"
    assert migration.down_revision == "137_labor_ai"
    assert len(migration.revision) <= 32


def test_upgrade_adds_the_column_defaulting_existing_nests_to_a(local_migration):
    connection, _ = local_migration
    column = _columns(connection, "laser_nests")["revision"]
    assert column["nullable"] is False
    assert str(column["type"]) == "VARCHAR(10)"
    assert str(column["default"]).strip("'()") == "A"
    assert [row[0] for row in connection.execute(sa.text("SELECT revision FROM laser_nests ORDER BY id"))] == [
        "A",
        "A",
    ]
    # A nest written without a revision still lands at A (the server default, not the app).
    connection.execute(
        sa.text(
            "INSERT INTO laser_nests (id, company_id, package_id, nest_name, planned_runs) "
            "VALUES (3, 1, 1, 'Nest 3', 1)"
        )
    )
    assert connection.execute(sa.text("SELECT revision FROM laser_nests WHERE id = 3")).scalar() == "A"


def test_upgrade_creates_the_empty_record_table_with_its_indexes_and_no_sqlite_trigger(local_migration):
    connection, _ = local_migration
    inspector = sa.inspect(connection)
    assert inspector.has_table(TABLE)
    assert connection.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar() == 0
    assert {row["name"]: tuple(row["column_names"]) for row in inspector.get_indexes(TABLE)} == INDEXES
    columns = _columns(connection, TABLE)
    assert columns["company_id"]["nullable"] is False
    assert columns["laser_nest_id"]["nullable"] is True and columns["work_order_id"]["nullable"] is True
    cnc = columns["cnc_number_at_replacement"]
    assert cnc["nullable"] is True and str(cnc["type"]) == "VARCHAR(100)" and cnc["default"] is None
    # The immutability triggers are Postgres-only; SQLite gets none.
    triggers = connection.execute(
        sa.text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :t"), {"t": TABLE}
    )
    assert triggers.all() == []


def test_foreign_keys_are_named_and_the_nest_and_work_order_links_have_none(local_migration):
    connection, _ = local_migration
    reflected = {
        (fk["name"], tuple(fk["constrained_columns"]), fk["referred_table"])
        for fk in sa.inspect(connection).get_foreign_keys(TABLE)
    }
    # company_id's FK is unnamed, exactly as TenantMixin / create_all emits it.
    assert reflected == NAMED_FKS | {(None, ("company_id",), "companies")}
    constrained = {column for _, columns, _ in reflected for column in columns}
    assert "laser_nest_id" not in constrained and "work_order_id" not in constrained


def test_replay_is_a_no_op_and_each_guard_is_independent(local_migration):
    connection, migration = local_migration
    migration.upgrade()  # replay over the already-built schema is a no-op
    assert [row[0] for row in connection.execute(sa.text("SELECT revision FROM laser_nests ORDER BY id"))] == [
        "A",
        "A",
    ]
    for index in INDEXES:
        connection.execute(sa.text(f"DROP INDEX {index}"))
        migration.upgrade()  # a partial bootstrap recovers the one missing index
        assert index in _index_names(connection, TABLE)


def test_cnc_number_is_added_to_a_table_built_without_it(local_migration):
    # A database that ran an earlier build of 138 has the table without
    # cnc_number_at_replacement; the column's own guard adds it, keeps the rows, and a replay
    # is a no-op.
    connection, migration = local_migration
    table = _reflect(connection, TABLE)
    connection.execute(table.insert().values(**_work_order_row()))
    with connection.begin_nested():
        with Operations(MigrationContext.configure(connection)).batch_alter_table(TABLE) as batch:
            batch.drop_column("cnc_number_at_replacement")
    assert "cnc_number_at_replacement" not in _columns(connection, TABLE)
    migration.upgrade()
    migration.upgrade()
    column = _columns(connection, TABLE)["cnc_number_at_replacement"]
    assert column["nullable"] is True and str(column["type"]) == "VARCHAR(100)"
    # Never backfilled: the earlier row reads NULL.
    assert connection.execute(sa.text(f"SELECT cnc_number_at_replacement FROM {TABLE}")).all() == [(None,)]
    assert set(INDEXES) <= _index_names(connection, TABLE)
    # The table's CHECKs and named FKs survive the SQLite batch recreate.
    assert {row["name"] for row in sa.inspect(connection).get_check_constraints(TABLE)} == {
        "ck_laser_nest_revisions_subject",
        "ck_laser_nest_revisions_reason",
    }
    assert {fk["name"] for fk in sa.inspect(connection).get_foreign_keys(TABLE)} == {
        name for name, _, _ in NAMED_FKS
    } | {None}


def test_constraints(local_migration):
    connection, _ = local_migration
    table = _reflect(connection, TABLE)
    connection.execute(table.insert().values(**_work_order_row()))
    first = connection.execute(sa.text(f"SELECT id FROM {TABLE}")).scalar()
    connection.execute(table.insert().values(**_template_row(applied_from_revision_id=first)))
    # No FK on the nest / work order: a record may name a nest a re-import already deleted.
    connection.execute(table.insert().values(**_work_order_row(laser_nest_id=999, work_order_id=999)))
    for reason in ("material_change", "part_change", "customer_revision", "error_correction", "other"):
        connection.execute(table.insert().values(**_work_order_row(reason_code=reason)))

    for bad in (
        _work_order_row(laser_nest_id=None),  # a work-order nest names its nest
        _work_order_row(template_id=20),  # ... and no template
        _template_row(template_id=None),  # a template nest names its template
        _template_row(template_nest_key=None),  # ... and its key
        _template_row(laser_nest_id=1),  # ... and no live nest
        _work_order_row(subject_type="nest"),  # closed subject vocabulary
        _work_order_row(reason_code="because"),  # closed reason vocabulary
        _work_order_row(company_id=None),
        _work_order_row(change_notes=None),
        # sa.null(): a bare None on a JSON column is serialized as the JSON text 'null'.
        _work_order_row(changed_fields=sa.null()),
        _work_order_row(revision_label=None),
        _template_row(template_id=404),  # named FKs are enforced
        _work_order_row(old_document_id=404),
        _work_order_row(new_document_id=404),
        _work_order_row(applied_from_revision_id=404),
        _work_order_row(created_by=404),
        _work_order_row(company_id=404),
    ):
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(table.insert().values(**bad))
            pytest.fail(f"accepted an invalid row: {bad}")

    stored = connection.execute(sa.text(f"SELECT runs_started_acknowledged FROM {TABLE} ORDER BY id")).first()
    # SQLite keeps the boolean server default as its literal text.
    assert str(stored[0]).lower() in ("0", "false")


def test_downgrade_removes_every_object_and_reupgrade_rebuilds(local_migration):
    connection, migration = local_migration
    table = _reflect(connection, TABLE)
    connection.execute(table.insert().values(**_work_order_row()))
    connection.execute(sa.text("UPDATE laser_nests SET revision = 'B' WHERE id = 1"))
    migration.downgrade()
    migration.downgrade()  # a second downgrade is a no-op
    assert not sa.inspect(connection).has_table(TABLE)
    assert "revision" not in _columns(connection, "laser_nests")
    # The nests themselves (and their document links) survive the SQLite batch recreate.
    assert connection.execute(sa.text("SELECT id, nest_name, document_id FROM laser_nests ORDER BY id")).all() == [
        (1, "Nest 1", 10),
        (2, "Nest 2", None),
    ]
    migration.upgrade()
    assert sa.inspect(connection).has_table(TABLE)
    assert [row[0] for row in connection.execute(sa.text("SELECT revision FROM laser_nests ORDER BY id"))] == [
        "A",
        "A",
    ]


def _render(migration, step):
    output = io.StringIO()
    migration.op = Operations(
        MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    )
    step()
    return output.getvalue()


def test_postgres_upgrade_renders_rls_revoke_and_immutability():
    migration = module()
    sql = _render(migration, migration.upgrade)
    assert "SET LOCAL lock_timeout = '5s'" in sql and "SET LOCAL lock_timeout = DEFAULT" in sql
    assert "ALTER TABLE laser_nests ADD COLUMN revision VARCHAR(10) DEFAULT 'A' NOT NULL" in sql
    assert f"CREATE TABLE {TABLE}" in sql
    assert "cnc_number_at_replacement VARCHAR(100)," in sql  # nullable, no default
    assert f"ALTER TABLE {TABLE} ADD COLUMN" not in sql  # offline: emitted inside the CREATE TABLE
    for name in INDEXES:
        assert f"CREATE INDEX {name} ON {TABLE}" in sql
    assert "CONSTRAINT ck_laser_nest_revisions_subject CHECK" in sql
    assert "CONSTRAINT ck_laser_nest_revisions_reason CHECK" in sql
    for name, _, referred in NAMED_FKS:
        assert f"CONSTRAINT {name} FOREIGN KEY" in sql
    assert "runs_started_acknowledged BOOLEAN DEFAULT 'false' NOT NULL" in sql
    assert f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY" in sql
    for role in ("PUBLIC", "anon", "authenticated"):
        assert f"REVOKE ALL ON TABLE {TABLE} FROM {role}" in sql
        assert f"REVOKE ALL ON SEQUENCE {TABLE}_id_seq FROM {role}" in sql
    for role in ("anon", "authenticated"):
        assert f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql
    # Every role-naming statement sits inside a pg_roles-guarded DO block.
    for line in sql.splitlines():
        if "FROM anon" in line or "FROM authenticated" in line:
            assert line.startswith(" "), line
    assert "CREATE OR REPLACE FUNCTION laser_nest_revisions_refuse_mutation() RETURNS TRIGGER" in sql
    assert "SET search_path = ''" in sql and "RAISE EXCEPTION" in sql
    assert f"DROP TRIGGER IF EXISTS trg_laser_nest_revisions_no_update_delete ON {TABLE}" in sql
    assert (
        f"CREATE TRIGGER trg_laser_nest_revisions_no_update_delete BEFORE UPDATE OR DELETE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION laser_nest_revisions_refuse_mutation()"
    ) in sql
    assert f"DROP TRIGGER IF EXISTS trg_laser_nest_revisions_no_truncate ON {TABLE}" in sql
    assert (
        f"CREATE TRIGGER trg_laser_nest_revisions_no_truncate BEFORE TRUNCATE ON {TABLE} "
        "FOR EACH STATEMENT EXECUTE FUNCTION laser_nest_revisions_refuse_mutation()"
    ) in sql
    # Each trigger is dropped-if-exists before it is created, so a re-run is idempotent.
    for trigger in ("no_update_delete", "no_truncate"):
        assert sql.index(f"DROP TRIGGER IF EXISTS trg_laser_nest_revisions_{trigger}") < sql.index(
            f"CREATE TRIGGER trg_laser_nest_revisions_{trigger}"
        )
    assert "service_role" not in sql
    assert "CREATE POLICY" not in sql
    assert "INSERT INTO" not in sql and "UPDATE laser_nests" not in sql


def test_postgres_downgrade_drops_triggers_function_table_then_column():
    migration = module()
    sql = _render(migration, migration.downgrade)
    order = [
        f"DROP TRIGGER IF EXISTS trg_laser_nest_revisions_no_truncate ON {TABLE}",
        f"DROP TRIGGER IF EXISTS trg_laser_nest_revisions_no_update_delete ON {TABLE}",
        "DROP FUNCTION IF EXISTS laser_nest_revisions_refuse_mutation()",
        f"DROP TABLE {TABLE}",
        "ALTER TABLE laser_nests DROP COLUMN revision",
    ]
    positions = [sql.index(statement) for statement in order]
    assert positions == sorted(positions)


def test_rls_and_triggers_are_outside_the_guards_in_source():
    source = (VERSIONS / FILENAME).read_text()
    upgrade_body = source[source.index("def upgrade()") : source.index("def downgrade()")]
    assert 'if _dialect() == "postgresql":' in upgrade_body
    assert "_security_statements()" in upgrade_body and "_immutability_statements()" in upgrade_body
    assert "_has_table" not in upgrade_body
    body = source[source.index("import sqlalchemy") :]
    assert "INSERT" not in body and ".update(" not in body and "bulk_insert" not in body


# --- model lock-step ---------------------------------------------------------------------


def test_model_revision_table_matches_the_migration(local_migration):
    connection, _ = local_migration
    mapped = _revision_model().__table__
    inspector = sa.inspect(connection)
    columns = {column["name"]: column for column in inspector.get_columns(TABLE)}
    assert set(columns) == set(mapped.columns.keys())
    for column in mapped.columns:
        reflected = columns[column.name]
        assert reflected["nullable"] == column.nullable, column.name
        assert str(reflected["type"]) == str(column.type), column.name
        if column.server_default is not None:
            assert str(reflected["default"]).strip("'()") == str(column.server_default.arg), column.name
        else:
            assert reflected["default"] is None, column.name
    assert {row["name"]: tuple(row["column_names"]) for row in inspector.get_indexes(TABLE)} == {
        index.name: tuple(column.name for column in index.columns) for index in mapped.indexes
    }
    assert {row["name"]: " ".join(row["sqltext"].split()) for row in inspector.get_check_constraints(TABLE)} == {
        constraint.name: " ".join(str(constraint.sqltext).split())
        for constraint in mapped.constraints
        if isinstance(constraint, sa.CheckConstraint)
    }
    reflected_fks = {
        (fk["name"], tuple(fk["constrained_columns"]), fk["referred_table"], (fk.get("options") or {}).get("ondelete"))
        for fk in inspector.get_foreign_keys(TABLE)
    }
    assert reflected_fks == {
        (fk.constraint.name, (fk.parent.name,), fk.column.table.name, fk.ondelete) for fk in mapped.foreign_keys
    }


def test_model_laser_nest_revision_column_matches_the_migration(local_migration):
    connection, _ = local_migration
    from app.models.laser_nest import LaserNest

    column = LaserNest.__table__.c.revision
    reflected = _columns(connection, "laser_nests")["revision"]
    assert column.nullable is False and reflected["nullable"] is False
    assert str(reflected["type"]) == str(column.type) == "VARCHAR(10)"
    assert column.server_default is not None and str(column.server_default.arg) == "A"


def test_model_postgres_bootstrap_emits_the_same_security_and_immutability_ddl():
    # create_all is a supported bootstrap path, so the model's after_create DDL must leave the
    # table exactly as default-deny and append-only as the migration does.
    model = _revision_model()
    statements = []
    engine = sa.create_mock_engine(
        "postgresql://",
        lambda statement, *args, **kwargs: statements.append(str(statement.compile(dialect=engine.dialect))),
    )
    model.__table__.create(engine, checkfirst=False)
    sql = " ".join(" ".join(statements).split())
    assert f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY" in sql
    for role in ("PUBLIC", "anon", "authenticated"):
        assert f"REVOKE ALL ON TABLE {TABLE} FROM {role}" in sql
        assert f"REVOKE ALL ON SEQUENCE {TABLE}_id_seq FROM {role}" in sql
    for role in ("anon", "authenticated"):
        assert f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql
    assert "service_role" not in sql and "CREATE POLICY" not in sql
    assert "CREATE OR REPLACE FUNCTION laser_nest_revisions_refuse_mutation() RETURNS TRIGGER" in sql
    assert (
        f"CREATE TRIGGER trg_laser_nest_revisions_no_update_delete BEFORE UPDATE OR DELETE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION laser_nest_revisions_refuse_mutation()"
    ) in sql
    assert (
        f"CREATE TRIGGER trg_laser_nest_revisions_no_truncate BEFORE TRUNCATE ON {TABLE} "
        "FOR EACH STATEMENT EXECUTE FUNCTION laser_nest_revisions_refuse_mutation()"
    ) in sql
