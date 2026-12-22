import type {
  QueryClient,
  QueryKey,
  UseQueryResult,
} from '@tanstack/react-query'
import {
  confirmStudioActionRequest,
  type StudioActionRequest,
  type StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import {
  isStudioAuthoringRequest,
  studioAuthoringChangesQueryKey,
} from './studioAgentAuthoringChanges'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'
import { isStudioNodeCodePublishRequest } from './studioAgentNodeCodePublishChanges'
import { invalidateStudioAuthoringActionQueries } from './studioActionInvalidation'
import type { LeaseRecoveryAssessment } from './studioActionLeaseRecovery'
import { revalidateStudioActionLease } from './studioActionLeaseRevalidation'

export function studioActionConflictIdentity(
  cause: unknown,
  sessionId: string,
  request: StudioActionRequest
): string | null {
  const status = (cause as { status?: unknown })?.status
  if (
    status !== 409 ||
    (!isStudioAuthoringRequest(request) &&
      !isStudioNodeCodePublishRequest(request))
  )
    return null
  return `${sessionId}:${request.id}:${request.payload_hash}`
}

export async function recoverStudioActionConfirmation({
  cause,
  request,
  sessionId,
  queryClient,
  query,
  access,
  confirmationKey,
  homeWorkspaceId,
}: {
  cause: unknown
  request: StudioActionRequest
  sessionId: string
  queryClient: QueryClient
  query: UseQueryResult<StudioActionRequestResponse, Error>
  access: StudioWorkspaceAccess
  confirmationKey: string
  homeWorkspaceId: string
}): Promise<LeaseRecoveryAssessment> {
  const status = (cause as { status?: unknown })?.status
  if (status === 409) {
    const { assessment } = await revalidateStudioActionLease({
      request,
      confirmationKey,
      sessionId,
      queryClient,
      query,
      access,
      homeWorkspaceId,
    })
    return assessment
  }
  if (status === 403 || status === 404) await access.refresh()
  await query.refetch()
  return { outcome: 'rejected' }
}

export async function completeStudioActionConfirmation(
  request: StudioActionRequest,
  confirmationKey: string,
  queryClient: QueryClient,
  queryKey: QueryKey,
  sessionId: string
) {
  const response = await confirmStudioActionRequest(request, confirmationKey)
  queryClient.setQueryData(queryKey, response)
  if (response.request.status === 'confirmed') {
    invalidateStudioAuthoringActionQueries(queryClient, response.request)
  }
  await queryClient.invalidateQueries({
    queryKey: studioAuthoringChangesQueryKey(sessionId, request),
  })
}
