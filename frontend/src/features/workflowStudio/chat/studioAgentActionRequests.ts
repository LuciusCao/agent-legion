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
      return '跨 Workspace 分享请求'
    case 'run_create':
      return '第 1 次确认 · 创建运行计划'
    case 'run_expansion_resume':
      return '第 2 次确认 · 按预览继续运行'
    case 'release_manifest_update':
      return '发布清单更新请求'
    case 'release_package_create':
      return '不可变发布包创建请求'
  }
}

export function actionStatusLabel(request: StudioActionRequest): string {
  if (request.status === 'pending') return 'awaiting_confirmation'
  if (request.status === 'confirming') return 'confirming'
  if (request.status === 'confirmed') {
    return (
      request.result?.batch_status ??
      request.result?.share_status ??
      'completed'
    )
  }
  return request.status
}

function confirmationStorage(): Storage {
  try {
    return window.localStorage ?? window.sessionStorage
  } catch {
    return window.sessionStorage
  }
}

export function confirmationKeyFor(requestId: string): string {
  const key = `studio-agent-confirmation:${requestId}`
  const storage = confirmationStorage()
  const existing = storage.getItem(key) ?? window.sessionStorage.getItem(key)
  if (existing) {
    storage.setItem(key, existing)
    return existing
  }
  const value = window.crypto.randomUUID()
  storage.setItem(key, value)
  return value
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
