from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

from app.schemas.base import UTCModel


class CompanyBase(UTCModel):
    name: str = Field(..., min_length=1, max_length=255, description="Company name")
    slug: Optional[str] = Field(None, max_length=100, description="URL-safe identifier")
    logo_url: Optional[str] = Field(None, max_length=500)
    timezone: str = Field(default="America/Chicago", max_length=50)
    address: Optional[str] = None
    phone: Optional[str] = Field(None, max_length=50)
    website: Optional[str] = Field(None, max_length=255)


class CompanyUpdate(BaseModel):
    name: Optional[str] = Field(None, max_length=255)
    logo_url: Optional[str] = Field(None, max_length=500)
    timezone: Optional[str] = Field(None, max_length=50)
    address: Optional[str] = None
    phone: Optional[str] = Field(None, max_length=50)
    website: Optional[str] = Field(None, max_length=255)
    is_active: Optional[bool] = None


class CompanyResponse(CompanyBase):
    id: int
    is_active: bool
    allow_ai_egress: bool
    allow_sms_egress: bool = False
    # Badge sign-on policy (AS9100D 8.5.2): a badge user with no floor PIN is refused.
    require_floor_pin: bool = False
    parent_company_id: Optional[int] = None
    created_at: datetime
    updated_at: datetime
    user_count: Optional[int] = None

    class Config:
        from_attributes = True


class CompanyAIEgressUpdate(BaseModel):
    """Request body for the dedicated AI-egress kill-switch toggle."""

    allow_ai_egress: bool = Field(..., description="Allow outbound AI document-extraction egress to the Anthropic API")


class CompanySMSEgressUpdate(BaseModel):
    """Request body for the dedicated SMS-egress kill-switch toggle."""

    allow_sms_egress: bool = Field(..., description="Allow outbound notification SMS egress to Twilio")


class CompanyFeatureFlagState(BaseModel):
    """One resolved flag for the active company."""

    key: str
    enabled: bool
    overridden: bool = Field(
        ...,
        description="True when this company has an explicit override row; False when the install default applies",
    )
    default: bool = Field(..., description="Install-wide default from settings")


class CompanyFeatureFlagsResponse(BaseModel):
    flags: list[CompanyFeatureFlagState]


class CompanyFeatureFlagUpdate(BaseModel):
    enabled: bool = Field(..., description="Turn the flag on or off for the active company")


class CompanyFloorPinPolicyUpdate(BaseModel):
    """Request body for the badge-sign-on PIN policy toggle."""

    require_floor_pin: bool = Field(
        ...,
        description="Require a floor PIN at badge / employee-ID sign-on; a badge user with no PIN is then refused",
    )


class CompanyFloorPinPolicyResponse(CompanyResponse):
    """The company record after the policy change, plus how many badge users have no PIN yet."""

    users_without_pin: int = Field(
        ...,
        description=(
            "Active users of the company with an employee ID and no floor PIN, platform accounts excluded "
            "(refused at badge sign-on while the policy is on)"
        ),
    )


class CompanyListResponse(BaseModel):
    id: int
    name: str
    slug: str
    logo_url: Optional[str] = None
    is_active: bool
    user_count: int = 0
    active_work_orders: int = 0

    class Config:
        from_attributes = True
