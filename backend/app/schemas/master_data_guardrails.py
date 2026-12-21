"""Request/response contracts for Wave 3 slice W3.1 master-data guardrails."""

from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from app.schemas.base import UTCModel


class SkuMatchRow(UTCModel):
    part_id: int
    part_number: str
    name: str
    score: float
    reason: str


class SkuMatchResponse(UTCModel):
    query: str
    matches: List[SkuMatchRow]


class NearDuplicateResponse(UTCModel):
    part_number: str
    name: str
    matches: List[SkuMatchRow]


class MaterialSkuBuildRequest(BaseModel):
    stock_form: str = Field(..., description="sheet, plate, bar, hardware, or consumable")
    alloy: str = ""
    thickness: str = ""
    width: str = ""
    length: str = ""
    size: str = ""
    finish: str = ""


class MaterialSkuBuildResponse(UTCModel):
    part_number: str
    name: str
    part_type: str
    unit_of_measure: str
    description: str
    near_duplicates: List[SkuMatchRow] = Field(default_factory=list)


class BomBulkTagRequest(BaseModel):
    item_ids: List[int] = Field(..., min_length=1, max_length=200)
    tags: str = Field(..., min_length=1)
    mode: str = Field(default="add", description="add, replace, or remove")

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: str) -> str:
        from app.services.bom_line_tags import normalize_tags

        normalized = normalize_tags(value)
        if not normalized:
            raise ValueError("tags must name at least one tag")
        return normalized

    @field_validator("mode")
    @classmethod
    def _mode(cls, value: str) -> str:
        key = (value or "").strip().lower()
        if key not in {"add", "replace", "remove"}:
            raise ValueError("mode must be add, replace, or remove")
        return key


class BomBulkTagItemResult(UTCModel):
    item_id: int
    tags: Optional[str] = None


class BomBulkTagResponse(UTCModel):
    bom_id: int
    updated_count: int
    items: List[BomBulkTagItemResult]


class LaserThicknessRouteCreate(BaseModel):
    min_thickness_in: float = Field(..., ge=0)
    max_thickness_in: float = Field(..., ge=0)
    work_center_id: int
    notes: Optional[str] = Field(default=None, max_length=255)

    @field_validator("max_thickness_in")
    @classmethod
    def _window(cls, value: float, info):
        minimum = info.data.get("min_thickness_in")
        if minimum is not None and value < minimum:
            raise ValueError("max_thickness_in must be greater than or equal to min_thickness_in")
        return value


class LaserThicknessRouteUpdate(BaseModel):
    min_thickness_in: Optional[float] = Field(default=None, ge=0)
    max_thickness_in: Optional[float] = Field(default=None, ge=0)
    work_center_id: Optional[int] = None
    notes: Optional[str] = Field(default=None, max_length=255)
    is_active: Optional[bool] = None


class LaserThicknessRouteResponse(UTCModel):
    id: int
    min_thickness_in: float
    max_thickness_in: float
    work_center_id: int
    work_center_name: Optional[str] = None
    notes: Optional[str] = None
    is_active: bool
