"""Wave 3 slice W3.1 master-data guardrail API doors."""

import io
import zipfile

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.endpoints.bom import add_bom_item, bulk_tag_bom_items, create_bom, update_bom_item
from app.api.endpoints.materials import _material_candidates
from app.api.endpoints.work_orders import _find_laser_work_center
from app.core.security import create_access_token
from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.laser_thickness_route import LaserThicknessRoute
from app.models.part import Part
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrderOperation
from app.schemas.bom import BOMCreate, BOMItemCreate, BOMItemUpdate
from app.schemas.master_data_guardrails import BomBulkTagRequest
from app.services.audit_service import AuditService
from app.services.part_where_used import live_where_used_parent_numbers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

COMPANY_A = 1
COMPANY_B = 2
FIXTURE_PASSWORD_HASH = "$2b$12$abcdefghijklmnopqrstuv"
_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def _company(db: Session, company_id: int) -> Company:
    company = db.query(Company).filter(Company.id == company_id).first()
    if not company:
        company = Company(id=company_id, name=f"Company {company_id}", slug=f"company-{company_id}", is_active=True)
        db.add(company)
        db.commit()
    return company


def _user(db: Session, *, role: UserRole = UserRole.ADMIN, company_id: int = COMPANY_A) -> User:
    _company(db, company_id)
    n = _next()
    user = User(
        email=f"guard-{n}@co{company_id}.test",
        employee_id=f"GD-{n:05d}",
        first_name="Guard",
        last_name=f"C{company_id}",
        hashed_password=FIXTURE_PASSWORD_HASH,
        role=role,
        is_active=True,
        is_superuser=False,
        company_id=company_id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _headers(user: User) -> dict:
    token = create_access_token(subject=user.id, company_id=user.company_id)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def _part(db: Session, *, number: str, name: str, part_type: str = "raw_material", company_id: int = COMPANY_A) -> Part:
    _company(db, company_id)
    part = Part(
        part_number=number,
        name=name,
        description=name,
        part_type=part_type,
        unit_of_measure="each",
        is_active=True,
        status="active",
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def test_sku_match_and_near_duplicates_are_tenant_scoped(db_session: Session, client: TestClient):
    admin = _user(db_session)
    _part(db_session, number="HW-001", name="Rivet", part_type="hardware")
    _part(db_session, number="HW-001", name="Foreign rivet", part_type="hardware", company_id=COMPANY_B)
    headers = _headers(admin)

    matched = client.get("/api/v1/materials/sku-match", params={"q": "HW001"}, headers=headers)
    assert matched.status_code == 200
    numbers = [row["part_number"] for row in matched.json()["matches"]]
    assert numbers == ["HW-001"]

    warned = client.get(
        "/api/v1/materials/near-duplicates",
        params={"part_number": "HW001", "name": "Rivet"},
        headers=headers,
    )
    assert warned.status_code == 200
    assert warned.json()["matches"][0]["part_number"] == "HW-001"


def test_sku_builder_suggests_without_writing(db_session: Session, client: TestClient):
    admin = _user(db_session, role=UserRole.MANAGER)
    headers = _headers(admin)
    response = client.post(
        "/api/v1/materials/sku-builder",
        json={"stock_form": "sheet", "alloy": "A36", "thickness": "0.250", "width": "48", "length": "96"},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["part_number"] == "0.250-48X96-A36"
    assert db_session.query(Part).filter(Part.part_number == "0.250-48X96-A36").first() is None

    decimal = client.post(
        "/api/v1/materials/sku-builder",
        json={"stock_form": "sheet", "alloy": "A36", "thickness": "0.250", "width": "48.5", "length": "96.0"},
        headers=headers,
    )
    assert decimal.status_code == 200
    assert decimal.json()["part_number"] == "0.250-48.5X96-A36"


def test_deactivate_requires_where_used_acknowledgement(db_session: Session, client: TestClient):
    admin = _user(db_session)
    parent = _part(db_session, number="ASM-100", name="Assembly", part_type="assembly")
    child = _part(db_session, number="HW-777", name="Clip", part_type="hardware")
    bom = BOM(part_id=parent.id, revision="A", status="draft", company_id=COMPANY_A, is_active=True)
    db_session.add(bom)
    db_session.commit()
    db_session.refresh(bom)
    db_session.add(
        BOMItem(
            bom_id=bom.id,
            component_part_id=child.id,
            item_number=10,
            quantity=1,
            item_type="buy",
            company_id=COMPANY_A,
        )
    )
    db_session.commit()
    headers = _headers(admin)

    refused = client.post(
        f"/api/v1/parts/{child.id}/deactivate",
        json={"reason": "Superseded"},
        headers=headers,
    )
    assert refused.status_code == 409
    assert "ASM-100" in refused.json()["detail"]

    accepted = client.post(
        f"/api/v1/parts/{child.id}/deactivate",
        json={"reason": "Superseded", "acknowledge_where_used": True},
        headers=headers,
    )
    assert accepted.status_code == 200
    assert accepted.json()["is_active"] is False


def test_bom_bulk_tag_is_draft_only_and_tenant_scoped(db_session: Session, client: TestClient):
    admin = _user(db_session)
    parent = _part(db_session, number="ASM-200", name="Weldment", part_type="assembly")
    child = _part(db_session, number="HW-888", name="Bolt", part_type="hardware")
    bom = BOM(part_id=parent.id, revision="A", status="draft", company_id=COMPANY_A, is_active=True)
    db_session.add(bom)
    db_session.commit()
    db_session.refresh(bom)
    item = BOMItem(
        bom_id=bom.id,
        component_part_id=child.id,
        item_number=10,
        quantity=1,
        item_type="buy",
        company_id=COMPANY_A,
    )
    db_session.add(item)
    db_session.commit()
    db_session.refresh(item)
    headers = _headers(admin)

    tagged = client.post(
        f"/api/v1/bom/{bom.id}/items/bulk-tag",
        json={"item_ids": [item.id], "tags": "kit, paint", "mode": "add"},
        headers=headers,
    )
    assert tagged.status_code == 200
    assert tagged.json()["updated_count"] == 1
    assert tagged.json()["items"][0]["tags"] == "KIT,PAINT"

    eight = ",".join(letter * 32 for letter in "ABCDEFGH")
    long_tags = client.post(
        f"/api/v1/bom/{bom.id}/items/bulk-tag",
        json={"item_ids": [item.id], "tags": eight, "mode": "replace"},
        headers=headers,
    )
    assert long_tags.status_code == 200
    assert long_tags.json()["items"][0]["tags"] == eight
    assert len(eight) == 263

    spaced = ", ".join(letter * 32 for letter in "ABCDEFGH")
    assert len(spaced) == 270
    spaced_tags = client.post(
        f"/api/v1/bom/{bom.id}/items/bulk-tag",
        json={"item_ids": [item.id], "tags": spaced, "mode": "replace"},
        headers=headers,
    )
    assert spaced_tags.status_code == 200
    assert spaced_tags.json()["items"][0]["tags"] == eight
    assert len(spaced_tags.json()["items"][0]["tags"]) == 263

    too_long = ", ".join(letter * 32 for letter in "ABCDEFGHI")
    refused_long = client.post(
        f"/api/v1/bom/{bom.id}/items/bulk-tag",
        json={"item_ids": [item.id], "tags": too_long, "mode": "replace"},
        headers=headers,
    )
    assert refused_long.status_code == 422

    bom.status = "released"
    db_session.commit()
    frozen = client.post(
        f"/api/v1/bom/{bom.id}/items/bulk-tag",
        json={"item_ids": [item.id], "tags": "BRAKE", "mode": "add"},
        headers=headers,
    )
    assert frozen.status_code == 400


def test_bom_bulk_add_refuses_a_ninth_tag(db_session: Session, client: TestClient):
    admin = _user(db_session)
    parent = _part(db_session, number="ASM-201", name="Weldment 2", part_type="assembly")
    child = _part(db_session, number="HW-889", name="Nut", part_type="hardware")
    bom = BOM(part_id=parent.id, revision="A", status="draft", company_id=COMPANY_A, is_active=True)
    db_session.add(bom)
    db_session.commit()
    db_session.refresh(bom)
    item = BOMItem(
        bom_id=bom.id,
        component_part_id=child.id,
        item_number=10,
        quantity=1,
        item_type="buy",
        company_id=COMPANY_A,
        tags="AAAAAAA1,BBBBBBB2,CCCCCCC3,DDDDDDD4,EEEEEEE5,FFFFFFF6,GGGGGGG7,HHHHHHH8",
    )
    db_session.add(item)
    db_session.commit()
    db_session.refresh(item)
    refused = client.post(
        f"/api/v1/bom/{bom.id}/items/bulk-tag",
        json={"item_ids": [item.id], "tags": "IIIIIII9", "mode": "add"},
        headers=_headers(admin),
    )
    assert refused.status_code == 422
    db_session.refresh(item)
    assert item.tags.startswith("AAAAAAA1")


def test_laser_thickness_routes_are_admin_only_and_non_overlapping(db_session: Session, client: TestClient):
    admin = _user(db_session)
    manager = _user(db_session, role=UserRole.MANAGER)
    _company(db_session, COMPANY_A)
    laser = WorkCenter(
        code="LASER-1",
        name="Fiber Laser",
        work_center_type="laser",
        is_active=True,
        company_id=COMPANY_A,
    )
    db_session.add(laser)
    db_session.commit()
    db_session.refresh(laser)

    refused = client.post(
        "/api/v1/admin/settings/laser-thickness-routes",
        json={"min_thickness_in": 0, "max_thickness_in": 0.125, "work_center_id": laser.id},
        headers=_headers(manager),
    )
    assert refused.status_code == 403

    created = client.post(
        "/api/v1/admin/settings/laser-thickness-routes",
        json={"min_thickness_in": 0, "max_thickness_in": 0.125, "work_center_id": laser.id},
        headers=_headers(admin),
    )
    assert created.status_code == 201
    overlap = client.post(
        "/api/v1/admin/settings/laser-thickness-routes",
        json={"min_thickness_in": 0.1, "max_thickness_in": 0.25, "work_center_id": laser.id},
        headers=_headers(admin),
    )
    assert overlap.status_code == 409

    listed = client.get("/api/v1/admin/settings/laser-thickness-routes", headers=_headers(admin))
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    mill = WorkCenter(
        code="MILL-1",
        name="Assembly Station 1",
        work_center_type="assembly",
        is_active=True,
        company_id=COMPANY_A,
    )
    db_session.add(mill)
    db_session.commit()
    db_session.refresh(mill)
    refused_mill = client.post(
        "/api/v1/admin/settings/laser-thickness-routes",
        json={"min_thickness_in": 0.3, "max_thickness_in": 0.5, "work_center_id": mill.id},
        headers=_headers(admin),
    )
    assert refused_mill.status_code == 400
    assert "laser" in refused_mill.json()["detail"].lower()


def _cnc_zip(*names: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name in names:
            zf.writestr(name, "M30")
    return buf.getvalue()


def test_mixed_thickness_import_does_not_route_unmatched_nests(
    db_session: Session, client: TestClient, tmp_path, monkeypatch
):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    admin = _user(db_session)
    auto = WorkCenter(
        code="LASER-AUTO",
        name="Ermaksan Fiber Laser",
        work_center_type="laser",
        is_active=True,
        company_id=COMPANY_A,
    )
    routed = WorkCenter(
        code="LASER-THICK",
        name="Bystronic Laser",
        work_center_type="laser",
        is_active=True,
        company_id=COMPANY_A,
    )
    db_session.add_all([auto, routed])
    db_session.commit()
    db_session.refresh(auto)
    db_session.refresh(routed)
    db_session.add(
        LaserThicknessRoute(
            company_id=COMPANY_A,
            min_thickness_in=0.2,
            max_thickness_in=0.3,
            work_center_id=routed.id,
            is_active=True,
        )
    )
    db_session.commit()

    response = client.post(
        "/api/v1/work-orders/laser-nest-packages/standalone/import",
        headers=_headers(admin),
        data={"release": "true"},
        files={
            "file": (
                "nests.zip",
                io.BytesIO(
                    _cnc_zip(
                        "NEST-A_A36_0.25in_48x96.nc",
                        "NEST-B_A36_0.125in_48x96.nc",
                    )
                ),
                "application/zip",
            )
        },
    )
    assert response.status_code == 200, response.text
    child_id = response.json()["child_work_order"]["id"]
    ops = (
        db_session.query(WorkOrderOperation)
        .filter(WorkOrderOperation.work_order_id == child_id)
        .order_by(WorkOrderOperation.sequence)
        .all()
    )
    assert [op.work_center_id for op in ops] == [routed.id, auto.id]


def test_sku_builder_refuses_incomplete_sheet_and_inactive_candidates_can_be_hidden(
    db_session: Session, client: TestClient
):
    admin = _user(db_session, role=UserRole.MANAGER)
    live = _part(db_session, number="HW-LIVE", name="Live clip", part_type="hardware")
    retired = _part(db_session, number="HW-OLD", name="Retired clip", part_type="hardware")
    retired.is_active = False
    db_session.commit()

    refused = client.post(
        "/api/v1/materials/sku-builder",
        json={"stock_form": "sheet", "alloy": "A36"},
        headers=_headers(admin),
    )
    assert refused.status_code == 422
    assert "thickness" in refused.json()["detail"]

    hidden = _material_candidates(db_session, COMPANY_A, include_inactive=False)
    ids = {row.id for row in hidden}
    assert live.id in ids
    assert retired.id not in ids


def test_where_used_lists_a_parent_once_when_two_lines_share_it(db_session: Session, client: TestClient):
    admin = _user(db_session)
    parent = _part(db_session, number="ASM-300", name="Bracket", part_type="assembly")
    child = _part(db_session, number="HW-300", name="Clip", part_type="hardware")
    bom = BOM(part_id=parent.id, revision="A", status="draft", company_id=COMPANY_A, is_active=True)
    db_session.add(bom)
    db_session.commit()
    db_session.refresh(bom)
    db_session.add_all(
        [
            BOMItem(
                bom_id=bom.id,
                component_part_id=child.id,
                item_number=10,
                quantity=1,
                item_type="buy",
                company_id=COMPANY_A,
            ),
            BOMItem(
                bom_id=bom.id,
                component_part_id=child.id,
                item_number=20,
                quantity=2,
                item_type="buy",
                company_id=COMPANY_A,
            ),
        ]
    )
    db_session.commit()
    assert live_where_used_parent_numbers(db_session, COMPANY_A, child.id) == ["ASM-300"]

    refused = client.post(
        f"/api/v1/parts/{child.id}/deactivate",
        json={"reason": "Superseded"},
        headers=_headers(admin),
    )
    assert refused.status_code == 409
    assert refused.json()["detail"].count("ASM-300") == 1


def test_bom_tag_doors_refuse_bad_payloads_and_missing_rows(db_session: Session, client: TestClient):
    admin = _user(db_session)
    parent = _part(db_session, number="ASM-400", name="Frame", part_type="assembly")
    child = _part(db_session, number="HW-400", name="Bolt", part_type="hardware")
    headers = _headers(admin)

    created = client.post(
        "/api/v1/bom/",
        json={
            "part_id": parent.id,
            "revision": "A",
            "items": [
                {
                    "component_part_id": child.id,
                    "item_number": 10,
                    "quantity": 1,
                    "item_type": "buy",
                    "tags": "kit, paint",
                }
            ],
        },
        headers=headers,
    )
    assert created.status_code == 200, created.text
    bom_id = created.json()["id"]
    item_id = created.json()["items"][0]["id"]
    assert created.json()["items"][0]["tags"] == "KIT,PAINT"

    added = client.post(
        f"/api/v1/bom/{bom_id}/items",
        json={
            "component_part_id": child.id,
            "item_number": 20,
            "quantity": 1,
            "item_type": "buy",
            "tags": "brake",
        },
        headers=headers,
    )
    assert added.status_code == 200, added.text
    assert added.json()["tags"] == "BRAKE"

    updated = client.put(
        f"/api/v1/bom/items/{item_id}",
        json={"tags": "kit, paint, brake"},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["tags"] == "KIT,PAINT,BRAKE"

    missing_bom = client.post(
        "/api/v1/bom/999999/items/bulk-tag",
        json={"item_ids": [item_id], "tags": "KIT", "mode": "add"},
        headers=headers,
    )
    assert missing_bom.status_code == 404

    missing_line = client.post(
        f"/api/v1/bom/{bom_id}/items/bulk-tag",
        json={"item_ids": [999999], "tags": "KIT", "mode": "add"},
        headers=headers,
    )
    assert missing_line.status_code == 404

    blank = client.post(
        f"/api/v1/bom/{bom_id}/items/bulk-tag",
        json={"item_ids": [item_id], "tags": " , , ", "mode": "add"},
        headers=headers,
    )
    assert blank.status_code == 422

    bad_mode = client.post(
        f"/api/v1/bom/{bom_id}/items/bulk-tag",
        json={"item_ids": [item_id], "tags": "KIT", "mode": "swap"},
        headers=headers,
    )
    assert bad_mode.status_code == 422

    bad_create = client.post(
        "/api/v1/bom/",
        json={
            "part_id": parent.id,
            "revision": "B",
            "items": [
                {
                    "component_part_id": child.id,
                    "item_number": 10,
                    "quantity": 1,
                    "item_type": "buy",
                    "tags": "KIT!",
                }
            ],
        },
        headers=headers,
    )
    assert bad_create.status_code == 422

    bad_add = client.post(
        f"/api/v1/bom/{bom_id}/items",
        json={
            "component_part_id": child.id,
            "item_number": 30,
            "quantity": 1,
            "item_type": "buy",
            "tags": "KIT!",
        },
        headers=headers,
    )
    assert bad_add.status_code == 422

    bad_update = client.put(
        f"/api/v1/bom/items/{item_id}",
        json={"tags": "KIT!"},
        headers=headers,
    )
    assert bad_update.status_code == 422


def test_bom_tag_write_paths_refuse_invalid_tags_when_schema_is_bypassed(db_session: Session):
    admin = _user(db_session)
    parent = _part(db_session, number="ASM-401", name="Frame 2", part_type="assembly")
    child = _part(db_session, number="HW-401", name="Nut", part_type="hardware")
    bom = BOM(part_id=parent.id, revision="A", status="draft", company_id=COMPANY_A, is_active=True)
    db_session.add(bom)
    db_session.commit()
    db_session.refresh(bom)
    item = BOMItem(
        bom_id=bom.id,
        component_part_id=child.id,
        item_number=10,
        quantity=1,
        item_type="buy",
        company_id=COMPANY_A,
        tags="KIT",
    )
    db_session.add(item)
    db_session.commit()
    db_session.refresh(item)
    audit = AuditService(db_session, user=admin, company_id=COMPANY_A)

    with pytest.raises(HTTPException) as bulk_exc:
        bulk_tag_bom_items(
            bom.id,
            BomBulkTagRequest.model_construct(item_ids=[item.id], tags="KIT!", mode="add"),
            db_session,
            admin,
            COMPANY_A,
            audit,
        )
    assert bulk_exc.value.status_code == 422

    other_parent = _part(db_session, number="ASM-402", name="Frame 3", part_type="assembly")
    bad_item = BOMItemCreate.model_construct(
        component_part_id=child.id,
        item_number=10,
        quantity=1,
        item_type="buy",
        line_type="component",
        unit_of_measure=None,
        work_center_id=None,
        operation_sequence=10,
        scrap_factor=0.0,
        lead_time_offset=0,
        is_optional=False,
        is_alternate=False,
        tags="KIT!",
    )
    with pytest.raises(HTTPException) as create_exc:
        create_bom(
            BOMCreate.model_construct(part_id=other_parent.id, revision="A", items=[bad_item]),
            db_session,
            admin,
            COMPANY_A,
            audit,
        )
    assert create_exc.value.status_code == 422

    with pytest.raises(HTTPException) as add_exc:
        add_bom_item(bom.id, bad_item, db_session, admin, COMPANY_A, audit)
    assert add_exc.value.status_code == 422

    with pytest.raises(HTTPException) as update_exc:
        update_bom_item(
            item.id,
            BOMItemUpdate.model_construct(tags="KIT!"),
            db_session,
            admin,
            COMPANY_A,
            audit,
        )
    assert update_exc.value.status_code == 422


def test_laser_thickness_route_update_and_deactivate(db_session: Session, client: TestClient):
    admin = _user(db_session)
    laser = WorkCenter(
        code="LASER-2",
        name="Fiber Laser 2",
        work_center_type="laser",
        is_active=True,
        company_id=COMPANY_A,
    )
    other = WorkCenter(
        code="LASER-3",
        name="Fiber Laser 3",
        work_center_type="laser",
        is_active=True,
        company_id=COMPANY_A,
    )
    db_session.add_all([laser, other])
    db_session.commit()
    db_session.refresh(laser)
    db_session.refresh(other)
    headers = _headers(admin)

    missing_center = client.post(
        "/api/v1/admin/settings/laser-thickness-routes",
        json={"min_thickness_in": 0, "max_thickness_in": 0.1, "work_center_id": 999999},
        headers=headers,
    )
    assert missing_center.status_code == 404

    inverted_create = client.post(
        "/api/v1/admin/settings/laser-thickness-routes",
        json={"min_thickness_in": 0.4, "max_thickness_in": 0.2, "work_center_id": laser.id},
        headers=headers,
    )
    assert inverted_create.status_code == 422

    created = client.post(
        "/api/v1/admin/settings/laser-thickness-routes",
        json={"min_thickness_in": 0.0, "max_thickness_in": 0.125, "work_center_id": laser.id},
        headers=headers,
    )
    assert created.status_code == 201
    route_id = created.json()["id"]

    missing_update = client.put(
        "/api/v1/admin/settings/laser-thickness-routes/999999",
        json={"notes": "gone"},
        headers=headers,
    )
    assert missing_update.status_code == 404

    inverted_update = client.put(
        f"/api/v1/admin/settings/laser-thickness-routes/{route_id}",
        json={"min_thickness_in": 0.4, "max_thickness_in": 0.2},
        headers=headers,
    )
    assert inverted_update.status_code == 422

    updated = client.put(
        f"/api/v1/admin/settings/laser-thickness-routes/{route_id}",
        json={"work_center_id": other.id, "notes": "moved", "max_thickness_in": 0.12},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["work_center_id"] == other.id
    assert updated.json()["work_center_name"] == "Fiber Laser 3"

    missing_delete = client.delete(
        "/api/v1/admin/settings/laser-thickness-routes/999999",
        headers=headers,
    )
    assert missing_delete.status_code == 404

    deleted = client.delete(
        f"/api/v1/admin/settings/laser-thickness-routes/{route_id}",
        headers=headers,
    )
    assert deleted.status_code == 204
    again = client.delete(
        f"/api/v1/admin/settings/laser-thickness-routes/{route_id}",
        headers=headers,
    )
    assert again.status_code == 204


def test_find_laser_work_center_uses_a_matching_thickness_rule(db_session: Session):
    _company(db_session, COMPANY_A)
    auto = WorkCenter(
        code="LASER-AUTO-2",
        name="Ermaksan Fiber Laser",
        work_center_type="laser",
        is_active=True,
        company_id=COMPANY_A,
    )
    routed = WorkCenter(
        code="LASER-THICK-2",
        name="Bystronic Laser",
        work_center_type="laser",
        is_active=True,
        company_id=COMPANY_A,
    )
    db_session.add_all([auto, routed])
    db_session.commit()
    db_session.refresh(auto)
    db_session.refresh(routed)
    db_session.add(
        LaserThicknessRoute(
            company_id=COMPANY_A,
            min_thickness_in=0.2,
            max_thickness_in=0.3,
            work_center_id=routed.id,
            is_active=True,
        )
    )
    db_session.commit()

    picked = _find_laser_work_center(db_session, COMPANY_A, thickness="0.250")
    assert picked.id == routed.id
    fallback = _find_laser_work_center(db_session, COMPANY_A, thickness="0.125")
    assert fallback.id == auto.id
