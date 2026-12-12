"""Migration 147: the normalized BOM label unique index.

``uq_boms_company_part_revision_norm`` is a UNIQUE expression index on ``(company_id, part_id,
upper(trim(revision)))`` -- full (tombstones count), NULL labels distinct, built on both dialects,
guarded on its own. Its online pre-flight refuses before any DDL, naming BOM ids only, when two
rows of one part share a normalized label; offline (``--sql``) mode skips the pre-flight. The
model must mirror the index byte for byte (``test_migration_fresh_bootstrap.py`` diffs the stored
DDL of the full round trip). Postgres DDL is asserted by rendering it offline, never by executing
it on SQLite. Fictitious data only.
"""

import importlib.util
import io
import warnings
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex

from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).parents[1] / "alembic/versions"
FILENAME = "147_bom_label_normalized_unique.py"
INDEX = "uq_boms_company_part_revision_norm"
INDEX_DDL = f"CREATE UNIQUE INDEX {INDEX} ON boms (company_id, part_id, upper(trim(revision)))"
pytestmark = [pytest.mark.unit]


def module():
    spec = importlib.util.spec_from_file_location(FILENAME.removesuffix(".py"), VERSIONS / FILENAME)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _index_sql(connection, name=INDEX):
    row = connection.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :n"), {"n": name}
    ).first()
    return None if row is None else row[0]


def _uniques(connection, table):
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="Skipped unsupported reflection of expression-based index",
            category=sa.exc.SAWarning,
        )
        return {(u["name"], tuple(u["column_names"])) for u in sa.inspect(connection).get_unique_constraints(table)}


def _insert_bom(connection, bom_id, part_id, revision, *, company_id=1, is_active=0, is_deleted=0):
    connection.execute(
        sa.text(
            "INSERT INTO boms (id, company_id, part_id, revision, is_active, is_deleted) "
            "VALUES (:id, :company, :part, :rev, :active, :deleted)"
        ),
        {
            "id": bom_id,
            "company": company_id,
            "part": part_id,
            "rev": revision,
            "active": is_active,
            "deleted": is_deleted,
        },
    )


def _bind(migration, connection):
    migration.op = Operations(MigrationContext.configure(connection))
    return migration


@pytest.fixture
def engine(tmp_path):
    # The post-144 shape: the raw per-revision unique and the partial active index.
    engine = sa.create_engine(f'sqlite:///{tmp_path / "bom-label-norm.db"}')
    with engine.begin() as connection:
        for ddl in (
            "CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE parts (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies (id), "
            "part_number VARCHAR(50) NOT NULL, revision VARCHAR(20))",
            "CREATE TABLE boms (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies (id), "
            "part_id INTEGER NOT NULL REFERENCES parts (id), revision VARCHAR(20), is_active BOOLEAN, "
            "is_deleted BOOLEAN NOT NULL DEFAULT 0, "
            "CONSTRAINT uq_boms_company_part_revision UNIQUE (company_id, part_id, revision))",
            "CREATE UNIQUE INDEX uq_boms_company_part_active ON boms (company_id, part_id) WHERE is_active",
        ):
            connection.execute(sa.text(ddl))
        connection.execute(sa.text("INSERT INTO companies VALUES (1, 'A'), (2, 'B')"))
        connection.execute(
            sa.text(
                "INSERT INTO parts VALUES (1, 1, 'ZZ-100-TEST-A', 'A'), (2, 1, 'ZZ-200-TEST-B', 'A'), "
                "(3, 2, 'ZZ-100-TEST-A', 'A')"
            )
        )
    yield engine
    engine.dispose()


@pytest.fixture
def upgraded(engine):
    with engine.begin() as connection:
        _insert_bom(connection, 1, 1, "A", is_active=1)
        migration = _bind(module(), connection)
        migration.upgrade()
        yield connection, migration


def test_revision_chain_is_the_assigned_one():
    migration = module()
    assert migration.revision == "147_bom_label_normalized_unique"
    assert migration.down_revision == "146_part_change_carried_from"
    assert len(migration.revision) <= 32


def test_the_index_is_built_with_the_exact_expression_and_keeps_the_raw_unique(upgraded):
    connection, _ = upgraded
    assert _index_sql(connection) == INDEX_DDL
    assert "btrim" not in INDEX_DDL
    # The raw key and the active index are untouched; no row was rewritten.
    assert _uniques(connection, "boms") == {("uq_boms_company_part_revision", ("company_id", "part_id", "revision"))}
    assert _index_sql(connection, "uq_boms_company_part_active") is not None
    assert connection.execute(sa.text("SELECT id, part_id, revision FROM boms")).all() == [(1, 1, "A")]


def test_labels_differing_only_in_case_or_spaces_collide_and_tombstones_count(upgraded):
    connection, _ = upgraded
    for bom_id, label, deleted in ((2, "a", 0), (3, " A ", 0), (4, "a ", 1)):
        with pytest.raises(IntegrityError), connection.begin_nested():
            _insert_bom(connection, bom_id, 1, label, is_deleted=deleted)
    # A different label, another part, another tenant's part, and NULL labels are all fine.
    _insert_bom(connection, 5, 1, "B")
    _insert_bom(connection, 6, 2, "a")
    _insert_bom(connection, 7, 3, "a", company_id=2)
    _insert_bom(connection, 8, 2, None)
    _insert_bom(connection, 9, 2, None)


def test_upgrade_refuses_before_any_ddl_naming_bom_ids_only(engine):
    with engine.begin() as connection:
        _insert_bom(connection, 11, 1, "QX7", is_active=1)
        _insert_bom(connection, 12, 1, " qx7", is_deleted=1)  # a tombstone still counts
        _insert_bom(connection, 13, 2, "zk9")
        _insert_bom(connection, 14, 2, "ZK9 ")
        _insert_bom(connection, 15, 2, "D")
        _insert_bom(connection, 16, 3, "zk9", company_id=2)  # another tenant: not a twin
        _insert_bom(connection, 17, 2, None)
        _insert_bom(connection, 18, 2, None)  # NULL labels never form a group
        migration = _bind(module(), connection)
        with pytest.raises(RuntimeError) as refused:
            migration.upgrade()
        message = str(refused.value)
        assert "2 group(s)" in message
        assert "BOM ids per group: [11, 12]; [13, 14]." in message
        for leaked in ("ZZ-100-TEST-A", "ZZ-200-TEST-B", "QX7", "ZK9"):
            assert leaked not in message.upper()
        # Nothing was created and no row changed.
        assert _index_sql(connection) is None
        assert connection.execute(sa.text("SELECT count(*) FROM boms")).scalar() == 8


def test_once_the_twin_is_resolved_the_upgrade_succeeds(engine):
    with engine.begin() as connection:
        _insert_bom(connection, 11, 1, "B")
        _insert_bom(connection, 12, 1, "b ")
        migration = _bind(module(), connection)
        with pytest.raises(RuntimeError):
            migration.upgrade()
        connection.execute(sa.text("UPDATE boms SET revision = 'C' WHERE id = 12"))
        migration.upgrade()
        assert _index_sql(connection) == INDEX_DDL


def test_the_pre_flight_uses_spaces_only_trim_like_the_index(engine):
    # A legacy tab-padded label is NOT a twin at the database level (both trim()s strip spaces
    # only); the index can be built, and the runbook's census query 2 is what finds such a label.
    with engine.begin() as connection:
        _insert_bom(connection, 11, 1, "B")
        _insert_bom(connection, 12, 1, "B\t")
        migration = _bind(module(), connection)
        assert migration._duplicate_id_groups() == []
        migration.upgrade()
        assert _index_sql(connection) == INDEX_DDL


def test_replay_and_an_existing_index_skip_the_pre_flight(upgraded, monkeypatch):
    connection, migration = upgraded

    def _must_not_run():
        raise AssertionError("pre-flight ran although the index already exists")

    monkeypatch.setattr(migration, "_refuse_normalized_label_twins", _must_not_run)
    migration.upgrade()
    assert _index_sql(connection) == INDEX_DDL


def test_no_boms_table_is_a_no_op(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "empty.db"}')
    with engine.begin() as connection:
        migration = _bind(module(), connection)
        migration.upgrade()
        migration.downgrade()
        assert _index_sql(connection) is None
    engine.dispose()


def test_downgrade_drops_the_index_and_reupgrade_rebuilds(upgraded):
    connection, migration = upgraded
    migration.downgrade()
    migration.downgrade()  # a second downgrade is a no-op
    assert _index_sql(connection) is None
    # The raw key survives, and so does every row.
    assert _uniques(connection, "boms") == {("uq_boms_company_part_revision", ("company_id", "part_id", "revision"))}
    _insert_bom(connection, 2, 1, "a")  # allowed again without the normalized key
    assert connection.execute(sa.text("SELECT id, revision FROM boms ORDER BY id")).all() == [(1, "A"), (2, "a")]
    # Re-upgrading over the twin it just allowed is refused, naming the ids.
    with pytest.raises(RuntimeError, match=r"BOM ids per group: \[1, 2\]"):
        migration.upgrade()
    connection.execute(sa.text("DELETE FROM boms WHERE id = 2"))
    migration.upgrade()
    assert _index_sql(connection) == INDEX_DDL


def _render(migration, step):
    output = io.StringIO()
    migration.op = Operations(
        MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    )
    step()
    return output.getvalue()


def test_offline_upgrade_skips_the_pre_flight_and_renders_the_index_under_the_lock_timeout(monkeypatch):
    migration = module()

    def _must_not_run():
        raise AssertionError("pre-flight ran in offline mode")

    monkeypatch.setattr(migration, "_refuse_normalized_label_twins", _must_not_run)
    sql = _render(migration, migration.upgrade)
    assert sql.index("SET LOCAL lock_timeout = '5s'") < sql.index("CREATE UNIQUE INDEX")
    assert INDEX_DDL in sql
    assert sql.index("CREATE UNIQUE INDEX") < sql.index("SET LOCAL lock_timeout = DEFAULT")
    # No query of the data is rendered, and nothing about RLS, REVOKE, roles or a row rewrite.
    for word in ("SELECT", "HAVING", "ROW LEVEL SECURITY", "REVOKE", "anon", "authenticated", "service_role"):
        assert word not in sql
    assert "UPDATE boms" not in sql and "btrim" not in sql


def test_offline_upgrade_renders_the_share_lock_before_the_index():
    migration = module()
    sql = _render(migration, migration.upgrade)
    assert sql.index("SET LOCAL lock_timeout = '5s'") < sql.index("LOCK TABLE boms IN SHARE MODE")
    assert sql.index("LOCK TABLE boms IN SHARE MODE") < sql.index("CREATE UNIQUE INDEX")


def test_online_postgres_upgrade_locks_boms_before_the_pre_flight(monkeypatch):
    """The SHARE lock comes first, so no twin can commit between the pre-flight and the build."""
    migration = module()
    calls = []

    class _Op:
        def execute(self, statement):
            calls.append(str(statement))

        def create_index(self, name, *args, **kwargs):
            calls.append(f"CREATE {name}")

    monkeypatch.setattr(migration, "op", _Op())
    monkeypatch.setattr(migration, "_offline", lambda: False)
    monkeypatch.setattr(migration, "_dialect", lambda: "postgresql")
    monkeypatch.setattr(migration, "_has_table", lambda table: True)
    monkeypatch.setattr(migration, "_has_index", lambda table, name: False)
    monkeypatch.setattr(migration, "_refuse_normalized_label_twins", lambda: calls.append("PRE-FLIGHT"))
    migration.upgrade()
    assert calls == [
        "SET LOCAL lock_timeout = '5s'",
        "LOCK TABLE boms IN SHARE MODE",
        "PRE-FLIGHT",
        f"CREATE {INDEX}",
        "SET LOCAL lock_timeout = DEFAULT",
    ]


def test_online_sqlite_upgrade_takes_no_table_lock(monkeypatch):
    migration = module()
    calls = []

    class _Op:
        def execute(self, statement):
            calls.append(str(statement))

        def create_index(self, name, *args, **kwargs):
            calls.append(f"CREATE {name}")

    monkeypatch.setattr(migration, "op", _Op())
    monkeypatch.setattr(migration, "_offline", lambda: False)
    monkeypatch.setattr(migration, "_dialect", lambda: "sqlite")
    monkeypatch.setattr(migration, "_has_table", lambda table: True)
    monkeypatch.setattr(migration, "_has_index", lambda table, name: False)
    monkeypatch.setattr(migration, "_refuse_normalized_label_twins", lambda: calls.append("PRE-FLIGHT"))
    migration.upgrade()
    assert calls == ["PRE-FLIGHT", f"CREATE {INDEX}"]


def test_offline_downgrade_renders_a_guarded_drop():
    migration = module()
    sql = _render(migration, migration.downgrade)
    assert f"DROP INDEX IF EXISTS {INDEX}" in sql
    assert sql.index("SET LOCAL lock_timeout = '5s'") < sql.index("DROP INDEX")


def test_model_mirrors_the_migration(tmp_path):
    from app.models.bom import BOM, BOM_LABEL_KEY_SQL, UNIQUE_BOM_REVISION_NORMALIZED

    migration = module()
    assert BOM_LABEL_KEY_SQL == migration.LABEL_KEY_SQL == "upper(trim(revision))"
    assert UNIQUE_BOM_REVISION_NORMALIZED == migration.NORMALIZED_INDEX == INDEX

    index = next(i for i in BOM.__table__.indexes if i.name == INDEX)
    assert index.unique
    assert index.dialect_options["postgresql"]["where"] is None  # full, no predicate
    # Dialect-compiled, never executed.
    assert str(CreateIndex(index).compile(dialect=postgresql.dialect())).strip() == INDEX_DDL
    assert str(CreateIndex(index).compile(dialect=sqlite.dialect())).strip() == INDEX_DDL

    # create_all stores byte-identical DDL to the migration's, and enforces the same rule.
    engine = sa.create_engine(f'sqlite:///{tmp_path / "model.db"}')
    try:
        BOM.__table__.create(engine)
        with engine.begin() as connection:
            assert _index_sql(connection) == INDEX_DDL
            _insert_bom(connection, 1, 1, "B")
            with pytest.raises(IntegrityError), connection.begin_nested():
                _insert_bom(connection, 2, 1, " b")
            _insert_bom(connection, 3, 1, None)
            _insert_bom(connection, 4, 1, None)
    finally:
        engine.dispose()
