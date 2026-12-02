# Artifact handoff 示例

这个示例只使用平台通用能力，不包含视频、语言或特定业务系统概念。

- 源 workflow 接收两段文本，各产生一个包含 `source_result.json` 的 Job。
- 不可变发布包经 **Share to Workspace** 进入目标 Workspace，冻结源 Job、artifact 版本与字节 hash。
- 目标 start 声明通用 `run_expansion`。`prepare.py` 从共享包读取来源 Jobs，按节点 `config_schema` 中的 `variant_count` / `variant_prefix` 生成参数变体，并为每条 descriptor 自动生成 `第 N 项 · <variant_prefix>` 可读标题。
- 默认两个来源 Jobs × 三个变体 = 六个目标 Jobs。`consume.py` 对每个接收的 `source_result.json` 重算 SHA-256，并把 hash 与该条目的 `params` 写入 `output.json`；示例专用 `consume_delay_seconds` 默认 0，仅用于真实验收时控制 running 观察窗口，不影响标题或身份。
- UI 在确认前以标题为主名称、来源 Job ID 为次要信息分页展示条目和参数；确认后的 Jobs 与 Job 详情沿用同一标题，不同来源的重复标题不影响身份或去重。Job 详情同时显示来源 Workspace、发布包、Job、revision、artifact 版本与 hash，不显示内部 planning run、bundle 或 manifest 身份。

## 文件

- `source-workflow.yaml` / `produce.py`：轻量源 workflow。
- `target-workflow.yaml` / `prepare.py` / `consume.py`：展开与消费 workflow。
- `../../frontend/e2e/smoke-run-expansion.spec.ts`：通过真实 API、代码执行、对象存储和浏览器验证完整链路。
- `../../scripts/e2e/run_expansion_environment.py`：隔离验收环境的初始化、运行与清理入口。

示例配置需要先在目标 Workspace 保存，再创建运行；运行会冻结当时的配置。重复提交同一共享包与同一冻结配置返回同一 run；修改 `variant_prefix` 等配置并保存后创建会得到独立的待确认预览，确认前不会生成该预览的目标 Jobs。源 Job 后续 rerun 不改变已经分享的输入。
