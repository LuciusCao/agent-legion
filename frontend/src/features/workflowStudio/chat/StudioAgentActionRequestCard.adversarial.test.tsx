import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { StudioAgentActionRequestCard } from './StudioAgentActionRequestCard'
import { StudioWorkspaceAccessProvider } from './studioWorkspaceAccess'
import { TestQueryProvider } from '../../../testing/testQueryClient'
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
  }) => {
    if (props.open) latestConfirm = props.onConfirm
    return props.open ? <div role="dialog" /> : null
  },
}))

function tree(requestId: string) {
  const request = makeStudioActionRequest({ id: requestId })
  return (
    <TestQueryProvider>
      <StudioWorkspaceAccessProvider workspaceId="home">
        <StudioAgentActionRequestCard
          key={request.id}
          initialRequest={request}
          homeWorkspaceId="home"
        />
      </StudioWorkspaceAccessProvider>
    </TestQueryProvider>
  )
}

describe('StudioAgentActionRequestCard adversarial currentness', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    latestConfirm = null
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
