import { beforeEach, describe, expect, it } from 'vitest'
import { renderHook } from '@testing-library/react'
import { useWorkspaceSelection } from './useWorkspaceSelection'
import { useJobStore } from '../stores/jobStore'
import { makeJob } from '../testing/fixtures'
import type { JobListFilterParams } from '../types/jobTypes'

const awaitingApprovalFilter: JobListFilterParams = {
  status: 'awaiting_approval',
  search: null,
  workflow_version: null,
  workflow_version_none: false,
  active_node_key: null,
  paused: null,
}

function seedJobs(jobs: ReturnType<typeof makeJob>[]) {
  useJobStore.setState({
    jobs,
    jobsById: Object.fromEntries(jobs.map((job) => [job.id, job])),
    jobIds: jobs.map((job) => job.id),
  })
}

describe('useWorkspaceSelection', () => {
  beforeEach(() => {
    useJobStore.setState({
      jobs: [],
      jobsById: {},
      jobIds: [],
      selectedIds: new Set(),
      selectionMode: 'explicit',
      selectionFilter: null,
      excludedIds: new Set(),
      selectionCount: null,
    })
  })

  it('maps an all-loaded filter selection after exclusions', () => {
    seedJobs([
      makeJob({ id: 'j1', status: 'awaiting_approval' }),
      makeJob({ id: 'j2', status: 'awaiting_approval', source_id: 'Q2' }),
      makeJob({ id: 'j3', status: 'awaiting_approval', source_id: 'Q3' }),
    ])
    useJobStore.setState({
      selectionMode: 'allMatching',
      selectionFilter: awaitingApprovalFilter,
      excludedIds: new Set(['j3']),
      selectionCount: 3,
    })

    const { result } = renderHook(() => useWorkspaceSelection())

    expect(result.current.selectedJobs.map((job) => job.id)).toEqual([
      'j1',
      'j2',
    ])
    expect(result.current.selectedCount).toBe(2)
    expect(result.current.allMatchingCount).toBe(2)
  })

  it('keeps the frozen matched total when matching jobs are not loaded', () => {
    seedJobs([
      makeJob({ id: 'j1', status: 'awaiting_approval' }),
      makeJob({ id: 'j2', status: 'awaiting_approval', source_id: 'Q2' }),
    ])
    useJobStore.setState({
      selectionMode: 'allMatching',
      selectionFilter: awaitingApprovalFilter,
      selectionCount: 20,
    })

    const { result } = renderHook(() => useWorkspaceSelection())

    expect(result.current.selectedJobs).toHaveLength(2)
    expect(result.current.selectedCount).toBe(20)
    expect(result.current.allMatchingCount).toBe(20)
  })

  it('keeps explicit mixed-selection ids independent of loaded eligibility', () => {
    seedJobs([
      makeJob({ id: 'j1', status: 'awaiting_approval' }),
      makeJob({ id: 'j2', status: 'completed', source_id: 'Q2' }),
    ])
    useJobStore.setState({ selectedIds: new Set(['j1', 'j2', 'j3']) })

    const { result } = renderHook(() => useWorkspaceSelection())

    expect(result.current.selectedJobs.map((job) => job.id)).toEqual([
      'j1',
      'j2',
    ])
    expect(result.current.selectedCount).toBe(3)
    expect(result.current.allMatchingCount).toBeNull()
  })
})
