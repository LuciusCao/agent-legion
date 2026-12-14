"""Request-scoped, expected-HEAD skill versions for confirmed actions (#1636)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from server.app.services import skill_repo
from server.app.services.job_errors import ConflictError, NotFoundError
from server.app.services.skill_editing import SkillEditingService, SkillFileWrite
from server.app.services.skill_repo_edit import edit_lock_for
from server.app.services.skill_save_guards import check_tag

_TRAILER = "Studio-Agent-Action"


def _action_message(message: str, request_id: str) -> str:
    return f"{message.rstrip()}\n\n{_TRAILER}: {request_id}\n"


class StudioAgentSkillVersions(SkillEditingService):
    """Adds action identity recovery without changing ordinary skill saves."""

    def _head(self, skill_key: str, repo_dir: Path) -> str:
        if not skill_repo.is_git_repo(repo_dir):
            raise NotFoundError(f"Skill {skill_key!r} has no in-place git repository")
        head = skill_repo.head_commit(repo_dir)
        if head is None:
            raise NotFoundError(f"Skill {skill_key!r} repo has no commits yet")
        return head

    def preflight_version(self, skill_key: str, new_tag: str, expected_head: str) -> None:
        repo_dir = self._skill_dir(skill_key)
        with edit_lock_for(repo_dir, self.base_dir, self._runs_dir):
            if self._head(skill_key, repo_dir) != expected_head:
                raise ConflictError(f"Skill {skill_key!r} HEAD changed; reload and retry")
            check_tag(self._git, skill_key, repo_dir, new_tag)

    def _recover_locked(
        self, repo_dir: Path, new_tag: str, expected_head: str, request_id: str
    ) -> str | None:
        head = skill_repo.head_commit(repo_dir)
        tagged = skill_repo.resolve_tag(repo_dir, new_tag)
        candidate = tagged or head
        if candidate is None:
            return None
        metadata = self._git(
            repo_dir,
            ["show", "-s", "--format=%H%x00%P%x00%B", candidate],
            check=False,
        )
        if metadata.returncode != 0:
            return None
        try:
            commit, parents, message = metadata.stdout.split("\x00", 2)
        except ValueError:
            return None
        marker = f"{_TRAILER}: {request_id}"
        if marker not in message.splitlines():
            return None
        if commit != candidate or parents.split() != [expected_head]:
            raise ConflictError("Skill action recovery binding changed")
        if tagged is not None and head == expected_head:
            raise ConflictError("Skill action tag exists but HEAD is still the expected base")
        if tagged is None:
            if new_tag.startswith("-"):
                raise ConflictError("Skill action recovery tag is invalid")
            self._git(repo_dir, ["tag", new_tag])
        return commit

    def recover_action_version(
        self, skill_key: str, new_tag: str, expected_head: str, request_id: str
    ) -> dict[str, str | None]:
        repo_dir = self._skill_dir(skill_key)
        with edit_lock_for(repo_dir, self.base_dir, self._runs_dir):
            commit = self._recover_locked(repo_dir, new_tag, expected_head, request_id)
            return {"head": skill_repo.head_commit(repo_dir), "commit": commit}

    def save_action_version(
        self,
        skill_key: str,
        files: list[SkillFileWrite],
        new_tag: str,
        message: str,
        *,
        expected_head: str,
        request_id: str,
    ) -> dict[str, Any]:
        repo_dir = self._skill_dir(skill_key)
        with edit_lock_for(repo_dir, self.base_dir, self._runs_dir):
            recovered = self._recover_locked(repo_dir, new_tag, expected_head, request_id)
            if recovered is not None:
                return {
                    "key": skill_key,
                    "tag": new_tag,
                    "commit": recovered,
                    "files": [],
                    "synced_files": [],
                    "warnings": [],
                }
            if self._head(skill_key, repo_dir) != expected_head:
                raise ConflictError(f"Skill {skill_key!r} HEAD changed; reload and retry")
            return self._save_version_locked(
                skill_key,
                repo_dir,
                files,
                new_tag,
                _action_message(message, request_id),
            )
