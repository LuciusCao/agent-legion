from __future__ import annotations

from server.app.services.node_codes import NodeCodeService
from server.app.services.run_service import RunService
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.workflows.definition import workflow_definition_from_mapping
from tests.services.shared_resources.conftest import SOURCE_WS, TARGET_WS
from tests.services.shared_resources.helpers import create_bundle, create_resource, ready_material

CODE_TEXT = """from pathlib import Path
import tiny_dep
from tiny_lib import answer, module_path

def run(job, job_dir, runtime):
    Path(job_dir, 'result.txt').write_text(
        f'{answer()}\\n{module_path()}\\n{tiny_dep.__file__}\\n', encoding='utf-8'
    )
"""


def dependency_declaration(resource_id: str, *, root: str = "python") -> dict:
    return {
        "resource_id": resource_id,
        "python_dependency": {
            "root": root,
            "imports": ["tiny_lib", "tiny_dep"],
        },
    }


def python_members(value: int) -> list[tuple[bytes, str]]:
    return [
        (
            b"from tiny_dep import VALUE\n\n\ndef answer():\n    return VALUE\n\n\ndef module_path():\n    return __file__\n",
            "python/tiny_lib/__init__.py",
        ),
        (f"VALUE = {value}\n".encode(), "python/tiny_dep.py"),
        (b'{"format": "tiny"}\n', "python/tiny_lib/data.json"),
        (b"offline pure python fixture\n", "README.md"),
    ]


def create_python_resource(shared_service, shared_materials, shared_storage, *, with_v2=True):
    bundle_id = create_bundle(shared_materials, shared_storage, SOURCE_WS, python_members(42))
    resource = create_resource(shared_service, SOURCE_WS, "bundle", bundle_id)
    resource_id = str(resource["id"])
    shared_service.share(SOURCE_WS, resource_id, target_workspace_id=TARGET_WS, actor_id="owner")
    if with_v2:
        bundle_v2 = create_bundle(shared_materials, shared_storage, SOURCE_WS, python_members(43))
        shared_service.create_version(
            SOURCE_WS,
            resource_id,
            source_type="bundle",
            source_id=bundle_v2,
            idempotency_key="python-v2",
            created_by="owner",
        )
    return resource_id


def publish_python_definition(job_db, resource_id: str, code_text: str = CODE_TEXT):
    codes = NodeCodeService(job_db.dsn_identity)
    codes.save_draft(TARGET_WS, TARGET_WS, "prepare", code_text, "python fixture")
    codes.publish(TARGET_WS, TARGET_WS, "prepare")
    definition = workflow_definition_from_mapping(
        {
            "key": TARGET_WS,
            "label": "Target",
            "nodes": {
                "prepare": {
                    "type": "code",
                    "capability": "prepare",
                    "shared_resources": [dependency_declaration(resource_id)],
                    "outputs": ["result.txt"],
                }
            },
        }
    )
    WorkflowRevisionService(job_db).ensure_active_revision(TARGET_WS, definition)
    return definition


def create_python_job(
    job_db,
    settings,
    shared_service,
    shared_materials,
    shared_storage,
    *,
    code_text: str = CODE_TEXT,
    with_v2: bool = True,
):
    resource_id = create_python_resource(
        shared_service, shared_materials, shared_storage, with_v2=with_v2
    )
    definition = publish_python_definition(job_db, resource_id, code_text)
    item_id = ready_material(shared_materials, shared_storage, TARGET_WS, b"item", "item.txt")
    created = RunService(job_db, settings, materials_service=shared_materials).create_run(
        TARGET_WS,
        workflow_key=TARGET_WS,
        items=[{"type": "material", "material_id": item_id}],
    )
    job = job_db.get_job(created["job_ids"][0])
    manifest = {"node_key": "prepare", "shared_resources": [resource_id]}
    return resource_id, job, manifest, definition, created
