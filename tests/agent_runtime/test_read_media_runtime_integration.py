"""PostgreSQL-backed runtime save and command projection for read_media (#1603)."""

from __future__ import annotations

from pathlib import Path

import yaml

from server.app.services.workflow_revision_format import definition_to_yaml
from server.app.workflows.velites_command import build_velites_command
from tests.helpers import load_builtin_definition, publish_builtin_revision

_WORKSPACE = "education_video_problems_generation"


def _definition(tools: list[str] | None = None) -> str:
    raw = yaml.safe_load(definition_to_yaml(load_builtin_definition(_WORKSPACE)))
    if tools is not None:
        raw["nodes"]["write_script"]["tools"] = tools
    return yaml.safe_dump(raw, allow_unicode=True)


def test_read_media_runtime_save_and_command_projection(client, job_db, tmp_path: Path) -> None:
    workspace = job_db.create_workspace("read_media runtime", workspace_id=_WORKSPACE)
    workspace_id = str(workspace["id"])
    publish_builtin_revision(job_db, workspace_id)
    before = client.get(f"/api/workspaces/{workspace_id}/workflow-revisions/active").json()

    response = client.patch(
        f"/api/workspaces/{workspace_id}/workflow-runtime",
        json={"definition_yaml": _definition(["read_media"])},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["revision"]["id"] == before["revision"]["id"]
    assert payload["runtime_version"]["changed_keys"] == ["nodes.write_script.tools"]

    active = client.get(f"/api/workspaces/{workspace_id}/workflow-revisions/active").json()
    definition = yaml.safe_load(active["definition_yaml"])
    assert definition["nodes"]["write_script"]["tools"] == ["read_media"]
    manifest = {
        "tools": definition["nodes"]["write_script"]["tools"],
        "execution": {"binary": "velites", "provider": "vision-stub", "model": "vision-model"},
        "expected_outputs": [],
    }
    command = build_velites_command(
        manifest,
        skill_dir=tmp_path / "skill",
        session_dir=tmp_path / "session",
        session_name="issue1603",
        prompt_file=tmp_path / "prompt.md",
        prompt_instruction="inspect",
    )
    assert command[command.index("--tools") + 1] == "read_media"
