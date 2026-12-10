"""The link from a part to its customer record (``parts.customer_id``, migration 139).

``parts.customer_name`` stays: it is the DISPLAY SNAPSHOT every existing reader uses (travelers,
exports, the wallboard), and on pre-139 rows it is free text with no link at all. ``customer_id``
is the link. The rules, shared by every door that writes a part (``POST``/``PUT /parts``,
``POST``/``PUT /materials``):

* ``customer_id`` must resolve to a LIVE customer of the ACTIVE company -- 404 otherwise, the same
  answer for "missing", "another company's" and "deleted" (invariants 1 and 3). Re-sending a
  part's UNCHANGED link to a customer removed since is not a new choice: it is treated as leaving
  the link alone, so an unrelated edit still saves;
* when it is set, the server writes ``customer_name`` from the customer record. A client
  ``customer_name`` in the same body that disagrees (case-insensitive, whitespace-trimmed) is 422 --
  the server never silently picks one of two contradicting values;
* on an already-linked part, a request that does not touch ``customer_id`` may re-send the stored
  ``customer_name`` unchanged (edit forms send it on every save, and the snapshot may predate a
  customer rename) but may not CHANGE it -- that would make the snapshot name a customer the link
  does not. Unlink first (``customer_id: null``), which keeps the snapshot as free text;
* there is no backfill. :func:`customer_link_candidates` is a read-only report of exact
  name / code matches; linking is the ordinary audited ``PUT``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.customer import Customer
from app.models.part import Part
from app.schemas.part_revision import PartCustomerLinkCandidate

CUSTOMER_NOT_FOUND_DETAIL = "Customer not found"


def _fold(value: Optional[str]) -> str:
    return (value or "").strip().casefold()


def live_customer_or_404(db: Session, company_id: int, customer_id: int) -> Customer:
    """The active company's NON-deleted customer ``customer_id``, else **404**."""
    customer = (
        tenant_query(db, Customer, company_id)
        .filter(Customer.id == customer_id, Customer.is_deleted == False)  # noqa: E712
        .first()
    )
    if customer is None:
        raise HTTPException(status_code=404, detail=CUSTOMER_NOT_FOUND_DETAIL)
    return customer


def _is_live_customer(db: Session, company_id: int, part: Part) -> bool:
    return (
        tenant_query(db, Customer, company_id)
        .filter(Customer.id == part.customer_id, Customer.is_deleted == False)  # noqa: E712
        .first()
        is not None
    )


def _name_conflict_detail(sent: str, customer: Customer) -> str:
    return (
        f"customer_name '{sent.strip()}' does not match the linked customer '{customer.name}'. "
        "The name is written from the customer record: send customer_id alone, or the matching name."
    )


def apply_customer_link(
    db: Session,
    company_id: int,
    data: Dict[str, Any],
    *,
    part: Optional[Part] = None,
) -> None:
    """Validate and normalize the customer fields of a part write, mutating ``data`` in place.

    ``data`` is the create payload (``model_dump()``) when ``part`` is ``None``, else the update
    payload (``model_dump(exclude_unset=True)``) for ``part``. Call BEFORE the first ``setattr`` /
    ``Part(**data)`` so a refusal writes nothing.
    """
    if "customer_id" in data:
        customer_id = data["customer_id"]
        if customer_id is None:
            # Unlink (or a create with no link). The snapshot name stays as free text unless the
            # caller sent one.
            return
        if part is not None and int(customer_id) == part.customer_id and not _is_live_customer(db, company_id, part):
            # The unchanged link of a part whose customer has since been removed. Re-stating it is
            # not a choice of that customer, so it must not fail an unrelated edit with a 404; it
            # is dropped and the request is judged as one that leaves the link alone. Choosing a
            # removed customer for a NEW link still 404s below.
            data.pop("customer_id")
            return apply_customer_link(db, company_id, data, part=part)
        customer = live_customer_or_404(db, company_id, int(customer_id))
        sent_name = data.get("customer_name")
        if sent_name is not None and sent_name.strip() and _fold(sent_name) != _fold(customer.name):
            raise HTTPException(status_code=422, detail=_name_conflict_detail(sent_name, customer))
        data["customer_id"] = customer.id
        data["customer_name"] = customer.name
        return

    # No change to the link. On a linked part the snapshot may only be re-sent unchanged.
    if part is not None and part.customer_id is not None and "customer_name" in data:
        sent_name = data["customer_name"]
        if _fold(sent_name) == _fold(part.customer_name):
            data.pop("customer_name")
            return
        raise HTTPException(
            status_code=422,
            detail=(
                "This part is linked to a customer record, so its customer name comes from that record. "
                "Change the linked customer (customer_id), or unlink it (customer_id: null) first."
            ),
        )


def customer_link_candidates(db: Session, company_id: int) -> List[PartCustomerLinkCandidate]:
    """Proposed links: every live, UNLINKED part of the active company whose free-text
    ``customer_name`` equals a live customer's ``name`` or ``code`` exactly, ignoring case and
    surrounding whitespace. Pure read -- writes nothing, links nothing.

    A part can appear more than once when its text matches one customer's name and another's
    code; the report shows both and leaves the choice to a person.
    """
    part_key = func.lower(func.trim(Part.customer_name))
    rows = (
        db.query(Part, Customer)
        .join(
            Customer,
            or_(
                func.lower(func.trim(Customer.name)) == part_key,
                func.lower(func.trim(Customer.code)) == part_key,
            ),
        )
        .filter(
            Part.company_id == company_id,
            Customer.company_id == company_id,
            Part.is_deleted == False,  # noqa: E712
            Customer.is_deleted == False,  # noqa: E712
            Part.customer_id.is_(None),
            Part.customer_name.isnot(None),
            func.trim(Part.customer_name) != "",
        )
        .order_by(Part.part_number, Customer.name)
        .all()
    )
    candidates: List[PartCustomerLinkCandidate] = []
    for part, customer in rows:
        matched_on = "name" if _fold(part.customer_name) == _fold(customer.name) else "code"
        candidates.append(
            PartCustomerLinkCandidate(
                part_id=part.id,
                part_number=part.part_number or "",
                part_name=part.name or "",
                part_customer_name=part.customer_name or "",
                customer_id=customer.id,
                customer_name=customer.name,
                customer_code=customer.code,
                matched_on=matched_on,
            )
        )
    return candidates
