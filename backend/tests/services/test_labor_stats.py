"""Labor AI statistics (``app/services/labor_stats.py``): pure functions, hand-checked values."""

import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.services import labor_stats as s

pytestmark = [pytest.mark.unit]
T0 = datetime(2026, 12, 1, 14, 0)  # naive UTC = 08:00 Central


def h(hours: float) -> timedelta:
    return timedelta(hours=hours)


class TestQuantiles:
    def test_n1(self):
        assert s.quantile([3.0], 0.1) == 3.0 and s.quantile([3.0], 0.9) == 3.0 and s.median([3.0]) == 3.0

    def test_n2_linear_interpolation(self):
        assert s.quantile([1.0, 3.0], 0.5) == pytest.approx(2.0)
        assert s.quantile([1.0, 3.0], 0.9) == pytest.approx(2.8)

    def test_n3(self):
        assert s.median([5.0, 1.0, 3.0]) == 3.0
        assert s.quantile([1.0, 3.0, 5.0], 0.25) == pytest.approx(2.0)

    def test_n10(self):
        xs = list(range(1, 11))
        assert s.median(xs) == pytest.approx(5.5)
        assert s.quantile(xs, 0.9) == pytest.approx(9.1)
        assert s.quantile(xs, 0.1) == pytest.approx(1.9)


class TestSpreadAndCentre:
    def test_range_over_dn_for_small_n(self):
        assert s.robust_log_spread([0.0]) == 0.0
        assert s.robust_log_spread([0.0, 1.128]) == pytest.approx(1.0)
        assert s.robust_log_spread([0.0, 0.5, 1.693]) == pytest.approx(1.0)
        assert s.robust_log_spread([0.0, 0.1, 0.2, 2.059]) == pytest.approx(1.0)

    def test_mad_from_n5(self):
        xs = [0.0, 1.0, 2.0, 3.0, 4.0]
        # median 2, absolute deviations 2,1,0,1,2 -> MAD 1
        assert s.robust_log_spread(xs) == pytest.approx(1.4826)

    def test_small_n_consistent_uses_median(self):
        assert s.small_n_center([math.log(1.0), math.log(1.8)]) == (pytest.approx(math.log(1.8) / 2), False)

    def test_small_n_inconsistent_takes_the_smaller(self):
        center, inconsistent = s.small_n_center([math.log(1.0), math.log(3.0)])
        assert inconsistent and center == pytest.approx(0.0)
        center, inconsistent = s.small_n_center([math.log(1.0), math.log(1.2), math.log(5.0)])
        assert inconsistent and center == pytest.approx((0.0 + math.log(1.2)) / 2)

    def test_n4_is_always_the_median(self):
        xs = [0.0, 0.1, 0.2, 3.0]
        assert s.small_n_center(xs) == (pytest.approx(0.15), False)

    def test_trim_only_from_n5(self):
        assert s.trim_log_outliers([0.0, 0.0, 0.0, 9.0]) == [0, 1, 2, 3]
        assert s.trim_log_outliers([0.0, 0.1, -0.1, 0.05, 5.0]) == [0, 1, 2, 3]


class TestPosteriorBandConfidence:
    def test_posterior_with_parent(self):
        mu, sp = s.posterior(m=1.0, s=0.0, n=1, parent_mu=0.0, k=1.0, sigma0=0.35, nu0=4)
        assert mu == pytest.approx(0.5)
        sigma = math.sqrt(4 * 0.35**2 / 4)
        assert sp == pytest.approx(sigma * math.sqrt(1 + 1 / 2))

    def test_posterior_without_parent(self):
        mu, sp = s.posterior(m=0.7, s=0.2, n=3, parent_mu=None, k=1.0, sigma0=0.35, nu0=4)
        assert mu == 0.7
        var = (4 * 0.35**2 + 2 * 0.2**2) / 6
        assert sp == pytest.approx(math.sqrt(var) * math.sqrt(1 + 1 / 3))

    @pytest.mark.parametrize(
        "n,s_within,low,high",
        [(1, 0.2, 0.49, 2.02), (20, 0.2, 0.68, 1.48)],
    )
    def test_band_table(self, n, s_within, low, high):
        # The spec's table (section 2.6): a key with a parent at K = 1 and the default sigma0.
        mu, sp = s.posterior(m=0.0, s=s_within, n=n, parent_mu=0.0, k=1.0, sigma0=0.35, nu0=4)
        lo, hi = s.band(mu, sp)
        assert lo == pytest.approx(low, abs=0.01) and hi == pytest.approx(high, abs=0.01)

    def test_band_at_n3_narrows_between(self):
        bands = []
        for n in (1, 3, 20):
            _, sp = s.posterior(0.0, 0.2, n, None, 1.0, 0.35, 4)
            bands.append(s.band(0.0, sp)[1])
        assert bands[0] > bands[1] > bands[2]

    def test_display_confidence(self):
        assert s.display_confidence(None) == 0.0
        assert s.display_confidence(0) == 1.0
        assert 0.0 < s.display_confidence(0.5) < s.display_confidence(0.2) < 1.0


class TestEmpiricalBayes:
    def test_sigma0_default_until_enough_keys_and_floor(self):
        assert s.eb_sigma0([0.1, 0.2], default=0.35, min_keys=5) == 0.35
        assert s.eb_sigma0([0.1, 0.2, 0.3, 0.4, 0.5], default=0.35, min_keys=5) == pytest.approx(0.3)
        assert s.eb_sigma0([0.0] * 5, default=0.35, min_keys=5) == s.SIGMA0_FLOOR

    def test_k_default_and_clamp(self):
        assert s.eb_shrinkage_k([0.1] * 4, [0.1] * 4, default=2.0, min_keys=5) == 2.0
        assert s.eb_shrinkage_k([0.1] * 5, [0.1] * 5, default=2.0, min_keys=5) == pytest.approx(1.0)
        assert s.eb_shrinkage_k([10.0] * 5, [0.1] * 5, default=2.0, min_keys=5) == 5.0
        assert s.eb_shrinkage_k([0.001] * 5, [1.0] * 5, default=2.0, min_keys=5) == 0.25
        assert s.eb_shrinkage_k([0.1] * 5, [0.0] * 5, default=2.0, min_keys=5) == 5.0

    def test_fit_beta(self):
        linear = [[(1.0, 2.0), (4.0, 8.0)] for _ in range(5)]
        assert s.fit_beta(linear, default=0.9) == pytest.approx(1.0)
        sqrt = [[(1.0, 1.0), (4.0, 2.0)] for _ in range(5)]
        assert s.fit_beta(sqrt, default=0.9) == pytest.approx(0.5)
        assert s.fit_beta(linear[:4], default=0.9) == 0.9  # too few keys
        narrow = [[(1.0, 1.0), (1.5, 1.5)] for _ in range(5)]  # max/min < 2
        assert s.fit_beta(narrow, default=0.9) == 0.9
        steep = [[(1.0, 1.0), (4.0, 64.0)] for _ in range(5)]
        assert s.fit_beta(steep, default=0.9) == s.BETA_MAX


class TestIntervals:
    def test_union(self):
        assert s.interval_union_hours([(T0, T0 + h(2)), (T0 + h(1), T0 + h(3)), (T0 + h(5), T0 + h(6))]) == 4.0

    def test_split_concurrent(self):
        shares = s.split_concurrent([("a", (T0, T0 + h(2))), ("b", (T0 + h(1), T0 + h(3)))])
        assert shares["a"] == pytest.approx(1.5) and shares["b"] == pytest.approx(1.5)
        assert sum(shares.values()) == pytest.approx(3.0)

    def test_back_to_back_do_not_overlap(self):
        shares = s.split_concurrent([("a", (T0, T0 + h(1))), ("b", (T0 + h(1), T0 + h(2)))])
        assert shares == {"a": pytest.approx(1.0), "b": pytest.approx(1.0)}

    def test_break_subtraction_company_local(self):
        tz = ZoneInfo("America/Chicago")
        # 08:00-16:00 Central with lunch 12:00-12:30 local.
        pieces = s.subtract_windows((T0, T0 + h(8)), [{"start_minute": 720, "minutes": 30}], tz)
        assert s.intervals_hours(pieces) == pytest.approx(7.5)
        assert s.subtract_windows((T0, T0 + h(8)), [], tz) == [(T0, T0 + h(8))]


def test_a_batch_needs_overlapping_intervals_not_just_close_clock_ins():
    from app.services.labor_samples import EntryRow, detect_batches

    t0 = datetime(2026, 12, 1, 13, 0)

    def row(entry_id, op_id, start_min, end_min):
        return EntryRow(
            id=entry_id,
            user_id=1,
            operation_id=op_id,
            work_center_id=5,
            entry_type="run",
            clock_in=t0 + timedelta(minutes=start_min),
            clock_out=t0 + timedelta(minutes=end_min) if end_min is not None else None,
            source="kiosk",
            clock_out_source=None,
        )

    # Wrong job 07:00-07:01, then the right one at 07:02: a correction, not a batch.
    assert detect_batches([row(1, 10, 0, 1), row(2, 11, 2, 120)]) == []
    # Two jobs clocked within 5 minutes and both running: a batch.
    assert [[e.id for e in b] for b in detect_batches([row(3, 10, 0, 120), row(4, 11, 2, None)])] == [[3, 4]]


class TestSharedMachineTime:
    """Owner ruling 2026-12-07: jobs held open at once on one machine share its time."""

    def test_alone_is_the_plain_union(self):
        assert s.machine_share_hours({"u": [(T0, T0 + h(2))]}, {}) == pytest.approx(2.0)

    def test_two_jobs_at_once_split_the_overlap(self):
        own = {"u": [(T0, T0 + h(2))]}
        others = {"u": [("nest-b", (T0 + h(1), T0 + h(3)))]}
        assert s.machine_share_hours(own, others) == pytest.approx(1.5)

    def test_a_crew_on_one_job_is_counted_once(self):
        own = {"u1": [(T0, T0 + h(2))], "u2": [(T0, T0 + h(2))]}
        assert s.machine_share_hours(own, {}) == pytest.approx(2.0)

    def test_a_dedicated_person_makes_it_the_only_job(self):
        own = {"u1": [(T0, T0 + h(2))], "u2": [(T0, T0 + h(2))]}
        others = {"u1": [("other", (T0, T0 + h(2)))]}  # u2 holds only this job
        assert s.machine_share_hours(own, others) == pytest.approx(2.0)

    def test_share_reached_at_converts_share_back_to_wall_clock(self):
        segments = s.shared_segments({"u": [(T0, T0 + h(1))]}, {"u": [("b", (T0, T0 + h(1)))]})
        assert segments == [(T0, T0 + h(1), 2)]
        assert s.share_reached_at(segments, 0.25) == T0 + h(0.5)
        # Past the last segment the last share count holds.
        assert s.share_reached_at(segments, 1.0) == T0 + h(2)
        assert s.share_reached_at([], 1.0) is None and s.share_reached_at(segments, 0) is None

    # Review fix (PR #403): a band edge is integrated over the entry's own sharing segments,
    # never the whole entry's average wall/share ratio.
    def test_share_reached_at_codex_example_overlap_ending_partway(self):
        """08:00-12:00 shared evenly with another job only until 10:00 = 3 h attributed. A 2 h
        band edge is reached at 11:00 (1 h by 10:00, 1 h more alone) -- not 10:40, which the
        average ratio (4/3 wall per share hour) gives and where only 1 h 40 min have accrued."""
        own = [("a", (T0, T0 + h(4))), ("b", (T0, T0 + h(2)))]
        segments = s.concurrent_segments(own, "a")
        assert segments == [(T0, T0 + h(2), 2.0), (T0 + h(2), T0 + h(4), 1.0)]
        assert s.share_hours(segments) == pytest.approx(3.0)
        assert s.share_reached_at(segments, 2.0) == T0 + h(3)
        assert s.share_reached_at(segments, 2.0) != T0 + h(2.0 * 4 / 3)

    def test_share_reached_at_overlap_starting_late(self):
        """The overlap from 11:00 does not delay an edge reached at 09:30 on the entry's own time."""
        segments = s.concurrent_segments([("a", (T0, T0 + h(4))), ("b", (T0 + h(3), T0 + h(4)))], "a")
        assert s.share_reached_at(segments, 1.5) == T0 + h(1.5)
        assert s.share_reached_at(segments, 3.25) == T0 + h(3.5)

    def test_share_reached_at_weighted_segments(self):
        """A weighted overlap (k = 4: the job has a quarter of the machine) accrues a quarter."""
        own = {"u": [(T0, T0 + h(3), 1 / 3, 0.5)]}  # 1 sheet over 3 h at 30 min/sheet
        others = {"u": [("fast", (T0, T0 + h(1)), 10.0, 0.05)]}  # 10 sheets in 1 h at 3 min/sheet
        segments = s.shared_segments(own, others)
        assert segments[0][2] == pytest.approx(4.0) and segments[1][2] == pytest.approx(1.0)
        assert s.share_hours(segments) == pytest.approx(2.25)
        reached = s.share_reached_at(segments, 0.5)
        assert reached is not None and abs((reached - (T0 + h(1.25))).total_seconds()) < 1e-3

    def test_share_reached_at_skips_segments_that_accrue_nothing(self):
        """A zero / infinite / non-positive divisor accrues nothing and is never divided by."""
        segments = [
            (T0, T0 + h(1), math.inf),
            (T0 + h(1), T0 + h(2), 0.0),
            (T0 + h(2), T0 + h(3), -1.0),
            (T0 + h(3), T0 + h(4), 1.0),
        ]
        assert s.share_reached_at(segments, 0.5) == T0 + h(3.5)
        assert s.share_reached_at([(T0, T0 + h(1), math.inf)], 0.5) is None

    def test_share_reached_at_without_extrapolation_stops_at_the_last_segment(self):
        segments = [(T0, T0 + h(1), 2.0)]
        assert s.share_reached_at(segments, 0.5, extrapolate=False) == T0 + h(1)
        assert s.share_reached_at(segments, 0.75, extrapolate=False) is None
        assert s.share_reached_at(segments, 0.75) == T0 + h(1.5)

    def test_concurrent_segments_match_split_concurrent(self):
        intervals = [("a", (T0, T0 + h(4))), ("b", (T0 + h(1), T0 + h(3))), ("c", (T0 + h(2), T0 + h(5)))]
        shares = s.split_concurrent(intervals)
        for key in ("a", "b", "c"):
            assert s.share_hours(s.concurrent_segments(intervals, key)) == pytest.approx(shares[key])
        assert s.concurrent_segments([], "a") == []

    # Owner ruling A (2026-12-07): the overlap is shared IN PROPORTION TO THE SHEETS each job
    # booked (its density: sheets per hour of its own clock), evenly when that is unknown.
    def test_a_one_sheet_nest_beside_a_ten_sheet_nest_gets_one_eleventh(self):
        own = {"u": [(T0, T0 + h(1), 1.0)]}  # 1 sheet in 1 h
        others = {"u": [("big", (T0, T0 + h(1)), 10.0)]}  # 10 sheets in 1 h
        assert s.machine_share_hours(own, others) == pytest.approx(1 / 11)
        big = s.machine_share_hours({"u": [(T0, T0 + h(1), 10.0)]}, {"u": [("small", (T0, T0 + h(1)), 1.0)]})
        assert big == pytest.approx(10 / 11)
        # Same per-sheet time for both: the machine hour is one hour of eleven sheets.
        assert big / 10 == pytest.approx((1 / 11) / 1)

    def test_an_unknown_density_falls_back_to_the_even_split(self):
        own = {"u": [(T0, T0 + h(1), 1.0)]}
        assert s.machine_share_hours(own, {"u": [("open", (T0, T0 + h(1)), None)]}) == pytest.approx(0.5)
        assert s.machine_share_hours({"u": [(T0, T0 + h(1))]}, {"u": [("b", (T0, T0 + h(1)), 10.0)]}) == (
            pytest.approx(0.5)
        )
        # A zero / negative / infinite density is unknown too.
        for bad in (0.0, -1.0, float("inf")):
            assert s.machine_share_hours(own, {"u": [("b", (T0, T0 + h(1)), bad)]}) == pytest.approx(0.5)

    def test_weighted_share_only_where_the_jobs_overlap(self):
        own = {"u": [(T0, T0 + h(2), 2.0)]}  # 4 sheets in 2 h
        others = {"u": [("b", (T0 + h(1), T0 + h(3)), 6.0)]}  # 12 sheets in 2 h, overlapping 1 h
        # 1 h alone + 1 h x 2/(2+6).
        assert s.machine_share_hours(own, others) == pytest.approx(1.0 + 0.25)
        segments = s.shared_segments(own, others)
        assert [k for _a, _b, k in segments] == [1.0, pytest.approx(4.0)]

    # Review fix (2026-12-07): sharing by sheets alone forces every overlapped nest onto the SAME
    # per-sheet rate. With each nest's OWN learned rate (hours/sheet) the overlap is shared by
    # EXPECTED MACHINE TIME (density x rate), so nest-to-nest differences survive (ruling A).
    def test_nests_whose_rates_differ_ten_times_keep_their_own_rates(self):
        slow = (T0, T0 + h(1), 1.0, 0.5)  # 1 sheet; this nest runs 30 min/sheet
        fast = (T0, T0 + h(1), 10.0, 0.05)  # 10 sheets; this nest runs 3 min/sheet
        slow_share = s.machine_share_hours({"u": [slow]}, {"u": [("fast", (fast[0], fast[1]), 10.0, 0.05)]})
        fast_share = s.machine_share_hours({"u": [fast]}, {"u": [("slow", (slow[0], slow[1]), 1.0, 0.5)]})
        assert slow_share == pytest.approx(0.5) and fast_share == pytest.approx(0.5)
        assert slow_share / 1 == pytest.approx(0.5) and fast_share / 10 == pytest.approx(0.05)
        # By sheets alone (no rates) both would read ~5.5 min/sheet -- the defect.
        by_sheets = s.machine_share_hours({"u": [slow[:3]]}, {"u": [("fast", (T0, T0 + h(1)), 10.0)]})
        assert by_sheets == pytest.approx(1 / 11)

    def test_one_job_with_history_beside_one_without_splits_evenly(self):
        own = {"u": [(T0, T0 + h(1), 1.0, 0.5)]}
        others = {"u": [("new", (T0, T0 + h(1)), 10.0, None)]}
        assert s.machine_share_hours(own, others) == pytest.approx(0.5)
        assert s.machine_share_hours(
            {"u": [(T0, T0 + h(1), 10.0, None)]}, {"u": [("old", (T0, T0 + h(1)), 1.0, 0.5)]}
        ) == (pytest.approx(0.5))
