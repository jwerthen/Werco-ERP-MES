"""
Logging Middleware for Request/Response Tracking.

Features:
- Correlation ID generation and propagation
- Request/response logging with timing
- User context extraction
- Error logging with stack traces
"""

import logging
import re
import time
from typing import Any, Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from app.core.logging import (
    generate_correlation_id,
    get_logger,
    is_acceptable_correlation_id,
    set_correlation_id,
    set_request_context,
)
from app.core.observability import redact_invite_secret, set_sentry_tags

logger = get_logger(__name__)

# Public hire-invite routes carry the raw secret in the path. Query keys named
# ``token`` are already redacted; the path was not, so a 4xx (including a 422
# weak-password accept, while the invite is still valid) logged the secret.
_INVITE_SECRET_PATH = re.compile(r"^(.*?/auth/invites/)[^/]+(/accept)?/?$", re.IGNORECASE)


_ACCESS_LOGGERS = ("gunicorn.access", "uvicorn.access")
_INVITE_ACCESS_FILTER_ATTR = "_werco_invite_access_filter"


def _redact_access_log_value(value: Any) -> Any:
    """Redact invite secrets in an access-log message, args tuple, or gunicorn atoms dict."""
    if isinstance(value, str):
        return redact_invite_secret(value)
    if isinstance(value, tuple):
        return tuple(_redact_access_log_value(item) for item in value)
    if isinstance(value, list):
        return [_redact_access_log_value(item) for item in value]
    if isinstance(value, dict):
        for key, item in list(value.items()):
            value[key] = _redact_access_log_value(item)
        return value
    return value


class InviteSecretAccessLogFilter(logging.Filter):
    """Strip hire-invite tokens from gunicorn and uvicorn access records.

    Production gunicorn runs with ``--access-logfile -``. UvicornWorker writes
    the request path through ``uvicorn.access``; a WSGI worker writes gunicorn's
    combined format, which also carries the Referer. Application middleware
    never sees those lines, so the redaction has to sit on the access loggers.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _redact_access_log_value(record.msg)
        if record.args:
            record.args = _redact_access_log_value(record.args)
        return True


def install_invite_access_log_redaction() -> None:
    """Attach the invite-secret filter to the process access loggers once."""
    for name in _ACCESS_LOGGERS:
        logger = logging.getLogger(name)
        if getattr(logger, _INVITE_ACCESS_FILTER_ATTR, False):
            continue
        logger.addFilter(InviteSecretAccessLogFilter())
        setattr(logger, _INVITE_ACCESS_FILTER_ATTR, True)


def redact_logged_path(path: str) -> str:
    """Replace the invite token in a request path with ``[REDACTED]``.

    The match is case-insensitive so a mixed-case miss still cannot write the
    live secret into the request log.
    """
    return _INVITE_SECRET_PATH.sub(r"\1[REDACTED]\2", path)


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    """
    Middleware to generate and propagate correlation IDs.

    - Checks for existing correlation ID in X-Correlation-ID header, adopting it only when it
      is 1-64 characters of ``A-Za-z0-9._-`` (``is_acceptable_correlation_id``)
    - Generates new ID if not present, or if the caller's value is not in that shape
    - Adds correlation ID to response headers (a response this middleware never sees --
      the app-wide 500 -- has the header added by main.py's handler instead)
    - Sets correlation ID in context for logging, on ``request.state`` and as a Sentry tag
    """

    HEADER_NAME = "X-Correlation-ID"

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # Get or generate correlation ID. A caller-supplied one is echoed into the response
        # header, the 500 body and the log line, so it is adopted only in a bounded, inert
        # shape; anything else is replaced rather than trimmed.
        correlation_id = request.headers.get(self.HEADER_NAME) or ""
        if not is_acceptable_correlation_id(correlation_id):
            correlation_id = generate_correlation_id()

        # Set in context for logging
        set_correlation_id(correlation_id)
        # ALSO on the request scope. The app-wide Exception handler (main.py) runs in
        # Starlette's ServerErrorMiddleware -- outside every user middleware and in a
        # parent task, because each BaseHTTPMiddleware runs its downstream app in a child
        # task -- so the contextvar set above is invisible to it. ``request.state`` is
        # backed by the scope dict, which every layer shares, so the 500 response can
        # still quote this id.
        request.state.correlation_id = correlation_id
        # Tags this request's Sentry events (no-op when Sentry is not configured).
        set_sentry_tags(correlation_id=correlation_id)

        # Process request
        response = await call_next(request)

        # Add correlation ID to response headers
        response.headers[self.HEADER_NAME] = correlation_id

        return response


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """
    Middleware to log requests and responses.

    Logs:
    - Request method, path, query params
    - User ID (if authenticated)
    - Response status code
    - Request duration
    """

    # Paths to skip logging (health checks, static files)
    SKIP_PATHS = {"/health", "/health/live", "/health/ready", "/health/detailed", "/favicon.ico"}

    # Headers to exclude from logging (sensitive)
    EXCLUDED_HEADERS = {"authorization", "cookie", "x-api-key"}

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # Skip logging for certain paths
        logged_path = redact_logged_path(request.url.path)
        if request.url.path in self.SKIP_PATHS or request.method in ("OPTIONS", "HEAD"):
            return await call_next(request)

        start_time = time.perf_counter()

        # Extract request context with sensitive parameter redaction
        SENSITIVE_PARAMS = {"password", "token", "secret", "key", "api_key", "refresh_token", "access_token"}
        query_str = None
        if request.query_params:
            redacted_params = []
            for k, v in request.query_params.items():
                if k.lower() in SENSITIVE_PARAMS:
                    redacted_params.append(f"{k}=[REDACTED]")
                else:
                    redacted_params.append(f"{k}={v}")
            query_str = "&".join(redacted_params)

        request_context = {
            "method": request.method,
            "path": logged_path,
            "query": query_str,
            "client_ip": self._get_client_ip(request),
            "user_agent": request.headers.get("user-agent", "")[:100],
        }

        # Set request context for logging
        set_request_context(request_context)

        # Log request start only in debug to reduce log volume in production
        if logger.isEnabledFor(10):
            logger.debug(f"Request started: {request.method} {logged_path}")

        try:
            response = await call_next(request)

            # Calculate duration
            duration_ms = (time.perf_counter() - start_time) * 1000

            # Log request completion
            log_data = {
                "status_code": response.status_code,
                "duration_ms": round(duration_ms, 2),
            }

            # Log level based on status code
            if response.status_code >= 500:
                logger.error(f"Request failed: {request.method} {logged_path}", data=log_data)
            elif response.status_code >= 400:
                logger.warning(f"Request error: {request.method} {logged_path}", data=log_data)
            else:
                if logger.isEnabledFor(10):
                    logger.debug(f"Request completed: {request.method} {logged_path}", data=log_data)

            return response

        except Exception as e:
            duration_ms = (time.perf_counter() - start_time) * 1000
            logger.error(
                f"Request exception: {request.method} {logged_path}",
                data={"duration_ms": round(duration_ms, 2), "error": str(e)},
                exc_info=True,
            )
            raise

    def _get_client_ip(self, request: Request) -> str:
        """Extract client IP, considering proxy headers.

        Only trusts proxy headers when the direct connection is from a known
        private/loopback address (i.e. a trusted reverse proxy).
        """
        import ipaddress

        direct_ip = request.client.host if request.client else "unknown"

        # Only trust proxy headers if the direct connection is from a private/loopback IP
        is_trusted_proxy = False
        try:
            addr = ipaddress.ip_address(direct_ip)
            is_trusted_proxy = addr.is_private or addr.is_loopback
        except ValueError:
            pass

        if is_trusted_proxy:
            forwarded = request.headers.get("x-forwarded-for")
            if forwarded:
                # Take the first (client) IP from the chain
                client_ip = forwarded.split(",")[0].strip()
                # Validate it looks like an IP address
                try:
                    ipaddress.ip_address(client_ip)
                    return client_ip
                except ValueError:
                    pass

            real_ip = request.headers.get("x-real-ip")
            if real_ip:
                try:
                    ipaddress.ip_address(real_ip)
                    return real_ip
                except ValueError:
                    pass

        return direct_ip


def setup_logging_middleware(app: ASGIApp) -> None:
    """
    Add logging middleware to FastAPI app.

    Order matters - CorrelationIdMiddleware should be added first
    so correlation ID is available for RequestLoggingMiddleware.
    """
    # Add in reverse order (last added = first executed)
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(CorrelationIdMiddleware)
