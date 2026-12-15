import { useState } from 'react'
import type { QueryClient, UseQueryResult } from '@tanstack/react-query'
import type {
  StudioActionRequest,
  StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import { failureMessage } from './studioActionConfirmationErrors'
import { studioActionConflictIdentity } from './studioActionConfirmationRecovery'
import { settleStudioActionConfirmationFailure } from './studioActionFailureRecovery'
import type { StudioActionLeaseRecoveryAttempt } from './studioActionLeaseRecovery'
import {
  canRequestWithFreshAccess,
  revalidateStudioActionLease,
} from './studioActionLeaseRevalidation'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'

export function useStudioActionLeaseRecovery({
  request,
  sessionId,
  queryClient,
  query,
  access,
  confirmationKey,
  homeWorkspaceId,
  setError,
}: {
  request: StudioActionRequest
  sessionId: string
  queryClient: QueryClient
  query: UseQueryResult<StudioActionRequestResponse, Error>
  access: StudioWorkspaceAccess
  confirmationKey: string | null
  homeWorkspaceId: string
  setError: (error: string | null) => void
}) {
  const [conflictIdentity, setConflictIdentity] = useState<string | null>(null)
  const [attempt, setAttempt] =
    useState<StudioActionLeaseRecoveryAttempt | null>(null)
  const recovery =
    attempt?.sessionId === sessionId && attempt.requestId === request.id
      ? attempt
      : null

  async function settleFailure(cause: unknown) {
    if (!confirmationKey) return
    const assessment = await settleStudioActionConfirmationFailure({
      cause,
      request,
      sessionId,
      queryClient,
      query,
      access,
      confirmationKey,
      homeWorkspaceId,
      setConflictIdentity,
    })
    if ((cause as { status?: unknown })?.status === 409) {
      setAttempt(
        assessment.outcome === 'rejected'
          ? null
          : {
              sessionId,
              requestId: request.id,
              request,
              confirmationKey,
            }
      )
    }
    if (assessment.outcome === 'unknown') {
      setError(failureMessage(assessment.cause))
    }
  }

  async function revalidateRecovery() {
    if (!recovery) return null
    const attempted = recovery
    const { assessment, access: refreshedAccess } =
      await revalidateStudioActionLease({
        request: attempted.request,
        sessionId: attempted.sessionId,
        queryClient,
        query,
        access,
        confirmationKey: attempted.confirmationKey,
        homeWorkspaceId,
      })
    if (assessment.outcome === 'rejected') {
      setConflictIdentity(
        studioActionConflictIdentity(
          { status: 409 },
          attempted.sessionId,
          attempted.request
        )
      )
      setAttempt(null)
    } else if (assessment.outcome === 'unknown') {
      setError(failureMessage(assessment.cause))
    }
    if (assessment.outcome !== 'recoverable') return null
    if (
      canRequestWithFreshAccess(
        refreshedAccess,
        homeWorkspaceId,
        attempted.request.target_workspace_id
      )
    ) {
      return attempted.confirmationKey
    }
    const cause =
      refreshedAccess?.error ??
      Object.assign(
        new Error('workspace access is unavailable'),
        refreshedAccess?.data ? { status: 403 } : {}
      )
    setError(failureMessage(cause))
    return null
  }

  return {
    recovery,
    revalidateRecovery,
    settleFailure,
    contentConflict:
      conflictIdentity?.startsWith(`${sessionId}:${request.id}:`) ?? false,
  }
}
