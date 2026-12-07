"""Method-by-role authorization for stateless Studio prompt/workflow tools."""

from __future__ import annotations

import pytest

from server.app.auth import scoped_tokens
from tests.helpers import publish_builtin_revision

_WORKSPACE_ID = "education_video_problems_generation"
_TOOL_BASE = f"/api/studio-agent/tools/workspaces/{_WORKSPACE_ID}"
_NODE_PROMPT_PAYLOAD = {"node_key": "write_script", "prompt": "editor must not save this"}


def _seed_workspace(client, job_db) -> str:
    job_db.create_workspace("Studio prompt authorization", workspace_id=_WORKSPACE_ID)
    publish_builtin_revision(job_db, _WORKSPACE_ID)
    active = client.get(f"/api/workspaces/{_WORKSPACE_ID}/workflow-revisions/active")
    assert active.status_code == 200, active.text
    definition_yaml = active.json()["definition_yaml"] + "\n# byte-exact draft sentinel\n"
    saved = client.put(
        f"/api/workspaces/{_WORKSPACE_ID}/workflow-draft",
        json={"definition_yaml": definition_yaml},
    )
    assert saved.status_code == 200, saved.text
    return definition_yaml


def _member_client(client, job_db, username: str, role: str | None, *, bound: bool = True):
    user_id = str(job_db.create_user(username, password_hash=None)["id"])
    if role is not None:
        job_db.upsert_workspace_member(_WORKSPACE_ID, user_id, role)
    token = scoped_tokens.mint_scoped_token(
        job_db,
        user_id,
        origin="run" if bound else "user",
        workspace_id=_WORKSPACE_ID if bound else None,
    )
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _assert_draft_unchanged(job_db, before: dict, definition_yaml: str) -> None:
    after = job_db.get_workspace_workflow_draft_state(_WORKSPACE_ID)
    assert after["definition_yaml"] == definition_yaml
    assert after == before


def test_editor_gets_post_previews_but_put_is_refused_without_draft_mutation(
    client, job_db
) -> None:
    definition_yaml = _seed_workspace(client, job_db)
    editor = _member_client(client, job_db, "prompt-editor", "editor")
    before = job_db.get_workspace_workflow_draft_state(_WORKSPACE_ID)

    for suffix in ("workflow/validate", "workflow/compare"):
        response = editor.post(f"{_TOOL_BASE}/{suffix}", json={"definition_yaml": definition_yaml})
        assert response.status_code == 200, response.text
    preview = editor.post(f"{_TOOL_BASE}/node-prompt", json={"node_key": "write_script"})
    assert preview.status_code == 200, preview.text
    _assert_draft_unchanged(job_db, before, definition_yaml)

    refused = editor.put(f"{_TOOL_BASE}/node-prompt", json=_NODE_PROMPT_PAYLOAD)

    assert refused.status_code == 403, refused.text
    assert refused.json() == {"detail": "Insufficient workspace role"}
    _assert_draft_unchanged(job_db, before, definition_yaml)


@pytest.mark.parametrize(
    ("method", "suffix", "payload"),
    [
        ("PUT", "workflow/validate", {"definition_yaml": "key: replaced\n"}),
        ("PUT", "workflow/compare", {"definition_yaml": "key: replaced\n"}),
        ("PATCH", "node-prompt", _NODE_PROMPT_PAYLOAD),
        ("DELETE", "node-prompt", _NODE_PROMPT_PAYLOAD),
    ],
)
def test_editor_other_write_methods_fail_closed_without_draft_mutation(
    client, job_db, method: str, suffix: str, payload: dict
) -> None:
    definition_yaml = _seed_workspace(client, job_db)
    editor = _member_client(
        client, job_db, f"prompt-editor-{method.lower()}-{suffix.rsplit('/', 1)[-1]}", "editor"
    )
    before = job_db.get_workspace_workflow_draft_state(_WORKSPACE_ID)

    response = editor.request(method, f"{_TOOL_BASE}/{suffix}", json=payload)

    assert response.status_code == 404, response.text
    _assert_draft_unchanged(job_db, before, definition_yaml)


@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_viewer_cannot_use_node_prompt_preview_or_save(client, job_db, method: str) -> None:
    definition_yaml = _seed_workspace(client, job_db)
    viewer = _member_client(client, job_db, f"prompt-viewer-{method.lower()}", "viewer")
    before = job_db.get_workspace_workflow_draft_state(_WORKSPACE_ID)

    response = viewer.request(method, f"{_TOOL_BASE}/node-prompt", json=_NODE_PROMPT_PAYLOAD)

    assert response.status_code == 403, response.text
    _assert_draft_unchanged(job_db, before, definition_yaml)


@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_non_member_and_unknown_workspace_share_the_same_404(client, job_db, method: str) -> None:
    definition_yaml = _seed_workspace(client, job_db)
    outsider = _member_client(
        client, job_db, f"prompt-outsider-{method.lower()}", None, bound=False
    )
    before = job_db.get_workspace_workflow_draft_state(_WORKSPACE_ID)

    non_member = outsider.request(method, f"{_TOOL_BASE}/node-prompt", json=_NODE_PROMPT_PAYLOAD)
    unknown = outsider.request(
        method,
        "/api/studio-agent/tools/workspaces/no-such-workspace/node-prompt",
        json=_NODE_PROMPT_PAYLOAD,
    )

    assert non_member.status_code == unknown.status_code == 404
    assert non_member.json() == unknown.json() == {"detail": "Workspace not found"}
    _assert_draft_unchanged(job_db, before, definition_yaml)


def test_admin_scoped_token_can_still_save_node_prompt(client, job_db) -> None:
    definition_yaml = _seed_workspace(client, job_db)
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(job_db, admin_id, workspace_id=_WORKSPACE_ID)
    admin = client.__class__(client.app)
    admin.headers["authorization"] = f"Bearer {token}"
    assert (
        job_db.get_workspace_workflow_draft_state(_WORKSPACE_ID)["definition_yaml"]
        == definition_yaml
    )

    saved = admin.put(f"{_TOOL_BASE}/node-prompt", json=_NODE_PROMPT_PAYLOAD)

    assert saved.status_code == 200, saved.text
    assert saved.json()["is_default"] is False
    assert _NODE_PROMPT_PAYLOAD["prompt"] in saved.json()["definition_yaml"]
    after = job_db.get_workspace_workflow_draft_state(_WORKSPACE_ID)
    assert _NODE_PROMPT_PAYLOAD["prompt"] in after["definition_yaml"]
    assert after["definition_yaml"] != definition_yaml
