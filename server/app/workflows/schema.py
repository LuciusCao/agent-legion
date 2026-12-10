from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


#: Every item type a start node may declare (D1). ``bundle`` (#156) is
#: opt-in: it is never part of the default contract below.
class WorkflowDefinitionError(ValueError):
    """Raised when a workflow YAML file is invalid."""


#: ``text`` = requirement text typed straight into the add-items dialog; it
#: is persisted as a ready material before resolution (run_text_items.py).
ACCEPTED_ITEM_TYPES = ("material", "ref", "bundle", "text")

#: Item types a start node accepts when it does not declare a contract;
#: also the synthetic start's contract for pre-start definitions (D3).
#: ``bundle`` stays out so legacy workflows keep rejecting directory inputs
#: (fail-closed) until they opt in explicitly.
DEFAULT_ACCEPTED_ITEM_TYPES = ("material", "ref")


@dataclass(frozen=True)
class WorkflowCondition:
    artifact: str
    path: str
    equals: Any


@dataclass(frozen=True)
class WorkflowTerminal:
    outcome: str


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


@dataclass(frozen=True)
class WorkflowEdge:
    source: str
    target: str
    condition: WorkflowCondition | None = None


@dataclass(frozen=True)
class WorkflowShardSpec:
    """Experimental per-node fan-out declaration; not production-supported yet."""

    over: str | None = None
    count: int | None = None
    max_concurrency: int | None = None
    max_shards: int = 1000


@dataclass(frozen=True)
class WorkflowReduceSpec:
    """Experimental fan-in declaration paired with :class:`WorkflowShardSpec`."""

    from_node: str


@dataclass(frozen=True)
class WorkflowNodeSkill:
    key: str
    ref: str = ""


@dataclass(frozen=True)
class WorkflowRunExpansion:
    """Start-only declaration of the internal planning node and exact artifact."""

    node: str
    artifact: str


@dataclass(frozen=True)
class WorkflowTextInput:
    """Start-node presentation of the ``text`` item (start_text_input.py)."""

    label: str = ""
    filename: str = ""
    template: str = ""


@dataclass(frozen=True)
class WorkflowStartOptions(WorkflowTextInput):
    """Expansion-only carrier; ordinary start snapshots keep their legacy shape."""

    run_expansion: WorkflowRunExpansion | None = None


@dataclass(frozen=True)
class WorkflowNode:
    key: str
    label: str
    # Optional label for self-contained agent nodes (#936); code and legacy
    # agent nodes still require a non-empty capability at definition load.
    capability: str
    after: list[str] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    terminal: WorkflowTerminal | None = None
    execution: WorkflowNodeExecution = field(default_factory=WorkflowNodeExecution)
    config: dict[str, Any] = field(default_factory=dict)
    config_schema: dict[str, Any] = field(default_factory=dict)
    # Agent-routed nodes may bind the skill content they run (issue #76);
    # the binding versions with the revision snapshot. An empty ref falls
    # back to the skill_sources default ref at resolution time.
    skill: WorkflowNodeSkill | None = None
    shard: WorkflowShardSpec | None = None
    reduce: WorkflowReduceSpec | None = None
    # ``start`` nodes carry the entry contract and never execute (EXEC-WORKFLOW-START-001);
    # ``approval`` gates park for a human decision (EXEC-APPROVAL-001); every
    # other node explicitly runs as ``code`` (implicit code pool) or ``agent``
    # (Agent-routed). The loader normalizes the legacy ``node`` spelling and
    # a missing ``type`` to ``code``.
    node_type: str = "code"
    accepted_item_types: tuple[str, ...] = DEFAULT_ACCEPTED_ITEM_TYPES
    # start-only, optional: how the add-items dialog presents ``text`` items.
    text_input: WorkflowTextInput | None = None
    # Agent-routed nodes may declare the tool whitelist they run with (#443);
    # empty means undeclared — dispatch falls back to the Agent definition's
    # tools. Only ``agent`` nodes may declare a non-empty list.
    tools: tuple[str, ...] = ()
    # Stable shared-resource ids; exact versions freeze when a run is accepted.
    shared_resources: tuple[str, ...] = ()
    # Opt in to the job's single ordinary material input; direct-start velites only.
    material: bool = False
    # Worker label requirements of a self-contained agent node (#933): claim
    # requires Worker labels ⊇ these. Only ``agent`` nodes that also declare
    # ``execution.runtime`` may declare them (a half-filled profile is a
    # publish error, ``workflow_node_profile``).
    requires_labels: dict[str, str] = field(default_factory=dict)
    on_failure: dict[str, str] = field(default_factory=dict)
    failure_default: str = ""

    @property
    def run_expansion(self) -> WorkflowRunExpansion | None:
        return getattr(self.text_input, "run_expansion", None)


@dataclass(frozen=True)
class WorkflowIntakeMode:
    key: str
    label: str
    input_field: str


@dataclass(frozen=True)
class WorkflowIntake:
    modes: dict[str, WorkflowIntakeMode] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkflowDefinition:
    key: str
    label: str
    intake: WorkflowIntake
    nodes: dict[str, WorkflowNode]
    edges: list[WorkflowEdge] = field(default_factory=list)
    schema_version: int = 1

    def __post_init__(self) -> None:
        if self.schema_version == 1 and not self.edges:
            object.__setattr__(
                self,
                "edges",
                [
                    WorkflowEdge(source=dep, target=node.key)
                    for node in self.nodes.values()
                    for dep in node.after
                ],
            )

    @property
    def terminal_nodes(self) -> list[str]:
        referenced = {edge.source for edge in self.edges}
        return [key for key in self.nodes if key not in referenced]

    @property
    def start_node(self) -> WorkflowNode | None:
        """The single ``type: start`` node; the loader injects one when absent."""
        return next((node for node in self.nodes.values() if node.node_type == "start"), None)

    @property
    def executable_nodes(self) -> dict[str, WorkflowNode]:
        """Nodes that run as job nodes — every node except the start node."""
        return {key: node for key, node in self.nodes.items() if node.node_type != "start"}
