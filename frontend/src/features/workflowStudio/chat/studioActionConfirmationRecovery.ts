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
import { invalidateStudioAuthoringActionQueries } from './studioActionInvalidation'
import { canRetryStudioActionLease } from './studioActionLeaseRecovery'

export function studioActionConflictIdentity(
  cause: unknown,
  sessionId: string,
  request: StudioActionRequest
): string | null {
  const status = (cause as { status?: unknown })?.status
  if (status !== 409 || !isStudioAuthoringRequest(request)) return null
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
}) {
  const status = (cause as { status?: unknown })?.status
  if (status === 409) {
    await queryClient.invalidateQueries({
      queryKey: studioAuthoringChangesQueryKey(sessionId, request),
    })
  }
  if (status === 403 || status === 404 || status === 409) {
    await access.refresh()
  }
  const refreshed = await query.refetch()
  if (status !== 409) return false
  return canRetryStudioActionLease({
    request,
    confirmationKey,
    refreshed,
    queryClient,
    homeWorkspaceId,
    sessionId,
  })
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
