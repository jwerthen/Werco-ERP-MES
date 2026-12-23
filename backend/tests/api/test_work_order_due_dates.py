"""GET /api/v1/work-orders/due-dates -- the read-only Due Dates views.

"Today" is frozen: the API tests patch the service's ``company_today`` and the service tests
pass ``today=`` directly, so nothing here depends on the runner's clock or time zone.
"""

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import event

from app.core.export_control import AI_EXTERNAL_ROUTE_DENIED_DETAIL
from app.models.api_token import ApiToken
from app.models.audit_log import AuditLog
from app.models.company import Company
from app.models.part import Part
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services import work_order_due_date_service as service
from app.services.work_order_browse_service import late_work_order_clause
from tests.api.export_control_helpers import bearer, issue_token, make_viewer

URL = "/api/v1/work-orders/due-dates"
TODAY = date(2026, 9, 9)
START = date(2026, 9, 1)
END = date(2026, 9, 30)

pytestmark = [pytest.mark.api]


@pytest.fixture
def frozen_today(monkeypatch):
    monkeypatch.setattr(service, "company_today", lambda _db, _company_id: TODAY)
    return TODAY


def add(db, part, number, *, status=WorkOrderStatus.RELEASED, company_id=None, **kw):
    row = WorkOrder(
        company_id=company_id if company_id is not None else part.company_id,
        part_id=part.id if part is not None else None,
        work_order_number=number,
        status=status,
        priority=kw.pop("priority", 3),
        quantity_ordered=kw.pop("quantity_ordered", 10),
        **kw,
    )
    db.add(row)
    db.flush()
    return row


def add_op(db, work_order, work_center, sequence, *, status=OperationStatus.PENDING, **kw):
    op = WorkOrderOperation(
        company_id=work_order.company_id,
        work_order_id=work_order.id,
        work_center_id=work_center.id,
        sequence=sequence,
        operation_number=str(sequence),
        name=kw.pop("name", f"Step {sequence}"),
        status=status,
        **kw,
    )
    db.add(op)
    db.flush()
    return op


def fetch(client, headers, **params):
    query = {"start": START.isoformat(), "end": END.isoformat(), **params}
    response = client.get(URL, headers=headers, params=query)
    assert response.status_code == 200, response.text
    return response.json()


def by_number(payload):
    return {row["work_order_number"]: row for row in payload["rows"]}


def test_shape_risk_classes_and_counts(client, db_session, admin_headers, test_part, test_work_center, frozen_today):
    late = add(db_session, test_part, "DD-LATE", due_date=TODAY - timedelta(days=3), customer_name="Fictional Fab Co")
    held = add(db_session, test_part, "DD-HELD", status=WorkOrderStatus.ON_HOLD, due_date=TODAY + timedelta(days=5))
    slipping = add(
        db_session,
        test_part,
        "DD-SLIP",
        status=WorkOrderStatus.IN_PROGRESS,
        due_date=TODAY + timedelta(days=2),
        # 2026-09-13 03:00 UTC = 2026-09-12 22:00 Central: the LOCAL date (12th) is after
        # the promise (11th).
        scheduled_end=datetime(2026, 9, 13, 3, 0),
    )
    on_track = add(db_session, test_part, "DD-OK", due_date=TODAY + timedelta(days=4))
    draft = add(db_session, test_part, "DD-DRAFT", status=WorkOrderStatus.DRAFT, due_date=TODAY - timedelta(days=2))
    done = add(db_session, test_part, "DD-DONE", status=WorkOrderStatus.COMPLETE, due_date=TODAY - timedelta(days=4))
    closed = add(db_session, test_part, "DD-CLOSED", status=WorkOrderStatus.CLOSED, due_date=TODAY + timedelta(days=1))
    add_op(db_session, slipping, test_work_center, 10, status=OperationStatus.COMPLETE)
    add_op(db_session, slipping, test_work_center, 20, status=OperationStatus.IN_PROGRESS, name="Deburr")
    db_session.commit()

    payload = fetch(client, admin_headers)
    assert payload["today"] == TODAY.isoformat()
    assert payload["start"] == START.isoformat() and payload["end"] == END.isoformat()
    assert payload["basis"] == "promise" and payload["truncated"] is False
    rows = by_number(payload)
    assert {k: v["risk"] for k, v in rows.items()} == {
        "DD-LATE": "late",
        "DD-HELD": "at_risk",
        "DD-SLIP": "at_risk",
        "DD-OK": "on_track",
        "DD-DRAFT": "not_released",
        "DD-DONE": "complete",
        "DD-CLOSED": "complete",
    }
    assert payload["counts"] == {"late": 1, "at_risk": 2, "on_track": 1, "not_released": 1, "complete": 2}
    assert rows["DD-LATE"]["days_late"] == 3
    assert all(row["days_late"] == 0 for name, row in rows.items() if name != "DD-LATE")
    assert rows["DD-LATE"]["customer_name"] == "Fictional Fab Co"
    assert rows["DD-LATE"]["part_number"] == test_part.part_number
    assert rows["DD-LATE"]["status"] == "released"
    assert rows["DD-SLIP"]["planned_end"] == "2026-09-13T03:00:00Z"
    assert rows["DD-SLIP"]["progress_percent"] == 50.0
    assert rows["DD-SLIP"]["current_operation"] == {
        "operation_number": "20",
        "name": "Deburr",
        "work_center_name": test_work_center.name,
    }
    assert rows["DD-OK"]["current_operation"] is None
    assert rows["DD-OK"]["due_date"] == (TODAY + timedelta(days=4)).isoformat()
    # Ordered by basis date, then priority, then number.
    assert [row["basis_date"] for row in payload["rows"]] == sorted(row["basis_date"] for row in payload["rows"])
    assert {late.id, held.id, slipping.id, on_track.id, draft.id, done.id, closed.id} == {
        row["id"] for row in payload["rows"]
    }


def test_planned_end_on_the_promise_day_is_on_track(db_session, test_part):
    # 2026-09-11 04:30 UTC is still 2026-09-10 (23:30 CDT) on the company clock.
    add(db_session, test_part, "DD-EDGE", due_date=date(2026, 9, 10), scheduled_end=datetime(2026, 9, 11, 4, 30))
    db_session.commit()
    result = service.get_work_order_due_dates(db_session, test_part.company_id, start=START, end=END, today=TODAY)
    assert [row["risk"] for row in result["rows"]] == ["on_track"]


def test_row_calendar_days_use_the_company_zone_the_risk_rule_uses(
    client, db_session, admin_headers, test_part, frozen_today
):
    """A company outside Central: the row's ``*_date`` fields and the at_risk rule agree.

    2026-09-11 00:30 UTC is already Sep 11 in Tokyo (09:30 JST) but still Sep 10 in Chicago, so
    a client that re-derived the day in Central would draw the bar on the promise day and show no
    overrun for a row the server calls at_risk.
    """
    company = db_session.get(Company, test_part.company_id)
    company.timezone = "Asia/Tokyo"
    add(
        db_session,
        test_part,
        "DD-TOKYO",
        due_date=date(2026, 9, 10),
        scheduled_start=datetime(2026, 9, 7, 16, 0),  # 2026-09-08 01:00 JST
        scheduled_end=datetime(2026, 9, 11, 0, 30),  # 2026-09-11 09:30 JST
        actual_start=datetime(2026, 9, 7, 14, 59),  # 2026-09-07 23:59 JST
    )
    db_session.commit()

    row = by_number(fetch(client, admin_headers))["DD-TOKYO"]
    assert row["planned_end"] == "2026-09-11T00:30:00Z"  # the datetime itself is unchanged
    assert row["planned_end_date"] == "2026-09-11"
    assert row["planned_start_date"] == "2026-09-08"
    assert row["actual_start_date"] == "2026-09-07"
    assert row["actual_end_date"] is None
    assert row["risk"] == "at_risk"


def test_row_calendar_days_default_to_central(db_session, test_part):
    # 2026-09-11 04:30 UTC is still 2026-09-10 (23:30 CDT) on an unconfigured company's clock.
    add(db_session, test_part, "DD-CENTRAL", due_date=date(2026, 9, 10), scheduled_end=datetime(2026, 9, 11, 4, 30))
    db_session.commit()
    result = service.get_work_order_due_dates(db_session, test_part.company_id, start=START, end=END, today=TODAY)
    (row,) = result["rows"]
    assert row["planned_end_date"] == date(2026, 9, 10)
    assert row["planned_start_date"] is None
    assert row["actual_start_date"] is None and row["actual_end_date"] is None
    assert row["risk"] == "on_track"


def test_late_agrees_with_late_work_order_clause(db_session, test_part):
    cases = [
        ("L-DUE-PAST", WorkOrderStatus.RELEASED, {"due_date": TODAY - timedelta(days=1)}),
        ("L-TODAY", WorkOrderStatus.RELEASED, {"due_date": TODAY}),
        (
            "L-SHIP-PAST",
            WorkOrderStatus.IN_PROGRESS,
            {"due_date": TODAY + timedelta(days=9), "must_ship_by": TODAY - timedelta(days=1)},
        ),
        (
            "L-SHIP-FUTURE",
            WorkOrderStatus.RELEASED,
            {"due_date": TODAY - timedelta(days=2), "must_ship_by": TODAY + timedelta(days=2)},
        ),
        ("L-HELD-PAST", WorkOrderStatus.ON_HOLD, {"due_date": TODAY - timedelta(days=1)}),
        ("L-DRAFT-PAST", WorkOrderStatus.DRAFT, {"due_date": TODAY - timedelta(days=1)}),
        ("L-DONE-PAST", WorkOrderStatus.COMPLETE, {"due_date": TODAY - timedelta(days=1)}),
    ]
    for number, status, dates in cases:
        add(db_session, test_part, number, status=status, **dates)
    db_session.commit()
    expected = {
        wo.work_order_number
        for wo in db_session.query(WorkOrder)
        .filter(WorkOrder.company_id == test_part.company_id, late_work_order_clause(TODAY))
        .all()
    }
    result = service.get_work_order_due_dates(db_session, test_part.company_id, start=START, end=END, today=TODAY)
    late = {row["work_order_number"] for row in result["rows"] if row["risk"] == "late"}
    assert late == expected == {"L-DUE-PAST", "L-SHIP-PAST", "L-HELD-PAST"}
    by = {row["work_order_number"]: row for row in result["rows"]}
    # The promise date (must-ship-by) decides risk even though the due date is past.
    assert by["L-SHIP-FUTURE"]["risk"] == "on_track"
    assert by["L-SHIP-FUTURE"]["promise_date"] == TODAY + timedelta(days=2)


def test_basis_places_rows_by_promise_due_or_ship(db_session, test_part):
    add(db_session, test_part, "B-BOTH", due_date=date(2026, 10, 20), must_ship_by=date(2026, 9, 20))
    add(db_session, test_part, "B-DUE-ONLY", due_date=date(2026, 9, 15))
    add(db_session, test_part, "B-SHIP-ONLY", must_ship_by=date(2026, 9, 16))
    add(db_session, test_part, "B-NONE")
    db_session.commit()

    def numbers(basis):
        result = service.get_work_order_due_dates(
            db_session, test_part.company_id, start=START, end=END, basis=basis, today=TODAY
        )
        return {row["work_order_number"]: row["basis_date"] for row in result["rows"]}

    assert numbers("promise") == {
        "B-BOTH": date(2026, 9, 20),
        "B-DUE-ONLY": date(2026, 9, 15),
        "B-SHIP-ONLY": date(2026, 9, 16),
    }
    assert numbers("due") == {"B-DUE-ONLY": date(2026, 9, 15)}  # B-BOTH's due date is in October
    assert numbers("ship") == {"B-BOTH": date(2026, 9, 20), "B-SHIP-ONLY": date(2026, 9, 16)}


def test_basis_param_over_http_and_unknown_basis_is_422(client, db_session, admin_headers, test_part, frozen_today):
    add(db_session, test_part, "H-SHIP", must_ship_by=date(2026, 9, 16), due_date=date(2026, 10, 30))
    db_session.commit()
    assert set(by_number(fetch(client, admin_headers, basis="ship"))) == {"H-SHIP"}
    assert by_number(fetch(client, admin_headers, basis="ship"))["H-SHIP"]["basis_date"] == "2026-09-16"
    assert fetch(client, admin_headers, basis="due")["rows"] == []
    params = {"start": START.isoformat(), "end": END.isoformat(), "basis": "ordered"}
    assert client.get(URL, headers=admin_headers, params=params).status_code == 422


def test_include_overdue_carryover(client, db_session, admin_headers, test_part, frozen_today):
    add(db_session, test_part, "O-OLD-LATE", due_date=date(2026, 8, 1))
    add(db_session, test_part, "O-OLD-DONE", status=WorkOrderStatus.COMPLETE, due_date=date(2026, 8, 1))
    add(db_session, test_part, "O-OLD-DRAFT", status=WorkOrderStatus.DRAFT, due_date=date(2026, 8, 1))
    add(db_session, test_part, "O-IN-WINDOW-LATE", due_date=date(2026, 9, 2))
    db_session.commit()
    window_start = {"start": "2026-09-05", "end": "2026-10-05"}

    with_overdue = by_number(fetch(client, admin_headers, **window_start))
    # An open draft dated before the window is carried over too (it is not late -- a draft never
    # is -- but it is still open past its date); a complete one is not.
    assert set(with_overdue) == {"O-OLD-LATE", "O-OLD-DRAFT", "O-IN-WINDOW-LATE"}
    assert with_overdue["O-OLD-LATE"]["is_overdue_carryover"] is True
    assert with_overdue["O-OLD-LATE"]["risk"] == "late"
    assert with_overdue["O-OLD-LATE"]["days_late"] == (TODAY - date(2026, 8, 1)).days
    assert with_overdue["O-OLD-DRAFT"]["is_overdue_carryover"] is True
    assert with_overdue["O-OLD-DRAFT"]["risk"] == "not_released"

    without = fetch(client, admin_headers, include_overdue="false", **window_start)
    assert without["rows"] == [] and without["counts"]["late"] == 0

    # A row placed inside the window is never a carryover, late or not.
    in_window = by_number(fetch(client, admin_headers, start="2026-09-01", end="2026-09-30"))
    assert in_window["O-IN-WINDOW-LATE"]["is_overdue_carryover"] is False
    assert in_window["O-IN-WINDOW-LATE"]["risk"] == "late"
    # Counts tally every returned row, carryover included.
    counts = fetch(client, admin_headers, **window_start)["counts"]
    assert counts == {"late": 2, "at_risk": 0, "on_track": 0, "not_released": 1, "complete": 0}


def test_late_rows_dated_after_the_window_are_carried_over(client, db_session, admin_headers, test_part, frozen_today):
    """Viewing a PAST month: a job due after that month but already late today is still returned,
    so the Overdue count is the same whichever month is on screen."""
    add(db_session, test_part, "A-LATE-AFTER", due_date=date(2026, 9, 5))  # late today (Sep 9)
    add(db_session, test_part, "A-OK-AFTER", due_date=date(2026, 9, 20))  # after the window, not late
    add(db_session, test_part, "A-DONE-AFTER", status=WorkOrderStatus.COMPLETE, due_date=date(2026, 9, 5))
    add(db_session, test_part, "A-DRAFT-AFTER", status=WorkOrderStatus.DRAFT, due_date=date(2026, 9, 5))
    db_session.commit()
    august = {"start": "2026-08-01", "end": "2026-08-31"}

    rows = by_number(fetch(client, admin_headers, **august))
    assert set(rows) == {"A-LATE-AFTER"}
    assert rows["A-LATE-AFTER"]["is_overdue_carryover"] is True
    assert rows["A-LATE-AFTER"]["risk"] == "late"
    assert rows["A-LATE-AFTER"]["days_late"] == 4
    assert fetch(client, admin_headers, include_overdue="false", **august)["rows"] == []


def test_open_rows_dated_before_a_future_window_are_carried_over(
    client, db_session, admin_headers, test_part, frozen_today
):
    """Viewing a FUTURE month: an open job dated before it -- not late yet -- is still carried in."""
    add(db_session, test_part, "F-OPEN-BEFORE", status=WorkOrderStatus.IN_PROGRESS, due_date=date(2026, 9, 20))
    add(db_session, test_part, "F-HELD-BEFORE", status=WorkOrderStatus.ON_HOLD, due_date=date(2026, 9, 21))
    add(db_session, test_part, "F-DONE-BEFORE", status=WorkOrderStatus.CLOSED, due_date=date(2026, 9, 20))
    add(db_session, test_part, "F-CANCELLED", status=WorkOrderStatus.CANCELLED, due_date=date(2026, 9, 20))
    db_session.commit()

    rows = by_number(fetch(client, admin_headers, start="2026-10-01", end="2026-10-31"))
    assert set(rows) == {"F-OPEN-BEFORE", "F-HELD-BEFORE"}
    assert rows["F-OPEN-BEFORE"]["risk"] == "on_track" and rows["F-OPEN-BEFORE"]["is_overdue_carryover"] is True
    assert rows["F-HELD-BEFORE"]["risk"] == "at_risk" and rows["F-HELD-BEFORE"]["is_overdue_carryover"] is True


def test_include_complete_false_and_customer_filter(client, db_session, admin_headers, test_part, frozen_today):
    add(db_session, test_part, "C-OPEN", due_date=date(2026, 9, 12), customer_name="Northwind Brackets")
    add(
        db_session,
        test_part,
        "C-DONE",
        status=WorkOrderStatus.COMPLETE,
        due_date=date(2026, 9, 12),
        customer_name="Northwind Brackets",
    )
    add(
        db_session,
        test_part,
        "C-CLOSED",
        status=WorkOrderStatus.CLOSED,
        due_date=date(2026, 9, 12),
        customer_name="Contoso Hinge",
    )
    add(db_session, test_part, "C-OTHER", due_date=date(2026, 9, 13), customer_name="Contoso Hinge")
    add(db_session, test_part, "C-PREFIX", due_date=date(2026, 9, 13), customer_name="Northwind Brackets West")
    # Stored with stray spaces: still the same customer.
    add(db_session, test_part, "C-PADDED", due_date=date(2026, 9, 14), customer_name="  Northwind Brackets ")
    db_session.commit()

    assert set(by_number(fetch(client, admin_headers, include_complete="false"))) == {
        "C-OPEN",
        "C-OTHER",
        "C-PREFIX",
        "C-PADDED",
    }
    northwind = fetch(client, admin_headers, customer="northwind BRACKETS")
    assert set(by_number(northwind)) == {"C-OPEN", "C-DONE", "C-PADDED"}
    assert set(by_number(fetch(client, admin_headers, customer=" Northwind Brackets  "))) == {
        "C-OPEN",
        "C-DONE",
        "C-PADDED",
    }
    assert northwind["counts"]["complete"] == 1
    assert set(by_number(fetch(client, admin_headers, customer="Northwind%"))) == set()


def test_excludes_cancelled_deleted_undated_cots_and_other_tenants(
    client, db_session, admin_headers, test_part, frozen_today
):
    keep = add(db_session, test_part, "X-KEEP", due_date=date(2026, 9, 10))
    add(db_session, test_part, "X-CANCELLED", status=WorkOrderStatus.CANCELLED, due_date=date(2026, 9, 10))
    add(db_session, test_part, "X-DELETED", due_date=date(2026, 9, 10), is_deleted=True)
    add(db_session, test_part, "X-DELETED-LATE", due_date=date(2026, 8, 1), is_deleted=True)
    add(db_session, test_part, "X-UNDATED")
    bought = Part(
        company_id=test_part.company_id,
        part_number="DD-COTS-1",
        name="Bought bracket",
        part_type="purchased",
        unit_of_measure="each",
    )
    db_session.add(bought)
    db_session.flush()
    cots = add(db_session, bought, "X-COTS", due_date=date(2026, 9, 10))
    db_session.add(Company(id=2, name="Other Fictional Shop", slug="due-dates-other", is_active=True))
    db_session.flush()
    other_part = Part(
        company_id=2, part_number="OTHER-1", name="Other part", part_type="manufactured", unit_of_measure="each"
    )
    db_session.add(other_part)
    db_session.flush()
    add(db_session, other_part, "X-OTHER-TENANT", due_date=date(2026, 9, 10))
    add(db_session, other_part, "X-OTHER-TENANT-LATE", due_date=date(2026, 8, 1))
    db_session.commit()

    payload = fetch(client, admin_headers)
    assert [row["id"] for row in payload["rows"]] == [keep.id]
    assert payload["counts"] == {"late": 0, "at_risk": 0, "on_track": 1, "not_released": 0, "complete": 0}
    assert {row["id"] for row in fetch(client, admin_headers, hide_cots="false")["rows"]} == {keep.id, cots.id}


@pytest.mark.parametrize(
    "params",
    [
        {"start": "2026-09-30", "end": "2026-09-01"},
        {"start": "2026-01-01", "end": "2026-05-02"},  # a 121-day span
        {"start": "2026-09-01"},
        {"end": "2026-09-01"},
        {"start": "2026-09-01", "end": "2026-09-30", "customer": "x" * 256},
    ],
)
def test_rejects_bad_windows(client, admin_headers, params):
    assert client.get(URL, headers=admin_headers, params=params).status_code == 422


def test_span_limit_boundary(client, db_session, admin_headers, frozen_today):
    start = date(2026, 9, 1)
    ok = {"start": start.isoformat(), "end": (start + timedelta(days=120)).isoformat()}
    too_wide = {"start": start.isoformat(), "end": (start + timedelta(days=121)).isoformat()}
    assert client.get(URL, headers=admin_headers, params=ok).status_code == 200
    response = client.get(URL, headers=admin_headers, params=too_wide)
    assert response.status_code == 422
    assert response.json()["detail"] == service.SPAN_TOO_WIDE_DETAIL
    same_day = {"start": "2026-09-01", "end": "2026-09-01"}
    assert client.get(URL, headers=admin_headers, params=same_day).status_code == 200


def test_planned_dates_fall_back_to_operations(
    client, db_session, admin_headers, test_part, test_work_center, frozen_today
):
    own = add(
        db_session,
        test_part,
        "P-OWN",
        due_date=date(2026, 9, 20),
        scheduled_start=datetime(2026, 9, 2, 13, 0),
        scheduled_end=datetime(2026, 9, 3, 21, 0),
    )
    add_op(
        db_session, own, test_work_center, 10, scheduled_start=datetime(2026, 9, 1), scheduled_end=datetime(2026, 9, 30)
    )
    fallback = add(db_session, test_part, "P-FALLBACK", due_date=date(2026, 9, 20))
    add_op(
        db_session,
        fallback,
        test_work_center,
        10,
        scheduled_start=datetime(2026, 9, 4, 14, 0),
        scheduled_end=datetime(2026, 9, 5, 15, 0),
    )
    add_op(
        db_session,
        fallback,
        test_work_center,
        20,
        scheduled_start=datetime(2026, 9, 6, 14, 0),
        scheduled_end=datetime(2026, 9, 8, 22, 0),
    )
    # A SKIPPED step is no obligation: its schedule is neither the plan nor the current operation.
    add_op(
        db_session,
        fallback,
        test_work_center,
        5,
        status=OperationStatus.SKIPPED,
        scheduled_start=datetime(2026, 8, 1),
        scheduled_end=datetime(2026, 10, 1),
    )
    add(db_session, test_part, "P-NONE", due_date=date(2026, 9, 20))
    db_session.commit()

    rows = by_number(fetch(client, admin_headers))
    assert rows["P-OWN"]["planned_start"] == "2026-09-02T13:00:00Z"
    assert rows["P-OWN"]["planned_end"] == "2026-09-03T21:00:00Z"
    assert rows["P-FALLBACK"]["planned_start"] == "2026-09-04T14:00:00Z"
    assert rows["P-FALLBACK"]["planned_end"] == "2026-09-08T22:00:00Z"
    assert rows["P-FALLBACK"]["current_operation"]["operation_number"] == "10"
    assert rows["P-NONE"]["planned_start"] is None and rows["P-NONE"]["planned_end"] is None
    assert rows["P-NONE"]["actual_start"] is None


def test_truncates_at_the_row_limit(db_session, test_part, monkeypatch):
    monkeypatch.setattr(service, "DUE_DATE_ROW_LIMIT", 3)
    for i in range(5):
        add(db_session, test_part, f"T-{i}", due_date=date(2026, 9, 10 + i))
    db_session.commit()
    result = service.get_work_order_due_dates(db_session, test_part.company_id, start=START, end=END, today=TODAY)
    assert result["truncated"] is True
    assert [row["work_order_number"] for row in result["rows"]] == ["T-0", "T-1", "T-2"]
    assert sum(result["counts"].values()) == 3


def test_read_writes_nothing_and_never_reconciles(
    client, db_session, admin_headers, test_part, test_work_center, frozen_today
):
    # A released job whose first operation is still PENDING: the reconcile-on-read path
    # (GET /work-orders/{id}) promotes it to READY. This view must leave it alone.
    wo = add(db_session, test_part, "R-STRANDED", due_date=date(2026, 9, 12))
    op = add_op(db_session, wo, test_work_center, 10, status=OperationStatus.PENDING)
    db_session.commit()
    audit_before = db_session.query(AuditLog).count()
    version_before = wo.version

    statements = []

    def capture(_conn, _cursor, statement, *_):
        statements.append(statement)

    event.listen(db_session.bind, "before_cursor_execute", capture)
    try:
        payload = fetch(client, admin_headers)
    finally:
        event.remove(db_session.bind, "before_cursor_execute", capture)

    assert [row["work_order_number"] for row in payload["rows"]] == ["R-STRANDED"]
    assert not any(s.lstrip().upper().startswith(("UPDATE ", "INSERT ", "DELETE ")) for s in statements)
    db_session.expire_all()
    assert db_session.get(WorkOrderOperation, op.id).status == OperationStatus.PENDING
    assert db_session.get(WorkOrder, wo.id).version == version_before
    assert db_session.query(AuditLog).count() == audit_before

    # The fixture is not vacuous: the reconciling read DOES change this operation.
    assert client.get(f"/api/v1/work-orders/{wo.id}", headers=admin_headers).status_code == 200
    db_session.expire_all()
    assert db_session.get(WorkOrderOperation, op.id).status == OperationStatus.READY


def test_operations_load_without_n_plus_one(
    client, db_session, admin_headers, test_part, test_work_center, frozen_today
):
    def run_and_count():
        selects = []

        def capture(_conn, _cursor, statement, *_):
            if statement.lstrip().upper().startswith("SELECT"):
                selects.append(statement)

        event.listen(db_session.bind, "before_cursor_execute", capture)
        try:
            fetch(client, admin_headers)
        finally:
            event.remove(db_session.bind, "before_cursor_execute", capture)
        return len(selects)

    first = add(db_session, test_part, "N-0", due_date=date(2026, 9, 10))
    add_op(db_session, first, test_work_center, 10)
    db_session.commit()
    fetch(client, admin_headers)
    baseline = run_and_count()
    second_center = WorkCenter(name="Fictional Brake", code="DD-BRK", work_center_type="welding", company_id=1)
    db_session.add(second_center)
    db_session.flush()
    for i in range(1, 8):
        wo = add(db_session, test_part, f"N-{i}", due_date=date(2026, 9, 10 + i))
        add_op(db_session, wo, test_work_center, 10)
        add_op(db_session, wo, second_center, 20)
    db_session.commit()
    fetch(client, admin_headers)
    assert run_and_count() == baseline


def test_permission_revocation(client, db_session, manager_headers, test_user, frozen_today):
    from app.models.role_permission import RolePermission

    assert fetch(client, manager_headers)["rows"] == []
    db_session.add(RolePermission(company_id=test_user.company_id, role=test_user.role, permissions=[]))
    db_session.commit()
    params = {"start": START.isoformat(), "end": END.isoformat()}
    assert client.get(URL, headers=manager_headers, params=params).status_code == 403
    assert client.get(URL, params=params).status_code in (401, 403)


def test_classify_risk_matrix():
    promise = date(2026, 9, 10)
    assert service.classify_risk(
        WorkOrderStatus.CLOSED, is_late=True, promise_date=promise, planned_end_local=None
    ) == ("complete")
    assert service.classify_risk(WorkOrderStatus.DRAFT, is_late=True, promise_date=promise, planned_end_local=None) == (
        "not_released"
    )
    assert service.classify_risk(
        WorkOrderStatus.ON_HOLD, is_late=True, promise_date=promise, planned_end_local=None
    ) == ("late")
    assert (
        service.classify_risk(WorkOrderStatus.ON_HOLD, is_late=False, promise_date=promise, planned_end_local=None)
        == "at_risk"
    )
    assert (
        service.classify_risk(
            WorkOrderStatus.RELEASED, is_late=False, promise_date=promise, planned_end_local=date(2026, 9, 11)
        )
        == "at_risk"
    )
    assert (
        service.classify_risk(WorkOrderStatus.RELEASED, is_late=False, promise_date=promise, planned_end_local=promise)
        == "on_track"
    )


def test_overdue_carryover_follows_the_basis_but_lateness_follows_the_promise(
    client, db_session, admin_headers, test_part, frozen_today
):
    """With basis=due / ship the carryover is "basis date outside the window AND late", or "basis
    date before the window AND still open" -- and late is still judged on the PROMISE date. A job
    whose due date is long past but whose must-ship-by is still ahead is carried over as open but
    is not late; one with no date on the chosen basis is never placed, even when it is late."""
    window = {"start": "2026-09-05", "end": "2026-10-05"}
    # Due date long past, must-ship-by still ahead: the promise is in the future, so NOT late.
    add(db_session, test_part, "CB-DUE-PAST-SHIP-AHEAD", due_date=date(2026, 8, 1), must_ship_by=date(2026, 9, 20))
    # Due date and must-ship-by both past: late on the promise; carried over on either basis.
    add(db_session, test_part, "CB-BOTH-PAST", due_date=date(2026, 8, 1), must_ship_by=date(2026, 8, 20))
    # Late on its due date (its promise), but no must-ship-by: basis=ship cannot place it.
    add(db_session, test_part, "CB-DUE-ONLY-LATE", due_date=date(2026, 8, 3))
    db_session.commit()

    # Due date after the window, must-ship-by already past: late, and placed AFTER the window by
    # basis=due -- carried over from that side.
    add(db_session, test_part, "CB-DUE-AFTER-SHIP-PAST", due_date=date(2026, 10, 20), must_ship_by=date(2026, 9, 1))
    db_session.commit()

    due = by_number(fetch(client, admin_headers, basis="due", **window))
    assert set(due) == {"CB-BOTH-PAST", "CB-DUE-ONLY-LATE", "CB-DUE-PAST-SHIP-AHEAD", "CB-DUE-AFTER-SHIP-PAST"}
    assert all(row["is_overdue_carryover"] is True for row in due.values())
    assert {name for name, row in due.items() if row["risk"] == "late"} == {
        "CB-BOTH-PAST",
        "CB-DUE-ONLY-LATE",
        "CB-DUE-AFTER-SHIP-PAST",
    }
    assert due["CB-BOTH-PAST"]["basis_date"] == "2026-08-01"
    # days_late counts from the PROMISE (must-ship-by), not from the basis (due) date.
    assert due["CB-BOTH-PAST"]["days_late"] == (TODAY - date(2026, 8, 20)).days
    assert due["CB-DUE-AFTER-SHIP-PAST"]["days_late"] == (TODAY - date(2026, 9, 1)).days
    # Open and dated before the window by its due date, but its promise is ahead: carried over
    # (it is still open past the date this view places it by), and NOT late.
    assert due["CB-DUE-PAST-SHIP-AHEAD"]["risk"] == "on_track"
    assert due["CB-DUE-PAST-SHIP-AHEAD"]["days_late"] == 0
    assert fetch(client, admin_headers, basis="due", **window)["counts"]["late"] == 3

    ship = by_number(fetch(client, admin_headers, basis="ship", **window))
    assert set(ship) == {"CB-BOTH-PAST", "CB-DUE-PAST-SHIP-AHEAD", "CB-DUE-AFTER-SHIP-PAST"}
    assert ship["CB-BOTH-PAST"]["is_overdue_carryover"] is True
    assert ship["CB-DUE-AFTER-SHIP-PAST"]["is_overdue_carryover"] is True  # must-ship-by Sep 1, before
    # Placed inside the window by its must-ship-by; its past due date does not make it late.
    assert ship["CB-DUE-PAST-SHIP-AHEAD"]["is_overdue_carryover"] is False
    assert ship["CB-DUE-PAST-SHIP-AHEAD"]["risk"] == "on_track"
    assert ship["CB-DUE-PAST-SHIP-AHEAD"]["basis_date"] == "2026-09-20"


def test_current_operation_never_names_another_tenants_work_center(
    client, db_session, admin_headers, test_part, frozen_today
):
    """The work-center load is tenant-scoped (``work_center.and_(company_id == ...)``): an
    operation pointing at another company's work center reports no work-center name rather than
    leaking that company's name."""
    db_session.add(Company(id=2, name="Other Fictional Shop", slug="due-dates-wc-other", is_active=True))
    db_session.flush()
    foreign = WorkCenter(name="Foreign Secret Cell", code="DD-FOREIGN", work_center_type="welding", company_id=2)
    db_session.add(foreign)
    db_session.flush()
    wo = add(db_session, test_part, "WC-CROSS", due_date=date(2026, 9, 15))
    op = add_op(db_session, wo, foreign, 10, name="Weld")
    db_session.commit()
    # Not vacuous: the operation really points at the foreign row, so an unscoped load names it.
    assert db_session.get(WorkCenter, op.work_center_id).name == "Foreign Secret Cell"
    # The shared test session's identity map already holds the foreign WorkCenter; without this
    # the relationship would resolve from the map and the tenant filter would never be exercised.
    db_session.expire_all()

    response = client.get(URL, headers=admin_headers, params={"start": START.isoformat(), "end": END.isoformat()})
    assert response.status_code == 200, response.text
    row = by_number(response.json())["WC-CROSS"]
    assert row["current_operation"] == {"operation_number": "10", "name": "Weld", "work_center_name": None}
    assert "Foreign Secret Cell" not in response.text


def test_operations_collection_is_tenant_scoped(
    client, db_session, admin_headers, test_part, test_work_center, frozen_today
):
    """Defense in depth: the operations load carries ``company_id == active company``, so an
    operation row stamped with another company's id -- hung off this company's work order -- never
    feeds ``current_operation``, the progress figure or the planned-date fallback."""
    db_session.add(Company(id=2, name="Other Fictional Shop", slug="due-dates-op-other", is_active=True))
    db_session.flush()
    wo = add(db_session, test_part, "OP-CROSS", due_date=date(2026, 9, 15))
    own = add_op(db_session, wo, test_work_center, 20, name="Own step")
    foreign = add_op(
        db_session,
        wo,
        test_work_center,
        10,
        name="Foreign step",
        status=OperationStatus.COMPLETE,
        scheduled_start=datetime(2026, 8, 1, 12, 0),
        scheduled_end=datetime(2026, 8, 2, 12, 0),
    )
    foreign.company_id = 2
    db_session.commit()
    # Not vacuous: unscoped, the foreign row IS one of this work order's operations.
    assert {op.id for op in db_session.get(WorkOrder, wo.id).operations} == {own.id, foreign.id}
    db_session.expire_all()

    row = by_number(fetch(client, admin_headers))["OP-CROSS"]
    assert row["current_operation"]["name"] == "Own step"
    # The foreign COMPLETE step would make this 50%, and its schedule would be the planned span.
    assert row["progress_percent"] == 0.0
    assert row["planned_start"] is None and row["planned_end"] is None


class TestApiTokens:
    """A standing API token reads this view like its user; an AI-external one is refused.

    ``/work-orders/due-dates`` is NOT on ``AI_EXTERNAL_ALLOWED_ROUTES`` -- it carries customer
    names and part numbers -- so gate 4 must refuse it before any row is served.
    """

    @pytest.fixture
    def seeded(self, db_session, test_part, frozen_today):
        wo = add(db_session, test_part, "TOK-1", due_date=date(2026, 9, 15), customer_name="Fictional Fab Co")
        db_session.commit()
        return wo

    @pytest.fixture
    def viewer(self, db_session):
        return make_viewer(db_session)

    def _get(self, client, token):
        params = {"start": START.isoformat(), "end": END.isoformat()}
        return client.get(URL, headers=bearer(token), params=params)

    def test_full_token_reads_the_view(self, client, admin_headers, viewer, seeded):
        _id, token = issue_token(client, admin_headers, viewer)
        response = self._get(client, token)
        assert response.status_code == 200, response.text
        assert [row["id"] for row in response.json()["rows"]] == [seeded.id]

    def test_read_only_token_reads_the_view_and_writes_nothing(self, client, db_session, admin_headers, viewer, seeded):
        token_id, token = issue_token(client, admin_headers, viewer, scope="read_only", ai_external=False)
        assert db_session.get(ApiToken, token_id).ai_external is False
        audit_before = db_session.query(AuditLog).count()
        version_before = seeded.version

        statements = []

        def capture(_conn, _cursor, statement, *_):
            statements.append(statement)

        event.listen(db_session.bind, "before_cursor_execute", capture)
        try:
            response = self._get(client, token)
        finally:
            event.remove(db_session.bind, "before_cursor_execute", capture)

        assert response.status_code == 200, response.text
        assert response.json()["rows"][0]["customer_name"] == "Fictional Fab Co"
        assert response.headers["Cache-Control"] == "no-store"
        assert statements, "the capture saw no SQL at all -- the listener is not on the request's engine"
        writes = [s for s in statements if s.lstrip().upper().startswith(("UPDATE ", "INSERT ", "DELETE "))]
        # The one write allowed is the auth layer's own token bookkeeping (resolve_api_token_user
        # stamps api_tokens.last_used_at for EVERY token request); the view itself writes nothing.
        assert [s for s in writes if not s.lstrip().upper().startswith("UPDATE API_TOKENS SET LAST_USED_AT")] == []
        db_session.expire_all()
        assert db_session.query(AuditLog).count() == audit_before
        assert db_session.get(WorkOrder, seeded.id).version == version_before

    def test_ai_external_token_is_refused(self, client, db_session, admin_headers, viewer, seeded):
        token_id, token = issue_token(client, admin_headers, viewer, scope="read_only")
        assert db_session.get(ApiToken, token_id).ai_external is True  # the read-only default
        response = self._get(client, token)
        assert response.status_code == 403
        assert response.json() == {"detail": AI_EXTERNAL_ROUTE_DENIED_DETAIL}
        assert "Fictional Fab Co" not in response.text
