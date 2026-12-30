import { afterEach, describe, expect, it, vi } from 'vitest'
import { previewBatchRerunJobs } from './jobRerunPreviewApi'

const originalFetch = global.fetch

afterEach(() => {
  global.fetch = originalFetch
  vi.restoreAllMocks()
})

describe('job rerun preview memo projection request', () => {
  it('preserves category, start node, filter and exclusions exactly', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: () =>
        Promise.resolve({ total_count: 0, eligible_count: 0, plans: [] }),
      text: () => Promise.resolve('{}'),
    } as Response)
    global.fetch = fetchMock

    await previewBatchRerunJobs(
      'ws1',
      {
        filter: { status: 'failed', workflow_version_none: false },
        excludeIds: ['j9'],
      },
      { failureCategory: 'technical', fromNodeKey: 'extract' }
    )

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws1/jobs/batch-rerun/preview',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          filter: { status: 'failed', workflow_version_none: false },
          exclude_ids: ['j9'],
          from_failed_node: false,
          failure_category: 'technical',
          from_node_key: 'extract',
        }),
      })
    )
  })
})
