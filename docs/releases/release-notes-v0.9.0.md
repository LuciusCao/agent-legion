本版合并交付 0.8.7–0.8.9 已完成但未单独发布的变化与 Artifacts Release：发布清单、不可变发布包、跨 workspace 分享、共享资源和目标批量运行形成可追溯链路，Studio Agent 跨 workspace 操作继续受当前用户权限与人工确认约束。Host/main 与 Worker 落版 0.9.0，velites 落版 0.5.12；完整工程记录见 `CHANGELOG.md` 的 0.9.0 段。

### Added
- Workspace 发布清单与不可变发布包（#120、#61，schema v108/v109）：按预声明范围冻结 jobs、workflow revision 和逐产物版本/hash，同步与异步打包共用冻结快照，历史包可下载、重建和审计；打包不再删除 `source.mp4` 或其他源文件。
- 不可变包生命周期 UI（#120）：包列表和详情支持按权限锁定、解锁、删除与失败项重试，viewer 保持只读；锁定只禁止删除，下载、Share 和 retry 仍可用，retry 创建新包而不改原包。
- 跨 workspace 发布包 Share（#1548，schema v110）：ready 包复制为目标 workspace 的普通 material/bundle，保留来源 package/job/artifact 版本与 hash；真实远程 Worker 链路已验证目标 job 字节和来源关系。
- Shared Resource Package（#1553，schema v107、Worker 协议 v7）：不可变资源版本、显式授权与 workspace selection 在 run 受理时冻结，Host/v7 Worker 按 pin 物化并逐文件核验；首版使用稳定 `resource_id`，不包含原 alias 方案、资源市场或自动升级订阅方。
- 发布包到目标 workflow 的批量展开（#1565，schema v111）：通用 run item 参数、planning/resume、目标标题和 source→target lineage 打通 UI/API/MCP；轻量连贯测试覆盖 1000 个源 jobs 展开为 3000 个目标 jobs，不构成视频转码、大模型或生产性能认证。
- Studio Agent 跨 workspace 能力（#1569，schema v112）：按当前成员角色提供受限读取与 action request，发布、Share、planning/resume 等副作用必须经过 full-session 人工确认和 CAS；viewer 写副作用为零，目标 DTO 不暴露本地路径、存储 key、签名 URL 或 secret。
- 节点失败策略与重跑规划（Refs #9）：节点可声明 `on_failure` / `failure_default`，preview、同步执行和异步 feeder 使用同一 planned-target 规划；多上游确认 UI 仍暂停，本项不关闭 #9。
- 执行配置与治理增强：quality replay 可冻结精确 skill commit（#322），Studio 可编辑自含 agent 节点的 `config_schema`（#1135），开发 seed 可复制材料与 job 产物对象（#380）。

### Changed
- Workflow 顶层 `execution` 默认块退役（#805，schema v105）：迁移把存量 defaults 物化到节点后，新的 authoring 只接受节点级执行配置；旧 stored revision/job snapshot 仅经只读兼容层保留冻结语义。
- capability 与历史 Agent 定义退役继续推进（Refs #440/#936）：code 与自含 agent 节点允许空 capability，新增 revision 不再写 route，历史 Agent 人类写 API 和设置目录已移除；兼容字段、历史只读数据、replay resolver 与 routes 表仍保留，两项 Epic 均未完成。
- 任务中心流式批量操作增加「选择计算中」状态（#1501），选择尚未发现完成时不再用跳动的分母误导进度。

### Fixed
- 成员 MCP 鉴权并发（#1593）：session/workspace 权限数据库查询移出 ASGI event loop，admin 与非 `tools/call` 快路径不进入线程，授权仍先于工具执行。
- Planning reset 代次（#1598）：reset 绑定调用方观察的 `planning_attempt` CAS，过期请求零副作用且显式冲突，不再复用失败 planning job 或覆盖更高代次。
- 发布清单兼容（#120）：v108 自动回填的旧通用文件按源 job 保持可选，active/用户显式声明仍为必需；缺失旧通用文件不再让有效自定义产物整包失败。
- Worker 结果恢复（#1170、#1350）：恢复上报绑定租约与执行代次，保留已成功 run 的结果准备结论并清理隔离旧证据，不再因恢复目录缺失把有效结果误判失败。
- 审批与执行容量（#402，schema v106）：饱和或零 Agent 容量时审批门在写前正确 park，不提前 pass，也不占用不存在的执行容量。
- velites Linux 沙箱（0.5.12）：调整 `/tmp` tmpfs 与其下嵌套只读/可写 root 的挂载顺序，保留声明的读取与写入边界。

### Security
- Studio 只读豁免限定 HTTP 方法（#1594）：scoped editor 的 `PUT node-prompt` 返回 403 且草稿不变，合法 POST 预览与 admin 行为保持可用，未知方法及 non-member 继续 fail-closed。
- 成员 Studio 宿主机终端默认拒绝（#1600）：在 grant 消费和进程创建前按当前角色关闭直接 ACP terminal 通道，admin 行为不变；角色降级、读取失败、resume 与自动批准都不能绕过。
- 跨 workspace 会话与下载脱敏（#1569、#1553）：封闭 session/preview/local staging 越权路径，共享资源、普通 material 与 bundle 下载异常及日志不泄露签名 URL 或凭据。

### 升级注意
- **数据库：** 正式升级路径为 v0.8.6/schema v104 → v0.9.0/schema v112；Host 启动依次执行 v105 节点执行 defaults 物化、v106 审批容量元数据、v107 共享资源、v108 发布清单、v109 不可变包、v110 包分享、v111 run expansion、v112 Studio action request 迁移，只向前且无 down migration。0.8.7–0.8.9 的未发布变化全部并入本版，不补建历史 tag/Release。
- **备份与回滚：** 升级前按 `docs/backup-restore-runbook.md` 对 PostgreSQL、整个对象存储 bucket、vault key、部署配置、skill root 及实例特有的本地唯一副本做同一维护窗口备份；新增 `release-packages/` 与 `shared-resources/` 前缀也在 bucket 备份范围内。回滚须停写并整体恢复与旧版本匹配的备份，Host/Worker 一起回滚，不得让旧二进制直接读取 v112 数据。
- **三件套与协议：** 本次发布 `v0.9.0`、`worker-v0.9.0`、`velites-v0.5.12`，三条线均有实际源码差异。先升级 Host 并确认健康，再逐台升级 Worker 与 velites；Worker 协议升至 v7，v7 Worker 对 v6 Host 注册会失败，pre-v7 Worker 的共享资源 code claim 保持 queued，未声明资源的节点不受该门影响。一般最低 Worker 仍为 worker-v0.7.4，但共享资源远程执行明确要求 worker-v0.9.0/v7，推荐同版配套。
- **对象存储后端：** 发布包 Share 与共享资源依赖非空 ETag、GET 原子快照、签名 `If-None-Match: *` 条件 PUT、带 `x-amz-copy-source-if-match` 的条件 CopyObject，以及复制后 HEAD/GET 的 size/SHA256 核验；SeaweedFS 4.45 已有实测，RustFS 上述条件语义仍待验证，未完成验证前不得把本版这些能力切换到该后端。共享资源首版不自动物理删除已发布对象或失败残留。
- **一键安装：** `scripts/install-worker.sh` 与 standalone/pull Compose 默认钉到 worker 0.9.0 / velites 0.5.12；须等对应 Worker 镜像和 velites 三平台产物可用后再按默认版本安装或升级，现有控制卷、模型配置、显式资源 limits 与 pending upload 继续保留。
- **frontend：** 独立版本线保持 0.4.0-alpha，不随仓库三件套锁步 bump，也不单独发布 npm 包。
- **发布前置：** 候选合并后必须在合并后的 main 精确 SHA 上另跑 Nightly Gate 并全绿，再创建三个非空 tag 与 Releases；旧 main 或候选分支的 Nightly 结果不能替代，本候选流程不执行生产部署。

### 已知后续
- **#440/#936：** capability 兼容字段、历史 Agent 只读/replay、route-less legacy fallback 与 routes 表退役仍未完成，本版不关闭 Epic。
- **#9：** 后端/API 已交付，多上游 planned-target 的确认前 UI 与真实 UI 验收仍暂停，本版不宣称整项完成。
- **Artifacts 后续边界：** 出站 connector、共享资源 alias/自动物理 GC/大对象零复制不在本版；Artifacts issue 与 milestone 不在候选 PR 中提前关闭。
- **原生 Linux：** #39/#1049 的原生非 root systemd、宿主安全策略与真实 Host/Worker 迁移回滚验收仍未完成。

**Full Changelog**: https://github.com/LuciusCao/agent-legion/compare/v0.8.6...v0.9.0
