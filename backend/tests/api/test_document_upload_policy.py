"""``POST /documents/upload``: the size cap (413) and the file-extension allow-list (415).

PR 3a hardening. Pins:

- an upload over ``settings.DOCUMENT_UPLOAD_MAX_BYTES`` is refused 413 with a plain detail naming the
  limit in MB, and NOTHING is written: no document row, no audit row, no stored blob;
- the bound holds even when Starlette's counted ``file.size`` is missing (the bounded read);
- an extension off the allow-list, or a name with no extension, is refused 415 with nothing written;
- the extension is judged case-insensitively on the name's LAST suffix;
- every extension the existing upload callers send (pdf, dxf, png, txt) is still accepted;
- the setting rejects a non-positive cap at boot.
"""

from __future__ import annotations

from typing import Dict

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.endpoints import documents as documents_router
from app.core.config import Settings, settings
from app.core.upload_limits import read_upload_within_limit
from app.models.audit_log import AuditLog
from app.models.document import Document
from app.models.user import User, UserRole
from app.services.document_upload_policy import (
    DOCUMENT_UPLOAD_EXTENSIONS,
    UNSUPPORTED_DOCUMENT_TYPE_DETAIL,
    document_file_extension,
    document_too_large_detail,
    is_allowed_document_file_name,
)
from app.services.storage_service import LocalStorageBackend
from tests.api.kiosk_test_helpers import make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"


@pytest.fixture(autouse=True)
def local_files(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    monkeypatch.setattr(documents_router, "UPLOAD_DIR", str(uploads))
    monkeypatch.setattr(documents_router, "get_storage", lambda: LocalStorageBackend())
    return uploads


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    users = {"quality": make_user(db_session, role=UserRole.QUALITY)}
    db_session.commit()
    return users


def _upload(client: TestClient, headers: dict, file_name: str, content: bytes, mime: str = "application/octet-stream"):
    return client.post(
        f"{API}/documents/upload",
        headers=headers,
        data={"title": "ACME-100 drawing", "document_type": "drawing"},
        files={"file": (file_name, content, mime)},
    )


def _stored_files(uploads) -> list:
    return [p for p in uploads.rglob("*") if p.is_file()] if uploads.exists() else []


def _document_count(db: Session) -> int:
    return db.query(Document).count()


def _audit_count(db: Session) -> int:
    return db.query(AuditLog).filter(AuditLog.resource_type == "document").count()


# ---------------------------------------------------------------------------
# Size cap (413)
# ---------------------------------------------------------------------------


def test_default_cap_is_50_mib():
    assert Settings.model_fields["DOCUMENT_UPLOAD_MAX_BYTES"].default == 50 * 1024 * 1024


@pytest.mark.parametrize("bad", [0, -1])
def test_non_positive_cap_fails_boot(bad):
    with pytest.raises(ValueError, match="DOCUMENT_UPLOAD_MAX_BYTES"):
        Settings.validate_document_upload_max_bytes(bad)


def test_over_the_cap_is_413_and_writes_nothing(client, db_session, people, monkeypatch, local_files):
    monkeypatch.setattr(settings, "DOCUMENT_UPLOAD_MAX_BYTES", 1024 * 1024)
    documents_before, audits_before = _document_count(db_session), _audit_count(db_session)

    response = _upload(client, user_headers(people["quality"]), "ACME-100.pdf", b"%PDF" + b"0" * (1024 * 1024))

    assert response.status_code == 413, response.text
    assert response.json()["detail"] == "File too large. Documents can be at most 1 MB."
    assert _document_count(db_session) == documents_before
    assert _audit_count(db_session) == audits_before
    assert _stored_files(local_files) == []


def test_exactly_at_the_cap_is_accepted(client, db_session, people, monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENT_UPLOAD_MAX_BYTES", 2048)

    response = _upload(client, user_headers(people["quality"]), "ACME-100.pdf", b"%PDF" + b"0" * 2044)

    assert response.status_code == 200, response.text
    assert response.json()["file_size"] == 2048


def test_detail_names_the_default_limit_in_mb():
    assert document_too_large_detail(50 * 1024 * 1024) == "File too large. Documents can be at most 50 MB."


@pytest.mark.asyncio
async def test_bounded_read_refuses_when_starlette_did_not_count_the_size():
    """``file.size`` is None for an UploadFile built outside the form parser; the read still bounds it."""
    import io

    upload = UploadFile(file=io.BytesIO(b"x" * 101), filename="ACME-100.pdf")
    assert upload.size is None
    with pytest.raises(HTTPException) as caught:
        await read_upload_within_limit(upload, 100, detail=document_too_large_detail(100))
    assert caught.value.status_code == 413


# ---------------------------------------------------------------------------
# Extension allow-list (415)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("file_name", ["payload.exe", "script.sh", "page.html", "macro.js", "README", ".bashrc"])
def test_refused_types_are_415_and_write_nothing(client, db_session, people, local_files, file_name):
    documents_before, audits_before = _document_count(db_session), _audit_count(db_session)

    response = _upload(client, user_headers(people["quality"]), file_name, b"not a record")

    assert response.status_code == 415, response.text
    assert response.json()["detail"] == UNSUPPORTED_DOCUMENT_TYPE_DETAIL
    assert _document_count(db_session) == documents_before
    assert _audit_count(db_session) == audits_before
    assert _stored_files(local_files) == []


@pytest.mark.parametrize(
    "file_name, mime",
    [
        ("ACME-100.pdf", "application/pdf"),
        ("ACME-100-A.DXF", "application/dxf"),
        ("photo.PNG", "image/png"),
        ("setup.txt", "text/plain"),
        ("model.x_t", "application/octet-stream"),
    ],
)
def test_existing_and_mixed_case_extensions_are_accepted(client, people, file_name, mime):
    response = _upload(client, user_headers(people["quality"]), file_name, b"synthetic content", mime)
    assert response.status_code == 200, response.text
    assert response.json()["file_name"] == file_name


def test_extension_is_the_last_suffix_case_insensitive():
    assert document_file_extension("ACME-100.Rev-B.PDF") == ".pdf"
    assert document_file_extension("archive.tar.gz") == ".gz"
    assert document_file_extension("C:\\drawings\\ACME-100.step") == ".step"
    assert document_file_extension("dir.v2/README") is None
    assert document_file_extension(".bashrc") is None
    assert document_file_extension("trailing.") is None
    assert document_file_extension("") is None
    assert document_file_extension(None) is None
    assert not is_allowed_document_file_name("archive.tar.gz")
    assert is_allowed_document_file_name("ACME-100.SLDPRT")


def test_allow_list_shape():
    assert isinstance(DOCUMENT_UPLOAD_EXTENSIONS, frozenset)
    assert all(ext.startswith(".") and ext == ext.lower() for ext in DOCUMENT_UPLOAD_EXTENSIONS)
    for executable in (".exe", ".bat", ".cmd", ".sh", ".ps1", ".js", ".html", ".htm", ".svg", ".dll"):
        assert executable not in DOCUMENT_UPLOAD_EXTENSIONS
    for kept in (".pdf", ".dxf", ".dwg", ".step", ".stp", ".png", ".jpg", ".xlsx", ".csv", ".docx", ".txt", ".zip"):
        assert kept in DOCUMENT_UPLOAD_EXTENSIONS


def test_every_extension_already_stored_in_production_stays_allowed():
    # Read-only production check on 2026-12-10: these are every extension on a live document.
    # The cap must never refuse a file type the shop already uploads.
    for in_use in (".pdf", ".doc", ".docx", ".xlsx", ".docm", ".xlsm"):
        assert in_use in DOCUMENT_UPLOAD_EXTENSIONS


# ---------------------------------------------------------------------------
# Revision uploads (previous_revision_id) go through the same door
# ---------------------------------------------------------------------------


def _upload_revision(client, headers, previous_id: int, file_name: str, content: bytes):
    return client.post(
        f"{API}/documents/upload",
        headers=headers,
        data={
            "title": "ACME-100 drawing",
            "document_type": "drawing",
            "previous_revision_id": str(previous_id),
            "revision": "B",
            "revision_notes": "Revised tolerance",
        },
        files={"file": (file_name, content, "application/octet-stream")},
    )


def test_revision_upload_with_an_allowed_extension_still_links_its_predecessor(client, db_session, people):
    headers = user_headers(people["quality"])
    original = _upload(client, headers, "ACME-100.pdf", b"%PDF rev A", "application/pdf")
    assert original.status_code == 200, original.text

    revised = _upload_revision(client, headers, original.json()["id"], "ACME-100-B.STEP", b"synthetic step")

    assert revised.status_code == 200, revised.text
    row = db_session.query(Document).filter(Document.id == revised.json()["id"]).one()
    assert row.previous_revision_id == original.json()["id"]
    assert row.revision == "B"
    assert row.file_name == "ACME-100-B.STEP"


@pytest.mark.parametrize("file_name, oversize", [("ACME-100-B.pdf", True), ("ACME-100-B.html", False)])
def test_refused_revision_upload_writes_nothing_and_leaves_the_predecessor_alone(
    client, db_session, people, monkeypatch, local_files, file_name, oversize
):
    headers = user_headers(people["quality"])
    original = _upload(client, headers, "ACME-100.pdf", b"%PDF rev A", "application/pdf")
    assert original.status_code == 200, original.text
    original_id = original.json()["id"]
    before_row = db_session.query(Document).filter(Document.id == original_id).one()
    before_status, before_updated = before_row.status, before_row.updated_at
    stored_before = _stored_files(local_files)
    documents_before, audits_before = _document_count(db_session), _audit_count(db_session)
    if oversize:
        monkeypatch.setattr(settings, "DOCUMENT_UPLOAD_MAX_BYTES", 64)

    response = _upload_revision(client, headers, original_id, file_name, b"x" * 128)

    assert response.status_code == (413 if oversize else 415), response.text
    assert _document_count(db_session) == documents_before
    assert _audit_count(db_session) == audits_before
    assert _stored_files(local_files) == stored_before
    db_session.expire_all()
    after_row = db_session.query(Document).filter(Document.id == original_id).one()
    assert (after_row.status, after_row.updated_at) == (before_status, before_updated)
    assert db_session.query(Document).filter(Document.previous_revision_id == original_id).count() == 0


def test_a_cap_change_applies_without_restart(client, people, monkeypatch):
    """The cap is read per request: the same bytes pass, then fail, then pass as the setting moves."""
    headers = user_headers(people["quality"])
    content = b"%PDF" + b"0" * 4092  # 4096 bytes
    monkeypatch.setattr(settings, "DOCUMENT_UPLOAD_MAX_BYTES", 4096)
    assert _upload(client, headers, "ACME-101.pdf", content, "application/pdf").status_code == 200
    monkeypatch.setattr(settings, "DOCUMENT_UPLOAD_MAX_BYTES", 4095)
    assert _upload(client, headers, "ACME-102.pdf", content, "application/pdf").status_code == 413
