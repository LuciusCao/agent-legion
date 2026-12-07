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
  initialReceipts: Record<string, PackageShare>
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
          onClose={vi.fn()}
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
      makeWorkspace({ id: 'ws1', current_user_role: 'viewer' }),
      makeWorkspace({ id: 'ws2', current_user_role: 'editor' }),
    ],
  })
})

describe('SharePackageDialog retry completion', () => {
  it('preserves pending through a rejected retry and rotates after ready to 404', async () => {
    const packageId = 40
    const original = makePackageShare({
      id: 'share-r7-original',
      source_package_id: packageId,
    })
    const copying = makePackageShare({
      id: 'share-r7-renewed',
      source_package_id: packageId,
      status: 'copying',
      generation: 2,
      finished_at: null,
    })
    const ready = makePackageShare({ ...copying, status: 'ready' })
    const recreated = makePackageShare({
      id: 'share-r7-recreated',
      source_package_id: packageId,
    })
    let recoveredDeleted = false
    vi.mocked(confirmPackageShareTarget).mockImplementation(
      async (_target, share) => {
        if (
          share.id === original.id ||
          (share.id === ready.id && recoveredDeleted)
        ) {
          throw new PackageShareTargetMissingError()
        }
        return { jobCount: 1, fileCount: 1 }
      }
    )
    let resolveReady: ((value: { share: PackageShare }) => void) | undefined
    vi.mocked(fetchPackageShare)
      .mockResolvedValueOnce({ share: original })
      .mockResolvedValueOnce({ share: copying })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveReady = resolve
        })
      )
      .mockImplementation(async (_ws, packageId, id) => ({
        share:
          id === recreated.id
            ? recreated
            : makePackageShare({ id, source_package_id: packageId }),
      }))
    vi.mocked(shareReleasePackage)
      .mockResolvedValueOnce({ share: copying })
      .mockRejectedValueOnce(
        Object.assign(new Error('response lost'), { status: 503 })
      )
      .mockResolvedValueOnce({ share: recreated })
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

    fireEvent.click(
      screen.getByRole('button', { name: '再次 Share to Workspace' })
    )
    expect(await screen.findByText(/材料存储暂时不可用/)).toBeInTheDocument()
    await waitFor(() => expect(fetchPackageShare).toHaveBeenCalledTimes(3), {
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
    expect(
      await screen.findByText(/目标已接收 1 个来源 Jobs/)
    ).toBeInTheDocument()
    const calls = vi.mocked(shareReleasePackage).mock.calls
    expect(calls[1][3]).toBe(calls[0][3])

    recoveredDeleted = true
    fireEvent.click(screen.getByRole('button', { name: '重新检查接收状态' }))
    expect(
      await screen.findByText(/此次分享的输入已被删除/)
    ).toBeInTheDocument()
    expect(screen.queryByText(/目标已接收/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '显式创建新分享' }))
    fireEvent.click(screen.getByRole('button', { name: '确认创建新分享' }))
    expect(
      await screen.findByText('Share ID share-r7-recreated')
    ).toBeInTheDocument()

    expect(calls).toHaveLength(3)
    expect(calls[2][3]).not.toBe(calls[0][3])
  })
})
