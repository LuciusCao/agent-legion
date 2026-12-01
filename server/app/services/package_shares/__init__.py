"""Cross-workspace immutable-package sharing (#1548)."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from server.app.services.package_shares.service import (
        PackageShareCopyError,
        PackageSharesService,
        PackageShareStorageUnavailableError,
    )

__all__ = [
    "PackageShareCopyError",
    "PackageSharesService",
    "PackageShareStorageUnavailableError",
]


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(name)
    from server.app.services.package_shares import service

    return getattr(service, name)
