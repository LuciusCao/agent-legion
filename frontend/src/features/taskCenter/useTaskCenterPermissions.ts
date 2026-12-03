import { useUiStore } from '../../stores/uiStore'
import { useWorkspaceAccess } from '../sharedResources/useWorkspaceAccess'

export function useTaskCenterControlsAllowed(workspaceId: string | undefined) {
  const access = useWorkspaceAccess(workspaceId)
  return access.canEdit && !access.isLoading
}

export function notifyTaskArchived(
  showToast: ReturnType<typeof useUiStore.getState>['showToast']
) {
  showToast(
    '已归档。记录移到任务中心右上角「已归档」，随时可以查看。',
    'success'
  )
}
