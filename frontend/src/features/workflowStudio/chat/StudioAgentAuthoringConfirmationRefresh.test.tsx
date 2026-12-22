import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { QueryClient } from '@tanstack/react-query'
import {
  act,
  cleanup,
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
import type { StudioAuthoringAction } from './studioAgentAuthoringChanges'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { useWorkflowDraftQuery } from '../shared/useWorkflowDraftQuery'
import { WorkflowSkillPreviewPanel } from '../inspector/WorkflowSkillPreviewPanel'
import { SharedMaterialFileContentDialog } from '../shared/WorkflowStudioSharedMaterialsFileDialog'
import { WorkflowNodeCodeSection } from '../code-editor/WorkflowNodeCodeSection'
import { actionKindLabel } from './studioAgentActionRequests'
import { completeStudioActionConfirmation } from './studioActionConfirmationRecovery'
import {
  notifyStudioNodeCodeDraftSaved,
  STUDIO_NODE_CODE_DRAFT_SAVED_EVENT,
} from './studioNodeCodeEvents'
import type { WorkflowNodeRecord } from '../../../types'
import { useSettingStore } from '../../../stores/settingStore'

const api = vi.hoisted(() => ({
  accessible: vi.fn(),
  request: vi.fn(),
  confirm: vi.fn(),
  workflow: vi.fn(),
  skill: vi.fn(),
  sharedFile: vi.fn(),
  nodeCode: vi.fn(),
}))

vi.mock('../../../api/studioAgentWorkspace', async (importOriginal) => ({
  ...(await importOriginal()),
  fetchStudioAccessibleWorkspaces: api.accessible,
  fetchStudioActionRequest: api.request,
  confirmStudioActionRequest: api.confirm,
}))

vi.mock('../../../api', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  api: api.nodeCode,
  fetchWorkflowDraft: api.workflow,
  getWorkspaceSharedMaterialFile: api.sharedFile,
}))

vi.mock('../../../api/agentCatalogApi', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  getSkillDetail: api.skill,
}))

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

function WorkflowEditor() {
  const query = useWorkflowDraftQuery('target')
  return (
    <output aria-label="Workflow 编辑器草稿">
      {query.data?.definition_yaml ?? '正在读取'}
    </output>
  )
}

const CODE_NODE: WorkflowNodeRecord = {
  key: 'transform',
  label: '内容转换',
  capability: 'transform',
  node_type: 'code',
  after: [],
  inputs: [],
  outputs: [],
}

function codeResponse(name: string, hash: string, draftVersion: number) {
  const code = `def ${name}():\n    return '${name}'\n`
  return {
    origin: 'custom',
    code,
    version: 3,
    has_draft: true,
    draft_code: code,
    draft_version: draftVersion,
    draft_code_hash: hash,
    max_code_bytes: 131072,
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

const CODE_ACTION: StudioAuthoringAction = {
  kind: 'node_code_draft_save',
  node_key: 'transform',
  code: "def new_transform():\n    return 'new_transform'\n",
  expected_draft_hash: 'a'.repeat(64),
}

function renderConfirmation(
  action: StudioActionRequest['action'],
  consumer: React.ReactNode,
  label = '保存草稿'
) {
  const request = makeStudioActionRequest({}, action)
  api.request.mockResolvedValue({ request })
  const user = userEvent.setup()
  return {
    confirm: async () => {
      const card = screen.getByRole('article', { hidden: true })
      const trigger = await within(card).findByRole('button', {
        name: label,
        hidden: true,
      })
      await waitFor(() => expect(trigger).toBeEnabled())
      await user.click(trigger)
      const dialog = await screen.findByRole('dialog', {
        name: actionKindLabel(request),
      })
      await act(async () => {
        fireEvent.click(within(dialog).getByRole('button', { name: label }))
      })
      await waitFor(() =>
        expect(card).toHaveAttribute('data-request-status', 'confirmed')
      )
      await waitFor(() =>
        expect(
          screen.queryByRole('dialog', { name: actionKindLabel(request) })
        ).not.toBeInTheDocument()
      )
    },
    view: render(
      <TestQueryProvider>
        <StudioWorkspaceAccessProvider workspaceId="home">
          <StudioAgentActionRequestCard
            initialRequest={request}
            homeWorkspaceId="home"
            sessionId="session-ended"
          />
          {consumer}
        </StudioWorkspaceAccessProvider>
      </TestQueryProvider>
    ),
  }
}

describe('target-authoring confirmation refreshes real consumers after turn end', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    installConfirmationGlobals()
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
    useSettingStore.setState({ workspaceId: 'target' })
  })

  afterEach(() => {
    cleanup()
    useSettingStore.setState({ workspaceId: undefined })
  })

  it.each(['workflow_draft_save', 'node_prompt_save'] as const)(
    'rereads the Workflow editor when %s is confirmed after the turn',
    async (kind) => {
      let editorContent = '旧编辑器内容'
      api.workflow.mockImplementation(() =>
        Promise.resolve({ definition_yaml: editorContent, generation: 1 })
      )
      const action: StudioAuthoringAction =
        kind === 'workflow_draft_save'
          ? {
              kind,
              definition_yaml: 'key: flow\nnodes: {}\nedges: []\n',
              expected_base_generation: 1,
            }
          : {
              kind,
              node_key: 'review',
              prompt: 'new prompt',
              expected_base_generation: 1,
            }
      const { confirm } = renderConfirmation(action, <WorkflowEditor />)
      expect(await screen.findByText('旧编辑器内容')).toBeInTheDocument()
      expect(api.workflow).toHaveBeenCalledTimes(1)

      editorContent = 'Agent 回合结束后确认的新内容'
      await confirm()

      expect(
        await screen.findByText('Agent 回合结束后确认的新内容')
      ).toBeInTheDocument()
      expect(api.workflow).toHaveBeenCalledTimes(2)
    }
  )

  it('rereads the actual Skill preview query for the changed target', async () => {
    let content = '# 旧 Skill 内容\n'
    api.skill.mockImplementation(() =>
      Promise.resolve({
        key: 'target/review',
        ref: 'latest',
        commit: 'c'.repeat(40),
        available: true,
        tags: ['v1'],
        files: [
          {
            path: 'SKILL.md',
            size: content.length,
            content,
            truncated: false,
          },
        ],
      })
    )
    const { confirm } = renderConfirmation(
      {
        kind: 'skill_version_save',
        skill_key: 'target/review',
        files: [{ path: 'SKILL.md', content: '# 新 Skill 内容\n' }],
        new_tag: 'v2',
        message: 'new version',
        expected_head: 'c'.repeat(40),
      },
      <WorkflowSkillPreviewPanel skillKey="target/review" />,
      '保存本地版本'
    )
    expect(await screen.findByText(/# 旧 Skill 内容/)).toBeInTheDocument()
    expect(api.skill).toHaveBeenCalledTimes(1)

    content = '# 新 Skill 内容\n'
    await confirm()

    expect(await screen.findByText(/# 新 Skill 内容/)).toBeInTheDocument()
    expect(api.skill).toHaveBeenCalledTimes(2)
    expect(api.skill).toHaveBeenLastCalledWith(
      'target/review',
      'target',
      undefined
    )
  })

  it('reloads the real code consumer, drops stale reads and publishes the new hash', async () => {
    const initial = codeResponse('old_transform', 'a'.repeat(64), 4)
    const intermediate = codeResponse(
      'intermediate_transform',
      'd'.repeat(64),
      7
    )
    const latest = codeResponse('new_transform', 'b'.repeat(64), 6)
    const pendingIntermediate = deferred<typeof intermediate>()
    const pendingLatest = deferred<typeof latest>()
    let reads = 0
    api.nodeCode.mockImplementation(
      (_url: string, init?: { method?: string }) => {
        if ((init?.method ?? 'GET') !== 'GET') return Promise.resolve({})
        reads += 1
        if (reads === 1) return Promise.resolve(initial)
        if (reads === 2) return pendingIntermediate.promise
        if (reads === 3) return pendingLatest.promise
        return Promise.resolve(latest)
      }
    )
    const { confirm } = renderConfirmation(
      CODE_ACTION,
      <WorkflowNodeCodeSection node={CODE_NODE} />
    )
    expect(await screen.findByText('def old_transform()')).toBeInTheDocument()
    expect(reads).toBe(1)
    notifyStudioNodeCodeDraftSaved('home', 'transform')
    notifyStudioNodeCodeDraftSaved('target', 'other')
    expect(reads).toBe(1)

    let eventDetail: unknown
    window.addEventListener(
      STUDIO_NODE_CODE_DRAFT_SAVED_EVENT,
      (event) => {
        eventDetail = (event as CustomEvent).detail
      },
      { once: true }
    )
    await confirm()
    await waitFor(() => expect(reads).toBe(2))
    expect(eventDetail).toEqual({ workspaceId: 'target', nodeKey: 'transform' })
    expect(JSON.stringify(eventDetail)).not.toContain('new_transform')

    notifyStudioNodeCodeDraftSaved('target', 'transform')
    await waitFor(() => expect(reads).toBe(3))
    await act(async () => {
      pendingLatest.resolve(latest)
    })
    expect(await screen.findByText('def new_transform()')).toBeInTheDocument()
    await act(async () => {
      pendingIntermediate.resolve(intermediate)
    })
    expect(screen.getByText('def new_transform()')).toBeInTheDocument()
    expect(screen.queryByText('def intermediate_transform()')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: '发布' }))
    const publishDialog = await screen.findByRole('dialog', {
      name: '发布节点代码',
    })
    expect(
      within(publishDialog).getByLabelText('待发布代码草稿')
    ).toHaveTextContent("return 'new_transform'")
    await act(async () => {
      fireEvent.click(
        within(publishDialog).getByRole('button', { name: '发布代码' })
      )
    })
    await waitFor(() => expect(publishDialog).not.toBeInTheDocument())
    const publish = api.nodeCode.mock.calls.find(
      ([url]) => url === '/api/workspaces/target/nodes/transform/code/publish'
    )
    expect(publish).toBeDefined()
    expect(JSON.parse(String(publish?.[1]?.body))).toEqual({
      expected_hash: 'b'.repeat(64),
    })
  })

  it('reloads only the confirmed publish node and removes its stale draft actions', async () => {
    const expectedHash = 'd'.repeat(64)
    const initial = codeResponse('agent_transform', expectedHash, 4)
    const published = {
      ...initial,
      version: 4,
      code_hash: expectedHash,
      has_draft: false,
      draft_code: null,
      draft_version: null,
      draft_code_hash: null,
    }
    const other = codeResponse('other_transform', 'e'.repeat(64), 5)
    const reads = { transform: 0, other: 0 }
    api.nodeCode.mockImplementation(
      (url: string, init?: { method?: string }) => {
        if ((init?.method ?? 'GET') !== 'GET') return Promise.resolve({})
        if (url === '/api/workspaces/target/nodes/transform/code') {
          reads.transform += 1
          return Promise.resolve(reads.transform === 1 ? initial : published)
        }
        if (url === '/api/workspaces/target/nodes/other/code') {
          reads.other += 1
          return Promise.resolve(other)
        }
        return Promise.reject(new Error(`Unexpected code read: ${url}`))
      }
    )
    const action: StudioActionRequest['action'] = {
      kind: 'node_code_publish',
      node_key: 'transform',
      expected_draft_hash: expectedHash,
      expected_capability: 'transform',
    }
    api.confirm.mockImplementation((request, confirmationKey) =>
      Promise.resolve({
        request: {
          ...request,
          status: 'confirmed',
          version: request.version + 1,
          confirmation_key: confirmationKey,
          confirmed_by: 'user-1',
          result: {
            node_key: 'transform',
            node_code_version: 4,
            node_code_hash: expectedHash,
          },
        },
      })
    )
    const { confirm } = renderConfirmation(
      action,
      <>
        <WorkflowNodeCodeSection node={CODE_NODE} />
        <WorkflowNodeCodeSection node={{ ...CODE_NODE, key: 'other' }} />
      </>,
      '发布代码'
    )
    expect(await screen.findAllByText('自定义 v3')).toHaveLength(2)
    expect(screen.getAllByText('有未发布草稿')).toHaveLength(2)
    expect(screen.getAllByRole('button', { name: '发布' })).toHaveLength(2)
    let eventDetail: unknown
    window.addEventListener(
      STUDIO_NODE_CODE_DRAFT_SAVED_EVENT,
      (event) => {
        eventDetail = (event as CustomEvent).detail
      },
      { once: true }
    )

    await confirm()

    expect(await screen.findByText('自定义 v4')).toBeInTheDocument()
    expect(eventDetail).toEqual({ workspaceId: 'target', nodeKey: 'transform' })
    expect(reads).toEqual({ transform: 2, other: 1 })
    expect(screen.getAllByText('有未发布草稿')).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: '发布' })).toHaveLength(1)
    expect(screen.getByText('def other_transform()')).toBeInTheDocument()
    expect(
      api.nodeCode.mock.calls.filter(([url]) =>
        String(url).endsWith('/code/publish')
      )
    ).toHaveLength(0)
  })

  it('does not notify the code consumer when publish confirmation fails', async () => {
    const request = makeStudioActionRequest(
      {},
      {
        kind: 'node_code_publish',
        node_key: 'transform',
        expected_draft_hash: 'd'.repeat(64),
        expected_capability: 'transform',
      }
    )
    api.confirm.mockRejectedValue(new Error('claim failed'))
    const listener = vi.fn()
    window.addEventListener(STUDIO_NODE_CODE_DRAFT_SAVED_EVENT, listener)
    try {
      await expect(
        completeStudioActionConfirmation(
          request,
          'confirmation-key',
          new QueryClient(),
          ['studio-action-request', request.id],
          'session-ended'
        )
      ).rejects.toThrow('claim failed')
      expect(listener).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener(STUDIO_NODE_CODE_DRAFT_SAVED_EVENT, listener)
    }
  })

  it('preserves unsaved code while blocking a stale edit from saving', async () => {
    api.nodeCode
      .mockResolvedValueOnce(codeResponse('old_transform', 'a'.repeat(64), 4))
      .mockResolvedValue(codeResponse('new_transform', 'b'.repeat(64), 5))
    const { confirm } = renderConfirmation(
      CODE_ACTION,
      <WorkflowNodeCodeSection node={CODE_NODE} />
    )
    expect(await screen.findByText('def old_transform()')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '编辑' }))
    const editor = screen.getByLabelText('节点代码内容')
    fireEvent.change(editor, { target: { value: '// 未保存输入\n' } })

    await confirm()

    expect(
      await screen.findByText(/当前输入尚未保存，不能直接覆盖/)
    ).toBeInTheDocument()
    expect(editor).toHaveValue('// 未保存输入\n')
    expect(editor).toBeEnabled()
    expect(screen.getByRole('button', { name: '保存草稿' })).toBeDisabled()
    expect(
      api.nodeCode.mock.calls.filter(
        ([, init]) =>
          (init as { method?: string } | undefined)?.method === 'PUT'
      )
    ).toHaveLength(0)

    fireEvent.click(screen.getByRole('button', { name: '取消' }))
    expect(await screen.findByText('def new_transform()')).toBeInTheDocument()
  })

  it('rereads an open shared-material file after confirmation', async () => {
    let content = '旧共享文件内容'
    api.sharedFile.mockImplementation(() =>
      Promise.resolve({
        path: 'references/current.md',
        size: content.length,
        content,
        truncated: false,
      })
    )
    const { confirm } = renderConfirmation(
      {
        kind: 'shared_materials_save',
        files: [{ path: 'references/current.md', content: '新共享文件内容' }],
        expected_snapshot_hash: 'd'.repeat(64),
        expected_snapshot_generation: 0,
      },
      <SharedMaterialFileContentDialog
        workspaceId="target"
        path="references/current.md"
        onClose={vi.fn()}
      />,
      '保存共享文件'
    )
    expect(await screen.findByText('旧共享文件内容')).toBeInTheDocument()
    expect(api.sharedFile).toHaveBeenCalledTimes(1)

    content = '新共享文件内容'
    await confirm()

    expect(await screen.findByText('新共享文件内容')).toBeInTheDocument()
    expect(api.sharedFile).toHaveBeenCalledTimes(2)
  })
})
