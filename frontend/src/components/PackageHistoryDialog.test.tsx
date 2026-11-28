import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { PackageHistoryDialog } from './PackageHistoryDialog'
import {
  deleteWorkspacePackage,
  fetchWorkspacePackages,
  fetchWorkspaces,
} from '../api'
import {
  fetchAllReleasePackageItems,
  fetchAllReleasePackageJobs,
  fetchReleasePackage,
} from '../api/releasePackages'
import { triggerDownload } from '../lib/download'
import { TestQueryProvider } from '../testing/testQueryClient'
import { makeWorkspace } from '../testing/workspaceFixtures'
import {
  makePackageSummary,
  makeReleasePackage,
  makeReleasePackageItem,
  makeReleasePackageJob,
} from '../testing/releasePackageFixtures'
import { useAuthStore } from '../stores/authStore'

vi.mock('../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api')>()),
  deleteWorkspacePackage: vi.fn(),
  updateWorkspacePackage: vi.fn(),
  fetchWorkspacePackages: vi.fn(),
  fetchWorkspaces: vi.fn(),
}))
vi.mock('../api/releasePackages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/releasePackages')>()),
  fetchReleasePackage: vi.fn(),
  fetchAllReleasePackageJobs: vi.fn(),
  fetchAllReleasePackageItems: vi.fn(),
}))
vi.mock('../lib/download', () => ({ triggerDownload: vi.fn() }))

const WORKSPACE_ID = 'ws1'

function renderDialog(onClose = vi.fn()) {
  return render(
    <TestQueryProvider>
      <PackageHistoryDialog open onClose={onClose} workspaceId={WORKSPACE_ID} />
    </TestQueryProvider>
  )
}

function legacyPackage() {
  return makeReleasePackage({
    kind: 'legacy',
    status: 'legacy',
    package_status: null,
    shareable: false,
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  window.confirm = vi.fn(() => true)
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
  vi.mocked(fetchWorkspacePackages).mockResolvedValue({ packages: [] })
  vi.mocked(fetchReleasePackage).mockResolvedValue(makeReleasePackage())
  vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue([])
  vi.mocked(fetchAllReleasePackageItems).mockResolvedValue([])
  vi.mocked(triggerDownload).mockResolvedValue(undefined)
})

describe('PackageHistoryDialog', () => {
  it('renders empty state through the real list request', async () => {
    renderDialog()

    await waitFor(() =>
      expect(screen.getByText('暂无打包记录')).toBeInTheDocument()
    )
    expect(fetchWorkspacePackages).toHaveBeenCalledWith(WORKSPACE_ID)
    expect(fetchReleasePackage).not.toHaveBeenCalled()
  })

  it('keeps legacy metadata, download and deletion distinct', async () => {
    const summary = makePackageSummary()
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({ packages: [summary] })
    vi.mocked(fetchReleasePackage).mockResolvedValue(legacyPackage())
    vi.mocked(deleteWorkspacePackage).mockResolvedValue({ deleted: true })
    renderDialog()

    expect(await screen.findByText('发布批次')).toBeInTheDocument()
    expect(screen.getByText('Legacy 包')).toBeInTheDocument()
    expect(screen.getByText(/2 个任务/)).toBeInTheDocument()
    expect(screen.queryByText('Share to Workspace')).not.toBeInTheDocument()

    fireEvent.click(screen.getByTitle('下载'))
    await waitFor(() =>
      expect(triggerDownload).toHaveBeenCalledWith(
        '/api/workspaces/ws1/packages/legacy.zip'
      )
    )
    fireEvent.click(screen.getByTitle('删除'))
    await waitFor(() =>
      expect(deleteWorkspacePackage).toHaveBeenCalledWith(WORKSPACE_ID, 7)
    )
    expect(await screen.findByText('暂无打包记录')).toBeInTheDocument()
  })

  it('shows immutable versions, hashes, per-job failures and downloads', async () => {
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [makePackageSummary()],
    })
    vi.mocked(fetchReleasePackage).mockResolvedValue(makeReleasePackage())
    vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue([
      makeReleasePackageJob(),
      makeReleasePackageJob({
        job_id: 'job-2',
        seq: 1,
        status: 'failed',
        reason_code: 'artifact_missing',
        message: '源 artifact 不可用',
      }),
    ])
    vi.mocked(fetchAllReleasePackageItems).mockResolvedValue([
      makeReleasePackageItem(),
      makeReleasePackageItem({
        id: 'item-2',
        job_id: 'job-2',
        seq: 1,
        artifact_name: 'context.json',
        status: 'failed',
        reason_code: 'artifact_missing',
        message: '未写入发布包',
      }),
    ])
    renderDialog()

    fireEvent.click(await screen.findByText('发布批次'))
    expect(await screen.findByText('来源 Job 快照')).toBeInTheDocument()
    expect(screen.getAllByText('revision-18').length).toBeGreaterThan(0)
    expect(screen.getAllByText(/artifact_missing/).length).toBeGreaterThan(0)
    expect(screen.getByText(/源 artifact 不可用/)).toBeInTheDocument()
    expect(screen.getAllByText(/未写入发布包/).length).toBeGreaterThan(0)
    expect(screen.getByTitle('a'.repeat(64))).toBeInTheDocument()
    expect(screen.getByTitle('b'.repeat(64))).toBeInTheDocument()
    expect(screen.getByText('Share to Workspace')).toBeEnabled()

    fireEvent.click(screen.getByRole('button', { name: '下载' }))
    await waitFor(() =>
      expect(triggerDownload).toHaveBeenCalledWith(
        '/api/workspaces/ws1/packages/7/download',
        { fallbackToWindow: false }
      )
    )
    vi.mocked(triggerDownload).mockRejectedValueOnce(new Error('HTTP 409'))
    fireEvent.click(screen.getByRole('button', { name: '下载' }))
    expect(await screen.findByText('下载失败：HTTP 409')).toBeInTheDocument()
  })

  it('keeps previous rows during a slow refresh', async () => {
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [makePackageSummary()],
    })
    vi.mocked(fetchReleasePackage).mockResolvedValue(legacyPackage())
    renderDialog()
    expect(await screen.findByText('发布批次')).toBeInTheDocument()

    let resolveList: ((value: { packages: [] }) => void) | undefined
    vi.mocked(fetchWorkspacePackages).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveList = resolve
      })
    )
    fireEvent.click(screen.getByRole('button', { name: '刷新' }))

    expect(
      await screen.findByText(/慢响应期间保留当前结果/)
    ).toBeInTheDocument()
    expect(screen.getByText('发布批次')).toBeInTheDocument()
    resolveList?.({ packages: [] })
    expect(await screen.findByText('暂无打包记录')).toBeInTheDocument()
  })

  it('surfaces list and per-package detail errors', async () => {
    vi.mocked(fetchWorkspacePackages).mockRejectedValueOnce(
      new Error('offline')
    )
    const { unmount } = renderDialog()
    expect(
      await screen.findByText(/包历史加载失败：offline/)
    ).toBeInTheDocument()
    unmount()

    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [makePackageSummary()],
    })
    vi.mocked(fetchReleasePackage).mockRejectedValue(new Error('forbidden'))
    renderDialog()
    expect(
      await screen.findByText(/无法确认包类型与详情：forbidden/)
    ).toBeInTheDocument()
  })

  it('allows source viewers to download and share but not mutate legacy rows', async () => {
    vi.mocked(fetchWorkspaces).mockResolvedValue({
      workspaces: [makeWorkspace({ id: 'ws1', current_user_role: 'viewer' })],
    })
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [makePackageSummary()],
    })
    vi.mocked(fetchReleasePackage).mockResolvedValue(makeReleasePackage())
    renderDialog()

    expect(
      await screen.findByText(/来源只读成员可下载和分享/)
    ).toBeInTheDocument()
    fireEvent.click(screen.getByText('发布批次'))
    expect(await screen.findByText('Share to Workspace')).toBeEnabled()
    expect(screen.queryByTitle('删除')).not.toBeInTheDocument()
    expect(screen.queryByTitle('锁定')).not.toBeInTheDocument()
  })
})
