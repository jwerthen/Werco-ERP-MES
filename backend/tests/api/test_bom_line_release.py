"""BOM line release marks: stored only when a request says so. Unset stays unset.

The server does not invent skip for a buy, hardware, or customer-supplied line.
A batch line needs a group. A skip line cannot carry one. Roles are unchanged.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.part import Part
from app.models.user import User, UserRole

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def _company(db: Session) -> Company:
    company = db.query(Company).filter(Company.id == 1).first()
    if company:
        return company
    company = Company(id=1, name="Release Co", slug="release-co", is_active=True)
    db.add(company)
    db.commit()
    return company


def _user(db: Session) -> User:
    _company(db)
    n = _next()
    user = User(
        email=f"release-{n}@co.test",
        employee_id=f"REL-{n:05d}",
        first_name="Rel",
        last_name="Ease",
        hashed_password="$2b$12$abcdefghijklmnopqrstuv",
        role=UserRole.ADMIN,
        is_active=True,
        is_superuser=False,
        company_id=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _headers(user: User) -> dict:
    token = create_access_token(subject=user.id, company_id=user.company_id)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def _part(db: Session, *, part_type: str = "manufactured") -> Part:
    _company(db)
    n = _next()
    part = Part(
        part_number=f"REL-{n}",
        name=f"Part {n}",
        part_type=part_type,
        unit_of_measure="each",
        standard_cost=1,
        is_active=True,
        is_deleted=False,
        company_id=1,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def _bom(db: Session, part: Part) -> BOM:
    bom = BOM(part_id=part.id, revision="A", status="draft", is_active=True, is_deleted=False, company_id=1)
    db.add(bom)
    db.commit()
    db.refresh(bom)
    return bom


def _add(client, user, bom, component, **extra):
    body = {
        "component_part_id": component.id,
        "item_number": extra.pop("item_number", 10),
        "quantity": 1,
        "item_type": extra.pop("item_type", "make"),
    }
    body.update(extra)
    return client.post(f"/api/v1/bom/{bom.id}/items", headers=_headers(user), json=body)


def _stored(db: Session, item_id: int) -> BOMItem:
    db.rollback()
    db.expire_all()
    return db.query(BOMItem).filter(BOMItem.id == item_id).one()


def test_omitted_release_stays_unset_even_for_a_buy_line(client: TestClient, db_session: Session):
    user = _user(db_session)
    parent, component = _part(db_session), _part(db_session, part_type="purchased")
    bom = _bom(db_session, parent)
    response = _add(client, user, bom, component, item_type="buy", line_type="hardware")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["release_mode"] is None and body["release_group"] is None
    stored = _stored(db_session, body["id"])
    assert stored.release_mode is None and stored.release_group is None


def test_batch_group_is_stored_normalized_and_audited(client: TestClient, db_session: Session):
    user = _user(db_session)
    parent, component = _part(db_session), _part(db_session)
    bom = _bom(db_session, parent)
    response = _add(client, user, bom, component, release_mode="batch", release_group="  weld sub ")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["release_mode"], body["release_group"]) == ("batch", "WELD-SUB")
    stored = _stored(db_session, body["id"])
    assert (stored.release_mode, stored.release_group) == ("batch", "WELD-SUB")
    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "bom_line", AuditLog.resource_id == stored.id, AuditLog.action == "CREATE")
        .one()
    )
    assert row.new_values["release_group"] == "WELD-SUB"


def test_batch_without_a_group_writes_nothing(client: TestClient, db_session: Session):
    user = _user(db_session)
    parent, component = _part(db_session), _part(db_session)
    bom = _bom(db_session, parent)
    response = _add(client, user, bom, component, release_mode="batch")
    assert response.status_code == 422
    assert "release group" in response.json()["detail"]
    db_session.rollback()
    assert db_session.query(BOMItem).filter(BOMItem.bom_id == bom.id).count() == 0


def test_skip_cannot_carry_a_group(client: TestClient, db_session: Session):
    user = _user(db_session)
    parent, component = _part(db_session), _part(db_session)
    bom = _bom(db_session, parent)
    response = _add(client, user, bom, component, release_mode="skip", release_group="LASER")
    assert response.status_code == 422
    assert "skip" in response.json()["detail"].lower()


def test_quantity_edit_does_not_set_a_mode_on_an_unset_line(client: TestClient, db_session: Session):
    user = _user(db_session)
    parent, component = _part(db_session), _part(db_session)
    bom = _bom(db_session, parent)
    created = _add(client, user, bom, component)
    assert created.status_code == 200, created.text
    item_id = created.json()["id"]
    response = client.put(
        f"/api/v1/bom/items/{item_id}",
        headers=_headers(user),
        json={"quantity": 3},
    )
    assert response.status_code == 200, response.text
    assert response.json()["release_mode"] is None
    stored = _stored(db_session, item_id)
    assert stored.quantity == 3
    assert stored.release_mode is None and stored.release_group is None


def test_explicit_nulls_keep_an_existing_line_unset(client: TestClient, db_session: Session):
    user = _user(db_session)
    parent, component = _part(db_session), _part(db_session, part_type="purchased")
    bom = _bom(db_session, parent)
    created = _add(client, user, bom, component, item_type="buy", line_type="hardware")
    item_id = created.json()["id"]
    response = client.put(
        f"/api/v1/bom/items/{item_id}",
        headers=_headers(user),
        json={"release_mode": None, "release_group": None, "quantity": 1},
    )
    assert response.status_code == 200, response.text
    stored = _stored(db_session, item_id)
    assert stored.release_mode is None and stored.release_group is None


def test_inline_create_omits_the_mark(client: TestClient, db_session: Session):
    user = _user(db_session)
    parent, component = _part(db_session), _part(db_session)
    response = client.post(
        "/api/v1/bom/",
        headers=_headers(user),
        json={
            "part_id": parent.id,
            "revision": "A",
            "items": [
                {
                    "component_part_id": component.id,
                    "item_number": 10,
                    "quantity": 1,
                    "item_type": "make",
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    line = response.json()["items"][0]
    assert line["release_mode"] is None and line["release_group"] is None


def test_explode_and_flatten_keep_each_lines_mark(client: TestClient, db_session: Session):
    """A nested line keeps its own mark. Unset stays null on both reads."""
    user = _user(db_session)
    parent, sub, leaf, unset_part = _part(db_session), _part(db_session), _part(db_session), _part(db_session)
    bom = _bom(db_session, parent)
    sub_bom = _bom(db_session, sub)
    assert _add(client, user, sub_bom, leaf, release_mode="skip").status_code == 200
    assert _add(client, user, bom, sub, release_mode="batch", release_group="BRAKE", item_number=10).status_code == 200
    assert _add(client, user, bom, unset_part, item_number=20).status_code == 200

    exploded = client.get(f"/api/v1/bom/{bom.id}/explode", headers=_headers(user))
    assert exploded.status_code == 200, exploded.text
    rows = {row["component_part_id"]: row for row in exploded.json()["items"]}
    assert (rows[sub.id]["release_mode"], rows[sub.id]["release_group"]) == ("batch", "BRAKE")
    child = rows[sub.id]["children"][0]
    assert (child["release_mode"], child["release_group"]) == ("skip", None)
    assert (rows[unset_part.id]["release_mode"], rows[unset_part.id]["release_group"]) == (None, None)

    flat = client.get(f"/api/v1/bom/{bom.id}/flatten", headers=_headers(user))
    assert flat.status_code == 200, flat.text
    flat_rows = {row["part_id"]: row for row in flat.json()["items"]}
    assert (flat_rows[sub.id]["release_mode"], flat_rows[sub.id]["release_group"]) == ("batch", "BRAKE")
    assert (flat_rows[leaf.id]["release_mode"], flat_rows[leaf.id]["release_group"]) == ("skip", None)
    assert (flat_rows[unset_part.id]["release_mode"], flat_rows[unset_part.id]["release_group"]) == (None, None)
