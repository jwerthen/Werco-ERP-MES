"""Which parts are components of a live BOM.

A part referenced as ``bom_items.component_part_id`` on an active, non-deleted
BOM of the same company is a sub-assembly or other nested component. Laser nest
assembly pickers offer only the parts that are not in that set.
"""

from __future__ import annotations

from sqlalchemy.orm import Query, Session

from app.models.bom import BOM, BOMItem


def active_bom_component_part_ids(db: Session, company_id: int) -> Query:
    """``component_part_id`` values on this company's active, non-deleted BOMs."""
    return (
        db.query(BOMItem.component_part_id)
        .join(BOM, BOM.id == BOMItem.bom_id)
        .filter(
            BOM.company_id == company_id,
            BOM.is_active == True,  # noqa: E712
            # Invariant 3 — a soft-deleted BOM's retained lines must not keep a
            # part classified as a BOM component.
            BOM.is_deleted == False,  # noqa: E712
        )
    )


def part_is_component_of_active_bom(db: Session, company_id: int, part_id: int) -> bool:
    """True when ``part_id`` is a component of any live BOM of this company."""
    return (
        db.query(BOMItem.id)
        .join(BOM, BOM.id == BOMItem.bom_id)
        .filter(
            BOMItem.component_part_id == part_id,
            BOM.company_id == company_id,
            BOM.is_active == True,  # noqa: E712
            BOM.is_deleted == False,  # noqa: E712
        )
        .first()
        is not None
    )
