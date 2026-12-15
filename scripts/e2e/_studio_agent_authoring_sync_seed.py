"""Shared-source mappings exercised by the target Skill version browser preview."""

import json
from pathlib import Path

from server.app.services.skill_shared_swap import write_shared_materials


def seed_skill_shared_sync(skill_repo: Path) -> None:
    (skill_repo / "references" / "shared-existing.md").write_text(
        "Skill 旧共享副本\n", encoding="utf-8"
    )
    (skill_repo / "references" / "shared-same.md").write_text("已同步内容\n", encoding="utf-8")
    mapping = {
        "version": 1,
        "materials": [
            {"source": "references/shared-existing.md", "skills": ["review"]},
            {"source": "scripts/shared-new.py", "skills": ["review"]},
            {"source": "references/shared-same.md", "skills": ["review"]},
        ],
    }
    write_shared_materials(
        skill_repo.parent / "_shared",
        [
            ("map.json", json.dumps(mapping, separators=(",", ":"))),
            ("references/shared-existing.md", "共享源覆盖内容\n"),
            ("scripts/shared-new.py", "SYNCED = True\n"),
            ("references/shared-same.md", "已同步内容\n"),
            ("references/old.md", "这份共享参考将在建议中删除\n"),
        ],
        skill_repo.parents[1],
    )
