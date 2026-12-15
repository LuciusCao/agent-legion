import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import type { StudioTargetAuthoringSnapshot } from '../../../api/studioAgentAuthoring'
import {
  parseWorkflowNode,
  parseWorkflowYaml,
} from '../shared/workflowStudioYamlDraft.parse'

export function studioAuthoringChangesQueryKey(
  sessionId: string,
  request: StudioActionRequest
) {
  return [
    'studio-target-authoring',
    request.id,
    sessionId,
    request.action.kind,
    request.payload_hash,
  ] as const
}

export const STUDIO_AUTHORING_KINDS = new Set([
  'workflow_draft_save',
  'node_code_draft_save',
  'node_prompt_save',
  'skill_version_save',
  'shared_materials_save',
])

export type StudioAuthoringAction = Extract<
  StudioActionRequest['action'],
  {
    kind:
      | 'workflow_draft_save'
      | 'node_code_draft_save'
      | 'node_prompt_save'
      | 'skill_version_save'
      | 'shared_materials_save'
  }
>
export type StudioAuthoringRequest = StudioActionRequest & {
  action: StudioAuthoringAction
}

export function isStudioAuthoringRequest(
  request: StudioActionRequest
): request is StudioAuthoringRequest {
  return STUDIO_AUTHORING_KINDS.has(request.action.kind)
}

const SHA256 = /^[0-9a-f]{64}$/
const GIT_HEAD = /^[0-9a-f]{40}(?:[0-9a-f]{24})?$/
const generation = (value: unknown) =>
  typeof value === 'number' && Number.isInteger(value) && value >= 0
const filesValid = (value: unknown) =>
  Array.isArray(value) &&
  value.length >= 1 &&
  value.length <= 100 &&
  value.every((file) => {
    if (file === null || typeof file !== 'object' || Array.isArray(file))
      return false
    const item = file as Record<string, unknown>
    return (
      typeof item.path === 'string' &&
      item.path.length > 0 &&
      typeof item.content === 'string'
    )
  })

export function validStudioAuthoringAction(
  action: Record<string, unknown>
): boolean {
  if (action.kind === 'workflow_draft_save') {
    return (
      typeof action.definition_yaml === 'string' &&
      action.definition_yaml.trim().length > 0 &&
      generation(action.expected_base_generation)
    )
  }
  if (action.kind === 'node_code_draft_save') {
    return (
      typeof action.node_key === 'string' &&
      action.node_key.length > 0 &&
      typeof action.code === 'string' &&
      (action.expected_draft_hash === null ||
        (typeof action.expected_draft_hash === 'string' &&
          SHA256.test(action.expected_draft_hash))) &&
      (action.change_note == null || typeof action.change_note === 'string')
    )
  }
  if (action.kind === 'node_prompt_save') {
    return (
      typeof action.node_key === 'string' &&
      action.node_key.length > 0 &&
      typeof action.prompt === 'string' &&
      generation(action.expected_base_generation) &&
      (action.prompt_mode == null ||
        action.prompt_mode === 'append' ||
        action.prompt_mode === 'overwrite')
    )
  }
  if (action.kind === 'skill_version_save') {
    return (
      typeof action.skill_key === 'string' &&
      action.skill_key.length > 0 &&
      filesValid(action.files) &&
      typeof action.new_tag === 'string' &&
      action.new_tag.length > 0 &&
      typeof action.message === 'string' &&
      action.message.length > 0 &&
      typeof action.expected_head === 'string' &&
      GIT_HEAD.test(action.expected_head)
    )
  }
  if (action.kind === 'shared_materials_save') {
    return (
      filesValid(action.files) &&
      typeof action.expected_snapshot_hash === 'string' &&
      SHA256.test(action.expected_snapshot_hash) &&
      generation(action.expected_snapshot_generation)
    )
  }
  return false
}

export function workflowActionSummary(definitionYaml: string): string {
  try {
    const definition = parseWorkflowYaml(definitionYaml)
    const nodes = Object.keys(definition.nodes ?? {}).length
    const edges = definition.edges?.length ?? 0
    return `${nodes} 个节点 · ${edges} 条连接`
  } catch {
    return '完整 Workflow 定义'
  }
}

export function authoringActionDetails(action: StudioAuthoringAction): {
  label: string
  value: string
  full?: boolean
}[] {
  if (action.kind === 'workflow_draft_save') {
    return [
      {
        label: 'Workflow 草稿',
        value: workflowActionSummary(action.definition_yaml),
      },
      { label: '保存边界', value: '只保存草稿，不发布、不运行' },
    ]
  }
  if (action.kind === 'node_code_draft_save') {
    return [
      { label: '节点', value: action.node_key },
      { label: '保存边界', value: '只保存代码草稿，不发布' },
      ...(action.change_note
        ? [{ label: '变更说明', value: action.change_note, full: true }]
        : []),
    ]
  }
  if (action.kind === 'node_prompt_save') {
    return [
      { label: '节点', value: action.node_key },
      {
        label: '自定义 Prompt',
        value: action.prompt.trim()
          ? `${action.prompt.length} 个字符`
          : '清空并恢复默认指令',
      },
      {
        label: '组合方式',
        value:
          action.prompt_mode === 'overwrite'
            ? '仅使用自定义 Prompt'
            : action.prompt_mode === 'append'
              ? '追加到默认指令'
              : '保持当前组合方式',
        full: true,
      },
    ]
  }
  if (action.kind === 'skill_version_save') {
    return [
      {
        label: 'Skill',
        value: action.skill_key.split('/').slice(-1)[0] ?? action.skill_key,
      },
      { label: '本地版本', value: action.new_tag },
      { label: '版本说明', value: action.message, full: true },
      {
        label: 'Agent 显式建议',
        value: `${action.files.length} 个文件`,
      },
    ]
  }
  return [
    { label: '完整快照', value: `${action.files.length} 个文件` },
    { label: '覆盖范围', value: '未包含的现有文件会删除', full: true },
  ]
}

export type AuthoringChangeStatus =
  | 'added'
  | 'modified'
  | 'removed'
  | 'unchanged'
  | 'unknown'

export type AuthoringFileChange = {
  path: string
  before: string
  after: string
  beforeExists: boolean
  afterExists: boolean
  status: AuthoringChangeStatus
}

export type AuthoringChangeModel = {
  current: boolean
  currentLabel: string
  impact: string
  changes: AuthoringFileChange[]
  context: string[]
  confirmationNote?: string
}

function textChange(
  path: string,
  before: string,
  after: string,
  beforeExists = true
): AuthoringFileChange {
  return {
    path,
    before,
    after,
    beforeExists,
    afterExists: true,
    status:
      before === after ? 'unchanged' : beforeExists ? 'modified' : 'added',
  }
}

function fileChanges(
  current: { path: string; content: string; truncated?: boolean }[],
  proposed: { path: string; content: string }[],
  incremental: boolean
): AuthoringFileChange[] {
  const beforeByPath = new Map(current.map((file) => [file.path, file]))
  const afterByPath = new Map(proposed.map((file) => [file.path, file]))
  const paths = new Set([...beforeByPath.keys(), ...afterByPath.keys()])
  return [...paths]
    .sort()
    .filter(
      (path) => incremental || afterByPath.has(path) || beforeByPath.has(path)
    )
    .filter((path) => !incremental || afterByPath.has(path))
    .map((path) => {
      const before = beforeByPath.get(path)
      const after = afterByPath.get(path)
      if (before?.truncated) {
        return {
          path,
          before: before.content,
          after: after?.content ?? '',
          beforeExists: true,
          afterExists: after !== undefined,
          status: 'unknown',
        }
      }
      if (!before) {
        return {
          path,
          before: '',
          after: after?.content ?? '',
          beforeExists: false,
          afterExists: true,
          status: 'added',
        }
      }
      if (!after) {
        return {
          path,
          before: before.content,
          after: '',
          beforeExists: true,
          afterExists: false,
          status: 'removed',
        }
      }
      return textChange(path, before.content, after.content)
    })
}

export function buildAuthoringChangeModel(
  request: StudioAuthoringRequest,
  snapshot: StudioTargetAuthoringSnapshot
): AuthoringChangeModel {
  const action = request.action
  if (action.kind !== snapshot.kind) {
    throw new Error('Authoring preview does not belong to this suggestion')
  }
  if (action.kind === 'workflow_draft_save') {
    if (snapshot.kind !== 'workflow_draft_save')
      throw new Error('Invalid Workflow preview')
    const draft = snapshot.draft
    const before =
      draft.definition_yaml ?? snapshot.active.definition_yaml ?? ''
    return {
      current: draft.generation === action.expected_base_generation,
      currentLabel:
        draft.definition_yaml !== null
          ? '当前未发布草稿'
          : snapshot.active.definition_yaml !== null
            ? '当前已发布版本（没有未发布草稿）'
            : '当前为空',
      impact:
        draft.definition_yaml !== null
          ? '会覆盖当前未发布草稿；已发布版本不变，也不会运行。'
          : '会新建未发布草稿；已发布版本不变，也不会运行。',
      changes: [
        textChange(
          'Workflow 定义',
          before,
          action.definition_yaml,
          before.length > 0
        ),
      ],
      context: [workflowActionSummary(action.definition_yaml)],
    }
  }
  if (action.kind === 'node_prompt_save') {
    if (snapshot.kind !== action.kind) throw new Error('Invalid Prompt preview')
    const baseYaml =
      snapshot.draft.definition_yaml ?? snapshot.active.definition_yaml
    const node = baseYaml
      ? parseWorkflowNode(baseYaml, action.node_key)
      : undefined
    const before = node?.execution?.prompt ?? ''
    const beforeMode =
      node?.execution?.prompt_mode === 'overwrite' ? 'overwrite' : 'append'
    const afterMode = action.prompt_mode ?? beforeMode
    const modeText = (mode: string) =>
      mode === 'overwrite' ? '仅使用自定义 Prompt' : '追加到默认指令'
    return {
      current: snapshot.draft.generation === action.expected_base_generation,
      currentLabel:
        snapshot.draft.definition_yaml !== null
          ? '当前未发布草稿'
          : '当前已发布版本',
      impact:
        '只更新该节点在未发布 Workflow 草稿中的 Prompt；已发布版本和运行任务不变。',
      changes: [
        textChange(
          `节点「${node?.label || action.node_key}」的 Prompt`,
          before,
          action.prompt
        ),
      ],
      context: [
        `当前组合：${modeText(beforeMode)}`,
        `建议组合：${modeText(afterMode)}`,
      ],
    }
  }
  if (action.kind === 'node_code_draft_save') {
    if (snapshot.kind !== action.kind) throw new Error('Invalid code preview')
    const current = snapshot.code
    const before = current.has_draft ? (current.draft_code ?? '') : current.code
    return {
      current: (current.draft_code_hash ?? null) === action.expected_draft_hash,
      currentLabel: current.has_draft ? '当前代码草稿' : '当前已发布代码',
      impact: current.has_draft
        ? '会覆盖当前代码草稿；已发布代码和运行任务不变。'
        : '会新建代码草稿；已发布代码和运行任务不变。',
      changes: [
        textChange(`节点「${action.node_key}」的代码`, before, action.code),
      ],
      context: action.change_note ? [action.change_note] : [],
    }
  }
  if (action.kind === 'skill_version_save') {
    if (snapshot.kind !== action.kind) throw new Error('Invalid Skill preview')
    const syncedPaths = snapshot.synced_paths ?? []
    const syncNotice =
      syncedPaths.length > 0
        ? `共享映射自动同步 ${syncedPaths.length} 个路径：${syncedPaths.join('、')}。保存时会重新读取并校验权威共享源。`
        : null
    return {
      current: snapshot.skill.commit === action.expected_head,
      currentLabel: '当前 Skill 内容',
      impact: `只创建本地版本「${action.new_tag}」；固定版本的节点不变，跟随最新版本的节点会在后续执行时使用新版本。不会重新锁定或发布。`,
      changes: fileChanges(
        snapshot.skill.files ?? [],
        snapshot.effective_files,
        true
      ),
      context: [
        action.message,
        syncedPaths.length > 0
          ? '除共享映射同步外，其他未列出的 Skill 文件保持不变。'
          : '本次未列出的 Skill 文件保持不变。',
        ...(syncNotice ? [syncNotice] : []),
      ],
      confirmationNote: syncNotice ?? undefined,
    }
  }
  if (snapshot.kind !== action.kind)
    throw new Error('Invalid shared-file preview')
  return {
    current:
      snapshot.shared.snapshot_generation ===
        action.expected_snapshot_generation &&
      snapshot.shared.snapshot_hash === action.expected_snapshot_hash,
    currentLabel: '当前共享文件（完整快照）',
    impact:
      '会用建议的完整快照替换当前共享文件，未包含的现有文件会删除；不会传播到 Skill、重新锁定或运行。',
    changes: fileChanges(snapshot.shared.files ?? [], action.files, false),
    context: [],
  }
}

export type AuthoringDiffRow = {
  type: 'same' | 'added' | 'removed'
  text: string
}

export function diffAuthoringText(
  before: string,
  after: string
): AuthoringDiffRow[] {
  const oldLines = before.split('\n')
  const newLines = after.split('\n')
  let start = 0
  while (
    start < oldLines.length &&
    start < newLines.length &&
    oldLines[start] === newLines[start]
  ) {
    start += 1
  }
  let end = 0
  while (
    end < oldLines.length - start &&
    end < newLines.length - start &&
    oldLines[oldLines.length - 1 - end] === newLines[newLines.length - 1 - end]
  ) {
    end += 1
  }
  const rows = (lines: string[], type: AuthoringDiffRow['type']) =>
    lines.map((text) => ({ type, text }))
  return [
    ...rows(oldLines.slice(0, start), 'same'),
    ...rows(oldLines.slice(start, oldLines.length - end), 'removed'),
    ...rows(newLines.slice(start, newLines.length - end), 'added'),
    ...rows(end ? oldLines.slice(oldLines.length - end) : [], 'same'),
  ]
}
