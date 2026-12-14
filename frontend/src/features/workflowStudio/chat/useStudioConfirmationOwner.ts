import { useEffect, useRef, type RefObject } from 'react'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'

export function useStudioConfirmationOwner({
  requestId,
  access,
  confirmTriggerRef,
  inFlight,
}: {
  requestId: string
  access: StudioWorkspaceAccess
  confirmTriggerRef: RefObject<HTMLButtonElement | null>
  inFlight: RefObject<boolean>
}) {
  const latestRequestId = useRef(requestId)
  const accessRef = useRef(access)
  useEffect(() => {
    latestRequestId.current = requestId
    accessRef.current = access
  }, [requestId, access])

  function isCurrent() {
    return (
      latestRequestId.current === requestId &&
      Boolean(confirmTriggerRef.current?.isConnected)
    )
  }

  function releaseActiveConfirmation() {
    const current = accessRef.current
    if (current.activeConfirmationId === requestId)
      current.setActiveConfirmationId(null)
  }

  useEffect(
    () => () => {
      const current = accessRef.current
      if (!inFlight.current && current.activeConfirmationId === requestId)
        current.setActiveConfirmationId(null)
    },
    [requestId, inFlight]
  )

  return { isCurrent, releaseActiveConfirmation }
}
