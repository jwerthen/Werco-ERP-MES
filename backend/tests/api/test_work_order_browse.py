from datetime import date, timedelta

import pytest
from sqlalchemy import event

from app.models.company import Company
from app.models.part import Part
from app.models.role_permission import RolePermission
from app.models.work_order import WorkOrder, WorkOrderStatus, WorkOrderType
from app.models.work_order_blocker import WorkOrderBlocker, WorkOrderBlockerStatus
from app.services.work_order_browse_service import browse_work_orders

URL = '/api/v1/work-orders/browse'


def add(db, part, number, **kw):
    row = WorkOrder(
        company_id=part.company_id,
        part_id=part.id,
        work_order_number=number,
        status=WorkOrderStatus.RELEASED,
        priority=3,
        quantity_ordered=10,
        **kw,
    )
    db.add(row)
    return row


def nest(db, company_id, number, **kw):
    """A standalone nest package: part-less, which the CHECK allows only for laser_cutting."""
    row = WorkOrder(
        company_id=company_id,
        part_id=None,
        work_order_number=number,
        work_order_type=WorkOrderType.LASER_CUTTING.value,
        status=WorkOrderStatus.RELEASED,
        priority=3,
        quantity_ordered=1,
        **kw,
    )
    db.add(row)
    return row


def test_bounded_stable_pages_exact_totals_and_group_counts(client, db_session, admin_headers, test_part):
    for i in range(123):
        add(
            db_session,
            test_part,
            f'BROWSE-{i:03}',
            customer_name='Acme' if i < 75 else 'Beta',
            due_date=date(2026, 1, 1),
        )
    db_session.commit()
    pages = [
        client.get(URL, headers=admin_headers, params={'skip': skip, 'limit': 50, 'group': 'customer'}).json()
        for skip in [0, 50, 100]
    ]
    assert [len(p['items']) for p in pages] == [50, 50, 23]
    assert all(p['total'] == 123 for p in pages)
    assert len({row['id'] for p in pages for row in p['items']}) == 123
    assert pages[0]['group_totals'] == {'Acme': 75}
    assert pages[1]['group_totals'] == {'Acme': 75, 'Beta': 48}
    assert pages[-1]['has_next'] is False
    filtered = client.get(
        URL,
        headers=admin_headers,
        params={'customer': 'Beta', 'sort': 'work_order_number', 'direction': 'desc', 'limit': 5},
    ).json()
    assert filtered['total'] == 48
    assert filtered['items'][0]['work_order_number'] == 'BROWSE-122'
    assert filtered['customers'] == ['Acme', 'Beta']


def test_filters_terminal_deleted_cots_scope_and_tenant(db_session, test_part):
    today = date(2026, 9, 7)
    late = add(db_session, test_part, 'LATE', customer_name='Acme', due_date=today - timedelta(days=1))
    due = add(db_session, test_part, 'DUE', due_date=today)
    complete = add(db_session, test_part, 'COMPLETE', due_date=today)
    complete.status = WorkOrderStatus.COMPLETE
    deleted = add(db_session, test_part, 'DELETED', due_date=today)
    deleted.is_deleted = True
    bought = Part(
        company_id=test_part.company_id,
        part_number='COTS',
        name='Bought part',
        part_type='purchased',
        unit_of_measure='each',
    )
    db_session.add(bought)
    db_session.flush()
    add(db_session, bought, 'BOUGHT', due_date=today)
    db_session.add(Company(id=2, name='Other', slug='browse-other', is_active=True))
    db_session.flush()
    other = Part(company_id=2, part_number='OTHER', name='Other part', part_type='manufactured', unit_of_measure='each')
    db_session.add(other)
    db_session.flush()
    add(db_session, other, 'OTHER', due_date=today)
    db_session.commit()
    result = browse_work_orders(db_session, test_part.company_id, today=today)
    assert {r.id for r in result['items']} == {late.id, due.id}
    assert result['stats'] == {'overdue': 1, 'in_progress': 0, 'due_today': 1, 'on_hold': 0}
    assert browse_work_orders(db_session, test_part.company_id, today=today, scope='overdue')['total'] == 1
    assert browse_work_orders(db_session, test_part.company_id, today=today, hide_cots=False)['total'] == 3
    assert (
        browse_work_orders(db_session, test_part.company_id, today=today, status=WorkOrderStatus.COMPLETE)['total'] == 1
    )


def test_literal_search_and_deleted_last_page_clamp(client, db_session, admin_headers, test_part):
    add(db_session, test_part, '100%_MATCH', unit_number='UNIT-LINK')
    add(db_session, test_part, '100OTHER')
    db_session.commit()
    assert client.get(URL, headers=admin_headers, params={'search': '%_'}).json()['total'] == 1
    response = client.get(URL, headers=admin_headers, params={'search': 'UNIT-LINK', 'skip': 100}).json()
    assert response['skip'] == 0 and response['total'] == 1


@pytest.mark.parametrize(
    'params',
    [
        {'limit': 101},
        {'sort': 'notes'},
        {'direction': 'random'},
        {'group': 'customer_name'},
        {'skip': -1},
        {'work_order_type': 'bogus'},
    ],
)
def test_reject_unbounded_or_unknown_query(client, admin_headers, params):
    assert client.get(URL, headers=admin_headers, params=params).status_code == 422


def test_permission_revocation_and_read_does_not_write(client, db_session, manager_headers, test_user, test_part):
    add(db_session, test_part, 'READ-ONLY')
    db_session.commit()
    statements = []

    def capture(_conn, _cursor, statement, *_):
        statements.append(statement)

    event.listen(db_session.bind, 'before_cursor_execute', capture)
    try:
        assert client.get(URL, headers=manager_headers).status_code == 200
    finally:
        event.remove(db_session.bind, 'before_cursor_execute', capture)
    assert not any(s.lstrip().upper().startswith(('UPDATE ', 'INSERT ', 'DELETE ')) for s in statements)
    db_session.add(RolePermission(company_id=test_user.company_id, role=test_user.role, permissions=[]))
    db_session.commit()
    assert client.get(URL, headers=manager_headers).status_code == 403


@pytest.mark.api
@pytest.mark.requires_db
def test_type_filter_narrows_rows_and_customers_but_never_its_own_counts(client, db_session, admin_headers, test_part):
    parent = add(db_session, test_part, 'PROD-PARENT', customer_name='Acme')
    add(db_session, test_part, 'PROD-BETA', customer_name='Beta')
    add(db_session, test_part, 'PROD-NOCUST')
    db_session.flush()
    nest(db_session, test_part.company_id, 'NEST-STANDALONE', customer_name='Gamma')
    add(
        db_session,
        test_part,
        'NEST-CHILD',
        customer_name='Acme',
        work_order_type=WorkOrderType.LASER_CUTTING.value,
        parent_work_order_id=parent.id,
    )
    nest(db_session, test_part.company_id, 'NEST-DELETED', customer_name='Deleted Co', is_deleted=True)
    db_session.add(Company(id=2, name='Other', slug='browse-type-other', is_active=True))
    db_session.flush()
    foreign = nest(db_session, 2, 'NEST-OTHER-TENANT', customer_name='Other Tenant Co')
    db_session.commit()

    def browse(**params):
        response = client.get(URL, headers=admin_headers, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    nests = browse(work_order_type='laser_cutting')
    rows = {row['work_order_number']: row for row in nests['items']}
    assert set(rows) == {'NEST-STANDALONE', 'NEST-CHILD'} and nests['total'] == 2
    assert rows['NEST-STANDALONE']['part_id'] is None
    assert rows['NEST-CHILD']['part_id'] == test_part.id
    assert rows['NEST-CHILD']['parent_work_order_id'] == parent.id
    assert {row['work_order_type'] for row in nests['items']} == {'laser_cutting'}
    assert foreign.id not in {row['id'] for row in nests['items']}
    assert nests['customers'] == ['Acme', 'Gamma']
    assert browse(work_order_type='laser_cutting', group='part')['group_totals'] == {
        'Nest Packages': 1,
        test_part.part_number: 1,
    }
    production = browse(work_order_type='production')
    assert {row['work_order_number'] for row in production['items']} == {'PROD-PARENT', 'PROD-BETA', 'PROD-NOCUST'}
    assert production['total'] == 3 and production['customers'] == ['Acme', 'Beta']
    everything = browse()
    assert everything['total'] == 5 and everything['customers'] == ['Acme', 'Beta', 'Gamma']
    # The type filter is excluded from its own facet, so all three views agree; the
    # deleted nest and the other tenant's nest are counted by none of them.
    expected = {'production': 3, 'laser_cutting': 2}
    assert nests['type_counts'] == production['type_counts'] == everything['type_counts'] == expected


@pytest.mark.integration
@pytest.mark.requires_db
def test_type_counts_honor_every_other_filter_and_zero_fill(db_session, test_part):
    today = date(2026, 9, 7)
    company_id = test_part.company_id
    parent = add(db_session, test_part, 'P-ACME', customer_name='Acme')
    add(db_session, test_part, 'P-BETA', customer_name='Beta')
    add(db_session, test_part, 'P-DONE', customer_name='Acme').status = WorkOrderStatus.COMPLETE
    bought = Part(
        company_id=company_id, part_number='COTS-T', name='Bought part', part_type='purchased', unit_of_measure='each'
    )
    db_session.add(bought)
    db_session.flush()
    add(db_session, bought, 'P-COTS', customer_name='Acme')
    nest(db_session, company_id, 'N-ACME', customer_name='Acme', due_date=today - timedelta(days=1))
    add(
        db_session,
        test_part,
        'N-CHILD',
        customer_name='Beta',
        work_order_type=WorkOrderType.LASER_CUTTING.value,
        parent_work_order_id=parent.id,
    )
    nest(db_session, company_id, 'N-UNIT', unit_number='UNIT-TYPECOUNT')
    nest(db_session, company_id, 'N-DONE', customer_name='Acme').status = WorkOrderStatus.COMPLETE
    db_session.commit()

    def browse(**filters):
        return browse_work_orders(db_session, company_id, today=today, **filters)

    def counts(**filters):
        return browse(**filters)['type_counts']

    assert counts() == {'production': 2, 'laser_cutting': 3}
    assert counts(work_order_type=WorkOrderType.PRODUCTION) == {'production': 2, 'laser_cutting': 3}
    assert counts(work_order_type='laser_cutting') == {'production': 2, 'laser_cutting': 3}
    assert {row.work_order_number for row in browse(work_order_type=WorkOrderType.LASER_CUTTING)['items']} == {
        'N-ACME',
        'N-CHILD',
        'N-UNIT',
    }
    assert {row.work_order_number for row in browse(work_order_type='production')['items']} == {'P-ACME', 'P-BETA'}
    assert counts(hide_cots=False) == {'production': 3, 'laser_cutting': 3}
    assert counts(customer='Acme') == {'production': 1, 'laser_cutting': 1}
    beta_nests = browse(customer='Beta', work_order_type='laser_cutting')
    assert beta_nests['total'] == 1 and beta_nests['type_counts'] == {'production': 1, 'laser_cutting': 1}
    assert counts(status=WorkOrderStatus.COMPLETE) == {'production': 1, 'laser_cutting': 1}
    assert counts(search='typecount') == {'production': 0, 'laser_cutting': 1}
    assert counts(scope='overdue') == {'production': 0, 'laser_cutting': 1}
    assert counts(search='no-such-row') == {'production': 0, 'laser_cutting': 0}


def block(db, wo, status=WorkOrderBlockerStatus.OPEN, company_id=None):
    row = WorkOrderBlocker(
        company_id=company_id if company_id is not None else wo.company_id,
        work_order_id=wo.id,
        status=status.value,
        title='Blocked',
    )
    db.add(row)
    return row


def held_or_blocked(client, headers, **params):
    body = client.get(
        URL, headers=headers, params={'scope': 'held_or_blocked', 'hide_cots': False, 'limit': 100, **params}
    )
    assert body.status_code == 200, body.text
    return body.json()


def test_held_or_blocked_counts_each_work_order_once(client, db_session, admin_headers, test_part):
    held = add(db_session, test_part, 'HELD-ONLY')
    held.status = WorkOrderStatus.ON_HOLD
    blocked = add(db_session, test_part, 'BLOCKED-ONLY')
    both = add(db_session, test_part, 'HELD-AND-BLOCKED')
    both.status = WorkOrderStatus.ON_HOLD
    two = add(db_session, test_part, 'TWO-BLOCKERS')
    acknowledged = add(db_session, test_part, 'ACKNOWLEDGED')
    add(db_session, test_part, 'CLEAR')
    db_session.flush()
    block(db_session, blocked)
    block(db_session, both)
    block(db_session, two)
    block(db_session, two, status=WorkOrderBlockerStatus.ACKNOWLEDGED)
    block(db_session, acknowledged, status=WorkOrderBlockerStatus.ACKNOWLEDGED)
    db_session.commit()

    body = held_or_blocked(client, admin_headers)
    numbers = [row['work_order_number'] for row in body['items']]
    assert sorted(numbers) == sorted(['HELD-ONLY', 'BLOCKED-ONLY', 'HELD-AND-BLOCKED', 'TWO-BLOCKERS', 'ACKNOWLEDGED'])
    assert len(numbers) == len(set(numbers))
    # The total the dashboard tile shows is the row count, and the split adds back up to it.
    assert body['total'] == len(body['items']) == 5
    assert body['stats']['on_hold'] == 2
    # One row is fetched by the tile; the total still counts every work order once.
    assert held_or_blocked(client, admin_headers, limit=1)['total'] == 5


def test_held_or_blocked_excludes_resolved_terminal_and_deleted(client, db_session, admin_headers, test_part):
    resolved = add(db_session, test_part, 'RESOLVED')
    dismissed = add(db_session, test_part, 'DISMISSED')
    complete = add(db_session, test_part, 'COMPLETE-BLOCKED')
    complete.status = WorkOrderStatus.COMPLETE
    cancelled_held = add(db_session, test_part, 'CANCELLED')
    cancelled_held.status = WorkOrderStatus.CANCELLED
    deleted_held = add(db_session, test_part, 'DELETED-HELD')
    deleted_held.status = WorkOrderStatus.ON_HOLD
    deleted_held.is_deleted = True
    deleted_blocked = add(db_session, test_part, 'DELETED-BLOCKED')
    deleted_blocked.is_deleted = True
    live = add(db_session, test_part, 'LIVE-BLOCKED')
    db_session.flush()
    block(db_session, resolved, status=WorkOrderBlockerStatus.RESOLVED)
    block(db_session, dismissed, status=WorkOrderBlockerStatus.DISMISSED)
    block(db_session, complete)
    block(db_session, cancelled_held)
    block(db_session, deleted_blocked)
    block(db_session, live)
    db_session.commit()

    body = held_or_blocked(client, admin_headers)
    assert [row['work_order_number'] for row in body['items']] == ['LIVE-BLOCKED']
    assert body['total'] == 1
    assert body['stats']['on_hold'] == 0
    # An explicit terminal status cannot widen the scope back to finished work.
    assert held_or_blocked(client, admin_headers, status='complete')['total'] == 0


def test_held_or_blocked_composes_with_other_filters(client, db_session, admin_headers, test_part):
    acme = add(db_session, test_part, 'ACME-HELD', customer_name='Acme')
    acme.status = WorkOrderStatus.ON_HOLD
    beta = add(db_session, test_part, 'BETA-BLOCKED', customer_name='Beta')
    add(db_session, test_part, 'ACME-CLEAR', customer_name='Acme')
    bought = Part(
        company_id=test_part.company_id,
        part_number='COTS-HB',
        name='Bought part',
        part_type='purchased',
        unit_of_measure='each',
    )
    db_session.add(bought)
    db_session.flush()
    cots = add(db_session, bought, 'COTS-HELD')
    cots.status = WorkOrderStatus.ON_HOLD
    block(db_session, beta)
    db_session.commit()

    assert held_or_blocked(client, admin_headers)['total'] == 3
    # The list's default hides COTS; the dashboard link passes cots=1 (hide_cots=false).
    assert held_or_blocked(client, admin_headers, hide_cots=True)['total'] == 2
    assert [r['work_order_number'] for r in held_or_blocked(client, admin_headers, customer='Acme')['items']] == [
        'ACME-HELD'
    ]
    assert held_or_blocked(client, admin_headers, status='on_hold')['total'] == 2
    assert held_or_blocked(client, admin_headers, status='released')['total'] == 1


def test_held_or_blocked_is_tenant_scoped_both_ways(client, db_session, admin_headers, test_part):
    db_session.add(Company(id=2, name='Other', slug='held-blocked-other', is_active=True))
    db_session.flush()
    other_part = Part(
        company_id=2, part_number='OTHER-HB', name='Other part', part_type='manufactured', unit_of_measure='each'
    )
    db_session.add(other_part)
    db_session.flush()
    other_held = add(db_session, other_part, 'OTHER-HELD')
    other_held.status = WorkOrderStatus.ON_HOLD
    other_blocked = add(db_session, other_part, 'OTHER-BLOCKED')
    mine = add(db_session, test_part, 'MINE-CLEAR')
    db_session.flush()
    block(db_session, other_blocked)
    # A blocker carrying ANOTHER company's id that points at this company's work order: the
    # blocker read is scoped to the active company, so it must not pull MINE-CLEAR in.
    block(db_session, mine, company_id=2)
    db_session.commit()

    body = held_or_blocked(client, admin_headers)
    assert body['items'] == []
    assert body['total'] == 0
    assert body['stats']['on_hold'] == 0


def test_customer_po_group_keeps_blank_keys_last_and_blocks_together(client, db_session, admin_headers, test_part):
    rows = [
        add(db_session, test_part, 'Z-BETA-2', customer_name='Beta', customer_po='PO-2'),
        add(db_session, test_part, 'A-ACME-2', customer_name='Acme', customer_po='PO-2'),
        add(db_session, test_part, 'A-ACME-1', customer_name='Acme', customer_po='PO-1'),
        add(db_session, test_part, 'A-ACME-NONE', customer_name='Acme', customer_po='  '),
        add(db_session, test_part, 'A-ACME-SPACE', customer_name='Acme', customer_po='PO-1 '),
        add(db_session, test_part, 'NO-CUST', customer_name=None, customer_po='PO-X'),
        add(db_session, test_part, 'BLANK-CUST', customer_name='', customer_po=None),
    ]
    rows[0].priority = 1
    rows[1].priority = 1
    rows[2].priority = 5
    rows[3].priority = 1
    rows[4].priority = 1
    rows[5].priority = 1
    rows[6].priority = 1
    db_session.commit()

    body = client.get(
        URL,
        headers=admin_headers,
        params={'group': 'customer_po', 'sort': 'priority', 'direction': 'asc', 'limit': 50},
    ).json()
    numbers = [row['work_order_number'] for row in body['items']]
    assert numbers == ['A-ACME-1', 'A-ACME-SPACE', 'A-ACME-2', 'A-ACME-NONE', 'Z-BETA-2', 'NO-CUST', 'BLANK-CUST']
    assert body['group_totals'] == {'Acme': 4, 'Beta': 1, 'No Customer': 2}

    desc = client.get(
        URL,
        headers=admin_headers,
        params={'group': 'customer_po', 'sort': 'customer', 'direction': 'desc', 'limit': 50},
    ).json()
    assert [row['customer_name'] or '' for row in desc['items']] == ['Beta', 'Acme', 'Acme', 'Acme', 'Acme', '', '']
