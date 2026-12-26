import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useWorkspacePackageActions } from './useWorkspacePackageActions'
import { fetchWorkspaceReleaseManifest } from '../api/workspaceReleaseManifest'
import { packageJobs } from '../api/jobApi'
import { makeReleaseManifest } from '../testing/releaseManifestFixtures'
import { useJobStore } from '../stores/jobStore'
import { useUiStore } from '../stores/uiStore'

vi.mock('../api/workspaceReleaseManifest', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/workspaceReleaseManifest')>()),
  fetchWorkspaceReleaseManifest: vi.fn(),
}))
vi.mock('../api/jobApi', () => ({ packageJobs: vi.fn() }))

const success = {
  package_id: 7,
  package_status: 'ready',
  succeeded_count: 1,
  failed_count: 0,
  results: [{ job_id: 'j1', status: 'succeeded' as const }],
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(fetchWorkspaceReleaseManifest).mockResolvedValue(
    makeReleaseManifest({ workspace_id: 'ws1', revision: 3 })
  )
  vi.mocked(packageJobs).mockResolvedValue(success)
  useJobStore.setState({
    selectedIds: new Set(['j1']),
    selectionMode: 'explicit',
    refreshFirstPage: vi.fn().mockResolvedValue(undefined),
  })
  useUiStore.setState({ workspacePackageDialogOpen: false, toast: null })
})

describe('useWorkspacePackageActions', () => {
  it('reuses a failed attempt key, then starts a new key after success', async () => {
    vi.mocked(packageJobs)
      .mockRejectedValueOnce(new Error('connection lost'))
      .mockResolvedValueOnce(success)
      .mockResolvedValueOnce(success)
    const { result } = renderHook(() => useWorkspacePackageActions('ws1'))

    await expect(result.current.handlePackage()).rejects.toThrow(
      'connection lost'
    )
    await act(async () => {
      await result.current.handlePackage()
    })
    const firstKey = vi.mocked(packageJobs).mock.calls[0][2]?.idempotencyKey
    expect(vi.mocked(packageJobs).mock.calls[1][2]?.idempotencyKey).toBe(
      firstKey
    )
    expect(useUiStore.getState().workspacePackageDialogOpen).toBe(true)

    useJobStore.setState({
      selectedIds: new Set(['j1']),
      selectionMode: 'explicit',
    })
    await act(async () => {
      await result.current.handlePackage()
    })
    expect(vi.mocked(packageJobs).mock.calls[2][2]?.idempotencyKey).not.toBe(
      firstKey
    )
    expect(vi.mocked(packageJobs).mock.calls[2][2]).toMatchObject({
      expectedReleaseManifestHash: '0'.repeat(64),
      expectedReleaseManifestRevision: 3,
    })
  })

  it('uses a new failed-attempt key when the manifest revision advances with the same hash', async () => {
    vi.mocked(fetchWorkspaceReleaseManifest)
      .mockResolvedValueOnce(
        makeReleaseManifest({ workspace_id: 'ws1', revision: 3 })
      )
      .mockResolvedValueOnce(
        makeReleaseManifest({ workspace_id: 'ws1', revision: 4 })
      )
    vi.mocked(packageJobs)
      .mockRejectedValueOnce(new Error('connection lost'))
      .mockResolvedValueOnce(success)
    const { result } = renderHook(() => useWorkspacePackageActions('ws1'))

    await expect(result.current.handlePackage()).rejects.toThrow(
      'connection lost'
    )
    await act(async () => {
      await result.current.handlePackage()
    })

    const firstKey = vi.mocked(packageJobs).mock.calls[0][2]?.idempotencyKey
    expect(vi.mocked(packageJobs).mock.calls[1][2]?.idempotencyKey).not.toBe(
      firstKey
    )
    expect(vi.mocked(packageJobs).mock.calls[1][2]).toMatchObject({
      expectedReleaseManifestHash: '0'.repeat(64),
      expectedReleaseManifestRevision: 4,
    })
  })

  it('includes the normalized name in the attempt fingerprint and preserves explicit blank', async () => {
    vi.mocked(packageJobs).mockRejectedValue(new Error('connection lost'))
    const { result } = renderHook(() => useWorkspacePackageActions('ws1'))

    await expect(result.current.handlePackage('  同名  ')).rejects.toThrow()
    const firstKey = vi.mocked(packageJobs).mock.calls[0][2]?.idempotencyKey
    expect(vi.mocked(packageJobs).mock.calls[0][2]?.name).toBe('同名')
    await expect(result.current.handlePackage('同名')).rejects.toThrow()
    expect(vi.mocked(packageJobs).mock.calls[1][2]?.idempotencyKey).toBe(
      firstKey
    )
    await expect(result.current.handlePackage('改名')).rejects.toThrow()
    expect(vi.mocked(packageJobs).mock.calls[2][2]?.idempotencyKey).not.toBe(
      firstKey
    )
    await expect(result.current.handlePackage('  \u3000 ')).rejects.toThrow()
    expect(vi.mocked(packageJobs).mock.calls[3][2]?.name).toBe('')
    await expect(result.current.handlePackage('')).rejects.toThrow()
    expect(vi.mocked(packageJobs).mock.calls[4][2]).not.toHaveProperty('name')
  })

  it('shares one in-flight request across duplicate calls', async () => {
    let resolvePackage: ((value: typeof success) => void) | undefined
    vi.mocked(packageJobs).mockReturnValueOnce(
      new Promise((resolve) => {
        resolvePackage = resolve
      })
    )
    const { result } = renderHook(() => useWorkspacePackageActions('ws1'))
    const first = result.current.handlePackage('并发')
    const second = result.current.handlePackage('并发')
    expect(second).toBe(first)
    await act(async () => {
      resolvePackage?.(success)
      await first
    })
    expect(packageJobs).toHaveBeenCalledOnce()
    expect(useUiStore.getState().workspacePackageDialogOpen).toBe(true)
  })

  it('fails closed when the current release manifest cannot be read', async () => {
    vi.mocked(fetchWorkspaceReleaseManifest).mockRejectedValue(
      Object.assign(new Error('denied'), { status: 403 })
    )
    const { result } = renderHook(() => useWorkspacePackageActions('ws1'))

    await result.current.handlePackage()

    expect(packageJobs).not.toHaveBeenCalled()
    expect(useUiStore.getState().toast?.type).toBe('error')
    expect(useUiStore.getState().workspacePackageDialogOpen).toBe(false)
  })
})
