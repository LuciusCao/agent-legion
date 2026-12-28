from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WorkflowNodeExecution:
    provider: str = ""
    model: str = ""
    thinking: str = ""
    # Node-level only (the top-level block rejects it): empty means the
    # platform auto-assembles the default node instructions; a non-empty
    # value joins the run prompt per ``prompt_mode`` (#513).
    prompt: str = ""
    # ``append`` (default): the custom prompt is APPENDED after the
    # auto-assembled default instructions — both run. ``overwrite``: the
    # custom prompt REPLACES the default instructions wholesale. The
    # platform envelope itself is never coverable in either mode; empty
    # string = append (the YAML default, kept unpersisted like ``prompt``).
    prompt_mode: str = ""
    # Self-contained agent execution profile (#933, EXEC-AGENT-PROFILE-001):
    # an ``agent`` node declares its own runtime (one of ``AGENT_RUNTIMES``)
    # and dispatches from its own profile; publish requires it since #935.
    # Empty = legacy path (capability → the one published Agent), reachable
    # only from stored snapshots that never declared a runtime. Manifest
    # builders drop the empty key so legacy manifests stay byte-identical.
    runtime: str = ""
