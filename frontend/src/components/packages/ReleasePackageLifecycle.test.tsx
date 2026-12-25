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
  type ReleasePackage,
} from '../../api/releasePackages'
import { triggerDownload } from '../../lib/download'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { makeWorkspace } from '../../testing/workspaceFixtures'
import {
  makePackageSummary,
  makeReleasePackage,
  makeReleasePackageItem,
  makeReleasePackageJob,
} from '../../testing/releasePackageFixtures'
import { useAuthStore } from '../../stores/authStore'

vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  fetchWorkspacePackages: vi.fn(),
  fetchWorkspaces: vi.fn(),
  updateWorkspacePackage: vi.fn(),
  deleteWorkspacePackage: vi.fn(),
}))
vi.mock('../../api/releasePackages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/releasePackages')>()),
  fetchReleasePackage: vi.fn(),
  fetchAllReleasePackageJobs: vi.fn(),
  fetchAllReleasePackageItems: vi.fn(),
  retryReleasePackage: vi.fn(),
}))
vi.mock('../../lib/download', () => ({ triggerDownload: vi.fn() }))

const failedJob = makeReleasePackageJob({
  status: 'failed',
  reason_code: 'artifact_missing',
  message: '源 artifact 不可用',
})

function dialogElement(open: boolean) {
  return (
    <TestQueryProvider>
      <PackageHistoryDialog open={open} onClose={vi.fn()} workspaceId="ws1" />
    </TestQueryProvider>
  )
}

function renderDialog() {
  return render(dialogElement(true))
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

async function openDetail() {
  fireEvent.click(await screen.findByRole('button', { name: /发布批次/ }))
  expect(await screen.findByText('来源 Job 快照')).toBeInTheDocument()
}

function deleteButton() {
  return screen.findByRole('button', { name: '删除发布包 #7' })
}

beforeEach(() => {
  vi.clearAllMocks()
  useAuthStore.setState({
    user: { id: 'u1', username: 'editor', role: 'member' } as never,
    status: 'authenticated',
  })
  vi.mocked(fetchWorkspaces).mockResolvedValue({
    workspaces: [
      makeWorkspace({ id: 'ws1', current_user_role: 'editor' }),
      makeWorkspace({ id: 'ws2', current_user_role: 'editor' }),
    ],
  })
  vi.mocked(fetchWorkspacePackages).mockResolvedValue({
    packages: [makePackageSummary({ kind: 'immutable' })],
  })
  vi.mocked(fetchReleasePackage).mockResolvedValue(
    makeReleasePackage({ locked: 1 })
  )
  vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue([failedJob])
  vi.mocked(fetchAllReleasePackageItems).mockResolvedValue([
    makeReleasePackageItem(),
  ])
  vi.mocked(updateWorkspacePackage).mockResolvedValue({
    id: 7,
    locked: false,
  })
  vi.mocked(deleteWorkspacePackage).mockResolvedValue({ deleted: true })
  vi.mocked(triggerDownload).mockResolvedValue(undefined)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('immutable package lifecycle permissions and locking', () => {
  it.each([
    ['member', 'editor'],
    ['admin', 'viewer'],
  ])(
    'allows %s with %s workspace role to write, while locked only blocks delete',
    async (userRole, workspaceRole) => {
      useAuthStore.setState({
        user: { id: 'u1', username: 'writer', role: userRole } as never,
        status: 'authenticated',
      })
      vi.mocked(fetchWorkspaces).mockResolvedValue({
        workspaces: [
          makeWorkspace({
            id: 'ws1',
            current_user_role: workspaceRole as 'editor' | 'viewer',
          }),
          makeWorkspace({ id: 'ws2', current_user_role: 'editor' }),
        ],
      })
      renderDialog()

      expect(
        await screen.findByRole('button', { name: '解锁发布包 #7' })
      ).toBeInTheDocument()
      expect(
        screen.getByRole('button', { name: '发布包 #7 已锁定，无法删除' })
      ).toBeDisabled()
      fireEvent.click(screen.getByRole('button', { name: '下载发布包 #7' }))
      expect(
        await screen.findByText(/下载已开始；已锁定包仍可下载/)
      ).toBeInTheDocument()

      await openDetail()
      expect(
        screen.getByRole('button', { name: '重试失败 Jobs' })
      ).toBeEnabled()
      expect(
        screen.getByRole('button', { name: 'Share to Workspace' })
      ).toBeEnabled()
      expect(
        screen.getByRole('button', { name: '已锁定，无法删除' })
      ).toBeDisabled()
      expect(screen.getByText(/锁定只阻止删除/)).toBeInTheDocument()
    }
  )

  it('keeps a source viewer read-only without hiding download or Share', async () => {
    vi.mocked(fetchWorkspaces).mockResolvedValue({
      workspaces: [makeWorkspace({ id: 'ws1', current_user_role: 'viewer' })],
    })
    renderDialog()

    expect(
      await screen.findByRole('button', { name: '下载发布包 #7' })
    ).toBeEnabled()
    expect(screen.queryByRole('button', { name: '解锁发布包 #7' })).toBeNull()
    expect(screen.queryByRole('button', { name: /无法删除/ })).toBeNull()

    await openDetail()
    expect(screen.getByRole('button', { name: '下载' })).toBeEnabled()
    expect(
      screen.getByRole('button', { name: 'Share to Workspace' })
    ).toBeEnabled()
    expect(screen.queryByRole('button', { name: '重试失败 Jobs' })).toBeNull()
    expect(screen.queryByRole('button', { name: '解锁' })).toBeNull()
    expect(screen.queryByRole('button', { name: /无法删除/ })).toBeNull()
  })

  it('focuses slow lock feedback, prevents duplicates and preserves state on failure', async () => {
    vi.mocked(fetchReleasePackage).mockResolvedValue(
      makeReleasePackage({ locked: 0 })
    )
    let resolveLock:
      | ((value: { id: number; locked: boolean }) => void)
      | undefined
    vi.mocked(updateWorkspacePackage).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveLock = resolve
      })
    )
    renderDialog()

    const lock = await screen.findByRole('button', { name: '锁定发布包 #7' })
    fireEvent.click(lock)
    fireEvent.click(lock)
    const busy = await screen.findByText(/正在锁定发布包 #7/)
    expect(busy).toHaveFocus()
    expect(updateWorkspacePackage).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: '关闭' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '刷新' })).toBeDisabled()
    expect(lock).toBeDisabled()

    resolveLock?.({ id: 7, locked: true })
    const unlock = await screen.findByRole('button', { name: '解锁发布包 #7' })
    await waitFor(() => expect(unlock).toHaveFocus())
    expect(screen.getByRole('button', { name: /无法删除/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: '下载发布包 #7' })).toBeEnabled()

    vi.mocked(updateWorkspacePackage).mockRejectedValueOnce(
      new Error('offline')
    )
    fireEvent.click(unlock)
    expect(
      await screen.findByText(/解锁发布包 #7 失败：offline/)
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '解锁发布包 #7' })
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '重试' })).toHaveFocus()
    expect(screen.queryByText(/已解锁，现在可以删除/)).toBeNull()
  })
})

describe('immutable package deletion', () => {
  beforeEach(() => {
    vi.mocked(fetchReleasePackage).mockResolvedValue(
      makeReleasePackage({ locked: 0 })
    )
  })

  it('cancels with Escape and restores keyboard focus without deleting', async () => {
    renderDialog()
    fireEvent.click(await deleteButton())
    const dialog = await screen.findByRole('dialog', { name: '确认删除发布包' })
    expect(screen.getByRole('button', { name: '取消' })).toHaveFocus()
    expect(screen.getByRole('button', { name: '删除' })).not.toHaveFocus()
    expect(screen.getByText(/不会删除源 Jobs/)).toBeInTheDocument()
    expect(
      screen.getByText(/不会撤回其他 Workspace 已接收的 Share 材料/)
    ).toBeInTheDocument()

    fireEvent.keyDown(dialog, { key: 'Escape' })
    await waitFor(() => expect(dialog).not.toBeInTheDocument())
    expect(deleteWorkspacePackage).not.toHaveBeenCalled()
    await waitFor(async () => expect(await deleteButton()).toHaveFocus())
  })

  it('keeps a failed deletion visible without a success notice', async () => {
    vi.mocked(deleteWorkspacePackage).mockRejectedValueOnce(
      new Error('offline')
    )
    renderDialog()
    fireEvent.click(await deleteButton())
    fireEvent.click(await screen.findByRole('button', { name: '删除' }))

    expect(await screen.findByText(/删除失败：offline/)).toBeInTheDocument()
    expect(screen.getAllByText('发布批次').length).toBeGreaterThan(0)
    expect(screen.queryByText(/发布包 #7 已删除/)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '关闭' }))
    await waitFor(async () => expect(await deleteButton()).toHaveFocus())
  })

  it('handles an external lock race and moves focus to unlock', async () => {
    vi.mocked(deleteWorkspacePackage).mockRejectedValueOnce(
      Object.assign(new Error('Package is locked'), {
        status: 400,
        detail: 'Package is locked',
      })
    )
    renderDialog()
    fireEvent.click(await deleteButton())
    fireEvent.click(await screen.findByRole('button', { name: '删除' }))

    expect(await screen.findByText(/另一成员已先锁定此包/)).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '已锁定，无法删除' })
    ).toBeDisabled()
    expect(screen.queryByText(/发布包 #7 已删除/)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '关闭' }))
    const unlock = await screen.findByRole('button', { name: '解锁发布包 #7' })
    await waitFor(() => expect(unlock).toHaveFocus())
  })

  it('locks duplicate submits during a slow delete and removes only the package', async () => {
    let resolveDelete: ((value: { deleted: boolean }) => void) | undefined
    vi.mocked(deleteWorkspacePackage).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveDelete = resolve
      })
    )
    renderDialog()
    fireEvent.click(await deleteButton())
    const confirm = await screen.findByRole('button', { name: '删除' })
    fireEvent.click(confirm)
    fireEvent.click(confirm)

    await waitFor(() => expect(deleteWorkspacePackage).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('button', { name: '取消' })).toBeDisabled()
    expect(
      screen.getByRole('heading', { name: '确认删除发布包' })
    ).toHaveFocus()
    resolveDelete?.({ deleted: true })

    expect(await screen.findByText(/发布包 #7 已删除/)).toBeInTheDocument()
    expect(screen.getByText('暂无打包记录')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: '包历史' })).toHaveFocus()
  })

  it.each(['success', '404'] as const)(
    'ignores a late delete-close %s after parent close and reopen',
    async (outcome) => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      const building = makeReleasePackage({
        locked: 0,
        status: 'building',
        package_status: 'building',
      })
      const slowClose = deferred<ReleasePackage>()
      const closeStarted = deferred<void>()
      let removed = false
      let closePending = false
      vi.mocked(fetchWorkspacePackages).mockImplementation(async () => ({
        packages: removed ? [] : [makePackageSummary({ kind: 'immutable' })],
        next_cursor: null,
      }))
      vi.mocked(fetchReleasePackage).mockImplementation(async () => {
        if (closePending) {
          closeStarted.resolve()
          return slowClose.promise
        }
        return building
      })
      const view = renderDialog()
      await openDetail()
      fireEvent.click(screen.getByRole('button', { name: '删除' }))
      const confirmation = await screen.findByRole('dialog', {
        name: '确认删除发布包',
      })
      removed = true
      await act(async () => vi.advanceTimersByTime(2000))
      await waitFor(() =>
        expect(
          document.getElementById('package-history-title-text')
        ).toHaveTextContent('包历史')
      )

      closePending = true
      fireEvent.click(screen.getByRole('button', { name: '取消' }))
      await closeStarted.promise
      await waitFor(() => expect(confirmation).not.toBeInTheDocument())
      closePending = false
      removed = false
      view.rerender(dialogElement(false))
      view.rerender(dialogElement(true))
      expect(
        await screen.findByRole('dialog', { name: '发布包 #7' })
      ).toBeInTheDocument()
      const rename = screen.getByRole('button', { name: '重命名' })
      act(() => rename.focus())
      expect(rename).toHaveFocus()

      await act(async () => {
        if (outcome === 'success') {
          slowClose.resolve(building)
        } else {
          slowClose.reject(
            Object.assign(new Error('late 404'), { status: 404 })
          )
        }
        await slowClose.promise.catch(() => {})
      })

      expect(rename).toHaveFocus()
      expect(deleteWorkspacePackage).not.toHaveBeenCalled()
    }
  )
})
