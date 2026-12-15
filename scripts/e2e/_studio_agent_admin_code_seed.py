"""Pending code-draft request for the admin loader-refresh browser scenario."""

from scripts.e2e._expansion_seed import AcceptanceApi


def prepare_admin_code_request(
    admin: AcceptanceApi, scoped: AcceptanceApi, workspace_id: str
) -> dict:
    admin.put(
        f"/api/workspaces/{workspace_id}/nodes/transform/code",
        {
            "code": "def old_transform():\n    return 'old'\n\n\ndef run(ctx):\n    return old_transform()\n"
        },
    )
    code = admin.get(f"/api/workspaces/{workspace_id}/nodes/transform/code")
    return scoped.post(
        f"/api/studio-agent/tools/target-workspaces/{workspace_id}/action-requests",
        {
            "action": {
                "kind": "node_code_draft_save",
                "node_key": "transform",
                "code": "def agent_transform():\n    return 'agent'\n\n\ndef run(ctx):\n    return agent_transform()\n",
                "expected_draft_hash": code["draft_code_hash"],
                "change_note": "验证确认后的代码与发布 hash",
            },
            "idempotency_key": "acceptance-admin-code-refresh-v1",
        },
    )["request"]
