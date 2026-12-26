from __future__ import annotations

import pytest

from tests.db.node_memo import memo_testlib as seed


def test_same_fingerprint_supports_multiple_sources_and_workspace_isolation(job_db) -> None:
    with job_db.write() as conn:
        first_run, first_objects = seed.seed_source(conn, job_id="memo-job-a")
        second_run, second_objects = seed.seed_source(conn, job_id="memo-job-b")
        other_run, other_objects = seed.seed_source(
            conn, workspace_id=seed.OTHER_WS, job_id="memo-job-other"
        )
    first = job_db.create_node_memo_entry(
        **seed.entry_kwargs(first_run, first_objects, job_id="memo-job-a")
    )
    second = job_db.create_node_memo_entry(
        **seed.entry_kwargs(second_run, second_objects, job_id="memo-job-b")
    )
    other = job_db.create_node_memo_entry(
        **seed.entry_kwargs(
            other_run,
            other_objects,
            workspace_id=seed.OTHER_WS,
            job_id="memo-job-other",
        )
    )

    fingerprint_hash = first["fingerprint_hash"]
    found = job_db.list_active_node_memo_entries(seed.WS, seed.NODE_KEY, 1, fingerprint_hash)
    assert {row["id"] for row in found} == {first["id"], second["id"]}
    assert other["id"] not in {row["id"] for row in found}
    other_found = job_db.list_active_node_memo_entries(
        seed.OTHER_WS, seed.NODE_KEY, 1, fingerprint_hash
    )
    assert [row["id"] for row in other_found] == [other["id"]]
    assert job_db.get_node_memo_entry(seed.OTHER_WS, first["id"]) is None
    loaded = job_db.get_node_memo_entry(seed.WS, first["id"])
    assert loaded is not None
    assert loaded["code_hash"] == first["code_hash"]
    assert loaded["input_hash"] == first["input_hash"]
    assert loaded["effective_config_hash"] == first["effective_config_hash"]
    assert loaded["source_execution_generation"] == 0
    assert [obj["storage_key"] for obj in loaded["objects"]] == [
        obj["storage_key"] for obj in first_objects
    ]


def test_invalidate_and_evict_are_workspace_scoped_and_release_refs_once(job_db) -> None:
    with job_db.write() as conn:
        first_run, first_objects = seed.seed_source(conn, job_id="memo-job-a")
        second_run, second_objects = seed.seed_source(conn, job_id="memo-job-b")
    first = job_db.create_node_memo_entry(
        **seed.entry_kwargs(first_run, first_objects, job_id="memo-job-a")
    )
    second = job_db.create_node_memo_entry(
        **seed.entry_kwargs(second_run, second_objects, job_id="memo-job-b")
    )

    assert job_db.invalidate_node_memo_entry(seed.WS, first["id"], "source hash mismatch")
    assert not job_db.invalidate_node_memo_entry(seed.WS, first["id"])
    assert not job_db.evict_node_memo_entry(seed.OTHER_WS, second["id"])
    assert job_db.evict_node_memo_entry(seed.WS, second["id"], "manual refresh")
    assert not job_db.evict_node_memo_entry(seed.WS, second["id"])
    assert (
        job_db.list_active_node_memo_entries(seed.WS, seed.NODE_KEY, 1, first["fingerprint_hash"])
        == []
    )

    invalidated = job_db.get_node_memo_entry(seed.WS, first["id"])
    evicted = job_db.get_node_memo_entry(seed.WS, second["id"])
    assert invalidated is not None and invalidated["status"] == "invalidated"
    assert invalidated["status_reason"] == "source hash mismatch"
    assert invalidated["closed_at"] is not None
    assert all(obj["released_at"] is not None for obj in invalidated["objects"])
    assert evicted is not None and evicted["status"] == "evicted"
    assert evicted["status_reason"] == "manual refresh"
    assert all(obj["released_at"] is not None for obj in evicted["objects"])


def test_source_validation_finishes_before_any_entry_or_ref_write(job_db) -> None:
    with job_db.write() as conn:
        run_id, objects = seed.seed_source(conn, names=("a.json", "b.json"))
    kwargs = seed.entry_kwargs(run_id, objects)
    kwargs["objects"] = [dict(obj) for obj in objects]
    kwargs["objects"][1]["content_hash"] = "0" * 64

    with pytest.raises(ValueError, match="source artifact identity is stale"):
        job_db.create_node_memo_entry(**kwargs)

    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from node_memo_entries").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from node_memo_object_refs").fetchone()["n"] == 0


def test_zero_outputs_and_legacy_mutable_source_keys_fail_closed(job_db) -> None:
    with job_db.write() as conn:
        run_id, objects = seed.seed_source(conn)
    kwargs = seed.entry_kwargs(run_id, objects)
    kwargs["objects"] = []
    with pytest.raises(ValueError, match="at least one output"):
        job_db.create_node_memo_entry(**kwargs)

    kwargs = seed.entry_kwargs(run_id, objects)
    kwargs["objects"] = [dict(objects[0], storage_key=f"jobs/{seed.WS}/{seed.JOB_ID}/out.json")]
    with pytest.raises(ValueError, match="immutable keys"):
        job_db.create_node_memo_entry(**kwargs)
