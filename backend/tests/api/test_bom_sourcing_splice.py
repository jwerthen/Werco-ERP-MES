"""BOM-line sourcing + splice grouping (Unit Change Log PR 1, migration 139).

Every BOM-line write path resolves and validates ``sourcing`` / ``splice_group`` through
``services/bom_line_sourcing``:

* ``customer_supplied`` sourcing <-> ``Part.customer_supplied``, both ways (422 naming the part);
* ``outsourced`` requires ``item_type = 'buy'`` (422);
* a set ``splice_group`` equals the find number's prefix before its first ``-`` (422);
* an UNSTATED sourcing on a new line defaults from the component (customer-supplied part ->
  ``customer_supplied``, else ``in_house``); a stated one is validated, never rewritten;
* an update re-checks a rule only when it changes a field that rule reads, so restating a
  pre-139 line keeps saving.
"""

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.part import Part
from app.models.user import User, UserRole

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

COMPANY_A = 1
TEST_PASSWORD_HASH = "$2b$12$abcdefghijklmnopqrstuv"
_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def _ensure_company(db: Session, company_id: int = COMPANY_A) -> None:
    if not db.query(Company).filter(Company.id == company_id).first():
        db.add(Company(id=company_id, name=f"Company {company_id}", slug=f"company-{company_id}", is_active=True))
        db.commit()


def make_user(db: Session, *, role: UserRole = UserRole.ADMIN) -> User:
    _ensure_company(db)
    n = _next()
    user = User(
        email=f"src-{n}@co1.test",
        employee_id=f"SRC-{n:05d}",
        first_name="Bom",
        last_name="Source",
        hashed_password=TEST_PASSWORD_HASH,
        role=role,
        is_active=True,
        is_superuser=False,
        company_id=COMPANY_A,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def headers_for(user: User) -> dict:
    token = create_access_token(subject=user.id, company_id=user.company_id)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def make_part(db: Session, *, customer_supplied: bool = False, part_number: str = None) -> Part:
    _ensure_company(db)
    n = _next()
    part = Part(
        part_number=part_number or f"UNIT-{100 + n}-A",
        name=f"Part {n}",
        part_type="manufactured",
        unit_of_measure="each",
        is_active=True,
        customer_supplied=customer_supplied,
        company_id=COMPANY_A,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def make_bom(db: Session, part: Part) -> BOM:
    bom = BOM(part_id=part.id, revision="A", status="draft", is_active=True, company_id=COMPANY_A)
    db.add(bom)
    db.commit()
    db.refresh(bom)
    return bom


def add_line(client: TestClient, headers: dict, bom: BOM, component: Part, **fields):
    body = {"component_part_id": component.id, "item_number": fields.pop("item_number", 10), "item_type": "buy"}
    body.update(fields)
    return client.post(f"/api/v1/bom/{bom.id}/items", headers=headers, json=body)


# ---------------------------------------------------------------------------
# Single add
# ---------------------------------------------------------------------------


def test_unstated_sourcing_defaults_in_house_and_is_served(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    resp = add_line(client, headers, bom, make_part(db_session))
    assert resp.status_code == status.HTTP_200_OK, resp.text
    body = resp.json()
    assert body["sourcing"] == "in_house"
    assert body["splice_group"] is None


def test_unstated_sourcing_on_customer_supplied_part_defaults_customer_supplied(
    client: TestClient, db_session: Session
):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    resp = add_line(client, headers, bom, make_part(db_session, customer_supplied=True))
    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert resp.json()["sourcing"] == "customer_supplied"


def test_stated_in_house_on_customer_supplied_part_is_422_naming_part(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    component = make_part(db_session, customer_supplied=True, part_number="ACME-CS-1")
    resp = add_line(client, headers, bom, component, sourcing="in_house")
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "ACME-CS-1" in resp.json()["detail"]
    assert db_session.query(BOMItem).filter(BOMItem.bom_id == bom.id).count() == 0


def test_customer_supplied_on_unflagged_part_is_422_naming_part(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    component = make_part(db_session, part_number="ACME-PLAIN-1")
    resp = add_line(client, headers, bom, component, sourcing="customer_supplied")
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "ACME-PLAIN-1" in resp.json()["detail"]


def test_outsourced_requires_buy(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    component = make_part(db_session)
    refused = add_line(client, headers, bom, component, sourcing="outsourced", item_type="make")
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, refused.text
    assert "buy" in refused.json()["detail"]
    ok = add_line(client, headers, bom, component, sourcing="outsourced", item_type="buy")
    assert ok.status_code == status.HTTP_200_OK, ok.text
    assert ok.json()["sourcing"] == "outsourced"


def test_unknown_sourcing_is_422(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    resp = add_line(client, headers, bom, make_part(db_session), sourcing="borrowed")
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


@pytest.mark.parametrize(
    "find_number,splice_group,ok",
    [("27-1", "27", True), ("27-4", " 27 ", True), ("27-1", "28", False), ("27", "27", False), (None, "27", False)],
)
def test_splice_group_must_match_find_prefix(
    client: TestClient, db_session: Session, find_number, splice_group, ok: bool
):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    resp = add_line(client, headers, bom, make_part(db_session), find_number=find_number, splice_group=splice_group)
    if ok:
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert resp.json()["splice_group"] == "27"
    else:
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
        assert "splice group" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# BOM create with inline lines
# ---------------------------------------------------------------------------


def test_create_bom_inline_line_is_validated(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    parent = make_part(db_session)
    component = make_part(db_session, customer_supplied=True, part_number="ACME-CS-2")
    resp = client.post(
        "/api/v1/bom/",
        headers=headers,
        json={
            "part_id": parent.id,
            "items": [
                {"component_part_id": component.id, "item_number": 10, "item_type": "buy", "sourcing": "in_house"}
            ],
        },
    )
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "ACME-CS-2" in resp.json()["detail"]

    ok = client.post(
        "/api/v1/bom/",
        headers=headers,
        json={
            "part_id": parent.id,
            "items": [{"component_part_id": component.id, "item_number": 10, "item_type": "buy"}],
        },
    )
    assert ok.status_code == status.HTTP_200_OK, ok.text
    assert ok.json()["items"][0]["sourcing"] == "customer_supplied"


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------


def _legacy_line(db: Session, bom: BOM, component: Part, **fields) -> BOMItem:
    """A pre-139-shaped line written at the model layer: it reads ``in_house``."""
    item = BOMItem(
        bom_id=bom.id,
        component_part_id=component.id,
        item_number=10,
        quantity=1.0,
        item_type=fields.pop("item_type", "buy"),
        line_type="component",
        unit_of_measure="each",
        company_id=COMPANY_A,
        **fields,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def test_restating_legacy_line_on_customer_supplied_part_still_saves(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    component = make_part(db_session, customer_supplied=True)
    item = _legacy_line(db_session, bom, component)
    assert item.sourcing == "in_house"

    # The BOM item editor sends its whole form: unchanged sourcing + a real edit.
    resp = client.put(
        f"/api/v1/bom/items/{item.id}",
        headers=headers,
        json={"quantity": 3, "sourcing": "in_house", "find_number": "", "splice_group": None},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert resp.json()["quantity"] == 3
    assert resp.json()["sourcing"] == "in_house"


def test_update_changing_sourcing_is_validated(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    component = make_part(db_session, part_number="ACME-PLAIN-2")
    item = _legacy_line(db_session, bom, component)

    refused = client.put(f"/api/v1/bom/items/{item.id}", headers=headers, json={"sourcing": "customer_supplied"})
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, refused.text
    assert "ACME-PLAIN-2" in refused.json()["detail"]

    cleared = client.put(f"/api/v1/bom/items/{item.id}", headers=headers, json={"sourcing": None})
    assert cleared.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    ok = client.put(f"/api/v1/bom/items/{item.id}", headers=headers, json={"sourcing": "outsourced"})
    assert ok.status_code == status.HTTP_200_OK, ok.text
    db_session.refresh(item)
    assert item.sourcing == "outsourced"

    # Moving an outsourced line off 'buy' is refused.
    to_make = client.put(f"/api/v1/bom/items/{item.id}", headers=headers, json={"item_type": "make"})
    assert to_make.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, to_make.text


def test_update_splice_group_checked_against_find_number(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    item = _legacy_line(db_session, bom, make_part(db_session), find_number="27-2")

    ok = client.put(f"/api/v1/bom/items/{item.id}", headers=headers, json={"splice_group": "27"})
    assert ok.status_code == status.HTTP_200_OK, ok.text
    assert ok.json()["splice_group"] == "27"

    # Renumbering the find # away from its group is refused while the group stands.
    refused = client.put(f"/api/v1/bom/items/{item.id}", headers=headers, json={"find_number": "31-2"})
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, refused.text

    # Blank clears it.
    cleared = client.put(f"/api/v1/bom/items/{item.id}", headers=headers, json={"splice_group": "  "})
    assert cleared.status_code == status.HTTP_200_OK, cleared.text
    assert cleared.json()["splice_group"] is None


# ---------------------------------------------------------------------------
# Read models
# ---------------------------------------------------------------------------


def test_get_explode_and_flatten_carry_the_fields(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    bom = make_bom(db_session, make_part(db_session))
    _legacy_line(db_session, bom, make_part(db_session), find_number="27-1", splice_group="27", sourcing="outsourced")

    got = client.get(f"/api/v1/bom/{bom.id}", headers=headers).json()
    assert got["items"][0]["sourcing"] == "outsourced"
    assert got["items"][0]["splice_group"] == "27"

    listed = client.get("/api/v1/bom/", headers=headers).json()
    row = next(b for b in listed if b["id"] == bom.id)
    assert row["items"][0]["sourcing"] == "outsourced"

    exploded = client.get(f"/api/v1/bom/{bom.id}/explode", headers=headers).json()
    assert exploded["items"][0]["sourcing"] == "outsourced"
    assert exploded["items"][0]["splice_group"] == "27"

    flat = client.get(f"/api/v1/bom/{bom.id}/flatten", headers=headers).json()
    assert flat["items"][0]["sourcing"] == "outsourced"
    assert flat["items"][0]["splice_group"] == "27"


# ---------------------------------------------------------------------------
# Import commit
# ---------------------------------------------------------------------------


def _commit(client: TestClient, headers: dict, assembly: str, items: list):
    return client.post(
        "/api/v1/bom/import/commit",
        headers=headers,
        json={"document_type": "bom", "assembly": {"part_number": assembly, "name": "Assy"}, "items": items},
    )


def test_import_without_new_columns_takes_defaults(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    make_part(db_session, customer_supplied=True, part_number="ACME-CS-IMP")
    resp = _commit(
        client,
        headers,
        "ACME-ASSY-1",
        [
            {"line_number": 10, "part_number": "ACME-NEW-1", "description": "Bracket", "item_type": "make"},
            {"line_number": 20, "part_number": "ACME-CS-IMP", "description": "Customer kit", "item_type": "buy"},
        ],
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    lines = db_session.query(BOMItem).filter(BOMItem.bom_id == resp.json()["bom_id"]).order_by(BOMItem.item_number)
    assert [(line.sourcing, line.splice_group) for line in lines] == [("in_house", None), ("customer_supplied", None)]


def test_import_with_new_columns(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    resp = _commit(
        client,
        headers,
        "ACME-ASSY-2",
        [
            {
                "line_number": 10,
                "part_number": "ACME-PC-1",
                "description": "Splice piece",
                "item_type": "buy",
                "find_number": "27-1",
                "splice_group": "27",
                "sourcing": "Outsourced",
            },
        ],
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    line = db_session.query(BOMItem).filter(BOMItem.bom_id == resp.json()["bom_id"]).one()
    assert (line.sourcing, line.splice_group) == ("outsourced", "27")


def test_import_refuses_bad_line_and_rolls_back(client: TestClient, db_session: Session):
    headers = headers_for(make_user(db_session))
    resp = _commit(
        client,
        headers,
        "ACME-ASSY-3",
        [
            {"line_number": 10, "part_number": "ACME-OK-3", "description": "Fine"},
            {"line_number": 20, "part_number": "ACME-BAD-3", "description": "Bad", "sourcing": "customer_supplied"},
        ],
    )
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text
    assert "Line 20" in resp.json()["detail"]
    db_session.expire_all()
    assert db_session.query(Part).filter(Part.part_number == "ACME-ASSY-3").first() is None
