import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { JobLabelManagementDialog } from './JobLabelManagementDialog'
import { makeJob } from '../../testing/fixtures'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { useJobStore } from '../../stores/jobStore'
import { initialJobDataState } from '../../stores/job/initialState'
import type { JobLabelColor, JobLabelRecord } from '../../api/jobLabels'
import { refreshJobFacets } from '../../hooks/workspaceFacetsRefresh'

const apiMocks = vi.hoisted(() => ({
  fetchJobLabels: vi.fn(),
  createJobLabel: vi.fn(),
  updateJobLabel: vi.fn(),
  deleteJobLabel: vi.fn(),
  fetchJobsSnapshot: vi.fn(),
  fetchJobFacets: vi.fn(),
}))

vi.mock('../../api/jobLabels', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/jobLabels')>()
  return {
    ...actual,
    fetchJobLabels: apiMocks.fetchJobLabels,
    createJobLabel: apiMocks.createJobLabel,
    updateJobLabel: apiMocks.updateJobLabel,
    deleteJobLabel: apiMocks.deleteJobLabel,
  }
})
vi.mock('../../api/jobFacets', () => ({
  fetchJobFacets: apiMocks.fetchJobFacets,
}))
vi.mock('../../api', () => ({
  fetchJobsSnapshot: apiMocks.fetchJobsSnapshot,
  fetchJobFacets: apiMocks.fetchJobFacets,
}))

const baseLabels: JobLabelRecord[] = [
  {
    id: 'l1',
    workspace_id: 'ws1',
    name: '本周发布',
    color: 'blue',
    job_count: 2,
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
  {
    id: 'l3',
    workspace_id: 'ws1',
    name: '课后复习',
    color: 'teal',
    job_count: 2,
    created_at: '',
    updated_at: '',
  },
]
let labels: JobLabelRecord[]
let job = makeJob()
let serverJob = job

function renderDialog(canEdit = true) {
  const onClose = vi.fn()
  const utils = render(
    <TestQueryProvider>
      <JobLabelManagementDialog
        open
        workspaceId="ws1"
        canEdit={canEdit}
        onClose={onClose}
      />
    </TestQueryProvider>
  )
  return {
    ...utils,
    onClose,
    rerenderAccess(nextCanEdit: boolean) {
      utils.rerender(
        <TestQueryProvider>
          <JobLabelManagementDialog
            open
            workspaceId="ws1"
            canEdit={nextCanEdit}
            onClose={onClose}
          />
        </TestQueryProvider>
      )
    },
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  labels = baseLabels.map((label) => ({ ...label }))
  apiMocks.fetchJobLabels.mockImplementation(() =>
    Promise.resolve({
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
  )
  apiMocks.fetchJobFacets.mockResolvedValue({
    workspace_id: 'ws1',
    total: 1,
    status_counts: {},
    version_counts: {},
    node_counts: {},
  })
  apiMocks.fetchJobsSnapshot.mockImplementation(() =>
    Promise.resolve({
      workspace_id: 'ws1',
      revision: useJobStore.getState().revision + 1,
      stats: {},
      jobs: [serverJob],
      total: 1,
      next_cursor: null,
    })
  )
  apiMocks.createJobLabel.mockImplementation(
    (_ws, request: { name: string; color: JobLabelColor }) => {
      const record = {
        id: 'new-id',
        workspace_id: 'ws1',
        name: request.name,
        color: request.color,
        job_count: 0,
        created_at: '',
        updated_at: '',
      }
      labels = [...labels, record]
      return Promise.resolve(record)
    }
  )
  apiMocks.updateJobLabel.mockImplementation(
    (_ws, id: string, request: { name?: string; color?: JobLabelColor }) => {
      const previous = labels.find((label) => label.id === id)!
      const record = {
        ...previous,
        name: request.name ?? previous.name,
        color: request.color ?? previous.color,
      }
      labels = labels.map((label) => (label.id === id ? record : label))
      serverJob = {
        ...serverJob,
        labels: (serverJob.label_details ?? []).map((detail) =>
          detail.id === id ? record.name : detail.name
        ),
        label_details: (serverJob.label_details ?? []).map((detail) =>
          detail.id === id
            ? { id: record.id, name: record.name, color: record.color }
            : detail
        ),
      }
      return Promise.resolve(record)
    }
  )
  apiMocks.deleteJobLabel.mockImplementation((_ws, id: string) => {
    const removed = labels.find((label) => label.id === id)!
    labels = labels.filter((label) => label.id !== id)
    serverJob = {
      ...serverJob,
      labels: (serverJob.label_details ?? [])
        .filter((detail) => detail.id !== id)
        .map((detail) => detail.name),
      label_details: (serverJob.label_details ?? []).filter(
        (detail) => detail.id !== id
      ),
    }
    return Promise.resolve({ id, removed_job_count: removed.job_count })
  })
  job = makeJob({
    id: 'j1',
    title: '勾股定理',
    labels: ['本周发布', '已审核'],
    label_details: [
      { id: 'l1', name: '本周发布', color: 'blue' },
      { id: 'l2', name: '已审核', color: 'green' },
    ],
  })
  serverJob = { ...job }
  useJobStore.setState({
    ...initialJobDataState,
    selectedIds: new Set(),
    filterConfig: { ...initialJobDataState.filterConfig },
  })
  useJobStore.getState().setJobsSnapshot('ws1', 4, [job])
})

describe('JobLabelManagementDialog real API integration', () => {
  it('edits name/color and synchronizes catalog, loaded jobs and the active filter', async () => {
    serverJob = {
      ...job,
      labels: [...(job.labels ?? []), '课后复习'],
      label_details: [
        ...(job.label_details ?? []),
        { id: 'l3', name: '课后复习', color: 'teal' },
      ],
    }
    useJobStore.getState().setJobsSnapshot('ws1', 4, [serverJob])
    useJobStore.getState().setFilterConfig({ labelId: 'l3', label: '课后复习' })
    const user = userEvent.setup()
    renderDialog()
    await user.click(
      await screen.findByRole('button', {
        name: '编辑标签 课后复习，2 个关联任务',
      })
    )
    const input = screen.getByRole('textbox', { name: '标签名称' })
    await user.clear(input)
    await user.type(input, '已审核·复习')
    await user.click(screen.getByRole('radio', { name: /紫色/ }))
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    await screen.findByText('已更新“已审核·复习”，2 个关联任务已同步。')
    expect(apiMocks.updateJobLabel).toHaveBeenCalledWith('ws1', 'l3', {
      name: '已审核·复习',
      color: 'purple',
    })
    expect(labels.find((label) => label.id === 'l3')).toMatchObject({
      name: '已审核·复习',
      color: 'purple',
    })
    expect(useJobStore.getState().filterConfig).toMatchObject({
      labelId: 'l3',
      label: '已审核·复习',
    })
    expect(useJobStore.getState().jobsById.j1.label_details).toContainEqual({
      id: 'l3',
      name: '已审核·复习',
      color: 'purple',
    })
    expect(apiMocks.fetchJobFacets).toHaveBeenCalled()
  })

  it('keeps create success visible after catalog refresh failure and retries reads only', async () => {
    const user = userEvent.setup()
    renderDialog()
    await waitFor(() =>
      expect(apiMocks.fetchJobLabels).toHaveBeenCalledTimes(1)
    )
    apiMocks.fetchJobLabels.mockRejectedValueOnce(new Error('catalog offline'))
    await user.click(screen.getByRole('button', { name: '新建标签' }))
    await user.type(screen.getByRole('textbox', { name: '标签名称' }), '零关联')
    await user.click(screen.getByRole('button', { name: '创建标签' }))

    await screen.findByText('已创建“零关联”，当前关联 0 个任务。')
    expect(await screen.findByText(/列表刷新失败/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '重试刷新' }))
    await waitFor(() =>
      expect(screen.queryByText(/列表刷新失败/)).not.toBeInTheDocument()
    )
    expect(apiMocks.createJobLabel).toHaveBeenCalledTimes(1)
  })

  it('shows create success and facets failure, then clears it after recovery', async () => {
    apiMocks.fetchJobFacets.mockRejectedValueOnce(new Error('facets down'))
    const user = userEvent.setup()
    renderDialog()
    await user.click(screen.getByRole('button', { name: '新建标签' }))
    await user.type(screen.getByRole('textbox', { name: '标签名称' }), '零关联')
    await user.click(screen.getByRole('button', { name: '创建标签' }))

    await screen.findByText('已创建“零关联”，当前关联 0 个任务。')
    expect(await screen.findByText(/列表刷新失败/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '重试刷新' }))
    await waitFor(() =>
      expect(screen.queryByText(/列表刷新失败/)).not.toBeInTheDocument()
    )
    expect(apiMocks.createJobLabel).toHaveBeenCalledTimes(1)
  })

  it('keeps update success visible after snapshot failure and retries reads only', async () => {
    apiMocks.fetchJobsSnapshot.mockRejectedValueOnce(new Error('offline'))
    const user = userEvent.setup()
    renderDialog()
    await user.click(
      await screen.findByRole('button', {
        name: '编辑标签 课后复习，2 个关联任务',
      })
    )
    const input = screen.getByRole('textbox', { name: '标签名称' })
    await user.clear(input)
    await user.type(input, '已审核·复习')
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    await screen.findByText('已更新“已审核·复习”，2 个关联任务已同步。')
    expect(await screen.findByText(/列表刷新失败/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '重试刷新' }))
    await waitFor(() =>
      expect(screen.queryByText(/列表刷新失败/)).not.toBeInTheDocument()
    )
    expect(apiMocks.updateJobLabel).toHaveBeenCalledTimes(1)
  })

  it('keeps delete success visible after snapshot failure and retries reads only', async () => {
    apiMocks.fetchJobsSnapshot.mockRejectedValueOnce(new Error('offline'))
    const user = userEvent.setup()
    renderDialog()
    await user.click(
      await screen.findByRole('button', {
        name: '删除标签 本周发布 并移除全部 2 个关联',
      })
    )
    await user.click(
      screen.getByRole('button', { name: '删除标签并移除 2 个关联' })
    )

    await screen.findByText('已删除“本周发布”并移除 2 个关联；全部任务均保留。')
    expect(await screen.findByText(/列表刷新失败/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '重试刷新' }))
    await waitFor(() =>
      expect(screen.queryByText(/列表刷新失败/)).not.toBeInTheDocument()
    )
    expect(apiMocks.deleteJobLabel).toHaveBeenCalledTimes(1)
  })

  it('blocks a trimmed duplicate rename without modifying the original association', async () => {
    const user = userEvent.setup()
    renderDialog()
    await user.click(
      await screen.findByRole('button', {
        name: '编辑标签 课后复习，2 个关联任务',
      })
    )
    const input = screen.getByRole('textbox', { name: '标签名称' })
    await user.clear(input)
    await user.type(input, '  已审核  ')

    expect(screen.getByRole('button', { name: '保存修改' })).toBeDisabled()
    expect(screen.getByText(/当前标签及其关联尚未修改/)).toBeInTheDocument()
    expect(apiMocks.updateJobLabel).not.toHaveBeenCalled()
    expect(labels.find((label) => label.id === 'l3')).toMatchObject({
      name: '课后复习',
      color: 'teal',
    })
  })

  it('deletes the catalog definition and associations while preserving every job', async () => {
    useJobStore.getState().setFilterConfig({ labelId: 'l1', label: '本周发布' })
    const user = userEvent.setup()
    renderDialog()
    await user.click(
      await screen.findByRole('button', {
        name: '删除标签 本周发布 并移除全部 2 个关联',
      })
    )

    expect(
      screen.getByRole('dialog', { name: '删除标签并移除全部关联？' })
    ).toHaveTextContent('删除标签不会删除任务')
    expect(screen.getByRole('button', { name: '取消' })).toHaveFocus()
    await user.click(
      screen.getByRole('button', { name: '删除标签并移除 2 个关联' })
    )

    await screen.findByText('已删除“本周发布”并移除 2 个关联；全部任务均保留。')
    expect(apiMocks.deleteJobLabel).toHaveBeenCalledWith('ws1', 'l1')
    expect(useJobStore.getState().jobIds).toEqual(['j1'])
    expect(useJobStore.getState().jobsById.j1.label_details).toEqual([
      { id: 'l2', name: '已审核', color: 'green' },
    ])
    expect(useJobStore.getState().filterConfig.label).toBeNull()
    expect(labels.some((label) => label.id === 'l1')).toBe(false)
  })

  it('cancel leaves the catalog and jobs unchanged and restores focus to the delete entry', async () => {
    const user = userEvent.setup()
    renderDialog()
    const entry = await screen.findByRole('button', {
      name: '删除标签 本周发布 并移除全部 2 个关联',
    })
    await user.click(entry)
    await user.click(screen.getByRole('button', { name: '取消' }))

    expect(apiMocks.deleteJobLabel).not.toHaveBeenCalled()
    expect(labels).toHaveLength(3)
    expect(useJobStore.getState().jobsById.j1).toEqual(job)
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: '编辑标签 本周发布，2 个关联任务' })
      ).toHaveFocus()
    )
  })

  it('creates an independent zero-association label with all eight named colors available', async () => {
    const user = userEvent.setup()
    renderDialog()
    await user.click(await screen.findByRole('button', { name: '新建标签' }))
    expect(screen.getAllByRole('radio')).toHaveLength(8)
    await user.type(
      screen.getByRole('textbox', { name: '标签名称' }),
      '\u{1F4CC} 移动验收'
    )
    await user.click(screen.getByRole('radio', { name: /粉色/ }))
    await user.click(screen.getByRole('button', { name: '创建标签' }))

    await screen.findByText('已创建“\u{1F4CC} 移动验收”，当前关联 0 个任务。')
    expect(apiMocks.createJobLabel).toHaveBeenCalledWith('ws1', {
      name: '\u{1F4CC} 移动验收',
      color: 'pink',
    })
    expect(labels.find((label) => label.id === 'new-id')).toMatchObject({
      job_count: 0,
      color: 'pink',
    })
  })

  it('maps a duplicate response and blocks double submit while busy', async () => {
    let rejectUpdate!: (reason: unknown) => void
    apiMocks.updateJobLabel.mockReturnValue(
      new Promise((_resolve, reject) => {
        rejectUpdate = reject
      })
    )
    const user = userEvent.setup()
    const { onClose } = renderDialog()
    await user.click(
      await screen.findByRole('button', {
        name: '编辑标签 课后复习，2 个关联任务',
      })
    )
    const save = screen.getByRole('button', { name: '保存修改' })

    await user.dblClick(save)
    expect(apiMocks.updateJobLabel).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('textbox', { name: '标签名称' })).toBeDisabled()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(onClose).not.toHaveBeenCalled()

    await act(async () => {
      rejectUpdate(Object.assign(new Error('conflict'), { status: 409 }))
    })
    expect(await screen.findByText(/已存在精确同名标签/)).toBeInTheDocument()
  })

  it('disables every write control after access revocation', async () => {
    const { rerenderAccess } = renderDialog()
    await screen.findByRole('button', { name: '新建标签' })
    rerenderAccess(false)

    expect(
      screen.getByText('当前为只读权限或编辑权限已被撤销，无法修改标签。')
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '新建标签' })).toBeDisabled()
    expect(
      screen.getByRole('button', { name: '编辑标签 课后复习，2 个关联任务' })
    ).toBeDisabled()
    expect(
      screen.getByRole('button', {
        name: '删除标签 本周发布 并移除全部 2 个关联',
      })
    ).toBeDisabled()
    expect(apiMocks.updateJobLabel).not.toHaveBeenCalled()
    expect(apiMocks.deleteJobLabel).not.toHaveBeenCalled()
  })
})

describe('JobLabelManagementDialog mutation ordering', () => {
  it('does not let an older rename response overwrite a newer server rename', async () => {
    let resolveUpdate!: (value: unknown) => void
    apiMocks.updateJobLabel.mockReturnValue(
      new Promise((resolve) => {
        resolveUpdate = resolve
      })
    )
    serverJob = {
      ...serverJob,
      labels: [...(serverJob.labels ?? []), '课后复习'],
      label_details: [
        ...(serverJob.label_details ?? []),
        { id: 'l3', name: '课后复习', color: 'teal' },
      ],
    }
    useJobStore.getState().setJobsSnapshot('ws1', 4, [serverJob])
    useJobStore.getState().setFilterConfig({ labelId: 'l3', label: '课后复习' })
    const user = userEvent.setup()
    renderDialog()
    await user.click(
      await screen.findByRole('button', {
        name: '编辑标签 课后复习，2 个关联任务',
      })
    )
    await user.click(screen.getByRole('button', { name: '保存修改' }))

    serverJob = {
      ...serverJob,
      labels: (serverJob.label_details ?? []).map((detail) =>
        detail.id === 'l3' ? '服务端最新' : detail.name
      ),
      label_details: (serverJob.label_details ?? []).map((detail) =>
        detail.id === 'l3'
          ? { id: 'l3', name: '服务端最新', color: 'pink' }
          : detail
      ),
    }
    labels = labels.map((label) =>
      label.id === 'l3'
        ? { ...label, name: '服务端最新', color: 'pink' }
        : label
    )
    useJobStore.getState().applyJobPatchBatch('ws1', 5, [serverJob], [])
    await act(async () => {
      resolveUpdate({
        ...baseLabels[2],
        name: '旧返回',
        color: 'teal',
      })
    })

    await waitFor(() => {
      expect(useJobStore.getState().jobsById.j1.label_details).toContainEqual({
        id: 'l3',
        name: '服务端最新',
        color: 'pink',
      })
      expect(useJobStore.getState().filterConfig.label).toBe('服务端最新')
    })
    expect(apiMocks.fetchJobsSnapshot).toHaveBeenCalled()
  })

  it('does not let an older createLabel facet refresh overwrite newer counts', async () => {
    const facets = (name: string) => ({
      workspace_id: 'ws1',
      total: 1,
      status_counts: {},
      version_counts: {},
      node_counts: {},
      label_counts: { [name]: 1 },
    })
    let resolveOld!: (value: ReturnType<typeof facets>) => void
    let resolveNew!: (value: ReturnType<typeof facets>) => void
    apiMocks.fetchJobFacets
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveOld = resolve
          })
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveNew = resolve
          })
      )
    const user = userEvent.setup()
    renderDialog()
    await user.click(screen.getByRole('button', { name: '新建标签' }))
    await user.type(screen.getByRole('textbox', { name: '标签名称' }), '零关联')
    await user.click(screen.getByRole('button', { name: '创建标签' }))
    await waitFor(() =>
      expect(apiMocks.fetchJobFacets).toHaveBeenCalledTimes(1)
    )

    const newerRefresh = refreshJobFacets('ws1', false, () => false)
    resolveNew(facets('新计数'))
    await newerRefresh
    resolveOld(facets('旧计数'))
    await screen.findByText('已创建“零关联”，当前关联 0 个任务。')

    expect(useJobStore.getState().facets?.label_counts).toEqual({ 新计数: 1 })
  })
})
