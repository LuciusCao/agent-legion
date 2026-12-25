import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { PackageHistoryDialog } from '../PackageHistoryDialog'
import {
  fetchWorkspacePackages,
  fetchWorkspaces,
  updateWorkspacePackage,
} from '../../api'
import {
  fetchAllReleasePackageItems,
  fetchAllReleasePackageJobs,
  fetchReleasePackage,
} from '../../api/releasePackages'
import { fetchPackageShareTargets } from '../../api/packageShares'
import {
  makePackageSummary,
  makeReleasePackage,
} from '../../testing/releasePackageFixtures'
import { makeWorkspace } from '../../testing/workspaceFixtures'
import { TestQueryProvider } from '../../testing/testQueryClient'
import {
  clearPackageCreationReceipt,
  recordPackageCreation,
} from './packageCreationReceipt'

vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  fetchWorkspacePackages: vi.fn(),
  fetchWorkspaces: vi.fn(),
  updateWorkspacePackage: vi.fn(),
}))
vi.mock('../../api/releasePackages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/releasePackages')>()),
  fetchReleasePackage: vi.fn(),
  fetchAllReleasePackageJobs: vi.fn(),
  fetchAllReleasePackageItems: vi.fn(),
}))
vi.mock('../../api/packageShares', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/packageShares')>()),
  fetchPackageShareTargets: vi.fn(),
}))

beforeEach(() => {
  act(() => clearPackageCreationReceipt())
  vi.clearAllMocks()
  vi.mocked(fetchWorkspaces).mockResolvedValue({
    workspaces: [makeWorkspace({ id: 'ws1', current_user_role: 'editor' })],
  })
  vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue([])
  vi.mocked(fetchAllReleasePackageItems).mockResolvedValue([])
  vi.mocked(fetchPackageShareTargets).mockResolvedValue({ targets: [] })
})

afterEach(() => act(() => clearPackageCreationReceipt()))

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

function recordReceipt(id: number, name: string) {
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
      name
    )
  })
}

describe('package identity in the real history dialog', () => {
  it('renames detail and summary without changing the stable id', async () => {
    let name = '旧名称'
    vi.mocked(fetchWorkspacePackages).mockImplementation(async () => ({
      packages: [makePackageSummary({ kind: 'immutable', name })],
    }))
    vi.mocked(fetchReleasePackage).mockImplementation(async () =>
      makeReleasePackage({ kind: 'immutable', name })
    )
    vi.mocked(updateWorkspacePackage).mockImplementation(
      async (_workspaceId, id, body) => {
        name = body.name ?? ''
        return { id, name }
      }
    )
    renderHistory()
    fireEvent.click(await screen.findByRole('button', { name: /旧名称/ }))
    fireEvent.click(await screen.findByRole('button', { name: '重命名' }))
    fireEvent.change(screen.getByLabelText('发布包 #7 显示名'), {
      target: { value: '  新名称 \u{1F600}  ' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存名称' }))

    expect(
      await screen.findByRole('heading', { name: '新名称 \u{1F600}' })
    ).toBeInTheDocument()
    expect(updateWorkspacePackage).toHaveBeenCalledWith('ws1', 7, {
      name: '新名称 \u{1F600}',
    })
    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    expect(
      await screen.findByRole('button', { name: /新名称 \u{1F600}/u })
    ).toBeInTheDocument()
    expect(
      screen.getAllByRole('button', { name: '复制发布包编号 #7' }).length
    ).toBeGreaterThan(0)
  })

  it('keeps duplicate names as distinct ids in list and search results', async () => {
    const summaries = [7, 8].map((id) =>
      makePackageSummary({ id, kind: 'immutable', name: '同名批次' })
    )
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({ packages: summaries })
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) =>
        makeReleasePackage({ id, package_id: id, name: '同名批次' })
    )
    renderHistory()

    expect(
      await screen.findByRole('button', { name: '复制发布包编号 #7' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '复制发布包编号 #8' })
    ).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('按发布包编号或批次名检索'), {
      target: { value: '同名批次' },
    })
    await waitFor(() =>
      expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
        q: '同名批次',
        limit: 20,
      })
    )
    expect(
      await screen.findByRole('button', { name: '复制发布包编号 #7' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '复制发布包编号 #8' })
    ).toBeInTheDocument()
    expect(screen.getAllByText('同名批次')).toHaveLength(2)
  })

  it('clears a legacy display name and searches on the server', async () => {
    let currentName = '历史名称'
    vi.mocked(fetchWorkspacePackages).mockImplementation(async () => ({
      packages: [makePackageSummary({ name: currentName })],
    }))
    vi.mocked(fetchReleasePackage).mockImplementation(async () =>
      makeReleasePackage({
        kind: 'legacy',
        status: 'legacy',
        name: currentName,
      })
    )
    vi.mocked(updateWorkspacePackage).mockImplementation(
      async (_ws, id, body) => {
        currentName = body.name ?? ''
        return { id, name: currentName }
      }
    )
    renderHistory()
    fireEvent.click(
      await screen.findByRole('button', { name: '重命名 Legacy 包 #7' })
    )
    fireEvent.click(screen.getByRole('button', { name: '清除显示名' }))
    fireEvent.click(screen.getByRole('button', { name: '保存名称' }))

    expect(await screen.findByText('未命名（历史包）')).toBeInTheDocument()
    expect(updateWorkspacePackage).toHaveBeenCalledWith('ws1', 7, { name: '' })
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({ packages: [] })
    fireEvent.change(screen.getByLabelText('按发布包编号或批次名检索'), {
      target: { value: '历史名称' },
    })
    await waitFor(() =>
      expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
        q: '历史名称',
        limit: 20,
      })
    )
    expect(await screen.findByText(/没有匹配的发布包/)).toBeInTheDocument()
  })

  it('opens a receipt by exact id after an incompatible search and reopen', async () => {
    const oldPackage = makePackageSummary({
      id: 7,
      kind: 'immutable',
      name: '旧检索结果',
    })
    const newPackage = makePackageSummary({
      id: 8,
      kind: 'immutable',
      name: '不匹配的新包',
    })
    vi.mocked(fetchWorkspacePackages).mockImplementation(
      async (_workspaceId, options) => {
        if (options?.q === '#8') return { packages: [newPackage] }
        return { packages: [oldPackage] }
      }
    )
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) =>
        makeReleasePackage({
          id,
          package_id: id,
          name: id === 8 ? '不匹配的新包' : '旧检索结果',
        })
    )
    const view = renderHistory()
    await screen.findByRole('button', { name: /旧检索结果/ })
    fireEvent.change(screen.getByLabelText('按发布包编号或批次名检索'), {
      target: { value: '旧检索' },
    })
    await waitFor(() =>
      expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
        q: '旧检索',
        limit: 20,
      })
    )

    view.rerender(historyElement(false))
    recordReceipt(8, '不匹配的新包')
    view.rerender(historyElement(true))
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    )

    expect(
      await screen.findByRole('dialog', { name: '发布包 #8' })
    ).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: '不匹配的新包' })).toHaveFocus()
    expect(fetchReleasePackage).toHaveBeenCalledWith('ws1', 8)
  })

  it('selects only the latest receipt when an older lookup resolves later', async () => {
    let resolveOld:
      | ((value: ReturnType<typeof makeReleasePackage>) => void)
      | undefined
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [],
      next_cursor: null,
    })
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id === 8) {
          return new Promise((resolve) => {
            resolveOld = resolve
          })
        }
        return makeReleasePackage({ id, package_id: id, name: `包 #${id}` })
      }
    )
    renderHistory()
    await waitFor(() => expect(fetchWorkspacePackages).toHaveBeenCalledOnce())
    recordReceipt(8, '旧创建')
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    )
    recordReceipt(9, '新创建')
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #9' })
    )
    await waitFor(() =>
      expect(fetchReleasePackage).toHaveBeenCalledWith('ws1', 9)
    )

    await act(async () => {
      resolveOld?.(makeReleasePackage({ id: 8, name: '包 #8' }))
    })

    expect(
      await screen.findByRole('dialog', { name: '发布包 #9' })
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('dialog', { name: '发布包 #8' })
    ).not.toBeInTheDocument()
  })

  it('ignores a receipt lookup that resolves after the dialog closes', async () => {
    let resolveLookup:
      | ((value: ReturnType<typeof makeReleasePackage>) => void)
      | undefined
    let firstLookup = true
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [],
      next_cursor: null,
    })
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id === 8 && firstLookup) {
          firstLookup = false
          return new Promise((resolve) => {
            resolveLookup = resolve
          })
        }
        return makeReleasePackage({ id, package_id: id, name: `新包 #${id}` })
      }
    )
    const view = renderHistory()
    await waitFor(() => expect(fetchWorkspacePackages).toHaveBeenCalledOnce())
    recordReceipt(8, '新包 #8')
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    )
    await waitFor(() =>
      expect(fetchReleasePackage).toHaveBeenCalledWith('ws1', 8)
    )

    view.rerender(historyElement(false))
    await act(async () => {
      resolveLookup?.(makeReleasePackage({ id: 8, name: '新包 #8' }))
    })
    view.rerender(historyElement(true))

    expect(
      await screen.findByRole('dialog', { name: '包历史' })
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('dialog', { name: '发布包 #8' })
    ).not.toBeInTheDocument()
  })

  it('shows exact lookup failures instead of silently doing nothing', async () => {
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [],
      next_cursor: null,
    })
    vi.mocked(fetchReleasePackage).mockRejectedValue(new Error('lookup failed'))
    renderHistory()
    await waitFor(() => expect(fetchWorkspacePackages).toHaveBeenCalledOnce())
    recordReceipt(8, '读取失败')
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    )

    await waitFor(() =>
      expect(
        screen
          .getAllByRole('alert')
          .some((alert) => alert.textContent?.includes('lookup failed'))
      ).toBe(true)
    )
    expect(
      screen.queryByRole('dialog', { name: '发布包 #8' })
    ).not.toBeInTheDocument()
  })

  it('shows an empty result when the receipt id no longer exists', async () => {
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [],
      next_cursor: null,
    })
    vi.mocked(fetchReleasePackage).mockRejectedValue(
      Object.assign(new Error('Not found'), { status: 404 })
    )
    renderHistory()
    await waitFor(() => expect(fetchWorkspacePackages).toHaveBeenCalledOnce())
    recordReceipt(8, '已删除')
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    )

    expect(await screen.findByText(/未找到发布包 #8/)).toBeInTheDocument()
    expect(
      screen.queryByRole('dialog', { name: '发布包 #8' })
    ).not.toBeInTheDocument()
  })

  it('keeps the later loaded selection when a slow receipt resolves', async () => {
    let resolveReceipt:
      | ((value: ReturnType<typeof makeReleasePackage>) => void)
      | undefined
    let resolveReceiptQuery:
      | ((value: { packages: ReturnType<typeof makePackageSummary>[] }) => void)
      | undefined
    vi.mocked(fetchWorkspacePackages).mockImplementation(
      async (_workspaceId, options) => {
        if (options?.q === '#8') {
          return new Promise((resolve) => {
            resolveReceiptQuery = resolve
          })
        }
        return {
          packages: [
            makePackageSummary({ id: 7, kind: 'immutable', name: '已加载 #7' }),
          ],
          next_cursor: null,
        }
      }
    )
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id === 8) {
          return new Promise((resolve) => {
            resolveReceipt = resolve
          })
        }
        return makeReleasePackage({
          id,
          package_id: id,
          name: id === 7 ? '已加载 #7' : '回执 #8',
        })
      }
    )
    renderHistory()
    const loaded = await screen.findByRole('button', { name: /已加载 #7/ })
    recordReceipt(8, '回执 #8')
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    )
    await waitFor(() => {
      const directCall = vi
        .mocked(fetchReleasePackage)
        .mock.calls.some(([, id]) => id === 8)
      const queryCall = vi
        .mocked(fetchWorkspacePackages)
        .mock.calls.some(([, options]) => options?.q === '#8')
      expect(directCall || queryCall).toBe(true)
    })
    fireEvent.click(loaded)
    expect(
      await screen.findByRole('dialog', { name: '发布包 #7' })
    ).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: '已加载 #7' })).toHaveFocus()

    await act(async () => {
      resolveReceiptQuery?.({
        packages: [
          makePackageSummary({ id: 8, kind: 'immutable', name: '回执 #8' }),
        ],
      })
    })
    await act(async () => {
      resolveReceipt?.(makeReleasePackage({ id: 8, name: '回执 #8' }))
    })

    expect(
      screen.getByRole('dialog', { name: '发布包 #7' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: '已加载 #7' })
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('dialog', { name: '发布包 #8' })
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    expect(screen.getByLabelText('按发布包编号或批次名检索')).toHaveValue('')
    expect(
      screen.getByRole('button', { name: /已加载 #7/ })
    ).toBeInTheDocument()
  })

  it('does not let a slow receipt replace a newer filter and keyset page', async () => {
    let resolveReceipt:
      | ((value: ReturnType<typeof makeReleasePackage>) => void)
      | undefined
    vi.mocked(fetchWorkspacePackages).mockImplementation(
      async (_workspaceId, options) => {
        if (options?.q === '其他' && options.cursor === 'cursor-9') {
          return {
            packages: [makePackageSummary({ id: 10, kind: 'immutable' })],
            next_cursor: null,
          }
        }
        if (options?.q === '其他') {
          return {
            packages: [makePackageSummary({ id: 9, kind: 'immutable' })],
            next_cursor: 'cursor-9',
          }
        }
        return {
          packages: [makePackageSummary({ id: 7, kind: 'immutable' })],
          next_cursor: null,
        }
      }
    )
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id === 8) {
          return new Promise((resolve) => {
            resolveReceipt = resolve
          })
        }
        return makeReleasePackage({ id, package_id: id, name: `包 #${id}` })
      }
    )
    renderHistory()
    await screen.findByLabelText('按发布包编号或批次名检索')
    recordReceipt(8, '慢回执')
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    )
    await waitFor(() =>
      expect(fetchReleasePackage).toHaveBeenCalledWith('ws1', 8)
    )
    fireEvent.change(screen.getByLabelText('按发布包编号或批次名检索'), {
      target: { value: '其他' },
    })
    await waitFor(() =>
      expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
        q: '其他',
        limit: 20,
      })
    )
    fireEvent.click(await screen.findByRole('button', { name: '加载更多' }))
    await waitFor(() =>
      expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
        q: '其他',
        cursor: 'cursor-9',
        limit: 20,
      })
    )

    await act(async () => {
      resolveReceipt?.(makeReleasePackage({ id: 8, name: '慢回执 #8' }))
    })

    expect(screen.getByLabelText('按发布包编号或批次名检索')).toHaveValue(
      '其他'
    )
    expect(await screen.findByText('包 #9')).toBeInTheDocument()
    expect(await screen.findByText('包 #10')).toBeInTheDocument()
    expect(
      screen.queryByRole('dialog', { name: '发布包 #8' })
    ).not.toBeInTheDocument()
  })

  it('does not replace a later selection with an older receipt error', async () => {
    let rejectReceipt: ((error: Error) => void) | undefined
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({
      packages: [
        makePackageSummary({ id: 7, kind: 'immutable', name: '已加载 #7' }),
      ],
      next_cursor: null,
    })
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) => {
        if (id === 8) {
          return new Promise((_resolve, reject) => {
            rejectReceipt = reject
          })
        }
        return makeReleasePackage({
          id,
          package_id: id,
          name: id === 7 ? '已加载 #7' : '回执 #8',
        })
      }
    )
    renderHistory()
    const loaded = await screen.findByRole('button', { name: /已加载 #7/ })
    recordReceipt(8, '慢错误')
    fireEvent.click(
      await screen.findByRole('button', { name: '查看发布包 #8' })
    )
    await waitFor(() =>
      expect(fetchReleasePackage).toHaveBeenCalledWith('ws1', 8)
    )
    fireEvent.click(loaded)
    expect(
      await screen.findByRole('dialog', { name: '发布包 #7' })
    ).toBeInTheDocument()

    await act(async () => {
      rejectReceipt?.(new Error('older failure'))
    })

    expect(
      screen.getByRole('dialog', { name: '发布包 #7' })
    ).toBeInTheDocument()
    expect(screen.queryByText(/older failure/)).not.toBeInTheDocument()
  })
})
