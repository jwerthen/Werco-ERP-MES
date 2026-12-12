"""``GET /parts/{part_id}/history`` (PR 3c): a part's audited changes, field names only.

Audit rows are seeded through ``AuditService`` (never by writing ``audit_logs`` directly), in the
shapes the real writers produce: ``log_update`` with FULL model dicts, the revision bump's
``log_required`` with an ``event`` tag, a hard-deleted BOM line whose parent survives only in
``old_values``. Every leak check has a positive control. All names and numbers are fictitious.
"""

import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy.dialects import postgresql, sqlite

from app.models.bom import BOM, BOMItem
from app.models.document import Document, DocumentType
from app.models.part import Part
from app.models.routing import Routing, RoutingOperation
from app.models.user import UserRole
from app.services.audit_service import AuditService
from app.services.part_history_service import category_expression
from tests.api.kiosk_test_helpers import make_user, make_work_center, user_headers

pytestmark = pytest.mark.api

API = "/api/v1"
SECRET_REASON = "zz-secret-reason-text"
SECRET_COST = "987654.32"
SECRET_CUSTOMER = "Zephyr Invented Customer"
SECRET_NOTE = "zz-private-line-note"


def _part(db, number, company_id=1, **fields):
    part = Part(
        part_number=number,
        name=fields.pop("name", f"Fixture {number}"),
        part_type="manufactured",
        unit_of_measure="each",
        revision="A",
        company_id=company_id,
        **fields,
    )
    db.add(part)
    db.flush()
    return part


def _snapshot(part):
    return {c.key: getattr(part, c.key) for c in part.__table__.columns}


def _get(client, part, headers, query=""):
    return client.get(f"{API}/parts/{part.id}/history{query}", headers=headers)


def _all_items(client, part, headers, query=""):
    response = _get(client, part, headers, "?limit=100" + query)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _document(db, part, level, number):
    doc = Document(
        document_number=number,
        title=f"Invented drawing {number}",
        revision="A",
        document_type=DocumentType.DRAWING,
        status="released",
        access_level=level,
        file_name=f"{number}.pdf",
        file_path=f"/nonexistent/{number}.pdf",
        file_size=10,
        mime_type="application/pdf",
        part_id=part.id,
        company_id=part.company_id,
    )
    db.add(doc)
    db.flush()
    return doc


@pytest.fixture
def world(db_session):
    db = db_session
    manager = make_user(db, role=UserRole.MANAGER, first_name="Hist", last_name="Manager")
    operator = make_user(db, role=UserRole.OPERATOR, first_name="Hist", last_name="Operator")
    foreign = make_user(db, company_id=2, role=UserRole.MANAGER, first_name="Foreign", last_name="Manager")
    part = _part(db, "ZX-HIST-100")
    parent = _part(db, "ZX-HIST-ASSY-9")
    other = _part(db, "ZX-HIST-OTHER")
    audit = AuditService(db, user=manager, company_id=1)

    # Generic edit: full dicts in old/new values, the real diff only in extra_data.changes.
    before = _snapshot(part)
    part.name = "Renamed invented part"
    part.standard_cost = float(SECRET_COST)
    audit.log_update("part", part.id, part.part_number, old_values=before, new_values=part)
    before = _snapshot(part)
    part.standard_cost = float(SECRET_COST) + 1
    part.customer_name = SECRET_CUSTOMER
    audit.log_update("part", part.id, part.part_number, old_values=before, new_values=part)
    audit.log_required(
        AuditService.ACTIONS["UPDATE"],
        "part",
        resource_id=part.id,
        resource_identifier=part.part_number,
        description=f"Revision changed: {SECRET_REASON}",
        old_values={"revision": "A"},
        new_values={"revision": "B"},
        extra_data={
            "event": "part_revision_bump",
            "reason": SECRET_REASON,
            "source_document_id": 424242,
            "eco_id": 535353,
        },
        company_id=1,
    )
    audit.log_update(
        resource_type="part",
        resource_id=part.id,
        resource_identifier="ZX-OLD-NUMBER",
        old_values={"part_number": "ZX-OLD-NUMBER"},
        new_values={"part_number": part.part_number},
        description=f"Renumbered (reason: {SECRET_REASON})",
        extra_data={"old_part_number": "ZX-OLD-NUMBER", "new_part_number": part.part_number, "reason": SECRET_REASON},
    )
    audit.log_update(
        "part",
        part.id,
        part.part_number,
        old_values={"is_active": True, "status": "active"},
        new_values={"is_active": False, "status": "obsolete"},
        extra_data={"reason": SECRET_REASON},
    )

    # BOM: own header + own line + a hard-deleted own line; this part as a component elsewhere.
    own_bom = BOM(part_id=part.id, revision="A", status="draft", company_id=1)
    parent_bom = BOM(part_id=parent.id, revision="A", status="draft", company_id=1)
    db.add_all([own_bom, parent_bom])
    db.flush()
    own_line = BOMItem(
        bom_id=own_bom.id,
        component_part_id=other.id,
        item_number=10,
        quantity=1,
        item_type="make",
        unit_of_measure="each",
        company_id=1,
        notes=SECRET_NOTE,
    )
    gone_line = BOMItem(
        bom_id=own_bom.id,
        component_part_id=other.id,
        item_number=20,
        quantity=1,
        item_type="make",
        unit_of_measure="each",
        company_id=1,
    )
    used_line = BOMItem(
        bom_id=parent_bom.id,
        component_part_id=part.id,
        item_number=30,
        quantity=2,
        item_type="make",
        unit_of_measure="each",
        company_id=1,
    )
    db.add_all([own_line, gone_line, used_line])
    db.flush()
    audit.log_create("bom", own_bom.id, "bom", new_values=own_bom)
    audit.log_status_change("bom", own_bom.id, "bom", old_status="draft", new_status="released")
    audit.log_create("bom_line", own_line.id, "line", new_values=own_line)
    before = _snapshot(own_line)
    own_line.quantity = 3
    own_line.notes = SECRET_NOTE + "-2"
    audit.log_update("bom_line", own_line.id, "line", old_values=before, new_values=own_line)
    audit.log_create("bom_line", used_line.id, "line", new_values=used_line)
    audit.log_create("bom_line", gone_line.id, "line", new_values=gone_line)
    audit.log_delete("bom_line", gone_line.id, "line", old_values=gone_line)
    gone_line_id = gone_line.id
    db.delete(gone_line)

    # Routing.
    work_center = make_work_center(db)
    routing = Routing(part_id=part.id, revision="A", status="draft", company_id=1)
    db.add(routing)
    db.flush()
    step = RoutingOperation(
        routing_id=routing.id,
        sequence=10,
        operation_number="10",
        name="Form",
        work_center_id=work_center.id,
        company_id=1,
    )
    db.add(step)
    db.flush()
    audit.log_create("routing", routing.id, "routing", new_values=routing)
    audit.log_update(
        "routing_operation",
        step.id,
        "10",
        old_values={"run_hours_per_unit": 1, "labor_rate_override": 10, "work_instructions": "a"},
        new_values={"run_hours_per_unit": 2, "labor_rate_override": float(SECRET_COST), "work_instructions": "b"},
    )
    audit.log_status_change("routing", routing.id, "A", old_status="draft", new_status="released")

    # Documents: one standard, one restricted.
    standard_doc = _document(db, part, "standard", "ZX-DOC-STD")
    restricted_doc = _document(db, part, "restricted", "ZX-DOC-RST")
    audit.log_create("document", standard_doc.id, standard_doc.document_number, new_values={"access_level": "standard"})
    audit.log_create(
        "document", restricted_doc.id, restricted_doc.document_number, new_values={"access_level": "restricted"}
    )

    # Noise: another part's row, another tenant's rows sharing this part's ids.
    audit.log_create("part", other.id, other.part_number, new_values=other)
    foreign_audit = AuditService(db, user=foreign, company_id=2)
    foreign_audit.log_create("part", part.id, "ZX-FOREIGN", new_values={"name": "foreign"})
    foreign_audit.log_create("bom_line", own_line.id, "ZX-FOREIGN", new_values={"quantity": 1})
    db.commit()
    return {
        "db": db,
        "manager": manager,
        "operator": operator,
        "foreign": foreign,
        "part": part,
        "parent": parent,
        "gone_line_id": gone_line_id,
        "restricted_doc": restricted_doc,
        "standard_doc": standard_doc,
    }


def _titles(items):
    return [item["title"] for item in items]


class TestAccess:
    def test_unauthenticated_is_401(self, client, world):
        assert _get(client, world["part"], {}).status_code == 401

    def test_other_tenant_part_is_404(self, client, world):
        response = _get(client, world["part"], user_headers(world["foreign"]))
        assert response.status_code == 404
        assert "ZX-" not in response.text

    def test_missing_part_is_404(self, client, world):
        response = client.get(f"{API}/parts/999999/history", headers=user_headers(world["manager"]))
        assert response.status_code == 404

    def test_soft_deleted_part_is_served(self, client, world):
        part = world["part"]
        part.is_deleted = True
        part.deleted_at = datetime.utcnow()
        world["db"].commit()
        assert _get(client, part, user_headers(world["operator"])).status_code == 200

    @pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.VIEWER, UserRole.SHIPPING])
    def test_every_role_that_opens_the_part_reads_history(self, client, world, role):
        user = make_user(world["db"], role=role)
        assert _all_items(client, world["part"], user_headers(user))


class TestContent:
    def test_full_dict_update_lists_only_the_changed_allowlisted_field(self, client, world):
        items = _all_items(client, world["part"], user_headers(world["manager"]))
        updated = [item for item in items if item["title"] == "Part updated"]
        # name+cost edit -> only "name"; cost+customer-name edit -> no field names at all.
        assert sorted(item["detail"] or "" for item in updated) == ["", "Updated name"]

    def test_titles_and_categories(self, client, world):
        items = _all_items(client, world["part"], user_headers(world["manager"]))
        titles = _titles(items)
        for expected in [
            "Revision changed",
            "Part renumbered",
            "Part deactivated",
            "BOM created",
            "BOM released",
            "BOM line added",
            "BOM line changed",
            "BOM line removed",
            "Used in ZX-HIST-ASSY-9: line added",
            "Routing created",
            "Routing step changed",
            "Routing released",
            "Document uploaded",
        ]:
            assert expected in titles, expected
        by_title = {item["title"]: item for item in items}
        assert by_title["Revision changed"]["category"] == "revision"
        assert by_title["Revision changed"]["detail"] == "Updated revision"
        assert by_title["Part renumbered"]["detail"] == "Updated part number"
        assert by_title["BOM line changed"]["detail"] == "Updated quantity"
        assert by_title["Routing step changed"]["detail"] == "Updated time standards"
        assert by_title["Used in ZX-HIST-ASSY-9: line added"]["category"] == "bom"
        assert by_title["Document uploaded"]["source_label"] == "Document"
        for item in items:
            assert item["evidence"] == "audit"
            assert item["id"].startswith("audit:")
            assert item["source_url"] == f"/parts/{world['part'].id}?tab=history#event-{item['id']}"
            assert item["occurred_at"].endswith("Z")
        assert by_title["Part deactivated"]["actor_name"] == world["manager"].full_name

    def test_hard_deleted_line_is_found_through_its_delete_row(self, client, world):
        items = _all_items(client, world["part"], user_headers(world["manager"]))
        added = [item for item in items if item["title"] == "BOM line added"]
        assert len(added) == 2  # the live own line AND the since-deleted one
        assert "BOM line removed" in _titles(items)

    def test_no_value_reason_identifier_or_email_leaks(self, client, world):
        response = _get(client, world["part"], user_headers(world["manager"]), "?limit=100")
        body = json.dumps(response.json()["items"])
        for secret in [
            SECRET_REASON,
            SECRET_COST,
            SECRET_CUSTOMER,
            SECRET_NOTE,
            "standard_cost",
            "customer_name",
            "labor_rate",
            "instructions",
            "notes",
            "ZX-OLD-NUMBER",
            "ZX-DOC-",
            "424242",
            "535353",
            world["manager"].email,
            "Renamed invented part",
        ]:
            assert secret not in body, secret

    def test_foreign_tenant_rows_sharing_ids_are_absent(self, client, world):
        items = _all_items(client, world["part"], user_headers(world["manager"]))
        assert all(item["actor_name"] != world["foreign"].full_name for item in items)
        assert "ZX-FOREIGN" not in str(items)


class TestDocumentVisibility:
    def test_operator_does_not_see_restricted_document_rows(self, client, world):
        manager_items = _all_items(client, world["part"], user_headers(world["manager"]), "&category=document")
        operator_items = _all_items(client, world["part"], user_headers(world["operator"]), "&category=document")
        assert len(manager_items) == 2
        assert len(operator_items) == 1

    def test_deleted_restricted_document_hidden_by_last_known_level(self, client, world):
        db = world["db"]
        doc = world["restricted_doc"]
        AuditService(db, user=world["manager"], company_id=1).log_delete(
            "document",
            doc.id,
            doc.document_number,
            old_values={"part_id": world["part"].id, "access_level": "restricted"},
        )
        db.delete(doc)
        db.commit()
        manager_items = _all_items(client, world["part"], user_headers(world["manager"]), "&category=document")
        operator_items = _all_items(client, world["part"], user_headers(world["operator"]), "&category=document")
        assert sorted(_titles(manager_items)) == ["Document deleted", "Document uploaded", "Document uploaded"]
        assert _titles(operator_items) == ["Document uploaded"]

    def test_hidden_rows_do_not_shape_paging(self, client, world):
        headers = user_headers(world["operator"])
        full = _all_items(client, world["part"], headers)
        paged, cursor = [], None
        while True:
            query = "?limit=1" + (f"&cursor={cursor}" if cursor else "")
            body = _get(client, world["part"], headers, query).json()
            assert len(body["items"]) == 1
            paged.extend(body["items"])
            cursor = body["next_cursor"]
            if not cursor:
                break
        assert [item["id"] for item in paged] == [item["id"] for item in full]


class TestPagingAndFilters:
    def test_limit_3_pages_equal_the_full_list(self, client, world):
        headers = user_headers(world["manager"])
        full = _all_items(client, world["part"], headers)
        paged, cursor = [], None
        while True:
            query = "?limit=3" + (f"&cursor={cursor}" if cursor else "")
            body = _get(client, world["part"], headers, query).json()
            paged.extend(body["items"])
            cursor = body["next_cursor"]
            if not cursor:
                break
        assert [item["id"] for item in paged] == [item["id"] for item in full]
        assert len({item["id"] for item in paged}) == len(paged)

    @pytest.mark.parametrize("category", ["part", "revision", "bom", "routing", "document"])
    def test_category_filter_matches_the_full_list(self, client, world, category):
        headers = user_headers(world["manager"])
        full = _all_items(client, world["part"], headers)
        filtered = _all_items(client, world["part"], headers, f"&category={category}")
        assert filtered and filtered == [item for item in full if item["category"] == category]

    def test_actor_filter(self, client, world):
        headers = user_headers(world["manager"])
        mine = _all_items(client, world["part"], headers, f"&actor_id={world['manager'].id}")
        assert mine and all(item["actor_id"] == world["manager"].id for item in mine)
        assert _all_items(client, world["part"], headers, f"&actor_id={world['foreign'].id}") == []

    @pytest.mark.parametrize(
        "query",
        ["?cursor=not-a-cursor", "?category=nope", "?limit=0", "?limit=101", "?actor_id=0"],
    )
    def test_bad_input_is_422(self, client, world, query):
        assert _get(client, world["part"], user_headers(world["manager"]), query).status_code == 422

    def test_reversed_window_is_422(self, client, world):
        now = datetime.utcnow()
        query = f"?start_at={now.isoformat()}&end_at={(now - timedelta(days=1)).isoformat()}"
        response = _get(client, world["part"], user_headers(world["manager"]), query)
        assert response.status_code == 422
        assert response.json()["detail"] == "Start must precede end"


class TestDialect:
    def test_category_case_compiles_a_json_accessor_per_dialect(self):
        expression = category_expression()
        pg = str(expression.compile(dialect=postgresql.dialect()))
        lite = str(expression.compile(dialect=sqlite.dialect()))
        assert "extra_data ->>" in pg
        assert "JSON_EXTRACT(audit_logs.extra_data" in lite


# --------------------------------------------------------------------------------------------
# The rest of the brief's test matrix (PR 3c): credentials, the empty part, the customer link,
# the revision bump and renumber rows in isolation, every hidden-document path, subselect
# tenant scoping by id collision, the component side of a removed line, equal-timestamp paging,
# the category filter applied before the limit, and the read writing nothing.
# --------------------------------------------------------------------------------------------


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _row_for(items, audit_row):
    matches = [item for item in items if item["id"] == f"audit:{audit_row.id}"]
    assert len(matches) == 1, f"audit:{audit_row.id} not exactly once in {[i['id'] for i in items]}"
    return matches[0]


def _page_through(client, part, headers, limit, extra=""):
    pages, cursor = [], None
    while True:
        query = f"?limit={limit}{extra}" + (f"&cursor={cursor}" if cursor else "")
        response = _get(client, part, headers, query)
        assert response.status_code == 200, response.text
        body = response.json()
        pages.append(body)
        cursor = body["next_cursor"]
        if not cursor:
            return pages


class _Frozen(datetime):
    at = datetime(2025, 3, 4, 5, 6, 7, 123456)

    @classmethod
    def utcnow(cls):
        return cls.at


class TestCredentials:
    def test_ai_external_token_is_refused(self, client, world, admin_headers):
        from app.core.export_control import AI_EXTERNAL_ROUTE_DENIED_DETAIL
        from tests.api.export_control_helpers import issue_token

        viewer = make_user(world["db"], role=UserRole.VIEWER)
        _id, token = issue_token(client, admin_headers, viewer, scope="read_only", ai_external=True)
        response = _get(client, world["part"], _bearer(token))
        assert response.status_code == 403
        assert response.json() == {"detail": AI_EXTERNAL_ROUTE_DENIED_DETAIL}
        assert "ZX-" not in response.text

    def test_read_only_full_token_reads_the_same_history_as_its_person(self, client, world, admin_headers):
        from tests.api.export_control_helpers import issue_token

        viewer = make_user(world["db"], role=UserRole.VIEWER)
        _id, token = issue_token(client, admin_headers, viewer, scope="read_only", ai_external=False)
        via_token = _get(client, world["part"], _bearer(token), "?limit=100")
        assert via_token.status_code == 200, via_token.text
        person = _all_items(client, world["part"], user_headers(viewer))
        assert via_token.json()["items"] == person and person


class TestEmptyAndReadOnly:
    def test_part_with_no_history_is_an_empty_page(self, client, world):
        bare = _part(world["db"], "ZX-HIST-BARE")
        world["db"].commit()
        headers = user_headers(world["operator"])
        body = _get(client, bare, headers).json()
        assert body["items"] == [] and body["next_cursor"] is None
        assert body["coverage"]
        for category in ["part", "revision", "bom", "routing", "document"]:
            assert _all_items(client, bare, headers, f"&category={category}") == []

    def test_reading_history_writes_no_audit_row(self, client, world):
        from app.models.audit_log import AuditLog

        db = world["db"]
        before = db.query(AuditLog).count()
        _all_items(client, world["part"], user_headers(world["manager"]))
        _all_items(client, world["part"], user_headers(world["operator"]), "&category=document")
        db.expire_all()
        assert db.query(AuditLog).count() == before


class TestFieldNamesOnly:
    def test_customer_link_change_names_the_link_never_the_customer_or_cost(self, client, world):
        db = world["db"]
        row = AuditService(db, user=world["manager"], company_id=1).log_update(
            "part",
            world["part"].id,
            world["part"].part_number,
            old_values={"customer_id": None, "customer_name": None, "standard_cost": 1.0},
            new_values={"customer_id": 77, "customer_name": SECRET_CUSTOMER, "standard_cost": float(SECRET_COST)},
        )
        db.commit()
        entry = _row_for(_all_items(client, world["part"], user_headers(world["operator"])), row)
        assert entry["title"] == "Part updated"
        assert entry["detail"] == "Updated customer link"
        text = json.dumps(entry)
        for secret in [SECRET_CUSTOMER, SECRET_COST, "customer_name", "standard_cost", "cost"]:
            assert secret not in text, secret
        # The customer id is two digits, which a server-generated field can contain by chance (the
        # timestamp's microseconds, an audit row id, a user id). Pin those fields to their exact
        # generated value, then require the id to be absent from every other field.
        assert entry["id"] == f"audit:{row.id}"
        assert entry["actor_id"] == world["manager"].id
        assert entry["source_url"] == f"/parts/{world['part'].id}?tab=history#event-audit:{row.id}"
        datetime.fromisoformat(entry["occurred_at"].replace("Z", "+00:00"))
        rest = {
            key: value for key, value in entry.items() if key not in {"id", "source_url", "occurred_at", "actor_id"}
        }
        assert "77" not in json.dumps(rest)

    def test_revision_bump_row_carries_no_document_eco_or_reason(self, client, world):
        items = _all_items(client, world["part"], user_headers(world["operator"]), "&category=revision")
        assert len(items) == 1
        entry = items[0]
        assert (entry["title"], entry["category"], entry["detail"]) == (
            "Revision changed",
            "revision",
            "Updated revision",
        )
        text = json.dumps(entry)
        for secret in ["424242", "535353", SECRET_REASON, "source_document", "eco", "ECO"]:
            assert secret not in text, secret

    def test_renumber_is_one_row_naming_neither_number(self, client, world):
        part = world["part"]
        items = _all_items(client, part, user_headers(world["operator"]))
        renumbers = [item for item in items if item["title"] == "Part renumbered"]
        assert len(renumbers) == 1
        text = json.dumps(renumbers[0])
        assert "ZX-OLD-NUMBER" not in text and part.part_number not in text
        assert renumbers[0]["source_url"].startswith(f"/parts/{part.id}?tab=history#")

    def test_lifecycle_titles(self, client, world):
        db = world["db"]
        audit = AuditService(db, user=world["manager"], company_id=1)
        part = world["part"]
        reactivated = audit.log_update(
            "part", part.id, "x", old_values={"is_active": False}, new_values={"is_active": True}
        )
        deleted = audit.log_delete("part", part.id, "x", old_values={"part_number": "ZX-GONE"}, soft_delete=True)
        restored = audit.log(
            action="RESTORE",
            resource_type="part",
            resource_id=part.id,
            resource_identifier="x",
            new_values={"is_deleted": False},
        )
        created = audit.log_create("part", part.id, "x", new_values={"part_number": "ZX-NEW-PN"})
        db.commit()
        items = _all_items(client, part, user_headers(world["operator"]))
        assert _row_for(items, reactivated)["title"] == "Part reactivated"
        assert _row_for(items, deleted)["title"] == "Part deleted"
        assert _row_for(items, deleted)["detail"] is None
        assert _row_for(items, restored)["title"] == "Part restored"
        assert _row_for(items, created)["title"] == "Part created"
        assert _row_for(items, created)["detail"] is None
        assert "ZX-GONE" not in json.dumps(items) and "ZX-NEW-PN" not in json.dumps(items)

    def test_unmapped_action_gets_the_fallback_title_and_no_fields(self, client, world):
        db = world["db"]
        row = AuditService(db, user=world["manager"], company_id=1).log(
            action="APPROVE",
            resource_type="part",
            resource_id=world["part"].id,
            resource_identifier="x",
            new_values={"approval_note": SECRET_NOTE},
        )
        db.commit()
        entry = _row_for(_all_items(client, world["part"], user_headers(world["operator"])), row)
        assert entry["title"] == "Recorded change" and entry["detail"] is None
        assert SECRET_NOTE not in json.dumps(entry)

    def test_failed_audit_rows_are_not_history(self, client, world):
        db = world["db"]
        row = AuditService(db, user=world["manager"], company_id=1).log(
            action="UPDATE",
            resource_type="part",
            resource_id=world["part"].id,
            resource_identifier="x",
            success=False,
            error_message="zz-failure",
        )
        db.commit()
        ids = {item["id"] for item in _all_items(client, world["part"], user_headers(world["manager"]))}
        assert f"audit:{row.id}" not in ids


class TestBomAndRouting:
    def test_component_side_hard_deleted_line_reads_used_in_removed(self, client, world):
        db = world["db"]
        parent_bom = db.query(BOM).filter(BOM.part_id == world["parent"].id).one()
        line = BOMItem(
            bom_id=parent_bom.id,
            component_part_id=world["part"].id,
            item_number=40,
            quantity=1,
            item_type="make",
            unit_of_measure="each",
            company_id=1,
        )
        db.add(line)
        db.flush()
        audit = AuditService(db, user=world["manager"], company_id=1)
        removed = audit.log_delete("bom_line", line.id, "line", old_values=line)
        db.delete(line)
        db.commit()
        entry = _row_for(_all_items(client, world["part"], user_headers(world["operator"])), removed)
        assert entry["title"] == "Used in ZX-HIST-ASSY-9: line removed"
        assert entry["category"] == "bom" and entry["source_label"] == "BOM line"

    def test_parent_side_live_line_keeps_its_own_title(self, client, world):
        # The same line, read from the ASSEMBLY's history: a plain "BOM line added".
        items = _all_items(client, world["parent"], user_headers(world["operator"]))
        assert "BOM line added" in _titles(items)
        assert not any(title.startswith("Used in") for title in _titles(items))

    def test_hard_deleted_routing_step_is_found_through_its_delete_row(self, client, world):
        db = world["db"]
        routing = db.query(Routing).filter(Routing.part_id == world["part"].id).one()
        step = RoutingOperation(
            routing_id=routing.id,
            sequence=20,
            operation_number="20",
            name="Weld",
            work_center_id=db.query(RoutingOperation).first().work_center_id,
            company_id=1,
        )
        db.add(step)
        db.flush()
        audit = AuditService(db, user=world["manager"], company_id=1)
        added = audit.log_create("routing_operation", step.id, "20", new_values=step)
        removed = audit.log_delete("routing_operation", step.id, "20", old_values=step)
        db.delete(step)
        db.commit()
        items = _all_items(client, world["part"], user_headers(world["operator"]), "&category=routing")
        assert _row_for(items, added)["title"] == "Routing step added"
        assert _row_for(items, removed)["title"] == "Routing step removed"
        assert _row_for(items, removed)["source_label"] == "Routing step"

    def test_routing_step_rate_instruction_and_cost_names_absent(self, client, world):
        items = _all_items(client, world["part"], user_headers(world["manager"]), "&category=routing")
        text = json.dumps(items)
        for name in ["labor_rate", "rate", "work_instructions", "instructions", "cost", SECRET_COST]:
            assert name not in text, name


class TestSubselectTenantScoping:
    """Company-1 audit rows whose resource ids collide with ANOTHER company's records that point
    at this part. Only an unscoped subselect (or an unscoped delete scan) would pull them in."""

    def test_foreign_records_pointing_at_this_part_do_not_enrol_audit_rows(self, client, world):
        db = world["db"]
        part = world["part"]
        own_bom = db.query(BOM).filter(BOM.part_id == part.id, BOM.company_id == 1).one()
        # ``boms.part_id`` is unique table-wide, so a foreign BOM cannot name this part; the
        # foreign BOM carries a line whose COMPONENT is this part instead.
        foreign_part = _part(db, "ZX-FOREIGN-ASSY", company_id=2)
        foreign_bom = BOM(part_id=foreign_part.id, revision="Z", status="draft", company_id=2)
        db.add(foreign_bom)
        db.flush()
        foreign_line = BOMItem(
            bom_id=foreign_bom.id,
            component_part_id=part.id,
            item_number=10,
            quantity=1,
            item_type="make",
            unit_of_measure="each",
            company_id=2,
        )
        foreign_routing = Routing(part_id=part.id, revision="Z", status="draft", company_id=2)
        db.add_all([foreign_line, foreign_routing])
        db.flush()
        foreign_step = RoutingOperation(
            routing_id=foreign_routing.id,
            sequence=10,
            operation_number="10",
            name="Foreign",
            work_center_id=db.query(RoutingOperation).first().work_center_id,
            company_id=2,
        )
        db.add(foreign_step)
        foreign_doc = Document(
            document_number="ZX-FOREIGN-DOC",
            title="Foreign invented drawing",
            revision="A",
            document_type=DocumentType.DRAWING,
            status="released",
            access_level="standard",
            file_name="f.pdf",
            file_path="/nonexistent/f.pdf",
            file_size=10,
            mime_type="application/pdf",
            part_id=part.id,
            company_id=2,
        )
        db.add(foreign_doc)
        db.flush()

        # Foreign DELETE rows whose old values name THIS company's BOM / routing / part.
        foreign_audit = AuditService(db, user=world["foreign"], company_id=2)
        ghost_line_id, ghost_step_id, ghost_doc_id = 880001, 880002, 880003
        foreign_audit.log_delete("bom_line", ghost_line_id, "f", old_values={"bom_id": own_bom.id})
        foreign_audit.log_delete(
            "routing_operation",
            ghost_step_id,
            "f",
            old_values={
                "routing_id": db.query(Routing).filter(Routing.part_id == part.id, Routing.company_id == 1).one().id
            },
        )
        foreign_audit.log_delete(
            "document", ghost_doc_id, "f", old_values={"part_id": part.id, "access_level": "standard"}
        )

        audit = AuditService(db, user=world["manager"], company_id=1)
        probes = [
            audit.log_create("bom_line", foreign_line.id, "probe", new_values={"quantity": 1}),
            audit.log_create("routing", foreign_routing.id, "probe", new_values={"status": "draft"}),
            audit.log_create("routing_operation", foreign_step.id, "probe", new_values={"sequence": 10}),
            audit.log_create("document", foreign_doc.id, "probe", new_values={"access_level": "standard"}),
            audit.log_create("bom_line", ghost_line_id, "probe", new_values={"quantity": 1}),
            audit.log_create("routing_operation", ghost_step_id, "probe", new_values={"sequence": 10}),
            audit.log_create("document", ghost_doc_id, "probe", new_values={"access_level": "standard"}),
        ]
        # A reader who may open every level gets NO document visibility clause, so nothing but
        # the subselects' own company predicates stands between these probes and the page.
        reader = make_user(db, role=UserRole.MANAGER)
        reader.export_authorized = True
        db.commit()
        for headers in (user_headers(reader), user_headers(world["manager"])):
            ids = {item["id"] for item in _all_items(client, part, headers)}
            leaked = [f"audit:{row.id}" for row in probes if f"audit:{row.id}" in ids]
            assert leaked == []

    def test_every_history_subselect_carries_its_own_company_predicate(self, client, world):
        from sqlalchemy import event

        statements = []
        engine = world["db"].get_bind()
        # Every level visible -> no visibility clause, whose own documents.company_id would mask
        # a missing one on the document subselect.
        reader = make_user(world["db"], role=UserRole.ADMIN)
        reader.export_authorized = True
        world["db"].commit()

        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", capture)
        try:
            _all_items(client, world["part"], user_headers(reader))
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        main = [s for s in statements if "FROM audit_logs" in s and "boms" in s and "routing_operations" in s]
        assert len(main) == 1, statements
        sql = main[0]
        for table in ["audit_logs", "boms", "bom_items", "routings", "routing_operations", "documents"]:
            assert f"{table}.company_id = " in sql, table
        assert "JSON_EXTRACT(audit_logs.extra_data" in sql


class TestHiddenDocuments:
    def _access_change(self, world, doc, old, new):
        return AuditService(world["db"], user=world["manager"], company_id=1).log_required(
            "ACCESS_LEVEL_CHANGE",
            "document",
            resource_id=doc.id,
            resource_identifier=doc.document_number,
            description=f"Changed access level of {doc.document_number} from {old} to {new}",
            old_values={"access_level": old},
            new_values={"access_level": new},
            extra_data={"reason": SECRET_REASON},
            company_id=1,
        )

    def test_access_level_change_row_names_only_the_field(self, client, world):
        row = self._access_change(world, world["standard_doc"], "restricted", "standard")
        world["db"].commit()
        entry = _row_for(_all_items(client, world["part"], user_headers(world["operator"])), row)
        assert entry["title"] == "Document access level changed"
        assert entry["detail"] == "Updated access level"
        assert entry["source_label"] == "Document"
        text = json.dumps(entry)
        for secret in ["restricted", "standard", SECRET_REASON, "ZX-DOC-"]:
            assert secret not in text, secret

    def test_restricted_document_access_change_hidden_from_operator(self, client, world):
        row = self._access_change(world, world["restricted_doc"], "standard", "restricted")
        world["db"].commit()
        manager_ids = {i["id"] for i in _all_items(client, world["part"], user_headers(world["manager"]))}
        operator_ids = {i["id"] for i in _all_items(client, world["part"], user_headers(world["operator"]))}
        assert f"audit:{row.id}" in manager_ids
        assert f"audit:{row.id}" not in operator_ids

    def test_export_controlled_document_needs_the_export_flag_not_a_role(self, client, world):
        db = world["db"]
        doc = _document(db, world["part"], "export_controlled", "ZX-DOC-EXP")
        audit = AuditService(db, user=world["manager"], company_id=1)
        created = audit.log_create(
            "document", doc.id, doc.document_number, new_values={"access_level": "export_controlled"}
        )
        changed = self._access_change(world, doc, "restricted", "export_controlled")
        deleted = audit.log_delete(
            "document",
            doc.id,
            doc.document_number,
            old_values={"part_id": world["part"].id, "access_level": "export_controlled"},
        )
        db.delete(doc)
        authorized = make_user(db, role=UserRole.VIEWER)
        authorized.export_authorized = True
        db.commit()
        probe = {f"audit:{row.id}" for row in (created, changed, deleted)}
        for unauthorized in (world["manager"], world["operator"]):
            ids = {i["id"] for i in _all_items(client, world["part"], user_headers(unauthorized))}
            assert not probe & ids
        # A Viewer with the export flag sees the export rows but still not the restricted ones.
        ids = {i["id"] for i in _all_items(client, world["part"], user_headers(authorized))}
        assert probe <= ids
        restricted_rows = {
            i["id"] for i in _all_items(client, world["part"], user_headers(world["manager"]), "&category=document")
        } - {i["id"] for i in _all_items(client, world["part"], user_headers(world["operator"]), "&category=document")}
        assert restricted_rows and not restricted_rows & ids

    def test_operator_pages_equal_the_baseline_without_hidden_rows(self, client, world):
        """limit=1: the operator's page sequence and cursors are exactly the manager's with the
        restricted document's rows removed -- no empty page, no extra page, no shifted cursor."""
        manager = _all_items(client, world["part"], user_headers(world["manager"]))
        operator_pages = _page_through(client, world["part"], user_headers(world["operator"]), 1)
        restricted_id = world["restricted_doc"].id
        from app.models.audit_log import AuditLog

        hidden = {
            f"audit:{row.id}"
            for row in world["db"]
            .query(AuditLog.id)
            .filter(AuditLog.resource_type == "document", AuditLog.resource_id == restricted_id)
        }
        assert hidden
        baseline = [item["id"] for item in manager if item["id"] not in hidden]
        assert [page["items"][0]["id"] for page in operator_pages] == baseline
        assert all(len(page["items"]) == 1 for page in operator_pages)
        assert operator_pages[-1]["next_cursor"] is None and len(operator_pages) == len(baseline)

    def test_document_only_clause_matches_the_search_clause_on_document_rows(self, world):
        """The history's document-only visibility clause decides every document row exactly as the
        audit search clause does, for each kind of reader."""
        from sqlalchemy import select

        from app.models.audit_log import AuditLog
        from app.services.document_access import audit_search_visibility_clause, document_audit_visibility_clause

        db = world["db"]
        doc = world["restricted_doc"]
        AuditService(db, user=world["manager"], company_id=1).log_delete(
            "document",
            doc.id,
            doc.document_number,
            old_values={"part_id": world["part"].id, "access_level": "restricted"},
        )
        db.delete(doc)
        db.commit()
        deleted = [doc.id]
        exporter = make_user(db, role=UserRole.VIEWER)
        exporter.export_authorized = True
        db.commit()
        base = select(AuditLog.id).where(AuditLog.company_id == 1, AuditLog.resource_type == "document")
        for user in (world["manager"], world["operator"], exporter):
            search = audit_search_visibility_clause(db, 1, user)
            narrow = document_audit_visibility_clause(db, 1, user, deleted)
            wide_ids = set(db.scalars(base.where(search) if search is not None else base))
            narrow_ids = set(db.scalars(base.where(narrow) if narrow is not None else base))
            assert wide_ids == narrow_ids, user.role


class TestOrderingAndCategoryPaging:
    def test_equal_timestamp_rows_page_by_id_with_no_duplicates(self, client, world):
        from unittest.mock import patch

        db = world["db"]
        part = _part(db, "ZX-HIST-TIES")
        audit = AuditService(db, user=world["manager"], company_id=1)
        with patch("app.services.audit_service.datetime", _Frozen):
            rows = [
                audit.log_update("part", part.id, "x", old_values={"name": f"n{i}"}, new_values={"name": f"n{i + 1}"})
                for i in range(7)
            ]
        db.commit()
        headers = user_headers(world["operator"])
        full = _all_items(client, part, headers)
        assert [item["id"] for item in full] == [f"audit:{row.id}" for row in sorted(rows, key=lambda r: -r.id)]
        assert len({item["occurred_at"] for item in full}) == 1
        paged = [item for page in _page_through(client, part, headers, 3) for item in page["items"]]
        assert [item["id"] for item in paged] == [item["id"] for item in full]
        assert len({item["id"] for item in paged}) == len(paged) == 7

    @pytest.mark.parametrize("category", ["part", "revision", "bom", "routing", "document"])
    def test_category_filter_runs_before_the_limit(self, client, world, category):
        """limit=1 within a category: every page holds one row OF THAT CATEGORY. A filter applied
        after the limit would return empty pages (the newest row overall is a document row)."""
        headers = user_headers(world["manager"])
        expected = [item for item in _all_items(client, world["part"], headers) if item["category"] == category]
        pages = _page_through(client, world["part"], headers, 1, f"&category={category}")
        assert [page["items"][0] for page in pages] == expected
        assert all(len(page["items"]) == 1 for page in pages)

    def test_date_window_bounds_are_applied(self, client, world):
        headers = user_headers(world["manager"])
        future = (datetime.utcnow() + timedelta(days=1)).isoformat()
        assert _all_items(client, world["part"], headers, f"&start_at={future}") == []
        past = (datetime.utcnow() - timedelta(days=1)).isoformat()
        assert _all_items(client, world["part"], headers, f"&end_at={past}") == []
        assert _all_items(client, world["part"], headers, f"&start_at={past}") == _all_items(
            client, world["part"], headers
        )

    def test_overlong_cursor_is_422(self, client, world):
        response = _get(client, world["part"], user_headers(world["manager"]), "?cursor=" + "a" * 1001)
        assert response.status_code == 422


class TestDeletedRowMatchingInSql:
    """Review fix: a hard-deleted record is matched to this part IN SQL from its DELETE row's
    ``old_values`` (compared as text, never CAST to an integer), and only the id plus the keys
    needed to label it are selected -- a page read never loads the company's delete history."""

    def test_old_value_text_compiles_a_text_json_accessor_per_dialect(self):
        from app.services.part_history_service import _old_value_text

        expression = _old_value_text("bom_id") == "7"
        pg = str(expression.compile(dialect=postgresql.dialect()))
        lite = str(expression.compile(dialect=sqlite.dialect()))
        assert "old_values ->>" in pg and "AS INTEGER" not in pg
        assert "CAST(JSON_EXTRACT(audit_logs.old_values" in lite and "AS VARCHAR" in lite

    def test_delete_scans_select_no_whole_old_values_and_match_in_sql(self, client, world):
        import re

        from sqlalchemy import event

        statements = []
        engine = world["db"].get_bind()

        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", capture)
        try:
            items = _all_items(client, world["part"], user_headers(world["manager"]))
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert "BOM line removed" in _titles(items)  # positive control: the delete is still found
        # The three DELETE scans (bom_line, routing_operation, document) open on the resource id.
        scans = [s for s in statements if s.lstrip().startswith("SELECT audit_logs.resource_id")]
        assert len(scans) == 3, statements
        for sql in scans:
            assert not re.search(r"audit_logs\.old_values\s+AS\s", sql), sql
            assert "JSON_EXTRACT(audit_logs.old_values" in sql, sql

    def test_unrelated_deleted_lines_are_not_enrolled(self, client, world):
        db = world["db"]
        other = _part(db, "ZX-HIST-UNREL-1")
        audit = AuditService(db, user=world["manager"], company_id=1)
        stranger = audit.log_delete(
            "bom_line", 990001, "line", old_values={"id": 990001, "bom_id": 990002, "component_part_id": other.id}
        )
        db.commit()
        ids = {item["id"] for item in _all_items(client, world["part"], user_headers(world["manager"]))}
        assert f"audit:{stranger.id}" not in ids

    def test_string_stored_component_id_still_matches(self, client, world):
        db = world["db"]
        audit = AuditService(db, user=world["manager"], company_id=1)
        removed = audit.log_delete(
            "bom_line", 990011, "line", old_values={"id": 990011, "component_part_id": str(world["part"].id)}
        )
        db.commit()
        entry = _row_for(_all_items(client, world["part"], user_headers(world["operator"])), removed)
        # No bom_id survived, but it matched as this part's COMPONENT line: another assembly's.
        assert entry["title"] == "Used in another assembly: line removed"

    def test_malformed_old_value_does_not_match_or_fail(self, client, world):
        db = world["db"]
        audit = AuditService(db, user=world["manager"], company_id=1)
        odd = audit.log_delete(
            "bom_line", 990021, "line", old_values={"id": 990021, "bom_id": "not-a-number", "component_part_id": "zz-1"}
        )
        db.commit()
        ids = {item["id"] for item in _all_items(client, world["part"], user_headers(world["manager"]))}
        assert f"audit:{odd.id}" not in ids
