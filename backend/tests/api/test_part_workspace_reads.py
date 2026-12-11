"""Part workspace read endpoints (PR 3a): where-used, and the part / history / latest filters.

* ``GET /parts/{part_id}/where-used`` -- a single-level, tenant-scoped, tombstone-aware list
  of the BOM lines that use a part, including leaf parts with no BOM of their own.
* ``GET /work-orders/?part_id=&all_statuses=`` -- one part's work orders, history included.
* ``GET /eco/eco/?part_id=`` -- an EXACT id match on the JSON ``affected_parts`` list (12 is
  not 112).
* ``GET /documents/?latest_only=true`` -- one row per revision chain, judged among the rows
  the caller may open.

Every cross-tenant case has a same-tenant positive control, so a refuse-everything endpoint
cannot pass. All names are fictitious.
"""

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.document import Document, DocumentType
from app.models.engineering_change import ECOPriority, ECOStatus, ECOType, EngineeringChangeOrder
from app.models.part import Part
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
COMPANY_A = 1
COMPANY_B = 2
TEST_PASSWORD_HASH = "$2b$12$abcdefghijklmnopqrstuv"

_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def _ensure_company(db: Session, company_id: int) -> None:
    if not db.query(Company).filter(Company.id == company_id).first():
        db.add(Company(id=company_id, name=f"Company {company_id}", slug=f"company-{company_id}", is_active=True))
        db.commit()


def make_user(db: Session, *, company_id: int = COMPANY_A, role: UserRole = UserRole.ADMIN) -> User:
    _ensure_company(db, company_id)
    n = _next()
    user = User(
        email=f"pws-{n}@co{company_id}.test",
        employee_id=f"PWS-{n:05d}",
        first_name="Part",
        last_name="Workspace",
        hashed_password=TEST_PASSWORD_HASH,
        role=role,
        is_active=True,
        is_superuser=False,
        company_id=company_id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def headers_for(user: User) -> dict:
    token = create_access_token(subject=user.id, company_id=user.company_id)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def make_part(db: Session, *, company_id: int = COMPANY_A, part_number: str = None, deleted: bool = False) -> Part:
    _ensure_company(db, company_id)
    n = _next()
    part = Part(
        part_number=part_number or f"ACME-PWS-{n}",
        name=f"Workspace fixture part {n}",
        part_type="manufactured",
        unit_of_measure="each",
        revision="B",
        is_active=not deleted,
        company_id=company_id,
    )
    if deleted:
        part.is_deleted = True
        part.deleted_at = datetime.utcnow()
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def make_bom(db: Session, *, part: Part, deleted: bool = False, status: str = "released") -> BOM:
    bom = BOM(part_id=part.id, revision="C", status=status, is_active=True, company_id=part.company_id)
    if deleted:
        bom.is_deleted = True
        bom.deleted_at = datetime.utcnow()
    db.add(bom)
    db.commit()
    db.refresh(bom)
    return bom


def add_line(db: Session, *, bom: BOM, component: Part, item_number: int = 10, **fields) -> BOMItem:
    item = BOMItem(
        bom_id=bom.id,
        component_part_id=component.id,
        company_id=bom.company_id,
        item_number=item_number,
        quantity=fields.pop("quantity", 2.0),
        item_type=fields.pop("item_type", "make"),
        unit_of_measure="each",
        **fields,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


# ===========================================================================
# GET /parts/{part_id}/where-used
# ===========================================================================


class TestPartWhereUsed:
    def test_leaf_part_lists_every_parent_line_with_find_number(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        leaf = make_part(db_session)  # no BOM of its own: the old BOM-keyed route 404s here
        assy_b = make_part(db_session, part_number="ACME-ASSY-B")
        assy_a = make_part(db_session, part_number="ACME-ASSY-A")
        bom_b = make_bom(db_session, part=assy_b)
        bom_a = make_bom(db_session, part=assy_a, status="draft")
        line_b = add_line(db_session, bom=bom_b, component=leaf, find_number="7", splice_group="S1", quantity=3.0)
        line_a2 = add_line(db_session, bom=bom_a, component=leaf, item_number=20, find_number="12")
        line_a1 = add_line(db_session, bom=bom_a, component=leaf, item_number=30, find_number="9")

        response = client.get(f"{API}/parts/{leaf.id}/where-used", headers=headers_for(user))

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["part_id"] == leaf.id
        assert body["part_number"] == leaf.part_number
        rows = body["used_in"]
        # Parent part number first, then find number numerically (9 before 12).
        assert [r["bom_item_id"] for r in rows] == [line_a1.id, line_a2.id, line_b.id]
        first = rows[2]
        assert first["parent_part_number"] == "ACME-ASSY-B"
        assert first["parent_part_revision"] == "B"
        assert first["bom_id"] == bom_b.id
        assert first["bom_revision"] == "C"
        assert first["bom_status"] == "released"
        assert first["find_number"] == "7"
        assert first["item_number"] == 10
        assert first["splice_group"] == "S1"
        assert first["sourcing"] == "in_house"
        assert first["quantity"] == 3.0
        assert first["unit_of_measure"] == "each"
        assert first["item_type"] == "make"
        assert rows[0]["bom_status"] == "draft"

    def test_part_used_nowhere_is_an_empty_list(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        response = client.get(f"{API}/parts/{part.id}/where-used", headers=headers_for(user))
        assert response.status_code == 200, response.text
        assert response.json()["used_in"] == []

    def test_another_companys_part_is_a_flat_404(self, client: TestClient, db_session: Session):
        foreign_leaf = make_part(db_session, company_id=COMPANY_A, part_number="ACME-FOREIGN-LEAF")
        foreign_assy = make_part(db_session, company_id=COMPANY_A, part_number="ACME-FOREIGN-ASSY")
        add_line(db_session, bom=make_bom(db_session, part=foreign_assy), component=foreign_leaf)
        user_b = make_user(db_session, company_id=COMPANY_B)

        response = client.get(f"{API}/parts/{foreign_leaf.id}/where-used", headers=headers_for(user_b))

        assert response.status_code == 404, response.text
        assert "ACME-FOREIGN" not in response.text

    def test_deleted_part_is_404(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session, deleted=True)
        response = client.get(f"{API}/parts/{part.id}/where-used", headers=headers_for(user))
        assert response.status_code == 404, response.text

    def test_deleted_parent_part_and_deleted_bom_are_left_out(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        leaf = make_part(db_session)
        live_assy = make_part(db_session, part_number="ACME-LIVE-ASSY")
        dead_assy = make_part(db_session, part_number="ACME-DEAD-ASSY", deleted=True)
        dead_bom_assy = make_part(db_session, part_number="ACME-DEAD-BOM-ASSY")
        live_line = add_line(db_session, bom=make_bom(db_session, part=live_assy), component=leaf)
        add_line(db_session, bom=make_bom(db_session, part=dead_assy), component=leaf)
        add_line(db_session, bom=make_bom(db_session, part=dead_bom_assy, deleted=True), component=leaf)

        response = client.get(f"{API}/parts/{leaf.id}/where-used", headers=headers_for(user))

        assert response.status_code == 200, response.text
        assert [r["bom_item_id"] for r in response.json()["used_in"]] == [live_line.id]

    def test_a_mis_parented_foreign_bom_line_never_surfaces(self, client: TestClient, db_session: Session):
        """A company-B BOM line pointing at a company-A part: B's rows never reach A's reader."""
        user = make_user(db_session)
        leaf = make_part(db_session)
        foreign_assy = make_part(db_session, company_id=COMPANY_B, part_number="ACME-B-ASSY")
        add_line(db_session, bom=make_bom(db_session, part=foreign_assy), component=leaf)

        response = client.get(f"{API}/parts/{leaf.id}/where-used", headers=headers_for(user))

        assert response.status_code == 200, response.text
        assert response.json()["used_in"] == []
        assert "ACME-B-ASSY" not in response.text


# ===========================================================================
# GET /work-orders/?part_id=&all_statuses=
# ===========================================================================


def make_wo(db: Session, *, part: Part, status: WorkOrderStatus = WorkOrderStatus.RELEASED) -> WorkOrder:
    n = _next()
    wo = WorkOrder(
        work_order_number=f"WO-PWS-{n:05d}",
        part_id=part.id,
        quantity_ordered=1,
        status=status,
        company_id=part.company_id,
    )
    db.add(wo)
    db.commit()
    db.refresh(wo)
    return wo


class TestWorkOrdersByPart:
    def test_part_id_filters_and_all_statuses_keeps_history(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        other = make_part(db_session)
        live = make_wo(db_session, part=part)
        done = make_wo(db_session, part=part, status=WorkOrderStatus.COMPLETE)
        cancelled = make_wo(db_session, part=part, status=WorkOrderStatus.CANCELLED)
        make_wo(db_session, part=other)

        default = client.get(f"{API}/work-orders/", params={"part_id": part.id}, headers=headers_for(user))
        assert default.status_code == 200, default.text
        assert {r["id"] for r in default.json()} == {live.id}

        history = client.get(
            f"{API}/work-orders/", params={"part_id": part.id, "all_statuses": "true"}, headers=headers_for(user)
        )
        assert history.status_code == 200, history.text
        assert {r["id"] for r in history.json()} == {live.id, done.id, cancelled.id}

        explicit = client.get(
            f"{API}/work-orders/",
            params={"part_id": part.id, "all_statuses": "true", "status": "complete"},
            headers=headers_for(user),
        )
        assert {r["id"] for r in explicit.json()} == {done.id}

    def test_pagination_walks_the_part_history(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        ids = {make_wo(db_session, part=part, status=WorkOrderStatus.COMPLETE).id for _ in range(5)}

        seen = []
        for skip in (0, 2, 4):
            page = client.get(
                f"{API}/work-orders/",
                params={"part_id": part.id, "all_statuses": "true", "skip": skip, "limit": 2},
                headers=headers_for(user),
            )
            assert page.status_code == 200, page.text
            seen.extend(r["id"] for r in page.json())
        assert len(seen) == 5
        assert set(seen) == ids

    def test_another_companys_part_is_404(self, client: TestClient, db_session: Session):
        foreign = make_part(db_session, company_id=COMPANY_B)
        make_wo(db_session, part=foreign)
        user = make_user(db_session)
        response = client.get(f"{API}/work-orders/", params={"part_id": foreign.id}, headers=headers_for(user))
        assert response.status_code == 404, response.text


# ===========================================================================
# GET /eco/eco/?part_id=
# ===========================================================================


def make_eco(db: Session, *, user: User, affected_parts) -> EngineeringChangeOrder:
    n = _next()
    eco = EngineeringChangeOrder(
        eco_number=f"ECO-PWS-{n:05d}",
        title=f"Workspace ECO {n}",
        description="part workspace fixture",
        eco_type=ECOType.DESIGN_CHANGE,
        priority=ECOPriority.MEDIUM,
        status=ECOStatus.DRAFT,
        reason_for_change="fixture",
        requested_by=user.id,
        affected_parts=json.dumps(affected_parts) if affected_parts is not None else None,
        company_id=user.company_id,
    )
    db.add(eco)
    db.commit()
    db.refresh(eco)
    return eco


class TestEcosByPart:
    def test_exact_id_match_twelve_is_not_one_hundred_twelve(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        # Fixed ids so the substring trap is real: 12 is a substring of 112 and 1200.
        for pid in (12, 112, 1200):
            db_session.add(
                Part(
                    id=pid,
                    part_number=f"ACME-ID-{pid}",
                    name=f"id {pid}",
                    part_type="manufactured",
                    unit_of_measure="each",
                    company_id=COMPANY_A,
                )
            )
        db_session.commit()
        hit = make_eco(db_session, user=user, affected_parts=[5, 12])
        hit_112 = make_eco(db_session, user=user, affected_parts=[112])
        make_eco(db_session, user=user, affected_parts=[1200, 3])
        make_eco(db_session, user=user, affected_parts=None)

        response = client.get(f"{API}/eco/eco/", params={"part_id": 12}, headers=headers_for(user))

        assert response.status_code == 200, response.text
        assert [r["id"] for r in response.json()] == [hit.id]

        wider = client.get(f"{API}/eco/eco/", params={"part_id": 112}, headers=headers_for(user))
        assert [r["id"] for r in wider.json()] == [hit_112.id]

    def test_tenant_scope(self, client: TestClient, db_session: Session):
        user_a = make_user(db_session, company_id=COMPANY_A)
        user_b = make_user(db_session, company_id=COMPANY_B)
        part_a = make_part(db_session, company_id=COMPANY_A)
        mine = make_eco(db_session, user=user_a, affected_parts=[part_a.id])
        # A company-B ECO naming company A's part id must never surface for A.
        make_eco(db_session, user=user_b, affected_parts=[part_a.id])

        own = client.get(f"{API}/eco/eco/", params={"part_id": part_a.id}, headers=headers_for(user_a))
        assert own.status_code == 200, own.text
        assert [r["id"] for r in own.json()] == [mine.id]

        foreign = client.get(f"{API}/eco/eco/", params={"part_id": part_a.id}, headers=headers_for(user_b))
        assert foreign.status_code == 404, foreign.text


# ===========================================================================
# GET /documents/?latest_only=true
# ===========================================================================


def make_document(
    db: Session, *, part: Part, level: str = "standard", previous: Document = None, revision: str = "A"
) -> Document:
    n = _next()
    document = Document(
        document_number=f"DOC-PWS-{n:05d}",
        title=f"Workspace drawing {n}",
        revision=revision,
        document_type=DocumentType.DRAWING,
        status="released",
        access_level=level,
        file_name=f"pws-{n}.pdf",
        file_path=f"/nonexistent/pws-{n}.pdf",
        file_size=10,
        mime_type="application/pdf",
        part_id=part.id,
        previous_revision_id=previous.id if previous else None,
        released_at=datetime.utcnow(),
        company_id=part.company_id,
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    return document


class TestDocumentsLatestOnly:
    def test_three_revision_chain_lists_only_the_head(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        rev_a = make_document(db_session, part=part)
        rev_b = make_document(db_session, part=part, previous=rev_a, revision="B")
        rev_c = make_document(db_session, part=part, previous=rev_b, revision="C")
        single = make_document(db_session, part=part)

        every = client.get(f"{API}/documents/", params={"part_id": part.id}, headers=headers_for(user))
        assert {r["id"] for r in every.json()} == {rev_a.id, rev_b.id, rev_c.id, single.id}

        latest = client.get(
            f"{API}/documents/", params={"part_id": part.id, "latest_only": "true"}, headers=headers_for(user)
        )
        assert latest.status_code == 200, latest.text
        assert {r["id"] for r in latest.json()} == {rev_c.id, single.id}

    def test_a_hidden_head_is_not_counted(self, client: TestClient, db_session: Session):
        """An operator cannot open ``restricted``: the newest revision they CAN open is listed."""
        admin = make_user(db_session, role=UserRole.ADMIN)
        operator = make_user(db_session, role=UserRole.OPERATOR)
        part = make_part(db_session)
        rev_a = make_document(db_session, part=part)
        rev_b = make_document(db_session, part=part, previous=rev_a, revision="B")
        rev_c = make_document(db_session, part=part, level="restricted", previous=rev_b, revision="C")

        as_operator = client.get(
            f"{API}/documents/", params={"part_id": part.id, "latest_only": "true"}, headers=headers_for(operator)
        )
        assert as_operator.status_code == 200, as_operator.text
        assert [r["id"] for r in as_operator.json()] == [rev_b.id]

        as_admin = client.get(
            f"{API}/documents/", params={"part_id": part.id, "latest_only": "true"}, headers=headers_for(admin)
        )
        assert [r["id"] for r in as_admin.json()] == [rev_c.id]

    def test_tenant_scope(self, client: TestClient, db_session: Session):
        """Another company's row naming ours as its predecessor neither hides ours nor appears."""
        user = make_user(db_session)
        part = make_part(db_session)
        mine = make_document(db_session, part=part)
        foreign_part = make_part(db_session, company_id=COMPANY_B)
        foreign = make_document(db_session, part=foreign_part, previous=mine, revision="B")

        latest = client.get(f"{API}/documents/", params={"latest_only": "true"}, headers=headers_for(user))

        assert latest.status_code == 200, latest.text
        ids = {r["id"] for r in latest.json()}
        assert mine.id in ids
        assert foreign.id not in ids


def test_postgres_eco_part_match_is_jsonb_containment_never_like():
    """Dialect-compiled, not executed: SQLite cannot run ``jsonb``, so the shape is asserted."""
    from unittest.mock import MagicMock

    from sqlalchemy.dialects import postgresql

    from app.api.endpoints.engineering_changes import _eco_affects_part_clause

    db = MagicMock()
    db.get_bind.return_value.dialect.name = "postgresql"
    sql = str(
        _eco_affects_part_clause(db, COMPANY_A, 12).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "CAST(engineering_change_orders.affected_parts AS JSONB) @> CAST('[12]' AS JSONB)" in sql
    assert "CAST('[\"12\"]' AS JSONB)" in sql
    assert "LIKE" not in sql.upper()
    db.query.assert_not_called()


def test_latest_only_judges_the_successor_with_the_one_shared_visibility_rule():
    """The successor subquery reuses ``visible_documents_clause`` on the alias, never a hand copy.

    If the shared rule gains a condition, the successor must gain it too, or a row hidden by the
    new condition would again hide its visible predecessor.
    """
    from sqlalchemy.orm import aliased

    from app.models.document import Document
    from app.services.document_access import visible_documents_clause

    user = None  # no person: standard only; the rule, not the level set, is what is compared
    successor = aliased(Document, name="successor")
    on_alias = str(visible_documents_clause(user, COMPANY_A, entity=successor).compile())
    on_base = str(visible_documents_clause(user, COMPANY_A).compile())
    assert on_alias.startswith("successor.access_level IN")
    assert on_base.startswith("documents.access_level IN")
    assert on_alias.replace("successor.", "documents.") == on_base


# ===========================================================================
# Gap coverage (test-engineer pass): the edges the cases above leave open.
# ===========================================================================


def make_buy_part(db: Session, *, company_id: int = COMPANY_A) -> Part:
    part = make_part(db, company_id=company_id)
    part.part_type = "purchased"
    db.commit()
    db.refresh(part)
    return part


class TestPartWhereUsedEdges:
    def test_purchased_leaf_reports_line_sourcing_and_null_find_number(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        bought = make_buy_part(db_session)
        assy = make_part(db_session, part_number="ACME-BUY-ASSY")
        line = add_line(
            db_session,
            bom=make_bom(db_session, part=assy),
            component=bought,
            item_type="buy",
            sourcing="outsourced",
        )

        response = client.get(f"{API}/parts/{bought.id}/where-used", headers=headers_for(user))

        assert response.status_code == 200, response.text
        [row] = response.json()["used_in"]
        assert row["bom_item_id"] == line.id
        assert row["sourcing"] == "outsourced"
        assert row["item_type"] == "buy"
        assert row["find_number"] is None
        assert row["splice_group"] is None
        assert row["parent_part_id"] == assy.id
        assert row["parent_part_name"] == assy.name

    def test_single_level_an_assembly_lists_its_parents_not_its_children(self, client: TestClient, db_session: Session):
        """A sub-assembly's OWN BOM lines are not "where used"; neither is the grandparent."""
        user = make_user(db_session)
        child = make_part(db_session)
        sub = make_part(db_session, part_number="ACME-SUB")
        top = make_part(db_session, part_number="ACME-TOP")
        add_line(db_session, bom=make_bom(db_session, part=sub), component=child)
        parent_line = add_line(db_session, bom=make_bom(db_session, part=top), component=sub)
        grand = make_part(db_session, part_number="ACME-GRAND")
        add_line(db_session, bom=make_bom(db_session, part=grand), component=top)

        response = client.get(f"{API}/parts/{sub.id}/where-used", headers=headers_for(user))

        assert response.status_code == 200, response.text
        rows = response.json()["used_in"]
        assert [r["bom_item_id"] for r in rows] == [parent_line.id]
        assert rows[0]["parent_part_number"] == "ACME-TOP"

    def test_unknown_part_id_is_404(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        response = client.get(f"{API}/parts/987654321/where-used", headers=headers_for(user))
        assert response.status_code == 404, response.text

    def test_foreign_404_matches_missing_404(self, client: TestClient, db_session: Session):
        """Flat 404: another tenant's part answers exactly like an id that does not exist."""
        foreign = make_part(db_session, company_id=COMPANY_B)
        user = make_user(db_session)
        foreign_resp = client.get(f"{API}/parts/{foreign.id}/where-used", headers=headers_for(user))
        missing_resp = client.get(f"{API}/parts/987654322/where-used", headers=headers_for(user))
        assert foreign_resp.status_code == missing_resp.status_code == 404
        assert foreign_resp.json() == missing_resp.json()


class TestWorkOrdersByPartEdges:
    def test_closed_is_hidden_by_default_and_kept_by_all_statuses(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        draft = make_wo(db_session, part=part, status=WorkOrderStatus.DRAFT)
        closed = make_wo(db_session, part=part, status=WorkOrderStatus.CLOSED)

        default = client.get(f"{API}/work-orders/", params={"part_id": part.id}, headers=headers_for(user))
        assert {r["id"] for r in default.json()} == {draft.id}

        history = client.get(
            f"{API}/work-orders/", params={"part_id": part.id, "all_statuses": "true"}, headers=headers_for(user)
        )
        assert {r["id"] for r in history.json()} == {draft.id, closed.id}

    def test_all_statuses_never_resurrects_a_deleted_work_order(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        live = make_wo(db_session, part=part, status=WorkOrderStatus.COMPLETE)
        gone = make_wo(db_session, part=part, status=WorkOrderStatus.COMPLETE)
        gone.is_deleted = True
        gone.deleted_at = datetime.utcnow()
        db_session.commit()

        response = client.get(
            f"{API}/work-orders/", params={"part_id": part.id, "all_statuses": "true"}, headers=headers_for(user)
        )

        assert response.status_code == 200, response.text
        assert {r["id"] for r in response.json()} == {live.id}

    def test_all_statuses_without_part_still_tenant_scoped(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        mine = make_wo(db_session, part=make_part(db_session), status=WorkOrderStatus.CANCELLED)
        theirs = make_wo(db_session, part=make_part(db_session, company_id=COMPANY_B), status=WorkOrderStatus.CANCELLED)

        response = client.get(f"{API}/work-orders/", params={"all_statuses": "true"}, headers=headers_for(user))

        ids = {r["id"] for r in response.json()}
        assert mine.id in ids
        assert theirs.id not in ids

    def test_deleted_part_keeps_its_job_history_readable(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        done = make_wo(db_session, part=part, status=WorkOrderStatus.COMPLETE)
        part.is_deleted = True
        part.deleted_at = datetime.utcnow()
        db_session.commit()

        response = client.get(
            f"{API}/work-orders/", params={"part_id": part.id, "all_statuses": "true"}, headers=headers_for(user)
        )

        assert response.status_code == 200, response.text
        assert [r["id"] for r in response.json()] == [done.id]

    def test_unknown_part_is_404(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        response = client.get(f"{API}/work-orders/", params={"part_id": 987654323}, headers=headers_for(user))
        assert response.status_code == 404, response.text


def _raw_eco(db: Session, *, user: User, raw: str) -> EngineeringChangeOrder:
    eco = make_eco(db, user=user, affected_parts=None)
    eco.affected_parts = raw
    db.commit()
    db.refresh(eco)
    return eco


class TestEcosByPartEdges:
    def test_malformed_affected_parts_are_skipped_not_500(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        pid = part.id
        hit = make_eco(db_session, user=user, affected_parts=[pid])
        string_hit = _raw_eco(db_session, user=user, raw=json.dumps([str(pid)]))
        for raw in (
            "not json",
            f"{pid}",  # a bare scalar, not a list
            json.dumps({"part": pid}),
            json.dumps([True]),
            json.dumps([[pid]]),
            json.dumps([f"0{pid}"]),  # leading zero is not the canonical spelling
            json.dumps([f"{pid}x"]),
            json.dumps([float(pid) + 0.5]),
            "",
        ):
            _raw_eco(db_session, user=user, raw=raw)

        response = client.get(f"{API}/eco/eco/", params={"part_id": pid}, headers=headers_for(user))

        assert response.status_code == 200, response.text
        assert {r["id"] for r in response.json()} == {hit.id, string_hit.id}

    def test_boolean_true_never_matches_part_one(self):
        from app.api.endpoints.engineering_changes import _parsed_part_ids

        assert _parsed_part_ids(json.dumps([True, False])) == set()
        assert _parsed_part_ids(json.dumps([1, "2", "03", None, 4.0])) == {1, 2}
        assert _parsed_part_ids("[") == set()
        assert _parsed_part_ids(None) == set()

    def test_response_shape_is_unchanged_and_documents_are_not_inlined(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        eco = make_eco(db_session, user=user, affected_parts=[part.id])
        eco.affected_documents = json.dumps([41, 42])
        db_session.commit()

        unfiltered = client.get(f"{API}/eco/eco/", headers=headers_for(user))
        filtered = client.get(f"{API}/eco/eco/", params={"part_id": part.id}, headers=headers_for(user))

        assert filtered.status_code == 200, filtered.text
        [row] = filtered.json()
        [same] = [r for r in unfiltered.json() if r["id"] == eco.id]
        assert set(row) == set(same)
        assert row["affected_documents"] == json.dumps([41, 42])  # the stored id list, never expanded
        assert row == same

    def test_part_filter_composes_with_status(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        draft = make_eco(db_session, user=user, affected_parts=[part.id])
        approved = make_eco(db_session, user=user, affected_parts=[part.id])
        approved.status = ECOStatus.APPROVED
        db_session.commit()

        response = client.get(
            f"{API}/eco/eco/", params={"part_id": part.id, "status": "approved"}, headers=headers_for(user)
        )

        assert response.status_code == 200, response.text
        assert [r["id"] for r in response.json()] == [approved.id]
        assert draft.id != approved.id

    def test_deleted_part_still_finds_its_ecos(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        eco = make_eco(db_session, user=user, affected_parts=[part.id])
        part.is_deleted = True
        part.deleted_at = datetime.utcnow()
        db_session.commit()

        response = client.get(f"{API}/eco/eco/", params={"part_id": part.id}, headers=headers_for(user))

        assert response.status_code == 200, response.text
        assert [r["id"] for r in response.json()] == [eco.id]


class TestDocumentsLatestOnlyEdges:
    def test_export_controlled_head_hidden_from_unauthorized_reader(self, client: TestClient, db_session: Session):
        """The hidden head never appears AND never hides the predecessor the reader can open."""
        plain_admin = make_user(db_session, role=UserRole.ADMIN)
        cleared = make_user(db_session, role=UserRole.ADMIN)
        cleared.export_authorized = True
        db_session.commit()
        part = make_part(db_session)
        rev_a = make_document(db_session, part=part)
        rev_b = make_document(db_session, part=part, previous=rev_a, revision="B")
        rev_c = make_document(db_session, part=part, level="export_controlled", previous=rev_b, revision="C")

        hidden = client.get(
            f"{API}/documents/", params={"part_id": part.id, "latest_only": "true"}, headers=headers_for(plain_admin)
        )
        assert hidden.status_code == 200, hidden.text
        assert [r["id"] for r in hidden.json()] == [rev_b.id]
        assert rev_c.document_number not in hidden.text

        authorized = client.get(
            f"{API}/documents/", params={"part_id": part.id, "latest_only": "true"}, headers=headers_for(cleared)
        )
        assert [r["id"] for r in authorized.json()] == [rev_c.id]

    def test_hidden_middle_revision_leaves_its_predecessor_listed(self, client: TestClient, db_session: Session):
        """Contract D literally: a row drops only when a VISIBLE row succeeds it.

        A (standard) <- B (restricted) <- C (standard). For an operator, B is invisible, so A has
        no visible successor and stays; B is never shown; C is the head.
        """
        operator = make_user(db_session, role=UserRole.OPERATOR)
        part = make_part(db_session)
        rev_a = make_document(db_session, part=part)
        rev_b = make_document(db_session, part=part, level="restricted", previous=rev_a, revision="B")
        rev_c = make_document(db_session, part=part, previous=rev_b, revision="C")

        response = client.get(
            f"{API}/documents/", params={"part_id": part.id, "latest_only": "true"}, headers=headers_for(operator)
        )

        assert response.status_code == 200, response.text
        ids = {r["id"] for r in response.json()}
        assert ids == {rev_a.id, rev_c.id}
        assert rev_b.id not in ids

    def test_paging_counts_heads_only(self, client: TestClient, db_session: Session):
        """The filter runs in SQL before LIMIT, so a page is never padded with superseded rows."""
        user = make_user(db_session)
        part = make_part(db_session)
        heads = set()
        for _ in range(3):
            first = make_document(db_session, part=part)
            heads.add(make_document(db_session, part=part, previous=first, revision="B").id)

        seen = []
        for skip in (0, 1, 2, 3):
            page = client.get(
                f"{API}/documents/",
                params={"part_id": part.id, "latest_only": "true", "skip": skip, "limit": 1},
                headers=headers_for(user),
            )
            assert page.status_code == 200, page.text
            seen.extend(r["id"] for r in page.json())
        assert sorted(seen) == sorted(heads)

    def test_default_is_unchanged(self, client: TestClient, db_session: Session):
        user = make_user(db_session)
        part = make_part(db_session)
        rev_a = make_document(db_session, part=part)
        rev_b = make_document(db_session, part=part, previous=rev_a, revision="B")

        explicit_false = client.get(
            f"{API}/documents/", params={"part_id": part.id, "latest_only": "false"}, headers=headers_for(user)
        )
        omitted = client.get(f"{API}/documents/", params={"part_id": part.id}, headers=headers_for(user))

        assert {r["id"] for r in explicit_false.json()} == {rev_a.id, rev_b.id}
        assert explicit_false.json() == omitted.json()
