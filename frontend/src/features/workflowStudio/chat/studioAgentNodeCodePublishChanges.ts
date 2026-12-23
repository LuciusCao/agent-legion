import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import type { StudioTargetAuthoringSnapshot } from '../../../api/studioAgentAuthoring'
import {
  buildAuthoringChangeModel,
  type AuthoringChangeModel,
  type StudioAuthoringRequest,
} from './studioAgentAuthoringChanges'

const SHA256 = /^[0-9a-f]{64}$/
const PUBLISH_ACTION_FIELDS = new Set([
  'kind',
  'node_key',
  'expected_draft_hash',
  'expected_capability',
])
const RESULT_KEYS = new Set(['node_key', 'node_code_version', 'node_code_hash'])
const ACTION_RESULT_TRANSPORT_FIELDS = new Set(
  Object.keys({
    batch_status: true,
    items_total: true,
    manifest_hash: true,
    manifest_material_id: true,
    manifest_revision: true,
    node_code_hash: true,
    node_code_previous_hash: true,
    node_code_version: true,
    node_key: true,
    operation_id: true,
    package_id: true,
    package_manifest_hash: true,
    package_status: true,
    run_id: true,
    run_status: true,
    share_id: true,
    share_status: true,
    shared_previous_snapshot_hash: true,
    shared_snapshot_generation: true,
    shared_snapshot_hash: true,
    skill_commit: true,
    skill_key: true,
    skill_previous_head: true,
    skill_tag: true,
    workflow_definition_hash: true,
    workflow_generation: true,
  } satisfies Record<keyof NonNullable<StudioActionRequest['result']>, true>)
)

export type StudioNodeCodePublishAction = Extract<
  StudioActionRequest['action'],
  { kind: 'node_code_publish' }
>
export type StudioNodeCodePublishRequest = StudioActionRequest & {
  action: StudioNodeCodePublishAction
}
export type StudioNodeCodePublishSnapshot = Extract<
  StudioTargetAuthoringSnapshot,
  { kind: 'node_code_publish' }
>
export type StudioNodeCodePublishResult = {
  nodeKey: string
  version: number
  hash: string
}
export type StudioNodeCodePublishChangeModel = AuthoringChangeModel & {
  emptyMessage?: string
}
export type StudioReviewRequest =
  | StudioAuthoringRequest
  | StudioNodeCodePublishRequest
export type StudioReviewChangeModel = AuthoringChangeModel & {
  emptyMessage?: string
}
export type StudioActionDetail = {
  label: string
  value: string
  full?: boolean
}

export function isStudioNodeCodePublishRequest(
  request: StudioActionRequest
): request is StudioNodeCodePublishRequest {
  return request.action.kind === 'node_code_publish'
}

export function validStudioNodeCodePublishResult(
  action: StudioNodeCodePublishAction,
  result: unknown
): result is NonNullable<StudioActionRequest['result']> {
  if (result === null || typeof result !== 'object' || Array.isArray(result))
    return false
  const record = result as Record<string, unknown>
  return (
    Object.entries(record).every(
      ([key, value]) =>
        ACTION_RESULT_TRANSPORT_FIELDS.has(key) &&
        (RESULT_KEYS.has(key) || value === null)
    ) &&
    record.node_key === action.node_key &&
    typeof record.node_code_version === 'number' &&
    Number.isInteger(record.node_code_version) &&
    record.node_code_version >= 1 &&
    record.node_code_hash === action.expected_draft_hash &&
    SHA256.test(action.expected_draft_hash)
  )
}

export function validStudioNodeCodePublishReceipt(
  record: Record<string, unknown>,
  action: Record<string, unknown>
): boolean {
  if (
    !Object.keys(action).every((key) => PUBLISH_ACTION_FIELDS.has(key)) ||
    typeof action.node_key !== 'string' ||
    action.node_key.length === 0 ||
    typeof action.expected_draft_hash !== 'string' ||
    !SHA256.test(action.expected_draft_hash) ||
    typeof action.expected_capability !== 'string'
  ) {
    return false
  }
  const publishAction = action as unknown as StudioNodeCodePublishAction
  return record.status === 'confirmed'
    ? validStudioNodeCodePublishResult(publishAction, record.result)
    : record.result === undefined || record.result === null
}

export function studioNodeCodePublishResult(
  request: StudioActionRequest
): StudioNodeCodePublishResult | null {
  if (
    !isStudioNodeCodePublishRequest(request) ||
    !['confirmed', 'confirming'].includes(request.status) ||
    !validStudioNodeCodePublishResult(request.action, request.result)
  ) {
    return null
  }
  return {
    nodeKey: request.result.node_key!,
    version: request.result.node_code_version!,
    hash: request.result.node_code_hash!,
  }
}

function activeNode(snapshot: StudioNodeCodePublishSnapshot, nodeKey: string) {
  return snapshot.active.workflow?.nodes.find((node) => node.key === nodeKey)
}

const versionLabel = (version: number | null | undefined): string =>
  typeof version === 'number' ? `v${version}` : '内置或空代码'

export function buildNodeCodePublishChangeModel(
  request: StudioNodeCodePublishRequest,
  snapshot: StudioNodeCodePublishSnapshot
): StudioNodeCodePublishChangeModel {
  if (snapshot.kind !== request.action.kind)
    throw new Error('Invalid node code publish preview')
  const action = request.action
  const result = studioNodeCodePublishResult(request)
  if (result || request.status === 'confirmed') {
    if (!result) throw new Error('Invalid node code publish result')
    return {
      current: true,
      currentLabel: `本次发布结果 · ${result.nodeKey} ${versionLabel(result.version)}`,
      impact: `本次请求已发布「${result.nodeKey}」的代码；结果使用请求回执中的原版本与 hash，不根据当前其他版本推断。`,
      changes: [],
      context: [
        `已发布版本：${versionLabel(result.version)}`,
        `生效代码 SHA-256：${result.hash}`,
        '当前读取不保留本次发布前代码，因此不伪造历史差异。',
      ],
      emptyMessage: '历史发布前代码不可重建；这里只展示本次请求的原发布结果。',
    }
  }

  const node = activeNode(snapshot, action.node_key)
  const nodeMatches =
    node?.node_type === 'code' && node.capability === action.expected_capability
  const draftMatches =
    snapshot.code.has_draft &&
    snapshot.code.draft_code_hash === action.expected_draft_hash &&
    typeof snapshot.code.draft_code === 'string'
  const current = nodeMatches && draftMatches
  const before = snapshot.code.code
  const after = draftMatches ? snapshot.code.draft_code! : ''
  const issues: string[] = []
  if (!node) issues.push('active Workflow 中不存在这个节点，或节点已被删除')
  else if (node.node_type !== 'code')
    issues.push(`节点类型已变为 ${node.node_type ?? '未知'}，不再是 code`)
  if (node && node.capability !== action.expected_capability) {
    issues.push(
      `capability 已变化：原请求为 ${JSON.stringify(action.expected_capability)}，当前为 ${JSON.stringify(node.capability)}`
    )
  }
  if (!draftMatches)
    issues.push('expected hash 对应的原草稿已不存在或已被另一份草稿替换')

  return {
    current,
    currentLabel: current
      ? `当前生效 ${versionLabel(snapshot.code.version)} → 待发布草稿 ${versionLabel(snapshot.code.draft_version)}`
      : '原发布建议已失效，不能直接确认',
    impact: current
      ? `只发布「${action.node_key}」；之后的新执行使用这份代码。不会发布 Workflow 或其他节点，草稿在发布前仍可编辑。`
      : '这份建议绑定的节点或草稿已变化。下面不使用另一份当前草稿冒充原建议，也不能直接确认发布。',
    changes: draftMatches
      ? [
          {
            path: `节点「${action.node_key}」的代码`,
            before,
            after,
            beforeExists: snapshot.code.origin !== 'none',
            afterExists: true,
            status: before === after ? 'unchanged' : 'modified',
          },
        ]
      : [],
    context: [
      `节点：${action.node_key}`,
      `请求 capability：${JSON.stringify(action.expected_capability)}`,
      ...(node
        ? [
            `当前节点类型：${node.node_type ?? '未知'}`,
            `当前 capability：${JSON.stringify(node.capability)}`,
          ]
        : []),
      `当前生效：${versionLabel(snapshot.code.version)} · SHA-256 ${snapshot.code.code_hash ?? '无'}`,
      ...(draftMatches
        ? [
            `待发布草稿：${versionLabel(snapshot.code.draft_version)} · SHA-256 ${action.expected_draft_hash}`,
          ]
        : []),
      ...issues,
    ],
    emptyMessage: draftMatches
      ? undefined
      : '原 expected hash 对应草稿不可读取，因此不展示代码差异。请让 Agent 根据最新节点与草稿重新提出发布建议。',
  }
}

export const nodeCodePublishStatusLabel = (
  request: StudioNodeCodePublishRequest
): string => (studioNodeCodePublishResult(request) ? '已发布' : '结果待核对')

export function nodeCodePublishStatusSubtitle(
  request: StudioNodeCodePublishRequest
): string {
  const nodeKey = request.action.node_key
  if (request.status === 'pending')
    return `请核对「${nodeKey}」的代码差异后确认发布；确认前当前生效代码不变，草稿仍可编辑。`
  if (request.status === 'confirming')
    return `正在发布「${nodeKey}」；结果会继续在这里更新，重复打开不会新增发布效果。`
  if (request.status === 'confirmed') {
    const result = studioNodeCodePublishResult(request)
    return result
      ? `「${result.nodeKey}」已发布为 v${result.version}；之后的新执行使用本次发布版本。`
      : '请求已确认，但发布结果不完整；请重新读取，不会根据其他版本推断本次结果。'
  }
  if (request.status === 'cancelled')
    return '发布操作已取消，没有发布代码；草稿仍保留并可继续编辑。'
  return '这条发布建议已过期，没有发布代码；请让 Agent 根据最新草稿重新提出。'
}

export function nodeCodePublishActionDetails(
  request: StudioNodeCodePublishRequest,
  completionVisible: boolean
): StudioActionDetail[] {
  const action = request.action
  const result = studioNodeCodePublishResult(request)
  const details: StudioActionDetail[] = [
    { label: '节点', value: result?.nodeKey ?? action.node_key },
    {
      label: 'capability',
      value:
        action.expected_capability === ''
          ? "''（空 capability）"
          : action.expected_capability,
    },
    {
      label: '发布边界',
      value: '只发布此节点代码，不发布 Workflow 或其他节点',
      full: true,
    },
  ]
  if (completionVisible && request.status === 'confirmed') {
    if (result) {
      details.push(
        { label: '本次发布版本', value: `v${result.version}` },
        { label: '本次生效代码 SHA-256', value: result.hash, full: true }
      )
    } else {
      details.push({
        label: '发布结果',
        value: '结果不完整，请重新读取；不从当前其他版本推断',
        full: true,
      })
    }
  }
  return details
}

export function buildStudioReviewChangeModel(
  request: StudioReviewRequest,
  snapshot: StudioTargetAuthoringSnapshot
): StudioReviewChangeModel {
  if (isStudioNodeCodePublishRequest(request)) {
    if (snapshot.kind !== 'node_code_publish')
      throw new Error('Invalid node code publish preview')
    return buildNodeCodePublishChangeModel(request, snapshot)
  }
  return buildAuthoringChangeModel(request, snapshot)
}
