"""Regression tests for application-wide sensitive log filtering."""

from __future__ import annotations

import io
import logging
from contextlib import contextmanager
from collections.abc import Iterator

import pytest
from uvicorn.logging import AccessFormatter, DefaultFormatter

import web.backend.routes.settings as settings_routes
from web.backend.services.agent.tool_execution import execute_tool_with_events
from web.backend.services.provider_registry import ProviderConfigError

from src.video_agent.utils.security_utils import (
    SecureLogger,
    SensitiveDataFilter,
    is_sensitive_field,
    install_sensitive_logging_filter,
    redact_sensitive_fields,
)


@contextmanager
def _capture_root_output() -> Iterator[io.StringIO]:
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    logging.getLogger().addHandler(handler)
    try:
        yield output
    finally:
        logging.getLogger().removeHandler(handler)


@contextmanager
def _capture_named_output(name: str) -> Iterator[io.StringIO]:
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    logger = logging.getLogger(name)
    previous_handlers = list(logger.handlers)
    previous_propagate = logger.propagate
    previous_level = logger.level
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    try:
        yield output
    finally:
        logger.handlers = previous_handlers
        logger.propagate = previous_propagate
        logger.setLevel(previous_level)


def test_plain_child_logger_is_redacted_once_after_repeated_initialization() -> None:
    with _capture_root_output() as output:
        handler = logging.getLogger().handlers[-1]
        logger = logging.getLogger("web.backend.services.provider_registry.regression")
        logger.setLevel(logging.INFO)
        logger.propagate = True
        install_sensitive_logging_filter()
        install_sensitive_logging_filter()
        logger.info(
            "Provider config api_key=%s model=%s",
            "provider-secret-123456",
            "xiaomi/mimo-v2.5",
        )

    rendered = output.getvalue()
    assert "provider-secret-123456" not in rendered
    assert "api_key=***REDACTED***" in rendered
    assert "xiaomi/mimo-v2.5" in rendered
    assert rendered.count("Provider config") == 1
    assert sum(isinstance(item, SensitiveDataFilter) for item in handler.filters) == 1


def test_structured_settings_and_agent_arguments_are_redacted() -> None:
    with _capture_root_output() as output:
        install_sensitive_logging_filter()
        logging.getLogger("web.backend.routes.settings").warning(
            "settings=%s",
            {
                "api_key": "short-key",
                "access_token": "access-secret-123",
                "authorization": "Bearer bearer-secret-456",
                "nested": {"password": "password secret with spaces 789"},
                "model": "fixture/model",
            },
        )
    rendered = output.getvalue()
    for secret in (
        "short-key",
        "access-secret-123",
        "bearer-secret-456",
        "password secret with spaces 789",
        "secret with spaces 789",
    ):
        assert secret not in rendered
    assert "fixture/model" in rendered
    assert rendered.count("***REDACTED***") >= 4


def test_extension_secret_fields_share_the_structured_redaction_policy() -> None:
    sentinel = "extension-sentinel-secret"
    payload = {
        "model": "fixture/model",
        "base_url": "https://provider.example/v1",
        "nested": {
            "clientSecret": sentinel,
            "values": [{"private-key": sentinel}, 7, None],
        },
    }

    redacted = redact_sensitive_fields(payload)

    assert sentinel not in repr(redacted)
    assert redacted == {
        "model": "fixture/model",
        "base_url": "https://provider.example/v1",
        "nested": {
            "clientSecret": "***",
            "values": [{"private-key": "***"}, 7, None],
        },
    }
    assert is_sensitive_field("AccessToken") is True
    assert is_sensitive_field("secretKey") is True
    assert is_sensitive_field("model_name") is False


def test_third_party_handler_created_after_initialization_is_also_protected() -> None:
    install_sensitive_logging_filter()
    with _capture_named_output("third_party.provider_client") as output:
        logger = logging.getLogger("third_party.provider_client")
        logger.info("authorization: Bearer third-party-secret model=vision-1")

    rendered = output.getvalue()
    assert "third-party-secret" not in rendered
    assert "authorization: ***REDACTED***" in rendered
    assert "model=vision-1" in rendered


def test_uvicorn_access_formatter_keeps_structured_arguments_and_redacts_path() -> None:
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=0,
        msg='%s - "%s %s HTTP/%s" %d',
        args=(
            "127.0.0.1:8000",
            "GET",
            "/api/search?q=vehicles&api_key=access-log-secret",
            "1.1",
            200,
        ),
        exc_info=None,
    )

    assert SensitiveDataFilter().filter(record) is True
    rendered = AccessFormatter(
        '%(client_addr)s - "%(request_line)s" %(status_code)s'
    ).format(record)

    assert "access-log-secret" not in rendered
    assert "GET /api/search?q=vehicles&api_key=***REDACTED*** HTTP/1.1" in rendered
    assert "200 OK" in rendered


def test_uvicorn_default_formatter_keeps_arguments_for_colored_message() -> None:
    record = logging.LogRecord(
        name="uvicorn.error",
        level=logging.INFO,
        pathname=__file__,
        lineno=0,
        msg="Started server process [%d]",
        args=(4321,),
        exc_info=None,
    )
    record.__dict__["color_message"] = "Started server process [\x1b[36m%d\x1b[0m]"

    assert SensitiveDataFilter().filter(record) is True
    rendered = DefaultFormatter(
        "%(levelprefix)s %(message)s", use_colors=True
    ).format(record)

    assert "%d" not in rendered
    assert "4321" in rendered


def test_secure_logger_uses_the_same_text_rules_without_double_masking() -> None:
    with _capture_named_output("legacy.secure_logger") as output:
        SecureLogger("legacy.secure_logger").info(
            "api_key=%s video=%s", "legacy-secret-123", "D:/clips/legacy.mp4"
        )

    rendered = output.getvalue()
    assert "legacy-secret-123" not in rendered
    assert rendered.count("***REDACTED***") == 1
    assert "D:/clips/legacy.mp4" in rendered


def test_unquoted_secret_does_not_leak_reversible_suffixes() -> None:
    with _capture_root_output() as output:
        install_sensitive_logging_filter()
        logging.getLogger("plain.runtime").warning(
            "password=correct horse battery,staple task_id=task-42 model=vision-1"
        )

    rendered = output.getvalue()
    assert "correct" not in rendered
    assert "horse battery,staple" not in rendered
    assert "task_id=task-42" in rendered
    assert "model=vision-1" in rendered


def test_unquoted_secret_preserves_only_unambiguous_diagnostic_context() -> None:
    with _capture_root_output() as output:
        install_sensitive_logging_filter()
        logging.getLogger("plain.runtime").error(
            "token=comma, secret value failed processing "
            "D:/clips/demo.mp4 for task task-42"
        )
        logging.getLogger("plain.runtime").error(
            "password=correct failed attempt"
        )

    rendered = output.getvalue()
    assert "comma, secret value" not in rendered
    assert "D:/clips/demo.mp4" in rendered
    assert "task-42" in rendered
    assert "correct" not in rendered
    assert "failed attempt" not in rendered


def test_production_provider_settings_and_agent_exception_paths_are_redacted(
    monkeypatch: pytest.MonkeyPatch,
    db_session,
) -> None:
    provider_secret = "provider-production-secret"
    settings_secret = "settings-production-secret"
    agent_secret = "agent-production-secret"

    def fail_provider(_db, _preset_name=None):
        raise ProviderConfigError(
            f"api_key={provider_secret} model=provider/vision"
        )

    def fail_existing_presets(_db, *, commit_migrations=True):
        raise ProviderConfigError(f"token={settings_secret} setting=provider_presets")

    def fail_agent_tool():
        raise RuntimeError(f"password={agent_secret} task_id=task-42")

    monkeypatch.setattr(settings_routes, "create_provider", fail_provider)
    monkeypatch.setattr(settings_routes, "get_presets", fail_existing_presets)
    events: list[dict] = []
    with _capture_root_output() as output:
        install_sensitive_logging_filter()
        settings_routes.test_provider_connection(None, db_session)
        settings_routes._normalize_presets_value(
            '[{"name":"primary","api_key":"replacement"}]', db_session
        )
        execute_tool_with_events(
            name="retry_task",
            arguments={"password": agent_secret},
            operation=fail_agent_tool,
            failure_message="工具失败。",
            writer=events.append,
        )

    rendered = output.getvalue()
    for secret in (provider_secret, settings_secret, agent_secret):
        assert secret not in rendered
    assert "provider/vision" in rendered
    assert "setting=provider_presets" in rendered
    assert "task_id=task-42" in rendered


def test_agent_tool_exception_traceback_is_redacted_but_remains_diagnostic() -> None:
    with _capture_root_output() as output:
        install_sensitive_logging_filter()
        logger = logging.getLogger("web.backend.services.agent.tool_execution")
        try:
            raise RuntimeError(
                "tool failed token=exception-secret-123 task_id=task-42"
            )
        except RuntimeError:
            logger.exception(
                "Agent tool failed with %s",
                {"password": "argument-secret-456", "video": "D:/clips/demo.mp4"},
            )

    rendered = output.getvalue()
    assert "exception-secret-123" not in rendered
    assert "argument-secret-456" not in rendered
    assert "RuntimeError" in rendered
    assert "task_id=task-42" in rendered
    assert "D:/clips/demo.mp4" in rendered
