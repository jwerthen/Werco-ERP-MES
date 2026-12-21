"""The raw hire-invite token must not appear in request logs."""

import logging

from fastapi.testclient import TestClient

from app.core.observability import redact_invite_secret
from app.middleware.logging_middleware import redact_logged_path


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


def test_redact_invite_secret_hides_mixed_case_spa_and_api_paths():
    secret = "live-hire-invite-secret-token"
    spa = f"https://wercomfg.app/Invite/{secret}"
    api = f"https://api.example/api/v1/Auth/Invites/{secret}/accept"
    assert redact_invite_secret(spa) == "https://wercomfg.app/Invite/[REDACTED]"
    assert redact_invite_secret(api) == "https://api.example/api/v1/Auth/Invites/[REDACTED]/accept"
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
