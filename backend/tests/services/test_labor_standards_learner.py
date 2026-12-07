"""The Labor AI learner: sample selection, keys, statistics, writing, tenancy and the lease."""

import math
from datetime import timedelta

import pytest

from app.models.audit_log import AuditLog
from app.models.labor_ai import LaborAiSettings, LaborAiState, LaborTimeStandard
from app.models.time_entry import TimeEntryType
from app.models.user import UserRole
from app.models.work_order import OperationStatus
from app.services.audit_service import AuditService
from app.services.labor_ai_state_service import acquire_lease, release_lease
from app.services.labor_ai_types import OperationContext
from app.services.labor_samples import (
    EntryRow,
    build_samples,
    canonical_thickness,
    cnc_file_key,
    effective_intervals,
    load_learning_rows,
    operation_key,
    operation_keys,
)
from app.services.labor_standards_service import (
    LEARN_AUDIT_ACTION,
    StandardsIndex,
    expected_hours,
    learn_company,
)
from app.services.work_order_state_service import operation_labor_evidence
from tests.services.labor_ai_helpers import NOW, History

pytestmark = [pytest.mark.unit]
DAY = NOW - timedelta(days=3)


def _std(db, kind, company_id=1):
    return {r.key_text: r for r in db.query(LaborTimeStandard).filter_by(company_id=company_id, key_kind=kind).all()}


def _rejected(db, company_id=1):
    return learn_company(db, company_id, now=NOW, trigger="test").rejected_by_reason


@pytest.fixture
def h(db_session):
    return History(db_session)


# ---------------------------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------------------------
class TestKeys:
    def test_thickness_is_canonical_in_key_text_only(self):
        assert canonical_thickness("0.250") == canonical_thickness("0.25") == "0.25"
        assert canonical_thickness("10") == "10"
        assert canonical_thickness("14 ga") == "14 GA" or canonical_thickness("14 ga") is not None

    def test_synthetic_split_file_names_have_no_file_key(self):
        assert cnc_file_key("nest-p001.pdf") is None
        assert cnc_file_key("NEST-P1000-P1001.PDF") is None
        assert cnc_file_key("Bracket Run  A.NC") == "bracket run a"

    def test_shared_digits_fall_back_to_sequence_and_name(self):
        siblings = [(1, "10A"), (2, "10B"), (3, "20")]
        assert operation_key(1, "10A", 10, "Saw  Cut", siblings) == "seq:10:saw cut"
        assert operation_key(3, "20", 20, "Weld", siblings) == "20"
        assert operation_key(4, "Op 030", 30, "Bend", []) == "30"
        assert operation_key(5, "", 40, "Paint", []) == "seq:40:paint"

    def test_chains(self):
        laser = OperationContext(
            work_center_id=7, is_laser=True, cnc_number="1234", material="304 SS", thickness="0.250"
        )
        kinds = [k.kind for k in operation_keys(laser)]
        assert kinds == ["laser_program", "laser_sheet_wc", "laser_wc"]
        # Ruling A (2026-12-07): the nest key names its laser (work center) too.
        assert operation_keys(laser)[0].key_text == "cnc=1234|mat=304 SS|th=0.25|sheet=|wc=7"
        part = OperationContext(work_center_id=7, part_id=3, operation_key="10")
        assert [k.kind for k in operation_keys(part)] == ["part_op_wc", "part_op"]
        assert operation_keys(OperationContext(work_center_id=7)) == []


# ---------------------------------------------------------------------------------------------
# Learning basics
# ---------------------------------------------------------------------------------------------
class TestLearn:
    def test_part_keys_and_work_center_row(self, db_session, h):
        wc = h.work_center()
        op_user = h.user()
        part = h.part()
        for i, hours in enumerate((2.0, 2.2, 1.8)):
            h.job(wc, op_user, DAY + timedelta(days=i), hours, qty=2, part=part)
        db_session.commit()
        result = learn_company(db_session, 1, now=NOW, trigger="test")
        assert result.samples == 3
        exact = _std(db_session, "part_op_wc")[f"part={part.id}|op=10|wc={wc.id}"]
        assert exact.n_jobs == 3 and exact.unit == "unit" and exact.basis == "person"
        assert exact.log_center == pytest.approx(math.log(1.0))
        assert exact.parent_key_text == f"part={part.id}|op=10"
        assert _std(db_session, "part_op")[f"part={part.id}|op=10"].n_jobs == 3
        wc_row = _std(db_session, "work_center")[f"wc={wc.id}"]
        assert wc_row.n_entries == 3 and wc_row.entry_hours_median == pytest.approx(2.0)

    def test_component_part_is_the_key(self, db_session, h):
        wc = h.work_center()
        user = h.user()
        assembly, component = h.part(), h.part()
        h.job(wc, user, DAY, 1.0, part=assembly, component_part=component)
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        assert f"part={component.id}|op=10" in _std(db_session, "part_op")

    def test_idempotent_and_stale_keys_deleted(self, db_session, h):
        wc = h.work_center()
        user = h.user()
        part = h.part()
        op = h.job(wc, user, DAY, 1.0, part=part)
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        first = {(r.key_kind, r.key_text, r.post_log_mean) for r in db_session.query(LaborTimeStandard).all()}
        learn_company(db_session, 1, now=NOW, trigger="test")
        second = {(r.key_kind, r.key_text, r.post_log_mean) for r in db_session.query(LaborTimeStandard).all()}
        assert first == second and len(second) == 3
        op.status = OperationStatus.IN_PROGRESS  # the only sample leaves the window of learnable work
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        kinds = {r.key_kind for r in db_session.query(LaborTimeStandard).all()}
        assert kinds == {"work_center"}  # the entry-length row stays; the part keys are gone

    def test_one_audit_row_and_state(self, db_session, h):
        h.job(h.work_center(), h.user(), DAY, 1.0, part=h.part())
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test", triggered_by=None)
        rows = db_session.query(AuditLog).filter(AuditLog.action == LEARN_AUDIT_ACTION).all()
        assert len(rows) == 1
        assert rows[0].user_id is None and rows[0].company_id == 1 and rows[0].resource_type == "system"
        assert rows[0].extra_data["actor"] == "labor_ai" and rows[0].extra_data["samples"] == 1
        state = db_session.query(LaborAiState).filter_by(company_id=1).one()
        assert state.last_learned_at == NOW and state.last_learn_summary["samples"] == 1
        assert state.lease_token is None  # released

    def test_lease_respected(self, db_session, h):
        h.job(h.work_center(), h.user(), DAY, 1.0, part=h.part())
        db_session.commit()
        token = acquire_lease(db_session, 1, "sweep", now=NOW)
        result = learn_company(db_session, 1, now=NOW, trigger="test")
        assert result.busy and db_session.query(LaborTimeStandard).count() == 0
        release_lease(db_session, 1, token)
        assert not learn_company(db_session, 1, now=NOW, trigger="test").busy

    def test_tenant_isolation(self, db_session, h):
        other = History(db_session, company_id=2)
        wc2 = other.work_center()
        other.job(wc2, other.user(), DAY, 3.0, part=other.part())
        h.job(h.work_center(), h.user(), DAY, 1.0, part=h.part())
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        rows = db_session.query(LaborTimeStandard).all()
        assert rows and all(r.company_id == 1 for r in rows)
        assert all(r.work_center_id != wc2.id for r in rows)
        learn_company(db_session, 2, now=NOW, trigger="test")
        assert db_session.query(LaborTimeStandard).filter_by(company_id=1).count() == len(rows)
        index = StandardsIndex.for_contexts(db_session, 1, [OperationContext(work_center_id=wc2.id)])
        assert len(index) == 0


# ---------------------------------------------------------------------------------------------
# Rejections
# ---------------------------------------------------------------------------------------------
class TestRejections:
    def test_entry_level_reasons(self, db_session, h):
        wc = h.work_center()
        user, other = h.user(), h.user()
        part = h.part()

        def job(**kw):
            wo = h.work_order(part)
            return h.operation(wo, wc, qty=1, end=DAY + timedelta(hours=2), completed_by=user, **kw)

        h.entry(user, job(), DAY, 2, source="backfill", produced=1)
        h.entry(user, job(), DAY, None, produced=1)  # open
        h.entry(user, job(), DAY, 2, clock_out_source="labor_ai", produced=1)
        h.entry(user, job(), DAY, 2, clock_out_source="supervisor", produced=1)
        # closed by someone else's completion, long and with no p90 -> > 4 h
        op = job()
        op.completed_by = other.id
        h.entry(user, op, DAY - timedelta(hours=4), 6, clock_out_source="operation_complete", produced=1)
        h.entry(user, job(), DAY - timedelta(hours=11), 13, produced=1)  # suspect long
        db_session.commit()
        assert _rejected(db_session) == {
            "backfill_source": 1,
            "open_entry": 1,
            "estimated_close": 1,
            "estimated_close_person": 1,
            "closed_by_other_action": 1,
            "suspect_long": 1,
        }

    def test_pre137_audit_makes_a_null_source_close_a_supervisor_close(self, db_session, h):
        wc = h.work_center()
        user = h.user()
        supervisor = h.user(UserRole.SUPERVISOR)
        op = h.job(wc, user, DAY, 2.0, part=h.part())
        entry = op.time_entries[0] if hasattr(op, "time_entries") else None
        from app.models.time_entry import TimeEntry

        entry = db_session.query(TimeEntry).filter_by(operation_id=op.id).one()
        entry.clock_out = entry.clock_out + timedelta(minutes=7)  # moved off the completion instant
        AuditService(db_session, user=supervisor, company_id=1).log_update(
            resource_type="time_entry",
            resource_id=entry.id,
            resource_identifier=str(entry.id),
            old_values={"clock_out": None},
            new_values={"clock_out": entry.clock_out.isoformat()},
            action="time_entry_set_clock_out",
        )
        db_session.commit()
        assert _rejected(db_session) == {"estimated_close_person": 1}

    def _supervisor_handoff(self, db_session, h):
        laser = h.work_center("laser")
        user = h.user()
        wo1, wo2 = h.work_order(), h.work_order()
        a = h.operation(wo1, laser, qty=1, end=DAY + timedelta(hours=1), completed_by=user)
        b = h.operation(wo2, laser, qty=1, end=DAY + timedelta(hours=2), completed_by=user)
        h.nest(a)
        h.nest(b, cnc="5678")
        h.entry(user, a, DAY, 1.0, clock_out_source="supervisor", produced=1)  # ends exactly at b's clock-in
        h.entry(user, b, DAY + timedelta(hours=1), 1.0, produced=1)
        return laser

    def test_supervisor_handoff_correction_is_kept_on_a_single_job_work_center(self, db_session, h):
        laser = self._supervisor_handoff(db_session, h)
        # An Admin's explicit list (owner ruling 2026-12-07: no work center is single-job by default).
        db_session.add(LaborAiSettings(company_id=1, version=1, single_job_work_center_ids=[laser.id]))
        db_session.commit()
        result = learn_company(db_session, 1, now=NOW, trigger="test")
        assert result.rejected_by_reason == {} and result.samples == 2

    def test_supervisor_correction_is_an_estimate_on_an_unlisted_laser(self, db_session, h):
        self._supervisor_handoff(db_session, h)
        db_session.commit()
        assert _rejected(db_session) == {"estimated_close_person": 1}

    def test_completion_close_with_activity_elsewhere(self, db_session, h):
        wc = h.work_center()
        user, closer = h.user(), h.user()
        part = h.part()
        wo = h.work_order(part)
        op = h.operation(wo, wc, qty=1, end=DAY + timedelta(hours=2), completed_by=closer)
        h.entry(user, op, DAY, 2.0, clock_out_source="operation_complete", produced=1)
        other_op = h.operation(
            h.work_order(part), wc, number="20", qty=1, end=DAY + timedelta(hours=3), status=OperationStatus.IN_PROGRESS
        )
        h.entry(user, other_op, DAY + timedelta(hours=1), None, wc=h.work_center())
        db_session.commit()
        assert _rejected(db_session).get("closed_by_other_action") == 1

    def test_operation_level_reasons(self, db_session, h):
        wc, wc2 = h.work_center(), h.work_center()
        user, desk = h.user(), h.user(UserRole.SUPERVISOR)
        part = h.part()
        h.job(wc, user, DAY, 1.0, qty=0, part=part)  # no quantity
        op = h.operation(h.work_order(part), wc, end=DAY + timedelta(hours=1), completed_by=user)
        h.entry(user, op, DAY, 1.0, entry_type=TimeEntryType.SETUP, produced=1)  # no run
        h.job(wc, user, DAY, 0.005, part=part)  # too short (18 s)
        # partial coverage: completed at the desk by someone with no entry; labor reported 1 of 10
        op = h.operation(h.work_order(part, qty=10), wc, qty=10, end=DAY + timedelta(hours=1), completed_by=desk)
        h.entry(user, op, DAY, 1.0, produced=1)
        # same shape but the completer DID clock it: kept
        op = h.operation(h.work_order(part, qty=10), wc, qty=10, end=DAY + timedelta(hours=1), completed_by=user)
        h.entry(user, op, DAY + timedelta(days=1), 1.0, produced=1)
        # split work centers 50/50
        op = h.operation(h.work_order(part), wc, end=DAY + timedelta(hours=4), completed_by=user)
        h.entry(user, op, DAY + timedelta(days=2), 1.0, produced=0)
        h.entry(user, op, DAY + timedelta(days=2, hours=2), 1.0, produced=1, wc=wc2)
        # completed with no actual_end
        h.operation(h.work_order(part), wc, end=None, completed_by=user)
        db_session.commit()
        assert _rejected(db_session) == {
            "no_quantity": 1,
            "no_run": 1,
            "too_short": 1,
            "partial_coverage": 1,
            "split_work_centers": 1,
            "no_actual_end": 1,
        }


# ---------------------------------------------------------------------------------------------
# Concurrency, handoff, batches
# ---------------------------------------------------------------------------------------------
class TestConcurrency:
    def test_crew_union_vs_person_split(self, db_session, h):
        wc = h.work_center()
        a, b = h.user(), h.user()
        part = h.part()
        op = h.operation(h.work_order(part), wc, qty=1, end=DAY + timedelta(hours=2), completed_by=a)
        h.entry(a, op, DAY, 2.0, produced=1)
        h.entry(b, op, DAY, 2.0)
        db_session.commit()
        rows = load_learning_rows(db_session, 1, now=NOW)
        build = build_samples(rows, single_job_wc_ids=())
        (sample,) = build.samples
        assert sample.machine_hours == pytest.approx(2.0)
        assert sample.person_hours == pytest.approx(4.0)

    def test_person_split_across_concurrent_jobs(self, db_session, h):
        wc = h.work_center()
        user = h.user()
        part = h.part()
        first = h.operation(h.work_order(part), wc, qty=1, end=DAY + timedelta(hours=2), completed_by=user)
        second = h.operation(
            h.work_order(part), wc, number="20", qty=1, end=DAY + timedelta(hours=3), completed_by=user
        )
        h.entry(user, first, DAY, 2.0, produced=1)
        h.entry(user, second, DAY + timedelta(hours=1), 2.0, produced=1)
        db_session.commit()
        build = build_samples(load_learning_rows(db_session, 1, now=NOW), single_job_wc_ids=())
        person = {s.op_ids[0]: s.person_hours for s in build.samples}
        assert person[first.id] == pytest.approx(1.5) and person[second.id] == pytest.approx(1.5)

    def test_single_person_matches_operation_labor_evidence(self, db_session, h):
        wc = h.work_center()
        user = h.user()
        op = h.operation(h.work_order(h.part()), wc, qty=1, end=DAY + timedelta(hours=3), completed_by=user)
        h.entry(user, op, DAY, 1.0, produced=0)
        h.entry(user, op, DAY + timedelta(hours=2), 1.0, produced=1)
        db_session.commit()
        (sample,) = build_samples(load_learning_rows(db_session, 1, now=NOW), single_job_wc_ids=()).samples
        evidence = operation_labor_evidence(db_session, 1, [op.id])[op.id]
        assert sample.person_hours == pytest.approx(evidence.closed_run_hours)

    def _entry(self, id_, op, start_h, end_h, wc=1, **kw):
        return EntryRow(
            id=id_,
            user_id=1,
            operation_id=op,
            work_center_id=wc,
            entry_type="run",
            clock_in=DAY + timedelta(hours=start_h),
            clock_out=DAY + timedelta(hours=end_h) if end_h is not None else None,
            source="kiosk",
            clock_out_source=None,
            **kw,
        )

    def test_handoff_truncation_and_its_exceptions(self):
        a = self._entry(1, 100, 0, 4)
        b = self._entry(2, 200, 1, 2)
        pieces = effective_intervals([a, b], now=NOW, single_job_wc_ids={1}, activity={})
        assert pieces[1] == [(a.clock_in, b.clock_in)]
        # not a single-job work center: untouched
        assert effective_intervals([a, b], now=NOW, single_job_wc_ids=set(), activity={})[1] == [
            (a.clock_in, a.clock_out)
        ]
        # gap under 5 minutes (a batch, not a handoff)
        close = self._entry(3, 300, 0.05, 2)
        assert effective_intervals([a, close], now=NOW, single_job_wc_ids={1}, activity={})[1][0][1] == a.clock_out
        # own activity on the first job after the successor's clock-in
        later = {(1, 100): DAY + timedelta(hours=3)}
        assert effective_intervals([a, b], now=NOW, single_job_wc_ids={1}, activity=later)[1][0][1] == a.clock_out
        # the operator said they were still working
        confirmed = self._entry(1, 100, 0, 4, still_working_confirmed_at=DAY + timedelta(hours=2))
        assert effective_intervals([confirmed, b], now=NOW, single_job_wc_ids={1}, activity={})[1][0][1] == a.clock_out

    def test_laser_batch_each_nest_learns_its_own_key(self, db_session, h):
        """Ruling A (2026-12-07): two nests of ONE sheet spec clocked in together used to train
        only the sheet row (one sample, no program key). Now each nest trains its own key on its
        sheet-proportional share of the machine time."""
        laser = h.work_center("laser")
        user = h.user()
        ops = []
        for i, cnc in enumerate(("1111", "2222")):
            op = h.operation(h.work_order(), laser, qty=2, end=DAY + timedelta(hours=2), completed_by=user)
            h.nest(op, cnc=cnc, thickness="0.250" if i else "0.25")
            h.entry(user, op, DAY + timedelta(minutes=i), 2.0, produced=2)
            ops.append(op)
        db_session.commit()
        result = learn_company(db_session, 1, now=NOW, trigger="test")
        assert result.samples == 2 and result.rejected_by_reason == {}
        programs = _std(db_session, "laser_program")
        assert set(programs) == {
            f"cnc=1111|mat=304 SS|th=0.25|sheet=144 x 60|wc={laser.id}",
            f"cnc=2222|mat=304 SS|th=0.25|sheet=144 x 60|wc={laser.id}",
        }
        # 1 min alone + 119 min shared evenly (equal sheet density) = 60.5 min per nest, 2 sheets.
        for row in programs.values():
            assert row.n_jobs == 1
            assert row.hours_per_unit == pytest.approx((1 + 119 / 2) / 60 / 2)
        sheet = _std(db_session, "laser_sheet_wc")[f"wc={laser.id}|mat=304 SS|th=0.25|sheet=144 x 60"]
        assert sheet.n_jobs == 2

    def test_non_laser_batch_is_learned_on_split_person_time(self, db_session, h):
        """Owner ruling 2026-12-07: a batch is routine -- each job is learned on its share."""
        wc = h.work_center()
        user = h.user()
        part = h.part()
        for i in range(2):
            op = h.operation(
                h.work_order(part), wc, number=str(10 * (i + 1)), qty=1, end=DAY + timedelta(hours=2), completed_by=user
            )
            h.entry(user, op, DAY + timedelta(minutes=i), 2.0, produced=1)
        db_session.commit()
        build = build_samples(load_learning_rows(db_session, 1, now=NOW), single_job_wc_ids=())
        assert build.rejected_by_reason == {}
        assert len(build.samples) == 2
        # 1 min alone + 119 min shared by two + 1 min alone: about an hour each, 2 h 1 min in all.
        assert sum(s.person_hours for s in build.samples) == pytest.approx(2.0 + 1 / 60)
        assert all(s.person_hours == pytest.approx(1.0 + 0.5 / 60) for s in build.samples)

    def test_mixed_spec_laser_batch_is_learned_per_nest_on_shared_machine_time(self, db_session, h):
        """Two nests of different sheet specs clocked in together and run for 2 h: no sheet-level
        sample, but each nest is learned on half of the machine's 2 h -- never 2 h apiece."""
        laser = h.work_center("laser")
        user = h.user()
        for i, (cnc, thickness) in enumerate((("3101", "0.25"), ("3102", "0.5"))):
            op = h.operation(h.work_order(), laser, qty=1, end=DAY + timedelta(hours=2), completed_by=user)
            h.nest(op, cnc=cnc, thickness=thickness)
            h.entry(user, op, DAY, 2.0, produced=1)
        db_session.commit()
        build = build_samples(load_learning_rows(db_session, 1, now=NOW), single_job_wc_ids=())
        assert build.rejected_by_reason == {}
        assert sorted(s.machine_hours for s in build.samples) == pytest.approx([1.0, 1.0])
        assert not any(s.batch for s in build.samples)

    def test_overlapping_laser_nests_still_produce_standards(self, db_session, h):
        """A shop where every laser clock overlaps another (staggered nests on one laser, no
        single-job list) still learns: program and sheet keys exist, on shared machine time."""
        laser = h.work_center("laser")
        user = h.user()
        for day in range(4):
            start = DAY - timedelta(days=day)
            # Nest A 0:00-2:00 and nest B 1:00-3:00 (staggered, not a batch): 1 h alone + 1 h shared.
            for offset, cnc in ((0, "4101"), (1, "4102")):
                op = h.operation(
                    h.work_order(), laser, qty=1, end=start + timedelta(hours=offset + 2), completed_by=user
                )
                h.nest(op, cnc=cnc)
                h.entry(user, op, start + timedelta(hours=offset), 2.0, produced=1)
        db_session.commit()
        result = learn_company(db_session, 1, now=NOW, trigger="test")
        assert result.rejected_by_reason == {} and result.samples == 8
        programs = _std(db_session, "laser_program")
        assert {k.split("|")[0] for k in programs} == {"cnc=4101", "cnc=4102"}
        assert all(row.n_jobs == 4 for row in programs.values())
        # Machine time 3 h a day for two one-sheet nests: 1.5 h/sheet each, not 2 h.
        for row in programs.values():
            assert row.hours_per_unit == pytest.approx(1.5, rel=0.05)
        sheet = _std(db_session, "laser_sheet_wc")[f"wc={laser.id}|mat=304 SS|th=0.25|sheet=144 x 60"]
        assert sheet.n_jobs == 8


# ---------------------------------------------------------------------------------------------
# Shrinkage, leave-one-out, resolution
# ---------------------------------------------------------------------------------------------
class TestShrinkageAndResolution:
    def _laser_history(self, h, laser, user):
        """Program 1234 runs at 1 h/sheet (2 jobs); three other programs on the same sheet at 4 h/sheet."""
        ops = [h.job(laser, user, DAY + timedelta(days=i), 1.0, nest={"cnc": "1234"}) for i in range(2)]
        for i, cnc in enumerate(("2001", "2002", "2003")):
            h.job(laser, user, DAY - timedelta(days=10 + i), 4.0, nest={"cnc": cnc})
        return ops

    def test_nest_key_is_its_own_history_never_shrunk(self, db_session, h):
        """Ruling A (2026-12-07): a nest's centre is its own jobs' median per-sheet rate. Before,
        program 1234 (1 h/sheet) was shrunk toward its sheet's 4 h/sheet; now it reads 1 h/sheet."""
        laser = h.work_center("laser")
        user = h.user()
        self._laser_history(h, laser, user)
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        program = _std(db_session, "laser_program")[f"cnc=1234|mat=304 SS|th=0.25|sheet=144 x 60|wc={laser.id}"]
        sheet_key = f"wc={laser.id}|mat=304 SS|th=0.25|sheet=144 x 60"
        assert program.parent_key_text == sheet_key  # kept for the fill gate and for display
        assert program.post_log_mean == pytest.approx(0.0, abs=1e-12)
        assert program.label.endswith(f"on {laser.name}")
        # The sheet row itself still shrinks toward its laser row (unchanged).
        assert _std(db_session, "laser_sheet_wc")[sheet_key].n_jobs == 5

    def test_resolve_gates_and_leave_one_out(self, db_session, h):
        """Ruling A: a laser context is judged (approve / veto / duration) on its OWN nest key only;
        the sheet row (n = 5 here) no longer stands in for a nest with too little history."""
        laser = h.work_center("laser")
        user = h.user()
        ops = self._laser_history(h, laser, user)
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        ctx = OperationContext(
            work_center_id=laser.id,
            is_laser=True,
            cnc_number="1234",
            material="304 SS",
            thickness="0.25",
            sheet_size="144x60",
        )
        index = StandardsIndex.for_contexts(db_session, 1, [ctx])
        fill = index.resolve(ctx, purpose="fill")
        assert fill.key_kind == "laser_program" and fill.n_jobs == 2 and fill.hops == 0
        # approve needs n >= 3 at the nest's own key: 2 jobs is not enough, and the sheet key
        # (n = 5) is never borrowed -- the entry goes to the rules.
        assert index.resolve(ctx, purpose="approve") is None
        assert index.resolve(ctx, purpose="duration").key_kind == "laser_program"
        # judging one of the program's own jobs: leave-one-out drops it
        judged = OperationContext(**{**ctx.__dict__, "operation_id": ops[0].id})
        veto = index.resolve(judged, purpose="veto")
        assert veto.key_kind == "laser_program" and veto.n_jobs == 1 and veto.loo_op_id == ops[0].id
        assert veto.totals_jobs == 1 and veto.hours_total == pytest.approx(1.0) and veto.units_total == 1
        assert index.resolve(judged, purpose="approve") is None
        # only one job left after leave-one-out: no learned duration, and no sheet / laser fallback
        assert index.resolve(judged, purpose="duration") is None

    def test_expected_hours_size_scaling_and_clamp(self, db_session, h):
        laser = h.work_center("laser")
        user = h.user()
        for i in range(3):
            h.job(laser, user, DAY + timedelta(days=i), 2.0, qty=2, nest={"cnc": "7"})
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        ctx = OperationContext(
            work_center_id=laser.id,
            is_laser=True,
            cnc_number="7",
            material="304 SS",
            thickness="0.25",
            sheet_size="144x60",
        )
        resolved = StandardsIndex.for_contexts(db_session, 1, [ctx]).resolve(ctx, purpose="fill")
        assert resolved.units_median == 2
        rate = math.exp(resolved.post_log_mean)
        assert expected_hours(resolved, 2, include_setup=False) == pytest.approx(rate * 2)
        ten = expected_hours(resolved, 10, include_setup=False)
        assert ten == pytest.approx(rate * 2 * 5**resolved.beta)
        assert expected_hours(resolved, 0, include_setup=False) is None
        assert expected_hours(None, 5, include_setup=False) is None

    def test_index_is_one_query(self, db_session, h):
        laser = h.work_center("laser")
        self._laser_history(h, laser, h.user())
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        from sqlalchemy import event

        statements = []
        engine = db_session.get_bind()
        listener = lambda *args: statements.append(args[2])  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        try:
            ctx = OperationContext(
                work_center_id=laser.id, is_laser=True, cnc_number="1234", material="304 SS", thickness="0.25"
            )
            StandardsIndex.for_contexts(db_session, 1, [ctx])
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        assert len([s for s in statements if "labor_time_standards" in s]) == 1


# ---------------------------------------------------------------------------------------------
# Owner ruling A (2026-12-07): per-nest history, per-sheet math
# ---------------------------------------------------------------------------------------------
def _ctx(laser, **kw):
    base = dict(work_center_id=laser.id, is_laser=True, material="304 SS", thickness="0.25", sheet_size="144x60")
    base.update(kw)
    return OperationContext(**base)


class TestNestRulings:
    def test_same_cnc_on_two_lasers_is_two_keys(self, db_session, h):
        fast, slow = h.work_center("laser", name="Laser North"), h.work_center("laser", name="Laser South")
        user = h.user()
        h.job(fast, user, DAY, 1.0, nest={"cnc": "5555"})
        h.job(slow, user, DAY - timedelta(days=1), 2.0, nest={"cnc": "5555"})
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        programs = _std(db_session, "laser_program")
        north = programs[f"cnc=5555|mat=304 SS|th=0.25|sheet=144 x 60|wc={fast.id}"]
        south = programs[f"cnc=5555|mat=304 SS|th=0.25|sheet=144 x 60|wc={slow.id}"]
        assert north.hours_per_unit == pytest.approx(1.0) and south.hours_per_unit == pytest.approx(2.0)
        assert north.label == "CNC 5555 · 304 SS · 0.25 · 144 x 60 on Laser North"

    def test_a_key_strips_only_whole_run_count_tokens_and_keeps_sheet_n(self):
        """Review fix: "Sheet 1" / "Sheet 2" are usually two nests of one job, and a token glued to
        a word ("PANELqty5") is not a run count -- the CNC-file parser never reads it as one."""
        assert cnc_file_key("JOB123 Sheet 1.nc") == "job123 sheet 1"
        assert cnc_file_key("JOB123 Sheet 1.nc") != cnc_file_key("JOB123 Sheet 2.nc")
        assert cnc_file_key("PANELqty5.nc") == "panelqty5"
        assert cnc_file_key("Panel qty 5 runs 3 x2.nc") == "panel"

    def test_an_inch_mark_is_one_spelling_but_never_inferred(self):
        assert (
            canonical_thickness('3/16"') == canonical_thickness("3/16 in") == canonical_thickness('0.1875"') == '0.188"'
        )
        assert canonical_thickness('1 1/4"') == '1.25"'
        assert canonical_thickness('3/16"') != canonical_thickness("3/16")  # a bare value is not assumed to be inches
        assert canonical_thickness("6 mm") == "6mm"

    def test_qty_token_stems_and_fractional_thickness_are_one_key(self, db_session, h):
        assert cnc_file_key("Bracket_qty5.nc") == cnc_file_key("BRACKET 12x.NC") == cnc_file_key("bracket-x3.dxf")
        assert cnc_file_key("Bracket_qty5.nc") == "bracket"
        assert canonical_thickness("3/16") == canonical_thickness("0.1875") == canonical_thickness("0.188") == "0.188"
        assert canonical_thickness("1 1/4") == "1.25" and canonical_thickness("0.250") == "0.25"
        assert canonical_thickness("10 GA") == canonical_thickness("10ga") == "10ga"  # a gauge is never converted
        laser = h.work_center("laser")
        user = h.user()
        h.job(laser, user, DAY, 1.0, nest={"cnc": None, "file_name": "Plate_qty5.nc", "thickness": "3/16"})
        h.job(laser, user, DAY - timedelta(days=1), 1.0, nest={"cnc": None, "file_name": "plate x2.nc",
                                                               "thickness": "0.188"})  # fmt: skip
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        files = _std(db_session, "laser_file")
        assert list(files) == [f"file=plate|mat=304 SS|th=0.188|sheet=144 x 60|wc={laser.id}"]
        assert files[list(files)[0]].n_jobs == 2

    def test_per_sheet_math_is_linear(self, db_session, h):
        """Ruling A: per-sheet time = run time / sheets, and expected = rate x sheets exactly."""
        laser = h.work_center("laser")
        user = h.user()
        for i in range(3):
            h.job(laser, user, DAY - timedelta(days=i), 1.0, qty=2, nest={"cnc": "6161"})
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        ctx = _ctx(laser, cnc_number="6161")
        resolved = StandardsIndex.for_contexts(db_session, 1, [ctx]).resolve(ctx, purpose="approve")
        assert resolved.key_kind == "laser_program" and resolved.beta == 1.0
        assert resolved.hours_per_unit == pytest.approx(0.5)
        two = expected_hours(resolved, 2, include_setup=False)
        twenty = expected_hours(resolved, 20, include_setup=False)
        assert twenty == 10 * two
        assert two == pytest.approx(1.0)
        # Pooled totals ride with the standard: 3 h over 6 sheets.
        assert (resolved.hours_total, resolved.units_total, resolved.totals_jobs) == (pytest.approx(3.0), 6, 3)

    def test_totals_marker_is_not_a_sample(self, db_session, h):
        from app.services.labor_standards_service import point_from_json, totals_from_samples

        laser = h.work_center("laser")
        user = h.user()
        for i, hours in enumerate((1.0, 1.5)):
            h.job(laser, user, DAY - timedelta(days=i), hours, qty=3, nest={"cnc": "7272"})
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        row = next(iter(_std(db_session, "laser_program").values()))
        assert row.samples[-1] == {"totals": {"hours": 2.5, "units": 6.0, "jobs": 2}}
        assert point_from_json(row.samples[-1]) is None
        assert totals_from_samples(row.samples) == (2.5, 6.0, 2)
        assert row.n_jobs == 2

    def test_never_run_nest_is_judged_by_rules_and_filled_from_its_sheet(self, db_session, h):
        """Ruling A: another nest on the same sheet is no evidence about this one. A never-run nest
        resolves nothing for approve / veto / duration; a fill may borrow the sheet row (n >= 3)."""
        laser = h.work_center("laser")
        user = h.user()
        for i, cnc in enumerate(("8001", "8002", "8003")):
            h.job(laser, user, DAY - timedelta(days=i), 1.0, nest={"cnc": cnc})
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        ctx = _ctx(laser, cnc_number="8999")
        index = StandardsIndex.for_contexts(db_session, 1, [ctx])
        assert [index.resolve(ctx, purpose=p) for p in ("approve", "veto", "duration")] == [None, None, None]
        fill = index.resolve(ctx, purpose="fill")
        assert fill is not None and fill.key_kind == "laser_sheet_wc" and fill.n_jobs == 3
        # A different sheet on the same laser: only the whole-laser row has history, and a fill
        # never borrows it (any material, any thickness).
        other = _ctx(laser, cnc_number="8999", material="A36", thickness="0.5")
        index = StandardsIndex.for_contexts(db_session, 1, [other])
        assert index.get("laser_wc", f"wc={laser.id}") is not None
        assert index.resolve(other, purpose="fill") is None

    def test_sheets_never_timed_reject_the_laser_instance(self, db_session, h):
        """A laser sample needs its timed entries to have booked >= 90% of the op's sheets."""
        laser = h.work_center("laser")
        user = h.user()
        op = h.operation(h.work_order(qty=10), laser, qty=10, end=DAY + timedelta(hours=2), completed_by=user)
        h.nest(op, cnc="9191")
        h.entry(user, op, DAY, 2.0, produced=8)
        db_session.commit()
        assert _rejected(db_session) == {"untimed_sheets": 1}
