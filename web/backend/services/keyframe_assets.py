"""Owned persistent storage for annotation keyframe thumbnails."""

from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Iterable

DEFAULT_THUMBNAIL_ROOT = Path(__file__).parents[3] / "data" / "keyframe_thumbnails"
_ASSET_NAME = re.compile(r"^[0-9a-f]{32}\.jpg$")


class KeyframeAssetError(RuntimeError):
    """A persistent thumbnail could not be copied, resolved, or removed."""


def thumbnail_root() -> Path:
    """Return the configured stable asset root (separate from extraction temp space)."""

    return Path(os.environ.get("VA_KEYFRAME_THUMBNAIL_DIR", DEFAULT_THUMBNAIL_ROOT))


def persist_keyframes(record_id: int, keyframes: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy one ordered keyframe collection into storage owned only by ``record_id``."""

    record_dir = thumbnail_root() / str(record_id)
    persisted: list[dict[str, Any]] = []
    created: list[Path] = []
    try:
        for keyframe in keyframes:
            source = Path(str(keyframe["path"]))
            if not source.is_file():
                raise KeyframeAssetError(f"关键帧缩略图不存在或不是普通文件: {source}")
            record_dir.mkdir(parents=True, exist_ok=True)
            asset_name = f"{uuid.uuid4().hex}.jpg"
            destination = record_dir / asset_name
            shutil.copy2(source, destination)
            created.append(destination)
            persisted.append(
                {
                    "frame_idx": int(keyframe["frame_index"]),
                    "timestamp_sec": float(keyframe["timestamp_seconds"]),
                    "thumbnail_url": (f"/api/annotations/video/{record_id}/keyframes/{asset_name}"),
                }
            )
        return persisted
    except Exception as error:
        discard_keyframes(record_id, persisted)
        for destination in created:
            destination.unlink(missing_ok=True)
        _remove_empty_directory(record_dir)
        if isinstance(error, KeyframeAssetError):
            raise
        raise KeyframeAssetError(f"持久化关键帧缩略图失败: {error}") from error


def resolve_thumbnail(
    record_id: int,
    asset_name: str,
    keyframes: Iterable[dict[str, Any]] | None,
) -> Path | None:
    """Resolve only a filename explicitly referenced by the owning annotation record."""

    if not _ASSET_NAME.fullmatch(asset_name):
        return None
    expected_url = f"/api/annotations/video/{record_id}/keyframes/{asset_name}"
    if not any(item.get("thumbnail_url") == expected_url for item in (keyframes or [])):
        return None
    candidate = thumbnail_root() / str(record_id) / asset_name
    return candidate if candidate.is_file() else None


def discard_keyframes(record_id: int, keyframes: Iterable[dict[str, Any]] | None) -> None:
    """Idempotently remove a known persisted batch without touching other owned files."""

    record_dir = thumbnail_root() / str(record_id)
    for keyframe in keyframes or []:
        asset_name = str(keyframe.get("thumbnail_url", "")).rsplit("/", 1)[-1]
        if _ASSET_NAME.fullmatch(asset_name):
            (record_dir / asset_name).unlink(missing_ok=True)
    _remove_empty_directory(record_dir)


def prune_annotation_assets(record_id: int, keyframes: Iterable[dict[str, Any]] | None) -> None:
    """Remove stale retry assets while preserving the record's current references."""

    record_dir = thumbnail_root() / str(record_id)
    if not record_dir.is_dir():
        return
    keep = {str(item.get("thumbnail_url", "")).rsplit("/", 1)[-1] for item in (keyframes or [])}
    for candidate in record_dir.iterdir():
        if candidate.is_file() and candidate.name not in keep:
            candidate.unlink()
    _remove_empty_directory(record_dir)


def delete_annotation_assets(record_id: int) -> None:
    """Idempotently remove the directory exclusively owned by one annotation record."""

    record_dir = thumbnail_root() / str(record_id)
    try:
        shutil.rmtree(record_dir)
    except FileNotFoundError:
        return
    except OSError as error:
        raise KeyframeAssetError(f"清理标注记录 {record_id} 的关键帧缩略图失败: {error}") from error


def _remove_empty_directory(directory: Path) -> None:
    try:
        directory.rmdir()
    except (FileNotFoundError, OSError):
        pass
