import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from '../../testing/TestMemoryRouter'
import { JobListItem } from './JobListItem'
import type { JobSummary } from '../../types/jobTypes'

// 排查入口（#329）会挂载诊断面板；无可用 agent 时面板停在空态，无需真实后端。
vi.mock('../../features/workflowStudio/chat/studioChatApi', () => ({
  fetchStudioChatAgents: vi.fn().mockResolvedValue([]),
  fetchStudioChatSessions: vi.fn().mockResolvedValue([]),
  fetchStudioChatMessages: vi.fn().mockResolvedValue([]),
  fetchStudioChatHistoryPage: vi.fn(),
  fetchStudioChatSession: vi.fn(),
  createStudioChatSession: vi.fn(),
  sendStudioChatMessage: vi.fn(),
  cancelStudioChatTurn: vi.fn(),
  setStudioChatAllowAll: vi.fn(),
  answerStudioChatPermission: vi.fn(),
  updateStudioChatContext: vi.fn(),
}))

const mockJob: JobSummary = {
  id: 'j1',
  workspace_id: 'ws1',
  source_id: 'Q100',
  source_type: 'question',
  title: 'Algebra Problem',
  status: 'running',
  batch_id: 'b1',
  created_at: new Date(Date.now() - 2 * 60 * 1000).toISOString(),
  updated_at: new Date().toISOString(),
  storage_dir: '/tmp/j1',
  error_message: '',
  error_summary: '',
  completed_nodes: 2,
  total_nodes: 5,
  workflow_revision_id: '',
  workflow_definition_hash: '',
  outcome: '',
  current_workflow_revision_id: '',
  current_workflow_revision_version: null,
  workflow_version: null,
  is_workflow_outdated: false,
  packed: 0,
  active_node_key: 'natural_language_reading',
  node_summaries: [
    {
      node_key: 'question_understanding',
      label: '题目理解',
      status: 'completed',
      error_message: '',
    },
    {
      node_key: 'natural_language_reading',
      label: '自然语言阅读',
      status: 'running',
      error_message: '',
    },
    {
      node_key: 'assemble_package',
      label: '打包组装',
      status: 'failed',
      error_message: 'assemble failed',
    },
    {
      node_key: 'faq_generation',
      label: 'FAQ 生成',
      status: 'pending',
      error_message: '',
    },
  ],
}

describe('JobListItem', () => {
  it('renders title and description with source type and id', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={mockJob}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('Algebra Problem')).toBeInTheDocument()
    expect(screen.getByText(/题目 · Q100/)).toBeInTheDocument()
    expect(screen.getByText('运行中')).toBeInTheDocument()
  })

  it('renders workflow version and latest version for outdated jobs', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            workflow_version: 2,
            current_workflow_revision_version: 4,
            is_workflow_outdated: true,
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('v2')).toBeInTheDocument()
    expect(screen.getByText('v4')).toBeInTheDocument()
  })

  it('shows "未命名" title when title is missing', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{ ...mockJob, title: '' }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('未命名')).toBeInTheDocument()
    expect(screen.getByText(/题目 · Q100/)).toBeInTheDocument()
  })

  it('checkbox checked state matches prop', () => {
    const { rerender } = render(
      <MemoryRouter>
        <JobListItem
          job={mockJob}
          selected={false}
          selectMode={true}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    const checkbox = screen.getByRole('checkbox') as HTMLInputElement
    expect(checkbox.checked).toBe(false)

    rerender(
      <MemoryRouter>
        <JobListItem
          job={mockJob}
          selected={true}
          selectMode={true}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(checkbox.checked).toBe(true)
  })

  it('renders persisted node stepper with statuses', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={mockJob}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(
      screen.getByRole('listitem', { name: '题目理解: completed' })
    ).toHaveAttribute('data-status', 'completed')
    expect(
      screen.getByRole('listitem', { name: '自然语言阅读: running' })
    ).toHaveAttribute('data-status', 'running')
    expect(
      screen.getByRole('listitem', { name: '打包组装: failed' })
    ).toHaveAttribute('data-status', 'failed')
  })

  it('shows active node label on the left of stepper and hides relative time', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={mockJob}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    const activeLabel = screen.getByText('自然语言阅读')
    expect(activeLabel).toBeInTheDocument()
    expect(activeLabel.tagName.toLowerCase()).toBe('span')
    expect(screen.queryByText(/当前：/)).not.toBeInTheDocument()
    expect(screen.queryByText(/前$/)).not.toBeInTheDocument()
  })

  it('does not render node labels under the stepper', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={mockJob}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('自然语言阅读')).toBeInTheDocument()
    expect(screen.queryByText('题目理解')).not.toBeInTheDocument()
    expect(screen.queryByText('打包组装')).not.toBeInTheDocument()
    expect(screen.queryByText('FAQ 生成')).not.toBeInTheDocument()
  })

  it('renders error summary when present', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{ ...mockJob, error_summary: 'assemble failed' }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )
    expect(screen.getByText('assemble failed')).toBeInTheDocument()
    const errorSpan = screen.getByText('assemble failed')
    expect(errorSpan).toHaveAttribute('title', 'assemble failed')
  })

  it('passes totalNodes to JobNodeStepper for empty summaries', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{ ...mockJob, node_summaries: [], active_node_key: '' }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    const segments = screen.getAllByRole('listitem')
    expect(segments).toHaveLength(5)
    segments.forEach((segment) => {
      expect(segment).toHaveAttribute('data-status', 'pending')
    })
  })

  it('shows pending placeholder label when summaries are empty but totalNodes is set', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            status: 'pending',
            node_summaries: [],
            active_node_key: '',
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('待调度')).toBeInTheDocument()
  })

  it('shows first pending node label when no active node is set', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            status: 'pending',
            active_node_key: '',
            node_summaries: [
              {
                node_key: 'question_understanding',
                label: '题目理解',
                status: 'completed',
                error_message: '',
              },
              {
                node_key: 'faq_generation',
                label: 'FAQ 生成',
                status: 'pending',
                error_message: '',
              },
            ],
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('FAQ 生成')).toBeInTheDocument()
  })

  it('shows the approval gate label when the job parks at an approval gate', () => {
    // #1277：停在审批门时当前节点是门本身，不是下游首个 pending。
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            status: 'awaiting_approval',
            active_node_key: '',
            node_summaries: [
              {
                node_key: 'question_understanding',
                label: '题目理解',
                status: 'completed',
                error_message: '',
              },
              {
                node_key: 'manual_approval',
                label: '人工审批',
                status: 'awaiting_approval',
                error_message: '',
              },
              {
                node_key: 'faq_generation',
                label: 'FAQ 生成',
                status: 'pending',
                error_message: '',
              },
            ],
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('人工审批')).toBeInTheDocument()
    expect(screen.queryByText('FAQ 生成')).not.toBeInTheDocument()
    expect(
      screen.getByRole('listitem', { name: '人工审批: awaiting_approval' })
    ).toHaveAttribute('data-active', 'true')
  })

  it('shows the ready node label when a node is ready to run', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            status: 'pending',
            active_node_key: '',
            node_summaries: [
              {
                node_key: 'question_understanding',
                label: '题目理解',
                status: 'completed',
                error_message: '',
              },
              {
                node_key: 'assemble_package',
                label: '打包组装',
                status: 'ready',
                error_message: '',
              },
              {
                node_key: 'faq_generation',
                label: 'FAQ 生成',
                status: 'pending',
                error_message: '',
              },
            ],
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('打包组装')).toBeInTheDocument()
    expect(screen.queryByText('FAQ 生成')).not.toBeInTheDocument()
  })

  it('trusts the server-provided active_node_key over the fallback chain', () => {
    // server 给了权威值用权威值：即使回退链会命中 failed 节点。
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            status: 'awaiting_approval',
            active_node_key: 'manual_approval',
            node_summaries: [
              {
                node_key: 'assemble_package',
                label: '打包组装',
                status: 'failed',
                error_message: 'assemble failed',
              },
              {
                node_key: 'manual_approval',
                label: '人工审批',
                status: 'awaiting_approval',
                error_message: '',
              },
            ],
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('人工审批')).toBeInTheDocument()
    expect(screen.queryByText('打包组装')).not.toBeInTheDocument()
  })

  it('prefers the failed node over a parked approval gate in the fallback chain', () => {
    // 并行分支「一门一败」：failed 保持优先（scheduler 语义，#1277）。
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            status: 'failed',
            active_node_key: '',
            node_summaries: [
              {
                node_key: 'manual_approval',
                label: '人工审批',
                status: 'awaiting_approval',
                error_message: '',
              },
              {
                node_key: 'assemble_package',
                label: '打包组装',
                status: 'failed',
                error_message: 'assemble failed',
              },
            ],
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('打包组装')).toBeInTheDocument()
  })

  it('shows failed node label for failed jobs', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            status: 'failed',
            active_node_key: '',
            node_summaries: [
              {
                node_key: 'question_understanding',
                label: '题目理解',
                status: 'completed',
                error_message: '',
              },
              {
                node_key: 'assemble_package',
                label: '打包组装',
                status: 'failed',
                error_message: 'assemble failed',
              },
            ],
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('打包组装')).toBeInTheDocument()
  })

  it('shows packed badge when job is packed', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{ ...mockJob, packed: 1 }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('已打包')).toBeInTheDocument()
  })

  it('shows paused badge when execution is paused on a non-paused status', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            execution_control: {
              mode: 'full',
              target_node_key: null,
              paused: true,
              pause_reason: 'smoke hold (user:1)',
            },
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('已暂停')).toBeInTheDocument()
  })

  it('does not duplicate the paused badge when status is already paused', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            status: 'paused',
            execution_control: {
              mode: 'full',
              target_node_key: null,
              paused: true,
              pause_reason: 'target_reached',
            },
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getAllByText('已暂停')).toHaveLength(1)
  })

  it('does not show paused badge when execution is not paused', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={mockJob}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.queryByText('已暂停')).not.toBeInTheDocument()
  })

  it('does not show packed badge when job is not packed', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{ ...mockJob, packed: 0 }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.queryByText('已打包')).not.toBeInTheDocument()
  })

  it('shows last completed node label for completed jobs', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            status: 'completed',
            active_node_key: '',
            node_summaries: [
              {
                node_key: 'question_understanding',
                label: '题目理解',
                status: 'completed',
                error_message: '',
              },
              {
                node_key: 'assemble_package',
                label: '打包组装',
                status: 'completed',
                error_message: '',
              },
            ],
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
        />
      </MemoryRouter>
    )

    expect(screen.getByText('打包组装')).toBeInTheDocument()
  })

  it('shows the 排查 entry on failed jobs and opens the diagnosis dialog', async () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={{
            ...mockJob,
            status: 'failed',
            active_node_key: 'assemble_package',
          }}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
          workspaceId="ws1"
        />
      </MemoryRouter>
    )

    const entry = screen.getByRole('button', { name: '排查' })
    fireEvent.click(entry)

    // 行点击导航不得触发；弹窗按失败节点名绑定上下文。
    const dialog = await screen.findByRole('dialog', { name: '排查：打包组装' })
    expect(dialog).toBeInTheDocument()
    await screen.findByText(/未检测到可用的 ACP agent/)
  })

  it('hides the 排查 entry for non-failed jobs or missing workspace', () => {
    render(
      <MemoryRouter>
        <JobListItem
          job={mockJob}
          selected={false}
          selectMode={false}
          onToggleSelect={vi.fn()}
          workspaceId="ws1"
        />
      </MemoryRouter>
    )
    // mockJob.status === 'running'
    expect(screen.queryByRole('button', { name: '排查' })).toBeNull()
  })
})

describe('JobListItem compact labels at 390px', () => {
  it('replaces the duplicated source summary with the label row while preserving status', () => {
    const previous = globalThis.matchMedia
    globalThis.matchMedia = ((query: string) => ({
      matches: query === '(max-width:760px)',
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    })) as unknown as typeof globalThis.matchMedia
    try {
      render(
        <MemoryRouter>
          <JobListItem
            job={{
              ...mockJob,
              labels: ['待复核'],
              label_details: [{ id: 'l1', name: '待复核', color: 'orange' }],
            }}
            selected={false}
            selectMode={false}
            onToggleSelect={vi.fn()}
            workspaceId="ws1"
          />
        </MemoryRouter>
      )

      expect(screen.getByLabelText('待复核，橙色')).toBeInTheDocument()
      expect(screen.queryByText(/题目 · Q100/)).not.toBeInTheDocument()
      expect(screen.queryByText('自然语言阅读')).not.toBeInTheDocument()
      expect(
        screen.getByRole('listitem', { name: '自然语言阅读: running' })
      ).toBeInTheDocument()
    } finally {
      globalThis.matchMedia = previous
    }
  })
})
