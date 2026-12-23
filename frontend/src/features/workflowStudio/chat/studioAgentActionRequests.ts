import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import {
  asRecord,
  asText,
  parseFirstJson,
  type ToolCallView,
} from './studioChatMessages'
import { STUDIO_AUTHORING_KINDS } from './studioAgentAuthoringChanges'
import { validActionReceipt } from './studioAgentActionReceipt'

export {
  actionConfirmationLabel,
  actionKindLabel,
  actionStatusLabel,
  actionStatusPresentation,
  actionStatusSubtitle,
} from './studioAgentActionPresentation'

const ACTION_KINDS = new Set([
  'release_manifest_update',
  'release_package_create',
  'package_share_create',
  'run_create',
  'run_expansion_resume',
  'node_code_publish',
  ...STUDIO_AUTHORING_KINDS,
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
  const kind = asText(action?.kind)
  if (
    !action ||
    !ACTION_KINDS.has(kind) ||
    !STATUSES.has(asText(parsed.status)) ||
    !asText(parsed.id) ||
    !asText(parsed.target_workspace_id) ||
    !/^[0-9a-f]{64}$/.test(asText(parsed.payload_hash)) ||
    typeof parsed.version !== 'number'
  ) {
    return null
  }
  if (!validActionReceipt(call, parsed, action)) return null
  return parsed as unknown as StudioActionRequest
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
