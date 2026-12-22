// @vitest-environment jsdom

import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { packageJobs } from '../../api/jobApi'
import type { JobBatchOperationAccepted } from '../../api/jobBatchOperationsApi'
import type { WorkspacePackageResult } from '../../types/jobTypes'
import { usePackageAction } from './usePackageAction'

vi.mock('../../api/jobApi', () => ({
  clearJobsPackedStatus: vi.fn(),
  packageJobs: vi.fn(),
}))

const immediateResult: WorkspacePackageResult = {
  package_id: 7,
  package_status: 'ready',
  download_url: '/api/workspaces/ws1/packages/j1.zip',
  succeeded_count: 1,
  failed_count: 0,
  results: [{ job_id: 'j1', status: 'succeeded' }],
}

const acceptedResult: JobBatchOperationAccepted = {
  operation: {
    id: 'op-package',
    workspace_id: 'ws1',
    kind: 'package',
    status: 'pending',
    items_total: 1,
    processed_count: 0,
    succeeded_count: 0,
    skipped_count: 0,
    failed_count: 0,
    created_by: 'tester',
    error_message: '',
  },
}

function setup() {
  const refreshDetail = vi.fn().mockResolvedValue(null)
  const setActionLoading = vi.fn()
  const setError = vi.fn()
  const { result } = renderHook(() =>
    usePackageAction('ws1', 'j1', refreshDetail, setActionLoading, setError)
  )
  return { result, refreshDetail, setActionLoading, setError }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.spyOn(window, 'open').mockImplementation(() => null)
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('usePackageAction', () => {
  it.each([
    ['an immediate download URL', immediateResult],
    ['an accepted asynchronous operation', acceptedResult],
  ])(
    'does not automatically open %s and refreshes the detail once',
    async (_description, packageResult) => {
      vi.mocked(packageJobs).mockResolvedValue(packageResult)
      const { result, refreshDetail, setActionLoading, setError } = setup()

      await act(() => result.current())

      expect(packageJobs).toHaveBeenCalledWith('ws1', { jobIds: ['j1'] })
      expect(window.open).not.toHaveBeenCalled()
      expect(refreshDetail).toHaveBeenCalledTimes(1)
      expect(setActionLoading.mock.calls).toEqual([[true], [false]])
      expect(setError).not.toHaveBeenCalled()
    }
  )

  it('surfaces packaging failures without refreshing or opening a download', async () => {
    vi.mocked(packageJobs).mockRejectedValue(new Error('package failed'))
    const { result, refreshDetail, setActionLoading, setError } = setup()

    await act(() => result.current())

    expect(setError).toHaveBeenCalledWith('package failed')
    expect(refreshDetail).not.toHaveBeenCalled()
    expect(window.open).not.toHaveBeenCalled()
    expect(setActionLoading.mock.calls).toEqual([[true], [false]])
  })
})
