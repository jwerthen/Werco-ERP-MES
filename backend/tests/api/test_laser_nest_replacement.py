"""Replacing a laser nest with a change record (migration 138).

Covers ``POST /laser-nests/{id}/replace``, ``GET /laser-nests/{id}/revisions``,
``GET /laser-nests/revisions``, ``GET /work-order-templates/{id}/nests`` and
``POST /work-order-templates/{id}/nests/{nest_key}/replace``:

* the new PDF is the next revision of the old PDF's chain HEAD (the old document untouched),
  or a fresh Rev A drawing when the nest had none;
* the owner's partly-cut / complete / finished-job rules, refused before any write;
* every API token refused; reasons validated; tenant isolation; the required audit row
  (503 + nothing saved, the stored blob removed);
* the template verbs: a direct replace, an applied work-order replacement, the CAS shared
  with refresh, and the revision carried by a template build and a duplicate;
* the document delete guard and the revision-label helper.

Fictitious names only: the repository is public.
"""

import json
import os
from datetime import datetime, timedelta

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.document import Document
from app.models.laser_nest import LaserNest
from app.models.laser_nest_revision import IMMUTABLE_MESSAGE, LaserNestRevision
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.models.work_order_material import AllocationSource, AllocationStatus, WorkOrderMaterialAllocation
from app.models.work_order_template import WorkOrderTemplate
from app.services import laser_nest_revision_service as revision_service
from app.services.audit_service import AuditService, AuditWriteError
from app.services.laser_nest_revision_service import next_revision_label
from tests.api.test_laser_nests_manual import (
    COMPANY_A,
    COMPANY_B,
    _create_manual_nest,
    _next,
    headers_for,
    make_laser_work_center,
    make_parent_work_order,
    make_part,
    make_user,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

PDF_BYTES = b"%PDF-1.4\n% fictitious nest program\n"
TEMPLATES = "/api/v1/work-order-templates"


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    from app.api.endpoints import documents as documents_endpoint

    monkeypatch.setattr(documents_endpoint, "UPLOAD_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def setup(db_session: Session):
    make_laser_work_center(db_session)
    part = make_part(db_session)
    parent = make_parent_work_order(db_session, part)
    admin = make_user(db_session, role=UserRole.ADMIN)
    return {"parent": parent, "admin": admin, "headers": headers_for(admin)}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def upload_pdf(client: TestClient, headers: dict, *, title: str = "Nest program sheet") -> int:
    resp = client.post(
        "/api/v1/documents/upload",
        headers=headers,
        data={"title": title, "document_type": "drawing", "revision": "A"},
        files={"file": ("nest-a.pdf", PDF_BYTES, "application/pdf")},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    return resp.json()["id"]


def new_nest(client: TestClient, setup: dict, *, cnc: str = None, planned: int = 3, with_pdf: bool = True, **extra):
    body = {"cnc_number": cnc or f"PRG-{_next()}", "planned_runs": planned, "material": "A36", "thickness": "10ga"}
    body.update(extra)
    resp = _create_manual_nest(client, setup["headers"], setup["parent"].id, body)
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    nest = resp.json()
    if with_pdf:
        document_id = upload_pdf(client, setup["headers"])
        attached = client.post(
            f"/api/v1/laser-nests/{nest['id']}/attach-document",
            headers=setup["headers"],
            json={"document_id": document_id},
        )
        assert attached.status_code == status.HTTP_200_OK, attached.text
        nest = attached.json()
    return nest


def attach(client: TestClient, headers: dict, nest_id: int, document_id: int) -> None:
    resp = client.post(
        f"/api/v1/laser-nests/{nest_id}/attach-document", headers=headers, json={"document_id": document_id}
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text


def replace(
    client: TestClient,
    headers: dict,
    nest_id: int,
    *,
    reason: str = "program_optimized",
    notes: str = "Tighter part spacing; one sheet fewer.",
    values: dict = None,
    ack: bool = None,
    file_bytes: bytes = PDF_BYTES,
    file_name: str = "nest-b.pdf",
):
    data = {"reason_code": reason, "change_notes": notes}
    if values is not None:
        data["values"] = json.dumps(values)
    if ack is not None:
        data["acknowledge_runs_started"] = "true" if ack else "false"
    return client.post(
        f"/api/v1/laser-nests/{nest_id}/replace",
        headers=headers,
        data=data,
        files={"file": (file_name, file_bytes, "application/pdf")},
    )


def template_replace(client: TestClient, headers: dict, template_id: int, nest_key: int, *, file: bool = True, **data):
    form = {key: (json.dumps(value) if key == "values" else str(value)) for key, value in data.items()}
    files = {"file": ("template-nest.pdf", PDF_BYTES, "application/pdf")} if file else None
    return client.post(f"{TEMPLATES}/{template_id}/nests/{nest_key}/replace", headers=headers, data=form, files=files)


def laser_work_order(db: Session, nest_id: int) -> WorkOrder:
    db.expire_all()
    nest = db.query(LaserNest).filter(LaserNest.id == nest_id).one()
    return db.query(WorkOrder).filter(WorkOrder.id == nest.operation.work_order_id).one()


def nest_row(db: Session, nest_id: int) -> LaserNest:
    db.expire_all()
    return db.query(LaserNest).filter(LaserNest.id == nest_id).one()


def revisions(db: Session) -> list:
    db.expire_all()
    return db.query(LaserNestRevision).order_by(LaserNestRevision.id).all()


def save_template(client: TestClient, headers: dict, work_order_id: int, name: str = None) -> int:
    resp = client.post(
        TEMPLATES, headers=headers, json={"source_work_order_id": work_order_id, "name": name or f"T{_next()}"}
    )
    assert resp.status_code == status.HTTP_201_CREATED, resp.text
    return resp.json()["id"]


def template_nests(client: TestClient, headers: dict, template_id: int) -> dict:
    resp = client.get(f"{TEMPLATES}/{template_id}/nests", headers=headers)
    assert resp.status_code == status.HTTP_200_OK, resp.text
    return resp.json()


def record_a_run(db: Session, nest_id: int) -> None:
    nest = nest_row(db, nest_id)
    operation = nest.operation
    operator = make_user(db, role=UserRole.OPERATOR)
    now = datetime.utcnow()
    db.add(
        TimeEntry(
            user_id=operator.id,
            work_order_id=operation.work_order_id,
            operation_id=operation.id,
            work_center_id=operation.work_center_id,
            entry_type=TimeEntryType.RUN,
            clock_in=now - timedelta(hours=1),
            clock_out=now - timedelta(minutes=5),
            quantity_produced=1.0,
            quantity_scrapped=0.0,
            company_id=operation.company_id,
        )
    )
    operation.status = OperationStatus.IN_PROGRESS
    operation.quantity_complete = 1.0
    nest.completed_runs = 1.0
    db.commit()


def api_token_headers(client: TestClient, db: Session, admin_headers: dict) -> dict:
    bound = make_user(db, role=UserRole.SUPERVISOR)
    issued = client.post(
        "/api/v1/api-tokens/", json={"user_id": bound.id, "label": "nest replace probe"}, headers=admin_headers
    )
    assert issued.status_code == status.HTTP_201_CREATED, issued.text
    return {"Authorization": f"Bearer {issued.json()['token']}", "X-Requested-With": "XMLHttpRequest"}


def failing_required_audit(monkeypatch) -> None:
    def refuse(self, action, resource_type, **kwargs):
        raise AuditWriteError("simulated audit outage")

    monkeypatch.setattr(AuditService, "log_required", refuse)


# --------------------------------------------------------------------------- #
# The label helper
# --------------------------------------------------------------------------- #


class TestNextRevisionLabel:
    @pytest.mark.parametrize(
        "label, expected",
        [
            ("A", "B"),
            ("Y", "Z"),
            ("Z", "AA"),
            ("AZ", "BA"),
            ("ZZ", "AAA"),
            ("b", "c"),
            ("z", "aa"),
            ("1", "2"),
            ("09", "10"),
            ("99", "100"),
            ("X1", "X1-2"),
            ("X1-2", "X1-3"),
            (None, "B"),
            ("", "B"),
            ("  C  ", "D"),
        ],
    )
    def test_next(self, label, expected):
        assert next_revision_label(label) == expected

    def test_letters_out_of_room_raise(self):
        with pytest.raises(ValueError):
            next_revision_label("ZZZZZZZZZZ")

    def test_digits_out_of_room_raise(self):
        with pytest.raises(ValueError):
            next_revision_label("9999999999")

    def test_suffix_truncates_the_base_to_fit(self):
        assert next_revision_label("REV-ALPHA9", max_length=10) == "REV-ALPH-2"
        assert next_revision_label("ABCDEFGH-9", max_length=10) == "ABCDEFG-10"


# --------------------------------------------------------------------------- #
# Work-order nest replace
# --------------------------------------------------------------------------- #


class TestReplaceHappyPath:
    def test_new_pdf_is_the_next_revision_and_the_record_says_what_changed(self, client, db_session, setup):
        nest = new_nest(client, setup, planned=3)
        old_document_id = nest["document_id"]
        old_document = db_session.query(Document).filter(Document.id == old_document_id).one()
        old_snapshot = (
            old_document.revision,
            old_document.status,
            old_document.file_path,
            old_document.previous_revision_id,
        )

        resp = replace(client, setup["headers"], nest["id"], values={"planned_runs": 5, "sheet_size": "144X60"})
        assert resp.status_code == status.HTTP_200_OK, resp.text
        body = resp.json()

        # The nest: revision B, the new PDF, the changed fields (sheet size canonicalized).
        assert body["nest"]["revision"] == "B"
        assert body["nest"]["planned_runs"] == 5
        assert body["nest"]["sheet_size"] == "144 x 60"
        new_document_id = body["nest"]["document_id"]
        assert new_document_id and new_document_id != old_document_id
        assert body["tie_review_needed"] is False

        # The new PDF is the next revision of the old one; the old one is untouched.
        db_session.expire_all()
        new_document = db_session.query(Document).filter(Document.id == new_document_id).one()
        assert new_document.previous_revision_id == old_document_id
        assert new_document.revision == "B"
        assert new_document.revision_notes == "Tighter part spacing; one sheet fewer."
        old_document = db_session.query(Document).filter(Document.id == old_document_id).one()
        assert (
            old_document.revision,
            old_document.status,
            old_document.file_path,
            old_document.previous_revision_id,
        ) == old_snapshot

        # The operation target and the laser work order's derived quantity follow the runs.
        row = nest_row(db_session, nest["id"])
        assert row.revision == "B"
        assert float(row.operation.component_quantity) == 5.0
        assert float(laser_work_order(db_session, nest["id"]).quantity_ordered) == 5.0

        # The change record.
        record = body["revision"]
        assert record["subject_type"] == "work_order_nest"
        assert record["laser_nest_id"] == nest["id"]
        assert record["previous_revision_label"] == "A"
        assert record["revision_label"] == "B"
        assert record["reason_code"] == "program_optimized"
        assert record["changed_fields"]["planned_runs"] == {"old": 3, "new": 5}
        assert record["changed_fields"]["sheet_size"] == {"old": None, "new": "144 x 60"}
        assert "material" not in record["changed_fields"]
        assert record["changed_fields"]["document"]["old"]["id"] == old_document_id
        assert record["changed_fields"]["document"]["new"]["id"] == new_document_id
        assert record["old_document_id"] == old_document_id
        assert record["new_document_id"] == new_document_id
        assert record["runs_started_acknowledged"] is False
        assert record["planned_runs_at_replacement"] == 3
        assert record["created_by_name"]
        assert record["created_at"].endswith("Z")

        # The required audit rows: the nest UPDATE and the document CREATE.
        audit_rows = (
            db_session.query(AuditLog)
            .filter(
                AuditLog.resource_type == "laser_nest", AuditLog.resource_id == nest["id"], AuditLog.action == "UPDATE"
            )
            .all()
        )
        replace_rows = [r for r in audit_rows if (r.extra_data or {}).get("source") == "laser_nest_replace"]
        assert len(replace_rows) == 1
        assert replace_rows[0].extra_data["reason_code"] == "program_optimized"
        assert replace_rows[0].extra_data["laser_nest_revision_id"] == record["id"]
        assert (
            db_session.query(AuditLog)
            .filter(
                AuditLog.resource_type == "document",
                AuditLog.resource_id == new_document_id,
                AuditLog.action == "CREATE",
            )
            .count()
            == 1
        )

        # The history read.
        history = client.get(f"/api/v1/laser-nests/{nest['id']}/revisions", headers=setup["headers"])
        assert history.status_code == status.HTTP_200_OK, history.text
        assert [row["revision_label"] for row in history.json()["revisions"]] == ["B"]

    def test_a_second_replace_goes_to_c_newest_first(self, client, db_session, setup):
        nest = new_nest(client, setup)
        assert replace(client, setup["headers"], nest["id"]).status_code == status.HTTP_200_OK
        second = replace(client, setup["headers"], nest["id"], reason="error_correction", notes="Wrong lead-in.")
        assert second.status_code == status.HTTP_200_OK, second.text
        assert second.json()["nest"]["revision"] == "C"
        history = client.get(f"/api/v1/laser-nests/{nest['id']}/revisions", headers=setup["headers"]).json()
        assert [row["revision_label"] for row in history["revisions"]] == ["C", "B"]

    def test_the_generated_description_and_default_name_follow_the_nest(self, client, db_session, setup):
        nest = new_nest(client, setup, cnc="PRG-OLD", nest_name="PRG-OLD")
        before = nest_row(db_session, nest["id"]).operation
        assert before.name == "Laser Cut - PRG-OLD"
        assert before.description.startswith("CNC#: PRG-OLD | Planned runs: 3")
        resp = replace(
            client,
            setup["headers"],
            nest["id"],
            values={"cnc_number": "PRG-NEW", "nest_name": "PRG-NEW", "planned_runs": 4},
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        operation = nest_row(db_session, nest["id"]).operation
        assert operation.name == "Laser Cut - PRG-NEW"
        assert operation.description.startswith("CNC#: PRG-NEW | Planned runs: 4")

    def test_a_hand_edited_description_is_left_alone(self, client, db_session, setup):
        nest = new_nest(client, setup)
        operation = nest_row(db_session, nest["id"]).operation
        operation.description = "Deburr the long edge by hand."
        db_session.commit()
        assert replace(client, setup["headers"], nest["id"], values={"planned_runs": 7}).status_code == 200
        assert nest_row(db_session, nest["id"]).operation.description == "Deburr the long edge by hand."


class TestTheChainHead:
    def test_a_shared_pdf_replaced_twice_chains_onto_the_newest_revision(self, client, db_session, setup):
        first = new_nest(client, setup)
        second = new_nest(client, setup, with_pdf=False)
        shared = first["document_id"]
        attach(client, setup["headers"], second["id"], shared)

        one = replace(client, setup["headers"], first["id"])
        assert one.status_code == status.HTTP_200_OK, one.text
        rev_b = one.json()["nest"]["document_id"]

        two = replace(client, setup["headers"], second["id"], notes="Second job's copy of the same program.")
        assert two.status_code == status.HTTP_200_OK, two.text
        rev_c = two.json()["nest"]["document_id"]

        db_session.expire_all()
        document_c = db_session.query(Document).filter(Document.id == rev_c).one()
        assert document_c.previous_revision_id == rev_b
        assert document_c.revision == "C"
        # The second nest's own label is still its own: A -> B.
        assert two.json()["nest"]["revision"] == "B"
        # The record names what the nest itself pointed at.
        assert two.json()["revision"]["old_document_id"] == shared


class TestNoPdf:
    def test_a_nest_without_a_pdf_gets_a_rev_a_drawing_on_the_laser_work_order(self, client, db_session, setup):
        nest = new_nest(client, setup, cnc="PRG-NOPDF", with_pdf=False)
        resp = replace(client, setup["headers"], nest["id"])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        document_id = resp.json()["nest"]["document_id"]
        db_session.expire_all()
        document = db_session.query(Document).filter(Document.id == document_id).one()
        assert document.revision == "A"
        assert document.previous_revision_id is None
        assert document.work_order_id == laser_work_order(db_session, nest["id"]).id
        assert document.title == "PRG-NOPDF"
        record = resp.json()["revision"]
        assert record["old_document_id"] is None
        assert record["changed_fields"]["document"]["old"] is None
        assert record["revision_label"] == "B"


class TestPartlyCut:
    def test_runs_recorded_need_the_acknowledgment(self, client, db_session, setup, upload_dir):
        nest = new_nest(client, setup, planned=4)
        record_a_run(db_session, nest["id"])
        files_before = set(os.listdir(upload_dir))
        documents_before = db_session.query(Document).count()

        refused = replace(client, setup["headers"], nest["id"])
        assert refused.status_code == status.HTTP_409_CONFLICT, refused.text
        assert "1 of 4 runs recorded" in refused.json()["detail"]
        assert "acknowledge_runs_started" in refused.json()["detail"]
        assert nest_row(db_session, nest["id"]).revision == "A"
        assert revisions(db_session) == []
        assert db_session.query(Document).count() == documents_before
        assert set(os.listdir(upload_dir)) == files_before

        accepted = replace(client, setup["headers"], nest["id"], ack=True)
        assert accepted.status_code == status.HTTP_200_OK, accepted.text
        record = accepted.json()["revision"]
        assert record["runs_started_acknowledged"] is True
        assert record["runs_completed_at_replacement"] == 1.0
        assert record["planned_runs_at_replacement"] == 4
        assert record["operation_status_at_replacement"] == "in_progress"

    def test_labor_alone_counts_as_started(self, client, db_session, setup):
        nest = new_nest(client, setup)
        operation = nest_row(db_session, nest["id"]).operation
        operator = make_user(db_session, role=UserRole.OPERATOR)
        db_session.add(
            TimeEntry(
                user_id=operator.id,
                work_order_id=operation.work_order_id,
                operation_id=operation.id,
                work_center_id=operation.work_center_id,
                entry_type=TimeEntryType.RUN,
                clock_in=datetime.utcnow() - timedelta(minutes=30),
                clock_out=None,
                quantity_produced=0.0,
                quantity_scrapped=0.0,
                company_id=operation.company_id,
            )
        )
        db_session.commit()
        assert replace(client, setup["headers"], nest["id"]).status_code == status.HTTP_409_CONFLICT
        assert replace(client, setup["headers"], nest["id"], ack=True).status_code == status.HTTP_200_OK

    def test_complete_nest_is_refused(self, client, db_session, setup):
        nest = new_nest(client, setup, planned=2)
        row = nest_row(db_session, nest["id"])
        row.operation.status = OperationStatus.COMPLETE
        row.operation.quantity_complete = 2.0
        db_session.commit()
        resp = replace(client, setup["headers"], nest["id"], ack=True)
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        assert "complete" in resp.json()["detail"]
        assert revisions(db_session) == []

    @pytest.mark.parametrize("terminal", [WorkOrderStatus.COMPLETE, WorkOrderStatus.CANCELLED])
    def test_a_nest_on_a_finished_laser_work_order_is_refused(self, client, db_session, setup, terminal):
        nest = new_nest(client, setup)
        work_order = laser_work_order(db_session, nest["id"])
        work_order.status = terminal
        db_session.commit()
        resp = replace(client, setup["headers"], nest["id"], ack=True)
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        assert revisions(db_session) == []


class TestRefusals:
    def test_every_api_token_is_refused(self, client, db_session, setup):
        nest = new_nest(client, setup)
        token = api_token_headers(client, db_session, setup["headers"])
        resp = replace(client, token, nest["id"])
        assert resp.status_code == status.HTTP_403_FORBIDDEN, resp.text
        assert "API token" in resp.json()["detail"]
        assert revisions(db_session) == []
        # The reads stay open to it.
        assert client.get(f"/api/v1/laser-nests/{nest['id']}/revisions", headers=token).status_code == 200

    @pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.QUALITY, UserRole.VIEWER])
    def test_roles_outside_the_nest_writers_are_refused(self, client, db_session, setup, role):
        nest = new_nest(client, setup)
        resp = replace(client, headers_for(make_user(db_session, role=role)), nest["id"])
        assert resp.status_code == status.HTTP_403_FORBIDDEN

    def test_supervisor_may_replace(self, client, db_session, setup):
        nest = new_nest(client, setup)
        resp = replace(client, headers_for(make_user(db_session, role=UserRole.SUPERVISOR)), nest["id"])
        assert resp.status_code == status.HTTP_200_OK, resp.text

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"reason": "because"},
            {"notes": "   "},
            {"notes": "x" * 2001},
            {"values": {"planned_runs": 0}},
            {"values": {"planned_runs": 10000}},
            {"values": {"planned_runs": None}},
            {"values": {"nest_name": ""}},
            {"values": {"unknown_field": 1}},
        ],
    )
    def test_bad_input_is_422_and_writes_nothing(self, client, db_session, setup, kwargs):
        nest = new_nest(client, setup)
        resp = replace(client, setup["headers"], nest["id"], **kwargs)
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, resp.text
        assert revisions(db_session) == []

    def test_values_that_are_not_json_is_422(self, client, db_session, setup):
        nest = new_nest(client, setup)
        resp = client.post(
            f"/api/v1/laser-nests/{nest['id']}/replace",
            headers=setup["headers"],
            data={"reason_code": "other", "change_notes": "n", "values": "{not json"},
            files={"file": ("n.pdf", PDF_BYTES, "application/pdf")},
        )
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    def test_not_a_pdf_and_empty_pdf_are_400(self, client, db_session, setup):
        nest = new_nest(client, setup)
        not_pdf = client.post(
            f"/api/v1/laser-nests/{nest['id']}/replace",
            headers=setup["headers"],
            data={"reason_code": "other", "change_notes": "n"},
            files={"file": ("nest.dxf", b"0\nSECTION\n", "application/dxf")},
        )
        assert not_pdf.status_code == status.HTTP_400_BAD_REQUEST
        assert replace(client, setup["headers"], nest["id"], file_bytes=b"").status_code == 400
        assert revisions(db_session) == []

    def test_a_removed_nest_is_404(self, client, db_session, setup):
        nest = new_nest(client, setup)
        assert client.delete(f"/api/v1/laser-nests/{nest['id']}", headers=setup["headers"]).status_code == 200
        assert replace(client, setup["headers"], nest["id"]).status_code == status.HTTP_404_NOT_FOUND

    def test_a_pdf_above_the_callers_access_level_is_refused(self, client, db_session, setup):
        nest = new_nest(client, setup)
        document = db_session.query(Document).filter(Document.id == nest["document_id"]).one()
        document.access_level = "export_controlled"
        db_session.commit()
        resp = replace(client, setup["headers"], nest["id"])
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        assert "access level" in resp.json()["detail"]
        assert revisions(db_session) == []


class TestPlannedRuns:
    def test_raising_runs_on_a_started_nest_with_ack_re_derives_the_order(self, client, db_session, setup):
        nest = new_nest(client, setup, planned=2)
        record_a_run(db_session, nest["id"])
        resp = replace(client, setup["headers"], nest["id"], ack=True, values={"planned_runs": 6})
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert float(nest_row(db_session, nest["id"]).operation.component_quantity) == 6.0
        assert float(laser_work_order(db_session, nest["id"]).quantity_ordered) == 6.0

    def test_the_shared_gate_is_the_one_patch_uses(self, client, db_session, setup, monkeypatch):
        """The replace verb calls ``assert_planned_runs_change_allowed`` -- the same function PATCH uses."""
        import app.services.laser_nest_revision_service as service

        calls = []
        original = service.assert_planned_runs_change_allowed

        def spy(db, nest, new_planned_runs, **kwargs):
            calls.append(new_planned_runs)
            return original(db, nest, new_planned_runs, **kwargs)

        monkeypatch.setattr(service, "assert_planned_runs_change_allowed", spy)
        nest = new_nest(client, setup, planned=2)
        assert replace(client, setup["headers"], nest["id"], values={"planned_runs": 4}).status_code == 200
        assert calls == [4]
        assert replace(client, setup["headers"], nest["id"], values={"material": "304 SS"}).status_code == 200
        assert calls == [4]


class TestTieReview:
    def test_a_changed_sheet_with_a_live_tie_flags_review_and_leaves_the_tie(self, client, db_session, setup):
        nest = new_nest(client, setup)
        operation = nest_row(db_session, nest["id"]).operation
        sheet = make_part(db_session)
        tie = WorkOrderMaterialAllocation(
            company_id=COMPANY_A,
            work_order_id=operation.work_order_id,
            work_order_operation_id=operation.id,
            part_id=sheet.id,
            source=AllocationSource.NEST,
            status=AllocationStatus.OPEN,
            qty_per_run=1.0,
            qty_planned=3.0,
            unit_of_measure="each",
        )
        db_session.add(tie)
        db_session.commit()
        tie_id = tie.id

        resp = replace(client, setup["headers"], nest["id"], reason="material_change", values={"material": "304 SS"})
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert resp.json()["tie_review_needed"] is True
        assert resp.json()["warnings"]
        db_session.expire_all()
        kept = db_session.query(WorkOrderMaterialAllocation).filter(WorkOrderMaterialAllocation.id == tie_id).one()
        assert kept.part_id == sheet.id and kept.status == AllocationStatus.OPEN

    def test_no_tie_no_flag(self, client, db_session, setup):
        nest = new_nest(client, setup)
        resp = replace(client, setup["headers"], nest["id"], values={"material": "304 SS"})
        assert resp.json()["tie_review_needed"] is False
        assert resp.json()["warnings"] == []


class TestTenantIsolation:
    def test_another_company_cannot_replace_or_read(self, client, db_session, setup):
        nest = new_nest(client, setup)
        assert replace(client, setup["headers"], nest["id"]).status_code == 200
        other = headers_for(make_user(db_session, role=UserRole.ADMIN, company_id=COMPANY_B))
        assert replace(client, other, nest["id"]).status_code == status.HTTP_404_NOT_FOUND
        assert client.get(f"/api/v1/laser-nests/{nest['id']}/revisions", headers=other).status_code == 404
        log = client.get("/api/v1/laser-nests/revisions", headers=other)
        assert log.status_code == status.HTTP_200_OK
        assert log.json()["total"] == 0
        assert len(revisions(db_session)) == 1


class TestRequiredAudit:
    def test_an_audit_outage_saves_nothing_and_removes_the_upload(
        self, client, db_session, setup, monkeypatch, upload_dir
    ):
        nest = new_nest(client, setup)
        files_before = set(os.listdir(upload_dir))
        documents_before = db_session.query(Document).count()
        failing_required_audit(monkeypatch)
        resp = replace(client, setup["headers"], nest["id"], values={"planned_runs": 9})
        assert resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, resp.text
        assert "nothing was changed" in resp.json()["detail"]
        row = nest_row(db_session, nest["id"])
        assert row.revision == "A" and row.planned_runs == 3 and row.document_id == nest["document_id"]
        assert revisions(db_session) == []
        assert db_session.query(Document).count() == documents_before
        assert set(os.listdir(upload_dir)) == files_before


class TestCompanyLog:
    def test_filters_and_roles(self, client, db_session, setup):
        first = new_nest(client, setup, cnc="LOG-ALPHA")
        second = new_nest(client, setup, cnc="LOG-BRAVO")
        assert replace(client, setup["headers"], first["id"]).status_code == 200
        assert replace(client, setup["headers"], second["id"]).status_code == 200

        everything = client.get("/api/v1/laser-nests/revisions", headers=setup["headers"]).json()
        assert everything["total"] == 2
        assert [row["nest_label"] for row in everything["revisions"]] == ["LOG-BRAVO", "LOG-ALPHA"]
        bravo = client.get("/api/v1/laser-nests/revisions", headers=setup["headers"], params={"cnc_number": "bravo"})
        assert [row["nest_label"] for row in bravo.json()["revisions"]] == ["LOG-BRAVO"]
        work_order_id = laser_work_order(db_session, first["id"]).id
        by_wo = client.get(
            "/api/v1/laser-nests/revisions", headers=setup["headers"], params={"work_order_id": work_order_id}
        )
        assert by_wo.json()["total"] == 2
        page = client.get("/api/v1/laser-nests/revisions", headers=setup["headers"], params={"limit": 1, "offset": 1})
        assert page.json()["total"] == 2 and len(page.json()["revisions"]) == 1

        quality = headers_for(make_user(db_session, role=UserRole.QUALITY))
        assert client.get("/api/v1/laser-nests/revisions", headers=quality).status_code == 200
        operator = headers_for(make_user(db_session, role=UserRole.OPERATOR))
        assert client.get("/api/v1/laser-nests/revisions", headers=operator).status_code == 403
        # One nest's own history stays open to the floor.
        assert client.get(f"/api/v1/laser-nests/{first['id']}/revisions", headers=operator).status_code == 200

    def test_a_pdf_the_reader_cannot_open_reads_as_null(self, client, db_session, setup):
        nest = new_nest(client, setup)
        resp = replace(client, setup["headers"], nest["id"])
        new_document_id = resp.json()["nest"]["document_id"]
        db_session.query(Document).filter(Document.id.in_([nest["document_id"], new_document_id])).update(
            {"access_level": "restricted"}, synchronize_session=False
        )
        db_session.commit()
        operator = headers_for(make_user(db_session, role=UserRole.OPERATOR))
        row = client.get(f"/api/v1/laser-nests/{nest['id']}/revisions", headers=operator).json()["revisions"][0]
        assert row["old_document_id"] is None and row["old_document_file_name"] is None
        assert row["new_document_id"] is None and row["new_document_file_name"] is None
        assert row["changed_fields"]["document"]["old"]["id"] is None
        assert row["changed_fields"]["document"]["new"]["file_name"] is None
        # The label of the PDF revision is not withheld; the admin still sees the ids.
        admin_row = client.get(f"/api/v1/laser-nests/{nest['id']}/revisions", headers=setup["headers"]).json()
        assert admin_row["revisions"][0]["new_document_id"] == new_document_id


class TestImmutability:
    def test_an_orm_update_or_delete_of_a_revision_is_refused(self, client, db_session, setup):
        nest = new_nest(client, setup)
        assert replace(client, setup["headers"], nest["id"]).status_code == 200
        row = revisions(db_session)[0]
        row.change_notes = "rewritten"
        with pytest.raises(ValueError, match=IMMUTABLE_MESSAGE):
            db_session.flush()
        db_session.rollback()
        row = revisions(db_session)[0]
        db_session.delete(row)
        with pytest.raises(ValueError, match=IMMUTABLE_MESSAGE):
            db_session.flush()
        db_session.rollback()


class TestDocumentDeleteGuard:
    def test_a_pdf_named_by_a_change_record_cannot_be_deleted(self, client, db_session, setup):
        """A Rev A drawing a no-PDF replace created, then detached from the nest: nothing but the
        change record names it, and the record keeps it."""
        nest = new_nest(client, setup, with_pdf=False)
        new_document_id = replace(client, setup["headers"], nest["id"]).json()["nest"]["document_id"]
        detached = client.delete(f"/api/v1/laser-nests/{nest['id']}/document", headers=setup["headers"])
        assert detached.status_code == status.HTTP_200_OK, detached.text
        resp = client.delete(f"/api/v1/documents/{new_document_id}", headers=setup["headers"])
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        assert "change record" in resp.json()["detail"]
        db_session.expire_all()
        assert db_session.query(Document).filter(Document.id == new_document_id).count() == 1

    def test_the_old_pdf_stays_too(self, client, db_session, setup):
        nest = new_nest(client, setup)
        old_document_id = nest["document_id"]
        assert replace(client, setup["headers"], nest["id"]).status_code == 200
        resp = client.delete(f"/api/v1/documents/{old_document_id}", headers=setup["headers"])
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        db_session.expire_all()
        assert db_session.query(Document).filter(Document.id == old_document_id).count() == 1


class TestRevisionIsSerialized:
    def test_work_order_floor_and_dispatch_payloads_carry_the_revision(self, client, db_session, setup):
        nest = new_nest(client, setup)
        assert replace(client, setup["headers"], nest["id"]).status_code == 200
        work_order = laser_work_order(db_session, nest["id"])
        wo = client.get(f"/api/v1/work-orders/{work_order.id}", headers=setup["headers"])
        assert wo.status_code == 200, wo.text
        nests = [op["laser_nest"] for op in wo.json()["operations"] if op.get("laser_nest")]
        assert [n["revision"] for n in nests if n["id"] == nest["id"]] == ["B"]

        operation_id = nest_row(db_session, nest["id"]).work_order_operation_id
        detail = client.get(f"/api/v1/shop-floor/operations/{operation_id}", headers=setup["headers"])
        assert detail.status_code == 200, detail.text
        assert detail.json()["operation"]["laser_nest"]["revision"] == "B"
        documents = client.get(f"/api/v1/shop-floor/operations/{operation_id}/documents", headers=setup["headers"])
        assert documents.status_code == 200, documents.text
        assert documents.json()["nest"]["revision"] == "B"

    def test_dispatch_nest_info_carries_the_revision(self, client, db_session, setup):
        from app.services.dispatch_service import dispatch_nest_info

        nest = new_nest(client, setup)
        assert replace(client, setup["headers"], nest["id"]).status_code == 200
        operation = (
            db_session.query(WorkOrderOperation)
            .filter(WorkOrderOperation.id == nest_row(db_session, nest["id"]).work_order_operation_id)
            .one()
        )
        assert dispatch_nest_info(operation).revision == "B"


class TestDuplicateCarriesTheRevision:
    def test_a_duplicate_keeps_revision_and_pdf(self, client, db_session, setup):
        nest = new_nest(client, setup)
        replaced = replace(client, setup["headers"], nest["id"]).json()
        source = laser_work_order(db_session, nest["id"])
        resp = client.post(
            f"/api/v1/work-orders/{source.id}/duplicate", headers=setup["headers"], json={"quantity_ordered": 3}
        )
        assert resp.status_code == status.HTTP_201_CREATED, resp.text
        db_session.expire_all()
        copy_id = resp.json()["work_order"]["id"]
        copied = (
            db_session.query(LaserNest)
            .join(WorkOrderOperation, WorkOrderOperation.id == LaserNest.work_order_operation_id)
            .filter(WorkOrderOperation.work_order_id == copy_id)
            .all()
        )
        assert [(n.revision, n.document_id) for n in copied] == [("B", replaced["nest"]["document_id"])]


# --------------------------------------------------------------------------- #
# Template nests
# --------------------------------------------------------------------------- #


class TestTemplateNests:
    def test_read_then_replace_with_a_file(self, client, db_session, setup):
        nest = new_nest(client, setup, cnc="TPL-ONE", planned=2)
        source = laser_work_order(db_session, nest["id"])
        template_id = save_template(client, setup["headers"], source.id)

        listing = template_nests(client, setup["headers"], template_id)
        assert listing["plan_stored"] is True
        [entry] = listing["nests"]
        assert entry["revision"] == "A" and entry["document_id"] == nest["document_id"] and entry["revisions"] == []
        nest_key = entry["nest_key"]

        resp = template_replace(
            client,
            setup["headers"],
            template_id,
            nest_key,
            reason_code="customer_revision",
            change_notes="Customer moved two holes.",
            values={"planned_runs": 4},
            expected_plan_captured_at=listing["plan_captured_at"],
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        body = resp.json()
        assert body["nest"]["revision"] == "B"
        assert body["nest"]["planned_runs"] == 4
        new_document_id = body["nest"]["document_id"]
        assert new_document_id != nest["document_id"]
        assert body["plan_captured_at"] != listing["plan_captured_at"]
        assert body["revision"]["subject_type"] == "template_nest"
        assert body["revision"]["template_id"] == template_id
        assert body["revision"]["template_nest_key"] == nest_key
        assert body["revision"]["laser_nest_id"] is None
        assert [r["revision_label"] for r in body["nest"]["revisions"]] == ["B"]

        db_session.expire_all()
        new_document = db_session.query(Document).filter(Document.id == new_document_id).one()
        assert new_document.previous_revision_id == nest["document_id"]
        assert new_document.work_order_id is None or new_document.work_order_id == source.id
        # The work order the template came from is untouched.
        assert nest_row(db_session, nest["id"]).revision == "A"
        assert (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "work_order_template", AuditLog.resource_id == template_id)
            .filter(AuditLog.action == "UPDATE")
            .count()
            >= 1
        )

        # A use builds the replaced nest: revision B, the new PDF, 4 runs.
        used = client.post(f"{TEMPLATES}/{template_id}/use", headers=setup["headers"], json={})
        assert used.status_code == status.HTTP_201_CREATED, used.text
        db_session.expire_all()
        built = (
            db_session.query(LaserNest)
            .join(WorkOrderOperation, WorkOrderOperation.id == LaserNest.work_order_operation_id)
            .filter(WorkOrderOperation.work_order_id == used.json()["work_order"]["id"])
            .one()
        )
        assert (built.revision, built.document_id, built.planned_runs) == ("B", new_document_id, 4)
        assert float(built.operation.component_quantity) == 4.0

    def test_apply_a_work_order_replacement(self, client, db_session, setup):
        nest = new_nest(client, setup, cnc="TPL-PUSH", planned=2)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)

        wo_replace = replace(
            client, setup["headers"], nest["id"], reason="program_optimized", values={"planned_runs": 3}
        )
        assert wo_replace.status_code == status.HTTP_200_OK, wo_replace.text
        matches = wo_replace.json()["matching_templates"]
        assert [m["template_id"] for m in matches] == [template_id]
        revision_id = wo_replace.json()["revision"]["id"]
        documents_before = db_session.query(Document).count()

        applied = template_replace(
            client, setup["headers"], template_id, matches[0]["nest_key"], file=False, apply_revision_id=revision_id
        )
        assert applied.status_code == status.HTTP_200_OK, applied.text
        body = applied.json()
        assert body["nest"]["document_id"] == wo_replace.json()["nest"]["document_id"]
        assert body["nest"]["planned_runs"] == 3
        assert body["nest"]["revision"] == "B"
        assert body["revision"]["applied_from_revision_id"] == revision_id
        assert body["revision"]["reason_code"] == "program_optimized"
        assert body["revision"]["change_notes"] == "Tighter part spacing; one sheet fewer."
        db_session.expire_all()
        assert db_session.query(Document).count() == documents_before

    def test_apply_needs_exactly_one_source_and_a_real_revision(self, client, db_session, setup):
        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        neither = template_replace(
            client, setup["headers"], template_id, nest_key, file=False, reason_code="other", change_notes="n"
        )
        assert neither.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
        missing = template_replace(
            client, setup["headers"], template_id, nest_key, file=False, apply_revision_id=999999
        )
        assert missing.status_code == status.HTTP_404_NOT_FOUND
        wrong_key = template_replace(
            client, setup["headers"], template_id, 999999, reason_code="other", change_notes="n"
        )
        assert wrong_key.status_code == status.HTTP_404_NOT_FOUND
        assert revisions(db_session) == []

    def test_refresh_and_replace_detect_each_other(self, client, db_session, setup):
        nest = new_nest(client, setup)
        source = laser_work_order(db_session, nest["id"])
        template_id = save_template(client, setup["headers"], source.id)
        listing = template_nests(client, setup["headers"], template_id)
        stale = listing["plan_captured_at"]
        nest_key = listing["nests"][0]["nest_key"]

        first = template_replace(
            client,
            setup["headers"],
            template_id,
            nest_key,
            reason_code="other",
            change_notes="n",
            expected_plan_captured_at=stale,
        )
        assert first.status_code == status.HTTP_200_OK, first.text

        again = template_replace(
            client,
            setup["headers"],
            template_id,
            nest_key,
            reason_code="other",
            change_notes="n",
            expected_plan_captured_at=stale,
        )
        assert again.status_code == status.HTTP_409_CONFLICT, again.text
        refresh = client.post(
            f"{TEMPLATES}/{template_id}/refresh", headers=setup["headers"], json={"expected_plan_captured_at": stale}
        )
        assert refresh.status_code == status.HTTP_409_CONFLICT, refresh.text

        # A refresh moves the stamp too, so a replace holding the pre-refresh value is refused.
        current = first.json()["plan_captured_at"]
        refreshed = client.post(
            f"{TEMPLATES}/{template_id}/refresh", headers=setup["headers"], json={"expected_plan_captured_at": current}
        )
        assert refreshed.status_code == status.HTTP_200_OK, refreshed.text
        after_refresh = template_replace(
            client,
            setup["headers"],
            template_id,
            nest_key,
            reason_code="other",
            change_notes="n",
            expected_plan_captured_at=current,
        )
        assert after_refresh.status_code == status.HTTP_409_CONFLICT

    def test_template_replace_refuses_tokens_and_rolls_back_on_audit_outage(
        self, client, db_session, setup, monkeypatch
    ):
        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        token = api_token_headers(client, db_session, setup["headers"])
        assert (
            template_replace(client, token, template_id, nest_key, reason_code="other", change_notes="n").status_code
            == status.HTTP_403_FORBIDDEN
        )
        snapshot_before = (
            db_session.query(WorkOrderTemplate).filter(WorkOrderTemplate.id == template_id).one().plan_snapshot
        )
        failing_required_audit(monkeypatch)
        outage = template_replace(
            client, setup["headers"], template_id, nest_key, reason_code="other", change_notes="n"
        )
        assert outage.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, outage.text
        db_session.expire_all()
        assert (
            db_session.query(WorkOrderTemplate).filter(WorkOrderTemplate.id == template_id).one().plan_snapshot
            == snapshot_before
        )
        assert revisions(db_session) == []

    def test_template_verbs_are_tenant_scoped(self, client, db_session, setup):
        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        other = headers_for(make_user(db_session, role=UserRole.ADMIN, company_id=COMPANY_B))
        assert client.get(f"{TEMPLATES}/{template_id}/nests", headers=other).status_code == 404
        assert (
            template_replace(client, other, template_id, nest_key, reason_code="other", change_notes="n").status_code
            == 404
        )
        # Company B cannot apply company A's work-order replacement to its OWN template either.
        wo_revision = replace(client, setup["headers"], nest["id"]).json()["revision"]["id"]
        make_laser_work_center(db_session, company_id=COMPANY_B)
        b_parent = make_parent_work_order(db_session, make_part(db_session, company_id=COMPANY_B), company_id=COMPANY_B)
        b_setup = {"parent": b_parent, "headers": other}
        b_nest = new_nest(client, b_setup)
        b_template = save_template(client, other, laser_work_order(db_session, b_nest["id"]).id)
        b_key = template_nests(client, other, b_template)["nests"][0]["nest_key"]
        refused = template_replace(client, other, b_template, b_key, file=False, apply_revision_id=wo_revision)
        assert refused.status_code == status.HTTP_404_NOT_FOUND, refused.text
        assert refused.json()["detail"] == "Laser nest revision not found"
        # And company B's log shows none of company A's records.
        assert client.get("/api/v1/laser-nests/revisions", headers=other).json()["total"] == 0


# --------------------------------------------------------------------------- #
# Compliance review fixes
# --------------------------------------------------------------------------- #


def upload_linked_pdf(client: TestClient, headers: dict, **links) -> int:
    """A document linked to a part / vendor / of another type: a controlled document, not a nest drawing."""
    data = {"title": "Controlled document", "document_type": "drawing", "revision": "A"}
    data.update({key: str(value) for key, value in links.items()})
    resp = client.post(
        "/api/v1/documents/upload",
        headers=headers,
        data=data,
        files={"file": ("controlled.pdf", PDF_BYTES, "application/pdf")},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    return resp.json()["id"]


def successors(db: Session, document_id: int) -> list:
    db.expire_all()
    return db.query(Document).filter(Document.previous_revision_id == document_id).all()


def document_row(db: Session, document_id: int) -> Document:
    db.expire_all()
    return db.query(Document).filter(Document.id == document_id).one()


def replace_audit(db: Session, resource_type: str, resource_id: int) -> AuditLog:
    db.expire_all()
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == resource_type, AuditLog.resource_id == resource_id)
        .filter(AuditLog.action == "UPDATE")
        .order_by(AuditLog.id.desc())
        .first()
    )


def make_controlled_customer(db: Session, work_order: WorkOrder) -> None:
    from app.models.customer import Customer
    from app.models.governance import CustomerContract

    n = _next()
    name = f"Synthetic Defense Co {n}"
    customer = Customer(name=name, code=f"SDC{n}", company_id=work_order.company_id)
    db.add(customer)
    db.flush()
    db.add(
        CustomerContract(
            company_id=work_order.company_id,
            customer_id=customer.id,
            contract_name="Program",
            itar_controlled=True,
            default_data_classification="itar_export_controlled",
            active=True,
            expiration_date=datetime.utcnow() + timedelta(days=30),
        )
    )
    work_order.customer_name = name
    db.commit()


def set_plan_nest_document(db: Session, template_id: int, nest_key: int, document_id: int) -> None:
    """Point a stored plan's nest at ``document_id`` -- a plan is JSON with no FK, so it can name anything."""
    db.expire_all()
    template = db.query(WorkOrderTemplate).filter(WorkOrderTemplate.id == template_id).one()
    plan = json.loads(json.dumps(template.plan_snapshot))
    for plan_nest in plan["laser_nests"]:
        if plan_nest["source_nest_id"] == nest_key:
            plan_nest["document_id"] = document_id
    template.plan_snapshot = plan
    db.commit()


class TestControlledDocumentIsNeverRevised:
    def test_a_part_drawing_on_a_nest_is_left_alone_and_a_standalone_drawing_is_published(
        self, client, db_session, setup
    ):
        nest = new_nest(client, setup, with_pdf=False)
        part_drawing = upload_linked_pdf(client, setup["headers"], part_id=setup["parent"].part_id)
        attach(client, setup["headers"], nest["id"], part_drawing)
        supervisor = headers_for(make_user(db_session, role=UserRole.SUPERVISOR))

        resp = replace(client, supervisor, nest["id"])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        new_document_id = resp.json()["nest"]["document_id"]
        assert new_document_id != part_drawing

        # The part drawing's history is untouched: no successor, still its own revision.
        assert successors(db_session, part_drawing) == []
        kept = document_row(db_session, part_drawing)
        assert kept.revision == "A" and kept.part_id == setup["parent"].part_id

        fresh = document_row(db_session, new_document_id)
        assert fresh.previous_revision_id is None
        assert fresh.revision == "A"
        assert fresh.part_id is None and fresh.vendor_id is None
        assert fresh.work_order_id == laser_work_order(db_session, nest["id"]).id
        assert nest_row(db_session, nest["id"]).document_id == new_document_id

        [record] = revisions(db_session)
        assert record.old_document_id == part_drawing
        assert record.new_document_id == new_document_id
        assert record.changed_fields["document"]["old"]["id"] == part_drawing
        audit_row = replace_audit(db_session, "laser_nest", nest["id"])
        assert audit_row.extra_data["new_document_chained"] is False
        assert audit_row.extra_data["old_document_id"] == part_drawing

    def test_another_document_type_is_not_revised_either(self, client, db_session, setup):
        nest = new_nest(client, setup, with_pdf=False)
        procedure = upload_linked_pdf(client, setup["headers"], document_type="procedure")
        attach(client, setup["headers"], nest["id"], procedure)
        resp = replace(client, setup["headers"], nest["id"])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert successors(db_session, procedure) == []
        fresh = document_row(db_session, resp.json()["nest"]["document_id"])
        assert fresh.previous_revision_id is None and fresh.revision == "A"

    def test_a_pure_nest_drawing_still_chains(self, client, db_session, setup):
        nest = new_nest(client, setup)
        resp = replace(client, setup["headers"], nest["id"])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert document_row(db_session, resp.json()["nest"]["document_id"]).previous_revision_id == nest["document_id"]
        assert replace_audit(db_session, "laser_nest", nest["id"]).extra_data["new_document_chained"] is True

    def test_the_template_path_publishes_a_standalone_drawing_for_a_part_drawing(self, client, db_session, setup):
        nest = new_nest(client, setup, with_pdf=False)
        part_drawing = upload_linked_pdf(client, setup["headers"], part_id=setup["parent"].part_id)
        attach(client, setup["headers"], nest["id"], part_drawing)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]

        resp = template_replace(client, setup["headers"], template_id, nest_key, reason_code="other", change_notes="n")
        assert resp.status_code == status.HTTP_200_OK, resp.text
        new_document_id = resp.json()["nest"]["document_id"]
        assert successors(db_session, part_drawing) == []
        fresh = document_row(db_session, new_document_id)
        assert fresh.previous_revision_id is None and fresh.revision == "A"
        assert fresh.work_order_id is None and fresh.part_id is None
        [record] = revisions(db_session)
        assert record.old_document_id == part_drawing
        assert replace_audit(db_session, "work_order_template", template_id).extra_data["new_document_chained"] is False


class TestExportControlledJob:
    def test_a_controlled_parent_lifts_the_new_pdf_and_its_history(self, client, db_session, setup):
        setup["admin"].export_authorized = True
        db_session.commit()
        nest = new_nest(client, setup)
        make_controlled_customer(db_session, setup["parent"])

        resp = replace(client, setup["headers"], nest["id"])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        new_document = document_row(db_session, resp.json()["nest"]["document_id"])
        assert new_document.access_level == "export_controlled"
        assert new_document.previous_revision_id == nest["document_id"]
        # The chain is lifted under the publication's lock and audit rows.
        assert document_row(db_session, nest["document_id"]).access_level == "export_controlled"

    def test_a_standalone_replacement_on_a_controlled_job_is_controlled(self, client, db_session, setup):
        setup["admin"].export_authorized = True
        db_session.commit()
        nest = new_nest(client, setup, with_pdf=False)
        make_controlled_customer(db_session, laser_work_order(db_session, nest["id"]))
        resp = replace(client, setup["headers"], nest["id"])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert document_row(db_session, resp.json()["nest"]["document_id"]).access_level == "export_controlled"

    def test_an_uncontrolled_job_stays_standard(self, client, db_session, setup):
        nest = new_nest(client, setup)
        resp = replace(client, setup["headers"], nest["id"])
        assert document_row(db_session, resp.json()["nest"]["document_id"]).access_level == "standard"

    def test_a_template_from_a_controlled_job_publishes_controlled(self, client, db_session, setup):
        setup["admin"].export_authorized = True
        db_session.commit()
        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        make_controlled_customer(db_session, setup["parent"])
        resp = template_replace(client, setup["headers"], template_id, nest_key, reason_code="other", change_notes="n")
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert document_row(db_session, resp.json()["nest"]["document_id"]).access_level == "export_controlled"


class TestApplyRevisionMustMatch:
    def test_a_revision_of_another_nest_is_refused(self, client, db_session, setup):
        first = new_nest(client, setup, cnc="MATCH-ONE")
        second = new_nest(client, setup, cnc="MATCH-TWO")
        assert laser_work_order(db_session, first["id"]).id == laser_work_order(db_session, second["id"]).id
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, first["id"]).id)
        keys = {n["cnc_number"]: n["nest_key"] for n in template_nests(client, setup["headers"], template_id)["nests"]}
        revision_id = replace(client, setup["headers"], first["id"]).json()["revision"]["id"]

        wrong = template_replace(
            client, setup["headers"], template_id, keys["MATCH-TWO"], file=False, apply_revision_id=revision_id
        )
        assert wrong.status_code == status.HTTP_409_CONFLICT, wrong.text
        assert "MATCH-TWO" in wrong.json()["detail"]
        assert len(revisions(db_session)) == 1

        right = template_replace(
            client, setup["headers"], template_id, keys["MATCH-ONE"], file=False, apply_revision_id=revision_id
        )
        assert right.status_code == status.HTTP_200_OK, right.text

    def test_without_an_old_pdf_the_cnc_number_must_match(self, client, db_session, setup):
        first = new_nest(client, setup, cnc="NOPDF-ONE", with_pdf=False)
        new_nest(client, setup, cnc="NOPDF-TWO", with_pdf=False)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, first["id"]).id)
        keys = {n["cnc_number"]: n["nest_key"] for n in template_nests(client, setup["headers"], template_id)["nests"]}
        revision_id = replace(client, setup["headers"], first["id"]).json()["revision"]["id"]
        assert (
            template_replace(
                client, setup["headers"], template_id, keys["NOPDF-TWO"], file=False, apply_revision_id=revision_id
            ).status_code
            == status.HTTP_409_CONFLICT
        )
        assert (
            template_replace(
                client, setup["headers"], template_id, keys["NOPDF-ONE"], file=False, apply_revision_id=revision_id
            ).status_code
            == status.HTTP_200_OK
        )

    def test_a_template_pdf_the_caller_cannot_open_is_refused(self, client, db_session, setup):
        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        revision_id = replace(client, setup["headers"], nest["id"]).json()["revision"]["id"]
        # The template still names the ORIGINAL drawing; the caller may no longer open it.
        document_row(db_session, nest["document_id"]).access_level = "export_controlled"
        db_session.commit()
        resp = template_replace(
            client, setup["headers"], template_id, nest_key, file=False, apply_revision_id=revision_id
        )
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        assert "access level" in resp.json()["detail"]
        assert len(revisions(db_session)) == 1


class TestStaleTemplateDocument:
    def test_an_upload_over_a_vanished_document_records_null_and_keeps_the_stale_id(self, client, db_session, setup):
        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        set_plan_nest_document(db_session, template_id, nest_key, 999999)

        resp = template_replace(client, setup["headers"], template_id, nest_key, reason_code="other", change_notes="n")
        assert resp.status_code == status.HTTP_200_OK, resp.text
        [record] = revisions(db_session)
        # SQLite does not enforce the FK, so assert the column value itself.
        assert record.old_document_id is None
        assert record.changed_fields["document"]["old"] == {
            "id": 999999,
            "file_name": None,
            "revision": None,
            "missing": True,
        }
        fresh = document_row(db_session, record.new_document_id)
        assert fresh.previous_revision_id is None and fresh.revision == "A"
        assert replace_audit(db_session, "work_order_template", template_id).extra_data["old_document_id"] == 999999

    def test_an_apply_over_a_vanished_document_records_null_too(self, client, db_session, setup):
        nest = new_nest(client, setup, cnc="STALE-APPLY", with_pdf=False)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        set_plan_nest_document(db_session, template_id, nest_key, 999999)
        revision_id = replace(client, setup["headers"], nest["id"]).json()["revision"]["id"]

        resp = template_replace(
            client, setup["headers"], template_id, nest_key, file=False, apply_revision_id=revision_id
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        record = revisions(db_session)[-1]
        assert record.subject_type == "template_nest"
        assert record.old_document_id is None
        assert record.changed_fields["document"]["old"]["id"] == 999999
        assert record.changed_fields["document"]["old"]["missing"] is True
        assert replace_audit(db_session, "work_order_template", template_id).extra_data["old_document_id"] == 999999


class TestLegacyTemplate:
    def test_a_template_without_a_stored_plan_is_captured_then_replaced(self, client, db_session, setup):
        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        db_session.expire_all()
        row = db_session.query(WorkOrderTemplate).filter(WorkOrderTemplate.id == template_id).one()
        row.plan_snapshot = None
        row.plan_captured_at = None
        row.plan_snapshot_version = None
        db_session.commit()

        resp = template_replace(client, setup["headers"], template_id, nest_key, reason_code="other", change_notes="n")
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert resp.json()["nest"]["revision"] == "B"
        db_session.expire_all()
        stored = db_session.query(WorkOrderTemplate).filter(WorkOrderTemplate.id == template_id).one()
        assert stored.plan_snapshot is not None and stored.plan_captured_at is not None


class TestSideEffectsAreAudited:
    def test_work_order_replace_records_operation_and_order_quantity(self, client, db_session, setup):
        nest = new_nest(client, setup, planned=3)
        resp = replace(client, setup["headers"], nest["id"], values={"planned_runs": 5})
        assert resp.status_code == status.HTTP_200_OK, resp.text
        side_effects = replace_audit(db_session, "laser_nest", nest["id"]).extra_data["side_effects"]
        assert side_effects["operation_component_quantity"] == {"old": 3.0, "new": 5.0}
        assert side_effects["work_order_quantity_ordered"] == {"old": 3.0, "new": 5.0}

    def test_no_runs_change_no_quantity_side_effect(self, client, db_session, setup):
        nest = new_nest(client, setup)
        assert replace(client, setup["headers"], nest["id"], values={"material": "304 SS"}).status_code == 200
        side_effects = replace_audit(db_session, "laser_nest", nest["id"]).extra_data["side_effects"]
        assert "work_order_quantity_ordered" not in side_effects
        assert "operation_component_quantity" not in side_effects

    def test_template_replace_records_the_revised_plan_operation(self, client, db_session, setup):
        nest = new_nest(client, setup, planned=2)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        resp = template_replace(
            client,
            setup["headers"],
            template_id,
            nest_key,
            reason_code="other",
            change_notes="n",
            values={"planned_runs": 4},
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        side_effects = replace_audit(db_session, "work_order_template", template_id).extra_data["side_effects"]
        assert side_effects["operation_component_quantity"] == {"old": 2.0, "new": 4.0}


class TestUseRecordsWhenThePlanWasWritten:
    def test_drafts_before_and_after_a_nest_replace_are_tellable_apart(self, client, db_session, setup):
        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]

        def use_row() -> dict:
            used = client.post(f"{TEMPLATES}/{template_id}/use", headers=setup["headers"], json={})
            assert used.status_code == status.HTTP_201_CREATED, used.text
            db_session.expire_all()
            row = (
                db_session.query(AuditLog)
                .filter(AuditLog.resource_type == "work_order_template", AuditLog.resource_id == template_id)
                .filter(AuditLog.action == "USE_TEMPLATE")
                .order_by(AuditLog.id.desc())
                .first()
            )
            return row.extra_data

        before = use_row()
        replaced = template_replace(
            client, setup["headers"], template_id, nest_key, reason_code="other", change_notes="n"
        )
        assert replaced.status_code == status.HTTP_200_OK, replaced.text
        after = use_row()
        # The capture time did not move (a replace is not a capture); the write time did.
        assert before["plan_captured_at"] == after["plan_captured_at"]
        assert before["plan_written_at"] is not None
        assert after["plan_written_at"] != before["plan_written_at"]


class TestCompanyLogFilterIsLiteral:
    def test_percent_and_underscore_match_themselves(self, client, db_session, setup):
        for cnc in ("ESC_A1", "ESCXA1", "ESC%9"):
            nest = new_nest(client, setup, cnc=cnc)
            assert replace(client, setup["headers"], nest["id"]).status_code == 200

        def labels(needle: str) -> list:
            resp = client.get("/api/v1/laser-nests/revisions", headers=setup["headers"], params={"cnc_number": needle})
            assert resp.status_code == status.HTTP_200_OK, resp.text
            return sorted(row["nest_label"] for row in resp.json()["revisions"])

        assert labels("_A") == ["ESC_A1"]
        assert labels("%") == ["ESC%9"]
        assert labels("esc") == ["ESC%9", "ESCXA1", "ESC_A1"]


# --------------------------------------------------------------------------- #
# Code review fixes
# --------------------------------------------------------------------------- #


def nest_with_job_drawing(client: TestClient, setup: dict, db: Session, **extra) -> tuple:
    """A nest whose PDF is a nest drawing filed under its own laser work order (as an import files it)."""
    nest = new_nest(client, setup, with_pdf=False, **extra)
    laser = laser_work_order(db, nest["id"])
    document_id = upload_linked_pdf(client, setup["headers"], work_order_id=laser.id)
    attach(client, setup["headers"], nest["id"], document_id)
    return nest, laser, document_id


def nests_on(db: Session, work_order_id: int) -> list:
    db.expire_all()
    return (
        db.query(LaserNest)
        .join(WorkOrderOperation, WorkOrderOperation.id == LaserNest.work_order_operation_id)
        .filter(WorkOrderOperation.work_order_id == work_order_id)
        .all()
    )


class TestChainOnlyUnderTheOwnJob:
    def test_a_drawing_filed_under_this_job_still_chains(self, client, db_session, setup):
        nest, laser, document_id = nest_with_job_drawing(client, setup, db_session)
        resp = replace(client, setup["headers"], nest["id"])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        fresh = document_row(db_session, resp.json()["nest"]["document_id"])
        assert fresh.previous_revision_id == document_id
        assert fresh.work_order_id == laser.id

    def test_a_duplicate_publishes_its_own_drawing_and_leaves_the_source_chain_alone(self, client, db_session, setup):
        nest, source, document_id = nest_with_job_drawing(client, setup, db_session)
        dup = client.post(
            f"/api/v1/work-orders/{source.id}/duplicate", headers=setup["headers"], json={"quantity_ordered": 3}
        )
        assert dup.status_code == status.HTTP_201_CREATED, dup.text
        copy_id = dup.json()["work_order"]["id"]
        [copied] = nests_on(db_session, copy_id)
        assert copied.document_id == document_id

        resp = replace(client, setup["headers"], copied.id)
        assert resp.status_code == status.HTTP_200_OK, resp.text
        fresh = document_row(db_session, resp.json()["nest"]["document_id"])
        assert fresh.previous_revision_id is None and fresh.revision == "A"
        assert fresh.work_order_id == copy_id
        # The source job's drawing and its history are untouched, and its nest still points at it.
        assert successors(db_session, document_id) == []
        assert document_row(db_session, document_id).work_order_id == source.id
        assert nest_row(db_session, nest["id"]).document_id == document_id
        [record] = revisions(db_session)
        assert record.old_document_id == document_id
        assert replace_audit(db_session, "laser_nest", copied.id).extra_data["new_document_chained"] is False

    def test_a_template_never_chains_onto_a_drawing_filed_under_a_job(self, client, db_session, setup):
        nest, laser, document_id = nest_with_job_drawing(client, setup, db_session)
        template_id = save_template(client, setup["headers"], laser.id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        resp = template_replace(client, setup["headers"], template_id, nest_key, reason_code="other", change_notes="n")
        assert resp.status_code == status.HTTP_200_OK, resp.text
        fresh = document_row(db_session, resp.json()["nest"]["document_id"])
        assert fresh.previous_revision_id is None and fresh.work_order_id is None
        assert successors(db_session, document_id) == []


class TestTemplateReplaceThatChangesNothing:
    def test_applying_the_same_revision_twice_is_refused(self, client, db_session, setup):
        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        revision_id = replace(client, setup["headers"], nest["id"], values={"planned_runs": 5}).json()["revision"]["id"]
        first = template_replace(
            client, setup["headers"], template_id, nest_key, file=False, apply_revision_id=revision_id
        )
        assert first.status_code == status.HTTP_200_OK, first.text
        again = template_replace(
            client, setup["headers"], template_id, nest_key, file=False, apply_revision_id=revision_id
        )
        assert again.status_code == status.HTTP_409_CONFLICT, again.text
        assert "nothing to change" in again.json()["detail"]
        assert len(revisions(db_session)) == 2
        assert template_nests(client, setup["headers"], template_id)["nests"][0]["revision"] == "B"

    def test_a_new_pdf_alone_is_a_change(self, client, db_session, setup):
        nest = new_nest(client, setup, with_pdf=False, cnc="SAME-AS-BEFORE", planned=3)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        # No nest field changed, but the replacement brings a PDF the template nest lacks.
        revision_id = replace(client, setup["headers"], nest["id"]).json()["revision"]["id"]
        resp = template_replace(
            client, setup["headers"], template_id, nest_key, file=False, apply_revision_id=revision_id
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text


class TestTemplateResponseNestMissing:
    def test_a_nest_gone_from_the_read_back_is_404_not_500(self, client, db_session, setup, monkeypatch):
        from app.api.endpoints import work_order_templates as router

        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        original = router._template_nests_response

        def without_nests(*args, **kwargs):
            listing = original(*args, **kwargs)
            return listing.model_copy(update={"nests": []})

        monkeypatch.setattr(router, "_template_nests_response", without_nests)
        resp = template_replace(client, setup["headers"], template_id, nest_key, reason_code="other", change_notes="n")
        assert resp.status_code == status.HTTP_404_NOT_FOUND, resp.text


class TestGeneratedOperationNameFits:
    def test_a_long_nest_name_is_cut_to_the_column(self, client, db_session, setup):
        from app.services.laser_nest_revision_service import OPERATION_NAME_MAX_LENGTH, generated_operation_name

        old_name = "N" * 200
        nest = new_nest(client, setup, nest_name=old_name)
        operation = nest_row(db_session, nest["id"]).operation
        assert operation.name == generated_operation_name(old_name)
        new_name = "M" * 255
        resp = replace(client, setup["headers"], nest["id"], values={"nest_name": new_name})
        assert resp.status_code == status.HTTP_200_OK, resp.text
        renamed = nest_row(db_session, nest["id"]).operation.name
        assert len(renamed) == OPERATION_NAME_MAX_LENGTH
        assert renamed == ("Laser Cut - " + new_name)[:OPERATION_NAME_MAX_LENGTH]

    def test_the_template_path_cuts_it_too(self, client, db_session, setup):
        from app.services.laser_nest_revision_service import OPERATION_NAME_MAX_LENGTH

        nest = new_nest(client, setup, nest_name="SHORT-NAME")
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        resp = template_replace(
            client,
            setup["headers"],
            template_id,
            nest_key,
            reason_code="other",
            change_notes="n",
            values={"nest_name": "Q" * 255},
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        db_session.expire_all()
        plan = db_session.query(WorkOrderTemplate).filter(WorkOrderTemplate.id == template_id).one().plan_snapshot
        names = [op["name"] for op in plan["operations"] if op["name"].startswith("Laser Cut - Q")]
        assert names and all(len(name) == OPERATION_NAME_MAX_LENGTH for name in names)


class TestApplyNeverLoosensProtection:
    """An applied work-order PDF is shared by reference and never re-leveled from the template
    verb, so it is applied only when it is already as protected as an upload would be."""

    def _cnc_matched_apply(self, client, db_session, setup, cnc):
        # The template holds the nest's PDF; the work-order nest then loses its PDF, so its
        # replacement publishes a standalone drawing and the apply matches by CNC number.
        nest = new_nest(client, setup, cnc=cnc)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        template_document_id = nest["document_id"]
        nest_row(db_session, nest["id"]).document_id = None
        db_session.commit()
        wo = replace(client, setup["headers"], nest["id"])
        assert wo.status_code == status.HTTP_200_OK, wo.text
        return template_id, nest_key, template_document_id, wo.json()

    def test_a_standard_pdf_cannot_replace_a_restricted_template_pdf(self, client, db_session, setup):
        template_id, nest_key, template_document_id, wo = self._cnc_matched_apply(client, db_session, setup, "GUARD-1")
        assert document_row(db_session, wo["nest"]["document_id"]).access_level == "standard"
        document_row(db_session, template_document_id).access_level = "restricted"
        db_session.commit()

        resp = template_replace(
            client, setup["headers"], template_id, nest_key, file=False, apply_revision_id=wo["revision"]["id"]
        )
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        assert resp.json()["detail"] == revision_service.APPLIED_PDF_LESS_PROTECTED_DETAIL
        assert len(revisions(db_session)) == 1
        # Nothing was re-leveled.
        assert document_row(db_session, wo["nest"]["document_id"]).access_level == "standard"
        nests = template_nests(client, setup["headers"], template_id)["nests"]
        assert nests[0]["document_id"] == template_document_id

    def test_an_equally_protected_pdf_is_applied(self, client, db_session, setup):
        template_id, nest_key, template_document_id, wo = self._cnc_matched_apply(client, db_session, setup, "GUARD-2")
        document_row(db_session, template_document_id).access_level = "restricted"
        document_row(db_session, wo["nest"]["document_id"]).access_level = "restricted"
        db_session.commit()

        resp = template_replace(
            client, setup["headers"], template_id, nest_key, file=False, apply_revision_id=wo["revision"]["id"]
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert resp.json()["nest"]["document_id"] == wo["nest"]["document_id"]

    def test_a_template_from_a_controlled_job_needs_a_controlled_pdf(self, client, db_session, setup):
        nest = new_nest(client, setup)
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]
        wo = replace(client, setup["headers"], nest["id"])
        assert wo.status_code == status.HTTP_200_OK, wo.text
        # The template's job becomes export-controlled after the work-order replacement.
        make_controlled_customer(db_session, setup["parent"])

        resp = template_replace(
            client, setup["headers"], template_id, nest_key, file=False, apply_revision_id=wo.json()["revision"]["id"]
        )
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        assert resp.json()["detail"] == revision_service.APPLIED_PDF_LESS_PROTECTED_DETAIL
        assert len(revisions(db_session)) == 1


class TestApplyMatchesByCncNumberOnly:
    def test_a_nest_name_label_does_not_match_a_template_cnc_number(self, client, db_session, setup):
        # The work-order nest has no CNC number: its record's label is its NAME. The replace
        # offered no template (no PDF, no CNC number), so an apply must not match by that name.
        nameless = new_nest(client, setup, with_pdf=False, nest_name="LOOKALIKE-7")
        nest_row(db_session, nameless["id"]).cnc_number = None
        db_session.commit()
        other = new_nest(client, setup, with_pdf=False, cnc="LOOKALIKE-7")
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, other["id"]).id)
        keys = {n["cnc_number"]: n["nest_key"] for n in template_nests(client, setup["headers"], template_id)["nests"]}

        wo_replace = replace(client, setup["headers"], nameless["id"])
        assert wo_replace.status_code == status.HTTP_200_OK, wo_replace.text
        assert wo_replace.json()["revision"]["nest_label"] == "LOOKALIKE-7"
        assert wo_replace.json()["matching_templates"] == []
        resp = template_replace(
            client,
            setup["headers"],
            template_id,
            keys["LOOKALIKE-7"],
            file=False,
            apply_revision_id=wo_replace.json()["revision"]["id"],
        )
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text

    def test_the_cnc_number_before_the_change_is_recorded_on_both_paths(self, client, db_session, setup):
        nest = new_nest(client, setup, cnc="BEFORE-1")
        template_id = save_template(client, setup["headers"], laser_work_order(db_session, nest["id"]).id)
        nest_key = template_nests(client, setup["headers"], template_id)["nests"][0]["nest_key"]

        wo = replace(client, setup["headers"], nest["id"], values={"cnc_number": "AFTER-1"})
        assert wo.status_code == status.HTTP_200_OK, wo.text
        assert wo.json()["revision"]["cnc_number_at_replacement"] == "BEFORE-1"
        tpl = template_replace(
            client,
            setup["headers"],
            template_id,
            nest_key,
            reason_code="other",
            change_notes="n",
            values={"cnc_number": "AFTER-2"},
        )
        assert tpl.status_code == status.HTTP_200_OK, tpl.text
        assert tpl.json()["revision"]["cnc_number_at_replacement"] == "BEFORE-1"
        assert [row.cnc_number_at_replacement for row in revisions(db_session)] == ["BEFORE-1", "BEFORE-1"]
        log = client.get("/api/v1/laser-nests/revisions", headers=setup["headers"]).json()["revisions"]
        assert {row["cnc_number_at_replacement"] for row in log} == {"BEFORE-1"}

    def test_a_nest_without_a_cnc_number_records_null(self, client, db_session, setup):
        nest = new_nest(client, setup, with_pdf=False, nest_name="NO-CNC")
        nest_row(db_session, nest["id"]).cnc_number = None
        db_session.commit()
        resp = replace(client, setup["headers"], nest["id"])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert resp.json()["revision"]["cnc_number_at_replacement"] is None
        assert resp.json()["revision"]["nest_label"] == "NO-CNC"


class TestStableMessageMarkers:
    def test_each_message_carries_its_marker(self):
        from app.services import laser_nest_revision_service as service

        assert service.RUNS_STARTED_MARKER in service.runs_started_message("N1", 1, 3, "in_progress")
        assert service.STALE_TEMPLATE_MARKER in service.stale_template_message("Template One")

    def test_no_other_text_in_the_two_services_contains_the_stale_marker(self):
        import ast
        import inspect

        from app.services import laser_nest_revision_service, work_order_template_service

        marker = laser_nest_revision_service.STALE_TEMPLATE_MARKER
        allowed = {
            ("laser_nest_revision_service", "STALE_TEMPLATE_MARKER"),
            ("laser_nest_revision_service", "stale_template_message"),
        }
        found = set()
        for module in (laser_nest_revision_service, work_order_template_service):
            tree = ast.parse(inspect.getsource(module))
            short = module.__name__.rsplit(".", 1)[-1]
            for top in tree.body:
                owner = getattr(top, "name", None)
                if owner is None and isinstance(top, ast.Assign):
                    owner = ",".join(getattr(target, "id", "?") for target in top.targets)
                for node in ast.walk(top):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and marker in node.value:
                        found.add((short, owner))
        assert found == allowed


class TestAmbiguousCommitKeepsTheFile:
    def test_a_failed_commit_does_not_delete_the_stored_pdf(self, client, db_session, setup, monkeypatch, upload_dir):
        nest = new_nest(client, setup)
        files_before = set(os.listdir(upload_dir))
        original_commit = db_session.commit

        def ambiguous_commit():
            raise RuntimeError("simulated connection loss during COMMIT")

        monkeypatch.setattr(db_session, "commit", ambiguous_commit)
        with pytest.raises(RuntimeError):
            replace(client, setup["headers"], nest["id"])
        monkeypatch.setattr(db_session, "commit", original_commit)
        # The bytes of a document that may have been committed are kept.
        assert set(os.listdir(upload_dir)) - files_before
