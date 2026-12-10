"""``app.services.revision_labels.next_revision_label``: the shared rule and its parity table.

``frontend/src/utils/revisionLabel.ts`` transcribes this rule for the bulk "Attach files to BOM"
dialog; its Jest suite carries the SAME ``PARITY_CASES`` table. Change one, change both.
"""

from __future__ import annotations

import pytest

from app.services import laser_nest_revision_service
from app.services.revision_labels import DEFAULT_REVISION_LABEL_MAX_LENGTH, next_revision_label

pytestmark = pytest.mark.unit

# (label, expected next) -- identical to the Jest parity table.
PARITY_CASES = [
    ("A", "B"),
    ("B", "C"),
    ("Z", "AA"),
    ("AZ", "BA"),
    ("ZZ", "AAA"),
    ("a", "b"),
    ("az", "ba"),
    ("1", "2"),
    ("09", "10"),
    ("099", "100"),
    ("X1", "X1-2"),
    ("X1-2", "X1-3"),
    ("REV-9", "REV-10"),
    ("-5", "-5-2"),
    ("", "B"),
    ("   ", "B"),
    (None, "B"),
    (" C ", "D"),
]


@pytest.mark.parametrize("label, expected", PARITY_CASES)
def test_parity_table(label, expected):
    assert next_revision_label(label) == expected


def test_default_width_is_the_document_revision_column():
    assert DEFAULT_REVISION_LABEL_MAX_LENGTH == 20
    assert next_revision_label("Z" * 19) == "A" * 20
    with pytest.raises(ValueError):
        next_revision_label("Z" * 20)


def test_suffix_shortens_the_base_to_fit():
    assert next_revision_label("REV-ALPHA9", max_length=10) == "REV-ALPH-2"


def test_the_laser_nest_re_export_keeps_its_ten_character_default():
    assert laser_nest_revision_service.next_revision_label("A") == "B"
    with pytest.raises(ValueError):
        laser_nest_revision_service.next_revision_label("ZZZZZZZZZZ")
    with pytest.raises(ValueError):
        laser_nest_revision_service.next_revision_label("9999999999")
    assert laser_nest_revision_service.next_revision_label("REV-ALPHA9") == "REV-ALPH-2"
