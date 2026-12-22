import type { QueryClient } from '@tanstack/react-query'
import type {
  StudioActionRequest,
  StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import { fetchStudioTargetAuthoringSnapshot } from '../../../api/studioAgentAuthoring'
import {
  isStudioAuthoringRequest,
  studioAuthoringChangesQueryKey,
} from './studioAgentAuthoringChanges'
import {
  buildStudioReviewChangeModel,
  isStudioNodeCodePublishRequest,
} from './studioAgentNodeCodePublishChanges'

type RefreshedRequest = {
  data?: StudioActionRequestResponse
  error?: unknown
  isError: boolean
}

export type LeaseRecoveryAssessment =
  | { outcome: 'recoverable' }
  | { outcome: 'rejected' }
  | { outcome: 'unknown'; cause: unknown }

export type StudioActionLeaseRecoveryAttempt = {
  sessionId: string
  requestId: string
  request: StudioActionRequest
  confirmationKey: string
}

export async function assessStudioActionLeaseRecovery({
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
}): Promise<LeaseRecoveryAssessment> {
  const current = refreshed.data?.request
  if (refreshed.isError || !current) {
    return {
      outcome: 'unknown',
      cause:
        refreshed.error ?? new Error('action request state is unavailable'),
    }
  }
  if (
    current.status !== 'confirming' ||
    (!isStudioAuthoringRequest(request) &&
      !isStudioNodeCodePublishRequest(request)) ||
    (!isStudioAuthoringRequest(current) &&
      !isStudioNodeCodePublishRequest(current)) ||
    (request.status !== 'pending' && request.status !== 'confirming') ||
    current.id !== request.id ||
    current.target_workspace_id !== request.target_workspace_id ||
    current.requested_by !== request.requested_by ||
    current.payload_hash !== request.payload_hash ||
    current.confirmation_key !== confirmationKey ||
    current.version !==
      (request.status === 'pending' ? request.version + 1 : request.version)
  ) {
    return { outcome: 'rejected' }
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
    return buildStudioReviewChangeModel(current, snapshot).current
      ? { outcome: 'recoverable' }
      : { outcome: 'rejected' }
  } catch (cause) {
    return { outcome: 'unknown', cause }
  }
}
