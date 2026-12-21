"""Fuzzy SKU matcher for material and supply part numbers.

THE single scorer used by near-duplicate warnings and ``GET /materials/sku-match``.
Exact uniqueness stays ``find_part_number_conflict``; this module never decides
that a number is taken. It only ranks how close two SKUs (and optionally names)
are so a person can see a near-miss before they mint a second number for the
same article.

Normalization strips punctuation and case so ``HW-001`` and ``hw 001`` score as
the same key. Gauge / thickness tokens stay in the key: ``0.250`` and ``0.25``
are close, not identical, matching the sheet-spec rule that trailing zeros are
a precision claim.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Iterable, List, Optional, Sequence

NEAR_DUPLICATE_THRESHOLD = 0.82
MATCH_THRESHOLD = 0.55

_NON_ALNUM = re.compile(r"[^A-Z0-9]+")


def normalize_sku(value: Optional[str]) -> str:
    """Upper-case alphanumeric key. Empty / None becomes ``""``."""
    if not value:
        return ""
    return _NON_ALNUM.sub("", str(value).strip().upper())


def sku_similarity(left: Optional[str], right: Optional[str]) -> float:
    """0.0–1.0 similarity of two SKU strings after ``normalize_sku``."""
    a = normalize_sku(left)
    b = normalize_sku(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def name_similarity(left: Optional[str], right: Optional[str]) -> float:
    a = (left or "").strip().upper()
    b = (right or "").strip().upper()
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


@dataclass(frozen=True)
class SkuMatch:
    part_id: int
    part_number: str
    name: str
    score: float
    reason: str


def _combined_score(query_sku: str, query_name: str, part_number: str, name: str) -> tuple[float, str]:
    sku_score = sku_similarity(query_sku, part_number)
    nm_score = name_similarity(query_name, name) if query_name else 0.0
    if sku_score >= 0.999:
        return 1.0, "exact_sku"
    if sku_score >= NEAR_DUPLICATE_THRESHOLD:
        return sku_score, "near_sku"
    if query_name and nm_score >= 0.92 and sku_score >= 0.45:
        return max(sku_score, nm_score * 0.9), "near_name"
    if sku_score >= MATCH_THRESHOLD:
        return sku_score, "fuzzy_sku"
    if query_name and nm_score >= MATCH_THRESHOLD:
        return nm_score * 0.85, "fuzzy_name"
    return max(sku_score, nm_score * 0.7), "weak"


def rank_sku_matches(
    *,
    query_sku: str,
    query_name: str = "",
    candidates: Sequence[object],
    exclude_id: Optional[int] = None,
    threshold: float = MATCH_THRESHOLD,
    limit: int = 8,
) -> List[SkuMatch]:
    """Rank candidate parts (objects with id, part_number, name) against a query."""
    ranked: List[SkuMatch] = []
    for row in candidates:
        part_id = int(getattr(row, "id"))
        if exclude_id is not None and part_id == exclude_id:
            continue
        part_number = str(getattr(row, "part_number") or "")
        name = str(getattr(row, "name") or "")
        score, reason = _combined_score(query_sku, query_name, part_number, name)
        if score < threshold:
            continue
        ranked.append(
            SkuMatch(
                part_id=part_id,
                part_number=part_number,
                name=name,
                score=round(score, 4),
                reason=reason,
            )
        )
    ranked.sort(key=lambda item: (-item.score, item.part_number.upper(), item.part_id))
    return ranked[:limit]


def near_duplicates(
    *,
    query_sku: str,
    query_name: str = "",
    candidates: Iterable[object],
    exclude_id: Optional[int] = None,
    limit: int = 5,
) -> List[SkuMatch]:
    """Near-duplicate subset: exact normalized SKU or score at the warning threshold."""
    matches = rank_sku_matches(
        query_sku=query_sku,
        query_name=query_name,
        candidates=list(candidates),
        exclude_id=exclude_id,
        threshold=NEAR_DUPLICATE_THRESHOLD,
        limit=limit,
    )
    return [match for match in matches if match.reason in {"exact_sku", "near_sku", "near_name"}]
