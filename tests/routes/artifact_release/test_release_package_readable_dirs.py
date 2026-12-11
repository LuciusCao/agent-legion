from __future__ import annotations

import hashlib
import json
import ntpath
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath

from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    put_artifact,
    set_manifest,
)


def _portable_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold().rstrip(" .")


def test_build_download_and_extract_readable_frozen_job_directories(
    client_factory, tmp_path: Path
) -> None:
    with client_factory(fresh=True) as client:
        workspace = "release-readable-dirs"
        response = client.post("/api/workspaces", json={"id": workspace, "name": "Release"})
        assert response.status_code == 200, response.text
        storage = FakeObjectStorage()
        client.app.state.job_artifact_objects.storage = storage
        job_db = client.app.state.job_db
        plain = create_job(job_db, workspace, "plain", title="VIDEO-001")
        chinese = create_job(job_db, workspace, "chinese", title="第一章 分数加法")
        duplicate = create_job(job_db, workspace, "duplicate", title="VIDEO-001")
        blank = create_job(job_db, workspace, "blank", title="")
        console_input = create_job(job_db, workspace, "console-input", title="CONIN$")
        console_output = create_job(job_db, workspace, "console-output", title="conout$.txt")
        spaced_reserved = create_job(job_db, workspace, "spaced-reserved", title="CON .txt")
        source_jobs = [
            plain,
            chinese,
            duplicate,
            blank,
            console_input,
            console_output,
            spaced_reserved,
        ]
        payloads = {
            str(job["id"]): f"payload-{index}".encode() for index, job in enumerate(source_jobs)
        }
        for job in source_jobs:
            put_artifact(job_db, storage, job, payloads[str(job["id"])])
        release_manifest = set_manifest(job_db, workspace, ["result.json"])

        created = client.post(
            f"/api/workspaces/{workspace}/jobs/package",
            json={
                "job_ids": [
                    duplicate["id"],
                    blank["id"],
                    console_input["id"],
                    chinese["id"],
                    console_output["id"],
                    spaced_reserved["id"],
                    plain["id"],
                ],
                "idempotency_key": "readable-directories",
            },
        )
        assert created.status_code == 200, created.text
        package_id = created.json()["package_id"]
        detail_url = f"/api/workspaces/{workspace}/packages/{package_id}"
        items_response = client.get(f"{detail_url}/items?limit=100")
        jobs_response = client.get(f"{detail_url}/jobs?limit=100")
        assert items_response.status_code == 200, items_response.text
        assert jobs_response.status_code == 200, jobs_response.text
        api_items = items_response.json()["items"]
        api_jobs = jobs_response.json()["jobs"]
        assert len(api_items) == len(api_jobs) == len(source_jobs)
        item_by_job = {item["job_id"]: item for item in api_items}
        job_by_id = {job["job_id"]: job for job in api_jobs}
        directories = {
            job_id: PurePosixPath(item["entry_path"]).parts[0]
            for job_id, item in item_by_job.items()
        }
        assert len({_portable_key(value) for value in directories.values()}) == len(source_jobs)
        assert directories[str(chinese["id"])] == "第一章 分数加法"
        assert directories[str(blank["id"])] == str(blank["id"])
        plain_id, duplicate_id = sorted((str(plain["id"]), str(duplicate["id"])))
        assert directories[plain_id] == "VIDEO-001"
        expected_suffix = hashlib.sha256(duplicate_id.encode("utf-8")).hexdigest()[:8]
        assert directories[duplicate_id] == f"VIDEO-001~{expected_suffix}"

        downloaded = client.get(f"{detail_url}/download")
        assert downloaded.status_code == 200, downloaded.text
        download_path = tmp_path / "downloaded.zip"
        download_path.write_bytes(downloaded.content)
        unpacked = tmp_path / "unpacked"
        with zipfile.ZipFile(download_path) as archive:
            assert archive.testzip() is None
            assert all(not ntpath.isreserved(name) for name in archive.namelist())
            assert set(archive.namelist()) == {
                "manifest.json",
                *(item["entry_path"] for item in api_items),
            }
            document = json.loads(archive.read("manifest.json"))
            archive.extractall(unpacked)

        assert document["release_manifest_revision"] == release_manifest["revision"]
        assert document["release_manifest_hash"] == release_manifest["manifest_hash"]
        manifest_jobs = {job["job_id"]: job for job in document["jobs"]}
        for source in source_jobs:
            job_id = str(source["id"])
            frozen_job = manifest_jobs[job_id]
            assert frozen_job["workflow_revision_id"] == source["workflow_revision_id"]
            assert frozen_job["workflow_definition_hash"] == "frozen-hash"
            assert job_by_id[job_id]["workflow_revision_id"] == source["workflow_revision_id"]
            assert len(frozen_job["items"]) == 1
            frozen_item = frozen_job["items"][0]
            assert frozen_item["entry_path"] == item_by_job[job_id]["entry_path"]
            assert frozen_item["workflow_revision_id"] == source["workflow_revision_id"]
            assert frozen_item["content_hash"] == hashlib.sha256(payloads[job_id]).hexdigest()
            extracted = unpacked.joinpath(*PurePosixPath(frozen_item["entry_path"]).parts)
            assert extracted.read_bytes() == payloads[job_id]

        with job_db.write() as conn:
            conn.execute(
                "update jobs set title='live-title-changed' where workspace_id=%s", (workspace,)
            )
        client.app.state.settings.packages_dir.joinpath(
            f"workspace-{workspace}", f"release-package-{package_id}.zip"
        ).unlink()
        rebuilt = client.get(f"{detail_url}/download")
        assert rebuilt.status_code == 200, rebuilt.text
        assert rebuilt.content == downloaded.content
