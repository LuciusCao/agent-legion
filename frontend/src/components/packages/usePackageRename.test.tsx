import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useState } from 'react'
import { updateWorkspacePackage } from '../../api'
import {
  makePackageSummary,
  makeReleasePackage,
} from '../../testing/releasePackageFixtures'
import type { PackageHistoryEntry } from './packageHistoryTypes'
import { usePackageRename } from './usePackageRename'

vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  updateWorkspacePackage: vi.fn(),
}))

const initialEntry: PackageHistoryEntry = {
  summary: makePackageSummary({ name: '旧名' }),
  detail: makeReleasePackage({ name: '旧名' }),
  error: null,
}

beforeEach(() => vi.clearAllMocks())

function renderRename(reload = vi.fn().mockResolvedValue([])) {
  return renderHook(() => {
    const [entries, setEntries] = useState([initialEntry])
    const rename = usePackageRename({ workspaceId: 'ws1', setEntries, reload })
    return { entries, rename }
  })
}

describe('usePackageRename', () => {
  it('updates summary and detail, then forces a reload', async () => {
    const reload = vi.fn().mockResolvedValue([])
    vi.mocked(updateWorkspacePackage).mockResolvedValue({ id: 7, name: '新名' })
    const { result } = renderRename(reload)

    await act(async () => {
      await result.current.rename(initialEntry.detail!, '新名')
    })

    expect(result.current.entries[0].summary.name).toBe('新名')
    expect(result.current.entries[0].detail?.name).toBe('新名')
    expect(reload).toHaveBeenCalledWith(true)
  })

  it('does not let an older response overwrite a newer rename', async () => {
    const reload = vi.fn().mockResolvedValue([])
    let resolveFirst:
      | ((value: { id: number; name: string }) => void)
      | undefined
    let resolveSecond:
      | ((value: { id: number; name: string }) => void)
      | undefined
    vi.mocked(updateWorkspacePackage)
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveFirst = resolve
        })
      )
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveSecond = resolve
        })
      )
    const { result } = renderRename(reload)

    let first: Promise<void> | undefined
    let second: Promise<void> | undefined
    act(() => {
      first = result.current.rename(initialEntry.detail!, '第一次')
      second = result.current.rename(initialEntry.detail!, '第二次')
    })
    await act(async () => {
      resolveSecond?.({ id: 7, name: '第二次' })
      await second
    })
    await act(async () => {
      resolveFirst?.({ id: 7, name: '第一次' })
      await first
    })

    expect(result.current.entries[0].summary.name).toBe('第二次')
    expect(result.current.entries[0].detail?.name).toBe('第二次')
    expect(reload).toHaveBeenCalledOnce()
  })

  it('keeps the last valid snapshot when the update conflicts', async () => {
    const reload = vi.fn().mockResolvedValue([])
    vi.mocked(updateWorkspacePackage).mockRejectedValue(
      Object.assign(new Error('rename/delete conflict'), { status: 409 })
    )
    const { result } = renderRename(reload)

    await expect(
      result.current.rename(initialEntry.detail!, '不会生效')
    ).rejects.toMatchObject({ status: 409 })
    expect(result.current.entries[0].summary.name).toBe('旧名')
    expect(result.current.entries[0].detail?.name).toBe('旧名')
    expect(reload).not.toHaveBeenCalled()
  })
})
