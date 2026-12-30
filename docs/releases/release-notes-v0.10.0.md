本版完成「执行可靠性与节点结果复用」主题：支持矩阵内的 code 节点可按精确执行身份复用产物，Worker 上传具备持久暂存与恢复能力，并交付 Agent 长任务压缩、发布包/共享包管理、Job 标签和跨 workspace 连续操作。完整工程记录见 `CHANGELOG.md` 的 0.10.0 段。

### Added
- 节点结果精确复用（#1697）：显式 opt-in 且通过静态支持判定的非分片 code 节点，在代码、输入精确字节和有效配置不变时可复制权威产物并完成节点，不派 Worker、不启动沙箱、不调用业务外部服务；重跑可强制重算，界面展示命中来源与 miss/defer 等操作历史。
- 发布包与共享包生命周期（#1664/#1683）：源端撤回、目标端删除、源包 tombstone 与零引用回收接入管理界面，历史 job 和 replay 保持可追溯；发布包编号可复制检索，批量打包支持可选批次名。
- Job 标签（#1676）：支持中文标签、颜色、批量修改与持久化筛选，权限、分页、计数和重复提交语义完整。
- Studio 跨 workspace 与节点发布（#1657/#1659/#1661/#1663）：同一会话可按实时权限读取目标 workspace，连续完成 Share→运行双门→Worker 执行；节点代码可在原对话中经确认卡发布，活动请求去重且仅 owner 可确认。
- velites 长任务与工具能力（#1671/#1684/#1665）：新增 opt-in 上下文摘要压缩、按字段值定位的原子 JSON patch，以及 `input: ["text", "image"]` 模型声明；压缩默认关闭，图片能力仍 fail-closed。
- Worker 产物恢复（#1361/#1695/#1701，协议 v10）：Agent 产物直传与权威清单链路已复核，对象存储短暂不可用可进入本地持久 spool 并经心跳刷新后续传，保留已完成计算；流中断按可重试存储错误处理。
- 宿主存储运维（Refs #1696）：新增宿主真实水位观测、可选背压、不可达对象清理、单卷 vacuum 和隔离 Docker.raw 验证工具；默认背压仅观测。

### Changed
- Host 本地 CAS 生命周期（#1695）：完成 job 的冗余本地引用在严格条件下释放，本地副本回到可淘汰缓存定位，权威对象与历史输入保护不变。
- 打包完成体验（#1675）：完成时不再自动下载，用户仍可主动下载同一产物。

### Fixed
- Agent 模型调用可靠性（#771/#1653/#845）：OpenAI-compatible 正确使用单次输出上限，generic 流中 transient 错误进入有界重试，可证明的终态模型错误不再被裸 `Agent process exited 1` 覆盖。

### 升级注意
- **数据库与备份：** v0.9.1/schema v118 可直升本版 schema v129，迁移只向前。升级前按 `docs/backup-restore-runbook.md` 备份 PostgreSQL、完整对象存储、vault、部署配置、skill root、本地唯一副本与 Worker 状态/spool；回滚须停写并整体恢复匹配版本，不得让旧二进制直接读取 v129 数据。
- **三件套与协议 v10：** 本次发布 `v0.10.0`、`worker-v0.10.0`、`velites-v0.6.0`。升 Host 前唯一受支持路径是在旧 Host/Worker 上暂停新 claim 并 drain pre-v10 pending spool，逐台取得空 `upload_pending.json` marker 扫描及同一观测点 `upload_queued_count=0`、`upload_active_count=0`；任一台无法 drain 或有残留即 NO-GO。全部清零后按握手 Host-first 升级，新 Worker 不得再接收遗留 pending。停 Worker 冷备份或仅安置 v10 文件不保全原 lease，不是 pending 迁移路径。v10 Worker 连接 v9 Host 会注册失败并退出码 2；旧 Worker 在 v10 Host 上不能执行 pending legacy spool 恢复，memo hit 与上传 refresh 也不在混合车队承诺内。
- **回滚限制：** 协议 v10 lease staging 启用后，在线车队不得直接回到 pre-v10；legacy-only 灾难恢复须先暂停调度与 claims、完成受影响 lease-key 执行并保持新 claims 关闭，再前滚到 v10+ 后恢复，不能只靠 drain。
- **Memo 边界：** 仅支持矩阵内的精确字节复用；Agent、quality replay、分片、RMW 等形态不适用，也不承诺 PCM/媒体语义等价、下游选择性失效、历史 backfill 或缓存管理。来源或存储状态未知时 defer，不自动重算。
- **velites 配套：** 上下文压缩与 JSON patch 都要求新二进制；压缩还需 Host/Worker 同步升级以保留事件和摘要计量，`input` 声明也要求 velites 0.6.0。
- **存储维护边界：** #1696 的代码、故障注入和 runbook 已交付，真实 Docker.raw/宿主 df 归还验收尚未完成，issue 保持 open；本版不构成生产 vacuum/reclaim 授权，S3 删除、vacuum 或 VM 内 df 改善不等于宿主空间已回收。
- **一键安装与 frontend：** 安装器与 standalone/pull Compose 默认钉到 worker 0.10.0 / velites 0.6.0，须等双架构 Worker 镜像和 velites 三平台产物可用后执行；frontend 保持独立 0.4.0-alpha。
- **发布前置：** 候选合并后必须对合并后的 main 精确 SHA 再跑 Nightly Gate 并全绿，再创建三个 tag 与 Releases；本候选流程不创建 tag/Release，也不执行生产部署。

**Full Changelog**: https://github.com/LuciusCao/agent-legion/compare/v0.9.1...v0.10.0
