# 执行代次协议（EXEC-GENERATION-001）与三平面一致性

本文是执行代次协议（execution generation protocol）的现行架构文档：它描述
workflow 升级/重跑与并发执行之间的串行化机制、执行态平面的一致性论证，
以及审查同类并发改动时复用的对抗审查 checklist。invariant 注册表的正式表述
见 `config/architecture/architecture-invariants.yaml` 的 EXEC-GENERATION-001
条目；反向审计证据见
[architecture-evidence-matrix.md](architecture-evidence-matrix.md)
的同名行。本文不写行号——以模块级文件引用为准。

## 1. 问题背景（issue #759）

Job 的执行状态由调度（claim/enqueue）、执行回报（finish/fail）、人工审批、
清扫器（sweeper）与突变操作（rerun / run-to / workflow upgrade / approval
rework）多方并发读写。突变操作会重置执行现场（节点状态、产物清单、分片行），
而在途的旧操作可能在突变提交后才落地。重构前存在三类竞态：

1. **升级覆盖执行中状态**：workflow upgrade / rerun 重建 `job_nodes` 行时，一次
   旧的 claim 或 finish 可能在重置完成后才把节点翻回 running/completed，覆盖
   新现场；或按已被重置抹去的旧 revision 继续执行。
2. **重跑与在途 lease 交错**：迟到 finish、迟到 failure 记录、心跳过期清扫、
   孤儿 running 行恢复等边缘写路径各自为政，没有一个统一的「这次写属于哪一轮
   执行」判定；旧轮次的清扫甚至会把新轮次重建的 pending 行翻成 failed。
3. **批路径死锁**：批操作（finish_many、批 claim、sweep）与 mutation 侧以不同
   顺序访问同一批 job 的行锁与 advisory 锁，交叉即 AB-BA 死锁（40P01）。

协议的目标不是消灭并发，而是给每个执行态写面一个共同的**代次（epoch）判据**：
突变把 job 推进到新一代，一切持旧代次的写面在新一代面前自动放弃或降级为
收尾-only。

## 2. 协议定义（EXEC-GENERATION-001）

### 2.1 代次列（schema v85）

`jobs.execution_generation` 是单调递增的执行代次权威源，镜像到各写面自有
的行上（DDL 在 `server/app/db/migrations/execution_generation.py`，apply-fn
风格，幂等）：

| 表 | 盖戳时机 | CAS 语义 |
| --- | --- | --- |
| `jobs` | 突变事务内 +1（唯一 bump 源） | 所有比较的现值基准 |
| `job_nodes` | 重置/重建时盖新戳；park approval 盖当前戳 | recover / not_applicable 批写按戳判别归属 |
| `node_runs` | claim 时盖戳 | finish 的 CAS 比较 lease 戳而非本行 |
| `executor_leases` | claim 时盖戳 | finish 比较 lease 戳与 jobs 现值 |
| `agent_execution_requests` | enqueue 时盖戳 | claim / sweep 比较请求戳与 jobs 现值 |

`default 0` 让 v85 之前的存量行天然一致：在途旧 lease 与其 job 同为代次 0，
新增 CAS 对其放行，行为不变。

### 2.2 突变侧：唯一锁域与 bump 点清单

每个重置执行状态的突变都运行在 `lease_guarded_mutation`
（`server/app/jobs/atomic_mutations.py`）事务内，事务**首句**取全库统一的
per-job advisory 锁 `pg_advisory_xact_lock(hashtext('job-mutation:' || job_id))`，
随后复查 active lease / running 节点（`JobMutationConflict(busy)` 拒绝）。突变
侧只取本锁、**不取任何池级锁**。bump 恰好一次，fold 进突变自身的 jobs UPDATE
（`returning execution_generation`），重置/重建的 `job_nodes` 行盖同一戳。

显式 rerun 的唯一 reporting 例外由 `agent_broker/reporting_spool.py` 在同一锁事务内先处理；
`agent_broker/reporting_candidates.py` 用 request-driven 与 lease-driven 的保守 union 构造候选：
闭包相关 active lease（含 lease-only）和 reporting request 都不会因关联失败而消失。
`request.lease_id` / `request.execution_id` 是可靠关联，共享非空 `node_run_id` 只用于发现不确定候选；
两条连接标识同时漂移时仍可由 run 或仍在 running 的 lease-only 历史行发现。无可靠关联的 reporting
request 即使 run settled 也保留显式 unmatched candidate；只有 request/lease/run/generation 全身份精确
匹配的 released lease 且 run settled 才证明普通 result completion 交接并豁免，run 身份明确包括
`node_runs.job_id/node_key/execution_generation`，不只是 run id/status。settled lease-only 继续不阻塞；
active exact 但 run settled 也不是可撤销 owner，preview/commit 均 busy。仅重置闭包内、request/lease/
node_run 的 execution+generation 全部精确对应、run 仍 running 且 run 的 job/node/generation 也与
request/lease 一致的 reporting ownership 可撤销；request
取消、lease 释放、历史 run 转 cancelled 与后续 bump/节点重置同事务提交或回滚。claimed、闭包外
reporting、身份漂移或无精确 reporting owner 的 running 行继续 `busy`；闭包内任一 active reporting
身份不匹配（含过期 active）也先 `busy`，绝不靠 `reporting_owned=false` 放行。身份相符但过期的
active reporting 必须撤销，否则旧请求会继续占每节点唯一 active-request 槽。run-to /
upgrade / delete 不接这条例外；pause 与 run-batch cancel 只暂停新 dispatch / feeder，不撤销
仍有权的 reporting spool。

候选发现 SQL 位于 `agent_broker/reporting_candidate_sql.py`：active lease 与 request 分别先按 job
作用域锚定，三条身份连接各自 join，完全未命中时走独立反连接分支，再按
`(lease_id, request_execution_id)` 主键对 `UNION` 后投影上述标志。这保留跨 job 身份漂移与原整行
union 的去重语义，不会因拆分 left join 增加空候选。schema v128 为 `requests.job_id`、
`requests.lease_id` 与 active `leases.node_run_id` 建索引。身份连接、反连接与最终 hydration 均用
相关 LATERAL / NOT EXISTS 子查询和语义不变的 `OFFSET 0` 阻止上拉成全局 join，不依赖 planner
自动选择 nested loop，也不使用 planner hint 或全局设置。
`tests/db/test_reporting_candidate_queries.py` 以原 OR 查询逐行对拍（含 40 个随机数据集、200 次
job-scope 比较），并用真实大规模历史的 `EXPLAIN (ANALYZE)` 钉住跨 job 历史 40k→80k 与
other-job active lease 64→128→1,152→8,192 时的 16 候选、无相关 Seq Scan 和有界 base row work。

同一身份族在 artifact refresh、single/batch heartbeat、release-slot、result `claimed_payload` 与
`mark_done` 的 request↔lease join 上都要求 execution/job/node/node_run/generation 相等；sweeper 的
候选扫描与锁内重读还要求 `node_runs.job_id/node_key/execution_generation` 与 request/lease 一致，
只在全部等式成立时清理，run 字段漂移同样保守跳过。single/batch rerun precheck 先读 ownership
候选、再读 `job_nodes`，使 finish 可在两次读之间提交，避免把旧 running 节点快照与完成后的空 owner
误组合为 busy；commit 在 job-lock 内保持同样的判定顺序。`finish_lease` 仍以 lease 为完成写闸，其
result 入口先经 `claimed_payload` 拒绝漂移，不改变既有完成语义。

| 入口 | bump 点 | 说明 |
| --- | --- | --- |
| rerun / approval rework / run-to-with-start | `mark_nodes_for_rerun`（`server/app/jobs/atomic_mutations.py`） | 共用的唯一 bump 点；同事务取消受影响节点的 queued agent 请求（`_cancel_queued_sql`，含 manifest trim）、删分片行、删被暂存产物的 `job_artifacts` 清单行 |
| run-to（无起始节点） | `apply_run_to` → `set_run_to_control(bump_generation=True)` | run-to-with-start 同事务已由 `mark_nodes_for_rerun` bump，这里不再 bump——整事务恰好一次；重置集 = closure ∩ 非 completed，同事务暂存其产物并删清单行 |
| workflow upgrade（clean） | `upgrade_job_workflow_inherit`（`inherit_nodes=∅`；`server/app/jobs/workflow_upgrade_mutation.py` 为 legacy 薄封装） | fold 进 revision 切换的 jobs UPDATE；bump 先于节点行重建，重建行盖新戳；节点集合整体替换，同事务按 job 作用域了结全部 queued 请求（`cancel_queued_requests_for_job`）——遗留行无人 claim 时会把 `has_active_request` 的闸门外重派无限期挡住；产物失效由输入保护计划（`input_protection_plan` 的 keep 集）与 removed 面（`removed_artifact_face`，按名判定：旧 output − 新 output − 新消费名）**唯一**判定，服务装配暂存时清单行全量清空（除 keep 集，`full_manifest_cleanup`）——被删生产者的产物若已转移为新输入则受保护，不按旧定义重枚举 outputs；被删节点的 run history 经 `extra_run_keys` 一并暂存；node_shards 按 job 作用域删除 |
| workflow upgrade（inherit） | `upgrade_job_workflow_inherit`（`server/app/jobs/workflow_upgrade_mutation_inherit.py`） | fold 进 revision 切换的 jobs UPDATE；保留的 inherit 行不改戳，新增/重置行盖新戳；零重跑（全部继承，如只改展示字段）时作业状态按保留节点终态推导（全 completed → completed），不翻 queued——零重跑不会再产生执行事件来聚合状态（codex #776 复审 P1） |

不 bump 的突变：resume、delete、approval park（park 只盖当前戳，自身不推进
代次）。delete 不需要了结 queued 请求：`agent_execution_requests` 对
jobs/workspaces 均为 on delete cascade，行随删除物理消失。未被重置的节点行
永不改戳——这是审批门语义成立的前提（见 2.4）。

### 2.3 执行态写面：CAS 面清单

每个写面先与突变侧互斥（取同一把 `job-mutation:<job_id>` 锁），再把自己携带的
期望代次与锁下重读的 `jobs` 现值做 CAS。**fail-closed：对不上就不写**（或只
收尾不翻转）。共享 helper 是
`_lease_control.lock_job_mutation_and_read_generation`
（`server/app/executors/_lease_control.py`）：取锁 + 读现值一步完成，jobs 行
不存在返回 None，任何期望代次都算过期。

| 写面 | 位置 | 过期语义 |
| --- | --- | --- |
| code 池 claim | `claim_lease`（`server/app/executors/_lease_claims.py`） | 拒绝 claim，零写入；claim 成功时给 `node_runs` / `executor_leases` 盖当前戳 |
| agent/远端 claim | `evaluate_candidate`（`server/app/agent_broker/claim_evaluate.py`） | 按突变侧同款语义取消 queued 请求（终态 + manifest trim），节点保持 pending，下一调度轮以新代次重新入队 |
| agent 请求入队 | `enqueue_request`（`server/app/agent_broker/enqueue.py`） | 打包（按代次 N 评估）与 INSERT 之间夹着 bump 时直接不插入；否则无人 claim 的过期 queued 行会把重派挡在 `has_active_request` 之外 |
| finish（含分片臂） | `finish_lease`（`server/app/executors/_lease_lifecycle.py`） | 锁内重读 lease 仍 active 才收尾（codex #774 P1）；lease 释放与 `node_runs` 终态照常，但跳过 `job_nodes` 翻转、`sync_job_status` 与 until_node 暂停 |
| fail_without_lease | `server/app/executors/_lease_config_failure.py` | 整个配置失败记录跳过，节点保持 pending 等下一轮 |
| approval park | `park_awaiting_approval`（`server/app/executors/_lease_approval.py`） | 评估代次过期则跳过 park；成功的 park 给 gate 行盖当前戳 |
| approval 决策 | `approve_gate_atomic` / `reject_gate_atomic`（`server/app/jobs/queries/approval_decisions.py`） | 锁下状态守卫（`ApprovalGateConflict`）；**刻意不做代次比较**，见 2.4 |
| lease 过期清扫 | `expire_stale_leases`（`server/app/executors/_lease_expiry.py` 等） | 过期代次的回写跳过 |
| 孤儿 running 恢复 | `recover_orphaned_running_jobs`（`server/app/executors/_lease_write_paths.py`） | 只认盖了现值戳的 running 行，旧戳行拒绝复位（防永久卡 running 的闸门由 claim 盖戳保证） |
| agent sweeper | `sweep_expired_claims`（`server/app/agent_broker/sweepers.py`） | 过期代次：lease/node_run 对账照常，请求**取消而非 requeue**（requeue 会双跑），`job_nodes` 绝不动；同代次超 requeue 上限的终态分支只翻仍 `running` 的节点，job 状态经 `sync_job_status` 推导（#943） |
| 两个 queued-request sweeper | `fail_stale_definition_requests`（`server/app/agent_broker/sweeper_definitions.py`）、`fail_unclaimable_model_requests`（`server/app/agent_broker/unclaimable.py`） | 无锁扫描 + 逐候选 `sweep_generation.lock_sweep_candidate` 前奏（advisory 锁先于请求行 FOR UPDATE，防 AB-BA）；过期请求按突变侧语义取消，同代次保留原 fail 语义 |
| 分片 fan-out | `materialize_shards_guarded`（`server/app/workflow_worker/shard_fanout.py`） | 锁 + CAS 在事务最前（先于任何 `node_shards` 写）；过期则跳过物化与空 fan-out 完成，节点等下一轮 |
| ready-gate not_applicable 批写 | `mark_nodes_not_applicable_many`（`server/app/jobs/queries/job_node_lifecycle.py`） | 每条目携带评估时读到的代次，批内逐 job 锁下重读，过期条目跳过（跳过的条目下一轮重评估——bump 改了扫描 mark） |
| 调度脏跟踪 | `list_active_job_marks`（`server/app/jobs/queries/job_scan_marks.py`） | 扫描 mark 列含 `execution_generation`：bump 即 mark 变化，缓存的 ready 候选自动失效 |

### 2.4 审批门：为什么移除代次比较

bump 是无条件全局的——分支 B 的一次 rerun 也给整个 job +1——而重置只给闭包
内的节点行盖戳。如果决策侧比较「gate 行戳 == jobs 现值」，兄弟分支的 bump 会把
未被重置的已 park gate 误判过期，而 `awaiting_approval` 不可重新 park，等于永久
brick。现行语义：决策写在 `job-mutation` 锁下只做状态守卫——gate 自身被重置时
状态先离开 `awaiting_approval`（pending/stale），状态守卫拦住针对旧 gate 的迟到
决策；重新 park 后到达的决策面向新一轮待审，接受即正确。

### 2.5 锁序与批序全序

锁序是写死的不变量（advisory xact 锁提交才释放，savepoint 回滚不释放）：

| 层级 | 锁域 | 持有者 |
| --- | --- | --- |
| 1（最外） | 池级锁：`code-pool` / `agent-ws:<workspace_id>` / `agent-worker:<worker_id>` | claim 与批路径（批的 code-pool 在写事务首句集中决策，#1149）；`workspace_node_limits` 配置写（#1149，共享 code-pool，先于任何 limit 行写）；mutation 侧**永不取** |
| 1.5 | `artifact-authority:<key>` | promote 事务首句（多 key 升序），串行化产物字节面的备份/copy/登记/恢复；无 lease direct upload 同样在 PUT 前取并持到登记提交；S3 GC 对候选批按 key 升序 try-lock 并持到 fresh revalidate + DeleteObjects 完成，全部 fresh roots probe 复用 guard 连接（pool size 1 不嵌套取连）；mutation 侧不取，与池锁无共持 |
| 2 | `job-mutation:<job_id>` | mutation 侧首句；所有执行态写面在池锁之后（或无池锁直接）取；job 创建（`create_job` / `create_jobs_bulk` 每个 chunk）事务首句、先于 mkdir 与任何行锁（#1083） |
| 2.5 | `artifact-manifest:<job_id>` | 无 lease `record_remote_many` 走 manifest-first（写事务首句，按 job_id 排序去重）；direct upload 在 authority 锁内通过 `_register_row_tx` 登记前获取；recovery 最终 try-lock（见 §4 第 18 条） |
| 3 | `implementation-publication:<workspace_id>` | upgrade guard 事务（无条件，先于 active revision 重读）；发布侧共享（见 2.9）；recovery 最终 try-lock |
| 4 | `skill-lock`（全局单文档域） | skill 锁文档写与 upgrade 重验（见 2.9） |
| 5（最内） | 行锁（`FOR UPDATE` 等） | 各写面自身 |

无环论证：mutation 侧不取池锁也不取 artifact 锁，发布侧不碰 job 行也不取
job-mutation 锁，跨层只有单向边（artifact-authority → job-mutation / artifact-manifest；池锁 →
job-mutation；job-mutation → artifact-manifest → implementation-publication → skill-lock）。无 lease
`record_remote_many` 只取 artifact-manifest，direct upload 按 artifact-authority → PUT →
`_register_row_tx`（内部获取 artifact-manifest 后登记）前进，GC 只持 artifact-authority，发布只取 implementation-publication，
不存在反向边；普通 rerun 不取 artifact-manifest。
enqueue 不持池锁、直接取 job-mutation，环保持无环。#1149 的两个新持有者不
破序：批 claim 的 code-pool 在写事务首句集中获取（先于全部 job-mutation），
agent-worker 域是 per-worker 的且同 worker 的单条/批写事务都在
agent_workers 行锁上先行串行化，无跨会话对在「一方持 code-pool」时争
agent-worker；workspace_node_limits 配置写只取 code-pool（唯一调用方事务内
的 workspaces 行锁先于它——全部 limit 写共享同一条固定内部序，且无其他
code-pool 持有者请求 workspaces 行）。

**批序全序**：每个跨 job 的批（finish_many、try_claim_many、expire、recover、
agent sweep、两个 queued-request sweep、批 claim 的每个候选——code 也包括）
一律按全库唯一序 `(hashtext('job-mutation:' || job_id)::int, job_id)` 遍历，
没有 ws 分桶；agent-ws 是 pool 级锁，批 claim 在起始阶段按实际 ws 锁键升序
预获取，不作为 job-mutation 批序的元组前缀。孤儿项的锁键同样按 id 直接计算
（advisory 锁不依赖 jobs 行存在），job_id 收尾决胜。单一
全序保证任意两批不会以相反顺序走同一对 job。job 创建批（`create_jobs_bulk`
的每个 chunk，#1083）只含单一 workspace，`lock_job_mutations_sorted` 使用同一
全序的 `(hashtext('job-mutation:' || job_id)::int, job_id)` 后缀，而不是另起
纯 job_id 排序。

**Heartbeat / result finish 行锁决策矩阵**（#1449）：job-mutation 全序与
executor_leases 全序是两个独立维度，不能用 finish 调用顺序代替 lease 锁序论证。

| 路径 | job-mutation 锁 | 请求行锁 | executor_leases 行锁 | 冲突重试 |
| --- | --- | --- | --- | --- |
| 批量 heartbeat | 不取 | 按 execution_id 排序 | 同一 execution_id 顺序逐项续期 | 不新增；靠共享锁序消除本环 |
| `finish_many` | 先按全局 `(hashtext, job_id)` 序集中预取 | 不在本事务触碰 | 随后按 execution_id 排序集中 `FOR UPDATE`，再按 job 序执行 finish | 保留既有有界幂等重试 |
| 单条 finish / heartbeat | 单 job / 不取 | 单请求 / 不触碰 | 单 lease，不构成多项 AB-BA | 保留各自既有语义 |
| rerun reporting-spool 撤销 | 首句持有 | 撤销时按 execution_id 排序 | request → lease → node_run，与 heartbeat 的请求→lease 序一致 | 身份或 rowcount 变化即整事务回滚并返回 busy |
| agent expired-claim sweep | 无锁候选扫描后按全局批序集中预取 | 全部 job 锁后按 execution_id 排序 `FOR UPDATE SKIP LOCKED`，重读 state/heartbeat/lease | 行锁内复核后才处理 | 候选消失即跳过；不再持请求行等待 job-mutation |
| `mark_done` | 不取 | finish 提交后的独立事务 | 不触碰 | 批臂保留既有有界幂等重试 |

#1449 的修复前环是批量 heartbeat 与 `finish_many` 各持一张 lease、再交叉
等待对方 lease；它不是 #690 的 node-counter 三方环。预锁不改变 finish 的代次
CAS、lease ownership、queue-order verdict 或 finish→mark_done 两阶段提交顺序。

**创建入锁域**（#1083）：job 删除的提交后清理在 `job-mutation` 锁下复核行
不存在才把 job_dir rename 入 `.trash`；创建路径在 mkdir / upsert 之前取同一把
锁并持到提交，二者互斥，同源重建要么在复核前已提交（清理整体跳过），要么等
rename 完成后才 mkdir 空目录。删除事件广播也在 `job-mutation` 锁的只读短事务内
复核 jobs 行仍不存在后才记录/发送；复核发现同源重建或复核失败时跳过广播，避免
旧 job 的 deleted 事件误删新 job（#1357）。

### 2.6 artifact 消费关系索引：唯一枚举处

「谁消费哪个 artifact 名」由
`server/app/workflows/workflow_consumption.py` 的
`artifact_consumption_index` 统一枚举，三条渠道：

- `node.inputs` 声明：名 X 的生产者 → 声明 X 的节点；
- RMW：inputs ∩ outputs 同名不构成自边，但仍作为生产者向其他 consumer 传播；
- `edge.condition.artifact`：分支评估在 source 完成后读该文件决定是否激活
  target——target 是该名的隐式消费者。条件产物可以与边不相邻（任意节点
  生产），此时 producer→target 隐式边是唯一的传播通道；少了它，重跑/升级
  会留下旧条件字节，分支评估静默走错分支。

下游闭包 = 显式边 ∪ 索引导出的隐式消费边（`dependency_children` /
`dependency_downstream`，隐式边可能成环、环内互染是保守方向）；rerun /
run-to / approval rework 一律走它，不允许各自重遍历定义。hydration 的恢复面
（`input_hydration.live_probe_names`）以索引键集为全集、再按本轮 node
statuses 收窄：只恢复「有可运行消费者的 inputs ∪ 可评估条件边（target 可运行
或 source completed）的条件产物」——终态分支的历史消费名不再是全 job 屏障
（#759 复审 P1）；upgrade 的输入保护计划在同一索引上判定（§2.10）。

这是代次协议的前提：闭包划错，CAS 护住的现场本身就是错的。

**条件产物的生产者屏障**（#759 ③ 对抗复审 P1 族）：把 `edge.condition.artifact`
纳入闭包后，分支评估侧必须配对状态屏障——条件 artifact 有非终态生产者时判定
不可信：`evaluate_branches` 逐边推迟在途条件边（可判定的兄弟边照常裁决，在途边
的 target 可达集本轮不参与 not_applicable 标记——整源推迟会把可判定兄弟边挟持
成永久挂起，多源汇合下其他 source 也不能钉死推迟 target），`find_ready_nodes`
不就绪相关 target（`condition_barrier.condition_producer_in_flight`，与调度侧隐式
生产者屏障共用同一张 `artifact_producers` 索引与同一组终态集合）。否则重跑条件
生产者会把「暂存删除后的缺失」当成条件 false，把 gated 分支永久标成
not_applicable；RMW 保留的旧字节会被当真值走错分支。屏障排除「自门控」生产者
（`branch_gated_keys` = target 及其**合并**下游闭包——显式边 ∪ 隐式消费边，
`dependency_downstream`）：条件由被门控分支内部产物决定的定义按文件语义评估
（缺失即 false），对它们设障是循环等待（显式与隐式两种自门控形态都会永久
静默挂起，③ 二/三轮对抗复审）。

### 2.7 写面登记与静态强制（EXEC-GENERATION-002）

本协议经多轮对抗审查收敛后，同一类残余风险只剩一种形态：新写面绕过共享
helper 直写执行态。因此写面全集由机器钉住
（`config/architecture/execution-write-surfaces.json`，检查脚本
`scripts/architecture/execution_write_surfaces.py`，接入
`scripts/check_architecture.py` 管线）：

- **执行态写面**：字符串 SQL 中对 `jobs` / `job_nodes` / `node_runs` /
  `executor_leases` / `agent_execution_requests` 五表的 `insert into` /
  `update`，模块级白名单 `state_write_modules`；
- **产物字节写面**：artifact key 的 `put_stream(` / `copy_object(` 调用点，
  白名单 `artifact_byte_write_sites`（storage 层自身实现豁免——它是抽象
  本体而非写面）；
- **产物清单行写面**：`upsert_artifact_row_tx` / `ARTIFACT_ROW_UPSERT_SQL`
  引用点，白名单 `manifest_row_write_sites`（helper 定义模块豁免）。

命中注册表外的写面即 CI 报错；注册表条目对应的写面消失（文件删除或重构）
同样报错——注册表与实际扫描双向一致，防漂移。新增执行态写面的正规通道：走
`lease_guarded_mutation` / `lock_job_mutation_and_read_generation` /
`upsert_artifact_row_tx` 等共享入口，并把条目（含 `via` 指向的 helper）加进
注册表；机器检查是兜底，§3 的人工切面（降级语义、锁序、批序）不变。

### 2.8 产物字节与清单平面：统一 promotion 协议

在 finish CAS **之前**落地的产物写口（Worker 回传 promote、本地 code 执行的
D12 镜像上传）与 finish 内的清单登记共用同一个 primitive
（`server/app/executors/_artifact_promotion.py` 的
`promote_to_authority_guarded`）：

1. **staging 先行**：字节永远先落 staging key，**绝不直写 authority key**——
   本地臂每次调用生成独立 attempt 命名空间（并发同 lease 重试的锁外
   `put_stream` 互不覆盖、finally 清理互不误删，codex #774 P1）。远端臂的新
   claim/refresh 使用 `jobs-staging/<ws>/<job>/<lease>/worker/<name>[.gz]`：
   同 lease 重试重建同一 key，requeue 的新 lease 使用新命名空间，旧 lease 的
   迟到 PUT 不能污染新 lease。pre-v10 execution key 只允许在途结果 drain：
   raw/gzip 都强制流式 digest（包括 `spot_check=0`），CopyObject 以 HEAD 核验的
   ETag 条件执行，分别关闭 HEAD 前污染和 GET→Copy 窗口；仅该 copy 接缝的
   PreconditionFailed/412 转为 `RemoteArtifactUnavailable`，走 503/重试并保留
   active lease，其他 digest/validation 412 仍按原失败语义。
   **promote→finish 提交之间的窗口内绝不删 staging 源**——并发 /result
   重试在此窗口仍要 verify/promote 它，先提交者删源会把已完成节点冤判成
   failed（#774 对抗复审 P1）；staging 源只在 finish 提交后由完成方删除，
   其余结局的残留交 bucket lifecycle / `s3_jobs_gc`。
   既有 authority 对象先 server-side 备份到**按调用唯一化**的回滚 key
   （attempt 维度——先提交者的锁外清理删不到并发重试者的备份，codex
   #774 P1）；
2. **按 key 串行**：同一 authority key 的并发 promote 经
   `artifact-authority:<key>` advisory 锁（升序、任何字节操作之前取）全程
   互斥——备份、copy、权威复查与失败恢复（commit 时刻失败除外，见 §4）
   都在同一事务的同一把按 key 锁内，过期 promote 的恢复在构造上不可能插进
   新代次 promote 的 copy 与登记之间（#759 复审 P1-C）。copy 仍不持
   `job-mutation` 锁（大字节量可中断；mutation 侧不取 artifact 锁，不被阻
   塞）——锁序 artifact-authority:* → job-mutation:*；
3. **锁内单事务权威复查**（`register_rows_guarded`）：取 `job-mutation` 锁 →
   复查 lease 代次（`lease_artifact_write_current`：lease 行存在、仍 active、
   落戳代次 == jobs 现值——判活谓词与 `finish_lease`/broker 清扫完全同源，
   **不按 `expires_at` 单独判死**：心跳饥饿但控制面新鲜的 Worker 由
   HeartbeatDeferral 刻意保留 lease，闸若按时间戳关闸会把仍被承认的结果
   字节面判死、成功节点被 finish 永久翻失败，codex #774 P1；ownership 的
   唯一撤销通道是 sweeper/expiry/finish 对 lease 行的删除或状态翻转，同持
   `job-mutation` 锁与本复查互斥）→（远端臂）staged 文件落盘 → upsert 清单行。
   与突变侧只有两种序：登记先提交（随后被突变当作重置面删除），或突变先提交
   （闸拒绝登记）；
4. **失败回滚**：闸拒与 copy/登记中途失败时用回滚备份恢复已完成的
   authority-key copy（事务死亡前、仍在按 key 锁内；闸拒恢复在闸复查之后，
   `job-mutation` xact 锁随事务持到恢复完成——有界阻塞，无环），不落盘、
   不复活清单行；锁内登记抛异常时文件提升经 `FilePromotionGuard` 整体回滚、
   authority 按备份恢复后再原样上抛——旧清单行永不指向 hash/size 不符的
   字节。恢复 copy 自带与上传同策的有界重试（瞬时存储故障在原地收敛）；
   commit 时刻失败（连接死亡）是不可约例外：锁随会话释放，恢复降级
   为无串行 best-effort（§4）。

**补偿资源的删除前提**（codex #774 P1 族的结构收敛）：协议里每个暂存/备份
对象都是为防范某个中间态而存在的，**删除它的前提是那个中间态已确认解除**——
不满足前提的删除就是「清理动作抹掉最后恢复源」这族 P1 的温床。全集：

| 资源 | 防范的中间态 | 删除前提（满足其一） | 实现位置 |
| --- | --- | --- | --- |
| 回滚备份对象（`.rollback/*`；#853 起生产写入的 authority 是一次性版本 key，此前不存在即不产生备份，本行只在 primitive 被用于既有 key 时生效） | authority 已覆盖但新状态未提交 | 登记提交 ∥ 恢复 copy 成功 ∥ 该 key 的 copy **从未被尝试**（备份冗余——ack 歧义下「尝试过但失败」必须按「可能已覆盖」进恢复集，#774 对抗复审 P1） | `promote_to_authority_guarded` finally 按 `unrecoverable` 集过滤；恢复最终失败的备份保留，ERROR 日志携带 authority/backup key 作恢复指针；`s3_jobs_gc` 对 `/.rollback/` 段豁免回收（bucket lifecycle 的子串不可豁免性见 materials-storage-deployment.md） |
| 本地臂 staging 对象（per-invocation key） | 字节未 promote | promote 终局已定（提交或闸拒）——调用方私有 key，finally 清理 | `upload_via_staging_guarded` finally |
| 远端臂 staging 对象（per-lease key；legacy execution key 仅限 drain） | 字节未 promote 且并发 /result 重试仍要 verify/promote | finish 提交后由完成方删除；其余结局交 bucket lifecycle / `s3_jobs_gc`；active-lease root 只保留当前 lease staging，旧 lease 关闭后释放，legacy key 保留 request-active drain 语义 | `completion_staged.finish_staged` 尾部与 `ObjectReferenceRoots` |
| 文件提升备份目录（`.promote-rollback-*`） | 文件已移动但登记未提交 | 登记事务**提交成功**（`discard` 活到 commit 之后——commit 时刻失败时本地面随清单行/authority 同面回滚，codex #774 P1）∥ 已**完整**回滚（`rollback` 部分失败时备份目录整体保留 + ERROR 日志带路径，失败项备份是旧目标的最后本地恢复源）；**可逆性前提**：target/source 必须是文件——真实目录在任何移动之前整批拒绝，备份后立即复查收口预检↔移动间的 TOCTOU 换形（codex #774 P2 族） | `_file_promotion.py` 预检 + 备份后复查 + `FilePromotionGuard` |
| 退役 authority 对象（rerun/run-to/upgrade 提交后清理） | 旧清单行已删，但在途 promote 可能已 copy 同名新字节、登记未提交（探针必 miss） | 共享 promote 的 `artifact-authority:<key>` 锁：try-lock 不可得（在途 promote 持有）∥ 锁内复核清单行存活 → 跳过删除（保守方向：旧对象成孤儿由 lifecycle 兜底，绝不误删新代次字节，codex #776 R7 P2-A） | `job_artifact_guarded_delete.delete_objects_guarded`（经 `JobArtifactObjectStore.delete_objects_guarded` duck seam） |
| 被取代的版本对象（#853：同名重登记把清单行改指新版本 key 后的旧 key） | 无（旧 key 只承载旧字节；残留不会让任何 URL 读到新字节） | 登记事务**提交成功**后才删：登记事务内 `for update` 取旧 key，提交后同上走 `artifact-authority` try-lock + 锁内复核（仍被本 job 任一行引用 ∥ 锁被持有 → 跳过，孤儿交 GC/lifecycle）；闸拒/失败的 promote 不删 | `executors._artifact_supersede.collect_superseded_tx` + `services.job_artifact_versions.discard_superseded_objects` |

恢复 copy 的重试分级（#774 对抗复审 P2）：按 key 锁仍持有的臂（闸拒、
存储/文件/校验面失败）带界重试吸收瞬时存储故障；锁已随会话释放或正在
解栈的臂（psycopg 族异常、commit 时刻失败、非 Exception 中断）**单发**
——无串行化时的退避 sleep 只放大迟到恢复踩并发新 promote 的窗口。
补偿臂捕 BaseException：KeyboardInterrupt/SystemExit 中途也得在锁仍持有
时恢复，而不是让 finally 在中间态未解除时清掉备份。

审查任何新增清理动作时先问：它删的资源防范什么中间态、该状态此刻是否已
确认解除、删除失败/删除过早各是什么后果。

两个写口的接入点：Worker 回传 `remote_artifact_promote.promote_all` 在任何字节
copy 前先做无锁预检再走共享序列；本地上传由 `JobArtifactObjectStore.upload` 的
lease 臂把字节写到 per-invocation staging key 后走同一 primitive，循环中途落地的
reset 既登记不进去也污染不了 authority 对象。

Worker 持有的结果 spool（#1695 Build B/C）不增加字节回传写面：产物仍在原 execution_dir，
heartbeat 只重建同一 lease staging key 的内存态 presigned 规格，补传仍经
`remote_artifact_promote` 与上述 lease/generation CAS。滚动 refresh 只允许精确
legacy execution key→当前 lease key：先复制 upload spec 与 spool record 两张 map，
全部名称/spec/ref 校验后统一应用；pending spec/record 迁移，已上传 ref/spec 保留
legacy key，其他 drift 拒绝。升 Host 前唯一受支持路径是在旧 Host/Worker 上暂停新
claim 并 drain pre-v10 pending spool；逐台取得空 `upload_pending.json` marker
扫描及同一观测点 `upload_queued_count=0`、`upload_active_count=0`，任一台无法
drain 或有残留即 NO-GO。清零后按握手 Host-first 升级，新 Worker 不得再接收遗留
pending。停 Worker 冷备份或仅安置 v10 文件不保全原 lease：Host 启动会清扫过期
claimed/reporting，Workspace 暂停/claim-off 不关闭清扫，因此这些组合不是 pending
迁移路径。pre-v10 Worker 在 v10 Host 上不能执行 pending legacy spool 恢复，未升级
Worker 不承诺 memo hit 或 v10 上传 refresh。在线服务禁止回滚到 pre-v10；确需 legacy-only
灾难恢复时，先暂停全部 workspace 调度并禁用所有 Worker claims，完成受影响
lease-key 执行后仍不开放新 claim，先前滚到 v10+ Host 与 Worker 再恢复 claims/
调度——drain alone 不能让旧协议安全地重新签发共享 execution key。legacy 与迁移后的混合结果均可回传：legacy
强制 digest + ETag 条件 copy，copy-only 412 走 503/重试，lease 保持 active。
marker v2 的 generation 仅作恢复账目，绝不替代 Host 闸内判定；authority finish 前
节点不完成，finish 后迟到 409 才清理本地 spool。

Build C 的身份与交错矩阵如下。Host 的 ownership 真相是 active reporting request + 精确 lease；
Worker 的持久身份是 marker v2 的 execution/lease/generation，二者缺一不可。Worker 长期离线时
Host 没有其本地字节，不能代传，也不能把“对象存储里或许已有副本”当成完成依据。

| 交错 | 必须收敛的结局 |
| --- | --- |
| rerun × 刷新 / PUT | rerun 在 `job-mutation` 内撤销精确 reporting owner；刷新另核 request/lease/job 三代次，旧代次不能再取得规格。已在途 PUT 只能残留旧 lease 或其 legacy staging 对象，不能污染新 lease namespace；登记仍过共享 promote 的 lease/generation 闸，不能注册到新代次；Worker 在 PUT 返回后、写 uploaded ref 前再查 ownership lost |
| rerun × report / finish | finish 先取锁则旧结果完整提交，rerun 随后退役旧清单并重置；rerun 先取锁则 lease 已释放、request 已取消，旧 finish/mark_done 失败，不能翻转或关闭新代次。两种顺序最终都只有新代次 pending 现场 |
| request cancel / lease lost × 退避 | batch heartbeat 仅把 `done` 归为 settled；`cancelled` 与 queued/未知/错 lease 一样是 lost，触发 `ownership_lost` 并立即唤醒 CombinedStop。网络错误与离线不产生 lost，唯一字节继续留在 Worker |
| 崩溃重启 × 新 attempt | 恢复任务先经 heartbeat 重新判活。新 claim 接管同目录前同时复核 lease+generation、v2 的 job/workspace/node/execution 与 artifact key；不明、漂移或更新代次的 marker fail-closed 保留。旧任务的延迟清理遇到新 lease marker/owner 时不得删除 |
| pause / run-batch cancel × reporting | 只停止新 dispatch / feeder，不进入 reporting 撤销集合；有效 lease 继续补传。claimed code 仍走既有 cancelled_execution_ids，不把该集合扩成 Job cancel |
| 过期 reporting × 重派 | 过期时间不是 ownership 证明。显式 rerun 仍按精确身份撤销 active reporting 并释放唯一请求槽；新 attempt 只能在新代次 enqueue/claim CAS 通过后开始，不重复旧业务计算 |

正常 S3 恢复不改变上述语义：没有显式 rerun 或既有 execution 所有权撤销时，原 execution 持续
补传，绝不重算 Agent/code。quality replay 的隔离副本与精确 pin 不经过这条 rerun 撤销路径。

**Worker 结果归档的本地文件平面**：`AgentCompletionHandler.finish` 把归档只解包
到 job_dir 内的 staging 目录（校验/分片读/镜像都读该视图，镜像同样携带
lease_id）；expected 输出、events.jsonl 与 node.log 的提升经
`ExecutionResult.staged_file_moves` 挤进 `finish_lease` 的代次 CAS——代次不匹配
时文件永不落盘，旧代次归档覆盖不了新现场的本地输入。

**同一 lease 的结果提交按 lease 串行**（`agent_control/_lease_completion_locks.py`，
codex #774 P1）：镜像登记走 finish 之前的 lease 写闸、文件落盘走 finish 之内
的代次闸——两道闸的胜者可以不同（A 镜像、B 镜像、A finish 获胜 → 本地面=A、
权威面=B 永久分叉）。`completion.finish` 在 `finish_staged` 临界区（remote
promote + 镜像 + finish 闸）上按 lease 加互斥：串行后到者的镜像写闸看到已释放
的 lease 直接拒写，所有平面只剩获胜者。锁表按 waiters 计数自清。

**落点形态的三层纪律**（#759 对抗复审 P2 族，codex #774 P2）：归档与 remote
ref 两个通道各自宣称的路径形状若单文件系统不可能同时成立（`reports` 是文件、
`reports/out.json` 也是文件），任何中途发现都会在其他面已提交之后炸穿结果提交。
因此：

1. **预检**（`agent_control/completion_preflight.py`）：任何字节移动之前核算全部
   计划落点——跨通道前缀互斥、祖先畅通（现场非目录挡位）、保留源保护
   （node.log 的 staging source 不落 job_dir 落点集，remote 落点与之同位或位于其
   下会抹掉它）——纯路径数学零写入；冲突即整个结果干净 failed（零字节应用、
   Worker staging key 保留）。预检**收集全部冲突**（不短路）：`LandingConflict.names`
   是全集，失败 finish 只挂闸安全且未参与冲突的归档 moves（node.log 等观测
   parity）——冲突 move 不挂，其 staging source 不再被抢先消耗，同名观测 move
   随之能真正落盘而不是被误当事务重放跳过（codex #774 P2；只带第一对会让兄弟
   落点/第二对冲突漏摘，#774 对抗复审 P2）；
2. **全域读视图**（`agent_control/completion_view.py`）：staging 视图是私有
   scratch，链接一律覆盖并对归档垃圾形状（同名目录、文件祖先、symlink）与
   源消失 TOCTOU 全域——清挡位垃圾（预检保证删不到暂存源），永不炸异常。
   视图成员只有本次 ref 校验提升的产物名（#779 终审 P1：job_dir 残留永不
   进视图补齐 produced）；节点声明 inputs 不进 staging 视图——Host 校验的
   跨文件对账数据面由声明校验视图族（`workflows/validation_view.py` +
   `_validation_view_files.py`，#757 骨架）在 result-validate 池任务里单独
   构造：名归一化（折叠 `./`/`//`）后与本次产物同名即取产物字节（#833
   codex P2，#779 终审 P1 残留排除在视图语义下的重述），其余 input 字节
   优先 dispatch 冻结的 CAS 副本（`stage_agent_inputs` 按 (job,node) 持
   ref，Worker 实际消费的字节；无 ref/blob 缺失回落 job_dir），且一律以
   reflink/拷贝私有 inode 落视图——CAS 解决读对字节、私有副本解决写隔离，
   两个威胁模型叠加（#828/#830/#833）；
3. **闸内兜底**（`executors/_lease_finish_promotion.py`）：预检无锁，盖不住跨
   节点 finish 之间现场变坏的残余竞态——`staged_file_moves` 提升失败经 guard
   整体回滚后 completed 转 failed 照常提交，lease 不再被异常回滚毒化成重试循环。

### 2.9 升级侧的发布锁域与 RMW 保护

workflow upgrade 的单次应用尝试（`apply_upgrade_once`，
`server/app/services/job_workflow_upgrade_apply.py`）按「先全部校验备妥、再统一
应用」组织：inherit 继承集在事务外规划（纯函数），guard 事务内的首步**无条件**
取 `implementation-publication:<ws>` advisory 锁，然后锁下重读 active revision
（`assert_context_revision_current`）——与 plan 之间已完成的发布即 TOCTOU，
抛 `ActiveRevisionChangedError`，整个尝试作废并由 service 层整体重试一次（重解
context + 重 plan + 重进事务，禁止半应用状态）。锁下还会重读 **job 行本身**的
revision 钉 + 快照（`assert_context_job_current`，codex #776 复审 P1）：并发升级
在 job-mutation 锁上等待期间，双生请求提交的是**同一** revision——active 复查
不变、只有 job 的钉变了；不复查就会用过期计划二次重置（删掉对端刚产出的产物、
重复 bump generation）。不符同样抛信号作废重试，重解 context 后即见
already_current。有继承候选时再取全局
`skill-lock` 域做实现身份重验（漂移节点放弃继承、降级重跑，传播面由收敛层
接管）。

两个发布锁域的成员：

- `implementation-publication:<ws>`：`versioned_entities` 的 Agent / node_code
  发布、回滚、归档（`server/app/jobs/queries/upgrade_impl_identity.py`）、
  active workflow revision 发布
  （`server/app/jobs/queries/workflow_revision_projection.py`）、runtime-only
  原地编辑与 runtime 通道的配置版本追加
  （`server/app/services/runtime_config.py`，M47——runtime 通道端点与
  草稿发布的原地臂共用同一写函数；该写面不动执行态五表，故不在
  EXEC-GENERATION-002 注册表域内）。
- `skill-lock`（全局）：`SkillLockStore.put_lock` 的全部写（dispatch 首次 pin、
  `make skills-lock` 重锁）与 upgrade plan 阶段的锁内读
  （`server/app/services/skill_lock_store.py`）。dispatch 热路径的解析读不进
  本域。

skill 内容身份判定（`server/app/services/job_workflow_upgrade_skill.py`）是安全
敏感读，纪律为：直读 DB 锁文档（`read_skill_lock` 经 `SkillLockStore` 绕开 5s
doc cache）；`latest` 绑定与 plan 阶段传入的 HEAD 常量**精确比对**（#1148：
plan 在 guard 事务外经 `job_workflow_upgrade_skill_heads` 做一次有界
`rev-parse HEAD`——超时/仓库缺失 → None → 保守排除；执行记录 commit 等于
HEAD 才可继承，判定后 HEAD 前进不触发已继承节点重跑，残余窗口与 pinned ref
的 relock 窗口同构）；pinned ref 与锁文档 `refs[ref]` 比较才可继承；锁内无 ref /
无锁文档 = 不可证明 → 排除；upgrade **永不触发首次 pin**，判定模块零 git
子进程（HEAD 由 plan 层解析为数据传入），guard 事务内重验沿用 plan 的同一常量，
事务回滚不留 skill 面副作用。

### 2.10 升级输入保护计划（#759 复审 P1-A）

升级决定「哪些输入名的旧字节必须随升级作废、哪些必须保留」时，两个方向都
没有保守可选：删多（外部输入/RMW 启动输入丢失）是永久等待，留多（旧
revision 字节复活被新 revision 消费）是静默错误。因此保护计划
（`server/app/services/job_workflow_upgrade_protection.py` 的
`input_protection_plan`，纯函数）必须同时证明两个方向，任一不可证明即
fail closed：

- **liveness**：删除后名字在新一轮执行中会变得可用——未被作废的名字
  （外部输入、保留节点产物、纯 RMW 链）为种子做最小不动点，重置节点的
  全部输入可用 ⇒ 其输出可用；循环互依赖的生产者证不出可运行。
- **freshness**：没有 consumer 读到旧字节。非 RMW 名三面删除后「缺席即
  闸」（ready gate 只探本地文件，名字缺席 ⇒ consumer 必然等到重置生产者
  重写）；RMW 附着名先要求每个重置 consumer 有排序证据（显式边 ∪ 经由
  「唯一生产者且本次缺席」名字的隐式边，多生产者名字的隐式边不作证据）：
  全部被覆盖 ⇒ clean 且**强制进删除面**（`rmw_retire` 集并入事务内暂存
  名——判定与删除面不得脱节，否则暂存面的 #114 RMW 排除会让旧文件与
  清单行存活、`_check_outputs` 把旧字节当新输出，codex #776 R8 P1-A）；
  有未覆盖的 RMW consumer ⇒ 其启动输入保留（#114）；有未覆盖的纯
  consumer ⇒ fail closed。
- **keep 侧也要证**：名字被重置纯生产者作废后，保留旧字节给无排序证据的
  纯 consumer 吃同样是静默错误——只有「未被作废」或「纯 consumer 全部被
  覆盖、仅未覆盖的 RMW consumer 需要启动输入」才可保留。

计划的输入是收敛后的实际保留/重置面与本次删除面（暂存名集合），在升级事务
内、任何文件暂存之前计算；`unprovable` 非空 ⇒ 抛
`UpgradeProtectionUnprovableError`，升级以 `skipped/protection_unprovable`
返回且零副作用（事务整体回滚，不猜保留也不猜删除）。计划的 keep 集同时喂
给 removed 面（`removed_artifact_face` 的 `protected_names`）与 clean/全退化
分支的全量清单清理（`keep_input_names`）；`sweep` 集（= clean 全集：非
RMW 名加 rmw_retire 强制删除面覆盖的 RMW 名）在提交后再扫一次本地文件复活（见 §4 残余面）——删除前在
job-mutation 锁内复核（`sweep_delete_guard`：清单行已重登记或生产者
running/completed 的名跳过），不误删新代次写回的新字节（codex #776
复审 P2-A）。

### 2.11 输入身份唯一解析点（EXEC-INPUT-IDENTITY-001）

> 状态空间全景（生命周期六阶段 × 八变异轴 × 八不变量 × 逐格证据/论证）
> 见 [artifact-identity-state-space.md](artifact-identity-state-space.md)；
> 本节是协议正文，网格是覆盖面账簿。

一个节点执行的**输入身份**（哪个 digest 的字节）有且只有一个解析点：
**dispatch**。`stage_agent_inputs`（`agent_broker/agent_artifacts.py`，
agent 与 code 两条 dispatch 都调）把 Worker 将消费的 input 字节 put 进
CAS、按 (job,node) 持 ref 防执行期 GC（完成后仅 #1695 全条件冗余 ref
release 可释放，物理回收仍走零引用 + grace），并把
`sha256:<digest>` 冻结进 DB manifest 的 `input_artifacts`。此后所有环
节只允许**等价 transport 变换**（同一 digest 换传输形态），不允许
**重解析**（按当下可变状态——`job_artifacts` 当下行、job_dir 现状字
节——重新决定身份）。生命周期上三处读到的字节 digest 同一：

```
dispatch            claim                Worker                Host 校验
解析：现状字节       transport 变换：      双 transport 按        transport 消费：
→ digest，冻结 ref   CAS ref → presigned   digest 自验：           按冻结 ref 开
（DB manifest）     GET（digest 不变）    presigned 失配          CAS blob（私有副本）
                                          回落 CAS
```

不变量在三点闭环：**签发点**（claim 升级前行 `content_hash` 与冻结
digest 比对，不一致保留 CAS 形态）、**下发点**（presigned ref 的
`sha256` 字段 == 冻结 digest）、**消费点**（Worker 端 `sha256_file`
对下载字节自验）。前两点只是快路径过滤——presigned URL 仍指向可变
authority key，签发后、Worker GET 前对象可被并行生产者覆盖；结构性
保证在消费点：dict ref 的 `sha256` 本身就是冻结身份，下载字节失配
时按它回落 CAS 通道（blob 内容寻址不可变），任何 transport 满足同一
digest 即同一输入，两段皆败才报错（报错携带两段信息）。

transport 变换与重解析的区别即**机检判定准则**：transport 变换必须携
带原 digest 可机验（presigned ref 的 `sha256` 字段 == 冻结 digest，
worker 端 `sha256_file` 下载后校验；claim 升级前行 `content_hash` 与
冻结 digest 比对）；任何把可变状态当执行输入身份来源、且字节流向执
行或校验的路径即缺陷；消费点按 digest 自验后，任何 transport 可满足
同一身份。反面案例一句话：PR #876 codex P1——claim 按
当下 `job_artifacts` 行升级 presigned（行被并行生产者重写后 digest
漂移），Worker 跑新字节、Host 校冻结字节，双向判错；修复（claim 签
发比对 + Worker 消费点 digest 自验回落 CAS）即本不变量在签点与消费
点的落地。

解析点全清单（合法性判定）：

| 路径 | 性质 | 判定 | 理由 |
|---|---|---|---|
| dispatch `stage_agent_inputs` | 解析 | 合法（唯一解析点） | 身份在此冻结，(job,node) ref 防 GC |
| claim presigned 升级（`remote_artifact_support.upgrade_input_artifacts`） | transport 变换 | 合法（带 digest 比对守卫） | 行 hash == 冻结 digest 才升级；不一致/无行保留 CAS 形态；守卫覆盖 str 与 dict 两 ref 形态（dict 的 sha256 即冻结身份，失配降级拼回 `sha256:<digest>` 串）；签发比对只是快路径过滤，结构性保证在消费点 |
| Worker 下载（`worker/artifact/inputs`，presigned/CAS 双 transport） | transport 消费 | 合法（digest 自验闭环） | 两形态下载后按冻结 digest 自验；presigned 任何失败（digest 失配/HTTP 重试耗尽/解码失败）都回落 CAS，两段式报错归因；重复规范化名在冻结点已去重（单一归一化键），legacy manifest 按排序后键序物化、排序最后者 wins（legacy 消耗规则） |
| completion 产物 ref 登记（`completion_staged` 的 `add_ref` 循环） | 写槽位 | 合法（校验前登记 + 撞名守卫） | 校验前登记是 legacy 通道 blob 的 GC 防护（零引用窗口跨过 grace + GC tick 即 500 不可恢复）；归一化后「不在声明 outputs 且与声明 inputs 撞名」的上报条目跳过 add_ref——共享槽位撞名时冻结 input 优先，RMW 名（同名 input+output）照常登记 |
| Host 校验 CAS-first（`_validation_view_inputs.resolve_input_source`） | transport 消费 | 合法 | 按冻结 ref 开 blob，ref 来自 DB manifest（claim 注入 memory-only 不落库） |
| 校验 job_dir 回落（无 ref） | 重解析 | 仅 legacy 豁免：服务 #833 前无冻结 ref 的 manifest，随旧 job 耗尽归零 | 新 manifest 必有冻结 ref；暴露面与 #833 前校验直读 job_dir 一致 |
| 校验 job_dir 回落（有 ref 但 blob 缺失） | 重解析 | 合法（fail-open 降级） | GC 竞态/陈旧 ref 的残余面，与 legacy 同一暴露面，validator 自判缺失 |
| hydration（job_dir 缓存回填） | 重解析 | 合法（不决定执行身份） | 只服务可淘汰的 job_dir 本地缓存（EXEC-ARTIFACT-STORE-001），执行身份仍由 manifest ref 决定；safe nested raw/gzip 回源不改变 digest，quality replay 直接向隔离 target 回源冻结输入（源 job_dir 不写）再由副本 dispatch 重新冻结 |
| 产物读端点 / UI 读 | 当下行读 | 合法（#508 文档化语义） | 读最新是展示语义，不参与执行与校验 |

新增任何读 input 字节的路径先过判定准则：digest 来自 dispatch 冻结
ref ⇒ transport，来自当下可变状态且流向执行/校验 ⇒ 缺陷。重复规范
化名（`a.json` 与 `./a.json`）在冻结点去重（`stage_agent_inputs` 按
归一化名单读单 put 单键，#876 P2-a）——序语义不进 dict（INV-9：
dict 键序在任何序列化边界后视为未定义）；冻结点去重前的存量
manifest 按 legacy 消耗规则兜底：Worker 按排序后键序物化、同路径后
者覆盖前者，校验视图取「排序后原始拼写最后者」。digest 比
对口径：行 `content_hash` 恒为未压缩内容 sha256（gzip 行同，#338），
与 dispatch CAS digest 同基准，直接可比。

### 2.12 节点 memo 持久化与 P1a 成功 store（#1697，schema v126）

`node_memo_entries` 以 `(workspace_id, node_key, fingerprint_version, fingerprint_hash)` 检索，但不对
fingerprint 设唯一约束：同一 fingerprint 可以保留多个来源，刷新写入新 entry，旧 entry 独立失效或淘汰。
代码、输入和有效配置只保存 SHA-256 身份；secret 由 vault 的 `secret_ref + revision UUID` 表示，revision
每次 set 都随机更换，delete/recreate 不会复活旧身份。数据库不保存携带 secret 的 fingerprint payload。

P1a 只接显式 `memoize: true` 的非分片 code 节点。指纹 v2 固定包含 workspace、node、capability、不可变
代码的精确 `code_hash`、**保序的** input/output 声明、不可变输入的 normalized refs 与解压后 SHA-256、
有效配置和公开连接身份；声明名称、顺序或 capability 变化都会 miss。canonical JSON 对对象键排序、保留
数组顺序、拒绝 NaN/Infinity，并区分 null/bool/int/float；仅剔除 `timeout_seconds`，其他 runtime_mutable
业务值与 `sandbox_network` 都入键。

审计 v2 显式携带 `identity_provenance=versioned_resolver_v2`。v1 frozen supported audit 一律
`audit_unsupported_version`，即使携带 canonical UUID 也不能续写；v2 config/connection 顶层 secret marker
必须是精确双键且 revision 为 canonical lowercase UUID。per-pass 缓存键绑定完整冻结 WorkflowNode、canonical
config_schema 与 effective_config，避免 public→secret 或跨 revision 污染。执行可见的 unknown config 与无可信
versioned connection 的 caller `connection_config` 统一 `unscoped_config`，真实节点继续执行但不写 memo；
builder 后内部 connection 注入永不进入公开身份，混入 fingerprint 即拒绝。

配置由一次版本化解析同时产出执行明文、workspace/instance revision 与公开 connection identity，三者不可
拆分。`get_versioned` 让旧 per-pass secret memo 也缓存同一份明文+revision；memo dispatch 再按有效配置缓存
完整执行配置+审计。远端 single/batch claim 在事务内备妥同一个 `VersionedNodeConfig`，仅以 memory-only
`_memo_execution_resolution` 交给 response，response 复用该 prepared 值获取短效 token，不再读取最新
secret/public config；prepared token 直接由 prepared adapter 隔离取得，绝不读取或回写 key-only 共享
`connection_tokens` cache，普通 `get_token` 的 single-flight/cache 语义保持不变。状态分为三条通道：
递归规范化的认证前 public identity（键排序、数组与标量类型保留，audit/fingerprint/runtime 共用同一值语义）、
stored versioned secret references、独立 acquired in-memory token。adapter 只消费独立深拷贝，不能改写审计或
公开执行值；token/expires 不进入公共身份文档。该字段不会写入
`manifest_json`、审计或日志。per-pass 缓存只保存物化执行值和 memo audit，每次调用重新附加当次
`snapshot_json`，首次 timeout value/source 不得泄漏给后续 run。只有安全的 `_node_memo` 审计落
`node_runs.config_snapshot_json`：secret 只带 `secret_ref + revision UUID`，公开 connection config 与
instance secret revision 同样入键，短效 token、明文和 ciphertext 均不进入审计。

本地输入以一次性 copy+hash 写入每次执行的私有不可变目录，沙箱和本地产物上传实际读取该目录；成功输出
再经既有 `staged_file_moves` 在 finish generation gate 回写原 job_dir。producer 在 copy 后改写原路径不会
改变执行字节或指纹，finish 只携带这批 refs。远端继续消费 DB manifest 的 dispatch-frozen refs。finish 不重读
原输入或最新 secret revision。quality replay 完全绕过。

支持判定按模块与函数词法作用域顺序扫描，采用保守 construction allowlist，而非只挡若干名字：仅允许列出的
纯计算、声明 input 读取、声明 output 写入和已入键 config/inputs/expected_outputs/capability；未列出的
import、调用、属性、表达式、OS/文件/Path 构造一律 unsupported。赋值只接受单名 Assign/AnnAssign 的一次
绑定，参数同样不可重绑定；NamedExpr、tuple/unpack、多目标、AugAssign、循环/with 绑定、条件绑定和嵌套
作用域均拒绝。endpoint、payload、HTTP response 与别名证明属于当前函数，任何重绑定或跨函数同名/引用都
不能继承旧证明。普通别名与绑定方法只有解析到上述已证明构造时才可放行。

`timeout_seconds` 虽只用于 executor 自身决策并剔出指纹，`ctx.config`、`runtime['node_config']` 及其 `.get`
形态仍不得暴露它。配置容器不能作为整体值返回、序列化或再绑定，只允许字面量且非 `timeout_seconds` 的键
下标/`.get` 投影；动态键、整个 config 与所有 timeout 路径均 fail-closed。`ctx.service_config` 只有在完整
connection identity 已入键时，接受恰好一个与该 connection key 相等的字面量 section（位置或 keyword 均可）；
other/dynamic/无参、动态关键字及额外参数均拒绝，其合并结果同样只允许上述非 timeout 键投影。
所有配置派生值统一解析为 ROOT + 完整字面量 KEY PATH：root 只能是 `ctx.config`、runtime 的两种
`node_config` 入口或 `ctx.service_config`，每次字面量下标/`.get` 都追加一项，任意混合链与 `.get` 字面量默认值
均不得重置 root 或已有路径；动态键/参数及后续投影 fail-closed。普通业务配置只接受单层非 timeout 投影。
`node_config` 下的 `connection_config` 只允许精确两项路径上的实际字符串端点/应用标识（`base_url/app_id/login_url/auth_url/token_url`）；
dict/list/null/bool/number 等复合标识在 prepared audit 与最终 store 统一以 `non_scalar_public_config`
拒绝且不零 entry/ref。动态签发的 token、secret/session/credential、client_params/nonce 与其他复合或未知键、
整个 mapping、嵌套别名、动态下标、展开与迭代均 fail-closed。公开值的 origin 会随下标/.get/别名传播，再次
嵌套、dict/items/json、getattr 与排序/迭代同样拒绝。token 明文和不稳定 token 值不进入 fingerprint、DB、
audit 或日志。canonical public identity 同时递归规范运行时映射，插入顺序差异不得产生不同结果；直接 map
序列化/迭代仍不支持。公开标量字段和已证明 ASR helper 正例保留。

JSON 序列化按调用签名证明：`dumps`/`loads` 与 `JSONEncoder` 不允许 `default=str`、自定义 `cls`、object_hook、
parse_* 或其他无法确定 callback/hook；只有无 callback 的 dumps/loads 及受跟踪的无 hook Encoder encode/
iterencode 可放行，iterator/match 等对象不能借 `default=str` 重新引入进程地址。其他 callback 参数同样按
签名证明：`sorted`/`min`/`max` 的 `key=` 仅接受缺省、None 或经词法作用域证明未被赋值、别名、参数、
循环、函数定义或 import 遮蔽的内建 `len`；后置绑定也计入遮蔽。`str` 与所有无法对可构造值保证确定的
回调均拒绝；`re.sub`/`re.subn` 的 repl 仅接受字面量文本，filter/map/reduce/lambda 等无法证明的回调一律
fail-closed。heap 空闲槽变化导致的地址排序差异也必须零 entry/ref，无 key 与 `key=len` 正例正常入库。
该词法身份证明同时覆盖每一个普通 pure-builtin 调用：只要 `len`/`sorted`/`min`/`max` 或其他内建名在
当前作用域被重绑定，就不得以源码拼写放行；其他函数的局部遮蔽与已解析的 import alias 不误伤。
目标外部计算节点还须另行
声明 `memoize_external_compute: true`，此时也仅静态证明 endpoint（字面量或已入键配置）、payload（声明输入/
配置/良性静态数据）与幂等效果的 GET/POST 可支持；动态 URL、未知 payload/effect、urlopen、PUT/PATCH/DELETE
和其他无法证明的构造仍 unsupported。缺陷族闭合矩阵如下：

| 族 | 执行身份协议 | 对抗证据 |
| --- | --- | --- |
| 配置 | 单次版本化结果同时给执行值与审计；per-pass 整体缓存；remote prepared response；prepared token 隔离获取、不读写共享 cache | 审计后/解密前轮换、stale memo、single/batch 新 token 先刷新、旧 response 后使用且不回写 |
| 输入 | 一次性不可变 copy+hash 视图就是沙箱实际输入 | 信号同步 writer-between-copy/read，原路径 second、执行 first |
| 声明 | 名称、顺序、capability 全入键 | input 重命名/换序、output 重命名、capability 改变均 miss |
| 支持构造 | 函数作用域 + 单次赋值流 + 默认拒绝 allowlist + 显式外部幂等声明 | AnnAssign 别名绕过、NamedExpr/unpack、未列出 OS/Path 调用、service_config 动态/keyword/无参、重绑定与跨函数同名全拒；完整身份的声明输入 JSON POST 可支持 |
| 完成 | 同一 finish/direct/batch/roots 协议 | pending-spool 恢复前零 entry、validator 失败、finish_many 混合矩阵 |

store 位于 `finish_lease` 既有 job-mutation 事务内，直连与 finish batch 共用同一臂，不另开连接或事务。
只有 `completed`、输出校验完成、声明输出集合被 `produced_artifacts` 精确证明、全部一次性 `.v` authority
rows/size/hash 就绪且 `uploaded_at` 不早于本次 node run 启动时才调用 `create_node_memo_entry_tx`。失败、取消、超时、stale generation、输出校验失败、
authority 不完整及 pending spool 均不写。`create_node_memo_entry_tx` 再依次锁定并复核 source job 的当前
execution generation、completed source node run 和当前 `job_artifacts` 行；source job/run id 仅作审计来源，
不让 memo 随 source job 删除而级联消失。整个 preparation + entry/refs 写入由 `SAVEPOINT node_memo_store`
隔离，任何 store 异常回滚该 savepoint，不留下半条 entry/ref，也不翻转已经成功的节点。

active 且未释放的 `node_memo_object_refs` 注册进共享 `OBJECT_REFERENCE_ROOTS`。来源删除先提交则创建
复核失败；创建先提交则来源 owner cleanup 和 S3 GC 的 fresh revalidate 看到 memo root。失效/淘汰在
一个事务内关闭 entry 并释放 refs，不直接删除源字节；后续既有有界 GC 处理失去全部根的对象。

P1a 另提供供后续 hit 复用的确定 miss/defer 判定与 `memo_cache_miss`、`memo_cache_defer`、
`memo_cache_unsupported`、`memo_cache_store`、`memo_cache_store_failed` 事件元数据。它不查询后恢复产物，
不跳过 Worker/沙箱，不实现 force、缓存管理 API/UI 或历史 backfill。后续命中才从不可变源复制到目标 job
的新一次性 `.v` key 并流式验 hash，只允许实例 S3 HEAD/GET/CopyObject，不派 Worker、不启动沙箱、不发起
业务外部 HTTP；自动保留期 sweeper 同样留给后续切片。

Quality Impact：迁移/facade/roots 继续覆盖 fresh、升级、多来源、跨 workspace、约束、source delete/supersede、
1000-key EXPLAIN 与 GC 删除面；纯测试覆盖 canonical 稳定矩阵、声明名称/顺序/capability 和全部支持构造。
真实 PostgreSQL 覆盖成功 store、authority 门槛、失败/取消/spool、输出证明不足、quality replay、stale
generation、重复 finish、finish/rerun 锁序、savepoint 回滚、finish_many 成功/失败混合和 GC root 释放。
本地/远端一致性用例证明 secret/connection revision 与执行值不可拆分，per-pass 内旧值自洽、reset 后新值
自洽，single/batch prepared 在轮换后仍与审计一致且不读 latest，明文/ciphertext 不落库。真实
ExecutionRuntime 以信号同步 producer 改写证明沙箱读取不可变副本；真实 Worker `/result` 覆盖 pending-spool
恢复前零 entry、恢复后单 entry、重复 409 不增，以及 validator 失败零 entry。有效 mutation 去掉 secret
revision、authority 门槛或 `.get` 的符号路径/origin 分类必须让对应测试失败；最后者在 local、remote single/batch
实际产生 entry/ref，恢复后重新归零。finish 复用 EXEC-GENERATION-002 已登记的 `finish_lease` 写面，
注册表备注标明同事务 `create_node_memo_entry_tx`，没有第二套执行写面。

### 2.13 精确 memo hit、复制与完成（#1697 P1b）

P1b 仍只接 P1a 静态支持矩阵中的显式 opt-in 非分片 code 节点；Agent、分片、quality replay 不查询也不写 memo。
local 与 Worker-eligible 候选在 Worker enqueue、lease/沙箱和业务 HTTP 之前共用 `memo_dispatch`：一次版本化配置解析只准备公开身份与
secret revision，不物化连接 token；输入先复制到临时私有视图并计算 frozen refs。空 active-entry 集才是确定 miss，随后走原有执行路径。
DB 读取失败、active entry/ref 不完整、存储未配置、HEAD/GET/CopyObject 失败、源或目标 size/SHA-256 不匹配、复制结果不完整以及完成结果未知，
在 publication 前全部产生 `memo_cache_defer`，不执行 miss fallback、不改旧 entry/ref；publication 后仅在完整 committed manifest+provenance 匹配时记 hit，明确 complete_memo_hit=False 才允许 superseded 补偿，其余 generic 结果统一 publication_unknown、cleanup_allowed=False。临时输入视图无论结果如何均清理。

lookup 按 `(workspace_id, node_key, fingerprint_version, fingerprint_hash)` 读取 active entries 及同一快照中的 refs，并复核 entry 的
code/input/effective-config hash、来源 Job/node_run/generation、输出全集、不可变 `.v` key、size 和 content hash。entry+unreleased refs 是来源
authority：来源 Job 删除后仍可复用，active refs 继续经 `ObjectReferenceRoots` 阻止物理删除；失效或淘汰的 ref 不可复用。多个来源可按新到旧
尝试；仅明确的 source 404/412 可继续下一候选，timeout、5xx、目标端错误、hash/size 异常和其他未知立即停止并 defer。只有完整复制并验证的一个候选才能成为 hit；所有候选都不可证明时 defer，而不是把损坏缓存当成空集。

raw 来源以 entry 的 content hash 作为存储字节 SHA-256。gzip 来源先用条件 GET 流式计算存储字节 hash，同时解压验证 entry 的
uncompressed content hash 和 stored size；随后统一调用 `copy_objects_verified`，以源 ETag 条件 CopyObject 到目标 Job 每次 attempt 全新的
`.v/{uuid}/{name}[.gz]` key，再做目标 HEAD、条件 GET、stored size 与 stored SHA-256 复核。目标 row 保留来源 stored size 与 uncompressed
content hash，不跨 Job 复用可变 row 或固定 key。复制失败由现有 helper 补偿本次 attempted targets；目标完成被拒绝时也只补偿本次新 key，
不运行生产 GC/vacuum。

全部来源验证与目标复制都在目标 lease 之前完成。dispatch 以来源校验使用的同一 `declared_names_in_order` 归一化 expected outputs，保留声明顺序与重复项；`out.json` 与 `./out.json` 因此共享 fingerprint 和来源全集判定，不会反复 defer，重复归一化名与逃逸路径 fail closed。复制结果保留每个目标 HEAD ETag；发布事务按 `code-pool → artifact-authority(target keys 升序) → job-mutation` 锁序，在 artifact-authority 锁内重新 HEAD 复核 stored size 与该 ETag。GC 先删则零行发布，writer 先持锁则 guarded delete deferred，提交后的 manifest root 接管保护。

`_lease_memo_hit.complete_memo_hit` 在取得任何发布锁之前，把全部目标对象经既有 raw/gzip restore helper 下载到目标 job_dir 内每次 attempt 私有的 `.memo-hit-*` 目录，并逐项验证 uncompressed SHA-256；重复规范名、声明前缀冲突、现存非目录祖先或目录落点在 claim 前整批拒绝。随后它在同一个 `write_transaction` 内依次调用既有 `claim_lease`、`register_rows_guarded`、`finish_lease`：memo-hit claim 保留 generation/control/node-limit 身份校验，但不占 Worker/沙箱执行容量；清单登记与 node/lease 完成同事务提交，任一 DB 错误或闸拒整体回滚。命中结果通过 `ExecutionResult.staged_file_moves` 在 finish 的 generation/lease 闸内批量换入 job_dir，复用 `FilePromotionGuard` 的旧文件备份与整批回滚。因此本地文件缺失、同 hash 或异 hash 都在 `completed` 可见前收敛到命中 authority 字节；`input_hydration` 的只补缺失语义继续服务缓存淘汰恢复，不再承担 memo hit 的同名替换。条件边与普通 input 都在生产者完成后读到同一批新字节。闸内提升失败导致 node_run 非 completed 时，整个 claim+manifest+finish 事务在提交前回滚；finish 后 DB 异常/commit 歧义的本地残余仍遵循 §4 第 3 条，pending 生产者与条件生产者屏障阻止下游把未提交字节当成命中结果。

名称协议分为三层：fingerprint/store 的 `safe_relative` 声明名、内部 verified-row 的恢复名、公开下载/serve 的 `canonical_downloadable_artifact_name`。`.out.json` 与嵌套隐藏段是合法 memo 输出，真实 `JobArtifactObjectStore.upload + finish` 可以生成 active entry，因此 staging 不得复用第三层的点前缀段禁令。`_lease_memo_hit_local.normalize_verified_restore_name` 以 `safe_relative` 归一化等价 `./`/重复分隔符，允许隐藏段，同时拒绝绝对路径、`..`、反斜杠、控制字符、`runs/` 以及 `.memo-hit-*`、`.memo-lookup-*`、`.result-staging-*`、`.promote-rollback-*`、`.trash`、`.rollback`、`.v` 内部路径。`restore_outcome_from_manifest_row(verified_name=...)` 再绑定 row 的归一化 name 与 job_id，并复用受控 root 的 `resolve_managed_path`、流式 SHA256 和原子替换；内外任一层误用公开下载白名单都会由隐藏名回归捕获。公开下载/serve 白名单保持拒绝隐藏段，未扩大。

命中 node_run 的安全 `_node_memo.reuse` 审计只记录 entry、来源 Job/node_run/generation、fingerprint 和零执行标志；finish 识别该审计后不再写一条新 memo entry。复制后 reset/cancel 导致 generation/control CAS 拒绝时 staged moves 尚未执行，旧 attempt 不能覆盖新代次或已取消调度现场，下一次重试使用另一组新 key 和另一处私有 staging。并发重复命中各自持有 staging，唯一 claim 胜者换入本地字节，败者只清理自己的临时目录。

本地缓存与发布结果的逐格判定如下；任一无法证明的存储/路径/DB 状态都停在未执行侧，绝不降级为真实执行。

| 初始本地/目标状态 | staging 与发布交错 | 必须收敛的结局 |
| --- | --- | --- |
| 输出缺失 / 同 hash / 异 hash，raw 或 gzip，单个或多个嵌套输出 | 全部 staging hash 通过，HEAD/ETag 复核通过，claim/register/finish(G) commit | 闸内批量换入；commit 后每个本地文件与 manifest 指向同一 uncompressed hash |
| 任意本地状态，复制后目标 GET 失败或同 size 异 hash | 私有 staging 在 claim 前失败 | B 保持 pending、B 零清单行、旧本地文件不动；本次 fresh target 可补偿，来源对象/entry/refs 不动 |
| 声明 `a` 与 `a/b` 前缀冲突，或现存 `a` 文件阻挡 `a/b`、落点为目录 | 全域路径预检在 claim 前拒绝 | 零 DB 写入、零最终落点改变、staging 清理；不留下半批文件 |
| 两个输出已部分换入，第二个 replace 失败 | `FilePromotionGuard` 恢复全部旧目标；node_run 非 completed 被发布方检测 | claim+manifest+finish 整体 rollback，旧文件完整恢复，后续 memo retry 而非真实执行 |
| copy/staging 后 reset(G→G+1) 或 dispatch cancel | claim 的 generation/control CAS 拒绝 | staged moves 未执行，新代次/取消现场本地字节不变；仅明确未发布的 fresh keys 可补偿 |
| 并发重复命中同一目标 | 私有 staging 隔离，code-pool/job-mutation 串行 claim | 唯一胜者换入并 completed；败者无 moves、无额外完成 run，清理自身 staging |
| finish 后 DB 异常 / commit-response unknown | commit half 本地与 DB 均为命中字节；rollback half 可残留已验证本地字节但 DB pending | 保留 fresh keys 至只读 reconciliation；pending producer/条件屏障禁止消费未提交字节，retry 重新换入；不得盲删 |

输出声明协议族矩阵：

| 声明形态 | fingerprint / expected outputs | 判定 |
| --- | --- | --- |
| `out.json` ↔ `./out.json`，或折叠重复分隔符 | 同一 `declared_names_in_order` 归一化名称 | fingerprint 相同，来源全集可命中，不反复 defer |
| `.out.json`、`./.out.json`、嵌套 `.hidden` 段 | 声明/fingerprint 与内部 verified-row 恢复均允许并归一化 | raw/gzip 均可完成，目标与条件边读取真实字节；公开 serve 仍拒绝 |
| 隐藏外观的内部暂存名，如 `.memo-hit-attempt/out.json` | 内部 verified-name 保留字，非可恢复产物 | 外层 staging 与内层 restore 均 fail closed，零落盘 |
| 仅声明顺序不同 | 归一化但保留原顺序 | fingerprint 不同，确定 miss；不得排序后误命中 |
| `out.json` 与 `./out.json` 同时声明 | 归一化后重复项仍保留 | `memo_support` 判 `duplicate_output`/unsupported，不走 memo hit；损坏或 legacy entry 直达来源校验也不是合法全集，不得 dedupe 后命中 |
| 绝对路径、`..` 逃逸、非法段 | 同一 helper 在 fingerprint/lookup 前拒绝 | `memo_support` 判 unsafe/unsupported，零 lookup/copy；既有 unsupported 真实执行路径不变，不把它伪装成存储 defer |
| 合法嵌套名与另一输出形成文件/目录前缀冲突 | 名称本身可规范化，但全域落点不可同时成立 | 本地 staging 前整批拒绝，零半应用 |

后端 `JobRerunService.rerun(..., force_recompute=True)` 与 batch 对应参数只给本次实际重置闭包的 `job_nodes.stale_reason` 加
`node_memo:force_recompute` 标记；ready candidate 仅对这些节点绕过 lookup，圈外节点不标记、不刷新。force 提前返回之前仍先读取 run 身份并执行 `quality_replay_pins`：missing run 只能 defer 且零 Worker/沙箱/token/cache mutation，valid/malformed/non-object replay 即使 force 也走 frozen-pin 真实执行且 lookup/store 全绕过。本地/远端 claim、lease loss、孤儿恢复和 pending spool 都保留该标记，真实终态 finish 或后续普通 rerun 才清除。成功重算仍经 P1a
finish/store，只新增实际 frozen fingerprint 的 entry，旧 entry 不失效；失败、取消、超时和 pending spool 不写新 entry/部分目标 authority，
旧 entry/ref 保持原状。single-node、batch 与 failure-category rerun 合同均可携带可选 `force_recompute`（omitted/null = false），同步分支直接传入服务，202 分支把它冻结进 `target_spec_json.params` 并由 feeder 以命名参数回放；旧空 body 与缺省请求保持原语义。

#### 操作事件与生产读取投影（schema v129）

`node_memo_events` 只保存操作历史，不是第三种执行或缓存状态。写面限定 `memo_cache_miss`、`memo_cache_defer`、
`memo_cache_publication_unknown`、`memo_cache_store_failed`，公开元数据列由服务白名单校验，不保存任意 audit/config。
复合外键对齐 workspace/job/node/run，插入时复核 Job 当前 execution generation；pre-dispatch defer 的 `node_run_id`
可为空。相同身份、事件、原因与指纹的重试按确定 id 聚合 `occurrence_count` 和 first/last timestamp，读取每个
当前 Job 节点至多返回当前 generation 的最新一条，避免重试放大和无界历史。Job 删除级联删除其操作事件。
最新一条为 defer 时，若同 generation 已有 `node_run.started_at >= last_seen_at`，该事件的未执行/等待语义已被当前 attempt
supersede，读取投影省略它且不回退露出更早事件；前端对当前节点 incarnation 的 run 使用同一时间 guard，回退真实
running/completed 状态。没有后续 run 的 defer 继续显示等待，publication_unknown 与同 run store-failure 不应用此 supersede 规则。

预调度事件独立 best-effort 写入，失败只保留原 logger，不授权真实执行。store-failure 在节点真实完成事务内
另用 savepoint 记录，普通事件写入错误不撤销完成，也不计为 memo cache write。rerun preview 对每个实际 planned
target 复用 `rerun_reset_closure`，只在非空时投影 `memoize_eligible_node_keys`；前端 force 可见性完全由该只读
投影决定，all-failures legacy 不请求 preview 且无 force 控件。store-failure 的 UI 归属必须满足
`event.node_run_id === run.id`，并展示 reason/age/count，禁止把历史失败附到后续成功 run。`NodeRunResponse.memo_reuse`
只从既有 `node_memo_reuse_provenance(config_snapshot_json)` 投影 entry/source Job/node_run/generation/fingerprint
和零 Worker/沙箱/业务 HTTP 字段；`JobNodeResponse.memo_event` 只投影上述受限事件列。来源 Job/node_run 在 UI
仅作纯文本追溯，跨 Job 或已删除历史不产生导航依赖。miss 不推断后续 store 成功，defer 显示发生时间和零执行，
publication_unknown 保留 commit/rollback 歧义，store-failure 与真实节点完成分开展示，均不创建持久成功/defer 状态。

#### P1b 全生命周期状态模型

以下维度独立演化，不能用一个扁平 `hit/miss` 状态代替。每个状态的 owner、迁移边界与保留条件如下。

| 维度 | Authority owner / 前置不变量 | 允许迁移与释放条件 |
| --- | --- | --- |
| fingerprint / entry | `node_memo_entries` 持有 workspace/node/version/hash、code/input/config hashes 与来源 Job/node_run/generation；secret 只有 ref+revision | `active → invalidated/evicted` 只走既有关闭 API；hit、defer、force 失败均不改 entry；force 成功只插入实际 fingerprint 的新 entry |
| source run / 当前清单 | source `node_runs` 是不可变 provenance；`job_artifacts` 只在 store 时证明当前输出 | source rerun/delete 可退役或删除当前行，不回写历史 entry；来源 Job 删除不级联删除 entry |
| source refs / roots | `node_memo_object_refs` 持有不可变 key、stored size、uncompressed hash；active+unreleased ref 注册永久 root | entry 关闭才释放 ref；released ref 永不复用；root 删除安全由每次物理删除前的 fresh revalidation 决定 |
| target copy | attempt UUID 拥有 `.v/{uuid}` 新 key；发布前没有 target manifest authority | 复制失败、明确 pre-claim 拒绝或 complete_memo_hit=False 才可补偿；generic pending/ready/stale/零行读取、commit/ack 未知、清理失败或 crash 残留保留，不猜状态 |
| target execution | `jobs.execution_generation=G`、当前 node/lease/attempt 共同拥有执行写权 | `pending(G) → claim+register+finish(G)` 在一个事务；任何 pre-commit 失败回滚；`G+1` reset/upgrade 使旧 G 永远不能登记或翻转 |
| decision / provenance | 调度进程持有临时 decision；目标 node_run 持有安全 `_node_memo.reuse` | miss 在执行前记录，pre-publication defer 在身份/存储未知时记录；publication 后经 reconciliation 记录 hit/superseded/publication_unknown，generic pending/zero-row 不授权清理；审计随目标事务提交，不含明文/ciphertext/token |

**来源状态与复用判定。** `pending spool` 在 P1a store 闸外，正常不会产生 entry；若人为造成 entry/ref 不完整则按未知 defer。
来源当前 `job_artifacts` 行退役或来源 Job 删除不等于来源字节失效：完整 active entry+unreleased refs 已接管复用 authority 和删除保护。
反之，只有当前行而没有完整 memo refs 不构成 hit 来源。

| 来源组合状态 | lookup/copy 结论 | entry/refs 与执行副作用 |
| --- | --- | --- |
| 无 active entry（历史 invalidated/evicted 不计） | 确定 miss | 正常 local/Worker 执行；成功后才走 store |
| active entry + 完整可读 refs + raw/gzip hash/size 全部匹配 | 可复制候选；全部目标验证通过才 hit | 来源只读，root 不变 |
| source 当前行退役/删除、Job 删除，但 refs 完整且对象可读 | 仍可 hit | 不因来源删除失效，不恢复当前行 |
| pending spool / entry 或输出全集不完整 | defer（正常 store 不允许产生该 entry） | 零执行、零缓存写入 |
| ref released、entry 非 active | 不作为候选；没有其他 active entry 时为确定 miss | 不读对象，不复活 root |
| 对象缺失、stored size/hash 或 uncompressed hash 不符 | defer，不判 miss、不自动 invalidate | 旧 entry/refs 原样保留，零执行 |
| DB/S3 timeout、5xx、连接/流中断、结果不完整 | defer | 旧 entry/refs 原样保留，零执行 |

**目标 copy 状态机。** `source validated` 只表示所有源 HEAD 与必要的 gzip 流验证已完成，尚无目标写。
`copying/partial` 包括 CopyObject ack 丢失；`copied_unverified` 包括已上传未登记；只有目标 HEAD+条件 GET 的 stored size/hash
和 gzip 的 uncompressed hash 全部通过才进入 `verified_unpublished`。注册与完成没有对外可见的中间状态。

| target copy 状态 | 下一允许迁移 | 故障 / 重试 / 保留语义 |
| --- | --- | --- |
| 未开始 / source validated | copying | 源失败时尚无目标 key 可清；defer |
| copying / 部分字节 / copy ack 未知 | copied_unverified 或失败补偿 | helper 把 attempted key 全纳入补偿；绝不登记部分 copy |
| copied_unverified | verified_unpublished 或失败补偿 | HEAD/GET/hash/size 任一项失败均不发布；重试用新 UUID，不复用 key |
| verified_unpublished | 单事务 claim+register+finish | crash 留下无 manifest 对象；下次新 key；不得当成 authority |
| completing（事务内） | committed(G) 或 rollback | claim、全部 rows、node_run/job_nodes/lease 同生共死；无半命中 |
| registered+completed(G) | 被后续 reset/upgrade 按现有规则退役 | 目标 manifest 与 job_dir 同事务指向命中字节；缓存淘汰后 hydration 仍可恢复；commit 后 response 失败不删 key |
| old-generation 残留 | 无状态迁移到 authority | 闸拒/回滚后只是无 manifest 对象；绝不覆盖 `G+1`，显式 False 才补偿 |
| cleanup 失败 / commit 结果未知 | 保持未登记或已完整提交两种可能之一 | 不删、不猜；运维既有 lifecycle 可 later 处理无根对象，本切片不运行 GC |

**目标执行与决策组合。** lookup/copy 期间目标保持 pending，没有本地或 Worker lease。`memo_hit=True` 的 claim 只跳过执行容量计数，
不跳过 generation、execution control、node status 或 node-limit 身份校验，并且与 finish 在同一事务，外部不会观察到 running/completing。
Worker 已有 active/in-flight request 时不再 lookup/hit；M179 的 reporting spool 仍由 reset 闭包内的既有 ownership 撤销协议处理。

| 场景 | 节点/闭包前置 | 结果与下游推进 |
| --- | --- | --- |
| unsupported / 非 opt-in / Agent / shard | 不进入 lookup | 完全走既有执行，不产生 memo 决策写 |
| normal 确定 miss | 空 active-entry 集已证实 | 正常执行；成功 store 后下游才读新 authority |
| normal hit | 完整复制+本地 staging 验证+`G` 事务提交 | 目标 completed 时同名本地文件已换为新 authority 字节；下游 input/条件边直接可读，缓存淘汰后再经 manifest hydration 恢复；Worker/沙箱/业务 HTTP 为 0 |
| pre-publication defer | 任一身份或存储未知 | 节点 pending，零 Worker/沙箱/业务 HTTP/token/缓存写入；恢复后重试 |
| publication_unknown | publication 与 reconciliation 都无法判定 | 可能是完整 commit 或完整 rollback；保留 key、停止本 attempt，不把 pending 当持久事实 |
| superseded / publication_unknown | 明确 complete_memo_hit=False，或 generic 异常后的 pending/ready/stale/零行读取 | 仅前者允许补偿本次 key 并以新 UUID 重试；后者保留 key、停止本 attempt，不把零行探针当回滚证明或冒充 storage defer |
| force rerun | 节点属于本次实际重置闭包且带 force 标记 | 只对这些节点绕过 lookup；圈外不标记、不刷新；真实终态 finish 或普通 reset 才清除标记 |
| force 失败/取消/超时/spool | 真实执行未成功完成 | 旧 entry/refs 不变，无新 entry、无部分目标 authority |
| quality replay | frozen quality pins | lookup 与 write 全部绕过，始终真实执行 |
| 普通 rerun / workflow upgrade | mutation bump 到 `G+1` | 复制后旧 G claim/register/finish 必拒；迟到回调只能按旧 lease 收尾，不能盖新状态 |
| dispatch / run-batch cancel | execution control 暂停新 dispatch，不要求 generation bump | copy/staging 后 memo claim 因 control CAS 拒绝，staged moves 不执行；既有 active execution/reporting 的生命周期规则不变 |
| reset 已提交在 hit 之后 | hit 已在 G 完整提交 | 新 G 按既有 reset 规则退役目标；旧 response 不再写，也不删除新 authority |

**crash、DB/S3 与 response 边界。** copy 前 crash 无目标对象；copy 后 commit 前 crash 只有无 manifest 新 key；DB pre-commit rollback
没有新 claim/run/manifest；generic 异常后的 pending/ready/stale 和零行读取都不能证明 rollback，统一 publication_unknown 并保留 key。只有明确 complete_memo_hit=False 才补偿本次 fresh key；延迟 original commit 落地后，其 manifest 对应字节必须仍可读取。finish 已执行本地提升而 DB 后续失败时，rollback half 可以留下本次已验证字节，但目标仍 pending，普通 input 的未终态生产者屏障与条件边的 `condition_producer_in_flight` 都阻止消费；下一次命中会重新 staging 并替换，绝不靠这份未提交缓存完成节点。commit 后 response/broadcast crash 不重放完成事务，下一调度看到 terminal 状态即停止，
事件可能缺失但 node_run provenance 已持久化。S3 确定性 4xx、5xx、timeout 在 lookup/copy/本地 staging 阶段都未进入目标事务，统一 defer；
源 HEAD/GET/CopyObject 属内部允许流量，不等于业务外部 HTTP。

**状态迁移 × 故障 × 并发测试追踪。** 测试由上述迁移导出；真实 PostgreSQL 负责 entry/refs、generation/lease 和提交边界，fake S3
负责字节、ETag、部分 copy 和流故障。不支持形态（Agent、shard、quality replay、RMW、material/shared resource）继续由 P1a 支持矩阵证明。

| 高风险迁移 / 组合 | 证据 |
| --- | --- |
| raw/gzip 完整来源 → fresh target → completed；provenance 无重复 store；本地缺失/同 hash/异 hash 与多输出嵌套名均换入精确字节 | `tests/executors/test_node_memo_hit.py` 参数化真实 PostgreSQL |
| A→B→C 同名输出，B 提交前下游阻塞；B hit 后 hydration 不覆盖旧文件也能满足 C input/条件边；raw/gzip 多输出逐字节一致（local/Worker-eligible） | `tests/workflow_worker/test_node_memo_dispatch.py::test_memo_hit_replaces_stale_local_output_before_conditional_downstream`、`test_multi_output_hit_hydrates_every_downstream_input_after_commit` |
| staging 目标篡改、声明/现场嵌套冲突、第二本地替换失败、reset/cancel/duplicate claim | `tests/executors/test_node_memo_hit.py`、`tests/executors/test_node_memo_hit_concurrency.py`：pre-claim 零 DB 写入、旧文件保持或整批恢复、stale/cancel 不执行 moves、唯一胜者落盘且无私有 staging 残留 |
| `out.json` / `./out.json` 等价命中；归一化保序、重复项不去重、逃逸路径 fail closed | `tests/workflow_worker/test_node_memo_dispatch.py::test_local_and_worker_eligible_hit_have_zero_real_execution`、`tests/executors/test_node_memo_hit.py::test_output_declaration_normalization_preserves_order_and_fails_closed`、`tests/executors/test_node_memo_hit_failures.py::test_duplicate_normalized_expected_outputs_are_not_a_valid_source_full_set` |
| 真实 upload+finish 的 `.out.json` entry；嵌套隐藏段、等价 `./.out.json`、raw/gzip、下游条件边真实字节；公开 serve 不放宽 | `tests/workflow_worker/test_node_memo_dispatch.py::test_local_and_worker_eligible_hit_have_zero_real_execution`、`tests/executors/test_node_memo_hit.py::test_hidden_output_hit_promotes_real_bytes_for_conditional_downstream`、`tests/services/test_job_artifact_raw_inputs.py`、`tests/services/test_job_artifact_service.py::test_is_downloadable_artifact_name_matrix` |
| source 当前行 supersede、Job/run-history 删除，refs roots 仍可复用；entry close 不影响已提交 target | `tests/executors/test_node_memo_hit.py` + `tests/db/node_memo/test_node_memo_roots.py` |
| copy 后 reset(G→G+1)、新 retry 新 key、旧 attempt 不发布 | 同上 stale-completion 用例；共享竞态由 `tests/db/test_execution_generation_races.py` 覆盖 |
| 部分 copy、GET/HEAD/CopyObject、同尺寸目标 hash、gzip 源 hash、released refs、DB timeout | `tests/executors/test_node_memo_hit_failures.py` |
| finish 后异常回滚 claim+manifest+completion | `tests/executors/test_node_memo_hit.py` |
| local/Worker-eligible hit/defer 零 Worker/沙箱/业务 HTTP；恢复后命中 | `tests/workflow_worker/test_node_memo_dispatch.py` |
| commit/ack 经 reconciliation：完整 committed manifest+provenance 记 hit；明确 False 才补偿；generic pending/zero-row 记 publication_unknown 且保留；延迟提交不 stranded | 同上 `test_completion_ack_unknown_reconciles_commit_halves_before_cleanup`、`test_reconciliation_failure_is_publication_unknown_and_preserves_keys` 与 `tests/executors/test_node_memo_hit_concurrency.py::test_delayed_commit_after_unknown_probe_cannot_be_stranded_by_cleanup` |
| GC 先删拒绝发布；writer 持锁使 GC deferred；同 fingerprint 多 Job 与同目标 duplicate | `tests/executors/test_node_memo_hit_gc.py`、`tests/executors/test_node_memo_hit_concurrency.py` 与 dispatch 的 superseded 用例 |
| source HEAD/GET、CopyObject、target HEAD/GET 的 4xx/5xx/timeout/truncated；未知不 fallback | `tests/executors/test_node_memo_hit_storage_matrix.py` |
| force 实际闭包、圈外保留、成功同/改 actual fingerprint、失败/取消/timeout/spool 旧 entry 保留、孤儿恢复继续 force、store failure 保留新 authority | `tests/jobs/test_node_memo_force_rerun.py`；force×missing-run/replay 另见 `tests/workflow_worker/test_node_memo_dispatch.py` |
| active Worker request / pending reporting spool 不重复执行或不 store | dispatch active-request 用例 + `tests/routes/test_agent_worker_memo_spool.py` |
| workflow upgrade/cancel/迟到回调的共享 generation 防线 | `tests/db/test_workflow_upgrade_mutation.py`、`tests/db/test_execution_generation_races.py` 与本切片 reset 用例 |
| authority-gate 移除、目标 hash 跳过、defer→miss 三种有效 mutation | 分别由 released-ref、同尺寸 corruption、storage-failure 用例失败证明，随后恢复重跑 |
| 目标 GC lock/revalidate 移除、replay guard 弱化、commit-unknown 盲删、duplicate→defer、recovery 清 force、未知 S3 fallback 六种 mutation | 分别由 GC 两项、malformed replay、commit half、duplicate、orphan recovery、双 entry timeout 用例失败证明；恢复后 8 个关联用例全部通过 |
| memo 本地 staged moves 移除、expected outputs 原始拼写回退、目标 staging hash 故障与第二文件替换故障 | 旧实现上 P1/P2 真实 PostgreSQL 用例各在 local/remote 两臂失败；修复后转绿。目标篡改在 claim 前拒绝，第二替换故障由 guard 恢复旧文件且 DB 整体回滚，证明测试能抓目标缺陷 |
| 外层或内层 verified-row 名称校验误回公开下载白名单 | 隐藏输出真实 entry 的 dispatch/complete 用例分别失败；恢复内部名称协议后全部转绿，逃逸/反斜杠/控制字符/内部暂存段矩阵继续拒绝 |

Quality Impact：上述矩阵覆盖 raw/gzip、本地与 Worker-eligible 调度、来源删除保护、目标 key 新鲜性、部分复制、源/目标
hash 故障、DB 故障、复制后 reset/cancel、finish 后回滚、零 Worker/沙箱/业务 HTTP defer、存储恢复、commit/ack unknown 与延迟提交、force
闭包及成功/失败/取消/spool 旧 entry 保留。命中不得改变下游可见字节语义：本地缺失/同/异 hash、多输出和条件边都只在完成后看到命中 authority；staging/promotion 失败不 fallback 真实执行、不删来源 authority，publication_unknown fresh keys 与既有事件语义保留。隐藏输出名在真实 entry、lookup、内部恢复和下游字节间使用同一协议，公开 serve 不扩大；有效 mutation 覆盖 entry authority 校验、目标 hash、defer→miss、目标 GC lock/revalidate、replay guard、commit-unknown 清理、duplicate 事件、recovery force 生命周期、未知 S3 fallback、本地替换、输出名归一化及内外层隐藏名误判，均由对应测试捕获后恢复；恢复关联用例通过。

## 3. 对抗审查 checklist

本协议经多轮对抗审查收敛；把发现过真实问题的三个切面固化为 checklist。审查
任何新增/修改执行态写面或批路径的 PR 时逐条过：

### 3.1 并发串行化切面

- [ ] 每个 mutation 是否在共享锁域内取锁（`job-mutation:<job_id>`），且是事务
      首句或满足锁序的位置？有没有绕过 `lease_guarded_mutation` /
      `lock_job_mutation_and_read_generation` 直接改 `job_nodes`/`jobs` 的新路径？
- [ ] 新路径的取锁顺序是否与全局锁序一致（池级 → job-mutation → 行锁）？
      有没有「先拿行锁再取 advisory 锁」的 AB-BA（历史教训：请求行 FOR UPDATE
      必须先移到 advisory 锁之后）？
- [ ] 批路径是否只有一个全序？新增批是否沿用无 ws 分桶的
      `(hashtext('job-mutation:' || job_id)::int, job_id)`，包括不取 ws 锁的
      code 候选？有没有第二条排序规则（纯 job_id、按扫描返回序）混入？
- [ ] advisory xact 锁语义是否被正确对待：savepoint 回滚不释放锁、xact 锁不可
      跨连接重入（持锁事务内不要另起短事务取同一把锁，会自锁）？
- [ ] 无锁扫描 + 锁内复查的两段式里，复查是否覆盖了扫描之后状态可能改变的全部
      字段（状态、代次、lease 活性、心跳）？

### 3.2 协议覆盖完备性切面

- [ ] 机器兜底先行：`scripts/architecture/execution_write_surfaces.py`
      （EXEC-GENERATION-002）钉住执行态/产物字节/清单行三类写面全集
      （`config/architecture/execution-write-surfaces.json`），注册表外的
      写面 CI 直接拒绝——本切面的人工部分只审「新登记的写面是否真走了 CAS
      或共享 helper」：重点扫边缘路径：sweeper、审批、enqueue、
      not_applicable 批写、分片 fan-out、失败记录——历史上每一个都曾是漏网面。
- [ ] 降级臂是否会产生缓存污染？读失败 / 部分成功时，评估结果是否被当成确定性
      结论缓存？
- [ ] 「取消 vs requeue」的方向是否选对？旧代次请求取消后由新代次调度重新入队；
      requeue 旧请求 = 双跑。
- [ ] 「跳过 vs 翻转」的方向是否选对？过期写面跳过翻转后，节点必须能被下一轮
      调度重新拾起（保持 pending + bump 改了扫描 mark），不能停在无人认领的
      中间态。
- [ ] 盖戳义务是否完整？翻 running / park 等新状态时必须盖当前代次戳，否则下游
      代次闸门（如孤儿恢复只认现值戳）会把该行永久卡住。
- [ ] 产物字节写面是否纳入闸？凡在 finish CAS 之前/之外落地的字节或清单写口
      （promote、镜像上传、fan-out 物化）都要过 `lease_artifact_write_current`
      或等价的锁内复查。
- [ ] 重置/重建 `job_nodes` 的 mutation 是否同事务了结受影响的 queued
      请求？节点级重置走 `_cancel_queued_sql`；节点集合整体重建（clean
      upgrade）走 `cancel_queued_requests_for_job`（按节点过滤会漏掉已不
      在新定义里的旧节点）。job/workspace 删除走 FK cascade，无需取消。
- [ ] 重置集 ≡ 暂存集？凡把节点翻回 pending/stale 的操作，失效的产物
      集合必须与重置的节点集合完全相等：`stage_outputs` 不做任何图遍历
      （无下游扩展、无闭包过滤），只消费调用方传入的权威集合；调用方用
      计算重置集的同一个变量喂给它。执行范围过滤器（如 run-to 的
      `closure`）不得参与暂存判定——闭包外的隐式消费者同样在重置集里。
      同名纯输出（含 RMW）不能跨重置边界拆分（对象键按名、不含 node
      身份）：重置集必须经 `job_reset_closure` 收敛同名生产者及其下游
      （codex #776 复审 P1）——面外生产者留着的共享名既不暂存也不删行，
      重置节点本次没写该文件时 `_check_outputs` 只查存在性，会把面外
      旧字节当本次输出。
- [ ] 清单行退役是否按名？对象槽按名寻址，`job_artifacts` 一节点一行：
      退役名一律经 `artifact_row_retire.retire_artifact_rows_by_name`
      删除该 job 的**全部同名行**（#827），不得再按 `node_key ∈ 重置面`
      过滤——面外同名遗留行会被对象清理当作「仍被引用」保住对象，被删
      的又是最新写者时它成为 hydration 的「最新」行而字节不符，永久 defer。
- [ ] 旧产物名的存亡是否由按名闭包唯一判定？跨 revision 比较（upgrade）
      里「旧 output − 新 output − 新消费名」（`removed_artifact_face`，
      消费名含分支条件产物，取自 `artifact_consumption_index` 键集）是唯一
      的死活判据；任何按节点的 output 枚举（无论新旧定义）都不得再决定名
      的存亡——被删生产者的产物若已转移为新输入，枚举会把种子误删。被删
      节点的 run history 经 `extra_run_keys` 暂存，产物名走 removed 面。
- [ ] 状态相关的决策集合是否在 mutation 锁内重算？锁外读数到取锁之间，
      目标可能被 claim/完成/重置（所有写入方持同一把 job-mutation 锁，
      锁内读数才是最终态）。集合与状态无关（纯图闭包）则无此面；一旦
      依赖状态过滤（如「非 completed」），必须锁内重读并让暂存/清单
      删除/节点更新由同一份当前集合驱动。

### 3.3 纯逻辑正确性切面

- [ ] 降级语义是否保守方向正确：不可证明即排除/重跑（读失败、证据缺失），
      而不是乐观放行？误报（多跑）可接受，漏报（旧产物冒充新执行）不可接受。
- [ ] 全局比较是否会误伤局部事实（审批门教训：bump 是全局的，重置是闭包内的，
      「行戳 == 现值」的全局比较会把未重置行误判过期）？每个 CAS 比较的两端是否
      确实同域？
- [ ] 失败补偿是否成对出现且幂等：暂存↔回滚、备份↔恢复、登记↔删除；补偿失败
      是否 per-item 兜住而不中断其余补偿？
- [ ] 清理动作的删除前提是否成立（§2.8 补偿资源表）：被删资源防范的中间态此刻
      是否已确认解除？补偿自身失败（恢复 copy 失败、回滚遇目录形态）时，最后
      恢复源是否被保留且有可追寻的日志指针？
- [ ] 新下游/上游判据是否进了 `workflow_consumption` 的统一邻接表
      （显式边 ∪ 隐式消费/生产边，`dependency_children` /
      `dependency_parents`），而不是手补列表？下游（重置闭包）与上游
      （failed-upstream 守卫、run-to closure、rework 目标、until_node
      允许集）必须用同一张合并图；调度就绪的隐式生产者完成屏障与
      隐式边共用 `artifact_producers` 同一索引。

## 4. 已知残余面与后续方向

协议刻意留下的残余面（审查时不要再当新发现报，但也不许扩大）：

1. **执行进程沙箱内直写 job_dir** 只靠 lease 生命周期约束：运行中的沙箱进程
   对 job_dir 的写入不经过代次闸；reset 拦在 claim/finish 两面，进程内文件的
   旧字节由「新代次生产者重跑覆盖 + 暂存/清理」兜底。
2. **promote 的 DB 连接死亡窗口**：备份/copy/权威复查/失败恢复都在按 key
   advisory 锁内（§2.8），但 DB 连接中途死亡（含 commit 时刻）时锁随会话
   释放，失败恢复降级为无串行的 best-effort（`restore_authority_backups`，
   **单发**——锁已不在，退避只放大本窗口）。
   commit 歧义的另一半（ack 丢失、服务端实际已提交）下恢复会把旧字节盖回、
   与已提交的新清单行错位——选边偏向远更常见的 rollback half（连接死于
   commit 到达前、序列化失败、死锁都是回滚），不再收窄；恢复最终失败的
   备份对象保留（最后恢复源，ERROR 日志带 key；`s3_jobs_gc` 豁免
   `/.rollback/` 段），无备份时的孤儿 authority 对象由 bucket lifecycle 兜底。
3. **闸内文件提升的提交前窗口**：`finish_lease` 的 staged 文件提升在代次
   CAS 之后、事务提交之前完成（本地 rename，毫秒级），提升成功后同事务
   后续 SQL 失败的崩溃窗口会留下「当前代次自身产物」的已落盘文件，
   lease 仍 active、重试自然覆盖——不跨代次污染，不再收窄。finish 批
   事务（`finish_many`）整批回滚重放由「source 缺席 + target 在场 =
   已提升」的幂等跳过兜住（`promote_file_moves_guarded`），瞬时 DB 冲
   突不会被放大成确定性 500。`register_rows_guarded` 臂已收窄（codex
   #774 P1）：回滚簿活到事务提交之后，commit 时刻失败时本地面随清单
   行/authority 同面回滚——残余只剩进程硬崩（SIGKILL）与 commit 歧义
   的已提交半边（选边与 authority 侧一致，§4 第 2 条）。
4. **hydration 残余窗口**：hydration 刻意不取 job-mutation 锁（对象存储下载
   可能数秒，不能挡住每个 rerun/upgrade），以代次双读夹逼代替（本轮恢复写
   为空时跳过第二次读——无恢复字节可失效，#759 复审 P1 的 N+1 收口）；突变
   仍可在
   通过的复查之后提交——恢复写先于复查，本轮候选带旧代次会被 claim CAS 拒、
   下一轮评估不再恢复已删行的名字，残余为毫秒级提交窗口（详见
   `input_hydration.py` 模块 docstring）。

#759 五面对抗自审（2026-09）登记、经 triage 暂不修的残余项（多为
pre-existing 或需后续层设计；评审时按现状接受，不许扩大）：

5. **eviction 淘汰输入文件后 targeted rerun 永不 ready**：`restore` 挂在
   claim 后的 `execute()`，而 `_inputs_exist` 在 ready 评估就把它挡死——
   恢复路径逻辑上不可达，job 静默卡 queued。修复需 hydration 下沉到
   ready/dispatch 评估前（归 artifact-dependency-model 层）。
6. **not_applicable 化已失效生产者困死纯隐式消费者**：rerun 重置并失效
   产物后，分支条件把生产者翻 not_applicable，文件永不再生、隐式消费者
   永久 pending。修复需 ready-gate 沿合并邻接传播 not_applicable（同上层）。
7. **审批决策产物的换入残留与 round 计数**：approve 的 `approval.json`
   （#929/#951）与 rework 的 feedback（#963）都已改为锁外写 fsync 临时
   文件、锁内状态守卫通过后才 `replace_durable` 换入（#975：目录 fsync
   先于提交；rework 换入在暂存与节点重置之后，不会被暂存扫走），重复 /
   迟到决策在守卫处冲突、不碰已提交产物。仍接受的残余：`os.replace` 已
   成功、之后目录 fsync 或提交失败时，本地文件保留未提交内容（gate 仍
   待审），由下一次决策覆盖；round_no 锁外计数可重号。
8. **单 claim 多候选单事务的 advisory 锁累积**：§2.5 的全序论证只覆盖
   批路径；单 claim 面靠 40P01 一次重试 + deadlock_timeout 缓解。
9. **`mark_nodes_not_applicable_many` 翻 not_applicable 不盖代次戳**：
    当前无任何按戳消费方，登记为不对称点；后续若按戳判别归属须先补戳。
10. **run-to 两臂下游语义差**：with-start 把目标下游翻 stale，without-start
    只重置 closure ∩ 非 completed（文档化差异，刻意性待产品确认）。
11. **legacy 无快照 job 的 clean upgrade**：旧定义不可知，本地产物文件
    无法暂存（清单行/对象仍失效），残留文件可能解锁无生产者 input。
12. **sweeper 遗留**：lease 行消失后 claimed/reporting 请求无归属
    （`lease is None: continue`）；agent sweep requeue 守卫含 failed 可
    复活聚合判死的节点；unclaimable sweep 固定头 256 窗口尾部饿死。
13. **retention**：keyset 游标无 skew 重叠窗（近同时提交的行可永久漏删）；
    retention 删请求行与 reaper 删 bundle 文件无顺序保证（极端停摆下
    bundle 文件泄漏）。
14. **批/单发对 start 节点的拒绝 reason_code 不一致**；run-to 两臂与
    upgrade 提交后未 `notify_schedulable_work`（有周期扫描兜底则为延迟
    差异）；run-to 不清 `node_runs.run_dir/session_dir`（日志路径 404）。
15. **迟到旧代次 Worker 结果的登记先于 finish 代次 CAS**（§2.8 产物字节
    写面的交互放大）：cleanup 的「键复现 = 新 attempt」启发式会把旧代次迟到登记
    误判为新产物放过，陈旧行/对象在新一代重跑完成前可被服务。
16. **镜像上传先于 finish 与闸内失败转换的张力**（codex #774 P2）：D12
    镜像必须在 finish 之前上传（写闸要求 lease 仍 active，finish 提交
    后闸即关闭），而 staged_file_moves 提升失败→completed 转 failed 的
    转换发生在 finish 闸内——转换后失败的节点已留下镜像清单行与对象，
    无补偿删除。窗口窄（需镜像全成功 + 落盘失败），后果惰性：失败节点
    的产物行不被下游消费（producer 失败即阻断下游 ready），rerun/reset
    按暂存名删除清单行自愈；补偿删除会让 finish 闸耦合镜像层，不修。
17. **hydration defer 无退避**（#775 对抗复审 P2）：清单行在而对象永久
    缺失/hash 不符时，job 每个 poll 周期全量重试下载（不缓存即重试是
    刻意纪律——防 parked-forever）；方向 fail-closed 正确，代价是
    warning 与 S3 GET 的固定频率噪音。后续方向：只存 next-retry 时刻的
    负缓存（不存评估结论）。#827 起悬挂行有兜底：同一行连续
    `DANGLING_ESCALATION_PASSES` 轮 object_missing / hash_mismatch 后，
    会被在途生产者重写的名字退出 defer 集，否则维持 defer 并打一次带
    suggested action 的 WARNING（`workflow_worker/hydration_dangling.py`）。
    #887 起维持 defer 的升级项同时上进程内公告板
    （`services/hydration_defer_board.py`，与计数同生共死、不落库），
    job 详情接口给受阻的等待节点下发 `hydration_defer`（原因 + 建议重跑
    的生产节点），UI 据此区分普通排队与「输入恢复不全」。
    另：`.part` 固定暂存名在 hydration 与 claim
    侧 `restore_missing_inputs` 并发恢复同名时互相截断、双方 digest 失
    败后各自重试——自愈，仅浪费一次下载，不修。
18. **存量悬挂行恢复的计划约束 rerun（#1019，M4+M5）**：
    dry-run 强制只读并按 latest 行分类，钉 execution_generation、定义/执行控制/完整节点状态、同名完整行集和
    实际 retire 面；对象缺失须双 HEAD 404 + 完整 LIST，hash 须在累计 stored/decoded 字节和单条目 deadline
    内重算（#1507），任何异常或超限均为 unknown。只有显式校准阈值、配置/存储健康、跨 job 正面对照、
    unknown=0 和候选阈值全部通过，且名字落在 live/run-to/rerun closure/staging 内时，条目才可 apply。
    apply 先要求新鲜计划哈希与已审计划完全相同，再逐 job 进入既有 `lease_guarded_mutation` / rerun。
    锁内重读全部钉点和 live 面，按名 retire 后再次核对实际删除行身份；新 promote/reconciler 行、普通 rerun、
    active lease/running 或任一钉点变化都使该 job 整事务回滚，staged 文件恢复，不额外 bump generation。
    COMMIT 前的最后判定是 try 获取 `artifact-manifest:<job_id>` → `implementation-publication:<workspace>` 后
    最终重读预期提交后投影和 active definition/live 面；无 lease `record_remote_many` 走 manifest-first，
    在写事务首句按 job_id 排序去重持 manifest 锁；direct upload 走 artifact-authority → PUT →
    `_register_row_tx`，由后者在登记前按 job_id 排序去重取 manifest 锁，发布持既有 publication 锁。锁前已提交写入由重读发现，活跃写令 try
    失败，锁后写只能 COMMIT 后发生；最终判定后不再写 DB。普通 rerun/默认读取不加新锁，SERIALIZABLE 不能替代该协议。
    EXEC-GENERATION-002 没有新增写面：仍由 `mark_nodes_for_rerun_in_transaction` 统一退役、bump 和重置，
    普通 rerun 不带计划守卫。每批最多 20 job、首错停止、逐 job 独立提交并如实报告；RMW/无生产者/闭包外/
    unknown 不自动处理。生产者经现有 wakeup + poll/backoff 重跑，hydration 公告随旧行退役撤下。

后续方向：评估 immutable/versioned authority key + manifest 原子切换（#759
复审增补的长期项）；`.result-staging-*` / `.memo-hit-*` / `.promote-rollback-*` 的进程崩溃残留
目前无 reaper（纯磁盘泄漏，消费者按名读取不受影响），值得一个 sweeper 或启动
清理的后续项。

## 5. 验证与测试手法

- 交错测试矩阵：`tests/db/test_execution_generation_races.py`（claim/enqueue/
  approval/fail/finish 案）与 `tests/db/test_sweeper_generation_races.py`、
  `tests/db/test_enqueue_generation_races.py`。手法：两条连接，主线程手工控事务
  节奏，用 `pg_locks` 观测同步点（不裸 sleep），连接经 TIMED_DATABASE_URL 带
  `deadlock_timeout=50ms` + `lock_timeout=5s`（有环必现、意外等待有界），
  `thread.join(timeout)` 后断言线程已死防假绿；每案断言「双方合理收尾 + 最终
  状态 == 某种合法串行序的结果」。批序回归案带突变自检：在旧的纯 job_id 序下
  本案必死锁。
- 产物写面闸：`tests/db/test_generation_write_gates_{upload,finish,fanout}.py`
  （字节闸交错案，按写面拆分，共用 `generation_write_gate_helpers.py`）与
  `tests/db/test_completion_generation_gates.py`（归档 staging + finish 闸内
  提升）、`tests/services/test_agent_completion_remote.py` 系列。
- 协议成员名单与证据：`config/architecture/architecture-invariants.yaml` 的
  EXEC-GENERATION-001 条目（正式表述 + evidence 列表）。

## 6. 相关文档

- [architecture-evidence-matrix.md](architecture-evidence-matrix.md)：
  架构承诺的反向审计证据矩阵（EXEC-GENERATION-001 行）。
- [node-sdk-and-worker-execution.md](node-sdk-and-worker-execution.md)：
  节点 SDK 与 Worker 执行模型（lease、job_dir、产物通道；底层设计过程见其链接的历史设计稿）。
- [backend.md](backend.md)：后端服务总览（lease 申请、对象存储、配置治理）。
- AGENTS.md §6 Boundary Rules：EXEC-ARTIFACT-STORE-001（产物权威副本在对象
  存储）、EXEC-APPROVAL-001（审批门语义）等关联红线的摘要。
