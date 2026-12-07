import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor, within } from '@testing-library/react'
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
          initialRequest={request}
          homeWorkspaceId="home"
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

  it('confirms with the current full session, traps focus and replays idempotently', async () => {
    const user = userEvent.setup()
    renderCard()
    const trigger = await screen.findByRole('button', {
      name: '完整会话确认',
    })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText(/当前完整登录会话/)).toBeInTheDocument()
    expect(within(dialog).getAllByText('a'.repeat(64)).length).toBeGreaterThan(
      0
    )
    for (let index = 0; index < 4; index += 1) {
      await user.tab()
      expect(dialog.contains(document.activeElement)).toBe(true)
    }
    await user.tab({ shift: true })
    expect(dialog.contains(document.activeElement)).toBe(true)
    await user.click(
      within(dialog).getByRole('button', { name: '完整会话确认' })
    )
    expect(await screen.findByText('completed')).toBeInTheDocument()
    expect(api.confirm).toHaveBeenCalledTimes(1)
    const acceptedKey = api.confirm.mock.calls[0][1]
    window.localStorage.setItem(
      'studio-agent-confirmation:request-1',
      'external-replacement'
    )
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    await waitFor(() => expect(trigger).toHaveFocus())

    await user.click(screen.getByRole('button', { name: '重复确认（幂等）' }))
    const repeatDialog = screen.getByRole('dialog')
    await user.click(
      within(repeatDialog).getByRole('button', {
        name: '再次确认（幂等）',
      })
    )
    expect(await screen.findByText(/没有创建第二条分享/)).toBeInTheDocument()
    expect(api.confirm).toHaveBeenCalledTimes(2)
    expect(api.confirm.mock.calls[0][1]).toBe(api.confirm.mock.calls[1][1])
    expect(api.confirm.mock.calls[1][1]).toBe(acceptedKey)
    expect(api.confirm.mock.calls[1][1]).not.toBe('external-replacement')
  })

  it('keeps confirmed requests without an accepted key fail-closed', async () => {
    const user = userEvent.setup()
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
    const repeat = await screen.findByRole('button', {
      name: '重复确认（幂等）',
    })
    await waitFor(() => expect(repeat).toBeEnabled())

    await user.click(repeat)

    expect(await screen.findByRole('alert')).toHaveTextContent(
      '当前浏览器无法安全分配跨标签页确认身份；未执行确认。'
    )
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
      name: '完整会话确认',
    })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    const allocated = within(dialog)
      .getByText('确认幂等键', { exact: true })
      .parentElement!.querySelector('code')!.textContent
    window.localStorage.setItem(
      'studio-agent-confirmation:request-1',
      'external-replacement'
    )
    await user.click(
      within(dialog).getByRole('button', { name: '完整会话确认' })
    )
    expect(api.confirm.mock.calls[0][1]).toBe(allocated)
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
      name: '完整会话确认',
    })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const firstDialog = screen.getByRole('dialog')
    const localKey = within(firstDialog)
      .getByText('确认幂等键', { exact: true })
      .parentElement!.querySelector('code')!.textContent
    expect(localKey).not.toBe('accepted-key-B')
    await user.click(within(firstDialog).getByRole('button', { name: '返回' }))
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )

    api.request.mockImplementationOnce(() =>
      Promise.resolve({ request: accepted })
    )
    await user.click(screen.getByRole('button', { name: '重新读取' }))
    const recovery = await screen.findByRole('button', { name: '恢复确认' })
    await user.click(recovery)
    const recoveryDialog = screen.getByRole('dialog')
    expect(
      within(recoveryDialog)
        .getByText('确认幂等键', { exact: true })
        .parentElement!.querySelector('code')!.textContent
    ).toBe('accepted-key-B')
    await user.click(
      within(recoveryDialog).getByRole('button', { name: '完整会话确认' })
    )
    expect(api.confirm.mock.calls[0][1]).toBe('accepted-key-B')
    expect(await screen.findByText('completed')).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )

    await user.click(screen.getByRole('button', { name: '重复确认（幂等）' }))
    const replayDialog = screen.getByRole('dialog')
    expect(
      within(replayDialog)
        .getByText('确认幂等键', { exact: true })
        .parentElement!.querySelector('code')!.textContent
    ).toBe('accepted-key-B')
    await user.click(
      within(replayDialog).getByRole('button', { name: '再次确认（幂等）' })
    )
    expect(api.confirm.mock.calls[1][1]).toBe('accepted-key-B')
    expect(api.confirm.mock.calls.every((call) => call[1] !== localKey)).toBe(
      true
    )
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
    const trigger = await screen.findByRole('button', { name: '恢复确认' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    expect(
      within(dialog)
        .getByText('确认幂等键', { exact: true })
        .parentElement!.querySelector('code')!.textContent
    ).toBe('accepted-key')
    await user.click(
      within(dialog).getByRole('button', { name: '完整会话确认' })
    )
    expect(api.confirm.mock.calls[0][1]).toBe('accepted-key')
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
      name: '完整会话确认',
    })
    await waitFor(() => expect(confirm).toBeDisabled())
    expect(screen.getByRole('button', { name: '取消请求' })).toBeDisabled()
    expect(
      screen.getByText(/viewer \/ non-member 不能确认或取消/)
    ).toBeVisible()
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
      name: '完整会话确认',
    })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    await user.click(
      within(dialog).getByRole('button', { name: '完整会话确认' })
    )
    expect(
      within(dialog).getByRole('button', { name: '确认中…' })
    ).toBeDisabled()
    await user.keyboard('{Escape}')
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    await act(async () => {
      rejectConfirm?.(Object.assign(new Error('denied'), { status: 403 }))
    })
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /当前 effective_role 不足/
    )
    expect(screen.queryByText('completed')).not.toBeInTheDocument()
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
      name: '完整会话确认',
    })
    expect(trigger).toBeDisabled()
    expect(screen.getByRole('button', { name: '取消请求' })).toBeDisabled()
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
    expect(within(dialog).getAllByText('c'.repeat(64)).length).toBeGreaterThan(
      0
    )
    await user.click(
      within(dialog).getByRole('button', { name: '完整会话确认' })
    )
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
    const cancel = await screen.findByRole('button', { name: '取消请求' })
    await waitFor(() => expect(cancel).toBeEnabled())
    await user.click(cancel)
    expect(await screen.findByText('cancelled')).toBeInTheDocument()
    expect(api.cancel).toHaveBeenCalledWith(
      expect.objectContaining({ payload_hash: 'a'.repeat(64), version: 1 })
    )
    expect(
      screen.queryByRole('button', { name: '完整会话确认' })
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '重复确认（幂等）' })
    ).not.toBeInTheDocument()
  })

  it('does not confirm from a stale pending snapshot after request read failure', async () => {
    renderCard(makeStudioActionRequest(), new Error('backend unavailable'))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /backend unavailable/
    )
    expect(screen.getByRole('button', { name: '完整会话确认' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '取消请求' })).toBeDisabled()
  })

  it('locks the second run gate when preview items_total changes', async () => {
    api.items.mockResolvedValue({ items: [], total: 5, next_cursor: null })
    renderCard(makeRunResumeRequest())
    expect(await screen.findByText(/服务端条目总数已变化/)).toBeInTheDocument()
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
    expect(
      await screen.findByText(/服务端 preview hash 已变化/)
    ).toBeInTheDocument()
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
    expect(screen.getAllByText('b'.repeat(64)).length).toBeGreaterThan(0)
    expect(screen.queryByText('internal-bundle-id')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '下一页' }))
    expect(await screen.findByText('job-3')).toBeInTheDocument()
    expect(screen.getByText(/items_total=6/)).toBeInTheDocument()
    expect(screen.getByTestId('preview-content-hash')).toHaveTextContent(
      'b'.repeat(64)
    )
    expect(screen.getAllByText('b'.repeat(64)).length).toBeGreaterThan(0)
    expect(api.items).toHaveBeenLastCalledWith(
      'home',
      'target',
      'run-1',
      expect.objectContaining({ cursor: 3, limit: 3 })
    )
  })
})
