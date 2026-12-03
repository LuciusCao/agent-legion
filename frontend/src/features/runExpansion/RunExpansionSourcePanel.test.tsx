import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../api'
import { fetchPackageShareProvenance } from '../../api/runExpansionApi'
import { TestQueryProvider } from '../../testing/testQueryClient'
import type { MaterialListResponse } from '../../types'
import { RunExpansionSourcePanel } from './RunExpansionSourcePanel'

vi.mock('../../api', () => ({ api: vi.fn() }))
vi.mock('../../api/runExpansionApi', () => ({
  fetchPackageShareProvenance: vi.fn(),
}))

const mockApi = vi.mocked(api)
const mockProvenance = vi.mocked(fetchPackageShareProvenance)

type Material = MaterialListResponse['materials'][number]

function material(id: string, filename = 'result.json'): Material {
  return { id, filename, status: 'ready' } as Material
}

function manifest(id: string): Material {
  return material(id, 'package-7-share-1.json')
}

function page(
  materials: Material[],
  total = materials.length,
  offset = 0
): MaterialListResponse {
  return { materials, total, limit: 50, offset }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise
  })
  return { promise, resolve }
}

describe('RunExpansionSourcePanel pagination', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockProvenance.mockImplementation((workspaceId) =>
      Promise.resolve({
        provenances: [
          {
            source_kind: 'package_share_manifest',
            source_workspace_id: workspaceId,
            source_version: '1',
            details: { source_package_id: workspaceId === 'b' ? 9 : 7 },
            created_at: '2026-12-01T00:00:00Z',
          },
        ],
      } as never)
    )
  })

  it('reads past the first 50 materials before showing options or an empty state', async () => {
    const secondPage = deferred<MaterialListResponse>()
    mockApi.mockImplementation((path) => {
      const url = String(path)
      if (url.endsWith('offset=0')) {
        return Promise.resolve(
          page(
            Array.from({ length: 50 }, (_, index) =>
              material(`plain-${index}`)
            ),
            51
          )
        )
      }
      if (url.endsWith('offset=50')) return secondPage.promise
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })
    const onSelect = vi.fn()
    render(
      <TestQueryProvider>
        <RunExpansionSourcePanel
          workspaceId="target"
          selectedId=""
          onSelect={onSelect}
        />
      </TestQueryProvider>
    )

    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(2))
    expect(screen.getByText('正在读取可用共享包…')).toBeVisible()
    expect(screen.queryByText(/暂无可用共享包/)).not.toBeInTheDocument()
    secondPage.resolve(page([manifest('manifest-51')], 51, 50))

    expect(
      await screen.findByRole('radio', { name: '来源 target 发布包 7' })
    ).toBeInTheDocument()
    await waitFor(() => expect(onSelect).toHaveBeenCalledWith('manifest-51'))
    const materialCalls = mockApi.mock.calls.filter(([path]) =>
      String(path).includes('/materials?')
    )
    expect(materialCalls).toHaveLength(2)
    expect(mockProvenance).toHaveBeenCalledWith(
      'target',
      'manifest-51',
      expect.any(AbortSignal)
    )
  })

  it('retries a failed later page without an empty state or request loop', async () => {
    let secondPageAttempts = 0
    mockApi.mockImplementation((path) => {
      const url = String(path)
      if (url.endsWith('offset=0')) {
        return Promise.resolve(
          page(
            Array.from({ length: 50 }, (_, index) =>
              material(`plain-${index}`)
            ),
            51
          )
        )
      }
      if (url.endsWith('offset=50')) {
        secondPageAttempts += 1
        return secondPageAttempts === 1
          ? Promise.reject(new Error('second page failed'))
          : Promise.resolve(page([manifest('manifest-retry')], 51, 50))
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })
    render(
      <TestQueryProvider>
        <RunExpansionSourcePanel
          workspaceId="target"
          selectedId=""
          onSelect={vi.fn()}
        />
      </TestQueryProvider>
    )

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'second page failed'
    )
    expect(screen.queryByText(/暂无可用共享包/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新加载共享包' }))

    expect(
      await screen.findByRole('radio', { name: '来源 target 发布包 7' })
    ).toBeInTheDocument()
    expect(secondPageAttempts).toBe(2)
    expect(
      mockApi.mock.calls.filter(([path]) =>
        String(path).includes('/materials?')
      )
    ).toHaveLength(4)
  })

  it('retries provenance independently of the completed material pages', async () => {
    mockApi.mockResolvedValue(page([manifest('manifest-provenance')], 1))
    mockProvenance
      .mockRejectedValueOnce(new Error('provenance failed'))
      .mockResolvedValueOnce({
        provenances: [
          {
            source_kind: 'package_share_manifest',
            source_workspace_id: 'source',
            source_version: '2',
            details: { source_package_id: 7 },
            created_at: '2026-12-01T00:00:00Z',
          },
        ],
      } as never)
    render(
      <TestQueryProvider>
        <RunExpansionSourcePanel
          workspaceId="target"
          selectedId=""
          onSelect={vi.fn()}
        />
      </TestQueryProvider>
    )

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'provenance failed'
    )
    fireEvent.click(screen.getByRole('button', { name: '重新加载共享包' }))

    expect(
      await screen.findByRole('radio', { name: '来源 source 发布包 7' })
    ).toBeInTheDocument()
    expect(mockApi).toHaveBeenCalledTimes(1)
    expect(mockProvenance).toHaveBeenCalledTimes(2)
  })

  it('aborts stale workspace requests and never renders their options', async () => {
    const firstWorkspace = deferred<MaterialListResponse>()
    let firstSignal: AbortSignal | null | undefined
    mockApi.mockImplementation((path, init) => {
      const url = String(path)
      if (url.includes('/workspaces/a/materials')) {
        firstSignal = init?.signal
        return firstWorkspace.promise
      }
      if (url.includes('/workspaces/b/materials')) {
        return Promise.resolve(page([manifest('manifest-b')], 1))
      }
      return Promise.reject(new Error(`Unexpected request: ${url}`))
    })
    const onSelect = vi.fn()
    const view = render(
      <TestQueryProvider>
        <RunExpansionSourcePanel
          workspaceId="a"
          selectedId="manifest-a"
          onSelect={onSelect}
        />
      </TestQueryProvider>
    )
    await waitFor(() => expect(firstSignal).toBeDefined())

    view.rerender(
      <TestQueryProvider>
        <RunExpansionSourcePanel
          workspaceId="b"
          selectedId=""
          onSelect={onSelect}
        />
      </TestQueryProvider>
    )
    await waitFor(() => expect(firstSignal?.aborted).toBe(true))
    expect(
      await screen.findByRole('radio', { name: '来源 b 发布包 9' })
    ).toBeInTheDocument()
    firstWorkspace.resolve(page([manifest('manifest-a')], 1))
    await screen.findByRole('radio', { name: '来源 b 发布包 9' })

    expect(
      screen.queryByRole('radio', { name: '来源 a 发布包 7' })
    ).not.toBeInTheDocument()
    expect(mockProvenance).not.toHaveBeenCalledWith(
      'a',
      expect.anything(),
      expect.anything()
    )
    expect(onSelect).toHaveBeenCalledWith('')
    expect(onSelect).toHaveBeenCalledWith('manifest-b')
  })
})
