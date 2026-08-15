"""SSE contract tests for the retrieval sub-agent at the TestClient seam."""

from unittest.mock import ANY

from web.backend.services.agent import ToolCall, build_supervisor_agent_service

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


def test_chat_sse_streams_rag_answer_with_citations(agent_client, parse_sse) -> None:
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
    with agent_client(service) as client:
        with client.stream(
            "POST",
            "/api/chat",
            json={"message": "有没有夜间车流的素材", "thread_id": "thread-rag-sse"},
        ) as response:
            events = parse_sse(response)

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
        (
            "final_answer",
            {
                "thread_id": "thread-rag-sse",
                "run_id": ANY,
                "sequence": 5,
                "text": (
                    "找到素材。\n\n来源引用：\n" "1. night.mp4（标注记录 #12，分段 12.5–18.5 秒）"
                ),
            },
        ),
        ("done", {"thread_id": "thread-rag-sse", "sequence": 6}),
    ]


def test_chat_sse_empty_search_answers_no_match(agent_client, parse_sse) -> None:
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
    with agent_client(service) as client:
        with client.stream(
            "POST",
            "/api/chat",
            json={"message": "找素材", "thread_id": "thread-empty-sse"},
        ) as response:
            events = parse_sse(response)

    assert response.status_code == 200
    assert [name for name, _payload in events] == [
        "tool_call_start",
        "tool_call_result",
        "text_delta",
        "final_answer",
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
    assert events[3][1]["text"] == "知识库中没有匹配的素材。"
    assert events[3][1]["run_id"]
