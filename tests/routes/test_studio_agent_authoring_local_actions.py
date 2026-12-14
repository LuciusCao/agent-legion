"""Real git/filesystem effects for confirmed target authoring (#1636)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from server.app.auth import scoped_tokens
from server.app.services.skill_editing import SkillEditingService, SkillFileWrite
from server.app.services.skill_lock_store import SkillLockStore
from server.app.services.skill_shared_swap import write_shared_materials
from server.app.skills.config import LockedSkill, SkillsLock

TARGET = "authoring-local"
KEY = f"{TARGET}/write-script"


def _git(repo: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="test",
        GIT_AUTHOR_EMAIL="test@local",
        GIT_COMMITTER_NAME="test",
        GIT_COMMITTER_EMAIL="test@local",
    )
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def _make_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "SKILL.md").write_text("# Original\n", encoding="utf-8")
    (repo / "contract.yaml").write_text(
        "files:\n  - path: script.md\n    format: text\n", encoding="utf-8"
    )
    (repo / "references").mkdir()
    (repo / "references" / "output-contract.md").write_text("# contract\n", encoding="utf-8")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "validate_output.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial", "--no-gpg-sign")
    _git(repo, "tag", "v1.0.0")


@pytest.fixture
def local_home(tmp_path, monkeypatch, job_db):
    home = tmp_path / "home"
    repo = home / ".agents" / "skills" / KEY
    _make_repo(repo)
    monkeypatch.setenv("HOME", str(home))
    job_db.create_workspace(TARGET, workspace_id=TARGET)
    return repo


def _scoped(client, job_db):
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(job_db, admin_id)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _create(scoped, action: dict, key: str):
    return scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{TARGET}/action-requests",
        json={"action": action, "idempotency_key": key},
    )


def _confirm(client, request: dict):
    return client.post(
        f"/api/studio-agent/action-requests/{request['id']}/confirm",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": request["version"],
            "confirmation_key": "local-human",
        },
    )


def _expire_lease(job_db, request_id: str) -> None:
    with job_db.write() as conn:
        conn.execute(
            "update studio_agent_action_requests"
            " set claim_expires_at=current_timestamp - interval '1 second' where id=%s",
            (request_id,),
        )


def _skill_action(head: str, tag: str = "v2.0.0") -> dict:
    return {
        "kind": "skill_version_save",
        "skill_key": KEY,
        "files": [{"path": "SKILL.md", "content": "# Confirmed v2\n"}],
        "new_tag": tag,
        "message": "confirmed target edit",
        "expected_head": head,
    }


def _shared_files(text: str = "# shared v2\n") -> list[dict[str, str]]:
    mapping = {
        "version": 1,
        "materials": [{"source": "references/style.md", "skills": ["write-script"]}],
    }
    return [
        {"path": "map.json", "content": json.dumps(mapping, sort_keys=True)},
        {"path": "references/style.md", "content": text},
    ]


def test_skill_action_commits_once_preserves_pin_and_recovers_receipt(
    client_factory, job_db, local_home, monkeypatch
) -> None:
    old_head = _git(local_home, "rev-parse", "HEAD")
    store = SkillLockStore(job_db.dsn_identity)
    lock = store.get_lock() or SkillsLock()
    lock.skills[KEY] = LockedSkill(repo=str(local_home), refs={"v1.0.0": old_head})
    store.put_lock(lock)
    with client_factory(fresh=True) as client:
        scoped = _scoped(client, job_db)
        latest = scoped.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/skills/{KEY}"
        ).json()
        assert latest["commit"] == old_head
        request = _create(scoped, _skill_action(old_head), "skill-crash").json()["request"]
        assert _git(local_home, "rev-parse", "HEAD") == old_head

        app_db = client.app.state.job_db
        original = app_db.resolve_studio_agent_action_request

        def crash_resolve(*args, **kwargs):
            raise RuntimeError("skill receipt crashed")

        monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
        with pytest.raises(RuntimeError, match="skill receipt crashed"):
            _confirm(client, request)
        commit = _git(local_home, "rev-parse", "HEAD")
        assert commit != old_head
        assert _git(local_home, "rev-parse", "v2.0.0^{commit}") == commit
        assert request["id"] in _git(local_home, "log", "-1", "--format=%B")

        monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
        _expire_lease(job_db, request["id"])
        recovered = _confirm(client, request)
        assert recovered.status_code == 200, recovered.text
        result = recovered.json()["request"]["result"]
        assert result["skill_commit"] == commit
        assert result["skill_previous_head"] == old_head
        assert _git(local_home, "rev-parse", "HEAD") == commit
        assert _confirm(client, request).json()["request"]["result"] == result

        default = scoped.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/skills/{KEY}"
        ).json()
        pinned = scoped.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/skills/{KEY}",
            params={"ref": "v1.0.0"},
        ).json()
        assert default["commit"] == commit
        assert pinned["commit"] == old_head
        assert (store.get_lock() or SkillsLock()).skills[KEY].refs == {"v1.0.0": old_head}


def test_skill_action_rejects_head_race_without_tag_or_overwrite(
    client_factory, job_db, local_home
) -> None:
    old_head = _git(local_home, "rev-parse", "HEAD")
    with client_factory(fresh=True) as client:
        scoped = _scoped(client, job_db)
        request = _create(scoped, _skill_action(old_head), "skill-race").json()["request"]
        external = SkillEditingService().save_version(
            KEY,
            [SkillFileWrite("SKILL.md", "# External\n")],
            "v1.1.0",
            "external edit",
        )
        assert external is not None
        external_head = external["commit"]

        rejected = _confirm(client, request)
        assert rejected.status_code == 409, rejected.text
        assert _git(local_home, "rev-parse", "HEAD") == external_head
        assert _git(local_home, "show", "v1.1.0:SKILL.md") == "# External"
        assert _git(local_home, "tag", "--list", "v2.0.0") == ""
        assert job_db.get_studio_agent_action_request(request["id"])["status"] == "pending"

        replacement = _create(scoped, _skill_action(external_head), "skill-current").json()[
            "request"
        ]
        assert _confirm(client, replacement).status_code == 200
        assert _git(local_home, "show", "v2.0.0:SKILL.md") == "# Confirmed v2"


def test_skill_validation_rollback_returns_pending_without_partial_commit(
    client_factory, job_db, local_home
) -> None:
    old_head = _git(local_home, "rev-parse", "HEAD")
    with client_factory(fresh=True) as client:
        scoped = _scoped(client, job_db)
        action = _skill_action(old_head, "v9.9.9")
        action["files"] = [{"path": "contract.yaml", "content": "files: ["}]
        request = _create(scoped, action, "skill-invalid").json()["request"]

        rejected = _confirm(client, request)

        assert rejected.status_code == 422, rejected.text
        current = job_db.get_studio_agent_action_request(request["id"])
        assert current["status"] == "pending"
        assert _git(local_home, "rev-parse", "HEAD") == old_head
        assert _git(local_home, "tag", "--list", "v9.9.9") == ""
        assert _git(local_home, "status", "--porcelain") == ""
        cancelled = client.post(
            f"/api/studio-agent/action-requests/{request['id']}/cancel",
            json={
                "expected_payload_hash": request["payload_hash"],
                "expected_version": current["version"],
            },
        )
        assert cancelled.status_code == 200, cancelled.text
        assert _git(local_home, "rev-parse", "HEAD") == old_head


def test_shared_material_action_swaps_once_without_propagation_and_recovers(
    client_factory, job_db, local_home, monkeypatch
) -> None:
    old_head = _git(local_home, "rev-parse", "HEAD")
    with client_factory(fresh=True) as client:
        scoped = _scoped(client, job_db)
        empty = scoped.get(f"/api/studio-agent/tools/target-workspaces/{TARGET}/skills-shared")
        assert empty.status_code == 200, empty.text
        assert empty.json()["files"] == []
        action = {
            "kind": "shared_materials_save",
            "files": _shared_files(),
            "expected_snapshot_hash": empty.json()["snapshot_hash"],
        }
        request = _create(scoped, action, "shared-crash").json()["request"]
        shared_dir = local_home.parent / "_shared"
        assert not shared_dir.exists()

        app_db = client.app.state.job_db
        original = app_db.resolve_studio_agent_action_request

        def crash_resolve(*args, **kwargs):
            raise RuntimeError("shared receipt crashed")

        monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", crash_resolve)
        with pytest.raises(RuntimeError, match="shared receipt crashed"):
            _confirm(client, request)
        assert (shared_dir / "references" / "style.md").read_text() == "# shared v2\n"
        inode = shared_dir.stat().st_ino

        monkeypatch.setattr(app_db, "resolve_studio_agent_action_request", original)
        _expire_lease(job_db, request["id"])
        recovered = _confirm(client, request)
        assert recovered.status_code == 200, recovered.text
        assert (
            recovered.json()["request"]["result"]["shared_previous_snapshot_hash"]
            == empty.json()["snapshot_hash"]
        )
        assert shared_dir.stat().st_ino == inode
        assert _git(local_home, "rev-parse", "HEAD") == old_head
        assert _confirm(client, request).status_code == 200
        assert shared_dir.stat().st_ino == inode

        read = scoped.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/skills-shared"
        ).json()
        assert (
            read["snapshot_hash"] == recovered.json()["request"]["result"]["shared_snapshot_hash"]
        )
        assert {item["path"] for item in read["files"]} == {"map.json", "references/style.md"}


def test_shared_material_base_race_keeps_external_full_state(
    client_factory, job_db, local_home
) -> None:
    with client_factory(fresh=True) as client:
        scoped = _scoped(client, job_db)
        empty = scoped.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/skills-shared"
        ).json()
        action = {
            "kind": "shared_materials_save",
            "files": _shared_files(),
            "expected_snapshot_hash": empty["snapshot_hash"],
        }
        request = _create(scoped, action, "shared-race").json()["request"]
        shared_dir = local_home.parent / "_shared"
        external_files = [(item["path"], item["content"]) for item in _shared_files("# external\n")]
        write_shared_materials(shared_dir, external_files, shared_dir.parent.parent)

        rejected = _confirm(client, request)
        assert rejected.status_code == 409, rejected.text
        assert (shared_dir / "references" / "style.md").read_text() == "# external\n"
        assert job_db.get_studio_agent_action_request(request["id"])["status"] == "pending"
        current = scoped.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/skills-shared"
        ).json()
        replacement = _create(
            scoped,
            dict(action, expected_snapshot_hash=current["snapshot_hash"]),
            "shared-current",
        ).json()["request"]
        assert _confirm(client, replacement).status_code == 200
        assert (shared_dir / "references" / "style.md").read_text() == "# shared v2\n"
