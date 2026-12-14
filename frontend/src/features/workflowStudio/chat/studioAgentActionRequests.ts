import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import {
  asRecord,
  asText,
  parseFirstJson,
  type ToolCallView,
} from './studioChatMessages'

const ACTION_KINDS = new Set([
  'release_manifest_update',
  'release_package_create',
  'package_share_create',
  'run_create',
  'run_expansion_resume',
])
const STATUSES = new Set([
  'pending',
  'confirming',
  'confirmed',
  'cancelled',
  'expired',
])

export function actionRequestFromToolCall(
  call: ToolCallView
): StudioActionRequest | null {
  const parsed = asRecord(parseFirstJson(call.outputText)?.request)
  if (!parsed) return null
  const action = asRecord(parsed.action)
  if (
    !action ||
    !ACTION_KINDS.has(asText(action.kind)) ||
    !STATUSES.has(asText(parsed.status)) ||
    !asText(parsed.id) ||
    !asText(parsed.target_workspace_id) ||
    !/^[0-9a-f]{64}$/.test(asText(parsed.payload_hash)) ||
    typeof parsed.version !== 'number'
  ) {
    return null
  }
  return parsed as unknown as StudioActionRequest
}

export function actionKindLabel(request: StudioActionRequest): string {
  switch (request.action.kind) {
    case 'package_share_create':
      return '分享发布包'
    case 'run_create':
      return '创建运行计划'
    case 'run_expansion_resume':
      return '按预览继续运行'
    case 'release_manifest_update':
      return '保存发布清单'
    case 'release_package_create':
      return '创建发布包'
    default:
      return '定向创作保存请求'
  }
}

export function actionStatusLabel(request: StudioActionRequest): string {
  if (request.status === 'pending') return '待确认'
  if (request.status === 'confirming') return '正在执行'
  if (request.status === 'confirmed') {
    if (request.result?.batch_status === 'awaiting_confirmation')
      return '待确认下一步'
    if (request.result?.batch_status === 'planning') return '准备中'
    if (request.result?.share_status === 'copying') return '正在接收'
    return '已完成'
  }
  return request.status === 'cancelled' ? '已取消' : '已过期'
}

export function actionConfirmationLabel(request: StudioActionRequest): string {
  if (request.status === 'confirming') return '继续执行'
  const labels: Partial<Record<StudioActionRequest['action']['kind'], string>> =
    {
      package_share_create: '分享发布包',
      run_create: '确认并生成计划',
      run_expansion_resume: '确认并继续运行',
      release_manifest_update: '保存清单',
      release_package_create: '创建发布包',
    }
  return labels[request.action.kind] ?? '确认保存'
}

export function requestPreview(request: StudioActionRequest): {
  runId: string
  itemsTotal: number | null
  planningHash: string | null
  awaitingResume: boolean
} | null {
  if (request.action.kind === 'run_expansion_resume') {
    return {
      runId: request.action.run_id,
      itemsTotal: request.action.items_total,
      planningHash: request.action.planning_content_hash,
      awaitingResume: request.status !== 'confirmed',
    }
  }
  if (request.action.kind === 'run_create' && request.result?.run_id) {
    return {
      runId: request.result.run_id,
      itemsTotal: request.result.items_total ?? null,
      planningHash: null,
      awaitingResume: request.result.batch_status === 'awaiting_confirmation',
    }
  }
  return null
}
