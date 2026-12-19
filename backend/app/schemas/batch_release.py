"""Batch-release preview and create contracts. The preview writes nothing."""

from datetime import date
from typing import Dict, List, Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.base import UTCModel
from app.services.bom_line_release import normalize_release_group

# Preview and create share this body. Create writes one draft per unit plus the
# grouped children, and one audit row per work order. Those audit rows take the
# global audit-chain lock, held until commit, so the cap matches template use
# (20) rather than an unbounded request. 2, 4 and 20 are ordinary values.
MAX_BATCH_QUANTITY = 20


class BatchReleasePreviewRequest(BaseModel):
    part_id: int = Field(gt=0)
    batch_quantity: int = Field(ge=1, le=MAX_BATCH_QUANTITY)
    unit_numbers: List[str] = Field(default_factory=list)
    customer_po: Optional[str] = Field(default=None, max_length=100)
    due_date: Optional[date] = None
    customer_name: Optional[str] = Field(default=None, max_length=255)
    # Optional default machine per release group, used only when a child part has
    # no released routing and the BOM line itself has no work_center_id.
    group_work_centers: Optional[Dict[str, int]] = None
    # When set, attach these existing draft unit work orders instead of creating
    # new unit jobs. N is the length of this list and must equal batch_quantity.
    unit_work_order_ids: Optional[List[int]] = None

    @field_validator("unit_numbers")
    @classmethod
    def _unit_numbers_are_labels(cls, value: List[str]) -> List[str]:
        cleaned: List[str] = []
        for raw in value:
            if not isinstance(raw, str):
                raise ValueError("Each unit number must be text.")
            label = raw.strip()
            if not label:
                raise ValueError("Each unit number must be a non-empty label.")
            if len(label) > 50:
                raise ValueError("A unit number must be 50 characters or fewer.")
            cleaned.append(label)
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("Unit numbers must be unique within the request.")
        return cleaned

    @field_validator("unit_work_order_ids")
    @classmethod
    def _unit_work_order_ids_are_ids(cls, value: Optional[List[int]]) -> Optional[List[int]]:
        if value is None:
            return None
        cleaned: List[int] = []
        for raw in value:
            if not isinstance(raw, int) or isinstance(raw, bool) or raw <= 0:
                raise ValueError("Each unit work order id must be a positive integer.")
            cleaned.append(raw)
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("Unit work order ids must be unique within the request.")
        if len(cleaned) > MAX_BATCH_QUANTITY:
            raise ValueError(f"Attach at most {MAX_BATCH_QUANTITY} draft unit work orders.")
        return cleaned

    @field_validator("group_work_centers")
    @classmethod
    def _group_work_centers_are_ids(cls, value: Optional[Dict[str, int]]) -> Optional[Dict[str, int]]:
        if value is None:
            return None
        cleaned: Dict[str, int] = {}
        for raw_group, raw_id in value.items():
            try:
                group = normalize_release_group(raw_group)
            except HTTPException as exc:
                raise ValueError(str(exc.detail)) from exc
            if group is None:
                raise ValueError("Each group work center needs a release group, such as BRAKE, ROLL, or WELD-SUB.")
            if not isinstance(raw_id, int) or isinstance(raw_id, bool) or raw_id <= 0:
                raise ValueError("Each group work center must be a work center id.")
            cleaned[group] = raw_id
        return cleaned

    @model_validator(mode="after")
    def _attach_or_create_units(self) -> "BatchReleasePreviewRequest":
        ids = self.unit_work_order_ids or []
        if ids:
            if self.unit_numbers:
                raise ValueError("Attach existing draft units with unit_work_order_ids, and leave unit_numbers empty.")
            if len(ids) != self.batch_quantity:
                raise ValueError("batch_quantity must equal the number of selected unit work orders.")
        elif self.unit_work_order_ids is not None and len(self.unit_work_order_ids) == 0:
            raise ValueError("Select at least one draft unit work order to attach.")
        return self


class BatchReleasePreviewOperation(UTCModel):
    name: str
    part_number: Optional[str] = None
    component_part_id: Optional[int] = None
    component_quantity: Optional[float] = None
    work_center_id: Optional[int] = None
    work_center_name: Optional[str] = None
    sequence: int


class BatchReleasePreviewWorkOrder(UTCModel):
    role: Literal["batch_child", "unit"]
    release_group: Optional[str] = None
    part_id: Optional[int] = None
    part_number: Optional[str] = None
    quantity_ordered: float
    sequential_operations: bool
    unit_number: Optional[str] = None
    work_order_id: Optional[int] = None
    work_order_number: Optional[str] = None
    operations: List[BatchReleasePreviewOperation]


class BatchReleasePreviewWarning(UTCModel):
    code: str
    message: str


class BatchReleasePreviewResponse(UTCModel):
    part_id: int
    part_number: str
    batch_quantity: int
    customer_po: Optional[str] = None
    due_date: Optional[date] = None
    customer_name: Optional[str] = None
    work_orders: List[BatchReleasePreviewWorkOrder]
    warnings: List[BatchReleasePreviewWarning]


class BatchReleaseCreateRequest(BatchReleasePreviewRequest):
    """Same body as the preview. Create writes the drafts the preview listed."""


class BatchReleaseCreatedWorkOrder(BatchReleasePreviewWorkOrder):
    id: int
    work_order_number: str
    status: str
    work_order_type: str


class BatchReleaseCreateResponse(UTCModel):
    batch_id: int
    part_id: int
    part_number: str
    batch_quantity: int
    customer_po: Optional[str] = None
    due_date: Optional[date] = None
    customer_name: Optional[str] = None
    work_orders: List[BatchReleaseCreatedWorkOrder]
    warnings: List[BatchReleasePreviewWarning]


class BatchReleaseEligibleUnit(UTCModel):
    id: int
    work_order_number: str
    unit_number: Optional[str] = None
    customer_name: Optional[str] = None
    customer_po: Optional[str] = None
    quantity_ordered: float
    status: str
    work_order_type: str
    part_id: Optional[int] = None


class BatchReleaseEligibleUnitsResponse(UTCModel):
    part_id: int
    part_number: str
    work_orders: List[BatchReleaseEligibleUnit]
