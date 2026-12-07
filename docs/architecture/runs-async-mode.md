# Runs 异步模式（#1117）

日期：2026-10-20
状态：现行（Phase 2 核心切片 + Phase 3 任务中心读取/归档面，§6）

`POST /workspaces/{id}/runs` 的异步受理模式：大批量 items 提交不再在请求线程内
完成「解析 → 去重 → 建 job」全序列（万级条目会撞上写超时，#1157 phase0 只能兜底
报错），而是秒级受理返回 202 与句柄，由进程内 feeder 按水位滴灌式建 job。本设计
取代 #505/#532 的 Campaign 产品实体方案（PR #541 未进 main，其表形状作为
`run_batches` 的迁移模板）。runs-async 是基础设施，不是产品实体：无列表/注册 API、
无独立生命周期管理面，生命周期跟随 run。

## 1. 请求契约

`RunCreateRequest` 新增 `mode` 字段（`"sync"` 默认，行为与现状逐字节一致；
`"async"` 走异步受理）。异步受理仍做全部**廉价**fail-fast 校验——workspace 与
active revision 存在性、条目形状与 `accepted_item_types` 入口契约、text 条目形状、
text 物化前置条件（对象存储未配置 → 503，与同步路径同）、节点配置解析与 code 版本
冻结——所以被拒的提交照样不留 run 行。逐项解析（材料存在性/就绪、连接可用性）与
去重推迟到 feeder，错误按 chunk 记录（见 §3），不再以 400 拒整批。

material/bundle item 可显式携带非敏感 `params` JSON object（#1565 通用子切片）。值原样进入
`jobs.input_json`；节点通过 `ctx.batch_payload["task_candidates"][0]["params"]` 读取，
Host 与 Worker 都复用该既有通道。省略 `params` 时 input 仍是 legacy 的 type + id 两键形状；
ref 的自由-form params 与 text 契约不变。平台不解释 params 的业务键，也不把它并入 job
identity：需要同内容多个变体的调用方使用不同 `client_token`。同一 token 同 params 的
重试保持幂等，同批或既有 job 上同 token 不同 params 拒绝（同步为 400；异步跨请求冲突按
feeder chunk error 记录）。dedup 按实际 shared-resource pins 命名空间返回命中行并比较冻结
params（空 pins 也覆盖多个实际命中，不推算 job id）；若两个请求都漏读 dedup，
`create_jobs_bulk` 在既有 job-mutation 锁内、INSERT 前复验，竞态
落败也不能把参数漂移静默当成普通重复。

params 只接受标准 JSON null/boolean/string/finite number/array/object，根必须是 object。
单条目按 canonical JSON 计算至多 16 KiB UTF-8；根深度为 1、总深度至多 4，总键数至多 64，
键名为 1–64 字符，字符串值至多 2 KiB UTF-8，每个数组至多 64 项。任意嵌套位置的
`secret` / `secret_ref` / `secret_set` 与常见 password/token/api_key/credential/private_key
形态均拒绝；secret 只能继续走节点 `config_schema` + vault，params 不做 vault 解析。这些
形状与同批 token 参数冲突属于廉价校验，同步/异步受理都在首个 run 写入前拒绝；跨请求
冲突仍遵循同步 dedup/异步 feeder 边界，同步在 collect 失败时只补偿本次新建且仍为空的 run。

响应：

- 同步：200 `RunCreateResponse`（不变）。
- 异步：202 `RunAcceptedResponse` = `{run, batch}`。`run` 是既有 RunRecord（确定性
  run id 与同步路径同 digest 公式，见 §4）；`batch` 是 `run_batches` 句柄
  （状态机 + 游标 + 计数器）。
- 进度轮询复用 `GET /workspaces/{id}/runs/{run_id}`：`RunDetailResponse` 新增可空
  `batch` 字段（仅异步 run 有），`job_stats` 照常返回实时 job 状态分布。
- 控制面：`POST .../runs/{run_id}/pause|resume|cancel`，只作用于 feeder（停止/恢复/
  终止继续建 job）；已建 job 不受 cancel 影响，沿用既有批量操作面管理。三端点与
  POST /runs 同守卫（`require_workspace_api_intake`），路由名登记进
  `API_SCOPE_INTAKE_ROUTE_NAMES`，机器闭环（提交 → 轮询 → 取消）完整。

## 2. `run_batches` 状态行（schema v99）

表形状迁移自 PR #541 的 `campaigns` 裁减版（去掉 mode/watermark/批次计数等
产品字段；`runs` 表不加反向列——最冷路径才 join）：

```
run_batches(
  run_id text primary key references runs(id) on delete cascade,
  workspace_id text not null references workspaces(id) on delete cascade,
  status text not null default 'pending'
    check(status in ('pending','running','paused','failed','completed','cancelled')),
  target_spec_json text not null default '{}',   -- items + 冻结面（见下）
  next_index integer not null default 0,         -- items 游标
  items_total integer not null default 0,
  jobs_created integer not null default 0,       -- 每 tick 重算 count_jobs_in_run
  chunk_errors_json text not null default '[]',  -- 至多 20 条（intake 先例）
  error_message text not null default '',
  created_by text not null default '',
  created_at / updated_at timestamptz, finished_at timestamptz
)
-- idx_run_batches_active: partial (status) where status in ('pending','running')
-- idx_run_batches_workspace: (workspace_id, created_at desc)
```

状态机：`pending`（受理/重置/tick 间隙，等待认领）→ `running`（单次 tick 的
认领态；非末次推进一律回到 `pending` 让下一 tick 立即再认领——intake 消费
者的 chunk 间 queued 先例）⇄ `paused`（操作员意图；feeder 跳过）；终态：
`completed`（游标耗尽）| `failed`（确定性失败：revision 消失、target_spec
损坏等；瞬时 DB 抖动走退避不转 failed）| `cancelled`（任意非终态）。DDL 走
apply fn（postgres_schema.sql 体积预算上限，v76 先例），fresh 与升级库同
路径，parity 测试钉两边一致。

v111 仅为 `run_expansion` 增加 `planning` 与 `awaiting_confirmation` 两个状态及内部
planning/退避列；上表是普通 async items run 的既有状态机，展开专用转换见 §7。

`target_spec_json` 冻结面：`items`（原始提交条目，text 条目按原文携带）、
`workflow_revision_id`、`node_config`、`node_code_versions`、
`text_default_filename`——受理时解析一次，feeder 不再回读 live 配置（与同步路径的
冻结语义一致，RUN-FREEZE-001 / EXEC-CODE-002）。

## 3. Items feeder

复用 intake queue 模式逐件对应：`claim_run_batch`（`for update skip locked`，认领
`pending` 或停滞超 600s 的 `running`）↔ `claim_intake_run`；
`consume_run_batches`（`asyncio.to_thread` 隔离 + 失败退避 1s + 空转 0.5s /
有活 0.5s→0.05s）↔ `consume_intake_batches`；统一由 `startup_tasks.BackgroundTasks`
托管启停。明确**不引入进程池**：消费循环单进程协程 + 线程隔离即够用（瓶颈在 DB
往返，不在 CPU）。

每个 tick 处理一个 chunk（`RUN_BATCH_CHUNK_SIZE=500`；intake 的 25 是按外部 CMS
调用延迟定的，items 解析是纯本地探测）：

1. **水位闸**：workspace 非终态 job 数（counter 表读取，`count_jobs_by_status`
   的 pending+running）≥ 水位时把 batch 放回 `pending` 并空转——`claim` 按
   `updated_at` 排序，多 workspace 间天然轮转公平。水位 = `min(30000,
   workflows.max_items_per_run)`（`max_items_per_run=0` 即不设限时取 30000）。
2. text 条目按 chunk 物化（`materialize_text_items`，content-hash 幂等），其余
   条目直接进解析。
3. 候选解析走 `resolve_run_items` 族（material/bundle/ref 三族 chunked 探测；
   与 intake RESOLVERS 是不同族，不共用）。
4. 去重 + 插入 + 事件记录全部走 M42 的 `JobCreationPipeline`
   （`collect_fresh_candidates` 点探测 → `insert_jobs` → `record_jobs_created`），
   写面因此全部落在已登记的 `job_bulk_sql.py` 门面内。
5. chunk 级失败（坏条目、连接失联、物化失败……）记录进 `chunk_errors_json`
   （最多 20 条）并跳过该 chunk 继续，与 intake queue 的 chunk 容错同语义；
   batch 级簿记失败（payload 损坏、revision 被删）→ `failed` + error_message。
6. 游标推进时 `jobs_created` 重算为 `count_jobs_in_run`（自愈，崩中游标的已提交
   chunk 靠 dedup 幂等吸收），并同步 `runs.created_count` /
   `runs.status='completed'` / `error_message` 摘要。

**runs.status 纪律**：异步 run 的 runs 行只取 `created`（受理与喂养中）/
`completed`（喂完）/ `failed`（batch 失败）三值——绝不取 `queued`/`processing`，
否则 intake 消费者的 `claim_intake_run`（匹配 queued 或停滞 processing）会把
items run 当 intake batch 认领。feeding 进度由 `batch` 字段与 `created_count`
承担。

## 4. 确定性 run id 与盲重试

异步受理的 digest payload 与同步路径逐字节同形（`workflow_key` / `source_kind=
"items"` / 原始 `items` / `node_config`），同一提交两模式同一 run id。受理 =
`create_run` upsert + `run_batches` upsert：

- 首次：`create_run(status='created')` 建行 + batch `pending`。
- 盲重试（batch 在途/暂停/完成且未枯竭）：upsert 幂等 no-op，返回同一 202 句柄。
- 上次 `failed`：run 行由 `RUN_UPSERT_CONFLICT` 的 failed→created 臂治愈，batch
  行由 guarded UPDATE 重置（cursor 归零、计数清零、回 `pending`）——重喂全程经
  dedup 探测过滤已建 job，等价 intake 的 resubmit 语义。
- `completed` 但 job 被部分删除（live 数 < `jobs_created` 记录值）：同一个原子
  guarded UPDATE 重置重排队（`requeue_completed_run_if_depleted` 先例）。
- job 写入的并发认领仲裁不变：`create_jobs_bulk` 的 ON CONFLICT ownership
  （先写者赢）是最终防线，feeder 与并发同步提交竞速同一 item 时输家自然落空。

## 5. 边界与非目标

- 异步模式不改变每 run 条目上限：`workflows.max_items_per_run` 照常约束提交
  （它同时钳制水位）；超出请分批提交。Campaign 的 manifest/桶上传通道不属于
  本设计（产品实体不复活）。
- cancel 只停 feeder，不取消已建 job；后者走既有 job 批量操作（其异步化是
  #946 的独立切片）。
- EXEC-GENERATION-002：本设计不产生新的五表（jobs/job_nodes/node_runs/
  executor_leases/agent_execution_requests）写面、产物字节写面或清单行写面——
  job 创建全部经 `JobCreationPipeline.insert_jobs`（已登记
  `server/app/jobs/queries/job_bulk_sql.py`），`run_batches`/`runs` 簿记不属于
  注册表钉住的三族，故注册表无需新增条目（新增反而被 stale-entry 检查拒绝）。
- Studio UI 不变（异步提交接线属后续切片）；对外 API 行为新增（`mode` 字段 +
  202 + batch 句端点），api.ts 经 `export_openapi` 机械重生成。

## 6. 任务中心读取/归档面（#1157 phase3，schema v100）

Studio 任务中心（`/workspaces/:id/tasks`）以 `run_batches` 为唯一数据源，对外
同时开放给 #626 机器通道（「提交 → 轮询 → 取消 → 归档」闭环收尾臂）：

- `GET /workspaces/{id}/run-batches?view=active|ended|archived&limit&cursor`：
  三视图。`active` = pending/running/paused，v111 起也包括 expansion 的
  planning/awaiting_confirmation（进行中按发起时间倒序、排队按提交顺序；
  全量不分页，响应恒带 `active_count` 徽标计数）；`ended` = 终态
  且未归档且仍在自动归档窗口内（finished_at ≥ now−7d），keyset
  (finished_at desc, run_id desc)；`archived` = 终态且（`archived_at` 置位
  或 finished_at < now−7d），keyset (coalesce(archived_at, finished_at)
  desc, run_id desc)。列表项在 #1117 句柄上扩 `created_by` / `archived_at` /
  `archive_source`（manual | auto | null）。
- `POST /workspaces/{id}/run-batches/{run_id}/archive`：手动归档，一条
  guarded UPDATE 仲裁全部竞态（跨 workspace id、非终态、重复归档 →
  404/409，不静默成功）。
- **自动归档是查询口径**：终态且结束超过 7 天自动从 ended 视图落入
  archived 视图（`archive_source=auto`），无任何写入；手动归档置
  `run_batches.archived_at`（v100 新增列，部分索引服务归档视图与
  retention 探针）。盲重提治愈（`reset_run_batch_for_resubmit`）会清空
  `archived_at`——治愈的 batch 是活的，不留在归档视图。
- **归档 retention**：execution retention sweep 增加无条件臂（不经
  `execution_retention_days` 闸）：手动归档行 `archived_at` 满 90 天、
  自动归档行 `finished_at` 满 97 天（7d 窗口 + 90d 留存）分批物理删除
  （每批一个短事务，删除即进度，无游标）。
- 卡片数据模型 source-agnostic（`kind: run-batch | job-batch-op`）；本切片
  只接 run_batches，job_batch_operations 的任务中心接入复用同一页面与卡片
  组件（前端 `features/taskCenter`）。

## 7. 通用批量展开与 lineage（#1565，schema v111）

目标 workflow 的唯一 start entry 可声明 `run_expansion: {node, artifact}`。`node`
必须是可执行节点，`artifact` 必须逐字等于该节点 `outputs` 中的一项。planning 的
祖先闭包不得包含 `approval`：隐藏 planning job 无法提供人工审批面；planning 之后
真实 jobs 中的审批门不受此限制。提交仍走
`POST /workspaces/{id}/runs`（sync/async 都返回 202），但输入必须且只能是一份由
#1548 生成的 package-share manifest material；平台校验 manifest 字节 hash、ready
receipt、source package/job/artifact、普通 bundle 与 material provenance 的一致性，
不接受任意 material/bundle id 作为展开描述符来源。

- 原 run 仍只有一条 `run_batches` 行，不引入 RunPlan、planning 列表或新的用户资源。
  内部 planning run 使用 `source_kind=run_expansion_planning`，普通 runs 列表在 SQL `ORDER/LIMIT`
  之前过滤，避免最新 limit 个 internal 挤出较老用户 run；普通 run 详情对 planning run 与
  unknown/foreign 一样返回 404，内部读取仍用原始 `get_run` 或显式 `include_internal=True`；
  planning job 同样从普通 Jobs 列表、snapshot、facets、统计与事件 patch 中排除，直接详情、
  产物、日志、input-sources 与操作路由统一 404；合法 workspace API token 的 external status、
  artifact manifest/local/object raw 也在服务层复用同一可见性复核，显式/筛选批量选择不能变更它；
  failed-node-runs、
  Studio recent-failures、DAG node counts 及 rerun-by-failure 初始页/流式续页同样隐藏。
  原始空 ids 且无 filter 才表示「全部可见失败 jobs」；显式 ids/filter 经可见性过滤为空只能 no-op，
  不得回退成全量选择，planning id 也不冻结进 async operation。scheduler、feeder 与内部 artifact
  核查继续走原始 `get_job` 或显式 `include_internal=True`。
  planning job 使用同一 frozen revision/config/code，以 `until_node` 执行声明节点；
  execution mode 在 `create_jobs_bulk` 的 INSERT 内原子确定，不存在先 full 后切换的调度窗口。
- planning 阶段为 `planning → running（单 tick）→ awaiting_confirmation`；目标节点以
  既有 `paused/target_reached` 或 `completed` 收尾后，feeder 读取**该节点该名称**的精确
  artifact（对象副本校验 SHA256；无对象清单时只允许新 job 的受控本地副本），上限 64 MiB。
  存储瞬时故障释放为 `planning` 并写 `planning_not_before`， malformed、hash 不符、节点失败、
  缺失 artifact 均为确定性 `failed`。job assignment、waiting release、确定性 failure 与
  complete 共用 claimed `run_id + planning_job_id + planning_attempt` CAS，且仅当当前行仍为
  `running/planning` 才生效；assignment 另保留 empty-or-same 守卫，空 job id 只匹配仍未赋值的
  同 attempt，`ensure_planning_job` 返回后更新 claim 快照。stale attempt 的
  success/hash/descriptor/transient 结果不写 batch
  或 run，也不覆盖 pause/cancel。确定性 failure 的 batch/run 更新在同一事务；complete 的
  awaiting batch 与 run 的 created_count/status 也在同一 CAS 事务更新，避免后续 feeding
  状态被旧 feeder 回写。终态 planning 的 accept/reset 也将调用方观察到的 planning_attempt
  纳入同一 CAS：只有该代次仍为可重置终态才递增 attempt 并清空 assignment；stale reset 返回
  409，batch/run/job/acceptance 均不写。活跃同 attempt 的盲重试仍幂等复用；失败后新请求读取
  最新代次，生成新的 deterministic planning token/job，绝不复用失败 attempt。
- `run_items.json` 只接受 `{format: "agent-legion-run-items-v1", items: [...]}`。每个
  descriptor 只允许 `source_job_id`、可选 `params` 与可选 `title`；title 是 Unicode 非空、
  最多 200 字符且不含 Cc 控制字符的展示元数据，缺省为 `source_job_id 末12位 + 全局 item 序号`；
  legacy 缺 title 的 expanded_items 在 500/chunk 创建时也使用同一全局位置，preview 与 jobs.title 不漂移。
  title 冻结进 expanded_items 并同时出现在预览与最终 jobs.title，但不进入 client_token、job id、
  dedup、params 或 storage path，重复标题不是身份；planning_content_hash 覆盖 descriptor 原文。
  非空、去重、上限为
  `min(workflows.max_items_per_run, 30000)`（配置 0 时取 30000）。`source_job_id` 必须属于
  manifest，平台把它映射为该 share 已发布的普通 bundle。`params` 原样冻结并复用 §1 的
  非敏感 JSON 限制；平台不解释任何业务键。
- `GET /workspaces/{id}/run-expansion` 复用 run-confirmation 的 workspace-member 只读边界，
  仅投影 `{run_expansion, node:{key,label,config_schema}}`；`secret`/`secret_ref` 字段及其 required
  引用被移除，无展开声明时两个字段均为 null。它不返回完整 authoring YAML、节点执行档案、配置值
  或 secret，也不放宽 `/workflow-revisions/active` 的 admin-only 权限。
- `GET /workspaces/{id}/runs/{run_id}/items?cursor&limit` 从 `awaiting_confirmation`
  起可分页预览（limit ≤ 500，position keyset），响应同时投影同一 payload 快照中的
  `planning_content_hash` 供确认前内容校验，预览条目同时返回与最终 Job 一致的 `title`，
  但不暴露 `target_spec` 或 storage key。
  `resume` 从 `awaiting_confirmation` 进入 `pending`
  即完成确认并开始按 500/chunk 创建真实 jobs；`pause` 可作用于 planning、awaiting 与 feeding，
  `resume_status` 使暂停后恢复先回到原阶段。重复 resume 在未暂停/非 awaiting 时仍为 409。
  `cancel` 只终止原 batch 后续推进，不取消已经创建的 planning 或真实 jobs。
- 展开 item 的 `client_token` 是 `sha256(run_id, item_index, source_job_id)` 的 64 字符
  不透明编码，不含 params 或变体名。重放保持同一 job id；同 token params 漂移继续由 M53
  dedup 复检拒绝。每个 expansion chunk 在 job 写入后重建缺失 lineage，再推进游标；任何可能
  发生在 job commit 后的创建/lineage 异常都使 batch `failed` 且游标不动，瞬时错误与确定性复验
  冲突均不得 record-and-skip 或完成。相同输入重提交后，dedup + lineage `ON CONFLICT` 重放补齐
  同一 job 的来源链，不会双建或改写来源；普通非展开 run 的 chunk 容错语义不变。
- `run_item_sources` 固定 run item/job 到 source workspace/package/job/artifact/version/hash
  与普通 target bundle/material/hash 的关系，params 快照与 job input 同步核对，行更新由 DB
  trigger 拒绝。`GET /workspaces/{id}/jobs/{job_id}/input-sources` 返回该通用来源链和 params，
  不暴露 storage key；普通 job 返回空 sources。上述两个新 GET 只继承普通 workspace 读权限，
  不扩大 Studio scoped token 的直接副作用面。
