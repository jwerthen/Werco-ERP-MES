"""Deterministic contour extraction from attached DXF and STEP files for quote nesting.

Filters non-cut DXF annotation/dimension/border/bend/etch layers, preserves
interior holes for T1 part-in-hole nesting, normalizes coordinates to origin
(0, 0), and validates every emitted polygon through the nesting geometry guard.
"""

from __future__ import annotations

import math
import re
from pathlib import PurePosixPath
from typing import Any

from .nesting import _bounds, _inside, _poly_area, _polygon

_NON_CUT_LAYER_RE = re.compile(
    r"(?:^|[^a-z0-9])("
    r"dim|dimension|text|note|title|border|frame|center|bend|fold|etch|mark|"
    r"engrave|scribe|hidden|phantom|ref|reference|viewport|defpoints|hatch|"
    r"callout|balloon|table|bom|rev|revision|format|sheet|construction|layout"
    r")(?:$|[^a-z0-9])",
    re.IGNORECASE,
)


def _is_non_cut_layer(layer: str | None) -> bool:
    return bool(layer and _NON_CUT_LAYER_RE.search(layer.strip()))


def _rdp_simplify(points: list[list[float]], epsilon: float) -> list[list[float]]:
    if len(points) <= 4:
        return points
    start, end = points[0], points[-1]
    dx, dy = end[0] - start[0], end[1] - start[1]
    denom = math.hypot(dx, dy)
    max_dist = -1.0
    max_idx = 0
    for idx in range(1, len(points) - 1):
        p = points[idx]
        if denom <= 1e-9:
            dist = math.hypot(p[0] - start[0], p[1] - start[1])
        else:
            dist = abs(dy * p[0] - dx * p[1] + end[0] * start[1] - end[1] * start[0]) / denom
        if dist > max_dist:
            max_dist = dist
            max_idx = idx
    if max_dist > epsilon:
        left = _rdp_simplify(points[: max_idx + 1], epsilon)
        right = _rdp_simplify(points[max_idx:], epsilon)
        return left[:-1] + right
    return [start, end]


def _normalize_ring(vertices: list[list[float]], *, max_vertices: int = 96) -> list[list[float]] | None:
    if not isinstance(vertices, list) or len(vertices) < 3:
        return None
    pts = [
        [round(float(p[0]), 4), round(float(p[1]), 4)] for p in vertices if isinstance(p, (list, tuple)) and len(p) == 2
    ]
    # Deduplicate consecutive vertices
    deduped: list[list[float]] = []
    for p in pts:
        if not deduped or math.hypot(p[0] - deduped[-1][0], p[1] - deduped[-1][1]) > 1e-4:
            deduped.append(p)
    if len(deduped) >= 2 and math.hypot(deduped[0][0] - deduped[-1][0], deduped[0][1] - deduped[-1][1]) <= 1e-4:
        deduped.pop()
    if len(deduped) < 3:
        return None

    candidate = deduped
    if len(candidate) > max_vertices:
        # Closed-ring simplification: split at farthest point from index 0
        far_idx = max(
            range(1, len(candidate)),
            key=lambda i: math.hypot(candidate[i][0] - candidate[0][0], candidate[i][1] - candidate[0][1]),
        )
        half1 = _rdp_simplify(candidate[: far_idx + 1], 0.25)
        half2 = _rdp_simplify(candidate[far_idx:] + [candidate[0]], 0.25)
        simplified = half1[:-1] + half2[:-1]
        if len(simplified) >= 3:
            candidate = simplified

    try:
        return _polygon(candidate, "candidate")
    except ValueError:
        try:
            return _polygon(deduped, "candidate")
        except ValueError:
            return None


def _shift_to_origin(
    outline: list[list[float]], holes: list[list[list[float]]]
) -> tuple[list[list[float]], list[list[list[float]]], float, float]:
    b = _bounds(outline)
    ox, oy = b[0], b[1]
    shifted_outline = [[round(p[0] - ox, 4), round(p[1] - oy, 4)] for p in outline]
    shifted_holes = [[[round(p[0] - ox, 4), round(p[1] - oy, 4)] for p in h] for h in holes]
    return shifted_outline, shifted_holes, round(b[2] - b[0], 3), round(b[3] - b[1], 3)


def extract_nest_candidates(
    files: list[dict[str, Any]],
    *,
    demand_by_part_id: dict[str, int] | None = None,
    plan_parts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Extract ready-to-nest polygon blank candidates from attached DXF and STEP files."""
    demand = demand_by_part_id or {}
    parts = plan_parts or []
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    def match_part_id(stem: str, file_id: int, definition_id: str | None = None) -> tuple[str | None, int]:
        # 1. Exact auto-drafted part ID convention from PR B
        for p in parts:
            pid = str(p.get("id") or "")
            if definition_id and pid.startswith(f"auto-part-step-{file_id}-"):
                if str(p.get("name") or "").lower() == stem.lower():
                    return pid, max(1, int(demand.get(pid, 1)))
            if not definition_id and pid == f"auto-part-dxf-{file_id}":
                return pid, max(1, int(demand.get(pid, 1)))
        # 2. Match by part name (case-insensitive)
        for p in parts:
            if str(p.get("name") or "").strip().lower() == stem.strip().lower():
                pid = str(p["id"])
                return pid, max(1, int(demand.get(pid, 1)))
        # 3. Single make part fallback if unambiguous
        make_parts = [p for p in parts if p.get("make_or_buy", "make") == "make"]
        if len(make_parts) == 1:
            pid = str(make_parts[0]["id"])
            return pid, max(1, int(demand.get(pid, 1)))
        return None, 1

    for file_rec in files:
        analysis = file_rec.get("analysis") or {}
        kind = str(analysis.get("kind") or "")
        geometry = analysis.get("geometry") or {}
        file_id = int(file_rec["id"])
        file_name = str(file_rec.get("file_name") or f"file-{file_id}")
        stem = PurePosixPath(file_name).stem

        if kind == "dxf":
            contours = geometry.get("contours") or []
            valid_cut_outers: list[list[list[float]]] = []
            valid_cut_holes: list[list[list[float]]] = []
            for c in contours:
                if not isinstance(c, dict) or not (c.get("valid") and c.get("closed")):
                    continue
                sources = c.get("sources") or []
                layers = {str(s.get("layer") or "0") for s in sources if isinstance(s, dict)} or {"0"}
                if all(_is_non_cut_layer(layer) for layer in layers):
                    continue
                ring = _normalize_ring(c.get("vertices_mm") or [])
                if not ring:
                    continue
                if c.get("is_hole"):
                    valid_cut_holes.append(ring)
                else:
                    valid_cut_outers.append(ring)

            if not valid_cut_outers:
                skipped.append(
                    {"file_id": file_id, "file_name": file_name, "reason": "No valid closed cut outer contour found"}
                )
                continue

            for idx, outer in enumerate(valid_cut_outers):
                owned_holes = [h for h in valid_cut_holes if all(_inside(p, outer, boundary=False) for p in h)]
                shifted_outline, shifted_holes, width_mm, height_mm = _shift_to_origin(outer, owned_holes)
                outer_area = _poly_area(shifted_outline)
                net_area = outer_area - sum(_poly_area(h) for h in shifted_holes)
                bbox_area = width_mm * height_mm
                is_concave = bbox_area > 1e-6 and (outer_area / bbox_area) < 0.94
                part_id, qty = match_part_id(stem, file_id)
                label = stem if len(valid_cut_outers) == 1 else f"{stem}-{idx + 1}"
                candidates.append(
                    {
                        "candidate_id": f"dxf-{file_id}-{idx + 1}",
                        "kind": "dxf",
                        "source_file_id": file_id,
                        "source_file_name": file_name,
                        "part_id": part_id,
                        "part_name": label,
                        "quantity": qty,
                        "thickness_mm": None,
                        "width_mm": width_mm,
                        "height_mm": height_mm,
                        "outline": shifted_outline,
                        "holes": shifted_holes,
                        "net_area_mm2": round(net_area, 2),
                        "bounding_area_mm2": round(bbox_area, 2),
                        "fill_ratio": round(net_area / bbox_area, 3) if bbox_area > 1e-6 else 1.0,
                        "is_concave": is_concave,
                        "has_holes": bool(shifted_holes),
                        "recommended_solver_tier": "T1" if (is_concave or shifted_holes) else "T0",
                    }
                )

        elif kind == "step":
            definitions = geometry.get("definitions") or []
            occurrences = geometry.get("occurrences") or []
            occ_counts: dict[str, int] = {}
            for occ in occurrences:
                if isinstance(occ, dict) and not occ.get("is_assembly"):
                    did = str(occ.get("definition_id") or "")
                    if did:
                        occ_counts[did] = occ_counts.get(did, 0) + 1

            for defn in definitions:
                if not isinstance(defn, dict) or defn.get("is_assembly"):
                    continue
                did = str(defn.get("id") or "solid")
                pname = str(defn.get("name") or f"{stem}-{did}")
                flat = defn.get("flat_pattern") or {}
                if flat.get("status") != "candidate":
                    skipped.append(
                        {
                            "file_id": file_id,
                            "file_name": file_name,
                            "definition_id": did,
                            "reason": flat.get("reason") or "STEP solid is not a flat prismatic candidate",
                        }
                    )
                    continue
                outer = _normalize_ring(flat.get("outline_mm") or [])
                if not outer:
                    skipped.append(
                        {
                            "file_id": file_id,
                            "file_name": file_name,
                            "definition_id": did,
                            "reason": "Flat outline could not be normalized",
                        }
                    )
                    continue
                holes = [r for raw_h in (flat.get("holes_mm") or []) if (r := _normalize_ring(raw_h)) is not None]
                shifted_outline, shifted_holes, width_mm, height_mm = _shift_to_origin(outer, holes)
                outer_area = _poly_area(shifted_outline)
                net_area = outer_area - sum(_poly_area(h) for h in shifted_holes)
                bbox_area = width_mm * height_mm
                is_concave = bbox_area > 1e-6 and (outer_area / bbox_area) < 0.94
                part_id, matched_qty = match_part_id(pname, file_id, definition_id=did)
                qty = matched_qty if part_id in demand else max(1, occ_counts.get(did, 1))
                candidates.append(
                    {
                        "candidate_id": f"step-{file_id}-{did}",
                        "kind": "step",
                        "source_file_id": file_id,
                        "source_file_name": file_name,
                        "part_id": part_id,
                        "part_name": pname,
                        "quantity": qty,
                        "thickness_mm": (
                            round(float(flat["thickness_mm"]), 4) if flat.get("thickness_mm") is not None else None
                        ),
                        "width_mm": width_mm,
                        "height_mm": height_mm,
                        "outline": shifted_outline,
                        "holes": shifted_holes,
                        "net_area_mm2": round(net_area, 2),
                        "bounding_area_mm2": round(bbox_area, 2),
                        "fill_ratio": round(net_area / bbox_area, 3) if bbox_area > 1e-6 else 1.0,
                        "is_concave": is_concave,
                        "has_holes": bool(shifted_holes),
                        "recommended_solver_tier": "T1" if (is_concave or shifted_holes) else "T0",
                    }
                )

    any_t1 = any(c["recommended_solver_tier"] == "T1" for c in candidates)
    return {
        "candidates": candidates,
        "skipped": skipped,
        "recommended_solver_tier": "T1" if any_t1 else "T0",
    }
