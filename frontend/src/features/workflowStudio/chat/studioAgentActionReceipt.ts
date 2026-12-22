import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import type { ToolCallView } from './studioChatMessages'
import {
  STUDIO_AUTHORING_KINDS,
  validStudioAuthoringAction,
} from './studioAgentAuthoringChanges'
import { validStudioNodeCodePublishReceipt } from './studioAgentNodeCodePublishChanges'

type ReceiptToolKind = StudioActionRequest['action']['kind']

const MCP_QUALIFIED_TOOL_PREFIX = 'mcp__agent-legion-studio__'

const TOOL_BY_KIND: Record<ReceiptToolKind, string> = {
  release_manifest_update: 'request_release_manifest_update',
  release_package_create: 'request_release_package_create',
  package_share_create: 'request_package_share',
  run_create: 'request_run_create',
  run_expansion_resume: 'request_run_expansion_resume',
  workflow_draft_save: 'request_workflow_draft_save',
  node_code_draft_save: 'request_node_code_draft_save',
  node_code_publish: 'request_node_code_publish',
  node_prompt_save: 'request_node_prompt_save',
  skill_version_save: 'request_skill_version_save',
  shared_materials_save: 'request_shared_materials_save',
}

const RECORD_FIELDS = new Set([
  'id',
  'target_workspace_id',
  'action',
  'status',
  'version',
  'requested_by',
  'confirmed_by',
  'payload_hash',
  'result',
  'confirmation_key',
  'created_at',
  'expires_at',
  'resolved_at',
])
const AUTHORING_FIELDS: Record<string, Set<string>> = {
  workflow_draft_save: new Set([
    'kind',
    'definition_yaml',
    'expected_base_generation',
  ]),
  node_code_draft_save: new Set([
    'kind',
    'node_key',
    'code',
    'change_note',
    'expected_draft_hash',
  ]),
  node_prompt_save: new Set([
    'kind',
    'node_key',
    'prompt',
    'prompt_mode',
    'expected_base_generation',
  ]),
  skill_version_save: new Set([
    'kind',
    'skill_key',
    'files',
    'new_tag',
    'message',
    'expected_head',
  ]),
  shared_materials_save: new Set([
    'kind',
    'files',
    'expected_snapshot_hash',
    'expected_snapshot_generation',
  ]),
}
const OPTIONAL_STRING_OR_NULL = [
  'confirmed_by',
  'confirmation_key',
  'created_at',
  'resolved_at',
] as const

function strictFields(
  value: Record<string, unknown>,
  allowed: Set<string>
): boolean {
  return Object.keys(value).every((key) => allowed.has(key))
}

function validOptionalStrings(record: Record<string, unknown>): boolean {
  return OPTIONAL_STRING_OR_NULL.every(
    (key) =>
      record[key] === undefined ||
      record[key] === null ||
      typeof record[key] === 'string'
  )
}

function validRecord(record: Record<string, unknown>): boolean {
  return (
    strictFields(record, RECORD_FIELDS) &&
    typeof record.id === 'string' &&
    record.id.length > 0 &&
    typeof record.target_workspace_id === 'string' &&
    record.target_workspace_id.length > 0 &&
    typeof record.requested_by === 'string' &&
    record.requested_by.length > 0 &&
    typeof record.expires_at === 'string' &&
    record.expires_at.length > 0 &&
    typeof record.version === 'number' &&
    Number.isInteger(record.version) &&
    record.version >= 1 &&
    (record.result === undefined ||
      record.result === null ||
      (typeof record.result === 'object' && !Array.isArray(record.result))) &&
    validOptionalStrings(record)
  )
}

function codePointLength(value: string): number {
  return Array.from(value).length
}

function validFiles(action: Record<string, unknown>): boolean {
  if (!Array.isArray(action.files)) return true
  return action.files.every((file) => {
    if (file === null || typeof file !== 'object' || Array.isArray(file))
      return false
    const item = file as Record<string, unknown>
    return (
      strictFields(item, new Set(['path', 'content'])) &&
      typeof item.path === 'string' &&
      codePointLength(item.path) <= 512 &&
      typeof item.content === 'string' &&
      codePointLength(item.content) <= 128 * 1024
    )
  })
}

function validAuthoringPayload(action: Record<string, unknown>): boolean {
  const kind = typeof action.kind === 'string' ? action.kind : ''
  const allowed = AUTHORING_FIELDS[kind]
  if (!allowed || !validStudioAuthoringAction(action)) return false
  if (!strictFields(action, allowed) || !validFiles(action)) return false
  if (kind === 'skill_version_save') {
    return (
      typeof action.new_tag === 'string' &&
      codePointLength(action.new_tag) <= 128 &&
      typeof action.message === 'string' &&
      codePointLength(action.message) <= 4096
    )
  }
  return true
}

export function actionToolName(kind: string): string | undefined {
  return TOOL_BY_KIND[kind as ReceiptToolKind]
}

export function validActionReceipt(
  call: ToolCallView,
  record: Record<string, unknown>,
  action: Record<string, unknown>
): boolean {
  const kind = typeof action.kind === 'string' ? action.kind : ''
  const toolName = actionToolName(kind)
  const validToolTitle =
    toolName !== undefined &&
    (call.title === toolName ||
      call.title === `${MCP_QUALIFIED_TOOL_PREFIX}${toolName}`)
  if (
    call.status !== 'completed' ||
    !kind ||
    !validToolTitle ||
    !validRecord(record)
  ) {
    return false
  }
  if (kind === 'node_code_publish')
    return validStudioNodeCodePublishReceipt(record, action)
  return !STUDIO_AUTHORING_KINDS.has(kind) || validAuthoringPayload(action)
}
