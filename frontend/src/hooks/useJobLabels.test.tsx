import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createElement, type ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { reconcileJobLabelFilter, useJobLabels } from './useJobLabels'
import { useJobStore } from '../stores/jobStore'
import { initialJobDataState } from '../stores/job/initialState'
import { createTestQueryClient } from '../testing/testQueryClient'
import type { BatchAddJobLabelResponse, JobLabelRecord } from '../api/jobLabels'

const apiMocks = vi.hoisted(() => ({
  batchAddJobLabel: vi.fn(),
  createJobLabel: vi.fn(),
  updateJobLabel: vi.fn(),
  deleteJobLabel: vi.fn(),
  removeJobLabelAssociation: vi.fn(),
  fetchJobLabels: vi.fn(),
  fetchJobsSnapshot: vi.fn(),
  fetchJobFacets: vi.fn(),
}))

vi.mock('../api/jobLabels', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/jobLabels')>()
  return {
    ...actual,
    batchAddJobLabel: apiMocks.batchAddJobLabel,
    createJobLabel: apiMocks.createJobLabel,
    updateJobLabel: apiMocks.updateJobLabel,
    deleteJobLabel: apiMocks.deleteJobLabel,
    removeJobLabelAssociation: apiMocks.removeJobLabelAssociation,
    fetchJobLabels: apiMocks.fetchJobLabels,
  }
})
vi.mock('../api', () => ({
  fetchJobsSnapshot: apiMocks.fetchJobsSnapshot,
  fetchJobFacets: apiMocks.fetchJobFacets,
}))
vi.mock('../api/jobFacets', () => ({
  fetchJobFacets: apiMocks.fetchJobFacets,
}))

const label: JobLabelRecord = {
  id: 'l1',
  workspace_id: 'ws1',
  name: '待复核',
  color: 'orange',
  job_count: 1,
  created_at: '',
  updated_at: '',
}
const batchResponse: BatchAddJobLabelResponse = {
  label: '待复核',
  label_id: 'l1',
  selected_count: 1,
  added_count: 1,
  existing_count: 0,
}
const snapshot = {
  workspace_id: 'ws1',
  revision: 2,
  stats: {},
  jobs: [],
  total: 0,
  next_cursor: null,
}

function wrapper(client: ReturnType<typeof createTestQueryClient>) {
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children)
}

beforeEach(() => {
  vi.clearAllMocks()
  apiMocks.fetchJobLabels.mockResolvedValue({
    labels: [label],
    palette: ['orange'],
  })
  apiMocks.fetchJobsSnapshot.mockResolvedValue(snapshot)
  apiMocks.fetchJobFacets.mockResolvedValue({
    workspace_id: 'ws1',
    total: 0,
    status_counts: {},
    version_counts: {},
    node_counts: {},
    label_counts: {},
  })
  useJobStore.setState({
    ...initialJobDataState,
    selectedIds: new Set(),
    jobsWorkspaceId: 'ws1',
    filterConfig: { ...initialJobDataState.filterConfig },
  })
})

describe('reconcileJobLabelFilter', () => {
  it('clears a deleted managed filter but preserves a legacy text filter', () => {
    useJobStore.getState().setFilterConfig({ labelId: 'l1', label: '待复核' })
    reconcileJobLabelFilter('ws1', [])
    expect(useJobStore.getState().filterConfig.labelId).toBeNull()
    expect(useJobStore.getState().filterConfig.label).toBeNull()

    useJobStore.getState().setFilterConfig({ labelId: null, label: '旧原文' })
    reconcileJobLabelFilter('ws1', [label])
    expect(useJobStore.getState().filterConfig.label).toBe('旧原文')
  })
})

describe('label mutation refresh failures', () => {
  const cases = [
    {
      name: 'addToJobs',
      response: batchResponse,
      mock: apiMocks.batchAddJobLabel,
      invoke: (hook: ReturnType<typeof useJobLabels>) =>
        hook.addToJobs({ label_id: 'l1', job_ids: ['j1'] }),
    },
    {
      name: 'updateLabel',
      response: { ...label, name: '新名称' },
      mock: apiMocks.updateJobLabel,
      invoke: (hook: ReturnType<typeof useJobLabels>) =>
        hook.updateLabel('l1', { name: '新名称', color: 'orange' }),
    },
    {
      name: 'deleteLabel',
      response: { id: 'l1', removed_job_count: 1 },
      mock: apiMocks.deleteJobLabel,
      invoke: (hook: ReturnType<typeof useJobLabels>) =>
        hook.deleteLabel(label),
    },
    {
      name: 'removeAssociation',
      response: {
        job_id: 'j1',
        label_id: 'l1',
        removed: true,
        label: { ...label, job_count: 0 },
      },
      mock: apiMocks.removeJobLabelAssociation,
      invoke: (hook: ReturnType<typeof useJobLabels>) =>
        hook.removeAssociation('j1', { ...label }),
    },
  ]

  it.each(cases)(
    '$name returns the persisted result and retries only reads after a snapshot failure',
    async ({ response, mock, invoke }) => {
      mock.mockResolvedValue(response)
      apiMocks.fetchJobsSnapshot.mockRejectedValueOnce(new Error('offline'))
      const client = createTestQueryClient()
      const { result } = renderHook(() => useJobLabels('ws1'), {
        wrapper: wrapper(client),
      })
      await waitFor(() => expect(result.current.data).toBeTruthy())

      await act(async () => {
        await expect(invoke(result.current)).resolves.toEqual(response)
      })
      expect(mock).toHaveBeenCalledTimes(1)
      await waitFor(() =>
        expect(result.current.refreshError).toContain('列表刷新失败')
      )

      await act(async () => {
        await expect(result.current.retryRefresh()).resolves.toBe(true)
      })
      expect(mock).toHaveBeenCalledTimes(1)
      expect(apiMocks.fetchJobsSnapshot).toHaveBeenCalledTimes(2)
    }
  )

  it('createLabel returns the persisted record when catalog refresh fails and retries reads only', async () => {
    apiMocks.createJobLabel.mockResolvedValue(label)
    const client = createTestQueryClient()
    const { result } = renderHook(() => useJobLabels('ws1'), {
      wrapper: wrapper(client),
    })
    await waitFor(() => expect(result.current.data).toBeTruthy())
    apiMocks.fetchJobLabels.mockRejectedValueOnce(new Error('catalog offline'))

    await act(async () => {
      await expect(
        result.current.createLabel({ name: '待复核', color: 'orange' })
      ).resolves.toEqual(label)
    })
    expect(apiMocks.createJobLabel).toHaveBeenCalledTimes(1)
    await waitFor(() =>
      expect(result.current.refreshError).toContain('列表刷新失败')
    )

    await act(async () => {
      await expect(result.current.retryRefresh()).resolves.toBe(true)
    })
    expect(apiMocks.createJobLabel).toHaveBeenCalledTimes(1)
  })

  it.each(cases)(
    '$name exposes facets failure and clears it only after a successful retry',
    async ({ response, mock, invoke }) => {
      mock.mockResolvedValue(response)
      apiMocks.fetchJobFacets.mockRejectedValue(new Error('facets down'))
      const client = createTestQueryClient()
      const { result } = renderHook(() => useJobLabels('ws1'), {
        wrapper: wrapper(client),
      })
      await waitFor(() => expect(result.current.data).toBeTruthy())

      await act(async () => {
        await expect(invoke(result.current)).resolves.toEqual(response)
      })
      expect(mock).toHaveBeenCalledTimes(1)
      await waitFor(() =>
        expect(result.current.refreshError).toContain('列表刷新失败')
      )

      await act(async () => {
        await expect(result.current.retryRefresh()).resolves.toBe(false)
      })
      expect(result.current.refreshError).toContain('列表刷新失败')

      apiMocks.fetchJobFacets.mockResolvedValue({
        workspace_id: 'ws1',
        total: 0,
        status_counts: {},
        version_counts: {},
        node_counts: {},
        label_counts: {},
      })
      await act(async () => {
        await expect(result.current.retryRefresh()).resolves.toBe(true)
      })
      expect(result.current.refreshError).toBe('')
      expect(mock).toHaveBeenCalledTimes(1)
    }
  )

  it('createLabel exposes facets-only failure and clears it after recovery', async () => {
    apiMocks.createJobLabel.mockResolvedValue(label)
    apiMocks.fetchJobFacets.mockRejectedValue(new Error('facets down'))
    const client = createTestQueryClient()
    const { result } = renderHook(() => useJobLabels('ws1'), {
      wrapper: wrapper(client),
    })
    await waitFor(() => expect(result.current.data).toBeTruthy())

    await act(async () => {
      await expect(
        result.current.createLabel({ name: '待复核', color: 'orange' })
      ).resolves.toEqual(label)
    })
    await waitFor(() =>
      expect(result.current.refreshError).toContain('列表刷新失败')
    )
    await act(async () => {
      await expect(result.current.retryRefresh()).resolves.toBe(false)
    })
    expect(result.current.refreshError).toContain('列表刷新失败')

    apiMocks.fetchJobFacets.mockResolvedValue({
      workspace_id: 'ws1',
      total: 0,
      status_counts: {},
      version_counts: {},
      node_counts: {},
      label_counts: {},
    })
    await act(async () => {
      await expect(result.current.retryRefresh()).resolves.toBe(true)
    })
    expect(result.current.refreshError).toBe('')
    expect(apiMocks.createJobLabel).toHaveBeenCalledTimes(1)
  })
})
