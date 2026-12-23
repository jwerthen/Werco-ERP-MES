"""Per-company feature flags: defaults, overrides, RBAC, tenant isolation."""

from app.models.company import Company
from app.models.company_feature_flag import CompanyFeatureFlag
from app.services.labor_cost_service import is_approved_labor_required, is_labor_cost_rollup_enabled


def test_defaults_stay_off_without_an_override(db_session):
    assert is_labor_cost_rollup_enabled(1) is False
    assert is_approved_labor_required(1) is False
    assert is_labor_cost_rollup_enabled() is False


def test_admin_can_enable_a_flag_for_one_company(client, admin_headers, db_session):
    listed = client.get("/api/v1/companies/me/feature-flags", headers=admin_headers)
    assert listed.status_code == 200
    keys = {row["key"] for row in listed.json()["flags"]}
    assert keys == {"labor_cost_rollup_enabled", "require_approved_labor_for_cost"}
    assert all(row["enabled"] is False and row["overridden"] is False for row in listed.json()["flags"])

    updated = client.put(
        "/api/v1/companies/me/feature-flags/labor_cost_rollup_enabled",
        headers=admin_headers,
        json={"enabled": True},
    )
    assert updated.status_code == 200
    flags = {row["key"]: row for row in updated.json()["flags"]}
    assert flags["labor_cost_rollup_enabled"]["enabled"] is True
    assert flags["labor_cost_rollup_enabled"]["overridden"] is True
    assert flags["require_approved_labor_for_cost"]["enabled"] is False
    assert is_labor_cost_rollup_enabled(1) is True
    assert is_approved_labor_required(1) is False


def test_manager_cannot_toggle_flags(client, auth_headers):
    response = client.put(
        "/api/v1/companies/me/feature-flags/labor_cost_rollup_enabled",
        headers=auth_headers,
        json={"enabled": True},
    )
    assert response.status_code == 403


def test_unknown_flag_is_404(client, admin_headers):
    response = client.put(
        "/api/v1/companies/me/feature-flags/not_a_real_flag",
        headers=admin_headers,
        json={"enabled": True},
    )
    assert response.status_code == 404


def test_override_does_not_leak_across_companies(db_session):
    other = Company(name="Other Flags", slug="other-flags", is_active=True)
    db_session.add(other)
    db_session.commit()
    db_session.add(CompanyFeatureFlag(company_id=other.id, flag_key="labor_cost_rollup_enabled", enabled=True))
    db_session.commit()

    assert is_labor_cost_rollup_enabled(other.id) is True
    assert is_labor_cost_rollup_enabled(1) is False
