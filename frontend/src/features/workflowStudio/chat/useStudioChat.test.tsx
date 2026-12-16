import { createElement, type ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { useStudioChat } from './useStudioChat'
import * as chatApi from './studioChatApi'
import * as resumeApi from './studioChatResumeApi'
import type { StudioChatSessionRecord } from './studioChatApi'
import { studioChatRetentionKey } from './studioChatRetention'
import { EventSourceMock } from '../../../testing/eventSourceMock'
import { createTestQueryClient } from '../../../testing/testQueryClient'

vi.mock('./studioChatApi')
vi.mock('./studioChatResumeApi')

const mockApi = vi.mocked(chatApi)
const mockResume = vi.mocked(resumeApi)

// 该 jsdom 环境不提供 localStorage：用内存 stub 验证持久化读写（同
// StudioChatResume.test.tsx 的模式）。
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

function textMessage(id: string, seq: number, text: string) {
  return {
    id,
    session_id: 's1',
    kind: 'text' as const,
    role: 'agent' as const,
    content: { text },
    seq,
    created_at: '2026-01-01T00:00:00Z',
  }
}

function toolCallMessage(id: string, seq: number, status?: string) {
  return {
    id,
    session_id: 's1',
    kind: 'tool_call' as const,
    role: 'agent' as const,
    content: {
      sessionUpdate: 'tool_call',
      toolCallId: id,
      title: 'Bash',
      ...(status === undefined ? {} : { status }),
    },
    seq,
    created_at: '2026-01-01T00:00:00Z',
  }
}

describe('useStudioChat', () => {
  const originalEventSource = globalThis.EventSource
  let testClient = createTestQueryClient()
  let storage: Storage
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: testClient }, children)

  beforeEach(() => {
    testClient = createTestQueryClient()
    EventSourceMock.reset()
    globalThis.EventSource = EventSourceMock as unknown as typeof EventSource
    storage = installLocalStorageStub()
    vi.clearAllMocks()
    mockApi.fetchStudioChatAgents.mockResolvedValue([
      { id: 'kimi', label: 'Kimi Code' },
    ])
    mockApi.fetchStudioChatSessions.mockResolvedValue([sessionRecord()])
    mockApi.fetchStudioChatMessages.mockResolvedValue([])
    mockApi.updateStudioChatContext.mockResolvedValue(sessionRecord())
  })

  afterEach(() => {
    globalThis.EventSource = originalEventSource
  })

  async function renderChat() {
    const view = renderHook(() => useStudioChat('ws1'), { wrapper })
    await waitFor(() =>
      expect(mockApi.fetchStudioChatSessions).toHaveBeenCalled()
    )
    await act(async () => {
      await view.result.current.selectSession('s1')
    })
    await waitFor(() =>
      expect(mockApi.fetchStudioChatMessages).toHaveBeenCalledWith('ws1', 's1')
    )
    return view
  }

  function emit(payload: object) {
    const source =
      EventSourceMock.instances[EventSourceMock.instances.length - 1]
    expect(source).toBeDefined()
    act(() => source!.emitMessage(payload))
  }

  it('loads agents and sessions for the pickers', async () => {
    const { result } = await renderChat()
    await waitFor(() => expect(result.current.agents).toHaveLength(1))
    expect(result.current.sessions.map((row) => row.id)).toEqual(['s1'])
  })

  it('upserts SSE message events and merges streaming partials', async () => {
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    emit({ type: 'message', message: textMessage('m1', 1, 'hel') })
    expect(result.current.messages[0]?.content.text).toBe('hel')

    // 流式残片：无 seq/created_at，只按 id 合并 content。
    emit({
      type: 'message',
      message: {
        id: 'm1',
        session_id: 's1',
        kind: 'text',
        role: 'agent',
        content: { text: 'hello world' },
      },
    })
    expect(result.current.messages).toHaveLength(1)
    expect(result.current.messages[0]?.content.text).toBe('hello world')
    expect(result.current.messages[0]?.seq).toBe(1)
  })

  // #1120（codex P1）：动作回调引用必须跨流式 chunk 稳定——它们逐行下传
  // 给 MessageItem，每 render 新建会穿透 memo、重渲染整个可见列表。
  it('keeps action callbacks referentially stable across streaming chunks', async () => {
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    emit({ type: 'message', message: textMessage('m1', 1, 'hel') })
    const before = {
      send: result.current.send,
      cancel: result.current.cancel,
      setAllowAll: result.current.setAllowAll,
      answerPermission: result.current.answerPermission,
      resume: result.current.resume,
    }
    emit({
      type: 'message',
      message: {
        id: 'm1',
        session_id: 's1',
        kind: 'text',
        role: 'agent',
        content: { text: 'hello' },
      },
    })
    expect(result.current.send).toBe(before.send)
    expect(result.current.cancel).toBe(before.cancel)
    expect(result.current.setAllowAll).toBe(before.setAllowAll)
    expect(result.current.answerPermission).toBe(before.answerPermission)
    expect(result.current.resume).toBe(before.resume)
  })

  // #938：后台子代理完成 / cron 触发的 agent 自发回合——本地没有发起任何
  // turn（未调用 send、会话 idle），SSE 推来的回执、汇报文本与收尾仍要实时
  // 合入消息列表。
  it('renders an unprompted agent turn without any local send', async () => {
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    const status = (id: string, seq: number, content: object) => ({
      id,
      session_id: 's1',
      kind: 'status' as const,
      role: 'system' as const,
      content,
      seq,
      created_at: '2026-01-01T00:00:00Z',
    })
    emit({
      type: 'message',
      message: status('r1', 1, {
        event: 'unprompted_turn',
        detail: '后台任务 agent-1 已完成，agent 正在汇报',
      }),
    })
    emit({ type: 'message', message: textMessage('m1', 2, '子代理汇报') })
    emit({
      type: 'message',
      message: status('e1', 3, { event: 'turn_end', unprompted: true }),
    })
    // turn_end 是终止事件：照常触发全量回取自愈（与用户回合同源）。
    await waitFor(() =>
      expect(mockApi.fetchStudioChatMessages).toHaveBeenCalledWith(
        'ws1',
        's1',
        0
      )
    )
    expect(result.current.messages.map((m) => m.id)).toEqual(['r1', 'm1', 'e1'])
    expect(result.current.messages[1]?.content.text).toBe('子代理汇报')
    expect(mockApi.sendStudioChatMessage).not.toHaveBeenCalled()
    expect(result.current.busy).toBe(false)
  })

  it('refetches incrementally when a partial targets an unknown message', async () => {
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    emit({ type: 'message', message: textMessage('m1', 7, 'done') })
    mockApi.fetchStudioChatMessages.mockResolvedValueOnce([
      textMessage('m2', 8, 'full text'),
    ])
    emit({
      type: 'message',
      message: {
        id: 'm2',
        session_id: 's1',
        kind: 'text',
        role: 'agent',
        content: { text: 'f' },
      },
    })
    await waitFor(() =>
      expect(mockApi.fetchStudioChatMessages).toHaveBeenCalledWith(
        'ws1',
        's1',
        7
      )
    )
    await waitFor(() =>
      expect(result.current.messages.map((m) => m.id)).toEqual(['m1', 'm2'])
    )
    expect(result.current.messages[1]?.content.text).toBe('full text')
  })

  it('refreshes the session snapshot when the SSE stream (re)opens', async () => {
    mockApi.fetchStudioChatSession.mockResolvedValue(
      sessionRecord({ status: 'awaiting_permission' })
    )
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))

    // 断连前最后一次 SSE 推送让本地快照滞留在 running。
    emit({ type: 'session', session: sessionRecord({ status: 'running' }) })
    expect(result.current.session?.status).toBe('running')

    // 断连期间 agent 抛了权限请求（服务端置 awaiting_permission）；
    // 重连 open 必须重拉会话快照，否则 approve/deny 永远 disabled。
    const source = EventSourceMock.instances[0]
    act(() => source.onopen?.())

    await waitFor(() =>
      expect(mockApi.fetchStudioChatSession).toHaveBeenCalledWith('ws1', 's1')
    )
    await waitFor(() =>
      expect(result.current.session?.status).toBe('awaiting_permission')
    )
  })

  it('tracks run state from session events and supports cancel', async () => {
    mockApi.cancelStudioChatTurn.mockResolvedValue(sessionRecord())
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))

    emit({ type: 'session', session: sessionRecord({ status: 'running' }) })
    expect(result.current.busy).toBe(true)
    expect(result.current.session?.status).toBe('running')

    await act(async () => {
      await result.current.cancel()
    })
    expect(mockApi.cancelStudioChatTurn).toHaveBeenCalledWith('ws1', 's1')

    emit({ type: 'session', session: sessionRecord({ status: 'idle' }) })
    expect(result.current.busy).toBe(false)
    expect(result.current.lastRunMs).not.toBeNull()
  })

  it('sends a message and upserts the returned record', async () => {
    mockApi.sendStudioChatMessage.mockResolvedValue(
      textMessage('u1', 3, '帮我加个节点')
    )
    const { result } = await renderChat()
    emit({ type: 'session', session: sessionRecord() })
    await act(async () => {
      await result.current.send(' 帮我加个节点 ')
    })
    expect(mockApi.sendStudioChatMessage).toHaveBeenCalledWith(
      'ws1',
      's1',
      '帮我加个节点'
    )
    expect(result.current.messages[0]?.id).toBe('u1')
  })

  it('returns false and surfaces actionError when send fails', async () => {
    mockApi.sendStudioChatMessage.mockRejectedValue(new Error('会话忙'))
    const { result } = await renderChat()
    emit({ type: 'session', session: sessionRecord() })
    let sent: boolean | undefined
    await act(async () => {
      sent = await result.current.send('你好')
    })
    // 排队 flush 依赖这个布尔决定队首去留。
    expect(sent).toBe(false)
    expect(result.current.actionError).toBe('会话忙')
  })

  it('answers permission requests and toggles allow-all', async () => {
    mockApi.answerStudioChatPermission.mockResolvedValue(undefined)
    mockApi.setStudioChatAllowAll.mockResolvedValue(
      sessionRecord({ allow_all_permissions: true })
    )
    const { result } = await renderChat()

    await act(async () => {
      await result.current.answerPermission('r1', { option_id: 'o1' })
    })
    expect(mockApi.answerStudioChatPermission).toHaveBeenCalledWith(
      'ws1',
      's1',
      'r1',
      { deny: false, option_id: 'o1' }
    )

    await act(async () => {
      await result.current.setAllowAll(true)
    })
    expect(mockApi.setStudioChatAllowAll).toHaveBeenCalledWith(
      'ws1',
      's1',
      true
    )
    expect(result.current.session?.allow_all_permissions).toBe(true)
  })

  it('creates a new session and activates it', async () => {
    const created = sessionRecord({ id: 's2' })
    mockApi.createStudioChatSession.mockResolvedValue(created)
    const { result } = await renderChat()
    await act(async () => {
      await result.current.startSession('kimi')
    })
    expect(mockApi.createStudioChatSession).toHaveBeenCalledWith('ws1', 'kimi')
    expect(result.current.activeSessionId).toBe('s2')
    expect(result.current.session?.id).toBe('s2')
  })

  it('derives workflow drafts from tool call messages', async () => {
    const { result } = await renderChat()
    emit({
      type: 'message',
      message: {
        ...textMessage('t1', 5, ''),
        kind: 'tool_call',
        content: {
          sessionUpdate: 'tool_call',
          toolCallId: 'call-1',
          title: 'validate_workflow',
          status: 'completed',
          rawInput: { workspace_id: 'ws1', definition_yaml: 'key: w\n' },
          rawOutput: {
            content: [{ type: 'text', text: '{"valid": true, "errors": []}' }],
          },
        },
      },
    })
    expect(result.current.workflowDraft?.yaml).toBe('key: w\n')
    expect(result.current.workflowDraft?.validated).toBe(true)
  })

  it('refetches the full timeline on turn_end to heal truncated streaming text', async () => {
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    emit({ type: 'message', message: textMessage('m1', 1, 'trunc') })
    expect(result.current.messages[0]?.content.text).toBe('trunc')

    // 断连期间流式 text 的尾部只在服务端落库（原地更新 seq 不变）；turn_end
    // 后按 after_seq=0 全量回取，本地截断消息被完整版本覆盖。
    mockApi.fetchStudioChatMessages.mockResolvedValueOnce([
      textMessage('m1', 1, 'full ending'),
    ])
    emit({
      type: 'message',
      message: {
        id: 'st1',
        session_id: 's1',
        kind: 'status',
        role: 'system',
        content: { event: 'turn_end', stop_reason: 'end_turn' },
      },
    })

    await waitFor(() =>
      expect(mockApi.fetchStudioChatMessages).toHaveBeenCalledWith(
        'ws1',
        's1',
        0
      )
    )
    await waitFor(() =>
      expect(result.current.messages[0]?.content.text).toBe('full ending')
    )
  })

  it('heals a truncated stream when turn_end arrives via REST refill (#563)', async () => {
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    // 流式残片指向未知消息 → after_seq 增量补齐；补齐响应里带着 turn_end
    // （断连空窗盖过 turn 结尾时的唯一到达路径），必须与 SSE 实时 turn_end
    // 同等触发全量回取——否则截断的本地副本永久定格。
    emit({ type: 'message', message: textMessage('m1', 1, 'head') })
    mockApi.fetchStudioChatMessages
      .mockResolvedValueOnce([
        {
          id: 'st1',
          session_id: 's1',
          kind: 'status',
          role: 'system',
          content: { event: 'turn_end', stop_reason: 'end_turn' },
          seq: 2,
          created_at: '2026-01-01T00:00:00Z',
        },
      ])
      .mockResolvedValueOnce([textMessage('m1', 1, 'head + full tail')])
    emit({
      type: 'message',
      message: {
        id: 'm2',
        session_id: 's1',
        kind: 'text',
        role: 'agent',
        content: { text: 'partial' },
      },
    })

    await waitFor(() =>
      expect(mockApi.fetchStudioChatMessages).toHaveBeenCalledWith(
        'ws1',
        's1',
        0
      )
    )
    await waitFor(() =>
      expect(result.current.messages[0]?.content.text).toBe('head + full tail')
    )
  })

  it('heals an unterminated streaming row on SSE reconnect (#563)', async () => {
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    emit({ type: 'message', message: textMessage('m1', 1, 'truncated tail') })
    expect(result.current.messages[0]?.content.text).toBe('truncated tail')

    // turn 在断连期间结束：重连时本地仍挂着未终结的 agent text 行，
    // 直接全量回取校准（after_seq 增量补齐取不回原地更新的行）。
    mockApi.fetchStudioChatMessages.mockResolvedValue([
      textMessage('m1', 1, 'complete text after reconnect'),
    ])
    const source = EventSourceMock.instances[0]
    act(() => source.onopen?.())

    await waitFor(() =>
      expect(mockApi.fetchStudioChatMessages).toHaveBeenCalledWith(
        'ws1',
        's1',
        0
      )
    )
    await waitFor(() =>
      expect(result.current.messages[0]?.content.text).toBe(
        'complete text after reconnect'
      )
    )
  })

  it('heals in-flight tool_call rows on SSE reconnect (#1228)', async () => {
    // #1120 起 tool_call 更新原地合并进单行、seq 不推进：断连期间的
    // tool_call_update 靠 after_seq 增量补齐永远取不回，重连时必须像未终结
    // 流式 text 行一样触发全量校准，否则纯工具 turn 的卡片定格在旧状态。
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    emit({
      type: 'message',
      message: toolCallMessage('tc1', 1, 'in_progress'),
    })
    expect(result.current.messages[0]?.content.status).toBe('in_progress')

    mockApi.fetchStudioChatMessages.mockResolvedValue([
      toolCallMessage('tc1', 1, 'completed'),
    ])
    const source = EventSourceMock.instances[0]
    act(() => source.onopen?.())

    await waitFor(() =>
      expect(mockApi.fetchStudioChatMessages).toHaveBeenCalledWith(
        'ws1',
        's1',
        0
      )
    )
    await waitFor(() =>
      expect(result.current.messages[0]?.content.status).toBe('completed')
    )
  })

  it('treats a tool_call row with missing status as in-flight on reconnect (#1228)', async () => {
    // status 缺失/畸形的保守形态：宁可多校准一次，不漏校准。
    await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    emit({ type: 'message', message: toolCallMessage('tc1', 1) })
    const source = EventSourceMock.instances[0]
    act(() => source.onopen?.())
    await waitFor(() =>
      expect(mockApi.fetchStudioChatMessages).toHaveBeenCalledWith(
        'ws1',
        's1',
        0
      )
    )
  })

  it('does not trigger a full refill for terminal tool_call rows on reconnect (#1228)', async () => {
    // 已终态的 tool_call 不会再有合并更新：重连只做 after_seq 增量补齐，
    // 不做无谓的全量回取。
    await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    emit({
      type: 'message',
      message: toolCallMessage('tc1', 1, 'completed'),
    })
    const source = EventSourceMock.instances[0]
    act(() => source.onopen?.())
    // 等增量补齐（after_seq=maxSeq=1）落地作为重连已处理的信号，再断言
    // 全量回取未发生（等信号非等时长）。
    await waitFor(() =>
      expect(mockApi.fetchStudioChatMessages).toHaveBeenCalledWith(
        'ws1',
        's1',
        1
      )
    )
    expect(mockApi.fetchStudioChatMessages).not.toHaveBeenCalledWith(
      'ws1',
      's1',
      0
    )
  })

  it('invalidates studio canvas queries on turn_end so agent edits show up', async () => {
    await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')

    // agent 一轮结束可能已保存 workflow/Agent 草稿：失效画布基线与 Agent
    // 目录查询，让 MCP 修改无需手动刷新即反映到 DAG。
    emit({
      type: 'message',
      message: {
        id: 'st1',
        session_id: 's1',
        kind: 'status',
        role: 'system',
        content: { event: 'turn_end', stop_reason: 'end_turn' },
      },
    })

    await waitFor(() =>
      expect(invalidateSpy).toHaveBeenCalledWith({
        queryKey: ['workflowStudioData', 'ws1'],
      })
    )
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['studioAgentCatalog', 'ws1'],
    })
    // agent 可能已提交新的 skill 版本：技能预览查询按前缀整体失效。
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['studioSkillDetail'],
    })
  })

  it('does not merge an in-flight refill from a previous session', async () => {
    type MessagesResult = Awaited<
      ReturnType<typeof chatApi.fetchStudioChatMessages>
    >
    let resolveRefill: (messages: MessagesResult) => void = () => {}
    mockApi.fetchStudioChatMessages.mockImplementation(
      (_workspaceId, sessionId, afterSeq) => {
        if (sessionId === 's1' && afterSeq !== undefined) {
          return new Promise<MessagesResult>((resolve) => {
            resolveRefill = resolve
          })
        }
        return Promise.resolve([])
      }
    )
    mockApi.fetchStudioChatSession.mockResolvedValue(sessionRecord())
    const { result } = await renderChat()
    await waitFor(() => expect(EventSourceMock.instances).toHaveLength(1))

    // 重连触发对 s1 的增量补齐（在途），期间用户切到 s2。
    const source = EventSourceMock.instances[0]
    act(() => source.onopen?.())
    await waitFor(() =>
      expect(mockApi.fetchStudioChatMessages).toHaveBeenCalledWith(
        'ws1',
        's1',
        0
      )
    )
    await act(async () => {
      await result.current.selectSession('s2')
    })

    await act(async () => {
      resolveRefill([textMessage('stale', 1, 'from old session')])
    })
    expect(result.current.messages).toEqual([])
  })

  it('disables concurrent new-chat creation while one is in flight', async () => {
    let resolveCreate: (session: StudioChatSessionRecord) => void = () => {}
    mockApi.createStudioChatSession.mockImplementation(
      () =>
        new Promise<StudioChatSessionRecord>((resolve) => {
          resolveCreate = resolve
        })
    )
    const { result } = await renderChat()

    let first: Promise<boolean | undefined> | undefined
    act(() => {
      first = result.current.startSession('kimi')
    })
    await waitFor(() => expect(result.current.starting).toBe(true))

    await act(async () => {
      await result.current.startSession('kimi')
    })
    expect(mockApi.createStudioChatSession).toHaveBeenCalledTimes(1)

    await act(async () => {
      resolveCreate(sessionRecord({ id: 's2' }))
      await first
    })
    expect(result.current.starting).toBe(false)
    expect(result.current.activeSessionId).toBe('s2')
  })

  it('applies the resumed snapshot and invalidates the sessions list cache', async () => {
    mockResume.resumeStudioChatSession.mockResolvedValue(
      sessionRecord({ status: 'idle' })
    )
    const { result } = await renderChat()
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')

    await act(async () => {
      await result.current.resume()
    })

    expect(mockResume.resumeStudioChatSession).toHaveBeenCalledWith('ws1', 's1')
    // sessions 列表缓存失效：下拉里不再长期滞留「（已关闭）」。
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['studio-chat-sessions', 'ws1'],
    })
  })

  it('ignores a resume response that lands after switching sessions', async () => {
    type ResumeResult = Awaited<
      ReturnType<typeof resumeApi.resumeStudioChatSession>
    >
    let resolveResume: (session: ResumeResult) => void = () => {}
    mockResume.resumeStudioChatSession.mockImplementation(
      () =>
        new Promise<ResumeResult>((resolve) => {
          resolveResume = resolve
        })
    )
    const { result } = await renderChat()

    let resumeDone: Promise<void> | undefined
    act(() => {
      resumeDone = result.current.resume()
    })
    await act(async () => {
      await result.current.selectSession('s2')
    })
    await act(async () => {
      resolveResume(sessionRecord({ id: 's1', status: 'idle' }))
      await resumeDone
    })

    // 旧会话的 resume 响应不得覆盖当前选中会话的快照。
    expect(result.current.activeSessionId).toBe('s2')
    expect(result.current.session?.id).not.toBe('s1')
  })

  it('codex P2 复审轮：startSession 迟到响应不写入已切换的 workspace（快照守卫）', async () => {
    // ws1 发起 startSession（挂起）→ 切 ws2 → ws1 的迟到成功不得把
    // session/activeSessionId 写进 B（随后消息拉取会以 B 的 workspace
    // 请求 A 的 session）。会话列表按 workspace 分（ws2 为空，排除记忆
    // 恢复噪音——同下方「clears the active session」用例的模式）。
    mockApi.fetchStudioChatSessions.mockImplementation((ws: string) =>
      Promise.resolve(ws === 'ws1' ? [sessionRecord()] : [])
    )
    let resolveCreate!: (record: StudioChatSessionRecord) => void
    mockApi.createStudioChatSession.mockReturnValue(
      new Promise((resolve) => {
        resolveCreate = resolve
      })
    )
    const view = renderHook(({ ws }: { ws: string }) => useStudioChat(ws), {
      wrapper,
      initialProps: { ws: 'ws1' },
    })
    await waitFor(() =>
      expect(mockApi.fetchStudioChatSessions).toHaveBeenCalled()
    )
    await act(async () => {
      void view.result.current.startSession('kimi')
    })
    expect(view.result.current.starting).toBe(true)

    view.rerender({ ws: 'ws2' })
    // 切换即重置瞬态：starting 不得泄漏进 B。
    await waitFor(() => expect(view.result.current.starting).toBe(false))
    await act(async () => {
      resolveCreate(sessionRecord({ id: 's-new' }))
    })
    expect(view.result.current.activeSessionId).toBeNull()
    expect(view.result.current.session).toBeNull()
  })

  it('codex P2 复审轮：切换 workspace 清空 actionError；startSession 迟到失败不写入新 workspace', async () => {
    // 先在 ws1 制造一次失败：actionError 出现。会话列表置空——否则记忆
    // 恢复效应自动选中 s1、SSE open 触发全量回取（runAction 起手清
    //  actionError）会把失败擦掉（与本用例无关的既有噪音）。
    mockApi.fetchStudioChatSessions.mockResolvedValue([])
    mockApi.createStudioChatSession.mockRejectedValueOnce(new Error('409 冲突'))
    const view = renderHook(({ ws }: { ws: string }) => useStudioChat(ws), {
      wrapper,
      initialProps: { ws: 'ws1' },
    })
    await waitFor(() =>
      expect(mockApi.fetchStudioChatSessions).toHaveBeenCalled()
    )
    await act(async () => {
      await view.result.current.startSession('kimi')
    })
    expect(view.result.current.actionError).toBe('409 冲突')

    // 切换即清空（A 的错误不泄漏进 B）。
    view.rerender({ ws: 'ws2' })
    await waitFor(() => expect(view.result.current.actionError).toBeNull())

    // 再补一刀迟到失败：ws1 发起（挂起）→ 已在 ws2 → reject 落地不写入。
    let rejectCreate!: (reason: Error) => void
    mockApi.createStudioChatSession.mockReturnValue(
      new Promise((_, reject) => {
        rejectCreate = reject
      })
    )
    view.rerender({ ws: 'ws1' })
    await act(async () => {
      void view.result.current.startSession('kimi')
    })
    view.rerender({ ws: 'ws2' })
    await act(async () => {
      rejectCreate(new Error('迟到的失败'))
    })
    expect(view.result.current.actionError).toBeNull()
  })

  it('codex P2 第六轮：startSession 第二个异步窗口——invalidate 在途时切 workspace，落地不写 A 的会话', async () => {
    // 创建已成功（第一守卫通过），invalidateQueries 的 refetch 挂起（第二
    // 窗口敞开）→ 切 ws2 → resolve → 不写 A 的 created。
    mockApi.fetchStudioChatSessions.mockImplementation((ws: string) =>
      Promise.resolve(ws === 'ws1' ? [sessionRecord()] : [])
    )
    mockApi.createStudioChatSession.mockResolvedValue(
      sessionRecord({ id: 's-new' })
    )
    let resolveInvalidate!: () => void
    vi.spyOn(testClient, 'invalidateQueries').mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          resolveInvalidate = resolve
        })
    )
    const view = renderHook(({ ws }: { ws: string }) => useStudioChat(ws), {
      wrapper,
      initialProps: { ws: 'ws1' },
    })
    await waitFor(() =>
      expect(mockApi.fetchStudioChatSessions).toHaveBeenCalled()
    )
    await act(async () => {
      void view.result.current.startSession('kimi')
    })
    await waitFor(() =>
      expect(mockApi.createStudioChatSession).toHaveBeenCalled()
    )

    view.rerender({ ws: 'ws2' })
    await act(async () => {
      resolveInvalidate()
    })
    // 不写 A 的会话（无修复时这里会是 s-new——revert 即红）。
    expect(view.result.current.activeSessionId).toBeNull()
    expect(view.result.current.session).toBeNull()
  })

  it('clears the active session when the workspace changes', async () => {
    mockApi.fetchStudioChatSessions.mockImplementation((workspaceId: string) =>
      Promise.resolve(workspaceId === 'ws1' ? [sessionRecord()] : [])
    )
    const view = renderHook(({ ws }: { ws: string }) => useStudioChat(ws), {
      wrapper,
      initialProps: { ws: 'ws1' },
    })
    await waitFor(() =>
      expect(mockApi.fetchStudioChatSessions).toHaveBeenCalled()
    )
    await act(async () => {
      await view.result.current.selectSession('s1')
    })
    expect(storage.getItem('studio-chat.active-session.ws1')).toBe('s1')

    view.rerender({ ws: 'ws2' })

    await waitFor(() => expect(view.result.current.activeSessionId).toBeNull())
    // 旧选中不得写进新 workspace 的记忆；旧 workspace 的记忆本身保留。
    expect(storage.getItem('studio-chat.active-session.ws2')).toBeNull()
    expect(storage.getItem('studio-chat.active-session.ws1')).toBe('s1')
  })

  it('the default list response feeds the retention cache (#1041)', async () => {
    mockApi.fetchStudioChatSessions.mockImplementation(
      async (_ws: string, onRetention?: (days: number) => void) => {
        onRetention?.(14)
        return [sessionRecord()]
      }
    )
    renderHook(() => useStudioChat('ws1'), { wrapper })
    await waitFor(() =>
      expect(testClient.getQueryData(studioChatRetentionKey('ws1'))).toBe(14)
    )
  })
})
