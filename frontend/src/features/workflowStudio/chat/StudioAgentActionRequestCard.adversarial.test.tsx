import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { StudioAgentActionRequestCard } from './StudioAgentActionRequestCard'
import { StudioWorkspaceAccessProvider } from './studioWorkspaceAccess'
import { QueryClientProvider } from '@tanstack/react-query'
import { createTestQueryClient } from '../../../testing/testQueryClient'
import {
  makeStudioActionRequest,
  STUDIO_WORKSPACES,
} from '../../../testing/studioAgentWorkspaceFixtures'

const api = vi.hoisted(() => ({
  accessible: vi.fn(),
  request: vi.fn(),
  confirm: vi.fn(),
  cancel: vi.fn(),
  items: vi.fn(),
}))
let latestConfirm: (() => void) | null = null
let latestPayloadHash: string | null = null
let queryClient: ReturnType<typeof createTestQueryClient>

vi.mock('../../../api/studioAgentWorkspace', async (importOriginal) => ({
  ...(await importOriginal()),
  fetchStudioAccessibleWorkspaces: api.accessible,
  fetchStudioActionRequest: api.request,
  confirmStudioActionRequest: api.confirm,
  cancelStudioActionRequest: api.cancel,
  fetchStudioExpansionItems: api.items,
}))

vi.mock('./StudioAgentConfirmationDialog', () => ({
  StudioAgentConfirmationDialog: (props: {
    open: boolean
    onConfirm: () => void
    request: { payload_hash: string }
  }) => {
    if (props.open) {
      latestConfirm = props.onConfirm
      latestPayloadHash = props.request.payload_hash
    }
    return props.open ? <div role="dialog" /> : null
  },
}))

function tree(
  requestId: string,
  sessionId = 'session-1',
  payloadHash = 'a'.repeat(64)
) {
  const request = makeStudioActionRequest({
    id: requestId,
    payload_hash: payloadHash,
  })
  return (
    <QueryClientProvider client={queryClient}>
      <StudioWorkspaceAccessProvider workspaceId="home">
        <StudioAgentActionRequestCard
          key={request.id}
          initialRequest={request}
          homeWorkspaceId="home"
          sessionId={sessionId}
        />
      </StudioWorkspaceAccessProvider>
    </QueryClientProvider>
  )
}

describe('StudioAgentActionRequestCard adversarial currentness', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    latestConfirm = null
    latestPayloadHash = null
    queryClient = createTestQueryClient()
    const store = new Map<string, string>()
    const storage: Storage = {
      get length() {
        return store.size
      },
      clear: () => store.clear(),
      getItem: (key) => store.get(key) ?? null,
      key: (index) => [...store.keys()][index] ?? null,
      removeItem: (key) => void store.delete(key),
      setItem: (key, value) => void store.set(key, String(value)),
    }
    Object.defineProperty(window, 'localStorage', {
      configurable: true,
      value: storage,
    })
    api.accessible.mockResolvedValue(STUDIO_WORKSPACES)
    api.request.mockImplementation((_home, id) =>
      Promise.resolve({ request: makeStudioActionRequest({ id }) })
    )
    Object.defineProperty(window.navigator, 'locks', {
      configurable: true,
      value: {
        request: (_name: string, callback: () => unknown) =>
          Promise.resolve().then(callback),
      },
    })
  })

  it('rejects a captured callback when the session changes with the same request id', async () => {
    const view = render(tree('shared-request', 'session-a'))
    const trigger = await screen.findByRole('button', { name: '分享发布包' })
    await waitFor(() => expect(trigger).toBeEnabled())
    fireEvent.click(trigger)
    await waitFor(() => expect(latestConfirm).not.toBeNull())
    const staleConfirm = latestConfirm!

    view.rerender(tree('shared-request', 'session-b'))
    await act(async () => staleConfirm())

    expect(api.confirm).not.toHaveBeenCalled()
  })

  it('rejects a captured callback when suggestion content changes in place', async () => {
    render(tree('shared-request', 'session-a'))
    const trigger = await screen.findByRole('button', { name: '分享发布包' })
    await waitFor(() => expect(trigger).toBeEnabled())
    fireEvent.click(trigger)
    await waitFor(() => expect(latestConfirm).not.toBeNull())
    const staleConfirm = latestConfirm!

    act(() => {
      queryClient.setQueryData(
        ['studio-action-request', 'session-a', 'home', 'shared-request'],
        {
          request: makeStudioActionRequest({
            id: 'shared-request',
            payload_hash: 'b'.repeat(64),
          }),
        }
      )
    })
    await waitFor(() => expect(latestPayloadHash).toBe('b'.repeat(64)))
    await act(async () => staleConfirm())

    expect(api.confirm).not.toHaveBeenCalled()
  })

  it('rejects a captured pre-unmount confirm callback', async () => {
    const view = render(tree('session-a-request'))
    const trigger = await screen.findByRole('button', { name: '分享发布包' })
    await waitFor(() => expect(trigger).toBeEnabled())
    fireEvent.click(trigger)
    await waitFor(() => expect(latestConfirm).not.toBeNull())
    const staleConfirm = latestConfirm!

    view.rerender(tree('session-b-request'))
    await act(async () => staleConfirm())

    expect(api.confirm).not.toHaveBeenCalled()
  })
})
