本版 Worker 配套 Artifacts Release：协议升至 v7，支持按 run/job 冻结 pin 下载并逐文件核验共享资源，签名 URL 不进入节点沙箱或日志；同时收口结果恢复、租约代次、上传证据与 Provider 鉴权错误归因。配套 velites 0.5.12 修正 Linux 沙箱 `/tmp` 与嵌套 read root 的挂载顺序。深记录见主仓 release：https://github.com/LuciusCao/agent-legion/releases/tag/v0.9.0

### 升级注意
- **三件套与顺序：** 先升级 Host 至 agent-legion v0.9.0 并确认健康，再逐台升级 Worker 至 worker-v0.9.0、配套 velites-v0.5.12；三条线均有实际源码差异，不沿用旧 Worker/velites，也不创建空组件版本。
- **协议 v7：** v7 Worker 对 v6 Host 注册握手失败并退出；Host v0.9.0 下 pre-v7 Worker 的共享资源 code claim 被准入与描述符复核拒绝并保持 queued，未声明资源的节点不受该门影响。一般最低 Worker 仍为 worker-v0.7.4，但共享资源远程执行必须使用 worker-v0.9.0/v7，推荐三件套同版。
- **备份与回滚：** 升级前按主仓备份 runbook 保存 PostgreSQL、整个对象存储 bucket、vault、配置、skill 与 Worker 状态；schema 从 v104 前推到 v112 且只向前，回滚须停写、整体恢复匹配备份并同时回滚 Host/Worker，不得让旧 Worker 直读新 Host 或 v112 数据。
- **存储与安装：** 发布包 Share 和共享资源要求 S3 兼容后端支持条件 PUT/CopyObject、ETag 与复制后 hash/size 核验；SeaweedFS 4.45 已实测，RustFS 这些条件语义仍待验证。一键安装默认钉到 worker 0.9.0 / velites 0.5.12，须等 Worker 镜像与 velites 三平台产物可用后执行；重复安装保留控制卷、模型配置、显式资源 limits 与 pending upload。
- **发布前置：** 候选合并后的 main 精确 SHA 必须先另跑 Nightly Gate 并全绿，再创建 `worker-v0.9.0` 等三件套 tag/Releases；旧 main 的 Nightly 结果不能替代，本流程不执行生产部署。

**Full Changelog**: https://github.com/LuciusCao/agent-legion/compare/worker-v0.8.6...worker-v0.9.0
