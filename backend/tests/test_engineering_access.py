"""The Engineering grant predicate and its dependency (migration 140).

Pure unit tests over stand-in users: ``has_engineering_grant`` / ``can_engineer`` from
``app.services.engineering_access`` and ``app.api.deps.require_role_or_engineering``. The
route-level tests (every widened gate, the grant verb, deactivation) live with the endpoints.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.deps import require_role, require_role_or_engineering
from app.models.user import UserRole
from app.services.document_access import sees_restricted_documents
from app.services.engineering_access import can_engineer, has_engineering_grant, passes_by_role, passes_only_by_grant

pytestmark = pytest.mark.unit

HOME = 7
OTHER = 8


def _user(role=UserRole.OPERATOR, *, granted=True, active=True, superuser=False, active_company=HOME, **markers):
    user = SimpleNamespace(
        id=1,
        role=role,
        is_superuser=superuser,
        is_active=active,
        company_id=HOME,
        engineering_authorized=granted,
        _active_company_id=active_company,
        _api_token_id=None,
        _token_scope=None,
    )
    for key, value in markers.items():
        setattr(user, key, value)
    return user


class TestHasEngineeringGrant:
    def test_granted_active_person_in_own_company_passes(self):
        assert has_engineering_grant(_user()) is True

    def test_none_fails(self):
        assert has_engineering_grant(None) is False

    @pytest.mark.parametrize("flag", [False, None, 1, "true"])
    def test_only_exactly_true_counts(self, flag):
        assert has_engineering_grant(_user(granted=flag)) is False

    def test_missing_flag_fails_closed(self):
        user = _user()
        del user.engineering_authorized
        assert has_engineering_grant(user) is False

    def test_inactive_user_fails(self):
        assert has_engineering_grant(_user(active=False)) is False

    def test_full_scope_api_token_of_granted_user_fails(self):
        assert has_engineering_grant(_user(_api_token_id=42, _api_token_scope="full")) is False

    def test_api_scope_marker_fails(self):
        assert has_engineering_grant(_user(_token_scope="api")) is False

    def test_kiosk_badge_token_fails(self):
        assert has_engineering_grant(_user(_token_scope="kiosk")) is False

    def test_other_active_company_fails(self):
        assert has_engineering_grant(_user(active_company=OTHER)) is False

    def test_missing_active_company_fails_closed(self):
        user = _user()
        del user._active_company_id
        assert has_engineering_grant(user) is False


class TestCanEngineer:
    @pytest.mark.parametrize("role", [UserRole.ADMIN, UserRole.MANAGER, UserRole.PLATFORM_ADMIN])
    def test_role_path_without_grant(self, role):
        assert can_engineer(_user(role, granted=False)) is True

    def test_superuser_without_grant(self):
        assert can_engineer(_user(UserRole.VIEWER, granted=False, superuser=True)) is True

    @pytest.mark.parametrize(
        "role", [UserRole.SUPERVISOR, UserRole.QUALITY, UserRole.OPERATOR, UserRole.SHIPPING, UserRole.VIEWER]
    )
    def test_other_roles_need_the_grant(self, role):
        assert can_engineer(_user(role, granted=False)) is False
        assert can_engineer(_user(role)) is True

    def test_granted_token_cannot(self):
        assert can_engineer(_user(_api_token_id=42, _api_token_scope="full")) is False

    def test_none(self):
        assert can_engineer(None) is False


class TestPassesOnlyByGrant:
    """The body-side split ``require_role_or_engineering`` implies: role path first, grant second."""

    DOC_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.QUALITY]

    @pytest.mark.parametrize("role", [UserRole.ADMIN, UserRole.MANAGER, UserRole.QUALITY, UserRole.PLATFORM_ADMIN])
    def test_a_role_holder_passes_by_role_even_when_granted(self, role):
        assert passes_by_role(_user(role), self.DOC_ROLES) is True
        assert passes_only_by_grant(_user(role), self.DOC_ROLES) is False

    def test_a_superuser_passes_by_role(self):
        assert passes_only_by_grant(_user(UserRole.VIEWER, superuser=True), self.DOC_ROLES) is False

    def test_a_granted_operator_passes_only_by_grant(self):
        assert passes_by_role(_user(), self.DOC_ROLES) is False
        assert passes_only_by_grant(_user(), self.DOC_ROLES) is True

    def test_an_ungranted_operator_passes_neither_way(self):
        assert passes_only_by_grant(_user(granted=False), self.DOC_ROLES) is False

    def test_none(self):
        assert passes_by_role(None, self.DOC_ROLES) is False
        assert passes_only_by_grant(None, self.DOC_ROLES) is False


class TestRequireRoleOrEngineering:
    ROLES = [UserRole.ADMIN, UserRole.MANAGER]

    def _check(self, user):
        return require_role_or_engineering(self.ROLES)(current_user=user)

    def test_listed_role_passes(self):
        user = _user(UserRole.MANAGER, granted=False)
        assert self._check(user) is user

    def test_grantee_passes(self):
        user = _user(UserRole.OPERATOR)
        assert self._check(user) is user

    def test_non_grantee_gets_require_roles_403(self):
        with pytest.raises(HTTPException) as widened:
            self._check(_user(UserRole.SUPERVISOR, granted=False))
        with pytest.raises(HTTPException) as plain:
            require_role(self.ROLES)(current_user=_user(UserRole.SUPERVISOR, granted=False))
        assert (widened.value.status_code, widened.value.detail) == (plain.value.status_code, plain.value.detail)
        assert widened.value.status_code == 403
        assert widened.value.detail == "Insufficient permissions"

    def test_grantees_api_token_refused(self):
        with pytest.raises(HTTPException) as exc:
            self._check(_user(UserRole.OPERATOR, _api_token_id=42, _api_token_scope="full"))
        assert exc.value.status_code == 403

    def test_grantee_in_another_company_refused(self):
        with pytest.raises(HTTPException):
            self._check(_user(UserRole.QUALITY, active_company=OTHER))

    @pytest.mark.parametrize("role", [UserRole.PLATFORM_ADMIN])
    def test_platform_admin_passes_like_require_role(self, role):
        user = _user(role, granted=False, active_company=OTHER)
        assert self._check(user) is user

    def test_require_role_is_not_widened(self):
        # The grant widens only the new dependency; require_role itself never reads it.
        with pytest.raises(HTTPException):
            require_role(self.ROLES)(current_user=_user(UserRole.OPERATOR))


class TestGrantDoesNotWidenDocumentVisibility:
    @pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.SHIPPING, UserRole.VIEWER])
    def test_granted_role_without_restricted_access_still_cannot_see_restricted(self, role):
        user = _user(role)
        assert can_engineer(user) is True
        assert sees_restricted_documents(user) is False
