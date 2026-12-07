from pydantic import BaseModel, Field


class WorkflowTerminalResponse(BaseModel):
    outcome: str


class WorkflowNodeExecutionResponse(BaseModel):
    provider: str = ""
    model: str = ""
    thinking: str = ""
    prompt: str = ""
    # #513：自定义提示词拼接模式（append/overwrite）；空 = append。
    prompt_mode: str = ""
    # #933：自含 agent 节点的 runtime（空 = 走 Agent 定义旧路径）；只读。
    runtime: str = Field(default_factory=str)


class WorkflowNodeSkillResponse(BaseModel):
    key: str
    ref: str = ""


class WorkflowRunExpansionResponse(BaseModel):
    node: str
    artifact: str


class WorkflowTextInputResponse(BaseModel):
    label: str = ""
    filename: str = ""
    template: str = ""
    run_expansion: WorkflowRunExpansionResponse | None = None


class WorkflowNodeResponse(BaseModel):
    key: str
    label: str
    capability: str
    # Explicit node kind: ``start`` (entry contract, never executes),
    # ``approval`` (human decision gate, EXEC-APPROVAL-001), ``code``
    # (implicit code pool) or ``agent`` (Agent-routed). The legacy ``node``
    # spelling only appears in pre-v66 stored payloads; API payloads
    # always carry the normalized value.
    # default_factory (not a plain default) keeps the field out of the OpenAPI
    # ``default`` keyword so generated TS treats it as optional — same idiom
    # as ``execution`` below; response payloads always carry both fields.
    node_type: str = Field(default_factory=lambda: "code")
    accepted_item_types: list[str] = Field(default_factory=lambda: ["material", "ref"])
    # Start-only presentation of ``text`` items (label / filename / template).
    text_input: WorkflowTextInputResponse | None = None
    after: list[str]
    inputs: list[str]
    outputs: list[str]
    terminal: WorkflowTerminalResponse | None = None
    skill: WorkflowNodeSkillResponse | None = None
    # Node-level tool whitelist (#443): agent nodes only; empty = inherit the
    # Agent definition's tools at dispatch.
    tools: list[str] = Field(default_factory=list)
    # #933：自含 agent 节点的 Worker 标签要求（Worker labels ⊇ 它）；只读。
    requires_labels: dict[str, str] = Field(default_factory=dict)
    on_failure: dict[str, str] = Field(default_factory=dict)
    failure_default: str = Field(default_factory=str)
    execution: WorkflowNodeExecutionResponse = Field(default_factory=WorkflowNodeExecutionResponse)
