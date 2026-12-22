import type { QueryClient } from '@tanstack/react-query'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { extraQueryKeys } from '../../../lib/queryKeysExtra'
import { invalidateStudioWorkflowQueries } from './studioChatInvalidation'
import { notifyStudioNodeCodeDraftSaved } from './studioNodeCodeEvents'

export function invalidateStudioAuthoringActionQueries(
  queryClient: QueryClient,
  request: StudioActionRequest
) {
  const action = request.action
  const target = request.target_workspace_id
  if (
    action.kind === 'workflow_draft_save' ||
    action.kind === 'node_prompt_save'
  ) {
    invalidateStudioWorkflowQueries(queryClient, target)
    return
  }
  if (action.kind === 'skill_version_save') {
    const latest = extraQueryKeys.studioSkillDetail(
      action.skill_key,
      target,
      null
    )
    void queryClient.invalidateQueries({ queryKey: latest.slice(0, -1) })
    return
  }
  if (action.kind === 'node_code_publish') {
    if (request.status === 'confirmed')
      notifyStudioNodeCodeDraftSaved(target, action.node_key)
    return
  }
  if (action.kind === 'node_code_draft_save') {
    notifyStudioNodeCodeDraftSaved(target, action.node_key)
    return
  }
  if (action.kind === 'shared_materials_save') {
    void queryClient.invalidateQueries({
      queryKey: extraQueryKeys.workspaceSharedMaterials(target),
    })
    void queryClient.invalidateQueries({
      queryKey: ['workspaceSharedMaterialFile', target],
    })
  }
}
