import { useEffect, useRef, type RefObject } from 'react'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'

export function useStudioConfirmationOwner({
  requestId,
  currentnessKey,
  access,
  confirmTriggerRef,
  inFlight,
}: {
  requestId: string
  currentnessKey: string
  access: StudioWorkspaceAccess
  confirmTriggerRef: RefObject<HTMLButtonElement | null>
  inFlight: RefObject<boolean>
}) {
  const latestCurrentnessKey = useRef(currentnessKey)
  const accessRef = useRef(access)
  useEffect(() => {
    latestCurrentnessKey.current = currentnessKey
    accessRef.current = access
  }, [currentnessKey, access])

  function isCurrent() {
    return (
      latestCurrentnessKey.current === currentnessKey &&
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
