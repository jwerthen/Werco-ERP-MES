"""Request / response contracts for replacing a laser nest and reading its change record.

See ``app/models/laser_nest_revision.py`` for what a revision row is and
``app/services/laser_nest_revision_service.py`` for the rules.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.laser_nest import MAX_PLANNED_RUNS
from app.schemas.base import UTCModel
from app.schemas.work_order import LaserNestManualResponse

CHANGE_NOTES_MAX_LENGTH = 2000


class LaserNestReplaceValues(BaseModel):
    """The nest fields a replacement changes, sent as the ``values`` JSON form field.

    Every key is optional and an ABSENT key leaves the field unchanged. An explicit ``null``
    or ``""`` clears a nullable field (``cnc_number``, ``material``, ``thickness``,
    ``sheet_size``); ``nest_name`` and ``planned_runs`` cannot be cleared (422). Sheet
    descriptors are canonicalized on write (``laser_nest_text``), as on every nest write.
    """

    model_config = ConfigDict(extra="forbid")

    cnc_number: Optional[str] = Field(None, max_length=100)
    nest_name: Optional[str] = Field(None, max_length=255)
    planned_runs: Optional[int] = Field(None, ge=1, le=MAX_PLANNED_RUNS)
    material: Optional[str] = Field(None, max_length=100)
    thickness: Optional[str] = Field(None, max_length=50)
    sheet_size: Optional[str] = Field(None, max_length=100)

    @model_validator(mode="after")
    def _non_nullable_fields(self) -> "LaserNestReplaceValues":
        if "planned_runs" in self.model_fields_set and self.planned_runs is None:
            raise ValueError("planned_runs cannot be cleared")
        if "nest_name" in self.model_fields_set and not (self.nest_name or "").strip():
            raise ValueError("nest_name cannot be cleared")
        return self

    def provided(self) -> Dict[str, Any]:
        """Only the keys the caller sent (absent = unchanged)."""
        return self.model_dump(exclude_unset=True)


class LaserNestRevisionResponse(UTCModel):
    """One replacement of a nest, as recorded. Append-only; never edited.

    Document ids and file names the caller may not open (the document's access level) are
    null, here and inside ``changed_fields.document`` -- the same rule as every nest payload.
    """

    id: int
    subject_type: str = Field(description="'work_order_nest' or 'template_nest'.")
    laser_nest_id: Optional[int] = None
    work_order_id: Optional[int] = None
    work_order_number: Optional[str] = None
    template_id: Optional[int] = None
    template_nest_key: Optional[int] = None
    nest_label: str
    cnc_number_at_replacement: Optional[str] = Field(
        None, description="The nest's CNC number before the replacement (null when it had none)."
    )
    previous_revision_label: str
    revision_label: str
    reason_code: str
    change_notes: str
    changed_fields: Dict[str, Any] = Field(
        default_factory=dict,
        description='{"field": {"old": x, "new": y}} per changed field, plus "document": '
        '{"old": {id, file_name, revision}, "new": {...}}.',
    )
    old_document_id: Optional[int] = None
    old_document_file_name: Optional[str] = None
    new_document_id: Optional[int] = None
    new_document_file_name: Optional[str] = None
    applied_from_revision_id: Optional[int] = None
    runs_completed_at_replacement: Optional[float] = None
    planned_runs_at_replacement: Optional[int] = None
    operation_status_at_replacement: Optional[str] = None
    runs_started_acknowledged: bool = False
    created_by: Optional[int] = None
    created_by_name: Optional[str] = None
    created_at: datetime


class LaserNestRevisionListResponse(UTCModel):
    revisions: List[LaserNestRevisionResponse] = Field(default_factory=list)
    total: int = 0
    limit: int = 0
    offset: int = 0


class MatchingTemplateNest(BaseModel):
    """A live template whose stored plan carries a nest that looks like the one just replaced."""

    template_id: int
    template_name: str
    nest_key: int = Field(description="The nest's key inside the template (path segment of the template replace).")
    nest_label: str


class LaserNestReplaceResponse(UTCModel):
    nest: LaserNestManualResponse
    revision: LaserNestRevisionResponse
    matching_templates: List[MatchingTemplateNest] = Field(
        default_factory=list,
        description="Live templates whose stored plan has a nest on the replaced PDF's revision history (or, "
        "when the nest had no PDF, the same CNC number). Offer 'also update template X?' with "
        "POST /work-order-templates/{template_id}/nests/{nest_key}/replace and apply_revision_id.",
    )
    tie_review_needed: bool = Field(
        False,
        description="The material, thickness or sheet size changed while the nest's operation has a live material "
        "tie. The tie was NOT changed; review it.",
    )
    warnings: List[str] = Field(default_factory=list)


class TemplateNestResponse(UTCModel):
    """One nest inside a template's stored plan, with its replacement history."""

    nest_key: int = Field(description="PlanLaserNest.source_nest_id: the key the template replace verb addresses.")
    source_operation_id: int
    nest_name: Optional[str] = None
    cnc_number: Optional[str] = None
    cnc_file_name: Optional[str] = None
    planned_runs: Optional[int] = None
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None
    revision: str = "A"
    document_id: Optional[int] = None
    document_file_name: Optional[str] = None
    has_document: bool = False
    revisions: List[LaserNestRevisionResponse] = Field(default_factory=list, description="Newest first.")


class TemplateNestListResponse(UTCModel):
    template_id: int
    template_name: str
    plan_captured_at: Optional[datetime] = Field(
        None, description="The stored plan's last change; echo as expected_plan_captured_at on a replace."
    )
    plan_stored: bool = True
    nests: List[TemplateNestResponse] = Field(default_factory=list)


class TemplateNestReplaceResponse(UTCModel):
    template_id: int
    template_name: str
    plan_captured_at: Optional[datetime] = None
    nest: TemplateNestResponse
    revision: LaserNestRevisionResponse
    tie_review_needed: bool = False
    warnings: List[str] = Field(default_factory=list)
