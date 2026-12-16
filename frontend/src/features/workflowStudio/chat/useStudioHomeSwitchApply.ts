import { useCallback, type MutableRefObject } from 'react'
import type { StudioChatSessionRecord } from './studioChatApi'

export function useStudioHomeSwitchApply(
  activeSessionIdRef: MutableRefObject<string | null>,
  sessionRef: MutableRefObject<StudioChatSessionRecord | null>,
  setSession: (session: StudioChatSessionRecord) => void
) {
  return useCallback(
    (incoming: StudioChatSessionRecord) => {
      const current = sessionRef.current
      if (activeSessionIdRef.current !== incoming.id) return false
      if (
        current?.id === incoming.id &&
        current.home_generation > incoming.home_generation
      )
        return false
      setSession(incoming)
      return true
    },
    [activeSessionIdRef, sessionRef, setSession]
  )
}
