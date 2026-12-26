import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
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
import {
  confirmPackageShareTarget,
  fetchPackageShare,
  fetchPackageShareTargets,
  shareReleasePackage,
  type PackageShare,
} from '../api/packageShares'
import { triggerDownload } from '../lib/download'
import { TestQueryProvider } from '../testing/testQueryClient'
import { makeWorkspace } from '../testing/workspaceFixtures'
import {
  makePackageShare,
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
vi.mock('../api/packageShares', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/packageShares')>()),
  confirmPackageShareTarget: vi.fn(),
  fetchPackageShare: vi.fn(),
  fetchPackageShareTargets: vi.fn(),
  shareReleasePackage: vi.fn(),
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
  vi.mocked(fetchPackageShareTargets).mockResolvedValue({ targets: [] })
  vi.mocked(triggerDownload).mockResolvedValue(undefined)
  vi.mocked(confirmPackageShareTarget).mockResolvedValue({
    jobCount: 1,
    fileCount: 1,
  })
  vi.mocked(fetchPackageShare).mockImplementation(
    async (_workspaceId, packageId, shareId) => ({
      share: makePackageShare({ id: shareId, source_package_id: packageId }),
    })
  )
  vi.mocked(shareReleasePackage).mockImplementation(
    async (_workspaceId, packageId, targetWorkspaceId) => ({
      share: makePackageShare({
        source_package_id: packageId,
        target_workspace_id: targetWorkspaceId,
      }),
    })
  )
})

afterEach(() => {
  vi.useRealTimers()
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

    const row = await screen.findByRole('button', { name: /发布批次/ })
    expect(row).toHaveTextContent('1 成功 / 1 失败')
    fireEvent.click(row)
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
    expect(
      await screen.findByText(/下载发布包 #7 失败：HTTP 409/)
    ).toBeInTheDocument()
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

  it('polls building contents through terminal failure without counting pending as failed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let pkg = makeReleasePackage({
      status: 'building',
      package_status: 'building',
      package_manifest_hash: null,
      succeeded_count: 0,
      failed_count: 0,
      shareable: false,
      updated_at: '2026-11-28T00:00:00Z',
      finished_at: null,
    })
    let jobs = [
      makeReleasePackageJob({
        status: 'failed',
        reason_code: 'build_in_progress',
        message: 'Package job has not finished building',
      }),
    ]
    let items = [
      makeReleasePackageItem({
        status: 'pending',
        content_hash: '',
        artifact_version: '',
      }),
    ]
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [makePackageSummary()],
    })
    vi.mocked(fetchReleasePackage).mockImplementation(async () => pkg)
    vi.mocked(fetchAllReleasePackageJobs).mockImplementation(async () => jobs)
    vi.mocked(fetchAllReleasePackageItems).mockImplementation(async () => items)
    renderDialog()

    fireEvent.click(await screen.findByText('发布批次'))
    expect(
      await screen.findByText('1 个来源 Job 仍在创建，当前状态不是最终失败。')
    ).toBeInTheDocument()
    expect(screen.getAllByText('创建中').length).toBeGreaterThan(0)
    expect(screen.queryByText(/未能完整打包/)).not.toBeInTheDocument()
    expect(screen.getByText(/build_in_progress/)).toBeInTheDocument()

    pkg = makeReleasePackage({
      status: 'failed',
      package_status: 'failed',
      package_manifest_hash: null,
      succeeded_count: 0,
      failed_count: 1,
      shareable: false,
      updated_at: '2026-11-28T00:02:00Z',
      finished_at: '2026-11-28T00:02:00Z',
      error_message: 'Package build failed',
    })
    jobs = [
      makeReleasePackageJob({
        status: 'failed',
        reason_code: 'snapshot_write_failed',
        message: 'Package-owned raw snapshot could not be stored',
      }),
    ]
    items = [
      makeReleasePackageItem({
        status: 'failed',
        reason_code: 'snapshot_write_failed',
        message: 'Package-owned raw snapshot could not be stored',
      }),
    ]
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })

    expect(
      (await screen.findAllByText(/snapshot_write_failed/)).length
    ).toBeGreaterThan(0)
    expect(screen.queryByText(/build_in_progress/)).not.toBeInTheDocument()
    expect(
      screen.queryByText(/仍在创建，当前状态不是最终失败/)
    ).not.toBeInTheDocument()
    expect(
      vi.mocked(fetchAllReleasePackageJobs).mock.calls.length
    ).toBeGreaterThanOrEqual(2)
  })

  it('skips overlapping polls and resumes refreshing after a slow request', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const summary = makePackageSummary()
    const building = makeReleasePackage({
      status: 'building',
      package_status: 'building',
      package_manifest_hash: null,
      succeeded_count: 0,
      failed_count: 0,
      shareable: false,
      finished_at: null,
    })
    const ready = makeReleasePackage({
      status: 'ready',
      package_status: 'ready',
      failed_count: 0,
    })
    let resolveSecondList:
      | ((value: { packages: ReturnType<typeof makePackageSummary>[] }) => void)
      | undefined
    vi.mocked(fetchWorkspacePackages)
      .mockResolvedValueOnce({ packages: [summary] })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveSecondList = resolve
        })
      )
      .mockResolvedValue({ packages: [summary] })
    vi.mocked(fetchReleasePackage)
      .mockResolvedValueOnce(building)
      .mockResolvedValueOnce(building)
      .mockResolvedValue(ready)
    renderDialog()

    expect(await screen.findByText('创建中')).toBeInTheDocument()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(fetchWorkspacePackages).toHaveBeenCalledTimes(2)
    expect(
      await screen.findByText(/慢响应期间保留当前结果/)
    ).toBeInTheDocument()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000)
    })
    expect(fetchWorkspacePackages).toHaveBeenCalledTimes(2)

    await act(async () => {
      resolveSecondList?.({ packages: [summary] })
      await Promise.resolve()
    })
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '刷新' })).toBeEnabled()
    )
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })

    expect(await screen.findByText('已完成')).toBeInTheDocument()
    expect(fetchWorkspacePackages).toHaveBeenCalledTimes(3)
    expect(fetchReleasePackage).toHaveBeenCalledTimes(3)
  })

  it('derives partial building counts only after contents are loaded', async () => {
    const jobs = [
      makeReleasePackageJob({ job_id: 'success-job', seq: 0 }),
      makeReleasePackageJob({
        job_id: 'failed-job',
        seq: 1,
        status: 'failed',
        reason_code: 'snapshot_write_failed',
        message: 'Snapshot write failed',
      }),
      makeReleasePackageJob({
        job_id: 'building-job',
        seq: 2,
        status: 'failed',
        reason_code: 'build_in_progress',
        message: 'Package job has not finished building',
      }),
    ]
    let resolveJobs: ((value: typeof jobs) => void) | undefined
    let resolveItems: (
      value: ReturnType<typeof makeReleasePackageItem>[]
    ) => void = () => {}
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [makePackageSummary()],
    })
    vi.mocked(fetchReleasePackage).mockResolvedValue(
      makeReleasePackage({
        status: 'building',
        package_status: 'building',
        package_manifest_hash: null,
        succeeded_count: 0,
        failed_count: 0,
        shareable: false,
      })
    )
    vi.mocked(fetchAllReleasePackageJobs).mockReturnValue(
      new Promise((resolve) => {
        resolveJobs = resolve
      })
    )
    vi.mocked(fetchAllReleasePackageItems).mockReturnValue(
      new Promise((resolve) => {
        resolveItems = resolve
      })
    )
    renderDialog()

    const row = await screen.findByRole('button', { name: /发布批次/ })
    expect(row).toHaveTextContent('— 成功 / — 失败')
    expect(row).not.toHaveTextContent('0 成功 / 0 失败')
    fireEvent.click(row)
    expect(
      await screen.findByText('正在加载来源 Jobs 与包详情…')
    ).toBeInTheDocument()
    expect(
      screen.getByText('成功 / 失败 Jobs').nextElementSibling
    ).toHaveTextContent('— / —')

    await act(async () => {
      resolveJobs?.(jobs)
      resolveItems([])
      await Promise.resolve()
    })
    expect(await screen.findByText('成功')).toBeInTheDocument()
    expect(screen.getAllByText(/snapshot_write_failed/).length).toBeGreaterThan(
      0
    )
    expect(screen.getByText(/build_in_progress/)).toBeInTheDocument()
    expect(
      screen.getByText('成功 / 失败 Jobs').nextElementSibling
    ).toHaveTextContent('1 / 1')
    expect(
      screen.getByText('1 个来源 Job 未能完整打包；其他可用项仍保持冻结。')
    ).toBeInTheDocument()
    expect(
      screen.getByText('1 个来源 Job 仍在创建，当前状态不是最终失败。')
    ).toBeInTheDocument()
  })

  it('marks pending rows as unprocessed when a queued package is cancelled', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let pkg = makeReleasePackage({
      status: 'queued',
      package_status: 'building',
      package_manifest_hash: null,
      succeeded_count: 0,
      failed_count: 0,
      shareable: false,
      updated_at: '2026-11-28T00:00:00Z',
      finished_at: null,
    })
    const jobs = [
      makeReleasePackageJob({
        status: 'failed',
        reason_code: 'build_in_progress',
        message: 'Package job has not finished building',
      }),
    ]
    const items = [makeReleasePackageItem({ status: 'pending' })]
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [makePackageSummary()],
    })
    vi.mocked(fetchReleasePackage).mockImplementation(async () => pkg)
    vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue(jobs)
    vi.mocked(fetchAllReleasePackageItems).mockResolvedValue(items)
    renderDialog()

    fireEvent.click(await screen.findByText('发布批次'))
    expect(await screen.findByText(/build_in_progress/)).toBeInTheDocument()
    pkg = makeReleasePackage({
      status: 'cancelled',
      package_status: 'cancelled',
      package_manifest_hash: null,
      succeeded_count: 0,
      failed_count: 0,
      shareable: false,
      updated_at: '2026-11-28T00:02:00Z',
      finished_at: '2026-11-28T00:02:00Z',
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })

    expect(await screen.findAllByText('随包终止')).toHaveLength(2)
    expect(screen.getAllByText('未执行；该行没有独立失败原因。')).toHaveLength(
      2
    )
    expect(screen.queryByText(/build_in_progress/)).not.toBeInTheDocument()
    expect(screen.queryByText('创建中')).not.toBeInTheDocument()
    expect(screen.queryByText(/未能完整打包/)).not.toBeInTheDocument()
    expect(
      screen.queryByText(/个 artifact 未写入发布包/)
    ).not.toBeInTheDocument()
    expect(
      screen.getByText('成功 / 失败 Jobs').nextElementSibling
    ).toHaveTextContent('0 / 0')
  })

  it('preserves real results while operation-failed terminates pending rows', async () => {
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [makePackageSummary()],
    })
    vi.mocked(fetchReleasePackage).mockResolvedValue(
      makeReleasePackage({
        status: 'failed',
        package_status: 'failed',
        package_manifest_hash: null,
        succeeded_count: 0,
        failed_count: 0,
        shareable: false,
        error_message: 'Operation failed before all jobs completed',
        updated_at: '2026-11-28T00:02:00Z',
        finished_at: '2026-11-28T00:02:00Z',
      })
    )
    vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue([
      makeReleasePackageJob({ job_id: 'success-job', seq: 0 }),
      makeReleasePackageJob({
        job_id: 'failed-job',
        seq: 1,
        status: 'failed',
        reason_code: 'snapshot_write_failed',
        message: 'Snapshot write failed',
      }),
      makeReleasePackageJob({
        job_id: 'unprocessed-job',
        seq: 2,
        status: 'failed',
        reason_code: 'build_in_progress',
        message: 'Package job has not finished building',
      }),
    ])
    vi.mocked(fetchAllReleasePackageItems).mockResolvedValue([
      makeReleasePackageItem({ id: 'ready-item', job_id: 'success-job' }),
      makeReleasePackageItem({
        id: 'failed-item',
        job_id: 'failed-job',
        seq: 1,
        status: 'failed',
        reason_code: 'snapshot_write_failed',
        message: 'Snapshot write failed',
      }),
      makeReleasePackageItem({
        id: 'unprocessed-item',
        job_id: 'unprocessed-job',
        seq: 2,
        status: 'pending',
      }),
    ])
    renderDialog()

    const row = await screen.findByRole('button', { name: /发布批次/ })
    expect(row).toHaveTextContent('— 成功 / — 失败')
    expect(row).not.toHaveTextContent('0 成功 / 0 失败')
    fireEvent.click(row)
    expect(await screen.findByText('成功')).toBeInTheDocument()
    expect(screen.getByText('已冻结')).toBeInTheDocument()
    expect(screen.getAllByText(/snapshot_write_failed/).length).toBeGreaterThan(
      0
    )
    expect(screen.getAllByText('随包终止')).toHaveLength(2)
    expect(screen.queryByText(/build_in_progress/)).not.toBeInTheDocument()
    expect(
      screen.getByText('1 个来源 Job 未能完整打包；其他可用项仍保持冻结。')
    ).toBeInTheDocument()
    expect(screen.getByText('1 个 artifact 未写入发布包。')).toBeInTheDocument()
    expect(
      screen.queryByText(/仍在创建，当前状态不是最终失败/)
    ).not.toBeInTheDocument()
    expect(
      screen.getByText('成功 / 失败 Jobs').nextElementSibling
    ).toHaveTextContent('1 / 1')

    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    expect(
      await screen.findByRole('button', { name: /发布批次/ })
    ).toHaveTextContent('— 成功 / — 失败')
  })

  it('keeps delayed sharing mounted while polling preserves stale detail', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const ready = makeReleasePackage()
    const pending = makeReleasePackage({
      id: 8,
      package_id: 8,
      name: '构建中包',
      status: 'building',
      package_status: 'building',
      package_manifest_hash: null,
      shareable: false,
    })
    let rejectReady = false
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [
        makePackageSummary(),
        makePackageSummary({ id: 8, name: '构建中包' }),
      ],
    })
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id === ready.id) {
          if (rejectReady) throw new Error('temporary detail outage')
          return ready
        }
        return pending
      }
    )
    let resolveShare: ((value: { share: PackageShare }) => void) | undefined
    vi.mocked(shareReleasePackage).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveShare = resolve
      })
    )
    renderDialog()

    fireEvent.click(await screen.findByText('发布批次'))
    fireEvent.click(
      await screen.findByRole('button', { name: 'Share to Workspace' })
    )
    const target = await screen.findByLabelText('目标 Workspace')
    await waitFor(() => expect(target).toHaveValue('ws2'))
    rejectReady = true
    fireEvent.click(screen.getByRole('button', { name: 'Share to Workspace' }))
    expect(await screen.findByText(/不会提供假取消/)).toBeInTheDocument()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(
      screen.getByRole('dialog', { name: 'Share to Workspace' })
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '关闭' })).toBeDisabled()
    expect(
      screen.getByText(/本次包详情刷新失败，当前显示上次有效快照/)
    ).toBeInTheDocument()

    await act(async () => {
      resolveShare?.({ share: makePackageShare() })
      await Promise.resolve()
    })
    expect(await screen.findByText('分享已完成。')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '关闭' })).toBeEnabled()
  })
})
