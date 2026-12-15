import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StudioAgentActionRequestCard } from './StudioAgentActionRequestCard'
import { StudioWorkspaceAccessProvider } from './studioWorkspaceAccess'
import { TestQueryProvider } from '../../../testing/testQueryClient'
import {
  makeRunResumeRequest,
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

vi.mock('../../../api/studioAgentWorkspace', async (importOriginal) => ({
  ...(await importOriginal()),
  fetchStudioAccessibleWorkspaces: api.accessible,
  fetchStudioActionRequest: api.request,
  confirmStudioActionRequest: api.confirm,
  cancelStudioActionRequest: api.cancel,
  fetchStudioExpansionItems: api.items,
}))

function renderCard(
  request = makeStudioActionRequest(),
  readError?: Error,
  readImplementation?: () => Promise<unknown>
) {
  api.request.mockImplementation(
    readImplementation ??
      (() =>
        readError ? Promise.reject(readError) : Promise.resolve({ request }))
  )
  return render(
    <TestQueryProvider>
      <StudioWorkspaceAccessProvider workspaceId="home">
        <StudioAgentActionRequestCard
          key={request.id}
          initialRequest={request}
          homeWorkspaceId="home"
          sessionId="session-1"
        />
      </StudioWorkspaceAccessProvider>
    </TestQueryProvider>
  )
}

function installConfirmationTestGlobals() {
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
  let queue = Promise.resolve()
  const request = (_name: string, callback: () => unknown) => {
    const result = queue.then(() => callback())
    queue = result.then(
      () => undefined,
      () => undefined
    )
    return result
  }
  Object.defineProperty(window.navigator, 'locks', {
    configurable: true,
    value: { request },
  })
}

describe('StudioAgentActionRequestCard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    installConfirmationTestGlobals()
    window.sessionStorage.clear()
    window.localStorage.clear()
    api.accessible.mockResolvedValue(STUDIO_WORKSPACES)
    api.request.mockImplementation((_home, id) =>
      Promise.resolve({ request: makeStudioActionRequest({ id }) })
    )
    api.confirm.mockImplementation((request, key) =>
      Promise.resolve({
        request: makeStudioActionRequest({
          ...request,
          status: 'confirmed',
          version: request.version + 1,
          confirmation_key: key,
          confirmed_by: 'user-1',
          resolved_at: '2026-11-29T08:30:00Z',
          result: {},
        }),
      })
    )
    api.cancel.mockImplementation((request) =>
      Promise.resolve({
        request: makeStudioActionRequest({
          ...request,
          status: 'cancelled',
          version: request.version + 1,
        }),
      })
    )
    api.items.mockResolvedValue({
      items: [],
      total: 6,
      next_cursor: null,
      planning_content_hash: 'b'.repeat(64),
    })
  })

  it('confirms through one business dialog and hides replay actions after completion', async () => {
    const user = userEvent.setup()
    renderCard()
    const trigger = await screen.findByRole('button', {
      name: '分享发布包',
    })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    await user.keyboard('{Escape}')
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    await waitFor(() => expect(trigger).toHaveFocus())

    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    expect(
      within(dialog).getByText(/只有你能在当前登录会话中确认/)
    ).toBeInTheDocument()
    expect(within(dialog).queryByText('a'.repeat(64))).not.toBeInTheDocument()
    expect(within(dialog).queryByText(/确认幂等键/)).not.toBeInTheDocument()
    for (let index = 0; index < 4; index += 1) {
      await user.tab()
      expect(dialog.contains(document.activeElement)).toBe(true)
    }
    await user.tab({ shift: true })
    expect(dialog.contains(document.activeElement)).toBe(true)
    await user.click(within(dialog).getByRole('button', { name: '分享发布包' }))
    expect(await screen.findByText('已完成')).toBeInTheDocument()
    expect(api.confirm).toHaveBeenCalledTimes(1)
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    expect(
      screen.queryByRole('button', { name: '分享发布包' })
    ).not.toBeInTheDocument()
    expect(screen.queryByText(/幂等/)).not.toBeInTheDocument()
    expect(screen.queryByText('a'.repeat(64))).not.toBeInTheDocument()
  })

  it('keeps confirmed requests read-only even when an accepted key is absent', async () => {
    const request = makeStudioActionRequest({
      status: 'confirmed',
      confirmation_key: null,
      result: {},
    })
    window.localStorage.setItem(
      'studio-agent-confirmation:request-1',
      'local-key-must-not-be-reused'
    )
    renderCard(request)

    expect(await screen.findByText('已完成')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '分享发布包' })).toBeNull()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(api.confirm).not.toHaveBeenCalled()
    expect(
      window.localStorage.getItem('studio-agent-confirmation:request-1')
    ).toBe('local-key-must-not-be-reused')
  })

  it('pins the current tab key when another tab rewrites storage', async () => {
    const user = userEvent.setup()
    renderCard()
    const trigger = await screen.findByRole('button', {
      name: '分享发布包',
    })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    window.localStorage.setItem(
      'studio-agent-confirmation:request-1',
      'external-replacement'
    )
    await user.click(within(dialog).getByRole('button', { name: '分享发布包' }))
    expect(api.confirm.mock.calls[0][1]).toEqual(expect.any(String))
    expect(api.confirm.mock.calls[0][1]).not.toBe('external-replacement')
  })

  it('adopts a different accepted key from the BFF without remounting', async () => {
    const user = userEvent.setup()
    const pending = makeStudioActionRequest()
    const accepted = makeStudioActionRequest({
      status: 'confirming',
      confirmation_key: 'accepted-key-B',
    })
    renderCard(pending)
    const trigger = await screen.findByRole('button', {
      name: '分享发布包',
    })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const firstDialog = screen.getByRole('dialog')
    await user.click(within(firstDialog).getByRole('button', { name: '取消' }))
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )

    api.request.mockImplementationOnce(() =>
      Promise.resolve({ request: accepted })
    )
    await user.click(screen.getByRole('button', { name: '重新读取' }))
    const recovery = await screen.findByRole('button', { name: '继续执行' })
    await user.click(recovery)
    const recoveryDialog = screen.getByRole('dialog')
    expect(
      within(recoveryDialog).queryByText('accepted-key-B')
    ).not.toBeInTheDocument()
    await user.click(
      within(recoveryDialog).getByRole('button', { name: '继续执行' })
    )
    expect(api.confirm.mock.calls[0][1]).toBe('accepted-key-B')
    expect(await screen.findByText('已完成')).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    expect(api.confirm).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('button', { name: '继续执行' })).toBeNull()
  })

  it('uses the accepted server key for lease recovery', async () => {
    const user = userEvent.setup()
    const request = makeStudioActionRequest({
      status: 'confirming',
      confirmation_key: 'accepted-key',
    })
    window.localStorage.setItem(
      'studio-agent-confirmation:request-1',
      'local-replacement'
    )
    renderCard(request)
    const trigger = await screen.findByRole('button', { name: '继续执行' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).queryByText('accepted-key')).not.toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: '继续执行' }))
    expect(api.confirm.mock.calls[0][1]).toBe('accepted-key')
  })

  it('isolates pending cards when the conversation session changes', async () => {
    const user = userEvent.setup()
    const first = makeStudioActionRequest({ id: 'session-a-request' })
    const second = makeStudioActionRequest({ id: 'session-b-request' })
    const view = renderCard(first)
    const firstTrigger = await screen.findByRole('button', {
      name: '分享发布包',
    })
    await waitFor(() => expect(firstTrigger).toBeEnabled())
    await user.click(firstTrigger)
    const staleConfirm = within(screen.getByRole('dialog')).getByRole(
      'button',
      {
        name: '分享发布包',
      }
    )

    api.request.mockImplementation((_home, id) =>
      Promise.resolve({ request: id === second.id ? second : first })
    )
    view.rerender(
      <TestQueryProvider>
        <StudioWorkspaceAccessProvider workspaceId="home">
          <StudioAgentActionRequestCard
            key={second.id}
            initialRequest={second}
            homeWorkspaceId="home"
            sessionId="session-2"
          />
        </StudioWorkspaceAccessProvider>
      </TestQueryProvider>
    )
    fireEvent.click(staleConfirm)
    expect(api.confirm).not.toHaveBeenCalled()

    const secondTrigger = await screen.findByRole('button', {
      name: '分享发布包',
    })
    await waitFor(() => expect(secondTrigger).toBeEnabled())
    await user.click(secondTrigger)
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', {
        name: '分享发布包',
      })
    )
    expect(api.confirm).toHaveBeenCalledTimes(1)
    expect(api.confirm.mock.calls[0][0].id).toBe('session-b-request')
  })

  it('does not leak an async confirmation lock across session unmount', async () => {
    let release: (() => void) | null = null
    Object.defineProperty(window.navigator, 'locks', {
      configurable: true,
      value: {
        request: (_name: string, callback: () => unknown) =>
          new Promise((resolve) => {
            release = () => {
              void Promise.resolve(callback()).then(resolve)
            }
          }),
      },
    })
    const user = userEvent.setup()
    const first = makeStudioActionRequest({ id: 'session-a-slow' })
    const second = makeStudioActionRequest({ id: 'session-b-slow' })
    const view = renderCard(first)
    const trigger = await screen.findByRole('button', { name: '分享发布包' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    expect(release).not.toBeNull()

    api.request.mockImplementation((_home, id) =>
      Promise.resolve({ request: id === second.id ? second : first })
    )
    view.rerender(
      <TestQueryProvider>
        <StudioWorkspaceAccessProvider workspaceId="home">
          <StudioAgentActionRequestCard
            key={second.id}
            initialRequest={second}
            homeWorkspaceId="home"
            sessionId="session-2"
          />
        </StudioWorkspaceAccessProvider>
      </TestQueryProvider>
    )
    const secondTrigger = await screen.findByRole('button', {
      name: '分享发布包',
    })
    await waitFor(() => expect(secondTrigger).toBeEnabled())
    await act(async () => release?.())

    await waitFor(() => expect(secondTrigger).toBeEnabled())
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(api.confirm).not.toHaveBeenCalled()
  })

  it('prevents double-click submissions and keeps Escape locked in flight', async () => {
    let finish: (() => void) | undefined
    api.confirm.mockImplementation(
      (request, key) =>
        new Promise((resolve) => {
          finish = () =>
            resolve({
              request: makeStudioActionRequest({
                ...request,
                status: 'confirmed',
                version: request.version + 1,
                confirmation_key: key,
                result: {},
              }),
            })
        })
    )
    const user = userEvent.setup()
    renderCard()
    const trigger = await screen.findByRole('button', { name: '分享发布包' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    const confirm = within(dialog).getByRole('button', { name: '分享发布包' })
    fireEvent.click(confirm)
    fireEvent.click(confirm)
    expect(api.confirm).toHaveBeenCalledTimes(1)
    await user.keyboard('{Escape}')
    expect(screen.getByRole('dialog')).toBeInTheDocument()

    await act(async () => finish?.())
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    expect(api.confirm).toHaveBeenCalledTimes(1)
  })

  it('locks confirm and cancel for viewer and non-member targets', async () => {
    api.accessible.mockResolvedValue({
      ...STUDIO_WORKSPACES,
      workspaces: [
        STUDIO_WORKSPACES.workspaces[0],
        { ...STUDIO_WORKSPACES.workspaces[1], effective_role: 'viewer' },
      ],
    })
    renderCard()
    const confirm = await screen.findByRole('button', {
      name: '分享发布包',
    })
    await waitFor(() => expect(confirm).toBeDisabled())
    expect(screen.getByRole('button', { name: '取消操作' })).toBeDisabled()
    expect(screen.getByText(/仅可查看，不能执行或取消此操作/)).toBeVisible()
    expect(api.confirm).not.toHaveBeenCalled()
  })

  it('keeps a slow dialog modal and degrades a 403 without false success', async () => {
    let rejectConfirm: ((reason: unknown) => void) | undefined
    api.confirm.mockImplementation(
      () =>
        new Promise((_resolve, reject) => {
          rejectConfirm = reject
        })
    )
    const user = userEvent.setup()
    renderCard()
    const trigger = await screen.findByRole('button', {
      name: '分享发布包',
    })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '分享发布包' }))
    expect(
      within(dialog).getByRole('button', { name: '正在处理…' })
    ).toBeDisabled()
    await user.keyboard('{Escape}')
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    await act(async () => {
      rejectConfirm?.(Object.assign(new Error('denied'), { status: 403 }))
    })
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /没有执行此操作所需的编辑权限/
    )
    expect(screen.queryByText('已完成')).not.toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('waits for the first BFF success and uses its divergent hash/version', async () => {
    let resolveRead: ((value: unknown) => void) | undefined
    const user = userEvent.setup()
    renderCard(
      makeStudioActionRequest(),
      undefined,
      () =>
        new Promise((resolve) => {
          resolveRead = resolve
        })
    )
    const trigger = await screen.findByRole('button', {
      name: '分享发布包',
    })
    expect(trigger).toBeDisabled()
    expect(screen.getByRole('button', { name: '取消操作' })).toBeDisabled()
    const bffRequest = makeStudioActionRequest({
      payload_hash: 'c'.repeat(64),
      version: 7,
    })
    await act(async () => {
      resolveRead?.({ request: bffRequest })
    })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).queryByText('c'.repeat(64))).not.toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: '分享发布包' }))
    expect(api.confirm).toHaveBeenCalledWith(
      expect.objectContaining({
        payload_hash: 'c'.repeat(64),
        version: 7,
      }),
      expect.any(String)
    )
  })

  it('cancels with the current hash/version and disables terminal repeats', async () => {
    const user = userEvent.setup()
    renderCard()
    const cancel = await screen.findByRole('button', { name: '取消操作' })
    await waitFor(() => expect(cancel).toBeEnabled())
    await user.click(cancel)
    expect(await screen.findByText('已取消')).toBeInTheDocument()
    expect(api.cancel).toHaveBeenCalledWith(
      expect.objectContaining({ payload_hash: 'a'.repeat(64), version: 1 })
    )
    expect(
      screen.queryByRole('button', { name: '分享发布包' })
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '继续执行' })
    ).not.toBeInTheDocument()
  })

  it('does not confirm from a stale pending snapshot after request read failure', async () => {
    renderCard(makeStudioActionRequest(), new Error('backend unavailable'))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /backend unavailable/
    )
    expect(screen.getByRole('button', { name: '分享发布包' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '取消操作' })).toBeDisabled()
  })

  it('locks the second run gate when preview items_total changes', async () => {
    api.items.mockResolvedValue({ items: [], total: 5, next_cursor: null })
    renderCard(makeRunResumeRequest())
    expect(await screen.findByText(/条目总数已变化/)).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '确认并继续运行' })
    ).toBeDisabled()
    expect(api.confirm).not.toHaveBeenCalled()
  })

  it('locks the second run gate when preview planning hash changes', async () => {
    api.items.mockResolvedValue({
      items: [],
      total: 6,
      next_cursor: null,
      planning_content_hash: 'c'.repeat(64),
    })
    renderCard(makeRunResumeRequest())
    expect(await screen.findByText(/预览内容已变化/)).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '确认并继续运行' })
    ).toBeDisabled()
    expect(api.confirm).not.toHaveBeenCalled()
  })

  it('keeps preview hash and total stable across item pages without internal ids', async () => {
    const user = userEvent.setup()
    api.items.mockImplementation((_home, _target, _run, options) =>
      Promise.resolve({
        items: [
          {
            position: options.cursor,
            source_job_id: `job-${options.cursor}`,
            bundle_id: 'internal-bundle-id',
            params: { variant: 'A' },
          },
        ],
        total: 6,
        next_cursor: options.cursor === 0 ? 3 : null,
        planning_content_hash: 'b'.repeat(64),
      })
    )
    renderCard(makeRunResumeRequest())
    expect(await screen.findByText('job-0')).toBeInTheDocument()
    const confirm = screen.getByRole('button', { name: '确认并继续运行' })
    await waitFor(() => expect(confirm).toBeEnabled())
    expect(screen.queryByText('b'.repeat(64))).not.toBeInTheDocument()
    expect(screen.queryByText('internal-bundle-id')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '下一页' }))
    expect(await screen.findByText('job-3')).toBeInTheDocument()
    expect(screen.getByText(/共 6 条/)).toBeInTheDocument()
    expect(
      screen.queryByText(/preview hash|items_total/i)
    ).not.toBeInTheDocument()
    expect(api.items).toHaveBeenLastCalledWith(
      'home',
      'target',
      'run-1',
      expect.objectContaining({ cursor: 3, limit: 3 })
    )
  })
})
