"""SSE contract tests for the retrieval sub-agent at the TestClient seam."""

import json

from fastapi.testclient import TestClient

from web.backend.app import app
from web.backend.routes.chat import get_agent_service
from web.backend.services.agent import ToolCall, build_supervisor_agent_service

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


def _parse_sse(response) -> list[tuple[str, dict]]:
    events = []
    event_name = None
    for line in response.iter_lines():
        if line.startswith("event: "):
            event_name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            assert event_name is not None
            events.append((event_name, json.loads(line.removeprefix("data: "))))
    return events


def test_chat_sse_streams_rag_answer_with_citations() -> None:
    model = ScriptedSupervisorModel(
        routes=["search"],
        tool_calls=[
            [ToolCall("search_videos", {"query": "夜间车流"})],
            [],
        ],
        answers=[["找到素材。"]],
    )
    search_result = {
        "ok": True,
        "data": {
            "query": "夜间车流",
            "total": 1,
            "results": [
                {
                    "citation": 1,
                    "annotation_id": 12,
                    "file_name": "night.mp4",
                    "granularity": "segment",
                    "relevance": 0.82,
                    "segment_index": 2,
                    "start_seconds": 12.5,
                    "end_seconds": 18.5,
                    "segment_description": "夜间车流驶过路口",
                    "sources": ["vector", "fts"],
                }
            ],
        },
    }
    service = build_supervisor_agent_service(
        model,
        StubToolSet(),
        retrieval_tools=StubToolSet({"search_videos": search_result}),
    )
    app.dependency_overrides[get_agent_service] = lambda: service
    try:
        with TestClient(app) as client:
            with client.stream(
                "POST",
                "/api/chat",
                json={"message": "有没有夜间车流的素材", "thread_id": "thread-rag-sse"},
            ) as response:
                events = _parse_sse(response)
    finally:
        app.dependency_overrides.pop(get_agent_service, None)

    assert response.status_code == 200
    assert events == [
        (
            "tool_call_start",
            {
                "thread_id": "thread-rag-sse",
                "sequence": 1,
                "name": "search_videos",
                "arguments": {"query": "夜间车流"},
            },
        ),
        (
            "tool_call_result",
            {
                "thread_id": "thread-rag-sse",
                "sequence": 2,
                "name": "search_videos",
                "result": search_result,
            },
        ),
        (
            "text_delta",
            {
                "thread_id": "thread-rag-sse",
                "sequence": 3,
                "delta": "找到素材。",
            },
        ),
        (
            "text_delta",
            {
                "thread_id": "thread-rag-sse",
                "sequence": 4,
                "delta": "\n\n来源引用：\n1. night.mp4（标注记录 #12，分段 12.5–18.5 秒）",
            },
        ),
        ("done", {"thread_id": "thread-rag-sse", "sequence": 5}),
    ]


def test_chat_sse_empty_search_answers_no_match() -> None:
    model = ScriptedSupervisorModel(
        routes=["search"],
        tool_calls=[
            [ToolCall("search_videos", {"query": "不存在的内容"})],
            [],
        ],
        answers=[[]],
    )
    search_result = {
        "ok": True,
        "data": {"query": "不存在的内容", "total": 0, "results": []},
    }
    service = build_supervisor_agent_service(
        model,
        StubToolSet(),
        retrieval_tools=StubToolSet({"search_videos": search_result}),
    )
    app.dependency_overrides[get_agent_service] = lambda: service
    try:
        with TestClient(app) as client:
            with client.stream(
                "POST",
                "/api/chat",
                json={"message": "找素材", "thread_id": "thread-empty-sse"},
            ) as response:
                events = _parse_sse(response)
    finally:
        app.dependency_overrides.pop(get_agent_service, None)

    assert response.status_code == 200
    assert [name for name, _payload in events] == [
        "tool_call_start",
        "tool_call_result",
        "text_delta",
        "done",
    ]
    assert events[2] == (
        "text_delta",
        {
            "thread_id": "thread-empty-sse",
            "sequence": 3,
            "delta": "知识库中没有匹配的素材。",
        },
    )
