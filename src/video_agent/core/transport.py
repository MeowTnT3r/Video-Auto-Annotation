"""
传输策略（Transport Strategy，工单 06）。

关键帧在送入模型前按传输策略准备载荷，策略选型与 Provider capabilities 联动：
- Base64Transport：P0 默认实现——分辨率上限（长边 1024px）、JPEG 质量调参、
  按视频时长动态帧数，并把总载荷收敛到端点载荷上限内；
- UrlTransport：对象存储 URL 传输的扩展位（P4 增强项），接口已就位、本阶段不实现。

压缩失败（如文件不存在）的关键帧原样透传，不阻断标注管线。
"""
import abc
import logging
import math
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

import cv2

from ..providers.base import ProviderCapabilities

logger = logging.getLogger(__name__)


class TransportError(Exception):
    """传输策略层错误基类。"""


@dataclass
class TransportResult:
    """
    传输策略的准备产物。

    - image_paths: 送入模型的载荷（base64 策略为压缩后的本地文件路径；
      未来 URL 策略为对象存储 URL），与 keyframes 一一对齐
    - keyframes: 实际参与传输的关键帧元数据（抽帧后保留帧序号与时间戳，
      供 Prompt 按帧区间输出分段）
    - temp_dir: 压缩产物所在的临时目录（调用方负责 cleanup）
    """

    image_paths: List[str] = field(default_factory=list)
    keyframes: List[Dict[str, Any]] = field(default_factory=list)
    temp_dir: Optional[str] = None

    def cleanup(self) -> None:
        """删除压缩产生的临时目录；幂等，失败只记录日志。"""
        if self.temp_dir:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None


class TransportStrategy(abc.ABC):
    """传输策略接口：把关键帧准备为 Provider 可接收的载荷。"""

    #: 策略名称（用于日志与诊断）
    name: str = "base"

    @abc.abstractmethod
    def prepare(
        self,
        keyframes: Sequence[Dict[str, Any]],
        duration_seconds: float,
        capabilities: ProviderCapabilities,
    ) -> TransportResult:
        """
        准备关键帧载荷。

        Args:
            keyframes: 关键帧元数据列表（含 path/frame_index/fps/timestamp_seconds）
            duration_seconds: 视频时长（秒），用于动态帧数预算
            capabilities: Provider 能力声明（最大图片数 / 载荷上限等）

        Returns:
            TransportResult；调用方使用完毕后应调用其 cleanup()。
        """


def _subsample_evenly(
    items: Sequence[Dict[str, Any]], target: int
) -> List[Dict[str, Any]]:
    """均匀抽帧到 target 个，保留首尾帧以覆盖完整时间跨度。"""
    if target >= len(items) or len(items) <= 1:
        return list(items)
    if target <= 1:
        return [items[0]]
    step = (len(items) - 1) / (target - 1)
    picked: List[Dict[str, Any]] = []
    seen_indices = set()
    for i in range(target):
        index = round(i * step)
        if index not in seen_indices:
            seen_indices.add(index)
            picked.append(items[index])
    return picked


class Base64Transport(TransportStrategy):
    """
    base64 + 压缩传输策略（P0 默认实现）。

    - 分辨率上限：长边不超过 max_side_pixels（默认 1024px），保持宽高比，小图不放大
    - JPEG 质量调参：jpeg_quality（1-100）
    - 按时长动态帧数：每 seconds_per_frame 秒一帧的预算，
      再受 Provider capabilities.max_images 约束
    - 载荷收敛：总载荷（按 base64 编码膨胀 4/3 估算）超过
      capabilities.max_payload_bytes 时，先逐步降低 JPEG 质量，
      仍超限则均匀减帧，直到落入上限（至少保留 1 帧）
    """

    name = "base64"

    #: 载荷收敛时的 JPEG 质量下限
    MIN_QUALITY = 20
    #: 每轮收敛的质量步长
    QUALITY_STEP = 20
    #: 降分辨率兜底的长边下限（低于此值不再缩小）
    MIN_SIDE_PIXELS = 64
    #: base64 编码相对原始字节的膨胀系数
    BASE64_EXPANSION = 4 / 3

    def __init__(
        self,
        max_side_pixels: int = 1024,
        jpeg_quality: int = 80,
        seconds_per_frame: float = 2.0,
    ):
        if not 1 <= jpeg_quality <= 100:
            raise TransportError(f"jpeg_quality must be in [1, 100], got {jpeg_quality}")
        self.max_side_pixels = max(1, max_side_pixels)
        self.jpeg_quality = jpeg_quality
        self.seconds_per_frame = max(0.1, seconds_per_frame)

    def frame_budget(
        self, duration_seconds: float, capabilities: ProviderCapabilities
    ) -> int:
        """按视频时长计算帧数预算：每 seconds_per_frame 秒一帧，至少 1 帧；
        时长未知时不做动态抽帧，仅受最大图片数约束。"""
        if duration_seconds <= 0:
            return capabilities.max_images
        budget = max(1, math.ceil(duration_seconds / self.seconds_per_frame))
        return min(budget, capabilities.max_images)

    def prepare(
        self,
        keyframes: Sequence[Dict[str, Any]],
        duration_seconds: float,
        capabilities: ProviderCapabilities,
    ) -> TransportResult:
        if not keyframes:
            return TransportResult()

        target = self.frame_budget(duration_seconds, capabilities)
        selected = _subsample_evenly(list(keyframes), target)

        temp_dir = tempfile.mkdtemp(prefix="transport_")
        result = TransportResult(temp_dir=temp_dir)
        quality = self.jpeg_quality
        try:
            selected, quality = self._fit_payload(selected, temp_dir, capabilities, quality)
            result.keyframes = selected
            result.image_paths = [kf["path"] for kf in selected]
        except Exception:
            result.cleanup()
            raise

        if quality != self.jpeg_quality:
            logger.info(
                f"Base64 transport converged payload with quality "
                f"{self.jpeg_quality} -> {quality} ({len(selected)} frames)"
            )
        logger.debug(
            f"Base64 transport prepared {len(selected)}/{len(keyframes)} frames "
            f"(target={target}, quality={quality})"
        )
        return result

    def _fit_payload(
        self,
        selected: List[Dict[str, Any]],
        temp_dir: str,
        capabilities: ProviderCapabilities,
        quality: int,
    ) -> tuple:
        """
        压缩并收敛载荷到 capabilities.max_payload_bytes 内。

        收敛顺序：降 JPEG 质量 → 均匀减帧 → 降分辨率兜底，
        直到落入上限（至少保留 1 帧）。压缩失败的帧原样透传。

        Returns:
            (压缩后元数据列表, 最终 JPEG 质量)。
        """
        limit = capabilities.max_payload_bytes
        long_side = self.max_side_pixels
        encoded = self._compress_all(selected, temp_dir, quality, long_side)

        while limit > 0 and self._payload_bytes(encoded) > limit:
            if quality > self.MIN_QUALITY:
                quality = max(self.MIN_QUALITY, quality - self.QUALITY_STEP)
            elif len(selected) > 1:
                selected = _subsample_evenly(selected, max(1, len(selected) // 2))
            elif long_side > self.MIN_SIDE_PIXELS:
                long_side = max(self.MIN_SIDE_PIXELS, long_side // 2)
            else:
                break
            encoded = self._compress_all(selected, temp_dir, quality, long_side)

        compressed: List[Dict[str, Any]] = []
        for kf, new_path in zip(selected, encoded):
            new_kf = dict(kf)
            new_kf["path"] = new_path
            compressed.append(new_kf)
        return compressed, quality

    def _compress_all(
        self,
        keyframes: List[Dict[str, Any]],
        temp_dir: str,
        quality: int,
        long_side: int,
    ) -> List[str]:
        return [
            self._compress_frame(kf, temp_dir, index, quality, long_side)
            for index, kf in enumerate(keyframes)
        ]

    def _compress_frame(
        self,
        keyframe: Dict[str, Any],
        temp_dir: str,
        index: int,
        quality: int,
        long_side: int,
    ) -> str:
        """
        压缩单帧：长边缩到指定上限内并以指定质量编码 JPEG。
        读取或编码失败时原样透传原路径，不阻断管线。
        """
        source_path = str(keyframe.get("path", ""))
        try:
            image = cv2.imread(source_path)
            if image is None:
                logger.warning(f"Transport: cannot read frame, passing through: {source_path}")
                return source_path

            height, width = image.shape[:2]
            current_long_side = max(height, width)
            if current_long_side > long_side:
                scale = long_side / float(current_long_side)
                new_size = (max(1, int(width * scale)), max(1, int(height * scale)))
                image = cv2.resize(image, new_size, interpolation=cv2.INTER_AREA)

            out_path = os.path.join(temp_dir, f"transport_{index:03d}_q{quality}.jpg")
            ok = cv2.imwrite(
                out_path, image, [cv2.IMWRITE_JPEG_QUALITY, quality]
            )
            if not ok:
                logger.warning(f"Transport: failed to write compressed frame: {out_path}")
                return source_path
            return out_path
        except Exception as e:
            logger.warning(f"Transport: compression failed for {source_path}: {e}")
            return source_path

    @classmethod
    def _payload_bytes(cls, encoded_paths: Sequence[str]) -> int:
        """估算载荷字节数：文件字节 * base64 膨胀系数。"""
        total = 0
        for path in encoded_paths:
            try:
                total += os.path.getsize(path)
            except OSError:
                continue
        return int(total * cls.BASE64_EXPANSION)


class UrlTransport(TransportStrategy):
    """
    对象存储 URL 传输扩展位（P4 增强项，本票不实现）。

    接口与 Base64Transport 一致：届时把关键帧上传到对象存储并返回 URL 列表，
    管线无需改动即可按 capabilities 切换到该策略。
    """

    name = "url"

    def prepare(
        self,
        keyframes: Sequence[Dict[str, Any]],
        duration_seconds: float,
        capabilities: ProviderCapabilities,
    ) -> TransportResult:
        raise NotImplementedError(
            "URL transport (object storage) is planned for P4; "
            "the interface is reserved but not implemented in P0."
        )


def select_transport_strategy(
    capabilities: ProviderCapabilities,
    max_side_pixels: int = 1024,
    jpeg_quality: int = 80,
    seconds_per_frame: float = 2.0,
) -> TransportStrategy:
    """
    按 Provider capabilities 选择传输策略。

    - 支持图片 base64 → Base64Transport（P0 默认）
    - 仅支持图片/视频 URL → UrlTransport（扩展位，使用时抛 NotImplementedError）
    - 均不支持 → TransportError
    """
    if capabilities.supports_image_base64:
        return Base64Transport(
            max_side_pixels=max_side_pixels,
            jpeg_quality=jpeg_quality,
            seconds_per_frame=seconds_per_frame,
        )
    if capabilities.supports_image_url or capabilities.supports_video_url:
        return UrlTransport()
    raise TransportError(
        "Provider supports neither image base64 nor URL input; "
        "no transport strategy available."
    )
