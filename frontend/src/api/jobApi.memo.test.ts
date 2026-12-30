import { afterEach, describe, expect, it, vi } from 'vitest'
import { rerunJob } from './jobApi'

const originalFetch = global.fetch

afterEach(() => {
  global.fetch = originalFetch
  vi.restoreAllMocks()
})

function mockFetch() {
  return vi.fn().mockResolvedValue({
    ok: true,
    status: 200,
    json: () => Promise.resolve({ job_id: 'j1', status: 'succeeded' }),
    text: () => Promise.resolve('{}'),
  } as Response)
}

describe('rerunJob memo options', () => {
  it('keeps the legacy empty request body by default', async () => {
    const fetchMock = mockFetch()
    global.fetch = fetchMock

    await rerunJob('j1', 'node')

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/jobs/j1/nodes/node/rerun',
      expect.objectContaining({ method: 'POST' })
    )
    expect(fetchMock.mock.calls[0][1]).not.toHaveProperty('body')
  })

  it('posts force_recompute only for an explicit forced rerun', async () => {
    const fetchMock = mockFetch()
    global.fetch = fetchMock

    await rerunJob('j 1', 'node/a', { forceRecompute: true })

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/jobs/j%201/nodes/node%2Fa/rerun',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ force_recompute: true }),
      })
    )
  })
})
