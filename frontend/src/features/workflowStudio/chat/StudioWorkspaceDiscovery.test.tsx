import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StudioWorkspaceDiscovery } from './StudioWorkspaceDiscovery'
import { StudioWorkspaceAccessProvider } from './studioWorkspaceAccess'
import { STUDIO_COMPOSE_EVENT } from './studioComposeEvents'
import { TestQueryProvider } from '../../../testing/testQueryClient'
import { STUDIO_WORKSPACES } from '../../../testing/studioAgentWorkspaceFixtures'

const api = vi.hoisted(() => ({ accessible: vi.fn(), workflow: vi.fn() }))
vi.mock('../../../api/studioAgentWorkspace', async (importOriginal) => ({
  ...(await importOriginal()),
  fetchStudioAccessibleWorkspaces: api.accessible,
  fetchStudioTargetWorkflow: api.workflow,
}))

function renderDiscovery(
  overrides?: Partial<Parameters<typeof StudioWorkspaceDiscovery>[0]>
) {
  return render(
    <TestQueryProvider>
      <StudioWorkspaceAccessProvider workspaceId="home">
        <StudioWorkspaceDiscovery workspaceId="home" {...overrides} />
      </StudioWorkspaceAccessProvider>
    </TestQueryProvider>
  )
}

describe('StudioWorkspaceDiscovery', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.accessible.mockResolvedValue(STUDIO_WORKSPACES)
    api.workflow.mockResolvedValue({
      state: 'active',
      workflow_key: 'target',
      revision: { version: 18 },
      workflow: { label: '区域运营 workflow' },
    })
  })

  it('shows effective roles, viewer read-only and editor request intents', async () => {
    const user = userEvent.setup()
    const composed = vi.fn()
    window.addEventListener(STUDIO_COMPOSE_EVENT, composed)
    renderDiscovery()
    const target = (await screen.findByText('区域运营')).closest('article')!
    const library = (await screen.findByText('公共模板库')).closest('article')!
    expect(within(target).getByText('effective_role=editor')).toBeVisible()
    expect(within(library).getByText('effective_role=viewer')).toBeVisible()
    expect(
      within(library).getByRole('button', { name: 'Share 请求' })
    ).toBeDisabled()
    expect(
      within(library).getByRole('button', { name: 'Run 请求' })
    ).toBeDisabled()

    await user.click(within(target).getByRole('button', { name: 'Share 请求' }))
    expect(composed).toHaveBeenCalledTimes(1)
    expect(composed.mock.calls[0][0].detail).toContain('target')
    expect(composed.mock.calls[0][0].detail).toContain('不要直接分享')
    await user.click(within(target).getByRole('button', { name: '读取' }))
    expect(await screen.findByText(/Active revision v18/)).toBeVisible()
    expect(screen.getByText(/不含授权元数据或下载凭据/)).toBeVisible()
    window.removeEventListener(STUDIO_COMPOSE_EVENT, composed)
  })

  it('keeps the drawer header outside the scrollable target content', async () => {
    renderDiscovery({ variant: 'drawer', onClose: vi.fn() })
    const panel = screen.getByRole('complementary', {
      name: 'Workspace 发现',
    })
    const scroll = within(panel).getByTestId('workspace-discovery-scroll')
    const heading = within(panel).getByRole('heading', {
      name: 'Workspace 发现',
    })
    expect(scroll).not.toContainElement(heading)
    const closeButton = within(panel).getByRole('button', {
      name: '关闭 Workspace 发现',
    })
    expect(scroll).not.toContainElement(closeButton)
    expect(closeButton).toBeVisible()
    const finalTarget = (await screen.findByText('公共模板库')).closest(
      'article'
    )!
    expect(scroll).toContainElement(finalTarget)
  })

  it('clears stale target roles on refresh failure and restores only on success', async () => {
    const user = userEvent.setup()
    renderDiscovery()
    expect(await screen.findByText('区域运营')).toBeVisible()
    api.accessible.mockRejectedValueOnce(new Error('network down'))
    await user.click(
      screen.getByRole('button', { name: '重新加载 workspaces' })
    )
    expect(await screen.findByRole('alert')).toHaveTextContent(/network down/)
    expect(screen.queryByText('区域运营')).not.toBeInTheDocument()
    expect(screen.queryByText('effective_role=editor')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '重新加载' }))
    expect(await screen.findByText('区域运营')).toBeVisible()
    const restoredTarget = (await screen.findByText('区域运营')).closest(
      'article'
    )!
    await waitFor(() =>
      expect(
        within(restoredTarget).getByRole('button', { name: 'Share 请求' })
      ).toBeEnabled()
    )
  })
})
