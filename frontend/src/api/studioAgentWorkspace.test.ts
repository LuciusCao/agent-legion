import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  cancelStudioActionRequest,
  confirmStudioActionRequest,
  fetchStudioAccessibleWorkspaces,
  fetchStudioActionRequest,
  fetchStudioExpansionItems,
} from './studioAgentWorkspace'
import { makeStudioActionRequest } from '../testing/studioAgentWorkspaceFixtures'

const originalFetch = global.fetch

afterEach(() => {
  global.fetch = originalFetch
  vi.useRealTimers()
})

function response(payload: unknown) {
  return {
    ok: true,
    status: 200,
    json: () => Promise.resolve(payload),
    text: () => Promise.resolve(JSON.stringify(payload)),
  } as Response
}

describe('studio agent workspace API', () => {
  it('reads discovery, request and bounded items through full-session routes', async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url.includes('accessible-workspaces')) {
        return Promise.resolve(
          response({ home_workspace_id: 'home', workspaces: [] })
        )
      }
      if (url.includes('/items?')) {
        return Promise.resolve(
          response({ items: [], total: 0, next_cursor: null })
        )
      }
      return Promise.resolve(response({ request: makeStudioActionRequest() }))
    })
    global.fetch = fetchMock

    await fetchStudioAccessibleWorkspaces('home 1')
    await fetchStudioActionRequest('home 1', 'request/1')
    await fetchStudioExpansionItems('home 1', 'target/2', 'run/3', {
      cursor: 3,
      limit: 3,
    })

    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/workspaces/home%201/studio-chat/accessible-workspaces',
      '/api/workspaces/home%201/studio-chat/action-requests/request%2F1',
      '/api/workspaces/home%201/studio-chat/target-workspaces/target%2F2/runs/run%2F3/items?cursor=3&limit=3',
    ])
  })

  it('binds confirm and cancel to the server hash and version without inventing writes', async () => {
    vi.useFakeTimers()
    const payload = { request: makeStudioActionRequest() }
    const fetchMock = vi.fn().mockResolvedValue(response(payload))
    global.fetch = fetchMock
    const request = makeStudioActionRequest()

    await confirmStudioActionRequest(request, 'confirmation-1')
    await cancelStudioActionRequest(request)

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/api/studio-agent/action-requests/sar-1/confirm',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          expected_payload_hash: request.payload_hash,
          expected_version: 1,
          confirmation_key: 'confirmation-1',
        }),
      })
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/api/studio-agent/action-requests/sar-1/cancel',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          expected_payload_hash: request.payload_hash,
          expected_version: 1,
        }),
      })
    )
    expect(vi.getTimerCount()).toBe(0)
  })
})
