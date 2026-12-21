"""
Structured Logging with Correlation IDs for Production Debugging.

Features:
- JSON-formatted logs for log aggregation (ELK, CloudWatch, etc.)
- Correlation ID tracking across request lifecycle
- Request/response logging with timing
- Context propagation for background jobs
"""

import json
import logging
import re
import sys
import uuid
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Dict, Optional

from app.core.config import settings

# Context variable for correlation ID - thread-safe across async operations
correlation_id_var: ContextVar[Optional[str]] = ContextVar('correlation_id', default=None)
request_context_var: ContextVar[Dict[str, Any]] = ContextVar('request_context', default={})


def get_correlation_id() -> Optional[str]:
    """Get current correlation ID from context."""
    return correlation_id_var.get()


def set_correlation_id(correlation_id: str) -> None:
    """Set correlation ID in context."""
    correlation_id_var.set(correlation_id)


def generate_correlation_id() -> str:
    """Generate a new correlation ID."""
    return str(uuid.uuid4())[:8]  # Short ID for readability


# The only shape in which a caller-supplied ``X-Correlation-ID`` is adopted (anything else
# is replaced by a freshly generated id). The id is echoed back in the response header,
# in the 500 body's ``detail`` and on the ERROR log line, so an unbounded or free-form
# value would let a caller choose what all three carry. Wide enough for a UUID, a
# W3C/vendor trace id or a load-test tag.
_ACCEPTABLE_CORRELATION_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


def is_acceptable_correlation_id(value: Optional[str]) -> bool:
    """True when a caller-supplied correlation id may be adopted verbatim (1-64 of ``A-Za-z0-9._-``)."""
    if not value:
        return False
    return _ACCEPTABLE_CORRELATION_ID.fullmatch(value) is not None


def get_request_context() -> Dict[str, Any]:
    """Get current request context."""
    return request_context_var.get()


def set_request_context(context: Dict[str, Any]) -> None:
    """Set request context."""
    request_context_var.set(context)


class StructuredLogFormatter(logging.Formatter):
    """
    JSON formatter for structured logging.
    Includes correlation ID and request context in every log entry.
    """

    def format(self, record: logging.LogRecord) -> str:
        # Base log entry
        log_entry = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        # Add correlation ID if present
        correlation_id = get_correlation_id()
        if correlation_id:
            log_entry["correlation_id"] = correlation_id

        # Add request context if present
        request_context = get_request_context()
        if request_context:
            log_entry["request"] = request_context

        # Add exception info if present
        if record.exc_info:
            log_entry["exception"] = self.formatException(record.exc_info)

        # Add extra fields from record
        if hasattr(record, 'extra_data'):
            log_entry["data"] = record.extra_data

        # Add source location for errors
        if record.levelno >= logging.ERROR:
            log_entry["source"] = {
                "file": record.pathname,
                "line": record.lineno,
                "function": record.funcName,
            }

        # Add environment
        log_entry["environment"] = settings.ENVIRONMENT

        return json.dumps(log_entry)


class SimpleLogFormatter(logging.Formatter):
    """
    Human-readable formatter for development.
    Includes correlation ID prefix for easy tracing.
    """

    def format(self, record: logging.LogRecord) -> str:
        correlation_id = get_correlation_id()
        prefix = f"[{correlation_id}] " if correlation_id else ""

        timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        return f"{timestamp} - {prefix}{record.levelname} - {record.name} - {record.getMessage()}"


class CorrelatedLogger(logging.LoggerAdapter):
    """
    Logger adapter that automatically includes correlation ID and extra context.
    """

    def process(self, msg: str, kwargs: Dict[str, Any]) -> tuple:
        # Add correlation ID to extra
        extra = kwargs.get('extra', {})

        correlation_id = get_correlation_id()
        if correlation_id:
            extra['correlation_id'] = correlation_id

        # Handle extra_data for structured logging
        if 'data' in kwargs:
            extra['extra_data'] = kwargs.pop('data')

        kwargs['extra'] = extra
        return msg, kwargs


def get_logger(name: str) -> CorrelatedLogger:
    """
    Get a logger with correlation ID support.

    Usage:
        logger = get_logger(__name__)
        logger.info("Processing order", data={"order_id": 123})
    """
    base_logger = logging.getLogger(name)
    return CorrelatedLogger(base_logger, {})


def configure_logging() -> None:
    """
    Configure application logging based on environment.

    - Production: JSON structured logging
    - Development: Human-readable format
    """
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, settings.LOG_LEVEL))

    # Remove existing handlers
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    # Create handler
    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(getattr(logging, settings.LOG_LEVEL))

    # Choose formatter based on environment
    if settings.ENVIRONMENT == "production":
        handler.setFormatter(StructuredLogFormatter())
    else:
        handler.setFormatter(SimpleLogFormatter())

    root_logger.addHandler(handler)

    # Reduce noise from third-party libraries
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    # Gunicorn --access-logfile and UvicornWorker access lines never pass through
    # RequestLoggingMiddleware, so invite tokens in the path or Referer would
    # otherwise land in container logs unredacted.
    from app.middleware.logging_middleware import install_invite_access_log_redaction

    install_invite_access_log_redaction()
