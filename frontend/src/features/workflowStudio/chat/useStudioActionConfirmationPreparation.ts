import { useRef, useState } from 'react'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { ConfirmationIdentity } from './studioAgentConfirmationIdentity'
import { failureMessage } from './studioActionConfirmationErrors'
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
  conflictIdentity,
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
  conflictIdentity: string | null
  isCurrent: () => boolean
  setReviewedIdentity: (identity: string | null) => void
  setError: (error: string | null) => void
  setDialogOpen: (open: boolean) => void
}) {
  const [preparing, setPreparing] = useState(false)
  const [confirmationKey, setConfirmationKey] = useState<string | null>(null)
  const confirmationIdentity = useRef(new ConfirmationIdentity())

  async function openDialog() {
    if (!isCurrent()) return
    if (
      conflictIdentity === `${sessionId}:${request.id}:${request.payload_hash}`
    )
      return
    if (
      !canConfirm ||
      !canRequest ||
      confirming ||
      preparing ||
      access.activeConfirmationId !== null ||
      (request.action.kind === 'run_expansion_resume' && !previewValid)
    ) {
      return
    }
    setPreparing(true)
    setError(null)
    const requestId = request.id
    try {
      const key = await confirmationIdentity.current.forRequest(
        requestId,
        request.confirmation_key,
        request.status
      )
      if (!isCurrent()) return
      setReviewedIdentity(currentnessKey)
      setConfirmationKey(key)
      access.setActiveConfirmationId(requestId)
      setDialogOpen(true)
    } catch (cause) {
      if (isCurrent()) setError(failureMessage(cause))
    } finally {
      setPreparing(false)
    }
  }

  return { confirmationKey, openDialog, preparing }
}
