"""Serial material-matching subgraph: script breakdown first, retrieval next."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import StreamWriter

from ..secret_store import redact_sensitive_fields


MATERIAL_DECOMPOSITION_SYSTEM_PROMPT = (
    "你是视频剪辑的分镜拆解助手。把用户脚本拆成可独立检索素材的分镜，"
    "只输出 JSON 对象，格式为 {\"storyboards\": [{\"semantic_description\": "
    "\"用于检索的语义描述\", \"domain_tags\": [\"领域标签\"], "
    "\"duration_seconds\": 5, \"scene\": \"场景\"}]}。"
    "不要省略任何字段；无法判断时 domain_tags 使用空列表，duration_seconds 使用 null。"
)


class StoryboardQuery(TypedDict):
    """One visible, structured material query produced from a script."""

    semantic_description: str
    domain_tags: list[str]
    duration_seconds: float | None
    scene: str


class MaterialMatchingModel(Protocol):
    """Structured LLM boundary required by the material-matching subgraph."""

    def decompose_storyboards(self, prompt: str) -> Sequence[Any]: ...


class MaterialMatchingToolSet(Protocol):
    """Knowledge-base tool boundary reused from the retrieval sub-agent."""

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


class MaterialMatchingState(TypedDict, total=False):
    """Public input/output state of the material-matching subgraph."""

    script: str
    storyboards: list[StoryboardQuery]
    matches: list[dict[str, Any]]
    output: str


def _valid_storyboard(value: Any) -> StoryboardQuery | None:
    if not isinstance(value, dict):
        return None
    description = value.get("semantic_description")
    tags = value.get("domain_tags")
    duration = value.get("duration_seconds")
    scene = value.get("scene")
    if not isinstance(description, str) or not description.strip():
        return None
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        return None
    if isinstance(duration, bool) or (
        duration is not None and not isinstance(duration, (int, float))
    ):
        return None
    if not isinstance(scene, str):
        return None
    return {
        "semantic_description": description.strip(),
        "domain_tags": [tag.strip() for tag in tags if tag.strip()],
        "duration_seconds": float(duration) if duration is not None else None,
        "scene": scene.strip(),
    }


def normalize_storyboards(values: Sequence[Any]) -> list[StoryboardQuery]:
    """Discard malformed model items before they reach knowledge-base tools."""
    storyboards: list[StoryboardQuery] = []
    for value in values:
        storyboard = _valid_storyboard(value)
        if storyboard is not None:
            storyboards.append(storyboard)
    return storyboards


def _format_duration(value: float | None) -> str:
    return "未指定" if value is None else f"{value:g} 秒"


def render_storyboard_plan(storyboards: Sequence[StoryboardQuery]) -> str:
    """Render the structured breakdown so the retrieval intent is observable."""
    if not storyboards:
        return "未能从文案中拆解出可检索的分镜。"
    lines = ["分镜拆解："]
    for index, storyboard in enumerate(storyboards, start=1):
        tags = "、".join(storyboard["domain_tags"]) or "未指定"
        scene = storyboard["scene"] or "未指定"
        lines.append(
            f"{index}. 语义描述：{storyboard['semantic_description']}；"
            f"领域标签：{tags}；时长："
            f"{_format_duration(storyboard['duration_seconds'])}；场景：{scene}"
        )
    return "\n".join(lines)


def _format_seconds(value: Any) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def _render_candidate(result: dict[str, Any]) -> str:
    file_name = str(result.get("file_name") or "未知文件")
    annotation_id = result.get("annotation_id")
    start = result.get("start_seconds")
    end = result.get("end_seconds")
    if start is not None and end is not None:
        location = f"，分段 {_format_seconds(start)}–{_format_seconds(end)} 秒"
    else:
        location = "，未提供分段时间"
    description = str(result.get("segment_description") or "命中相关素材")
    return f"- {file_name}（标注记录 #{annotation_id}{location}）：{description}"


def render_material_matches(matches: Sequence[dict[str, Any]]) -> str:
    """Render candidates under their source storyboard, including empty hits."""
    lines = ["素材推荐："]
    for index, match in enumerate(matches, start=1):
        result = match.get("result")
        if not isinstance(result, dict) or not result.get("ok"):
            error = result.get("error") if isinstance(result, dict) else None
            lines.append(f"分镜 {index}：检索失败：{error or '请稍后重试。'}")
            continue
        data = result.get("data")
        candidates = data.get("results") if isinstance(data, dict) else None
        if not isinstance(candidates, list) or not candidates:
            lines.append(f"分镜 {index}：知识库中没有匹配的素材。")
            continue
        lines.append(f"分镜 {index}：")
        lines.extend(
            _render_candidate(candidate)
            for candidate in candidates
            if isinstance(candidate, dict)
        )
    return "\n".join(lines)


def build_material_matching_subgraph(
    model: MaterialMatchingModel,
    retrieval_tools: MaterialMatchingToolSet,
):
    """Build the independently testable material-matching subgraph skeleton."""

    def decompose(
        state: MaterialMatchingState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        storyboards = normalize_storyboards(
            model.decompose_storyboards(state.get("script", ""))
        )
        output = render_storyboard_plan(storyboards)
        writer(output)
        return {"storyboards": storyboards, "output": output}

    def retrieve(
        state: MaterialMatchingState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        storyboards = state.get("storyboards", [])
        if not storyboards:
            return {"matches": []}
        matches: list[dict[str, Any]] = []
        for storyboard in storyboards:
            arguments = {
                "query": storyboard["semantic_description"],
                "limit": 5,
                "granularity": "segment",
            }
            writer(
                {
                    "type": "tool_call_start",
                    "name": "search_videos",
                    "arguments": arguments,
                }
            )
            result = retrieval_tools.execute("search_videos", arguments)
            safe_result = redact_sensitive_fields(result)
            writer(
                {
                    "type": "tool_call_result",
                    "name": "search_videos",
                    "result": safe_result,
                }
            )
            matches.append({"storyboard": storyboard, "result": safe_result})
        output = render_material_matches(matches)
        writer(output)
        return {"matches": matches, "output": output}

    builder = StateGraph(MaterialMatchingState)
    builder.add_node("decompose", decompose)
    builder.add_node("retrieve", retrieve)
    builder.add_edge(START, "decompose")
    builder.add_edge("decompose", "retrieve")
    builder.add_edge("retrieve", END)
    return builder.compile()
