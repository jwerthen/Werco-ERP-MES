"""Bounded, deterministic quote nesting (T0 conservative envelope & T1 true-shape
+ part-in-hole) with an independent geometry/grain/spacing/demand validator and
optional guillotine remnant-drop credit economics.

This produces feasible material estimates for quoting, not optimality proofs or
production NC programs. Coordinates and spacing are millimetres. Polygons must
already represent reviewed flats.
"""

from __future__ import annotations

import math
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

EPS = 1e-7
MAX_INSTANCES = 500
MAX_VERTICES = 2000
MAX_CANDIDATE_TESTS = 50000


def _number(value: Any, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f"{name} must be a finite number") from None
    if not math.isfinite(number) or number < 0 or (positive and number <= 0) or number > 1e7:
        raise ValueError(f"{name} is outside the supported range")
    return number


def _quantity(value: Any, name: str) -> int:
    number = _number(value, name)
    if number != int(number) or number > MAX_INSTANCES:
        raise ValueError(f"{name} must be an integer from 0 to {MAX_INSTANCES}")
    return int(number)


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(p, a, b):
    return abs(_cross(a, b, p)) <= EPS and all(min(a[i], b[i]) - EPS <= p[i] <= max(a[i], b[i]) + EPS for i in (0, 1))


def _segments_intersect(a, b, c, d, *, proper=False):
    x, y, z, w = _cross(a, b, c), _cross(a, b, d), _cross(c, d, a), _cross(c, d, b)
    if ((x > EPS and y < -EPS) or (x < -EPS and y > EPS)) and ((z > EPS and w < -EPS) or (z < -EPS and w > EPS)):
        return True
    return not proper and any(
        (
            _on_segment(c, a, b),
            _on_segment(d, a, b),
            _on_segment(a, c, d),
            _on_segment(b, c, d),
        )
    )


def _inside(p, poly, *, boundary=True):
    inside = False
    for a, b in zip(poly, poly[1:] + poly[:1]):
        if _on_segment(p, a, b):
            return boundary
        if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]:
            inside = not inside
    return inside


def _poly_area(poly: list[list[float]]) -> float:
    edges = zip(poly, poly[1:] + poly[:1])
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in edges)) / 2.0


def _polygon(raw, name):
    if not isinstance(raw, (list, tuple)) or not 3 <= len(raw) <= MAX_VERTICES:
        raise ValueError(f"{name} must have 3..{MAX_VERTICES} vertices")
    points = []
    for p in raw:
        if not isinstance(p, (list, tuple)) or len(p) != 2 or any(isinstance(v, bool) for v in p):
            raise ValueError(f"{name} vertices must be coordinate pairs")
        try:
            q = [float(p[0]), float(p[1])]
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"{name} coordinates must be finite") from None
        if not all(math.isfinite(v) and abs(v) <= 1e7 for v in q):
            raise ValueError(f"{name} coordinates must be finite and bounded")
        points.append(q)
    if points[0] == points[-1]:
        points.pop()
    if len(points) < 3 or len(set(map(tuple, points))) != len(points):
        raise ValueError(f"{name} contains repeated vertices")
    edges = list(zip(points, points[1:] + points[:1]))
    area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in edges)) / 2
    if area <= EPS:
        raise ValueError(f"{name} has zero area")
    for i, (a, b) in enumerate(edges):
        for j in range(i + 1, len(edges)):
            if j == i + 1 or (i == 0 and j == len(edges) - 1):
                continue
            if _segments_intersect(a, b, *edges[j]):
                raise ValueError(f"{name} is self-intersecting")
    return points


def _rings(item, name):
    outline = item.get("outline")
    if outline is None:
        width = _number(item.get("width_mm"), f"{name}.width_mm", positive=True)
        height = _number(item.get("height_mm"), f"{name}.height_mm", positive=True)
        outline = [[0, 0], [width, 0], [width, height], [0, height]]
    outer = _polygon(outline, name)
    raw_holes = item.get("holes", [])
    if not isinstance(raw_holes, list) or len(raw_holes) > 100:
        raise ValueError(f"{name}.holes is outside the supported range")
    holes = [_polygon(h, f"{name}.hole") for h in raw_holes]
    outer_edges = list(zip(outer, outer[1:] + outer[:1]))
    for i, hole in enumerate(holes):
        if not all(_inside(p, outer, boundary=False) for p in hole):
            raise ValueError(f"{name} has a hole outside its outline")
        edges = list(zip(hole, hole[1:] + hole[:1]))
        if any(_segments_intersect(a, b, c, d) for a, b in edges for c, d in outer_edges):
            raise ValueError(f"{name} has a hole crossing its outline")
        for other in holes[:i]:
            if (
                _inside(hole[0], other)
                or _inside(other[0], hole)
                or any(_segments_intersect(a, b, c, d) for a, b in edges for c, d in zip(other, other[1:] + other[:1]))
            ):
                raise ValueError(f"{name} holes overlap")
    return outer, holes


def _bounds(poly):
    return [
        min(p[0] for p in poly),
        min(p[1] for p in poly),
        max(p[0] for p in poly),
        max(p[1] for p in poly),
    ]


def _rect(bounds):
    x, y, xx, yy = bounds
    return [[x, y], [xx, y], [xx, yy], [x, yy]]


def _point_distance(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    denom = dx * dx + dy * dy
    if denom <= EPS * EPS:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / denom))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _segment_distance(a, b, c, d):
    if _segments_intersect(a, b, c, d):
        return 0.0
    return min(
        _point_distance(a, c, d),
        _point_distance(b, c, d),
        _point_distance(c, a, b),
        _point_distance(d, a, b),
    )


def _rings_min_distance(ring_a, ring_b):
    best = float("inf")
    edges_a = list(zip(ring_a, ring_a[1:] + ring_a[:1]))
    edges_b = list(zip(ring_b, ring_b[1:] + ring_b[:1]))
    for a, b in edges_a:
        for c, d in edges_b:
            dist = _segment_distance(a, b, c, d)
            if dist < best:
                best = dist
                if best <= EPS:
                    return 0.0
    return best


def _fits_stock(bounds, stock, margin):
    rect = _rect(bounds)
    edges = list(zip(rect, rect[1:] + rect[:1]))
    if not all(_inside(p, stock["outline"]) for p in rect):
        return False
    for ring_index, ring in enumerate([stock["outline"]] + stock["holes"]):
        ring_edges = list(zip(ring, ring[1:] + ring[:1]))
        if any(_segments_intersect(a, b, c, d, proper=True) for a, b in edges for c, d in ring_edges):
            return False
        # A concave notch or hole can meet rectangle corners without a proper crossing.
        if any(_inside([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], rect, boundary=False) for a, b in ring_edges):
            return False
        if ring_index and (any(_inside(p, ring) for p in rect) or any(_inside(p, rect) for p in ring)):
            return False
        if margin > 0 and any(
            min(
                _point_distance(a, c, d),
                _point_distance(b, c, d),
                _point_distance(c, a, b),
                _point_distance(d, a, b),
            )
            < margin - EPS
            for a, b in edges
            for c, d in ring_edges
        ):
            return False
    return True


def _separated(a, b, spacing):
    return (
        a[2] + spacing <= b[0] + EPS
        or b[2] + spacing <= a[0] + EPS
        or a[3] + spacing <= b[1] + EPS
        or b[3] + spacing <= a[1] + EPS
    )


def _poly_inside_ring(poly, poly_bounds, ring, ring_bounds, clearance):
    """Return True when ``poly`` lies completely inside ``ring`` with >= ``clearance``."""
    if (
        poly_bounds[0] < ring_bounds[0] + clearance - EPS
        or poly_bounds[1] < ring_bounds[1] + clearance - EPS
        or poly_bounds[2] > ring_bounds[2] - clearance + EPS
        or poly_bounds[3] > ring_bounds[3] - clearance + EPS
    ):
        return False
    allow_boundary = clearance <= EPS
    if not all(_inside(p, ring, boundary=allow_boundary) for p in poly):
        return False
    poly_edges = list(zip(poly, poly[1:] + poly[:1]))
    ring_edges = list(zip(ring, ring[1:] + ring[:1]))
    for a, b in poly_edges:
        mid = [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0]
        if not _inside(mid, ring, boundary=allow_boundary):
            return False
        for c, d in ring_edges:
            if _segments_intersect(a, b, c, d, proper=allow_boundary):
                return False
            if clearance > EPS and _segment_distance(a, b, c, d) < clearance - EPS:
                return False
    # Reject concave reflex vertices of ``ring`` intruding inside ``poly``.
    for p in ring:
        if _inside(p, poly, boundary=False):
            return False
    for c, d in ring_edges:
        if _inside([(c[0] + d[0]) / 2.0, (c[1] + d[1]) / 2.0], poly, boundary=False):
            return False
    return True


def _poly_exterior_separated(poly_a, bounds_a, poly_b, bounds_b, clearance):
    """Return True when ``poly_a`` and ``poly_b`` are exterior-disjoint by >= ``clearance``."""
    if _separated(bounds_a, bounds_b, clearance):
        return True
    edges_a = list(zip(poly_a, poly_a[1:] + poly_a[:1]))
    edges_b = list(zip(poly_b, poly_b[1:] + poly_b[:1]))
    allow_touch = clearance <= EPS
    for a, b in edges_a:
        for c, d in edges_b:
            if _segments_intersect(a, b, c, d, proper=allow_touch):
                return False
            if clearance > EPS and _segment_distance(a, b, c, d) < clearance - EPS:
                return False
    if any(_inside(p, poly_b, boundary=not allow_touch) for p in poly_a):
        return False
    if any(_inside(p, poly_a, boundary=not allow_touch) for p in poly_b):
        return False
    # Midpoints catch touching chords across concave notches when clearance == 0.
    for a, b in edges_a:
        if _inside([(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0], poly_b, boundary=False):
            return False
    for c, d in edges_b:
        if _inside([(c[0] + d[0]) / 2.0, (c[1] + d[1]) / 2.0], poly_a, boundary=False):
            return False
    return True


def _poly_fits_stock(poly, poly_bounds, stock, margin):
    if not _poly_inside_ring(poly, poly_bounds, stock["outline"], stock["bounds"], margin):
        return False
    for shole, shole_bounds in zip(stock["holes"], stock.get("hole_bounds", [_bounds(h) for h in stock["holes"]])):
        if not _poly_exterior_separated(poly, poly_bounds, shole, shole_bounds, margin):
            return False
    return True


def _polys_separated(
    poly_a,
    bounds_a,
    holes_a,
    hole_bounds_a,
    poly_b,
    bounds_b,
    holes_b,
    hole_bounds_b,
    spacing,
    *,
    allow_part_in_hole: bool,
) -> tuple[bool, bool]:
    """Return ``(is_valid, is_part_in_hole)`` for two placed polygons."""
    if _poly_exterior_separated(poly_a, bounds_a, poly_b, bounds_b, spacing):
        return True, False
    if allow_part_in_hole:
        for h, hb in zip(holes_b, hole_bounds_b):
            if _poly_inside_ring(poly_a, bounds_a, h, hb, spacing):
                return True, True
        for h, hb in zip(holes_a, hole_bounds_a):
            if _poly_inside_ring(poly_b, bounds_b, h, hb, spacing):
                return True, True
    return False, False


def _rotate_ring(ring: list[list[float]], cosine: float, sine: float) -> list[list[float]]:
    return [[x * cosine - y * sine, x * sine + y * cosine] for x, y in ring]


def _translate_ring(ring: list[list[float]], tx: float, ty: float) -> list[list[float]]:
    return [[p[0] + tx, p[1] + ty] for p in ring]


def _parse_remnant_policy(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {"enabled": False, "min_usable_width_mm": 0.0, "min_usable_height_mm": 0.0, "credit_rate": 0.0}
    if not isinstance(raw, dict):
        raise ValueError("remnant_policy must be an object")
    enabled = bool(raw.get("enabled", False))
    min_w = _number(raw.get("min_usable_width_mm", 300.0), "remnant_policy.min_usable_width_mm")
    min_h = _number(raw.get("min_usable_height_mm", 300.0), "remnant_policy.min_usable_height_mm")
    credit_rate = _number(raw.get("credit_rate", 0.5), "remnant_policy.credit_rate")
    if credit_rate > 0.95:
        raise ValueError("remnant_policy.credit_rate must be between 0 and 0.95")
    return {
        "enabled": enabled,
        "min_usable_width_mm": min_w,
        "min_usable_height_mm": min_h,
        "credit_rate": credit_rate,
    }


def _compute_remnant_drop(stock: dict[str, Any], spacing: float, policy: dict[str, Any]) -> dict[str, Any] | None:
    """Compute the largest clear rectangular guillotine remnant drop on a used sheet."""
    if not stock["placements"]:
        return None
    sb = stock["bounds"]
    max_x = max(p["envelope_mm"][2] for p in stock["placements"]) + spacing
    max_y = max(p["envelope_mm"][3] for p in stock["placements"]) + spacing

    candidates = []
    if sb[2] - max_x > EPS:
        candidates.append([max_x, sb[1], sb[2], sb[3]])
    if sb[3] - max_y > EPS:
        candidates.append([sb[0], max_y, sb[2], sb[3]])

    best_box = None
    best_area = 0.0
    for box in candidates:
        w, h = box[2] - box[0], box[3] - box[1]
        if w <= EPS or h <= EPS:
            continue
        if not _fits_stock(box, stock, 0.0):
            continue
        # Ensure drop rectangle is completely clear of every placed polygon's envelope.
        if any(not _separated(box, p["envelope_mm"], 0.0) for p in stock["placements"]):
            continue
        area = w * h
        if area > best_area:
            best_area = area
            best_box = box

    if best_box is None:
        return None

    w, h = best_box[2] - best_box[0], best_box[3] - best_box[1]
    sheet_area = _poly_area(stock["outline"]) - sum(_poly_area(hole) for hole in stock["holes"])
    min_w, min_h = policy["min_usable_width_mm"], policy["min_usable_height_mm"]
    usable = bool(policy["enabled"]) and (
        (w >= min_w - EPS and h >= min_h - EPS) or (h >= min_w - EPS and w >= min_h - EPS)
    )

    credit_text: str | None = None
    if usable and stock.get("price") is not None and sheet_area > EPS:
        ratio = min(Decimal("1"), Decimal(str(best_area)) / Decimal(str(sheet_area)))
        credit = (Decimal(stock["price"]) * ratio * Decimal(str(policy["credit_rate"]))).quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_UP
        )
        credit_text = format(min(credit, Decimal(stock["price"])), "f")

    return {
        "bounds_mm": [round(v, 3) for v in best_box],
        "width_mm": round(w, 3),
        "height_mm": round(h, 3),
        "area_mm2": round(best_area, 2),
        "usable": usable,
        "credit": credit_text,
        "currency": stock.get("currency") if credit_text is not None else None,
    }


def _parse_payload(
    payload: dict,
) -> tuple[float, float, str, bool, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(payload, dict):
        raise ValueError("nest request must be an object")
    spacing = _number(payload.get("spacing_mm", 0), "spacing_mm")
    margin = _number(payload.get("edge_margin_mm", 0), "edge_margin_mm")
    solver_tier = str(payload.get("solver_tier", "T0")).upper()
    if solver_tier not in ("T0", "T1"):
        raise ValueError("solver_tier must be 'T0' or 'T1'")
    allow_part_in_hole = bool(payload.get("allow_part_in_hole", solver_tier == "T1"))
    remnant_policy = _parse_remnant_policy(payload.get("remnant_policy"))

    parts, stocks = payload.get("parts", []), payload.get("stocks", [])
    if (
        not isinstance(parts, list)
        or not isinstance(stocks, list)
        or len(parts) > MAX_INSTANCES
        or len(stocks) > MAX_INSTANCES
    ):
        raise ValueError("parts and stocks must be bounded lists")
    if any(not isinstance(item, dict) for item in parts + stocks):
        raise ValueError("parts and stocks must contain objects")

    part_defs: list[dict[str, Any]] = []
    stock_defs: list[dict[str, Any]] = []
    for group, target, label in (
        (parts, part_defs, "part"),
        (stocks, stock_defs, "stock"),
    ):
        seen = set()
        total_qty = 0
        for item in group:
            ident = str(item.get("id", ""))
            if not ident or ident in seen:
                raise ValueError(f"{label} IDs must be nonempty and unique")
            seen.add(ident)
            if item.get("units", "mm") != "mm":
                raise ValueError("nest coordinates must be explicitly normalized to mm")
            material = item.get("material")
            if not isinstance(material, str) or not material.strip():
                raise ValueError(f"{label} {ident} requires material identity")
            thickness = _number(item.get("thickness_mm"), "thickness_mm", positive=True)
            outline, holes = _rings(item, f"{label} {ident}")
            qty = _quantity(item.get("quantity", 1), "quantity")
            total_qty += qty
            if total_qty > MAX_INSTANCES:
                raise ValueError(f"maximum {MAX_INSTANCES} {label} instances per request")
            normalized: dict[str, Any] = dict(
                item,
                id=ident,
                quantity=qty,
                outline=outline,
                holes=holes,
                hole_bounds=[_bounds(h) for h in holes],
                thickness_mm=thickness,
                bounds=_bounds(outline),
                net_area_mm2=_poly_area(outline) - sum(_poly_area(h) for h in holes),
            )
            if label == "part":
                rotations = item.get("allowed_rotations", [0])
                if not isinstance(rotations, list) or not 1 <= len(rotations) <= 36:
                    raise ValueError("allowed_rotations must contain 1..36 angles")
                if item.get("mirror", False):
                    raise ValueError("mirroring is unsupported; supply a reviewed handed flat")
                angles = []
                for angle in rotations:
                    try:
                        angle = float(angle)
                    except (ValueError, TypeError):
                        raise ValueError("rotation must be finite") from None
                    if not math.isfinite(angle):
                        raise ValueError("rotation must be finite")
                    angles.append(angle % 360)
                normalized["allowed_rotations"] = sorted(set(angles))
            if label == "stock" and item.get("price") is not None:
                try:
                    price = Decimal(str(item["price"]))
                except InvalidOperation:
                    raise ValueError("stock price must be a decimal") from None
                if not price.is_finite() or price < 0 or not item.get("currency"):
                    raise ValueError("stock price requires a nonnegative value and currency")
                normalized["price"] = str(price)
            target.append(normalized)
    return spacing, margin, solver_tier, allow_part_in_hole, remnant_policy, part_defs, stock_defs


def validate_nest_result(payload: dict, result: dict) -> dict[str, Any]:
    """Independently verify any T0 or T1 nest result against original constraints.

    Checks:
    1. Part/stock identity, material, thickness, and explicit allowed rotation.
    2. Demand conservation (placed + unplaced == requested) and unique instances.
    3. Exact stock containment (with edge_margin_mm) and stock-hole exclusion.
    4. Pairwise spacing separation (envelope for T0; true-shape + optional part-in-hole for T1).
    """
    spacing, margin, solver_tier, allow_part_in_hole, _policy, part_defs, stock_defs = _parse_payload(payload)
    # Honor tier recorded on result when validating an existing result dict.
    res_tier = str(result.get("solver_tier", solver_tier)).upper()
    if res_tier in ("T0", "T1"):
        solver_tier = res_tier
    if "allow_part_in_hole" in result:
        allow_part_in_hole = bool(result["allow_part_in_hole"])

    parts_by_id = {p["id"]: p for p in part_defs}
    stocks_by_id = {s["id"]: s for s in stock_defs}

    violations: list[dict[str, Any]] = []
    checks = 0
    placed_counts: Counter[str] = Counter()
    seen_part_instances: set[tuple[str, int]] = set()
    by_sheet: dict[tuple[str, int], list[dict[str, Any]]] = {}
    net_part_area = 0.0
    part_in_hole_count = 0

    for idx, pl in enumerate(result.get("placements") or []):
        checks += 1
        pid = pl.get("part_id")
        sid = pl.get("stock_id")
        p_inst = pl.get("part_instance")
        s_inst = pl.get("stock_instance")
        part = parts_by_id.get(pid)
        stock = stocks_by_id.get(sid)
        if not part:
            violations.append({"code": "unknown_part", "placement_index": idx, "message": f"Unknown part_id {pid}"})
            continue
        if not stock:
            violations.append({"code": "unknown_stock", "placement_index": idx, "message": f"Unknown stock_id {sid}"})
            continue
        if not isinstance(p_inst, int) or not 1 <= p_inst <= part["quantity"]:
            violations.append(
                {
                    "code": "invalid_part_instance",
                    "placement_index": idx,
                    "message": f"Invalid instance {p_inst} for {pid}",
                }
            )
        if (pid, p_inst) in seen_part_instances:
            violations.append(
                {
                    "code": "duplicate_part_instance",
                    "placement_index": idx,
                    "message": f"Duplicate instance {pid}#{p_inst}",
                }
            )
        seen_part_instances.add((pid, p_inst))
        if not isinstance(s_inst, int) or not 1 <= s_inst <= stock["quantity"]:
            violations.append(
                {
                    "code": "invalid_stock_instance",
                    "placement_index": idx,
                    "message": f"Invalid stock instance {s_inst} for {sid}",
                }
            )
        if part["material"] != stock["material"] or part["thickness_mm"] != stock["thickness_mm"]:
            violations.append(
                {
                    "code": "material_mismatch",
                    "placement_index": idx,
                    "message": f"{pid} does not match {sid} material/thickness",
                }
            )
        rot = float(pl.get("rotation_degrees", -1)) % 360
        if not any(abs(rot - allowed) <= 1e-6 for allowed in part["allowed_rotations"]):
            violations.append(
                {
                    "code": "disallowed_rotation",
                    "placement_index": idx,
                    "message": f"Rotation {rot} not allowed for {pid}",
                }
            )

        outline = pl.get("outline_mm")
        envelope = pl.get("envelope_mm")
        holes = pl.get("holes_mm") or []
        if not isinstance(outline, list) or len(outline) < 3:
            violations.append(
                {"code": "invalid_outline", "placement_index": idx, "message": f"Missing outline for {pid}"}
            )
            continue
        actual_bounds = _bounds(outline)
        if solver_tier == "T0":
            if not isinstance(envelope, list) or len(envelope) != 4 or not _fits_stock(envelope, stock, margin):
                violations.append(
                    {
                        "code": "stock_containment",
                        "placement_index": idx,
                        "message": f"{pid}#{p_inst} envelope violates stock bounds/margin",
                    }
                )
        else:
            if not _poly_fits_stock(outline, actual_bounds, stock, margin):
                violations.append(
                    {
                        "code": "stock_containment",
                        "placement_index": idx,
                        "message": f"{pid}#{p_inst} polygon violates stock bounds/margin",
                    }
                )

        placed_counts[pid] += 1
        net_part_area += part["net_area_mm2"]
        by_sheet.setdefault((sid, s_inst), []).append(
            {
                "idx": idx,
                "part_id": pid,
                "part_instance": p_inst,
                "outline": outline,
                "bounds": actual_bounds,
                "envelope": envelope,
                "holes": holes,
                "hole_bounds": [_bounds(h) for h in holes],
            }
        )

    # Pairwise separation checks per used sheet
    for (sid, s_inst), items in by_sheet.items():
        for i, a in enumerate(items):
            for b in items[:i]:
                checks += 1
                if solver_tier == "T0":
                    if not _separated(a["envelope"], b["envelope"], spacing):
                        violations.append(
                            {
                                "code": "spacing_violation",
                                "sheet": f"{sid}#{s_inst}",
                                "message": f"Envelopes {a['part_id']}#{a['part_instance']} and {b['part_id']}#{b['part_instance']} violate spacing",
                            }
                        )
                else:
                    ok, in_hole = _polys_separated(
                        a["outline"],
                        a["bounds"],
                        a["holes"],
                        a["hole_bounds"],
                        b["outline"],
                        b["bounds"],
                        b["holes"],
                        b["hole_bounds"],
                        spacing,
                        allow_part_in_hole=allow_part_in_hole,
                    )
                    if not ok:
                        violations.append(
                            {
                                "code": "spacing_violation",
                                "sheet": f"{sid}#{s_inst}",
                                "message": f"Polygons {a['part_id']}#{a['part_instance']} and {b['part_id']}#{b['part_instance']} overlap or violate spacing",
                            }
                        )
                    elif in_hole:
                        part_in_hole_count += 1

    # Demand conservation check
    unplaced_counts: Counter[str] = Counter()
    for row in result.get("unplaced") or []:
        unplaced_counts[str(row.get("part_id"))] += int(row.get("quantity") or 0)
    for part in part_defs:
        checks += 1
        pid = part["id"]
        if placed_counts[pid] + unplaced_counts[pid] != part["quantity"]:
            violations.append(
                {
                    "code": "demand_conservation",
                    "part_id": pid,
                    "message": f"Demand mismatch for {pid}: placed {placed_counts[pid]} + unplaced {unplaced_counts[pid]} != {part['quantity']}",
                }
            )

    used_stock_area = sum(stocks_by_id[sid]["net_area_mm2"] for (sid, _inst) in by_sheet if sid in stocks_by_id)
    utilization = round((net_part_area / used_stock_area) * 100.0, 2) if used_stock_area > EPS else 0.0

    return {
        "passed": len(violations) == 0,
        "solver_tier": solver_tier,
        "checks_performed": checks,
        "violations": violations,
        "part_in_hole_count": part_in_hole_count,
        "used_stock_area_mm2": round(used_stock_area, 2),
        "net_part_area_mm2": round(net_part_area, 2),
        "true_area_utilization_pct": utilization,
    }


def nest_parts(payload: dict) -> dict:
    """Return a fully checked T0 (conservative envelope) or T1 (true-shape + part-in-hole)
    nest or explicit unplaced demand.

    Bad requests raise ValueError; solver failure never silently changes constraints.
    Stock quantity is finite; price is per whole sheet and returned as Decimal text.
    """
    spacing, margin, solver_tier, allow_part_in_hole, remnant_policy, part_defs, stock_defs = _parse_payload(payload)

    instances = []
    for p in part_defs:
        instances.extend(dict(p, instance=i + 1) for i in range(p["quantity"]))

    inventory = []
    for s in stock_defs:
        inventory.extend(dict(s, instance=i + 1, placements=[]) for i in range(s["quantity"]))

    instances.sort(
        key=lambda p: (
            -(p["bounds"][2] - p["bounds"][0]) * (p["bounds"][3] - p["bounds"][1]),
            p["id"],
            p["instance"],
        )
    )

    placements: list[dict[str, Any]] = []
    missing: Counter[str] = Counter()
    candidate_tests = 0

    for part in instances:
        found = False
        for stock in inventory:
            if candidate_tests >= MAX_CANDIDATE_TESTS:
                break
            if stock["material"] != part["material"] or stock["thickness_mm"] != part["thickness_mm"]:
                continue
            for angle in part["allowed_rotations"]:
                if candidate_tests >= MAX_CANDIDATE_TESTS:
                    break
                radians = math.radians(angle)
                cosine, sine = math.cos(radians), math.sin(radians)
                rotated = _rotate_ring(part["outline"], cosine, sine)
                rotated_holes = [_rotate_ring(h, cosine, sine) for h in part["holes"]]
                pb = _bounds(rotated)
                width, height = pb[2] - pb[0], pb[3] - pb[1]
                sb = stock["bounds"]
                if width > sb[2] - sb[0] - 2 * margin + EPS or height > sb[3] - sb[1] - 2 * margin + EPS:
                    continue

                if solver_tier == "T0":
                    xs = sorted(
                        {sb[0] + margin}
                        | {p["envelope_mm"][2] + spacing for p in stock["placements"]}
                        | {p[0] + margin for p in stock["outline"]}
                    )
                    ys = sorted(
                        {sb[1] + margin}
                        | {p["envelope_mm"][3] + spacing for p in stock["placements"]}
                        | {p[1] + margin for p in stock["outline"]}
                    )
                    for y in ys:
                        if found or candidate_tests >= MAX_CANDIDATE_TESTS:
                            break
                        for x in xs:
                            if candidate_tests >= MAX_CANDIDATE_TESTS:
                                break
                            candidate_tests += 1
                            box = [x, y, x + width, y + height]
                            if not _fits_stock(box, stock, margin) or any(
                                not _separated(box, p["envelope_mm"], spacing) for p in stock["placements"]
                            ):
                                continue
                            tx, ty = x - pb[0], y - pb[1]
                            placement = {
                                "part_id": part["id"],
                                "part_instance": part["instance"],
                                "stock_id": stock["id"],
                                "stock_instance": stock["instance"],
                                "rotation_degrees": angle,
                                "translation_mm": [tx, ty],
                                "envelope_mm": box,
                                "outline_mm": _translate_ring(rotated, tx, ty),
                                "holes_mm": [_translate_ring(h, tx, ty) for h in rotated_holes],
                                "material": part["material"],
                                "thickness_mm": part["thickness_mm"],
                                "nested_in_hole": False,
                            }
                            placements.append(placement)
                            stock["placements"].append(placement)
                            found = True
                            break
                else:
                    # T1: True-shape + part-in-hole candidate search
                    hole_candidates: list[tuple[float, float]] = []
                    if allow_part_in_hole:
                        for existing in stock["placements"]:
                            for h in existing.get("holes_mm") or []:
                                hb = _bounds(h)
                                hw, hh = hb[2] - hb[0], hb[3] - hb[1]
                                if width + 2 * spacing <= hw + EPS and height + 2 * spacing <= hh + EPS:
                                    hole_candidates.append((hb[0] + spacing, hb[1] + spacing))
                                    hole_candidates.append((hb[0] + (hw - width) / 2.0, hb[1] + (hh - height) / 2.0))

                    x_set: set[float] = {sb[0] + margin, sb[2] - margin - width}
                    y_set: set[float] = {sb[1] + margin, sb[3] - margin - height}
                    for p in stock["outline"]:
                        x_set.add(p[0] + margin)
                        y_set.add(p[1] + margin)
                    for existing in stock["placements"]:
                        env = existing["envelope_mm"]
                        x_set.update({env[0], env[2] + spacing, env[2] - width})
                        y_set.update({env[1], env[3] + spacing, env[3] - height})
                        # Vertex-derived coordinates unlock concave notch interlocking (L-brackets, U-channels).
                        for vx, vy in existing["outline_mm"][:24]:
                            x_set.update({vx + spacing, vx - width - spacing})
                            y_set.update({vy + spacing, vy - height - spacing})

                    xs = sorted(x for x in x_set if sb[0] + margin - EPS <= x <= sb[2] - margin - width + EPS)
                    ys = sorted(y for y in y_set if sb[1] + margin - EPS <= y <= sb[3] - margin - height + EPS)

                    seen_xy: set[tuple[int, int]] = set()
                    ordered_coords: list[tuple[float, float]] = []
                    for x, y in hole_candidates:
                        key = (round(x * 1000), round(y * 1000))
                        if key not in seen_xy:
                            seen_xy.add(key)
                            ordered_coords.append((x, y))
                    for y in ys:
                        for x in xs:
                            key = (round(x * 1000), round(y * 1000))
                            if key not in seen_xy:
                                seen_xy.add(key)
                                ordered_coords.append((x, y))

                    for x, y in ordered_coords:
                        if candidate_tests >= MAX_CANDIDATE_TESTS:
                            break
                        candidate_tests += 1
                        tx, ty = x - pb[0], y - pb[1]
                        cand_outline = _translate_ring(rotated, tx, ty)
                        cand_bounds = [x, y, x + width, y + height]
                        if not _poly_fits_stock(cand_outline, cand_bounds, stock, margin):
                            continue
                        cand_holes = [_translate_ring(h, tx, ty) for h in rotated_holes]
                        cand_hole_bounds = [_bounds(h) for h in cand_holes]
                        nested_in_hole = False
                        collision = False
                        for existing in stock["placements"]:
                            ok, in_hole = _polys_separated(
                                cand_outline,
                                cand_bounds,
                                cand_holes,
                                cand_hole_bounds,
                                existing["outline_mm"],
                                existing["envelope_mm"],
                                existing.get("holes_mm") or [],
                                existing.get("_hole_bounds") or [],
                                spacing,
                                allow_part_in_hole=allow_part_in_hole,
                            )
                            if not ok:
                                collision = True
                                break
                            if in_hole:
                                nested_in_hole = True
                        if collision:
                            continue
                        placement = {
                            "part_id": part["id"],
                            "part_instance": part["instance"],
                            "stock_id": stock["id"],
                            "stock_instance": stock["instance"],
                            "rotation_degrees": angle,
                            "translation_mm": [tx, ty],
                            "envelope_mm": cand_bounds,
                            "outline_mm": cand_outline,
                            "holes_mm": cand_holes,
                            "_hole_bounds": cand_hole_bounds,
                            "material": part["material"],
                            "thickness_mm": part["thickness_mm"],
                            "nested_in_hole": nested_in_hole,
                        }
                        placements.append(placement)
                        stock["placements"].append(placement)
                        found = True
                        break
                if found:
                    break
            if found:
                break
        if not found:
            missing[part["id"]] += 1

    # Strip internal scratch keys from placements before serialization/validation.
    for p in placements:
        p.pop("_hole_bounds", None)

    used = []
    costs: dict[str, Decimal] = {}
    remnant_credits: dict[str, Decimal] = {}
    fully_priced = True
    for stock in inventory:
        if not stock["placements"]:
            continue
        remnant = _compute_remnant_drop(stock, spacing, remnant_policy)
        sheet: dict[str, Any] = {
            "stock_id": stock["id"],
            "stock_instance": stock["instance"],
            "part_count": len(stock["placements"]),
            "remnant_drop_mm": remnant,
        }
        if stock.get("price") is not None:
            sheet.update(price=stock["price"], currency=stock["currency"])
            costs[stock["currency"]] = costs.get(stock["currency"], Decimal(0)) + Decimal(stock["price"])
            if remnant and remnant.get("usable") and remnant.get("credit") is not None:
                remnant_credits[stock["currency"]] = remnant_credits.get(stock["currency"], Decimal(0)) + Decimal(
                    remnant["credit"]
                )
        else:
            fully_priced = False
        used.append(sheet)

    net_costs = {c: format(max(Decimal(0), v - remnant_credits.get(c, Decimal(0))), "f") for c, v in costs.items()}

    issues = []
    if solver_tier == "T0":
        issues.append(
            {
                "code": "conservative_nest",
                "severity": "info",
                "message": "Envelopes may overestimate stock; no part-in-hole or common-line savings. This is not an optimality proof or NC program.",
            }
        )
    else:
        issues.append(
            {
                "code": "t1_true_shape_nest",
                "severity": "info",
                "message": (
                    "True-shape polygon nest with independent geometry/spacing/demand verification. "
                    "Not an optimality proof or production NC/common-line program; estimator review required."
                ),
            }
        )
    if remnant_policy["enabled"] and remnant_credits:
        issues.append(
            {
                "code": "remnant_credit_unreviewed",
                "severity": "warning",
                "message": (
                    "Estimated remnant-drop credit is informational; verify reusable drop policy and "
                    "whole-sheet cash allocation before reducing quoted material cost."
                ),
            }
        )

    result = {
        "status": "partial" if missing else "complete",
        "solver": "conservative-envelope-first-fit-v1" if solver_tier == "T0" else "true-shape-counted-work-v1",
        "solver_tier": solver_tier,
        "allow_part_in_hole": allow_part_in_hole if solver_tier == "T1" else False,
        "optimal": False,
        "validated": True,
        "units": "mm",
        "spacing_mm": spacing,
        "edge_margin_mm": margin,
        "placements": placements,
        "unplaced": [
            {
                "part_id": ident,
                "quantity": qty,
                "reason": (
                    "Search budget reached"
                    if candidate_tests >= MAX_CANDIDATE_TESTS
                    else (
                        "No feasible placement found on eligible available stock by conservative fallback"
                        if solver_tier == "T0"
                        else "No feasible true-shape placement found on eligible available stock within search budget"
                    )
                ),
            }
            for ident, qty in sorted(missing.items())
        ],
        "sheets_used": used,
        "sheet_count": len(used),
        "cost_by_currency": {c: str(v) for c, v in costs.items()},
        "remnant_credit_by_currency": {c: format(v, "f") for c, v in remnant_credits.items()},
        "net_cost_by_currency": net_costs,
        "fully_priced": bool(fully_priced and not missing),
        "candidate_tests": candidate_tests,
        "search_budget_exhausted": candidate_tests >= MAX_CANDIDATE_TESTS,
        "issues": issues,
    }

    # Independent verification gate: never return an unvalidated layout.
    validation = validate_nest_result(payload, result)
    if not validation["passed"]:
        raise RuntimeError(f"independent nest validation failed: {validation['violations'][:3]}")
    result["validation_report"] = validation
    return result
