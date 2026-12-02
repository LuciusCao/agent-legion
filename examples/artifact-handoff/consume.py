import hashlib
import time
from pathlib import Path

from workspace_libs.node_sdk import NodeContext, entrypoint


@entrypoint
def run(ctx: NodeContext) -> None:
    candidate = ctx.batch_payload["task_candidates"][0]
    payload = (Path(str(ctx.material["path"])) / "source_result.json").read_bytes()
    delay = int(candidate.get("params", {}).get("delay_seconds", 0))
    if delay > 0:
        time.sleep(delay)
    ctx.artifacts.write_json(
        "output.json",
        {
            "content_hash": hashlib.sha256(payload).hexdigest(),
            "params": candidate.get("params", {}),
        },
    )
