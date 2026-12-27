from __future__ import annotations

from pathlib import Path

import pytest

from server.app.executors.leases import ExecutorLeaseRepository
from server.app.jobs import JobQueries
from server.app.jobs.queries.job_node_memo_events import JobNodeMemoEventQueriesMixin
from server.app.jobs.queries.node_memo import NodeMemoQueriesMixin
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_rerun import JobRerunService
from tests.executors.node_memo_hit_helpers import completed_case, real_request
from tests.executors.node_memo_store_helpers import _authority, _entries, _result
from tests.fakes.storage import FakeObjectStorage


@pytest.mark.parametrize("event_store_fails", [False, True])
def test_store_failure_event_is_separate_from_real_completion(
    job_db: JobQueries,
    tmp_path: Path,
    settings,
    monkeypatch: pytest.MonkeyPatch,
    event_store_fails: bool,
) -> None:
    storage = FakeObjectStorage()
    case = completed_case(job_db, tmp_path, storage)
    old_entry = _entries(case)[0]
    service = JobRerunService(
        job_db,
        ExecutorLeaseRepository(job_db, data_dir=settings.data_dir),
        settings,
        object_store=JobArtifactObjectStore(case.job_db, storage),
    )
    assert (
        service.rerun(case.workspace_id, case.job_id, case.node.key, force_recompute=True)["status"]
        == "succeeded"
    )
    claimed = case.repo.try_claim(real_request(case, generation=1))
    assert claimed is not None
    case.claimed = claimed
    row = _authority(case, payload=b'{"output":"new-authority"}\n')
    storage.objects[row["storage_key"]] = b'{"output":"new-authority"}\n'
    original = NodeMemoQueriesMixin.create_node_memo_entry_tx

    def fail_after_insert(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("injected forced store failure")

    monkeypatch.setattr(NodeMemoQueriesMixin, "create_node_memo_entry_tx", fail_after_insert)
    if event_store_fails:

        def fail_event(conn, event):
            raise TimeoutError("injected operational event failure")

        monkeypatch.setattr(
            JobNodeMemoEventQueriesMixin,
            "record_node_memo_event_tx",
            staticmethod(fail_event),
        )

    assert case.repo.finish(claimed.lease_id, _result(case)) is True

    assert job_db.get_job_node(case.job_id, case.node.key)["status"] == "completed"
    assert storage.objects[row["storage_key"]] == b'{"output":"new-authority"}\n'
    assert [entry["id"] for entry in _entries(case)] == [old_entry["id"]]
    events = job_db.list_latest_job_node_memo_events(case.job_id)
    if event_store_fails:
        assert events == []
    else:
        assert [event["event"] for event in events] == ["memo_cache_store_failed"]
        assert events[0]["node_run_id"] == claimed.node_run_id
        assert events[0]["node_execution_started"] is True
        assert events[0]["cache_write_attempted"] is True
