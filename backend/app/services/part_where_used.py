"""Live BOM where-used rows for one part.

Shared by ``GET /parts/{id}/where-used`` consumers and the deactivate gate so
retiring a part and listing its parents cannot disagree about what "used" means.
"""

from __future__ import annotations

from typing import List, Tuple

from sqlalchemy.orm import Session

from app.models.bom import BOM, BOMItem, representative_bom_ids
from app.models.part import Part


def live_where_used_rows(db: Session, company_id: int, part_id: int) -> List[Tuple[BOMItem, BOM, Part]]:
    rows = (
        db.query(BOMItem, BOM, Part)
        .join(BOM, BOMItem.bom_id == BOM.id)
        .join(Part, BOM.part_id == Part.id)
        .filter(
            BOMItem.component_part_id == part_id,
            BOMItem.company_id == company_id,
            BOM.company_id == company_id,
            BOM.is_deleted == False,  # noqa: E712
            Part.company_id == company_id,
            Part.is_deleted == False,  # noqa: E712
        )
        .all()
    )
    listed = representative_bom_ids(bom for _, bom, _ in rows)
    return [(item, bom, parent) for item, bom, parent in rows if bom.id in listed]


def live_where_used_parent_numbers(db: Session, company_id: int, part_id: int) -> List[str]:
    parents = []
    seen = set()
    for _, _, parent in live_where_used_rows(db, company_id, part_id):
        if parent.id in seen:
            continue
        seen.add(parent.id)
        parents.append(parent.part_number)
    parents.sort(key=str.upper)
    return parents
