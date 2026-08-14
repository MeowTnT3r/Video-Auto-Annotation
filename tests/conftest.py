"""Shared fixtures for public service and HTTP-boundary tests."""

from __future__ import annotations

import json
from contextlib import contextmanager
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import web.backend.database as db_module
from web.backend.app import app
from web.backend.database import Base, get_db
from web.backend.routes.chat import get_agent_service


@pytest.fixture
def db_session() -> Iterator[Session]:
    """Provide an isolated in-memory business database session."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


@pytest.fixture
def file_db(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Replace the backend database with an isolated temporary SQLite file."""
    db_path = tmp_path / "business.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    try:
        yield engine, factory
    finally:
        engine.dispose()


@pytest.fixture
def isolated_app(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Provide the FastAPI app with isolated business, Agent, and secret stores."""
    monkeypatch.setenv("MIMO_API_KEY", "fixture-key")
    monkeypatch.setenv("MIMO_BASE_URL", "https://fixture.example/v1")
    monkeypatch.setenv("MIMO_MODEL", "fixture/model")
    monkeypatch.setenv("VA_SECRET_KEY_FILE", str(tmp_path / ".secret_key"))
    monkeypatch.setenv("VA_AGENT_STATE_PATH", str(tmp_path / "agent_state.db"))

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", factory)
    previous_overrides = dict(app.dependency_overrides)
    try:
        yield app, factory
    finally:
        app.dependency_overrides = previous_overrides
        engine.dispose()


@pytest.fixture
def route_client(isolated_app):
    """Expose a TestClient and session factory for ordinary REST route tests."""
    isolated, factory = isolated_app
    with TestClient(isolated) as client:
        yield client, factory


def _parse_sse(raw_response: Any) -> list[tuple[str, dict[str, Any]]]:
    lines = (
        raw_response.splitlines()
        if isinstance(raw_response, str)
        else raw_response.iter_lines()
    )
    events: list[tuple[str, dict[str, Any]]] = []
    event_name: str | None = None
    for line in lines:
        if line.startswith("event: "):
            event_name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            assert event_name is not None
            events.append(
                (event_name, json.loads(line.removeprefix("data: ")))
            )
    return events


@pytest.fixture
def parse_sse() -> Callable[[Any], list[tuple[str, dict[str, Any]]]]:
    """Parse the project's public SSE event/data wire format."""
    return _parse_sse


@pytest.fixture
def agent_client(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Open a TestClient with one injected Agent service and guaranteed cleanup."""
    monkeypatch.setenv("VA_AGENT_STATE_PATH", str(tmp_path / "lifespan-agent.db"))

    @contextmanager
    def open_client(service, *, raise_server_exceptions: bool = True):
        previous = app.dependency_overrides.get(get_agent_service)
        app.dependency_overrides[get_agent_service] = lambda: service
        try:
            with TestClient(
                app, raise_server_exceptions=raise_server_exceptions
            ) as client:
                yield client
        finally:
            if previous is None:
                app.dependency_overrides.pop(get_agent_service, None)
            else:
                app.dependency_overrides[get_agent_service] = previous

    return open_client
