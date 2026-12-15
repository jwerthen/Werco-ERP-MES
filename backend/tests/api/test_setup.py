import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.bom import BOM, BOMItem
from app.models.part import Part
from app.models.routing import Routing, RoutingOperation
from app.models.work_center import WorkCenter


@pytest.mark.api
@pytest.mark.requires_db
class TestSetupHealth:
    def test_setup_health_returns_onboarding_steps(
        self,
        client: TestClient,
        auth_headers: dict,
    ):
        response = client.get("/api/v1/setup/health", headers=auth_headers)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()

        assert data["progress"] == 29
        assert data["counts"]["employees"] == 1
        assert data["counts"]["work_centers"] == 0

        steps = {step["key"]: step for step in data["steps"]}
        assert steps["employees"]["status"] == "complete"
        assert steps["work_centers"]["status"] == "missing"
        assert steps["parts"]["href"] == "/import-center?type=parts"

    def test_setup_health_excludes_bom_components_from_missing_routing_count(
        self,
        client: TestClient,
        auth_headers: dict,
        db_session: Session,
    ):
        assembly = Part(
            part_number="ASM-SETUP-001",
            name="Setup Assembly",
            part_type="assembly",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        component = Part(
            part_number="MFG-COMP-001",
            name="Manufactured Component",
            part_type="manufactured",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        db_session.add_all([assembly, component])
        db_session.flush()

        bom = BOM(
            part_id=assembly.id,
            revision="A",
            status="released",
            is_active=True,
            company_id=1,
        )
        db_session.add(bom)
        db_session.flush()
        db_session.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=10,
                quantity=1,
                item_type="make",
                line_type="component",
                company_id=1,
            )
        )
        db_session.commit()

        response = client.get("/api/v1/setup/health", headers=auth_headers)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        issues = {issue["key"]: issue for issue in data["issues"]}

        assert "assemblies_without_bom" not in issues
        assert issues["top_level_parts_without_routing"]["count"] == 1

    def test_part_readiness_explains_missing_and_draft_master_data(
        self,
        client: TestClient,
        auth_headers: dict,
        db_session: Session,
    ):
        part = Part(
            part_number="ASM-READY-001",
            name="Readiness Assembly",
            part_type="assembly",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        component = Part(
            part_number="BUY-READY-001",
            name="Readiness Component",
            part_type="purchased",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        work_center = WorkCenter(
            code="WC-READY",
            name="Ready Work Center",
            work_center_type="machining",
            is_active=True,
            company_id=1,
        )
        db_session.add_all([part, component, work_center])
        db_session.flush()

        bom = BOM(
            part_id=part.id,
            revision="A",
            status="draft",
            is_active=True,
            company_id=1,
        )
        routing = Routing(
            part_id=part.id,
            revision="A",
            status="draft",
            is_active=True,
            company_id=1,
        )
        db_session.add_all([bom, routing])
        db_session.flush()
        db_session.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=10,
                quantity=1,
                item_type="buy",
                line_type="component",
                company_id=1,
            )
        )
        db_session.commit()

        response = client.get(f"/api/v1/setup/readiness/part/{part.id}", headers=auth_headers)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()

        assert data["ready"] is True
        assert data["checks"]["routing"] == "draft"
        assert data["checks"]["bom"] == "draft"
        assert "Routing exists but is draft." in data["warnings"]
        assert "BOM exists but is draft." in data["warnings"]

    def test_part_readiness_allows_assembly_with_component_routing(
        self,
        client: TestClient,
        auth_headers: dict,
        db_session: Session,
    ):
        assembly = Part(
            part_number="ASM-READY-COMP-001",
            name="Readiness Component Routed Assembly",
            part_type="assembly",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        component = Part(
            part_number="CMP-READY-COMP-001",
            name="Readiness Routed Component",
            part_type="manufactured",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        work_center = WorkCenter(
            code="WC-READY-COMP",
            name="Ready Component Work Center",
            work_center_type="machining",
            is_active=True,
            company_id=1,
        )
        db_session.add_all([assembly, component, work_center])
        db_session.flush()

        bom = BOM(
            part_id=assembly.id,
            revision="A",
            status="released",
            is_active=True,
            company_id=1,
        )
        routing = Routing(
            part_id=component.id,
            revision="A",
            status="released",
            is_active=True,
            company_id=1,
        )
        db_session.add_all([bom, routing])
        db_session.flush()
        db_session.add_all(
            [
                BOMItem(
                    bom_id=bom.id,
                    component_part_id=component.id,
                    item_number=10,
                    quantity=1,
                    item_type="make",
                    line_type="component",
                    company_id=1,
                ),
                RoutingOperation(
                    routing_id=routing.id,
                    sequence=10,
                    operation_number="Op 10",
                    name="Machine Component",
                    work_center_id=work_center.id,
                    is_active=True,
                    company_id=1,
                ),
            ]
        )
        db_session.commit()

        response = client.get(f"/api/v1/setup/readiness/part/{assembly.id}", headers=auth_headers)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["ready"] is True
        assert data["checks"]["routing"] == "component_routings_ready"
        assert data["checks"]["bom"] == "ready"
        assert data["blockers"] == []

    def test_part_readiness_allows_manufactured_part_with_bom_component_routing(
        self,
        client: TestClient,
        auth_headers: dict,
        db_session: Session,
    ):
        parent = Part(
            part_number="MFG-READY-BOM-001",
            name="Readiness Manufactured BOM Parent",
            part_type="manufactured",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        component = Part(
            part_number="CMP-READY-BOM-001",
            name="Readiness Manufactured BOM Component",
            part_type="manufactured",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        work_center = WorkCenter(
            code="WC-READY-BOM",
            name="Ready BOM Work Center",
            work_center_type="machining",
            is_active=True,
            company_id=1,
        )
        db_session.add_all([parent, component, work_center])
        db_session.flush()

        bom = BOM(part_id=parent.id, revision="A", status="released", is_active=True, company_id=1)
        routing = Routing(part_id=component.id, revision="A", status="released", is_active=True, company_id=1)
        db_session.add_all([bom, routing])
        db_session.flush()
        db_session.add_all(
            [
                BOMItem(
                    bom_id=bom.id,
                    component_part_id=component.id,
                    item_number=10,
                    quantity=1,
                    item_type="make",
                    line_type="component",
                    company_id=1,
                ),
                RoutingOperation(
                    routing_id=routing.id,
                    sequence=10,
                    operation_number="Op 10",
                    name="Machine Component",
                    work_center_id=work_center.id,
                    is_active=True,
                    company_id=1,
                ),
            ]
        )
        db_session.commit()

        response = client.get(f"/api/v1/setup/readiness/part/{parent.id}", headers=auth_headers)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["ready"] is True
        assert data["checks"]["routing"] == "component_routings_ready"
        assert data["checks"]["bom"] == "ready"
        assert data["blockers"] == []


@pytest.mark.api
@pytest.mark.requires_db
class TestSetupIgnoresDeletedWorkOrders:
    """A deleted work order is a tombstone: neither setup count may report it as work."""

    def _part_with_work_orders(self, db_session: Session) -> Part:
        from app.models.work_order import WorkOrder, WorkOrderStatus

        part = Part(
            part_number="ASM-DELETED-WO-001",
            name="Part With Deleted Work Order",
            part_type="assembly",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        db_session.add(part)
        db_session.flush()
        deleted = WorkOrder(
            work_order_number="WO-SETUP-DELETED-1",
            part_id=part.id,
            quantity_ordered=1,
            status=WorkOrderStatus.DRAFT,
            company_id=1,
        )
        db_session.add(deleted)
        db_session.flush()
        deleted.soft_delete(1)
        db_session.commit()
        return part

    def test_part_readiness_does_not_count_a_deleted_draft_as_open(
        self, client: TestClient, auth_headers: dict, db_session: Session
    ):
        part = self._part_with_work_orders(db_session)

        response = client.get(f"/api/v1/setup/readiness/part/{part.id}", headers=auth_headers)

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["checks"]["open_work_orders"] == "none"
        assert not any("open work order" in warning for warning in data["warnings"])

    def test_part_readiness_still_counts_a_live_open_work_order(
        self, client: TestClient, auth_headers: dict, db_session: Session
    ):
        from app.models.work_order import WorkOrder, WorkOrderStatus

        part = self._part_with_work_orders(db_session)
        db_session.add(
            WorkOrder(
                work_order_number="WO-SETUP-LIVE-1",
                part_id=part.id,
                quantity_ordered=1,
                status=WorkOrderStatus.RELEASED,
                company_id=1,
            )
        )
        db_session.commit()

        response = client.get(f"/api/v1/setup/readiness/part/{part.id}", headers=auth_headers)

        data = response.json()
        assert data["checks"]["open_work_orders"] == "present"
        assert "1 open work order(s) already exist for this part." in data["warnings"]

    def test_setup_health_work_order_count_skips_deleted(
        self, client: TestClient, auth_headers: dict, db_session: Session
    ):
        self._part_with_work_orders(db_session)

        response = client.get("/api/v1/setup/health", headers=auth_headers)

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["counts"]["work_orders"] == 0
