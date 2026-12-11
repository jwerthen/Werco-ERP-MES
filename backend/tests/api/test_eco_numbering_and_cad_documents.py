"""Unit Change Log PR 1: per-company ECO numbering, the ECO type contract, and the ``cad`` document type.

* ``generate_eco_number`` is scoped to the active company (migration 139 made ``eco_number``
  unique per company), so two companies each get ``ECO-YYYYMMDD-001``.
* The ECO create contract takes the backend ``ECOType`` values; the page's old ``'design'``
  value is a 422 (the bug the frontend fix closes).
* ``cad`` is a document type labelled "CAD / DXF", CAD uploads get a fixed MIME type, and a
  newer CAD document never displaces the PDF drawing on the floor.
"""

from datetime import datetime

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.document import Document, DocumentType
from app.models.engineering_change import EngineeringChangeOrder
from app.models.user import UserRole
from app.services.storage_service import resolve_upload_mime_type
from tests.api.kiosk_test_helpers import (
    COMPANY_A,
    COMPANY_B,
    make_user,
    make_wo_with_operation,
    make_work_center,
    user_headers,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

ECO_API = "/api/v1/eco/eco/"


def _eco_body(eco_type: str = "design_change") -> dict:
    return {
        "title": "Change the bracket",
        "description": "valid description here",
        "eco_type": eco_type,
        "reason_for_change": "valid reason here",
    }


def test_two_companies_both_get_their_first_eco_number_of_the_day(client: TestClient, db_session: Session):
    a = make_user(db_session, company_id=COMPANY_A, role=UserRole.MANAGER)
    b = make_user(db_session, company_id=COMPANY_B, role=UserRole.MANAGER)
    today = datetime.now().strftime("%Y%m%d")

    first_a = client.post(ECO_API, headers=user_headers(a), json=_eco_body())
    assert first_a.status_code == status.HTTP_200_OK, first_a.text
    first_b = client.post(ECO_API, headers=user_headers(b), json=_eco_body())
    assert first_b.status_code == status.HTTP_200_OK, first_b.text
    second_a = client.post(ECO_API, headers=user_headers(a), json=_eco_body())
    assert second_a.status_code == status.HTTP_200_OK, second_a.text

    assert first_a.json()["eco_number"] == f"ECO-{today}-001"
    assert first_b.json()["eco_number"] == f"ECO-{today}-001"
    assert second_a.json()["eco_number"] == f"ECO-{today}-002"
    assert db_session.query(EngineeringChangeOrder).filter(EngineeringChangeOrder.company_id == COMPANY_B).count() == 1


@pytest.mark.parametrize(
    "eco_type",
    [
        "design_change",
        "process_change",
        "material_change",
        "documentation",
        "supplier_change",
        "cost_reduction",
        "quality_improvement",
    ],
)
def test_every_backend_eco_type_round_trips(client: TestClient, db_session: Session, eco_type: str):
    user = make_user(db_session, company_id=COMPANY_A, role=UserRole.MANAGER)
    resp = client.post(ECO_API, headers=user_headers(user), json=_eco_body(eco_type))
    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert resp.json()["eco_type"] == eco_type


@pytest.mark.parametrize("legacy_page_value", ["design", "process", "material", "other"])
def test_the_pages_old_type_values_are_refused(client: TestClient, db_session: Session, legacy_page_value: str):
    """Reproduces the user-facing bug: the page used to send these, and every one is a 422."""
    user = make_user(db_session, company_id=COMPANY_A, role=UserRole.MANAGER)
    resp = client.post(ECO_API, headers=user_headers(user), json=_eco_body(legacy_page_value))
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, resp.text


def test_document_types_list_offers_cad(client: TestClient, db_session: Session):
    user = make_user(db_session, company_id=COMPANY_A)
    types = client.get("/api/v1/documents/types/list", headers=user_headers(user)).json()
    assert {"value": "cad", "label": "CAD / DXF"} in types
    assert {"value": "drawing", "label": "Drawing"} in types


@pytest.mark.parametrize(
    "filename,client_type,expected",
    [
        ("part.dxf", "application/octet-stream", "image/vnd.dxf"),
        ("PART.DWG", None, "image/vnd.dwg"),
        ("part.step", "", "model/step"),
        ("part.stp", "application/octet-stream", "model/step"),
        ("drawing.pdf", "application/pdf", "application/pdf"),
        ("notes.txt", None, None),
    ],
)
def test_upload_mime_type_resolution(filename, client_type, expected):
    assert resolve_upload_mime_type(filename, client_type) == expected


def test_cad_upload_stores_fixed_mime_type(client: TestClient, db_session: Session, tmp_path, monkeypatch):
    import app.api.endpoints.documents as documents_endpoint

    monkeypatch.setattr(documents_endpoint, "UPLOAD_DIR", str(tmp_path))
    user = make_user(db_session, company_id=COMPANY_A, role=UserRole.ADMIN)
    resp = client.post(
        "/api/v1/documents/upload",
        headers=user_headers(user),
        data={"title": "Flat pattern", "document_type": "cad"},
        files={"file": ("UNIT-100-A.dxf", b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n", "application/octet-stream")},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    document = db_session.query(Document).filter(Document.title == "Flat pattern").one()
    assert document.document_type == DocumentType.CAD
    assert document.mime_type == "image/vnd.dxf"
    assert document.document_number.startswith("CAD-")


def test_newer_cad_document_never_displaces_the_floor_drawing(client: TestClient, db_session: Session):
    operator = make_user(db_session, role=UserRole.OPERATOR)
    wo, op = make_wo_with_operation(db_session, work_center=make_work_center(db_session))

    def doc(document_type: DocumentType, released_at: datetime, n: int) -> Document:
        document = Document(
            document_number=f"UCL-{n:05d}",
            revision="A",
            title=f"{document_type.value} {n}",
            document_type=document_type,
            part_id=wo.part_id,
            file_name=f"ucl-{n}.{'pdf' if document_type == DocumentType.DRAWING else 'dxf'}",
            status="released",
            released_at=released_at,
            company_id=COMPANY_A,
        )
        db_session.add(document)
        db_session.commit()
        db_session.refresh(document)
        return document

    drawing = doc(DocumentType.DRAWING, datetime(2026, 6, 1), 1)
    cad = doc(DocumentType.CAD, datetime(2026, 7, 1), 2)

    body = client.get(f"/api/v1/shop-floor/operations/{op.id}/documents", headers=user_headers(operator)).json()
    assert body["drawing"]["document_id"] == drawing.id

    # Nor can the CAD file be served inline at the point of use.
    inline = client.get(f"/api/v1/shop-floor/documents/{cad.id}/inline", headers=user_headers(operator))
    assert inline.status_code == status.HTTP_404_NOT_FOUND
