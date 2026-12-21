"""The raw hire-invite token must not appear in request logs."""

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
