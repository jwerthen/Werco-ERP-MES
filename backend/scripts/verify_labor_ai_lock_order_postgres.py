"""Prove on real PostgreSQL that Labor AI's close and a supervisor's clock-out never deadlock.

Labor AI closes a forgotten clock through the SAME writer a supervisor's set-clock-out uses
(``labor_review_service.apply_clock_out``), in the same lock order: the settings row FOR SHARE
(Labor AI only), then the operation, the work order and the time entry, then the decision row
(the ledger hook), then the JobCost, then the audit chain lock. Labor AI takes its row locks
``SKIP LOCKED``: a row a person holds makes it skip the entry (``LaborAiLockBusy``), so a human
always wins. SQLite, the unit-test backend, has no row locks, so this runs where it can be real.

1. A supervisor's set-clock-out holds the operation / work order / entry locks (paused inside its
   ledger hook). Labor AI's close of the same entry must give up at once with ``LaborAiLockBusy``
   (no wait, no deadlock), write nothing, and the supervisor's write must then land with its
   ``supervisor`` stamp and its audit row.
2. Labor AI's close holds the same locks (paused inside its ledger hook, after its decision row).
   The supervisor's set-clock-out of the same entry waits, and once Labor AI commits it gets the
   clean 409 for a stale version -- no 40P01, and exactly one close is recorded.
3. Labor AI holds the settings row FOR SHARE while it acts; an Admin's settings PUT (FOR UPDATE)
   waits for that one action and then saves -- no deadlock.

Non-blocking, like every ``verify_*_postgres`` step in ``.github/workflows/e2e.yml``. It runs in
a scratch database created beside ``DATABASE_URL`` and dropped afterwards, and refuses anything
but a local disposable PostgreSQL (``scripts._pg_verify``)::

    ENVIRONMENT=test DATABASE_URL=postgresql://user:pw@localhost:5432/db \\
        python -m scripts.verify_labor_ai_lock_order_postgres
"""

import os
import sys
import threading
import time
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import text

from scripts._pg_verify import require_local_test_postgres, scratch_database

WAIT_SECONDS = 20.0
SKIP_LOCKED_MAX_SECONDS = 5.0


def main() -> None:
    url = require_local_test_postgres(os.environ.get("DATABASE_URL", ""))
    if "app.core.config" in sys.modules:
        raise RuntimeError("app settings were imported before the scratch database was selected")
    with scratch_database(url, "labor_ai_locks_") as scratch_url:
        os.environ["DATABASE_URL"] = scratch_url.render_as_string(hide_password=False)
        _verify(scratch_url.database)
    print("labor AI lock-order verification passed: no deadlock; a person holding the row always wins")


def _verify(scratch_name: str) -> None:  # noqa: C901 - one linear script
    from fastapi import HTTPException

    from app.db.database import Base, SessionLocal, engine
    from app.models.company import Company
    from app.models.labor_ai import LaborAiDecision, LaborAiSettings
    from app.models.time_entry import TimeEntry, TimeEntryType
    from app.models.user import User, UserRole
    from app.models.work_center import WorkCenter
    from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus, WorkOrderType
    from app.schemas.labor_ai import LaborAiSettingsUpdate
    from app.schemas.labor_review import SetClockOutRequest
    from app.services import labor_ai_decisions_service, labor_review_service
    from app.services.audit_service import AuditService
    from app.services.labor_ai_audit import LaborAiAudit
    from app.services.labor_ai_settings_service import read_settings_for_action, update_settings
    from app.services.labor_ai_types import Assessment

    if engine.url.database != scratch_name:
        raise RuntimeError(f"the app engine points at {engine.url.database!r}, not the scratch database")
    if engine.dialect.name != "postgresql":
        raise RuntimeError("the app engine is not PostgreSQL")

    Base.metadata.create_all(engine)
    tag = uuid4().hex[:8]
    now = datetime.utcnow()
    with SessionLocal() as db:
        company = Company(name=f"Labor AI verify {tag}", slug=f"labor-ai-{tag}", is_active=True)
        db.add(company)
        db.flush()

        def person(role: UserRole, label: str) -> User:
            user = User(
                company_id=company.id,
                email=f"{label}-{tag}@example.test",
                employee_id=f"{label[:3].upper()}-{tag}",
                first_name="Synthetic",
                last_name=label.title(),
                hashed_password="unused-test-fixture",
                role=role,
                is_active=True,
            )
            db.add(user)
            return user

        supervisor = person(UserRole.SUPERVISOR, "supervisor")
        operator = person(UserRole.OPERATOR, "operator")
        admin = person(UserRole.ADMIN, "admin")
        wc = WorkCenter(
            company_id=company.id, code=f"LV{tag[:4]}", name="Verify cell", work_center_type="welding", is_active=True
        )
        db.add(wc)
        db.add(
            LaborAiSettings(
                company_id=company.id,
                version=1,
                enabled=True,
                auto_close=True,
                auto_approve=False,
                auto_close_enabled_at=now - timedelta(days=30),
                updated_at=now,
            )
        )
        db.commit()
        company_id = company.id
        supervisor_id, operator_id, admin_id, wc_id = supervisor.id, operator.id, admin.id, wc.id

    counter = iter(range(1, 1000))

    def open_entry() -> int:
        with SessionLocal() as db:
            wo = WorkOrder(
                company_id=company_id,
                work_order_number=f"WO-LV-{tag}-{next(counter)}",
                work_order_type=WorkOrderType.LASER_CUTTING,
                quantity_ordered=1,
                status=WorkOrderStatus.IN_PROGRESS,
                priority=2,
            )
            db.add(wo)
            db.flush()
            op = WorkOrderOperation(
                company_id=company_id,
                work_order_id=wo.id,
                work_center_id=wc_id,
                sequence=10,
                operation_number="10",
                name="Verify step",
                status=OperationStatus.IN_PROGRESS,
            )
            db.add(op)
            db.flush()
            entry = TimeEntry(
                company_id=company_id,
                user_id=operator_id,
                work_order_id=wo.id,
                operation_id=op.id,
                work_center_id=wc_id,
                entry_type=TimeEntryType.RUN,
                clock_in=now - timedelta(hours=10),
                source="kiosk",
            )
            db.add(entry)
            db.commit()
            return entry.id

    def scalar(sql: str, **params):
        with engine.connect() as conn:
            return conn.execute(text(sql), params).scalar()

    def assessment_for(clock_out: datetime) -> Assessment:
        return Assessment(
            verdict="auto_closable",
            reasons=(),
            explanation="Synthetic verify close.",
            confidence=0.8,
            suggested_clock_out=clock_out,
            anchor="shift_end",
        )

    def labor_ai_close(entry_id: int, version: int, *, pause: threading.Event = None, paused=None):
        """Labor AI's close exactly as the sweep issues it (settings FOR SHARE first)."""
        with SessionLocal() as db:
            snapshot = read_settings_for_action(db, company_id)
            assert snapshot is not None and snapshot.auto_close
            audit = LaborAiAudit(db, company_id, trigger="sweep")
            clock_out = now - timedelta(hours=2)

            def ledger(entry):
                decision = labor_ai_decisions_service.record_automatic(
                    db, company_id, entry, assessment_for(clock_out), action="close", trigger="sweep", now=now
                )
                audit.with_decision(decision.id)
                if pause is not None:
                    paused.set()
                    if not pause.wait(WAIT_SECONDS):
                        raise RuntimeError("the verify script never released Labor AI's pause")

            return labor_review_service.apply_clock_out(
                db,
                company_id,
                labor_review_service.LaborActor.labor_ai(),
                audit,
                entry_id,
                clock_out=clock_out,
                reason="Labor AI closed a forgotten clock: synthetic verify",
                version=version,
                clock_out_source="labor_ai",
                now=now,
                require_open=True,
                skip_locked=True,
                ledger=ledger,
            )

    def supervisor_set(entry_id: int, version: int):
        with SessionLocal() as db:
            actor = db.query(User).filter(User.id == supervisor_id).one()
            audit = AuditService(db, user=actor, request=None, company_id=company_id)
            payload = SetClockOutRequest(
                clock_out=now - timedelta(hours=3), reason="Operator stopped at break", version=version
            )
            return labor_review_service.set_clock_out(db, company_id, actor, audit, entry_id, payload, now=now)

    def run_thread(fn, results: dict, key: str) -> threading.Thread:
        def target():
            try:
                results[key] = fn()
            except BaseException as exc:  # noqa: BLE001 - reported by the main thread
                results[key] = exc

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        return thread

    # -- 1. the person holds the row: Labor AI skips at once, the person's write lands ------------
    entry_id = open_entry()
    hold, held = threading.Event(), threading.Event()
    original = labor_ai_decisions_service.on_person_clock_out

    def paused_person_hook(*args, **kwargs):
        held.set()
        if not hold.wait(WAIT_SECONDS):
            raise RuntimeError("the verify script never released the supervisor's pause")
        return original(*args, **kwargs)

    labor_ai_decisions_service.on_person_clock_out = paused_person_hook
    try:
        results: dict = {}
        person_thread = run_thread(lambda: supervisor_set(entry_id, 1), results, "person")
        if not held.wait(WAIT_SECONDS):
            raise RuntimeError("scenario 1: the supervisor never reached its ledger hook")
        started = time.monotonic()
        try:
            labor_ai_close(entry_id, 1)
        except labor_review_service.LaborAiLockBusy:
            elapsed = time.monotonic() - started
        else:
            raise AssertionError("scenario 1: Labor AI closed a clock a person was correcting")
        if elapsed > SKIP_LOCKED_MAX_SECONDS:
            raise AssertionError(f"scenario 1: Labor AI waited {elapsed:.1f}s instead of skipping the locked row")
        hold.set()
        person_thread.join(WAIT_SECONDS)
    finally:
        labor_ai_decisions_service.on_person_clock_out = original
    if isinstance(results.get("person"), BaseException):
        raise AssertionError(f"scenario 1: the supervisor's write failed: {results['person']!r}")
    source = scalar("SELECT clock_out_source FROM time_entries WHERE id = :i", i=entry_id)
    if source != "supervisor":
        raise AssertionError(f"scenario 1: expected the supervisor's close, found {source!r}")
    if scalar("SELECT count(*) FROM labor_ai_decisions WHERE time_entry_id = :i AND mode = 'automatic'", i=entry_id):
        raise AssertionError("scenario 1: Labor AI left a decision row for a close it never made")
    if not scalar(
        "SELECT count(*) FROM audit_logs WHERE resource_type = 'time_entry' AND resource_id = :i "
        "AND lower(action) = 'time_entry_set_clock_out' AND user_id = :u",
        i=entry_id,
        u=supervisor_id,
    ):
        raise AssertionError("scenario 1: the supervisor's audit row is missing")

    # -- 2. Labor AI holds the row: the person waits, then gets a clean stale 409 ------------------
    entry_id = open_entry()
    pause, paused = threading.Event(), threading.Event()
    results = {}
    ai_thread = run_thread(lambda: labor_ai_close(entry_id, 1, pause=pause, paused=paused), results, "ai")
    if not paused.wait(WAIT_SECONDS):
        raise RuntimeError(f"scenario 2: Labor AI never reached its ledger hook: {results.get('ai')!r}")
    person_thread = run_thread(lambda: supervisor_set(entry_id, 1), results, "person")
    time.sleep(1.0)  # let the supervisor block on the operation row
    pause.set()
    ai_thread.join(WAIT_SECONDS)
    person_thread.join(WAIT_SECONDS)
    if isinstance(results.get("ai"), BaseException):
        raise AssertionError(f"scenario 2: Labor AI's close failed: {results['ai']!r}")
    outcome = results.get("person")
    if not (isinstance(outcome, HTTPException) and outcome.status_code == 409):
        raise AssertionError(f"scenario 2: expected the supervisor's stale 409, got {outcome!r}")
    if scalar("SELECT clock_out_source FROM time_entries WHERE id = :i", i=entry_id) != "labor_ai":
        raise AssertionError("scenario 2: Labor AI's close did not land")
    if scalar("SELECT count(*) FROM labor_ai_decisions WHERE time_entry_id = :i", i=entry_id) != 1:
        raise AssertionError("scenario 2: expected exactly one decision row")

    # -- 3. settings FOR SHARE vs the Admin's PUT FOR UPDATE ----------------------------------------
    entry_id = open_entry()
    pause, paused = threading.Event(), threading.Event()
    results = {}
    ai_thread = run_thread(lambda: labor_ai_close(entry_id, 1, pause=pause, paused=paused), results, "ai")
    if not paused.wait(WAIT_SECONDS):
        raise RuntimeError(f"scenario 3: Labor AI never reached its ledger hook: {results.get('ai')!r}")

    def admin_put():
        with SessionLocal() as db:
            actor = db.query(User).filter(User.id == admin_id).one()
            audit = AuditService(db, user=actor, request=None, company_id=company_id)
            current = db.query(LaborAiSettings.version).filter(LaborAiSettings.company_id == company_id).scalar()
            update_settings(
                db,
                company_id,
                actor=actor,
                audit=audit,
                payload=LaborAiSettingsUpdate(version=current, auto_close=False),
            )
            db.commit()
            return "saved"

    put_thread = run_thread(admin_put, results, "put")
    time.sleep(1.0)
    if results.get("put") == "saved":
        raise AssertionError("scenario 3: the settings PUT did not wait for Labor AI's action in flight")
    pause.set()
    ai_thread.join(WAIT_SECONDS)
    put_thread.join(WAIT_SECONDS)
    for key in ("ai", "put"):
        if isinstance(results.get(key), BaseException):
            raise AssertionError(f"scenario 3: {key} failed: {results[key]!r}")
    if scalar("SELECT auto_close FROM labor_ai_settings WHERE company_id = :c", c=company_id):
        raise AssertionError("scenario 3: the Admin's switch-off was not saved")
    if scalar("SELECT count(*) FROM labor_ai_decisions WHERE time_entry_id = :i", i=entry_id) != 1:
        raise AssertionError("scenario 3: Labor AI's in-flight close was lost")
    with SessionLocal() as db:
        # Automatic rows only: scenario 1's supervisor close legitimately writes a ``reviewed`` row
        # (``on_person_clock_out`` -> ``_upsert_reviewed``), a person's ledger label, not a close.
        automatic = (
            db.query(LaborAiDecision)
            .filter(LaborAiDecision.company_id == company_id, LaborAiDecision.mode == "automatic")
            .count()
        )
        if automatic != 2:
            raise AssertionError(f"expected exactly the two Labor AI closes of scenarios 2 and 3, found {automatic}")


if __name__ == "__main__":
    main()
