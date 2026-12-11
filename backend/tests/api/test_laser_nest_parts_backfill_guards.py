"""Laser nest parts backfill (PR 6c) -- the guards the brief's Tests section names, beyond the happy path.

Companion to ``test_laser_nest_parts_backfill.py`` (same synthetic fixtures: unit drawing
ZZ-100-TEST-A, parts TU-1000-*, CNC 99001, all built with reportlab in-test). This file pins:

* the preview is a pure read -- no audit, ledger, parts row or OperationalEvent, no LLM, no flush;
  a stored blob that cannot be opened or is too large is a warning on the row, never a 500;
* tenant isolation on every input the caller names (work order filter, unit, part, a nest whose
  ``document_id`` points across tenants) and on the result (the other tenant's nests untouched);
* only documents the caller may open: a restricted PDF is hidden from roles below it, an
  export-controlled PDF from everyone not export-authorized;
* the commit's CAS / lock / ordering: the nest row lock is a plain ``FOR UPDATE`` on
  ``laser_nests`` alone (dialect-compiled), every parts + ledger write precedes every audit row
  (the global audit-chain lock is taken last), a part soft-deleted mid-commit is 409;
* a refused or 503'd commit leaves nothing behind, so a retry succeeds; a commit takes the nest
  off the backfill list;
* who may: read-only API tokens 403, Supervisor / Manager allowed, Quality / Viewer refused.
"""

import pytest
from fastapi import status
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Query, Session

import app.api.endpoints.laser_nests as laser_nests_endpoint
import app.services.laser_nest_parts_backfill_service as backfill_service
from app.models.audit_log import AuditLog
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord
from app.models.operational_event import OperationalEvent
from app.models.user import UserRole
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.test_laser_nest_parts import COMPANY_A, COMPANY_B, Unit, headers_for, make_user
from tests.api.test_laser_nest_parts_backfill import COMMIT, PREVIEW, blank_pdf, commit_body, legacy_nest

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


def _everything(db: Session) -> tuple:
    """Every table a backfill could write, counted across ALL tenants."""
    db.expire_all()
    return (
        db.query(LaserNestPart).count(),
        db.query(LaserNestPartRecord).count(),
        db.query(AuditLog).count(),
        db.query(OperationalEvent).count(),
    )


def _ids(body: dict) -> list:
    return [nest["laser_nest_id"] for nest in body["nests"]]


# --------------------------------------------------------------------------- #
# The preview is a pure read
# --------------------------------------------------------------------------- #
class TestPreviewPureRead:
    def test_preview_writes_nothing_anywhere_and_never_calls_audit_or_ai(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        legacy_nest(client, db_session, admin)
        legacy_nest(client, db_session, admin, pdf=blank_pdf())
        before = _everything(db_session)

        def forbidden(*args, **kwargs):  # pragma: no cover - must never run
            raise AssertionError("the backfill preview must not audit, flush a write or call an LLM")

        monkeypatch.setattr(AuditService, "log", forbidden)
        monkeypatch.setattr(AuditService, "log_required", forbidden)
        monkeypatch.setattr("app.services.llm_client.run_llm_task", forbidden)
        monkeypatch.setattr(backfill_service, "write_nest_parts", forbidden)
        monkeypatch.setattr(backfill_service, "record_new_confirmations", forbidden)

        first = client.post(PREVIEW, json={"units": 3}, headers=headers_for(admin))
        second = client.post(PREVIEW, json={"units": 3}, headers=headers_for(admin))
        assert first.status_code == second.status_code == status.HTTP_200_OK, first.text
        assert first.json() == second.json()  # re-runnable, deterministic
        assert first.json()["total"] == 2
        assert _everything(db_session) == before

    def test_an_unopenable_stored_blob_is_a_row_warning_not_a_500(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)

        def broken(ref):
            raise OSError("simulated storage outage")

        monkeypatch.setattr("app.services.storage_service.read_ref_bytes", broken)
        resp = client.post(PREVIEW, json={}, headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        item = resp.json()["nests"][0]
        assert item["laser_nest_id"] == nest.id and item["can_commit"] is False
        assert item["parts_table"]["rows"] == []
        assert any("could not be opened" in warning for warning in item["parts_table"]["warnings"])
        # The commit re-reads the same blob and refuses rather than storing an empty table.
        commit = client.post(COMMIT, json=commit_body(nest), headers=headers_for(admin))
        assert commit.status_code == status.HTTP_409_CONFLICT
        assert db_session.query(LaserNestPart).count() == 0

    def test_an_oversized_stored_pdf_is_skipped_from_its_recorded_size_without_reading_it(
        self, client, db_session, monkeypatch
    ):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        nest.document.file_size = backfill_service.BACKFILL_MAX_DOCUMENT_BYTES + 1
        db_session.commit()

        def must_not_read(ref):  # pragma: no cover - must never run
            raise AssertionError("an oversized blob must not be pulled into memory")

        monkeypatch.setattr("app.services.storage_service.read_ref_bytes", must_not_read)
        item = client.post(PREVIEW, json={}, headers=headers_for(admin)).json()["nests"][0]
        assert item["can_commit"] is False
        assert any("too large" in warning for warning in item["parts_table"]["warnings"])

    def test_a_nest_on_a_soft_deleted_work_order_is_not_listed_and_its_commit_is_404(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        nest.operation.work_order.is_deleted = True
        db_session.commit()
        body = client.post(PREVIEW, json={}, headers=headers_for(admin)).json()
        assert body["total"] == 0 and body["nests"] == []
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_404_NOT_FOUND
        assert db_session.query(LaserNestPart).count() == 0

    def test_a_committed_nest_leaves_the_backfill_list(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        done = legacy_nest(client, db_session, admin)
        waiting = legacy_nest(client, db_session, admin)
        resp = client.post(COMMIT, json=commit_body(done, [(1, unit.part_for("7").id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        body = client.post(PREVIEW, json={}, headers=headers_for(admin)).json()
        assert _ids(body) == [waiting.id] and body["total"] == 1


# --------------------------------------------------------------------------- #
# Tenant isolation
# --------------------------------------------------------------------------- #
class TestTenantIsolation:
    def test_a_work_order_filter_naming_another_tenants_job_lists_nothing(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        legacy_nest(client, db_session, admin)
        other_admin = make_user(db_session, company_id=COMPANY_B)
        foreign = legacy_nest(client, db_session, other_admin, company_id=COMPANY_B)
        body = client.post(
            PREVIEW, json={"work_order_id": foreign.operation.work_order_id}, headers=headers_for(admin)
        ).json()
        assert body["total"] == 0 and body["nests"] == []

    def test_another_tenants_unit_is_404_on_preview_and_commit(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        foreign = Unit(db_session, company_id=COMPANY_B)
        nest = legacy_nest(client, db_session, admin)
        preview = client.post(PREVIEW, json={"unit_part_id": foreign.part.id}, headers=headers_for(admin))
        assert preview.status_code == status.HTTP_404_NOT_FOUND
        commit = client.post(COMMIT, json=commit_body(nest, unit_part_id=foreign.part.id), headers=headers_for(admin))
        assert commit.status_code == status.HTTP_404_NOT_FOUND
        assert db_session.query(LaserNestPart).count() == 0

    def test_a_nest_pointing_at_another_tenants_document_is_hidden_and_404(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        other_admin = make_user(db_session, company_id=COMPANY_B)
        foreign = legacy_nest(client, db_session, other_admin, company_id=COMPANY_B)
        # A corrupt cross-tenant link: company A's nest names company B's stored PDF.
        nest.document_id = foreign.document_id
        db_session.commit()
        body = client.post(PREVIEW, json={}, headers=headers_for(admin)).json()
        assert body["total"] == 0 and body["nests"] == []
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_404_NOT_FOUND
        assert db_session.query(LaserNestPart).count() == 0

    def test_a_commit_touches_only_the_callers_tenant(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        Unit(db_session, company_id=COMPANY_B)
        nest = legacy_nest(client, db_session, admin)
        other_admin = make_user(db_session, company_id=COMPANY_B)
        foreign = legacy_nest(client, db_session, other_admin, company_id=COMPANY_B)
        foreign_audit = db_session.query(AuditLog).filter(AuditLog.company_id == COMPANY_B).count()

        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        db_session.expire_all()
        assert {link.company_id for link in db_session.query(LaserNestPart).all()} == {COMPANY_A}
        assert db_session.query(LaserNestPart).filter(LaserNestPart.laser_nest_id == foreign.id).count() == 0
        assert db_session.query(AuditLog).filter(AuditLog.company_id == COMPANY_B).count() == foreign_audit
        audit = db_session.query(AuditLog).filter(AuditLog.resource_type == "laser_nest_parts").one()
        assert audit.company_id == COMPANY_A
        still_waiting = client.post(PREVIEW, json={}, headers=headers_for(other_admin)).json()
        assert _ids(still_waiting) == [foreign.id]


# --------------------------------------------------------------------------- #
# Only documents the caller may open
# --------------------------------------------------------------------------- #
class TestDocumentVisibility:
    def test_export_controlled_pdf_is_visible_only_to_an_export_authorized_user(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        nest.document.access_level = "export_controlled"
        authorized = make_user(db_session)
        authorized.export_authorized = True
        db_session.commit()

        assert client.post(PREVIEW, json={}, headers=headers_for(admin)).json()["total"] == 0
        body = client.post(PREVIEW, json={}, headers=headers_for(authorized)).json()
        assert _ids(body) == [nest.id]
        resp = client.post(
            COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=headers_for(authorized)
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text

    def test_a_restricted_pdf_is_visible_to_a_supervisor_role_that_may_open_it(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        nest.document.access_level = "restricted"
        db_session.commit()
        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
        body = client.post(PREVIEW, json={}, headers=headers_for(supervisor)).json()
        assert _ids(body) == [nest.id]


# --------------------------------------------------------------------------- #
# Commit: CAS, lock, ordering, atomicity
# --------------------------------------------------------------------------- #
class TestCommitGuards:
    def test_the_nest_lock_is_for_update_on_laser_nests_alone(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        locks = []
        original = Query.with_for_update

        def spy(self, *args, **kwargs):
            locked = original(self, *args, **kwargs)
            locks.append(locked)
            return locked

        monkeypatch.setattr(Query, "with_for_update", spy)
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        nest_locks = [q for q in locks if q.column_descriptions[0]["entity"] is LaserNest]
        assert len(nest_locks) == 1
        sql = str(nest_locks[0].statement.compile(dialect=postgresql.dialect())).upper()
        assert sql.rstrip().endswith("FOR UPDATE")
        assert "JOIN" not in sql  # a joined eager load would widen the lock to other tables
        assert "LASER_NESTS.COMPANY_ID" in sql  # tenant-scoped

    def test_every_parts_and_ledger_write_precedes_every_audit_row(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        unit = Unit(db_session)
        first = legacy_nest(client, db_session, admin)
        second = legacy_nest(client, db_session, admin)
        order = []
        for name in ("write_nest_parts", "record_new_confirmations", "audit_nest_parts"):
            real = getattr(backfill_service, name)

            def wrapped(*args, _real=real, _name=name, **kwargs):
                order.append((_name, kwargs["nest"].id))
                return _real(*args, **kwargs)

            monkeypatch.setattr(backfill_service, name, wrapped)
        body = {
            "nests": [
                commit_body(second, [(2, unit.part_for("120-1").id)])["nests"][0],
                commit_body(first, [(1, unit.part_for("7").id)])["nests"][0],
            ]
        }
        resp = client.post(COMMIT, json=body, headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        # Ascending nest id (the lock order), writes first, the audit-chain lock last.
        assert order == [
            ("write_nest_parts", first.id),
            ("record_new_confirmations", first.id),
            ("write_nest_parts", second.id),
            ("record_new_confirmations", second.id),
            ("audit_nest_parts", first.id),
            ("audit_nest_parts", second.id),
        ]
        audits = db_session.query(AuditLog).filter(AuditLog.resource_type == "laser_nest_parts").all()
        assert sorted(a.resource_id for a in audits) == sorted([first.id, second.id])
        assert {a.extra_data["source"] for a in audits} == {"backfill"}
        assert [r["laser_nest_id"] for r in resp.json()["nests"]] == [first.id, second.id]

    def test_a_part_deleted_between_plan_and_write_is_409_and_nothing_is_saved(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        target = unit.part_for("7")
        real_plan = laser_nests_endpoint.plan_backfill

        def plan_then_delete(db, **kwargs):
            planned = real_plan(db, **kwargs)
            db.get(type(target), target.id).is_deleted = True
            db.flush()
            return planned

        monkeypatch.setattr(laser_nests_endpoint, "plan_backfill", plan_then_delete)
        resp = client.post(COMMIT, json=commit_body(nest, [(1, target.id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_409_CONFLICT
        db_session.expire_all()
        assert db_session.query(LaserNestPart).count() == 0
        assert db_session.query(LaserNestPartRecord).count() == 0

    def test_an_already_deleted_part_cannot_be_accepted(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        gone = unit.part_for("7")
        gone.is_deleted = True
        db_session.commit()
        resp = client.post(COMMIT, json=commit_body(nest, [(1, gone.id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_404_NOT_FOUND
        assert db_session.query(LaserNestPart).count() == 0

    def test_a_planner_pick_other_than_the_proposal_is_stored_as_their_confirmation(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        picked = unit.part_for("27-1")  # the matcher proposed TU-1000-12 for row 3
        resp = client.post(COMMIT, json=commit_body(nest, [(3, picked.id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        db_session.expire_all()
        link = db_session.query(LaserNestPart).filter(LaserNestPart.row_index == 3).one()
        assert (link.status, link.part_id, link.match_source) == ("confirmed", picked.id, "backfill")
        assert link.confirmed_by == admin.id

    def test_the_unit_count_is_advisory_on_commit(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        # 12 / 18 / 6 do not divide by 5: the preview warns, the commit still saves.
        resp = client.post(
            COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)], units=5), headers=headers_for(admin)
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text

    def test_a_503_leaves_nothing_behind_so_a_retry_succeeds(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        before = _everything(db_session)
        original = AuditService.log_required
        failures = {"left": 1}

        def fail_once(self, *args, **kwargs):
            if kwargs.get("resource_type") == "laser_nest_parts" and failures["left"]:
                failures["left"] -= 1
                raise AuditWriteError("simulated")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", fail_once)
        body = commit_body(nest, [(1, unit.part_for("7").id)])
        assert client.post(COMMIT, json=body, headers=headers_for(admin)).status_code == 503
        assert _everything(db_session) == before
        retry = client.post(COMMIT, json=body, headers=headers_for(admin))
        assert retry.status_code == status.HTTP_200_OK, retry.text
        assert retry.json()["nests"][0]["confirmed"] == 1

    def test_a_refusal_on_one_nest_leaves_the_others_committable(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        good = legacy_nest(client, db_session, admin)
        bad = legacy_nest(client, db_session, admin)
        stale = commit_body(bad)["nests"][0]
        stale["document_id"] = bad.document_id + 1000
        body = {"nests": [commit_body(good, [(1, unit.part_for("7").id)])["nests"][0], stale]}
        assert client.post(COMMIT, json=body, headers=headers_for(admin)).status_code == 409
        assert db_session.query(LaserNestPart).count() == 0
        alone = client.post(COMMIT, json=commit_body(good, [(1, unit.part_for("7").id)]), headers=headers_for(admin))
        assert alone.status_code == status.HTTP_200_OK, alone.text

    @pytest.mark.parametrize(
        "body",
        [
            {"nests": []},
            {"nests": [{"laser_nest_id": n, "document_id": 1} for n in range(1, 27)]},
            {"nests": [{"laser_nest_id": 1}]},  # no document_id: the CAS is mandatory
            {"nests": [{"laser_nest_id": 1, "document_id": 1, "accepted": [{"row_index": 0, "part_id": 1}]}]},
        ],
    )
    def test_malformed_commit_bodies_are_422(self, client, db_session, body):
        admin = make_user(db_session)
        assert client.post(COMMIT, json=body, headers=headers_for(admin)).status_code == 422


# --------------------------------------------------------------------------- #
# Who may
# --------------------------------------------------------------------------- #
class TestWhoMay:
    def test_a_read_only_api_token_is_refused(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        minted = client.post(
            "/api/v1/api-tokens/",
            json={"user_id": admin.id, "label": "reader", "scope": "read_only", "ai_external": False},
            headers=headers_for(admin),
        )
        assert minted.status_code == 201, minted.text
        token = {"Authorization": f"Bearer {minted.json()['token']}", "X-Requested-With": "XMLHttpRequest"}
        before = _everything(db_session)
        assert client.post(PREVIEW, json={}, headers=token).status_code == status.HTTP_403_FORBIDDEN
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=token)
        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert _everything(db_session)[:2] == before[:2]

    @pytest.mark.parametrize("role", [UserRole.MANAGER, UserRole.SUPERVISOR])
    def test_planner_roles_may_backfill(self, client, db_session, role):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        planner = make_user(db_session, role=role)
        assert _ids(client.post(PREVIEW, json={}, headers=headers_for(planner)).json()) == [nest.id]
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=headers_for(planner))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        db_session.expire_all()
        link = db_session.query(LaserNestPart).filter(LaserNestPart.row_index == 1).one()
        assert link.confirmed_by == planner.id

    @pytest.mark.parametrize("role", [UserRole.QUALITY, UserRole.VIEWER, UserRole.SHIPPING])
    def test_other_roles_are_refused_on_both_routes(self, client, db_session, role):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        user = make_user(db_session, role=role)
        assert client.post(PREVIEW, json={}, headers=headers_for(user)).status_code == status.HTTP_403_FORBIDDEN
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=headers_for(user))
        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert db_session.query(LaserNestPart).count() == 0


# --------------------------------------------------------------------------- #
# Review fixes: stale-session CAS, badge-only sessions, audit provenance, race narrowing
# --------------------------------------------------------------------------- #
class TestReviewFixes:
    def test_a_pdf_swapped_between_plan_and_lock_is_409_and_nothing_is_saved(self, client, db_session, monkeypatch):
        """The plan already loaded the nest; the locked re-read must see the row as it is NOW, not
        the session's cached plan-time ``document_id`` (populate_existing)."""
        from sqlalchemy import update

        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        other = legacy_nest(client, db_session, admin)
        swapped_to = other.document_id
        real_plan = laser_nests_endpoint.plan_backfill

        def plan_then_swap(db, **kwargs):
            planned = real_plan(db, **kwargs)
            # A Core UPDATE that does not touch the identity map -- like another request's commit.
            db.execute(
                update(LaserNest)
                .where(LaserNest.id == nest.id)
                .values(document_id=swapped_to)
                .execution_options(synchronize_session=False)
            )
            return planned

        monkeypatch.setattr(laser_nests_endpoint, "plan_backfill", plan_then_swap)
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
        assert "different PDF" in resp.json()["detail"]
        db_session.expire_all()
        assert db_session.query(LaserNestPart).count() == 0
        assert db_session.query(LaserNestPartRecord).count() == 0

    def test_a_badge_only_session_is_refused_on_both_routes(self, client, db_session):
        from app.core.security import create_access_token
        from app.services.part_change_service import BADGE_ONLY_DETAIL

        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
        token = create_access_token(subject=supervisor.id, company_id=COMPANY_A, auth_methods=["badge"])
        badge = {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}
        preview = client.post(PREVIEW, json={}, headers=badge)
        assert preview.status_code == status.HTTP_403_FORBIDDEN
        assert preview.json()["detail"] == BADGE_ONLY_DETAIL
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=badge)
        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["detail"] == BADGE_ONLY_DETAIL
        assert db_session.query(LaserNestPart).count() == 0

    def test_a_badge_and_pin_session_is_not_refused_as_badge_only(self):
        from types import SimpleNamespace

        laser_nests_endpoint.refuse_non_person_nest_part_backfill(
            SimpleNamespace(_api_token_id=None, _auth_methods=["badge", "pin"])
        )

    def test_the_audit_row_tells_an_accepted_proposal_from_a_hand_pick(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        picked = unit.part_for("27-1")  # the matcher proposed TU-1000-12 for row 3
        body = commit_body(nest, [(1, unit.part_for("7").id), (3, picked.id)])
        resp = client.post(COMMIT, json=body, headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        audit = db_session.query(AuditLog).filter(AuditLog.resource_type == "laser_nest_parts").one()
        assert audit.extra_data["manual_pick_row_indexes"] == [3]
        assert audit.extra_data["accepted_proposal_count"] == 1
        db_session.expire_all()
        assert {link.match_source for link in db_session.query(LaserNestPart).all()} == {"backfill"}

    def test_only_the_row_unique_is_treated_as_a_race(self):
        from sqlalchemy.exc import IntegrityError

        race_pg = IntegrityError(
            "INSERT", {}, Exception('violates unique constraint "uq_laser_nest_parts_company_nest_row"')
        )
        race_sqlite = IntegrityError(
            "INSERT",
            {},
            Exception(
                "UNIQUE constraint failed: laser_nest_parts.company_id, laser_nest_parts.laser_nest_id, "
                "laser_nest_parts.row_index"
            ),
        )
        check = IntegrityError("INSERT", {}, Exception('violates check constraint "ck_laser_nest_parts_confirmed"'))
        assert laser_nests_endpoint._is_nest_part_row_race(race_pg)
        assert laser_nests_endpoint._is_nest_part_row_race(race_sqlite)
        assert not laser_nests_endpoint._is_nest_part_row_race(check)
