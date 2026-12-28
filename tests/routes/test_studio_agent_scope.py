"""Scope enforcement contract for studio-agent scoped tokens (STUDIO-AGENT-001).

A scoped token minted for a studio chat run authenticates as the initiating
user through the Bearer channel, but every effecting endpoint — workflow
publish; node code publish/rollback/archive; job lifecycle and execution
triggers (delete, rerun, run-to, continue, batch intake, workflow upgrade,
replay, batch-op archive); workspace, secret, package, member and settings
writes; worker pause/resume — mounts
reject_studio_agent_scope and must refuse it with 403, and require_admin
refuses scoped identities outright. Studio chat effecting endpoints (session
create/close, message send/cancel, permission answers) are likewise guarded:
a scoped token must not mint fresh run tokens nor self-approve permission
prompts. Admin-scoped draft/validate endpoints stay reachable; non-admin
members get only the explicit stateless POST exemptions.

_ENDPOINT_INVENTORY below is the single source of truth, enforced two ways:
the HTTP-level tests assert 403 for every enumerated endpoint, and
test_every_write_endpoint_guarded_or_explicitly_exempt walks the app's route
table so a new non-GET endpoint turns red until it is either added here with
its guard or explicitly exempted with a reason.
"""

from __future__ import annotations

import re
from datetime import timedelta

from server.app.auth import scoped_tokens

_DRAFT_YAML = """
key: scope_guard_flow
label: Scope Guard Flow
nodes:
  clean_items:
    capability: clean_items
"""

_NODE_CODE = "/api/workspaces/{workspace_id}/nodes/{node_key}/code"
_CHAT = "/api/workspaces/{workspace_id}/studio-chat"

# Effecting write routes (path templates as they appear in the app's route
# table). Every entry must mount reject_studio_agent_scope — the mechanical
# inventory test at the bottom asserts exactly that, in both directions.
_EFFECTING_WRITE_ROUTES: list[tuple[str, str, dict | None]] = [
    (
        "POST",
        "/api/workspaces/{workspace_id}/workflow-drafts/publish",
        {"definition_yaml": _DRAFT_YAML},
    ),
    # Agent-initiated publish handshake (#416): confirm IS a user publish (the
    # same gates), cancel resolves the agent's request — both are user-only
    # decisions, never the agent's own scoped token.
    (
        "POST",
        "/api/workspaces/{workspace_id}/workflow-drafts/publish-request/{request_id}/confirm",
        None,
    ),
    (
        "POST",
        "/api/workspaces/{workspace_id}/workflow-drafts/publish-request/{request_id}/cancel",
        None,
    ),
    ("POST", "/api/studio-agent/action-requests/{request_id}/confirm", None),
    ("POST", "/api/studio-agent/action-requests/{request_id}/cancel", None),
    # Studio workflow draft store (schema v61): overwrites the human editor's
    # autosaved draft; the scoped tool surface has no draft-store tool.
    (
        "PUT",
        "/api/workspaces/{workspace_id}/workflow-draft",
        {"definition_yaml": _DRAFT_YAML},
    ),
    ("POST", f"{_NODE_CODE}/publish", None),
    ("POST", f"{_NODE_CODE}/rollback", {"version": 1}),
    ("DELETE", _NODE_CODE, None),
    # Preview panel publish/archive (schema v71, #328): the studio agent only
    # drafts via the tool surface; taking effect stays human-only.
    ("POST", "/api/workspaces/{workspace_id}/preview-panel/publish", None),
    ("POST", "/api/workspaces/{workspace_id}/preview-panel/archive", None),
    # Job lifecycle and execution triggers (P0-1/P1-1).
    ("DELETE", "/api/jobs/{job_id}", None),
    ("DELETE", "/api/workspaces/{workspace_id}/jobs/batch", None),
    ("POST", "/api/jobs/{job_id}/nodes/{node_key}/rerun", None),
    ("POST", "/api/jobs/{job_id}/run-to", None),
    ("POST", "/api/jobs/{job_id}/continue", None),
    ("POST", "/api/workspaces/{workspace_id}/jobs/batch-rerun", None),
    ("POST", "/api/workspaces/{workspace_id}/jobs/batch-add-label", None),
    ("POST", "/api/workspaces/{workspace_id}/job-labels", {"name": "scoped-label"}),
    (
        "PATCH",
        "/api/workspaces/{workspace_id}/job-labels/{label_id}",
        {"color": "blue"},
    ),
    ("DELETE", "/api/workspaces/{workspace_id}/job-labels/{label_id}", None),
    ("DELETE", "/api/workspaces/{workspace_id}/jobs/{job_id}/labels/{label_id}", None),
    # R8 P2-2 on #745: preview now mounts reject_studio_agent_scope like the
    # other job POSTs (the job guard's scoped effecting short-circuit relies
    # on this), so it belongs to the guarded effecting set.
    ("POST", "/api/workspaces/{workspace_id}/jobs/batch-rerun/preview", {"node_key": "n1"}),
    ("POST", "/api/workspaces/{workspace_id}/jobs/batch-run-to", None),
    ("POST", "/api/workspaces/{workspace_id}/jobs/batch-pause", None),
    ("POST", "/api/workspaces/{workspace_id}/jobs/batch-resume", None),
    ("POST", "/api/workspaces/{workspace_id}/jobs/batch-approve", None),
    ("POST", "/api/workspaces/{workspace_id}/jobs/batch-reject", None),
    ("POST", "/api/workspaces/{workspace_id}/jobs/rerun-by-failure", None),
    ("POST", "/api/workspaces/{workspace_id}/job-batches", None),
    # M61 task-center manual archive: idempotent user write on the batch-op
    # card, guarded like every other effecting workspace write.
    ("POST", "/api/workspaces/{workspace_id}/job-batch-operations/{op_id}/archive", None),
    ("POST", "/api/workspaces/{workspace_id}/job-batch-operations/{op_id}/pause", None),
    ("POST", "/api/workspaces/{workspace_id}/job-batch-operations/{op_id}/resume", None),
    ("POST", "/api/workspaces/{workspace_id}/job-batch-operations/{op_id}/cancel", None),
    # #1358 retry-failed requeue: effecting write (enqueues a new operation),
    # router-level reject_studio_agent_scope like archive.
    ("POST", "/api/workspaces/{workspace_id}/job-batch-operations/{op_id}/retry-failed", None),
    # Run creation from items (materials-and-runs design §4) moved to
    # require_workspace_api_intake (#626) — it still refuses studio-agent
    # scopes (same 403), but admits the workspace API intake token; pinned
    # in the exempt map below and by tests/routes/test_workspace_api_token_boundaries.py.
    ("POST", "/api/jobs/{job_id}/upgrade-workflow", None),
    ("POST", "/api/workspaces/{workspace_id}/jobs/batch-upgrade-workflow", None),
    # Materials upload lifecycle (materials-and-runs design §6.4).
    ("POST", "/api/workspaces/{workspace_id}/materials/presign", None),
    ("POST", "/api/workspaces/{workspace_id}/materials/{material_id}/complete", None),
    ("DELETE", "/api/workspaces/{workspace_id}/materials/{material_id}", None),
    # Bundle intake (materials-and-runs design §5, #156).
    ("POST", "/api/workspaces/{workspace_id}/material-bundles", None),
    ("DELETE", "/api/workspaces/{workspace_id}/material-bundles/{bundle_id}", None),
    # Shared resource creation, authorization and explicit version selection (#1553).
    ("POST", "/api/workspaces/{workspace_id}/shared-resources", None),
    ("POST", "/api/workspaces/{workspace_id}/shared-resources/{resource_id}/versions", None),
    ("POST", "/api/workspaces/{workspace_id}/shared-resources/{resource_id}/shares", None),
    ("PUT", "/api/workspaces/{workspace_id}/shared-resources/{resource_id}/selection", None),
    (
        "DELETE",
        "/api/workspaces/{workspace_id}/shared-resources/{resource_id}/versions/{version}",
        None,
    ),
    (
        "DELETE",
        "/api/workspaces/{workspace_id}/shared-resources/{resource_id}/shares/{target_workspace_id}",
        None,
    ),
    # Workspace, secret, package, member and settings writes.
    ("POST", "/api/workspaces", None),
    ("PATCH", "/api/workspaces/{workspace_id}", None),
    ("DELETE", "/api/workspaces/{workspace_id}", None),
    ("PUT", "/api/workspaces/{workspace_id}/secrets/{name}", None),
    ("DELETE", "/api/workspaces/{workspace_id}/secrets/{name}", None),
    ("DELETE", "/api/workspaces/{workspace_id}/packages/{package_id:int}", None),
    ("PATCH", "/api/workspaces/{workspace_id}/packages/{package_id:int}", None),
    ("POST", "/api/workspaces/{workspace_id}/packages/{package_id:int}/retry", None),
    ("POST", "/api/workspaces/{workspace_id}/packages/{package_id:int}/shares", None),
    (
        "POST",
        "/api/workspaces/{workspace_id}/packages/{package_id:int}/share-targets/{target_workspace_id}/revoke-operations",
        None,
    ),
    (
        "POST",
        "/api/workspaces/{workspace_id}/packages/{package_id:int}/share-targets/{target_workspace_id}/delete-operations",
        None,
    ),
    (
        "POST",
        "/api/workspaces/{workspace_id}/packages/{package_id:int}/share-target-operations/{operation_id}/confirm",
        None,
    ),
    ("POST", "/api/workspaces/{workspace_id}/jobs/package", None),
    (
        "PUT",
        "/api/workspaces/{workspace_id}/release-manifest",
        {"artifact_names": [], "expected_revision": 0},
    ),
    ("POST", "/api/workspaces/{workspace_id}/jobs/clear-packed", None),
    ("DELETE", "/api/workspaces/{workspace_id}/members/{user_id}", None),
    ("PATCH", "/api/workspaces/{workspace_id}/settings/{section}", None),
    ("PUT", "/api/workspaces/{workspace_id}/configuration", None),
    # Approval-gate decisions (EXEC-APPROVAL-001): human-only by definition —
    # an in-app agent must never approve, rework or reject on a person's behalf.
    (
        "POST",
        "/api/workspaces/{workspace_id}/jobs/{job_id}/nodes/{node_key}/approval",
        {"verdict": "approved"},
    ),
    # Quality review writes and replays.
    ("POST", "/api/workspaces/{workspace_id}/quality/sample-batches", None),
    ("POST", "/api/workspaces/{workspace_id}/quality/sample-items/{item_id}/labels", None),
    ("POST", "/api/workspaces/{workspace_id}/quality/sample-items/{item_id}/replays", None),
    # Worker scheduling control.
    ("POST", "/api/worker/pause", None),
    ("POST", "/api/worker/resume", None),
    # Studio agent token lifecycle: minting/revoking automation tokens is an
    # effecting write (a scoped token must not mint itself a sibling token).
    ("POST", "/api/studio-agent-tokens", None),
    ("DELETE", "/api/studio-agent-tokens/{token_id}", None),
    # Workspace API intake token lifecycle (#626): same privilege-extension
    # rule — a scoped or api-token identity must not mint sibling credentials
    # (the issue route mounts reject_studio_agent_scope; revoke is
    # require_admin, which refuses scoped identities outright).
    ("POST", "/api/workspaces/{workspace_id}/api-tokens", None),
    # Studio chat effecting endpoints: session lifecycle (create mints a
    # fresh scoped token; resume respawns the runtime and mints another),
    # message send/cancel, and permission answers
    # (self-approval would void the human-confirmation boundary).
    ("POST", f"{_CHAT}/sessions", {"agent_id": "agent-x"}),
    ("DELETE", f"{_CHAT}/sessions/{{session_id}}", None),
    ("PATCH", f"{_CHAT}/sessions/{{session_id}}", {"title": "agent-renamed"}),
    ("POST", f"{_CHAT}/sessions/{{session_id}}/delete", None),
    ("POST", f"{_CHAT}/sessions/{{session_id}}/archive", None),
    ("POST", f"{_CHAT}/sessions/{{session_id}}/unarchive", None),
    ("POST", f"{_CHAT}/sessions/{{session_id}}/resume", None),
    (
        "POST",
        f"{_CHAT}/sessions/{{session_id}}/home",
        {
            "target_workspace_id": "other-workspace",
            "expected_generation": 1,
            "intent_id": "scope-home-switch",
        },
    ),
    ("POST", f"{_CHAT}/sessions/{{session_id}}/messages", {"text": "hi"}),
    ("POST", f"{_CHAT}/sessions/{{session_id}}/cancel", None),
    ("POST", f"{_CHAT}/sessions/{{session_id}}/permissions/allow-all", {"enabled": True}),
    ("POST", f"{_CHAT}/sessions/{{session_id}}/permissions/{{request_id}}", {"deny": True}),
    # Agent session config switching (#368): a scoped token must not steer its
    # own session's mode/model/thinking level.
    ("POST", f"{_CHAT}/sessions/{{session_id}}/mode", {"mode_id": "default"}),
    (
        "POST",
        f"{_CHAT}/sessions/{{session_id}}/config-options",
        {"config_id": "model", "value": "k3"},
    ),
    # Context push (Studio node selection): the agent reads it back via
    # get_studio_context, so a scoped token must not rewrite its own context.
    ("PUT", f"{_CHAT}/sessions/{{session_id}}/context", {"selected_node_key": "n"}),
    # Workflow runtime channel (M47): save and rollback mount
    # reject_studio_agent_scope like the draft PUT — runtime config mutates
    # the active revision in place, so it stays human-only.
    (
        "PATCH",
        "/api/workspaces/{workspace_id}/workflow-runtime",
        {"definition_yaml": _DRAFT_YAML},
    ),
    (
        "POST",
        "/api/workspaces/{workspace_id}/workflow-runtime/rollback",
        {"version": 1},
    ),
    # Shared-material propagation (#673): commits + tags local skill repos —
    # an effecting write for full sessions (the UI); scoped tokens use their
    # own scoped tool endpoint (exempt below), never this one.
    ("POST", "/api/workspaces/{workspace_id}/skills-shared/propagate", None),
]

# Unguarded non-GET routes, each with the reason a scoped token may reach it.
# A new write endpoint that is neither in _EFFECTING_WRITE_ROUTES nor here
# fails the inventory test — classify it explicitly.
_EXEMPT_WRITE_ROUTES: dict[tuple[str, str], str] = {
    # Public auth lifecycle (AGENTS.md: only health/login/bootstrap are public).
    ("POST", "/api/auth/login"): "public login",
    ("POST", "/api/auth/bootstrap"): "public bootstrap",
    ("POST", "/api/auth/logout"): "session teardown, no platform effect",
    # require_admin refuses scoped identities outright (actor_scope check).
    ("POST", "/api/users"): "require_admin",
    ("PATCH", "/api/users/{user_id}"): "require_admin",
    ("PUT", "/api/workspaces/{workspace_id}/members"): "require_admin",
    ("PUT", "/api/admin/token-usage-pricing"): "require_admin",
    ("PUT", "/api/admin/instance-settings"): "require_admin",
    ("POST", "/api/admin/connections"): "require_admin",
    ("PUT", "/api/admin/connections/{key}"): "require_admin",
    ("DELETE", "/api/admin/connections/{key}"): "require_admin",
    ("POST", "/api/admin/connections/{key}/test"): "require_admin",
    ("PUT", "/api/admin/studio-agents"): "require_admin",
    ("POST", "/api/admin/studio-agents/redetect"): "require_admin",
    # Infra connections admin endpoints (#335): admin-only like the other
    # /api/admin/* write routes.
    ("POST", "/api/admin/infra-connections/test"): "require_admin",
    ("POST", "/api/agent-register-tokens"): "require_admin",
    ("DELETE", "/api/agent-register-tokens/{token_id}"): "require_admin",
    # Workspace API intake token lifecycle (#626): issue is in the guarded
    # effecting set above (it mounts the scope guard); list/revoke are
    # require_admin, which refuses scoped identities outright.
    (
        "DELETE",
        "/api/workspaces/{workspace_id}/api-tokens/{token_id}",
    ): "require_admin",
    ("DELETE", "/api/agent-workers/{worker_id}"): "require_admin",
    # Worker credential channel (x-agent-worker-token / register token, not a
    # user session; scoped Bearer tokens never authenticate here).
    ("POST", "/api/agent-workers/register"): "worker register-token channel",
    ("POST", "/api/agent-workers/self/presence"): "worker credential channel",
    ("POST", "/api/agent-executions/claim"): "worker credential channel",
    # #352 批量心跳：与单条心跳同一 worker 凭据通道（x-agent-worker-token）。
    ("POST", "/api/agent-executions/heartbeats"): "worker credential channel",
    ("POST", "/api/agent-executions/{execution_id}/heartbeat"): "worker credential channel",
    ("POST", "/api/agent-executions/{execution_id}/release-slot"): "worker credential channel",
    ("POST", "/api/agent-executions/{execution_id}/result"): "worker credential channel",
    ("POST", "/api/artifacts"): "worker credential channel",
    # Draft/validate/compare: no production effect; explicitly reachable for
    # scoped tokens per STUDIO-AGENT-001.
    ("POST", "/api/workspaces/{workspace_id}/workflow-drafts/validate"): "validate only",
    ("POST", "/api/workspaces/{workspace_id}/workflow-drafts/compare"): "read-only compare",
    ("PUT", f"{_NODE_CODE}"): "node code draft write",
    ("POST", "/api/skills/validate"): "validate only",
    # batch-rerun/preview is NOT exempt (red-team R8 P2-2 on #745): it mounts
    # reject_studio_agent_scope like every other POST under job_group, so the
    # guard's scoped effecting short-circuit never bypasses its workspace
    # membership check.
    # Run intake channel (#626): require_workspace_api_intake — refuses every
    # scoped identity except the workspace API token on its OWN workspace;
    # studio-agent scopes get the same 403 reject_studio_agent_scope gave.
    ("POST", "/api/workspaces/{workspace_id}/runs"): "api intake channel guard",
    # #1117 runs-async control plane: same require_workspace_api_intake guard as
    # POST /runs — the verbs only steer the feeder (stop/resume feeding); the
    # already-created jobs stay managed via the guarded job batch ops.
    ("POST", "/api/workspaces/{workspace_id}/runs/{run_id}/pause"): "api intake channel guard",
    ("POST", "/api/workspaces/{workspace_id}/runs/{run_id}/resume"): "api intake channel guard",
    ("POST", "/api/workspaces/{workspace_id}/runs/{run_id}/cancel"): "api intake channel guard",
    # #1157 phase3 task center: manual archive mounts the same
    # require_workspace_api_intake guard as the #1117 control plane (part of
    # the #626 machine loop: submit → poll → cancel → archive).
    (
        "POST",
        "/api/workspaces/{workspace_id}/run-batches/{run_id}/archive",
    ): "api intake channel guard",
    # Node prompt preview: read-only render, persists nothing.
    ("POST", "/api/workspaces/{workspace_id}/workflow/node-prompt-preview"): "preview only",
    # Scoped-only tool surface (require_studio_agent_scope): these endpoints
    # exist FOR the scoped token and are draft/validate/register-by-design.
    (
        "POST",
        "/api/studio-agent/tools/workspaces/{workspace_id}/workflow/validate",
    ): "scoped-only tool surface",
    (
        "POST",
        "/api/studio-agent/tools/workspaces/{workspace_id}/workflow/compare",
    ): "scoped-only tool surface",
    (
        "PUT",
        "/api/studio-agent/tools/workspaces/{workspace_id}/nodes/{node_key}/code/draft",
    ): "scoped-only tool surface",
    # Node prompt read/save tools: preview persists nothing and is available
    # to editors via POST; the draft save remains admin-only for home tools.
    (
        "POST",
        "/api/studio-agent/tools/workspaces/{workspace_id}/node-prompt",
    ): "scoped-only tool surface",
    (
        "PUT",
        "/api/studio-agent/tools/workspaces/{workspace_id}/node-prompt",
    ): "scoped-only tool surface",
    # Workflow draft-store tools (#633): read + CAS write of the SAME canvas
    # draft the human editor autosaves to; a stale updated_at is a 409, and
    # publishing stays on the human-only confirm endpoints above. The read is
    # a GET — outside this manifest's non-GET scope, pinned instead by the
    # behavioral inventory in tests/routes/test_studio_agent_tools.py.
    (
        "PUT",
        "/api/studio-agent/tools/workspaces/{workspace_id}/workflow/draft",
    ): "scoped-only tool surface",
    # Preview panel draft tool (issue #328): draft-only write.
    (
        "PUT",
        "/api/studio-agent/tools/workspaces/{workspace_id}/preview/panel/draft",
    ): "scoped-only tool surface",
    # Publish-request tool (#416): parks a pending request — never publishes.
    # The human-only confirm/cancel endpoints sit on the guarded surface
    # (_EFFECTING_WRITE_ROUTES above).
    (
        "POST",
        "/api/studio-agent/tools/workspaces/{workspace_id}/workflow/publish-request",
    ): "scoped-only tool surface",
    (
        "POST",
        "/api/studio-agent/tools/target-workspaces/{target_workspace_id}/action-requests",
    ): "pending action request only; full-session confirm/cancel stays guarded",
    # Skill read/validate/save-version tools (issue #217; workspace-scoped
    # since #710 — skills are workspace-isolated): draft-only — the save
    # endpoint commits+tags a local skill repo but never touches the skill
    # lock (release stays a human admin relock).
    (
        "POST",
        "/api/studio-agent/tools/workspaces/{workspace_id}/skills/{skill_key:path}/validate",
    ): "scoped-only tool surface",
    (
        "POST",
        "/api/studio-agent/tools/workspaces/{workspace_id}/skills/{skill_key:path}/versions",
    ): "scoped-only tool surface",
    # Skill creation tool (#633, workspace-scoped): draft-only like the save
    # — creates a fresh local skill repo under the workspace's skill dir and
    # never touches the skill lock (publish/relock stays human-only).
    (
        "POST",
        "/api/studio-agent/tools/workspaces/{workspace_id}/skills",
    ): "scoped-only tool surface",
    # Shared skill material tools (#633): workspace-scoped authoring of the
    # _shared dir synced into skills at save_skill_version time — the
    # write only touches the shared materials, never a skill lock.
    (
        "PUT",
        "/api/studio-agent/tools/workspaces/{workspace_id}/skills-shared",
    ): "scoped-only tool surface",
    # Shared material propagation tool (#673): commits + tags the local
    # skill repos via the save_version write path — draft-only like the
    # save endpoint above (skill lock and node pins never move).
    (
        "POST",
        "/api/studio-agent/tools/workspaces/{workspace_id}/skills-shared/propagate",
    ): "scoped-only tool surface",
    # SPA mount's API 404 catch-all (server/app/spa.py).
    ("POST", "/api/{path:path}"): "API 404 catch-all",
    ("PUT", "/api/{path:path}"): "API 404 catch-all",
    ("PATCH", "/api/{path:path}"): "API 404 catch-all",
    ("DELETE", "/api/{path:path}"): "API 404 catch-all",
}

_PATH_PARAM_VALUES = {
    "node_key": "node",
    "agent_id": "agent-x",
    "executor_id": "exec-x",
    "job_id": "job-x",
    "label_id": "label-x",
    "item_id": "item-x",
    "user_id": "user-x",
    "name": "secret-x",
    "package_id": "1",
    "section": "agent",
    "token_id": "token-x",
    "session_id": "session-x",
    "request_id": "request-x",
    "operation_id": "operation-x",
    "material_id": "mat-x",
    "bundle_id": "bundle-x",
    "op_id": "op-x",
    "resource_id": "resource-x",
    "target_workspace_id": "target-ws",
    "version": "1",
}


def _effecting_endpoints(
    workspace_id: str, values_extra: dict | None = None
) -> list[tuple[str, str, dict | None]]:
    values = {**_PATH_PARAM_VALUES, "workspace_id": workspace_id, **(values_extra or {})}
    return [
        (
            method,
            re.sub(r"\{(\w+)(?::\w+)?\}", lambda match: values[match.group(1)], template),
            payload,
        )
        for method, template, payload in _EFFECTING_WRITE_ROUTES
    ]


def _scoped_client(client, job_db, *, ttl: timedelta | None = None):
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    kwargs = {"ttl": ttl} if ttl is not None else {}
    token = scoped_tokens.mint_scoped_token(job_db, admin_id, **kwargs)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    return scoped


def test_scoped_token_authenticates_as_initiating_user(client, job_db) -> None:
    scoped = _scoped_client(client, job_db)
    response = scoped.get("/api/workspaces")
    assert response.status_code == 200


def test_scoped_token_rejected_on_all_effecting_endpoints(client, job_db) -> None:
    workspace_id = str(job_db.create_workspace(name="scope-guard-ws")["id"])
    # Seed a real job: asserting the 403 on a live target proves the scope
    # refusal fires for an existing job (the scoped effecting short-circuit
    # in require_job_workspace_access would also 403 a nonexistent id —
    # that weaker shape is pinned by test_studio_agent_job_tools).
    from tests.helpers import make_workspace_job

    real_job = make_workspace_job(client, workspace_id)
    scoped = _scoped_client(client, job_db)
    for method, url, payload in _effecting_endpoints(workspace_id, {"job_id": real_job}):
        response = scoped.request(method, url, json=payload)
        assert response.status_code == 403, f"{method} {url} -> {response.status_code}"
        assert "Studio agent scope" in response.json()["detail"]


def test_scoped_token_allowed_on_draft_and_validate_endpoints(client, job_db) -> None:
    workspace_id = str(job_db.create_workspace(name="scope-draft-ws")["id"])
    scoped = _scoped_client(client, job_db)

    validate = scoped.post(
        f"/api/workspaces/{workspace_id}/workflow-drafts/validate",
        json={"definition_yaml": _DRAFT_YAML},
    )
    assert validate.status_code == 200

    # Draft writes are allowed through the scope guard; they may still fail
    # later for business reasons (no active revision, invalid payload) — but a
    # 5xx here would be a server bug masquerading as a pass.
    node_draft = scoped.put(
        f"/api/workspaces/{workspace_id}/nodes/node/code",
        json={"code": "def run(job, job_dir, runtime):\n    pass\n"},
    )
    assert node_draft.status_code not in (401, 403) and node_draft.status_code < 500


def test_unknown_scope_type_is_also_rejected_on_effecting_endpoints(client, job_db) -> None:
    """reject_studio_agent_scope refuses any non-empty actor_scope, aligned
    with require_admin: a future scope type must not silently inherit
    effecting rights."""
    workspace_id = str(job_db.create_workspace(name="scope-future-ws")["id"])
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(job_db, admin_id, scope="future_scope")
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"

    response = scoped.post("/api/worker/pause", params={"workspace_id": workspace_id})
    assert response.status_code == 403
    assert "Scoped tokens cannot take effect" in response.json()["detail"]


def test_full_session_still_reaches_effecting_endpoints(client, job_db) -> None:
    workspace_id = str(job_db.create_workspace(name="scope-admin-ws")["id"])
    # Same real-job requirement as the scoped-token inventory above (#710).
    # Seed the workspace once, then mint one fresh job per mutating endpoint:
    # the admin pass really deletes its job, and re-seeding the workspace
    # agent definitions is not idempotent (entity version conflict).
    from tests.helpers import make_workspace_job

    mint_seq = iter(range(10**9))

    def _mint_job() -> str:
        return make_workspace_job(client, workspace_id, item_id=f"scope_admin_{next(mint_seq)}")

    scoped = _scoped_client(client, job_db)
    # Scoped round first, on a shared live job: every request is refused
    # with 403 and has no side effects.
    for method, url, payload in _effecting_endpoints(workspace_id, {"job_id": _mint_job()}):
        scoped_response = scoped.request(method, url, json=payload)
        assert scoped_response.status_code == 403, f"{method} {url}"
    # Admin round: reachability only (never 401/403). The DELETE workspace
    # entry may remove the workspace mid-loop, and the DELETE job entries
    # consume their jobs — a 404 on later entries is the admin's own doing
    # and still proves reachability, so minting is best-effort.
    for method, url, payload in _effecting_endpoints(workspace_id, {"job_id": None}):
        if "/jobs/" in url and client.get(f"/api/workspaces/{workspace_id}").status_code == 200:
            try:
                fresh = _mint_job()
            except AssertionError:
                fresh = None
            if fresh is not None:
                head, _, rest = url.partition("/jobs/")
                job_segment, _, tail = rest.partition("/")
                url = f"{head}/jobs/{fresh}/{tail}" if tail else f"{head}/jobs/{fresh}"
        admin_response = client.request(method, url, json=payload)
        assert admin_response.status_code not in (401, 403), f"{method} {url}"


_ADMIN_ENDPOINTS: list[tuple[str, str, dict | None]] = [
    ("GET", "/api/users", None),
    ("GET", "/api/admin/connections", None),
    ("GET", "/api/admin/instance-settings", None),
    ("GET", "/api/admin/token-usage-pricing", None),
    ("DELETE", "/api/admin/connections/conn-x", None),
]


def test_scoped_token_rejected_on_admin_endpoints(client, job_db) -> None:
    """require_admin refuses scoped identities even though the scoped token
    inherits role=admin from the initiating user's row (P0: without the
    actor_scope check the token would pass every admin endpoint)."""
    workspace_id = str(job_db.create_workspace(name="scope-admin-guard-ws")["id"])
    scoped = _scoped_client(client, job_db)
    endpoints = [
        *_ADMIN_ENDPOINTS,
        ("DELETE", f"/api/workspaces/{workspace_id}/members/user-x", None),
    ]
    for method, url, payload in endpoints:
        response = scoped.request(method, url, json=payload)
        assert response.status_code == 403, f"{method} {url} -> {response.status_code}"
    # Full admin sessions keep working.
    for method, url, payload in _ADMIN_ENDPOINTS[:4]:
        admin_response = client.request(method, url, json=payload)
        assert admin_response.status_code == 200, f"{method} {url}"


def test_expired_scoped_token_gets_401(client, job_db) -> None:
    scoped = _scoped_client(client, job_db, ttl=timedelta(seconds=-1))
    assert scoped.get("/api/workspaces").status_code == 401


def test_forged_scoped_token_gets_401(client, job_db) -> None:
    del job_db
    forged = client.__class__(client.app)
    forged.headers["authorization"] = "Bearer forged-scoped-token"
    assert forged.get("/api/workspaces").status_code == 401


def test_revoked_scoped_token_gets_401(client, job_db) -> None:
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    token = scoped_tokens.mint_scoped_token(job_db, admin_id)
    scoped_tokens.revoke_scoped_token(job_db, token)
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {token}"
    assert scoped.get("/api/workspaces").status_code == 401


def _write_route_dependencies(app) -> dict[tuple[str, str], list[str]]:
    """{(method, path_template): dependency names} for every non-GET route.

    The dependant tree is flattened so endpoint-signature Depends (e.g.
    ``_guard: Depends(reject_studio_agent_scope)``) count exactly like
    router-level mounts.
    """
    routes: dict[tuple[str, str], list[str]] = {}
    for route in app.routes:
        methods = getattr(route, "methods", None) or set()
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        names: list[str] = []
        stack = [dependant]
        while stack:
            node = stack.pop()
            if node.call is not None:
                names.append(getattr(node.call, "__name__", str(node.call)))
            stack.extend(node.dependencies)
        for method in methods - {"GET", "HEAD", "OPTIONS"}:
            routes[(method, route.path)] = names
    return routes


def test_every_write_endpoint_guarded_or_explicitly_exempt(client) -> None:
    """Mechanical backstop for the enumeration above: a new non-GET endpoint
    turns this red until it is classified — either it mounts
    reject_studio_agent_scope and joins _EFFECTING_WRITE_ROUTES, or it is
    added to _EXEMPT_WRITE_ROUTES with a reason. Both assertions are exact
    set equalities, so a dropped guard or a stale entry also fails."""
    routes = _write_route_dependencies(client.app)
    guarded = {key for key, names in routes.items() if "reject_studio_agent_scope" in names}
    effecting = {
        (method, template.split("?")[0]) for method, template, _ in _EFFECTING_WRITE_ROUTES
    }
    assert guarded == effecting
    assert set(routes) - guarded == set(_EXEMPT_WRITE_ROUTES)
