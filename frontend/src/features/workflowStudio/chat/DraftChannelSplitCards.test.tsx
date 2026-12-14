import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { RuntimeConfigCard } from './RuntimeConfigCard'
import { WorkflowDraftCard } from './WorkflowDraftCard'
import { DraftMessageCards } from './DraftMessageCards'
import { MessageItem } from './StudioChatMessageItem'
import { runtimeCardSettlementKey } from './draftChannelSplit'
import { useRuntimeCardSettlementStore } from './runtimeCardSettlement'
import { AgentPublishRequestDialog } from '../shared/AgentPublishRequestDialog'
import { useAgentPublishNoticeStore } from '../shared/agentPublishNoticeStore'
import {
  makeStudioView,
  withStudioProviders,
} from '../shared/testStudioProviders'
import { TestQueryProvider } from '../../../testing/testQueryClient'
import { fetchWorkflowRuntimeVersions } from '../../../api'
import { useSettingStore } from '../../../stores/settingStore'
import type { ChatMessage, ToolCallView } from './studioChatMessages'
import type { MergedWorkflowDraft } from './studioChatDraftEvents'

const publishRequestMocks = vi.hoisted(() => ({
  pending: vi.fn(),
  confirm: vi.fn(),
  cancel: vi.fn(),
  fetchDraft: vi.fn(),
}))
vi.mock('../../../api/studioPublishRequestApi', () => ({
  fetchPendingPublishRequest: publishRequestMocks.pending,
  confirmPublishRequest: publishRequestMocks.confirm,
  cancelPublishRequest: publishRequestMocks.cancel,
}))
vi.mock('../../../api/workflowDraft', () => ({
  fetchWorkflowDraft: publishRequestMocks.fetchDraft,
}))
vi.mock('../../../api/workflowDraftCompare', () => ({
  compareWorkflowDraft: vi.fn(),
}))
vi.mock('../../../api', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  fetchWorkflowRuntimeVersions: vi.fn(),
}))
const mockVersions = vi.mocked(fetchWorkflowRuntimeVersions)

const ACTIVE_YAML = `key: ws1
nodes:
  write_script:
    type: agent
    label: 撰写脚本
    capability: write_script
    execution:
      runtime: velites
      model: gpt-5.1
`

// agent 建议：改 model（运行通道）+ 改 label（结构通道）。
const PROPOSAL_MIXED = `key: ws1
nodes:
  write_script:
    type: agent
    label: 撰写脚本（精修版）
    capability: write_script
    execution:
      runtime: velites
      model: gpt-5.2
`
const PROPOSAL_RUNTIME_ONLY = ACTIVE_YAML.replace(
  'model: gpt-5.1',
  'model: gpt-5.2'
)
const PROPOSAL_STRUCT_ONLY = ACTIVE_YAML.replace(
  'label: 撰写脚本',
  'label: 撰写脚本（精修版）'
)
const PENDING_REQUEST = {
  id: 'req-1',
  workspace_id: 'ws1',
  chat_session_id: 's1',
  status: 'pending',
  created_by: 'studio-agent:u1',
  result_revision_id: null,
  draft_hash: '9f8a'.repeat(16),
  created_at: '2026-09-03T10:00:00Z',
  expires_at: '2026-09-03T10:10:00Z',
  resolved_at: null,
  claimed_at: null,
}

function makeDraft(yaml: string): MergedWorkflowDraft {
  return {
    yaml,
    validated: true,
    compareMeta: null,
    draftHash: null,
    anchorToolCallId: null,
    anchorMessageId: null,
  }
}

function makeStudio(overrides: Record<string, unknown> = {}) {
  return {
    canPublish: true,
    createsRevision: true,
    publishing: false,
    validating: false,
    compareState: 'ready',
    compareErrors: null,
    compareSummary: null,
    originalYaml: ACTIVE_YAML,
    draftYaml: ACTIVE_YAML,
    definitionYaml: ACTIVE_YAML,
    draftSave: { status: 'saved', savedAt: null },
    flushDraftSave: vi.fn().mockResolvedValue({ ok: true, state: null }),
    markDraftPublished: vi.fn(),
    publishDraft: vi.fn(),
    reviewDialogOpen: false,
    closeReviewDialog: vi.fn(),
    runtimeChangedKeys: [],
    lastRuntimeSavedKeys: [],
    runtimeSaving: false,
    runtimeError: null,
    saveRuntimeConfig: vi.fn(() => Promise.resolve(true)),
    nodes: [{ key: 'write_script' }],
    focusNonce: 0,
    requestNodeFocus: vi.fn(),
    requestPublish: vi.fn(),
    setSelectedNodeKey: vi.fn(),
    viewMode: 'draft',
    ...overrides,
  }
}

/** 按 DraftMessageCards 的固定顺序渲染两张卡（运行配置卡在前）。 */
function renderBothCards(
  draft: MergedWorkflowDraft,
  studio: Record<string, unknown> | null,
  onApply = vi.fn(),
  includeAgentDialog = false
) {
  const cards = (
    <>
      <RuntimeConfigCard draft={draft} workspaceId="ws1" sessionId="s1" />
      <WorkflowDraftCard
        draft={draft}
        workspaceId="ws1"
        sessionId="s1"
        onApply={onApply}
      />
      {includeAgentDialog && <AgentPublishRequestDialog />}
    </>
  )
  return render(
    <TestQueryProvider>
      {studio ? withStudioProviders(studio, makeStudioView(), cards) : cards}
    </TestQueryProvider>
  )
}

function applyRuntimeCard() {
  fireEvent.click(screen.getByRole('button', { name: '应用并生效' }))
  fireEvent.click(screen.getByRole('button', { name: '保存并生效' }))
}

function renderPendingRuntimeRequest() {
  publishRequestMocks.pending.mockResolvedValue(PENDING_REQUEST)
  const studio = makeStudio({
    canPublish: false,
    createsRevision: false,
    runtimeChangedKeys: ['nodes.write_script.model'],
  })
  renderBothCards(makeDraft(PROPOSAL_RUNTIME_ONLY), studio, vi.fn(), true)
  return studio
}

async function openRuntimeReview() {
  const entry = await screen.findByRole('button', {
    name: '保存 Agent 运行配置',
  })
  expect(entry).toBeEnabled()
  expect(screen.queryByRole('dialog')).toBeNull()
  fireEvent.click(entry)
  await screen.findByRole('dialog', { name: '保存节点运行配置' })
}

describe('M65 拆卡：运行配置变更卡 / Workflow 草稿卡', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useSettingStore.setState({ workspaceId: 'ws1' })
    useRuntimeCardSettlementStore.setState({ settled: {} })
    useAgentPublishNoticeStore.setState({
      resolvedNotice: null,
      pendingRequestId: null,
      reviewRequestId: null,
      lastResolvedRequestId: null,
    })
    publishRequestMocks.pending.mockResolvedValue(null)
    publishRequestMocks.fetchDraft.mockResolvedValue({
      definition_yaml: PROPOSAL_RUNTIME_ONLY,
    })
    mockVersions.mockResolvedValue({
      versions: [
        {
          version: 3,
          created_at: '2026-10-22T04:05:05+00:00',
          changed_keys: ['nodes.write_script.model'],
          created_by: 'user:test',
        },
      ],
    } as never)
  })

  it('混合建议：两卡齐备且运行配置卡固定在前', () => {
    renderBothCards(makeDraft(PROPOSAL_MIXED), makeStudio())

    const runtimeTitle = screen.getByText('运行配置变更')
    const draftTitle = screen.getByText('Workflow 草稿')
    expect(screen.getByText('运行通道 · 立即生效')).toBeInTheDocument()
    expect(screen.getByText('结构通道 · 发布生效')).toBeInTheDocument()
    expect(
      runtimeTitle.compareDocumentPosition(draftTitle) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
    // runtime 卡只列 runtime 键；结构卡只列结构条目
    expect(screen.getByText('write_script.model')).toBeInTheDocument()
    expect(screen.getByText('gpt-5.2')).toBeInTheDocument()
    expect(screen.getByText(/仅结构变更（1 项）/)).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '应用并生效' })
    ).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /版本历史/ })).toHaveLength(1)
    expect(
      screen.getByRole('button', { name: '保存 Workflow 草稿' })
    ).toBeInTheDocument()
    // 「存为草稿」已并入「保存 Workflow 草稿」
    expect(
      screen.queryByRole('button', { name: '存为草稿' })
    ).not.toBeInTheDocument()
  })

  it('结构卡「保存 Workflow 草稿」只应用结构切片、保留当前草稿 runtime', async () => {
    const onApply = vi.fn()
    renderBothCards(makeDraft(PROPOSAL_MIXED), makeStudio(), onApply)

    fireEvent.click(screen.getByRole('button', { name: '保存 Workflow 草稿' }))
    expect(onApply).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
    await waitFor(() => expect(onApply).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    const applied = onApply.mock.calls[0][0] as string
    expect(applied).toContain('精修版')
    expect(applied).toContain('model: gpt-5.1')
    expect(applied).not.toContain('gpt-5.2')
  })

  it('纯 runtime 建议：只渲染运行配置卡', () => {
    renderBothCards(makeDraft(PROPOSAL_RUNTIME_ONLY), makeStudio())

    expect(screen.getByText('运行配置变更')).toBeInTheDocument()
    expect(screen.queryByText('Workflow 草稿')).not.toBeInTheDocument()
  })

  it('M49 纯 runtime pending 请求可从运行配置卡确认，不受人工 canPublish 门控', async () => {
    publishRequestMocks.confirm.mockResolvedValue({
      ...PENDING_REQUEST,
      status: 'confirmed',
      resolved_at: '2026-09-03T10:02:00Z',
    })
    const studio = renderPendingRuntimeRequest()
    await openRuntimeReview()

    fireEvent.click(screen.getByRole('button', { name: '保存并生效' }))

    await waitFor(() =>
      expect(publishRequestMocks.confirm).toHaveBeenCalledWith('ws1', 'req-1')
    )
    expect(publishRequestMocks.confirm).toHaveBeenCalledTimes(1)
    expect(studio.flushDraftSave).toHaveBeenCalledTimes(1)
    expect(studio.requestPublish).not.toHaveBeenCalled()
    expect(studio.publishDraft).not.toHaveBeenCalled()
  })

  it('人工发布在途时 pending runtime 不能 open/confirm，释放后可正常确认', async () => {
    publishRequestMocks.pending.mockResolvedValue(PENDING_REQUEST)
    publishRequestMocks.confirm.mockResolvedValue({
      ...PENDING_REQUEST,
      status: 'confirmed',
      resolved_at: '2026-09-03T10:02:00Z',
    })
    const studio = makeStudio({
      canPublish: false,
      createsRevision: false,
      publishing: true,
      runtimeChangedKeys: ['nodes.write_script.model'],
    })
    const draft = makeDraft(PROPOSAL_RUNTIME_ONLY)
    const onApply = vi.fn()
    const tree = (currentStudio: Record<string, unknown>) => (
      <TestQueryProvider>
        {withStudioProviders(
          currentStudio,
          makeStudioView(),
          <>
            <RuntimeConfigCard draft={draft} workspaceId="ws1" sessionId="s1" />
            <WorkflowDraftCard
              draft={draft}
              workspaceId="ws1"
              sessionId="s1"
              onApply={onApply}
            />
            <AgentPublishRequestDialog />
          </>
        )}
      </TestQueryProvider>
    )
    const view = render(tree(studio))
    const entry = await screen.findByRole('button', {
      name: '保存 Agent 运行配置',
    })

    expect(entry).toBeDisabled()
    fireEvent.click(entry)
    expect(useAgentPublishNoticeStore.getState().reviewRequestId).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(publishRequestMocks.confirm).not.toHaveBeenCalled()

    view.rerender(tree({ ...studio, publishing: false }))
    const releasedEntry = screen.getByRole('button', {
      name: '保存 Agent 运行配置',
    })
    expect(releasedEntry).toBeEnabled()
    fireEvent.click(releasedEntry)
    await screen.findByRole('dialog', { name: '保存节点运行配置' })
    fireEvent.click(screen.getByRole('button', { name: '保存并生效' }))

    await waitFor(() =>
      expect(publishRequestMocks.confirm).toHaveBeenCalledWith('ws1', 'req-1')
    )
    expect(publishRequestMocks.confirm).toHaveBeenCalledTimes(1)
    expect(studio.requestPublish).not.toHaveBeenCalled()
    expect(studio.publishDraft).not.toHaveBeenCalled()
  })

  it('M49 纯 runtime pending 请求可从运行配置卡取消', async () => {
    publishRequestMocks.cancel.mockResolvedValue({
      ...PENDING_REQUEST,
      status: 'rejected',
      resolved_at: '2026-09-03T10:02:00Z',
    })
    const studio = renderPendingRuntimeRequest()
    await openRuntimeReview()

    fireEvent.click(screen.getByRole('button', { name: '返回编辑' }))

    await waitFor(() =>
      expect(publishRequestMocks.cancel).toHaveBeenCalledWith('ws1', 'req-1')
    )
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(publishRequestMocks.confirm).not.toHaveBeenCalled()
    expect(studio.requestPublish).not.toHaveBeenCalled()
    expect(studio.publishDraft).not.toHaveBeenCalled()
  })

  it('纯结构建议：只渲染 Workflow 草稿卡', () => {
    renderBothCards(makeDraft(PROPOSAL_STRUCT_ONLY), makeStudio())

    expect(screen.getByText('Workflow 草稿')).toBeInTheDocument()
    expect(screen.queryByText('运行配置变更')).not.toBeInTheDocument()
  })

  it('与现状无差异的建议：回落经典单卡（无通道徽标）', () => {
    renderBothCards(makeDraft(ACTIVE_YAML), makeStudio())

    expect(screen.getByText('Workflow 草稿')).toBeInTheDocument()
    expect(screen.queryByText('运行配置变更')).not.toBeInTheDocument()
    expect(screen.queryByText('运行通道 · 立即生效')).not.toBeInTheDocument()
    expect(screen.queryByText('结构通道 · 发布生效')).not.toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '保存 Workflow 草稿' })
    ).toBeInTheDocument()
  })

  it('「应用并生效」成功后转入「已生效 · vN」落定态（卡片不消失）', async () => {
    const studio = makeStudio()
    renderBothCards(makeDraft(PROPOSAL_RUNTIME_ONLY), studio)

    applyRuntimeCard()
    expect(studio.saveRuntimeConfig).toHaveBeenCalledWith(PROPOSAL_RUNTIME_ONLY)

    await waitFor(() =>
      expect(screen.getByText('已生效 · v3')).toBeInTheDocument()
    )
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    // 落定态：建议原文保留备查、操作区只剩版本历史；结构卡不回落经典卡。
    expect(screen.getByText('write_script.model')).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '应用并生效' })
    ).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /版本历史/ })).toBeInTheDocument()
    expect(screen.queryByText('Workflow 草稿')).not.toBeInTheDocument()
  })

  it('落定态在 diff 被基线推进清空后仍然保留（连续编辑语义）', () => {
    // 卡已应用（有落定记录），此刻基线已并入建议 → runtime diff 为空。
    const draft = makeDraft(PROPOSAL_RUNTIME_ONLY)
    useRuntimeCardSettlementStore
      .getState()
      .settleRuntimeCard(runtimeCardSettlementKey('ws1', draft), {
        version: 2,
        savedKeys: ['nodes.write_script.model'],
        savedAt: 0,
      })
    // originalYaml 已含 gpt-5.2：diff 为空，靠落定记录保持卡片渲染。
    const studio = makeStudio({
      originalYaml: PROPOSAL_RUNTIME_ONLY,
      draftYaml: PROPOSAL_RUNTIME_ONLY,
    })
    renderBothCards(draft, studio)

    expect(screen.getByText('已生效 · v2')).toBeInTheDocument()
    expect(screen.getByText('write_script.model')).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '应用并生效' })
    ).not.toBeInTheDocument()
  })

  it('无落定记录且 diff 为空时不渲染运行配置卡（M48 回落语义）', () => {
    renderBothCards(
      makeDraft(PROPOSAL_RUNTIME_ONLY),
      makeStudio({
        originalYaml: PROPOSAL_RUNTIME_ONLY,
        draftYaml: PROPOSAL_RUNTIME_ONLY,
      })
    )

    expect(screen.queryByText('运行配置变更')).not.toBeInTheDocument()
  })

  it('落定记录按 workspace 隔离（评审 P2-2 回归钉）', () => {
    // 落定记录写在 ws1 名下；同一份建议 YAML 在 ws2 渲染时不应读到它。
    const draft = makeDraft(PROPOSAL_RUNTIME_ONLY)
    useRuntimeCardSettlementStore
      .getState()
      .settleRuntimeCard(runtimeCardSettlementKey('ws1', draft), {
        version: 2,
        savedKeys: ['nodes.write_script.model'],
        savedAt: 0,
      })
    const studio = makeStudio({
      originalYaml: PROPOSAL_RUNTIME_ONLY,
      draftYaml: PROPOSAL_RUNTIME_ONLY,
    })
    render(
      <TestQueryProvider>
        {withStudioProviders(
          studio,
          makeStudioView(),
          <RuntimeConfigCard draft={draft} workspaceId="ws2" sessionId="s1" />
        )}
      </TestQueryProvider>
    )

    // ws2 无落定记录 + diff 为空 → 卡不渲染（而不是借 ws1 的「已生效 · v2」）。
    expect(screen.queryByText('运行配置变更')).not.toBeInTheDocument()
  })

  it('版本号读取失败时落定徽标降级为「已生效」（不带 vN，评审 P2-3）', async () => {
    mockVersions.mockRejectedValue(new Error('versions read failed'))
    renderBothCards(makeDraft(PROPOSAL_RUNTIME_ONLY), makeStudio())

    applyRuntimeCard()

    await waitFor(() => expect(screen.getByText('已生效')).toBeInTheDocument())
    expect(screen.queryByText(/已生效 · v/)).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '应用并生效' })
    ).not.toBeInTheDocument()
    expect(screen.getByText('write_script.model')).toBeInTheDocument()
  })

  it('混合建议 pending 请求只在结构卡提供一个审阅入口，不受人工门控', () => {
    useAgentPublishNoticeStore.setState({
      pendingRequestId: 'req-1',
      reviewRequestId: null,
    })
    const studio = makeStudio({ canPublish: false })
    renderBothCards(makeDraft(PROPOSAL_MIXED), studio)

    expect(screen.getByText(/Agent 已准备好本次结构变更/)).toBeInTheDocument()
    expect(screen.getByText(/运行配置可独立保存生效/)).toBeInTheDocument()
    const entries = screen.getAllByRole('button', { name: '发布 Agent 建议' })
    expect(entries).toHaveLength(1)
    expect(entries[0]).toBeEnabled()
    fireEvent.click(entries[0])
    expect(useAgentPublishNoticeStore.getState().reviewRequestId).toBe('req-1')
    expect(studio.requestPublish).not.toHaveBeenCalled()
  })

  it('无 studio 上下文：运行配置卡不渲染，草稿卡回落经典形态', () => {
    renderBothCards(makeDraft(PROPOSAL_MIXED), null)

    expect(screen.queryByText('运行配置变更')).not.toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '保存 Workflow 草稿' })
    ).toBeInTheDocument()
  })
})

describe('DraftMessageCards 拆卡渲染顺序（M65）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useRuntimeCardSettlementStore.setState({ settled: {} })
    useAgentPublishNoticeStore.setState({
      pendingRequestId: null,
      reviewRequestId: null,
    })
  })

  it('同一草稿消息上运行配置卡在前、Workflow 草稿卡在后', () => {
    render(
      <TestQueryProvider>
        {withStudioProviders(
          makeStudio(),
          makeStudioView(),
          <DraftMessageCards
            messageId="m1"
            workflowDraft={{
              ...makeDraft(PROPOSAL_MIXED),
              anchorToolCallId: null,
              anchorMessageId: 'm1',
            }}
            nodeDrafts={[]}
            workspaceId="ws1"
            sessionId="s1"
            onApplyWorkflowDraft={vi.fn()}
          />
        )}
      </TestQueryProvider>
    )

    const runtimeTitle = screen.getByText('运行配置变更')
    const draftTitle = screen.getByText('Workflow 草稿')
    expect(
      runtimeTitle.compareDocumentPosition(draftTitle) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
  })
})

describe('StudioChatMessageItem 锚点路径拆卡顺序（M65 评审 P2-3 钉）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useRuntimeCardSettlementStore.setState({ settled: {} })
    useAgentPublishNoticeStore.setState({
      pendingRequestId: null,
      reviewRequestId: null,
    })
  })

  it('tool_call 锚点路径同样运行配置卡在前、Workflow 草稿卡在后', () => {
    const toolCall: ToolCallView = {
      toolCallId: 'tc-1',
      title: 'validate_workflow',
      status: 'completed',
      rawInput: { definition_yaml: PROPOSAL_MIXED },
      outputText: '{"valid": true, "errors": []}',
    }
    const message: ChatMessage = {
      id: 'm-tool',
      session_id: 's1',
      kind: 'tool_call',
      role: 'agent',
      content: {},
      seq: 1,
      created_at: '2026-10-22T00:00:00Z',
    }
    render(
      <TestQueryProvider>
        {withStudioProviders(
          makeStudio(),
          makeStudioView(),
          <MessageItem
            message={message}
            streaming={false}
            cancelSuperseded={false}
            toolCall={toolCall}
            permission={null}
            draftAnchorId="tc-1"
            workflowDraft={{
              ...makeDraft(PROPOSAL_MIXED),
              anchorToolCallId: 'tc-1',
              anchorMessageId: null,
            }}
            nodeDrafts={[]}
            allowAllPermissions={false}
            permissionDisabled={false}
            workspaceId="ws1"
            onApplyWorkflowDraft={vi.fn()}
            onAnswerPermission={vi.fn()}
            onToggleAllowAll={vi.fn()}
          />
        )}
      </TestQueryProvider>
    )

    const runtimeTitle = screen.getByText('运行配置变更')
    const draftTitle = screen.getByText('Workflow 草稿')
    expect(
      runtimeTitle.compareDocumentPosition(draftTitle) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
  })
})
