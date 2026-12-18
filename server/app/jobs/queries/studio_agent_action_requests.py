"""JobQueries persistence and CAS transitions for Studio Agent action requests."""

from __future__ import annotations

import json
import uuid
from typing import Any

from server.app.jobs.queries.studio_agent_node_code_acceptances import (
    StudioAgentNodeCodeAcceptanceQueriesMixin,
)
from server.app.jobs.queries.studio_agent_run_acceptances import (
    StudioAgentRunAcceptanceQueriesMixin,
)
from server.app.jobs.queries.studio_agent_workspace_roles import (
    StudioAgentWorkspaceRoleQueriesMixin,
)

_COLUMNS = (
    "id, workspace_id as target_workspace_id, kind, requested_by, idempotency_key, payload_json,"
    " payload_hash, status, version, created_at, expires_at, confirmed_by,"
    " confirmation_key, claim_token, claimed_at, claim_expires_at, resolved_at,"
    " result_json, last_error"
)
_SELECT = f"select {_COLUMNS} from studio_agent_action_requests"


def _row(value: Any) -> dict[str, Any] | None:
    return dict(value) if value is not None else None


def _expire_tx(conn: Any, row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None or row["status"] != "pending":
        return row
    expired = conn.execute(
        "update studio_agent_action_requests set status='expired',"
        " version=version+1, resolved_at=current_timestamp"
        " where id=%s and status='pending' and expires_at <= current_timestamp"
        f" returning {_COLUMNS}",
        (row["id"],),
    ).fetchone()
    return _row(expired) or row


class StudioAgentActionRequestQueriesMixin(
    StudioAgentNodeCodeAcceptanceQueriesMixin,
    StudioAgentRunAcceptanceQueriesMixin,
    StudioAgentWorkspaceRoleQueriesMixin,
):
    def _get_with_expiry(self, predicate: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
        with self.write() as conn:
            row = _row(conn.execute(f"{_SELECT} where {predicate}", params).fetchone())
            return _expire_tx(conn, row)

    def get_studio_agent_action_request(self, request_id: str) -> dict[str, Any] | None:
        return self._get_with_expiry("id=%s", (request_id,))

    def get_studio_agent_action_request_by_key(
        self, requested_by: str, target_workspace_id: str, kind: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        return self._get_with_expiry(
            "requested_by=%s and workspace_id=%s and kind=%s and idempotency_key=%s",
            (requested_by, target_workspace_id, kind, idempotency_key),
        )

    def create_studio_agent_action_request(
        self,
        *,
        target_workspace_id: str,
        kind: str,
        requested_by: str,
        idempotency_key: str,
        payload_json: str,
        payload_hash: str,
        ttl_seconds: int,
    ) -> tuple[dict[str, Any], bool]:
        with self.write() as conn:
            conn.execute(
                "select pg_advisory_xact_lock(hashtext('studio-agent-action-request:' || %s))",
                (
                    json.dumps(
                        [requested_by, target_workspace_id, kind],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                ),
            )
            existing = _row(
                conn.execute(
                    f"select {_COLUMNS} from studio_agent_action_requests"
                    " where requested_by=%s and workspace_id=%s and kind=%s"
                    " and idempotency_key=%s for update",
                    (requested_by, target_workspace_id, kind, idempotency_key),
                ).fetchone()
            )
            if existing is not None:
                return (_expire_tx(conn, existing) or existing), False
            candidates = conn.execute(
                f"{_SELECT} where requested_by=%s and workspace_id=%s and kind=%s"
                " and payload_hash=%s and status in ('pending', 'confirming')"
                " order by created_at, id for update",
                (requested_by, target_workspace_id, kind, payload_hash),
            ).fetchall()
            for value in candidates:
                candidate = _expire_tx(conn, _row(value))
                if candidate is not None and candidate["status"] in ("pending", "confirming"):
                    return candidate, False
            row = conn.execute(
                "insert into studio_agent_action_requests("
                "id, workspace_id, kind, requested_by, idempotency_key, payload_json,"
                " payload_hash, status, version, expires_at) values"
                " (%s, %s, %s, %s, %s, %s, %s, 'pending', 1,"
                " current_timestamp + (%s * interval '1 second'))"
                f" returning {_COLUMNS}",
                (
                    uuid.uuid4().hex,
                    target_workspace_id,
                    kind,
                    requested_by,
                    idempotency_key,
                    payload_json,
                    payload_hash,
                    ttl_seconds,
                ),
            ).fetchone()
        if row is None:  # pragma: no cover - INSERT RETURNING is atomic
            raise RuntimeError("action request insert returned no row")
        return dict(row), True

    def claim_studio_agent_action_request(
        self,
        request_id: str,
        *,
        payload_hash: str,
        expected_version: int,
        confirmation_key: str,
        confirmer_id: str,
        claim_token: str,
    ) -> tuple[str, dict[str, Any] | None]:
        with self.write() as conn:
            conn.execute(
                "select pg_advisory_xact_lock(hashtext('studio-agent-action-confirm:' || %s))",
                (request_id,),
            )
            current = _row(
                conn.execute(
                    f"select {_COLUMNS} from studio_agent_action_requests where id=%s for update",
                    (request_id,),
                ).fetchone()
            )
            if current is None or current["payload_hash"] != payload_hash:
                return "conflict", current
            if current["status"] == "confirmed":
                if current["confirmation_key"] == confirmation_key:
                    return "replayed", current
                return "conflict", current
            if current["status"] == "confirming":
                if current["confirmation_key"] != confirmation_key:
                    return "conflict", current
                row = conn.execute(
                    "update studio_agent_action_requests set version=version+1,"
                    " claim_token=%s, claimed_at=current_timestamp,"
                    " claim_expires_at=current_timestamp + interval '300 seconds'"
                    " where id=%s and status='confirming' and confirmation_key=%s"
                    " and claim_token=%s and claim_expires_at <= current_timestamp"
                    f" returning {_COLUMNS}",
                    (claim_token, request_id, confirmation_key, current["claim_token"]),
                ).fetchone()
                return ("recovered", _row(row)) if row is not None else ("conflict", current)
            if current["status"] != "pending":
                return "conflict", current
            row = conn.execute(
                "update studio_agent_action_requests set status='confirming', version=version+1,"
                " confirmed_by=%s, confirmation_key=%s, claim_token=%s,"
                " claimed_at=current_timestamp,"
                " claim_expires_at=current_timestamp + interval '300 seconds',"
                " resolved_at=null, result_json='{}', last_error=''"
                " where id=%s and status='pending' and payload_hash=%s and version=%s"
                " and expires_at > current_timestamp"
                f" returning {_COLUMNS}",
                (
                    confirmer_id,
                    confirmation_key,
                    claim_token,
                    request_id,
                    payload_hash,
                    expected_version,
                ),
            ).fetchone()
            return ("claimed", _row(row)) if row is not None else ("conflict", current)

    def mark_studio_agent_action_accepting(
        self, request_id: str, claim_token: str, metadata: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        result = dict(metadata or {})
        result["accepting"] = True
        with self.write() as conn:
            row = conn.execute(
                "update studio_agent_action_requests set result_json=%s"
                " where id=%s and status='confirming' and claim_token=%s"
                f" returning {_COLUMNS}",
                (json.dumps(result, sort_keys=True), request_id, claim_token),
            ).fetchone()
        return _row(row)

    def heartbeat_studio_agent_action_request(self, request_id: str, claim_token: str) -> bool:
        with self.write() as conn:
            cursor = conn.execute(
                "update studio_agent_action_requests"
                " set claim_expires_at=current_timestamp + interval '300 seconds'"
                " where id=%s and status='confirming' and claim_token=%s",
                (request_id, claim_token),
            )
            return cursor.rowcount > 0

    def resolve_studio_agent_action_request(
        self, request_id: str, claim_token: str, result: dict[str, Any]
    ) -> dict[str, Any] | None:
        with self.write() as conn:
            row = conn.execute(
                "update studio_agent_action_requests set status='confirmed', version=version+1,"
                " result_json=%s, resolved_at=current_timestamp, claim_token='',"
                " claim_expires_at=null, last_error=''"
                " where id=%s and status='confirming' and claim_token=%s"
                f" returning {_COLUMNS}",
                (json.dumps(result, ensure_ascii=False, sort_keys=True), request_id, claim_token),
            ).fetchone()
        return _row(row)

    def rollback_studio_agent_action_request(
        self, request_id: str, claim_token: str, error: str
    ) -> dict[str, Any] | None:
        with self.write() as conn:
            row = conn.execute(
                "update studio_agent_action_requests set status='pending', version=version+1,"
                " confirmed_by='', confirmation_key='', claim_token='', claimed_at=null,"
                " claim_expires_at=null, resolved_at=null, result_json='{}', last_error=%s"
                " where id=%s and status='confirming' and claim_token=%s"
                f" returning {_COLUMNS}",
                (error[:1000], request_id, claim_token),
            ).fetchone()
        return _row(row)

    def cancel_studio_agent_action_request(
        self, request_id: str, *, payload_hash: str, expected_version: int
    ) -> dict[str, Any] | None:
        with self.write() as conn:
            row = conn.execute(
                "update studio_agent_action_requests set"
                " status=case when expires_at <= current_timestamp then 'expired'"
                " else 'cancelled' end, version=version+1, resolved_at=current_timestamp"
                " where id=%s and status='pending' and payload_hash=%s and version=%s"
                f" returning {_COLUMNS}",
                (request_id, payload_hash, expected_version),
            ).fetchone()
        return _row(row)
