"""Coverage for 141_wo_company_part_idx (file 141_work_orders_company_part_index.py).

141 adds ONE non-unique btree index, ``ix_work_orders_company_part`` on
``work_orders(company_id, part_id)``, mirrored in ``WorkOrder.__table_args__``. Pinned here:

1. wiring: one head, 141 sits on 140, the id fits ``varchar(32)``;
2. lock-step: the migration's literals == this test's == the model declaration, non-unique;
3. PostgreSQL builds and drops CONCURRENTLY inside an autocommit block, and an INVALID
   leftover of an interrupted build is dropped and rebuilt; SQLite never opens an
   autocommit block;
4. the guard: an existing valid index is a no-op in upgrade, an absent one a no-op in downgrade;
5. no data statement, no table (so no RLS statement);
6. a real create_all -> stamp -> upgrade -> downgrade -> upgrade round trip on SQLite.
"""

import importlib.util
import os
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSIONS_DIR = os.path.join(BACKEND_DIR, "alembic", "versions")

REVISION = "141_wo_company_part_idx"
MIGRATION_FILE = "141_work_orders_company_part_index.py"
DOWN_REVISION = "140_engineering_authorization"

TABLE = "work_orders"
INDEX = "ix_work_orders_company_part"
COLUMNS = ["company_id", "part_id"]

BLOCK_BEGIN = ("autocommit_block", "begin")
BLOCK_END = ("autocommit_block", "end")


def _script_directory() -> ScriptDirectory:
    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    return ScriptDirectory.from_config(cfg)


def _load_module():
    path = os.path.join(VERSIONS_DIR, MIGRATION_FILE)
    spec = importlib.util.spec_from_file_location("_migtest_141", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body() -> str:
    module = _load_module()
    docstring = module.__doc__ or ""
    with open(os.path.join(VERSIONS_DIR, MIGRATION_FILE)) as fh:
        source = fh.read()
    return source[source.index(docstring) + len(docstring) :] if docstring else source


class _RecordedDDL:
    """Stand-in for alembic's ``op`` that records calls (the 088/114 idiom)."""

    def __init__(self, dialect_name: str, valid: bool = True):
        self.dialect_name = dialect_name
        self.valid = valid
        self.calls: list = []
        self.probes: list = []

    def get_bind(self):
        def execute(statement, params=None):
            self.probes.append((str(statement), dict(params or {})))
            return SimpleNamespace(fetchone=lambda: (self.valid,))

        return SimpleNamespace(dialect=SimpleNamespace(name=self.dialect_name), execute=execute)

    def get_context(self):
        recorder = self

        @contextmanager
        def autocommit_block():
            if recorder.dialect_name != "postgresql":
                raise AssertionError("migration opened an autocommit_block on a non-Postgres dialect")
            recorder.calls.append(BLOCK_BEGIN)
            yield
            recorder.calls.append(BLOCK_END)

        return SimpleNamespace(autocommit_block=autocommit_block)

    def create_index(self, index_name, table_name, columns, **kwargs):
        self.calls.append(("create_index", index_name, table_name, list(columns), kwargs))

    def drop_index(self, index_name, **kwargs):
        self.calls.append(("drop_index", index_name, kwargs))

    def execute(self, statement):  # pragma: no cover - must never be reached
        self.calls.append(("execute", str(statement)))


def _record(function_name: str, *, dialect: str = "postgresql", has_index: bool = False, valid: bool = True):
    module = _load_module()
    recorder = _RecordedDDL(dialect, valid)
    module.op = recorder
    module._has_index = lambda _table, _index: has_index
    getattr(module, function_name)()
    return recorder


# ---------------------------------------------------------------------------
# 1. Wiring
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_single_head_and_revision_chain():
    scripts = _script_directory()
    heads = scripts.get_heads()
    assert len(heads) == 1, f"multiple alembic heads: {heads}"
    assert scripts.get_revision(REVISION).down_revision == DOWN_REVISION
    chain = {rev.revision for rev in scripts.iterate_revisions(heads[0], "base")}
    assert {REVISION, DOWN_REVISION} <= chain


@pytest.mark.unit
def test_revision_id_fits_alembic_version_varchar32():
    assert len(REVISION) <= 32


# ---------------------------------------------------------------------------
# 2. Lock-step with the model
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_migration_literals_match_this_test():
    module = _load_module()
    assert (module.TABLE_NAME, module.INDEX_NAME, list(module.INDEX_COLUMNS)) == (TABLE, INDEX, COLUMNS)


@pytest.mark.unit
def test_model_declares_the_index_exactly():
    from app.models.work_order import WorkOrder

    declared = {index.name: index for index in WorkOrder.__table__.indexes}
    assert INDEX in declared, "WorkOrder.__table_args__ must mirror migration 141"
    index = declared[INDEX]
    assert index.unique is False
    assert [c.name for c in index.columns] == COLUMNS
    assert index.dialect_options["postgresql"]["where"] is None
    assert index.dialect_options["sqlite"]["where"] is None


# ---------------------------------------------------------------------------
# 3 / 4. Recorded DDL per dialect and state
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_postgres_upgrade_builds_concurrently_inside_an_autocommit_block():
    recorder = _record("upgrade", dialect="postgresql", has_index=False)
    assert recorder.calls == [
        BLOCK_BEGIN,
        (
            "create_index",
            INDEX,
            TABLE,
            COLUMNS,
            {"unique": False, "postgresql_concurrently": True, "if_not_exists": True},
        ),
        BLOCK_END,
    ]


@pytest.mark.unit
def test_postgres_upgrade_rebuilds_an_invalid_leftover_concurrently():
    recorder = _record("upgrade", dialect="postgresql", has_index=True, valid=False)
    assert [call[0] for call in recorder.calls] == [
        "autocommit_block",
        "drop_index",
        "create_index",
        "autocommit_block",
    ]
    drop = recorder.calls[1]
    assert drop[2] == {"table_name": TABLE, "postgresql_concurrently": True, "if_exists": True}
    assert recorder.probes and "indisvalid" in recorder.probes[0][0]
    assert recorder.probes[0][1] == {"index_name": INDEX, "table_name": TABLE}


@pytest.mark.unit
@pytest.mark.parametrize("dialect", ["postgresql", "sqlite"])
def test_upgrade_over_a_valid_index_is_a_no_op(dialect):
    recorder = _record("upgrade", dialect=dialect, has_index=True, valid=True)
    assert recorder.calls == []


@pytest.mark.unit
def test_sqlite_upgrade_is_a_plain_create_and_never_probes_validity():
    recorder = _record("upgrade", dialect="sqlite", has_index=False)
    assert recorder.calls == [("create_index", INDEX, TABLE, COLUMNS, {"unique": False})]
    assert recorder.probes == []


@pytest.mark.unit
def test_postgres_downgrade_drops_concurrently_inside_an_autocommit_block():
    recorder = _record("downgrade", dialect="postgresql", has_index=True)
    assert recorder.calls == [
        BLOCK_BEGIN,
        ("drop_index", INDEX, {"table_name": TABLE, "postgresql_concurrently": True, "if_exists": True}),
        BLOCK_END,
    ]


@pytest.mark.unit
def test_sqlite_downgrade_is_a_plain_drop():
    recorder = _record("downgrade", dialect="sqlite", has_index=True)
    assert recorder.calls == [("drop_index", INDEX, {"table_name": TABLE})]


@pytest.mark.unit
@pytest.mark.parametrize("dialect", ["postgresql", "sqlite"])
def test_downgrade_over_an_absent_index_is_a_no_op(dialect):
    recorder = _record("downgrade", dialect=dialect, has_index=False)
    assert recorder.calls == []


# ---------------------------------------------------------------------------
# 5. Source posture
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_no_data_statement_and_no_table():
    body = _body()
    for statement in ("op.execute", "op.bulk_insert", "INSERT INTO", "DELETE FROM", "UPDATE ", "op.create_table"):
        assert statement not in body, f"141 must not contain {statement!r}"
    assert "SELECT i.indisvalid" in body, "the pg_index probe is the one expected raw-SQL read"


# ---------------------------------------------------------------------------
# 6. Real alembic round trip on SQLite
# ---------------------------------------------------------------------------


def _alembic(db_url: str, *args: str):
    env = {**os.environ, "DATABASE_URL": db_url}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert (
        result.returncode == 0
    ), f"alembic {' '.join(args)} failed rc={result.returncode}\n{result.stdout}\n{result.stderr}"
    return result


def _index_columns(engine) -> dict:
    return {ix["name"]: ix["column_names"] for ix in sa.inspect(engine).get_indexes(TABLE)}


@pytest.mark.integration
@pytest.mark.slow
def test_sqlite_upgrade_downgrade_upgrade_round_trip(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'mig141.db'}"

    import app.models  # noqa: F401  (registers every table on Base.metadata)
    from app.db.database import Base

    engine = sa.create_engine(db_url)
    try:
        Base.metadata.create_all(engine)
        assert _index_columns(engine).get(INDEX) == COLUMNS, "create_all must build the 141 index from the model"
        others = {name: cols for name, cols in _index_columns(engine).items() if name != INDEX}

        _alembic(db_url, "stamp", DOWN_REVISION)
        _alembic(db_url, "upgrade", REVISION)  # guard fires: clean no-op over the bootstrapped schema
        assert _index_columns(engine).get(INDEX) == COLUMNS

        _alembic(db_url, "downgrade", "-1")  # a REAL drop
        assert INDEX not in _index_columns(engine)
        assert {n: c for n, c in _index_columns(engine).items() if n != INDEX} == others

        _alembic(db_url, "upgrade", REVISION)  # a REAL build
        assert _index_columns(engine).get(INDEX) == COLUMNS
        assert {n: c for n, c in _index_columns(engine).items() if n != INDEX} == others
    finally:
        engine.dispose()
