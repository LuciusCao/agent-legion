import { api } from './core'
import type { components } from '../generated/api'
import {
  fetchStudioTargetWorkflow,
  studioAgentTargetPath,
  type StudioActionRequest,
  type StudioTargetWorkflow,
} from './studioAgentWorkspace'

type S = components['schemas']

export type StudioTargetWorkflowDraft = S['StudioAgentWorkflowDraftResponse']
export type StudioTargetNodeCode = S['StudioAgentTargetNodeCodeResponse']
export type StudioTargetSharedMaterials =
  S['StudioAgentTargetSharedMaterialsResponse']
export type StudioTargetAuthoringSnapshot =
  | {
      kind: 'workflow_draft_save' | 'node_prompt_save'
      draft: StudioTargetWorkflowDraft
      active: StudioTargetWorkflow
    }
  | { kind: 'node_code_draft_save'; code: StudioTargetNodeCode }
  | {
      kind: 'node_code_publish'
      code: StudioTargetNodeCode
      active: StudioTargetWorkflow
    }
  | ({
      kind: 'skill_version_save'
    } & S['StudioAgentSkillVersionPreviewResponse'])
  | { kind: 'shared_materials_save'; shared: StudioTargetSharedMaterials }

export async function fetchStudioTargetAuthoringSnapshot(
  workspaceId: string,
  request: StudioActionRequest,
  signal?: AbortSignal
): Promise<StudioTargetAuthoringSnapshot> {
  const action = request.action
  const target = studioAgentTargetPath(workspaceId, request.target_workspace_id)
  if (
    action.kind === 'workflow_draft_save' ||
    action.kind === 'node_prompt_save'
  ) {
    const [draft, active] = await Promise.all([
      api<StudioTargetWorkflowDraft>(`${target}/workflow/draft`, { signal }),
      fetchStudioTargetWorkflow(
        workspaceId,
        request.target_workspace_id,
        signal
      ),
    ])
    return { kind: action.kind, draft, active }
  }
  if (action.kind === 'node_code_draft_save') {
    const code = await api<StudioTargetNodeCode>(
      `${target}/nodes/${encodeURIComponent(action.node_key)}/code`,
      { signal }
    )
    return { kind: action.kind, code }
  }
  if (action.kind === 'node_code_publish') {
    const [code, active] = await Promise.all([
      api<StudioTargetNodeCode>(
        `${target}/nodes/${encodeURIComponent(action.node_key)}/code`,
        { signal }
      ),
      fetchStudioTargetWorkflow(
        workspaceId,
        request.target_workspace_id,
        signal
      ),
    ])
    return { kind: action.kind, code, active }
  }
  if (action.kind === 'skill_version_save') {
    const preview = await api<S['StudioAgentSkillVersionPreviewResponse']>(
      `${target}/action-requests/${encodeURIComponent(request.id)}/skill-version-preview`,
      { signal }
    )
    return { kind: action.kind, ...preview }
  }
  if (action.kind === 'shared_materials_save') {
    const shared = await api<StudioTargetSharedMaterials>(
      `${target}/skills-shared`,
      { signal }
    )
    return { kind: action.kind, shared }
  }
  throw new Error('This action has no target-authoring preview')
}
