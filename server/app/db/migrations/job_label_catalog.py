"""Schema v123 (#1676): stable labels; DB trim covers Python isspace's 29 code points."""

from __future__ import annotations

from typing import Any

JOB_LABEL_PALETTE = (
    "blue",
    "orange",
    "green",
    "purple",
    "red",
    "teal",
    "pink",
    "brown",
)

_DDL = r"""
create table if not exists job_label_catalog (
  id text primary key default gen_random_uuid()::text,
  workspace_id text not null references workspaces(id) on delete cascade,
  name text collate "C" not null,
  color text not null,
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp,
  unique(workspace_id, name),
  constraint job_label_catalog_name_valid check (
    name = btrim(name, U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000')
    and char_length(name) between 1 and 80
    and name !~ '[[:cntrl:]]'
  ),
  constraint job_label_catalog_color_valid check (
    color in ('blue', 'orange', 'green', 'purple', 'red', 'teal', 'pink', 'brown')
  )
);
alter table job_labels add column if not exists label_id text;
do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conrelid='job_labels'::regclass and conname='job_labels_label_id_fkey'
  ) then
    alter table job_labels
      add constraint job_labels_label_id_fkey
      foreign key(label_id) references job_label_catalog(id) on delete cascade;
  end if;
end $$;
do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conrelid='job_labels'::regclass and conname='job_labels_job_id_label_id_key'
  ) then
    alter table job_labels add constraint job_labels_job_id_label_id_key unique(job_id, label_id);
  end if;
end $$;
create index if not exists idx_job_labels_label_id_job
  on job_labels(label_id, job_id);
"""

_BACKFILL_CATALOG = """
with source_labels as (
  select jobs.workspace_id, job_labels.label, min(job_labels.created_at) as created_at,
    row_number() over (
      partition by jobs.workspace_id order by job_labels.label collate "C"
    ) as ordinal
  from job_labels
  join jobs on jobs.id=job_labels.job_id
  group by jobs.workspace_id, job_labels.label
)
insert into job_label_catalog(id, workspace_id, name, color, created_at, updated_at)
select gen_random_uuid()::text, workspace_id, label,
  case ((ordinal - 1) * 3) % 8
    when 0 then 'blue' when 1 then 'orange' when 2 then 'green' when 3 then 'purple'
    when 4 then 'red' when 5 then 'teal' when 6 then 'pink' else 'brown'
  end,
  created_at, created_at
from source_labels
on conflict(workspace_id, name) do nothing
"""

_BACKFILL_ASSOCIATIONS = """
update job_labels
set label_id=job_label_catalog.id
from jobs, job_label_catalog
where jobs.id=job_labels.job_id
  and job_label_catalog.workspace_id=jobs.workspace_id
  and job_label_catalog.name=job_labels.label
  and job_labels.label_id is null
"""


def migrate_job_label_catalog(conn: Any) -> None:
    before = conn.execute("select count(*) as n from job_labels").fetchone()
    conn.execute(_DDL)
    conn.execute(_BACKFILL_CATALOG)
    conn.execute(_BACKFILL_ASSOCIATIONS)
    incomplete = conn.execute(
        "select count(*) as n from job_labels where label_id is null"
    ).fetchone()
    after = conn.execute("select count(*) as n from job_labels").fetchone()
    if incomplete is not None and int(incomplete["n"]) != 0:
        raise RuntimeError("job label catalog backfill left associations without identity")
    if before is not None and after is not None and int(before["n"]) != int(after["n"]):
        raise RuntimeError("job label catalog backfill changed association cardinality")
