"""Replacing a laser nest, with a record of what changed (migration 138).

THE FEATURE IN ONE PARAGRAPH
----------------------------
The shop sometimes adjusts a laser nest -- on a work order, or inside a work order
template's stored plan. Replacing one uploads the new nest PDF as the NEXT REVISION of the
old PDF's document chain (or a fresh Rev A drawing when the nest had none), applies the
changed fields, advances the nest's revision label (A -> B -> ...), and appends an immutable
``laser_nest_revisions`` row recording the reason (a category plus a required note), every
changed field (old and new) and the old and new PDF. A REQUIRED audit row is written in the
same transaction; if it cannot be, nothing is saved (503).

OWNER DECISIONS (2026-12-08), AND WHERE EACH IS ENFORCED
-------------------------------------------------------
1. A nest that is partly cut (runs recorded, its operation IN_PROGRESS, or any recorded work
   -- ``operation_has_recorded_work``) is replaced only with ``acknowledge_runs_started``
   (409 naming the runs done otherwise), and the runs done / planned / operation status at
   that moment are recorded on the row. A nest whose operation is COMPLETE is refused 409 (it
   is the record of what was cut), and so is a nest on a finished laser work order.
   -> :func:`replace_work_order_nest`, before any write.
2. The old PDF's ``Document`` is left untouched. Duplicates and templates share nest
   drawings BY REFERENCE, so the old revision must stay exactly as it is for every other job
   still pointing at it. The new PDF is a NEW row, chained onto the HEAD of the old one's
   revision chain -- which may already have moved on, because another job on the same PDF
   was replaced first.
3. Templates get both a direct replace verb and a push from a work-order replacement
   ("also update template X?"): :func:`matching_templates_for` finds the candidates and
   :func:`replace_template_nest` with ``apply_revision_id`` applies one.
4. Reason = ``reason_code`` (``NestRevisionReason``) + required ``change_notes``.

A replacement is a person's judgment: every API token is refused 403
(``credentials.API_TOKEN_NEST_REPLACE``) in the router, before anything is read, and both
replace verbs are excluded from the MCP catalog.

The document half goes through ``document_revision_service`` -- the same code the
``POST /documents/upload`` route runs -- so the chain lock, the label rules and "a revision
is never easier to open than its chain" are one implementation. Nothing here commits.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.time_utils import ensure_utc
from app.db.tenant_filter import tenant_query
from app.models.document import Document, DocumentAccessLevel, DocumentType
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import NestPartRecordEvent
from app.models.laser_nest_revision import LaserNestRevision, NestRevisionReason, NestRevisionSubject
from app.models.user import User
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation
from app.models.work_order_material import AllocationStatus, WorkOrderMaterialAllocation
from app.models.work_order_template import WorkOrderTemplate
from app.schemas.laser_nest_revision import CHANGE_NOTES_MAX_LENGTH, LaserNestReplaceValues
from app.schemas.work_order_plan_snapshot import (
    PlanLaserNest,
    PlanLaserNestPart,
    PlanOperation,
    WorkOrderPlanSnapshot,
)
from app.services import work_order_template_service as templates
from app.services.audit_service import AuditService
from app.services.document_access import (
    access_level_rank,
    can_view_document,
    higher_access_level,
    revision_chain_ids,
)
from app.services.document_access_service import links_are_export_controlled, lock_revision_chain
from app.services.document_revision_service import REVISION_LABEL_MAX_LENGTH as DOCUMENT_REVISION_LABEL_MAX_LENGTH
from app.services.document_revision_service import (
    PreparedDocumentUpload,
    create_document_row,
    prepare_document_upload,
    record_document_publication,
    revision_chain_head,
    revision_labels_in_history,
    store_document_bytes,
)
from app.services.laser_nest_parts_matcher import resolve_unit as resolve_nest_unit
from app.services.laser_nest_parts_service import clear_nest_parts, plan_nest_parts, write_nest_parts
from app.services.laser_nest_parts_table import NestReportParse, read_nest_report
from app.services.laser_nest_service import (
    assert_planned_runs_change_allowed,
    regenerated_operation_description,
    sync_laser_nest_to_operation,
)
from app.services.laser_nest_text import normalize_material, normalize_sheet_size, normalize_thickness
from app.services.operation_action_gates import operation_has_recorded_work
from app.services.revision_labels import next_revision_label as shared_next_revision_label
from app.services.work_order_state_service import QTY_EPSILON, TERMINAL_WO_STATUSES

NEST_REVISION_LABEL_MAX_LENGTH = 10
# The nest fields a replacement can change, in the order they are reported.
NEST_FIELDS: Tuple[str, ...] = ("cnc_number", "nest_name", "planned_runs", "material", "thickness", "sheet_size")
DESCRIPTOR_FIELDS: Tuple[str, ...] = ("material", "thickness", "sheet_size")
OPERATION_NAME_PREFIX = "Laser Cut - "

REQUIRED_AUDIT_DETAIL = "The audit record for this nest replacement could not be saved; nothing was changed. Retry."
NEST_NOT_FOUND_DETAIL = "Laser nest not found"
TEMPLATE_NEST_NOT_FOUND_DETAIL = "Nest not found in this template"
REVISION_NOT_FOUND_DETAIL = "Laser nest revision not found"
PDF_NOT_AVAILABLE_DETAIL = (
    "This nest's current PDF is above your document access level, so you cannot replace it. Ask someone who can "
    "open it to make the replacement."
)
APPLIED_PDF_NOT_AVAILABLE_DETAIL = (
    "The PDF of that work-order nest replacement is above your document access level, so you cannot apply it."
)
APPLIED_PDF_LESS_PROTECTED_DETAIL = (
    "The new PDF of that work-order nest replacement is open to more people than this template nest's "
    "PDF allows (its current PDF's access level, or export control on the template's job). Applying it "
    "would loosen who can open the nest program, so it was not applied. Replace this template nest "
    "with an upload instead: an uploaded PDF keeps the protection."
)
TEMPLATE_FILE_OR_REVISION_DETAIL = (
    "Upload the new nest PDF, or apply a work-order nest replacement with apply_revision_id (one of the two)."
)
TEMPLATE_NO_PLAN_DETAIL = (
    "This template has no stored plan to change (its source work order cannot be read). Refresh it from a "
    "current work order first."
)
# Stable substrings the SPA matches 409 texts on (``frontend/src/utils/nestRevision.ts``). The full
# messages may be reworded; these may not. Only ``runs_started_message`` asks for the
# acknowledgment. Of every text in this module and the template service, only
# ``stale_template_message`` contains the stale-plan marker (``test_laser_nest_replacement`` holds
# both); the refresh route's own stale 409 in ``work_order_templates.py`` carries it too, on purpose,
# because the SPA offers the same reload for it.
RUNS_STARTED_MARKER = "acknowledge_runs_started"
STALE_TEMPLATE_MARKER = "was changed by someone else since you loaded it"

TEMPLATE_NOTHING_TO_CHANGE_DETAIL = (
    "This template nest already matches that revision: the PDF and every nest field are the same, so there is "
    "nothing to change."
)
TEMPLATE_PLAN_UNREADABLE_DETAIL = (
    "This template's stored plan cannot be read by this version of the system. Refresh it from a current work "
    "order first."
)

# --------------------------------------------------------------------------- #
# Revision labels
# --------------------------------------------------------------------------- #


def next_revision_label(label: Optional[str], *, max_length: int = NEST_REVISION_LABEL_MAX_LENGTH) -> str:
    """The label after ``label`` -- :func:`app.services.revision_labels.next_revision_label`.

    Kept here, with the nest column's 10-character default, so every existing caller and test is
    unchanged; the rule itself lives in ``revision_labels`` (shared with the bulk BOM attach).
    """
    return shared_next_revision_label(label, max_length=max_length)


def _next_label_or_409(label: Optional[str], *, max_length: int = NEST_REVISION_LABEL_MAX_LENGTH) -> str:
    try:
        return next_revision_label(label, max_length=max_length)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=f"{exc}. Correct the revision label first.") from exc


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #


@dataclass
class UploadedPdf:
    """The replacement PDF, already size-checked and read by the router."""

    content: bytes
    file_name: str
    mime_type: Optional[str] = "application/pdf"


@dataclass
class DocumentStorage:
    """The document upload route's storage seam, handed in by the router.

    ``stored_refs`` collects every blob reference written, so the router can remove them
    when the transaction does not commit (a refused publication keeps no bytes).
    """

    backend: Any
    local_dir: str
    stored_refs: List[str] = field(default_factory=list)


def validated_reason(reason_code: Optional[str], change_notes: Optional[str]) -> Tuple[str, str]:
    """``(reason_code, change_notes)`` checked: a known category (422) and a non-blank note <= 2000 (422)."""
    code = (reason_code or "").strip()
    allowed = [reason.value for reason in NestRevisionReason]
    if code not in allowed:
        raise HTTPException(status_code=422, detail=f"reason_code must be one of {', '.join(allowed)}")
    notes = (change_notes or "").strip()
    if not notes:
        raise HTTPException(status_code=422, detail="Describe what changed in this nest (change_notes)")
    if len(notes) > CHANGE_NOTES_MAX_LENGTH:
        raise HTTPException(
            status_code=422, detail=f"change_notes must be {CHANGE_NOTES_MAX_LENGTH} characters or fewer"
        )
    return code, notes


def _apply_values(old: Dict[str, Any], provided: Dict[str, Any]) -> Dict[str, Any]:
    """``old`` with the caller's ``provided`` keys applied, normalized the way every nest write is."""
    new = dict(old)
    if "cnc_number" in provided:
        new["cnc_number"] = (provided["cnc_number"] or "").strip() or None
    if "nest_name" in provided and (provided["nest_name"] or "").strip():
        new["nest_name"] = provided["nest_name"].strip()
    if "planned_runs" in provided and provided["planned_runs"] is not None:
        new["planned_runs"] = int(provided["planned_runs"])
    # Canonicalized on the way in, exactly as on the import paths and PATCH: a replacement is
    # another way a nest is written. Blank clears.
    if "material" in provided:
        new["material"] = normalize_material(provided["material"] or None)
    if "thickness" in provided:
        new["thickness"] = normalize_thickness(provided["thickness"] or None)
    if "sheet_size" in provided:
        new["sheet_size"] = normalize_sheet_size(provided["sheet_size"] or None)
    return new


def _changed(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        name: {"old": old.get(name), "new": new.get(name)} for name in NEST_FIELDS if old.get(name) != new.get(name)
    }


def _document_facts(document: Optional[Document]) -> Optional[Dict[str, Any]]:
    if document is None:
        return None
    return {"id": document.id, "file_name": document.file_name, "revision": document.revision}


def _cnc_at_replacement(old: Dict[str, Any]) -> Optional[str]:
    """``cnc_number_at_replacement``: the nest's CNC number before the change, blank read as none."""
    return (old.get("cnc_number") or "").strip()[:100] or None


def _label(values: Dict[str, Any], fallback: str) -> str:
    return (values.get("cnc_number") or values.get("nest_name") or fallback)[:255]


# ``work_order_operations.name`` is String(255); the prefix plus a long nest name may not fit.
OPERATION_NAME_MAX_LENGTH: int = WorkOrderOperation.__table__.c.name.type.length or 255


def generated_operation_name(nest_name: Optional[str]) -> str:
    """The default name a nest's operation carries (``Laser Cut - <nest name>``), cut to the column."""
    return f"{OPERATION_NAME_PREFIX}{nest_name}"[:OPERATION_NAME_MAX_LENGTH]


# --------------------------------------------------------------------------- #
# The document half
# --------------------------------------------------------------------------- #


@dataclass
class _PublishedPdf:
    prepared: PreparedDocumentUpload
    document: Document
    content: bytes
    # The nest's current PDF as it stands (``None`` when it had none, or when the id it names no
    # longer resolves in this company -- a template plan can hold a stale id).
    old_document: Optional[Document]
    # Every id in the OLD document's revision chain (empty when the nest had no PDF).
    old_chain_ids: Set[int]
    # True when the new PDF was chained onto the old one's history; False for a standalone Rev A.
    chained: bool


def _document_type_value(document: Document) -> str:
    return str(getattr(document.document_type, "value", document.document_type))


def is_nest_drawing_chain(chain: Sequence[Document]) -> bool:
    """True when every revision in ``chain`` is a pure nest drawing: a DRAWING linked to no part and
    no vendor. Only such a history may take a replacement as its next revision.

    A nest's PDF is attached by reference (``POST /laser-nests/{id}/attach-document``), so it
    can be ANY document the caller may open -- a part's released drawing, a procedure, a
    supplier certificate. Chaining onto one of those would publish the replacer's file as the
    next released revision of a controlled document (a Supervisor may replace a nest, only
    Admin / Manager / Quality may revise a document). Anything else gets a standalone nest
    drawing instead, and the change record still names the document it replaced.
    """
    return bool(chain) and all(
        _document_type_value(member) == DocumentType.DRAWING.value
        and member.part_id is None
        and member.vendor_id is None
        for member in chain
    )


def jobs_are_export_controlled(
    db: Session, company_id: int, work_orders: Iterable[Optional[WorkOrder]], part_ids: Iterable[Optional[int]] = ()
) -> bool:
    """True when any of these work orders -- or a production parent of one -- or these parts resolves
    as export-controlled (``document_access_service.links_are_export_controlled``, the upload and
    attach rule). Judged against the JOB being changed, not against the old PDF's links."""
    work_order_ids: Set[int] = set()
    for work_order in work_orders:
        work_order_ids |= _own_job_ids(work_order)
    for part_id in part_ids:
        if part_id and links_are_export_controlled(db, company_id, part_id=int(part_id), work_order_id=None):
            return True
    return any(
        links_are_export_controlled(db, company_id, part_id=None, work_order_id=work_order_id)
        for work_order_id in sorted(work_order_ids)
    )


def _own_job_ids(work_order: Optional[WorkOrder]) -> Set[int]:
    """The work orders a nest drawing may be filed under and still take this job's revision: the
    nest's laser work order and its production parent."""
    if work_order is None:
        return set()
    ids = {int(work_order.id)}
    if work_order.parent_work_order_id:
        ids.add(int(work_order.parent_work_order_id))
    return ids


def _publish_replacement_pdf(
    db: Session,
    *,
    company_id: int,
    user: Any,
    old_document_id: Optional[int],
    upload: UploadedPdf,
    change_notes: str,
    fresh_title: str,
    fresh_work_order_id: Optional[int],
    chainable_work_order_ids: Set[int],
    export_controlled_job: bool,
    storage: DocumentStorage,
) -> _PublishedPdf:
    """Store ``upload`` as the next revision of the old PDF's chain, or as a standalone Rev A drawing.

    The old PDF's chain is locked first (id order, the one lock order every chain writer takes)
    and the caller must be able to open the nest's current PDF (409 otherwise).

    * The chain is a pure nest drawing history (:func:`is_nest_drawing_chain`) AND its head is
      linked to no work order or to one of ``chainable_work_order_ids`` (the job being changed:
      the nest's laser work order and its production parent; empty for a template): the new row is
      chained onto its HEAD -- not onto the nest's own document, which may already have been
      superseded by another job's replacement of the same shared PDF. The caller must be able
      to open the head too (409). The label is the next after the head's that the history does
      not already hold, the revision notes are the change notes, and the type and links are the
      head's (a revision keeps them).
    * Anything else -- no PDF, a stale id, a controlled document (a part drawing, a
      procedure, a vendor record), or a nest drawing filed under ANOTHER job (a duplicate shares
      its source's PDF by reference; chaining would file this job's program as that job's
      document) -- gets a standalone released Rev A drawing linked to ``fresh_work_order_id``.
      The old document is not touched; it is never revised by this verb.

    The stored level is raise-only: at least the chain's (a revision) or the old PDF's (a
    standalone replacement of it), and ``export_controlled`` when ``export_controlled_job`` --
    for a chained revision that lifts the whole history, under the same lock and audit rows as
    an upload.

    Flushes the new row; the chain lift and the ``CREATE`` audit row are written later
    (``record_document_publication``), after the caller has flushed its own links.
    """
    old_document: Optional[Document] = None
    old_chain_ids: Set[int] = set()
    chain: List[Document] = lock_revision_chain(db, company_id, old_document_id) if old_document_id else []
    if chain:
        old_chain_ids = {member.id for member in chain}
        old_document = next((member for member in chain if member.id == old_document_id), None)
        if not can_view_document(user, old_document):
            raise HTTPException(status_code=409, detail=PDF_NOT_AVAILABLE_DETAIL)
    requested_level = DocumentAccessLevel.EXPORT_CONTROLLED.value if export_controlled_job else None
    head = revision_chain_head(chain) if chain else None
    chained = (
        head is not None
        and is_nest_drawing_chain(chain)
        and (head.work_order_id is None or int(head.work_order_id) in chainable_work_order_ids)
    )
    if chained:
        assert head is not None
        if not can_view_document(user, head):
            raise HTTPException(status_code=409, detail=PDF_NOT_AVAILABLE_DETAIL)
        history = revision_labels_in_history(db, company_id, head)
        label = head.revision
        for _ in range(50):
            label = _next_label_or_409(label, max_length=DOCUMENT_REVISION_LABEL_MAX_LENGTH)
            if label.casefold() not in history:
                break
        prepared = prepare_document_upload(
            db,
            company_id,
            user,
            document_type=_document_type_value(head),
            part_id=head.part_id,
            work_order_id=head.work_order_id,
            vendor_id=head.vendor_id,
            revision=label,
            previous_revision_id=head.id,
            revision_notes=change_notes,
            requested_access_level=requested_level,
        )
        title, description = head.title, head.description
    else:
        # A standalone drawing that replaces the old PDF is never easier to open than it was.
        if old_document is not None:
            requested_level = higher_access_level(requested_level, old_document.access_level)
        prepared = prepare_document_upload(
            db,
            company_id,
            user,
            document_type=DocumentType.DRAWING.value,
            part_id=None,
            work_order_id=fresh_work_order_id,
            vendor_id=None,
            revision="A",
            previous_revision_id=None,
            revision_notes=None,
            requested_access_level=requested_level,
        )
        title, description = fresh_title, None

    file_path = store_document_bytes(
        storage.backend,
        company_id=company_id,
        content=upload.content,
        file_name=upload.file_name,
        local_dir=storage.local_dir,
    )
    storage.stored_refs.append(file_path)
    document = create_document_row(
        db,
        prepared=prepared,
        company_id=company_id,
        user_id=getattr(user, "id", None),
        title=title,
        description=description,
        file_name=upload.file_name,
        file_path=file_path,
        file_size=len(upload.content),
        mime_type=upload.mime_type or "application/pdf",
    )
    return _PublishedPdf(
        prepared=prepared,
        document=document,
        content=upload.content,
        old_document=old_document,
        old_chain_ids=old_chain_ids,
        chained=chained,
    )


def _old_document_facts(old_document_id: Optional[int], old_document: Optional[Document]) -> Optional[Dict[str, Any]]:
    """``changed_fields.document.old``: the old PDF's facts, or -- when the id no longer resolves --
    the stale id kept as a record, flagged ``missing``."""
    if old_document is not None:
        return _document_facts(old_document)
    if old_document_id is None:
        return None
    return {"id": old_document_id, "file_name": None, "revision": None, "missing": True}


# --------------------------------------------------------------------------- #
# Replace a work-order nest
# --------------------------------------------------------------------------- #


@dataclass
class MatchingTemplate:
    template_id: int
    template_name: str
    nest_key: int
    nest_label: str


@dataclass
class WorkOrderNestReplacement:
    nest: LaserNest
    revision: LaserNestRevision
    matching_templates: List[MatchingTemplate]
    tie_review_needed: bool
    warnings: List[str]


def runs_started_message(label: str, runs_done: float, planned_runs: int, operation_status: Optional[str]) -> str:
    """409: replacing a partly-cut nest needs ``acknowledge_runs_started`` (owner decision 1)."""
    status = f" (operation {operation_status})" if operation_status else ""
    return (
        f"Laser nest {label} has {round(float(runs_done), 6):g} of {planned_runs} runs recorded{status}. Replacing "
        "it changes the program for the runs still to cut; the record keeps what was already cut. Confirm with "
        "acknowledge_runs_started=true to replace it anyway."
    )


def complete_nest_message(label: str) -> str:
    """409: a COMPLETE nest is the record of what was cut (owner decision 1)."""
    return (
        f"Laser nest {label} is complete: it is the record of what was cut and cannot be replaced. Add a new nest "
        "for the new program instead."
    )


def finished_work_order_message(label: str, status: str) -> str:
    """409: a nest on a COMPLETE / CLOSED / CANCELLED laser work order."""
    return (
        f"This laser work order is {status}; laser nest {label} can no longer be replaced. Open a new work order "
        "for the new program."
    )


def _lock_live_nest(db: Session, nest_id: int, company_id: int) -> LaserNest:
    """The live, tenant-scoped nest under a row lock, or 404 (missing, other company, or removed).

    No eager join: Postgres refuses ``FOR UPDATE`` on the nullable side of the outer join a
    ``joinedload`` emits, so the operation is loaded lazily after the lock.
    """
    nest = (
        tenant_query(db, LaserNest, company_id)
        .filter(LaserNest.id == nest_id, LaserNest.is_deleted == False)  # noqa: E712
        .with_for_update()
        .populate_existing()
        .first()
    )
    if nest is None:
        raise HTTPException(status_code=404, detail=NEST_NOT_FOUND_DETAIL)
    return nest


def _nest_values(nest: LaserNest) -> Dict[str, Any]:
    return {name: getattr(nest, name) for name in NEST_FIELDS}


def _operation_has_live_tie(db: Session, operation_id: int, company_id: int) -> bool:
    return (
        tenant_query(db, WorkOrderMaterialAllocation, company_id)
        .filter(
            WorkOrderMaterialAllocation.work_order_operation_id == operation_id,
            WorkOrderMaterialAllocation.status != AllocationStatus.CANCELLED,
        )
        .first()
        is not None
    )


OPERATION_SIDE_EFFECT_FIELDS: Tuple[str, ...] = ("name", "description", "component_quantity")


def _operation_facts(operation: Any) -> Dict[str, Any]:
    """The fields of a nest's operation (ORM row or captured ``PlanOperation``) a replacement may move."""
    if operation is None:
        return {}
    facts: Dict[str, Any] = {}
    for name in OPERATION_SIDE_EFFECT_FIELDS:
        value = getattr(operation, name, None)
        facts[name] = float(value) if name == "component_quantity" and value is not None else value
    return facts


def _side_effects(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """``{"operation_<field>": {"old", "new"}}`` for every operation field the replacement moved --
    recorded on the required audit row, beside the nest's own fields."""
    return {
        f"operation_{name}": {"old": before.get(name), "new": after.get(name)}
        for name in OPERATION_SIDE_EFFECT_FIELDS
        if before.get(name) != after.get(name)
    }


def replace_work_order_nest(
    db: Session,
    *,
    nest_id: int,
    company_id: int,
    user: Any,
    audit: AuditService,
    upload: UploadedPdf,
    reason_code: str,
    change_notes: str,
    acknowledge_runs_started: bool,
    values: LaserNestReplaceValues,
    storage: DocumentStorage,
) -> WorkOrderNestReplacement:
    """``POST /laser-nests/{id}/replace``. Flushes, never commits; raises ``AuditWriteError``
    when a required audit row cannot be written (the caller rolls back -- ``required_audit``).

    Every refusal is raised before the first write: 404 (not this company's live nest), 409
    finished laser work order, 409 COMPLETE nest, 409 partly cut without the acknowledgment,
    the planned-runs rules ``PATCH /laser-nests/{id}`` applies (409 / 403), 409 a current PDF
    the caller may not open, and the document upload's own refusals.
    """
    reason_code, change_notes = validated_reason(reason_code, change_notes)
    # PR 6: the new PDF's parts table, read BEFORE the nest row lock (a bounded child process;
    # never raises -- an unreadable table is a warning and an empty row list).
    new_parts_report = read_nest_report(upload.content)
    nest = _lock_live_nest(db, nest_id, company_id)
    operation: Optional[WorkOrderOperation] = nest.operation
    work_order: Optional[WorkOrder] = operation.work_order if operation is not None else None
    old = _nest_values(nest)
    label = _label(old, f"#{nest.id}")

    # Owner decision 1, before any write.
    if work_order is not None and work_order.status in TERMINAL_WO_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=finished_work_order_message(label, str(getattr(work_order.status, "value", work_order.status))),
        )
    operation_status = getattr(operation.status, "value", operation.status) if operation is not None else None
    if operation is not None and operation.status == OperationStatus.COMPLETE:
        raise HTTPException(status_code=409, detail=complete_nest_message(label))
    runs_done = float(nest.completed_runs or 0)
    if operation is not None:
        runs_done = max(runs_done, float(operation.quantity_complete or 0))
    started = runs_done > QTY_EPSILON or (
        operation is not None
        and (operation.status == OperationStatus.IN_PROGRESS or operation_has_recorded_work(db, operation, company_id))
    )
    if started and not acknowledge_runs_started:
        raise HTTPException(
            status_code=409,
            detail=runs_started_message(label, runs_done, int(nest.planned_runs or 0), operation_status),
        )

    new = _apply_values(old, values.provided())
    # The same planned-runs rules as PATCH /laser-nests/{id} (one shared helper).
    if new["planned_runs"] != old["planned_runs"]:
        assert_planned_runs_change_allowed(db, nest, new["planned_runs"], user=user, company_id=company_id)

    previous_label = (nest.revision or "A").strip() or "A"
    revision_label = _next_label_or_409(previous_label)

    published = _publish_replacement_pdf(
        db,
        company_id=company_id,
        user=user,
        old_document_id=nest.document_id,
        upload=upload,
        change_notes=change_notes,
        fresh_title=label,
        fresh_work_order_id=work_order.id if work_order is not None else None,
        chainable_work_order_ids=_own_job_ids(work_order),
        export_controlled_job=jobs_are_export_controlled(
            db, company_id, [work_order], [work_order.part_id if work_order is not None else None]
        ),
        storage=storage,
    )
    new_document = published.document
    stale_old_document_id = nest.document_id
    # The column names only a document that resolves (``fk_laser_nest_revisions_old_document``).
    old_document_id = published.old_document.id if published.old_document is not None else None

    # PR 6: the old PDF's parts rows describe the old program. Every CONFIRMED link goes to the
    # ledger (``replaced``, snapshotting the OLD document and revision -- hence before the nest
    # changes below), then every row is cleared. Re-proposed from the new PDF after the change.
    previous_unit_ids = {row.unit_part_id for row in nest.parts if row.unit_part_id is not None}
    parts_records, parts_cleared = clear_nest_parts(
        db,
        nest,
        event=NestPartRecordEvent.REPLACED,
        company_id=company_id,
        created_by=getattr(user, "id", None),
    )

    # The nest.
    operation_before = _operation_facts(operation)
    quantity_before = float(work_order.quantity_ordered) if work_order is not None else None
    for name in NEST_FIELDS:
        setattr(nest, name, new[name])
    nest.document_id = new_document.id
    nest.revision = revision_label
    warnings: List[str] = []
    parts_proposed = _repropose_nest_parts(
        db,
        nest=nest,
        report=new_parts_report,
        previous_unit_ids=previous_unit_ids,
        company_id=company_id,
        user_id=getattr(user, "id", None),
    )
    if parts_cleared:
        confirmed_note = (
            f" {len(parts_records)} confirmed part link(s) were kept in the nest's parts history."
            if parts_records
            else ""
        )
        warnings.append(
            f"The parts list of laser nest {label} was read again from the new PDF: {parts_proposed} row(s) are "
            f"proposed and need confirming.{confirmed_note}"
        )
    if operation is not None:
        description = regenerated_operation_description(
            operation.description, old=old, new=new, cnc_file_name=nest.cnc_file_name
        )
        if description is not None:
            operation.description = description
        if old["nest_name"] != new["nest_name"] and operation.name == generated_operation_name(old["nest_name"]):
            operation.name = generated_operation_name(new["nest_name"])
    if new["planned_runs"] != old["planned_runs"]:
        # The operation's target and the laser work order's derived quantity follow the runs.
        sync_laser_nest_to_operation(db, nest)
    side_effects = _side_effects(operation_before, _operation_facts(operation))
    if work_order is not None and new["planned_runs"] != old["planned_runs"]:
        quantity_after = float(work_order.quantity_ordered)
        if quantity_after != quantity_before:
            side_effects["work_order_quantity_ordered"] = {"old": quantity_before, "new": quantity_after}

    descriptor_changed = any(old[name] != new[name] for name in DESCRIPTOR_FIELDS)
    tie_review_needed = bool(
        descriptor_changed and operation is not None and _operation_has_live_tie(db, operation.id, company_id)
    )
    if tie_review_needed:
        warnings.append(
            f"The sheet (material, thickness or size) of laser nest {label} changed, and its operation has a material "
            "tie. The tie was not changed: review it on the work order's materials."
        )

    changed_fields: Dict[str, Any] = _changed(old, new)
    changed_fields["document"] = {
        "old": _old_document_facts(stale_old_document_id, published.old_document),
        "new": _document_facts(new_document),
    }
    revision = LaserNestRevision(
        company_id=company_id,
        subject_type=NestRevisionSubject.WORK_ORDER_NEST.value,
        laser_nest_id=nest.id,
        work_order_id=work_order.id if work_order is not None else None,
        work_order_number=work_order.work_order_number if work_order is not None else None,
        nest_label=label,
        cnc_number_at_replacement=_cnc_at_replacement(old),
        previous_revision_label=previous_label,
        revision_label=revision_label,
        reason_code=reason_code,
        change_notes=change_notes,
        changed_fields=changed_fields,
        old_document_id=old_document_id,
        new_document_id=new_document.id,
        runs_completed_at_replacement=runs_done,
        planned_runs_at_replacement=int(old["planned_runs"] or 0),
        operation_status_at_replacement=operation_status,
        runs_started_acknowledged=bool(started and acknowledge_runs_started),
        created_by=getattr(user, "id", None),
        created_at=datetime.utcnow(),
    )
    db.add(revision)
    # Every row link (nest -> new document, revision -> both documents) is flushed BEFORE the
    # first audit row: the audit row takes the global chain lock with a raw statement that
    # does not autoflush, and DELETE /documents/{id} takes the document row lock first.
    db.flush()

    record_document_publication(
        db,
        prepared=published.prepared,
        document=new_document,
        content=published.content,
        audit=audit,
        extra_data={"source": "laser_nest_replace", "laser_nest_id": nest.id, "laser_nest_revision_id": revision.id},
    )
    old_audit = {**old, "document_id": stale_old_document_id, "revision": previous_label}
    new_audit = {**new, "document_id": new_document.id, "revision": revision_label}
    audit.log_required(
        action="UPDATE",
        resource_type="laser_nest",
        resource_id=nest.id,
        resource_identifier=label,
        description=f"Replaced laser nest {label} (rev {previous_label} -> {revision_label}): {reason_code}",
        old_values=old_audit,
        new_values=new_audit,
        extra_data={
            "source": "laser_nest_replace",
            "laser_nest_revision_id": revision.id,
            "reason_code": reason_code,
            "change_notes": change_notes,
            "changed_fields": changed_fields,
            "previous_revision_label": previous_label,
            "revision_label": revision_label,
            "old_document_id": stale_old_document_id,
            "new_document_id": new_document.id,
            "new_document_chained": published.chained,
            "side_effects": side_effects,
            "work_order_id": revision.work_order_id,
            "work_order_number": revision.work_order_number,
            "runs_completed_at_replacement": runs_done,
            "planned_runs_at_replacement": revision.planned_runs_at_replacement,
            "operation_status_at_replacement": operation_status,
            "runs_started_acknowledged": revision.runs_started_acknowledged,
            "tie_review_needed": tie_review_needed,
            "parts_rows_cleared": parts_cleared,
            "parts_confirmed_links_recorded": len(parts_records),
            "parts_rows_proposed": parts_proposed,
        },
    )

    matching = matching_templates_for(
        db,
        company_id,
        document_ids=published.old_chain_ids,
        cnc_number=old["cnc_number"],
    )
    return WorkOrderNestReplacement(
        nest=nest,
        revision=revision,
        matching_templates=matching,
        tie_review_needed=tie_review_needed,
        warnings=warnings,
    )


def _repropose_nest_parts(
    db: Session,
    *,
    nest: LaserNest,
    report: NestReportParse,
    previous_unit_ids: set,
    company_id: int,
    user_id: Optional[int],
) -> int:
    """Write the new PDF's parts rows as PROPOSALS (never confirmed). Returns the row count.

    The unit is the one the cleared rows named when that was a single live part, else the job
    prefix. Nothing is confirmed here: a replacement is a new program, and only a person
    confirms what it cuts.
    """
    if not report.rows:
        return 0
    unit_part_id = None
    if len(previous_unit_ids) == 1:
        candidate = next(iter(previous_unit_ids))
        if resolve_nest_unit(db, company_id, candidate) is not None:
            unit_part_id = candidate
    plan = plan_nest_parts(
        db,
        company_id=company_id,
        parse=report,
        unit_part_id=unit_part_id,
        decisions=[],
        units=None,
        label=nest.cnc_number or nest.nest_name or f"#{nest.id}",
    )
    rows = write_nest_parts(db, nest=nest, planned=plan.rows, runs=plan.runs, company_id=company_id, user_id=user_id)
    # write_nest_parts adds by FK; drop the in-session ``nest.parts`` (emptied by the clear) so the
    # next read in this request loads the new rows.
    db.expire(nest, ["parts"])
    return len(rows)


def _template_nest_parts_for_new_pdf(
    db: Session,
    *,
    target: PlanLaserNest,
    report: Optional[NestReportParse],
    applied: Optional[LaserNestRevision],
    new_document_id: Optional[int],
    company_id: int,
) -> List[PlanLaserNestPart]:
    """The parts rows a template nest carries after its PDF changes. Never confirmed.

    An upload is read here (``report``); an applied work-order replacement copies the live
    nest's rows when that nest still carries the applied PDF (confirmations demoted to
    proposals), else carries none.
    """
    if report is not None:
        if not report.rows:
            return []
        unit_ids = {row.unit_part_id for row in target.parts if row.unit_part_id is not None}
        unit_part_id = None
        if len(unit_ids) == 1:
            candidate = next(iter(unit_ids))
            if resolve_nest_unit(db, company_id, candidate) is not None:
                unit_part_id = candidate
        plan = plan_nest_parts(
            db,
            company_id=company_id,
            parse=report,
            unit_part_id=unit_part_id,
            decisions=[],
            units=None,
            label=target.cnc_number or target.nest_name or f"#{target.source_nest_id}",
        )
        return [
            PlanLaserNestPart(
                row_index=item.row.row_index,
                reference_raw=item.row.reference_raw,
                find_number=item.row.find_number,
                find_flags=list(dict.fromkeys(item.flags)),
                part_id=item.part_id,
                unit_part_id=item.unit_part_id,
                bom_item_id=item.bom_item_id,
                sheet_qty=item.row.sheet_qty,
                total_qty=item.row.total_qty,
                missing_qty=item.row.missing_qty,
                runs_at_parse=plan.runs,
                stated_qty_per_unit=item.row.stated_qty_per_unit,
                match_source=item.match_source,
                status=item.status,
                document_id=new_document_id,
            )
            for item in plan.rows
        ]
    if applied is None or applied.laser_nest_id is None:
        return []
    live = (
        tenant_query(db, LaserNest, company_id)
        .filter(LaserNest.id == applied.laser_nest_id, LaserNest.is_deleted == False)  # noqa: E712
        .first()
    )
    if live is None or live.document_id is None or live.document_id != new_document_id:
        return []
    return [
        PlanLaserNestPart(
            row_index=row.row_index,
            reference_raw=row.reference_raw,
            find_number=row.find_number,
            find_flags=list(row.find_flags or []),
            part_id=row.part_id,
            unit_part_id=row.unit_part_id,
            bom_item_id=row.bom_item_id,
            sheet_qty=row.sheet_qty,
            total_qty=row.total_qty,
            missing_qty=row.missing_qty,
            runs_at_parse=row.runs_at_parse,
            stated_qty_per_unit=row.stated_qty_per_unit,
            match_source=row.match_source,
            status="proposed" if row.status == "confirmed" else row.status,
            document_id=new_document_id,
        )
        for row in live.parts
    ]


def matching_templates_for(
    db: Session,
    company_id: int,
    *,
    document_ids: Iterable[int],
    cnc_number: Optional[str],
) -> List[MatchingTemplate]:
    """Live templates whose STORED plan carries a nest that looks like the one just replaced. Pure read.

    With an old PDF, a template nest matches when its ``document_id`` is anywhere in that PDF's
    revision history (``document_ids``) -- duplicates and templates share drawings by reference,
    and a template may hold an earlier revision of the same line. Without one, it matches on the
    same CNC number (case and surrounding spaces ignored). A template with no stored plan yet (a
    pre-136 row) or an unreadable one is skipped, never 500ed.
    """
    ids = {int(document_id) for document_id in document_ids if document_id is not None}
    cnc = (cnc_number or "").strip().casefold()
    if not ids and not cnc:
        return []
    found: List[MatchingTemplate] = []
    rows = templates.live_templates_query(db, company_id).order_by(WorkOrderTemplate.name, WorkOrderTemplate.id).all()
    for template in rows:
        try:
            plan = templates.stored_plan(template)
        except templates.PlanSnapshotUnreadable:
            continue
        if plan is None:
            continue
        for plan_nest in plan.laser_nests:
            if ids:
                hit = plan_nest.document_id is not None and plan_nest.document_id in ids
            else:
                hit = (plan_nest.cnc_number or "").strip().casefold() == cnc
            if hit:
                found.append(
                    MatchingTemplate(
                        template_id=template.id,
                        template_name=template.name,
                        nest_key=plan_nest.source_nest_id,
                        nest_label=_plan_nest_label(plan_nest),
                    )
                )
    return found


def _plan_nest_label(plan_nest: PlanLaserNest) -> str:
    return (plan_nest.cnc_number or plan_nest.nest_name or f"#{plan_nest.source_nest_id}")[:255]


# --------------------------------------------------------------------------- #
# Replace a template nest
# --------------------------------------------------------------------------- #


@dataclass
class TemplateNestReplacement:
    template: WorkOrderTemplate
    plan_nest: PlanLaserNest
    revision: LaserNestRevision
    tie_review_needed: bool
    warnings: List[str]


def stale_template_message(template_name: str) -> str:
    """409: the template's stored plan changed since the caller loaded it (refresh or another replace)."""
    return (
        f"Template '{template_name}' was changed by someone else since you loaded it (refreshed, or a nest in it "
        "replaced). Reload it to see the plan it holds now, then try again."
    )


def applied_revision_mismatch_message(label: str) -> str:
    """409: ``apply_revision_id`` names a work-order replacement of a different nest."""
    return (
        f"That work-order nest replacement is not of nest {label}: it replaced a different PDF / CNC number. "
        "Apply it only to the template nests it lists under matching_templates, or upload the new PDF instead."
    )


def _applied_old_cnc_number(applied: LaserNestRevision) -> Optional[str]:
    """The ``cnc_number`` the replaced work-order nest carried BEFORE the replacement
    (``cnc_number_at_replacement``) -- exactly the value :func:`matching_templates_for` was given,
    never the label (which falls back to the nest name when there is no CNC number, and so would
    match where the offer did not). ``None`` -- the nest had no CNC number -- matches nothing.
    """
    return applied.cnc_number_at_replacement


def applied_revision_matches(db: Session, company_id: int, applied: LaserNestRevision, target: PlanLaserNest) -> bool:
    """Whether a work-order replacement may be applied to this template nest.

    The same rule :func:`matching_templates_for` offers it by: with an old PDF, the template nest's
    ``document_id`` is anywhere in that PDF's revision history; without one, the same CNC number
    (case and surrounding spaces ignored) -- the CNC number only, never the nest name.
    """
    if applied.old_document_id is not None:
        return target.document_id is not None and target.document_id in set(
            revision_chain_ids(db, company_id, applied.old_document_id)
        )
    cnc = (_applied_old_cnc_number(applied) or "").strip().casefold()
    return bool(cnc) and (target.cnc_number or "").strip().casefold() == cnc


def _plan_nest_values(plan_nest: PlanLaserNest) -> Dict[str, Any]:
    return {name: getattr(plan_nest, name) for name in NEST_FIELDS}


def _revised_plan_operation(
    operation: PlanOperation, *, old: Dict[str, Any], new: Dict[str, Any], cnc_file_name: Optional[str]
) -> PlanOperation:
    """The nest's captured operation with what follows the nest: runs, generated description, name."""
    update: Dict[str, Any] = {}
    if new["planned_runs"] != old["planned_runs"] and new["planned_runs"] is not None:
        # On a nest operation ``component_quantity`` IS the planned run count
        # (``laser_nest_service.sync_laser_nest_to_operation``); build carries it verbatim.
        update["component_quantity"] = float(new["planned_runs"])
    description = regenerated_operation_description(
        operation.description, old=old, new=new, cnc_file_name=cnc_file_name
    )
    if description is not None:
        update["description"] = description
    if old["nest_name"] != new["nest_name"] and operation.name == generated_operation_name(old["nest_name"]):
        update["name"] = generated_operation_name(new["nest_name"])
    return operation.model_copy(update=update) if update else operation


def replace_template_nest(
    db: Session,
    *,
    template_id: int,
    nest_key: int,
    company_id: int,
    user: Any,
    audit: AuditService,
    upload: Optional[UploadedPdf],
    apply_revision_id: Optional[int],
    reason_code: Optional[str],
    change_notes: Optional[str],
    values: LaserNestReplaceValues,
    expected_plan_captured_at: Optional[datetime],
    storage: DocumentStorage,
) -> TemplateNestReplacement:
    """``POST /work-order-templates/{id}/nests/{nest_key}/replace``. Flushes, never commits.

    Rewrites ONE ``PlanLaserNest`` in the template's stored plan (and what follows it on its
    captured operation: the run count, a still-generated description, the default name),
    advances its revision label, stores the plan through the template service's one writer
    (which moves ``plan_captured_at``, so a concurrent refresh 409s), appends a
    ``template_nest`` revision row and writes a REQUIRED audit row on the template.

    Either ``upload`` (the new PDF, chained exactly as on a work-order nest) or
    ``apply_revision_id`` (a ``work_order_nest`` revision of this company: its new PDF and the
    NEW values of its changed fields are applied; its reason and notes are the defaults) --
    never both, never neither (422). ``values`` overrides either. A pre-136 template's plan is
    captured first (``ensure_plan_snapshot``, its own required audit row).
    """
    # PR 6: an uploaded PDF's parts table, read before the template row lock (bounded child).
    upload_parts_report = read_nest_report(upload.content) if upload is not None else None
    template = templates.lock_live_template_or_404(db, template_id, company_id)
    if expected_plan_captured_at is not None and template.plan_captured_at is not None:
        if ensure_utc(template.plan_captured_at) != ensure_utc(expected_plan_captured_at):
            raise HTTPException(status_code=409, detail=stale_template_message(template.name))
    if (upload is None) == (apply_revision_id is None):
        raise HTTPException(status_code=422, detail=TEMPLATE_FILE_OR_REVISION_DETAIL)

    applied: Optional[LaserNestRevision] = None
    if apply_revision_id is not None:
        applied = (
            tenant_query(db, LaserNestRevision, company_id)
            .filter(
                LaserNestRevision.id == apply_revision_id,
                LaserNestRevision.subject_type == NestRevisionSubject.WORK_ORDER_NEST.value,
            )
            .first()
        )
        if applied is None:
            raise HTTPException(status_code=404, detail=REVISION_NOT_FOUND_DETAIL)
    reason_code, change_notes = validated_reason(
        reason_code if (reason_code or "").strip() else (applied.reason_code if applied else None),
        change_notes if (change_notes or "").strip() else (applied.change_notes if applied else None),
    )

    try:
        plan = templates.ensure_plan_snapshot(db, template=template, company_id=company_id, audit=audit)
    except templates.PlanSnapshotUnreadable as exc:
        raise HTTPException(status_code=409, detail=TEMPLATE_PLAN_UNREADABLE_DETAIL) from exc
    if plan is None:
        raise HTTPException(status_code=409, detail=TEMPLATE_NO_PLAN_DETAIL)
    target = next((plan_nest for plan_nest in plan.laser_nests if plan_nest.source_nest_id == nest_key), None)
    if target is None:
        raise HTTPException(status_code=404, detail=TEMPLATE_NEST_NOT_FOUND_DETAIL)

    old = _plan_nest_values(target)
    label = _label(old, f"#{nest_key}")
    provided: Dict[str, Any] = {}
    if applied is not None:
        for name, change in (applied.changed_fields or {}).items():
            if name in NEST_FIELDS and isinstance(change, dict) and "new" in change:
                provided[name] = change["new"]
    provided.update(values.provided())
    new = _apply_values(old, provided)

    previous_label = (target.revision or "A").strip() or "A"
    revision_label = _next_label_or_409(previous_label)

    published: Optional[_PublishedPdf] = None
    old_document: Optional[Document] = None
    new_document: Optional[Document] = None
    if upload is not None:
        source_work_order = templates.resolve_source_work_order(db, template.source_work_order_id, company_id)
        published = _publish_replacement_pdf(
            db,
            company_id=company_id,
            user=user,
            old_document_id=target.document_id,
            upload=upload,
            change_notes=change_notes,
            fresh_title=label,
            fresh_work_order_id=None,
            # A template is no job: only a drawing filed under no work order takes its revision.
            chainable_work_order_ids=set(),
            export_controlled_job=jobs_are_export_controlled(db, company_id, [source_work_order], [plan.part_id]),
            storage=storage,
        )
        old_document = published.old_document
        new_document = published.document
    else:
        assert applied is not None
        if target.document_id is not None:
            old_document = tenant_query(db, Document, company_id).filter(Document.id == target.document_id).first()
            # The same rule as an upload: you replace only a PDF you may open.
            if old_document is not None and not can_view_document(user, old_document):
                raise HTTPException(status_code=409, detail=PDF_NOT_AVAILABLE_DETAIL)
        if not applied_revision_matches(db, company_id, applied, target):
            raise HTTPException(status_code=409, detail=applied_revision_mismatch_message(label))
        if applied.new_document_id is not None and applied.new_document_id != target.document_id:
            new_document = tenant_query(db, Document, company_id).filter(Document.id == applied.new_document_id).first()
            if new_document is None or not can_view_document(user, new_document):
                raise HTTPException(status_code=409, detail=APPLIED_PDF_NOT_AVAILABLE_DETAIL)
            # The applied PDF is the work order's own document, shared by reference: it is never
            # re-leveled from here (that would silently change who may open it on the work order).
            # So it is applied only when it is already at least as protected as the upload path
            # would make it -- the template PDF's level, and export control on the template's job.
            source_work_order = templates.resolve_source_work_order(db, template.source_work_order_id, company_id)
            required_level = higher_access_level(
                (
                    DocumentAccessLevel.EXPORT_CONTROLLED.value
                    if jobs_are_export_controlled(db, company_id, [source_work_order], [plan.part_id])
                    else None
                ),
                old_document.access_level if old_document is not None else None,
            )
            if access_level_rank(new_document.access_level) < access_level_rank(required_level):
                raise HTTPException(status_code=409, detail=APPLIED_PDF_LESS_PROTECTED_DETAIL)
        else:
            new_document = old_document
    new_document_id = new_document.id if new_document is not None else target.document_id
    # A replacement that changes nothing (the same revision applied twice, or values equal to
    # what the nest already holds with no new PDF) would record an empty revision.
    if not _changed(old, new) and new_document_id == target.document_id:
        raise HTTPException(status_code=409, detail=TEMPLATE_NOTHING_TO_CHANGE_DETAIL)

    # PR 6: the captured parts rows describe the captured PDF. A new PDF clears them and
    # re-proposes from that PDF -- never confirmed (only a person confirms, on a work order).
    revised_parts = target.parts
    if new_document_id != target.document_id:
        revised_parts = _template_nest_parts_for_new_pdf(
            db,
            target=target,
            report=upload_parts_report,
            applied=applied,
            new_document_id=new_document_id,
            company_id=company_id,
        )
    revised_nest = target.model_copy(
        update={**new, "document_id": new_document_id, "revision": revision_label, "parts": revised_parts}
    )
    side_effects: Dict[str, Any] = {}
    revised_operations: List[PlanOperation] = []
    for operation in plan.operations:
        if operation.source_operation_id == target.source_operation_id:
            revised = _revised_plan_operation(operation, old=old, new=new, cnc_file_name=target.cnc_file_name)
            side_effects.update(_side_effects(_operation_facts(operation), _operation_facts(revised)))
            revised_operations.append(revised)
        else:
            revised_operations.append(operation)
    revised_plan = plan.model_copy(
        update={
            "laser_nests": [
                revised_nest if plan_nest.source_nest_id == nest_key else plan_nest for plan_nest in plan.laser_nests
            ],
            "operations": revised_operations,
        }
    )
    # Re-validated: ``model_copy`` does not validate, and a plan this code cannot read back is
    # a template nobody can use.
    revised_plan = WorkOrderPlanSnapshot.model_validate(revised_plan.model_dump(mode="json"))
    previous_plan_written_at = template.plan_captured_at
    templates.store_revised_plan(template, revised_plan, written_at=datetime.utcnow())

    warnings: List[str] = []
    if target.parts and revised_parts is not target.parts:
        warnings.append(
            f"The parts list of nest {label} was read again from the new PDF: {len(revised_parts)} row(s), none "
            "confirmed. They are confirmed on the work orders this template makes."
        )
    descriptor_changed = any(old[name] != new[name] for name in DESCRIPTOR_FIELDS)
    tie_review_needed = descriptor_changed and any(
        tie.work_order_operation_id == target.source_operation_id for tie in plan.material_ties
    )
    if tie_review_needed:
        warnings.append(
            f"The sheet (material, thickness or size) of nest {label} changed, and the template carries a material "
            "tie on it. The tie was not changed: refresh the template from a work order with the right tie, or "
            "correct the tie on the work orders it makes."
        )

    changed_fields: Dict[str, Any] = _changed(old, new)
    changed_fields["document"] = {
        "old": _old_document_facts(target.document_id, old_document),
        "new": _document_facts(new_document),
    }
    revision = LaserNestRevision(
        company_id=company_id,
        subject_type=NestRevisionSubject.TEMPLATE_NEST.value,
        template_id=template.id,
        template_nest_key=nest_key,
        nest_label=label,
        cnc_number_at_replacement=_cnc_at_replacement(old),
        previous_revision_label=previous_label,
        revision_label=revision_label,
        reason_code=reason_code,
        change_notes=change_notes,
        changed_fields=changed_fields,
        # A plan can hold the id of a document that no longer exists (it is JSON, with no FK);
        # the column names only one that resolves, the stale id stays in changed_fields + audit.
        old_document_id=old_document.id if old_document is not None else None,
        new_document_id=new_document.id if new_document is not None else None,
        applied_from_revision_id=applied.id if applied is not None else None,
        runs_started_acknowledged=False,
        created_by=getattr(user, "id", None),
        created_at=datetime.utcnow(),
    )
    db.add(revision)
    db.flush()

    if published is not None:
        record_document_publication(
            db,
            prepared=published.prepared,
            document=published.document,
            content=published.content,
            audit=audit,
            extra_data={
                "source": "template_nest_replace",
                "work_order_template_id": template.id,
                "laser_nest_revision_id": revision.id,
            },
        )
    audit.log_required(
        action="UPDATE",
        resource_type="work_order_template",
        resource_id=template.id,
        resource_identifier=template.name,
        description=(
            f"Replaced nest {label} in work order template '{template.name}' "
            f"(rev {previous_label} -> {revision_label}): {reason_code}"
        ),
        old_values={
            "nest_key": nest_key,
            **old,
            "document_id": target.document_id,
            "revision": previous_label,
            "plan_captured_at": previous_plan_written_at.isoformat() if previous_plan_written_at else None,
        },
        new_values={
            "nest_key": nest_key,
            **new,
            "document_id": new_document_id,
            "revision": revision_label,
            "plan_captured_at": template.plan_captured_at.isoformat() if template.plan_captured_at else None,
        },
        extra_data={
            "source": "template_nest_replace",
            "laser_nest_revision_id": revision.id,
            "applied_from_revision_id": revision.applied_from_revision_id,
            "reason_code": reason_code,
            "change_notes": change_notes,
            "changed_fields": changed_fields,
            "previous_revision_label": previous_label,
            "revision_label": revision_label,
            "old_document_id": target.document_id,
            "new_document_id": new_document_id,
            "new_document_chained": published.chained if published is not None else None,
            "side_effects": side_effects,
            "tie_review_needed": tie_review_needed,
        },
    )
    return TemplateNestReplacement(
        template=template,
        plan_nest=revised_nest,
        revision=revision,
        tie_review_needed=tie_review_needed,
        warnings=warnings,
    )


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #


def _visible_documents(db: Session, company_id: int, viewer: Any, document_ids: Iterable[Any]) -> Dict[int, Document]:
    """Tenant-scoped documents among ``document_ids`` that ``viewer`` may open, by id."""
    ids = {int(document_id) for document_id in document_ids if isinstance(document_id, int)}
    if not ids:
        return {}
    return {
        document.id: document
        for document in tenant_query(db, Document, company_id).filter(Document.id.in_(sorted(ids))).all()
        if can_view_document(viewer, document)
    }


def serialize_revisions(
    db: Session, company_id: int, viewer: Any, rows: Sequence[LaserNestRevision]
) -> List[Dict[str, Any]]:
    """Revision rows as ``LaserNestRevisionResponse`` dicts, documents filtered for ``viewer``.

    A document id / file name the viewer may not open is nulled -- on the row AND inside
    ``changed_fields.document`` -- exactly as ``manual_nest_response_dict`` hides a nest PDF.
    Batched: one document read and one user read for the whole page.
    """
    document_ids: Set[Any] = set()
    for row in rows:
        document_ids.update({row.old_document_id, row.new_document_id})
        document_block = (row.changed_fields or {}).get("document") or {}
        for side in ("old", "new"):
            facts = document_block.get(side) if isinstance(document_block, dict) else None
            if isinstance(facts, dict):
                document_ids.add(facts.get("id"))
    visible = _visible_documents(db, company_id, viewer, document_ids)
    user_ids = sorted({row.created_by for row in rows if row.created_by is not None})
    names = {
        user.id: (f"{user.first_name or ''} {user.last_name or ''}".strip() or user.email)
        for user in (db.query(User).filter(User.id.in_(user_ids)).all() if user_ids else [])
    }

    serialized: List[Dict[str, Any]] = []
    for row in rows:
        changed = copy.deepcopy(row.changed_fields or {})
        document_block = changed.get("document")
        if isinstance(document_block, dict):
            for side in ("old", "new"):
                facts = document_block.get(side)
                if isinstance(facts, dict) and facts.get("id") not in visible:
                    facts["id"] = None
                    facts["file_name"] = None
        old_document = visible.get(row.old_document_id) if row.old_document_id is not None else None
        new_document = visible.get(row.new_document_id) if row.new_document_id is not None else None
        serialized.append(
            {
                "id": row.id,
                "subject_type": row.subject_type,
                "laser_nest_id": row.laser_nest_id,
                "work_order_id": row.work_order_id,
                "work_order_number": row.work_order_number,
                "template_id": row.template_id,
                "template_nest_key": row.template_nest_key,
                "nest_label": row.nest_label,
                "cnc_number_at_replacement": row.cnc_number_at_replacement,
                "previous_revision_label": row.previous_revision_label,
                "revision_label": row.revision_label,
                "reason_code": row.reason_code,
                "change_notes": row.change_notes,
                "changed_fields": changed,
                "old_document_id": old_document.id if old_document is not None else None,
                "old_document_file_name": old_document.file_name if old_document is not None else None,
                "new_document_id": new_document.id if new_document is not None else None,
                "new_document_file_name": new_document.file_name if new_document is not None else None,
                "applied_from_revision_id": row.applied_from_revision_id,
                "runs_completed_at_replacement": row.runs_completed_at_replacement,
                "planned_runs_at_replacement": row.planned_runs_at_replacement,
                "operation_status_at_replacement": row.operation_status_at_replacement,
                "runs_started_acknowledged": bool(row.runs_started_acknowledged),
                "created_by": row.created_by,
                "created_by_name": names.get(row.created_by) if row.created_by is not None else None,
                "created_at": row.created_at,
            }
        )
    return serialized


def _newest_first(query):
    return query.order_by(LaserNestRevision.created_at.desc(), LaserNestRevision.id.desc())


def nest_revisions(db: Session, nest_id: int, company_id: int) -> List[LaserNestRevision]:
    """One work-order nest's revisions, newest first. 404 when the company has neither the nest
    (live or removed) nor any revision of it -- the history outlives a nest a re-import deleted."""
    rows = _newest_first(
        tenant_query(db, LaserNestRevision, company_id).filter(
            LaserNestRevision.subject_type == NestRevisionSubject.WORK_ORDER_NEST.value,
            LaserNestRevision.laser_nest_id == nest_id,
        )
    ).all()
    if not rows and tenant_query(db, LaserNest, company_id).filter(LaserNest.id == nest_id).first() is None:
        raise HTTPException(status_code=404, detail=NEST_NOT_FOUND_DETAIL)
    return rows


def company_revisions(
    db: Session,
    company_id: int,
    *,
    work_order_id: Optional[int],
    template_id: Optional[int],
    cnc_number: Optional[str],
    limit: int,
    offset: int,
) -> Tuple[List[LaserNestRevision], int]:
    """The company's replacement log, newest first, filtered; with the filtered total."""
    query = tenant_query(db, LaserNestRevision, company_id)
    if work_order_id is not None:
        query = query.filter(LaserNestRevision.work_order_id == work_order_id)
    if template_id is not None:
        query = query.filter(LaserNestRevision.template_id == template_id)
    needle = (cnc_number or "").strip()
    if needle:
        # A literal substring: ``%`` and ``_`` in a CNC number match themselves, not any text.
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.filter(LaserNestRevision.nest_label.ilike(f"%{escaped}%", escape="\\"))
    total = query.count()
    return _newest_first(query).offset(offset).limit(limit).all(), total


@dataclass
class TemplateNestsView:
    template: WorkOrderTemplate
    plan_stored: bool
    plan_captured_at: Optional[datetime]
    nests: List[Dict[str, Any]]


def template_nests_view(db: Session, template: WorkOrderTemplate, company_id: int, viewer: Any) -> TemplateNestsView:
    """The template's captured nests with their replacement history. Pure read.

    A pre-136 template whose plan is not stored yet is read from an in-memory capture of its
    source (exactly what its backfill will store; the router runs that backfill first when it
    may). An unreadable stored plan is 409.
    """
    try:
        plan = templates.stored_plan(template)
    except templates.PlanSnapshotUnreadable as exc:
        raise HTTPException(status_code=409, detail=TEMPLATE_PLAN_UNREADABLE_DETAIL) from exc
    plan_stored = plan is not None
    if plan is None:
        source = templates.resolve_source_work_order(db, template.source_work_order_id, company_id)
        if source is not None:
            from app.services.work_order_duplicate_service import capture_work_order_plan

            plan = templates.plan_for_template(capture_work_order_plan(db, source=source, company_id=company_id))
    plan_nests = list(plan.laser_nests) if plan is not None else []

    revisions = _newest_first(
        tenant_query(db, LaserNestRevision, company_id).filter(
            LaserNestRevision.subject_type == NestRevisionSubject.TEMPLATE_NEST.value,
            LaserNestRevision.template_id == template.id,
        )
    ).all()
    serialized = serialize_revisions(db, company_id, viewer, revisions)
    by_key: Dict[int, List[Dict[str, Any]]] = {}
    for row, data in zip(revisions, serialized):
        by_key.setdefault(int(row.template_nest_key or 0), []).append(data)

    visible = _visible_documents(db, company_id, viewer, [plan_nest.document_id for plan_nest in plan_nests])
    nests: List[Dict[str, Any]] = []
    for plan_nest in plan_nests:
        document = visible.get(plan_nest.document_id) if plan_nest.document_id is not None else None
        nests.append(
            {
                **plan_nest_payload(plan_nest, document),
                "revisions": by_key.get(plan_nest.source_nest_id, []),
            }
        )
    return TemplateNestsView(
        template=template,
        plan_stored=plan_stored,
        plan_captured_at=template.plan_captured_at if plan_stored else None,
        nests=nests,
    )


def plan_nest_payload(plan_nest: PlanLaserNest, visible_document: Optional[Document]) -> Dict[str, Any]:
    """A captured nest as ``TemplateNestResponse`` fields (without ``revisions``).

    ``visible_document`` is the nest's PDF when the viewer may open it, else ``None`` (the id
    and file name are then null and ``has_document`` false).
    """
    return {
        "nest_key": plan_nest.source_nest_id,
        "source_operation_id": plan_nest.source_operation_id,
        "nest_name": plan_nest.nest_name,
        "cnc_number": plan_nest.cnc_number,
        "cnc_file_name": plan_nest.cnc_file_name,
        "planned_runs": plan_nest.planned_runs,
        "material": plan_nest.material,
        "thickness": plan_nest.thickness,
        "sheet_size": plan_nest.sheet_size,
        "revision": plan_nest.revision or "A",
        "document_id": visible_document.id if visible_document is not None else None,
        "document_file_name": visible_document.file_name if visible_document is not None else None,
        "has_document": visible_document is not None,
    }


def visible_document(db: Session, company_id: int, viewer: Any, document_id: Optional[int]) -> Optional[Document]:
    """The document when ``viewer`` may open it, else ``None``."""
    if document_id is None:
        return None
    return _visible_documents(db, company_id, viewer, [document_id]).get(document_id)
