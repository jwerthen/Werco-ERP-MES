"""Tests for the Precision Aerospace & Sheet-Metal Fab RateBook + 20-SKU MaterialCatalog starter pack."""

from app.services.fabrication_quote_catalog_service import precision_fab_starter_pack_template


def test_precision_fab_starter_pack_preview_apply_and_idempotency(client, auth_headers):
    # 1. Preview read-only preset
    r_pre = client.get("/api/v1/fabrication-quote-catalog/presets/precision-fab", headers=auth_headers)
    assert r_pre.status_code == 200, r_pre.text
    pack = r_pre.json()
    assert pack["preset_id"] == "precision_fab_v1"
    assert len(pack["rate_book"]["rates"]["work_centers"]) == 7
    assert len(pack["rate_book"]["rates"]["laser_speeds"]) == 23
    assert len(pack["materials"]) == 20

    # 2. Apply starter pack atomically
    r_apply = client.post(
        "/api/v1/fabrication-quote-catalog/presets/precision-fab/apply",
        json={"install_rate_book": True, "install_materials": True, "overwrite_existing_skus": False},
        headers=auth_headers,
    )
    assert r_apply.status_code == 200, r_apply.text
    applied = r_apply.json()
    assert applied["rate_book"]["is_effective"] is True
    assert applied["rate_book"]["calibration_status"] == "uncalibrated_guardrail"
    assert applied["created_material_count"] == 20
    assert applied["skipped_existing_sku_count"] == 0

    # 3. Verify active RateBook resolves immediately and all 20 SKUs are queryable
    r_active = client.get("/api/v1/fabrication-quote-catalog/rate-books/active", headers=auth_headers)
    assert r_active.status_code == 200
    assert r_active.json()["name"] == precision_fab_starter_pack_template()["rate_book"]["name"]

    r_mats = client.get("/api/v1/fabrication-quote-catalog/materials", headers=auth_headers)
    assert r_mats.status_code == 200
    assert r_mats.json()["total"] == 20

    # 4. Re-applying with overwrite_existing_skus=False preserves existing SKUs (idempotent)
    r_reapply = client.post(
        "/api/v1/fabrication-quote-catalog/presets/precision-fab/apply",
        json={"install_rate_book": False, "install_materials": True, "overwrite_existing_skus": False},
        headers=auth_headers,
    )
    assert r_reapply.status_code == 200
    assert r_reapply.json()["created_material_count"] == 0
    assert r_reapply.json()["skipped_existing_sku_count"] == 20
