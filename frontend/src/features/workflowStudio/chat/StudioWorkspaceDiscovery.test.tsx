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
    expect(within(target).getByText('可编辑')).toBeVisible()
    expect(within(library).getByText('仅查看')).toBeVisible()
    expect(screen.queryByText(/effective_role/)).not.toBeInTheDocument()
    expect(
      within(library).getByRole('button', { name: '让 Agent 分享' })
    ).toBeDisabled()
    expect(
      within(library).getByRole('button', { name: '让 Agent 运行' })
    ).toBeDisabled()

    await user.click(
      within(target).getByRole('button', { name: '让 Agent 分享' })
    )
    expect(composed).toHaveBeenCalledTimes(1)
    expect(composed.mock.calls[0][0].detail).toContain('区域运营')
    expect(composed.mock.calls[0][0].detail).toContain('先不要执行')
    await user.click(within(target).getByRole('button', { name: '读取' }))
    expect(await screen.findByText(/已发布 Workflow v18/)).toBeVisible()
    expect(screen.getByText(/不含授权元数据或下载凭据/)).toBeVisible()
    window.removeEventListener(STUDIO_COMPOSE_EVENT, composed)
  })

  it('uses the explicit target id when the public workflow label is absent', async () => {
    const user = userEvent.setup()
    api.workflow.mockResolvedValue({
      state: 'active',
      revision: { version: 18 },
      workflow: {},
    })
    renderDiscovery()
    const target = (await screen.findByText('区域运营')).closest('article')!
    await user.click(within(target).getByRole('button', { name: '读取' }))
    expect(
      await screen.findByText('已发布 Workflow v18 · target')
    ).toBeVisible()
  })

  it('keeps workspace permissions content in one scrollable panel', async () => {
    renderDiscovery()
    const panel = screen.getByRole('complementary', {
      name: 'Workspace 权限',
    })
    const scroll = within(panel).getByTestId('workspace-discovery-scroll')
    const heading = within(panel).getByRole('heading', {
      name: 'Workspace 权限',
    })
    expect(scroll).not.toContainElement(heading)
    expect(
      within(panel).queryByRole('button', { name: '关闭 Workspace 发现' })
    ).not.toBeInTheDocument()
    expect(document.querySelector('.MuiDrawer-root')).toBeNull()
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
    expect(screen.queryByText(/effective_role/)).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '重新加载' }))
    expect(await screen.findByText('区域运营')).toBeVisible()
    const restoredTarget = (await screen.findByText('区域运营')).closest(
      'article'
    )!
    await waitFor(() =>
      expect(
        within(restoredTarget).getByRole('button', { name: '让 Agent 分享' })
      ).toBeEnabled()
    )
  })
})
