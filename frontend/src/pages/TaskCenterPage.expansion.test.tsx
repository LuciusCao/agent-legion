import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { Route, Routes } from 'react-router-dom'
import TaskCenterPage from './TaskCenterPage'
import {
  cancelRunBatch,
  listRunBatches,
  pauseRunBatch,
  resumeRunBatch,
} from '../api/runBatchesApi'
import { listJobBatchOperations } from '../api/jobBatchOperationsListApi'
import { fetchRunExpansionItems } from '../api/runExpansionApi'
import { MemoryRouter } from '../testing/TestMemoryRouter'
import { TestQueryProvider } from '../testing/testQueryClient'

vi.mock('../api/runBatchesApi', () => ({
  listRunBatches: vi.fn(),
  archiveRunBatch: vi.fn(),
  pauseRunBatch: vi.fn(),
  resumeRunBatch: vi.fn(),
  cancelRunBatch: vi.fn(),
}))
vi.mock('../api/jobBatchOperationsApi', () => ({
  getJobBatchOperation: vi.fn(),
  listJobBatchOperationResults: vi.fn(),
}))
vi.mock('../api/jobBatchOperationControlApi', () => ({
  pauseJobBatchOperation: vi.fn(),
  resumeJobBatchOperation: vi.fn(),
  cancelJobBatchOperation: vi.fn(),
}))
vi.mock('../api/jobBatchOperationsListApi', () => ({
  listJobBatchOperations: vi.fn(),
  archiveJobBatchOperation: vi.fn(),
}))
vi.mock('../api/runExpansionApi', () => ({
  fetchRunExpansionItems: vi.fn(),
}))
vi.mock('../hooks/useWorkerPausedStatus', () => ({
  useWorkerPausedStatus: () => ({ data: false }),
}))
vi.mock('../features/sharedResources/useWorkspaceAccess', () => ({
  useWorkspaceAccess: () => accessState,
}))

const accessState = { canEdit: true, isLoading: false }
const mockList = vi.mocked(listRunBatches)
const mockPause = vi.mocked(pauseRunBatch)
const mockResume = vi.mocked(resumeRunBatch)
const mockCancel = vi.mocked(cancelRunBatch)
const mockPreview = vi.mocked(fetchRunExpansionItems)

function batch(runId: string, status: string, total = 0) {
  return {
    run_id: runId,
    status,
    items_total: total,
    processed_count: 0,
    jobs_created: 0,
    chunk_errors: [],
    error_message: '',
    created_at: '2026-11-29T02:00:00Z',
    updated_at: '2026-11-29T02:00:00Z',
    finished_at: null,
    created_by: 'tester',
    archived_at: null,
    archive_source: null,
    failed_item_count: 0,
    failed_item_count_lower_bound: false,
  }
}

describe('TaskCenterPage run expansion', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    accessState.canEdit = true
    mockList.mockImplementation((_workspaceId, options) =>
      Promise.resolve({
        batches:
          options.view === 'active'
            ? [
                batch('run-planning', 'planning'),
                batch('run-awaiting', 'awaiting_confirmation', 4),
              ]
            : [],
        active_count: options.view === 'active' ? 2 : 0,
        next_cursor: null,
      } as never)
    )
    vi.mocked(listJobBatchOperations).mockResolvedValue({
      operations: [],
      active_count: 0,
      next_cursor: null,
    } as never)
    mockPreview.mockImplementation((_workspaceId, _runId, options) => {
      const cursor = options?.cursor ?? 0
      return Promise.resolve({
        total: 4,
        next_cursor: cursor === 0 ? 3 : null,
        items: Array.from({ length: cursor === 0 ? 3 : 1 }, (_, index) => ({
          position: cursor + index,
          source_job_id: `source-${cursor + index}`,
          bundle_id: `hidden-bundle-${cursor + index}`,
          title: `Readable ${cursor + index}`,
          params: { variant: index },
        })),
      } as never)
    })
    mockPause.mockResolvedValue({} as never)
    mockResume.mockResolvedValue({} as never)
    mockCancel.mockResolvedValue({} as never)
  })

  it('renders preparing and confirmation states with paginated preview and controls', async () => {
    render(
      <TestQueryProvider>
        <MemoryRouter initialEntries={['/workspaces/target/tasks']}>
          <Routes>
            <Route
              path="/workspaces/:workspaceId/tasks"
              element={<TaskCenterPage />}
            />
          </Routes>
        </MemoryRouter>
      </TestQueryProvider>
    )

    const planning = await screen.findByTestId('task-card-run-planning')
    const awaiting = await screen.findByTestId('task-card-run-awaiting')
    expect(planning).toHaveTextContent('准备中')
    expect(planning).toHaveTextContent('正在准备条目，完成后需确认')
    expect(awaiting).toHaveTextContent('待确认')
    expect(awaiting).toHaveTextContent('共 4 条 · 等待确认')
    expect(await within(awaiting).findByText('Readable 0')).toBeInTheDocument()
    expect(awaiting.textContent).not.toContain('hidden-bundle')

    fireEvent.click(within(awaiting).getByRole('button', { name: '下一页' }))
    expect(
      await within(awaiting).findByText('来源 Job source-3')
    ).toBeInTheDocument()
    fireEvent.click(
      within(awaiting).getByRole('button', { name: '确认并创建' })
    )
    await waitFor(() =>
      expect(mockResume).toHaveBeenCalledWith('target', 'run-awaiting')
    )

    fireEvent.click(within(planning).getByRole('button', { name: '暂停' }))
    await waitFor(() =>
      expect(mockPause).toHaveBeenCalledWith('target', 'run-planning')
    )
    fireEvent.click(within(planning).getByRole('button', { name: '取消' }))
    await waitFor(() =>
      expect(mockCancel).toHaveBeenCalledWith('target', 'run-planning')
    )
  })

  it('keeps preview readable for viewers but hides confirmation and run controls', async () => {
    accessState.canEdit = false
    render(
      <TestQueryProvider>
        <MemoryRouter initialEntries={['/workspaces/target/tasks']}>
          <Routes>
            <Route
              path="/workspaces/:workspaceId/tasks"
              element={<TaskCenterPage />}
            />
          </Routes>
        </MemoryRouter>
      </TestQueryProvider>
    )

    const planning = await screen.findByTestId('task-card-run-planning')
    const awaiting = await screen.findByTestId('task-card-run-awaiting')
    expect(await within(awaiting).findByText('Readable 0')).toBeInTheDocument()
    expect(
      within(awaiting).queryByRole('button', { name: '确认并创建' })
    ).not.toBeInTheDocument()
    expect(
      within(planning).queryByRole('button', { name: '暂停' })
    ).not.toBeInTheDocument()
    expect(
      within(planning).queryByRole('button', { name: '取消' })
    ).not.toBeInTheDocument()
    expect(
      within(awaiting).getByRole('button', { name: '下一页' })
    ).toBeInTheDocument()
    expect(mockResume).not.toHaveBeenCalled()
    expect(mockPause).not.toHaveBeenCalled()
    expect(mockCancel).not.toHaveBeenCalled()
  })
})
