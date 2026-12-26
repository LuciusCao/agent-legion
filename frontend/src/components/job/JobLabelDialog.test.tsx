import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClientProvider } from '@tanstack/react-query'
import { JobLabelAction, JobLabelDialog } from './JobLabelDialog'
import { makeJob } from '../../testing/fixtures'
import {
  createTestQueryClient,
  TestQueryProvider,
} from '../../testing/testQueryClient'
import { queryKeys } from '../../lib/queryKeys'
import { useJobStore } from '../../stores/jobStore'
import { initialJobDataState } from '../../stores/job/initialState'
import type {
  BatchAddJobLabelRequest,
  JobLabelRecord,
} from '../../api/jobLabels'

const apiMocks = vi.hoisted(() => ({
  canEdit: true,
  fetchJobLabels: vi.fn(),
  batchAddJobLabel: vi.fn(),
  fetchJobsSnapshot: vi.fn(),
  fetchJobFacets: vi.fn(),
}))

vi.mock('../../api/jobLabels', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/jobLabels')>()
  return {
    ...actual,
    fetchJobLabels: apiMocks.fetchJobLabels,
    batchAddJobLabel: apiMocks.batchAddJobLabel,
  }
})

vi.mock('../../api/jobFacets', () => ({
  fetchJobFacets: apiMocks.fetchJobFacets,
}))
vi.mock('../../api', () => ({
  fetchJobsSnapshot: apiMocks.fetchJobsSnapshot,
  fetchJobFacets: apiMocks.fetchJobFacets,
}))
vi.mock('../../features/sharedResources/useWorkspaceAccess', () => ({
  useWorkspaceAccess: () => ({
    canEdit: apiMocks.canEdit,
    isViewer: !apiMocks.canEdit,
    isLoading: false,
  }),
}))

const catalog: JobLabelRecord[] = [
  {
    id: 'l1',
    workspace_id: 'ws1',
    name: '待复核',
    color: 'orange',
    job_count: 0,
    created_at: '',
    updated_at: '',
  },
  {
    id: 'l2',
    workspace_id: 'ws1',
    name: '已审核',
    color: 'green',
    job_count: 1,
    created_at: '',
    updated_at: '',
  },
]
const jobs = [
  makeJob({
    id: 'j1',
    source_id: 'Q1',
    title: '第一题',
    labels: [],
    label_details: [],
  }),
  makeJob({
    id: 'j2',
    source_id: 'Q2',
    title: '第二题',
    labels: [],
    label_details: [],
  }),
]
let serverJobs = jobs.map((job) => ({ ...job }))

const facets = {
  workspace_id: 'ws1',
  total: 2,
  status_counts: {},
  version_counts: {},
  node_counts: {},
}

function renderDialog(
  overrides: Partial<Parameters<typeof JobLabelDialog>[0]> = {}
) {
  const onClose = vi.fn()
  const onSuccess = vi.fn().mockResolvedValue(undefined)
  const props: Parameters<typeof JobLabelDialog>[0] = {
    open: true,
    workspaceId: 'ws1',
    jobs,
    visibleCount: 2,
    canEdit: true,
    onClose,
    onSuccess,
    ...overrides,
  }
  const utils = render(
    <TestQueryProvider>
      <JobLabelDialog {...props} />
    </TestQueryProvider>
  )
  return {
    ...utils,
    onClose,
    onSuccess,
    rerenderDialog(next: Partial<Parameters<typeof JobLabelDialog>[0]>) {
      utils.rerender(
        <TestQueryProvider>
          <JobLabelDialog {...props} {...next} />
        </TestQueryProvider>
      )
    },
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  apiMocks.canEdit = true
  apiMocks.fetchJobLabels.mockResolvedValue({
    labels: catalog,
    palette: [
      'blue',
      'orange',
      'green',
      'purple',
      'red',
      'teal',
      'pink',
      'brown',
    ],
  })
  apiMocks.fetchJobFacets.mockResolvedValue(facets)
  serverJobs = jobs.map((job) => ({ ...job }))
  apiMocks.fetchJobsSnapshot.mockImplementation(() =>
    Promise.resolve({
      workspace_id: 'ws1',
      revision: useJobStore.getState().revision + 1,
      stats: {},
      jobs: serverJobs,
      total: serverJobs.length,
      next_cursor: null,
    })
  )
  apiMocks.batchAddJobLabel.mockImplementation(
    (_workspaceId, request: BatchAddJobLabelRequest) => {
      const catalogLabel = catalog.find(
        (label) => label.id === request.label_id
      )
      const detail = {
        id: request.label_id ?? 'new-label',
        name: request.label ?? catalogLabel?.name ?? '',
        color: request.color ?? catalogLabel?.color ?? 'blue',
      }
      serverJobs = serverJobs.map((job) =>
        request.job_ids.includes(job.id)
          ? {
              ...job,
              labels: [...new Set([...(job.labels ?? []), detail.name])].sort(),
              label_details: [
                ...(job.label_details ?? []).filter(
                  (item) => item.id !== detail.id
                ),
                detail,
              ],
            }
          : job
      )
      return Promise.resolve({
        label: detail.name,
        label_id: detail.id,
        selected_count: request.job_ids.length,
        added_count: request.job_ids.length,
        existing_count: 0,
      })
    }
  )
  useJobStore.setState({
    ...initialJobDataState,
    selectedIds: new Set(),
    filterConfig: { ...initialJobDataState.filterConfig },
  })
  useJobStore.getState().setJobsSnapshot('ws1', 1, jobs)
})

describe('JobLabelDialog real API integration', () => {
  it('adds an existing stable label_id to exactly the selected jobs and patches the store', async () => {
    const user = userEvent.setup()
    const { onSuccess } = renderDialog()
    await user.click(
      await screen.findByRole('button', { name: '向所选任务添加标签 待复核' })
    )

    expect(apiMocks.batchAddJobLabel).toHaveBeenCalledWith('ws1', {
      job_ids: ['j1', 'j2'],
      label_id: 'l1',
    })
    const success = await screen.findByRole('alert')
    expect(success).toHaveTextContent('新增 2 项')
    expect(onSuccess).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(success).toHaveFocus())
    expect(useJobStore.getState().jobsById.j1.label_details).toContainEqual({
      id: 'l1',
      name: '待复核',
      color: 'orange',
    })
    expect(useJobStore.getState().jobsById.j2.label_details).toContainEqual({
      id: 'l1',
      name: '待复核',
      color: 'orange',
    })
    expect(apiMocks.fetchJobFacets).toHaveBeenCalledWith(
      'ws1',
      expect.any(Object)
    )
    expect(apiMocks.fetchJobFacets.mock.calls[0][1]).not.toHaveProperty('label')
  })

  it('keeps the successful result visible after refresh failure and retries only reads', async () => {
    apiMocks.fetchJobsSnapshot.mockRejectedValueOnce(new Error('offline'))
    const user = userEvent.setup()
    renderDialog()
    await user.click(
      await screen.findByRole('button', { name: '向所选任务添加标签 待复核' })
    )

    expect(await screen.findByText(/新增 2 项/)).toBeInTheDocument()
    expect(await screen.findByText(/列表刷新失败/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '重试刷新' }))

    await waitFor(() =>
      expect(screen.queryByText(/列表刷新失败/)).not.toBeInTheDocument()
    )
    expect(apiMocks.batchAddJobLabel).toHaveBeenCalledTimes(1)
  })

  it('derives the next default color after catalog load and preserves a manual choice', async () => {
    const user = userEvent.setup()
    renderDialog()
    const pink = await screen.findByRole('radio', { name: /粉色/ })
    await waitFor(() => expect(pink).toBeChecked())

    const orange = screen.getByRole('radio', { name: /橙色/ })
    await user.click(orange)
    expect(orange).toBeChecked()
    expect(pink).not.toBeChecked()
  })

  it('creates with a named palette color and counts non-BMP characters as code points', async () => {
    const user = userEvent.setup()
    renderDialog({ jobs: [jobs[0]], visibleCount: 1 })
    const name = `\u{1F600}`.repeat(80)
    const input = await screen.findByRole('textbox', { name: '标签名称' })
    expect(input).not.toHaveAttribute('maxlength')
    fireEvent.change(input, { target: { value: ` ${name} ` } })
    await user.click(screen.getByRole('radio', { name: /粉色/ }))
    await user.click(screen.getByRole('button', { name: '创建并添加' }))

    expect(apiMocks.batchAddJobLabel).toHaveBeenCalledWith('ws1', {
      job_ids: ['j1'],
      label: name,
      color: 'pink',
    })
    expect(await screen.findByRole('alert')).toHaveTextContent('新增 1 项')
    expect(useJobStore.getState().jobsById.j1.label_details).toContainEqual({
      id: 'new-label',
      name,
      color: 'pink',
    })
  })

  it('blocks trimmed exact duplicates and 81 code points before submit', async () => {
    renderDialog()
    const input = await screen.findByRole('textbox', { name: '标签名称' })
    fireEvent.change(input, { target: { value: '  待复核  ' } })
    expect(screen.getByRole('button', { name: '创建并添加' })).toBeDisabled()
    expect(screen.getByText(/已存在精确同名标签/)).toBeInTheDocument()

    fireEvent.change(input, { target: { value: `\u{1F600}`.repeat(81) } })
    expect(
      screen.getByText(
        '81/80 个字符；保存时去除首尾空白，大小写与 Unicode 形式保持原样。'
      )
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '创建并添加' })).toBeDisabled()
    expect(apiMocks.batchAddJobLabel).not.toHaveBeenCalled()
  })

  it('maps an authoritative 409 to Chinese feedback without faking success', async () => {
    apiMocks.batchAddJobLabel.mockRejectedValue(
      Object.assign(new Error('Label name already exists'), { status: 409 })
    )
    const user = userEvent.setup()
    const { onSuccess } = renderDialog()
    await user.click(
      await screen.findByRole('button', { name: '向所选任务添加标签 待复核' })
    )

    expect(await screen.findByRole('alert')).toHaveTextContent(
      '已存在精确同名标签'
    )
    expect(onSuccess).not.toHaveBeenCalled()
    expect(useJobStore.getState().jobsById.j1.label_details).toEqual([])
  })

  it('locks duplicate submit, inputs, Escape and backdrop while busy', async () => {
    let resolveRequest!: (value: unknown) => void
    apiMocks.batchAddJobLabel.mockReturnValue(
      new Promise((resolve) => {
        resolveRequest = resolve
      })
    )
    const user = userEvent.setup()
    const { onClose } = renderDialog()
    const add = await screen.findByRole('button', {
      name: '向所选任务添加标签 待复核',
    })

    await user.dblClick(add)
    expect(apiMocks.batchAddJobLabel).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('textbox', { name: '标签名称' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '取消' })).toBeDisabled()
    await user.keyboard('{Escape}')
    fireEvent.click(document.querySelector('.MuiBackdrop-root')!)
    expect(onClose).not.toHaveBeenCalled()

    await act(async () => {
      resolveRequest({
        label: '待复核',
        label_id: 'l1',
        selected_count: 2,
        added_count: 2,
        existing_count: 0,
      })
    })
    expect(await screen.findByRole('button', { name: '完成' })).toBeEnabled()
  })

  it('becomes read-only when edit access is revoked before confirmation', async () => {
    const user = userEvent.setup()
    const { rerenderDialog, onSuccess } = renderDialog()
    const input = await screen.findByRole('textbox', { name: '标签名称' })
    await user.type(input, '新标签')
    rerenderDialog({ canEdit: false })

    expect(screen.getByRole('alert')).toHaveTextContent('编辑权限已被撤销')
    expect(input).toBeDisabled()
    expect(
      screen.getByRole('button', { name: '向所选任务添加标签 待复核' })
    ).toBeDisabled()
    expect(screen.getByRole('button', { name: '创建并添加' })).toBeDisabled()
    expect(apiMocks.batchAddJobLabel).not.toHaveBeenCalled()
    expect(onSuccess).not.toHaveBeenCalled()
  })
})

describe('JobLabelDialog mutation ordering', () => {
  it('does not resurrect a label deleted by another client while add is in flight', async () => {
    let resolveRequest!: (value: unknown) => void
    apiMocks.batchAddJobLabel.mockReturnValue(
      new Promise((resolve) => {
        resolveRequest = resolve
      })
    )
    const user = userEvent.setup()
    renderDialog({ jobs: [jobs[0]], visibleCount: 1 })
    await user.click(
      await screen.findByRole('button', { name: '向所选任务添加标签 待复核' })
    )

    serverJobs = [{ ...jobs[0], labels: [], label_details: [] }]
    apiMocks.fetchJobLabels.mockResolvedValue({
      labels: [],
      palette: ['blue', 'orange'],
    })
    useJobStore.getState().applyJobPatchBatch('ws1', 2, serverJobs, [])
    await act(async () => {
      resolveRequest({
        label: '待复核',
        label_id: 'l1',
        selected_count: 1,
        added_count: 1,
        existing_count: 0,
      })
    })

    await screen.findByRole('alert')
    await waitFor(() => {
      expect(useJobStore.getState().jobsById.j1.label_details).toEqual([])
      expect(useJobStore.getState().jobsById.j1.labels).toEqual([])
    })
    expect(apiMocks.fetchJobsSnapshot).toHaveBeenCalled()
  })

  it('invalidates workspace roles after an authoritative 403', async () => {
    apiMocks.batchAddJobLabel.mockRejectedValue(
      Object.assign(new Error('Forbidden'), { status: 403 })
    )
    const client = createTestQueryClient()
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    const user = userEvent.setup()
    render(
      <QueryClientProvider client={client}>
        <JobLabelDialog
          open
          workspaceId="ws1"
          jobs={[jobs[0]]}
          visibleCount={1}
          canEdit
          onClose={vi.fn()}
        />
      </QueryClientProvider>
    )
    await user.click(
      await screen.findByRole('button', { name: '向所选任务添加标签 待复核' })
    )

    expect(await screen.findByRole('alert')).toHaveTextContent('权限已被撤销')
    expect(invalidate).toHaveBeenCalledWith({
      queryKey: queryKeys.workspaces(),
    })
  })
})

describe('JobLabelAction in the real batch action bar', () => {
  beforeEach(() => {
    useJobStore.setState({
      selectedIds: new Set(['j1', 'j2']),
      filteredJobIds: ['j1', 'j2'],
    })
  })

  it('opens with only explicitly selected loaded jobs', async () => {
    const user = userEvent.setup()
    render(
      <TestQueryProvider>
        <JobLabelAction
          jobs={[
            ...jobs,
            makeJob({ id: 'j3', source_id: 'Q3', title: '未勾选任务' }),
          ]}
          workspaceId="ws1"
          loading={false}
          allMatching={false}
        />
      </TestQueryProvider>
    )
    await user.click(screen.getByRole('button', { name: '添加标签' }))

    expect(
      await screen.findByRole('dialog', { name: '添加标签' })
    ).toHaveTextContent('本次仅处理明确勾选的 2 项')
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '不包含筛选全选或其他未加载任务'
    )
  })

  it('disables filter-based all matching instead of guessing unloaded ids', () => {
    render(
      <TestQueryProvider>
        <JobLabelAction
          jobs={jobs}
          workspaceId="ws1"
          loading={false}
          allMatching
        />
      </TestQueryProvider>
    )
    const button = screen.getByRole('button', { name: '添加标签' })
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute(
      'title',
      expect.stringContaining('请改为逐项勾选')
    )
  })

  it('has no viewer write entry', () => {
    apiMocks.canEdit = false
    const { container } = render(
      <TestQueryProvider>
        <JobLabelAction
          jobs={jobs}
          workspaceId="ws1"
          loading={false}
          allMatching={false}
        />
      </TestQueryProvider>
    )
    expect(container).toBeEmptyDOMElement()
    expect(apiMocks.batchAddJobLabel).not.toHaveBeenCalled()
  })
})
