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
})
