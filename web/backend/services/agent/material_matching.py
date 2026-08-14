"""Material-matching subgraph: storyboard breakdown and parallel retrieval."""

from __future__ import annotations

from collections.abc import Sequence
from operator import add
from typing import Annotated, Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, StreamWriter

from ..secret_store import redact_sensitive_fields


MATERIAL_DECOMPOSITION_SYSTEM_PROMPT = (
    "你是视频剪辑的分镜拆解助手。把用户脚本拆成可独立检索素材的分镜，"
    "只输出 JSON 对象，格式为 {\"storyboards\": [{\"semantic_description\": "
    "\"用于检索的语义描述\", \"domain_tags\": [\"领域标签\"], "
    "\"duration_seconds\": 5, \"scene\": \"场景\"}]}。"
    "不要省略任何字段；无法判断时 domain_tags 使用空列表，duration_seconds 使用 null。"
)

# Fetch the tool's maximum page so cross-storyboard de-duplication can backfill
# each final Top-N list instead of exhausting a five-item tracer result.
MATERIAL_SEARCH_LIMIT = 20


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
    top_n: int
    storyboards: list[StoryboardQuery]
    raw_matches: Annotated[list[dict[str, Any]], add]
    matches: list[dict[str, Any]]
    output: str


class MaterialRetrievalState(TypedDict):
    """One parallel retrieval packet emitted for a storyboard."""

    storyboard_index: int
    storyboard: StoryboardQuery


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
    reason = str(result.get("recommendation_reason") or "与分镜检索意图相关")
    return (
        f"- {file_name}（标注记录 #{annotation_id}{location}）：{description}；"
        f"推荐理由：{reason}"
    )


def _optional_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _segment_range(candidate: dict[str, Any]) -> tuple[float, float] | None:
    start = _optional_float(candidate.get("start_seconds"))
    end = _optional_float(candidate.get("end_seconds"))
    if start is None or end is None or end <= start:
        return None
    return start, end


def _availability(candidate: dict[str, Any]) -> int:
    """Score deterministic editing usability without inventing new metadata."""
    score = 0
    if str(candidate.get("file_name") or "").strip():
        score += 1
    if str(candidate.get("segment_description") or "").strip():
        score += 1
    if _segment_range(candidate) is not None:
        score += 2
    return score


def _recommendation_reason(candidate: dict[str, Any]) -> str:
    relevance = _optional_float(candidate.get("relevance"))
    relevance_text = "未知" if relevance is None else f"{relevance:g}"
    segment_range = _segment_range(candidate)
    if segment_range is None:
        availability_text = "未提供完整分段时间，使用前需确认定位"
    else:
        start, end = segment_range
        availability_text = (
            f"命中分段 {_format_seconds(start)}–{_format_seconds(end)} 秒，可直接定位使用"
        )
    return f"相关度 {relevance_text}；{availability_text}"


def _material_identity(candidate: dict[str, Any]) -> tuple[str, str] | None:
    annotation_id = candidate.get("annotation_id")
    if annotation_id is not None:
        return "annotation", str(annotation_id)
    file_name = str(candidate.get("file_name") or "").strip()
    return ("file", file_name) if file_name else None


def _rank_and_deduplicate(
    matches: Sequence[dict[str, Any]],
    top_n: int,
) -> list[dict[str, Any]]:
    """Allocate each material to its strongest storyboard, then cap each list."""
    ordered_matches = sorted(
        matches,
        key=lambda match: match.get("storyboard_index", 0),
    )
    candidates: list[tuple[float, int, int, int, dict[str, Any]]] = []
    for match_position, match in enumerate(ordered_matches):
        result = match.get("result")
        data = result.get("data") if isinstance(result, dict) else None
        values = data.get("results") if isinstance(data, dict) else None
        if not isinstance(values, list):
            continue
        for candidate_position, candidate in enumerate(values):
            if not isinstance(candidate, dict):
                continue
            relevance = _optional_float(candidate.get("relevance"))
            candidates.append(
                (
                    relevance if relevance is not None else float("-inf"),
                    _availability(candidate),
                    match_position,
                    candidate_position,
                    candidate,
                )
            )

    candidates.sort(
        key=lambda item: (-item[0], -item[1], item[2], item[3])
    )
    selected: dict[int, list[dict[str, Any]]] = {
        index: [] for index in range(len(ordered_matches))
    }
    seen_materials: set[tuple[str, str]] = set()
    for _, _, match_position, _, candidate in candidates:
        if len(selected[match_position]) >= top_n:
            continue
        identity = _material_identity(candidate)
        if identity is not None and identity in seen_materials:
            continue
        recommended = dict(candidate)
        recommended["recommendation_reason"] = _recommendation_reason(candidate)
        selected[match_position].append(recommended)
        if identity is not None:
            seen_materials.add(identity)

    ranked_matches: list[dict[str, Any]] = []
    for match_position, match in enumerate(ordered_matches):
        ranked_match = dict(match)
        result = match.get("result")
        if isinstance(result, dict) and result.get("ok"):
            ranked_result = dict(result)
            data = result.get("data")
            ranked_data = dict(data) if isinstance(data, dict) else {}
            ranked_data["results"] = selected[match_position]
            ranked_data["total"] = len(selected[match_position])
            ranked_result["data"] = ranked_data
            ranked_match["result"] = ranked_result
        ranked_matches.append(ranked_match)
    return ranked_matches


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

    def fan_out_retrievals(
        state: MaterialMatchingState,
    ) -> list[Send] | str:
        storyboards = state.get("storyboards", [])
        if not storyboards:
            return "rank"
        return [
            Send(
                "retrieve",
                {"storyboard_index": index, "storyboard": storyboard},
            )
            for index, storyboard in enumerate(storyboards)
        ]

    def retrieve(
        state: MaterialRetrievalState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        storyboard = state["storyboard"]
        arguments = {
            "query": storyboard["semantic_description"],
            "limit": MATERIAL_SEARCH_LIMIT,
            "granularity": "segment",
        }
        if storyboard["domain_tags"]:
            arguments["tags"] = storyboard["domain_tags"]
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
        return {
            "raw_matches": [
                {
                    "storyboard_index": state["storyboard_index"],
                    "storyboard": storyboard,
                    "result": safe_result,
                }
            ]
        }

    def rank(
        state: MaterialMatchingState,
        writer: StreamWriter,
    ) -> dict[str, object]:
        requested_top_n = state.get("top_n", 3)
        top_n = (
            requested_top_n
            if isinstance(requested_top_n, int)
            and not isinstance(requested_top_n, bool)
            and 1 <= requested_top_n <= 5
            else 3
        )
        matches = _rank_and_deduplicate(state.get("raw_matches", []), top_n)
        output = render_material_matches(matches)
        writer(output)
        return {"matches": matches, "output": output}

    builder = StateGraph(MaterialMatchingState)
    builder.add_node("decompose", decompose)
    builder.add_node("retrieve", retrieve)
    builder.add_node("rank", rank)
    builder.add_edge(START, "decompose")
    builder.add_conditional_edges(
        "decompose",
        fan_out_retrievals,
        ["retrieve", "rank"],
    )
    builder.add_edge("retrieve", "rank")
    builder.add_edge("rank", END)
    return builder.compile()
