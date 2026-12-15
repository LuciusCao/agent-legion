import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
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
import { useWorkflowDraftQuery } from '../shared/useWorkflowDraftQuery'
import { WorkflowSkillPreviewPanel } from '../inspector/WorkflowSkillPreviewPanel'
import { SharedMaterialFileContentDialog } from '../shared/WorkflowStudioSharedMaterialsFileDialog'
import { actionKindLabel } from './studioAgentActionRequests'
import { useSettingStore } from '../../../stores/settingStore'

const api = vi.hoisted(() => ({
  accessible: vi.fn(),
  request: vi.fn(),
  confirm: vi.fn(),
  workflow: vi.fn(),
  skill: vi.fn(),
  sharedFile: vi.fn(),
}))

vi.mock('../../../api/studioAgentWorkspace', async (importOriginal) => ({
  ...(await importOriginal()),
  fetchStudioAccessibleWorkspaces: api.accessible,
  fetchStudioActionRequest: api.request,
  confirmStudioActionRequest: api.confirm,
}))

vi.mock('../../../api', async (importOriginal) => ({
  ...(await importOriginal<object>()),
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

function renderConfirmation(
  action: StudioAuthoringAction,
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
