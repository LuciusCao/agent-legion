# 材料（Materials）与运行（Runs）：现行参考

本文是 job 输入模型（条目 / 材料 / 运行）、材料与 job 产物对象存储、产物直连 URL 版本固定的
**现行参考**（#1103 自两份设计稿抽出）：

- [materials-and-runs-design.md](materials-and-runs-design.md)：输入模型重设计的决策表（D1–D14）、
  用户场景、路线 A 迁移计划、demo seed 迁移、分阶段实施表；
- [artifact-direct-url-pinning.md](artifact-direct-url-pinning.md)：#853 的候选方案对比与
  SeaweedFS 实测。

两份设计稿已移入[历史设计记录](README.md#历史设计记录时点快照仅供溯源)；现行语义冲突时以代码与
`config/architecture/architecture-invariants.yaml`（RUN-FREEZE-001、MATERIAL-ACCESS-001、
MATERIAL-SECRET-001、MATERIAL-BUNDLE-001、MATERIAL-INLINE-OWNERSHIP-001、
EXEC-WORKFLOW-START-001、EXEC-ARTIFACT-STORE-001、EXEC-ARTIFACT-WORKER-001、
EXEC-GENERATION-002）为准。部署与运维步骤见
[materials-storage-deployment.md](../materials-storage-deployment.md)。

## 1. 概念模型

```
条目（item）                     job 的唯一输入，一条目一 job
 ├─ 材料（material）             字节存对象存储，内容寻址，一等资源
 ├─ 文件夹（bundle）             不可变引用式 manifest，成员是普通材料
 ├─ 文本（text）                 提交时落成一份 ready 材料，再按 material 条目解析
 └─ 外部引用（ref）              {connection_key, external_id, params?}，执行时经 connector 拉取

运行（run）                      一批条目 × 一个 workflow 的一次执行
                                  承载 frozen pins、暂停、统计、quality replay
任务（job）                      run 内单条目的执行单元，携带自身输入与冻结配置
```

不变量：

- **一条目一 job，一 job 一实体**；创建 run 只做格式校验、拆行、内容 hash dedup、建 runs + jobs，
  **提交即同步返回、不调外部接口**（text 条目落材料是唯一例外的前置写，见 §2.2）。
- **解析永远在执行时**：ref 的内容拉取、material 的物化都发生在 dispatch / 节点执行阶段。
- 用户面只有「条目、材料、运行、任务」四个概念。job 创建当前有两条并行可用的路径：条目入口
  `RunService`（runs API，新功能一律走这里），以及旧 `POST /workspaces/{id}/job-batches` 兼容路由
  ——它仍注入 `JobIntakeService` 并调用 `create_batch`（`routes/job_batches.py`），**不**委托
  `RunService`；两条路径共享 intake 骨架（节点配置冻结、code 版本 pin、dedup、确定性 run id），
  直到 intake 退役切片落地（见 `services/run_service.py` 模块说明）。不要为旧路由加新功能。

## 2. 入口契约：start 节点（EXEC-WORKFLOW-START-001）

Workflow 定义恰好包含一个 `type: start` 节点，它是条目类型契约的结构化家：

```yaml
nodes:
  _start:
    type: start                      # 豁免 capability；不得声明 execution/shard/reduce/terminal/config/config_schema
    accepted_item_types: [material]  # 可选；缺省 [material, ref]（向后兼容）
```

- **边约束**：不得有入边、至少一条出边、出边不得带 condition（loader fail-fast）。
- **不执行**：start 永不进入 `job_nodes`，调度器视其为恒 completed；`allowed_nodes`、publish
  校验、节点配置解析一律跳过它。
- **存量兼容**：没有 start 的旧定义由 loader 注入合成 start（缺省全接受、出边指向所有无入边
  节点），parse→serialize 对称，零迁移。
- **创建期校验**：`RunService.create_run` 在任何写库之前按 `accepted_item_types` 拒绝未接受的
  条目类型（400）；前端 AddItemsDialog 按 active revision 的同一契约禁用对应 Tab。
- `bundle` 与 `text` 都不在缺省契约内，存量 workspace 对它们 fail-closed，需显式 opt-in。

### 2.1 bundle 条目（MATERIAL-BUNDLE-001，#156）

文件夹作为一个整体条目创建一个 job：成员文件走常规上传协议（§4.2），全部 ready 后一次创建
调用冻结 manifest（引用式，不复制字节）。manifest 不可变（改成员 = 新建 bundle）；删除双向
守卫（被 bundle 引用的 material 拒删、被 run 条目引用的 bundle 拒删，TTL collector 适用同一
成员守卫）；成员相对路径拒绝控制字符。物化见 §4.3。

### 2.2 text 条目与 `text_input`（MATERIAL-INLINE-OWNERSHIP-001，#761/#764/#813）

- `{type:"text", content, filename?}`：`RunService` 在契约/节点配置/pin 全部校验通过后、run 行
  写入前，把文本落成一份 ready 材料（sha256 内容寻址，`.md`/`.txt`/`.json` 文件名白名单，UTF-8
  ≤ 64 KiB；`services/run_text_items.py` + `jobs/queries/material_inline.py`），再改写成普通
  `material` 条目——下游看到的与手动上传同名文件完全一样。对象存储未配置时整条请求 503。
- 批次事务：多条文本先全部校验并暂存对象（key 含请求独占随机段），再以单个事务提交材料行；
  失败回滚整批并补偿删除本次暂存对象。文本入口从不复活、重定向或修改既有材料行：

  | 事务内当前状态 | 文本提交行为 |
  | --- | --- |
  | hash 不存在 | 插入本次暂存对象对应的 ready 材料 |
  | 并发胜者为 ready | 复用其身份与元数据，清理本次落败对象 |
  | uploading / failed / expired | 整批返回 409，保留原行与原对象 |
  | 预检查选中的 ready 行已删除、换身份或变为非 ready | 整批返回 409，不复用旧快照 |

- start 节点可选 `text_input` 块（`workflows/start_text_input.py`）：`{label, filename, template}`
  配置输入框标题、默认文件名与预填模板；显式条目文件名优先，未提供时依次回落配置与 `需求.md`。
  不勾选 `text` 时配置惰性。
- 残余：进程崩溃或持续清理失败留下的孤儿暂存对象需运维回收。

### 2.3 条目级 `client_token`（#813）

material / bundle / text 条目可选带 `client_token`（1–64 字符 `[A-Za-z0-9._-]`，首字符为字母或
数字），候选身份变为 `source_id = <id>~<client_token>`：同内容不同 token 各成独立 job、同 token
重提幂等命中同一 job。`input_json` 不携带 token；不带 token 的条目身份与此前逐字节相同。ref
条目不收 token（422）。实现：`services/run_item_client_token.py`。

## 3. 数据模型

| 表 | 关键列 | 说明 |
| --- | --- | --- |
| `materials` | `workspace_id`、`content_hash`（`(workspace_id, content_hash)` 部分唯一索引，空串不参与）、`filename`、`content_type`、`size_bytes`、`storage_key`、`status`（uploading / ready / failed / expired）、`expires_at` | 上传即 dedup |
| `runs` | `workflow_key`、`status`（汇总）、`frozen_pins_json`（node_code_versions / agent_versions / node_profiles / quality_replay）、`stats_json`、`queue_payload_json`（异步建 job 的工作状态）、`created_count` / `error_message` | 由旧 batch 表迁移而来，历史行保留原 id |
| `jobs` | `input_json`（`{type:"material", material_id}` \| `{type:"ref", connection_key, external_id, params?}` \| `{type:"bundle", bundle_id}`）、`frozen_config_json`、`run_id` | `source_type/source_id` 只作展示与去重身份（ref 身份按连接限定），不承担输入寻址 |
| `material_bundles` / `material_bundle_members` | bundle：`name`、`total_size_bytes`、`file_count`；成员：`material_id`、`path`（剥公共前缀）、`ordinal` | 成员级联删 |

冻结配置与 pins 以 job / run 列为权威，禁止回读旧 batch payload 形态（RUN-FREEZE-001）。

## 4. 存储层

### 4.1 对象存储与凭据（MATERIAL-SECRET-001）

材料与 job 产物统一走 S3 兼容对象存储（默认 SeaweedFS，#340；RustFS 为存量逃生舱），代码只对
S3 API 编程，可平行换 MinIO / Garage / Amazon S3。**无 filesystem fallback**：开发机共享一个本地
对象存储实例，按 worktree 名派生 bucket（`scripts/init-worktree.sh`）；测试在存储客户端接口上
打 test double。凭据是平台基础设施，env-only 注入（`AGENT_LEGION_S3_*`，同 `database.url`
模式），不落 tracked yaml / API / 日志；业务 connector 凭据仍走 `external_connections` + 实例
vault，两者不混。

### 4.2 上传协议

```
POST /api/workspaces/{id}/materials/presign   {filename, size_bytes, content_hash?}
   → {material_id, upload_url}                  已存在同 hash 直接返回 ready
PUT  upload_url                                  浏览器 → S3 直传（单 PUT presign，
                                                 携带 If-None-Match: * 条件写头，#1321）
POST /api/workspaces/{id}/materials/{mid}/complete  服务端校验 size/hash → ready
```

SigV4 presigned PUT 无法约束 Content-Length，size/hash 一律由 complete 时服务端 HEAD + 流式
校验强制。PUT URL 把 `If-None-Match: *` 签进 SignedHeaders（#1321）：对象在存储层
create-only——首个 PUT 落盘后，同一 URL 的任何重放/覆盖（含 complete 之后的复用）被存储层
以 412 PreconditionFailed 关闭，消费侧的 If-Match ETag 核验（#1279）降为纵深防御；上传方
必须原样携带该头（缺头 403 SignatureDoesNotMatch），网络重试（首 PUT 已落盘但响应丢失）
遇到 412 按「已上传」处理、继续 complete（内容裁决仍在 complete 的 size/hash 核验）。
后端用内部 endpoint（`AGENT_LEGION_S3_ENDPOINT`）做 HEAD/GET/DELETE；签发给浏览器 /
remote worker 的 presigned URL 用 `AGENT_LEGION_S3_PUBLIC_ENDPOINT`（未配置回落内部
endpoint）——URL 必须以客户端实际可达的地址签发，不能签后改写 host。文件夹上传逐文件走同一
协议。

### 4.3 节点访问：物化 + 内容寻址缓存（MATERIAL-ACCESS-001）

dispatch 按 material `content_hash` 查本地材料缓存，未命中则从对象存储流式下载；缓存目录静态
进沙箱 `--allow-read`，节点读本地只读文件（`ctx.material`），禁止动态放行任意宿主路径。缓存有
容量上限（实例设置），淘汰不影响正确性。bundle 成员按各自 hash 物化后按 manifest 组装**硬链接
目录树**，地址由成员集合确定性派生（`shared/material_bundle.py`，Host/Worker 同一规则）；逐成员
物化全程 pin 住全部成员与树根，淘汰按 entry 粒度原子删除（「目录存在即完整」）。Worker 经 claim
注入的 presigned 通道逐个拉取。

直接位于 start 后的 velites Agent 可以显式消费当前 job 的单个普通 material（#1614，Worker 协议 v9）：

```yaml
nodes:
  review:
    type: agent
    material: true
    execution: {runtime: velites, provider: gateway, model: my-model}
edges: [{from: _start, to: review}]
```

该声明必须位于直接连接 start 的 `type: agent` 节点，start 必须接受 `material`；Pi、下游 Agent、ref/bundle、
多 material 和 Shared Resource 直读均不在本特性内。`inputs` 与后续 Agent 的 `input_artifacts` 语义不变。
quality replay 的 copy job 原样携带完整 input document，不退化为 legacy ref。生产 sharded/flat job_dir 均不改变
Host 缓存根：恒为 `settings.data_dir/materials_cache`，Agent 与 code 物化共用命中。
revision/job snapshot 冻结声明；dispatch 在 Host 物化并复核字节，把 `material_id`、filename、content type、
size、上传代次和实际 SHA-256 冻结为 `material_input`。无历史 `content_hash` 的行由首次已验证下载写入
SHA-256 marker，后续 Host 命中必须按 marker 复核；marker 缺失时重新经 ETag/尺寸验证源对象，已有 marker
的字节毒化直接失败，不以重新下载掩盖。队列和
bundle 不保存本地路径、presigned URL 或文件字节。claim 重新读取 ready 材料行，核对 workspace、身份与代次，
只在内存中附加 `material_download`（ETag + presigned GET）；删除、撤权、代次/身份漂移和 pre-v9 Worker 都
fail-closed，其中旧 Worker 请求保持 queued，不错误执行。

Worker prepare 复用同一内容寻址缓存和 ETag 通道，物化后才替换命令/prompt 中的 `{material_path}`。velites
启动再次核验 regular non-symlink file、size 和 SHA-256，缓存命中毒化不会靠重新下载掩盖。Agent 只获得这一个
文件的只读授权，缓存 sibling 不可读、材料不可写；不把字节放进 prompt/Base64 JSON，也不新增中转
`job_artifacts` 或资源包。未声明的旧 revision/job/manifest 不经过该通道。

### 4.4 job 产物（EXEC-ARTIFACT-STORE-001 / EXEC-ARTIFACT-WORKER-001）

- 对象存储是 job 产物的权威副本，`job_artifacts` 表为权威清单；job_dir 只是执行暂存与可淘汰
  缓存：淘汰只删清单已确认的文件（带 content_hash 时复核本地 sha256），只限 completed 且无
  活跃 lease 的 job，容量 `AGENT_LEGION_JOB_CACHE_MAX_BYTES`（默认 50 GiB）。
- 节点完成即传；上传失败不 fail 节点，本地副本保留由后台 reconciler 补传；S3 未配置时全特性
  惰性关闭。产物清单维持节点声明制（`outputs`）。
- Worker 产物回传与材料下发走同一条 presigned 通道（随 claim 内存态注入，过期时间
  `max(3600, timeout_seconds + 900)`），Host HEAD 核验（体积上限 `agent_workers.max_archive_bytes`）
  后登记。本地 rerun 沙箱运行前从对象存储回填缺失的声明输入（`executors/artifact_restore.py`）。
- 读路径：本地缓存命中直读、缺失回退对象存储；quality artifact_contents 刻意 manifest-first，
  直接读对象存储持久化记录。

#1695 的冗余 CAS ref 释放由同一 maintenance 线程增量执行。dispatch 仍在每次执行前写入
CAS 并冻结 `sha256:<digest>`；本机制不追求正常路径零 CAS 写入，只解除完成后的长期常驻。
每页最多处理 200 个候选，单次 run 内持续分页直到空页完成整个近期 cycle，不提供历史 refs 批清入口。
`scan_started_at` 作为本轮 high-watermark 冻结窗口，避免持续写入让 cycle 不结束；下一次 hourly run
处理新增部分，不是每天只处理一页的限流。仅看 `jobs.updated_at` 位于最近 1 天且已过 600 秒 grace 的
completed job。schema v125 以 completed jobs 复合索引驱动
recent-job keyset，先限制 jobs 页、per-job lateral refs 与全局 refs 页，再计算
latest/divergent/RMW；大量历史数据与单 job 多 refs 下的 rolled-back EXPLAIN 检查根
Plan 的 jobs/artifact_refs 节点，禁止 Seq Scan 且行数随 batch 而非全历史或单 job refs 增长。最后扫描的 ref 持久化在
`global_settings`，eligible、ineligible 与 HEAD 失败行都推进，只有空页完成整个 cycle 后
才重置，避免永久失败项饿死后续候选。释放/保留矩阵如下：

| 状态 | 决策 | 复核与证据 |
| --- | --- | --- |
| 无 active lease、无 queued/claimed/reporting request；latest 同名清单 `content_hash == ref.hash`；同名无其他 hash；非 RMW；HEAD 存在且 stored size 相符 | 仅删除该 `artifact_refs` 行 | raw 与 `.gz` 共用未压缩 digest；`.gz` HEAD 比压缩存储 size |
| 非 completed、grace 内、active lease/request | 保留 | 在途输入身份不变 |
| 无清单、latest hash 不符、任一同名行有其他 hash、同节点存在同名清单（RMW/producer-owned） | 保留 | legacy、不可唯一回源与 RMW 不换身份 |
| HEAD 缺失、size 不符或调用失败 | 保留 | 无 authority 可证即不释放 |
| HEAD 后 ref 被改写、manifest 换 key、job 获得 lease、并发出现 RMW | 保留 | 先在共享 `job-mutation → artifact-manifest` 锁序等待在途提交，最终单条条件 DELETE 重查 `(job,node,name,hash)`、key/size/hash 与全部生命周期条件 |
| 最近 1 天窗口外的历史 refs | 保留 | 不做历史批清；重复扫描与并发释放由条件 DELETE 幂等收敛 |

释放不修改 `job_artifacts`、不删除 authority 对象，也不直接 unlink CAS blob；物理回收仍由既有
零引用 + grace orphan GC 独占。safe nested 相对路径经 managed root 防逃逸解析回源，raw/gzip
均复核未压缩 content hash；quality replay 用现有注入的 `object_store` 把缺失冻结输入直接
水合到隔离副本，已有源文件只读复制，源 job_dir 不写入，因此缓存淘汰与 ref 释放不改变重放输入。

Worker/Host 存储错误按异常类型与结构化 HTTP 状态分类（`worker/artifact/upload_errors.py`、
`server/app/agent_broker/remote_artifact_errors.py`），不从错误字符串猜测。Host 分类只运行在
`remote_artifact_storage` 的 HEAD/GET/流式读取/CopyObject 调用内，DB commit、promote 编排、lease、
manifest 与本地文件异常不经过该分类器：

| 边界与故障 | 既有短重试后分类 | 当前交付语义 |
| --- | --- | --- |
| Worker PUT：连接失败、连接/读写超时（含 requests `ChunkedEncodingError` 响应体截断）、502/503/504 | `DirectUploadUnavailable` | 保留原 execution_dir 为持久 spool，经 heartbeat 刷新同一 lease key 的 presigned 规格并受控退避补传；不换 CAS、不重算、不 finish |
| Worker PUT：500/408/425/429 | 非白名单 `DirectUploadError` | 只跑有界短重试，耗尽后诚实判败，零 CAS 上传 |
| Worker PUT：401/403/404/412/413/416、其他确定性 4xx、畸形 spec | 立即 `DirectUploadError` | 不换轨、不无限重试，诚实判败且零 CAS 上传 |
| Host HEAD/GET/copy：连接失败、连接/读写超时（含 botocore `ResponseStreamingError`）、502/503/504 | `RemoteArtifactUnavailable` | `/result` 返回 503；不执行 lease finish / `mark_done`，Worker 以既有续租重报交付同一 execution |
| Host CopyObject：源 ETag 变化导致 PreconditionFailed/412 | `RemoteArtifactUnavailable`（仅此 copy 接缝） | 同样返回 503 并保持 active lease，恢复后重试；不能把 legacy 迟到覆盖固化进 authority |
| Host：401/403/404/413/416、500/408/425/429、非 CopyObject 的 digest/validation 412、spec/hash/size/name 错误 | 非 unavailable | 保持既有失败结果；不写部分清单、不把存储拒绝转成可重试 503 |
| Worker 本地 hash/stat/payload open/read：EACCES/ENOSPC 等 `OSError` | 脱敏 `DirectUploadError` | 恰好一次 failed report、零 CAS、pending 终态清理；socket/远端异常不经过本地分类 |
| Host DB commit/ack、promote 编排与本地文件异常 | 保留原异常类别，非 remote unavailable | 不进入 remote 503；commit 已提交的重试收敛到一个有效清单，rollback 无部分有效清单 |

本地 ENOSPC/EACCES 不属于对象存储不可用。健康 remote 输出仍只登记对象存储清单，不登记输出 CAS
ref；legacy 无 `artifact_uploads` 与混合 ref 形态继续走原通道。

Worker 结果 spool 复用 execution_dir 与既有 `upload_pending.json`（v2），不新增 Host DB spool 或字节
回传协议。marker 持久化 job/workspace/node/execution/lease/generation，以及每个产物的 name/key/size/
SHA-256/spooled_at/attempt/uploaded；presigned URL 永不落盘。v1 marker 不猜测对象身份，继续走 legacy
通道。协议 v10 在既有 single heartbeat 上增加可选 `artifact_uploads` 刷新：Host 在续租后重读同一 active
row 并复核精确 lease 与 request/lease/job 三代次一致，按持久 manifest 重建同一 lease 的
`jobs-staging/<ws>/<job>/<lease>/worker/<name>[.gz]`，同 lease 重试保持同 key，requeue 使用新命名空间。
pre-v10 execution key 只作在途 drain；refresh 仅允许精确 legacy→当前 lease 迁移，先复制 upload spec
与 spool record 两张 map，全部名称/spec/ref 校验后统一应用，pending spec/record 迁移、已上传 ref/spec
保留旧 key，其他 drift 拒绝。升 Host 前唯一受支持路径是在旧 Host/Worker 上暂停新 claim 并 drain pre-v10 pending spool；
逐台取得空 `upload_pending.json` marker 扫描及同一观测点 `upload_queued_count=0`、`upload_active_count=0`，任一台无法 drain
或有残留即 NO-GO。清零后按握手 Host-first 升级，新 Worker 不得再接收遗留 pending。停 Worker 冷备份或仅安置 v10 文件不保全
原 lease，不是 pending 迁移路径。pre-v10 Worker 在 v10 Host 上不能执行 pending legacy spool 恢复，memo hit 与 v10 上传 refresh
也不承诺。legacy raw/gzip 始终流式 digest（包括 `spot_check=0`），并以 HEAD
ETag 条件执行 CopyObject，关闭 HEAD 前污染与 GET→Copy 窗口。常规 batch
heartbeat 与 supervisor relay 不携带 URL，上传退避时的按需 single 请求把响应直接交给 spool 所在进程。
每个 direct 任务开始消费首个待传产物时先刷新，避免长期排队后首次 PUT 使用过期 claim URL；已上传的恢复产物不重复刷新或 PUT。
恢复与在线任务在 submit 入队时即幂等注册或复用心跳，bulk 槽外 pending lease 同样续租，bulk 不重复注册或覆盖 ownership stop；submit 失败与终态均按 lease 清理。spool 退避使用 CombinedStop，ownership loss 立即返回 lost 并释放目录 handoff，shutdown 仍按 aborted 保留 marker。
首次网络刷新前验证全部旧 claim/marker spec 都是 mapping；非 mapping 统一产生不含原值或路径的 `unexpected type` DirectUploadError，恰好一个 failed report、零 PUT/CAS，pending marker 与 heartbeat 均终态清理。非法条目落盘仅以 null 占位，不保存原始坏值。
Host 回滚出现 200 无刷新块、204、404 或 405 时，Worker 保持 persistent waiting：batch heartbeat 继续
续租并按有界退避重试刷新，只有 ownership loss 或 shutdown 才结束等待，不允许 marker 留下但 heartbeat
被 prune 后由 Host 重跑计算。spool 字节账目仅允许真实 `FileNotFoundError` 减账；PermissionError 或其他
OSError 保留旧账并进入不确定背压，启动重建同样不得放行 claim，直到后续成功 stat 证明实际大小。
缺失/非 list `expected_outputs`、非字符串或空条目、绝对路径与 `..` 路径也不是零字节：marker 保留，
对应 execution 计入 uncertain 并暂停新 claim。

PUT 成功且 ownership 仍有效才持久化 ref，再生成最终 result 并重报；PUT 返回时发现 lost 直接终止，不写 uploaded ref。崩溃于 PUT 后、report 前只重做传输，promote 后、
finish 前重报仍走既有 lease/generation CAS，finish 后迟到 409 清理本 attempt spool。authority finish
成功前节点不完成，因此下游不会越过暂存屏障。启动先按 marker 与实际产物重建本机字节账，再开放
claim；`artifact_spool_max_bytes`（默认 4 × 64 MiB = 256 MiB）与
`artifact_spool_min_free_bytes`（默认 64 MiB，0 = 关闭低水位检查）达水位时上传继续、新 claim
及其 declared capacity 暂停。已 claim 工作仍可能形成有界在途超冲，水位不是文件系统硬配额。
Build C 以 request-driven 与 lease-driven 的保守 union 发现候选；可靠连接是 `request.lease_id` /
`request.execution_id`，共享非空 `node_run_id` 和仍 running 的 lease-only 历史行只保留不确定候选。
因此连接标识同时漂移或关联失败不等于无候选，settled reporting request 也不例外；只有全身份精确
匹配的 released lease + settled run 才豁免为正常完成交接，且 run 的 job/node/generation 必须等于
request/lease。settled lease-only 不阻塞，active exact 但 run settled 在 preview/commit 均 busy。
显式 rerun 在 `job-mutation` 事务内按重置闭包撤销精确 execution/lease/generation 且 run 仍 running、
run 的 job/node/generation 也一致的
active reporting ownership（含已过 TTL 的 active 行），请求取消、lease 释放、历史 run 收尾与
generation bump 原子提交；claimed、闭包外或身份不明的工作继续 `busy`。batch heartbeat 对 `done`
返回 settled、对 `cancelled` 返回 lost，退避中的旧 spool 因而及时 ownership lost。新 attempt 接管前
复核 v2 marker 全身份与 artifact key，旧延迟清理不得误删新 lease。pause 与 feeder-only run-batch
cancel 不撤销有效 reporting spool，run-to/upgrade 也不接 rerun 的例外。Worker 长期离线时 Host 无法
代传仅存在于该 Worker execution_dir 的字节；正常 S3 恢复仍只补传、不重算。完整交错矩阵见
[execution-generation.md §2.8](execution-generation.md#28-产物字节与清单平面统一-promotion-协议)。

节点 `inputs` 按 job 级产物名消费，生产者不必是显式直接父节点。A→B→Agent 中，只要 A 声明了所需
output，Agent 声明同名 input，B 就无需为转发而重复声明或复制 A 的产物；简洁 YAML 见
[Workflow Authoring Guide](../../server/app/mcp_server/authoring_guide.md#reading-artifacts-across-multiple-ancestors)。
ready gate 仍按显式入边选择、input 文件与生产者状态判定；本地缓存缺失时 `input_hydration` 从
`job_artifacts` 恢复，Agent dispatch 把实际读取的字节冻结为 `input_artifacts`，Worker 按该引用下载。
跨层读取不新增协议字段。

同名多生产者仍共用一个名称：普通 input 屏障等待非自身生产者到达 `completed` / `not_applicable`；
hydration 需要清单恢复时选择 `(uploaded_at, node_key)` 决胜的 latest 行，dispatch 则冻结当时 job_dir
中的实际字节。`inputs` 不指定精确 `node+output`，需要区分来源时应使用不同产物名。条件分支仍按现有
`when` / `not_applicable` 语义参与调度，跨层 input 本身不会激活未选中的分支；quality replay 对已有
冻结输入只读复制，对原 job 本地缓存缺失的输入按清单直接回源到隔离 copy job，不写原 job_dir，
不新增按历史 attempt 固定生产者的语义。

### 4.5 产物 key 布局与直连 URL 版本固定（#853）

```
jobs/{workspace_id}/{job_id}/{name}                    # #853 前（存量，只读）
jobs/{workspace_id}/{job_id}/.v/{version}/{name}[.gz]  # #853 起每次写入
```

- 外部产物清单（`GET /api/workspaces/{ws}/jobs/{job}/artifacts`）签发的 presigned `download_url`
  指向清单行 `storage_key`。每次写入落一次性版本 key（`version` = 本次写入的 attempt uuid），
  清单行改指新 key，因此**此前签发的 URL 只会返回签发时那个版本的字节或 404，绝不返回重跑
  新字节**；raw 端点「名字下的当前产物」语义不变。
- `.v` 点前缀段不与任何可服务产物名撞名（下载白名单拒绝点前缀段）；版本 key 仍在 job 前缀内，
  前缀核对、lifecycle、`scripts/gc-s3-jobs.py` 不变。单一来源：
  `services/job_artifact_versions.py` 的 `artifact_version_key`。
- 写面集合不变（EXEC-GENERATION-002）：字节仍只经 promote primitive，清单行仍只经
  `upsert_artifact_row_tx`，只是调用方传入的 authority key 变为版本 key（本地上传 lease 臂 /
  无 lease 臂、Worker 回传 `remote_artifact_promote.promote_all`）。
- **被取代对象清理**：登记事务内 upsert 之前，`executors/_artifact_supersede.collect_superseded_tx`
  以 `select ... for update` 取同 `(job_id, node_key, name)` 行当前 key；提交后
  `discard_superseded_objects` 走 `delete_objects_guarded`（`artifact-authority:<key>` try-lock +
  锁内复核仍被引用则跳过），永不抛出。
- 存量：无迁移，存量行保持固定 key，读路径一律按行 `storage_key`；Worker 协议不变；回滚 Host
  版本可读版本 key 行。

残余面：

| 残余 | 结局 | 兜底 |
| --- | --- | --- |
| 并发**首次**登记同一 `(job, node, name)` | 先提交者的版本 key 成孤儿；已签发 URL 只返回其自己的字节 | 注册根 DB 感知 GC |
| 被取代对象删除失败 / 锁被在途 promote 持有 | 旧 key 残留，只承载旧字节 | 注册根 DB 感知 GC |
| 闸拒 / 中途失败的 promote | 新版本 key 孤儿（无行、未签发） | 注册根 DB 感知 GC |
| 被取代对象删除前的进行中读取 | 连接中断或 404 | 调用方重取清单（[workspace-api-tokens.md「读取产物」](../workspace-api-tokens.md#读取产物清单直连下载与全链路示例)） |

### 4.6 存量悬挂清单的恢复计划与受控 apply（#1019）

`uv run python -m scripts.clean_dangling_job_artifacts [--workspace ID ...] [--job ID ...] [--output PATH]`
生成确定性的 JSON dry-run 计划。dry-run 不删行/对象、不 rerun、不撤公告、不恢复调度；DB 连接强制
`default_transaction_read_only=on`，不运行 `init_db`。job 按 `(created_at, id)` keyset 分页，每页以
`REPEATABLE READ READ ONLY` 读取 jobs、节点、pending shards、完整清单行和 active revision；legacy
无快照 job 只回退本 workspace 的 active revision。

- 每个 `(job, name)` 只探测 `(uploaded_at, node_key)` 决胜的 latest 行，与 hydration/API 同源。schema v2
  计划钉住 job 代次、执行控制、本地 `storage_dir`、完整节点状态、定义内容及哈希、同名全部行的
  `node_key/storage_key/size_bytes/content_hash/uploaded_at`，并钉住 rerun 将退役的全部名字行集。
- `object_missing` 必须同时有两次 HEAD 404 和完整 `jobs/` 分页 LIST 无 key；raw 与 `.gz` 都行式 GET，
  hash 始终对解压后内容重算 sha256，size 仍对存储字节。403/5xx/超时、LIST 不完整、HEAD/LIST 矛盾、GET
  或 gzip 解码异常一律 `unknown`。GET 按 1 MiB chunk 读取，默认累计 stored 上限 1 GiB、解压后上限
  4 GiB、单条目协作式 deadline 60s（#1507）；超限丢弃部分摘要并归类 `unknown`，健康门失败。
- 健康证据包括非敏感配置指纹、`head_bucket`、空 LIST 但 DB 有引用熔断、来自其他 job 的非候选
  GET+hash 正面对照、`unknown=0` 和候选数/比例阈值。20/2% 只是开发默认值；只有两个阈值都显式给出并加
  `--calibrate-thresholds` 才生成 apply-eligible 计划，校准结论与 hash 上限一并进入 `plan_sha256`。
- 可行动范围复用 `live_probe_names`、run-to `defer_scope`、`rewrite_pending`、`rerun_reset_closure` 和
  `staging_output_names`。终态分支、休眠坏行、RMW/staging 排除、无现存生产者、在途重写、running 节点、
  unknown 或闭包越界均只报告，绝不自动处理。

apply 只接受 `--apply PLAN --plan-sha256 SHA --expected-bucket B --expected-endpoint E`，没有 `--force`，
也不接受扫描、阈值或 hash 上限覆盖。首次写库前重算同一 dry-run：当前 bucket/endpoint 和全部配置指纹一致、
健康门通过，且新鲜计划哈希与已审计划完全相同；随后每 job 再做对象证据和跨 job 正面对照。每批最多 20 个
job，所有计划和批次健康证明先备妥。

每 job 独立进入既有 `lease_guarded_mutation` / rerun 事务，复查 active lease、running nodes，并在锁内重读
代次、执行控制、定义、完整节点状态和当下 live 面。计划守卫逐钉比对同名完整行集，按名 retire 后先核对实际
RETURNING 的 node/key 集合，再在 COMMIT 前依次 try 获取 `artifact-manifest:<job_id>` 与既有
`implementation-publication:<workspace>`。无 lease `record_remote_many` 走 manifest-first，在写事务首句按
job_id 排序去重获取前者；direct upload 走 artifact-authority → PUT → `_register_row_tx`，由后者在登记前获取
前者，发布路径本来即持后者。任一锁被活跃写持有即 `stale_plan`；两锁内最终重读预期提交后
投影（generation+1、seed pending、其余闭包 stale、目标名零行）以及 active definition/live 面，任何漂移同样回滚。
此后不再写 DB，COMMIT 是唯一后续动作。锁前已提交写入由最终重读发现，活跃写使 try 失败，最终锁后的写入只能
在 COMMIT 后合法登记。锁序为 job-mutation → artifact-manifest → implementation-publication；普通 rerun 和默认
读取不加新锁，失败时释放全部锁并恢复 staged 文件。

写面仍是既有 `mark_nodes_for_rerun_in_transaction` / `retire_artifact_rows_by_name` / staged
rollback / guarded object cleanup，没有新增裸 DELETE 或独立对象回传协议；普通 rerun 不携带计划守卫，行为不变。

首个 stale-plan、健康门或 rerun 失败即停止后续 job。报告逐项区分 `applied`、`not_applied` 与
`not_attempted`，如实保留此前独立提交，不宣称批次原子。`applied` 仅表示 rerun 突变已提交、生产者已回到
调度面，不表示新产物已执行完成。公告板在当前进程立即撤下，Host worker 下一轮 poll 也会随旧行退役和生产者
在途而撤公告；现有 wakeup 通知缺失或回调失败时，poll/backoff 仍会发现 pending 生产者。

计划不采集墙钟时间，条目排序固定；`plan_sha256` 是移除该字段后 canonical JSON 的 sha256。Quality Impact：
无 schema/API/auth/UI 变化，无新执行写面；隔离 Postgres/fake S3 覆盖逐钉竞态、reconciler、active lease、
普通 rerun 竞争、raw/gzip、legacy/.v、dry-run 零写、CLI 端到端恢复与首错停止，见
`tests/services/test_artifact_dangling_{plan,probe,recovery,recovery_races}.py` 和 CLI 测试。真实生产 apply
仍需单独授权的阈值校准与维护窗，不由开发测试替代。

### 4.7 材料 TTL

实例设置 `materials_ttl_days`（默认 0 关闭）→ complete 写 `materials.expires_at` → sweeper 到期
翻 `expired`、job/bundle 引用为 0、无活跃派生源且过 grace 才物理删除；先提交删行，再在事务外删对象，
对象删除失败留下孤儿供 DB 感知 GC 回收（运维细节见
[materials-storage-deployment.md](../materials-storage-deployment.md)）。

### 4.8 注册式对象引用根与删除安全（#1695/#1696/#1697，schema v124/v125/v126）

`server/app/jobs/queries/object_reference_roots.py` 的 `OBJECT_REFERENCE_ROOTS` 是扫描、直接删除前
fresh revalidate 与逐根 mutation 共用的唯一注册表。本阶段不做统一引用表迁移；新增根必须同批登记
状态矩阵、索引/EXPLAIN 和删除族测试。`ObjectReferenceRoots` 只接收候选批，service 不另写 SQL。

| 根 | 生命周期与精确状态 | 释放时机 |
| --- | --- | --- |
| `job_artifacts.storage_key` | 永久，清单行存在期间 | 清单行退役/级联删除 |
| `materials.storage_key` | 永久，`uploading/ready/failed/expired` 行均计入 | owner 删除/TTL 删行；删除探针只排除本行 id |
| `release_package_items.storage_key` | 永久，包自有 raw snapshot 且 `object_released_at IS NULL` | v127 源包 tombstone 释放；历史行保留 |
| `package_share_items.target_storage_key` | 永久，item=`ready/reused` 且 `target_released_at IS NULL`；普通 material owner delete 忽略同 ID receipt | v127 对应 target generation 完成释放；释放探针另用显式 other-Share 检查保护其他 Share/generation |
| `shared_resource_files.storage_key` | 永久，资源自有对象 | 现行 v1 不做物理版本删除 |
| release `source_storage_key` | 临时：package=`queued/building` 且 item=`pending` | snapshot ready，或 package/item failed/cancelled；package ready 后不再读源 |
| shared `source_storage_key` | 临时：version=`copying` | ready/failed；已发布版本只读自有对象 |
| package-share `source_storage_key` | 临时：share=`copying` 且 item generation 是当前 share generation | ready/failed 或代次退役；历史 generation 不留根 |
| 当前远端/本地 lease staging | 临时：lease=`active`，精确匹配 workspace/job/lease_id；过期但尚未 sweeper 翻转仍保守保留 | released/expired；旧 lease 关闭后其 per-lease staging 不再保留 |
| legacy 远端 execution staging | 临时：request=`queued/claimed/reporting`，精确匹配 workspace/job/execution_id，仅用于在途 drain | done/cancelled 后释放 request root |
| `node_memo_object_refs.active_storage_key` | 持久：entry=`active` 且 ref `released_at IS NULL`；引用源 job 的一次性 `.v` 对象 | entry 失效/淘汰时同事务释放 ref，不直接删源字节 |

删除族统一收口如下。派生源只造成延迟删除，不阻断 Job/包业务删除；反查失败一律扣下物理删除。

| 删除面 | 现行判定 |
| --- | --- |
| rerun/supersede | `artifact-authority` 锁内先查本 Job live manifest，再查全部注册根；派生源仍存在则跳过该 key |
| Job 删除 | jobs/清单级联提交后，fresh roots 过滤对象清理；pending release 源延迟到临时根释放后回收 |
| 材料 delete | 行锁事务内排除 owner 自身 material id 后查根；copying shared 源抛 `MaterialInUseError`，ready/failed 后恢复删除 |
| 材料 TTL | 同一事务、同一探针；copying 源跳过本轮，临时根释放后下轮恢复既有删行→删对象顺序 |
| release package tombstone/target delete | v127 按 key fresh 复核 target generation、job/run pins、Share、bundle、shared copying 与全部注册根，只释放 owner 引用；不删对象字节 |
| release package 构建失败清理 | 只 fresh 复核临时派生根，owner 的永久 target 不阻断自身清理；copying Share 的 snapshot 延迟，失败 compensation 保持原协议 |
| S3 扫描/apply | 每 1000 个候选定向查根；apply 每批强制 fresh revalidate，缺失反查整批扣下，文法/年龄/rollback 门禁仍在删除动作复核 |

最终反查到物理删除之间由引用创建协议封口，而不是假设“再查一次”足够：release intake 已在有序
job-mutation 锁内冻结源；Shared Resource intent 在同一事务对源 material/bundle 成员取 `FOR KEY SHARE`
并逐项复核冻结快照，删除先提交则 intent 失败，intent 先提交则删除看到 copying 根；Package Share claim
对 ready 源包取 `FOR SHARE`，包删除先提交则 claim 失败，claim 先提交则包对象清理看到 copying 根。
staging execution/lease id 单次使用，不会在无根后复用旧 key。memo 创建在同一事务对 source job、
completed run 与当前清单行取 `FOR SHARE`，复核 execution generation、`.v` key、size/hash 后才写
entry+refs；source delete/supersede 先提交则创建失败，创建先提交则清理看到 memo root。

正常 staging finish、rollback 正常结局与失败构建 compensation 仍清理由自己拥有的目标，不经过全局保护
一刀切。`/.rollback/` 恢复备份永不进 GC 删除批；legacy 固定 authority key、旧文法材料只报告不删除。

DB 侧不再物化全量根集合，单次 probe 的输入、输出行与 staging id 集合均为 O(候选批大小)。v124 为
job/material/shared target、shared/package-share source 建普通 key 索引，为 pending release source 建部分
索引；request/lease 走主键；v126 为未释放 memo refs 的 `storage_key` 建部分索引；v127 为未释放
release/Share target 与按 key 的释放回执建索引，`EXPLAIN` 对每个适配器的真实 1000-key 批量 SQL 验证无全表顺序扫描。手动 CLI 的
dry-run 报告不是常驻 sweeper，也不作为跨轮删除授权；自动保留期 sweeper 属于 #1692，不在本阶段。

#### 4.8.1 有界 dry-run/apply CLI（#1696 P3）

`scripts/gc-s3-jobs.py` 的两种模式都经 `s3_gc_runner.run_gc` 独立流式扫描当前 bucket；apply 不读取 dry-run
报告，JSONL 也只有输出方向。S3 LIST、候选 roots probe 和 DeleteObjects 每页/批均最多 1000，可用
`--page-size` / `--delete-batch-size` 调小。内存只保留当前页、当前删除批、固定 lane/reason 计数和每个
格子 8 个 16 hex key 指纹示例（API 可调，硬上限 100），不物化全量对象、roots set 或候选清单。候选 SQL 继续复用 v124 的
逐根索引与 EXPLAIN 证据。

默认 dry-run 不调用 DeleteObject，只按 lane/reason 报告对象数与估算 S3 字节；`deleted` 也只是 S3 逻辑
删除结果，二者都不表示 SeaweedFS volume、容器虚拟磁盘或宿主机空间已经回收。`--apply` 还必须让
本次调用进程环境中的 `AGENT_LEGION_S3_GC_CONFIRM` 精确等于当前 bucket（`.env` 自动载入值不算确认），否则在 LIST/DB/S3 客户端动作前退出 2。authority 删除批还需取得对应 `artifact-authority` 锁，争用只记 `guard_deferred`，不删除。

删除安全按三个交错点验收：扫描后新增的永久/派生/活跃 staging 根由当前批 fresh revalidate 救下；
revalidate→delete 之间，authority 由 direct write 与 GC 共享的 `artifact-authority:<key>` 批锁封闭
（分别覆盖 PUT→登记与 fresh revalidate→DeleteObjects，争用 key 仅 defer），fresh roots probe 复用 guard
连接，pool size 1 不嵌套取连；派生源由 §4.8 的源行锁、
不可复用 material/package key 与单次使用 staging execution/lease 身份封闭合法引用创建窗口。删除动作
本身再次核验文法与当时 cutoff，随后才执行批删。
派生源与活跃 staging 的判定始终来自 fresh roots，不信任扫描缓存。revalidate 失败不删当前批，S3 逐键
错误不影响同批其他 key 的结果记录，失败对象留给下一次独立扫描；存在逐键错误时 CLI 退出 1。

可选 `--jsonl PATH` 逐条写 scan/apply 决策、per-key 错误与最终 summary，先写同目录私有临时文件，完整
结束后 `os.replace` 原子发布，扫描异常不留下半成品正式报告。该文件包含完整对象 key，只能留在受控本地；
常规输出与日志不含完整 key、签名 URL、DB/异常详情，只含数量、错误类型和截断 SHA256 指纹。报告文件
不能在后续 apply 中作为输入或授权。此工具不启动 #1692 自动 sweeper，也不修改 bucket lifecycle、运行
vacuum/compact/fstrim 或执行生产维护。

#### Quality Impact

- `tests/db/object_reference_roots/test_state_matrix.py`：全部状态、精确 staging 身份、owner 排除和逐根移除
  mutation；每个被移除的根恰好失去自己的引用。
- `tests/services/test_object_reference_{delete_surfaces,races}.py`：全部直接删除族、根释放后恢复、owner
  cleanup，以及源行锁两侧的真实 PostgreSQL 阻塞/重读竞态。
- `tests/db/object_reference_roots/test_{object_reference_root_migration,explain}.py` 与 `tests/db/test_schema_upgrade_parity.py`：
  fresh/v126→v127 catalog parity、迁移幂等和逐根 1000-key `EXPLAIN`。
- `tests/db/node_memo/`：memo 迁移回滚、多来源/跨 workspace、schema 约束、source delete/supersede
  竞态与根状态；`tests/services/test_object_reference_delete_surfaces.py` 证明 memo root 救下 fresh
  revalidate，淘汰后同一 bounded GC 才删除对象。
- `tests/services/test_s3_gc_runner.py` 与 `tests/scripts/test_gc_s3_jobs.py`：dry-run 零删除、独立 apply
  重扫、页/批/示例有界、环境确认、删除时文法/cutoff mutation、原子 JSONL、逐键错误与日志脱敏。
- `tests/services/test_s3_gc_runner_postgres.py` 与 `test_object_reference_delete_surfaces.py`：真实 PostgreSQL
  下全 roots 保护、临时根释放后回收、扫描后新增 release/活跃 staging 根的 fresh revalidate 竞态；
  `test_s3_gc_authority_races.py` 以双端 backend pid 阻塞证据覆盖 direct writer 持锁→GC defer、GC 持锁
  删除→direct PUT 等待后安全重建两个方向；pool size 1 连续批次复用 guard 连接、零 PoolTimeout，fresh
  probe 失败仍零删除。
  `test_state_matrix.py` 继续逐格覆盖全状态并逐根移除 mutation，`test_explain.py` 固定真实 1000-key 计划。
  `tests/services/package_lifecycle/` 与 `tests/routes/package_shares/test_package_physical_lifecycle_api.py`
  覆盖源 tombstone、目标零引用/多引用、run-only pins、新旧 generation、崩溃恢复、跨 workspace 与真实回执。
  高风险清理由 fresh reviewer 独立对抗复验。

### 4.9 节点结果 memo P1a（#1697）

显式 `memoize: true` 的非分片 code 节点在真实执行成功后可写入精确 memo。指纹 v2 绑定 workspace/node、
capability、不可变 `code_hash`、**保序的** input/output 声明、不可变输入 refs 与解压后 SHA-256、有效配置及
公开连接身份；canonical JSON 键排序、数组顺序、浮点与空值语义稳定，只有 `timeout_seconds` 不入键。
审计 v2 显式携带 `identity_provenance=versioned_resolver_v2`；v1 frozen supported audit 一律禁止续写，
v2 secret marker 必须绑定 canonical lowercase UUID revision。per-pass 缓存键绑定完整冻结节点、canonical
config_schema 与 effective_config。执行可见的 unknown config 与无可信 versioned connection 的 caller
`connection_config` 均 fail-closed 为零 memo、真实执行继续；builder 后内部 connection 注入不得进入公开身份。
一次版本化解析同时提供执行明文、workspace/instance revision 和公开 connection identity；本地 per-pass
缓存物化执行值与 memo audit、每次附加当次 snapshot_json，远端 single/batch claim 以 memory-only prepared
交给 response，response 不再读最新值；首次 timeout value/source 不会复用到后续 run。
`node_runs.config_snapshot_json` 只保存安全 `_node_memo` 审计，secret 仅包含 `secret_ref + revision UUID`，
不保存明文/ciphertext/短效 token。prepared token 直接由 prepared adapter 隔离取得，不读取或回写
key-only 共享 `connection_tokens` cache，普通 token cache 路径保持原语义。

本地输入以一次性 copy+hash 写入私有不可变目录，沙箱与上传实际读取该目录，成功输出经既有 staged moves
回写原 job_dir；finish 只使用这批 refs，绝不重读漂移原路径或最新 secret revision。支持判定按函数作用域和
单次赋值流采用保守 construction allowlist：仅列出的纯计算、声明 IO 和已入键配置可放行，未列出的导入、
调用、属性、OS/文件/Path 构造均拒绝；重绑定、跨函数同名/证明继承、动态或复杂绑定一律 unsupported。
`service_config` 只接受恰好一个字面量且已入键的 section 参数。配置容器不可整体返回或序列化，只允许
字面量非 timeout 键投影，所有可观察 `timeout_seconds` 的构造均拒绝。JSON 只允许签名可证明的无 callback
dumps/loads 与无 hook Encoder，default/cls/object_hook/parse_* 等均拒绝。`sorted`/`min`/`max` 的 key 仅接受
缺省/None/经当前词法作用域证明未遮蔽的内建 `len`，其他回调无法证明即拒绝；`re.sub*` 仅接受字面量 repl，filter/map/reduce/lambda fail-closed。
所有普通 pure-builtin 调用也要求相同的词法内建身份。配置派生值统一保留 ROOT + 完整字面量 KEY PATH，
任意 `.get`/下标混合链及 `.get` 字面量默认值都不会重置 origin；普通业务配置仅接受单层非 timeout 投影，
连接配置仅接受精确两项路径上的已入键公开字符串字段，动态键及更深投影 fail-closed。
acquired token、secret/session/credential、client_params/nonce 与其他复合或未知键、mapping 整体、别名与
动态/展开访问均拒绝，明文 token 不进入 fingerprint、DB、audit 或日志。端点/应用标识必须是实际字符串，
复合值在 prepared audit 与 finish 统一为 non_scalar_public_config；公开值 origin 随别名传播，二次嵌套与
dict/items/json/迭代均拒绝。认证前 public identity 递归规范化并深拷贝给 runtime/audit，adapter 另获独立副本；
运行时键序与 canonical 指纹一致。目标外部计算另需显式
`memoize_external_compute: true`，还须在当前函数赋值流中静态证明 endpoint、payload 与幂等效果；动态 URL、
未知 payload、urlopen 和其他 mutation/未知构造仍 unsupported。
quality replay、Agent、分片、RMW、material/shared_resources、零输出和未计入上下文/非确定性形态一律
fail-closed。

只有 completed、输出校验完成、声明输出被精确证明且全部一次性 `.v` authority rows/size/hash 就绪并属于
当前 node run 启动后的写入时，`finish_lease` 才在同一 job-mutation 事务内复用
`create_node_memo_entry_tx` 写 entry+refs；失败、取消、
超时、stale generation、输出校验失败、authority 不完整与 pending spool 不写。store 由独立 savepoint 隔离，
异常不留下半条 entry/ref，也不翻转成功节点。active refs 就是 §4.8 的持久根，来源 rerun/supersede/job delete
与 S3 GC 的 fresh revalidate 都会保护对象；entry 失效/淘汰只释放 refs，物理字节仍由既有有界 GC 回收。

本切片只提供确定 miss/defer 判定和事件元数据，不实现 cache hit、产物恢复、Worker/沙箱跳过、force、
缓存管理 API/UI、历史 backfill 或自动保留期 sweeper。完整指纹/事务协议与测试矩阵见
[execution-generation.md §2.12](execution-generation.md)。

### 4.9.1 精确命中与来源保护（#1697 P1b）

P1b 在 local/Worker-eligible 调度前以相同 frozen fingerprint 查找 active entry。只有空候选集是确定 miss；DB/S3
未知、entry/ref 不完整、源读取/复制/hash 失败或完成结果不确定都 defer，绝不自动执行。命中要求完整 entry+unreleased
refs；它们就是来源 authority，来源 Job 删除后仍由 §4.8 roots 保护。raw/gzip 均流式验证，gzip 同时证明 stored bytes 与
uncompressed content hash。现有 `copy_objects_verified` 把源 ETag 条件复制到目标 Job 新的一次性 `.v` key，并对目标做
HEAD + 条件 GET + size/SHA-256 复核；失败只补偿本次目标，不跨 Job 共用可变 row/key。

所有复制先于目标事务并保留目标 ETag。发布按 `code-pool → artifact-authority → job-mutation` 锁序在锁内重新 HEAD 复核 size+ETag，GC 先删则拒绝发布，writer 先锁则 GC deferred。目标 claim、全部 manifest rows 和 node finish 在同一事务内经 `claim_lease`、
`register_rows_guarded`、`finish_lease` 完成，任何错误/代次闸拒整体回滚，不留下半命中；publication 后仅在完整 committed manifest+provenance 匹配时记 hit，明确 complete_memo_hit=False 才允许 superseded 补偿，其余 generic 结果统一 publication_unknown、cleanup_allowed=False；pre-claim 明确拒绝另有补偿通道，不把零行探针当回滚证明。安全 `_node_memo.reuse` 审计保存来源
Job/node_run/fingerprint 与零执行标志，命中 finish 不再新增 entry。后端 force rerun 只标记实际重置闭包，真实终态或普通 reset 才清除标记，技术 requeue/spool 保留；成功仅新增同 frozen
fingerprint 的来源，失败/取消/超时/pending spool 保留旧 entry/ref；run 身份检查先于 force 提前返回，quality replay 及畸形/non-object pins 即使 force 也完全绕过，missing run 在任何执行前 defer 且零 Worker/沙箱/token/cache mutation。无历史 backfill、缓存管理/LRU 或新增回传协议。完整故障矩阵见 [execution-generation.md §2.13](execution-generation.md)。

### 4.9.2 生产 UI/API 与操作历史（#1697，schema v129）

single/batch/failure-category rerun 接受可选 `force_recompute`（省略或 null 均为 false），202 的冻结参数与同步路径使用相同服务闭包。`NodeRunResponse.memo_reuse` 由既有 secret-safe reuse reader 白名单投影命中来源与零执行事实，不输出 `config_snapshot_json`；`JobNodeResponse.memoize` 只表示可考虑的 code opt-in 声明，运行支持判定仍 fail-closed。

`node_memo_events` 以复合 ownership + 当前 generation 记录 miss/defer/publication_unknown/store-failure 操作历史。pre-dispatch defer 无需 node_run；同一事件聚合发生次数和首末时间，每节点只读当前代次最新一条。独立写入失败保持原执行路径，store-failure 的事件 savepoint 不影响真实节点完成。UI 以来源纯文本展示跨 Job/已删除历史，分别呈现 miss、defer、publication ambiguity 和 store-failure，不推断缓存刷新成功或持久 defer 状态。缓存管理、LRU、Agent 与音频语义界面仍不在范围内。

### 4.10 发布包物理生命周期（#1664，schema v127）

源包 `DELETE` 不再级联删除不可变包历史。`workspace_packages.tombstoned_at` 隐藏普通读取并拒绝新 Share
和新 run accept，既有 ready receipt、已接受 copying Share、历史 job 与 quality replay 保持原语义；
`release_package_items.object_released_at` 只关闭包自有 snapshot 根。queued/building 包在 tombstone 时
取消 build ownership，后续 claim/heartbeat/finalize/失败补偿不得复活发布。

target editor 通过 `POST .../share-targets/{target}/delete-operations` 绑定 `expected_generation` 与
幂等键。第一段事务锁定 target、备齐全部 key 后统一推进到 `deleted` 的新 generation，并写入
`package_lifecycle_operations` 与 `package_lifecycle_object_releases`；显式新 Share 可在之后以更高
generation 重新授权，旧删除仍只处理原 generation。源包与目标回执都有独立 GET，可从持久状态重读，
DTO 只暴露 key 的 SHA-256，不暴露 storage key。

释放按 key 串行且可重试：先复核 operation/target/source 身份与 generation，再处理 target 的 bundle、
Share item 根和本 target 拥有的 material。任何 job `input_json`、run 的 `frozen_pins_json.package_shares`、
其他 Share/generation、copying Shared Resource 或注册根仍命中时保持 pending；只有本 target 创建且已
零引用的 material 行才删除，reused/外部 owner 只释放本 target 的引用。每 key 事务失败记录真实 failed
状态与错误，崩溃留下 pending；重试推进本 operation 及同 key 的其他 operation，计数始终由持久行计算。
此协议不执行对象存储 I/O、生产 GC 或保留期 sweeper，零引用字节交给 §4.8 的有界 GC。

## 5. Connector

connector 不是独立实体类型：连接配置 = `external_connections` 条目（endpoint + 凭据入实例
vault，SECURITY-EXTERNAL-CONNECTION-001），ref 的 `connection_key` 直接引用；解析逻辑 =
workflow 首节点的节点代码（`ctx.service_config(key)` + `workspace_libs/http_client.py`），随
node_code 发布流版本化。用户提交条目时不选 connector。

## 6. 未实施 / 残余面

- 场景 A 本地路径输入、场景 C 服务器侧素材库原地引用、大文件 multipart 与签名级 size 约束。
- workflow 输入契约里的文件类型白名单与 ref 绑定连接 key；`external_connections.direction`
  （source/sink）字段与服务端方向校验（原 CONNECT-DIRECTION-001 候选，未注册）。
- connector 实体化（`versioned_entities` 第三种实体类型），等第二个真实复用者出现再做。
- 需求文本 + 附件合成一个 bundle 条目；异步建 job 的进度与结果分布可见性（方案待讨论）。
- 打包重设计与出站回传见 Issue #120。

## 7. 测试锚点

`tests/services/`（RunService、材料 dedup、text 条目批次事务、`test_artifact_direct_url_pinning.py`）、
`tests/routes/`（条目 API、上传协议、`test_runs_client_token_api.py`）、`tests/executors/`（物化缓存
与沙箱 allow-read）。


## 8. 宿主存储观测与条件式准入（#1696 P1/P2）

### 8.1 边界与数据流

P1 提供宿主真实可用空间、Docker Desktop 虚拟磁盘物理分配和对象存储卷的只读观测；P2
只在显式配置水位后，用同一宿主样本暂停新高存储工作。默认配置不读取准入样本、不改变
既有领取行为。数据流为：

1. `scripts/remote/host_storage_metrics.py` 在 macOS Docker Desktop 宿主机上只读
   `statvfs` 与 `Docker.raw` 的 `lstat`，按 `st_blocks * 512` 计算物理分配字节；
2. agent 用封闭 JSON schema 原子写唯一一份样本，Compose 只把样本目录只读挂载进
   Host，不挂载整个宿主 home；Worker 默认读取 `work_root/host-metrics/sample.json`；
3. `StorageMetricsService` 仅在 Compose 声明容器运行时后采 Host 容器 `statvfs`，并读取
   SeaweedFS master `GET /vol/status`，按当前 bucket 过滤卷并去除拓扑名称；
4. admin-only `GET /api/ops/storage` 经 allowlist response model 返回汇总，并调用实际准入使用的
   同一 per-data_dir `HostStorageBackpressure` 实例；
5. 显式配置 warning/hard/resume 后，`HostStorageBackpressure` 统一守住 remote broker
   单条/批量 claim 与本地 code pool，Worker 的宿主/spool 合成门在 `drain_budget` 前压零
   新 claim 预算和 declared capacity。remote 返回可重试 `503 storage_backpressure`，本地
   lease 保持 queued。

该观测/准入链路不执行 Docker CLI、vacuum、compact、fstrim 或对象删除，也不改变保留策略。
在途执行、heartbeat、finish/result、既有上传和恢复补传不经过准入 guard；`claim_enabled`
不是存储开关。容器内 `df` 只保留既有 spool 辅助语义，永远不能替代宿主样本。

### 8.2 适用环境矩阵

| 部署形态 / 样本序列 | 宿主 / Docker.raw | 容器对照值 | SeaweedFS 卷 | 默认观测 | 显式阈值后的准入 |
|---|---|---|---|---|---|
| 本地对象存储 + 已识别 Docker Desktop 新鲜样本 | 原生样本 | Compose Host 有；原生 Host `null` | SeaweedFS 时有 | 水位状态机 | hard 暂停；resume 恢复 |
| 本地 + `HOST_STORAGE_PROFILE=off` 或启动即非 Docker `unsupported` | `null` | 同上 | 同上 | `not_applicable` | 不适用 |
| 本地 + 样本缺失或无法识别（`auto`） | `null` | 同上 | 同上 | `unknown` | fail-closed |
| 显式 `docker-desktop` 但样本缺失/失败 | `null` | 同上 | 同上 | `unavailable` | fail-closed |
| 已识别 Docker Desktop 后退化为 `unsupported` | `null` | 同上 | 同上 | `unavailable` + collector 不健康 + 告警 | 保持阻断，fresh resume 才放行 |
| 外部 SeaweedFS（显式 master URL） | `null` | `null` | 有 | `not_applicable` | 不适用 |
| 其他外部 S3 / AWS S3 | `null` | `null` | `null` | `not_applicable`，`collector_up=null` | 不适用 |
| 未配置 bucket | `null` | `null` | `null` | `not_applicable` | 不适用 |

外部 S3 即使碰巧存在本机 Docker 样本，也不会把该样本归因给远端对象存储。只有明确本地
endpoint 才允许 Host 宿主归因。Worker 的本机 spool/宿主保护不推断远端对象存储归属；不需要
该保护的部署必须显式使用 `HOST_STORAGE_PROFILE=off`。

### 8.3 样本身份、健康与水位语义

- agent 采样失败会写 `collector_up=false` 且所有宿主指标为 `null`；写进程消失则保留的
  最后样本按 `sampled_at` 逐渐过期。失败样本不得携带上一轮的旧字节充当新读数。
- `sample_age_seconds >= AGENT_LEGION_STORAGE_SAMPLE_STALE_AFTER_SECONDS` 即 stale，
  等号也算过期；未来时间戳同样不作为新鲜样本。stale 响应可保留最后样本字节供诊断，
  但不根据旧值进入 warning/hard。
- 每份语法有效且已识别的 Docker Desktop 样本都会 arm 宿主身份，与 fresh、`collector_up`
  或指标是否齐全无关。指标缺失不抹掉身份，但 `metrics_complete=false` 时按 `unavailable`
  处理，不能用部分字节判定水位。因此 healthy/stale/down/future/incomplete-metric →
  `unsupported` 都不能回到 `not_applicable`；准入继续阻断并锁存 resume 恢复条件，ops 同步展示 `unavailable`、
  `collector_up=false`、`host_collector_up=false` 和 `host_collector_unavailable` 告警。
- ops 观测读取也推进实际准入的同一滞回实例，而不是另建只读状态机：`observe` 在同一锁内读取
  当前样本并分类，原子返回匹配的 reading/decision，不接收外部 supplied reading，因此延迟的旧
  高水位不能覆盖后续 hard。无论先 claim 还是先 GET，首份 50 都进入 hard，120 仍保持 hard，
  达到 150 才恢复。只有 SeaweedFS HTTP 采集结果按 TTL 缓存；guard 判定、宿主样本与容器对照
  每次都重新读取，避免缓存掩盖恢复或退化。
- warning/hard/resume 三项 env 必须同时配置且满足 `hard < warning <= resume`，全部留空
  表示 normal 观察且不启用硬门。`available <= hard` 为 hard，`available <= warning` 至少
  为 warning。hard 未达到 resume 前保持；达到 resume（含等号）退出。若
  `resume == warning`，等号处转为 warning 而不是 normal；normal 要求 `available > warning`。
- stale/unavailable 不抹掉内部水位滞回历史；身份退化后，即使退化前不是 hard，也只有
  符合原 resume 水位的新鲜恢复样本才能重新放行。启动即为 `unsupported` 的非 Docker
  部署不伪造这段身份历史。
- `collector_up` 是所有适用采集源健康且新鲜的合取；各源另有
  `host_collector_up/container_collector_up/seaweedfs_collector_up`。完全没有适用源时为
  `null`，不伪造健康或故障。
- Worker 启动 `clean_work_root` 与周期 `sweep_stale_executions` 都保留 `host-metrics/`
  及其必要父目录；真实原子写临时文件与 `sample.json` 不与清理竞争。该豁免不改变
  execution-dir、pending-upload、materials cache 或 symlink 清理规则。

### 8.4 公共输出与安全

宿主完整路径、Docker 设置、master URL、S3 endpoint、bucket、凭据、签名 URL、异常文本和
SeaweedFS 拓扑名称都不进入样本、API 或日志。卷输出仅含 `volume_id/replica/size_bytes/
deleted_bytes/compact_revision`；副本分别报告，不把多副本物理字节求和成逻辑垃圾。

master URL 只接受无 userinfo/query/fragment 的 HTTP(S) 根地址；响应读取有时间和字节
上限，JSON 结构或任一目标卷指标非法时整份卷样本失败，不返回看似有效的部分值。API 由
`require_admin` 鉴权，响应模型做最后一层字段 allowlist。`503` 背压响应只暴露
`storage_backpressure` 与 `Retry-After`，不暴露样本路径或原始异常。

### 8.5 Quality Impact

测试锚点包括 `tests/services/test_host_storage_metrics.py`（原生采样与样本 schema）、
`tests/services/test_ops_storage_metrics.py`（ops snapshot 序列）、
`tests/services/test_storage_backpressure.py`（Host 准入）、
`tests/workers/test_worker_storage_backpressure.py`（Worker 准入与真实清理）、
`tests/routes/test_agent_worker_batch_claim.py`（remote/local PostgreSQL 双入口及在途完成）、
`tests/routes/test_ops_storage.py`（权限与公共契约）和
`tests/workers/test_agent_worker_client_protocol.py`（可重试 503 分类）。

覆盖宿主低容器高、上述适用环境矩阵、warning/hard/resume/stale 等号、恢复抖动、
healthy/stale/down/future/incomplete-metric → `unsupported` → 149 仍阻断 → 150 恢复、
claim-first/ops-first 的 50 → 120 → 150 状态一致性、延迟 GET 不倒退新 hard 的受控并发、ops 退级告警、
启动/超龄/原子写入清理竞争、并发 remote/local claim、零预算无 HTTP claim，以及
heartbeat/finish/upload 继续。故障注入与人工 mutation 必须证明：去掉身份 armed、去掉任一
清理豁免、移除 ops 退级告警或破坏阈值等号都会让对应测试失败；只跑绿不作为高风险面
验收。P1/P2 不改数据库、执行写面、前端 UI 或手写 transport 类型，不执行生产维护。

## 9. 单卷 vacuum 维护工具（#1696 P4）

### 9.1 支持形态与目标身份

`scripts/remote/seaweedfs_volume_vacuum.py` 是独立维护 CLI，不注册常驻任务，也不接 Worker/Host
调度。当前支持形态刻意限定为 macOS Docker Desktop 中的本地 all-in-one SeaweedFS 4.45：目标在
master 上只有一个位置，collection 与配置的 S3 bucket 完全相同，`.dat/.idx` 同在该容器的 `/data`
（或显式 `--data-dir`）目录，且有新鲜 P1 原生宿主样本。master:9333 与 S3:8333 必须是 loopback HTTP，
并经只读 `docker port` 证明实际连接 IP 与目标容器发布 IP 一致，端口相同不再作为充分条件。
`localhost` 若解析为双栈，只有两个候选都由该容器明确发布才接受；仅单栈发布时要求改用对应字面量
`127.0.0.1` 或 `[::1]`。`0.0.0.0/::` 通配发布、DNS 失败、非 loopback 结果和任何歧义都 fail-closed，
不推断另一个本地实例也属于目标。同一 ID 出现在多个节点、
磁盘或 collection、远端分层卷、缺失指标及任何不能唯一解析的目标都 fail-closed；不会把单 ID 请求扩成
副本组操作。

每次 preflight 都从指定 master 根地址的只读 `GET /vol/status` 重新读取 collection、volume ID、
node、`DiskType/DiskId`、实际 `Size`、`DeletedByteCount`、`CompactRevision` 和只读/分层标志。
工具没有 `/vol/vacuum` 调用，也不接受逗号分隔或多个 `--volume-id`。P1 的公共指标投影继续保持脱敏；
维护 JSON 是留在受控终端的目标复核证据，包含明确 master/node/disk 身份但不包含凭据、签名 URL、
宿主完整路径或 shell 原始输出。

### 9.2 双向容量预算与默认零写 preflight

master 的 `Size` 是心跳上报的实际 `.dat` 字节，volume server `/status` 的逻辑 `ContentSize` 不能替代它，
而 master 不报告 `.idx` 字节。因此 CLI 另经固定参数的容器 `stat` 读取目标实际 `.dat/.idx`、
`statvfs` 可用块和 `.cpd/.cpx/.cpc/.cpldb` 临时状态。预算固定为：

```
required_free = actual_dat_bytes + actual_idx_bytes + inflight_growth_allowance + safety_reserve
```

增长余量必须显式给出且非负，安全余量必须显式给出且为正；`DeletedByteCount` 只显示为垃圾估算，
既不减少预算，也不证明可回收量。VM `/data` 与新鲜宿主 APFS 可用字节都必须大于或等于预算。任一侧
缺失、样本失败/未来/过期、已有 vacuum 临时文件或空间不足都拒绝；宿主不足时即使 VM 读数充足也不放行。
CLI、Docker 适配器和 core 构造器分别对全部浮点超时做 `math.isfinite` 与范围校验，NaN/Inf 在任何
读取或副作用前失败，post-revalidation 不允许形成无界 deadline。

默认模式只执行上述 docker port/master/stat/statvfs/宿主样本读取，不创建维护锁文件、不写 S3 canary、不取
SeaweedFS lock，也不运行 vacuum。apply 在创建宿主锁文件前还先独立通过一次同样的 preflight，因而
配置或容量拒绝没有 S3、weed 或锁文件副作用。每次 apply 都重新采集证据，旧 JSON 输出不是授权输入。

### 9.3 显式 apply、外部串行与结果证据

apply 要求本次调用进程环境中的三个值分别精确匹配命令行目标，`.env` 后载入值不算确认：

- `AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_ENVIRONMENT`
- `AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_BUCKET`
- `AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_VOLUME_ID`

通过后使用宿主 `flock(LOCK_EX|LOCK_NB)` 对 `--lock-file` 全局串行，争用在 canary/shell 前失败；同一
实例的维护者必须使用同一锁文件路径。锁内再次 preflight，执行唯一且 create-only 的随机 S3 canary
PUT→GET 逐字节复核→DELETE；只有 PUT 明确返回成功才取得本次创建的清理所有权，PreconditionFailed
或 ack 不明时保留对象且不调用 DELETE。随后第三次 preflight 复核目标身份与 `CompactRevision` 未变并重新预算。
并发写造成的 `Size/DeletedByteCount` 变化不清零、不回填，而是以新实际文件字节重新计算预算。

vacuum 只在同一个 `weed shell` 会话中执行 `lock` → 单 ID
`volume.vacuum -collection=<bucket> -volumeId=<id> -garbageThreshold=0` → `unlock`。固定零阈值表示
这次显式请求必须真正重写一次，避免低垃圾估算被静默跳过；它不进入预算。进程崩溃时 SeaweedFS
管理锁依赖其租约过期恢复，工具不会用另一个无 token 会话强行 unlock，也不会自动重试 vacuum。

shell 返回后，无论成功或失败都继续采集目标、文件、宿主读数并跑独立 post-canary。master 心跳可能
落后于已提交文件交换，因此在 `--post-revalidation-seconds`（默认 30）有界窗口内等待 revision 信号，
不固定长睡，也不把第一次 stale 读数当成空操作。成功必须同时满足：shell 无错误迹象、身份不变、
`CompactRevision` 恰好增加 1、临时文件消失、post-canary 数据一致。
仅有退出码 0 不够；并发写导致的 Size/DeletedByteCount 合理变化本身不构成失败。任何一项缺失都返回
非零，先检查 master/临时文件和 S3，再由维护者决定恢复，不盲目重跑。报告中的前后宿主字节只作观测，
`host_apfs_reclaimed=not_evaluated`；vacuum 成功、垃圾估算下降或 VM `df` 增加都不证明 APFS 已回收。
P5 的 Docker.raw compact/fstrim/归还不在本工具内，首次生产维护窗口仍须单独授权。

### 9.4 Quality Impact

- `tests/services/test_seaweedfs_volume_preflight.py` 覆盖唯一身份、重复/多位置 ID、远端分层、DiskType
  falsey 畸形、实际 dat+idx 预算、VM/host 等号、双侧不足、未配置和已有临时状态；
  `test_seaweedfs_vacuum_apply.py` 覆盖 pre/post 身份、revision +2、post 临时文件残留、非有限 core 超时、
  并发写、单卷失败、零退出码空操作和 post-canary 失败。
- `tests/scripts/test_seaweedfs_volume_vacuum.py` 用真实 HTTP fake master 跑默认零写 CLI、精确三项确认、
  `.env` 非授权、外部锁争用、单 ID shell 序列与 canary 清理；master/S3 跨栈地址、IPv6 规范化、
  localhost 双栈、DNS 失败/歧义及 wildcard 发布均先于 master/canary 拒绝。NaN/Inf 与 30 天旧样本不能绕过，
  PUT PreconditionFailed/ack 不明保留预置或未确认对象。故障注入须证明 revision/VM 等号/post identity/post
  temp 等 guard 被破坏后测试确实失败。
- `scripts/e2e/seaweedfs_volume_vacuum.py` 只在随机命名、动态回环端口、独立目录的 SeaweedFS 4.45
  容器中构造 16 MiB 上限小卷，覆盖空间不足零 vacuum、已有 `.cpd` 拒绝后恢复、真实单 ID vacuum、
  原对象逐字节一致性；`seaweedfs_vacuum_overlap.py` 在 `.cpd` 出现前后夹住一次真实写请求，返回后
  `.cpd` 仍存在才记录 `vacuum_write_overlap=true`，否则验收失败。结束自动销毁；不接受现有容器或
  master，不在 CI 默认运行。
  高风险面另需 fresh 独立对抗 review。P4 不执行生产维护，也不执行 Docker.raw compact/fstrim。
