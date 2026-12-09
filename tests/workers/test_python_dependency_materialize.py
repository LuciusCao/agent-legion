from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.app.workflows.shared_resource_runtime import materialize_resource_pins
from shared.code_sandbox import build_sandbox_argv, child_env
from shared.material_bundle import bundle_address
from shared.material_cache import MaterializeError
from shared.python_dependencies import (
    python_dependency_cache_address,
    python_dependency_roots,
)
from shared.resource_manifest import resource_manifest_hash
from tests.fakes.storage import FakeObjectStorage
from tests.helpers.shared_resource_manifest import (
    attach_manifest_payloads as _with_payloads,
)
from tests.helpers.shared_resource_manifest import install_manifest_downloads as _install_downloads
from tests.helpers.shared_resource_manifest import manifest_for_resources as _manifest
from tests.helpers.shared_resource_manifest import objects_for_manifest as _objects
from worker.resource_fetch import materialize_claim_shared_resources

pytestmark = pytest.mark.no_db


def _python_manifest():
    resources = {
        "rules": [
            (
                "python/tiny_lib/__init__.py",
                b"from tiny_dep import VALUE\n",
                "text/x-python",
            ),
            ("python/tiny_dep.py", b"VALUE = 42\n", "text/x-python"),
            ("README.md", b"data\n", "text/plain"),
        ]
    }
    manifest = _with_payloads(_manifest(resources), resources)
    dependency = {"root": "python", "imports": ["tiny_dep", "tiny_lib"]}
    manifest["runtime_context"]["shared_resources"]["pins"][0]["python_dependency"] = dependency
    manifest["runtime_context"]["job"]["workflow_definition_snapshot_json"] = json.dumps(
        {
            "nodes": {
                "prepare": {
                    "shared_resources": [{"resource_id": "rules", "python_dependency": dependency}]
                }
            }
        }
    )
    return manifest


def _host_pin(manifest):
    pin = manifest["runtime_context"]["shared_resources"]["pins"][0]
    result = {key: value for key, value in pin.items() if key != "files"}
    result["files"] = [
        {
            key: value
            for key, value in file.items()
            if key not in {"download_url", "expected_payload"}
        }
        | {"storage_key": f"shared-resources/{file['path']}"}
        for file in pin["files"]
    ]
    return result


def test_host_worker_dependency_cache_identity_and_roots_match(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest = _python_manifest()
    opened = _install_downloads(monkeypatch, _objects(manifest))
    worker = materialize_claim_shared_resources(manifest, tmp_path / "work" / "exec")
    pin = manifest["runtime_context"]["shared_resources"]["pins"][0]
    host_pin = _host_pin(manifest)
    source_files = {file["path"]: file for file in pin["files"]}
    storage = FakeObjectStorage(
        objects={
            file["storage_key"]: source_files[file["path"]]["expected_payload"]
            for file in host_pin["files"]
        }
    )
    host = materialize_resource_pins(
        [_host_pin(manifest)],
        tmp_path / "host-cache",
        storage,
        python_dependencies={"rules": pin["python_dependency"]},
    )

    assert len(opened) == 3
    worker_root = python_dependency_roots(worker)[0]
    host_root = python_dependency_roots(host)[0]
    assert (worker_root / "tiny_lib" / "__init__.py").read_bytes() == (
        host_root / "tiny_lib" / "__init__.py"
    ).read_bytes()
    files_address = bundle_address((file["sha256"], file["path"]) for file in pin["files"])
    expected = python_dependency_cache_address(
        pin["manifest_hash"], files_address, pin["python_dependency"]
    )
    assert Path(worker["rules"]["path"]).name == expected
    assert Path(host["rules"]["path"]).name == expected

    cached = materialize_claim_shared_resources(manifest, tmp_path / "work" / "exec")
    assert cached == worker and len(opened) == 3
    extra = Path(worker["rules"]["path"]) / "python" / "poison.py"
    extra.write_text("VALUE = 0\n", encoding="utf-8")
    with pytest.raises(MaterializeError, match="does not match its manifest"):
        materialize_claim_shared_resources(manifest, tmp_path / "work" / "exec")
    assert len(opened) == 3


def test_plain_data_resource_never_enters_pythonpath(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    resources = {"rules": [("rules.txt", b"expected", "text/plain")]}
    manifest = _with_payloads(_manifest(resources), resources)
    _install_downloads(monkeypatch, _objects(manifest))
    result = materialize_claim_shared_resources(manifest, tmp_path / "work" / "exec")
    assert "python_dependency" not in result["rules"]
    assert python_dependency_roots(result) == []


@pytest.mark.parametrize("mutation", ["missing", "changed"])
def test_dependency_descriptor_deletion_or_drift_fails_before_download(
    mutation, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest = _python_manifest()
    opened = _install_downloads(monkeypatch, _objects(manifest))
    pin = manifest["runtime_context"]["shared_resources"]["pins"][0]
    if mutation == "missing":
        pin.pop("python_dependency")
    else:
        pin["python_dependency"] = {"root": ".", "imports": ["tiny_dep", "tiny_lib"]}
    with pytest.raises(MaterializeError, match="failed verification"):
        materialize_claim_shared_resources(manifest, tmp_path / "work" / "exec")
    assert opened == []


def test_sandbox_environment_and_read_roots_include_only_explicit_dependency(
    tmp_path: Path,
) -> None:
    import_root = tmp_path / "imports"
    dependency = tmp_path / "dependency"
    dependency.mkdir()
    env = child_env(import_root, python_dependency_roots=[dependency])
    python_path = env["PYTHONPATH"].split(":")
    assert python_path[:2] == [str(import_root), str(dependency)]
    assert env["PYTHONSAFEPATH"] == "1"
    assert "PYTHONSAFEPATH" not in child_env(import_root)
    argv = build_sandbox_argv(
        "velites",
        tmp_path / "job",
        [import_root],
        tmp_path / "result.json",
        sandbox_network=False,
        python_dependency_roots=[dependency],
    )
    index = argv.index(str(dependency))
    assert argv[index - 1] == "--allow-read"


def test_worker_entry_module_collision_fails_before_any_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest = _python_manifest()
    dependency = {"root": "python", "imports": ["node_code", "tiny_dep"]}
    pin = manifest["runtime_context"]["shared_resources"]["pins"][0]
    pin["python_dependency"] = dependency
    pin["files"][0]["path"] = "python/node_code.py"
    pin["files"][0]["download_url"] = "https://objects.test/rules/python/node_code.py"
    pin["manifest_hash"] = resource_manifest_hash(pin["files"])
    manifest["runtime_context"]["job"]["workflow_definition_snapshot_json"] = json.dumps(
        {
            "nodes": {
                "prepare": {
                    "shared_resources": [{"resource_id": "rules", "python_dependency": dependency}]
                }
            }
        }
    )
    execution_dir = tmp_path / "work" / "exec"
    (execution_dir / "bundle").mkdir(parents=True)
    (execution_dir / "bundle" / "node_code.py").write_text("PINNED = False\n", encoding="utf-8")
    opened = _install_downloads(monkeypatch, _objects(manifest))

    with pytest.raises((MaterializeError, ValueError), match="shadows reserved"):
        materialize_claim_shared_resources(manifest, execution_dir)
    assert opened == []


@pytest.mark.parametrize("module_name", ["__main__", "_code_node_custom"])
def test_entrypoint_module_collision_fails_before_any_download(
    module_name, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest = _python_manifest()
    dependency = {"root": "python", "imports": [module_name]}
    pin = manifest["runtime_context"]["shared_resources"]["pins"][0]
    pin["python_dependency"] = dependency
    pin["files"][0]["path"] = f"python/{module_name}.py"
    pin["files"][0]["download_url"] = f"https://objects.test/rules/python/{module_name}.py"
    pin["manifest_hash"] = resource_manifest_hash(pin["files"])
    manifest["runtime_context"]["job"]["workflow_definition_snapshot_json"] = json.dumps(
        {
            "nodes": {
                "prepare": {
                    "shared_resources": [{"resource_id": "rules", "python_dependency": dependency}]
                }
            }
        }
    )
    opened = _install_downloads(monkeypatch, _objects(manifest))

    with pytest.raises(ValueError, match="shadows reserved"):
        materialize_claim_shared_resources(manifest, tmp_path / "work" / "exec")
    assert opened == []


def test_undeclared_dependency_root_module_fails_before_any_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest = _python_manifest()
    dependency = {"root": "python", "imports": ["tiny_lib"]}
    pin = manifest["runtime_context"]["shared_resources"]["pins"][0]
    pin["python_dependency"] = dependency
    manifest["runtime_context"]["job"]["workflow_definition_snapshot_json"] = json.dumps(
        {
            "nodes": {
                "prepare": {
                    "shared_resources": [{"resource_id": "rules", "python_dependency": dependency}]
                }
            }
        }
    )
    opened = _install_downloads(monkeypatch, _objects(manifest))

    with pytest.raises(
        (MaterializeError, ValueError), match="failed verification|exposes undeclared"
    ):
        materialize_claim_shared_resources(manifest, tmp_path / "work" / "exec")
    assert opened == []


@pytest.mark.parametrize("path", ["shared-mod.py", "shared-pkg/__init__.py"])
def test_nonidentifier_dependency_entry_fails_before_any_download(
    path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest = _python_manifest()
    dependency = {"root": "python", "imports": ["tiny_lib"]}
    pin = manifest["runtime_context"]["shared_resources"]["pins"][0]
    pin["python_dependency"] = dependency
    pin["files"].append(
        {
            **pin["files"][0],
            "path": f"python/{path}",
            "download_url": f"https://objects.test/rules/python/{path}",
        }
    )
    pin["manifest_hash"] = resource_manifest_hash(pin["files"])
    manifest["runtime_context"]["job"]["workflow_definition_snapshot_json"] = json.dumps(
        {
            "nodes": {
                "prepare": {
                    "shared_resources": [{"resource_id": "rules", "python_dependency": dependency}]
                }
            }
        }
    )
    opened = _install_downloads(monkeypatch, _objects(manifest))

    with pytest.raises(
        (MaterializeError, ValueError), match="failed verification|exposes undeclared"
    ):
        materialize_claim_shared_resources(manifest, tmp_path / "work" / "exec")
    assert opened == []
