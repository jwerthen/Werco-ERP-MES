"""Characterization of ``GET /work-orders/{id}/timeline`` as it behaves today.

This pins the full JSON the work-order timeline returns -- every one of its fourteen sources,
their titles, details, links, evidence labels, actor resolution, ordering (including ties at one
timestamp across sources), the cursor's exact encoding, each category's page, the filters and
the error texts -- so that extracting the engine into a shared module (PR 3c, part History tab)
can be proven to be a pure move. Any intended behavior change must edit this file on purpose.

All data is fictitious. Ids and generated numbers come from the fixtures and are interpolated
into the expected JSON, never hard-coded.
"""

import base64
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.core.time_utils import to_utc_iso
from app.models.audit_log import AuditLog
from app.models.inventory import InventoryTransaction, TransactionType
from app.models.operational_event import OperationalEvent
from app.models.process_sheet import OperationStepRecord, ProcessSheet, WOOperationStep
from app.models.production_receipt import ProductionReceipt
from app.models.quality import FirstArticleInspection, NonConformanceReport
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.models.work_order_blocker import WorkOrderBlocker
from app.services.audit_service import AuditService
from tests.api.kiosk_test_helpers import make_user, user_headers
from tests.api.test_scheduling_impact import fixture_job

pytestmark = pytest.mark.api

COVERAGE = (
    "Business records and scoped audit history; supplemental quality events are best effort. Current record "
    "timestamps do not reconstruct every past edit; unavailable actors remain unknown."
)
CATEGORIES = ["job", "production", "labor", "material", "quality", "blocker", "audit"]

# Fixed instants, well in the past so every audit row (stamped "now") sorts above them.
T0 = datetime(2025, 3, 3, 8, 0, 0)
T1 = datetime(2025, 3, 3, 9, 0, 0)
T2 = datetime(2025, 3, 3, 10, 0, 0)
T3 = datetime(2025, 3, 3, 11, 0, 0)
T4 = datetime(2025, 3, 3, 12, 0, 0)
T5 = datetime(2025, 3, 3, 13, 0, 0)
T6 = datetime(2025, 3, 3, 14, 0, 0)
T7 = datetime(2025, 3, 3, 15, 0, 0)


def _z(value):
    return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def _get(client, wo, headers, query=""):
    return client.get(f"/api/v1/work-orders/{wo.id}/timeline{query}", headers=headers)


def _entry(
    rid,
    at,
    category,
    title,
    detail,
    source_label,
    source_url,
    *,
    evidence="business_record",
    actor=None,
    operation_id=None,
):
    return {
        "id": rid,
        "occurred_at": at if isinstance(at, str) else _z(at),
        "category": category,
        "evidence": evidence,
        "title": title,
        "detail": detail,
        "actor_id": actor.id if actor is not None else None,
        "actor_name": actor.full_name if actor is not None else None,
        "source_label": source_label,
        "source_url": source_url,
        "operation_id": operation_id,
    }


def _cursor(at, source, row_id):
    """The cursor's exact encoding: urlsafe base64 of JSON ``[isoformat(+00:00), source, id]``."""
    stamp = at if isinstance(at, str) else at.replace(tzinfo=timezone.utc).isoformat()
    return base64.urlsafe_b64encode(json.dumps([stamp, source, row_id]).encode()).decode()


@pytest.fixture
def seeded(db_session):
    """One fictitious job carrying every timeline source, plus foreign/out-of-scope noise."""
    db = db_session
    user = make_user(db, role=UserRole.MANAGER, first_name="Fixture", last_name="Planner")
    operator = make_user(db, role=UserRole.OPERATOR, first_name="Fixture", last_name="Operator")
    foreign = make_user(db, company_id=2, first_name="Foreign", last_name="Actor")
    wo, op, _ = fixture_job(db)
    other_wo, _, _ = fixture_job(db)
    part_number = wo.part.part_number

    wo.created_at = T0
    wo.created_by = user.id
    op.actual_start = T1
    op.actual_end = T5

    entry = TimeEntry(
        company_id=1,
        user_id=operator.id,
        work_order_id=wo.id,
        operation_id=op.id,
        entry_type=TimeEntryType.SETUP,
        clock_in=T2,
        clock_out=T4,
        duration_hours=2.5,
    )
    open_entry = TimeEntry(
        company_id=1,
        user_id=foreign.id,  # a mis-parented actor: resolves to unknown
        work_order_id=wo.id,
        operation_id=op.id,
        entry_type=TimeEntryType.RUN,
        clock_in=T6,
    )
    # Noise: another tenant's labor naming this job's id, and this tenant's labor on another job.
    noise_entries = [
        TimeEntry(company_id=2, user_id=foreign.id, work_order_id=wo.id, clock_in=T3),
        TimeEntry(company_id=1, user_id=operator.id, work_order_id=other_wo.id, clock_in=T3),
    ]
    db.add_all([entry, open_entry, *noise_entries])
    db.flush()

    receipt = ProductionReceipt(
        company_id=1,
        request_id="characterization-receipt",
        request_hash="c" * 64,
        operator_id=operator.id,
        operation_id=op.id,
        time_entry_id=entry.id,
        response={"operation": {"quantity_complete": 7}},
        created_at=T3,
    )
    material = InventoryTransaction(
        company_id=1,
        part_id=wo.part_id,
        reference_type="work_order",
        reference_id=wo.id,
        transaction_type=TransactionType.ISSUE,
        quantity=-2,
        lot_number="LOT-FX-1",
        created_by=user.id,
        created_at=T3,
        unit_cost=1234567,
        notes="FIXTURE_PRIVATE_NOTE",
    )
    op_material = InventoryTransaction(
        company_id=1,
        part_id=wo.part_id,
        reference_type="work_order_operation",
        reference_id=op.id,
        transaction_type=TransactionType.ISSUE,
        quantity=1.5,
        created_by=foreign.id,  # a mis-parented actor: resolves to unknown
        created_at=T5,
    )
    noise_material = [
        InventoryTransaction(
            company_id=2,
            part_id=wo.part_id,
            reference_type="work_order",
            reference_id=wo.id,
            transaction_type=TransactionType.ADJUST,
            quantity=5,
            created_by=foreign.id,
            created_at=T3,
        ),
        InventoryTransaction(
            company_id=1,
            part_id=wo.part_id,
            reference_type="work_order",
            reference_id=other_wo.id,
            transaction_type=TransactionType.ADJUST,
            quantity=6,
            created_by=user.id,
            created_at=T3,
        ),
    ]
    blocker = WorkOrderBlocker(
        company_id=1,
        work_order_id=wo.id,
        operation_id=op.id,
        title="Fixture fixture-plate hold",
        reported_at=T2,
        reported_by=operator.id,
        resolved_at=T4,
        resolved_by=foreign.id,
    )
    db.add_all([receipt, material, op_material, *noise_material, blocker])

    ncr = NonConformanceReport(
        company_id=1,
        work_order_id=wo.id,
        ncr_number="NCR-FX-0001",
        title="Fixture burr",
        source="in_process",
        description="Fixture private description",
        detected_by=user.id,
        created_at=T6,
    )
    deleted_ncr = NonConformanceReport(
        company_id=1,
        work_order_id=wo.id,
        ncr_number="NCR-FX-0002",
        title="Fixture voided",
        source="in_process",
        description="Fixture voided description",
        is_deleted=True,
        created_at=T6,
    )
    fai = FirstArticleInspection(company_id=1, fai_number="FAI-FX-0001", part_id=wo.part_id, work_order_id=wo.id)
    fai.created_at = T6
    db.add_all([ncr, deleted_ncr, fai])
    db.flush()

    sheet = ProcessSheet(company_id=1, sheet_number="PS-FX-CHAR", title="Fixture inspection plan")
    db.add(sheet)
    db.flush()
    step = WOOperationStep(
        company_id=1,
        work_order_operation_id=op.id,
        source_sheet_id=sheet.id,
        source_sheet_revision="A",
        sequence=10,
        label="Fixture bore",
        step_type="measurement",
        config={"nominal": 1.0, "lsl": 0.9, "usl": 1.1},
    )
    db.add(step)
    db.flush()
    step_records = [
        OperationStepRecord(
            company_id=1,
            wo_operation_step_id=step.id,
            work_order_operation_id=op.id,
            recorded_by=operator.id,
            value_numeric=1.0,
            is_conforming=True,
            recorded_at=T6,
        ),
        OperationStepRecord(
            company_id=1,
            wo_operation_step_id=step.id,
            work_order_operation_id=op.id,
            recorded_by=operator.id,
            value_numeric=1.5,
            is_conforming=False,
            recorded_at=T5,
        ),
        OperationStepRecord(
            company_id=1,
            wo_operation_step_id=step.id,
            work_order_operation_id=op.id,
            recorded_by=operator.id,
            value_text="fixture",
            is_conforming=None,
            recorded_at=T4,
        ),
    ]
    db.add_all(step_records)
    db.flush()

    events = [
        OperationalEvent(  # counted: own NCR, quality module, past
            company_id=1,
            event_type="ncr_updated",
            source_module="quality",
            entity_type="ncr",
            entity_id=ncr.id,
            work_order_id=wo.id,
            user_id=user.id,
            occurred_at=T7,
            event_payload={"notes": "FIXTURE_TELEMETRY_PAYLOAD"},
        ),
        OperationalEvent(  # counted: own FAI
            company_id=1,
            event_type="fai_updated",
            source_module="quality",
            entity_type="fai",
            entity_id=fai.id,
            work_order_id=wo.id,
            user_id=None,
            occurred_at=T7,
        ),
        OperationalEvent(  # excluded: soft-deleted NCR
            company_id=1,
            event_type="ncr_updated",
            source_module="quality",
            entity_type="ncr",
            entity_id=deleted_ncr.id,
            work_order_id=wo.id,
            occurred_at=T7,
        ),
        OperationalEvent(  # excluded: future-dated
            company_id=1,
            event_type="ncr_updated",
            source_module="quality",
            entity_type="ncr",
            entity_id=ncr.id,
            work_order_id=wo.id,
            occurred_at=datetime.utcnow() + timedelta(days=30),
        ),
        OperationalEvent(  # excluded: not an allowlisted type
            company_id=1,
            event_type="ncr_created",
            source_module="quality",
            entity_type="ncr",
            entity_id=ncr.id,
            work_order_id=wo.id,
            occurred_at=T7,
        ),
        OperationalEvent(  # excluded: another tenant
            company_id=2,
            event_type="ncr_updated",
            source_module="quality",
            entity_type="ncr",
            entity_id=ncr.id,
            work_order_id=wo.id,
            occurred_at=T7,
        ),
    ]
    db.add_all(events)
    db.commit()

    audit = AuditService(db, user=user, company_id=1)
    audit.log_update(
        resource_type="work_order",
        resource_id=wo.id,
        resource_identifier=wo.work_order_number,
        description="FIXTURE_PRIVATE_DESCRIPTION",
        old_values={"due_date": "2025-04-01", "priority": 5, "actual_cost": 1111111},
        new_values={"due_date": "2025-04-15", "priority": 2, "actual_cost": 2222222},
    )
    audit.log_status_change(
        resource_type="work_order_operation",
        resource_id=op.id,
        resource_identifier="10",
        old_status="ready",
        new_status="in_progress",
    )
    audit.log_create(
        resource_type="time_entry", resource_id=entry.id, resource_identifier="fixture", new_values={"notes": "x"}
    )
    audit.log_delete(
        resource_type="ncr", resource_id=deleted_ncr.id, resource_identifier="NCR-FX-0002", soft_delete=True
    )
    audit.log_create(resource_type="fai", resource_id=fai.id, resource_identifier="FAI-FX-0001")
    audit.log_create(resource_type="work_order_blocker", resource_id=blocker.id, resource_identifier="fixture")
    # Out of scope: another resource type, another job, another tenant.
    audit.log_create(resource_type="part", resource_id=wo.part_id, resource_identifier=part_number)
    audit.log_create(resource_type="work_order", resource_id=other_wo.id, resource_identifier="other")
    AuditService(db, user=foreign, company_id=2).log_create(
        resource_type="work_order", resource_id=wo.id, resource_identifier="foreign"
    )
    db.commit()

    audit_rows = (
        db.query(AuditLog)
        .filter(AuditLog.company_id == 1)
        .filter(
            AuditLog.resource_type.in_(["work_order", "work_order_operation", "time_entry", "ncr", "fai"])
            | (AuditLog.resource_type == "work_order_blocker")
        )
        .filter(~((AuditLog.resource_type == "work_order") & (AuditLog.resource_id == other_wo.id)))
        .order_by(AuditLog.id)
        .all()
    )
    assert len(audit_rows) == 6
    return {
        "wo": wo,
        "op": op,
        "user": user,
        "operator": operator,
        "foreign": foreign,
        "part_number": part_number,
        "entry": entry,
        "open_entry": open_entry,
        "receipt": receipt,
        "material": material,
        "op_material": op_material,
        "blocker": blocker,
        "ncr": ncr,
        "fai": fai,
        "step_records": step_records,
        "events": events,
        "audit_rows": audit_rows,
    }


def _expected_items(s):
    wo, op, user, operator = s["wo"], s["op"], s["user"], s["operator"]
    url = f"/work-orders/{wo.id}"
    pn = s["part_number"]
    sr_conf, sr_nonconf, sr_plain = s["step_records"]
    a_wo, a_op, a_te, a_ncr, a_fai, a_blk = s["audit_rows"]

    def audit_item(row, title, detail):
        return _entry(
            f"audit:{row.id}",
            to_utc_iso(row.timestamp),
            "audit",
            title,
            detail,
            f"Audit #{row.id}",
            f"{url}#event-audit:{row.id}",
            evidence="audit",
            actor=user,
        )

    generic = "Recorded action on this job or its related record"
    audit_items = [
        audit_item(a_wo, "Update", "Updated due date, priority"),
        audit_item(a_op, "Status change", "Updated status"),
        audit_item(a_te, "Create", generic),
        audit_item(a_ncr, "Delete", generic),
        audit_item(a_fai, "Create", generic),
        audit_item(a_blk, "Create", generic),
    ]
    # Audit rows are the newest; they order by (timestamp, id) descending.
    by_key = sorted(zip(s["audit_rows"], audit_items), key=lambda pair: (pair[0].timestamp, pair[0].id), reverse=True)
    audit_items = [item for _, item in by_key]
    ncr_event, fai_event = s["events"][0], s["events"][1]
    op_label = f"{op.operation_number or op.sequence} · {op.name}"
    rows = audit_items + [
        # T7: two telemetry rows tie on time and source; higher id first.
        _entry(
            f"quality-event:{fai_event.id}",
            T7,
            "quality",
            "Quality update reported",
            "Supplemental event; inspect the quality record for its current state.",
            "Quality record",
            f"/quality?fai={s['fai'].id}",
            evidence="telemetry",
        ),
        _entry(
            f"quality-event:{ncr_event.id}",
            T7,
            "quality",
            "Quality update reported",
            "Supplemental event; inspect the quality record for its current state.",
            "Quality record",
            f"/quality?ncr={s['ncr'].id}",
            evidence="telemetry",
            actor=user,
        ),
        # T6: ties across sources order by source name descending.
        _entry(
            f"step-record:{sr_conf.id}",
            T6,
            "quality",
            "Process-step evidence recorded",
            "Conforming measurement",
            "Operation evidence",
            f"{url}#operation-{op.id}",
            actor=operator,
            operation_id=op.id,
        ),
        _entry(
            f"ncr-created:{s['ncr'].id}",
            T6,
            "quality",
            "Nonconformance recorded",
            "NCR-FX-0001",
            "NCR",
            f"/quality?ncr={s['ncr'].id}",
            actor=user,
        ),
        _entry(
            f"fai-created:{s['fai'].id}",
            T6,
            "quality",
            "First article inspection created",
            "FAI-FX-0001",
            "FAI",
            f"/quality?tab=fai&fai={s['fai'].id}",
        ),
        # The open entry's actor belongs to another tenant: id and name both null.
        _entry(
            f"clock-in:{s['open_entry'].id}",
            T6,
            "labor",
            "Clocked in",
            "run session",
            "Labor record",
            f"{url}#job-timeline",
            operation_id=op.id,
        ),
        # T5
        _entry(
            f"step-record:{sr_nonconf.id}",
            T5,
            "quality",
            "Process-step evidence recorded",
            "Nonconforming measurement",
            "Operation evidence",
            f"{url}#operation-{op.id}",
            actor=operator,
            operation_id=op.id,
        ),
        _entry(
            f"operation-end:{op.id}",
            T5,
            "production",
            "Operation finished",
            op_label,
            "Operation",
            f"{url}#operation-{op.id}",
            operation_id=op.id,
        ),
        _entry(
            f"material:{s['op_material'].id}",
            T5,
            "material",
            "Material issue",
            f"{pn} · +1.5 · lot not recorded",
            "Stock movement",
            f"/warehouse?tab=inventory&inventory_tab=movements&work_order_id={wo.id}",
        ),
        # T4
        _entry(
            f"step-record:{sr_plain.id}",
            T4,
            "quality",
            "Process-step evidence recorded",
            "Recorded step evidence",
            "Operation evidence",
            f"{url}#operation-{op.id}",
            actor=operator,
            operation_id=op.id,
        ),
        _entry(
            f"clock-out:{s['entry'].id}",
            T4,
            "labor",
            "Clocked out",
            "Recorded session: 2.5 hours",
            "Labor record",
            f"{url}#job-timeline",
            actor=operator,
            operation_id=op.id,
        ),
        _entry(
            f"blocker-resolved:{s['blocker'].id}",
            T4,
            "blocker",
            "Blocker resolved",
            "Fixture fixture-plate hold",
            "Blocker",
            f"{url}#job-blockers",
            operation_id=op.id,
        ),
        # T3
        _entry(
            f"production-receipt:{s['receipt'].id}",
            T3,
            "production",
            "Production report accepted",
            "Recorded totals: good 7, scrap unknown",
            "Production receipt",
            f"{url}#operation-{op.id}",
            actor=operator,
            operation_id=op.id,
        ),
        _entry(
            f"material:{s['material'].id}",
            T3,
            "material",
            "Material issue",
            f"{pn} · -2 · lot LOT-FX-1",
            "Stock movement",
            f"/warehouse?tab=inventory&inventory_tab=movements&work_order_id={wo.id}",
            actor=user,
        ),
        # T2
        _entry(
            f"clock-in:{s['entry'].id}",
            T2,
            "labor",
            "Clocked in",
            "setup session",
            "Labor record",
            f"{url}#job-timeline",
            actor=operator,
            operation_id=op.id,
        ),
        _entry(
            f"blocker-open:{s['blocker'].id}",
            T2,
            "blocker",
            "Blocker reported",
            "Fixture fixture-plate hold",
            "Blocker",
            f"{url}#job-blockers",
            actor=operator,
            operation_id=op.id,
        ),
        # T1, T0
        _entry(
            f"operation-start:{op.id}",
            T1,
            "production",
            "Operation started",
            op_label,
            "Operation",
            f"{url}#operation-{op.id}",
            operation_id=op.id,
        ),
        _entry(
            f"job-created:{wo.id}",
            T0,
            "job",
            "Work order created",
            wo.work_order_number,
            "Work order",
            url,
            actor=user,
        ),
    ]
    return rows


def test_full_timeline_json_is_pinned(client, seeded):
    s = seeded
    response = _get(client, s["wo"], user_headers(s["operator"]), "?limit=100")
    assert response.status_code == 200, response.text
    expected = _expected_items(s)
    assert response.json() == {"items": expected, "next_cursor": None, "coverage": COVERAGE}
    # Fourteen sources, each represented at least once.
    sources = {item["id"].split(":", 1)[0] for item in expected}
    assert sources == {
        "job-created",
        "operation-start",
        "operation-end",
        "clock-in",
        "clock-out",
        "production-receipt",
        "material",
        "blocker-open",
        "blocker-resolved",
        "ncr-created",
        "fai-created",
        "step-record",
        "quality-event",
        "audit",
    }
    # Private payloads never surface.
    for secret in [
        "FIXTURE_PRIVATE_NOTE",
        "1234567",
        "FIXTURE_TELEMETRY_PAYLOAD",
        "FIXTURE_PRIVATE_DESCRIPTION",
        "1111111",
        "2222222",
        "Fixture private description",
        "NCR-FX-0002",
        s["foreign"].full_name,
        s["foreign"].email,
        s["user"].email,
    ]:
        assert secret not in response.text


def test_default_limit_is_thirty(client, seeded):
    response = _get(client, seeded["wo"], user_headers(seeded["operator"]))
    assert response.status_code == 200, response.text
    body = response.json()
    expected = _expected_items(seeded)
    assert len(expected) < 30
    assert body == {"items": expected, "next_cursor": None, "coverage": COVERAGE}


@pytest.mark.parametrize("category", CATEGORIES)
def test_each_category_page_is_the_full_list_filtered(client, seeded, category):
    response = _get(client, seeded["wo"], user_headers(seeded["operator"]), f"?category={category}&limit=100")
    assert response.status_code == 200, response.text
    expected = [item for item in _expected_items(seeded) if item["category"] == category]
    assert expected, category
    assert response.json() == {"items": expected, "next_cursor": None, "coverage": COVERAGE}


def test_paged_cursor_strings_at_limit_three(client, seeded):
    s = seeded
    headers = user_headers(s["operator"])
    expected = _expected_items(s)
    pages, cursors = [], []
    query = "?limit=3"
    for _ in range(20):
        response = _get(client, s["wo"], headers, query)
        assert response.status_code == 200, response.text
        body = response.json()
        pages.append(body["items"])
        cursors.append(body["next_cursor"])
        if not body["next_cursor"]:
            break
        query = "?limit=3&cursor=" + body["next_cursor"]
    assert [item for page in pages for item in page] == expected
    assert [len(page) for page in pages] == [3] * (len(expected) // 3) + (
        [len(expected) % 3] if len(expected) % 3 else []
    )

    # Each cursor encodes the LAST item of its page: [isoformat with +00:00, source, row id].
    def key(item):
        source, row_id = item["id"].split(":", 1)
        stamp = datetime.fromisoformat(item["occurred_at"].replace("Z", "+00:00")).isoformat()
        return stamp, source, int(row_id)

    # The last page reports no cursor, even when it is full.
    expected_cursors = [_cursor(*key(page[-1])) for page in pages[:-1]] + [None]
    assert cursors == expected_cursors
    # A concrete instance of the encoding, independent of the helper above.
    first = pages[0][-1]
    source, row_id = first["id"].split(":", 1)
    decoded = json.loads(base64.urlsafe_b64decode(cursors[0].encode()))
    assert decoded == [first["occurred_at"].replace("Z", "+00:00"), source, int(row_id)]


def test_category_paging_with_cursor(client, seeded):
    s = seeded
    headers = user_headers(s["operator"])
    expected = [item for item in _expected_items(s) if item["category"] == "quality"]
    found, query = [], "?category=quality&limit=2"
    for _ in range(10):
        body = _get(client, s["wo"], headers, query).json()
        found.extend(body["items"])
        if not body["next_cursor"]:
            break
        query = "?category=quality&limit=2&cursor=" + body["next_cursor"]
    assert found == expected


def test_actor_filter(client, seeded):
    s = seeded
    headers = user_headers(s["operator"])
    response = _get(client, s["wo"], headers, f"?actor_id={s['operator'].id}&limit=100")
    assert response.status_code == 200, response.text
    expected = [item for item in _expected_items(s) if item["actor_id"] == s["operator"].id]
    assert response.json()["items"] == expected
    # A user outside the tenant yields an empty page -- checked before the cursor is decoded.
    response = _get(client, s["wo"], headers, f"?actor_id={s['foreign'].id}&cursor=broken")
    assert response.status_code == 200, response.text
    assert response.json() == {"items": [], "next_cursor": None, "coverage": COVERAGE}
    # A nonexistent user too.
    response = _get(client, s["wo"], headers, "?actor_id=987654321")
    assert response.json() == {"items": [], "next_cursor": None, "coverage": COVERAGE}


def test_date_window_is_inclusive_on_both_ends(client, seeded):
    s = seeded
    response = _get(client, s["wo"], user_headers(s["operator"]), f"?start_at={_z(T2)}&end_at={_z(T4)}&limit=100")
    assert response.status_code == 200, response.text
    expected = [item for item in _expected_items(s) if _z(T2) <= item["occurred_at"] <= _z(T4)]
    assert response.json()["items"] == expected
    assert {item["occurred_at"] for item in expected} == {_z(T2), _z(T3), _z(T4)}


def test_errors_and_their_texts(client, db_session, seeded):
    s = seeded
    headers = user_headers(s["operator"])
    wo = s["wo"]
    response = _get(client, wo, headers, "?cursor=broken")
    assert (response.status_code, response.json()["detail"]) == (422, "Invalid timeline cursor")
    response = _get(client, wo, headers, f"?start_at={_z(T4)}&end_at={_z(T2)}")
    assert (response.status_code, response.json()["detail"]) == (422, "Start must precede end")
    # The cursor is decoded before the window is checked.
    response = _get(client, wo, headers, f"?cursor=broken&start_at={_z(T4)}&end_at={_z(T2)}")
    assert response.json()["detail"] == "Invalid timeline cursor"
    for query in ["?category=secrets", "?limit=0", "?limit=101", "?actor_id=0", "?cursor=" + "a" * 1001]:
        assert _get(client, wo, headers, query).status_code == 422, query
    assert _get(client, wo, {}).status_code == 401
    missing = client.get("/api/v1/work-orders/987654321/timeline", headers=headers)
    assert (missing.status_code, missing.json()["detail"]) == (404, "Work order not found")
    # 404 is checked before the actor and the cursor.
    missing = client.get("/api/v1/work-orders/987654321/timeline?cursor=broken", headers=headers)
    assert missing.status_code == 404


def test_tenant_scoping_and_soft_deleted_job(client, db_session, seeded):
    s = seeded
    foreign_viewer = make_user(db_session, company_id=2)
    response = _get(client, s["wo"], user_headers(foreign_viewer))
    assert (response.status_code, response.json()["detail"]) == (404, "Work order not found")
    s["wo"].is_deleted = True
    db_session.commit()
    response = _get(client, s["wo"], user_headers(s["operator"]))
    assert (response.status_code, response.json()["detail"]) == (404, "Work order not found")


@pytest.mark.parametrize("role", [UserRole.VIEWER, UserRole.OPERATOR, UserRole.SHIPPING, UserRole.QUALITY])
def test_any_authenticated_tenant_user_can_read(client, seeded, db_session, role):
    reader = make_user(db_session, role=role)
    response = _get(client, seeded["wo"], user_headers(reader), "?limit=100")
    assert response.status_code == 200, response.text
    assert response.json()["items"] == _expected_items(seeded)


def test_empty_and_minimal_job(client, db_session):
    reader = make_user(db_session)
    wo, _, _ = fixture_job(db_session)
    wo.created_at = T0
    wo.created_by = None
    db_session.commit()
    headers = user_headers(reader)
    response = _get(client, wo, headers)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "items": [
            _entry(
                f"job-created:{wo.id}",
                T0,
                "job",
                "Work order created",
                wo.work_order_number,
                "Work order",
                f"/work-orders/{wo.id}",
            )
        ],
        "next_cursor": None,
        "coverage": COVERAGE,
    }
    for category in CATEGORIES:
        if category == "job":
            continue
        response = _get(client, wo, headers, f"?category={category}")
        assert response.json() == {"items": [], "next_cursor": None, "coverage": COVERAGE}, category


def test_read_writes_nothing(client, db_session, seeded):
    before = db_session.query(AuditLog).count()
    assert _get(client, seeded["wo"], user_headers(seeded["operator"]), "?limit=100").status_code == 200
    db_session.expire_all()
    assert db_session.query(AuditLog).count() == before
