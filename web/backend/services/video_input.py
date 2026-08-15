"""Shared business boundary for video files used to create tasks."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class VideoInputError(ValueError):
    """Stable rejection raised before task persistence or background work."""

    def __init__(
        self,
        code: str,
        message: str,
        chinese_message: str,
        *,
        status_code: int = 422,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.chinese_message = chinese_message
        self.status_code = status_code


@dataclass(frozen=True)
class VideoInputPolicy:
    """Limits and allow-lists applied to one task's video inputs."""

    allowed_roots: tuple[Path, ...]
    supported_extensions: frozenset[str]
    max_file_size_bytes: int
    max_task_size_bytes: int


@dataclass(frozen=True)
class ValidatedUpload:
    """An upload staging file whose name, kind, and size were validated."""

    source_path: Path
    filename: str
    size_bytes: int


def configured_video_input_policy() -> VideoInputPolicy:
    """Build the current policy from application settings."""

    from src.video_agent.core.config import settings

    return VideoInputPolicy(
        allowed_roots=tuple(Path(root) for root in settings.allowed_video_input_roots),
        supported_extensions=frozenset(
            _normalize_extension(extension)
            for extension in settings.supported_video_extensions
        ),
        max_file_size_bytes=settings.max_video_file_size_bytes,
        max_task_size_bytes=settings.max_task_video_size_bytes,
    )


def _reject(
    code: str,
    message: str,
    chinese_message: str,
    *,
    status_code: int = 422,
) -> VideoInputError:
    return VideoInputError(
        code,
        message,
        chinese_message,
        status_code=status_code,
    )


def _normalize_extension(extension: str) -> str:
    normalized = extension.strip().lower()
    return normalized if normalized.startswith(".") else f".{normalized}"


def _canonical_roots(policy: VideoInputPolicy) -> tuple[Path, ...]:
    if not policy.allowed_roots:
        raise _reject(
            "invalid_policy",
            "No allowed video input roots are configured.",
            "未配置允许的视频输入目录。",
            status_code=500,
        )
    if policy.max_file_size_bytes <= 0 or policy.max_task_size_bytes <= 0:
        raise _reject(
            "invalid_policy",
            "Video size limits must be positive.",
            "视频大小限制配置无效。",
            status_code=500,
        )

    roots: list[Path] = []
    for configured_root in policy.allowed_roots:
        try:
            root = configured_root.expanduser().resolve(strict=True)
            root_stat = root.stat()
        except OSError as error:
            raise _reject(
                "invalid_policy",
                f"Allowed video input root is unavailable: {configured_root}",
                f"允许的视频输入目录不可用：{configured_root}",
                status_code=500,
            ) from error
        if not stat.S_ISDIR(root_stat.st_mode):
            raise _reject(
                "invalid_policy",
                f"Allowed video input root is not a directory: {configured_root}",
                f"允许的视频输入根路径不是目录：{configured_root}",
                status_code=500,
            )
        roots.append(root)
    return tuple(roots)


def _is_within(path: Path, roots: tuple[Path, ...]) -> bool:
    path_key = os.path.normcase(str(path))
    for root in roots:
        root_key = os.path.normcase(str(root))
        try:
            if os.path.commonpath((path_key, root_key)) == root_key:
                return True
        except ValueError:
            continue
    return False


def _stable_regular_file(path: Path, display_name: str) -> os.stat_result:
    try:
        before = path.stat()
    except FileNotFoundError as error:
        raise _reject(
            "path_not_found",
            f"Video file does not exist: {display_name}",
            f"视频文件不存在：{display_name}",
        ) from error
    except OSError as error:
        raise _reject(
            "path_unavailable",
            f"Video file is unavailable: {display_name}",
            f"无法访问视频文件：{display_name}",
        ) from error

    if not stat.S_ISREG(before.st_mode):
        raise _reject(
            "not_regular_file",
            f"Video input is not a regular file: {display_name}",
            f"视频输入不是普通文件：{display_name}",
        )
    return before


def _ensure_unchanged(
    path: Path, before: os.stat_result, display_name: str
) -> None:
    try:
        after = path.stat()
    except OSError as error:
        raise _reject(
            "file_changed",
            f"Video file changed during validation: {display_name}",
            f"视频文件在校验期间发生变化：{display_name}",
        ) from error

    identity_before = (
        before.st_dev,
        before.st_ino,
        before.st_mode,
        before.st_size,
        before.st_mtime_ns,
    )
    identity_after = (
        after.st_dev,
        after.st_ino,
        after.st_mode,
        after.st_size,
        after.st_mtime_ns,
    )
    if identity_before != identity_after:
        raise _reject(
            "file_changed",
            f"Video file changed during validation: {display_name}",
            f"视频文件在校验期间发生变化：{display_name}",
        )


def _check_extension(filename: str, policy: VideoInputPolicy) -> None:
    if Path(filename).suffix.lower() not in policy.supported_extensions:
        raise _reject(
            "unsupported_extension",
            f"Unsupported video extension: {filename}",
            f"不支持的视频扩展名：{filename}",
        )


def _add_size(total: int, size: int, filename: str, policy: VideoInputPolicy) -> int:
    if size < 0:
        raise _reject(
            "file_changed",
            f"Invalid video file size: {filename}",
            f"视频文件大小无效：{filename}",
        )
    if size > policy.max_file_size_bytes:
        raise _reject(
            "file_too_large",
            f"Video file exceeds the {policy.max_file_size_bytes}-byte limit: {filename}",
            f"视频文件超过单文件大小限制：{filename}",
            status_code=413,
        )
    # Subtraction avoids overflow in fixed-width implementations and fails closed.
    if total > policy.max_task_size_bytes - size:
        raise _reject(
            "task_too_large",
            f"Task videos exceed the {policy.max_task_size_bytes}-byte total limit.",
            "任务中的视频总大小超过限制。",
            status_code=413,
        )
    return total + size


def validate_local_video_paths(
    paths: list[str], policy: VideoInputPolicy | None = None
) -> list[str]:
    """Return canonical paths for local videos accepted by ``policy``."""

    active_policy = policy or configured_video_input_policy()
    roots = _canonical_roots(active_policy)
    validated: list[str] = []
    seen: set[str] = set()
    total_size = 0

    for raw_path in paths:
        try:
            resolved = Path(raw_path).expanduser().resolve(strict=True)
        except FileNotFoundError as error:
            raise _reject(
                "path_not_found",
                f"Video file does not exist: {raw_path}",
                f"视频文件不存在：{raw_path}",
            ) from error
        except OSError as error:
            raise _reject(
                "path_unavailable",
                f"Video file is unavailable: {raw_path}",
                f"无法访问视频文件：{raw_path}",
            ) from error

        if not _is_within(resolved, roots):
            raise _reject(
                "outside_allowed_roots",
                f"Video file is outside the allowed input roots: {raw_path}",
                f"视频文件不在允许的输入目录内：{raw_path}",
            )

        canonical_key = os.path.normcase(str(resolved))
        if canonical_key in seen:
            raise _reject(
                "duplicate_path",
                f"Duplicate video path: {raw_path}",
                f"视频路径重复：{raw_path}",
            )
        seen.add(canonical_key)

        before = _stable_regular_file(resolved, raw_path)
        _check_extension(resolved.name, active_policy)
        total_size = _add_size(total_size, before.st_size, raw_path, active_policy)
        _ensure_unchanged(resolved, before, raw_path)
        validated.append(str(resolved))

    return validated


def validate_uploaded_video_files(
    uploaded_files: list[dict[str, Any]],
    policy: VideoInputPolicy | None = None,
) -> list[ValidatedUpload]:
    """Validate upload staging files without treating their temp paths as local inputs."""

    active_policy = policy or configured_video_input_policy()
    _canonical_roots(active_policy)  # Also validates size policy configuration.
    validated: list[ValidatedUpload] = []
    seen_names: set[str] = set()
    seen_sources: set[str] = set()
    total_size = 0

    for upload in uploaded_files:
        source_value = upload.get("temp_path")
        filename_value = upload.get("filename")
        if not isinstance(source_value, str) or not source_value:
            raise _reject(
                "path_not_found",
                "Uploaded video staging file is missing.",
                "上传视频的临时文件不存在。",
            )
        if (
            not isinstance(filename_value, str)
            or not filename_value
            or Path(filename_value).name != filename_value
            or "/" in filename_value
            or "\\" in filename_value
        ):
            raise _reject(
                "unsafe_filename",
                "Uploaded video filename is invalid.",
                "上传视频的文件名无效。",
            )

        _check_extension(filename_value, active_policy)
        name_key = filename_value.casefold()
        if name_key in seen_names:
            raise _reject(
                "duplicate_path",
                f"Duplicate uploaded video filename: {filename_value}",
                f"上传视频文件名重复：{filename_value}",
            )
        seen_names.add(name_key)

        try:
            source = Path(source_value).resolve(strict=True)
        except OSError as error:
            raise _reject(
                "path_not_found",
                f"Uploaded video staging file does not exist: {filename_value}",
                f"上传视频的临时文件不存在：{filename_value}",
            ) from error
        source_key = os.path.normcase(str(source))
        if source_key in seen_sources:
            raise _reject(
                "duplicate_path",
                f"Duplicate uploaded video: {filename_value}",
                f"上传视频重复：{filename_value}",
            )
        seen_sources.add(source_key)

        before = _stable_regular_file(source, filename_value)
        total_size = _add_size(
            total_size, before.st_size, filename_value, active_policy
        )
        _ensure_unchanged(source, before, filename_value)
        validated.append(ValidatedUpload(source, filename_value, before.st_size))

    return validated


def validate_task_video_inputs(
    local_paths: list[str],
    uploaded_files: list[dict[str, Any]],
    policy: VideoInputPolicy | None = None,
) -> tuple[list[str], list[ValidatedUpload]]:
    """Validate both input channels under one per-task size budget."""

    active_policy = policy or configured_video_input_policy()
    local = validate_local_video_paths(local_paths, active_policy)
    uploads = validate_uploaded_video_files(uploaded_files, active_policy)
    total_size = 0
    for local_path in local:
        before = _stable_regular_file(Path(local_path), local_path)
        total_size = _add_size(
            total_size, before.st_size, local_path, active_policy
        )
        _ensure_unchanged(Path(local_path), before, local_path)
    for upload in uploads:
        total_size = _add_size(
            total_size, upload.size_bytes, upload.filename, active_policy
        )
    return local, uploads
