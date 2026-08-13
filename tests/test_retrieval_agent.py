"""Retrieval sub-agent graph-boundary tests: RAG answer, citations, re-ingest."""

from web.backend.services.agent import ToolCall, build_supervisor_agent_service
from web.backend.services.agent.supervisor import RETRIEVAL_AGENT_SYSTEM_PROMPT

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


def _segment_result(**overrides):
    result = {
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
    result.update(overrides)
    return result


def _video_result(**overrides):
    result = {
        "citation": 2,
        "annotation_id": 12,
        "file_name": "night.mp4",
        "granularity": "video",
        "relevance": 0.4,
        "segment_index": None,
        "start_seconds": None,
        "end_seconds": None,
        "segment_description": None,
        "sources": ["fts"],
    }
    result.update(overrides)
    return result


def test_supervisor_routes_search_and_appends_citation_footer() -> None:
    model = ScriptedSupervisorModel(
        routes=["search"],
        tool_calls=[
            [ToolCall("search_videos", {"query": "夜间车流"})],
            [],
        ],
        answers=[["找到两处夜间车流素材。"]],
    )
    retrieval = StubToolSet(
        {
            "search_videos": {
                "ok": True,
                "data": {
                    "query": "夜间车流",
                    "total": 2,
                    "results": [_segment_result(), _video_result()],
                },
            }
        }
    )
    service = build_supervisor_agent_service(
        model, StubToolSet(), retrieval_tools=retrieval
    )

    items = list(service.stream_reply("有没有夜间车流的素材", "thread-rag"))

    assert items[0] == {
        "type": "tool_call_start",
        "name": "search_videos",
        "arguments": {"query": "夜间车流"},
    }
    assert items[1]["type"] == "tool_call_result"
    assert items[1]["name"] == "search_videos"
    assert items[2] == "找到两处夜间车流素材。"
    assert items[3] == (
        "\n\n来源引用：\n"
        "1. night.mp4（标注记录 #12，分段 12.5–18.5 秒）\n"
        "2. night.mp4（标注记录 #12）"
    )
    assert retrieval.calls == [("search_videos", {"query": "夜间车流"})]
    assert model.classify_prompts == ["有没有夜间车流的素材"]
    assert "请根据上述检索结果回答用户问题" in model.stream_prompts[0]


def test_empty_search_answers_no_match_without_model_answer() -> None:
    model = ScriptedSupervisorModel(
        routes=["search"],
        tool_calls=[
            [ToolCall("search_videos", {"query": "不存在的内容"})],
            [],
        ],
        answers=[["这条回答不该出现。"]],
    )
    retrieval = StubToolSet(
        {
            "search_videos": {
                "ok": True,
                "data": {"query": "不存在的内容", "total": 0, "results": []},
            }
        }
    )
    service = build_supervisor_agent_service(
        model, StubToolSet(), retrieval_tools=retrieval
    )

    items = list(service.stream_reply("找素材", "thread-empty"))

    text_items = [item for item in items if isinstance(item, str)]
    assert text_items == ["知识库中没有匹配的素材。"]
    assert model.stream_prompts == []


def test_reingest_flow_has_no_citation_footer() -> None:
    model = ScriptedSupervisorModel(
        routes=["search"],
        tool_calls=[
            [ToolCall("reingest_annotation", {"annotation_id": 7})],
            [],
        ],
        answers=[["标注记录 7 已重新入库。"]],
    )
    retrieval = StubToolSet(
        {
            "reingest_annotation": {
                "ok": True,
                "data": {
                    "annotation_id": 7,
                    "status": "indexed",
                    "indexed": True,
                    "reason": None,
                },
            }
        }
    )
    service = build_supervisor_agent_service(
        model, StubToolSet(), retrieval_tools=retrieval
    )

    items = list(service.stream_reply("把标注记录 7 重新入库", "thread-reingest"))

    assert items[0] == {
        "type": "tool_call_start",
        "name": "reingest_annotation",
        "arguments": {"annotation_id": 7},
    }
    assert items[1]["type"] == "tool_call_result"
    assert items[2] == "标注记录 7 已重新入库。"
    assert len(items) == 3


def test_search_tool_failure_is_translated_to_answer() -> None:
    model = ScriptedSupervisorModel(
        routes=["search"],
        tool_calls=[
            [ToolCall("search_videos", {"query": "夜间车流"})],
            [],
        ],
        answers=[["知识库暂时不可用，请稍后重试。"]],
    )
    retrieval = StubToolSet(
        {
            "search_videos": {
                "ok": False,
                "error": "知识库不可用：sqlite-vec 未加载",
            }
        }
    )
    service = build_supervisor_agent_service(
        model, StubToolSet(), retrieval_tools=retrieval
    )

    items = list(service.stream_reply("找素材", "thread-fail"))

    assert items[1]["result"] == {
        "ok": False,
        "error": "知识库不可用：sqlite-vec 未加载",
    }
    assert items[-1] == "知识库暂时不可用，请稍后重试。"
    assert "工具 search_videos 调用失败" in model.stream_prompts[0]


def test_retrieval_agent_uses_retrieval_system_prompt() -> None:
    model = ScriptedSupervisorModel(
        routes=["search"], tool_calls=[[]], answers=[["好的。"]]
    )
    service = build_supervisor_agent_service(
        model, StubToolSet(), retrieval_tools=StubToolSet()
    )

    list(service.stream_reply("找素材", "thread-prompt"))

    assert model.choose_system_prompts == [RETRIEVAL_AGENT_SYSTEM_PROMPT]
