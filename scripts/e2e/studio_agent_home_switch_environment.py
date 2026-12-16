"""Add an independent Home-switch session to the isolated acceptance runtime."""

from __future__ import annotations

import json

from scripts.e2e._studio_agent_home_switch_seed import (
    seed_studio_agent_home_switch_environment,
)
from scripts.e2e.run_expansion_environment import RUNTIME_PATH, _write_runtime


def main() -> int:
    runtime = json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))
    if runtime["studio"].get("home_switch"):
        raise RuntimeError("Home-switch acceptance data already exists")
    runtime["studio"]["home_switch"] = seed_studio_agent_home_switch_environment(
        RUNTIME_PATH.parents[2],
        runtime["backend_url"],
        runtime["studio"],
        admin_username=runtime["admin"]["username"],
        admin_password=runtime["admin"]["password"],
        editor_username=runtime["editor"]["username"],
        editor_password=runtime["editor"]["password"],
    )
    _write_runtime(runtime)
    print("Home-switch acceptance data ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
