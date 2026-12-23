"""velites runtime：命令构建、render_command_spec 占位符、runtime 分发。"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.app.agent_broker.execution_resolution import resolve_execution_block
from server.app.agent_runtime.catalog import get_adapter
from server.app.workflows.pi_protocol import (
    PROMPT_INSTRUCTION,
    render_command_spec,
)
from server.app.workflows.schema import WorkflowNode

MANIFEST = {
    "job_id": "job-1",
    "node_key": "gen",
    "capability": "generate",
    "runtime": "velites",
    "inputs": ["a.txt"],
    "expected_outputs": ["out.json", "report.json"],
    "tools": ["read", "write"],
    "config": {},
    "execution": {
        "binary": "velites",
        "provider": "gateway",
        "model": "kimi-k2.6",
        "thinking": "low",
        "timeout_seconds": 300,
        "no_sandbox": False,
    },
}

KW = {
    "skill_dir": Path("/skill"),
    "session_dir": Path("/session"),
    "session_name": "job-1:gen:tok",
    "prompt_file": Path("/prompt.md"),
}

PI_ONLY_FLAGS = (
    "--no-context-files",
    "--no-extensions",
    "--no-prompt-templates",
    "--no-skills",
    "--approve",
)

COMPACTION_FLAGS = (
    "--context-compaction-mode",
    "--context-compaction-trigger-tokens",
    "--context-compaction-keep-turns",
    "--context-compaction-failure-policy",
)


def _dispatch(manifest: dict) -> list[str]:
    runtime = str(manifest.get("runtime") or "").strip()
    return get_adapter(runtime).build_command(
        manifest,
        prompt_instruction=PROMPT_INSTRUCTION,
        **KW,
    )


def _execution(manifest: dict, **patch: object) -> dict:
    return {**manifest, "execution": {**MANIFEST["execution"], **patch}}


def test_velites_command_exact_argv() -> None:
    cmd = _dispatch(MANIFEST)
    assert cmd == [
        "velites",
        "--mode",
        "json",
        "--session-dir",
        "/session",
        "--name",
        "job-1:gen:tok",
        "--skill",
        "/skill",
        "--tools",
        "read,write",
        "--provider",
        "gateway",
        "--model",
        "kimi-k2.6",
        "--thinking",
        "low",
        "--timeout-seconds",
        "300",
        "--require-output",
        "out.json",
        "--require-output",
        "report.json",
        "@/prompt.md",
        "Execute the attached node instructions.",
    ]
    for flag in PI_ONLY_FLAGS:
        assert flag not in cmd


def test_velites_command_preserves_named_provider_for_runtime_registry() -> None:
    named = _execution(MANIFEST, provider="deepseek")
    cmd = _dispatch(named)
    assert cmd[cmd.index("--provider") + 1] == "deepseek"
    for native in ("gateway", "openai_compat", "stub"):
        passthrough = _execution(MANIFEST, provider=native)
        assert _dispatch(passthrough)[cmd.index("--provider") + 1] == native


def test_velites_command_budget_flags_from_node_config() -> None:
    manifest = {
        **MANIFEST,
        "config": {"max_turns": 8, "max_tokens": 120000, "max_output_tokens": 32000},
    }
    cmd = _dispatch(manifest)
    assert cmd[cmd.index("--max-turns") + 1] == "8"
    assert cmd[cmd.index("--max-tokens") + 1] == "120000"
    # #952：单次调用输出预算与累计预算是两个独立 flag。
    assert cmd[cmd.index("--max-output-tokens") + 1] == "32000"
    # 节点未配置预算 → 不发 flag（不硬编码默认值）。
    bare = _dispatch(MANIFEST)
    assert "--max-turns" not in bare
    assert "--max-tokens" not in bare
    assert "--max-output-tokens" not in bare


def test_velites_command_legacy_manifest_has_no_compaction_flags() -> None:
    legacy = {key: value for key, value in MANIFEST.items() if key != "config"}
    manifests = [
        legacy,
        MANIFEST,
        {**MANIFEST, "config": None},
        {**MANIFEST, "config": {"unrelated": "value"}},
        _execution(MANIFEST, context_compaction_mode="summary"),
    ]

    for manifest in manifests:
        cmd = _dispatch(manifest)
        assert all(flag not in cmd for flag in COMPACTION_FLAGS)


def test_velites_command_compaction_exact_argv() -> None:
    manifest = {
        **MANIFEST,
        "config": {
            "context_compaction_mode": "summary",
            "context_compaction_trigger_tokens": 120000,
            "context_compaction_keep_turns": 2,
            "context_compaction_failure_policy": "fail",
            "context_compaction_prompt": "P2 must not leak into P1 argv",
            "unrelated": "not a CLI flag",
        },
    }

    cmd = _dispatch(manifest)

    expected = _dispatch(MANIFEST)
    insertion = expected.index("--timeout-seconds")
    expected[insertion:insertion] = [
        "--context-compaction-mode",
        "summary",
        "--context-compaction-trigger-tokens",
        "120000",
        "--context-compaction-keep-turns",
        "2",
        "--context-compaction-failure-policy",
        "fail",
    ]
    assert cmd == expected
    assert "--context-compaction-prompt" not in cmd


@pytest.mark.parametrize(
    ("config", "flag", "value"),
    [
        ({"context_compaction_mode": "off"}, "--context-compaction-mode", "off"),
        (
            {"context_compaction_trigger_tokens": 90000},
            "--context-compaction-trigger-tokens",
            "90000",
        ),
        ({"context_compaction_keep_turns": 4}, "--context-compaction-keep-turns", "4"),
        (
            {"context_compaction_failure_policy": "continue"},
            "--context-compaction-failure-policy",
            "continue",
        ),
    ],
)
def test_velites_command_maps_only_present_compaction_keys(
    config: dict, flag: str, value: str
) -> None:
    cmd = _dispatch({**MANIFEST, "config": config})
    assert cmd[cmd.index(flag) + 1] == value
    assert sum(item in COMPACTION_FLAGS for item in cmd) == 1


@pytest.mark.parametrize(
    "config",
    [
        {"context_compaction_mode": "automatic"},
        {"context_compaction_trigger_tokens": 0},
        {"context_compaction_trigger_tokens": True},
        {"context_compaction_keep_turns": -1},
        {"context_compaction_keep_turns": "3"},
        {"context_compaction_failure_policy": "ignore"},
    ],
)
def test_velites_command_ignores_unresolved_compaction_values(config: dict) -> None:
    cmd = _dispatch({**MANIFEST, "config": config})
    assert all(flag not in cmd for flag in COMPACTION_FLAGS)


@pytest.mark.parametrize(
    ("key", "flag", "maximum"),
    [
        ("context_compaction_trigger_tokens", "--context-compaction-trigger-tokens", 2**64 - 1),
        ("context_compaction_keep_turns", "--context-compaction-keep-turns", 2**32 - 1),
    ],
)
def test_velites_command_matches_compaction_cli_integer_domain(
    key: str, flag: str, maximum: int
) -> None:
    for accepted in (maximum - 1, maximum):
        cmd = _dispatch({**MANIFEST, "config": {key: accepted}})
        assert cmd[cmd.index(flag) + 1] == str(accepted)

    overflow = _dispatch({**MANIFEST, "config": {key: maximum + 1}})
    assert flag not in overflow
    assert all(item not in overflow for item in COMPACTION_FLAGS)


@pytest.mark.parametrize("value", [0, -1, True, "32000", 1.5])
def test_velites_command_ignores_invalid_max_output_tokens(value: object) -> None:
    cmd = _dispatch({**MANIFEST, "config": {"max_output_tokens": value}})
    assert "--max-output-tokens" not in cmd


@pytest.mark.parametrize(
    ("value", "emitted"), [(True, True), (False, False), ("true", False), (1, False)]
)
def test_velites_command_allow_network_only_for_literal_true(value: object, emitted: bool) -> None:
    """#715: the bash tool's network stays isolated unless the node's
    sandbox_network resolved to a literal True."""
    cmd = _dispatch(_execution(MANIFEST, sandbox_network=value))
    assert ("--allow-network" in cmd) is emitted
    # Legacy manifests without the key keep the isolated default.
    assert "--allow-network" not in _dispatch(MANIFEST)


def test_velites_command_omits_empty_optional_flags() -> None:
    manifest = _execution(MANIFEST, provider="", model="", thinking="", timeout_seconds=0)
    cmd = _dispatch(manifest)
    assert "--provider" not in cmd
    assert "--model" not in cmd
    assert "--thinking" not in cmd
    assert "--timeout-seconds" not in cmd


def test_runtime_dispatch_defaults_fail_fast_without_runtime() -> None:
    manifest = {k: v for k, v in MANIFEST.items() if k != "runtime"}
    with pytest.raises(ValueError, match="unknown agent runtime"):
        _dispatch(manifest)


def test_runtime_dispatch_rejects_unknown_runtime() -> None:
    manifest = {**MANIFEST, "runtime": "rust"}
    with pytest.raises(ValueError, match="unknown agent runtime"):
        _dispatch(manifest)


def test_velites_no_sandbox_escape_hatch() -> None:
    # 默认不发 --no-sandbox（沙箱开启）。
    assert "--no-sandbox" not in _dispatch(MANIFEST)
    manifest = _execution(MANIFEST, no_sandbox=True)
    assert "--no-sandbox" in _dispatch(manifest)


def test_render_command_spec_velites_uses_placeholders() -> None:
    spec = render_command_spec(MANIFEST)
    assert spec["version"] == 1
    command = spec["command"]
    assert command[0] == "velites"
    assert "{session_dir}" in command
    assert "{session_name}" in command
    assert any("{skill_dir}" in part for part in command)
    assert "@{prompt_file}" in command
    for flag in PI_ONLY_FLAGS:
        assert flag not in command
    assert command[command.index("--require-output") + 1] == "out.json"


def test_render_command_spec_pi_runtime_uses_pi_argv() -> None:
    manifest = _execution({**MANIFEST, "runtime": "pi"}, binary="pi")
    command = render_command_spec(manifest)["command"]
    assert command[0] == "pi"
    assert "--approve" in command


# --- execution 解析（EXEC-RUNTIME-DISPATCH-001）：runtime 钉死命令构建器 ---


def _node(provider: str = "", model: str = "", thinking: str = "") -> WorkflowNode:
    from server.app.workflows.schema import WorkflowNodeExecution

    return WorkflowNode(
        key="gen",
        label="gen",
        capability="generate",
        execution=WorkflowNodeExecution(provider=provider, model=model, thinking=thinking),
    )


@pytest.mark.no_db
def test_resolve_execution_node_values_win() -> None:
    # #805：新 dispatch 唯一来源是当前 Agent 节点的 execution；stored
    # legacy 默认只在读取历史时物化到节点。
    block = resolve_execution_block(_node("node-provider", "node-model", "low"), "velites")
    assert block == {
        "binary": "velites",
        "provider": "node-provider",
        "model": "node-model",
        "thinking": "low",
        "timeout_seconds": 1800,
        "no_sandbox": False,
        "sandbox_network": False,
    }
    # runtime 直接钉死命令构建器：pi → pi argv。
    assert resolve_execution_block(_node("p", "m"), "pi")["binary"] == "pi"


@pytest.mark.no_db
def test_resolve_execution_requires_provider_and_model() -> None:
    with pytest.raises(ValueError, match="requires a provider"):
        resolve_execution_block(_node(model="m"), "velites")
    with pytest.raises(ValueError, match="requires a model"):
        resolve_execution_block(_node(provider="p"), "velites")


@pytest.mark.no_db
def test_resolve_execution_error_points_only_at_the_agent_node() -> None:
    with pytest.raises(ValueError, match="set execution.provider on this Agent node"):
        resolve_execution_block(_node(), "velites")


@pytest.mark.no_db
def test_resolve_execution_fails_fast_on_unknown_runtime() -> None:
    with pytest.raises(ValueError, match=r"unknown agent runtime 'rust'.*pi, velites"):
        resolve_execution_block(_node("p", "m"), "rust")
