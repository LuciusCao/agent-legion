本版 Worker 配套「工作流输入与 Agent 能力」主题：协议升至 v9，支持把 run/job 冻结的单个普通材料按精确 hash/size 物化为 velites Agent 的只读输入；配套 velites 0.5.13 新增 opt-in `read_media` 图片工具与多模态 provider 消息。深记录见主仓 release：https://github.com/LuciusCao/agent-legion/releases/tag/v0.9.1

### 升级注意
- **三件套与顺序：** 先升级 Host 至 agent-legion v0.9.1 并确认健康，再逐台升级 Worker 至 worker-v0.9.1、配套 velites-v0.5.13；三条线均有实际源码差异，不沿用旧 Worker/velites。
- **协议 v9：** v9 Worker 需要 v9 Host；pre-v9 Worker 的未声明材料 Agent 任务和既有能力不受影响，声明 `material: true` 的 Agent 任务保持 queued，直到有 v9 Worker，不会静默忽略材料。共享资源的 v7 特性门禁继续有效，不应通过提高 `min_protocol_version` 模拟功能门禁。
- **备份与回滚：** 升级前按主仓备份 runbook 保存 PostgreSQL、完整对象存储、vault、配置、skill 与 Worker 状态；schema 从 v112 前推到 v118 且只向前，回滚须停写并整体恢复匹配备份。
- **安装与产物：** 一键安装默认钉到 worker 0.9.1 / velites 0.5.13，须等 Worker 双架构镜像与 velites 三平台产物可用后执行；重复安装保留控制卷、模型配置、显式资源 limits 与 pending upload。`read_media` 是图片能力，不等同于音视频读取，视觉理解要求模型实际支持图片输入。

**Full Changelog**: https://github.com/LuciusCao/agent-legion/compare/worker-v0.9.0...worker-v0.9.1
