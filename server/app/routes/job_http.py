from typing import Never

from fastapi import HTTPException

from server.app.services.job_errors import (
    ConflictError,
    CustomNodesDisabledError,
    DraftWorkflowKeyMismatchError,
    ForbiddenError,
    InvalidOperationError,
    JobServiceError,
    NotFoundError,
    RetiredWorkflowExecutionError,
    UnsupportedOperationError,
)
from server.app.services.job_log_raw import PayloadTooLargeError
from server.app.services.job_operation_error import JobOperationError
from server.app.services.run_partial_failure import PartialRunCreationError
from server.app.services.skill_editing import SkillEditValidationError

# ``require_workflows_enabled`` retired (#385/#389): the gray-release 404
# gate covered the entire core API surface with no legitimate off state in
# single-node deployments; the API plane is now always available and the
# deployment shape is expressed by code_capacity (0 = pure-remote).


def raise_job_http_error(error: JobServiceError) -> Never:
    if isinstance(error, NotFoundError):
        raise HTTPException(status_code=404, detail=str(error)) from error
    if isinstance(error, ForbiddenError):
        raise HTTPException(status_code=403, detail=str(error)) from error
    if isinstance(error, CustomNodesDisabledError):
        raise HTTPException(status_code=403, detail=str(error)) from error
    if isinstance(error, ConflictError):
        # #633：DraftConflictError 子类的 409 携带结构化 payload。
        raise HTTPException(409, getattr(error, "payload", str(error))) from error
    if isinstance(error, UnsupportedOperationError):
        raise HTTPException(status_code=501, detail=str(error)) from error
    if isinstance(error, PayloadTooLargeError):
        raise HTTPException(status_code=413, detail=str(error)) from error
    # key-mismatch / 退役顶层 execution 是 422，先于 InvalidOperationError 的 400。
    if isinstance(error, (DraftWorkflowKeyMismatchError, RetiredWorkflowExecutionError)):
        raise HTTPException(status_code=422, detail=str(error)) from error
    if isinstance(error, PartialRunCreationError):
        # #467 A3：分块提交下失败可能已创建部分 job——进度必须可见。
        # detail = {message, run_id, created_so_far}
        raise HTTPException(status_code=400, detail=error.partial_detail()) from error
    if isinstance(error, SkillEditValidationError):
        raise HTTPException(
            status_code=422, detail={"message": str(error), "errors": error.errors}
        ) from error
    if isinstance(error, InvalidOperationError):
        raise HTTPException(status_code=400, detail=str(error)) from error
    raise error


def raise_job_operation_error(error: JobOperationError) -> Never:
    """Map a failed/skipped single-job mutation to its HTTP error."""
    status_code = 404 if error.reason_code in ("not_found", "node_not_found") else 400
    raise HTTPException(status_code=status_code, detail=error.failure_detail) from error
