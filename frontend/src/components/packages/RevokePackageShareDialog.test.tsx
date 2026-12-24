import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  confirmPackageShareRevokeOperation,
  createPackageShareRevokeOperation,
  fetchPackageShareTargets,
  type PackageShareLifecycleOperation,
  type PackageShareTarget,
} from '../../api/packageShares'
import { fetchWorkspaces } from '../../api'
import { makeReleasePackage } from '../../testing/releasePackageFixtures'
import { makeWorkspace } from '../../testing/workspaceFixtures'
import { useAuthStore } from '../../stores/authStore'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { PackageShareTargets } from './PackageShareTargets'
import { RevokePackageShareDialog } from './RevokePackageShareDialog'

vi.mock('../../api/packageShares', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/packageShares')>()),
  confirmPackageShareRevokeOperation: vi.fn(),
  createPackageShareRevokeOperation: vi.fn(),
  fetchPackageShareTargets: vi.fn(),
}))
vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  fetchWorkspaces: vi.fn(),
}))

const target: PackageShareTarget = {
  id: 'target-row',
  source_package_id: 7,
  target_workspace_id: 'ws2',
  package_manifest_hash: 'b'.repeat(64),
  latest_available: true,
  status: 'active',
  generation: 4,
  latest_share_id: 'share-current',
  latest_share_status: 'ready',
  latest_share_generation: 3,
}

function operation(
  overrides: Partial<PackageShareLifecycleOperation> = {}
): PackageShareLifecycleOperation {
  return {
    id: 'revoke-operation',
    target_id: 'target-row',
    kind: 'revoke',
    status: 'pending',
    version: 1,
    requested_by: 'u1',
    expected_generation: 4,
    payload_hash: 'a'.repeat(64),
    expires_at: new Date(Date.now() + 300_000).toISOString(),
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  window.localStorage?.clear()
  useAuthStore.setState({
    user: { id: 'u1', username: 'editor', role: 'member' } as never,
    status: 'authenticated',
  })
  vi.mocked(createPackageShareRevokeOperation).mockResolvedValue({
    operation: operation(),
  })
  vi.mocked(confirmPackageShareRevokeOperation).mockResolvedValue({
    operation: operation({ status: 'confirmed', version: 2 }),
  })
  vi.mocked(fetchPackageShareTargets).mockResolvedValue({ targets: [target] })
  vi.mocked(fetchWorkspaces).mockResolvedValue({
    workspaces: [
      makeWorkspace({ id: 'ws1', name: '来源' }),
      makeWorkspace({ id: 'ws2', name: '目标教研' }),
    ],
  })
})

afterEach(() => vi.useRealTimers())

async function flushRevokeTimers() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
}

function renderRevoke(name = '当前名称 \u{1F600}') {
  const onRevoked = vi.fn()
  const onTargetsChanged = vi.fn()
  const view = render(
    <RevokePackageShareDialog
      workspaceId="ws1"
      package={makeReleasePackage({ id: 7, package_id: 7, name })}
      target={target}
      targetName="目标教研"
      onClose={vi.fn()}
      onRevoked={onRevoked}
      onTargetsChanged={onTargetsChanged}
    />
  )
  return { onRevoked, onTargetsChanged, view }
}

describe('RevokePackageShareDialog', () => {
  it('keeps name out of target generation and confirmation inputs and locks duplicates', async () => {
    const { onRevoked, onTargetsChanged, view } = renderRevoke()
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '撤回分享' })).toBeEnabled()
    )
    expect(createPackageShareRevokeOperation).toHaveBeenCalledWith(
      'ws1',
      7,
      'ws2',
      {
        expectedGeneration: 4,
        idempotencyKey: expect.any(String),
        ttlSeconds: 300,
      }
    )
    view.rerender(
      <RevokePackageShareDialog
        workspaceId="ws1"
        package={makeReleasePackage({ id: 7, package_id: 7, name: '改名后' })}
        target={target}
        targetName="目标教研"
        onClose={vi.fn()}
        onRevoked={onRevoked}
        onTargetsChanged={onTargetsChanged}
      />
    )
    expect(createPackageShareRevokeOperation).toHaveBeenCalledOnce()
    const confirmButton = screen.getByRole('button', { name: '撤回分享' })
    fireEvent.click(confirmButton)
    fireEvent.click(confirmButton)

    await waitFor(() => expect(onRevoked).toHaveBeenCalledOnce())
    expect(confirmPackageShareRevokeOperation).toHaveBeenCalledOnce()
    const [, packageId, confirmedOperation, confirmationKey] = vi.mocked(
      confirmPackageShareRevokeOperation
    ).mock.calls[0]
    expect(packageId).toBe(7)
    expect(confirmedOperation).toMatchObject({
      expected_generation: 4,
      payload_hash: 'a'.repeat(64),
      version: 1,
    })
    expect(confirmedOperation).not.toHaveProperty('name')
    expect(confirmationKey).toEqual(expect.any(String))
  })

  it('reuses the confirmation key after a lost response', async () => {
    vi.mocked(confirmPackageShareRevokeOperation)
      .mockRejectedValueOnce(new Error('response lost'))
      .mockResolvedValueOnce({ operation: operation({ status: 'confirmed' }) })
    renderRevoke()
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '撤回分享' })).toBeEnabled()
    )
    fireEvent.click(screen.getByRole('button', { name: '撤回分享' }))
    expect(await screen.findByText(/可用原请求键恢复/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '恢复并继续确认' }))

    await waitFor(() =>
      expect(confirmPackageShareRevokeOperation).toHaveBeenCalledTimes(2)
    )
    const calls = vi.mocked(confirmPackageShareRevokeOperation).mock.calls
    expect(calls[0][3]).toBe(calls[1][3])
    expect(createPackageShareRevokeOperation).toHaveBeenCalledOnce()
  })

  it('blocks automatic retry on generation conflict', async () => {
    vi.mocked(confirmPackageShareRevokeOperation).mockRejectedValue(
      Object.assign(new Error('generation changed'), { status: 409 })
    )
    const { onTargetsChanged } = renderRevoke()
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '撤回分享' })).toBeEnabled()
    )
    fireEvent.click(screen.getByRole('button', { name: '撤回分享' }))

    expect(
      await screen.findByText(/目标代次或操作状态已变化/)
    ).toBeInTheDocument()
    expect(onTargetsChanged).toHaveBeenCalledOnce()
    expect(
      screen.getByRole('button', { name: '恢复并继续确认' })
    ).toBeDisabled()
    expect(confirmPackageShareRevokeOperation).toHaveBeenCalledOnce()
  })

  it('does not create a new operation when prepare 409 refreshes the target', async () => {
    vi.useFakeTimers()
    vi.mocked(createPackageShareRevokeOperation)
      .mockRejectedValueOnce(
        Object.assign(new Error('generation changed'), { status: 409 })
      )
      .mockResolvedValueOnce({
        operation: operation({ expected_generation: 5 }),
      })
    const { onTargetsChanged, view } = renderRevoke()
    await flushRevokeTimers()
    expect(screen.getByText(/目标代次或操作状态已变化/)).toBeInTheDocument()
    onTargetsChanged.mockImplementation(() => {
      view.rerender(
        <RevokePackageShareDialog
          workspaceId="ws1"
          package={makeReleasePackage({ id: 7, package_id: 7 })}
          target={{ ...target, generation: 5 }}
          targetName="目标教研"
          onClose={vi.fn()}
          onRevoked={vi.fn()}
          onTargetsChanged={onTargetsChanged}
        />
      )
    })
    act(() => onTargetsChanged())
    await flushRevokeTimers()

    expect(createPackageShareRevokeOperation).toHaveBeenCalledOnce()
    expect(screen.getByText(/目标代次或操作状态已变化/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新准备' }))
    await flushRevokeTimers()
    expect(createPackageShareRevokeOperation).toHaveBeenCalledTimes(2)
    expect(
      vi.mocked(createPackageShareRevokeOperation).mock.calls[1][3]
    ).toMatchObject({ expectedGeneration: 5 })
  })

  it('does not create a new operation when confirm 409 refreshes the target', async () => {
    vi.useFakeTimers()
    vi.mocked(confirmPackageShareRevokeOperation).mockRejectedValue(
      Object.assign(new Error('generation changed'), { status: 409 })
    )
    const { onTargetsChanged, view } = renderRevoke()
    await flushRevokeTimers()
    expect(screen.getByRole('button', { name: '撤回分享' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: '撤回分享' }))
    await flushRevokeTimers()
    expect(screen.getByText(/目标代次或操作状态已变化/)).toBeInTheDocument()
    onTargetsChanged.mockImplementation(() => {
      view.rerender(
        <RevokePackageShareDialog
          workspaceId="ws1"
          package={makeReleasePackage({ id: 7, package_id: 7 })}
          target={{ ...target, generation: 5 }}
          targetName="目标教研"
          onClose={vi.fn()}
          onRevoked={vi.fn()}
          onTargetsChanged={onTargetsChanged}
        />
      )
    })
    act(() => onTargetsChanged())
    await flushRevokeTimers()

    expect(createPackageShareRevokeOperation).toHaveBeenCalledOnce()
    expect(screen.getByText(/目标代次或操作状态已变化/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新准备' }))
    await flushRevokeTimers()
    expect(createPackageShareRevokeOperation).toHaveBeenCalledTimes(2)
    expect(
      vi.mocked(createPackageShareRevokeOperation).mock.calls[1][3]
    ).toMatchObject({ expectedGeneration: 5 })
  })

  it('requires a fresh operation after TTL expiry', async () => {
    vi.mocked(createPackageShareRevokeOperation).mockResolvedValue({
      operation: operation({ status: 'expired' }),
    })
    renderRevoke()
    const renew = await screen.findByRole('button', { name: '新建确认' })
    expect(
      screen.queryByRole('button', { name: '撤回分享' })
    ).not.toBeInTheDocument()
    fireEvent.click(renew)

    await waitFor(() =>
      expect(createPackageShareRevokeOperation).toHaveBeenCalledTimes(2)
    )
    const calls = vi.mocked(createPackageShareRevokeOperation).mock.calls
    expect(calls[0][3]?.idempotencyKey).not.toBe(calls[1][3]?.idempotencyKey)
    expect(confirmPackageShareRevokeOperation).not.toHaveBeenCalled()
  })
})

describe('PackageShareTargets', () => {
  it('shows generation for viewers without exposing a write action', async () => {
    render(
      <TestQueryProvider>
        <PackageShareTargets
          workspaceId="ws1"
          package={makeReleasePackage({ id: 7, package_id: 7 })}
          canEdit={false}
        />
      </TestQueryProvider>
    )

    expect(await screen.findByText('目标教研')).toBeInTheDocument()
    expect(screen.getByText('share-current')).toBeInTheDocument()
    expect(screen.getByText(/generation 4/)).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '撤回' })
    ).not.toBeInTheDocument()
  })
})
