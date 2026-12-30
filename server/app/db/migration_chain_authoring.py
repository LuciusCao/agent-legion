"""The post-v112 authoring and job-metadata migrations, split from the latest chain."""

from server.app.db.migration_entry import SchemaMigration
from server.app.db.migrations import job_label_catalog, job_labels, package_share_lifecycle
from server.app.db.migrations import package_physical_lifecycle as ppl
from server.app.db.migrations import reporting_candidate_indexes as rci
from server.app.db.migrations import studio_agent_action_request_keys as ak
from server.app.db.migrations import studio_agent_authoring_action_kinds as aa
from server.app.db.migrations import studio_agent_node_code_acceptance_cascade as nc
from server.app.db.migrations import studio_agent_node_code_acceptances as na
from server.app.db.migrations import studio_agent_node_code_publish as np
from server.app.db.migrations import studio_chat_home_switch as hs
from server.app.db.migrations import studio_chat_startup_attempts as sa
from server.app.db.migrations import workspace_default_entity_retirement as wde
from server.app.db.migrations.node_memo_events import migrate_node_memo_events

# fmt: off
AUTHORING_MIGRATIONS: list[SchemaMigration] = [
    # v113 (#1613): drop the default intake entity after the legacy chain reads it.
    SchemaMigration(113, "workspace_default_entity_retirement", wde.migrate_113),
    # v114 (#1636): admit five immutable target-authoring intents; no rows move.
    SchemaMigration(114, "studio_agent_authoring_action_kinds", aa.migrate_studio_agent_authoring_action_kinds),
    # v115 (#1636): node-code acceptance commits with its versioned entity.
    SchemaMigration(115, "studio_agent_node_code_acceptances", na.migrate_studio_agent_node_code_acceptances),
    # v116 (#1636): entity deletion also removes its transaction acceptance.
    SchemaMigration(116, "studio_agent_node_code_acceptance_cascade", nc.migrate_studio_agent_node_code_acceptance_cascade),
    # v117 (#1636): durable Home identity, monotonic generation and replay-safe intents.
    SchemaMigration(117, "studio_chat_home_switch", hs.migrate_studio_chat_home_switch),
    # v118 (#1636): internal identity for create/resume/Home startup CAS.
    SchemaMigration(118, "studio_chat_startup_attempts", sa.migrate_studio_chat_startup_attempts),
    # v119 (#1659): admit immutable node-code publish intents; no rows move.
    SchemaMigration(
        119, "studio_agent_node_code_publish", np.migrate_studio_agent_node_code_publish
    ),
    # v120 (#1663): bind every original and reused key to its canonical request.
    SchemaMigration(
        120, "studio_agent_action_request_keys", ak.migrate_studio_agent_action_request_keys
    ),
    # v121 (#1676): idempotent user-managed job label associations.
    SchemaMigration(121, "job_labels", job_labels.migrate_job_labels),
    # v122 (#1664): stable package-target authorization generations and confirmations.
    SchemaMigration(122, "package_share_lifecycle", package_share_lifecycle.migrate_package_share_lifecycle),
    # v123 (#1676): stable workspace label identities with exact legacy text mirrors.
    SchemaMigration(123, "job_label_catalog", job_label_catalog.migrate_job_label_catalog),
    # v124-v127: object references, memo foundation and package physical lifecycle.
    *ppl.OBJECT_LIFECYCLE_MIGRATIONS,
    # v128 (#1695): index job-scoped reporting candidate identity links.
    SchemaMigration(128, "reporting_candidate_indexes", rci.migrate_reporting_candidate_indexes),
    # v129 (#1697): owned, aggregate operational events for the memo read experience.
    SchemaMigration(129, "node_memo_events", migrate_node_memo_events),
]
# fmt: on
