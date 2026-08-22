"""Published-package contracts for the supported installation profiles."""

from __future__ import annotations

import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, cast

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - exercised on Python 3.10
    import tomli as tomllib


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _distribution_name(requirement: str) -> str:
    match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
    assert match is not None, f"Invalid dependency declaration: {requirement}"
    return match.group(0).lower().replace("_", "-")


def _project_metadata() -> dict[str, Any]:
    with (PROJECT_ROOT / "pyproject.toml").open("rb") as pyproject_file:
        metadata = tomllib.load(pyproject_file)["project"]
    return cast(dict[str, Any], metadata)


def test_install_profiles_declare_each_runtime_at_its_public_boundary() -> None:
    project = _project_metadata()
    core = {_distribution_name(item) for item in project["dependencies"]}
    extras = {
        name: {_distribution_name(item) for item in requirements}
        for name, requirements in project["optional-dependencies"].items()
    }

    assert {
        "cryptography",
        "numpy",
        "openai",
        "opencv-python",
        "pydantic",
        "pydantic-settings",
        "python-dotenv",
        "sqlalchemy",
        "tqdm",
    } <= core
    assert "langgraph" not in core
    assert "fastapi" not in core
    assert "sentence-transformers" not in core

    assert {"web", "knowledge", "agent", "dev"} <= extras.keys()
    assert {
        "aiofiles",
        "fastapi",
        "python-multipart",
        "uvicorn",
        "video-auto-annotation",
        "websockets",
    } <= extras["web"]
    assert {"sentence-transformers", "sqlite-vec"} <= extras["knowledge"]
    assert {
        "langgraph",
        "langgraph-checkpoint-sqlite",
        "video-auto-annotation",
    } <= extras["agent"]
    assert {"build", "mypy", "pytest", "pytest-cov"} <= extras["dev"]


def test_requirements_file_is_a_compatibility_entrypoint_not_a_second_manifest() -> None:
    meaningful_lines = [
        line.strip()
        for line in (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    assert meaningful_lines == ["-e .[web,dev]"]


def test_built_wheel_contains_cli_runtime_without_local_artifacts(tmp_path: Path) -> None:
    wheel_dir = tmp_path / "wheelhouse"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            ".",
            "--no-deps",
            "--no-build-isolation",
            "--no-cache-dir",
            "--wheel-dir",
            str(wheel_dir),
        ],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    wheels = list(wheel_dir.glob("video_auto_annotation-*.whl"))
    assert len(wheels) == 1

    with zipfile.ZipFile(wheels[0]) as wheel:
        members = {name.replace("\\", "/") for name in wheel.namelist()}

    assert "src/video_agent/main.py" in members
    assert "web/backend/database.py" in members
    assert "web/backend/services/provider_registry.py" in members
    assert "web/frontend/dist/index.html" in members
    assert any(member.startswith("web/frontend/dist/assets/") for member in members)
    assert not any(
        forbidden in member.lower()
        for member in members
        for forbidden in ("/.env", "/.pytest_cache/", "/__pycache__/", ".db")
    )
