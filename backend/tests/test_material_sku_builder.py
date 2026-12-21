"""Guided material SKU builder."""

import pytest

from app.services.material_sku_builder import build_material_sku


def test_sheet_sku_follows_nest_matcher_grammar():
    built = build_material_sku(
        stock_form="sheet",
        alloy="A36",
        thickness="0.250",
        width="48",
        length="96",
    )
    assert built.part_number == "0.250-48X96-A36"
    assert built.part_type == "raw_material"
    assert built.unit_of_measure == "sheets"


def test_hardware_sku_uses_hw_prefix():
    built = build_material_sku(stock_form="hardware", size="1/4-20", alloy="SS")
    assert built.part_number.startswith("HW-")
    assert built.part_type == "hardware"


def test_unknown_stock_form_is_refused():
    with pytest.raises(ValueError, match="stock_form"):
        build_material_sku(stock_form="widget")


def test_sheet_dimensions_keep_decimal_points():
    built = build_material_sku(
        stock_form="sheet",
        alloy="A36",
        thickness="0.250",
        width="48.5",
        length="96.0",
    )
    assert built.part_number == "0.250-48.5X96-A36"
    assert "48.5X96" in built.name
    assert "485" not in built.part_number
    assert "960" not in built.part_number
