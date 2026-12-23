# 示例 workflow 资源：education_video_problems_generation

本目录是开源仓库自带的极简示例 workflow（教学视频脚本 + 题目生成）的全部
业务侧资源，与生产业务无关、可直接公开：

- `education-video-problems-generation/`：10 个通用中小学数学知识点
  markdown，是示例 intake 节点（`intake_knowledge_points`）的输入素材。
  绑定示例 workflow 的 workspace 会把这些文件播种为**示例材料**
  （seed-if-absent，需实例配置 `AGENT_LEGION_S3_*` 对象存储；未配置则
  跳过并记 warning，可后续手动上传），intake 节点从 job 的材料输入
  （`ctx.material`）读取 markdown——每个材料一个 job。
- `skills/`：4 个示例 agent skill（`write-script` / `review-script` /
  `generate-questions` / `review-questions`），随仓库版本化。每个 skill
  自带分层契约四件套：`SKILL.md`（任务指令）、根目录 `contract.yaml`
  （机器契约，#542 起 normative 位置）、`references/output-contract.md`
  （语义散文与示例）、`scripts/validate_output.py`（跨文件/业务规则
  兜底）。运行
  `make import-demo` 把它们导入本机 skill root 下的
  `~/.agents/skills/education-video-problems-generation/`
  并逐个 `git init` + 打 tag `v1.0.0`，随后把该 tag 解析的 commit
  写入 skill lock（多值锁，按 (skill, ref) 逐项冻结），并在尚无
  demo workspace 时创建和 seed 一个（幂等，不覆盖已有改动）。

skill 内容绑定在节点上（#76）：示例 DAG 的 4 个 agent 节点在定义里声明
`skill: {key: education-video-problems-generation/<name>, ref: v1.0.0}`
（随 revision 版本化、随 intake 冻结进 job 快照），内置 demo Agent 定义
自身不再携带 skill。升级 skill 的流程：在 skill root 下的本地 skill 仓库
（`~/.agents/skills/education-video-problems-generation`）改内容并打新 tag
→ 把节点 `skill.ref` 指向新 tag（Studio 编辑草稿并发布）→ 首次 dispatch
自动解析该 ref 并把 commit 冻结进锁。节点 ref 为 `latest`（空 ref 归一为
它）时跟随仓库 HEAD：每次 dispatch 现场解析、永不入锁。重解析已 pin 的
ref 走 `make skills-lock`（遍历锁内已有条目）。

示例 DAG（`server/app/workflows/builtin_demo.py` 的
`education_video_problems_generation`；`server/app/workflows/builtin.py`
只是装配入口，把 demo 定义挂进 `BUILTIN_WORKFLOW_DEFINITIONS`）：
intake_knowledge_points → write_script → review_script →
generate_questions → review_questions → publish_content（模拟入库，
不发网络请求）。

跑通示例还需要：`make import-demo` 已执行，并在 Studio 里逐个 agent 节点配置
`execution.provider` / `execution.model`（Studio 会按节点 runtime 给出在线
Worker 上报的可用 provider/model 选项），同时开启 workspace 自动调度和
Worker claim。

两个 code 节点（intake/publish）的出厂代码在绑定示例 workflow 时发布为
workspace 作用域 node_code 版本（seed-if-absent，源自 `workflow_nodes/` 的
git 评审文件）；它们与其他 code 节点一样在 velites 沙箱内执行（#96），
因此运行示例的 Host 需要 velites 二进制在 PATH（或用
`scripts/ensure-velites.sh` 安装到 `data/bin/`）且 macOS `sandbox-exec` /
Linux `bwrap` 可用。

## Agent 长上下文与确定性工作

需要完整历史逐字保真的 agent 任务（例如逐段教学改编、审计证据保留）应在节点的
`config_schema` 中声明压缩配置，并在 `config` 中显式关闭；未声明这些键的旧节点与旧
quality replay 也保持默认 off。以下是在既有 agent 节点上新增的两个配置块：

```yaml
config_schema:
  properties:
    context_compaction_mode: {type: string, enum: ["off", "summary"], default: "off"}
    context_compaction_trigger_tokens:
      type: integer
      minimum: 1
      maximum: 18446744073709551615  # u64
    context_compaction_keep_turns:
      type: integer
      default: 3
      minimum: 1
      maximum: 4294967295  # u32
config:
  context_compaction_mode: "off"
```

长任务确需 `summary` 时，必须同时声明并配置正整数
`context_compaction_trigger_tokens`；`context_compaction_keep_turns` 与
`context_compaction_failure_policy` 可选。它们都随 intake 冻结，不标
`runtime_mutable`。摘要会改变模型所见历史，不能用作逐字保真模式。

段 id/时间戳对齐、格式转换、模板渲染、hash、规则校验等确定性工作优先写成 `code`
节点，用代码和测试保证结果；agent 节点负责需要判断或生成的部分，不要靠增加 agent
轮次或上下文压缩实现机械一致性。

## Artifact handoff（通用跨 Workspace 展开）

`artifact-handoff/` 提供轻量源/目标 workflow 与代码，验证不可变发布包分享、配置驱动展开、通用 params 和来源追踪。默认两个源 Jobs 展开为六个目标 Jobs，`prepare.py` 同时为每条 descriptor 生成 `第 N 项 · <variant_prefix>` 可读标题；不同来源可使用相同标题，身份与去重仍由来源和 params 决定。示例不包含任何视频、语言或专用业务概念。文件与发布方式见 [artifact-handoff/README.md](artifact-handoff/README.md)。

### 隔离验收环境

```bash
# 初始化：独立 PostgreSQL 数据库、随机端口、独立 SeaweedFS bucket 与运行期数据目录
uv run python scripts/e2e/run_expansion_environment.py init

# 应用新版本并复用现有 URL、账号、数据库与 S3 数据
uv run python scripts/e2e/run_expansion_environment.py refresh

# 查看 URL、登录方式与预置 run（密码只存在于未跟踪的运行期 environment.json）
uv run python scripts/e2e/run_expansion_environment.py status

# 停止进程与 S3 容器，清空专用数据库并删除运行期数据
uv run python scripts/e2e/run_expansion_environment.py cleanup
```

`init` 在已有健康环境时直接返回同一 URL，不重复播种；需要全新环境时先执行 `cleanup`。环境强制使用独立 S3 容器，因此需要 Docker，不复用开发或生产 bucket。预置数据包括：

- `handoff_source` / `handoff_target` 两个 workspace、两个已完成源 Jobs 和不可变发布包分享；
- 来源与目标资源库中的 M45 共享资源「验收共享规则」；
- 目标 Task Center 中一个 `awaiting_confirmation` run，包含 2 × 3 共 6 条带可读标题的可分页预览条目；
- admin、editor 与 viewer 三个运行期账号。editor 可在目标 workspace 使用配置驱动展开 UI；viewer 可读取来源、items 与 Job lineage，但不能创建 run，Task Center 不显示确认/暂停/取消按钮。

`refresh` 复用已有数据，不会清理或确认待确认 run。需要保留新的验收现场时，在目标 workspace 修改 `variant_prefix`、保存配置后创建运行即可得到独立待确认预览；不点击「确认并创建」就不会生成该预览的目标 Jobs。

建议验收顺序：在来源 workspace 检查发布包和重复分享回执 → 在目标 workspace 打开「添加」检查 schema 配置与共享包 → 在 Task Center 预览两页、暂停/继续并确认 → 检查六个 Jobs 的 `output.json` 和「输入与来源」→ rerun 一个源 Job 后确认目标 lineage 不变 → 用 viewer 登录核对只读与 403 → 在 390px 视口复查对话框、按钮、图标中线和分割线间距。

真实自动化回归使用：

```bash
uv run python scripts/e2e/run_browser_smoke.py smoke-run-expansion
```
