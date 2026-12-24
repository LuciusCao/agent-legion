import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { JobLabelChips, JobLabelFilter } from './JobLabelChip'
import { makeJob } from '../../testing/fixtures'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { useJobStore } from '../../stores/jobStore'
import { useUiStore } from '../../stores/uiStore'
import { initialJobDataState } from '../../stores/job/initialState'
import type { JobLabelRecord } from '../../api/jobLabels'

const mocks = vi.hoisted(() => ({
  canEdit: true,
  fetchJobLabels: vi.fn(),
  removeJobLabelAssociation: vi.fn(),
  fetchJobFacets: vi.fn(),
}))
vi.mock('../../features/sharedResources/useWorkspaceAccess', () => ({
  useWorkspaceAccess: () => ({
    canEdit: mocks.canEdit,
    isViewer: !mocks.canEdit,
    isLoading: false,
  }),
}))
vi.mock('../../api/jobLabels', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/jobLabels')>()
  return {
    ...actual,
    fetchJobLabels: mocks.fetchJobLabels,
    removeJobLabelAssociation: mocks.removeJobLabelAssociation,
  }
})
vi.mock('../../api/jobFacets', () => ({ fetchJobFacets: mocks.fetchJobFacets }))

const labels: JobLabelRecord[] = [
  {
    id: 'l1',
    workspace_id: 'ws1',
    name: '待复核',
    color: 'orange',
    job_count: 2,
    created_at: '',
    updated_at: '',
  },
  {
    id: 'l2',
    workspace_id: 'ws1',
    name: '本周发布',
    color: 'blue',
    job_count: 1,
    created_at: '',
    updated_at: '',
  },
]
const job = makeJob({
  id: 'j1',
  title: '勾股定理',
  labels: ['待复核', '旧原文', '第三个'],
  label_details: [
    { id: 'l1', name: '待复核', color: 'orange' },
    { id: '', name: '旧原文', color: 'teal' },
    { id: '', name: '第三个', color: 'pink' },
  ],
})

beforeEach(() => {
  vi.clearAllMocks()
  mocks.canEdit = true
  mocks.fetchJobLabels.mockResolvedValue({
    labels,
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
  mocks.fetchJobFacets.mockResolvedValue({
    workspace_id: 'ws1',
    total: 1,
    status_counts: {},
    version_counts: {},
    node_counts: {},
  })
  mocks.removeJobLabelAssociation.mockResolvedValue({
    job_id: 'j1',
    label_id: 'l1',
    removed: true,
    label: { ...labels[0], job_count: 1 },
  })
  useJobStore.setState({
    ...initialJobDataState,
    selectedIds: new Set(),
    filterConfig: { ...initialJobDataState.filterConfig },
    facets: {
      workspace_id: 'ws1',
      total: 3,
      status_counts: {},
      version_counts: {},
      node_counts: {},
      label_counts: { 待复核: 2, 本周发布: 1, 旧原文: 1 },
      label_colors: { 待复核: 'orange', 本周发布: 'blue', 旧原文: 'teal' },
    },
  })
  useJobStore.getState().setJobsSnapshot('ws1', 2, [job])
  useUiStore.setState({ showToast: vi.fn() })
})

describe('JobLabelChips', () => {
  it('renders accessible colors, legacy text and overflow while keeping editor entries', async () => {
    render(
      <TestQueryProvider>
        <JobLabelChips job={job} workspaceId="ws1" />
      </TestQueryProvider>
    )

    expect(screen.getByLabelText('待复核，橙色')).toBeInTheDocument()
    expect(screen.getByLabelText('旧原文，青色')).toBeInTheDocument()
    expect(screen.getByText('+1')).toHaveAttribute(
      'title',
      '待复核、旧原文、第三个'
    )
    expect(
      screen.getByRole('button', { name: '为任务 勾股定理 添加标签' })
    ).toBeInTheDocument()
    expect(
      screen.getByLabelText('从任务 勾股定理 移除标签 待复核；保留标签目录')
    ).toBeInTheDocument()
  })

  it('removes only this job association and preserves the catalog and other jobs', async () => {
    const user = userEvent.setup()
    render(
      <TestQueryProvider>
        <JobLabelChips job={job} workspaceId="ws1" />
      </TestQueryProvider>
    )
    await user.click(
      screen.getByLabelText('从任务 勾股定理 移除标签 待复核；保留标签目录')
    )

    await waitFor(() =>
      expect(mocks.removeJobLabelAssociation).toHaveBeenCalledWith(
        'ws1',
        'j1',
        'l1'
      )
    )
    expect(useJobStore.getState().jobIds).toEqual(['j1'])
    expect(useJobStore.getState().jobsById.j1.labels).toEqual([
      '旧原文',
      '第三个',
    ])
    expect(useJobStore.getState().jobsById.j1.label_details).not.toContainEqual(
      { id: 'l1', name: '待复核', color: 'orange' }
    )
    expect(useUiStore.getState().showToast).toHaveBeenCalledWith(
      expect.stringContaining('标签目录和其他 1 个关联均保留'),
      'success'
    )
  })

  it('keeps labels and filtering available to viewers but hides every write entry', () => {
    mocks.canEdit = false
    render(
      <TestQueryProvider>
        <JobLabelChips job={job} workspaceId="ws1" />
      </TestQueryProvider>
    )

    expect(screen.getByLabelText('待复核，橙色')).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '为任务 勾股定理 添加标签' })
    ).not.toBeInTheDocument()
    expect(
      screen.queryByLabelText('从任务 勾股定理 移除标签 待复核；保留标签目录')
    ).not.toBeInTheDocument()
  })
})

describe('JobLabelFilter', () => {
  it('selects one managed label by stable id and replaces it on the next selection', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    const { rerender } = render(
      <TestQueryProvider>
        <JobLabelFilter
          workspaceId="ws1"
          valueId={null}
          value={null}
          onChange={onChange}
        />
      </TestQueryProvider>
    )
    expect(screen.getByRole('combobox', { name: '标签' })).toHaveTextContent(
      '全部标签'
    )
    await user.click(screen.getByRole('combobox', { name: '标签' }))
    await user.click(
      await screen.findByRole('option', { name: /待复核 \(2\)/ })
    )
    expect(onChange).toHaveBeenLastCalledWith('l1', '待复核')

    rerender(
      <TestQueryProvider>
        <JobLabelFilter
          workspaceId="ws1"
          valueId="l1"
          value="待复核"
          onChange={onChange}
        />
      </TestQueryProvider>
    )
    await user.click(screen.getByRole('combobox', { name: '标签' }))
    await user.click(screen.getByRole('option', { name: /本周发布 \(1\)/ }))
    expect(onChange).toHaveBeenLastCalledWith('l2', '本周发布')
    expect(screen.getByRole('combobox', { name: '标签' })).toHaveTextContent(
      '待复核 (2)'
    )
  })

  it('offers legacy facet names and clears back to no label', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(
      <TestQueryProvider>
        <JobLabelFilter
          workspaceId="ws1"
          valueId={null}
          value="旧原文"
          onChange={onChange}
        />
      </TestQueryProvider>
    )
    await user.click(screen.getByRole('combobox', { name: '标签' }))
    expect(
      await screen.findByRole('option', { name: /旧原文 \(1\)/ })
    ).toBeInTheDocument()
    await user.click(screen.getByRole('option', { name: '全部标签' }))
    expect(onChange).toHaveBeenCalledWith(null, null)
  })
})
