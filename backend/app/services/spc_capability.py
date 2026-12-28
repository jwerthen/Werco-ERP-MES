"""AS9100D / AIAG / ISO 7870-8 guarded SPC process capability calculations.

Replaces unguarded single-sigma capability evaluation (which allowed n>=2, equated
Pp/Ppk with Cp/Cpk from overall sigma, and set is_capable=True on unstable,
non-normal, autocorrelated, or tiny-sample datasets) with:

1. Distinct within-subgroup sigma (Cp/Cpk) vs. overall sigma (Pp/Ppk).
2. Minimum sample-size gate (default n>=30) routing small runs to ISO 7870-8
   short-run Q/Z charts rather than claiming classical capability.
3. Two-tier stability gate separating primary hard-blockers (open OOC flags,
   severe Rule 1, Nelson Rule 2, ISO 7870-2 7-point trend, between/within drift
   ratio > 1.35) from supplementary warnings (isolated marginal 3.0-3.5 sigma
   spike, single MR Rule 1 spike, Rule 4 alternation) to prevent ~57% family-wise
   alert fatigue on genuinely stable runs (Wheeler & Stauffer 2017).
4. Lag-1 autocorrelation and normality/bimodality gates.
5. Finite-sample 95% Cpk confidence interval (Zhang-Stenback-Wardrop / Bissell SE)
   and corresponding point vs. worst-case upper PPM estimates.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

# NIST / AIAG d2 constants for within-subgroup sigma estimation (k = 2..10)
D2_TABLE: Dict[int, float] = {
    2: 1.128379,
    3: 1.692569,
    4: 2.058751,
    5: 2.325929,
    6: 2.534413,
    7: 2.704357,
    8: 2.847201,
    9: 2.970026,
    10: 3.077505,
}
D4_MR = 3.2665  # Upper control limit factor for span-2 moving range
DEFAULT_MIN_SAMPLE_SIZE = 30
DEFAULT_TARGET_CPK = 1.33


def cpk_to_one_sided_ppm(cpk: float) -> float:
    """Convert a Cpk value to one-sided nonconforming PPM under normality."""
    z = 3.0 * cpk
    tail = 0.5 * math.erfc(z / math.sqrt(2.0))
    return tail * 1_000_000.0


@dataclass
class CapabilityEvaluation:
    """Structured result of a guarded SPC capability study."""

    sample_count: int
    subgroup_size: int
    mean: float
    sigma_within: float
    sigma_overall: float
    cp: Optional[float]
    cpk: Optional[float]
    pp: Optional[float]
    ppk: Optional[float]
    within_spec_pct: float
    cpk_ci95_lower: Optional[float]
    cpk_ci95_upper: Optional[float]
    ppm_point: Optional[float]
    ppm_worst_ci95: Optional[float]
    is_stable: bool
    is_normal: bool
    is_autocorrelated: bool
    sufficient_sample: bool
    study_valid: bool
    is_capable: bool
    is_capable_conservative_ci: bool
    recommended_chart: str
    blockers: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def summary_notes(self) -> str:
        """Compact, deterministic text stored in SPCProcessCapability.notes."""
        status = "VALID" if self.study_valid else "NOT_VALID_FOR_CAPABILITY"
        parts = [
            f"status={status}",
            f"sigma_within={self.sigma_within:.6f}",
            f"sigma_overall={self.sigma_overall:.6f}",
            f"chart={self.recommended_chart}",
        ]
        if self.cpk_ci95_lower is not None and self.cpk_ci95_upper is not None:
            parts.append(f"cpk_ci95=[{self.cpk_ci95_lower:.4f},{self.cpk_ci95_upper:.4f}]")
        if self.ppm_point is not None and self.ppm_worst_ci95 is not None:
            parts.append(f"ppm={self.ppm_point:.1f}(ci95_upper={self.ppm_worst_ci95:.1f})")
        if self.blockers:
            parts.append("blockers=" + ";".join(self.blockers))
        if self.warnings:
            parts.append("warnings=" + ";".join(self.warnings))
        return " | ".join(parts)


def _sample_std(values: Sequence[float], mean: float) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    return math.sqrt(var) if var > 0.0 else 0.0


def _check_series_stability(
    series: Sequence[float], center: float, sigma_chart: float
) -> Tuple[int, int, bool, int, bool]:
    """Return (r1_gt3, r1_gt35, has_rule2_9same, trend7_hits, has_rule4_14alt)."""
    if sigma_chart <= 0.0 or not series:
        return 0, 0, False, 0, False

    z_vals = [(v - center) / sigma_chart for v in series]
    r1_gt3 = sum(1 for z in z_vals if abs(z) > 3.0)
    r1_gt35 = sum(1 for z in z_vals if abs(z) > 3.5)

    # Nelson Rule 2: 9 consecutive points on same side of center line
    run_pos = 0
    run_neg = 0
    has_rule2 = False
    for z in z_vals:
        if z > 0.0:
            run_pos += 1
            run_neg = 0
        elif z < 0.0:
            run_neg += 1
            run_pos = 0
        else:
            run_pos = 0
            run_neg = 0
        if run_pos >= 9 or run_neg >= 9:
            has_rule2 = True
            break

    # ISO 7870-2 / AIAG Rule 3: 7 consecutive strictly increasing or decreasing points
    trend7_hits = 0
    if len(series) >= 7:
        inc = 0
        dec = 0
        for i in range(1, len(series)):
            diff = series[i] - series[i - 1]
            if diff > 0.0:
                inc += 1
                dec = 0
            elif diff < 0.0:
                dec += 1
                inc = 0
            else:
                inc = 0
                dec = 0
            if inc >= 6 or dec >= 6:
                trend7_hits += 1

    # Nelson Rule 4: 14 consecutive alternating up/down points (supplementary warning)
    has_rule4 = False
    if len(series) >= 14:
        alt = 1
        prev_sign = 0
        for i in range(1, len(series)):
            diff = series[i] - series[i - 1]
            sign = 1 if diff > 0.0 else (-1 if diff < 0.0 else 0)
            if sign != 0 and prev_sign != 0 and sign == -prev_sign:
                alt += 1
            else:
                alt = 1
            prev_sign = sign
            if alt >= 13:
                has_rule4 = True
                break

    return r1_gt3, r1_gt35, has_rule2, trend7_hits, has_rule4


def evaluate_capability_study(
    subgroups: Sequence[Sequence[float]],
    lsl: float,
    usl: float,
    *,
    configured_subgroup_size: int = 1,
    min_n: int = DEFAULT_MIN_SAMPLE_SIZE,
    target_cpk: float = DEFAULT_TARGET_CPK,
    open_ooc_count: int = 0,
) -> CapabilityEvaluation:
    """Evaluate process capability with AS9100D/AIAG statistical guardrails.

    Parameters
    ----------
    subgroups:
        Chronologically ordered subgroups of measurement floats.
    lsl, usl:
        Lower and upper specification limits (``usl > lsl``).
    configured_subgroup_size:
        Characteristic's configured subgroup size (used when deciding I-MR vs Xbar-R).
    min_n:
        Minimum total observations required before a classical capability verdict can
        pass (default 30).
    target_cpk:
        Minimum Cpk threshold for ``is_capable`` (default 1.33).
    open_ooc_count:
        Count of persisted ``is_out_of_control`` measurements in the study window.
    """
    if usl <= lsl:
        raise ValueError("USL must be strictly greater than LSL")

    flat_values: List[float] = [float(v) for sg in subgroups for v in sg]
    n = len(flat_values)
    if n < 2:
        raise ValueError("Need at least 2 measurements for capability study")

    blockers: List[str] = []
    warnings: List[str] = []

    mean_val = sum(flat_values) / n
    sigma_overall = _sample_std(flat_values, mean_val)

    # 1. Within-subgroup sigma (Cp/Cpk) vs. overall sigma (Pp/Ppk)
    multi_subgroups = [list(sg) for sg in subgroups if len(sg) >= 2]
    mr_ooc_count = 0
    if configured_subgroup_size >= 2 and len(multi_subgroups) >= 2:
        eff_k = min(max(int(round(sum(len(sg) for sg in multi_subgroups) / len(multi_subgroups))), 2), 10)
        ranges = [max(sg) - min(sg) for sg in multi_subgroups]
        r_bar = sum(ranges) / len(ranges)
        sigma_within = r_bar / D2_TABLE[eff_k]
        chart_series = [sum(sg) / len(sg) for sg in multi_subgroups]
        sigma_chart = sigma_within / math.sqrt(eff_k) if sigma_within > 0.0 else 0.0
        effective_sg_size = eff_k
    else:
        moving_ranges = [abs(flat_values[i] - flat_values[i - 1]) for i in range(1, n)]
        mr_bar = sum(moving_ranges) / len(moving_ranges)
        sigma_within = mr_bar / D2_TABLE[2]
        if mr_bar > 0.0:
            mr_ucl = D4_MR * mr_bar
            mr_ooc_count = sum(1 for r in moving_ranges if r > mr_ucl)
        chart_series = flat_values
        sigma_chart = sigma_within
        effective_sg_size = 1

    # 2. Sample-size gate
    sufficient_sample = n >= min_n
    if not sufficient_sample:
        blockers.append(f"insufficient_sample_size(n={n}<{min_n})")

    # 3. Two-tier stability gate
    primary_reasons: List[str] = []
    if open_ooc_count > 0:
        primary_reasons.append(f"open_out_of_control_measurements({open_ooc_count})")

    r1_gt3, r1_gt35, has_rule2, trend7_hits, has_rule4 = _check_series_stability(chart_series, mean_val, sigma_chart)
    if r1_gt35 > 0 or r1_gt3 >= 2:
        primary_reasons.append(f"Rule1_severe(gt3.5s={r1_gt35},gt3s={r1_gt3})")
    elif r1_gt3 == 1:
        warnings.append("marginal_Rule1_single_point(investigate_assignable_cause)")

    if has_rule2:
        primary_reasons.append("Rule2_9SameSide")
    if trend7_hits > 0:
        primary_reasons.append(f"ISO_Rule3_7Trend({trend7_hits})")

    if sigma_within > 0.0 and sigma_overall > 0.0:
        sigma_ratio = sigma_overall / sigma_within
        if sigma_ratio > 1.35:
            primary_reasons.append(f"between_within_drift(sigma_overall/within={sigma_ratio:.2f})")

    if mr_ooc_count >= 3:
        primary_reasons.append(f"MR_Rule1_repeated({mr_ooc_count})")
    elif mr_ooc_count > 0:
        warnings.append(f"supplementary_MR_Rule1({mr_ooc_count})")

    if has_rule4:
        warnings.append("supplementary_Rule4_14Alternating")

    is_stable = len(primary_reasons) == 0
    if not is_stable:
        blockers.append("process_not_in_statistical_control(" + ",".join(primary_reasons) + ")")

    # 4. Lag-1 autocorrelation gate (p < 0.01 Bartlett band + practical floor)
    if n >= 6 and sigma_overall > 0.0:
        denom = sum((v - mean_val) ** 2 for v in flat_values)
        num = sum((flat_values[i - 1] - mean_val) * (flat_values[i] - mean_val) for i in range(1, n))
        lag1 = num / denom if denom > 0.0 else 0.0
        is_autocorrelated = abs(lag1) > max(2.576 / math.sqrt(n), 0.35)
    else:
        lag1 = 0.0
        is_autocorrelated = False
    if is_autocorrelated:
        blockers.append(f"autocorrelated_series(r1={lag1:.2f})")

    # 5. Normality & bimodality gate (Jarque-Bera p < 0.01 + Sarle bimodality coefficient)
    if n >= 8 and sigma_overall > 0.0:
        centered = [(v - mean_val) / sigma_overall for v in flat_values]
        skew = sum(z**3 for z in centered) / n
        kurt = sum(z**4 for z in centered) / n
        jb_stat = (n / 6.0) * (skew**2 + 0.25 * ((kurt - 3.0) ** 2))
        bc = (skew**2 + 1.0) / kurt if kurt > 0.0 else 0.0
        is_normal = (jb_stat <= 9.210) and (bc <= 0.58)
    else:
        jb_stat = 0.0
        bc = 0.0
        is_normal = True
    if not is_normal:
        blockers.append(f"non_normal_distribution(JB={jb_stat:.2f},BC={bc:.2f})")

    # 6. Capability (within-sigma) vs. performance (overall-sigma) + 95% CI & PPM
    eff_within = sigma_within if sigma_within > 0.0 else 0.0001
    eff_overall = sigma_overall if sigma_overall > 0.0 else 0.0001

    cp = (usl - lsl) / (6.0 * eff_within)
    cpk = min((usl - mean_val) / (3.0 * eff_within), (mean_val - lsl) / (3.0 * eff_within))
    pp = (usl - lsl) / (6.0 * eff_overall)
    ppk = min((usl - mean_val) / (3.0 * eff_overall), (mean_val - lsl) / (3.0 * eff_overall))

    cpk_ci95_lower: Optional[float] = None
    cpk_ci95_upper: Optional[float] = None
    ppm_point: Optional[float] = None
    ppm_worst_ci95: Optional[float] = None
    if n >= 3:
        se_cpk = math.sqrt(1.0 / (9.0 * n) + (cpk**2) / (2.0 * (n - 1)))
        lcl = cpk - 1.96 * se_cpk
        ucl = cpk + 1.96 * se_cpk
        cpk_ci95_lower = round(lcl, 4)
        cpk_ci95_upper = round(ucl, 4)
        ppm_point = round(cpk_to_one_sided_ppm(cpk), 2)
        ppm_worst_ci95 = round(cpk_to_one_sided_ppm(lcl), 2)
        if lcl < target_cpk <= cpk:
            warnings.append(
                f"finite_sample_uncertainty(Cpk={cpk:.2f},CI95_LCL={lcl:.2f}<{target_cpk},PPM_upper={ppm_worst_ci95:.0f})"
            )

    within_spec = sum(1 for v in flat_values if lsl <= v <= usl)
    within_spec_pct = round((within_spec / n) * 100.0, 2)

    if not sufficient_sample:
        recommended_chart = "ISO_7870_8_ShortRun_Q_or_Z_Chart"
    elif is_autocorrelated:
        recommended_chart = "EWMA_or_AR1_Residual_Chart"
    elif not is_normal:
        recommended_chart = "NonParametric_Percentile_or_Transform_Chart"
    elif effective_sg_size == 1:
        recommended_chart = "I_MR_Chart"
    else:
        recommended_chart = "Xbar_R_Chart"

    study_valid = len(blockers) == 0
    is_capable = bool(study_valid and cpk >= target_cpk)
    is_capable_conservative_ci = bool(study_valid and cpk_ci95_lower is not None and cpk_ci95_lower >= target_cpk)

    return CapabilityEvaluation(
        sample_count=n,
        subgroup_size=effective_sg_size,
        mean=round(mean_val, 6),
        sigma_within=round(eff_within, 6),
        sigma_overall=round(eff_overall, 6),
        cp=round(cp, 4),
        cpk=round(cpk, 4),
        pp=round(pp, 4),
        ppk=round(ppk, 4),
        within_spec_pct=within_spec_pct,
        cpk_ci95_lower=cpk_ci95_lower,
        cpk_ci95_upper=cpk_ci95_upper,
        ppm_point=ppm_point,
        ppm_worst_ci95=ppm_worst_ci95,
        is_stable=is_stable,
        is_normal=is_normal,
        is_autocorrelated=is_autocorrelated,
        sufficient_sample=sufficient_sample,
        study_valid=study_valid,
        is_capable=is_capable,
        is_capable_conservative_ci=is_capable_conservative_ci,
        recommended_chart=recommended_chart,
        blockers=blockers,
        warnings=warnings,
    )


def short_run_q_scores(values: Sequence[float]) -> List[Dict[str, object]]:
    """Quesenberry (1991) self-starting Q-chart scores for short runs (n >= 3)."""
    x = [float(v) for v in values]
    out: List[Dict[str, object]] = []
    for idx in range(2, len(x)):
        prev = x[:idx]
        k = len(prev)
        m = sum(prev) / k
        s = _sample_std(prev, m)
        w = 0.0 if s == 0.0 else math.sqrt(k / (k + 1.0)) * (x[idx] - m) / s
        df = k - 1
        q_score = math.copysign(
            math.sqrt(max(0.0, df * math.log(1.0 + (w * w) / df))) * (1.0 - 1.0 / (4.0 * df)),
            w,
        )
        out.append(
            {
                "obs_index": idx + 1,
                "value": round(x[idx], 6),
                "q_score": round(q_score, 4),
                "is_out_of_control": abs(q_score) > 3.0,
            }
        )
    return out
