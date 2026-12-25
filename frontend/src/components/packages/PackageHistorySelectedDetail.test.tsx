import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { PackageHistoryDialog } from '../PackageHistoryDialog'
import {
  deleteWorkspacePackage,
  fetchWorkspacePackages,
  fetchWorkspaces,
  updateWorkspacePackage,
} from '../../api'
import {
  fetchAllReleasePackageItems,
  fetchAllReleasePackageJobs,
  fetchReleasePackage,
  retryReleasePackage,
  type ReleasePackage,
} from '../../api/releasePackages'
import { fetchPackageShareTargets } from '../../api/packageShares'
import {
  makePackageSummary,
  makeReleasePackage,
  makeReleasePackageJob,
} from '../../testing/releasePackageFixtures'
import { makeWorkspace } from '../../testing/workspaceFixtures'
import { TestQueryProvider } from '../../testing/testQueryClient'
import {
  clearPackageCreationReceipt,
  recordPackageCreation,
} from './packageCreationReceipt'

vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  deleteWorkspacePackage: vi.fn(),
  fetchWorkspacePackages: vi.fn(),
  fetchWorkspaces: vi.fn(),
  updateWorkspacePackage: vi.fn(),
}))
vi.mock('../../api/releasePackages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/releasePackages')>()),
  fetchReleasePackage: vi.fn(),
  fetchAllReleasePackageJobs: vi.fn(),
  fetchAllReleasePackageItems: vi.fn(),
  retryReleasePackage: vi.fn(),
}))
vi.mock('../../api/packageShares', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/packageShares')>()),
  fetchPackageShareTargets: vi.fn(),
}))

function exactPackage(overrides: Partial<ReleasePackage> = {}) {
  return makeReleasePackage({
    id: 8,
    package_id: 8,
    kind: 'immutable',
    name: '精确包 #8',
    locked: 0,
    ...overrides,
  })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

function historyElement(open: boolean) {
  return (
    <TestQueryProvider>
      <PackageHistoryDialog open={open} onClose={vi.fn()} workspaceId="ws1" />
    </TestQueryProvider>
  )
}

function renderHistory() {
  return render(historyElement(true))
}

function recordReceipt(id = 8) {
  act(() => {
    recordPackageCreation(
      'ws1',
      {
        package_id: id,
        package_status: 'ready',
        download_url: null,
        succeeded_count: 1,
        failed_count: 0,
        results: [],
      },
      `精确包 #${id}`
    )
  })
}

async function openExact(id = 8) {
  recordReceipt(id)
  fireEvent.click(
    await screen.findByRole('button', { name: `查看发布包 #${id}` })
  )
  return screen.findByRole('dialog', { name: `发布包 #${id}` })
}

beforeEach(() => {
  act(() => clearPackageCreationReceipt())
  vi.clearAllMocks()
  vi.mocked(fetchWorkspaces).mockResolvedValue({
    workspaces: [makeWorkspace({ id: 'ws1', current_user_role: 'editor' })],
  })
  vi.mocked(fetchWorkspacePackages).mockResolvedValue({
    packages: [
      makePackageSummary({ id: 7, kind: 'immutable', name: '列表 #7' }),
    ],
    next_cursor: null,
  })
  vi.mocked(fetchReleasePackage).mockImplementation(async (_workspaceId, id) =>
    id === 8
      ? exactPackage()
      : makeReleasePackage({ id, package_id: id, name: '列表 #7' })
  )
  vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue([
    makeReleasePackageJob({
      status: 'failed',
      reason_code: 'artifact_missing',
    }),
  ])
  vi.mocked(fetchAllReleasePackageItems).mockResolvedValue([])
  vi.mocked(fetchPackageShareTargets).mockResolvedValue({ targets: [] })
  vi.mocked(updateWorkspacePackage).mockImplementation(
    async (_workspaceId, id, body) => ({ id, ...body })
  )
  vi.mocked(deleteWorkspacePackage).mockResolvedValue({ deleted: true })
  vi.mocked(retryReleasePackage).mockRejectedValue(new Error('retry offline'))
})

afterEach(() => {
  vi.useRealTimers()
  act(() => clearPackageCreationReceipt())
})

describe('selected exact package ownership in the real history dialog', () => {
  it('confirms, closes and retries deletion for an exact package absent from entries', async () => {
    vi.mocked(deleteWorkspacePackage).mockRejectedValueOnce(
      Object.assign(new Error('target missing'), { status: 404 })
    )
    renderHistory()
    const details = await openExact()
    const deleteButton = () => withinDetailsButton('删除', details)

    fireEvent.click(deleteButton())
    const confirmation = await screen.findByRole('dialog', {
      name: '确认删除发布包',
    })
    expect(confirmation).toHaveTextContent('不可变发布包 #8')
    fireEvent.click(screen.getByRole('button', { name: '取消' }))
    await waitFor(() => expect(confirmation).not.toBeInTheDocument())
    expect(deleteButton()).toHaveFocus()

    fireEvent.click(deleteButton())
    fireEvent.click(await screen.findByRole('button', { name: '删除' }))
    expect(await screen.findByText(/target missing/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '关闭' }))
    await waitFor(() => expect(deleteButton()).toHaveFocus())

    fireEvent.click(deleteButton())
    fireEvent.click(await screen.findByRole('button', { name: '删除' }))
    expect(await screen.findByText(/发布包 #8 已删除/)).toBeInTheDocument()
    expect(deleteWorkspacePackage).toHaveBeenCalledTimes(2)
    expect(deleteWorkspacePackage).toHaveBeenNthCalledWith(1, 'ws1', 8)
    expect(deleteWorkspacePackage).toHaveBeenNthCalledWith(2, 'ws1', 8)
  })

  it('resolves exact retry feedback and reports a missing target explicitly', async () => {
    const firstRetry =
      deferred<Awaited<ReturnType<typeof retryReleasePackage>>>()
    vi.mocked(retryReleasePackage).mockReturnValueOnce(firstRetry.promise)
    renderHistory()
    const details = await openExact()
    fireEvent.click(withinDetailsButton('重试失败 Jobs', details))
    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    await act(async () => {
      firstRetry.reject(new Error('first offline'))
    })
    expect(await screen.findByText(/重试发布包 #8 失败/)).toBeInTheDocument()

    fireEvent.click(document.getElementById('release-package-action-retry')!)
    await waitFor(() => expect(retryReleasePackage).toHaveBeenCalledTimes(2))
    expect(retryReleasePackage).toHaveBeenNthCalledWith(
      2,
      'ws1',
      8,
      expect.any(String)
    )
    expect(await screen.findByText(/retry offline/)).toBeInTheDocument()

    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id === 8)
          throw Object.assign(new Error('target missing'), { status: 404 })
        return makeReleasePackage({ id, package_id: id, name: '列表 #7' })
      }
    )
    fireEvent.click(document.getElementById('release-package-action-retry')!)

    expect(await screen.findByText(/target missing/)).toBeInTheDocument()
    expect(retryReleasePackage).toHaveBeenCalledTimes(2)
  })

  it('does not let a slow building poll overwrite a successful lock', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const slowPoll = deferred<ReleasePackage>()
    let lookups = 0
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id !== 8) return makeReleasePackage({ id, package_id: id })
        lookups += 1
        return lookups === 1
          ? exactPackage({ status: 'building', package_status: 'building' })
          : slowPoll.promise
      }
    )
    vi.mocked(updateWorkspacePackage).mockResolvedValue({ id: 8, locked: true })
    renderHistory()
    const details = await openExact()
    await act(async () => vi.advanceTimersByTime(2000))
    await waitFor(() => expect(lookups).toBe(2))

    fireEvent.click(withinDetailsButton('锁定', details))
    await waitFor(() =>
      expect(withinDetailsButton('解锁', details)).toBeInTheDocument()
    )
    await act(async () => {
      slowPoll.resolve(
        exactPackage({
          status: 'building',
          package_status: 'building',
          locked: 0,
        })
      )
    })

    await waitFor(() =>
      expect(withinDetailsButton('解锁', details)).toBeInTheDocument()
    )
  })

  it('does not let a slow building poll overwrite a successful rename', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const slowPoll = deferred<ReleasePackage>()
    let lookups = 0
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id !== 8) return makeReleasePackage({ id, package_id: id })
        lookups += 1
        return lookups === 1
          ? exactPackage({ status: 'building', package_status: 'building' })
          : slowPoll.promise
      }
    )
    vi.mocked(updateWorkspacePackage).mockResolvedValue({
      id: 8,
      name: '新名称',
    })
    renderHistory()
    const details = await openExact()
    await act(async () => vi.advanceTimersByTime(2000))
    await waitFor(() => expect(lookups).toBe(2))

    fireEvent.click(withinDetailsButton('重命名', details))
    fireEvent.change(screen.getByLabelText('发布包 #8 显示名'), {
      target: { value: '新名称' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存名称' }))
    expect(
      await screen.findByRole('heading', { name: '新名称' })
    ).toBeInTheDocument()
    await act(async () => {
      slowPoll.resolve(
        exactPackage({ status: 'building', package_status: 'building' })
      )
    })

    expect(screen.getByRole('heading', { name: '新名称' })).toBeInTheDocument()
  })

  it('keeps the latest overlapping poll response for both name and lock', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const older = deferred<ReleasePackage>()
    const newer = deferred<ReleasePackage>()
    let lookups = 0
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id !== 8) return makeReleasePackage({ id, package_id: id })
        lookups += 1
        if (lookups === 1) {
          return exactPackage({
            status: 'building',
            package_status: 'building',
            name: '旧 poll',
          })
        }
        return lookups === 2 ? older.promise : newer.promise
      }
    )
    renderHistory()
    const details = await openExact()
    await act(async () => vi.advanceTimersByTime(2000))
    await waitFor(() => expect(lookups).toBe(2))
    await act(async () => vi.advanceTimersByTime(2000))
    await waitFor(() => expect(lookups).toBe(3))

    await act(async () => {
      newer.resolve(
        exactPackage({
          status: 'building',
          package_status: 'building',
          name: '新 poll',
          locked: 1,
        })
      )
    })
    expect(
      await screen.findByRole('heading', { name: '新 poll' })
    ).toBeInTheDocument()
    expect(withinDetailsButton('解锁', details)).toBeInTheDocument()
    await act(async () => {
      older.resolve(
        exactPackage({
          status: 'building',
          package_status: 'building',
          name: '旧 poll',
          locked: 0,
        })
      )
    })

    expect(screen.getByRole('heading', { name: '新 poll' })).toBeInTheDocument()
    expect(withinDetailsButton('解锁', details)).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: '旧 poll' })).toBeNull()
  })

  it('ignores an older poll error after a newer poll succeeds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const older = deferred<ReleasePackage>()
    const newer = deferred<ReleasePackage>()
    let lookups = 0
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id !== 8) return makeReleasePackage({ id, package_id: id })
        lookups += 1
        if (lookups === 1) {
          return exactPackage({
            status: 'building',
            package_status: 'building',
            name: '旧 poll',
          })
        }
        return lookups === 2 ? older.promise : newer.promise
      }
    )
    renderHistory()
    const details = await openExact()
    await act(async () => vi.advanceTimersByTime(2000))
    await waitFor(() => expect(lookups).toBe(2))
    await act(async () => vi.advanceTimersByTime(2000))
    await waitFor(() => expect(lookups).toBe(3))

    await act(async () => {
      newer.resolve(
        exactPackage({
          status: 'building',
          package_status: 'building',
          name: '新 poll',
          locked: 1,
        })
      )
    })
    expect(
      await screen.findByRole('heading', { name: '新 poll' })
    ).toBeInTheDocument()
    await act(async () => {
      older.reject(new Error('stale poll failure'))
    })

    expect(screen.getByRole('heading', { name: '新 poll' })).toBeInTheDocument()
    expect(withinDetailsButton('解锁', details)).toBeInTheDocument()
    expect(screen.queryByText(/stale poll failure/)).toBeNull()
  })

  it('keeps polling after a failed mutation and accepts a later fresh response', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const slowPoll = deferred<ReleasePackage>()
    let lookups = 0
    let fresh = false
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id !== 8) return makeReleasePackage({ id, package_id: id })
        lookups += 1
        if (lookups === 1) {
          return exactPackage({
            status: 'building',
            package_status: 'building',
          })
        }
        if (fresh) {
          return exactPackage({
            status: 'building',
            package_status: 'building',
            locked: 1,
          })
        }
        return slowPoll.promise
      }
    )
    vi.mocked(updateWorkspacePackage).mockRejectedValue(
      new Error('lock failed')
    )
    renderHistory()
    const details = await openExact()
    await act(async () => vi.advanceTimersByTime(2000))
    await waitFor(() => expect(lookups).toBe(2))

    fireEvent.click(withinDetailsButton('锁定', details))
    expect(await screen.findByText(/lock failed/)).toBeInTheDocument()
    await act(async () => {
      slowPoll.resolve(
        exactPackage({
          status: 'building',
          package_status: 'building',
          locked: 0,
        })
      )
    })
    fresh = true
    await act(async () => vi.advanceTimersByTime(2000))

    expect(await withinDetailsButton('解锁', details)).toBeInTheDocument()
  })

  it('clears exact loading after close and reopen without publishing the old detail', async () => {
    const slowOpen = deferred<ReleasePackage>()
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id === 8) return slowOpen.promise
        return makeReleasePackage({ id, package_id: id, name: '列表 #7' })
      }
    )
    const view = renderHistory()
    recordReceipt()
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    )
    expect(
      await screen.findByText('正在按编号读取发布包 #8…')
    ).toBeInTheDocument()

    view.rerender(historyElement(false))
    view.rerender(historyElement(true))
    await act(async () => {
      slowOpen.resolve(exactPackage())
    })

    await waitFor(() =>
      expect(
        screen.queryByText('正在按编号读取发布包 #8…')
      ).not.toBeInTheDocument()
    )
    expect(screen.queryByRole('dialog', { name: '发布包 #8' })).toBeNull()
  })

  it('clears exact loading when a pending list action invalidates the response', async () => {
    const slowOpen = deferred<ReleasePackage>()
    const slowLock = deferred<{ id: number; locked: boolean }>()
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id === 8) return slowOpen.promise
        return makeReleasePackage({
          id,
          package_id: id,
          name: '列表 #7',
          locked: 0,
        })
      }
    )
    vi.mocked(updateWorkspacePackage).mockReturnValue(slowLock.promise)
    renderHistory()
    await screen.findByRole('button', { name: '锁定发布包 #7' })
    recordReceipt()
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    )
    expect(
      await screen.findByText('正在按编号读取发布包 #8…')
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '锁定发布包 #7' }))
    await waitFor(() => expect(updateWorkspacePackage).toHaveBeenCalled())
    await act(async () => {
      slowOpen.resolve(exactPackage())
    })
    await act(async () => {
      slowLock.resolve({ id: 7, locked: true })
    })

    await waitFor(() =>
      expect(
        screen.queryByText('正在按编号读取发布包 #8…')
      ).not.toBeInTheDocument()
    )
    expect(screen.queryByRole('dialog', { name: '发布包 #8' })).toBeNull()
  })

  it('restores focus to the receipt opener and to a normal list opener', async () => {
    renderHistory()
    await openExact()
    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    expect(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    ).toHaveFocus()

    const listOpen = document.getElementById('release-package-list-open-7')!
    fireEvent.click(listOpen)
    expect(
      await screen.findByRole('dialog', { name: '发布包 #7' })
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    expect(document.getElementById('release-package-list-open-7')).toHaveFocus()
  })
})

function withinDetailsButton(name: string, details: HTMLElement) {
  const button = Array.from(details.querySelectorAll('button')).find(
    (candidate) => candidate.textContent === name
  )
  if (!button) throw new Error(`Missing detail button ${name}`)
  return button
}
