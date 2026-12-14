# 前端架构

## Overview

Agent Legion 前端是 React 18 + TypeScript SPA，使用 Vite 构建。UI 基于 `@mui/material` (MUI v6) + CSS Modules + 自定义 CSS。

核心职责：

- Workspace 列表与详情展示
- Job 列表、Job Detail（含 DAG、产物预览与可定制预览面板、日志、排查助手）
- Workflow Studio（工作流可视化编辑）
- Token Usage 用量统计
- Settings（Workspace / 全局设置 / 外部服务连接等）
- 通过 SSE 接收后端事件，通过 WebSocket 接收 Agent 状态

## Directory Structure

```
frontend/src/
├── main.tsx                # React 入口
├── App.tsx                 # 应用壳（渲染 AppRoutes + 全局 Toast，建立 agents WebSocket；ThemeProvider 在 main.tsx）
├── AppRoutes.tsx           # React Router v6 路由定义
├── api/                    # 按领域拆分的 API 层
│   ├── index.ts            # barrel：纯 re-export 各领域模块
│   ├── core.ts             # 通用请求封装
│   ├── workspaceApi.ts / jobsApi.ts / jobApi.ts / jobBatchApi.ts / jobSnapshot.ts
│   ├── workflows.ts / workflowRevisions.ts / workflowDraftCompare.ts
│   └── ...                 # agentCatalogApi、packages、tokenUsage 等
├── generated/
│   └── api.ts              # OpenAPI 生成的传输类型
├── pages/                  # 路由级页面
│   ├── LoginPage.tsx
│   ├── SetupPage.tsx
│   ├── DashboardPage.tsx
│   ├── MonitoringPage.tsx
│   ├── WorkspaceMainPage.tsx
│   ├── JobDetailPage.tsx
│   ├── SettingsPage.tsx
│   ├── GlobalSettingsPage.tsx
│   ├── UsersAdminPage.tsx
│   ├── QualityPage.tsx
│   ├── TokenUsagePage.tsx
│   ├── WorkflowStudioPage.tsx   # 薄页面壳（实现体在 features/workflowStudio/）
│   └── jobDetail/          # Job Detail 子组件
├── routes/                 # 懒加载页面表与 admin 子路由（AdminRoutes）
├── features/               # 跨页面的大型功能域
│   ├── workflowStudio/     # Workflow Studio（canvas / inspector / code-editor / chat / validation / shared 子域）
│   ├── agentPanelDock/     # 可拖拽、可缩放的非模态 agent 对话面板容器（#795）
│   ├── jobDiagnosis/       # Job Detail「排查助手」Dock 与动作建议卡
│   └── previewPanel/       # 可定制预览面板（#328）：iframe 宿主、只读桥、「定制预览」Dock 与草稿治理
├── layouts/                # 布局组件
│   ├── AppShell.tsx
│   └── WorkspaceLayout.tsx
├── components/             # 可复用 UI 组件（按领域子目录组织）
│   ├── job/                # Job 列表/操作组件（JobList、JobActionBar、JobProgressPanel 等）
│   ├── dag/                # DAG 图组件（DagGraph、DagNode、DagStepper 等）
│   ├── artifact/           # 产物组件（ArtifactListDialog、ArtifactPopover、ArtifactPreviewDialog）
│   ├── tokenUsage/         # Token 用量组件（TokenUsagePanel、TokenUsageDialog 等）
│   ├── question/           # 审题内容组件（QuestionContentPanel、QuestionAnnotations 等）
│   ├── JobRerunDialog/     # Job 重跑对话框（已有子目录）
│   ├── settings/           # Settings 区块组件（已有子目录）
│   ├── AddItemsDialog.tsx      # runs 添加条目对话框
│   ├── AddItemsUploadPanel.tsx # 条目类型面板：material 上传
│   ├── AddItemsRefPanel.tsx    # 条目类型面板：ref 外部引用
│   ├── AddItemsBundlePanel.tsx # 条目类型面板：bundle 文件夹
│   ├── AddItemsTextPanel.tsx   # 条目类型面板：直接输入文本
│   ├── preview/                # 通用产物预览（previewRegistry 渲染器注册表、预览卡片）
│   ├── RichText.tsx              # CMS 富文本（HTML + LaTeX）统一渲染
│   └── ...
├── stores/                 # Zustand 客户端状态管理
│   ├── jobStore.ts         # job/ 家族唯一对外入口（shim re-export）
│   ├── job/                # Job 领域子状态
│   ├── setting/
│   └── ...
├── hooks/                  # React 自定义 Hooks
│   ├── useWorkspaceEvents.ts
│   ├── useDashboardEvents.ts
│   └── ...
├── lib/                    # 纯工具函数
│   ├── jobDag.ts
│   ├── jobRuns.ts
│   ├── workflowNodes.ts
│   └── ...
├── types/                  # 类型声明
├── testing/                # 测试辅助（mock、fixture、TestMemoryRouter）
└── styles.css              # 全局样式
```

## Data Flow

```
用户交互 → React Query / Zustand Store → api/ 模块 → FastAPI 后端
              ↓
        组件重新渲染 ← SSE / WebSocket 事件推送
```

- 服务端状态（workspace、job、workflow 等）优先通过 **React Query**（`@tanstack/react-query`）获取与缓存，Zustand 保留客户端 UI 状态。
- Workspace / Job 状态变更通过 SSE 推送。
- Agent 状态通过 WebSocket (`/api/agents`) 推送。
- 前端 `api/` 层负责按领域组织请求，经 `api/index.ts` barrel 统一导出。

## Key Decisions

- 使用 Zustand 管理客户端 UI 状态，服务端状态通过 React Query 获取、缓存与失效，降低样板代码。
- 状态按领域拆分（`jobStore`、`job/*`、`setting/*` 等），避免单文件过大。
- 使用 MUI v6 组件库 + CSS Modules 管理局部样式。
- 路由定义集中在 `AppRoutes.tsx`；`App.tsx` 只负责渲染 `AppRoutes`、全局 Toast 与 agents WebSocket 连接，应用级 Provider（如 ThemeProvider）在 `main.tsx`。
- 前端传输类型必须从 `frontend/src/generated/api.ts` 派生，禁止手写重复类型。
- AppBar 默认以动作区域换行处理窄屏，保留导航和动作可达性；只有自行实现响应式收纳的消费者可显式选择 `actionsLayout="single-row"`。任务详情由 `JobDetailToolbar` 负责图标化与菜单分级，不能把其保宽要求施加给 Workspace 列表、设置等其它 AppBar 消费者。顶栏允许增高，浮层继续通过 `useAppBarBottom` 实测定位。

## API Surface / Interface

<!-- AUTO-GENERATED: scripts/generate_architecture.py -->

### 页面路由

| 路径 | 页面组件 |
|------|----------|
| `/login` | LoginPage |
| `/setup` | SetupPage |
| `/admin/onboarding` | GlobalOnboardingPage |
| `/admin/*` | AdminRoutes |
| `/` | DashboardPage |
| `/monitoring` | MonitoringPage |
| `/workspaces/:workspaceId` | WorkspaceLayout |
| `/workspaces/:workspaceId` | WorkspaceMainPage |
| `/workspaces/:workspaceId/jobs/:jobId` | JobDetailPage |
| `/workspaces/:workspaceId` | Outlet |
| `/workspaces/:workspaceId/resources` | ResourceLibraryPage |
| `/workspaces/:workspaceId/resources/:resourceId` | ResourceManagePage |
| `/workspaces/:workspaceId/tasks` | TaskCenterPage |
| `/workspaces/:workspaceId/settings` | SettingsPage |
| `/workspaces/:workspaceId/token-usage` | TokenUsagePage |
| `/workspaces/:workspaceId/monitoring` | MonitoringPage |
| `/workspaces/:workspaceId/quality` | QualityPage |
| `/workspaces/:workspaceId/workflow-studio` | WorkflowStudioPage |

<!-- END AUTO-GENERATED -->

## Technology Stack

- React 18
- TypeScript 5.8
- Vite
- React Router v6
- React Query (`@tanstack/react-query`)
- Zustand
- `@mui/material` (MUI v6)
- `@xyflow/react` (React Flow)
- `dagre`
- `katex`
- `@tanstack/react-virtual`

## Tooling

- **Linter**: ESLint 10 + `typescript-eslint` + `eslint-plugin-react-hooks`
- **Formatter**: Prettier（`semi: false`, `singleQuote: true`, `tabWidth: 2`）
- 常用脚本：
  - `npm run dev`
  - `npm run build`
  - `npm run typecheck`
  - `npm run preview`
  - `npm run api:generate`
  - `npm run api:check`
  - `npm run test`
  - `npm run test:coverage`
  - `npm run lint`
  - `npm run lint:fix`
  - `npm run format`
  - `npm run format:check`

## Testing Conventions

- 测试框架：Vitest + `@testing-library/react` + jsdom。
- 覆盖率阈值（`vite.config.ts`）：lines 86 / functions 80 / branches 72 / statements 82。
- 测试辅助位于 `frontend/src/testing/`：
  - `eventSourceMock.ts` — `EventSource` mock
  - `TestMemoryRouter.tsx` — 测试用路由包装器
  - `fixtures.ts` — 通用测试数据
- 全局测试设置：`frontend/src/test-setup.ts`，包含 console-error 断言辅助、`ResizeObserver` / `IntersectionObserver` mock 等。

## UI Behavior Notes

- 前端界面语言为中文。
- UI 图标一律 MaterialIcon（`@mui/icons-material`），禁止在代码中引入 emoji 区段字符（U+1F300–1FAFF / 2600–26FF / 2700–27BF / 2B00–2BFF / FE0F）；存量 workflowStudio 状态字形（⚠/✓/✗ 等）按 （路径, 码点, occurrences） 钉在 `config/architecture/frontend-emoji-exemptions.json`，由 `scripts/architecture/frontend_emoji.py` 精确校验出现次数与同码点新增/减少命中（#1354/#1374，M48 验收惯例的防回退）。
- Workspace 列表展示 job 统计、最近活动和快速操作。
- Job Detail 包含 DAG 图、Stepper、产物（Artifact）面板、日志。左栏实体面板（`pages/jobDetail/EntityPanel`）统一经 `features/previewPanel/PreviewPanelSection` 渲染：workspace 已发布可定制预览面板 bundle（#328）时由沙箱 iframe 宿主 `PreviewPanelHost` 接管整栏（`allow-scripts`、永不 `allow-same-origin`、注入 CSP，经只读 postMessage 桥取当前任务数据；桥方法体在 `bridgeRequestHandler.ts`，#1146 起含媒体字节通道 `readArtifactBytes`——宿主注入 bootstrap 脚本（head 第一个，先于 bundle 任何代码）自建 MessageChannel、闭包持有面板侧端口并暴露 `window.__agentLegionPreviewBytes`，端口另一端上交宿主且每个挂载只接受第一次上交（#1178 复审：能力绑定初始文档，面板自导航即失效且永不重发），宿主用会话经 raw 端点流式取字节（512 MiB 上限，超限即取消流）transfer 回传，面板自建 blob URL 播放，CSP 放行 `media-src blob:`，init 消息带 `capabilities` 能力声明）；面板头的「定制预览」打开 `CustomizePreviewDock`，agent 经 MCP 预览面板工具写草稿，预览/发布/恢复默认等治理动作在 `PreviewPanelHeader`——「定制预览」入口与治理区仅 admin 可见。已发布定制面板时，面板头另有「定制面板 | 原始界面」显示模式切换（#528，`previewDisplayMode.ts`）：纯客户端查看偏好，按 workspace 存 localStorage，所有用户可用。无定制面板时回落内置三层结构（issue #11）：question 任务 = 结构化 `QuestionContentPanel`（gating 由 `questionPreviewManifest` 声明求值）+ 通用产物预览；其余 source_type 一律通用产物预览兜底（不再白屏）。通用预览 = 扩展名分类（`lib/previewKind`，.svg 强制 text 源码视图）→ 渲染器注册表（`components/preview/previewRegistry`，未命中兜底 text）→ 每产物一张卡片（文本类走 `queryKeys.jobArtifactText` 版本失效 + 512KB 截断；媒体类同源 raw URL 直连）；面板头勾选菜单与设置页 `PreviewConfigSection` 写同一份 workspace 级 `previewHidden` 配置（`useWorkspacePreviewConfig` 乐观更新）。
- Workspace 设置页自 #936 D1 起不再展示「历史 Agent 定义」；其专用 list/provenance wrapper、query key 与引用计数 helper 已删除。后端历史 Agent 行、list/detail/versions 与 scoped GET、MCP read、`/agent-provenance`、revision provenance、旧 job/replay 兼容读取均保留，Studio 的只读 `/api/agent-catalog` 消费不变。
- Workspace 设置「发布清单」（#120）通过真实 release-manifest API 查看、新增、删除并全量保存通用 artifact 名称；同一节点可选择一个或多个 outputs，空清单有效，未在当前工作流声明的既有名称保留展示。保存入口先经共享确认 Dialog 展示完整输出，确认前不写；编辑草稿冻结其起始 revision，慢刷新保留当前内容与未保存编辑，409 时在同样式 Dialog 中展示响应里的最新清单，由用户选择采用后再修改、重新确认；`current_user_role` 为 viewer 时首次展示即只读，admin/editor 可写；普通成员的节点 outputs 经 member-readable `/dag` 获取，不调用 admin-only active revision 端点。布局复用设置页分区、MUI 按钮与 MaterialIcon，窄屏下工具与保存动作换行、长名称任意点断行。
- Jobs 多选「打包」（#120）读取当前发布清单并以 revision/hash + idempotency key 创建不可变包，不提供临时 artifacts 挑选。`PackageHistoryDialog` 对列表中的每个包按 ID 获取真实类型与状态，区分 Legacy 包和不可变发布包；后者区分创建中与终态失败，展示逐 Job/artifact 状态、失败原因、Workflow/artifact 版本与 hash、包详情和按 ID 下载。`package_status` 与记录代次变化会重取 contents，即使终态 hash 仍为空也替换非终态原因；包已取消/失败而未处理的行显示「随包终止/未执行」，不展示 `build_in_progress` 占位原因，也不计为成功或真实失败。汇总计数仅在 ready/ready_with_failures 使用服务端 finalize 值；其他状态在 contents 成功加载后按逐 Job 行推导成功与真实失败，未加载或加载失败显示「—」，不使用 intake 旧计数。慢刷新及单次详情失败保留上次有效快照并显示错误，进行中的分享不因此卸载。Legacy 包保留重命名、锁定、删除和原文件名下载；不可变包内容仍为只读快照，但 admin/editor 可经真实 PATCH 锁定/解锁、经二次确认 DELETE，并在确有失败来源 Jobs 时 POST retry。viewer 不显示这些写入口，锁定只禁删，不影响下载、Share 或 retry；删除不影响源 Jobs 或目标 Workspace 已接收的 Share，外部先锁导致的 400 会同步本地锁定状态而非伪装删除成功。retry 复用 idempotency key，兼容同步结果与 202 任务受理，只把失败 Jobs 的当前源快照冻结进关联新包，不改原包；停留原详情时打开新包，在途已返回列表则保留列表。共享生命周期状态串行防重，慢操作聚焦文字 busy 公告，成功/失败与删除关闭后恢复明确焦点，390px 下列表操作换行且无横向溢出。
- 发布包「Share to Workspace」（#1548）以来源读取权限 + 目标编辑权限调用真实分享 API，`current_user_role` 只用于候选目标过滤，visible 不等于 editor，来源 viewer 仍可分享。浏览器按用户/来源包/目标保存 idempotency key，重复操作返回同一 receipt；长复制期间关闭、Escape 与目标切换均禁用，不提供假取消。目标接收确认经真实 bundle 读取汇总 Jobs/文件数并允许用户确认，内部 per-job bundle ID、manifest material ID 与存储信息不进入界面；目标输入删除后普通重复分享不会复活它，只有一次明确的新分享意图才轮换 key，该意图的失败/响应丢失重试沿用同一 key，直到成功或用户发起另一个新意图。分享状态、慢确认、403/404/409/422/503 错误均有独立提示，窄屏使用全屏对话框与带标签的详情卡片。
- 通用 run expansion（#1565）由 `WorkspaceRunDialog` 按 workspace member 可读的 `GET /workspaces/{id}/run-expansion` 安全投影分流，普通 workflow 继续使用 `AddItemsDialog`；非 admin editor 不再读取 admin-only active revision，投影只含 declaration、节点 key/label 与剔除 secret 属性的 `config_schema`，读取失败不静默回退。展开对话框先按 `offset/total` 遍历全部材料页，完成前不显示空态，读取失败可显式重试，workspace 切换会取消旧请求并清空选择；随后只列出经 `package_share_manifest` provenance 反查确认的已接收共享包；配置控件复用 settings 的 `config_schema` 表单，workspace settings 首载成功后才挂载表单并允许创建，读取失败可重试且保持创建禁用，未保存修改同样阻止创建，保存后才允许服务端按当前节点配置冻结 run。Task Center 将 `planning` 显示为「准备中」、`awaiting_confirmation` 显示为「待确认」，以待确认卡片内的 position cursor 分页展示通用 `title + source_job_id + params` 与 `planning_content_hash`，其中 `title` 为主名称、`source_job_id` 为次要来源信息，长文本在窄屏任意点换行；确认后 Jobs 与 Job Detail 沿用同一标题，重复标题不参与条目标识或去重；「确认并创建」复用 `POST /runs/{run_id}/resume`，暂停/继续/取消复用既有控制面。独立的 `controlsAllowed` 由 admin/editor 决定，viewer 保留 items/lineage 预览但隐藏全部写按钮，running/paused/queued 的暂停/继续/取消与 done/failed/cancelled 的归档同样受其约束；查看任务、逐条结果、下载和分页等只读操作不因该门控隐藏，不归档 `readonly` 语义复用。内部 planning run/job、bundle、manifest material 及其 ID 不进入这些视图；未过滤 Jobs 列表/snapshot/facets/stats 同样不展示 planning job。`runBatchToCard` 与 `jobBatchOpToCard` 分拆为独立 adapter，`taskCardModel` 继续提供 source-agnostic 类型与 re-export。
- Job Detail 的「输入与来源」通过 `GET /workspaces/{id}/jobs/{job_id}/input-sources` 展示条目序号、任意 JSON params、来源 Workspace/发布包/Job/revision/artifact 版本与 SHA-256；source/target content hash 一致时显示字节校验一致。普通 job 且无 params 时面板不渲染，viewer 使用同一只读路径；target bundle/material ID、storage key 与 planning 内部身份不渲染。
- Workflow Studio 支持可视化编辑 workflow 节点与边，并与修订历史集成。agent 节点的执行档案（EXEC-AGENT-PROFILE-001）只写节点草稿 YAML，Inspector「Agent 配置」区（`inspector/WorkflowNodeExecutionSection`）按节点自身 `execution.runtime` 分叉：已声明 runtime 时渲染 `WorkflowNodeProfileBody`，依次是 runtime 下拉 `WorkflowNodeRuntimeSelect`（只选当前节点 runtime，无继承项）、skill「目录 + 版本」`WorkflowNodeSkillEditor`、`WorkflowAgentExecutionDetails`；后者含「查看 Prompt / 浏览技能文件」预览入口、`WorkflowNodeRuntimeSettings`（直接编辑当前节点 provider/model/thinking，thinking 空值 = runtime 决定，末尾是面板内保存条 `WorkflowNodeRuntimeSaveBar`）与 tools 覆盖 `WorkflowNodeToolsEditor`（留空跟随 runtime 默认档）；节点自定义提示词与 `prompt_mode`（追加 / 覆写）在「查看 Prompt」预览面板（`WorkflowNodePromptEditor`）编辑。保存条提供「保存草稿」与「应用到运行」：后者只在草稿对比 `creates_revision === false` 时可用，走顶栏同一发布确认框；草稿对比与落库路径 `save_revision_runtime_or_publish` 共用同一判定 `revision_structurally_changed`（`server/app/services/workflow_revision_change.py`，#1114）：可原地更新 active revision 的 runtime 字段全集为：节点级 `execution` 的 provider / model / thinking / prompt / prompt_mode 与 agent 档案的 `tools` / `requires_labels`（M47 起归入 runtime 通道；权威口径见 backend.md「Runtime 通道：runtime 配置直存与版本化（M47）」），节点自身 `execution.runtime`（`structural_payload` 的 `profile_runtime`）属结构字段，改它必然发布新 revision，草稿对比随之给出 `creates_revision=true` 并在该节点的变更字段里标 `runtime`，保存条不提供「应用到运行」；摘要字段集合与谓词覆盖结构性对齐（`structural_payload` 的 asdict 相等覆盖到的字段变更时都有摘要条目，否则 Studio 从空摘要推 hasCompareChanges 会误禁发布，#1114 codex P2；M47 起 agent 档案的 `tools` / `requires_labels` 离开该集合——它们归入 runtime 通道（`PATCH /workspaces/{id}/workflow-runtime` 原地生效并追加配置版本行），草稿对比不再报它们）。没有有效 runtime 的 agent 节点——v93 未能内联的 legacy 节点，或手写 YAML 漏写 runtime 的节点——只给补 `execution.runtime` 的提示与 runtime 下拉（`WorkflowNodeLegacyAgentBody`），选定后切到上述编辑区；经画布新建 agent 节点或把节点切成 agent 时，由 `ensureAgentNodeRuntime` 自动写入 `velites`，不会落到该分支。code 与自含 agent 的 capability 均为可选标签：新建节点及 approval→code/agent 切换将缺省/空白规范化为 `''`，不回填 node key，也不再为 approval→code 弹出强制补值 prompt；既有非空值原样保留。Inspector「基本设置」以草稿为准，草稿省略或清空 capability 后不回显 published 值，既有节点名称与其他字段保持不变；无有效 runtime 的 legacy inspector 视图不变。发布 compare 对自含 agent 的 capability 变化仍判为 `breaking` 且产生新 revision，但风险提示说明这是能力标签变化、该节点不依赖 capability 路由；code 与无有效 runtime 的 legacy agent 继续提示执行器绑定可能失效，severity 与重跑约束不变。Inspector 没有控件、只能经「编辑 YAML」声明的档案字段：`requires_labels`、agent 节点的 `config_schema`（及其 revision 内 `config` 值；已发布 schema 的运行时覆盖值仍走「节点配置」区的 live 覆盖卡片）。历史 Agent 定义目录（`/api/agent-catalog`，只读）在 Studio 不参与编辑：节点未绑定 skill 时按 capability 为技能文件预览与 prompt 预览兜底取 skill（`WorkflowNodePreview`），以及画布节点路由摘要（`useStudioDag` → `resolveStudioNodeRouting` 按 capability 标出对应的历史 Agent id）。画布区 DAG 是唯一常驻主视图：变更与校验结果在右侧 Drawer（顶栏状态 chip 点击、校验完成、发布前 review 打开），YAML 编辑降级为画布工具栏「编辑 YAML」按钮打开的全屏 Dialog（结构性编辑唯一入口）。顶栏状态收敛为单个 chip：无变更显示「已同步」、查看历史 revision 显示「只读 vN」、有变更显示「未发布变更 N」（颜色编码风险等级，明细在 tooltip，点击打开变更面板），compare 计算中与「已保留当前草稿」并入同一 chip。
- Studio Agent 助手提供「对话 / 后台任务 / Workspace 权限」同级页签（#1152）：从现有 `background_task_status` / `background_task_finished` 消息按 `(acp_session_id, task_id)` 做 unknown-safe 分组，缺失 ACP 身份的 legacy 回执使用独立 null 域、不与已知身份合并，页签计数只反映当前会话；对话保留每个任务身份的首次观察与终态回执，任务页保留完整事件顺序、Agent/Bash 筛选、状态、动态耗时与终态摘要；同任务观察到终态后，迟到非终态只追加历史，重复终态仅合并有效证据，均不会清空已确认字段或重启计时。任务页通过现有 `useStudioChatHistory` 提供用户主动的「加载更早历史」入口，复用其 pending 防重入、hasMore 终止和会话代次守卫，不依赖隐藏对话容器。两个页签的子树均隐藏不卸载，composer 草稿、发送队列与 SSE 不因视图切换重建；该组合只在 `StudioChatPanel` 生效，不改变共用 `AgentChatPanel` 的其他载体或后端消息契约。
- Studio Agent 跨 Workspace 生产界面（#1569）：admin 保留完整 Workflow authoring，member 进入独立对话页；Workspace 发现按 full-session BFF 展示实时 `effective_role`，viewer 禁写、editor 只能发起待确认请求。Share/action 卡在首次 full-session BFF 成功前禁 confirm/cancel，之后以 BFF hash/version 为准并复核源/目标 RBAC，仅 pending 允许按 request 经 Web Locks 串行完成本地首次分配并迁移 legacy session key；confirming/confirmed 以 full-session owner BFF 的 accepted key 覆盖同 request 旧缓存并固定到当前 tab，不受外部改写影响，缺失 accepted key 时 fail-closed；BFF 补键前重查 target 当前角色，viewer 返回 null，non-owner 与 scoped DTO 不返回。锁或持久存储方法不可用时新分配 fail-closed，已接受键由 BFF 恢复，不伪造 sessionStorage 跨标签页恢复；Run 第一门只进入 planning，第二门逐页核对 API 实际 preview hash + items_total，items 分页不暴露 bundle/storage key 或内部 planning spec。确认对话框使用 MUI 焦点圈定与 onExited 焦点恢复，慢操作锁背景。Kimi Code/runtime、会话选择与新对话恢复 Dock 顶部标题区，顶部仅保留 Agent 助手、会话控制与关闭，不重复放置到 tabs 行。「对话 / 后台任务 / Workspace 权限」三个 tab 位于同一层级；Workspace 权限直接在 Dock 内容区展示当前/其他 Workspace、自然语言权限和「让 Agent 分享/运行」任务入口，首次打开才启用 discovery 查询，请求后切回对话 tab，不再创建 MUI Drawer、overlay 或 scrim。三个子树均隐藏不卸载，键盘方向键/Home/End 与 ARIA 关联保持；长名称和卡片在独立内容区滚动，390px 顶部控件不截断、页面无横向溢出。按钮/icon 共用中线，操作区分割线为 12px + 12px + 1px。真实 API Vitest 与 M57 隔离 Playwright 同覆盖角色矩阵、撤权、幂等、三 tab 与顶部 controls 几何、Workspace 权限内容滚动、移动和统一截图包。
- Studio 的结构与 Runtime 双通道都只读写节点执行配置：Runtime 切片只含 `nodes`，历史对话框仍可展示旧 `execution.*` changed-key 标签，但回滚只应用节点有效值，不复活 workflow 根级配置。人侧草稿、Studio-agent 建议/保存或 Runtime 请求携带已退役的根级 `execution` 键时不得静默丢弃或套用，须显示后端 422 的逐节点迁移指引，保存终态不自动重试。
- 节点类型体系（`start | code | agent | approval`）在 Inspector 里有专属编辑面：类型选择器（`inspector/NodeTypeSelect.tsx`）切换前做前置校验 + 确认弹窗（含按目标类型的字段清洗），Inspector 的 section 集按节点类型注册；`type: code` 节点走结构化 schema 编辑 + config 双通道（revision 快照 vs workspace live 覆盖）面板，`type: agent` 节点没有结构化 schema 编辑区（`config_schema` 声明在节点自身，经「编辑 YAML」维护；Agent 定义自 #1079 起不再有编辑入口）；approval 节点有画布徽标与节点创建入口（`WorkflowNodeApprovalConfigSection`）。
- Agent 发起的 workflow 发布请求（MCP `request_workflow_publish`）以 pending 确认对话框出现在 Studio——复用发布 review 组件展示 diff，用户确认/拒绝后 agent 经 `get_publish_request_status` 收到结果。
- Studio 写入确认（#1639）：人工与 Agent 的 Workflow 保存/发布、节点代码保存/发布、Prompt/运行配置、发布清单保存和现有 Agent pending action 统一走「操作入口 → 共享 MUI 确认 Dialog → 原结果/任务中心」。保存与发布分开且各自确认；普通代码保存只写未发布草稿，代码发布继续携带 `expected_hash`，运行配置明确对新执行即时生效，清单保持全量保存与 409 最新内容采用。Workflow 人工/Agent 发布继续共享 active revision 与原确认端点；Agent pending 的内部 hash/version/key 照常提交但不在普通 UI 展示，confirmed 只读且不提供重放入口。破坏性重置/历史覆盖在同一 Dialog 内勾选明确影响；取消、Escape、焦点恢复、在途防重和移动 44px 操作区共用 `ConfirmDialog` 行为。Agent 建议与运行配置确认绑定 session、workspace、suggestion 锚点和内容身份；变化、卸载、新会话或 busy 使旧确认失效，执行与版本落定前后都重验。
- Skill 选择链路合一为「目录 + 版本」两控件并回显实际执行版本（`node_runs.skill`）。
- Token Usage 页面展示 workspace / job / run 级别的 token 用量与成本。
- 全局 `Toast` 组件用于操作反馈。
