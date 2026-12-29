"""Deterministic auto-pricing engine wiring versioned RateBooks, normalized
MaterialCatalog entries, and T0/T1 true-shape nesting into a review-gated QuotePlan.

Pure domain logic: zero ORM, HTTP, or external AI dependencies.
Safety invariants:
- Never mutates or overwrites any item with ``evidence.reviewed == True``.
- Every generated or populated field enters with ``evidence.reviewed = False``
  and typed ``FieldProvenance`` pinning exact ``rate_book_key``/``revision`` and
  ``material_catalog_key``/``revision`` (or explicit ``uncalibrated_guardrail``).
- Never fabricates weld lengths, bend counts, or approval sign-off.
"""

from __future__ import annotations

import math
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from .schemas import (
    BrakeRecipe,
    Evidence,
    FieldProvenance,
    LaserRecipe,
    ManualRecipe,
    MaterialLine,
    OperationLine,
    QuotePlan,
    WeldRecipe,
)

AUTO_PRICER_VERSION = "auto-pricer-1.0.0"

MaterialFamily = Literal["aluminum", "carbon_steel", "stainless_steel", "titanium", "copper_brass", "other"]

# Standard US sheet metal gauge tables (nominal thickness in mm).
_GAUGE_MM_STEEL: dict[int, Decimal] = {
    7: Decimal("4.554"),
    8: Decimal("4.176"),
    10: Decimal("3.416"),
    11: Decimal("3.038"),
    12: Decimal("2.657"),
    14: Decimal("1.897"),
    16: Decimal("1.519"),
    18: Decimal("1.214"),
    20: Decimal("0.912"),
    22: Decimal("0.759"),
    24: Decimal("0.607"),
}
_GAUGE_MM_ALUMINUM: dict[int, Decimal] = {
    8: Decimal("3.264"),
    10: Decimal("2.588"),
    11: Decimal("2.305"),
    12: Decimal("2.053"),
    14: Decimal("1.628"),
    16: Decimal("1.291"),
    18: Decimal("1.024"),
    20: Decimal("0.812"),
    22: Decimal("0.644"),
    24: Decimal("0.511"),
}
_GAUGE_MM_STAINLESS: dict[int, Decimal] = {
    8: Decimal("4.369"),
    10: Decimal("3.571"),
    11: Decimal("3.175"),
    12: Decimal("2.779"),
    14: Decimal("1.984"),
    16: Decimal("1.588"),
    18: Decimal("1.270"),
    20: Decimal("0.953"),
    22: Decimal("0.795"),
    24: Decimal("0.635"),
}

_ALLOY_PATTERNS: list[tuple[re.Pattern[str], MaterialFamily, str]] = [
    (
        re.compile(
            r"\b(6061(?:-[Tt]\d+)?|5052(?:-[Hh]\d+)?|7075(?:-[Tt]\d+)?|2024(?:-[Tt]\d+)?|3003(?:-[Hh]\d+)?)\b", re.I
        ),
        "aluminum",
        "",
    ),
    (re.compile(r"\b(304L?|316L?|301|321|17-4\s*PH|15-5\s*PH)\b", re.I), "stainless_steel", ""),
    (
        re.compile(
            r"\b(A36|A1011|A1008|1018|1008|1010|4130|4140|CRS|HRS|CR\s*STEEL|HR\s*STEEL|MILD\s*STEEL|CARBON\s*STEEL)\b",
            re.I,
        ),
        "carbon_steel",
        "",
    ),
    (re.compile(r"\b(TI-?6AL-?4V|GRADE\s*5\s*TI|TITANIUM)\b", re.I), "titanium", ""),
    (re.compile(r"\b(C110|C260|C360|BRASS|COPPER|BRONZE)\b", re.I), "copper_brass", ""),
    (re.compile(r"\b(ALUMINUM|ALUMINIUM|ALUM)\b", re.I), "aluminum", "6061-T6"),
    (re.compile(r"\b(STAINLESS(?:\s+STEEL)?|CRES|\bSS\b)\b", re.I), "stainless_steel", "304"),
]

_THICK_MM_RE = re.compile(r"(?:THK|THICKNESS|T=|MATL[^0-9]{0,12})?\s*(\d{1,2}(?:\.\d{1,3})?)\s*mm\b", re.I)
_THICK_IN_RE = re.compile(r"(?:THK|THICKNESS|T=)?\s*(0?\.\d{2,4})\s*(?:\"|IN\b|INCH)", re.I)
_GAUGE_RE = re.compile(r"\b(\d{1,2})\s*(?:GA\.?|GAUGE|AWG)\b", re.I)


def _dec(value: Any, default: Decimal | None = None) -> Decimal | None:
    if value is None:
        return default
    try:
        d = Decimal(str(value))
        return d if d.is_finite() else default
    except Exception:
        return default


def _q(value: Decimal, places: str = "0.000001") -> Decimal:
    return value.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def _dec_str(value: Decimal) -> str:
    s = format(_q(value), "f").rstrip("0").rstrip(".")
    return s or "0"


def _collect_text_corpus(files: list[dict[str, Any]], quote_title: str) -> list[tuple[str, str]]:
    """Collect (source_label, text) snippets from title, filenames, PDF pages, and observations."""
    corpus: list[tuple[str, str]] = []
    if quote_title.strip():
        corpus.append(("quote_title", quote_title))
    for f in files:
        analysis = f.get("analysis") or {}
        if analysis.get("kind") == "nest":
            continue
        fname = str(f.get("file_name") or f"file-{f.get('id')}")
        corpus.append((f"filename:{fname}", fname))
        for page in analysis.get("pages") or []:
            if isinstance(page, dict) and page.get("text"):
                corpus.append((f"{fname}:p{page.get('page_number', '?')}", str(page["text"])))
        for obs in analysis.get("observations") or []:
            if isinstance(obs, dict) and obs.get("text"):
                corpus.append((f"{fname}:obs", str(obs["text"])))
    return corpus


def infer_material_spec_from_files(
    files: list[dict[str, Any]],
    *,
    quote_title: str = "",
) -> dict[str, Any]:
    """Deterministically infer material family, alloy, and thickness (mm) from STEP geometry & text."""
    family: MaterialFamily | None = None
    alloy: str | None = None
    material_source: str | None = None
    thickness_mm: Decimal | None = None
    thickness_source: str | None = None

    # 1. Prefer deterministic STEP prismatic thickness when available.
    for f in files:
        analysis = f.get("analysis") or {}
        if analysis.get("kind") != "step":
            continue
        defs = (analysis.get("geometry") or {}).get("definitions") or []
        for defn in defs:
            if not isinstance(defn, dict) or defn.get("is_assembly"):
                continue
            flat = defn.get("flat_pattern") or {}
            if flat.get("status") == "candidate" and flat.get("thickness_mm") is not None:
                cand_t = _dec(flat.get("thickness_mm"))
                if cand_t is not None and cand_t > 0:
                    thickness_mm = _q(cand_t, "0.0001")
                    thickness_source = f"STEP flat pattern ({f.get('file_name')})"
                    break
        if thickness_mm is not None:
            break

    # 2. Scan filenames, title, and extracted PDF/CSV text for alloy & thickness cues.
    corpus = _collect_text_corpus(files, quote_title)
    for src, text in corpus:
        if family is None:
            for pattern, fam, default_alloy in _ALLOY_PATTERNS:
                m = pattern.search(text)
                if m:
                    family = fam
                    alloy = default_alloy or m.group(1).upper().replace("  ", " ").strip()
                    material_source = src
                    break
        if thickness_mm is None:
            m_mm = _THICK_MM_RE.search(text)
            if m_mm:
                cand = _dec(m_mm.group(1))
                if cand is not None and Decimal("0.2") <= cand <= Decimal("50"):
                    thickness_mm = _q(cand, "0.0001")
                    thickness_source = src
            if thickness_mm is None:
                m_in = _THICK_IN_RE.search(text)
                if m_in:
                    cand_in = _dec(m_in.group(1))
                    if cand_in is not None and Decimal("0.01") <= cand_in <= Decimal("2.0"):
                        thickness_mm = _q(cand_in * Decimal("25.4"), "0.0001")
                        thickness_source = f"{src} ({m_in.group(1)} in)"
            if thickness_mm is None:
                m_ga = _GAUGE_RE.search(text)
                if m_ga:
                    ga = int(m_ga.group(1))
                    table = (
                        _GAUGE_MM_ALUMINUM
                        if family == "aluminum"
                        else _GAUGE_MM_STAINLESS if family == "stainless_steel" else _GAUGE_MM_STEEL
                    )
                    if ga in table:
                        thickness_mm = table[ga]
                        thickness_source = f"{src} ({ga} GA)"

    return {
        "material_family": family,
        "alloy": alloy,
        "material_source": material_source,
        "thickness_mm": _dec_str(thickness_mm) if thickness_mm is not None else None,
        "thickness_mm_decimal": thickness_mm,
        "thickness_source": thickness_source,
    }


def resolve_laser_speed(
    laser_speeds: list[dict[str, Any]],
    *,
    material_family: str | None,
    thickness_mm: Decimal | None,
) -> dict[str, Any]:
    """Resolve laser cutting speed & pierce time via exact match or physics-grounded
    log-linear thickness interpolation (v ~ t^-alpha).
    """
    if not laser_speeds:
        return {"mode": "missing", "row": None, "note": "Rate book has no laser speed entries."}

    candidates = [
        r
        for r in laser_speeds
        if material_family and str(r.get("material_family") or "").lower() == material_family.lower()
    ]
    family_matched = bool(candidates)
    if not candidates:
        candidates = list(laser_speeds)

    parsed: list[tuple[Decimal, dict[str, Any]]] = []
    for row in candidates:
        t = _dec(row.get("thickness_mm"))
        s = _dec(row.get("speed_mm_per_second"))
        p = _dec(row.get("pierce_seconds"))
        if t is not None and t > 0 and s is not None and s > 0 and p is not None and p >= 0:
            parsed.append((t, row))
    if not parsed:
        return {"mode": "missing", "row": None, "note": "No valid laser speed rows found in rate book."}

    parsed.sort(key=lambda item: item[0])

    if thickness_mm is None or thickness_mm <= 0:
        # Pick median-thickness row conservatively and flag unknown thickness.
        mid_t, mid_row = parsed[len(parsed) // 2]
        return {
            "mode": "unknown_thickness_fallback",
            "family_matched": family_matched,
            "row": mid_row,
            "speed_mm_per_second": _dec(mid_row["speed_mm_per_second"]),
            "pierce_seconds": _dec(mid_row["pierce_seconds"]),
            "assist_gas_cost_per_hour": _dec(mid_row.get("assist_gas_cost_per_hour"), Decimal("0")),
            "speed_includes_dynamics": bool(mid_row.get("speed_includes_dynamics", False)),
            "dynamics_allowance_seconds": _dec(mid_row.get("dynamics_allowance_seconds"), Decimal("0")),
            "note": f"Part thickness unknown; defaulted to {mid_row['material_family']} {_dec_str(mid_t)} mm speed row.",
        }

    # 1. Exact match within +/- 0.06 mm
    for t, row in parsed:
        if abs(t - thickness_mm) <= Decimal("0.06"):
            return {
                "mode": "exact" if family_matched else "family_fallback",
                "family_matched": family_matched,
                "row": row,
                "speed_mm_per_second": _dec(row["speed_mm_per_second"]),
                "pierce_seconds": _dec(row["pierce_seconds"]),
                "assist_gas_cost_per_hour": _dec(row.get("assist_gas_cost_per_hour"), Decimal("0")),
                "speed_includes_dynamics": bool(row.get("speed_includes_dynamics", False)),
                "dynamics_allowance_seconds": _dec(row.get("dynamics_allowance_seconds"), Decimal("0")),
                "note": (
                    f"Exact match ({row['material_family']} {_dec_str(t)} mm)."
                    if family_matched
                    else f"Material family fallback ({row['material_family']} {_dec_str(t)} mm)."
                ),
            }

    # 2. Log-linear interpolation when bracketed (t_lo < thickness_mm < t_hi)
    lower = [item for item in parsed if item[0] < thickness_mm]
    upper = [item for item in parsed if item[0] > thickness_mm]
    if lower and upper:
        t1, r1 = lower[-1]
        t2, r2 = upper[0]
        v1 = float(_dec(r1["speed_mm_per_second"]))
        v2 = float(_dec(r2["speed_mm_per_second"]))
        ft, ft1, ft2 = float(thickness_mm), float(t1), float(t2)
        frac_log = (math.log(ft) - math.log(ft1)) / (math.log(ft2) - math.log(ft1))
        interp_speed = Decimal(str(round(math.exp(math.log(v1) + frac_log * (math.log(v2) - math.log(v1))), 3)))
        frac_lin = (thickness_mm - t1) / (t2 - t1)
        p1 = _dec(r1["pierce_seconds"], Decimal("0"))
        p2 = _dec(r2["pierce_seconds"], Decimal("0"))
        interp_pierce = _q(p1 + frac_lin * (p2 - p1), "0.001")
        g1 = _dec(r1.get("assist_gas_cost_per_hour"), Decimal("0"))
        g2 = _dec(r2.get("assist_gas_cost_per_hour"), Decimal("0"))
        interp_gas = _q(g1 + frac_lin * (g2 - g1), "0.01")
        d1 = _dec(r1.get("dynamics_allowance_seconds"), Decimal("0"))
        d2 = _dec(r2.get("dynamics_allowance_seconds"), Decimal("0"))
        interp_dyn = _q(d1 + frac_lin * (d2 - d1), "0.01")
        inc_dyn = bool(r1.get("speed_includes_dynamics")) and bool(r2.get("speed_includes_dynamics"))
        return {
            "mode": "log_linear_interpolated" if family_matched else "family_fallback_interpolated",
            "family_matched": family_matched,
            "row": r1,
            "speed_mm_per_second": interp_speed,
            "pierce_seconds": interp_pierce,
            "assist_gas_cost_per_hour": interp_gas,
            "speed_includes_dynamics": inc_dyn,
            "dynamics_allowance_seconds": Decimal("0") if inc_dyn else interp_dyn,
            "note": (
                f"Log-linear interpolated for {_dec_str(thickness_mm)} mm between "
                f"{_dec_str(t1)} mm ({_dec_str(Decimal(str(v1)))} mm/s) and "
                f"{_dec_str(t2)} mm ({_dec_str(Decimal(str(v2)))} mm/s)."
            ),
        }

    # 3. Extrapolation (nearest boundary row) — explicitly flagged.
    nearest_t, nearest_row = upper[0] if upper else lower[-1]
    return {
        "mode": "extrapolated",
        "family_matched": family_matched,
        "row": nearest_row,
        "speed_mm_per_second": _dec(nearest_row["speed_mm_per_second"]),
        "pierce_seconds": _dec(nearest_row["pierce_seconds"]),
        "assist_gas_cost_per_hour": _dec(nearest_row.get("assist_gas_cost_per_hour"), Decimal("0")),
        "speed_includes_dynamics": bool(nearest_row.get("speed_includes_dynamics", False)),
        "dynamics_allowance_seconds": _dec(nearest_row.get("dynamics_allowance_seconds"), Decimal("0")),
        "note": (
            f"Thickness {_dec_str(thickness_mm)} mm is outside rate book table; "
            f"used nearest entry ({nearest_row['material_family']} {_dec_str(nearest_t)} mm). Confirm speed."
        ),
    }


def sheet_price_from_catalog_item(item: dict[str, Any]) -> Decimal | None:
    """Compute effective whole-sheet price in item currency from catalog pricing fields."""
    eff = _dec(item.get("effective_unit_cost"))
    if eff is None:
        base = _dec(item.get("base_unit_price"))
        if base is None:
            return None
        eff = base + _dec(item.get("alloy_surcharge"), Decimal("0")) + _dec(item.get("freight_per_unit"), Decimal("0"))
    unit = str(item.get("price_unit") or "sheet").lower()
    if unit in ("sheet", "each"):
        return _q(eff, "0.0001")

    w = _dec(item.get("sheet_width_mm"))
    h = _dec(item.get("sheet_height_mm"))
    t = _dec(item.get("nominal_thickness_mm"))
    if w is None or h is None or w <= 0 or h <= 0:
        return None
    area_m2 = (w * h) / Decimal("1000000")
    if unit == "m2":
        return _q(eff * area_m2, "0.0001")
    if unit == "ft2":
        area_ft2 = area_m2 * Decimal("10.7639104167")
        return _q(eff * area_ft2, "0.0001")

    density = _dec(item.get("density_kg_m3"))
    if density is None or t is None or t <= 0:
        # Fallback standard densities when omitted
        fam = str(item.get("material_family") or "").lower()
        density = {
            "aluminum": Decimal("2700"),
            "carbon_steel": Decimal("7850"),
            "stainless_steel": Decimal("7930"),
            "titanium": Decimal("4430"),
            "copper_brass": Decimal("8500"),
        }.get(fam)
    if density is None or t is None or t <= 0:
        return None
    vol_m3 = area_m2 * (t / Decimal("1000"))
    mass_kg = vol_m3 * density
    if unit == "kg":
        return _q(eff * mass_kg, "0.0001")
    if unit == "lb":
        mass_lb = mass_kg * Decimal("2.2046226218")
        return _q(eff * mass_lb, "0.0001")
    return None


def select_material_catalog_item(
    materials: list[dict[str, Any]],
    *,
    currency: str,
    material_family: str | None = None,
    alloy: str | None = None,
    thickness_mm: Decimal | None = None,
    min_part_width_mm: float = 0.0,
    min_part_height_mm: float = 0.0,
    edge_margin_mm: float = 10.0,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Select the best effective stocked sheet matching currency, material, thickness, and size."""
    warnings: list[str] = []
    eligible: list[dict[str, Any]] = []
    for item in materials:
        if not item.get("is_effective", True):
            continue
        if str(item.get("currency") or "").upper() != currency.upper():
            continue
        if str(item.get("form") or "sheet") not in ("sheet", "plate"):
            continue
        w = _dec(item.get("sheet_width_mm"))
        h = _dec(item.get("sheet_height_mm"))
        if w is None or h is None or w <= 0 or h <= 0:
            continue
        price = sheet_price_from_catalog_item(item)
        if price is None:
            continue
        # Check physical blank envelope fit (either orientation unless grain-restricted)
        usable_w = float(w) - 2.0 * edge_margin_mm
        usable_h = float(h) - 2.0 * edge_margin_mm
        if min_part_width_mm > 0 and min_part_height_mm > 0:
            fits_0 = min_part_width_mm <= usable_w + 1e-6 and min_part_height_mm <= usable_h + 1e-6
            fits_90 = (
                not bool(item.get("grain_restricted"))
                and min_part_height_mm <= usable_w + 1e-6
                and min_part_width_mm <= usable_h + 1e-6
            )
            if not (fits_0 or fits_90):
                continue
        enriched = dict(item, _computed_sheet_price=price, _area_m2=(w * h) / Decimal("1000000"))
        eligible.append(enriched)

    if not eligible:
        warnings.append(f"No effective {currency} sheet/plate entries in MaterialCatalog fit the part envelope.")
        return None, warnings

    def score(item: dict[str, Any]) -> tuple[int, int, int, Decimal, Decimal]:
        fam_rank = (
            0 if not material_family or str(item.get("material_family", "")).lower() == material_family.lower() else 1
        )
        alloy_rank = (
            0
            if not alloy
            or alloy.lower() in str(item.get("alloy", "")).lower()
            or str(item.get("alloy", "")).lower() in alloy.lower()
            else 1
        )
        stocked_rank = 0 if item.get("is_stocked", True) else 1
        t_item = _dec(item.get("nominal_thickness_mm"), Decimal("9999"))
        t_diff = abs(t_item - thickness_mm) if thickness_mm is not None else Decimal("0")
        cost_per_m2 = item["_computed_sheet_price"] / max(item["_area_m2"], Decimal("0.0001"))
        return (fam_rank, stocked_rank, alloy_rank, t_diff, cost_per_m2)

    best = min(eligible, key=score)
    if material_family and str(best.get("material_family", "")).lower() != material_family.lower():
        warnings.append(
            f"Requested material family '{material_family}' not in catalog; fell back to {best['sku_code']} ({best['material_family']})."
        )
    if thickness_mm is not None:
        best_t = _dec(best.get("nominal_thickness_mm"), Decimal("0"))
        if abs(best_t - thickness_mm) > Decimal("0.25"):
            warnings.append(
                f"Closest catalog sheet thickness is {_dec_str(best_t)} mm vs requested {_dec_str(thickness_mm)} mm ({best['sku_code']})."
            )
    return best, warnings


def build_nest_payload_from_candidates(
    candidates: list[dict[str, Any]],
    material_item: dict[str, Any],
    *,
    demand_by_part_id: dict[str, int],
    currency: str,
    spacing_mm: float = 5.0,
    edge_margin_mm: float = 10.0,
    solver_tier: Literal["auto", "T0", "T1"] = "auto",
    remnant_credit_enabled: bool = True,
) -> dict[str, Any] | None:
    """Build a bounded nest_parts() payload from extracted CAD contours + matched catalog sheet."""
    sheet_w = float(_dec(material_item.get("sheet_width_mm"), Decimal("0")))
    sheet_h = float(_dec(material_item.get("sheet_height_mm"), Decimal("0")))
    sheet_t = float(_dec(material_item.get("nominal_thickness_mm"), Decimal("1.5")))
    sheet_price = sheet_price_from_catalog_item(material_item)
    if sheet_w <= 0 or sheet_h <= 0 or sheet_price is None:
        return None

    material_label = f"{material_item['material_family']}:{material_item['alloy']}"
    grain_restricted = bool(material_item.get("grain_restricted"))
    allowed_rotations = [0, 180] if grain_restricted else [0, 90, 180, 270]

    nest_parts_list: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    total_part_area = 0.0
    total_instances = 0
    any_t1 = False

    for cand in candidates:
        pid = cand.get("part_id")
        if not pid or pid not in demand_by_part_id or pid in seen_ids:
            continue
        qty = int(demand_by_part_id[pid])
        if qty <= 0 or total_instances + qty > 500:
            continue
        outline = cand.get("outline")
        if not isinstance(outline, list) or len(outline) < 3:
            continue
        seen_ids.add(pid)
        total_instances += qty
        total_part_area += float(cand.get("bounding_area_mm2") or 0.0) * qty
        if cand.get("recommended_solver_tier") == "T1":
            any_t1 = True
        nest_parts_list.append(
            {
                "id": pid,
                "units": "mm",
                "material": material_label,
                "thickness_mm": sheet_t,
                "quantity": qty,
                "outline": outline,
                "holes": cand.get("holes") or [],
                "allowed_rotations": allowed_rotations,
            }
        )

    if not nest_parts_list:
        return None

    usable_sheet_area = max(1.0, (sheet_w - 2.0 * edge_margin_mm) * (sheet_h - 2.0 * edge_margin_mm))
    # Generous upper bound on available stock sheets so nest_parts places full demand.
    est_sheets = max(2, int(math.ceil((total_part_area / usable_sheet_area) * 2.2)) + 2)
    stock_qty = min(500, max(est_sheets, total_instances))

    chosen_tier = ("T1" if any_t1 else "T0") if solver_tier == "auto" else solver_tier
    remnant_policy: dict[str, Any] = {
        "enabled": bool(remnant_credit_enabled),
        "min_width_mm": 300.0,
        "min_height_mm": 300.0,
        "credit_factor": 0.5,
    }
    return {
        "units": "mm",
        "spacing_mm": spacing_mm,
        "edge_margin_mm": edge_margin_mm,
        "solver_tier": chosen_tier,
        "allow_part_in_hole": chosen_tier == "T1",
        "remnant_policy": remnant_policy,
        "parts": nest_parts_list,
        "stocks": [
            {
                "id": str(material_item.get("sku_code") or material_item.get("key") or "stock-1"),
                "units": "mm",
                "material": material_label,
                "thickness_mm": sheet_t,
                "quantity": stock_qty,
                "width_mm": sheet_w,
                "height_mm": sheet_h,
                "price": _dec_str(sheet_price),
                "currency": currency,
            }
        ],
    }


def _find_work_center(work_centers: list[dict[str, Any]], process: str) -> dict[str, Any] | None:
    target = process.strip().lower()
    for wc in work_centers:
        if str(wc.get("process") or "").strip().lower() == target:
            return wc
    for wc in work_centers:
        if str(wc.get("work_center_code") or "").strip().lower() == target:
            return wc
    return None


def _inventory_pricing_note(material_item: dict[str, Any] | None) -> str:
    if not material_item:
        return ""
    inv = material_item.get("inventory_pricing")
    if not isinstance(inv, dict) or not inv.get("matched"):
        return ""
    src_labels = {
        "inventory_on_hand": "company-owned on-hand inventory avg",
        "inventory_latest_po": "latest committed PO price",
        "inventory_standard_cost": "ERP inventory standard cost",
    }
    src = src_labels.get(str(inv.get("price_source") or ""), "ERP inventory")
    pnum = inv.get("part_number") or "inventory"
    oh = inv.get("on_hand_qty")
    stock_suffix = f" ({oh} on hand)" if oh and str(oh) != "0" else ""
    return f" Priced from live ERP inventory {pnum} via {src}{stock_suffix}."


def _provenance_for_rate_book(rate_book: dict[str, Any]) -> FieldProvenance:
    cal = str(rate_book.get("calibration_status") or "uncalibrated_guardrail")
    origin: Literal["catalog_rate", "uncalibrated_guardrail"] = (
        "uncalibrated_guardrail" if cal == "uncalibrated_guardrail" else "catalog_rate"
    )
    return FieldProvenance(
        origin=origin,
        status="proposed",
        extractor_version=AUTO_PRICER_VERSION,
        rate_book_key=rate_book.get("key"),
        rate_book_revision=rate_book.get("revision"),
    )


def apply_rate_book_and_materials(
    plan: QuotePlan | dict[str, Any],
    *,
    rate_book: dict[str, Any],
    material_item: dict[str, Any] | None,
    files: list[dict[str, Any]],
    inferred_spec: dict[str, Any],
    material_family: str | None = None,
    thickness_mm: Decimal | None = None,
    mode: Literal["merge", "replace_unreviewed"] = "merge",
    nest_result: dict[str, Any] | None = None,
    nest_file_id: int | None = None,
    material_warnings: list[str] | None = None,
) -> tuple[QuotePlan, dict[str, Any]]:
    """Populate unreviewed operation rates/recipes and material allocations on a QuotePlan.

    Never overwrites ``reviewed=True`` lines. Returns ``(validated_plan, pricing_summary)``.
    """
    base_plan = QuotePlan.model_validate(plan.model_dump() if isinstance(plan, QuotePlan) else plan)
    rates = rate_book.get("rates") or {}
    work_centers = rates.get("work_centers") or []
    laser_speeds = rates.get("laser_speeds") or []
    brake_defaults = rates.get("brake_defaults") or {}
    weld_defaults_list = rates.get("weld_defaults") or []
    secondary_defaults = rates.get("secondary_defaults") or {}

    rb_name = str(rate_book.get("name") or "RateBook")
    rb_rev = rate_book.get("revision")
    rb_cal = str(rate_book.get("calibration_status") or "uncalibrated_guardrail")
    rb_label = f"{rb_name} (rev {rb_rev}, {rb_cal})" if rb_rev else f"{rb_name} ({rb_cal})"
    rb_prov = _provenance_for_rate_book(rate_book)

    eff_family = material_family or inferred_spec.get("material_family")
    eff_thickness = thickness_mm if thickness_mm is not None else inferred_spec.get("thickness_mm_decimal")

    warnings: list[str] = list(material_warnings or [])
    if rb_cal == "uncalibrated_guardrail":
        warnings.append(
            "Pricing uses uncalibrated industry guardrail rates; verify against Werco shop cost pools before release."
        )

    laser_lookup = resolve_laser_speed(laser_speeds, material_family=eff_family, thickness_mm=eff_thickness)
    if laser_lookup["mode"] in (
        "extrapolated",
        "unknown_thickness_fallback",
        "family_fallback",
        "family_fallback_interpolated",
        "missing",
    ):
        warnings.append(f"Laser speed: {laser_lookup['note']}")

    operations_priced = 0
    operations_skipped_reviewed = 0
    updated_ops: list[OperationLine] = []

    for op in base_plan.operations:
        if op.evidence.reviewed:
            operations_skipped_reviewed += 1
            updated_ops.append(op)
            continue

        wc = _find_work_center(work_centers, op.process) or _find_work_center(work_centers, op.recipe.kind)
        labor_rate = _dec(wc.get("labor_rate_per_hour")) if wc else None
        machine_rate = _dec(wc.get("machine_rate_per_hour")) if wc else None

        op_dict = op.model_dump()
        changed = False
        notes_added: list[str] = []

        if (op_dict["labor_rate_per_hour"] is None or mode == "replace_unreviewed") and labor_rate is not None:
            op_dict["labor_rate_per_hour"] = labor_rate
            changed = True
        if (op_dict["machine_rate_per_hour"] is None or mode == "replace_unreviewed") and machine_rate is not None:
            op_dict["machine_rate_per_hour"] = machine_rate
            changed = True

        # Recipe-specific deterministic completion
        if isinstance(op.recipe, LaserRecipe) and laser_lookup.get("speed_mm_per_second") is not None:
            speed = laser_lookup["speed_mm_per_second"]
            pierce_s = laser_lookup["pierce_seconds"]
            gas_per_hr = laser_lookup["assist_gas_cost_per_hour"] or Decimal("0")
            inc_dyn = bool(laser_lookup["speed_includes_dynamics"])
            dyn_s = Decimal("0") if inc_dyn else (laser_lookup["dynamics_allowance_seconds"] or Decimal("0"))

            new_cuts = []
            est_cut_machine_s = Decimal("0")
            for cut in op_dict["recipe"]["cuts"]:
                c = dict(cut)
                if c["speed_mm_per_second"] is None or mode == "replace_unreviewed":
                    c["speed_mm_per_second"] = speed
                    changed = True
                if c["pierce_seconds"] is None or mode == "replace_unreviewed":
                    c["pierce_seconds"] = pierce_s
                    changed = True
                cut_len = _dec(c["cut_length_mm"], Decimal("0"))
                c_spd = _dec(c["speed_mm_per_second"], speed)
                c_prc = _dec(c["pierce_seconds"], pierce_s)
                if cut_len > 0 and c_spd and c_spd > 0:
                    est_cut_machine_s += cut_len / c_spd
                est_cut_machine_s += Decimal(int(c.get("pierces") or 0)) * (c_prc or Decimal("0"))
                new_cuts.append(c)

            op_dict["recipe"]["cuts"] = new_cuts
            if op_dict["recipe"]["noncut_machine_seconds"] is None or mode == "replace_unreviewed":
                op_dict["recipe"]["noncut_machine_seconds"] = Decimal("15")
                changed = True
            op_dict["recipe"]["speed_includes_dynamics"] = inc_dyn
            if not inc_dyn:
                if op_dict["recipe"]["dynamics_allowance_seconds"] is None or mode == "replace_unreviewed":
                    op_dict["recipe"]["dynamics_allowance_seconds"] = dyn_s
                    changed = True
            else:
                op_dict["recipe"]["dynamics_allowance_seconds"] = None

            total_mach_s = (
                est_cut_machine_s
                + (_dec(op_dict["recipe"]["noncut_machine_seconds"], Decimal("0")))
                + (Decimal("0") if inc_dyn else (_dec(op_dict["recipe"]["dynamics_allowance_seconds"], Decimal("0"))))
            )
            if op_dict["recipe"]["labor_seconds"] is None or mode == "replace_unreviewed":
                # Operator load/unload + attend fraction (minimum 30s per part or 25% of machine cycle)
                op_dict["recipe"]["labor_seconds"] = _q(max(Decimal("30"), total_mach_s * Decimal("0.25")), "0.01")
                changed = True
            if op_dict["setup_labor_seconds"] is None or mode == "replace_unreviewed":
                op_dict["setup_labor_seconds"] = Decimal("600")
                changed = True
            if op_dict["setup_machine_seconds"] is None or mode == "replace_unreviewed":
                op_dict["setup_machine_seconds"] = Decimal("300")
                changed = True
            if op_dict["consumables_cost_per_run"] is None or mode == "replace_unreviewed":
                op_dict["consumables_cost_per_run"] = _q(gas_per_hr * total_mach_s / Decimal("3600"), "0.0001")
                changed = True
            if op_dict["outside_cost_per_run"] is None or mode == "replace_unreviewed":
                op_dict["outside_cost_per_run"] = Decimal("0")
                changed = True
            notes_added.append(f"Laser speeds from {rb_label}: {laser_lookup['note']}")

        elif isinstance(op.recipe, BrakeRecipe) and brake_defaults:
            sec_hit = _dec(brake_defaults.get("seconds_per_hit"))
            handling = _dec(brake_defaults.get("handling_seconds"))
            insp = _dec(brake_defaults.get("inspection_seconds"))
            setup_s = _dec(brake_defaults.get("setup_seconds"))
            mach_per_hit = _dec(brake_defaults.get("machine_seconds_per_hit"))
            hits = int(op_dict["recipe"].get("hits") or 0)
            if (op_dict["recipe"]["seconds_per_hit"] is None or mode == "replace_unreviewed") and sec_hit is not None:
                op_dict["recipe"]["seconds_per_hit"] = sec_hit
                changed = True
            if (op_dict["recipe"]["handling_seconds"] is None or mode == "replace_unreviewed") and handling is not None:
                op_dict["recipe"]["handling_seconds"] = handling
                changed = True
            if (op_dict["recipe"]["inspection_seconds"] is None or mode == "replace_unreviewed") and insp is not None:
                op_dict["recipe"]["inspection_seconds"] = insp
                changed = True
            if (
                op_dict["recipe"]["machine_seconds"] is None or mode == "replace_unreviewed"
            ) and mach_per_hit is not None:
                op_dict["recipe"]["machine_seconds"] = _q(Decimal(hits) * mach_per_hit, "0.01")
                changed = True
            if (op_dict["setup_labor_seconds"] is None or mode == "replace_unreviewed") and setup_s is not None:
                op_dict["setup_labor_seconds"] = setup_s
                changed = True
            if (op_dict["setup_machine_seconds"] is None or mode == "replace_unreviewed") and setup_s is not None:
                op_dict["setup_machine_seconds"] = setup_s
                changed = True
            if op_dict["consumables_cost_per_run"] is None or mode == "replace_unreviewed":
                op_dict["consumables_cost_per_run"] = Decimal("0")
                changed = True
            if op_dict["outside_cost_per_run"] is None or mode == "replace_unreviewed":
                op_dict["outside_cost_per_run"] = Decimal("0")
                changed = True
            # Never auto-clear forming feasibility gate!
            op_dict["recipe"]["feasibility_reviewed"] = False
            notes_added.append(f"Brake defaults from {rb_label}; forming feasibility & hit count still require review.")

        elif isinstance(op.recipe, WeldRecipe) and weld_defaults_list:
            wd = next(
                (w for w in weld_defaults_list if str(w.get("process", "")).upper() == op.recipe.process.upper()),
                None,
            )
            if wd:
                if op_dict["recipe"]["travel_speed_mm_per_second"] is None or mode == "replace_unreviewed":
                    op_dict["recipe"]["travel_speed_mm_per_second"] = _dec(wd.get("travel_speed_mm_per_second"))
                    changed = True
                if op_dict["recipe"].get("arc_on_factor") is None or mode == "replace_unreviewed":
                    op_dict["recipe"]["arc_on_factor"] = _dec(wd.get("arc_on_factor"))
                    changed = True
                if op_dict["recipe"].get("fitup_seconds") is None or mode == "replace_unreviewed":
                    op_dict["recipe"]["fitup_seconds"] = _dec(wd.get("fitup_seconds_per_part"))
                    changed = True
                if op_dict["recipe"]["nonweld_labor_seconds"] is None or mode == "replace_unreviewed":
                    op_dict["recipe"]["nonweld_labor_seconds"] = _dec(wd.get("nonweld_labor_seconds"))
                    changed = True
                if op_dict["recipe"]["nonweld_machine_seconds"] is None or mode == "replace_unreviewed":
                    op_dict["recipe"]["nonweld_machine_seconds"] = _dec(wd.get("nonweld_machine_seconds"))
                    changed = True
                if op_dict["setup_labor_seconds"] is None or mode == "replace_unreviewed":
                    op_dict["setup_labor_seconds"] = Decimal("900")
                    changed = True
                if op_dict["setup_machine_seconds"] is None or mode == "replace_unreviewed":
                    op_dict["setup_machine_seconds"] = Decimal("300")
                    changed = True
                if op_dict["consumables_cost_per_run"] is None or mode == "replace_unreviewed":
                    op_dict["consumables_cost_per_run"] = Decimal("0")
                    changed = True
                if op_dict["outside_cost_per_run"] is None or mode == "replace_unreviewed":
                    op_dict["outside_cost_per_run"] = Decimal("0")
                    changed = True
                notes_added.append(f"Weld defaults ({op.recipe.process}) from {rb_label}; confirm weld length & size.")

        elif isinstance(op.recipe, ManualRecipe):
            deburr_s = _dec(secondary_defaults.get("deburr_seconds_per_part"), Decimal("90"))
            if op.process.lower() == "deburr":
                if op_dict["recipe"]["labor_seconds"] is None or mode == "replace_unreviewed":
                    op_dict["recipe"]["labor_seconds"] = deburr_s
                    changed = True
                if op_dict["recipe"]["machine_seconds"] is None or mode == "replace_unreviewed":
                    op_dict["recipe"]["machine_seconds"] = deburr_s
                    changed = True
            if op_dict["setup_labor_seconds"] is None or mode == "replace_unreviewed":
                op_dict["setup_labor_seconds"] = Decimal("0")
                changed = True
            if op_dict["setup_machine_seconds"] is None or mode == "replace_unreviewed":
                op_dict["setup_machine_seconds"] = Decimal("0")
                changed = True
            if op_dict["consumables_cost_per_run"] is None or mode == "replace_unreviewed":
                op_dict["consumables_cost_per_run"] = Decimal("0")
                changed = True
            if op_dict["outside_cost_per_run"] is None or mode == "replace_unreviewed":
                op_dict["outside_cost_per_run"] = Decimal("0")
                changed = True
            if changed:
                notes_added.append(f"Manual/secondary rates from {rb_label}.")

        if changed:
            operations_priced += 1
            existing_src = op_dict["evidence"].get("source")
            op_dict["evidence"]["reviewed"] = False
            op_dict["evidence"]["source"] = existing_src or rb_label
            prev_note = (op_dict["evidence"].get("note") or "").strip()
            suffix = " ".join(notes_added)
            op_dict["evidence"]["note"] = (
                f"{prev_note} | {suffix}" if prev_note and suffix else (suffix or prev_note or rb_label)
            )
            op_dict["evidence"]["provenance"] = rb_prov.model_dump()

        updated_ops.append(OperationLine.model_validate(op_dict))

    # Material allocation: preserve all human-reviewed material lines.
    materials = list(base_plan.materials)
    if mode == "replace_unreviewed":
        materials = [m for m in materials if not (m.id.startswith("auto-mat-") and not m.evidence.reviewed)]

    existing_mat_ids = {m.id for m in materials}
    reviewed_mat_parts = {m.part_id for m in materials if m.evidence.reviewed}
    materials_added = 0
    material_mode = "none"

    # Compute active make-part demand map for accurate per-batch sizing.
    root_demand: dict[str, Decimal] = {}
    for r in base_plan.roots:
        root_demand[r.part_id] = root_demand.get(r.part_id, Decimal("0")) + r.quantity
    children_map: dict[str, list[tuple[str, Decimal]]] = {}
    for edge in base_plan.bom:
        children_map.setdefault(edge.parent_id, []).append((edge.child_id, edge.quantity))
    part_by_id = {p.id: p for p in base_plan.parts}
    demand_map: dict[str, Decimal] = dict(root_demand)
    # Simple BFS propagation (safe for DAGs)
    queue = list(root_demand.keys())
    visited_guard = 0
    while queue and visited_guard < 10000:
        visited_guard += 1
        pid = queue.pop(0)
        pdef = part_by_id.get(pid)
        if not pdef or pdef.make_or_buy == "buy":
            continue
        for cid, mult in children_map.get(pid, []):
            demand_map[cid] = demand_map.get(cid, Decimal("0")) + demand_map[pid] * mult
            queue.append(cid)

    active_make_parts = [
        p for p in base_plan.parts if p.make_or_buy == "make" and demand_map.get(p.id, Decimal("0")) > 0
    ]

    # Case A: Complete nest result available -> single authoritative per-batch nest material charge.
    if (
        nest_result
        and nest_result.get("status") == "complete"
        and nest_result.get("fully_priced")
        and base_plan.currency in (nest_result.get("cost_by_currency") or {})
        and active_make_parts
    ):
        nest_cost = Decimal(str(nest_result["cost_by_currency"][base_plan.currency]))
        remnant_credit = Decimal(
            str((nest_result.get("remnant_credit_by_currency") or {}).get(base_plan.currency, "0"))
        )
        sheets_used = int(nest_result.get("sheet_count") or 0)
        util_pct = (nest_result.get("validation_report") or {}).get("true_area_utilization_pct")
        # Pick the first nested active make part as allocation anchor.
        nested_part_ids = {str(pl.get("part_id")) for pl in (nest_result.get("placements") or [])}
        anchor_part = next(
            (p for p in active_make_parts if p.id in nested_part_ids and p.id not in reviewed_mat_parts),
            next((p for p in active_make_parts if p.id not in reviewed_mat_parts), None),
        )
        if anchor_part is not None:
            mat_id = "auto-mat-nest-1"
            if mat_id in existing_mat_ids and mode == "merge":
                materials = [m for m in materials if m.id != mat_id]
                existing_mat_ids.discard(mat_id)
            sku = material_item["sku_code"] if material_item else "nested-stock"
            src_str = f"nest:{nest_file_id}" if nest_file_id is not None else f"auto-nest-preview:{sku}"
            credit_note = (
                f" Informational remnant-drop credit: {_dec_str(remnant_credit)} {base_plan.currency} (not subtracted until reviewed)."
                if remnant_credit > 0
                else ""
            )
            mat_prov = FieldProvenance(
                origin="catalog_rate",
                status="proposed",
                extractor_version=AUTO_PRICER_VERSION,
                material_catalog_key=material_item.get("key") if material_item else None,
                material_catalog_revision=material_item.get("revision") if material_item else None,
            )
            inv_note = _inventory_pricing_note(material_item)
            materials.append(
                MaterialLine(
                    id=mat_id,
                    part_id=anchor_part.id,
                    description=(
                        f"{sku} · {sheets_used} nested sheet(s) "
                        f"({nest_result.get('solver_tier', 'T1')}, {util_pct}% util)"
                    ),
                    quantity_basis="per_batch",
                    batch_size=demand_map[anchor_part.id],
                    consumed_quantity=Decimal("1"),
                    unit="sheet",
                    unit_cost=_q(nest_cost, "0.000001"),
                    evidence=Evidence(
                        reviewed=False,
                        source=src_str,
                        status="measured",
                        note=(
                            f"Auto-priced from verified {nest_result.get('solver_tier', 'T1')} nest on {sku}: "
                            f"{sheets_used} whole sheet(s) at {_dec_str(nest_cost)} {base_plan.currency}.{inv_note}{credit_note}"
                        ),
                        provenance=mat_prov,
                    ),
                )
            )
            materials_added += 1
            material_mode = "nested_sheet"

    # Case B: No nest possible, but a matched catalog sheet exists -> bounding/area estimate per make part.
    elif material_item is not None and active_make_parts:
        sheet_price = sheet_price_from_catalog_item(material_item)
        sheet_w = _dec(material_item.get("sheet_width_mm"))
        sheet_h = _dec(material_item.get("sheet_height_mm"))
        if sheet_price is not None and sheet_w and sheet_h and sheet_w > 0 and sheet_h > 0:
            sheet_area_m2 = (sheet_w * sheet_h) / Decimal("1000000")
            price_per_m2 = _q(sheet_price / sheet_area_m2, "0.0001")
            # Map file bounds by part_id if auto-drafted
            area_by_part_id: dict[str, Decimal] = {}
            for f in files:
                analysis = f.get("analysis") or {}
                geom = analysis.get("geometry") or {}
                fid = f.get("id")
                if analysis.get("kind") == "dxf":
                    bounds = geom.get("bounds_mm")
                    if isinstance(bounds, list) and len(bounds) == 4:
                        w_mm = abs(Decimal(str(bounds[2])) - Decimal(str(bounds[0])))
                        h_mm = abs(Decimal(str(bounds[3])) - Decimal(str(bounds[1])))
                        if w_mm > 0 and h_mm > 0:
                            area_by_part_id[f"auto-part-dxf-{fid}"] = (w_mm * h_mm) / Decimal("1000000")
            mat_prov = FieldProvenance(
                origin="catalog_rate",
                status="proposed",
                extractor_version=AUTO_PRICER_VERSION,
                material_catalog_key=material_item.get("key"),
                material_catalog_revision=material_item.get("revision"),
            )
            for part in active_make_parts:
                if part.id in reviewed_mat_parts:
                    continue
                mat_id = f"auto-mat-{part.id}"
                if mat_id in existing_mat_ids:
                    continue
                part_area_m2 = area_by_part_id.get(part.id)
                if part_area_m2 is None:
                    continue
                # Conservative 1.25x blank/kerf/skeleton allowance when not explicitly nested
                consumed_m2 = _q(part_area_m2 * Decimal("1.25"), "0.0001")
                inv_note = _inventory_pricing_note(material_item)
                materials.append(
                    MaterialLine(
                        id=mat_id,
                        part_id=part.id,
                        description=f"{material_item['sku_code']} ({material_item['alloy']}, area estimate x1.25)",
                        quantity_basis="per_unit",
                        batch_size=Decimal("1"),
                        consumed_quantity=consumed_m2,
                        unit="m2",
                        unit_cost=price_per_m2,
                        evidence=Evidence(
                            reviewed=False,
                            source=f"MaterialCatalog {material_item['sku_code']} rev {material_item['revision']}",
                            status="assumption",
                            note=(
                                f"Unnested bounding-box area x1.25 allowance at {_dec_str(price_per_m2)} "
                                f"{base_plan.currency}/m2.{inv_note} Run a verified sheet nest to lock whole-sheet cost."
                            ),
                            provenance=mat_prov,
                        ),
                    )
                )
                existing_mat_ids.add(mat_id)
                materials_added += 1
                material_mode = "area_estimate"

    next_plan = base_plan.model_copy(update={"operations": updated_ops, "materials": materials})
    validated = QuotePlan.model_validate(next_plan.model_dump())

    pricing_summary: dict[str, Any] = {
        "auto_pricer_version": AUTO_PRICER_VERSION,
        "rate_book": {
            "key": rate_book.get("key"),
            "revision": rate_book.get("revision"),
            "name": rb_name,
            "calibration_status": rb_cal,
            "is_guardrail_template": rate_book.get("key") is None,
        },
        "inferred_material": {
            "material_family": eff_family,
            "alloy": inferred_spec.get("alloy"),
            "thickness_mm": _dec_str(eff_thickness) if eff_thickness is not None else None,
            "material_source": inferred_spec.get("material_source"),
            "thickness_source": inferred_spec.get("thickness_source"),
        },
        "matched_material": (
            {
                "key": material_item.get("key"),
                "revision": material_item.get("revision"),
                "sku_code": material_item.get("sku_code"),
                "material_family": material_item.get("material_family"),
                "alloy": material_item.get("alloy"),
                "nominal_thickness_mm": material_item.get("nominal_thickness_mm"),
                "sheet_width_mm": material_item.get("sheet_width_mm"),
                "sheet_height_mm": material_item.get("sheet_height_mm"),
                "computed_sheet_price": _dec_str(sheet_price_from_catalog_item(material_item) or Decimal("0")),
                "currency": material_item.get("currency"),
                "pricing_source": material_item.get("pricing_source", "catalog"),
                "inventory_pricing": material_item.get("inventory_pricing"),
            }
            if material_item
            else None
        ),
        "laser_speed_resolution": {
            "mode": laser_lookup["mode"],
            "speed_mm_per_second": (
                _dec_str(laser_lookup["speed_mm_per_second"])
                if laser_lookup.get("speed_mm_per_second") is not None
                else None
            ),
            "pierce_seconds": (
                _dec_str(laser_lookup["pierce_seconds"]) if laser_lookup.get("pierce_seconds") is not None else None
            ),
            "note": laser_lookup["note"],
        },
        "material_allocation_mode": material_mode,
        "operations_priced": operations_priced,
        "operations_skipped_reviewed": operations_skipped_reviewed,
        "materials_added": materials_added,
        "nest_summary": (
            {
                "status": nest_result.get("status"),
                "solver_tier": nest_result.get("solver_tier"),
                "sheet_count": nest_result.get("sheet_count"),
                "true_area_utilization_pct": (nest_result.get("validation_report") or {}).get(
                    "true_area_utilization_pct"
                ),
                "part_in_hole_count": (nest_result.get("validation_report") or {}).get("part_in_hole_count", 0),
                "gross_cost": (nest_result.get("cost_by_currency") or {}).get(base_plan.currency),
                "remnant_credit": (nest_result.get("remnant_credit_by_currency") or {}).get(base_plan.currency, "0"),
                "net_cost": (nest_result.get("net_cost_by_currency") or {}).get(base_plan.currency),
                "nest_file_id": nest_file_id,
            }
            if nest_result
            else None
        ),
        "warnings": warnings,
    }
    return validated, pricing_summary
