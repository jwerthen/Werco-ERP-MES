"""BOM line tag normalize / apply modes."""

import pytest

from app.services.bom_line_tags import (
    MAX_TAGS_SERIALIZED,
    apply_tag_mode,
    format_tags,
    normalize_tags,
    parse_tags,
)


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


def _tag(letter: str) -> str:
    return (letter * 32)[:32]


def test_eight_max_length_tags_fit_the_serialized_limit():
    tags = ",".join(_tag(letter) for letter in "ABCDEFGH")
    serialized = normalize_tags(tags)
    assert serialized is not None
    assert len(serialized) == MAX_TAGS_SERIALIZED == 263


def test_comma_space_list_normalizes_to_the_serialized_limit():
    spaced = ", ".join(_tag(letter) for letter in "ABCDEFGH")
    assert len(spaced) == 270
    serialized = normalize_tags(spaced)
    assert serialized is not None
    assert len(serialized) == MAX_TAGS_SERIALIZED == 263


def test_bulk_add_accepts_an_eighth_max_length_tag():
    current = ",".join(_tag(letter) for letter in "ABCDEFG")
    serialized = apply_tag_mode(current, _tag("H"), "add")
    assert serialized is not None
    assert len(serialized) == MAX_TAGS_SERIALIZED


def test_bulk_add_refuses_when_the_combined_list_exceeds_eight_tags():
    current = ",".join(_tag(letter) for letter in "ABCDEFGH")
    with pytest.raises(ValueError, match="at most"):
        apply_tag_mode(current, "NINTHTAG", "add")


def test_invalid_tag_characters_and_unknown_mode_are_refused():
    with pytest.raises(ValueError, match="letters, digits"):
        normalize_tags("KIT!")
    with pytest.raises(ValueError, match="mode must be"):
        apply_tag_mode("KIT", "PAINT", "swap")
    assert format_tags(["kit", "paint"]) == "KIT,PAINT"


def test_serialized_overflow_is_refused(monkeypatch):
    monkeypatch.setattr("app.services.bom_line_tags.MAX_TAGS_SERIALIZED", 3)
    with pytest.raises(ValueError, match="at most 3"):
        normalize_tags("KIT,PAINT")
