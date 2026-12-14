"""Authorized target-owned skill reads for cross-workspace portability (#1636)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import yaml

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
        malformed_foreign = scoped.get(_home_url(TARGET, quote(f"bad\x00key/{SKILL}", safe="")))
        assert malformed_foreign.status_code == 403
        assert malformed_foreign.json() == legacy_foreign.json()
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


def test_repo_root_symlink_alias_cannot_cross_workspace_on_any_read_route(
    client_factory, job_db, skill_workspaces
) -> None:
    for workspace_id in (HOME, TARGET):
        (skill_workspaces / workspace_id / "alias").symlink_to(
            skill_workspaces / OTHER / SKILL, target_is_directory=True
        )
    with client_factory(fresh=True) as client:
        user_id = _user(job_db, "target-skill-symlink-alias")
        job_db.upsert_workspace_member(HOME, user_id, "viewer")
        job_db.upsert_workspace_member(TARGET, user_id, "viewer")
        scoped = _scoped(client, job_db, user_id)
        requests = [
            (_target_url(TARGET, f"{TARGET}/alias"), {}),
            (_home_url(HOME, f"{HOME}/alias"), {}),
            (f"/api/agent-catalog/skills/{HOME}/alias", {"workspace_id": HOME}),
        ]
        responses = [
            scoped.get(url, params={**params, **({"ref": ref} if ref else {})})
            for url, params in requests
            for ref in (None, "v1.0.0")
        ]

        assert [response.status_code for response in responses] == [404] * 6
        assert all(OTHER not in response.text for response in responses)
        assert _git(skill_workspaces / OTHER / SKILL, "status", "--porcelain") == ""


@pytest.mark.parametrize("control", ["\x00", "\n", "\x1f", "\x7f"])
def test_control_character_skill_inputs_are_rejected_before_db_git_or_files(
    client_factory, job_db, skill_workspaces, monkeypatch, control
) -> None:
    with client_factory(fresh=True) as client:
        user_id = _user(job_db, "target-skill-control-input")
        job_db.upsert_workspace_member(HOME, user_id, "viewer")
        job_db.upsert_workspace_member(TARGET, user_id, "viewer")
        scoped = _scoped(client, job_db, user_id)
        no_raise = client.__class__(client.app, raise_server_exceptions=False)
        no_raise.headers.update(scoped.headers)

        app_db = client.app.state.job_db
        original_get_workspace = app_db.get_workspace
        workspace_lookups = []

        def record_workspace(workspace_id):
            workspace_lookups.append(str(workspace_id))
            return original_get_workspace(workspace_id)

        def no_repo_read(*args, **kwargs):
            raise AssertionError("malformed input reached repo filesystem/git")

        from server.app.services import skill_repo
        from server.app.services.skill_catalog import SkillCatalogService

        monkeypatch.setattr(app_db, "get_workspace", record_workspace)
        monkeypatch.setattr(SkillCatalogService, "_skill_dir", no_repo_read)
        monkeypatch.setattr(skill_repo, "run_git", no_repo_read)
        bad_key = quote(f"bad{control}key/{SKILL}", safe="")
        target_url = _target_url(TARGET, bad_key)
        legacy_url = _home_url(HOME, bad_key)
        responses = [
            no_raise.get(target_url),
            no_raise.get(legacy_url),
            no_raise.get(
                _target_url(TARGET, f"{TARGET}/{SKILL}"), params={"ref": f"bad{control}ref"}
            ),
            no_raise.get(_home_url(HOME, f"{HOME}/{SKILL}"), params={"ref": f"bad{control}ref"}),
        ]

        assert [response.status_code for response in responses] == [404, 404, 404, 404]
        details = [response.json()["detail"] for response in responses]
        if control == "\x00":
            assert details == [
                "Invalid skill key",
                "Invalid skill key",
                "Skill tag not found",
                "Skill tag not found",
            ]
        else:
            assert all(
                detail in {"Invalid skill key", "Skill tag not found", "Not Found"}
                for detail in details
            )
        assert all(
            not any(ord(char) < 0x20 or char == "\x7f" for char in value)
            for value in workspace_lookups
        )


def test_skill_control_validation_preserves_encoded_separator_and_unicode_tags(
    client_factory, job_db, skill_workspaces
) -> None:
    with client_factory(fresh=True) as client:
        user_id = _user(job_db, "target-skill-legal-input")
        job_db.upsert_workspace_member(HOME, user_id, "viewer")
        job_db.upsert_workspace_member(TARGET, user_id, "viewer")
        scoped = _scoped(client, job_db, user_id)
        for workspace_id in (HOME, TARGET):
            repo = skill_workspaces / workspace_id / SKILL
            _git(repo, "tag", "release/v1.0.0")
            _git(repo, "tag", "统一-v1")
            encoded_key = quote(f"{workspace_id}/{SKILL}", safe="")
            urls = [_target_url(workspace_id, encoded_key)]
            if workspace_id == HOME:
                urls.append(_home_url(HOME, encoded_key))
            for url in urls:
                latest = scoped.get(url)
                assert latest.status_code == 200, latest.text
                for ref in ("release/v1.0.0", "统一-v1"):
                    tagged = scoped.get(url, params={"ref": ref})
                    assert tagged.status_code == 200, (url, ref, tagged.text)
                    assert tagged.json()["ref"] == ref
            extra_segment = scoped.get(
                _target_url(workspace_id, quote(f"{workspace_id}/{SKILL}/extra", safe=""))
            )
            assert extra_segment.status_code == 404

        _make_skill_repo(skill_workspaces / "shared-group" / "public", "# shared\n")
        for url in (
            _target_url(TARGET, "shared-group/public"),
            _home_url(HOME, "shared-group/public"),
        ):
            shared = scoped.get(url)
            assert shared.status_code == 200, shared.text
            assert shared.json()["files"][0]["content"] == "# shared\n"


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
        bad_key = quote(f"bad\x00key/{SKILL}", safe="")
        malformed_foreign = scoped.get(_target_url(TARGET, bad_key))
        malformed_unknown = scoped.get(_target_url("read-missing", bad_key))
        assert malformed_foreign.status_code == malformed_unknown.status_code == 404
        assert malformed_foreign.json() == malformed_unknown.json() == foreign.json()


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


def test_historical_secret_values_are_masked_before_the_target_loader(
    client_factory, job_db
) -> None:
    from server.app.services.workflow_revisions import WorkflowRevisionService
    from server.app.workflows.definition import workflow_definition_from_dict

    with client_factory(fresh=True) as client:
        job_db.create_workspace(HOME, workspace_id=HOME)
        job_db.create_workspace(TARGET, workspace_id=TARGET)
        definition_yaml = f"""
key: {TARGET}
label: Target
nodes:
  review:
    type: code
    capability: review
    config_schema:
      type: object
      properties:
        api_key:
          type: string
          secret: true
        credential:
          type: string
          secret_ref: true
        public:
          type: string
          default: visible
    config:
      api_key: {{secret_ref: "node:{TARGET}:review:api_key"}}
      credential: vault:cms-api-key
      legacy_nested: [{{secret_ref: "conn:legacy:token", extra: hidden}}]
      public: visible
    outputs: [review.json]
"""
        WorkflowRevisionService(job_db).ensure_active_revision(
            TARGET, workflow_definition_from_dict(yaml.safe_load(definition_yaml))
        )
        revision = job_db.get_active_workflow_revision(TARGET, TARGET)
        document = json.loads(str(revision["definition_json"]))
        raw_node = document["nodes"]["review"]
        properties = raw_node["config_schema"]["properties"]
        properties["api_key"]["default"] = "legacy-plain-secret"
        properties["api_key"]["enum"] = ["legacy-plain-secret"]
        properties["credential"]["default"] = "node:legacy:review:credential"
        properties["credential"]["enum"] = ["node:legacy:review:credential"]
        raw_node["config"]["api_key"] = "legacy-plain-secret"
        with job_db.write() as conn:
            conn.execute(
                "update workflow_revisions set definition_json=%s where id=%s",
                (json.dumps(document), revision["id"]),
            )
        user_id = _user(job_db, "target-historical-secret")
        job_db.upsert_workspace_member(HOME, user_id, "viewer")
        job_db.upsert_workspace_member(TARGET, user_id, "viewer")
        scoped = _scoped(client, job_db, user_id)
        no_raise = client.__class__(client.app, raise_server_exceptions=False)
        no_raise.headers.update(scoped.headers)

        response = no_raise.get(
            f"/api/studio-agent/tools/target-workspaces/{TARGET}/workflow/active"
        )

        assert response.status_code == 200, response.text
        assert "legacy-plain-secret" not in response.text
        assert "node:legacy" not in response.text
        assert "conn:legacy" not in response.text
        assert "vault:cms-api-key" not in response.text
        body = response.json()
        node = next(node for node in body["workflow"]["nodes"] if node["key"] == "review")
        assert node["config"] == {
            "api_key": {"secret_set": True},
            "credential": {"secret_set": True},
            "legacy_nested": [{"secret_set": True}],
            "public": "visible",
        }
        assert node["config_schema"]["properties"] == {
            "api_key": {"type": "string", "secret": True},
            "credential": {"type": "string", "secret_ref": True},
            "public": {"type": "string", "default": "visible"},
        }
        yaml_node = yaml.safe_load(body["definition_yaml"])["nodes"]["review"]
        assert yaml_node["config"] == node["config"]
        assert yaml_node["config_schema"] == node["config_schema"]
        stored = job_db.get_active_workflow_revision(TARGET, TARGET)
        assert "legacy-plain-secret" in str(stored["definition_json"])
        assert "vault:cms-api-key" in str(stored["definition_json"])


def test_target_draft_base_read_masks_secrets_without_mutating_stored_yaml(
    client_factory, job_db
) -> None:
    with client_factory(fresh=True) as client:
        for workspace_id in (HOME, TARGET):
            job_db.create_workspace(workspace_id, workspace_id=workspace_id)
        raw = f"""
key: {TARGET}
label: Target
nodes:
  review:
    type: code
    config_schema:
      type: object
      properties:
        credential:
          type: string
          secret_ref: true
          default: node:legacy-secret
          enum: [node:legacy-secret]
    config:
      credential: vault:cms-api-key
      nested: [{{secret_ref: conn:legacy-token, other: hidden}}]
"""
        job_db.upsert_workspace_workflow_draft(TARGET, raw)
        user_id = _user(job_db, "target-draft-secret")
        job_db.upsert_workspace_member(HOME, user_id, "viewer")
        job_db.upsert_workspace_member(TARGET, user_id, "viewer")
        scoped = _scoped(client, job_db, user_id)

        response = scoped.get(f"/api/studio-agent/tools/target-workspaces/{TARGET}/workflow/draft")

        assert response.status_code == 200, response.text
        assert response.json()["generation"] == 1
        assert "vault:cms-api-key" not in response.text
        assert "node:legacy-secret" not in response.text
        assert "conn:legacy-token" not in response.text
        node = yaml.safe_load(response.json()["definition_yaml"])["nodes"]["review"]
        assert node["config"] == {
            "credential": {"secret_set": True},
            "nested": [{"secret_set": True}],
        }
        assert node["config_schema"]["properties"]["credential"] == {
            "type": "string",
            "secret_ref": True,
        }
        assert job_db.get_workspace_workflow_draft_state(TARGET)["definition_yaml"] == raw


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

        def call_text(ref: str = "v1.0.0", skill_key: str = f"{TARGET}/{SKILL}") -> str:
            blocks = asyncio.run(
                server.call_tool(
                    "get_target_skill",
                    {
                        "target_workspace_id": TARGET,
                        "skill_key": skill_key,
                        "ref": ref,
                    },
                )
            )
            return "".join(block.text for block in blocks if block.type == "text")

        (skill_workspaces / TARGET / "alias").symlink_to(
            skill_workspaces / OTHER / SKILL, target_is_directory=True
        )
        alias_result = call_text(skill_key=f"{TARGET}/alias")
        assert alias_result.startswith("HTTP 404:")
        assert OTHER not in alias_result

        payload = json.loads(call_text())
        assert payload["key"] == f"{TARGET}/{SKILL}"
        assert payload["ref"] == "v1.0.0"
        assert payload["files"][0]["content"] == f"# {TARGET}\n"
        assert call_text("bad\x00ref") == 'HTTP 404: {"detail":"Skill tag not found"}'

        job_db.delete_workspace_member(TARGET, user_id)
        assert call_text() == 'HTTP 404: {"detail":"Workspace not found"}'
