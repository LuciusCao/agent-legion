from __future__ import annotations

from datetime import UTC, datetime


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
