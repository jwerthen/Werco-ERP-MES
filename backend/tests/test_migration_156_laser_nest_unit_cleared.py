"""Migration 156: laser_nests.unit_assembly_cleared."""

import importlib.util
import os

import sqlalchemy as sa

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.models.laser_nest import LaserNest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "156_laser_nest_unit_cleared.py")
REVISION = "156_laser_nest_unit_cleared"
DOWN_REVISION = "155_laser_nest_unit_part"


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_156", MIGRATION_FILE)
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
    # 157_andon_escalation revises this revision, so 156 is no longer the head.
    assert scripts.get_revision("157_andon_escalation").down_revision == REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_model_carries_unit_assembly_cleared():
    column = LaserNest.__table__.c.unit_assembly_cleared
    assert column.nullable is False


def test_upgrade_adds_cleared_column(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'nest_cleared.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE laser_nests (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text("INSERT INTO laser_nests (id) VALUES (1)"))
        migration = _module()
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        columns = {col["name"] for col in sa.inspect(connection).get_columns("laser_nests")}
        assert "unit_assembly_cleared" in columns
        value = connection.execute(sa.text("SELECT unit_assembly_cleared FROM laser_nests WHERE id = 1")).scalar()
        assert value in (0, False)
        migration.upgrade()
