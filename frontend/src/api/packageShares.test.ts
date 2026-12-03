import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  confirmPackageShareTarget,
  fetchPackageShare,
  PackageShareTargetMissingError,
  shareReleasePackage,
} from './packageShares'
import {
  makeMaterialBundleResponse,
  makePackageShare,
} from '../testing/releasePackageFixtures'

const originalFetch = global.fetch

afterEach(() => {
  global.fetch = originalFetch
  vi.useRealTimers()
  vi.restoreAllMocks()
})

function response(payload: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: () => Promise.resolve(payload),
    text: () => Promise.resolve(JSON.stringify(payload)),
  } as Response
}

describe('package share api', () => {
  it('posts target and idempotency key without a client write timeout', async () => {
    vi.useFakeTimers()
    const payload = { share: makePackageShare() }
    const fetchMock = vi.fn().mockResolvedValue(response(payload))
    global.fetch = fetchMock

    await expect(
      shareReleasePackage('ws 1', 7, 'ws/2', 'attempt-1')
    ).resolves.toEqual(payload)
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws%201/packages/7/shares',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          target_workspace_id: 'ws/2',
          idempotency_key: 'attempt-1',
        }),
      })
    )
    expect(vi.getTimerCount()).toBe(0)
  })

  it('gets a share receipt by source package and share ID', async () => {
    const payload = { share: makePackageShare() }
    const fetchMock = vi.fn().mockResolvedValue(response(payload))
    global.fetch = fetchMock

    await fetchPackageShare('ws1', 7, 'share/1')

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws1/packages/7/shares/share%2F1',
      expect.objectContaining({ cache: 'no-store' })
    )
  })

  it('confirms target inputs through the real bundle read API', async () => {
    const share = makePackageShare()
    const fetchMock = vi
      .fn()
      .mockResolvedValue(response(makeMaterialBundleResponse()))
    global.fetch = fetchMock

    await expect(confirmPackageShareTarget('ws2', share)).resolves.toEqual({
      jobCount: 1,
      fileCount: 1,
    })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws2/material-bundles/internal-bundle-id',
      expect.objectContaining({ cache: 'no-store' })
    )
  })

  it('distinguishes deleted target inputs from permission failures', async () => {
    global.fetch = vi
      .fn()
      .mockResolvedValue(response({ detail: 'missing' }, 404))
    await expect(
      confirmPackageShareTarget('ws2', makePackageShare())
    ).rejects.toBeInstanceOf(PackageShareTargetMissingError)

    global.fetch = vi
      .fn()
      .mockResolvedValue(response({ detail: 'denied' }, 403))
    const promise = confirmPackageShareTarget('ws2', makePackageShare())
    await expect(promise).rejects.not.toBeInstanceOf(
      PackageShareTargetMissingError
    )
    await expect(promise).rejects.toMatchObject({ status: 403 })
  })

  it('does not let a missing bundle hide another bundle permission error', async () => {
    const share = makePackageShare({
      bundles: [
        { id: 'missing', source_job_id: 'job-1', file_count: 1 },
        { id: 'denied', source_job_id: 'job-2', file_count: 1 },
      ],
    })
    global.fetch = vi.fn().mockImplementation((url: string) => {
      const status = url.endsWith('/missing') ? 404 : 403
      return Promise.resolve(response({ detail: 'failed' }, status))
    })

    const promise = confirmPackageShareTarget('ws2', share)
    await expect(promise).rejects.not.toBeInstanceOf(
      PackageShareTargetMissingError
    )
    await expect(promise).rejects.toMatchObject({ status: 403 })
  })
})
