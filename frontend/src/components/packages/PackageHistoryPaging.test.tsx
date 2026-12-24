import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { PackageHistoryDialog } from '../PackageHistoryDialog'
import { fetchWorkspacePackages, fetchWorkspaces } from '../../api'
import {
  fetchAllReleasePackageItems,
  fetchAllReleasePackageJobs,
  fetchReleasePackage,
} from '../../api/releasePackages'
import { fetchPackageShareTargets } from '../../api/packageShares'
import {
  makePackageSummary,
  makeReleasePackage,
} from '../../testing/releasePackageFixtures'
import { makeWorkspace } from '../../testing/workspaceFixtures'
import { TestQueryProvider } from '../../testing/testQueryClient'

vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  fetchWorkspacePackages: vi.fn(),
  fetchWorkspaces: vi.fn(),
}))
vi.mock('../../api/releasePackages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/releasePackages')>()),
  fetchReleasePackage: vi.fn(),
  fetchAllReleasePackageJobs: vi.fn(),
  fetchAllReleasePackageItems: vi.fn(),
}))
vi.mock('../../api/packageShares', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/packageShares')>()),
  fetchPackageShareTargets: vi.fn(),
}))

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(fetchWorkspaces).mockResolvedValue({
    workspaces: [makeWorkspace({ id: 'ws1', current_user_role: 'editor' })],
  })
  vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue([])
  vi.mocked(fetchAllReleasePackageItems).mockResolvedValue([])
  vi.mocked(fetchPackageShareTargets).mockResolvedValue({ targets: [] })
})

afterEach(() => vi.useRealTimers())

describe('package history keyset polling', () => {
  it('keeps the full-page tail selected and continues with fresh cursors after insertion', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const summary = (id: number) =>
      makePackageSummary({ id, kind: 'immutable', name: `包 #${id}` })
    const summaries = (from: number, to: number) =>
      Array.from({ length: from - to + 1 }, (_, index) => summary(from - index))
    let polling = false
    vi.mocked(fetchWorkspacePackages).mockImplementation(
      async (_workspaceId, options) => {
        const cursor = options?.cursor ?? null
        if (!polling) {
          if (cursor === null) {
            return { packages: summaries(20, 11), next_cursor: 'cursor-11' }
          }
          if (cursor === 'cursor-11') {
            return { packages: [summary(10)], next_cursor: 'cursor-10' }
          }
        } else {
          if (cursor === null) {
            return {
              packages: summaries(21, 12),
              next_cursor: 'fresh-cursor-12',
            }
          }
          if (cursor === 'fresh-cursor-12') {
            return {
              packages: [summary(12), summary(11), summary(10)],
              next_cursor: 'fresh-cursor-10',
            }
          }
          if (cursor === 'cursor-11') {
            return { packages: [summary(10)], next_cursor: 'cursor-10' }
          }
          if (cursor === 'fresh-cursor-10') {
            return { packages: [summary(9)], next_cursor: null }
          }
        }
        throw new Error(`Unexpected cursor: ${cursor}`)
      }
    )
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        const building = id === 20 && !polling
        const name = polling
          ? id === 21
            ? '新包 #21'
            : id === 11
              ? '更新页尾 #11'
              : `包 #${id}`
          : `包 #${id}`
        return makeReleasePackage({
          id,
          package_id: id,
          name,
          status: building ? 'building' : 'ready',
          package_status: building ? 'building' : 'ready',
          ...(building
            ? { package_manifest_hash: null, shareable: false }
            : {}),
        })
      }
    )
    render(
      <TestQueryProvider>
        <PackageHistoryDialog open onClose={vi.fn()} workspaceId="ws1" />
      </TestQueryProvider>
    )

    fireEvent.click(await screen.findByRole('button', { name: '加载更多' }))
    await screen.findByText('包 #10')
    fireEvent.click(screen.getByText('包 #11'))
    expect(
      await screen.findByRole('dialog', { name: '发布包 #11' })
    ).toBeInTheDocument()

    polling = true
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })

    expect(
      screen.getByRole('dialog', { name: '发布包 #11' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: '更新页尾 #11' })
    ).toBeInTheDocument()
    expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
      cursor: 'fresh-cursor-12',
    })

    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    await screen.findByText('新包 #21')
    expect(screen.getAllByText('包 #12')).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '加载更多' }))
    await screen.findByText('包 #9')
    expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
      cursor: 'fresh-cursor-10',
    })
  })

  it('preserves sub-millisecond precision when timestamps and ids are not monotonic', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const summary = (id: number, createdAt: string, name: string) =>
      makePackageSummary({ id, kind: 'immutable', created_at: createdAt, name })
    let polling = false
    vi.mocked(fetchWorkspacePackages).mockImplementation(
      async (_workspaceId, options) => {
        const cursor = options?.cursor ?? null
        if (!polling && cursor === null) {
          return {
            packages: [
              summary(10, '2026-11-28T00:00:00.123400Z', '原页尾 #10'),
            ],
            next_cursor: 'cursor-10',
          }
        }
        if (polling && cursor === null) {
          return {
            packages: [
              summary(12, '2026-11-28T00:00:00.123800Z', '新页 #12'),
              summary(9, '2026-11-28T00:00:00.123456Z', '新页 #9'),
            ],
            next_cursor: 'fresh-9',
          }
        }
        if (polling && cursor === 'fresh-9') {
          return {
            packages: [
              summary(10, '2026-11-28T00:00:00.123400Z', '更新页尾 #10'),
            ],
            next_cursor: null,
          }
        }
        throw new Error(`Unexpected cursor: ${cursor}`)
      }
    )
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        const building = id === 10 && !polling
        return makeReleasePackage({
          id,
          package_id: id,
          name:
            id === 10
              ? polling
                ? '更新页尾 #10'
                : '原页尾 #10'
              : `新页 #${id}`,
          status: building ? 'building' : 'ready',
          package_status: building ? 'building' : 'ready',
          ...(building
            ? { package_manifest_hash: null, shareable: false }
            : {}),
        })
      }
    )
    render(
      <TestQueryProvider>
        <PackageHistoryDialog open onClose={vi.fn()} workspaceId="ws1" />
      </TestQueryProvider>
    )

    fireEvent.click(await screen.findByText('原页尾 #10'))
    expect(
      await screen.findByRole('dialog', { name: '发布包 #10' })
    ).toBeInTheDocument()
    polling = true
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })

    expect(
      screen.getByRole('dialog', { name: '发布包 #10' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: '更新页尾 #10' })
    ).toBeInTheDocument()
    expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
      cursor: 'fresh-9',
    })
  })
})
