"""
AI 客户端模块 - 使用 OpenAI 兼容 API 调用 MiMo-V2.5 视觉模型
"""
import base64
import json
import logging
import time
from typing import Dict, Any, Optional, List, cast
from pathlib import Path

from openai import OpenAI, APIError, APIConnectionError, APITimeoutError

logger = logging.getLogger(__name__)


class AIClientError(Exception):
    """AI 客户端错误"""
    pass


#: 不可重试的 API 状态码：认证失败(401)/付费配额(402)/权限不足(403)。
#: 同一凭据重发该请求必然再次失败，重试只会空耗时。
NON_RETRYABLE_STATUS_CODES = frozenset({401, 402, 403})

#: 配额耗尽的错误标识（区别于可重试的限流 429）：OpenAI 兼容端点以
#: insufficient_quota 上报计费配额耗尽，重发不会恢复。
NON_RETRYABLE_ERROR_MARKERS = ("insufficient_quota",)


def is_non_retryable_api_error(error: BaseException) -> bool:
    """
    判断 API 错误是否属于认证/权限/配额类不可重试错误。

    不可重试错误在单 Provider 内重试次数为 0，立即进入降级链尝试下一个
    Provider；超时/5xx/限流等可重试错误的重试语义与次数不受影响。
    """
    status_code = getattr(error, "status_code", None)
    if isinstance(status_code, int) and status_code in NON_RETRYABLE_STATUS_CODES:
        return True
    message = str(error).lower()
    return any(marker in message for marker in NON_RETRYABLE_ERROR_MARKERS)


class AIClient:
    """
    AI 客户端 - 使用 OpenAI 兼容 API 调用视觉模型
    
    支持 MiMo-V2.5 等 OpenAI 兼容的视觉模型
    """

    DEFAULT_TIMEOUT = 120
    MAX_RETRIES = 3
    RETRY_DELAY = 2

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.xiaomimimo.com/v1",
        model: str = "xiaomi/mimo-v2.5",
        timeout: Optional[int] = None,
    ):
        """
        初始化 AI 客户端
        
        Args:
            api_key: API 密钥
            base_url: API 基础 URL
            model: 模型名称
            timeout: 请求超时时间（秒）
        """
        if not api_key:
            raise AIClientError("API key is required")

        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        self.timeout = timeout or self.DEFAULT_TIMEOUT

        logger.info(f"Initializing AI client (model: {self.model})")
        logger.info(f"Base URL: {self.base_url}")

        try:
            self.client = OpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=self.timeout,
            )
            logger.info("AI client initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize AI client: {e}")
            raise AIClientError(f"Failed to initialize AI client: {e}")

    def _encode_image(self, image_path: str) -> str:
        """
        将图片文件编码为 base64 字符串
        
        Args:
            image_path: 图片文件路径
            
        Returns:
            base64 编码的图片字符串
        """
        try:
            with open(image_path, "rb") as image_file:
                return base64.b64encode(image_file.read()).decode("utf-8")
        except Exception as e:
            logger.error(f"Error encoding image {image_path}: {e}")
            raise AIClientError(f"Could not encode image: {image_path}") from e

    def _build_image_content(self, image_path: str) -> Dict[str, Any]:
        """
        构建图片内容块（OpenAI 格式）
        
        Args:
            image_path: 图片文件路径（本地路径或 URL）
            
        Returns:
            OpenAI 格式的图片内容块
        """
        if image_path.startswith(("http://", "https://")):
            return {
                "type": "image_url",
                "image_url": {
                    "url": image_path,
                },
            }
        else:
            # 本地文件，使用 base64 编码
            base64_image = self._encode_image(image_path)
            return {
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/jpeg;base64,{base64_image}",
                },
            }

    def analyze_image(
        self,
        prompt: str,
        image_paths: List[str],
        max_tokens: int = 1024,
    ) -> Dict[str, Any]:
        """
        分析图片并返回结果
        
        Args:
            prompt: 分析提示词
            image_paths: 图片路径列表（支持本地路径或 URL）
            max_tokens: 最大生成 token 数
            
        Returns:
            分析结果字典
        """
        if not image_paths:
            raise AIClientError("No image paths provided")

        # 构建消息内容
        content = []

        # 添加图片
        for image_path in image_paths:
            try:
                image_content = self._build_image_content(image_path)
                content.append(image_content)
            except AIClientError:
                logger.warning(f"Failed to encode image: {image_path}, skipping")
                continue

        if not content:
            raise AIClientError("No valid images to analyze")

        # 添加文本提示
        content.append({
            "type": "text",
            "text": prompt,
        })

        messages = [
            {
                "role": "user",
                "content": content,
            }
        ]

        return self._call_api(messages, max_tokens)

    def _call_api(
        self,
        messages: List[Dict[str, Any]],
        max_tokens: int = 1024,
    ) -> Dict[str, Any]:
        """
        调用 API（带重试机制）

        认证/权限/配额类不可重试错误跳过重试立即抛出，由降级链切换
        下一个 Provider（工单 M5）；超时/5xx/限流等可重试错误语义不变。

        Args:
            messages: 消息列表
            max_tokens: 最大生成 token 数

        Returns:
            API 响应结果
        """
        last_error: Optional[Exception] = None

        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                logger.info(f"API call attempt {attempt}/{self.MAX_RETRIES}")

                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=cast(Any, messages),
                    max_tokens=max_tokens,
                )

                # 提取响应内容
                if response.choices and len(response.choices) > 0:
                    result_text = response.choices[0].message.content or ""
                    logger.info(f"API call successful (attempt {attempt})")
                    logger.debug(f"Response: {result_text[:200]}...")

                    return {
                        "content": [{"type": "text", "text": result_text}],
                        "usage": {
                            "prompt_tokens": response.usage.prompt_tokens if response.usage else 0,
                            "completion_tokens": response.usage.completion_tokens if response.usage else 0,
                        },
                    }
                else:
                    raise AIClientError("Empty response from API")

            except (APIConnectionError, APITimeoutError) as e:
                last_error = e
                logger.warning(f"API connection error (attempt {attempt}): {e}")
                if attempt < self.MAX_RETRIES:
                    time.sleep(self.RETRY_DELAY * attempt)

            except APIError as e:
                last_error = e
                logger.error(f"API error (attempt {attempt}): {e}")
                if is_non_retryable_api_error(e):
                    # 认证/权限/配额类错误：同凭据重发必然再次失败，重试次数为 0，
                    # 立即失败并由降级链切换下一个 Provider（工单 M5）
                    raise AIClientError(
                        f"Non-retryable API error "
                        f"(HTTP {getattr(e, 'status_code', 'unknown')}): {e}"
                    ) from e
                if "rate_limit" in str(e).lower() and attempt < self.MAX_RETRIES:
                    time.sleep(self.RETRY_DELAY * attempt * 2)
                elif attempt < self.MAX_RETRIES:
                    time.sleep(self.RETRY_DELAY)

            except Exception as e:
                last_error = e
                logger.error(f"Unexpected error (attempt {attempt}): {e}")
                if attempt < self.MAX_RETRIES:
                    time.sleep(self.RETRY_DELAY)

        raise AIClientError(f"Failed after {self.MAX_RETRIES} retries. Last error: {last_error}")

    def analyze_video_sync(
        self,
        prompt: str,
        image_paths: List[str],
        max_tokens: int = 1024,
    ) -> Dict[str, Any]:
        """
        同步分析视频关键帧（兼容旧接口）
        
        Args:
            prompt: 分析提示词
            image_paths: 关键帧图片路径列表
            max_tokens: 最大生成 token 数
            
        Returns:
            分析结果字典
        """
        return self.analyze_image(prompt, image_paths, max_tokens)

    def close(self):
        """关闭客户端"""
        logger.info("AI client closed")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


def test_ai_connection(
    api_key: str,
    base_url: str = "https://api.xiaomimimo.com/v1",
    model: str = "xiaomi/mimo-v2.5",
) -> bool:
    """
    测试 AI 连接是否正常
    
    Args:
        api_key: API 密钥
        base_url: API 基础 URL
        model: 模型名称
        
    Returns:
        连接是否成功
    """
    try:
        client = AIClient(api_key=api_key, base_url=base_url, model=model)
        client.close()
        return True
    except Exception as e:
        logger.error(f"AI connection test failed: {e}")
        return False


if __name__ == "__main__":
    import os

    logging.basicConfig(level=logging.DEBUG)

    api_key = os.environ.get("MIMO_API_KEY", "")
    base_url = os.environ.get("MIMO_BASE_URL", "https://api.xiaomimimo.com/v1")
    model = os.environ.get("MIMO_MODEL", "xiaomi/mimo-v2.5")

    if test_ai_connection(api_key, base_url, model):
        print("AI server is accessible")
    else:
        print("AI server is not accessible")
