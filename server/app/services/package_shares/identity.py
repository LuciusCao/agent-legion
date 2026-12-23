"""Canonical material/bundle identity shared by authorization and run resolution."""

from __future__ import annotations

from typing import Any


def canonical_run_item_id(item: dict[str, Any], item_type: str) -> str:
    return str(item.get(f"{item_type}_id") or "").strip()


def canonical_run_item_inputs(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {"type": str(item["type"]), "id": canonical_run_item_id(item, str(item["type"]))}
        for item in items
        if item.get("type") in {"material", "bundle"}
    ]
