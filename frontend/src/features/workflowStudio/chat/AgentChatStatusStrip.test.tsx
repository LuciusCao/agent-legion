import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { AgentChatStatusStrip } from './AgentChatStatusStrip'
import type { StudioChat } from './useStudioChat'
import type { StudioChatSessionRecord } from './studioChatApi'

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

function fakeChat(overrides?: Record<string, unknown>): StudioChat {
  return {
    session: sessionRecord(),
    messages: [],
    busy: false,
    closed: false,
    lastRunMs: null,
    lastTerminalEvent: null,
    lastRunCancelled: false,
    resuming: false,
    resume: vi.fn(),
    cancel: vi.fn(),
    ...overrides,
  } as unknown as StudioChat
}

function fakeQueue(count = 0, slowSend = false) {
  return {
    queuedMessages: Array.from({ length: count }, (_, i) => ({
      id: `q${i}`,
      text: `消息 ${i}`,
    })),
    submit: vi.fn(),
    remove: vi.fn(),
    slowSend,
  }
}

function renderStrip(
  chatOverrides?: Record<string, unknown>,
  queueCount = 0,
  slowSend = false
) {
  return render(
    <AgentChatStatusStrip
      chat={fakeChat(chatOverrides)}
      queue={fakeQueue(queueCount, slowSend)}
    />
  )
}

describe('AgentChatStatusStrip', () => {
  it('renders nothing when there is no status to show', () => {
    const { container } = renderStrip()
    expect(container).toBeEmptyDOMElement()
  })

  it('shows a calm 正在恢复对话… while a send is slow (#1121)', () => {
    renderStrip(undefined, 0, true)
    const runState = screen.getByLabelText('运行状态')
    expect(runState).toHaveTextContent('正在恢复对话…')
    expect(runState).not.toHaveTextContent('已中断')
    expect(
      screen.queryByRole('button', { name: '继续对话' })
    ).not.toBeInTheDocument()
  })

  it('masks the transient error snapshot during an auto-resume send (#1121)', () => {
    // 自动恢复途中会话行短暂落 error：慢发送提示优先于「会话已中断」。
    renderStrip(
      { closed: true, session: sessionRecord({ status: 'error' }) },
      0,
      true
    )
    const runState = screen.getByLabelText('运行状态')
    expect(runState).toHaveTextContent('正在恢复对话…')
    expect(runState).not.toHaveTextContent('会话已中断')
  })

  it('shows the busy state without an inline cancel button (#787)', () => {
    renderStrip({
      busy: true,
      session: sessionRecord({ status: 'running' }),
    })
    const runState = screen.getByLabelText('运行状态')
    expect(runState).toHaveTextContent('运行中')
    // #787：取消按钮移到 composer 工具行（发送/排队按钮旁），状态行不再内嵌。
    expect(
      screen.queryByRole('button', { name: '取消' })
    ).not.toBeInTheDocument()
  })

  it('labels awaiting_permission and starting distinctly', () => {
    const { unmount } = renderStrip({
      busy: true,
      session: sessionRecord({ status: 'awaiting_permission' }),
    })
    expect(screen.getByLabelText('运行状态')).toHaveTextContent('等待权限确认')
    unmount()
    renderStrip({
      busy: true,
      session: sessionRecord({ status: 'starting' }),
    })
    expect(screen.getByLabelText('运行状态')).toHaveTextContent(
      '正在启动 agent'
    )
  })

  it('shows 已完成 with the duration after a normal turn end', () => {
    renderStrip({ lastRunMs: 65_000, lastTerminalEvent: 'turn_end' })
    expect(screen.getByLabelText('运行状态')).toHaveTextContent(
      '已完成 · 用时 1m5s'
    )
  })

  it('shows 已超时终止 instead of 已完成 after a timeout (#693)', () => {
    renderStrip({ lastRunMs: 3_600_000, lastTerminalEvent: 'turn_timeout' })
    const runState = screen.getByLabelText('运行状态')
    expect(runState).toHaveTextContent('已超时终止 · 用时 60m0s')
    expect(runState).not.toHaveTextContent('已完成')
  })

  /** #675：取消轮的收尾展示——stopReason=cancelled 的 turn_end 不再伪装成
   * 「已完成」（已完成的工具成果其实是真实存在的），也不再静默无提示。 */
  it('renders the cancelled run distinctly from a completed run (#675)', () => {
    renderStrip({
      lastRunMs: 65_000,
      lastTerminalEvent: 'turn_end',
      lastRunCancelled: true,
    })
    const runState = screen.getByLabelText('运行状态')
    expect(runState).toHaveTextContent('已取消')
    expect(runState).toHaveTextContent('已运行 1m5s')
    expect(runState).toHaveTextContent('可继续追问结果')
    expect(runState).not.toHaveTextContent('已完成')
  })

  it('shows 已取消 without a duration when the run timing is unavailable (#675)', () => {
    renderStrip({ lastRunCancelled: true })
    const runState = screen.getByLabelText('运行状态')
    expect(runState).toHaveTextContent('已取消')
    expect(runState).not.toHaveTextContent('已运行')
  })

  it('keeps the resumable (error/closed) branch ahead of the cancelled branch (#675)', () => {
    renderStrip({
      closed: true,
      session: sessionRecord({ status: 'error' }),
      lastRunCancelled: true,
    })
    const runState = screen.getByLabelText('运行状态')
    expect(runState).toHaveTextContent('会话已中断')
    expect(runState).not.toHaveTextContent('已取消')
    expect(screen.getByRole('button', { name: '继续对话' })).toBeInTheDocument()
  })

  it('offers 继续对话 for a closed session and resumes on click', () => {
    const resume = vi.fn()
    renderStrip({
      closed: true,
      session: sessionRecord({ status: 'closed' }),
      resume,
    })
    const runState = screen.getByLabelText('运行状态')
    expect(runState).toHaveTextContent('会话已关闭，历史记录已保留')
    fireEvent.click(screen.getByRole('button', { name: '继续对话' }))
    expect(resume).toHaveBeenCalledTimes(1)
  })

  it('labels an error session as 会话已中断', () => {
    renderStrip({
      closed: true,
      session: sessionRecord({ status: 'error' }),
    })
    expect(screen.getByLabelText('运行状态')).toHaveTextContent('会话已中断')
  })

  it('shows the queue count summary when messages are queued', () => {
    renderStrip(undefined, 2)
    expect(screen.getByLabelText('会话状态条')).toHaveTextContent('排队中 2')
  })

  it('combines run state and queue summary in a single row', () => {
    renderStrip(
      {
        busy: true,
        session: sessionRecord({ status: 'running' }),
      },
      1
    )
    const strip = screen.getByLabelText('会话状态条')
    expect(strip).toHaveTextContent('运行中')
    expect(strip).toHaveTextContent('排队中 1')
  })

  it('offers 继续对话 on an idle session after a confirmed empty turn (#882)', () => {
    const resume = vi.fn()
    const status = (seq: number, content: Record<string, unknown>) => ({
      id: `m${seq}`,
      session_id: 's1',
      kind: 'status',
      role: 'system',
      content,
      seq,
      created_at: '2026-01-01T00:00:00Z',
    })
    const messages = [
      { ...status(1, { text: 'hi' }), id: 'u1', kind: 'text', role: 'user' },
      status(2, { event: 'turn_end', stop_reason: 'end_turn' }),
      status(3, { event: 'empty_turn', message_id: 'u1' }),
    ]
    renderStrip({ messages, lastRunMs: 800, resume })
    const runState = screen.getByLabelText('运行状态')
    // 优先于「已完成」：那一轮实际上没有被处理。
    expect(runState).toHaveTextContent('上一条消息未被处理')
    expect(runState).not.toHaveTextContent('已完成')
    fireEvent.click(screen.getByRole('button', { name: '继续对话' }))
    expect(resume).toHaveBeenCalledTimes(1)
  })
})
