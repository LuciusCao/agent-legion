from __future__ import annotations

import base64
import binascii
import json
import re
import unicodedata
from datetime import datetime
from typing import Any, cast

from server.app.services.job_errors import InvalidOperationError
from server.app.services.workspace_package_contracts import WorkspacePackageLifecycleError
from server.app.storage_paths import ManagedPathError, resolve_data_path

PACKAGE_NAME_MAX_CODE_POINTS = 120
_PACKAGE_ID_QUERY = re.compile(r"#([0-9]+)")
_PACKAGE_ID_MAX_DECIMAL = "9223372036854775807"
_PACKAGE_ID_OVERFLOW = 1 << 63
_CURSOR_FIELDS = {"q", "created_at", "id"}


class PackageNameValidationError(InvalidOperationError, ValueError):
    pass


class WorkspacePackageNotFoundError(WorkspacePackageLifecycleError):
    pass


def normalize_package_name(value: str | None) -> str | None:
    if value is None:
        return None
    name = value.strip()
    if len(name) > PACKAGE_NAME_MAX_CODE_POINTS:
        raise PackageNameValidationError(
            "Package name must contain at most 120 Unicode code points"
        )
    if any(unicodedata.category(character) in {"Cc", "Cs"} for character in name):
        raise PackageNameValidationError(
            "Package name must not contain control or surrogate characters"
        )
    return name


def package_id_query(value: str) -> int | None:
    match = _PACKAGE_ID_QUERY.fullmatch(value)
    digits = match.group(1).lstrip("0") if match is not None else ""
    if not digits:
        return None
    if len(digits) > len(_PACKAGE_ID_MAX_DECIMAL) or (
        len(digits) == len(_PACKAGE_ID_MAX_DECIMAL) and digits > _PACKAGE_ID_MAX_DECIMAL
    ):
        return _PACKAGE_ID_OVERFLOW
    return int(digits)


def encode_package_cursor(q: str, created_at: Any, package_id: int) -> str:
    timestamp = created_at.isoformat() if isinstance(created_at, datetime) else str(created_at)
    document = json.dumps(
        {"q": q, "created_at": timestamp, "id": package_id},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(document).decode("ascii").rstrip("=")


def decode_package_cursor(cursor: str, q: str) -> tuple[datetime, int]:
    try:
        encoded = cursor + "=" * (-len(cursor) % 4)
        document = base64.b64decode(encoded, altchars=b"-_", validate=True)
        payload = json.loads(document)
        if not isinstance(payload, dict) or set(payload) != _CURSOR_FIELDS:
            raise ValueError
        if payload["q"] != q or not isinstance(payload["q"], str):
            raise ValueError
        package_id = payload["id"]
        if (
            isinstance(package_id, bool)
            or not isinstance(package_id, int)
            or not 1 <= package_id <= (1 << 63) - 1
        ):
            raise ValueError
        created_at = datetime.fromisoformat(payload["created_at"])
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise ValueError
    except (
        binascii.Error,
        UnicodeDecodeError,
        json.JSONDecodeError,
        TypeError,
        ValueError,
        OverflowError,
    ):
        raise InvalidOperationError("Invalid package cursor; pass next_cursor unchanged") from None
    return created_at, package_id


def package_history_page(
    records: Any,
    workspace_id: str,
    *,
    limit: int,
    q: str = "",
    cursor: str | None = None,
) -> dict[str, Any]:
    if "\x00" in q:
        raise InvalidOperationError("Package query must not contain NUL")
    decoded = decode_package_cursor(cursor, q) if cursor else None
    packages, has_more = records.job_db.list_workspace_package_history(
        workspace_id, limit=limit, q=q, cursor=decoded
    )
    packages = [records.reconcile(package) for package in packages]
    next_cursor = (
        encode_package_cursor(q, packages[-1]["created_at"], int(packages[-1]["id"]))
        if has_more and packages
        else None
    )
    return {"packages": packages, "next_cursor": next_cursor}


def package_history_item(package: dict[str, Any], settings: Any) -> dict[str, Any] | None:
    projected = dict(package)
    if "job_count" in projected:
        projected["video_count"] = projected.pop("job_count")
    stored_path = projected.get("path") or ""
    if not stored_path:
        return projected
    try:
        resolved = resolve_data_path(stored_path, settings.data_dir, allow_missing=True)
    except ManagedPathError:
        return None
    workspace_root = settings.packages_dir / f"workspace-{projected['workspace_id']}"
    if not resolved.is_relative_to(workspace_root.resolve()):
        return None
    projected["path"] = str(resolved)
    return projected


def update_package_identity(
    service: Any,
    workspace_id: str,
    package_id: int,
    *,
    name: str | None = None,
    locked: bool | None = None,
) -> dict[str, Any]:
    name = normalize_package_name(name)
    package, package_path = service._resolve_workspace_package_path(workspace_id, package_id)
    service._require_legacy_file(package, package_path)
    updated = service.job_db.update_workspace_package(
        workspace_id,
        package_id,
        name=name,
        locked=None if locked is None else int(locked),
    )
    if updated is None:
        raise WorkspacePackageNotFoundError(f"Package {package_id} not found")
    return cast(dict[str, Any], updated)
