import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'
import { Route, Routes } from 'react-router-dom'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { MemoryRouter } from '../../testing/TestMemoryRouter'
import { JobProgressPanel } from './JobProgressPanel'
import * as jobApi from '../../api/jobApi'
import type { JobNode, NodeRun } from '../../types/jobTypes'

vi.mock('../../api/jobApi', () => ({
  fetchJobLog: vi.fn(),
  fetchRunTokenUsage: vi.fn(),
}))

const mockFetchJobLog = vi.mocked(jobApi.fetchJobLog)
const mockFetchRunTokenUsage = vi.mocked(jobApi.fetchRunTokenUsage)

const mockNodes: JobNode[] = [
  {
    id: 1,
    job_id: 'j1',
    node_key: 'extract',
    label: '提取',
    status: 'completed',
    after: [],
    created_at: '2026-06-09T07:59:00Z',
    started_at: '2026-06-09T08:00:00Z',
    finished_at: '2026-06-09T08:00:12Z',
    error_message: '',
    stale_reason: '',
    capability: 'extract',
    inputs: [],
    outputs: [],
    execution_type: 'code',
    executor_kind: 'code',
    executor_id: 'local-1',
  },
  {
    id: 2,
    job_id: 'j1',
    node_key: 'generate',
    label: '生成',
    status: 'running',
    after: ['extract'],
    created_at: '2026-06-09T07:59:00Z',
    started_at: '2026-06-09T08:00:13Z',
    error_message: '',
    stale_reason: '',
    capability: 'generate',
    inputs: [],
    outputs: [],
    execution_type: 'agent',
    executor_kind: null,
    executor_id: null,
    agent_id: 'generate',
  },
]

const mockRuns: NodeRun[] = [
  {
    id: 1,
    job_id: 'j1',
    node_key: 'extract',
    status: 'completed',
    started_at: '2026-06-09T08:00:00Z',
    finished_at: '2026-06-09T08:00:12Z',
    command_json: '[]',
    exit_code: 0,
    log_path: '/logs/jobs/run.log',
    error_message: '',
    run_dir: '',
    session_dir: '',
    runner: '',
    skill_version: '',
    skill: '',
  },
]

function renderWithClient(ui: ReactElement) {
  return render(ui, { wrapper: TestQueryProvider })
}

describe('JobProgressPanel', () => {
  beforeEach(() => {
    mockFetchJobLog.mockReset()
    mockFetchRunTokenUsage
      .mockReset()
      .mockImplementation(() => new Promise(() => {}))
  })

  it('renders node labels and statuses', () => {
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )

    expect(screen.getAllByText('提取').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('生成').length).toBeGreaterThanOrEqual(1)
  })

  it('opens JobLogDialog when view log is clicked', async () => {
    mockFetchJobLog.mockResolvedValue({
      run_id: 1,
      log: 'log content',
      truncated: false,
    })

    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )

    fireEvent.click(screen.getByText('日志'))
    await waitFor(() => {
      expect(screen.getByText('log content')).toBeInTheDocument()
    })
  })

  it('does not render log_path in the timeline', () => {
    const { container } = renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )

    expect(container.textContent).not.toContain('/logs/jobs/run.log')
  })

  it('fetches log by job and run identity', async () => {
    mockFetchJobLog.mockResolvedValue({
      run_id: 1,
      log: 'log content',
      truncated: false,
    })

    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )

    fireEvent.click(screen.getByText('日志'))
    await waitFor(() => {
      expect(mockFetchJobLog).toHaveBeenCalledWith('j1', 1)
    })
  })

  it('does not render stage title', () => {
    const { container } = renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )
    expect(container.textContent).not.toContain('阶段明细')
  })

  it('renders stale node with pending visual and label', () => {
    const staleNodes = [
      {
        ...mockNodes[0],
        node_key: 'review',
        label: '审核',
        status: 'stale',
        started_at: '2026-06-09T08:00:00Z',
        finished_at: '2026-06-09T08:00:05Z',
      },
    ]
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={staleNodes}
        runs={[]}
        onOpenDagDialog={vi.fn()}
      />
    )
    expect(screen.getByText('审核')).toBeInTheDocument()
    expect(screen.getByText('已过期')).toBeInTheDocument()
  })

  it('shows wait time instead of full datetime', () => {
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )
    expect(
      screen.getAllByText(/\d+时\d+分\d+秒|\d+分\d+秒|\d+秒/).length
    ).toBeGreaterThanOrEqual(1)
    expect(screen.queryByText(/2026\/6\/9 08:00:00/)).not.toBeInTheDocument()
  })

  it('computes downstream wait time from dependency finish, not job creation', () => {
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )
    // generate started 13s after job creation, but only 1s after extract finished.
    expect(screen.getByText('1秒')).toBeInTheDocument()
  })

  it('uses node created_at instead of job created_at for wait time', () => {
    const rerunNodes = [
      {
        ...mockNodes[0],
        created_at: '2026-06-10T08:00:00Z',
        started_at: '2026-06-10T08:00:01Z',
      },
    ]
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={rerunNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )
    // Wait time should be 1s (from node created_at to started_at), not ~29h.
    expect(screen.getByText('1秒')).toBeInTheDocument()
  })

  it('renders type chips for both code and agent nodes (#1180 UI 验收返工)', () => {
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )
    expect(screen.getByText('代码')).toBeInTheDocument()
    // agent 节点同样带类型 chip，词汇沿用 DAG badge 的 type 词汇；退役的
    // 「Pi Agent」词条已摘除。
    expect(screen.getByText('agent')).toBeInTheDocument()
    expect(screen.queryByText('Pi Agent')).not.toBeInTheDocument()
  })

  it('#1412: suppresses timeline code chips for start/approval nodes without capability', () => {
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={[
          {
            ...mockNodes[0],
            node_key: '_start',
            label: '入口',
            capability: '',
          },
          {
            ...mockNodes[0],
            node_key: 'review_gate_new',
            label: '审批',
            capability: '',
          },
          {
            ...mockNodes[0],
            node_key: 'review_gate_legacy',
            label: '旧审批',
            capability: '',
            execution_type: undefined,
          },
        ]}
        runs={[]}
        onOpenDagDialog={vi.fn()}
      />
    )

    expect(screen.queryByText('代码')).not.toBeInTheDocument()
  })

  it('keeps legacy type chips when an old backend omits execution_type', () => {
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes.map((node) => ({
          ...node,
          execution_type: undefined,
        }))}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )

    expect(screen.getByText('代码')).toBeInTheDocument()
    expect(screen.getByText('agent')).toBeInTheDocument()
  })

  it('renders no type chip for route_error even if legacy fields disagree', () => {
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={[
          {
            ...mockNodes[1],
            execution_type: null,
            executor_kind: 'code',
            agent_id: 'stale-agent',
          },
        ]}
        runs={[]}
        onOpenDagDialog={vi.fn()}
      />
    )

    expect(screen.queryByText('代码')).not.toBeInTheDocument()
    expect(screen.queryByText('agent')).not.toBeInTheDocument()
  })

  it('renders the run skill version when present (#410)', () => {
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={[
          {
            ...mockRuns[0],
            skill_version: 'latest@abc123def456',
            skill: '',
          },
        ]}
        onOpenDagDialog={vi.fn()}
      />
    )
    expect(screen.getByText('latest@abc123def456')).toBeInTheDocument()
  })

  it('omits the skill version badge when the run has none (#410)', () => {
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={[{ ...mockRuns[0], skill_version: '' }]}
        onOpenDagDialog={vi.fn()}
      />
    )
    expect(screen.queryByText(/Skill 版本/)).not.toBeInTheDocument()
  })

  it('hides old run errors and logs after a node rerun', () => {
    const rerunNodes = [
      {
        ...mockNodes[0],
        node_key: 'generate',
        label: '生成',
        status: 'stale',
        created_at: '2026-06-10T08:00:00Z',
        started_at: null,
        finished_at: null,
        error_message: '',
      },
    ]
    const oldFailedRuns = [
      {
        ...mockRuns[0],
        id: 2,
        node_key: 'generate',
        status: 'failed',
        started_at: '2026-06-09T08:00:00Z',
        finished_at: '2026-06-09T08:00:05Z',
        error_message: 'previous failure',
        log_path: '/logs/old.log',
      },
    ]
    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={rerunNodes}
        runs={oldFailedRuns}
        onOpenDagDialog={vi.fn()}
      />
    )
    expect(screen.queryByText('错误详情')).not.toBeInTheDocument()
    expect(screen.queryByText('日志')).not.toBeInTheDocument()
  })

  it('keeps token totals out of the compact run action', async () => {
    mockFetchRunTokenUsage.mockResolvedValue({
      job_id: 'j1',
      run_id: 1,
      usage: {
        node_run_id: 1,
        node_key: 'extract',
        provider: 'openai',
        model: 'gpt-4o',
        skill_version: 'v1.2.3',
        message_count: 3,
        input_tokens: 1000,
        output_tokens: 200,
        cache_read_tokens: 50,
        total_tokens: 1250,
        cost: {
          input: 0.005,
          output: 0.003,
          cache_read: 0.0001,
          total: 0.0081,
          currency: 'USD',
        },
        pricing_missing: false,
        is_complete: true,
        usage_source: 'events_jsonl',
      },
      reason: null,
    })

    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )
    await waitFor(() => {
      expect(mockFetchRunTokenUsage).toHaveBeenCalledWith(
        'j1',
        1,
        expect.any(AbortSignal)
      )
    })

    const token = screen.getByRole('button', { name: 'Token' })
    expect(token).toHaveTextContent('Token')
    expect(screen.queryByText(/Token: 1,250/)).not.toBeInTheDocument()
    expect(screen.queryByText(/USD 0.0081/)).not.toBeInTheDocument()
    await userEvent.setup().click(token)
    expect(await screen.findByText('1,250')).toBeInTheDocument()
    expect(screen.getByText('USD 0.0081')).toBeInTheDocument()
  })

  it('opens token usage details in a dialog', async () => {
    mockFetchRunTokenUsage.mockResolvedValue({
      job_id: 'j1',
      run_id: 1,
      usage: {
        node_run_id: 1,
        node_key: 'extract',
        provider: 'openai',
        model: 'gpt-4o',
        skill_version: 'v1.2.3',
        message_count: 3,
        input_tokens: 1000,
        output_tokens: 200,
        cache_read_tokens: 50,
        total_tokens: 1250,
        cost: {
          input: 0.005,
          output: 0.003,
          cache_read: 0.0001,
          total: 0.0081,
          currency: 'USD',
        },
        pricing_missing: false,
        is_complete: true,
        usage_source: 'events_jsonl',
      },
      reason: null,
    })

    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )
    await waitFor(() => {
      expect(mockFetchRunTokenUsage).toHaveBeenCalledWith(
        'j1',
        1,
        expect.any(AbortSignal)
      )
    })

    await userEvent.setup().click(screen.getByRole('button', { name: 'Token' }))

    expect(
      screen.getByRole('dialog', { name: 'Token 用量' })
    ).toBeInTheDocument()
    expect(await screen.findByText('openai / gpt-4o')).toBeInTheDocument()
    expect(screen.getByText('v1.2.3')).toBeInTheDocument()
    expect(screen.getByText('Token 明细')).toBeInTheDocument()
    expect(screen.getByText('费用明细')).toBeInTheDocument()
  })

  it('does not block log button when token usage is missing', async () => {
    mockFetchJobLog.mockResolvedValue({
      run_id: 1,
      log: 'log content',
      truncated: false,
    })
    mockFetchRunTokenUsage.mockResolvedValue({
      job_id: 'j1',
      run_id: 1,
      usage: null,
      reason: 'no token usage recorded for run',
    })

    renderWithClient(
      <JobProgressPanel
        jobId="j1"
        nodes={mockNodes}
        runs={mockRuns}
        onOpenDagDialog={vi.fn()}
      />
    )
    await waitFor(() => {
      expect(mockFetchRunTokenUsage).toHaveBeenCalledWith(
        'j1',
        1,
        expect.any(AbortSignal)
      )
    })

    fireEvent.click(screen.getByText('日志'))
    await waitFor(() => {
      expect(screen.getByText('log content')).toBeInTheDocument()
    })
  })

  it('renders 排查 on failed nodes only when onOpenDiagnosis is provided (#795 PR③)', () => {
    const failedNodes: JobNode[] = [
      { ...mockNodes[0], status: 'completed' },
      { ...mockNodes[1], status: 'failed', error_message: 'boom' },
    ]
    renderWithClient(
      <JobProgressPanel jobId="j1" nodes={failedNodes} runs={mockRuns} />
    )
    // 未提供 onOpenDiagnosis（无 Dock 宿主）→ 不渲染排查入口。
    expect(screen.queryByText('排查')).not.toBeInTheDocument()
  })

  it('forwards the failed node context to onOpenDiagnosis (#795 PR③：Dock 宿主在 JobDetailPage)', () => {
    const onOpenDiagnosis = vi.fn()
    const failedNodes: JobNode[] = [
      { ...mockNodes[1], status: 'failed', error_message: 'boom' },
    ]
    render(
      <MemoryRouter initialEntries={['/workspaces/ws1/jobs/j1']}>
        <Routes>
          <Route
            path="/workspaces/:workspaceId/jobs/:jobId"
            element={
              <JobProgressPanel
                jobId="j1"
                nodes={failedNodes}
                runs={[]}
                onOpenDiagnosis={onOpenDiagnosis}
              />
            }
          />
        </Routes>
      </MemoryRouter>
    )

    fireEvent.click(screen.getByText('排查'))

    // 上下文注入语义与旧弹窗等价：nodeKey + nodeLabel 上行给 Dock 宿主。
    expect(onOpenDiagnosis).toHaveBeenCalledWith({
      nodeKey: 'generate',
      nodeLabel: '生成',
    })
  })
})
