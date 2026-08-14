"""Material-matching subgraph tests at the public graph boundary."""

from web.backend.services.agent import (
    build_material_matching_subgraph,
    build_supervisor_agent_service,
)

from .chat_fakes import ScriptedSupervisorModel, StubToolSet


class SequenceToolSet:
    """Knowledge-base boundary fake returning one result per serial query."""

    specs: list = []

    def __init__(self, results: list[dict]) -> None:
        self._results = list(results)
        self.calls: list[tuple[str, dict]] = []

    def execute(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, arguments))
        return self._results.pop(0)


def test_material_matching_exposes_structured_storyboard_breakdown() -> None:
    model = ScriptedSupervisorModel(
        routes=["material"],
        storyboards=[
            [
                {
                    "semantic_description": "夜间城市路口的车流",
                    "domain_tags": ["交通", "安防"],
                    "duration_seconds": 6,
                    "scene": "夜间路口",
                }
            ]
        ],
    )
    service = build_supervisor_agent_service(
        model,
        StubToolSet(),
        retrieval_tools=StubToolSet(
            {
                "search_videos": {
                    "ok": True,
                    "data": {
                        "query": "夜间城市路口的车流",
                        "total": 0,
                        "results": [],
                    },
                }
            }
        ),
    )

    items = list(
        service.stream_reply(
            "镜头先展示夜间路口车流，然后切到监控中心。",
            "thread-material-plan",
        )
    )

    assert items[0] == (
        "分镜拆解：\n"
        "1. 语义描述：夜间城市路口的车流；领域标签：交通、安防；"
        "时长：6 秒；场景：夜间路口"
    )
    assert model.classify_prompts == [
        "镜头先展示夜间路口车流，然后切到监控中心。"
    ]
    assert model.decompose_prompts == [
        "镜头先展示夜间路口车流，然后切到监控中心。"
    ]


def test_material_subgraph_retrieves_and_renders_each_storyboard_serially() -> None:
    model = ScriptedSupervisorModel(
        storyboards=[
            [
                {
                    "semantic_description": "夜间车流驶过城市路口",
                    "domain_tags": ["交通"],
                    "duration_seconds": 6,
                    "scene": "夜间路口",
                },
                {
                    "semantic_description": "监控中心工作人员查看屏幕",
                    "domain_tags": ["安防"],
                    "duration_seconds": 4,
                    "scene": "室内监控中心",
                },
            ]
        ]
    )
    first_result = {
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
    second_result = {
        "ok": True,
        "data": {
            "query": "监控中心工作人员查看屏幕",
            "total": 0,
            "results": [],
        },
    }
    retrieval = SequenceToolSet([first_result, second_result])
    graph = build_material_matching_subgraph(model, retrieval)

    items = list(
        graph.stream(
            {"script": "先展示夜间路口车流，再切到监控中心。"},
            stream_mode="custom",
        )
    )

    assert [item["type"] for item in items if isinstance(item, dict)] == [
        "tool_call_start",
        "tool_call_result",
        "tool_call_start",
        "tool_call_result",
    ]
    assert retrieval.calls == [
        (
            "search_videos",
            {
                "query": "夜间车流驶过城市路口",
                "limit": 5,
                "granularity": "segment",
            },
        ),
        (
            "search_videos",
            {
                "query": "监控中心工作人员查看屏幕",
                "limit": 5,
                "granularity": "segment",
            },
        ),
    ]
    assert items[-1] == (
        "素材推荐：\n"
        "分镜 1：\n"
        "- night.mp4（标注记录 #12，分段 12.5–18.5 秒）：夜间车流驶过路口\n"
        "分镜 2：知识库中没有匹配的素材。"
    )
