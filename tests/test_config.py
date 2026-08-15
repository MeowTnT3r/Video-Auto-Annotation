"""
Unit tests for configuration module.
"""

import pytest
import os
from pathlib import Path

import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from src.video_agent.core.config import Settings


class TestConfig:
    """Test cases for configuration."""
    
    def test_settings_initialization(self):
        """Test that settings can be initialized."""
        settings = Settings()
        
        assert settings is not None
        assert hasattr(settings, 'mimo_api_key')
        assert hasattr(settings, 'mimo_base_url')
        assert hasattr(settings, 'mimo_model')
        assert hasattr(settings, 'input_video_directory')
        assert hasattr(settings, 'output_json_directory')
    
    def test_find_env_file(self):
        """Test .env file discovery."""
        env_path = Settings._find_env_file()
        
        if env_path:
            assert env_path.exists()
            assert env_path.name == '.env'
    
    def test_default_values(self):
        """Test default configuration values."""
        settings = Settings()
        
        assert settings.min_video_duration_seconds == 3.0
        assert settings.keyframe_extract_count == 10
        assert settings.max_description_words == 50
        assert settings.log_level == "INFO"
    
    def test_supported_video_extensions(self):
        """Test supported video extensions."""
        settings = Settings()
        
        assert isinstance(settings.supported_video_extensions, list)
        assert '.mp4' in settings.supported_video_extensions
        assert '.mov' in settings.supported_video_extensions

    def test_safe_video_input_limits_are_configurable(self, tmp_path):
        from src.video_agent.core.config import Settings

        first = tmp_path / "first"
        second = tmp_path / "second"
        configured = Settings(
            input_video_directory=str(first),
            output_json_directory=str(tmp_path / "output"),
            allowed_video_input_roots=f"{first},{second}",
            max_video_file_size_bytes=123,
            max_task_video_size_bytes=456,
        )

        assert configured.allowed_video_input_roots == [str(first), str(second)]
        assert configured.max_video_file_size_bytes == 123
        assert configured.max_task_video_size_bytes == 456

    def test_allowed_video_input_roots_accept_comma_separated_environment(
        self, monkeypatch, tmp_path
    ):
        first = tmp_path / "first"
        second = tmp_path / "second"
        monkeypatch.setenv(
            "ALLOWED_VIDEO_INPUT_ROOTS", f"{first},{second}"
        )

        configured = Settings(
            input_video_directory=str(first),
            output_json_directory=str(tmp_path / "output"),
        )

        assert configured.allowed_video_input_roots == [str(first), str(second)]
    
    def test_directories_creation(self):
        """Test that directories are created."""
        settings = Settings()
        
        assert os.path.exists(settings.input_video_directory)
        assert os.path.exists(settings.output_json_directory)


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
