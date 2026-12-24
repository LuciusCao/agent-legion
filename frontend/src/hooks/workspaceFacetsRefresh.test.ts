import { beforeEach, describe, expect, it, vi } from 'vitest'
import { refreshJobFacets } from './workspaceFacetsRefresh'
import { useJobStore } from '../stores/jobStore'
import { initialJobDataState } from '../stores/job/initialState'
import { fetchJobFacets } from '../api'

vi.mock('../api', () => ({ fetchJobFacets: vi.fn() }))
const mockFetchJobFacets = vi.mocked(fetchJobFacets)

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

describe('refreshJobFacets', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useJobStore.setState({
      ...initialJobDataState,
      jobsWorkspaceId: 'ws1',
      revision: 3,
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
})
