import { beforeEach, describe, expect, it, vi } from 'vitest'
import { makePackageSummary } from '../../testing/releasePackageFixtures'
import type { PackageHistoryEntry } from './PackageHistoryList'
import { fetchPackageHistoryPages } from './packageHistoryReload'

function entry(id: number, createdAt: string): PackageHistoryEntry {
  return {
    summary: makePackageSummary({
      id,
      kind: 'immutable',
      created_at: createdAt,
    }),
    detail: null,
    error: null,
  }
}

function page(entries: PackageHistoryEntry[], nextCursor: string | null) {
  return { entries, nextCursor }
}

beforeEach(() => vi.clearAllMocks())

describe('package history timestamp coverage', () => {
  it('continues when a lower id has a newer sub-millisecond timestamp', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(
        page(
          [
            entry(12, '2026-11-28T00:00:00.123800Z'),
            entry(9, '2026-11-28T00:00:00.123456Z'),
          ],
          'fresh-9'
        )
      )
      .mockResolvedValueOnce(
        page([entry(10, '2026-11-28T00:00:00.123400Z')], null)
      )

    const pages = await fetchPackageHistoryPages(
      '',
      [entry(10, '2026-11-28T00:00:00.123400Z')],
      fetchPage
    )

    expect(pages).toHaveLength(2)
    expect(fetchPage).toHaveBeenCalledTimes(2)
    expect(fetchPage).toHaveBeenLastCalledWith({ cursor: 'fresh-9' })
  })

  it('stops for an older fractional timestamp even when its id is higher', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(
        page([entry(11, '2026-11-28T00:00:00.123399Z')], 'must-not-fetch')
      )

    const pages = await fetchPackageHistoryPages(
      '',
      [entry(10, '2026-11-28T00:00:00.123400Z')],
      fetchPage
    )

    expect(pages).toHaveLength(1)
    expect(fetchPage).toHaveBeenCalledOnce()
  })

  it('normalizes fraction precision and timezone offsets', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(
        page([entry(9, '2026-11-27T19:00:00.123456-05:00')], 'fresh-offset')
      )
      .mockResolvedValueOnce(
        page([entry(10, '2026-11-27T19:00:00.123400-05:00')], null)
      )

    const pages = await fetchPackageHistoryPages(
      '',
      [entry(10, '2026-11-28T00:00:00.1234Z')],
      fetchPage
    )

    expect(pages).toHaveLength(2)
    expect(fetchPage).toHaveBeenLastCalledWith({ cursor: 'fresh-offset' })
  })

  it.each([
    { id: 9, expectedPages: 1 },
    { id: 11, expectedPages: 2 },
  ])(
    'uses id $id only to break a genuinely identical UTC timestamp',
    async ({ id, expectedPages }) => {
      const fetchPage = vi
        .fn()
        .mockResolvedValueOnce(
          page([entry(id, '2026-11-27T19:00:00.1234-05:00')], 'next')
        )
        .mockResolvedValueOnce(
          page([entry(10, '2026-11-28T00:00:00.123400Z')], null)
        )

      const pages = await fetchPackageHistoryPages(
        '',
        [entry(10, '2026-11-28T00:00:00.123400Z')],
        fetchPage
      )

      expect(pages).toHaveLength(expectedPages)
    }
  )

  it('rejects an invalid page timestamp explicitly', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(page([entry(9, 'not-a-timestamp')], null))

    await expect(
      fetchPackageHistoryPages(
        '',
        [entry(10, '2026-11-28T00:00:00.123400Z')],
        fetchPage
      )
    ).rejects.toThrow(/timestamp/)
    expect(fetchPage).toHaveBeenCalledOnce()
  })

  it('rejects an invalid boundary before fetching', async () => {
    const fetchPage = vi.fn()

    await expect(
      fetchPackageHistoryPages('', [entry(10, 'invalid')], fetchPage)
    ).rejects.toThrow(/timestamp/)
    expect(fetchPage).not.toHaveBeenCalled()
  })
})
