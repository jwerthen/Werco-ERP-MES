"""Tests for Quoting Reconstruction PR A: RateBooks, MaterialCatalog, Typed Provenance,
Weld arc-on/fit-up factors, Partial P50/P80 estimates, and Migration 161."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.fabrication_quote.engine import evaluate_plan
from app.models.fabrication_quote_catalog import (
    FabricationMaterialCatalog,
    FabricationRateBook,
    integrity_ddl,
)
from app.models.user import UserRole
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.test_receiving_compliance import headers_for, make_user
from tests.services.test_fabrication_quote_engine import DAY, REVIEW, operation, plan

CATALOG_BASE = "/api/v1/fabrication-quote-catalog"


# =============================================================================
# 1. Pure Engine: Typed Provenance, Weld Factors, Partial P50/P80 Bands
# =============================================================================


@pytest.mark.unit
def test_weld_arc_on_factor_and_fitup_seconds_extend_recipe_cleanly():
    p = plan("2")
    p["operations"] = [
        operation(
            setup_labor_seconds="0",
            setup_machine_seconds="0",
            recipe={
                "kind": "weld",
                "process": "TIG",
                "weld_length_mm": "100",
                "weld_size_mm": "3",
                "travel_speed_mm_per_second": "2",
                "arc_on_factor": "0.5",
                "fitup_seconds": "60",
                "nonweld_labor_seconds": "20",
                "nonweld_machine_seconds": "10",
                "crew_size": 1,
            },
        )
    ]
    # arc = (100 / 2) / 0.5 = 100s; labor = (100 + 60 + 20) * 2 = 360s; machine = (100 + 60 + 10) * 2 = 340s
    res = evaluate_plan(p, DAY)
    assert res["can_approve"] is True
    assert res["operation_lines"][0]["labor_seconds"] == "360"
    assert res["operation_lines"][0]["machine_seconds"] == "340"


@pytest.mark.unit
def test_typed_provenance_blocks_abstained_and_warns_uncalibrated_guardrail():
    p = plan("1")
    p["materials"] = [
        {
            "id": "M1",
            "part_id": "A",
            "consumed_quantity": "2",
            "unit_cost": "10",
            "evidence": {
                "reviewed": True,
                "source": "AI intake extraction",
                "provenance": {"origin": "ai_extracted", "status": "abstained", "extractor_version": "v1"},
            },
        }
    ]
    res = evaluate_plan(p, DAY)
    assert res["can_approve"] is False
    assert any(i["code"] == "unverified_provenance" for i in res["issues"])
    assert any(t["code"] == "unverified_provenance" and t["priority"] == "high" for t in res["review_tasks"])

    # Uncalibrated guardrail triggers warning and widens P80 spread
    p["materials"][0]["evidence"] = {
        "reviewed": False,
        "source": "Starter rate book",
        "provenance": {"origin": "uncalibrated_guardrail", "status": "proposed"},
    }
    res_g = evaluate_plan(p, DAY)
    assert any(i["code"] == "uncalibrated_guardrail_input" and i["severity"] == "warning" for i in res_g["issues"])
    assert res_g["partial_estimate"]["has_uncalibrated_guardrails"] is True
    assert float(res_g["partial_estimate"]["p80_spread_factor"]) >= 1.15


@pytest.mark.unit
def test_partial_estimate_preserves_p50_p80_bands_when_one_bucket_is_unknown():
    p = plan("2")
    p["materials"] = [
        {
            "id": "M1",
            "part_id": "A",
            "consumed_quantity": "5",
            "unit_cost": "10",
            "evidence": REVIEW,
        }
    ]
    # Operation has unknown outside_cost_per_run -> totals.total_cost stays None, but partial_estimate stays useful
    p["operations"] = [operation(outside_cost_per_run=None)]
    res = evaluate_plan(p, DAY)
    assert res["can_approve"] is False
    assert res["totals"]["total_cost"] is None
    pe = res["partial_estimate"]
    assert pe["is_partial"] is True
    assert "outside_cost" in pe["unknown_buckets"]
    assert float(pe["p50_total_cost"]) == pytest.approx(float(res["totals"]["known_cost"]))
    assert float(pe["p80_total_cost"]) > float(pe["p50_total_cost"])
    assert float(pe["p80_selling_price"]) > float(pe["p50_selling_price"]) > 0.0
    assert any(t["code"] == "unpriced_input" and t["priority"] == "high" for t in res["review_tasks"])


# =============================================================================
# 2. API: RateBooks & MaterialCatalog (Effective Dates, CAS, Immutability, Tenancy, Audit)
# =============================================================================


@pytest.mark.api
@pytest.mark.requires_db
def test_rate_book_lifecycle_effective_dates_immutability_and_tenancy(client, db_session, monkeypatch):
    admin1 = headers_for(make_user(db_session, role=UserRole.ADMIN, company_id=1))
    admin2 = headers_for(make_user(db_session, role=UserRole.ADMIN, company_id=2))
    op1 = headers_for(make_user(db_session, role=UserRole.OPERATOR, company_id=1))

    # Starter template is read-only and tagged uncalibrated_guardrail
    tpl_resp = client.get(f"{CATALOG_BASE}/rate-books/industry-guardrail-template", headers=admin1)
    assert tpl_resp.status_code == 200, tpl_resp.text
    tpl = tpl_resp.json()
    assert tpl["calibration_status"] == "uncalibrated_guardrail"
    assert client.get(f"{CATALOG_BASE}/rate-books", headers=op1).status_code == 403

    # Save revision 1 effective 2026-09-01..2026-09-30
    payload = {
        "name": "Werco Shop Rates Q3",
        "currency": "USD",
        "effective_from": "2026-09-01",
        "valid_until": "2026-09-30",
        "calibration_status": "shop_reviewed",
        "rates": tpl["rates"],
        "evidence_note": "Reviewed against 2026 shop overhead budget",
    }
    r1 = client.post(f"{CATALOG_BASE}/rate-books", headers=admin1, json=payload)
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["revision"] == 1
    assert b1["calibration_status"] == "shop_reviewed"

    # Effective-date resolution works inside window and 404s outside window
    active = client.get(f"{CATALOG_BASE}/rate-books/active", headers=admin1, params={"as_of": "2026-09-15"})
    assert active.status_code == 200 and active.json()["key"] == b1["key"]
    expired = client.get(f"{CATALOG_BASE}/rate-books/active", headers=admin1, params={"as_of": "2026-10-15"})
    assert expired.status_code == 404

    # Append revision 2 with CAS; stale expected_revision fails 409
    r2_stale = client.post(
        f"{CATALOG_BASE}/rate-books",
        headers=admin1,
        json={**payload, "key": b1["key"], "expected_revision": 99},
    )
    assert r2_stale.status_code == 409

    r2 = client.post(
        f"{CATALOG_BASE}/rate-books",
        headers=admin1,
        json={**payload, "key": b1["key"], "expected_revision": 1, "valid_until": "2026-12-31"},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["revision"] == 2

    revs = client.get(f"{CATALOG_BASE}/rate-books/{b1['key']}/revisions", headers=admin1)
    assert revs.status_code == 200 and revs.json()["total"] == 2

    # Tenant isolation: company 2 cannot see or append to company 1's rate book
    assert client.get(f"{CATALOG_BASE}/rate-books", headers=admin2).json()["total"] == 0
    assert client.get(f"{CATALOG_BASE}/rate-books/{b1['key']}/revisions", headers=admin2).status_code == 404
    assert (
        client.post(
            f"{CATALOG_BASE}/rate-books",
            headers=admin2,
            json={**payload, "key": b1["key"], "expected_revision": 2},
        ).status_code
        == 404
    )

    # DB immutability triggers refuse UPDATE and DELETE
    for stmt in [
        "UPDATE fabrication_rate_books SET name='tampered' WHERE id=:id",
        "DELETE FROM fabrication_rate_books WHERE id=:id",
    ]:
        with pytest.raises(DBAPIError):
            db_session.execute(text(stmt), {"id": b1["id"]})
        db_session.rollback()

    # Audit failure rolls back atomically with 503
    def fail(*args, **kwargs):
        raise AuditWriteError("synthetic audit failure")

    with monkeypatch.context() as patch:
        patch.setattr(AuditService, "log_required", fail)
        resp = client.post(f"{CATALOG_BASE}/rate-books", headers=admin1, json=payload)
        assert resp.status_code == 503
    assert db_session.query(FabricationRateBook).count() == 2


@pytest.mark.api
@pytest.mark.requires_db
def test_material_catalog_price_stack_expiry_immutability_and_tenancy(client, db_session):
    admin1 = headers_for(make_user(db_session, role=UserRole.ADMIN, company_id=1))
    admin2 = headers_for(make_user(db_session, role=UserRole.ADMIN, company_id=2))

    mat_payload = {
        "sku_code": "AL5052-090-48X96",
        "material_family": "aluminum",
        "alloy": "5052-H32",
        "spec": "AMS-QQ-A-250/8",
        "form": "sheet",
        "gauge_label": ".090",
        "nominal_thickness_mm": "2.286",
        "thickness_tolerance_mm": "0.10",
        "sheet_width_mm": "2438.4",
        "sheet_height_mm": "1219.2",
        "density_kg_m3": "2680",
        "currency": "USD",
        "base_unit_price": "155.00",
        "alloy_surcharge": "18.50",
        "freight_per_unit": "11.50",
        "scrap_credit_pct": "0.15",
        "price_unit": "sheet",
        "effective_from": "2026-09-01",
        "valid_until": "2026-09-30",
        "supplier_name": "Midwest Metals",
        "is_stocked": True,
        "grain_restricted": True,
        "evidence_note": "Supplier quote #MM-4410 dated 2026-09-01",
    }
    created = client.post(f"{CATALOG_BASE}/materials", headers=admin1, json=mat_payload)
    assert created.status_code == 200, created.text
    item = created.json()
    # Price stack: 155 + 18.50 + 11.50 = 185
    assert item["effective_unit_cost"] == "185"
    assert item["spec"] == "AMS-QQ-A-250/8"
    assert item["grain_restricted"] is True

    # Filter & expiry check against as_of
    in_window = client.get(
        f"{CATALOG_BASE}/materials",
        headers=admin1,
        params={"material_family": "aluminum", "stocked_only": "true", "as_of": "2026-09-15"},
    ).json()
    assert in_window["total"] == 1 and in_window["items"][0]["is_expired"] is False

    past_window = client.get(
        f"{CATALOG_BASE}/materials",
        headers=admin1,
        params={"as_of": "2026-10-15"},
    ).json()
    assert past_window["items"][0]["is_expired"] is True

    # Cross-tenant isolation
    assert client.get(f"{CATALOG_BASE}/materials", headers=admin2).json()["total"] == 0
    assert client.get(f"{CATALOG_BASE}/materials/{item['key']}/revisions", headers=admin2).status_code == 404

    # DB immutability triggers refuse UPDATE and DELETE
    for stmt in [
        "UPDATE fabrication_material_catalog SET base_unit_price=1 WHERE id=:id",
        "DELETE FROM fabrication_material_catalog WHERE id=:id",
    ]:
        with pytest.raises(DBAPIError):
            db_session.execute(text(stmt), {"id": item["id"]})
        db_session.rollback()
    assert db_session.query(FabricationMaterialCatalog).count() == 1


@pytest.mark.unit
def test_postgres_security_ddl_includes_rls_revokes_and_immutability_triggers():
    for table in ("fabrication_rate_books", "fabrication_material_catalog"):
        stmts = "\n".join(integrity_ddl(table, "postgresql"))
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in stmts
        assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC" in stmts
        assert f"CREATE OR REPLACE FUNCTION {table}_immutable()" in stmts
        assert f"CREATE TRIGGER tr_{table}_update" in stmts
        assert f"CREATE TRIGGER tr_{table}_delete" in stmts
        assert f"CREATE TRIGGER tr_{table}_truncate" in stmts
