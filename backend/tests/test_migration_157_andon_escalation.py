"""Migration 157: Andon escalation SLA fields on work_order_blockers."""

import importlib.util
import os

import sqlalchemy as sa

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.models.work_order_blocker import WorkOrderBlocker

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "157_andon_escalation.py")
REVISION = "157_andon_escalation"
DOWN_REVISION = "156_laser_nest_unit_cleared"


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_157", MIGRATION_FILE)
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
    # 158_andon_raised_at revises this revision, so 157 is no longer the head.
    assert scripts.get_revision("158_andon_raised_at").down_revision == REVISION
    assert scripts.get_revision(REVISION).down_revision == DOWN_REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_model_carries_andon_columns():
    table = WorkOrderBlocker.__table__.c
    assert table.escalation_tier.nullable is False
    assert table.last_escalated_at.nullable is True
    assert table.responded_at.nullable is True
    assert table.responded_by.nullable is True
    responded_fk = next(iter(WorkOrderBlocker.__table__.c.responded_by.foreign_keys))
    assert responded_fk.name == "work_order_blockers_responded_by_fkey"
    assert table.raised_via.nullable is True
    assert table.sla_minutes.nullable is True


def test_upgrade_adds_andon_columns_idempotently(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'andon.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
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
        for name in (
            "escalation_tier",
            "last_escalated_at",
            "responded_at",
            "responded_by",
            "raised_via",
            "sla_minutes",
        ):
            assert name in columns
        value = connection.execute(sa.text("SELECT escalation_tier FROM work_order_blockers WHERE id = 1")).scalar()
        assert value in (0, "0")
        fks = sa.inspect(connection).get_foreign_keys("work_order_blockers")
        assert any(
            fk.get("constrained_columns") == ["responded_by"]
            and fk.get("name") == "work_order_blockers_responded_by_fkey"
            for fk in fks
        )
        migration.upgrade()
