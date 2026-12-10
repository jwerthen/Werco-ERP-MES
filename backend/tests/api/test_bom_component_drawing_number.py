"""``component_part.drawing_number`` on BOM responses (bulk "Attach files to BOM", PR 3d).

The attach dialog's matcher compares a file name's whole tokens to each direct line's component
part number OR drawing number, so every BOM read that embeds ``component_part`` must carry it:
the single BOM, the by-part BOM, the list and the explosion. ``component_part_info`` is the one
constructor, so a blank drawing number reads as ``null``, never ``""``.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.endpoints.bom import component_part_info
from app.models.part import Part, PartType
from tests.api.test_bom_explode_component_probe import add_line, headers_for, make_bom, make_part, make_user

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


def _setup(db: Session):
    user = make_user(db)
    assembly = make_part(db)
    with_drawing = make_part(db)
    with_drawing.drawing_number = "  55-100 "
    blank = make_part(db)
    blank.drawing_number = "   "
    db.commit()
    bom = make_bom(db, assembly)
    add_line(db, bom, with_drawing, item_number=10)
    add_line(db, bom, blank, item_number=20)
    return user, assembly, bom, with_drawing, blank


def _drawing_numbers(items) -> dict:
    return {item["component_part"]["id"]: item["component_part"]["drawing_number"] for item in items}


def test_every_bom_read_carries_the_component_drawing_number(client: TestClient, db_session: Session):
    user, assembly, bom, with_drawing, blank = _setup(db_session)
    headers = headers_for(user)
    expected = {with_drawing.id: "55-100", blank.id: None}

    single = client.get(f"/api/v1/bom/{bom.id}", headers=headers)
    assert single.status_code == 200, single.text
    assert _drawing_numbers(single.json()["items"]) == expected

    by_part = client.get(f"/api/v1/bom/by-part/{assembly.id}", headers=headers)
    assert by_part.status_code == 200, by_part.text
    assert _drawing_numbers(by_part.json()["items"]) == expected

    exploded = client.get(f"/api/v1/bom/{bom.id}/explode", headers=headers)
    assert exploded.status_code == 200, exploded.text
    assert _drawing_numbers(exploded.json()["items"]) == expected


def test_component_part_info_strips_and_nulls_blank():
    part = Part(id=1, part_number="WP-1001", name="Base", revision="B", part_type=PartType.MANUFACTURED)
    assert component_part_info(part, has_bom=False).drawing_number is None
    part.drawing_number = " 55-100 "
    assert component_part_info(part, has_bom=False).drawing_number == "55-100"
