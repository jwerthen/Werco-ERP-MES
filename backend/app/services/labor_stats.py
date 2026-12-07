"""Pure statistics for Labor AI's learner (no database, no I/O, no clock).

Everything works on plain floats and naive-UTC datetimes so it can be unit-tested by hand.
The learner models ``ln(hours per unit)`` per key: a robust centre, a robust spread, an
empirical-Bayes shrinkage toward the key's parent, and a posterior-predictive band. See
``docs/LABOR_AI.md`` -> "The statistics in plain words" and spec section 2.6.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Dict, Hashable, Iterable, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

# range / d_n is an unbiased sigma estimate for a normal sample of size n (control-chart d2).
D_N = {2: 1.128, 3: 1.693, 4: 2.059}
MAD_TO_SIGMA = 1.4826
TRIM_MIN_N = 5
TRIM_SPREADS = 3.0
INCONSISTENT_RATIO = 2.0
Z_BAND = 1.645
K_MIN = 0.25
K_MAX = 5.0
# A pooled spread of exactly 0 (every key's runs identical) would collapse every band to a
# point and read as certainty; the floor keeps a 5% predictive spread at minimum.
SIGMA0_FLOOR = 0.05
# A fitted size exponent outside this range is noise, not physics (setup-dominated work is
# near 0.5, pure per-unit work near 1.0).
BETA_MIN = 0.3
BETA_MAX = 1.2
BETA_MIN_RATIO = 2.0

Interval = Tuple[datetime, datetime]


def median(xs: Sequence[float]) -> float:
    if not xs:
        raise ValueError("median of an empty sequence")
    ordered = sorted(xs)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def quantile(xs: Sequence[float], q: float) -> float:
    """Linear-interpolation quantile (the "type 7" rule): ``q=0.5`` is the median."""
    if not xs:
        raise ValueError("quantile of an empty sequence")
    if not 0.0 <= q <= 1.0:
        raise ValueError("q must be within [0, 1]")
    ordered = sorted(xs)
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * q
    lo = math.floor(position)
    hi = math.ceil(position)
    if lo == hi:
        return float(ordered[lo])
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (position - lo)


def robust_log_spread(xs: Sequence[float]) -> float:
    """Robust sigma of ``xs``: 0 at n<=1, range/d_n for n=2..4, 1.4826 x MAD for n>=5."""
    n = len(xs)
    if n <= 1:
        return 0.0
    if n in D_N:
        return (max(xs) - min(xs)) / D_N[n]
    centre = median(xs)
    return MAD_TO_SIGMA * median([abs(x - centre) for x in xs])


def trim_log_outliers(xs: Sequence[float]) -> List[int]:
    """Indices of ``xs`` kept after dropping ``|x - median| > 3 x spread`` (only at n >= 5 and spread > 0)."""
    indices = list(range(len(xs)))
    if len(xs) < TRIM_MIN_N:
        return indices
    spread = robust_log_spread(xs)
    if spread <= 0:
        return indices
    centre = median(xs)
    return [i for i in indices if abs(xs[i] - centre) <= TRIM_SPREADS * spread]


def small_n_center(xs: Sequence[float]) -> Tuple[float, bool]:
    """Centre of log rates and whether a small sample is ``inconsistent``.

    n >= 4 (or 1): the median. n = 2-3: the median when max/min (as rates) <= 2; otherwise the
    minimum (n=2) or the mean of the two smaller (n=3), flagged inconsistent -- forgotten
    clocks, lunch and interruptions only ever ADD time, so the low values are the cleaner ones.
    """
    if not xs:
        raise ValueError("centre of an empty sequence")
    n = len(xs)
    if n == 1 or n >= 4:
        return median(xs), False
    if math.exp(max(xs) - min(xs)) <= INCONSISTENT_RATIO:
        return median(xs), False
    ordered = sorted(xs)
    if n == 2:
        return ordered[0], True
    return (ordered[0] + ordered[1]) / 2.0, True


def posterior(
    m: float,
    s: float,
    n: int,
    parent_mu: Optional[float],
    k: float,
    sigma0: float,
    nu0: float,
) -> Tuple[float, float]:
    """``(mu, sigma_pred)``: the shrunk ln-rate centre and the posterior-predictive sigma.

    ``sigma^2 = (nu0 sigma0^2 + (n-1) s^2) / (nu0 + n - 1)``; with a parent
    ``mu = (n m + K mu_p) / (n + K)`` and ``sigma_pred = sigma sqrt(1 + 1/(n+K))``, without
    one ``mu = m`` and ``sigma_pred = sigma sqrt(1 + 1/n)``.
    """
    if n < 1:
        raise ValueError("posterior needs at least one sample")
    variance = (nu0 * sigma0 * sigma0 + (n - 1) * s * s) / (nu0 + n - 1)
    sigma = math.sqrt(max(variance, 0.0))
    if parent_mu is None:
        return m, sigma * math.sqrt(1.0 + 1.0 / n)
    mu = (n * m + k * parent_mu) / (n + k)
    return mu, sigma * math.sqrt(1.0 + 1.0 / (n + k))


def band(mu: float, sigma_pred: float, z: float = Z_BAND) -> Tuple[float, float]:
    """``(exp(mu - z sigma), exp(mu + z sigma))`` per unit."""
    return math.exp(mu - z * sigma_pred), math.exp(mu + z * sigma_pred)


def _phi(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def display_confidence(sigma_pred: Optional[float]) -> float:
    """``2 Phi(ln 1.5 / sigma_pred) - 1``: the chance a new job lands within x1.5 of the centre.

    Display and explanation only -- no gate reads it.
    """
    if sigma_pred is None:
        return 0.0
    if sigma_pred <= 0:
        return 1.0
    return max(0.0, min(1.0, 2.0 * _phi(math.log(1.5) / sigma_pred) - 1.0))


def eb_sigma0(spreads: Sequence[float], *, default: float, min_keys: int) -> float:
    """Pooled median within-key spread over keys with n >= 2; ``default`` until ``min_keys`` exist."""
    if len(spreads) < min_keys:
        return default
    return max(SIGMA0_FLOOR, median(spreads))


def eb_shrinkage_k(
    within_variances: Sequence[float],
    center_sq_deviations: Sequence[float],
    *,
    default: float,
    min_keys: int,
) -> float:
    """Empirical-Bayes K = median within-key variance / variance of key centres around their parents.

    ``default`` until ``min_keys`` keys of the kind have n >= 2 (and a parent). Clamped to
    [0.25, 5]; identical centres (no between-key variance) shrink fully (5).
    """
    if len(within_variances) < min_keys or len(center_sq_deviations) < min_keys:
        return default
    between = sum(center_sq_deviations) / len(center_sq_deviations)
    if between <= 0:
        return K_MAX
    return max(K_MIN, min(K_MAX, median(within_variances) / between))


def fit_beta(
    keys: Iterable[Sequence[Tuple[float, float]]],
    *,
    default: float,
    min_keys: int = 5,
) -> float:
    """Pooled within-key log-log slope of hours on units.

    A key counts when it has >= 2 distinct unit counts with max/min >= 2. ``default`` until
    ``min_keys`` such keys exist. Clamped to [0.3, 1.2].
    """
    numerator = 0.0
    denominator = 0.0
    qualifying = 0
    for samples in keys:
        points = [(u, h) for u, h in samples if u > 0 and h > 0]
        units = {u for u, _ in points}
        if len(units) < 2 or max(units) / min(units) < BETA_MIN_RATIO:
            continue
        qualifying += 1
        lus = [math.log(u) for u, _ in points]
        lhs = [math.log(h) for _, h in points]
        mean_u = sum(lus) / len(lus)
        mean_h = sum(lhs) / len(lhs)
        numerator += sum((lu - mean_u) * (lh - mean_h) for lu, lh in zip(lus, lhs))
        denominator += sum((lu - mean_u) ** 2 for lu in lus)
    if qualifying < min_keys or denominator <= 0:
        return default
    return max(BETA_MIN, min(BETA_MAX, numerator / denominator))


def interval_union_hours(intervals: Iterable[Interval]) -> float:
    """Hours covered by the union of ``[start, end)`` intervals (overlaps counted once)."""
    ordered = sorted((s, e) for s, e in intervals if e > s)
    total = timedelta(0)
    current_start: Optional[datetime] = None
    current_end: Optional[datetime] = None
    for start, end in ordered:
        if current_end is None or start > current_end:
            if current_end is not None and current_start is not None:
                total += current_end - current_start
            current_start, current_end = start, end
        elif end > current_end:
            current_end = end
    if current_end is not None and current_start is not None:
        total += current_end - current_start
    return total.total_seconds() / 3600.0


def split_concurrent(intervals: Iterable[Tuple[Hashable, Interval]]) -> Dict[Hashable, float]:
    """One person's hours per key, splitting concurrent time evenly.

    ``intervals`` is ``(key, (start, end))`` for every labor interval of ONE person (a key
    may appear several times). The timeline is cut at every start and end; a segment where
    the person holds ``k`` open keys gives each ``segment / k``. The shares sum to the union.
    """
    events: List[Tuple[datetime, int, Hashable]] = []
    keys: List[Hashable] = []
    for key, (start, end) in intervals:
        if key not in keys:
            keys.append(key)
        if end > start:
            events.append((start, 1, key))
            events.append((end, -1, key))
    hours: Dict[Hashable, float] = {key: 0.0 for key in keys}
    if not events:
        return hours
    # Ends before starts at the same instant: back-to-back intervals do not overlap.
    events.sort(key=lambda ev: (ev[0], ev[1]))
    active: Dict[Hashable, int] = {}
    previous: Optional[datetime] = None
    for instant, delta, key in events:
        if previous is not None and instant > previous and active:
            share = (instant - previous).total_seconds() / 3600.0 / len(active)
            for open_key in active:
                hours[open_key] += share
        count = active.get(key, 0) + delta
        if count > 0:
            active[key] = count
        else:
            active.pop(key, None)
        previous = instant
    return hours


def concurrent_segments(
    intervals: Iterable[Tuple[Hashable, Interval]], key: Hashable
) -> List[Tuple[datetime, datetime, float]]:
    """The segments of ``key``'s time with their share count -- :func:`split_concurrent` per segment.

    Same timeline cut and the same even split as :func:`split_concurrent`: a segment where the
    person holds ``k`` open keys, ``key`` among them, is ``(start, end, k)``, so
    ``share_hours(concurrent_segments(intervals, key))`` equals ``split_concurrent(intervals)[key]``
    (to float rounding).
    """
    events: List[Tuple[datetime, int, Hashable]] = []
    for item_key, (start, end) in intervals:
        if end > start:
            events.append((start, 1, item_key))
            events.append((end, -1, item_key))
    segments: List[Tuple[datetime, datetime, float]] = []
    if not events:
        return segments
    events.sort(key=lambda ev: (ev[0], ev[1]))
    active: Dict[Hashable, int] = {}
    previous: Optional[datetime] = None
    for instant, delta, item_key in events:
        if previous is not None and instant > previous and key in active:
            segments.append((previous, instant, float(len(active))))
        count = active.get(item_key, 0) + delta
        if count > 0:
            active[item_key] = count
        else:
            active.pop(item_key, None)
        previous = instant
    return segments


def _wall_to_naive_utc(day_start_local: datetime, minute: int, tz: ZoneInfo) -> datetime:
    local = (day_start_local + timedelta(minutes=minute)).replace(tzinfo=tz)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def subtract_windows(interval: Interval, windows: Iterable, tz: ZoneInfo) -> List[Interval]:
    """``interval`` (naive UTC) minus company-local daily windows (``{start_minute, minutes}``).

    Used ONLY by the learner and the assessment (lunch and breaks a company entered); never by
    an hour rollup, payroll or cost.
    """
    start, end = interval
    if end <= start:
        return []
    spec = []
    for window in windows or ():
        if isinstance(window, dict):
            spec.append((int(window["start_minute"]), int(window["minutes"])))
        else:
            spec.append((int(window[0]), int(window[1])))
    if not spec:
        return [(start, end)]
    local_start = start.replace(tzinfo=timezone.utc).astimezone(tz)
    local_end = end.replace(tzinfo=timezone.utc).astimezone(tz)
    cuts: List[Interval] = []
    day = (local_start - timedelta(days=1)).date()
    last_day = (local_end + timedelta(days=1)).date()
    while day <= last_day:
        midnight = datetime(day.year, day.month, day.day)
        for start_minute, minutes in spec:
            w_start = _wall_to_naive_utc(midnight, start_minute, tz)
            w_end = _wall_to_naive_utc(midnight, start_minute + minutes, tz)
            if w_end > start and w_start < end:
                cuts.append((max(w_start, start), min(w_end, end)))
        day += timedelta(days=1)
    pieces: List[Interval] = []
    cursor = start
    for c_start, c_end in sorted(cuts):
        if c_start > cursor:
            pieces.append((cursor, c_start))
        if c_end > cursor:
            cursor = c_end
    if cursor < end:
        pieces.append((cursor, end))
    return pieces


def intervals_hours(pieces: Iterable[Interval]) -> float:
    """Plain sum of interval lengths (no union)."""
    return sum((e - s).total_seconds() for s, e in pieces if e > s) / 3600.0


def _own_item(item: Sequence) -> Tuple[datetime, datetime, Optional[float], Optional[float]]:
    """``(start, end[, density[, rate]])`` -> ``(start, end, density or None, rate or None)``."""
    return item[0], item[1], (item[2] if len(item) > 2 else None), (item[3] if len(item) > 3 else None)


def _other_item(item: Sequence) -> Tuple[Hashable, datetime, datetime, Optional[float], Optional[float]]:
    """``(job, (start, end)[, density[, rate]])`` -> flat, density / rate or None."""
    return (
        item[0],
        item[1][0],
        item[1][1],
        (item[2] if len(item) > 2 else None),
        (item[3] if len(item) > 3 else None),
    )


def known_density(density: Optional[float]) -> bool:
    """A sheet density (or a per-sheet rate) the share may weight by: positive and finite."""
    return density is not None and math.isfinite(density) and density > 0


def _segment_divisor(
    own: Tuple[Optional[float], Optional[float]], others: Sequence[Tuple[Optional[float], Optional[float]]]
) -> float:
    """``k`` of one segment for one person: ``(own + others) / own`` by expected machine time,
    else by sheets, else the even split (see :func:`shared_segments`)."""
    if not others:
        return 1.0
    jobs = [own, *others]
    if not all(known_density(d) for d, _r in jobs):
        return 1.0 + len(others)
    rates = [known_density(r) for _d, r in jobs]
    if all(rates):
        weights = [float(d or 0) * float(r or 0) for d, r in jobs]
    elif not any(rates):
        weights = [float(d or 0) for d, _r in jobs]
    else:  # one job has a learned rate and another has none: the two weights are not comparable
        return 1.0 + len(others)
    return sum(weights) / weights[0]


def shared_segments(
    own: Mapping[Hashable, Sequence[Sequence]],
    others: Mapping[Hashable, Sequence[Sequence]],
) -> List[Tuple[datetime, datetime, float]]:
    """ONE job's time at one machine, cut into segments with the divisor ``k`` of each.

    ``own`` is ``person -> intervals`` of the job (or of one batch); ``others[person]`` is
    ``(job key, interval)`` for every OTHER job that person held open at the same machine. A
    segment the job covers counts once however many of its people cover it (a crew on one nest
    does not double it); the job's share of a segment is ``segment / k``.

    Owner rulings 2026-12-07: several laser nests open at once on one laser is routine, so a
    machine's time is SHARED among the jobs held open on it, never credited in full to each,
    and shared IN PROPORTION TO THE MACHINE TIME EACH JOB NEEDED. An interval may carry a third
    value, its entry's ``density`` (units booked on that entry per hour of that entry), and a
    fourth, ``rate``, the job's OWN learned hours per unit (its nest's history). Per segment:

    * every job open then has a known density AND a known rate -> weighted by expected machine
      time, ``density x rate`` -- a 2-sheet nest that runs 30 min/sheet beside a 20-sheet nest
      that runs 1.5 min/sheet gets 2/3 of the overlap, so neither nest's own rate is dragged
      toward the other's (ruling A);
    * every job has a known density and NONE has a rate (no history anywhere) -> weighted by
      sheets booked, ``k = (own + others) / own``;
    * anything else (a density unknown, or one job with history beside one without, whose
      weights are not comparable) -> the EVEN split, ``k = 1 + other jobs open``.

    With several people covering a segment the smallest ``k`` wins: a person dedicated to the
    job makes it the machine's only job.
    """
    own_items = {person: [_own_item(iv) for iv in ivs] for person, ivs in own.items()}
    spans = [(s, e) for ivs in own_items.values() for s, e, _d, _r in ivs if e > s]
    if not spans:
        return []
    lo = min(s for s, _ in spans)
    hi = max(e for _, e in spans)
    points = {lo, hi}
    for s, e in spans:
        points.update((s, e))
    other_items = {person: [_other_item(item) for item in items] for person, items in others.items()}
    for person_others in other_items.values():
        for _job, s, e, _d, _r in person_others:
            if e > lo and s < hi:
                points.update((max(s, lo), min(e, hi)))
    ordered = sorted(points)
    segments: List[Tuple[datetime, datetime, float]] = []
    for a, b in zip(ordered, ordered[1:]):
        divisors: List[float] = []
        for person, ivs in own_items.items():
            covering = [(d, r) for s, e, d, r in ivs if s <= a and e >= b]
            if not covering:
                continue
            open_jobs: Dict[Hashable, Tuple[Optional[float], Optional[float]]] = {}
            for job, s, e, d, r in other_items.get(person, ()):
                if s <= a and e >= b:
                    prior = open_jobs.get(job)
                    rate = r if known_density(r) else (prior[1] if prior is not None else None)
                    if prior is None or (
                        known_density(d) and (not known_density(prior[0]) or float(d or 0) > float(prior[0] or 0))
                    ):
                        open_jobs[job] = (d, rate)
                    else:
                        open_jobs[job] = (prior[0], rate)
            known = [(float(d), r) for d, r in covering if d is not None and known_density(d)]
            own_density: Optional[float] = max(d for d, _r in known) if known else None
            own_rate = next((r for _d, r in covering if known_density(r)), None)
            divisors.append(_segment_divisor((own_density, own_rate), list(open_jobs.values())))
        if divisors:
            segments.append((a, b, min(divisors)))
    return segments


def share_hours(segments: Iterable[Tuple[datetime, datetime, float]]) -> float:
    """Hours of a job's share over :func:`shared_segments` (each segment divided by its ``k``)."""
    return sum((b - a).total_seconds() / k for a, b, k in segments) / 3600.0


def machine_share_hours(
    own: Mapping[Hashable, Sequence[Sequence]],
    others: Mapping[Hashable, Sequence[Sequence]],
) -> float:
    """A job's machine hours with concurrent jobs at the machine sharing the time (:func:`shared_segments`)."""
    return share_hours(shared_segments(own, others))


def _segment_fraction(k: float) -> float:
    """The job's fraction of one segment, ``1 / k``; 0 for a non-finite or non-positive ``k``."""
    try:
        value = float(k)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(value) or value <= 0:
        return 0.0
    return 1.0 / value


def share_reached_at(
    segments: Sequence[Tuple[datetime, datetime, float]],
    hours: float,
    *,
    extrapolate: bool = True,
) -> Optional[datetime]:
    """The wall-clock instant a job's share reaches ``hours``, integrating segment by segment.

    ``segments`` are ``(start, end, k)`` in time order -- as :func:`shared_segments` (weighted
    or even) or :func:`concurrent_segments` return them -- and the job accrues ``1 / k`` of each
    segment's wall time, so the answer is on exactly the basis the share hours were computed on
    (never an average wall/share ratio over the whole entry). Gaps between segments (a break
    window, a truncated hand-off) accrue nothing; a segment whose ``k`` is not a positive finite
    number accrues nothing and is never divided by.

    Past the last segment the last share count holds (the jobs open then are assumed to stay
    open) when ``extrapolate``; otherwise None. None with no segments, a non-positive or
    non-finite ``hours``, or when the last segment accrues nothing.
    """
    if not segments or not math.isfinite(hours) or hours <= 0:
        return None
    remaining = hours * 3600.0
    for a, b, k in segments:
        fraction = _segment_fraction(k)
        if fraction <= 0 or b <= a:
            continue
        accrued = (b - a).total_seconds() * fraction
        if accrued >= remaining:
            return a + timedelta(seconds=remaining / fraction)
        remaining -= accrued
    if not extrapolate:
        return None
    _, end, k = segments[-1]
    fraction = _segment_fraction(k)
    if fraction <= 0:
        return None
    return end + timedelta(seconds=remaining / fraction)
