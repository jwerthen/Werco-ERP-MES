"""First-day checklist table: additive, isolated per company/user, default-deny."""

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).parents[1] / 'alembic/versions'
FILENAME = '153_first_day_checklist.py'
pytestmark = [pytest.mark.unit]


def module():
    spec = importlib.util.spec_from_file_location(FILENAME.removesuffix('.py'), VERSIONS / FILENAME)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


@pytest.fixture
def local_migration(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "first-day-checklist-migration.db"}')
    with engine.begin() as connection:
        connection.execute(sa.text('CREATE TABLE companies (id INTEGER PRIMARY KEY)'))
        connection.execute(sa.text('CREATE TABLE users (id INTEGER PRIMARY KEY)'))
        connection.execute(sa.text('INSERT INTO companies (id) VALUES (1), (2)'))
        connection.execute(sa.text('INSERT INTO users (id) VALUES (1), (2)'))
    return engine


def test_revision_still_revises_150_until_wave_2_heads_land():
    migration = module()
    assert migration.revision == '153_first_day_checklist'
    assert migration.down_revision == '150_work_order_batches'


def test_upgrade_creates_unique_company_user_table(local_migration):
    migration = module()
    with local_migration.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.upgrade()
        inspector = sa.inspect(connection)
        assert inspector.has_table('first_day_checklists')
        now = datetime.now(timezone.utc).isoformat()
        connection.execute(
            sa.text(
                'INSERT INTO first_day_checklists '
                '(company_id, user_id, version, completed_item_ids, dismissed, created_at, updated_at) '
                'VALUES (1, 1, 1, :items, 0, :now, :now)'
            ),
            {'items': '[]', 'now': now},
        )
        with pytest.raises(IntegrityError):
            connection.execute(
                sa.text(
                    'INSERT INTO first_day_checklists '
                    '(company_id, user_id, version, completed_item_ids, dismissed, created_at, updated_at) '
                    'VALUES (1, 1, 1, :items, 0, :now, :now)'
                ),
                {'items': '[]', 'now': now},
            )
