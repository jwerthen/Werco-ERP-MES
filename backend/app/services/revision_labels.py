"""Revision labels: the label that comes after a given one. Pure, no database.

Shared by the laser-nest replace verbs (``laser_nest_revision_service``, which re-exports
:func:`next_revision_label` with its own 10-character default) and the bulk "Attach files to
BOM" flow, whose frontend transcription is ``frontend/src/utils/revisionLabel.ts``. The two
are held together by the same case table in ``tests/test_revision_labels.py`` and the Jest
twin -- change the rule in both or neither.
"""

from __future__ import annotations

import re
from typing import Optional

# A document revision label's column width (``document_revision_service.REVISION_LABEL_MAX_LENGTH``).
DEFAULT_REVISION_LABEL_MAX_LENGTH = 20

_NUMBERED_SUFFIX = re.compile(r"^(.*)-(\d+)$")


def next_revision_label(label: Optional[str], *, max_length: int = DEFAULT_REVISION_LABEL_MAX_LENGTH) -> str:
    """The label after ``label``. Pure.

    * Letters only: the next in A, B, ... Z, AA, AB ... AZ, BA ... ZZ, AAA (case kept when all
      lower case, else upper case).
    * Digits only (a legacy label like ``1``): the next number, zero padding kept (``09`` -> ``10``).
    * Anything else: a ``-2`` suffix, then ``-3`` ... (``X1`` -> ``X1-2`` -> ``X1-3``), the base
      shortened if needed so the result fits ``max_length``.
    * Blank / ``None`` reads as ``A`` (the column default), so its next is ``B``.

    Raises ``ValueError`` when a letters-only or digits-only label has run out of room
    (``ZZZZZZZZZZ`` at 10 characters) -- the caller decides the status (the nest verbs answer 409).
    """
    current = (label or "").strip() or "A"
    if current.isascii() and current.isalpha():
        digits = [ord(char) - ord("A") + 1 for char in current.upper()]
        index = len(digits) - 1
        while index >= 0:
            if digits[index] < 26:
                digits[index] += 1
                break
            digits[index] = 1
            index -= 1
        else:
            digits.insert(0, 1)
        result = "".join(chr(ord("A") + digit - 1) for digit in digits)
        if current.islower():
            result = result.lower()
    elif current.isascii() and current.isdigit():
        result = str(int(current) + 1).zfill(len(current))
    else:
        match = _NUMBERED_SUFFIX.match(current)
        if match and match.group(1):
            base, number = match.group(1), int(match.group(2)) + 1
        else:
            base, number = current, 2
        suffix = f"-{number}"
        return base[: max(0, max_length - len(suffix))] + suffix
    if len(result) > max_length:
        raise ValueError(f"Revision label {current!r} has no next label within {max_length} characters")
    return result
