import os
import logging
import base64
import json
from typing import List, Dict, Any, Optional, Tuple
from pathlib import Path

# Assuming config.py and schemas.py are in the parent directory structure
from ..core.config import settings, PROMPT_TEMPLATE
from ..models.schemas import TagEnum, APIResponsePayload, VideoAnnotation
from ..providers.base import BaseProvider, ProviderCapabilities
from ..providers.openai_compat import OPENAI_COMPATIBLE_CAPABILITIES
from ..utils.ai_client import AIClient, AIClientError
from .transport import TransportResult, select_transport_strategy
from ..input_limits import (
    DomainInputValidationError,
    validate_annotation_record_content,
    validate_segments as validate_domain_segments,
)

# Configure logging
logger = logging.getLogger(__name__)


class AIAnalysisError(Exception):
    """Custom exception for AI analysis errors."""

    pass


class AIResponseParser:
    """Parses AI model responses into annotation payloads."""

    @staticmethod
    def validate_segments(raw_segments: Any) -> List[Dict[str, Any]]:
        """
        校验并规范化模型输出的分段（Segment）列表。

        集合中任一分段非法时整组判为解析失败，由上层进行有限重试并在
        耗尽后明确降级为空分段，避免不可观察的逐项截断。
        """
        try:
            return validate_domain_segments(raw_segments)
        except DomainInputValidationError as error:
            logger.warning("模型分段集合无效，将重试或整组降级为空分段: %s", error)
            return []

    @staticmethod
    def parse(response: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(response, dict):
            logger.warning(f"Response is not a dict: {type(response)}")
            return {
                "description": str(response),
                "tags": [],
                "confidence_scores": None,
                "segments": [],
                "segments_parsed": False,
            }

        if response.get("isError"):
            content = response.get("content", [])
            error_text = ""
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    error_text += item.get("text", "")
            logger.error(f"AI tool error: {error_text}")
            return {
                "description": f"AI Error: {error_text}",
                "tags": [],
                "confidence_scores": None,
                "segments": [],
                "segments_parsed": True,
            }

        if "error" in response:
            error = response["error"]
            error_msg = (
                error.get("message", "Unknown error") if isinstance(error, dict) else str(error)
            )
            logger.error(f"AI error response: {error_msg}")
            return {
                "description": f"AI Error: {error_msg}",
                "tags": [],
                "confidence_scores": None,
                "segments": [],
                "segments_parsed": True,
            }

        if "result" in response and "content" not in response:
            result = response["result"]
            if isinstance(result, dict) and "content" in result:
                response = result
            else:
                logger.warning("No 'content' in result")
                return {
                    "description": str(result) if result else "Empty result",
                    "tags": [],
                    "confidence_scores": None,
                    "segments": [],
                    "segments_parsed": False,
                }

        if "content" not in response:
            logger.warning(f"No 'content' in response. Keys: {list(response.keys())}")
            return {
                "description": "No result or content in AI response",
                "tags": [],
                "confidence_scores": None,
                "segments": [],
                "segments_parsed": False,
            }

        content = response["content"]

        if not isinstance(content, list):
            logger.warning(f"Content is not a list: {type(content)}")
            return {
                "description": str(content),
                "tags": [],
                "confidence_scores": None,
                "segments": [],
                "segments_parsed": False,
            }

        text_contents = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text", "")
                if text:
                    text_contents.append(text)

        if not text_contents:
            logger.warning("No text content found in AI response")
            return {
                "description": "No text content in AI response",
                "tags": [],
                "confidence_scores": None,
                "segments": [],
                "segments_parsed": False,
            }

        combined_text = "\n".join(text_contents)
        logger.info(f"Combined text content ({len(combined_text)} chars): {combined_text[:200]}...")

        try:
            parsed = json.loads(combined_text)
            if not isinstance(parsed, dict):
                # 合法 JSON 但非对象（如裸分段数组）：视为未按分段格式输出，
                # 回退纯文本路径交由上层重试/降级，不抛异常阻断任务
                raise json.JSONDecodeError("response JSON is not an object", combined_text, 0)
            raw_description = parsed.get("description")
            if isinstance(raw_description, str):
                description = raw_description
            elif raw_description is None:
                description = combined_text
            else:
                description = str(raw_description)
            tags = parsed.get("tags", [])
            confidence_scores = parsed.get("confidence_scores")
            segments = AIResponseParser.validate_segments(parsed.get("segments"))

            logger.info("Successfully parsed JSON response")
            logger.info(f"Description: {description[:100]}...")
            logger.info(f"Tags: {tags}")
            logger.info(f"Segments: {len(segments)}")

            return {
                "description": description,
                "tags": tags if isinstance(tags, list) else [],
                "confidence_scores": confidence_scores,
                "segments": segments,
                # 空分段视为模型未按分段格式输出，交由上层重试/降级
                "segments_parsed": bool(segments),
            }
        except json.JSONDecodeError:
            logger.info("Response is not JSON, using as plain text")
            return {
                "description": combined_text,
                "tags": [],
                "confidence_scores": None,
                "segments": [],
                "segments_parsed": False,
            }


def encode_image(image_path: str) -> str:
    """
    Encodes an image file to a base64 string.
    """
    try:
        with open(image_path, "rb") as image_file:
            return base64.b64encode(image_file.read()).decode("utf-8")
    except Exception as e:
        logger.error(f"Error encoding image {image_path}: {e}")
        raise AIAnalysisError(f"Could not encode image: {image_path}") from e


def build_keyframe_info(video_data: Dict[str, Any]) -> str:
    """
    将关键帧元数据（帧序号 + 时间戳）渲染为 Prompt 片段，
    供模型按帧区间输出分段（Segment）。
    """
    keyframes = video_data.get("keyframes") or []
    if not keyframes:
        return "N/A"
    lines = []
    for i, kf in enumerate(keyframes, start=1):
        frame_index = kf.get("frame_index", "?")
        timestamp = kf.get("timestamp_seconds", "?")
        lines.append(f"{i}. frame_index={frame_index}, timestamp_seconds={timestamp}")
    return "\n".join(lines)


def analyze_with_ai(
    video_data: Dict[str, Any], client: Any, predefined_tags: Optional[List[str]] = None
) -> Dict[str, Any]:
    """
    Analyze video using AI vision model (MiMo-V2.5).

    Args:
        video_data: Video processing data（含关键帧元数据：帧序号/fps/时间戳）
        client: 分析客户端（AIClient 或 BaseProvider）
        predefined_tags: Optional list of tag values to use in the prompt.
                        If None, falls back to TagEnum.get_all_values().

    Returns:
        Dictionary with analysis results（含 segments 与 segments_parsed 标志）
    """
    tag_values = predefined_tags if predefined_tags is not None else TagEnum.get_all_values()

    prompt = PROMPT_TEMPLATE.format(
        duration_seconds=video_data.get("duration_seconds", "N/A"),
        is_abnormal=str(video_data.get("is_abnormal", False)),
        max_description_words=settings.max_description_words,
        predefined_tags=", ".join(tag_values),
        keyframe_info=build_keyframe_info(video_data),
    )

    image_paths = video_data.get("keyframe_paths", [])

    if not image_paths:
        logger.warning(f"No keyframes for {video_data['file_path']}. Returning default result.")
        default_tag = tag_values[0] if tag_values else "normal_operation"
        return {
            "description": f"Video processed but no keyframes extracted for {video_data['file_path']}.",
            "tags": [default_tag],
            "confidence_scores": None,
            "segments": [],
            "segments_parsed": True,
        }

    try:
        logger.info(f"Sending AI request for: {video_data['file_path']}")
        if isinstance(client, BaseProvider):
            provider_result = client.analyze(prompt, image_paths)
            segments = provider_result.get("segments", [])
            return {
                "description": provider_result.get("description", ""),
                "tags": provider_result.get("tags", []),
                "confidence_scores": provider_result.get("confidence"),
                "segments": segments,
                "segments_parsed": bool(segments),
            }

        raw_result = client.analyze_video_sync(prompt, image_paths)
        parsed_result = AIResponseParser.parse(raw_result)

        return {
            "description": parsed_result["description"],
            "tags": parsed_result["tags"],
            "confidence_scores": parsed_result.get("confidence_scores"),
            "segments": parsed_result.get("segments", []),
            "segments_parsed": parsed_result.get("segments_parsed", False),
        }

    except AIClientError as e:
        logger.error(f"AI error: {e}")
        raise AIAnalysisError(f"AI error: {e}") from e
    except Exception as e:
        logger.error(f"AI analysis failed: {e}")
        raise AIAnalysisError(f"AI analysis failed: {e}") from e


def prepare_transport_payload(
    video_data: Dict[str, Any],
    client: Any,
) -> Tuple[Dict[str, Any], TransportResult]:
    """
    按 Provider capabilities 选择传输策略并在送入模型前准备关键帧载荷（工单 06）。

    返回 (传输后的 video_data 视图, TransportResult)：
    - 视图中的 keyframes / keyframe_paths 替换为压缩与抽帧后的产物，
      Prompt 的关键帧信息与实发帧保持一致
    - 客户端未声明 capabilities（如旧 AIClient）时按 OpenAI 兼容默认能力处理
    - 调用方使用完毕后应调用 TransportResult.cleanup() 清理压缩临时文件
    """
    capabilities = getattr(client, "capabilities", None)
    if not isinstance(capabilities, ProviderCapabilities):
        capabilities = OPENAI_COMPATIBLE_CAPABILITIES

    strategy = select_transport_strategy(
        capabilities,
        max_side_pixels=settings.transport_max_side_pixels,
        jpeg_quality=settings.transport_jpeg_quality,
        seconds_per_frame=settings.transport_seconds_per_frame,
    )
    prepared = strategy.prepare(
        video_data.get("keyframes") or [],
        float(video_data.get("duration_seconds") or 0.0),
        capabilities,
    )

    transport_view = dict(video_data)
    transport_view["keyframes"] = prepared.keyframes
    transport_view["keyframe_paths"] = prepared.image_paths
    logger.info(
        f"Transport strategy '{strategy.name}' prepared "
        f"{len(prepared.image_paths)} frame(s) for {video_data.get('file_path')}"
    )
    return transport_view, prepared


def analyze_video_with_ai(
    video_data: Dict[str, Any],
    client: Optional[Any] = None,
    predefined_tags: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Analyzes video data using AI vision model (MiMo-V2.5).

    Args:
        video_data: A dictionary containing processed video information from video_processor.
                    Expected keys:
                    - "file_path": str
                    - "is_abnormal": bool
                    - "abnormality_reason": Optional[str]
                    - "duration_seconds": Optional[float]
                    - "keyframe_paths": List[str]
        client: 分析客户端（AIClient 或 BaseProvider）；
                为 None 时从 .env 配置创建 AIClient（仅 CLI 路径使用）。
        predefined_tags: Optional list of tag values for validation and prompt generation.
                        If None, falls back to TagEnum.get_all_values().

    Returns:
        A dictionary containing the AI analysis result:
        - "description": str (max 50 words)
        - "tags": List[str] (from predefined tags)
        - "confidence_scores": Optional[Dict[str, float]]
        - "segments": List[Dict] (分段列表；降级或旧格式时为空)
        - "raw_api_response": Optional[dict] (The raw response from AI provider)
    """
    tag_values = predefined_tags if predefined_tags is not None else TagEnum.get_all_values()

    if client is None:
        try:
            client = AIClient(
                api_key=settings.mimo_api_key,
                base_url=settings.mimo_base_url,
                model=settings.mimo_model,
            )
        except Exception as e:
            logger.error(f"Failed to initialize AI client: {e}")
            raise AIAnalysisError("AI client initialization failed.") from e

    # 分段解析失败在重试内计一次失败；重试耗尽后降级为
    # “整段描述 + segments 为空”，任务仍成功（工单 04）
    max_attempts = max(1, settings.segment_parse_max_attempts)
    api_response_payload: Dict[str, Any] = {}
    # 关键帧按传输策略压缩一次，重试期间复用同一份载荷（工单 06）
    transport_view, prepared = prepare_transport_payload(video_data, client)
    try:
        for attempt in range(1, max_attempts + 1):
            api_response_payload = analyze_with_ai(
                transport_view, client, predefined_tags=tag_values
            )
            if api_response_payload.get("segments_parsed"):
                try:
                    validate_annotation_record_content(
                        api_response_payload.get("description"),
                        api_response_payload.get("tags", []),
                        api_response_payload.get("segments", []),
                        duration_seconds=video_data.get("duration_seconds"),
                    )
                except DomainInputValidationError as error:
                    logger.warning("模型返回的标注记录或分段集合无效，将重试或降级: %s", error)
                    api_response_payload["segments_parsed"] = False
            if api_response_payload.get("segments_parsed"):
                break
            if attempt < max_attempts:
                logger.warning(
                    f"Segment format not parsed for {video_data['file_path']} "
                    f"(attempt {attempt}/{max_attempts}), retrying..."
                )
    except AIAnalysisError:
        raise
    except Exception as e:
        logger.error(f"Unexpected error during AI analysis for {video_data['file_path']}: {e}")
        raise AIAnalysisError(f"Unexpected AI analysis error: {e}") from e
    finally:
        prepared.cleanup()

    if api_response_payload.get("segments_parsed"):
        segments = api_response_payload.get("segments", [])
    else:
        segments = []
        logger.warning(
            f"Segment parsing failed after {max_attempts} attempts for "
            f"{video_data['file_path']}; degrading to whole-video description "
            f"with empty segments. Task continues as successful."
        )

    validated_tags: List[str] = []
    for tag in api_response_payload.get("tags", []):
        if tag in tag_values:
            validated_tags.append(tag)
        else:
            logger.warning(f"Tag '{tag}' not in predefined set. Skipping.")

    ABNORMAL_VIDEO_TAG = "abnormal_video"

    if video_data.get("is_abnormal"):
        if ABNORMAL_VIDEO_TAG not in validated_tags:
            logger.info(
                f"Ensuring 'abnormal_video' tag for abnormal video: {video_data['file_path']}"
            )
            validated_tags = [ABNORMAL_VIDEO_TAG]
        else:
            validated_tags = [ABNORMAL_VIDEO_TAG]

    if not video_data.get("is_abnormal") and not validated_tags:
        logger.warning(f"No valid tags assigned to {video_data['file_path']}. Assigning default.")
        default_tag = tag_values[0] if tag_values else "normal_operation"
        validated_tags = [default_tag]

    try:
        description, validated_tags, segments = validate_annotation_record_content(
            api_response_payload.get("description", ""),
            validated_tags,
            segments,
            duration_seconds=video_data.get("duration_seconds"),
        )
    except DomainInputValidationError as error:
        raise AIAnalysisError(f"模型返回的标注记录内容无效: {error}") from error

    result = {
        "description": description,
        "tags": validated_tags,
        "confidence_scores": api_response_payload.get("confidence_scores"),
        "segments": segments,
        "raw_api_response": api_response_payload,
    }

    logger.info(f"Successfully analyzed: {video_data['file_path']}")
    return result


if __name__ == "__main__":
    # Setup basic logging
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s"
    )

    # Test with MiMo
    logger.info(f"Testing with MiMo ({settings.mimo_model})")
    try:
        client = AIClient(
            api_key=settings.mimo_api_key,
            base_url=settings.mimo_base_url,
            model=settings.mimo_model,
        )
        # Test data
        test_video_data = {
            "file_path": "test_video.mp4",
            "is_abnormal": False,
            "duration_seconds": 10.0,
            "keyframe_paths": [],
        }
        result = analyze_video_with_ai(test_video_data, client)
        logger.info(f"AI Test Result: {result}")
    except Exception as e:
        logger.error(f"AI test failed: {e}")
