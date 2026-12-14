"""Request-scoped node-code acceptance evidence, committed with the entity write."""

from __future__ import annotations

import json
from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin


def record_studio_agent_node_code_acceptance_tx(
    conn: Any, request_id: str, entity_id: str, result: dict[str, Any]
) -> None:
    conn.execute(
        "insert into studio_agent_action_node_code_acceptances"
        "(request_id, entity_id, result_json) values (%s, %s, %s)",
        (
            request_id,
            entity_id,
            json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        ),
    )


class StudioAgentNodeCodeAcceptanceQueriesMixin(ConnectionQueriesMixin):
    def record_studio_agent_node_code_acceptance_tx(
        self, conn: Any, request_id: str, entity_id: str, result: dict[str, Any]
    ) -> None:
        record_studio_agent_node_code_acceptance_tx(conn, request_id, entity_id, result)

    def get_studio_agent_node_code_acceptance(self, request_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute(
                "select request_id, entity_id, result_json, created_at"
                " from studio_agent_action_node_code_acceptances where request_id=%s",
                (request_id,),
            ).fetchone()
        return dict(row) if row is not None else None
