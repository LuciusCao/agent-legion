import yaml from 'js-yaml'

export type WorkflowYamlObject = {
  key?: string
  label?: string
  schema_version?: number
  intake?: unknown
  nodes?: Record<string, WorkflowYamlNode>
  edges?: WorkflowYamlEdge[]
}

export type WorkflowYamlSharedResource =
  | string
  | {
      resource_id?: string
      python_dependency?: { root?: string; imports?: string[] }
    }

export type WorkflowYamlNode = {
  // 显式类型：'start' 为入口契约节点，'approval' 为人工决策门
  // （EXEC-APPROVAL-001），'code' | 'agent' 为显式执行类型（#284）；
  // 'node' 是 #284 前的遗留写法（后端 loader 归一化为 'code'），仅作读取容忍。
  type?: 'start' | 'node' | 'approval' | 'code' | 'agent'
  accepted_item_types?: string[]
  // start 节点 text 条目的呈现配置（写路径 patchWorkflowNodeTextInput）。
  text_input?: unknown
  label?: string
  capability?: string
  // #76：节点级 skill 内容绑定。字符串形态（`skill: <key>`）与 mapping 形态
  // （`skill: {key, ref}`）都合法；ref 空 = latest（跟随仓库 HEAD，#322）。
  skill?: string | { key?: string; ref?: string }
  // #443：节点级工具声明（仅 agent 节点）；空/缺省 = 跟随 runtime 默认档。
  tools?: string[]
  // #1614：直接位于 start 后的 velites agent 可显式读取当前 job 的单个普通 material。
  material?: boolean
  shared_resources?: WorkflowYamlSharedResource[]
  after?: string[]
  inputs?: string[]
  outputs?: string[]
  terminal?: { outcome?: string }
  config_schema?: import('../../../types').ConfigSchema
  // config 值是自由 mapping：code 节点承载 schema 声明的参数值（#418
  // 面板结构化编辑），approval 节点限 rework_target/feedback_artifact
  // 白名单（后端 loader 校验，写路径 patchWorkflowNodeApprovalConfig）。
  config?: Record<string, unknown>
  // prettier-ignore
  execution?: { provider?: string; model?: string; thinking?: string; prompt?: string; prompt_mode?: string; runtime?: string }
  // #933/#935：自含执行档案的 Worker 标签要求（仅 agent 节点）。
  requires_labels?: Record<string, string>
}

/** 持久化 schema-v2 YAML 的边格式（loader._load_edges / revision_format
 * 序列化）：`edges: [{from, to, when}]`，`when` 内部为
 * {artifact, path, equals}（loader._load_condition）。注意与 API response
 * 的 WorkflowEdgeResponse（source/target/condition）区分：前者是 YAML 文本
 * 格式，后者是传输格式，映射在 workflowYamlDraftRecord / ghostNode 完成。 */
export type WorkflowYamlEdge = {
  from?: string
  to?: string
  when?: { artifact?: string; path?: string; equals?: unknown }
}

export function parseWorkflowYaml(rawYaml: string): WorkflowYamlObject {
  const parsed = yaml.load(rawYaml)
  if (!isMapping(parsed)) throw new Error('Workflow YAML must be a mapping')
  return parsed as WorkflowYamlObject
}

// 结构校验版解析（写路径专用）：语法合法但 nodes 是数组/字符串、或某
// 既有节点不是 mapping 的草稿，对象展开会把索引当节点键——写路径
// （如 appendWorkflowNode）覆盖保存前必须先过这道守卫。
const isMapping = (value: unknown) =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

export function parseWorkflowYamlStrictNodes(
  rawYaml: string
): WorkflowYamlObject {
  const draft = parseWorkflowYaml(rawYaml)
  const nodes = draft.nodes ?? {}
  if (!isMapping(nodes)) throw new Error('draft nodes is not a mapping')
  const badNode = Object.entries(nodes).find(([, n]) => !isMapping(n))
  if (badNode) throw new Error(`draft node ${badNode[0]} is not a mapping`)
  // edges 非数组时渲染侧 record 解析失败、画布回退已发布版本——同步拒绝。
  if (draft.edges !== undefined && !Array.isArray(draft.edges)) {
    throw new Error('draft edges is not an array')
  }
  return draft
}

export function dumpWorkflowYaml(value: WorkflowYamlObject): string {
  return yaml.dump(value, {
    lineWidth: 100,
    noRefs: true,
    sortKeys: false,
  })
}

export function parseWorkflowNode(
  rawYaml: string,
  nodeKey: string
): WorkflowYamlNode | undefined {
  try {
    const draft = parseWorkflowYaml(rawYaml)
    return draft.nodes?.[nodeKey]
  } catch {
    return undefined
  }
}

/** 渲染侧数组字段归一化（#1258 codex 四轮 P1）：inputs: foo（字符串）/
 * outputs: {a: 1}（mapping）/ after: 5（数字）这类合法 YAML 异形在编辑
 * 中途自动保存后可达；record/ghost 映射与编辑器直连 parse 的读路径都
 * 假定数组（ItemList .map、formatLines .join），非数组按空数组归一、
 * 非字符串元素过滤（不字符串化——[null] 不该变 ["null"]，元素级与容器级
 * 同策略，#1258 复验 P3 nit）——保「形状残缺不得渲染期抛异常」契约，
 * 不回退整份草稿。 */
export function normalizeStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is string => typeof item === 'string')
}

export function sharedResourceId(
  value: WorkflowYamlSharedResource
): string | undefined {
  return typeof value === 'string' ? value : value.resource_id
}

export function normalizeSharedResourceList(
  value: unknown
): WorkflowYamlSharedResource[] {
  if (!Array.isArray(value)) return []
  return value.filter(
    (item): item is WorkflowYamlSharedResource =>
      typeof item === 'string' ||
      (isMapping(item) && typeof item.resource_id === 'string')
  )
}
