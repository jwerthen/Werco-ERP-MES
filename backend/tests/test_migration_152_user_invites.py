"""Migration 152: user_invites and users.must_change_password."""

import importlib.util
import os

import sqlalchemy as sa

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.models import user_invite as invite_models

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "152_user_invites.py")
REVISION = "152_user_invites"
DOWN_REVISION = "151_user_tour_completions"


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_152", MIGRATION_FILE)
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
    # 154_master_data_guardrails revises this revision, so 152 is no longer the head.
    assert scripts.get_revision("154_master_data_guardrails").down_revision == REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_security_sql_matches_the_model():
    module = _module()
    assert module.security_sql("user_invites") == invite_models.security_sql("user_invites")


def test_upgrade_adds_column_and_table(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'invites.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE companies (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        migration = _module()
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        inspector = sa.inspect(connection)
        assert inspector.has_table("user_invites")
        columns = {col["name"] for col in inspector.get_columns("users")}
        assert "must_change_password" in columns
