"""First-day checklist progress is self-scoped, tenant-isolated, and role-catalogued."""

import pytest
from fastapi import status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Query

from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.company import Company
from app.models.first_day_checklist import FirstDayChecklist
from app.models.user import User, UserRole
from app.services.first_day_checklist_service import (
    STALE_VERSION_DETAIL,
    UNKNOWN_ITEM_DETAIL,
    FirstDayChecklistService,
    _normalize_completed,
    catalog_for_role,
)
from tests.api.kiosk_test_helpers import COMPANY_A, bearer, make_user

pytestmark = pytest.mark.api

URL = '/api/v1/first-day-checklist'
KIOSK_URL = '/api/v1/shop-floor/first-shift-checklist'
RESOURCE = 'first_day_checklist'


def save(client, headers, *, version=0, company=1, completed=None, dismissed=False):
    return client.put(
        URL,
        headers=headers,
        json={
            'expected_company_id': company,
            'expected_version': version,
            'completed_item_ids': completed or [],
            'dismissed': dismissed,
        },
    )


def test_get_without_a_row_returns_the_role_catalog_and_never_writes(client, auth_headers, db_session):
    assert client.get(URL).status_code == 401
    response = client.get(URL, headers=auth_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['available'] is True
    assert body['title'] == 'Your First Day'
    assert body['version'] == 0
    assert body['dismissed'] is False
    assert {item['id'] for item in body['items']} >= {'read-getting-started', 'open-action-inbox'}
    assert db_session.query(FirstDayChecklist).count() == 0


def test_operator_catalog_is_first_shift(client, operator_headers):
    body = client.get(URL, headers=operator_headers).json()
    assert body['title'] == 'Your First Shift'
    assert any(item['href'] == '/shop-floor/operations?kiosk=1' for item in body['items'])


def test_supervisor_has_no_checklist(client, db_session):
    supervisor = make_user(db_session, company_id=COMPANY_A, role=UserRole.SUPERVISOR)
    token = create_access_token(subject=supervisor.id, company_id=COMPANY_A)
    body = client.get(URL, headers=bearer(token)).json()
    assert body['available'] is False
    assert body['items'] == []


def test_save_compare_versions_and_required_audit(client, auth_headers, test_user, db_session):
    first = save(client, auth_headers, completed=['read-getting-started'])
    assert first.status_code == 200, first.text
    body = first.json()
    assert body['version'] == 1
    assert next(item for item in body['items'] if item['id'] == 'read-getting-started')['completed'] is True
    row = db_session.query(FirstDayChecklist).one()
    assert row.user_id == test_user.id and row.company_id == 1

    stale = save(client, auth_headers, version=0, completed=['read-getting-started'])
    assert stale.status_code == 409 and stale.json()['detail'] == STALE_VERSION_DETAIL

    unknown = save(client, auth_headers, version=1, completed=['not-a-real-item'])
    assert unknown.status_code == 422 and unknown.json()['detail'] == UNKNOWN_ITEM_DETAIL

    dismissed = save(client, auth_headers, version=1, completed=['read-getting-started'], dismissed=True)
    assert dismissed.status_code == 200 and dismissed.json()['dismissed'] is True
    trail = db_session.query(AuditLog).filter_by(resource_type=RESOURCE).order_by(AuditLog.id).all()
    assert [entry.action for entry in trail] == ['CREATE', 'UPDATE']


def test_progress_is_isolated_per_user_and_company(client, auth_headers, operator_headers, db_session):
    assert save(client, auth_headers, completed=['read-getting-started']).status_code == 200
    operator_body = client.get(URL, headers=operator_headers).json()
    assert operator_body['version'] == 0
    assert all(item['completed'] is False for item in operator_body['items'])

    other = Company(name='Other Co', slug='other-fd', is_active=True)
    db_session.add(other)
    db_session.flush()
    foreign = User(
        company_id=other.id,
        email='other-admin@example.test',
        employee_id='OTH1',
        hashed_password='x',
        first_name='Other',
        last_name='Admin',
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(foreign)
    db_session.commit()
    token = create_access_token(subject=foreign.id, company_id=other.id)
    foreign_body = client.get(URL, headers=bearer(token)).json()
    assert foreign_body['company_id'] == other.id
    assert foreign_body['version'] == 0
    assert db_session.query(FirstDayChecklist).count() == 1


def test_kiosk_alias_is_reachable_for_a_kiosk_scoped_operator(client, db_session):
    operator = make_user(db_session, company_id=COMPANY_A, role=UserRole.OPERATOR)
    token = create_access_token(subject=operator.id, company_id=COMPANY_A, scope='kiosk')
    headers = bearer(token)
    fenced = client.get(URL, headers=headers)
    assert fenced.status_code == status.HTTP_403_FORBIDDEN
    read = client.get(KIOSK_URL, headers=headers)
    assert read.status_code == 200, read.text
    assert read.json()['title'] == 'Your First Shift'
    saved = client.put(
        KIOSK_URL,
        headers=headers,
        json={
            'expected_company_id': COMPANY_A,
            'expected_version': 0,
            'completed_item_ids': ['read-operator-guide'],
            'dismissed': False,
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()['version'] == 1


def test_quality_and_shipping_catalogs(client, db_session):
    quality = make_user(db_session, company_id=COMPANY_A, role=UserRole.QUALITY)
    shipping = make_user(db_session, company_id=COMPANY_A, role=UserRole.SHIPPING)
    quality_body = client.get(URL, headers=bearer(create_access_token(subject=quality.id, company_id=COMPANY_A))).json()
    shipping_body = client.get(
        URL, headers=bearer(create_access_token(subject=shipping.id, company_id=COMPANY_A))
    ).json()
    assert quality_body['title'] == 'Your First Day'
    assert any(item['href'] == '/quality?tab=ncr' for item in quality_body['items'])
    assert shipping_body['title'] == 'Your First Day'
    assert any(item['href'] == '/shipping' for item in shipping_body['items'])


def test_company_mismatch_is_409_and_writes_nothing(client, auth_headers, db_session):
    response = save(client, auth_headers, company=999, completed=['read-getting-started'])
    assert response.status_code == 409
    assert db_session.query(FirstDayChecklist).count() == 0


def test_a_real_api_token_reads_but_cannot_save(client, admin_headers, auth_headers, test_user, db_session):
    issued = client.post(
        '/api/v1/api-tokens/', json={'user_id': test_user.id, 'label': 'checklist probe'}, headers=admin_headers
    )
    assert issued.status_code == 201, issued.text
    headers = {'Authorization': f"Bearer {issued.json()['token']}", 'X-Requested-With': 'XMLHttpRequest'}
    response = client.get(URL, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()['can_edit'] is False
    refused = save(client, headers, completed=['read-getting-started'])
    assert refused.status_code == 403
    assert db_session.query(FirstDayChecklist).count() == 0


def test_empty_role_has_no_catalog_and_non_list_progress_is_dropped():
    assert catalog_for_role(None) is None
    assert catalog_for_role('') is None
    assert _normalize_completed('read-getting-started', ['read-getting-started']) == []
    assert _normalize_completed({'read-getting-started': True}, ['read-getting-started']) == []


def test_supervisor_save_is_404_and_writes_nothing(client, db_session):
    supervisor = make_user(db_session, company_id=COMPANY_A, role=UserRole.SUPERVISOR)
    token = create_access_token(subject=supervisor.id, company_id=COMPANY_A)
    response = save(client, bearer(token), completed=['read-getting-started'])
    assert response.status_code == 404
    assert response.json()['detail'] == 'No first-day checklist for this role.'
    assert db_session.query(FirstDayChecklist).count() == 0


def test_identical_save_keeps_version_and_writes_no_second_audit(client, auth_headers, db_session):
    first = save(client, auth_headers, completed=['read-getting-started'])
    assert first.status_code == 200, first.text
    again = save(client, auth_headers, version=1, completed=['read-getting-started'])
    assert again.status_code == 200, again.text
    assert again.json()['version'] == 1
    assert db_session.query(FirstDayChecklist).one().version == 1
    trail = db_session.query(AuditLog).filter_by(resource_type=RESOURCE).all()
    assert [entry.action for entry in trail] == ['CREATE']


def test_cas_update_that_matches_no_row_is_409(client, auth_headers, db_session, monkeypatch):
    first = save(client, auth_headers, completed=['read-getting-started'])
    assert first.status_code == 200, first.text
    real_update = Query.update

    def lost_race(self, *args, **kwargs):
        descriptions = self.column_descriptions or []
        entity = descriptions[0].get('entity') if descriptions else None
        if entity is FirstDayChecklist:
            return 0
        return real_update(self, *args, **kwargs)

    monkeypatch.setattr(Query, 'update', lost_race)
    stale = save(client, auth_headers, version=1, completed=['open-action-inbox'])
    assert stale.status_code == 409 and stale.json()['detail'] == STALE_VERSION_DETAIL
    db_session.expire_all()
    row = db_session.query(FirstDayChecklist).one()
    assert row.version == 1
    assert row.completed_item_ids == ['read-getting-started']


def test_integrity_error_on_save_is_409_and_writes_nothing(client, auth_headers, db_session, monkeypatch):
    def collide(self, command, audit):
        raise IntegrityError('INSERT INTO first_day_checklists ...', {}, Exception('unique'))

    monkeypatch.setattr(FirstDayChecklistService, 'save', collide)
    response = save(client, auth_headers, completed=['read-getting-started'])
    assert response.status_code == 409 and response.json()['detail'] == STALE_VERSION_DETAIL
    assert db_session.query(FirstDayChecklist).count() == 0


def test_unexpected_save_error_rolls_back_and_reraises(client, auth_headers, db_session, monkeypatch):
    def boom(self, command, audit):
        raise RuntimeError('checklist write failed')

    monkeypatch.setattr(FirstDayChecklistService, 'save', boom)
    with pytest.raises(RuntimeError, match='checklist write failed'):
        save(client, auth_headers, completed=['read-getting-started'])
    assert db_session.query(FirstDayChecklist).count() == 0
