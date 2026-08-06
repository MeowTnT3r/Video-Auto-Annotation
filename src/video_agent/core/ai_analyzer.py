import os
import logging
import base64
import json
from typing import List, Dict, Any, Optional
from pathlib import Path

# Assuming config.py and schemas.py are in the parent directory structure
from ..core.config import settings, PROMPT_TEMPLATE
from ..models.schemas import TagEnum, APIResponsePayload, VideoAnnotation
from ..utils.ai_client import AIClient, AIClientError

# Configure logging
logger = logging.getLogger(__name__)

class AIAnalysisError(Exception):
    """Custom exception for AI analysis errors."""
    pass

class AIResponseParser:
    """Parses AI model responses into annotation payloads."""

    @staticmethod
    def parse(response: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(response, dict):
            logger.warning(f"Response is not a dict: {type(response)}")
            return {"description": str(response), "tags": [], "confidence_scores": None}

        if response.get("isError"):
            content = response.get("content", [])
            error_text = ""
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    error_text += item.get("text", "")
            logger.error(f"AI tool error: {error_text}")
            return {"description": f"AI Error: {error_text}", "tags": [], "confidence_scores": None}

        if "error" in response:
            error = response["error"]
            error_msg = error.get("message", "Unknown error") if isinstance(error, dict) else str(error)
            logger.error(f"AI error response: {error_msg}")
            return {"description": f"AI Error: {error_msg}", "tags": [], "confidence_scores": None}

        if "result" in response and "content" not in response:
            result = response["result"]
            if isinstance(result, dict) and "content" in result:
                response = result
            else:
                logger.warning("No 'content' in result")
                return {"description": str(result) if result else "Empty result", "tags": [], "confidence_scores": None}

        if "content" not in response:
            logger.warning(f"No 'content' in response. Keys: {list(response.keys())}")
            return {
                "description": "No result or content in AI response",
                "tags": [],
                "confidence_scores": None,
            }

        content = response["content"]

        if not isinstance(content, list):
            logger.warning(f"Content is not a list: {type(content)}")
            return {"description": str(content), "tags": [], "confidence_scores": None}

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
            }

        combined_text = "\n".join(text_contents)
        logger.info(f"Combined text content ({len(combined_text)} chars): {combined_text[:200]}...")

        try:
            parsed = json.loads(combined_text)
            description = parsed.get("description", "")
            tags = parsed.get("tags", [])
            confidence_scores = parsed.get("confidence_scores")

            logger.info("Successfully parsed JSON response")
            logger.info(f"Description: {description[:100]}...")
            logger.info(f"Tags: {tags}")

            return {
                "description": description,
                "tags": tags if isinstance(tags, list) else [],
                "confidence_scores": confidence_scores,
            }
        except json.JSONDecodeError:
            logger.info("Response is not JSON, using as plain text")
            return {"description": combined_text, "tags": [], "confidence_scores": None}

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

def analyze_with_ai(
    video_data: Dict[str, Any],
    client: Any,
    predefined_tags: Optional[List[str]] = None
) -> Dict[str, Any]:
    """
    Analyze video using AI vision model (MiMo-V2.5).
    
    Args:
        video_data: Video processing data
        client: 分析客户端（AIClient 或实现 analyze_video_sync 的 BaseProvider）
        predefined_tags: Optional list of tag values to use in the prompt.
                        If None, falls back to TagEnum.get_all_values().
        
    Returns:
        Dictionary with analysis results
    """
    tag_values = predefined_tags if predefined_tags is not None else TagEnum.get_all_values()
    
    prompt = PROMPT_TEMPLATE.format(
        duration_seconds=video_data.get("duration_seconds", "N/A"),
        is_abnormal=str(video_data.get("is_abnormal", False)),
        max_description_words=settings.max_description_words,
        predefined_tags=", ".join(tag_values)
    )

    image_paths = video_data.get("keyframe_paths", [])

    if not image_paths:
        logger.warning(f"No keyframes for {video_data['file_path']}. Returning default result.")
        default_tag = tag_values[0] if tag_values else "normal_operation"
        return {
            "description": f"Video processed but no keyframes extracted for {video_data['file_path']}.",
            "tags": [default_tag],
            "confidence_scores": None,
        }

    try:
        logger.info(f"Sending AI request for: {video_data['file_path']}")
        result = client.analyze_video_sync(prompt, image_paths)
        
        parsed_result = AIResponseParser.parse(result)
        
        return {
            "description": parsed_result["description"],
            "tags": parsed_result["tags"],
            "confidence_scores": parsed_result.get("confidence_scores")
        }
        
    except AIClientError as e:
        logger.error(f"AI error: {e}")
        raise AIAnalysisError(f"AI error: {e}") from e
    except Exception as e:
        logger.error(f"AI analysis failed: {e}")
        raise AIAnalysisError(f"AI analysis failed: {e}") from e

def analyze_video_with_ai(
    video_data: Dict[str, Any],
    client: Optional[Any] = None,
    predefined_tags: Optional[List[str]] = None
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
        client: 分析客户端（AIClient 或实现 analyze_video_sync 的 BaseProvider）；
                为 None 时从 .env 配置创建 AIClient（仅 CLI 路径使用）。
        predefined_tags: Optional list of tag values for validation and prompt generation.
                        If None, falls back to TagEnum.get_all_values().

    Returns:
        A dictionary containing the AI analysis result:
        - "description": str (max 50 words)
        - "tags": List[str] (from predefined tags)
        - "confidence_scores": Optional[Dict[str, float]]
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

    try:
        api_response_payload = analyze_with_ai(video_data, client, predefined_tags=tag_values)
    except AIAnalysisError:
        raise
    except Exception as e:
        logger.error(f"Unexpected error during AI analysis for {video_data['file_path']}: {e}")
        raise AIAnalysisError(f"Unexpected AI analysis error: {e}") from e

    validated_tags: List[str] = []
    for tag in api_response_payload.get("tags", []):
        if tag in tag_values:
            validated_tags.append(tag)
        else:
            logger.warning(f"Tag '{tag}' not in predefined set. Skipping.")
    
    ABNORMAL_VIDEO_TAG = "abnormal_video"

    if video_data.get("is_abnormal"):
        if ABNORMAL_VIDEO_TAG not in validated_tags:
            logger.info(f"Ensuring 'abnormal_video' tag for abnormal video: {video_data['file_path']}")
            validated_tags = [ABNORMAL_VIDEO_TAG]
        else:
            validated_tags = [ABNORMAL_VIDEO_TAG]

    if not video_data.get("is_abnormal") and not validated_tags:
        logger.warning(f"No valid tags assigned to {video_data['file_path']}. Assigning default.")
        default_tag = tag_values[0] if tag_values else "normal_operation"
        validated_tags = [default_tag]

    result = {
        "description": api_response_payload.get("description", ""),
        "tags": validated_tags,
        "confidence_scores": api_response_payload.get("confidence_scores"),
        "raw_api_response": api_response_payload
    }
    
    logger.info(f"Successfully analyzed: {video_data['file_path']}")
    return result

if __name__ == '__main__':
    # Setup basic logging
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(name)s - %(message)s')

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
            "keyframe_paths": []
        }
        result = analyze_video_with_ai(test_video_data, client)
        logger.info(f"AI Test Result: {result}")
    except Exception as e:
        logger.error(f"AI test failed: {e}")
