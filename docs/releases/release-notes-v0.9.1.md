本版完成「工作流输入与 Agent 能力」主题：批量任务操作更易用，Agent 可直接读取普通材料与图片，跨 workspace 定向创作和会话内 Home 切换形成闭环，Studio 的发布与高风险操作采用统一确认交互。完整工程记录见 `CHANGELOG.md` 的 0.9.1 段。

### Added
- 批量任务操作（#1589）：合并批量审批/终止，保留状态感知的暂停/继续、筛选与跨页排除、逐 job 结果和 More 菜单，不再把未知选择数量显示成精确值。
- Agent 普通材料输入（#1614，Worker 协议 v9）：start 后直连的 velites Agent 可声明读取当前 job 的一个普通 material，无需代码节点逐层转发；身份、hash/size 和只读边界在 Host/Worker 双侧核验。
- velites 图片输入（#1603）：新增 opt-in `read_media`，将 PNG/JPEG 等白名单图片作为真正的多模态内容发送给 OpenAI-compatible 或 Anthropic provider，保留文本工具与未启用 workflow 的既有行为。
- 跨 workspace 定向创作与 Home 切换（#1636）：Agent 按当前用户权限读取其他 workspace，经人工确认写入目标内容；会话可切换创作 Home，保留历史与 ACP 上下文，并支持 A→B→A。

### Changed
- 统一 Studio 确认交互（#1639）：Workflow、节点代码、发布清单与 Agent 定向写入统一为「操作→确认框→结果」，协议字段和内部 ID 不再成为普通用户的操作步骤。
- 发布包目录可读性（#1622）：按 job 标题组织内容，处理重名、分隔符与 Windows 保留名称，保留稳定身份供审计与恢复。
- 移除 Workspace「默认实体类型」（#1613）：下线已废弃的 dropdown 与 `default_entity` 遗留配置链路。

### Fixed
- 筛选后的批量审批（#1588）：筛选全选、明确选择和排除集合保持一致，不再把有效选择误判为空。
- Home 切换的并发与恢复（#1636）：旧启动失败、回调或 token 不再破坏后续会话；启动异常会回收旧进程和 token，失败 intent 使用新身份重试，而不是把重放快照当成成功。

### Security
- Workspace Skill 路径归属（#1641）：阻止通过仓库根 symlink 读取其他 workspace 的技能。
- 跨 workspace 操作继续按实时角色、会话所有权和人工确认执行；viewer、撤权用户、旧 token 与 scoped 写旁路均被拒绝。

### 升级注意
- **数据库与回滚：** v0.9.0/schema v112 可直升本版 schema v118；迁移只向前。升级前按 `docs/backup-restore-runbook.md` 同时备份 PostgreSQL、完整对象存储、vault、部署配置、skill root 与本地唯一副本；回滚须停写并整体恢复匹配版本，不得让旧二进制直接读取 v118 数据。
- **三件套与协议：** 本次发布 `v0.9.1`、`worker-v0.9.1`、`velites-v0.5.13`。先升 Host 并确认健康，再逐台升 Worker 与配套 velites。v9 Worker 需要 v9 Host；旧 Worker 的既有任务仍可运行，但声明 `material: true` 的 Agent 任务会等待 v9 Worker，不会静默漏读材料。
- **能力边界：** `read_media` 当前面向图片，不代表音频或视频理解；视觉语义仍要求所选 provider/model 真正支持图片输入。
- **一键安装：** 安装器与 standalone/pull Compose 默认钉到 worker 0.9.1 / velites 0.5.13；须等双架构 Worker 镜像和 velites 三平台产物可用后执行，既有控制卷、模型配置、资源限制与 pending upload 继续保留。
- **frontend：** 保持独立 0.4.0-alpha 版本线，不随本版锁步 bump。

**Full Changelog**: https://github.com/LuciusCao/agent-legion/compare/v0.9.0...v0.9.1
