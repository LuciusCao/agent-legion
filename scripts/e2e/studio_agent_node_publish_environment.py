"""Add #1659 real-MCP node-publish data to the isolated expansion environment."""

from __future__ import annotations

import json

from scripts.e2e._studio_agent_node_publish_seed import (
    seed_studio_agent_node_publish_environment,
)
from scripts.e2e.run_expansion_environment import RUNTIME_PATH, _write_runtime


def main() -> int:
    runtime = json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))
    if runtime["studio"].get("node_publish"):
        raise RuntimeError("Node-publish acceptance data already exists")
    runtime["studio"]["node_publish"] = seed_studio_agent_node_publish_environment(
        RUNTIME_PATH.parents[2],
        runtime["backend_url"],
        runtime["studio"],
        admin_username=runtime["admin"]["username"],
        admin_password=runtime["admin"]["password"],
        editor_username=runtime["editor"]["username"],
        editor_password=runtime["editor"]["password"],
    )
    _write_runtime(runtime)
    print("Real-MCP node-publish acceptance data ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
