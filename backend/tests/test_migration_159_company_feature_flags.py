"""Migration 159: company_feature_flags."""

import importlib.util
import os

import sqlalchemy as sa

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.models.company_feature_flag import CompanyFeatureFlag

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "159_company_feature_flags.py")
REVISION = "159_company_feature_flags"
DOWN_REVISION = "158_andon_raised_at"


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_159", MIGRATION_FILE)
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
    # 160_auth_cache_generations revises this revision, so 159 is no longer the head.
    assert scripts.get_revision("160_auth_cache_generations").down_revision == REVISION
    assert scripts.get_revision(REVISION).down_revision == DOWN_REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_model_table_and_unique_constraint():
    table = CompanyFeatureFlag.__table__
    assert table.name == "company_feature_flags"
    assert "company_id" in table.c
    assert "flag_key" in table.c
    names = {constraint.name for constraint in table.constraints}
    assert "uq_company_feature_flags_company_key" in names


def test_upgrade_creates_table(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'feature_flags.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE companies (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        migration = _module()
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        tables = sa.inspect(connection).get_table_names()
        assert "company_feature_flags" in tables
        migration.upgrade()
        migration.downgrade()
        assert "company_feature_flags" not in sa.inspect(connection).get_table_names()
