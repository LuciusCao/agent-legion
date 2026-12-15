import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StudioAgentActionRequestCard } from './StudioAgentActionRequestCard'
import { StudioWorkspaceAccessProvider } from './studioWorkspaceAccess'
import { TestQueryProvider } from '../../../testing/testQueryClient'
import {
  makeStudioActionRequest,
  STUDIO_WORKSPACES,
} from '../../../testing/studioAgentWorkspaceFixtures'
import type { StudioAuthoringAction } from './studioAgentAuthoringChanges'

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

const WORKFLOW = `schema_version: 2
key: demo
label: Demo
nodes:
  review:
    type: agent
    label: 审核
    execution:
      runtime: velites
      prompt: 原提示词
edges: []
`

const ACTION = {
  kind: 'workflow_draft_save',
  definition_yaml: WORKFLOW.replace('原提示词', 'Agent 建议提示词'),
  expected_base_generation: 7,
} satisfies StudioAuthoringAction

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

function renderCard(action: StudioAuthoringAction) {
  const request = makeStudioActionRequest({}, action)
  api.request.mockImplementation(() => Promise.resolve({ request }))
  return render(
    <TestQueryProvider>
      <StudioWorkspaceAccessProvider workspaceId="home">
        <StudioAgentActionRequestCard
          initialRequest={request}
          homeWorkspaceId="home"
          sessionId="session-a"
        />
      </StudioWorkspaceAccessProvider>
    </TestQueryProvider>
  )
}

function workflowSnapshot(generation = 7) {
  return {
    kind: 'workflow_draft_save',
    draft: { definition_yaml: WORKFLOW, generation },
    active: { state: 'empty', definition_yaml: null },
  }
}

describe('target-authoring lease recovery', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    installConfirmationGlobals()
    window.sessionStorage.clear()
    window.localStorage.clear()
    api.accessible.mockResolvedValue(STUDIO_WORKSPACES)
    api.confirm.mockImplementation((request, confirmationKey) =>
      Promise.resolve({
        request: {
          ...request,
          status: 'confirmed',
          version: request.version + 1,
          confirmation_key: confirmationKey,
          result: {},
        },
      })
    )
    api.snapshot.mockImplementation(() => Promise.resolve(workflowSnapshot()))
  })

  it('rechecks a transiently unknown lease on each explicit continue', async () => {
    const user = userEvent.setup()
    const action = ACTION
    let current = makeStudioActionRequest({}, action)
    const attemptedKeys: string[] = []
    api.confirm.mockImplementation((request, key) => {
      attemptedKeys.push(key)
      if (attemptedKeys.length === 1) {
        current = makeStudioActionRequest(
          {
            status: 'confirming',
            version: request.version + 1,
            confirmation_key: key,
          },
          action
        )
        return Promise.reject(
          Object.assign(new Error('lease still active'), { status: 409 })
        )
      }
      current = makeStudioActionRequest(
        {
          status: 'confirmed',
          version: request.version + 1,
          confirmation_key: key,
          confirmed_by: 'user-1',
          result: {},
        },
        action
      )
      return Promise.resolve({ request: current })
    })
    const previewError = Object.assign(
      new Error('preview temporarily unavailable'),
      { status: 500 }
    )
    api.snapshot
      .mockRejectedValueOnce(previewError)
      .mockRejectedValueOnce(previewError)
      .mockResolvedValue(workflowSnapshot())
    renderCard(action)
    api.request.mockImplementation(() => Promise.resolve({ request: current }))
    const trigger = await screen.findByRole('button', { name: '保存草稿' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', {
        name: '保存草稿',
      })
    )

    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    const retry = await screen.findByRole('button', { name: '继续执行' })
    await waitFor(() => expect(api.snapshot).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(retry).toBeEnabled())
    expect(screen.queryByText(/这份建议不能直接保存/)).not.toBeInTheDocument()
    expect(api.confirm).toHaveBeenCalledTimes(1)

    await user.click(retry)
    await waitFor(() => expect(api.snapshot).toHaveBeenCalledTimes(2))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'preview temporarily unavailable'
    )
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.queryByText(/这份建议不能直接保存/)).not.toBeInTheDocument()
    expect(api.confirm).toHaveBeenCalledTimes(1)

    await user.click(screen.getByRole('button', { name: '继续执行' }))
    const dialog = await screen.findByRole('dialog')
    await waitFor(() => expect(api.snapshot).toHaveBeenCalledTimes(3))
    expect(api.confirm).toHaveBeenCalledTimes(1)
    await user.click(within(dialog).getByRole('button', { name: '继续执行' }))

    expect(await screen.findByText('已保存')).toBeInTheDocument()
    expect(attemptedKeys).toHaveLength(2)
    expect(attemptedKeys[1]).toBe(attemptedKeys[0])
    expect(api.confirm.mock.calls[1][0].status).toBe('confirming')
    expect(api.confirm.mock.calls[1][0].version).toBe(2)
  })

  it.each(['identity', 'version', 'payload', 'content', 'terminal'] as const)(
    'rejects an explicit lease retry when %s changed during revalidation',
    async (change) => {
      const user = userEvent.setup()
      const action = ACTION
      let current = makeStudioActionRequest({}, action)
      let acceptedKey = ''
      api.confirm.mockImplementationOnce((request, key) => {
        acceptedKey = key
        current = makeStudioActionRequest(
          {
            status: 'confirming',
            version: request.version + 1,
            confirmation_key: key,
          },
          action
        )
        return Promise.reject(
          Object.assign(new Error('lease still active'), { status: 409 })
        )
      })
      api.snapshot.mockRejectedValueOnce(
        Object.assign(new Error('preview temporarily unavailable'), {
          status: 500,
        })
      )
      if (change === 'content') {
        api.snapshot.mockResolvedValueOnce(workflowSnapshot(8))
      }
      renderCard(action)
      api.request.mockImplementation(() =>
        Promise.resolve({ request: current })
      )
      const trigger = await screen.findByRole('button', { name: '保存草稿' })
      await waitFor(() => expect(trigger).toBeEnabled())
      await user.click(trigger)
      await user.click(
        within(screen.getByRole('dialog')).getByRole('button', {
          name: '保存草稿',
        })
      )
      await waitFor(() =>
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      )
      const retry = await screen.findByRole('button', { name: '继续执行' })
      await waitFor(() => expect(retry).toBeEnabled())
      await waitFor(() => expect(api.snapshot).toHaveBeenCalledTimes(1))

      if (change === 'identity') {
        current = { ...current, confirmation_key: 'replacement-key' }
      } else if (change === 'version') {
        current = { ...current, version: current.version + 1 }
      } else if (change === 'payload') {
        current = { ...current, payload_hash: 'b'.repeat(64) }
      } else if (change === 'terminal') {
        current = makeStudioActionRequest(
          {
            ...current,
            status: 'confirmed',
            confirmation_key: acceptedKey,
            confirmed_by: 'user-1',
            result: {},
          },
          action
        )
      }
      await user.click(retry)

      if (change === 'terminal') {
        expect(await screen.findByText('已保存')).toBeInTheDocument()
        expect(
          screen.queryByRole('button', { name: '继续执行' })
        ).not.toBeInTheDocument()
      } else {
        await waitFor(() =>
          expect(
            screen.getByRole('button', { name: '继续执行' })
          ).toBeDisabled()
        )
        expect(screen.getByText(/这份建议不能直接保存/)).toBeInTheDocument()
        if (change === 'content') {
          expect(api.snapshot).toHaveBeenCalledTimes(2)
        }
      }
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(api.confirm).toHaveBeenCalledTimes(1)
    }
  )

  it('rechecks access before opening a recovered lease dialog', async () => {
    const user = userEvent.setup()
    const action = ACTION
    let current = makeStudioActionRequest({}, action)
    api.confirm.mockImplementationOnce((request, key) => {
      current = makeStudioActionRequest(
        {
          status: 'confirming',
          version: request.version + 1,
          confirmation_key: key,
        },
        action
      )
      return Promise.reject(
        Object.assign(new Error('lease still active'), { status: 409 })
      )
    })
    api.snapshot
      .mockRejectedValueOnce(new Error('preview temporarily unavailable'))
      .mockResolvedValueOnce(workflowSnapshot())
    renderCard(action)
    api.request.mockImplementation(() => Promise.resolve({ request: current }))
    const trigger = await screen.findByRole('button', { name: '保存草稿' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', {
        name: '保存草稿',
      })
    )
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    const retry = await screen.findByRole('button', { name: '继续执行' })
    await waitFor(() => expect(retry).toBeEnabled())
    await waitFor(() => expect(api.snapshot).toHaveBeenCalledTimes(1))

    api.accessible.mockResolvedValue({
      ...STUDIO_WORKSPACES,
      workspaces: STUDIO_WORKSPACES.workspaces.map((workspace) =>
        workspace.id === 'target'
          ? { ...workspace, effective_role: 'viewer' as const }
          : workspace
      ),
    })
    await user.click(retry)

    expect(await screen.findByText(/仅可查看/)).toBeVisible()
    await waitFor(() => expect(api.snapshot).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('button', { name: '继续执行' })).toBeDisabled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(api.confirm).toHaveBeenCalledTimes(1)
  })
})
