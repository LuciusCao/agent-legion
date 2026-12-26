# Agent Legion 架构文档

本目录存放 Agent Legion 的**统一架构文档**，描述当前系统的模块划分、数据流和关键设计决策。

## 系统总览

```
Browser (React SPA: 运维控制台 + Studio)
   │ REST / SSE / WebSocket
   ▼
FastAPI Host ─────────────────────────────────────────────────┐
   │ routes → services → workflows (DAG scheduler)            │
   │ studio_chat → ACP agent 子进程 → MCP 工具面（scoped token）│
   │                        │ capacity leases                 │
   ▼                        ▼                                 ▼
PostgreSQL           Implicit code pool             Agent Workers (remote)
(control plane)      workflow code nodes            claim → run → presigned upload
                            │                                 │
                            ▼                                 ▼
        实例对象存储（S3 / SeaweedFS）：job 产物权威副本、材料
        data/：执行暂存与可淘汰缓存、日志、运行痕迹
agent nodes → velites / Pi CLI → skills (local in-place git, pins in DB skill_lock)
```

- **Backend**: Python 3.11+, FastAPI, Uvicorn, PostgreSQL
- **Frontend**: React 18, TypeScript, Vite, TanStack Query, Zustand, MUI v6, XYFlow
- **Agent harness**: velites (Rust, `velites/`) or Pi CLI (Node)
- **Tooling**: `uv` + Ruff + mypy (Python), npm + ESLint + Prettier (frontend),
  pytest + Vitest + cargo test

关键设计规则（由架构检查强制，见仓库根 [AGENTS.md](../../AGENTS.md) 与
[architecture-evidence-matrix.md](architecture-evidence-matrix.md)）：

- Workflow 节点声明 `capability` 与显式执行类型（`type: code | agent`，另有
  `start` / `approval`）。agent 节点自含的 `execution.runtime` 是执行档案唯一的
  authoring 来源（EXEC-AGENT-PROFILE-001）；#805 / schema v105 把存量 active
  revision 与有效 draft 的默认值逐字段物化到 agent 节点，旧 stored snapshot 与
  queued manifest 只经显式只读兼容层保留原冻结语义。未声明 runtime 的 legacy
  agent 节点仍按 capability 解析到 published Agent 定义，不得凭空补默认 runtime。
  agent 节点可声明 `skill` 内容绑定（`key` + 可选 `ref`，#76）；code 节点解析到
  已发布的 `node_code`。
- Route 是薄 HTTP 适配层；业务逻辑在 service；执行容量一律经 lease 申请
  （`server/app/executors/leases.py`；executor 定义/绑定概念已随 schema v47 退役）。
- 前端 transport 类型从后端 OpenAPI schema 生成
  （`frontend/src/generated/api.ts`），禁止手写。
- Secret 只进 vault 或 env —— tracked 配置 yaml 在启动时拒绝 secret 值。

## 现行文档（描述当前系统状态）

| 模块 | 文档 | 职责 |
|------|------|------|
| 后端 | [backend.md](backend.md) | FastAPI 服务、数据库、外部服务连接、配置治理 |
| 前端 | [frontend.md](frontend.md) | React SPA、状态管理、UI 组件 |
| 部署约束 | [deployment.md](deployment.md) | 部署形态的硬约束：Worker 容器特权边界、Host 单副本、浏览器安全头与低权读面；配置来源（部署步骤见 `docs/agent-worker-deployment.md`） |
| Agent Worker | [agent-worker.md](agent-worker.md) | Worker 设计与实现细节：runtime 声明与 agent 准入、code 任务 secret 边界、velites 安置与升级语义（#831）、控制面鉴权判定模型（#489/#923）、控制台入口与引导判定（操作步骤见 `docs/agent-worker-deployment.md`） |
| 质量门 | [local-quality-gates.md](local-quality-gates.md) | 本地 hooks + GitHub Actions CI 的门禁层级、凭证与分支保护策略 |
| 评审收敛 | [review-convergence.md](review-convergence.md) | 自动评审 finding 的阻塞/非阻塞分诊、缺陷族普查、高风险面对抗式复验与停止条件（#835） |
| 项目结构 | [project-structure.md](project-structure.md) | 仓库目录地图（列到有意义的层级） |
| velites harness | [velites-harness.md](velites-harness.md) | 自研 Rust agent harness（velites 执行内核）现行规格：事件 schema、可控性与沙箱、CLI、provider、工具、runtime 接入指南 |
| 证据矩阵 | [architecture-evidence-matrix.md](architecture-evidence-matrix.md) | 架构承诺的反向审计证据矩阵（与 `config/architecture/` invariant registry 对齐） |
| 执行代次协议 | [execution-generation.md](execution-generation.md) | EXEC-GENERATION-001 执行代次协议（#759/#645）：代次列与 bump/CAS 面、锁序与批序全序、三平面一致性与并发对抗审查 checklist |
| 产物身份状态空间 | [artifact-identity-state-space.md](artifact-identity-state-space.md) | 产物身份协议的网格模型（#876）：生命周期六阶段 × 八变异轴 × 八不变量（EXEC-INPUT-IDENTITY-001 / EXEC-VALIDATION-VIEW-001）逐格钉测试/论证，一致性检查防腐 |
| Studio 草稿-校验-发布契约 | [studio-draft-publish-contract.md](studio-draft-publish-contract.md) | studio 草稿编辑的三台协作状态机（保存/自动校验/发布）迁移表 + 组合 invariant 表与变更纪律（#633/#804） |
| Studio 本地文件编辑 | [studio-local-authoring-contract.md](studio-local-authoring-contract.md) | Git 内容归属、shared 全量状态、传输预算与测试矩阵（#820） |
| Studio Agent 跨 workspace 只读访问与定向创作 | [studio-agent-cross-workspace-access.md](studio-agent-cross-workspace-access.md) | 显式 target 发现、workflow/config/skill/node/job 只读工具、pending 创作写入、实时 membership 鉴权与 IDOR/脱敏边界（#1569/#1636） |
| Studio chat 会话运行时 | [studio-chat-session-runtime.md](studio-chat-session-runtime.md) | 服务层 create/resume/Home 切换准入、在途启动排空与 shutdown 清理（STUDIO-RUNTIME-001/STUDIO-HOME-001）；会话层 Kimi 后台任务回执、空闲接续、自发回合与入站排队（#772/#806/#938/#972/#1029） |
| 节点 SDK / code 执行 | [node-sdk-and-worker-execution.md](node-sdk-and-worker-execution.md) | code 节点执行链（Host / Worker 两入口）、运行时契约、节点 SDK API、Worker code 协议、节点代码体积上限配置 |
| 材料与 runs | [materials-and-runs.md](materials-and-runs.md) | 条目 / 材料 / bundle / text / run 输入模型、start 入口契约、对象存储与物化缓存、产物版本 key 与直连 URL 固定（#853）、宿主水位只读观测（#1696 P1） |
| 共享资源库 | [shared-resources.md](shared-resources.md) | 跨 workspace 共享资源与不可变版本、单份对象、指定授权、显式版本选择 CAS、精确 pin、逻辑删除与 GC 保护（#1553） |
| Runs 异步模式 | [runs-async-mode.md](runs-async-mode.md) | runs 异步受理（202 + 句柄 + 轮询）：run_batches 状态行、items feeder、水位滴灌与盲重试语义（#1117） |
| 批量操作异步化 | [batch-ops-async.md](batch-ops-async.md) | 批量 job 端点大选择入队（202 + 句柄）：job_batch_operations 状态行 + 结果子表、逐 job 语义保持、重放护栏（#946） |
| velites 模型注册 | [velites-model-registry.md](velites-model-registry.md) | runtime-owned 模型发现与 velites provider registry（Worker 侧发现、Host 侧三元组路由） |
| 文档治理 | [docs-governance.md](docs-governance.md) | 文档漂移检查（退役术语基线 `docs_retired_terms` + 事实一致性 `docs_consistency`）的机制说明与维护指引 |

## 历史设计记录（时点快照，仅供溯源）

以下文档是设计定稿、实施计划或时点报告的存档，文中的 `path:line` 证据与
部分结论反映当时代码；与现行语义冲突时以代码、现行文档与
`config/architecture/architecture-invariants.yaml` 为准。各文开头的状态
banner 标注了后续演进对其中结论的修订。

| 文档 | 说明 |
|------|------|
| [custom-workflow-nodes-design.md](custom-workflow-nodes-design.md) | DB-backed 自定义节点代码设计（已实现；path 绑定与 executor 概念后续的退役见文首 banner） |
| [agent-config-governance.md](agent-config-governance.md) | Agent 配置治理定稿（yaml `agents:` / `workflows.pi` 退役，已完成） |
| [agent-config-implementation-plan.md](agent-config-implementation-plan.md) | 上述治理的详细实施计划（已完成） |
| [workflow-studio-evolution-design.md](workflow-studio-evolution-design.md) | Studio 定位（agent authoring + 可视化调优发布台）与阶段路线 |
| [studio-phase3-implementation-plan.md](studio-phase3-implementation-plan.md) | Studio 内置 agent 实施计划（MCP/ACP 三层分离，已落地） |
| [studio-node-type-selector-design.md](studio-node-type-selector-design.md) | Studio 节点类型抽象落地设计：inspector 类型选择器 + 按类型注册 section 集（#392，已实施） |
| [velites-runtime-promotion.md](velites-runtime-promotion.md) | velites 升格为一级 runtime 的实施计划（已落地） |
| [velites-poc-report.md](velites-poc-report.md) | 时点报告（2026-07-31）：pi_agent_rust 替换 Node Pi CLI 的 PoC 验证 |
| [velites-m2-validation.md](velites-m2-validation.md) | 时点报告（2026-07-31）：velites 与 Node pi 真 gateway 对照验证 |
| [risk-review-2026-06-13.md](risk-review-2026-06-13.md) | 2026-06-13 时点架构风险快照 |
| [risk-review-2026-07-18.md](risk-review-2026-07-18.md) | 2026-07-18 架构 Review：扩展性、可维护性与分布式演进路线 |
| [workflow-key-retirement-inventory.md](workflow-key-retirement-inventory.md) | `workflow_key` 退役盘点（issue #211 Phase 1 产出，退役执行的输入清单） |
| [llm-output-budget-design.md](llm-output-budget-design.md) | LLM 节点单次输出预算与触顶续写（#952）：P0 显式输出预算参数 + 触顶归因已落地，自动续写为设计草案（待 owner 决策） |
| [velites-harness-design-history.md](velites-harness-design-history.md) | velites 立项动机、升格期灰度路径、里程碑与立项时开放问题（#1103 自 velites-harness.md 拆出） |
| [node-sdk-and-worker-execution-design.md](node-sdk-and-worker-execution-design.md) | 节点 SDK（NodeContext）与 code 节点执行迁移 Worker 的合并设计（Issue #30/#82，批次 1/2 已实施、批次 3 已取消；现行参考见 node-sdk-and-worker-execution.md） |
| [materials-and-runs-design.md](materials-and-runs-design.md) | 材料与 runs 输入模型重设计：决策表、场景、路线 A 迁移与分阶段实施（现行参考见 materials-and-runs.md） |
| [artifact-direct-url-pinning.md](artifact-direct-url-pinning.md) | 产物直连 URL 版本固定（#853）：候选方案对比与 SeaweedFS 实测（现行参考见 materials-and-runs.md §4.5） |
| [instance-settings-legacy-concepts-governance.md](instance-settings-legacy-concepts-governance.md) | `workflows.enabled` 退役与 `code_capacity` 改述（0 = 纯控制面模式）的治理定稿（#385/#386/#389；现行参考见 backend.md） |
| [execution-snapshot-retirement-draft.md](execution-snapshot-retirement-draft.md) | `jobs.workflow_definition_snapshot_json` 瘦身（#354 方案 3）的评估结论与迁移草案（设计草案，未实施；草拟的 v72 编号已被占用，见文首补注） |

## Studio 文档导航

Studio（可视化编排 + 内置 agent 对话）的文档分散在上面两张表与 `docs/` 根下，按主题汇总：

| 主题 | 文档 | 性质 |
|------|------|------|
| 草稿-校验-发布状态机 | [studio-draft-publish-contract.md](studio-draft-publish-contract.md) | 现行契约 |
| 本地文件编辑与 Git 内容归属 | [studio-local-authoring-contract.md](studio-local-authoring-contract.md) | 现行契约 |
| Agent 跨 workspace 显式 target 只读与定向创作 | [studio-agent-cross-workspace-access.md](studio-agent-cross-workspace-access.md) | 现行契约 |
| 会话运行时（服务生命周期 + Kimi 后台任务接续） | [studio-chat-session-runtime.md](studio-chat-session-runtime.md) | 现行契约 |
| MCP 工具面与外部 agent 接入 | [../studio-agent-mcp.md](../studio-agent-mcp.md) | 现行运维/集成文档 |
| 定位与阶段路线 | [workflow-studio-evolution-design.md](workflow-studio-evolution-design.md) | 历史设计记录 |
| 内置 agent（MCP/ACP 三层分离） | [studio-phase3-implementation-plan.md](studio-phase3-implementation-plan.md) | 历史设计记录 |
| 节点类型选择器 | [studio-node-type-selector-design.md](studio-node-type-selector-design.md) | 历史设计记录 |

## 索引约定

索引完整性约定：本目录新增 `.md` 文件必须同时登记进「现行文档」或
「历史设计记录」其中一张表（PR 检查项）；未登记的文件视为索引债。
