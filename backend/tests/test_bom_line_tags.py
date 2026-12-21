"""BOM line tag normalize / apply modes."""

import pytest

from app.services.bom_line_tags import apply_tag_mode, normalize_tags, parse_tags


def test_normalize_tags_uppercases_and_dedupes():
    assert normalize_tags(" kit, PAINT, kit ") == "KIT,PAINT"
    assert parse_tags("KIT,PAINT") == ["KIT", "PAINT"]
    assert normalize_tags("  ") is None


def test_apply_tag_mode_add_replace_remove():
    assert apply_tag_mode("KIT", "PAINT", "add") == "KIT,PAINT"
    assert apply_tag_mode("KIT,PAINT", "BRAKE", "replace") == "BRAKE"
    assert apply_tag_mode("KIT,PAINT", "PAINT", "remove") == "KIT"


def test_too_many_tags_are_refused():
    with pytest.raises(ValueError, match="at most"):
        normalize_tags("A,B,C,D,E,F,G,H,I")
