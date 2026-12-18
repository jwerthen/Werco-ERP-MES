"""Migration 149: nullable release marks on bom_items, no backfill, CHECK for the pair.

Postgres-only DDL is not executed here. The SQLite upgrade is the behavior check, and
the model constant is pinned to the migration's frozen CHECK text so create_all and
Alembic agree.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.models.bom import BOM_RELEASE_CHECK

VERSIONS = Path(__file__).parents[1] / "alembic/versions"
FILENAME = "149_bom_item_release.py"
pytestmark = [pytest.mark.unit]


def module():
    spec = importlib.util.spec_from_file_location("migration_149", VERSIONS / FILENAME)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _columns(connection, name):
    return {c["name"]: c for c in sa.inspect(connection).get_columns(name)}


@pytest.fixture
def local_migration(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'bom-release.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE boms (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL)"))
        connection.execute(
            sa.text(
                "CREATE TABLE bom_items ("
                "id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, bom_id INTEGER NOT NULL, "
                "item_number INTEGER NOT NULL, sourcing VARCHAR(20) NOT NULL DEFAULT 'in_house', "
                "CONSTRAINT ck_bom_items_sourcing CHECK ("
                "sourcing IN ('in_house', 'outsourced', 'customer_supplied')))"
            )
        )
        connection.execute(sa.text("CREATE INDEX ix_bom_items_bom_id ON bom_items (bom_id)"))
        connection.execute(sa.text("INSERT INTO boms VALUES (1, 1)"))
        connection.execute(sa.text("INSERT INTO bom_items (id, company_id, bom_id, item_number) VALUES (7, 1, 1, 10)"))
        migration = module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        yield connection, migration
    engine.dispose()


def test_check_text_matches_the_model():
    assert module().CHECK_TEXT == BOM_RELEASE_CHECK
    assert len(module().revision) <= 32


def test_existing_line_stays_unset_and_the_check_rejects_a_bad_pair(local_migration):
    connection, migration = local_migration
    columns = _columns(connection, "bom_items")
    assert columns["release_mode"]["nullable"] is True
    assert columns["release_group"]["nullable"] is True
    assert columns["release_mode"]["default"] is None
    assert columns["release_group"]["default"] is None
    assert str(columns["release_group"]["type"]) == "VARCHAR(50)"
    assert connection.execute(sa.text("SELECT release_mode, release_group FROM bom_items")).all() == [(None, None)]
    checks = {row["name"] for row in sa.inspect(connection).get_check_constraints("bom_items")}
    assert checks >= {"ck_bom_items_sourcing", "ck_bom_items_release"}
    index = connection.execute(
        sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'ix_bom_items_bom_id'")
    ).first()
    assert index is not None

    connection.execute(sa.text("UPDATE bom_items SET release_mode = 'batch', release_group = 'BRAKE' WHERE id = 7"))
    connection.execute(sa.text("UPDATE bom_items SET release_mode = 'skip', release_group = NULL WHERE id = 7"))
    for sql in (
        "UPDATE bom_items SET release_mode = 'batch', release_group = NULL WHERE id = 7",
        "UPDATE bom_items SET release_mode = 'skip', release_group = 'ROLL' WHERE id = 7",
        "UPDATE bom_items SET release_mode = NULL, release_group = 'WELD-SUB' WHERE id = 7",
    ):
        try:
            with connection.begin_nested():
                connection.execute(sa.text(sql))
        except IntegrityError:
            continue
        raise AssertionError(sql)

    migration.upgrade()
    assert connection.execute(sa.text("SELECT release_mode, release_group FROM bom_items")).all() == [("skip", None)]


def test_downgrade_removes_the_columns(local_migration):
    connection, migration = local_migration
    migration.downgrade()
    assert {"release_mode", "release_group"}.isdisjoint(_columns(connection, "bom_items"))
    assert connection.execute(sa.text("SELECT id, item_number FROM bom_items")).all() == [(7, 10)]
