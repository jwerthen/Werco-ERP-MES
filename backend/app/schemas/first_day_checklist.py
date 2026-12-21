"""Request and response contracts for the first-day checklist."""

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field

from app.schemas.base import UTCModel


class FirstDayChecklistItem(UTCModel):
    id: str
    label: str
    href: str
    completed: bool


class FirstDayChecklistResponse(UTCModel):
    available: bool
    company_id: int
    version: int
    role: Optional[str] = None
    title: Optional[str] = None
    items: List[FirstDayChecklistItem] = Field(default_factory=list)
    dismissed: bool = False
    updated_at: Optional[datetime] = None
    can_edit: bool = False


class FirstDayChecklistSave(BaseModel):
    expected_company_id: int
    expected_version: int
    completed_item_ids: List[str] = Field(default_factory=list)
    dismissed: bool = False
