"""The kiosk's "my suggestions" read (PR 8): ``GET /shop-floor/my-change-suggestions``.

Covers the credential grid (incl. the owner's 2026-12-11 Q1 ruling: a crew badge token minted
without a PIN gets no response TEXT), "me" + tenant isolation, the never-the-description payload,
the window / limit / sort / NEW rules, workbook-imported rows (Q10), pure-read and the query bound.

Every name and value here is synthetic (ZZ-100-TEST-A, TU-1000-A, badge 9001, initials xyz).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Optional

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session, object_session

from app.core.credentials import API_TOKEN_PART_CHANGE
from app.core.floor_pin import floor_pin_stamp, hash_floor_pin
from app.core.security import create_access_token
from app.mcp.catalog import EXCLUDED_OPERATIONS, PART_CHANGE_FLOOR_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.user import User, UserRole
from app.services import part_change_my_suggestions as view
from tests.api.export_control_helpers import issue_token
from tests.api.kiosk_test_helpers import (
    _next,
    bearer,
    ensure_company,
    kiosk_token_for,
    make_kiosk_station,
    make_user,
    mint_badge_token,
    user_headers,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

URL = "/api/v1/shop-floor/my-change-suggestions"
ITEM_KEYS = {
    "id",
    "label",
    "title",
    "status",
    "part_number",
    "part_revision",
    "work_order_number",
    "unit_number",
    "created_at",
    "has_response",
    "response_text",
    "response_text_withheld",
    "response_by_name",
    "response_on",
    "responded_at",
    "last_activity_at",
    "has_new_response",
}


def _token(user: User, *, scope: Optional[str], pin: bool) -> dict:
    """A badge sign-on; with ``pin`` the user gets a floor PIN and the token its ``pst`` stamp."""
    if not pin:
        return bearer(
            create_access_token(subject=user.id, company_id=user.company_id, scope=scope, auth_methods=["badge"])
        )
    db = object_session(user)
    user.floor_pin_hash = hash_floor_pin("482913")
    user.floor_pin_set_at = datetime.utcnow()
    db.commit()
    db.refresh(user)
    return bearer(
        create_access_token(
            subject=user.id,
            company_id=user.company_id,
            scope=scope,
            auth_methods=["badge", "pin"],
            pin_set_stamp=floor_pin_stamp(user.floor_pin_set_at),
        )
    )


def _badge_token(user: User, *, pin: bool = False) -> dict:
    """What ``POST /auth/kiosk-badge-token`` mints for a crew-station badge scan."""
    return _token(user, scope="kiosk", pin=pin)


def _kiosk_session(user: User, *, pin: bool = False) -> dict:
    """What ``POST /auth/employee-login`` mints for the single-operator ``/kiosk``."""
    return _token(user, scope=None, pin=pin)


def _part(db: Session, *, company_id: int = 1, deleted: bool = False) -> Part:
    ensure_company(db, company_id)
    n = _next()
    part = Part(
        part_number=f"ZZ-{n:03d}-TEST-A",
        name=f"Test unit {n}",
        part_type="manufactured",
        unit_of_measure="each",
        revision="A",
        is_active=True,
        is_deleted=deleted,
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    return part


def _entry(
    db: Session,
    author: Optional[User],
    *,
    part: Optional[Part] = None,
    company_id: int = 1,
    kind: str = "floor_suggestion",
    status: str = "open",
    source: str = "kiosk",
    created_at: Optional[datetime] = None,
    title: Optional[str] = "Add a chamfer",
    description: str = "SECRET-DESCRIPTION-CANARY",
    response_text: Optional[str] = None,
    response_by: Optional[int] = None,
    response_on: Optional[date] = None,
    implemented_by: Optional[int] = None,
    unit: Optional[str] = "TU-1000-A",
    document_id: Optional[int] = None,
) -> PartChangeEntry:
    part = part or _part(db, company_id=company_id)
    created_at = created_at or datetime.utcnow()
    entry = PartChangeEntry(
        company_id=company_id,
        part_id=part.id,
        part_revision="A",
        kind=kind,
        status=status,
        title=title,
        description=description,
        author_id=author.id if author else None,
        legacy_initials=None if author else "xyz",
        occurred_on=created_at.date(),
        response_text=response_text,
        response_by=response_by,
        response_on=response_on,
        implemented_by_entry_id=implemented_by,
        unit_number=unit,
        document_id=document_id,
        source=source,
        scope="all_units",
        created_by=author.id if author else None,
        created_at=created_at,
        updated_at=created_at,
    )
    db.add(entry)
    db.commit()
    return entry


def _event(db: Session, entry: PartChangeEntry, actor: User, *, kind: str, at: datetime, body: Optional[str] = None):
    row = PartChangeEvent(
        company_id=entry.company_id,
        entry_id=entry.id,
        kind=kind,
        body=body,
        actor_id=actor.id,
        actor_name=actor.full_name,
        occurred_on=at.date(),
        changes={},
        created_at=at,
    )
    db.add(row)
    db.commit()
    return row


def _respond(db: Session, entry: PartChangeEntry, responder: User, *, at: datetime, text: str = "Will do."):
    entry.response_text = text
    entry.response_by = responder.id
    entry.response_on = at.date()
    db.commit()
    return _event(db, entry, responder, kind="responded", at=at, body=text)


def _engineering_change(db: Session, part: Part, author: User) -> PartChangeEntry:
    return _entry(db, author, part=part, kind="engineering_change", status="recorded", source="app")


def _ids(response) -> list:
    return [item["id"] for item in response.json()["items"]]


# --------------------------------------------------------------------------- credentials


class TestCredentials:
    def test_kiosk_sessions_and_badge_tokens_read_their_own_rows(self, client, db_session):
        operator = make_user(db_session, employee_id=f"9001-{_next()}")
        mine = _entry(db_session, operator)
        # Badge-only first: once the user holds a floor PIN, a badge-only session must re-sign in.
        for mint in (
            lambda: _kiosk_session(operator),
            lambda: _badge_token(operator),
            lambda: _kiosk_session(operator, pin=True),
            lambda: _badge_token(operator, pin=True),
        ):
            response = client.get(URL, headers=mint())
            assert response.status_code == 200, response.text
            assert _ids(response) == [mine.id]

    def test_office_admin_sees_only_own_rows(self, client, db_session):
        admin = make_user(db_session, role=UserRole.ADMIN)
        operator = make_user(db_session)
        own = _entry(db_session, admin, source="app")
        _entry(db_session, operator)
        response = client.get(URL, headers=user_headers(admin))
        assert response.status_code == 200, response.text
        assert _ids(response) == [own.id]

    def test_station_token_is_401(self, client, db_session):
        station = make_kiosk_station(db_session)
        response = client.get(URL, headers=bearer(kiosk_token_for(station)))
        assert response.status_code == 401, response.text

    def test_full_and_read_only_api_tokens_are_403(self, client, db_session):
        admin = make_user(db_session, role=UserRole.ADMIN)
        operator = make_user(db_session)
        _entry(db_session, operator)
        for extra in ({}, {"scope": "read_only", "ai_external": False}):
            _id, token = issue_token(client, user_headers(admin), operator, **extra)
            response = client.get(URL, headers=bearer(token))
            assert response.status_code == 403, response.text
            assert response.json()["detail"] == API_TOKEN_PART_CHANGE

    def test_ai_external_api_token_is_403(self, client, db_session):
        admin = make_user(db_session, role=UserRole.ADMIN)
        operator = make_user(db_session)
        _id, token = issue_token(client, user_headers(admin), operator, scope="read_only", ai_external=True)
        assert client.get(URL, headers=bearer(token)).status_code == 403

    def test_badge_token_is_still_fenced_off_the_change_log(self, client, db_session):
        operator = make_user(db_session)
        response = client.get("/api/v1/part-change-log", headers=_badge_token(operator))
        assert response.status_code == 403


class TestResponseTextPinGate:
    """Owner Q1 (2026-12-11): the SERVER withholds the text from a badge-only crew token."""

    def _answered(self, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN, first_name="Eng", last_name="Xyz")
        entry = _entry(db_session, operator)
        _respond(db_session, entry, engineer, at=datetime.utcnow(), text="Use <REF> dims")
        return operator, entry

    def test_badge_only_crew_token_gets_no_text(self, client, db_session):
        operator, _ = self._answered(db_session)
        (item,) = client.get(URL, headers=_badge_token(operator)).json()["items"]
        assert item["response_text"] is None
        assert item["response_text_withheld"] is True
        assert item["has_response"] is True
        assert item["has_new_response"] is True
        # The whole response snapshot is omitted, not only the text: who answered and when stay off
        # the shared tablet too.
        assert item["response_by_name"] is None
        assert item["responded_at"] is None
        assert item["response_on"] is None
        assert "Use <REF> dims" not in str(item)

    def test_badge_only_crew_counts_still_carry_the_new_signal(self, client, db_session):
        operator, _ = self._answered(db_session)
        body = client.get(URL, headers=_badge_token(operator)).json()
        assert body["new_response_count"] == 1

    def test_badge_and_pin_crew_token_gets_the_text(self, client, db_session):
        operator, _ = self._answered(db_session)
        (item,) = client.get(URL, headers=_badge_token(operator, pin=True)).json()["items"]
        assert item["response_text"] == "Use <REF> dims"
        assert item["response_text_withheld"] is False
        assert item["response_by_name"] == "Eng Xyz"
        assert item["responded_at"] is not None
        assert item["response_on"] is not None

    def test_badge_only_kiosk_session_gets_the_text(self, client, db_session):
        operator, _ = self._answered(db_session)
        (item,) = client.get(URL, headers=_kiosk_session(operator)).json()["items"]
        assert item["response_text"] == "Use <REF> dims"

    def test_responder_name_survives_a_blank_first_name(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN, last_name="Xyz")
        engineer.first_name = ""
        db_session.commit()
        entry = _entry(db_session, operator)
        _respond(db_session, entry, engineer, at=datetime.utcnow(), text="Noted")
        (item,) = client.get(URL, headers=_kiosk_session(operator)).json()["items"]
        assert item["response_by_name"] == "Xyz"

    def test_unanswered_is_not_withheld(self, client, db_session):
        operator = make_user(db_session)
        _entry(db_session, operator)
        (item,) = client.get(URL, headers=_badge_token(operator)).json()["items"]
        assert item["has_response"] is False and item["response_text_withheld"] is False


# --------------------------------------------------------------------------- isolation and content


class TestIsolation:
    def test_only_own_live_suggestions_in_the_active_company(self, client, db_session):
        operator = make_user(db_session)
        other = make_user(db_session)
        mine = _entry(db_session, operator)
        _entry(db_session, other)
        _engineering_change(db_session, _part(db_session), operator)
        _entry(db_session, operator, part=_part(db_session, deleted=True))
        # A foreign tenant's row carrying the same author id.
        ensure_company(db_session, 2)
        _entry(db_session, operator, company_id=2)
        assert _ids(client.get(URL, headers=_kiosk_session(operator))) == [mine.id]

    def test_app_and_kiosk_sources_both_count(self, client, db_session):
        operator = make_user(db_session)
        a = _entry(db_session, operator, source="app")
        k = _entry(db_session, operator, source="kiosk")
        assert set(_ids(client.get(URL, headers=_kiosk_session(operator)))) == {a.id, k.id}


class TestContent:
    def test_never_the_description_or_photo(self, client, db_session):
        operator = make_user(db_session)
        entry = _entry(db_session, operator)
        response = client.get(URL, headers=_kiosk_session(operator))
        assert "SECRET-DESCRIPTION-CANARY" not in response.text
        (item,) = response.json()["items"]
        assert set(item) == ITEM_KEYS
        assert item["label"] == f"CL-{entry.id:04d}"
        assert item["part_number"].startswith("ZZ-") and item["unit_number"] == "TU-1000-A"
        assert set(response.json()) == {"items", "open_count", "new_response_count", "server_time"}

    def test_datetimes_are_z_and_response_on_is_a_date(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        entry = _entry(db_session, operator)
        _respond(db_session, entry, engineer, at=datetime.utcnow())
        body = client.get(URL, headers=_kiosk_session(operator)).json()
        (item,) = body["items"]
        for key in ("created_at", "responded_at", "last_activity_at"):
            assert item[key].endswith("Z"), item[key]
        assert body["server_time"].endswith("Z")
        assert len(item["response_on"]) == 10

    def test_responded_at_is_the_latest_response(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        now = datetime.utcnow()
        entry = _entry(db_session, operator, created_at=now - timedelta(days=5))
        _respond(db_session, entry, engineer, at=now - timedelta(days=4), text="first")
        second = _respond(db_session, entry, engineer, at=now - timedelta(hours=1), text="second")
        (item,) = client.get(URL, headers=_kiosk_session(operator)).json()["items"]
        assert item["responded_at"].startswith(second.created_at.isoformat()[:19])
        assert item["response_text"] == "second"


# --------------------------------------------------------------------------- window, sort, new


class TestWindow:
    def test_open_rows_whatever_their_age(self, client, db_session):
        operator = make_user(db_session)
        old = _entry(db_session, operator, created_at=datetime.utcnow() - timedelta(days=200))
        assert _ids(client.get(URL, headers=_kiosk_session(operator))) == [old.id]

    def test_rejected_inside_and_outside_30_days(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        now = datetime.utcnow()
        stale = _entry(db_session, operator, status="rejected", created_at=now - timedelta(days=60))
        _respond(db_session, stale, engineer, at=now - timedelta(days=31))
        fresh = _entry(db_session, operator, status="rejected", created_at=now - timedelta(days=60))
        _respond(db_session, fresh, engineer, at=now - timedelta(days=29))
        assert _ids(client.get(URL, headers=_kiosk_session(operator))) == [fresh.id]

    def test_implemented_inside_the_window(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        change = _engineering_change(db_session, part, operator)
        now = datetime.utcnow()
        entry = _entry(
            db_session,
            operator,
            part=part,
            status="implemented",
            implemented_by=change.id,
            created_at=now - timedelta(days=50),
        )
        _event(db_session, entry, operator, kind="status_changed", at=now - timedelta(days=2))
        (item,) = client.get(URL, headers=_kiosk_session(operator)).json()["items"]
        assert item["id"] == entry.id and item["status"] == "implemented"

    def test_limit_bounds(self, client, db_session):
        operator = make_user(db_session)
        headers = _kiosk_session(operator)
        assert client.get(URL, params={"limit": 0}, headers=headers).status_code == 422
        assert client.get(URL, params={"limit": 51}, headers=headers).status_code == 422

    def test_counts_cover_the_whole_window(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        for _ in range(3):
            entry = _entry(db_session, operator)
            _respond(db_session, entry, engineer, at=datetime.utcnow())
        body = client.get(URL, params={"limit": 1}, headers=_kiosk_session(operator)).json()
        assert len(body["items"]) == 1
        assert body["open_count"] == 3 and body["new_response_count"] == 3

    def test_open_count_includes_approved_not_closed(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        for status in ("open", "under_review", "approved"):
            _entry(db_session, operator, status=status)
        rejected = _entry(db_session, operator, status="rejected")
        _respond(db_session, rejected, engineer, at=datetime.utcnow())
        assert client.get(URL, headers=_kiosk_session(operator)).json()["open_count"] == 3


class TestSortAndNew:
    def test_new_first_then_activity_then_id(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        now = datetime.utcnow()
        older_new = _entry(db_session, operator, created_at=now - timedelta(days=10))
        _respond(db_session, older_new, engineer, at=now - timedelta(hours=60))
        recent_plain = _entry(db_session, operator, created_at=now - timedelta(hours=1))
        same_a = _entry(db_session, operator, created_at=now - timedelta(days=3))
        same_b = _entry(db_session, operator, created_at=same_a.created_at)
        assert _ids(client.get(URL, headers=_kiosk_session(operator))) == [
            older_new.id,
            recent_plain.id,
            same_b.id,
            same_a.id,
        ]

    def test_new_flag_72_hour_edge_with_frozen_clock(self, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        now = datetime(2026, 12, 11, 12, 0, 0)
        a = _entry(db_session, operator, created_at=now - timedelta(days=5))
        _respond(db_session, a, engineer, at=now - timedelta(hours=71))
        b = _entry(db_session, operator, created_at=now - timedelta(days=5))
        _respond(db_session, b, engineer, at=now - timedelta(hours=73))
        c = _entry(db_session, operator, created_at=now - timedelta(days=5))
        flags = {i.id: i.has_new_response for i in view.my_suggestions(db_session, 1, operator, now=now).items}
        assert flags == {a.id: True, b.id: False, c.id: False}


# --------------------------------------------------------------------------- imported rows (Q10)


class TestImportedRows:
    def _imported(self, db_session, operator, engineer, *, status: str, implemented_by: Optional[int] = None):
        at = datetime.utcnow() - timedelta(hours=1)
        entry = _entry(
            db_session,
            operator,
            status=status,
            source="import",
            created_at=at,
            response_text="sheet answer",
            response_by=engineer.id,
            response_on=date(2026, 1, 5),
            implemented_by=implemented_by,
        )
        # The import stamps the sheet's response with the entry's own created_at.
        _event(db_session, entry, engineer, kind="responded", at=at, body="sheet answer")
        return entry

    def test_sheet_answer_is_never_new(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        entry = self._imported(db_session, operator, engineer, status="open")
        (item,) = client.get(URL, headers=_kiosk_session(operator)).json()["items"]
        assert item["id"] == entry.id
        assert item["responded_at"] is None and item["has_new_response"] is False
        assert item["response_on"] == "2026-01-05" and item["has_response"] is True

    def test_imported_closed_rows_are_hidden(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        part_change = _engineering_change(db_session, _part(db_session), operator)
        self._imported(db_session, operator, engineer, status="rejected")
        part = db_session.get(Part, part_change.part_id)
        at = datetime.utcnow() - timedelta(hours=1)
        _entry(
            db_session,
            operator,
            part=part,
            status="implemented",
            source="import",
            created_at=at,
            implemented_by=part_change.id,
        )
        assert _ids(client.get(URL, headers=_kiosk_session(operator))) == []

    def test_a_live_respond_on_an_imported_row_counts(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        entry = self._imported(db_session, operator, engineer, status="rejected")
        live = _respond(db_session, entry, engineer, at=datetime.utcnow())
        (item,) = client.get(URL, headers=_kiosk_session(operator)).json()["items"]
        assert item["has_new_response"] is True
        assert item["responded_at"].startswith(live.created_at.isoformat()[:19])


# --------------------------------------------------------------------------- pure read, query bound, MCP


class TestPureReadAndBound:
    def test_get_writes_nothing(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        entry = _entry(db_session, operator)
        _respond(db_session, entry, engineer, at=datetime.utcnow())
        before = (db_session.query(AuditLog).count(), db_session.query(PartChangeEvent).count(), entry.version)
        assert client.get(URL, headers=_kiosk_session(operator)).status_code == 200
        db_session.expire_all()
        after = (
            db_session.query(AuditLog).count(),
            db_session.query(PartChangeEvent).count(),
            db_session.get(PartChangeEntry, entry.id).version,
        )
        assert after == before

    def test_statement_count_is_constant(self, db_session):
        def count_for(rows: int) -> int:
            operator = make_user(db_session)
            engineer = make_user(db_session, role=UserRole.ADMIN)
            for _ in range(rows):
                entry = _entry(db_session, operator)
                _respond(db_session, entry, engineer, at=datetime.utcnow())
            db_session.expire_all()
            operator_id = operator.id  # reload outside the counted window
            assert operator_id
            seen = []

            def listener(*_args, **_kwargs):
                seen.append(1)

            bind = db_session.get_bind()
            sa_event.listen(bind, "before_cursor_execute", listener)
            try:
                result = view.my_suggestions(db_session, 1, operator)
            finally:
                sa_event.remove(bind, "before_cursor_execute", listener)
            assert len(result.items) == rows
            return len(seen)

        assert count_for(1) == count_for(20) == 1

    def test_route_is_excluded_from_mcp(self):
        operation = ("GET", URL)
        assert operation in PART_CHANGE_FLOOR_OPERATIONS
        assert operation in EXCLUDED_OPERATIONS


# --------------------------------------------------------------------------- the real crew-station mint (Q1 end to end)


class TestRealBadgeMint:
    """The tokens above are minted directly; this runs ``POST /auth/kiosk-badge-token`` itself, so the
    Q1 predicate is proven against the ``amr`` the real crew-station mint writes."""

    def test_scan_of_badge_9001_reads_that_badge_holders_rows_only(self, client, db_session):
        station = make_kiosk_station(db_session)
        badge = f"9001-{_next()}"
        operator = make_user(db_session, employee_id=badge)
        other = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        mine = _entry(db_session, operator)
        _respond(db_session, mine, engineer, at=datetime.utcnow(), text="Use <REF> dims")
        _entry(db_session, other)

        minted = mint_badge_token(client, kiosk_token_for(station), badge)
        assert minted.status_code == 200, minted.text
        response = client.get(URL, headers=bearer(minted.json()["access_token"]))
        assert response.status_code == 200, response.text
        (item,) = response.json()["items"]
        assert item["id"] == mine.id
        # Badge alone (no floor PIN): the server withholds the office's words, never the fact.
        assert item["response_text"] is None and item["response_text_withheld"] is True
        assert "Use <REF> dims" not in response.text

    def test_scan_with_a_floor_pin_reads_the_text(self, client, db_session):
        station = make_kiosk_station(db_session)
        badge = f"9001-{_next()}"
        operator = make_user(db_session, employee_id=badge)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        mine = _entry(db_session, operator)
        _respond(db_session, mine, engineer, at=datetime.utcnow(), text="Use <REF> dims")
        operator.floor_pin_hash = hash_floor_pin("482913")
        operator.floor_pin_set_at = datetime.utcnow()
        db_session.commit()

        minted = client.post(
            "/api/v1/auth/kiosk-badge-token",
            headers=bearer(kiosk_token_for(station)),
            json={"employee_id": badge, "pin": "482913"},
        )
        assert minted.status_code == 200, minted.text
        (item,) = client.get(URL, headers=bearer(minted.json()["access_token"])).json()["items"]
        assert item["response_text"] == "Use <REF> dims"
        assert item["response_text_withheld"] is False
        assert item["response_by_name"] is not None
        assert item["responded_at"] is not None


# --------------------------------------------------------------------------- activity clock is not updated_at


class TestActivityClock:
    def test_office_edit_of_the_description_changes_nothing_visible(self, client, db_session):
        operator = make_user(db_session)
        entry = _entry(db_session, operator, created_at=datetime.utcnow() - timedelta(days=3))
        before = client.get(URL, headers=_kiosk_session(operator)).json()["items"]
        entry.description = "SECOND-DESCRIPTION-CANARY"
        entry.updated_at = datetime.utcnow()
        db_session.commit()
        response = client.get(URL, headers=_kiosk_session(operator))
        assert "CANARY" not in response.text
        assert response.json()["items"] == before

    def test_an_office_edit_does_not_revive_a_stale_closed_row(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        now = datetime.utcnow()
        stale = _entry(db_session, operator, status="rejected", created_at=now - timedelta(days=60))
        _respond(db_session, stale, engineer, at=now - timedelta(days=45))
        stale.title = "Retitled by the office"
        stale.updated_at = now
        db_session.commit()
        assert _ids(client.get(URL, headers=_kiosk_session(operator))) == []

    def test_a_response_without_a_decision_still_counts(self, client, db_session):
        operator = make_user(db_session)
        engineer = make_user(db_session, role=UserRole.ADMIN)
        entry = _entry(db_session, operator, created_at=datetime.utcnow() - timedelta(days=2))
        _respond(db_session, entry, engineer, at=datetime.utcnow())
        (item,) = client.get(URL, headers=_kiosk_session(operator)).json()["items"]
        assert item["status"] == "open"
        assert item["responded_at"] is not None and item["has_new_response"] is True
        assert item["last_activity_at"] == item["responded_at"]


class TestMcpCatalog:
    def test_route_is_not_a_generated_tool(self):
        from app.main import app
        from app.mcp.catalog import build_catalog
        from app.mcp.convenience import CONVENIENCE_TOOL_NAMES, SHADOWED_OPERATIONS

        tools = build_catalog(app.openapi(), shadowed=SHADOWED_OPERATIONS, reserved_names=CONVENIENCE_TOOL_NAMES)
        assert ("GET", URL) not in {tool.key for tool in tools}
        assert not [tool.name for tool in tools if tool.path == URL]
