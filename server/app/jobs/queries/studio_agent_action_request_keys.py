"""Canonical request-key lookup and transactional alias binding helpers."""

from __future__ import annotations

from typing import Any

from server.app.services.job_errors import ConflictError

_COLUMNS = (
    "id, workspace_id as target_workspace_id, kind, requested_by, idempotency_key, payload_json,"
    " payload_hash, status, version, created_at, expires_at, confirmed_by,"
    " confirmation_key, claim_token, claimed_at, claim_expires_at, resolved_at,"
    " result_json, last_error"
)
_SELECT = f"select {_COLUMNS} from studio_agent_action_requests"


def _row(value: Any) -> dict[str, Any] | None:
    return dict(value) if value is not None else None


def _request_by_key_tx(
    conn: Any, requested_by: str, target_workspace_id: str, kind: str, idempotency_key: str
) -> dict[str, Any] | None:
    params = (requested_by, target_workspace_id, kind, idempotency_key)
    identity = conn.execute(
        "select (select request_id from studio_agent_action_request_keys"
        " where requested_by=%s and workspace_id=%s and kind=%s and idempotency_key=%s) as request_id,"
        " (select id from studio_agent_action_requests"
        " where requested_by=%s and workspace_id=%s and kind=%s and idempotency_key=%s) as original_id",
        params + params,
    ).fetchone()
    binding, original = identity["request_id"], identity["original_id"]
    if binding is None:
        if original is not None:
            raise ConflictError("Action request key binding is inconsistent")
        return None
    request_id = str(binding)
    if original is not None and str(original) != request_id:
        raise ConflictError("Action request key binding is inconsistent")
    row = _row(conn.execute(f"{_SELECT} where id=%s for update", (request_id,)).fetchone())
    if row is None or (
        row["requested_by"] != requested_by
        or row["target_workspace_id"] != target_workspace_id
        or row["kind"] != kind
    ):
        raise ConflictError("Action request key binding is inconsistent")
    return row


def _bind_key_tx(conn: Any, row: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
    conn.execute(
        "insert into studio_agent_action_request_keys("
        "requested_by, workspace_id, kind, idempotency_key, request_id, created_at)"
        " values (%s, %s, %s, %s, %s, current_timestamp) on conflict do nothing",
        (
            row["requested_by"],
            row["target_workspace_id"],
            row["kind"],
            idempotency_key,
            row["id"],
        ),
    )
    bound = _request_by_key_tx(
        conn,
        str(row["requested_by"]),
        str(row["target_workspace_id"]),
        str(row["kind"]),
        idempotency_key,
    )
    if bound is None or bound["id"] != row["id"] or bound["payload_hash"] != row["payload_hash"]:
        raise ConflictError("Action request key binding is inconsistent")
    return bound
