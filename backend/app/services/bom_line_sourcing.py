"""BOM-line sourcing and splice-group rules (migration 139).

The ONE place every BOM-line write path (single add, BOM-with-lines create, line update, and
both importers) resolves and validates ``bom_items.sourcing`` / ``bom_items.splice_group``.

Rules, all refusals 422 naming the component part:

* ``customer_supplied`` sourcing <-> ``Part.customer_supplied``, BOTH ways: a line whose
  component is flagged customer-supplied must say ``customer_supplied``, and a line that says
  ``customer_supplied`` must name a part flagged so. A STATED value is never rewritten.
* ``outsourced`` (bought finished) requires ``item_type = 'buy'``.
* ``splice_group``, when set, must equal the line's find number up to its first ``-``
  (``'27'`` for find # ``27-3``). It is a display grouping on a flat BOM, not a hierarchy.

Unstated sourcing on a NEW line resolves from the component part, the same way an unstated
unit of measure inherits the component's (``bom.py::_resolve_line_uom``): ``customer_supplied``
when the part is flagged customer-supplied, else ``in_house``. That is the default for a value
nobody gave, not a rewrite of one somebody did; without it every add / import of a
customer-supplied part that omitted the column would be refused by the rule above.

Existing rows are never re-validated wholesale: an update checks a rule only when it changes a
field that rule reads, so restating a pre-139 line (every one reads ``in_house``) still saves.
MRP does not read ``sourcing`` (it honours ``Part.customer_supplied``); that is a follow-up.
"""

from typing import Any, Optional

from fastapi import HTTPException

from app.models.bom import BOMItemType, BOMSourcing
from app.models.part import Part

SPLICE_GROUP_MAX_LENGTH = 20

_SOURCING_VALUES = {member.value for member in BOMSourcing}


def _enum_value(value: Any) -> Optional[str]:
    if value is None:
        return None
    return str(getattr(value, "value", value))


def _part_label(component: Optional[Part], component_part_id: Optional[int] = None) -> str:
    if component is not None and component.part_number:
        return f"part {component.part_number}"
    if component is not None:
        return f"part id {component.id}"
    return f"part id {component_part_id}" if component_part_id is not None else "this component"


def normalize_sourcing(value: Any, *, line_label: Optional[str] = None) -> Optional[str]:
    """A stated sourcing value as its canonical string, ``None`` when blank / unstated.

    Accepts the enum, its value, or a spreadsheet spelling (``"Customer Supplied"``,
    ``"in-house"``). Anything else is 422 naming the value, never silently defaulted.
    """
    raw = _enum_value(value)
    if raw is None:
        return None
    slug = "_".join(raw.strip().lower().replace("-", " ").split())
    if not slug:
        return None
    slug = {"inhouse": BOMSourcing.IN_HOUSE.value, "customer_furnished": BOMSourcing.CUSTOMER_SUPPLIED.value}.get(
        slug, slug
    )
    if slug not in _SOURCING_VALUES:
        where = f"{line_label}: " if line_label else ""
        allowed = ", ".join(sorted(_SOURCING_VALUES))
        raise HTTPException(status_code=422, detail=f"{where}unknown sourcing '{raw.strip()}' (use one of {allowed}).")
    return slug


def normalize_splice_group(value: Any, *, line_label: Optional[str] = None) -> Optional[str]:
    """Trimmed splice group, ``None`` when blank. Longer than the column is 422."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > SPLICE_GROUP_MAX_LENGTH:
        where = f"{line_label}: " if line_label else ""
        raise HTTPException(
            status_code=422, detail=f"{where}splice group is longer than {SPLICE_GROUP_MAX_LENGTH} characters."
        )
    return text


def default_line_sourcing(component: Optional[Part]) -> str:
    """The sourcing an unstated NEW line gets: mirrors the component's customer-supplied flag."""
    if component is not None and bool(getattr(component, "customer_supplied", False)):
        return BOMSourcing.CUSTOMER_SUPPLIED.value
    return BOMSourcing.IN_HOUSE.value


def resolve_line_sourcing(stated: Any, component: Optional[Part], *, line_label: Optional[str] = None) -> str:
    """Stated sourcing (validated) or, when unstated, ``default_line_sourcing``."""
    normalized = normalize_sourcing(stated, line_label=line_label)
    return normalized if normalized is not None else default_line_sourcing(component)


def assert_customer_supplied_consistent(
    sourcing: str,
    component: Optional[Part],
    *,
    component_part_id: Optional[int] = None,
    line_label: Optional[str] = None,
) -> None:
    """``customer_supplied`` sourcing and ``Part.customer_supplied`` must agree, both ways."""
    part_flag = bool(getattr(component, "customer_supplied", False)) if component is not None else False
    line_flag = sourcing == BOMSourcing.CUSTOMER_SUPPLIED.value
    if part_flag == line_flag:
        return
    label = _part_label(component, component_part_id)
    where = f"{line_label}: " if line_label else ""
    if part_flag:
        detail = (
            f"{where}{label} is customer-supplied, so its BOM line must have sourcing 'customer_supplied' "
            f"(got '{sourcing}')."
        )
    else:
        detail = (
            f"{where}{label} is not flagged customer-supplied, so its BOM line cannot have sourcing "
            "'customer_supplied'. Flag the part customer-supplied first, or choose another sourcing."
        )
    raise HTTPException(status_code=422, detail=detail)


def assert_outsourced_is_buy(
    sourcing: str,
    item_type: Any,
    component: Optional[Part],
    *,
    component_part_id: Optional[int] = None,
    line_label: Optional[str] = None,
) -> None:
    """``outsourced`` means bought finished, so the line must be ``item_type = 'buy'``."""
    if sourcing != BOMSourcing.OUTSOURCED.value:
        return
    item_type_value = (_enum_value(item_type) or "").lower()
    if item_type_value == BOMItemType.BUY.value:
        return
    where = f"{line_label}: " if line_label else ""
    raise HTTPException(
        status_code=422,
        detail=(
            f"{where}the BOM line for {_part_label(component, component_part_id)} is sourced 'outsourced' "
            f"(bought finished), which requires item type 'buy' (got '{item_type_value or 'none'}')."
        ),
    )


def splice_prefix(find_number: Optional[str]) -> Optional[str]:
    """The find number up to its first ``-``, or ``None`` when it has no ``-``."""
    if find_number is None:
        return None
    text = str(find_number).strip()
    if "-" not in text:
        return None
    prefix = text.split("-", 1)[0].strip()
    return prefix or None


def assert_splice_group_matches(
    splice_group: Optional[str],
    find_number: Optional[str],
    component: Optional[Part],
    *,
    component_part_id: Optional[int] = None,
    line_label: Optional[str] = None,
) -> None:
    """A set ``splice_group`` must equal the find number's prefix before its first ``-``."""
    if splice_group is None:
        return
    prefix = splice_prefix(find_number)
    if prefix is not None and prefix == splice_group:
        return
    where = f"{line_label}: " if line_label else ""
    shown_find = (str(find_number).strip() if find_number is not None else "") or "none"
    raise HTTPException(
        status_code=422,
        detail=(
            f"{where}splice group '{splice_group}' on the BOM line for {_part_label(component, component_part_id)} "
            f"must equal its find number's prefix before the first '-' (find number '{shown_find}'); "
            f"for example splice group '27' goes with find numbers 27-1, 27-2."
        ),
    )


def validate_new_line(
    *,
    sourcing: str,
    item_type: Any,
    splice_group: Optional[str],
    find_number: Optional[str],
    component: Optional[Part],
    component_part_id: Optional[int] = None,
    line_label: Optional[str] = None,
) -> None:
    """Every rule, for a line being created."""
    assert_customer_supplied_consistent(sourcing, component, component_part_id=component_part_id, line_label=line_label)
    assert_outsourced_is_buy(sourcing, item_type, component, component_part_id=component_part_id, line_label=line_label)
    assert_splice_group_matches(
        splice_group, find_number, component, component_part_id=component_part_id, line_label=line_label
    )
