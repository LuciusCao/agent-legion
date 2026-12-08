"""Host-side exact-pin shared-resource execution prefetch (#1553 M43)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from server.app.workflows.python_resource_runtime import execution_python_dependencies
from server.app.workflows.shared_resource_materialize import (
    materialize_resource_pins as materialize_resource_pins,
)
from server.app.workflows.shared_resources import (
    resource_freeze_from_run,
    resource_ids_for_node,
)


def prefetch_shared_resource_block(
    executor: Any,
    context: Any,
    run: Mapping[str, Any] | None,
    *,
    materials: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    job_db = executor.job_db
    read_pins = getattr(job_db, "get_job_shared_resource_pins", None)
    if not callable(read_pins):
        return {}
    pins = read_pins(str(context.job["id"]))
    freeze = resource_freeze_from_run(run)
    nodes = freeze.get("nodes")
    if isinstance(nodes, Mapping) and nodes:
        allowed = resource_ids_for_node(freeze, str(context.node_key))
        pins = [pin for pin in pins if str(pin["resource_id"]) in allowed]
    dependencies = execution_python_dependencies(run, freeze, context.job, str(context.node_key))
    return materialize_resource_pins(
        pins,
        executor._materials_cache_root,
        executor._object_store(),
        materials=materials,
        python_dependencies=dependencies,
    )
