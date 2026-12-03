"""Member-safe scoped home-tool authorization."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from server.app.auth.dependencies import require_studio_agent_workspace

pytestmark = pytest.mark.no_db


def _request(db: Mock, method: str, path: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "path_params": {"workspace_id": "home"},
            "query_string": b"",
            "headers": [],
            "app": SimpleNamespace(state=SimpleNamespace(job_db=db)),
        }
    )


def _user(role: str = "member") -> dict:
    return {
        "id": "member-1",
        "role": role,
        "actor_scope": "studio_agent",
        "scoped_workspace_id": "home",
    }


def test_admin_scoped_tools_keep_existing_behavior() -> None:
    db = Mock()
    request = _request(db, "PUT", "/api/studio-agent/tools/workspaces/home/workflow/draft")
    assert require_studio_agent_workspace("home", request, _user("admin"))["role"] == "admin"
    db.get_workspace_role.assert_not_called()


@pytest.mark.parametrize(
    ("method", "path", "member_role", "expected"),
    [
        ("GET", "/api/studio-agent/tools/workspaces/home/workflow/draft", "viewer", 200),
        ("POST", "/api/studio-agent/tools/workspaces/home/workflow/validate", "editor", 200),
        ("POST", "/api/studio-agent/tools/workspaces/home/workflow/compare", "editor", 200),
        ("POST", "/api/studio-agent/tools/workspaces/home/node-prompt", "editor", 200),
        (
            "POST",
            "/api/studio-agent/tools/workspaces/home/skills/group/skill/validate",
            "editor",
            200,
        ),
        ("POST", "/api/studio-agent/tools/workspaces/home/workflow/validate", "viewer", 403),
        ("PUT", "/api/studio-agent/tools/workspaces/home/workflow/draft", "editor", 403),
        ("PUT", "/api/studio-agent/tools/workspaces/home/nodes/start/code/draft", "editor", 403),
        ("POST", "/api/studio-agent/tools/workspaces/home/workflow/publish-request", "editor", 403),
        ("POST", "/api/studio-agent/tools/workspaces/home/skills-shared/propagate", "editor", 403),
    ],
)
def test_member_tool_matrix(method: str, path: str, member_role: str, expected: int) -> None:
    db = Mock()
    db.get_workspace_role.return_value = member_role
    request = _request(db, method, path)
    if expected == 200:
        assert require_studio_agent_workspace("home", request, _user())["id"] == "member-1"
    else:
        with pytest.raises(HTTPException) as refused:
            require_studio_agent_workspace("home", request, _user())
        assert refused.value.status_code == expected


def test_revoked_member_cannot_read_with_still_valid_run_token() -> None:
    db = Mock()
    db.get_workspace_role.return_value = None
    request = _request(db, "GET", "/api/studio-agent/tools/workspaces/home/workflow/active")
    with pytest.raises(HTTPException) as refused:
        require_studio_agent_workspace("home", request, _user())
    assert refused.value.status_code == 404
