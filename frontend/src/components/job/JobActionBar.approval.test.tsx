import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { JobActionBar } from './JobActionBar'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { makeJob } from '../../testing/fixtures'
import {
  batchApprovalJobs,
  type ApprovalBatchKind,
} from '../../api/jobApprovalApi'
import { useJobStore } from '../../stores/jobStore'
import { useUiStore } from '../../stores/uiStore'

vi.mock('../../api/jobApprovalApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/jobApprovalApi')>()),
  batchApprovalJobs: vi.fn(),
}))

const mockBatchApprovalJobs = vi.mocked(batchApprovalJobs)

function renderApprovalBar({
  onApproval = vi.fn(),
  allMatchingCount = null as number | null,
  allMatchingJobsLoaded = null as boolean | null,
  jobs = [
    makeJob({ id: 'j1', status: 'awaiting_approval' }),
    makeJob({
      id: 'j2',
      status: 'running',
      node_summaries: [
        {
          node_key: 'gate',
          label: '审批门',
          status: 'awaiting_approval',
          error_message: '',
        },
      ],
    }),
    makeJob({ id: 'j3', status: 'completed' }),
  ],
  selectedCount = 3,
  loading = false,
  withApprovalHandler = true,
}: {
  onApproval?: (kind: ApprovalBatchKind) => void | Promise<unknown>
  allMatchingCount?: number | null
  allMatchingJobsLoaded?: boolean | null
  jobs?: ReturnType<typeof makeJob>[]
  selectedCount?: number
  loading?: boolean
  withApprovalHandler?: boolean
} = {}) {
  render(
    <JobActionBar
      jobs={jobs}
      mode="batch"
      selectedCount={selectedCount}
      allMatchingCount={allMatchingCount}
      allMatchingJobsLoaded={allMatchingJobsLoaded}
      loading={loading}
      onApproval={withApprovalHandler ? onApproval : undefined}
      onRerun={vi.fn()}
      onPackage={vi.fn()}
      onDelete={vi.fn()}
    />,
    { wrapper: TestQueryProvider }
  )
  return { onApproval }
}

describe('JobActionBar batch approvals', () => {
  beforeEach(() => {
    mockBatchApprovalJobs.mockReset()
    useJobStore.setState({
      selectedIds: new Set(),
      selectionMode: 'explicit',
      selectionFilter: null,
      excludedIds: new Set(),
      selectionCount: null,
      batchApprovalLoading: false,
    })
    useUiStore.setState({ toast: null })
  })

  it('shows selected, executable and skipped counts before approval', async () => {
    const user = userEvent.setup()
    const { onApproval } = renderApprovalBar()

    await user.click(screen.getByRole('button', { name: '通过' }))
    expect(screen.getByText('确认批量通过')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '已选择 3 项，预计执行 2 项、跳过 1 项'
    )
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '需要人工补充输入的审批门会跳过'
    )

    await user.click(screen.getByRole('button', { name: '确认通过' }))
    await waitFor(() => expect(onApproval).toHaveBeenCalledWith('approve'))
    expect(screen.queryByText('确认批量通过')).not.toBeInTheDocument()
  })

  it('confirms termination through the same submission channel', async () => {
    const user = userEvent.setup()
    const { onApproval } = renderApprovalBar()

    await user.click(screen.getByRole('button', { name: '终止' }))
    expect(screen.getByText('确认批量终止')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '需要人工补充输入的审批门仍可终止'
    )
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '非待审批或状态冲突的任务会逐项跳过'
    )
    expect(screen.getByRole('dialog')).not.toHaveTextContent(
      '需要人工补充输入的审批门会跳过'
    )
    await user.click(screen.getByRole('button', { name: '确认终止' }))

    await waitFor(() => expect(onApproval).toHaveBeenCalledWith('reject'))
  })

  it('explains how to proceed when no selected job awaits approval', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      jobs: [makeJob({ status: 'completed' })],
      selectedCount: 1,
    })
    const approve = screen.getByRole('button', { name: '通过' })
    expect(approve).toBeDisabled()
    expect(screen.getByRole('button', { name: '终止' })).toBeDisabled()

    await user.hover(approve.parentElement as HTMLElement)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      '所选任务中没有待审批门，请调整筛选或重新选择'
    )
  })

  it('exposes disabled reasons through keyboard focus and accessible description', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      jobs: [makeJob({ status: 'completed' })],
      selectedCount: 1,
    })
    const group = screen.getByRole('group', { name: '批量审批操作' })

    await user.tab()

    expect(group).toHaveFocus()
    expect(group).toHaveAccessibleDescription(
      '所选任务中没有待审批门，请调整筛选或重新选择。'
    )
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      '所选任务中没有待审批门，请调整筛选或重新选择'
    )
  })

  it('enables decisions when every matching job is loaded', async () => {
    const user = userEvent.setup()
    const { onApproval } = renderApprovalBar({
      allMatchingCount: 3,
      allMatchingJobsLoaded: true,
      selectedCount: 3,
    })

    await user.click(screen.getByRole('button', { name: '通过' }))
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '将对符合筛选条件的 3 项请求批量通过'
    )
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '筛选命中的任务已全部加载'
    )
    expect(screen.getByRole('dialog')).not.toHaveTextContent('预计执行')
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '需要人工补充输入的审批门会跳过'
    )

    await user.click(screen.getByRole('button', { name: '确认通过' }))
    await waitFor(() => expect(onApproval).toHaveBeenCalledWith('approve'))
  })

  it('describes manual-input gates as terminable for all-matching rejection', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      allMatchingCount: 3,
      allMatchingJobsLoaded: true,
      selectedCount: 3,
    })

    await user.click(screen.getByRole('button', { name: '终止' }))
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '需要人工补充输入的审批门仍可终止'
    )
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '非待审批或状态冲突的任务会逐项跳过'
    )
    expect(screen.getByRole('dialog')).not.toHaveTextContent(
      '需要人工补充输入的审批门会跳过'
    )
  })

  it('submits a cross-page frozen filter and reports authoritative result counts', async () => {
    const user = userEvent.setup()
    const refreshFirstPage = vi.fn().mockResolvedValue(undefined)
    const selectionFilter = {
      status: 'awaiting_approval' as const,
      search: null,
      workflow_version: null,
      workflow_version_none: false,
      active_node_key: null,
      paused: null,
    }
    useJobStore.setState({
      selectionMode: 'allMatching',
      selectionFilter,
      excludedIds: new Set(['j9']),
      selectionCount: 20,
      refreshFirstPage,
    })
    mockBatchApprovalJobs.mockResolvedValue({
      results: [
        { job_id: 'j1', operation: 'approve', status: 'succeeded' },
        {
          job_id: 'j2',
          operation: 'approve',
          status: 'skipped',
          reason_code: 'needs_manual_input',
        },
        { job_id: 'j3', operation: 'approve', status: 'failed' },
      ],
    })
    renderApprovalBar({
      allMatchingCount: 20,
      allMatchingJobsLoaded: false,
      selectedCount: 20,
      onApproval: (kind) => useJobStore.getState().batchApproval('ws1', kind),
    })

    expect(screen.getByRole('button', { name: '通过' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '终止' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: '通过' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('包含尚未加载的任务')
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '实际执行和跳过数量以提交结果或任务中心为准'
    )
    expect(screen.getByRole('dialog')).not.toHaveTextContent('预计执行')
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '需要人工补充输入的审批门会跳过'
    )

    await user.click(screen.getByRole('button', { name: '确认通过' }))
    await waitFor(() =>
      expect(mockBatchApprovalJobs).toHaveBeenCalledWith('ws1', 'approve', {
        filter: selectionFilter,
        excludeIds: ['j9'],
      })
    )
    await waitFor(() => expect(refreshFirstPage).toHaveBeenCalledWith('ws1'))
    expect(useUiStore.getState().toast).toEqual({
      message: '通过完成：成功 1 项，跳过 1 项，失败 1 项',
      type: 'error',
    })
  })

  it('keeps cross-page decisions enabled when loaded jobs are not eligible', () => {
    renderApprovalBar({
      jobs: [makeJob({ status: 'completed' })],
      allMatchingCount: 20,
      allMatchingJobsLoaded: false,
      selectedCount: 20,
    })
    expect(screen.getByRole('button', { name: '通过' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '终止' })).toBeEnabled()
  })

  it('ignores matching display counts when selection completeness is unknown', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      jobs: [makeJob({ status: 'completed' })],
      allMatchingCount: 1,
      allMatchingJobsLoaded: false,
      selectedCount: 1,
    })

    expect(screen.getByRole('button', { name: '通过' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '终止' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: '通过' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('包含尚未加载的任务')
    expect(screen.getByRole('dialog')).not.toHaveTextContent(
      '筛选命中的任务已全部加载'
    )
  })

  it('does not treat zero loaded jobs as an empty unknown selection', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      jobs: [],
      allMatchingCount: 0,
      allMatchingJobsLoaded: false,
      selectedCount: 0,
    })

    expect(screen.getByRole('button', { name: '通过' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '终止' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: '通过' }))
    expect(screen.getByRole('dialog')).not.toHaveTextContent('0 项')
    expect(screen.getByRole('dialog')).toHaveTextContent('包含尚未加载的任务')
  })

  it('submits frozen filter exclusions after all loaded jobs are excluded', async () => {
    const user = userEvent.setup()
    const refreshFirstPage = vi.fn().mockResolvedValue(undefined)
    const selectionFilter = {
      status: 'awaiting_approval' as const,
      search: null,
      workflow_version: null,
      workflow_version_none: false,
      active_node_key: null,
      paused: null,
    }
    useJobStore.setState({
      selectionMode: 'allMatching',
      selectionFilter,
      excludedIds: new Set(['loaded-1', 'loaded-2']),
      selectionCount: null,
      refreshFirstPage,
    })
    mockBatchApprovalJobs.mockResolvedValue({
      results: [
        { job_id: 'unloaded-1', operation: 'approve', status: 'succeeded' },
      ],
    })
    renderApprovalBar({
      jobs: [],
      allMatchingCount: 0,
      allMatchingJobsLoaded: false,
      selectedCount: 0,
      onApproval: (kind) => useJobStore.getState().batchApproval('ws1', kind),
    })

    await user.click(screen.getByRole('button', { name: '通过' }))
    expect(screen.getByRole('dialog')).not.toHaveTextContent('0 项')
    await user.click(screen.getByRole('button', { name: '确认通过' }))
    await waitFor(() =>
      expect(mockBatchApprovalJobs).toHaveBeenCalledWith('ws1', 'approve', {
        filter: selectionFilter,
        excludeIds: ['loaded-1', 'loaded-2'],
      })
    )
  })

  it('explains an empty selection instead of silently disabling it', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      jobs: [],
      allMatchingCount: 0,
      allMatchingJobsLoaded: true,
      selectedCount: 0,
    })
    const approve = screen.getByRole('button', { name: '通过' })
    expect(approve).toBeDisabled()

    await user.hover(approve.parentElement as HTMLElement)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      '尚未选择任务，请先选择要审批的任务'
    )
  })

  it('disables an all-loaded filter selection with no awaiting gates', () => {
    renderApprovalBar({
      jobs: [makeJob({ status: 'completed' })],
      allMatchingCount: 1,
      allMatchingJobsLoaded: true,
      selectedCount: 1,
    })
    expect(screen.getByRole('button', { name: '通过' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '终止' })).toBeDisabled()
  })

  it('explains loading without suggesting a different selection', async () => {
    const user = userEvent.setup()
    renderApprovalBar({ loading: true })
    const approve = screen.getByRole('button', { name: '通过' })
    expect(approve).toBeDisabled()

    await user.hover(approve.parentElement as HTMLElement)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      '批量操作进行中，请等待完成后再试'
    )
  })

  it('keeps approval actions hidden without the approval handler', () => {
    renderApprovalBar({ withApprovalHandler: false })
    expect(
      screen.queryByRole('button', { name: '通过' })
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '终止' })
    ).not.toBeInTheDocument()
  })
})
