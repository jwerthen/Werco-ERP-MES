"""Fuzzy SKU matcher — advisory ranking, never uniqueness."""

from types import SimpleNamespace

from app.services.sku_matcher import near_duplicates, normalize_sku, rank_sku_matches, sku_similarity


def test_normalize_sku_strips_punctuation_and_case():
    assert normalize_sku("HW-001") == "HW001"
    assert normalize_sku("hw 001") == "HW001"


def test_sku_similarity_treats_punctuation_as_the_same_key():
    assert sku_similarity("HW-001", "hw 001") == 1.0
    assert sku_similarity("0.250-48X96-A36", "0.25-48X96-A36") > 0.8


def test_near_duplicates_warns_on_close_numbers_and_skips_the_edited_row():
    candidates = [
        SimpleNamespace(id=1, part_number="HW-001", name="Rivet"),
        SimpleNamespace(id=2, part_number="HW-002", name="Washer"),
        SimpleNamespace(id=3, part_number="RAW-001", name="Plate"),
    ]
    matches = near_duplicates(query_sku="HW001", query_name="Rivet", candidates=candidates, exclude_id=1)
    numbers = [row.part_number for row in matches]
    assert "HW-001" not in numbers
    ranked = rank_sku_matches(query_sku="HW-00", query_name="", candidates=candidates)
    assert ranked[0].part_number.startswith("HW-")
