"""``POST /documents/upload``: ``idempotency_key`` and ``upload_batch_id`` (bulk "Attach files to BOM").

Pins:

- the same key, same user, same company, same file and fields replays the ORIGINAL response
  (same document id) and publishes nothing: no second document, audit row or stored blob;
- the same key with another file or any other field is 409 with nothing written;
- another user's or another company's key is never replayed (a fresh document);
- a malformed key or batch id is 422 with nothing written;
- a replayed REVISION answers 200 again rather than the 409 "newer revision exists";
- a replay of a document stored above what the uploader may open still echoes it;
- a replay of a row someone else has since put out of the uploader's reach echoes the ORIGINAL
  answer (the CREATE row's ``new_values``), never its current state; a still-visible row is echoed as now;
- a key whose document was since deleted is 409;
- a failed (rolled-back) attempt leaves no key, so its retry publishes;
- the per-key lock is taken BEFORE the lookup (the concurrency guarantee on Postgres);
- the lookup is tenant- and user-bound in the SQL it compiles to;
- ``upload_batch_id`` is recorded in the CREATE audit row's ``extra_data``.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta
from typing import Dict

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.api.endpoints import documents as documents_router
from app.models.audit_log import AuditLog
from app.models.customer import Customer
from app.models.document import Document
from app.models.governance import CustomerContract
from app.models.part import Part
from app.models.user import User, UserRole
from app.services import document_upload_idempotency as idem
from app.services.audit_service import AuditService, AuditWriteError
from app.services.storage_service import LocalStorageBackend
from tests.api.kiosk_test_helpers import ensure_company, make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
PDF = b"%PDF-1.4 synthetic ACME-100"


@pytest.fixture(autouse=True)
def local_files(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    monkeypatch.setattr(documents_router, "UPLOAD_DIR", str(uploads))
    monkeypatch.setattr(documents_router, "get_storage", lambda: LocalStorageBackend())
    return uploads


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    users = {
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "other_company": make_user(db_session, role=UserRole.QUALITY, company_id=2),
    }
    db_session.commit()
    return users


def _upload(client: TestClient, headers: dict, *, content: bytes = PDF, file_name: str = "WP-1001.pdf", **values):
    data = {"title": "WP-1001 drawing", "document_type": "drawing", **{k: str(v) for k, v in values.items()}}
    return client.post(
        f"{API}/documents/upload",
        headers=headers,
        data=data,
        files={"file": (file_name, content, "application/pdf")},
    )


def _stored_files(uploads) -> list:
    return sorted(p for p in uploads.rglob("*") if p.is_file()) if uploads.exists() else []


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


# --------------------------------------------------------------------------- #
# Replay
# --------------------------------------------------------------------------- #


def test_same_key_replays_the_original_response_and_writes_nothing(client, db_session, people, local_files):
    headers = user_headers(people["quality"])
    key = str(uuid.uuid4())
    first = _upload(client, headers, idempotency_key=key)
    assert first.status_code == 200, first.text
    before, stored = _counts(db_session), _stored_files(local_files)

    second = _upload(client, headers, idempotency_key=key)

    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["document_number"] == first.json()["document_number"]
    assert second.json()["access_level_raised"] == first.json()["access_level_raised"]
    assert _counts(db_session) == before
    assert _stored_files(local_files) == stored


def test_key_and_fingerprint_are_recorded_on_the_create_audit_row(client, db_session, people):
    key = str(uuid.uuid4()).upper()  # canonicalized to lower case
    response = _upload(client, user_headers(people["quality"]), idempotency_key=key)
    assert response.status_code == 200, response.text
    extra = _create_row(db_session, response.json()["id"]).extra_data
    assert extra["idempotency_key"] == key.lower()
    assert len(extra["idempotency_fingerprint"]) == 64
    assert extra["content_sha256"] == hashlib.sha256(PDF).hexdigest()


def test_no_key_publishes_every_time(client, db_session, people):
    headers = user_headers(people["quality"])
    first = _upload(client, headers)
    second = _upload(client, headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] != second.json()["id"]
    assert "idempotency_key" not in (_create_row(db_session, first.json()["id"]).extra_data or {})


@pytest.mark.parametrize(
    "change",
    [
        {"content": b"%PDF-1.4 another file"},
        {"file_name": "WP-1001-ALT.pdf"},
        {"title": "Another title"},
        {"document_type": "cad"},
        {"revision": "B"},
        {"description": "changed"},
        {"upload_batch_id": "8d2e1f3a-0000-4000-8000-000000000001"},
    ],
)
def test_same_key_with_a_different_file_or_field_is_409_and_writes_nothing(
    client, db_session, people, local_files, change
):
    headers = user_headers(people["quality"])
    key = str(uuid.uuid4())
    assert _upload(client, headers, idempotency_key=key).status_code == 200
    before, stored = _counts(db_session), _stored_files(local_files)

    content = change.pop("content", PDF)
    file_name = change.pop("file_name", "WP-1001.pdf")
    response = _upload(client, headers, content=content, file_name=file_name, idempotency_key=key, **change)

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == idem.IDEMPOTENCY_KEY_REUSED_DETAIL
    assert _counts(db_session) == before
    assert _stored_files(local_files) == stored


def test_another_users_key_is_never_replayed(client, db_session, people):
    key = str(uuid.uuid4())
    first = _upload(client, user_headers(people["quality"]), idempotency_key=key)
    second = _upload(client, user_headers(people["manager"]), idempotency_key=key)
    assert first.status_code == second.status_code == 200, second.text
    assert first.json()["id"] != second.json()["id"]


def test_another_companys_key_is_never_replayed(client, db_session, people):
    key = str(uuid.uuid4())
    first = _upload(client, user_headers(people["quality"]), idempotency_key=key)
    second = _upload(client, user_headers(people["other_company"]), idempotency_key=key)
    assert first.status_code == second.status_code == 200, second.text
    assert first.json()["id"] != second.json()["id"]
    db_session.expire_all()
    assert db_session.query(Document).filter(Document.id == second.json()["id"]).one().company_id == 2


@pytest.mark.parametrize("field", ["idempotency_key", "upload_batch_id"])
@pytest.mark.parametrize("bad", ["not-a-uuid", "12345", "8d2e1f3a-0000-4000-8000"])
def test_malformed_uuid_is_422_and_writes_nothing(client, db_session, people, local_files, field, bad):
    before, stored = _counts(db_session), _stored_files(local_files)
    response = _upload(client, user_headers(people["quality"]), **{field: bad})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == f"{field} must be a UUID"
    assert _counts(db_session) == before
    assert _stored_files(local_files) == stored


def test_a_replayed_revision_answers_200_not_newer_revision_exists(client, db_session, people):
    headers = user_headers(people["quality"])
    original = _upload(client, headers)
    assert original.status_code == 200, original.text
    key = str(uuid.uuid4())
    values = dict(
        previous_revision_id=original.json()["id"], revision="B", revision_notes="Hole moved", idempotency_key=key
    )
    first = _upload(client, headers, file_name="WP-1001-B.pdf", content=b"%PDF rev B", **values)
    assert first.status_code == 200, first.text

    retry = _upload(client, headers, file_name="WP-1001-B.pdf", content=b"%PDF rev B", **values)

    assert retry.status_code == 200, retry.text
    assert retry.json()["id"] == first.json()["id"]
    db_session.expire_all()
    assert db_session.query(Document).filter(Document.previous_revision_id == original.json()["id"]).count() == 1


def test_a_replay_still_echoes_a_document_raised_above_what_the_uploader_may_open(client, db_session, people):
    ensure_company(db_session, 1)
    customer = Customer(name="Synthetic Defense Co", code="SDC-1", company_id=1)
    db_session.add(customer)
    db_session.flush()
    db_session.add(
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
    part = Part(
        part_number="ACME-100",
        name="Synthetic bracket",
        part_type="manufactured",
        customer_name="Synthetic Defense Co",
        company_id=1,
    )
    db_session.add(part)
    db_session.commit()
    headers = user_headers(people["quality"])  # not export-authorized
    key = str(uuid.uuid4())

    first = _upload(client, headers, part_id=part.id, idempotency_key=key)
    assert first.status_code == 200, first.text
    assert first.json()["access_level"] == "export_controlled"
    assert first.json()["access_level_raised"] is True
    # The uploader cannot see it in the library...
    listed = client.get(f"{API}/documents/", headers=headers, params={"part_id": part.id, "latest_only": True})
    assert listed.status_code == 200
    assert first.json()["id"] not in [row["id"] for row in listed.json()]

    retry = _upload(client, headers, part_id=part.id, idempotency_key=key)

    # ...but the retry is the original answer, not a second, equally invisible copy.
    assert retry.status_code == 200, retry.text
    body = retry.json()
    assert body["id"] == first.json()["id"]
    assert body["access_level_raised"] is True
    assert body["access_level_requested"] == first.json()["access_level_requested"]
    assert body["access_level_raised_because"] == ["export_controlled_customer"]
    db_session.expire_all()
    assert db_session.query(Document).filter(Document.part_id == part.id).count() == 1


def test_a_replay_after_someone_else_restricts_the_document_echoes_the_original_not_the_change(
    client, db_session, people
):
    headers = user_headers(people["quality"])  # not export-authorized
    key = str(uuid.uuid4())
    first = _upload(client, headers, idempotency_key=key, description="as uploaded")
    assert first.status_code == 200, first.text
    assert first.json()["access_level"] == "standard"
    # Someone else raises the level afterwards (stands in for POST /documents/{id}/access-level)
    # and the row changes in other ways too; the uploader can no longer open it.
    db_session.query(Document).filter(Document.id == first.json()["id"]).update(
        {"access_level": "export_controlled", "status": "obsolete", "description": "changed later"}
    )
    db_session.commit()
    assert client.get(f"{API}/documents/{first.json()['id']}", headers=headers).status_code == 404

    retry = _upload(client, headers, idempotency_key=key, description="as uploaded")

    assert retry.status_code == 200, retry.text
    body = retry.json()
    assert body["id"] == first.json()["id"]
    # The original answer, never the later change to a row the uploader is no longer cleared for.
    for field_name in ("access_level", "status", "description", "title", "revision", "document_number"):
        assert body[field_name] == first.json()[field_name], field_name
    assert body["access_level_raised"] is False


def test_a_replay_of_a_still_visible_document_returns_it_as_it_is_now(client, db_session, people):
    headers = user_headers(people["quality"])
    key = str(uuid.uuid4())
    first = _upload(client, headers, idempotency_key=key)
    assert first.status_code == 200, first.text
    db_session.query(Document).filter(Document.id == first.json()["id"]).update({"status": "obsolete"})
    db_session.commit()

    retry = _upload(client, headers, idempotency_key=key)

    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "obsolete"


def test_a_key_whose_document_was_deleted_is_409(client, db_session, people):
    headers = user_headers(people["quality"])
    key = str(uuid.uuid4())
    first = _upload(client, headers, idempotency_key=key)
    assert first.status_code == 200, first.text
    # Out-of-band removal stands in for the (Admin/Manager) delete verb.
    db_session.query(Document).filter(Document.id == first.json()["id"]).delete()
    db_session.commit()

    retry = _upload(client, headers, idempotency_key=key)

    assert retry.status_code == 409, retry.text
    assert retry.json()["detail"] == idem.IDEMPOTENCY_KEY_DOCUMENT_GONE_DETAIL


def test_a_rolled_back_attempt_leaves_no_key_so_its_retry_publishes(client, db_session, people, monkeypatch):
    headers = user_headers(people["quality"])
    key = str(uuid.uuid4())
    real = AuditService.log_required

    def refuse(self, *args, **kwargs):
        raise AuditWriteError("audit store down")

    monkeypatch.setattr(AuditService, "log_required", refuse)
    failed = _upload(client, headers, idempotency_key=key)
    assert failed.status_code == 503, failed.text
    monkeypatch.setattr(AuditService, "log_required", real)

    retry = _upload(client, headers, idempotency_key=key)

    assert retry.status_code == 200, retry.text
    db_session.expire_all()
    assert db_session.query(Document).count() == 1


def test_the_key_lock_is_taken_before_the_lookup(client, db_session, people, monkeypatch):
    """On Postgres the second of two concurrent same-key requests waits on this lock, then finds the first's row."""
    calls = []
    real_lock, real_find = idem.lock_idempotency_key, idem.find_prior_upload

    def lock(db, company_id, user_id, key):
        calls.append(("lock", company_id, user_id, key))
        return real_lock(db, company_id, user_id, key)

    def find(db, company_id, user_id, key):
        calls.append(("find", company_id, user_id, key))
        return real_find(db, company_id, user_id, key)

    monkeypatch.setattr(documents_router, "lock_idempotency_key", lock)
    monkeypatch.setattr(documents_router, "find_prior_upload", find)
    key = str(uuid.uuid4())
    user = people["quality"]

    assert _upload(client, user_headers(user), idempotency_key=key).status_code == 200

    assert calls == [("lock", 1, user.id, key), ("find", 1, user.id, key)]


def test_lock_namespace_is_per_user_and_key(monkeypatch):
    seen = []
    monkeypatch.setattr(
        idem, "acquire_generator_lock", lambda db, namespace, company_id: seen.append((namespace, company_id))
    )
    idem.lock_idempotency_key(object(), 7, 42, "k")
    assert seen == [("document_upload_idempotency:42:k", 7)]


def test_lookup_sql_is_bound_to_company_user_document_create_and_key(db_session):
    statement = idem.prior_upload_query(db_session, 7, 42, "k").statement
    compiled = statement.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    for column in ("company_id", "user_id", "resource_type", "action"):
        assert f"audit_logs.{column} = " in sql
    assert "->>" in sql  # JSON text extraction of extra_data on Postgres
    assert set(compiled.params.values()) >= {7, 42, "document", "CREATE", "k", "idempotency_key"}


# --------------------------------------------------------------------------- #
# Batch id
# --------------------------------------------------------------------------- #


def test_upload_batch_id_is_recorded_on_the_create_audit_row(client, db_session, people):
    batch = str(uuid.uuid4())
    headers = user_headers(people["quality"])
    first = _upload(client, headers, upload_batch_id=batch)
    second = _upload(client, headers, file_name="WP-1002.pdf", upload_batch_id=batch)
    assert first.status_code == second.status_code == 200
    for response in (first, second):
        assert _create_row(db_session, response.json()["id"]).extra_data["upload_batch_id"] == batch


def test_no_batch_id_records_none(client, db_session, people):
    response = _upload(client, user_headers(people["quality"]))
    assert response.status_code == 200
    assert "upload_batch_id" not in (_create_row(db_session, response.json()["id"]).extra_data or {})


# --------------------------------------------------------------------------- #
# Pure helpers
# --------------------------------------------------------------------------- #


def test_parse_upload_uuid_canonicalizes_and_treats_blank_as_absent():
    value = "8D2E1F3A-0000-4000-8000-000000000001"
    assert idem.parse_upload_uuid(value, "idempotency_key") == value.lower()
    assert idem.parse_upload_uuid(None, "idempotency_key") is None
    assert idem.parse_upload_uuid("  ", "idempotency_key") is None


def test_fingerprint_is_order_independent_and_field_sensitive():
    a = idem.upload_request_fingerprint(title="t", part_id=1)
    assert a == idem.upload_request_fingerprint(part_id=1, title="t")
    assert a != idem.upload_request_fingerprint(title="t", part_id=2)
    assert a != idem.upload_request_fingerprint(title="t", part_id=None)
