"""Part revision history: the one audited door (``POST /parts/{id}/revision``, migration 139).

Extends the smoke coverage in ``test_part_revision_door.py``. What is pinned here:

* the bump writes the lazy SEED row once, then one row per bump, and the part's ``revision``;
* every refusal (same value, a label already in history, bad label, missing reason, deleted /
  foreign part, foreign or invisible document, foreign ECO) is raised BEFORE any write -- no seed
  row, no history row, no audit row, part untouched;
* the required audit row is in the same transaction: a failed audit write answers 503 and rolls
  back the history rows and the ``parts.revision`` change together;
* the rows are append-only: the ORM guard refuses an update or delete, and the Postgres DDL the
  model attaches (dialect-compiled, never executed on SQLite) installs the UPDATE / DELETE /
  TRUNCATE trigger;
* the deprecated query-string form still works only with a reason, and disagrees with a body 422;
* ``PUT /parts/{id}`` and ``PUT /materials/{id}`` refuse a CHANGED revision 409 before any write
  (Supervisor included -- the role narrowing), and pass an unchanged one (any case) or ``null``
  without touching ``parts.revision``;
* ``GET /parts/{id}/revisions`` is newest-first, UTC ``Z``, tenant-scoped, and a pure read.

Fixture names are fictitious (public repo).
"""

from typing import List
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_mock_engine
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.document import Document, DocumentAccessLevel, DocumentType
from app.models.engineering_change import ECOType, EngineeringChangeOrder
from app.models.part import Part
from app.models.part_revision import (
    BASELINE_REASON,
    IMMUTABLE_MESSAGE,
    REFUSE_MUTATION_FUNCTION,
    ROW_TRIGGER,
    TRUNCATE_TRIGGER,
    PartRevision,
)
from app.models.user import User, UserRole
from app.services.audit_service import AuditService
from app.services.part_revision_service import USE_REVISION_DOOR_DETAIL
from tests.api.kiosk_test_helpers import make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

FOREIGN_COMPANY = 2


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------


def _part(
    db: Session,
    number: str = "UNIT-100-A",
    *,
    part_type: str = "manufactured",
    company_id: int = 1,
    revision: str = "A",
) -> Part:
    part = Part(
        part_number=number,
        name="Fictitious bracket",
        part_type=part_type,
        unit_of_measure="each",
        revision=revision,
        is_active=True,
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def _document(
    db: Session,
    number: str,
    *,
    company_id: int = 1,
    access_level: str = DocumentAccessLevel.STANDARD.value,
) -> Document:
    doc = Document(
        document_number=number,
        title="Customer drawing",
        document_type=DocumentType.DRAWING,
        status="released",
        access_level=access_level,
        company_id=company_id,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def _eco(db: Session, number: str, requested_by: User, *, company_id: int = 1) -> EngineeringChangeOrder:
    eco = EngineeringChangeOrder(
        eco_number=number,
        title="Hole pattern change",
        description="Move two holes",
        eco_type=ECOType.DESIGN_CHANGE,
        reason_for_change="Customer drawing revised",
        requested_by=requested_by.id,
        company_id=company_id,
    )
    db.add(eco)
    db.commit()
    db.refresh(eco)
    return eco


def _bump(client: TestClient, headers: dict, part_id: int, **body):
    return client.post(f"/api/v1/parts/{part_id}/revision", json=body, headers=headers)


def _history(db: Session, part_id: int) -> List[PartRevision]:
    db.expire_all()
    return db.query(PartRevision).filter(PartRevision.part_id == part_id).order_by(PartRevision.id).all()


def _bump_audits(db: Session, part_id: int) -> List[AuditLog]:
    db.expire_all()
    rows = (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "part", AuditLog.resource_id == part_id)
        .order_by(AuditLog.id)
        .all()
    )
    return [row for row in rows if (row.extra_data or {}).get("event") == "part_revision_bump"]


def _assert_untouched(db: Session, part: Part, revision: str = "A") -> None:
    db.expire_all()
    assert db.get(Part, part.id).revision == revision
    assert _history(db, part.id) == []
    assert _bump_audits(db, part.id) == []


# ---------------------------------------------------------------------------
# the bump
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestBump:
    def test_first_bump_seeds_baseline_then_bump_row(
        self, client: TestClient, db_session: Session, admin_headers, admin_user
    ):
        part = _part(db_session)
        res = _bump(client, admin_headers, part.id, new_revision="  b ", reason="  Customer drawing rev B  ")
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["id"] == part.id and body["revision"] == "B"

        seed, bump = _history(db_session, part.id)
        assert (seed.revision, seed.previous_revision, seed.reason) == ("A", None, BASELINE_REASON)
        assert (bump.revision, bump.previous_revision, bump.reason) == ("B", "A", "Customer drawing rev B")
        for row in (seed, bump):
            assert row.company_id == 1
            assert row.created_by == admin_user.id
            assert row.effective_at is not None and row.created_at is not None
        assert seed.effective_at == bump.effective_at

    def test_second_bump_writes_no_second_seed_and_chains_previous(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        part = _part(db_session)
        assert _bump(client, admin_headers, part.id, new_revision="B", reason="rev B").status_code == 200
        assert _bump(client, admin_headers, part.id, new_revision="C", reason="rev C").status_code == 200
        rows = _history(db_session, part.id)
        assert [(r.revision, r.previous_revision) for r in rows] == [("A", None), ("B", "A"), ("C", "B")]
        assert [r.reason for r in rows].count(BASELINE_REASON) == 1

    def test_manager_may_bump(self, client: TestClient, db_session: Session, manager_headers):
        part = _part(db_session)
        res = _bump(client, manager_headers, part.id, new_revision="B", reason="rev B")
        assert res.status_code == 200, res.text

    @pytest.mark.parametrize("role", [UserRole.SUPERVISOR, UserRole.OPERATOR, UserRole.QUALITY, UserRole.VIEWER])
    def test_other_roles_refused_403_and_write_nothing(self, client: TestClient, db_session: Session, role):
        part = _part(db_session)
        user = make_user(db_session, role=role)
        res = _bump(client, user_headers(user), part.id, new_revision="B", reason="rev B")
        assert res.status_code == 403, res.text
        _assert_untouched(db_session, part)

    def test_bump_carries_same_company_document_and_eco(
        self, client: TestClient, db_session: Session, admin_headers, admin_user
    ):
        part = _part(db_session)
        doc = _document(db_session, "DWG-UNIT-100-B")
        eco = _eco(db_session, "ECO-TEST-0001", admin_user)
        res = _bump(
            client,
            admin_headers,
            part.id,
            new_revision="B",
            reason="rev B",
            source_document_id=doc.id,
            eco_id=eco.id,
        )
        assert res.status_code == 200, res.text
        seed, bump = _history(db_session, part.id)
        assert (bump.source_document_id, bump.eco_id) == (doc.id, eco.id)
        # The baseline names neither: it records what the part was, not why it changed.
        assert (seed.source_document_id, seed.eco_id) == (None, None)
        (audit,) = _bump_audits(db_session, part.id)
        assert audit.extra_data["source_document_id"] == doc.id
        assert audit.extra_data["eco_id"] == eco.id


@pytest.mark.integration
class TestRefusalsWriteNothing:
    def test_same_value_409_writes_no_seed(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        for label in ("A", "a", " a "):
            res = _bump(client, admin_headers, part.id, new_revision=label, reason="no-op")
            assert res.status_code == 409, (label, res.text)
            assert "already at revision" in res.json()["detail"]
        _assert_untouched(db_session, part)

    def test_label_already_in_history_409(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        assert _bump(client, admin_headers, part.id, new_revision="B", reason="rev B").status_code == 200
        assert _bump(client, admin_headers, part.id, new_revision="C", reason="rev C").status_code == 200
        before = [(r.id, r.revision) for r in _history(db_session, part.id)]
        for label in ("A", "b"):  # the baseline label and an earlier bump, any case
            res = _bump(client, admin_headers, part.id, new_revision=label, reason="go back")
            assert res.status_code == 409, (label, res.text)
            assert "never reused" in res.json()["detail"]
        assert [(r.id, r.revision) for r in _history(db_session, part.id)] == before
        db_session.expire_all()
        assert db_session.get(Part, part.id).revision == "C"
        assert len(_bump_audits(db_session, part.id)) == 2

    @pytest.mark.parametrize("label", ["B-1", "ABCDEF", "  ", "B C", "rév"])
    def test_bad_label_422(self, client: TestClient, db_session: Session, admin_headers, label):
        part = _part(db_session)
        res = _bump(client, admin_headers, part.id, new_revision=label, reason="x")
        assert res.status_code == 422, (label, res.text)
        _assert_untouched(db_session, part)

    def test_missing_or_blank_reason_422(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        assert (
            client.post(
                f"/api/v1/parts/{part.id}/revision", json={"new_revision": "B"}, headers=admin_headers
            ).status_code
            == 422
        )
        blank = _bump(client, admin_headers, part.id, new_revision="B", reason="   ")
        assert blank.status_code == 422
        assert "reason" in blank.json()["detail"]
        _assert_untouched(db_session, part)

    def test_deleted_part_404(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        part.is_deleted = True
        db_session.commit()
        res = _bump(client, admin_headers, part.id, new_revision="B", reason="x")
        assert res.status_code == 404
        _assert_untouched(db_session, part)

    def test_missing_part_404(self, client: TestClient, db_session: Session, admin_headers):
        assert _bump(client, admin_headers, 999_999, new_revision="B", reason="x").status_code == 404

    def test_foreign_company_document_404(self, client: TestClient, db_session: Session, admin_headers):
        make_user(db_session, company_id=FOREIGN_COMPANY)  # ensures the company row
        part = _part(db_session)
        foreign_doc = _document(db_session, "DWG-FOREIGN-1", company_id=FOREIGN_COMPANY)
        res = _bump(client, admin_headers, part.id, new_revision="B", reason="x", source_document_id=foreign_doc.id)
        assert res.status_code == 404
        assert res.json()["detail"] == "Document not found"
        _assert_untouched(db_session, part)

    def test_document_above_access_level_404_same_text(self, client: TestClient, db_session: Session, admin_headers):
        """An export-controlled drawing is invisible to an Admin without export authorization:
        the same 404 text as a missing id, so nothing about it leaks."""
        part = _part(db_session)
        hidden = _document(db_session, "DWG-ITAR-1", access_level=DocumentAccessLevel.EXPORT_CONTROLLED.value)
        res = _bump(client, admin_headers, part.id, new_revision="B", reason="x", source_document_id=hidden.id)
        assert res.status_code == 404
        missing = _bump(client, admin_headers, part.id, new_revision="B", reason="x", source_document_id=987_654)
        assert missing.status_code == 404
        assert res.json()["detail"] == missing.json()["detail"]
        _assert_untouched(db_session, part)

    def test_foreign_company_eco_404(self, client: TestClient, db_session: Session, admin_headers):
        foreign_user = make_user(db_session, company_id=FOREIGN_COMPANY, role=UserRole.ADMIN)
        part = _part(db_session)
        foreign_eco = _eco(db_session, "ECO-FOREIGN-0001", foreign_user, company_id=FOREIGN_COMPANY)
        res = _bump(client, admin_headers, part.id, new_revision="B", reason="x", eco_id=foreign_eco.id)
        assert res.status_code == 404
        _assert_untouched(db_session, part)


# ---------------------------------------------------------------------------
# required audit
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestRequiredAudit:
    def test_audit_row_content(self, client: TestClient, db_session: Session, admin_headers, admin_user):
        part = _part(db_session)
        assert _bump(client, admin_headers, part.id, new_revision="B", reason="Customer rev B").status_code == 200
        assert _bump(client, admin_headers, part.id, new_revision="C", reason="Customer rev C").status_code == 200
        first, second = _bump_audits(db_session, part.id)
        rows = _history(db_session, part.id)

        assert first.action == "UPDATE"
        assert first.user_id == admin_user.id
        assert first.company_id == 1
        assert first.resource_identifier == part.part_number
        assert first.old_values == {"revision": "A"}
        assert first.new_values == {"revision": "B"}
        assert first.extra_data["reason"] == "Customer rev B"
        assert first.extra_data["baseline_seeded"] is True
        assert first.extra_data["part_revision_id"] == rows[1].id

        assert second.old_values == {"revision": "B"}
        assert second.new_values == {"revision": "C"}
        assert second.extra_data["baseline_seeded"] is False
        assert second.extra_data["part_revision_id"] == rows[2].id

    def test_failed_audit_write_rolls_back_everything_503(self, client: TestClient, db_session: Session, admin_headers):
        """The audit WRITER fails (``log`` returns no row), so ``log_required`` raises
        ``AuditWriteError`` itself -- the real path, not a stubbed ``log_required``."""
        part = _part(db_session)
        with patch.object(AuditService, "log", return_value=None):
            res = _bump(client, admin_headers, part.id, new_revision="B", reason="rev B")
        assert res.status_code == 503, res.text
        assert "nothing was changed" in res.json()["detail"]
        _assert_untouched(db_session, part)

        # And the door still works afterwards (the session was rolled back, not poisoned).
        ok = _bump(client, admin_headers, part.id, new_revision="B", reason="rev B")
        assert ok.status_code == 200, ok.text
        assert [r.revision for r in _history(db_session, part.id)] == ["A", "B"]

    def test_failed_audit_on_second_bump_keeps_first(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        assert _bump(client, admin_headers, part.id, new_revision="B", reason="rev B").status_code == 200
        with patch.object(AuditService, "log", return_value=None):
            res = _bump(client, admin_headers, part.id, new_revision="C", reason="rev C")
        assert res.status_code == 503
        db_session.expire_all()
        assert db_session.get(Part, part.id).revision == "B"
        assert [r.revision for r in _history(db_session, part.id)] == ["A", "B"]


# ---------------------------------------------------------------------------
# append-only
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestAppendOnly:
    def test_orm_refuses_update_and_delete_of_service_written_rows(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        part = _part(db_session)
        assert _bump(client, admin_headers, part.id, new_revision="B", reason="rev B").status_code == 200
        seed, bump = _history(db_session, part.id)

        bump.reason = "rewritten history"
        with pytest.raises(ValueError, match=IMMUTABLE_MESSAGE):
            db_session.flush()
        db_session.rollback()

        db_session.delete(seed)
        with pytest.raises(ValueError, match=IMMUTABLE_MESSAGE):
            db_session.flush()
        db_session.rollback()

        assert [(r.revision, r.reason) for r in _history(db_session, part.id)] == [
            ("A", BASELINE_REASON),
            ("B", "rev B"),
        ]

    def test_postgres_ddl_installs_refuse_trigger_and_rls(self):
        """Dialect-compile the model's ``create`` for Postgres (nothing executes): the after_create
        DDL must install the refuse function and both triggers, enable RLS, and keep every
        Supabase role name inside a ``pg_roles`` check."""
        statements: List[str] = []

        def _capture(sql, *_args, **_kwargs):
            statements.append(str(sql.compile(dialect=engine.dialect)))

        engine = create_mock_engine("postgresql+psycopg2://", _capture)
        PartRevision.__table__.create(engine, checkfirst=False)
        ddl = "\n".join(statements)

        assert "CREATE TABLE part_revisions" in ddl
        assert "ALTER TABLE part_revisions ENABLE ROW LEVEL SECURITY" in ddl
        assert "REVOKE ALL ON TABLE part_revisions FROM PUBLIC" in ddl
        assert f"CREATE OR REPLACE FUNCTION {REFUSE_MUTATION_FUNCTION}()" in ddl
        assert f"RAISE EXCEPTION '{IMMUTABLE_MESSAGE}'" in ddl
        assert (
            f"CREATE TRIGGER {ROW_TRIGGER} BEFORE UPDATE OR DELETE ON part_revisions "
            f"FOR EACH ROW EXECUTE FUNCTION {REFUSE_MUTATION_FUNCTION}()"
        ) in ddl
        assert (
            f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON part_revisions "
            f"FOR EACH STATEMENT EXECUTE FUNCTION {REFUSE_MUTATION_FUNCTION}()"
        ) in ddl
        # Supabase role names appear only under a pg_roles existence check.
        for statement in statements:
            if "anon" in statement or "authenticated" in statement:
                assert "pg_roles" in statement, statement

    def test_sqlite_ddl_installs_no_trigger(self):
        statements: List[str] = []

        def _capture(sql, *_args, **_kwargs):
            statements.append(str(sql.compile(dialect=engine.dialect)))

        engine = create_mock_engine("sqlite://", _capture)
        PartRevision.__table__.create(engine, checkfirst=False)
        ddl = "\n".join(statements)
        assert "CREATE TABLE part_revisions" in ddl
        assert "TRIGGER" not in ddl and "ROW LEVEL SECURITY" not in ddl


# ---------------------------------------------------------------------------
# body vs. deprecated query form
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestQueryFallback:
    def test_query_only_without_reason_422_names_reason(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        res = client.post(f"/api/v1/parts/{part.id}/revision?new_revision=B", headers=admin_headers)
        assert res.status_code == 422
        assert "reason" in res.json()["detail"]
        _assert_untouched(db_session, part)

    def test_no_body_no_query_422(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        res = client.post(f"/api/v1/parts/{part.id}/revision", headers=admin_headers)
        assert res.status_code == 422
        _assert_untouched(db_session, part)

    def test_query_with_reason_bumps_and_audits(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        res = client.post(
            f"/api/v1/parts/{part.id}/revision",
            params={"new_revision": "b", "reason": "legacy caller"},
            headers=admin_headers,
        )
        assert res.status_code == 200, res.text
        assert [(r.revision, r.reason) for r in _history(db_session, part.id)] == [
            ("A", BASELINE_REASON),
            ("B", "legacy caller"),
        ]
        assert len(_bump_audits(db_session, part.id)) == 1

    def test_body_and_query_disagree_422(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        res = client.post(
            f"/api/v1/parts/{part.id}/revision?new_revision=C",
            json={"new_revision": "B", "reason": "x"},
            headers=admin_headers,
        )
        assert res.status_code == 422
        assert "different values" in res.json()["detail"]
        _assert_untouched(db_session, part)

    def test_body_and_query_agree_case_insensitively(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        res = client.post(
            f"/api/v1/parts/{part.id}/revision?new_revision=b",
            json={"new_revision": "B", "reason": "body wins"},
            headers=admin_headers,
        )
        assert res.status_code == 200, res.text
        assert _history(db_session, part.id)[-1].reason == "body wins"


# ---------------------------------------------------------------------------
# the two generic edit doors
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestGenericEditDoors:
    @pytest.mark.parametrize("headers_fixture", ["admin_headers", "manager_headers", "supervisor_headers"])
    def test_put_parts_changed_revision_409_writes_nothing(
        self, client: TestClient, db_session: Session, request, headers_fixture
    ):
        """Every role on the PUT -- Supervisor included, the documented narrowing -- is refused,
        and a refusal leaves the WHOLE body unapplied (the name change in it too)."""
        headers = request.getfixturevalue(headers_fixture)
        part = _part(db_session)
        res = client.put(
            f"/api/v1/parts/{part.id}",
            json={"version": 0, "revision": "B", "name": "Should not land"},
            headers=headers,
        )
        assert res.status_code == 409, res.text
        assert res.json()["detail"] == USE_REVISION_DOOR_DETAIL
        db_session.expire_all()
        fresh = db_session.get(Part, part.id)
        assert (fresh.revision, fresh.name) == ("A", "Fictitious bracket")
        assert _history(db_session, part.id) == []

    @pytest.mark.parametrize("sent", ["A", "a", " a ", None])
    def test_put_parts_unchanged_or_null_revision_passes(
        self, client: TestClient, db_session: Session, supervisor_headers, sent
    ):
        part = _part(db_session)
        res = client.put(
            f"/api/v1/parts/{part.id}",
            json={"version": 0, "revision": sent, "name": "Renamed bracket"},
            headers=supervisor_headers,
        )
        assert res.status_code == 200, res.text
        assert res.json()["revision"] == "A"  # never re-cased, never cleared
        db_session.expire_all()
        fresh = db_session.get(Part, part.id)
        assert (fresh.revision, fresh.name) == ("A", "Renamed bracket")
        assert _history(db_session, part.id) == []

    def test_put_parts_after_bump_judges_against_new_revision(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        part = _part(db_session)
        assert _bump(client, admin_headers, part.id, new_revision="B", reason="rev B").status_code == 200
        stale = client.put(f"/api/v1/parts/{part.id}", json={"version": 0, "revision": "A"}, headers=admin_headers)
        assert stale.status_code == 409  # a form still holding the old label cannot roll it back
        current = client.put(f"/api/v1/parts/{part.id}", json={"version": 0, "revision": "B"}, headers=admin_headers)
        assert current.status_code == 200

    def test_put_materials_changed_409_unchanged_passes(
        self, client: TestClient, db_session: Session, supervisor_headers
    ):
        material = _part(db_session, "MAT-100-A", part_type="raw_material")
        refused = client.put(
            f"/api/v1/materials/{material.id}",
            json={"version": 0, "revision": "C", "name": "Should not land"},
            headers=supervisor_headers,
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == USE_REVISION_DOOR_DETAIL
        db_session.expire_all()
        assert db_session.get(Part, material.id).name == "Fictitious bracket"

        for sent in ("a", None):
            ok = client.put(
                f"/api/v1/materials/{material.id}",
                json={"version": 0, "revision": sent, "name": "Sheet stock"},
                headers=supervisor_headers,
            )
            assert ok.status_code == 200, ok.text
        db_session.expire_all()
        fresh = db_session.get(Part, material.id)
        assert (fresh.revision, fresh.name) == ("A", "Sheet stock")

    def test_bump_works_on_a_material_row(self, client: TestClient, db_session: Session, admin_headers):
        """The revision door writes the same ``parts`` table the materials door edits."""
        material = _part(db_session, "MAT-200-A", part_type="raw_material")
        assert _bump(client, admin_headers, material.id, new_revision="B", reason="spec rev").status_code == 200
        assert [r.revision for r in _history(db_session, material.id)] == ["A", "B"]


# ---------------------------------------------------------------------------
# GET /parts/{id}/revisions
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestHistoryRead:
    def test_newest_first_with_names_and_utc(self, client: TestClient, db_session: Session, admin_headers, admin_user):
        part = _part(db_session)
        for label in ("B", "C", "D"):
            assert _bump(client, admin_headers, part.id, new_revision=label, reason=f"rev {label}").status_code == 200
        res = client.get(f"/api/v1/parts/{part.id}/revisions", headers=admin_headers)
        assert res.status_code == 200, res.text
        rows = res.json()
        assert [(r["revision"], r["previous_revision"]) for r in rows] == [
            ("D", "C"),
            ("C", "B"),
            ("B", "A"),
            ("A", None),
        ]
        assert rows[-1]["reason"] == BASELINE_REASON
        assert all(r["part_id"] == part.id for r in rows)
        assert all(r["created_by"] == admin_user.id for r in rows)
        assert all(r["created_by_name"] == "Admin User" for r in rows)
        assert all(r["effective_at"].endswith("Z") and r["created_at"].endswith("Z") for r in rows)

    def test_no_history_is_empty_list(self, client: TestClient, db_session: Session, operator_headers):
        part = _part(db_session)
        res = client.get(f"/api/v1/parts/{part.id}/revisions", headers=operator_headers)
        assert res.status_code == 200
        assert res.json() == []

    def test_any_authenticated_role_may_read(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        assert _bump(client, admin_headers, part.id, new_revision="B", reason="rev B").status_code == 200
        viewer = make_user(db_session, role=UserRole.VIEWER)
        res = client.get(f"/api/v1/parts/{part.id}/revisions", headers=user_headers(viewer))
        assert res.status_code == 200
        assert len(res.json()) == 2

    def test_unauthenticated_refused(self, client: TestClient, db_session: Session):
        part = _part(db_session)
        assert client.get(f"/api/v1/parts/{part.id}/revisions").status_code == 401

    def test_soft_deleted_part_history_still_readable(self, client: TestClient, db_session: Session, admin_headers):
        """Records vs. selection (invariant 3): the history of a withdrawn part stays readable;
        only the bump refuses it."""
        part = _part(db_session)
        assert _bump(client, admin_headers, part.id, new_revision="B", reason="rev B").status_code == 200
        part = db_session.get(Part, part.id)
        part.is_deleted = True
        db_session.commit()
        res = client.get(f"/api/v1/parts/{part.id}/revisions", headers=admin_headers)
        assert res.status_code == 200
        assert [r["revision"] for r in res.json()] == ["B", "A"]

    def test_read_writes_nothing(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        assert _bump(client, admin_headers, part.id, new_revision="B", reason="rev B").status_code == 200
        db_session.expire_all()
        audit_before = db_session.query(AuditLog).count()
        rows_before = db_session.query(PartRevision).count()
        assert client.get(f"/api/v1/parts/{part.id}/revisions", headers=admin_headers).status_code == 200
        db_session.expire_all()
        assert db_session.query(AuditLog).count() == audit_before
        assert db_session.query(PartRevision).count() == rows_before


# ---------------------------------------------------------------------------
# tenant isolation
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestTenantIsolation:
    def test_foreign_admin_cannot_bump_or_read(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        assert _bump(client, admin_headers, part.id, new_revision="B", reason="rev B").status_code == 200
        foreign = make_user(db_session, company_id=FOREIGN_COMPANY, role=UserRole.ADMIN)
        headers = user_headers(foreign)

        bump = _bump(client, headers, part.id, new_revision="C", reason="cross-tenant")
        assert bump.status_code == 404
        assert client.get(f"/api/v1/parts/{part.id}/revisions", headers=headers).status_code == 404
        put = client.put(f"/api/v1/parts/{part.id}", json={"version": 0, "revision": "C"}, headers=headers)
        assert put.status_code == 404

        db_session.expire_all()
        assert db_session.get(Part, part.id).revision == "B"
        assert [r.revision for r in _history(db_session, part.id)] == ["A", "B"]

    def test_same_label_in_two_companies_is_independent(self, client: TestClient, db_session: Session, admin_headers):
        """The unique key is (company_id, part_id, revision): each company's part has its own history."""
        mine = _part(db_session, "UNIT-500-A")
        foreign_admin = make_user(db_session, company_id=FOREIGN_COMPANY, role=UserRole.ADMIN)
        theirs = _part(db_session, "UNIT-500-A", company_id=FOREIGN_COMPANY)
        assert _bump(client, admin_headers, mine.id, new_revision="B", reason="mine").status_code == 200
        res = _bump(client, user_headers(foreign_admin), theirs.id, new_revision="B", reason="theirs")
        assert res.status_code == 200, res.text
        theirs_rows = _history(db_session, theirs.id)
        assert [(r.company_id, r.revision) for r in theirs_rows] == [(FOREIGN_COMPANY, "A"), (FOREIGN_COMPANY, "B")]
        listed = client.get(f"/api/v1/parts/{mine.id}/revisions", headers=admin_headers).json()
        assert {r["reason"] for r in listed} == {BASELINE_REASON, "mine"}
