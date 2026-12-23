"""Studio Agent request -> full-session human confirmation protocol (#1569).

Scoped callers persist strict intents only. Confirmation rechecks the current
human's roles and business bindings, then reuses the ordinary domain services
with stable request-scoped idempotency identities. No domain write lives here.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

from server.app.auth.studio_agent_workspace_access import current_workspace_role
from server.app.db.rowmap import iso_optional
from server.app.jobs.queries.job_filtering import JobListFilter
from server.app.jobs.queries.package_shares import PackageShareQueries
from server.app.jobs.queries.workspace_release_manifests import release_manifest_hash
from server.app.services import studio_agent_action_support as action_support
from server.app.services import studio_agent_run_requests as run_requests
from server.app.services.job_artifact_names import canonical_downloadable_artifact_names
from server.app.services.job_errors import ConflictError, InvalidOperationError, NotFoundError
from server.app.services.job_selection_resolver import EmptyJobSelectionError
from server.app.services.studio_agent_acceptance_reads import accepted
from server.app.services.studio_agent_action_support import _payload_hash as _payload_hash
from server.app.services.studio_agent_authoring_requests import (
    AUTHORING_ACTION_KINDS,
    AUTHORING_PRE_EFFECT_ERRORS,
    StudioAgentAuthoringRequests,
)
from server.app.services.studio_agent_cross_workspace_reads import has_control_characters
from server.app.services.studio_agent_node_codes import StudioAgentNodeCodeTools
from server.app.services.studio_agent_release_reads import StudioAgentReleaseReads
from server.app.services.workspace_release_manifests import WorkspaceReleaseManifestsService

_ROLE_RANK = {"viewer": 1, "editor": 2, "admin": 3}
_ACTION_KINDS = AUTHORING_ACTION_KINDS | {"node_code_publish"}


_NODE_CODE_CONFLICT = action_support.NodeCodePublishConflictError
_PRE_EFFECT = AUTHORING_PRE_EFFECT_ERRORS + (EmptyJobSelectionError, _NODE_CODE_CONFLICT)


class StudioAgentActionRequestForbiddenError(Exception):
    pass


class StudioAgentActionRequestsService:
    def __init__(
        self,
        job_db: Any,
        job_packages: Any,
        run_service: Any,
        package_shares: Any,
        action_validator: Callable[[Any], Any],
        settings: Any,
    ) -> None:
        self._job_db = job_db
        self._job_packages = job_packages
        self._package_shares = package_shares
        self._action_validator = action_validator
        self._reads = StudioAgentReleaseReads(job_db, job_packages, run_service)
        self._runs = run_requests.StudioAgentRunRequests(job_db, run_service)
        self._authoring = StudioAgentAuthoringRequests(job_db, settings)
        self._node_codes = StudioAgentNodeCodeTools(job_db, settings)

    def _domain(self, action) -> StudioAgentAuthoringRequests | StudioAgentNodeCodeTools:
        return self._node_codes if action["kind"] == "node_code_publish" else self._authoring

    def _canonical_action(self, value: Any) -> tuple[dict[str, Any], str]:
        action = self._action_validator(value).model_dump(
            mode="json", exclude_none=True, exclude_unset=True
        )
        document = json.dumps(action, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return action, document

    def _role(self, workspace_id: str, user: dict[str, Any], minimum: str) -> None:
        if has_control_characters(workspace_id):
            raise NotFoundError("Workspace not found")
        if self._job_db.get_workspace(workspace_id) is None:
            raise NotFoundError("Workspace not found")
        role = current_workspace_role(self._job_db, workspace_id, user)
        if role is None:
            raise NotFoundError("Workspace not found")
        if _ROLE_RANK.get(role, 0) < _ROLE_RANK[minimum]:
            raise StudioAgentActionRequestForbiddenError("Insufficient workspace role")

    def _authorize(
        self, target_workspace_id: str, action: dict[str, Any], user: dict[str, Any]
    ) -> None:
        self._role(target_workspace_id, user, "editor")
        if action["kind"] == "package_share_create":
            self._role(str(action["source_workspace_id"]), user, "viewer")

    def _action(self, row: dict[str, Any]) -> dict[str, Any]:
        try:
            raw = json.loads(str(row["payload_json"]))
        except (TypeError, json.JSONDecodeError):
            raise ConflictError("Action request payload integrity check failed") from None
        action, _document = self._canonical_action(raw)
        expected = _payload_hash(str(row["target_workspace_id"]), action)
        if action["kind"] != row["kind"] or expected != row["payload_hash"]:
            raise ConflictError("Action request payload integrity check failed")
        return action

    def _record(self, row: dict[str, Any], key: str | None = None) -> dict[str, Any]:
        action = self._action(row)
        result = json.loads(row["result_json"] or "{}") if row["status"] == "confirmed" else None
        return {
            "id": str(row["id"]),
            "target_workspace_id": str(row["target_workspace_id"]),
            "action": action,
            "status": str(row["status"]),
            "version": int(row["version"]),
            "requested_by": str(row["requested_by"]),
            "confirmed_by": str(row["confirmed_by"]) or None,
            "payload_hash": str(row["payload_hash"]),
            "confirmation_key": key if row["confirmation_key"] == key else None,
            "result": result,
            "created_at": iso_optional(row["created_at"]),
            "expires_at": iso_optional(row["expires_at"]),
            "resolved_at": iso_optional(row["resolved_at"]),
        }

    def _get(self, request_id: str) -> dict[str, Any]:
        if has_control_characters(request_id):
            raise NotFoundError("Action request not found")
        row = self._job_db.get_studio_agent_action_request(request_id)
        if row is None:
            raise NotFoundError("Action request not found")
        return dict(row)

    def create(
        self,
        target_workspace_id: str,
        payload: Any,
        user: dict[str, Any],
    ) -> dict[str, Any]:
        action, document = self._canonical_action(payload.action)
        self._authorize(target_workspace_id, action, user)
        key = payload.idempotency_key.strip()
        if not key or has_control_characters(key):
            raise InvalidOperationError("idempotency_key is required without control characters")
        digest = _payload_hash(target_workspace_id, action)
        existing = self._job_db.get_studio_agent_action_request_by_key(
            str(user["id"]), target_workspace_id, action["kind"], key
        )
        if existing is not None:
            if existing["payload_hash"] != digest:
                raise ConflictError("idempotency_key was already used for a different action")
            return self._record(existing)
        self._validate_request(target_workspace_id, action)
        row, created = self._job_db.create_studio_agent_action_request(
            target_workspace_id=target_workspace_id,
            kind=action["kind"],
            requested_by=str(user["id"]),
            idempotency_key=key,
            payload_json=document,
            payload_hash=digest,
            ttl_seconds=payload.ttl_seconds,
        )
        if not created and row["payload_hash"] != digest:
            raise ConflictError("idempotency_key was already used for a different action")
        return self._record(row)

    def get(
        self, target_workspace_id: str, request_id: str, user: dict[str, Any]
    ) -> dict[str, Any]:
        row = self._get(request_id)
        if row["target_workspace_id"] != target_workspace_id or row["requested_by"] != str(
            user["id"]
        ):
            raise NotFoundError("Action request not found")
        self._role(target_workspace_id, user, "viewer")
        record, acceptance = self._record(row), accepted(self, row)
        return record | {"result": acceptance or record["result"]}

    def _validate_request(self, target_workspace_id: str, action: dict[str, Any]) -> None:
        action_support.validate_action_identifiers(action)
        kind = action["kind"]
        if kind in _ACTION_KINDS:
            self._domain(action).validate_request(target_workspace_id, action)
            return
        if kind in ("release_manifest_update", "release_package_create"):
            manifest = self._reads.get_manifest(target_workspace_id)
            revision_key, hash_key = (
                ("expected_revision", "expected_manifest_hash")
                if kind == "release_manifest_update"
                else ("expected_release_manifest_revision", "expected_release_manifest_hash")
            )
            if (
                manifest["revision"] != action[revision_key]
                or manifest["manifest_hash"] != action[hash_key]
            ):
                raise ConflictError("Release manifest revision or hash changed")
            if kind == "release_manifest_update":
                try:
                    canonical_downloadable_artifact_names(action["artifact_names"])
                except ValueError as exc:
                    raise InvalidOperationError(str(exc)) from exc
        elif kind == "package_share_create":
            if target_workspace_id == action["source_workspace_id"]:
                raise InvalidOperationError("Package share target must be another workspace")
            package = self._reads.get_package(
                str(action["source_workspace_id"]), int(action["source_package_id"])
            )
            actual_hash = package["package_manifest_hash"] if package["shareable"] else None
            if actual_hash != action["expected_package_manifest_hash"]:
                raise ConflictError("Package is not shareable or its manifest hash changed")
        elif kind == "run_expansion_resume":
            self._runs.resume_result(target_workspace_id, action, allow_resumed=False)

    def _recovered_result(
        self, row: dict[str, Any], action: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, bool]:
        target = str(row["target_workspace_id"])
        kind = action["kind"]
        if kind in _ACTION_KINDS:
            return self._domain(action).recover(row, action)
        if kind == "release_manifest_update":
            expected_hash = release_manifest_hash(action["artifact_names"])
            history = WorkspaceReleaseManifestsService(self._job_db).list_revisions(target)
            for candidate in history:
                if (
                    int(candidate["revision"]) == int(action["expected_revision"]) + 1
                    and candidate["created_by"]
                    == f"user:{row['confirmed_by']}:studio-agent-action:{row['id']}"
                    and candidate["manifest_hash"] == expected_hash
                ):
                    return {
                        "manifest_revision": int(candidate["revision"]),
                        "manifest_hash": str(candidate["manifest_hash"]),
                    }, True
        elif kind == "release_package_create":
            existing = self._job_db.get_release_package_by_idempotency(
                target, f"studio-agent-action:{row['id']}"
            )
            if existing is not None:
                return None, True
        elif kind == "package_share_create":
            existing = PackageShareQueries(self._job_db).get_by_key(
                str(action["source_workspace_id"]), f"studio-agent-action:{row['id']}"
            )
            if existing is not None:
                if existing["package_manifest_hash"] != action["expected_package_manifest_hash"]:
                    raise ConflictError("Package share binding changed")
                return None, True
        elif kind == "run_expansion_resume":
            recovered = self._runs.recover_resume(target, action)
            return recovered, recovered is not None
        return None, False

    def _preflight(self, row: dict[str, Any], action: dict[str, Any]) -> None:
        target = str(row["target_workspace_id"])
        kind = action["kind"]
        if kind in _ACTION_KINDS:
            self._domain(action).validate_request(str(row["target_workspace_id"]), action)
            return
        if kind == "release_manifest_update":
            manifest = self._reads.get_manifest(target)
            if (
                int(manifest["revision"]) != int(action["expected_revision"])
                or manifest["manifest_hash"] != action["expected_manifest_hash"]
            ):
                raise ConflictError("Release manifest revision or hash changed")
        elif kind == "release_package_create":
            manifest = self._reads.get_manifest(target)
            if (
                int(manifest["revision"]) != int(action["expected_release_manifest_revision"])
                or manifest["manifest_hash"] != action["expected_release_manifest_hash"]
            ):
                raise ConflictError("Release manifest revision or hash changed")
        elif kind == "package_share_create":
            package = self._reads.get_package(
                str(action["source_workspace_id"]), int(action["source_package_id"])
            )
            actual_hash = package["package_manifest_hash"] if package["shareable"] else None
            if actual_hash != action["expected_package_manifest_hash"]:
                raise ConflictError("Package is not shareable or its manifest hash changed")
        elif kind == "run_expansion_resume":
            self._runs.resume_result(target, action, allow_resumed=False)

    def _execute(self, row: dict[str, Any], action: dict[str, Any], recovery: bool = False) -> dict:
        kind = action["kind"]
        target = str(row["target_workspace_id"])
        created_by = f"user:{row['confirmed_by']}:studio-agent-action:{row['id']}"
        if kind == "node_code_publish":
            try:
                return self._node_codes.execute(row, action)
            except (ConflictError, NotFoundError) as exc:
                if recovery:
                    raise
                raise _NODE_CODE_CONFLICT(str(exc)) from exc
        if kind in _ACTION_KINDS:
            return self._domain(action).execute(row, action)
        if kind == "release_manifest_update":
            manifest = WorkspaceReleaseManifestsService(self._job_db).update(
                target,
                artifact_names=list(action["artifact_names"]),
                expected_revision=int(action["expected_revision"]),
                created_by=created_by,
            )
            return {
                "manifest_revision": int(manifest["revision"]),
                "manifest_hash": str(manifest["manifest_hash"]),
            }
        if kind == "release_package_create":
            job_filter = (
                JobListFilter(**action["filter"]) if action.get("filter") is not None else None
            )
            dispatched = self._job_packages.package_dispatch(
                target,
                job_ids=action.get("job_ids"),
                job_filter=job_filter,
                exclude_ids=action.get("exclude_ids", []),
                expected_manifest_revision=action["expected_release_manifest_revision"],
                expected_manifest_hash=action["expected_release_manifest_hash"],
                idempotency_key=f"studio-agent-action:{row['id']}",
                created_by=created_by,
            )
            result = dispatched.get("result")
            operation = dispatched.get("operation")
            package = self._job_db.get_release_package_by_idempotency(
                target, f"studio-agent-action:{row['id']}"
            )
            if result is None and package is None:
                raise RuntimeError("package dispatch returned neither result nor package")
            return {
                "package_id": int(result["package_id"] if result is not None else package["id"]),
                "package_status": (
                    result.get("package_status") if result is not None else package["status"]
                ),
                "package_manifest_hash": (
                    result.get("package_manifest_hash")
                    if result is not None
                    else package.get("package_manifest_hash")
                ),
                "operation_id": str(operation["id"]) if operation is not None else None,
            }
        if kind == "package_share_create":
            if self._package_shares is None:
                raise InvalidOperationError("Package sharing is not configured")
            receipt = self._package_shares.share(
                str(action["source_workspace_id"]),
                int(action["source_package_id"]),
                target_workspace_id=target,
                idempotency_key=f"studio-agent-action:{row['id']}",
                created_by=created_by,
            )
            if receipt["status"] != "ready":
                raise ConflictError("Package share copy is still in progress")
            return {
                "package_id": int(receipt["source_package_id"]),
                "package_manifest_hash": str(receipt["package_manifest_hash"]),
                "share_id": str(receipt["id"]),
                "share_status": str(receipt["status"]),
                "manifest_material_id": str(receipt["manifest_material_id"]),
            }
        if kind == "run_create":
            return self._runs.create(row, action)
        if kind == "run_expansion_resume":
            return self._runs.resume(row, action)
        raise InvalidOperationError("Unsupported action request kind")

    def confirm(self, request_id: str, payload: Any, user: dict[str, Any]) -> dict[str, Any]:
        row = self._get(request_id)
        if row["requested_by"] != str(user["id"]):
            raise NotFoundError("Action request not found")
        action = self._action(row)
        self._authorize(str(row["target_workspace_id"]), action, user)
        confirmation_key = payload.confirmation_key.strip()
        if not confirmation_key or has_control_characters(confirmation_key):
            raise InvalidOperationError("confirmation_key is required without control characters")
        claim_token = uuid.uuid4().hex
        outcome, claimed = self._job_db.claim_studio_agent_action_request(
            request_id,
            payload_hash=payload.expected_payload_hash,
            expected_version=payload.expected_version,
            confirmation_key=confirmation_key,
            confirmer_id=str(user["id"]),
            claim_token=claim_token,
        )
        if outcome == "replayed" and claimed is not None:
            return self._record(claimed, confirmation_key)
        if claimed is None or outcome == "conflict":
            raise ConflictError("Action request cannot be confirmed in its current state")
        effect_started = False
        try:
            with action_support._claim_heartbeat(self._job_db, request_id, claim_token):
                if action["kind"] == "run_create":
                    effect_started = True
                    prepared = self._runs.recover(claimed)
                    if prepared is None:
                        effect_started = False
                        self._runs.preflight(claimed, action)
                        effect_started = True
                        self._runs.mark_accepting(claimed)
                else:
                    effect_started = True
                    prepared, accepted = self._recovered_result(claimed, action)
                    if not accepted:
                        effect_started = False
                        self._preflight(claimed, action)
                        effect_started = True
                        if action["kind"] in _ACTION_KINDS and (
                            action["kind"] != "node_code_publish"
                            or outcome == "claimed"
                            or self._node_codes._service().needs_initialization(claimed)
                        ):
                            marked = self._job_db.mark_studio_agent_action_accepting(
                                request_id,
                                claim_token,
                                metadata=action_support.accepting_metadata(
                                    self._node_codes, row, action
                                ),
                            )
                            if marked is None:
                                raise ConflictError("Action request acceptance was superseded")
                            claimed = marked
                result = (
                    prepared
                    if prepared is not None
                    else self._execute(claimed, action, recovery=outcome == "recovered")
                )
                resolved = self._job_db.resolve_studio_agent_action_request(
                    request_id, claim_token, result
                )
                if resolved is None:
                    current = self._get(request_id)
                    if current["status"] != "confirmed":
                        raise ConflictError("Action request resolution was superseded")
                    return self._record(current, confirmation_key)
                return self._record(resolved, confirmation_key)
        except Exception as exc:
            # #204 broad-except audit: domain pipelines span DB, filesystem and
            # S3 failures. Only the isolated preflight stage is safely retryable;
            # marker recovery, mark_accepting, execution and receipt resolution
            # stay confirming for fail-closed lease recovery. EmptyJobSelectionError,
            # authoring and node-code execute wrappers' proven pre-effect CAS
            # conflicts, size-before-write failures or fully rolled-back validation
            # failures reset to pending; retired workflow payloads have no domain effect.
            # The original exception is always re-raised.
            if not isinstance(exc, run_requests.UnknownRunAcceptanceError) and (
                not effect_started
                or isinstance(exc, _PRE_EFFECT + (action_support.NodeCodePublishSizeError,))
            ):
                self._job_db.rollback_studio_agent_action_request(
                    request_id, claim_token, type(exc).__name__
                )
            raise

    def cancel(self, request_id: str, payload: Any, user: dict[str, Any]) -> dict[str, Any]:
        row = self._get(request_id)
        if row["requested_by"] != str(user["id"]):
            raise NotFoundError("Action request not found")
        action = self._action(row)
        self._authorize(str(row["target_workspace_id"]), action, user)
        if row["status"] == "cancelled" and row["payload_hash"] == payload.expected_payload_hash:
            return self._record(row)
        cancelled = self._job_db.cancel_studio_agent_action_request(
            request_id,
            payload_hash=payload.expected_payload_hash,
            expected_version=payload.expected_version,
        )
        if cancelled is None or cancelled["status"] != "cancelled":
            raise ConflictError("Action request cannot be cancelled in its current state")
        return self._record(cancelled)
