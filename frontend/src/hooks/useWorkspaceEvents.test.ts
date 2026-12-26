import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { MockInstance } from 'vitest'
import { createElement, type ReactNode } from 'react'
import { renderHook, waitFor, act } from '@testing-library/react'
import { QueryClientProvider, useQuery } from '@tanstack/react-query'
import { useWorkspaceEvents } from './useWorkspaceEvents'
import { handleWorkspaceEvent } from './workspaceEventHandlers'
import { createJobSummary, useJobStore } from '../stores/jobStore'
import { EventSourceMock } from '../testing/eventSourceMock'
import { createTestQueryClient } from '../testing/testQueryClient'
import { queryKeys } from '../lib/queryKeys'
import * as api from '../api'
import type { JobLabelCatalogResponse } from '../api/jobLabels'

vi.mock('../api')

const mockFetchJobsSnapshot = vi.mocked(api.fetchJobsSnapshot)
const mockFetchJobFacets = vi.mocked(api.fetchJobFacets)
const makeJob = createJobSummary

// refreshWorkspaceEvents / invalidateAgentWorkers 都走 queryClient
// .invalidateQueries，这里按 key 前缀过滤出目标查询的失效调用。
function invalidateCallsFor(spy: MockInstance, keyPrefix: string) {
  return spy.mock.calls.filter(
    ([filters]) =>
      (filters as { queryKey?: readonly unknown[] } | undefined)
        ?.queryKey?.[0] === keyPrefix
  )
}

const emptyFacets = {
  workspace_id: 'ws1',
  total: 0,
  status_counts: {},
  version_counts: {},
  node_counts: {},
}

const emptyFilterParams = {
  status: null,
  search: null,
  workflow_version: null,
  workflow_version_none: false,
  active_node_key: null,
  paused: null,
}

describe('useWorkspaceEvents', () => {
  const originalEventSource = globalThis.EventSource
  let testClient = createTestQueryClient()

  // Hook 内的 workers invalidate 走 useQueryClient，每个用例给独立 client。
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: testClient }, children)
  const renderEvents = (...args: Parameters<typeof useWorkspaceEvents>) =>
    renderHook(() => useWorkspaceEvents(...args), { wrapper })

  beforeEach(() => {
    testClient = createTestQueryClient()
    EventSourceMock.reset()
    globalThis.EventSource = EventSourceMock as unknown as typeof EventSource
    useJobStore.setState({
      jobs: [],
      jobsById: {},
      jobIds: [],
      revision: 0,
      isLoading: false,
      listLoadError: null,
    })
    vi.clearAllMocks()
    mockFetchJobsSnapshot.mockResolvedValue({
      workspace_id: 'ws1',
      revision: 0,
      stats: {},
      jobs: [],
      next_cursor: null,
    })
    mockFetchJobFacets.mockResolvedValue(emptyFacets)
  })

  afterEach(() => {
    globalThis.EventSource = originalEventSource
    vi.useRealTimers()
  })

  it('connects to workspace SSE endpoint', async () => {
    renderEvents('ws1')
    await waitFor(() => {
      expect(EventSourceMock.instances.length).toBe(1)
    })
    expect(EventSourceMock.instances[0].url).toContain(
      '/api/workspaces/ws1/events'
    )
  })

  it('loads jobs snapshot on open', async () => {
    mockFetchJobsSnapshot.mockResolvedValueOnce({
      workspace_id: 'ws1',
      revision: 1,
      stats: { running: 1 },
      jobs: [makeJob({ id: 'j1', workspace_id: 'ws1', status: 'running' })],
      next_cursor: null,
    })

    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
    })

    await waitFor(() => {
      expect(mockFetchJobsSnapshot).toHaveBeenCalledWith(
        'ws1',
        500,
        undefined,
        emptyFilterParams
      )
      expect(useJobStore.getState().jobsById.j1?.status).toBe('running')
    })
  })

  it('receiving a non-heartbeat message invalidates workspace stats', async () => {
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
      await vi.advanceTimersByTimeAsync(0)
    })

    await act(async () => {
      source.onmessage?.(
        new MessageEvent('message', {
          data: JSON.stringify({
            type: 'job_updated',
            workspace_id: 'ws1',
            job_id: 'job1',
          }),
        })
      )
    })

    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })

    // Job list changes arrive via job_patch_batch; legacy job_updated only
    // triggers a stats refresh, never a full jobs refetch. #1183: stats
    // refresh failures no longer route into the job store, so the
    // throwOnError plumbing is gone too.
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: queryKeys.workspaceStats('ws1'),
    })
  })

  it('coalesces rapid job update messages into one stats invalidation', async () => {
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
      await vi.advanceTimersByTimeAsync(0)
    })

    await act(async () => {
      for (const jobId of ['job1', 'job2', 'job3']) {
        source.onmessage?.(
          new MessageEvent('message', {
            data: JSON.stringify({
              type: 'job_updated',
              workspace_id: 'ws1',
              job_id: jobId,
            }),
          })
        )
      }
    })

    expect(invalidateCallsFor(invalidateSpy, 'workspaceStats')).toHaveLength(0)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })

    expect(invalidateCallsFor(invalidateSpy, 'workspaceStats')).toHaveLength(1)
  })

  it('closes the EventSource on cleanup', () => {
    const { unmount } = renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    unmount()

    expect(source.close).toHaveBeenCalled()
  })

  it('resets jobs and sets loading when workspaceId changes', () => {
    useJobStore.setState({
      jobs: [createJobSummary({ id: 'j1', workspace_id: 'ws1' })],
      jobsById: { j1: createJobSummary({ id: 'j1', workspace_id: 'ws1' }) },
      jobIds: ['j1'],
      isLoading: false,
      jobsWorkspaceId: 'ws1',
    })

    renderEvents('ws2')

    expect(useJobStore.getState().jobs).toEqual([])
    expect(useJobStore.getState().isLoading).toBe(true)
    expect(useJobStore.getState().jobsWorkspaceId).toBe('ws2')
  })

  it('clears loading after SSE opens and jobs are fetched', async () => {
    mockFetchJobsSnapshot.mockResolvedValueOnce({
      workspace_id: 'ws1',
      revision: 1,
      stats: {},
      jobs: [makeJob({ id: 'j2', workspace_id: 'ws1' })],
      next_cursor: null,
    })

    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
    })

    await waitFor(() => {
      expect(useJobStore.getState().isLoading).toBe(false)
      expect(useJobStore.getState().jobs).toHaveLength(1)
    })
  })

  it('clears a previous list load error after successful refresh', async () => {
    useJobStore.setState({ listLoadError: 'previous error' })

    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
    })

    await waitFor(() => {
      expect(useJobStore.getState().listLoadError).toBeNull()
    })
  })

  it('does not connect when enabled is false', () => {
    renderEvents('ws1', false)
    expect(EventSourceMock.instances.length).toBe(0)
  })

  it('does not connect when workspaceId is undefined', () => {
    renderEvents(undefined)
    expect(EventSourceMock.instances.length).toBe(0)
  })

  it('statsOnly invalidates workspace stats but not jobs on refresh', async () => {
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')
    renderEvents('ws1', true, true)
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onmessage?.(
        new MessageEvent('message', {
          data: JSON.stringify({
            type: 'job_updated',
            workspace_id: 'ws1',
            job_id: 'job1',
          }),
        })
      )
    })

    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })

    expect(invalidateCallsFor(invalidateSpy, 'workspaceStats')).toHaveLength(1)
  })

  it('invalidates nodeRuns on job updates so the inspector echo stays fresh (codex r4 P2 on #427)', async () => {
    // 检查器在节点运行前已挂载时 nodeRuns 查询缓存空记录——job 更新
    // 事件（运行开始/结束）必须失效该前缀，节点完成运行时「实际执行」
    // 才能即时刷新，而不是等窗口聚焦或重挂载。
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
      await vi.advanceTimersByTimeAsync(0)
    })

    await act(async () => {
      source.onmessage?.(
        new MessageEvent('message', {
          data: JSON.stringify({
            type: 'job_updated',
            workspace_id: 'ws1',
            job_id: 'job1',
          }),
        })
      )
    })

    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })

    expect(invalidateCallsFor(invalidateSpy, 'nodeRuns')).toHaveLength(1)
  })

  it('updates workspace stats from payload stats', async () => {
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
    })
    await waitFor(() => {
      expect(mockFetchJobsSnapshot).toHaveBeenCalled()
    })

    await act(async () => {
      source.onmessage?.(
        new MessageEvent('message', {
          data: JSON.stringify({
            type: 'stats_updated',
            workspace_id: 'ws1',
            stats: { running: 2, completed: 5 },
          }),
        })
      )
    })

    await waitFor(() => {
      expect(testClient.getQueryData(queryKeys.workspaceStats('ws1'))).toEqual({
        job_stats: { running: 2, completed: 5 },
      })
    })
  })

  it('ignores messages for other workspaces', async () => {
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
    })
    await waitFor(() => {
      expect(mockFetchJobsSnapshot).toHaveBeenCalled()
    })

    await act(async () => {
      source.onmessage?.(
        new MessageEvent('message', {
          data: JSON.stringify({
            type: 'job_updated',
            workspace_id: 'ws2',
            job_id: 'job1',
          }),
        })
      )
    })

    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)))
    expect(invalidateCallsFor(invalidateSpy, 'workspaceStats')).toHaveLength(0)
  })

  it('ignores heartbeat messages', async () => {
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
    })
    await waitFor(() => {
      expect(mockFetchJobsSnapshot).toHaveBeenCalled()
    })

    await act(async () => {
      source.onmessage?.(
        new MessageEvent('message', {
          data: ':heartbeat',
        })
      )
    })

    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)))
    expect(invalidateCallsFor(invalidateSpy, 'workspaceStats')).toHaveLength(0)
  })

  it('reconnects after an error', async () => {
    vi.useFakeTimers()
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onerror?.()
    })

    await act(async () => {
      vi.advanceTimersByTime(1100)
    })

    expect(EventSourceMock.instances.length).toBe(2)
    vi.useRealTimers()
  })

  it('applies job patch batch without fetching all jobs', async () => {
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
    })
    await waitFor(() => {
      expect(mockFetchJobsSnapshot).toHaveBeenCalled()
    })

    source.emitMessage({
      type: 'job_patch_batch',
      workspace_id: 'ws1',
      revision: 2,
      stats: { running: 1 },
      jobs: [makeJob({ id: 'j1', workspace_id: 'ws1', status: 'running' })],
      deleted_job_ids: [],
    })

    await waitFor(() => {
      expect(useJobStore.getState().jobsById.j1.status).toBe('running')
    })
  })

  it('resyncs jobs and the active label catalog when the pending queue overflows', async () => {
    let snapshotCalls = 0
    mockFetchJobsSnapshot.mockImplementation(() => {
      snapshotCalls += 1
      if (snapshotCalls === 1) return new Promise(() => {})
      return Promise.resolve({
        workspace_id: 'ws1',
        revision: 5,
        stats: {},
        jobs: [],
        next_cursor: null,
      })
    })
    let serverCatalog: JobLabelCatalogResponse = {
      labels: [
        {
          id: 'l1',
          workspace_id: 'ws1',
          name: '待重命名',
          color: 'blue',
          job_count: 0,
          created_at: '',
          updated_at: '',
        },
        {
          id: 'l3',
          workspace_id: 'ws1',
          name: '待删除',
          color: 'red',
          job_count: 0,
          created_at: '',
          updated_at: '',
        },
      ],
      palette: ['blue', 'red'],
    }
    renderEvents('ws1')
    const catalogQuery = renderHook(
      () =>
        useQuery({
          queryKey: queryKeys.jobLabels('ws1'),
          queryFn: () => Promise.resolve(serverCatalog),
        }),
      { wrapper }
    )
    await waitFor(() => {
      expect(catalogQuery.result.current.data).toEqual(serverCatalog)
    })
    const source = EventSourceMock.instances[0]
    await act(async () => {
      source.onopen?.()
    })
    await waitFor(() => {
      expect(mockFetchJobsSnapshot).toHaveBeenCalledTimes(1)
    })
    serverCatalog = {
      labels: [
        {
          id: 'l1',
          workspace_id: 'ws1',
          name: '已重命名',
          color: 'teal',
          job_count: 0,
          created_at: '',
          updated_at: '',
        },
        {
          id: 'l2',
          workspace_id: 'ws1',
          name: '零关联新建',
          color: 'green',
          job_count: 0,
          created_at: '',
          updated_at: '',
        },
      ],
      palette: ['teal', 'green'],
    }

    await act(async () => {
      for (let i = 0; i < 1001; i += 1) {
        source.onmessage?.(
          new MessageEvent('message', {
            data: JSON.stringify({
              type: i % 2 === 0 ? 'job_updated' : 'job_label_catalog_changed',
              workspace_id: 'ws1',
              job_id: `job${i}`,
              revision: i + 1,
            }),
          })
        )
      }
    })

    await waitFor(() => {
      expect(mockFetchJobsSnapshot).toHaveBeenCalledTimes(2)
      expect(catalogQuery.result.current.data).toEqual(serverCatalog)
    })
    expect(
      catalogQuery.result.current.data?.labels.map((label) => label.name)
    ).toEqual(['已重命名', '零关联新建'])
  })

  it('resyncs snapshot when backend requests resync', async () => {
    mockFetchJobsSnapshot.mockResolvedValueOnce({
      workspace_id: 'ws1',
      revision: 10,
      stats: { completed: 1 },
      jobs: [makeJob({ id: 'j2', workspace_id: 'ws1', status: 'completed' })],
      next_cursor: null,
    })
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
    })
    await waitFor(() => {
      expect(mockFetchJobsSnapshot).toHaveBeenCalled()
    })

    source.emitMessage({
      type: 'resync_required',
      workspace_id: 'ws1',
      latest_revision: 10,
      reason: 'event_buffer_overflow',
    })

    await waitFor(() => {
      expect(useJobStore.getState().jobsById.j2.status).toBe('completed')
    })
  })

  it('loads only the first snapshot page and fetches facets', async () => {
    mockFetchJobsSnapshot.mockResolvedValueOnce({
      workspace_id: 'ws1',
      revision: 3,
      stats: { running: 1 },
      total: 900,
      jobs: [makeJob({ id: 'j1', workspace_id: 'ws1', status: 'running' })],
      next_cursor: 'cursor-page-2',
    })

    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
    })

    await waitFor(() => {
      expect(useJobStore.getState().isLoading).toBe(false)
    })
    // No next_cursor loop: the remaining pages load via infinite scroll.
    expect(mockFetchJobsSnapshot).toHaveBeenCalledTimes(1)
    expect(mockFetchJobFacets).toHaveBeenCalledWith('ws1', emptyFilterParams)
    const state = useJobStore.getState()
    expect(state.hasMore).toBe(true)
    expect(state.nextCursor).toBe('cursor-page-2')
    expect(state.totalJobs).toBe(900)
  })

  it('debounces a facet refresh after a job patch batch', async () => {
    vi.useFakeTimers()
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(1)

    await act(async () => {
      source.onmessage?.(
        new MessageEvent('message', {
          data: JSON.stringify({
            type: 'job_patch_batch',
            workspace_id: 'ws1',
            revision: 2,
            jobs: [makeJob({ id: 'j1', workspace_id: 'ws1' })],
            deleted_job_ids: [],
          }),
        })
      )
    })
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(2)
  })

  it('invalidates the agent workers query after the debounce tiers', async () => {
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
      await vi.advanceTimersByTimeAsync(0)
    })

    await act(async () => {
      source.onmessage?.(
        new MessageEvent('message', {
          data: JSON.stringify({
            type: 'job_updated',
            workspace_id: 'ws1',
            job_id: 'job1',
          }),
        })
      )
    })

    // 事件先进 750ms 的 job 刷新防抖（失效 workspaceStats），再进 750ms 的
    // workers invalidate 防抖。
    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })
    expect(invalidateCallsFor(invalidateSpy, 'workspaceStats')).toHaveLength(1)
    expect(invalidateCallsFor(invalidateSpy, 'agentWorkers')).toHaveLength(0)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: queryKeys.agentWorkers(),
    })
  })
  it('invalidates the exact workspace catalog on open and required resync', async () => {
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]

    await act(async () => {
      source.onopen?.()
    })
    await waitFor(() => expect(mockFetchJobsSnapshot).toHaveBeenCalled())
    expect(invalidateCallsFor(invalidateSpy, 'jobLabels')).toHaveLength(1)

    source.emitMessage({
      type: 'resync_required',
      workspace_id: 'ws1',
      latest_revision: 12,
      reason: 'test',
    })
    await waitFor(() => {
      expect(invalidateCallsFor(invalidateSpy, 'jobLabels')).toHaveLength(2)
    })
  })

  it('coalesces a catalog event burst and still refreshes facets', async () => {
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(testClient, 'invalidateQueries')
    renderEvents('ws1')
    const source = EventSourceMock.instances[0]
    await act(async () => {
      source.onopen?.()
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(1)

    await act(async () => {
      for (let revision = 1; revision <= 20; revision += 1) {
        source.emitMessage({
          type: 'job_label_catalog_changed',
          workspace_id: 'ws1',
          revision,
        })
      }
    })
    expect(invalidateCallsFor(invalidateSpy, 'jobLabels')).toHaveLength(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })
    expect(invalidateCallsFor(invalidateSpy, 'jobLabels')).toHaveLength(2)
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(2)
  })
})

describe('job label catalog events', () => {
  it('invalidates the catalog and schedules facets even when no job is associated', () => {
    const client = createTestQueryClient()
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    const scheduleJobRefresh = vi.fn()
    const loadSnapshot = vi.fn()
    const refreshStats = vi.fn()

    handleWorkspaceEvent(
      client,
      new MessageEvent('message', {
        data: JSON.stringify({
          type: 'job_label_catalog_changed',
          workspace_id: 'ws1',
          revision: 9,
        }),
      }),
      'ws1',
      false,
      scheduleJobRefresh,
      loadSnapshot,
      refreshStats
    )

    expect(invalidate).toHaveBeenCalledWith({
      queryKey: queryKeys.jobLabels('ws1'),
    })
    expect(scheduleJobRefresh).toHaveBeenCalledTimes(1)
    expect(loadSnapshot).not.toHaveBeenCalled()
    expect(useJobStore.getState().revision).not.toBe(9)
  })

  it('ignores a catalog event from another workspace', () => {
    const client = createTestQueryClient()
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    const scheduleJobRefresh = vi.fn()

    handleWorkspaceEvent(
      client,
      new MessageEvent('message', {
        data: JSON.stringify({
          type: 'job_label_catalog_changed',
          workspace_id: 'ws2',
          revision: 10,
        }),
      }),
      'ws1',
      false,
      scheduleJobRefresh,
      vi.fn(),
      vi.fn()
    )

    expect(invalidate).not.toHaveBeenCalled()
    expect(scheduleJobRefresh).not.toHaveBeenCalled()
  })
})
