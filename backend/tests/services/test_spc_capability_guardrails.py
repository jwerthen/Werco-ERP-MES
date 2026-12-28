"""Unit and API tests for Wave 1 AS9100D/AIAG SPC capability-study guardrails."""

import numpy as np
import pytest

from app.models.audit_log import AuditLog
from app.models.spc import SPCMeasurement
from app.services.spc_capability import evaluate_capability_study, short_run_q_scores
from tests.api.test_spc_tenant_isolation import (
    COMPANY_B,
    headers_for,
    make_characteristic,
    make_user,
)


@pytest.mark.unit
def test_tiny_sample_blocked_and_routed_to_short_run_chart():
    res = evaluate_capability_study([[10.001], [9.999], [10.000], [10.002], [9.998]], lsl=9.90, usl=10.10)
    assert res.sufficient_sample is False
    assert res.study_valid is False
    assert res.is_capable is False
    assert res.recommended_chart == "ISO_7870_8_ShortRun_Q_or_Z_Chart"
    assert any(b.startswith("insufficient_sample_size") for b in res.blockers)


@pytest.mark.unit
def test_step_shift_separates_cp_from_pp_and_blocks_capability():
    rng = np.random.default_rng(7)
    vals = np.concatenate([rng.normal(9.985, 0.008, 30), rng.normal(10.015, 0.008, 30)])
    subgroups = [[float(v)] for v in vals]
    res = evaluate_capability_study(subgroups, lsl=9.90, usl=10.10)
    assert res.cp is not None and res.pp is not None
    assert res.cp > res.pp + 1.0
    assert res.is_stable is False
    assert res.study_valid is False
    assert res.is_capable is False


@pytest.mark.unit
def test_bimodal_and_autocorrelated_processes_never_marked_capable():
    rng = np.random.default_rng(19)
    bimodal = np.concatenate([rng.normal(9.978, 0.005, 40), rng.normal(10.022, 0.005, 40)])
    rng.shuffle(bimodal)
    res_bi = evaluate_capability_study([[float(v)] for v in bimodal], lsl=9.90, usl=10.10)
    assert res_bi.is_normal is False
    assert res_bi.is_capable is False

    eps = rng.normal(0.0, 0.010, size=60)
    ar1 = np.zeros(60)
    ar1[0] = eps[0]
    for i in range(1, 60):
        ar1[i] = 0.80 * ar1[i - 1] + eps[i]
    res_ar = evaluate_capability_study([[float(10.0 + v)] for v in ar1], lsl=9.90, usl=10.10)
    assert res_ar.is_autocorrelated is True
    assert res_ar.is_capable is False


@pytest.mark.unit
def test_stable_capable_xbar_r_process_passes_all_gates_with_ci95():
    rng = np.random.default_rng(101)
    subgroups = [[float(v) for v in rng.normal(10.0, 0.016, size=3)] for _ in range(20)]  # n=60
    res = evaluate_capability_study(subgroups, lsl=9.90, usl=10.10, configured_subgroup_size=3)
    assert res.study_valid is True
    assert res.is_stable is True
    assert res.is_normal is True
    assert res.is_autocorrelated is False
    assert res.is_capable is True
    assert res.cpk_ci95_lower is not None and res.cpk_ci95_lower > 1.33
    assert res.recommended_chart == "Xbar_R_Chart"


@pytest.mark.unit
def test_open_ooc_flag_blocks_capability_even_when_points_fit_limits():
    rng = np.random.default_rng(2026)
    subgroups = [[float(v)] for v in rng.normal(10.0, 0.016, size=60)]
    res = evaluate_capability_study(subgroups, lsl=9.90, usl=10.10, open_ooc_count=1)
    assert res.is_stable is False
    assert res.is_capable is False
    assert any("open_out_of_control_measurements(1)" in b for b in res.blockers)


@pytest.mark.unit
def test_short_run_q_scores_detect_shift_on_small_batch():
    batch = [10.001, 9.998, 10.002, 9.999, 10.000, 10.001, 9.997, 10.025, 10.026]
    scores = short_run_q_scores(batch)
    first_alarm = next((row["obs_index"] for row in scores if row["is_out_of_control"]), None)
    assert first_alarm == 8


@pytest.mark.api
@pytest.mark.requires_db
def test_capability_endpoint_returns_guardrails_and_audits(client, db_session):
    user = make_user(db_session, company_id=COMPANY_B)
    char = make_characteristic(
        db_session,
        company_id=COMPANY_B,
        specification_lsl=9.90,
        specification_usl=10.10,
        subgroup_size=1,
    )
    # Seed a 40-point step-shift dataset that looks capable under legacy overall sigma
    rng = np.random.default_rng(7)
    vals = np.concatenate([rng.normal(9.985, 0.008, 20), rng.normal(10.015, 0.008, 20)])
    for idx, val in enumerate(vals, start=1):
        db_session.add(
            SPCMeasurement(
                company_id=COMPANY_B,
                characteristic_id=char.id,
                subgroup_number=idx,
                sample_number=1,
                measurement_value=float(val),
                is_out_of_control=False,
            )
        )
    db_session.commit()

    resp = client.post(f"/api/v1/spc/capability-study/{char.id}", headers=headers_for(user))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["sample_count"] == 40
    assert body["study_valid"] is False
    assert body["is_capable"] is False
    assert body["cp"] > body["pp"] + 1.0
    assert body["sigma_within"] < body["sigma_overall"]
    assert body["cpk_ci95_lower"] is not None
    assert "NOT_VALID_FOR_CAPABILITY" in (body["notes"] or "")
    assert (
        db_session.query(AuditLog)
        .filter(AuditLog.company_id == COMPANY_B, AuditLog.resource_type == "spc_process_capability")
        .count()
        == 1
    )
