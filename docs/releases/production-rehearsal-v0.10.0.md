# v0.10.0 生产环境演练通用模板

状态：**通用模板**。本文只提供升级步骤、安全判据与空白记录，不是某一实例的执行安排或验收报告。维护者必须在受控的非 tracked 操作单中填写实际窗口、部署身份与执行记录；文中的 `<…>` 都必须由现场维护者替换或填写，空栏不得预先签成通过。

| 变量 | 现场填写内容与判据 |
| --- | --- |
| `WINDOW` | 经批准的维护窗口；具体时间只写入受控的非 tracked 操作单。 |
| `PROD_WORKTREE` | 目标生产 checkout 的绝对路径；命令执行前核对 `git rev-parse --show-toplevel`。 |
| `MACOS_USER` | 经批准的既有 macOS 用户；命令执行前以 `id -un` 核对。 |
| `DOCKER_CONTEXT` | 经批准的目标 Docker Desktop context；任何写操作前按 §1.0 通过 show 断言并显式 export，再复核 socket 与 `Docker.raw` 身份。 |
| `HOST` | 目标 Host 的 http(s) 地址，不含凭据、query token 或 presigned URL。 |
| `BK` / `EVIDENCE` | 本轮全新的备份目录与受控证据目录；均不提交仓库。 |

实际变量值、现场部署身份、维护时间与签字证据只留受控的非 tracked 操作单。目标组合为 Host `v0.10.0`、Worker `worker-v0.10.0`、velites `velites-v0.6.0`，目标数据库 schema 为 v129，Agent Worker 协议为 v10。权威依据是 [`shared/protocol.py`](../../shared/protocol.py)、[`server/app/db/schema.py`](../../server/app/db/schema.py) 以及下列现行 runbook：

- [备份与恢复 runbook](../backup-restore-runbook.md)：冷备份、恢复点校验、整体恢复与恢复后核对。
- [Host 与 Worker 部署](../agent-worker-deployment.md)：生产入口、Worker/velites 安置、claim 开关与版本核验。
- [`worker/host/client.py`](../../worker/host/client.py) 与 [Remote Execution Runbook §5](../remote-execution-runbook.md#5-workers)：协议 v10 的注册握手与本次 **Host first, Worker second** 顺序；目标发布须包含协议文档的同步修正。
- [材料存储部署与运维 §7–§9](../materials-storage-deployment.md#7-宿主水位观测与背压1696-p1p2)：宿主样本、P4 单卷 vacuum、P5 隔离 reclaim 的证据语义。
- [Docker Desktop for Mac FAQ](https://docs.docker.com/desktop/troubleshoot-and-support/faqs/macfaqs/#what-if-the-file-is-too-big)：`desktop-reclaim-space` 的官方入口与 `Docker.raw` 实际占用口径。

## 0. 范围、角色与硬停止条件

### 0.1 本次边界

- 在由 `<PROD_WORKTREE>`、`<MACOS_USER>` 和 `<DOCKER_CONTEXT>` 共同确认的生产实例中演练；不创建第二个 macOS 用户，不把隔离验收环境冒充生产，也不把生产冒充隔离验收。
- 功能 smoke 只覆盖健康/schema、memo 默认复用 miss→hit、force 真跑、对象存储故障后的 Worker spool 恢复、确认卡、Job 标签与发布包关键路径。
- transcribe、PCM 与 #1728 不在本次 smoke 范围；任何其他步骤成功都不得写成这些能力已验证。
- 存储维护需要维护者在 P4 apply 前、pin reclaim 前分别当场明确 GO。本文、代码合入、备份存在、P4 成功或此前的口头讨论都不构成预授权。
- 在 `<DOCKER_CONTEXT>` 指定的生产 Docker context 上**禁止**执行 `scripts/e2e/docker_desktop_reclaim.py --apply`。该 runner 要求 candidate/protected 隔离身份并创建隔离验收资源；本次是维护者授权的生产维护窗口，只能采用 §6 的人工单次 reclaim 流程。
- 不执行 `docker system prune`、`docker volume prune`、全量 `/vol/vacuum`、fstrim 命令行直写、自动重试或阈值放宽；不删除 Worker pending spool，不修改 bucket lifecycle，不做生产 GC。
- 本次记录只写 `Refs #1696`；即使生产维护证据完整，也不据此关闭 #1696，不宣称 P5 隔离环境验收完成。

### 0.2 现场角色

| 角色 | 职责 |
| --- | --- |
| `M` 维护者 | 唯一有权给出升级、P4 apply、生产 reclaim 的当场 GO/NO-GO；决定停止、恢复或回退。 |
| `H` Host 操作员 | 在 prod worktree 执行 Host、数据库与备份命令。 |
| `W` Worker 操作员 | 逐台升级 Worker、核验 velites/协议/身份、操作 claim。 |
| `O` smoke 操作员 | 只在专用 rehearsal Workspace/Job 上执行 UI smoke。 |
| `R` 记录员 | 保存脱敏命令、退出码、时间、版本、JSON、截图与哈希；逐项复核证据。 |
| `I` 独立复核人 | 在写操作前复读目标身份和阈值，在结束后独立检查证据；与本文评审分离。 |

一人可兼多个操作角色，但生产 reclaim 的 `M` 当场 GO 与 `I` 的目标复核必须分别留痕。所有证据放在受控的 `<EVIDENCE>` 目录，不提交仓库；不得记录 `.env`、vault key、token、cookie、presigned URL、完整 secret 配置或真实业务内容。文档不填写生产数据规模、真实宿主路径或停机窗口安排。

### 0.3 任一条件成立即 NO-GO/立即停止

- 目标 release/tag/镜像/velites 校验信息不全，目标代码不是经批准的同一个 tip，或适用 `quality-gate` 未通过。
- Host 0.10.0 尚未健康就有独立 v10 Worker 尝试注册；任一 Worker 版本/协议/velites/身份不符；发现未登记的 Worker 仍在线。
- 备份不可用、备份未完成、归档未完整校验、vault key 缺失或与实际来源不一致、恢复点交叉核对失败。
- 宿主或 Docker VM 空间不足，样本缺失/stale/来自未来，备份空间不足，或维护预算来源不明。
- `docker context show` 实际值与 `EXPECTED_DOCKER_CONTEXT` 不符，或 Docker context、socket、`Docker.raw`、SeaweedFS container、bucket/collection、volume ID/node/disk 身份不符或发生变化；单卷不是 master 上恰好一个位置。
- P4 preflight/apply、S3 canary、镜像 digest/platform/entrypoint 核验、raw identity 或任何后置证据失败。
- 需要第二次 reclaim、第二次故障注入、调低阈值、跳过检查或删除未知临时文件才能继续。

停止后保持 Workspace 暂停与全部 Worker claim 关闭；先保证对象存储可用，再由 `M` 选择恢复原服务或进入 §7 恢复流程。不得为了“完成手册”继续后续写操作。

## 1. GO-0：发布物、现场身份与专用 fixture 预检

### 1.0 Docker context 只读门禁（任何写操作之前）

先在每个将执行 Docker/Compose/MAKE 或任何写操作的 shell 运行以下检查；`docker context show` 与 `docker context inspect` 均为只读：

```bash
export EXPECTED_DOCKER_CONTEXT='<DOCKER_CONTEXT>'
ACTUAL_DOCKER_CONTEXT="$(docker context show)"
[ "$ACTUAL_DOCKER_CONTEXT" = "$EXPECTED_DOCKER_CONTEXT" ] || {
  printf 'Docker context mismatch: expected=%s actual=%s\n' \
    "$EXPECTED_DOCKER_CONTEXT" "$ACTUAL_DOCKER_CONTEXT" >&2
  exit 1
}
export DOCKER_CONTEXT="$EXPECTED_DOCKER_CONTEXT"
docker context inspect "$EXPECTED_DOCKER_CONTEXT" >/dev/null || exit 1
```

实际值与批准值不同、show/inspect 失败或变量为空即 NO-GO；不得用 `docker context use` 临时切换来绕过。检查通过前不得创建 fixture、停启服务、执行备份/PSQL、pull/apply/reclaim 或任何 MAKE 写操作。每个新 shell 都必须重跑；`I` 记录并复读 expected/actual 与检查结果。

显式 export 的 `DOCKER_CONTEXT` 供 `make prod-*`、`make stack-worker-*` 及所调用 runbook 的间接 Docker 子进程继承；所有直接 Compose 调用仍统一使用 `docker --context "$DOCKER_CONTEXT" compose`，不得依赖 ambient context。

### 1.1 发布物与注册握手门

执行人：`M` + `H`；复核：`I`。

1. 在发布 checkout（不是生产 checkout）核对 `v0.10.0`、`worker-v0.10.0`、`velites-v0.6.0` 的精确 commit、Host/Worker 镜像 manifest digest、velites 对应平台 tarball 与官方 `sha256.txt`。将批准的 Host 完整 40 位 commit 记录为 `APPROVED_HOST_SHA`，并记录适用 `quality-gate` 的通过链接/运行号；短 SHA、分支名或移动的 main 不能替代它。
2. 核对目标 Host 源码中 `SCHEMA_VERSION = 129`、`PROTOCOL_VERSION = 10`，并含 `scripts/remote/seaweedfs_volume_vacuum.py` 与 `scripts/e2e/docker_desktop_reclaim.py`。版本不齐即停止，不在窗口内临时落版或改代码。
3. 核对当前 Worker 协议盘点与目标注册握手：`worker/host/client.py:151-154` 要求 `host_protocol_version >= PROTOCOL_VERSION`，v10 Worker 对旧 Host 会明确报错 `upgrade Host before Worker` 并以退出码 2 停止，因此不得让独立 v10 Worker 在 Host 健康前注册。反方向不构成 spool 兼容证明：任何 pre-M184 Worker 都不得在 v10 Host 上刷新、迁移或恢复 pending legacy spool，现场只能按 §1.4 的 drain 或预安置矩阵放行。
4. 在 admin 的 Worker 列表记录全部 Worker ID、部署形态、在线状态、`protocol_version`、runtimes、scope、claim 状态与本机镜像 digest。`image_version` 不是 Host Worker 清单的持久事实，版本证据须取自各 Worker 本机镜像/安装目录与注册日志。
5. 确认当前为单 Host 副本；记录所有原定 Workspace 调度状态，形成“允许最终恢复”的白名单。不得在最后盲目恢复全部 Workspace。

确认点：`M` 签署 `GO-0-release=<是/否>`，`I` 复读三个版本、目标 commit/digest 与 Host-first 握手约束。

证据：发布清单、镜像/velites 哈希、目标协议文档、Worker 盘点表、原调度白名单。

回退条件：任一项缺失则不做任何升级写操作；保持现有服务与配置。

### 1.2 专用 rehearsal fixture

执行人：`O` + `W`；复核：`I`。fixture 必须在冷备份前准备并审批完成，窗口内不得临时编写节点代码。

- `REH_SOURCE` / `REH_TARGET`：两个专用 Workspace，不含既有业务 Job。采用 [`examples/artifact-handoff`](../../examples/artifact-handoff/README.md) 的轻量 code-only source/target workflow；目标 `variant_count=1`，每次确认只创建一个目标 Job。source 的 release manifest 只含 `source_result.json`。
- `REH_MEMO_JOB`：专用 Workspace 中显式 `memoize` opt-in 的确定性 code 节点；无外部写、无 secret、无时间/random 输入，只产出小型 JSON。升级前已确认运行支持判定为可复用，而不是 `memo_cache_defer`；首轮输入/代码/配置对应的 fingerprint 不得已有 active memo entry，否则首跑无法证明 miss。
- `REH_SPOOL_JOB`：专用 Worker-eligible code 节点，**不启用 memo、不读材料输入、无外部调用**，有一段经审批的有界执行等待和一个微小 JSON 输出，给操作员留出故障注入窗口。只路由到 `REH_WORKER`，该 Worker 有匹配 label、`max_code_concurrency > 0` 与协议 v10。
- `REH_WORKER`：专用或明确指定的 Worker；执行期间其他 Worker claim 全关。Host 本地 code pool 不得顶替本次 spool 证据，Job 详情必须显示预期 `worker_id` 与 execution identity。
- 三个 fixture 都不依赖 transcribe、PCM、真实 LLM、真实外部服务或 #1728。

确认点：`O` 逐项读出 Workspace/Job/Worker ID，`I` 核对 workflow/code hash、memo 支持性、spool 节点无输入且有界等待、目标配置已保存。

证据：专用 workflow revision、node code hash、fixture 审批记录、Worker label/capacity 截图。

回退条件：任一 fixture 缺失、指向生产业务对象、memo 不支持、spool 路由不唯一或输出可能含敏感内容，均为 GO-0 不通过，不进入升级窗口；不得拿其他业务 Job 代替，也不得把缺失项写成已验证。

### 1.3 备份与维护容量预检

执行人：`H` + `M`；复核：`I`。

1. 选择新的 `<BK>` 与 `<EVIDENCE>` 绝对路径，二者不得复用旧备份目录；vault key 备份按 runbook 放在与 dump 分离的受控保管处。
2. 按备份 runbook §1.1/§2 计算 `F`、解析实际 `KEY_FILE`、`OBJ_SRC`、`HD_SRC`、`WD_SRC`、`WC_SRC` 与 `SKILLS`；存在 `deploy/compose.local.yaml` 时必须并入，bind/volume 形态不得猜默认卷名。
3. 检查备份目标、PostgreSQL 留存副本、对象存储归档及后续 P4 所需真实宿主可用空间。只记录预算与是否足够，不把逻辑对象大小当作宿主物理空间。
4. 按存储 runbook §7.1 启动或确认原生宿主采集器，取得新鲜的 `data/host-metrics/sample.json`；样本须为 `docker_desktop`、`collector_up=true`，年龄小于现场设定且不超过工具默认 120 秒。
5. 确认当前 shell 已重跑并通过 §1.0 的 show 断言、显式 export 与 inspect；Docker Desktop Settings → VM resources 显示的实际 `Docker.raw` 路径记为 `<RAW>`。不得从文档示例路径或 context 名推断现场身份。

确认点：`M` 签署 `GO-0-capacity=<是/否>`，`I` 复核挂载源、key 来源、备份目录和样本新鲜度。

证据：脱敏 compose 解析摘要、容量预算、宿主样本、context/raw 身份待核表。

回退条件：路径/卷源不明、空间不足、样本无效或备份目标不可写即停止；不运行安装器，不生成新 vault key。

### 1.4 pre-M184 pending spool 兼容矩阵（Host 升级硬门）

执行人：`W` + `H`；确认：`M` + `I`。先逐台盘点 `upload_pending.json` v2、`upload_queued_count`/`upload_active_count`、execution/lease/generation、待上传 spec 与已上传 ref；盘点输出只留受控本地，不记录 presigned URL。

| 路径 | 升 Host 前必须完成 | Host 0.10.0 健康后允许的动作 | GO/NO-GO 判据 |
| --- | --- | --- | --- |
| A：旧版本 drain | 保持旧 Host/旧 Worker 与 claim-off，只允许既有 pending 恢复；全部 pending 交付后逐台证明清零，再停机备份 | 升级并启动 Worker 0.10.0/velites 0.6.0，无 legacy pending 需要迁移 | 每台 marker 扫描为空且 upload queued/active 都为 0；任一台非零即不得选 A。 |
| B：预安置新 Worker | 旧 Host/旧 Worker 全停并完成冷备份后，只下载、校验并安置 Worker 0.10.0/velites 0.6.0 文件，进程始终停止、claim-off、**不注册**；保留全部 work root 与 pending 身份 | 只启动新 Worker 0.10.0，由其把 pending spec/record 精确迁移到当前 lease key；已上传 ref 保持原 key | 每台新文件版本/SHA/平台、旧进程已停、无新 Worker 注册记录和 pending 清单全部齐备；缺一即不得升 Host。 |
| 禁止组合 | pre-M184 Worker 在 v10 Host 上刷新、迁移或恢复 pending legacy spool | 不允许 | 一律 NO-GO；不得用“same-key”“Host-first 已健康”或文档改写放行。 |

- A 的逐台可执行清零证据：容器卷形态用只读 `docker --context "$DOCKER_CONTEXT" run --rm -v "$WD_SRC":/w:ro busybox find /w -name upload_pending.json -print`，原生形态用 `find "$WORK_ROOT" -name upload_pending.json -print`；两条输出都必须为空，并以同一观测点的 `wctl status` 中 `upload_queued_count=0`、`upload_active_count=0` 交叉确认。不能只凭 Host 队列或旧日志签清零。
- B 的预安置只写目标文件，不启动容器/进程。standalone 可用安装器 `--no-up --version 0.10.0 --velites-version 0.6.0`；Compose 只拉取/构建镜像并校验 velites，不执行 `make stack-worker-up`。同 checkout/stack 的本机 Worker 可与 Host 一起冻结发布文件，但旧进程必须已停，启动后也只能运行新 Worker。
- B 的精确迁移证据：新 Worker 首次刷新后，pending spec/record 只能进入当前 `jobs-staging/<workspace>/<job>/<lease>/worker/` 命名空间；已上传 ref 保持旧 key，execution/lease/generation 与盘点一致，无任意 key drift、无第二次真实执行。未形成该证据即停止，不恢复 claim。
- A/B 选择及逐台证据是 GO-1-quiesced 和 GO-2-host-schema 的共同前置；B 还必须先过 GO-1.5-prestage。无法满足两条路径中的任意一条，本次升级直接 NO-GO。

## 2. GO-1：停写、冷备份与恢复点核验

### 2.1 静默写入并停止 Host/Worker

执行人：`H` + `W`；确认：`M`。

1. 暂停全部 Workspace，逐台 `wctl claim disable` 或在 Worker 控制台关闭领取。等待已领取计算自然结束，逐台记录未交付 execution/lease/generation 与 pending spool，并按 §1.4 当场选择路径：A 必须在旧 Host/旧 Worker 上继续 drain 并取得清零证据；B 必须保留 pending 并停止全部旧进程，待冷备份核验后再做不注册的新文件预安置。不得把 B 的 pending 交给旧 Worker 在新 Host 上处理。
2. 在停止前完成 admin 基础设施 `database` / `storage` 探测及使用中的外部服务连接测试；任何 vault 解密 500 都先停止。
3. 确认当前 shell 已通过 §1.0；MAKE/runbook 的间接 Docker 子调用只依靠显式 export 继承，直接 Compose 继续使用显式 `--context`。Docker stack 在 prod worktree 执行（`F` 同备份 runbook）：

   ```bash
   F=(-f deploy/compose.host.yaml)
   [ -f deploy/compose.local.yaml ] && F+=(-f deploy/compose.local.yaml)
   docker --context "$DOCKER_CONTEXT" compose "${F[@]}" stop host worker
   ```

   原生形态执行 `make prod-down`。每台远程/standalone Worker 按其部署形态执行 `make stack-worker-down` 或等价 stop；恢复完成前不得启动。
4. 核对 Host 与全部 Worker 已停，PostgreSQL 与备份所需对象存储仍可用于 runbook 命令。Docker 形态这里不使用 `make prod-down docker`，以免把备份所需 stack 一并移除。

确认点：`M` 签署 `GO-1-quiesced=<是/否>`；`R` 对 Worker 盘点表逐项划停，`I` 同时签署每台 `spool_path=A|B` 及对应清零/身份保全证据。

证据：暂停/claim 状态、已停服务清单、在途与 spool 清单、A 的空 marker/零计数或 B 的 pending 身份与旧进程停止证明、停止前连接测试。

回退条件：仍有写入或 Worker 未停则不备份；需要中止时按原版本启动服务，但保持暂停/claim 关闭，待 `M` 决定恢复原白名单。

### 2.2 按权威清单制作冷备份

执行人：`H`；复核：`R` + `I`。严格在 Host/Worker 全停期间按备份 runbook 执行，顺序为 D1 后 D2–D4，再完成其余项：

| 项 | 必做动作与出处 | 通过证据 |
| --- | --- | --- |
| D1 PostgreSQL | §2.1：`pg_dump -Fc`，临时文件成功后 `PUBLISH` | 新 dump 路径、大小、SHA-256、完成退出码。 |
| D2–D4 对象存储 | 本地后端优先 §2.2.2 卷级冷备份；外部 S3 用 §2.2.1 S3 层快照，包含 `jobs-staging/` 与 `/.rollback/` | tar 包或新 S3 快照、冷态对象摘要、`objects.json`/`SHA256SUMS`（S3 形态）。 |
| D5 vault key | §1.1：备份 Host 实际读取的 key，与 dump 分开保管；原生字面值形态按该 secret 的受控保管流程备份 | 文件形态非空、权限正确、与 `KEY_FILE` 的 `cmp` 一致；字面值形态只记录受控比对结果，不记录 key 内容。 |
| D6 配置与凭据 | §1.1：当前部署配置、compose override 与必要凭据分开受控备份 | 文件清单与哈希，不输出内容。 |
| D7–D9 本地唯一副本/日志 | 先跑 §1.2 两个计数；任一非零或存在盲区疑虑即按 §2.2.3 备份整个 `artifacts/`、`jobs/`；有审计要求再归档日志 | 两个判定结果、对应 tar 包或“无本地唯一副本”的复核签名。 |
| D11 skill root | §2.2.4：含全部 `.git` 与 `_shared` | tar 包与 SHA-256。 |
| D13–D16 Worker | §1.3/§2.2.3：各机 runtime 配置与 `worker-control`；保留全部 work root/pending spool | 各机配置/状态包清单；work root 未删确认。 |

确认点：`M` 只有在整表都有产物后签署 `GO-1-backup-created=<是/否>`。

证据：备份清单（时间、文件、大小、SHA-256、来源身份），不含秘密值。

回退条件：任何必需项失败、遗漏或覆盖旧备份即整组恢复点无效；不进入升级，不用上一次备份顶替。

### 2.3 GO-1 必需：升级前只读备份证据

执行人：`H` + `R`；复核：`I`。本节只读取备份、当前数据库与**当前在线对象存储**，不执行任何恢复动作；`RESTORE_INTO`、清空 bucket、解包替换卷和恢复后核验都不属于 GO-1。

1. dump 必须完整解码，不能只跑 `--list`：

   ```bash
   DUMP=<本轮 agent_legion dump 绝对路径>
   C() { docker --context "$DOCKER_CONTEXT" compose "${F[@]}" exec -T postgres "$@"; }  # Docker stack
   C pg_restore -f /dev/null < "$DUMP"
   ```

   原生形态改用本机 PostgreSQL 17 客户端 `pg_restore -f /dev/null "$DUMP"`。
2. 每个 tar 包执行 `tar tzf "$ARCHIVE" >/dev/null`；S3 快照用备份 runbook §2.2.1 的 `CHK "$SRC/objects" "$SRC/objects.json" "$SRC/SHA256SUMS"`。任何读取/哈希失败均无效。
3. 卷级冷备份在 §2.2.2 完成后已由 `THEN_UP` 拉起原对象存储；此时只读执行 `S3 ls "s3://$B" --recursive --summarize | tail -2 | diff - <备份摘要>`，比较的是**备份时冷态摘要与当前在线对象**，不是恢复后的卷。再按 runbook §2.4 的查询生成当前 DB keys 与当前在线对象 keys，`comm -23` 必须为空。S3 快照同时确认清单、文件集合和逐对象 SHA-256 全部一致。
4. 文件形态用 `cmp -s "$KEY_FILE" "$KEY_BK"` 与 `[ -s "$KEY_BK" ]` 复核 key；原生字面值形态只在受控保管流程内比对实际来源与备份，不打印值。保留停止前 vault/外部连接测试作为密钥可用性的辅助证据。
5. 汇总恢复点 manifest：目标代码旧 tip、备份时间、D1–D16 适用项、哈希、上述只读核验退出码、spool_path=A|B 证据。manifest 状态只能写 `backup_readonly_verified`，不得写 `restored` 或 `restore_verified`。

确认点：`M` 签署 `GO-1-restore-point=<是/否>`；`I` 必须能看到当前在线对象的 `diff`/`comm` 原始输出。未签署前禁止任何版本升级。

证据：完整解码、tar、CHK、key、当前在线摘要比对、当前 DB→在线对象核对与只读恢复点 manifest。

回退条件：备份不可用或未验证均停止。若不再升级，按原版本启动 Host/Worker、完成健康检查后由 `M` 决定恢复原调度白名单；若数据已受损，直接进入 §7，不做增量合并。

### 2.4 独立可选门：隔离完整恢复后的证据

只有维护政策要求完整恢复实证时，`M` 才另行授权在一个隔离实例按备份 runbook §2.3/§2.4 执行。此处才允许 `RESTORE_INTO`、整库导入、对象整体替换、vault 全密文解密、卷恢复后摘要 `diff`、恢复后 DB→对象 `comm`、skill commit 与 Worker/健康核对；通过后的 manifest 才能写 `isolated_restore_verified`。该实证不得在原生产机/卷/bucket 上执行，也不得由 §2.3 的只读证据推定或补签；未执行时明确记录 `isolated_restore=NOT_RUN`。

### 2.5 路径 B 专用：冷备份后预安置且绝不注册

执行人：`W`；确认：`M` + `I`。只有 GO-1-restore-point 已签署后才允许本步骤，路径 A 跳过。

1. 对每台 `spool_path=B` 的独立 Worker，按 §1.4 使用 standalone `--no-up` 或 Compose 仅拉取/构建方式安置 Worker 0.10.0/velites 0.6.0；旧 Host 与所有旧 Worker 进程继续停止，新 Worker 也不得启动、发送心跳或注册。
2. 逐台核对新文件版本、完整 SHA、平台、velites 官方校验、原 pending 清单与 work root identity；记录容器/进程停止证据和 Host 上无该新 Worker 注册记录。任何一项不符即停止 Host 更新。
3. 同 checkout/stack 的本机 Worker 不在此单独启动；其目标文件只能在 §3 的精确 SHA 更新后随 Host 一起形成，启动前旧进程必须始终停止。

确认点：`M` 签署 `GO-1.5-prestage=<是/否>`，`I` 逐台复核版本/SHA、未注册与 pending 清单。

证据：新文件校验、停止/未注册证明、pending 与 work root identity；这些证据不得写回或污染 GO-1 的旧版本恢复点 manifest。

回退：预安置失败、误启动/误注册或 pending 身份改变，保持 Host 不更新并停止后续步骤；不得让旧 Worker 在新 Host 上接管恢复。

## 3. GO-2：Host 0.10.0 先升、健康与 schema v129

执行人：`H`；确认：`M` + `I`。

1. 再次核对 GO-1-restore-point、全部 Workspace 暂停与全部 Worker claim-off。逐台复核 §1.4：A 的空 marker/零计数必须齐全；B 必须另有 GO-1.5-prestage，新 Worker 文件已校验且进程从未注册，旧 Host/旧 Worker 全停。任何 pre-M184 pending 没有对应 A/B 证据时禁止更新 Host。
2. 在 prod worktree 记录旧 SHA 并确认 tracked tree 干净，然后只经既定 `git pull` 入口 fast-forward 到 `APPROVED_HOST_SHA`：

   ```bash
   (
     set -e
     APPROVED_HOST_SHA=<GO-0 批准的完整 40 位 commit>
     OLD_HOST_SHA="$(git rev-parse HEAD)"
     git diff --quiet
     git diff --cached --quiet
     git pull --ff-only --no-tags origin "$APPROVED_HOST_SHA"
     [ "$(git rev-parse HEAD)" = "$APPROVED_HOST_SHA" ]
   )
   ```

   精确 40 位 SHA 固定拉取目标，`--ff-only` 在非快进时于 checkout 移动前失败，最终 HEAD 必须逐字一致；不得改用 main、fetch+merge 或 reset/rebase。Docker pull 形态固定 Host 镜像 `ghcr.io/luciuscao/agent-legion-host:0.10.0`。
3. 在当前 shell 重跑 §1.0 的 show 断言与显式 export，再让原生形态按部署 runbook 以 `make prod-up` 刷新 velites/沙箱并启动；Docker 形态执行 `make prod-up docker`，本机 Worker 使用同版 Worker 0.10.0 与 velites 0.6.0。路径 B 的同 checkout/stack 发布文件已在旧进程全停时冻结，启动后只允许新 Worker 运行并做精确迁移；路径 A 不再有 legacy pending。若实际编排不能保证本机 Host/Worker 同版，GO-2 不通过，不临时换用未审查启动器。
4. Host 启动自动前推 schema。按部署形态定义统一的只读 `PSQL` helper 并核验：

   ```bash
   PSQL() { docker --context "$DOCKER_CONTEXT" compose "${F[@]}" exec -T postgres psql -U agent_legion -d agent_legion "$@"; }  # Docker stack
   # 原生形态改为：PSQL() { psql "$AGENT_LEGION_DATABASE_URL" "$@"; }
   PSQL -At -v ON_ERROR_STOP=1 \
     -c "select max(version) from schema_migrations"
   ```

   唯一接受结果为 `129`。再检查启动日志无迁移错误，`GET /api/health` 为 200 且 `storage.reachable=true`。健康 200 本身不能替代 schema 查询。
5. 在 Host 0.10.0 已健康、schema=129 后才解锁独立 Worker 升级。路径 A 可升级并启动新 Worker；路径 B 只能启动已预安置的新 Worker 做精确迁移。任何旧 Worker 都保持停止，不得在 v10 Host 上恢复 pending；确认没有独立 Worker 仍停在旧 Host 上。

确认点：`M` 签署 `GO-2-host-schema=<是/否>`，`I` 核对 Host tip、健康与 schema 结果后才允许 §4。

证据：Host 精确版本、启动与健康输出、schema 查询、迁移日志摘要、旧 Worker claim-off 清单。

回退条件：Host/schema/健康检查失败则保持全停写，禁止重启旧 Host 做二进制降级，禁止升级任何独立 Worker。schema 只向前；需要回退时按 §7 用已验证恢复点整体恢复，并在恢复调度前回到受支持的 M184+ Host/Worker 组合。

## 4. GO-3：Host 健康后逐台 Worker 0.10.0 / velites 0.6.0

执行人：`W`，一次只操作一台；确认：`M` + `I`。

1. 逐台复核 GO-2-host-schema、目标 Worker ID 与 §1.4 路径，保持 claim-off，并在每个操作 shell 重跑 §1.0 的 show 断言与显式 export：
   - 路径 A（已 drain）：standalone 在该机既有安装目录重跑安装器，显式 `--version 0.10.0 --velites-version 0.6.0`；仓库 + Compose 按部署 runbook §5 固定 `ghcr.io/luciuscao/agent-legion-worker:0.10.0` 与对应 `AGENT_WORKER_IMAGE_VERSION`，放置经 `velites-v0.6.0` 官方 `sha256.txt` 验证且架构匹配容器 Linux 的二进制，再 `make stack-worker-up`。沿用既有控制副本，不重新播种。
   - 路径 B（已预安置）：不得重跑安装器或启动任何旧进程；standalone 在其安装目录只对已安置文件执行 `docker --context "$DOCKER_CONTEXT" compose up -d`，仓库 + Compose 用 `make stack-worker-up` 启动已校验的新 Worker。若文件/版本/SHA 与预安置证据不符则拒绝启动。
   - 与 Host 同 checkout/stack 的本机 Worker 已在 §3 的同版启动单元中更新，本步骤只核验其版本、注册与 spool，不重装或改写控制副本。
2. 记录实际 Worker image ID/digest、`velites --version`、二进制 SHA-256、平台与注册日志中的 `runtime_versions`。Docker 容器内必须是 Linux 对应架构，不能误放 `aarch64-apple-darwin`。
3. 等待在 Host 0.10.0 上重新注册成功，Host Worker 清单中该 ID 的 `protocol_version=10`、runtimes/scope/labels 与盘点一致、claim 仍为 off。只有新 Host 已健康才允许这一步，不开放新 claim。
4. 路径 A 复核 drain 清零证据未被改写；路径 B 复核新 Worker 的 pending spec/record 只迁移到当前 lease key、已上传 ref 保持原 key、execution/lease/generation 与预安置清单一致。任何旧 Worker 都不得参与 pending 恢复；不删除目录、不接受任意 key drift、不制造第二次真实执行。
5. `I` 复核后才升级下一台。全部独立 Worker 与本机 Worker 都完成版本核验后才允许功能 smoke。

确认点：每台签署 `GO-3-<worker-id>=<是/否>`；最后 `M` 签署 `GO-3-fleet=<是/否>`，名单上不存在 pre-v10/pre-0.10.0 的在线 Worker。

证据：逐台镜像/velites/协议/身份表、注册日志、Host 清单、pending spool 对照。

回退条件：注册拒绝、退出码 2、协议不符、velites 架构/版本错误、身份或 scope 变化、spool 丢失或 key drift 均停止后续 rollout，Host 保持已验证的 0.10.0，不回退旧 Host。未升级旧 Worker 保持停止且不得接触 pending；需要中止时由 `M` 决定保留现场或按 §7 进入恢复流程。

## 5. GO-4：高价值、低风险功能 smoke

通用纪律：只操作 §1.2 专用对象；每项由 `O` 执行、`R` 截图/保存脱敏 API JSON、`I` 复核。每次需要真实执行时，只恢复对应 rehearsal Workspace，并按用例选择 Host local code 或仅打开 `REH_WORKER` claim；预期路由领取后立即关闭新 claim/暂停新工作，下一次运行前再单独开放，禁止其他生产 Workspace 跟随恢复。任何失败都暂停后续 smoke，不恢复生产调度，不重跑真实业务 Job，不把“页面完成”单独当作字节/身份证据。

### 5.1 S1：健康、schema 与存储连接

- 操作：复查 §3 的 schema=129、`/api/health`、admin `database`/`storage` 探测与 Worker 协议/在线状态。
- 通过证据：上述全部通过，无未预期失败节点/新 claim。
- 回退：失败则保持暂停，按 §7 决策；不得先恢复流量再排查。

### 5.2 S2：默认 memo miss→hit（同字节、新的 `.v` key）

1. **制造 miss**：创建 `REH_MEMO_JOB` 的一次新运行，不设置任何 force/重新计算选项。等待完成，记录 `JOB_ID`、`NODE_KEY`、首个 `node_run_id`、`runner`、`memo_cache_miss`、产物 `storage_key`/`size_bytes`/`content_hash`，并下载产物为 `<EVIDENCE>/memo-source/<name>`。
2. **默认重跑**：同一 Job 再点“重跑”，确认复选框仍为不勾选后点“确认重跑”。不得改代码、输入、配置或 revision。
3. **证明 hit**：新 `node_run_id` 必须不同于 miss，`runner=memo_hit`；UI“缓存命中详情”显示来源 Job/node run/fingerprint 以及 `Worker 0 · 沙箱 0 · 业务外部 HTTP 0`。保存详情 JSON 与截图。
4. **证明同字节新 key**：下载 hit 产物到另一个目录，逐文件 `cmp` 与 SHA-256 必须一致；新 `job_artifacts.storage_key` 必须不同于 miss 时记录的 key，且包含 memo hit 的 `/.v/` 新尝试段。只看同 hash 或只看 UI“缓存”都不算完整通过。

只读证据查询沿用 §3 当前部署形态的 `PSQL` helper：

```bash
JOB_ID=<专用 memo Job ID>
PSQL -At -F $'\t' -v ON_ERROR_STOP=1 \
  -v job_id="$JOB_ID" <<'SQL'
select id,node_key,status,runner,execution_generation from node_runs where job_id = :'job_id' order by id;
SQL
PSQL -At -F $'\t' -v ON_ERROR_STOP=1 \
  -v job_id="$JOB_ID" <<'SQL'
select node_key,name,storage_key,size_bytes,content_hash from job_artifacts where job_id = :'job_id' order by node_key,name;
SQL
```

确认点：`O` 签署 `S2=<pass/fail>`，`I` 同时认可零执行、同字节、不同 `.v` key 三类证据。

回退：出现 defer/publication_unknown、真实 Worker/沙箱执行、同 key 复用、字节不一致或 fingerprint 漂移即失败；保留现场，不删除 memo entry/object，不强制第三次运行。

### 5.3 S3：force 必须真实重算

1. 对 S2 同一 Job 再打开重跑对话框，勾选“重新计算可复用的节点”，点击“重新计算 · 确认重跑”。请求体证据应为 `{"force_recompute":true}`。
2. 等待完成，记录新的 `node_run_id` 与递增的 `execution_generation`。本次 `runner` 必须是被测真实 executor 而不是 `memo_hit`，`memo_reuse` 为空；Worker/本地日志必须能对应这次真实执行。
3. 下载 force 产物，与 S2 的确定性期望字节比较；确认本次实际生成新的执行历史/产物身份，旧 memo entry 未因中间失败被删除。

确认点：`O` + `I` 签署 `S3=<pass/fail>`；只有新 run ID、runner/日志与 force 请求三类证据一致才算真跑。

回退：再次 `memo_hit`、没有新 execution、复选框请求未生效或输出不一致即失败；不得多跑几次挑一次成功，不恢复调度。

### 5.4 S4：对象存储故障后的同 execution spool 恢复

本项只允许本地 SeaweedFS、单一受控 rehearsal 写入与 `REH_WORKER` 路由。RustFS/外部 S3/多写流量形态不套用 pause 命令，标记 `NOT_RUN` 并由 `M` 另行审批等价低风险方案。

1. `W` 关闭其他所有 Worker claim；`O` 暂停其他 Workspace，只保留 rehearsal source 待恢复。创建 `REH_SPOOL_JOB` 前确认 S3 健康、无 memo、无材料输入、输出很小；复核没有操作员启动的 GC/清理维护，没有故障窗口内到期 TTL/后台删除等额外对象写入。claim-off 不是存储硬门，无法证明写入面已收敛时本项 NOT_RUN。
2. 创建 Job 后先看到目标 `REH_WORKER` 的 `execution.claimed`，立即关闭该 Worker 新 claim，记录 `execution_id`、lease、generation、`node_run_id`。若由 Host local code 或其他 Worker 承接，本项立即终止且不得注入故障。
3. `H` 在当前 shell 重跑 §1.0 的 show 断言与显式 export，重新建立 §2.1 的 `F`，复核实际 container 后只暂停一次：

   ```bash
   OBJ_SVC=seaweedfs
   docker --context "$DOCKER_CONTEXT" compose "${F[@]}" pause "$OBJ_SVC"
   ```

   `R` 记录开始时间。任何中止动作的第一优先都是 `unpause`，不得改为 stop/down 整个 stack。
4. 等待有界节点执行结束与 Worker 状态信号，不用固定 sleep 猜进度。必须观察到该 execution 的 `upload_pending.json` v2 位于其 `work_root/<execution_id>/`，以及 `upload_queued_count` 或 `upload_active_count`/spool waiting 证据；heartbeat/lease 续租继续，真实 code 计算不得重跑。不得读取或记录 URL 字段。
5. 一旦取得 spool 证据，`H` 立即恢复同一对象存储：

   ```bash
   docker --context "$DOCKER_CONTEXT" compose "${F[@]}" unpause "$OBJ_SVC"
   ```

   若任一步失败或超过现场约定的故障窗口，也先执行这一条；本窗口不第二次 pause。
6. 允许 Worker 既有有界 spool 机制自行恢复，操作员不点 rerun。必须核对同一 `execution_id`/lease/generation 完成、`execution.reported outcome=delivered`、Host `execution.finished`、Job completed、pending marker 清理，以及产物大小/SHA-256 与下载字节一致。恢复后 `/api/health` 与 S3 连接探测恢复。

确认点：`M` 在 pause 前签署 `S4-fault-GO=<是/否>`；`O` + `I` 在恢复后签署 `S4=<pass/fail>`。

证据：故障前后 Worker status、execution/lease identity、spool marker 类型与存在性、pause/unpause 退出码、同 execution delivered/finished、产物哈希。

回退：spool 未形成、身份变化、重复真实执行、对象缺失、恢复后仍 waiting 或 canary 失败均停止。不得删除 pending 目录、清 marker、强制 rerun、切 CAS 或再次注入；保留 Worker 与日志，按 §7 判断是否需要恢复点。

### 5.5 S5：发布包创建→详情→下载→Share

1. 只恢复 `REH_SOURCE` 调度，并按部署形态使用 Host local code 或仅打开 `REH_WORKER` claim；pure-remote 形态不得等待一个已关闭的 Worker。创建一个轻量文本 Job，待其被预期路由领取后立即关闭新 claim/暂停新工作，等待完成并记录源文本 SHA-256；使用已保存的 `source_result.json` release manifest。
2. 多选只勾选这个 rehearsal Job，选择“更多 → 打包 → 创建发布包”，名称带本轮唯一后缀。等待发布包 ready，打开“包历史”和详情。
3. 核对来源 Job 快照、artifact 名称/版本/hash、发布清单 revision 与不可变 package ID；下载 ZIP，保存浏览器下载成功证据、ZIP SHA-256 与条目清单，确认 `source_result.json` 内容对应源 Job。
4. 点击“Share to Workspace”，目标只选 `REH_TARGET`；等待“目标已接收 1 个来源 Jobs”，核对目标 bundle 只含 `source_result.json`，来源/目标 content hash 一致。勾选接收确认供后续运行使用。
5. 不做撤回、删除、GC、真实业务 Workspace 分享或重试失败 Jobs。

确认点：`O` + `I` 签署 `S5=<pass/fail>`，package/share ID、hash 与目标 Workspace 三方一致。

回退：打包失败、包未 ready、清单/hash/目标不符或下载损坏即停止；保留包与审计记录，不删除来路不明对象，不进入确认卡步骤。

### 5.6 S6：待确认卡→单条确认创建→ lineage

1. 只恢复 `REH_TARGET` 调度并准备与 S5 相同的受控执行路由。点击“添加”，在“创建运行”中选择 S5 的来源发布包；确认 `variant_count=1` 与已保存配置，提交并等待 HTTP 202。
2. 在任务中心找到对应 `run_id` 卡片，必须出现“待确认”和“共 1 条 · 等待确认”。记录准备内容 hash、条目可读标题、来源 Job ID；确认前目标 Jobs 数必须为 0。
3. 翻页/查看条目参数，复核只创建一项后点击一次“确认并创建”。不得双击，不对真实业务 run 操作。
4. 等待恰好一个目标 Job 被预期路由领取后关闭新 claim/暂停新工作，再等其完成；核对 run/item/job 标题一致、Job input lineage 指向 S5 的 source Workspace/package/source Job/revision/artifact version，`source_content_hash=target_content_hash`，`output.json` 中重算 hash 与参数正确。
5. 重复打开同一共享包运行不纳入本次 smoke；不通过额外提交制造幂等试验。

确认点：`O` + `I` 签署 `S6=<pass/fail>`；确认前后 Job 数、run ID 与 lineage 必须闭环。

回退：卡片不到待确认、总数不符、重复创建、lineage/hash 错误或目标 Job 失败即停止；不再次点击，不手工补 Job。

### 5.7 S7：标签目录→关联→筛选→移除/删除

1. 只对 S5/S6 的 rehearsal Job 添加唯一标签，记录 label ID、颜色与关联计数。
2. 用标签下拉精确筛选，只显示预期 rehearsal Job；打开“管理标签”核对目录计数与名称。
3. 移除一个 Job 的关联，确认 Job 本身与标签目录仍存在、计数正确；再删除本轮零关联专用标签，确认 Jobs 全部保留。
4. 不编辑、不重命名、不删除任何既有业务标签，不做权限撤权或 SSE 压测。

确认点：`O` + `I` 签署 `S7=<pass/fail>`，保存前后截图与脱敏 API 计数。

回退：筛选错误、计数漂移、误关联或误删风险出现即停止；若只读确认业务对象未受影响，可按已记录的原始关联恢复专用 fixture，否则进入 §7 评估。

## 6. GO-5：独立授权的 SeaweedFS 单卷 vacuum + 生产 pin reclaim

本阶段是独立维护动作，不是功能 smoke 的隐式后续。`M` 不当场 GO 就整节标记 `NOT_RUN`，直接进入 §7 服务恢复；不得用 P5 runner、不得宣称 Docker.raw 或宿主 df 必然下降。

### 6.1 停写前 P4 默认 preflight 与目标冻结

执行人：`H`；确认：`M` + `I`。

先在每个新 shell 建立宿主侧配置。Docker stack 必须显式加载 `deploy/.env`，原生形态加载根 `.env`；两者都只经 `uv --env-file` 注入进程，不打印文件或环境秘密。P4 的裸 `docker` 子调用由 `DOCKER_CONTEXT` 钉住，宿主 S3 endpoint 不得沿用 Compose 内部的 `seaweedfs` 名称：

```bash
# Docker stack 使用：HOST_UV=(uv run --env-file deploy/.env)
# 原生形态改用：  HOST_UV=(uv run --env-file .env)
HOST_UV=(uv run --env-file deploy/.env)
export EXPECTED_DOCKER_CONTEXT='<DOCKER_CONTEXT>'
ACTUAL_DOCKER_CONTEXT="$(docker context show)"
[ "$ACTUAL_DOCKER_CONTEXT" = "$EXPECTED_DOCKER_CONTEXT" ] || {
  printf 'Docker context mismatch: expected=%s actual=%s\n' \
    "$EXPECTED_DOCKER_CONTEXT" "$ACTUAL_DOCKER_CONTEXT" >&2
  exit 1
}
export DOCKER_CONTEXT="$EXPECTED_DOCKER_CONTEXT"
docker context inspect "$EXPECTED_DOCKER_CONTEXT" >/dev/null || exit 1
export AGENT_LEGION_S3_ENDPOINT='http://127.0.0.1:8333'
export EXPECTED_BUCKET='<bucket>'
"${HOST_UV[@]}" python - <<'PY'
import os
from server.app.storage import load_s3_settings
s = load_s3_settings()
checks = {
    'bucket_matches': s is not None and s.bucket == os.environ['EXPECTED_BUCKET'],
    'endpoint_matches': s is not None and s.endpoint_url == 'http://127.0.0.1:8333',
    'context_matches': os.environ.get('DOCKER_CONTEXT') == os.environ['EXPECTED_DOCKER_CONTEXT'],
}
print(checks)
if not all(checks.values()):
    raise SystemExit('host S3/Docker identity mismatch')
PY
```

确认输出三项均为 `True` 后，按存储 runbook §8.1 从 prod worktree 执行 preflight，所有占位符逐项替换，且只传一个 `--volume-id`。post-reclaim canary 也必须复用同一个 `HOST_UV`、`EXPECTED_BUCKET`、`EXPECTED_DOCKER_CONTEXT`、`DOCKER_CONTEXT` 与 endpoint，不得退回 ambient 配置：

```bash
"${HOST_UV[@]}" python scripts/remote/seaweedfs_volume_vacuum.py \
  --environment '<environment>' \
  --bucket '<bucket>' \
  --volume-id '<id>' \
  --container '<seaweedfs-container>' \
  --master-url 'http://127.0.0.1:9333' \
  --host-sample 'data/host-metrics/sample.json' \
  --inflight-growth-bytes '<expected-write-growth-plus-headroom>' \
  --safety-reserve-bytes '<maintenance-safety-reserve>'
```

- `I` 复核输出：bucket=collection、volume ID 在 master 恰好一个位置、node/disk type/id、`.dat/.idx` 同目录、无远端分层与 `.cpd/.cpx/.cpc/.cpldb`，`Size/DeletedByteCount/CompactRevision` 已记录。
- 真实宿主与 VM 可用空间都必须满足 `actual_dat_bytes + actual_idx_bytes + inflight_growth_allowance + safety_reserve`；`DeletedByteCount` 不抵扣预算。阈值在执行前写入维护单，之后不得降低。
- master:9333 与 S3:8333 必须是工具验证通过的 loopback HTTP，且发布 IP 与目标 container 一致。默认 preflight 不创建锁、不写 S3、不取 SeaweedFS lock、不 vacuum；保存 `mode=preflight`、`ok=true` JSON。

确认点：`M` 只签署 `GO-5-preflight=<是/否>`，此签名不授权 apply/reclaim；`I` 同时核对 `bucket_matches`/`endpoint_matches`/`context_matches` 三项均为 `True`。

证据：宿主配置来源与三项脱敏检查、P4 preflight JSON、单卷身份与双侧容量预算。

回退：任何配置来源、身份、容量、样本或临时文件异常即停止，不进入停写维护。

### 6.2 新鲜冷备份、停写与 apply 前复核

执行人：`H` + `W`；确认：`M`。

1. 按 §2 再取一份**新的**冷备份与恢复点 manifest，覆盖本轮升级/smoke 后的状态；停全部 Host/Worker 写入，保留 PostgreSQL、SeaweedFS 与宿主采样供维护使用。旧的升级前备份不能替代这份维护前备份。
2. 只执行 §2.3 的升级前只读 dump/tar/CHK/key、当前在线摘要 `diff` 与当前 DB→在线对象 `comm`；不得用 §2.4 的恢复动作替代，未做的隔离恢复继续记 `NOT_RUN`。任何一项只读证据失败都禁止 P4 apply 与 reclaim。
3. 重跑 §6.1 默认 preflight，确认目标身份/CompactRevision 未漂移、预算仍满足。每次 apply 都独立重读证据，旧 JSON 不是授权。
4. 记录 T0 raw/df 样本（方法见 §6.4），用于观察，不预设变化方向。

确认点：`M` 签署 `GO-5-backup-quiesced=<是/否>`，`I` 复读新恢复点 ID 和单卷身份。

回退：备份不可用、空间不足、身份不符或未验证即停止；按 §7 恢复服务或整体恢复，不做 vacuum/reclaim。

### 6.3 P4 显式单卷 apply（最多一次）

执行人：`H`；当场授权：`M`；目标复核：`I`。

```bash
AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_ENVIRONMENT='<environment>' \
AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_BUCKET='<bucket>' \
AGENT_LEGION_SEAWEED_VACUUM_CONFIRM_VOLUME_ID='<id>' \
"${HOST_UV[@]}" python scripts/remote/seaweedfs_volume_vacuum.py \
  --environment '<environment>' \
  --bucket '<bucket>' \
  --volume-id '<id>' \
  --container '<seaweedfs-container>' \
  --master-url 'http://127.0.0.1:9333' \
  --host-sample 'data/host-metrics/sample.json' \
  --inflight-growth-bytes '<expected-write-growth-plus-headroom>' \
  --safety-reserve-bytes '<maintenance-safety-reserve>' \
  --lock-file 'data/maintenance/seaweedfs-vacuum.lock' \
  --apply
```

- 三个确认值必须只出现在本次调用进程环境且与 preflight 逐字一致；所有维护共用同一 lock file。
- 工具在锁内重新预算并做随机 create-only S3 PUT→GET 逐字节比对→DELETE，再执行一次 `volume.vacuum -garbageThreshold=0`，最后做 post-canary 与身份复核。
- 退出码 0 不是唯一成功条件。必须同时有 `ok=true`、`mode=apply`、目标身份不变、`CompactRevision` 恰好 +1、临时文件消失、pre/post S3 canary 通过、`host_apfs_reclaimed=not_evaluated`。
- 任一失败即停止，不自动重试，不手工删 `.cpc`，不用另一个无 token shell 强行 unlock，不进入 reclaim。

确认点：`M` 在命令前签署 `GO-5-P4-apply=<是/否>`，结束后 `I` 签署 `P4-evidence=<pass/fail>`。

证据：P4 preflight/apply JSON、lock/canary/revision/文件证据、T0 raw/df 样本。

回退：P4 失败保持 Host/Worker 停写，先检查 master、临时状态和 S3，按 SeaweedFS/备份 runbook 处置；不得以“可能已经成功”为由再 apply。

### 6.4 生产 reclaim 的 context/raw/容量/pin 证据与阈值冻结

执行人：`H`；当场授权：`M`；复核：`I`。本节手工复用 P5 的证据口径，但不调用 P5 runner、不创建 candidate/protected 身份。

1. 保持 Host/Worker 停写、SeaweedFS 可用、宿主采样新鲜；暂停非必要宿主写入，记录无法排除的同期写入源。
2. 只读核对生产身份：

   ```bash
   export EXPECTED_DOCKER_CONTEXT='<DOCKER_CONTEXT>'
   ACTUAL_DOCKER_CONTEXT="$(docker context show)"
   [ "$ACTUAL_DOCKER_CONTEXT" = "$EXPECTED_DOCKER_CONTEXT" ] || {
     printf 'Docker context mismatch: expected=%s actual=%s\n' \
       "$EXPECTED_DOCKER_CONTEXT" "$ACTUAL_DOCKER_CONTEXT" >&2
     exit 1
   }
   export DOCKER_CONTEXT="$EXPECTED_DOCKER_CONTEXT"
   docker context inspect "$EXPECTED_DOCKER_CONTEXT" >/dev/null || exit 1
   docker --context "$DOCKER_CONTEXT" info --format '{{json .}}'
   RAW=<Docker Desktop Settings 中确认的实际 Docker.raw 绝对路径>
   python3 - "$RAW" <<'PY'
   import os, stat, sys
   p = sys.argv[1]
   s = os.lstat(p)
   if not stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode):
       raise SystemExit("Docker.raw must be a non-symlink regular file")
   print({"raw_device": s.st_dev, "raw_inode": s.st_ino, "raw_blocks": s.st_blocks})
   PY
   ```

   `info` 必须证明 Docker Desktop Linux engine；context 的 Unix socket 必须真实存在且属于当前实例，`RAW` 与 context/Settings 指向同一生产实例。记录 socket/raw `(st_dev,st_ino)`，后续变化即停止。
3. 先固定唯一镜像并只读获取预算依据，不允许 `latest` 或本地替代：

   ```bash
   RECLAIM_IMAGE='docker/desktop-reclaim-space@sha256:8b26e45c51632fd78131f3bddca76122bebc1dd8376f16dd26f769c7f33121fd'
   docker --context "$DOCKER_CONTEXT" buildx imagetools inspect "$RECLAIM_IMAGE" --raw
   ```

   远端 manifest 的平台集合必须恰好只有 `linux/amd64`，保存脱敏 manifest 与 layer metadata 作为 setup allowance 的依据；身份或平台不符时不得继续。随后在任何 reclaim/pull 前，由 `M`/`I` 书面冻结以下正整数及依据，之后不得降低：
   - 三个 delta 硬门：`MIN_RAW_DECREASE_BYTES`、`MIN_HOST_USED_DECREASE_BYTES`、`MIN_HOST_AVAILABLE_INCREASE_BYTES`。
   - `SAFETY_RESERVE_BYTES`：本次维护必须始终保留的宿主余量。
   - `SETUP_ALLOWANCE_BYTES = pinned_image_download_and_unpack_allowance + docker_metadata_and_reclaim_runtime_allowance + evidence_file_allowance + approved_headroom_bytes`。前三项分别来自该精确 digest 的 registry layer/既有同 digest 实测上界、Docker 安置与 reclaim 运行余量、现场证据文件上界；`approved_headroom_bytes` 是显式批准的额外余量。不能只拿压缩下载大小充当物理安置预算，也不得以 P4 的 dat+idx 预算替代本项。

   将组成、数值来源与签名保存为 `<EVIDENCE>/setup-allowance.json`，再执行 pull 前的真实宿主容量检查：

   ```bash
   export SETUP_ALLOWANCE_BYTES=<冻结值>
   export SAFETY_RESERVE_BYTES=<冻结值>
   export MIN_RAW_DECREASE_BYTES=<冻结值>
   export MIN_HOST_USED_DECREASE_BYTES=<冻结值>
   export MIN_HOST_AVAILABLE_INCREASE_BYTES=<冻结值>
   python3 - <<'PY'
   import json, os
   from datetime import UTC, datetime
   s = json.load(open('data/host-metrics/sample.json', encoding='utf-8'))
   age = (datetime.now(UTC) - datetime.fromisoformat(s['sampled_at'].replace('Z', '+00:00'))).total_seconds()
   setup = int(os.environ['SETUP_ALLOWANCE_BYTES'])
   reserve = int(os.environ['SAFETY_RESERVE_BYTES'])
   deltas = [int(os.environ[k]) for k in (
       'MIN_RAW_DECREASE_BYTES', 'MIN_HOST_USED_DECREASE_BYTES',
       'MIN_HOST_AVAILABLE_INCREASE_BYTES')]
   available = s['host_filesystem_available_bytes']
   checks = {
       'docker_desktop_collector_up': s['profile'] == 'docker_desktop' and s['collector_up'] is True,
       'fresh_sample': 0 <= age < 120,
       'positive_budgets': setup > 0 and reserve > 0 and all(v > 0 for v in deltas),
       'capacity_sufficient': available >= setup + reserve,
   }
   print({'checks': checks, 'required_bytes': setup + reserve,
          'host_available_bytes': available})
   if not all(checks.values()):
       raise SystemExit('pre-pull setup allowance/capacity gate failed')
   PY
   ```

   任一检查失败均不得 pull；输出保存为 `<EVIDENCE>/pre-pull-capacity.json`。
4. 仅在上述 `capacity_sufficient=true` 且 `host_available_bytes >= SETUP_ALLOWANCE_BYTES + SAFETY_RESERVE_BYTES` 的证据落盘后，拉取一次并核对本地镜像：

   ```bash
   docker --context "$DOCKER_CONTEXT" pull --platform linux/amd64 "$RECLAIM_IMAGE"
   docker --context "$DOCKER_CONTEXT" image inspect "$RECLAIM_IMAGE" \
     --format '{{json .RepoDigests}} {{.Os}}/{{.Architecture}} {{json .Config.Entrypoint}}'
   ```

   必须同时满足：`RepoDigests` 含上述精确 image@digest、`linux/amd64`、entrypoint 逐字为 `["/usr/bin/nsenter1","/sbin/fstrim","/var/lib/docker"]`。不得覆盖 entrypoint 或另传 fstrim 参数。
5. 立即在 reclaim 前采 T2；reclaim 后采 T3。统一用下面的只读函数，raw 物理分配只取 `lstat.st_blocks * 512`，宿主 used/available 与 P5 相同采用 statvfs 口径，同时保存 `df -Pk` 原始输出供交叉检查：

   ```bash
   SPACE_SAMPLE() {
     python3 - "$RAW" "$1" <<'PY'
   import json, os, pathlib, stat, sys
   raw, out = sys.argv[1], pathlib.Path(sys.argv[2])
   s = os.lstat(raw)
   if not stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode):
       raise SystemExit("invalid Docker.raw identity")
   v = os.statvfs(pathlib.Path(raw).parent)
   if v.f_frsize <= 0 or v.f_bfree > v.f_blocks:
       raise SystemExit("inconsistent host df evidence")
   doc = {
       "raw_identity": f"{s.st_dev}:{s.st_ino}",
       "raw_allocated_bytes": s.st_blocks * 512,
       "host_used_bytes": (v.f_blocks - v.f_bfree) * v.f_frsize,
       "host_available_bytes": v.f_bavail * v.f_frsize,
   }
   tmp = out.with_suffix(out.suffix + ".tmp")
   tmp.write_text(json.dumps(doc, sort_keys=True) + "\n", encoding="utf-8")
   tmp.replace(out)
   print(json.dumps(doc, sort_keys=True))
   PY
   }
   SPACE_SAMPLE '<EVIDENCE>/T2.json'
   df -Pk "$RAW" > '<EVIDENCE>/T2-df.txt'
   ```

   T2 时宿主 available 必须仍不低于冻结的 safety reserve，raw identity 必须与 §6.2/§6.4 初次记录一致。

确认点：`M` 在所有证据后、容器启动前签署 `GO-5-production-reclaim=<是/否>`；`I` 逐字复读 context、raw identity、digest、platform、entrypoint、setup allowance 组成、三个 delta 阈值与 pre-pull capacity。

证据：setup allowance 组成/来源/签名、pre-pull capacity、镜像 manifest/inspect、context/socket/raw identity 与 T2 样本。

回退：P4 未完整通过、身份/平台/digest/entrypoint 不符、setup allowance 未定义或未冻结、容量不足、样本缺失或阈值未冻结，均不得执行 reclaim。

### 6.5 按官方 Mac FAQ 执行一次 pin reclaim，并采 T3/S3 证据

执行人：`H`；确认：`M` 已当场 GO；`R` 记录唯一一次命令与退出码。

```bash
# if 条件让 reclaim 非零时仍能记录退出码并继续采集 T3（包括 set -e shell）。
if docker --context "$DOCKER_CONTEXT" run \
  --rm --privileged --pid=host --platform linux/amd64 \
  "$RECLAIM_IMAGE"; then
  RECLAIM_RC=0
else
  RECLAIM_RC=$?
fi
printf '%s\n' "$RECLAIM_RC" > '<EVIDENCE>/reclaim.rc'
SPACE_SAMPLE '<EVIDENCE>/T3.json'
df -Pk "$RAW" > '<EVIDENCE>/T3-df.txt'
```

- 这是官方 FAQ reclaim 入口的 digest/platform 固定版，只执行一次。无论命令成功/失败都采一次 T3；不得自动重试，不得改跑未 pin 镜像或 P5 apply。
- 立即复核 raw identity 未改变，并计算：`raw_delta = T2.raw_allocated_bytes - T3.raw_allocated_bytes`、`used_delta = T2.host_used_bytes - T3.host_used_bytes`、`available_delta = T3.host_available_bytes - T2.host_available_bytes`。三项必须分别达到 §6.4 冻结的阈值，不能互相抵扣。
- 真实记录可能为下降、持平或上升；本文不预写任何实测方向。同期其他写入导致证据不清也按失败处理，不放宽阈值。
- 即使 reclaim 命令失败或物理证据不足，也要在对象存储可用时做一次 post-reclaim S3 canary；若引擎/S3 已不可用，则记录 `NOT_RUN` 并直接进入恢复判断，不能为补证据反复重启。

post-reclaim canary 沿用 P4 已能加载的同一 S3 配置和 bucket，使用 create-only PUT、逐字节 GET、已知 PUT 成功后的 DELETE；输出不得含 endpoint 凭据、签名 URL 或 key 内容：

```bash
"${HOST_UV[@]}" python - <<'PY'
import hashlib, json, os, uuid
import boto3
from botocore.config import Config
from server.app.storage import load_s3_settings
from server.app.storage.object_writes import put_object_create_only

s = load_s3_settings()
if (s is None or s.bucket != os.environ['EXPECTED_BUCKET']
        or s.endpoint_url != 'http://127.0.0.1:8333'
        or os.environ.get('DOCKER_CONTEXT') != os.environ['EXPECTED_DOCKER_CONTEXT']):
    raise SystemExit('host S3/Docker identity mismatch')
kwargs = {
    'region_name': s.region,
    'config': Config(connect_timeout=10, read_timeout=30,
                     retries={'max_attempts': 1}, signature_version='s3v4'),
}
if s.endpoint_url:
    kwargs['endpoint_url'] = s.endpoint_url
if s.access_key:
    kwargs.update(aws_access_key_id=s.access_key, aws_secret_access_key=s.secret_key)
client = boto3.client('s3', **kwargs)
nonce = uuid.uuid4().hex
key = f'.agent-legion-maintenance/post-reclaim/{nonce}'
payload = hashlib.sha256(nonce.encode('ascii')).digest() * 2
created = False
try:
    put_object_create_only(client, bucket=s.bucket, key=key, payload=payload)
    created = True
    print(json.dumps({'put': True}, sort_keys=True))
    response = client.get_object(Bucket=s.bucket, Key=key)
    body = response['Body']
    try:
        content = body.read(len(payload) + 1)
    finally:
        body.close()
    if content != payload:
        raise RuntimeError('post-reclaim canary content mismatch')
    print(json.dumps({'get_bytes_equal': True,
                      'sha256': hashlib.sha256(payload).hexdigest()}, sort_keys=True))
finally:
    if created:
        client.delete_object(Bucket=s.bucket, Key=key)
        print(json.dumps({'delete': True}, sort_keys=True))
PY
```

PUT 前提失败或 ack 不明时 `created=False`，保留可能存在的对象供人工核查；只有 PUT 明确成功才清理本轮随机 key。GET/比对/DELETE 任一失败均为失败，不自动重试。

确认点：`I` 签署 `reclaim-command=<once/failed>`、`T2-T3=<pass/fail>`、`post-S3=<pass/fail>`；`M` 单独决定恢复服务或 §7 回退。

证据：唯一 run 命令/退出码、T2/T3 JSON 与 df、三项 delta 和冻结阈值、raw identity、post-reclaim PUT/GET/DELETE。

回退：raw identity 改变或 S3 canary 失败，保持 Host/Worker 停写并进入 §7；仅物理空间阈值未达而 S3/身份检查均通过时，可将本项记为维护目标失败并在 `M` 签署后进入 §7 恢复原服务，但不得再次 reclaim 或宣称空间归还成功。

### 6.6 本阶段结果分类

| 条件 | 记录结论 | 下一动作 |
| --- | --- | --- |
| P4、单次 reclaim、三项 T2→T3 硬门、raw identity、post-S3 全通过 | `PRODUCTION_MAINTENANCE_PASS`；不是 P5 隔离验收结论 | §7；#1696 保持打开。 |
| P4 apply 已尝试但任一后置证据失败 | `PRODUCTION_MAINTENANCE_FAIL` | 保持停写至 `M` 决策；不进入 reclaim、不重试。 |
| reclaim 未执行或其任一前置门未过 | `NOT_RUN` / `BLOCKED` | §7 或恢复点；不得补写 pass。 |
| reclaim 已执行但命令/物理证据/S3 任一失败 | `PRODUCTION_MAINTENANCE_FAIL` | 保持停写至 `M` 决策；不重试、不降阈值。 |

## 7. 服务恢复、回退与最终交付

### 7.1 正常服务恢复

执行人：`H` + `W` + `O`；确认：`M` + `I`。

1. 若 Host/Worker 因存储维护停止，先在当前 shell 重跑 §1.0 的 show 断言与显式 export，再按目标版本原生 `make prod-up` 或 Docker `make prod-up docker` 启动；确认 Host/Worker 健康、schema=129、协议 v10、velites 0.6.0、`storage.reachable=true`。
2. 再做一次 admin `database`/`storage` 探测和 S3 只读/小 canary 核对；检查 rehearsal Job、pending spool、node memo 事件与存储日志，无未解释的 failed/running/upload backlog。
3. Host 每次启动会把全部 Workspace 重置暂停。`O` 只能按 §1.1 白名单在控制台逐个点击恢复，或由 `H` 使用已有 admin 会话与 CSRF header 对每个批准 ID 单独调用一次 API；两种部署形态使用同一端点：

   ```bash
   HOST_URL='<HOST>'
   curl -sS --fail -b ./al-cookies.txt \
     -H 'x-agent-legion-request: 1' -X POST \
     "$HOST_URL/api/worker/resume?workspace_id=<approved-workspace-id>"
   ```

   每调用一个 ID 就读回该 Workspace 状态并由 `I` 核对后才处理下一个；不得遍历数据库 ID、不得使用任何全量恢复入口，不得把 rehearsal Workspace 加入白名单。若为本步骤新建 `./al-cookies.txt`，结束必须注销并删除，cookie/token 不进证据。
4. 按窗口前记录逐台恢复 Worker claim；先一台、观察注册/claim/heartbeat/result，再逐台恢复。保留既有 `ramp_up` 配置，不临时提高容量。
5. 观察一个现场约定的稳定窗口，核对无异常失败、重复 execution、`storage_backpressure`、spool 增长或宿主样本 stale。`M` 签署最终服务恢复。

证据：最终版本/健康/schema/存储/Worker 表、恢复白名单与 claim 清单、稳定窗口日志摘要、完整 smoke/维护结论表。

回退：任何恢复检查失败，立即重新暂停受影响 Workspace 并关闭相关 Worker claim；不继续放量，按 §7.2 处理。

### 7.2 恢复与回滚决策

| 场景 | 处置 |
| --- | --- |
| Host 升级前中止 | 保持原 Host 与全部原 Worker，不升级任何独立 Worker。健康核验后由 `M` 决定是否恢复原白名单。 |
| Host/schema 已升级、Worker 滚动前或滚动中失败 | 保持停写与 Host 0.10.0；不做旧 Host 二进制降级、不做 down migration。未升级旧 Worker 保持停止，绝不接触 pending spool；只允许按 §1.4B 启动已预安置的新 Worker 做精确迁移。需要数据恢复时按备份 runbook §2.3 用已验证恢复点整体替换，再按 §2.4 全量核对。 |
| legacy-only 灾难恢复不可避免 | 先暂停全部 Workspace、关闭所有 Worker claim，完成受影响 lease-key 执行后仍不开放新 claim；恢复服务时先前滚到 M184+ Host 与 Worker，再恢复 claims/调度。drain alone 不授权 pre-M184 在线回滚。 |
| S3 快照恢复 | 严格按 runbook“校验→清空→全量上传→下载复核”，禁止反向 `aws s3 sync`；恢复调度前必须执行 `rebind_material_etags.py` dry-run→`--apply` 并处理所有失败。 |
| 卷级冷备份恢复 | `RESTORE_INTO` 先完整 `tar tzf` 再整体替换；ETag 不变，无需重绑。仍须完成 DB 行→对象、vault、skill commit、Worker 与健康核对。 |
| Worker spool 未恢复 | 保留同一 Worker/work_root/pending marker 与 execution identity；Host 不能代传仅存于 Worker 的字节。不得删目录或靠 rerun 丢弃计算结果。 |
| reclaim 后身份或 S3 异常 | 保持 Host/Worker 停止，保留 T2/T3、引擎与 P4 证据；由 `M` 选择上述恢复点流程，不再次 reclaim，不手工清理未知卷/临时文件。 |

恢复只能在同版本或更新代码上进行；恢复后仍需前推 schema，不存在数据库降级通道。恢复点之后写入的内容不得与备份增量合并。所有 `pre_restore` 留存只有在备份 runbook §2.4 全部通过并经 `M` 单独确认后才可删除。

### 7.3 现场结论表（空白待填）

| 阶段 | 结论（PASS/FAIL/NOT_RUN/BLOCKED） | 证据位置（受控本地引用） | `M`/`I` 签名 |
| --- | --- | --- | --- |
| GO-0 发布物/fixture |  |  |  |
| pre-M184 spool A/B 路径与逐台证据 |  |  |  |
| GO-1 冷备份/升级前只读证据 |  |  |  |
| 隔离完整恢复实证（独立可选门） |  |  |  |
| GO-1.5 路径 B 预安置且未注册 |  |  |  |
| GO-2 Host/schema v129 |  |  |  |
| GO-3 Worker fleet |  |  |  |
| S1 健康/schema |  |  |  |
| S2 memo miss→hit 同字节新 `.v` |  |  |  |
| S3 force 真跑 |  |  |  |
| S4 spool 同 execution 恢复 |  |  |  |
| S5 发布包/Share |  |  |  |
| S6 确认卡/lineage |  |  |  |
| S7 标签关键路径 |  |  |  |
| P4 单卷 vacuum |  |  |  |
| 生产 pin reclaim + raw/df/S3 |  |  |  |
| 最终服务恢复 |  |  |  |

## 8. Quality Impact

- **每一步都有执行人确认点**：§1–§7 均指定操作角色、`M` GO 与 `I` 复核；P4 apply 和生产 reclaim 分开授权，任何前置签名都不能自动放行下一步。
- **每一步都有可审计证据**：精确批准 SHA、context show expected/actual 与显式 export、spool A/B 兼容矩阵、升级前只读备份与独立隔离恢复证据、版本/协议/schema、memo 零执行+字节+`.v`、force 新执行、spool 同身份恢复、包/确认卡/标签 lineage、宿主配置、setup allowance、P4 revision、T2/T3 raw/df 与 post-S3 均有明确判据和留存位置。
- **每一步都有停止/回退条件**：备份不可用、空间不足、身份不符、备份未验证、命令或后置证据失败都停止；旧 Worker 不得在 v10 Host 上恢复 pending，正常恢复只按原白名单逐 Workspace 渐进放量，数据恢复与协议回退只引用现行 runbook。
- **不扩大验证结论**：本文不预写 raw/df 下降，不把 P4 成功当宿主空间归还，不把生产 reclaim 当 P5 隔离验收，不宣称 transcribe/PCM/#1728，不关闭 #1696。
- **变更风险受控**：仅专用 rehearsal 数据可写；单一 P4 volume、单次 pin reclaim、单次 S3 故障注入；无自动重试、无阈值放宽、无生产 GC/prune、无第二 macOS 用户、无秘密或生产规模入文档。
- **开源卫生**：具体维护时间、实例/用户/context 绑定、真实宿主路径与执行证据只留受控的非 tracked 操作单；tracked 模板仅保留待填写变量、通用步骤与安全判据。
