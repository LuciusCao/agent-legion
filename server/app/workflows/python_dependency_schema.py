from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WorkflowPythonDependency:
    resource_id: str
    root: str
    imports: tuple[str, ...]
