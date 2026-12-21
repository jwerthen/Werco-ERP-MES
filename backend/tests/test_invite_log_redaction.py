"""The raw hire-invite token must not appear in request logs."""

import logging

from fastapi.testclient import TestClient

from app.core.logging import configure_logging
from app.core.observability import redact_invite_secret
from app.middleware.logging_middleware import (
    InviteSecretAccessLogFilter,
    install_invite_access_log_redaction,
    redact_logged_path,
)


def test_redact_logged_path_hides_the_invite_secret():
    secret = "super-secret-token_value"
    preview = f"/api/v1/auth/invites/{secret}"
    accept = f"/api/v1/auth/invites/{secret}/accept"
    assert redact_logged_path(preview) == "/api/v1/auth/invites/[REDACTED]"
    assert redact_logged_path(accept) == "/api/v1/auth/invites/[REDACTED]/accept"
    assert secret not in redact_logged_path(preview)
    assert secret not in redact_logged_path(accept)
    assert redact_logged_path("/api/v1/users/me") == "/api/v1/users/me"


def test_redact_logged_path_hides_a_mixed_case_invite_secret():
    secret = "super-secret-token_value"
    preview = f"/api/v1/Auth/Invites/{secret}"
    accept = f"/api/v1/AUTH/INVITES/{secret}/Accept"
    assert redact_logged_path(preview) == "/api/v1/Auth/Invites/[REDACTED]"
    assert redact_logged_path(accept) == "/api/v1/AUTH/INVITES/[REDACTED]/Accept"
    assert secret not in redact_logged_path(preview)
    assert secret not in redact_logged_path(accept)


def test_redact_logged_path_hides_an_extra_suffix_and_a_doubled_accept():
    secret = "super-secret-token_value"
    extra = f"/api/v1/auth/invites/{secret}/extra"
    doubled = f"/api/v1/auth/invites/{secret}/accept/accept"
    mixed = f"/api/v1/Auth/Invites/{secret}/ACCEPT/accept"
    assert redact_logged_path(extra) == "/api/v1/auth/invites/[REDACTED]/extra"
    assert redact_logged_path(doubled) == "/api/v1/auth/invites/[REDACTED]/accept/accept"
    assert redact_logged_path(mixed) == "/api/v1/Auth/Invites/[REDACTED]/ACCEPT/accept"
    assert secret not in redact_logged_path(extra)
    assert secret not in redact_logged_path(doubled)
    assert secret not in redact_logged_path(mixed)


def test_redact_invite_secret_hides_mixed_case_spa_and_api_paths():
    secret = "live-hire-invite-secret-token"
    spa = f"https://wercomfg.app/Invite/{secret}"
    api = f"https://api.example/api/v1/Auth/Invites/{secret}/accept"
    assert redact_invite_secret(spa) == "https://wercomfg.app/Invite/[REDACTED]"
    assert redact_invite_secret(api) == "https://api.example/api/v1/Auth/Invites/[REDACTED]/accept"
    assert secret not in redact_invite_secret(spa)
    assert secret not in redact_invite_secret(api)


def test_redact_invite_secret_hides_an_extra_suffix_and_a_doubled_accept():
    secret = "live-hire-invite-secret-token"
    spa = f"https://wercomfg.app/Invite/{secret}/extra"
    api = f"https://api.example/api/v1/auth/invites/{secret}/accept/accept"
    assert redact_invite_secret(spa) == "https://wercomfg.app/Invite/[REDACTED]/extra"
    assert redact_invite_secret(api) == "https://api.example/api/v1/auth/invites/[REDACTED]/accept/accept"
    assert secret not in redact_invite_secret(spa)
    assert secret not in redact_invite_secret(api)


def test_debug_request_logs_redact_the_invite_token(client: TestClient, admin_headers, caplog):
    created = client.post(
        "/api/v1/users/",
        headers=admin_headers,
        json={
            "employee_id": "INV-DBG",
            "first_name": "Debug",
            "last_name": "Hire",
            "email": "debug.hire@werco.com",
            "role": "quality",
            "invite": True,
        },
    )
    assert created.status_code == 200, created.text
    secret = created.json()["invite_url"].rstrip("/").split("/")[-1]
    with caplog.at_level(logging.DEBUG, logger="app.middleware.logging_middleware"):
        response = client.get(f"/api/v1/auth/invites/{secret}")
    assert response.status_code == 200, response.text
    middleware_logs = "\n".join(
        record.getMessage() for record in caplog.records if record.name == "app.middleware.logging_middleware"
    )
    assert secret not in middleware_logs
    assert "Request started: GET /api/v1/auth/invites/[REDACTED]" in middleware_logs
    assert "Request completed: GET /api/v1/auth/invites/[REDACTED]" in middleware_logs


def test_request_logs_redact_an_extra_suffix_and_a_doubled_accept(client: TestClient, admin_headers, caplog):
    created = client.post(
        "/api/v1/users/",
        headers=admin_headers,
        json={
            "employee_id": "INV-SFX",
            "first_name": "Suffix",
            "last_name": "Hire",
            "email": "suffix.hire@werco.com",
            "role": "quality",
            "invite": True,
        },
    )
    assert created.status_code == 200, created.text
    secret = created.json()["invite_url"].rstrip("/").split("/")[-1]
    with caplog.at_level(logging.DEBUG, logger="app.middleware.logging_middleware"):
        extra = client.get(f"/api/v1/auth/invites/{secret}/extra")
        doubled = client.post(
            f"/api/v1/auth/invites/{secret}/accept/accept",
            json={"password": "CedarRiver-2026"},
        )
    assert extra.status_code in (404, 405)
    assert doubled.status_code in (404, 405)
    middleware_logs = "\n".join(
        record.getMessage() for record in caplog.records if record.name == "app.middleware.logging_middleware"
    )
    assert secret not in middleware_logs
    assert "/api/v1/auth/invites/[REDACTED]/extra" in middleware_logs
    assert "/api/v1/auth/invites/[REDACTED]/accept/accept" in middleware_logs
    preview = client.get(f"/api/v1/auth/invites/{secret}")
    assert preview.status_code == 200, preview.text


def _access_record(msg, args):
    return logging.LogRecord(
        name="gunicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=args,
        exc_info=None,
    )


def test_gunicorn_access_log_redacts_invite_path_and_referer():
    secret = "live-gunicorn-invite-secret"
    atoms = {
        "r": f"GET /api/v1/auth/invites/{secret} HTTP/1.1",
        "f": f"https://app.example/invite/{secret}",
        "U": f"/api/v1/auth/invites/{secret}",
    }
    record = _access_record('%(r)s "%(f)s"', atoms)

    assert InviteSecretAccessLogFilter().filter(record) is True
    formatted = record.getMessage()
    assert secret not in formatted
    assert "/auth/invites/[REDACTED]" in formatted
    assert "/invite/[REDACTED]" in formatted


def test_uvicorn_access_log_redacts_invite_path_and_mixed_case_referer_atom():
    secret = "live-uvicorn-invite-secret"
    record = _access_record(
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:9", "GET", f"/api/v1/Auth/Invites/{secret}/accept", "1.1", 200),
    )

    assert InviteSecretAccessLogFilter().filter(record) is True
    formatted = record.getMessage()
    assert secret not in formatted
    assert "/Auth/Invites/[REDACTED]/accept" in formatted


def test_access_log_filter_redacts_list_args_and_leaves_status_codes():
    secret = "live-list-invite-secret"
    record = _access_record(
        "%s %s",
        ([f"/api/v1/auth/invites/{secret}", f"https://app.example/invite/{secret}"], 200),
    )

    assert InviteSecretAccessLogFilter().filter(record) is True
    formatted = record.getMessage()
    assert secret not in formatted
    assert "/auth/invites/[REDACTED]" in formatted
    assert "/invite/[REDACTED]" in formatted
    assert "200" in formatted


def test_configure_logging_installs_invite_access_log_redaction():
    configure_logging()
    install_invite_access_log_redaction()
    for name in ("gunicorn.access", "uvicorn.access"):
        logger = logging.getLogger(name)
        assert any(isinstance(item, InviteSecretAccessLogFilter) for item in logger.filters)
