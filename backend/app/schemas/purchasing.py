from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.validation import Money, MoneySmall
from app.models.purchasing import POStatus
from app.schemas.base import UTCModel
from app.schemas.owned_property import OwnershipFields
from app.schemas.po_flowdown import MAX_PO_QUALITY_CLAUSES, QualityClauseCode
from app.services.supplier_approval_service import AslValueError, parse_bases, parse_scopes, parse_status


def blank_str_to_none(v: object) -> object:
    """Coerce '' / whitespace-only strings to None (mode='before' helper).

    HTML date inputs submit an empty string when left blank; without this an
    Optional[date] field 422s instead of accepting the omitted value.
    """
    if isinstance(v, str) and not v.strip():
        return None
    return v


# Vendor schemas
class VendorBase(UTCModel):
    code: str = Field(..., min_length=2, max_length=20, pattern=r'^[A-Z0-9\-]+$', description="Vendor code (unique)")
    name: str = Field(..., min_length=2, max_length=200, description="Vendor name")
    contact_name: Optional[str] = Field(None, max_length=100)
    email: Optional[str] = Field(None, max_length=255)
    phone: Optional[str] = Field(None, max_length=50)
    address_line1: Optional[str] = Field(None, max_length=200)
    address_line2: Optional[str] = Field(None, max_length=200)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=2, pattern=r'^[A-Z]{2}$', description="2-letter state code")
    postal_code: Optional[str] = Field(None, max_length=20)
    country: str = Field(default="US", max_length=3, pattern=r'^[A-Z]{2,3}$')
    payment_terms: Optional[str] = Field(None, max_length=100)
    lead_time_days: int = Field(default=14, ge=0, le=365, description="Default lead time in days")
    is_approved: bool = False
    is_as9100_certified: bool = False
    is_iso9001_certified: bool = False
    notes: Optional[str] = Field(None, max_length=2000)

    @field_validator('code', mode='before')
    @classmethod
    def uppercase_code(cls, v: str) -> str:
        """Ensure vendor code is uppercase"""
        return v.upper().strip() if isinstance(v, str) else v

    @field_validator('country', mode='before')
    @classmethod
    def normalize_country(cls, v: str) -> str:
        if not isinstance(v, str):
            return v
        value = v.strip().upper()
        if value == "USA":
            return "US"
        return value


class VendorCreate(VendorBase):
    pass


class VendorUpdate(BaseModel):
    version: int = Field(..., ge=0, description="Version for optimistic locking")
    code: Optional[str] = Field(
        None, min_length=2, max_length=20, pattern=r'^[A-Z0-9\-]+$', description="Vendor code (unique)"
    )
    name: Optional[str] = Field(None, min_length=2, max_length=200)
    contact_name: Optional[str] = Field(None, max_length=100)
    email: Optional[str] = Field(None, max_length=255)
    phone: Optional[str] = Field(None, max_length=50)
    address_line1: Optional[str] = Field(None, max_length=200)
    address_line2: Optional[str] = Field(None, max_length=200)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=2, pattern=r'^[A-Z]{2}$')
    postal_code: Optional[str] = Field(None, max_length=20)
    country: Optional[str] = Field(None, max_length=3, pattern=r'^[A-Z]{2,3}$')
    payment_terms: Optional[str] = Field(None, max_length=100)
    lead_time_days: Optional[int] = Field(None, ge=0, le=365)
    is_approved: Optional[bool] = None
    is_as9100_certified: Optional[bool] = None
    is_iso9001_certified: Optional[bool] = None
    is_active: Optional[bool] = None
    # ``is_active_before_delete`` is DELIBERATELY ABSENT here, and must stay absent. It is a
    # sidecar written only by delete_vendor and cleared only by restore_vendor (see
    # Vendor.is_active_before_delete); update_vendor applies this schema through a blind
    # ``setattr`` loop, so listing the field would hand every ADMIN/MANAGER a public verb for
    # seeding the value restore later reads back into ``is_active`` -- i.e. a way to pre-arm a
    # supplier to come back ACTIVE. Today that is inert (update_vendor resolves through
    # ``_live_vendor_or_404``, and a later delete overwrites the sidecar regardless), but
    # "inert because of two unrelated details elsewhere" is not a property to rest an
    # approved-supplier flag on. Same posture as ``Part.backflush_components`` being absent
    # from PartBase/PartCreate.
    notes: Optional[str] = Field(None, max_length=2000)

    @field_validator('code', mode='before')
    @classmethod
    def uppercase_code(cls, v: Optional[str]) -> Optional[str]:
        """Ensure vendor code is uppercase (mirrors VendorBase; None passes through)"""
        return v.upper().strip() if isinstance(v, str) else v


class VendorResponse(VendorBase):
    id: int
    version: Optional[int] = 0
    is_active: bool
    approval_date: Optional[date] = None
    quality_rating: Optional[float] = None
    created_at: datetime
    updated_at: Optional[datetime] = None

    # Soft-delete provenance -- the vendor twin of POListResponse's block, same three
    # fields and the same tri-state contract: populated ONLY by the ``deleted_only=true``
    # view of GET /purchasing/vendors (the restore view), None on every other path. The
    # default list filters ``is_deleted == False`` and so never *asserts* deletion state,
    # and a tri-state ``is_deleted`` lets one shared row renderer tell "this came from the
    # restore view" from "this is a live vendor" without threading the query param through
    # the UI. ``deleted_by_name`` is resolved from ``users`` (SoftDeleteMixin.deleted_by is
    # a bare Integer column with no FK relationship to load) and stays None when that user
    # row no longer exists.
    #
    # NOTE (do not "simplify"): unlike POListResponse -- whose rows are hand-built, so its
    # fields simply default -- ``is_deleted`` and ``deleted_at`` are REAL COLUMNS on Vendor
    # and this model sets ``from_attributes``. Validating a Vendor ORM object therefore
    # populates both on EVERY path, which would ship ``is_deleted: false`` on the default
    # list where the PO list ships ``null`` and collapse the tri-state to a boolean. That is
    # why list_vendors assigns all three explicitly after model_validate instead of letting
    # them fall through.
    #
    # Datetime note: VendorBase extends UTCModel (checked, not assumed), so ``deleted_at``
    # serializes as UTC ISO-8601 with a trailing Z like every other datetime here, and
    # utils/centralTime.ts parses it correctly. A bare BaseModel would have served it naive,
    # and a naive string is exactly what that helper mis-parses.
    is_deleted: Optional[bool] = None
    deleted_at: Optional[datetime] = None
    deleted_by_name: Optional[str] = None

    # The FOURTH provenance field, and the only one that is not a fact about the delete:
    # it is what ``POST /vendors/{id}/restore`` WILL put ``is_active`` back to, disclosed
    # BEFORE the click. Same tri-state discipline as the three above -- populated only on
    # the ``deleted_only=true`` view, None everywhere else -- but its values mean something
    # different, so do not read it as a fourth "was it deleted" flag:
    #
    #   True  -> restore brings the vendor back ACTIVE (it was active when deleted)
    #   False -> restore brings it back INACTIVE (the shop had switched it off)
    #   None  -> ON THE DELETED VIEW: deleted before migration 082, so the prior state was
    #            never recorded -- and restore resolves that unknown as INACTIVE too
    #            (``COALESCE(is_active_before_delete, False)``). It is "unknown, therefore
    #            off", NOT "no answer". Elsewhere None means the field does not apply.
    #
    # Why it is on the wire at all, when the column itself is a private sidecar nothing but
    # delete_vendor/restore_vendor touches: an approved-supplier list is an AS9100D-
    # controlled artifact, and restore deliberately does NOT reactivate. Without this field
    # a caller cannot tell, BEFORE acting, which rows come back selectable and which come
    # back switched off -- the row's own ``is_active`` cannot answer it, because the delete
    # forces it False on EVERY deleted row. A post-hoc toast is not a substitute: by then
    # the operator has already acted.
    #
    # Disclosure-wise it widens nothing: it is a derived view of a flag the same reader
    # could read off the live row a moment before the delete, on a list they are already
    # authorized for. READ-ONLY -- the field is absent from VendorCreate/VendorUpdate (see
    # the note on VendorUpdate) and no request can seed it.
    is_active_before_delete: Optional[bool] = None

    # Approved Supplier List (AS9100D 8.4, form QL 7.4). READ-ONLY on this schema: written only
    # by ``PUT /purchasing/vendors/{id}/approval`` and the ASL import, never by VendorCreate /
    # VendorUpdate. ``approval_status`` NULL = not on the ASL. Slugs, not labels -- see
    # app/services/supplier_approval_service.py for the vocabularies and their labels.
    approval_status: Optional[str] = None
    approved_scopes: Optional[List[str]] = None
    approval_bases: Optional[List[str]] = None
    reevaluation_due: Optional[date] = None
    last_performance_evaluation: Optional[date] = None
    approval_notes: Optional[str] = None

    class Config:
        from_attributes = True


class VendorReevaluationDueResponse(VendorResponse):
    """A vendor on the overdue re-evaluation list. ``days_overdue`` is negative for a
    re-evaluation that falls due inside the requested window but is not yet past."""

    days_overdue: int


class VendorApprovalUpdate(BaseModel):
    """``PUT /purchasing/vendors/{id}/approval`` -- a person's supplier-approval decision.

    ``approval_status`` must be sent (null = remove from the ASL). Every other field is
    applied only when SENT: an omitted field is left as it is, an explicit null clears it.
    Labels or slugs are accepted for status / scopes / bases (422 on anything else).
    ``reason`` is required and recorded on the audit row; ``expected_updated_at`` is the
    vendor's ``updated_at`` as read (409 when the vendor changed since).
    """

    model_config = ConfigDict(extra="forbid")

    approval_status: Optional[str] = Field(
        ..., description="approved, conditional, disqualified, approved_customer_directed, or null = not on the ASL"
    )
    approved_scopes: Optional[List[str]] = Field(None, max_length=19)
    approval_bases: Optional[List[str]] = Field(None, max_length=7)
    approval_date: Optional[date] = None
    reevaluation_due: Optional[date] = None
    last_performance_evaluation: Optional[date] = None
    approval_notes: Optional[str] = Field(None, max_length=4000)
    reason: str = Field(..., min_length=1, max_length=2000)
    expected_updated_at: Optional[datetime] = Field(...)

    @field_validator('approval_status', mode='before')
    @classmethod
    def normalize_status(cls, value: object) -> Optional[str]:
        try:
            return parse_status(value)
        except AslValueError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator('approved_scopes', mode='before')
    @classmethod
    def normalize_scopes(cls, value: object) -> Optional[List[str]]:
        if value is None:
            return None
        try:
            return parse_scopes(value)
        except AslValueError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator('approval_bases', mode='before')
    @classmethod
    def normalize_bases(cls, value: object) -> Optional[List[str]]:
        if value is None:
            return None
        try:
            return parse_bases(value)
        except AslValueError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator('approval_date', 'reevaluation_due', 'last_performance_evaluation', mode='before')
    @classmethod
    def empty_dates_to_none(cls, value: object) -> object:
        return blank_str_to_none(value)

    @field_validator('approval_notes', mode='before')
    @classmethod
    def blank_notes_to_none(cls, value: object) -> object:
        return blank_str_to_none(value)

    @field_validator('reason')
    @classmethod
    def reason_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError('reason is required')
        return value


class SupplierApprovalWarning(UTCModel):
    """One advisory Approved Supplier List warning for a purchase (never a refusal)."""

    code: str
    message: str
    part_id: Optional[int] = None
    part_number: Optional[str] = None


class SupplierApprovalCheckRequest(BaseModel):
    vendor_id: int = Field(..., gt=0)
    part_ids: List[int] = Field(default_factory=list, max_length=500)


class SupplierApprovalCheckResponse(UTCModel):
    vendor_id: int
    vendor_name: str
    approval_status: Optional[str] = None
    is_approved: bool = False
    reevaluation_due: Optional[date] = None
    # True when a purchase order to this vendor would be REFUSED (Disqualified); ``refusal``
    # carries the exact 409 text the create doors answer with.
    refused: bool = False
    refusal: Optional[str] = None
    warnings: List[SupplierApprovalWarning] = Field(default_factory=list)


class AslImportDocument(UTCModel):
    form_number: Optional[str] = None
    revision: Optional[str] = None
    rev_date: Optional[str] = None


class AslImportSummary(UTCModel):
    total_rows: int
    matched_rows: int
    update_count: int
    unchanged_count: int
    error_count: int
    warning_count: int
    not_on_asl_count: int


class AslImportRow(UTCModel):
    row: int
    supplier_name: str
    vendor_id: Optional[int] = None
    vendor_code: Optional[str] = None
    vendor_name: Optional[str] = None
    match_by: Optional[str] = None
    # update | unchanged | error
    outcome: str
    # field -> {"old": ..., "new": ...}; dates as ISO text
    changes: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    warnings: List[str] = Field(default_factory=list)
    error: Optional[str] = None


class AslImportResponse(UTCModel):
    filename: Optional[str] = None
    source_hash: str
    # Digest of what the commit would write, read against the vendors as they are now; the
    # commit must echo the preview's (409 when a vendor changed in between).
    plan_hash: str
    document: AslImportDocument
    committed: bool
    summary: AslImportSummary
    rows: List[AslImportRow]


# PO Line schemas
class POLineBase(UTCModel):
    part_id: int = Field(..., gt=0)
    quantity_ordered: MoneySmall = Field(..., gt=Decimal("0"), description="Quantity to order")
    unit_price: Money = Field(..., ge=Decimal("0"), description="Unit price")
    required_date: Optional[date] = None
    notes: Optional[str] = Field(None, max_length=500)

    @field_validator('required_date', mode='before')
    @classmethod
    def empty_dates_to_none(cls, v: object) -> object:
        """HTML forms submit '' for a blank date input — treat it as omitted."""
        return blank_str_to_none(v)


class POLineCreate(POLineBase):
    pass


class PartSummary(BaseModel):
    id: int
    part_number: str
    name: str

    class Config:
        from_attributes = True


class POLineResponse(POLineBase):
    id: int
    purchase_order_id: int
    line_number: int
    quantity_received: MoneySmall
    line_total: Money
    is_closed: bool
    part: Optional[PartSummary] = None
    created_at: datetime

    class Config:
        from_attributes = True


# PO schemas
class POBase(UTCModel):
    vendor_id: int = Field(..., gt=0)
    required_date: Optional[date] = None
    expected_date: Optional[date] = None
    ship_to: Optional[str] = Field(None, max_length=255)
    shipping_method: Optional[str] = Field(None, max_length=100)
    notes: Optional[str] = Field(None, max_length=2000)

    @field_validator('required_date', 'expected_date', mode='before')
    @classmethod
    def empty_dates_to_none(cls, v: object) -> object:
        """HTML forms submit '' for a blank date input — treat it as omitted."""
        return blank_str_to_none(v)

    # No ordering rule between the two dates. ``required_date`` is when the shop needs the
    # material and ``expected_date`` is when the supplier says it will arrive; either can come
    # first. A rule "expected must be after required" (removed 2026-12-15) refused the normal
    # case -- material arriving before it is needed -- and let only a late PO through. Lateness
    # is something to see, not to refuse: a supplier's late promise is a fact the PO must record.


# Supplier quality flow-down clause selection (AS9100D 8.4.3). Omitted / null = the catalog's
# active default-selected clauses; a list (empty included) is the buyer's choice. Every code must
# name an ACTIVE clause of the company (422); duplicates are dropped, first-seen order kept.
_QUALITY_CLAUSE_CODES_DESCRIPTION = (
    "Supplier quality clause codes to flow down on this PO (from GET /purchasing/quality-clauses). "
    "Null = the catalog's default-selected clauses; [] = none. Editable only while the PO is a draft."
)


class POCreate(POBase):
    lines: List[POLineCreate] = Field(default_factory=list)
    quality_clause_codes: Optional[List[QualityClauseCode]] = Field(
        None, max_length=MAX_PO_QUALITY_CLAUSES, description=_QUALITY_CLAUSE_CODES_DESCRIPTION
    )


class PODraftLineUpdate(POLineBase):
    id: Optional[int] = Field(None, gt=0)


class POUpdate(BaseModel):
    expected_updated_at: Optional[datetime] = None
    lines: Optional[List[PODraftLineUpdate]] = Field(None, min_length=1)
    version: int = Field(..., ge=0, description="Version for optimistic locking")
    required_date: Optional[date] = None
    expected_date: Optional[date] = None
    ship_to: Optional[str] = Field(None, max_length=255)
    shipping_method: Optional[str] = Field(None, max_length=100)
    notes: Optional[str] = Field(None, max_length=2000)
    # Typed as the enum so an unknown value is a 422 at the boundary (it used to reach
    # ``POStatus(value)`` in the handler and surface as a 500). Membership is not permission:
    # which transitions ``PUT`` may perform is decided by
    # ``purchasing.assert_po_status_edit_allowed`` -- SENT only through the send verb,
    # PARTIAL/RECEIVED only through receiving, and nothing out of CLOSED/CANCELLED.
    status: Optional[POStatus] = None
    # Changing it on a PO that is no longer a draft is a 409 (its flow-down froze when it left
    # DRAFT); sending the stored value back unchanged is always accepted.
    quality_clause_codes: Optional[List[QualityClauseCode]] = Field(
        None, max_length=MAX_PO_QUALITY_CLAUSES, description=_QUALITY_CLAUSE_CODES_DESCRIPTION
    )

    @field_validator('required_date', 'expected_date', mode='before')
    @classmethod
    def empty_dates_to_none(cls, v: object) -> object:
        """HTML forms submit '' for a blank date input — treat it as omitted (parity with POBase)."""
        return blank_str_to_none(v)

    @field_validator('status')
    @classmethod
    def status_not_null(cls, v: Optional[POStatus]) -> POStatus:
        """An EXPLICIT ``null`` status is a 422, not a 500 on the NOT NULL-by-intent column.

        ``None`` is this schema's "omitted" sentinel; field validators do not run on defaults,
        so this fires only when the client actually sent ``"status": null``.
        """
        if v is None:
            raise ValueError("status must be a purchase order status, not null")
        return v


class VendorSummary(BaseModel):
    id: int
    code: str
    name: str

    class Config:
        from_attributes = True


class SupplierConfirmationUpdate(BaseModel):
    expected_updated_at: Optional[datetime] = Field(...)
    acknowledged: bool
    supplier_confirmed_date: Optional[date] = None
    supplier_confirmation_reference: Optional[str] = Field(None, max_length=100)
    supplier_confirmation_note: str = Field(..., min_length=1, max_length=2000)
    follow_up_owner_id: Optional[int] = Field(None, gt=0)
    follow_up_due_date: Optional[date] = None

    @field_validator('supplier_confirmed_date', 'follow_up_due_date', mode='before')
    @classmethod
    def empty_dates(cls, value):
        return blank_str_to_none(value)

    @model_validator(mode='after')
    def valid_confirmation(self):
        self.supplier_confirmation_note = self.supplier_confirmation_note.strip()
        if not self.supplier_confirmation_note:
            raise ValueError('Record the supplier response or follow-up reason')
        if not self.acknowledged and self.supplier_confirmed_date:
            raise ValueError('A confirmed date requires supplier acknowledgment')
        return self


class POResponse(UTCModel):
    # Deliberately NOT a ``POBase`` subclass: ``POBase`` carries the CREATE rules (``notes`` <=
    # 2000 chars, ``vendor_id`` > 0, ...), and a response must serialize whatever is stored.
    # Inheriting them once turned a stored row into a 500 on every read: a since-removed
    # "expected after required" date rule refused PO 86's stored dates, and the receiving
    # notification's ``?po=`` deep link was how it surfaced. Validate on the way in, never on
    # the way out.
    vendor_id: int
    required_date: Optional[date] = None
    expected_date: Optional[date] = None
    ship_to: Optional[str] = None
    shipping_method: Optional[str] = None
    notes: Optional[str] = None
    supplier_confirmed_date: Optional[date] = None
    supplier_acknowledged_at: Optional[datetime] = None
    supplier_acknowledged_by: Optional[int] = None
    supplier_confirmation_reference: Optional[str] = None
    supplier_confirmation_note: Optional[str] = None
    follow_up_owner_id: Optional[int] = None
    follow_up_due_date: Optional[date] = None
    id: int
    version: Optional[int] = 0
    po_number: str
    status: str
    order_date: Optional[date] = None
    subtotal: Money
    tax: Money
    shipping: Money
    total: Money
    vendor: Optional[VendorSummary] = None
    lines: List[POLineResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: Optional[datetime] = None
    # Advisory Approved Supplier List warnings for this vendor and these lines, computed when
    # the response is built (never stored). Empty on a path that does not compute them.
    supplier_approval_warnings: List[SupplierApprovalWarning] = Field(default_factory=list)
    # The stored clause selection, raw: null = the catalog's default-selected clauses.
    quality_clause_codes: Optional[List[str]] = None
    # True once the PO is no longer a draft: its flow-down block is frozen and the selection
    # can no longer change. Derived from ``status``; never accepted from a request.
    flowdown_frozen: bool = False
    # The block frozen when the PO left DRAFT, exactly as stored -- what the supplier was sent,
    # which can differ from ``quality_clause_codes`` (a retired clause is dropped at the freeze; a
    # disabled profile freezes ``{"enabled": false}``). Null on a draft (which prints live, so a
    # snapshot left by an earlier issue is stale) and on a PO issued before migration 128.
    flowdown_snapshot: Optional[Dict[str, Any]] = None

    class Config:
        from_attributes = True
        use_enum_values = True

    @model_validator(mode='after')
    def derive_flowdown_frozen(self) -> 'POResponse':
        status = getattr(self.status, 'value', self.status)
        self.flowdown_frozen = status is not None and status != POStatus.DRAFT.value
        if not self.flowdown_frozen:
            self.flowdown_snapshot = None
        return self


class POListResponse(UTCModel):
    id: int
    po_number: str
    vendor_id: int
    vendor_name: Optional[str] = None
    status: str
    order_date: Optional[date] = None
    required_date: Optional[date] = None
    total: Money
    line_count: int
    created_at: datetime
    updated_at: Optional[datetime] = None

    # Soft-delete provenance -- populated ONLY by the ``deleted_only=true`` view of
    # GET /purchasing/purchase-orders (the restore view). All three stay None on every
    # other path, deliberately: the default list filters ``is_deleted == False`` and so
    # never *asserts* deletion state, and a tri-state ``is_deleted`` lets one shared row
    # renderer tell "this came from the restore view" from "this is a live PO" without
    # threading the query param through the UI. ``deleted_by_name`` is resolved from
    # ``users`` (SoftDeleteMixin.deleted_by is a bare Integer column with no FK
    # relationship to load) and stays None when that user row no longer exists.
    is_deleted: Optional[bool] = None
    deleted_at: Optional[datetime] = None
    deleted_by_name: Optional[str] = None

    class Config:
        from_attributes = True
        use_enum_values = True


# Receipt schemas
class ReceiptLineFields(BaseModel):
    # The receipt line's fields WITHOUT ownership. ``ReceiptCreate`` adds ownership; Hank's
    # ``receive_delivery`` line (``app.schemas.hank_operations.HankReceiptLine``) extends
    # this class instead, so the AI-proposed receipt stays company stock and the copilot's
    # versioned tool schema is unchanged. No docstring on purpose: a subclass's JSON schema
    # must stay byte-identical to what it was before migration 129.

    certificate_document_id: Optional[int] = Field(None, gt=0)
    po_line_id: int = Field(..., gt=0)
    quantity_received: MoneySmall = Field(..., gt=Decimal("0"))
    lot_number: Optional[str] = Field(
        None,
        max_length=50,
        description="Optional; auto-assigned from the receipt number when blank (AS9100D traceability preserved)",
    )
    serial_numbers: Optional[str] = Field(None, max_length=500)
    heat_number: Optional[str] = Field(None, max_length=50)
    cert_number: Optional[str] = Field(None, max_length=50)
    coc_attached: bool = False
    location_id: Optional[int] = Field(None, gt=0)
    # Owner-requested receiving default: an omitted flag means "no inspection
    # required" (dock-to-stock). The part master's Part.requires_inspection is
    # NOT applied automatically — it is surfaced on the /receiving/open-pos and
    # /receiving/po/{id} line payloads as an advisory hint in the receiving UI.
    requires_inspection: bool = Field(
        False,
        description=(
            "Defaults to false when omitted: the receipt is dock-to-stock (auto-accepted into "
            "inventory). Pass true to hold the lot in the inspection queue. The part master's "
            "requires_inspection flag is an advisory hint in the receiving UI, not an automatic "
            "server-side default."
        ),
    )
    packing_slip_number: Optional[str] = Field(None, max_length=50)
    carrier: Optional[str] = Field(None, max_length=100)
    tracking_number: Optional[str] = Field(None, max_length=100)
    notes: Optional[str] = Field(None, max_length=2000)
    over_receive_approved: bool = False


class ReceiptCreate(ReceiptLineFields, OwnershipFields):
    """One PO-line receipt. ``ownership`` / ``owner_customer_id`` / ``owner_vendor_id``
    default to company stock (AS9100D 8.5.3; see ``OwnershipFields``). The owner is recorded
    on the receipt, so material held for inspection reaches stock under the same owner when
    it is accepted or its hold is cleared.
    """


class DeliveryReceiptCreate(BaseModel):
    idempotency_key: str = Field(..., min_length=8, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")
    purchase_order_id: int = Field(..., gt=0)
    lines: List[ReceiptCreate] = Field(..., min_length=1, max_length=50)


class ReceiptCorrection(BaseModel):
    """Correct a mis-keyed received quantity (and optional traceability fields).

    Only valid for a receipt that is still PENDING_INSPECTION or was dock-to-stock
    accepted (never inspected) — the endpoint enforces the state model and refuses
    anything ambiguous. ``quantity_received`` is the NEW total received quantity for
    the receipt (not a delta); the endpoint reconciles the PO line, PO status, and
    (dock-to-stock only) inventory to match. ``reason`` is mandatory and recorded on
    the tamper-evident audit trail.
    """

    quantity_received: MoneySmall = Field(..., gt=Decimal("0"), description="Corrected total received quantity")
    # lot_number is only editable BEFORE stock is placed (PENDING_INSPECTION). For a
    # dock-to-stock receipt the endpoint refuses a lot change (void and re-receive).
    lot_number: Optional[str] = Field(None, max_length=50)
    heat_number: Optional[str] = Field(None, max_length=50)
    cert_number: Optional[str] = Field(None, max_length=50)
    serial_numbers: Optional[str] = Field(None, max_length=500)
    notes: Optional[str] = Field(None, max_length=2000)
    reason: str = Field(..., min_length=1, max_length=500, description="Why the receipt is being corrected (required)")

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("reason must not be blank")
        return v.strip()


class ReceiptVoidRequest(BaseModel):
    """Void (soft-delete) a receipt, unwinding everything it propagated.

    Terminal: a voided receipt is not restorable — to redo, re-receive. ``reason`` is
    mandatory and recorded on the tamper-evident audit trail.
    """

    reason: str = Field(..., min_length=1, max_length=500, description="Why the receipt is being voided (required)")

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("reason must not be blank")
        return v.strip()


class ReceiptClearInspectionRequest(BaseModel):
    """Waive an inspection hold that was placed by mistake ("the box was checked in error").

    Non-destructive counterpart to void: the receipt, its lot/heat/cert and its
    already-counted PO quantities are all kept exactly as keyed. The receipt is
    simply re-classified as dock-to-stock -- accepted, ``inspection_status =
    not_required``, material posted into inventory, and off the inspection queue.
    Nothing is destroyed and nothing has to be re-keyed, which is what makes this
    the right verb for a mis-clicked "requires inspection" checkbox (void, the only
    previous way out of the queue, un-receives the material entirely).

    Only valid for a receipt still sitting at PENDING_INSPECTION. ``reason`` is
    mandatory and recorded on the tamper-evident audit trail -- waiving an AS9100D
    inspection hold must always carry a stated justification.
    """

    reason: str = Field(
        ..., min_length=1, max_length=500, description="Why the inspection hold is being cleared (required)"
    )

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("reason must not be blank")
        return v.strip()


class ReceiptInspection(BaseModel):
    quantity_accepted: MoneySmall = Field(..., ge=Decimal("0"))
    quantity_rejected: MoneySmall = Field(default=Decimal("0"), ge=Decimal("0"))
    inspection_method: str = Field(..., description="visual, dimensional, functional, documentation_review, etc.")
    defect_type: Optional[str] = Field(None, max_length=100, description="Required if quantity_rejected > 0")
    inspection_notes: Optional[str] = Field(None, max_length=2000, description="Required if quantity_rejected > 0")


class LocationSummary(BaseModel):
    id: int
    code: str
    name: Optional[str] = None

    class Config:
        from_attributes = True


class UserSummary(BaseModel):
    id: int
    full_name: str
    employee_id: Optional[str] = None

    class Config:
        from_attributes = True


class ReceiptResponse(UTCModel):
    certificate_document_id: Optional[int] = None
    delivery_batch_id: Optional[int] = None
    id: int
    receipt_number: str
    po_line_id: int
    quantity_received: MoneySmall
    quantity_accepted: MoneySmall
    quantity_rejected: MoneySmall
    lot_number: str
    serial_numbers: Optional[str] = None
    heat_number: Optional[str] = None
    cert_number: Optional[str] = None
    coc_attached: bool = False
    location: Optional[LocationSummary] = None
    status: str
    inspection_status: str
    requires_inspection: bool
    inspection_method: Optional[str] = None
    defect_type: Optional[str] = None
    inspected_at: Optional[datetime] = None
    inspection_notes: Optional[str] = None
    packing_slip_number: Optional[str] = None
    carrier: Optional[str] = None
    tracking_number: Optional[str] = None
    over_receive_approved: bool = False
    received_at: datetime
    received_by: Optional[int] = None
    inspected_by: Optional[int] = None
    notes: Optional[str] = None
    # Who owns the received material (AS9100D 8.5.3, migration 129): company / customer /
    # supplier, and the owning customer or vendor. Defaults keep a pre-129 row reading as company.
    ownership: str = "company"
    owner_customer_id: Optional[int] = None
    owner_vendor_id: Optional[int] = None

    class Config:
        from_attributes = True
        use_enum_values = True


class InspectionQueueItem(UTCModel):
    receipt_id: int
    receipt_number: str
    # PO / part context is Optional so one orphaned receipt row (missing PO line,
    # part, or purchase order) degrades to None fields instead of 500ing the
    # whole inspection queue.
    po_number: Optional[str] = None
    po_id: Optional[int] = None
    vendor_name: Optional[str] = None
    part_id: Optional[int] = None
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    quantity_received: MoneySmall
    lot_number: str
    cert_number: Optional[str] = None
    coc_attached: bool = False
    received_at: Optional[datetime] = None
    received_by_name: Optional[str] = None
    location_code: Optional[str] = None
    days_pending: int = 0


class InspectionResultResponse(BaseModel):
    receipt: ReceiptResponse
    inventory_created: bool = False
    inventory_item_id: Optional[int] = None
    ncr_created: bool = False
    ncr_number: Optional[str] = None
    ncr_id: Optional[int] = None


class DeliveryReceiptResponse(BaseModel):
    batch_id: int
    idempotency_key: str
    receipts: List[ReceiptResponse]


class ReceivingCertificateResponse(BaseModel):
    id: int
    file_name: str
    document_number: str
