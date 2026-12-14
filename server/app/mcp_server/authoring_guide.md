# Agent Legion Workflow Authoring Guide

How to author a workflow on this platform through the agent-legion-studio MCP
tools. Everything you write is a DRAFT: a human reviews and publishes in
Studio. Nothing you do takes effect in production by itself.

## 1. Tool map (in the order you typically need them)

### Large files: byte-preserving local round trip (#767/#768)

`get_node_code`, `get_skill`, and `get_shared_materials` accept
`output_path="snapshot.json"`. This exports their full JSON response to a
NEW file under `<MCP process cwd>/data/studio-mcp-files/<workspace_id>/`
and returns its absolute path, byte size and SHA-256 without echoing the
payload. Existing files are never overwritten. Agent and MCP must share
that filesystem; for remote agents, keep using inline content.
Local-path node/shared saves also return hashes and metadata instead of
echoing the saved code/file bodies; inline saves retain their original replies.

Parse/edit that JSON with local scripts rather than regenerating its text.
For node code, extract `draft_code` when non-null, otherwise `code`, into
a UTF-8 file using byte-preserving I/O, edit locally, then call
`save_node_code_draft(..., code_path="node.py")` with no `code`.
For skill/shared files, edit the exported `files` array and call
`save_skill_version(..., files_path="snapshot.json", new_tag=..., message=...)`
or `save_shared_materials(..., files_path="snapshot.json")`, omitting `files`.
The JSON may be either a file list or the complete read response. Alternatively,
`files=[{path: "...", file_path: "local.txt"}]` reads individual local files;
each entry must choose exactly one of `content` or `file_path`.
Skill writes are incremental: filter the exported `files` array to the paths
you intend to save (at most 100 per save, regardless of repository size).
Skill editing exports read one immutable commit: HEAD when `ref` is absent,
or the requested tag's commit. Local modifications, staged changes and
untracked/ignored files are excluded; the returned commit identifies the bytes.
The whole committed tree is exported within a 16 MiB budget including UTF-8
content, path bytes and 128 bytes of metadata allowance per file. Unsupported
members or an exceeded budget reject the whole export, never truncate it.
Exclude mapped shared copies; edit their authoritative
sources through the shared-material tools instead. Do not blindly resubmit
the whole skill export when it contains mapped shared files.

Paths are relative to that workspace's staging directory, or absolute within
it. Traversal, symbolic/hard links, non-regular files, invalid UTF-8 and
truncated exports are rejected before any authoritative save. Raw local sources
and decoded file batches are capped at 16 MiB. JSON exports and `files_path`
imports allow 96 MiB to accommodate JSON escaping of a complete legal batch
or committed skill snapshot; backend file/code limits still apply. The 100-file
limit is a save-batch limit for skills and a full-state limit for shared material.
Skill versions allow 128 × 1024 characters per file (up to 512 KiB UTF-8);
shared materials and skill creation additionally enforce 128 KiB per file.
Shared materials remain FULL state: preserve every unchanged file in the
export (omitted files are deleted), then call `sync_shared_materials` to
propagate. Python build residue (`__pycache__/`, `*.pyc`) is skipped by the
export, kept on disk by the save, and rejected if put in a payload;
`save_skill_version` likewise ignores unstaged residue when checking for
uncommitted changes. Skill saves retain their tag-conflict behavior: repeated content
keeps identical bytes, but reusing an existing tag still returns 409.
This channel does not add CAS to node or skill saves; coordinate concurrent
editing and re-read before submitting.

### Tool reference

- `get_studio_context()` — which workspace this session is bound to, which
  node the human has selected, and the canvas' current unpublished workflow
  draft YAML (null until the human's Studio pushes it). Call first; takes no
  workspace_id. Registered only when a chat session is bound (Studio chat;
  external self-service setups do not have this tool).
- `get_active_workflow(workspace_id)` — the live revision + full definition
  YAML. Answers `{"state": "empty", ...}` (HTTP 200) when the workspace has no
  published workflow yet: that is your signal to author from scratch, not an
  error.
- `get_workflow_draft(workspace_id)` — the workspace's unpublished Studio
  draft (the SAME draft the canvas autosaves; NOT the active revision).
  `{"definition_yaml": ..., "updated_at": ..., "generation": ...}`; content
  fields null when no draft was ever saved. The `generation` is your CAS base
  for `save_workflow_draft` (0 when never saved; a publish that emptied the
  store advances it, so the empty-state read then carries the post-publish
  generation — pass it back as usual).
- `save_workflow_draft(workspace_id, definition_yaml, base_generation)` —
  write the full definition YAML into the Studio draft; the human's canvas and
  YAML editor pick it up. CAS: `base_generation` must be the `generation`
  from your last read. A stale base returns HTTP 409 with the current draft
  embedded (`current_draft.definition_yaml` / `current_draft.generation`) —
  rebase your changes onto that draft and retry with its generation; never
  retry the old
  one. Draft only: publishing stays with `request_workflow_publish`.
- `validate_workflow(workspace_id, definition_yaml)` — the full publish
  validation set (structure + bindings). Persists nothing.
- `compare_workflow(workspace_id, definition_yaml)` — diff vs the active
  revision; with no published baseline it degrades to a full-draft preview
  (everything reported as added, `base_revision: null`, and the returned
  `draft_workflow.version` is the synthetic placeholder `0`, not a real
  revision number).
- `request_workflow_publish(workspace_id)` — ask the human to publish the
  workspace's unpublished draft. NEVER publishes by itself: it parks a
  pending request; the human sees the publish review dialog in Studio and
  confirms or cancels. The draft must already pass full validation (a draft
  with errors returns HTTP 409 and creates no request), and the request
  binds the CURRENT server draft — if the draft changes afterwards, the
  human's confirm refuses with 409 and you must re-request. A 409 during
  another request's confirm window means: wait and re-request once it
  resolves. After calling, tell the human to review the dialog.
- `get_publish_request_status(request_id)` — poll the outcome of a publish
  request: `pending` until the human decides; `confirming` (the human
  pressed confirm; the publish is in flight); `confirmed`
  (`result_revision_id` set only when the publish created a new revision —
  a runtime-only config update keeps it null), `rejected`, `superseded`
  (a newer request of yours or a manual human publish displaced it), or
  `expired` (nobody answered within the TTL). `superseded` by a manual
  publish still means the draft went live — check the active revision.
- `save_node_code_draft(workspace_id, node_key, code, ...)` —
  draft Python source for a code node.
- `get_node_code(workspace_id, node_key)` — effective code plus
  any pending draft (origin: builtin | custom | none). Nodes that only exist
  in your not-yet-published draft are readable too (a skeleton draft you saved
  reads back; otherwise origin `none`); only start nodes 404.
- `get_agent_definitions(workspace_id)` — READ-ONLY history: the
  workspace's retired Agent definitions (latest version per agent with all
  fields and version metadata). Agent definitions no longer supply node
  profiles (#440); read them only to see where an inlined node profile came
  from. New or changed profiles go on the workflow node and are saved with
  `save_workflow_draft` (section 5).
- `get_runtime_models(workspace_id)` — the workspace's available
  `{runtime: {provider: [models]}}` view aggregated from its ONLINE workers'
  declarations. Discovery only: provider/model declarations are worker-owned
  and can never be edited through these tools; use the view to pick sensible
  node `execution.*` values (a typed value corresponds to a worker that can
  actually claim the execution).
- `get_agent_runtimes(workspace_id)` — the runtime catalog: each runtime
  (pi, velites) and its agent tool catalog — tool names, tiers (`default`
  preselected / `opt-in` explicit / `forced` harness-enforced with an
  activation condition) and parameters. The catalog is code-defined and
  static; the only editable tool surface is an agent node's `tools:` list in
  the workflow draft.
- `get_node_prompt(workspace_id, node_key, definition_yaml?)` — the effective
  run prompt of an agent node: fixed platform envelope + node instructions
  (auto-assembled default, or the custom `execution.prompt` when set). Read
  it before writing a custom prompt.
- `save_node_prompt(workspace_id, node_key, prompt)` — write a custom
  `execution.prompt` for one node into the workspace's unpublished draft
  YAML; an empty string clears it back to the auto-assembled default.
- `get_skill(workspace_id, skill_key, ref=None)` — a skill's configured ref,
  repo tags
  (latest first), and text files: the LOCKED commit's content when the lock
  pins one, else the working tree; `ref` previews one git tag without moving
  the lock.
- `validate_skill(workspace_id, skill_key)` — the runtime skill contract as a
  structured
  error list. Persists nothing.
- `save_skill_version(workspace_id, skill_key, files, new_tag, message)` —
  commit + tag a
  new version in the skill's LOCAL source repo (section 6). Lock untouched.
  WORKSPACE-OWNED keys only: a skill whose key's first segment is a group
  directory (e.g. the demo's `education-video-problems-generation/...`,
  shared by every referencing workspace) is read-only for you — saving
  returns 404. To iterate on a group skill, first `create_skill` a
  workspace-owned copy under your workspace and point the node at it.
- `create_skill(workspace_id, skill_name, files, new_tag, message)` — create
  a BRAND-NEW skill repo at `<skills root>/<workspace_id>/<skill_name>`
  (#633, workspace-scoped): the files must carry the full contract set of
  four files (section 6) and everything is validated before anything is
  written; on
  success the initial commit is tagged `new_tag`. Existing dir → 409. After
  the create, iterate with `validate_skill` / `save_skill_version`. Lock
  untouched.
- `get_shared_materials(workspace_id)` — the workspace's shared skill
  materials (`_shared/map.json` + `references/` + `scripts/`); a workspace
  without `_shared` returns the structured empty state `{"map": null,
  "files": []}` — that is your signal to author them (section 6.1).
- `save_shared_materials(workspace_id, files)` — author those shared
  materials (section 6.1). Draft-only: `_shared` is not a git repo; the
  audit trail is the commits the sync lands in each mapped skill.

For an explicit target workspace, use `get_target_workflow_draft`,
`get_target_node_code`, `get_target_skill`, and `get_target_shared_materials`
to obtain the real base and content. Then park one of
`request_workflow_draft_save`, `request_node_code_draft_save`,
`request_node_prompt_save`, `request_skill_version_save`, or
`request_shared_materials_save`. Carry the returned generation/draft hash/HEAD/
snapshot generation/hash into the immutable action. These calls have no business effect;
the request owner's full-session confirmation performs the write once. Skill
pins are not relocked and shared materials are not propagated automatically.

There is NO tool to create workspaces, and no workflow registry anymore
(schema v50): a workflow is simply the DAG inside one workspace. The human
creates the workspace in Studio (blank canvas, or initialized from the sample
template) and owns every publish decision: your `request_workflow_publish`
only asks — the human confirms in the review dialog (the publish, node code
publish, and skill release actions stay human-only).

## 2. From-scratch flow (empty workspace)

0. Outline confirmation: present the human an outline of the workflow — the
   node list, each node's responsibility and capability, the artifact flow
   (inputs/outputs), and the edge directions — and explicitly ask them to
   confirm it. Draft no YAML until the human confirms the outline. (Small
   changes to an existing workflow — tuning config, adding or editing a
   single node, editing a prompt — skip this step.)
1. `get_studio_context` → learn the bound workspace; `get_active_workflow`
   → `state: "empty"` confirms there is nothing yet.
2. Pick the workflow key: a workspace with no published revision yet accepts
   any snake_case key — the first publish adopts the draft's `key` as the
   workspace default workflow key. If the workspace already has a default
   key, the draft's `key` MUST equal it, or compare/validate reject it.
3. Draft the definition YAML (section 3).
4. `validate_workflow` → fix every reported error. Then `compare_workflow`
   → preview the full shape. Repeat until clean.
5. `save_workflow_draft` → persist the validated YAML as the Studio draft.
   The CAS base (`base_generation`) comes from `get_workflow_draft`'s
   `generation` (content and generation are one atomic snapshot there —
   `get_studio_context`'s mirrored draft_yaml deliberately carries no
   generation, #1226). Never invent one. On a 409,
   rebase onto the response's `current_draft` and retry with its
   `generation` — the human may have edited concurrently.
6. For each code node, `save_node_code_draft` with `expected_capability` set
   (section 4). Every agent node carries its own execution profile in the
   YAML you saved in step 5 (`execution.runtime`, `skill`, optional `tools` /
   `requires_labels` / `config_schema` — section 5); nothing else to draft.
7. Present the change summary to the human, then call
   `request_workflow_publish` — the publish review dialog pops in Studio with
   the same compare data. Poll `get_publish_request_status`: confirmed means
   live, rejected/expired means revise the draft and re-request, superseded
   means the request was displaced (a newer one of yours, or the human
   published manually — check the active revision to tell which). The final
   publish decision is never yours.

## 3. Workflow definition YAML

```yaml
key: my_workflow            # = the workspace id, snake_case
label: 人类可读名称
schema_version: 2           # 2 recommended; 1 derives edges from `after`
intake:                     # optional; how jobs enter the workflow
  modes:
    direct_ids:
      label: 按条目批量
      input_field: item_ids
nodes:                      # mapping, declaration order = presentation order
  fetch_data:
    label: 拉取数据
    capability: fetch_data  # optional code label; omit or use '' for capless
    inputs: []              # artifact names this node consumes
    outputs: [data.json]    # artifact names this node produces
  report:
    label: 汇总
    capability: report
    inputs: [data.json]
    outputs: [report.md]
    terminal:               # optional: mark a terminal outcome
      outcome: done
    type: agent             # agent node: carries its own execution profile
    skill: {key: reports/summary, ref: latest}
    execution:              # agent nodes: runtime (REQUIRED on this node)
      runtime: velites      # + provider/model/thinking/prompt; no workflow default
      model: gpt-5.2        # prompt: empty = auto-assembled default instructions;
                            # non-empty = replaces the default wholesale
    config: {}              # optional per-node tunables (see section 5)
edges:                      # schema_version 2: explicit; optional `when`
  - {from: fetch_data, to: report}
  # - from: review
  #   to: publish
  #   when: {artifact: review.json, path: "$.approved", equals: true}
```

Hard rules enforced at parse/validate time:
- The DAG must be acyclic; `after`/`edges` must reference known nodes.
- Edge conditions: `when.path` must start with `$.`; `artifact`/`equals`
  required.
- Removed fields fail loudly: `runner`, `agent`, `resources` on nodes and
  `concurrency` at top level are rejected with migration messages. Any
  workflow top-level `execution` key (including `{}` or `null`) is also
  rejected (#805): configure every Agent node under `nodes.<key>.execution`.
  Nodes never declare commands or runners; an agent node's runtime goes ONLY
  in its own `execution.runtime` (section 5).

### Reading artifacts across multiple ancestors

`inputs` declares job-scoped artifact names; it is not restricted to outputs of
the node's direct parents. For `understand -> expand -> review`, the Agent can
read `understanding.json` without `expand` declaring or copying it:

```yaml
nodes:
  understand:
    type: code
    outputs: [understanding.json]
  expand:
    type: code
    outputs: [expanded.json]
  review:
    type: agent
    inputs: [understanding.json]
    skill: {key: analysis/review, ref: latest}
    execution: {runtime: velites, provider: gateway, model: my-model}
edges:
  - {from: understand, to: expand}
  - {from: expand, to: review}
```

Declare only the artifacts a node actually reads, not forwarding-only inputs or
outputs on intermediate nodes. Multiple producers of one name still share the
existing job-level name resolution; `inputs` cannot select a precise
`node+output` producer. Conditional branches keep their existing `when` and
`not_applicable` semantics, and quality replay keeps its existing frozen-input
copy behavior. Use distinct artifact names when producer identity matters;
precise producer or historical-attempt selection is not part of this contract.

## 4. Capabilities and node kinds

A non-empty capability label is a snake_case verb_noun (`fetch_data`,
`review_questions`). The node's kind is its explicit `type`:

- AGENT node (`type: agent`): runs an LLM agent with the node's own
  execution profile (section 5). Publish validation requires
  `execution.runtime` on that node and a node `skill` binding; no Agent
  definition or workflow-level default is involved. Its capability is an
  optional string label normalized to `''` when omitted/empty. A legacy agent
  without an effective runtime still requires a non-empty capability and fails
  closed; null/non-strings are always rejected.
- CODE node (`type: code`, the default): runs on the implicit code
  pool (P-0.5); publish validation requires a published workspace node-code
  version keyed by `(workspace_id, workflow_key, node_key)`. Otherwise
  validation reports `no published node code for <workflow_key>.<node_key>` —
  publish the code with `save_node_code_draft` (skeleton draft +
  `expected_capability`) first. Its capability is an optional string
  compatibility label: omit it or use `''` for capless code; null/non-strings
  are rejected and legacy non-empty values are preserved. Capability is not
  a routing or published-code identity fallback.

`save_node_code_draft` code contract: the module must define a module-level
`run` function (syntax-checked, max 64 KB). Prefer `def run(ctx)` with the
node SDK (`workspace_libs/node_sdk.py`: `@entrypoint`, `NodeContext` for
artifact IO / service_config / checkpoint); the classic
`run(job, job_dir, runtime)` signature still works. Use
`workspace_libs/http_client.py` / `download.py` for network access (SSRF
guarded) — never raw socket code. Pass `expected_capability` when saving:
- Existing node: exact string match against the active revision — mismatch is
  a 400 naming both labels; use `''` for capless code. Omitted/null keeps the
  historic behavior for an existing node.
- Node not in any published revision yet: only accepted with a non-null
  `expected_capability`, creating a skeleton draft ahead of the workflow
  draft that introduces the node. Use `''` for capless code; omitted or null
  returns 404.

## 5. Node execution profiles and tunables

Every agent node carries its own execution profile in the workflow YAML
(EXEC-AGENT-PROFILE-001; Agent definitions are retired as a profile source,
#440). The profile versions with the workflow revision and is frozen into
each job's snapshot: a changed profile reaches an in-flight job only after
「升级 workflow」. Author it through the workflow draft round-trip
(`get_workflow_draft` → edit YAML → `validate_workflow` →
`save_workflow_draft` → `compare_workflow`):

1. Discover the surroundings you canNOT edit:
   - `get_agent_runtimes(workspace_id)` — the per-runtime tool catalog
     (code-defined, static): which tools exist for pi/velites, their tiers
     and activation conditions. Pick `tools` values from THIS catalog.
   - `get_runtime_models(workspace_id)` — the worker-declared
     runtime → provider → models view, so node `execution.model` values you
     draft correspond to models an online worker can actually claim.
2. Write the profile fields on the agent node:
   - `execution.runtime`: `pi` or `velites` (REQUIRED on every agent node).
     Publish rejects an agent node without one; workflow-level defaults are
     retired (#805).
   - `skill`: `{key: group/skill-name, ref: latest | <tag>}` — required on
     the node (there is no definition-level fallback any more).
   - `tools`: allowlist; omitted = the runtime's default tier
     (`read`/`write`/`bash`) — section 5.2.
   - `requires_labels`: worker labels the node requires
     (e.g. `{gpu: a100}`) — only workers carrying every label can claim it.
     Declaring it without a runtime fails publish.
   - `config_schema`: the node's tunables (below).

- Tunables: the agent or code node's `config_schema:` block declares a
  JSON-Schema subset: top-level `type: "object"` with
  `properties`/`required`; property types `string|integer|number|boolean`
  with optional `description`, `default`, `enum`, `minimum`, `maximum`, and
  `secret: true` for sensitive values (secrets never leave the server; nodes
  read them via `secret_ref`). `timeout_seconds`/`sandbox_network` are
  platform-reserved execution keys — never redeclare them in a
  `config_schema`; set them via node `config:` or workspace overrides.
  Values resolve schema defaults → node `config` → workspace override,
  frozen at job intake; a property marked `runtime_mutable: true` (run
  switches like `dry_run`) opts out of the freeze and is re-resolved
  against the live workspace override at every dispatch
  (CONFIG-RUNTIME-MUTABLE-001). Of the reserved keys, `timeout_seconds`
  is runtime-adjustable (a workspace override reaches queued,
  not-yet-started nodes; an invalid one falls back to the node/platform
  value; defaults: agent 1800s, code 600s, CONFIG-RUNTIME-TIMEOUT-001), while
  `sandbox_network` stays frozen at intake — opening network egress ships
  with a workflow revision. Network is denied by default for code nodes'
  sandbox and for the velites agent bash tool alike; `sandbox_network: true`
  opens it for that node.
- Node config `connection` keys reference instance-level external service
  connections (external APIs such as TTS or CMS; the boundary is
  SECURITY-EXTERNAL-CONNECTION-001). Those are admin-only and live in
  Admin → Global Settings → External Service Connections
  (/admin/settings#connections); no tool on this server reads, lists, or
  modifies them. When a workflow needs one, reference an existing
  connection key in the draft, or tell the human an administrator must
  configure it there — never claim external service connections are
  configured in Studio or in a workflow.
- Agent execution (`provider`/`model`/`thinking`) resolves only from the
  current node's `execution.*`; a required value left unset is a dispatch
  error (#805, EXEC-RUNTIME-DISPATCH-001).
- Node prompt (`execution.prompt`): the run prompt is a fixed platform
  envelope (job/skill paths, declared inputs/outputs, output discipline)
  plus one node-instructions section. Empty `execution.prompt` means the
  platform auto-assembles that section from the node's label, capability,
  bound skill, and declared IO; a non-empty value REPLACES the default
  wholesale — it is not appended. Preview with `get_node_prompt`, edit the
  draft with `save_node_prompt` (empty string clears back to the default).

### 5.1 Configuring execution (provider/model/thinking)

Each agent node's own `execution:` block carries `provider`, `model`,
`thinking`, `prompt`, and `prompt_mode` alongside its `runtime`. There is no
workflow-level fallback (#805): a REQUIRED key left empty on the node fails
fast at dispatch (EXEC-RUNTIME-DISPATCH-001). Both runtimes require
`provider` and `model`; `thinking` is optional — empty means the runtime
decides. Pick values from `get_runtime_models(workspace_id)`: the view
aggregates the ONLINE workers' declarations, so a typed value corresponds to
a worker that can actually claim the execution. `*` wildcards may appear in
the list — a worker declared `*` accepts whatever the node types.

Edit execution blocks through the workflow draft round-trip:
`get_workflow_draft` / `get_active_workflow` → edit each Agent node's
`execution:` → `validate_workflow` → `save_workflow_draft` with the CAS flow
(`base_generation` from your last read; a 409 carries `current_draft` for
rebasing) → `compare_workflow` to preview. If an older draft contains a
workflow top-level `execution:` block, copy its values into every Agent node
without overwriting non-empty node values, remove the top-level key, and save
the nodes-only YAML. The save is rejected without changing the draft or its
generation until you do so.

### 5.2 Configuring tools

`tools` is an allowlist of catalog tool names on the agent node (agent
nodes ONLY — the loader rejects `tools` on any non-agent node); an agent
node without `tools:` gets the runtime's default tier.

Unknown tool names fail validation at dispatch. Discover what exists per
runtime with `get_agent_runtimes(workspace_id)`: e.g. for velites, `read`/
`write`/`bash` are `default` tier (preselected), `uuid`/`json` are `opt-in`
(explicitly enabled — add them to `tools` when the node needs them), and
`validate` is `forced` (harness-enforced via `--require-output`; never
select it yourself — listing it is a silent no-op). pi offers the
`read`/`write`/`bash` trio only.

Concrete example — a self-contained agent node selecting its runtime, model,
and tools (there is no workflow-level execution block):

```yaml
key: education_video_problems_generation
label: 教学视频出题
schema_version: 2
nodes:
  intake:
    label: 拉取数据
    type: code
    capability: fetch_data          # code node: execution/tools ignored
    outputs: [data.json]
  review:
    label: 审核知识点
    type: agent
    capability: review_keywords
    skill: {key: keywords/review, ref: latest}
    inputs: [data.json]
    outputs: [review.json]
    execution:              # every value belongs to this Agent node
      runtime: velites
      provider: deepseek
      model: v4-pro
    tools: [read, write, json]
    requires_labels: {gpu: a100}
  report:
    label: 汇总
    type: code
    capability: report
    inputs: [review.json]
    outputs: [report.md]
edges:
  - {from: intake, to: review}
  - {from: review, to: report}
```

Existing workspaces were migrated in place (schema v93): each agent node
received the profile of the Agent definition it ran, so the active revision
and the Studio draft already show `execution.runtime`, `tools`,
`config_schema` and `skill` on the node — edit them there.

## 6. Skill editing (create → read → edit → validate → tag)

Skills live in git repos under the skills root (`<skills root>/<group>/<name>`,
in-place is the only mode). A node either follows the repo's live HEAD
(`latest`) or pins a tag frozen in the skill lock. You may create a new skill
under the bound workspace's directory, read any tag, validate the working
tree, and save a new version — you may NEVER relock or publish: a human
reviews the git diff and re-pins.

1. Creating a brand-new skill starts with `create_skill(workspace_id,
   skill_name, files, new_tag, message)` (#633): `skill_name` is one segment
   (`^[a-z0-9][a-z0-9_-]{0,63}$`) and `files` must carry the full contract
   set of FOUR files from the start — non-empty `SKILL.md` +
   `references/output-contract.md` + `scripts/validate_output.py` + a root
   `contract.yaml` (the machine-readable contract, see below; a malformed
   one is rejected like a missing file). The repo is created
   at `<skills root>/<workspace_id>/<skill_name>` with the initial commit
   (author agent-legion-studio) tagged `new_tag` (e.g. `v0.1.0`). Everything
   is validated first; a name that already exists is a 409, and a failed
   create leaves no directory behind, so you can retry safely.
2. `get_skill(workspace_id, skill_key)` — the working tree at HEAD
   (`latest`), or
   `ref=<tag>` to preview one tag, e.g. one another agent just created; an
   unknown tag is a structured 404 and changes
   nothing.
3. Edit the file contents in your draft, then
   `validate_skill(workspace_id, skill_key)` —
   the runtime contract: non-empty SKILL.md + references/output-contract.md +
   scripts/validate_output.py, plus a strict parse of the root
   `contract.yaml` when present. Fix every reported error; reported
   `warnings` (a missing root contract.yaml) do not fail the verdict but
   tell you the machine contract is either on the deprecated embedded
   block or missing entirely.
4. `save_skill_version(workspace_id, skill_key, files, new_tag, message)` —
   writes into the
   skill's in-place repo — workspace-owned keys only. Group-directory keys
   (first segment not a workspace id, e.g. the demo's
   `education-video-problems-generation/<name>`) are shared read-only
   surfaces: saving them returns 404. To change one, `create_skill` a
   workspace-owned copy under your workspace, port the changes there, and
   rebind the node — shared-group edits are an instance-level (human admin)
   act, never yours. Every path is validated before any
   write (inside the skill dir, no `..`/absolute paths, no `.git`, no
   overwriting untracked files); after writing, the contract check re-runs
   and a failure (including a malformed root `contract.yaml`) rolls the
   repo back to its original commit — but a MISSING root `contract.yaml`
   only warns, so existing skills keep saving during the migration window.
   On success it commits (author agent-legion-studio) and tags `new_tag`
   (an existing tag is a conflict); the response carries the `warnings`.
   The skill lock is untouched: tag-pinned nodes keep the
   locked commit, `latest` nodes pick the new HEAD up on their next dispatch.
5. Show the human the git diff of the new tag and ask them to release it:
   re-pin the node's skill ref to the new tag in Studio and relock
   (`make skills-lock`, or let the first dispatch auto-lock). NEVER ask for
   a relock before the human has seen the diff. Publishing/relocking stays
   human-only — you can never do it with these tools.

### Machine-readable output contract (`contract.yaml`)

The machine-readable contract is a standalone root file: `contract.yaml`
in the skill root. Skills created through `create_skill` MUST carry it
from the first commit. Semantics are graded:

- malformed `contract.yaml` (bad YAML, unknown fields, empty `files`,
  absolute/escaping `path`, illegal `format`, `json` without a compilable
  `schema`, `text` with `schema`/`min_chars` misuse) = **error** —
  `validate_skill` reports it and `save_skill_version`/`create_skill`
  reject the save;
- missing `contract.yaml` = **warning** only (the save succeeds and
  reports it): with the contract still on the deprecated embedded block
  you are urged to migrate; with no contract at all the runtime output
  validation degrades to existence-only checks.

```yaml
# contract.yaml — the skill-root machine contract
files:
  - path: script.md              # relative to the job dir, required
    format: text                 # text | json, required
    min_chars: 200               # optional, text only: char count after trimming
    required_headings: ["## 目标"]  # optional, text only: each must appear as a substring
  - path: questions.json
    format: json
    schema:                      # required when format=json: a JSON Schema object
      type: object
      required: [exercises]
```

At run time the harness's built-in contract engine checks it first
(existence, then the per-format checks); cross-file rules and business
semantics stay in prose in `references/output-contract.md` — the engine
does not express them — and `scripts/validate_output.py` is the
business-rule layer that enforces everything the engine cannot say (a
permanent second validation layer, not a fallback awaiting retirement).
Write `validate_output.py` as a pure checker: report violations on
stderr and exit non-zero, never rewrite the output files. Outputs an
Agent Worker uploaded straight to object storage are already the
authority copy when the Host validates them, so any change the validator
makes to one fails the node (`Validator error: validator modified
remote-channel output(s) ...`, #867); fix the content in the skill's
instructions instead of cleaning it in the validator.

Migration promise: the pre-#542 location — a fenced ```yaml contract
block embedded in `references/output-contract.md` — still works but is
DEPRECATED; when a skill has both, the root `contract.yaml` wins
completely. Migrate by moving the block's YAML body into the root file
and keeping the prose. Engine v1 expresses exactly these four check
classes: existence, text length (`min_chars`), required headings, and
JSON Schema. Before asking the human to release a tag, call
`validate_skill` and fix every contract error it reports — a malformed
contract fails validation just like a missing file.

### 6.1 Shared materials across a workspace's skills (#633)

When several skills of one workspace need the SAME reference or script
(a house style guide, a normalization helper), author it ONCE under the
workspace's shared materials instead of copying it into every skill:

```json
// map.json — {"version": 1, "materials": [{"source": "<path>", "skills": [<skill names>]}]}
{
  "version": 1,
  "materials": [
    {"source": "references/prompt-style.md", "skills": ["video-analysis", "video-summary"]},
    {"source": "scripts/normalize.py", "skills": ["video-analysis"]}
  ]
}
```

- `source` is relative to `_shared/` and must stay under `references/` or
  `scripts/`; `skills` lists skill names (the second key segment of
  `<workspace_id>/<skill_name>`).
- Read with `get_shared_materials(workspace_id)`; write the FULL state with
  `save_shared_materials(workspace_id, files)` — `map.json` is just one of
  the files, you author its JSON. Everything is validated before anything
  is written (bad map or paths → 422 listing the problems).
- Sync is AUTOMATIC: every `save_skill_version` of a mapped skill copies
  `_shared/<source>` into that skill's repo at the SAME relative path and
  includes it in the commit (the save response lists them in `synced_files`).
  A synced file that breaks the skill's contract rolls the whole save back,
  like any other file.
- NEVER hand-supply a mapped path in the `save_skill_version` payload —
  the shared copy is authoritative for mapped paths, so the save rejects
  the payload with an error listing the conflicting paths; drop them and
  re-save.
- Relock/publish stays human-only as everywhere else: the sync only lands
  in the LOCAL skill commits, never in the DB skill lock. `_shared` itself
  is not a git repo — the mapped skills' synced commits are the audit trail.

## 7. Common errors and what to do

- `Draft workflow key '...' does not match workspace default workflow key
  '...'` — the workspace already has a key; re-emit the YAML with that key.
- HTTP 409 `Workflow draft conflict` from `save_workflow_draft` — the human
  (or another session) saved a newer draft after your read, or a publish
  advanced the generation. Rebase your changes onto
  `current_draft.definition_yaml` from the error and retry with
  `current_draft.generation` as the new `base_generation`; never retry the
  stale base.
- `no published node code for ...` — publish the node code first
  (`save_node_code_draft` with `expected_capability`, then publish).
- `Workflow top-level execution is retired (#805)` — copy the old values into
  every `nodes.<agent_key>.execution` block, preserve non-empty node values,
  remove the top-level key, and retry. Draft rejection does not advance its
  generation; stored revisions and frozen jobs need no manual rewrite.
- `Agent node X must declare its own execution profile` — set
  `execution.runtime` directly on node X plus its `skill` binding (section 5).
- `Agent node X declares no skill` — bind `skill: {key, ref}` on node X.
- `node X requires a provider/model ...` at dispatch — set the missing value
  on that node's `execution:` block; there is no workflow-level fallback
  (#805, EXEC-RUNTIME-DISPATCH-001).
- `node X selects tools not offered by agent runtime ...` — the node lists
  a tool the runtime's catalog does not offer;
  pick names from `get_agent_runtimes` (§5.2).
- `Node X.tools is only valid on an agent node` — move the `tools:` list to
  an agent-routed node; code nodes cannot select tools.
- `node code must define a module-level 'run' function` / `not valid Python`
  — fix the code before re-saving.
- 404 `Unknown workflow node` / `No active workflow revision` on
  save_node_code_draft — you forgot `expected_capability` for a new node.
- save_skill_version: 409 `already has tag` — pick a fresh tag; 422 with an
  `errors` list — fix the reported paths, missing contract files, or the
  malformed `contract.yaml`.
- create_skill: 409 `already exists` — the skill name is taken under this
  workspace; pick another name. 422 with an `errors` list — fix the skill
  name (one lowercase segment), the reported file paths, the missing
  contract set (SKILL.md + references/output-contract.md +
  scripts/validate_output.py + contract.yaml), or the malformed
  `contract.yaml`. 404 — the workspace does not exist.
- `HTTP 401` — token expired/revoked; ask the human to mint a new one.

Golden rule: validate first, compare second, present third — then request
the publish and let the human decide.
