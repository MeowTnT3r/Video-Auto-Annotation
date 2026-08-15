"""Owned persistent storage for annotation keyframe thumbnails."""

from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path
from dataclasses import dataclass
from typing import Iterable, Literal, Mapping, TypedDict, cast

DEFAULT_THUMBNAIL_ROOT = Path(__file__).parents[3] / "data" / "keyframe_thumbnails"
_ASSET_NAME = re.compile(r"^[0-9a-f]{32}\.jpg$")
_TOMBSTONE_NAME = re.compile(
    r"^(?P<kind>task|annotation_record)-(?P<owner_id>[0-9]+)-[0-9a-f]{32}$"
)
DeletionOwnerKind = Literal["task", "annotation_record"]


class KeyframeAssetError(RuntimeError):
    """A persistent thumbnail could not be copied, resolved, or removed."""


class ExtractedKeyframe(TypedDict):
    """Temporary extraction metadata consumed by persistent storage."""

    path: str
    frame_index: int
    timestamp_seconds: float


class PersistedKeyframe(TypedDict):
    """Stable metadata stored on one annotation record."""

    frame_idx: int
    timestamp_sec: float
    thumbnail_url: str


@dataclass
class StagedAssetDeletion:
    """A reversible group of owned asset directories awaiting database commit."""

    tombstone: Path | None

    def rollback(self) -> None:
        if self.tombstone is None or not self.tombstone.is_dir():
            return
        root = thumbnail_root()
        for staged_dir in self.tombstone.iterdir():
            staged_dir.rename(root / staged_dir.name)
        _remove_empty_directory(self.tombstone)
        _remove_empty_directory(root / ".trash")

    def finalize(self) -> None:
        if self.tombstone is None:
            return
        _remove_tree(self.tombstone, "清理已提交的关键帧缩略图失败")
        _remove_empty_directory(thumbnail_root() / ".trash")


def thumbnail_root() -> Path:
    """Return the configured stable asset root (separate from extraction temp space)."""

    return Path(os.environ.get("VA_KEYFRAME_THUMBNAIL_DIR", DEFAULT_THUMBNAIL_ROOT))


def persist_keyframes(
    record_id: int, keyframes: Iterable[ExtractedKeyframe]
) -> list[PersistedKeyframe]:
    """Copy one ordered keyframe collection into storage owned only by ``record_id``."""

    record_dir = thumbnail_root() / str(record_id)
    persisted: list[PersistedKeyframe] = []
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
    keyframes: Iterable[Mapping[str, object]] | None,
) -> Path | None:
    """Resolve only a filename explicitly referenced by the owning annotation record."""

    if not _ASSET_NAME.fullmatch(asset_name):
        return None
    expected_url = f"/api/annotations/video/{record_id}/keyframes/{asset_name}"
    if not any(item.get("thumbnail_url") == expected_url for item in (keyframes or [])):
        return None
    candidate = thumbnail_root() / str(record_id) / asset_name
    return candidate if candidate.is_file() else None


def discard_keyframes(record_id: int, keyframes: Iterable[Mapping[str, object]] | None) -> None:
    """Idempotently remove a known persisted batch without touching other owned files."""

    record_dir = thumbnail_root() / str(record_id)
    for keyframe in keyframes or []:
        asset_name = _referenced_asset_name(keyframe)
        if asset_name is not None:
            (record_dir / asset_name).unlink(missing_ok=True)
    _remove_empty_directory(record_dir)


def prune_annotation_assets(
    record_id: int, keyframes: Iterable[Mapping[str, object]] | None
) -> None:
    """Remove stale retry assets while preserving the record's current references."""

    record_dir = thumbnail_root() / str(record_id)
    if not record_dir.is_dir():
        return
    keep = {
        asset_name
        for item in (keyframes or [])
        if (asset_name := _referenced_asset_name(item)) is not None
    }
    for candidate in record_dir.iterdir():
        if candidate.is_file() and candidate.name not in keep:
            candidate.unlink()
    _remove_empty_directory(record_dir)


def delete_annotation_assets(record_id: int) -> None:
    """Idempotently remove the directory exclusively owned by one annotation record."""

    record_dir = thumbnail_root() / str(record_id)
    _remove_tree(record_dir, f"清理标注记录 {record_id} 的关键帧缩略图失败")


def stage_asset_deletion(
    record_ids: Iterable[int], owner_kind: DeletionOwnerKind, owner_id: int
) -> StagedAssetDeletion:
    """Move owned directories to one reversible tombstone before database deletion."""

    root = thumbnail_root()
    sources = [root / str(record_id) for record_id in record_ids]
    existing = [source for source in sources if source.is_dir()]
    if not existing:
        return StagedAssetDeletion(None)
    tombstone = root / ".trash" / f"{owner_kind}-{owner_id}-{uuid.uuid4().hex}"
    tombstone.mkdir(parents=True)
    staged = StagedAssetDeletion(tombstone)
    try:
        for source in existing:
            source.rename(tombstone / source.name)
        return staged
    except OSError as error:
        staged.rollback()
        raise KeyframeAssetError(f"暂存关键帧缩略图清理失败: {error}") from error


def finalize_pending_deletions(owner_kind: DeletionOwnerKind, owner_id: int) -> bool:
    """Retry tombstone cleanup after a prior post-commit filesystem failure."""

    trash = thumbnail_root() / ".trash"
    if not trash.is_dir():
        return False
    tombstones = list(trash.glob(f"{owner_kind}-{owner_id}-*"))
    for tombstone in tombstones:
        _remove_tree(tombstone, "重试清理关键帧缩略图失败")
    _remove_empty_directory(trash)
    return bool(tombstones)


def reconcile_staged_deletions(task_ids: set[int], annotation_record_ids: set[int]) -> None:
    """Recover deletion tombstones after restart according to committed database state."""

    trash = thumbnail_root() / ".trash"
    if not trash.is_dir():
        return
    existing_owners = {
        "task": task_ids,
        "annotation_record": annotation_record_ids,
    }
    for tombstone in trash.iterdir():
        match = _TOMBSTONE_NAME.fullmatch(tombstone.name)
        if match is None or not tombstone.is_dir():
            continue
        owner_kind = cast(DeletionOwnerKind, match.group("kind"))
        owner_id = int(match.group("owner_id"))
        staged = StagedAssetDeletion(tombstone)
        if owner_id in existing_owners[owner_kind]:
            staged.rollback()
        else:
            staged.finalize()
    _remove_empty_directory(trash)


def _remove_empty_directory(directory: Path) -> None:
    try:
        directory.rmdir()
    except (FileNotFoundError, OSError):
        pass


def _referenced_asset_name(keyframe: Mapping[str, object]) -> str | None:
    asset_name = str(keyframe.get("thumbnail_url", "")).rsplit("/", 1)[-1]
    return asset_name if _ASSET_NAME.fullmatch(asset_name) else None


def _remove_tree(directory: Path, message: str) -> None:
    try:
        shutil.rmtree(directory)
    except FileNotFoundError:
        return
    except OSError as error:
        raise KeyframeAssetError(f"{message}: {error}") from error
