"""Migration 151: user_tour_completions."""

import importlib.util
import os

import pytest

from alembic.config import Config
from alembic.script import ScriptDirectory

pytestmark = [pytest.mark.unit]

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_FILE = os.path.join(BACKEND_DIR, "alembic", "versions", "151_user_tour_completions.py")
REVISION = "151_user_tour_completions"
DOWN_REVISION = "153_first_day_checklist"


def _module():
    spec = importlib.util.spec_from_file_location("_migtest_151", MIGRATION_FILE)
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
    # 152_user_invites revises this revision, so 151 is no longer the head.
    assert scripts.get_revision("152_user_invites").down_revision == REVISION


def test_revision_id_is_the_file_stem_and_fits_alembic_version():
    module = _module()
    assert module.revision == REVISION == os.path.basename(MIGRATION_FILE)[:-3]
    assert module.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_security_sql_matches_the_model():
    from app.models.user_tour_completion import _SECURITY_SQL

    assert _module().security_sql("user_tour_completions") == _SECURITY_SQL


def test_company_fk_and_index_match_create_all():
    """Fresh bootstrap compares upgrade-head to create_all object-for-object."""
    source = open(MIGRATION_FILE, encoding="utf-8").read()
    assert 'sa.ForeignKey("companies.id")' in source
    assert 'ForeignKey("companies.id", ondelete="CASCADE")' not in source
    assert _module().COMPANY_INDEX == "ix_user_tour_completions_company_id"
