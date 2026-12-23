"""Flow Cockpit request/response contracts."""

from datetime import date, datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import Annotated

from app.models.work_order import WorkOrderStatus
from app.schemas.base import UTCModel

STALE_DRAFT_AGE_CHOICES = ("7", "14", "30", "all")
DEFAULT_STALE_DRAFT_AGE = "14"
AT_RISK_HORIZON_DAYS = 3  # 72 hours, judged on the company-local promise date
BULK_TRIAGE_MAX = 50


class FlowCockpitKpis(UTCModel):
    stale_drafts: int = Field(..., ge=0, description="Live DRAFT work orders older than 14 days.")
    overdue: int = Field(..., ge=0, description="Active work orders past their promise date (late_work_order_clause).")
    at_risk: int = Field(
        ...,
        ge=0,
        description="Active, not overdue, promise date within 72 hours, and not already counted as blocked.",
    )
    blocked: int = Field(..., ge=0, description="Active work orders on hold or with an unresolved blocker.")


class FlowCockpitDraftRow(UTCModel):
    id: int
    version: int
    work_order_number: str
    part_id: Optional[int] = None
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    customer_name: Optional[str] = None
    customer_po: Optional[str] = None
    status: WorkOrderStatus
    priority: int
    quantity_ordered: float
    due_date: Optional[date] = None
    created_at: Optional[datetime] = None
    age_days: int = Field(..., ge=0)
    operation_count: int = 0


class FlowCockpitLateRiskRow(UTCModel):
    id: int
    work_order_number: str
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    customer_name: Optional[str] = None
    status: WorkOrderStatus
    priority: int
    due_date: Optional[date] = None
    promise_date: Optional[date] = None
    days_late: int = 0
    days_until_due: Optional[int] = None
    risk: Literal["overdue", "at_risk", "blocked"]
    current_operation: Optional[str] = None
    current_operation_status: Optional[str] = None
    work_center_id: Optional[int] = None
    work_center_code: Optional[str] = None
    work_center_name: Optional[str] = None
    blocker_status: Optional[str] = None
    blocker_title: Optional[str] = None
    on_hold: bool = False


class FlowCockpitAssembly(UTCModel):
    id: int
    part_number: str
    name: str


class FlowCockpitResponse(UTCModel):
    today: date
    stale_age: Literal["7", "14", "30", "all"]
    kpis: FlowCockpitKpis
    stale_drafts: List[FlowCockpitDraftRow]
    stale_drafts_total: int
    stale_drafts_skip: int
    stale_drafts_limit: int
    late_risk: List[FlowCockpitLateRiskRow]
    customers: List[str]
    assemblies: List[FlowCockpitAssembly]


class WorkOrderBulkTriageRequest(BaseModel):
    """1-50 positive ids. Repeats count toward the 50 and are de-duplicated."""

    model_config = ConfigDict(extra="forbid")

    work_order_ids: List[Annotated[int, Field(gt=0)]] = Field(..., min_length=1, max_length=BULK_TRIAGE_MAX)


class WorkOrderBulkTriageResult(UTCModel):
    work_order_id: int
    work_order_number: Optional[str] = None
    status: Literal["cancelled", "archived", "error"]
    detail: Optional[str] = None


class WorkOrderBulkTriageResponse(UTCModel):
    results: List[WorkOrderBulkTriageResult]
    succeeded_count: int = Field(..., ge=0)
    error_count: int = Field(..., ge=0)
