from datetime import datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.validation import (
    Money,
    MoneySmall,
    NonNegativeInteger,
    PartNumber,
    Revision,
)
from app.models.part import PartType, UnitOfMeasure
from app.schemas.base import UTCModel
from app.services.supplier_approval_service import AslValueError, parse_scope


class PartBase(UTCModel):
    part_number: PartNumber
    revision: Revision = "A"
    name: str = Field(min_length=2, max_length=255)
    description: Optional[str] = Field(None, max_length=2000)
    part_type: PartType = Field(..., description="Type of part")
    unit_of_measure: UnitOfMeasure = UnitOfMeasure.EACH

    # Costing (all optional and non-negative)
    standard_cost: Money = Field(default=Decimal("0.0"))
    material_cost: Money = Field(default=Decimal("0.0"))
    labor_cost: Money = Field(default=Decimal("0.0"))
    overhead_cost: Money = Field(default=Decimal("0.0"))

    # Lead time
    lead_time_days: NonNegativeInteger = Field(default=0)

    # Inventory (all optional and non-negative)
    safety_stock: MoneySmall = Field(default=Decimal("0.0"))
    reorder_point: MoneySmall = Field(default=Decimal("0.0"))
    reorder_quantity: MoneySmall = Field(default=Decimal("0.0"))

    # Classification
    is_critical: bool = False
    requires_inspection: bool = True
    inspection_requirements: Optional[str] = Field(None, max_length=2000)

    # Customer info. ``customer_id`` links a live customer of the active company (404 otherwise);
    # when set, the server writes ``customer_name`` from that record and a disagreeing
    # ``customer_name`` in the same body is 422 (``services/part_customer_link_service``).
    # ``customer_name`` alone stays accepted as free text, as before migration 139.
    customer_id: Optional[int] = Field(None, ge=1, description="Linked customer record (same company)")
    customer_name: Optional[str] = Field(None, max_length=255)
    customer_part_number: Optional[str] = Field(None, max_length=100)
    drawing_number: Optional[str] = Field(None, max_length=100)

    @field_validator('part_number', mode='before')
    @classmethod
    def uppercase_part_number(cls, v: str) -> str:
        """Ensure part number is uppercase"""
        return v.upper().strip() if isinstance(v, str) else str(v)

    @field_validator('revision', mode='before')
    @classmethod
    def uppercase_revision(cls, v: str) -> str:
        """Ensure revision is uppercase"""
        return v.upper().strip() if isinstance(v, str) else str(v)

    @model_validator(mode='after')
    def validate_consistency(self) -> 'PartBase':
        """Ensure data consistency"""
        # Reorder quantity should be set if reorder point is set
        if self.reorder_point > 0 and self.reorder_quantity == 0:
            raise ValueError('Reorder quantity must be greater than 0 when reorder point is set')

        return self

    @field_validator('part_type', mode='before')
    @classmethod
    def normalize_part_type(cls, v):
        if isinstance(v, str):
            return v.strip().lower()
        return v

    @field_validator('unit_of_measure', mode='before')
    @classmethod
    def normalize_unit_of_measure(cls, v):
        if isinstance(v, str):
            return v.strip().lower()
        return v


class PartCreate(PartBase):
    pass


class PartUpdate(BaseModel):
    version: int = Field(..., ge=0, description="Version for optimistic locking")
    # **DELIBERATELY HERE AND ON ``PartResponse`` ONLY -- never on ``PartBase``.**
    # ``PartCreate`` is a bare subclass of ``PartBase`` and BOTH create endpoints splat
    # ``Part(**data)`` (``parts.py`` / ``materials.py``), as do both CSV importers. A
    # field on ``PartBase`` would therefore become settable on four write paths at once,
    # with no gate and no readiness check -- turning a shop-wide "consume this part's BOM
    # automatically, forever" policy into something a spreadsheet column can switch on.
    #
    # Turning it ON through ``PUT /parts/{id}`` or ``PUT /materials/{id}`` runs the shared
    # refusal gate (``parts.assert_backflush_change_allowed``, 409 on any blocking
    # readiness diagnostic). Turning it OFF is always allowed.
    backflush_components: Optional[bool] = Field(
        None,
        description=(
            "Opt this part into automatic BOM/routing component backflush at work-order "
            "completion. Enabling is refused (409) while the part's backflush readiness "
            "check reports blockers — see GET /parts/{part_id}/backflush-readiness."
        ),
    )
    # Same posture as ``backflush_components``: on PartUpdate and PartResponse only, so no
    # ``POST /parts`` create and no generic importer can set it. The single exception is Unit
    # Setup (owner decision D7, 2026-12-10): ``BOMImportItem.customer_supplied`` flags a part
    # that import CREATES, audited; it never flips an existing part. Owner decision 2026-11-22:
    # a customer-supplied part creates no MRP demand. Changing it is recorded by the update
    # handlers' ``log_update``.
    customer_supplied: Optional[bool] = Field(
        None,
        description=(
            "The customer furnishes this part (AS9100D 8.5.3). When true, MRP creates no demand "
            "for it: no requirement, no ORDER / MANUFACTURE / EXPEDITE action, no draft purchase "
            "order or work order, and its own BOM is not exploded. Not inferred from stock ownership."
        ),
    )
    name: Optional[str] = Field(None, min_length=2, max_length=255)
    # Accepted only UNCHANGED: a different value is 409 (``part_revision_service.assert_revision_unchanged``)
    # -- the revision moves only through ``POST /parts/{id}/revision``, which records a reason and history.
    revision: Optional[str] = Field(None, min_length=1, max_length=20, pattern=r'^[A-Z0-9]+$')
    description: Optional[str] = Field(None, max_length=2000)
    part_type: Optional[PartType] = Field(
        None, description="Type of part (manufactured, purchased, assembly, raw_material)"
    )
    unit_of_measure: Optional[UnitOfMeasure] = None
    standard_cost: Optional[Decimal] = Field(None, ge=0)
    material_cost: Optional[Decimal] = Field(None, ge=0)
    labor_cost: Optional[Decimal] = Field(None, ge=0)
    overhead_cost: Optional[Decimal] = Field(None, ge=0)
    lead_time_days: Optional[int] = Field(None, ge=0, le=365)
    safety_stock: Optional[Decimal] = Field(None, ge=0)
    reorder_point: Optional[Decimal] = Field(None, ge=0)
    reorder_quantity: Optional[Decimal] = Field(None, ge=0)
    is_critical: Optional[bool] = None
    requires_inspection: Optional[bool] = None
    inspection_requirements: Optional[str] = Field(None, max_length=2000)
    # Link (an id) or unlink (explicit null) the customer record; see PartBase.customer_id.
    customer_id: Optional[int] = Field(None, ge=1)
    customer_name: Optional[str] = Field(None, max_length=255)
    customer_part_number: Optional[str] = Field(None, max_length=100)
    drawing_number: Optional[str] = Field(None, max_length=100)
    # The Approved Supplier List scope a purchase of this part falls under (slug or QL 7.4
    # label; normalized to the slug, 422 on anything else). An explicit null clears it.
    # Advisory: it drives the PO scope WARNING only. Deliberately on PartUpdate (and the
    # materials import) and NOT on PartBase/PartCreate -- same posture as backflush_components.
    supply_scope: Optional[str] = Field(None, max_length=60)
    # **``is_active`` and ``status`` are DELIBERATELY ABSENT.** ``POST /parts/{id}/deactivate``
    # and ``/activate`` are the only non-delete writers of those columns (reasoned, audited,
    # Admin/Manager, and refusing a soft-deleted part). ``PUT /parts/{id}`` and
    # ``PUT /materials/{id}`` are blind ``setattr`` loops at the Supervisor tier whose lookups
    # do not filter ``is_deleted``, and ``is_active`` doubles as the soft-delete MASK -- so a
    # field here would let an ordinary form save un-retire a part or clear a delete mask
    # (invariant 3's ``Vendor`` trap). A client that still sends either key has it dropped
    # (this model ignores unknown keys), which leaves the row untouched. Guarded by
    # ``tests/test_part_update_activation_fields.py``.

    @field_validator('revision', mode='before')
    @classmethod
    def uppercase_revision(cls, v: Optional[str]) -> Optional[str]:
        """Ensure revision is uppercase"""
        return v.upper().strip() if v else v

    @field_validator('supply_scope', mode='before')
    @classmethod
    def normalize_supply_scope(cls, v: object) -> Optional[str]:
        try:
            return parse_scope(v)
        except AslValueError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator('customer_supplied')
    @classmethod
    def customer_supplied_not_null(cls, v: Optional[bool]) -> Optional[bool]:
        """An explicit ``null`` is 422, as for ``backflush_components``: the column is NOT NULL."""
        if v is None:
            raise ValueError('customer_supplied must be true or false, not null')
        return v

    @field_validator('backflush_components')
    @classmethod
    def backflush_components_not_null(cls, v: Optional[bool]) -> Optional[bool]:
        """Reject an EXPLICIT ``null`` — 422 rather than a 500 on a NOT NULL column.

        ``None`` is this schema's "field omitted" sentinel and every other optional field
        treats it that way, but ``parts.backflush_components`` is ``nullable=False``. The
        generic ``setattr`` loop in both update handlers writes whatever survives
        ``exclude_unset=True``, so a client sending an explicit ``null`` would drive an
        ``IntegrityError`` on Postgres (and, worse, silently store ``NULL`` on SQLite).

        Pydantic v2 does not run field validators over DEFAULTS, so this fires only when
        the client actually supplied the key — which is exactly the distinction that makes
        the check possible at all.
        """
        if v is None:
            raise ValueError('backflush_components must be true or false, not null')
        return v


class PartResponse(PartBase):
    id: int
    # READ-side relaxation, and it is load-bearing. ``PartBase.part_number`` is the
    # ``PartNumber`` annotated type (3-50 chars, ``^[A-Za-z0-9\-_\.#]+$``), which is
    # NARROWER than the ``String(100)`` column on all three axes -- and rows that the
    # column accepts but the pattern rejects EXIST in production, because ``bom.py``
    # and ``po_upload.py`` construct ``Part(...)`` directly and bypass the schema
    # validator. Sheet and plate stock is the usual shape: ``1/4" PLATE 48 X 96``.
    #
    # Inherited strict, such a row cannot serialize -- and ``_part_to_response``'s
    # ``except Exception: return None`` turns that into the part VANISHING from
    # ``GET /parts/`` and ``GET /materials/`` (both filter the ``None``s out) with no
    # error anywhere. Real stock, invisible in every list and picker.
    #
    # The repo already knew: ``SheetPartCandidate.part_number`` (schemas/work_order.py)
    # is a plain ``str`` for exactly this reason, with a comment saying so. That was a
    # workaround at one call site; this is the fix at the source.
    #
    # CREATES stay strict -- ``PartCreate`` is a bare subclass of ``PartBase``, so it
    # keeps ``PartNumber`` and no NEW part can be minted with an unparseable number.
    # A read contract must describe the data that exists; a write contract decides what
    # may be added. Those are different jobs and this is where they diverge.
    part_number: str = Field(..., max_length=100)
    version: Optional[int] = 0  # Optional for backwards compatibility
    # Read-only here in the sense that ``PartBase`` (and therefore ``PartCreate``) does
    # NOT carry it: a part is always created with the flag off and can only be switched
    # on through the gated update path. Defaulted so ``_part_to_response``'s
    # ``except Exception: return None`` can never make a part VANISH from a list because
    # of it -- a required field with no default would do exactly that.
    backflush_components: bool = False
    # Read-only here (not on PartBase/PartCreate); see PartUpdate.customer_supplied. Defaulted
    # for the same reason as ``backflush_components``.
    customer_supplied: bool = False
    # Read-only here (not on PartBase/PartCreate); see PartUpdate.supply_scope.
    supply_scope: Optional[str] = None
    is_active: bool
    status: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True
        use_enum_values = True
