import json
from pathlib import Path

from workspace_libs.node_sdk import NodeContext, entrypoint


@entrypoint
def run(ctx: NodeContext) -> None:
    candidate = ctx.batch_payload["task_candidates"][0]
    if candidate["type"] == "bundle":
        items = []
    elif ctx.config.get("invalid_descriptor"):
        raise RuntimeError("review planning failure marker")
    else:
        material = ctx.material or {}
        document = json.loads(Path(str(material["path"])).read_text(encoding="utf-8"))
        variant_count = int(ctx.config.get("variant_count", 3))
        variant_prefix = str(ctx.config.get("variant_prefix", "variant"))
        items = [
            {
                "source_job_id": source_job["job_id"],
                "title": f"第 {index + 1} 项 · {variant_prefix}",
                "params": {
                    "variant": f"{variant_prefix}-{index + 1}",
                    "ordinal": index,
                    "delay_seconds": int(ctx.config.get("consume_delay_seconds", 0)),
                },
            }
            for source_job in document["jobs"]
            for index in range(variant_count)
        ]
    ctx.artifacts.write_json(
        "run_items.json", {"format": "agent-legion-run-items-v1", "items": items}
    )
