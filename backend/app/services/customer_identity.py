"""Near-match detection for customer names and PO numbers.

Grouping identities stay the exact persisted strings. This module only *finds*
casing / spacing / punctuation drift so the UI can warn and suggest; it never
rewrites a stored customer or PO value.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from app.models.customer import Customer
from app.models.work_order import WorkOrder

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalize_identity(value: Optional[str]) -> str:
    """Casefold and drop spacing/punctuation so ``ACME Corp`` and ``acme  corp`` meet."""
    if not value:
        return ""
    return _NON_ALNUM.sub("", value.casefold())


def _near_matches(typed: str, candidates: Iterable[str]) -> list[str]:
    needle = typed.strip()
    key = normalize_identity(needle)
    if not needle or not key:
        return []
    seen: set[str] = set()
    matches: list[str] = []
    for raw in candidates:
        persisted = (raw or "").strip()
        if not persisted or persisted == needle:
            continue
        if normalize_identity(persisted) != key:
            continue
        if persisted in seen:
            continue
        seen.add(persisted)
        matches.append(persisted)
    matches.sort(key=lambda item: (item.casefold(), item))
    return matches


def customer_identity_near_matches(
    db: Session,
    company_id: int,
    *,
    customer_name: Optional[str] = None,
    customer_po: Optional[str] = None,
) -> dict:
    """Tenant-scoped near matches for a typed customer name and/or PO number.

    Exact persisted values are omitted: those are already the grouping identity.
    Soft-deleted customers are excluded. Work-order snapshots still contribute
    names and POs so a job whose customer row was never created still groups.
    """
    customer_matches: list[str] = []
    po_matches: list[dict] = []

    typed_customer = (customer_name or "").strip()
    typed_po = (customer_po or "").strip()

    if typed_customer:
        names = [
            row[0]
            for row in db.query(Customer.name)
            .filter(
                Customer.company_id == company_id,
                Customer.is_deleted == False,  # noqa: E712
                Customer.name.isnot(None),
            )
            .all()
        ]
        names.extend(
            row[0]
            for row in db.query(WorkOrder.customer_name)
            .filter(
                WorkOrder.company_id == company_id,
                WorkOrder.is_deleted == False,  # noqa: E712
                WorkOrder.customer_name.isnot(None),
            )
            .distinct()
            .all()
        )
        customer_matches = _near_matches(typed_customer, names)

    if typed_po:
        query = db.query(WorkOrder.customer_name, WorkOrder.customer_po).filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
            WorkOrder.customer_po.isnot(None),
        )
        if typed_customer:
            # Prefer POs already used with this customer identity, including a
            # near-matched persisted name, so the suggestion stays on the same
            # customer group. Unmatched typed names still search the company.
            scoped_names = {typed_customer, *customer_matches}
            query = query.filter(WorkOrder.customer_name.in_(scoped_names))
        typed_po_key = normalize_identity(typed_po)
        if not typed_po_key:
            return {"customer_matches": customer_matches, "po_matches": []}
        seen: set[tuple[Optional[str], str]] = set()
        for name, po in query.distinct().all():
            persisted_po = (po or "").strip()
            if not persisted_po or persisted_po == typed_po:
                continue
            persisted_key = normalize_identity(persisted_po)
            if not persisted_key or persisted_key != typed_po_key:
                continue
            key = (name, persisted_po)
            if key in seen:
                continue
            seen.add(key)
            po_matches.append({"customer_name": name, "customer_po": persisted_po})
        po_matches.sort(key=lambda item: ((item["customer_name"] or "").casefold(), item["customer_po"]))

    return {"customer_matches": customer_matches, "po_matches": po_matches}
