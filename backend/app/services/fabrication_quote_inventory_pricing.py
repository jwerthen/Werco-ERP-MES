"""Live inventory pricing resolution and catalog sync for Fabrication Quoting MaterialCatalog.

Resolves real tenant-scoped inventory material prices from ERP ``Part``, company-owned
``InventoryItem`` lots (AS9100D 8.5.3: never customer-furnished or supplier-consigned stock),
and committed ``PurchaseOrder`` history.

Pricing waterfall per matched ERP Part (strict, transparent):
1. ``inventory_on_hand`` — quantity-weighted average ``unit_cost`` across active, available,
   company-owned ``InventoryItem`` lots with ``quantity_on_hand > 0`` and ``unit_cost > 0``.
2. ``inventory_latest_po`` — quantity-weighted ``unit_price`` from the most recent committed
   purchase order (approved / sent / partial / received / closed, not deleted).
3. ``inventory_standard_cost`` — ``Part.standard_cost`` (or ``Part.material_cost``) when > 0.

Matching from a ``FabricationMaterialCatalog`` SKU to an ERP ``Part`` is fail-closed:
- Tier 1 (``exact_sku``): exact case-insensitive match between ``catalog.sku_code`` and ``Part.part_number``.
- Tier 2 (``sheet_spec``): physical sheet agreement via ``sheet_stock_spec`` — exact canonical
  alloy grade + thickness within +/-0.12 mm + sorted sheet dimensions within +/-13 mm.
- UOM safety gate: only maps compatible sheet/mass units (``sheets``, ``each``, ``pounds``,
  ``kilograms``); refuses incompatible UOMs (e.g. ``gallons``, ``inches``, ``feet``) so a
  per-inch or per-gallon cost is never applied as a per-sheet price.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_
from sqlalchemy.orm import Session

from app.models.fabrication_quote_catalog import FabricationMaterialCatalog
from app.models.inventory import InventoryItem, OwnershipType
from app.models.part import MATERIAL_SUPPLY_PART_TYPES, Part, uom_label
from app.models.purchasing import POStatus, PurchaseOrder, PurchaseOrderLine, Vendor
from app.models.user import User
from app.schemas.fabrication_quote_catalog import SaveFabricationMaterialCatalogItem
from app.services.sheet_stock_spec import (
    canonical_alloy,
    derive_sheet_spec,
    dims_inches,
    is_sheet_like,
    thickness_inches,
)

_COMMITTED_PO_STATUSES = (
    POStatus.APPROVED,
    POStatus.SENT,
    POStatus.PARTIAL,
    POStatus.RECEIVED,
    POStatus.CLOSED,
)

_MM_PER_INCH = Decimal("25.4")
_THICKNESS_TOL_MM = Decimal("0.12")
_DIM_TOL_MM = Decimal("13.0")

# Extended alloy canonicalization complementing sheet_stock_spec.canonical_alloy for
# aerospace/precision sheet grades present in FabricationMaterialCatalog (e.g. A1008, 2024, Ti-6Al-4V).
_EXTRA_ALLOY_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"\bTI[-\s]?6AL[-\s]?4V\b", re.I), "TI-6AL-4V", "titanium"),
    (re.compile(r"\b15[-\s]?5\s*PH\b", re.I), "15-5PH", "stainless_steel"),
    (re.compile(r"\b17[-\s]?4\s*PH\b", re.I), "17-4PH", "stainless_steel"),
    (re.compile(r"\bA1008\b", re.I), "CRS", "carbon_steel"),
    (re.compile(r"\bA1011\b", re.I), "HRS", "carbon_steel"),
    (re.compile(r"\bCRPO\b", re.I), "CRS", "carbon_steel"),
    (re.compile(r"\bHRPO\b", re.I), "HRS", "carbon_steel"),
    (re.compile(r"\b2024\b", re.I), "2024", "aluminum"),
    (re.compile(r"\b3003\b", re.I), "3003", "aluminum"),
    (re.compile(r"\b301\b", re.I), "301", "stainless_steel"),
    (re.compile(r"\b321\b", re.I), "321", "stainless_steel"),
    (re.compile(r"\bC110\b", re.I), "C110", "copper_brass"),
    (re.compile(r"\bC260\b", re.I), "C260", "copper_brass"),
    (re.compile(r"\bC360\b", re.I), "C360", "copper_brass"),
    (re.compile(r"\b4130\b", re.I), "4130", "carbon_steel"),
)

_CANONICAL_TO_FAMILY: dict[str, str] = {
    "6061": "aluminum",
    "5052": "aluminum",
    "7075": "aluminum",
    "2024": "aluminum",
    "3003": "aluminum",
    "304": "stainless_steel",
    "304L": "stainless_steel",
    "316": "stainless_steel",
    "316L": "stainless_steel",
    "301": "stainless_steel",
    "321": "stainless_steel",
    "17-4PH": "stainless_steel",
    "15-5PH": "stainless_steel",
    "A36": "carbon_steel",
    "A514": "carbon_steel",
    "A572": "carbon_steel",
    "AR400": "carbon_steel",
    "AR500": "carbon_steel",
    "1018": "carbon_steel",
    "4130": "carbon_steel",
    "4140": "carbon_steel",
    "CRS": "carbon_steel",
    "HRS": "carbon_steel",
    "CS": "carbon_steel",
    "TI-6AL-4V": "titanium",
    "C110": "copper_brass",
    "C260": "copper_brass",
    "C360": "copper_brass",
}

_FAMILY_DENSITY_KG_M3: dict[str, Decimal] = {
    "aluminum": Decimal("2700"),
    "carbon_steel": Decimal("7850"),
    "stainless_steel": Decimal("7930"),
    "titanium": Decimal("4430"),
    "copper_brass": Decimal("8500"),
}

_SOURCE_PRIORITY: dict[str, int] = {
    "inventory_on_hand": 0,
    "inventory_latest_po": 1,
    "inventory_standard_cost": 2,
}


def _q(val: Decimal, places: str = "0.0001") -> Decimal:
    return val.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def _dec_str(val: Optional[Decimal]) -> Optional[str]:
    if val is None:
        return None
    d = _q(val, "0.0001")
    text = format(d.normalize(), "f") if d != 0 else "0"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _to_pos_decimal(value: Any) -> Optional[Decimal]:
    if value is None:
        return None
    try:
        d = Decimal(str(value))
    except Exception:
        return None
    if not d.is_finite() or d <= 0:
        return None
    return d


def _normalize_sku(code: Optional[str]) -> str:
    return (code or "").strip().upper()


def _extract_alloy_and_family(text: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    raw = (text or "").strip()
    if not raw:
        return None, None
    # Check extended aerospace/precision patterns first (e.g., A1008 -> CRS, Ti-6Al-4V)
    for pattern, canon, fam in _EXTRA_ALLOY_PATTERNS:
        if pattern.search(raw):
            return canon, fam
    base = canonical_alloy(raw)
    if base:
        return base, _CANONICAL_TO_FAMILY.get(base)
    return None, None


def _map_uom_to_price_unit(part_uom: Any, *, sheet_like: bool) -> Optional[str]:
    label = uom_label(part_uom)
    if label in ("sheets", "sheet"):
        return "sheet"
    if label in ("pounds", "pound", "lb", "lbs"):
        return "lb"
    if label in ("kilograms", "kilogram", "kg", "kgs"):
        return "kg"
    if label in ("each", "ea", ""):
        return "sheet" if sheet_like else "each"
    # Refuse incompatible units (feet, inches, gallons, liters) for sheet/plate pricing.
    return None


@dataclass(frozen=True)
class InventoryPartPrice:
    part_id: int
    part_number: str
    part_name: str
    price_source: str  # inventory_on_hand | inventory_latest_po | inventory_standard_cost
    unit_cost: Decimal
    price_unit: str  # sheet | lb | kg | each
    on_hand_qty: Decimal
    available_qty: Decimal
    lot_count: int
    latest_received_date: Optional[date]
    po_number: Optional[str]
    po_date: Optional[date]
    vendor_name: Optional[str]
    # Parsed physical sheet spec (when flat sheet/plate stock)
    sheet_like: bool
    canonical_alloy: Optional[str]
    material_family: Optional[str]
    thickness_mm: Optional[Decimal]
    gauge_label: Optional[str]
    sheet_width_mm: Optional[Decimal]
    sheet_height_mm: Optional[Decimal]


def build_inventory_price_index(db: Session, company_id: int) -> List[InventoryPartPrice]:
    """Load priced, active, company-owned material Parts for ``company_id`` in bounded queries."""
    parts: List[Part] = (
        db.query(Part)
        .filter(
            Part.company_id == company_id,
            Part.part_type.in_(MATERIAL_SUPPLY_PART_TYPES),
            Part.is_deleted.is_(False),
            Part.is_active.is_(True),
        )
        .all()
    )
    if not parts:
        return []

    part_ids = [p.id for p in parts]

    # 1. Company-owned, active, available inventory lots (AS9100D 8.5.3 owned-property exclusion).
    inv_rows = (
        db.query(
            InventoryItem.part_id,
            InventoryItem.quantity_on_hand,
            InventoryItem.quantity_available,
            InventoryItem.unit_cost,
            InventoryItem.received_date,
            InventoryItem.po_number,
            InventoryItem.supplier_id,
        )
        .filter(
            InventoryItem.company_id == company_id,
            InventoryItem.part_id.in_(part_ids),
            InventoryItem.is_active.is_(True),
            InventoryItem.status == "available",
            InventoryItem.ownership == OwnershipType.COMPANY.value,
        )
        .all()
    )

    # Aggregate on-hand lots in Python with Decimal precision (avoids SQLite/PG numeric float drift).
    on_hand_by_part: Dict[int, Dict[str, Any]] = {}
    vendor_ids: set[int] = {p.primary_supplier_id for p in parts if p.primary_supplier_id}
    for row in inv_rows:
        pid = int(row.part_id)
        qty_on_hand = _to_pos_decimal(row.quantity_on_hand)
        qty_avail = _to_pos_decimal(row.quantity_available) or Decimal("0")
        unit_cost = _to_pos_decimal(row.unit_cost)
        if row.supplier_id:
            vendor_ids.add(int(row.supplier_id))
        bucket = on_hand_by_part.setdefault(
            pid,
            {
                "total_qty": Decimal("0"),
                "avail_qty": Decimal("0"),
                "priced_qty": Decimal("0"),
                "priced_value": Decimal("0"),
                "lot_count": 0,
                "latest_received": None,
                "latest_po_number": None,
                "latest_supplier_id": None,
            },
        )
        if qty_on_hand is not None:
            bucket["total_qty"] += qty_on_hand
            bucket["avail_qty"] += qty_avail
            bucket["lot_count"] += 1
            if unit_cost is not None:
                bucket["priced_qty"] += qty_on_hand
                bucket["priced_value"] += qty_on_hand * unit_cost
            rec_dt = row.received_date
            rec_date = rec_dt.date() if isinstance(rec_dt, datetime) else rec_dt
            if rec_date is not None and (bucket["latest_received"] is None or rec_date >= bucket["latest_received"]):
                bucket["latest_received"] = rec_date
                if row.po_number:
                    bucket["latest_po_number"] = str(row.po_number).strip()
                if row.supplier_id:
                    bucket["latest_supplier_id"] = int(row.supplier_id)
            elif bucket["latest_po_number"] is None and row.po_number:
                bucket["latest_po_number"] = str(row.po_number).strip()
                if row.supplier_id:
                    bucket["latest_supplier_id"] = int(row.supplier_id)

    # 2. Committed purchase order lines for fallback / latest PO pricing.
    po_rows = (
        db.query(
            PurchaseOrderLine.part_id,
            PurchaseOrderLine.quantity_ordered,
            PurchaseOrderLine.unit_price,
            PurchaseOrder.id.label("po_id"),
            PurchaseOrder.po_number,
            PurchaseOrder.order_date,
            PurchaseOrder.created_at,
            PurchaseOrder.vendor_id,
        )
        .join(
            PurchaseOrder,
            and_(
                PurchaseOrder.id == PurchaseOrderLine.purchase_order_id,
                PurchaseOrder.company_id == company_id,
                PurchaseOrder.is_deleted.is_(False),
                PurchaseOrder.status.in_(_COMMITTED_PO_STATUSES),
            ),
        )
        .filter(
            PurchaseOrderLine.company_id == company_id,
            PurchaseOrderLine.part_id.in_(part_ids),
        )
        .all()
    )

    # Group per (part_id, po_id) so split lines on one PO are quantity-weighted before picking latest PO.
    po_grouped: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for row in po_rows:
        qty = _to_pos_decimal(row.quantity_ordered)
        price = _to_pos_decimal(row.unit_price)
        if qty is None or price is None:
            continue
        po_date = row.order_date or (row.created_at.date() if isinstance(row.created_at, datetime) else None)
        if po_date is None:
            continue
        if row.vendor_id:
            vendor_ids.add(int(row.vendor_id))
        key = (int(row.part_id), int(row.po_id))
        entry = po_grouped.setdefault(
            key,
            {
                "part_id": int(row.part_id),
                "po_id": int(row.po_id),
                "po_number": str(row.po_number or "").strip() or None,
                "po_date": po_date,
                "created_at": row.created_at or datetime.min,
                "vendor_id": int(row.vendor_id) if row.vendor_id else None,
                "qty": Decimal("0"),
                "ext": Decimal("0"),
            },
        )
        entry["qty"] += qty
        entry["ext"] += qty * price

    latest_po_by_part: Dict[int, Dict[str, Any]] = {}
    for entry in po_grouped.values():
        pid = entry["part_id"]
        rank = (entry["po_date"], entry["created_at"], entry["po_id"])
        existing = latest_po_by_part.get(pid)
        if existing is None or rank > existing["_rank"]:
            entry["_rank"] = rank
            entry["unit_price"] = entry["ext"] / entry["qty"]
            latest_po_by_part[pid] = entry

    # 3. Vendor name lookup (company-scoped).
    vendor_names: Dict[int, str] = {}
    if vendor_ids:
        v_rows = (
            db.query(Vendor.id, Vendor.name)
            .filter(Vendor.company_id == company_id, Vendor.id.in_(list(vendor_ids)))
            .all()
        )
        vendor_names = {int(v.id): str(v.name) for v in v_rows if v.name}

    results: List[InventoryPartPrice] = []
    for part in parts:
        sheet_flag = is_sheet_like(part.part_number, part.name, part.description)
        price_unit = _map_uom_to_price_unit(part.unit_of_measure, sheet_like=sheet_flag)
        if price_unit is None:
            continue

        oh = on_hand_by_part.get(part.id)
        po = latest_po_by_part.get(part.id)

        price_source: Optional[str] = None
        resolved_cost: Optional[Decimal] = None
        po_number: Optional[str] = None
        po_date_val: Optional[date] = None
        vendor_id: Optional[int] = part.primary_supplier_id

        if oh and oh["priced_qty"] > 0:
            price_source = "inventory_on_hand"
            resolved_cost = oh["priced_value"] / oh["priced_qty"]
            po_number = oh["latest_po_number"]
            if oh["latest_supplier_id"]:
                vendor_id = oh["latest_supplier_id"]
        elif po is not None:
            price_source = "inventory_latest_po"
            resolved_cost = po["unit_price"]
            po_number = po["po_number"]
            po_date_val = po["po_date"]
            if po["vendor_id"]:
                vendor_id = po["vendor_id"]
        else:
            std = _to_pos_decimal(part.standard_cost) or _to_pos_decimal(part.material_cost)
            if std is not None:
                price_source = "inventory_standard_cost"
                resolved_cost = std

        if price_source is None or resolved_cost is None:
            continue

        # Derive structured sheet dimensions & alloy when available.
        spec = derive_sheet_spec(part.part_number, part.name)
        t_in = thickness_inches(spec.thickness) if spec.thickness else None
        t_mm = _q(Decimal(str(t_in)) * _MM_PER_INCH, "0.001") if t_in is not None else None
        dims_in = dims_inches(spec.sheet_size) if spec.sheet_size else None
        w_mm = _q(Decimal(str(dims_in[0])) * _MM_PER_INCH, "0.1") if dims_in is not None else None
        h_mm = _q(Decimal(str(dims_in[1])) * _MM_PER_INCH, "0.1") if dims_in is not None else None
        gauge_lbl = spec.thickness if spec.thickness and "ga" in spec.thickness.lower() else None

        combined_text = f"{part.part_number or ''} {part.name or ''} {part.description or ''}"
        alloy_tok, fam = _extract_alloy_and_family(combined_text)

        results.append(
            InventoryPartPrice(
                part_id=int(part.id),
                part_number=str(part.part_number),
                part_name=str(part.name or part.part_number),
                price_source=price_source,
                unit_cost=_q(resolved_cost, "0.0001"),
                price_unit=price_unit,
                on_hand_qty=_q(oh["total_qty"], "0.0001") if oh else Decimal("0"),
                available_qty=_q(oh["avail_qty"], "0.0001") if oh else Decimal("0"),
                lot_count=int(oh["lot_count"]) if oh else 0,
                latest_received_date=oh["latest_received"] if oh else None,
                po_number=po_number,
                po_date=po_date_val,
                vendor_name=vendor_names.get(vendor_id) if vendor_id else None,
                sheet_like=sheet_flag,
                canonical_alloy=alloy_tok,
                material_family=fam,
                thickness_mm=t_mm,
                gauge_label=gauge_lbl,
                sheet_width_mm=w_mm,
                sheet_height_mm=h_mm,
            )
        )
    return results


def _match_catalog_item_to_inventory(
    item: Dict[str, Any],
    *,
    by_sku: Dict[str, InventoryPartPrice],
    sheet_candidates: List[InventoryPartPrice],
) -> Tuple[Optional[InventoryPartPrice], Optional[str]]:
    """Fail-closed match of one MaterialCatalog item to an InventoryPartPrice."""
    # Tier 1: exact normalized SKU / part_number match
    sku_key = _normalize_sku(item.get("sku_code"))
    if sku_key and sku_key in by_sku:
        return by_sku[sku_key], "exact_sku"

    # Tier 2: physical sheet spec agreement (alloy + thickness + sorted W x H)
    if str(item.get("form") or "sheet").lower() not in ("sheet", "plate"):
        return None, None
    cat_alloy, _ = _extract_alloy_and_family(f"{item.get('alloy') or ''} {item.get('spec') or ''}")
    cat_t = _to_pos_decimal(item.get("nominal_thickness_mm"))
    cat_w = _to_pos_decimal(item.get("sheet_width_mm"))
    cat_h = _to_pos_decimal(item.get("sheet_height_mm"))
    if not cat_alloy or cat_t is None or cat_w is None or cat_h is None:
        return None, None
    cat_low, cat_high = (cat_w, cat_h) if cat_w <= cat_h else (cat_h, cat_w)

    matches: List[Tuple[Tuple[int, int, Decimal, Decimal], InventoryPartPrice]] = []
    for cand in sheet_candidates:
        if cand.canonical_alloy != cat_alloy:
            continue
        if cand.thickness_mm is None or cand.sheet_width_mm is None or cand.sheet_height_mm is None:
            continue
        t_diff = abs(cand.thickness_mm - cat_t)
        if t_diff > _THICKNESS_TOL_MM:
            continue
        cand_low, cand_high = (
            (cand.sheet_width_mm, cand.sheet_height_mm)
            if cand.sheet_width_mm <= cand.sheet_height_mm
            else (cand.sheet_height_mm, cand.sheet_width_mm)
        )
        dim_diff = max(abs(cand_low - cat_low), abs(cand_high - cat_high))
        if dim_diff > _DIM_TOL_MM:
            continue
        # Rank: prefer on-hand > latest PO > standard cost, then positive stock, then closest thickness & dims
        rank = (
            _SOURCE_PRIORITY.get(cand.price_source, 9),
            0 if cand.on_hand_qty > 0 else 1,
            t_diff,
            dim_diff,
        )
        matches.append((rank, cand))

    if not matches:
        return None, None
    matches.sort(key=lambda pair: pair[0])
    return matches[0][1], "sheet_spec"


def _unimported_inventory_sheets(
    index: List[InventoryPartPrice],
    matched_part_ids: set[int],
    existing_skus: set[str],
) -> List[InventoryPartPrice]:
    """Stocked sheet/plate inventory Parts with full parsed specs & pricing not yet in MaterialCatalog."""
    candidates: List[InventoryPartPrice] = []
    for entry in index:
        if entry.part_id in matched_part_ids:
            continue
        if _normalize_sku(entry.part_number) in existing_skus:
            continue
        if not entry.sheet_like:
            continue
        if (
            not entry.canonical_alloy
            or not entry.material_family
            or entry.thickness_mm is None
            or entry.sheet_width_mm is None
            or entry.sheet_height_mm is None
        ):
            continue
        candidates.append(entry)
    candidates.sort(key=lambda c: (_SOURCE_PRIORITY.get(c.price_source, 9), c.part_number))
    return candidates


def overlay_inventory_pricing(
    db: Session,
    company_id: int,
    catalog_items: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Enrich serialized MaterialCatalog items with live inventory pricing when available.

    Preserves the immutable catalog snapshot under ``catalog_effective_unit_cost`` and
    ``catalog_price_unit`` while setting ``effective_unit_cost`` / ``price_unit`` to the
    resolved inventory price and attaching a full ``inventory_pricing`` provenance block.
    """
    index = build_inventory_price_index(db, company_id)
    by_sku: Dict[str, InventoryPartPrice] = {}
    for entry in index:
        sku_k = _normalize_sku(entry.part_number)
        existing = by_sku.get(sku_k)
        if existing is None or _SOURCE_PRIORITY.get(entry.price_source, 9) < _SOURCE_PRIORITY.get(
            existing.price_source, 9
        ):
            by_sku[sku_k] = entry
    sheet_candidates = [e for e in index if e.sheet_like and e.canonical_alloy and e.thickness_mm is not None]

    matched_part_ids: set[int] = set()
    existing_skus: set[str] = {_normalize_sku(item.get("sku_code")) for item in catalog_items}
    enriched: List[Dict[str, Any]] = []
    matched_count = 0
    on_hand_count = 0
    po_count = 0
    std_count = 0

    for item in catalog_items:
        copy = dict(item)
        catalog_eff = copy.get("effective_unit_cost")
        catalog_unit = copy.get("price_unit")
        copy["catalog_effective_unit_cost"] = catalog_eff
        copy["catalog_price_unit"] = catalog_unit

        match, method = _match_catalog_item_to_inventory(copy, by_sku=by_sku, sheet_candidates=sheet_candidates)
        if match is not None and method is not None:
            matched_count += 1
            matched_part_ids.add(match.part_id)
            if match.price_source == "inventory_on_hand":
                on_hand_count += 1
            elif match.price_source == "inventory_latest_po":
                po_count += 1
            else:
                std_count += 1

            copy["effective_unit_cost"] = _dec_str(match.unit_cost)
            copy["price_unit"] = match.price_unit
            copy["pricing_source"] = match.price_source
            copy["inventory_pricing"] = {
                "matched": True,
                "match_method": method,
                "price_source": match.price_source,
                "part_id": match.part_id,
                "part_number": match.part_number,
                "part_name": match.part_name,
                "unit_cost": _dec_str(match.unit_cost),
                "price_unit": match.price_unit,
                "on_hand_qty": _dec_str(match.on_hand_qty),
                "available_qty": _dec_str(match.available_qty),
                "lot_count": match.lot_count,
                "latest_received_date": match.latest_received_date.isoformat() if match.latest_received_date else None,
                "po_number": match.po_number,
                "po_date": match.po_date.isoformat() if match.po_date else None,
                "vendor_name": match.vendor_name,
                "catalog_effective_unit_cost": catalog_eff,
                "catalog_price_unit": catalog_unit,
            }
        else:
            copy["pricing_source"] = "catalog"
            copy["inventory_pricing"] = None

        enriched.append(copy)

    unimported = _unimported_inventory_sheets(index, matched_part_ids, existing_skus)
    summary = {
        "enabled": True,
        "total_catalog_items": len(catalog_items),
        "matched_count": matched_count,
        "on_hand_count": on_hand_count,
        "latest_po_count": po_count,
        "standard_cost_count": std_count,
        "catalog_fallback_count": len(catalog_items) - matched_count,
        "unimported_inventory_sheet_count": len(unimported),
    }
    return enriched, summary


def _source_label(source: str) -> str:
    return {
        "inventory_on_hand": "company-owned on-hand inventory weighted average",
        "inventory_latest_po": "latest committed PO unit price",
        "inventory_standard_cost": "ERP inventory part standard cost",
    }.get(source, source)


def sync_inventory_pricing_to_catalog(
    db: Session,
    company_id: int,
    user: User,
    *,
    effective_from: Optional[date] = None,
    import_missing_sheets: bool = True,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Snapshot live inventory prices into append-only MaterialCatalog revisions and
    optionally import priced stocked sheet/plate Parts not yet in the catalog.
    """
    from app.services import fabrication_quote_catalog_service as catalog_service

    eff_date = effective_from or date.today()
    current_catalog = catalog_service.list_materials(
        db, company_id, as_of=eff_date, page=1, per_page=200, use_inventory_pricing=False
    )["items"]
    index = build_inventory_price_index(db, company_id)

    by_sku: Dict[str, InventoryPartPrice] = {}
    for entry in index:
        sku_k = _normalize_sku(entry.part_number)
        existing = by_sku.get(sku_k)
        if existing is None or _SOURCE_PRIORITY.get(entry.price_source, 9) < _SOURCE_PRIORITY.get(
            existing.price_source, 9
        ):
            by_sku[sku_k] = entry
    sheet_candidates = [e for e in index if e.sheet_like and e.canonical_alloy and e.thickness_mm is not None]

    # Fetch raw ORM latest rows for metadata preservation when appending a revision.
    latest_orm_by_key: Dict[str, FabricationMaterialCatalog] = {}
    for item in current_catalog:
        row = (
            db.query(FabricationMaterialCatalog)
            .filter(
                FabricationMaterialCatalog.company_id == company_id,
                FabricationMaterialCatalog.key == item["key"],
                FabricationMaterialCatalog.revision == item["revision"],
            )
            .first()
        )
        if row is not None:
            latest_orm_by_key[str(row.key)] = row

    matched_part_ids: set[int] = set()
    existing_skus: set[str] = {_normalize_sku(item.get("sku_code")) for item in current_catalog}

    updated_items: List[Dict[str, Any]] = []
    unchanged_skus: List[str] = []
    imported_items: List[Dict[str, Any]] = []

    for item in current_catalog:
        match, method = _match_catalog_item_to_inventory(item, by_sku=by_sku, sheet_candidates=sheet_candidates)
        if match is None or method is None:
            continue
        matched_part_ids.add(match.part_id)

        cur_eff = Decimal(str(item["effective_unit_cost"]))
        cur_unit = str(item["price_unit"])
        price_diff = abs(cur_eff - match.unit_cost)
        if price_diff <= Decimal("0.0001") and cur_unit == match.price_unit:
            unchanged_skus.append(str(item["sku_code"]))
            continue

        orm_row = latest_orm_by_key.get(str(item["key"]))
        if orm_row is None:
            continue

        note_parts = [
            f"Synced from ERP inventory part {match.part_number} ({_source_label(match.price_source)}: "
            f"${_dec_str(match.unit_cost)}/{match.price_unit}, matched via {method})."
        ]
        if match.on_hand_qty > 0:
            note_parts.append(f"On hand: {_dec_str(match.on_hand_qty)} ({match.lot_count} lot(s)).")
        if match.po_number:
            note_parts.append(f"PO ref: {match.po_number}.")

        save_payload = SaveFabricationMaterialCatalogItem(
            key=orm_row.key,
            expected_revision=int(orm_row.revision),
            sku_code=orm_row.sku_code,
            material_family=orm_row.material_family,
            alloy=orm_row.alloy,
            spec=orm_row.spec,
            form=orm_row.form,
            gauge_label=orm_row.gauge_label,
            nominal_thickness_mm=Decimal(str(orm_row.nominal_thickness_mm)),
            thickness_tolerance_mm=(
                Decimal(str(orm_row.thickness_tolerance_mm)) if orm_row.thickness_tolerance_mm is not None else None
            ),
            sheet_width_mm=Decimal(str(orm_row.sheet_width_mm)) if orm_row.sheet_width_mm is not None else None,
            sheet_height_mm=Decimal(str(orm_row.sheet_height_mm)) if orm_row.sheet_height_mm is not None else None,
            density_kg_m3=Decimal(str(orm_row.density_kg_m3)) if orm_row.density_kg_m3 is not None else None,
            currency=orm_row.currency,
            base_unit_price=match.unit_cost,
            alloy_surcharge=Decimal("0"),
            freight_per_unit=Decimal("0"),
            scrap_credit_pct=Decimal(str(orm_row.scrap_credit_pct)),
            price_unit=match.price_unit,  # type: ignore[arg-type]
            effective_from=eff_date,
            valid_until=None,
            supplier_name=match.vendor_name or orm_row.supplier_name,
            is_stocked=True if match.on_hand_qty > 0 else bool(orm_row.is_stocked),
            grain_restricted=bool(orm_row.grain_restricted),
            evidence_note=" ".join(note_parts),
        )
        if dry_run:
            updated_items.append(
                {
                    "sku_code": orm_row.sku_code,
                    "part_number": match.part_number,
                    "match_method": method,
                    "price_source": match.price_source,
                    "previous_unit_cost": _dec_str(cur_eff),
                    "previous_price_unit": cur_unit,
                    "new_unit_cost": _dec_str(match.unit_cost),
                    "new_price_unit": match.price_unit,
                }
            )
        else:
            saved = catalog_service.append_material(db, company_id, user, save_payload)
            updated_items.append(
                {
                    "sku_code": saved["sku_code"],
                    "revision": saved["revision"],
                    "part_number": match.part_number,
                    "match_method": method,
                    "price_source": match.price_source,
                    "previous_unit_cost": _dec_str(cur_eff),
                    "previous_price_unit": cur_unit,
                    "new_unit_cost": saved["effective_unit_cost"],
                    "new_price_unit": saved["price_unit"],
                }
            )

    if import_missing_sheets:
        unimported = _unimported_inventory_sheets(index, matched_part_ids, existing_skus)
        for cand in unimported:
            form_val: str = "plate" if "PLATE" in f"{cand.part_number} {cand.part_name}".upper() else "sheet"
            density = _FAMILY_DENSITY_KG_M3.get(cand.material_family or "")
            note_parts = [
                f"Imported from ERP inventory part {cand.part_number} ({cand.part_name}) using "
                f"{_source_label(cand.price_source)}: ${_dec_str(cand.unit_cost)}/{cand.price_unit}."
            ]
            if cand.on_hand_qty > 0:
                note_parts.append(f"On hand: {_dec_str(cand.on_hand_qty)}.")
            if cand.po_number:
                note_parts.append(f"PO ref: {cand.po_number}.")

            create_payload = SaveFabricationMaterialCatalogItem(
                sku_code=cand.part_number[:80],
                material_family=cand.material_family,  # type: ignore[arg-type]
                alloy=cand.canonical_alloy or "OTHER",
                spec=None,
                form=form_val,  # type: ignore[arg-type]
                gauge_label=cand.gauge_label,
                nominal_thickness_mm=cand.thickness_mm,  # type: ignore[arg-type]
                sheet_width_mm=cand.sheet_width_mm,
                sheet_height_mm=cand.sheet_height_mm,
                density_kg_m3=density,
                currency="USD",
                base_unit_price=cand.unit_cost,
                alloy_surcharge=Decimal("0"),
                freight_per_unit=Decimal("0"),
                scrap_credit_pct=Decimal("0"),
                price_unit=cand.price_unit,  # type: ignore[arg-type]
                effective_from=eff_date,
                valid_until=None,
                supplier_name=cand.vendor_name,
                is_stocked=cand.on_hand_qty > 0,
                grain_restricted=False,
                evidence_note=" ".join(note_parts),
            )
            if dry_run:
                imported_items.append(
                    {
                        "sku_code": create_payload.sku_code,
                        "part_number": cand.part_number,
                        "material_family": cand.material_family,
                        "alloy": cand.canonical_alloy,
                        "nominal_thickness_mm": _dec_str(cand.thickness_mm),
                        "price_source": cand.price_source,
                        "unit_cost": _dec_str(cand.unit_cost),
                        "price_unit": cand.price_unit,
                    }
                )
            else:
                saved = catalog_service.append_material(db, company_id, user, create_payload)
                imported_items.append(
                    {
                        "sku_code": saved["sku_code"],
                        "revision": saved["revision"],
                        "part_number": cand.part_number,
                        "material_family": saved["material_family"],
                        "alloy": saved["alloy"],
                        "nominal_thickness_mm": saved["nominal_thickness_mm"],
                        "price_source": cand.price_source,
                        "unit_cost": saved["effective_unit_cost"],
                        "price_unit": saved["price_unit"],
                    }
                )

    return {
        "dry_run": dry_run,
        "effective_from": eff_date.isoformat(),
        "updated_count": len(updated_items),
        "imported_count": len(imported_items),
        "unchanged_count": len(unchanged_skus),
        "updated_items": updated_items,
        "imported_items": imported_items,
        "unchanged_skus": unchanged_skus,
    }


def format_inventory_pricing_note(material_item: Optional[Dict[str, Any]]) -> str:
    """Short provenance snippet for auto-pricer MaterialLine notes when priced from inventory."""
    if not material_item:
        return ""
    inv = material_item.get("inventory_pricing")
    if not isinstance(inv, dict) or not inv.get("matched"):
        return ""
    src = _source_label(str(inv.get("price_source") or "inventory"))
    pnum = inv.get("part_number") or "inventory"
    oh = inv.get("on_hand_qty")
    stock_suffix = f" ({oh} on hand)" if oh and str(oh) != "0" else ""
    return f" Priced from live ERP inventory {pnum} via {src}{stock_suffix}."
