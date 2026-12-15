import { afterEach, expect, it, vi } from 'vitest'
import { makeStudioChatSession } from '../../../testing/studioChatSessionFixtures'
import { switchStudioChatHome } from '../../../api/studioAgentHomeSwitch'

const originalFetch = global.fetch
afterEach(() => {
  global.fetch = originalFetch
})

it('posts the explicit target, generation and stable intent through the session route', async () => {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: true,
    status: 200,
    json: () => Promise.resolve({ session: makeStudioChatSession() }),
    text: () => Promise.resolve(''),
  })
  global.fetch = fetchMock
  const request = {
    target_workspace_id: 'target/2',
    expected_generation: 3,
    intent_id: 'intent-1',
  }
  await switchStudioChatHome('home 1', 'session/1', request)
  expect(fetchMock).toHaveBeenCalledWith(
    '/api/workspaces/home%201/studio-chat/sessions/session%2F1/home',
    expect.objectContaining({
      method: 'POST',
      body: JSON.stringify(request),
    })
  )
})
