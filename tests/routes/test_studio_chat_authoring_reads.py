"""Full-session read mirrors used by target-authoring suggestion cards."""

from __future__ import annotations

from types import SimpleNamespace

from server.app.auth.scoped_tokens import mint_scoped_token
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

    def read_skill(self, target, skill_key, *, ref=None):
        skill_calls.append((target, skill_key, ref))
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
        ("studio_target_authoring", "studio_target_authoring/review", None),
        ("studio_target_authoring", "studio_target_authoring/review", None),
    ]
    assert shared_calls == ["studio_target_authoring", "studio_target_authoring"]

    token = mint_scoped_token(job_db, editor_id, workspace_id="studio_home")
    scoped = editor.get(
        _path("studio_target_authoring", "workflow/draft"),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert scoped.status_code == 403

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
