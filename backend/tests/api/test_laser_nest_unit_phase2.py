"""Phase 2 nest assembly tag, worklist, browse filter, and parent link."""

import pytest
from fastapi import status
from sqlalchemy.orm import Session

from app.models.laser_nest import LaserNest
from app.models.user import UserRole
from tests.api.test_laser_nest_parts import (
    COMPANY_A,
    Unit,
    api_token_headers,
    headers_for,
    make_laser_work_center,
    make_parent,
    make_user,
)
from tests.api.test_laser_nest_standalone import _import_standalone_wo
from tests.api.test_laser_nest_units import _standalone_nest, _tag_nest

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


def test_nest_unit_column_wins_over_parts_row(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    child, nest = _standalone_nest(client, db_session, admin)
    _tag_nest(db_session, nest, unit.part)
    other = Unit(db_session)
    nest.unit_part_id = other.part.id
    db_session.commit()

    detail = client.get(f"/api/v1/work-orders/{child['id']}", headers=headers_for(admin))
    assert detail.status_code == status.HTTP_200_OK, detail.text
    assert detail.json()["nest_units"][0]["part_id"] == other.part.id


def test_office_can_set_and_clear_nest_unit(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    _child, nest = _standalone_nest(client, db_session, admin)

    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    assert listed.status_code == status.HTTP_200_OK, listed.text
    assert nest.id in {row["laser_nest_id"] for row in listed.json()["items"]}

    tagged = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": unit.part.id},
    )
    assert tagged.status_code == status.HTTP_200_OK, tagged.text
    assert tagged.json()["unit_part_id"] == unit.part.id
    db_session.refresh(nest)
    assert nest.unit_part_id == unit.part.id

    listed = client.get("/api/v1/laser-nests/no-assembly", headers=headers_for(admin))
    assert nest.id not in {row["laser_nest_id"] for row in listed.json()["items"]}

    cleared = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(admin),
        json={"unit_part_id": None},
    )
    assert cleared.status_code == status.HTTP_200_OK, cleared.text
    db_session.refresh(nest)
    assert nest.unit_part_id is None


def test_api_token_cannot_set_nest_unit(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    _child, nest = _standalone_nest(client, db_session, admin)
    refused = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=api_token_headers(client, admin),
        json={"unit_part_id": unit.part.id},
    )
    assert refused.status_code == status.HTTP_403_FORBIDDEN


def test_operator_cannot_set_nest_unit(client, db_session: Session):
    admin = make_user(db_session)
    operator = make_user(db_session, role=UserRole.OPERATOR)
    unit = Unit(db_session)
    _child, nest = _standalone_nest(client, db_session, admin)
    refused = client.post(
        f"/api/v1/laser-nests/{nest.id}/unit",
        headers=headers_for(operator),
        json={"unit_part_id": unit.part.id},
    )
    assert refused.status_code == status.HTTP_403_FORBIDDEN


def test_browse_filters_and_groups_by_assembly(client, db_session: Session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    child, nest = _standalone_nest(client, db_session, admin)
    nest.unit_part_id = unit.part.id
    db_session.commit()

    filtered = client.get(
        "/api/v1/work-orders/browse",
        headers=headers_for(admin),
        params={"assembly_part_id": unit.part.id, "group": "assembly"},
    )
    assert filtered.status_code == status.HTTP_200_OK, filtered.text
    body = filtered.json()
    assert child["id"] in {row["id"] for row in body["items"]}
    assert unit.part.part_number in body["group_totals"]


def test_link_standalone_laser_wo_to_parent(client, db_session: Session):
    admin = make_user(db_session)
    parent = make_parent(db_session)
    work_center = make_laser_work_center(db_session, COMPANY_A)
    child = _import_standalone_wo(client, db_session, admin, work_center)

    linked = client.post(
        f"/api/v1/work-orders/{child['id']}/link-parent",
        headers=headers_for(admin),
        json={"parent_work_order_id": parent.id},
    )
    assert linked.status_code == status.HTTP_200_OK, linked.text
    assert linked.json()["parent_work_order_id"] == parent.id
    assert linked.json()["part_id"] is None
