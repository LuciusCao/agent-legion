"""Shared control-character rejection for external resource identifiers."""

from __future__ import annotations

from server.app.services.job_errors import NotFoundError


def has_control_characters(value: str) -> bool:
    return any(ord(character) < 0x20 or character == "\x7f" for character in value)


def is_utf8_encodable(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def require_valid_skill_key(skill_key: str) -> None:
    if has_control_characters(skill_key):
        raise NotFoundError("Invalid skill key")


def require_valid_skill_ref(ref: str | None) -> None:
    if ref is not None and has_control_characters(ref):
        raise NotFoundError("Skill tag not found")


def require_valid_skill_read(skill_key: str, ref: str | None) -> None:
    require_valid_skill_key(skill_key)
    require_valid_skill_ref(ref)
