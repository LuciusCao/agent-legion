import { useRef, useState } from 'react'
import {
  useQueryClient,
  type QueryKey,
  type UseQueryResult,
} from '@tanstack/react-query'
import {
  type StudioActionRequest,
  type StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'
import { ConfirmationIdentityUnavailableError } from './studioAgentConfirmationIdentity'
import { useStudioActionConfirmationPreparation } from './useStudioActionConfirmationPreparation'
import { useStudioConfirmationOwner } from './useStudioConfirmationOwner'
import { failureMessage } from './studioActionConfirmationErrors'
import { completeStudioActionConfirmation } from './studioActionConfirmationRecovery'
import { settleStudioActionConfirmationFailure } from './studioActionFailureRecovery'

export function useStudioActionConfirmation({
  request,
  query,
  queryKey,
  access,
  canConfirm,
  canRequest,
  previewValid,
  hasAuthoritativeSnapshot,
  sessionId,
  currentnessKey,
  homeWorkspaceId,
}: {
  request: StudioActionRequest
  query: UseQueryResult<StudioActionRequestResponse, Error>
  queryKey: QueryKey
  access: StudioWorkspaceAccess
  canConfirm: boolean
  canRequest: boolean
  previewValid: boolean
  hasAuthoritativeSnapshot: boolean
  sessionId: string
  currentnessKey: string
  homeWorkspaceId: string
}) {
  const queryClient = useQueryClient()
  const [dialogOpen, setDialogOpen] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [conflictIdentity, setConflictIdentity] = useState<string | null>(null)
  const inFlight = useRef(false)
  const [reviewedIdentity, setReviewedIdentity] = useState<string | null>(null)
  const confirmTriggerRef = useRef<HTMLButtonElement>(null)
  const { isCurrent, releaseActiveConfirmation } = useStudioConfirmationOwner({
    requestId: request.id,
    currentnessKey,
    access,
    confirmTriggerRef,
    inFlight,
  })
  const { confirmationKey, openDialog, preparing } =
    useStudioActionConfirmationPreparation({
      request,
      sessionId,
      currentnessKey,
      access,
      canConfirm,
      canRequest,
      previewValid,
      confirming,
      conflictIdentity,
      isCurrent,
      setReviewedIdentity,
      setError,
      setDialogOpen,
    })
  const busy = confirming || preparing
  const stale =
    dialogOpen &&
    reviewedIdentity !== null &&
    reviewedIdentity !== currentnessKey

  function closeDialog() {
    if (inFlight.current) return
    setReviewedIdentity(null)
    setDialogOpen(false)
    releaseActiveConfirmation()
  }

  async function confirm() {
    if (
      inFlight.current ||
      !dialogOpen ||
      !hasAuthoritativeSnapshot ||
      !canConfirm ||
      !canRequest ||
      !isCurrent() ||
      reviewedIdentity !== currentnessKey ||
      (request.action.kind === 'run_expansion_resume' && !previewValid)
    )
      return
    if (!confirmationKey) {
      setError(failureMessage(new ConfirmationIdentityUnavailableError()))
      return
    }
    inFlight.current = true
    setConfirming(true)
    setError(null)
    try {
      await completeStudioActionConfirmation(
        request,
        confirmationKey,
        queryClient,
        queryKey,
        sessionId
      )
      setReviewedIdentity(null)
      setDialogOpen(false)
      releaseActiveConfirmation()
    } catch (cause) {
      setError(failureMessage(cause))
      setReviewedIdentity(null)
      setDialogOpen(false)
      releaseActiveConfirmation()
      await settleStudioActionConfirmationFailure({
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
    } finally {
      inFlight.current = false
      setConfirming(false)
    }
  }

  return {
    busy,
    closeDialog,
    confirm,
    confirmTriggerRef,
    dialogOpen,
    error,
    openDialog,
    restoreTriggerFocus: () => confirmTriggerRef.current?.focus(),
    setError,
    stale,
    contentConflict:
      conflictIdentity?.startsWith(`${sessionId}:${request.id}:`) ?? false,
  }
}
