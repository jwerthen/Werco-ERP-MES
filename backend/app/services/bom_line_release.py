"""BOM-line batch-release marks (migration 149).

The one place a BOM-line write resolves ``bom_items.release_mode`` and
``bom_items.release_group``. Called from the single add, the BOM-with-lines create,
and the line update. The importers do not call it: a spreadsheet that does not name
the columns stores NULL, which is unset, not Skip.

Unset is not a mode. The server never fills a mode the request omitted. A suggestion
for a new line (buy, hardware, consumable, reference, customer-supplied, outsourced)
lives in the part BOM tab only.

``batch`` requires a planner-typed group (``BRAKE``, ``ROLL``, ``WELD-SUB``). ``skip``
and unset carry no group. No batch size is stored here.
"""

import re
from typing import Any, Optional, Tuple

from fastapi import HTTPException

from app.models.bom import RELEASE_GROUP_MAX_LENGTH, BOMReleaseMode

_MODES = {member.value for member in BOMReleaseMode}
_GROUP_SEPARATORS = re.compile(r"[^A-Z0-9]+")

_BATCH_NEEDS_GROUP = "A batch line needs a release group, such as BRAKE, ROLL, or WELD-SUB."
_SKIP_HAS_NO_GROUP = "A skip line has no release group. Clear the group, or set release_mode to batch."
_UNSET_HAS_NO_GROUP = "A release group needs release_mode batch. An unset line has no group."
_BAD_MODE = "release_mode must be batch, skip, or empty. Empty means the line is not set."
_BAD_GROUP = "A release group needs a letter or number. Examples: BRAKE, ROLL, WELD-SUB."
_LONG_GROUP = f"A release group must be {RELEASE_GROUP_MAX_LENGTH} characters or fewer."


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def normalize_release_mode(value: Any) -> Optional[str]:
    """``None`` for omitted or blank. ``batch`` / ``skip`` lower-cased. Anything else is 422."""
    if _blank(value):
        return None
    if isinstance(value, BOMReleaseMode):
        return value.value
    if not isinstance(value, str):
        raise HTTPException(status_code=422, detail=_BAD_MODE)
    mode = value.strip().lower()
    if mode not in _MODES:
        raise HTTPException(status_code=422, detail=_BAD_MODE)
    return mode


def normalize_release_group(value: Any) -> Optional[str]:
    """Strip, upper-case, and turn other characters into single hyphens.

    ``weld sub`` and ``weld-sub`` both store ``WELD-SUB``. Blank stores NULL.
    """
    if _blank(value):
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=422, detail=_BAD_GROUP)
    text = _GROUP_SEPARATORS.sub("-", value.strip().upper()).strip("-")
    if not text:
        raise HTTPException(status_code=422, detail=_BAD_GROUP)
    if len(text) > RELEASE_GROUP_MAX_LENGTH:
        raise HTTPException(status_code=422, detail=_LONG_GROUP)
    return text


def resolve_release_pair(mode: Any, group: Any) -> Tuple[Optional[str], Optional[str]]:
    """Return the pair to store. Raises 422 before any write when the pair is illegal."""
    stored_mode = normalize_release_mode(mode)
    stored_group = normalize_release_group(group)
    if stored_mode == BOMReleaseMode.BATCH.value and stored_group is None:
        raise HTTPException(status_code=422, detail=_BATCH_NEEDS_GROUP)
    if stored_mode == BOMReleaseMode.SKIP.value and stored_group is not None:
        raise HTTPException(status_code=422, detail=_SKIP_HAS_NO_GROUP)
    if stored_mode is None and stored_group is not None:
        raise HTTPException(status_code=422, detail=_UNSET_HAS_NO_GROUP)
    return stored_mode, stored_group


def apply_release_update(item: Any, update_data: dict) -> None:
    """Fold a line update's release fields into ``update_data``.

    Omitted fields stay as stored. When either field is present, both are written
    so the pair that lands on the row is the pair the CHECK allows. Raises before
    the caller's first ``setattr``.
    """
    if "release_mode" not in update_data and "release_group" not in update_data:
        return
    mode = update_data["release_mode"] if "release_mode" in update_data else item.release_mode
    group = update_data["release_group"] if "release_group" in update_data else item.release_group
    stored_mode, stored_group = resolve_release_pair(mode, group)
    update_data["release_mode"] = stored_mode
    update_data["release_group"] = stored_group
