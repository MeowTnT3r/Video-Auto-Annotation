"""Public-boundary tests for safe local video task inputs."""

import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from src.video_agent.core.config import settings
from web.backend.models import Task, VideoAnnotationRecord
from web.backend.services.task_manager import TaskManager
from web.backend.services.agent import TaskToolSet
from web.backend.services import task_manager as task_manager_module
from web.backend.services.video_input import (
    StagedUpload,
    VideoInputError,
    VideoInputPolicy,
    copy_validated_upload,
    create_upload_staging_area,
    release_upload_staging_area,
    validate_local_video_paths,
    validate_uploaded_video_files,
)


def _policy(root: Path, *, file_limit: int = 1024, task_limit: int = 2048) -> VideoInputPolicy:
    return VideoInputPolicy(
        allowed_roots=(root,),
        supported_extensions=frozenset({".mp4", ".mov"}),
        max_file_size_bytes=file_limit,
        max_task_size_bytes=task_limit,
    )


def test_local_video_inside_allowed_root_is_normalized(tmp_path: Path) -> None:
    input_root = tmp_path / "inputs"
    nested = input_root / "nested"
    nested.mkdir(parents=True)
    video = nested / "clip.MP4"
    video.write_bytes(b"video")

    validated = validate_local_video_paths([str(video)], _policy(input_root))

    assert validated == [str(video.resolve())]


@pytest.mark.parametrize(
    ("relative_path", "expected_code"),
    [
        ("folder", "not_regular_file"),
        ("notes.txt", "unsupported_extension"),
        ("missing.mp4", "path_not_found"),
    ],
)
def test_invalid_file_kind_is_rejected(
    tmp_path: Path, relative_path: str, expected_code: str
) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    target = input_root / relative_path
    if target.suffix == ".txt":
        target.write_text("not video", encoding="utf-8")
    elif not target.suffix:
        target.mkdir()

    with pytest.raises(VideoInputError) as raised:
        validate_local_video_paths([str(target)], _policy(input_root))

    assert raised.value.code == expected_code


def test_outside_root_and_parent_traversal_are_rejected(tmp_path: Path) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"video")
    traversal = input_root / ".." / outside.name

    for candidate in (outside, traversal):
        with pytest.raises(VideoInputError) as raised:
            validate_local_video_paths([str(candidate)], _policy(input_root))
        assert raised.value.code == "outside_allowed_roots"


def test_duplicate_canonical_path_is_rejected(tmp_path: Path) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    video = input_root / "clip.mp4"
    video.write_bytes(b"video")

    with pytest.raises(VideoInputError) as raised:
        validate_local_video_paths(
            [str(video), str(input_root / "." / "clip.mp4")],
            _policy(input_root),
        )

    assert raised.value.code == "duplicate_path"


def test_file_and_task_size_limits_are_enforced(tmp_path: Path) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    first = input_root / "first.mp4"
    second = input_root / "second.mov"
    first.write_bytes(b"123456")
    second.write_bytes(b"12345")

    with pytest.raises(VideoInputError) as single:
        validate_local_video_paths(
            [str(first)], _policy(input_root, file_limit=5)
        )
    assert single.value.code == "file_too_large"

    with pytest.raises(VideoInputError) as total:
        validate_local_video_paths(
            [str(first), str(second)],
            _policy(input_root, file_limit=10, task_limit=10),
        )
    assert total.value.code == "task_too_large"


def test_symlink_escape_is_rejected_when_supported(tmp_path: Path) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    outside_root = tmp_path / "outside"
    outside_root.mkdir()
    outside = outside_root / "outside.mp4"
    outside.write_bytes(b"video")
    link = input_root / "linked"
    try:
        link.symlink_to(outside_root, target_is_directory=True)
    except OSError as error:
        if os.name != "nt":
            pytest.skip(f"symlinks unavailable on this platform: {error}")
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside_root)],
            check=False,
            capture_output=True,
        )
        if created.returncode != 0:
            pytest.skip("directory links unavailable on this Windows host")

    with pytest.raises(VideoInputError) as raised:
        validate_local_video_paths([str(link / outside.name)], _policy(input_root))

    assert raised.value.code == "outside_allowed_roots"


def test_file_change_during_validation_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    video = input_root / "clip.mp4"
    video.write_bytes(b"video")
    original_stat = Path.stat
    video_stat_calls = 0

    def changing_stat(path: Path, *args, **kwargs):
        nonlocal video_stat_calls
        if path == video:
            video_stat_calls += 1
            if video_stat_calls == 2:
                video.write_bytes(b"changed-video")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", changing_stat)

    with pytest.raises(VideoInputError) as raised:
        validate_local_video_paths([str(video)], _policy(input_root))

    assert raised.value.code == "file_changed"


def test_invalid_batch_creates_no_partial_task_or_records(
    db_session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    valid = input_root / "valid.mp4"
    valid.write_bytes(b"video")
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"video")
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(input_root)])
    monkeypatch.setattr(settings, "max_video_file_size_bytes", 1024)
    monkeypatch.setattr(settings, "max_task_video_size_bytes", 2048)

    with pytest.raises(VideoInputError) as raised:
        TaskManager.create_task(
            db_session,
            name="must-be-atomic",
            video_paths=[str(valid), str(outside)],
        )

    assert raised.value.code == "outside_allowed_roots"
    assert db_session.execute(select(Task)).scalars().all() == []
    assert db_session.execute(select(VideoAnnotationRecord)).scalars().all() == []


def test_rest_rejects_invalid_local_video_with_stable_4xx(
    route_client, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, session_factory = route_client
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"video")
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(input_root)])

    response = client.post(
        "/api/tasks",
        json={"name": "invalid-rest", "video_paths": [str(outside)]},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == {
        "code": "outside_allowed_roots",
        "message": f"Video file is outside the allowed input roots: {outside}",
    }
    with session_factory() as db:
        assert db.execute(select(Task)).scalars().all() == []


def test_rest_uses_413_for_video_size_limit(
    route_client, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _session_factory = route_client
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    video = input_root / "large.mp4"
    video.write_bytes(b"123456")
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(input_root)])
    monkeypatch.setattr(settings, "max_video_file_size_bytes", 5)

    response = client.post(
        "/api/tasks",
        json={"name": "too-large", "video_paths": [str(video)]},
    )

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "file_too_large"


def test_agent_reuses_boundary_and_returns_equivalent_chinese_error(
    db_session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"video")
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(input_root)])

    result = TaskToolSet(db_session).execute(
        "create_task",
        {"name": "invalid-agent", "video_paths": [str(outside)]},
    )

    assert result == {
        "ok": False,
        "error": f"视频文件不在允许的输入目录内：{outside}",
    }
    assert db_session.execute(select(Task)).scalars().all() == []


def test_upload_staging_is_not_treated_as_an_allowed_local_root(
    route_client, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, session_factory = route_client
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    upload_root = tmp_path / "uploads"
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(input_root)])
    monkeypatch.setattr(task_manager_module, "UPLOAD_DIR", str(upload_root))

    response = client.post(
        "/api/tasks/upload",
        data={"name": "uploaded"},
        files=[("files", ("clip.MP4", b"video", "video/mp4"))],
    )

    assert response.status_code == 201
    assert response.json()["max_workers"] == 5
    task_id = response.json()["id"]
    with session_factory() as db:
        record = db.execute(select(VideoAnnotationRecord)).scalar_one()
        assert record.file_path == str(upload_root / str(task_id) / "clip.MP4")
        assert Path(record.file_path).read_bytes() == b"video"


@pytest.mark.parametrize("max_workers", ["0", "-1", "21", str(10**100)])
def test_multipart_rejects_invalid_max_workers_before_task_creation(
    route_client, max_workers: str
) -> None:
    client, session_factory = route_client

    response = client.post(
        "/api/tasks/upload",
        data={"name": "invalid-workers", "max_workers": max_workers},
    )

    assert response.status_code == 422
    with session_factory() as db:
        assert db.execute(select(Task)).scalars().all() == []


def test_unsupported_upload_is_rejected_without_creating_empty_task(
    route_client, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, session_factory = route_client
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(input_root)])

    response = client.post(
        "/api/tasks/upload",
        data={"name": "unsupported"},
        files=[("files", ("notes.txt", b"text", "text/plain"))],
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "unsupported_extension"
    with session_factory() as db:
        assert db.execute(select(Task)).scalars().all() == []


def test_unsafe_upload_filename_cannot_escape_staging_directory(
    route_client, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _session_factory = route_client
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    escaped = tmp_path / "escape.mp4"
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(input_root)])

    response = client.post(
        "/api/tasks/upload",
        data={"name": "unsafe-name"},
        files=[("files", ("../escape.mp4", b"video", "video/mp4"))],
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "unsafe_filename"
    assert not escaped.exists()


def test_declared_upload_staging_root_cannot_smuggle_an_outside_file(
    db_session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"video")
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(input_root)])
    staging_area = create_upload_staging_area()

    try:
        with pytest.raises(VideoInputError) as raised:
            TaskManager.create_task(
                db_session,
                name="forged-upload",
                uploaded_files=[
                    StagedUpload(outside, "outside.mp4", staging_area.token)
                ],
            )
    finally:
        release_upload_staging_area(staging_area)

    assert raised.value.code == "outside_upload_staging"
    assert db_session.execute(select(Task)).scalars().all() == []


def test_forged_upload_staging_token_is_rejected(
    db_session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"video")
    monkeypatch.setattr(settings, "allowed_video_input_roots", [str(input_root)])

    with pytest.raises(VideoInputError) as raised:
        TaskManager.create_task(
            db_session,
            name="forged-token",
            uploaded_files=[StagedUpload(outside, "outside.mp4", "forged")],
        )

    assert raised.value.code == "invalid_upload_staging"
    assert db_session.execute(select(Task)).scalars().all() == []


def test_upload_changed_after_validation_is_not_copied(
    tmp_path: Path,
) -> None:
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    staging_area = create_upload_staging_area()
    source = staging_area.root / "staged"
    try:
        source.write_bytes(b"first")
        policy = _policy(input_root)
        upload = StagedUpload(source, "clip.mp4", staging_area.token)
        validated = validate_uploaded_video_files([upload], policy)[0]
        source.write_bytes(b"other")

        with pytest.raises(VideoInputError) as raised:
            copy_validated_upload(validated, tmp_path / "copied.mp4", policy)
    finally:
        release_upload_staging_area(staging_area)

    assert raised.value.code == "file_changed"
    assert not (tmp_path / "copied.mp4").exists()
