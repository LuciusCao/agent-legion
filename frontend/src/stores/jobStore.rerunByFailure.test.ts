import { describe, it, expect, vi, beforeEach } from 'vitest'
import { normalizeJobs, useJobStore } from './jobStore'
import { createMockUiState, makeJob } from '../testing/fixtures'

vi.mock('../api', () => ({
  api: vi.fn(),
}))

vi.mock('../api/failureApi', () => ({
  rerunJobsByFailure: vi.fn(),
}))

vi.mock('./uiStore', () => ({
  useUiStore: {
    getState: vi.fn(),
    setState: vi.fn(),
  },
}))

import { rerunJobsByFailure } from '../api/failureApi'
import { isJobBatchAccepted } from '../api/jobBatchOperationsApi'
import { useUiStore } from './uiStore'

const mockRerunJobsByFailure = vi.mocked(rerunJobsByFailure)
const mockShowToast = vi.fn()
const mockGetState = vi.mocked(useUiStore.getState)
const mockRefreshFirstPage = vi.fn()

describe('jobStore rerunByFailureCategory', () => {
  beforeEach(() => {
    useJobStore.setState({
      ...normalizeJobs([
        makeJob({ id: 'j1', status: 'failed' }),
        makeJob({ id: 'j2', status: 'failed' }),
      ]),
      isLoading: false,
      listLoadError: null,
      selectedIds: new Set(['j1', 'j2']),
      selectionMode: 'explicit',
      selectionFilter: null,
      excludedIds: new Set(),
      selectionCount: null,
      selectMode: true,
      refreshFirstPage: mockRefreshFirstPage,
    })
    mockRefreshFirstPage.mockReset()
    mockRefreshFirstPage.mockResolvedValue(undefined)
    mockRerunJobsByFailure.mockReset()
    mockShowToast.mockReset()
    mockGetState.mockReturnValue(
      createMockUiState({ showToast: mockShowToast })
    )
  })

  it('posts the category request and refreshes jobs on success', async () => {
    mockRerunJobsByFailure.mockResolvedValue({
      results: [
        {
          job_id: 'j1',
          operation: 'rerun',
          status: 'succeeded',
          node_key: 'extract',
          rerun_nodes: ['extract'],
        },
        {
          job_id: 'j2',
          operation: 'rerun',
          status: 'skipped',
          node_key: null,
          reason_code: 'no_matching_failure',
        },
      ],
    })

    const data = await useJobStore.getState().rerunByFailureCategory('ws1', {
      category: 'technical',
      jobIds: ['j1', 'j2'],
    })

    expect(mockRerunJobsByFailure).toHaveBeenCalledWith('ws1', {
      category: 'technical',
      strategy: 'auto',
      job_ids: ['j1', 'j2'],
    })
    if (isJobBatchAccepted(data)) throw new Error('expected sync result')
    expect(data.results).toHaveLength(2)
    expect(mockShowToast).toHaveBeenCalledWith(
      '重跑完成：成功 1 项，跳过 1 项',
      'success'
    )
    expect(useJobStore.getState().selectedIds.size).toBe(0)
    expect(mockRefreshFirstPage).toHaveBeenCalledWith('ws1')
  })

  it('mentions upstream reruns in the toast when rerun_nodes exceed the failed node', async () => {
    mockRerunJobsByFailure.mockResolvedValue({
      results: [
        {
          job_id: 'j1',
          operation: 'rerun',
          status: 'succeeded',
          node_key: 'review',
          rerun_nodes: ['generate', 'review'],
        },
      ],
    })

    await useJobStore.getState().rerunByFailureCategory('ws1', {
      category: 'business',
      jobIds: ['j1'],
    })

    expect(mockShowToast).toHaveBeenCalledWith(
      '重跑完成：成功 1 项，含上游节点重跑',
      'success'
    )
  })

  it('surfaces errors via toast and rethrows', async () => {
    mockRerunJobsByFailure.mockRejectedValue(new Error('server down'))

    await expect(
      useJobStore.getState().rerunByFailureCategory('ws1', {
        category: 'unknown',
        jobIds: ['j1'],
      })
    ).rejects.toThrow('server down')

    expect(mockShowToast).toHaveBeenCalledWith('server down', 'error')
    // mutation 失败只走 toast，不写 listLoadError（任务列表加载失败的唯一
    // 信号）——健康列表不得被整页替换成错误页（#1189 评审 P1）。
    expect(useJobStore.getState().listLoadError).toBeNull()
    expect(useJobStore.getState().jobIds).toEqual(['j1', 'j2'])
  })

  it('includes from_node_key and force_recompute when explicitly selected', async () => {
    mockRerunJobsByFailure.mockResolvedValue({
      results: [
        {
          job_id: 'j1',
          operation: 'rerun',
          status: 'succeeded',
          node_key: 'extract',
          rerun_nodes: ['extract'],
        },
      ],
    })

    await useJobStore.getState().rerunByFailureCategory('ws1', {
      category: 'technical',
      jobIds: ['j1'],
      fromNodeKey: 'extract',
      forceRecompute: true,
    })

    expect(mockRerunJobsByFailure).toHaveBeenCalledWith('ws1', {
      category: 'technical',
      strategy: 'auto',
      job_ids: ['j1'],
      from_node_key: 'extract',
      force_recompute: true,
    })
  })

  it('does nothing when there are no job ids', async () => {
    useJobStore.setState({ selectedIds: new Set() })

    const data = await useJobStore.getState().rerunByFailureCategory('ws1', {
      category: 'technical',
    })

    expect(data).toEqual({ results: [] })
    expect(mockRerunJobsByFailure).not.toHaveBeenCalled()
  })
})
