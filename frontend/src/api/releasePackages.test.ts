import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  fetchAllReleasePackageItems,
  fetchAllReleasePackageJobs,
  fetchReleasePackage,
  releasePackageDownloadUrl,
  retryReleasePackage,
} from './releasePackages'
import {
  deleteWorkspacePackage,
  updateWorkspacePackage,
} from './workspacePackages'
import {
  makeReleasePackage,
  makeReleasePackageItem,
  makeReleasePackageJob,
} from '../testing/releasePackageFixtures'

const originalFetch = global.fetch

afterEach(() => {
  global.fetch = originalFetch
  vi.restoreAllMocks()
})

function mockJson(response: unknown) {
  return vi.fn().mockResolvedValue({
    ok: true,
    status: 200,
    json: () => Promise.resolve(response),
    text: () => Promise.resolve(JSON.stringify(response)),
  } as Response)
}

describe('release package api', () => {
  it('loads the real by-ID package and download route', async () => {
    const fetchMock = mockJson(makeReleasePackage())
    global.fetch = fetchMock

    await fetchReleasePackage('ws 1', 7)

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws%201/packages/7',
      expect.objectContaining({ cache: 'no-store' })
    )
    expect(releasePackageDownloadUrl('ws 1', 7)).toBe(
      '/api/workspaces/ws%201/packages/7/download'
    )
  })

  it('collects every jobs cursor page in order', async () => {
    const first = makeReleasePackageJob({ job_id: 'job-1', seq: 0 })
    const second = makeReleasePackageJob({ job_id: 'job-2', seq: 1 })
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ jobs: [first], next_cursor: '1' }),
        text: () => Promise.resolve(''),
      } as Response)
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ jobs: [second], next_cursor: null }),
        text: () => Promise.resolve(''),
      } as Response)
    global.fetch = fetchMock

    await expect(fetchAllReleasePackageJobs('ws1', 7)).resolves.toEqual([
      first,
      second,
    ])
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/workspaces/ws1/packages/7/jobs?limit=1000',
      '/api/workspaces/ws1/packages/7/jobs?limit=1000&cursor=1',
    ])
  })

  it('collects item pages without exposing any selection API', async () => {
    const item = makeReleasePackageItem()
    const fetchMock = mockJson({ items: [item], next_cursor: null })
    global.fetch = fetchMock

    await expect(fetchAllReleasePackageItems('ws1', 7)).resolves.toEqual([item])
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws1/packages/7/items?limit=1000',
      expect.objectContaining({ cache: 'no-store' })
    )
  })

  it('reuses the real lock and delete routes without a rename payload', async () => {
    const fetchMock = mockJson({ id: 7, locked: true })
    global.fetch = fetchMock

    await updateWorkspacePackage('ws 1', 7, { locked: true })
    await deleteWorkspacePackage('ws 1', 7)

    expect(fetchMock.mock.calls[0][0]).toBe('/api/workspaces/ws%201/packages/7')
    expect(fetchMock.mock.calls[0][1]).toMatchObject({
      method: 'PATCH',
      body: JSON.stringify({ locked: true }),
    })
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).not.toHaveProperty(
      'name'
    )
    expect(fetchMock.mock.calls[1][0]).toBe('/api/workspaces/ws%201/packages/7')
    expect(fetchMock.mock.calls[1][1]).toMatchObject({ method: 'DELETE' })
  })

  it('posts only the retry idempotency key and preserves a 202 handle', async () => {
    const accepted = {
      operation: { id: 'op-1', kind: 'package', status: 'queued' },
    }
    const fetchMock = mockJson(accepted)
    global.fetch = fetchMock

    await expect(retryReleasePackage('ws 1', 7, 'retry-key')).resolves.toEqual(
      accepted
    )
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws%201/packages/7/retry',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ idempotency_key: 'retry-key' }),
      })
    )
  })
})
