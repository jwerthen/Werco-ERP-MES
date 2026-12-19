"""Migration 150: work_order_batches and work_order_batch_members."""

import importlib.util
import os

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from app.models import work_order_batch as batch_models
from app.models.work_order_batch import BATCH_MEMBER_ROLE_CHECK, WorkOrderBatch, WorkOrderBatchMember

pytestmark = [pytest.mark.unit]

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "150_work_order_batches.py")
REVISION = "150_work_order_batches"
DOWN_REVISION = "149_bom_item_release"


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_150", MIGRATION_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _script_directory() -> ScriptDirectory:
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    return ScriptDirectory.from_config(cfg)


def test_single_head_and_revision_chain():
    scripts = _script_directory()
    assert len(scripts.get_heads()) == 1, scripts.get_heads()
    assert scripts.get_revision(REVISION).down_revision == DOWN_REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_check_text_matches_the_model():
    assert _module().MEMBER_ROLE_CHECK_TEXT == BATCH_MEMBER_ROLE_CHECK
    assert WorkOrderBatch.__table__.c.batch_quantity.nullable is False
    assert WorkOrderBatchMember.__table__.c.release_group.nullable is True


def test_security_sql_matches_the_model():
    module = _module()
    for table in ("work_order_batches", "work_order_batch_members"):
        assert module.security_sql(table) == batch_models.security_sql(table)


@pytest.fixture
def upgraded(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'batches.db'}")
    with engine.begin() as connection:
        for statement in (
            "CREATE TABLE companies (id INTEGER PRIMARY KEY)",
            "CREATE TABLE users (id INTEGER PRIMARY KEY)",
            "CREATE TABLE parts (id INTEGER PRIMARY KEY)",
            "CREATE TABLE work_orders (id INTEGER PRIMARY KEY)",
            "INSERT INTO companies VALUES (1)",
            "INSERT INTO users VALUES (1)",
            "INSERT INTO parts VALUES (1)",
            "INSERT INTO work_orders VALUES (11)",
            "INSERT INTO work_orders VALUES (12)",
        ):
            connection.execute(sa.text(statement))
        migration = _module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        yield connection, migration
    engine.dispose()


def test_upgrade_creates_the_tables_and_role_check(upgraded):
    connection, migration = upgraded
    inspector = sa.inspect(connection)
    assert inspector.has_table("work_order_batches")
    assert inspector.has_table("work_order_batch_members")
    connection.execute(
        sa.text(
            "INSERT INTO work_order_batches (id, part_id, batch_quantity, created_at, company_id) "
            "VALUES (1, 1, 2, '2026-12-18', 1)"
        )
    )
    connection.execute(
        sa.text(
            "INSERT INTO work_order_batch_members "
            "(id, batch_id, work_order_id, member_role, release_group, company_id) "
            "VALUES (1, 1, 11, 'batch_child', 'BRAKE', 1)"
        )
    )
    connection.execute(
        sa.text(
            "INSERT INTO work_order_batch_members "
            "(id, batch_id, work_order_id, member_role, release_group, company_id) "
            "VALUES (2, 1, 12, 'unit', NULL, 1)"
        )
    )
    nested = connection.begin_nested()
    with pytest.raises(IntegrityError):
        connection.execute(
            sa.text(
                "INSERT INTO work_order_batch_members "
                "(id, batch_id, work_order_id, member_role, release_group, company_id) "
                "VALUES (3, 1, 11, 'unit', NULL, 1)"
            )
        )
    nested.rollback()
    migration.op = Operations(MigrationContext.configure(connection))
    migration.upgrade()
    migration.downgrade()
    inspector = sa.inspect(connection)
    assert not inspector.has_table("work_order_batches")
    assert not inspector.has_table("work_order_batch_members")
