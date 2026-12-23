from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.models.time_entry import TimeEntrySource
from app.schemas.base import UTCModel


class AndonRaiseRequest(BaseModel):
    operation_id: int = Field(..., gt=0)
    button: Literal["material", "tooling_machine", "quality_drawing", "supervisor"]
    raised_via: Literal["kiosk", "crew", "desktop", "office"] = "desktop"
    source: Optional[TimeEntrySource] = None


class AndonCallResponse(UTCModel):
    id: int
    company_id: int
    work_order_id: int
    operation_id: Optional[int] = None
    work_order_number: Optional[str] = None
    operation_name: Optional[str] = None
    work_center_id: Optional[int] = None
    category: str
    severity: str
    status: str
    title: Optional[str] = None
    free_text_withheld: bool = False
    escalation_tier: int = 0
    sla_minutes: Optional[int] = None
    raised_via: Optional[str] = None
    reported_at: datetime
    acknowledged_at: Optional[datetime] = None
    responded_at: Optional[datetime] = None
    responded_by: Optional[int] = None
    last_escalated_at: Optional[datetime] = None
    elapsed_seconds: int = 0
