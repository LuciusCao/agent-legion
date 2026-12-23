import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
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
  makeStudioActionRequest,
  STUDIO_WORKSPACES,
} from '../../../testing/studioAgentWorkspaceFixtures'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import {
  isStudioNodeCodePublishRequest,
  type StudioNodeCodePublishRequest,
  type StudioNodeCodePublishSnapshot,
} from './studioAgentNodeCodePublishChanges'

const api = vi.hoisted(() => ({
  accessible: vi.fn(),
  request: vi.fn(),
  confirm: vi.fn(),
  cancel: vi.fn(),
  snapshot: vi.fn(),
}))

vi.mock('../../../api/studioAgentWorkspace', async (importOriginal) => ({
  ...(await importOriginal()),
  fetchStudioAccessibleWorkspaces: api.accessible,
  fetchStudioActionRequest: api.request,
  confirmStudioActionRequest: api.confirm,
  cancelStudioActionRequest: api.cancel,
}))

vi.mock('../../../api/studioAgentAuthoring', () => ({
  fetchStudioTargetAuthoringSnapshot: api.snapshot,
}))

const EXPECTED_HASH = 'd'.repeat(64)
const BEFORE = 'def run(ctx):\n    return {"version": "current"}\n'
const AFTER = 'def run(ctx):\n    return {"version": "agent"}\n'
let role: 'editor' | 'viewer'
let requests: Map<string, StudioActionRequest>

function publishRequest(
  nodeKey = 'transform',
  overrides: Partial<StudioActionRequest> = {},
  action: Partial<StudioNodeCodePublishRequest['action']> = {}
): StudioNodeCodePublishRequest {
  const value = makeStudioActionRequest(
    { id: `publish-${nodeKey}`, ...overrides },
    {
      kind: 'node_code_publish',
      node_key: nodeKey,
      expected_draft_hash: EXPECTED_HASH,
      expected_capability: 'text.normalize',
      ...action,
    }
  )
  if (!isStudioNodeCodePublishRequest(value))
    throw new Error('Expected publish request')
  return value
}

function snapshot(
  nodeKey = 'transform',
  code: Partial<StudioNodeCodePublishSnapshot['code']> = {},
  node: { node_type?: string; capability?: string } = {},
  includeNode = true
): StudioNodeCodePublishSnapshot {
  return {
    kind: 'node_code_publish',
    code: {
      origin: 'custom',
      code: BEFORE,
      version: 3,
      code_hash: 'a'.repeat(64),
      has_draft: true,
      draft_code: AFTER,
      draft_version: 4,
      draft_code_hash: EXPECTED_HASH,
      max_code_bytes: 65536,
      ...code,
    },
    active: {
      state: 'active',
      definition_yaml: 'schema_version: 2\n',
      workflow: {
        key: 'target',
        label: 'Target',
        intake: { modes: [] },
        edges: [],
        nodes: includeNode
          ? [
              {
                key: nodeKey,
                label: nodeKey,
                node_type: 'code',
                capability: 'text.normalize',
                after: [],
                inputs: [],
                outputs: [],
                ...node,
              },
            ]
          : [],
      },
    },
  }
}

function installConfirmationGlobals() {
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
  Object.defineProperty(window.navigator, 'locks', {
    configurable: true,
    value: {
      request: (_name: string, callback: () => unknown) =>
        Promise.resolve().then(callback),
    },
  })
}

function register(request: StudioActionRequest) {
  requests.set(request.id, request)
  return request
}

function rejectFirstConfirmWithLease() {
  api.confirm.mockImplementationOnce((attempt, key) => {
    register({
      ...attempt,
      status: 'confirming',
      version: attempt.version + 1,
      confirmation_key: key,
    })
    return Promise.reject(
      Object.assign(new Error('lease still active'), { status: 409 })
    )
  })
}

function renderCards(initial: StudioNodeCodePublishRequest[]) {
  initial.forEach(register)
  return render(
    <TestQueryProvider>
      <StudioWorkspaceAccessProvider workspaceId="home">
        <div>
          {initial.map((request) => (
            <StudioAgentActionRequestCard
              key={request.id}
              initialRequest={request}
              homeWorkspaceId="home"
              sessionId="session-a"
            />
          ))}
        </div>
      </StudioWorkspaceAccessProvider>
    </TestQueryProvider>
  )
}

function cardFor(request: StudioActionRequest) {
  return document.querySelector(`[data-request-id="${request.id}"]`)!
}

async function openReview(
  user: ReturnType<typeof userEvent.setup>,
  request: StudioActionRequest
) {
  const trigger = within(cardFor(request) as HTMLElement).getByRole('button', {
    name: '查看变更',
  })
  await waitFor(() => expect(trigger).toBeEnabled())
  await user.click(trigger)
  return { dialog: await screen.findByRole('dialog'), trigger }
}

describe('node code publish confirmation card', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    installConfirmationGlobals()
    window.sessionStorage.clear()
    window.localStorage.clear()
    role = 'editor'
    requests = new Map()
    api.accessible.mockImplementation(() =>
      Promise.resolve({
        ...STUDIO_WORKSPACES,
        workspaces: STUDIO_WORKSPACES.workspaces.map((workspace) =>
          workspace.id === 'target'
            ? { ...workspace, effective_role: role }
            : workspace
        ),
      })
    )
    api.request.mockImplementation((_home, id) => {
      const current = requests.get(id)
      return current
        ? Promise.resolve({ request: current })
        : Promise.reject(
            Object.assign(new Error('unknown request'), { status: 404 })
          )
    })
    api.snapshot.mockImplementation((_home, request) =>
      Promise.resolve(snapshot(request.action.node_key))
    )
    api.confirm.mockImplementation((request, confirmationKey) => {
      const confirmed = {
        ...request,
        status: 'confirmed' as const,
        version: request.version + 1,
        confirmation_key: confirmationKey,
        confirmed_by: 'user-1',
        result: {
          node_key: request.action.node_key,
          node_code_version: 4,
          node_code_hash: request.action.expected_draft_hash,
        },
      }
      register(confirmed)
      return Promise.resolve({ request: confirmed })
    })
    api.cancel.mockImplementation((request) => {
      const cancelled = {
        ...request,
        status: 'cancelled' as const,
        version: request.version + 1,
      }
      register(cancelled)
      return Promise.resolve({ request: cancelled })
    })
  })

  it('reviews the expected draft and publishes once in the original card', async () => {
    const user = userEvent.setup()
    const request = publishRequest()
    renderCards([request])
    const card = await screen.findByRole('article', {
      name: '发布节点「transform」的代码',
    })
    expect(card).toHaveTextContent('发布到')
    expect(card).toHaveTextContent('text.normalize')
    expect(card).not.toHaveTextContent(/payload_hash|confirmation_key|sar-1/)
    const review = await openReview(user, request)
    expect(review.dialog).toHaveTextContent('当前生效 v3')
    expect(review.dialog).toHaveTextContent('待发布草稿 v4')
    expect(review.dialog).toHaveTextContent('version": "current')
    expect(review.dialog).toHaveTextContent('version": "agent')
    expect(review.dialog).toHaveTextContent(EXPECTED_HASH)
    await user.keyboard('{Escape}')
    await waitFor(() => expect(review.dialog).not.toBeInTheDocument())
    await waitFor(() => expect(review.trigger).toHaveFocus())

    const trigger = within(card).getByRole('button', { name: '发布代码' })
    await waitFor(() => expect(trigger).toBeEnabled())
    trigger.focus()
    await user.keyboard('{Enter}')
    const confirmation = await screen.findByRole('dialog')
    expect(confirmation).toHaveTextContent('只发布该节点')
    expect(confirmation).toHaveTextContent('Agent 不能代替你执行')
    const confirm = within(confirmation).getByRole('button', {
      name: '发布代码',
    })
    fireEvent.click(confirm)
    fireEvent.click(confirm)

    await waitFor(() =>
      expect(card).toHaveAttribute('data-request-status', 'confirmed')
    )
    expect(api.confirm).toHaveBeenCalledTimes(1)
    expect(cardFor(request)).toBe(card)
    expect(card).toHaveTextContent('已发布')
    expect(card).toHaveTextContent('本次发布版本')
    expect(card).toHaveTextContent('v4')
    expect(card).toHaveTextContent(EXPECTED_HASH)
    expect(card).not.toHaveTextContent('已保存')
    expect(card).not.toHaveTextContent(/payload_hash|confirmation_key/)
    expect(within(card).queryByRole('button', { name: '发布代码' })).toBeNull()
  })

  it('cancels a pending request once despite double click', async () => {
    const request = publishRequest()
    renderCards([request])
    const cancel = await screen.findByRole('button', { name: '取消操作' })
    await waitFor(() => expect(cancel).toBeEnabled())
    fireEvent.click(cancel)
    fireEvent.click(cancel)
    expect(api.cancel).toHaveBeenCalledTimes(1)
    await waitFor(() =>
      expect(cardFor(request)).toHaveAttribute(
        'data-request-status',
        'cancelled'
      )
    )
    expect(cardFor(request)).toHaveTextContent('没有发布代码')
    expect(api.confirm).not.toHaveBeenCalled()
  })

  it('lets a viewer read the diff without enabling publish or cancel', async () => {
    role = 'viewer'
    const user = userEvent.setup()
    const request = publishRequest()
    renderCards([request])
    const publish = await screen.findByRole('button', { name: '发布代码' })
    await waitFor(() => expect(publish).toBeDisabled())
    expect(screen.getByRole('button', { name: '取消操作' })).toBeDisabled()
    const review = await openReview(user, request)
    expect(review.dialog).toHaveTextContent('version": "agent')
    expect(
      within(review.dialog).queryByRole('button', { name: '发布代码' })
    ).toBeNull()
    expect(api.confirm).not.toHaveBeenCalled()
    expect(api.cancel).not.toHaveBeenCalled()
  })

  it('fails closed when the authoritative request is not visible to this owner', async () => {
    const request = publishRequest()
    requests.set(request.id, request)
    api.request.mockRejectedValue(
      Object.assign(new Error('not found'), { status: 404 })
    )
    renderCards([request])
    const publish = await screen.findByRole('button', { name: '发布代码' })
    await waitFor(() => expect(publish).toBeDisabled())
    expect(screen.getByRole('button', { name: '取消操作' })).toBeDisabled()
    expect(api.confirm).not.toHaveBeenCalled()
  })

  it.each([
    {
      name: 'draft hash',
      value: snapshot('transform', {
        draft_code_hash: 'e'.repeat(64),
        draft_code: 'REPLACEMENT_DRAFT',
      }),
    },
    {
      name: 'capability',
      value: snapshot('transform', {}, { capability: 'text.other' }),
    },
    {
      name: 'node type',
      value: snapshot('transform', {}, { node_type: 'agent' }),
    },
    {
      name: 'deleted node',
      value: snapshot('transform', {}, {}, false),
    },
  ])(
    'marks $name stale and disables direct confirmation',
    async ({ value }) => {
      const user = userEvent.setup()
      const request = publishRequest()
      api.snapshot.mockResolvedValue(value)
      renderCards([request])
      const review = await openReview(user, request)
      expect(review.dialog).toHaveTextContent('发布建议已失效')
      expect(review.dialog).not.toHaveTextContent('REPLACEMENT_DRAFT')
      await user.click(
        within(review.dialog).getByRole('button', { name: '返回建议' })
      )
      await waitFor(() => expect(review.dialog).not.toBeInTheDocument())
      await waitFor(() => expect(review.trigger).toHaveFocus())
      const publish = within(cardFor(request) as HTMLElement).getByRole(
        'button',
        {
          name: '发布代码',
        }
      )
      await waitFor(() => expect(publish).toBeDisabled())
      expect(cardFor(request)).toHaveTextContent('不能直接发布')
      expect(cardFor(request)).not.toHaveTextContent('不能直接保存')
      expect(api.confirm).not.toHaveBeenCalled()
    }
  )

  it('disables the old suggestion after confirm returns 409', async () => {
    const user = userEvent.setup()
    const request = publishRequest()
    api.confirm.mockRejectedValue(
      Object.assign(new Error('draft changed'), { status: 409 })
    )
    renderCards([request])
    const trigger = await screen.findByRole('button', { name: '发布代码' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', {
        name: '发布代码',
      })
    )
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /内容或操作状态刚有更新/
    )
    await waitFor(() => expect(trigger).toBeDisabled())
    expect(cardFor(request)).toHaveTextContent('不能直接发布')
    expect(api.confirm).toHaveBeenCalledTimes(1)
  })

  it('recovers a publish lease after the confirming BFF request is reread', async () => {
    const user = userEvent.setup()
    const request = publishRequest()
    const attemptedKeys: string[] = []
    let leaseExpired = false
    api.confirm.mockImplementation((attempt, key) => {
      attemptedKeys.push(key)
      if (attemptedKeys.length === 1) {
        register({
          ...attempt,
          status: 'confirming',
          version: attempt.version + 1,
          confirmation_key: key,
        })
        return Promise.reject(
          Object.assign(new Error('lease still active'), { status: 409 })
        )
      }
      expect(leaseExpired).toBe(true)
      const confirmed = {
        ...attempt,
        status: 'confirmed' as const,
        version: attempt.version + 1,
        confirmation_key: key,
        confirmed_by: 'user-1',
        result: {
          node_key: attempt.action.node_key,
          node_code_version: 4,
          node_code_hash: attempt.action.expected_draft_hash,
        },
      }
      register(confirmed)
      return Promise.resolve({ request: confirmed })
    })
    renderCards([request])
    const trigger = await screen.findByRole('button', { name: '发布代码' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', {
        name: '发布代码',
      })
    )

    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    await waitFor(() => expect(api.snapshot).toHaveBeenCalledTimes(1))
    const retry = await screen.findByRole('button', { name: '继续执行' })
    await waitFor(() => expect(retry).toBeEnabled())
    await user.click(screen.getByRole('button', { name: '重新读取' }))
    await waitFor(() => expect(retry).toBeEnabled())
    leaseExpired = true
    await user.click(retry)
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '继续执行' }))

    expect(await screen.findByText('已发布')).toBeInTheDocument()
    expect(attemptedKeys).toHaveLength(2)
    expect(attemptedKeys[1]).toBe(attemptedKeys[0])
    expect(api.confirm.mock.calls[1][0].status).toBe('confirming')
    expect(api.confirm.mock.calls[1][0].version).toBe(2)
  })

  it('replays a committed acceptance after resolution failure without a second publish', async () => {
    const user = userEvent.setup()
    const request = publishRequest()
    const attemptedKeys: string[] = []
    let leaseExpired = false
    const acceptance = {
      node_key: 'transform',
      node_code_version: 4,
      node_code_hash: EXPECTED_HASH,
    }
    api.confirm.mockImplementation((attempt, key) => {
      attemptedKeys.push(key)
      if (attemptedKeys.length === 1) {
        register({
          ...attempt,
          status: 'confirming',
          version: attempt.version + 1,
          confirmation_key: key,
          result: acceptance,
        })
        return Promise.reject(
          Object.assign(new Error('resolve failed after acceptance'), {
            status: 409,
          })
        )
      }
      expect(leaseExpired).toBe(true)
      const confirmed = {
        ...attempt,
        status: 'confirmed' as const,
        version: attempt.version + 1,
        confirmation_key: key,
        confirmed_by: 'user-1',
        result: acceptance,
      }
      register(confirmed)
      return Promise.resolve({ request: confirmed })
    })
    api.snapshot.mockResolvedValue(
      snapshot('transform', {
        code: 'THIRD_PARTY_CURRENT_CODE',
        version: 99,
        code_hash: 'f'.repeat(64),
        has_draft: false,
        draft_code: null,
        draft_code_hash: null,
        draft_version: null,
      })
    )
    renderCards([request])
    const trigger = await screen.findByRole('button', { name: '发布代码' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', {
        name: '发布代码',
      })
    )
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    await waitFor(() => expect(api.snapshot).toHaveBeenCalledTimes(1))
    const retry = await screen.findByRole('button', { name: '继续执行' })
    await waitFor(() => expect(retry).toBeEnabled())
    leaseExpired = true
    await user.click(retry)
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '继续执行' }))

    expect(await screen.findByText('已发布')).toBeInTheDocument()
    expect(cardFor(request)).toHaveTextContent('v4')
    expect(cardFor(request)).not.toHaveTextContent('v99')
    expect(attemptedKeys).toHaveLength(2)
    expect(attemptedKeys[1]).toBe(attemptedKeys[0])
    expect(api.confirm).toHaveBeenCalledTimes(2)
    expect(cardFor(request)).not.toHaveTextContent('不能直接发布')
  })

  it.each([
    'payload',
    'draft',
    'capability',
    'node_type',
    'deleted',
    'consumed',
  ] as const)(
    'rejects publish lease recovery when %s changes',
    async (change) => {
      const user = userEvent.setup()
      const request = publishRequest()
      rejectFirstConfirmWithLease()
      renderCards([request])
      const trigger = await screen.findByRole('button', { name: '发布代码' })
      await waitFor(() => expect(trigger).toBeEnabled())
      await user.click(trigger)
      await user.click(
        within(screen.getByRole('dialog')).getByRole('button', {
          name: '发布代码',
        })
      )
      await waitFor(() =>
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      )
      await waitFor(() => expect(api.snapshot).toHaveBeenCalledTimes(1))
      const retry = await screen.findByRole('button', { name: '继续执行' })
      await waitFor(() => expect(retry).toBeEnabled())

      const current = requests.get(request.id)!
      if (change === 'payload') {
        register({ ...current, payload_hash: 'b'.repeat(64) })
      } else if (change === 'draft') {
        api.snapshot.mockResolvedValue(
          snapshot('transform', {
            draft_code_hash: 'e'.repeat(64),
            draft_code: 'REPLACEMENT_DRAFT',
          })
        )
      } else if (change === 'capability') {
        api.snapshot.mockResolvedValue(
          snapshot('transform', {}, { capability: 'text.other' })
        )
      } else if (change === 'node_type') {
        api.snapshot.mockResolvedValue(
          snapshot('transform', {}, { node_type: 'agent' })
        )
      } else if (change === 'consumed') {
        register({ ...current, result: null })
        api.snapshot.mockResolvedValue(
          snapshot('transform', {
            code: 'THIRD_PARTY_WITHOUT_ACCEPTANCE',
            version: 99,
            code_hash: 'f'.repeat(64),
            has_draft: false,
            draft_code: null,
            draft_code_hash: null,
            draft_version: null,
          })
        )
      } else {
        api.snapshot.mockResolvedValue(snapshot('transform', {}, {}, false))
      }
      await user.click(retry)

      await waitFor(() => expect(retry).toBeDisabled())
      expect(cardFor(request)).toHaveTextContent('不能直接发布')
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(api.confirm).toHaveBeenCalledTimes(1)
      expect(api.snapshot).toHaveBeenCalledTimes(change === 'payload' ? 1 : 2)
    }
  )

  it.each(['viewer', 'revoked'] as const)(
    'blocks a recovered publish lease after access becomes %s',
    async (accessChange) => {
      const user = userEvent.setup()
      const request = publishRequest()
      rejectFirstConfirmWithLease()
      renderCards([request])
      const trigger = await screen.findByRole('button', { name: '发布代码' })
      await waitFor(() => expect(trigger).toBeEnabled())
      await user.click(trigger)
      await user.click(
        within(screen.getByRole('dialog')).getByRole('button', {
          name: '发布代码',
        })
      )
      await waitFor(() =>
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      )
      await waitFor(() => expect(api.snapshot).toHaveBeenCalledTimes(1))
      const retry = await screen.findByRole('button', { name: '继续执行' })
      await waitFor(() => expect(retry).toBeEnabled())

      if (accessChange === 'revoked') {
        register({
          ...requests.get(request.id)!,
          result: {
            node_key: 'transform',
            node_code_version: 4,
            node_code_hash: EXPECTED_HASH,
          },
        })
        api.snapshot.mockResolvedValue(
          snapshot('transform', {
            code: 'THIRD_PARTY_CURRENT_CODE',
            version: 99,
            code_hash: 'f'.repeat(64),
            has_draft: false,
            draft_code: null,
            draft_code_hash: null,
            draft_version: null,
          })
        )
      }
      if (accessChange === 'viewer') {
        role = 'viewer'
      } else {
        api.accessible.mockResolvedValue({
          home_workspace_id: 'home',
          workspaces: [STUDIO_WORKSPACES.workspaces[0]],
        })
      }
      await user.click(retry)

      await waitFor(() => expect(retry).toBeDisabled())
      expect(cardFor(request)).toHaveTextContent(
        accessChange === 'viewer' ? '仅可查看' : '无法访问'
      )
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(api.confirm).toHaveBeenCalledTimes(1)
    }
  )

  it('restores the original acceptance version without fabricating a historical diff', async () => {
    const user = userEvent.setup()
    const request = publishRequest('transform', {
      status: 'confirmed',
      version: 2,
      result: {
        node_key: 'transform',
        node_code_version: 4,
        node_code_hash: EXPECTED_HASH,
      },
    })
    api.snapshot.mockResolvedValue(
      snapshot('transform', {
        code: 'THIRD_PARTY_CURRENT_CODE',
        version: 99,
        code_hash: 'f'.repeat(64),
        has_draft: false,
        draft_code: null,
        draft_code_hash: null,
        draft_version: null,
      })
    )
    renderCards([request])
    const card = await screen.findByRole('article', {
      name: '发布节点「transform」的代码',
    })
    await waitFor(() =>
      expect(card).toHaveAttribute('data-request-status', 'confirmed')
    )
    expect(card).toHaveTextContent('v4')
    expect(card).toHaveTextContent(EXPECTED_HASH)
    expect(card).not.toHaveTextContent('v99')
    expect(within(card).queryByRole('button', { name: '发布代码' })).toBeNull()
    const review = await openReview(user, request)
    expect(review.dialog).toHaveTextContent('transform v4')
    expect(review.dialog).toHaveTextContent('历史发布前代码不可重建')
    expect(review.dialog).not.toHaveTextContent('THIRD_PARTY_CURRENT_CODE')
    expect(review.dialog).not.toHaveTextContent('v99')
  })

  it.each([
    ['confirming', '正在执行'],
    ['cancelled', '已取消'],
    ['expired', '已过期'],
  ] as const)('renders the %s publish state', (status, label) => {
    const request = publishRequest('transform', {
      status,
      confirmation_key: status === 'confirming' ? 'accepted-key' : null,
    })
    renderCards([request])
    expect(screen.getByText(label)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '发布代码' })).toBeNull()
  })

  it('keeps multiple long-node cards in conversation order with independent actions', async () => {
    const first = publishRequest(`first-${'long-node-'.repeat(12)}`)
    const second = publishRequest('second')
    renderCards([first, second])
    const articles = await screen.findAllByRole('article')
    expect(articles).toHaveLength(2)
    expect(articles[0]).toHaveAttribute('data-request-id', first.id)
    expect(articles[1]).toHaveAttribute('data-request-id', second.id)
    expect(
      articles[0].compareDocumentPosition(articles[1]) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
    expect(articles[0]).not.toBe(articles[1])
    expect(
      within(articles[0]).getByRole('button', { name: '发布代码' })
    ).toBeInTheDocument()
    expect(
      within(articles[1]).getByRole('button', { name: '发布代码' })
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /全部发布|一键发布/ })
    ).toBeNull()
  })
})
