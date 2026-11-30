import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { RunExpansionPreview } from './RunExpansionPreview'
import { fetchRunExpansionItems } from '../../api/runExpansionApi'
import { TestQueryProvider } from '../../testing/testQueryClient'

vi.mock('../../api/runExpansionApi', () => ({
  fetchRunExpansionItems: vi.fn(),
}))

const mockFetch = vi.mocked(fetchRunExpansionItems)

describe('RunExpansionPreview', () => {
  beforeEach(() => {
    mockFetch.mockReset()
    mockFetch.mockImplementation((_workspaceId, _runId, options) => {
      const cursor = options?.cursor ?? 0
      return Promise.resolve({
        total: 4,
        next_cursor: cursor === 0 ? 3 : null,
        planning_content_hash: 'a'.repeat(64),
        items: Array.from({ length: cursor === 0 ? 3 : 1 }, (_, offset) => ({
          position: cursor + offset,
          source_job_id: `source-job-${cursor + offset}`,
          bundle_id: `internal-bundle-${cursor + offset}`,
          title: `第 ${cursor + offset + 1} 项 · 三角形`,
          params: { variant: `v-${cursor + offset}` },
        })),
      } as never)
    })
  })

  it('pages generic items and params without exposing bundle identities', async () => {
    render(
      <TestQueryProvider>
        <RunExpansionPreview workspaceId="ws" runId="run-1" />
      </TestQueryProvider>
    )

    expect(await screen.findByText('第 1 项 · 三角形')).toBeInTheDocument()
    expect(screen.getByText('第 3 项 · 三角形')).toBeInTheDocument()
    expect(screen.getByText('来源 Job source-job-0')).toBeInTheDocument()
    expect(screen.getByText('来源 Job source-job-2')).toBeInTheDocument()
    expect(screen.queryByText('source-job-3')).not.toBeInTheDocument()
    expect(screen.queryByText(/internal-bundle/)).not.toBeInTheDocument()
    expect(screen.getByText('共 4 条 · 确认后创建任务')).toBeInTheDocument()
    expect(screen.getByText('准备内容 Hash aaaaaaaaaaaa…')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    expect(await screen.findByText('来源 Job source-job-3')).toBeInTheDocument()
    await waitFor(() =>
      expect(mockFetch).toHaveBeenLastCalledWith('ws', 'run-1', {
        cursor: 3,
        limit: 3,
      })
    )
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: '上一页' }))
    expect(await screen.findByText('来源 Job source-job-0')).toBeInTheDocument()
  })

  it('uses the server-provided legacy fallback title unchanged', async () => {
    mockFetch.mockResolvedValueOnce({
      total: 1,
      next_cursor: null,
      planning_content_hash: 'b'.repeat(64),
      items: [
        {
          position: 0,
          source_job_id: 'source-job-with-a-long-identifier',
          bundle_id: 'hidden-bundle',
          title: 'abc123def456 · item 1',
          params: {},
        },
      ],
    } as never)
    render(
      <TestQueryProvider>
        <RunExpansionPreview workspaceId="ws" runId="run-legacy" />
      </TestQueryProvider>
    )

    expect(await screen.findByText('abc123def456 · item 1')).toBeInTheDocument()
    expect(
      screen.getByText('来源 Job source-job-with-a-long-identifier')
    ).toBeInTheDocument()
  })
})
