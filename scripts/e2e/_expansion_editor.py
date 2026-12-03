"""Idempotent editor provisioning for the acceptance environment."""

from __future__ import annotations

from scripts.e2e._expansion_seed import SOURCE_ID, TARGET_ID, AcceptanceApi


def ensure_acceptance_editor(
    base_url: str,
    *,
    admin_username: str,
    admin_password: str,
    editor_username: str,
    editor_password: str,
) -> None:
    api = AcceptanceApi(base_url)
    api.post(
        "/api/auth/login",
        {"username": admin_username, "password": admin_password},
    )
    editor = api.post(
        "/api/users",
        {
            "username": editor_username,
            "password": editor_password,
            "display_name": "Acceptance Editor",
            "role": "member",
        },
    )
    for workspace_id, role in ((SOURCE_ID, "viewer"), (TARGET_ID, "editor")):
        api.put(
            f"/api/workspaces/{workspace_id}/members",
            {"user_id": editor["id"], "role": role},
        )
