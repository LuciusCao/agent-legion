import { useRef, useState } from 'react'
import type { QueryClient, UseQueryResult } from '@tanstack/react-query'
import type {
  StudioActionRequest,
  StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import { ConfirmationIdentity } from './studioAgentConfirmationIdentity'
import { failureMessage } from './studioActionConfirmationErrors'
import { useStudioActionConfirmationReadiness } from './useStudioActionConfirmationReadiness'
import { useStudioActionLeaseRecovery } from './useStudioActionLeaseRecovery'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'

export function useStudioActionConfirmationPreparation({
  request,
  sessionId,
  currentnessKey,
  access,
  canConfirm,
  canRequest,
  previewValid,
  confirming,
  queryClient,
  query,
  homeWorkspaceId,
  isCurrent,
  setReviewedIdentity,
  setError,
  setDialogOpen,
}: {
  request: StudioActionRequest
  sessionId: string
  currentnessKey: string
  access: StudioWorkspaceAccess
  canConfirm: boolean
  canRequest: boolean
  previewValid: boolean
  confirming: boolean
  queryClient: QueryClient
  query: UseQueryResult<StudioActionRequestResponse, Error>
  homeWorkspaceId: string
  isCurrent: () => boolean
  setReviewedIdentity: (identity: string | null) => void
  setError: (error: string | null) => void
  setDialogOpen: (open: boolean) => void
}) {
  const [preparing, setPreparing] = useState(false)
  const [confirmationKey, setConfirmationKey] = useState<string | null>(null)
  const confirmationIdentity = useRef(new ConfirmationIdentity())
  const leaseRecovery = useStudioActionLeaseRecovery({
    request,
    sessionId,
    queryClient,
    query,
    access,
    confirmationKey,
    homeWorkspaceId,
    setError,
  })
  const canPrepare = useStudioActionConfirmationReadiness({
    request,
    currentnessKey,
    access,
    canConfirm,
    canRequest,
    previewValid,
    confirming,
    contentConflict: leaseRecovery.contentConflict,
    isCurrent,
  })

  async function openDialog() {
    if (preparing || !canPrepare()) return
    setPreparing(true)
    setError(null)
    try {
      const key = leaseRecovery.recovery
        ? await leaseRecovery.revalidateRecovery()
        : await confirmationIdentity.current.forRequest(
            request.id,
            request.confirmation_key,
            request.status
          )
      if (!key || !canPrepare()) return
      setReviewedIdentity(currentnessKey)
      setConfirmationKey(key)
      access.setActiveConfirmationId(request.id)
      setDialogOpen(true)
    } catch (cause) {
      if (isCurrent()) setError(failureMessage(cause))
    } finally {
      setPreparing(false)
    }
  }

  return {
    confirmationKey,
    openDialog,
    preparing,
    contentConflict: leaseRecovery.contentConflict,
    settleFailure: leaseRecovery.settleFailure,
  }
}
