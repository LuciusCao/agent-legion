# velites：Agent Legion 自研轻量 Agent Harness 现行规格

> velites（罗马军团轻步兵）是 Agent Legion 的专用 agent 执行内核：Rust 实现、单静态二进制、
> 极简上下文、可控性（controllability）作为第一特性。它替代 Node 版 Pi CLI 承担
> workflow 节点的 headless 执行。

本文是 velites 的**现行规格**：事件 schema（§4）、可控性与沙箱（§5）、CLI（§6）、
provider（§7）、工具（§8）、集成形态与 runtime 接入指南（§9）、Quality Impact（§10）。
立项动机、升格期灰度路径、里程碑与立项时的开放问题已拆入
[velites-harness-design-history.md](velites-harness-design-history.md)（#1103），
章节号保持不变以兼容代码注释中的 `§N` 引用。

## 1. 背景与动机

见 [velites-harness-design-history.md §1](velites-harness-design-history.md#1-背景与动机)：
Node Pi 冷启动与 delta 事件开销过大，PoC 证实 Rust 实现收益真实而需求面极窄，故自研、
范围严格限定在 Agent Legion 的真实消费面内。

## 2. 目标与非目标

### 目标

- 单静态 Rust 二进制，冷启动 <50 ms，稳态 RSS 基线 <30 MB（上下文缓冲除外）；
- 完整复刻 Host 侧消费的事件流契约（见 §4），Host 三处消费方（日志渲染、token 计量、
  失败判定）零改动切换；
- skill 注入（显式 `--skill` 目录）+ `read`/`write`/`bash` 核心三工具，外加少量
  opt-in 的通用工具原语（§8，`uuid` #442、`json` #518、`read_media` #1603，均不进默认
  `--tools` 集合；`validate` #443 由输出契约条件强制激活）——只收跨 skill 通用能力，
  不收业务逻辑，不演变为插件机制（非目标不变）；
- OpenAI-compatible Chat Completions 与 Anthropic Messages streaming；
- **可控性内建**（§5）：预算、优雅取消、输出自检、零自动发现；
- 单进程单执行，进程模型与现状一致（worker 隔离语义不变）。

### 非目标（明确不做）

- TUI / 交互模式 / 会话恢复；
- 插件、扩展、MCP、prompt template、主题（Pi 的这些我们本就全部 `--no-*` 关闭）；
- 除 OpenAI-compatible / Anthropic Messages 外的更多原生协议；
- 通用开源 harness 产品化（velites 是 Agent Legion 的专用配件；schema 稳定后再评估）。

## 3. 仓库组织与总体架构

### 组织：monorepo 内 crate

```
velites/                 # Cargo crate（本仓库根下新目录）
  Cargo.toml
  src/
    main.rs              # CLI 入口（clap）
    lib.rs               # 库入口（供将来嵌入/契约测试复用）
    cli.rs               # 参数定义；cli/compaction.rs 为 P1 压缩 flag 与交叉校验
    agent.rs             # agent loop；agent/compaction.rs 为完整轮规划、校验与原子应用
    events.rs            # 事件 schema 定义（serde）+ EventSink 契约/测试 sink
    events/context_compaction.rs # 压缩终态事件、requestKind 与 retry 事件构造
    events/image.rs      # 图片私有字节与 ContentBlock 构造（公开投影仍只有元数据）
    event_sink.rs        # stdout 事件落盘 sink（BufWriter 攒批，#577）
    models.rs            # ~/.velites/models.json provider/model registry（唯一凭据来源）
    models/config.rs     # 模型条目与显式 capabilities（含 image-input）
    session.rs           # session.jsonl 镜像落盘（--session-dir）
    tools/               # read/read_media/write/bash/uuid/json/validate 工具本体，加 specs/catalog
                         # 工具目录、command_guard/command_paths 命令守卫、bash_env/bash_proc
                         # 子进程环境与生命周期、atomic_write、json_patch/json_lenient/json_limits、truncate
    contract.rs          # 输出契约引擎（#443）
    contract_gate.rs     # 契约关卡/validate 子命令 glue（#443，自 contract.rs 预算拆分）
    provider/            # mod/media/retry/stub + anthropic.rs、anthropic/wire.rs
                         # + openai_compat/（mod、aggregate、stream_error、wire、builders）
                         # media 只在 provider 请求体内编码图片，不进入事件/session 序列化
    skill.rs             # SKILL.md 加载
    budget.rs            # 预算治理
    cancel.rs            # 取消/信号
    material.rs          # 单个声明材料的身份/hash/size 核验与只读根边界（#1614）
    sandbox/             # OS 沙箱：mod.rs（跨平台类型 + Linux bubblewrap）、macos.rs（seatbelt），§5
    bin/velites_schema.rs # 事件流 JSON Schema 导出（schemars）
    bin/velites_sandbox.rs # 独立沙箱 wrapper 二进制（code 节点执行，#383）
  tests/                 # Rust 集成测试（含 golden event fixtures）
```

理由：事件 schema 与 Host 消费方强耦合，monorepo 内可做到"schema 变更 + 消费方适配 +
契约测试"单 commit 闭环；CI 复用现有 lane 裁剪（纯 velites 改动不跑 backend pytest）。
拆独立的触发条件：有外部用户，或 schema 连续半年无变更。

依赖纪律：主流基础库（tokio、reqwest、serde/serde_json、clap、schemars），不引入
agent 框架；依赖清单评审纳入 PR。#1603 新增并锁定三项直接依赖：`image =0.25.8`
（`default-features=false`，只启用 `png`/`jpeg`，负责 magic、尺寸与真实解码；decoder
width/height/allocation limits 见 §8）、`base64 =0.22.1`（仅 provider data URI 编码）、
`sha2 =0.10.9`（公开元数据 SHA-256）。Cargo.lock 固定完整传递依赖图；未引入图片缩图、
GIF/WebP 或网络 fetch 库。

### 运行形态

worker 侧进程模型不变：`worker/executor.py` 每个 claim 起一个 velites 子进程
（`subprocess.Popen(cwd=job_dir, start_new_session=True)`），stdout 即事件流。
#381 起 worker 镜像不含 agent runtime：velites 二进制由宿主机按平台外挂（compose bind mount 到
`/app/data/bin/velites`，自带副本优先解析，见 §9 与 `deploy/compose.worker.yaml`），镜像只内置
code 池沙箱用的 `velites-sandbox`（#383）；命令构建经
Host 侧 runtime catalog（`server/app/agent_runtime/`，按 agent 节点执行档案的
`execution.runtime` 分发到各 adapter，EXEC-RUNTIME-DISPATCH-001）——pi → pi argv、
velites → velites argv；pi 不退役、长期保留，
灰度/回退均为单个 agent 节点的单字段配置改动、随 workflow 发布生效（详见 §9）。

## 4. 事件 Schema v1：pi 兼容子集（velites/json1）

**策略：wire 兼容 Pi 被消费的事件子集，砍掉 delta 类事件，字段只增不改。**

**事件流是 velites 的核心交付物，不可裁剪**：stdout 事件流经 worker/runner 原样
落盘为 run 目录的 `events.jsonl`，它同时是——UI 过程预览的数据源
（`job_logs.py` 读 `events.jsonl` 渲染 agent 的思考 text/thinking 与工具调用过程）、
token 计量依据、失败判定依据。砍 delta 不影响预览：预览渲染的是语义边界事件
（message/turn/tool 的起止），从不渲染 `message_update`。

写盘节奏（#577，只改节奏不改内容）：事件行经 8 KiB `BufWriter` 攒批，缓冲满或距上次
flush 超过 `VELITES_EVENT_FLUSH_INTERVAL_MS`（默认 200ms，`0` = 恢复逐行 flush）才真正
写一次 stdout；时间维度是写路径上的惰性 elapsed 检查，无定时器线程。正常完成、SIGTERM
优雅取消与 harness 错误退出都在 sink Drop 时 flush 收尾，事件零丢失；SIGKILL 会丢未满
缓冲的尾部一批事件——events.jsonl 是执行轨迹（归档有重试/兜底语义），该窗口已声明
可接受。进程内所有 sink 句柄共享同一缓冲（lib.rs 的 retry 回调建第二个句柄），保证
wire 上事件顺序不被交错。

### 必发事件（与 Host 消费方一一对应）

| 事件 | 消费方 | 关键字段 |
|---|---|---|
| `session` | `shared/pi_events.py` allowlist / 日志渲染 | `sessionId`（可用 `--name` 等价标识） |
| `agent_start` / `agent_end` | 日志渲染 | `error`；M3 起 `agent_end` 增加可选 `reason`（`budget_exceeded` / `cancelled`，正常结束与模型错误时缺省）。schema v2 起 `agent_end` 不再携带 `messages` 全量历史（无 Host 消费方，消息内容已由各 `message_end` / `tool_execution_end` 承载） |
| `turn_start` / `turn_end` | 日志渲染 | `turnIndex`。schema v2 起 `turn_end` 不再携带 `message` / `toolResults` 冗余拷贝（同回合 `message_end` 与 `tool_execution_end.result.content` 已是唯一内容载体） |
| `message_start` | 日志渲染 | `message` |
| `message_end` | **token 计量 + 失败判定** | `message.usage.{input,output,cacheRead}`、`provider`、`model`、`stopReason`、`content[]`（`text`/`thinking`/`toolCall`；工具结果还可含 `image` 元数据）、`errorMessage`、可选 `timing`（见下） |
| `auto_retry_start` | 重试可观测性（pi 兼容，无渲染） | `attempt`（1 起）、`maxAttempts`、`delayMs`、`error`；摘要 transient 另有 `requestKind: context_compaction`，主轮保持旧形状并同时发 error `message_end`，摘要不得发该错误对 |
| `tool_execution_start` / `tool_execution_end` | 日志渲染 | `toolCallId`、`toolName`、`args`、`result.content`、`isError` |
| `outputs_validation` | 输出自检结果（velites 扩展，无渲染） | `missing`（字符串数组）；#443 起增加 `mode`（`contract` = skill 契约段驱动内容校验 / `existence` = 无可解析契约段的 legacy 存在性语义）与 `violations`（契约违约清单，无契约或全过时为空数组；两字段 wire 上总是出现以保持形状稳定）；只要给了 `--require-output` 且运行正常结束/预算耗尽结束就**总是**发出（含 `missing: []`），便于 Host 明确判定；取消或未恢复的模型错误路径不发；收尾仍缺失或仍有违约的非取消运行 exit 1（输出契约违约，EXEC-HARNESS-OUTPUTS-001） |
| `context_compaction` | 压缩审计（velites 扩展，P1 无专用渲染） | 每次实际压缩决策只发一个 `applied` / `failed` / `cancelled` 终态完整事件；`beforeTokens` / `afterTokens` 永远存在且同用估算口径（`tokenBasis: estimated`），失败/取消时相等；`observedBeforeTokens` 是最近主轮 `input+cacheRead`（若存在）；`compactionId` / `previousCompactionId` 串起重复压缩，`compactedThroughTurn` / `keptTurns` 标出边界；`summary` 仅 applied 必需，`summaryUsage` 在 provider 已响应时保留（即使后续校验失败），`error` 仅 failed 必需。摘要 usage 只在这里计量，不伪造 summary `message_end` |

### 图片内容的公开投影（#1603）

`ContentBlock` 新增 `image` variant，但事件流与 `session.jsonl` 只序列化
`{type, mediaType, byteSize, sha256, path}`：`path` 是 cwd 或命中的只读根下的安全相对路径，
`byteSize` 是原始文件字节数，`sha256` 是原始字节 hash。原始图片字节由 `Arc` 留在 provider
进程内历史，serde 与 `Debug` 均不投影；Base64 只在实际 provider 请求体中短时生成，绝不进入
`tool_execution_end`、session、stderr、Host 渲染日志/UI 或上传归档。Host 日志渲染只白名单
投影上述元数据，不新增图片查看器。反序列化得到的纯元数据图片没有私有字节，若被直接
交给 provider 会 fail-fast，不会静默丢图；resume 仍不属于本特性。

### 请求级计时（velites 扩展，Pi 无对应能力）

assistant `message` 上的可选 `timing` 字段（`src/events.rs` 的 `RequestTiming`），
由真实 provider（`openai_compat`）在**成功**完成的请求上填充，stub provider 与
错误 `message_end`（transient 失败 / 未恢复）一律缺省（`None`，wire 上整个键不出现）。
三个子字段均为 wall-clock 毫秒整数：

| 字段 | 语义 |
|---|---|
| `ttfbMs` | POST 发出 → 首个 SSE `data:` chunk（非流式 JSON 回退方言则为 → 响应头） |
| `streamMs` | 首个 → 末个 SSE `data:` chunk（`[DONE]` 或连接结束） |
| `totalMs` | POST 发出 → 流结束 |

不变式：`ttfbMs ≤ totalMs`、`streamMs ≤ totalMs`。重试场景每次 attempt 独立计时，
最终只挂在成功那次的 assistant message 上（`auto_retry_start` 失败对无时间字段）。
TPS 不冗余存储：消费方按 `usage.output / (streamMs / 1000)` 自行计算。
该字段为 additive 扩展，Host 现有消费方（`token_usage` / `shared/pi_events` /
`job_log_renderer`）均为 `dict.get` 风格，对未知字段天然容忍。

### 明确不发

- `message_update` / `tool_execution_update`（delta 类）与 `context_compaction_update`——协议层删除；
  压缩也只有终态完整事件。pi runtime 长期保留，因此 worker `event_filter.py` 的 pi delta 快路径仍在服役。
- 摘要调用的 `turn_start` / `turn_end` / `message_start` / `message_end`——摘要不是主轮；
  transient 只发带 `requestKind` 的 `auto_retry_start`，最终状态由 `context_compaction` 表达。

### 错误语义（与 `shared/pi_model_error.py` 对齐）

- 模型调用失败先内部重试（指数退避，上限可配）；每个失败的 transient attempt 在
  退避 sleep 前发出一对 pi 兼容事件：assistant `message_end`（`stopReason=error` +
  `errorMessage`，usage 为 0）+ `auto_retry_start`；恢复后续跑，最终 assistant message
  `stopReason` 为 `stop`/`toolUse`/`length`（无 `errorMessage` 时）——Host 据此清除瞬时错误（pi 无 `auto_retry_end`，
  velites 同样不发）；
- 摘要 transient 复用同一有上限 retry/backoff，但只发 `auto_retry_start{requestKind: "context_compaction"}`，
  不发送主轮 transient error `message_end`，避免 `continue` 污染 `fold_model_error`。最终摘要失败时
  `failure_policy=continue` 保留原历史并打开本 run circuit；`fail` 才补 terminal assistant
  `message_end{stopReason: "error"}` + `agent_end.error`（usage 0）；
- 未恢复：最后一条 assistant message 带 `stopReason=error` + `errorMessage`，
  **exit 0**（复刻 Pi"模型 400 也 exit 0"，Host 靠事件流判失败）——但声明了
  `--require-output` 且收尾仍缺失时按下条输出契约违约处理；
- 取消（SIGTERM 优雅收尾，§5）：`agent_end{reason: "cancelled"}`，**exit 0**——
  取消是 Host 主动行为而非 harness 故障（M3 已决）；
- 输出契约违约（EXEC-HARNESS-OUTPUTS-001）：`--require-output` 声明件在非取消
  运行收尾时仍缺失，或 skill 契约段（§8）仍有违约 → **exit 1**，不给调用方留
  "exit 0 假完成"的口子；
- 其余 exit ≠ 0 仅用于 harness 自身故障（参数错误、缺网关凭据、内部 panic、
  被信号硬终止；exit 2）。

### Schema 治理

- 事件结构在 `velites/src/events.rs` 与 `events/` 子模块用 serde/schemars 定义；提交文件必须由
  `cargo run --bin velites-schema -- schema/events.schema.json` 生成，禁止手写；
- Python 侧新增契约测试：校验 Host 消费字段在 schema 中存在且类型一致
  （quick lane 必跑）；
- full lane 已交付**真二进制集成测试**：用 fixture provider（本地 stub SSE server）
  跑完整执行，断言事件序列与产物；
- PoC 的 `poc/diff_events.py` 思路固化为 golden diff 测试（Node Pi 输出作参照，仅开发期）。

## 5. 可控性特性（第一特性）

核心特性（下表即现行行为——预算、优雅取消、输出自检与无 delta 均已交付，
设计期「现状对照」列的 Pi 对照已随落地移除）：

| 特性 | 现行行为 |
|---|---|
| 预算内建 | `--max-turns`、`--max-tokens`（按 usage 累计）、wall-clock deadline（复用 `--timeout-seconds`，M3 起该 flag 界定整个 run 的墙钟上限；**不再**兼任单次 provider HTTP 总超时——总超时会掐断长生成流，HTTP 层改为 connect 超时 + chunk 间 idle 超时，见 §7）；每次模型调用**前**检查，耗尽时注入一条收尾消息给模型**一个**收尾轮写出已声明产物，然后结束，`agent_end{reason: "budget_exceeded"}`（M3 实现为可选 `reason` 字段，取 `budget_exceeded` / `cancelled` 两值，替代布尔 flag 方案）；预算值走 `AgentDefinition.config_schema` 解析链成为节点标准可调参数 |
| 优雅取消 | SIGTERM 被 loop 捕获：检查点在 turn 边界与每次工具执行完成后（模型调用也可被中断）；bash 工具正在跑时走既有 TERM→grace→KILL 进程组清理；收尾发出 `agent_end{reason:"cancelled"}` 再退出，**exit 0**（取消是 Host 主动行为，非 harness 故障；M3 已决）；SIGKILL 兜底语义不变 |
| 上下文压缩 | 默认 off；summary 模式要求显式正整数绝对 token 阈值，按完整 assistant+tool group 折叠并保留最近 N=3 组和 trailing notices。固定结构摘要、candidate 校验、session append 与原子替换见下节；失败默认 continue + 本 run circuit-open，取消可中断 HTTP/backoff（EXEC-HARNESS-CONTEXT-COMPACTION-001） |
| 输出自检 | `--require-output <file>`（可多次）；loop 正常结束前自检缺失项（路径走工具同款 cwd 沙箱校验，逃逸路径启动即报错），有缺失则注入系统消息给**一次**补救轮；最终**总是**发 `outputs_validation{missing:[...]}` 事件（`missing` 可为空，M3 已决：显式事件便于 Host 判定）；补救后仍缺失的非取消运行 **exit 1**（EXEC-HARNESS-OUTPUTS-001）。#443 起升级为**契约模式**：任一 `--skill` 目录声明了机器可读契约（#542 起根目录 `contract.yaml` 为权威位置，legacy 嵌入块继续生效，见 §8）时，引擎同时校验文件**内容**（text 长度/必备标题、JSON Schema draft 2020-12），违约与缺失一样触发补救轮与 exit 1，事件带 `mode: contract` + `violations`；契约解析失败按一条违约处理（fail-closed，不静默降级；未闭合 fence 同此），且因契约位于只读 skill 目录、模型无法修复而**跳过补救轮直接失败**（不烧徒劳的 token）；无可解析契约时保持 legacy 存在性语义，事件带 `mode: existence`（给 skill 作者补契约的信号） |
| 零自动发现 | 不读 AGENTS.md/CLAUDE.md、不扫描 skill/扩展/模板目录、不读用户级配置；上下文 = `--system-prompt` + `--skill` + `@prompt.md`，无第三个来源（代码层不存在发现逻辑，而非"有逻辑加开关"） |
| 无 delta | 见 §4 |

评审后调整的两项：

- **上下文体积护栏 → 移至 §12 开放问题**：先做度量（工具层只记录输出体积指标，
  不截断），用真实负载分布决定是否设阈值（2026-08-01 已拍板：按 pi 对齐的
  2000 行 / 50KB 双阈值截断，见 §8 与 §12）；
- **密钥管理 → 降级为普通配置项**（见 §7），不作为治理特性。

### 上下文压缩（#1671 P1）

P1 交付 Rust CLI/library 核心及 Host/Worker 集成：Host 节点 config→argv 映射、归档 allowlist、
Worker 归档脱敏与 Host 侧 `summaryUsage` 汇总均已接入；节点可显式开启，默认 off 与旧 replay 不变。

- **触发与估算**：`pressure = max(最近主轮 usage.input + usage.cacheRead, 当前模型侧历史的统一估算)`，
  比较使用 `>=` 与 saturating arithmetic。`beforeTokens` / `afterTokens` 始终由同一估算器计算，
  不伪装成 tokenizer 精确值；`observedBeforeTokens` 仅记录真实主轮口径。usage 缺失时使用估算。
  预算检查先于压缩；deadline/turn/token 已耗尽时直接走既有唯一 wrap-up，不先付费摘要。
- **历史边界**：主轮 system/skill 字符串与 `messages[0]` 逐值不动；只按完整 assistant + 连续
  toolResult group 切割，最近 N 个 group 和末尾 continuation/budget/remediation notice 深值保留，
  包括 toolCallId、参数、isError、Anthropic signed thinking 与图片私有字节。任何 orphan
  toolCall/toolResult 都不能进入 candidate。重复压缩把 previous summary 与新折叠组合并成一个摘要，
  previous summary 不占最近 N，模型历史中不累积摘要链。
- **摘要调用**：复用同一 provider/model/thinking，保留本 run 原有 ToolSpec 定义并禁止新工具调用
  （Anthropic `tool_choice: {"type":"none"}` / OpenAI `tool_choice: "none"`；主轮 wire 不带
  `tool_choice`）。历史 tool_use/tool_result 不转文本。主轮 system 不变，摘要 system 是原文加
  内置 v1 固定指令。请求消息为初始 instruction + previous summary（如有）+ 待折叠历史。仅接受
  `stopReason=stop` 且恰好一个可见结构化 text block 的响应，必须依序含非空 `## Decisions`、`## Constraints`、
  `## Paths`、`## Open Tasks`、`## Tool Evidence` 五段。Thinking 与 provider-private signed/redacted
  reasoning 可随响应存在，但只被忽略，绝不进入 candidate 或事件；多个可见 text block、length/toolUse/error、
  空段、额外二级标题、toolCall/image 或估算后不缩小均拒绝。
- **原子应用**：原 Vec 不动地构造计划与请求；响应后先验证并构造
  `messages[0] + 新摘要 + 保留后缀` candidate，再把摘要 user Message 追加到 session；成功后在一个
  无 `await` 区段同步替换 Vec 与 CompactionState，随后立即发 applied。events/session 都只追加。
  下一主轮及其全部 retry 只能看到同一 candidate。
- **计量**：`summaryUsage` 以 saturating addition 计入 run `total_tokens`，但不增加 `turn_index`，
  不发 summary `message_end`。压缩后回到 loop 顶重新检查预算；若摘要 usage 使 token 越界，只注入
  既有的一次 wrap-up。Host 只累计 applied/failed 的 `summaryUsage` 且各计一次，cancelled、未知或
  缺失状态跳过，不能同时再伪造 message usage。

| 状态 | 历史与后续语义 |
|---|---|
| off / below threshold / 不足 N+1 组 | 无摘要调用、无 skipped 事件，旧 golden/replay 流不变 |
| failed + continue | `after=before`，原历史继续；本 run circuit-open，后续不重复付费摘要；无 terminal model error |
| failed + fail | 原历史不变，先发 failed，再发 terminal assistant error + `agent_end.error`；进程保持模型错误的 exit 0 语义，产物门仍按既有规则判定 |
| cancelled during HTTP/backoff | 原历史不变，`after=before`，无 summary usage/error；`agent_end.reason=cancelled`、exit 0、无 outputs_validation、无后续主轮 |
| cancel 与响应同刻 | 由 `tokio::select!` 线性化：响应获胜可 applied 后在下一边界 cancelled；cancel 获胜则绝不应用 |
| session append 失败 | 原 Vec/CompactionState 不变，发 failed（已返回的 summaryUsage 仍入账），返回 harness I/O error（exit 2），不半应用 |

P1 不含 ratio、自定义 prompt、typed context-length 撞窗重试、tool_results_only、默认 on 或专用 UI。
quality replay 是 frozen 配置的新执行，不从 events/session 恢复对话；旧 manifest 无 flag 因而 off，
显式启用时 replay 会重新执行摘要，而不是 pin 旧摘要文本。

### 沙箱：文件系统边界 OS 级强制（M4.5，已拍板）

背景：2026-07-31 晚生产事故——一个提示词 bug 导致 pi 递归扫描整个代码仓库
（find/grep 风暴），CPU 打满、当批节点失败率 40%。pi 没有任何沙箱，agent 的文件
操作边界只剩提示词自觉。velites 把文件系统边界做成操作系统级强制，提示词失误
无法突破。

范围（本期只做文件系统）：

- **读**允许：cwd（job 目录）+ session dir + 显式 `--skill` 目录（只读）+
  系统库/二进制（只读，进程执行必需）+ 可选 `--material` 指定的**一个**普通非 symlink 文件（只读，
  #1614）；材料缓存 sibling 不因父目录而获得读权限；
- **写**允许：仅 cwd + session dir + `/tmp`（含 `$TMPDIR`）。材料若位于系统临时目录下，本次运行移除覆盖它的
  临时目录写授权；材料若落在 cwd/session 等可写根内则启动拒绝，不能以该布局执行；
- **网络默认拒绝**（#715 起，与 `sandbox wrap` 同语义；模型调用由 velites 进程自身
  发出、不经 bash 沙箱，不受影响）：节点 `sandbox_network: true` 时 Host 下发
  `--allow-network` 放开 bash 子进程网络，见下文「网络语义与权衡」；
- **默认开启**，`--no-sandbox` 作为运维逃生门（worker 正常路径不传）；声明 `--material` 时禁止该逃生门，
  避免材料缓存失去只读边界。材料启动校验在任何 provider 调用前完成：regular non-symlink file、精确 size 和
  Host 冻结的实际 SHA-256 任一不符均 exit≠0，包括已有缓存被毒化的情形。

实现：

- `Sandbox` 抽象（`velites/src/sandbox/`），按平台二选一：macOS 用
  `sandbox-exec`（运行时生成 seatbelt profile），Linux 用 `bubblewrap`
  （worker 镜像需验证 user namespace 可用性）；
- 生效点：**bash 工具的子进程整体用沙箱包装**（OS 级强制，子进程再 fork 也受限）；
  read/write 工具维持 §8 的 canonicalize 进程内路径沙箱——两层互补：进程内校验
  防 read/write 逃逸，seatbelt/bwrap 防 bash 及其子孙进程逃逸；
- **fail-closed**：沙箱不可用（seatbelt/bwrap 缺失、profile 生成失败、userns 被禁）
  时启动即 exit≠0 报错，**不降级**为无沙箱运行（逃生门只有显式 `--no-sandbox`）；
- 沙箱拒绝表现为工具失败：`tool_execution_end{isError: true}`，错误消息含
  sandbox 拒绝信息，随 events.jsonl 落盘可审计。

Linux 运行时要求（CI run 30683781370 实测）：bwrap 需要 setuid 位或非特权
user namespace 之一；Ubuntu 24.04 默认通过 AppArmor 限制非特权 userns
（`bwrap: setting up uid map: Permission denied`），CI 与 worker 镜像统一
采用 setuid 方案（`chmod u+s /usr/bin/bwrap`）。另外默认 Docker seccomp
profile 拦截 `unshare`，容器部署需放行（compose 侧配置，M5 灰度前在真
worker 上验证）。

macOS seatbelt 的两处实现注记（实测 macOS 15，`deny default` 下 dyld/libsystem
在 exec 时直接 abort/bus error，profile 必须放宽这两处，进程才起得来）：
`file-read-metadata` 全局放行（仅 stat，读不到文件内容与目录项），
`file-read-data` 附加 `(literal "/")`（根目录在启动时被打开）。内容边界不受影响：
允许根之外的 `open(O_RDONLY)` 与 `readdir` 仍被 EPERM 拒绝。另外 bash 工具
profile 对每个白名单读/写根的**父目录链授予仅可列**（bare `literal` 的
file-read-data：可 readdir 看到下一级存在，文件内容仍不可读）——否则沙箱内
`ls <execution_dir>` 呈现 EPERM/空目录，会误导 agent 误判「目录不存在」转而
全盘扫描（2026-08-10 生产 `find /` 事故根因）。

python3 读白名单（2026-08-02 金丝雀事故修复）：uv/Homebrew 系解释器的
libpython 经 `@rpath` 从安装前缀加载，前缀不在系统读白名单内时沙箱内
`python3` 直接 dyld 失败。启动时按 which 语义探测 PATH 上的 `python3`
（纯 PATH 搜索，不起子进程），把两层根以**只读**加入 seatbelt 白名单：
canonicalize 穿透 `.venv` symlink 得到的安装前缀（`bin` 的父目录）；以及
当 PATH 条目是 venv（`<venv>/bin/python3` 且存在 `<venv>/pyvenv.cfg`）时的
venv 根——CPython 的 site.py 先 stat（元数据全局放行）再 open `pyvenv.cfg`，
不在白名单内会在解释器启动时直接 EPERM 致命失败（B 面验证实测），放行
venv 根同时保证其 site-packages 可导入。防呆：安装前缀必须真实存在且
路径含 `python`，否则跳过（避免 `/usr/bin/python3` 误把 `/usr` 加进白名单
——系统路径本就覆盖）；探测失败静默跳过。探测逻辑平台无关，Linux 侧
bash 工具策略改为选择性 bind 后同样经 `python_read_roots` 放行解释器根
（对齐 macOS 行为）。

Linux bwrap 的 bash 工具策略（2026-08-10 收紧，回应生产 `find /` 全盘扫描）：
早期是 `--ro-bind / /` 全盘只读 + cwd/session/$TMPDIR 读写 bind，沙箱内可
读遍全主机（含 $HOME）。现改为与 `sandbox wrap` 同风格的选择性 bind：
只读 bind = 系统路径（/usr /lib /lib64 /bin /sbin /etc /opt，缺失跳过）+
`--skill` 目录 + python3 探测根，读写 bind = cwd/session/$TMPDIR（/tmp 为
tmpfs）；白名单之外的路径在 mount namespace 里根本不存在。bash 工具与
`sandbox wrap` 共用同一个 bwrap argv 构造（#922 R-1 起收敛命名空间隔离）：两者都
`--unshare-pid` 并挂沙箱自己的 /proc，网络默认 `--unshare-net`，只在白名单根上
有差异。收紧后沙箱内看不到宿主 `$HOME`
是**有意切断**：依赖宿主凭证的命令（`~/.gitconfig`、`~/.ssh`、`gh`/`aws`
配置）需要在 job 内显式注入凭证，不能指望宿主 home。DNS 逃逸通道：
systemd-resolved 主机的 `/etc/resolv.conf` 是指向 `/run/...` 的 symlink，
两个 bwrap 策略都会在 build 时 canonicalize 它并把 /etc 之外的解析目标
以 `--ro-bind-try` 只读补 bind，沙箱内 DNS 不受影响。

python3 解释器白名单覆盖的布局：系统 python（/usr）、uv
（`~/.local/share/uv/python/...`）、conda（/opt 下，路径段含 `python` 经
系统 /opt bind 或探测覆盖）。pyenv（`~/.pyenv/versions/<版本号>` 路径段
不含 `python` 子串，且位于 $HOME 下）暂不在探测范围内——沙箱内需要
pyenv 解释器的场景需另行立项。

网络语义与权衡（#715）：bash 工具网络默认拒绝，两平台一致（macOS seatbelt
`deny default` 本就不含网络规则；Linux 由 `--unshare-net` 隔离），与
`sandbox wrap` 同语义。显式开关沿用节点保留执行键 `sandbox_network`（agent 节点
的有效 config schema 早已合并该键，此前对 agent runtime 无效）：dispatch 把解析值
写进 manifest `execution.sandbox_network`，velites 命令构建器在其为 `true` 时追加
`--allow-network`（只放开网络命名空间，pid 命名空间仍私有）。代价：此前在 Linux
上依赖 bash 直接联网的 skill（`pip install`、`git clone`、`curl` 等）需要在节点
config 中显式声明 `sandbox_network: true`。不可用时 fail-closed：Linux 上
velites 启动时以 bash 工具的确切策略探测一次 bwrap（`true` 跑在私有 pid/网络
命名空间里），建不起命名空间（如 #39 的容器内 loopback 配置失败）即启动报错
退出、给出修复指引，**绝不回落共享网络**；旧版 velites（无 `--allow-network`
flag）收到该 flag 会按未知参数报错，升级顺序为先升 velites 再给 agent 节点开
`sandbox_network`。

bash 子进程环境白名单（#922 R-4）：bash 子进程不再继承 velites 的完整环境，只
按**具名**白名单放行（无前缀匹配）：`PATH`/`HOME`/`TMPDIR`、POSIX/glibc 标准 locale 变量（`LANG`/`LANGUAGE`/`LC_ALL`/`LC_CTYPE` 等各具名类别）、具名的 Python 解释器变量（`PYTHONPATH`/`PYTHONUTF8`/`PYTHONIOENCODING`/`PYTHONDONTWRITEBYTECODE`/`PYTHONUNBUFFERED`）与少量 shell 基础变量
（`USER`/`LOGNAME`/`SHELL`/`TERM`/`TZ`/`VIRTUAL_ENV`，见
`velites/src/tools/bash_proc.rs`），与 Host 侧 `shared/code_sandbox.py::child_env`
对齐；models.json 以 `$ENV` 引用的 provider 凭据、worker `environment` 注入的
密钥与代理变量都不进入模型可控的 shell。依赖宿主 env 凭据的 skill 命令需改为
显式注入。

## 6. CLI 接口

```
velites --mode json \
        --session-dir <run>/session \
        --skill <dir> \
        --tools read,write,bash \
        --provider <provider-key> --model <model-id> --thinking low \
        [--max-turns N] [--max-tokens N] [--max-output-tokens N] [--require-output f ...] \
        [--context-compaction-mode summary --context-compaction-trigger-tokens N] \
        [--context-compaction-keep-turns 3] [--context-compaction-failure-policy continue] \
        [--no-sandbox] [--allow-network] \
        [--material <file> --material-id <id> --material-sha256 <hex> --material-size-bytes <n>] \
        @<run>/prompt.md "Execute the attached node instructions."
```

- provider/model 必须存在于 `~/.velites/models.json`；provider 名称从 Host 原样传递；
- `velites models list --json` 输出本机可执行的 provider/model，供 Worker runtime
  adapter 动态发现；
- `--mode` 只有 `json`（headless 唯一形态）；
- 未知 flag 直接报错退出（与 Pi/pi_agent_rust 的静默吞掉相反，防止配置漂移）；
- `--name` 保留（仅标识用途，写入 `session` 事件）；
- `--session-dir`：保留 flag（CLI 兼容），velites 落一个自有格式的 `session.jsonl`
  （消息历史的镜像落盘，成本≈0），但**不提供 resume 入口**。注意区分：`events.jsonl`
  （stdout 归档）是 UI 过程预览/token 计量/失败判定的数据源，必须完整；`session.jsonl`
  只是为将来「中断恢复（resume）」特性预留的素材，resume 需单独立项设计；
- `--max-output-tokens`（#952）是**单次**模型调用的输出上限（thinking 计入其中），来源是
  节点 config 键 `max_output_tokens`。两种 provider 都按「节点/CLI 显式值 → models.json
  `maxOutputTokens`」解析（#771）；OpenAI 兼容路径把解析结果按模型条目的
  `outputTokensParam` 写进 `max_tokens`（缺省）或 `max_completion_tokens`（#1093，推理模型），
  两者都未配置时两个字段都不发，Anthropic 则保留既有 8192 兜底。该单次上限与累计预算
  `--max-tokens` 无关；触顶归因与续写见
  [llm-output-budget-design.md](llm-output-budget-design.md)。
- `--context-compaction-mode off|summary` 默认 off；`summary` 必须同时显式提供
  `--context-compaction-trigger-tokens N`（u64，`1..=2**64-1`），off 携带会被忽略的
  threshold 也直接报错。`--context-compaction-keep-turns` 默认 3（u32，`1..=2**32-1`），
  `--context-compaction-failure-policy` 默认 `continue`，可选 `fail`。ratio/custom prompt 等
  P2+ 参数仍是未知 flag，按既有纪律硬失败。

### `velites sandbox wrap`（EXEC-CODE-003）

```
velites sandbox wrap --cwd <dir> [--allow-read <dir> ...] [--allow-write <dir> ...] \
                     [--allow-network] -- <cmd...>
```

把单个命令包进 OS 沙箱执行（供 Host 的自定义 code 节点使用，设计
`custom-workflow-nodes-design.md` §7 二期）：与 bash 工具同一套策略生成
（seatbelt profile / bwrap argv，单一事实源）——默认 `deny`，`--cwd` 与系统
tmp 可写、`--allow-read` 只读、网络默认拒绝（macOS 无 network 规则、Linux
`--unshare-net`），`--allow-network` 按 capability 放开。fail-closed：后端
探测失败即非零退出，绝不裸跑。

部署注意：启用自定义节点（`workflows.custom_nodes_enabled`）后，**Host 机器**的
PATH 必须提供 velites 二进制（此前仅 Worker 侧要求）；缺失时自定义节点执行
fail-closed 报错，内置节点不受影响。

## 7. Provider 层

- `Provider` trait 下实现 OpenAI-compatible Chat Completions 与 Anthropic Messages；
  两者分别收敛请求、streaming、tool 和 usage 方言，共用 retry/agent loop；
- usage 口径对齐 pi：`input = prompt_tokens − cacheRead`（provider 的 `prompt_tokens`
  **含**缓存命中部分，pi 的 `input` 不含；缓存部分只经 `cacheRead` 单列计费，直接透传
  `prompt_tokens` 会把缓存部分双重计费——2026-08-01 生产数据核对：pi input 27.5k +
  cache 420k = velites 修复前 input 447k），`saturating_sub` 兜底异常网关；
- `thinking` 按 driver 映射：OpenAI 使用 `reasoning_effort`；Anthropic 使用模型配置的
  `thinkingBudgets` 生成 `thinking.budget_tokens`；
- 图片输入按 provider 方言做真正多模态序列化：OpenAI-compatible 保留每个 `role=tool`
  的纯文本结果，在该 assistant 对应的完整工具结果组之后追加一个合成 `role=user`，按
  tool_call/图片原顺序用关联文本 + `image_url`（`data:<media>;base64,...`）携带图片；
  Anthropic 把 `image.source{type: base64, media_type, data}` 嵌入对应 `tool_result.content`。
  多 tool_call 与连续多轮各自保持关联；纯文本 tool_result 的旧 wire shape 不变；
- 视觉能力由 models.json 模型条目显式声明：`{"id":"vision-model","capabilities":["image-input"]}`。
  字符串简写与未列该能力的条目都不是视觉模型；选择 `read_media` 时 CLI 在启动阶段拒绝，
  provider 在首次网络调用前再次检查（库调用也不能绕过）。`models list --json` 的既有
  provider/model 发现形状不变，不新增实时能力发现或 claim 字段；
- 含图片的 provider 请求体上限为 32 MiB，超限在任何 HTTP 发送前报错；纯文本请求的既有
  行为不受该图片专项上限影响；
- 响应按 Content-Type 分流：SSE 流式与 `application/json` 非流式响应都支持
  （`openai_compat` 按响应头选择 `parse_non_streaming`，gateway 上只回 JSON 的
  模型可用）；模型接入约束由实例级外部服务连接与 gateway 运维策略控制，
  不再通过 `config/workflow.yaml` 维护（split yaml 已退役）。
- HTTP 层**不设整请求总超时**（总超时会掐断几分钟的长生成流；2026-08-01
  回放事故证实 gateway 会在上游失败时直接掐流）：内建 connect 超时 10s +
  chunk 间读 idle 超时 180s（思考模型的 chunk 间隔可能较长；run 级墙钟上限由
  `--timeout-seconds` 预算兜底，见 §5 预算内建），`retry{max_retries, backoff}` 可配。
  SSE 健壮性：传输错误沿 source chain 暴露根因（reqwest 顶层 Display 会抹平为
  "error decoding response body"）；`data:` 载荷 JSON 解析失败按瞬时流损坏处理
  （transient，可重试），不作确定性失败；行拼装按字节缓冲，跨 chunk 的多字节
  UTF-8 不会被切坏。HTTP 200 SSE 流内的 OpenAI `error` object 按信号分类：
  `error.code` / `error.type` 或明确文本表明鉴权失败、invalid request、unknown model、
  context-length 错误时为 `Call` 并 fail-fast；generic 或未知 code/type 默认 `Transient`，
  复用既有有上限 backoff/retry，重试成功后只保留成功 attempt 的内容。该默认值只适用于
  SSE 流内 OpenAI `error` object；HTTP 200 非流式 error body、gateway `code/msg`
  （包括 SSE 方言）与 HTTP 非 2xx 响应仍按原有确定性语义处理。
- 网关兼容性（2026-08-01 回放事故定位）：无 tool_calls 的 assistant 消息**禁止**
  发 `content: null`——gateway 收到后先回 200 再立即掐断连接（0 字节），重试
  无果；thinking-only 消息（thinking 不回传）序列化降级为 `""`。

### Provider/model 与凭据配置

- 单一事实源是 `~/.velites/models.json`（测试/部署可用 `VELITES_MODELS_PATH` 覆盖），
  provider 定义协议、base URL、API key 引用和有限的模型方言参数；完整格式及 Worker
  动态发现见 [velites-model-registry.md](./velites-model-registry.md)；
- `apiKey` 支持 `$ENV` / `${ENV}` 精确引用；模型发现即解析引用，缺失时 fail-closed，
  Worker 不会广播该 runtime 的模型；文件可能含字面 secret，因此权限应为 0600；
- 旧 `~/.velites/config.json` 与 `VELITES_BASE_URL/VELITES_API_KEY` 迁移桥已移除
  （#602 deprecation → #1102 删除 `config.rs` 与 lib.rs gateway 兜底分支）：没有
  models 文件时 `gateway/openai_compat` 直调与其他 provider 一样以退出码 2 报错、
  指向 `models.json` 与迁移文档，配置入口只有 `~/.velites/models.json`；
- secret 不上命令行或 Host manifest。

## 8. 工具实现

- **read**：路径必须解析在 cwd、任一 `--skill` 目录 / session dir 或 `--material` 指定的精确文件内
  （后三者为只读根，与 §5 OS 沙箱的读放行口径一致；`..`/symlink 逃逸一律拒绝），支持行区间读取；
- **read_media（#1603，opt-in，仅 velites runtime）**：一次只读一个本地普通文件，复用
  `resolve_readable` 的 cwd/skill/session 只读边界；canonicalize 后的 symlink 仍须落在允许根内，
  逃逸拒绝。目录、FIFO、设备、socket、URL、data URI、批量路径一律报错，不跟随 URL、不自动
  下载或缩图。扩展名不作为格式依据：magic 只接受 PNG/JPEG，随后必须真实解码成功，GIF/WebP
  与损坏图片 fail-fast；单张原始字节 ≤5 MiB，标准 Base64 ≤6,990,508 字节，宽/高各 ≤8192，
  总像素 ≤16,777,216，decoder `max_alloc` ≤128 MiB。每个 run 对每次成功读取（包括重复读同一
  文件）累计原始字节 ≤20 MiB、逐张 Base64 长度合计 ≤27,962,032 字节；超限图片在进入事件
  或下一轮 provider 历史之前替换为可理解的工具错误。含图请求体另有 §7 的 32 MiB 上限。
  成功结果是文本摘要 + 一个真实 image block，公开投影遵守 §4 的无 Base64 约束；
- **write**：tmp + rename 原子写，仅限 cwd 沙箱（skill/session 目录绝不可写）；
  临时文件在进程内创建、不受 OS 沙箱约束，故用随机名 + `O_CREAT|O_EXCL` +
  `O_NOFOLLOW` 独占创建，已存在的任何条目（含 symlink）都不会被跟随
  （#922 R-2，`tools/atomic_write.rs`，json 工具落盘共用）；
- **bash**：`cwd=job_dir`，env 按 §5 白名单（#922 R-4）；超时 → 进程组 TERM →
  grace → KILL（对齐 Pi 语义，Rust 下用 `process-group` 或手动 `killpg`）；
  命令正常退出后同样对进程组发 TERM，读管道的 drain 有 2s grace 上界，随后
  无条件 KILL 进程组（脱离进程组仍持管道的进程不发信号，只停止 drain 并截断
  返回，并提示脱组进程可能仍在运行）；组长在最终组信号发出前不回收，进程组 id 不会被复用（#942：后台孙
  进程不再挂死工具调用，也不泄漏孤儿）——需要常驻后台进程的用法不再受支持；
  必须能跑 `python3`（skill scripts 依赖，worker 镜像已具备）；
  命令守卫（`tools/command_guard.rs`）在 spawn 前拒绝全盘扫描命令
  （`find /` 等从宽泛根递归遍历，并行 job 下会打爆宿主机 fseventsd/Spotlight），
  拒绝时以工具错误返回修正指引（EXEC-HARNESS-GUARD-001）；
- **uuid（#442，opt-in，仅 velites runtime）**：`generate`（`count` ≤100、`version`
  v4 随机 / v7 时间有序）与 `validate`（逐值校验格式/版本/variant——parse 成功但
  非 RFC4122 variant 的 nil/max 一类也判 `invalid`，任一非法即 `is_error`；单值
  ≤512 字符且不含控制字符，输出同受 §8 双阈值截断）。模型手写 UUID
  是经典翻车点（假 hex、错误版本位），生成必须走工具。`generate` 每次调用结果不同
  （replay/重跑亦然），工具描述要求模型把生成的值落进产物文件而非指望可复现。
  不触碰文件系统与沙箱；默认不进 `--tools`（核心三件套之外按需启用，避免把
  runtime 不认识的工具名透传给 pi——pi 定义请勿声明 `uuid`，dispatch 期的
  per-runtime 工具名校验在后续 issue 收口）；
- **json（#518/#1684，opt-in，仅 velites runtime）**：JSON 字段级读-改-写原语，
  `op=get/set/delete` 的既有路径、#747 宽容解析和兼容行为不变；`get` 缺失报 `null`，
  `set`/`delete` 对缺失中间 key 报错不自动建，写回保持 **compact** 单行与 tmp+rename。
  `op=patch` 一次只接收一个 `path` 和 1–128 个 `operations`，每项只允许
  `op/query/value/selector`，`op=set|merge`。可选 `selector={key,equals}` 只接受字符串，
  要求 `query` 指向数组，并且仅让 object 元素的**直接字符串字段**参与解码后 Unicode
  精确比较：不 NFC、casefold、trim 或类型 coercion，0 命中或多命中明确失败，绝不取 first。
  无 selector 时 `set` 复用旧路径语义；显式 `$` 只扩展给 root array selector 与 root
  object merge，`set $` 拒绝。`merge` 要求 target/value 都是 object，浅覆盖顶层 key，
  嵌套 object/array 整体替换，`null` 是普通值而非删除，空 merge 拒绝。
  `allowed_keys` 仅供全 merge 批次，所有 merge key 均须命中白名单，与 `set` 同批即拒绝；
  它是调用方防误改参数，不是 Host 权限策略，省略时才允许不限 merge/set。
  patch 参数先全部解析并聚错，期间不触文件系统；之后经 `resolve_in_cwd` 和同一
  `read_to_string_bounded` 4 MiB 防线只读一次，raw source 在全文档任意嵌套/数组层
  拒绝重复 object key（含转义同键），旧操作不启用这条严格解析。操作按序在影子树
  预演，后项只见前项成功结果，失败项 clone/undo 后继续聚合；每个 value 预检、每次
  操作后都检查中间 root 的 300k nodes/compact 4 MiB 预算，而非只查最终树。任一错误
  不序列化、不创建临时文件、不调用写原语，原 bytes 不变；全部成功仅一次 compact
  `store_json/atomic_write`。错误只含操作下标、命中数/数组长度与稳定原因，不回显
  expected/actual/候选 ID/secret，聚合仍受 128 项和 50KB 展示预算。写后应使用
  `json get` 核对局部，不能为 read 体验放宽预算。文件路径与沙箱、FIFO/增长文件、
  临时文件防线均复用旧工具；跨进程仍是 whole-document last-writer-wins，不扩跨文件
  事务、CAS 或不丢更新承诺。skill 里各自携带的 `json_patch.py` 应随之退役；
- **validate**（#443，opt-in，不进默认 `--tools`）：无参数，对 cwd 跑输出契约检查，供
  agent 跑中自查、就地修复。三态：全过返回 `contract ok (N files checked)`；有违约返回
  编号违约清单（`is_error`，文案面向模型可行动）；skill 目录都没有可解析契约段时返回
  信息性错误（"nothing to validate against"），不静默成功。引擎与关卡、Host 复核共用
  `src/contract/` 一份实现（source 解析与执行校验分别位于 `parser.rs` / `validation.rs`）；
- **输出契约段（受控接口，权威定义；#542 起位置迁移到根目录）**：机器可读契约的
  权威位置是 skill 根目录的 `contract.yaml`（独立 YAML 文件，顶层 `files:` 列表，
  结构与下方示例一致）。legacy 位置——`references/output-contract.md` 中嵌入的
  fenced block（**第一个** ```` ```yaml contract ```` 块生效，其余视为 prose）——已废弃
  但继续生效（存量迁移期承诺）。三档读取语义（`Contract::parse`）：

  1. 根目录 `contract.yaml` 存在 → 唯一权威：畸形（坏 YAML/非法结构/不可读）→
     显式错误 fail-closed，**即使同时存在合法的嵌入块也不回落**（root 完全胜出，
     嵌入块不解析、不报错）；
  2. 无 `contract.yaml`，但有嵌入块 → 按嵌入块解析（废弃路径，语义不变）；
  3. 两者皆无 → `Ok(None)`（关卡回落 existence 模式）。

  ```yaml contract
  files:
    - path: script.md              # 相对 job_dir，必填；拒绝绝对路径与 `..`
      format: text                 # text | json，必填
      min_chars: 200               # 可选，仅 text：去首尾空白后字符数下限
      required_headings: ["## 目标"]  # 可选，仅 text：每个串必须作为子串出现在内容中
    - path: questions.json
      format: json
      schema:                      # format=json 时必填：JSON Schema 对象（draft 2020-12）
        type: object
        required: [exercises]
  ```

  （`contract.yaml` 的文件内容即上面 fence 内的 YAML 本体。）

  规则与降级语义：无 `contract.yaml` 且无契约段 → 降级信号（`Ok(None)`，关卡回落
  existence 模式）；契约存在但 YAML/结构非法（json 缺 schema、format 取值非法、path 为空、
  text 文件配 schema 等）→ 显式错误，关卡上按违约处理（fail-closed）。逐文件检查：文件
  缺失/为空/非 UTF-8 各一条违约；text 按 `min_chars`、`required_headings` 逐项；json 解析
  失败一条违约，schema 每个错误一条（带 JSON path）。
  两条边界规则：**跨文件一致性与业务规则不在契约表达**，留在 `references/output-contract.md`
  的 prose 里供模型阅读（引擎只做单文件结构校验）；**契约格式向后兼容**——只允许新增可选键，
  变更必填键或语义必须显式升版本（格式本身是受控接口）。#542 的是**接口位置变更**而非
  格式变更：`files:` 列表的键与语义原样保留，按本节自身的受控接口规则记录为一次位置
  迁移（根目录 `contract.yaml` 成为 normative 位置，嵌入块进入废弃期、语义冻结）。
  废弃信号：validate 子命令命中嵌入块时在 stdout 追加一行
  `source=embedded-block (deprecated; migrate to contract.yaml)`；validate 工具的成功消息
  附迁移提示。stdout 是诊断通道——Host 侧复核只读 exit code 与 stderr，信号不改变任何
  消费方语义。
  Host 侧复核与离线检查走同形子命令：`velites validate --job-dir <dir> [--skill <dir>]...`
  （`velites-sandbox validate` 相同入口）——全过打 `mode=contract` exit 0；无契约打
  `mode=existence` exit 0（Host 据此只由业务规则层 `validate_output.py` 裁决）；违约逐行 stderr + exit 1；契约
  解析错误/参数错误/IO 错误 stderr + exit 2。多个 `--skill` 时取第一个含契约的；
- **输出截断（pi 对齐）**：工具输出按双阈值截断——2000 行 或 50KB
  （50×1024 字节），任一先到即截，语义与 pi `truncate.js` 完全一致
  （实现集中在 `velites/src/tools/truncate.rs`）：
  - 截断不切断行（不产生半行）；唯一例外是 bash 末行单行超限的边缘
    情况——保留该行尾部 50KB（UTF-8 字符边界对齐），并附
    `[Showing last <size> of line N (line is <size>). Full output: <path>]`；
  - **read → 截头保留**（truncateHead）：截断后追加
    `[Showing lines X-Y of N. Use offset=Z to continue.]`（byte 触发时附
    `(50KB limit)`）；首行单行超 50KB 时不输出内容，改为提示 bash 兜底
    `sed -n 'Np' <path> | head -c 51200`；用户显式传 `limit` 时先按
    limit 截取再应用截断，若文件还有剩余则提示
    `[R more lines in file. Use offset=Z to continue.]`；
  - **bash → 截尾保留**（truncateTail，错误/结果在尾部）：截断时把完整
    输出写到系统临时目录的 `velites-bash-*` 文件，追加
    `[Showing lines A-B of N. Full output: <path>]`（byte 触发附
    `(50KB limit)`）；
  - 工具 description 向模型声明截断规则（措辞对齐 pi）；
  - `output_bytes` 度量保留，语义为截断前体积。

## 9. 与 Agent Legion 的集成与切换

**当前模型（2026-08-05 起，agent 配置治理 phase 3 落地）**：pi、velites
是平级 runtime，由 agent 节点执行档案的 `execution.runtime` 声明（#440 P3
起随 workflow revision 发布；此前的 Agent 定义已只读、仅服务旧 job 快照，
EXEC-AGENT-PROFILE-001；yaml `agents:` 段与
`workflows.pi` 块已退役，出现在 yaml 中启动即报错；openclaw 曾短暂接入，
因无流式事件与 token 计量已于 #75 整体退役）。命令构建经 Host 侧
runtime catalog（`server/app/agent_runtime/`，runtime 全集的单一事实来源
是其 `AGENT_RUNTIMES`）按 runtime 分发到各 adapter
（EXEC-RUNTIME-DISPATCH-001）：`runtime: velites` → velites argv、
`runtime: pi` → pi argv。执行配置（provider/model/thinking）按严格链解析：节点
`execution.*` → 报错，无 workflow/workspace/全局兜底（workspace
`default_agent_*` 已随 schema v63 退役）；#805 / schema v105 的存量物化与
stored/frozen 兼容边界见 backend.md，旧 queued manifest 的只读 fallback
不得用于新 dispatch。解析结果按 adapter 声明的 `ExecutionContract` 校验——必填键缺失
或配置了 runtime 不支持的键（非空值）时 dispatch 与 claim 重解析都
fail-fast（issue #75 阶段 2）。
manifest 的执行块统一为
`execution.*`（`binary/provider/model/thinking/timeout_seconds/no_sandbox`），
不再有 `pi.*` 键。灰度/回退粒度是单个 agent 节点的 `execution.runtime`
单字段改动（在途 job 经「升级 workflow」生效），操作手册见
`docs/remote-execution-runbook.md` §6。

**pi 的定位**：pi 不退役，作为可选 runtime 长期保留——velites 是生产主力，
pi 作为备选实现与对照基线继续可用（`runtime: pi` 即完整 pi 路径）。flavor
实现选择层的退役与 pi 定位决策的经过见
[设计历史 §2](velites-harness-design-history.md#2-切换期决策原-9-历史段落)。

**回退**：单节点异常把该 agent 节点的 `execution.runtime` 改回 `pi` 并发布；
系统性异常逐个 agent 节点同法迁回 `pi` 并发布，没有跨节点默认开关。沙箱异常当前需发版调整
（`velites_no_sandbox` 配置项已随 `workflows.pi` 退役；`execution.no_sandbox`
在 manifest 恒为 false）。

**worker bundle 与部署**：二进制不打进 bundle（bundle 只带 skill + prompt）。
#254 起 runtime 声明 = 启动时自动探测（自带副本 `data/bin/` 优先、PATH
兜底），探测到即启用、`disabled_runtimes` 反选停用；#381 起执行器不进
worker 镜像——velites 经 compose 外挂（`AGENT_WORKER_EXPECT_RUNTIMES`
守卫防漏挂载），code 池沙箱则由镜像内置的 `velites-sandbox` 独立 bin 承担
（#383，与 harness 分家）。容器部署前置：bwrap setuid 仍在镜像内；容器
seccomp 需放行 `unshare`（见 §5 沙箱小节的运行时要求）。

**Pi CLI 安装与验证**（仅 `execution.runtime: pi` 的 agent 节点需要）：

```bash
npm install -g --ignore-scripts @earendil-works/pi-coding-agent
pi                      # 交互式完成认证
./scripts/check-pi.sh   # 验证安装与认证状态
```

之后把 workflow 中每个目标 agent 节点的 `execution.runtime` 设为 `pi` 并发布即可。

### `json patch` 的 Host/Worker 版本偏斜（#1684）

Host `tool_catalog_json.py` 与新二进制的 `json` spec 逐字镜像，`name=json`、`tier=opt-in`
和其他 catalog entry 顺序不变，manifest 仍只携带既有 `tools` 字符串数组。新 Host + 旧
Worker 时，模型实际看到的是旧 velites 生成的 spec，其中没有 `op=patch`；若绕过 spec
伪造该 op，旧二进制按未知操作快速失败，必须先升级 Worker 挂载的 velites 再使用 patch。
旧 Host + 新 Worker 不会经 Host 目录/API 指导模型使用新 op，直接伪造则由运行时按参数
契约处理。此能力不需要 Worker Python、claim/discovery、frontend types 或事件协议变更，
功能 PR 不锁步 bump Cargo 版本。

### `read_media` 的 Host/Worker 版本偏斜（#1603）

Host `server/app/agent_runtime/tool_catalog.py` 是 `velites tools list --json` 的静态镜像，
跨二进制契约测试要求 `read_media` 位于 `opt-in` 且默认三件套不变；Studio 现有工具选择器
直接消费该目录，保存/重载与 frozen manifest 仍只携带既有 `tools` 字符串数组，协议形状不变。
新 Host + 旧 Worker：旧二进制不认识 `read_media`，启动参数校验 fail-fast，应先升级 Worker
的 velites 再选择该工具，不能静默删除后继续跑。旧 Host + 新 Worker：目录/API 不提供新选项，
手工伪造的新 tools 在 Host dispatch 校验处拒绝。新二进制 + 未声明 `image-input` 的旧
models.json：仍在首次 provider 调用前失败。上述矩阵不依赖实时目录、模型能力广播、新
discovery 或 claim 协议；Worker 按既有二进制探测启用 runtime 即可。

### `context_compaction` 的 Host/Worker 版本偏斜（#1671 P1）

新 Host 向旧二进制传压缩 flag 会按未知参数 fail-fast；旧 Host + 新二进制因无 flag 而保持 off。
P1 Host/Worker 集成已落地：Host 只映射 manifest config 中四个已解析的白名单非 secret
compaction 键，旧 manifest 与无压缩配置的 replay 不发 flag；shared allowlist 保留
`context_compaction`，Worker 归档沿用现有 summary/error 脱敏，Host token parser 对每个 applied/failed
`summaryUsage` 单次计量且主轮 `message_end` 不变。新二进制产生的 `context_compaction` /
`requestKind` 仍要求 Host/Worker 同步升级：旧 allowlist 会丢归档，旧 token parser 不会累计
`summaryUsage`。摘要复用同一 provider/model，不新增凭据来源或数据目的地；secret 仍不得经
CLI 或自定义 prompt 传递。

### 新增 agent runtime 接入指南

新 runtime（如某个新的 coding-agent CLI）按 adapter 机制接入，改动面：

1. **Host adapter**：新建 `server/app/agent_runtime/<name>.py`——实现
   `build_command(manifest, *, skill_dir, session_dir, session_name, prompt_file, prompt_instruction)`
   与 `ADAPTER = RuntimeAdapter(name, binary, build_command, execution=ExecutionContract(...))`
   （execution 契约声明 provider/model/thinking 哪些支持、哪些必填；
   `pi.py` / `velites.py` 是模板）。
2. **catalog 注册**：`server/app/agent_runtime/catalog.py` 的 `_ADAPTERS`
   加入该 adapter——`AGENT_RUNTIMES` 自动成为新全集。
3. **三处 Literal**：`agent_catalog/definition.py`、
   `routes/agent_definition_contracts.py`、`routes/agent_catalog_contracts.py`
   的 `runtime: Literal[...]` 加新值，随后跑
   `scripts/generate-api-types.sh` 重生成 `frontend/src/generated/api.ts`。
4. **Worker 侧**：`worker/runtime/catalog.py`（RUNTIME_CATALOG 条目：名称/
   描述/二进制/install_hint）、`worker/runtime/models.py`（模型发现
   adapter）、`worker/cli_args.py`（`--disable-runtime` choices）。
5. **测试**：`tests/agent_runtime/test_runtime_catalog.py` 自动把上述
   集合钉住全等（改 EXPECTED 即可）；argv golden 镜像
   `tests/agent_runtime/test_execution_contracts.py` /
   `tests/workflows/test_velites_command.py` 结构；端到端参照
   `tests/full/test_velites_harness_e2e.py`（fake 二进制模式）。
6. **硬要求**：runtime 必须在 stdout 产出 pi 兼容 JSONL 事件子集
   （`velites/schema/events.schema.json`）——UI 预览、失败检测与 token
   计量都消费它；产不出流式事件的 runtime 不接（openclaw 即因此退役，
   其一次性 envelope 无中间事件、无 token usage）。事件 schema 改动必须
   同步该 schema 文件并保持契约测试 `velites/tests/schema_current.rs` /
   `golden_events.rs` 通过；禁止引入 delta 事件（`message_update` /
   `tool_execution_update`）。

历史参考：openclaw 曾按上述步骤完整接入后整体退役（#75），见
[设计历史 §2](velites-harness-design-history.md#2-切换期决策原-9-历史段落)。

## 10. Quality Impact

- **已注册 invariant**（见 `config/architecture/architecture-invariants.yaml`）：
  - `EXEC-EVENT-SCHEMA-001`：velites 事件 schema 与 Host 消费字段契约一致
    （quick：schema 导出 + Python 契约测试）；
  - `EXEC-HARNESS-ISOLATION-001`：harness 无自动发现——上下文来源仅
    system-prompt/skill/prompt 三者（quick：含 AGENTS.md 的 fixture 目录执行，
    断言首条 message 不含其内容）；
  - `EXEC-HARNESS-BUDGET-001`：预算耗尽必以 `agent_end{budget_exceeded}` 收尾
    （quick：stub provider 集成测试；摘要 usage 计入同一总预算且不消耗 turn_index）；
  - `EXEC-HARNESS-CONTEXT-COMPACTION-001`：压缩默认 off，保留完整轮与静态/初始上下文，
    candidate 校验后原子替换，失败/取消不改写，retry/requestKind 与 summary usage 符合协议
    （quick：45 轮 ASCII+CJK 离线长历史、多工具配对、OpenAI/Anthropic 本地 wire 与 signed thinking、
    重复压缩、无效摘要矩阵、session 故障注入、HTTP/backoff 取消、budget wrap-up 与 mutation 反证）；
  - `EXEC-HARNESS-SANDBOX-001`：默认沙箱下 bash 工具无法读写
    cwd/session dir/`/tmp` 之外的文件（quick：沙箱集成测试——尝试读用户 home
    敏感路径、写仓库外路径，断言 `tool_execution_end{isError: true}`）；
    沙箱不可用时 fail-closed（exit≠0），不降级；
- **测试**：velites 已交付真二进制 + stub provider 的集成测试（quick lane），
  pi runtime 仍保留其既有测试策略；
- **压力门禁（未实施）**：并发 RSS/启动延迟基准纳入 stress lane（对照 PoC 基线：单发 RSS
  <30 MB、冷启动 <50 ms）——`scripts/stress/` 与 CI stress lane 目前均无 velites
  基准，仍为待落地项；
- **体积预算**：`velites/src` Rust 源码按 effective-line ceiling 单调治理，新模块只首次登记，
  旧 ceiling 不上抬；Rust 集成测试遵循 800 行主动拆分 / 1000 行硬上限。CI rust lane 执行
  `cargo fmt --check`、`clippy -D warnings`、`cargo test --locked`，按路径裁剪；
- **安全**：secret 不上命令行（`ps` 可见）这一条保留；凭据走 0600 配置文件 +
  env 覆盖（已实现，§7），vault 打通为后续扩展；VAULT-SECRET-001 边界不变化——harness 不接触 vault；
  文件系统沙箱默认开启（§5 沙箱小节，EXEC-HARNESS-SANDBOX-001），回应 2026-07-31
  pi 扫全仓库事故；#1603 图片面以 Rust 攻击面测试覆盖逃逸/symlink/目录/FIFO、magic 与真实
  解码、超限/像素炸弹、run 累计预算、非视觉模型零 HTTP、多 tool_call/多轮、请求体上限和
  session/event 无 Base64；Python Host/Worker parity 与真二进制 + stub SSE 垂直 E2E 覆盖
  固定联系表第二请求、映射/证据/不确定性的脚本化数据流和归档。该 E2E 不冒充真实模型视觉
  语义验收；真实视觉 smoke 只有在运维者显式配置能力且凭据可用时才执行，否则交付中标记未执行；
  #1684 定向 patch 以 raw-bytes 不变断言覆盖 selector/Unicode/白名单/有序 undo/中间预算/
  重复 key/沙箱与 rename 故障，另有真二进制 patch→get、双进程完整批次、Host catalog 对账、
  有效 mutation 及显式 4 MiB 严格解析和 128 项×近 300k nodes CPU/RSS 复测；
- **文档**：README 增 velites 章节；本文件进 `docs/architecture/`；
  AGENTS.md 第 6 节 executor 扩展链补 velites 边界说明。

## 11. 里程碑 / 12. 风险与开放问题

已拆入 [velites-harness-design-history.md](velites-harness-design-history.md) §3/§4（立项时的
里程碑计划与开放问题，均已落地或已决）。
