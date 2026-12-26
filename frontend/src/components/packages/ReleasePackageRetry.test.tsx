import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { PackageHistoryDialog } from '../PackageHistoryDialog'
import { fetchWorkspacePackages, fetchWorkspaces } from '../../api'
import {
  fetchAllReleasePackageItems,
  fetchAllReleasePackageJobs,
  fetchReleasePackage,
  retryReleasePackage,
} from '../../api/releasePackages'
import { fetchPackageShareTargets } from '../../api/packageShares'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { makeWorkspace } from '../../testing/workspaceFixtures'
import {
  makePackageSummary,
  makeReleasePackage,
  makeReleasePackageJob,
} from '../../testing/releasePackageFixtures'
import { useAuthStore } from '../../stores/authStore'
import { useTaskCenterStore } from '../../stores/taskCenterStore'

vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  fetchWorkspacePackages: vi.fn(),
  fetchWorkspaces: vi.fn(),
}))
vi.mock('../../api/packageShares', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/packageShares')>()),
  fetchPackageShareTargets: vi.fn(),
}))
vi.mock('../../api/releasePackages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/releasePackages')>()),
  fetchReleasePackage: vi.fn(),
  fetchAllReleasePackageJobs: vi.fn(),
  fetchAllReleasePackageItems: vi.fn(),
  retryReleasePackage: vi.fn(),
}))

const source = makeReleasePackage({ locked: 1 })
const sourceSummary = makePackageSummary({ kind: 'immutable', locked: 1 })
const retried = makeReleasePackage({
  id: 8,
  package_id: 8,
  name: '重试包',
  status: 'building',
  package_status: 'building',
  package_manifest_hash: null,
  succeeded_count: 0,
  shareable: false,
  locked: 0,
  retry_of_package_id: 7,
})
const retriedSummary = makePackageSummary({
  id: 8,
  kind: 'immutable',
  name: '重试包',
})
const retryResult = {
  package_id: 8,
  package_status: 'building',
  succeeded_count: 0,
  failed_count: 1,
  results: [{ job_id: 'job-1', status: 'failed' as const }],
}

function renderDialog() {
  return render(
    <TestQueryProvider>
      <PackageHistoryDialog open onClose={vi.fn()} workspaceId="ws1" />
    </TestQueryProvider>
  )
}

async function openSourceDetail() {
  fireEvent.click(await screen.findByRole('button', { name: /发布批次/ }))
  expect(await screen.findByText('来源 Job 快照')).toBeInTheDocument()
}

function includeRetriedPackage() {
  vi.mocked(fetchWorkspacePackages).mockResolvedValue({
    packages: [retriedSummary, sourceSummary],
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  useAuthStore.setState({
    user: { id: 'u1', username: 'editor', role: 'member' } as never,
    status: 'authenticated',
  })
  useTaskCenterStore.setState({ acceptedNotice: null })
  vi.mocked(fetchWorkspaces).mockResolvedValue({
    workspaces: [makeWorkspace({ id: 'ws1', current_user_role: 'editor' })],
  })
  vi.mocked(fetchWorkspacePackages).mockResolvedValue({
    packages: [sourceSummary],
  })
  vi.mocked(fetchReleasePackage).mockImplementation(async (_workspaceId, id) =>
    id === 8 ? retried : source
  )
  vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue([
    makeReleasePackageJob({
      status: 'failed',
      reason_code: 'artifact_missing',
      message: '源 artifact 不可用',
    }),
  ])
  vi.mocked(fetchAllReleasePackageItems).mockResolvedValue([])
  vi.mocked(fetchPackageShareTargets).mockResolvedValue({ targets: [] })
  vi.mocked(retryReleasePackage).mockResolvedValue(retryResult)
})

describe('immutable package retry', () => {
  it('preserves the list intent when a slow retry completes after going back', async () => {
    let resolveRetry: ((value: typeof retryResult) => void) | undefined
    vi.mocked(retryReleasePackage).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveRetry = resolve
      })
    )
    renderDialog()
    await openSourceDetail()
    fireEvent.click(screen.getByRole('button', { name: '重试失败 Jobs' }))
    expect(await screen.findByText(/正在根据发布包 #7/)).toHaveFocus()

    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    expect(screen.getByRole('dialog', { name: '包历史' })).toBeInTheDocument()
    expect(await screen.findByText(/正在根据发布包 #7/)).toHaveFocus()
    includeRetriedPackage()
    resolveRetry?.(retryResult)

    expect(
      await screen.findByText(/已创建发布包 #8（重试自 #7）/)
    ).toBeInTheDocument()
    expect(
      document.getElementById('release-package-action-result')
    ).toHaveFocus()
    expect(screen.getByRole('dialog', { name: '包历史' })).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: '发布包 #8' })).toBeNull()
    expect(screen.getByRole('button', { name: /重试包/ })).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '解锁发布包 #7' })
    ).toBeInTheDocument()
    expect(screen.getByText(/原包及其锁定状态保持不变/)).toBeInTheDocument()
  })

  it('opens the new package only while the source detail remains selected', async () => {
    includeRetriedPackage()
    renderDialog()
    await openSourceDetail()
    fireEvent.click(screen.getByRole('button', { name: '重试失败 Jobs' }))

    expect(
      await screen.findByRole('dialog', { name: '发布包 #8' })
    ).toBeInTheDocument()
    expect(
      document.getElementById('release-package-detail-heading')
    ).toHaveFocus()
    expect(screen.getAllByText(/重试自 #7/).length).toBeGreaterThan(0)
    expect(screen.getByText(/重新冻结其当前源快照/)).toBeInTheDocument()
    expect(retryReleasePackage).toHaveBeenCalledWith(
      'ws1',
      7,
      expect.any(String)
    )
    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    expect(
      screen.getByRole('button', { name: '解锁发布包 #7' })
    ).toBeInTheDocument()
  })

  it('reuses the same idempotency key after failure and never reports success', async () => {
    vi.mocked(retryReleasePackage)
      .mockRejectedValueOnce(new Error('connection lost'))
      .mockRejectedValueOnce(new Error('connection lost'))
    renderDialog()
    await openSourceDetail()
    fireEvent.click(screen.getByRole('button', { name: '重试失败 Jobs' }))

    expect(
      await screen.findByText(/重试发布包 #7 失败：connection lost/)
    ).toBeInTheDocument()
    const feedbackRetry = screen.getByRole('button', { name: '重试' })
    expect(feedbackRetry).toHaveFocus()
    fireEvent.click(feedbackRetry)
    await waitFor(() => expect(retryReleasePackage).toHaveBeenCalledTimes(2))
    expect(await screen.findByText(/失败：connection lost/)).toBeInTheDocument()

    const keys = vi
      .mocked(retryReleasePackage)
      .mock.calls.map((call) => call[2])
    expect(keys).toHaveLength(2)
    expect(keys[0]).toBe(keys[1])
    expect(
      screen.getByRole('dialog', { name: '发布包 #7' })
    ).toBeInTheDocument()
    expect(screen.queryByText(/已创建发布包/)).toBeNull()
  })

  it('does not show retry when the real source jobs have no failures', async () => {
    vi.mocked(fetchReleasePackage).mockResolvedValue(
      makeReleasePackage({
        package_status: 'ready',
        status: 'ready',
        failed_count: 0,
        locked: 0,
      })
    )
    vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue([
      makeReleasePackageJob(),
    ])
    renderDialog()
    await openSourceDetail()

    expect(screen.queryByRole('button', { name: '重试失败 Jobs' })).toBeNull()
    expect(retryReleasePackage).not.toHaveBeenCalled()
  })

  it('handles a real 202 operation and locates the already accepted new package', async () => {
    vi.mocked(retryReleasePackage).mockResolvedValueOnce({
      operation: {
        id: 'op-retry-1',
        workspace_id: 'ws1',
        kind: 'package',
        status: 'pending',
        items_total: 1,
        selection_complete: true,
        processed_count: 0,
        succeeded_count: 0,
        skipped_count: 0,
        failed_count: 0,
        reason_counts: {},
        output: {},
        chunk_errors: [],
        error_message: '',
        created_by: 'user:u1',
        created_at: null,
        updated_at: null,
        finished_at: null,
        package_id: 8,
      },
    })
    renderDialog()
    await openSourceDetail()
    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    fireEvent.change(screen.getByLabelText('按发布包编号或批次名检索'), {
      target: { value: '#7' },
    })
    await waitFor(() =>
      expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
        q: '#7',
        limit: 20,
      })
    )
    await openSourceDetail()
    includeRetriedPackage()
    fireEvent.click(screen.getByRole('button', { name: '重试失败 Jobs' }))

    expect(
      await screen.findByRole('dialog', { name: '发布包 #8' })
    ).toBeInTheDocument()
    expect(useTaskCenterStore.getState().acceptedNotice).toMatchObject({
      workspaceId: 'ws1',
      opId: 'op-retry-1',
      opKind: 'package',
    })
    const listCalls = vi.mocked(fetchWorkspacePackages).mock.calls
    expect(listCalls[listCalls.length - 1]).toEqual(['ws1'])
  })

  it('does not substitute another lineage package when the accepted id is missing', async () => {
    vi.mocked(retryReleasePackage).mockResolvedValueOnce({
      operation: {
        id: 'op-retry-missing-id',
        workspace_id: 'ws1',
        kind: 'package',
        status: 'pending',
        items_total: 1,
        selection_complete: true,
        processed_count: 0,
        succeeded_count: 0,
        skipped_count: 0,
        failed_count: 0,
        reason_counts: {},
        output: {},
        chunk_errors: [],
        error_message: '',
        created_by: 'user:u1',
        created_at: null,
        updated_at: null,
        finished_at: null,
        package_id: 9,
      },
    })
    renderDialog()
    await openSourceDetail()
    includeRetriedPackage()
    fireEvent.click(screen.getByRole('button', { name: '重试失败 Jobs' }))

    expect(
      await screen.findByText(/重试请求已受理，但刷新后的包历史中尚未显示新包/)
    ).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: '发布包 #8' })).toBeNull()
    expect(screen.queryByText(/已创建发布包 #8/)).toBeNull()
    expect(
      screen.getByRole('dialog', { name: '发布包 #7' })
    ).toBeInTheDocument()
  })

  it('reports an accepted request as unconfirmed when refresh cannot show it', async () => {
    vi.mocked(fetchWorkspacePackages)
      .mockResolvedValueOnce({ packages: [sourceSummary] })
      .mockRejectedValueOnce(new Error('offline'))
    renderDialog()
    await openSourceDetail()
    fireEvent.click(screen.getByRole('button', { name: '重试失败 Jobs' }))

    expect(
      await screen.findByText(/重试请求已受理，但刷新后的包历史中尚未显示新包/)
    ).toBeInTheDocument()
    expect(screen.queryByText(/已创建发布包 #8/)).toBeNull()
    expect(
      screen.getByRole('dialog', { name: '发布包 #7' })
    ).toBeInTheDocument()
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: '重试失败 Jobs' })
      ).toBeEnabled()
    )
  })
})
