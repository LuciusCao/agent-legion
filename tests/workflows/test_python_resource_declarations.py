from __future__ import annotations

import hashlib
import json

import pytest
import yaml

from server.app.agent_broker import code_eligibility
from server.app.services.workflow_revision_format import (
    definition_to_yaml,
    serialize_definition,
    workflow_definition_to_response_payload,
)
from server.app.workflows.definition import (
    WorkflowDefinitionError,
    workflow_definition_from_dict,
    workflow_definition_from_mapping,
)
from server.app.workflows.python_resource_declarations import (
    declarations_for,
    declared_python_dependencies,
    dependency_eligibility_identity,
)
from server.app.workflows.shared_resource_upgrade import declarations_from_snapshot
from server.app.workflows.shared_resources import make_resource_freeze
from shared.import_roots import import_root_module_names
from shared.python_dependencies import (
    normalize_python_dependency,
    reserved_top_level_imports,
    validate_python_dependency_files,
)
from shared.resource_manifest import (
    claim_python_dependencies,
    claim_resource_ids,
    resource_manifest_hash,
)

pytestmark = pytest.mark.no_db


def _dependency(root: str = "python", imports: list[str] | None = None) -> dict:
    return {"root": root, "imports": imports or ["tiny_lib", "tiny_dep"]}


def _definition(entries: list) -> object:
    return workflow_definition_from_mapping(
        {
            "key": "ws",
            "label": "Workspace",
            "nodes": {
                "draft": {"type": "code", "capability": "draft", "shared_resources": entries}
            },
        }
    )


def _pin(manifest_hash: str = "") -> dict:
    payloads = {
        "python/tiny_lib/__init__.py": b"from tiny_dep import value\n",
        "python/tiny_dep.py": b"value = 42\n",
    }
    files = [
        {
            "path": path,
            "sha256": hashlib.sha256(payload).hexdigest(),
            "size_bytes": len(payload),
            "content_type": "text/x-python",
        }
        for path, payload in payloads.items()
    ]
    return {
        "resource_id": "resource-1",
        "version_id": "version-row-1",
        "version": 1,
        "manifest_hash": manifest_hash or resource_manifest_hash(files),
        "binding_revision": 1,
        "files": files,
    }


def test_python_declaration_round_trip_preserves_data_entries_and_has_no_version() -> None:
    entries = [
        {
            "resource_id": "resource-1",
            "python_dependency": _dependency(imports=["tiny_dep", "tiny_lib"]),
        },
        "data-resource",
    ]
    definition = _definition(entries)
    node = definition.nodes["draft"]
    assert node.shared_resources == ("resource-1", "data-resource")
    assert node.python_dependencies[0].imports == ("tiny_dep", "tiny_lib")

    serialized = json.loads(serialize_definition(definition))
    assert serialized["nodes"]["draft"]["shared_resources"] == [
        {
            "resource_id": "resource-1",
            "python_dependency": {
                "root": "python",
                "imports": ["tiny_dep", "tiny_lib"],
            },
        },
        "data-resource",
    ]
    assert "python_dependencies" not in serialized["nodes"]["draft"]
    restored = workflow_definition_from_dict(serialized)
    assert restored.nodes["draft"] == node
    echoed = workflow_definition_from_dict(yaml.safe_load(definition_to_yaml(definition)))
    assert echoed.nodes["draft"] == node
    response = next(
        node
        for node in workflow_definition_to_response_payload(definition)["nodes"]
        if node["key"] == "draft"
    )
    assert response["shared_resources"] == serialized["nodes"]["draft"]["shared_resources"]
    assert "version" not in response and "manifest_hash" not in response


@pytest.mark.parametrize(
    "name",
    ["json", "workspace_libs", "requests", "server", "shared", "__main__", "_code_node_custom"],
)
def test_reserved_top_level_imports_are_rejected(name: str) -> None:
    with pytest.raises(WorkflowDefinitionError, match="shadows reserved"):
        _definition(
            [
                {
                    "resource_id": "resource-1",
                    "python_dependency": _dependency(imports=[name]),
                }
            ]
        )


@pytest.mark.parametrize(
    "dependency",
    [
        {"root": "../python", "imports": ["tiny_lib"]},
        {"root": "/python", "imports": ["tiny_lib"]},
        {"root": "python", "imports": ["tiny_lib.submodule"]},
        {"root": "python", "imports": []},
        {"root": "python", "imports": ["tiny_lib", "tiny_lib"]},
    ],
)
def test_invalid_dependency_declarations_fail_closed(dependency: dict) -> None:
    with pytest.raises(WorkflowDefinitionError, match="python_dependency"):
        _definition([{"resource_id": "resource-1", "python_dependency": dependency}])


def test_duplicate_imports_across_dependency_resources_are_rejected() -> None:
    with pytest.raises(WorkflowDefinitionError, match="multiple resources"):
        _definition(
            [
                {
                    "resource_id": resource_id,
                    "python_dependency": _dependency(imports=["tiny_lib"]),
                }
                for resource_id in ("resource-1", "resource-2")
            ]
        )


def test_run_freeze_contains_dependency_declaration_and_exact_manifest_identity() -> None:
    definition = _definition([{"resource_id": "resource-1", "python_dependency": _dependency()}])
    declarations = declarations_for(definition)
    freeze = make_resource_freeze(
        declarations,
        [_pin()],
        python_dependencies=declared_python_dependencies(declarations),
    )
    assert freeze["python_dependencies"]["draft"]["resource-1"] == _dependency(
        imports=["tiny_dep", "tiny_lib"]
    )
    identity = dependency_eligibility_identity(freeze, "draft")
    assert identity["resource-1"]["manifest_hash"] == _pin()["manifest_hash"]

    changed_pin = _pin()
    for file in changed_pin["files"]:
        file["path"] = file["path"].removeprefix("python/")
    changed_declaration = make_resource_freeze(
        {"draft": ["resource-1"]},
        [changed_pin],
        python_dependencies={"draft": {"resource-1": _dependency(root=".")}},
    )
    assert changed_declaration["pins_hash"] != freeze["pins_hash"]
    legacy = make_resource_freeze({"draft": ["resource-1"]}, [_pin()])
    assert "python_dependencies" not in legacy


def test_missing_import_and_native_files_fail_before_execution() -> None:
    with pytest.raises(ValueError, match="missing import"):
        make_resource_freeze(
            {"draft": ["resource-1"]},
            [_pin()],
            python_dependencies={"draft": {"resource-1": _dependency(imports=["absent"])}},
        )
    pin = _pin()
    native = {
        "path": "python/tiny_dep/native.so",
        "sha256": "0" * 64,
        "size_bytes": 1,
        "content_type": "application/octet-stream",
    }
    with pytest.raises(ValueError, match="native or packaged"):
        validate_python_dependency_files(_dependency(), [*pin["files"], native], "resource-1")


def test_snapshot_claim_and_upgrade_guard_require_identical_dependency_declaration() -> None:
    definition = _definition([{"resource_id": "resource-1", "python_dependency": _dependency()}])
    snapshot = serialize_definition(definition)
    manifest = {"node_key": "draft", "shared_resources": ["resource-1"]}
    assert claim_resource_ids(manifest, snapshot) == ("resource-1",)
    assert claim_python_dependencies(manifest, snapshot) == {
        "resource-1": _dependency(imports=["tiny_dep", "tiny_lib"])
    }
    assert declarations_from_snapshot(snapshot) != declarations_from_snapshot(
        serialize_definition(
            _definition(
                [
                    {
                        "resource_id": "resource-1",
                        "python_dependency": _dependency(root="."),
                    }
                ]
            )
        )
    )


def test_eligibility_cache_key_includes_declaration_and_manifest_hash(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    code_eligibility._cache.clear()
    calls = 0
    original = code_eligibility._scan

    def scan(*args):
        nonlocal calls
        calls += 1
        return original(*args)

    monkeypatch.setattr(code_eligibility, "_scan", scan)
    identity = {
        "resource-1": {**_dependency(), "manifest_hash": "a" * 64},
    }
    code = "import tiny_lib\n"
    assert code_eligibility.is_worker_eligible(code, tmp_path, python_dependencies=identity)
    assert code_eligibility.is_worker_eligible(code, tmp_path, python_dependencies=identity)
    assert calls == 1
    changed = {
        "resource-1": {**identity["resource-1"], "manifest_hash": "b" * 64},
    }
    assert code_eligibility.is_worker_eligible(code, tmp_path, python_dependencies=changed)
    assert calls == 2
    assert not code_eligibility.is_worker_eligible(code, tmp_path)


def test_every_module_and_namespace_directory_in_import_root_is_reserved(tmp_path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "node_code.py").write_text("", encoding="utf-8")
    (tmp_path / "namespace_pkg").mkdir()
    (tmp_path / "notes.txt").write_text("not a module", encoding="utf-8")

    names = import_root_module_names(tmp_path)
    assert names == {"scripts", "node_code", "namespace_pkg"}
    for name in names:
        with pytest.raises(ValueError, match="shadows reserved"):
            normalize_python_dependency(
                {"root": "python", "imports": [name]},
                "collision",
                import_roots=(tmp_path,),
            )


def test_host_scripts_collision_is_rejected_during_run_freeze() -> None:
    assert {"scripts", "node_code"}.issubset(reserved_top_level_imports())
    pin = _pin()
    pin["files"][0]["path"] = "python/scripts/__init__.py"
    with pytest.raises(ValueError, match="shadows reserved name 'scripts'"):
        make_resource_freeze(
            {"draft": ["resource-1"]},
            [pin],
            python_dependencies={"draft": {"resource-1": _dependency(imports=["scripts"])}},
        )


def test_import_root_collision_guard_mutation_check(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "node_code.py").write_text("PINNED = False\n", encoding="utf-8")
    dependency = _dependency(imports=["node_code"])
    files = [{"path": "python/node_code.py"}]
    with pytest.raises(ValueError, match="shadows reserved name 'node_code'"):
        validate_python_dependency_files(dependency, files, "collision", import_roots=(tmp_path,))

    import shared.python_dependencies as dependency_module

    monkeypatch.setattr(dependency_module, "import_root_module_names", lambda _root: frozenset())
    monkeypatch.setattr(dependency_module, "execution_entrypoint_module_names", lambda: frozenset())
    normalized = validate_python_dependency_files(
        dependency, files, "collision", import_roots=(tmp_path,)
    )
    assert normalized["imports"] == ["node_code"]


def test_dependency_root_rejects_undeclared_top_level_modules() -> None:
    with pytest.raises(ValueError, match="exposes undeclared top-level modules: tiny_dep"):
        validate_python_dependency_files(
            _dependency(imports=["tiny_lib"]), _pin()["files"], "resource-1"
        )


def test_dependency_root_allows_declared_packages_and_non_module_data() -> None:
    files = [
        *_pin()["files"],
        {"path": "python/README.md"},
        {"path": "python/tiny_lib/data.json"},
    ]
    normalized = validate_python_dependency_files(_dependency(), files, "resource-1")
    assert normalized["imports"] == ["tiny_dep", "tiny_lib"]


@pytest.mark.parametrize("path", ["shared-mod.py", "shared-pkg/__init__.py"])
def test_nonidentifier_top_level_entries_fail_closed(path: str) -> None:
    pin = _pin()
    pin["files"].append({**pin["files"][0], "path": f"python/{path}"})
    with pytest.raises(ValueError, match="exposes undeclared top-level modules"):
        validate_python_dependency_files(
            _dependency(imports=["tiny_lib"]), pin["files"], "resource-1"
        )
