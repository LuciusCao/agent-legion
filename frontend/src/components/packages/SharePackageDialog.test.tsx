import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { SharePackageDialog, shareSessionKey } from './SharePackageDialog'
import {
  confirmPackageShareTarget,
  fetchPackageShare,
  PackageShareTargetMissingError,
  shareReleasePackage,
  type PackageShare,
} from '../../api/packageShares'
import { fetchWorkspaces } from '../../api'
import {
  makeReleasePackage,
  makePackageShare,
} from '../../testing/releasePackageFixtures'
import { makeWorkspace } from '../../testing/workspaceFixtures'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { useAuthStore } from '../../stores/authStore'
import {
  completePackageShareRenewal,
  packageShareAttemptKey,
  renewPackageShareAttemptKey,
} from '../../lib/packageShareAttempts'

vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  fetchWorkspaces: vi.fn(),
}))
vi.mock('../../api/packageShares', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/packageShares')>()),
  confirmPackageShareTarget: vi.fn(),
  fetchPackageShare: vi.fn(),
  shareReleasePackage: vi.fn(),
}))

function renderDialog(
  packageId: number,
  initialReceipts: Record<string, PackageShare> = {},
  onClose = vi.fn()
) {
  function Harness() {
    const [receipts, setReceipts] = useState(initialReceipts)
    return (
      <TestQueryProvider>
        <SharePackageDialog
          workspaceId="ws1"
          package={makeReleasePackage({ id: packageId, package_id: packageId })}
          receipts={receipts}
          onReceipt={(target, share) =>
            setReceipts((current) => ({
              ...current,
              [shareSessionKey(packageId, target)]: share,
            }))
          }
          onClose={onClose}
        />
      </TestQueryProvider>
    )
  }
  return render(<Harness />)
}

beforeEach(() => {
  vi.clearAllMocks()
  window.localStorage?.clear()
  useAuthStore.setState({
    user: { id: 'u1', username: 'reader', role: 'member' } as never,
    status: 'authenticated',
  })
  vi.mocked(fetchWorkspaces).mockResolvedValue({
    workspaces: [
      makeWorkspace({ id: 'ws1', name: '来源', current_user_role: 'viewer' }),
      makeWorkspace({ id: 'ws2', name: '目标', current_user_role: 'editor' }),
      makeWorkspace({
        id: 'ws3',
        name: '只读目标',
        current_user_role: 'viewer',
      }),
    ],
  })
  vi.mocked(confirmPackageShareTarget).mockResolvedValue({
    jobCount: 1,
    fileCount: 1,
  })
  vi.mocked(fetchPackageShare).mockImplementation(
    async (_ws, packageId, id) => ({
      share: makePackageShare({ id, source_package_id: packageId }),
    })
  )
  vi.mocked(shareReleasePackage).mockImplementation(
    async (_ws, packageId, target) => ({
      share: makePackageShare({
        source_package_id: packageId,
        target_workspace_id: target,
      }),
    })
  )
})

describe('SharePackageDialog', () => {
  it('supports source-reader/target-editor and keeps a slow request non-cancellable', async () => {
    let resolveShare: ((value: { share: PackageShare }) => void) | undefined
    vi.mocked(shareReleasePackage).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveShare = resolve
      })
    )
    const onClose = vi.fn()
    renderDialog(11, {}, onClose)

    const target = await screen.findByLabelText('目标 Workspace')
    await waitFor(() => expect(target).toHaveValue('ws2'))
    expect(
      screen.queryByRole('option', { name: /只读目标/ })
    ).not.toBeInTheDocument()
    expect(screen.getByText(/来源 Workspace 为只读成员/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Share to Workspace' }))
    expect(await screen.findByText(/不会提供假取消/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '关闭' })).toBeDisabled()
    expect(target).toBeDisabled()
    fireEvent.keyDown(document.activeElement ?? document.body, {
      key: 'Escape',
    })
    expect(onClose).not.toHaveBeenCalled()

    resolveShare?.({ share: makePackageShare({ source_package_id: 11 }) })
    expect(
      await screen.findByText(/目标已接收 1 个来源 Jobs/)
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '关闭' })).toBeEnabled()
    expect(screen.queryByText(/internal-bundle-id/)).not.toBeInTheDocument()
    expect(screen.queryByText(/internal-manifest-id/)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('checkbox'))
    expect(screen.getByText('已确认目标接收输入。')).toBeInTheDocument()
  })

  it('reuses the same idempotency key for an explicit duplicate action', async () => {
    renderDialog(12)
    const target = await screen.findByLabelText('目标 Workspace')
    await waitFor(() => expect(target).toHaveValue('ws2'))
    const first = screen.getByRole('button', { name: 'Share to Workspace' })
    fireEvent.click(first)
    expect(await screen.findByText('分享已完成。')).toBeInTheDocument()
    const duplicate = await screen.findByRole('button', {
      name: '再次 Share to Workspace',
    })
    fireEvent.click(duplicate)

    expect(await screen.findByText(/本次返回同一分享/)).toBeInTheDocument()
    const calls = vi.mocked(shareReleasePackage).mock.calls
    expect(calls).toHaveLength(2)
    expect(calls[0][3]).toBe(calls[1][3])
  })

  it('requires an explicit new key after target inputs are deleted', async () => {
    const packageId = 13
    const original = makePackageShare({ source_package_id: packageId })
    const originalKey = packageShareAttemptKey('u1', 'ws1', packageId, 'ws2')
    vi.mocked(confirmPackageShareTarget).mockImplementation(
      async (_target, share) => {
        if (share.id === original.id) throw new PackageShareTargetMissingError()
        return { jobCount: 1, fileCount: 1 }
      }
    )
    vi.mocked(shareReleasePackage).mockResolvedValueOnce({
      share: makePackageShare({
        id: 'share-new',
        source_package_id: packageId,
      }),
    })
    renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: original,
    })

    expect(
      await screen.findByText(/此次分享的输入已被删除/)
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '再次 Share to Workspace' })
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '显式创建新分享' }))
    const confirm = screen.getByRole('button', { name: '确认创建新分享' })
    fireEvent.click(confirm)
    fireEvent.click(confirm)

    expect(await screen.findByText(/已创建显式新分享/)).toBeInTheDocument()
    expect(shareReleasePackage).toHaveBeenCalledTimes(1)
    const newKey = vi.mocked(shareReleasePackage).mock.calls[0][3]
    expect(newKey).not.toBe(originalKey)
    expect(packageShareAttemptKey('u1', 'ws1', packageId, 'ws2')).toBe(newKey)
  })

  it('reuses the renewed key when the first explicit new share fails', async () => {
    const packageId = 19
    const original = makePackageShare({ source_package_id: packageId })
    const originalKey = packageShareAttemptKey('u1', 'ws1', packageId, 'ws2')
    vi.mocked(confirmPackageShareTarget).mockImplementation(
      async (_target, share) => {
        if (share.id === original.id) throw new PackageShareTargetMissingError()
        return { jobCount: 1, fileCount: 1 }
      }
    )
    vi.mocked(shareReleasePackage)
      .mockRejectedValueOnce(
        Object.assign(new Error('response lost'), { status: 503 })
      )
      .mockResolvedValueOnce({
        share: makePackageShare({
          id: 'share-retry',
          source_package_id: packageId,
        }),
      })
    renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: original,
    })

    expect(
      await screen.findByText(/此次分享的输入已被删除/)
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '显式创建新分享' }))
    fireEvent.click(screen.getByRole('button', { name: '确认创建新分享' }))
    expect(await screen.findByText(/材料存储暂时不可用/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '确认创建新分享' }))
    expect(await screen.findByText(/已创建显式新分享/)).toBeInTheDocument()
    const calls = vi.mocked(shareReleasePackage).mock.calls
    expect(calls).toHaveLength(2)
    expect(calls[0][3]).toBe(calls[1][3])
    expect(calls[0][3]).not.toBe(originalKey)
  })

  it('keeps the pending renewed key after the dialog is remounted', async () => {
    const packageId = 20
    const original = makePackageShare({ source_package_id: packageId })
    const originalKey = packageShareAttemptKey('u1', 'ws1', packageId, 'ws2')
    vi.mocked(confirmPackageShareTarget).mockImplementation(
      async (_target, share) => {
        if (share.id === original.id) throw new PackageShareTargetMissingError()
        return { jobCount: 1, fileCount: 1 }
      }
    )
    vi.mocked(shareReleasePackage)
      .mockRejectedValueOnce(
        Object.assign(new Error('response lost'), { status: 503 })
      )
      .mockResolvedValueOnce({
        share: makePackageShare({
          id: 'share-after-remount',
          source_package_id: packageId,
        }),
      })
    const first = renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: original,
    })

    expect(
      await screen.findByText(/此次分享的输入已被删除/)
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '显式创建新分享' }))
    fireEvent.click(screen.getByRole('button', { name: '确认创建新分享' }))
    expect(await screen.findByText(/材料存储暂时不可用/)).toBeInTheDocument()
    const firstKey = vi.mocked(shareReleasePackage).mock.calls[0][3]
    first.unmount()

    renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: original,
    })
    expect(
      await screen.findByText(/此次分享的输入已被删除/)
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '显式创建新分享' }))
    fireEvent.click(screen.getByRole('button', { name: '确认创建新分享' }))
    expect(await screen.findByText(/已创建显式新分享/)).toBeInTheDocument()

    const calls = vi.mocked(shareReleasePackage).mock.calls
    expect(calls).toHaveLength(2)
    expect(calls[1][3]).toBe(firstKey)
    expect(firstKey).not.toBe(originalKey)
  })

  it('clears a pending renewal when an ordinary retry recovers its receipt', async () => {
    const packageId = 22
    const original = makePackageShare({ source_package_id: packageId })
    const recovered = makePackageShare({
      id: 'share-recovered-after-reload',
      source_package_id: packageId,
      generation: 2,
    })
    const next = makePackageShare({
      id: 'share-next-new-intent',
      source_package_id: packageId,
      generation: 3,
    })
    const originalKey = packageShareAttemptKey('u1', 'ws1', packageId, 'ws2')
    let recoveredDeleted = false
    vi.mocked(confirmPackageShareTarget).mockImplementation(
      async (_target, share) => {
        if (
          share.id === original.id ||
          (share.id === recovered.id && recoveredDeleted)
        ) {
          throw new PackageShareTargetMissingError()
        }
        return { jobCount: 1, fileCount: 1 }
      }
    )
    vi.mocked(shareReleasePackage)
      .mockRejectedValueOnce(
        Object.assign(new Error('response lost'), { status: 503 })
      )
      .mockResolvedValueOnce({ share: recovered })
      .mockResolvedValueOnce({ share: next })
    const first = renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: original,
    })

    expect(
      await screen.findByText(/此次分享的输入已被删除/)
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '显式创建新分享' }))
    fireEvent.click(screen.getByRole('button', { name: '确认创建新分享' }))
    expect(await screen.findByText(/材料存储暂时不可用/)).toBeInTheDocument()
    const renewedKey = vi.mocked(shareReleasePackage).mock.calls[0][3]
    expect(renewedKey).not.toBe(originalKey)
    first.unmount()

    renderDialog(packageId)
    const target = await screen.findByLabelText('目标 Workspace')
    await waitFor(() => expect(target).toHaveValue('ws2'))
    fireEvent.click(screen.getByRole('button', { name: 'Share to Workspace' }))
    expect(await screen.findByText('分享已完成。')).toBeInTheDocument()
    expect(
      await screen.findByText(/目标已接收 1 个来源 Jobs/)
    ).toBeInTheDocument()
    expect(vi.mocked(shareReleasePackage).mock.calls[1][3]).toBe(renewedKey)

    recoveredDeleted = true
    fireEvent.click(screen.getByRole('button', { name: '重新检查接收状态' }))
    expect(
      await screen.findByText(/此次分享的输入已被删除/)
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '显式创建新分享' }))
    fireEvent.click(screen.getByRole('button', { name: '确认创建新分享' }))
    expect(await screen.findByText(/已创建显式新分享/)).toBeInTheDocument()

    const calls = vi.mocked(shareReleasePackage).mock.calls
    expect(calls).toHaveLength(3)
    expect(calls[2][3]).not.toBe(renewedKey)
  })

  it('replaces a stale failed query with a newer same-id ready receipt', async () => {
    const packageId = 21
    const copying = makePackageShare({
      id: 'share-retry',
      source_package_id: packageId,
      status: 'copying',
      generation: 1,
      finished_at: null,
    })
    const failed = makePackageShare({
      ...copying,
      status: 'failed',
      error_code: 'copy_failed',
      error_message: 'previous copy failed',
    })
    const ready = makePackageShare({
      ...copying,
      status: 'ready',
      generation: 2,
      updated_at: '2026-11-28T00:03:00Z',
    })
    vi.mocked(fetchPackageShare).mockResolvedValueOnce({ share: failed })
    vi.mocked(shareReleasePackage).mockResolvedValueOnce({ share: ready })
    renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: copying,
    })

    expect(await screen.findByText('分享失败')).toBeInTheDocument()
    expect(screen.getByText('previous copy failed')).toBeInTheDocument()
    fireEvent.click(
      screen.getByRole('button', { name: '再次 Share to Workspace' })
    )

    expect(await screen.findByText('已分享')).toBeInTheDocument()
    expect(screen.queryByText('分享失败')).not.toBeInTheDocument()
    expect(screen.queryByText('previous copy failed')).not.toBeInTheDocument()
    expect(screen.getByText(/代次/)).toHaveTextContent('代次 2')
    expect(
      await screen.findByText(/目标已接收 1 个来源 Jobs/)
    ).toBeInTheDocument()
    expect(confirmPackageShareTarget).toHaveBeenCalledWith(
      'ws2',
      expect.objectContaining({
        id: 'share-retry',
        status: 'ready',
        generation: 2,
      }),
      expect.anything()
    )
  })

  it('cancels an older in-flight GET before publishing a newer ready receipt', async () => {
    const packageId = 23
    const copying = makePackageShare({
      id: 'share-deferred',
      source_package_id: packageId,
      status: 'copying',
      generation: 1,
      finished_at: null,
    })
    const failed = makePackageShare({
      ...copying,
      status: 'failed',
      error_code: 'copy_failed',
      error_message: 'stale failure',
    })
    const ready = makePackageShare({
      ...copying,
      status: 'ready',
      generation: 2,
      updated_at: '2026-11-28T00:03:00Z',
    })
    let resolveOldGet: ((value: { share: PackageShare }) => void) | undefined
    vi.mocked(fetchPackageShare).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveOldGet = resolve
      })
    )
    vi.mocked(shareReleasePackage).mockResolvedValueOnce({ share: ready })
    renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: copying,
    })

    await waitFor(() => expect(fetchPackageShare).toHaveBeenCalledTimes(1))
    fireEvent.click(
      screen.getByRole('button', { name: '再次 Share to Workspace' })
    )
    expect(await screen.findByText('已分享')).toBeInTheDocument()
    expect(
      await screen.findByText(/目标已接收 1 个来源 Jobs/)
    ).toBeInTheDocument()
    expect(confirmPackageShareTarget).toHaveBeenCalledWith(
      'ws2',
      expect.objectContaining({ id: 'share-deferred', generation: 2 }),
      expect.anything()
    )

    await act(async () => {
      resolveOldGet?.({ share: failed })
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(screen.getByText('已分享')).toBeInTheDocument()
    expect(screen.getByText(/代次/)).toHaveTextContent('代次 2')
    expect(screen.queryByText('stale failure')).not.toBeInTheDocument()
  })

  it('keeps a 200 copying receipt neutral and completes after polling ready', async () => {
    const packageId = 24
    const original = makePackageShare({ source_package_id: packageId })
    const copying = makePackageShare({
      id: 'share-copying-then-ready',
      source_package_id: packageId,
      status: 'copying',
      generation: 2,
      finished_at: null,
    })
    const ready = makePackageShare({
      ...copying,
      status: 'ready',
      updated_at: '2026-11-28T00:03:00Z',
    })
    vi.mocked(confirmPackageShareTarget).mockImplementation(
      async (_target, share) => {
        if (share.id === original.id) throw new PackageShareTargetMissingError()
        return { jobCount: 1, fileCount: 1 }
      }
    )
    let resolvePolledReady:
      | ((value: { share: PackageShare }) => void)
      | undefined
    vi.mocked(fetchPackageShare)
      .mockResolvedValueOnce({ share: original })
      .mockResolvedValueOnce({ share: copying })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolvePolledReady = resolve
        })
      )
    vi.mocked(shareReleasePackage).mockResolvedValueOnce({ share: copying })
    renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: original,
    })

    expect(
      await screen.findByText(/此次分享的输入已被删除/)
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '显式创建新分享' }))
    fireEvent.click(screen.getByRole('button', { name: '确认创建新分享' }))
    expect(await screen.findByText('分享中')).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '关闭' })).toBeEnabled()
    )
    expect(
      screen.queryByText('已创建显式新分享，目标 Workspace 已重新接收输入。')
    ).not.toBeInTheDocument()
    await waitFor(() => expect(fetchPackageShare).toHaveBeenCalledTimes(3), {
      timeout: 4000,
    })
    await act(async () => {
      resolvePolledReady?.({ share: ready })
      await Promise.resolve()
    })

    expect(
      await screen.findByText(
        '已创建显式新分享，目标 Workspace 已重新接收输入。'
      )
    ).toBeInTheDocument()
    expect(
      await screen.findByText(/目标已接收 1 个来源 Jobs/)
    ).toBeInTheDocument()
    const firstKey = vi.mocked(shareReleasePackage).mock.calls[0][3]
    const nextKey = renewPackageShareAttemptKey('u1', 'ws1', packageId, 'ws2')
    expect(nextKey).not.toBe(firstKey)
    completePackageShareRenewal('u1', 'ws1', packageId, 'ws2')
  })

  it('does not report success or clear pending for a 200 failed receipt', async () => {
    const packageId = 25
    const original = makePackageShare({ source_package_id: packageId })
    const failed = makePackageShare({
      id: 'share-http-200-failed',
      source_package_id: packageId,
      status: 'failed',
      generation: 2,
      error_code: 'copy_failed',
      error_message: 'copy failed',
    })
    vi.mocked(confirmPackageShareTarget).mockImplementation(
      async (_target, share) => {
        if (share.id === original.id) throw new PackageShareTargetMissingError()
        return { jobCount: 1, fileCount: 1 }
      }
    )
    vi.mocked(fetchPackageShare).mockImplementation(
      async (_ws, packageId, id) => ({
        share:
          id === failed.id
            ? failed
            : makePackageShare({ id, source_package_id: packageId }),
      })
    )
    vi.mocked(shareReleasePackage).mockResolvedValueOnce({ share: failed })
    renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: original,
    })

    expect(
      await screen.findByText(/此次分享的输入已被删除/)
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '显式创建新分享' }))
    fireEvent.click(screen.getByRole('button', { name: '确认创建新分享' }))
    expect(await screen.findByText('分享失败')).toBeInTheDocument()
    expect(await screen.findByText('copy failed')).toBeInTheDocument()
    expect(
      screen.queryByText('已创建显式新分享，目标 Workspace 已重新接收输入。')
    ).not.toBeInTheDocument()
    expect(screen.queryByText('分享已完成。')).not.toBeInTheDocument()

    const firstKey = vi.mocked(shareReleasePackage).mock.calls[0][3]
    expect(renewPackageShareAttemptKey('u1', 'ws1', packageId, 'ws2')).toBe(
      firstKey
    )
    completePackageShareRenewal('u1', 'ws1', packageId, 'ws2')
  })

  it('resumes a pending copying receipt after a remount before polled ready', async () => {
    const packageId = 27
    const pendingKey = renewPackageShareAttemptKey(
      'u1',
      'ws1',
      packageId,
      'ws2'
    )
    const copying = makePackageShare({
      id: 'share-remount-copying',
      source_package_id: packageId,
      status: 'copying',
      generation: 2,
      finished_at: null,
    })
    const ready = makePackageShare({ ...copying, status: 'ready' })
    let resolveReady: ((value: { share: PackageShare }) => void) | undefined
    vi.mocked(fetchPackageShare)
      .mockResolvedValueOnce({ share: copying })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveReady = resolve
        })
      )
    renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: copying,
    })

    expect(await screen.findByText('分享中')).toBeInTheDocument()
    expect(
      screen.queryByText('已创建显式新分享，目标 Workspace 已重新接收输入。')
    ).not.toBeInTheDocument()
    await waitFor(() => expect(fetchPackageShare).toHaveBeenCalledTimes(2), {
      timeout: 4000,
    })
    await act(async () => {
      resolveReady?.({ share: ready })
      await Promise.resolve()
    })

    expect(
      await screen.findByText(
        '已创建显式新分享，目标 Workspace 已重新接收输入。'
      )
    ).toBeInTheDocument()
    expect(renewPackageShareAttemptKey('u1', 'ws1', packageId, 'ws2')).not.toBe(
      pendingKey
    )
    completePackageShareRenewal('u1', 'ws1', packageId, 'ws2')
  })

  it('shows target-write and storage errors without claiming deletion', async () => {
    vi.mocked(shareReleasePackage).mockRejectedValueOnce(
      Object.assign(new Error('denied'), { status: 403 })
    )
    const { unmount } = renderDialog(14)
    const firstTarget = await screen.findByLabelText('目标 Workspace')
    await waitFor(() => expect(firstTarget).toHaveValue('ws2'))
    fireEvent.click(screen.getByRole('button', { name: 'Share to Workspace' }))
    expect(
      await screen.findByText(/目标 Workspace 需要编辑权限/)
    ).toBeInTheDocument()
    expect(screen.queryByText(/输入已被删除/)).not.toBeInTheDocument()
    unmount()

    vi.mocked(shareReleasePackage).mockRejectedValueOnce(
      Object.assign(new Error('storage offline'), { status: 503 })
    )
    renderDialog(15)
    const secondTarget = await screen.findByLabelText('目标 Workspace')
    await waitFor(() => expect(secondTarget).toHaveValue('ws2'))
    fireEvent.click(screen.getByRole('button', { name: 'Share to Workspace' }))
    expect(await screen.findByText(/材料存储暂时不可用/)).toBeInTheDocument()
  })

  it('invalidates stale target confirmation after a ready-to-404 refetch', async () => {
    const packageId = 26
    const original = makePackageShare({ source_package_id: packageId })
    vi.mocked(confirmPackageShareTarget)
      .mockResolvedValueOnce({ jobCount: 1, fileCount: 1 })
      .mockRejectedValueOnce(new PackageShareTargetMissingError())
      .mockResolvedValueOnce({ jobCount: 1, fileCount: 1 })
    renderDialog(packageId, {
      [shareSessionKey(packageId, 'ws2')]: original,
    })

    expect(
      await screen.findByText(/目标已接收 1 个来源 Jobs/)
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox'))
    expect(screen.getByText('已确认目标接收输入。')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新检查接收状态' }))

    expect(
      await screen.findByText(/此次分享的输入已被删除/)
    ).toBeInTheDocument()
    expect(
      screen.queryByText(/目标已接收 1 个来源 Jobs/)
    ).not.toBeInTheDocument()
    expect(screen.queryByText('已确认目标接收输入。')).not.toBeInTheDocument()
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '显式创建新分享' })
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '重新检查接收状态' }))
    expect(
      await screen.findByText(/目标已接收 1 个来源 Jobs/)
    ).toBeInTheDocument()
    expect(screen.getByRole('checkbox')).not.toBeChecked()
    expect(screen.queryByText('已确认目标接收输入。')).not.toBeInTheDocument()
  })

  it('keeps receipt visible while target confirmation is slow', async () => {
    const original = makePackageShare({ source_package_id: 16 })
    vi.mocked(confirmPackageShareTarget).mockReturnValue(new Promise(() => {}))
    renderDialog(16, {
      [shareSessionKey(16, 'ws2')]: original,
    })
    expect(
      await screen.findByText(/正在确认目标 Workspace 已接收输入/)
    ).toBeInTheDocument()
    expect(screen.getByText('Share ID share-1')).toBeInTheDocument()
  })

  it('shows an explicit stale-receipt warning when share refresh fails', async () => {
    vi.mocked(fetchPackageShare).mockRejectedValue(
      Object.assign(new Error('source denied'), { status: 403 })
    )
    renderDialog(18, {
      [shareSessionKey(18, 'ws2')]: makePackageShare({ source_package_id: 18 }),
    })

    expect(await screen.findByText(/分享状态刷新失败/)).toBeInTheDocument()
    expect(screen.getByText('Share ID share-1')).toBeInTheDocument()
  })

  it('does not misreport target permission failures as deleted inputs', async () => {
    vi.mocked(confirmPackageShareTarget).mockRejectedValue(
      Object.assign(new Error('denied'), { status: 403 })
    )
    renderDialog(17, {
      [shareSessionKey(17, 'ws2')]: makePackageShare({ source_package_id: 17 }),
    })
    await waitFor(() =>
      expect(confirmPackageShareTarget).toHaveBeenCalledTimes(1)
    )
    expect(await screen.findByText(/无法确认目标接收状态/)).toBeInTheDocument()
    expect(screen.queryByText(/输入已被删除/)).not.toBeInTheDocument()
  })
})
