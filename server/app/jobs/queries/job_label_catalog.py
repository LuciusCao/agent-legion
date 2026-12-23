from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg.errors import UniqueViolation

from server.app.db.migrations.job_label_catalog import JOB_LABEL_PALETTE
from server.app.jobs.queries.job_labels import (
    JobLabelMutationResult,
    JobLabelQueriesMixin,
    legacy_job_label_color,
)
from server.app.jobs.queries.job_visibility import USER_VISIBLE_JOB_CLAUSE
from server.app.services.job_errors import (
    ConflictError,
    ForbiddenError,
    InvalidOperationError,
    NotFoundError,
)


def normalize_job_label_name(value: str) -> str:
    name = value.strip()
    if (
        len(name) < 1
        or len(name) > 80
        or any(unicodedata.category(character) == "Cc" for character in name)
    ):
        raise InvalidOperationError("Label name must contain 1-80 code points and no controls")
    return name


def require_job_label_color(value: str) -> str:
    if value not in JOB_LABEL_PALETTE:
        raise InvalidOperationError("Unknown label color")
    return value


def _iso(value: Any) -> str:
    if value is None:
        return ""
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _label_record(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "workspace_id": str(row["workspace_id"]),
        "name": str(row["name"]),
        "color": str(row["color"]),
        "job_count": int(row.get("job_count", 0)),
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }


def _valid_label_id(label_id: str) -> bool:
    return 1 <= len(label_id) <= 128 and not any(
        unicodedata.category(character) == "Cc" for character in label_id
    )


@dataclass(frozen=True)
class JobLabelCatalogMutation:
    label: dict[str, Any] | None = None
    affected_job_ids: tuple[str, ...] = ()
    catalog_changed: bool = False
    association_changed: bool = False
    removed_job_count: int = 0

    @property
    def changed(self) -> bool:
        return self.catalog_changed or self.association_changed


class JobLabelCatalogQueriesMixin(JobLabelQueriesMixin):
    def _lock_job_label_workspace(
        self,
        conn: Any,
        workspace_id: str,
        actor: Mapping[str, Any],
    ) -> None:
        conn.execute(
            "select pg_advisory_xact_lock(hashtext('job-label-catalog:' || %s))",
            (workspace_id,),
        )
        workspace = conn.execute(
            "select id from workspaces where id=%s for share", (workspace_id,)
        ).fetchone()
        if workspace is None:
            raise NotFoundError("Workspace not found")
        user_id = str(actor.get("id", ""))
        if actor.get("actor_scope"):
            raise ForbiddenError("Scoped identities cannot write labels")
        user = conn.execute(
            "select role, disabled_at from users where id=%s for share", (user_id,)
        ).fetchone()
        member = conn.execute(
            "select role from workspace_members where workspace_id=%s and user_id=%s for share",
            (workspace_id, user_id),
        ).fetchone()
        if user is None:
            raise NotFoundError("User not found")
        if user["disabled_at"] is not None:
            raise ForbiddenError("User is disabled")
        is_admin = str(user["role"]) == "admin"
        if not is_admin and member is None:
            raise NotFoundError("Workspace not found")
        if not is_admin and str(member["role"]) != "editor":
            raise ForbiddenError("Insufficient workspace role")

    @staticmethod
    def _catalog_tx(
        conn: Any,
        workspace_id: str,
        label_id: str,
        *,
        lock: str | None = None,
    ) -> Any:
        if not _valid_label_id(label_id):
            raise NotFoundError("Label not found")
        suffix = f" for {lock}" if lock else ""
        return conn.execute(
            "select * from job_label_catalog where workspace_id=%s and id=%s" + suffix,
            (workspace_id, label_id),
        ).fetchone()

    @staticmethod
    def _catalog_view_tx(conn: Any, workspace_id: str, label_id: str) -> dict[str, Any]:
        row = conn.execute(
            f"""
            select c.*, count(jobs.id) filter (where {USER_VISIBLE_JOB_CLAUSE}) as job_count
            from job_label_catalog c
            left join job_labels jl on jl.label_id=c.id
            left join jobs on jobs.id=jl.job_id and jobs.workspace_id=c.workspace_id
            where c.workspace_id=%s and c.id=%s
            group by c.id
            """,
            (workspace_id, label_id),
        ).fetchone()
        if row is None:
            raise NotFoundError("Label not found")
        return _label_record(row)

    @staticmethod
    def _lock_visible_jobs_tx(
        conn: Any, workspace_id: str, job_ids: Sequence[str]
    ) -> tuple[str, ...]:
        selected = tuple(sorted(set(job_ids)))
        if not selected:
            return ()
        rows = conn.execute(
            f"""
            select jobs.id from jobs
            where jobs.workspace_id=%s and jobs.id=any(%s::text[])
              and {USER_VISIBLE_JOB_CLAUSE}
            order by jobs.id
            for key share of jobs
            """,
            (workspace_id, list(selected)),
        ).fetchall()
        if len(rows) != len(selected):
            raise NotFoundError("Job not found")
        return selected

    @staticmethod
    def _lock_label_jobs_tx(conn: Any, workspace_id: str, label_id: str) -> tuple[str, ...]:
        rows = conn.execute(
            f"""
            select jobs.id from jobs
            join job_labels jl on jl.job_id=jobs.id and jl.label_id=%s
            where jobs.workspace_id=%s and {USER_VISIBLE_JOB_CLAUSE}
            order by jobs.id
            for key share of jobs
            """,
            (label_id, workspace_id),
        ).fetchall()
        return tuple(str(row["id"]) for row in rows)

    @staticmethod
    def _default_label_color_tx(conn: Any, workspace_id: str) -> str:
        row = conn.execute(
            "select count(*) as n from job_label_catalog where workspace_id=%s",
            (workspace_id,),
        ).fetchone()
        ordinal = int(row["n"]) if row is not None else 0
        return JOB_LABEL_PALETTE[(ordinal * 3) % len(JOB_LABEL_PALETTE)]

    def _insert_catalog_tx(self, conn: Any, workspace_id: str, name: str, color: str | None) -> Any:
        resolved_color = require_job_label_color(
            color if color is not None else self._default_label_color_tx(conn, workspace_id)
        )
        return conn.execute(
            """
            insert into job_label_catalog(workspace_id, name, color)
            values (%s, %s, %s) returning *
            """,
            (workspace_id, name, resolved_color),
        ).fetchone()

    def list_workspace_job_labels(self, workspace_id: str) -> dict[str, Any]:
        with self._connect_read() as conn:
            rows = conn.execute(
                f"""
                select c.*, count(jobs.id) filter (where {USER_VISIBLE_JOB_CLAUSE}) as job_count
                from job_label_catalog c
                left join job_labels jl on jl.label_id=c.id
                left join jobs on jobs.id=jl.job_id and jobs.workspace_id=c.workspace_id
                where c.workspace_id=%s
                group by c.id
                order by c.name collate "C", c.id
                """,
                (workspace_id,),
            ).fetchall()
        return {
            "labels": [_label_record(row) for row in rows],
            "palette": list(JOB_LABEL_PALETTE),
        }

    def create_workspace_job_label(
        self,
        workspace_id: str,
        name: str,
        color: str | None,
        actor: Mapping[str, Any],
    ) -> JobLabelCatalogMutation:
        name = normalize_job_label_name(name)
        if color is not None:
            require_job_label_color(color)
        try:
            with self.write() as conn:
                self._lock_job_label_workspace(conn, workspace_id, actor)
                existing = conn.execute(
                    "select id from job_label_catalog where workspace_id=%s and name=%s",
                    (workspace_id, name),
                ).fetchone()
                if existing is not None:
                    raise ConflictError("Label name already exists")
                row = self._insert_catalog_tx(conn, workspace_id, name, color)
                label = self._catalog_view_tx(conn, workspace_id, str(row["id"]))
        except UniqueViolation as exc:
            raise ConflictError("Label name already exists") from exc
        return JobLabelCatalogMutation(label=label, catalog_changed=True)

    def update_workspace_job_label(
        self,
        workspace_id: str,
        label_id: str,
        name: str | None,
        color: str | None,
        actor: Mapping[str, Any],
    ) -> JobLabelCatalogMutation:
        resolved_name = normalize_job_label_name(name) if name is not None else None
        if color is not None:
            require_job_label_color(color)
        try:
            with self.write() as conn:
                self._lock_job_label_workspace(conn, workspace_id, actor)
                current = self._catalog_tx(conn, workspace_id, label_id, lock="update")
                if current is None:
                    raise NotFoundError("Label not found")
                next_name = resolved_name if resolved_name is not None else str(current["name"])
                next_color = color if color is not None else str(current["color"])
                duplicate = conn.execute(
                    "select id from job_label_catalog where workspace_id=%s and name=%s and id<>%s",
                    (workspace_id, next_name, label_id),
                ).fetchone()
                if duplicate is not None:
                    raise ConflictError("Label name already exists")
                if next_name == current["name"] and next_color == current["color"]:
                    return JobLabelCatalogMutation(
                        label=self._catalog_view_tx(conn, workspace_id, label_id)
                    )
                affected = self._lock_label_jobs_tx(conn, workspace_id, label_id)
                conn.execute(
                    """
                    update job_label_catalog set name=%s, color=%s, updated_at=current_timestamp
                    where workspace_id=%s and id=%s
                    """,
                    (next_name, next_color, workspace_id, label_id),
                )
                if next_name != current["name"]:
                    conn.execute(
                        """
                        update job_labels jl set label=%s
                        where jl.label_id=%s and exists (
                          select 1 from jobs where jobs.id=jl.job_id and jobs.workspace_id=%s
                        )
                        """,
                        (next_name, label_id, workspace_id),
                    )
                label = self._catalog_view_tx(conn, workspace_id, label_id)
        except UniqueViolation as exc:
            raise ConflictError("Label name already exists") from exc
        return JobLabelCatalogMutation(
            label=label,
            affected_job_ids=affected,
            catalog_changed=True,
        )

    def delete_workspace_job_label(
        self,
        workspace_id: str,
        label_id: str,
        actor: Mapping[str, Any],
    ) -> JobLabelCatalogMutation:
        with self.write() as conn:
            self._lock_job_label_workspace(conn, workspace_id, actor)
            current = self._catalog_tx(conn, workspace_id, label_id, lock="update")
            if current is None:
                raise NotFoundError("Label not found")
            affected = self._lock_label_jobs_tx(conn, workspace_id, label_id)
            removed = conn.execute(
                """
                delete from job_labels jl
                where jl.label_id=%s and exists (
                  select 1 from jobs where jobs.id=jl.job_id and jobs.workspace_id=%s
                )
                """,
                (label_id, workspace_id),
            ).rowcount
            conn.execute(
                "delete from job_label_catalog where workspace_id=%s and id=%s",
                (workspace_id, label_id),
            )
        return JobLabelCatalogMutation(
            affected_job_ids=affected,
            catalog_changed=True,
            association_changed=bool(removed),
            removed_job_count=len(affected),
        )

    def remove_workspace_job_label(
        self,
        workspace_id: str,
        job_id: str,
        label_id: str,
        actor: Mapping[str, Any],
    ) -> JobLabelCatalogMutation:
        with self.write() as conn:
            self._lock_job_label_workspace(conn, workspace_id, actor)
            if self._catalog_tx(conn, workspace_id, label_id, lock="share") is None:
                raise NotFoundError("Label not found")
            self._lock_visible_jobs_tx(conn, workspace_id, [job_id])
            removed = conn.execute(
                """
                delete from job_labels jl
                where jl.job_id=%s and jl.label_id=%s and exists (
                  select 1 from jobs
                  where jobs.id=jl.job_id and jobs.workspace_id=%s
                )
                """,
                (job_id, label_id, workspace_id),
            ).rowcount
            label = self._catalog_view_tx(conn, workspace_id, label_id)
        changed = bool(removed)
        return JobLabelCatalogMutation(
            label=label,
            affected_job_ids=(job_id,) if changed else (),
            association_changed=changed,
            removed_job_count=int(removed),
        )

    def add_job_labels_authorized(
        self,
        workspace_id: str,
        job_ids: Sequence[str],
        *,
        label: str | None = None,
        label_id: str | None = None,
        color: str | None = None,
        actor: Mapping[str, Any],
    ) -> JobLabelMutationResult:
        if (label is None) == (label_id is None):
            raise InvalidOperationError("Exactly one of label and label_id is required")
        name = normalize_job_label_name(label) if label is not None else None
        if color is not None:
            require_job_label_color(color)
        if label_id is not None and color is not None:
            raise InvalidOperationError("color is only accepted when creating by name")
        selected = tuple(sorted(set(job_ids)))
        if not selected:
            return JobLabelMutationResult(name or "", 0, ())
        try:
            with self.write() as conn:
                self._lock_job_label_workspace(conn, workspace_id, actor)
                self._lock_visible_jobs_tx(conn, workspace_id, selected)
                catalog_changed = False
                if label_id is not None:
                    catalog = self._catalog_tx(conn, workspace_id, label_id, lock="share")
                    if catalog is None:
                        raise NotFoundError("Label not found")
                else:
                    catalog = conn.execute(
                        "select * from job_label_catalog where workspace_id=%s and name=%s"
                        " for share",
                        (workspace_id, name),
                    ).fetchone()
                    if catalog is None:
                        catalog = self._insert_catalog_tx(conn, workspace_id, str(name), color)
                        catalog_changed = True
                    elif color is not None and str(catalog["color"]) != color:
                        raise ConflictError("Label color does not match the existing label")
                resolved_id = str(catalog["id"])
                resolved_name = str(catalog["name"])
                inserted = conn.execute(
                    """
                    insert into job_labels(job_id, label, label_id)
                    select requested.job_id, %s, %s
                    from unnest(%s::text[]) as requested(job_id)
                    order by requested.job_id
                    on conflict (job_id, label) do nothing
                    returning job_id
                    """,
                    (resolved_name, resolved_id, list(selected)),
                ).fetchall()
                existing = conn.execute(
                    """
                    select jl.job_id, jl.label, jl.label_id from job_labels jl
                    where jl.job_id=any(%s::text[]) and (jl.label=%s or jl.label_id=%s)
                    order by jl.job_id
                    """,
                    (list(selected), resolved_name, resolved_id),
                ).fetchall()
                by_job: dict[str, list[Any]] = {}
                for row in existing:
                    by_job.setdefault(str(row["job_id"]), []).append(row)
                for rows in by_job.values():
                    if any(
                        (row["label_id"] == resolved_id and row["label"] != resolved_name)
                        or (
                            row["label"] == resolved_name
                            and row["label_id"] not in (None, resolved_id)
                        )
                        for row in rows
                    ):
                        raise ConflictError("Job label mirror conflict")
                backfilled = conn.execute(
                    """
                    update job_labels jl set label_id=%s
                    where jl.job_id=any(%s::text[]) and jl.label=%s and jl.label_id is null
                    returning jl.job_id
                    """,
                    (resolved_id, list(selected), resolved_name),
                ).fetchall()
                present = {str(row["job_id"]) for row in existing} | {
                    str(row["job_id"]) for row in inserted
                }
                if present != set(selected):
                    raise ConflictError("Job label association conflict")
        except UniqueViolation as exc:
            raise ConflictError("Job label conflict") from exc
        inserted_ids = tuple(sorted(str(row["job_id"]) for row in inserted))
        backfilled_ids = tuple(sorted(str(row["job_id"]) for row in backfilled))
        affected = tuple(sorted(set(inserted_ids) | set(backfilled_ids)))
        return JobLabelMutationResult(
            label=resolved_name,
            selected_count=len(selected),
            inserted_job_ids=inserted_ids,
            label_id=resolved_id,
            affected_job_ids=affected,
            catalog_changed=catalog_changed,
            color=str(catalog["color"]),
        )

    def list_job_label_projection(
        self, workspace_id: str, job_ids: Sequence[str]
    ) -> tuple[dict[str, list[str]], dict[str, list[dict[str, str]]]]:
        selected = list(dict.fromkeys(job_ids))
        labels: dict[str, list[str]] = {job_id: [] for job_id in selected}
        details: dict[str, list[dict[str, str]]] = {job_id: [] for job_id in selected}
        if not selected:
            return labels, details
        with self._connect_read() as conn:
            rows = conn.execute(
                f"""
                select jl.job_id, jl.label, jl.label_id, c.name as catalog_name, c.color
                from job_labels jl
                join jobs on jobs.id=jl.job_id
                left join job_label_catalog c
                  on c.id=jl.label_id and c.workspace_id=jobs.workspace_id
                where jobs.workspace_id=%s and jl.job_id=any(%s::text[])
                  and {USER_VISIBLE_JOB_CLAUSE}
                order by jl.job_id, jl.label collate "C", jl.label_id
                """,
                (workspace_id, selected),
            ).fetchall()
        for row in rows:
            job_id = str(row["job_id"])
            text = str(row["label"])
            labels[job_id].append(text)
            if row["label_id"] is not None and row["catalog_name"] is not None:
                details[job_id].append(
                    {
                        "id": str(row["label_id"]),
                        "name": str(row["catalog_name"]),
                        "color": str(row["color"]),
                    }
                )
            else:
                details[job_id].append(
                    {"id": "", "name": text, "color": legacy_job_label_color(text)}
                )
        return (
            {job_id: sorted(values) for job_id, values in labels.items()},
            {
                job_id: sorted(values, key=lambda item: (item["name"], item["id"]))
                for job_id, values in details.items()
            },
        )
