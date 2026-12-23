import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'
import {
  authoringActionDetails,
  isStudioAuthoringRequest,
} from './studioAgentAuthoringChanges'
import {
  isStudioNodeCodePublishRequest,
  nodeCodePublishActionDetails,
} from './studioAgentNodeCodePublishChanges'

export function actionWorkspaceName(
  access: StudioWorkspaceAccess,
  workspaceId: string
): string {
  const name = access.nameFor(workspaceId)
  return name === workspaceId ? '该 Workspace' : name
}

export function actionDetails(
  request: StudioActionRequest,
  completionVisible = request.status === 'confirmed'
) {
  const action = request.action
  if (isStudioAuthoringRequest(request))
    return authoringActionDetails(request.action)
  if (isStudioNodeCodePublishRequest(request))
    return nodeCodePublishActionDetails(request, completionVisible)
  const details: { label: string; value: string; full?: boolean }[] = []
  if (action.kind === 'package_share_create') {
    details.push({ label: '发布包', value: `#${action.source_package_id}` })
  } else if (action.kind === 'run_expansion_resume') {
    details.push({ label: '本次继续', value: `${action.items_total} 个条目` })
  } else if (action.kind === 'run_create') {
    details.push({ label: '输入条目', value: `${action.items.length} 个` })
  } else if (action.kind === 'release_manifest_update') {
    details.push({
      label: `发布输出（${action.artifact_names.length} 个）`,
      value: action.artifact_names.join('、') || '空清单',
      full: true,
    })
  } else if (action.kind === 'release_package_create') {
    details.push(
      {
        label: '任务范围',
        value: action.job_ids?.length
          ? `${action.job_ids.length} 个指定任务`
          : '按当前筛选条件',
      },
      {
        label: '基于发布清单',
        value: `第 ${action.expected_release_manifest_revision} 版`,
      }
    )
  }
  if (
    completionVisible &&
    request.status === 'confirmed' &&
    action.kind === 'run_create' &&
    request.result?.items_total != null
  ) {
    details.push({
      label: '已生成计划',
      value: `${request.result.items_total} 个待确认条目`,
    })
  }
  return details
}
