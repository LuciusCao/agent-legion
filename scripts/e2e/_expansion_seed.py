"""Real-API seed for the isolated artifact-handoff acceptance environment."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import requests
import yaml

SOURCE_ID = "handoff_source"
TARGET_ID = "handoff_target"


class AcceptanceApi:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({"x-agent-legion-request": "1"})

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self.session.request(method, f"{self.base_url}{path}", timeout=30, **kwargs)
        if not response.ok:
            raise RuntimeError(
                f"{method} {path} failed ({response.status_code}): {response.text[:1000]}"
            )
        return response.json() if response.content else {}

    def get(self, path: str) -> Any:
        return self.request("GET", path)

    def post(self, path: str, payload: Any = None) -> Any:
        return self.request("POST", path, json=payload)

    def put(self, path: str, payload: Any) -> Any:
        return self.request("PUT", path, json=payload)


def _example(root: Path, name: str) -> str:
    return (root / "examples" / "artifact-handoff" / name).read_text(encoding="utf-8")


def _publish(api: AcceptanceApi, root: Path, workspace_id: str, kind: str) -> None:
    definition = yaml.safe_load(_example(root, f"{kind}-workflow.yaml"))
    definition["key"] = workspace_id
    definition["label"] = f"Artifact handoff {kind}"
    code_by_node = (
        {"produce": _example(root, "produce.py")}
        if kind == "source"
        else {
            "prepare": _example(root, "prepare.py"),
            "consume": _example(root, "consume.py"),
        }
    )
    for node_key, code in code_by_node.items():
        draft = api.put(
            f"/api/workspaces/{workspace_id}/nodes/{node_key}/code",
            {"code": code, "change_note": f"Publish {node_key} acceptance example"},
        )
        api.post(
            f"/api/workspaces/{workspace_id}/nodes/{node_key}/code/publish",
            {"expected_hash": draft["code_hash"]},
        )
    result = api.post(
        f"/api/workspaces/{workspace_id}/workflow-drafts/publish",
        {"definition_yaml": yaml.safe_dump(definition, sort_keys=False)},
    )
    if not result.get("valid"):
        raise RuntimeError(f"Example workflow is invalid: {result.get('errors')}")


def _wait_for(api: AcceptanceApi, path: str, predicate: Any, timeout: float = 120.0) -> Any:
    deadline = time.monotonic() + timeout
    latest = None
    while time.monotonic() < deadline:
        latest = api.get(path)
        if predicate(latest):
            return latest
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for {path}: {latest}")


def _bootstrap(api: AcceptanceApi, username: str, password: str) -> None:
    status = api.get("/api/auth/bootstrap")
    if status.get("available"):
        api.post(
            "/api/auth/bootstrap",
            {"username": username, "password": password, "display_name": "Acceptance Admin"},
        )
    else:
        api.post("/api/auth/login", {"username": username, "password": password})


def seed_expansion_environment(
    root: Path,
    base_url: str,
    *,
    admin_username: str,
    admin_password: str,
    viewer_username: str,
    viewer_password: str,
) -> dict[str, Any]:
    api = AcceptanceApi(base_url)
    _bootstrap(api, admin_username, admin_password)
    for workspace_id, name in ((SOURCE_ID, "验收来源"), (TARGET_ID, "验收目标")):
        api.post("/api/workspaces", {"id": workspace_id, "name": name})
    _publish(api, root, SOURCE_ID, "source")
    _publish(api, root, TARGET_ID, "target")
    for workspace_id in (SOURCE_ID, TARGET_ID):
        api.post(f"/api/worker/resume?workspace_id={workspace_id}")

    source_jobs = []
    for filename, content in (
        ("alpha.txt", "Alpha source bytes\n"),
        ("beta.txt", "Beta source bytes\n"),
    ):
        run = api.post(
            f"/api/workspaces/{SOURCE_ID}/runs",
            {"items": [{"type": "text", "filename": filename, "content": content}]},
        )
        source_jobs.append(run["job_ids"][0])
    for job_id in source_jobs:
        _wait_for(api, f"/api/jobs/{job_id}", lambda detail: detail["job"]["status"] == "completed")

    manifest = api.get(f"/api/workspaces/{SOURCE_ID}/release-manifest")
    api.put(
        f"/api/workspaces/{SOURCE_ID}/release-manifest",
        {
            "expected_revision": manifest["revision"],
            "artifact_names": ["source_result.json"],
        },
    )
    package = api.post(f"/api/workspaces/{SOURCE_ID}/jobs/package", {"job_ids": source_jobs})
    package_id = int(package["package_id"])
    share = api.post(
        f"/api/workspaces/{SOURCE_ID}/packages/{package_id}/shares",
        {"target_workspace_id": TARGET_ID, "idempotency_key": "acceptance-share-v1"},
    )["share"]
    share = _wait_for(
        api,
        f"/api/workspaces/{SOURCE_ID}/packages/{package_id}/shares/{share['id']}",
        lambda body: body["share"]["status"] == "ready",
    )["share"]

    materials = api.get(f"/api/workspaces/{SOURCE_ID}/materials?limit=200")["materials"]
    resource = api.post(
        f"/api/workspaces/{SOURCE_ID}/shared-resources",
        {
            "name": "验收共享规则",
            "source": {"type": "material", "id": materials[0]["id"]},
            "idempotency_key": "acceptance-resource-v1",
        },
    )["resource"]
    api.post(
        f"/api/workspaces/{SOURCE_ID}/shared-resources/{resource['id']}/shares",
        {"target_workspace_id": TARGET_ID},
    )

    accepted = api.post(
        f"/api/workspaces/{TARGET_ID}/runs",
        {
            "mode": "async",
            "items": [{"type": "material", "material_id": share["manifest_material_id"]}],
        },
    )
    run_id = accepted["run"]["id"]
    detail = _wait_for(
        api,
        f"/api/workspaces/{TARGET_ID}/runs/{run_id}",
        lambda body: body.get("batch", {}).get("status") == "awaiting_confirmation",
    )
    if int(detail["batch"]["items_total"]) != 6:
        raise RuntimeError(f"Expected 6 prepared items, got {detail['batch']['items_total']}")

    viewer = api.post(
        "/api/users",
        {
            "username": viewer_username,
            "password": viewer_password,
            "display_name": "Acceptance Viewer",
            "role": "member",
        },
    )
    for workspace_id in (SOURCE_ID, TARGET_ID):
        api.put(
            f"/api/workspaces/{workspace_id}/members",
            {"user_id": viewer["id"], "role": "viewer"},
        )
    return {
        "source_workspace_id": SOURCE_ID,
        "target_workspace_id": TARGET_ID,
        "source_job_ids": source_jobs,
        "package_id": package_id,
        "share_id": share["id"],
        "manifest_material_id": share["manifest_material_id"],
        "resource_id": resource["id"],
        "run_id": run_id,
        "items_total": detail["batch"]["items_total"],
        "viewer_user_id": viewer["id"],
    }
