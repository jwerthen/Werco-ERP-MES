"""Guided material SKU builder.

Builds a suggested part number and name from structured stock fields. The
builder never writes a part; ``POST /materials/`` remains the create door.
Sheet numbers follow the shop convention the nest matcher already reads
(``0.250-48X96-A36``), so a SKU minted here is recognizable to
``derive_sheet_spec``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from app.models.part import PartType
from app.services.sheet_thickness import parse_thickness_to_inches

FORM_SHEET = "sheet"
FORM_PLATE = "plate"
FORM_BAR = "bar"
FORM_HARDWARE = "hardware"
FORM_CONSUMABLE = "consumable"
STOCK_FORMS = (FORM_SHEET, FORM_PLATE, FORM_BAR, FORM_HARDWARE, FORM_CONSUMABLE)

_TOKEN = re.compile(r"[^A-Z0-9.]+")


def _token(value: Optional[str], *, keep_dot: bool = False) -> str:
    text = (value or "").strip().upper()
    if not text:
        return ""
    if keep_dot:
        cleaned = re.sub(r"[^A-Z0-9.]+", "", text)
        return cleaned.strip(".")
    return _TOKEN.sub("", text.replace(".", ""))


def _dimension_token(value: Optional[str]) -> str:
    """Keep decimal points in width/length so 48.5 stays 48.5, not 485."""
    raw = (value or "").strip().replace('"', "").replace(" ", "")
    if not raw:
        return ""
    if re.fullmatch(r"\d+(\.\d+)?", raw):
        if "." in raw:
            raw = raw.rstrip("0").rstrip(".")
        return raw
    return _token(value, keep_dot=True)


def _thickness_token(value: Optional[str]) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    inches = parse_thickness_to_inches(raw)
    if inches is None:
        return _token(raw, keep_dot=True)
    # Keep the typed precision when the caller already typed a decimal inch.
    if re.fullmatch(r"\d*\.\d+", raw.replace('"', "").strip()):
        return raw.replace('"', "").strip()
    text = f"{inches:.4f}".rstrip("0").rstrip(".")
    if "." not in text:
        text = f"{text}.0"
    return text


@dataclass(frozen=True)
class BuiltSku:
    part_number: str
    name: str
    part_type: str
    unit_of_measure: str
    description: str


def build_material_sku(
    *,
    stock_form: str,
    alloy: str = "",
    thickness: str = "",
    width: str = "",
    length: str = "",
    size: str = "",
    finish: str = "",
) -> BuiltSku:
    form = (stock_form or "").strip().lower()
    if form not in STOCK_FORMS:
        raise ValueError("stock_form must be sheet, plate, bar, hardware, or consumable")

    alloy_tok = _token(alloy)
    finish_tok = _token(finish)
    thick_tok = _thickness_token(thickness)
    width_tok = _dimension_token(width)
    length_tok = _dimension_token(length)
    size_tok = _token(size, keep_dot=True)

    if form in {FORM_SHEET, FORM_PLATE}:
        if not thick_tok or not width_tok or not length_tok:
            raise ValueError("Sheet and plate SKUs need thickness, width, and length")
        parts = [thick_tok, f"{width_tok}X{length_tok}"]
        if alloy_tok:
            parts.append(alloy_tok)
        if finish_tok:
            parts.append(finish_tok)
        part_number = "-".join(parts)
        kind = "SHEET" if form == FORM_SHEET else "PLATE"
        name_bits = [kind, thick_tok, f"{width_tok}X{length_tok}"]
        if alloy_tok:
            name_bits.append(alloy_tok)
        return BuiltSku(
            part_number=part_number,
            name=" ".join(name_bits),
            part_type=PartType.RAW_MATERIAL.value,
            unit_of_measure="sheets",
            description=f"{kind.title()} stock {part_number}",
        )

    if form == FORM_BAR:
        if not size_tok:
            raise ValueError("Bar SKUs need a size")
        parts = ["BAR", size_tok]
        if alloy_tok:
            parts.append(alloy_tok)
        if length_tok:
            parts.append(length_tok)
        part_number = "-".join(parts)
        return BuiltSku(
            part_number=part_number,
            name=f"BAR {size_tok}" + (f" {alloy_tok}" if alloy_tok else ""),
            part_type=PartType.RAW_MATERIAL.value,
            unit_of_measure="feet",
            description=f"Bar stock {part_number}",
        )

    if form == FORM_HARDWARE:
        if not size_tok:
            raise ValueError("Hardware SKUs need a size")
        parts = ["HW", size_tok]
        if alloy_tok:
            parts.append(alloy_tok)
        if finish_tok:
            parts.append(finish_tok)
        part_number = "-".join(parts)
        return BuiltSku(
            part_number=part_number,
            name=f"HARDWARE {size_tok}" + (f" {alloy_tok}" if alloy_tok else ""),
            part_type=PartType.HARDWARE.value,
            unit_of_measure="each",
            description=f"Hardware {part_number}",
        )

    if not size_tok:
        raise ValueError("Consumable SKUs need a size or catalog code")
    parts = ["CON", size_tok]
    if alloy_tok:
        parts.append(alloy_tok)
    part_number = "-".join(parts)
    return BuiltSku(
        part_number=part_number,
        name=f"CONSUMABLE {size_tok}",
        part_type=PartType.CONSUMABLE.value,
        unit_of_measure="each",
        description=f"Consumable {part_number}",
    )
