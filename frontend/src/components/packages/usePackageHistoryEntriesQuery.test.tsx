import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { fetchWorkspacePackages } from '../../api'
import { fetchReleasePackage } from '../../api/releasePackages'
import {
  makePackageSummary,
  makeReleasePackage,
} from '../../testing/releasePackageFixtures'
import { usePackageHistoryEntriesQuery } from './usePackageHistoryEntriesQuery'

vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  fetchWorkspacePackages: vi.fn(),
}))
vi.mock('../../api/releasePackages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/releasePackages')>()),
  fetchReleasePackage: vi.fn(),
}))

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(fetchReleasePackage).mockImplementation(async (_workspaceId, id) =>
    makeReleasePackage({ id, package_id: id, name: `包 ${id}` })
  )
})

describe('usePackageHistoryEntriesQuery', () => {
  it('uses server search and appends keyset pages without duplicates', async () => {
    vi.mocked(fetchWorkspacePackages)
      .mockResolvedValueOnce({
        packages: [makePackageSummary({ id: 7 })],
        next_cursor: 'cursor-1',
      })
      .mockResolvedValueOnce({
        packages: [
          makePackageSummary({ id: 7 }),
          makePackageSummary({ id: 8 }),
        ],
        next_cursor: null,
      })
      .mockResolvedValueOnce({ packages: [], next_cursor: null })
    const { result } = renderHook(() => usePackageHistoryEntriesQuery('ws1'))

    await act(async () => await result.current.load(true))
    await act(async () => await result.current.search.loadMore())
    expect(result.current.entries.map((entry) => entry.summary.id)).toEqual([
      7, 8,
    ])
    expect(vi.mocked(fetchWorkspacePackages).mock.calls[1]).toEqual([
      'ws1',
      { cursor: 'cursor-1' },
    ])

    act(() => result.current.search.setQuery('  #0007  '))
    await waitFor(() => expect(result.current.search.activeQuery).toBe('#0007'))
    await act(async () => await result.current.load(true))
    expect(vi.mocked(fetchWorkspacePackages).mock.calls[2]).toEqual([
      'ws1',
      { q: '#0007', limit: 20 },
    ])
    expect(result.current.entries).toEqual([])
    expect(result.current.search.activeQuery).toBe('#0007')
  })

  it('resets pagination feedback when a forced reload supersedes load-more', async () => {
    let resolveMore:
      | ((value: {
          packages: ReturnType<typeof makePackageSummary>[]
          next_cursor: string | null
        }) => void)
      | undefined
    vi.mocked(fetchWorkspacePackages)
      .mockResolvedValueOnce({
        packages: [makePackageSummary({ id: 7 })],
        next_cursor: 'cursor-1',
      })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveMore = resolve
        })
      )
      .mockResolvedValueOnce({
        packages: [makePackageSummary({ id: 8, name: '强制刷新' })],
        next_cursor: null,
      })
    const { result } = renderHook(() => usePackageHistoryEntriesQuery('ws1'))
    await act(async () => await result.current.load(true))

    let more: Promise<void> | undefined
    act(() => {
      more = result.current.search.loadMore()
    })
    expect(result.current.search.loadingMore).toBe(true)
    await act(async () => await result.current.load(true))
    expect(result.current.search.loadingMore).toBe(false)
    await act(async () => {
      resolveMore?.({
        packages: [makePackageSummary({ id: 9, name: '旧分页' })],
        next_cursor: 'stale-cursor',
      })
      await more
    })
    expect(result.current.entries.map((entry) => entry.summary.id)).toEqual([8])
    expect(result.current.search.nextCursor).toBeNull()
    expect(result.current.search.loadingMore).toBe(false)
  })

  it('supports an unfiltered retry reload and resets the visible search', async () => {
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [makePackageSummary({ id: 8 })],
    })
    const { result } = renderHook(() => usePackageHistoryEntriesQuery('ws1'))

    await act(async () => await result.current.load(true, '#7'))
    expect(vi.mocked(fetchWorkspacePackages).mock.calls[0]).toEqual([
      'ws1',
      { q: '#7', limit: 20 },
    ])
    await act(async () => await result.current.load(true, ''))

    expect(vi.mocked(fetchWorkspacePackages).mock.calls[1]).toEqual(['ws1'])
    expect(result.current.search.query).toBe('')
    expect(result.current.search.activeQuery).toBe('')
    expect(result.current.entries[0].summary.id).toBe(8)
  })

  it('returns an explicit operation snapshot without letting it overwrite newer state', async () => {
    let resolveFirst:
      | ((value: { packages: ReturnType<typeof makePackageSummary>[] }) => void)
      | undefined
    vi.mocked(fetchWorkspacePackages)
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveFirst = resolve
        })
      )
      .mockResolvedValueOnce({
        packages: [makePackageSummary({ id: 8, name: '新包' })],
      })
    const { result } = renderHook(() => usePackageHistoryEntriesQuery('ws1'))

    let first: Promise<unknown> | undefined
    act(() => {
      first = result.current.load(true, '')
    })
    await act(async () => await result.current.load(true, ''))
    expect(result.current.entries[0].summary.id).toBe(8)
    await act(async () => {
      resolveFirst?.({
        packages: [makePackageSummary({ id: 7, name: '原快照' })],
      })
      await first
    })

    await expect(first).resolves.toMatchObject([
      { summary: expect.objectContaining({ id: 7 }) },
    ])
    expect(result.current.entries[0].summary.id).toBe(8)
  })

  it('ignores an older reload that finishes after the current query', async () => {
    let resolveOld:
      | ((value: { packages: ReturnType<typeof makePackageSummary>[] }) => void)
      | undefined
    vi.mocked(fetchWorkspacePackages)
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveOld = resolve
        })
      )
      .mockResolvedValueOnce({
        packages: [makePackageSummary({ id: 8, name: '新结果' })],
      })
    const { result } = renderHook(() => usePackageHistoryEntriesQuery('ws1'))

    let oldLoad: Promise<unknown> | undefined
    act(() => {
      oldLoad = result.current.load(true)
    })
    await act(async () => await result.current.load(true))
    expect(result.current.entries[0].summary.id).toBe(8)
    await act(async () => {
      resolveOld?.({
        packages: [makePackageSummary({ id: 7, name: '旧结果' })],
      })
      await oldLoad
    })
    expect(result.current.entries[0].summary.id).toBe(8)
    expect(result.current.entries[0].summary.name).toBe('新结果')
  })

  it('follows fresh cursors through multiple inserted pages and continues paging', async () => {
    const summary = (id: number) =>
      makePackageSummary({ id, kind: 'immutable', name: `包 ${id}` })
    const summaries = (from: number, to: number) =>
      Array.from({ length: from - to + 1 }, (_, index) => summary(from - index))
    let refreshing = false
    vi.mocked(fetchWorkspacePackages).mockImplementation(
      async (_workspaceId, options) => {
        const cursor = options?.cursor ?? null
        if (!refreshing) {
          if (cursor === null) {
            return { packages: summaries(20, 11), next_cursor: 'cursor-11' }
          }
          if (cursor === 'cursor-11') {
            return { packages: [summary(10)], next_cursor: 'cursor-10' }
          }
        } else {
          if (cursor === null) {
            return { packages: summaries(32, 23), next_cursor: 'fresh-23' }
          }
          if (cursor === 'fresh-23') {
            return { packages: summaries(22, 13), next_cursor: 'fresh-13' }
          }
          if (cursor === 'fresh-13') {
            return {
              packages: [summary(13), ...summaries(12, 10)],
              next_cursor: 'fresh-10',
            }
          }
          if (cursor === 'fresh-10') {
            return { packages: [summary(9)], next_cursor: null }
          }
          if (cursor === 'cursor-11') {
            return { packages: [summary(10)], next_cursor: 'cursor-10' }
          }
        }
        throw new Error(`Unexpected cursor: ${cursor}`)
      }
    )
    const { result } = renderHook(() => usePackageHistoryEntriesQuery('ws1'))
    await act(async () => await result.current.load(true))
    await act(async () => await result.current.search.loadMore())

    refreshing = true
    await act(async () => await result.current.load())

    expect(result.current.entries.map((entry) => entry.summary.id)).toEqual(
      summaries(32, 10).map((entry) => entry.id)
    )
    expect(result.current.search.nextCursor).toBe('fresh-10')
    await act(async () => await result.current.search.loadMore())
    expect(result.current.entries.map((entry) => entry.summary.id)).toEqual(
      summaries(32, 9).map((entry) => entry.id)
    )
    expect(
      vi
        .mocked(fetchWorkspacePackages)
        .mock.calls.map(([, options]) =>
          options && 'cursor' in options ? (options.cursor ?? null) : null
        )
    ).toEqual([null, 'cursor-11', null, 'fresh-23', 'fresh-13', 'fresh-10'])
  })

  it('does not let an older multi-page reload replace newer entries', async () => {
    const summary = (id: number) =>
      makePackageSummary({ id, kind: 'immutable', name: `包 ${id}` })
    const summaries = (from: number, to: number) =>
      Array.from({ length: from - to + 1 }, (_, index) => summary(from - index))
    let resolveOld:
      | ((value: {
          packages: ReturnType<typeof summary>[]
          next_cursor: string
        }) => void)
      | undefined
    let reloading = false
    let deferOld = true
    vi.mocked(fetchWorkspacePackages).mockImplementation(
      async (_workspaceId, options) => {
        const cursor = options?.cursor ?? null
        if (!reloading) {
          if (cursor === null) {
            return { packages: summaries(20, 11), next_cursor: 'cursor-11' }
          }
          if (cursor === 'cursor-11') {
            return { packages: [summary(10)], next_cursor: 'cursor-10' }
          }
        } else {
          if (cursor === null && deferOld) {
            deferOld = false
            return new Promise((resolve) => {
              resolveOld = resolve
            })
          }
          if (cursor === null) {
            return { packages: summaries(21, 12), next_cursor: 'fresh-12' }
          }
          if (cursor === 'fresh-12') {
            return {
              packages: [summary(11), summary(10)],
              next_cursor: 'fresh-10',
            }
          }
          if (cursor === 'old-refresh-13') {
            return {
              packages: summaries(12, 10),
              next_cursor: 'old-refresh-10',
            }
          }
          if (cursor === 'cursor-11') {
            return { packages: [summary(10)], next_cursor: 'cursor-10' }
          }
        }
        throw new Error(`Unexpected cursor: ${cursor}`)
      }
    )
    const { result } = renderHook(() => usePackageHistoryEntriesQuery('ws1'))
    await act(async () => await result.current.load(true))
    await act(async () => await result.current.search.loadMore())

    reloading = true
    let oldLoad: Promise<unknown> | undefined
    act(() => {
      oldLoad = result.current.load(true)
    })
    await act(async () => await result.current.load(true))
    expect(result.current.entries.map((entry) => entry.summary.id)).toEqual(
      summaries(21, 10).map((entry) => entry.id)
    )

    await act(async () => {
      resolveOld?.({
        packages: summaries(22, 13),
        next_cursor: 'old-refresh-13',
      })
      await oldLoad
    })

    await expect(oldLoad).resolves.toBeNull()
    expect(result.current.entries.map((entry) => entry.summary.id)).toEqual(
      summaries(21, 10).map((entry) => entry.id)
    )
    expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
      cursor: 'old-refresh-13',
    })
  })

  it('crosses a deleted oldest boundary without retaining stale entries', async () => {
    const summary = (id: number) =>
      makePackageSummary({ id, kind: 'immutable', name: `包 ${id}` })
    const summaries = (from: number, to: number) =>
      Array.from({ length: from - to + 1 }, (_, index) => summary(from - index))
    let refreshing = false
    vi.mocked(fetchWorkspacePackages).mockImplementation(
      async (_workspaceId, options) => {
        const cursor = options?.cursor ?? null
        if (!refreshing) {
          if (cursor === null) {
            return { packages: summaries(20, 11), next_cursor: 'cursor-11' }
          }
          if (cursor === 'cursor-11') {
            return { packages: [summary(10)], next_cursor: 'cursor-10' }
          }
        } else {
          if (cursor === null) {
            return { packages: summaries(21, 12), next_cursor: 'fresh-12' }
          }
          if (cursor === 'fresh-12') {
            return {
              packages: [summary(11), summary(9)],
              next_cursor: 'fresh-9',
            }
          }
          if (cursor === 'cursor-11') {
            return { packages: [summary(10)], next_cursor: 'cursor-10' }
          }
        }
        throw new Error(`Unexpected cursor: ${cursor}`)
      }
    )
    const { result } = renderHook(() => usePackageHistoryEntriesQuery('ws1'))
    await act(async () => await result.current.load(true))
    await act(async () => await result.current.search.loadMore())

    refreshing = true
    await act(async () => await result.current.load())

    expect(result.current.entries.map((entry) => entry.summary.id)).toEqual([
      ...summaries(21, 12).map((entry) => entry.id),
      11,
      9,
    ])
    expect(
      result.current.entries.some((entry) => entry.summary.id === 10)
    ).toBe(false)
    expect(result.current.search.nextCursor).toBe('fresh-9')
    expect(fetchWorkspacePackages).toHaveBeenCalledTimes(4)
  })

  it('stops a repeated cursor without replacing the current entries', async () => {
    const summary = (id: number) =>
      makePackageSummary({ id, kind: 'immutable', name: `包 ${id}` })
    const summaries = (from: number, to: number) =>
      Array.from({ length: from - to + 1 }, (_, index) => summary(from - index))
    let refreshing = false
    vi.mocked(fetchWorkspacePackages).mockImplementation(
      async (_workspaceId, options) => {
        const cursor = options?.cursor ?? null
        if (!refreshing) {
          if (cursor === null) {
            return { packages: summaries(20, 11), next_cursor: 'cursor-11' }
          }
          if (cursor === 'cursor-11') {
            return { packages: [summary(10)], next_cursor: 'cursor-10' }
          }
        } else {
          if (cursor === null) {
            return { packages: summaries(21, 12), next_cursor: 'repeat' }
          }
          if (cursor === 'repeat') {
            return { packages: [summary(11)], next_cursor: 'repeat' }
          }
          if (cursor === 'cursor-11') {
            return { packages: [summary(10)], next_cursor: 'cursor-10' }
          }
        }
        throw new Error(`Unexpected cursor: ${cursor}`)
      }
    )
    const { result } = renderHook(() => usePackageHistoryEntriesQuery('ws1'))
    await act(async () => await result.current.load(true))
    await act(async () => await result.current.search.loadMore())

    refreshing = true
    let reloaded: unknown
    await act(async () => {
      reloaded = await result.current.load()
    })

    expect(reloaded).toBeNull()
    expect(result.current.loadError).toEqual(
      expect.objectContaining({ message: expect.stringMatching(/cursor/) })
    )
    expect(result.current.entries.map((entry) => entry.summary.id)).toEqual(
      summaries(20, 10).map((entry) => entry.id)
    )
    expect(fetchWorkspacePackages).toHaveBeenCalledTimes(4)
  })

  it('rejects invalid timestamps without replacing current entries', async () => {
    vi.mocked(fetchWorkspacePackages)
      .mockResolvedValueOnce({
        packages: [
          makePackageSummary({
            id: 10,
            created_at: '2026-11-28T00:00:00.123400Z',
          }),
        ],
        next_cursor: 'cursor-10',
      })
      .mockResolvedValueOnce({
        packages: [makePackageSummary({ id: 9, created_at: 'invalid' })],
        next_cursor: 'next',
      })
    const { result } = renderHook(() => usePackageHistoryEntriesQuery('ws1'))
    await act(async () => await result.current.load(true))

    let reloaded: unknown
    await act(async () => {
      reloaded = await result.current.load()
    })

    expect(reloaded).toBeNull()
    expect(result.current.loadError).toEqual(
      expect.objectContaining({ message: expect.stringMatching(/timestamp/) })
    )
    expect(result.current.entries.map((entry) => entry.summary.id)).toEqual([
      10,
    ])
    expect(fetchWorkspacePackages).toHaveBeenCalledTimes(2)
  })
})
