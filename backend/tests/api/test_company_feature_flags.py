"""Per-company feature flags: defaults, overrides, RBAC, tenant isolation."""

from app.models.company import Company
from app.models.company_feature_flag import CompanyFeatureFlag
from app.services.feature_flag_service import (
    FLAG_LABOR_COST_ROLLUP,
    clear_feature_flag_cache_for_tests,
    resolved_flags,
    set_flag,
)
from app.services.labor_cost_service import is_approved_labor_required, is_labor_cost_rollup_enabled


class FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def setex(self, key, _ttl, value):
        self.store[key] = value

    def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)

    def incr(self, key):
        nxt = int(self.store.get(key) or 0) + 1
        self.store[key] = str(nxt)
        return nxt

    def ping(self):
        return True

    def close(self):
        pass


def test_defaults_stay_off_without_an_override(db_session):
    assert is_labor_cost_rollup_enabled(1, db=db_session) is False
    assert is_approved_labor_required(1, db=db_session) is False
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
    assert is_labor_cost_rollup_enabled(1, db=db_session) is True
    assert is_approved_labor_required(1, db=db_session) is False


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

    assert is_labor_cost_rollup_enabled(other.id, db=db_session) is True
    assert is_labor_cost_rollup_enabled(1, db=db_session) is False


def test_healthy_redis_miss_does_not_serve_process_memory(db_session, monkeypatch):
    import time

    from app.services import feature_flag_service

    feature_flag_service._memory[1] = (
        time.monotonic() + 30,
        {FLAG_LABOR_COST_ROLLUP: True, "require_approved_labor_for_cost": False},
    )
    fake = FakeRedis()
    monkeypatch.setattr("app.core.redis_support.get_sync_redis", lambda wait=False: fake)
    # Redis is healthy and the key is absent: the stale local map must not win.
    assert resolved_flags(1, db=db_session)[FLAG_LABOR_COST_ROLLUP] is False


def test_flag_read_uses_the_request_session_and_does_not_swallow_errors(db_session, monkeypatch):
    def boom_session():
        raise AssertionError("feature-flag reads must not open SessionLocal")

    monkeypatch.setattr("app.db.database.SessionLocal", boom_session)
    assert resolved_flags(1, db=db_session)[FLAG_LABOR_COST_ROLLUP] is False
    clear_feature_flag_cache_for_tests()

    class TimeoutSession:
        def query(self, *_args, **_kwargs):
            raise TimeoutError("pool timeout")

    try:
        resolved_flags(1, db=TimeoutSession())
        raised = False
    except TimeoutError:
        raised = True
    assert raised


def test_flag_invalidation_waits_for_commit(db_session):
    assert resolved_flags(1, db=db_session)[FLAG_LABOR_COST_ROLLUP] is False
    set_flag(
        db_session,
        company_id=1,
        flag_key=FLAG_LABOR_COST_ROLLUP,
        enabled=True,
        updated_by=1,
    )
    # The write is flushed but not committed: a concurrent reader must not be
    # able to refill the cache from the still-old committed row after an early
    # invalidation. Until commit the previous cached map stays in place.
    assert resolved_flags(1, db=db_session)[FLAG_LABOR_COST_ROLLUP] is False
    db_session.commit()
    assert resolved_flags(1, db=db_session)[FLAG_LABOR_COST_ROLLUP] is True


def test_tampered_unsigned_flag_cache_cannot_flip_labor_flags(db_session, monkeypatch):
    import json

    from app.services.feature_flag_service import cache_key, sign_flag_payload

    fake = FakeRedis()
    monkeypatch.setattr("app.core.redis_support.get_sync_redis", lambda wait=False: fake)
    assert resolved_flags(1, db=db_session)[FLAG_LABOR_COST_ROLLUP] is False

    fake.store[cache_key(1)] = json.dumps(
        {
            "company_id": 1,
            "flags": {
                FLAG_LABOR_COST_ROLLUP: True,
                "require_approved_labor_for_cost": True,
            },
        }
    )
    clear_feature_flag_cache_for_tests()
    fake.store[cache_key(1)] = json.dumps(
        {
            "company_id": 1,
            "flags": {
                FLAG_LABOR_COST_ROLLUP: True,
                "require_approved_labor_for_cost": True,
            },
        }
    )
    flags = resolved_flags(1, db=db_session)
    assert flags[FLAG_LABOR_COST_ROLLUP] is False
    assert flags["require_approved_labor_for_cost"] is False

    signed = json.loads(
        sign_flag_payload(
            {
                "company_id": 1,
                "flags": {
                    FLAG_LABOR_COST_ROLLUP: False,
                    "require_approved_labor_for_cost": False,
                },
                "iat": 1,
                "exp": 2**31 - 1,
            }
        )
    )
    signed["p"]["flags"][FLAG_LABOR_COST_ROLLUP] = True
    fake.store[cache_key(1)] = json.dumps(signed)
    flags = resolved_flags(1, db=db_session)
    assert flags[FLAG_LABOR_COST_ROLLUP] is False
    assert is_labor_cost_rollup_enabled(1, db=db_session) is False
    assert is_approved_labor_required(1, db=db_session) is False
