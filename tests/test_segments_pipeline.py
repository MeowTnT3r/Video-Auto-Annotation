"""
工单 04 — 接缝 1 测试：关键帧时间戳元数据、分段（segments）解析、
解析失败的重试与降级、旧记录兼容读取。

只测外部可观察行为；AI 调用一律以假客户端替代，测试不触网。
"""

import json
import logging
import os
import sys
import tempfile
from typing import Any, Dict, List

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

try:
    import cv2
    import numpy as np

    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False

from src.video_agent.core.video_processor import extract_keyframes, process_video_file
from src.video_agent.core.ai_analyzer import AIAnalysisError, analyze_video_with_ai
from src.video_agent.input_limits import (
    MAX_ANNOTATION_RECORD_DESCRIPTION_CHARS,
    MAX_SEGMENT_COUNT,
)
from src.video_agent.models.schemas import VideoAnnotation, TagEnum


def _make_response(payload_text: str) -> Dict[str, Any]:
    """构造 AIClient 风格的原始响应载荷。"""
    return {"content": [{"type": "text", "text": payload_text}]}


class FakeAIClient:
    """假分析客户端：按序返回预置响应，记录调用次数（不触网）。"""

    def __init__(self, responses: List[Dict[str, Any]]):
        self.responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    def analyze_video_sync(self, prompt: str, image_paths: List[str], max_tokens: int = 1024):
        self.calls.append({"prompt": prompt, "image_paths": list(image_paths)})
        if self.responses:
            return self.responses.pop(0)
        return {"content": []}


@pytest.fixture
def temp_video():
    """创建 20fps、100 帧（约 5 秒）的临时视频。"""
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        video_path = f.name

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")  # type: ignore
    out = cv2.VideoWriter(video_path, fourcc, 20.0, (640, 480))
    for _ in range(100):
        frame = np.random.randint(0, 256, (480, 640, 3), dtype=np.uint8)
        out.write(frame)
    out.release()

    yield video_path

    if os.path.exists(video_path):
        os.remove(video_path)


@pytest.mark.skipif(not CV2_AVAILABLE, reason="OpenCV not available")
class TestKeyframeTimestamps:
    """关键帧元数据包含帧序号、fps、时间戳与缩略图路径。"""

    def test_extract_keyframes_returns_metadata(self, temp_video):
        keyframes, temp_dir = extract_keyframes(temp_video, num_frames=5)
        try:
            assert len(keyframes) == 5
            for kf in keyframes:
                assert "path" in kf and os.path.exists(kf["path"])
                assert "frame_index" in kf and kf["frame_index"] >= 0
                assert "fps" in kf and kf["fps"] > 0
                assert "timestamp_seconds" in kf and kf["timestamp_seconds"] >= 0
            # 时间戳随帧序号单调不减
            timestamps = [kf["timestamp_seconds"] for kf in keyframes]
            assert timestamps == sorted(timestamps)
        finally:
            if temp_dir:
                import shutil

                shutil.rmtree(temp_dir, ignore_errors=True)

    def test_process_video_file_exposes_keyframes_metadata(self, temp_video):
        result = process_video_file(temp_video)
        try:
            assert result["keyframe_paths"], "兼容字段 keyframe_paths 应保留"
            assert "keyframes" in result and len(result["keyframes"]) > 0
            paths = [kf["path"] for kf in result["keyframes"]]
            assert paths == result["keyframe_paths"]
            # 时间戳应落在视频时长范围内
            duration = result["duration_seconds"]
            for kf in result["keyframes"]:
                assert kf["timestamp_seconds"] <= duration + 1.0
        finally:
            if result.get("temp_dir"):
                import shutil

                shutil.rmtree(result["temp_dir"], ignore_errors=True)


class TestSegmentsParsing:
    """Prompt 要求分段输出；解析成功路径。"""

    def _video_data(self, keyframe_count=3):
        return {
            "file_path": "fake_video.mp4",
            "is_abnormal": False,
            "duration_seconds": 10.0,
            "keyframe_paths": [f"fake_{i}.jpg" for i in range(keyframe_count)],
            "keyframes": [
                {
                    "path": f"fake_{i}.jpg",
                    "frame_index": i * 66,
                    "fps": 20.0,
                    "timestamp_seconds": i * 3.3,
                }
                for i in range(keyframe_count)
            ],
        }

    def test_segments_parsed_successfully(self):
        segments = [
            {"start_seconds": 0.0, "end_seconds": 4.5, "description": "empty corridor"},
            {"start_seconds": 4.5, "end_seconds": 10.0, "description": "person walks in"},
        ]
        client = FakeAIClient(
            [
                _make_response(
                    json.dumps(
                        {
                            "description": "A person walks into an empty corridor.",
                            "tags": ["daily_activity"],
                            "segments": segments,
                        }
                    )
                )
            ]
        )

        result = analyze_video_with_ai(self._video_data(), client=client)

        assert result["description"] == "A person walks into an empty corridor."
        assert result["segments"] == segments

    def test_prompt_carries_keyframe_timestamps(self):
        client = FakeAIClient(
            [
                _make_response(
                    json.dumps(
                        {
                            "description": "ok",
                            "tags": ["daily_activity"],
                            "segments": [],
                        }
                    )
                )
            ]
        )

        analyze_video_with_ai(self._video_data(), client=client)

        prompt = client.calls[0]["prompt"]
        # 关键帧时间戳应随 Prompt 传入，供模型按帧区间输出分段
        assert "3.3" in prompt
        assert "6.6" in prompt

    def test_invalid_segment_collection_degrades_as_a_whole(self, caplog):
        payload = _make_response(
            json.dumps(
                {
                    "description": "ok",
                    "tags": ["daily_activity"],
                    "segments": [
                        {"start_seconds": 0.0, "end_seconds": 5.0, "description": "valid segment"},
                        {"start_seconds": "abc"},  # 类型非法
                        {"start_seconds": 5.0, "end_seconds": 1.0, "description": "reversed"},
                        {"start_seconds": 8.0, "end_seconds": 10.0, "description": ""},
                    ],
                }
            )
        )
        client = FakeAIClient([payload, payload, payload, payload])

        with caplog.at_level(logging.WARNING):
            result = analyze_video_with_ai(self._video_data(), client=client)

        assert result["segments"] == []
        assert len(client.calls) > 1
        assert "分段集合" in caplog.text

    def test_over_limit_segment_collection_degrades_as_a_whole(self, caplog):
        payload = _make_response(
            json.dumps(
                {
                    "description": "ok",
                    "tags": ["daily_activity"],
                    "segments": [
                        {
                            "start_seconds": 0.0,
                            "end_seconds": 1.0,
                            "description": f"segment {index}",
                        }
                        for index in range(MAX_SEGMENT_COUNT + 1)
                    ],
                }
            )
        )
        client = FakeAIClient([payload, payload, payload, payload])

        with caplog.at_level(logging.WARNING):
            result = analyze_video_with_ai(self._video_data(), client=client)

        assert result["description"] == "ok"
        assert result["segments"] == []
        assert len(client.calls) > 1
        assert "分段集合" in caplog.text

    def test_over_limit_model_description_fails_instead_of_reaching_persistence(self):
        payload = _make_response(
            json.dumps(
                {
                    "description": "界" * (MAX_ANNOTATION_RECORD_DESCRIPTION_CHARS + 1),
                    "tags": ["daily_activity"],
                    "segments": [
                        {"start_seconds": 0.0, "end_seconds": 10.0, "description": "whole"}
                    ],
                }
            )
        )
        client = FakeAIClient([payload, payload, payload, payload])

        with pytest.raises(AIAnalysisError, match="标注记录描述"):
            analyze_video_with_ai(self._video_data(), client=client)

    def test_old_response_without_segments_defaults_empty(self):
        """模型输出不含 segments 字段的旧结构时先重试，重试耗尽后降级为空分段。"""
        payload = _make_response(
            json.dumps(
                {
                    "description": "ok",
                    "tags": ["daily_activity"],
                }
            )
        )
        client = FakeAIClient([payload, payload, payload, payload])

        result = analyze_video_with_ai(self._video_data(), client=client)

        assert result["segments"] == []
        assert result["description"] == "ok"
        assert len(client.calls) > 1, "分段解析失败应在重试内计一次失败"


class TestSegmentParseFallback:
    """解析失败重试耗尽后降级为整段描述 + 空分段，任务仍成功。"""

    def _video_data(self):
        return {
            "file_path": "fake_video.mp4",
            "is_abnormal": False,
            "duration_seconds": 10.0,
            "keyframe_paths": ["fake_0.jpg", "fake_1.jpg"],
            "keyframes": [
                {"path": "fake_0.jpg", "frame_index": 0, "fps": 20.0, "timestamp_seconds": 0.0},
                {"path": "fake_1.jpg", "frame_index": 100, "fps": 20.0, "timestamp_seconds": 5.0},
            ],
        }

    def test_non_json_response_degrades_with_warning(self, caplog):
        bad = _make_response("this is not json at all")
        client = FakeAIClient([bad, bad, bad, bad, bad, bad])

        with caplog.at_level(logging.WARNING):
            result = analyze_video_with_ai(self._video_data(), client=client)

        # 任务仍成功：有描述、tags 兜底、segments 为空
        assert result["description"] == "this is not json at all"
        assert result["segments"] == []
        assert result["tags"], "降级后 tags 应有兜底值"
        # 重试耗尽后有告警日志
        assert any(rec.levelno >= logging.WARNING for rec in caplog.records)
        # 有限次重试而非无限调用
        assert 1 < len(client.calls) <= 5

    def test_succeeds_after_retry(self):
        bad = _make_response("garbage")
        good = _make_response(
            json.dumps(
                {
                    "description": "recovered",
                    "tags": ["daily_activity"],
                    "segments": [
                        {"start_seconds": 0.0, "end_seconds": 10.0, "description": "whole"}
                    ],
                }
            )
        )
        client = FakeAIClient([bad, good])

        result = analyze_video_with_ai(self._video_data(), client=client)

        assert result["description"] == "recovered"
        assert result["segments"] != []
        assert len(client.calls) == 2

    def test_bare_json_array_degrades_instead_of_failing(self, caplog):
        """模型返回合法 JSON 但非对象（裸分段数组）：不得抛异常，
        应走重试并在耗尽后降级，任务仍成功。"""
        bare_array = _make_response(
            json.dumps(
                [
                    {"start_seconds": 0.0, "end_seconds": 5.0, "description": "seg"},
                ]
            )
        )
        client = FakeAIClient([bare_array, bare_array, bare_array, bare_array])

        with caplog.at_level(logging.WARNING):
            result = analyze_video_with_ai(self._video_data(), client=client)

        assert result["segments"] == []
        assert result["tags"], "降级后 tags 应有兜底值"
        assert len(client.calls) > 1

    def test_null_description_degrades_instead_of_failing(self):
        """模型返回 JSON 对象但 description 为 null：不得抛异常，应降级成功。"""
        null_desc = _make_response(
            json.dumps(
                {
                    "description": None,
                    "tags": ["daily_activity"],
                    "segments": [],
                }
            )
        )
        client = FakeAIClient([null_desc, null_desc, null_desc, null_desc])

        result = analyze_video_with_ai(self._video_data(), client=client)

        assert isinstance(result["description"], str)
        assert result["segments"] == []


class TestLegacyRecordCompatibility:
    """旧记录（无 segments 字段）读取时按空分段处理，不崩溃。"""

    def test_annotation_without_segments_field(self):
        annotation = VideoAnnotation(
            file_path="old_video.mp4",
            description="legacy annotation",
            tags=[TagEnum.DAILY_ACTIVITY],
            duration_seconds=12.0,
        )
        assert annotation.segments == []

    def test_annotation_with_null_segments(self):
        annotation = VideoAnnotation(
            file_path="old_video.mp4",
            description="legacy annotation",
            tags=[TagEnum.DAILY_ACTIVITY],
            duration_seconds=12.0,
            segments=None,
        )
        assert annotation.segments == []

    def test_annotation_with_segments(self):
        segments = [{"start_seconds": 0.0, "end_seconds": 5.0, "description": "a"}]
        annotation = VideoAnnotation(
            file_path="video.mp4",
            description="annotated",
            tags=[TagEnum.DAILY_ACTIVITY],
            duration_seconds=12.0,
            segments=segments,
        )
        assert annotation.segments == segments


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
