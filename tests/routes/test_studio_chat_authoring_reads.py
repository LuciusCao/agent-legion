"""Full-session read mirrors used by target-authoring suggestion cards."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

from server.app.auth.scoped_tokens import mint_scoped_token
from server.app.services.skill_shared_snapshot import shared_materials_snapshot
from server.app.services.skill_shared_swap import write_shared_materials
from server.app.services.studio_agent_cross_workspace_reads import (
    StudioAgentCrossWorkspaceReads,
)
from server.app.studio_chat import authoring_access

_DRAFT = """schema_version: 2
key: studio_target_authoring
label: Target draft
nodes:
  _start:
    type: start
  review:
    type: code
    label: Review
edges:
  - from: _start
    to: review
"""
_CODE = 'def run(ctx):\n    return {"ok": True}\n'
_BASE = "/api/workspaces/studio_home/studio-chat/target-workspaces"


def _member(client, username: str):
    password = "member-password-1"
    response = client.post("/api/users", json={"username": username, "password": password})
    assert response.status_code == 201, response.text
    user_id = response.json()["id"]
    session = client.__class__(client.app)
    response = session.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    session.headers["x-agent-legion-request"] = "1"
    return session, user_id


def _workspace(client, workspace_id: str, name: str) -> None:
    response = client.post("/api/workspaces", json={"id": workspace_id, "name": name})
    assert response.status_code == 200, response.text


def _path(target: str, suffix: str) -> str:
    return f"{_BASE}/{target}/{suffix}"


def test_target_authoring_reads_support_viewers_and_recheck_revocation(
    client, job_db, monkeypatch
) -> None:
    _workspace(client, "studio_home", "Studio Home")
    _workspace(client, "studio_target_authoring", "Studio Target")
    editor, editor_id = _member(client, "studio-authoring-editor")
    viewer, viewer_id = _member(client, "studio-authoring-viewer")
    for workspace_id in ("studio_home", "studio_target_authoring"):
        job_db.upsert_workspace_member(workspace_id, editor_id, "editor")
        job_db.upsert_workspace_member(workspace_id, viewer_id, "viewer")

    saved = client.put(
        "/api/workspaces/studio_target_authoring/workflow-draft",
        json={"definition_yaml": _DRAFT, "base_generation": 0},
    )
    assert saved.status_code == 200, saved.text
    code = client.put(
        "/api/workspaces/studio_target_authoring/nodes/review/code",
        json={"code": _CODE},
    )
    assert code.status_code == 200, code.text

    skill_calls = []
    shared_calls = []

    def read_skill(self, target, skill_key, *, ref=None, for_edit=False):
        skill_calls.append((target, skill_key, ref, for_edit))
        return {
            "key": skill_key,
            "ref": ref or "HEAD",
            "commit": "c" * 40,
            "available": True,
            "tags": ["v1"],
            "files": [{"path": "SKILL.md", "size": 8, "content": "# Review\n", "truncated": False}],
        }

    def read_shared(target):
        shared_calls.append(target)
        return (
            [
                {
                    "path": "map.json",
                    "size": 16,
                    "content": '{"materials":[]}',
                    "truncated": False,
                }
            ],
            "d" * 64,
            SimpleNamespace(generation=2),
        )

    monkeypatch.setattr(StudioAgentCrossWorkspaceReads, "get_skill", read_skill)
    monkeypatch.setattr(authoring_access, "shared_materials_snapshot", read_shared)

    for session in (editor, viewer):
        draft = session.get(_path("studio_target_authoring", "workflow/draft"))
        assert draft.status_code == 200, draft.text
        assert draft.json()["generation"] == 1
        assert "Target draft" in draft.json()["definition_yaml"]
        node = session.get(_path("studio_target_authoring", "nodes/review/code"))
        assert node.status_code == 200, node.text
        assert node.json()["has_draft"] is True
        assert node.json()["draft_code"] == _CODE
        skill = session.get(
            _path("studio_target_authoring", "skills/studio_target_authoring/review")
        )
        assert skill.status_code == 200, skill.text
        assert skill.json()["files"][0]["content"] == "# Review\n"
        shared = session.get(_path("studio_target_authoring", "skills-shared"))
        assert shared.status_code == 200, shared.text
        assert shared.json() == {
            "workspace_id": "studio_target_authoring",
            "map": {"materials": []},
            "files": [
                {
                    "path": "map.json",
                    "size": 16,
                    "content": '{"materials":[]}',
                    "truncated": False,
                }
            ],
            "snapshot_hash": "d" * 64,
            "snapshot_generation": 2,
        }

    assert skill_calls == [
        ("studio_target_authoring", "studio_target_authoring/review", None, True),
        ("studio_target_authoring", "studio_target_authoring/review", None, True),
    ]
    assert shared_calls == ["studio_target_authoring", "studio_target_authoring"]

    token = mint_scoped_token(job_db, editor_id, workspace_id="studio_home")
    scoped = editor.get(
        _path("studio_target_authoring", "workflow/draft"),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert scoped.status_code == 403
    scoped_preview = editor.get(
        _path(
            "studio_target_authoring",
            "action-requests/sar-1/skill-version-preview",
        ),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert scoped_preview.status_code == 403

    job_db.delete_workspace_member("studio_target_authoring", editor_id)
    for suffix in (
        "workflow/draft",
        "nodes/review/code",
        "skills/studio_target_authoring/review",
        "skills-shared",
    ):
        revoked = editor.get(_path("studio_target_authoring", suffix))
        unknown = editor.get(_path("missing-target", suffix))
        assert revoked.status_code == 404, revoked.text
        assert unknown.status_code == 404, unknown.text
        assert revoked.json() == unknown.json()
    assert len(skill_calls) == 2
    assert len(shared_calls) == 2


def _git(repo, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    return result.stdout.strip()


def test_target_skill_review_uses_complete_committed_snapshot_without_writes(
    client, job_db, monkeypatch, tmp_path
) -> None:
    _workspace(client, "studio_home", "Skill Home")
    _workspace(client, "studio_skill_target", "Skill Target")
    viewer, viewer_id = _member(client, "studio-skill-viewer")
    for workspace_id in ("studio_home", "studio_skill_target"):
        job_db.upsert_workspace_member(workspace_id, viewer_id, "viewer")
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = tmp_path / ".agents" / "skills" / "studio_skill_target" / "review"
    (repo / "assets").mkdir(parents=True)
    (repo / "references").mkdir()
    (repo / "scripts").mkdir()
    files = {
        "SKILL.md": "# Review\n",
        "README.md": "# 当前 README\n",
        "assets/notes.txt": "当前 assets 文本\n",
        "references/output-contract.md": "# Contract\n",
        "scripts/validate_output.py": "raise SystemExit(0)\n",
    }
    for path, content in files.items():
        (repo / path).write_text(content, encoding="utf-8")
    _git(repo, "init")
    _git(repo, "add", ".")
    _git(
        repo,
        "-c",
        "user.name=Acceptance",
        "-c",
        "user.email=accept@example.invalid",
        "commit",
        "-m",
        "initial",
    )
    _git(repo, "tag", "v1")
    before_head = _git(repo, "rev-parse", "HEAD")
    path = _path("studio_skill_target", "skills/studio_skill_target/review")

    response = viewer.get(path)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ref"] == "latest"
    assert body["commit"] == before_head
    contents = {item["path"]: item["content"] for item in body["files"]}
    assert contents["README.md"] == "# 当前 README\n"
    assert contents["assets/notes.txt"] == "当前 assets 文本\n"
    assert _git(repo, "status", "--porcelain") == ""
    assert _git(repo, "rev-parse", "HEAD") == before_head

    (repo / "README.md").write_text("# 更新后的 README\n", encoding="utf-8")
    (repo / "assets" / "new.txt").write_text("新增 assets 文本\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(
        repo,
        "-c",
        "user.name=Acceptance",
        "-c",
        "user.email=accept@example.invalid",
        "commit",
        "-m",
        "update root and assets",
    )
    updated_head = _git(repo, "rev-parse", "HEAD")
    updated = viewer.get(path)
    assert updated.status_code == 200, updated.text
    updated_contents = {item["path"]: item["content"] for item in updated.json()["files"]}
    assert updated.json()["commit"] == updated_head != before_head
    assert updated_contents["README.md"] == "# 更新后的 README\n"
    assert updated_contents["assets/new.txt"] == "新增 assets 文本\n"
    assert _git(repo, "status", "--porcelain") == ""

    (repo / "assets" / "escape.txt").symlink_to(tmp_path / "outside.txt")
    (tmp_path / "outside.txt").write_text("不得读取", encoding="utf-8")
    _git(repo, "add", "assets/escape.txt")
    _git(
        repo,
        "-c",
        "user.name=Acceptance",
        "-c",
        "user.email=accept@example.invalid",
        "commit",
        "-m",
        "commit unsafe link",
    )
    escaped = viewer.get(path)
    assert escaped.status_code == 422, escaped.text
    assert "不得读取" not in escaped.text

    job_db.delete_workspace_member("studio_skill_target", viewer_id)
    revoked = viewer.get(path)
    assert revoked.status_code == 404, revoked.text


def _skill_preview(session, target: str, request_id: str):
    return session.get(_path(target, f"action-requests/{request_id}/skill-version-preview"))


def test_skill_preview_reuses_shared_sync_plan_without_writes(
    client_factory, job_db, monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    with client_factory(fresh=True) as client:
        _exercise_skill_preview(client, job_db, tmp_path)


def _exercise_skill_preview(client, job_db, tmp_path) -> None:
    _workspace(client, "studio_home", "Skill Home")
    _workspace(client, "studio_skill_target", "Skill Target")
    viewer, viewer_id = _member(client, "studio-sync-viewer")
    outsider, _outsider_id = _member(client, "studio-sync-outsider")
    for workspace_id in ("studio_home", "studio_skill_target"):
        job_db.upsert_workspace_member(workspace_id, viewer_id, "viewer")
    job_db.upsert_workspace_member("studio_home", _outsider_id, "viewer")
    repo = tmp_path / ".agents" / "skills" / "studio_skill_target" / "review"
    (repo / "references").mkdir(parents=True)
    (repo / "scripts").mkdir()
    for path, content in {
        "SKILL.md": "# 旧 Review\n",
        "references/existing.md": "Skill 旧副本\n",
        "references/same.md": "已同步\n",
    }.items():
        (repo / path).write_text(content, encoding="utf-8")
    _git(repo, "init")
    _git(repo, "add", ".")
    _git(
        repo,
        "-c",
        "user.name=Acceptance",
        "-c",
        "user.email=accept@example.invalid",
        "commit",
        "-m",
        "initial",
    )
    _git(repo, "tag", "v1")
    before_head = _git(repo, "rev-parse", "HEAD")
    explicit = [{"path": "SKILL.md", "content": "# 新 Review\n"}]
    job_db.upsert_workspace_member("studio_skill_target", viewer_id, "editor")
    token = mint_scoped_token(job_db, viewer_id, workspace_id="studio_home")

    def create_request(files: list[dict[str, str]], key: str) -> dict:
        created = viewer.post(
            "/api/studio-agent/tools/target-workspaces/studio_skill_target/action-requests",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "action": {
                    "kind": "skill_version_save",
                    "skill_key": "studio_skill_target/review",
                    "files": files,
                    "new_tag": "v2",
                    "message": "preview",
                    "expected_head": before_head,
                },
                "idempotency_key": key,
            },
        )
        assert created.status_code == 200, created.text
        return created.json()["request"]

    pending = create_request(explicit, "skill-preview-current")
    conflict_pending = create_request(
        [
            *explicit,
            {"path": "references/existing.md", "content": "stale hand copy\n"},
        ],
        "skill-preview-conflict",
    )
    job_db.upsert_workspace_member("studio_skill_target", viewer_id, "viewer")

    no_map = _skill_preview(viewer, "studio_skill_target", pending["id"])
    assert no_map.status_code == 200, no_map.text
    assert no_map.json()["effective_files"] == explicit
    assert no_map.json()["synced_paths"] == []

    shared_dir = tmp_path / ".agents" / "skills" / "studio_skill_target" / "_shared"
    mapping = {
        "version": 1,
        "materials": [
            {"source": "references/existing.md", "skills": ["review"]},
            {"source": "scripts/new.py", "skills": ["review"]},
            {"source": "references/same.md", "skills": ["review"]},
            {"source": "references/other.md", "skills": ["other"]},
        ],
    }
    injected = [
        ("references/existing.md", "共享源新内容\n"),
        ("scripts/new.py", "SHARED = True\n"),
        ("references/same.md", "已同步\n"),
    ]
    write_shared_materials(
        shared_dir,
        [
            ("map.json", json.dumps(mapping)),
            *injected,
            ("references/other.md", "其他 Skill\n"),
        ],
        tmp_path / ".agents" / "skills",
    )
    before_shared = shared_materials_snapshot("studio_skill_target")

    response = _skill_preview(viewer, "studio_skill_target", pending["id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["skill"]["commit"] == before_head
    assert body["effective_files"] == [
        *explicit,
        *({"path": path, "content": content} for path, content in injected),
    ]
    assert body["synced_paths"] == [path for path, _content in injected]
    assert "references/other.md" not in body["synced_paths"]
    current = {item["path"]: item["content"] for item in body["skill"]["files"]}
    assert current["references/existing.md"] == "Skill 旧副本\n"
    assert body["effective_files"].count({"path": "references/same.md", "content": "已同步\n"}) == 1
    assert _skill_preview(outsider, "studio_skill_target", pending["id"]).status_code == 404
    assert _git(repo, "rev-parse", "HEAD") == before_head
    assert _git(repo, "status", "--porcelain") == ""
    assert shared_materials_snapshot("studio_skill_target") == before_shared

    conflict = _skill_preview(viewer, "studio_skill_target", conflict_pending["id"])
    assert conflict.status_code == 422, conflict.text
    assert "mapped shared material" in conflict.text
    assert _git(repo, "rev-parse", "HEAD") == before_head

    outside = tmp_path / "outside.txt"
    outside.write_text("不得读取", encoding="utf-8")
    (shared_dir / "references" / "existing.md").unlink()
    (shared_dir / "references" / "existing.md").symlink_to(outside)
    blocked = _skill_preview(viewer, "studio_skill_target", pending["id"])
    assert blocked.status_code == 422, blocked.text
    assert "不得读取" not in blocked.text

    job_db.delete_workspace_member("studio_skill_target", viewer_id)
    revoked = _skill_preview(viewer, "studio_skill_target", pending["id"])
    unknown = _skill_preview(viewer, "missing-target", pending["id"])
    assert revoked.status_code == unknown.status_code == 404
    assert revoked.json() == unknown.json()
    assert _git(repo, "rev-parse", "HEAD") == before_head
    assert _git(repo, "tag", "--list") == "v1"
