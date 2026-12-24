"""Query-count bounds for ``POST /api/v1/work-orders/bulk-change-part``.

A 50-job batch onto a part with a large multi-level BOM took ~187 s as a dry run and over 300 s
committed in production, because the new part's BOM was walked once per work order (several
queries per BOM node) and every per-row probe was its own query. The BOM and the target's own
warnings are request-invariant: they are read once per request. These tests pin that the
statements one extra work order adds do not depend on the size of the target's BOM.

Fictitious part numbers only.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.document import Document, DocumentType
from app.models.quality import NCRSource, NonConformanceReport
from app.models.routing import Routing, RoutingOperation
from app.models.shipping import Shipment
from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services import work_order_part_change_service as service
from tests.api.kiosk_test_helpers import COMPANY_A, ensure_company, make_user, make_work_center, user_headers
from tests.api.short_count_helpers import make_part

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

BULK_URL = "/api/v1/work-orders/bulk-change-part"
COMPANY_B = 2


@contextmanager
def count_statements(db: Session):
    engine = db.get_bind()
    statements: list[str] = []

    def _count(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _count)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _count)


def _target_with_bom(db: Session, *, subassemblies: int, leaves_per_sub: int):
    """An assembly whose active BOM has ``subassemblies`` make lines, each with its own BOM of buy leaves."""
    assembly = make_part(db, part_type="assembly")
    top = BOM(part_id=assembly.id, revision="A", is_active=True, company_id=COMPANY_A)
    db.add(top)
    db.flush()
    components: list[int] = []
    for s in range(subassemblies):
        sub = make_part(db, part_type="manufactured")
        components.append(sub.id)
        db.add(
            BOMItem(
                bom_id=top.id,
                component_part_id=sub.id,
                item_number=10 * (s + 1),
                quantity=1,
                item_type="make",
                company_id=COMPANY_A,
            )
        )
        sub_bom = BOM(part_id=sub.id, revision="A", is_active=True, company_id=COMPANY_A)
        db.add(sub_bom)
        db.flush()
        for leaf_index in range(leaves_per_sub):
            leaf = make_part(db, part_type="purchased")
            components.append(leaf.id)
            db.add(
                BOMItem(
                    bom_id=sub_bom.id,
                    component_part_id=leaf.id,
                    item_number=10 * (leaf_index + 1),
                    quantity=2,
                    item_type="buy",
                    company_id=COMPANY_A,
                )
            )
    db.commit()
    return assembly, top, components


def _jobs(db: Session, part, work_center, count: int, *, tag: str, component_part_id=None) -> list[int]:
    ids = []
    for n in range(count):
        work_order = WorkOrder(
            work_order_number=f"WO-QC-{tag}-{part.id}-{n}",
            part_id=part.id,
            quantity_ordered=3,
            status=WorkOrderStatus.DRAFT,
            customer_name="Acme Fixture Co",
            due_date=date(2027, 3, 1),
            company_id=COMPANY_A,
        )
        db.add(work_order)
        db.flush()
        for sequence in (10, 20):
            db.add(
                WorkOrderOperation(
                    work_order_id=work_order.id,
                    sequence=sequence,
                    operation_number=str(sequence),
                    name=f"Old step {sequence}",
                    work_center_id=work_center.id,
                    status=OperationStatus.PENDING,
                    component_part_id=component_part_id if sequence == 10 else None,
                    company_id=COMPANY_A,
                )
            )
        ids.append(work_order.id)
    db.commit()
    return ids


def _run(client, db: Session, manager, ids, target_id, *, dry_run: bool, rebuild: bool = False) -> int:
    db.expire_all()
    with count_statements(db) as statements:
        resp = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={
                "work_order_ids": ids,
                "new_part_id": target_id,
                "reason": "Wrong part number",
                "dry_run": dry_run,
                "rebuild_operations": rebuild,
            },
        )
    assert resp.status_code == 200, resp.text
    assert all(row["eligible"] for row in resp.json()["results"]), resp.text
    return len(statements)


def _released_routing(db: Session, part, work_center) -> None:
    routing = Routing(part_id=part.id, status="released", is_active=True, company_id=COMPANY_A)
    db.add(routing)
    db.flush()
    for sequence in (10, 20):
        db.add(
            RoutingOperation(
                routing_id=routing.id,
                sequence=sequence,
                operation_number=str(sequence),
                name=f"Assemble {sequence}",
                work_center_id=work_center.id,
                run_hours_per_unit=0.5,
                is_active=True,
                company_id=COMPANY_A,
            )
        )
    db.commit()


def _measure(client, db: Session, *, subassemblies: int, dry_run: bool, rebuild: bool) -> tuple[int, int]:
    """(statements for a 1-job request, statements each of 5 extra jobs adds)."""
    manager = make_user(db, role=UserRole.MANAGER)
    work_center = make_work_center(db)
    old = make_part(db)
    target, _bom, components = _target_with_bom(db, subassemblies=subassemblies, leaves_per_sub=3)
    if rebuild:
        _released_routing(db, target, work_center)
    tag = f"{subassemblies}{int(dry_run)}{int(rebuild)}"
    one = _jobs(db, old, work_center, 1, tag=f"a{tag}", component_part_id=components[0])
    many = _jobs(db, old, work_center, 6, tag=f"b{tag}", component_part_id=components[0])
    # Fill the auth cache before the counted requests. The first authenticated
    # call otherwise pays the cache-miss reads that the second call skips, and
    # ``(batch - single)`` is no longer a multiple of five. Dry-run leaves the
    # jobs unchanged so the counted commit still measures the write path.
    for ids in (one, many):
        warmup = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={
                "work_order_ids": ids,
                "new_part_id": target.id,
                "reason": "Wrong part number",
                "dry_run": True,
                "rebuild_operations": rebuild,
            },
        )
        assert warmup.status_code == 200, warmup.text
    single = _run(client, db, manager, one, target.id, dry_run=dry_run, rebuild=rebuild)
    batch = _run(client, db, manager, many, target.id, dry_run=dry_run, rebuild=rebuild)
    assert (batch - single) % 5 == 0, (single, batch)
    return single, (batch - single) // 5


# Measured after the fix: 12 (dry run), 25 (commit), 45 (commit with a draft rebuild). Headroom
# for an unrelated probe, never for a BOM walk -- that is what the equality assertion catches.
PER_JOB_CEILING = {(True, False): 15, (False, False): 30, (False, True): 55}


@pytest.mark.parametrize("dry_run, rebuild", [(True, False), (False, False), (False, True)])
def test_statements_per_extra_job_do_not_grow_with_the_bom(client, db_session, dry_run, rebuild):
    small_single, small_per_job = _measure(client, db_session, subassemblies=1, dry_run=dry_run, rebuild=rebuild)
    large_single, large_per_job = _measure(client, db_session, subassemblies=12, dry_run=dry_run, rebuild=rebuild)
    # The BOM is walked once per request: a bigger BOM costs more per REQUEST (the control -- this
    # BOM really is walked, so the equality below is not vacuous)...
    assert large_single > small_single
    # ...and nothing per extra work order.
    assert large_per_job == small_per_job, (small_per_job, large_per_job)
    assert large_per_job <= PER_JOB_CEILING[(dry_run, rebuild)], large_per_job


# --------------------------------------------------------------------------- batched probes agree


def _ncr(db: Session, wo_id: int, n: int, *, deleted: bool = False) -> None:
    ncr = NonConformanceReport(
        ncr_number=f"NCR-QC-{wo_id}-{n}",
        source=NCRSource.IN_PROCESS,
        title="Burr on edge",
        description="Fictitious finding",
        work_order_id=wo_id,
        company_id=COMPANY_A,
    )
    ncr.is_deleted = deleted
    db.add(ncr)


def test_batched_record_counts_match_the_per_row_probe(client, db_session):
    manager = make_user(db_session, role=UserRole.MANAGER)
    work_center = make_work_center(db_session)
    old = make_part(db_session)
    target, _bom, _ = _target_with_bom(db_session, subassemblies=1, leaves_per_sub=1)
    two_ncrs, shipped, clean = _jobs(db_session, old, work_center, 3, tag="rec")
    _ncr(db_session, two_ncrs, 1)
    _ncr(db_session, two_ncrs, 2)
    _ncr(db_session, two_ncrs, 3, deleted=True)  # a voided NCR is not a live record
    db_session.add(Shipment(shipment_number=f"SH-QC-{shipped}", work_order_id=shipped, company_id=COMPANY_A))
    db_session.commit()

    batched = service.record_counts_by_work_order(db_session, COMPANY_A, [two_ncrs, shipped, clean])
    for wo_id in (two_ncrs, shipped, clean):
        assert service.record_blockers(db_session, COMPANY_A, wo_id, counts=batched[wo_id]) == service.record_blockers(
            db_session, COMPANY_A, wo_id
        )
    assert batched[two_ncrs] == {"NCR(s)": 2}
    assert batched[clean] == {}

    # Through the route: each row carries its own blockers, in request order.
    resp = client.post(
        BULK_URL,
        headers=user_headers(manager),
        json={"work_order_ids": [clean, two_ncrs, shipped], "new_part_id": target.id, "reason": "R", "dry_run": True},
    )
    assert resp.status_code == 200, resp.text
    rows = resp.json()["results"]
    assert [r["work_order_id"] for r in rows] == [clean, two_ncrs, shipped]
    assert rows[0]["eligible"] is True
    assert any(b.startswith("2 NCR(s) refer to this work order") for b in rows[1]["blockers"]), rows[1]
    assert any(b.startswith("1 shipment(s) refer to this work order") for b in rows[2]["blockers"]), rows[2]


def test_batched_linked_counts_match_and_reach_the_audit_rows(client, db_session):
    manager = make_user(db_session, role=UserRole.MANAGER)
    work_center = make_work_center(db_session)
    old = make_part(db_session)
    target, _bom, _ = _target_with_bom(db_session, subassemblies=1, leaves_per_sub=1)
    with_doc, without = _jobs(db_session, old, work_center, 2, tag="lnk")
    for n in (1, 2):
        db_session.add(
            Document(
                document_number=f"DOC-QC-{with_doc}-{n}",
                title="Fictitious traveler",
                document_type=DocumentType.WORK_INSTRUCTION,
                work_order_id=with_doc,
                company_id=COMPANY_A,
            )
        )
    db_session.commit()

    batched = service.linked_record_counts_by_work_order(db_session, COMPANY_A, [with_doc, without])
    for wo_id in (with_doc, without):
        assert batched[wo_id] == service.linked_record_counts(db_session, COMPANY_A, wo_id)
    assert batched[with_doc]["documents"] == 2

    resp = client.post(
        BULK_URL,
        headers=user_headers(manager),
        json={"work_order_ids": [with_doc, without], "new_part_id": target.id, "reason": "R", "dry_run": False},
    )
    assert resp.status_code == 200, resp.text
    db_session.expire_all()
    for wo_id, documents in ((with_doc, 2), (without, 0)):
        row = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "work_order", AuditLog.resource_id == wo_id)
            .order_by(AuditLog.id.desc())
            .first()
        )
        assert row.extra_data["transition"] == "part_changed"
        assert row.extra_data["linked_records_unchanged"]["documents"] == documents


def test_reused_bom_walk_gives_the_same_component_quantities_as_a_fresh_one(client, db_session):
    """The committed run re-derives each step's component quantity from the walk read once per request."""
    manager = make_user(db_session, role=UserRole.MANAGER)
    work_center = make_work_center(db_session)
    old = make_part(db_session)
    target, bom, components = _target_with_bom(db_session, subassemblies=3, leaves_per_sub=2)
    ids = _jobs(db_session, old, work_center, 3, tag="qty", component_part_id=components[-1])
    resp = client.post(
        BULK_URL,
        headers=user_headers(manager),
        json={"work_order_ids": ids, "new_part_id": target.id, "reason": "R", "dry_run": False},
    )
    assert resp.status_code == 200, resp.text
    db_session.expire_all()
    # components[-1] is a leaf at quantity 2 under a subassembly at quantity 1; each job orders 3.
    for wo_id in ids:
        assert db_session.get(WorkOrder, wo_id).bom_id == bom.id
        step = db_session.query(WorkOrderOperation).filter_by(work_order_id=wo_id, sequence=10).one()
        assert step.component_part_id == components[-1]
        assert step.component_quantity == pytest.approx(6.0)


def test_batched_counters_never_count_another_companys_rows(db_session):
    """A company-B NCR or document that names a company-A job id is not A's record."""
    ensure_company(db_session, COMPANY_B)
    work_center = make_work_center(db_session)
    old = make_part(db_session)
    (wo_id,) = _jobs(db_session, old, work_center, 1, tag="xt")
    ncr = NonConformanceReport(
        ncr_number=f"NCR-QC-B-{wo_id}",
        source=NCRSource.IN_PROCESS,
        title="Other tenant",
        description="Fictitious finding",
        work_order_id=wo_id,
        company_id=COMPANY_B,
    )
    doc = Document(
        document_number=f"DOC-QC-B-{wo_id}",
        title="Other tenant",
        document_type=DocumentType.WORK_INSTRUCTION,
        work_order_id=wo_id,
        company_id=COMPANY_B,
    )
    db_session.add_all([ncr, doc])
    db_session.commit()

    assert service.record_counts_by_work_order(db_session, COMPANY_A, [wo_id]) == {wo_id: {}}
    assert service.linked_record_counts_by_work_order(db_session, COMPANY_A, [wo_id])[wo_id]["documents"] == 0
    # The control: company B's batch does see them.
    assert service.record_counts_by_work_order(db_session, COMPANY_B, [wo_id])[wo_id] == {"NCR(s)": 1}
    assert service.linked_record_counts_by_work_order(db_session, COMPANY_B, [wo_id])[wo_id]["documents"] == 1
