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
  it('refreshes every loaded page and preserves selected detail during building polls', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.mocked(fetchWorkspacePackages)
      .mockResolvedValueOnce({
        packages: [
          makePackageSummary({ id: 9, kind: 'immutable', name: '构建中' }),
        ],
        next_cursor: 'page-2',
      })
      .mockResolvedValueOnce({
        packages: [
          makePackageSummary({ id: 8, kind: 'immutable', name: '旧包' }),
        ],
        next_cursor: null,
      })
      .mockResolvedValueOnce({
        packages: [
          makePackageSummary({ id: 10, kind: 'immutable', name: '新构建' }),
          makePackageSummary({ id: 9, kind: 'immutable', name: '构建中' }),
        ],
        next_cursor: 'page-2',
      })
      .mockResolvedValueOnce({
        packages: [
          makePackageSummary({ id: 9, kind: 'immutable', name: '构建中' }),
          makePackageSummary({
            id: 8,
            kind: 'immutable',
            name: '更新后的旧包',
          }),
        ],
        next_cursor: null,
      })
    let polling = false
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) =>
        id === 8
          ? makeReleasePackage({
              id: 8,
              package_id: 8,
              name: polling ? '更新后的旧包' : '旧包',
              status: 'ready',
              package_status: 'ready',
            })
          : makeReleasePackage({
              id,
              package_id: id,
              name: id === 10 ? '新构建' : '构建中',
              status: 'building',
              package_status: 'building',
              package_manifest_hash: null,
              shareable: false,
            })
    )
    render(
      <TestQueryProvider>
        <PackageHistoryDialog open onClose={vi.fn()} workspaceId="ws1" />
      </TestQueryProvider>
    )

    fireEvent.click(await screen.findByRole('button', { name: '加载更多' }))
    fireEvent.click(await screen.findByRole('button', { name: /旧包/ }))
    expect(
      await screen.findByRole('dialog', { name: '发布包 #8' })
    ).toBeInTheDocument()

    polling = true
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })

    expect(
      screen.getByRole('dialog', { name: '发布包 #8' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: '更新后的旧包' })
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('dialog', { name: '包历史' })
    ).not.toBeInTheDocument()
    expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
      cursor: 'page-2',
    })

    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    expect(
      await screen.findByRole('button', { name: /新构建/ })
    ).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /构建中/ })).toHaveLength(1)
    expect(
      screen.getByRole('button', { name: /更新后的旧包/ })
    ).toBeInTheDocument()
  })
})
