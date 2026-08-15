"""Shared business boundary for video files used to create tasks."""

from __future__ import annotations

import os
import secrets
import shutil
import stat
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

FileIdentity = tuple[int, int, int, int, int]

_STAGING_LOCK = threading.Lock()
_AUTHORIZED_STAGING_ROOTS: dict[str, Path] = {}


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
class UploadStagingArea:
    """Server-created temporary directory authorized by an opaque token."""

    root: Path
    token: str


@dataclass(frozen=True)
class StagedUpload:
    """Upload metadata plus the route-owned directory that grants its provenance."""

    source_path: Path
    filename: str
    staging_token: str


@dataclass(frozen=True)
class ValidatedUpload:
    """An upload staging file whose name, kind, and size were validated."""

    source_path: Path
    filename: str
    size_bytes: int
    identity: FileIdentity


class VideoSizeBudget:
    """One task's overflow-safe file and aggregate byte accounting."""

    def __init__(self, policy: VideoInputPolicy) -> None:
        self.policy = policy
        self.total_bytes = 0

    def add_chunk(
        self, filename: str, file_bytes: int, chunk_bytes: int
    ) -> int:
        if file_bytes < 0 or chunk_bytes < 0:
            raise _reject(
                "file_changed",
                f"Invalid video file size: {filename}",
                f"视频文件大小无效：{filename}",
            )
        new_file_bytes = file_bytes + chunk_bytes
        if new_file_bytes > self.policy.max_file_size_bytes:
            raise _reject(
                "file_too_large",
                (
                    "Video file exceeds the "
                    f"{self.policy.max_file_size_bytes}-byte limit: {filename}"
                ),
                f"视频文件超过单文件大小限制：{filename}",
                status_code=413,
            )
        # Subtraction fails closed without overflowing in fixed-width implementations.
        if self.total_bytes > self.policy.max_task_size_bytes - chunk_bytes:
            raise _reject(
                "task_too_large",
                (
                    "Task videos exceed the "
                    f"{self.policy.max_task_size_bytes}-byte total limit."
                ),
                "任务中的视频总大小超过限制。",
                status_code=413,
            )
        self.total_bytes += chunk_bytes
        return new_file_bytes

    def add_file(self, filename: str, size_bytes: int) -> None:
        self.add_chunk(filename, 0, size_bytes)


def create_upload_staging_area() -> UploadStagingArea:
    """Create and register a server-owned upload area as a short-lived capability."""

    root = Path(tempfile.mkdtemp(prefix="upload_")).resolve(strict=True)
    token = secrets.token_urlsafe(32)
    with _STAGING_LOCK:
        _AUTHORIZED_STAGING_ROOTS[token] = root
    return UploadStagingArea(root, token)


def release_upload_staging_area(area: UploadStagingArea) -> None:
    """Revoke an upload capability and remove its temporary files."""

    with _STAGING_LOCK:
        registered = _AUTHORIZED_STAGING_ROOTS.get(area.token)
        if registered == area.root:
            _AUTHORIZED_STAGING_ROOTS.pop(area.token, None)
    shutil.rmtree(area.root, ignore_errors=True)


def _authorized_staging_root(token: str) -> Path:
    with _STAGING_LOCK:
        root = _AUTHORIZED_STAGING_ROOTS.get(token)
    if root is None:
        raise _reject(
            "invalid_upload_staging",
            "Uploaded video staging authorization is invalid or expired.",
            "上传视频的临时目录授权无效或已过期。",
        )
    return root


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

    identity_before = _file_identity(before)
    identity_after = _file_identity(after)
    if identity_before != identity_after:
        raise _reject(
            "file_changed",
            f"Video file changed during validation: {display_name}",
            f"视频文件在校验期间发生变化：{display_name}",
        )


def _file_identity(file_stat: os.stat_result) -> FileIdentity:
    return (
        file_stat.st_dev,
        file_stat.st_ino,
        file_stat.st_mode,
        file_stat.st_size,
        file_stat.st_mtime_ns,
    )


def _check_extension(filename: str, policy: VideoInputPolicy) -> None:
    if Path(filename).suffix.lower() not in policy.supported_extensions:
        raise _reject(
            "unsupported_extension",
            f"Unsupported video extension: {filename}",
            f"不支持的视频扩展名：{filename}",
        )


def validate_local_video_paths(
    paths: list[str], policy: VideoInputPolicy | None = None
) -> list[str]:
    """Return canonical paths for local videos accepted by ``policy``."""

    active_policy = policy or configured_video_input_policy()
    roots = _canonical_roots(active_policy)
    validated: list[str] = []
    seen: set[str] = set()
    budget = VideoSizeBudget(active_policy)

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
        budget.add_file(raw_path, before.st_size)
        _ensure_unchanged(resolved, before, raw_path)
        validated.append(str(resolved))

    return validated


def validate_uploaded_video_files(
    uploaded_files: list[StagedUpload],
    policy: VideoInputPolicy | None = None,
) -> list[ValidatedUpload]:
    """Validate upload staging files without treating their temp paths as local inputs."""

    active_policy = policy or configured_video_input_policy()
    _canonical_roots(active_policy)  # Also validates size policy configuration.
    validated: list[ValidatedUpload] = []
    seen_names: set[str] = set()
    seen_sources: set[str] = set()
    budget = VideoSizeBudget(active_policy)

    for upload in uploaded_files:
        filename_value = upload.filename
        if (
            not filename_value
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
            staging_root = _authorized_staging_root(upload.staging_token)
            if not staging_root.is_dir():
                raise OSError("upload staging root is not a directory")
            source = upload.source_path.resolve(strict=True)
        except OSError as error:
            raise _reject(
                "path_not_found",
                f"Uploaded video staging file does not exist: {filename_value}",
                f"上传视频的临时文件不存在：{filename_value}",
            ) from error
        if not _is_within(source, (staging_root,)):
            raise _reject(
                "outside_upload_staging",
                f"Uploaded video is outside its staging directory: {filename_value}",
                f"上传视频不在受控临时目录内：{filename_value}",
            )
        source_key = os.path.normcase(str(source))
        if source_key in seen_sources:
            raise _reject(
                "duplicate_path",
                f"Duplicate uploaded video: {filename_value}",
                f"上传视频重复：{filename_value}",
            )
        seen_sources.add(source_key)

        before = _stable_regular_file(source, filename_value)
        budget.add_file(filename_value, before.st_size)
        _ensure_unchanged(source, before, filename_value)
        validated.append(
            ValidatedUpload(
                source,
                filename_value,
                before.st_size,
                _file_identity(before),
            )
        )

    return validated


def validate_task_video_inputs(
    local_paths: list[str],
    uploaded_files: list[StagedUpload],
    policy: VideoInputPolicy | None = None,
) -> tuple[list[str], list[ValidatedUpload]]:
    """Validate both input channels under one per-task size budget."""

    active_policy = policy or configured_video_input_policy()
    local = validate_local_video_paths(local_paths, active_policy)
    uploads = validate_uploaded_video_files(uploaded_files, active_policy)
    budget = VideoSizeBudget(active_policy)
    for local_path in local:
        before = _stable_regular_file(Path(local_path), local_path)
        budget.add_file(local_path, before.st_size)
        _ensure_unchanged(Path(local_path), before, local_path)
    for upload in uploads:
        budget.add_file(upload.filename, upload.size_bytes)
    return local, uploads


def copy_validated_upload(
    upload: ValidatedUpload,
    destination: Path,
    policy: VideoInputPolicy,
) -> None:
    """Copy one upload through a stable open handle and recheck its identity."""

    budget = VideoSizeBudget(policy)
    try:
        with upload.source_path.open("rb") as source, destination.open("xb") as output:
            before = os.fstat(source.fileno())
            if _file_identity(before) != upload.identity:
                raise _reject(
                    "file_changed",
                    f"Uploaded video changed before copy: {upload.filename}",
                    f"上传视频在复制前发生变化：{upload.filename}",
                )
            copied = 0
            while chunk := source.read(1024 * 1024):
                copied = budget.add_chunk(upload.filename, copied, len(chunk))
                output.write(chunk)
            after = os.fstat(source.fileno())
            if _file_identity(after) != upload.identity or copied != upload.size_bytes:
                raise _reject(
                    "file_changed",
                    f"Uploaded video changed during copy: {upload.filename}",
                    f"上传视频在复制期间发生变化：{upload.filename}",
                )
    except Exception:
        destination.unlink(missing_ok=True)
        raise
