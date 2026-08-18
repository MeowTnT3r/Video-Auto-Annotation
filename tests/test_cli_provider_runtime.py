"""CLI public-boundary tests for authoritative Provider runtime behavior."""

from __future__ import annotations

import json
import tomllib

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.video_agent import main as cli_module
from src.video_agent.core.fallback_runner import FallbackRunner
from src.video_agent.providers import BaseProvider, default_registry
from web.backend import database as db_module
from web.backend.database import Base
from web.backend.models import Setting


class FakeCliProvider(BaseProvider):
    """Local Provider double registered through the public Provider registry."""

    def __init__(self, **_kwargs):
        super().__init__()

    def analyze(self, prompt, image_paths, max_tokens=1024):
        return {"description": "ok", "tags": [], "segments": [], "confidence": {}}

    def test_connection(self):
        return True


class RuntimeStub:
    def __init__(self, runner):
        self.runner = runner
        self.closed = False

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def isolate_provider_registry():
    """Keep local Provider registrations from leaking into other tests."""
    snapshot = dict(default_registry._types)
    yield
    default_registry._types = snapshot


def test_help_does_not_initialize_provider_runtime(monkeypatch, capsys):
    """Help is a local-only path and must not touch database-backed Provider setup."""

    def fail_if_called():
        raise AssertionError("Provider runtime must not be initialized for --help")

    monkeypatch.setattr(cli_module, "load_provider_runtime", fail_if_called, raising=False)

    with pytest.raises(SystemExit) as exc_info:
        cli_module.cli(["--help"])

    assert exc_info.value.code == 0
    assert "Video Annotation Agent" in capsys.readouterr().out


def test_version_does_not_initialize_provider_runtime(monkeypatch, capsys):
    """Version reporting stays available when configured Providers are unavailable."""

    def fail_if_called():
        raise AssertionError("Provider runtime must not be initialized for --version")

    monkeypatch.setattr(cli_module, "load_provider_runtime", fail_if_called)

    with pytest.raises(SystemExit) as exc_info:
        cli_module.cli(["--version"])

    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == "video-annotate 1.0.0"


def test_runtime_uses_database_provider_chain_instead_of_environment(monkeypatch, tmp_path):
    """CLI runtime resolves the same authoritative Setting rows as Web and Agent."""
    database_path = tmp_path / "cli.db"
    engine = create_engine(f"sqlite:///{database_path}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    monkeypatch.setenv("VA_SECRET_KEY_FILE", str(tmp_path / ".secret-key"))
    monkeypatch.setenv("MIMO_MODEL", "environment/model-must-not-win")
    default_registry.register("cli_fake", FakeCliProvider)

    Base.metadata.create_all(bind=engine)
    with factory() as db:
        db.add_all(
            [
                Setting(
                    key="provider_presets",
                    value=json.dumps(
                        [
                            {
                                "name": "database-provider",
                                "type": "cli_fake",
                                "api_key": "database-key",
                                "model": "database/model",
                            }
                        ]
                    ),
                ),
                Setting(key="provider_current", value="database-provider"),
                Setting(
                    key="provider_fallback_chain",
                    value=json.dumps(["database-provider"]),
                ),
            ]
        )
        db.commit()

    runtime = cli_module.load_provider_runtime()
    try:
        assert runtime.runner.provider_names == ["database-provider"]
    finally:
        runtime.close()
        engine.dispose()


@pytest.mark.parametrize(
    "error_message",
    ["No current provider configured", "invalid provider api_key=super-secret"],
)
def test_validate_config_maps_missing_and_invalid_settings_to_stable_sanitized_exit(
    monkeypatch, capsys, error_message
):
    """Missing or malformed settings fail locally with no credential disclosure."""

    def fail_to_load():
        raise cli_module.CliConfigurationError(error_message)

    monkeypatch.setattr(cli_module, "load_provider_runtime", fail_to_load)

    exit_code = cli_module.cli(["--validate-config"])

    captured = capsys.readouterr()
    assert exit_code == cli_module.EXIT_CONFIGURATION_ERROR
    assert "Provider configuration is invalid" in captured.err
    assert "super-secret" not in captured.err


def test_project_console_script_targets_public_cli_entrypoint():
    """Package metadata exposes the parser entry rather than the worker function."""
    with open("pyproject.toml", "rb") as pyproject_file:
        pyproject = tomllib.load(pyproject_file)

    assert pyproject["project"]["scripts"]["video-annotate"] == ("src.video_agent.main:cli")


def test_cli_uses_fallback_chain_and_reports_success(monkeypatch, tmp_path, capsys):
    """A failed preferred Provider falls back through the shared runtime chain."""
    input_directory = tmp_path / "videos"
    input_directory.mkdir()
    video_path = input_directory / "sample.mp4"
    video_path.write_bytes(b"local-test-placeholder")
    output_path = tmp_path / "result.json"
    calls = []

    primary = FakeCliProvider()
    backup = FakeCliProvider()

    def analyze(video_data, provider, predefined_tags=None):
        calls.append(provider)
        if provider is primary:
            raise RuntimeError("primary network unavailable")
        return {
            "description": "fallback succeeded",
            "tags": ["daily_activity"],
            "segments": [],
            "confidence_scores": {},
        }

    runner = FallbackRunner([("primary", primary), ("backup", backup)], analyze_fn=analyze)
    runtime = RuntimeStub(runner)

    def load_runtime(on_fallback=None):
        runner._on_fallback = on_fallback
        return runtime

    monkeypatch.setattr(cli_module, "load_provider_runtime", load_runtime)
    monkeypatch.setattr(
        cli_module,
        "process_video_file",
        lambda path: {
            "file_path": path,
            "duration_seconds": 1.0,
            "is_abnormal": False,
            "abnormality_reason": None,
            "temp_dir": None,
        },
    )

    exit_code = cli_module.cli(
        [str(input_directory), "--output", str(output_path), "--workers", "1"]
    )

    payload = json.loads(output_path.read_text(encoding="utf-8"))
    captured = capsys.readouterr()
    assert exit_code == cli_module.EXIT_SUCCESS
    assert calls == [primary, backup]
    assert payload["successful_annotations"] == 1
    assert payload["annotations"][0]["description"] == "fallback succeeded"
    assert payload["annotations"][0]["provider_name"] == "backup"
    assert payload["execution_metadata"]["ai_provider"] == "primary"
    assert payload["execution_metadata"]["provider_chain"] == ["primary", "backup"]
    assert "primary -> backup" in captured.err
    assert runtime.closed is True


def test_cli_single_provider_success_has_success_exit_and_source(monkeypatch, tmp_path):
    """A single usable Provider completes without fallback and records its source."""
    input_directory = tmp_path / "videos"
    input_directory.mkdir()
    (input_directory / "sample.mp4").write_bytes(b"local-test-placeholder")
    output_path = tmp_path / "result.json"
    provider = FakeCliProvider()
    runner = FallbackRunner(
        [("only-provider", provider)],
        analyze_fn=lambda *_args, **_kwargs: {
            "description": "single provider succeeded",
            "tags": ["daily_activity"],
            "segments": [],
            "confidence_scores": {},
        },
    )
    runtime = RuntimeStub(runner)
    monkeypatch.setattr(cli_module, "load_provider_runtime", lambda on_fallback=None: runtime)
    monkeypatch.setattr(
        cli_module,
        "process_video_file",
        lambda path: {
            "file_path": path,
            "duration_seconds": 1.0,
            "is_abnormal": False,
            "abnormality_reason": None,
            "temp_dir": None,
        },
    )

    exit_code = cli_module.cli(
        [str(input_directory), "--output", str(output_path), "--workers", "1"]
    )

    payload = json.loads(output_path.read_text(encoding="utf-8"))
    assert exit_code == cli_module.EXIT_SUCCESS
    assert payload["annotations"][0]["provider_name"] == "only-provider"
    assert runtime.closed is True


def test_cli_returns_processing_exit_when_all_providers_fail(monkeypatch, tmp_path, capsys, caplog):
    """All-chain failure has a stable exit code and never exposes credentials."""
    input_directory = tmp_path / "videos"
    input_directory.mkdir()
    (input_directory / "sample.mp4").write_bytes(b"local-test-placeholder")
    output_path = tmp_path / "result.json"

    primary = FakeCliProvider()
    backup = FakeCliProvider()

    def analyze(video_data, provider, predefined_tags=None):
        if provider is primary:
            raise RuntimeError("api_key=super-secret invalid")
        raise RuntimeError("backup timed out")

    runner = FallbackRunner([("primary", primary), ("backup", backup)], analyze_fn=analyze)
    runtime = RuntimeStub(runner)

    def load_runtime(on_fallback=None):
        runner._on_fallback = on_fallback
        return runtime

    monkeypatch.setattr(cli_module, "load_provider_runtime", load_runtime)
    monkeypatch.setattr(
        cli_module,
        "process_video_file",
        lambda path: {
            "file_path": path,
            "duration_seconds": 1.0,
            "is_abnormal": False,
            "abnormality_reason": None,
            "temp_dir": None,
        },
    )

    exit_code = cli_module.cli(
        [str(input_directory), "--output", str(output_path), "--workers", "1"]
    )

    result_text = output_path.read_text(encoding="utf-8")
    visible_output = capsys.readouterr().err + caplog.text + result_text
    assert exit_code == cli_module.EXIT_PROCESSING_ERROR
    assert "super-secret" not in visible_output
    assert runtime.closed is True


@pytest.mark.parametrize("workers", ["0", "21", "not-an-integer"])
def test_invalid_worker_count_is_rejected_before_runtime_load(monkeypatch, tmp_path, workers):
    """CLI worker bounds match the shared task resource contract."""
    input_directory = tmp_path / "videos"
    input_directory.mkdir()

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("invalid CLI input must not initialize Providers")

    monkeypatch.setattr(cli_module, "load_provider_runtime", fail_if_called)

    with pytest.raises(SystemExit) as exc_info:
        cli_module.cli([str(input_directory), "--workers", workers])

    assert exc_info.value.code == cli_module.EXIT_USAGE_ERROR
