"""A work order template stores its OWN copy of the plan (owner decision 2026-11-30).

Before this change a template was a POINTER: ``use`` copied the source work order as it
stood at USE time, so editing last month's job silently changed what the catalog entry
produced. Now the copy engine is split — ``capture_work_order_plan`` /
``build_work_order_from_plan`` — and a template stores the capture.

What this file pins:

* edits to the source after the save (operations, nests, ties, header) do not reach a
  use, and neither does soft-deleting the source;
* a template build is byte-identical (in plan terms) to a duplicate of the source as it
  stood at capture — one engine;
* ``POST /work-order-templates/{id}/refresh`` re-captures, moves the source pointer,
  writes a REQUIRED audit row (503 + nothing changed when it cannot), refuses a deleted
  or foreign-tenant work order, and honours the optional compare-and-swap;
* the lazy backfill of a pre-136 template (NULL snapshot): captured on the first read by
  a person or the first use, audited, idempotent, fail-closed on the audit row;
* an unreadable stored plan is refused rather than half-read, and refresh repairs it.
"""

from datetime import date

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.user import UserRole
from app.models.work_order import WorkOrder
from app.models.work_order_material import AllocationStatus
from app.schemas.work_order_plan_snapshot import WorkOrderPlanSnapshot
from app.services.audit_service import AuditService, AuditWriteError
from app.services.work_order_duplicate_service import capture_work_order_plan
from tests.api.test_work_order_duplicate import (
    COMPANY_A,
    COMPANY_B,
    add_operation,
    duplicate,
    headers_for,
    make_part,
    make_user,
    make_work_center,
    nests_of,
    operations_of,
    ties_of,
)
from tests.api.test_work_order_template_deleted_source import (
    plan_from_list,
    produced_plan,
    soft_delete_via_api,
)
from tests.api.test_work_order_templates import (
    BASE,
    build_brake_source,
    build_nest_source,
    created_work_order,
    saved,
    template_row,
    use_template,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


def refresh(client: TestClient, headers: dict, template_id: int, **body):
    return client.post(f"{BASE}/{template_id}/refresh", headers=headers, json=body)


def template_rows(db: Session, template_id: int, *, source: str = None) -> list:
    query = db.query(AuditLog).filter(
        AuditLog.resource_type == "work_order_template",
        AuditLog.resource_id == template_id,
    )
    rows = query.order_by(AuditLog.id).all()
    if source is not None:
        rows = [row for row in rows if (row.extra_data or {}).get("source") == source]
    return rows


def forget_plan(db: Session, template_id: int) -> None:
    """Put a template back in its pre-136 shape: the three snapshot columns NULL."""
    row = template_row(db, template_id)
    row.plan_snapshot = None
    row.plan_captured_at = None
    row.plan_snapshot_version = None
    db.commit()


def failing_required_audit(monkeypatch) -> None:
    def refuse(self, action, resource_type, **kwargs):
        raise AuditWriteError("simulated audit outage")

    monkeypatch.setattr(AuditService, "log_required", refuse)


# --------------------------------------------------------------------------- #
# 1. Edits to the source after the save never reach a use
# --------------------------------------------------------------------------- #
class TestTheStoredPlanDoesNotFollowTheSource:
    def test_editing_operations_nests_and_ties_after_the_save_changes_nothing_the_template_produces(
        self, client: TestClient, db_session: Session
    ):
        """The headline property. Fails against the pointer design (verified by mutation)."""
        admin = make_user(db_session)
        source = build_nest_source(db_session, runs=(3, 2))
        template_id = saved(client, headers_for(admin), source.work_order.id, "Frozen nest set")

        first = use_template(client, headers_for(admin), template_id)
        assert first.status_code == status.HTTP_201_CREATED, first.text
        expected = produced_plan(db_session, first)

        # Edit the SOURCE job every way the pointer design used to leak:
        source.nests[0].planned_runs = 9  # a nest re-run
        source.nests[1].is_deleted = True  # a nest removed
        for tie in ties_of(db_session, source.work_order):
            tie.status = AllocationStatus.CANCELLED  # material untied
        source.operations[0].setup_instructions = "changed after the save"
        source.work_order.special_instructions = "changed after the save"
        db_session.commit()
        add_operation(db_session, source.work_order, source.work_center, sequence=90, operation_number="90")

        # Non-vacuity: the edits really changed what a duplicate of the source produces.
        live = duplicate(client, headers_for(admin), source.work_order.id)
        assert live.status_code == status.HTTP_201_CREATED, live.text
        assert produced_plan(db_session, live) != expected, "the edits must have changed the live job"

        second = use_template(client, headers_for(admin), template_id)
        assert second.status_code == status.HTTP_201_CREATED, second.text
        assert produced_plan(db_session, second) == expected, "a template must not follow its source"

        draft = created_work_order(db_session, second)
        assert draft.special_instructions != "changed after the save"
        assert all(op.setup_instructions != "changed after the save" for op in operations_of(db_session, draft))
        assert len(nests_of(db_session, draft)) == 2
        assert len(ties_of(db_session, draft)) == 2

    def test_the_catalog_summary_does_not_move_either(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Brake set")
        before = plan_from_list(client, headers_for(admin), template_id)

        add_operation(db_session, source.work_order, source.work_center, sequence=30, operation_number="30")
        source.work_order.sequential_operations = True
        db_session.commit()

        after = plan_from_list(client, headers_for(admin), template_id)
        assert after == before
        assert after["operation_count"] == 2
        assert after["sequential_operations"] is False
        assert after["plan_stored"] is True
        assert after["plan_captured_at"] is not None

    def test_soft_deleting_the_source_changes_nothing_but_the_disclosure_flag(
        self, client: TestClient, db_session: Session
    ):
        admin = make_user(db_session, role=UserRole.ADMIN)
        source = build_nest_source(db_session, runs=(3, 2))
        template_id = saved(client, headers_for(admin), source.work_order.id, "Deleted-source set")
        control = use_template(client, headers_for(admin), template_id)
        expected = produced_plan(db_session, control)

        soft_delete_via_api(client, headers_for(admin), source.work_order.id)

        plan = plan_from_list(client, headers_for(admin), template_id)
        assert plan["source_work_order_deleted"] is True
        assert plan["available"] is True
        response = use_template(client, headers_for(admin), template_id)
        assert response.status_code == status.HTTP_201_CREATED, response.text
        assert produced_plan(db_session, response) == expected

    def test_a_part_retired_after_the_save_still_refuses_because_master_data_is_live(
        self, client: TestClient, db_session: Session
    ):
        """Only the source JOB is frozen. The produced part is re-checked at use time."""
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Retired later")

        source.part.is_deleted = True
        db_session.commit()

        response = use_template(client, headers_for(admin), template_id)
        assert response.status_code == status.HTTP_409_CONFLICT, response.text
        assert source.part.part_number in response.json()["detail"]


# --------------------------------------------------------------------------- #
# 2. One engine: a template build IS a duplicate of the job as captured
# --------------------------------------------------------------------------- #
class TestOneEngine:
    @pytest.mark.parametrize("shape", ["nest", "brake"])
    def test_a_template_use_matches_a_duplicate_of_the_unchanged_source(
        self, client: TestClient, db_session: Session, shape: str
    ):
        admin = make_user(db_session)
        source = build_nest_source(db_session, runs=(3, 2)) if shape == "nest" else build_brake_source(db_session)
        template_id = saved(client, headers_for(admin), source.work_order.id, f"Engine {shape}")
        quantity = 5 if shape == "nest" else 20

        via_template = use_template(client, headers_for(admin), template_id, quantity_ordered=quantity)
        via_duplicate = duplicate(client, headers_for(admin), source.work_order.id, quantity=quantity)
        assert via_template.status_code == via_duplicate.status_code == status.HTTP_201_CREATED

        assert produced_plan(db_session, via_template) == produced_plan(db_session, via_duplicate)
        assert via_template.json()["skipped_operations"] == via_duplicate.json()["skipped_operations"]
        assert (
            via_template.json()["skipped_material_allocations"] == via_duplicate.json()["skipped_material_allocations"]
        )

    @pytest.mark.unit
    def test_the_snapshot_round_trips_through_json_exactly(self, db_session: Session):
        source = build_nest_source(db_session, runs=(3, 2), customer_name="ACME")
        plan = capture_work_order_plan(db_session, source=source.work_order, company_id=COMPANY_A)

        stored = plan.model_dump(mode="json")
        assert WorkOrderPlanSnapshot.model_validate(stored) == plan
        # Nothing from the production record rides along.
        assert "quantity_complete" not in stored
        assert all("status" not in operation for operation in stored["operations"])
        assert all("completed_runs" not in nest for nest in stored["laser_nests"])
        assert all("qty_consumed" not in tie for tie in stored["material_ties"])


# --------------------------------------------------------------------------- #
# 3. Refresh
# --------------------------------------------------------------------------- #
class TestRefresh:
    def test_refresh_recaptures_the_current_source_and_writes_a_required_audit_row(
        self, client: TestClient, db_session: Session
    ):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Refresh me")
        before = plan_from_list(client, headers_for(admin), template_id)

        add_operation(db_session, source.work_order, source.work_center, sequence=30, operation_number="30")

        response = refresh(client, headers_for(admin), template_id, reason="added deburr step")
        assert response.status_code == status.HTTP_200_OK, response.text
        plan = response.json()["plan"]
        assert plan["operation_count"] == 3
        assert plan["plan_captured_at"] != before["plan_captured_at"]

        draft = created_work_order(db_session, use_template(client, headers_for(admin), template_id))
        assert len(operations_of(db_session, draft)) == 3

        [row] = template_rows(db_session, template_id, source="work_order_template_refresh")
        assert row.action in ("UPDATE", "update")
        assert row.extra_data["reason"] == "added deburr step"
        assert row.extra_data["source_work_order_id"] == source.work_order.id
        assert row.old_values["plan_operation_count"] == 2
        assert row.new_values["plan_operation_count"] == 3
        assert row.integrity_hash, "on the hash chain like every other row"

    def test_refresh_from_another_work_order_moves_the_source(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        original = build_brake_source(db_session, quantity=20.0)
        better = build_nest_source(db_session, runs=(4,))
        template_id = saved(client, headers_for(admin), original.work_order.id, "Repointed")

        response = refresh(client, headers_for(admin), template_id, work_order_id=better.work_order.id)
        assert response.status_code == status.HTTP_200_OK, response.text
        body = response.json()
        assert body["source_work_order_id"] == better.work_order.id
        assert body["plan"]["nest_count"] == 1
        assert body["plan"]["work_order_type"] == "laser_cutting"

        [row] = template_rows(db_session, template_id, source="work_order_template_refresh")
        assert row.extra_data["previous_source_work_order_id"] == original.work_order.id

    def test_refresh_is_rolled_back_and_503_when_the_audit_row_cannot_be_written(
        self, client: TestClient, db_session: Session, monkeypatch
    ):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        other = build_brake_source(db_session, quantity=7.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Audit outage")
        before_snapshot = dict(template_row(db_session, template_id).plan_snapshot)

        failing_required_audit(monkeypatch)
        response = refresh(client, headers_for(admin), template_id, work_order_id=other.work_order.id)
        assert response.status_code == 503, response.text

        db_session.expire_all()
        row = template_row(db_session, template_id)
        assert row.source_work_order_id == source.work_order.id
        assert row.plan_snapshot == before_snapshot
        assert template_rows(db_session, template_id, source="work_order_template_refresh") == []

    def test_refresh_from_a_soft_deleted_work_order_is_404(self, client: TestClient, db_session: Session):
        admin = make_user(db_session, role=UserRole.ADMIN)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Deleted refresh")
        soft_delete_via_api(client, headers_for(admin), source.work_order.id)

        # Default target = the current (now deleted) source.
        assert refresh(client, headers_for(admin), template_id).status_code == status.HTTP_404_NOT_FOUND
        # And the plan still works: the template keeps the plan it stored.
        assert use_template(client, headers_for(admin), template_id).status_code == status.HTTP_201_CREATED

    def test_refresh_from_another_companys_work_order_is_404(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        foreign = build_brake_source(db_session, company_id=COMPANY_B, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Tenant fence")

        response = refresh(client, headers_for(admin), template_id, work_order_id=foreign.work_order.id)
        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert template_row(db_session, template_id).source_work_order_id == source.work_order.id

    def test_another_companys_template_cannot_be_refreshed(self, client: TestClient, db_session: Session):
        admin_a = make_user(db_session)
        admin_b = make_user(db_session, company_id=COMPANY_B)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin_a), source.work_order.id, "Not yours")

        assert refresh(client, headers_for(admin_b), template_id).status_code == status.HTTP_404_NOT_FOUND

    def test_a_stale_expected_capture_time_is_409_and_changes_nothing(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "CAS")
        captured_at = plan_from_list(client, headers_for(admin), template_id)["plan_captured_at"]

        # The current value is accepted...
        ok = refresh(client, headers_for(admin), template_id, expected_plan_captured_at=captured_at)
        assert ok.status_code == status.HTTP_200_OK, ok.text
        # ...and the now-stale one is refused.
        stale = refresh(client, headers_for(admin), template_id, expected_plan_captured_at=captured_at)
        assert stale.status_code == status.HTTP_409_CONFLICT, stale.text
        assert len(template_rows(db_session, template_id, source="work_order_template_refresh")) == 1

    @pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.VIEWER])
    def test_refresh_keeps_the_template_role_gate(self, client: TestClient, db_session: Session, role: UserRole):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, f"Gate {role.value}")

        other = make_user(db_session, role=role)
        assert refresh(client, headers_for(other), template_id).status_code == status.HTTP_403_FORBIDDEN


# --------------------------------------------------------------------------- #
# 4. Lazy backfill of a pre-136 template
# --------------------------------------------------------------------------- #
class TestLegacyBackfill:
    def test_the_first_read_captures_and_audits_and_the_second_does_nothing(
        self, client: TestClient, db_session: Session
    ):
        admin = make_user(db_session)
        source = build_nest_source(db_session, runs=(3, 2))
        template_id = saved(client, headers_for(admin), source.work_order.id, "Legacy")
        forget_plan(db_session, template_id)

        plan = plan_from_list(client, headers_for(admin), template_id)
        assert plan["plan_stored"] is True
        assert plan["nest_count"] == 2

        db_session.expire_all()
        row = template_row(db_session, template_id)
        assert row.plan_snapshot is not None
        assert row.plan_snapshot_version == 1
        [audit_row] = template_rows(db_session, template_id, source="work_order_template_plan_backfill")
        assert audit_row.extra_data["source_work_order_id"] == source.work_order.id
        assert audit_row.new_values["plan_snapshot_version"] == 1

        # Idempotent: a second read writes nothing.
        client.get(f"{BASE}/{template_id}", headers=headers_for(admin))
        assert len(template_rows(db_session, template_id, source="work_order_template_plan_backfill")) == 1

        # And from now on the template no longer follows its source.
        source.nests[1].is_deleted = True
        db_session.commit()
        assert plan_from_list(client, headers_for(admin), template_id)["nest_count"] == 2

    def test_a_first_use_backfills_inside_the_use_transaction(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Legacy use")
        forget_plan(db_session, template_id)

        response = use_template(client, headers_for(admin), template_id)
        assert response.status_code == status.HTTP_201_CREATED, response.text
        assert len(operations_of(db_session, created_work_order(db_session, response))) == 2

        db_session.expire_all()
        assert template_row(db_session, template_id).plan_snapshot is not None
        assert len(template_rows(db_session, template_id, source="work_order_template_plan_backfill")) == 1

    def test_a_legacy_template_over_a_deleted_source_is_backfilled_through_the_tombstone(
        self, client: TestClient, db_session: Session
    ):
        """Pre-136 templates already worked over a tombstone; the backfill keeps that."""
        admin = make_user(db_session, role=UserRole.ADMIN)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Legacy tombstone")
        forget_plan(db_session, template_id)
        source.work_order.soft_delete(admin.id)
        db_session.commit()

        response = use_template(client, headers_for(admin), template_id)
        assert response.status_code == status.HTTP_201_CREATED, response.text
        [audit_row] = template_rows(db_session, template_id, source="work_order_template_plan_backfill")
        assert audit_row.extra_data["source_work_order_deleted"] is True

    def test_a_backfill_whose_audit_row_fails_creates_nothing_on_use(
        self, client: TestClient, db_session: Session, monkeypatch
    ):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Legacy outage")
        forget_plan(db_session, template_id)
        work_orders_before = db_session.query(WorkOrder).count()

        failing_required_audit(monkeypatch)
        response = use_template(client, headers_for(admin), template_id)
        assert response.status_code == 503, response.text

        db_session.expire_all()
        assert db_session.query(WorkOrder).count() == work_orders_before
        assert template_row(db_session, template_id).plan_snapshot is None

    def test_a_backfill_whose_audit_row_fails_still_serves_the_read(
        self, client: TestClient, db_session: Session, monkeypatch
    ):
        """A GET must not 500 because a one-time capture could not be recorded."""
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Legacy read outage")
        forget_plan(db_session, template_id)

        failing_required_audit(monkeypatch)
        plan = plan_from_list(client, headers_for(admin), template_id)
        assert plan["available"] is True
        assert plan["plan_stored"] is False
        assert plan["operation_count"] == 2

        db_session.expire_all()
        assert template_row(db_session, template_id).plan_snapshot is None


# --------------------------------------------------------------------------- #
# 5. An unreadable stored plan is refused, never half-read
# --------------------------------------------------------------------------- #
class TestUnreadablePlan:
    def test_an_unknown_schema_version_is_unavailable_and_refresh_repairs_it(
        self, client: TestClient, db_session: Session
    ):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "From the future")
        row = template_row(db_session, template_id)
        row.plan_snapshot = {**row.plan_snapshot, "schema_version": 99}
        db_session.commit()

        plan = plan_from_list(client, headers_for(admin), template_id)
        assert plan["available"] is False
        assert plan["unavailable_reason"] == "plan_snapshot_unreadable"

        refused = use_template(client, headers_for(admin), template_id)
        assert refused.status_code == status.HTTP_409_CONFLICT, refused.text

        repaired = refresh(client, headers_for(admin), template_id)
        assert repaired.status_code == status.HTTP_200_OK, repaired.text
        assert repaired.json()["plan"]["available"] is True
        [audit_row] = template_rows(db_session, template_id, source="work_order_template_refresh")
        assert audit_row.extra_data["previous_plan_unreadable"] is True
        assert use_template(client, headers_for(admin), template_id).status_code == status.HTTP_201_CREATED


# --------------------------------------------------------------------------- #
# 6. Build refuses captured master-data ids that no longer resolve
# --------------------------------------------------------------------------- #
class TestStaleMasterDataIsRefused:
    """A stored plan can outlive the rows it names. Build checks them before writing."""

    def _assert_refused_with_nothing_written(self, db_session: Session, response, *needles: str):
        assert response.status_code == status.HTTP_409_CONFLICT, response.text
        detail = response.json()["detail"]
        for needle in needles:
            assert needle in detail, detail
        return detail

    def test_a_work_center_deactivated_after_the_save_refuses_and_says_refresh(
        self, client: TestClient, db_session: Session
    ):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Inactive WC")
        before = db_session.query(WorkOrder).count()

        source.work_center.is_active = False
        db_session.commit()

        detail = self._assert_refused_with_nothing_written(
            db_session,
            use_template(client, headers_for(admin), template_id),
            f"work center '{source.work_center.name}' is inactive",
            "template 'Inactive WC'",
            "Refresh the template",
        )
        assert "duplicate" not in detail.lower()
        assert db_session.query(WorkOrder).count() == before

    def test_a_deleted_nest_drawing_refuses_naming_the_nest(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = build_nest_source(db_session, runs=(3, 2))
        template_id = saved(client, headers_for(admin), source.work_order.id, "Lost drawing")
        before = db_session.query(WorkOrder).count()

        # Detach from the source nests, then physically delete the document -- the path
        # the document delete guard allows, since it cannot see a stored plan.
        for nest in source.nests:
            nest.document_id = None
        db_session.commit()
        db_session.delete(source.document)
        db_session.commit()

        label = source.nests[0].cnc_number or source.nests[0].nest_name
        self._assert_refused_with_nothing_written(
            db_session,
            use_template(client, headers_for(admin), template_id),
            f"the drawing for nest {label} no longer exists",
            "Refresh the template",
        )
        assert db_session.query(WorkOrder).count() == before

    def test_a_deleted_component_part_refuses(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        component = make_part(db_session, part_type="purchased")
        source.operations[0].component_part_id = component.id
        db_session.commit()
        template_id = saved(client, headers_for(admin), source.work_order.id, "Gone component")

        component.is_deleted = True
        db_session.commit()

        self._assert_refused_with_nothing_written(
            db_session,
            use_template(client, headers_for(admin), template_id),
            f"component part {component.part_number} has been deleted",
        )

    def test_a_foreign_tenant_work_center_in_a_plan_is_refused(self, client: TestClient, db_session: Session):
        """A legacy cross-tenant row must not be copied into a new job (invariant 1)."""
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Cross tenant")
        foreign = make_work_center(db_session, company_id=COMPANY_B)

        row = template_row(db_session, template_id)
        snapshot = dict(row.plan_snapshot)
        snapshot["operations"] = [{**op, "work_center_id": foreign.id} for op in snapshot["operations"]]
        row.plan_snapshot = snapshot
        db_session.commit()

        detail = self._assert_refused_with_nothing_written(
            db_session,
            use_template(client, headers_for(admin), template_id),
            f"work center id {foreign.id} no longer exists",
        )
        assert foreign.name not in detail, "never name another company's row"

    def test_refresh_after_the_fix_makes_the_template_usable_again(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Fix then refresh")
        source.work_center.is_active = False
        db_session.commit()
        assert use_template(client, headers_for(admin), template_id).status_code == status.HTTP_409_CONFLICT

        replacement = make_work_center(db_session, wc_type="press_brake")
        for operation in source.operations:
            operation.work_center_id = replacement.id
        db_session.commit()
        assert refresh(client, headers_for(admin), template_id).status_code == status.HTTP_200_OK
        assert use_template(client, headers_for(admin), template_id).status_code == status.HTTP_201_CREATED

    def test_a_plain_duplicate_of_a_live_source_with_an_inactive_work_center_is_refused_too(
        self, client: TestClient, db_session: Session
    ):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        source.work_center.is_active = False
        db_session.commit()
        before = db_session.query(WorkOrder).count()

        detail = self._assert_refused_with_nothing_written(
            db_session,
            duplicate(client, headers_for(admin), source.work_order.id),
            f"Cannot duplicate work order {source.work_order.work_order_number}",
            f"work center '{source.work_center.name}' is inactive",
        )
        assert "template" not in detail.lower()
        assert db_session.query(WorkOrder).count() == before

    def test_a_plain_duplicate_with_a_missing_drawing_is_refused(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = build_nest_source(db_session, runs=(3,))
        # A dangling reference on a live source (only possible where the FK is not enforced,
        # e.g. SQLite or a pre-FK row): refuse rather than copy it.
        source.nests[0].document_id = 987654
        db_session.commit()

        self._assert_refused_with_nothing_written(
            db_session,
            duplicate(client, headers_for(admin), source.work_order.id),
            "no longer exists",
        )


# --------------------------------------------------------------------------- #
# 7. The backfill never overwrites a concurrent refresh; CAS vs unstored plans
# --------------------------------------------------------------------------- #
class TestBackfillRaceAndCasOnLegacyRows:
    def test_ensure_rechecks_the_locked_row_and_writes_nothing_when_a_plan_appeared(
        self, client: TestClient, db_session: Session
    ):
        """The stale-in-memory branch: another writer stored a plan after this row was loaded."""
        from sqlalchemy.orm.attributes import set_committed_value

        from app.services import work_order_template_service as templates

        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        other = build_nest_source(db_session, runs=(4,))
        template_id = saved(client, headers_for(admin), source.work_order.id, "Race")
        # The "concurrent refresh" landed: plan captured from ANOTHER work order.
        assert refresh(client, headers_for(admin), template_id, work_order_id=other.work_order.id).status_code == 200

        db_session.expire_all()
        template = template_row(db_session, template_id)
        stored_snapshot = dict(template.plan_snapshot)
        # This request's in-memory copy is stale: it still thinks the plan is NULL and the
        # source is the old job.
        set_committed_value(template, "plan_snapshot", None)
        set_committed_value(template, "source_work_order_id", source.work_order.id)
        rows_before = len(template_rows(db_session, template_id))

        plan = templates.ensure_plan_snapshot(
            db_session, template=template, company_id=COMPANY_A, audit=AuditService(db_session, admin)
        )
        db_session.commit()

        assert plan is not None and plan.source_work_order_id == other.work_order.id, "the refresh's plan wins"
        db_session.expire_all()
        row = template_row(db_session, template_id)
        assert row.plan_snapshot == stored_snapshot
        assert row.source_work_order_id == other.work_order.id
        assert len(template_rows(db_session, template_id)) == rows_before, "no backfill audit row"

    def test_the_backfill_captures_from_the_rows_current_source(self, client: TestClient, db_session: Session):
        from sqlalchemy.orm.attributes import set_committed_value

        from app.services import work_order_template_service as templates

        admin = make_user(db_session)
        old = build_brake_source(db_session, quantity=20.0)
        current = build_nest_source(db_session, runs=(2,))
        template_id = saved(client, headers_for(admin), old.work_order.id, "Moved source")
        forget_plan(db_session, template_id)
        row = template_row(db_session, template_id)
        row.source_work_order_id = current.work_order.id
        db_session.commit()

        template = template_row(db_session, template_id)
        set_committed_value(template, "source_work_order_id", old.work_order.id)  # stale in memory
        plan = templates.ensure_plan_snapshot(
            db_session, template=template, company_id=COMPANY_A, audit=AuditService(db_session, admin)
        )
        db_session.commit()
        assert plan.source_work_order_id == current.work_order.id

    def test_an_unstored_plan_reports_no_capture_time_and_refresh_ignores_the_guard(
        self, client: TestClient, db_session: Session, monkeypatch
    ):
        admin = make_user(db_session)
        source = build_brake_source(db_session, quantity=20.0)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Legacy CAS")
        forget_plan(db_session, template_id)

        # Force the read-time backfill to fail, so the summary is of an in-memory capture.
        failing_required_audit(monkeypatch)
        plan = plan_from_list(client, headers_for(admin), template_id)
        assert plan["plan_stored"] is False
        assert plan["plan_captured_at"] is None
        assert plan["plan_snapshot_version"] is None
        monkeypatch.undo()

        # Whatever guard a client sends, a NULL stored capture time is not compared.
        response = refresh(client, headers_for(admin), template_id, expected_plan_captured_at="2026-11-30T15:14:00Z")
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json()["plan"]["plan_stored"] is True


# --------------------------------------------------------------------------- #
# 8. A template never carries the last run's order references (owner 2026-11-30)
# --------------------------------------------------------------------------- #
ORDER_FIELDS = {"customer_po": "PO-77812", "po_line_item": "3", "po_date": date(2026, 10, 1), "sales_order_id": 4412}


def _source_with_an_order(db_session: Session):
    source = build_brake_source(db_session, quantity=20.0, customer_name="Miratech", **ORDER_FIELDS)
    for name, value in ORDER_FIELDS.items():
        assert getattr(source.work_order, name) == value
    return source


class TestTemplatesDoNotCarryTheLastRunsOrder:
    def test_a_template_use_clears_the_po_fields_and_keeps_the_customer(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = _source_with_an_order(db_session)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Per-customer set")

        response = use_template(client, headers_for(admin), template_id)
        assert response.status_code == status.HTTP_201_CREATED, response.text
        draft = created_work_order(db_session, response)
        for name in ORDER_FIELDS:
            assert getattr(draft, name) is None, name
        assert draft.customer_name == "Miratech"

    def test_save_refresh_and_backfill_all_store_them_null(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = _source_with_an_order(db_session)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Stored clean")

        def stored() -> dict:
            db_session.expire_all()
            return template_row(db_session, template_id).plan_snapshot

        for name in ORDER_FIELDS:
            assert stored()[name] is None, f"save stored {name}"
        assert stored()["customer_name"] == "Miratech"

        assert refresh(client, headers_for(admin), template_id).status_code == status.HTTP_200_OK
        for name in ORDER_FIELDS:
            assert stored()[name] is None, f"refresh stored {name}"

        forget_plan(db_session, template_id)
        plan_from_list(client, headers_for(admin), template_id)  # first read -> backfill
        snapshot = stored()
        assert snapshot is not None
        for name in ORDER_FIELDS:
            assert snapshot[name] is None, f"backfill stored {name}"
        assert snapshot["customer_name"] == "Miratech"

    def test_a_stored_snapshot_that_still_holds_them_does_not_leak_them(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = _source_with_an_order(db_session)
        template_id = saved(client, headers_for(admin), source.work_order.id, "Belt and braces")
        row = template_row(db_session, template_id)
        row.plan_snapshot = {
            **row.plan_snapshot,
            "customer_po": "PO-LEAK",
            "po_line_item": "9",
            "po_date": "2026-10-01",
            "sales_order_id": 1,
        }
        db_session.commit()

        draft = created_work_order(db_session, use_template(client, headers_for(admin), template_id))
        for name in ORDER_FIELDS:
            assert getattr(draft, name) is None, name

    def test_a_plain_duplicate_still_copies_them(self, client: TestClient, db_session: Session):
        admin = make_user(db_session)
        source = _source_with_an_order(db_session)

        response = duplicate(client, headers_for(admin), source.work_order.id, quantity=20)
        assert response.status_code == status.HTTP_201_CREATED, response.text
        draft = created_work_order(db_session, response)
        for name, value in ORDER_FIELDS.items():
            assert getattr(draft, name) == value, name
        assert draft.customer_name == "Miratech"
