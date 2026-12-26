import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createElement, type ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { useWorkspaceEvents } from './useWorkspaceEvents'
import { useJobLabels } from './useJobLabels'
import { createJobSummary, useJobStore } from '../stores/jobStore'
import { initialJobDataState } from '../stores/job/initialState'
import { EventSourceMock } from '../testing/eventSourceMock'
import { createTestQueryClient } from '../testing/testQueryClient'
import type { JobLabelRecord } from '../api/jobLabels'
import * as api from '../api'

const labelApiMocks = vi.hoisted(() => ({
  fetchJobLabels: vi.fn(),
  createJobLabel: vi.fn(),
}))

vi.mock('../api', () => ({
  fetchJobsSnapshot: vi.fn(),
  fetchJobFacets: vi.fn(),
}))
vi.mock('../api/jobLabels', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/jobLabels')>()
  return {
    ...actual,
    fetchJobLabels: labelApiMocks.fetchJobLabels,
    createJobLabel: labelApiMocks.createJobLabel,
  }
})

const mockFetchJobsSnapshot = vi.mocked(api.fetchJobsSnapshot)
const mockFetchJobFacets = vi.mocked(api.fetchJobFacets)

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((resolver) => {
    resolve = resolver
  })
  return { promise, resolve }
}

function facets(name: string) {
  return {
    workspace_id: 'ws1',
    total: 1,
    status_counts: {},
    version_counts: {},
    node_counts: {},
    label_counts: { [name]: 1 },
  }
}

function snapshot(revision: number) {
  return {
    workspace_id: 'ws1',
    revision,
    stats: {},
    total: 1,
    jobs: [createJobSummary({ id: 'j1', workspace_id: 'ws1' })],
    next_cursor: null,
  }
}

describe('label facets across createLabel and reconnect', () => {
  const originalEventSource = globalThis.EventSource
  let serverLabels: JobLabelRecord[] = []
  const client = createTestQueryClient()
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children)

  beforeEach(() => {
    vi.clearAllMocks()
    serverLabels = []
    labelApiMocks.fetchJobLabels.mockImplementation(() =>
      Promise.resolve({ labels: serverLabels, palette: ['teal'] })
    )
    labelApiMocks.createJobLabel.mockImplementation(
      (_workspaceId, request: { name: string; color: 'teal' }) => {
        const record: JobLabelRecord = {
          id: 'created-label',
          workspace_id: 'ws1',
          name: request.name,
          color: request.color,
          job_count: 0,
          created_at: '',
          updated_at: '',
        }
        serverLabels = [record]
        return Promise.resolve(record)
      }
    )
    EventSourceMock.reset()
    globalThis.EventSource = EventSourceMock as unknown as typeof EventSource
    useJobStore.setState({
      ...initialJobDataState,
      selectedIds: new Set(),
      jobsWorkspaceId: 'ws1',
      filterConfig: { ...initialJobDataState.filterConfig },
    })
  })

  afterEach(() => {
    globalThis.EventSource = originalEventSource
    vi.useRealTimers()
  })

  it('converges to the final debounced count after an older createLabel refresh and reconnect', async () => {
    const firstPage = deferred<ReturnType<typeof snapshot>>()
    const reconnectPage = deferred<ReturnType<typeof snapshot>>()
    const oldCreateFacets = deferred<ReturnType<typeof facets>>()
    const snapshotFacets = deferred<ReturnType<typeof facets>>()
    const finalFacets = deferred<ReturnType<typeof facets>>()
    mockFetchJobsSnapshot
      .mockReturnValueOnce(firstPage.promise)
      .mockReturnValueOnce(reconnectPage.promise)
    mockFetchJobFacets
      .mockReturnValueOnce(oldCreateFacets.promise)
      .mockReturnValueOnce(snapshotFacets.promise)
      .mockReturnValueOnce(finalFacets.promise)

    renderHook(() => useWorkspaceEvents('ws1'), { wrapper })
    useJobStore
      .getState()
      .setJobsSnapshot('ws1', 1, [
        createJobSummary({ id: 'j1', workspace_id: 'ws1' }),
      ])
    const labels = renderHook(() => useJobLabels('ws1'), { wrapper })
    await waitFor(() => expect(labels.result.current.data).toBeTruthy())
    const source = EventSourceMock.instances[0]
    await act(async () => {
      source.onopen?.()
    })
    await waitFor(() => expect(mockFetchJobsSnapshot).toHaveBeenCalledTimes(1))

    let createPromise!: Promise<JobLabelRecord>
    await act(async () => {
      createPromise = labels.result.current.createLabel({
        name: '断线新建',
        color: 'teal',
      })
      await vi.waitFor(() =>
        expect(mockFetchJobFacets).toHaveBeenCalledTimes(1)
      )
    })
    await act(async () => {
      source.emitMessage({
        type: 'job_label_catalog_changed',
        workspace_id: 'ws1',
        revision: 2,
      })
    })
    vi.useFakeTimers()
    await act(async () => {
      source.onerror?.()
      await vi.advanceTimersByTimeAsync(1100)
    })
    expect(EventSourceMock.instances).toHaveLength(2)
    const reconnected = EventSourceMock.instances[1]
    await act(async () => {
      reconnected.onopen?.()
      reconnectPage.resolve(snapshot(2))
      await Promise.resolve()
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(2)

    snapshotFacets.resolve(facets('新快照计数'))
    await act(async () => {
      await Promise.resolve()
    })
    await act(async () => {
      oldCreateFacets.resolve(facets('旧create计数'))
      await createPromise
    })
    expect(useJobStore.getState().revision).toBe(2)
    expect(useJobStore.getState().facets?.label_counts).toEqual({
      新快照计数: 1,
    })

    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(3)
    await act(async () => {
      finalFacets.resolve(facets('最终目录计数'))
      await Promise.resolve()
    })

    expect(useJobStore.getState().revision).toBe(2)
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(3)
    expect(useJobStore.getState().facets?.label_counts).toEqual({
      最终目录计数: 1,
    })
    expect(labels.result.current.data?.labels).toEqual(serverLabels)
  })
})
