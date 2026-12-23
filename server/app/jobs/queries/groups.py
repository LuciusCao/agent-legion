"""Domain-grouped mixins composing the JobQueries facade (issue #195).

JobQueries previously declared 18 flat mixins; this module groups them into
five domain facades so the composition reads by domain. Linearization order
is adjusted by the grouping, but method resolution is unaffected: zero
attribute-name collisions, no ``super()`` — every public method resolves to
the same function object as before the regrouping."""

from __future__ import annotations

from server.app.jobs.atomic_mutations import AtomicJobMutationsMixin
from server.app.jobs.execution_control import JobExecutionControlMixin
from server.app.jobs.queries.agent_definition_reads import AgentDefinitionReadQueriesMixin  # #932
from server.app.jobs.queries.approval_decisions import ApprovalDecisionQueriesMixin
from server.app.jobs.queries.auth import AuthQueriesMixin
from server.app.jobs.queries.batch import RunQueriesMixin
from server.app.jobs.queries.execution_retention import ExecutionRetentionQueriesMixin
from server.app.jobs.queries.external_connections import ExternalConnectionKeyQueriesMixin
from server.app.jobs.queries.failed_node_runs import FailedNodeRunQueriesMixin
from server.app.jobs.queries.global_settings import GlobalSettingsKVQueriesMixin
from server.app.jobs.queries.job_artifact_keys import JobArtifactKeyQueriesMixin
from server.app.jobs.queries.job_keys import JobKeyQueriesMixin
from server.app.jobs.queries.job_label_catalog import JobLabelCatalogQueriesMixin
from server.app.jobs.queries.job_nodes import JobNodeQueriesMixin
from server.app.jobs.queries.job_rerun_states import JobRerunStateQueriesMixin
from server.app.jobs.queries.job_scan_delta import JobScanDeltaMixin
from server.app.jobs.queries.job_scan_marks import JobScanMarksMixin
from server.app.jobs.queries.material_inline import InlineMaterialQueriesMixin
from server.app.jobs.queries.path_hygiene import PathHygieneQueriesMixin
from server.app.jobs.queries.quality_replays import QualityReplayQueriesMixin
from server.app.jobs.queries.run_item_probes import RunItemProbeQueriesMixin
from server.app.jobs.queries.runtime_profile import RuntimeProfileQueriesMixin
from server.app.jobs.queries.scoped_token_management import ScopedTokenManagementQueriesMixin
from server.app.jobs.queries.scoped_tokens import ScopedTokenQueriesMixin
from server.app.jobs.queries.status import JobStatusQueriesMixin
from server.app.jobs.queries.studio_chat import StudioChatQueriesMixin
from server.app.jobs.queries.studio_chat_admission import StudioChatAdmissionQueriesMixin
from server.app.jobs.queries.studio_publish_requests import StudioPublishRequestQueriesMixin  # #416
from server.app.jobs.queries.sweep_guard import SweepGuardQueriesMixin
from server.app.jobs.queries.upgrade_impl_identity import UpgradeImplIdentityQueriesMixin  # #645
from server.app.jobs.queries.upgrade_staging import UpgradeStagingQueriesMixin  # #645
from server.app.jobs.queries.workflow_draft_cas import WorkflowDraftCasQueriesMixin
from server.app.jobs.queries.workflow_drafts import WorkflowDraftQueriesMixin
from server.app.jobs.queries.workflow_revisions import WorkflowRevisionQueriesMixin
from server.app.jobs.queries.workspace import WorkspaceQueriesMixin
from server.app.jobs.queries.workspace_api_tokens import WorkspaceApiTokenQueriesMixin  # #626
from server.app.jobs.queries.workspace_packages import WorkspacePackageQueriesMixin


class IdentityQueriesMixin(
    AuthQueriesMixin,
    ScopedTokenQueriesMixin,
    ScopedTokenManagementQueriesMixin,
    WorkspaceApiTokenQueriesMixin,
    GlobalSettingsKVQueriesMixin,
):
    """Auth, scoped tokens, workspace API intake tokens, and global_settings
    KV documents (#281, #626)."""


class WorkspaceDomainQueriesMixin(
    WorkflowDraftQueriesMixin,
    WorkflowDraftCasQueriesMixin,
    WorkspacePackageQueriesMixin,
    WorkspaceQueriesMixin,
    # Subclasses ConnectionQueriesMixin, so it need not be listed separately.
    ExternalConnectionKeyQueriesMixin,
    AgentDefinitionReadQueriesMixin,
):
    """Workspace lifecycle, packages, agent routes and catalog reads, drafts, and connections."""


class RunDomainQueriesMixin(
    RunQueriesMixin,
    JobLabelCatalogQueriesMixin,
    RunItemProbeQueriesMixin,
    InlineMaterialQueriesMixin,
    JobNodeQueriesMixin,
    JobRerunStateQueriesMixin,
    FailedNodeRunQueriesMixin,
    JobScanDeltaMixin,
    JobScanMarksMixin,
    JobStatusQueriesMixin,
    JobKeyQueriesMixin,
    JobArtifactKeyQueriesMixin,
    SweepGuardQueriesMixin,
    QualityReplayQueriesMixin,
    ApprovalDecisionQueriesMixin,
    RuntimeProfileQueriesMixin,
    ExecutionRetentionQueriesMixin,
    PathHygieneQueriesMixin,
    AtomicJobMutationsMixin,
    UpgradeStagingQueriesMixin,
    UpgradeImplIdentityQueriesMixin,
    JobExecutionControlMixin,
):
    """Runs, jobs, nodes, scans, reruns, quality replays, approvals, retention, and execution control."""


class StudioChatDomainQueriesMixin(
    StudioChatQueriesMixin, StudioChatAdmissionQueriesMixin, StudioPublishRequestQueriesMixin
):
    """Studio chat sessions/messages + agent publish requests (#416)."""


class WorkflowRevisionDomainQueriesMixin(WorkflowRevisionQueriesMixin):
    """Workflow revision persistence."""
