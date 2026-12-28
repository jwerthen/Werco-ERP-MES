"""Create fabrication_quote_commercial table for persisted quantity/lead-time
tiers, RFQ classification, win/loss disposition, and due-date promise snapshots.

Revision ID: 161_fabrication_quote_commercial
Revises: 160_auth_cache_generations
Create Date: 2026-12-28
"""

import sqlalchemy as sa

from alembic import op

revision = "161_fabrication_quote_commercial"
down_revision = "160_auth_cache_generations"
branch_labels = None
depends_on = None


def _offline() -> bool:
    return op.get_context().as_sql


def _has_table(name: str) -> bool:
    if _offline():
        return False
    return name in sa.inspect(op.get_bind()).get_table_names()


def _has_index(table: str, name: str) -> bool:
    if _offline():
        return False
    return any(idx["name"] == name for idx in sa.inspect(op.get_bind()).get_indexes(table))


def _security() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    table = "fabrication_quote_commercial"
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON SEQUENCE {table}_id_seq FROM PUBLIC")
    for role in ("anon", "authenticated"):
        op.execute(
            f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}') THEN "
            f"REVOKE ALL ON TABLE {table} FROM {role}; "
            f"REVOKE ALL ON SEQUENCE {table}_id_seq FROM {role}; END IF; END $$"
        )


def upgrade() -> None:
    if not _has_table("fabrication_quote_commercial"):
        op.create_table(
            "fabrication_quote_commercial",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("quote_id", sa.Integer(), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("rfq_type", sa.String(length=32), nullable=False, server_default="firm"),
            sa.Column("win_probability", sa.Float(), nullable=False, server_default="0.35"),
            sa.Column("disposition", sa.String(length=20), nullable=False, server_default="open"),
            sa.Column("loss_reason", sa.String(length=32), nullable=True),
            sa.Column("competitor_name", sa.String(length=150), nullable=True),
            sa.Column("price_delta_pct", sa.Float(), nullable=True),
            sa.Column("disposition_note", sa.Text(), nullable=False, server_default=""),
            sa.Column("disposition_at", sa.DateTime(), nullable=True),
            sa.Column("payment_terms", sa.String(length=100), nullable=False, server_default="Net 30"),
            sa.Column("valid_days", sa.Integer(), nullable=False, server_default="30"),
            sa.Column("quantity_tiers_json", sa.JSON(), nullable=False),
            sa.Column("lead_time_tiers_json", sa.JSON(), nullable=False),
            sa.Column("promised_lead_time_days", sa.Integer(), nullable=True),
            sa.Column("promised_due_date", sa.Date(), nullable=True),
            sa.Column("due_date_snapshot_json", sa.JSON(), nullable=True),
            sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["company_id", "quote_id"],
                ["fabrication_quotes.company_id", "fabrication_quotes.id"],
                name="fk_fqc_quote",
            ),
            sa.UniqueConstraint("company_id", "quote_id", name="uq_fqc_company_quote"),
            sa.CheckConstraint(
                "rfq_type IN ('firm', 'budgetary', 'repeat', 'expedite', 'engineering_change')",
                name="ck_fqc_rfq_type",
            ),
            sa.CheckConstraint(
                "disposition IN ('open', 'won', 'lost', 'no_bid', 'expired')",
                name="ck_fqc_disposition",
            ),
            sa.CheckConstraint(
                "loss_reason IS NULL OR loss_reason IN "
                "('price', 'lead_time', 'capability', 'quality_cert', 'customer_cancelled', 'no_response', 'other')",
                name="ck_fqc_loss_reason",
            ),
            sa.CheckConstraint("win_probability >= 0.0 AND win_probability <= 1.0", name="ck_fqc_win_prob"),
            sa.CheckConstraint("valid_days >= 1 AND valid_days <= 365", name="ck_fqc_valid_days"),
            sa.CheckConstraint("version >= 1", name="ck_fqc_version"),
        )
    if not _has_index("fabrication_quote_commercial", "ix_fabrication_quote_commercial_company_id"):
        op.create_index("ix_fabrication_quote_commercial_company_id", "fabrication_quote_commercial", ["company_id"])
    if not _has_index("fabrication_quote_commercial", "ix_fabrication_quote_commercial_quote_id"):
        op.create_index("ix_fabrication_quote_commercial_quote_id", "fabrication_quote_commercial", ["quote_id"])
    if not _has_index("fabrication_quote_commercial", "ix_fqc_company_disposition"):
        op.create_index(
            "ix_fqc_company_disposition",
            "fabrication_quote_commercial",
            ["company_id", "disposition", "rfq_type"],
        )
    _security()


def downgrade() -> None:
    if _offline() or _has_table("fabrication_quote_commercial"):
        op.drop_table("fabrication_quote_commercial")
