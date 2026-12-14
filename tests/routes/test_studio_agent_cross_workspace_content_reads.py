"""Authorized target-owned skill reads for cross-workspace portability (#1636)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from server.app.auth import scoped_tokens

HOME = "read-home"
TARGET = "read-target"
OTHER = "read-other"
SKILL = "review"


def _git(repo: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@t",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@t",
    )
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def _make_skill_repo(repo: Path, content: str) -> None:
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "SKILL.md").write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init", "--no-gpg-sign")
    _git(repo, "tag", "v1.0.0")


@pytest.fixture
def skill_workspaces(tmp_path, monkeypatch, job_db) -> Path:
    base = tmp_path / "home" / ".agents" / "skills"
    for workspace_id in (HOME, TARGET, OTHER):
        job_db.create_workspace(workspace_id, workspace_id=workspace_id)
        _make_skill_repo(base / workspace_id / SKILL, f"# {workspace_id}\n")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return base


def _user(job_db, username: str, *, role: str = "member") -> str:
    return str(job_db.create_user(username, password_hash=None, role=role)["id"])


def _scoped(client, job_db, user_id: str):
    token = scoped_tokens.mint_scoped_token(job_db, user_id, workspace_id=HOME)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def _target_url(workspace_id: str, skill_key: str) -> str:
    return f"/api/studio-agent/tools/target-workspaces/{workspace_id}/skills/{skill_key}"


def _home_url(workspace_id: str, skill_key: str) -> str:
    return f"/api/studio-agent/tools/workspaces/{workspace_id}/skills/{skill_key}"


@pytest.mark.parametrize("role", ["viewer", "editor", "admin"])
def test_target_skill_read_uses_current_role_without_changing_home(
    client_factory, job_db, skill_workspaces, role
) -> None:
    with client_factory(fresh=True) as client:
        user_id = _user(
            job_db, f"target-skill-{role}", role="admin" if role == "admin" else "member"
        )
        if role != "admin":
            job_db.upsert_workspace_member(HOME, user_id, "viewer")
            job_db.upsert_workspace_member(TARGET, user_id, role)
        scoped = _scoped(client, job_db, user_id)

        response = scoped.get(_target_url(TARGET, f"{TARGET}/{SKILL}"))

        assert response.status_code == 200, response.text
        assert response.json()["key"] == f"{TARGET}/{SKILL}"
        assert response.json()["ref"] == "latest"
        assert response.json()["files"][0]["content"] == f"# {TARGET}\n"
        assert scoped.get(_home_url(HOME, f"{HOME}/{SKILL}")).status_code == 200
        legacy_foreign = scoped.get(_home_url(TARGET, f"{TARGET}/{SKILL}"))
        assert legacy_foreign.status_code == 403
        assert legacy_foreign.json() == {"detail": "Scoped token bound to another workspace"}
        discovery = scoped.get("/api/studio-agent/tools/accessible-workspaces").json()
        assert discovery["home_workspace_id"] == HOME


def test_target_skill_read_is_display_only_for_editors(
    client_factory, job_db, skill_workspaces
) -> None:
    with client_factory(fresh=True) as client:
        user_id = _user(job_db, "target-skill-editor-readonly")
        job_db.upsert_workspace_member(HOME, user_id, "editor")
        job_db.upsert_workspace_member(TARGET, user_id, "editor")
        scoped = _scoped(client, job_db, user_id)
        repo = skill_workspaces / TARGET / SKILL
        before = _git(repo, "rev-parse", "HEAD")

        response = scoped.get(
            _target_url(TARGET, f"{TARGET}/{SKILL}"),
            params={"ref": "v1.0.0", "for_edit": "true", "output_path": "target.json"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["ref"] == "v1.0.0"
        assert response.json()["commit"] == before
        assert _git(repo, "rev-parse", "HEAD") == before
        assert _git(repo, "status", "--porcelain") == ""
        denied_write = scoped.post(
            _target_url(TARGET, f"{TARGET}/{SKILL}") + "/versions",
            json={"files": [], "new_tag": "v2.0.0", "message": "not registered"},
        )
        assert denied_write.status_code == 404
        assert _git(repo, "rev-parse", "HEAD") == before


def test_target_skill_cannot_cross_skill_workspace_ownership(
    client_factory, job_db, skill_workspaces
) -> None:
    with client_factory(fresh=True) as client:
        user_id = _user(job_db, "target-skill-isolation")
        job_db.upsert_workspace_member(HOME, user_id, "viewer")
        job_db.upsert_workspace_member(TARGET, user_id, "viewer")
        scoped = _scoped(client, job_db, user_id)

        assert scoped.get(_target_url(TARGET, f"{TARGET}/{SKILL}")).status_code == 200
        foreign = scoped.get(_target_url(TARGET, f"{HOME}/{SKILL}"))
        other = scoped.get(_target_url(TARGET, f"{OTHER}/{SKILL}"))
        assert foreign.status_code == other.status_code == 404
        assert foreign.json() == other.json() == {"detail": "Skill not found"}


def test_non_member_and_unknown_target_skill_have_identical_404(
    client_factory, job_db, skill_workspaces
) -> None:
    with client_factory(fresh=True) as client:
        user_id = _user(job_db, "target-skill-outsider")
        job_db.upsert_workspace_member(HOME, user_id, "viewer")
        scoped = _scoped(client, job_db, user_id)

        foreign = scoped.get(_target_url(TARGET, f"{TARGET}/{SKILL}"))
        unknown = scoped.get(_target_url("read-missing", f"{TARGET}/{SKILL}"))

        assert foreign.status_code == unknown.status_code == 404
        assert foreign.json() == unknown.json() == {"detail": "Workspace not found"}


def test_target_skill_downgrade_revocation_and_admin_demotion_are_immediate(
    client_factory, job_db, skill_workspaces
) -> None:
    with client_factory(fresh=True) as client:
        user_id = _user(job_db, "target-skill-revoked")
        job_db.upsert_workspace_member(HOME, user_id, "viewer")
        job_db.upsert_workspace_member(TARGET, user_id, "editor")
        scoped = _scoped(client, job_db, user_id)
        url = _target_url(TARGET, f"{TARGET}/{SKILL}")
        assert scoped.get(url).status_code == 200

        job_db.upsert_workspace_member(TARGET, user_id, "viewer")
        assert scoped.get(url).status_code == 200
        job_db.delete_workspace_member(TARGET, user_id)
        assert scoped.get(url).status_code == 404

        admin_id = _user(job_db, "target-skill-demoted-admin", role="admin")
        admin = _scoped(client, job_db, admin_id)
        assert admin.get(url).status_code == 200
        job_db.update_user(admin_id, role="member")
        assert admin.get(url).status_code == 404
        job_db.upsert_workspace_member(TARGET, admin_id, "viewer")
        assert admin.get(url).status_code == 200


@pytest.mark.no_db
def test_target_content_sanitizer_masks_plaintext_and_legacy_schema_values() -> None:
    from server.app.services.studio_agent_target_content_reads import _sanitized_node_content

    config, schema = _sanitized_node_content(
        {
            "config_schema": {
                "type": "object",
                "properties": {
                    "token": {
                        "type": "string",
                        "secret": True,
                        "default": "legacy-plain-secret",
                        "enum": ["legacy-plain-secret"],
                    },
                    "credential": {
                        "type": "string",
                        "secret_ref": True,
                        "default": "node:legacy:node:credential",
                        "enum": ["node:legacy:node:credential"],
                    },
                    "public": {"type": "string", "default": "visible"},
                },
            },
            "config": {
                "token": "legacy-plain-secret",
                "credential": {"secret_ref": "node:legacy:node:credential"},
                "legacy_nested": [{"secret_ref": "conn:legacy:token", "extra": "hidden"}],
                "public": "visible",
            },
        }
    )

    assert config == {
        "token": {"secret_set": True},
        "credential": {"secret_set": True},
        "legacy_nested": [{"secret_set": True}],
        "public": "visible",
    }
    assert schema["properties"] == {
        "token": {"type": "string", "secret": True},
        "credential": {"type": "string", "secret_ref": True},
        "public": {"type": "string", "default": "visible"},
    }
    assert "legacy-plain-secret" not in repr((config, schema))
    assert "node:legacy" not in repr((config, schema))
    assert "conn:legacy" not in repr((config, schema))


def test_mcp_target_skill_calls_real_api_and_rechecks_revocation(
    client_factory, job_db, skill_workspaces, monkeypatch
) -> None:
    with client_factory(fresh=True) as client:
        user_id = _user(job_db, "target-skill-real-mcp")
        job_db.upsert_workspace_member(HOME, user_id, "viewer")
        job_db.upsert_workspace_member(TARGET, user_id, "viewer")
        token = scoped_tokens.mint_scoped_token(job_db, user_id, workspace_id=HOME)
        from server.app.mcp_server.config import McpServerConfig
        from server.app.mcp_server.server import create_mcp_server

        api_base = "http://target-skill.test"

        class LoopbackClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def request(self, method, url, json=None, headers=None):
                response = client.request(
                    method, url.removeprefix(api_base), json=json, headers=headers
                )
                return SimpleNamespace(status_code=response.status_code, text=response.text)

        monkeypatch.setattr("server.app.mcp_server.tool_client.httpx.AsyncClient", LoopbackClient)
        server = create_mcp_server(McpServerConfig(api_base=api_base, token=token))

        def call_text() -> str:
            blocks = asyncio.run(
                server.call_tool(
                    "get_target_skill",
                    {
                        "target_workspace_id": TARGET,
                        "skill_key": f"{TARGET}/{SKILL}",
                        "ref": "v1.0.0",
                    },
                )
            )
            return "".join(block.text for block in blocks if block.type == "text")

        payload = json.loads(call_text())
        assert payload["key"] == f"{TARGET}/{SKILL}"
        assert payload["ref"] == "v1.0.0"
        assert payload["files"][0]["content"] == f"# {TARGET}\n"

        job_db.delete_workspace_member(TARGET, user_id)
        assert call_text() == 'HTTP 404: {"detail":"Workspace not found"}'
