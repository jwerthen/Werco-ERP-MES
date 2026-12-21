"""Thickness routing stamps a frozen nest only when a rule matches."""

from dataclasses import FrozenInstanceError

import pytest
from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.laser_thickness_route import LaserThicknessRoute
from app.models.work_center import WorkCenter
from app.services.laser_nest_service import ParsedLaserNest
from app.services.laser_thickness_routing import (
    apply_thickness_row_overrides,
    find_route_for_thickness,
    is_laser_work_center,
    work_center_for_thickness,
)

pytestmark = [pytest.mark.requires_db]


def _company(db: Session) -> Company:
    company = db.query(Company).filter(Company.id == 1).first()
    if not company:
        company = Company(id=1, name="Company 1", slug="company-1", is_active=True)
        db.add(company)
        db.commit()
    return company


def _work_center(db: Session, *, code: str, name: str, work_center_type: str) -> WorkCenter:
    _company(db)
    center = WorkCenter(
        code=code,
        name=name,
        work_center_type=work_center_type,
        is_active=True,
        company_id=1,
    )
    db.add(center)
    db.commit()
    db.refresh(center)
    return center


def _nest(**overrides) -> ParsedLaserNest:
    values = dict(
        nest_name="NEST-1",
        cnc_file_name="nest1.nc",
        cnc_file_path=None,
        planned_runs=1,
        thickness="0.250",
    )
    values.update(overrides)
    return ParsedLaserNest(**values)


def test_parsed_laser_nest_is_frozen():
    nest = _nest()
    with pytest.raises(FrozenInstanceError):
        nest.work_center_id = 9  # type: ignore[misc]


def test_non_laser_center_is_not_a_laser():
    mill = WorkCenter(code="MILL-1", name="Assembly Station 1", work_center_type="assembly")
    laser = WorkCenter(code="LASER-1", name="Fiber Laser", work_center_type="laser")
    assert is_laser_work_center(mill) is False
    assert is_laser_work_center(laser) is True


def test_unmatched_thickness_leaves_the_frozen_nest_alone(db_session: Session):
    nest = _nest()
    routed, matched = apply_thickness_row_overrides(db_session, 1, [nest], package_work_center_id=None)
    assert routed[0] is nest
    assert routed[0].work_center_id is None
    assert matched == {}


def test_matching_rule_replaces_the_frozen_nest(db_session: Session):
    laser = _work_center(db_session, code="LASER-T", name="Fiber Laser T", work_center_type="laser")
    db_session.add(
        LaserThicknessRoute(
            company_id=1,
            min_thickness_in=0.2,
            max_thickness_in=0.3,
            work_center_id=laser.id,
            is_active=True,
        )
    )
    db_session.commit()

    nest = _nest()
    routed, matched = apply_thickness_row_overrides(db_session, 1, [nest], package_work_center_id=None)
    assert nest.work_center_id is None
    assert routed[0].work_center_id == laser.id
    assert matched[laser.id].id == laser.id
    assert work_center_for_thickness(db_session, 1, "0.250").id == laser.id


def test_mixed_thickness_package_routes_only_the_matching_nest(db_session: Session):
    laser = _work_center(db_session, code="LASER-T", name="Fiber Laser T", work_center_type="laser")
    db_session.add(
        LaserThicknessRoute(
            company_id=1,
            min_thickness_in=0.2,
            max_thickness_in=0.3,
            work_center_id=laser.id,
            is_active=True,
        )
    )
    db_session.commit()

    matched = _nest(thickness="0.250")
    unmatched = _nest(nest_name="NEST-2", cnc_file_name="nest2.nc", thickness="0.125")
    routed, centers = apply_thickness_row_overrides(db_session, 1, [matched, unmatched], package_work_center_id=None)
    assert routed[0].work_center_id == laser.id
    assert routed[1].work_center_id is None
    assert list(centers) == [laser.id]


def test_unparseable_thickness_matches_no_route(db_session: Session):
    assert find_route_for_thickness(db_session, 1, "not-a-thickness") is None
    assert find_route_for_thickness(db_session, 1, None) is None


def test_route_to_a_non_laser_is_ignored(db_session: Session):
    mill = _work_center(db_session, code="MILL-T", name="Mill T", work_center_type="mill")
    db_session.add(
        LaserThicknessRoute(
            company_id=1,
            min_thickness_in=0.2,
            max_thickness_in=0.3,
            work_center_id=mill.id,
            is_active=True,
        )
    )
    db_session.commit()
    assert work_center_for_thickness(db_session, 1, "0.250") is None
