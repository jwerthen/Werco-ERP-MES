"""Migration 158: Andon SLA clock start on work_order_blockers."""

import importlib.util
import os

import sqlalchemy as sa

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.models.work_order_blocker import WorkOrderBlocker

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "158_andon_raised_at.py")
REVISION = "158_andon_raised_at"
DOWN_REVISION = "157_andon_escalation"


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_158", MIGRATION_FILE)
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
    # 159_company_feature_flags revises this revision, so 158 is no longer the head.
    assert scripts.get_revision("159_company_feature_flags").down_revision == REVISION
    assert scripts.get_revision(REVISION).down_revision == DOWN_REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_model_carries_andon_raised_at():
    assert WorkOrderBlocker.__table__.c.andon_raised_at.nullable is True


def test_upgrade_adds_andon_raised_at_idempotently(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'andon.db'}")
    with engine.begin() as connection:
        connection.execute(
            sa.text("CREATE TABLE work_order_blockers (id INTEGER PRIMARY KEY, company_id INTEGER, status VARCHAR(20))")
        )
        connection.execute(sa.text("INSERT INTO work_order_blockers (id, company_id, status) VALUES (1, 1, 'open')"))
        migration = _module()
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        columns = {col["name"] for col in sa.inspect(connection).get_columns("work_order_blockers")}
        assert "andon_raised_at" in columns
        value = connection.execute(sa.text("SELECT andon_raised_at FROM work_order_blockers WHERE id = 1")).scalar()
        assert value is None
        migration.upgrade()
