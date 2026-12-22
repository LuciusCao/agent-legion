from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from server.app.agent_catalog import AgentDefinition
from server.app.config_schema import ConfigSchemaError, manifest_safe_config, validate_config_schema
from server.app.services.node_config import (
    capability_config_schemas,
    dispatch_effective_config,
    resolve_node_config,
    resolve_workflow_node_configs,
    workflow_node_config_schemas,
    workspace_node_overrides,
)
from server.app.services.node_config_batch import frozen_node_config
from server.app.services.node_config_runtime import runtime_mutable_keys
from server.app.services.node_execution_config import (
    merge_reserved_execution_schema,
    reserved_execution_defaults,
)
from server.app.workflows.node_config_schema import load_node_config_schema
from server.app.workflows.schema import (
    WorkflowDefinition,
    WorkflowDefinitionError,
    WorkflowIntake,
    WorkflowNode,
)

SCHEMA = {
    "type": "object",
    "properties": {
        "page_size": {"type": "integer", "default": 50, "minimum": 1, "maximum": 200},
        "subject_id": {"type": "string", "enum": ["math", "physics"]},
        "api_key": {"type": "string", "secret": True},
    },
}


def _agent(capability: str = "generate", schema: dict | None = None) -> AgentDefinition:
    return AgentDefinition(
        capability=capability,
        runtime="pi",
        skill="question/generate",
        config_schema=schema or {},
    )


def _definition(node_config: dict | None = None) -> WorkflowDefinition:
    """The agent-node fixture: capability ``generate`` is Agent-routed."""
    return WorkflowDefinition(
        key="wf",
        label="Wf",
        intake=WorkflowIntake(),
        nodes={
            "generate": WorkflowNode(
                key="generate",
                label="Generate",
                capability="generate",
                config=node_config or {},
                node_type="agent",
            )
        },
    )


def _code_definition_sharing_agent_capability(
    node_config: dict | None = None,
) -> WorkflowDefinition:
    """type=code node whose capability also has a published Agent (#284)."""
    return WorkflowDefinition(
        key="wf",
        label="Wf",
        intake=WorkflowIntake(),
        nodes={
            "generate": WorkflowNode(
                key="generate",
                label="Generate",
                capability="generate",
                config=node_config or {},
                node_type="code",
            )
        },
    )


def test_capability_schemas_skip_agents_without_schema() -> None:
    agents = {"a": _agent("generate", SCHEMA), "b": _agent("review")}
    assert capability_config_schemas(agents) == {"generate": SCHEMA}


def test_resolve_node_config_chain_priority() -> None:
    effective = resolve_node_config(SCHEMA, {"page_size": 20}, {"page_size": 30})
    assert effective == {"page_size": 30}
    effective = resolve_node_config(SCHEMA, {"subject_id": "math"}, {})
    assert effective == {"page_size": 50, "subject_id": "math"}


def test_resolve_node_config_rejects_invalid_layers() -> None:
    with pytest.raises(ConfigSchemaError, match="unknown keys"):
        resolve_node_config(SCHEMA, {"nope": 1}, {})
    with pytest.raises(ConfigSchemaError, match="must be >= 1"):
        resolve_node_config(SCHEMA, {}, {"page_size": 0})
    with pytest.raises(ConfigSchemaError, match="no config_schema"):
        resolve_node_config({}, {"page_size": 1}, {})


def test_workspace_node_overrides_are_scoped_by_workflow() -> None:
    workspace = {
        "node_config": {
            "wf": {"generate": {"page_size": 10}},
            "other": {"generate": {"page_size": 99}},
        }
    }
    assert workspace_node_overrides(workspace, "wf") == {"generate": {"page_size": 10}}
    assert workspace_node_overrides(workspace, "missing") == {}
    assert workspace_node_overrides(None, "wf") == {}


def test_resolve_workflow_node_configs_merges_all_layers() -> None:
    definition = _definition({"subject_id": "physics"})
    workspace = {"node_config": {"wf": {"generate": {"page_size": 5}}}}
    resolved = resolve_workflow_node_configs(
        definition, {"a": _agent("generate", SCHEMA)}, workspace
    )
    # #550: agent nodes merge the reserved execution keys under the Agent
    # schema; the timeout default keeps the agent product constant (1800).
    assert resolved == {
        "generate": {
            "page_size": 5,
            "subject_id": "physics",
            "timeout_seconds": 1800,
            "sandbox_network": False,
        }
    }


def test_resolve_workflow_node_configs_plain_agent_carries_reserved_defaults() -> None:
    """#550: an Agent-schema-less agent node used to skip config resolution
    entirely; the reserved-key merge gives it exactly the platform defaults
    (agent timeout constant), so its timeout is configurable from zero."""
    assert resolve_workflow_node_configs(_definition(), {"a": _agent("generate")}, None) == {
        "generate": {"timeout_seconds": 1800, "sandbox_network": False}
    }


def test_workflow_node_config_schemas_maps_nodes() -> None:
    schemas = workflow_node_config_schemas(_definition(), {"a": _agent("generate", SCHEMA)})
    assert schemas == {
        "generate": {
            "type": "object",
            "properties": {
                "timeout_seconds": {"type": "integer", "default": 1800, "minimum": 1},
                "sandbox_network": {"type": "boolean", "default": False},
                **SCHEMA["properties"],
            },
        }
    }


def test_frozen_node_config_reads_batch_payload() -> None:
    payload = {"node_config": {"generate": {"page_size": 7}}}
    assert frozen_node_config(payload, "generate") == {"page_size": 7}
    assert frozen_node_config(payload, "missing") is None
    assert frozen_node_config({}, "generate") is None
    assert frozen_node_config(None, "generate") is None


def test_dispatch_effective_config_prefers_frozen_snapshot() -> None:
    node = _definition().nodes["generate"]
    workspace = {"node_config": {"wf": {"generate": {"page_size": 10}}}}
    frozen = {"node_config": {"generate": {"page_size": 7}}}
    assert dispatch_effective_config(SCHEMA, node, "wf", workspace, frozen) == {"page_size": 7}
    assert dispatch_effective_config(SCHEMA, node, "wf", workspace, None) == {"page_size": 10}


CONTEXT_COMPACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "context_compaction_mode": {
            "type": "string",
            "enum": ["off", "summary"],
            "default": "off",
        },
        "context_compaction_trigger_tokens": {
            "type": "integer",
            "minimum": 1,
            "maximum": 2**64 - 1,
        },
        "context_compaction_keep_turns": {
            "type": "integer",
            "default": 3,
            "minimum": 1,
            "maximum": 2**32 - 1,
        },
        "context_compaction_failure_policy": {
            "type": "string",
            "enum": ["continue", "fail"],
            "default": "continue",
        },
    },
}


@pytest.mark.no_db
def test_examples_compaction_yaml_preserves_string_off_and_cli_bounds() -> None:
    readme = (Path(__file__).parents[2] / "examples" / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Agent 长上下文与确定性工作", 1)[1]
    block = section.split("```yaml\n", 1)[1].split("\n```", 1)[0]
    example = yaml.safe_load(block)
    schema = example["config_schema"]
    mode = schema["properties"]["context_compaction_mode"]

    assert mode["enum"] == ["off", "summary"]
    assert all(isinstance(value, str) for value in mode["enum"])
    assert mode["default"] == "off" and isinstance(mode["default"], str)
    assert example["config"]["context_compaction_mode"] == "off"
    assert isinstance(example["config"]["context_compaction_mode"], str)
    validate_config_schema(schema)
    assert resolve_node_config(schema, example["config"], {})["context_compaction_mode"] == "off"
    assert schema["properties"]["context_compaction_trigger_tokens"]["maximum"] == 2**64 - 1
    assert schema["properties"]["context_compaction_keep_turns"]["maximum"] == 2**32 - 1

    with pytest.raises(ConfigSchemaError, match="must be of type string"):
        resolve_node_config(schema, {"context_compaction_mode": False}, {})


def test_context_compaction_config_stays_intake_frozen() -> None:
    assert runtime_mutable_keys(CONTEXT_COMPACTION_SCHEMA) == frozenset()
    node = _definition().nodes["generate"]
    frozen_values = {
        "context_compaction_mode": "summary",
        "context_compaction_trigger_tokens": 120000,
        "context_compaction_keep_turns": 2,
        "context_compaction_failure_policy": "fail",
    }
    frozen = {"node_config": {"generate": frozen_values}}
    workspace = {
        "node_config": {
            "wf": {
                "generate": {
                    "context_compaction_mode": "off",
                    "context_compaction_trigger_tokens": 1,
                    "context_compaction_keep_turns": 9,
                    "context_compaction_failure_policy": "continue",
                }
            }
        }
    }

    effective = dispatch_effective_config(CONTEXT_COMPACTION_SCHEMA, node, "wf", workspace, frozen)

    assert effective == frozen_values


@pytest.mark.parametrize(
    ("key", "overflow"),
    [
        ("context_compaction_trigger_tokens", 2**64),
        ("context_compaction_keep_turns", 2**32),
    ],
)
def test_context_compaction_config_rejects_values_beyond_cli_ranges(key, overflow) -> None:
    with pytest.raises(ConfigSchemaError, match="must be <="):
        resolve_node_config(CONTEXT_COMPACTION_SCHEMA, {key: overflow}, {})


def test_context_compaction_manifest_uses_only_whitelisted_non_secret_keys() -> None:
    schema = {
        **CONTEXT_COMPACTION_SCHEMA,
        "properties": {
            **CONTEXT_COMPACTION_SCHEMA["properties"],
            "api_key": {"type": "string", "secret": True},
        },
    }
    values = {
        "context_compaction_mode": "summary",
        "context_compaction_trigger_tokens": 120000,
        "context_compaction_keep_turns": 3,
        "context_compaction_failure_policy": "continue",
        "api_key": "must-not-reach-manifest",
        "undeclared": "must-not-reach-manifest",
    }

    assert manifest_safe_config(schema, values) == {
        key: value for key, value in values.items() if key.startswith("context_compaction_")
    }


MUTABLE_SCHEMA = {
    "type": "object",
    "properties": {
        "subject_id": {"type": "string", "enum": ["math", "physics"]},
        "dry_run": {"type": "boolean", "default": False, "runtime_mutable": True},
        "max_retries": {"type": "integer", "default": 0, "runtime_mutable": True},
    },
}


def test_runtime_mutable_keys_reads_marker() -> None:
    assert runtime_mutable_keys(MUTABLE_SCHEMA) == frozenset({"dry_run", "max_retries"})
    assert runtime_mutable_keys(SCHEMA) == frozenset()
    assert runtime_mutable_keys({}) == frozenset()
    assert runtime_mutable_keys({"properties": "not-a-mapping"}) == frozenset()


def test_runtime_mutable_keys_ignore_reserved_execution_keys() -> None:
    # Platform-reserved execution keys always stay intake-frozen, even when a
    # hand-built schema marks them (node config_schemas cannot redeclare them
    # at all — the workflow loader rejects that).
    marked = {
        "properties": {
            "timeout_seconds": {"type": "integer", "runtime_mutable": True},
            "sandbox_network": {"type": "boolean", "runtime_mutable": True},
            "dry_run": {"type": "boolean", "runtime_mutable": True},
        }
    }
    assert runtime_mutable_keys(marked) == frozenset({"dry_run"})


def test_runtime_mutable_keys_re_resolve_for_existing_job() -> None:
    # The workspace override changed AFTER intake: the next node execution of
    # the already-intaken job picks it up for marked keys only; unmarked keys
    # keep the frozen intake value.
    node = _definition().nodes["generate"]
    frozen = {
        "node_config": {"generate": {"subject_id": "math", "dry_run": False, "max_retries": 1}}
    }
    workspace = {
        "node_config": {
            "wf": {"generate": {"subject_id": "physics", "dry_run": True, "max_retries": 3}}
        }
    }
    effective = dispatch_effective_config(MUTABLE_SCHEMA, node, "wf", workspace, frozen)
    assert effective == {"subject_id": "math", "dry_run": True, "max_retries": 3}


def test_runtime_mutable_falls_back_when_override_removed() -> None:
    # The post-intake override was removed again: live re-resolution falls
    # back to the node config layer and schema defaults.
    node = _definition({"dry_run": True}).nodes["generate"]
    frozen = {"node_config": {"generate": {"dry_run": False, "max_retries": 1}}}
    effective = dispatch_effective_config(MUTABLE_SCHEMA, node, "wf", None, frozen)
    assert effective == {"dry_run": True, "max_retries": 0}


def test_runtime_mutable_live_re_resolution_is_validated() -> None:
    node = _definition().nodes["generate"]
    frozen = {"node_config": {"generate": {"max_retries": 1}}}
    workspace = {"node_config": {"wf": {"generate": {"max_retries": "many"}}}}
    with pytest.raises(ConfigSchemaError, match="must be of type integer"):
        dispatch_effective_config(MUTABLE_SCHEMA, node, "wf", workspace, frozen)


def test_reserved_keys_split_frozen_network_live_timeout_at_dispatch() -> None:
    # #691: timeout_seconds is runtime-adjustable (re-resolved at dispatch),
    # sandbox_network stays intake-frozen (security boundary).
    node = _definition({"timeout_seconds": 30}).nodes["generate"]
    schema = merge_reserved_execution_schema(
        {"properties": {"dry_run": {"type": "boolean", "runtime_mutable": True}}}
    )
    frozen = {
        "node_config": {
            "generate": {"timeout_seconds": 30, "sandbox_network": False, "dry_run": False}
        }
    }
    workspace = {
        "node_config": {
            "wf": {"generate": {"timeout_seconds": 5, "sandbox_network": True, "dry_run": True}}
        }
    }
    effective = dispatch_effective_config(schema, node, "wf", workspace, frozen)
    assert effective["timeout_seconds"] == 5
    assert effective["sandbox_network"] is False
    assert effective["dry_run"] is True


def test_node_config_schema_rejects_reserved_keys_marked_mutable() -> None:
    raw = {
        "config_schema": {
            "properties": {"timeout_seconds": {"type": "integer", "runtime_mutable": True}}
        }
    }
    with pytest.raises(WorkflowDefinitionError, match="platform-reserved"):
        load_node_config_schema(raw, "intake")


def test_resolve_workflow_node_configs_rejects_invalid_override() -> None:
    definition = _node_schema_definition()
    workspace = {"node_config": {"wf": {"intake": {"nope": 1}}}}
    with pytest.raises(ConfigSchemaError, match="unknown keys"):
        resolve_workflow_node_configs(definition, {}, workspace)


NODE_SCHEMA = {
    "type": "object",
    "properties": {
        "knowledge_dir": {"type": "string", "default": "kb"},
    },
}


def _node_schema_definition(node_config: dict | None = None) -> WorkflowDefinition:
    return WorkflowDefinition(
        key="wf",
        label="Wf",
        intake=WorkflowIntake(),
        nodes={
            "intake": WorkflowNode(
                key="intake",
                label="Intake",
                capability="intake",
                config=node_config or {},
                config_schema=NODE_SCHEMA,
            )
        },
    )


def test_capability_schemas_agent_layer_wins_over_node() -> None:
    definition = _node_schema_definition()
    # Agent Definition wins over the node-declared schema (P-0.5: the
    # executor fallback layer is gone).
    agents = {"a": _agent("intake", SCHEMA)}
    assert capability_config_schemas(agents, definition)["intake"] == SCHEMA
    assert capability_config_schemas({}, definition)["intake"] == NODE_SCHEMA


def test_resolve_workflow_node_configs_node_declared_schema() -> None:
    definition = _node_schema_definition({"knowledge_dir": "custom"})
    resolved = resolve_workflow_node_configs(definition, {}, None)
    # Node-declared schema applies without any executor; reserved execution
    # keys merge in with platform defaults (no executor to seed from).
    assert resolved == {
        "intake": {"knowledge_dir": "custom", "timeout_seconds": 600, "sandbox_network": False}
    }


def test_workflow_node_config_schemas_node_declared_schema() -> None:
    schemas = workflow_node_config_schemas(_node_schema_definition(), {})
    properties = schemas["intake"]["properties"]
    assert properties["knowledge_dir"] == {"type": "string", "default": "kb"}
    assert properties["timeout_seconds"]["default"] == 600
    assert properties["sandbox_network"]["default"] is False


def test_resolve_workflow_node_configs_agent_nodes_merge_reserved_keys() -> None:
    """#550 renamed: agent-routed nodes MERGE the reserved execution keys
    under their Agent Definition schema (timeout configurable; agent default
    1800, not the code-node 600)."""
    resolved = resolve_workflow_node_configs(_definition(), {"a": _agent("generate", SCHEMA)}, None)
    assert resolved == {
        "generate": {"page_size": 50, "timeout_seconds": 1800, "sandbox_network": False}
    }


def test_code_node_ignores_agent_schema_with_matching_capability() -> None:
    """Codex P1 on PR #288: a type=code node sharing its capability with a
    published Agent must NOT resolve against the Agent's schema — it keeps
    the reserved-merged code schema, so intake neither drops the reserved
    execution keys nor rejects the node's config."""
    definition = _code_definition_sharing_agent_capability({"timeout_seconds": 30})
    agents = {"a": _agent("generate", SCHEMA)}

    schemas = workflow_node_config_schemas(definition, agents)
    properties = schemas["generate"]["properties"]
    assert "page_size" not in properties  # the Agent schema is not applied
    assert properties["timeout_seconds"]["default"] == 600

    resolved = resolve_workflow_node_configs(definition, agents, None)
    assert resolved == {"generate": {"timeout_seconds": 30, "sandbox_network": False}}


def test_resolve_workflow_node_configs_reserved_keys_overridable() -> None:
    definition = _node_schema_definition({"timeout_seconds": 30})
    workspace = {"node_config": {"wf": {"intake": {"sandbox_network": True}}}}
    resolved = resolve_workflow_node_configs(definition, {}, workspace)
    assert resolved["intake"]["timeout_seconds"] == 30
    assert resolved["intake"]["sandbox_network"] is True


def test_resolve_workflow_node_configs_reserved_keys_validated() -> None:
    with pytest.raises(ConfigSchemaError, match="must be >= 1"):
        resolve_workflow_node_configs(_node_schema_definition({"timeout_seconds": 0}), {}, None)
    with pytest.raises(ConfigSchemaError, match="must be of type boolean"):
        resolve_workflow_node_configs(_node_schema_definition({"sandbox_network": "yes"}), {}, None)


def test_dispatch_effective_config_pads_frozen_with_fallback_defaults() -> None:
    node = _definition().nodes["generate"]
    defaults = {"timeout_seconds": 900, "sandbox_network": True}
    frozen = {"node_config": {"generate": {"page_size": 7}}}
    # Frozen snapshots predating the reserved keys get padded underneath.
    assert dispatch_effective_config(SCHEMA, node, "wf", None, frozen, defaults) == {
        "page_size": 7,
        "timeout_seconds": 900,
        "sandbox_network": True,
    }
    # Frozen values always win over the padding.
    frozen_new = {"node_config": {"generate": {"timeout_seconds": 30}}}
    padded = dispatch_effective_config(SCHEMA, node, "wf", None, frozen_new, defaults)
    assert padded["timeout_seconds"] == 30
    assert padded["sandbox_network"] is True
    # No padding without the argument (agent path unchanged).
    assert dispatch_effective_config(SCHEMA, node, "wf", None, frozen) == {"page_size": 7}


def test_merge_reserved_execution_schema_declared_wins() -> None:
    # Legacy executor config_schemas may declare timeout_seconds themselves;
    # the declared property keeps precedence over the platform default.
    legacy = {
        "type": "object",
        "properties": {"timeout_seconds": {"type": "integer", "default": 900}},
    }
    merged = merge_reserved_execution_schema(legacy)
    assert merged["properties"]["timeout_seconds"] == {"type": "integer", "default": 900}
    assert merged["properties"]["sandbox_network"] == {"type": "boolean", "default": False}


def test_reserved_execution_defaults_validate_seed() -> None:
    assert reserved_execution_defaults() == {"timeout_seconds": 600, "sandbox_network": False}
    assert reserved_execution_defaults({"timeout_seconds": 0, "sandbox_network": "yes"}) == {
        "timeout_seconds": 600,
        "sandbox_network": False,
    }
    assert reserved_execution_defaults({"timeout_seconds": 30, "sandbox_network": True}) == {
        "timeout_seconds": 30,
        "sandbox_network": True,
    }


def test_resolve_workflow_node_configs_skips_approval_gates() -> None:
    """Approval gate config (rework_target) is platform semantics, not an
    execution config: intake freeze must not validate it against a schema
    (EXEC-APPROVAL-001)."""
    from server.app.workflows.definition import workflow_definition_from_mapping

    definition = workflow_definition_from_mapping(
        {
            "key": "gated",
            "label": "Gated",
            "schema_version": 2,
            "nodes": {
                "entry": {"type": "start", "label": "入口"},
                "write": {"label": "写稿", "capability": "write_script"},
                "gate": {
                    "type": "approval",
                    "label": "审批",
                    "config": {"rework_target": "write"},
                },
            },
            "edges": [
                {"from": "entry", "to": "write"},
                {"from": "write", "to": "gate"},
            ],
        }
    )

    resolved = resolve_workflow_node_configs(definition, {}, None)

    assert "gate" not in resolved


# --- #432: the draft YAML node.config channel must not bypass the vault ---


def test_resolve_node_config_rejects_plaintext_secret_in_node_config() -> None:
    """A plaintext secret value in the node config layer (draft YAML
    ``node.config``) is rejected at resolution: it never passes the settings
    PATCH's vault chain, so freezing it would leak the plaintext into the
    revision and every job snapshot (VAULT-SECRET-001)."""
    with pytest.raises(ConfigSchemaError, match="api_key"):
        resolve_node_config(SCHEMA, {"api_key": "sk-live-123"}, {})
    # Non-secret keys keep validating as before; the error names the field.
    with pytest.raises(ConfigSchemaError, match="api_key.*Secret values"):
        resolve_node_config(SCHEMA, {"page_size": 5, "api_key": "sk-live-123"}, {})


def test_resolve_node_config_rejects_secret_set_echo_in_node_config() -> None:
    """The ``{"secret_set": true}`` echo shape is a settings-API write-only
    marker: under a secret field in the node config layer it is dead config
    (dispatch sends the dict literal to node code), so intake rejects it."""
    with pytest.raises(ConfigSchemaError, match="api_key.*Secret values"):
        resolve_node_config(SCHEMA, {"api_key": {"secret_set": True}}, {})
    with pytest.raises(ConfigSchemaError, match="api_key.*Secret values"):
        resolve_node_config(SCHEMA, {"api_key": {"secret_set": False}}, {})


def test_resolve_node_config_rejects_fake_secret_ref_marker_in_node_config() -> None:
    """Only the exact ``{"secret_ref": "node:..."}`` vault marker shape is
    accepted; multi-key lookalikes and non-vault ref names are rejected."""
    with pytest.raises(ConfigSchemaError, match="api_key.*Secret values"):
        resolve_node_config(SCHEMA, {"api_key": {"secret_ref": "n", "x": 1}}, {})
    with pytest.raises(ConfigSchemaError, match="api_key.*Secret values"):
        resolve_node_config(SCHEMA, {"api_key": {"secret_ref": "conn:cms:token"}}, {})
    with pytest.raises(ConfigSchemaError, match="api_key.*Secret values"):
        resolve_node_config(SCHEMA, {"api_key": 123}, {})


def test_resolve_node_config_accepts_vault_marker_in_node_config() -> None:
    """The exact vault marker passes through and freezes like the workspace
    override channel's markers do (dispatch resolves it in memory)."""
    marker = {"secret_ref": "node:wf:generate:api_key"}
    assert resolve_node_config(SCHEMA, {"api_key": marker}, {}) == {
        "page_size": 50,
        "api_key": marker,
    }


def test_resolve_workflow_node_configs_wraps_secret_rejection_with_node_key() -> None:
    """The full-chain wrapper keeps its ``node '<key>':`` prefix so the
    intake error names the offending node."""
    definition = _definition({"api_key": "sk-live-123"})
    with pytest.raises(ConfigSchemaError, match="node 'generate'.*api_key"):
        resolve_workflow_node_configs(definition, {"a": _agent("generate", SCHEMA)}, None)


def test_resolve_node_config_keeps_workspace_override_secret_channel() -> None:
    """#428 semantics intact: the settings PATCH channel stores vault markers
    in the workspace override; resolution must keep passing them through
    (plaintext overrides of secret fields remain masked by the settings API
    and pruned by the next publish — the #432 fix only gates the node config
    layer)."""
    marker = {"secret_ref": "node:wf:generate:api_key"}
    assert resolve_node_config(SCHEMA, {}, {"api_key": marker})["api_key"] == marker
    # The test_node_config_manifest full-gate test pins the pre-#432
    # plaintext-override face; resolution stays permissive on that layer.


# --- codex P1 on #432: the plaintext secret schema-default bypass ---


def test_resolve_node_config_rejects_secret_schema_default() -> None:
    """A secret property declaring a plaintext default is rejected at
    resolution: the value gate never sees it (node config may be empty),
    yet ``config_schema_defaults`` would merge the credential verbatim into
    the effective/frozen config (codex P1 on #432)."""
    bad = {
        "type": "object",
        "properties": {
            "api_key": {"type": "string", "secret": True, "default": "plaintext-cred"},
            "kept": {"type": "string", "default": "ok"},
        },
    }
    with pytest.raises(ConfigSchemaError, match="config_schema.properties.api_key"):
        resolve_node_config(bad, {}, {})
    with pytest.raises(ConfigSchemaError, match="cannot declare a default"):
        resolve_node_config(bad, {"kept": "x"}, {})


def test_resolve_node_config_accepts_non_secret_defaults_and_clean_secrets() -> None:
    """Non-secret defaults keep flowing; a secret property without a
    default resolves fine (marker chain intact)."""
    clean = {
        "type": "object",
        "properties": {
            "kept": {"type": "string", "default": "ok"},
            "api_key": {"type": "string", "secret": True},
        },
    }
    assert resolve_node_config(clean, {}, {}) == {"kept": "ok"}
    marker = {"secret_ref": "node:wf:generate:api_key"}
    assert resolve_node_config(clean, {"api_key": marker}, {}) == {
        "kept": "ok",
        "api_key": marker,
    }


def test_agent_claim_frozen_seed_pads_agent_timeout_not_code_default() -> None:
    """#550 review P2：agent 路径 dispatch 对 pre-#550 冻结配置必须给出 1800
    （agent 产品常量），绝不能落回 code 节点的 600——升级静默砍掉在飞 agent
    任务三分之二超时预算的回归防线。节点自声明值时以其为准。#691 起
    timeout 现场重解析（agent schema 默认 1800 → 节点 config → workspace
    覆盖），垫底种子只再承担 sandbox_network：即便种子是 code 的 600，
    timeout 也不受影响。"""
    from server.app.services.node_execution_config import (
        AGENT_DEFAULT_TIMEOUT_SECONDS,
        merge_reserved_execution_schema,
        node_config_reserved_defaults,
    )

    node = _definition().nodes["generate"]  # type=agent 节点
    frozen = {"node_config": {"generate": {"page_size": 7}}}  # pre-#550 冻结形态

    # 与 agent_claim.py 完全同形的构造（schema 合并 + 垫底种子）。
    def _agent_fallback(node_config: dict) -> dict:
        return node_config_reserved_defaults(node_config)

    effective = dispatch_effective_config(
        merge_reserved_execution_schema(SCHEMA, {"timeout_seconds": AGENT_DEFAULT_TIMEOUT_SECONDS}),
        node,
        "wf",
        None,
        frozen,
        fallback_defaults=_agent_fallback(node.config),
    )
    assert effective["page_size"] == 7  # 冻结值胜出
    assert effective["timeout_seconds"] == 1800, (
        "pre-#550 冻结配置必须垫 agent 常量，不是 code 的 600"
    )
    assert effective["sandbox_network"] is False

    # 节点自声明 timeout（v47 harvest 形态）时以其为准垫底。
    declared = _definition({"timeout_seconds": 30}).nodes["generate"]
    effective_declared = dispatch_effective_config(
        merge_reserved_execution_schema(SCHEMA, {"timeout_seconds": AGENT_DEFAULT_TIMEOUT_SECONDS}),
        declared,
        "wf",
        None,
        frozen,
        fallback_defaults=_agent_fallback(declared.config),
    )
    assert effective_declared["timeout_seconds"] == 30
