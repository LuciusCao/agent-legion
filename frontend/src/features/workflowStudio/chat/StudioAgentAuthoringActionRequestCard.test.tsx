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

const CASES: {
  action: StudioAuthoringAction
  title: string
  confirmation: string
  risk: string
}[] = [
  {
    action: {
      kind: 'workflow_draft_save',
      definition_yaml: WORKFLOW.replace('原提示词', 'Agent 建议提示词'),
      expected_base_generation: 7,
    },
    title: '保存 Workflow 草稿',
    confirmation: '保存草稿',
    risk: '覆盖目标现有的未发布 Workflow',
  },
  {
    action: {
      kind: 'node_code_draft_save',
      node_key: 'review',
      code: 'def run(ctx):\n    return "new"\n',
      expected_draft_hash: 'a'.repeat(64),
    },
    title: '保存节点代码草稿',
    confirmation: '保存草稿',
    risk: '已发布代码和运行任务不变',
  },
  {
    action: {
      kind: 'node_prompt_save',
      node_key: 'review',
      prompt: '新的自定义 Prompt',
      prompt_mode: 'overwrite',
      expected_base_generation: 7,
    },
    title: '保存节点 Prompt 草稿',
    confirmation: '保存草稿',
    risk: '仅使用自定义 Prompt',
  },
  {
    action: {
      kind: 'skill_version_save',
      skill_key: 'target/review',
      files: [{ path: 'SKILL.md', content: '# 新版本\n' }],
      new_tag: 'v2',
      message: '完善审核说明',
      expected_head: 'c'.repeat(40),
    },
    title: '保存 Skill 本地版本',
    confirmation: '保存本地版本',
    risk: '跟随最新版本的节点',
  },
  {
    action: {
      kind: 'shared_materials_save',
      files: [
        { path: 'map.json', content: '{"materials":[]}' },
        { path: 'references/new.md', content: '新参考' },
      ],
      expected_snapshot_hash: 'd'.repeat(64),
      expected_snapshot_generation: 2,
    },
    title: '保存共享参考文件',
    confirmation: '保存共享文件',
    risk: '未包含的现有文件会删除',
  },
]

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

function workflowSnapshot(generation = 7, latest = WORKFLOW) {
  return {
    kind: 'workflow_draft_save',
    draft: { definition_yaml: latest, generation },
    active: { state: 'empty', definition_yaml: null },
  }
}

type SkillAction = Extract<
  StudioAuthoringAction,
  { kind: 'skill_version_save' }
>

function skillSnapshot(action: SkillAction, syncedPaths: string[]) {
  return {
    kind: 'skill_version_save',
    skill: {
      key: action.skill_key,
      ref: 'latest',
      commit: action.expected_head,
      available: true,
      files: action.files.map((file) => ({
        path: file.path,
        size: file.content.length,
        content: `旧 ${file.path}\n`,
        truncated: false,
      })),
    },
    effective_files: [
      ...action.files,
      ...syncedPaths.map((path) => ({ path, content: `共享 ${path}\n` })),
    ],
    synced_paths: syncedPaths,
  }
}

describe('target-authoring action cards', () => {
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
    api.cancel.mockImplementation((request) =>
      Promise.resolve({
        request: {
          ...request,
          status: 'cancelled',
          version: request.version + 1,
        },
      })
    )
    api.snapshot.mockImplementation(() => Promise.resolve(workflowSnapshot()))
  })

  it.each(CASES)(
    'confirms one $title without exposing protocol fields or publishing',
    async ({ action, title, confirmation, risk }) => {
      const user = userEvent.setup()
      renderCard(action)
      const card = await screen.findByRole('article', { name: title })
      const trigger = within(card).getByRole('button', { name: confirmation })
      await waitFor(() => expect(trigger).toBeEnabled())
      expect(card).not.toHaveTextContent('a'.repeat(64))
      expect(card).not.toHaveTextContent(
        /payload_hash|expected_base|confirmation_key/
      )

      await user.click(trigger)
      const dialog = screen.getByRole('dialog')
      expect(
        within(dialog).getAllByText(new RegExp(risk)).length
      ).toBeGreaterThan(0)
      expect(within(dialog).getAllByText(/区域运营/).length).toBeGreaterThan(0)
      expect(dialog).not.toHaveTextContent(
        /request-1|payload_hash|expected_base|confirmation_key/
      )
      const confirm = within(dialog).getByRole('button', { name: confirmation })
      fireEvent.click(confirm)
      fireEvent.click(confirm)

      expect(api.confirm).toHaveBeenCalledTimes(1)
      expect(api.confirm.mock.calls[0][0].action).toEqual(action)
      expect(await screen.findByText('已保存')).toBeInTheDocument()
      expect(screen.getByText(/没有发布或运行/)).toBeInTheDocument()
      expect(
        screen.queryByRole('button', { name: /发布|运行|relock/ })
      ).toBeNull()
      expect(api.snapshot).not.toHaveBeenCalled()
    }
  )

  it('lets a viewer inspect real changes and restores focus without enabling writes', async () => {
    const user = userEvent.setup()
    api.accessible.mockResolvedValue({
      ...STUDIO_WORKSPACES,
      workspaces: [
        STUDIO_WORKSPACES.workspaces[0],
        {
          ...STUDIO_WORKSPACES.workspaces[1],
          effective_role: 'viewer' as const,
        },
      ],
    })
    renderCard(CASES[0].action)
    const trigger = await screen.findByRole('button', { name: '查看变更' })
    await waitFor(() => expect(trigger).toBeEnabled())
    expect(screen.getByRole('button', { name: '保存草稿' })).toBeDisabled()

    await user.click(trigger)
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('原提示词')
    expect(dialog).toHaveTextContent('Agent 建议提示词')
    expect(dialog).toHaveTextContent('覆盖当前未发布草稿')
    expect(
      within(dialog).queryByRole('button', { name: '保存草稿' })
    ).toBeNull()
    await user.click(within(dialog).getByRole('button', { name: '返回建议' }))
    await waitFor(() => expect(trigger).toHaveFocus())
  })

  it.each([
    { label: 'without', paths: [] as string[] },
    {
      label: 'with',
      paths: ['references/existing.md', 'scripts/new.py', 'references/same.md'],
    },
  ])(
    'keeps the real pending card and confirmation accurate $label shared sync',
    async ({ paths }) => {
      const user = userEvent.setup()
      const baseAction = CASES[3].action
      if (baseAction.kind !== 'skill_version_save')
        throw new Error('Expected the Skill case')
      const action = {
        ...baseAction,
        files: [
          { path: 'SKILL.md', content: '# 新说明\n' },
          { path: 'README.md', content: '# 新 README\n' },
          { path: 'assets/notes.txt', content: '新 assets\n' },
          { path: 'assets/new.txt', content: '新增 assets\n' },
        ],
      } satisfies SkillAction
      api.snapshot.mockResolvedValue(skillSnapshot(action, paths))
      renderCard(action)
      const card = await screen.findByRole('article', {
        name: '保存 Skill 本地版本',
      })
      expect(card).toHaveTextContent('Agent 显式建议')
      expect(card).toHaveTextContent('4 个文件')
      expect(card).not.toHaveTextContent('其余文件保留')

      const reviewButton = within(card).getByRole('button', {
        name: '查看变更',
      })
      await waitFor(() => expect(reviewButton).toBeEnabled())
      await user.click(reviewButton)
      const review = await screen.findByRole('dialog')
      await within(review).findByLabelText('SKILL.md变更')
      if (paths.length > 0) {
        expect(review).toHaveTextContent('共享映射自动同步 3 个路径')
      } else {
        expect(review).not.toHaveTextContent('共享映射自动同步')
      }
      await user.click(within(review).getByRole('button', { name: '返回建议' }))
      await waitFor(() => expect(review).not.toBeInTheDocument())
      await waitFor(() => expect(reviewButton).toHaveFocus())

      const saveButton = within(card).getByRole('button', {
        name: '保存本地版本',
      })
      await waitFor(() => expect(saveButton).toBeEnabled())
      await user.click(saveButton)
      const confirmation = await screen.findByRole('dialog')
      if (paths.length > 0) {
        await waitFor(() =>
          expect(confirmation).toHaveTextContent('共享映射自动同步 3 个路径')
        )
        expect(confirmation).toHaveTextContent(
          '保存时会重新读取并校验权威共享源'
        )
      } else {
        expect(confirmation).not.toHaveTextContent('共享映射自动同步')
        expect(confirmation).not.toHaveTextContent('权威共享源')
      }
      expect(confirmation).not.toHaveTextContent('本次修改')
      expect(confirmation).not.toHaveTextContent('其余文件保留')
    }
  )

  it('clears a retained sync note on refetch failure and restores it on success', async () => {
    const user = userEvent.setup()
    const baseAction = CASES[3].action
    if (baseAction.kind !== 'skill_version_save')
      throw new Error('Expected the Skill case')
    const action = {
      ...baseAction,
      files: [
        { path: 'SKILL.md', content: '# 新说明\n' },
        { path: 'README.md', content: '# 新 README\n' },
        { path: 'assets/notes.txt', content: '新 assets\n' },
        { path: 'assets/new.txt', content: '新增 assets\n' },
      ],
    } satisfies SkillAction
    const snapshot = skillSnapshot(action, [
      'references/existing.md',
      'scripts/new.py',
      'references/same.md',
    ])
    api.snapshot
      .mockResolvedValueOnce(snapshot)
      .mockRejectedValueOnce(
        Object.assign(new Error('shared source read failed'), { status: 422 })
      )
      .mockResolvedValue(snapshot)
    renderCard(action)
    const card = await screen.findByRole('article', {
      name: '保存 Skill 本地版本',
    })
    const reviewButton = within(card).getByRole('button', { name: '查看变更' })

    async function openReview() {
      await waitFor(() => expect(reviewButton).toBeEnabled())
      await user.click(reviewButton)
      return screen.findByRole('dialog')
    }

    async function closeReview(review: HTMLElement) {
      await user.click(within(review).getByRole('button', { name: '返回建议' }))
      await waitFor(() => expect(review).not.toBeInTheDocument())
      await waitFor(() => expect(reviewButton).toHaveFocus())
    }

    async function openConfirmation() {
      const saveButton = within(card).getByRole('button', {
        name: '保存本地版本',
      })
      await waitFor(() => expect(saveButton).toBeEnabled())
      await user.click(saveButton)
      return screen.findByRole('dialog')
    }

    let review = await openReview()
    await within(review).findByLabelText('SKILL.md变更')
    expect(review).toHaveTextContent('共享映射自动同步 3 个路径')
    await user.click(within(review).getByRole('button', { name: '重新读取' }))
    expect(await within(review).findByRole('alert')).toHaveTextContent(
      'shared source read failed'
    )
    expect(within(review).getByLabelText('SKILL.md变更')).toBeInTheDocument()
    await closeReview(review)

    let confirmation = await openConfirmation()
    expect(confirmation).not.toHaveTextContent('共享映射自动同步')
    expect(confirmation).not.toHaveTextContent('权威共享源')
    await user.click(within(confirmation).getByRole('button', { name: '取消' }))
    await waitFor(() => expect(confirmation).not.toBeInTheDocument())

    review = await openReview()
    const reload = within(review).getByRole('button', { name: '重新读取' })
    await waitFor(() => expect(reload).toBeEnabled())
    await user.click(reload)
    await waitFor(() =>
      expect(review).toHaveTextContent('共享映射自动同步 3 个路径')
    )
    await closeReview(review)
    confirmation = await openConfirmation()
    expect(confirmation).toHaveTextContent('共享映射自动同步 3 个路径')
    expect(confirmation).toHaveTextContent('保存时会重新读取并校验权威共享源')
  })

  it.each(['identity', 'version', 'payload'] as const)(
    'does not retry a confirming 409 after %s changes',
    async (change) => {
      const user = userEvent.setup()
      const action = CASES[0].action
      let current = makeStudioActionRequest({}, action)
      api.confirm.mockImplementationOnce((request, key) => {
        current = makeStudioActionRequest(
          {
            status: 'confirming',
            version:
              change === 'version' ? request.version + 2 : request.version + 1,
            confirmation_key:
              change === 'identity' ? 'different-accepted-key' : key,
            payload_hash:
              change === 'payload' ? 'b'.repeat(64) : request.payload_hash,
          },
          action
        )
        return Promise.reject(
          Object.assign(new Error('lease still active'), { status: 409 })
        )
      })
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

      expect(await screen.findByRole('alert')).toHaveTextContent(
        /内容或操作状态刚有更新/
      )
      const retry = await screen.findByRole('button', { name: '继续执行' })
      await waitFor(() => expect(api.request).toHaveBeenCalledTimes(2))
      await waitFor(() => expect(retry).toBeDisabled())
      await user.click(retry)
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(api.confirm).toHaveBeenCalledTimes(1)
    }
  )

  it('retries an unchanged confirming lease with the same accepted identity', async () => {
    const user = userEvent.setup()
    const action = CASES[0].action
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

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /内容或操作状态刚有更新/
    )
    const retry = await screen.findByRole('button', { name: '继续执行' })
    await waitFor(() => expect(retry).toBeEnabled())
    expect(api.snapshot).toHaveBeenCalled()
    await user.click(retry)
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', {
        name: '继续执行',
      })
    )

    expect(await screen.findByText('已保存')).toBeInTheDocument()
    expect(attemptedKeys).toHaveLength(2)
    expect(attemptedKeys[1]).toBe(attemptedKeys[0])
    expect(api.confirm.mock.calls[1][0].status).toBe('confirming')
    expect(api.confirm.mock.calls[1][0].version).toBe(2)
  })

  it('shows the latest content after 409 and refuses to reuse the old suggestion', async () => {
    const user = userEvent.setup()
    api.confirm.mockRejectedValue(
      Object.assign(new Error('conflict'), { status: 409 })
    )
    api.snapshot.mockImplementation(() =>
      Promise.resolve(
        workflowSnapshot(8, WORKFLOW.replace('原提示词', '他人刚更新的提示词'))
      )
    )
    renderCard(CASES[0].action)
    const trigger = await screen.findByRole('button', { name: '保存草稿' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(trigger)
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', {
        name: '保存草稿',
      })
    )

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /内容或操作状态刚有更新/
    )
    await waitFor(() => expect(trigger).toBeDisabled())
    expect(screen.getByText(/这份建议不能直接保存/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '取消操作' })).toBeEnabled()

    await user.click(screen.getByRole('button', { name: '查看变更' }))
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('他人刚更新的提示词')
    expect(dialog).toHaveTextContent('Agent 建议提示词')
    expect(dialog).toHaveTextContent('目标内容已更新')
    expect(dialog).not.toHaveTextContent(
      /expected_base_generation|payload_hash/
    )
  })

  it('cancels a pending authoring action once despite double click', async () => {
    let finish: (() => void) | undefined
    api.cancel.mockImplementation(
      (request) =>
        new Promise((resolve) => {
          finish = () =>
            resolve({
              request: {
                ...request,
                status: 'cancelled',
                version: request.version + 1,
              },
            })
        })
    )
    renderCard(CASES[1].action)
    const cancel = await screen.findByRole('button', { name: '取消操作' })
    await waitFor(() => expect(cancel).toBeEnabled())
    fireEvent.click(cancel)
    fireEvent.click(cancel)
    expect(api.cancel).toHaveBeenCalledTimes(1)

    await act(async () => finish?.())
    expect(await screen.findByText('已取消')).toBeInTheDocument()
    expect(api.cancel).toHaveBeenCalledTimes(1)
  })

  it('uses the refreshed request version for a later confirmation', async () => {
    const user = userEvent.setup()
    const action = CASES[1].action
    const current = makeStudioActionRequest({ version: 4 }, action)
    api.request.mockResolvedValue({ request: current })
    render(
      <TestQueryProvider>
        <StudioWorkspaceAccessProvider workspaceId="home">
          <StudioAgentActionRequestCard
            initialRequest={makeStudioActionRequest({}, action)}
            homeWorkspaceId="home"
            sessionId="session-a"
          />
        </StudioWorkspaceAccessProvider>
      </TestQueryProvider>
    )
    const refresh = await screen.findByRole('button', { name: '重新读取' })
    const trigger = screen.getByRole('button', { name: '保存草稿' })
    await waitFor(() => expect(trigger).toBeEnabled())
    await user.click(refresh)
    await waitFor(() => expect(api.request).toHaveBeenCalledTimes(2))
    await user.click(trigger)
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', {
        name: '保存草稿',
      })
    )

    expect(api.confirm.mock.calls[0][0].version).toBe(4)
  })
})
