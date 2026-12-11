"""One BOM revision's lines as flat export rows (Unit Change Log PR 7c, ``GET /exports/bom/export``).

A pure read, tenant-scoped: the BOM is chosen by id, or by part + revision label, or (part alone)
the part's active BOM. Components resolve tenant-scoped, never through ``BOMItem.component_part``.
The rows go through ``export_service.generate_csv`` / ``generate_excel``, which write every cell
through ``services/export_safety.py``. No column is a datetime.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.bom import BOM, BOMItem
from app.models.part import Part

BOM_EXPORT_COLUMNS: List[str] = [
    "part_number",
    "bom_revision",
    "bom_status",
    "bom_is_active",
    "item_number",
    "find_number",
    "splice_group",
    "component_part_number",
    "component_revision",
    "component_name",
    "quantity",
    "unit_of_measure",
    "item_type",
    "line_type",
    "sourcing",
    "reference_designator",
    "is_optional",
    "scrap_factor",
    "notes",
]

CHOOSE_ONE_DETAIL = "Give a bom_id, or a part_id (with an optional revision) -- not both."
NO_BOM_DETAIL = "BOM not found"
AMBIGUOUS_REVISION_DETAIL = "More than one BOM of this part matches that revision; export it by bom_id."


def _text(value: Any) -> str:
    raw = getattr(value, "value", value)
    return "" if raw is None else str(raw)


def resolve_export_bom(
    db: Session, company_id: int, *, bom_id: Optional[int], part_id: Optional[int], revision: Optional[str]
) -> BOM:
    """The live BOM the export means. 422 for a malformed choice, 404 when nothing matches."""
    if (bom_id is None) == (part_id is None) or (bom_id is not None and revision):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=CHOOSE_ONE_DETAIL)
    query = tenant_query(db, BOM, company_id).filter(BOM.is_deleted == False)  # noqa: E712
    if bom_id is not None:
        bom = query.filter(BOM.id == bom_id).first()
    else:
        query = query.filter(BOM.part_id == part_id)
        label = (revision or "").strip().upper()
        if label:
            matches = query.filter(func.upper(func.trim(BOM.revision)) == label).limit(2).all()
            if len(matches) > 1:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=AMBIGUOUS_REVISION_DETAIL)
            bom = matches[0] if matches else None
        else:
            bom = query.filter(BOM.is_active == True).first()  # noqa: E712
    if bom is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NO_BOM_DETAIL)
    return bom


def bom_export_rows(db: Session, company_id: int, bom: BOM) -> Tuple[Optional[Part], List[Dict[str, Any]]]:
    """``(assembly part, one row per line)`` for ``bom``, every column of :data:`BOM_EXPORT_COLUMNS`."""
    part = tenant_query(db, Part, company_id).filter(Part.id == bom.part_id).first()
    items = (
        tenant_query(db, BOMItem, company_id)
        .filter(BOMItem.bom_id == bom.id)
        .order_by(BOMItem.item_number, BOMItem.id)
        .all()
    )
    component_ids = sorted({item.component_part_id for item in items if item.component_part_id})
    components = (
        {row.id: row for row in tenant_query(db, Part, company_id).filter(Part.id.in_(component_ids)).all()}
        if component_ids
        else {}
    )
    rows: List[Dict[str, Any]] = []
    for item in items:
        component = components.get(item.component_part_id)
        rows.append(
            {
                "part_number": part.part_number if part is not None else "",
                "bom_revision": bom.revision or "",
                "bom_status": bom.status or "",
                "bom_is_active": bool(bom.is_active),
                "item_number": item.item_number,
                "find_number": item.find_number or "",
                "splice_group": item.splice_group or "",
                "component_part_number": component.part_number if component is not None else "",
                "component_revision": (component.revision or "") if component is not None else "",
                "component_name": component.name if component is not None else "",
                "quantity": float(item.quantity or 0),
                "unit_of_measure": _text(item.unit_of_measure),
                "item_type": _text(item.item_type),
                "line_type": _text(item.line_type),
                "sourcing": _text(item.sourcing),
                "reference_designator": item.reference_designator or "",
                "is_optional": bool(item.is_optional),
                "scrap_factor": float(item.scrap_factor or 0),
                "notes": item.notes or "",
            }
        )
    return part, rows
