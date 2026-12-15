import { useCallback, useRef, useState } from 'react'
import { switchStudioChatHome } from '../../../api/studioAgentHomeSwitch'
import type { StudioChatSessionRecord } from './studioChatApi'

type Intent = { id: string; generation: number }

export function useStudioHomeSwitch({
  workspaceId,
  session,
  onApplied,
  refresh,
}: {
  workspaceId: string
  session: StudioChatSessionRecord | null
  onApplied: (session: StudioChatSessionRecord) => boolean
  refresh: () => void
}) {
  const [switchingWorkspaceId, setSwitchingWorkspaceId] = useState<
    string | null
  >(null)
  const [switchError, setSwitchError] = useState<Error | null>(null)
  const switchingRef = useRef(false)
  const intents = useRef(new Map<string, Intent>())

  const switchHome = useCallback(
    async (targetWorkspaceId: string) => {
      if (!session || session.status !== 'idle' || switchingRef.current) return
      switchingRef.current = true
      setSwitchingWorkspaceId(targetWorkspaceId)
      setSwitchError(null)
      const key = `${session.id}:${targetWorkspaceId}`
      try {
        let intent = intents.current.get(key)
        if (!intent || intent.generation !== session.home_generation) {
          intent = {
            id: window.crypto.randomUUID(),
            generation: session.home_generation,
          }
          intents.current.set(key, intent)
        }
        const response = await switchStudioChatHome(workspaceId, session.id, {
          target_workspace_id: targetWorkspaceId,
          expected_generation: intent.generation,
          intent_id: intent.id,
        })
        if (onApplied(response.session)) intents.current.delete(key)
      } catch (cause) {
        const error = cause instanceof Error ? cause : new Error('切换失败')
        const status = (error as Error & { status?: unknown }).status
        if (status === 403 || status === 404 || status === 409) {
          intents.current.delete(key)
          refresh()
        }
        setSwitchError(error)
      } finally {
        switchingRef.current = false
        setSwitchingWorkspaceId(null)
      }
    },
    [onApplied, refresh, session, workspaceId]
  )

  return { switchingWorkspaceId, switchError, switchHome }
}
