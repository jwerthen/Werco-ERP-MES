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


def test_plate_sku_includes_finish_and_requires_sheet_fields():
    built = build_material_sku(
        stock_form="plate",
        alloy="A36",
        thickness="0.250",
        width="48in",
        length="96",
        finish="HR",
    )
    assert built.part_number == "0.250-48INX96-A36-HR"
    assert built.name.startswith("PLATE ")
    with pytest.raises(ValueError, match="thickness, width, and length"):
        build_material_sku(stock_form="sheet", alloy="A36")


def test_gauge_and_whole_inch_thickness_tokens():
    gauge = build_material_sku(
        stock_form="sheet",
        alloy="CS",
        thickness="10ga",
        width="48",
        length="96",
    )
    assert gauge.part_number.startswith("0.1345-48X96-CS")
    whole = build_material_sku(
        stock_form="sheet",
        alloy="A36",
        thickness="1",
        width="48",
        length="96",
    )
    assert whole.part_number == "1.0-48X96-A36"
    named = build_material_sku(
        stock_form="sheet",
        alloy="A36",
        thickness="custom",
        width="48",
        length="96",
    )
    assert named.part_number == "CUSTOM-48X96-A36"


def test_bar_hardware_and_consumable_skus():
    bar = build_material_sku(stock_form="bar", size="1.5", alloy="A36", length="20")
    assert bar.part_number == "BAR-1.5-A36-20"
    assert bar.unit_of_measure == "feet"
    with pytest.raises(ValueError, match="Bar SKUs need a size"):
        build_material_sku(stock_form="bar")

    hardware = build_material_sku(stock_form="hardware", size="M6", alloy="SS", finish="ZN")
    assert hardware.part_number == "HW-M6-SS-ZN"
    with pytest.raises(ValueError, match="Hardware SKUs need a size"):
        build_material_sku(stock_form="hardware")

    consumable = build_material_sku(stock_form="consumable", size="RAG", alloy="COTTON")
    assert consumable.part_number == "CON-RAG-COTTON"
    with pytest.raises(ValueError, match="Consumable SKUs need a size"):
        build_material_sku(stock_form="consumable")
