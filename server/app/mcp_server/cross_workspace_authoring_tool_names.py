"""Names added by the explicit-target authoring tool module (#1636)."""

TARGET_AUTHORING_READ_TOOL_NAMES = frozenset(
    {
        "get_target_workflow_draft",
        "get_target_shared_materials",
    }
)
TARGET_AUTHORING_REQUEST_TOOL_NAMES = frozenset(
    {
        "request_workflow_draft_save",
        "request_node_code_draft_save",
        "request_node_prompt_save",
        "request_skill_version_save",
        "request_shared_materials_save",
    }
)
TARGET_AUTHORING_TOOL_NAMES = TARGET_AUTHORING_READ_TOOL_NAMES.union(
    TARGET_AUTHORING_REQUEST_TOOL_NAMES
)
