from __future__ import annotations

from datetime import UTC, datetime

from server.app.services.run_service import RunService


def test_planning_and_awaiting_confirmation_remain_active_in_task_center(job_db) -> None:
    workspace = job_db.create_workspace("expansion-task-center")
    expected = []
    for index, status in enumerate(("planning", "awaiting_confirmation")):
        run = job_db.create_run(
            workspace["id"],
            "items",
            {"index": index},
            workspace_id=workspace["id"],
        )
        job_db.create_run_batch(
            run["id"],
            workspace["id"],
            {"phase": status},
            0,
            "test",
            status=status,
            planning_run_id=f"internal-planning-{index}",
        )
        expected.append(run["id"])
    internal = job_db.create_run(
        workspace["id"],
        "run_expansion_planning",
        {"internal": True},
        workspace_id=workspace["id"],
    )
    active = job_db.list_active_run_batches(workspace["id"])

    assert {row["run_id"] for row in active} == set(expected)
    assert internal["id"] not in {row["run_id"] for row in active}
    assert job_db.count_active_run_batches(workspace["id"]) == 2
    assert (
        job_db.list_ended_run_batches(
            workspace["id"], auto_archive_cutoff=datetime.now(UTC), cursor=None, limit=10
        )
        == []
    )


def _create_run_at(job_db, workspace_id, source_kind, name, created_at):
    run = job_db.create_run(
        workspace_id,
        source_kind,
        {"name": name},
        workspace_id=workspace_id,
    )
    with job_db.write() as conn:
        conn.execute("update runs set created_at=%s where id=%s", (created_at, run["id"]))
    return run


def test_run_list_visibility_filter_precedes_limit(job_db, settings) -> None:
    workspace = job_db.create_workspace("run-list-visibility")
    rows = {}
    for name, source_kind, created_at in (
        ("user-1", "items", "2024-01-01 00:00:00+00"),
        ("internal-1", "run_expansion_planning", "2024-01-02 00:00:00+00"),
        ("user-2", "items", "2024-01-03 00:00:00+00"),
        ("internal-2", "run_expansion_planning", "2024-01-04 00:00:00+00"),
        ("user-3", "items", "2024-01-05 00:00:00+00"),
        ("internal-3", "run_expansion_planning", "2024-01-06 00:00:00+00"),
        ("internal-4", "run_expansion_planning", "2024-01-07 00:00:00+00"),
    ):
        rows[name] = _create_run_at(job_db, workspace["id"], source_kind, name, created_at)
    service = RunService(job_db, settings)

    def visible_ids(limit):
        return [row["id"] for row in service.list_runs(workspace["id"], limit=limit)]

    assert visible_ids(1) == [rows["user-3"]["id"]]
    assert visible_ids(2) == [rows["user-3"]["id"], rows["user-2"]["id"]]
    assert visible_ids(3) == [rows["user-3"]["id"], rows["user-2"]["id"], rows["user-1"]["id"]]
    assert visible_ids(4) == visible_ids(3)
    assert [row["id"] for row in job_db.list_runs(workspace["id"], 7)] == visible_ids(3)
    assert [row["id"] for row in job_db.list_runs(workspace["id"], 7, include_internal=True)] == [
        rows[name]["id"]
        for name in (
            "internal-4",
            "internal-3",
            "user-3",
            "internal-2",
            "user-2",
            "internal-1",
            "user-1",
        )
    ]

    internal_only = job_db.create_workspace("run-list-internal-only")
    for index in range(2):
        _create_run_at(
            job_db,
            internal_only["id"],
            "run_expansion_planning",
            f"only-internal-{index}",
            f"2024-02-0{index + 1} 00:00:00+00",
        )
    assert service.list_runs(internal_only["id"], limit=1) == []
    assert len(job_db.list_runs(internal_only["id"], 2, include_internal=True)) == 2

    ordinary = job_db.create_workspace("run-list-ordinary")
    first = _create_run_at(job_db, ordinary["id"], "items", "ordinary-first", "2024-03-01+00")
    second = _create_run_at(job_db, ordinary["id"], "items", "ordinary-second", "2024-03-02+00")
    assert [row["id"] for row in service.list_runs(ordinary["id"], limit=2)] == [
        second["id"],
        first["id"],
    ]
