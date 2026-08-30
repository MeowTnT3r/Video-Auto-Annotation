"""
Security utilities for sensitive-field detection, redaction, and log filtering.

This module is the production sensitive-data boundary. Credential storage
(Fernet encryption) lives in ``web/backend/services/secret_store.py``; do not
introduce a second encryption scheme here.
"""

import re
import logging
from collections.abc import Mapping
from typing import Any, Callable, cast

SENSITIVE_FIELD_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "credential",
        "credentials",
        "password",
        "passwd",
        "private_key",
        "pwd",
        "secret",
        "secret_key",
        "token",
    }
)
SENSITIVE_VALUE_MASK = "***REDACTED***"


def is_sensitive_field(key: str) -> bool:
    """Return whether a structured field name represents a credential."""
    snake_case = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key.strip())
    normalized = re.sub(r"[\s-]+", "_", snake_case).lower()
    return normalized in SENSITIVE_FIELD_NAMES or normalized.endswith(
        (
            "_api_key",
            "_credential",
            "_credentials",
            "_password",
            "_private_key",
            "_secret",
            "_secret_key",
            "_token",
        )
    )


def redact_sensitive_fields(value: object, key: str = "", *, mask: str = "***") -> object:
    """Return a recursively redacted copy of a structured value."""
    if is_sensitive_field(key):
        return mask if value else ""
    if isinstance(value, dict):
        return {
            item_key: redact_sensitive_fields(item, str(item_key), mask=mask)
            for item_key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        redacted = [redact_sensitive_fields(item, mask=mask) for item in value]
        return type(value)(redacted)
    return value


class SensitiveDataFilter(logging.Filter):
    """
    敏感数据过滤器

    功能：
    1. 过滤日志中的敏感信息
    2. 检测API密钥模式
    3. 检测密码模式
    """

    _SENSITIVE_KEY_PATTERN = "|".join(
        sorted((re.escape(name) for name in SENSITIVE_FIELD_NAMES), key=len, reverse=True)
    )
    _SAFE_DIAGNOSTIC_PATTERNS = (
        re.compile(
            r"(?i)\b(?:task_id|model|setting|video_path|video|path)\s*[=:]\s*"
            r'(?:"[^"]*"|\'[^\']*\'|[^\s,;}\]]+)'
        ),
        re.compile(r"(?i)\bfor\s+task\s+[a-z0-9_.-]+"),
        re.compile(
            r"(?i)(?:[a-z]:[\\/]|/)[^\s,;}\]]+"
            r"\.(?:mp4|mov|avi|mkv|flv|wmv)"
        ),
    )

    @staticmethod
    def _redact_assignment(match: re.Match[str]) -> str:
        """Mask one assignment and retain only unambiguous diagnostic tokens."""
        value = match.group("value")
        if value.startswith(SENSITIVE_VALUE_MASK):
            return match.group(0)
        if value.startswith(('"', "'")):
            quote = value[0]
            return f"{match.group('prefix')}{quote}{SENSITIVE_VALUE_MASK}{quote}"

        diagnostics: list[str] = []
        for pattern in SensitiveDataFilter._SAFE_DIAGNOSTIC_PATTERNS:
            for diagnostic in pattern.findall(value):
                if diagnostic not in diagnostics:
                    diagnostics.append(diagnostic)
        suffix = f" [{'; '.join(diagnostics)}]" if diagnostics else ""
        return f"{match.group('prefix')}{SENSITIVE_VALUE_MASK}{suffix}"

    SENSITIVE_PATTERNS: list[
        tuple[str, str | Callable[[re.Match[str]], str]]
    ] = [
        (
            rf"(?i)(?P<prefix>[\"']?(?:{_SENSITIVE_KEY_PATTERN}|"
            r"[a-z0-9_-]+_(?:api_key|password|secret|token))"
            r"[\"']?\s*[=:]\s*)"
            r"(?P<value>\"[^\"]*\"|'[^']*'|[^\r\n}\]]*)",
            _redact_assignment,
        ),
        (r'\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b', '***EMAIL***'),
        (r'\b\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}\b', '***CARD***'),
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact the final message and cached traceback before a handler emits it."""
        is_structured_uvicorn_record = (
            record.name.startswith("uvicorn.") and isinstance(record.args, tuple)
        )
        record.msg = redact_sensitive_fields(record.msg, mask=SENSITIVE_VALUE_MASK)
        record.args = cast(
            tuple[object, ...] | Mapping[str, object] | None,
            redact_sensitive_fields(record.args, mask=SENSITIVE_VALUE_MASK),
        )
        if is_structured_uvicorn_record:
            # Uvicorn formatters consume the original arguments after filters run:
            # AccessFormatter unpacks five fields, while DefaultFormatter applies
            # them to its optional color_message template. Preserve that contract
            # while redacting string fields such as the request URL.
            record.msg = self.filter_sensitive_data(str(record.msg))
            record.args = tuple(
                self.filter_sensitive_data(item) if isinstance(item, str) else item
                for item in cast(tuple[object, ...], record.args)
            )
        else:
            record.msg = self.filter_sensitive_data(record.getMessage())
            record.args = ()
        if record.exc_info:
            traceback_text = record.exc_text or logging.Formatter().formatException(
                record.exc_info
            )
            record.exc_text = self.filter_sensitive_data(traceback_text)
        elif record.exc_text:
            record.exc_text = self.filter_sensitive_data(record.exc_text)
        return True

    @staticmethod
    def filter_sensitive_data(text: str) -> str:
        """
        过滤敏感数据

        Args:
            text: 原始文本

        Returns:
            过滤后的文本
        """
        filtered_text = text

        for pattern, replacement in SensitiveDataFilter.SENSITIVE_PATTERNS:
            filtered_text = re.sub(pattern, replacement, filtered_text)

        return filtered_text


def redact_sensitive_text(
    text: str,
    known_secrets: tuple[str, ...] | list[str] = (),
) -> str:
    """Redact credentials from user-visible diagnostics and log messages."""
    redacted = text
    unique_secrets = sorted(
        {
            value
            for value in known_secrets
            if value and value != SENSITIVE_VALUE_MASK and set(value) != {"*"}
        },
        key=len,
        reverse=True,
    )
    for secret in unique_secrets:
        if len(secret) >= 4:
            redacted = redacted.replace(secret, SENSITIVE_VALUE_MASK)
        else:
            redacted = re.sub(
                rf"(?<![A-Za-z0-9]){re.escape(secret)}(?![A-Za-z0-9])",
                SENSITIVE_VALUE_MASK,
                redacted,
            )
    return SensitiveDataFilter.filter_sensitive_data(redacted)


def install_sensitive_logging_filter() -> None:
    """Install one credential filter on every active application handler.

    The function deliberately adds neither handlers nor log messages. Calling it
    again is safe, and also covers handlers created by a logging framework since
    the previous call (for example Uvicorn before FastAPI lifespan startup).
    """
    record_factory = logging.getLogRecordFactory()
    if not getattr(record_factory, "_video_agent_sensitive_filter", False):
        record_filter = SensitiveDataFilter()

        def sensitive_record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
            record = record_factory(*args, **kwargs)
            record_filter.filter(record)
            return record

        setattr(sensitive_record_factory, "_video_agent_sensitive_filter", True)
        logging.setLogRecordFactory(sensitive_record_factory)

    handlers: list[logging.Handler] = list(logging.getLogger().handlers)
    for candidate in logging.root.manager.loggerDict.values():
        if isinstance(candidate, logging.Logger):
            handlers.extend(candidate.handlers)

    seen: set[int] = set()
    for handler in handlers:
        if id(handler) in seen:
            continue
        seen.add(id(handler))
        if not any(isinstance(item, SensitiveDataFilter) for item in handler.filters):
            handler.addFilter(SensitiveDataFilter())
