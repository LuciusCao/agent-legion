"""Optional draft-hash predicates for the versioned-entity store (#1636)."""

from __future__ import annotations

import json
from typing import cast

from psycopg import IntegrityError

from server.app.services.job_errors import ConflictError

UNSET_DRAFT_HASH = object()


def serialize_definition(definition: dict) -> str:
    return json.dumps(definition, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def draft_hash_cas(expected_hash: str | None | object) -> tuple[str, tuple[str | None, ...]]:
    if expected_hash is UNSET_DRAFT_HASH:
        return "", ()
    return " and definition_hash is not distinct from %s", (cast(str | None, expected_hash),)


def integrity_conflict(exc: IntegrityError, entity_type: str) -> ConflictError:
    diag = getattr(exc, "diag", None)
    constraint = getattr(diag, "constraint_name", None) if diag is not None else None
    if constraint == "versioned_entities_published_capability":
        return ConflictError(
            f"capability is already published by another {entity_type};"
            " exactly one published entity per capability in the workspace"
        )
    return ConflictError("entity version allocated concurrently; retry")
