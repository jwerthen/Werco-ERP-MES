"""Shared engine for bounded, read-only record timelines (job timeline, part history).

A timeline is a list of :class:`TimelineSource` definitions. Each source query takes at most
``limit + 1`` rows past one global keyset cursor ``(occurred_at, source, row id)``; the merge
sorts them newest first, keeps ``limit`` and resolves actor names tenant-scoped (an actor that
is not a user of the active company renders as unknown, never as another tenant's name).

The engine reads; it never writes. What a row may SAY is each caller's decision: ``render``
returns only the text the caller has reviewed, and every private ``_`` key an ``annotate`` hook
adds is removed before the page is returned.
"""

import base64
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from fastapi import HTTPException
from sqlalchemy import and_, literal, or_

from app.db.tenant_filter import tenant_query
from app.models.user import User

INVALID_CURSOR_DETAIL = "Invalid timeline cursor"
INVALID_WINDOW_DETAIL = "Start must precede end"

Cursor = Tuple[datetime, str, int]


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


@dataclass(frozen=True)
class TimelineSource:
    """One query feeding a timeline.

    ``actor`` is a column naming the user who did it, or ``literal(None)`` when the source
    records nobody. ``render(row)`` returns ``(title, detail, source_label, source_url)``.
    ``annotate(row)`` adds fields to the entry; keys starting with ``_`` are private to the
    caller's ``finalize`` hook and are stripped before the page is returned.

    ``category_expr`` makes the category a per-row SQL expression instead of the fixed
    ``category``: a category filter then runs IN SQL, before the limit, so it can never thin a
    page after the fact.
    """

    model: Any
    source: str
    category: str
    at: Any
    actor: Any
    filters: Sequence[Any]
    render: Callable[[Any], Tuple[str, Optional[str], str, str]]
    evidence: str = "business_record"
    annotate: Optional[Callable[[Any], Dict[str, Any]]] = None
    category_expr: Any = None


def decode_cursor(cursor: Optional[str]) -> Optional[Cursor]:
    """The keyset a ``next_cursor`` encodes, or None for the first page. 422 when unreadable."""
    if not cursor:
        return None
    try:
        after = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        return (utc(datetime.fromisoformat(after[0])), str(after[1]), int(after[2]))
    except (ValueError, TypeError, IndexError, KeyError, UnicodeError, OverflowError):
        raise HTTPException(422, INVALID_CURSOR_DETAIL)


def check_window(start_at: Optional[datetime], end_at: Optional[datetime]) -> None:
    if start_at and end_at and utc(start_at) > utc(end_at):
        raise HTTPException(422, INVALID_WINDOW_DETAIL)


def actor_in_tenant(db, company_id: int, actor_id: int) -> bool:
    return tenant_query(db, User, company_id).filter(User.id == actor_id).first() is not None


def changed_field_names(keys: Iterable[str], allowed: Mapping[str, str]) -> List[str]:
    """The reviewed LABELS of the ``keys`` that ``allowed`` lists, in ``allowed``'s order, once each.

    Only names ever leave: a key absent from ``allowed`` is dropped, and the label shown is the
    mapping's value, never the raw column.
    """
    present = set(keys)
    labels: List[str] = []
    for key, label in allowed.items():
        if key in present and label not in labels:
            labels.append(label)
    return labels


def _encode_cursor(entry: Dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(
        json.dumps([entry["occurred_at"].isoformat(), entry["_source"], entry["_row_id"]]).encode()
    ).decode()


def run_timeline(
    db,
    company_id: int,
    sources: Sequence[TimelineSource],
    *,
    category: Optional[str],
    actor_id: Optional[int],
    start_at: Optional[datetime],
    end_at: Optional[datetime],
    after: Optional[Cursor],
    limit: int,
    finalize: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
) -> Dict[str, Any]:
    """Run every source past the cursor, merge newest first, and return one page.

    Every source query is ``tenant_query``-scoped to ``company_id``; the caller's ``filters``
    must scope any subselect themselves (the outer tenant filter does not reach into one).
    """
    entries: List[Dict[str, Any]] = []
    for spec in sources:
        if category and spec.category_expr is None and category != spec.category:
            continue
        at = spec.at
        query = tenant_query(db, spec.model, company_id)
        if spec.category_expr is not None:
            query = query.add_columns(spec.category_expr.label("_timeline_category"))
            if category:
                query = query.filter(spec.category_expr == category)
        query = query.filter(at.isnot(None), *spec.filters)
        if actor_id is not None:
            query = query.filter(spec.actor == actor_id)

        def bound(value, at=at):
            stamp = utc(value)
            return stamp if getattr(at.type, "timezone", False) else stamp.replace(tzinfo=None)

        if start_at:
            query = query.filter(at >= bound(start_at))
        if end_at:
            query = query.filter(at <= bound(end_at))
        if after:
            stamp, prefix, row_id = after
            query = query.filter(
                or_(
                    at < bound(stamp),
                    and_(
                        at == bound(stamp),
                        or_(
                            literal(spec.source) < prefix,
                            and_(literal(spec.source) == prefix, spec.model.id < row_id),
                        ),
                    ),
                )
            )
        for result in query.order_by(at.desc(), spec.model.id.desc()).limit(limit + 1).all():
            if spec.category_expr is not None:
                row, row_category = result[0], result[1]
            else:
                row, row_category = result, spec.category
            title, detail, source_label, source_url = spec.render(row)
            entry: Dict[str, Any] = {
                "id": f"{spec.source}:{row.id}",
                "occurred_at": utc(getattr(row, at.key)),
                "category": row_category,
                "evidence": spec.evidence,
                "title": title,
                "detail": detail,
                "actor_id": getattr(row, spec.actor.key) if hasattr(spec.actor, "class_") else None,
                "actor_name": None,
                "source_label": source_label,
                "source_url": source_url,
                "_source": spec.source,
                "_row_id": row.id,
            }
            if spec.annotate is not None:
                entry.update(spec.annotate(row))
            entries.append(entry)

    entries.sort(key=lambda entry: (entry["occurred_at"], entry["_source"], entry["_row_id"]), reverse=True)
    has_next = len(entries) > limit
    entries = entries[:limit]
    actor_ids = {entry["actor_id"] for entry in entries if entry["actor_id"]}
    actors = {row.id: row.full_name for row in tenant_query(db, User, company_id).filter(User.id.in_(actor_ids)).all()}
    next_cursor = _encode_cursor(entries[-1]) if has_next else None
    for entry in entries:
        entry["actor_name"] = actors.get(entry["actor_id"])
        if entry["actor_name"] is None:
            entry["actor_id"] = None
    if finalize is not None:
        finalize(entries)
    for entry in entries:
        for key in [key for key in entry if key.startswith("_")]:
            entry.pop(key)
    return {"items": entries, "next_cursor": next_cursor}
