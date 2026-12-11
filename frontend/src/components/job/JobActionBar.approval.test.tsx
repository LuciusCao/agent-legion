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

type ApprovalHandler = (
  kind: ApprovalBatchKind,
  note: string
) => void | Promise<unknown>

function renderApprovalBar({
  onApproval = vi.fn(),
  allMatchingCount = null as number | null,
  allMatchingJobsLoaded = null as boolean | null,
  allMatchingCountKnown = null as boolean | null,
  allMatchingExcludedCount = 0,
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
  onApproval?: ApprovalHandler
  allMatchingCount?: number | null
  allMatchingJobsLoaded?: boolean | null
  allMatchingCountKnown?: boolean | null
  allMatchingExcludedCount?: number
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
      allMatchingCountKnown={allMatchingCountKnown}
      allMatchingExcludedCount={allMatchingExcludedCount}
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

async function openApproval(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: '批量审批' }))
  return screen.getByRole('dialog', { name: '批量审批' })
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

  it('defaults to approval and preserves loaded executable and skipped estimates', async () => {
    const user = userEvent.setup()
    const { onApproval } = renderApprovalBar()

    const dialog = await openApproval(user)
    expect(screen.getByRole('radio', { name: /^通过/ })).toBeChecked()
    expect(dialog).toHaveTextContent('已选择 3 项，预计执行 2 项、跳过 1 项')
    expect(dialog).toHaveTextContent('需要人工输入')
    expect(dialog).not.toHaveTextContent('确认批量终止')

    await user.click(screen.getByRole('button', { name: '确认通过' }))
    await waitFor(() => expect(onApproval).toHaveBeenCalledWith('approve', ''))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('requires an explicit termination decision through the same channel', async () => {
    const user = userEvent.setup()
    const { onApproval } = renderApprovalBar()

    const dialog = await openApproval(user)
    expect(
      screen.queryByRole('button', { name: '确认终止' })
    ).not.toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: /^终止/ }))
    expect(dialog).toHaveTextContent('终止后该任务标记失败')
    expect(dialog).toHaveTextContent('需要人工输入的任务也可终止')
    expect(dialog).toHaveTextContent('非待审批、多个待审批门或状态已变化')

    await user.click(screen.getByRole('button', { name: '确认终止' }))
    await waitFor(() => expect(onApproval).toHaveBeenCalledWith('reject', ''))
  })

  it('submits an optional trimmed note with the existing 20000-character contract', async () => {
    const user = userEvent.setup()
    const { onApproval } = renderApprovalBar()

    await openApproval(user)
    const note = screen.getByLabelText('备注（可选）')
    expect(note).toHaveAttribute('maxlength', '20000')
    await user.type(note, '  本批次已抽查  ')
    await user.click(screen.getByRole('button', { name: '确认通过' }))

    await waitFor(() =>
      expect(onApproval).toHaveBeenCalledWith('approve', '本批次已抽查')
    )
  })

  it('resets dangerous decisions and notes after cancel or Escape', async () => {
    const user = userEvent.setup()
    const { onApproval } = renderApprovalBar()

    await openApproval(user)
    await user.click(screen.getByRole('radio', { name: /^终止/ }))
    await user.type(screen.getByLabelText('备注（可选）'), '危险选择')
    await user.click(screen.getByRole('button', { name: '取消' }))

    let dialog = await openApproval(user)
    expect(screen.getByRole('radio', { name: /^通过/ })).toBeChecked()
    expect(screen.getByLabelText('备注（可选）')).toHaveValue('')
    expect(dialog).not.toHaveTextContent('终止后该任务标记失败')

    await user.click(screen.getByRole('radio', { name: /^终止/ }))
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(onApproval).not.toHaveBeenCalled()
    dialog = await openApproval(user)
    expect(screen.getByRole('radio', { name: /^通过/ })).toBeChecked()
    expect(dialog).not.toHaveTextContent('终止后该任务标记失败')
  })

  it('explains how to proceed when no selected job awaits approval', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      jobs: [makeJob({ status: 'completed' })],
      selectedCount: 1,
    })
    const approval = screen.getByRole('button', { name: '批量审批' })
    expect(approval).toBeDisabled()

    await user.hover(approval.parentElement as HTMLElement)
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

  it('uses estimates for a filter selection only when every match is loaded', async () => {
    const user = userEvent.setup()
    const { onApproval } = renderApprovalBar({
      allMatchingCount: 3,
      allMatchingJobsLoaded: true,
      allMatchingCountKnown: true,
      selectedCount: 3,
    })

    const dialog = await openApproval(user)
    expect(dialog).toHaveTextContent('筛选全选 · 命中任务已全部加载')
    expect(dialog).toHaveTextContent('预计执行 2 项、跳过 1 项')
    await user.click(screen.getByRole('button', { name: '确认通过' }))
    await waitFor(() => expect(onApproval).toHaveBeenCalledWith('approve', ''))
  })

  it('submits a frozen filter, exclusions and note while reporting authoritative counts', async () => {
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
      selectionCount: 21,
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
      allMatchingCountKnown: true,
      allMatchingExcludedCount: 1,
      selectedCount: 20,
      onApproval: (kind, note) =>
        useJobStore.getState().batchApproval('ws1', kind, note),
    })

    const dialog = await openApproval(user)
    expect(dialog).toHaveTextContent('将对筛选命中的 20 个任务执行批量审批')
    expect(dialog).toHaveTextContent('包含未加载任务，已排除 1 项')
    expect(dialog).not.toHaveTextContent(/预计执行 \d/)
    await user.type(screen.getByLabelText('备注（可选）'), '跨页备注')
    await user.click(screen.getByRole('button', { name: '确认通过' }))

    await waitFor(() =>
      expect(mockBatchApprovalJobs).toHaveBeenCalledWith(
        'ws1',
        'approve',
        { filter: selectionFilter, excludeIds: ['j9'] },
        '跨页备注'
      )
    )
    await waitFor(() => expect(refreshFirstPage).toHaveBeenCalledWith('ws1'))
    expect(useUiStore.getState().toast).toEqual({
      message: '通过完成：成功 1 项，跳过 1 项，失败 1 项',
      type: 'error',
    })
  })

  it('keeps cross-page approval enabled when loaded jobs are not eligible', () => {
    renderApprovalBar({
      jobs: [makeJob({ status: 'completed' })],
      allMatchingCount: 20,
      allMatchingJobsLoaded: false,
      allMatchingCountKnown: true,
      selectedCount: 20,
    })
    expect(screen.getByRole('button', { name: '批量审批' })).toBeEnabled()
  })

  it('does not invent a zero or exact total for an unknown cross-page selection', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      jobs: [],
      allMatchingCount: 0,
      allMatchingJobsLoaded: false,
      allMatchingCountKnown: false,
      selectedCount: 0,
    })

    expect(screen.getByText('已选择筛选命中任务')).toBeInTheDocument()
    expect(screen.queryByText('已选择 0 项')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '批量审批' })).toBeEnabled()
    const dialog = await openApproval(user)
    expect(dialog).toHaveTextContent('总数待确认')
    expect(dialog).not.toHaveTextContent(/预计执行 \d/)
    expect(dialog).not.toHaveTextContent('已选择 0 项')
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
      allMatchingCountKnown: false,
      allMatchingExcludedCount: 2,
      selectedCount: 0,
      onApproval: (kind, note) =>
        useJobStore.getState().batchApproval('ws1', kind, note),
    })

    const dialog = await openApproval(user)
    expect(dialog).toHaveTextContent('并排除 2 项')
    await user.click(screen.getByRole('button', { name: '确认通过' }))
    await waitFor(() =>
      expect(mockBatchApprovalJobs).toHaveBeenCalledWith(
        'ws1',
        'approve',
        { filter: selectionFilter, excludeIds: ['loaded-1', 'loaded-2'] },
        ''
      )
    )
  })

  it('explains an empty known selection instead of silently disabling it', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      jobs: [],
      allMatchingCount: 0,
      allMatchingJobsLoaded: true,
      allMatchingCountKnown: true,
      selectedCount: 0,
    })
    const approval = screen.getByRole('button', { name: '批量审批' })
    expect(approval).toBeDisabled()

    await user.hover(approval.parentElement as HTMLElement)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      '尚未选择任务，请先选择要审批的任务'
    )
  })

  it('disables an all-loaded filter selection with no awaiting gates', () => {
    renderApprovalBar({
      jobs: [makeJob({ status: 'completed' })],
      allMatchingCount: 1,
      allMatchingJobsLoaded: true,
      allMatchingCountKnown: true,
      selectedCount: 1,
    })
    expect(screen.getByRole('button', { name: '批量审批' })).toBeDisabled()
  })

  it('explains loading without suggesting a different selection', async () => {
    const user = userEvent.setup()
    renderApprovalBar({ loading: true })
    const approval = screen.getByRole('button', { name: '批量审批' })
    expect(approval).toBeDisabled()

    await user.hover(approval.parentElement as HTMLElement)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      '批量操作进行中，请等待完成后再试'
    )
  })

  it('treats an explicit partially loaded selection as unknown eligibility', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      jobs: [
        makeJob({ id: 'j1', status: 'awaiting_approval' }),
        makeJob({ id: 'j2', status: 'completed' }),
      ],
      selectedCount: 3,
    })

    expect(screen.getByRole('button', { name: '批量审批' })).toBeEnabled()
    const dialog = await openApproval(user)
    expect(dialog).toHaveTextContent(
      '已选择 3 项，部分任务尚未加载，审批资格待确认'
    )
    expect(dialog).not.toHaveTextContent('所选任务均已加载')
    expect(dialog).not.toHaveTextContent(/预计执行 \d/)
    expect(dialog).not.toHaveTextContent('跳过 2 项')
  })

  it('does not disable approval when only the unloaded explicit selection could contain gates', async () => {
    const user = userEvent.setup()
    renderApprovalBar({
      jobs: [makeJob({ id: 'j1', status: 'completed' })],
      selectedCount: 2,
    })

    expect(screen.getByRole('button', { name: '批量审批' })).toBeEnabled()
    const dialog = await openApproval(user)
    expect(dialog).toHaveTextContent('部分任务尚未加载，审批资格待确认')
    expect(dialog).not.toHaveTextContent('没有待审批门')
    expect(dialog).not.toHaveTextContent(/预计执行 \d/)
  })

  it('keeps approval actions hidden without the approval handler', () => {
    renderApprovalBar({ withApprovalHandler: false })
    expect(
      screen.queryByRole('button', { name: '批量审批' })
    ).not.toBeInTheDocument()
  })
})
