"""Compare two BOM revisions of one part, line by line (Unit Change Log PR 7c, D18).

A PURE READ: it takes no ``AuditService`` and writes nothing. Both BOMs are resolved
tenant-scoped and live; a BOM of another company is the same 404 as one that does not exist.

How lines are paired (``bom_items.find_number`` is nullable and not unique within a BOM):

1. The KEY of a line is its find # trimmed and upper-cased, or, when the find # is blank, its
   ``item_number``. The two kinds never meet: find # ``10`` and item ``10`` are different keys.
2. A key held by exactly one line on each side pairs those two lines (``changed`` or
   ``unchanged``; a different component on the same find # is a ``changed`` row).
3. A key on one side only is ``added`` / ``removed``.
4. A key that repeats on either side is split by component. A component held by exactly one
   line on each side pairs; what is left over is ``added`` / ``removed`` only when it is left
   over on ONE side. When lines are left over on BOTH sides the compare cannot tell which
   became which, so they go to ``unmatched`` together -- never paired silently.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.bom import BOM, BOMItem
from app.models.part import Part
from app.schemas.bom import (
    BOMCompareLine,
    BOMCompareResponse,
    BOMCompareRow,
    BOMCompareSide,
    BOMCompareSummary,
    BOMCompareUnmatched,
)

BOM_NOT_FOUND_DETAIL = "BOM not found"
SAME_BOM_DETAIL = "Choose two different BOMs to compare."
DIFFERENT_PART_DETAIL = "Both BOMs must belong to the same part to be compared."

# (response field name, BOMCompareLine attribute) in display order.
COMPARED_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("component", "component_part_id"),
    ("quantity", "quantity"),
    ("unit_of_measure", "unit_of_measure"),
    ("sourcing", "sourcing"),
    ("splice_group", "splice_group"),
    ("item_type", "item_type"),
    ("line_type", "line_type"),
    ("reference_designator", "reference_designator"),
    ("is_optional", "is_optional"),
)
QUANTITY_TOLERANCE = 1e-9

REASON_DUPLICATE_KEY = "The key repeats and the component does not tell the lines apart."

_WHITESPACE = re.compile(r"\s+")
_NATURAL = re.compile(r"(\d+)")

LineKey = Tuple[str, str]  # ("find" | "item", normalized value)


def _text(value: Any) -> Optional[str]:
    raw = getattr(value, "value", value)
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def normalize_find_number(value: Optional[str]) -> Optional[str]:
    """Trimmed, inner whitespace collapsed, upper-cased; ``None`` when blank."""
    text = _WHITESPACE.sub(" ", (value or "").strip())
    return text.upper() or None


def line_key(item: BOMItem) -> LineKey:
    find = normalize_find_number(item.find_number)
    if find is not None:
        return ("find", find)
    return ("item", str(item.item_number))


def _key_label(key: LineKey) -> str:
    kind, value = key
    return f"Find # {value}" if kind == "find" else f"Item {value}"


def _natural(value: str) -> Tuple[Any, ...]:
    return tuple(int(part) if part.isdigit() else part for part in _NATURAL.split(value))


def _live_bom_or_404(db: Session, company_id: int, bom_id: int) -> BOM:
    bom = tenant_query(db, BOM, company_id).filter(BOM.id == bom_id, BOM.is_deleted == False).first()  # noqa: E712
    if bom is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=BOM_NOT_FOUND_DETAIL)
    return bom


def _items(db: Session, company_id: int, bom: BOM) -> List[BOMItem]:
    return (
        tenant_query(db, BOMItem, company_id)
        .filter(BOMItem.bom_id == bom.id)
        .order_by(BOMItem.item_number, BOMItem.id)
        .all()
    )


def _components(db: Session, company_id: int, items: Iterable[BOMItem]) -> Dict[int, Part]:
    ids = sorted({int(item.component_part_id) for item in items if item.component_part_id})
    if not ids:
        return {}
    return {part.id: part for part in tenant_query(db, Part, company_id).filter(Part.id.in_(ids)).all()}


def _line(item: BOMItem, components: Dict[int, Part]) -> BOMCompareLine:
    component = components.get(item.component_part_id)
    return BOMCompareLine(
        bom_item_id=item.id,
        item_number=item.item_number,
        find_number=_text(item.find_number),
        component_part_id=item.component_part_id,
        component_part_number=component.part_number if component is not None else None,
        component_revision=component.revision if component is not None else None,
        component_name=component.name if component is not None else None,
        quantity=float(item.quantity or 0),
        unit_of_measure=_text(item.unit_of_measure),
        item_type=_text(item.item_type),
        line_type=_text(item.line_type),
        sourcing=_text(item.sourcing),
        splice_group=_text(item.splice_group),
        reference_designator=_text(item.reference_designator),
        is_optional=bool(item.is_optional),
    )


def changed_fields(before: BOMCompareLine, after: BOMCompareLine) -> List[str]:
    changed: List[str] = []
    for name, attribute in COMPARED_FIELDS:
        left = getattr(before, attribute)
        right = getattr(after, attribute)
        if attribute == "quantity":
            if abs(float(left) - float(right)) > QUANTITY_TOLERANCE:
                changed.append(name)
        elif attribute in ("unit_of_measure", "sourcing", "item_type", "line_type"):
            if (left or "").lower() != (right or "").lower():
                changed.append(name)
        elif left != right:
            changed.append(name)
    return changed


def _pair(key: LineKey, basis: str, before: BOMCompareLine, after: BOMCompareLine) -> BOMCompareRow:
    fields = changed_fields(before, after)
    return BOMCompareRow(
        key=_key_label(key),
        match_basis=basis,
        status="changed" if fields else "unchanged",
        from_line=before,
        to_line=after,
        changed_fields=fields,
    )


def _one_side(key: LineKey, basis: str, line: BOMCompareLine, *, added: bool) -> BOMCompareRow:
    return BOMCompareRow(
        key=_key_label(key),
        match_basis=basis,
        status="added" if added else "removed",
        from_line=None if added else line,
        to_line=line if added else None,
    )


def diff_lines(
    before: Sequence[BOMCompareLine], after: Sequence[BOMCompareLine], keys: Dict[int, LineKey]
) -> Tuple[List[BOMCompareRow], List[BOMCompareUnmatched]]:
    """Pure: pair ``before`` (from) with ``after`` (to) lines. ``keys`` maps ``bom_item_id`` to its key."""
    left: Dict[LineKey, List[BOMCompareLine]] = defaultdict(list)
    right: Dict[LineKey, List[BOMCompareLine]] = defaultdict(list)
    for line in before:
        left[keys[line.bom_item_id]].append(line)
    for line in after:
        right[keys[line.bom_item_id]].append(line)

    rows: List[BOMCompareRow] = []
    unmatched: List[BOMCompareUnmatched] = []
    for key in set(left) | set(right):
        lefts, rights = left.get(key, []), right.get(key, [])
        basis = "find_number" if key[0] == "find" else "item_number"
        if not lefts or not rights:
            rows.extend(_one_side(key, basis, line, added=not lefts) for line in (rights or lefts))
            continue
        if len(lefts) == 1 and len(rights) == 1:
            rows.append(_pair(key, basis, lefts[0], rights[0]))
            continue

        # The key repeats: split by component.
        by_component_left: Dict[int, List[BOMCompareLine]] = defaultdict(list)
        by_component_right: Dict[int, List[BOMCompareLine]] = defaultdict(list)
        for line in lefts:
            by_component_left[line.component_part_id].append(line)
        for line in rights:
            by_component_right[line.component_part_id].append(line)
        left_over: List[BOMCompareLine] = []
        right_over: List[BOMCompareLine] = []
        paired: List[BOMCompareRow] = []
        for component in sorted(set(by_component_left) | set(by_component_right)):
            component_lefts = by_component_left.get(component, [])
            component_rights = by_component_right.get(component, [])
            if len(component_lefts) == 1 and len(component_rights) == 1:
                paired.append(_pair(key, basis + "+component", component_lefts[0], component_rights[0]))
            else:
                left_over.extend(component_lefts)
                right_over.extend(component_rights)
        rows.extend(paired)
        if left_over and right_over:
            unmatched.append(
                BOMCompareUnmatched(
                    key=_key_label(key),
                    reason=REASON_DUPLICATE_KEY,
                    from_lines=sorted(left_over, key=lambda line: (line.item_number or 0, line.bom_item_id)),
                    to_lines=sorted(right_over, key=lambda line: (line.item_number or 0, line.bom_item_id)),
                )
            )
        else:
            # Left over on one side at most: those lines really are added (or removed).
            rows.extend(_one_side(key, basis + "+component", line, added=True) for line in right_over)
            rows.extend(_one_side(key, basis + "+component", line, added=False) for line in left_over)

    def order(row: BOMCompareRow) -> Tuple[Any, ...]:
        anchor = row.to_line or row.from_line
        assert anchor is not None
        return (anchor.item_number or 0, _natural(row.key), anchor.bom_item_id, row.from_line is None)

    rows.sort(key=order)
    unmatched.sort(key=lambda group: _natural(group.key))
    return rows, unmatched


def _side(bom: BOM, line_count: int) -> BOMCompareSide:
    return BOMCompareSide(
        bom_id=bom.id,
        revision=bom.revision,
        status=bom.status,
        is_active=bool(bom.is_active),
        line_count=line_count,
    )


def compare_boms(db: Session, company_id: int, *, from_bom_id: int, to_bom_id: int) -> BOMCompareResponse:
    """Two live BOMs of one part in ``company_id``, compared. 404 unknown / other company; 422 otherwise."""
    if from_bom_id == to_bom_id:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=SAME_BOM_DETAIL)
    from_bom = _live_bom_or_404(db, company_id, from_bom_id)
    to_bom = _live_bom_or_404(db, company_id, to_bom_id)
    if from_bom.part_id != to_bom.part_id:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=DIFFERENT_PART_DETAIL)

    from_items = _items(db, company_id, from_bom)
    to_items = _items(db, company_id, to_bom)
    components = _components(db, company_id, [*from_items, *to_items])
    keys = {item.id: line_key(item) for item in [*from_items, *to_items]}
    rows, unmatched = diff_lines(
        [_line(item, components) for item in from_items], [_line(item, components) for item in to_items], keys
    )

    counts: Dict[str, int] = defaultdict(int)
    for row in rows:
        counts[row.status] += 1
    summary = BOMCompareSummary(
        added=counts["added"],
        removed=counts["removed"],
        changed=counts["changed"],
        unchanged=counts["unchanged"],
        unmatched_from=sum(len(group.from_lines) for group in unmatched),
        unmatched_to=sum(len(group.to_lines) for group in unmatched),
    )
    part = tenant_query(db, Part, company_id).filter(Part.id == from_bom.part_id).first()
    return BOMCompareResponse(
        part_id=from_bom.part_id,
        part_number=part.part_number if part is not None else None,
        from_bom=_side(from_bom, len(from_items)),
        to_bom=_side(to_bom, len(to_items)),
        summary=summary,
        rows=rows,
        unmatched=unmatched,
    )
