"""BOM import commit: the one writer behind POST /bom/import/commit.

Moved out of api/endpoints/bom.py (Unit Change Log PR 4b) so the endpoint stays thin and
the change-log workbook importer (PR 4d) can reuse the same part / BOM / line writer. The
legacy helpers moved VERBATIM; bom.py imports them back under their old names, so the
one-shot POST /bom/import path and every other BOM verb call the same code as before.

Two modes, chosen by BOMImportCommitRequest.is_unit_setup:

* **Legacy** (no unit-setup field set): _commit_legacy, the pre-4b writer moved verbatim --
  audit rows, revisions, item-type defaults and refusals unchanged -- best-effort log_create rows with source: bom_import, revision "A" on
  created components, blank item type = buy, any existing BOM refused 400.
* **Unit Setup** (unit_setup / number_components_from_drawing / component_revision /
  reconcile_existing_draft / assembly.customer_id / an item customer_supplied):
  _commit_unit_setup -- drawn components numbered {drawing}-{find #} server-side
  (unit_component_part_number), hardware and consumables on SHARED numbers (owner
  decision Q2), blank item type = make (D1), the customer link and revision written on
  CREATE only (an existing part is never mutated), customer-supplied allowed on a NEW part
  (D7), every create audited REQUIRED (log_required inside required_audit: a failed
  audit row rolls the whole import back, 503), the BOM left DRAFT (Q13), and an optional
  append-only reconcile onto an existing draft BOM.

dry_run plans either mode -- validation, part resolution and the list of existing parts
that would be reused, with any conflict -- and writes nothing.
"""

import logging
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterator, List, NoReturn, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.audit_guard import required_audit
from app.models.bom import BOM, BOMItem, BOMItemType, BOMLineType, BOMSourcing, live_active_bom_first
from app.models.part import Part, PartType, UnitOfMeasure, uom_label
from app.models.user import User
from app.schemas.bom_import import BOMImportCommitRequest, BOMImportItem, BOMImportResponse, ReusedPart
from app.services.audit_service import AuditService
from app.services.bom_line_sourcing import (
    assert_customer_supplied_consistent,
    normalize_sourcing,
    normalize_splice_group,
    resolve_line_sourcing,
    splice_prefix,
    validate_new_line,
)
from app.services.material_tie_part_gate import part_type_change_refusal
from app.services.part_customer_link_service import apply_customer_link
from app.services.part_number_resolver import resolve_part_by_number
from app.services.part_number_service import generate_werco_part_number
from app.services.part_revision_service import normalize_revision_label

logger = logging.getLogger(__name__)


def bom_identifier(part_number: Optional[str], revision: Optional[str]) -> str:
    """The human handle for a BOM HEADER, used as the audit row's ``resource_identifier``.

    Same reasoning as ``bom_line_identifier``: an auditor reads the trail by part number
    and revision, not by row id. The part number is resolved TENANT-SCOPED by the callers
    (``_tenant_part_number``) -- never off ``BOM.part``, which carries no ``company_id``
    predicate and on a mis-parented row would write a foreign part number into this
    tenant's audit chain.
    """
    return f"{part_number or '?'} BOM rev {revision or '?'}"


def _normalize_uom(value: Optional[str]) -> str:
    if not value:
        return UnitOfMeasure.EACH.value
    val = value.strip().lower()
    mapping = {
        "ea": "each",
        "each": "each",
        "pcs": "each",
        "pc": "each",
        "lb": "pounds",
        "lbs": "pounds",
        "pound": "pounds",
        "ft": "feet",
        "feet": "feet",
        "in": "inches",
        "inch": "inches",
        "inches": "inches",
        "gal": "gallons",
        "gallon": "gallons",
        "l": "liters",
        "liter": "liters",
    }
    return mapping.get(val, val)


def _component_default_uom(component: Optional[Part]) -> str:
    """The unit a BOM line INHERITS when its author stated none: the component part's own.

    Owner decision, 2026-07-27. The literal ``"each"`` this replaced was a default nobody
    chose, and the BLOCKING ``unit_of_measure_mismatch`` diagnostic
    (``completion_inventory_service``) reads a stored unit as a STATED CLAIM -- so on a
    sheet-metal shop's data, where components are stocked in sheets / lbs / ft, the
    automatic-backflush opt-in refused nearly every part over a value the shop never typed.

    ``"each"`` survives only as the last resort: a component that cannot be resolved, or
    one whose own ``unit_of_measure`` is NULL. Falling back to the column default keeps a
    line's unit non-null the way it has always been, and a component with no stocking unit
    is silent in ``uom_disagrees`` anyway, so this cannot manufacture a mismatch.
    """
    return uom_label(getattr(component, "unit_of_measure", None)) or UnitOfMeasure.EACH.value


def _resolve_line_uom(stated: Optional[str], component: Optional[Part], *, normalize_stated: bool = False) -> str:
    """The unit of measure to STORE on a BOM line: what the caller said, else the part's.

    Used by all four BOM-line write paths (see the module note on ``add_bom_item``). A
    stated value always wins -- this resolves an ABSENCE, it does not second-guess a human.

    ``normalize_stated`` is the one difference between the doors and is intentional: the
    two importer paths already ran free-text spreadsheet/LLM values through
    ``_normalize_uom`` (``ea`` -> ``each``, ``lbs`` -> ``pounds``) before this change and
    still do, while the two JSON API paths have always stored the client's string verbatim.
    Turning normalisation on for the API paths would silently rewrite a value a client sent
    on purpose, which is a bigger behaviour change than the default this fixes.
    """
    if stated is not None and str(stated).strip():
        return _normalize_uom(stated) if normalize_stated else str(stated)
    return _component_default_uom(component)


def _coerce_item_type(value: Optional[str]) -> str:
    if not value:
        return BOMItemType.BUY.value
    val = value.strip().lower()
    if val in {BOMItemType.MAKE.value, BOMItemType.BUY.value, BOMItemType.PHANTOM.value}:
        return val
    return BOMItemType.BUY.value


def _coerce_line_type(value: Optional[str]) -> str:
    if not value:
        return BOMLineType.COMPONENT.value
    val = value.strip().lower()
    if val in {
        BOMLineType.COMPONENT.value,
        BOMLineType.HARDWARE.value,
        BOMLineType.CONSUMABLE.value,
        BOMLineType.REFERENCE.value,
    }:
        return val
    return BOMLineType.COMPONENT.value


def _classify_line_type(description: str, explicit: Optional[str]) -> str:
    if explicit:
        return _coerce_line_type(explicit)
    text = (description or "").lower()
    hardware_keywords = [
        "bolt",
        "screw",
        "washer",
        "nut",
        "fastener",
        "pin",
        "rivet",
        "clip",
        "stud",
        "standoff",
        "spacer",
    ]
    consumable_keywords = [
        "adhesive",
        "loctite",
        "glue",
        "epoxy",
        "tape",
        "oil",
        "grease",
        "lubricant",
        "paint",
        "primer",
        "sealant",
    ]
    reference_keywords = ["reference", "ref only", "for reference", "ref."]
    if any(k in text for k in hardware_keywords):
        return BOMLineType.HARDWARE.value
    if any(k in text for k in consumable_keywords):
        return BOMLineType.CONSUMABLE.value
    if any(k in text for k in reference_keywords):
        return BOMLineType.REFERENCE.value
    return BOMLineType.COMPONENT.value


def _infer_part_type(line_type: str, item_type: str, description: str) -> str:
    if line_type == BOMLineType.HARDWARE.value:
        return PartType.HARDWARE.value
    if line_type == BOMLineType.CONSUMABLE.value:
        return PartType.CONSUMABLE.value
    if line_type == BOMLineType.REFERENCE.value:
        return PartType.PURCHASED.value
    text = (description or "").lower()
    if item_type == BOMItemType.PHANTOM.value:
        return PartType.ASSEMBLY.value
    if item_type == BOMItemType.MAKE.value:
        if "assembly" in text or "assy" in text:
            return PartType.ASSEMBLY.value
        return PartType.MANUFACTURED.value
    return PartType.PURCHASED.value


def _part_type_value(value: Optional[Any]) -> Optional[str]:
    if value is None:
        return None
    if hasattr(value, "value"):
        return str(value.value).strip().lower()
    return str(value).strip().lower()


def _promote_existing_part_to_assembly(
    db: Session,
    assembly_part: Part,
    *,
    doc_type: str,
    company_id: int,
    audit: AuditService,
    warnings: List[str],
    required_extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Reclassify the BOM's parent part as an ASSEMBLY — unless live material ties forbid it.

    THE second conversion door (``PUT /parts/{id}`` is the first). Both importers resolve
    an EXISTING part by part number with company scoping only, then promote it whenever the
    document is a BOM, so before this the importer could reclassify a ``raw_material`` or
    ``purchased`` part that LIVE work orders were still tying as material — landing exactly
    the state ``material_tie_part_gate`` exists to prevent, since a tie DEPLETES its part at
    completion and never auto-reverses (invariant 6b). Shared by
    ``_create_from_import_payload`` and ``import_bom_or_part`` for the reason recorded all
    over this codebase: a gate in one of two files is not a gate.

    **Only UNFINISHED work orders refuse it.** A tie on a COMPLETE / CLOSED / CANCELLED job
    can never consume, and since nothing ever closes a tie at completion, counting those
    would make an import warn about every parent part the shop has ever consumed — and skip
    a promotion nothing was standing in the way of. A ``warnings`` list that cries wolf on
    routine imports is one planners stop reading, which is how the real refusals get missed.

    **Refused promotions SKIP and WARN; they do not abort the import.** The conversion
    gate's own verb is a 409, and on ``PUT /parts/{id}`` that is right — one record, one
    decision. Here it would roll back an entire multi-record import (every component part
    created, the BOM header, every line) over a step that is catalog hygiene rather than a
    precondition: a BOM attaches by ``part_id`` and is perfectly valid on a parent that is
    still typed ``purchased``. The importer's established channel for "this one thing could
    not be done" is ``warnings``, which rides back in ``BOMImportResponse``, so the refusal
    sentence — the same one the 409 carries, naming the part and the unfinished work orders
    that still tie it — is appended there. What must never happen is a SILENT promotion, and
    it cannot: the part is either promoted (with an audit row) or reported (with a warning).

    Writes an audit row only when the class actually moved (invariant 2 — the chain records
    what happened, and a refused promotion changed nothing). ``required_extra`` (Unit Setup)
    makes that row REQUIRED evidence carrying those extra-data keys, like every other write
    of that mode; without it the row stays the legacy best-effort ``source: bom_import`` one.
    """
    if doc_type != "bom":
        return
    if _part_type_value(assembly_part.part_type) == PartType.ASSEMBLY.value:
        return

    refusal = part_type_change_refusal(db, assembly_part, PartType.ASSEMBLY.value, company_id=company_id)
    if refusal:
        warnings.append(f"{refusal} The BOM was imported and the part's type was left unchanged.")
        return

    old_part_type = _part_type_value(assembly_part.part_type)
    assembly_part.part_type = PartType.ASSEMBLY.value
    audit.log_update(
        "part",
        assembly_part.id,
        assembly_part.part_number,
        old_values={"part_type": old_part_type},
        new_values={"part_type": PartType.ASSEMBLY.value},
        extra_data=dict(required_extra) if required_extra is not None else {"source": "bom_import"},
        required=required_extra is not None,
    )


def _resolve_import_parent_part_type(doc_type: str, extracted_type: Optional[str]) -> str:
    if doc_type == "bom":
        return PartType.ASSEMBLY.value

    normalized = (extracted_type or PartType.MANUFACTURED.value).strip().lower()
    if normalized not in {p.value for p in PartType}:
        return PartType.MANUFACTURED.value
    return normalized


def _safe_part_number(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return value.strip()


def _generate_fallback_part_number(prefix: str, index: int) -> str:
    timestamp = datetime.utcnow().strftime("%Y%m%d%H%M%S")
    return f"{prefix}-{timestamp}-{index:03d}"


def _reject_deleted_part(db: Session, part_number: str, *, rollback: bool = True) -> NoReturn:
    """Fail the import when a part number collides with a soft-deleted part.

    ``uq_parts_company_part_number`` has no soft-delete carve-out, so the
    deleted row still owns the number: silently reusing it would resurrect
    deleted data, and creating fresh would raise IntegrityError. Mirror the
    POST /parts precedent (400 + the /parts/{id}/restore recovery path). The
    import is a single transaction — roll back anything already staged so a
    partial BOM never persists. ``rollback=False`` (the change-log workbook import, which owns
    its transaction) raises without rolling back; the caller's rollback discards the stage.
    """
    if rollback:
        db.rollback()
    raise HTTPException(
        status_code=400,
        detail=(
            f"Part '{part_number}' matches a deleted part. Restore it from Parts "
            "(or use a different part number) and re-import."
        ),
    )


@contextmanager
def _rollback_on_refusal(db: Session, *, rollback: bool = True) -> Iterator[None]:
    """Roll back anything already staged when a line refusal is raised inside a multi-line write.

    The importers and ``create_bom`` flush the header (and earlier lines) before a later line
    is validated; like ``_reject_deleted_part``, a refused line must leave nothing staged.
    ``rollback=False`` leaves that to a caller that owns the transaction.
    """
    try:
        yield
    except HTTPException:
        if rollback:
            db.rollback()
        raise


def _existing_bom_conflict_detail(
    part_number: Optional[str], *, bom_is_deleted: bool, bom_is_active: bool, retry: str
) -> str:
    """The 400 body for "this assembly part already owns a BOM row", branched on its state.

    Shared by the importer (``_reject_existing_bom``) and ``POST /bom/`` because they hold the
    SAME rule: those doors create a part's FIRST BOM only, so any existing row of the part --
    deleted or inactive included -- refuses (a second revision's BOM is PR 7b's verb, though
    the schema allows one per (company, part, revision) since migration 144). Now that
    ``delete_bom`` is a SOFT delete that leaves the row in place, the deleted branch is the
    common case rather than the theoretical one -- and both doors name the same recovery,
    ``POST /bom/{bom_id}/restore``.
    """
    if bom_is_deleted:
        return f"A deleted BOM exists for part '{part_number}' — restore it before {retry}."
    if not bom_is_active:
        return f"An inactive BOM exists for part '{part_number}' — reactivate or delete it before {retry}."
    return f"A BOM already exists for assembly part '{part_number}'"


def _reject_existing_bom(db: Session, assembly_part: Part, company_id: int, *, rollback: bool = True) -> None:
    """Fail the import if ANY BOM row already occupies the assembly part.

    The import creates a part's FIRST BOM only (see ``_existing_bom_conflict_detail``). The
    old ``is_active == True`` lookup made soft-deleted or inactive BOM rows invisible, so the
    import tried to create a second BOM and died with an IntegrityError 500. Branch on the
    row's state instead and return an actionable 400. With several rows (a BOM per revision,
    migration 144) the ACTIVE live one is the one described.

    Without ``reconcile_existing_draft`` (the legacy import and a plain Unit Setup) this
    refuses *any* pre-existing BOM row, so that path can never reach a released BOM's lines.
    It is no longer the ONLY import path, though: Unit Setup's reconcile mode deliberately
    writes onto an existing BOM, so it carries its own explicit released-BOM guard
    (``_existing_bom_for_reconcile``: 409 on anything but a live draft, naming
    ``POST /bom/{id}/unrelease``) and only ever APPENDS lines -- it never updates or deletes
    one. Do not drop either guard on the assumption that the other covers it.
    """
    existing_bom = (
        db.query(BOM)
        .filter(BOM.part_id == assembly_part.id, BOM.company_id == company_id)
        .order_by(*live_active_bom_first())
        .first()
    )
    if existing_bom is None:
        return
    # Capture state before rollback expires the instances.
    detail = _existing_bom_conflict_detail(
        assembly_part.part_number,
        bom_is_deleted=bool(existing_bom.is_deleted),
        bom_is_active=bool(existing_bom.is_active),
        retry="importing",
    )
    # Single-transaction import: discard anything already staged (e.g. the
    # in-place part_type promotion and its audit row) before failing.
    if rollback:
        db.rollback()
    raise HTTPException(status_code=400, detail=detail)


def _flush_new_bom(db: Session, part_number: Optional[str], *, retry: str, rollback: bool = True) -> None:
    """Flush a freshly-added ``BOM``, turning a unique collision into a 400.

    The LAST line of defence behind ``_reject_existing_bom`` / ``create_bom``'s probe, not a
    replacement for them: those give a specific, actionable body ("restore it", "reactivate
    it"). Until migration 144, ``BOM.part_id`` was UNIQUE **globally** while both probes are
    company-scoped, so ANOTHER tenant's row could occupy the slot invisibly; the keys are now
    per company (``uq_boms_company_part_revision``, ``uq_boms_company_part_active``), so what
    remains is a same-company race past the probe. The body stays deliberately flat and says
    nothing about any other row (invariant #1: never confirm existence across a tenant
    boundary); 400 because the caller cannot create this BOM, and a 500 would page someone.
    """
    try:
        db.flush()
    except IntegrityError:
        if rollback:
            db.rollback()
        logger.warning("BOM insert collided with a boms unique key for part %r", part_number)
        raise HTTPException(
            status_code=400,
            detail=f"Cannot create a BOM for part '{part_number}' — the part already has one. Contact an administrator "
            f"before {retry}.",
        )


def inactive_component_warning(line_label: Optional[str], part: Part) -> str:
    """The importers' warning for a line bound to an existing INACTIVE (or NULL-masked) part (PR 12b).

    Not a refusal: the line is imported, and release refuses the BOM until the line is replaced
    or the part is reactivated (``bom_revision_service.dead_component_lines``).
    """
    label = f"{line_label}: " if line_label else ""
    return (
        f"{label}component {part.part_number} is an inactive part; the line was imported, but the BOM cannot be "
        "released until it is replaced or the part is reactivated."
    )


def ensure_import_part(
    db: Session,
    part_number: Optional[str],
    name: str,
    description: str,
    part_type: str,
    drawing_number: Optional[str],
    unit_of_measure: Optional[str],
    create_missing: bool,
    fallback_index: int,
    company_id: int,
    audit: AuditService,
    created_by: Optional[int] = None,
    warnings: Optional[List[str]] = None,
    line_label: Optional[str] = None,
    *,
    revision: Optional[str] = None,
    customer_id: Optional[int] = None,
    customer_supplied: bool = False,
    required_audit_extra: Optional[Dict[str, Any]] = None,
    rollback: bool = True,
) -> Tuple[Optional[Part], Optional[str], bool]:
    """Bind an existing component part by number (or retired alias), else create one.

    THE single creator of component parts for both importers (and PR 4d's workbook importer).
    A deleted part with the number is refused 400 (``_reject_deleted_part``).

    The keyword-only arguments are CREATION-TIME only -- an existing part is returned exactly
    as it is, never mutated (Unit Setup reports a mismatch instead; see ``_plan_unit_setup``):

    * ``revision`` -- the new part's revision, normalized (1-5 letters or digits, ``"0"``
      valid; 422 otherwise). ``None`` keeps the legacy ``"A"``. An initial revision is not a
      bump, so the PR 1 revision door is not involved.
    * ``customer_id`` -- linked through ``apply_customer_link`` (live same-company customer or
      404; ``customer_name`` is written from the record, never from the caller).
    * ``customer_supplied`` -- owner decision D7 (2026-12-10): only the Unit Setup path passes
      it, and only a part created here is flagged. It is recorded on the create audit row.
    * ``required_audit_extra`` -- when given, the create row is REQUIRED evidence
      (``log_required``; the caller holds ``required_audit``) with this ``extra_data``. ``None``
      keeps the legacy best-effort ``log_create`` with ``source: bom_import``.
    * ``rollback`` -- ``False`` raises a refusal without rolling back (a caller that owns its
      transaction, the change-log workbook import).
    """
    if part_number:
        existing = db.query(Part).filter(Part.part_number == part_number, Part.company_id == company_id).first()
        if existing:
            if existing.is_deleted:
                _reject_deleted_part(db, part_number, rollback=rollback)
            if warnings is not None and existing.is_active is not True:
                warnings.append(inactive_component_warning(line_label, existing))
            return existing, None, False

        # RETIRED NUMBER -> BIND AND WARN. This tier is the reason the whole alias
        # feature ships before the renumber verb does: without it, re-importing a
        # spreadsheet that still carries a part's OLD number falls through to the
        # create below and mints a SECOND part under the retired number -- forking
        # the catalog, splitting the stock, and pointing BOM lines at the duplicate.
        # ``create_missing_parts`` defaults True, so that is the default path.
        #
        # Placed ABOVE the ``create_missing`` early return deliberately:
        # ``create_missing_parts=False`` means "do not INVENT parts", not "do not
        # FIND parts". Below the return, a stale line would still take the
        # ``missing`` marker, which the caller turns into a 400 that rolls back the
        # ENTIRE import -- so hoisting it converts a dead 200-line import into a
        # live one.
        #
        # Bind-and-warn rather than bind-silently: this is a controlled engineering
        # document, and "your spreadsheet is out of date" is a signal the importer
        # should not swallow. Rather than refuse (which would cost a whole import
        # for one stale line, on the exact path the alias exists to rescue) -- the
        # refusal posture is right for a DELETED part above, where somebody decided
        # the part should not be used, and wrong for a merely RENAMED one.
        resolution = resolve_part_by_number(db, company_id, part_number)
        if resolution and resolution.matched_alias:
            if warnings is not None:
                label = f"{line_label}: " if line_label else ""
                warnings.append(
                    f"{label}'{resolution.matched_alias}' is a retired number for "
                    f"'{resolution.part.part_number}' — the line was bound to "
                    f"{resolution.part.part_number}."
                )
                if resolution.part.is_active is not True:
                    warnings.append(inactive_component_warning(line_label, resolution.part))
            return resolution.part, None, False

    if not create_missing:
        return None, part_number or name, False

    normalized_type = part_type if part_type in {p.value for p in PartType} else PartType.PURCHASED.value
    candidate_number = part_number
    if not candidate_number:
        if normalized_type in {PartType.RAW_MATERIAL.value, PartType.HARDWARE.value, PartType.CONSUMABLE.value}:
            candidate_number = generate_werco_part_number(description or name, normalized_type)
        if not candidate_number:
            candidate_number = _generate_fallback_part_number("AUTO", fallback_index)

    part_revision = "A" if revision is None else normalize_import_revision(revision, field="component_revision")
    customer_fields: Dict[str, Any] = {}
    if customer_id is not None:
        customer_fields = {"customer_id": customer_id}
        apply_customer_link(db, company_id, customer_fields)

    part = Part(
        part_number=candidate_number,
        revision=part_revision,
        name=name or candidate_number,
        description=description,
        part_type=normalized_type,
        unit_of_measure=_normalize_uom(unit_of_measure),
        drawing_number=drawing_number,
        company_id=company_id,
        created_by=created_by,
        **customer_fields,
    )
    if customer_supplied:
        part.customer_supplied = True
    db.add(part)
    db.flush()
    # Before the terminal commit so the audit row persists atomically with the part.
    if required_audit_extra is None:
        audit.log_create("part", part.id, part.part_number, new_values=part, extra_data={"source": "bom_import"})
    else:
        audit.log_required(
            AuditService.ACTIONS["CREATE"],
            "part",
            resource_id=part.id,
            resource_identifier=part.part_number,
            description=f"Created part: {part.part_number}",
            new_values=audit._model_to_dict(part),
            extra_data={**required_audit_extra, "customer_supplied": bool(customer_supplied)},
        )
    return part, None, True


def _commit_legacy(
    payload: BOMImportCommitRequest, db: Session, current_user: User, company_id: int, audit: AuditService
) -> BOMImportResponse:
    items = payload.items or []
    doc_type = (payload.document_type or ("bom" if items else "part")).lower()
    if items and doc_type != "bom":
        doc_type = "bom"

    warnings: List[str] = []
    missing_parts: List[str] = []

    assembly = payload.assembly
    assembly_number = _safe_part_number(assembly.part_number) or _safe_part_number(assembly.drawing_number)
    if not assembly_number:
        assembly_number = (
            _generate_fallback_part_number("ASSY", 1)
            if doc_type == "bom"
            else _generate_fallback_part_number("PART", 1)
        )
        warnings.append("Assembly/part number not found; generated a temporary number.")

    assembly_name = (assembly.name or assembly.description or assembly_number).strip()
    assembly_description = (assembly.description or assembly.name or "").strip()
    assembly_revision = (assembly.revision or "A").strip()
    # The BOM's label (PR 12a): normalized, 422 blank / over 20, refused before any write. The
    # assembly PART keeps ``assembly_revision`` as today. Imported here, not at module level:
    # ``bom_revision_service`` imports this module.
    from app.services.bom_revision_service import normalize_bom_label

    bom_label = None if doc_type == "part" and not items else normalize_bom_label(assembly_revision or "A")
    assembly_drawing = _safe_part_number(assembly.drawing_number)
    assembly_part_type = _resolve_import_parent_part_type(doc_type, assembly.part_type)

    existing_part = db.query(Part).filter(Part.part_number == assembly_number, Part.company_id == company_id).first()
    if existing_part is not None and existing_part.is_deleted:
        _reject_deleted_part(db, assembly_number)
    if existing_part:
        assembly_part = existing_part
        _promote_existing_part_to_assembly(
            db, assembly_part, doc_type=doc_type, company_id=company_id, audit=audit, warnings=warnings
        )
    else:
        assembly_part = Part(
            part_number=assembly_number,
            revision=assembly_revision,
            name=assembly_name,
            description=assembly_description,
            part_type=assembly_part_type,
            unit_of_measure=UnitOfMeasure.EACH.value,
            drawing_number=assembly_drawing,
            created_by=current_user.id,
            company_id=company_id,
        )
        db.add(assembly_part)
        db.flush()
        audit.log_create(
            "part",
            assembly_part.id,
            assembly_part.part_number,
            new_values=assembly_part,
            extra_data={"source": "bom_import"},
        )

    created_parts = 0 if existing_part else 1
    created_bom_items = 0
    bom_id: Optional[int] = None

    if doc_type == "part" and not items:
        db.commit()
        return BOMImportResponse(
            document_type="part",
            assembly_part_id=assembly_part.id,
            assembly_part_number=assembly_part.part_number,
            bom_id=None,
            created_parts=created_parts,
            created_bom_items=0,
            extraction_confidence="medium",
            warnings=warnings,
        )

    _reject_existing_bom(db, assembly_part, company_id)

    if bom_label is None:  # unreachable: the part-only branch returned above
        raise RuntimeError("BOM import reached the BOM branch without a BOM label")
    bom = BOM(
        part_id=assembly_part.id,
        revision=bom_label,
        description=assembly_description,
        status="draft",
        bom_type="standard",
        created_by=current_user.id,
        company_id=company_id,
    )
    db.add(bom)
    _flush_new_bom(db, assembly_part.part_number, retry="retrying the import")
    bom_id = bom.id

    next_line = 10
    component_part_numbers: List[str] = []
    for idx, item in enumerate(items, start=1):
        item_number = int(item.line_number or next_line)
        next_line = item_number + 10
        description = (item.description or "").strip()
        item_part_number = _safe_part_number(item.part_number)
        line_type = _classify_line_type(description, item.line_type)
        item_type = _coerce_item_type(item.item_type)
        part_type = _infer_part_type(line_type, item_type, description)
        uom = item.unit_of_measure

        # ``name`` (PART NAME) is new in 4b; a payload without it names the part as before.
        part_name = (item.name or "").strip() or description or item_part_number or f"Item {item_number}"
        if not item_part_number:
            warnings.append(f"Line {item_number}: missing part number; generated automatically.")

        component_part, missing, was_created = ensure_import_part(
            db,
            item_part_number,
            part_name,
            description,
            part_type,
            None,
            uom,
            payload.create_missing_parts,
            idx,
            company_id=company_id,
            audit=audit,
            created_by=current_user.id,
            warnings=warnings,
            line_label=f"Line {item_number}",
        )
        if missing:
            missing_parts.append(missing)
            continue
        if was_created:
            created_parts += 1
        component_part_numbers.append(component_part.part_number)

        # Optional sourcing / splice-group columns (migration 139): a missing or blank cell
        # takes the default, a stated one is validated and refused 422 by line -- the whole
        # import rolls back, as for any other refusal here.
        line_label = f"Line {item_number}"
        with _rollback_on_refusal(db):
            line_sourcing = resolve_line_sourcing(item.sourcing, component_part, line_label=line_label)
            line_splice_group = normalize_splice_group(item.splice_group, line_label=line_label)
            validate_new_line(
                sourcing=line_sourcing,
                item_type=item_type,
                splice_group=line_splice_group,
                find_number=item.find_number,
                component=component_part,
                line_label=line_label,
            )

        quantity = float(item.quantity or 1)
        bom_item = BOMItem(
            bom_id=bom.id,
            component_part_id=component_part.id,
            item_number=item_number,
            quantity=quantity if quantity > 0 else 1.0,
            item_type=item_type,
            line_type=line_type,
            # BOM-LINE WRITE PATH 1 of 4 (review-commit importer). A row whose UOM column
            # was blank / unmapped inherits the component part's unit, not "each".
            unit_of_measure=_resolve_line_uom(uom, component_part, normalize_stated=True),
            reference_designator=item.reference_designator,
            find_number=item.find_number,
            notes=item.notes,
            sourcing=line_sourcing,
            splice_group=line_splice_group,
            company_id=company_id,
        )
        db.add(bom_item)
        created_bom_items += 1

    if missing_parts:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Missing parts: {', '.join(missing_parts)}")

    # One audit row for the BOM with the items summarized (house pattern: the
    # WO import logs the parent and summarizes children in extra_data), before
    # the terminal commit so it persists atomically with the import.
    #
    # ``bom_identifier``, NOT the bare part number -- see the note on the same call in
    # ``import_bom_or_part``.
    audit.log_create(
        "bom",
        bom.id,
        bom_identifier(assembly_part.part_number, bom.revision),
        new_values=bom,
        extra_data={
            "source": "bom_import",
            "item_count": created_bom_items,
            "component_part_numbers": component_part_numbers,
        },
    )

    db.commit()

    return BOMImportResponse(
        document_type="bom",
        assembly_part_id=assembly_part.id,
        assembly_part_number=assembly_part.part_number,
        bom_id=bom_id,
        created_parts=created_parts,
        created_bom_items=created_bom_items,
        extraction_confidence="medium",
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Unit Setup (PR 4b)
# ---------------------------------------------------------------------------

PART_NUMBER_MAX_LENGTH = Part.__table__.c.part_number.type.length or 100
FIND_NUMBER_MAX_LENGTH = BOMItem.__table__.c.find_number.type.length or 20

# Stock items every unit shares: never numbered ``{drawing}-{find}`` (owner decision Q2,
# 2026-12-10 -- per-unit bolts would split stock and purchasing). They bind the part the line
# names, else a generated Werco number (reused when it already exists).
SHARED_STOCK_LINE_TYPES = frozenset({BOMLineType.HARDWARE.value, BOMLineType.CONSUMABLE.value})

UNIT_SETUP_AUDIT_SOURCE = "unit_setup"
UNIT_SETUP_AUDIT_UNAVAILABLE = "The audit record for the unit setup could not be saved; nothing was imported. Retry."


# A description the Werco generator recognizes nothing in. Its output for a part type is that
# type's no-detail number (hardware "HDW-HDW", consumable "CNS").
_UNRECOGNIZED_DESCRIPTION = "ZZZ"


def shared_werco_number(description: str, part_type: str) -> Optional[str]:
    """The generated Werco number a shared hardware / consumable line binds, or ``None``.

    ``None`` both when the generator returns nothing AND when it returns only the type's
    no-detail number: "SPRING" and "GROMMET" both come back ``HDW-HDW``, and binding every
    unrecognized hardware line to that one part would merge different items into one stock
    record -- worse than the duplicate a one-off number makes. Unit Setup refuses such a
    line 422 (Q2: give it a part number or pick an existing part).
    """
    generated = generate_werco_part_number(description, part_type)
    if not generated:
        return None
    if generated == generate_werco_part_number(_UNRECOGNIZED_DESCRIPTION, part_type):
        return None
    return generated


def normalize_import_revision(raw: Optional[str], *, field: str) -> str:
    """A revision label through the PR 1 rule (1-5 letters or digits, upper-cased; "0" valid).

    Delegates to ``part_revision_service.normalize_revision_label`` so the import and the
    revision door accept exactly the same labels; only the 422 text names the import field.
    """
    try:
        return normalize_revision_label(raw)
    except HTTPException as exc:
        raise HTTPException(
            status_code=422, detail=f"{field} must be 1-5 letters or digits (for example A or 0)."
        ) from exc


def unit_component_part_number(drawing_number: Optional[str], find_number: Optional[str]) -> str:
    """``{drawing}-{find #}``: a drawn unit component's part number (D5). Pure; 422 when unusable.

    Server-authoritative in Unit Setup's numbering mode -- any part number the client sent
    for such a line is ignored. Splice pieces fall out naturally (``TU-1000-A-29-1``).
    """
    drawing = (drawing_number or "").strip()
    find = (find_number or "").strip()
    if not drawing:
        raise HTTPException(
            status_code=422,
            detail="Numbering components from the drawing needs the assembly's drawing number (assembly.drawing_number).",
        )
    if not find:
        raise HTTPException(status_code=422, detail="Numbering components from the drawing needs a find number.")
    number = f"{drawing}-{find}"
    if len(number) > PART_NUMBER_MAX_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"Part number '{number}' is longer than {PART_NUMBER_MAX_LENGTH} characters.",
        )
    return number


@dataclass
class _UnitLine:
    position: int
    item: BOMImportItem
    label: str
    item_number: int
    find_number: Optional[str]
    description: str
    name: str
    line_type: str
    item_type: str
    part_type: str
    shared: bool
    requested_number: Optional[str]
    splice_group: Optional[str]
    customer_supplied: bool
    existing: Optional[Part] = None
    matched_alias: Optional[str] = None


@dataclass
class _UnitPlan:
    assembly_number: str
    assembly_revision: str
    component_revision: str
    drawing_number: Optional[str]
    customer_id: Optional[int]
    customer_name: Optional[str]
    existing_assembly: Optional[Part]
    existing_bom: Optional[BOM]
    lines: List[_UnitLine]
    reused: List[ReusedPart]
    conflicts: List[str]
    warnings: List[str]
    skipped_find_numbers: List[str]


def _normalized_sourcing(raw: Optional[str], *, label: str) -> str:
    """A stated sourcing as its canonical value ("" when blank), via the one sourcing normalizer."""
    return normalize_sourcing(raw, line_label=label) or ""


def _unit_item_type(item: BOMImportItem, *, shared: bool, label: str) -> str:
    """Stated item type (validated), else make -- or buy for a bought line (D1).

    The legacy importer defaults a blank item type to BUY, which on a drawing BOM with no
    make/buy column turns every cut/fab item into a purchased part. In Unit Setup a blank is
    MAKE unless the line is bought by its nature: shared hardware / consumables, a
    customer-supplied line, or a stated outsourced / customer-supplied sourcing.
    """
    stated = (item.item_type or "").strip().lower()
    if stated:
        if stated not in {BOMItemType.MAKE.value, BOMItemType.BUY.value, BOMItemType.PHANTOM.value}:
            raise HTTPException(
                status_code=422, detail=f"{label}: unknown item type '{item.item_type}' (use make, buy or phantom)."
            )
        return stated
    sourcing = _normalized_sourcing(item.sourcing, label=label)
    if (
        shared
        or item.customer_supplied
        or sourcing in {BOMSourcing.OUTSOURCED.value, BOMSourcing.CUSTOMER_SUPPLIED.value}
    ):
        return BOMItemType.BUY.value
    return BOMItemType.MAKE.value


def _live_or_deleted_part(db: Session, company_id: int, number: str) -> Optional[Part]:
    return db.query(Part).filter(Part.part_number == number, Part.company_id == company_id).first()


def _same_text(left: Optional[str], right: Optional[str]) -> bool:
    return (left or "").strip().upper() == (right or "").strip().upper()


def _bind_conflicts(
    part: Part, plan: _UnitPlan, *, label: str, revision: str, check_drawing: bool, warnings: List[str]
) -> Optional[str]:
    """Why binding ``part`` would mis-attribute it (-> 409), and the softer differences (-> warning).

    A mismatch is refused rather than warned (critic hazard C4): ``{drawing}-{find}`` may name
    a part hand-made earlier, created from a nest, or belonging to another customer's unit, and
    binding it silently would put one customer's part on another's BOM. An existing part is
    never re-pointed either way.
    """
    reasons: List[str] = []
    if plan.customer_id is not None:
        if part.customer_id is not None and part.customer_id != plan.customer_id:
            reasons.append(
                f"it is linked to customer '{part.customer_name or part.customer_id}', not '{plan.customer_name}'"
            )
        elif part.customer_id is None:
            warnings.append(
                f"{label}: existing part {part.part_number} is not linked to a customer; it was left unchanged."
            )
    if check_drawing and plan.drawing_number:
        if part.drawing_number and not _same_text(part.drawing_number, plan.drawing_number):
            reasons.append(f"its drawing number is '{part.drawing_number}', not '{plan.drawing_number}'")
        elif not part.drawing_number:
            warnings.append(f"{label}: existing part {part.part_number} has no drawing number; it was left unchanged.")
    if not _same_text(part.revision, revision):
        warnings.append(
            f"{label}: existing part {part.part_number} is at revision {part.revision or '?'}, not {revision}; "
            "it was reused unchanged (change it through the revision door)."
        )
    if not reasons:
        return None
    return f"{label}: existing part {part.part_number} cannot be reused for this unit -- " + " and ".join(reasons) + "."


def _existing_bom_for_reconcile(
    db: Session, assembly_part: Part, company_id: int, *, lock: bool, rollback: bool = True
) -> Optional[BOM]:
    """The assembly's BOM a reconcile may APPEND to: a live draft, else None (no BOM yet).

    The explicit released-BOM guard ``_reject_existing_bom``'s docstring points at: a
    deleted / inactive row keeps the importer's 400; anything but a draft is 409 naming the
    unrelease verb. Locked FOR UPDATE on commit so two re-runs cannot append the same find #.

    The part's ACTIVE live BOM is the one probed (``live_active_bom_first``): once a part holds
    a BOM per revision (migration 144), a re-run must never append to whichever row happens to
    come back first. With no active live row the first remaining one keeps today's 400.
    """
    if lock:
        # The assembly PART row first (PR 12a): part, then BOM, the canonical order every other
        # BOM writer takes (the copy verbs, activate, the ``PUT /bom/{id}`` rename). Without it
        # this path locked the BOM and could then UPDATE the part (``_promote_existing_part_to_assembly``)
        # -- a cycle against a rename or an activation. A column select: it only takes the lock and
        # leaves the identity map alone (``autoflush`` is off, so a refreshed instance could drop a
        # caller's unflushed change). PR 4d already holds this row; re-locking one's own row is a no-op.
        db.query(Part.id).filter(Part.id == assembly_part.id, Part.company_id == company_id).with_for_update().first()
    query = (
        db.query(BOM)
        .filter(BOM.part_id == assembly_part.id, BOM.company_id == company_id)
        .order_by(*live_active_bom_first())
    )
    if lock:
        query = query.with_for_update()
    bom = query.first()
    if bom is None:
        return None
    if bom.is_deleted or not bom.is_active:
        detail = _existing_bom_conflict_detail(
            assembly_part.part_number,
            bom_is_deleted=bool(bom.is_deleted),
            bom_is_active=bool(bom.is_active),
            retry="importing",
        )
        if rollback:
            db.rollback()
        raise HTTPException(status_code=400, detail=detail)
    if bom.status != "draft":
        bom_id, status_value = bom.id, bom.status
        if rollback:
            db.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                f"The BOM for '{assembly_part.part_number}' is {status_value}: a re-run only appends lines to a DRAFT "
                f"BOM. Unrelease it first (POST /bom/{bom_id}/unrelease), re-run, then release it again."
            ),
        )
    return bom


def _plan_unit_setup(
    payload: BOMImportCommitRequest, db: Session, company_id: int, *, lock: bool, rollback: bool = True
) -> _UnitPlan:
    """Validate a Unit Setup payload and resolve every part it names. READS ONLY.

    Shared by ``dry_run`` (returned as the plan) and the commit (which refuses 409 on any
    conflict before its first write), so what the wizard shows is what the commit does.
    ``rollback=False`` raises every refusal without rolling back (see :func:`plan_unit_setup`).
    """
    items = payload.items or []
    if not items:
        raise HTTPException(status_code=422, detail="Unit setup needs at least one BOM line.")
    assembly = payload.assembly
    drawing = _safe_part_number(assembly.drawing_number)
    assembly_number = _safe_part_number(assembly.part_number) or drawing
    if not assembly_number:
        raise HTTPException(
            status_code=422, detail="Unit setup needs the unit's part number or drawing number (assembly)."
        )
    if len(assembly_number) > PART_NUMBER_MAX_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"Part number '{assembly_number}' is longer than {PART_NUMBER_MAX_LENGTH} characters.",
        )
    if payload.number_components_from_drawing and not drawing:
        unit_component_part_number(drawing, "x")  # raises the missing-drawing 422
    assembly_revision = normalize_import_revision(assembly.revision or "A", field="assembly revision")
    component_revision = (
        normalize_import_revision(payload.component_revision, field="component_revision")
        if (payload.component_revision or "").strip()
        else assembly_revision
    )

    customer_id: Optional[int] = None
    customer_name: Optional[str] = None
    if assembly.customer_id is not None:
        link: Dict[str, Any] = {"customer_id": assembly.customer_id}
        apply_customer_link(db, company_id, link)  # 404 for a missing / foreign / removed customer
        customer_id, customer_name = link["customer_id"], link["customer_name"]

    plan = _UnitPlan(
        assembly_number=assembly_number,
        assembly_revision=assembly_revision,
        component_revision=component_revision,
        drawing_number=drawing,
        customer_id=customer_id,
        customer_name=customer_name,
        existing_assembly=None,
        existing_bom=None,
        lines=[],
        reused=[],
        conflicts=[],
        warnings=[],
        skipped_find_numbers=[],
    )

    seen_finds: Dict[str, str] = {}
    for position, item in enumerate(items, start=1):
        find = (item.find_number or "").strip() or None
        label = f"Line {position}" + (f" (find # {find})" if find else "")
        if find and len(find) > FIND_NUMBER_MAX_LENGTH:
            raise HTTPException(
                status_code=422, detail=f"{label}: find number is longer than {FIND_NUMBER_MAX_LENGTH} characters."
            )
        if find:
            folded = find.upper()
            if folded in seen_finds:
                raise HTTPException(
                    status_code=422,
                    detail=f"Find number '{find}' appears more than once ({seen_finds[folded]} and Line {position}).",
                )
            seen_finds[folded] = f"Line {position}"
        if payload.reconcile_existing_draft and not find:
            raise HTTPException(
                status_code=422, detail=f"{label}: a re-run matches lines by find number, so every line needs one."
            )
        description = (item.description or "").strip()
        name = (item.name or "").strip()
        # No keyword guessing at COMMIT in Unit Setup: the line type is what the review table
        # holds. The AI preview pre-fills it with a keyword guess, which the planner sees and can
        # change per row before committing; nothing here re-guesses behind that review.
        line_type = _coerce_line_type(item.line_type) if (item.line_type or "").strip() else BOMLineType.COMPONENT.value
        shared = line_type in SHARED_STOCK_LINE_TYPES
        sourcing = _normalized_sourcing(item.sourcing, label=label)
        # D7 + the sourcing rule: a stated customer-supplied sourcing IS the flag for a part this
        # import creates (an existing unflagged part still keeps the 422 at the line write).
        customer_supplied = bool(item.customer_supplied) or sourcing == BOMSourcing.CUSTOMER_SUPPLIED.value
        if shared and customer_supplied:
            # A shared Werco number (FST-..., an existing stock part) serves every customer;
            # flagging it customer-supplied would stop MRP demand for it on every job, shop-wide.
            raise HTTPException(
                status_code=422,
                detail=(
                    f"{label}: a {line_type} line uses a shared stock number and cannot be customer-supplied. "
                    "Make it a component line with its own part number if the customer furnishes it."
                ),
            )
        item_type = _unit_item_type(item, shared=shared, label=label)
        part_type = _infer_part_type(line_type, item_type, description or name)

        if payload.number_components_from_drawing and not shared:
            if not find:
                raise HTTPException(
                    status_code=422, detail=f"{label}: numbering components from the drawing needs a find number."
                )
            requested = unit_component_part_number(drawing, find)
        else:
            requested = _safe_part_number(item.part_number)
            if requested is None and shared:
                requested = shared_werco_number(description or name, part_type)
            if requested and len(requested) > PART_NUMBER_MAX_LENGTH:
                raise HTTPException(
                    status_code=422,
                    detail=f"{label}: part number '{requested}' is longer than {PART_NUMBER_MAX_LENGTH} characters.",
                )
            if requested is None and shared:
                # Q2: a one-off AUTO-<timestamp> number would mint a duplicate stock part on every
                # unit, splitting stock and purchasing -- the opposite of a shared number.
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"{label}: no specific Werco number could be generated from the description of "
                        f"this {line_type} line. Give it a part number or pick an existing part."
                    ),
                )
            if requested is None:
                plan.warnings.append(f"{label}: missing part number; generated automatically.")

        splice_group = item.splice_group
        if splice_group is None and find and not shared:
            splice_group = splice_prefix(find)

        plan.lines.append(
            _UnitLine(
                position=position,
                item=item,
                label=label,
                item_number=position * 10,
                find_number=find,
                description=description,
                name=name or description or requested or f"Item {find or position}",
                line_type=line_type,
                item_type=item_type,
                part_type=part_type,
                shared=shared,
                requested_number=requested,
                splice_group=splice_group,
                customer_supplied=customer_supplied,
            )
        )

    # The assembly part.
    existing_assembly = _live_or_deleted_part(db, company_id, assembly_number)
    if existing_assembly is not None and existing_assembly.is_deleted:
        _reject_deleted_part(db, assembly_number, rollback=rollback)
    plan.existing_assembly = existing_assembly
    if existing_assembly is not None:
        conflict = _bind_conflicts(
            existing_assembly,
            plan,
            label="Assembly",
            revision=assembly_revision,
            check_drawing=True,
            warnings=plan.warnings,
        )
        plan.reused.append(_reused(existing_assembly, assembly_number, role="assembly", conflict=conflict))
        if conflict:
            plan.conflicts.append(conflict)
        if payload.reconcile_existing_draft:
            plan.existing_bom = _existing_bom_for_reconcile(
                db, existing_assembly, company_id, lock=lock, rollback=rollback
            )
        else:
            _reject_existing_bom(db, existing_assembly, company_id, rollback=rollback)

    # Reconcile: lines already on the draft are reported and left alone; the rest append.
    if plan.existing_bom is not None:
        rows = (
            db.query(BOMItem)
            .filter(BOMItem.bom_id == plan.existing_bom.id, BOMItem.company_id == company_id)
            .order_by(BOMItem.item_number)
            .all()
        )
        on_bom = {(row.find_number or "").strip().upper(): row for row in rows if (row.find_number or "").strip()}
        component_numbers = {
            part.id: part.part_number
            for part in db.query(Part)
            .filter(Part.id.in_({row.component_part_id for row in rows} or {-1}), Part.company_id == company_id)
            .all()
        }
        next_item_number = max((row.item_number or 0 for row in rows), default=0)
        appended: List[_UnitLine] = []
        for line in plan.lines:
            current = on_bom.get((line.find_number or "").upper())
            if current is None:
                next_item_number += 10
                line.item_number = next_item_number
                appended.append(line)
                continue
            plan.skipped_find_numbers.append(line.find_number or "")
            on_line = component_numbers.get(current.component_part_id)
            if line.requested_number and on_line and not _same_text(on_line, line.requested_number):
                plan.warnings.append(
                    f"{line.label}: already on the BOM as {on_line}, not {line.requested_number}; the line was left "
                    "unchanged (edit it on the BOM)."
                )
            stated_qty = float(line.item.quantity or 1)
            if abs(float(current.quantity or 0) - stated_qty) > 1e-9:
                plan.warnings.append(
                    f"{line.label}: already on the BOM with quantity {current.quantity:g}, not {stated_qty:g}; the "
                    "line was left unchanged (edit it on the BOM)."
                )
        plan.lines = appended

    # Every existing part a line would bind.
    for line in plan.lines:
        if not line.requested_number:
            continue
        found = _live_or_deleted_part(db, company_id, line.requested_number)
        if found is not None and found.is_deleted:
            _reject_deleted_part(db, line.requested_number, rollback=rollback)
        if found is None:
            resolution = resolve_part_by_number(db, company_id, line.requested_number)
            if resolution is not None:
                found = resolution.part
                line.matched_alias = resolution.matched_alias
                if payload.dry_run and resolution.matched_alias:
                    plan.warnings.append(
                        f"{line.label}: '{resolution.matched_alias}' is a retired number for "
                        f"'{resolution.part.part_number}' -- the line will be bound to {resolution.part.part_number}."
                    )
        if found is None:
            continue
        line.existing = found
        # The commit pass warns through ``ensure_import_part``; the dry run says so up front.
        if payload.dry_run and found.is_active is not True:
            plan.warnings.append(inactive_component_warning(line.label, found))
        if line.customer_supplied and not found.customer_supplied:
            # D7 flags only a part this import CREATES; an existing part keeps the 422.
            assert_customer_supplied_consistent(BOMSourcing.CUSTOMER_SUPPLIED.value, found, line_label=line.label)
        conflict = None
        if not line.shared:
            conflict = _bind_conflicts(
                found,
                plan,
                label=line.label,
                revision=plan.component_revision,
                check_drawing=payload.number_components_from_drawing,
                warnings=plan.warnings,
            )
        plan.reused.append(
            _reused(
                found,
                line.requested_number,
                role="component",
                conflict=conflict,
                find=line.find_number,
                alias=line.matched_alias,
            )
        )
        if conflict:
            plan.conflicts.append(conflict)
    return plan


def _reused(
    part: Part,
    requested: str,
    *,
    role: str,
    conflict: Optional[str],
    find: Optional[str] = None,
    alias: Optional[str] = None,
) -> ReusedPart:
    return ReusedPart(
        find_number=find,
        role=role,
        requested_number=requested,
        part_id=part.id,
        part_number=part.part_number,
        revision=part.revision,
        customer_name=part.customer_name,
        drawing_number=part.drawing_number,
        customer_supplied=bool(part.customer_supplied),
        matched_alias=alias,
        conflict=conflict,
    )


def plan_unit_setup(
    payload: BOMImportCommitRequest, db: Session, company_id: int, *, lock: bool, rollback: bool = True
) -> _UnitPlan:
    """The Unit Setup plan: every validation and part resolution, READS ONLY (the seam PR 4d uses).

    ``lock`` takes the existing draft BOM ``FOR UPDATE`` (a commit). ``rollback=False`` raises
    every refusal without rolling back the session, for a caller that owns its transaction
    (the change-log workbook import plans several units inside one request and refuses as a
    whole). Hand the plan to :func:`apply_unit_setup`.
    """
    return _plan_unit_setup(payload, db, company_id, lock=lock, rollback=rollback)


def _commit_unit_setup(
    payload: BOMImportCommitRequest, db: Session, current_user: User, company_id: int, audit: AuditService
) -> BOMImportResponse:
    plan = _plan_unit_setup(payload, db, company_id, lock=not payload.dry_run)
    if payload.dry_run:
        existing = plan.existing_assembly
        db.rollback()  # releases nothing written -- a plan writes nothing -- but ends the read transaction
        return BOMImportResponse(
            document_type="bom",
            assembly_part_id=existing.id if existing is not None else None,
            assembly_part_number=plan.assembly_number,
            bom_id=plan.existing_bom.id if plan.existing_bom is not None else None,
            created_parts=0,
            created_bom_items=0,
            extraction_confidence="medium",
            warnings=plan.warnings,
            dry_run=True,
            unit_setup=True,
            reused_parts=plan.reused,
            skipped_find_numbers=plan.skipped_find_numbers,
        )
    return apply_unit_setup(payload, db, current_user, company_id, audit, plan=plan, commit=True)


def apply_unit_setup(
    payload: BOMImportCommitRequest,
    db: Session,
    current_user: User,
    company_id: int,
    audit: AuditService,
    *,
    plan: _UnitPlan,
    commit: bool = True,
) -> BOMImportResponse:
    """Write a :func:`plan_unit_setup` plan: the unit part, its BOM and the lines it is missing.

    ``commit=True`` (``POST /bom/import/commit``) holds its own ``required_audit``, rolls back on
    a refusal and commits. ``commit=False`` (PR 4d's workbook import) only flushes: it raises
    every refusal WITHOUT rolling back and writes its required audit rows into the caller's
    transaction, which the caller commits (or rolls back) inside its own ``required_audit``.
    A reconcile that appends no line writes no BOM audit row (a re-run that changed nothing
    leaves nothing on the chain).
    """
    rollback = commit
    if plan.conflicts:
        if rollback:
            db.rollback()
        raise HTTPException(status_code=409, detail=" ".join(plan.conflicts))

    warnings: List[str] = list(plan.warnings)
    audit_base = {
        "source": UNIT_SETUP_AUDIT_SOURCE,
        "assembly_part_number": plan.assembly_number,
        "drawing_number": plan.drawing_number,
    }
    created_parts = 0
    created_bom_items = 0
    component_part_numbers: List[str] = []
    missing_parts: List[str] = []

    with required_audit(db, UNIT_SETUP_AUDIT_UNAVAILABLE) if commit else nullcontext():
        assembly_part = plan.existing_assembly
        if assembly_part is not None:
            _promote_existing_part_to_assembly(
                db,
                assembly_part,
                doc_type="bom",
                company_id=company_id,
                audit=audit,
                warnings=warnings,
                required_extra={**audit_base, "role": "assembly"},
            )
        else:
            assembly_fields: Dict[str, Any] = {}
            if plan.customer_id is not None:
                assembly_fields = {"customer_id": plan.customer_id, "customer_name": plan.customer_name}
            assembly = payload.assembly
            assembly_part = Part(
                part_number=plan.assembly_number,
                revision=plan.assembly_revision,
                name=(assembly.name or assembly.description or plan.assembly_number).strip(),
                description=(assembly.description or assembly.name or "").strip(),
                part_type=PartType.ASSEMBLY.value,
                unit_of_measure=UnitOfMeasure.EACH.value,
                drawing_number=plan.drawing_number,
                created_by=current_user.id,
                company_id=company_id,
                **assembly_fields,
            )
            db.add(assembly_part)
            db.flush()
            created_parts += 1
            audit.log_required(
                AuditService.ACTIONS["CREATE"],
                "part",
                resource_id=assembly_part.id,
                resource_identifier=assembly_part.part_number,
                description=f"Created part: {assembly_part.part_number}",
                new_values=audit._model_to_dict(assembly_part),
                extra_data={**audit_base, "role": "assembly"},
            )

        bom = plan.existing_bom
        reconciling = bom is not None
        if bom is None:
            bom = BOM(
                part_id=assembly_part.id,
                revision=plan.assembly_revision,
                description=(payload.assembly.description or payload.assembly.name or "").strip(),
                status="draft",
                bom_type="standard",
                created_by=current_user.id,
                company_id=company_id,
            )
            db.add(bom)
            _flush_new_bom(db, assembly_part.part_number, retry="retrying the import", rollback=rollback)

        added_find_numbers: List[str] = []
        for line in plan.lines:
            component_part, missing, was_created = ensure_import_part(
                db,
                line.requested_number,
                line.name,
                line.description,
                line.part_type,
                None if line.shared else plan.drawing_number,
                line.item.unit_of_measure,
                payload.create_missing_parts,
                line.position,
                company_id=company_id,
                audit=audit,
                created_by=current_user.id,
                warnings=warnings,
                line_label=line.label,
                revision=None if line.shared else plan.component_revision,
                customer_id=None if line.shared else plan.customer_id,
                customer_supplied=line.customer_supplied,
                required_audit_extra={**audit_base, "find_number": line.find_number, "line_type": line.line_type},
                rollback=rollback,
            )
            if missing:
                missing_parts.append(missing)
                continue
            assert component_part is not None
            if was_created:
                created_parts += 1
            component_part_numbers.append(component_part.part_number)

            with _rollback_on_refusal(db, rollback=rollback):
                stated_sourcing = line.item.sourcing
                if not (stated_sourcing or "").strip() and line.customer_supplied:
                    stated_sourcing = BOMSourcing.CUSTOMER_SUPPLIED.value
                line_sourcing = resolve_line_sourcing(stated_sourcing, component_part, line_label=line.label)
                line_splice_group = normalize_splice_group(line.splice_group, line_label=line.label)
                validate_new_line(
                    sourcing=line_sourcing,
                    item_type=line.item_type,
                    splice_group=line_splice_group,
                    find_number=line.find_number,
                    component=component_part,
                    line_label=line.label,
                )

            quantity = float(line.item.quantity or 1)
            db.add(
                BOMItem(
                    bom_id=bom.id,
                    component_part_id=component_part.id,
                    item_number=line.item_number,
                    quantity=quantity if quantity > 0 else 1.0,
                    item_type=line.item_type,
                    line_type=line.line_type,
                    unit_of_measure=_resolve_line_uom(line.item.unit_of_measure, component_part, normalize_stated=True),
                    reference_designator=line.item.reference_designator,
                    find_number=line.find_number,
                    notes=line.item.notes,
                    sourcing=line_sourcing,
                    splice_group=line_splice_group,
                    company_id=company_id,
                )
            )
            created_bom_items += 1
            if line.find_number:
                added_find_numbers.append(line.find_number)

        if missing_parts:
            if rollback:
                db.rollback()
            raise HTTPException(status_code=400, detail=f"Missing parts: {', '.join(missing_parts)}")

        db.flush()
        identifier = bom_identifier(assembly_part.part_number, bom.revision)
        if reconciling:
            if created_bom_items:
                audit.log_required(
                    AuditService.ACTIONS["UPDATE"],
                    "bom",
                    resource_id=bom.id,
                    resource_identifier=identifier,
                    description=f"Unit setup re-run appended {created_bom_items} line(s) to {identifier}",
                    extra_data={
                        **audit_base,
                        "reconcile": True,
                        "added_find_numbers": added_find_numbers,
                        "skipped_find_numbers": plan.skipped_find_numbers,
                        "component_part_numbers": component_part_numbers,
                    },
                )
        else:
            audit.log_required(
                AuditService.ACTIONS["CREATE"],
                "bom",
                resource_id=bom.id,
                resource_identifier=identifier,
                description=f"Created bom: {identifier}",
                new_values=audit._model_to_dict(bom),
                extra_data={
                    **audit_base,
                    "item_count": created_bom_items,
                    "component_part_numbers": component_part_numbers,
                },
            )

    if commit:
        db.commit()
    return BOMImportResponse(
        document_type="bom",
        assembly_part_id=assembly_part.id,
        assembly_part_number=assembly_part.part_number,
        bom_id=bom.id,
        created_parts=created_parts,
        created_bom_items=created_bom_items,
        extraction_confidence="medium",
        warnings=warnings,
        unit_setup=True,
        reused_parts=plan.reused,
        skipped_find_numbers=plan.skipped_find_numbers,
    )


def _plan_legacy(payload: BOMImportCommitRequest, db: Session, company_id: int) -> BOMImportResponse:
    """``dry_run`` for a legacy payload: which client part numbers bind an existing part. Reads only."""
    assembly_number = _safe_part_number(payload.assembly.part_number) or _safe_part_number(
        payload.assembly.drawing_number
    )
    existing_assembly = _live_or_deleted_part(db, company_id, assembly_number) if assembly_number else None
    reused: List[ReusedPart] = []
    warnings: List[str] = []
    if existing_assembly is not None and not existing_assembly.is_deleted:
        reused.append(_reused(existing_assembly, assembly_number or "", role="assembly", conflict=None))
    # Label each line exactly as ``_commit_legacy`` will (its stated line number, else the
    # previous one + 10, starting at 10), so the dry run and the commit name the same row.
    next_line = 10
    for item in payload.items or []:
        item_number = int(item.line_number or next_line)
        next_line = item_number + 10
        line_label = f"Line {item_number}"
        number = _safe_part_number(item.part_number)
        if not number:
            continue
        found = _live_or_deleted_part(db, company_id, number)
        alias = None
        if found is not None and found.is_deleted:
            warnings.append(f"{line_label}: part '{number}' matches a deleted part; the import would be refused.")
            continue
        if found is None:
            resolution = resolve_part_by_number(db, company_id, number)
            if resolution is not None:
                found, alias = resolution.part, resolution.matched_alias
        if found is not None:
            if found.is_active is not True:
                warnings.append(inactive_component_warning(line_label, found))
            reused.append(_reused(found, number, role="component", conflict=None, find=item.find_number, alias=alias))
    db.rollback()
    return BOMImportResponse(
        document_type=(payload.document_type or ("bom" if payload.items else "part")).lower(),
        assembly_part_id=(
            existing_assembly.id if existing_assembly is not None and not existing_assembly.is_deleted else None
        ),
        assembly_part_number=assembly_number or "",
        warnings=warnings,
        dry_run=True,
        reused_parts=reused,
    )


def commit_bom_import(
    payload: BOMImportCommitRequest, db: Session, current_user: User, company_id: int, audit: AuditService
) -> BOMImportResponse:
    """THE commit behind ``POST /bom/import/commit``; dispatches on the payload's mode (module docstring)."""
    if payload.is_unit_setup:
        return _commit_unit_setup(payload, db, current_user, company_id, audit)
    if payload.dry_run:
        return _plan_legacy(payload, db, company_id)
    return _commit_legacy(payload, db, current_user, company_id, audit)
