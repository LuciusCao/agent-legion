/**
 * CustomizePreviewDock 的测试（issue #328 / #795 PR① / #796 验收返工 R2）：
 * Dock = AgentPanelDock + AgentChatPanel（定制预览会话）的纯对话薄组合——
 * 面板内无治理 footer、无 agent 引导文案、无内嵌预览（治理动作与草稿状态
 * 行已迁 PreviewPanelSection 头部，见该文件的测试）；agent 列表缺失时给出
 * 提示；chat 本体由 workflowStudio/chat 自己的测试覆盖，这里 mock 其 API 层。
 * 容器行为（拖拽/折叠/记忆/焦点/非模态）在 agentPanelDock 的测试钉住，
 * 这里只补一条非模态集成断言与「无私有 UI」断言。
 * composer 贴底是 flex 布局契约（AgentChatPanel.chatPanel 高度链 +
 * .messages/.emptyState flex:1），jsdom 测不了布局，由截图验收钉住。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import type { ReactElement } from 'react'
import { CustomizePreviewDock } from './CustomizePreviewDock'
import * as chatApi from '../workflowStudio/chat/studioChatApi'
import type { StudioChatSessionRecord } from '../workflowStudio/chat/studioChatApi'
import { EventSourceMock } from '../../testing/eventSourceMock'
import { TestQueryProvider } from '../../testing/testQueryClient'

vi.mock('../workflowStudio/chat/studioChatApi')
vi.mock('../workflowStudio/chat/studioChatResumeApi')

// #1120 codex 二轮 P1：渲染计数探针——MessageItem 的 memo 命中时叶子
// TextBubble 不会被调用；计数增长即 memo 被穿透（本入口的典型来源：
// onApplyWorkflowDraft 内联 noop 每个流式 chunk 重建）。
const textRenders = vi.hoisted(() => new Map<string, number>())
vi.mock(
  '../workflowStudio/chat/StudioChatTextBubble',
  async (importOriginal) => {
    const mod =
      await importOriginal<
        typeof import('../workflowStudio/chat/StudioChatTextBubble')
      >()
    const Bubble = mod.StudioChatTextBubble
    return {
      StudioChatTextBubble: (props: Parameters<typeof Bubble>[0]) => {
        const id = props.message.id
        textRenders.set(id, (textRenders.get(id) ?? 0) + 1)
        return <Bubble {...props} />
      },
    }
  }
)

const mockChatApi = vi.mocked(chatApi)

// 该 jsdom 环境不提供 localStorage：用内存 stub（Dock 容器按 surface key
// 记忆位置/折叠态；同 useStudioChat.test.tsx 的模式）。
function installLocalStorageStub() {
  const store = new Map<string, string>()
  const stub: Storage = {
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
    value: stub,
  })
  return stub
}

const localStorageStub = installLocalStorageStub()

function sessionRecord(
  overrides?: Partial<StudioChatSessionRecord>
): StudioChatSessionRecord {
  return {
    id: 's1',
    workspace_id: 'ws1',
    home_workspace_id: 'ws1',
    home_generation: 1,
    user_id: 'u1',
    agent_id: 'kimi',
    title: '',
    status: 'idle',
    acp_session_id: null,
    capability_snapshot: {},
    allow_all_permissions: false,
    compacting: false,
    mcp_status: 'unknown',
    selected_node_key: null,
    error_detail: '',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    closed_at: null,
    ...overrides,
  }
}

function renderDock(workspaceId = 'ws1') {
  return render(
    (
      <CustomizePreviewDock
        workspaceId={workspaceId}
        onClose={() => undefined}
      />
    ) as ReactElement,
    { wrapper: TestQueryProvider }
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  textRenders.clear()
  // Dock 容器按 surface key 记忆位置/折叠态：用例间不互相泄漏。
  localStorageStub.clear()
  EventSourceMock.reset()
  globalThis.EventSource = EventSourceMock as unknown as typeof EventSource
  mockChatApi.fetchStudioChatAgents.mockResolvedValue([])
  mockChatApi.fetchStudioChatSessions.mockResolvedValue([])
  mockChatApi.fetchStudioChatMessages.mockResolvedValue([])
})

const originalEventSource = globalThis.EventSource
afterEach(() => {
  globalThis.EventSource = originalEventSource
})

describe('CustomizePreviewDock', () => {
  it('非模态 Dock surface——role=dialog 但 aria-modal=false，底层页面不进 aria-hidden、无 MuiModal 体系', async () => {
    render(
      (
        <div>
          <button type="button">底层左栏按钮</button>
          <CustomizePreviewDock workspaceId="ws1" onClose={() => undefined} />
        </div>
      ) as ReactElement,
      { wrapper: TestQueryProvider }
    )
    const surface = await screen.findByRole('dialog', { name: '定制预览面板' })
    // role=dialog 但 aria-modal=false：读屏器知道这是非模态表面。
    expect(surface).toHaveAttribute('aria-modal', 'false')
    // 不走 MUI Modal/ModalManager：没有 Modal 根节点、无遮罩，portal 外的
    // 应用内容不会被打进 aria-hidden（「左栏全程可交互」对读屏器同样成立）。
    expect(document.querySelector('.MuiModal-root')).toBeNull()
    expect(document.querySelector('.MuiBackdrop-root')).toBeNull()
    const underlying = screen.getByRole('button', { name: '底层左栏按钮' })
    expect(underlying.closest('[aria-hidden="true"]')).toBeNull()
    // 无记忆时默认几何 = 新默认尺寸（#795 收尾：480×620 → ×1.1 = 528×682）；
    // jsdom 视口 768 高：高度被钳到 768-56-32=680（#797 轮 7 上限封顶语义）。
    const wrapper = surface.parentElement as HTMLElement
    expect(wrapper.style.width).toBe('528px')
    expect(wrapper.style.height).toBe('680px')
  })

  it('#796 返工 R2：纯对话面板——无治理 footer、无 agent 引导文案、无内嵌预览/iframe', async () => {
    mockChatApi.fetchStudioChatAgents.mockResolvedValue([
      { id: 'kimi', label: 'Kimi' },
    ] as never)
    renderDock()
    const surface = await screen.findByRole('dialog', { name: '定制预览面板' })
    // 治理动作与状态行已迁 PreviewPanelSection 头部：面板内一律不出现。
    expect(screen.queryByRole('button', { name: '预览此草稿' })).toBeNull()
    expect(screen.queryByRole('button', { name: '发布草稿' })).toBeNull()
    expect(screen.queryByRole('button', { name: '恢复默认' })).toBeNull()
    expect(screen.queryByText(/草稿 v1/)).toBeNull()
    // 给 agent 看的引导文案不展示给用户。
    expect(screen.queryByText(/get_preview_guide/)).toBeNull()
    // 无内嵌预览区、不挂任何 iframe（草稿渲染目标只有左栏既有通道）。
    expect(screen.queryByTestId('customize-preview-pane')).toBeNull()
    expect(surface.querySelector('iframe')).toBeNull()
    // 对话骨架在：会话栏 + 空态 + 消息输入（composer）。
    expect(
      await screen.findByText('选择 Agent，点「＋ 新对话」开始')
    ).toBeInTheDocument()
    expect(screen.getByLabelText('消息输入')).toBeInTheDocument()
  })

  it('无可用 agent 时提示配置', async () => {
    renderDock()
    expect(
      await screen.findByText(/未检测到可用的 ACP agent/)
    ).toBeInTheDocument()
  })

  it('#695：busy 时发送进入队列而不是直发撞 409', async () => {
    mockChatApi.fetchStudioChatAgents.mockResolvedValue([
      { id: 'kimi', label: 'Kimi' },
    ] as never)
    mockChatApi.fetchStudioChatSessions.mockResolvedValue([
      sessionRecord({ status: 'running' }),
    ])
    mockChatApi.sendStudioChatMessage.mockResolvedValue({} as never)
    renderDock()

    const input = await screen.findByLabelText('消息输入')
    await waitFor(() => expect(input).toBeEnabled())
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    fireEvent.change(input, { target: { value: '排队消息' } })
    await act(async () => {
      fireEvent.keyDown(input, { key: 'Enter' })
    })
    // busy：不直接发送（直发会被后端单 turn 原子认领 409 拒绝），进入队列。
    expect(mockChatApi.sendStudioChatMessage).not.toHaveBeenCalled()
    expect(screen.getAllByText('排队中 1')[0]).toBeInTheDocument()
    expect(screen.getByText('排队消息')).toBeInTheDocument()
  })

  it('#796 R3：composer chips 在 Dock 里常驻——有会话时权限/模型/思考芯片可见可交互', async () => {
    mockChatApi.fetchStudioChatAgents.mockResolvedValue([
      { id: 'kimi', label: 'Kimi' },
    ] as never)
    mockChatApi.fetchStudioChatSessions.mockResolvedValue([
      sessionRecord({
        capability_snapshot: {
          sessionModes: true,
          sessionConfigOptions: true,
        },
        session_modes: {
          currentModeId: 'default',
          availableModes: [{ id: 'default', name: 'Default' }],
        },
        config_options: [
          {
            id: 'model',
            name: 'Model',
            category: 'model',
            type: 'select',
            currentValue: 'k3',
            options: [{ value: 'k3', name: 'K3' }],
          },
          {
            id: 'thinking',
            name: 'Thinking',
            category: 'thought_level',
            type: 'select',
            currentValue: 'high',
            options: [{ value: 'low' }, { value: 'high' }],
          },
        ],
      } as never),
    ])
    renderDock()

    const surface = await screen.findByRole('dialog', { name: '定制预览面板' })
    // 会话记忆自动恢复最近会话（useStudioChatSessionMemory），chips 在
    // Dock 的 composer 工具行可见且可交互（showAgentConfig 已开启）。
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: 'Agent 权限模式' })
      ).toBeEnabled()
    )
    expect(screen.getByRole('button', { name: '模型' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '思考档位' })).toBeInTheDocument()
    expect(surface.querySelector('iframe')).toBeNull()
  })

  it('codex P2：跨 workspace 导航（组件实例复用）时聊天子树重挂，composer 未发送文本不串', async () => {
    mockChatApi.fetchStudioChatAgents.mockResolvedValue([
      { id: 'kimi', label: 'Kimi' },
    ] as never)
    mockChatApi.fetchStudioChatSessions.mockResolvedValue([sessionRecord()])
    mockChatApi.sendStudioChatMessage.mockResolvedValue({} as never)
    const { rerender } = renderDock('ws1')

    const input = await screen.findByLabelText('消息输入')
    await waitFor(() => expect(input).toBeEnabled())
    fireEvent.change(input, { target: { value: 'ws1 未发送文本' } })
    expect(screen.getByLabelText('消息输入')).toHaveValue('ws1 未发送文本')

    // react-router 复用组件实例（同 Dock、换 workspaceId）：AgentChatPanel
    // 按 key={workspaceId} 重挂——composer 清空，不把 ws1 的文本带进 ws2。
    rerender(
      (
        <CustomizePreviewDock workspaceId="ws2" onClose={() => undefined} />
      ) as ReactElement
    )
    await waitFor(() =>
      expect(screen.getByLabelText('消息输入')).toHaveValue('')
    )
  })

  it('codex P2 复审轮：跨 workspace 切换后 agent 选择回落默认且「新对话」不提交旧 workspace 的 agentId', async () => {
    mockChatApi.fetchStudioChatAgents.mockResolvedValue([
      { id: 'kimi', label: 'Kimi' },
      { id: 'codex', label: 'Codex' },
    ] as never)
    mockChatApi.fetchStudioChatSessions.mockResolvedValue([sessionRecord()])
    mockChatApi.createStudioChatSession.mockResolvedValue(
      sessionRecord() as never
    )
    const { rerender } = renderDock('ws1')
    const picker = await screen.findByLabelText('选择 Agent')
    // agents 加载中（agentsLoading）面板已渲染但选项未就位——等选项落地
    // 再选，否则 change 落在空 select 上是无效操作。
    await waitFor(() =>
      expect((picker as HTMLSelectElement).options.length).toBeGreaterThan(1)
    )
    // 选非默认 agent。
    fireEvent.change(picker, { target: { value: 'codex' } })
    expect(screen.getByLabelText('选择 Agent')).toHaveValue('codex')

    // react-router 复用组件实例切到 ws2：选择必须回落默认（ws1 的 codex
    // 不得带入 ws2 的提交）。
    rerender(
      (
        <CustomizePreviewDock workspaceId="ws2" onClose={() => undefined} />
      ) as ReactElement
    )
    await waitFor(() =>
      expect(screen.getByLabelText('选择 Agent')).toHaveValue('kimi')
    )

    fireEvent.click(screen.getByRole('button', { name: /新对话/ }))
    await waitFor(() =>
      // createStudioChatSession(workspaceId, agentId) 位置参数。
      expect(mockChatApi.createStudioChatSession).toHaveBeenCalledWith(
        'ws2',
        'kimi'
      )
    )
  })

  it('#695：closed 会话显示恢复条', async () => {
    mockChatApi.fetchStudioChatAgents.mockResolvedValue([
      { id: 'kimi', label: 'Kimi' },
    ] as never)
    mockChatApi.fetchStudioChatSessions.mockResolvedValue([
      sessionRecord({ status: 'closed', closed_at: '2026-09-01T01:00:00Z' }),
    ])
    renderDock()

    expect(
      await screen.findByRole('button', { name: '继续对话' })
    ).toBeInTheDocument()
    expect(screen.getByLabelText('消息输入')).toBeDisabled()
  })

  it('#1120 codex 二轮 P1：流式 chunk 不重渲染未触动的消息行（Dock 传入的草稿回调引用稳定）', async () => {
    mockChatApi.fetchStudioChatAgents.mockResolvedValue([
      { id: 'kimi', label: 'Kimi' },
    ] as never)
    mockChatApi.fetchStudioChatSessions.mockResolvedValue([sessionRecord()])
    mockChatApi.fetchStudioChatMessages.mockResolvedValue([
      {
        id: 'm1',
        session_id: 's1',
        kind: 'text',
        role: 'user',
        content: { text: '问题' },
        seq: 1,
        created_at: '2026-01-01T00:00:00Z',
      },
      {
        id: 'm2',
        session_id: 's1',
        kind: 'text',
        role: 'agent',
        content: { text: '前半' },
        seq: 2,
        created_at: '2026-01-01T00:00:00Z',
      },
    ] as never)
    renderDock()
    await screen.findByText('问题')
    await screen.findByText('前半')
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    const before = {
      untouched: textRenders.get('m1') ?? 0,
      streaming: textRenders.get('m2') ?? 0,
    }
    expect(before.untouched).toBeGreaterThan(0)

    // 三个流式 chunk 打在 m2 上；m1 行渲染计数不得增长。
    const source = EventSourceMock.instances[0]
    for (const text of ['前半，接', '前半，接一句', '前半，接一句半']) {
      act(() => {
        source.emitMessage({
          type: 'message',
          message: {
            id: 'm2',
            session_id: 's1',
            kind: 'text',
            role: 'agent',
            content: { text },
          },
        })
      })
    }
    expect(textRenders.get('m1')).toBe(before.untouched)
    expect(textRenders.get('m2')!).toBeGreaterThan(before.streaming)
  })
})
