"""Migration 155: laser nest / package unit_part_id."""

import importlib.util
import os

import sqlalchemy as sa

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.models.laser_nest import LaserNest, LaserNestPackage

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "155_laser_nest_unit_part.py")
REVISION = "155_laser_nest_unit_part"
DOWN_REVISION = "154_master_data_guardrails"


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_155", MIGRATION_FILE)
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
    # 156_laser_nest_unit_cleared revises this revision, so 155 is no longer the head.
    assert scripts.get_revision("156_laser_nest_unit_cleared").down_revision == REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_models_carry_nullable_unit_part_id():
    assert LaserNest.__table__.c.unit_part_id.nullable is True
    assert LaserNestPackage.__table__.c.unit_part_id.nullable is True


def test_upgrade_adds_columns_and_backfills(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'nest_unit.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE parts (id INTEGER PRIMARY KEY)"))
        connection.execute(
            sa.text(
                "CREATE TABLE work_orders (id INTEGER PRIMARY KEY, part_id INTEGER, parent_work_order_id INTEGER, work_order_type TEXT)"
            )
        )
        connection.execute(
            sa.text("CREATE TABLE work_order_operations (id INTEGER PRIMARY KEY, work_order_id INTEGER)")
        )
        connection.execute(
            sa.text(
                "CREATE TABLE laser_nest_packages (id INTEGER PRIMARY KEY, parent_work_order_id INTEGER, child_work_order_id INTEGER)"
            )
        )
        connection.execute(
            sa.text(
                "CREATE TABLE laser_nests (id INTEGER PRIMARY KEY, package_id INTEGER, work_order_operation_id INTEGER, is_deleted INTEGER DEFAULT 0)"
            )
        )
        connection.execute(
            sa.text(
                "CREATE TABLE laser_nest_parts (id INTEGER PRIMARY KEY, laser_nest_id INTEGER, unit_part_id INTEGER)"
            )
        )
        connection.execute(sa.text("INSERT INTO parts (id) VALUES (10), (11)"))
        connection.execute(
            sa.text(
                "INSERT INTO work_orders (id, part_id, parent_work_order_id, work_order_type) VALUES (1, 10, NULL, 'production'), (2, NULL, 1, 'laser_cutting'), (3, NULL, NULL, 'laser_cutting')"
            )
        )
        connection.execute(sa.text("INSERT INTO work_order_operations (id, work_order_id) VALUES (20, 2), (21, 3)"))
        connection.execute(sa.text("INSERT INTO laser_nest_packages (id) VALUES (30), (31)"))
        connection.execute(
            sa.text(
                "INSERT INTO laser_nests (id, package_id, work_order_operation_id, is_deleted) VALUES (40, 30, 20, 0), (41, 31, 21, 0)"
            )
        )
        connection.execute(
            sa.text("INSERT INTO laser_nest_parts (id, laser_nest_id, unit_part_id) VALUES (50, 41, 11)")
        )

        migration = _module()
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        inspector = sa.inspect(connection)
        nest_columns = {col["name"] for col in inspector.get_columns("laser_nests")}
        package_columns = {col["name"] for col in inspector.get_columns("laser_nest_packages")}
        assert "unit_part_id" in nest_columns
        assert "unit_part_id" in package_columns
        rows = {row[0]: row[1] for row in connection.execute(sa.text("SELECT id, unit_part_id FROM laser_nests")).all()}
        assert rows[40] == 10  # laser child parent part
        assert rows[41] == 11  # parts-row unit
        packages = {
            row[0]: row[1]
            for row in connection.execute(sa.text("SELECT id, unit_part_id FROM laser_nest_packages")).all()
        }
        assert packages[30] == 10
        assert packages[31] == 11
        migration.upgrade()  # idempotent
