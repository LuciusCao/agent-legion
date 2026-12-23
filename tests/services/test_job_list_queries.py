from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.app.jobs.queries.job_filtering import JobListFilter, filter_clauses
from server.app.jobs.queries.job_pagination import list_jobs_paginated
from server.app.routes.job_batch_filter_contracts import JobFilterPayload
from server.app.services.job_list_queries import JobListQueryService
from tests.helpers import publish_builtin_revision


def _actor(job_db) -> dict:
    existing = job_db.get_user_credentials("label-list-admin")
    if existing is None:
        existing = job_db.create_user("label-list-admin", password_hash=None, role="admin")
    return existing


def _add_labels(job_db, workspace_id: str, job_ids, label: str):
    return job_db.add_job_labels(workspace_id, job_ids, label, actor=_actor(job_db))


def _workspace(job_db, slug: str) -> str:
    workspace = job_db.create_workspace(slug)
    publish_builtin_revision(job_db, workspace["id"])
    return str(workspace["id"])


def _job(job_db, workspace_id: str, source_id: str, run_id: str = "") -> str:
    return str(
        job_db.create_job(
            workspace_id=workspace_id,
            workflow_key=workspace_id,
            source_type="question_id",
            source_id=source_id,
            run_id=run_id,
            title=source_id,
            node_keys=[],
        )["id"]
    )


def test_label_filter_uses_exists_and_keyset_pages_have_no_duplicates(job_db, settings) -> None:
    workspace_id = _workspace(job_db, "label-pages")
    ids = [_job(job_db, workspace_id, f"job-{index:02d}") for index in range(24)]
    _add_labels(job_db, workspace_id, ids, "page")
    _add_labels(job_db, workspace_id, ids[:4], "second")
    clauses, _ = filter_clauses(JobListFilter(label="page"))
    assert any("exists" in clause.lower() and "job_labels" in clause for clause in clauses)

    service = JobListQueryService(job_db, settings)
    first = service.page(workspace_id, JobListFilter(label="page"), limit=20)
    assert first["total"] == 24
    assert first["next_cursor"] is not None
    second = service.page(
        workspace_id,
        JobListFilter(label="page"),
        limit=20,
        cursor=first["next_cursor"],
    )
    assert second["total"] is None
    page_ids = [job["id"] for job in first["jobs"] + second["jobs"]]
    assert len(page_ids) == len(set(page_ids)) == 24
    assert set(page_ids) == set(ids)
    assert all(job["labels"] == sorted(job["labels"]) for job in first["jobs"])


def test_label_filter_and_facets_qualify_search_id_with_jobs(job_db, settings) -> None:
    workspace_id = _workspace(job_db, "label-search")
    first = _job(job_db, workspace_id, "needle")
    _job(job_db, workspace_id, "other")
    _add_labels(job_db, workspace_id, [first], "red")
    service = JobListQueryService(job_db, settings)
    job_filter = JobListFilter(search="needle", label="red")

    page = service.page(workspace_id, job_filter, limit=10)
    facets = service.facets(workspace_id, job_filter)

    assert page["total"] == 1
    assert [job["id"] for job in page["jobs"]] == [first]
    assert facets["total"] == 1
    assert facets["label_counts"] == {"red": 1}
    assert facets["label_colors"] == {"red": "blue"}


def test_label_facets_ignore_own_dimension_but_keep_every_other_filter(job_db, settings) -> None:
    workspace_id = _workspace(job_db, "label-facets")
    first = _job(job_db, workspace_id, "first")
    second = _job(job_db, workspace_id, "second")
    third = _job(job_db, workspace_id, "third")
    job_db.update_job_status(second, "running")
    _add_labels(job_db, workspace_id, [first], "red")
    _add_labels(job_db, workspace_id, [first], "blue")
    _add_labels(job_db, workspace_id, [second], "red")
    _add_labels(job_db, workspace_id, [third], "blue")

    other_workspace = _workspace(job_db, "label-facets-other")
    other = _job(job_db, other_workspace, "other")
    _add_labels(job_db, other_workspace, [other], "blue")
    run = job_db.create_run(
        workspace_id,
        "run_expansion_planning",
        {"case": "label-facets"},
        workspace_id=workspace_id,
    )
    internal = _job(job_db, workspace_id, "internal", str(run["id"]))
    with job_db.write() as conn:
        conn.execute("insert into job_labels(job_id, label) values (%s, 'blue')", (internal,))

    facets = JobListQueryService(job_db, settings).facets(
        workspace_id, JobListFilter(label="red", status="pending")
    )
    assert facets["total"] == 1
    assert facets["label_counts"] == {"red": 1, "blue": 2}
    assert facets["label_colors"] == {"red": "blue", "blue": "purple"}
    assert facets["status_counts"] == {"pending": 1, "running": 1}
    assert (
        JobListQueryService(job_db, settings).facets(workspace_id, JobListFilter(label="Red"))[
            "total"
        ]
        == 0
    )


def test_shared_batch_filter_payload_retains_label(job_db) -> None:
    workspace_id = _workspace(job_db, "label-shared-filter")
    red = _job(job_db, workspace_id, "red")
    blue = _job(job_db, workspace_id, "blue")
    _add_labels(job_db, workspace_id, [red], "red")
    _add_labels(job_db, workspace_id, [blue], "blue")

    payload = JobFilterPayload(label="red")
    selected, next_cursor = list_jobs_paginated(
        job_db, workspace_id, 20, filter=payload.to_filter()
    )
    assert [job["id"] for job in selected] == [red]
    assert next_cursor is None


@pytest.mark.parametrize("label", ["", "bad\x00label", "bad\nlabel", "bad\u0085label", "x" * 81])
def test_shared_batch_filter_rejects_invalid_label(label: str) -> None:
    with pytest.raises(ValidationError):
        JobFilterPayload(label=label)
