"""Propose which unit BOM line each nest parts-table row cuts. Reads only; writes nothing.

Two steps, both deliberately narrow (plan decisions D5 / D15):

1. **The unit.** A nest report's ``Job`` is ``<unit drawing #>-<job suffix>``. The unit is the
   live part whose ``drawing_number`` is the LONGEST prefix of the job followed by ``-``. The
   suffix pattern is never hard-coded. No candidate, or several of equal length, means no unit:
   the planner picks one (``unit_part_id``), and the matcher never guesses between them.
2. **Each row.** The row's find number is looked up on that unit's live BOM by exact
   ``find_number`` (trimmed, upper-cased). ONLY an exact, unique hit on a row whose find number
   is not possibly truncated is ``proposed``. Everything else is ``unmatched`` and carries the
   ``candidates`` a planner can pick from:

   * two BOM lines with that find number (the database does not enforce uniqueness): ``ambiguous``;
   * a bare ``27`` against splice pieces ``27-1`` .. ``27-4``: ``splice_pieces`` -- the pieces are
     offered, never one picked;
   * a reference cut at the print width whose find token runs to its end: ``maybe_truncated``
     (``ITEM 12`` cut to ``ITEM 1`` must never auto-match find 1);
   * no find number, or none on the BOM: no candidates.

   A matched line that is hardware or customer-supplied is still proposed (it is an exact hit),
   but flagged ``not_laser_cut`` so the planner looks twice. Nothing is ever matched by part
   number or description.

The quantity cross-check is advisory (an amber warning, never a block). ``Total`` is the whole
job's count, repeated on every nest that cuts the part, so the check runs once per job per part:
``Total / units`` against the BOM line's quantity per unit -- and only when the planner typed the
unit count (``units``); blank skips it (owner decision Q2). Two nests of one job printing
different Totals for one part also warn.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import func, literal
from sqlalchemy.orm import Session, joinedload

from app.models.bom import BOM, BOMItem, BOMLineType, BOMSourcing
from app.models.laser_nest_part import NestPartStatus
from app.models.part import Part
from app.services.laser_nest_parts_table import FLAG_TRUNCATED, NestPartRow

REASON_NO_FIND = "no_find_number"
REASON_NOT_ON_BOM = "not_on_bom"
REASON_AMBIGUOUS = "ambiguous"
REASON_SPLICE = "splice_pieces"
REASON_TRUNCATED = "maybe_truncated"
REASON_NO_UNIT = "no_unit"
FLAG_NOT_LASER_CUT = "not_laser_cut"
MAX_CANDIDATES = 12


def _key(value: Optional[str]) -> str:
    return (value or "").strip().upper()


# --------------------------------------------------------------------------- #
# Reads (tenant-scoped)
# --------------------------------------------------------------------------- #
def unit_candidates_for_job(db: Session, company_id: int, job: Optional[str]) -> List[Part]:
    """Live parts whose ``drawing_number`` + ``-`` is the LONGEST prefix of ``job``. Usually one."""
    job_key = _key(job)
    if not job_key:
        return []
    drawing = func.upper(func.trim(Part.drawing_number))
    rows = (
        db.query(Part)
        .filter(
            Part.company_id == company_id,
            Part.is_deleted == False,  # noqa: E712 - a retired drawing names no unit
            Part.drawing_number.isnot(None),
            func.length(func.trim(Part.drawing_number)) > 0,
            func.substr(literal(job_key), 1, func.length(drawing) + 1) == drawing.concat("-"),
        )
        .all()
    )
    if not rows:
        return []
    longest = max(len(_key(part.drawing_number)) for part in rows)
    return sorted((part for part in rows if len(_key(part.drawing_number)) == longest), key=lambda part: part.id)


def resolve_unit(db: Session, company_id: int, unit_part_id: int) -> Optional[Part]:
    return (
        db.query(Part)
        .filter(Part.company_id == company_id, Part.id == unit_part_id, Part.is_deleted == False)  # noqa: E712
        .first()
    )


def unit_bom_lines(db: Session, company_id: int, unit_part_id: Optional[int]) -> List[BOMItem]:
    """The unit's live BOM lines, components loaded. Empty when the unit has no live BOM."""
    if unit_part_id is None:
        return []
    bom = (
        db.query(BOM)
        .filter(BOM.company_id == company_id, BOM.part_id == unit_part_id, BOM.is_deleted == False)  # noqa: E712
        .first()
    )
    if bom is None:
        return []
    return (
        db.query(BOMItem)
        .options(joinedload(BOMItem.component_part))
        .filter(BOMItem.company_id == company_id, BOMItem.bom_id == bom.id)
        .order_by(BOMItem.item_number, BOMItem.id)
        .all()
    )


# --------------------------------------------------------------------------- #
# Pure matching
# --------------------------------------------------------------------------- #
def _live_component(line: BOMItem) -> Optional[Part]:
    part = line.component_part
    if part is None or getattr(part, "is_deleted", False):
        return None
    return part


def _not_laser_cut(line: BOMItem) -> bool:
    part = line.component_part
    return (
        _key(line.line_type) == BOMLineType.HARDWARE.value.upper()
        or _key(line.sourcing) in (BOMSourcing.CUSTOMER_SUPPLIED.value.upper(), BOMSourcing.OUTSOURCED.value.upper())
        or bool(getattr(part, "customer_supplied", False))
    )


def candidate_dict(line: BOMItem) -> Dict[str, Any]:
    part = line.component_part
    return {
        "bom_item_id": line.id,
        "part_id": line.component_part_id,
        "part_number": getattr(part, "part_number", None),
        "part_name": getattr(part, "name", None),
        "find_number": line.find_number,
        "quantity_per_unit": float(line.quantity) if line.quantity is not None else None,
        "not_laser_cut": _not_laser_cut(line),
    }


@dataclass
class RowMatch:
    row_index: int
    find_number: Optional[str]
    status: str  # NestPartStatus value: proposed / unmatched
    part_id: Optional[int] = None
    bom_item_id: Optional[int] = None
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    reason: Optional[str] = None
    flags: List[str] = field(default_factory=list)
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    quantity_per_unit: Optional[float] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "row_index": self.row_index,
            "find_number": self.find_number,
            "status": self.status,
            "part_id": self.part_id,
            "bom_item_id": self.bom_item_id,
            "part_number": self.part_number,
            "part_name": self.part_name,
            "reason": self.reason,
            "flags": list(self.flags),
            "candidates": list(self.candidates),
        }


def match_row(row: NestPartRow, lines: Sequence[BOMItem], *, has_unit: bool) -> RowMatch:
    """One row against one unit's BOM lines. Pure."""
    match = RowMatch(row_index=row.row_index, find_number=row.find_number, status=NestPartStatus.UNMATCHED.value)
    match.flags = list(row.flags)
    if not has_unit:
        match.reason = REASON_NO_UNIT
        return match
    if row.find_number is None:
        match.reason = REASON_NO_FIND
        return match
    key = _key(row.find_number)
    exact = [line for line in lines if _key(line.find_number) == key and _live_component(line) is not None]
    if len(exact) == 1:
        line = exact[0]
        if FLAG_TRUNCATED in row.flags:
            match.reason = REASON_TRUNCATED
            match.candidates = [candidate_dict(line)]
            return match
        part = line.component_part
        match.status = NestPartStatus.PROPOSED.value
        match.part_id = line.component_part_id
        match.bom_item_id = line.id
        match.part_number = part.part_number
        match.part_name = part.name
        match.quantity_per_unit = float(line.quantity) if line.quantity is not None else None
        if _not_laser_cut(line):
            match.flags.append(FLAG_NOT_LASER_CUT)
        return match
    if len(exact) > 1:
        match.reason = REASON_AMBIGUOUS
        match.candidates = [candidate_dict(line) for line in exact[:MAX_CANDIDATES]]
        return match
    pieces = [
        line
        for line in lines
        if _live_component(line) is not None
        and (_key(line.splice_group) == key or _key(line.find_number).startswith(key + "-"))
    ]
    if pieces:
        match.reason = REASON_SPLICE
        match.candidates = [candidate_dict(line) for line in pieces[:MAX_CANDIDATES]]
        return match
    match.reason = REASON_TRUNCATED if FLAG_TRUNCATED in row.flags else REASON_NOT_ON_BOM
    return match


def quantity_warnings(
    nests: Iterable[tuple[str, Sequence[NestPartRow], Sequence[RowMatch]]], units: Optional[int]
) -> List[str]:
    """The job-level quantity cross-check. Pure; every result is advisory.

    ``nests`` is ``(label, rows, matches)`` per nest of ONE job. Deduped per part: Total is the
    job's count, repeated on every nest that cuts the part, so it is never summed.
    """
    warnings: List[str] = []
    totals: Dict[int, set] = {}
    per_unit: Dict[int, Optional[float]] = {}
    names: Dict[int, str] = {}
    stated: Dict[int, set] = {}
    for _label, rows, matches in nests:
        by_index = {row.row_index: row for row in rows}
        for match in matches:
            row = by_index.get(match.row_index)
            if row is None or match.part_id is None:
                continue
            totals.setdefault(match.part_id, set()).add(row.total_qty)
            per_unit.setdefault(match.part_id, match.quantity_per_unit)
            names.setdefault(match.part_id, match.part_number or f"part {match.part_id}")
            if row.stated_qty_per_unit is not None:
                stated.setdefault(match.part_id, set()).add(row.stated_qty_per_unit)
    for part_id in sorted(totals):
        name = names[part_id]
        seen = totals[part_id]
        if len(seen) > 1:
            listed = ", ".join(str(value) for value in sorted(seen))
            warnings.append(f"{name}: the nests of this job print different job totals ({listed}).")
            continue
        expected = per_unit.get(part_id)
        for value in sorted(stated.get(part_id, set())):
            if expected is not None and float(value) != expected:
                warnings.append(f"{name}: the nest says {value} per unit; the BOM says {expected:g}.")
        if not units:
            continue  # owner decision Q2: no unit count typed, no check
        total = next(iter(seen))
        if total % units != 0:
            warnings.append(f"{name}: a job total of {total} does not divide evenly over {units} units.")
        elif expected is not None and float(total // units) != expected:
            warnings.append(
                f"{name}: a job total of {total} over {units} units is {total // units} per unit; "
                f"the BOM says {expected:g}."
            )
    return warnings


def unit_dict(part: Optional[Part]) -> Optional[Dict[str, Any]]:
    if part is None:
        return None
    return {
        "part_id": part.id,
        "part_number": part.part_number,
        "part_name": part.name,
        "drawing_number": part.drawing_number,
    }


@dataclass
class NestMatchInput:
    key: str
    job: Optional[str]
    rows: Sequence[NestPartRow]


def match_nests(
    db: Session,
    *,
    company_id: int,
    nests: Sequence[NestMatchInput],
    unit_part_id: Optional[int] = None,
    units: Optional[int] = None,
) -> Dict[str, Any]:
    """Match every nest of a package. Reads only. ``unit_part_id`` (the planner's pick) wins over
    the job prefix for every nest; the caller validates it (404) before calling.

    Returns ``{"nests": {key: {...}}, "quantity_warnings": [...]}``.
    """
    chosen = resolve_unit(db, company_id, unit_part_id) if unit_part_id is not None else None
    unit_cache: Dict[str, List[Part]] = {}
    bom_cache: Dict[int, List[BOMItem]] = {}
    out: Dict[str, Any] = {}
    by_job: Dict[str, list] = {}
    for nest in nests:
        warnings: List[str] = []
        if chosen is not None:
            unit, candidates = chosen, [chosen]
        else:
            job_key = _key(nest.job)
            if job_key not in unit_cache:
                unit_cache[job_key] = unit_candidates_for_job(db, company_id, nest.job)
            candidates = unit_cache[job_key]
            unit = candidates[0] if len(candidates) == 1 else None
            if nest.rows and not nest.job:
                warnings.append("The job could not be read, so no unit was found: pick the unit.")
            elif nest.rows and not candidates:
                warnings.append("No unit's drawing number matches this job: pick the unit.")
            elif len(candidates) > 1:
                warnings.append("Several units match this job equally: pick the unit.")
        if unit is not None and unit.id not in bom_cache:
            bom_cache[unit.id] = unit_bom_lines(db, company_id, unit.id)
        lines = bom_cache.get(unit.id, []) if unit is not None else []
        if unit is not None and nest.rows and not lines:
            warnings.append("The unit has no bill of materials, so no part could be matched.")
        matches = [match_row(row, lines, has_unit=unit is not None) for row in nest.rows]
        out[nest.key] = {
            "unit": unit_dict(unit),
            "unit_candidates": [unit_dict(part) for part in candidates[:MAX_CANDIDATES]] if unit is None else [],
            "rows": [match.as_dict() for match in matches],
            "warnings": warnings,
            "_matches": matches,
        }
        group = f"{unit.id if unit is not None else ''}|{_key(nest.job)}"
        by_job.setdefault(group, []).append((nest.key, nest.rows, matches))
    quantity: List[str] = []
    for group in by_job.values():
        quantity.extend(quantity_warnings(group, units))
    return {"nests": out, "quantity_warnings": quantity}
