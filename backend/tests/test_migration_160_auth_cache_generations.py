"""Migration 160: auth_cache_generations."""

import importlib.util
import os

import sqlalchemy as sa

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.models.auth_cache_generation import AuthCacheGeneration

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "160_auth_cache_generations.py")
REVISION = "160_auth_cache_generations"
DOWN_REVISION = "159_company_feature_flags"


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_160", MIGRATION_FILE)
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
    # 161_fabrication_quote_commercial revises this revision, so 160 is no longer the head.
    assert scripts.get_revision("161_fabrication_quote_commercial").down_revision == REVISION
    assert scripts.get_revision(REVISION).down_revision == DOWN_REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_model_table_and_unique_constraint():
    table = AuthCacheGeneration.__table__
    assert table.name == "auth_cache_generations"
    assert "subject_kind" in table.c
    assert "subject_id" in table.c
    assert "generation" in table.c
    names = {constraint.name for constraint in table.constraints}
    assert "uq_auth_cache_generations_subject" in names


def test_upgrade_creates_table(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'auth_cache_generations.db'}")
    with engine.begin() as connection:
        migration = _module()
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        tables = sa.inspect(connection).get_table_names()
        assert "auth_cache_generations" in tables
        migration.upgrade()
        migration.downgrade()
        assert "auth_cache_generations" not in sa.inspect(connection).get_table_names()
