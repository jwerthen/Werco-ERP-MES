"""Resolve a laser work center from nest thickness.

THE single reader of ``laser_thickness_routes``. Callers that already have an
explicit work-center id must not come here. When no active rule matches, the
caller keeps the existing shop-wide auto-detect.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from app.models.laser_thickness_route import LaserThicknessRoute
from app.models.work_center import WorkCenter
from app.services.sheet_thickness import parse_thickness_to_inches


def thickness_inches(value: Optional[str]) -> Optional[float]:
    return parse_thickness_to_inches(value)


def is_laser_work_center(work_center: WorkCenter) -> bool:
    """Same candidate tokens as nest-import auto-detect.

    Name/code/type may say laser; name/code may say ermaksan or fiber. A mill
    or assembly station is not a laser, even when it is active in this company.
    """
    name = (work_center.name or "").lower()
    code = (work_center.code or "").lower()
    work_center_type = (work_center.work_center_type or "").lower()
    return (
        "laser" in name
        or "laser" in work_center_type
        or "laser" in code
        or "ermaksan" in name
        or "ermaksan" in code
        or "fiber" in name
        or "fiber" in code
    )


def find_route_for_thickness(db: Session, company_id: int, thickness: Optional[str]) -> Optional[LaserThicknessRoute]:
    inches = thickness_inches(thickness)
    if inches is None:
        return None
    routes = (
        db.query(LaserThicknessRoute)
        .filter(
            LaserThicknessRoute.company_id == company_id,
            LaserThicknessRoute.is_active == True,  # noqa: E712
            LaserThicknessRoute.min_thickness_in <= inches,
            LaserThicknessRoute.max_thickness_in >= inches,
        )
        .order_by(LaserThicknessRoute.min_thickness_in.asc(), LaserThicknessRoute.id.asc())
        .all()
    )
    return routes[0] if routes else None


def work_center_for_thickness(db: Session, company_id: int, thickness: Optional[str]) -> Optional[WorkCenter]:
    route = find_route_for_thickness(db, company_id, thickness)
    if route is None:
        return None
    work_center = (
        db.query(WorkCenter)
        .filter(
            WorkCenter.id == route.work_center_id,
            WorkCenter.company_id == company_id,
            WorkCenter.is_active == True,  # noqa: E712
        )
        .first()
    )
    if work_center is None or not is_laser_work_center(work_center):
        return None
    return work_center


def ranges_overlap(min_a: float, max_a: float, min_b: float, max_b: float) -> bool:
    return min_a <= max_b and min_b <= max_a


def apply_thickness_row_overrides(db: Session, company_id: int, nests: Iterable, *, package_work_center_id):
    """Stamp a per-row laser only when a thickness rule matches.

    ``ParsedLaserNest`` is frozen, so a match returns a replaced copy. No match
    leaves ``work_center_id`` unset so the package-level fallback (shop-wide
    auto-detect, or a reimport's existing machine) still apply. The package
    fallback itself must not be chosen from another nest's thickness. An
    explicit package or row machine skips thickness routing.
    """
    routed_nests = []
    matched: dict[int, WorkCenter] = {}
    for nest in nests:
        thickness = getattr(nest, "thickness", None)
        if nest.work_center_id or package_work_center_id or not thickness:
            routed_nests.append(nest)
            continue
        routed = work_center_for_thickness(db, company_id, thickness)
        if routed is None:
            routed_nests.append(nest)
            continue
        nest = replace(nest, work_center_id=routed.id)
        matched[routed.id] = routed
        routed_nests.append(nest)
    return routed_nests, matched
