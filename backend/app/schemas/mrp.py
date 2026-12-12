from datetime import date, datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.core.validation import Money, MoneySmall
from app.models.mrp import MRPRunStatus, PlanningAction
from app.schemas.base import UTCModel


class MRPRunCreate(BaseModel):
    planning_horizon_days: int = 90
    include_safety_stock: bool = True
    include_allocated: bool = True


class MRPRunResponse(UTCModel):
    id: int
    run_number: str
    planning_horizon_days: int
    include_safety_stock: bool
    include_allocated: bool
    status: MRPRunStatus
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    error_message: Optional[str]
    total_parts_analyzed: int
    total_requirements: int
    total_actions: int
    # Unit change log PR 14 (migration 148): the exact number of skip-report entries -- each
    # (work order, BOM line) whose component part is deleted, inactive or not in the company, plus one
    # per open work order whose own part is deleted. The entries
    # themselves are on :class:`MRPRunDetail` only, so the run LIST never ships them.
    total_skipped_lines: int = 0
    created_at: datetime

    class Config:
        from_attributes = True


class MRPSkippedLine(UTCModel):
    """One entry of a run's retired-component skip report (``MRPRun.skipped_lines``, capped at 200).

    ``kind``: ``bom_line`` -- a BOM line whose component is dead, reported once per (work order,
    line) with ``quantity_skipped`` summed over every path that reached it; ``work_order_part`` --
    an open work order whose OWN part is deleted, so its BOM was not exploded (``bom_item_id``,
    ``item_number`` and ``bom_level`` are None). A ``not_in_company`` component carries no part id
    and no part number.
    """

    model_config = ConfigDict(extra="ignore")

    kind: Literal["bom_line", "work_order_part"] = "bom_line"
    work_order_id: Optional[int] = None
    work_order_number: Optional[str] = None
    bom_id: Optional[int] = None
    bom_revision: Optional[str] = None
    bom_item_id: Optional[int] = None
    item_number: Optional[int] = None
    component_part_id: Optional[int] = None
    component_part_number: Optional[str] = None
    reason: Literal["deleted", "inactive", "not_in_company"]
    quantity_skipped: float = 0.0
    bom_level: Optional[int] = None


class PartSummary(BaseModel):
    id: int
    part_number: str
    name: str
    part_type: str

    class Config:
        from_attributes = True


class MRPRequirementResponse(UTCModel):
    id: int
    mrp_run_id: int
    part_id: int
    part: Optional[PartSummary] = None
    required_date: date
    quantity_required: float
    quantity_on_hand: float
    quantity_on_order: float
    quantity_allocated: float
    quantity_available: float
    quantity_shortage: float
    source_type: Optional[str]
    source_number: Optional[str]
    bom_level: int

    class Config:
        from_attributes = True


class MRPActionResponse(UTCModel):
    id: int
    mrp_run_id: int
    part_id: int
    part: Optional[PartSummary] = None
    action_type: PlanningAction
    priority: int
    quantity: float
    required_date: date
    suggested_order_date: date
    current_date: Optional[date]
    reference_type: Optional[str]
    reference_number: Optional[str]
    is_processed: bool
    processed_at: Optional[datetime]
    result_reference: Optional[str]
    supply_draft: Optional[dict] = None
    notes: Optional[str]

    class Config:
        from_attributes = True


class MRPRunDetail(MRPRunResponse):
    requirements: List[MRPRequirementResponse] = Field(default_factory=list)
    actions: List[MRPActionResponse] = Field(default_factory=list)
    # The stored skip report (first 200 entries; ``total_skipped_lines`` is the exact count). Empty
    # for a run with nothing skipped and for a pre-148 run.
    skipped_lines: List[MRPSkippedLine] = Field(default_factory=list)


class MRPPartAnalysis(BaseModel):
    """Analysis for a single part"""

    part_id: int
    part_number: str
    part_name: str
    part_type: str
    lead_time_days: int
    safety_stock: float
    reorder_point: float

    # Current inventory status
    on_hand: float
    allocated: float
    available: float
    on_order: float

    # Requirements summary
    total_required: float
    total_shortage: float

    # Time-phased requirements (by week)
    weekly_requirements: List[dict]

    # Recommended actions
    actions: List[MRPActionResponse]


class ProcessActionRequest(BaseModel):
    """Request to process an MRP action"""

    action_id: int
    notes: Optional[str] = None


class ProcessActionResponse(BaseModel):
    success: bool
    message: str
    created_reference: Optional[str] = None  # WO or PO number


class MRPSupplyDraftRequest(BaseModel):
    request_key: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    review_token: str = Field(min_length=64, max_length=64)
    quantity: MoneySmall = Field(gt=0)
    due_date: date
    vendor_id: Optional[int] = Field(None, gt=0)
    unit_price: Money = Field(default=0, ge=0)
    work_center_id: Optional[int] = Field(None, gt=0)
    notes: str = Field(default="", max_length=1500)


class MRPSupplyDraftResponse(BaseModel):
    action_id: int
    mrp_run_id: int
    kind: Literal["purchase_order", "work_order"]
    id: int
    number: str
    url: str
    quantity: float
    status: str
    replayed: bool = False


class MRPPurchaseBatchLine(BaseModel):
    action_id: int = Field(gt=0)
    review_token: str = Field(min_length=64, max_length=64)
    quantity: MoneySmall = Field(gt=0)
    due_date: date
    vendor_id: int = Field(gt=0)
    unit_price: Money = Field(default=0, ge=0)
    notes: str = Field(default="", max_length=350)


class MRPPurchaseBatchRequest(BaseModel):
    request_key: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    lines: List[MRPPurchaseBatchLine] = Field(min_length=1, max_length=25)


class MRPPurchaseBatchResponse(BaseModel):
    drafts: List[MRPSupplyDraftResponse]
    purchase_orders: List[dict]
    replayed: bool = False
