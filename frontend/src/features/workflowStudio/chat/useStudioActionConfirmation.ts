import { useRef, useState } from 'react'
import {
  useQueryClient,
  type QueryKey,
  type UseQueryResult,
} from '@tanstack/react-query'
import {
  confirmStudioActionRequest,
  type StudioActionRequest,
  type StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'
import {
  ConfirmationIdentity,
  ConfirmationIdentityUnavailableError,
} from './studioAgentConfirmationIdentity'
import { useStudioConfirmationOwner } from './useStudioConfirmationOwner'
import { failureMessage } from './studioActionConfirmationErrors'

export function useStudioActionConfirmation({
  request,
  query,
  queryKey,
  access,
  canConfirm,
  canRequest,
  previewValid,
  hasAuthoritativeSnapshot,
}: {
  request: StudioActionRequest
  query: UseQueryResult<StudioActionRequestResponse, Error>
  queryKey: QueryKey
  access: StudioWorkspaceAccess
  canConfirm: boolean
  canRequest: boolean
  previewValid: boolean
  hasAuthoritativeSnapshot: boolean
}) {
  const queryClient = useQueryClient()
  const [dialogOpen, setDialogOpen] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [preparing, setPreparing] = useState(false)
  const [confirmationKey, setConfirmationKey] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const inFlight = useRef(false)
  const confirmationIdentity = useRef(new ConfirmationIdentity())
  const confirmTriggerRef = useRef<HTMLButtonElement>(null)
  const { isCurrent, releaseActiveConfirmation } = useStudioConfirmationOwner({
    requestId: request.id,
    access,
    confirmTriggerRef,
    inFlight,
  })
  const busy = confirming || preparing

  function restoreTriggerFocus() {
    confirmTriggerRef.current?.focus()
  }

  function closeDialog() {
    if (inFlight.current) return
    setDialogOpen(false)
    releaseActiveConfirmation()
  }

  async function openDialog() {
    if (!isCurrent()) return
    if (
      !canConfirm ||
      !canRequest ||
      busy ||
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
      setConfirmationKey(key)
      access.setActiveConfirmationId(requestId)
      setDialogOpen(true)
    } catch (cause) {
      setError(failureMessage(cause))
    } finally {
      setPreparing(false)
    }
  }

  async function confirm() {
    if (
      inFlight.current ||
      !dialogOpen ||
      !hasAuthoritativeSnapshot ||
      !canConfirm ||
      !canRequest ||
      !isCurrent() ||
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
      const response = await confirmStudioActionRequest(
        request,
        confirmationKey
      )
      queryClient.setQueryData(queryKey, response)
      setDialogOpen(false)
      releaseActiveConfirmation()
    } catch (cause) {
      setError(failureMessage(cause))
      setDialogOpen(false)
      releaseActiveConfirmation()
      await query.refetch()
    } finally {
      inFlight.current = false
      setConfirming(false)
    }
  }

  return {
    busy,
    closeDialog,
    confirm,
    confirmationKey,
    confirmTriggerRef,
    dialogOpen,
    error,
    openDialog,
    restoreTriggerFocus,
    setError,
  }
}
