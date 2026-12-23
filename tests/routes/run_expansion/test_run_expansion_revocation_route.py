from __future__ import annotations

from server.app.jobs.queries.package_share_lifecycle import PackageShareLifecycleQueries
from server.app.jobs.queries.run_expansion_batches import RunExpansionBatchQueries
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    manifest_item,
    publish_expansion_workflow,
    seed_share,
)

SOURCE = "route-race-source"
TARGET = "route-race-target"


def _revoke(job_db, package_id: int) -> None:
    admin = job_db.get_user_credentials("admin")
    queries = PackageShareLifecycleQueries(job_db)
    operation, _ = queries.create_revoke_operation(
        SOURCE,
        package_id,
        TARGET,
        expected_generation=1,
        requested_by=str(admin["id"]),
        idempotency_key="route-race-revoke",
        ttl_seconds=3600,
    )
    outcome, _ = queries.confirm_revoke(
        SOURCE,
        package_id,
        str(operation["id"]),
        expected_payload_hash=str(operation["payload_hash"]),
        expected_version=int(operation["version"]),
        confirmation_key="route-race-confirm",
        confirmer=admin,
    )
    assert outcome == "confirmed"


def test_revoke_between_preflight_and_run_id_is_bad_request_without_side_effect(
    client, monkeypatch
) -> None:
    job_db = client.app.state.job_db
    settings = client.app.state.settings
    storage = FakeObjectStorage()
    client.app.state.materials_service.storage = storage
    receipt, source_jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id=SOURCE,
        target_workspace_id=TARGET,
    )
    publish_expansion_workflow(job_db, TARGET)
    package_id = int(receipt["source_package_id"])
    original = RunExpansionBatchQueries.accepted_run_id

    def revoke_before_run_id(self, *args, **kwargs):
        _revoke(job_db, package_id)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(RunExpansionBatchQueries, "accepted_run_id", revoke_before_run_id)

    response = client.post(
        f"/api/workspaces/{TARGET}/runs",
        json={"items": [manifest_item(receipt, source_jobs)]},
    )

    assert response.status_code == 400, response.text
    assert "revoked or unavailable" in response.json()["detail"]
    with job_db.read() as conn:
        runs = conn.execute(
            "select count(*) as n from runs where workspace_id=%s", (TARGET,)
        ).fetchone()
        batches = conn.execute(
            "select count(*) as n from run_batches where workspace_id=%s", (TARGET,)
        ).fetchone()
    assert runs["n"] == 0
    assert batches["n"] == 0
