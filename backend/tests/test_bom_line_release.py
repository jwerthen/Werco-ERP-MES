"""Release-mark rules for a BOM line. No database: the pair is resolved before any write."""

import pytest
from fastapi import HTTPException

from app.models.bom import BOM_RELEASE_CHECK, RELEASE_GROUP_MAX_LENGTH, BOMItem, BOMReleaseMode
from app.services.bom_line_release import apply_release_update, normalize_release_mode, resolve_release_pair

pytestmark = pytest.mark.unit


def test_blank_pair_is_unset_not_a_mode():
    assert resolve_release_pair(None, None) == (None, None)
    assert resolve_release_pair("", "   ") == (None, None)
    assert resolve_release_pair("  SKIP  ", None) == ("skip", None)


def test_group_is_planner_typed_and_normalized():
    assert resolve_release_pair("batch", "  weld sub ") == ("batch", "WELD-SUB")
    assert resolve_release_pair("batch", "brake") == ("batch", "BRAKE")
    assert resolve_release_pair("Batch", "ROLL") == ("batch", "ROLL")
    assert normalize_release_mode(BOMReleaseMode.BATCH) == "batch"


def test_a_non_string_mode_or_group_is_422():
    with pytest.raises(HTTPException) as mode:
        resolve_release_pair(1, None)
    assert mode.value.status_code == 422
    with pytest.raises(HTTPException) as group:
        resolve_release_pair("batch", 1)
    assert group.value.status_code == 422


def test_a_group_longer_than_the_column_is_422():
    with pytest.raises(HTTPException) as caught:
        resolve_release_pair("batch", "A" * (RELEASE_GROUP_MAX_LENGTH + 1))
    assert caught.value.status_code == 422
    assert str(RELEASE_GROUP_MAX_LENGTH) in caught.value.detail


@pytest.mark.parametrize(
    "mode, group",
    [("batch", None), ("batch", "   "), ("skip", "BRAKE"), (None, "ROLL"), ("per_unit", None), ("batch", "---")],
)
def test_illegal_pairs_are_422(mode, group):
    with pytest.raises(HTTPException) as caught:
        resolve_release_pair(mode, group)
    assert caught.value.status_code == 422


def test_an_update_that_omits_the_fields_does_not_invent_a_mode():
    class Line:
        release_mode = None
        release_group = None

    data = {"quantity": 2}
    apply_release_update(Line(), data)
    assert data == {"quantity": 2}


def test_setting_batch_writes_both_columns():
    class Line:
        release_mode = None
        release_group = None

    data = {"release_mode": "batch", "release_group": "roll"}
    apply_release_update(Line(), data)
    assert data == {"release_mode": "batch", "release_group": "ROLL"}


def test_model_check_matches_the_documented_pairs():
    names = {c.name for c in BOMItem.__table__.constraints}
    assert "ck_bom_items_release" in names
    assert "release_mode IS NULL AND release_group IS NULL" in BOM_RELEASE_CHECK
    assert BOMItem.__table__.c.release_mode.nullable is True
    assert BOMItem.__table__.c.release_group.nullable is True
    assert BOMItem.__table__.c.release_mode.server_default is None
    assert BOMItem.__table__.c.release_group.server_default is None
