"""SSE contract for the material-matching tracer path."""

from web.backend.services.agent import build_supervisor_agent_service

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


def test_chat_sse_streams_storyboard_plan_search_and_recommendation(
    agent_client, parse_sse
) -> None:
    model = ScriptedSupervisorModel(
        routes=["material"],
        storyboards=[
            [
                {
                    "semantic_description": "夜间车流驶过城市路口",
                    "domain_tags": ["交通"],
                    "duration_seconds": 6,
                    "scene": "夜间路口",
                }
            ]
        ],
    )
    search_result = {
        "ok": True,
        "data": {
            "query": "夜间车流驶过城市路口",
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
            json={
                "message": "按分镜为这段文案推荐素材：夜间车流驶过城市路口。",
                "thread_id": "thread-material-sse",
            },
        ) as response:
            events = parse_sse(response)

    assert response.status_code == 200
    assert [name for name, _payload in events] == [
        "text_delta",
        "tool_call_start",
        "tool_call_result",
        "text_delta",
        "final_answer",
        "done",
    ]
    assert events[0][1]["delta"].startswith("分镜拆解：\n1. 语义描述：")
    assert events[1][1] == {
        "thread_id": "thread-material-sse",
        "sequence": 2,
        "name": "search_videos",
        "arguments": {
            "query": "夜间车流驶过城市路口",
            "limit": 20,
            "granularity": "segment",
            "tags": ["交通"],
        },
    }
    assert events[2][1]["result"] == search_result
    assert events[3][1]["delta"] == (
        "素材推荐：\n"
        "分镜 1：\n"
        "- night.mp4（标注记录 #12，分段 12.5–18.5 秒）：夜间车流驶过路口；"
        "推荐理由：相关度 0.82；命中分段 12.5–18.5 秒，可直接定位使用"
    )
    assert events[4][0] == "final_answer"
    assert events[4][1]["text"] == events[0][1]["delta"] + events[3][1]["delta"]
    assert events[4][1]["run_id"]
    assert events[5] == (
        "done",
        {"thread_id": "thread-material-sse", "sequence": 6},
    )


def test_material_search_failure_is_a_structured_sse_error(agent_client, parse_sse) -> None:
    model = ScriptedSupervisorModel(
        routes=["material"],
        storyboards=[
            [
                {
                    "semantic_description": "雨夜道路",
                    "domain_tags": ["交通"],
                    "duration_seconds": 5,
                    "scene": "雨夜",
                }
            ]
        ],
    )
    search_result = {"ok": False, "error": "知识库暂时不可用。"}
    service = build_supervisor_agent_service(
        model,
        StubToolSet(),
        retrieval_tools=StubToolSet({"search_videos": search_result}),
    )
    with agent_client(service) as client:
        response = client.post(
            "/api/chat",
            json={
                "message": "按分镜为雨夜道路推荐素材",
                "thread_id": "thread-material-error",
            },
        )

    assert response.status_code == 200
    events = parse_sse(response)
    assert [name for name, _payload in events] == [
        "text_delta",
        "tool_call_start",
        "tool_call_result",
        "error",
        "text_delta",
        "done",
    ]
    assert events[3] == (
        "error",
        {
            "thread_id": "thread-material-error",
            "sequence": 4,
            "code": "tool_failure",
            "message": "知识库暂时不可用。",
        },
    )
    assert "检索失败：知识库暂时不可用。" in events[4][1]["delta"]
