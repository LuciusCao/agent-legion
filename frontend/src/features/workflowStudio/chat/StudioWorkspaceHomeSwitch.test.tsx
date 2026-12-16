import { useState } from 'react'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { TestQueryProvider } from '../../../testing/testQueryClient'
import { makeStudioChatSession } from '../../../testing/studioChatSessionFixtures'
import { STUDIO_WORKSPACES } from '../../../testing/studioAgentWorkspaceFixtures'
import { StudioWorkspaceDiscovery } from './StudioWorkspaceDiscovery'
import { StudioWorkspaceAccessProvider } from './studioWorkspaceAccess'

const api = vi.hoisted(() => ({ accessible: vi.fn(), switch: vi.fn() }))
vi.mock('../../../api/studioAgentWorkspace', async (importOriginal) => ({
  ...(await importOriginal()),
  fetchStudioAccessibleWorkspaces: api.accessible,
}))
vi.mock('../../../api/studioAgentHomeSwitch', () => ({
  switchStudioChatHome: api.switch,
}))

function Harness({ busy = false }: { busy?: boolean }) {
  const [session, setSession] = useState(
    makeStudioChatSession({ status: busy ? 'running' : 'idle' })
  )
  return (
    <TestQueryProvider>
      <StudioWorkspaceAccessProvider
        workspaceId="home"
        session={session}
        onHomeSwitched={(next) => {
          setSession(next)
          return true
        }}
      >
        <StudioWorkspaceDiscovery workspaceId="home" />
      </StudioWorkspaceAccessProvider>
    </TestQueryProvider>
  )
}

describe('StudioWorkspaceDiscovery Home switching', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    let serverHome = 'home'
    let generation = 1
    Object.defineProperty(window.crypto, 'randomUUID', {
      configurable: true,
      value: () => 'home-switch-intent',
    })
    api.accessible.mockImplementation(() =>
      Promise.resolve({ ...STUDIO_WORKSPACES, home_workspace_id: serverHome })
    )
    api.switch.mockImplementation((_workspace, _session, body) => {
      serverHome = body.target_workspace_id
      generation += 1
      return Promise.resolve({
        session: makeStudioChatSession({
          home_workspace_id: serverHome,
          home_generation: generation,
        }),
      })
    })
  })

  it('switches A→B→A with the same session and fresh generations', async () => {
    const user = userEvent.setup()
    render(<Harness />)
    const target = (await screen.findByText('区域运营')).closest('article')!
    const targetButton = within(target).getByRole('button', {
      name: '切到这里创作',
    })
    await waitFor(() => expect(targetButton).toBeEnabled())
    await user.click(targetButton)
    await waitFor(() =>
      expect(
        screen.getByText('当前创作 Workspace').closest('article')
      ).toHaveTextContent('区域运营')
    )
    expect(api.switch).toHaveBeenCalledTimes(1)
    await waitFor(() =>
      expect(
        screen.getByLabelText('当前创作 Workspace：区域运营')
      ).toHaveFocus()
    )
    expect(api.switch.mock.calls[0][1]).toBe('session-1')
    expect(api.switch.mock.calls[0][2]).toEqual({
      target_workspace_id: 'target',
      expected_generation: 1,
      intent_id: 'home-switch-intent',
    })

    const home = screen.getByText('产品资料中心').closest('article')!
    await user.click(within(home).getByRole('button', { name: '切到这里创作' }))
    await waitFor(() =>
      expect(
        screen.getByText('当前创作 Workspace').closest('article')
      ).toHaveTextContent('产品资料中心')
    )
    expect(api.switch.mock.calls[1][2]).toEqual({
      target_workspace_id: 'home',
      expected_generation: 2,
      intent_id: 'home-switch-intent',
    })
    expect(api.switch).toHaveBeenCalledTimes(2)
  })

  it('keeps the previous cards mounted while session-specific permissions reload', async () => {
    const user = userEvent.setup()
    let resolvePermissions!: (value: typeof STUDIO_WORKSPACES) => void
    api.accessible
      .mockImplementationOnce(() =>
        Promise.resolve({ ...STUDIO_WORKSPACES, home_workspace_id: 'home' })
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolvePermissions = resolve
          })
      )
    render(<Harness />)
    const target = (await screen.findByText('区域运营')).closest('article')!
    await user.click(
      within(target).getByRole('button', { name: '切到这里创作' })
    )
    await waitFor(() => expect(api.accessible).toHaveBeenCalledTimes(2))
    expect(screen.getByText('区域运营')).toBeVisible()
    expect(
      within(target).getByRole('button', { name: '切到这里创作' })
    ).toBeDisabled()

    resolvePermissions({ ...STUDIO_WORKSPACES, home_workspace_id: 'target' })
    await waitFor(() =>
      expect(
        screen.getByText('当前创作 Workspace').closest('article')
      ).toHaveTextContent('区域运营')
    )
  })

  it('keeps other authorized targets available when the current Home is revoked', async () => {
    api.accessible.mockResolvedValue({
      ...STUDIO_WORKSPACES,
      home_workspace_id: 'revoked',
    })
    render(<Harness />)
    const target = (await screen.findByText('区域运营')).closest('article')!
    await waitFor(() =>
      expect(
        within(target).getByRole('button', { name: '切到这里创作' })
      ).toBeEnabled()
    )
    expect(within(target).getByRole('button', { name: '读取' })).toBeEnabled()
  })

  it('keeps viewer and busy targets read-only', async () => {
    render(<Harness busy />)
    const target = (await screen.findByText('区域运营')).closest('article')!
    const library = (await screen.findByText('公共模板库')).closest('article')!
    expect(
      within(target).getByRole('button', { name: '切到这里创作' })
    ).toBeDisabled()
    expect(
      within(library).getByRole('button', { name: '切到这里创作' })
    ).toBeDisabled()
    expect(api.switch).not.toHaveBeenCalled()
  })
})
