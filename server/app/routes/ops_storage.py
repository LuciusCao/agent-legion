"""Admin-only read-only storage metrics endpoint; no execution or maintenance side effects."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from server.app.auth.dependencies import require_admin
from server.app.configuration.storage_metrics import StorageMetricsConfig
from server.app.routes.ops_storage_contracts import OpsStorageResponse
from server.app.services.ops_metrics.storage import StorageMetricsService
from server.app.settings import Settings


def create_ops_storage_router(settings: Settings) -> APIRouter:
    config = StorageMetricsConfig.from_env(
        default_sample_file=settings.data_dir / "host-metrics" / "sample.json"
    )
    service = StorageMetricsService(settings, config=config)
    router = APIRouter()

    @router.get("/ops/storage", response_model=OpsStorageResponse)
    def get_ops_storage(
        _admin: Annotated[dict[str, Any], Depends(require_admin)],
    ) -> OpsStorageResponse:
        return OpsStorageResponse(**service.snapshot())

    return router
