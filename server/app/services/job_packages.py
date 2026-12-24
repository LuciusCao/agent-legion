from __future__ import annotations

from typing import Any, cast

from server.app.jobs import JobQueries
from server.app.services.package_identity import package_history_page
from server.app.services.release_package_build import (
    ReleasePackageBuildService,
    job_result,
    package_output,
)
from server.app.services.release_package_dispatch import ReleasePackageDispatchService
from server.app.services.release_package_intake import ReleasePackageIntakeService
from server.app.services.release_package_objects import ReleasePackageObjectService
from server.app.services.release_package_records import ReleasePackageRecordService
from server.app.services.workspace_package_clear_packed import WorkspacePackageClearPackedMixin
from server.app.services.workspace_package_contracts import JobPackageResult
from server.app.services.workspace_package_lifecycle import (
    WorkspacePackageLifecycleMixin,
    WorkspacePackageLockedError,  # noqa: F401
    WorkspacePackageNotFoundError,  # noqa: F401
)
from server.app.settings import Settings


class JobPackageService(WorkspacePackageClearPackedMixin, WorkspacePackageLifecycleMixin):
    def __init__(self, job_db: JobQueries, settings: Settings, object_store: Any = None) -> None:
        self.job_db = job_db
        self.settings = settings
        self.object_store = object_store
        self.intake = ReleasePackageIntakeService(job_db, settings, object_store)
        self.objects = ReleasePackageObjectService(settings, object_store)
        self.builder = ReleasePackageBuildService(job_db, settings, self.objects)
        self.dispatcher = ReleasePackageDispatchService(job_db, self.builder)
        self.records = ReleasePackageRecordService(job_db, self.builder)

    def list_workspace_packages(self, workspace_id: str, limit: int = 10) -> list[dict[str, Any]]:
        return self.records.list(workspace_id, limit)

    def list_workspace_package_page(self, workspace_id: str, **kwargs: Any) -> dict[str, Any]:
        return package_history_page(self.records, workspace_id, **kwargs)

    @staticmethod
    def _package_result(package: dict[str, Any]) -> JobPackageResult:
        results = [job_result(job) for job in package.pop("_jobs")]
        output = package_output(package)
        return cast(
            JobPackageResult,
            {
                "results": results,
                "succeeded_count": sum(result["status"] == "succeeded" for result in results),
                "failed_count": sum(result["status"] != "succeeded" for result in results),
                "package_id": output["package_id"],
                "package_status": output["package_status"],
                "package_manifest_hash": output["package_manifest_hash"],
                "package_filename": output["package_filename"],
                "download_url": output["download_url"],
            },
        )

    def _result_for_package(self, package: dict[str, Any]) -> JobPackageResult:
        package = dict(package)
        package["_jobs"] = self.job_db.list_release_package_jobs(int(package["id"]))
        return self._package_result(package)

    def package(
        self, workspace_id: str, job_ids: list[str] | None = None, **kwargs: Any
    ) -> JobPackageResult:
        accepted = self.intake.accept(
            workspace_id,
            job_ids=job_ids,
            job_filter=kwargs.get("job_filter"),
            exclude_ids=kwargs.get("exclude_ids") or (),
            expected_manifest_revision=kwargs.get("expected_manifest_revision"),
            expected_manifest_hash=kwargs.get("expected_manifest_hash"),
            idempotency_key=kwargs.get("idempotency_key"),
            created_by=str(kwargs.get("created_by") or "user:legacy"),
            name=kwargs.get("name"),
        )
        built = self.builder.build(workspace_id, int(accepted["package"]["id"]))
        return self._result_for_package(built)

    def _dispatch_result(
        self, workspace_id: str, accepted: dict[str, Any], created_by: str
    ) -> dict[str, Any]:
        dispatched = self.dispatcher.dispatch(workspace_id, accepted, created_by)
        package = dispatched["package"]
        return {
            "operation": dispatched["operation"],
            "result": self._result_for_package(package) if package is not None else None,
        }

    def package_dispatch(
        self,
        workspace_id: str,
        *,
        job_ids: list[str] | None,
        job_filter: Any = None,
        exclude_ids: Any = (),
        expected_manifest_revision: int | None = None,
        expected_manifest_hash: str | None = None,
        idempotency_key: str | None,
        created_by: str,
        name: str | None = None,
    ) -> dict[str, Any]:
        accepted = self.intake.accept(
            workspace_id,
            job_ids=job_ids,
            job_filter=job_filter,
            exclude_ids=exclude_ids,
            expected_manifest_revision=expected_manifest_revision,
            expected_manifest_hash=expected_manifest_hash,
            idempotency_key=idempotency_key,
            created_by=created_by,
            name=name,
        )
        return self._dispatch_result(workspace_id, accepted, created_by)

    def retry_package_dispatch(
        self,
        workspace_id: str,
        package_id: int,
        *,
        idempotency_key: str | None,
        created_by: str,
    ) -> dict[str, Any]:
        accepted = self.intake.accept_retry(
            workspace_id, package_id, idempotency_key=idempotency_key, created_by=created_by
        )
        return self._dispatch_result(workspace_id, accepted, created_by)

    def build_operation_chunk(
        self, workspace_id: str, package_id: int, job_ids: list[str]
    ) -> list[dict[str, Any]]:
        return cast(
            list[dict[str, Any]], self.builder.build_chunk(workspace_id, package_id, job_ids)
        )

    def complete_operation(self, workspace_id: str, package_id: int) -> dict[str, Any]:
        return package_output(self.builder.finalize(workspace_id, package_id))

    def cancel_operation(self, workspace_id: str, package_id: int) -> None:
        self.builder.cancel(workspace_id, package_id)

    def fail_operation(self, workspace_id: str, package_id: int, message: str) -> None:
        self.builder.fail(workspace_id, package_id, message)

    def get_release_package(self, workspace_id: str, package_id: int) -> dict[str, Any]:
        return self.records.get(workspace_id, package_id)

    release_package_record = staticmethod(ReleasePackageRecordService.record)

    def release_jobs_page(
        self, workspace_id: str, package_id: int, *, limit: int, after_seq: int | None
    ) -> dict[str, Any]:
        return self.records.jobs_page(workspace_id, package_id, limit=limit, after_seq=after_seq)

    def release_items_page(
        self, workspace_id: str, package_id: int, *, limit: int, after_seq: int | None
    ) -> dict[str, Any]:
        return self.records.items_page(workspace_id, package_id, limit=limit, after_seq=after_seq)
