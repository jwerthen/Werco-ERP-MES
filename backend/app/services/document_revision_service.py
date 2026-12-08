"""Publishing a manually uploaded document -- a fresh one or the next revision of a chain.

ONE implementation behind every door that publishes an uploaded file as a released
``Document``: ``POST /documents/upload`` and the laser-nest replace verbs
(``POST /laser-nests/{id}/replace``, ``POST /work-order-templates/{id}/nests/{key}/replace``).
Extracted from the upload route rather than copied, so the revision rules -- the chain lock,
"a newer revision exists", the label uniqueness walk, the required revision notes, the
retained document type and links, and "a revision is never easier to open than its chain" --
cannot drift between the doors.

Three steps, so a caller can keep its own storage seam and its own transaction:

1. :func:`prepare_document_upload` -- every validation and the chain lock, then the stored
   access level and the document number. Writes nothing (numbering takes the global
   generator lock, as it always has, before any bytes are stored).
2. :func:`store_document_bytes` -- the blob, through the storage backend the CALLER resolved
   (the upload route keeps its module-level ``get_storage`` seam). The caller owns removing
   it again if the transaction does not commit.
3. :func:`create_document_row` then :func:`record_document_publication` -- the row (added and
   flushed), then the chain lift and the REQUIRED ``CREATE`` audit row. Split so a caller can
   flush its own row links between the two, before the audit row takes the global chain lock
   (the lock-order rule ``laser_nests.attach_laser_nest_document`` documents).

Nothing here commits.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.document import Document, DocumentType
from app.models.part import Part
from app.models.purchasing import Vendor
from app.models.work_order import WorkOrder
from app.services.audit_service import AuditService
from app.services.document_access import can_view_document, visible_documents_clause
from app.services.document_access_service import (
    UploadAccessLevel,
    lift_revision_chain,
    lock_revision_chain,
    resolve_upload_access_level,
)
from app.services.document_numbering import generate_document_number
from app.services.erp_draft_commands import _audit_document
from app.services.storage_service import sanitize_ext

REVISION_LABEL_MAX_LENGTH = 20
NEWER_REVISION_EXISTS_DETAIL = "A newer revision exists. Open the latest revision before uploading."
REVISION_LABEL_EXISTS_DETAIL = "This revision label already exists in the document history"
REVISION_NOTES_REQUIRED_DETAIL = "Describe what changed in this revision"
REVISION_LINKS_DETAIL = "A revision must retain the document type and linked records of the previous revision"
PREVIOUS_REVISION_NOT_FOUND_DETAIL = "Previous document revision not found"


@dataclass
class PreparedDocumentUpload:
    """Everything :func:`prepare_document_upload` validated, ready to store and publish."""

    document_type: DocumentType
    document_number: str
    revision: str
    revision_notes: Optional[str]
    part_id: Optional[int]
    work_order_id: Optional[int]
    vendor_id: Optional[int]
    previous: Optional[Document]
    # The predecessor's whole revision chain, row-locked in id order (empty for a fresh upload).
    chain: List[Document] = field(default_factory=list)
    stored_level: Optional[UploadAccessLevel] = None


def prepare_document_upload(
    db: Session,
    company_id: int,
    user: Any,
    *,
    document_type: str,
    part_id: Optional[int],
    work_order_id: Optional[int],
    vendor_id: Optional[int],
    revision: str,
    previous_revision_id: Optional[int],
    revision_notes: Optional[str],
    requested_access_level: Optional[str],
) -> PreparedDocumentUpload:
    """Validate an upload, lock the predecessor's chain, resolve the level, allocate the number.

    The checks, in order (each the upload route's own, unchanged):

    * ``document_type`` is a known type (400);
    * a linked part / work order exists in the company -- live for a fresh upload, history
      allowed for a revision (validated against the locked predecessor) (404); a linked vendor
      exists, deleted or not (a supplier record outlives the relationship) (404);
    * for a revision: the predecessor is one the uploader may open (404, the same as missing);
      its whole chain is row-locked in id order; it has no newer revision (409); the label is
      new to the history (422); notes say what changed (422); type and links are retained (422);
    * the label is 1-20 characters (422).

    Then the stored access level (raise-only: predecessor, export-controlled links) and the
    next document number. Writes nothing.
    """
    try:
        parsed_document_type = DocumentType(document_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid document type") from exc

    normalized_part_id = part_id if part_id and part_id > 0 else None
    normalized_work_order_id = work_order_id if work_order_id and work_order_id > 0 else None
    normalized_vendor_id = vendor_id if vendor_id and vendor_id > 0 else None

    if normalized_part_id:
        part_query = db.query(Part).filter(Part.id == normalized_part_id, Part.company_id == company_id)
        # A revision keeps its historical links, validated against the locked
        # predecessor below. A fresh upload cannot select a removed record.
        if not previous_revision_id:
            part_query = part_query.filter(Part.is_deleted == False)  # noqa: E712
        if not part_query.first():
            raise HTTPException(status_code=404, detail="Part not found")

    if normalized_work_order_id:
        work_order_query = db.query(WorkOrder).filter(
            WorkOrder.id == normalized_work_order_id,
            WorkOrder.company_id == company_id,
        )
        if not previous_revision_id:
            work_order_query = work_order_query.filter(WorkOrder.is_deleted == False)  # noqa: E712
        if not work_order_query.first():
            raise HTTPException(status_code=404, detail="Work order not found")

    if normalized_vendor_id:
        # Vendor DELIBERATELY not filtered on soft delete -- do not add
        # ``is_deleted == False`` here. A vendor-attached document is a quality RECORD about
        # material that already arrived (certificate of conformance, material test report,
        # corrected packing slip), and those routinely turn up AFTER the supplier
        # relationship ends -- ``Document.vendor_id`` is the only field that links such a
        # record to the supplier that certified the material, so refusing the attachment
        # does not prevent the upload, it just strips the supplier off an AS9100D 8.4
        # record. Same posture as the PO vendor block, the receipt, the lot trace and the
        # thermal label, all of which name a deleted vendor on purpose. It would also be
        # asymmetric: ``GET /documents?vendor_id=`` has no vendor predicate at all, so
        # gating the write alone yields a path you can read but not write to.
        vendor = db.query(Vendor).filter(Vendor.id == normalized_vendor_id, Vendor.company_id == company_id).first()
        if not vendor:
            raise HTTPException(status_code=404, detail="Vendor not found")

    previous: Optional[Document] = None
    chain: List[Document] = []
    if previous_revision_id:
        # A predecessor the uploader may not open is the same 404 as a missing one.
        if (
            not db.query(Document.id)
            .filter(
                Document.id == previous_revision_id,
                Document.company_id == company_id,
                visible_documents_clause(user, company_id),
            )
            .first()
        ):
            raise HTTPException(status_code=404, detail=PREVIOUS_REVISION_NOT_FOUND_DETAIL)
        # Lock the whole revision chain, in id order (the access-level verb's order), so concurrent
        # uploads cannot create sibling revisions and a chain lift cannot deadlock against a level
        # change. The predecessor is re-judged on the locked row.
        chain = lock_revision_chain(db, company_id, previous_revision_id)
        previous = next((member for member in chain if member.id == previous_revision_id), None)
        if previous is None or not can_view_document(user, previous):
            raise HTTPException(status_code=404, detail=PREVIOUS_REVISION_NOT_FOUND_DETAIL)
        if (
            db.query(Document.id)
            .filter(Document.company_id == company_id, Document.previous_revision_id == previous.id)
            .first()
        ):
            raise HTTPException(status_code=409, detail=NEWER_REVISION_EXISTS_DETAIL)
        if revision.strip().casefold() in revision_labels_in_history(db, company_id, previous):
            raise HTTPException(status_code=422, detail=REVISION_LABEL_EXISTS_DETAIL)
        if not revision_notes or not revision_notes.strip():
            raise HTTPException(status_code=422, detail=REVISION_NOTES_REQUIRED_DETAIL)
        if (
            previous.document_type != parsed_document_type
            or previous.part_id != normalized_part_id
            or previous.work_order_id != normalized_work_order_id
            or previous.vendor_id != normalized_vendor_id
        ):
            raise HTTPException(status_code=422, detail=REVISION_LINKS_DETAIL)
    if not revision.strip() or len(revision.strip()) > REVISION_LABEL_MAX_LENGTH:
        raise HTTPException(status_code=422, detail="Revision must contain 1–20 characters")

    stored_level = resolve_upload_access_level(
        db,
        company_id,
        requested=requested_access_level,
        part_id=normalized_part_id,
        work_order_id=normalized_work_order_id,
        previous=previous,
    )

    # Allocate before storing bytes so a numbering failure cannot leave an orphan.
    document_number = generate_document_number(db, document_type)
    return PreparedDocumentUpload(
        document_type=parsed_document_type,
        document_number=document_number,
        revision=revision.strip(),
        revision_notes=revision_notes,
        part_id=normalized_part_id,
        work_order_id=normalized_work_order_id,
        vendor_id=normalized_vendor_id,
        previous=previous,
        chain=chain,
        stored_level=stored_level,
    )


def revision_labels_in_history(db: Session, company_id: int, document: Document) -> set[str]:
    """Casefolded revision labels of ``document`` and every revision BEFORE it (its ancestors).

    The upload route's uniqueness walk, unchanged: a new revision's label must be new to the
    line it extends. Tenant-scoped; cycle-safe.
    """
    labels: set[str] = set()
    ancestor: Optional[Document] = document
    seen: set[int] = set()
    while ancestor is not None and ancestor.id not in seen:
        seen.add(ancestor.id)
        labels.add((ancestor.revision or "").strip().casefold())
        ancestor = (
            db.query(Document)
            .filter(Document.id == ancestor.previous_revision_id, Document.company_id == company_id)
            .first()
            if ancestor.previous_revision_id
            else None
        )
    return labels


def revision_chain_head(chain: List[Document]) -> Optional[Document]:
    """The newest revision of a LOCKED chain: the member no other member names as its predecessor.

    The upload route refuses a sibling revision (409 "A newer revision exists"), so a chain is
    a line and has exactly one head. Should legacy data ever hold a fork, the highest id among
    the heads is taken (the latest written). ``None`` for an empty chain.
    """
    if not chain:
        return None
    predecessors = {member.previous_revision_id for member in chain if member.previous_revision_id is not None}
    heads = [member for member in chain if member.id not in predecessors]
    return max(heads or chain, key=lambda member: member.id)


def store_document_bytes(
    storage: Any,
    *,
    company_id: int,
    content: bytes,
    file_name: Optional[str],
    local_dir: str,
) -> str:
    """Store an upload through ``storage`` and return the stored reference.

    Remote storage: a tenant-prefixed, never-user-controlled object key (extension
    sanitized). Local: the legacy layout, byte-for-byte -- ``local_dir/{uuid}{ext}``. The
    caller must remove the reference again if its transaction does not commit.
    """
    if storage.is_remote:
        key = f"{company_id}/documents/{uuid.uuid4()}{sanitize_ext(file_name)}"
    else:
        file_ext = os.path.splitext(file_name)[1] if file_name else ""
        key = os.path.join(local_dir, f"{uuid.uuid4()}{file_ext}")
    return storage.save(content, key=key)


def create_document_row(
    db: Session,
    *,
    prepared: PreparedDocumentUpload,
    company_id: int,
    user_id: Optional[int],
    title: str,
    description: Optional[str],
    file_name: Optional[str],
    file_path: str,
    file_size: int,
    mime_type: Optional[str],
) -> Document:
    """Add the released ``Document`` row for a prepared upload and flush it. No audit yet."""
    assert prepared.stored_level is not None
    document = Document(
        document_number=prepared.document_number,
        revision=prepared.revision,
        previous_revision_id=prepared.previous.id if prepared.previous is not None else None,
        revision_notes=prepared.revision_notes,
        title=title,
        document_type=prepared.document_type,
        description=description,
        part_id=prepared.part_id,
        work_order_id=prepared.work_order_id,
        vendor_id=prepared.vendor_id,
        file_name=file_name,
        file_path=file_path,
        file_size=file_size,
        mime_type=mime_type,
        status="released",
        access_level=prepared.stored_level.access_level,
        released_by=user_id,
        released_at=datetime.utcnow(),
        created_by=user_id,
        company_id=company_id,
    )
    db.add(document)
    db.flush()
    return document


def record_document_publication(
    db: Session,
    *,
    prepared: PreparedDocumentUpload,
    document: Document,
    content: bytes,
    audit: AuditService,
    extra_data: Optional[dict] = None,
) -> List[int]:
    """Lift the chain to the new revision's level and write the REQUIRED ``CREATE`` audit row.

    A chain moves together: a revision stored above its history's level lifts the history
    (one required ``ACCESS_LEVEL_CHANGE`` row per lifted revision). Raises ``AuditWriteError``
    when a required row cannot be written; the caller rolls back. Returns the lifted ids.
    """
    assert prepared.stored_level is not None
    stored_level = prepared.stored_level
    data: dict = {"release": True, "content_sha256": hashlib.sha256(content).hexdigest()}
    if stored_level.raised:
        data["access_level_requested"] = stored_level.requested
        data["access_level_raised_because"] = list(stored_level.raised_because)
    lifted = lift_revision_chain(db, chain=prepared.chain, new_document=document, audit=audit) if prepared.chain else []
    if lifted:
        data["access_level_lifted_document_ids"] = lifted
    if extra_data:
        data.update(extra_data)
    _audit_document(db, audit, document, action="CREATE", extra_data=data)
    return lifted
