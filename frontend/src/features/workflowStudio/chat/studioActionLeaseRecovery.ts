import type { QueryClient } from '@tanstack/react-query'
import type {
  StudioActionRequest,
  StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import { fetchStudioTargetAuthoringSnapshot } from '../../../api/studioAgentAuthoring'
import {
  buildAuthoringChangeModel,
  isStudioAuthoringRequest,
  studioAuthoringChangesQueryKey,
} from './studioAgentAuthoringChanges'

type RefreshedRequest = {
  data?: StudioActionRequestResponse
  isError: boolean
}

export async function canRetryStudioActionLease({
  request,
  confirmationKey,
  refreshed,
  queryClient,
  homeWorkspaceId,
  sessionId,
}: {
  request: StudioActionRequest
  confirmationKey: string
  refreshed: RefreshedRequest
  queryClient: QueryClient
  homeWorkspaceId: string
  sessionId: string
}): Promise<boolean> {
  const current = refreshed.data?.request
  if (
    refreshed.isError ||
    !current ||
    current.status !== 'confirming' ||
    !isStudioAuthoringRequest(request) ||
    !isStudioAuthoringRequest(current) ||
    (request.status !== 'pending' && request.status !== 'confirming') ||
    current.id !== request.id ||
    current.target_workspace_id !== request.target_workspace_id ||
    current.requested_by !== request.requested_by ||
    current.payload_hash !== request.payload_hash ||
    current.confirmation_key !== confirmationKey ||
    current.version !==
      (request.status === 'pending' ? request.version + 1 : request.version)
  ) {
    return false
  }
  try {
    const snapshot = await queryClient.fetchQuery({
      queryKey: [
        ...studioAuthoringChangesQueryKey(sessionId, current),
        homeWorkspaceId,
      ],
      queryFn: ({ signal }) =>
        fetchStudioTargetAuthoringSnapshot(homeWorkspaceId, current, signal),
      retry: false,
    })
    return buildAuthoringChangeModel(current, snapshot).current
  } catch {
    return false
  }
}
