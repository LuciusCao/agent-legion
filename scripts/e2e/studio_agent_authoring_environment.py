"""Add #1636 authoring data to the running isolated expansion environment."""

from __future__ import annotations

import json

from scripts.e2e._studio_agent_authoring_seed import (
    seed_studio_agent_authoring_environment,
)
from scripts.e2e.run_expansion_environment import RUNTIME_PATH, _write_runtime


def main() -> int:
    runtime = json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))
    if runtime["studio"].get("authoring"):
        raise RuntimeError("Target-authoring acceptance data already exists")
    runtime["studio"]["authoring"] = seed_studio_agent_authoring_environment(
        RUNTIME_PATH.parents[2],
        runtime["backend_url"],
        runtime["seed"],
        runtime["studio"],
        admin_username=runtime["admin"]["username"],
        admin_password=runtime["admin"]["password"],
        editor_username=runtime["editor"]["username"],
        editor_password=runtime["editor"]["password"],
    )
    _write_runtime(runtime)
    print("Target-authoring acceptance data ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
