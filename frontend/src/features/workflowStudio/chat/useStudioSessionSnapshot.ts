import {
  useCallback,
  useRef,
  useState,
  type MutableRefObject,
  type SetStateAction,
} from 'react'
import type { StudioChatSessionRecord } from './studioChatApi'
import { useStudioHomeSwitchApply } from './useStudioHomeSwitchApply'

export function useStudioSessionSnapshot(
  activeSessionIdRef: MutableRefObject<string | null>
) {
  const [session, setSessionState] = useState<StudioChatSessionRecord | null>(
    null
  )
  const sessionRef = useRef<StudioChatSessionRecord | null>(null)
  const setSession = useCallback(
    (action: SetStateAction<StudioChatSessionRecord | null>) => {
      const current = sessionRef.current
      const next = typeof action === 'function' ? action(current) : action
      if (
        current &&
        next &&
        current.id === next.id &&
        current.home_generation > next.home_generation
      ) {
        return
      }
      sessionRef.current = next
      setSessionState(next)
    },
    []
  )
  const applyHomeSwitch = useStudioHomeSwitchApply(
    activeSessionIdRef,
    sessionRef,
    setSession
  )
  return { session, sessionRef, setSession, applyHomeSwitch }
}
