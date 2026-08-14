"""Material-matching subgraph tests at the public graph boundary."""

from threading import Event, Lock

from web.backend.services.agent import (
    build_material_matching_subgraph,
    build_supervisor_agent_service,
    create_agent_checkpointer,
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


class ConcurrentToolSet:
    """Knowledge-base fake that exposes overlapping public tool executions."""

    specs: list = []

    def __init__(self, expected_concurrency: int) -> None:
        self._expected_concurrency = expected_concurrency
        self._release = Event()
        self._lock = Lock()
        self._active = 0
        self.max_active = 0
        self.calls: list[tuple[str, dict]] = []

    def execute(self, name: str, arguments: dict) -> dict:
        with self._lock:
            self.calls.append((name, arguments))
            self._active += 1
            self.max_active = max(self.max_active, self._active)
            if self._active == self._expected_concurrency:
                self._release.set()
        self._release.wait(timeout=0.5)
        with self._lock:
            self._active -= 1
        return {
            "ok": True,
            "data": {"query": arguments["query"], "total": 0, "results": []},
        }


class QueryToolSet:
    """Thread-safe-by-construction fake keyed by the public query argument."""

    specs: list = []

    def __init__(self, results: dict[str, dict]) -> None:
        self._results = results
        self.calls: list[tuple[str, dict]] = []

    def execute(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, arguments))
        return self._results[arguments["query"]]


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


def test_material_subgraph_searches_storyboards_in_parallel_with_domain_filters() -> None:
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
    retrieval = ConcurrentToolSet(expected_concurrency=2)
    graph = build_material_matching_subgraph(model, retrieval)

    list(
        graph.stream(
            {"script": "先展示夜间路口车流，再切到监控中心。"},
            stream_mode="custom",
        )
    )

    assert retrieval.max_active == 2
    assert sorted(retrieval.calls, key=lambda call: call[1]["query"]) == [
        (
            "search_videos",
            {
                "query": "夜间车流驶过城市路口",
                "limit": 5,
                "granularity": "segment",
                "tags": ["交通"],
            },
        ),
        (
            "search_videos",
            {
                "query": "监控中心工作人员查看屏幕",
                "limit": 5,
                "granularity": "segment",
                "tags": ["安防"],
            },
        ),
    ]


def test_material_subgraph_ranks_deduplicates_and_limits_recommendations() -> None:
    model = ScriptedSupervisorModel(
        storyboards=[
            [
                {
                    "semantic_description": "城市道路车流",
                    "domain_tags": ["交通"],
                    "duration_seconds": 6,
                    "scene": "城市道路",
                },
                {
                    "semantic_description": "监控人员值守",
                    "domain_tags": ["安防"],
                    "duration_seconds": 4,
                    "scene": "监控中心",
                },
            ]
        ]
    )
    retrieval = QueryToolSet(
        {
            "城市道路车流": {
                "ok": True,
                "data": {
                    "results": [
                        {
                            "annotation_id": 1,
                            "file_name": "shared.mp4",
                            "relevance": 0.95,
                            "start_seconds": 10,
                            "end_seconds": 16,
                            "segment_description": "城市道路车流",
                        },
                        {
                            "annotation_id": 3,
                            "file_name": "no-timing.mp4",
                            "relevance": 0.8,
                            "start_seconds": None,
                            "end_seconds": None,
                            "segment_description": "车辆经过",
                        },
                        {
                            "annotation_id": 2,
                            "file_name": "timed.mp4",
                            "relevance": 0.8,
                            "start_seconds": 2,
                            "end_seconds": 7,
                            "segment_description": "车流驶过道路",
                        },
                    ]
                },
            },
            "监控人员值守": {
                "ok": True,
                "data": {
                    "results": [
                        {
                            "annotation_id": 1,
                            "file_name": "shared.mp4",
                            "relevance": 0.99,
                            "start_seconds": 20,
                            "end_seconds": 24,
                            "segment_description": "监控人员查看屏幕",
                        },
                        {
                            "annotation_id": 4,
                            "file_name": "control-room.mp4",
                            "relevance": 0.7,
                            "start_seconds": 5,
                            "end_seconds": 9,
                            "segment_description": "人员在监控中心值守",
                        },
                    ]
                },
            },
        }
    )
    graph = build_material_matching_subgraph(model, retrieval)

    result = graph.invoke({"script": "道路车流切到监控中心", "top_n": 2})

    ranked = [match["result"]["data"]["results"] for match in result["matches"]]
    assert [[item["annotation_id"] for item in items] for items in ranked] == [
        [2, 3],
        [1, 4],
    ]
    assert ranked[0][0]["recommendation_reason"] == (
        "相关度 0.8；命中分段 2–7 秒，可直接定位使用"
    )
    assert "shared.mp4" in result["output"]
    assert result["output"].count("shared.mp4") == 1
    assert "推荐理由：相关度 0.99；命中分段 20–24 秒，可直接定位使用" in result[
        "output"
    ]


def test_material_subgraph_retrieves_and_renders_each_storyboard() -> None:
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
                "tags": ["交通"],
            },
        ),
        (
            "search_videos",
            {
                "query": "监控中心工作人员查看屏幕",
                "limit": 5,
                "granularity": "segment",
                "tags": ["安防"],
            },
        ),
    ]
    assert items[-1] == (
        "素材推荐：\n"
        "分镜 1：\n"
        "- night.mp4（标注记录 #12，分段 12.5–18.5 秒）：夜间车流驶过路口；"
        "推荐理由：相关度 0.82；命中分段 12.5–18.5 秒，可直接定位使用\n"
        "分镜 2：知识库中没有匹配的素材。"
    )


def test_material_matching_can_decompose_copy_from_earlier_in_thread(tmp_path) -> None:
    model = ScriptedSupervisorModel(
        routes=["chat", "material"],
        answers=[["已记下这段文案。"]],
        storyboards=[
            [
                {
                    "semantic_description": "清晨公园里跑步的人",
                    "domain_tags": ["日常"],
                    "duration_seconds": 5,
                    "scene": "清晨公园",
                }
            ]
        ],
    )
    retrieval = StubToolSet(
        {
            "search_videos": {
                "ok": True,
                "data": {
                    "query": "清晨公园里跑步的人",
                    "total": 0,
                    "results": [],
                },
            }
        }
    )
    checkpointer = create_agent_checkpointer(tmp_path / "agent_state.db")
    try:
        service = build_supervisor_agent_service(
            model,
            StubToolSet(),
            retrieval_tools=retrieval,
            checkpointer=checkpointer.saver,
        )
        list(
            service.stream_reply(
                "文案是：清晨，跑步的人穿过安静的公园。",
                "thread-material-history",
            )
        )
        list(
            service.stream_reply(
                "按分镜给刚才那段文案推荐素材。",
                "thread-material-history",
            )
        )
    finally:
        checkpointer.close()

    assert "文案是：清晨，跑步的人穿过安静的公园。" in model.decompose_prompts[0]
    assert "已记下这段文案。" in model.decompose_prompts[0]
    assert "按分镜给刚才那段文案推荐素材。" in model.decompose_prompts[0]
