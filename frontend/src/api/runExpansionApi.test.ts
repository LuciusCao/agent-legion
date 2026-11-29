import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from './core'
import {
  fetchJobInputSources,
  fetchPackageShareProvenance,
  fetchRunExpansionItems,
  fetchRunExpansionRuntime,
} from './runExpansionApi'

vi.mock('./core', () => ({ api: vi.fn() }))

const mockApi = vi.mocked(api)

describe('runExpansionApi', () => {
  beforeEach(() => mockApi.mockReset())

  it('uses numeric cursor pagination and workspace-scoped lineage endpoints', async () => {
    mockApi.mockResolvedValue({} as never)
    await fetchRunExpansionRuntime('ws target')
    await fetchRunExpansionItems('ws target', 'run/1', { cursor: 4, limit: 3 })
    await fetchJobInputSources('ws target', 'job/1')
    await fetchPackageShareProvenance('ws target', 'material/1')

    expect(mockApi.mock.calls.map(([path]) => path)).toEqual([
      '/api/workspaces/ws%20target/run-expansion',
      '/api/workspaces/ws%20target/runs/run%2F1/items?cursor=4&limit=3',
      '/api/workspaces/ws%20target/jobs/job%2F1/input-sources',
      '/api/workspaces/ws%20target/materials/material%2F1/package-share-provenance',
    ])
  })

  it('defaults the preview window without adding internal identifiers', async () => {
    mockApi.mockResolvedValue({} as never)
    await fetchRunExpansionItems('ws', 'run')
    expect(mockApi).toHaveBeenCalledWith(
      '/api/workspaces/ws/runs/run/items?cursor=0&limit=100'
    )
  })
})
