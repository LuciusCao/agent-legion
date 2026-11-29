# Artifact handoff 示例

这个示例只使用平台通用能力，不包含视频、语言或特定业务系统概念。

- 源 workflow 接收两段文本，各产生一个包含 `source_result.json` 的 Job。
- 不可变发布包经 **Share to Workspace** 进入目标 Workspace，冻结源 Job、artifact 版本与字节 hash。
- 目标 start 声明通用 `run_expansion`。`prepare.py` 从共享包读取来源 Jobs，并按节点 `config_schema` 中的 `variant_count` / `variant_prefix` 生成参数变体。
- 默认两个来源 Jobs × 三个变体 = 六个目标 Jobs。`consume.py` 对每个接收的 `source_result.json` 重算 SHA-256，并把 hash 与该条目的 `params` 写入 `output.json`。
- UI 在确认前分页显示条目和参数；Job 详情显示来源 Workspace、发布包、Job、revision、artifact 版本与 hash，不显示内部 planning run、bundle 或 manifest 身份。

## 文件

- `source-workflow.yaml` / `produce.py`：轻量源 workflow。
- `target-workflow.yaml` / `prepare.py` / `consume.py`：展开与消费 workflow。
- `../../frontend/e2e/smoke-run-expansion.spec.ts`：通过真实 API、代码执行、对象存储和浏览器验证完整链路。
- `../../scripts/e2e/run_expansion_environment.py`：隔离验收环境的初始化、运行与清理入口。

示例配置需要先在目标 Workspace 保存，再创建运行；运行会冻结当时的配置。重复提交同一共享包与同一冻结配置返回同一 run，源 Job 后续 rerun 不改变已经分享的输入。
