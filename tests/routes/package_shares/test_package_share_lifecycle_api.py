from __future__ import annotations

import json

import pytest

from server.app.auth import scoped_tokens
from server.app.jobs.queries.package_share_lifecycle import PackageShareLifecycleQueries
from server.app.services.job_errors import ForbiddenError, NotFoundError
from tests.fakes.storage import FakeObjectStorage
from tests.routes.package_shares.helpers import ready_api_package as _ready_package
from tests.routes.package_shares.helpers import share_url as _share_url
from tests.routes.shared_resources.helpers import create_user
from tests.services.package_shares.helpers import SOURCE_WS, TARGET_WS


def _shared_package(client, key: str = "lifecycle-api-share"):
    package_id = _ready_package(client, FakeObjectStorage())
    response = client.post(
        _share_url(package_id),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": key},
    )
    assert response.status_code == 200, response.text
    return package_id, response.json()["share"]


def _target(job_db, package_id: int):
    with job_db.read() as conn:
        row = conn.execute(
            "select * from package_share_targets where source_package_id=%s", (package_id,)
        ).fetchone()
    assert row is not None
    return dict(row)


def _operation_url(package_id: int, target_workspace_id: str = TARGET_WS) -> str:
    return (
        f"/api/workspaces/{SOURCE_WS}/packages/{package_id}/share-targets/"
        f"{target_workspace_id}/revoke-operations"
    )


def _create_operation(client, package_id: int, key: str = "revoke-operation", **overrides):
    body = {"expected_generation": 1, "idempotency_key": key, "ttl_seconds": 3600}
    body.update(overrides)
    return client.post(_operation_url(package_id), json=body)


def _confirm(client, package_id: int, operation: dict, key: str = "confirm-revoke", **overrides):
    body = {
        "expected_payload_hash": operation["payload_hash"],
        "expected_version": operation["version"],
        "confirmation_key": key,
    }
    body.update(overrides)
    return client.post(
        f"/api/workspaces/{SOURCE_WS}/packages/{package_id}/"
        f"share-target-operations/{operation['id']}/confirm",
        json=body,
    )


def _assert_authorization(job_db, package_id: int, status: str, generation: int) -> None:
    target = _target(job_db, package_id)
    assert (target["status"], target["generation"]) == (status, generation)


def test_target_management_is_sanitized_and_membership_scoped(client) -> None:
    package_id, receipt = _shared_package(client)
    response = client.get(f"/api/workspaces/{SOURCE_WS}/packages/{package_id}/share-targets")

    assert response.status_code == 200, response.text
    target = response.json()["targets"][0]
    assert target["target_workspace_id"] == TARGET_WS
    assert target["status"] == "active"
    assert target["generation"] == 1
    assert target["latest_available"] is True
    assert target["latest_share_id"] == receipt["id"]
    assert target["latest_share_status"] == "ready"
    assert target["latest_share_generation"] == 1
    serialized = json.dumps(response.json())
    for forbidden in ("storage_key", "source_job", "physical", "etag", "other_targets"):
        assert forbidden not in serialized

    viewer, _ = create_user(client, "lifecycle-target-viewer", {SOURCE_WS: "viewer"})
    outsider, _ = create_user(client, "lifecycle-target-outsider", {TARGET_WS: "editor"})
    url = f"/api/workspaces/{SOURCE_WS}/packages/{package_id}/share-targets"
    assert viewer.get(url).status_code == 200
    assert outsider.get(url).status_code == 404
    assert (
        outsider.post(
            _operation_url(package_id),
            json={"expected_generation": 1, "idempotency_key": "outsider-revoke"},
        ).status_code
        == 404
    )


def test_malformed_lifecycle_ids_hide_backend_details(client) -> None:
    package_id, _receipt = _shared_package(client)
    bad_target = _operation_url(package_id).replace(TARGET_WS, "bad%00target")
    assert (
        client.post(
            bad_target,
            json={"expected_generation": 1, "idempotency_key": "malformed-target"},
        ).status_code
        == 404
    )
    base = (
        f"/api/workspaces/{SOURCE_WS}/packages/{package_id}/share-target-operations/bad%00operation"
    )
    assert client.get(base).status_code == 404
    assert (
        client.post(
            f"{base}/confirm",
            json={
                "expected_payload_hash": "0" * 64,
                "expected_version": 1,
                "confirmation_key": "malformed-operation",
            },
        ).status_code
        == 404
    )


def test_revoke_full_session_csrf_scope_role_recheck_and_idempotent_receipt(client, job_db) -> None:
    package_id, receipt = _shared_package(client)
    editor, editor_id = create_user(client, "lifecycle-revoke-editor", {SOURCE_WS: "editor"})
    viewer, _ = create_user(client, "lifecycle-revoke-viewer", {SOURCE_WS: "viewer"})
    assert (
        viewer.post(
            _operation_url(package_id),
            json={"expected_generation": 1, "idempotency_key": "viewer-revoke"},
        ).status_code
        == 403
    )
    admin_id = str(job_db.get_user_credentials("admin")["id"])
    scoped = client.__class__(client.app)
    scoped.headers["authorization"] = f"Bearer {scoped_tokens.mint_scoped_token(job_db, admin_id)}"
    assert (
        scoped.post(
            _operation_url(package_id),
            json={"expected_generation": 1, "idempotency_key": "scoped-revoke"},
        ).status_code
        == 403
    )

    created = _create_operation(editor, package_id)
    assert created.status_code == 200, created.text
    operation = created.json()["operation"]
    assert operation["status"] == "pending"
    assert operation["expected_generation"] == 1
    assert operation["result"] is None
    _assert_authorization(job_db, package_id, "active", 1)
    assert _create_operation(editor, package_id).json() == created.json()
    changed = _create_operation(editor, package_id, expected_generation=2)
    assert changed.status_code == 409
    _assert_authorization(job_db, package_id, "active", 1)

    editor.headers.pop("x-agent-legion-request")
    assert _confirm(editor, package_id, operation).status_code == 403
    editor.headers["x-agent-legion-request"] = "1"
    job_db.upsert_workspace_member(SOURCE_WS, editor_id, "viewer")
    assert _confirm(editor, package_id, operation).status_code == 403
    job_db.delete_workspace_member(SOURCE_WS, editor_id)
    assert _confirm(editor, package_id, operation).status_code == 404
    _assert_authorization(job_db, package_id, "active", 1)
    job_db.upsert_workspace_member(SOURCE_WS, editor_id, "editor")

    wrong_hash = _confirm(editor, package_id, operation, expected_payload_hash="0" * 64)
    wrong_version = _confirm(editor, package_id, operation, expected_version=99)
    assert wrong_hash.status_code == wrong_version.status_code == 409
    _assert_authorization(job_db, package_id, "active", 1)
    confirmed = _confirm(editor, package_id, operation)
    assert confirmed.status_code == 200, confirmed.text
    receipt_operation = confirmed.json()["operation"]
    assert receipt_operation["status"] == "confirmed"
    assert receipt_operation["confirmation_key"] == "confirm-revoke"
    assert receipt_operation["result"]["changed"] is True
    assert receipt_operation["result"]["generation"] == 2
    assert receipt_operation["result"]["revoked_by"] == f"user:{editor_id}"
    _assert_authorization(job_db, package_id, "revoked", 2)
    with job_db.read() as conn:
        share = conn.execute(
            "select status from package_shares where id=%s", (receipt["id"],)
        ).fetchone()
    assert share["status"] == "ready"

    replay = _confirm(editor, package_id, operation)
    assert replay.status_code == 200
    assert replay.json() == confirmed.json()
    assert _confirm(editor, package_id, operation, key="different-key").status_code == 409
    _assert_authorization(job_db, package_id, "revoked", 2)
    fetched = editor.get(
        f"/api/workspaces/{SOURCE_WS}/packages/{package_id}/"
        f"share-target-operations/{operation['id']}"
    )
    assert fetched.status_code == 200
    assert fetched.json()["operation"]["confirmation_key"] is None
    foreign = client.get(
        f"/api/workspaces/{SOURCE_WS}/packages/{package_id + 1000}/"
        f"share-target-operations/{operation['id']}"
    )
    assert foreign.status_code == 404


@pytest.mark.parametrize("role", ["editor", "admin"])
def test_disabled_user_cannot_confirm_revoke_without_side_effect(client, job_db, role) -> None:
    package_id, _receipt = _shared_package(client)
    user = job_db.create_user(
        f"disabled-revoke-{role}", role="admin" if role == "admin" else "member"
    )
    job_db.upsert_workspace_member(SOURCE_WS, str(user["id"]), "editor")
    queries = PackageShareLifecycleQueries(job_db)
    operation, _ = queries.create_revoke_operation(
        SOURCE_WS,
        package_id,
        TARGET_WS,
        expected_generation=1,
        requested_by=str(user["id"]),
        idempotency_key=f"disabled-{role}",
        ttl_seconds=3600,
    )
    job_db.update_user(str(user["id"]), disabled=True)

    with pytest.raises(ForbiddenError, match="disabled"):
        queries.confirm_revoke(
            SOURCE_WS,
            package_id,
            str(operation["id"]),
            expected_payload_hash=str(operation["payload_hash"]),
            expected_version=int(operation["version"]),
            confirmation_key=f"disabled-{role}-confirm",
            confirmer=user,
        )

    _assert_authorization(job_db, package_id, "active", 1)
    with job_db.read() as conn:
        current = conn.execute(
            "select status, version, confirmed_by, result_json from package_share_lifecycle_operations"
            " where id=%s",
            (operation["id"],),
        ).fetchone()
    assert current["status"] == "pending"
    assert current["version"] == 1
    assert current["confirmed_by"] == ""
    assert current["result_json"] == "{}"

    job_db.update_user(str(user["id"]), disabled=False)
    outcome, receipt = queries.confirm_revoke(
        SOURCE_WS,
        package_id,
        str(operation["id"]),
        expected_payload_hash=str(operation["payload_hash"]),
        expected_version=int(operation["version"]),
        confirmation_key=f"disabled-{role}-confirm",
        confirmer=user,
    )
    assert outcome == "confirmed"
    assert receipt["status"] == "confirmed"


def test_missing_user_cannot_confirm_revoke_without_side_effect(client, job_db) -> None:
    package_id, _receipt = _shared_package(client)
    user = job_db.create_user("missing-revoke-user")
    job_db.upsert_workspace_member(SOURCE_WS, str(user["id"]), "editor")
    queries = PackageShareLifecycleQueries(job_db)
    operation, _ = queries.create_revoke_operation(
        SOURCE_WS,
        package_id,
        TARGET_WS,
        expected_generation=1,
        requested_by=str(user["id"]),
        idempotency_key="missing-user",
        ttl_seconds=3600,
    )
    with job_db.write() as conn:
        conn.execute("delete from users where id=%s", (user["id"],))

    with pytest.raises(NotFoundError):
        queries.confirm_revoke(
            SOURCE_WS,
            package_id,
            str(operation["id"]),
            expected_payload_hash=str(operation["payload_hash"]),
            expected_version=int(operation["version"]),
            confirmation_key="missing-user-confirm",
            confirmer=user,
        )

    _assert_authorization(job_db, package_id, "active", 1)


def test_ttl_and_generation_conflicts_have_no_authorization_side_effect(client, job_db) -> None:
    package_id, _receipt = _shared_package(client)
    from server.app.jobs.queries.package_share_lifecycle import PackageShareLifecycleQueries

    admin_id = str(job_db.get_user_credentials("admin")["id"])
    expired, _ = PackageShareLifecycleQueries(job_db).create_revoke_operation(
        SOURCE_WS,
        package_id,
        TARGET_WS,
        expected_generation=1,
        requested_by=admin_id,
        idempotency_key="expired-operation",
        ttl_seconds=-1,
    )
    operation = {
        "id": expired["id"],
        "payload_hash": expired["payload_hash"],
        "version": expired["version"],
    }
    assert _confirm(client, package_id, operation).status_code == 409
    _assert_authorization(job_db, package_id, "active", 1)
    replay = _create_operation(client, package_id, key="expired-operation")
    assert replay.status_code == 200
    assert replay.json()["operation"]["status"] == "expired"
    assert replay.json()["operation"]["id"] == operation["id"]

    first = _create_operation(client, package_id, key="first-revoke").json()["operation"]
    second = _create_operation(client, package_id, key="second-revoke").json()["operation"]
    assert _confirm(client, package_id, first, key="confirm-first").status_code == 200
    _assert_authorization(job_db, package_id, "revoked", 2)
    stale = _confirm(client, package_id, second, key="confirm-stale")
    assert stale.status_code == 409
    _assert_authorization(job_db, package_id, "revoked", 2)
    with job_db.read() as conn:
        current = conn.execute(
            "select status, version, confirmed_by from package_share_lifecycle_operations where id=%s",
            (second["id"],),
        ).fetchone()
    assert current["status"] == "pending"
    assert current["version"] == 1
    assert current["confirmed_by"] == ""


def test_explicit_new_share_advances_target_but_old_replays_never_reactivate(
    client, job_db
) -> None:
    package_id, first = _shared_package(client, key="original-share")
    operation = _create_operation(client, package_id).json()["operation"]
    confirmed = _confirm(client, package_id, operation)
    assert confirmed.status_code == 200
    _assert_authorization(job_db, package_id, "revoked", 2)

    same_key = client.post(
        _share_url(package_id),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": "original-share"},
    )
    assert same_key.status_code == 200
    assert same_key.json()["share"]["id"] == first["id"]
    _assert_authorization(job_db, package_id, "revoked", 2)

    explicit = client.post(
        _share_url(package_id),
        json={"target_workspace_id": TARGET_WS, "idempotency_key": "explicit-new-share"},
    )
    assert explicit.status_code == 200, explicit.text
    assert explicit.json()["share"]["id"] != first["id"]
    _assert_authorization(job_db, package_id, "active", 3)
    old_receipt = _confirm(client, package_id, operation)
    assert old_receipt.status_code == 200
    assert old_receipt.json()["operation"]["result"]["generation"] == 2
    _assert_authorization(job_db, package_id, "active", 3)

    second_operation = _create_operation(
        client, package_id, key="second-generation-revoke", expected_generation=3
    ).json()["operation"]
    assert _confirm(client, package_id, second_operation, key="confirm-second").status_code == 200
    _assert_authorization(job_db, package_id, "revoked", 4)
    for key in ("original-share", "explicit-new-share"):
        replay = client.post(
            _share_url(package_id),
            json={"target_workspace_id": TARGET_WS, "idempotency_key": key},
        )
        assert replay.status_code == 200
        _assert_authorization(job_db, package_id, "revoked", 4)
