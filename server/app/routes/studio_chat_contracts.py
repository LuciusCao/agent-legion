"""API contracts for the Studio chat surface (phase 3 chunk 4, ACP client)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SessionStatus = Literal["starting", "idle", "running", "awaiting_permission", "closed", "error"]
# #1123: 'draft' = synthetic draft_saved card event (studio_chat/draft_events.py).
MessageKind = Literal["text", "tool_call", "plan", "permission", "status", "thought", "draft"]
MessageRole = Literal["user", "agent", "system"]
McpStatus = Literal["unknown", "verified", "unverified"]


class StudioChatAgentOption(BaseModel):
    """Picker view of a registry agent: never exposes command/args."""

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str


class StudioChatAgentsResponse(BaseModel):
    agents: list[StudioChatAgentOption]


class StudioChatSessionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1)
    title: str = ""


class StudioChatSessionRecord(BaseModel):
    id: str
    workspace_id: str
    home_workspace_id: str
    home_generation: int = Field(ge=1)
    user_id: str
    agent_id: str
    title: str
    status: SessionStatus
    acp_session_id: str | None
    capability_snapshot: dict[str, Any]
    # Agent-advertised session config surface (#368): the ACP SessionModeState
    # / configOptions mirrors (camelCase wire keys, kept current by update
    # notifications). None = the agent does not advertise the capability.
    session_modes: dict[str, Any] | None = None
    config_options: list[dict[str, Any]] | None = None
    allow_all_permissions: bool
    mcp_status: McpStatus
    selected_node_key: str | None
    draft_yaml: str | None = None
    # Context-health mirrors (#694): usage = latest ACP usage_update
    # ({used, size, cost?}; None = agent never reported), compacting = kimi
    # background-compaction window (sends are refused meanwhile).
    usage: dict[str, Any] | None = None
    compacting: bool = False
    error_detail: str
    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None
    # Archive stamp (#924, v90): set = hidden from the default list, shown in
    # the archive view; resume is refused until unarchived.
    archived_at: datetime | None = None


class StudioChatHomeSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_workspace_id: str = Field(min_length=1)
    expected_generation: int = Field(ge=1)
    intent_id: str = Field(min_length=1, max_length=128)


class StudioChatSessionUpdateRequest(BaseModel):
    """Session rename (#872). Surrounding whitespace is stripped; an empty
    title falls back to the client's default label."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(max_length=200)


class StudioChatSessionDeleteResponse(BaseModel):
    deleted: str


class StudioChatSessionResponse(BaseModel):
    session: StudioChatSessionRecord


class StudioChatSessionsResponse(BaseModel):
    sessions: list[StudioChatSessionRecord]
    # Instance chat retention window in days (#1041; 0 = disabled). The
    # archive view renders each row's countdown as archived_at + window, and
    # archive / delete prompts announce it; non-admins cannot read the
    # instance settings document, so the list carries the one value.
    retention_days: int = 0


class StudioChatMessageCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)


class StudioChatMessageRecord(BaseModel):
    id: str
    session_id: str
    kind: MessageKind
    role: MessageRole
    content: dict[str, Any]
    seq: int
    created_at: datetime


class StudioChatMessageResponse(BaseModel):
    message: StudioChatMessageRecord


class StudioChatMessagesResponse(BaseModel):
    messages: list[StudioChatMessageRecord]
    # Explicit older-side cursor (#1120 PR-3): true when the queried range
    # holds rows older than the returned window — for before_seq page-ups
    # and the initial load, exactly "an earlier page exists". "Returned
    # count == page size" could not tell a full page from the last one, and
    # an empty page must stay distinguishable from "no earlier history".
    has_more: bool


class StudioChatContextUpdateRequest(BaseModel):
    """Human-side context push (partial update): the selected Studio node
    (field presence decides, null clears) and/or the canvas' unpublished
    workflow draft YAML (null = leave the mirror untouched)."""

    model_config = ConfigDict(extra="forbid")

    selected_node_key: str | None = None
    draft_yaml: str | None = None


class StudioChatPermissionAnswerRequest(BaseModel):
    """Human answer to a forwarded permission prompt: pick an option or deny."""

    model_config = ConfigDict(extra="forbid")

    option_id: str | None = None
    deny: bool = False


class StudioChatPermissionAnswerResponse(BaseModel):
    resolved: str
