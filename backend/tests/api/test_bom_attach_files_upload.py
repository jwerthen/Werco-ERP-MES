"""``POST /documents/upload`` as the bulk "Attach files to BOM" dialog drives it (PR 3d).

The dialog matches each file to a direct line of the BOM being viewed and uploads it against that
line's COMPONENT part, carrying an ``idempotency_key`` per row and one ``upload_batch_id`` per batch.
These pin the brief's backend rows that are about that use rather than about the key itself
(``test_document_upload_idempotency.py`` owns the key's replay / 409 / tenant rules):

- a caller who passes ONLY by the Engineering grant uploads a fresh document to a component: 200;
- an Operator grantee revising a ``restricted`` predecessor gets the same 404 as a missing one,
  writes nothing, and its key is not consumed (the grant widens upload, never visibility);
- a component whose customer is export-controlled, under an assembly whose customer is not, is
  stored ``export_controlled`` (the COMPONENT's link decides, not the assembly's) and the response
  still echoes the row to an uploader who may not open it;
- two revisions of one head: the first 200, the second 409 "newer revision exists" with nothing
  written (on Postgres the chain lock serializes the race into exactly this order; SQLite runs it
  sequentially), while the winner's own key still replays 200.

Every name and record here is synthetic.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Dict

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.endpoints import documents as documents_router
from app.models.audit_log import AuditLog
from app.models.customer import Customer
from app.models.document import Document, DocumentType
from app.models.governance import CustomerContract
from app.models.user import User, UserRole
from app.services.document_revision_service import NEWER_REVISION_EXISTS_DETAIL, PREVIOUS_REVISION_NOT_FOUND_DETAIL
from app.services.storage_service import LocalStorageBackend
from tests.api.kiosk_test_helpers import make_user, user_headers
from tests.api.test_bom_explode_component_probe import add_line, make_bom, make_part

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
PDF = b"%PDF-1.4 synthetic WP-1001"


@pytest.fixture(autouse=True)
def local_files(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    monkeypatch.setattr(documents_router, "UPLOAD_DIR", str(uploads))
    monkeypatch.setattr(documents_router, "get_storage", lambda: LocalStorageBackend())
    return uploads


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    admin = make_user(db_session, role=UserRole.ADMIN)
    users = {
        "admin": admin,
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
        "granted_viewer": make_user(db_session, role=UserRole.VIEWER),
    }
    for key, user in users.items():
        if key.startswith("granted_"):
            user.engineering_authorized = True
            user.engineering_authorized_at = datetime.utcnow()
            user.engineering_authorized_by = admin.id
    db_session.commit()
    return users


def _assembly_with_component(db: Session):
    assembly = make_part(db)
    component = make_part(db)
    component.revision = "C"
    db.commit()
    bom = make_bom(db, assembly)
    add_line(db, bom, component, item_number=10)
    return assembly, component


def _upload(client: TestClient, headers: dict, *, content: bytes = PDF, file_name: str = "WP-1001.pdf", **values):
    data = {"title": "WP-1001", "document_type": "drawing", **{k: str(v) for k, v in values.items()}}
    return client.post(
        f"{API}/documents/upload",
        headers=headers,
        data=data,
        files={"file": (file_name, content, "application/pdf")},
    )


def _counts(db: Session) -> tuple:
    db.expire_all()
    return (
        db.query(Document).count(),
        db.query(AuditLog).filter(AuditLog.resource_type == "document").count(),
    )


def _create_row(db: Session, document_id: int) -> AuditLog:
    db.expire_all()
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "document", AuditLog.resource_id == document_id, AuditLog.action == "CREATE")
        .one()
    )


def _seed_document(db: Session, tmp_path, *, part_id: int, level: str) -> Document:
    path = tmp_path / f"seed-{uuid.uuid4().hex}.pdf"
    path.write_bytes(PDF)
    document = Document(
        document_number=f"DOC-{uuid.uuid4().hex[:8]}",
        title="WP-1001",
        revision="A",
        document_type=DocumentType.DRAWING,
        status="released",
        access_level=level,
        file_name=path.name,
        file_path=str(path),
        file_size=path.stat().st_size,
        mime_type="application/pdf",
        part_id=part_id,
        released_at=datetime.utcnow(),
        company_id=1,
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    return document


def _controlled_customer(db: Session, name: str) -> Customer:
    customer = Customer(name=name, code=f"C-{uuid.uuid4().hex[:6]}", company_id=1)
    db.add(customer)
    db.flush()
    db.add(
        CustomerContract(
            company_id=1,
            customer_id=customer.id,
            contract_name="Synthetic program",
            itar_controlled=True,
            default_data_classification="itar_export_controlled",
            active=True,
            expiration_date=datetime.utcnow() + timedelta(days=30),
        )
    )
    db.commit()
    return customer


# --------------------------------------------------------------------------- grant-only upload


@pytest.mark.parametrize("persona", ["granted_operator", "granted_viewer"])
def test_a_grant_only_callers_fresh_upload_to_a_component_is_200(client, db_session, people, persona):
    _, component = _assembly_with_component(db_session)
    key, batch = str(uuid.uuid4()), str(uuid.uuid4())

    response = _upload(
        client,
        user_headers(people[persona]),
        part_id=component.id,
        revision=component.revision,
        idempotency_key=key,
        upload_batch_id=batch,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["part_id"] == component.id
    assert body["revision"] == "C"
    assert body["access_level"] == "standard"
    extra = _create_row(db_session, body["id"]).extra_data or {}
    assert extra.get("idempotency_key") == key
    assert extra.get("upload_batch_id") == batch


def test_the_same_role_without_the_grant_is_still_403(client, db_session, people):
    _, component = _assembly_with_component(db_session)
    before = _counts(db_session)

    response = _upload(client, user_headers(people["operator"]), part_id=component.id, idempotency_key=uuid.uuid4())

    assert response.status_code == 403, response.text
    assert _counts(db_session) == before


# --------------------------------------------------------------------------- restricted predecessor


def test_an_operator_grantee_revising_a_restricted_predecessor_is_404_and_writes_nothing(
    client, db_session, people, tmp_path
):
    _, component = _assembly_with_component(db_session)
    predecessor = _seed_document(db_session, tmp_path, part_id=component.id, level="restricted")
    before = _counts(db_session)
    key = str(uuid.uuid4())
    values = dict(
        part_id=component.id,
        previous_revision_id=predecessor.id,
        revision="B",
        revision_notes="Hole moved",
        idempotency_key=key,
    )

    response = _upload(client, user_headers(people["granted_operator"]), **values)

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == PREVIOUS_REVISION_NOT_FOUND_DETAIL
    assert _counts(db_session) == before
    # The refused attempt left no key behind: a caller who MAY open it publishes under the same key
    # (a different user, so this also shows the key never crossed users).
    allowed = _upload(client, user_headers(people["quality"]), **values)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["previous_revision_id"] == predecessor.id


def test_the_same_restricted_predecessor_answers_like_a_missing_one(client, db_session, people, tmp_path):
    _, component = _assembly_with_component(db_session)
    predecessor = _seed_document(db_session, tmp_path, part_id=component.id, level="restricted")
    headers = user_headers(people["granted_operator"])
    common = dict(part_id=component.id, revision="B", revision_notes="Hole moved")

    hidden = _upload(client, headers, previous_revision_id=predecessor.id, **common)
    missing = _upload(client, headers, previous_revision_id=predecessor.id + 10_000, **common)

    assert (hidden.status_code, hidden.json()) == (missing.status_code, missing.json())


# --------------------------------------------------------------------------- export control by component


def test_a_controlled_component_under_an_uncontrolled_assembly_is_stored_export_controlled(client, db_session, people):
    assembly, component = _assembly_with_component(db_session)
    db_session.add(Customer(name="Open Commerce Co", code="OPENCO", company_id=1))
    _controlled_customer(db_session, "Synthetic Defense Co")
    assembly.customer_name = "Open Commerce Co"
    component.customer_name = "Synthetic Defense Co"
    db_session.commit()
    headers = user_headers(people["quality"])  # not export-authorized
    batch = str(uuid.uuid4())

    to_component = _upload(client, headers, part_id=component.id, idempotency_key=uuid.uuid4(), upload_batch_id=batch)
    to_assembly = _upload(
        client,
        headers,
        part_id=assembly.id,
        file_name="ACME-100.pdf",
        content=b"%PDF-1.4 synthetic ACME-100",
        idempotency_key=uuid.uuid4(),
        upload_batch_id=batch,
    )

    assert to_component.status_code == 200, to_component.text
    body = to_component.json()
    assert body["access_level"] == "export_controlled"
    assert body["access_level_raised"] is True
    assert body["access_level_raised_because"] == ["export_controlled_customer"]
    assert body["part_id"] == component.id
    db_session.expire_all()
    assert db_session.get(Document, body["id"]).access_level == "export_controlled"
    # The assembly's own upload in the same batch is not dragged up by its component.
    assert to_assembly.status_code == 200, to_assembly.text
    assert to_assembly.json()["access_level"] == "standard"
    assert to_assembly.json()["access_level_raised"] is False
    # The echoed row is one the uploader cannot list.
    listed = client.get(f"{API}/documents/", headers=headers, params={"part_id": component.id, "latest_only": True})
    assert listed.status_code == 200, listed.text
    assert body["id"] not in [row["id"] for row in listed.json()]


# --------------------------------------------------------------------------- two revisions of one head


def test_two_revisions_of_one_head_one_200_one_409(client, db_session, people):
    _, component = _assembly_with_component(db_session)
    headers = user_headers(people["quality"])
    head = _upload(client, headers, part_id=component.id)
    assert head.status_code == 200, head.text
    head_id = head.json()["id"]
    common = dict(part_id=component.id, previous_revision_id=head_id, revision_notes="Edge break")
    winner_key = str(uuid.uuid4())

    winner = _upload(client, headers, revision="B", idempotency_key=winner_key, **common)
    assert winner.status_code == 200, winner.text
    before = _counts(db_session)

    loser = _upload(
        client,
        user_headers(people["granted_operator"]),
        revision="B2",
        content=b"%PDF-1.4 synthetic other",
        idempotency_key=uuid.uuid4(),
        **common,
    )

    assert loser.status_code == 409, loser.text
    assert loser.json()["detail"] == NEWER_REVISION_EXISTS_DETAIL
    assert _counts(db_session) == before
    db_session.expire_all()
    assert db_session.query(Document).filter(Document.previous_revision_id == head_id).count() == 1
    # The winner's own retry is its original answer, not the loser's 409.
    replay = _upload(client, headers, revision="B", idempotency_key=winner_key, **common)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == winner.json()["id"]
