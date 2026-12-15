import type { QueryClient, UseQueryResult } from '@tanstack/react-query'
import type {
  StudioActionRequest,
  StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import { studioAuthoringChangesQueryKey } from './studioAgentAuthoringChanges'
import {
  assessStudioActionLeaseRecovery,
  type LeaseRecoveryAssessment,
} from './studioActionLeaseRecovery'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'

type RefreshedAccess = Awaited<ReturnType<StudioWorkspaceAccess['refresh']>>

export function canRequestWithFreshAccess(
  refreshed: RefreshedAccess | null,
  homeWorkspaceId: string,
  targetWorkspaceId: string
) {
  const workspaces = refreshed?.data?.workspaces
  if (
    !refreshed ||
    refreshed.isError ||
    !workspaces?.some((workspace) => workspace.id === homeWorkspaceId)
  ) {
    return false
  }
  const role = workspaces.find(
    (workspace) => workspace.id === targetWorkspaceId
  )?.effective_role
  return role === 'editor' || role === 'admin'
}

export async function revalidateStudioActionLease({
  request,
  confirmationKey,
  sessionId,
  queryClient,
  query,
  access,
  homeWorkspaceId,
}: {
  request: StudioActionRequest
  confirmationKey: string
  sessionId: string
  queryClient: QueryClient
  query: UseQueryResult<StudioActionRequestResponse, Error>
  access: StudioWorkspaceAccess
  homeWorkspaceId: string
}): Promise<{
  access: RefreshedAccess | null
  assessment: LeaseRecoveryAssessment
}> {
  try {
    await queryClient.invalidateQueries({
      queryKey: studioAuthoringChangesQueryKey(sessionId, request),
    })
    const refreshedAccess = await access.refresh()
    const refreshed = await query.refetch()
    const assessment = await assessStudioActionLeaseRecovery({
      request,
      confirmationKey,
      refreshed,
      queryClient,
      homeWorkspaceId,
      sessionId,
    })
    return { access: refreshedAccess, assessment }
  } catch (cause) {
    return { access: null, assessment: { outcome: 'unknown', cause } }
  }
}
