"""The floor nest parts lines reach AI-external tokens redacted (PR 6b review, compliance finding 4).

``/shop-floor/operations/{operation_id}`` is on the AI-external allowlist, and its ``laser_nest``
payload now carries ``parts[]`` -- confirmed links, each naming a component part. ``laser_nest`` is
an untyped dict, so the response-schema walk cannot see those keys: this canary pins that a line
naming an export-controlled part leaves with its part number and name withheld, while a person's
session still sees them. Fictitious data (the seeded ITAR world; CNC 99001).
"""

from datetime import datetime
from typing import Tuple

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.export_control import REDACTED_VALUE
from app.models.document import Document
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.laser_nest_part import LaserNestPart
from app.models.user import User
from tests.api.export_control_helpers import World, bearer, contains_canary, issue_token, make_viewer, seed_world

pytestmark = pytest.mark.api

API = settings.API_V1_PREFIX.rstrip("/")


@pytest.fixture
def world(db_session: Session) -> World:
    return seed_world(db_session)


@pytest.fixture
def viewer(db_session: Session) -> User:
    return make_viewer(db_session)


@pytest.fixture
def ai_token(client: TestClient, admin_headers: dict, viewer: User) -> Tuple[int, str]:
    return issue_token(client, admin_headers, viewer, scope="read_only")


def _nest_cutting_the_controlled_part(db: Session, w: World, tmp_path) -> LaserNest:
    """A nest on the CLEARED operation whose one confirmed parts line names the ITAR part."""
    pdf = tmp_path / "99001.pdf"
    pdf.write_bytes(b"%PDF-1.4 fictitious nest")
    document = Document(
        document_number="ZZ-NEST-99001",
        title="ZZ nest 99001",
        revision="A",
        document_type="drawing",
        status="released",
        access_level="standard",
        file_name="99001.pdf",
        file_path=str(pdf),
        file_size=pdf.stat().st_size,
        mime_type="application/pdf",
        released_at=datetime.utcnow(),
        company_id=w.company_id,
    )
    package = LaserNestPackage(
        company_id=w.company_id,
        child_work_order_id=w.clear_wo.id,
        package_name="ZZ package",
        import_status="imported",
    )
    db.add_all([document, package])
    db.flush()
    nest = LaserNest(
        company_id=w.company_id,
        package_id=package.id,
        work_order_operation_id=w.clear_op.id,
        nest_name="99001",
        cnc_number="99001",
        planned_runs=3,
        completed_runs=0,
        document_id=document.id,
    )
    db.add(nest)
    db.flush()
    db.add(
        LaserNestPart(
            company_id=w.company_id,
            laser_nest_id=nest.id,
            row_index=1,
            part_id=w.itar_part.id,
            find_number="7",
            find_flags=[],
            reference_raw="TEST-A_ITEM 7_ZZ BRACKET",
            sheet_qty=6,
            total_qty=12,
            missing_qty=0,
            runs_at_parse=3,
            match_source="manual",
            status="confirmed",
            confirmed_at=datetime.utcnow(),
        )
    )
    db.commit()
    return nest


def test_a_nest_line_naming_a_controlled_part_is_redacted_for_an_ai_external_token(
    client: TestClient, db_session: Session, world: World, ai_token, auth_headers: dict, tmp_path
):
    _nest_cutting_the_controlled_part(db_session, world, tmp_path)
    url = f"{API}/shop-floor/operations/{world.clear_op.id}"

    person = client.get(url, headers=auth_headers)
    assert person.status_code == 200, person.text
    [person_line] = person.json()["operation"]["laser_nest"]["parts"]
    assert person_line["part_number"] == world.itar_part.part_number, "vacuous: the line is not there"
    assert contains_canary(person.content)

    _id, token = ai_token
    response = client.get(url, headers=bearer(token))
    assert response.status_code == 200, response.text
    assert not contains_canary(response.content), response.text[:800]
    [line] = response.json()["operation"]["laser_nest"]["parts"]
    assert line["part_number"] == REDACTED_VALUE and line["part_name"] == REDACTED_VALUE
    # Quantities are counts and the part id is an id: both stay true.
    assert (line["part_id"], line["sheet_qty"], line["total_qty"], line["qty_per_run"]) == (
        world.itar_part.id,
        6,
        12,
        2,
    )
    assert "reference_raw" not in line
