"""Package-share public route registration."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from fastapi import APIRouter

from .package_shares import create_package_shares_router

if TYPE_CHECKING:
    from .deps import RouterDeps


def register_package_shares(
    router: APIRouter,
    deps: RouterDeps,
    create_shares_router: Callable[[RouterDeps], APIRouter] | None = None,
) -> None:
    factory = create_shares_router or create_package_shares_router
    router.include_router(factory(deps))
