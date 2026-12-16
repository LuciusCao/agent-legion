import { api } from './core'
import type { components } from '../generated/api'

type S = components['schemas']
export type StudioHomeSwitchRequest = S['StudioChatHomeSwitchRequest']
type SessionResponse = S['StudioChatSessionResponse']

export function switchStudioChatHome(
  workspaceId: string,
  sessionId: string,
  request: StudioHomeSwitchRequest
): Promise<SessionResponse> {
  const path = `/api/workspaces/${encodeURIComponent(workspaceId)}/studio-chat/sessions/${encodeURIComponent(sessionId)}/home`
  return api<SessionResponse>(path, {
    method: 'POST',
    body: JSON.stringify(request),
  })
}
