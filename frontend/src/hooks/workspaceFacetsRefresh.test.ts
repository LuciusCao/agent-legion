import { beforeEach, describe, expect, it, vi } from 'vitest'
import { refreshJobFacets } from './workspaceFacetsRefresh'
import { createJobSummary, useJobStore } from '../stores/jobStore'
import { initialJobDataState } from '../stores/job/initialState'
import { createTestQueryClient } from '../testing/testQueryClient'
import { loadWorkspaceJobsSnapshot } from './loadWorkspaceJobsSnapshot'
import * as api from '../api'

vi.mock('../api', () => ({
  fetchJobFacets: vi.fn(),
  fetchJobsSnapshot: vi.fn(),
}))
const mockFetchJobFacets = vi.mocked(api.fetchJobFacets)
const mockFetchJobsSnapshot = vi.mocked(api.fetchJobsSnapshot)

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((resolver) => {
    resolve = resolver
  })
  return { promise, resolve }
}

function facets(label: string) {
  return {
    workspace_id: 'ws1',
    total: 1,
    status_counts: {},
    version_counts: {},
    node_counts: {},
    label_counts: { [label]: 1 },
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

describe('refreshJobFacets', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockFetchJobFacets.mockReset()
    mockFetchJobsSnapshot.mockReset()
    useJobStore.setState({
      ...initialJobDataState,
      jobsWorkspaceId: 'ws1',
      revision: 1,
      filterConfig: { ...initialJobDataState.filterConfig },
    })
  })

  it('commits only the newest independent refresh response', async () => {
    const oldFacets = deferred<ReturnType<typeof facets>>()
    const newFacets = deferred<ReturnType<typeof facets>>()
    mockFetchJobFacets
      .mockReturnValueOnce(oldFacets.promise)
      .mockReturnValueOnce(newFacets.promise)

    const oldRefresh = refreshJobFacets('ws1', false, () => false)
    const newRefresh = refreshJobFacets('ws1', false, () => false)
    newFacets.resolve(facets('新名称'))
    await newRefresh
    oldFacets.resolve(facets('旧名称'))
    await oldRefresh

    expect(useJobStore.getState().facets?.label_counts).toEqual({ 新名称: 1 })
  })

  it('does not commit a response from before a job revision advance', async () => {
    const pending = deferred<ReturnType<typeof facets>>()
    mockFetchJobFacets.mockReturnValue(pending.promise)
    const refresh = refreshJobFacets('ws1', false, () => false)
    useJobStore.getState().applyJobPatchBatch('ws1', 4, [], [])

    pending.resolve(facets('旧名称'))
    await refresh

    expect(useJobStore.getState().facets).toBeNull()
  })

  it('publishes facets for a newer SSE snapshot after an older independent refresh commits', async () => {
    const page = deferred<ReturnType<typeof snapshot>>()
    const oldFacets = deferred<ReturnType<typeof facets>>()
    const newFacets = deferred<ReturnType<typeof facets>>()
    mockFetchJobsSnapshot.mockReturnValueOnce(page.promise)
    mockFetchJobFacets
      .mockReturnValueOnce(oldFacets.promise)
      .mockReturnValueOnce(newFacets.promise)
    const snapshotLoad = loadWorkspaceJobsSnapshot(
      createTestQueryClient(),
      'ws1',
      () => false
    )
    await vi.waitFor(() =>
      expect(mockFetchJobsSnapshot).toHaveBeenCalledTimes(1)
    )
    const independent = refreshJobFacets('ws1', false, () => false)
    oldFacets.resolve(facets('旧revision计数'))
    await independent
    expect(useJobStore.getState().facets?.label_counts).toEqual({
      旧revision计数: 1,
    })

    page.resolve(snapshot(2))
    await vi.waitFor(() => expect(mockFetchJobFacets).toHaveBeenCalledTimes(2))
    newFacets.resolve(facets('新快照计数'))
    await snapshotLoad

    expect(useJobStore.getState().revision).toBe(2)
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(2)
    expect(useJobStore.getState().facets?.label_counts).toEqual({
      新快照计数: 1,
    })
  })

  it('publishes facets for a newer refreshFirstPage snapshot after an older independent refresh commits', async () => {
    const page = deferred<ReturnType<typeof snapshot>>()
    const oldFacets = deferred<ReturnType<typeof facets>>()
    const newFacets = deferred<ReturnType<typeof facets>>()
    mockFetchJobsSnapshot.mockReturnValueOnce(page.promise)
    mockFetchJobFacets
      .mockReturnValueOnce(oldFacets.promise)
      .mockReturnValueOnce(newFacets.promise)
    const firstPage = useJobStore.getState().refreshFirstPage('ws1')
    await vi.waitFor(() =>
      expect(mockFetchJobsSnapshot).toHaveBeenCalledTimes(1)
    )
    const independent = refreshJobFacets('ws1', false, () => false)
    oldFacets.resolve(facets('旧revision计数'))
    await independent
    expect(useJobStore.getState().facets?.label_counts).toEqual({
      旧revision计数: 1,
    })

    page.resolve(snapshot(2))
    await vi.waitFor(() => expect(mockFetchJobFacets).toHaveBeenCalledTimes(2))
    newFacets.resolve(facets('新快照计数'))
    await firstPage

    expect(useJobStore.getState().revision).toBe(2)
    expect(mockFetchJobFacets).toHaveBeenCalledTimes(2)
    expect(useJobStore.getState().facets?.label_counts).toEqual({
      新快照计数: 1,
    })
  })
})
