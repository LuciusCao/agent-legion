import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  batchAddJobLabel,
  createJobLabel,
  deleteJobLabel,
  fetchJobLabels,
  jobLabelErrorMessage,
  removeJobLabelAssociation,
  updateJobLabel,
} from './jobLabels'

const originalFetch = global.fetch

afterEach(() => {
  global.fetch = originalFetch
  vi.restoreAllMocks()
})

function mockResponse(payload: unknown, status = 200) {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: status >= 200 && status < 300,
    status,
    json: () => Promise.resolve(payload),
    text: () => Promise.resolve(JSON.stringify(payload)),
  } as Response)
  global.fetch = fetchMock
  return fetchMock
}

describe('job labels api', () => {
  it('reads the workspace catalog and abort signal', async () => {
    const payload = { labels: [], palette: ['blue', 'orange'] }
    const fetchMock = mockResponse(payload)
    const controller = new AbortController()

    await expect(fetchJobLabels('ws 1', controller.signal)).resolves.toEqual(
      payload
    )
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws%201/job-labels',
      expect.objectContaining({ signal: expect.any(AbortSignal) })
    )
  })

  it('creates and patches exact unicode names and palette colors', async () => {
    const fetchMock = mockResponse({ id: 'l1' })
    await createJobLabel('ws1', { name: '  \u{1F4CC} 待复核  ', color: 'pink' })
    await updateJobLabel('ws1', 'label/1', { name: 'é', color: 'teal' })

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/api/workspaces/ws1/job-labels',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ name: '  \u{1F4CC} 待复核  ', color: 'pink' }),
      })
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/api/workspaces/ws1/job-labels/label%2F1',
      expect.objectContaining({
        method: 'PATCH',
        body: JSON.stringify({ name: 'é', color: 'teal' }),
      })
    )
  })

  it('uses stable label_id for batch add and never sends a second identity', async () => {
    const fetchMock = mockResponse({ label_id: 'l1' })
    await batchAddJobLabel('ws1', { job_ids: ['j1', 'j2'], label_id: 'l1' })

    const [, init] = fetchMock.mock.calls[0]
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws1/jobs/batch-add-label',
      expect.objectContaining({ method: 'POST' })
    )
    expect(JSON.parse(init.body)).toEqual({
      job_ids: ['j1', 'j2'],
      label_id: 'l1',
    })
  })

  it('creates while adding in one request with the selected color', async () => {
    const fetchMock = mockResponse({ label_id: 'l2' })
    await batchAddJobLabel('ws1', {
      job_ids: ['j1'],
      label: '本周发布',
      color: 'orange',
    })

    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      job_ids: ['j1'],
      label: '本周发布',
      color: 'orange',
    })
  })

  it('deletes catalog and one association through distinct endpoints', async () => {
    const fetchMock = mockResponse({ removed: true })
    await deleteJobLabel('ws1', 'l1')
    await removeJobLabelAssociation('ws1', 'job/1', 'label/1')

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/api/workspaces/ws1/job-labels/l1',
      expect.objectContaining({ method: 'DELETE' })
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/api/workspaces/ws1/jobs/job%2F1/labels/label%2F1',
      expect.objectContaining({ method: 'DELETE' })
    )
  })
})

describe('jobLabelErrorMessage', () => {
  it.each([
    [409, /精确同名/],
    [403, /权限已被撤销/],
    [404, /已不存在/],
  ])('maps HTTP %s to actionable Chinese feedback', (status, expected) => {
    expect(
      jobLabelErrorMessage(Object.assign(new Error('HTTP'), { status }))
    ).toMatch(expected)
  })

  it('preserves unexpected backend details', () => {
    expect(jobLabelErrorMessage(new Error('网络中断'))).toBe('网络中断')
  })
})
