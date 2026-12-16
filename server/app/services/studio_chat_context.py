"""Studio chat session context for the ``get_studio_context`` MCP tool (v45).

The bundled MCP server exposes one context tool per chat session; this module
resolves the session, enforces the run token's workspace binding, and assembles
the payload: the bound workspace id, the human's live Studio node selection and
the canvas' unpublished draft YAML (both session-row columns pushed by the
frontend), plus the active workflow revision's structural summary.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from server.app.auth.studio_agent_workspace_access import may_read_studio_chat_session
from server.app.services.job_errors import NotFoundError
from server.app.workflows.definition import workflow_definition_from_dict

if TYPE_CHECKING:
    from server.app.jobs import JobQueries


def build_session_context(
    job_db: JobQueries, session_id: str, user: dict[str, Any]
) -> dict[str, Any]:
    """Assemble the context payload for one chat session.

    Bound and unbound tokens first require the user's current
    admin/membership role, then either admin or ownership of the session.
    Mismatches are 404 (not 403) so other senders' session ids cannot be probed.
    """
    session = job_db.get_studio_chat_session(session_id)
    if session is None or not _may_read_session(job_db, session, user):
        raise NotFoundError("Chat session not found")
    home_workspace_id = str(session["home_workspace_id"])
    canvas_is_home = home_workspace_id == str(session["workspace_id"])
    return {
        "workspace_id": home_workspace_id,
        # Canvas mirrors belong to the route workspace; never relabel them as
        # the new Home after a switch. They remain persisted for switch-back.
        "selected_node_key": session.get("selected_node_key") if canvas_is_home else None,
        "draft_yaml": session.get("draft_yaml") if canvas_is_home else None,
        # #1226 八轮复审 P1：会话行推送的 draft_yaml 与代次分属两条写入/读取
        # 通道（推送写会话行、代次另读代次表）——另读的当前代次配给推送时刻
        # 的旧 YAML 会让 agent 拿错配 base 静默覆盖未见草稿。上下文不再携带
        # 代次：save_workflow_draft 的 CAS base 一律从 get_workflow_draft 的
        # 原子状态读（内容 + 代次同一快照，六轮 P1）取。
        "workflow": _active_workflow_summary(job_db, home_workspace_id),
    }


def _may_read_session(job_db: JobQueries, session: dict[str, Any], user: dict[str, Any]) -> bool:
    return may_read_studio_chat_session(job_db, session, user)


def _active_workflow_summary(job_db: JobQueries, workspace_id: str) -> dict[str, Any] | None:
    workspace = job_db.get_workspace(workspace_id)
    if workspace is None:
        return None
    workflow_key = str(workspace["id"])
    revision = job_db.get_active_workflow_revision(workspace_id, workflow_key)
    if revision is None:
        return None
    definition = workflow_definition_from_dict(json.loads(str(revision["definition_json"])))
    return {
        "workflow_key": workflow_key,
        "version": int(revision["version"]),
        # The chat agent only needs executable nodes; the synthetic start
        # node carries no capability and would just be noise.
        "nodes": [
            {"key": key, "capability": node.capability}
            for key, node in definition.executable_nodes.items()
        ],
        "edges": [{"source": edge.source, "target": edge.target} for edge in definition.edges],
    }
