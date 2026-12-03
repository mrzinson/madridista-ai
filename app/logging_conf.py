"""Structured logging configuration with automatic secrets redaction."""

import logging
import re
import sys
from typing import Any, MutableMapping
import structlog

SENSITIVE_KEYS = {
    "token",
    "access_token",
    "secret",
    "api_key",
    "password",
    "authorization",
    "x-auth-token",
    "fb_page_access_token",
    "gemini_api_key",
    "football_data_api_key",
    "telegram_bot_token",
}

TOKEN_PATTERN = re.compile(
    r"(EAAB\w+|bot\d+:[A-Za-z0-9_-]+|AIzaSy[A-Za-z0-9_-]+|[a-f0-9]{32,64})"
)


def redact_sensitive_data(
    logger: logging.Logger, method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Redact sensitive keys and token-like substrings from log records."""
    for key, value in list(event_dict.items()):
        lower_key = str(key).lower()
        if any(sensitive in lower_key for sensitive in SENSITIVE_KEYS):
            event_dict[key] = "[REDACTED]"
        elif isinstance(value, str):
            event_dict[key] = TOKEN_PATTERN.sub("[REDACTED_SECRET]", value)
    return event_dict


def setup_logging(log_level: str = "INFO", app_env: str = "development") -> None:
    """Configure structlog and standard logging."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)

    # Silence noisy httpx/httpcore URL logs that contain query access tokens
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        redact_sensitive_data,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    if app_env == "production":
        processors = shared_processors + [structlog.processors.JSONRenderer()]
    else:
        processors = shared_processors + [
            structlog.dev.ConsoleRenderer(colors=True)
        ]

    structlog.configure(
        processors=processors,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "madridista") -> structlog.stdlib.BoundLogger:
    """Return a configured structlog logger."""
    return structlog.get_logger(name)
