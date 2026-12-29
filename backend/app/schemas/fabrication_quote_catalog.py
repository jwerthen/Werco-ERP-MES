"""Strict Pydantic schemas for effective-dated RateBooks and normalized MaterialCatalog entries."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.fabrication_quote.schemas import Amount, Currency, Positive, StrictModel


class WorkCenterRateEntry(StrictModel):
    work_center_code: str = Field(min_length=1, max_length=64)
    process: str = Field(min_length=1, max_length=64)
    labor_rate_per_hour: Amount
    machine_rate_per_hour: Amount
    setup_rate_per_hour: Amount | None = None
    practical_utilization_pct: Annotated[Decimal, Field(gt=0, le=Decimal("100"), max_digits=6, decimal_places=2)] = (
        Decimal("60")
    )


class LaserSpeedRow(StrictModel):
    material_family: Literal["aluminum", "carbon_steel", "stainless_steel", "titanium", "copper_brass", "other"]
    thickness_mm: Positive
    speed_mm_per_second: Positive
    pierce_seconds: Amount
    assist_gas_cost_per_hour: Amount = Decimal("0")
    speed_includes_dynamics: bool = False
    dynamics_allowance_seconds: Amount = Decimal("0")


class BrakeDefaults(StrictModel):
    seconds_per_hit: Positive
    handling_seconds: Amount
    inspection_seconds: Amount
    setup_seconds: Amount
    machine_seconds_per_hit: Positive


class WeldDefaults(StrictModel):
    process: Literal["MIG", "TIG", "fiber_laser"]
    travel_speed_mm_per_second: Positive
    arc_on_factor: Annotated[Decimal, Field(gt=0, le=Decimal("1"), max_digits=10, decimal_places=6)]
    fitup_seconds_per_part: Amount
    nonweld_labor_seconds: Amount
    nonweld_machine_seconds: Amount


class SecondaryOpDefaults(StrictModel):
    deburr_seconds_per_part: Amount = Decimal("90")
    hardware_insert_seconds: Amount = Decimal("7")
    outside_service_lot_min_p50: Amount = Decimal("150")
    outside_service_lot_min_p80: Amount = Decimal("275")


class RateBookPayload(StrictModel):
    work_centers: list[WorkCenterRateEntry] = Field(min_length=1, max_length=200)
    laser_speeds: list[LaserSpeedRow] = Field(default_factory=list, max_length=500)
    brake_defaults: BrakeDefaults | None = None
    weld_defaults: list[WeldDefaults] = Field(default_factory=list, max_length=20)
    secondary_defaults: SecondaryOpDefaults = Field(default_factory=SecondaryOpDefaults)


class SaveFabricationRateBook(StrictModel):
    key: UUID | None = None
    expected_revision: int | None = Field(default=None, strict=True, ge=1)
    name: str = Field(min_length=1, max_length=200)
    currency: Currency = "USD"
    effective_from: date
    valid_until: date | None = None
    calibration_status: Literal["uncalibrated_guardrail", "shop_reviewed", "calibrated"] = "uncalibrated_guardrail"
    rates: RateBookPayload
    evidence_note: str = Field(min_length=1, max_length=4000)

    @field_validator("name", "evidence_note")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Provide a nonblank value")
        return cleaned

    @model_validator(mode="after")
    def _validate_window_and_revision(self):
        if (self.key is None) != (self.expected_revision is None):
            raise ValueError("Provide key and expected_revision together to append a revision")
        if self.valid_until is not None and self.valid_until < self.effective_from:
            raise ValueError("valid_until must be on or after effective_from")
        return self


class SaveFabricationMaterialCatalogItem(StrictModel):
    key: UUID | None = None
    expected_revision: int | None = Field(default=None, strict=True, ge=1)
    sku_code: str = Field(min_length=1, max_length=80)
    material_family: Literal["aluminum", "carbon_steel", "stainless_steel", "titanium", "copper_brass", "other"]
    alloy: str = Field(min_length=1, max_length=64)
    spec: str | None = Field(default=None, max_length=100)
    form: Literal["sheet", "plate", "bar", "tube"] = "sheet"
    gauge_label: str | None = Field(default=None, max_length=32)
    nominal_thickness_mm: Positive
    thickness_tolerance_mm: Amount | None = None
    sheet_width_mm: Positive | None = None
    sheet_height_mm: Positive | None = None
    density_kg_m3: Positive | None = None
    currency: Currency = "USD"
    base_unit_price: Amount
    alloy_surcharge: Amount = Decimal("0")
    freight_per_unit: Amount = Decimal("0")
    scrap_credit_pct: Annotated[Decimal, Field(ge=0, le=Decimal("1"), max_digits=10, decimal_places=6)] = Decimal("0")
    price_unit: Literal["sheet", "kg", "lb", "ft2", "m2", "each"] = "sheet"
    effective_from: date
    valid_until: date | None = None
    supplier_name: str | None = Field(default=None, max_length=200)
    is_stocked: bool = True
    grain_restricted: bool = False
    evidence_note: str = Field(min_length=1, max_length=4000)

    @field_validator("sku_code", "alloy", "evidence_note")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Provide a nonblank value")
        return cleaned

    @field_validator("spec", "gauge_label", "supplier_name")
    @classmethod
    def _optional_clean(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    @model_validator(mode="after")
    def _validate_window_and_revision(self):
        if (self.key is None) != (self.expected_revision is None):
            raise ValueError("Provide key and expected_revision together to append a revision")
        if self.valid_until is not None and self.valid_until < self.effective_from:
            raise ValueError("valid_until must be on or after effective_from")
        return self


class SyncInventoryPricingRequest(StrictModel):
    effective_from: date | None = None
    import_missing_sheets: bool = True
    dry_run: bool = False


class ApplyPrecisionFabStarterPack(StrictModel):
    """Options for installing the Precision Aerospace & Sheet-Metal Fab starter pack."""

    effective_from: date | None = None
    install_rate_book: bool = True
    install_materials: bool = True
    overwrite_existing_skus: bool = False
    calibration_status: Literal["uncalibrated_guardrail", "shop_reviewed"] = "uncalibrated_guardrail"
