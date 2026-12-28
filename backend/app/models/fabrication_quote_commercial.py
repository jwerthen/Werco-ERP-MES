"""Commercial terms, persisted quantity/lead-time tiers, win/loss disposition,
and load-aware due-date promise snapshots for fabrication quotes.

Separated from immutable FabricationQuoteRevision engineering/cost snapshots so
commercial disposition (won/lost/no_bid/expired), RFQ type, and win probability
can be updated cleanly throughout the sales lifecycle without mutating frozen
manufacturing cost revisions.
"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from app.db.database import Base
from app.db.mixins import TenantMixin

RFQ_TYPES = ("firm", "budgetary", "repeat", "expedite", "engineering_change")
COMMERCIAL_DISPOSITIONS = ("open", "won", "lost", "no_bid", "expired")
LOSS_REASONS = (
    "price",
    "lead_time",
    "capability",
    "quality_cert",
    "customer_cancelled",
    "no_response",
    "other",
)


class FabricationQuoteCommercial(Base, TenantMixin):
    __tablename__ = "fabrication_quote_commercial"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "quote_id"],
            ["fabrication_quotes.company_id", "fabrication_quotes.id"],
            name="fk_fqc_quote",
        ),
        UniqueConstraint("company_id", "quote_id", name="uq_fqc_company_quote"),
        CheckConstraint(
            "rfq_type IN ('firm', 'budgetary', 'repeat', 'expedite', 'engineering_change')",
            name="ck_fqc_rfq_type",
        ),
        CheckConstraint(
            "disposition IN ('open', 'won', 'lost', 'no_bid', 'expired')",
            name="ck_fqc_disposition",
        ),
        CheckConstraint(
            "loss_reason IS NULL OR loss_reason IN "
            "('price', 'lead_time', 'capability', 'quality_cert', 'customer_cancelled', 'no_response', 'other')",
            name="ck_fqc_loss_reason",
        ),
        CheckConstraint("win_probability >= 0.0 AND win_probability <= 1.0", name="ck_fqc_win_prob"),
        CheckConstraint("valid_days >= 1 AND valid_days <= 365", name="ck_fqc_valid_days"),
        CheckConstraint("version >= 1", name="ck_fqc_version"),
        Index("ix_fqc_company_disposition", "company_id", "disposition", "rfq_type"),
    )

    id = Column(Integer, primary_key=True)
    quote_id = Column(Integer, nullable=False, index=True)
    version = Column(Integer, nullable=False, default=1)

    rfq_type = Column(String(32), nullable=False, default="firm")
    win_probability = Column(Float, nullable=False, default=0.35)
    disposition = Column(String(20), nullable=False, default="open")
    loss_reason = Column(String(32), nullable=True)
    competitor_name = Column(String(150), nullable=True)
    price_delta_pct = Column(Float, nullable=True)
    disposition_note = Column(Text, nullable=False, default="")
    disposition_at = Column(DateTime, nullable=True)

    payment_terms = Column(String(100), nullable=False, default="Net 30")
    valid_days = Column(Integer, nullable=False, default=30)

    quantity_tiers_json = Column(JSON, nullable=False, default=list)
    lead_time_tiers_json = Column(JSON, nullable=False, default=list)
    promised_lead_time_days = Column(Integer, nullable=True)
    promised_due_date = Column(Date, nullable=True)
    due_date_snapshot_json = Column(JSON, nullable=True)

    updated_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


def commercial_security_ddl(dialect: str) -> list[str]:
    """PostgreSQL RLS & role-denial hardening matching fabrication_quote.py."""
    if dialect != "postgresql":
        return []
    return [
        "ALTER TABLE fabrication_quote_commercial ENABLE ROW LEVEL SECURITY",
        "REVOKE ALL ON TABLE fabrication_quote_commercial FROM PUBLIC",
        "REVOKE ALL ON SEQUENCE fabrication_quote_commercial_id_seq FROM PUBLIC",
        (
            "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN "
            "REVOKE ALL ON TABLE fabrication_quote_commercial FROM anon; "
            "REVOKE ALL ON SEQUENCE fabrication_quote_commercial_id_seq FROM anon; END IF; END $$"
        ),
        (
            "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN "
            "REVOKE ALL ON TABLE fabrication_quote_commercial FROM authenticated; "
            "REVOKE ALL ON SEQUENCE fabrication_quote_commercial_id_seq FROM authenticated; END IF; END $$"
        ),
    ]
