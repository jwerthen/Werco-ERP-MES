"""Resolve a laser work center from nest thickness.

THE single reader of ``laser_thickness_routes``. Callers that already have an
explicit work-center id must not come here. When no active rule matches, the
caller keeps the existing shop-wide auto-detect.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from app.models.laser_thickness_route import LaserThicknessRoute
from app.models.work_center import WorkCenter
from app.services.sheet_thickness import parse_thickness_to_inches


def thickness_inches(value: Optional[str]) -> Optional[float]:
    return parse_thickness_to_inches(value)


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
    return (
        db.query(WorkCenter)
        .filter(
            WorkCenter.id == route.work_center_id,
            WorkCenter.company_id == company_id,
            WorkCenter.is_active == True,  # noqa: E712
        )
        .first()
    )


def ranges_overlap(min_a: float, max_a: float, min_b: float, max_b: float) -> bool:
    return min_a <= max_b and min_b <= max_a
