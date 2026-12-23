"""Schema v121 (#1676): durable, idempotent labels on user-visible jobs."""

from __future__ import annotations

from typing import Any

_DDL = """
create table if not exists job_labels (
  job_id text not null references jobs(id) on delete cascade,
  label text not null,
  created_at timestamptz not null default current_timestamp,
  primary key(job_id, label),
  constraint job_labels_label_valid check (
    label = btrim(label)
    and char_length(label) between 1 and 80
    and label !~ '[[:cntrl:]]'
  )
);
create index if not exists idx_job_labels_label_job
  on job_labels(label, job_id);
"""


def migrate_job_labels(conn: Any) -> None:
    conn.execute(_DDL)
