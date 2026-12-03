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
import { toErrorMessage } from '../../../lib/queryError'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'
import {
  ConfirmationIdentity,
  ConfirmationIdentityUnavailableError,
} from './studioAgentConfirmationIdentity'

export function failureMessage(error: unknown): string {
  if (error instanceof ConfirmationIdentityUnavailableError) {
    return '当前浏览器无法安全分配跨标签页确认身份；未执行确认。'
  }
  const status = (error as { status?: unknown })?.status
  if (status === 403)
    return '确认被拒绝：当前 effective_role 不足以执行；未沿用请求时权限。'
  if (status === 404) return '目标已撤权或不存在（404）；未执行任何业务写入。'
  if (status === 409)
    return '请求版本、hash 或业务状态已变化；请重新读取后再确认。'
  return toErrorMessage(error)
}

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
  const [idempotentReplay, setIdempotentReplay] = useState(false)
  const inFlight = useRef(false)
  const confirmationIdentity = useRef(new ConfirmationIdentity())
  const confirmTriggerRef = useRef<HTMLButtonElement>(null)
  const busy = confirming || preparing

  function restoreTriggerFocus() {
    confirmTriggerRef.current?.focus()
  }

  function closeDialog() {
    if (inFlight.current) return
    setDialogOpen(false)
    access.setActiveConfirmationId(null)
  }

  async function openDialog() {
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
    try {
      const key = await confirmationIdentity.current.forRequest(
        request.id,
        request.confirmation_key,
        request.status
      )
      setConfirmationKey(key)
      access.setActiveConfirmationId(request.id)
      setDialogOpen(true)
    } catch (cause) {
      setError(failureMessage(cause))
    } finally {
      setPreparing(false)
    }
  }

  async function confirm() {
    if (inFlight.current || !dialogOpen || !hasAuthoritativeSnapshot) return
    if (!confirmationKey) {
      setError(failureMessage(new ConfirmationIdentityUnavailableError()))
      return
    }
    inFlight.current = true
    setConfirming(true)
    setError(null)
    const replay = request.status === 'confirmed'
    try {
      const response = await confirmStudioActionRequest(
        request,
        confirmationKey
      )
      queryClient.setQueryData(queryKey, response)
      setIdempotentReplay(replay)
      setDialogOpen(false)
      access.setActiveConfirmationId(null)
    } catch (cause) {
      setError(failureMessage(cause))
      setDialogOpen(false)
      access.setActiveConfirmationId(null)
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
    idempotentReplay,
    openDialog,
    restoreTriggerFocus,
    setError,
  }
}
