"""Migration 154: BOM line tags and laser thickness routing."""

import importlib.util
import os

import sqlalchemy as sa

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.models import laser_thickness_route as route_models
from app.models.bom import BOMItem
from app.models.laser_thickness_route import LaserThicknessRoute

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "154_master_data_guardrails.py")
REVISION = "154_master_data_guardrails"
DOWN_REVISION = "152_user_invites"


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_154", MIGRATION_FILE)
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
    # 155_laser_nest_unit_part revises this revision, so 154 is no longer the head.
    assert scripts.get_revision("155_laser_nest_unit_part").down_revision == REVISION
    assert scripts.get_revision("156_laser_nest_unit_cleared").down_revision == "155_laser_nest_unit_part"


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_security_sql_matches_the_model():
    module = _module()
    assert module.security_sql("laser_thickness_routes") == route_models.security_sql("laser_thickness_routes")


def test_model_and_migration_agree_on_defaults_and_tag_length():
    assert BOMItem.__table__.c.tags.type.length == 263
    server_default = LaserThicknessRoute.__table__.c.is_active.server_default
    assert server_default is not None


def test_upgrade_adds_column_and_table(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'guardrails.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE companies (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text("CREATE TABLE work_centers (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text("CREATE TABLE bom_items (id INTEGER PRIMARY KEY)"))
        migration = _module()
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        inspector = sa.inspect(connection)
        bom_columns = {col["name"]: col for col in inspector.get_columns("bom_items")}
        assert "tags" in bom_columns
        assert bom_columns["tags"]["type"].length == 263
        assert inspector.has_table("laser_thickness_routes")
        route_columns = {col["name"]: col for col in inspector.get_columns("laser_thickness_routes")}
        default = route_columns["is_active"].get("default")
        assert default is not None
        assert "true" in str(default).lower() or str(default) in {"1", "true"}
