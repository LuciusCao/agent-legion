import { useRef, useState } from 'react'
import {
  useQueryClient,
  type QueryKey,
  type UseQueryResult,
} from '@tanstack/react-query'
import {
  cancelStudioActionRequest,
  type StudioActionRequest,
  type StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import { failureMessage } from './studioActionConfirmationErrors'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'

export function useStudioActionCancellation({
  request,
  query,
  queryKey,
  access,
  canRequest,
  setError,
}: {
  request: StudioActionRequest
  query: UseQueryResult<StudioActionRequestResponse, Error>
  queryKey: QueryKey
  access: StudioWorkspaceAccess
  canRequest: boolean
  setError: (error: string | null) => void
}) {
  const queryClient = useQueryClient()
  const [cancelling, setCancelling] = useState(false)
  const inFlight = useRef(false)

  async function cancel() {
    if (inFlight.current || request.status !== 'pending' || !canRequest) return
    inFlight.current = true
    setCancelling(true)
    setError(null)
    try {
      const response = await cancelStudioActionRequest(request)
      queryClient.setQueryData(queryKey, response)
    } catch (cause) {
      setError(failureMessage(cause))
      const status = (cause as { status?: unknown })?.status
      if (status === 403 || status === 404 || status === 409) {
        await access.refresh()
      }
      await query.refetch()
    } finally {
      inFlight.current = false
      setCancelling(false)
    }
  }

  return { cancel, cancelling }
}
