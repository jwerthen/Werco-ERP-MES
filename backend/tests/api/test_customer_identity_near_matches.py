"""Warn-only near matches for customer names and PO numbers.

Grouping identities stay the exact persisted strings. The endpoint never writes.
"""

import pytest

from app.models.customer import Customer
from app.models.work_order import WorkOrder, WorkOrderStatus

URL = "/api/v1/work-orders/customer-identity-near-matches"


def test_near_matches_find_casing_spacing_and_punctuation_drift(
    client, db_session, admin_headers, test_part, admin_user
):
    db_session.add(Customer(company_id=admin_user.company_id, name="ACME Corp", is_deleted=False))
    db_session.add(
        WorkOrder(
            company_id=test_part.company_id,
            part_id=test_part.id,
            work_order_number="NEAR-1",
            customer_name="ACME Corp",
            customer_po="PO-12345",
            status=WorkOrderStatus.DRAFT,
            quantity_ordered=1,
        )
    )
    db_session.commit()

    response = client.get(
        URL,
        headers=admin_headers,
        params={"customer_name": "acme  corp", "customer_po": "po-12345"},
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["customer_matches"] == ["ACME Corp"]
    assert body["po_matches"] == [{"customer_name": "ACME Corp", "customer_po": "PO-12345"}]


def test_exact_persisted_values_are_not_near_matches(client, db_session, admin_headers, test_part):
    db_session.add(
        WorkOrder(
            company_id=test_part.company_id,
            part_id=test_part.id,
            work_order_number="NEAR-EXACT",
            customer_name="ACME Corp",
            customer_po="PO-12345",
            status=WorkOrderStatus.DRAFT,
            quantity_ordered=1,
        )
    )
    db_session.commit()

    response = client.get(
        URL,
        headers=admin_headers,
        params={"customer_name": "ACME Corp", "customer_po": "PO-12345"},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"customer_matches": [], "po_matches": []}


def test_near_matches_are_tenant_scoped(client, db_session, admin_headers, test_part, admin_user):
    other_company_id = admin_user.company_id + 99
    db_session.add(Customer(company_id=other_company_id, name="ACME Corp", is_deleted=False))
    db_session.commit()

    response = client.get(URL, headers=admin_headers, params={"customer_name": "acme corp"})
    assert response.status_code == 200, response.text
    assert response.json()["customer_matches"] == []


def test_near_matches_require_auth(client):
    assert client.get(URL, params={"customer_name": "acme"}).status_code == 401


def test_punctuation_only_po_is_not_a_near_match(client, db_session, admin_headers, test_part):
    db_session.add(
        WorkOrder(
            company_id=test_part.company_id,
            part_id=test_part.id,
            work_order_number="NEAR-PUNCT",
            customer_name="ACME Corp",
            customer_po="---",
            status=WorkOrderStatus.DRAFT,
            quantity_ordered=1,
        )
    )
    db_session.commit()

    response = client.get(
        URL,
        headers=admin_headers,
        params={"customer_name": "ACME Corp", "customer_po": "..."},
    )
    assert response.status_code == 200, response.text
    assert response.json()["po_matches"] == []
