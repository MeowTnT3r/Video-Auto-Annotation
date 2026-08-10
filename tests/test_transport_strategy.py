"""
工单 06 — 接缝 1/2 测试：传输策略接口、capabilities 驱动选型、
base64 压缩（分辨率上限 / JPEG 质量 / 按时长动态帧数 / 载荷上限）、
URL 传输扩展位。

只测外部可观察行为；AI 调用一律以假客户端替代，测试不触网。
"""

import json
import os
import sys
import shutil
import tempfile
from typing import Any, Dict, List

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

try:
    import cv2
    import numpy as np
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False

from src.video_agent.core.transport import (
    TransportError,
    TransportResult,
    Base64Transport,
    UrlTransport,
    select_transport_strategy,
)
from src.video_agent.core.ai_analyzer import analyze_video_with_ai
from src.video_agent.providers.base import ProviderCapabilities


def _make_response(payload_text: str) -> Dict[str, Any]:
    """构造 AIClient 风格的原始响应载荷。"""
    return {"content": [{"type": "text", "text": payload_text}]}


def _good_segments_response() -> Dict[str, Any]:
    return _make_response(json.dumps({
        "description": "ok",
        "tags": ["daily_activity"],
        "segments": [{"start_seconds": 0.0, "end_seconds": 10.0, "description": "whole"}],
    }))


class FakeAIClient:
    """假分析客户端：记录收到的 prompt 与图片路径（不触网）。"""

    def __init__(self, responses: List[Dict[str, Any]], capabilities=None):
        self.responses = list(responses)
        self.calls: List[Dict[str, Any]] = []
        if capabilities is not None:
            self.capabilities = capabilities

    def analyze_video_sync(self, prompt: str, image_paths: List[str], max_tokens: int = 1024):
        self.calls.append({"prompt": prompt, "image_paths": list(image_paths)})
        if self.responses:
            return self.responses.pop(0)
        return {"content": []}


def _gradient_frame(height: int, width: int) -> "np.ndarray":
    """生成平滑渐变帧（贴近真实画面且可被 JPEG 有效压缩）。"""
    row = np.linspace(0, 255, width, dtype=np.uint8)
    col = np.linspace(0, 255, height, dtype=np.uint8)
    gray = ((row[None, :].astype(int) + col[:, None].astype(int)) // 2).astype(np.uint8)
    return np.stack([gray, gray, gray], axis=-1)


@pytest.fixture
def big_image(tmp_path):
    """创建一张 2048x1536 的临时 JPEG 图片，返回路径。"""
    path = str(tmp_path / "big_frame.jpg")
    cv2.imwrite(path, _gradient_frame(1536, 2048), [cv2.IMWRITE_JPEG_QUALITY, 95])
    return path


@pytest.fixture
def keyframe_set(tmp_path):
    """创建 6 张 640x480 关键帧及其元数据（含帧序号与时间戳）。"""
    keyframes = []
    for i in range(6):
        path = str(tmp_path / f"frame_{i}.jpg")
        cv2.imwrite(path, _gradient_frame(480, 640), [cv2.IMWRITE_JPEG_QUALITY, 95])
        keyframes.append({
            "path": path,
            "frame_index": i * 100,
            "fps": 20.0,
            "timestamp_seconds": i * 5.0,
        })
    return keyframes


class TestStrategySelection:
    """传输策略接口就位，可按 Provider capabilities 选型。"""

    def test_base64_capability_selects_base64_transport(self):
        caps = ProviderCapabilities(supports_image_base64=True)
        strategy = select_transport_strategy(caps)
        assert isinstance(strategy, Base64Transport)

    def test_url_only_capability_selects_url_transport(self):
        caps = ProviderCapabilities(supports_image_base64=False, supports_image_url=True)
        strategy = select_transport_strategy(caps)
        assert isinstance(strategy, UrlTransport)

    def test_video_url_capability_selects_url_transport(self):
        caps = ProviderCapabilities(supports_image_base64=False, supports_video_url=True)
        strategy = select_transport_strategy(caps)
        assert isinstance(strategy, UrlTransport)

    def test_no_supported_capability_raises(self):
        caps = ProviderCapabilities(
            supports_image_base64=False,
            supports_image_url=False,
            supports_video_url=False,
        )
        with pytest.raises(TransportError):
            select_transport_strategy(caps)


class TestUrlTransportExtensionPoint:
    """URL 传输扩展位存在且接口可复用；本票不实现 URL 路径。"""

    def test_url_transport_is_not_implemented_yet(self, keyframe_set):
        caps = ProviderCapabilities(supports_image_url=True)
        strategy = UrlTransport()
        with pytest.raises(NotImplementedError):
            strategy.prepare(keyframe_set, duration_seconds=30.0, capabilities=caps)


@pytest.mark.skipif(not CV2_AVAILABLE, reason="OpenCV not available")
class TestBase64Compression:
    """默认 base64 策略：分辨率上限、JPEG 质量可调、帧数随时长动态调整。"""

    def _caps(self, **overrides) -> ProviderCapabilities:
        defaults = dict(
            supports_image_base64=True,
            max_images=10,
            max_payload_bytes=10 * 1024 * 1024,
        )
        defaults.update(overrides)
        return ProviderCapabilities(**defaults)

    def test_resolution_capped_at_max_side(self, big_image):
        keyframes = [{"path": big_image, "frame_index": 0, "fps": 20.0,
                      "timestamp_seconds": 0.0}]
        strategy = Base64Transport(max_side_pixels=1024)

        result = strategy.prepare(keyframes, duration_seconds=10.0,
                                  capabilities=self._caps())
        try:
            assert len(result.image_paths) == 1
            out = cv2.imread(result.image_paths[0])
            height, width = out.shape[:2]
            assert max(height, width) <= 1024
            # 保持宽高比（2048x1536 -> 1024x768）
            assert (width, height) == (1024, 768)
        finally:
            result.cleanup()

    def test_small_image_not_upscaled(self, tmp_path):
        path = str(tmp_path / "small.jpg")
        cv2.imwrite(path, np.zeros((240, 320, 3), dtype=np.uint8))
        keyframes = [{"path": path, "frame_index": 0, "fps": 20.0,
                      "timestamp_seconds": 0.0}]

        result = Base64Transport().prepare(
            keyframes, duration_seconds=5.0, capabilities=self._caps())
        try:
            out = cv2.imread(result.image_paths[0])
            height, width = out.shape[:2]
            assert (width, height) == (320, 240)
        finally:
            result.cleanup()

    def test_jpeg_quality_is_configurable(self, big_image):
        keyframes = [{"path": big_image, "frame_index": 0, "fps": 20.0,
                      "timestamp_seconds": 0.0}]

        high = Base64Transport(jpeg_quality=95).prepare(
            keyframes, duration_seconds=10.0, capabilities=self._caps())
        low = Base64Transport(jpeg_quality=30).prepare(
            keyframes, duration_seconds=10.0, capabilities=self._caps())
        try:
            high_size = os.path.getsize(high.image_paths[0])
            low_size = os.path.getsize(low.image_paths[0])
            assert low_size < high_size
        finally:
            high.cleanup()
            low.cleanup()

    def test_frame_count_follows_duration(self, keyframe_set):
        """短视频的帧预算低于已提取帧数时均匀抽帧。"""
        strategy = Base64Transport(seconds_per_frame=5.0)

        short = strategy.prepare(keyframe_set, duration_seconds=10.0,
                                 capabilities=self._caps())
        long = strategy.prepare(keyframe_set, duration_seconds=60.0,
                                capabilities=self._caps())
        try:
            # 10s / 5s per frame = 2 帧；保留首尾帧时间戳
            assert len(short.image_paths) == 2
            assert short.keyframes[0]["timestamp_seconds"] == 0.0
            assert short.keyframes[-1]["timestamp_seconds"] == 25.0
            # 60s 预算 12 帧 >= 已提取 6 帧：全部保留
            assert len(long.image_paths) == 6
        finally:
            short.cleanup()
            long.cleanup()

    def test_frame_count_capped_by_provider_max_images(self, keyframe_set):
        strategy = Base64Transport(seconds_per_frame=1.0)

        result = strategy.prepare(keyframe_set, duration_seconds=60.0,
                                  capabilities=self._caps(max_images=3))
        try:
            assert len(result.image_paths) == 3
            # 抽帧后元数据一一对齐
            assert [kf["timestamp_seconds"] for kf in result.keyframes] == \
                [0.0, 10.0, 25.0]
        finally:
            result.cleanup()

    def test_payload_fits_within_provider_limit(self, keyframe_set):
        """载荷超限时逐步降低 JPEG 质量直至落入端点上限。"""
        tiny_limit = 64 * 1024  # 6 帧压入 64KB 必然需要降质
        strategy = Base64Transport(jpeg_quality=95)

        result = strategy.prepare(keyframe_set, duration_seconds=30.0,
                                  capabilities=self._caps(max_payload_bytes=tiny_limit))
        try:
            # base64 编码后载荷 = 文件字节 * 4/3
            total = sum(os.path.getsize(p) for p in result.image_paths)
            assert int(total * 4 / 3) <= tiny_limit
            assert result.image_paths, "载荷收敛后至少保留一帧"
        finally:
            result.cleanup()

    def test_missing_file_passes_through(self):
        """压缩失败（文件不存在）时原样透传，不阻断管线。"""
        keyframes = [{"path": "not_exist.jpg", "frame_index": 0, "fps": 20.0,
                      "timestamp_seconds": 0.0}]

        result = Base64Transport().prepare(
            keyframes, duration_seconds=5.0, capabilities=self._caps())
        try:
            assert result.image_paths == ["not_exist.jpg"]
            assert result.keyframes == keyframes
        finally:
            result.cleanup()

    def test_empty_keyframes_returns_empty_result(self):
        result = Base64Transport().prepare(
            [], duration_seconds=10.0, capabilities=self._caps())
        assert result.image_paths == []
        assert result.keyframes == []
        result.cleanup()

    def test_cleanup_removes_temp_files(self, big_image):
        keyframes = [{"path": big_image, "frame_index": 0, "fps": 20.0,
                      "timestamp_seconds": 0.0}]
        result = Base64Transport().prepare(
            keyframes, duration_seconds=10.0, capabilities=self._caps())
        temp_dir = result.temp_dir
        assert temp_dir and os.path.isdir(temp_dir)
        result.cleanup()
        assert not os.path.exists(temp_dir)


@pytest.mark.skipif(not CV2_AVAILABLE, reason="OpenCV not available")
class TestPipelineTransportIntegration:
    """接缝 1：管线端到端经传输策略压缩，标注语义不因压缩中断。"""

    def _video_data(self, keyframes):
        return {
            "file_path": "fake_video.mp4",
            "is_abnormal": False,
            "duration_seconds": 25.0,
            "keyframe_paths": [kf["path"] for kf in keyframes],
            "keyframes": keyframes,
        }

    def test_pipeline_sends_compressed_frames(self, keyframe_set):
        client = FakeAIClient([_good_segments_response()])

        result = analyze_video_with_ai(self._video_data(keyframe_set), client=client)

        assert result["description"] == "ok"
        sent_paths = client.calls[0]["image_paths"]
        assert len(sent_paths) == len(keyframe_set)
        # 送入模型的是压缩产物而非原始关键帧；
        # 压缩产物为长边不超过上限的 JPEG（分析结束后会被清理，此处仅校验形态）
        for original, sent in zip(keyframe_set, sent_paths):
            assert sent != original["path"]
            assert sent.endswith(".jpg")
            assert "transport_" in os.path.basename(sent)

    def test_pipeline_respects_provider_capabilities(self, keyframe_set):
        caps = ProviderCapabilities(
            supports_image_base64=True, max_images=2, max_payload_bytes=10 * 1024 * 1024)
        client = FakeAIClient([_good_segments_response()], capabilities=caps)

        analyze_video_with_ai(self._video_data(keyframe_set), client=client)

        sent_paths = client.calls[0]["image_paths"]
        assert len(sent_paths) == 2

    def test_prompt_keyframe_info_matches_transported_frames(self, keyframe_set):
        caps = ProviderCapabilities(
            supports_image_base64=True, max_images=2, max_payload_bytes=10 * 1024 * 1024)
        client = FakeAIClient([_good_segments_response()], capabilities=caps)

        analyze_video_with_ai(self._video_data(keyframe_set), client=client)

        prompt = client.calls[0]["prompt"]
        # 抽帧后 Prompt 关键帧信息与实发帧一致：保留首尾帧时间戳
        assert "timestamp_seconds=0.0" in prompt
        assert "timestamp_seconds=25.0" in prompt
        assert "timestamp_seconds=5.0" not in prompt

    def test_retry_loop_does_not_recompress(self, keyframe_set):
        """分段解析重试期间复用同一份压缩产物，不重复压缩。"""
        bad = _make_response("garbage")
        client = FakeAIClient([bad, _good_segments_response()])

        analyze_video_with_ai(self._video_data(keyframe_set), client=client)

        assert len(client.calls) == 2
        assert client.calls[0]["image_paths"] == client.calls[1]["image_paths"]

    def test_transport_temp_files_cleaned_after_analysis(self, keyframe_set):
        client = FakeAIClient([_good_segments_response()])

        analyze_video_with_ai(self._video_data(keyframe_set), client=client)

        for sent in client.calls[0]["image_paths"]:
            assert not os.path.exists(sent), "分析结束后压缩临时文件应被清理"

    def test_legacy_fake_paths_still_pass_through(self):
        """旧测试风格的不可压缩路径原样透传，行为与改造前一致。"""
        video_data = {
            "file_path": "fake_video.mp4",
            "is_abnormal": False,
            "duration_seconds": 10.0,
            "keyframe_paths": ["fake_0.jpg", "fake_1.jpg"],
            "keyframes": [
                {"path": "fake_0.jpg", "frame_index": 0, "fps": 20.0,
                 "timestamp_seconds": 0.0},
                {"path": "fake_1.jpg", "frame_index": 100, "fps": 20.0,
                 "timestamp_seconds": 5.0},
            ],
        }
        client = FakeAIClient([_good_segments_response()])

        result = analyze_video_with_ai(video_data, client=client)

        assert result["description"] == "ok"
        assert client.calls[0]["image_paths"] == ["fake_0.jpg", "fake_1.jpg"]


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
