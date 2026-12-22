"""velites runtime 的 headless 命令构建（docs/architecture/velites-harness.md §6/§9）。

与 pi runtime 的 argv 差异（velites CLI 见 ``velites/src/cli.rs``，未知 flag 硬报错）：

- 去掉 pi 专属 flag（``--no-context-files`` / ``--no-extensions`` /
  ``--no-prompt-templates`` / ``--no-skills`` / ``--approve``）：velites 零自动发现，
  上下文来源仅 system-prompt/skill/prompt 三者，无对应概念；
- 新增 ``--require-output``：manifest ``expected_outputs`` 逐条下发，驱动 harness
  输出自检与 ``outputs_validation`` 事件；
- 预算 flag ``--max-turns`` / ``--max-tokens`` 取自节点可调参数解析链
  （config_schema defaults → 节点 config → workspace 覆盖，intake 冻结后经
  ``manifest["config"]`` 下发，CONFIG-MANIFEST-001 白名单内）；节点未配置则不发，
  这里不硬编码默认值；
- ``--max-output-tokens``（#952）同一解析链的节点 ``max_output_tokens``：单次模型
  调用的输出上限（thinking 计入其中），覆盖 Worker 本机 models.json 的
  ``maxOutputTokens``；与累计预算 ``max_tokens`` 是两回事；
- 上下文压缩四个 P1 键 ``context_compaction_mode`` / ``trigger_tokens`` /
  ``keep_turns`` / ``failure_policy`` 同样只从 manifest config 逐键映射；缺省不补
  off 或其他默认值，旧 manifest/replay 因而保持原 argv；
- ``--allow-network``（#715）：仅当 manifest ``execution.sandbox_network`` 为字面
  ``True``（节点保留键 ``sandbox_network`` 的 dispatch 解析值）时下发；缺省即
  velites bash 工具网络隔离；
- ``--timeout-seconds`` 与 capability timeout（执行方的外层 kill 时限）取同一值：
  harness 内层 deadline 到期先给模型一个 wrap-up turn 收尾，Host SIGTERM 兜底，
  velites 对 SIGTERM 优雅退出（``agent_end{reason: cancelled}`` + exit 0）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from server.app.workflows.agent_material import (
    MATERIAL_MANIFEST_KEY,
    MATERIAL_PATH_PLACEHOLDER,
)


def build_velites_command(
    manifest: dict[str, Any],
    *,
    skill_dir: Path,
    session_dir: Path,
    session_name: str,
    prompt_file: Path,
    prompt_instruction: str,
) -> list[str]:
    """Build the velites CLI argv for one workflow node run."""
    execution = manifest["execution"]
    cmd: list[str] = [
        str(execution.get("binary") or "velites"),
        "--mode",
        "json",
        "--session-dir",
        str(session_dir),
        "--name",
        session_name,
        "--skill",
        str(skill_dir),
        "--tools",
        ",".join(manifest["tools"]),
    ]
    provider = str(execution.get("provider") or "")
    if provider:
        # Provider is a stable control-plane identity and the models.json key;
        # never collapse named providers into a generic gateway label.
        cmd.extend(["--provider", provider])
    for flag, key in (("--model", "model"), ("--thinking", "thinking")):
        value = str(execution.get(key) or "")
        if value:
            cmd.extend([flag, value])
    if isinstance(node_config := manifest.get("config"), dict):
        # Tuple rules are exact enums; numeric rules are inclusive upper bounds (None = unbounded).
        for flag, r in (
            ("--max-turns", None),
            ("--max-tokens", None),
            ("--max-output-tokens", None),
            ("--context-compaction-mode", ("off", "summary")),
            ("--context-compaction-trigger-tokens", 2**64 - 1),
            ("--context-compaction-keep-turns", 2**32 - 1),
            ("--context-compaction-failure-policy", ("continue", "fail")),
        ):
            v = node_config.get(flag[2:].replace("-", "_"))
            if v in r if isinstance(r, tuple) else type(v) is int and 0 < v <= (r or v):
                cmd.extend([flag, str(v)])
    timeout = execution.get("timeout_seconds")
    if isinstance(timeout, int) and not isinstance(timeout, bool) and timeout > 0:
        cmd.extend(["--timeout-seconds", str(timeout)])
    if execution.get("no_sandbox"):
        cmd.append("--no-sandbox")
    if execution.get("sandbox_network") is True:
        # #715: the bash tool's network is denied by default (same as the
        # code sandbox); only the node's explicit sandbox_network opts in.
        cmd.append("--allow-network")
    material = manifest.get(MATERIAL_MANIFEST_KEY)
    if material is not None:
        cmd.extend(
            [
                "--material",
                MATERIAL_PATH_PLACEHOLDER,
                "--material-id",
                str(material["material_id"]),
                "--material-sha256",
                str(material["sha256"]),
                "--material-size-bytes",
                str(material["size_bytes"]),
            ]
        )
    for output in manifest.get("expected_outputs") or []:
        cmd.extend(["--require-output", str(output)])
    cmd.extend([f"@{prompt_file}", prompt_instruction])
    return cmd
