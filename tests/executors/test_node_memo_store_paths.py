from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from server.app.agent_broker.claim_batch import claim_batch
from server.app.jobs import JobQueries
from server.app.services.connections import ConnectionService
from tests.executors.node_memo_connection_helpers import (
    _local_case,
    _register_worker,
    _remote_case,
    _remote_request,
    _seed_workspace,
)
from tests.executors.node_memo_store_helpers import MemoCase, _counts, _execute, _finish


@pytest.fixture(autouse=True)
def vault_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())


def _case(job_db: JobQueries, tmp_path: Path, route: str, workspace_id: str, code: str) -> MemoCase:
    _seed_workspace(job_db, workspace_id)
    if route == "local":
        return _local_case(job_db, tmp_path, workspace_id, code, f"job-{workspace_id}")
    _register_worker(job_db)
    broker, _ = _remote_request(job_db, tmp_path, workspace_id, code, f"job-{workspace_id}")
    if route == "single":
        claim = broker.claim("worker")
        assert claim is not None
    else:
        claims = claim_batch(broker, "worker", None, None, limit=1)
        assert len(claims) == 1
        claim = claims[0]
    return _remote_case(broker, tmp_path, claim, code)


@pytest.mark.parametrize("route", ["local", "single", "batch"])
@pytest.mark.parametrize(
    ("expression", "observation"),
    [
        (
            "ctx.config.get('connection_config').get('client_params')",
            "params['stored']",
        ),
        (
            "runtime.get('node_config').get('connection_config').get('client_params')",
            "json.dumps(params)",
        ),
        (
            "ctx.config.get('connection_config')['client_params']",
            "params['stored']",
        ),
        (
            "runtime['node_config'].get('connection_config')['client_params']",
            "json.dumps(params)",
        ),
    ],
    ids=["ctx-get-get", "runtime-get-get", "ctx-get-subscript", "runtime-get-subscript"],
)
def test_mixed_client_params_aliases_never_store(
    job_db: JobQueries,
    tmp_path: Path,
    route: str,
    expression: str,
    observation: str,
) -> None:
    path_id = hashlib.sha256(expression.encode()).hexdigest()[:12]
    workspace_id = f"memo-path-{route}-{path_id}"
    code = (
        "import json\n"
        "def run(ctx):\n"
        f"    params = {expression}\n"
        f"    return ctx.artifacts.write_text('out.json', {observation})\n"
    )
    case = _case(job_db, tmp_path, route, workspace_id, code)
    payload = _execute(case, tmp_path, code)
    if observation == "params['stored']":
        assert payload == b"value"
    else:
        assert json.loads(payload) == {"stored": "value"}

    _finish(case, payload)

    assert _counts(case) == (0, 0)


@pytest.mark.parametrize(
    ("field", "expression"),
    [
        ("base_url", "ctx.config.get('connection_config').get('base_url')"),
        ("base_url", "runtime.get('node_config').get('connection_config')['base_url']"),
        ("base_url", "ctx.service_config('cms').get('base_url')"),
        ("app_id", "ctx.config.get('connection_config')['app_id']"),
        ("login_url", "runtime['node_config'].get('connection_config').get('login_url')"),
        ("auth_url", "ctx.service_config('cms')['auth_url']"),
        ("token_url", "ctx.config['connection_config'].get('token_url')"),
    ],
)
def test_mixed_public_string_fields_store_complete_result(
    job_db: JobQueries, tmp_path: Path, field: str, expression: str
) -> None:
    path_id = hashlib.sha256(expression.encode()).hexdigest()[:12]
    workspace_id = f"memo-path-public-{field}-{path_id}"
    code = f"def run(ctx):\n    return ctx.artifacts.write_text('out.json', {expression})\n"
    _seed_workspace(job_db, workspace_id)
    expected = f"https://service.invalid/{field}"
    ConnectionService(job_db, {}).update("cms", config={field: expected})
    case = _local_case(job_db, tmp_path, workspace_id, code, f"job-{workspace_id}")
    payload = _execute(case, tmp_path, code)
    assert payload == expected.encode()

    _finish(case, payload)

    assert _counts(case) == (1, 1)
