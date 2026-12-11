from __future__ import annotations

import hashlib
import ntpath
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from server.app.services.release_package_objects import (
    ReleasePackageObjectService,
    package_manifest_document,
)
from server.app.services.release_package_paths import (
    MAX_RELEASE_JOB_DIRECTORY_BYTES,
    release_job_directory_names,
)
from tests.fakes.storage import FakeObjectStorage

pytestmark = pytest.mark.no_db


def _portable_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold().rstrip(" .")


def test_plain_chinese_and_empty_titles() -> None:
    names = release_job_directory_names(
        [
            {"id": "job-plain", "title": "VIDEO-001"},
            {"id": "job-chinese", "title": "第一章 分数加法"},
            {"id": "job-empty", "title": ""},
            {"id": "job-blank", "title": " \t"},
            {"id": "job-normal", "title": "Normal title .txt"},
        ]
    )

    assert names["job-plain"] == "VIDEO-001"
    assert names["job-chinese"] == "第一章 分数加法"
    assert names["job-empty"] == "job-empty"
    assert names["job-blank"] == "job-blank"
    assert names["job-normal"] == "Normal title .txt"


def test_path_controls_absolute_names_and_dot_names_are_safe() -> None:
    titles = ["../outside", "C:\\tmp\\video", "/absolute/path", "line\nbreak\x00", ".", ".."]
    jobs = [{"id": f"job-{index}", "title": title} for index, title in enumerate(titles)]

    names = release_job_directory_names(jobs)

    assert names["job-1"] == "C__tmp_video"
    assert names["job-2"] == "_absolute_path"
    assert names["job-3"] == "line_break_"
    assert names["job-4"] == "job-4"
    assert names["job-5"] == "job-5"
    for name in names.values():
        assert not PurePosixPath(name).is_absolute()
        assert name not in {"", ".", ".."}
        assert not set(name) & set('<>:"/\\|?*')
        assert all(not unicodedata.category(char).startswith("C") for char in name)


def test_windows_and_archive_reserved_names_cannot_collide() -> None:
    titles = ["CON", "con.txt", "COM1", "LPT9", "CLOCK$", "manifest.json", "MANIFEST.JSON "]
    names = release_job_directory_names(
        [{"id": f"job-{index}", "title": title} for index, title in enumerate(titles)]
    )

    for index in range(5):
        assert names[f"job-{index}"].startswith("_")
    assert names["job-5"] != "manifest.json"
    assert names["job-5"].startswith("manifest.json~")
    assert len({_portable_key(name) for name in names.values()}) == len(titles)
    assert "manifest.json" not in {_portable_key(name) for name in names.values()}
    assert all(not ntpath.isreserved(name) for name in names.values())


@pytest.mark.parametrize("stem", ["CONIN$", "conin$", "CONOUT$", "conout$"])
@pytest.mark.parametrize("suffix", ["", ".txt", ".", " ", " .txt"])
def test_windows_console_device_names_are_never_reserved(stem: str, suffix: str) -> None:
    title = f"{stem}{suffix}"
    assert ntpath.isreserved(title)

    name = release_job_directory_names([{"id": "job-console", "title": title}])["job-console"]

    assert name == f"_{title.rstrip(' .')}"
    assert not ntpath.isreserved(name)


@pytest.mark.parametrize("title", ["CON .txt", "NUL .json", "LPT1 .report"])
def test_windows_reserved_stem_trailing_space_is_never_reserved(title: str) -> None:
    assert ntpath.isreserved(title)

    name = release_job_directory_names([{"id": "job-reserved", "title": title}])["job-reserved"]

    assert name == f"_{title}"
    assert not ntpath.isreserved(name)


def test_sanitized_case_and_trailing_collisions_are_unique_and_deterministic() -> None:
    jobs = [
        {"id": "job-a", "title": "same/name"},
        {"id": "job-b", "title": "same\\name"},
        {"id": "job-c", "title": "same:name"},
        {"id": "job-d", "title": "Report"},
        {"id": "job-e", "title": "report."},
        {"id": "job-f", "title": "REPORT "},
        {"id": "job-g", "title": "Ｒｅｐｏｒｔ"},
    ]

    names = release_job_directory_names(jobs)
    reversed_names = release_job_directory_names(reversed(jobs))

    assert names == reversed_names
    assert names["job-a"] == "same_name"
    assert names["job-d"] == "Report"
    assert all("~" in names[f"job-{index}"] for index in ("b", "c", "e", "f", "g"))
    assert len({_portable_key(name) for name in names.values()}) == len(jobs)


def test_utf8_truncation_and_truncated_title_conflicts() -> None:
    prefix = "题" * 120
    jobs = [
        {"id": "job-a", "title": "a" * 500},
        {"id": "job-b", "title": f"{prefix}first"},
        {"id": "job-c", "title": f"{prefix}second"},
    ]

    names = release_job_directory_names(jobs)

    assert names["job-a"] == "a" * MAX_RELEASE_JOB_DIRECTORY_BYTES
    assert len(names["job-b"].encode("utf-8")) <= MAX_RELEASE_JOB_DIRECTORY_BYTES
    assert len(names["job-c"].encode("utf-8")) <= MAX_RELEASE_JOB_DIRECTORY_BYTES
    assert _portable_key(names["job-b"]) != _portable_key(names["job-c"])
    assert "~" not in names["job-b"]
    assert names["job-c"].startswith("题")
    assert "~" in names["job-c"]


def test_literal_suffix_collision_cannot_overwrite_another_job() -> None:
    digest = hashlib.sha256(b"job-b").hexdigest()[:8]
    jobs = [
        {"id": "job-a", "title": "duplicate"},
        {"id": "job-b", "title": "duplicate"},
        {"id": "job-c", "title": f"duplicate~{digest}"},
    ]

    names = release_job_directory_names(jobs)

    assert names["job-b"] == f"duplicate~{digest}"
    assert names["job-c"] != names["job-b"]
    assert len({_portable_key(name) for name in names.values()}) == len(jobs)


def test_legacy_frozen_id_entry_path_is_not_rewritten(tmp_path: Path) -> None:
    payload = b"legacy-payload"
    job_id = "legacy-full-job-id"
    storage_key = "release-packages/legacy/1/item/raw"
    storage = FakeObjectStorage(objects={storage_key: payload})
    package = {
        "id": 1,
        "workspace_id": "legacy",
        "release_manifest_revision": 7,
        "release_manifest_hash": "manifest-hash",
        "created_by": "user:legacy",
        "created_at": None,
    }
    job = {
        "job_id": job_id,
        "workflow_revision_id": "revision-legacy",
        "workflow_definition_hash": "workflow-hash",
        "status": "succeeded",
        "reason_code": None,
        "message": None,
    }
    item = {
        "package_id": 1,
        "job_id": job_id,
        "workflow_revision_id": "revision-legacy",
        "node_key": "produce",
        "artifact_name": "result.json",
        "artifact_version": "version-legacy",
        "content_hash": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
        "entry_path": f"{job_id}/result.json",
        "storage_key": storage_key,
    }
    document = package_manifest_document(package, [job], [item])
    destination = tmp_path / "legacy.zip"

    ReleasePackageObjectService(SimpleNamespace(packages_dir=tmp_path), storage).write_zip(
        destination, document, [job], [item]
    )

    with zipfile.ZipFile(destination) as archive:
        assert archive.namelist() == ["manifest.json", f"{job_id}/result.json"]
        assert archive.read(f"{job_id}/result.json") == payload
        archive.extractall(tmp_path / "unpacked")
    assert (tmp_path / "unpacked" / job_id / "result.json").read_bytes() == payload
