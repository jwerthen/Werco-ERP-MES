"""Per-user first-day / first-shift checklist progress.

Revision ID: 151_first_day_checklist
Revises: 150_work_order_batches
"""

import sqlalchemy as sa

from alembic import op

revision = '151_first_day_checklist'
down_revision = '150_work_order_batches'
branch_labels = None
depends_on = None

TABLE = 'first_day_checklists'


def _exists():
    return not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table(TABLE)


def _index(name, columns):
    if op.get_context().as_sql or name not in {row['name'] for row in sa.inspect(op.get_bind()).get_indexes(TABLE)}:
        op.create_index(name, TABLE, columns)


def upgrade():
    # create_all already builds this shape on a fresh install. Additive on an
    # existing installation: an empty table, no rows seeded.
    if not _exists():
        op.create_table(
            TABLE,
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('company_id', sa.Integer(), sa.ForeignKey('companies.id'), nullable=False),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
            sa.Column('completed_item_ids', sa.JSON(none_as_null=True), nullable=False, server_default='[]'),
            sa.Column('dismissed', sa.Boolean(), nullable=False, server_default='false'),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint('company_id', 'user_id', name='uq_first_day_checklist_company_user'),
            sa.CheckConstraint('version >= 1', name='ck_first_day_checklist_version'),
        )
    _index('ix_first_day_checklists_company_id', ['company_id'])
    _index('ix_first_day_checklists_user_id', ['user_id'])
    if op.get_bind().dialect.name == 'postgresql':
        op.execute('ALTER TABLE first_day_checklists ENABLE ROW LEVEL SECURITY')
        op.execute('REVOKE ALL ON TABLE first_day_checklists FROM PUBLIC')
        op.execute('REVOKE ALL ON SEQUENCE first_day_checklists_id_seq FROM PUBLIC')
        op.execute("""DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            REVOKE ALL ON TABLE first_day_checklists FROM anon;
            REVOKE ALL ON SEQUENCE first_day_checklists_id_seq FROM anon;
          END IF;
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            REVOKE ALL ON TABLE first_day_checklists FROM authenticated;
            REVOKE ALL ON SEQUENCE first_day_checklists_id_seq FROM authenticated;
          END IF;
        END $$""")


def downgrade():
    if op.get_context().as_sql or _exists():
        op.drop_table(TABLE)
