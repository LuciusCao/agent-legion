import { Navigate, useParams } from 'react-router-dom'
import { useAuthStore } from '../stores/authStore'
import { WorkflowStudioPageHost } from '../features/workflowStudio/shared/WorkflowStudioPageHost'
import { StudioMemberChatPage } from '../features/workflowStudio/chat/StudioMemberChatPage'

export function WorkflowStudioPage() {
  const isAdmin = useAuthStore((s) => s.user?.role === 'admin')
  const { workspaceId } = useParams<{ workspaceId: string }>()
  if (isAdmin) return <WorkflowStudioPageHost workspaceId={workspaceId} />
  if (workspaceId) return <StudioMemberChatPage workspaceId={workspaceId} />
  return <Navigate to="/" replace />
}
