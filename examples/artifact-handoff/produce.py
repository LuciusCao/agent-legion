from pathlib import Path

from workspace_libs.node_sdk import NodeContext, entrypoint


@entrypoint
def run(ctx: NodeContext) -> None:
    material = ctx.material or {}
    source_text = Path(str(material["path"])).read_text(encoding="utf-8")
    ctx.artifacts.write_json("source_result.json", {"source_text": source_text})
