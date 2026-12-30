本版 Worker 配套「执行可靠性与节点结果复用」主题：协议升至 v10，产物上传改用 lease 绑定的 staging 身份，支持对象存储短暂不可用时的本地持久 spool、心跳刷新 presigned spec 与恢复补传，并收窄流式存储错误归因；配套 velites 0.6.0 提供 opt-in 上下文压缩、JSON 定向 patch、模型输出上限与流中错误重试改进，以及常规图片输入模态声明。深记录见主仓 release：https://github.com/LuciusCao/agent-legion/releases/tag/v0.10.0

### 升级注意
- **三件套与升级路径：** 升 Host 前唯一受支持路径是在旧 Host/Worker 上暂停新 claim 并 drain 每台 Worker 的 pre-v10 pending spool，逐台取得空 `upload_pending.json` marker 扫描及同一观测点 `upload_queued_count=0`、`upload_active_count=0`；任一台无法 drain 或有残留即 NO-GO。全部清零后按握手 Host-first 升级，新 Worker 不得再接收遗留 pending。停 Worker 冷备份或仅安置 worker-v0.10.0 与 velites-v0.6.0 文件不保全原 lease，不是 pending 迁移路径。v10 Worker 连接 v9 Host 会注册失败并退出码 2；旧 Worker 在 v10 Host 上不能执行 pending legacy spool 恢复，memo hit 与上传 refresh 不属于混合车队承诺。
- **备份与回滚：** 升级前按主仓 runbook 保存 PostgreSQL、完整对象存储、vault、配置、skill、本地唯一副本与 Worker 状态/spool；schema 从 v118 前推到 v129 且只向前，回滚须停写并整体恢复匹配备份。v10 lease staging 启用后不得在线回到 pre-v10；legacy-only 灾难恢复须暂停调度和 claims、完成受影响 lease-key 执行并保持新 claims 关闭，再前滚到 v10+ 后恢复。
- **Memo 与旧 Worker：** 精确 memo 仅覆盖静态支持矩阵内显式 opt-in 的非分片 code 节点，要求代码、输入字节和有效配置一致；Agent、quality replay、分片、RMW 等形态不适用，PCM/媒体语义复用和下游选择性失效不在本版承诺内。
- **velites 配套：** 上下文压缩需要 Host、Worker 与 0.6.0 二进制同步升级，旧二进制会拒绝新 flag，旧 Host/Worker 也不能完整保留事件与摘要计量；JSON `op=patch` 和 `input` 模态声明同样要求 0.6.0。
- **安装与产物：** 一键安装默认钉到 worker 0.10.0 / velites 0.6.0，须等 Worker 双架构镜像与 velites 三平台产物可用后执行；重复安装不主动删除控制卷、模型配置、显式资源 limits 或 pending upload 文件，但文件保留不构成 pending 迁移路径，升 Host 前仍须完成上述 drain 清零，不能 drain 即 NO-GO。宿主背压默认仅观测，真实 Docker.raw 归还仍未完成环境验收，本版不授权生产 vacuum/reclaim。

**Full Changelog**: https://github.com/LuciusCao/agent-legion/compare/worker-v0.9.1...worker-v0.10.0
