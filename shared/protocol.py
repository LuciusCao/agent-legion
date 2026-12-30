"""Agent Worker registration/claim protocol versions.

Single source of truth shared by the Host (server/app) and the Worker
(worker/) — the worker image ships only worker/ + shared/, so before this
module the constants lived on both sides with "bump both together" comments.
The registration response field is ``RegisterAgentWorkerResponse
.host_protocol_version`` (server/app/routes/agent_workers_contracts.py).

Version history:
- 1: baseline registration + agent-claim pull protocol.
- 2 (CODE_PROTOCOL_VERSION): kind='code' claims, heartbeat cancel bodies and
  cancel acknowledgements. Workers below this never receive code claims.
- 3 (MODEL_RUNTIME_PROTOCOL_VERSION): runtime-scoped model declarations; a v3
  worker must fail closed against an older Host that erases model runtimes.
- 4 (ARTIFACT_GZIP_PROTOCOL_VERSION, #338): gzip-compressed artifact objects.
  v4+ Workers receive ``.gz``-suffixed upload specs (PUT compressed bytes,
  report the uncompressed sha256) and ``content_encoding: "gzip"`` input refs
  (gunzip while downloading); older Workers keep bare keys and never see a
  ``.gz`` input upgrade, so a mixed fleet never mismatches on the stored form.
- 5 (HEARTBEAT_BATCH_PROTOCOL_VERSION, #352): per-Worker batch heartbeat.
  v5 Workers run one heartbeat loop per machine: a single
  ``POST /api/agent-executions/heartbeats`` renews every claimed lease of
  that Worker in one write transaction. The single execution endpoint is
  unchanged and keeps serving older (pre-v5) Workers from the same Host.
  The other direction is not a mixed-fleet mode: the registration handshake
  (worker/host/client.py) requires ``host_protocol_version >=
  PROTOCOL_VERSION``, so a v5 Worker meeting a pre-v5 Host is refused at
  registration and exits 2 before it ever beats. The Worker's 404/405
  fallback to per-execution beats (worker/execution/heartbeat_batch.py) only
  covers a Host rolled back underneath an already-registered v5 Worker; that
  Worker exits 2 the same way at its next registration (restart). See the
  compatibility matrix in docs/remote-execution-runbook.md §5.
- 6 (MATERIAL_ETAG_PROTOCOL_VERSION, #1279): material ETag consumption-side
  verification. v6 Workers attach If-Match (the claim descriptor's
  ``object_etag``) to material downloads; older Workers ignore the field and
  would silently consume a same-size overwrite of a hash-less material, so
  the Host's claim admission skips material-gated candidates for them
  (queued, not failed — they become claimable again after the Worker
  upgrades). Gated = the job's material inputs include a hash-less row that
  is uploading (repair in flight, #1316 R12) or ready with a bound
  ``object_etag``. Hash rows stay claimable (the old Worker's sha256
  recompute is already fail-closed); rows without an etag have nothing to
  verify against; failed/expired rows keep their failure path. Rows bound
  by the #1316 legacy binder are gated for pre-v6 Workers **permanently**
  like any other bound row — a pre-v6 Worker can hold a pre-upgrade cache
  at the bare material_id address and never re-GETs, so no elapsed time
  can prove its cached bytes match the bound ETag (codex r2 P1: the
  original 75-minute drain window was removed). The predicate lives in
  server/app/jobs/queries/material_claim_gate.py and is re-checked on the
  claim descriptor's own row snapshot
  (``material_claim_descriptors.assert_worker_may_consume``, #1316 R12 —
  the same snapshot re-check codex final P1 (#1279) required) so the
  repair / failed-retry TOCTOU (admission → complete → new etag) cannot
  leak either: a pre-v6 claim containing such a row is dropped and
  requeued after lease expiry instead of being answered with a new ETag.
- 7 (SHARED_RESOURCE_PROTOCOL_VERSION, #1553 M44): exact-pinned shared-resource
  descriptors and verified Worker materialization. Resource-bearing code claims
  carry per-file SHA256/size plus a claim-time presigned GET rebuilt from the
  job pin. Pre-v7 Workers would ignore that block and run with empty resources,
  so both enqueue admission and the descriptor's own snapshot reject them;
  requests stay queued until a capable Worker (or the Host) executes them.
- 9 (AGENT_MATERIAL_PROTOCOL_VERSION, #1614): a direct-start velites Agent may
  explicitly consume the job's single ordinary material. The claim carries a
  memory-only presigned descriptor and the Worker materializes the exact frozen
  hash/size into its content-addressed cache. Pre-v9 Workers would ignore the
  declaration and run without the material, so these claims stay queued for them.
- 10 (ARTIFACT_UPLOAD_REFRESH_PROTOCOL_VERSION, #1695): an upload spool may ask
  the existing single heartbeat for a freshly presigned copy of the same
  lease-bound artifact upload specs. URLs exist only in the response and
  Worker memory; marker v2 persists identity, keys, hashes and attempts instead.
  Refresh re-checks request/lease/job generations. A pre-lease execution-key
  marker may migrate only its pending specs to the exact current lease key;
  uploaded refs stay on the old key and arbitrary key drift remains rejected.
  Before upgrading the Host, inventory every Worker's pre-v10 pending spool and
  drain it on the old Host/Worker versions with new claims disabled. The only
  supported upgrade path requires an empty ``upload_pending.json`` marker scan,
  ``upload_queued_count=0`` and ``upload_active_count=0`` for every Worker at
  the same observation point. Any remaining marker or nonzero count is NO-GO;
  inability to drain blocks the Host upgrade. After that proof, upgrade the
  Host first and confirm it is healthy before starting v10 Workers; no legacy
  pending records may remain for the new Workers to migrate. Stopping Workers
  for a cold backup or merely placing v10 files does not preserve the original
  leases and is not a pending-spool migration path: the Host startup sweeper
  includes claimed/reporting requests, and Workspace pause/claim-off does not
  disable TTL expiry (90 seconds by default), lease deletion and requeue. A
  pre-v10 Worker on a v10 Host cannot perform pending legacy spool recovery,
  and memo hits and the v10 upload refresh are not promised for unupgraded
  Workers. A v10 Worker meeting a v9 Host is refused at registration and exits
  2. A serving fleet must not roll back to pre-v10: a legacy-only disaster restore first
  pauses all workspace schedules and Worker claims, finishes affected lease-key
  executions, keeps new claims disabled, and rolls forward to v10+ before
  re-enabling them; drain alone cannot make shared execution keys safe again.
  Cancelled requests stay in
  the existing lost family rather than the done-only settled followup, waking
  spool backoff without a wire-shape change.

Field-level deprecations ride without a version bump while the wire shape is
unchanged; a deprecated field's removal rides without one too once no
supported Worker reads it. The claim body's workflow_key (#211, equal to
workspace_id since schema v62) is removed in M3 without a bump: no Worker
since the #303 release (v0.5.0) reads it — Workers key on workspace_id — and
every Worker older than that is already outside the closed #547 window. The
manifest's workflow_key (exposed to node code via the runtime dict) is a
separate surface and stays.

Response-shape retirement without a bump (#547): the claim endpoint answers
``BatchAgentClaimResponse`` (``{"claims": [...]}``, one element at the
default limit=1) for EVERY request — the pre-#546 single-object body is gone.
No version bump because the only affected fleet is pre-0.7.4 Workers (they
never send ``limit``); that window is closed. A v5 Worker's
``claim_batch`` shape-sniff still wraps a single object from an older Host
during an already-registered Host downgrade, so that temporary rollback keeps
working until the next registration; it does not allow a new Worker to
register against an older Host.

Additive field without a bump (#590): the batch heartbeat response carries a
``settled`` list (completion followups the Host classified inside the beat
transaction). Old Workers ignore the unknown key; new Workers parse a
settled-less body from an older Host as an empty list — both directions ride
v5 safely.

Result-metadata dual shape without a bump (#843): a report carrying
``X-Agent-Result-Format: 2`` moves the metadata JSON from the
``X-Agent-Result`` header into the result-archive member ``result.json``
(header budget and the #748/#755 degrade chain do not apply; constants in
shared/code_contract.py). The Host has read both shapes since v0.7.19; the
Worker-side write switch rides a later PR, so every shipping Worker stays v1
and mixed fleets are unaffected. A v2-writing Worker against a pre-v0.7.19
Host is refused with 400 (no v1 header JSON to parse).
"""

CODE_PROTOCOL_VERSION = 2
MODEL_RUNTIME_PROTOCOL_VERSION = 3
ARTIFACT_GZIP_PROTOCOL_VERSION = 4
HEARTBEAT_BATCH_PROTOCOL_VERSION = 5
MATERIAL_ETAG_PROTOCOL_VERSION = 6
SHARED_RESOURCE_PROTOCOL_VERSION = 7
AGENT_MATERIAL_PROTOCOL_VERSION = 9
ARTIFACT_UPLOAD_REFRESH_PROTOCOL_VERSION = 10

# The protocol version this software declares at registration. Equals the
# latest feature version above.
PROTOCOL_VERSION = ARTIFACT_UPLOAD_REFRESH_PROTOCOL_VERSION
