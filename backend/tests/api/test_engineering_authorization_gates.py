"""What the Engineering grant WIDENS, route by route (migration 140, ``require_role_or_engineering``).

The grant itself (the ``PUT /users/{id}/engineering-authorization`` verb, deactivation) is pinned
in ``test_engineering_authorization_verb.py`` and the predicate in ``tests/test_engineering_access.py``.
This file drives the real routes:

* **Every widened route** -- the part revision door, all ten ECO writes, document upload, a new
  document revision through upload's ``previous_revision_id``, and attaching a document to a work
  order (owner decision 2026-12-10), and the change-log sheet export (PR 4d, owner ruling Q7;
  Quality keeps it by role): a Supervisor / Quality / Operator /
  Viewer without the grant is refused 403 exactly as before (Quality keeps the upload it already
  had), the same roles WITH the grant pass, and Admin / Manager / Platform Admin are unchanged.
* **Credentials that never carry the grant**: a granted Operator's full-scope API token, a
  kiosk-scoped badge token, a read-only company context, a deactivated grantee, and a JWT for
  another company are all refused on every widened route.
* **Read at check time**: one JWT passes while the grant is held and is refused 403 the moment
  it is revoked -- the grant is never copied into a token.
* **Left alone**: ``POST /documents/{id}/access-level`` and ``DELETE /documents/{id}`` still refuse
  a granted Supervisor / Operator, and a grant-only caller still cannot link a vendor on upload.
* **Hank agrees with the route**: Hank's ``attach_document`` (the same verb as attach-work-order
  through another door) answers exactly as ``POST /documents/{id}/attach-work-order`` for every
  persona, a granted user's API token included.
* **Visibility is not widened**: a granted Operator / Viewer / Shipping user still cannot open,
  list, or revise a ``restricted`` document.

Every name and record here is synthetic.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Dict, List, Optional
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.endpoints import documents as documents_router
from app.core.security import create_access_token
from app.models.document import Document, DocumentType
from app.models.engineering_change import (
    ECOApproval,
    ECOImplementationTask,
    ECOPriority,
    ECOStatus,
    ECOType,
    EngineeringChangeOrder,
)
from app.models.hank import HankTask
from app.models.part import Part
from app.models.purchasing import Vendor
from app.models.user import User, UserRole
from app.services.storage_service import LocalStorageBackend
from tests.api.kiosk_test_helpers import (
    bearer,
    ensure_company,
    make_user,
    make_wo_with_operation,
    make_work_center,
    user_headers,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
ECO = f"{API}/eco/eco"
INSUFFICIENT = "Insufficient permissions"

_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


# --------------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def local_files(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    monkeypatch.setattr(documents_router, "UPLOAD_DIR", str(uploads))
    monkeypatch.setattr(documents_router, "get_storage", lambda: LocalStorageBackend())
    return uploads


GRANTED_PERSONAS = ("granted_supervisor", "granted_quality", "granted_operator", "granted_viewer")


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "platform_admin": make_user(db_session, role=UserRole.PLATFORM_ADMIN),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "viewer": make_user(db_session, role=UserRole.VIEWER),
        "granted_supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "granted_quality": make_user(db_session, role=UserRole.QUALITY),
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
        "granted_viewer": make_user(db_session, role=UserRole.VIEWER),
        "granted_shipping": make_user(db_session, role=UserRole.SHIPPING),
    }
    for key, user in users.items():
        if key.startswith("granted_"):
            user.engineering_authorized = True
            user.engineering_authorized_at = datetime.utcnow()
            user.engineering_authorized_by = users["admin"].id
    db_session.commit()
    return users


@pytest.fixture
def files(tmp_path):
    root = tmp_path / "files"
    root.mkdir()
    return root


# --------------------------------------------------------------------------- records


def _part(db: Session, *, company_id: int = 1) -> Part:
    ensure_company(db, company_id)
    n = _next()
    part = Part(
        part_number=f"ENG-P-{n:05d}",
        name=f"Engineering gate bracket {n}",
        part_type="manufactured",
        unit_of_measure="each",
        revision="A",
        is_active=True,
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def _eco(db: Session, requested_by: int, status: ECOStatus = ECOStatus.DRAFT) -> EngineeringChangeOrder:
    n = _next()
    eco = EngineeringChangeOrder(
        eco_number=f"ECO-ENG-{n:05d}",
        title=f"Engineering gate change {n}",
        description="synthetic engineering gate fixture",
        eco_type=ECOType.DESIGN_CHANGE,
        priority=ECOPriority.MEDIUM,
        status=status,
        reason_for_change="synthetic reason",
        requested_by=requested_by,
        company_id=1,
    )
    db.add(eco)
    db.commit()
    db.refresh(eco)
    return eco


def _document(db: Session, files, level: str = "standard", *, work_order_id: Optional[int] = None) -> Document:
    n = _next()
    path = files / f"eng-gate-{n}.pdf"
    path.write_bytes(b"%PDF-1.4 engineering gate " + str(n).encode())
    document = Document(
        document_number=f"ENGDOC-{n:05d}",
        title=f"Engineering gate drawing {n}",
        revision="A",
        document_type=DocumentType.DRAWING,
        status="released",
        access_level=level,
        file_name=path.name,
        file_path=str(path),
        file_size=path.stat().st_size,
        mime_type="application/pdf",
        work_order_id=work_order_id,
        released_at=datetime.utcnow(),
        company_id=1,
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    return document


def _upload(client: TestClient, headers: dict, **values):
    data = {"title": "Engineering gate drawing", "document_type": "drawing", **{k: str(v) for k, v in values.items()}}
    return client.post(
        f"{API}/documents/upload",
        headers=headers,
        data=data,
        files={"file": ("gate.pdf", b"%PDF-1.4 synthetic gate", "application/pdf")},
    )


# --------------------------------------------------------------------------- the widened routes
#
# Each route is a callable (client, db, files, headers, actor) -> response, building its own fresh
# records so that a pass for one persona never changes the next persona's starting state. The
# ``actor`` is the user the headers belong to: approve needs a pending approval in that user's name.


@dataclass(frozen=True)
class WidenedRoute:
    name: str
    call: Callable
    quality_has_role: bool = False  # Quality already held upload before the grant existed
    is_write: bool = True  # the sheet export is a read: a read-only context may still GET it


def _revision_door(client, db, files, headers, actor):
    part = _part(db)
    return client.post(
        f"{API}/parts/{part.id}/revision",
        headers=headers,
        json={"new_revision": "B", "reason": "Customer drawing moved to rev B"},
    )


def _change_log_export(client, db, files, headers, actor):
    part = _part(db)
    return client.get(f"{API}/parts/{part.id}/change-log/export", headers=headers)


def _eco_create(client, db, files, headers, actor):
    return client.post(
        f"{ECO}/",
        headers=headers,
        json={
            "title": "Relieve the bracket edge",
            "description": "Add an edge break to the bracket flange",
            "eco_type": ECOType.DESIGN_CHANGE.value,
            "reason_for_change": "Sharp edge reported at assembly",
        },
    )


def _eco_update(client, db, files, headers, actor):
    eco = _eco(db, actor.id)
    return client.put(f"{ECO}/{eco.id}", headers=headers, json={"title": "Relieve the bracket edge, rev 2"})


def _eco_submit(client, db, files, headers, actor):
    eco = _eco(db, actor.id)
    return client.post(f"{ECO}/{eco.id}/submit", headers=headers)


def _independent_requester(db: Session) -> User:
    """Someone other than the actor: a grantee may never approve, nor name as approver, their own ECO."""
    return make_user(db, role=UserRole.MANAGER)


def _pending_approval(db: Session, eco: EngineeringChangeOrder, approver: User) -> ECOApproval:
    approval = ECOApproval(eco_id=eco.id, approver_id=approver.id, role="Engineering", status="pending", company_id=1)
    db.add(approval)
    db.commit()
    db.refresh(approval)
    return approval


def _eco_approve(client, db, files, headers, actor):
    eco = _eco(db, _independent_requester(db).id, ECOStatus.SUBMITTED)
    _pending_approval(db, eco, actor)
    return client.post(f"{ECO}/{eco.id}/approve", headers=headers, json={"status": "approved"})


def _eco_reject(client, db, files, headers, actor):
    eco = _eco(db, _independent_requester(db).id, ECOStatus.SUBMITTED)
    _pending_approval(db, eco, actor)
    return client.post(f"{ECO}/{eco.id}/reject", headers=headers, json={"status": "rejected", "comments": "Not yet"})


def _eco_implement(client, db, files, headers, actor):
    eco = _eco(db, actor.id, ECOStatus.APPROVED)
    return client.post(f"{ECO}/{eco.id}/implement", headers=headers)


def _eco_complete(client, db, files, headers, actor):
    eco = _eco(db, actor.id, ECOStatus.IN_IMPLEMENTATION)
    return client.post(f"{ECO}/{eco.id}/complete", headers=headers)


def _eco_add_approval(client, db, files, headers, actor):
    eco = _eco(db, _independent_requester(db).id)
    return client.post(f"{ECO}/{eco.id}/approvals", headers=headers, json={"approver_id": actor.id, "role": "Quality"})


def _eco_add_task(client, db, files, headers, actor):
    eco = _eco(db, actor.id)
    return client.post(f"{ECO}/{eco.id}/tasks", headers=headers, json={"description": "Update the drawing"})


def _eco_update_task(client, db, files, headers, actor):
    eco = _eco(db, actor.id)
    task = ECOImplementationTask(eco_id=eco.id, task_number=1, description="Update", status="pending", company_id=1)
    db.add(task)
    db.commit()
    return client.put(f"{ECO}/{eco.id}/tasks/{task.id}", headers=headers, json={"status": "in_progress"})


def _document_upload(client, db, files, headers, actor):
    return _upload(client, headers)


def _document_new_revision(client, db, files, headers, actor):
    predecessor = _document(db, files)
    return _upload(client, headers, previous_revision_id=predecessor.id, revision="B", revision_notes="Edge break")


def _document_attach_work_order(client, db, files, headers, actor):
    document = _document(db, files)
    work_order, _ = make_wo_with_operation(db, work_center=make_work_center(db))
    return client.post(
        f"{API}/documents/{document.id}/attach-work-order", headers=headers, json={"work_order_id": work_order.id}
    )


WIDENED_ROUTES: List[WidenedRoute] = [
    WidenedRoute("part_revision_door", _revision_door),
    WidenedRoute("eco_create", _eco_create),
    WidenedRoute("eco_update", _eco_update),
    WidenedRoute("eco_submit", _eco_submit),
    WidenedRoute("eco_approve", _eco_approve),
    WidenedRoute("eco_reject", _eco_reject),
    WidenedRoute("eco_implement", _eco_implement),
    WidenedRoute("eco_complete", _eco_complete),
    WidenedRoute("eco_add_approval", _eco_add_approval),
    WidenedRoute("eco_add_task", _eco_add_task),
    WidenedRoute("eco_update_task", _eco_update_task),
    WidenedRoute("document_upload", _document_upload, quality_has_role=True),
    WidenedRoute("document_new_revision", _document_new_revision, quality_has_role=True),
    WidenedRoute("document_attach_work_order", _document_attach_work_order, quality_has_role=True),
    WidenedRoute("change_log_export", _change_log_export, quality_has_role=True, is_write=False),
]
ROUTE_IDS = [route.name for route in WIDENED_ROUTES]
WRITE_ROUTES = [route for route in WIDENED_ROUTES if route.is_write]
WRITE_ROUTE_IDS = [route.name for route in WRITE_ROUTES]


def _call(route: WidenedRoute, client, db, files, headers, actor):
    db.expire_all()
    return route.call(client, db, files, headers, actor)


def test_the_route_list_is_every_route_wired_to_the_widened_gate():
    """A new route on ``require_role_or_engineering`` must be added here (and to the docs) too."""
    from app.main import app

    widened = set()
    for route in app.routes:
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        stack = list(dependant.dependencies)
        while stack:
            dep = stack.pop()
            if getattr(dep.call, "__name__", "") == "role_or_engineering_checker":
                for method in route.methods:
                    widened.add((method, route.path))
            stack.extend(dep.dependencies)
    assert widened == {
        ("POST", "/api/v1/parts/{part_id}/revision"),
        ("POST", "/api/v1/eco/eco/"),
        ("PUT", "/api/v1/eco/eco/{eco_id}"),
        ("POST", "/api/v1/eco/eco/{eco_id}/submit"),
        ("POST", "/api/v1/eco/eco/{eco_id}/approve"),
        ("POST", "/api/v1/eco/eco/{eco_id}/reject"),
        ("POST", "/api/v1/eco/eco/{eco_id}/implement"),
        ("POST", "/api/v1/eco/eco/{eco_id}/complete"),
        ("POST", "/api/v1/eco/eco/{eco_id}/approvals"),
        ("POST", "/api/v1/eco/eco/{eco_id}/tasks"),
        ("PUT", "/api/v1/eco/eco/{eco_id}/tasks/{task_id}"),
        ("POST", "/api/v1/documents/upload"),
        ("POST", "/api/v1/documents/{document_id}/attach-work-order"),
        ("GET", "/api/v1/parts/{part_id}/change-log/export"),
    }


# --------------------------------------------------------------------------- the role matrix


class TestRoleMatrix:
    @pytest.mark.parametrize("route", WIDENED_ROUTES, ids=ROUTE_IDS)
    @pytest.mark.parametrize("persona", ["admin", "manager", "platform_admin"])
    def test_admin_manager_and_platform_admin_are_unchanged(self, client, db_session, files, people, route, persona):
        response = _call(route, client, db_session, files, user_headers(people[persona]), people[persona])
        assert response.status_code == 200, (route.name, persona, response.text)

    @pytest.mark.parametrize("route", WIDENED_ROUTES, ids=ROUTE_IDS)
    @pytest.mark.parametrize("persona", ["supervisor", "quality", "operator", "viewer"])
    def test_without_the_grant_the_role_gate_is_unchanged(self, client, db_session, files, people, route, persona):
        response = _call(route, client, db_session, files, user_headers(people[persona]), people[persona])
        if persona == "quality" and route.quality_has_role:
            assert response.status_code == 200, (route.name, response.text)
        else:
            assert response.status_code == 403, (route.name, persona, response.text)
            assert response.json()["detail"] == INSUFFICIENT

    @pytest.mark.parametrize("route", WIDENED_ROUTES, ids=ROUTE_IDS)
    @pytest.mark.parametrize("persona", GRANTED_PERSONAS)
    def test_with_the_grant_every_role_passes(self, client, db_session, files, people, route, persona):
        response = _call(route, client, db_session, files, user_headers(people[persona]), people[persona])
        assert response.status_code == 200, (route.name, persona, response.text)

    def test_a_grantees_revision_bump_is_attributed_to_the_grantee(self, client, db_session, files, people):
        from app.models.audit_log import AuditLog
        from app.models.part_revision import PartRevision

        grantee = people["granted_operator"]
        part = _part(db_session)
        response = client.post(
            f"{API}/parts/{part.id}/revision",
            headers=user_headers(grantee),
            json={"new_revision": "B", "reason": "Rev B per customer drawing"},
        )
        assert response.status_code == 200, response.text
        db_session.expire_all()
        bump = db_session.query(PartRevision).filter(PartRevision.part_id == part.id, PartRevision.revision == "B")
        assert bump.one().reason == "Rev B per customer drawing"
        rows = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "part", AuditLog.resource_id == part.id, AuditLog.user_id == grantee.id)
            .all()
        )
        assert any((row.extra_data or {}).get("event") == "part_revision_bump" for row in rows)


# --------------------------------------------------------------------------- credentials that never carry the grant


def _api_token(client: TestClient, people: Dict[str, User], persona: str) -> dict:
    response = client.post(
        f"{API}/api-tokens/",
        headers=user_headers(people["admin"]),
        json={"user_id": people[persona].id, "label": f"gate bot {_next()}"},
    )
    assert response.status_code == 201, response.text
    return bearer(response.json()["token"])


class TestCredentialsNeverCarryTheGrant:
    @pytest.mark.parametrize("route", WIDENED_ROUTES, ids=ROUTE_IDS)
    def test_a_granted_operators_full_scope_api_token_is_refused(self, client, db_session, files, people, route):
        grantee = people["granted_operator"]
        token = _api_token(client, people, "granted_operator")
        refused = _call(route, client, db_session, files, token, grantee)
        assert refused.status_code == 403, (route.name, refused.text)
        assert refused.json()["detail"] == INSUFFICIENT
        # The same person in their own session passes the same route.
        own = _call(route, client, db_session, files, user_headers(grantee), grantee)
        assert own.status_code == 200, (route.name, own.text)

    def test_a_refused_token_writes_nothing(self, client, db_session, people):
        part = _part(db_session)
        token = _api_token(client, people, "granted_operator")
        refused = client.post(
            f"{API}/parts/{part.id}/revision", headers=token, json={"new_revision": "B", "reason": "bot bump"}
        )
        assert refused.status_code == 403
        db_session.expire_all()
        assert db_session.get(Part, part.id).revision == "A"
        before = db_session.query(EngineeringChangeOrder).count()
        assert _eco_create(client, db_session, None, token, people["granted_operator"]).status_code == 403
        assert db_session.query(EngineeringChangeOrder).count() == before

    @pytest.mark.parametrize("route", WIDENED_ROUTES, ids=ROUTE_IDS)
    def test_a_kiosk_badge_token_never_passes(self, client, db_session, files, people, route):
        grantee = people["granted_operator"]
        kiosk = bearer(create_access_token(subject=grantee.id, company_id=grantee.company_id, scope="kiosk"))
        response = _call(route, client, db_session, files, kiosk, grantee)
        assert response.status_code == 403, (route.name, response.text)

    @pytest.mark.parametrize("route", WRITE_ROUTES, ids=WRITE_ROUTE_IDS)
    def test_a_read_only_company_context_still_blocks_writes(self, client, db_session, files, people, route):
        grantee = people["granted_supervisor"]
        read_only = bearer(create_access_token(subject=grantee.id, company_id=grantee.company_id, read_only=True))
        response = _call(route, client, db_session, files, read_only, grantee)
        assert response.status_code == 403, (route.name, response.text)

    @pytest.mark.parametrize("route", WIDENED_ROUTES, ids=ROUTE_IDS)
    def test_a_deactivated_grantee_is_refused(self, client, db_session, files, people, route):
        grantee = people["granted_supervisor"]
        headers = user_headers(grantee)
        grantee.is_active = False  # the flag left set on purpose: is_active alone must refuse
        db_session.commit()
        response = _call(route, client, db_session, files, headers, grantee)
        assert response.status_code == 403, (route.name, response.text)

    @pytest.mark.parametrize("route", WIDENED_ROUTES, ids=ROUTE_IDS)
    def test_a_grantee_cannot_carry_the_grant_into_another_company(self, client, db_session, files, people, route):
        ensure_company(db_session, 2)
        grantee = people["granted_supervisor"]
        foreign = user_headers(grantee, active_company_id=2)
        response = _call(route, client, db_session, files, foreign, grantee)
        assert response.status_code in (401, 403), (route.name, response.text)


class TestGrantIsReadAtCheckTime:
    @pytest.mark.parametrize("route", WIDENED_ROUTES, ids=ROUTE_IDS)
    def test_one_jwt_passes_while_granted_and_is_refused_once_revoked(self, client, db_session, files, people, route):
        supervisor = people["supervisor"]
        headers = user_headers(supervisor)  # minted once, used throughout
        admin = user_headers(people["admin"])
        url = f"{API}/users/{supervisor.id}/engineering-authorization"

        assert _call(route, client, db_session, files, headers, supervisor).status_code == 403
        grant = client.put(url, headers=admin, json={"engineering_authorized": True, "reason": "Owns ECO backlog"})
        assert grant.status_code == 200, grant.text
        assert _call(route, client, db_session, files, headers, supervisor).status_code == 200
        revoke = client.put(url, headers=admin, json={"engineering_authorized": False, "reason": "Moved to nights"})
        assert revoke.status_code == 200, revoke.text
        assert _call(route, client, db_session, files, headers, supervisor).status_code == 403


# --------------------------------------------------------------------------- left alone


def _work_order(db: Session):
    work_order, _ = make_wo_with_operation(db, work_center=make_work_center(db))
    return work_order


class TestLeftAloneRoutes:
    @pytest.mark.parametrize("persona", ["granted_supervisor", "granted_operator"])
    def test_access_level_and_delete_stay_role_only(self, client, db_session, files, people, persona):
        headers = user_headers(people[persona])
        document = _document(db_session, files)

        access = client.post(
            f"{API}/documents/{document.id}/access-level",
            headers=headers,
            json={"access_level": "restricted", "reason": "Customer proprietary"},
        )
        assert access.status_code == 403, access.text
        delete = client.delete(f"{API}/documents/{document.id}", headers=headers)
        assert delete.status_code == 403, delete.text

        db_session.expire_all()
        stored = db_session.get(Document, document.id)
        assert stored is not None  # not deleted
        assert stored.access_level == "standard"


def _hank_attach(client: TestClient, headers: dict, document_id: int, work_order_id: int):
    return client.post(
        f"{API}/hank/tasks",
        headers=headers,
        json={
            "expected_company_id": 1,
            "request_key": str(uuid4()),
            "kind": "attach_document",
            "input": {"document_id": document_id, "work_order_id": work_order_id},
        },
    )


class TestHankAttachAgreesWithAttachWorkOrder:
    """Hank ``attach_document`` is ``attach-work-order`` through another door: both take the grant."""

    @pytest.mark.parametrize(
        "persona, allowed",
        [
            ("admin", True),
            ("manager", True),
            ("quality", True),
            ("granted_quality", True),
            ("supervisor", False),
            ("granted_supervisor", True),
            ("operator", False),
            ("granted_operator", True),
            ("viewer", False),
            ("granted_viewer", True),
            ("granted_operator_api_token", False),
        ],
    )
    def test_both_doors_answer_the_same(self, client, db_session, files, people, persona, allowed):
        if persona.endswith("_api_token"):
            persona = persona.removesuffix("_api_token")
            headers = _api_token(client, people, persona)
        else:
            headers = user_headers(people[persona])
        work_order = _work_order(db_session)

        hank_document = _document(db_session, files)
        hank = _hank_attach(client, headers, hank_document.id, work_order.id)
        route_document = _document(db_session, files)
        route = client.post(
            f"{API}/documents/{route_document.id}/attach-work-order",
            headers=headers,
            json={"work_order_id": work_order.id},
        )

        if allowed:
            assert hank.status_code == 200, hank.text
            assert hank.json()["status"] == "awaiting_review"
            assert route.status_code == 200, route.text
        else:
            assert hank.status_code == 403, hank.text
            assert route.status_code == 403, route.text
            db_session.expire_all()
            assert db_session.query(HankTask).filter(HankTask.owner_id == people[persona].id).count() == 0
            assert db_session.get(Document, route_document.id).work_order_id is None

    def test_hank_offers_attach_document_to_a_grantee_only(self, client, db_session, people):
        granted = client.get(f"{API}/hank/capabilities", headers=user_headers(people["granted_supervisor"]))
        assert granted.status_code == 200, granted.text
        assert "attach_document" in granted.json()["allowed_kinds"]
        plain = client.get(f"{API}/hank/capabilities", headers=user_headers(people["supervisor"]))
        assert plain.status_code == 200, plain.text
        assert "attach_document" not in plain.json()["allowed_kinds"]

    def test_hank_never_offers_attach_document_to_a_grantees_api_token(self, client, db_session, people):
        token = _api_token(client, people, "granted_operator")
        response = client.get(f"{API}/hank/capabilities", headers=token)
        assert response.status_code == 200, response.text
        assert "attach_document" not in response.json()["allowed_kinds"]

    @staticmethod
    def _execute(client: TestClient, headers: dict, task: dict):
        return client.post(
            f"{API}/hank/tasks/{task['id']}/execute",
            headers=headers,
            json={"expected_company_id": 1, "expected_version": task["version"]},
        )

    def test_a_grantee_executes_the_attach(self, client, db_session, files, people):
        headers = user_headers(people["granted_operator"])
        document = _document(db_session, files)
        work_order = _work_order(db_session)
        prepared = _hank_attach(client, headers, document.id, work_order.id)
        assert prepared.status_code == 200, prepared.text
        executed = self._execute(client, headers, prepared.json())
        assert executed.status_code == 200, executed.text
        assert executed.json()["status"] == "completed"
        db_session.expire_all()
        assert db_session.get(Document, document.id).work_order_id == work_order.id

    def test_a_grant_revoked_between_prepare_and_execute_refuses_execute(self, client, db_session, files, people):
        grantee = people["granted_supervisor"]
        headers = user_headers(grantee)
        document = _document(db_session, files)
        prepared = _hank_attach(client, headers, document.id, _work_order(db_session).id)
        assert prepared.status_code == 200, prepared.text
        grantee.engineering_authorized = False
        db_session.commit()
        executed = self._execute(client, headers, prepared.json())
        assert executed.status_code == 403, executed.text
        db_session.expire_all()
        assert db_session.get(Document, document.id).work_order_id is None


# --------------------------------------------------------------------------- limits the grant carries


ECO_GRANTEES = ("granted_supervisor", "granted_operator")


class TestGrantDoesNotWaiveIndependentReview:
    """A caller passing ONLY by the grant never approves their own ECO (AS9100D 8.3.6 / 8.5.6)."""

    @pytest.mark.parametrize("persona", ECO_GRANTEES)
    def test_a_grantee_cannot_approve_an_eco_they_requested(self, client, db_session, people, persona):
        actor = people[persona]
        eco = _eco(db_session, actor.id, ECOStatus.SUBMITTED)
        approval = _pending_approval(db_session, eco, actor)

        response = client.post(f"{ECO}/{eco.id}/approve", headers=user_headers(actor), json={"status": "approved"})

        assert response.status_code == 403, response.text
        assert "independent approver" in response.json()["detail"]
        db_session.expire_all()
        assert db_session.get(ECOApproval, approval.id).status == "pending"
        assert db_session.get(EngineeringChangeOrder, eco.id).status == ECOStatus.SUBMITTED

    def test_the_role_path_is_unchanged_for_a_manager_approving_their_own_eco(self, client, db_session, people):
        manager = people["manager"]
        eco = _eco(db_session, manager.id, ECOStatus.SUBMITTED)
        _pending_approval(db_session, eco, manager)
        response = client.post(f"{ECO}/{eco.id}/approve", headers=user_headers(manager), json={"status": "approved"})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == ECOStatus.APPROVED.value

    @pytest.mark.parametrize("persona", ECO_GRANTEES)
    def test_a_grantee_cannot_name_the_requester_as_approver(self, client, db_session, people, persona):
        actor = people[persona]
        for requester in (actor, _independent_requester(db_session)):
            eco = _eco(db_session, requester.id)
            response = client.post(
                f"{ECO}/{eco.id}/approvals",
                headers=user_headers(actor),
                json={"approver_id": requester.id, "role": "Engineering"},
            )
            assert response.status_code == 403, response.text
            db_session.expire_all()
            assert db_session.query(ECOApproval).filter(ECOApproval.eco_id == eco.id).count() == 0
        # Naming somebody independent still works.
        eco = _eco(db_session, actor.id)
        other = _independent_requester(db_session)
        response = client.post(
            f"{ECO}/{eco.id}/approvals",
            headers=user_headers(actor),
            json={"approver_id": other.id, "role": "Engineering"},
        )
        assert response.status_code == 200, response.text

    def test_an_admin_may_still_name_the_requester_as_approver(self, client, db_session, people):
        eco = _eco(db_session, people["granted_operator"].id)
        response = client.post(
            f"{ECO}/{eco.id}/approvals",
            headers=user_headers(people["admin"]),
            json={"approver_id": people["granted_operator"].id, "role": "Engineering"},
        )
        assert response.status_code == 200, response.text

    @pytest.mark.parametrize("persona", ECO_GRANTEES)
    @pytest.mark.parametrize("status", [ECOStatus.SUBMITTED, ECOStatus.APPROVED, ECOStatus.IN_IMPLEMENTATION])
    def test_a_grantee_without_a_pending_approval_cannot_reject(self, client, db_session, people, persona, status):
        eco = _eco(db_session, _independent_requester(db_session).id, status)
        response = client.post(
            f"{ECO}/{eco.id}/reject",
            headers=user_headers(people[persona]),
            json={"status": "rejected", "comments": "Not yet"},
        )
        assert response.status_code == 403, response.text
        db_session.expire_all()
        assert db_session.get(EngineeringChangeOrder, eco.id).status == status
        assert db_session.query(ECOApproval).filter(ECOApproval.eco_id == eco.id).count() == 0

    def test_an_admin_without_a_pending_approval_still_rejects(self, client, db_session, people):
        eco = _eco(db_session, _independent_requester(db_session).id, ECOStatus.APPROVED)
        response = client.post(
            f"{ECO}/{eco.id}/reject",
            headers=user_headers(people["admin"]),
            json={"status": "rejected", "comments": "Not yet"},
        )
        assert response.status_code == 200, response.text


def _vendor(db: Session) -> Vendor:
    n = _next()
    vendor = Vendor(code=f"ENG-V-{n:05d}", name=f"Fictional Plating {n}", is_active=True, company_id=1)
    db.add(vendor)
    db.commit()
    db.refresh(vendor)
    return vendor


class TestGrantUploadDoesNotLinkVendors:
    """A fresh upload by a grant-only caller may link a work order (owner decision 2026-12-10) but no
    vendor; a revision keeps its links."""

    @pytest.mark.parametrize("persona", ["granted_supervisor", "granted_operator", "granted_viewer"])
    def test_a_grantee_cannot_link_a_vendor_on_a_fresh_upload(self, client, db_session, files, people, persona):
        vendor = _vendor(db_session)
        before = db_session.query(Document).count()
        response = _upload(client, user_headers(people[persona]), vendor_id=vendor.id)
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == documents_router.GRANT_UPLOAD_LINK_DETAIL
        assert "not to a vendor" in response.json()["detail"]
        db_session.expire_all()
        assert db_session.query(Document).count() == before

    @pytest.mark.parametrize("persona", ["granted_supervisor", "granted_operator", "granted_viewer"])
    def test_a_grantee_links_a_work_order_on_a_fresh_upload(self, client, db_session, files, people, persona):
        work_order = _work_order(db_session)
        response = _upload(client, user_headers(people[persona]), work_order_id=work_order.id)
        assert response.status_code == 200, response.text
        assert response.json()["work_order_id"] == work_order.id

    @pytest.mark.parametrize("persona", ["supervisor", "operator", "viewer"])
    def test_without_the_grant_a_work_order_upload_is_still_refused(self, client, db_session, files, people, persona):
        work_order = _work_order(db_session)
        response = _upload(client, user_headers(people[persona]), work_order_id=work_order.id)
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == INSUFFICIENT

    def test_a_grantees_api_token_cannot_upload_to_a_work_order(self, client, db_session, files, people):
        work_order = _work_order(db_session)
        token = _api_token(client, people, "granted_operator")
        response = _upload(client, token, work_order_id=work_order.id)
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == INSUFFICIENT

    @pytest.mark.parametrize("persona", ["quality", "granted_quality", "manager"])
    @pytest.mark.parametrize("link", ["work_order_id", "vendor_id"])
    def test_a_document_control_role_still_links(self, client, db_session, files, people, persona, link):
        target = _work_order(db_session) if link == "work_order_id" else _vendor(db_session)
        response = _upload(client, user_headers(people[persona]), **{link: target.id})
        assert response.status_code == 200, response.text
        assert response.json()[link] == target.id

    def test_a_grantees_unlinked_upload_still_passes(self, client, db_session, files, people):
        response = _upload(client, user_headers(people["granted_operator"]))
        assert response.status_code == 200, response.text

    def test_a_grantees_revision_inherits_its_predecessors_work_order(self, client, db_session, files, people):
        work_order = _work_order(db_session)
        predecessor = _document(db_session, files, work_order_id=work_order.id)
        response = _upload(
            client,
            user_headers(people["granted_operator"]),
            previous_revision_id=predecessor.id,
            work_order_id=work_order.id,
            revision="B",
            revision_notes="Edge break",
        )
        assert response.status_code == 200, response.text
        assert response.json()["work_order_id"] == work_order.id


# --------------------------------------------------------------------------- visibility is not widened


RESTRICTED_BLIND_GRANTEES = ("granted_operator", "granted_viewer", "granted_shipping")


class TestRestrictedVisibilityIsNotWidened:
    @pytest.mark.parametrize("persona", RESTRICTED_BLIND_GRANTEES)
    def test_a_grantee_still_cannot_open_or_list_a_restricted_document(
        self, client, db_session, files, people, persona
    ):
        restricted = _document(db_session, files, "restricted")
        standard = _document(db_session, files, "standard")
        headers = user_headers(people[persona])

        assert client.get(f"{API}/documents/{restricted.id}", headers=headers).status_code == 404
        assert client.get(f"{API}/documents/{standard.id}", headers=headers).status_code == 200
        listed = client.get(f"{API}/documents/", headers=headers, params={"limit": 500})
        assert listed.status_code == 200, listed.text
        ids = {row["id"] for row in listed.json()}
        assert standard.id in ids and restricted.id not in ids
        # A role that sees restricted documents does see it: the 404 above is the grant not
        # widening visibility, not a missing row.
        manager = user_headers(people["manager"])
        assert client.get(f"{API}/documents/{restricted.id}", headers=manager).status_code == 200

    @pytest.mark.parametrize("persona", RESTRICTED_BLIND_GRANTEES)
    def test_a_grantee_cannot_revise_a_restricted_predecessor(self, client, db_session, files, people, persona):
        restricted = _document(db_session, files, "restricted")
        before = db_session.query(Document).count()
        response = _upload(client, user_headers(people[persona]), previous_revision_id=restricted.id, revision="B")
        assert response.status_code == 404, response.text
        db_session.expire_all()
        assert db_session.query(Document).count() == before
        assert db_session.query(Document).filter(Document.previous_revision_id == restricted.id).count() == 0
