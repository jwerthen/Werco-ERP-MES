"""Normalize and apply BOM line tags.

THE single writer of ``bom_items.tags``. Tags are a comma-separated list of
short planner labels (KIT, PAINT, BRAKE). Empty / blank stores NULL.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Optional

MAX_TAGS = 8
MAX_TAG_LENGTH = 32
# Eight 32-character tags plus seven commas. Keep the column, schemas, and
# migration 154 on this same limit so a valid list cannot fail at INSERT.
MAX_TAGS_SERIALIZED = MAX_TAGS * MAX_TAG_LENGTH + (MAX_TAGS - 1)
_TAG = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,31}$")


def parse_tags(value: Optional[str]) -> List[str]:
    if value is None:
        return []
    seen = []
    for raw in str(value).split(","):
        tag = raw.strip().upper()
        if not tag:
            continue
        if tag not in seen:
            seen.append(tag)
    return seen


def normalize_tags(value: Optional[str]) -> Optional[str]:
    tags = parse_tags(value)
    if not tags:
        return None
    if len(tags) > MAX_TAGS:
        raise ValueError(f"A BOM line may carry at most {MAX_TAGS} tags")
    for tag in tags:
        if len(tag) > MAX_TAG_LENGTH or not _TAG.match(tag):
            raise ValueError("Tags must be 1–32 characters of letters, digits, hyphen or underscore")
    serialized = ",".join(tags)
    if len(serialized) > MAX_TAGS_SERIALIZED:
        raise ValueError(f"BOM line tags may be at most {MAX_TAGS_SERIALIZED} characters")
    return serialized


def apply_tag_mode(current: Optional[str], incoming: Optional[str], mode: str) -> Optional[str]:
    mode_key = (mode or "replace").strip().lower()
    incoming_tags = parse_tags(normalize_tags(incoming) if incoming else None)
    current_tags = parse_tags(current)
    if mode_key == "replace":
        next_tags = incoming_tags
    elif mode_key == "add":
        next_tags = current_tags[:]
        for tag in incoming_tags:
            if tag not in next_tags:
                next_tags.append(tag)
    elif mode_key == "remove":
        remove = set(incoming_tags)
        next_tags = [tag for tag in current_tags if tag not in remove]
    else:
        raise ValueError("mode must be add, replace, or remove")
    return normalize_tags(",".join(next_tags) if next_tags else None)


def format_tags(tags: Iterable[str]) -> Optional[str]:
    return normalize_tags(",".join(tags))
