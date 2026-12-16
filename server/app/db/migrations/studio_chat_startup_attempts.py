"""Schema v118 (#1636): persistent identity for every Studio startup attempt."""

from typing import Any

_DDL = """
alter table studio_chat_sessions
  add column if not exists startup_attempt_id text not null default gen_random_uuid()::text;
"""


def migrate_studio_chat_startup_attempts(conn: Any) -> None:
    conn.execute(_DDL)
