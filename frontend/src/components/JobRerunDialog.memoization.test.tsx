import { useState } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { JobRerunDialog } from './JobRerunDialog'
import { makeJob } from '../testing/fixtures'
import type { JobSummary, WorkflowDefinitionRecord } from '../types'
import {
  createTestQueryClient,
  TestQueryProvider,
} from '../testing/testQueryClient'
import { fetchFailedNodeRuns } from '../api'
import { previewBatchRerunJobs } from '../api/jobRerunPreviewApi'
import { submitJobRerun } from './JobRerunDialog/submitJobRerun'

vi.mock('../api', () => ({
  fetchFailedNodeRuns: vi.fn(),
}))
vi.mock('../api/jobRerunPreviewApi', () => ({
  previewBatchRerunJobs: vi.fn(),
}))

const mockFetchFailedNodeRuns = vi.mocked(fetchFailedNodeRuns)
const mockPreview = vi.mocked(previewBatchRerunJobs)
const previewResponse = {
  total_count: 1,
  eligible_count: 1,
  plans: [
    {
      job_id: 'j1',
      planned_targets: ['extract'],
      memoize_eligible_node_keys: ['extract', 'generate'],
    },
  ],
}
const workflow: WorkflowDefinitionRecord = {
  key: 'question_content',
  label: 'Question Content',
  intake: { modes: [] },
  edges: [],
  nodes: [
    {
      key: 'extract',
      label: '提取',
      after: [],
      capability: 'extract',
      inputs: [],
      outputs: ['extract.json'],
    },
    {
      key: 'generate',
      label: '生成',
      after: ['extract'],
      capability: 'generate',
      inputs: ['extract.json'],
      outputs: ['generate.json'],
    },
  ],
}

function memoJob(
  id: string,
  status = 'completed',
  nodeStatus = 'completed'
): JobSummary {
  return makeJob({
    id,
    status,
    workspace_id: 'question_content',
    node_summaries: workflow.nodes.map((node) => ({
      node_key: node.key,
      label: node.label,
      status: nodeStatus,
      error_message: '',
      memoize: true,
    })),
  })
}

function renderDialog(
  overrides: Partial<Parameters<typeof JobRerunDialog>[0]> = {}
) {
  return render(
    <TestQueryProvider>
      <JobRerunDialog
        open
        jobs={[memoJob('j1')]}
        workspaceId="question_content"
        workflowDefinition={workflow}
        onConfirm={vi.fn().mockResolvedValue(undefined)}
        onClose={vi.fn()}
        {...overrides}
      />
    </TestQueryProvider>
  )
}

describe('JobRerunDialog memoization', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockPreview.mockResolvedValue(previewResponse)
  })

  it('keeps the legacy request by default and sends named force options only on opt-in', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    renderDialog({ onConfirm })

    const force = await screen.findByRole('checkbox', {
      name: '重新计算可复用的节点',
    })
    expect(force).not.toBeChecked()
    await act(async () => {
      screen.getByRole('button', { name: '确认重跑' }).click()
    })
    expect(onConfirm).toHaveBeenNthCalledWith(1, 'extract', false)

    await act(async () => {
      force.click()
    })
    expect(
      screen.getByText(
        '本次重跑范围内，可复用的节点将重新执行并更新缓存；其他节点不受影响。'
      )
    ).toBeInTheDocument()
    await act(async () => {
      screen.getByRole('button', { name: '重新计算 · 确认重跑' }).click()
    })
    expect(onConfirm).toHaveBeenNthCalledWith(
      2,
      'extract',
      false,
      undefined,
      undefined,
      undefined,
      { forceRecompute: true }
    )
  })

  it.each(['pending', 'stale', 'not_applicable'])(
    'uses the single-job scope for a %s node preview and confirmation',
    async (nodeStatus) => {
      const onConfirm = vi.fn().mockResolvedValue(undefined)
      renderDialog({
        jobs: [memoJob('j1', 'queued', nodeStatus)],
        onConfirm,
      })

      const force = await screen.findByRole('checkbox', {
        name: '重新计算可复用的节点',
      })
      expect(mockPreview).toHaveBeenCalledWith(
        'question_content',
        { jobIds: ['j1'] },
        { nodeKey: 'extract' }
      )
      fireEvent.click(force)
      await act(async () => {
        screen.getByRole('button', { name: '重新计算 · 确认重跑' }).click()
      })

      expect(onConfirm).toHaveBeenCalledWith(
        'extract',
        false,
        undefined,
        undefined,
        undefined,
        { forceRecompute: true }
      )
    }
  )

  it('resets force on node change and every reopen', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    const view = renderDialog({ onConfirm })
    const force = () =>
      screen.findByRole('checkbox', { name: '重新计算可复用的节点' })

    fireEvent.click(await force())
    fireEvent.click(screen.getByTestId('rerun-chip-generate'))
    expect(await force()).not.toBeChecked()

    fireEvent.click(await force())
    const closed = (
      <TestQueryProvider>
        <JobRerunDialog
          open={false}
          jobs={[memoJob('j1')]}
          workspaceId="question_content"
          workflowDefinition={workflow}
          onConfirm={onConfirm}
          onClose={vi.fn()}
        />
      </TestQueryProvider>
    )
    view.rerender(closed)
    view.rerender(
      <TestQueryProvider>
        <JobRerunDialog
          open
          jobs={[memoJob('j1')]}
          workspaceId="question_content"
          workflowDefinition={workflow}
          onConfirm={onConfirm}
          onClose={vi.fn()}
        />
      </TestQueryProvider>
    )
    await waitFor(async () => expect(await force()).not.toBeChecked())
  })

  it('passes batch force in the sixth slot without moving job ids', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    renderDialog({
      allowFailedNodeMode: true,
      jobs: [memoJob('j1'), memoJob('j2')],
      onConfirm,
    })

    fireEvent.click(
      await screen.findByRole('checkbox', {
        name: '重新计算可复用的节点',
      })
    )
    await act(async () => {
      screen.getByRole('button', { name: '重新计算 · 重跑 2 个任务' }).click()
    })

    expect(onConfirm).toHaveBeenCalledWith(
      'extract',
      false,
      ['j1', 'j2'],
      undefined,
      undefined,
      { forceRecompute: true }
    )
  })

  it('keeps batch preview and confirmation on the runnable partition', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    renderDialog({
      allowFailedNodeMode: true,
      jobs: [
        memoJob('j1'),
        memoJob('j2', 'queued', 'pending'),
        memoJob('j3', 'queued', 'stale'),
        memoJob('j4', 'queued', 'not_applicable'),
      ],
      onConfirm,
    })

    fireEvent.click(
      await screen.findByRole('checkbox', {
        name: '重新计算可复用的节点',
      })
    )
    expect(mockPreview).toHaveBeenCalledWith(
      'question_content',
      { jobIds: ['j1'] },
      { nodeKey: 'extract' }
    )
    await act(async () => {
      screen.getByRole('button', { name: '重新计算 · 重跑 1 个任务' }).click()
    })

    expect(onConfirm).toHaveBeenCalledWith(
      'extract',
      false,
      ['j1'],
      undefined,
      undefined,
      { forceRecompute: true }
    )
  })

  it('preserves failure category and start node when forcing', async () => {
    mockFetchFailedNodeRuns.mockResolvedValue({
      runs: [
        {
          job_id: 'j1',
          node_key: 'generate',
          node_run_id: 1,
          failure_category: 'technical',
          failure_detail: 'timeout',
          error_message: 'boom',
          finished_at: '2026-07-01T00:00:00Z',
        },
      ],
    })
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    renderDialog({
      allowFailedNodeMode: true,
      failureContext: { workspaceId: 'ws1' },
      jobs: [memoJob('j1', 'failed')],
      onConfirm,
    })

    fireEvent.click(screen.getByTestId('rerun-chip-failed-node'))
    await waitFor(() =>
      expect(screen.getByTestId('rerun-category-technical')).toHaveTextContent(
        '技术性失败 (1)'
      )
    )
    fireEvent.click(screen.getByTestId('rerun-category-technical'))
    fireEvent.click(screen.getByTestId('rerun-from-node-generate'))
    fireEvent.click(
      await screen.findByRole('checkbox', {
        name: '重新计算可复用的节点',
      })
    )
    await act(async () => {
      screen
        .getByRole('button', { name: '重新计算 · 重跑 1 个技术性失败' })
        .click()
    })

    expect(onConfirm).toHaveBeenCalledWith(
      null,
      true,
      ['j1'],
      'technical',
      'generate',
      { forceRecompute: true }
    )
  })

  it('hides force and preserves the exact all-failures legacy callback', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    renderDialog({
      allowFailedNodeMode: true,
      jobs: [memoJob('j1', 'failed')],
      onConfirm,
    })

    fireEvent.click(screen.getByTestId('rerun-chip-failed-node'))
    mockPreview.mockClear()
    expect(
      screen.queryByRole('checkbox', { name: '重新计算可复用的节点' })
    ).not.toBeInTheDocument()
    expect(mockPreview).not.toHaveBeenCalled()
    await act(async () => {
      screen.getByRole('button', { name: '重跑 1 个失败任务' }).click()
    })

    expect(onConfirm).toHaveBeenCalledWith(null, true)
  })

  it('rejects the any-node-summary heuristic for an upstream-only selection', async () => {
    mockPreview.mockImplementation(async (_workspaceId, _target, mode) => ({
      ...previewResponse,
      plans: [
        {
          ...previewResponse.plans[0],
          memoize_eligible_node_keys:
            'nodeKey' in mode && mode.nodeKey === 'extract' ? ['extract'] : [],
        },
      ],
    }))
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    renderDialog({ onConfirm })

    fireEvent.click(
      await screen.findByRole('checkbox', {
        name: '重新计算可复用的节点',
      })
    )
    fireEvent.click(screen.getByTestId('rerun-chip-generate'))
    await waitFor(() =>
      expect(
        screen.queryByRole('checkbox', { name: '重新计算可复用的节点' })
      ).not.toBeInTheDocument()
    )
    await act(async () => {
      screen.getByRole('button', { name: '确认重跑' }).click()
    })
    expect(onConfirm).toHaveBeenCalledWith('generate', false)
  })

  it('invalidates cached eligibility during a reopen refetch and after its 500', async () => {
    const queryClient = createTestQueryClient()
    let rejectRefetch!: (error: Error) => void
    mockPreview.mockResolvedValueOnce(previewResponse).mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          rejectRefetch = reject
        })
    )
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    const dialog = (open: boolean) => (
      <QueryClientProvider client={queryClient}>
        <JobRerunDialog
          open={open}
          jobs={[memoJob('j1')]}
          workspaceId="question_content"
          workflowDefinition={workflow}
          onConfirm={onConfirm}
          onClose={vi.fn()}
        />
      </QueryClientProvider>
    )
    const previewState = () =>
      queryClient
        .getQueryCache()
        .getAll()
        .find((query) => query.queryKey[0] === 'job-rerun-memoization-preview')
        ?.state
    const forceControl = () =>
      screen.queryByRole('checkbox', { name: '重新计算可复用的节点' })

    const view = render(dialog(true))
    fireEvent.click(
      await screen.findByRole('checkbox', {
        name: '重新计算可复用的节点',
      })
    )
    view.rerender(dialog(false))
    view.rerender(dialog(true))

    await waitFor(() => expect(mockPreview).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(previewState()?.fetchStatus).toBe('fetching'))
    expect(forceControl()).not.toBeInTheDocument()
    await act(async () => {
      rejectRefetch(new Error('preview 500'))
    })
    await waitFor(() => expect(previewState()?.status).toBe('error'))
    expect(forceControl()).not.toBeInTheDocument()

    await act(async () => {
      screen.getByRole('button', { name: '确认重跑' }).click()
    })
    expect(onConfirm).toHaveBeenCalledWith('extract', false)
  })

  it('rechecks fresh preview eligibility independently at submission', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    const canSubmitForceRecompute = vi.fn(() => false)

    await submitJobRerun({
      onConfirm,
      failedMode: false,
      effectiveNodeKey: 'extract',
      allowFailedNodeMode: false,
      runnableJobs: [memoJob('j1')],
      failure: { confirmArgs: vi.fn() },
      canSubmitForceRecompute,
      forceRecompute: true,
    })

    expect(canSubmitForceRecompute).toHaveBeenCalledOnce()
    expect(onConfirm).toHaveBeenCalledWith('extract', false)
  })

  it('hides the force control when preview proves no eligible reset node', async () => {
    mockPreview.mockResolvedValue({
      ...previewResponse,
      plans: [{ ...previewResponse.plans[0], memoize_eligible_node_keys: [] }],
    })
    renderDialog({
      jobs: [memoJob('j1')],
    })
    await waitFor(() => expect(mockPreview).toHaveBeenCalled())
    expect(
      screen.queryByRole('checkbox', { name: '重新计算可复用的节点' })
    ).not.toBeInTheDocument()
  })
})

describe('JobRerunDialog focus and mobile', () => {
  it('focuses the title, ignores Enter and restores focus on Escape at mobile width', async () => {
    const previous = globalThis.matchMedia
    globalThis.matchMedia = ((query: string) => ({
      matches: query === '(max-width:600px)',
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    })) as unknown as typeof globalThis.matchMedia
    const onConfirm = vi.fn().mockResolvedValue(undefined)

    function Harness() {
      const [open, setOpen] = useState(false)
      return (
        <TestQueryProvider>
          <button type="button" onClick={() => setOpen(true)}>
            打开重跑
          </button>
          <JobRerunDialog
            open={open}
            jobs={[memoJob('j1')]}
            workflowDefinition={workflow}
            onConfirm={onConfirm}
            onClose={() => setOpen(false)}
          />
        </TestQueryProvider>
      )
    }

    try {
      render(<Harness />)
      const opener = screen.getByRole('button', { name: '打开重跑' })
      opener.focus()
      fireEvent.click(opener)
      const title = screen.getByText('选择重跑节点')
      await waitFor(() => expect(title).toHaveFocus())
      expect(
        document.querySelector('.MuiDialog-paperFullScreen')
      ).not.toBeNull()

      fireEvent.keyDown(title, { key: 'Enter' })
      expect(onConfirm).not.toHaveBeenCalled()
      fireEvent.keyDown(title, { key: 'Escape' })
      await waitFor(() =>
        expect(screen.getByRole('button', { name: '打开重跑' })).toHaveFocus()
      )
    } finally {
      globalThis.matchMedia = previous
    }
  })
})
