"""Vault service: encryption round-trip, key handling, secret_ref resolution."""

from __future__ import annotations

import json
from uuid import UUID

import pytest
from cryptography.fernet import Fernet

from server.app.services.agent_service import published_agent_definitions
from server.app.services.demo_node_seed import seed_demo_workspace_node_codes
from server.app.services.instance_vault import InstanceVaultService
from server.app.services.job_intake import JobIntakeService
from server.app.services.node_secrets import node_secret_name
from server.app.services.vault import (
    VaultError,
    VaultMasterKeyMissingError,
    VaultService,
)
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.services.workspace_node_config import update_workspace_node_config
from tests.helpers import load_demo_legacy_intake_definition
from tests.helpers.node_profile import SECRET_NODE_SCHEMA, with_node_config_schema

PLAINTEXT = "s3cr3t-cms-token"


@pytest.fixture
def vault_key(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", key)
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    return key


@pytest.fixture
def vault(job_db, settings, vault_key):
    return VaultService(job_db.dsn_identity, settings.config)


def test_set_get_round_trip(vault, job_db):
    workspace = job_db.create_workspace(
        name="vault-roundtrip", workspace_id="education_video_problems_generation"
    )
    metadata = vault.set(workspace["id"], "api-token", PLAINTEXT)

    assert metadata["name"] == "api-token"
    assert metadata["created_at"]
    assert metadata["updated_at"]
    assert UUID(metadata["revision"])
    assert vault.get_revision(workspace["id"], "api-token") == metadata["revision"]
    assert vault.get(workspace["id"], "api-token") == PLAINTEXT


def test_set_overwrites_existing(vault, job_db):
    workspace = job_db.create_workspace(
        name="vault-overwrite", workspace_id="education_video_problems_generation"
    )
    vault.set(workspace["id"], "api-token", "first")
    vault.set(workspace["id"], "api-token", "second")
    assert vault.get(workspace["id"], "api-token") == "second"


def test_revision_rotates_on_every_set_and_delete_recreate_aba(vault, job_db):
    workspace = job_db.create_workspace(name="vault-revision-aba")
    first = vault.set(workspace["id"], "api-token", "same-plaintext")
    second = vault.set(workspace["id"], "api-token", "same-plaintext")
    vault.delete(workspace["id"], "api-token")
    recreated = vault.set(workspace["id"], "api-token", "same-plaintext")

    revisions = {first["revision"], second["revision"], recreated["revision"]}
    assert len(revisions) == 3
    assert vault.get_revision(workspace["id"], "api-token") == recreated["revision"]
    assert PLAINTEXT not in json.dumps([first, second, recreated])
    assert "same-plaintext" not in json.dumps([first, second, recreated])


def test_revision_lookup_is_workspace_scoped_and_needs_no_decryption(vault, job_db, monkeypatch):
    first = job_db.create_workspace(name="vault-revision-a")
    second = job_db.create_workspace(name="vault-revision-b")
    first_meta = vault.set(first["id"], "shared-name", "first-value")
    second_meta = vault.set(second["id"], "shared-name", "second-value")

    assert vault.get_revision(first["id"], "shared-name") == first_meta["revision"]
    assert vault.get_revision(second["id"], "shared-name") == second_meta["revision"]
    assert first_meta["revision"] != second_meta["revision"]
    assert vault.get_revision("missing-workspace", "shared-name") is None

    def fail_decryption(_settings):
        raise AssertionError("revision lookup must not initialize Fernet")

    monkeypatch.setattr("server.app.services.vault._fernet", fail_decryption)
    assert vault.get_revision(first["id"], "shared-name") == first_meta["revision"]


def test_get_missing_returns_none(vault, job_db):
    workspace = job_db.create_workspace(
        name="vault-missing", workspace_id="education_video_problems_generation"
    )
    assert vault.get(workspace["id"], "nope") is None


def test_list_returns_metadata_only(vault, job_db):
    workspace = job_db.create_workspace(name="vault-list")
    vault.set(workspace["id"], "b-token", "value-b")
    vault.set(workspace["id"], "a-token", "value-a")

    entries = vault.list(workspace["id"])

    assert [entry["name"] for entry in entries] == ["a-token", "b-token"]
    for entry in entries:
        assert set(entry) == {"name", "created_at", "updated_at", "revision"}
        UUID(entry["revision"])
    assert PLAINTEXT not in json.dumps(entries)
    assert "value-a" not in json.dumps(entries)


def test_delete_removes_entry(vault, job_db):
    workspace = job_db.create_workspace(name="vault-delete")
    vault.set(workspace["id"], "api-token", PLAINTEXT)
    vault.delete(workspace["id"], "api-token")
    assert vault.get(workspace["id"], "api-token") is None
    assert vault.list(workspace["id"]) == []


def test_ciphertext_is_not_plaintext(vault, job_db):
    workspace = job_db.create_workspace(name="vault-cipher")
    vault.set(workspace["id"], "api-token", PLAINTEXT)
    with job_db.connect() as conn:
        row = conn.execute(
            "select ciphertext from workspace_secrets where workspace_id=%s and name=%s",
            (workspace["id"], "api-token"),
        ).fetchone()
    assert row["ciphertext"] != PLAINTEXT
    assert PLAINTEXT not in row["ciphertext"]


def test_missing_master_key_blocks_writes_and_reads(job_db, settings, monkeypatch):
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY", raising=False)
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    vault = VaultService(job_db.dsn_identity, {})
    workspace = job_db.create_workspace(name="vault-no-key")

    with pytest.raises(VaultMasterKeyMissingError, match="AGENT_LEGION_VAULT_MASTER_KEY"):
        vault.set(workspace["id"], "api-token", PLAINTEXT)


def test_invalid_master_key_rejected(job_db, monkeypatch):
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", "not-a-fernet-key")
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    vault = VaultService(job_db.dsn_identity, {})
    with pytest.raises(VaultError, match="not a valid Fernet key"):
        vault.set("ws", "api-token", PLAINTEXT)


def test_resolve_secret_refs_replaces_ref_and_passes_plaintext(vault, job_db):
    workspace = job_db.create_workspace(name="vault-resolve")
    name = node_secret_name("education_video_problems_generation", "fetch_items", "token")
    vault.set(workspace["id"], name, PLAINTEXT)

    resolved = vault.resolve_secret_refs(
        {"token": {"secret_ref": name}, "legacy": "legacy-plain", "api_url": "http://x"},
        workspace["id"],
    )

    assert resolved["token"] == PLAINTEXT
    assert resolved["legacy"] == "legacy-plain"
    assert resolved["api_url"] == "http://x"


def test_resolve_secret_refs_missing_entry_raises(vault, job_db):
    workspace = job_db.create_workspace(name="vault-resolve-missing")
    with pytest.raises(VaultError, match="not found"):
        vault.resolve_secret_refs({"token": {"secret_ref": "gone"}}, workspace["id"])


def test_resolve_secret_refs_without_master_key_raises(job_db, monkeypatch):
    # Key removed after the secret was written: resolution must fail loudly.
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    workspace = job_db.create_workspace(name="vault-no-key-resolve")
    VaultService(job_db.dsn_identity, {}).set(workspace["id"], "api-token", PLAINTEXT)
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY", raising=False)

    with pytest.raises(VaultMasterKeyMissingError):
        VaultService(job_db.dsn_identity, {}).resolve_secret_refs(
            {"token": {"secret_ref": "api-token"}}, workspace["id"]
        )


def test_intake_freeze_stores_secret_ref_not_plaintext(vault, job_db, settings):
    workspace = job_db.create_workspace(
        "vault-freeze", workspace_id="education_video_problems_generation"
    )
    seed_demo_workspace_node_codes(settings, workspace["id"])
    # The demo workflow no longer declares intake modes (#154); this test
    # exercises the job-batches intake freeze, so seed the legacy variant.
    # The demo nodes declare no secret fields; give write_script a secret
    # field on the node itself (#935: self-contained profile) so the intake
    # freeze chain still has a schema-declared node secret to divert into
    # the vault. ensure_active_revision seeds the demo agents (v46).
    definition = with_node_config_schema(
        load_demo_legacy_intake_definition(), "write_script", SECRET_NODE_SCHEMA
    )
    WorkflowRevisionService(job_db).ensure_active_revision(workspace["id"], definition)
    update_workspace_node_config(
        job_db,
        settings,
        published_agent_definitions(settings.database_url, workspace["id"]),
        job_db.get_workspace(workspace["id"]),
        {
            "nodeConfig": {
                "write_script": {
                    "token": PLAINTEXT,
                    "api_url": "http://cms.example.com/question/detail",
                }
            }
        },
    )
    service = JobIntakeService(job_db, settings)

    result = service.create_batch(
        workspace["id"],
        {
            "workflow_key": "education_video_problems_generation",
            "source_kind": "direct_ids",
            "entity": "question",
            "knowledge_point_ids": ["Q1"],
        },
    )

    batch = job_db.get_run(str(result["batch"]["id"]))
    assert batch is not None
    # The freeze now lives on the job row (RUN-FREEZE-001): secret_ref only.
    job_row = job_db.get_job(str(result["jobs"][0]["id"]))
    payload_text = str(job_row["frozen_config_json"])
    payload = json.loads(payload_text)
    frozen = payload["write_script"]
    name = node_secret_name("education_video_problems_generation", "write_script", "token")
    assert frozen["token"] == {"secret_ref": name}
    assert frozen["api_url"] == "http://cms.example.com/question/detail"
    assert PLAINTEXT not in payload_text
    assert vault.get(workspace["id"], name) == PLAINTEXT


def test_workspace_versioned_resolution_reuses_complete_pair_during_rotation(
    vault, job_db, monkeypatch
):
    workspace = job_db.create_workspace(name="vault-versioned-rotation")
    original_shared = vault.set(workspace["id"], "shared", "shared-old")
    original_other = vault.set(workspace["id"], "other", "other-value")
    original_get = vault.get_versioned
    reads = []

    def rotate_after_first_read(workspace_id, name):
        reads.append(name)
        secret = original_get(workspace_id, name)
        if name == "shared" and reads.count(name) == 1:
            vault.set(workspace_id, name, "shared-new")
        return secret

    monkeypatch.setattr(vault, "get_versioned", rotate_after_first_read)
    resolved = vault.resolve_secret_refs_versioned(
        {
            "first": {"secret_ref": "shared"},
            "other": {"secret_ref": "other"},
            "second": {"secret_ref": "shared"},
        },
        workspace["id"],
    )

    assert reads == ["shared", "other"]
    assert resolved.values == {
        "first": "shared-old",
        "other": "other-value",
        "second": "shared-old",
    }
    assert resolved.revisions == {
        "shared": original_shared["revision"],
        "other": original_other["revision"],
    }
    assert vault.get(workspace["id"], "shared") == "shared-new"


def test_instance_versioned_resolution_reuses_complete_pair_during_rotation(
    job_db, settings, vault_key, monkeypatch
):
    vault = InstanceVaultService(job_db.dsn_identity, settings.config)
    original_shared = vault.set("shared", "shared-old")
    original_other = vault.set("other", "other-value")
    original_get = vault.get_versioned
    reads = []

    def rotate_after_first_read(name):
        reads.append(name)
        secret = original_get(name)
        if name == "shared" and reads.count(name) == 1:
            vault.set(name, "shared-new")
        return secret

    monkeypatch.setattr(vault, "get_versioned", rotate_after_first_read)
    resolved = vault.resolve_secret_refs_versioned(
        {
            "first": {"secret_ref": "shared"},
            "other": {"secret_ref": "other"},
            "second": {"secret_ref": "shared"},
        }
    )

    assert reads == ["shared", "other"]
    assert resolved.values == {
        "first": "shared-old",
        "other": "other-value",
        "second": "shared-old",
    }
    assert resolved.revisions == {
        "shared": original_shared,
        "other": original_other,
    }
    assert vault.get("shared") == "shared-new"
