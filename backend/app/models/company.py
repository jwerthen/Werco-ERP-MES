from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship

from app.db.database import Base


class Company(Base):
    """
    Represents a company/organization using the ERP system.
    Supports parent-child hierarchy (e.g., Werco -> acquired subsidiaries).
    """

    __tablename__ = "companies"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    slug = Column(String(100), unique=True, index=True, nullable=False)
    logo_url = Column(String(500), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)

    # Per-company kill switch for outbound AI document-extraction egress to the
    # Anthropic API -- defaults OFF (mirrors allow_carrier_egress / allow_print_egress).
    allow_ai_egress = Column(Boolean, nullable=False, default=False, server_default="false")

    # Per-company kill switch for outbound SMS egress to Twilio (CUI boundary crossing).
    # Defaults OFF, fail-closed at the sms_service layer -- exactly the allow_ai_egress
    # pattern. The column is added now (PR 1) so the schema is stable; Twilio calls arrive
    # in PR 4.
    allow_sms_egress = Column(Boolean, nullable=False, default=False, server_default="false")

    # Badge sign-on policy (migration 130, AS9100D 8.5.2): when ON, a badge / employee-ID
    # sign-on for a user with no floor PIN is refused 403 ``floor_pin_not_set``. Defaults OFF,
    # so every existing company signs in exactly as before. Flipped only by
    # ``PUT /companies/me/floor-pin-policy`` (Admin, never an API token, required audit).
    require_floor_pin = Column(Boolean, nullable=False, default=False, server_default="false")

    # Shop-floor AS9100D hard interlocks (migration 163_floor_interlocks_raw_labor):
    # Both default OFF so existing tenants keep warn-and-record posture until explicitly enabled.
    enforce_qualification_interlock = Column(Boolean, nullable=False, default=False, server_default="false")
    enforce_calibration_interlock = Column(Boolean, nullable=False, default=False, server_default="false")

    # Hierarchy: parent company (e.g., Werco) -> subsidiaries
    parent_company_id = Column(Integer, ForeignKey("companies.id"), nullable=True)

    # Company-level settings
    timezone = Column(String(50), default="America/Chicago")
    address = Column(Text, nullable=True)
    phone = Column(String(50), nullable=True)
    website = Column(String(255), nullable=True)

    # Audit fields
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    parent = relationship("Company", remote_side=[id], backref="subsidiaries")
    users = relationship("User", back_populates="company")
